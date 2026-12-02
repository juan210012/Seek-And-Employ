"""Cheap rules applied before LLM scoring. Excluded jobs are kept and shown in the
web UI's Excluded view, just never sent to the LLM."""

from __future__ import annotations

import re
import unicodedata

from .models import JobPosting
from .text import french_required_by_text, mentions_remote

# Region names that say nothing about the city ("Canada, ON", "Quebec").
REGION_WORDS = {
    "canada", "can", "ca", "on", "ontario", "qc", "que", "quebec", "bc", "ab", "alberta",
    "british columbia", "mb", "manitoba", "sk", "saskatchewan", "ns", "nova scotia",
    "nb", "new brunswick", "nl", "newfoundland and labrador", "pe", "prince edward island",
    "remote", "multiple locations", "various locations",
}

# Patterns matching explicit minimum years of experience requirements.
# For ranges like "5-10 years", captures the lower bound (5) so 5-10 isn't treated as 10+.
_YEARS_PATTERNS = (
    re.compile(
        r"\b(?:minimum(?:\s+of)?|at\s+least|over|more\s+than|requires?|requiring|with|have|possess)\s+"
        r"(\d{1,2})\s*(?:\+|plus|\s*(?:-|to|–|—)\s*\d{1,2})?\s*years?(?:\s+of)?\s+"
        r"(?:[\w/,-]+\s+){0,6}?(?:experience|background|developing|engineering|working|in\s+[\w-]+)",
        re.I,
    ),
    re.compile(
        r"(?:^|[\n•\-\*]|experience\s*[:\-])\s*(\d{1,2})\s*(?:\+|plus|\s*(?:-|to|–|—)\s*\d{1,2})\s*years?(?:\s+of)?\s*"
        r"(?:(?:[\w/,-]+\s+){0,5}?(?:experience|background|in\s+software|in\s+backend|in\s+engineering|in\s+development|in\s+it\b|in\s+tech|in\s+[\w-]+)|$)",
        re.I | re.M,
    ),
    re.compile(
        r"\b(\d{1,2})\s*(?:\+|plus|\s*(?:-|to|–|—)\s*\d{1,2})\s*years?(?:\s+of)?\s+"
        r"(?:relevant|professional|hands-on|progressive|proven|industry|software|backend|full[\s-]?stack|engineering|development|related|work|technical|direct|demonstrated)?\s*"
        r"(?:[\w/,-]+\s+){0,3}?experience\b",
        re.I,
    ),
)

_COMPANY_AGE_HINTS = (
    "in business", "serving ", "heritage", "legacy", "founded", "established",
    "history of", "track record of", "for over ", "trusted for",
    "customers for", "clients for", "canadians for", "industry leader for",
    "operating for", "ago", "since 19", "since 20",
)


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


def is_company_blocked(company: str | None, source_name: str | None,
                       blocked_companies: list[str] | None) -> bool:
    """True when company or source_name matches any blacklisted entry (substring, case-insensitive)."""
    if not blocked_companies:
        return False
    haystacks = [normalize(x) for x in (company, source_name) if x]
    if not haystacks:
        return False
    for entry in blocked_companies:
        needle = normalize(entry).strip()
        if needle and any(needle in h for h in haystacks):
            return True
    return False


def max_required_years_in_text(text: str | None) -> int | None:
    """Extracts the highest realistic minimum years-of-experience requirement (1..25)
    mentioned in a job description, ignoring company-history phrasing."""
    if not text:
        return None
    highest: int | None = None
    for pat in _YEARS_PATTERNS:
        for m in pat.finditer(text):
            years = int(m.group(1))
            if not (1 <= years <= 25):
                continue
            # Check surrounding window to avoid matching company-age boilerplate.
            start = max(0, m.start() - 60)
            end = min(len(text), m.end() + 40)
            ctx = text[start:end].lower()
            if any(hint in ctx for hint in _COMPANY_AGE_HINTS):
                continue
            if highest is None or years > highest:
                highest = years
    return highest


def required_years_exceeded(text: str | None, max_years: int | None) -> bool:
    """True when a posting explicitly requires more than `max_years` years of experience."""
    if not max_years or max_years <= 0:
        return False
    req = max_required_years_in_text(text)
    return req is not None and req > max_years


def exclusion_reason(
    job: JobPosting,
    allowed_places: list[str],
    countries: list[str] | None = None,
    travel_ok: bool = False,
    blocked_companies: list[str] | None = None,
    max_required_years: int | None = None,
    source_name: str | None = None,
    exclude_french: bool = False,
) -> str | None:
    """Returns an exclusion reason code ('company', 'country', 'location',
    'french', 'experience') when a job should be excluded before scoring, else None."""
    if is_company_blocked(job.company, source_name, blocked_companies):
        return "company"
    if countries and job.country and \
            job.country.lower() not in {c.lower() for c in countries}:
        return "country"
    if not (travel_ok or not job.location or not allowed_places):
        places = [normalize(p).strip() for p in job.location.split(";") if p.strip()]
        allowed = [normalize(a) for a in allowed_places]
        in_area = any(a in place for place in places for a in allowed)
        if not in_area and not any(_is_region_only(place) for place in places) and not (
            mentions_remote(job.title) or mentions_remote(job.location) or
            mentions_remote(job.description_text)
        ):
            return "location"
    if exclude_french and french_required_by_text(job.title, job.description_text or ""):
        return "french"
    if required_years_exceeded(job.description_text, max_required_years):
        return "experience"
    return None
