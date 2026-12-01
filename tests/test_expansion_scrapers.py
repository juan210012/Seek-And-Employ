"""Unit tests for all expansion scrapers:
Greenhouse, Ashby, SmartRecruiters, Oracle HCM, Dayforce, Job Bank, Adzuna, and
half-manual user-monitored Indeed.
"""

from __future__ import annotations

import json
from datetime import date

import pytest

from seek_and_employ.config import load_settings, load_sources
from seek_and_employ.models import LiveStatus
from seek_and_employ.scrapers import REGISTRY, make_scraper
from seek_and_employ.scrapers.greenhouse import infer_location_country
from seek_and_employ.scrapers.indeed import IndeedScraper, _needs_human_attention
from seek_and_employ.vpn import VPNError, vpn_session


class FakeResp:
    def __init__(self, status: int = 200, payload=None, text: str = "", url: str = ""):
        self.status_code = status
        self._payload = payload
        self.text = text
        self.url = url

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeSession:
    def __init__(self, handler):
        self.handler = handler
        self.calls: list[tuple[str, str, dict]] = []

    def request(self, method, url, timeout=None, **kw):
        self.calls.append((method, url, kw))
        return self.handler(method, url, kw)


# ---------------------------------------------------------------------------
# Greenhouse
# ---------------------------------------------------------------------------
def test_greenhouse_list_detail_and_live():
    payload = {
        "jobs": [
            {
                "id": 9001,
                "title": "Senior Backend Engineer",
                "absolute_url": "https://boards.greenhouse.io/stripe/jobs/9001",
                "location": {"name": "Toronto, ON"},
                "offices": [{"name": "Toronto"}, {"name": "Remote - Canada"}],
                "departments": [{"name": "Payments Core"}],
                "first_published": "2026-11-15T10:00:00Z",
                "content": "&lt;p&gt;Build Python &amp; PostgreSQL APIs. Salary $160,000 - $195,000. Apply by December 20, 2026.&lt;/p&gt;",
            }
        ]
    }

    def route(method, url, kw):
        if url.endswith("/stripe/jobs"):
            return FakeResp(payload=payload)
        if url.endswith("/jobs/9001"):
            return FakeResp(status=200, payload=payload["jobs"][0])
        return FakeResp(status=404)

    s = make_scraper({"name": "Stripe", "type": "greenhouse", "url": "https://boards.greenhouse.io/stripe"}, request_delay=0)
    s.session = FakeSession(route)
    stubs = list(s.list_jobs())
    assert len(stubs) == 1 and s.expected_total == 1
    assert stubs[0].external_id == "9001"

    p = s.fetch_detail(stubs[0])
    assert p.title == "Senior Backend Engineer"
    assert p.company == "Stripe"
    assert "Toronto, ON" in p.location and "Remote - Canada" in p.location
    assert p.department == "Payments Core"
    assert p.posted_date == date(2026, 11, 15)
    assert p.closing_date == date(2026, 12, 20)
    assert "$160,000" in (p.salary_text or "")
    assert "Build Python & PostgreSQL APIs." in p.description_text
    assert s.is_live("https://boards.greenhouse.io/stripe/jobs/9001", {}) is LiveStatus.LIVE
    assert s.is_live("https://boards.greenhouse.io/stripe/jobs/9999", {}) is LiveStatus.DEAD


# ---------------------------------------------------------------------------
# Ashby
# ---------------------------------------------------------------------------
def test_ashby_list_detail_and_live():
    payload = {
        "jobs": [
            {
                "id": "ash-1",
                "title": "Staff Python Engineer",
                "location": "Toronto, ON",
                "secondaryLocations": [{"location": "Canada (Remote)"}],
                "isRemote": True,
                "isListed": True,
                "workplaceType": "Hybrid",
                "department": "Engineering",
                "employmentType": "FullTime",
                "publishedAt": "2026-11-10T08:00:00Z",
                "jobUrl": "https://jobs.ashbyhq.com/wealthsimple/ash-1",
                "descriptionHtml": "<p>Design high-throughput Django &amp; FastAPI services.</p>",
                "compensation": {"compensationTierSummary": "CA$150K - CA$185K"},
                "address": {"postalAddress": {"addressCountry": "Canada"}},
            },
            {
                "id": "ash-unlisted",
                "title": "Hidden Role",
                "isListed": False,
            },
        ]
    }
    s = make_scraper({"name": "Wealthsimple", "type": "ashby", "url": "https://jobs.ashbyhq.com/wealthsimple"}, request_delay=0)
    s.session = FakeSession(lambda m, u, kw: FakeResp(payload=payload))

    stubs = list(s.list_jobs())
    assert [x.external_id for x in stubs] == ["ash-1"]
    p = s.fetch_detail(stubs[0])
    assert p.company == "Wealthsimple"
    assert "Toronto, ON" in p.location and "Canada (Remote)" in p.location
    assert p.department == "Engineering"
    assert p.salary_text == "CA$150K - CA$185K"
    assert p.country == "CA"
    assert "Workplace type: Hybrid" in p.description_text
    assert s.is_live("https://jobs.ashbyhq.com/wealthsimple/ash-1", {}) is LiveStatus.LIVE
    assert s.is_live("https://jobs.ashbyhq.com/wealthsimple/gone", {}) is LiveStatus.DEAD


# ---------------------------------------------------------------------------
# SmartRecruiters
# ---------------------------------------------------------------------------
def test_smartrecruiters_list_detail_and_live():
    listing = {
        "totalFound": 2,
        "content": [
            {"id": "7440000999888", "name": "Backend Developer", "location": {"city": "Toronto", "region": "ON", "country": "ca", "remote": True}},
            {"id": "7440000111222", "name": "US Role", "location": {"city": "Austin", "region": "TX", "country": "us", "remote": False}},
        ],
    }
    detail = {
        "id": "7440000999888",
        "name": "Backend Developer",
        "postingUrl": "https://jobs.smartrecruiters.com/Videotron/7440000999888-backend-developer",
        "company": {"name": "Freedom Mobile"},
        "department": {"label": "IT Engineering"},
        "typeOfEmployment": {"label": "Full-time"},
        "releasedDate": "2026-11-18T12:00:00.000Z",
        "location": {"city": "Toronto", "region": "ON", "country": "ca", "remote": True},
        "jobAd": {
            "sections": {
                "jobDescription": {"title": "Role", "text": "<p>Build telecom APIs in Python.</p>"},
                "qualifications": {"title": "Requirements", "text": "<ul><li>PostgreSQL</li></ul>"},
            }
        },
    }

    def route(m, url, kw):
        if url.endswith("/postings"):
            return FakeResp(payload=listing)
        if url.endswith("/postings/7440000999888"):
            return FakeResp(payload=detail)
        return FakeResp(status=404)

    s = make_scraper(
        {"name": "Videotron", "type": "smartrecruiters", "url": "https://jobs.smartrecruiters.com/Videotron", "countries": ["CA"]},
        request_delay=0,
    )
    s.session = FakeSession(route)
    stubs = list(s.list_jobs())
    assert [x.external_id for x in stubs] == ["7440000999888"]

    p = s.fetch_detail(stubs[0])
    assert p.company == "Freedom Mobile"
    assert p.country == "CA"
    assert "Toronto, ON, CA (Remote)" == p.location
    assert "Build telecom APIs in Python." in p.description_text
    assert s.is_live(p.url, p.meta) is LiveStatus.LIVE
    assert s.is_live("https://jobs.smartrecruiters.com/Videotron/7440000999888-backend-developer", {}) is LiveStatus.LIVE
    assert s.is_live("https://jobs.smartrecruiters.com/Videotron/9999999999-gone", {}) is LiveStatus.DEAD


# ---------------------------------------------------------------------------
# Oracle HCM
# ---------------------------------------------------------------------------
def test_oracle_hcm_list_detail_and_live():
    list_payload = {
        "items": [
            {
                "TotalJobsCount": 1,
                "requisitionList": [
                    {
                        "Id": "4410",
                        "Title": "Senior Systems Developer",
                        "PrimaryLocation": "Toronto, ON, Canada",
                        "secondaryLocations": [{"Name": "Oakville, ON, Canada"}],
                    }
                ],
            }
        ]
    }
    detail_payload = {
        "items": [
            {
                "Id": "4410",
                "Title": "Senior Systems Developer",
                "PrimaryLocation": "Toronto, ON, Canada",
                "PrimaryLocationCountry": "CA",
                "Organization": "Digital Transit",
                "WorkerType": "Regular",
                "WorkplaceType": "Hybrid",
                "ExternalPostedStartDate": "2026-11-12",
                "ExternalPostedEndDate": "2026-12-15",
                "ExternalDescriptionStr": "<p>Develop backend transit telemetry services.</p>",
                "ExternalQualificationsStr": "<p>Python, SQL, REST APIs.</p>",
            }
        ]
    }

    def route(m, url, kw):
        if "recruitingCEJobRequisitions" in url:
            return FakeResp(payload=list_payload)
        if "recruitingCEJobRequisitionDetails" in url:
            if 'Id="4410"' in (kw.get("params") or {}).get("finder", ""):
                return FakeResp(payload=detail_payload)
            return FakeResp(payload={"items": []})
        return FakeResp(status=404)

    s = make_scraper(
        {"name": "Metrolinx", "type": "oracle_hcm", "url": "https://metrolinx.oraclecloud.com/hcmUI/CandidateExperience/en/sites/NX_1"},
        request_delay=0,
    )
    assert s.site_number == "NX_1"
    s.session = FakeSession(route)
    stubs = list(s.list_jobs())
    assert [x.external_id for x in stubs] == ["4410"]
    assert stubs[0].location == "Toronto, ON, Canada; Oakville, ON, Canada"

    p = s.fetch_detail(stubs[0])
    assert p.department == "Digital Transit"
    assert (p.closing_date, p.closing_date_source) == (date(2026, 12, 15), "field")
    assert "Workplace type: Hybrid" in p.description_text
    assert s.is_live(stubs[0].url, {}) is LiveStatus.LIVE
    assert s.is_live("https://metrolinx.oraclecloud.com/hcmUI/CandidateExperience/en/sites/NX_1/job/9999", {}) is LiveStatus.DEAD


# ---------------------------------------------------------------------------
# Dayforce
# ---------------------------------------------------------------------------
def test_dayforce_next_data_and_jsonld_detail():
    next_data = {
        "props": {
            "pageProps": {
                "totalCount": 1,
                "jobPostings": [
                    {
                        "jobPostingId": 7788,
                        "jobTitle": "Python Platform Engineer",
                        "locations": [{"city": "Toronto", "province": "ON", "country": "CA"}],
                        "department": "Trading Tech",
                    }
                ],
            }
        }
    }
    list_html = f'<html><head><script id="__NEXT_DATA__" type="application/json">{json.dumps(next_data)}</script></head><body></body></html>'
    ld = {
        "@type": "JobPosting",
        "title": "Python Platform Engineer",
        "datePosted": "2026-11-19",
        "validThrough": "2026-12-30",
        "employmentType": "FULL_TIME",
        "hiringOrganization": {"name": "Questrade"},
        "jobLocation": {"address": {"addressLocality": "Toronto", "addressRegion": "ON", "addressCountry": "CA"}},
        "description": "<p>Build resilient brokerage APIs with Python &amp; PostgreSQL.</p>",
    }
    detail_html = f'<html><head><script type="application/ld+json">{json.dumps(ld)}</script></head><body></body></html>'

    def route(m, url, kw):
        if url.endswith("/jobs/7788"):
            return FakeResp(text=detail_html, url=url)
        if url.endswith("/jobs/gone"):
            return FakeResp(status=404, url=url)
        return FakeResp(text=list_html, url=url)

    s = make_scraper(
        {"name": "Questrade", "type": "dayforce", "url": "https://jobs.dayforcehcm.com/en-CA/questrade/CANDIDATEPORTAL"},
        request_delay=0,
    )
    s.session = FakeSession(route)
    stubs = list(s.list_jobs())
    assert [x.external_id for x in stubs] == ["7788"] and s.expected_total == 1

    p = s.fetch_detail(stubs[0])
    assert p.company == "Questrade"
    assert p.location == "Toronto, ON, CA"
    assert p.posted_date == date(2026, 11, 19)
    assert p.closing_date == date(2026, 12, 30)
    assert "resilient brokerage APIs" in p.description_text
    assert s.is_live(stubs[0].url, {}) is LiveStatus.LIVE
    assert s.is_live("https://jobs.dayforcehcm.com/en-CA/questrade/CANDIDATEPORTAL/jobs/gone", {}) is LiveStatus.DEAD


# ---------------------------------------------------------------------------
# Job Bank Canada
# ---------------------------------------------------------------------------
def test_jobbank_search_detail_and_live():
    search_html = """
    <html><body>
      <article>
        <a href="/jobsearch/jobposting/42000123?source=searchresults">
          <span class="noctitle">Backend Python Developer</span>
        </a>
        <ul>
          <li class="business">Maple Fintech Inc.</li>
          <li class="location">Location Toronto (ON)</li>
          <li class="salary">Salary $110,000 annually</li>
        </ul>
      </article>
    </body></html>
    """
    ld = {
        "@type": "JobPosting",
        "title": "Backend Python Developer",
        "datePosted": "2026-11-20",
        "validThrough": "2026-12-20",
        "hiringOrganization": {"name": "Maple Fintech Inc."},
        "jobLocation": {"address": {"addressLocality": "Toronto", "addressRegion": "ON"}},
        "baseSalary": {"currency": "CAD", "value": {"minValue": 110000, "maxValue": 130000, "unitText": "YEAR"}},
        "description": "<p>Develop RESTful APIs in Django and FastAPI.</p>",
    }
    detail_html = f'<html><head><script type="application/ld+json">{json.dumps(ld)}</script></head><body></body></html>'
    expired_html = "<html><body><p>This job posting has expired.</p></body></html>"

    def route(m, url, kw):
        if "/jobsearch/jobsearch" in url:
            page = (kw.get("params") or {}).get("page", 1)
            return FakeResp(text=search_html if page == 1 else "<html></html>")
        if url.endswith("/42000123"):
            return FakeResp(text=detail_html, url=url)
        return FakeResp(text=expired_html, url=url)

    s = make_scraper(
        {"name": "Job Bank Canada", "type": "jobbank", "queries": ["python developer"], "location": "Toronto, ON", "max_pages": 2},
        request_delay=0,
    )
    s.session = FakeSession(route)
    stubs = list(s.list_jobs())
    assert [x.external_id for x in stubs] == ["42000123"]

    p = s.fetch_detail(stubs[0])
    assert p.company == "Maple Fintech Inc."
    assert p.location == "Toronto, ON"
    assert p.salary_text == "CAD 110000-130000/YEAR"
    assert p.country == "CA"
    assert "Django and FastAPI" in p.description_text
    assert s.is_live(stubs[0].url, {}) is LiveStatus.LIVE
    assert s.is_live("https://www.jobbank.gc.ca/jobsearch/jobposting/99999", {}) is LiveStatus.DEAD


# ---------------------------------------------------------------------------
# Adzuna API
# ---------------------------------------------------------------------------
def test_adzuna_requires_credentials(monkeypatch):
    monkeypatch.delenv("ADZUNA_APP_ID", raising=False)
    monkeypatch.delenv("ADZUNA_APP_KEY", raising=False)
    s = make_scraper({"name": "Adzuna Canada", "type": "adzuna"}, request_delay=0)
    with pytest.raises(RuntimeError, match="ADZUNA_APP_ID"):
        list(s.list_jobs())


def test_adzuna_list_and_detail():
    payload = {
        "results": [
            {
                "id": "adz-55",
                "title": "Python API Engineer",
                "redirect_url": "https://www.adzuna.ca/details/adz-55",
                "company": {"display_name": "Northstar Cloud"},
                "location": {"display_name": "Toronto, Ontario"},
                "category": {"label": "IT Jobs"},
                "contract_time": "full_time",
                "created": "2026-11-22T09:00:00Z",
                "salary_min": 120000,
                "salary_max": 145000,
                "description": "<p>Own Python/PostgreSQL microservices.</p>",
            }
        ]
    }
    s = make_scraper(
        {"name": "Adzuna Canada", "type": "adzuna", "app_id": "id1", "app_key": "key1", "queries": ["python"]},
        request_delay=0,
    )
    s.session = FakeSession(lambda m, u, kw: FakeResp(payload=payload))
    stubs = list(s.list_jobs())
    assert [x.external_id for x in stubs] == ["adz-55"]

    p = s.fetch_detail(stubs[0])
    assert p.company == "Northstar Cloud"
    assert p.salary_text == "$120,000 - $145,000"
    assert p.posted_date == date(2026, 11, 22)
    assert p.country == "CA"
    assert s.is_live(p.url, {}) is LiveStatus.UNKNOWN


# ---------------------------------------------------------------------------
# Indeed (half-manual user-monitored interactive scraper)
# ---------------------------------------------------------------------------
INDEED_GATE_HTML = "<html><head><title>Just a moment...</title></head><body>Additional Verification Required</body></html>"
INDEED_SEARCH_HTML = """
<html><head><title>backend jobs in Toronto, ON | Indeed</title></head><body>
  <div class="job_seen_beacon" data-jk="jk12345">
    <h2 class="jobTitle"><a class="jcs-JobTitle" data-jk="jk12345" href="/rc/clk?jk=jk12345"><span title="Backend Engineer">Backend Engineer</span></a></h2>
    <span data-testid="company-name">TorTech Labs</span>
    <div data-testid="text-location">Toronto, ON</div>
    <div class="salary-snippet-container">$130,000 - $155,000 a year</div>
    <div class="job-snippet"><ul><li>Build Django &amp; PostgreSQL APIs.</li></ul></div>
  </div>
</body></html>
"""
INDEED_DETAIL_HTML = """
<html><head><title>Backend Engineer - TorTech Labs</title></head><body>
  <div data-testid="inlineHeader-companyName">TorTech Labs</div>
  <div data-testid="inlineHeader-companyLocation">Toronto, ON (Hybrid)</div>
  <div id="jobDescriptionText"><p>Full backend description with Python, FastAPI, and PostgreSQL.</p></div>
</body></html>
"""


class FakeBrowser:
    """Simulates a visible browser where the first load hits a verification gate
    and after the human presses Enter, the real Indeed page is visible."""

    def __init__(self, script: dict[str, list[tuple[str, str]]]):
        self.script = script
        self.current_url = ""
        self.step: dict[str, int] = {}
        self.closed = False

    def goto(self, url: str) -> None:
        self.current_url = url
        self.step[url] = 0

    def _cur(self) -> tuple[str, str]:
        for key, states in self.script.items():
            if key in self.current_url:
                idx = min(self.step[self.current_url], len(states) - 1)
                return states[idx]
        return ("No jobs", "<html><body>did not match any jobs</body></html>")

    def title(self) -> str:
        return self._cur()[0]

    def content(self) -> str:
        return self._cur()[1]

    def advance(self) -> None:
        self.step[self.current_url] += 1

    def close(self) -> None:
        self.closed = True


def test_indeed_gate_detection():
    assert _needs_human_attention("Just a moment...", INDEED_GATE_HTML, expect="search")
    assert not _needs_human_attention("backend jobs", INDEED_SEARCH_HTML, expect="search")
    assert not _needs_human_attention("Backend Engineer", INDEED_DETAIL_HTML, expect="detail")


def test_indeed_pauses_for_human_verification_and_parses_jobs():
    browser = FakeBrowser({
        "/jobs?": [
            ("Just a moment...", INDEED_GATE_HTML),
            ("backend jobs", INDEED_SEARCH_HTML),
        ],
        "/viewjob?jk=jk12345": [
            ("Backend Engineer", INDEED_DETAIL_HTML),
        ],
    })
    prompts: list[str] = []

    def fake_prompt(msg: str) -> str:
        prompts.append(msg)
        browser.advance()  # human resolved the verification in the visible browser
        return ""

    s = IndeedScraper(
        {"name": "Indeed", "type": "indeed", "queries": ["backend"], "max_pages": 1},
        browser_factory=lambda _dir: browser,
        prompt_fn=fake_prompt,
        request_delay=0,
    )
    stubs = list(s.list_jobs())
    assert len(prompts) == 1  # paused once for human verification
    assert [x.external_id for x in stubs] == ["jk12345"]
    assert stubs[0].url == "https://ca.indeed.com/viewjob?jk=jk12345"

    p = s.fetch_detail(stubs[0])
    assert p.company == "TorTech Labs"
    assert p.location == "Toronto, ON (Hybrid)"
    assert p.country == "CA"
    assert "Python, FastAPI, and PostgreSQL" in p.description_text
    assert s.is_live(p.url, {}) is LiveStatus.UNKNOWN

    s.close()
    assert browser.closed


def test_indeed_human_can_stop_session():
    browser = FakeBrowser({"/jobs?": [("Just a moment...", INDEED_GATE_HTML)]})
    s = IndeedScraper(
        {"name": "Indeed", "type": "indeed", "queries": ["backend", "python"], "max_pages": 2},
        browser_factory=lambda _dir: browser,
        prompt_fn=lambda _msg: "stop",
        request_delay=0,
    )
    assert list(s.list_jobs()) == []
    assert s._stopped is True


# ---------------------------------------------------------------------------
# Config & Registry Integration Checks
# ---------------------------------------------------------------------------
def test_all_sources_in_yaml_have_registered_scrapers():
    sources = load_sources()
    assert len(sources) >= 120
    for src in sources:
        assert src["type"] in REGISTRY, f"Unregistered scraper type {src['type']} for {src['name']}"
        scraper = make_scraper(src, request_delay=0)
        assert scraper.name == src["name"]


def test_settings_uses_lightweight_gemini_model():
    settings = load_settings()
    assert settings["scoring"]["backend"] == "gemini"
    assert settings["scoring"]["model"] == "gemini-3.5-flash-lite"


def test_infer_location_country_filters_us_only_remote():
    assert infer_location_country("Remote US") == "OTHER"
    assert infer_location_country("United States - Remote") == "OTHER"
    assert infer_location_country("Amsterdam, Netherlands") == "OTHER"
    assert infer_location_country("Remote, Canada; Remote, United States") == "CA"
    assert infer_location_country("Toronto, ON") == "CA"
    assert infer_location_country("KOHO (CAN); Remote") == "CA"
    assert infer_location_country("Remote") is None


# ---------------------------------------------------------------------------
# Proton VPN lifecycle tests
# ---------------------------------------------------------------------------
class FakeProc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def test_vpn_disabled_is_noop():
    calls = []
    with vpn_session({"vpn": {"enabled": False}}, runner=lambda *a, **kw: calls.append(a)) as active:
        assert active is False
    assert calls == []


def test_vpn_proton_wireguard_connects_and_disconnects(tmp_path):
    conf = tmp_path / "proton-ca.conf"
    conf.write_text("[Interface]\nPrivateKey = fake\n")
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return FakeProc(0)

    settings = {
        "vpn": {
            "enabled": True,
            "provider": "proton_wireguard",
            "wireguard_config": str(conf),
            "wireguard_exe": "wireguard.exe",
            "wait_seconds": 0,
            "disconnect_after": True,
        }
    }
    with vpn_session(settings, runner=fake_run, sleep_fn=lambda _: None) as active:
        assert active is True
    assert calls[0] == ["wireguard.exe", "/installtunnelservice", str(conf.resolve())]
    assert calls[1] == ["wireguard.exe", "/uninstalltunnelservice", "proton-ca"]


def test_vpn_command_failure_respects_require_connected():
    settings = {
        "vpn": {
            "enabled": True,
            "provider": "command",
            "connect_cmd": "protonvpn-cli connect",
            "require_connected": True,
        }
    }
    with pytest.raises(VPNError, match="failed"):
        with vpn_session(settings, runner=lambda *a, **kw: FakeProc(1, stderr="auth error")):
            pass

    settings["vpn"]["require_connected"] = False
    with vpn_session(settings, runner=lambda *a, **kw: FakeProc(1, stderr="auth error")) as active:
        assert active is False


# ---------------------------------------------------------------------------
# Passive LinkedIn / Browser Capture API tests
# ---------------------------------------------------------------------------
def test_capture_endpoint_saves_updates_and_prioritizes(tmp_path, monkeypatch):
    import shutil
    from fastapi.testclient import TestClient
    from seek_and_employ.config import PROJECT_ROOT
    from seek_and_employ.db import Database
    from seek_and_employ.settings_store import SettingsStore
    from seek_and_employ.web import app as web, state

    shutil.copy(PROJECT_ROOT / "settings.yaml", tmp_path / "settings.yaml")
    db = Database(str(tmp_path / "jobs.db"))
    store = SettingsStore(tmp_path / "settings.yaml")
    monkeypatch.setattr(state, "db", db)
    monkeypatch.setattr(state, "store", store)
    client = TestClient(web.app)

    assert client.get("/api/capture/health").json()["ok"] is True

    payload = {
        "title": "Senior Backend Python Engineer",
        "company": "Maple Systems",
        "location": "Toronto, ON (Hybrid)",
        "url": "https://www.linkedin.com/jobs/view/4012345678/",
        "description_text": "Short preview about Python and PostgreSQL.",
    }
    r1 = client.post("/api/capture", json=payload)
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["status"] == "saved"
    assert d1["external_id"] == "4012345678"
    assert d1["priority"] == "high"
    assert d1["excluded_reason"] is None

    # User clicks "See more" -> extension sends expanded description -> updates same row.
    payload["description_text"] = "Full description: Python, Django, FastAPI, PostgreSQL, REST APIs, $145,000 - $170,000."
    r2 = client.post("/api/capture", json=payload)
    d2 = r2.json()
    assert d2["status"] == "updated" and d2["job_id"] == d1["job_id"]

    # Frontend title gets low priority automatically.
    r3 = client.post("/api/capture", json={
        "title": "Frontend React Developer",
        "company": "DesignCo",
        "location": "Toronto, ON",
        "url": "https://www.linkedin.com/jobs/view/4099999999/",
        "description_text": "CSS, HTML, Figma.",
    })
    assert r3.json()["priority"] == "low"


# ---------------------------------------------------------------------------
# Strict years-of-experience, company blacklist, max-age, and Job ID UI tests
# ---------------------------------------------------------------------------
def test_years_of_experience_and_company_blacklist_prefilter():
    from seek_and_employ.models import JobPosting
    from seek_and_employ.prefilter import (
        exclusion_reason,
        is_company_blocked,
        max_required_years_in_text,
        required_years_exceeded,
    )

    assert max_required_years_in_text("Requires 5+ years of Python experience.") == 5
    assert max_required_years_in_text("5-10 years of software engineering experience.") == 5
    assert max_required_years_in_text("Minimum 10+ years of backend engineering experience.") == 10
    assert max_required_years_in_text("We have been serving Canadians for over 20 years.") is None

    assert not required_years_exceeded("Requires 5+ years of Python experience.", 7)
    assert not required_years_exceeded("5-10 years of software experience.", 7)
    assert required_years_exceeded("Requires 10+ years of software development experience.", 7)
    assert required_years_exceeded("At least 8 years of backend engineering experience.", 7)

    assert is_company_blocked("Accenture Canada", "Accenture", ["accenture", "amazon"])
    assert is_company_blocked("Amazon Web Services", "Indeed", ["accenture", "amazon"])
    assert not is_company_blocked("Float", "Float", ["accenture", "amazon"])

    j_exp = JobPosting("1", "Staff Engineer", "https://x", company="Acme", location="Toronto, ON",
                       description_text="Minimum of 10 years of experience building distributed systems.")
    assert exclusion_reason(j_exp, ["toronto"], max_required_years=7) == "experience"

    j_ok = JobPosting("2", "Senior Engineer", "https://x", company="Float", location="Toronto, ON",
                      description_text="5+ years of experience building Python APIs.")
    assert exclusion_reason(j_ok, ["toronto"], blocked_companies=["accenture", "amazon"], max_required_years=7) is None

    j_blk = JobPosting("3", "Python Dev", "https://x", company="Accenture", location="Toronto, ON",
                       description_text="4+ years Python.")
    assert exclusion_reason(j_blk, ["toronto"], blocked_companies=["accenture", "amazon"], max_required_years=7) == "company"


def test_ui_max_age_blacklist_and_job_id_display(tmp_path, monkeypatch):
    import shutil
    from datetime import timedelta
    from fastapi.testclient import TestClient
    from seek_and_employ.config import PROJECT_ROOT
    from seek_and_employ.db import Database
    from seek_and_employ.settings_store import SettingsStore
    from seek_and_employ.web import app as web, state

    shutil.copy(PROJECT_ROOT / "settings.yaml", tmp_path / "settings.yaml")
    db = Database(str(tmp_path / "jobs.db"))
    store = SettingsStore(tmp_path / "settings.yaml")
    store.update({"filters.blocked_companies": ["accenture", "amazon"], "filters.max_age_days": 60})

    rid = db.upsert_resume("main", str(tmp_path / "r.txt"), "Python Django developer. " * 20)
    sid_good = db.upsert_source("Float", "ashby", {"industry": "Banking"})
    sid_bad = db.upsert_source("Accenture", "workday", {"industry": "IT Services & Tech"})

    today = date.today()
    recent = (today - timedelta(days=5)).isoformat()
    stale = (today - timedelta(days=120)).isoformat()

    def add_scored(sid, ext, title, comp, posted):
        cur = db.conn.execute(
            """INSERT INTO jobs (source_id, external_id, url, title, company, location, posted_date,
               description_text, description_hash, first_seen_at, last_seen_at)
               VALUES (?, ?, 'https://x', ?, ?, 'Toronto, ON', ?, 'Python APIs', 'h', ?, ?)""",
            (sid, ext, title, comp, posted, f"{today.isoformat()}T10:00:00", f"{today.isoformat()}T10:00:00"),
        )
        jid = cur.lastrowid
        db.save_score(jid, rid, "flash_lite", "v2", "h", {
            "score": 88, "verdict": "strong", "summary": "Strong fit",
            "strengths": ["Python"], "gaps": [], "role_family": "software_engineering",
            "seniority_fit": "match", "french_requirement": "none",
            "work_mode": "remote", "location_fit": "ok",
        })
        return jid

    id_fresh = add_scored(sid_good, "f1", "Fresh Backend Role", "Float", recent)
    id_stale = add_scored(sid_good, "s1", "Ancient Backend Role", "Float", stale)
    id_acc = add_scored(sid_bad, "a1", "Accenture Python Role", "Accenture", recent)

    monkeypatch.setattr(state, "db", db)
    monkeypatch.setattr(state, "store", store)
    client = TestClient(web.app)

    # Default Discover hides both stale (>60d) and blacklisted (Accenture), and shows #ID.
    html = client.get("/jobs?view=next").text
    assert "Fresh Backend Role" in html
    assert f"#{id_fresh}" in html
    assert "Ancient Backend Role" not in html
    assert "Accenture Python Role" not in html

    # Switching max_age=all reveals the 120-day-old job, while Accenture stays blocked.
    html_all = client.get("/jobs?view=next&max_age=all").text
    assert "Ancient Backend Role" in html_all
    assert "Accenture Python Role" not in html_all

    # Detail page displays ID and Block button; blocking Float adds it to blacklist.
    detail = client.get(f"/job/{id_fresh}").text
    assert f"ID #{id_fresh}" in detail
    assert "Block Float" in detail

    client.post("/settings/block-company", data={"company": "Float", "back": "/jobs"}, follow_redirects=False)
    assert "float" in state.cfg()["filters"]["blocked_companies"]
    assert "Fresh Backend Role" not in client.get("/jobs?view=next").text


