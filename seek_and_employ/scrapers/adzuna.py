"""Adzuna Jobs API scraper (official REST API aggregator for Canada and more).

Requires free credentials in `.env`:
  ADZUNA_APP_ID=...
  ADZUNA_APP_KEY=...
Register at https://developer.adzuna.com/ (free tier supports daily searches).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import date

from ..models import JobPosting, JobStub, LiveStatus
from ..text import html_to_text, parse_deadline, parse_salary
from .base import BaseScraper, register

API = "https://api.adzuna.com/v1/api/jobs"


@register("adzuna")
class AdzunaScraper(BaseScraper):
    def __init__(self, config: dict, **kwargs):
        super().__init__(config, **kwargs)
        self.country = str(config.get("country", "ca")).lower()
        self.where = config.get("where", "Toronto")
        self.distance = int(config.get("distance", 40))
        self.queries = list(config.get("queries") or ["backend software engineer"])
        self.max_pages = int(config.get("max_pages", 3))
        self.results_per_page = int(config.get("results_per_page", 50))
        self.max_days_old = int(config.get("max_days_old", 14))
        self.app_id = config.get("app_id") or os.environ.get("ADZUNA_APP_ID", "").strip()
        self.app_key = config.get("app_key") or os.environ.get("ADZUNA_APP_KEY", "").strip()
        self._items: dict[str, dict] = {}

    def _check_creds(self) -> None:
        if not self.app_id or not self.app_key:
            raise RuntimeError(
                "Adzuna API credentials missing. Add ADZUNA_APP_ID and ADZUNA_APP_KEY "
                "to your .env file (free keys at https://developer.adzuna.com/)."
            )

    def list_jobs(self) -> Iterator[JobStub]:
        self._check_creds()
        seen: set[str] = set()
        for query in self.queries:
            for page in range(1, self.max_pages + 1):
                params = {
                    "app_id": self.app_id,
                    "app_key": self.app_key,
                    "what": query,
                    "where": self.where,
                    "distance": self.distance,
                    "results_per_page": self.results_per_page,
                    "max_days_old": self.max_days_old,
                    "content-type": "application/json",
                }
                resp = self.request("GET", f"{API}/{self.country}/search/{page}", params=params)
                resp.raise_for_status()
                results = (resp.json() or {}).get("results") or []
                if not results:
                    break
                new = 0
                for item in results:
                    ext_id = str(item["id"])
                    if ext_id in seen:
                        continue
                    seen.add(ext_id)
                    new += 1
                    self._items[ext_id] = item
                    loc = (item.get("location") or {}).get("display_name")
                    yield JobStub(
                        external_id=ext_id,
                        title=item.get("title", ""),
                        url=item.get("redirect_url", ""),
                        location=loc,
                    )
                if len(results) < self.results_per_page or new == 0:
                    break
        self.expected_total = len(seen)

    def fetch_detail(self, stub: JobStub) -> JobPosting:
        item = self._items[stub.external_id]
        desc = html_to_text(item.get("description") or "")
        company = (item.get("company") or {}).get("display_name") or "Adzuna Employer"
        loc = (item.get("location") or {}).get("display_name") or stub.location
        salary = _format_salary(item) or parse_salary(desc)
        posted = _parse_date(item.get("created"))
        closing = parse_deadline(desc)
        emp = ", ".join(p for p in (item.get("contract_time"), item.get("contract_type")) if p) or None

        return JobPosting(
            external_id=stub.external_id,
            title=stub.title or item.get("title", ""),
            url=stub.url,
            company=company,
            location=loc,
            department=(item.get("category") or {}).get("label"),
            employment_type=emp,
            posted_date=posted,
            closing_date=closing,
            closing_date_source="regex" if closing else None,
            salary_text=salary,
            country=self.country.upper(),
            description_text=desc,
        )

    def is_live(self, url: str, meta: dict) -> LiveStatus:
        """Adzuna redirect URLs bounce through third-party boards; rely on
        presence in subsequent API searches rather than HEAD/GET link probing."""
        return LiveStatus.UNKNOWN


def _format_salary(item: dict) -> str | None:
    lo, hi = item.get("salary_min"), item.get("salary_max")
    if lo and hi:
        return f"${int(lo):,} - ${int(hi):,}"
    if lo:
        return f"${int(lo):,}+"
    if hi:
        return f"Up to ${int(hi):,}"
    return None


def _parse_date(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(str(raw)[:10])
    except ValueError:
        return None
