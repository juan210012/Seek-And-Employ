"""Greenhouse job boards (boards.greenhouse.io/<board> or job-boards.greenhouse.io/<board>),
via Greenhouse's public Job Board API.

The list call with `content=true` returns full HTML descriptions in one request,
and a removed posting returns 404.
"""

from __future__ import annotations

import html
from collections.abc import Iterator
from datetime import date
from urllib.parse import urlparse

import requests

from ..models import JobPosting, JobStub, LiveStatus
from ..text import html_to_text, parse_deadline, parse_salary
from .base import BaseScraper, register

API = "https://boards-api.greenhouse.io/v1/boards"


@register("greenhouse")
class GreenhouseScraper(BaseScraper):
    def __init__(self, config: dict, **kwargs):
        super().__init__(config, **kwargs)
        self.board = config.get("board") or config.get("slug") or _board_from_url(config.get("url", ""))
        if not self.board:
            raise ValueError(f"{self.name}: greenhouse source needs 'board' (or a board URL)")
        self.company = config.get("company", self.name)
        self._items: dict[str, dict] = {}

    def list_jobs(self) -> Iterator[JobStub]:
        resp = self.request("GET", f"{API}/{self.board}/jobs", params={"content": "true"})
        resp.raise_for_status()
        jobs = (resp.json() or {}).get("jobs") or []
        self.expected_total = len(jobs)
        for job in jobs:
            ext_id = str(job["id"])
            self._items[ext_id] = job
            loc = (job.get("location") or {}).get("name")
            yield JobStub(
                external_id=ext_id,
                title=job.get("title", ""),
                url=job.get("absolute_url", ""),
                location=loc,
            )

    def fetch_detail(self, stub: JobStub) -> JobPosting:
        job = self._items.get(stub.external_id)
        if not job or "content" not in job:
            resp = self.request("GET", f"{API}/{self.board}/jobs/{stub.external_id}")
            resp.raise_for_status()
            job = resp.json()

        raw_html = html.unescape(job.get("content") or "")
        text = html_to_text(raw_html)
        depts = [d.get("name") for d in (job.get("departments") or []) if d.get("name")]
        offices = [o.get("name") for o in (job.get("offices") or []) if o.get("name")]
        loc = (job.get("location") or {}).get("name")
        if offices:
            combined = [loc] if loc else []
            for o in offices:
                if o not in combined:
                    combined.append(o)
            loc = "; ".join(combined)

        posted = _parse_date(job.get("first_published") or job.get("updated_at"))
        closing = parse_deadline(text)
        return JobPosting(
            external_id=stub.external_id,
            title=stub.title or job.get("title", ""),
            url=stub.url or job.get("absolute_url", ""),
            company=self.company,
            location=loc,
            department=", ".join(depts) or None,
            posted_date=posted,
            closing_date=closing,
            closing_date_source="regex" if closing else None,
            salary_text=parse_salary(text),
            country=infer_location_country(loc),
            description_text=text,
        )

    def is_live(self, url: str, meta: dict) -> LiveStatus:
        job_id = _job_id_from_url(url)
        if not job_id:
            return super().is_live(url, meta)
        try:
            resp = self.request("GET", f"{API}/{self.board}/jobs/{job_id}")
        except requests.RequestException:
            return LiveStatus.UNKNOWN
        if resp.status_code in (404, 410):
            return LiveStatus.DEAD
        return LiveStatus.LIVE if resp.status_code == 200 else LiveStatus.UNKNOWN


def _board_from_url(url: str) -> str:
    parts = [p for p in urlparse(url).path.strip("/").split("/") if p]
    return parts[0] if parts else ""


def _job_id_from_url(url: str) -> str | None:
    parts = [p for p in urlparse(url).path.strip("/").split("/") if p]
    if "jobs" in parts:
        idx = parts.index("jobs")
        if idx + 1 < len(parts) and parts[idx + 1].isdigit():
            return parts[idx + 1]
    return parts[-1] if parts and parts[-1].isdigit() else None


def _parse_date(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


_CA_HINTS = (
    "canada", "(can)", "toronto", "ontario", "vancouver", "montreal", "montréal",
    "ottawa", "calgary", "edmonton", "waterloo", "mississauga", "markham",
    "oakville", "north america", "americas", "global", "worldwide", "anywhere",
    ", on", ", bc", ", qc", ", ab",
)
_NON_CA_HINTS = (
    "united states", "usa", "u.s.", "remote us", "us - remote", "us remote",
    "remote - us", "remote, us", "; us", "new york", "san francisco", "seattle",
    "austin", "chicago", "boston", "los angeles", "washington, dc", "atlanta",
    "denver", "miami", "united kingdom", "london", "dublin", "ireland",
    "germany", "berlin", "munich", "france", "paris", "netherlands", "amsterdam",
    "spain", "madrid", "barcelona", "poland", "warsaw", "switzerland", "zurich",
    "india", "bengaluru", "bangalore", "singapore", "japan", "tokyo", "australia",
    "sydney", "melbourne", "brazil", "mexico", "israel", "tel aviv", "emea", "apac",
    "latam", "europe", "dach",
)


def infer_location_country(location: str | None) -> str | None:
    """Returns 'CA' if location includes Canada/Global, 'OTHER' if it explicitly
    names non-Canadian places without Canada, else None."""
    if not location:
        return None
    low = location.lower()
    if any(h in low for h in _CA_HINTS):
        return "CA"
    if any(h in low for h in _NON_CA_HINTS):
        return "OTHER"
    return None
