"""The animated series: the LLM writes a short episode; voices, the 3D scene, score and the reel are made on this
machine (video/cartoon.py), so an episode costs ~1 small LLM call and no video credits. Finished episodes enter the
pipeline at EDITED and are published like any other video."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from ..models import ContentItem, Episode, Idea, Packaging, SocialMeta, Stage, YouTubeMeta
from ..notify import Notice

log = logging.getLogger(__name__)


def packaging_for(ep: Episode, hashtags: list[str], ai_disclosure: bool) -> Packaging:
    tags = list(dict.fromkeys(h.strip().lstrip("#").replace(" ", "") for h in [*ep.hashtags, *hashtags] if h.strip().lstrip("#")))
    caption = f"{ep.caption.strip()}\n\n{ep.question.strip()} 👇".strip()
    description = (f"{caption}\n\nReal fact: {ep.fact.strip()} {ep.fact_detail.strip()}"
                   + ("\n\nAnimated with AI tools." if ai_disclosure else ""))
    return Packaging(youtube=YouTubeMeta(title=ep.title.strip()[:100], description=description[:5000], tags=tags[:30], alt_titles=[]),
                     instagram=SocialMeta(caption=caption, hashtags=tags[:12]), tiktok=SocialMeta(caption=caption, hashtags=tags[:6]))


class CartoonFlow:
    def cartoon_renderer(self):
        from ..video.cartoon import CartoonRenderer
        return CartoonRenderer(self.config.cartoon)

    def cartoons_today(self) -> int:
        today = datetime.now(UTC).date()
        return sum(1 for i in self.store.list() if i.kind == "cartoon" and i.created_at.date() == today and i.stage != Stage.FAILED)

    def write_episode(self, topic: str = "") -> Episode:
        ep, _ = self._written_episode(topic)
        return ep

    def _written_episode(self, topic: str = "") -> tuple[Episode, str | None]:
        """Write an episode; fact-check it and rewrite once if needed. Returns (episode, unresolved fact issues)."""
        cc = self.config.cartoon
        recent = "; ".join([f"{i.idea.title} ({i.idea.angle})" for i in self.store.list() if i.kind == "cartoon"][-8:])
        with self.tracer.span("cartoon.write", None) as span:
            ep = self.episodes.write(cc.series, cc.cast, topic, recent, self.lessons())
            span.detail = ep.title
        if not cc.factcheck:
            return ep, None
        for attempt in (1, 2):
            with self.tracer.span("cartoon.factcheck", None) as span:
                check = self.fact_checker.check_episode(ep)
                bad = [c for c in check.claims if c.verdict != "solid"]
                span.detail = f"{check.overall}: {len(bad)} claim(s) to fix" if bad else check.overall
            if check.overall == "pass" and not any(c.verdict == "wrong" for c in bad):
                return ep, None
            notes = "\n".join(f"- {c.claim} [{c.verdict}]: {c.note}" for c in bad) or "- the checker asked for fixes"
            if attempt == 2:
                return ep, notes
            with self.tracer.span("cartoon.rewrite", None) as span:
                ep = self.episodes.write(cc.series, cc.cast, topic, recent, self.lessons(), fixes=notes)
                span.detail = ep.title
        return ep, None

    def make_cartoon(self, topic: str = "", episode: Episode | None = None) -> ContentItem:
        """Write (unless given), voice, render and score one episode; it lands at EDITED, ready to publish."""
        cc = self.config.cartoon
        ep, doubts = (episode, None) if episode else self._written_episode(topic)
        item = ContentItem(channel=self.config.channel.name, kind="cartoon", render_phase="final",
                           idea=Idea(title=ep.title, hook=ep.hook, angle=ep.fact, pillar="cartoon",
                                     why_it_will_perform=f"{cc.series}: a recurring character series",
                                     fact_check_notes=ep.fact_detail, predicted_score=0, timely_for_hours=0))
        self.store.save(item)
        work = self.store.item_dir(item.id) / "cartoon"
        work.mkdir(parents=True, exist_ok=True)
        (work / "script.json").write_text(ep.model_dump_json(indent=1), "utf-8")
        try:
            with self.tracer.span("cartoon.render", item.id) as span:
                result = self.cartoon_renderer().produce(ep, work)
                span.detail = f"{result.duration:.1f}s, {len(result.timeline['lines'])} lines"
        except Exception as exc:
            item.error = f"cartoon: {exc}"[:500]
            item.move(Stage.FAILED, item.error[:300])
            self.store.save(item)
            raise
        item.packaging = packaging_for(ep, cc.hashtags, self.config.publish.ai_disclosure)
        item.final_video, item.thumbnail, item.cover, item.cover_time_s = str(result.video), str(result.cover), str(result.cover), 1.2
        if doubts:                     # the autopilot holds it for a human instead of publishing it
            item.attention = f"fact-check still has doubts after a rewrite:\n{doubts}"[:1000]
        item.move(Stage.EDITED, f"{cc.series} episode, rendered locally ({result.duration:.0f}s)")
        self.store.save(item)
        self.notify(Notice(kind="info", title=f"New episode ready: {ep.title}", item_id=item.id, image=item.thumbnail,
                           lines=[ep.hook, f"Real fact: {ep.fact}"]))
        return item
