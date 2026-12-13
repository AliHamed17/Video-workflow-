"""WhatsApp Cloud API: approvals on your phone, notices, and the customers who message the shop.

* Sending (``WhatsAppClient``): text, image, reply buttons (Approve / Reject, up to 3), product messages from the
  Meta catalog, and templates. Outside the 24-hour window (they haven't written to the business number for a
  day) WhatsApp only delivers an approved template, so every notice falls back to ``shop.whatsapp.template``.
* ``WhatsAppNotifier`` plugs into notify.py: add ``whatsapp`` to ``notify.channels``.
* Receiving (the webhook, on the cloud dashboard at ``/api/whatsapp``): ``verify_challenge`` answers Meta's
  subscription check, ``valid_signature`` proves a call came from Meta (``X-Hub-Signature-256``, an HMAC of
  the body with the app secret), ``parse_events`` reads messages, and ``commands_for`` turns them into worker
  commands: your button taps / "approve <id>" become approvals, a customer's message reaches you as a lead.

Setup: developers.facebook.com → your app → WhatsApp → API setup (phone number id, a permanent system-user
token with whatsapp_business_messaging), Configuration → Webhook: ``<dashboard>/api/whatsapp`` with your
verify token, subscribed to ``messages``. See docs/SHOP.md.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

import httpx

from .. import net

log = logging.getLogger(__name__)

REENGAGE = {131047, 470}      # more than 24 h since they wrote: only a template is delivered
ID_RE = r"([0-9a-f]{4,12})"
APPROVE_WORDS = ("approve", "publish", "✅")
REJECT_WORDS = ("reject", "🗑️", "🗑", "❌")


class WhatsAppError(RuntimeError):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


def digits(phone: str | None) -> str:
    return re.sub(r"\D", "", str(phone or ""))


def order_link(number: str, text: str) -> str:
    """A wa.me link that opens a chat with the shop, the message already typed."""
    return f"https://wa.me/{digits(number)}?text={quote(text)}"


def one_line(text: str, limit: int = 900) -> str:
    """Template parameters can't hold newlines, tabs or runs of spaces."""
    flat = re.sub(r"\s*\n\s*", " · ", text.strip())
    return re.sub(r"[\t ]{2,}", " ", flat)[:limit]


class WhatsAppClient:
    def __init__(self, token: str, phone_number_id: str, version: str = "v25.0", http: httpx.Client | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.token, self.phone_id, self.version = token, phone_number_id, version
        self.http = http or net.default_client()
        self.sleep = sleep

    @property
    def base(self) -> str:
        return f"https://graph.facebook.com/{self.version}/{self.phone_id}"

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    @staticmethod
    def _result(resp: httpx.Response, what: str) -> dict:
        try:
            body = resp.json()
        except ValueError:
            body = {}
        err = (body or {}).get("error") if isinstance(body, dict) else None
        if resp.status_code >= 400 or err:
            err = err or {}
            code = err.get("code")
            detail = (err.get("error_data") or {}).get("details") or err.get("message") or resp.text[:300]
            raise WhatsAppError(f"WhatsApp {what}: HTTP {resp.status_code} ({code}) {detail}",
                                int(code) if str(code).isdigit() else None)
        return body if isinstance(body, dict) else {}

    def send(self, to: str, payload: dict, what: str = "send") -> str:
        body = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": digits(to), **payload}
        resp = net.send(self.http, "POST", f"{self.base}/messages", json=body, headers=self._headers(),
                        idempotent=False, sleep=self.sleep)
        data = self._result(resp, what)
        return str(((data.get("messages") or [{}])[0]).get("id", ""))

    def text(self, to: str, body: str, preview_url: bool = True) -> str:
        return self.send(to, {"type": "text", "text": {"body": body[:4096], "preview_url": preview_url}}, "text")

    def image(self, to: str, *, link: str | None = None, media_id: str | None = None, caption: str = "") -> str:
        image = {"id": media_id} if media_id else {"link": link}
        if caption:
            image["caption"] = caption[:1024]
        return self.send(to, {"type": "image", "image": image}, "image")

    def buttons(self, to: str, body: str, buttons: list[tuple[str, str]], *, image_id: str | None = None,
                image_link: str | None = None, footer: str = "") -> str:
        interactive: dict = {"type": "button", "body": {"text": body[:1024]}, "action": {"buttons": [
            {"type": "reply", "reply": {"id": bid[:256], "title": title[:20]}} for bid, title in buttons[:3]]}}
        if image_id or image_link:
            interactive["header"] = {"type": "image", "image": {"id": image_id} if image_id else {"link": image_link}}
        if footer:
            interactive["footer"] = {"text": footer[:60]}
        return self.send(to, {"type": "interactive", "interactive": interactive}, "buttons")

    def product(self, to: str, catalog_id: str, retailer_id: str, body: str = "", footer: str = "") -> str:
        """One catalog product as a WhatsApp card (needs the catalog linked to the WhatsApp account)."""
        interactive: dict = {"type": "product", "action": {"catalog_id": catalog_id,
                                                           "product_retailer_id": retailer_id}}
        if body:
            interactive["body"] = {"text": body[:1024]}
        if footer:
            interactive["footer"] = {"text": footer[:60]}
        return self.send(to, {"type": "interactive", "interactive": interactive}, "product")

    def template(self, to: str, name: str, language: str = "en_US", params: list[str] | None = None) -> str:
        template: dict = {"name": name, "language": {"code": language}}
        if params:
            template["components"] = [{"type": "body", "parameters": [
                {"type": "text", "text": one_line(p)} for p in params]}]
        return self.send(to, {"type": "template", "template": template}, f"template {name}")

    def upload(self, path: str | Path, mime: str = "image/jpeg") -> str:
        data = Path(path).read_bytes()      # in memory, so a retry sends the whole file again
        resp = net.send(self.http, "POST", f"{self.base}/media", headers=self._headers(),
                        data={"messaging_product": "whatsapp", "type": mime},
                        files={"file": (Path(path).name, data, mime)}, idempotent=False, sleep=self.sleep)
        return str(self._result(resp, "upload").get("id", ""))

    def check(self) -> dict:
        """The business number's own record (a read-only connection check)."""
        resp = net.send(self.http, "GET", self.base, headers=self._headers(), sleep=self.sleep,
                        params={"fields": "display_phone_number,verified_name,quality_rating"})
        return self._result(resp, "check")


def buttons_for(action: str, item_id: str) -> list[tuple[str, str]]:
    if action == "shop":
        return [(f"shop_approve:{item_id}", "✅ Publish"), (f"shop_reject:{item_id}", "🗑️ Reject")]
    if action == "final":
        return [(f"final:{item_id}", "🎬 Render final"), (f"reject:{item_id}", "🗑️ Reject")]
    return [(f"approve:{item_id}", "✅ Approve"), (f"reject:{item_id}", "🗑️ Reject")]


class WhatsAppNotifier:
    """Notices to the owner's WhatsApp; approvals come with reply buttons."""

    name = "whatsapp"

    def __init__(self, client: WhatsAppClient, owner: str, template: str = "", language: str = "en_US"):
        self.client, self.owner = client, digits(owner)
        self.template, self.language = template, language

    @staticmethod
    def body(notice) -> str:
        from ..notify import ICONS
        lines = [f"*{ICONS.get(notice.kind, '')} {notice.title}*".replace("* ", "*", 1), *notice.lines]
        lines += [f"{label}: {url}" for label, url in notice.links]
        if notice.item_id and not notice.actions:
            lines.append(f"ref {notice.item_id}")
        return "\n".join(line for line in lines if line)

    def send(self, notice) -> None:
        text = self.body(notice)
        try:
            image_id = None
            if notice.image and Path(notice.image).exists():
                try:
                    image_id = self.client.upload(notice.image)
                except WhatsAppError as exc:
                    log.info("whatsapp image upload failed (%s): sending text only", exc)
            if notice.actions and notice.item_id:
                self.client.buttons(self.owner, text, buttons_for(notice.action, notice.item_id), image_id=image_id,
                                    footer=f"ref {notice.item_id}")
            elif image_id:
                self.client.image(self.owner, media_id=image_id, caption=text)
            else:
                self.client.text(self.owner, text)
        except WhatsAppError as exc:
            if exc.code not in REENGAGE or not self.template:
                raise
            summary = text.replace("*", "")
            if notice.actions and notice.item_id:
                verb = "approve" if notice.action != "final" else "final"
                summary += f" — reply '{verb} {notice.item_id}' or 'reject {notice.item_id}'"
            self.client.template(self.owner, self.template, self.language, [summary])


# ---- the webhook ------------------------------------------------------------------------------

def verify_challenge(params: dict[str, str], verify_token: str | None) -> str | None:
    """Meta's GET ?hub.mode=subscribe&hub.verify_token=...&hub.challenge=... → the challenge, if ours."""
    if not verify_token or params.get("hub.mode") != "subscribe":
        return None
    sent = params.get("hub.verify_token", "")
    return params.get("hub.challenge") if hmac.compare_digest(sent, verify_token) else None


def valid_signature(body: bytes, header: str | None, app_secret: str | None) -> bool:
    if not app_secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(header.removeprefix("sha256="), expected)


@dataclass
class Inbound:
    kind: str                 # text | button | order | media | other
    sender: str               # the customer's number (digits)
    name: str = ""
    text: str = ""
    button: str = ""          # a reply button's id / a template quick reply's payload
    message_id: str = ""
    at: str = ""
    items: list[dict] = field(default_factory=list)   # cart order: product_retailer_id, quantity, item_price


def parse_events(payload: dict) -> list[Inbound]:
    out: list[Inbound] = []
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            names = {c.get("wa_id"): (c.get("profile") or {}).get("name", "") for c in value.get("contacts") or []}
            for m in value.get("messages") or []:
                kind, text, button, items = m.get("type", "other"), "", "", []
                if kind == "text":
                    text = (m.get("text") or {}).get("body", "")
                elif kind == "interactive":
                    inter = m.get("interactive") or {}
                    reply = inter.get("button_reply") or inter.get("list_reply") or {}
                    kind, button, text = "button", reply.get("id", ""), reply.get("title", "")
                elif kind == "button":       # a template's quick reply
                    btn = m.get("button") or {}
                    button, text = btn.get("payload", ""), btn.get("text", "")
                elif kind == "order":
                    order = m.get("order") or {}
                    items, text = list(order.get("product_items") or []), order.get("text", "")
                elif kind in ("image", "video", "audio", "document", "sticker"):
                    text, kind = (m.get(kind) or {}).get("caption", ""), "media"
                else:
                    kind = "other"
                sender = digits(m.get("from"))
                out.append(Inbound(kind=kind, sender=sender, name=names.get(m.get("from"), ""), text=text[:2000],
                                   button=button, message_id=m.get("id", ""), at=str(m.get("timestamp", "")),
                                   items=items))
    return out


def owner_command(event: Inbound) -> tuple[str, str | None, dict] | None:
    """The owner's button tap or typed reply → (action, id, args) for the command queue."""
    if event.button:
        verb, _, ref = event.button.partition(":")
        if verb == "shop_approve" and ref:
            return "shop", ref, {"op": "approve"}
        if verb == "shop_reject" and ref:
            return "shop", ref, {"op": "reject"}
        if verb in ("approve", "final", "reject") and ref:
            return verb, ref, {}
    words = event.text.strip().lower().split()
    if not words or len(words) > 3:      # commands are short: "approve 3f9a2c", "reject 3f9a2c", "shop"
        return None
    ref = next((w for w in words[1:] if re.fullmatch(ID_RE, w)), None)
    if words[0] in APPROVE_WORDS:
        return "shop", ref, {"op": "approve"}     # no id: the one product waiting, if only one is
    if words[0] in REJECT_WORDS:
        return ("shop", ref, {"op": "reject"}) if ref else ("shop", None, {"op": "help"})
    if words[0] in ("shop", "status", "products", "help", "?"):
        return "shop", None, {"op": "status"}
    return None


def product_ref(text: str) -> str | None:
    """The product a customer means: the 'ref abc123' our order links put in the message."""
    m = re.search(r"\bref[:#\s]+" + ID_RE + r"\b", text.lower())
    return m.group(1) if m else None


def commands_for(events: list[Inbound], owner: str | None) -> list[tuple[str, str | None, dict]]:
    """What the worker should do about a webhook delivery."""
    out = []
    owner = digits(owner)
    for e in events:
        if owner and e.sender == owner and not e.items:
            out.append(owner_command(e) or ("shop", None, {"op": "help"}))
            continue
        if e.kind == "other" and not e.text:
            continue
        ref = (e.items[0].get("product_retailer_id") if e.items else None) or product_ref(e.text)
        out.append(("shop", ref, {"op": "message", "from": e.sender, "name": e.name[:80], "text": e.text,
                                  "kind": e.kind, "items": e.items[:20], "at": e.at, "message_id": e.message_id}))
    return out
