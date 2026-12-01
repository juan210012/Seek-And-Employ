"""Ashby job boards (jobs.ashbyhq.com/<board>), via Ashby's public Posting API.

One GET returns all active jobs with full descriptions, locations, workplace
type, and optional compensation summaries.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from urllib.parse import urlparse

import requests

from ..models import JobPosting, JobStub, LiveStatus
from ..text import html_to_text, parse_deadline, parse_salary
from .base import BaseScraper, register
from .greenhouse import infer_location_country

API = "https://api.ashbyhq.com/posting-api/job-board"


@register("ashby")
class AshbyScraper(BaseScraper):
    def __init__(self, config: dict, **kwargs):
        super().__init__(config, **kwargs)
        self.board = config.get("board") or config.get("slug") or _board_from_url(config.get("url", ""))
        if not self.board:
            raise ValueError(f"{self.name}: ashby source needs 'board' (or a board URL)")
        self.company = config.get("company", self.name)
        self._items: dict[str, dict] = {}
        self._live_ids: set[str] | None = None

    def list_jobs(self) -> Iterator[JobStub]:
        resp = self.request(
            "GET",
            f"{API}/{self.board}",
            params={"includeCompensation": "true"},
        )
        resp.raise_for_status()
        jobs = (resp.json() or {}).get("jobs") or []
        self.expected_total = len(jobs)
        self._live_ids = set()
        for job in jobs:
            if job.get("isListed") is False:
                continue
            ext_id = str(job["id"])
            self._items[ext_id] = job
            self._live_ids.add(ext_id)
            yield JobStub(
                external_id=ext_id,
                title=job.get("title", ""),
                url=job.get("jobUrl") or f"https://jobs.ashbyhq.com/{self.board}/{ext_id}",
                location=_locations(job),
            )

    def fetch_detail(self, stub: JobStub) -> JobPosting:
        job = self._items[stub.external_id]
        if job.get("descriptionHtml"):
            body = html_to_text(job["descriptionHtml"])
        else:
            body = (job.get("descriptionPlain") or "").strip()

        prefix: list[str] = []
        if job.get("workplaceType"):
            prefix.append(f"Workplace type: {job['workplaceType']}")
        elif job.get("isRemote"):
            prefix.append("Workplace type: Remote")
        comp = (job.get("compensation") or {}).get("compensationTierSummary")
        if comp:
            prefix.append(f"Compensation: {comp}")
        text = ("\n".join(prefix) + "\n\n" + body).strip() if prefix else body

        posted = _parse_date(job.get("publishedAt"))
        closing = parse_deadline(text)
        return JobPosting(
            external_id=stub.external_id,
            title=stub.title or job.get("title", ""),
            url=stub.url,
            company=self.company,
            location=_locations(job),
            department=job.get("department") or job.get("team"),
            employment_type=job.get("employmentType"),
            posted_date=posted,
            closing_date=closing,
            closing_date_source="regex" if closing else None,
            salary_text=comp or parse_salary(text),
            country=_country(job),
            description_text=text,
        )

    def is_live(self, url: str, meta: dict) -> LiveStatus:
        """Ashby's hosted job URLs are an SPA (200 even when closed); check the
        board JSON instead, caching active IDs per scraper instance."""
        job_id = url.rstrip("/").rsplit("/", 1)[-1]
        if self._live_ids is None:
            try:
                resp = self.request("GET", f"{API}/{self.board}")
                if resp.status_code != 200:
                    return LiveStatus.UNKNOWN
                jobs = (resp.json() or {}).get("jobs") or []
                self._live_ids = {str(j["id"]) for j in jobs if j.get("isListed") is not False}
            except (requests.RequestException, ValueError):
                return LiveStatus.UNKNOWN
        return LiveStatus.LIVE if job_id in self._live_ids else LiveStatus.DEAD


def _board_from_url(url: str) -> str:
    parts = [p for p in urlparse(url).path.strip("/").split("/") if p]
    return parts[0] if parts else ""


def _locations(job: dict) -> str | None:
    places: list[str] = []
    primary = (job.get("location") or "").strip()
    if primary:
        places.append(primary)
    for sec in job.get("secondaryLocations") or []:
        loc = (sec.get("location") if isinstance(sec, dict) else str(sec)).strip()
        if loc and loc not in places:
            places.append(loc)
    if job.get("isRemote") and not any("remote" in p.lower() for p in places):
        places.append("Remote")
    return "; ".join(places) or None


def _country(job: dict) -> str | None:
    loc_country = infer_location_country(_locations(job))
    if loc_country == "CA":
        return "CA"
    addr = (job.get("address") or {}).get("postalAddress") or {}
    raw = (addr.get("addressCountry") or "").strip()
    if raw:
        if raw.lower() in ("ca", "can", "canada"):
            return "CA"
        return raw
    return loc_country


def _parse_date(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None
