"""Lever job boards (jobs.lever.co/<company>), via Lever's public postings API.
The list call returns full descriptions, and a removed posting returns 404."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from urllib.parse import urlparse

import requests

from ..models import JobPosting, JobStub, LiveStatus
from ..text import html_to_text, parse_deadline, parse_salary
from .base import BaseScraper, register

API = "https://api.lever.co/v0/postings"


@register("lever")
class LeverScraper(BaseScraper):
    def __init__(self, config: dict, **kwargs):
        super().__init__(config, **kwargs)
        self.slug = config.get("slug") or urlparse(config["url"]).path.strip("/").split("/")[0]
        self.company = config.get("company", self.name)
        self._items: dict[str, dict] = {}

    def list_jobs(self) -> Iterator[JobStub]:
        resp = self.request("GET", f"{API}/{self.slug}", params={"mode": "json"})
        resp.raise_for_status()
        postings = resp.json()
        self.expected_total = len(postings)
        for p in postings:
            self._items[p["id"]] = p
            yield JobStub(p["id"], p.get("text", ""), p["hostedUrl"],
                          (p.get("categories") or {}).get("location"))

    def fetch_detail(self, stub: JobStub) -> JobPosting:
        p = self._items[stub.external_id]
        cats = p.get("categories") or {}
        parts = [p.get("description") or ""]
        for section in p.get("lists") or []:
            parts.append(f"<h3>{section.get('text', '')}</h3><ul>{section.get('content', '')}</ul>")
        parts.append(p.get("additional") or "")
        text = html_to_text("".join(parts))
        if p.get("workplaceType"):
            text = f"Workplace type: {p['workplaceType']}\n\n{text}"
        created = p.get("createdAt")
        closing = parse_deadline(text)
        return JobPosting(
            external_id=stub.external_id,
            title=stub.title,
            url=stub.url,
            company=self.company,
            location="; ".join(cats.get("allLocations") or []) or cats.get("location"),
            department=cats.get("department") or cats.get("team"),
            employment_type=cats.get("commitment"),
            posted_date=datetime.fromtimestamp(created / 1000).date() if created else None,
            closing_date=closing,
            closing_date_source="regex" if closing else None,
            salary_text=parse_salary(text),
            country=p.get("country"),
            description_text=text,
        )

    def is_live(self, url: str, meta: dict) -> LiveStatus:
        job_id = url.rstrip("/").rsplit("/", 1)[-1]
        try:
            resp = self.request("GET", f"{API}/{self.slug}/{job_id}")
        except requests.RequestException:
            return LiveStatus.UNKNOWN
        if resp.status_code == 404:
            return LiveStatus.DEAD
        return LiveStatus.LIVE if resp.status_code == 200 else LiveStatus.UNKNOWN
