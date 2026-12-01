"""Orders the scoring queue: high / medium / low from resume keywords.

The LLM still scores every job eventually; priority only decides which jobs go
first, and settings `scoring.priorities` decides which levels get scored at all.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .prefilter import normalize

LEVELS = ("high", "medium", "low")


def _pattern(keywords: list[str]) -> re.Pattern | None:
    """Whole-word alternation; a trailing * makes a keyword a word stem."""
    parts = []
    for kw in keywords:
        kw = normalize(kw).strip()
        if kw.endswith("*"):
            parts.append(r"\b" + re.escape(kw[:-1]))
        elif kw:
            parts.append(r"\b" + re.escape(kw) + r"\b")
    return re.compile("|".join(parts)) if parts else None


@dataclass
class Prioritizer:
    title_high: re.Pattern | None
    title_medium: re.Pattern | None
    title_low: re.Pattern | None
    resume_keywords: list[tuple[str, re.Pattern]] = field(default_factory=list)
    medium_hits: int = 5
    high_hits: int = 9

    @classmethod
    def from_settings(cls, settings: dict) -> Prioritizer:
        cfg = settings.get("priority") or {}
        return cls(
            title_high=_pattern(cfg.get("title_high", [])),
            title_medium=_pattern(cfg.get("title_medium", [])),
            title_low=_pattern(cfg.get("title_low", [])),
            resume_keywords=[(kw, _pattern([kw])) for kw in cfg.get("resume_keywords", [])],
            medium_hits=cfg.get("medium_keyword_hits", 5),
            high_hits=cfg.get("high_keyword_hits", 9),
        )

    def classify(self, title: str, description: str) -> tuple[str, str]:
        """Returns (level, reason)."""
        t = normalize(title)

        def found(pat):
            m = pat.search(t) if pat else None
            return m.group(0) if m else None

        if (low := found(self.title_low)):
            return "low", f"title: {low!r} (different track)"

        d = normalize(description) if description else ""
        hits = [kw for kw, pat in self.resume_keywords if pat.search(d)] if d else []
        summary = f"{len(hits)} resume keywords"

        if (high := found(self.title_high)):
            return "high", f"title: {high!r}; {summary}"
        medium = found(self.title_medium)
        if medium and len(hits) >= self.high_hits:
            return "high", f"title: {medium!r}; {summary}"
        if medium:
            return "medium", f"title: {medium!r}; {summary}"
        if len(hits) >= self.medium_hits:
            return "medium", f"{summary}: {', '.join(hits[:6])}"
        return "low", summary
