"""GC Jobs, the Government of Canada's public service job site
(emploisfp-psjobs.cfp-psc.gc.ca, run by the Public Service Commission).

The search page is a shell that loads its results by requesting itself again
with isSecondPartOfPage=1; the same works for each results page
(page2440?requestedPage=N). Each result gives the title, closing date,
department, location, official-language requirement and salary. A job's page
(page1800?poster=ID) holds the full posting, except for ads hosted on the hiring
organization's own site, where only the result summary is available.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import date, datetime

import requests
from bs4 import BeautifulSoup

from ..models import JobPosting, JobStub, LiveStatus
from ..text import html_to_text, parse_posted_date, parse_salary
from .base import BaseScraper, register

BASE = "https://emploisfp-psjobs.cfp-psc.gc.ca/psrs-srfp/applicant"
SEARCH = ("page2440?fromAdvancedSearch=true&title=&locationsFilter=&departments="
          "&officialLanguage=&referenceNumber=&selectionProcessNumber=&adminCombo="
          "&tab=1&search=Search%20jobs&log=false")
MAX_PAGES = 200
EXTERNAL = "You will leave the GC Jobs Web site"
LOADING = "The page is being updated"
DEADLINE = re.compile(r"(?:Closing date|Deadline):?\s*([A-Z][a-z]+ \d{1,2},? \d{4})")


@register("gcjobs")
class GCJobsScraper(BaseScraper):
    def __init__(self, config: dict, **kwargs):
        super().__init__(config, **kwargs)
        self.company = config.get("company", "Government of Canada")
        self._summary: dict[str, dict] = {}

    def _results(self, path: str) -> str:
        """Loads a results page: the shell first (sets up the session), then its
        second part, which carries the actual results."""
        self.request("GET", f"{BASE}/{path}").raise_for_status()
        resp = self.request("GET", f"{BASE}/{path}&isSecondPartOfPage=1&isInitialNetworkCheck=1")
        resp.raise_for_status()
        return resp.text

    def list_jobs(self) -> Iterator[JobStub]:
        seen: set[str] = set()
        last_page = None
        for page in range(1, MAX_PAGES + 1):
            path = SEARCH if page == 1 else f"page2440?requestedPage={page}&fromPage=1&tab=1&log=false"
            html = self._results(path)
            if last_page is None:
                pages = [int(n) for n in re.findall(r"requestedPage=(\d+)", html)]
                last_page = max(pages) if pages else 1
            soup = BeautifulSoup(html, "html.parser")
            new = 0
            for item in soup.select("li.searchResult"):
                link = item.find("a", href=re.compile(r"page1800\?poster=\d+"))
                if not link:
                    continue
                poster = re.search(r"poster=(\d+)", link["href"]).group(1)
                if poster in seen:
                    continue
                seen.add(poster)
                new += 1
                cells = [[line.strip() for line in c.get_text("\n").split("\n") if line.strip()]
                         for c in item.select(".tableCell")]
                left = cells[0] if cells else []
                right = cells[1] if len(cells) > 1 else []
                closing = next((re.sub(r"^Closing date:\s*", "", x) for x in left
                                if x.startswith("Closing date")), None)
                others = [x for x in left if not x.startswith("Closing date")]
                # Lines starting "-" are department sub-units ("- Field Operations").
                department = " ".join(others[:1] + [x for x in others[1:] if x.startswith("-")])
                places = [x for x in others[1:] if not x.startswith("-")]
                summary = {
                    "closing": closing,
                    "department": department or None,
                    "location": "; ".join(places) or None,
                    "language": right[0] if right else None,
                    "salary": right[1] if len(right) > 1 else None,
                }
                self._summary[poster] = summary
                yield JobStub(poster, link.get_text(" ", strip=True),
                              f"{BASE}/page1800?poster={poster}&toggleLanguage=en",
                              _readable(summary["location"]), meta={"language": summary["language"]})
            if not new or page >= last_page:
                break
        self.expected_total = len(seen)

    def fetch_detail(self, stub: JobStub) -> JobPosting:
        info = self._summary.get(stub.external_id, {})
        header = [f"{label}: {info[key]}" for label, key in
                  (("Department", "department"), ("Location", "location"),
                   ("Official language requirement", "language"), ("Salary", "salary"))
                  if info.get(key)]
        page = self._job_page(stub.url)
        if EXTERNAL in page:
            body = ("This job is advertised on the hiring organization's own website; "
                    "only the GC Jobs summary above is available.")
        else:
            soup = BeautifulSoup(page, "html.parser")
            main = soup.find("main") or soup
            for tag in main(["script", "style", "nav", "header", "footer"]):
                tag.decompose()
            body = html_to_text(str(main))
        closing = None
        if info.get("closing"):
            try:
                closing = date.fromisoformat(info["closing"][:10])
            except ValueError:
                pass
        posted = parse_posted_date(body)
        return JobPosting(
            external_id=stub.external_id,
            title=stub.title,
            url=stub.url,
            company=info.get("department") or self.company,
            location=stub.location,
            department=info.get("department"),
            posted_date=posted,
            closing_date=closing,
            closing_date_source="field" if closing else None,
            salary_text=parse_salary(info.get("salary") or "") or info.get("salary"),
            country="CA",
            description_text="\n".join(header) + "\n\n" + body,
            meta=stub.meta,
        )

    def _job_page(self, url: str) -> str:
        """Some job pages load in two parts like the search page."""
        resp = self.request("GET", url)
        resp.raise_for_status()
        if LOADING in resp.text and EXTERNAL not in resp.text:
            resp = self.request("GET", f"{url}&isSecondPartOfPage=1")
            resp.raise_for_status()
        return resp.text

    def is_live(self, url: str, meta: dict) -> LiveStatus:
        """GC Jobs keeps old postings online indefinitely (poster 1 is from 2001),
        so a page loading proves nothing: a posting is dead once its closing date
        or deadline has passed."""
        try:
            page = self._job_page(url)
        except requests.RequestException:
            return LiveStatus.UNKNOWN
        text = re.sub(r"\s+", " ", BeautifulSoup(page, "html.parser").get_text(" "))
        m = DEADLINE.search(text)
        if not m:
            return LiveStatus.UNKNOWN
        try:
            deadline = datetime.strptime(m.group(1).replace(",", ""), "%B %d %Y").date()
        except ValueError:
            return LiveStatus.UNKNOWN
        return LiveStatus.DEAD if deadline < date.today() else LiveStatus.LIVE


def _readable(location: str | None) -> str | None:
    """"Borden (Ontario)" -> "Borden, Ontario" so the location filter can read it."""
    if not location:
        return None
    return re.sub(r"\s*\(([^)]+)\)", r", \1", location)
