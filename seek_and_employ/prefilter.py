"""Cheap rules applied before LLM scoring. Excluded jobs are kept and shown in the
web UI's Excluded view, just never sent to the LLM."""

from __future__ import annotations

import re
import unicodedata

from .models import JobPosting
from .text import mentions_remote

# Region names that say nothing about the city ("Canada, ON", "Quebec").
REGION_WORDS = {
    "canada", "can", "ca", "on", "ontario", "qc", "que", "quebec", "bc", "ab", "alberta",
    "british columbia", "mb", "manitoba", "sk", "saskatchewan", "ns", "nova scotia",
    "nb", "new brunswick", "nl", "newfoundland and labrador", "pe", "prince edward island",
    "remote", "multiple locations", "various locations",
}


def normalize(text: str) -> str:
    """Lowercase without accents: "Montréal" -> "montreal"."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower()


def _is_region_only(place: str) -> bool:
    words = [w.strip() for w in re.split(r"[,/]", place) if w.strip()]
    # "Quebec, QC" / "Quebec, Quebec" is Quebec City, not the province.
    if len(words) >= 2 and words[0] == "quebec":
        return False
    return bool(words) and all(w in REGION_WORDS or re.fullmatch(r"[a-z]\d[a-z] ?\d[a-z]\d", w)
                               for w in words)


def exclusion_reason(job: JobPosting, allowed_places: list[str],
                     countries: list[str] | None = None, travel_ok: bool = False) -> str | None:
    """Returns 'country' when the source limits countries and the job is elsewhere,
    'location' when every job location is outside the allowed area and nothing in
    the posting suggests remote work. Otherwise None (score it)."""
    if countries and job.country and \
            job.country.lower() not in {c.lower() for c in countries}:
        return "country"
    if travel_ok or not job.location or not allowed_places:
        return None
    places = [normalize(p).strip() for p in job.location.split(";") if p.strip()]
    allowed = [normalize(a) for a in allowed_places]
    if any(a in place for place in places for a in allowed):
        return None
    # "Canada, ON" or "Quebec" could be anywhere, including the allowed area.
    if any(_is_region_only(place) for place in places):
        return None
    if mentions_remote(job.title) or mentions_remote(job.location) or \
            mentions_remote(job.description_text):
        return None
    return "location"
