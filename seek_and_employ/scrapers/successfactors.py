"""SAP SuccessFactors career sites. Three ways to list jobs, depending on the site:

successfactors_rss     Every open job, with its description, is in an RSS feed at
                       /sitemap.xml (e.g. jobs.scotiabank.com). One request.
successfactors_search  Classic search pages, /search/?q=&startrow=N, with each
                       job's description on its own page (e.g. jobs.canadalife.com).
successfactors_unify   Newer sites whose search page loads results from
                       POST /services/recruiting/v1/jobs (e.g. careers.cn.ca).

Job pages carry the description in an itemprop="description" element. A removed
job either redirects to /errorpage/ (HTTP 200) or, on Unify sites, renders a
page with no description at all; the link check treats both as dead.
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from ..models import JobPosting, JobStub, LiveStatus
from ..text import html_to_text, parse_date, parse_deadline, parse_posted_date, parse_salary
from .base import BaseScraper, register

G = "{http://base.google.com/ns/1.0}"
TITLE_LOCATION = re.compile(r"\s*\([^()]*\)\s*$")
JOB_PATH = re.compile(r"/job/[^/]+/(\d+)(?:-[a-z]{2}_[A-Z]{2})?/?$")
ISO3 = {"CAN": "CA", "USA": "US"}
PROVINCES = {"AB", "BC", "MB", "NB", "NL", "NS", "NT", "NU", "ON", "PE", "QC", "SK", "YT"}
MAX_PAGES = 300


def _country(parts: list[str]) -> str:
    """Locations look like "City, Province, CA, Postal" but vary by site, and a
    US state code can also be "CA". The country is the right-most 2-letter code
    (or CAN/USA) after skipping postal codes. Some sites stop at the province
    ("Mont-Royal, QC"), which means Canada."""
    for part in reversed([p for p in parts if p]):   # "München, DEU, " ends empty
        if part.upper() in ISO3:
            return ISO3[part.upper()]
        if len(part) == 3 and part.isalpha() and part.isupper():
            return part  # another ISO-3 country, e.g. MEX, GBR
        if len(part) == 2 and part.isalpha():
            return "CA" if part.upper() in PROVINCES else part.upper()
        if not any(c.isdigit() for c in part):
            break
    return ""


class _SuccessFactorsBase(BaseScraper):
    def __init__(self, config: dict, **kwargs):
        super().__init__(config, **kwargs)
        self.base = config["url"].rstrip("/")
        self.countries = {c.upper() for c in config.get("countries") or []}
        self.company = config.get("company", self.name)

    def _wanted(self, location: str) -> tuple[bool, str]:
        country = _country([p.strip() for p in (location or "").split(",")])
        # An unknown country is kept; the location pre-filter still applies.
        return (not self.countries or not country or country in self.countries), country

    def fetch_detail(self, stub: JobStub) -> JobPosting:
        """Reads a job page (classic and Unify sites share the markup)."""
        resp = self.request("GET", stub.url)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        # Unify pages split the description over several elements.
        parts = soup.select('[itemprop="description"]') or soup.select(".jobdescription")
        if not parts:
            raise RuntimeError("job page has no description (removed or changed layout)")
        text = "\n\n".join(html_to_text(str(p)) for p in parts)

        location = stub.location
        geo = soup.select_one(".jobGeoLocation")
        geo_text = geo.get_text(" ", strip=True) if geo else ""
        if "," in geo_text and len(geo_text) > len(location or ""):
            location = geo_text
        posted = None
        when = soup.select_one('[itemprop="datePosted"]')
        if when is not None:
            raw = when.get("content") or when.get_text(strip=True)
            for fmt in ("%a %b %d %H:%M:%S UTC %Y", "%Y-%m-%d"):
                try:
                    posted = datetime.strptime(raw.strip(), fmt).date()
                    break
                except ValueError:
                    pass
        closing = parse_deadline(text)
        return JobPosting(
            external_id=stub.external_id,
            title=stub.title,
            url=stub.url,
            company=self.company,
            location=location,
            department=stub.meta.get("department"),
            posted_date=posted,
            closing_date=closing,
            closing_date_source="regex" if closing else None,
            salary_text=parse_salary(text),
            country=stub.meta.get("country") or None,
            description_text=text,
            meta=stub.meta,
        )

    def is_live(self, url: str, meta: dict) -> LiveStatus:
        try:
            resp = self.request("GET", url, allow_redirects=True)
        except requests.RequestException:
            return LiveStatus.UNKNOWN
        if resp.status_code in (404, 410) or "errorpage" in resp.url.lower():
            return LiveStatus.DEAD
        if resp.status_code != 200:
            return LiveStatus.UNKNOWN
        if 'itemprop="description"' not in resp.text and "jobdescription" not in resp.text:
            return LiveStatus.DEAD  # Unify sites render an empty job page
        return LiveStatus.LIVE


@register("successfactors_rss")
class SuccessFactorsRSSScraper(_SuccessFactorsBase):
    def __init__(self, config: dict, **kwargs):
        super().__init__(config, **kwargs)
        self.feed_url = self.base + config.get("feed_path", "/sitemap.xml")
        self._items: dict[str, ET.Element] = {}

    def list_jobs(self) -> Iterator[JobStub]:
        resp = self.request("GET", self.feed_url)
        resp.raise_for_status()
        root = ET.fromstring(resp.content)
        items = root.findall("./channel/item")
        if not items:
            raise RuntimeError(f"{self.name}: feed has no jobs")

        stubs = []
        for item in items:
            location = item.findtext(f"{G}location") or ""
            parts = [p.strip() for p in location.split(",")]
            country = _country(parts)
            if self.countries and country not in self.countries:
                continue
            ext_id = item.findtext("guid") or item.findtext(f"{G}id")
            self._items[ext_id] = item
            stubs.append(JobStub(
                external_id=ext_id,
                title=TITLE_LOCATION.sub("", item.findtext("title") or ""),
                url=item.findtext("link"),
                location=", ".join(parts[:3]) if len(parts) > 2 else location,
                meta={"country": country},
            ))
        self.expected_total = len(stubs)
        yield from stubs

    def fetch_detail(self, stub: JobStub) -> JobPosting:
        item = self._items[stub.external_id]
        text = html_to_text(html.unescape(item.findtext("description") or ""))
        posted = _parse_rss_posted_date(item, text)
        closing, source = parse_deadline(text), "regex"
        expires = item.findtext(f"{G}expiration_date")
        if not closing and expires:
            try:
                closing, source = date.fromisoformat(expires[:10]), "field"
            except ValueError:
                closing = None
        return JobPosting(
            external_id=stub.external_id,
            title=stub.title,
            url=stub.url,
            company=self.company,
            location=stub.location,
            department=item.findtext(f"{G}job_function"),
            posted_date=posted,
            closing_date=closing,
            closing_date_source=source if closing else None,
            salary_text=parse_salary(text),
            country=stub.meta.get("country"),
            description_text=text,
            meta=stub.meta,
        )


def _parse_rss_posted_date(item: ET.Element, text: str) -> date | None:
    """Extracts posted_date from RSS <pubDate>, <g:posted_date>/<g:publish_date>, or body text."""
    for tag in ("pubDate", f"{G}posted_date", f"{G}publish_date", f"{G}date_posted"):
        raw = (item.findtext(tag) or "").strip()
        if not raw:
            continue
        try:
            return parsedate_to_datetime(raw).date()
        except (TypeError, ValueError):
            pass
        d = parse_date(raw)
        if d:
            return d
    return parse_posted_date(text)


@register("successfactors_search")
class SuccessFactorsSearchScraper(_SuccessFactorsBase):
    """Pages through /search/?q=&startrow=N until a page adds no new jobs. Page
    size varies by site (20 or 25), so the offset advances by what was found."""

    def list_jobs(self) -> Iterator[JobStub]:
        seen: set[str] = set()
        startrow = 0
        for _ in range(MAX_PAGES):
            resp = self.request("GET", f"{self.base}/search/",
                                params={"q": "", "startrow": startrow})
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")
            links = soup.select("a.jobTitle-link") or soup.select('a[href*="/job/"]')
            new = 0
            for a in links:
                url = urljoin(self.base + "/", a["href"])
                m = JOB_PATH.search(url)
                if not m or m.group(1) in seen:
                    continue
                seen.add(m.group(1))
                new += 1
                row = a.find_parent("tr") or a.find_parent("li") or a.parent
                loc_el = row.select_one(".jobLocation") if row else None
                location = loc_el.get_text(" ", strip=True) if loc_el else ""
                keep, country = self._wanted(location)
                if keep:
                    yield JobStub(m.group(1), a.get_text(" ", strip=True), url,
                                  location or None, meta={"country": country})
            if new == 0:
                return
            startrow += new
        raise RuntimeError(f"{self.name}: more than {MAX_PAGES} pages; listing cut short")


@register("successfactors_unify")
class SuccessFactorsUnifyScraper(_SuccessFactorsBase):
    PAGE_SIZE = 10

    def list_jobs(self) -> Iterator[JobStub]:
        locale = self.config.get("locale", "en_US")
        seen: set[str] = set()
        for page in range(MAX_PAGES * 3):
            resp = self.request("POST", f"{self.base}/services/recruiting/v1/jobs", json={
                # Only date sorting gives stable pages; others repeat jobs across pages.
                "locale": locale, "pageNumber": page, "sortBy": "date", "keywords": "",
                "location": "", "facetFilters": {}, "brand": "", "skills": [],
                "categoryId": 0, "alertId": "", "rcmCandidateId": "",
            }, headers={"Accept": "application/json"})
            resp.raise_for_status()
            data = resp.json()
            if page == 0:
                site_total = data.get("totalJobs") or 0
            results = data.get("jobSearchResult") or []
            new = 0
            for item in results:
                job = item.get("response") or {}
                ext_id = str(job.get("id", ""))
                if not ext_id or ext_id in seen:
                    continue
                seen.add(ext_id)
                new += 1
                location = re.sub(r"<[^>]+>", "", "; ".join(job.get("jobLocationShort") or []))
                first = location.split(";")[0]
                keep, country = self._wanted(first)
                if not keep:
                    continue
                title = html.unescape(job.get("unifiedStandardTitle") or job.get("urlTitle", ""))
                url_slug = html.unescape(job.get("urlTitle") or "job")
                url = f"{self.base}/job/{url_slug}/{ext_id}-{locale}/"
                # Drop postal codes ("Dorval, QC, CAN, H4S 1Y9" -> "Dorval, QC, CAN").
                clean = "; ".join(", ".join(p.strip() for p in loc.split(",")[:3])
                                  for loc in location.split(";") if loc.strip())
                units = job.get("businessUnit_obj") or []
                yield JobStub(ext_id, title, url, clean or None,
                              meta={"country": country, "department": units[0] if units else None})
            if not results or (page + 1) * self.PAGE_SIZE >= site_total:
                break
        else:
            raise RuntimeError(f"{self.name}: listing cut short")
        # The site's total counts every country; compare it with all jobs seen,
        # not just the ones kept, before trusting this listing.
        if site_total and len(seen) < site_total * 0.95:
            raise RuntimeError(f"{self.name}: saw {len(seen)} of {site_total} jobs")
