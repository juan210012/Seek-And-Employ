"""Workday careers sites (*.myworkdayjobs.com).

Workday's job search page is backed by a JSON API, so no HTML scraping is needed:
  POST /wday/cxs/{tenant}/{site}/jobs          listing, 20 per page
  GET  /wday/cxs/{tenant}/{site}{externalPath} one job's details (404 once removed)
The public job page answers 200 even for removed jobs, so link checks use the API.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from datetime import date
from urllib.parse import urlparse

import requests

from ..models import JobPosting, JobStub, LiveStatus
from ..text import html_to_text, parse_deadline, parse_salary
from .base import BaseScraper, register

log = logging.getLogger(__name__)

PAGE_SIZE = 20  # Workday's maximum
LOCALE = re.compile(r"^[a-z]{2}-[A-Z]{2}$")


def _is_workday_error(resp, code: str) -> bool:
    try:
        data = resp.json()
    except ValueError:
        return False
    return isinstance(data, dict) and data.get("errorCode") == code


@register("workday")
class WorkdayScraper(BaseScraper):
    def __init__(self, config: dict, **kwargs):
        super().__init__(config, **kwargs)
        parsed = urlparse(config["url"])
        parts = [p for p in parsed.path.split("/") if p and not LOCALE.match(p)]
        if not parts:
            raise ValueError(f"{self.name}: can't find the Workday site name in {config['url']}")
        self.host = parsed.netloc
        self.tenant = parsed.netloc.split(".")[0]
        self.site = parts[0]
        self.api_base = f"https://{self.host}/wday/cxs/{self.tenant}/{self.site}"
        self.public_base = f"https://{self.host}/en-US/{self.site}"
        self.company = config.get("company", self.name)

    # --- listing -----------------------------------------------------------

    def list_jobs(self) -> Iterator[JobStub]:
        facets = self._resolve_facets(self.config.get("facets") or {},
                                      self.config.get("facets_exclude") or {})
        offset, total = 0, None
        while True:
            data = self._search(facets, offset)
            if total is None:
                # Later pages sometimes report total=0, so trust the first page only.
                total = data.get("total") or 0
                self.expected_total = total
            postings = data.get("jobPostings") or []
            for p in postings:
                path = p.get("externalPath")
                if not path:  # occasionally a posting has no public page
                    log.warning("%s: skipping posting with no link: %s", self.name, p.get("title"))
                    continue
                yield JobStub(
                    external_id=path.rsplit("/", 1)[-1],
                    title=p.get("title", ""),
                    url=self.public_base + path,
                    location=p.get("locationsText"),
                    meta={"api_path": path},
                )
            offset += len(postings)
            if not postings or offset >= total:
                break

    def _search(self, facets: dict, offset: int) -> dict:
        resp = self.request(
            "POST", f"{self.api_base}/jobs",
            json={"appliedFacets": facets, "limit": PAGE_SIZE, "offset": offset,
                  "searchText": ""},
            headers={"Accept": "application/json"},
        )
        resp.raise_for_status()
        return resp.json()

    def _resolve_facets(self, wanted: dict, unwanted: dict | None = None) -> dict:
        """Maps {"Country": ["Canada"]} to Workday's {"Country": ["<id>"]}.
        `unwanted` selects every value of a facet except the ones listed, e.g.
        {"Job Category": ["Business Services"]} to skip store jobs."""
        unwanted = unwanted or {}
        if not wanted and not unwanted:
            return {}
        available = {}

        def walk(facets):
            for f in facets:
                values = f.get("values") or []
                if f.get("facetParameter") and values and "id" in values[0]:
                    available[f["facetParameter"].lower()] = (f["facetParameter"], values)
                    if f.get("descriptor"):
                        available[f["descriptor"].lower()] = (f["facetParameter"], values)
                walk([v for v in values if "facetParameter" in v])

        # Facet counts reflect the other filters applied, so resolve the
        # include-filters first and read exclude-facet values within them.
        walk(self._search({}, 0).get("facets") or [])
        resolved = {}
        for name, labels in wanted.items():
            if name.lower() not in available:
                raise ValueError(f"{self.name}: unknown facet {name!r}; "
                                 f"available: {sorted(available)}")
            param, values = available[name.lower()]
            by_label = {v["descriptor"].lower(): v["id"] for v in values}
            ids = []
            for label in labels:
                if label.lower() not in by_label:
                    # Workday only lists values that currently have jobs.
                    log.warning("%s: facet %s has no %r jobs right now; skipping that value",
                                self.name, name, label)
                    continue
                ids.append(by_label[label.lower()])
            if not ids:
                raise RuntimeError(f"{self.name}: no current jobs match facet {name} {labels}")
            resolved[param] = ids
        if unwanted:
            available.clear()
            walk(self._search(resolved, 0).get("facets") or [])
            for name, labels in unwanted.items():
                if name.lower() not in available:
                    raise ValueError(f"{self.name}: unknown facet {name!r}; "
                                     f"available: {sorted(available)}")
                param, values = available[name.lower()]
                skip = {label.lower() for label in labels}
                resolved[param] = [v["id"] for v in values if v["descriptor"].lower() not in skip]
        return resolved

    # --- detail ------------------------------------------------------------

    def fetch_detail(self, stub: JobStub) -> JobPosting:
        resp = self.request("GET", self.api_base + stub.meta["api_path"],
                            headers={"Accept": "application/json"})
        resp.raise_for_status()
        info = resp.json()["jobPostingInfo"]
        text = html_to_text(info.get("jobDescription", ""))

        locations = [info.get("location")] + list(info.get("additionalLocations") or [])
        location = "; ".join(l for l in locations if l) or stub.location

        # The deadline stated to applicants is preferred; Workday's endDate is
        # usually the day after it (when the posting is taken down).
        closing, closing_src = parse_deadline(text), "regex"
        if not closing and info.get("endDate"):
            closing, closing_src = date.fromisoformat(info["endDate"][:10]), "field"

        family = re.search(r"Job Family Group:\s*([^\n]+?)(?:\s{2,}|\n|$)", text)
        return JobPosting(
            external_id=stub.external_id,
            title=info.get("title") or stub.title,
            url=stub.url,
            company=self.company,
            location=location,
            department=family.group(1).strip() if family else None,
            employment_type=info.get("timeType"),
            posted_date=date.fromisoformat(info["startDate"][:10]) if info.get("startDate") else None,
            closing_date=closing,
            closing_date_source=closing_src if closing else None,
            salary_text=parse_salary(text),
            country=(info.get("country") or {}).get("descriptor"),
            description_text=text,
            meta={"api_path": stub.meta["api_path"], "req_id": info.get("jobReqId")},
        )

    # --- link check --------------------------------------------------------

    def is_live(self, url: str, meta: dict) -> LiveStatus:
        if not meta.get("api_path"):
            return super().is_live(url, meta)
        try:
            resp = self.request("GET", self.api_base + meta["api_path"],
                                headers={"Accept": "application/json"})
        except requests.RequestException:
            return LiveStatus.UNKNOWN
        if resp.status_code in (404, 410):
            return LiveStatus.DEAD
        if resp.status_code == 403 and _is_workday_error(resp, "S22"):
            # Some tenants answer "permission denied" (S22) for a taken-down job.
            # A 403 without Workday's JSON error is likely bot blocking: unknown.
            return LiveStatus.DEAD
        if resp.status_code != 200:
            return LiveStatus.UNKNOWN
        try:
            info = resp.json().get("jobPostingInfo") or {}
        except ValueError:
            return LiveStatus.UNKNOWN
        return LiveStatus.LIVE if info.get("posted", True) else LiveStatus.DEAD
