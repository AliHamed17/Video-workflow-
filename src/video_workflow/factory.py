"""Wire a Pipeline together from config + secrets."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

from . import net
from .config import AppConfig, Secrets
from .llm import LLMRouter
from .notify import build_dispatcher
from .pipeline import Pipeline
from .publishers import (
    FacebookPublisher,
    InstagramPublisher,
    Publisher,
    TikTokPublisher,
    YouTubePublisher,
)
from .store import Store
from .video import Editor, VideoGenerator
from .video.handoff import HandoffGenerator
from .video.higgsfield_mcp import HiggsfieldMCPGenerator, MCPToolCaller
from .video.mock import MockGenerator
from .voice import build_voice

log = logging.getLogger(__name__)


def _s(secret) -> str | None:
    return secret.get_secret_value() if secret is not None else None


def balance_recorder(store: Store):
    """Remember the latest Higgsfield balance (shown in the dashboard, used by alerts)."""
    from datetime import UTC, datetime

    def record(credits: float, plan: str | None) -> None:
        store.kv_set("higgsfield_balance", {"credits": credits, "plan": plan,
                                            "at": datetime.now(UTC).isoformat()})
    return record


def build_generator(config: AppConfig, secrets: Secrets, name: str | None = None,
                    store: Store | None = None) -> VideoGenerator:
    name = name or config.video.generator
    if name == "mock":
        return MockGenerator(higgsfield=config.video.higgsfield)
    if name == "handoff":
        return HandoffGenerator(config.video, config.characters)
    if name == "stock":
        from .video.stock import StockGenerator
        return StockGenerator(_s(secrets.pexels_api_key))
    if name == "higgsfield_mcp":
        url, token = secrets.higgsfield_mcp_url, _s(secrets.higgsfield_mcp_token)
        return HiggsfieldMCPGenerator(config.video.higgsfield, config.video.aspect_ratio,
                                      caller_factory=lambda: MCPToolCaller(url, token),
                                      on_balance=balance_recorder(store) if store else None,
                                      video=config.video, characters=config.characters)
    raise ValueError(f"Unknown video generator {name!r}")


def build_publishers(config: AppConfig, secrets: Secrets, data_dir: Path) -> dict[str, Publisher]:
    pubs: dict[str, Publisher] = {}
    pc = config.publish
    wanted = set(pc.platforms)
    if config.shop.enabled and config.shop.promo.enabled:   # product promos post where the shop says
        wanted |= set(config.shop.promo.platforms)
    if "youtube" in wanted and secrets.youtube_client_id and secrets.youtube_refresh_token:
        pubs["youtube"] = YouTubePublisher(
            secrets.youtube_client_id, _s(secrets.youtube_client_secret) or "",
            _s(secrets.youtube_refresh_token), pc.youtube, pc.ai_disclosure)
    if "instagram" in wanted and secrets.instagram_access_token and secrets.instagram_user_id:
        pubs["instagram"] = InstagramPublisher(
            _s(secrets.instagram_access_token), secrets.instagram_user_id, pc.instagram,
            secrets.instagram_graph_host, secrets.instagram_graph_version,
            token_path=data_dir / "instagram.token.json")
    if "tiktok" in wanted and (secrets.tiktok_access_token or secrets.tiktok_refresh_token):
        pubs["tiktok"] = TikTokPublisher(
            secrets.tiktok_client_key, _s(secrets.tiktok_client_secret),
            _s(secrets.tiktok_access_token), _s(secrets.tiktok_refresh_token), pc.tiktok,
            pc.ai_disclosure, token_path=data_dir / "tiktok.token.json")
    if "facebook" in wanted and secrets.facebook_page_token and secrets.facebook_page_id:
        pubs["facebook"] = FacebookPublisher(_s(secrets.facebook_page_token), secrets.facebook_page_id, pc.facebook,
                                             pc.ai_disclosure, graph_version=secrets.instagram_graph_version)
    for missing in sorted(wanted - pubs.keys()):
        log.info("%s publisher not configured (missing credentials) — it will be skipped", missing)
    return pubs


def build_pipeline(config: AppConfig, secrets: Secrets | None = None, data_dir: str | Path = "data",
                   generator: str | None = None, with_publishers: bool = True) -> Pipeline:
    from .connections import load_secrets

    store = Store(data_dir)
    secrets = secrets or load_secrets(store)   # environment first, then accounts connected on the dashboard
    from .flows.experiments import apply_overrides
    apply_overrides(config, store)             # winners of A/B tests you adopted (undo on the Growth page)
    http = net.default_client()
    editor = Editor(config.video) if shutil.which("ffmpeg") else None
    return Pipeline(
        config=config,
        store=store,
        router=LLMRouter(config.llm, secrets),
        generator=build_generator(config, secrets, generator, store),
        editor=editor,
        publishers=build_publishers(config, secrets, store.data_dir) if with_publishers else {},
        notifier=build_dispatcher(config.notify, secrets, http, config.shop.whatsapp),
        voice=build_voice(config.video.voice, secrets, http),
        http=http,
        secrets=secrets,
        fallback_generator=build_fallback(config, secrets),
    )


def build_fallback(config: AppConfig, secrets: Secrets):
    """The renderer the autopilot uses when it can't afford Higgsfield (video.budget_fallback), if set up."""
    if config.video.budget_fallback == "stock" and secrets.pexels_api_key:
        from .video.stock import StockGenerator
        return StockGenerator(_s(secrets.pexels_api_key))
    return None


def refresh_connections(pipeline) -> list[str]:
    """Re-read the dashboard's connections (after a sync brought a new copy) and rebuild what uses them:
    publishers, notifications, voice and the LLM keys. Returns the fields that changed."""
    from .connections import FIELDS, load_secrets

    new = load_secrets(pipeline.store)
    old = pipeline.secrets or Secrets()

    def value(s, name):
        v = getattr(s, name, None)
        return v.get_secret_value() if hasattr(v, "get_secret_value") else v

    changed = [n for n in FIELDS if value(new, n) != value(old, n)]
    if not changed:
        return []
    config, store = pipeline.config, pipeline.store
    http = pipeline.http or net.default_client()
    pipeline.secrets = new
    if pipeline.publishers is not None:
        pipeline.publishers.clear()
        pipeline.publishers.update(build_publishers(config, new, store.data_dir))
    pipeline.notifier = build_dispatcher(config.notify, new, http, config.shop.whatsapp)
    pipeline.voice = build_voice(config.video.voice, new, http)
    pipeline.router.reset_secrets(new)
    pipeline.fallback_generator = build_fallback(config, new)
    if "pexels_api_key" in changed and getattr(pipeline.generator, "name", "") == "stock":
        pipeline.generator = build_generator(config, new, "stock", store)
    pipeline.tracer.event("connections.refresh", "ok", detail=f"{len(changed)} credential(s) updated from the dashboard")
    return changed


def build_cloud(pipeline, secrets: Secrets | None = None):
    """CloudSync for this worker, or None when VW_CLOUD_URL isn't set.

    Without VW_CLOUD_SECRET the worker sends a placeholder: in a cloud environment that saved the secret as a
    network secret for the dashboard's host, the network proxy puts the real one in its place.
    """
    from .cloud.sync import PROXY_SECRET, CloudClient, CloudSync

    secrets = secrets or Secrets()
    if not secrets.vw_cloud_url:
        return None
    sync = CloudSync(pipeline, CloudClient(secrets.vw_cloud_url, _s(secrets.vw_cloud_secret) or PROXY_SECRET))
    pipeline.cloud = sync          # the shop fetches / pushes product files through it
    return sync
