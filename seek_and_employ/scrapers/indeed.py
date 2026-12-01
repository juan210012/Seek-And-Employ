"""Half-manual, user-monitored Indeed scraper (ca.indeed.com by default).

Designed strictly for interactive use while you watch a visible browser window:
  python run_daily.py --scrape-only --source Indeed

How it works:
- Launches a normal visible Chromium window (`headless=False`) via Playwright.
- Navigates to each configured Indeed search query and page.
- Never attempts to solve, click through, or bypass verification or login gates.
  Whenever Indeed displays a verification check or login gate (or no job cards
  are visible), the scraper pauses and prompts you in the terminal so YOU can
  inspect or complete any prompt in the browser window, then press Enter to
  continue (or type 'skip' / 'stop').
- Keep `enabled: false` in sources.yaml so unattended daily runs skip it; pass
  `--source Indeed` whenever you want to run an interactive monitored session.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from urllib.parse import urlencode

from bs4 import BeautifulSoup

from ..config import PROJECT_ROOT
from ..models import JobPosting, JobStub, LiveStatus
from ..text import html_to_text, parse_deadline, parse_salary
from .base import BaseScraper, register

log = logging.getLogger(__name__)

GATE_HINTS = (
    "additional verification required",
    "verify you are human",
    "just a moment",
    "checking your browser",
    "cloudflare",
    "hcaptcha",
    "recaptcha",
    "security check",
    "access denied",
    "sign in to continue",
)


def _needs_human_attention(title: str, html_text: str, expect: str = "search") -> bool:
    """True when the page shows a verification/login prompt or lacks expected job markup."""
    haystack = f"{title}\n{html_text[:6000]}".lower()
    if any(hint in haystack for hint in GATE_HINTS):
        return True
    soup = BeautifulSoup(html_text, "html.parser")
    if expect == "search":
        has_cards = bool(soup.select("[data-jk], a.jcs-JobTitle, .job_seen_beacon"))
        no_results = "did not match any jobs" in haystack or "no jobs found" in haystack
        return not has_cards and not no_results
    if expect == "detail":
        has_desc = bool(soup.select_one("#jobDescriptionText, .jobsearch-jobDescriptionText"))
        return not has_desc
    return False


class _PlaywrightBrowserSession:
    """Thin wrapper around a visible Playwright Chromium context."""

    def __init__(self, profile_dir: Path):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as e:
            raise RuntimeError(
                "Playwright is required for the interactive Indeed scraper.\n"
                "Install it once with:\n"
                "  .\\.venv\\Scripts\\pip.exe install playwright\n"
                "  .\\.venv\\Scripts\\playwright.exe install chromium"
            ) from e
        profile_dir.mkdir(parents=True, exist_ok=True)
        self._pw = sync_playwright().start()
        self._ctx = self._pw.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            headless=False,
            viewport={"width": 1280, "height": 900},
        )
        self.page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()

    def goto(self, url: str) -> None:
        self.page.goto(url, wait_until="domcontentloaded", timeout=45000)

    def title(self) -> str:
        return self.page.title()

    def content(self) -> str:
        return self.page.content()

    def close(self) -> None:
        try:
            self._ctx.close()
        finally:
            self._pw.stop()


@register("indeed")
class IndeedScraper(BaseScraper):
    def __init__(
        self,
        config: dict,
        browser_factory: Callable[[Path], object] | None = None,
        prompt_fn: Callable[[str], str] | None = None,
        **kwargs,
    ):
        super().__init__(config, **kwargs)
        self.domain = config.get("domain", "ca.indeed.com")
        self.queries = list(config.get("queries") or ["backend software engineer"])
        self.location = config.get("location", "Toronto, ON")
        self.radius = int(config.get("radius", 50))
        self.fromage = int(config.get("fromage", 14))
        self.max_pages = int(config.get("max_pages", 3))
        self.fetch_full_pages = bool(config.get("fetch_full_pages", True))
        self.profile_dir = Path(config.get("profile_dir") or (PROJECT_ROOT / "logs" / "indeed_browser_profile"))
        self._browser_factory = browser_factory or _PlaywrightBrowserSession
        self._prompt_fn = prompt_fn or input
        self._browser = None
        self._cards: dict[str, dict] = {}
        self._stopped = False

    def _ensure_browser(self):
        if self._browser is None:
            self._browser = self._browser_factory(self.profile_dir)
        return self._browser

    def close(self) -> None:
        if self._browser is not None:
            try:
                self._browser.close()
            finally:
                self._browser = None

    def _wait_for_human(self, url: str, expect: str) -> str | None:
        """Navigates to `url`. If a verification/login gate appears, pauses and
        waits for the human user to handle it in the visible browser window.
        Returns page HTML, or None if the user chose 'skip' or 'stop'."""
        browser = self._ensure_browser()
        browser.goto(url)
        while True:
            title = browser.title()
            html_text = browser.content()
            if not _needs_human_attention(title, html_text, expect=expect):
                return html_text
            answer = self._prompt_fn(
                f"\n[Indeed] Action needed in browser window ({url}).\n"
                "Complete any verification or login prompt in the browser, then press Enter "
                "to continue (or type 'skip' to skip page, 'stop' to finish Indeed scrape): "
            ).strip().lower()
            if answer == "stop":
                self._stopped = True
                return None
            if answer == "skip":
                return None

    def list_jobs(self) -> Iterator[JobStub]:
        seen: set[str] = set()
        self._stopped = False
        for query in self.queries:
            if self._stopped:
                break
            for page_idx in range(self.max_pages):
                if self._stopped:
                    break
                params = {
                    "q": query,
                    "l": self.location,
                    "radius": self.radius,
                    "fromage": self.fromage,
                    "start": page_idx * 10,
                }
                url = f"https://{self.domain}/jobs?{urlencode(params)}"
                html_text = self._wait_for_human(url, expect="search")
                if html_text is None:
                    if self._stopped:
                        break
                    continue
                cards = parse_search_html(html_text, self.domain)
                new = 0
                for card in cards:
                    jk = card["id"]
                    if jk in seen:
                        continue
                    seen.add(jk)
                    new += 1
                    self._cards[jk] = card
                    yield JobStub(
                        external_id=jk,
                        title=card["title"],
                        url=card["url"],
                        location=card.get("location"),
                    )
                if new == 0:
                    break
        self.expected_total = len(seen)

    def fetch_detail(self, stub: JobStub) -> JobPosting:
        card = self._cards.get(stub.external_id, {})
        body = card.get("snippet") or ""
        company = card.get("company") or "Indeed Employer"
        location = stub.location or card.get("location")
        salary = card.get("salary")

        if self.fetch_full_pages and not self._stopped:
            html_text = self._wait_for_human(stub.url, expect="detail")
            if html_text is not None:
                parsed = parse_detail_html(html_text)
                if parsed["description"]:
                    body = parsed["description"]
                company = parsed["company"] or company
                location = parsed["location"] or location
                salary = parsed["salary"] or salary

        closing = parse_deadline(body)
        return JobPosting(
            external_id=stub.external_id,
            title=stub.title,
            url=stub.url,
            company=company,
            location=location,
            closing_date=closing,
            closing_date_source="regex" if closing else None,
            salary_text=salary or parse_salary(body),
            country="CA" if self.domain.startswith("ca.") else None,
            description_text=body,
        )

    def is_live(self, url: str, meta: dict) -> LiveStatus:
        """Skip unattended HTTP link checks for Indeed; rely on interactive scrapes."""
        return LiveStatus.UNKNOWN


def parse_search_html(html_text: str, domain: str = "ca.indeed.com") -> list[dict]:
    soup = BeautifulSoup(html_text, "html.parser")
    cards: list[dict] = []
    seen: set[str] = set()

    for container in soup.select(".job_seen_beacon, li:has([data-jk]), div[data-jk]"):
        jk = container.get("data-jk")
        link = container.select_one("a[data-jk], a.jcs-JobTitle")
        if not jk and link:
            jk = link.get("data-jk")
        if not jk and link and link.get("href"):
            m = re.search(r"[?&]jk=([a-zA-Z0-9]+)", link["href"])
            if m:
                jk = m.group(1)
        if not jk or jk in seen:
            continue
        seen.add(jk)

        title_el = container.select_one("h2.jobTitle span[title], h2.jobTitle, a.jcs-JobTitle")
        title = title_el.get_text(" ", strip=True) if title_el else ""
        if not title:
            continue
        company_el = container.select_one('[data-testid="company-name"], .companyName')
        loc_el = container.select_one('[data-testid="text-location"], .companyLocation')
        sal_el = container.select_one(".salary-snippet-container, [data-testid='attribute_snippet_testid']")
        snip_el = container.select_one(".job-snippet, [data-testid='jobsnippet_footer'], ul")

        cards.append({
            "id": jk,
            "title": title,
            "url": f"https://{domain}/viewjob?jk={jk}",
            "company": company_el.get_text(" ", strip=True) if company_el else None,
            "location": loc_el.get_text(" ", strip=True) if loc_el else None,
            "salary": sal_el.get_text(" ", strip=True) if sal_el else None,
            "snippet": html_to_text(str(snip_el)) if snip_el else "",
        })
    return cards


def parse_detail_html(html_text: str) -> dict:
    soup = BeautifulSoup(html_text, "html.parser")
    desc_el = soup.select_one("#jobDescriptionText, .jobsearch-jobDescriptionText")
    comp_el = soup.select_one('[data-testid="inlineHeader-companyName"], .jobsearch-InlineCompanyRating')
    loc_el = soup.select_one('[data-testid="inlineHeader-companyLocation"], [data-testid="job-location"]')
    sal_el = soup.select_one("#salaryInfoAndJobType, [data-testid='jobsearch-OtherJobDetailsContainer']")
    return {
        "description": html_to_text(str(desc_el)) if desc_el else "",
        "company": comp_el.get_text(" ", strip=True) if comp_el else None,
        "location": loc_el.get_text(" ", strip=True) if loc_el else None,
        "salary": sal_el.get_text(" ", strip=True) if sal_el else None,
    }
