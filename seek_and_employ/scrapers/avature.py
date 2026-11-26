"""Avature career portals (e.g. emplois.bnc.ca/en_CA/careers).

The search page is server-rendered HTML, 20 jobs per page via ?jobOffset=N. Each
row has the job link in a <th> and portal-specific columns in <td>s (National
Bank: location, then work arrangement). Job pages hold their content in
<article class="article--details"> blocks. A removed job redirects to .../Error.

Config:
  url:      the portal base, e.g. https://emplois.bnc.ca/en_CA/careers
  columns:  names for the listing's <td> columns, e.g. [location, work_mode]
  exclude:  {column: [values]} rows to skip, e.g. {work_mode: [On-Site]}
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import datetime

import requests
from bs4 import BeautifulSoup

from ..models import JobPosting, JobStub, LiveStatus
from ..text import parse_deadline, parse_salary
from .base import BaseScraper, register

PAGE_SIZE = 20
MAX_PAGES = 200
TOGGLE_HINT = re.compile(r"\s*Press space or enter keys to toggle section visibility\s*")
LOCATIONS = re.compile(r"Location\(s\)\s*:?\s*\n([^\n]+)")
POSTED = re.compile(r"Posting date\s*:?\s*(\d{1,2}-[A-Za-z]{3}-\d{4})")


@register("avature")
class AvatureScraper(BaseScraper):
    def __init__(self, config: dict, **kwargs):
        super().__init__(config, **kwargs)
        self.base = config["url"].rstrip("/")
        self.columns = config.get("columns") or ["location"]
        self.exclude = {k: {v.lower() for v in vals}
                        for k, vals in (config.get("exclude") or {}).items()}
        self.company = config.get("company", self.name)

    def list_jobs(self) -> Iterator[JobStub]:
        seen: set[str] = set()
        for page in range(MAX_PAGES):
            resp = self.request("GET", f"{self.base}/SearchJobs/",
                                params={"jobOffset": page * PAGE_SIZE})
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")
            links = soup.select('a[data-map="job-detail-link"]') or \
                soup.select('a[href*="/JobDetail/"]')
            new = 0
            for a in links:
                url = a["href"]
                ext_id = url.rstrip("/").rsplit("/", 1)[-1]
                if ext_id in seen:
                    continue
                seen.add(ext_id)
                new += 1
                row = a.find_parent("tr")
                cells = [td.get_text(" ", strip=True) for td in row.find_all("td")] if row else []
                fields = dict(zip(self.columns, cells))
                if any(fields.get(col, "").lower() in vals for col, vals in self.exclude.items()):
                    continue
                yield JobStub(ext_id, a.get("title") or a.get_text(strip=True), url,
                              fields.get("location"), meta=fields)
            if new == 0:  # past the last page
                return
        raise RuntimeError(f"{self.name}: more than {MAX_PAGES} pages; listing cut short")

    def fetch_detail(self, stub: JobStub) -> JobPosting:
        resp = self.request("GET", stub.url)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        blocks = soup.select("article.article--details") or soup.select("main")
        text = "\n\n".join(TOGGLE_HINT.sub("\n", b.get_text("\n", strip=True)) for b in blocks)
        if stub.meta.get("work_mode"):
            text = f"Work arrangement: {stub.meta['work_mode']}\n\n{text}"

        posted = None
        m = POSTED.search(text)
        if m:
            try:
                posted = datetime.strptime(m.group(1), "%d-%b-%Y").date()
            except ValueError:
                pass
        closing = parse_deadline(text)
        # The listing says "3 possible locations"; the job page names them.
        location = stub.location
        m = LOCATIONS.search(text)
        if m:
            location = "; ".join(c.strip() for c in m.group(1).split(",") if c.strip())
        return JobPosting(
            external_id=stub.external_id,
            title=stub.title,
            url=stub.url,
            company=self.company,
            location=location,
            posted_date=posted,
            closing_date=closing,
            closing_date_source="regex" if closing else None,
            salary_text=parse_salary(text),
            description_text=text,
            meta=stub.meta,
        )

    def is_live(self, url: str, meta: dict) -> LiveStatus:
        try:
            resp = self.request("GET", url, allow_redirects=True)
        except requests.RequestException:
            return LiveStatus.UNKNOWN
        # A removed job redirects to /Error (served as 403). A bare 403 could be
        # bot protection, so on its own it proves nothing.
        if resp.status_code in (404, 410) or resp.url.rstrip("/").endswith("/Error"):
            return LiveStatus.DEAD
        return LiveStatus.LIVE if resp.status_code == 200 else LiveStatus.UNKNOWN
