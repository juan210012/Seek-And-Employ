"""Oracle Taleo career sections (e.g. agnicoeagle.taleo.net/careersection/2).

The search page loads results from POST /careersection/rest/jobboard/searchjobs
(25 per page). Each row's `column` list holds the title, a JSON list of
locations such as "Nunavut-Baker Lake", and a date. A job's page,
jobdetail.ftl?job=ID, carries the description URL-encoded inside a hidden
"initialHistory" field; a removed job's page says it is no longer available.

Config:
  url:     the career section, e.g. https://agnicoeagle.taleo.net/careersection/2
  portal:  the section's portal id (found automatically if omitted)
  location_prefixes: keep only jobs whose location starts with one of these
  mode:    "rest" (default) or "ftl" for older sections (e.g. nato.taleo.net) whose
           list is embedded in the search page and paged via jobsearch.ajax
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Iterator
from datetime import datetime
from urllib.parse import unquote, urlparse

import requests

from ..models import JobPosting, JobStub, LiveStatus
from ..text import html_to_text, parse_deadline, parse_salary
from .base import BaseScraper, register

MAX_PAGES = 200


@register("taleo")
class TaleoScraper(BaseScraper):
    def __init__(self, config: dict, **kwargs):
        super().__init__(config, **kwargs)
        self.section_url = config["url"].rstrip("/")
        parsed = urlparse(self.section_url)
        self.origin = f"{parsed.scheme}://{parsed.netloc}"
        self.portal = config.get("portal")
        self.prefixes = [p.lower() for p in config.get("location_prefixes") or []]
        self.company = config.get("company", self.name)

    def _portal(self) -> str:
        if not self.portal:
            page = self.request("GET", f"{self.section_url}/jobsearch.ftl", params={"lang": "en"})
            m = re.search(r"portal=(\d+)", page.text)
            if not m:
                raise RuntimeError(f"{self.name}: can't find the Taleo portal id")
            self.portal = m.group(1)
        return self.portal

    def list_jobs(self) -> Iterator[JobStub]:
        if self.config.get("mode") == "ftl":
            yield from self._list_ftl()
            return
        portal = self._portal()
        seen = 0
        for page in range(1, MAX_PAGES + 1):
            resp = self.request(
                "POST", f"{self.origin}/careersection/rest/jobboard/searchjobs",
                params={"lang": "en", "portal": portal},
                json={
                    "multilineEnabled": False,
                    "sortingSelection": {"sortBySelectionParam": "3", "ascendingSortingOrder": "false"},
                    "fieldData": {"fields": {"KEYWORD": "", "LOCATION": ""}, "valid": True},
                    "filterSelectionParam": {"searchFilterSelections": [
                        {"id": "POSTING_DATE", "selectedValues": []},
                        {"id": "LOCATION", "selectedValues": []},
                        {"id": "JOB_FIELD", "selectedValues": []}]},
                    "advancedSearchFiltersSelectionParam": {"searchFilterSelections": []},
                    "pageNo": page,
                },
                headers={"tz": "GMT-04:00", "tzname": "America/Toronto"})
            resp.raise_for_status()
            data = resp.json()
            paging = data.get("pagingData") or {}
            if page == 1:
                self.expected_total = paging.get("totalCount")
            rows = data.get("requisitionList") or []
            for row in rows:
                seen += 1
                cols = row.get("column") or []
                try:
                    places = json.loads(cols[1]) if len(cols) > 1 else []
                except ValueError:
                    places = [cols[1]]
                # "Multiple Locations" can't be judged here; keep it for the LLM.
                if self.prefixes and "Multiple Locations" not in places and \
                        not any(p.lower().startswith(tuple(self.prefixes)) for p in places):
                    continue
                yield JobStub(
                    external_id=str(row["jobId"]),
                    title=cols[0] if cols else "",
                    url=f"{self.section_url}/jobdetail.ftl?job={row['jobId']}&lang=en",
                    location="; ".join(_readable(p) for p in places) or None,
                    meta={"date": cols[2] if len(cols) > 2 else None, "contest": row.get("contestNo")},
                )
            if not rows or page * (paging.get("pageSize") or 25) >= (paging.get("totalCount") or 0):
                break
        if self.expected_total is not None:
            self.expected_total = seen  # every row was seen; some may be filtered out

    def _list_ftl(self) -> Iterator[JobStub]:
        """Older Taleo: the search page gives the job total (and a session); every
        page, including the first, is then fetched from the pager's AJAX call.
        The search page's own embedded list is sorted differently from the pager's,
        so mixing the two repeats some jobs and misses others."""
        first = self.request("GET", f"{self.section_url}/jobsearch.ftl", params={"lang": "en"})
        first.raise_for_status()
        parts = _history_parts(first.text, interface="requisitionListInterface")
        if parts is None:
            raise RuntimeError(f"{self.name}: no job list on the search page")
        total = None
        for i, p in enumerate(parts):
            if p == "listRequisition.nbElements" and i + 1 < len(parts) and parts[i + 1].isdigit():
                total = int(parts[i + 1])
        self.expected_total = total
        seen: set[str] = set()
        for page in range(1, MAX_PAGES + 1):
            resp = self.request("POST", f"{self.section_url}/jobsearch.ajax", data={
                "ftlpageid": "reqListBasicPage", "ftlinterfaceid": "requisitionListInterface",
                "ftlcompid": "rlPager", "jsfCmdId": "rlPager", "ftlcompclass": "PagerComponent",
                "ftlcallback": "ftlPager_processResponse", "ftlajaxid": "ftlx1",
                "rlPager.currentPage": str(page), "lang": "en"})
            resp.raise_for_status()
            rows = list(_ftl_rows([unquote(p) for p in html.unescape(resp.text).split("!|!")],
                                  self.section_url))
            new = [r for r in rows if r.external_id not in seen]
            for stub in new:
                seen.add(stub.external_id)
                yield stub
            if not new or (total is not None and len(seen) >= total):
                break

    def fetch_detail(self, stub: JobStub) -> JobPosting:
        resp = self.request("GET", stub.url)
        resp.raise_for_status()
        parts = _history_parts(resp.text)
        if parts is None:
            raise RuntimeError("job page has no description (removed or changed layout)")
        blocks, seen = [], set()
        for p in parts:
            text = unquote(p).removeprefix("!*!").strip()
            if len(text) > 200 and text not in seen:  # description, qualifications, ...
                seen.add(text)
                blocks.append(html_to_text(html.unescape(text)))
        description = "\n\n".join(blocks)
        fields = [unquote(p) for p in parts]
        department = stub.meta.get("org") or \
            (fields[28] if len(fields) > 28 and len(fields[28]) < 80 else None)
        employment = stub.meta.get("grade") or \
            (fields[36] if len(fields) > 36 and len(fields[36]) < 40 else None)
        if stub.meta.get("org"):
            header = [f"{k}: {stub.meta[m]}" for k, m in
                      (("Organization", "org"), ("Grade", "grade"), ("Location", "where")) if stub.meta.get(m)]
            description = "\n".join(header) + "\n\n" + description

        closing = parse_deadline(description)
        source = "regex" if closing else None
        if not closing and stub.meta.get("date"):
            # The listing's date column is the posting's end date, e.g. "Oct 30, 2026"
            # (REST sections) or "06-Dec-2026, 11:59:00 PM" (FTL sections).
            raw = stub.meta["date"].replace("\\", "").strip()
            for value, fmt in ((raw, "%b %d, %Y"), (raw.split(",")[0], "%d-%b-%Y")):
                try:
                    closing, source = datetime.strptime(value, fmt).date(), "field"
                    break
                except ValueError:
                    pass
        return JobPosting(
            external_id=stub.external_id,
            title=stub.title,
            url=stub.url,
            company=self.company,
            location=stub.location,
            department=department,
            employment_type=employment,
            closing_date=closing,
            closing_date_source=source,
            salary_text=parse_salary(description),
            description_text=description,
            meta=stub.meta,
        )

    def is_live(self, url: str, meta: dict) -> LiveStatus:
        try:
            resp = self.request("GET", url)
        except requests.RequestException:
            return LiveStatus.UNKNOWN
        if resp.status_code in (404, 410) or "no longer available" in resp.text:
            return LiveStatus.DEAD
        if resp.status_code != 200:
            return LiveStatus.UNKNOWN
        return LiveStatus.LIVE if _history_parts(resp.text) is not None else LiveStatus.UNKNOWN


def _history_parts(page: str, interface: str = "requisitionDescriptionInterface") -> list[str] | None:
    m = re.search(r'name="initialHistory"[^>]*value="([^"]*)"', page) or \
        re.search(r'id="initialHistory"[^>]*value="([^"]*)"', page)
    if not m or interface not in m.group(1):
        return None
    parts = html.unescape(m.group(1)).split("!|!")
    return [unquote(p) for p in parts] if interface == "requisitionListInterface" else parts


def _ftl_rows(parts: list[str], section_url: str) -> Iterator[JobStub]:
    """Each job in an FTL list is a run of fields: id, title, id, title, id x5,
    job number, location, ..., end date (+7), organization (+8), grade (+9)."""
    for k in range(len(parts) - 18):
        job_id, title = parts[k], parts[k + 1]
        if not (job_id.isdigit() and parts[k + 2] == job_id and parts[k + 3] == title
                and title and not title.isdigit()):
            continue
        number, place = parts[k + 9], parts[k + 10]
        yield JobStub(
            external_id=job_id,
            title=title.strip(),
            url=f"{section_url}/jobdetail.ftl?job={number}&lang=en",
            location=_readable(place) if place and place != "0" else None,
            meta={"date": parts[k + 16], "org": parts[k + 17], "grade": parts[k + 18],
                  "number": number, "where": _readable(place) if place else None},
        )


def _readable(place: str) -> str:
    """"Nunavut-Baker Lake" -> "Baker Lake, Nunavut"."""
    region, _, city = place.partition("-")
    return f"{city}, {region}" if city else place
