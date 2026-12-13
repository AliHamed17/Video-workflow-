"""Worker side of the cloud control room.

Every sync: push a snapshot (items, new trace events, heartbeat, balance, health, config) →
upload changed media (thumbnail, keyframes, QA frames, a compact web preview of each video) →
apply the commands you issued in the cloud dashboard → acknowledge them.
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import json
import logging
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from .. import net
from ..models import ContentItem

log = logging.getLogger(__name__)

SYNC_KV = ("daemon_heartbeat", "higgsfield_balance", "health_last", "selftest_last", "content_plan",
           "viral_last", "viral_running", "autopilot_paused", "readiness", "trend_radar", "trends_running",
           "money_snapshot", "autopilot_last_run", "growth", "growth_running",
           "community_running", "maintenance_last", "experiments", "config_overrides", "audience", "sponsors",
           "sponsor_running", "cast", "cast_running", "shop", "shop_running")
# What a fresh worker needs to pick up where the last one stopped (`vw cloud restore`).
RESTORE_KV = ("content_plan", "viral_last", "viral_used", "last_viral", "last_plan", "last_digest", "last_stats",
              "autopilot_paused", "higgsfield_balance", "alerts_sent", "token_vault", "trend_radar",
              "ledger", "stripe_last", "autopilot_last_run", "growth", "followed_up", "audience_used",
              "last_follow_up", "experiments", "config_overrides", "audience", "sponsors", "cast",
              "shop", "shop_leads", "shop_ideas")
MEDIA_ITEMS = 40              # media is kept for the most recent items
MAX_UPLOAD = 4_300_000        # stay under Vercel's 4.5 MB request limit
MEDIA_PRODUCTS = 40           # shop products whose pictures, promo and print pack are kept in the cloud


class CloudError(RuntimeError):
    pass


# Sent when VW_CLOUD_SECRET isn't in this worker's environment: a network secret for the dashboard's host
# (Claude Code cloud environments) replaces it with the real one on the way out.
PROXY_SECRET = "held-by-the-environments-network-secret"


class CloudClient:
    def __init__(self, url: str, secret: str, http: httpx.Client | None = None):
        self.url = url.rstrip("/")
        self.secret = secret
        self.http = http or net.default_client()

    def _headers(self, **extra) -> dict:
        return {"Authorization": f"Bearer {self.secret}", **extra}

    def _check(self, resp: httpx.Response, what: str) -> httpx.Response:
        if resp.status_code == 401:
            host = self.url.split("//", 1)[-1].split("/", 1)[0]
            raise CloudError(f"{what}: the dashboard refused this worker (HTTP 401). "
                             + ("Save VW_CLOUD_SECRET as a network secret (Authorization: Bearer) for "
                                f"{host} in this environment, or put it in .env"
                                if self.secret == PROXY_SECRET else "VW_CLOUD_SECRET doesn't match the dashboard's"))
        if resp.status_code >= 400:
            raise CloudError(f"{what}: HTTP {resp.status_code} {resp.text[:300]}")
        return resp

    def connections(self) -> dict[str, str]:
        """The accounts connected on the dashboard, unsealed by the dashboard (for a worker without the secret)."""
        resp = self._check(net.send(self.http, "GET", f"{self.url}/api/cloud/connections", headers=self._headers()),
                           "connections")
        return dict(resp.json().get("values") or {})

    def sync(self, snapshot: dict) -> dict:
        body = gzip.compress(json.dumps(snapshot, default=str).encode())
        resp = net.send(self.http, "POST", f"{self.url}/api/cloud/sync", content=body,
                        headers=self._headers(**{"Content-Type": "application/gzip"}))
        return self._check(resp, "sync").json()

    def commands(self) -> list[dict]:
        resp = net.send(self.http, "GET", f"{self.url}/api/cloud/commands", headers=self._headers())
        return self._check(resp, "commands").json().get("commands", [])

    def ack(self, results: list[dict]) -> None:
        if results:
            resp = net.send(self.http, "POST", f"{self.url}/api/cloud/ack", json={"results": results},
                            headers=self._headers())
            self._check(resp, "ack")

    def export(self) -> dict:
        resp = net.send(self.http, "GET", f"{self.url}/api/cloud/export",
                        headers=self._headers(**{"Accept-Encoding": "gzip"}))
        return self._check(resp, "export").json()

    def put_media(self, item_id: str, name: str, content_type: str, sha: str, data: bytes) -> None:
        resp = net.send(self.http, "PUT", f"{self.url}/api/cloud/media/{item_id}/{name}",
                        params={"type": content_type, "sha": sha}, content=data,
                        headers=self._headers(**{"Content-Type": "application/octet-stream"}))
        self._check(resp, f"media {item_id}/{name}")

    def get_media(self, item_id: str, name: str) -> bytes | None:
        """A file another worker uploaded (a shop product made on another machine), or None."""
        resp = net.send(self.http, "GET", f"{self.url}/api/cloud/media/{item_id}/{name}", headers=self._headers())
        if resp.status_code == 404:
            return None
        return self._check(resp, f"media {item_id}/{name}").content


def build_snapshot(store, config, after_event_id: int = 0, item_limit: int = 150) -> dict:
    items = sorted(store.list(), key=lambda i: i.updated_at, reverse=True)
    kv = {key: value for key in dict.fromkeys(SYNC_KV + RESTORE_KV) if (value := store.kv_get(key)) is not None}
    if "selftest_last" in kv:
        kv["selftest_last"] = {**kv["selftest_last"], "video": None}
    kv["config"] = config.model_dump(mode="json")
    events = list(reversed(store.events(after_id=after_event_id, limit=2000)))
    current = {i.id for i in items}
    pushed = set(store.kv_get("cloud_pushed_ids", []))
    return {
        "worker": "vw",
        "generated_at": datetime.now(UTC).isoformat(),
        "items": [i.model_dump(mode="json") for i in items[:item_limit]],
        "deleted_ids": sorted(pushed - current),   # only what this worker itself removed
        "events": events,
        "kv": kv,
    }


def _sha(path: Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def media_files(item: ContentItem) -> list[tuple[str, Path, str]]:
    """(name, local path, content type) of everything the cloud dashboard shows for an item."""
    out: list[tuple[str, Path, str]] = []
    if item.thumbnail and Path(item.thumbnail).exists():
        out.append((Path(item.thumbnail).name, Path(item.thumbnail), "image/jpeg"))
    if item.cover and Path(item.cover).exists():
        out.append((Path(item.cover).name, Path(item.cover), "image/jpeg"))
    if item.final_video and Path(item.final_video).exists():
        out.append((Path(item.final_video).name, Path(item.final_video), "video/mp4"))
    for clip in item.clips:
        if clip.keyframe and Path(clip.keyframe).exists():
            out.append((Path(clip.keyframe).name, Path(clip.keyframe), "image/jpeg"))
    for version in item.versions:
        for path, ctype in ((version.final_video, "video/mp4"), (version.thumbnail, "image/jpeg")):
            if path and Path(path).exists():
                out.append((Path(path).name, Path(path), ctype))
    for review in item.shot_reviews:
        for frame in review.frames:
            if Path(frame).exists():
                out.append((Path(frame).name, Path(frame), "image/jpeg"))
    seen, unique = set(), []
    for entry in out:
        if entry[0] not in seen:
            seen.add(entry[0])
            unique.append(entry)
    return unique


PRODUCT_PRIVATE = ("pack", "settings")    # the print pack and print settings: the dashboard only, never public


def product_media(product) -> list[tuple[str, Path, str]]:
    """(name, local path, content type) of a shop product's files the cloud keeps: the public pictures and
    promo (served on /store and /p/<id>) and the print pack (the dashboard only). Videos go up as they are."""
    import mimetypes

    from ..shop.storefront import public_files
    out, seen = [], set()
    roles = {**public_files(product), **{r: product.files[r] for r in PRODUCT_PRIVATE if product.files.get(r)}}
    for path in roles.values():
        p = Path(path)
        if p.is_file() and p.name not in seen:
            seen.add(p.name)
            out.append((p.name, p, mimetypes.guess_type(p.name)[0] or "application/octet-stream"))
    return out


def web_preview(src: Path, dest: Path) -> Path:
    """A small phone-friendly copy of a video for the cloud dashboard (≈1 MB for 30 s)."""
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-vf", "scale=-2:640",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "30", "-c:a", "aac", "-b:a", "64k",
                    "-movflags", "+faststart", str(dest)], check=True)
    return dest


COMMAND_PATIENCE = timedelta(days=7)   # how long a command waits for a worker that has its item


def _not_here(cmd: dict, what: str) -> tuple[bool, str] | None:
    """A command about something this worker doesn't have: leave it queued for one that does
    (e.g. the real worker, after a restore) — but not forever."""
    try:
        queued = datetime.fromisoformat(cmd.get("at") or "")
    except ValueError:
        queued = datetime.now(UTC)
    if datetime.now(UTC) - queued < COMMAND_PATIENCE:
        return None
    return False, f"{what} not found on any worker within {COMMAND_PATIENCE.days} days"


def apply_command(pipeline, cmd: dict) -> tuple[bool, str] | None:
    """Run one command from the cloud dashboard on this worker.

    Returns (ok, detail), or None when the command is about an item / video this worker doesn't
    have: it then stays queued for the worker that does.
    """
    action, store = cmd["action"], pipeline.store
    try:
        if action == "ideas":
            args = cmd.get("args") or {}
            requests = store.kv_get("pending_requests", [])
            requests.append({"ideas": int(args.get("count", 1)), "seeds": [args["topic"]] if args.get("topic") else [],
                             "url": args.get("url") or None})
            store.kv_set("pending_requests", requests)
            return True, f"queued {args.get('count', 1)} idea(s)"
        if action == "viral":
            from ..web.server import run_viral

            args = cmd.get("args") or {}
            if args.get("op") not in ("scout", "remix", "add"):
                return False, f"unknown viral op {args.get('op')}"
            if args["op"] == "remix":
                known = {f"{v['platform']}:{v['id']}" for v in (store.kv_get("viral_last") or {}).get("videos", [])}
                if args.get("key") not in known:
                    return _not_here(cmd, f"viral video {args.get('key')}")
            before = {i.id for i in store.list()}
            error = run_viral(pipeline, args)
            if error:
                return False, f"viral {args['op']} failed: {error}"
            made = [i for i in store.list() if i.id not in before]
            last = store.kv_get("viral_last") or {}
            return True, (f"viral {args['op']} done · " + (f"our version {made[0].id}: {made[0].idea.title[:60]}"
                                                           if made else f"{len(last.get('videos', []))} videos listed"))
        if action == "money":
            from ..web.server import apply_money

            try:
                return True, apply_money(pipeline, cmd.get("args") or {})
            except KeyError:
                return _not_here(cmd, f"ledger entry {(cmd.get('args') or {}).get('id')}")
        if action == "trends":
            from ..web.server import run_trends

            error = run_trends(pipeline)
            if error:
                return False, f"trend radar failed: {error}"
            radar = store.kv_get("trend_radar") or {}
            top = radar.get("topics") or []
            return True, f"{len(top)} trend topics" + (f"; top: {top[0]['topic'][:60]}" if top else "")
        if action == "cast":
            from ..web.server import run_cast

            return run_cast(pipeline, cmd.get("args") or {})
        if action == "sponsor":
            from ..web.server import run_sponsor

            return run_sponsor(pipeline, cmd.get("args") or {})
        if action == "community":
            from ..web.server import run_community

            args = cmd.get("args") or {}
            if args.get("item_id") and args["item_id"] not in {i.id for i in store.list()}:
                return _not_here(cmd, f"video {args['item_id']}")
            return run_community(pipeline, args)
        if action == "growth":
            from ..web.server import run_growth

            args = cmd.get("args") or {}
            if args.get("op") == "follow_up" and args.get("id") not in {i.id for i in store.list()}:
                return _not_here(cmd, f"video {args.get('id')}")
            return run_growth(pipeline, args)
        if action == "shop":
            args = dict(cmd.get("args") or {})
            pid = cmd.get("item_id")
            if pid and args.get("op") != "message":
                try:
                    store.get_product(pid)
                except KeyError:
                    return _not_here(cmd, f"product {pid}")
            return pipeline.shop_command(args.pop("op", "status"), pid, args)
        if action == "autopilot":
            paused = bool((cmd.get("args") or {}).get("paused"))
            pipeline.set_autopilot_paused(paused, by="cloud dashboard")
            return True, "autopilot paused" if paused else "autopilot resumed"
        if action == "plan":
            days = pipeline.plan(int((cmd.get("args") or {}).get("days", 7)))
            return True, f"planned through {days[-1]['date'] if days else '?'}"
        try:
            item = store.get(cmd["item_id"])
        except KeyError:
            return _not_here(cmd, f"item {cmd['item_id']}")
        if action == "approve":
            pipeline.approve(item, note="approved in the cloud dashboard")
        elif action == "final":
            pipeline.approve_final(item, note="final approved in the cloud dashboard")
        elif action == "reject":
            pipeline.reject(item, note="rejected in the cloud dashboard")
        elif action == "retry":
            pipeline.retry(item)
        elif action == "rerender":
            args = cmd.get("args") or {}
            pipeline.rerender(item, [int(s) for s in args.get("shots", [])], args.get("note", ""))
        elif action == "rewrite":
            pipeline.rewrite(item, (cmd.get("args") or {}).get("note", ""))
        elif action == "publish":
            item = pipeline.publish(item, force=True)
            return True, "published to " + (", ".join(sorted(item.published_platforms())) or "nothing yet")
        else:
            return False, f"unknown action {action}"
        return True, f"{action} applied to {item.id}"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


TOKEN_FILES = ("tiktok.token.json", "instagram.token.json")  # tokens the publishers rotate themselves


def _vault_key(secret: str) -> bytes:
    return hashlib.sha256(b"video-workflow token vault v1|" + secret.encode()).digest()


def seal_tokens(data_dir: Path, secret: str) -> dict | None:
    """Encrypt rotated platform tokens so a fresh machine can continue with them.

    The cloud only ever stores ciphertext; the key comes from VW_CLOUD_SECRET, which the
    Vercel app checks but never uses for this.
    """
    files = {n: (data_dir / n).read_text() for n in TOKEN_FILES if (data_dir / n).exists()}
    if not files:
        return None
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        log.warning("cryptography is not installed: rotated tokens are not carried to other machines")
        return None
    import base64
    import os

    nonce = os.urandom(12)
    sealed = AESGCM(_vault_key(secret)).encrypt(nonce, json.dumps(files).encode(), b"tokens")
    return {"v": 1, "nonce": base64.b64encode(nonce).decode(), "data": base64.b64encode(sealed).decode()}


def open_tokens(vault: dict, data_dir: Path, secret: str) -> list[str]:
    """Write the vault's token files that this machine doesn't have yet. Returns their names."""
    import base64

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    files = json.loads(AESGCM(_vault_key(secret)).decrypt(
        base64.b64decode(vault["nonce"]), base64.b64decode(vault["data"]), b"tokens"))
    written = []
    for name, content in files.items():
        path = data_dir / Path(name).name
        if name in TOKEN_FILES and not path.exists():
            path.write_text(content)
            path.chmod(0o600)
            written.append(name)
    return written


class CloudSync:
    """Keeps one worker's state mirrored to the cloud app and applies the commands sent from it."""

    def __init__(self, pipeline, client: CloudClient):
        self.pipeline = pipeline
        self.client = client
        self.store = pipeline.store
        if getattr(pipeline, "cloud", None) is None:
            pipeline.cloud = self      # the shop fetches / pushes product files through it

    def apply(self, commands: list[dict]) -> list[dict]:
        results = []
        seen = set(self.store.kv_get("cloud_skipped", []))
        for cmd in commands:
            outcome = apply_command(self.pipeline, cmd)
            if outcome is None:   # not this worker's: leave it queued, note it once
                if cmd["id"] not in seen:
                    seen.add(cmd["id"])
                    self.pipeline.tracer.event(f"cloud.{cmd['action']}", "skipped", cmd.get("item_id"),
                                               "left in the queue: this worker doesn't have that item/video yet")
                continue
            ok, detail = outcome
            self.pipeline.tracer.event(f"cloud.{cmd['action']}", "ok" if ok else "error", cmd.get("item_id"),
                                       f"from {cmd.get('source', 'cloud')}: {detail}")
            results.append({"id": cmd["id"], "ok": ok, "detail": detail})
        self.store.kv_set("cloud_skipped", sorted(seen)[-500:])
        self.client.ack(results)
        return results

    def poll(self) -> int:
        """Fast path: just apply pending commands (no full sync)."""
        commands = self.client.commands()
        return len(self.apply(commands)) if commands else 0

    def sync(self) -> dict:
        with self.pipeline.tracer.span("cloud.sync", None) as span:
            last = self.store.kv_get("cloud_last_event", 0)
            snapshot = build_snapshot(self.store, self.pipeline.config, last)
            vault = seal_tokens(self.store.data_dir, self.client.secret)
            if vault:
                snapshot["kv"]["token_vault"] = vault
            resp = self.client.sync(snapshot)
            self._pushed(snapshot)
            vault = resp.get("connections")
            if vault and vault != self.store.kv_get("connections_vault"):
                self.store.kv_set("connections_vault", vault)   # the dashboard is the source of truth
            uploaded = self._upload_media(resp.get("media", {}))
            applied = self.apply(resp.get("commands", []))
            if applied:  # push the effect of the commands right away (e.g. the pause state)
                again = build_snapshot(self.store, self.pipeline.config, self.store.kv_get("cloud_last_event", 0))
                self.client.sync(again)
                self._pushed(again)
            self.store.kv_set("sync", {"at": datetime.now(UTC).isoformat(), "url": self.client.url})
            span.detail = (f"{len(snapshot['items'])} items, {len(snapshot['events'])} events, "
                           f"{uploaded} media, {len(applied)} command(s)")
        return {"items": len(snapshot["items"]), "events": len(snapshot["events"]), "media": uploaded,
                "commands": len(applied)}

    def _pushed(self, snapshot: dict) -> None:
        if snapshot["events"]:
            self.store.kv_set("cloud_last_event", snapshot["events"][-1]["id"])
        pushed = set(self.store.kv_get("cloud_pushed_ids", [])) - set(snapshot["deleted_ids"])
        self.store.kv_set("cloud_pushed_ids", sorted(pushed | {i["id"] for i in snapshot["items"]}))

    def restore(self) -> dict:
        """Continue on a fresh machine: pull open + recent items, state and today's trace from the cloud.

        Items this machine already has are kept as they are. Clips are fetched again from their
        Higgsfield URLs; an unfinished video whose files can't be recovered is flagged for you.
        """
        from ..models import ContentItem, Stage
        from ..video.base import download

        with self.pipeline.tracer.span("cloud.restore", None) as span:
            data = self.client.export()
            local = {i.id for i in self.store.list()}
            restored, refetched, flagged = 0, 0, 0
            for raw in data.get("items", []):
                if raw["id"] in local:
                    continue
                item = ContentItem.model_validate(raw)
                folder = self.store.item_dir(item.id)
                for clip in item.clips:
                    clip.path = str(folder / "clips" / Path(clip.path).name) if clip.path else clip.path
                    if clip.path and not Path(clip.path).exists() and clip.url:
                        try:
                            download(clip.url, Path(clip.path), self.pipeline.http)
                            refetched += 1
                        except Exception as exc:
                            log.warning("could not re-fetch %s shot %d: %s", item.id, clip.shot_index, exc)
                if item.kind == "promo" and item.product_id:
                    self._restore_promo(item)
                for attr in ("final_video", "thumbnail", "cover"):
                    value = getattr(item, attr)
                    if value and not Path(value).exists():
                        setattr(item, attr, None)
                if item.kind == "promo" and item.stage == Stage.EDITED and not item.final_video:
                    item.attention = "Restored on a new machine without its promo video: retry the product."
                    flagged += 1
                    self.store.save(item)
                    restored += 1
                    continue
                missing = [c for c in item.clips if c.path and not Path(c.path).exists()]
                if item.stage in (Stage.RENDERED, Stage.EDITED) and (missing or not item.final_video):
                    if not missing:
                        item.stage = Stage.RENDERED   # clips are back: edit again on this machine
                    else:
                        item.attention = (f"Restored on a new machine without {len(missing)} clip file(s); "
                                          "re-render those shots or retry.")
                        flagged += 1
                self.store.save(item)
                restored += 1
            products = self._restore_products((data.get("kv") or {}).get("shop") or {})
            kv = dict(data.get("kv") or {})
            connections = kv.pop("connections_vault", None)
            if connections and connections != self.store.kv_get("connections_vault"):
                self.store.kv_set("connections_vault", connections)   # always the dashboard's latest copy
            tokens: list[str] = []
            if kv.get("token_vault"):
                try:
                    tokens = open_tokens(kv.pop("token_vault"), self.store.data_dir, self.client.secret)
                except Exception as exc:  # wrong secret / tampered data: keep going without them
                    log.warning("could not open the token vault: %s", exc)
            for key, value in kv.items():
                if self.store.kv_get(key) is None:
                    self.store.kv_set(key, value)
            self.store.import_events(data.get("events", []), int(data.get("last_event_id") or 0))
            self.store.kv_set("cloud_last_event", int(data.get("last_event_id") or 0))
            self.store.kv_set("cloud_pushed_ids", sorted(set(self.store.kv_get("cloud_pushed_ids", []))
                                                         | {i["id"] for i in data.get("items", [])}))
            report = {"items": restored, "products": products, "clips_refetched": refetched, "flagged": flagged,
                      "events": len(data.get("events", [])), "state": sorted(kv), "tokens": tokens,
                      "connections": sorted((connections or {}).get("fields", []))}
            span.detail = f"{restored} items, {refetched} clips re-fetched, {flagged} flagged"
        return report

    def _restore_products(self, snap: dict) -> int:
        """Shop products this machine doesn't have, from the dashboard's copy (their files stay in the cloud
        until a step needs them)."""
        from ..models import Product

        restored = 0
        for raw in snap.get("products") or []:
            try:
                self.store.get_product(raw["id"])
                continue
            except KeyError:
                pass
            except Exception:
                continue
            try:
                self.store.save_product(Product.model_validate(raw))
                restored += 1
            except Exception as exc:     # a product saved by a newer worker: leave it
                log.warning("could not restore product %s: %s", raw.get("id"), exc)
        return restored

    def _restore_promo(self, item) -> None:
        """A promo's video lives with its product in the cloud: bring it back to this machine."""
        if item.final_video and Path(item.final_video).exists():
            return
        name = Path(item.final_video).name if item.final_video else "promo.mp4"
        try:
            data = self.client.get_media(item.product_id, name)
        except Exception as exc:
            log.warning("could not fetch the promo of %s: %s", item.product_id, exc)
            return
        if data:
            target = self.store.product_dir(item.product_id) / name
            target.write_bytes(data)
            item.final_video = str(target)
            cover = Path(item.cover).name if item.cover else "cover.jpg"
            with contextlib.suppress(Exception):
                pic = self.client.get_media(item.product_id, cover)
                if pic:
                    (self.store.product_dir(item.product_id) / cover).write_bytes(pic)
                    item.cover = item.thumbnail = str(self.store.product_dir(item.product_id) / cover)

    def upload_product_media(self, product, remote: dict[str, str] | None = None) -> int:
        uploaded = 0
        for name, path, ctype in product_media(product):
            sha = _sha(path)
            if remote is not None and remote.get(f"{product.id}/{name}") == sha:
                continue
            data = path.read_bytes()
            if len(data) > MAX_UPLOAD:
                log.warning("skipping %s/%s: %d bytes is too large for the cloud", product.id, name, len(data))
                continue
            self.client.put_media(product.id, name, ctype, sha, data)
            uploaded += 1
        return uploaded

    def _upload_media(self, remote: dict[str, str]) -> int:
        uploaded = 0
        try:
            products = sorted(self.store.list_products(), key=lambda p: p.updated_at, reverse=True)
        except Exception:
            products = []
        for product in products[:MEDIA_PRODUCTS]:
            if product.status in ("ready", "live"):
                try:
                    uploaded += self.upload_product_media(product, remote)
                except CloudError as exc:
                    log.warning("product media upload failed for %s: %s", product.id, exc)
        recent = sorted(self.store.list(), key=lambda i: i.updated_at, reverse=True)[:MEDIA_ITEMS]
        for item in recent:
            for name, path, ctype in media_files(item):
                sha = _sha(path)
                if remote.get(f"{item.id}/{name}") == sha:
                    continue
                data_path = path
                if ctype == "video/mp4":
                    cache = self.store.item_dir(item.id) / "cloud"
                    cache.mkdir(parents=True, exist_ok=True)
                    data_path = web_preview(path, cache / name)
                data = data_path.read_bytes()
                if len(data) > MAX_UPLOAD:
                    log.warning("skipping %s/%s: %d bytes is too large for the cloud", item.id, name, len(data))
                    continue
                self.client.put_media(item.id, name, ctype, sha, data)
                uploaded += 1
        return uploaded
