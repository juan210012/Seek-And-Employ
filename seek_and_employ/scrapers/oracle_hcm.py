"""Oracle Cloud HCM Candidate Experience job boards
(*.fa.*.oraclecloud.com/hcmUI/CandidateExperience/en/sites/<site>), via
Oracle's public `recruitingCEJobRequisitions` REST API.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import date
from urllib.parse import urlparse

import requests

from ..models import JobPosting, JobStub, LiveStatus
from ..text import html_to_text, parse_deadline, parse_salary
from .base import BaseScraper, register

PAGE_SIZE = 25
SITE_RE = re.compile(r"/sites/([^/?#]+)")


@register("oracle_hcm")
class OracleHCMScraper(BaseScraper):
    def __init__(self, config: dict, **kwargs):
        super().__init__(config, **kwargs)
        parsed = urlparse(config["url"])
        self.origin = f"{parsed.scheme}://{parsed.netloc}"
        m = SITE_RE.search(parsed.path)
        self.site_number = config.get("site_number") or (m.group(1) if m else "CX_1")
        self.company = config.get("company", self.name)
        self.location_id = config.get("location_id")
        self.keyword = config.get("keyword")
        self._base_api = f"{self.origin}/hcmRestApi/resources/latest"

    def _finder(self, offset: int) -> str:
        parts = [f"siteNumber={self.site_number}", f"limit={PAGE_SIZE}", f"offset={offset}"]
        if self.location_id:
            parts.append(f"locationId={self.location_id}")
        if self.keyword:
            parts.append(f"keyword=\"{self.keyword}\"")
        return "findReqs;" + ",".join(parts)

    def list_jobs(self) -> Iterator[JobStub]:
        offset = 0
        seen: set[str] = set()
        total = None
        while True:
            resp = self.request(
                "GET",
                f"{self._base_api}/recruitingCEJobRequisitions",
                params={
                    "onlyData": "true",
                    "expand": "requisitionList.secondaryLocations",
                    "finder": self._finder(offset),
                },
            )
            resp.raise_for_status()
            items = (resp.json() or {}).get("items") or []
            if not items:
                break
            bucket = items[0]
            if total is None and isinstance(bucket.get("TotalJobsCount"), int):
                total = bucket["TotalJobsCount"]
                self.expected_total = total
            reqs = bucket.get("requisitionList") or []
            if not reqs:
                break
            for req in reqs:
                ext_id = str(req["Id"])
                if ext_id in seen:
                    continue
                seen.add(ext_id)
                url = f"{self.origin}/hcmUI/CandidateExperience/en/sites/{self.site_number}/job/{ext_id}"
                yield JobStub(
                    external_id=ext_id,
                    title=req.get("Title", ""),
                    url=url,
                    location=_locations(req),
                )
            offset += len(reqs)
            if len(reqs) < PAGE_SIZE or (total is not None and offset >= total):
                break

    def fetch_detail(self, stub: JobStub) -> JobPosting:
        resp = self.request(
            "GET",
            f"{self._base_api}/recruitingCEJobRequisitionDetails",
            params={
                "expand": "all",
                "onlyData": "true",
                "finder": f'ById;Id="{stub.external_id}",siteNumber={self.site_number}',
            },
        )
        resp.raise_for_status()
        items = (resp.json() or {}).get("items") or []
        d = items[0] if items else {}
        parts = [
            d.get("ExternalDescriptionStr") or "",
            d.get("ExternalResponsibilitiesStr") or "",
            d.get("ExternalQualificationsStr") or "",
        ]
        body = html_to_text("".join(parts))
        workplace = d.get("WorkplaceType") or d.get("WorkplaceTypeCode")
        if workplace and str(workplace).lower() not in body.lower():
            body = f"Workplace type: {workplace}\n\n{body}"

        posted = _parse_date(d.get("ExternalPostedStartDate"))
        closing = _parse_date(d.get("ExternalPostedEndDate")) or parse_deadline(body)
        closing_src = "field" if _parse_date(d.get("ExternalPostedEndDate")) else ("regex" if closing else None)

        return JobPosting(
            external_id=stub.external_id,
            title=stub.title or d.get("Title", ""),
            url=stub.url,
            company=self.company,
            location=_locations(d) or stub.location,
            department=d.get("Organization") or d.get("Category"),
            employment_type=d.get("WorkerType") or d.get("JobSchedule"),
            posted_date=posted,
            closing_date=closing,
            closing_date_source=closing_src,
            salary_text=parse_salary(body),
            country=d.get("PrimaryLocationCountry"),
            description_text=body,
        )

    def is_live(self, url: str, meta: dict) -> LiveStatus:
        job_id = url.rstrip("/").rsplit("/", 1)[-1]
        try:
            resp = self.request(
                "GET",
                f"{self._base_api}/recruitingCEJobRequisitionDetails",
                params={
                    "onlyData": "true",
                    "finder": f'ById;Id="{job_id}",siteNumber={self.site_number}',
                },
            )
        except requests.RequestException:
            return LiveStatus.UNKNOWN
        if resp.status_code in (404, 410):
            return LiveStatus.DEAD
        if resp.status_code != 200:
            return LiveStatus.UNKNOWN
        items = (resp.json() or {}).get("items") or []
        return LiveStatus.LIVE if items else LiveStatus.DEAD


def _locations(obj: dict) -> str | None:
    places: list[str] = []
    primary = (obj.get("PrimaryLocation") or "").strip()
    if primary:
        places.append(primary)
    for sec in obj.get("secondaryLocations") or []:
        name = (sec.get("Name") if isinstance(sec, dict) else str(sec)).strip()
        if name and name not in places:
            places.append(name)
    return "; ".join(places) or None


def _parse_date(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None
