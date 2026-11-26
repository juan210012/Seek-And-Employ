"""Data passed between scrapers and the pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import Enum


@dataclass
class JobStub:
    """A row from a site's job listing: cheap to get, enough to deduplicate."""

    external_id: str
    title: str
    url: str
    location: str | None = None
    meta: dict = field(default_factory=dict)  # scraper-private data, e.g. API paths


@dataclass
class JobPosting:
    """A job's full details, fetched once when it is first seen."""

    external_id: str
    title: str
    url: str
    company: str | None = None
    location: str | None = None
    department: str | None = None
    employment_type: str | None = None
    posted_date: date | None = None
    closing_date: date | None = None
    closing_date_source: str | None = None  # field | regex | llm
    salary_text: str | None = None
    country: str | None = None  # as the site names it, e.g. "Canada" or "CA"
    description_text: str = ""
    meta: dict = field(default_factory=dict)


class LiveStatus(str, Enum):
    LIVE = "live"
    DEAD = "dead"
    UNKNOWN = "unknown"  # network error, rate limit, 5xx: never closes a job
