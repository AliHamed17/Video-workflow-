from __future__ import annotations

from ..models import Episode
from .base import Agent, load_prompt


class EpisodeWriter(Agent):
    role = "head writer of a hit animated short-form science series"
    task = "episode"

    def write(self, series: str, cast: str, topic: str = "", recent: str = "", lessons: str = "") -> Episode:
        prompt = load_prompt("episode").substitute(
            series=series, cast=cast, topic=f"This episode's topic: {topic}." if topic else
            "Pick the topic yourself: one jaw-dropping, well-established fact our audience has not heard from us.",
            recent=recent or "—", lessons=lessons or "—")
        return self.ask(prompt, Episode)
