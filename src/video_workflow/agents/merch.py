"""The shop's two writers: a merch strategist that turns trends and upcoming moments into product ideas,
and an IP reviewer that screens every idea before anything is made or listed."""

from __future__ import annotations

from ..models import (
    FILAMENT_COLORS,
    PRINT_TEMPLATES,
    TEE_MOTIFS,
    TEE_PALETTES,
    TEE_STYLES,
    IPReviews,
    PrintIdea,
    ProductIdeas,
    TeeIdea,
)
from .base import Agent, load_prompt


class ShopAgent(Agent):
    """Shop roles get the shop's brief, not the video channel's."""

    @property
    def system(self) -> str:
        ch, shop = self.config.channel, self.config.shop
        return load_prompt("shop_system").substitute(
            role=self.role,
            brand=shop.brand or ch.name,
            niche=shop.niche or ch.audience,
            currency=shop.currency,
            channel_name=ch.name,
            channel_niche=ch.niche,
            audience=ch.audience,
            banned=", ".join([*ch.banned_topics, *shop.banned]) or "nothing beyond the standards below",
        )


class MerchStrategist(ShopAgent):
    role = "merch strategist and product designer"
    task = "merch"

    def ideas(self, *, today: str, trends: list[str], moments: list[str], recent: list[str],
              lessons: list[str], tees: int, prints: int) -> ProductIdeas:
        shop = self.config.shop
        templates = [t for t in shop.print3d.templates if t in PRINT_TEMPLATES] or list(PRINT_TEMPLATES)
        prompt = load_prompt("merch").substitute(
            today=today,
            trends="\n".join(f"- {t}" for t in trends) or "- (no live signals today: use the moments and evergreen gifts)",
            moments="\n".join(f"- {m}" for m in moments) or "- (nothing in the next weeks: evergreen ideas)",
            recent="\n".join(f"- {r}" for r in recent) or "- (nothing yet)",
            lessons="\n".join(f"- {x}" for x in lessons) or "- (no history yet)",
            tees=tees, prints=prints,
            motifs=", ".join(TEE_MOTIFS), styles=", ".join(TEE_STYLES), palettes=", ".join(TEE_PALETTES),
            templates=", ".join(templates), colors=", ".join(FILAMENT_COLORS),
            tee_min=f"{shop.tee.min_price:.2f}", tee_max=f"{shop.tee.max_price:.2f}",
            print_min=f"{shop.print3d.min_price:.2f}", print_max=f"{shop.print3d.max_price:.2f}",
            currency=shop.currency,
        )
        return self.ask(prompt, ProductIdeas)


def describe(index: int, idea: TeeIdea | PrintIdea) -> str:
    tags = ", ".join(idea.tags[:13])
    if isinstance(idea, TeeIdea):
        words = f"slogan “{idea.slogan}”" + (f", subline “{idea.subline}”" if idea.subline else "")
        return f"{index}. [t-shirt] {idea.title} | {words} | {idea.description} | tags: {tags}"
    words = f"lettering “{idea.text}”" if idea.text else "no lettering"
    return f"{index}. [3D print: {idea.template.replace('_', ' ')}] {idea.title} | {words} | {idea.description} | tags: {tags}"


class IPChecker(ShopAgent):
    role = "IP and marketplace-policy reviewer"
    task = "ipcheck"

    def review(self, ideas: list[TeeIdea | PrintIdea], flags: dict[int, list[str]] | None = None) -> IPReviews:
        flags = flags or {}
        flagged = "; ".join(f"#{i}: {', '.join(words)}" for i, words in sorted(flags.items())) or "nothing"
        prompt = load_prompt("ipcheck").substitute(
            ideas="\n".join(describe(i, idea) for i, idea in enumerate(ideas)), flags=flagged)
        return self.ask(prompt, IPReviews)
