"""IBM careers, via the search API behind www.ibm.com/careers/search.

careers.ibm.com (where each job's page lives) sits behind a browser-only bot
challenge, so everything comes from the search API instead: its `body` field
holds the full posting. A job that no longer appears in the API is gone.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import date

import requests

from ..models import JobPosting, JobStub, LiveStatus
from ..text import html_to_text, parse_deadline, parse_salary
from .base import BaseScraper, register

API = "https://www-api.ibm.com/search/api/v2"
PAGE_SIZE = 100
FIELDS = ["_id", "title", "url", "body", "dcdate", "field_text_01", "field_keyword_05",
          "field_keyword_08", "field_keyword_17", "field_keyword_18", "field_keyword_19"]


@register("ibm")
class IBMScraper(BaseScraper):
    def __init__(self, config: dict, **kwargs):
        super().__init__(config, **kwargs)
        self.countries = config.get("countries") or []
        self.company = config.get("company", self.name)
        self._items: dict[str, dict] = {}

    def _query(self, must: list[dict], start: int, size: int) -> dict:
        resp = self.request("POST", API, json={
            "appId": "careers", "scopes": ["careers2"],
            "query": {"bool": {"must": []}},
            "post_filter": {"bool": {"must": must}},
            "size": size, "from": start, "sort": [{"dcdate": "desc"}],
            "lang": "zz", "localeSelector": {}, "sm": {"query": "", "lang": "zz"},
            "_source": FIELDS,
        }, headers={"Origin": "https://www.ibm.com", "Referer": "https://www.ibm.com/careers/search"})
        resp.raise_for_status()
        return resp.json()

    def _country_filter(self) -> list[dict]:
        if not self.countries:
            return []
        return [{"bool": {"should": [{"term": {"field_keyword_05": c}} for c in self.countries]}}]

    def list_jobs(self) -> Iterator[JobStub]:
        start, total = 0, None
        while True:
            hits = self._query(self._country_filter(), start, PAGE_SIZE).get("hits") or {}
            if total is None:
                total = (hits.get("total") or {}).get("value", 0)
                self.expected_total = total
            page = hits.get("hits") or []
            for h in page:
                job = h.get("_source") or {}
                job_id = job.get("field_text_01") or \
                    (re.search(r"jobId=(\d+)", job.get("url", "")) or [None, None])[1]
                if not job_id:
                    continue
                self._items[job_id] = job
                yield JobStub(job_id, job.get("title", "").strip(), job["url"],
                              job.get("field_keyword_19"))
            start += len(page)
            if not page or start >= total:
                break

    def fetch_detail(self, stub: JobStub) -> JobPosting:
        job = self._items[stub.external_id]
        text = html_to_text(job.get("body") or "")
        header = [f"{label}: {job[key]}" for label, key in
                  (("Work arrangement", "field_keyword_17"), ("Level", "field_keyword_18"))
                  if job.get(key)]
        if header:
            text = "\n".join(header) + "\n\n" + text
        posted = None
        if job.get("dcdate"):
            try:
                posted = date.fromisoformat(job["dcdate"][:10])
            except ValueError:
                pass
        closing = parse_deadline(text)
        return JobPosting(
            external_id=stub.external_id,
            title=stub.title,
            url=stub.url,
            company=self.company,
            location=stub.location,
            department=job.get("field_keyword_08"),
            posted_date=posted,
            closing_date=closing,
            closing_date_source="regex" if closing else None,
            salary_text=parse_salary(text),
            country=job.get("field_keyword_05"),
            description_text=text,
        )

    def is_live(self, url: str, meta: dict) -> LiveStatus:
        m = re.search(r"jobId=(\d+)", url)
        if not m:
            return LiveStatus.UNKNOWN
        try:
            hits = self._query([{"term": {"field_text_01": m.group(1)}}], 0, 1).get("hits") or {}
        except (requests.RequestException, ValueError):
            return LiveStatus.UNKNOWN
        return LiveStatus.LIVE if (hits.get("total") or {}).get("value") else LiveStatus.DEAD
