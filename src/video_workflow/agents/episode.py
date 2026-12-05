from __future__ import annotations

from ..models import Episode
from .base import Agent, load_prompt


class EpisodeWriter(Agent):
    role = "head writer of a hit animated short-form science series"
    task = "episode"

    def write(self, series: str, cast: str, topic: str = "", recent: str = "", lessons: str = "", fixes: str = "") -> Episode:
        prompt = load_prompt("episode").substitute(
            series=series, cast=cast, topic=f"This episode's topic: {topic}." if topic else
            "Pick the topic yourself: one jaw-dropping, well-established fact our audience has not heard from us.",
            recent=recent or "—", lessons=lessons or "—")
        if fixes:
            prompt += ("\n\nA fact-checker flagged the previous draft. Keep what worked, fix every point below "
                       "(soften or replace the claim; never keep a wrong one):\n" + fixes)
        return self.ask(prompt, Episode)
