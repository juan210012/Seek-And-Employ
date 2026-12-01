"""SmartRecruiters job boards (jobs.smartrecruiters.com/<company>), via
SmartRecruiters' public Postings API.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from urllib.parse import urlparse

import requests

from ..models import JobPosting, JobStub, LiveStatus
from ..text import html_to_text, parse_deadline, parse_salary
from .base import BaseScraper, register

API = "https://api.smartrecruiters.com/v1/companies"
PAGE_SIZE = 100


@register("smartrecruiters")
class SmartRecruitersScraper(BaseScraper):
    def __init__(self, config: dict, **kwargs):
        super().__init__(config, **kwargs)
        self.company_id = (
            config.get("company_id")
            or config.get("slug")
            or _slug_from_url(config.get("url", ""))
        )
        if not self.company_id:
            raise ValueError(f"{self.name}: smartrecruiters source needs 'company_id' (or URL)")
        self.company = config.get("company", self.name)
        self.country_codes = [c.lower() for c in (config.get("countries") or [])]

    def list_jobs(self) -> Iterator[JobStub]:
        offset = 0
        seen: set[str] = set()
        total = None
        while True:
            params: dict = {"limit": PAGE_SIZE, "offset": offset}
            if len(self.country_codes) == 1:
                params["country"] = self.country_codes[0]
            resp = self.request("GET", f"{API}/{self.company_id}/postings", params=params)
            resp.raise_for_status()
            data = resp.json() or {}
            if total is None:
                total = data.get("totalFound")
                if isinstance(total, int):
                    self.expected_total = total
            items = data.get("content") or []
            if not items:
                break
            for item in items:
                ext_id = str(item["id"])
                if ext_id in seen:
                    continue
                loc_obj = item.get("location") or {}
                country = (loc_obj.get("country") or "").lower()
                if self.country_codes and country and country not in self.country_codes:
                    continue
                seen.add(ext_id)
                url = f"https://jobs.smartrecruiters.com/{self.company_id}/{ext_id}"
                yield JobStub(
                    external_id=ext_id,
                    title=item.get("name", ""),
                    url=url,
                    location=_format_location(loc_obj),
                )
            offset += len(items)
            if len(items) < PAGE_SIZE or (isinstance(total, int) and offset >= total):
                break

    def fetch_detail(self, stub: JobStub) -> JobPosting:
        resp = self.request("GET", f"{API}/{self.company_id}/postings/{stub.external_id}")
        resp.raise_for_status()
        d = resp.json() or {}
        sections = ((d.get("jobAd") or {}).get("sections") or {})
        parts: list[str] = []
        for key in ("companyDescription", "jobDescription", "qualifications", "additionalInformation"):
            sec = sections.get(key) or {}
            title = (sec.get("title") or "").strip()
            text = (sec.get("text") or "").strip()
            if text:
                parts.append(f"<h3>{title}</h3>{text}" if title else text)
        body = html_to_text("".join(parts))

        loc_obj = d.get("location") or {}
        loc = _format_location(loc_obj) or stub.location
        if loc_obj.get("remote") and "remote" not in body.lower():
            body = f"Workplace type: Remote\n\n{body}"

        posted = _parse_date(d.get("releasedDate"))
        closing = parse_deadline(body)
        return JobPosting(
            external_id=stub.external_id,
            title=stub.title or d.get("name", ""),
            url=d.get("postingUrl") or stub.url,
            company=(d.get("company") or {}).get("name") or self.company,
            location=loc,
            department=(d.get("department") or {}).get("label"),
            employment_type=(d.get("typeOfEmployment") or {}).get("label"),
            posted_date=posted,
            closing_date=closing,
            closing_date_source="regex" if closing else None,
            salary_text=parse_salary(body),
            country=(loc_obj.get("country") or "").upper() or None,
            description_text=body,
            meta={"posting_id": stub.external_id},
        )

    def is_live(self, url: str, meta: dict) -> LiveStatus:
        job_id = (meta or {}).get("posting_id") or url.rstrip("/").rsplit("/", 1)[-1].split("-")[0]
        try:
            resp = self.request("GET", f"{API}/{self.company_id}/postings/{job_id}")
        except requests.RequestException:
            return LiveStatus.UNKNOWN
        if resp.status_code in (404, 410):
            return LiveStatus.DEAD
        return LiveStatus.LIVE if resp.status_code == 200 else LiveStatus.UNKNOWN


def _slug_from_url(url: str) -> str:
    parts = [p for p in urlparse(url).path.strip("/").split("/") if p]
    return parts[0] if parts else ""


def _format_location(loc: dict) -> str | None:
    if loc.get("fullLocation"):
        base = loc["fullLocation"]
    else:
        pieces = [loc.get("city"), loc.get("region"), (loc.get("country") or "").upper() or None]
        base = ", ".join(p for p in pieces if p)
    if loc.get("remote") and "remote" not in base.lower():
        base = f"{base} (Remote)" if base else "Remote"
    return base or None


def _parse_date(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None
