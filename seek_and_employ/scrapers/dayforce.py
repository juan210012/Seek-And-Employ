"""Dayforce HCM Candidate Portals (jobs.dayforcehcm.com/en-CA/<tenant>/<board>).

Parses Dayforce's Next.js `__NEXT_DATA__` payload (with HTML link fallback) on
paginated search pages, and extracts job details from embedded JSON-LD
(`application/ld+json` `JobPosting`) or page HTML.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import date
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from ..models import JobPosting, JobStub, LiveStatus
from ..text import html_to_text, parse_deadline, parse_salary
from .base import BaseScraper, register

JOB_LINK_RE = re.compile(r"/jobs/(\d+)(?:[/?#]|$)")
MAX_PAGES = 50


@register("dayforce")
class DayforceScraper(BaseScraper):
    def __init__(self, config: dict, **kwargs):
        super().__init__(config, **kwargs)
        self.base_url = config["url"].rstrip("/")
        self.company = config.get("company", self.name)
        self.max_pages = int(config.get("max_pages", MAX_PAGES))
        self._meta: dict[str, dict] = {}

    def list_jobs(self) -> Iterator[JobStub]:
        seen: set[str] = set()
        total_reported: int | None = None
        for page in range(1, self.max_pages + 1):
            params = {"page": page} if page > 1 else None
            resp = self.request("GET", self.base_url, params=params)
            resp.raise_for_status()
            rows, total = _parse_listing_page(resp.text, self.base_url)
            if total is not None and total_reported is None:
                total_reported = total
                self.expected_total = total
            new = 0
            for row in rows:
                ext_id = str(row["id"])
                if ext_id in seen:
                    continue
                seen.add(ext_id)
                new += 1
                self._meta[ext_id] = row
                yield JobStub(
                    external_id=ext_id,
                    title=row["title"],
                    url=row["url"],
                    location=row.get("location"),
                )
            if new == 0:
                break
            if total_reported is not None and len(seen) >= total_reported:
                break
        if self.expected_total is None:
            self.expected_total = len(seen)

    def fetch_detail(self, stub: JobStub) -> JobPosting:
        resp = self.request("GET", stub.url)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        ld = _extract_job_jsonld(soup)
        meta = self._meta.get(stub.external_id, {})

        if ld and ld.get("description"):
            body = html_to_text(str(ld["description"]))
        else:
            main = soup.find("main") or soup.find("article") or soup
            for tag in main(["script", "style", "nav", "header", "footer"]):
                tag.decompose()
            body = html_to_text(str(main))

        loc = _jsonld_location(ld) if ld else None
        loc = loc or stub.location or meta.get("location")
        posted = _parse_date((ld or {}).get("datePosted") or meta.get("posted_date"))
        closing = _parse_date((ld or {}).get("validThrough")) or parse_deadline(body)
        closing_src = "field" if _parse_date((ld or {}).get("validThrough")) else ("regex" if closing else None)
        emp_type = (ld or {}).get("employmentType")
        if isinstance(emp_type, list):
            emp_type = ", ".join(str(x) for x in emp_type)

        return JobPosting(
            external_id=stub.external_id,
            title=stub.title or (ld or {}).get("title", ""),
            url=stub.url,
            company=((ld or {}).get("hiringOrganization") or {}).get("name") or self.company,
            location=loc,
            department=meta.get("department"),
            employment_type=emp_type,
            posted_date=posted,
            closing_date=closing,
            closing_date_source=closing_src,
            salary_text=parse_salary(body),
            country=_jsonld_country(ld) if ld else None,
            description_text=body,
        )

    def is_live(self, url: str, meta: dict) -> LiveStatus:
        try:
            resp = self.request("GET", url, allow_redirects=True)
        except requests.RequestException:
            return LiveStatus.UNKNOWN
        if resp.status_code in (404, 410):
            return LiveStatus.DEAD
        if resp.status_code != 200:
            return LiveStatus.UNKNOWN
        if "/jobs/" not in urlparse(resp.url).path:
            return LiveStatus.DEAD
        lower = resp.text.lower()
        if "no longer available" in lower or "position has been filled" in lower:
            return LiveStatus.DEAD
        return LiveStatus.LIVE


def _parse_listing_page(html_text: str, base_url: str) -> tuple[list[dict], int | None]:
    soup = BeautifulSoup(html_text, "html.parser")
    rows: list[dict] = []
    total: int | None = None

    script = soup.find("script", id="__NEXT_DATA__")
    if script and script.string:
        try:
            payload = json.loads(script.string)
            jobs, total = _find_jobs_in_next_data(payload)
            for j in jobs:
                jid = j.get("jobPostingId") or j.get("id") or j.get("postingId")
                title = j.get("jobTitle") or j.get("title") or j.get("name")
                if not jid or not title:
                    continue
                loc = _dayforce_location(j)
                rows.append({
                    "id": str(jid),
                    "title": str(title).strip(),
                    "url": f"{base_url}/jobs/{jid}",
                    "location": loc,
                    "department": j.get("department") or j.get("jobCategory"),
                    "posted_date": j.get("postingDate") or j.get("datePosted"),
                })
        except ValueError:
            pass

    if rows:
        return rows, total

    for a in soup.find_all("a", href=JOB_LINK_RE):
        m = JOB_LINK_RE.search(a["href"])
        if not m:
            continue
        jid = m.group(1)
        title = a.get_text(" ", strip=True)
        if not title:
            continue
        card = a.find_parent(["li", "article", "div"])
        loc_el = card.find(attrs={"class": re.compile(r"location", re.I)}) if card else None
        rows.append({
            "id": jid,
            "title": title,
            "url": urljoin(base_url + "/", a["href"]),
            "location": loc_el.get_text(" ", strip=True) if loc_el else None,
        })
    return rows, total


def _find_jobs_in_next_data(obj) -> tuple[list[dict], int | None]:
    """Recursively locates the job-postings array inside Next.js props."""
    total: int | None = None
    best: list[dict] = []

    def walk(node):
        nonlocal total, best
        if isinstance(node, dict):
            for key in ("totalCount", "totalJobs", "total"):
                if isinstance(node.get(key), int) and total is None:
                    total = node[key]
            for key in ("jobPostings", "jobs", "postings", "items", "results"):
                val = node.get(key)
                if isinstance(val, list) and val and isinstance(val[0], dict):
                    if any(k in val[0] for k in ("jobPostingId", "jobTitle", "postingId", "title")):
                        if len(val) > len(best):
                            best = val
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(obj)
    return best, total


def _dayforce_location(job: dict) -> str | None:
    if isinstance(job.get("location"), str) and job["location"].strip():
        return job["location"].strip()
    locs = job.get("locations") or job.get("jobLocations") or []
    parts: list[str] = []
    for loc in locs:
        if isinstance(loc, str) and loc.strip():
            parts.append(loc.strip())
        elif isinstance(loc, dict):
            label = loc.get("formattedAddress") or ", ".join(
                p for p in (loc.get("city"), loc.get("state") or loc.get("province"), loc.get("country")) if p
            )
            if label and label not in parts:
                parts.append(label)
    if job.get("isVirtual") or job.get("isRemote"):
        if not any("remote" in p.lower() for p in parts):
            parts.append("Remote")
    return "; ".join(parts) or None


def _extract_job_jsonld(soup: BeautifulSoup) -> dict | None:
    for script in soup.find_all("script", type="application/ld+json"):
        if not script.string:
            continue
        try:
            data = json.loads(script.string)
        except ValueError:
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                return item
    return None


def _jsonld_location(ld: dict) -> str | None:
    locs = ld.get("jobLocation")
    if not locs:
        return "Remote" if ld.get("jobLocationType") == "TELECOMMUTE" else None
    items = locs if isinstance(locs, list) else [locs]
    places: list[str] = []
    for loc in items:
        addr = (loc.get("address") or {}) if isinstance(loc, dict) else {}
        label = ", ".join(
            p for p in (addr.get("addressLocality"), addr.get("addressRegion"), addr.get("addressCountry")) if p
        )
        if label and label not in places:
            places.append(label)
    if ld.get("jobLocationType") == "TELECOMMUTE":
        places.append("Remote")
    return "; ".join(places) or None


def _jsonld_country(ld: dict) -> str | None:
    locs = ld.get("jobLocation")
    if isinstance(locs, list) and locs:
        locs = locs[0]
    if isinstance(locs, dict):
        return (locs.get("address") or {}).get("addressCountry")
    return None


def _parse_date(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(str(raw)[:10])
    except ValueError:
        return None
