"""UKG Pro Recruiting (UltiPro) job boards, e.g.
recruiting.ultipro.com/COO5000COOP/JobBoard/<board id>/

The board's search page loads results from POST .../JobBoardView/LoadSearchResults.
Each job's page, OpportunityDetail?opportunityId=<id>, embeds its full details as
JSON in a CandidateOpportunityDetail(...) call; a removed job's page has none.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import date

import requests

from ..models import JobPosting, JobStub, LiveStatus
from ..text import html_to_text, parse_deadline, parse_salary
from .base import BaseScraper, register

PAGE_SIZE = 50
DETAIL_JSON = re.compile(r"CandidateOpportunityDetail\((\{.*?\})\);?\s*\n", re.S)


@register("ukg")
class UKGScraper(BaseScraper):
    def __init__(self, config: dict, **kwargs):
        super().__init__(config, **kwargs)
        self.board = config["url"].split("?")[0].rstrip("/")
        self.company = config.get("company", self.name)
        self._listed: dict[str, dict] = {}

    def list_jobs(self) -> Iterator[JobStub]:
        skip, total = 0, None
        while True:
            resp = self.request("POST", f"{self.board}/JobBoardView/LoadSearchResults", json={
                "opportunitySearch": {
                    "Top": PAGE_SIZE, "Skip": skip, "QueryString": "",
                    "OrderBy": [{"Value": "postedDateDesc", "PropertyName": "PostedDate", "Ascending": False}],
                    "Filters": [{"t": "TermsSearchFilterDto", "fieldName": f, "extra": None, "values": []}
                                for f in (4, 5, 6)],
                },
                "matchCriteria": {"PreferredJobs": [], "Educations": [], "LicenseAndCertifications": [],
                                  "Skills": [], "hasNoLicenses": False, "SkippedSkills": []},
            }, headers={"X-Requested-With": "XMLHttpRequest"})
            resp.raise_for_status()
            data = resp.json()
            if total is None:
                total = data.get("totalCount") or 0
                self.expected_total = total
            jobs = data.get("opportunities") or []
            for job in jobs:
                self._listed[job["Id"]] = job
                yield JobStub(job["Id"], job.get("Title", "").strip(),
                              f"{self.board}/OpportunityDetail?opportunityId={job['Id']}",
                              _locations(job.get("Locations")),
                              meta={"req": job.get("RequisitionNumber")})
            skip += len(jobs)
            if not jobs or skip >= total:
                break

    def fetch_detail(self, stub: JobStub) -> JobPosting:
        resp = self.request("GET", stub.url)
        resp.raise_for_status()
        m = DETAIL_JSON.search(resp.text)
        if not m:
            raise RuntimeError("job page has no details (removed or changed layout)")
        job = json.loads(m.group(1))
        text = html_to_text(job.get("Description") or "")
        if job.get("HoursPerWeek"):
            text = f"Hours per week: {job['HoursPerWeek']}\n\n{text}"
        posted = None
        if job.get("PostedDate"):
            try:
                posted = date.fromisoformat(job["PostedDate"][:10])
            except ValueError:
                pass
        closing = parse_deadline(text)
        pay = job.get("CompensationAmount")
        return JobPosting(
            external_id=stub.external_id,
            title=job.get("Title", stub.title).strip(),
            url=stub.url,
            company=self.company,
            location=_locations(job.get("Locations")) or stub.location,
            department=job.get("JobCategoryName"),
            employment_type="Full time" if job.get("FullTime") else "Part time",
            posted_date=posted,
            closing_date=closing,
            closing_date_source="regex" if closing else None,
            salary_text=parse_salary(text) or (str(pay) if pay else None),
            country=_country(job.get("Locations")),
            description_text=text,
            meta=stub.meta,
        )

    def is_live(self, url: str, meta: dict) -> LiveStatus:
        try:
            resp = self.request("GET", url)
        except requests.RequestException:
            return LiveStatus.UNKNOWN
        if resp.status_code in (404, 410):
            return LiveStatus.DEAD
        if resp.status_code != 200:
            return LiveStatus.UNKNOWN
        return LiveStatus.LIVE if DETAIL_JSON.search(resp.text) else LiveStatus.DEAD


def _locations(locations) -> str | None:
    names = []
    for loc in locations or []:
        addr = loc.get("Address") or {}
        city = addr.get("City") or loc.get("LocalizedName")
        prov = (addr.get("State") or {}).get("Code")
        name = ", ".join(x for x in (city, prov) if x)
        if name and name not in names:
            names.append(name)
    return "; ".join(names) or None


def _country(locations) -> str | None:
    for loc in locations or []:
        code = ((loc.get("Address") or {}).get("Country") or {}).get("Code")
        if code:
            return {"CAN": "CA", "USA": "US"}.get(code, code)
    return None
