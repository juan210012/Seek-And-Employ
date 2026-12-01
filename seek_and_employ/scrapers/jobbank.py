"""Canada Job Bank (www.jobbank.gc.ca) public search scraper.

Queries Job Bank's server-rendered search pages for one or more keywords and a
location (e.g. "Toronto, ON"), then extracts full postings from JSON-LD or HTML.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import date
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from ..models import JobPosting, JobStub, LiveStatus
from ..text import html_to_text, parse_deadline, parse_salary
from .base import BaseScraper, register

BASE = "https://www.jobbank.gc.ca"
SEARCH_URL = f"{BASE}/jobsearch/jobsearch"
POSTING_RE = re.compile(r"/jobsearch/jobposting/(\d+)")


@register("jobbank")
class JobBankScraper(BaseScraper):
    def __init__(self, config: dict, **kwargs):
        super().__init__(config, **kwargs)
        self.queries = list(config.get("queries") or ["software developer"])
        self.location = config.get("location", "Toronto, ON")
        self.max_pages = int(config.get("max_pages", 4))
        self.days = config.get("days")  # optional Job Bank fage filter (e.g. 14 or 30)
        self._summary: dict[str, dict] = {}

    def list_jobs(self) -> Iterator[JobStub]:
        seen: set[str] = set()
        for query in self.queries:
            for page in range(1, self.max_pages + 1):
                params: dict = {
                    "searchstring": query,
                    "locationstring": self.location,
                    "sort": "M",
                    "page": page,
                }
                if self.days:
                    params["fage"] = str(self.days)
                resp = self.request("GET", SEARCH_URL, params=params)
                resp.raise_for_status()
                cards = _parse_search_cards(resp.text)
                new = 0
                for card in cards:
                    ext_id = card["id"]
                    if ext_id in seen:
                        continue
                    seen.add(ext_id)
                    new += 1
                    self._summary[ext_id] = card
                    yield JobStub(
                        external_id=ext_id,
                        title=card["title"],
                        url=card["url"],
                        location=card.get("location"),
                    )
                if new == 0:
                    break
        self.expected_total = len(seen)

    def fetch_detail(self, stub: JobStub) -> JobPosting:
        resp = self.request("GET", stub.url)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        ld = _extract_job_jsonld(soup)
        summary = self._summary.get(stub.external_id, {})

        if ld and ld.get("description"):
            body = html_to_text(str(ld["description"]))
        else:
            main = soup.find("main") or soup
            for tag in main(["script", "style", "nav", "header", "footer"]):
                tag.decompose()
            body = html_to_text(str(main))

        company = (
            ((ld or {}).get("hiringOrganization") or {}).get("name")
            or summary.get("company")
            or "Job Bank Employer"
        )
        loc = _jsonld_location(ld) or stub.location or summary.get("location")
        posted = _parse_date((ld or {}).get("datePosted"))
        closing = _parse_date((ld or {}).get("validThrough")) or parse_deadline(body)
        closing_src = "field" if _parse_date((ld or {}).get("validThrough")) else ("regex" if closing else None)
        salary = _jsonld_salary(ld) or summary.get("salary") or parse_salary(body)

        emp_type = (ld or {}).get("employmentType")
        if isinstance(emp_type, list):
            emp_type = ", ".join(str(x) for x in emp_type)

        return JobPosting(
            external_id=stub.external_id,
            title=stub.title or (ld or {}).get("title", ""),
            url=stub.url,
            company=company,
            location=loc,
            employment_type=emp_type,
            posted_date=posted,
            closing_date=closing,
            closing_date_source=closing_src,
            salary_text=salary,
            country="CA",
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
        lower = resp.text.lower()
        if "no longer available" in lower or "this job posting has expired" in lower:
            return LiveStatus.DEAD
        return LiveStatus.LIVE


def _parse_search_cards(html_text: str) -> list[dict]:
    soup = BeautifulSoup(html_text, "html.parser")
    cards: list[dict] = []
    seen: set[str] = set()
    for link in soup.find_all("a", href=POSTING_RE):
        m = POSTING_RE.search(link["href"])
        if not m:
            continue
        jid = m.group(1)
        if jid in seen:
            continue
        seen.add(jid)
        article = link.find_parent("article") or link.find_parent("li") or link
        title_el = article.select_one(".noctitle") or link.find("span", class_="noctitle") or link
        title = title_el.get_text(" ", strip=True)
        biz_el = article.select_one("li.business, .business")
        loc_el = article.select_one("li.location, .location")
        sal_el = article.select_one("li.salary, .salary")

        loc = loc_el.get_text(" ", strip=True) if loc_el else None
        if loc:
            loc = re.sub(r"^Location\s*", "", loc, flags=re.I).strip()
        sal = sal_el.get_text(" ", strip=True) if sal_el else None
        if sal:
            sal = re.sub(r"^Salary\s*", "", sal, flags=re.I).strip()

        cards.append({
            "id": jid,
            "title": title,
            "url": urljoin(BASE, f"/jobsearch/jobposting/{jid}"),
            "company": biz_el.get_text(" ", strip=True) if biz_el else None,
            "location": loc or None,
            "salary": sal or None,
        })
    return cards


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


def _jsonld_location(ld: dict | None) -> str | None:
    if not ld:
        return None
    locs = ld.get("jobLocation")
    if not locs:
        return "Remote" if ld.get("jobLocationType") == "TELECOMMUTE" else None
    items = locs if isinstance(locs, list) else [locs]
    places: list[str] = []
    for loc in items:
        addr = (loc.get("address") or {}) if isinstance(loc, dict) else {}
        label = ", ".join(
            p for p in (addr.get("addressLocality"), addr.get("addressRegion")) if p
        )
        if label and label not in places:
            places.append(label)
    return "; ".join(places) or None


def _jsonld_salary(ld: dict | None) -> str | None:
    if not ld:
        return None
    sal = ld.get("baseSalary")
    if not isinstance(sal, dict):
        return None
    val = sal.get("value") or {}
    cur = sal.get("currency") or "CAD"
    if isinstance(val, dict):
        lo, hi, unit = val.get("minValue"), val.get("maxValue"), val.get("unitText", "")
        if lo and hi:
            return f"{cur} {lo}-{hi}/{unit}".rstrip("/")
        if lo or val.get("value"):
            return f"{cur} {lo or val.get('value')}/{unit}".rstrip("/")
    return None


def _parse_date(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(str(raw)[:10])
    except ValueError:
        return None
