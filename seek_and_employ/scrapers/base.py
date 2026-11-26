"""Scraper interface and registry.

Each platform (Workday, Greenhouse, ...) gets one subclass registered under a
`type` name. sources.yaml picks the type per employer, so a second employer on a
supported platform needs only config.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from collections.abc import Iterator
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from ..models import JobPosting, JobStub, LiveStatus

REGISTRY: dict[str, type[BaseScraper]] = {}

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/129.0 Safari/537.36"
)


def register(type_name: str):
    def wrap(cls):
        cls.source_type = type_name
        REGISTRY[type_name] = cls
        return cls
    return wrap


def make_scraper(source: dict, request_delay: float = 0.5) -> BaseScraper:
    try:
        cls = REGISTRY[source["type"]]
    except KeyError:
        raise ValueError(
            f"Unknown scraper type {source['type']!r} for {source['name']}; "
            f"known types: {sorted(REGISTRY)}"
        ) from None
    # A source can ask for a slower pace than the default (sites that rate-limit).
    return cls(source, request_delay=source.get("request_delay", request_delay))


def make_session() -> requests.Session:
    session = requests.Session()
    # Longer backoff for rate limiting (429); Retry also honours Retry-After headers.
    retry = Retry(total=6, backoff_factor=3, status_forcelist=(429, 500, 502, 503, 504),
                  allowed_methods=("GET", "POST", "HEAD"))
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"})
    return session


class BaseScraper(ABC):
    source_type: str = ""

    def __init__(self, config: dict, request_delay: float = 0.5,
                 session: requests.Session | None = None):
        self.config = config
        self.name = config["name"]
        self.request_delay = request_delay
        self.session = session or make_session()
        # Set by list_jobs() when the site reports how many jobs exist; used to
        # judge whether a listing was complete before delisting anything.
        self.expected_total: int | None = None
        self._last_request = 0.0

    @abstractmethod
    def list_jobs(self) -> Iterator[JobStub]:
        """Yields every currently listed job. Raises if the listing fails part way."""

    @abstractmethod
    def fetch_detail(self, stub: JobStub) -> JobPosting:
        """Fetches one job's full details."""

    def is_live(self, url: str, meta: dict) -> LiveStatus:
        """Default link check: a 404/410, or a redirect away from the job page,
        means the posting is gone. Sites that answer 200 for missing jobs
        override this."""
        try:
            resp = self.request("GET", url, allow_redirects=True)
        except requests.RequestException:
            return LiveStatus.UNKNOWN
        if resp.status_code in (404, 410):
            return LiveStatus.DEAD
        if resp.status_code != 200:
            return LiveStatus.UNKNOWN
        original, final = urlparse(url), urlparse(resp.url)
        if final.path.rstrip("/") != original.path.rstrip("/") and \
                final.path.count("/") < original.path.count("/"):
            return LiveStatus.DEAD
        return LiveStatus.LIVE

    def request(self, method: str, url: str, **kwargs) -> requests.Response:
        """Rate-limited HTTP request."""
        wait = self.request_delay - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)
        try:
            return self.session.request(method, url, timeout=30, **kwargs)
        finally:
            self._last_request = time.monotonic()
