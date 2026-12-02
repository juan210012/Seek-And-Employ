"""Job lifecycle across daily runs, using a fake site."""

from datetime import date, timedelta

import pytest

from seek_and_employ.db import Database
from seek_and_employ.models import JobPosting, JobStub, LiveStatus
from seek_and_employ.pipeline import check_links, expire_jobs, scrape_source
from seek_and_employ.scrapers.base import BaseScraper

TODAY = date(2026, 10, 11)
SETTINGS = {
    "location": {"allowed_places": ["toronto", "montreal"]},
    "scraping": {"min_listing_ratio": 0.5},
    "link_check": {"recheck_days": 7, "max_per_run": 100, "dead_strikes_to_close": 2},
}


class FakeSite(BaseScraper):
    """jobs: {external_id: closing_date or None}; dead: ids whose link is gone."""

    def __init__(self, jobs, dead=(), fail_listing=False, locations=None):
        super().__init__({"name": "Fake"}, request_delay=0)
        self.jobs, self.dead, self.fail_listing = dict(jobs), set(dead), fail_listing
        self.locations = locations or {}
        self.detail_calls = 0

    def list_jobs(self):
        self.expected_total = len(self.jobs)
        for i, ext in enumerate(self.jobs):
            if self.fail_listing and i == 1:
                raise ConnectionError("site went down")
            yield JobStub(ext, f"Title {ext}", f"https://x/{ext}", meta={"id": ext})

    def fetch_detail(self, stub):
        self.detail_calls += 1
        return JobPosting(stub.external_id, stub.title, stub.url,
                          location=self.locations.get(stub.external_id, "Toronto, ON, CAN"),
                          closing_date=self.jobs[stub.external_id],
                          description_text=f"desc {stub.external_id}", meta=stub.meta)

    def is_live(self, url, meta):
        return LiveStatus.DEAD if meta["id"] in self.dead else LiveStatus.LIVE


@pytest.fixture
def db(tmp_path):
    d = Database(str(tmp_path / "t.db"))
    yield d
    d.close()


def jobs_by_ext(db):
    return {r["external_id"]: r for r in db.conn.execute("SELECT * FROM jobs")}


def run(db, site, today=TODAY):
    sid = db.upsert_source("Fake", "fake", {})
    return scrape_source(db, sid, site, SETTINGS, today=today)


def test_first_run_inserts_all_then_rerun_is_incremental(db):
    site = FakeSite({"a": None, "b": None})
    r1 = run(db, site)
    assert (r1.found, r1.new, r1.complete) == (2, 2, True)

    site.jobs["c"] = None
    r2 = run(db, site)
    assert (r2.found, r2.new) == (3, 1)
    assert site.detail_calls == 3  # details fetched once per job, never again
    assert len(jobs_by_ext(db)) == 3


def test_missing_and_dead_job_is_delisted(db):
    run(db, FakeSite({"a": None, "b": None}))
    r = run(db, FakeSite({"a": None}, dead={"b"}))
    assert r.closed == 1
    b = jobs_by_ext(db)["b"]
    assert (b["status"], b["closed_reason"]) == ("closed", "delisted")


def test_missing_but_live_job_stays_open(db):
    run(db, FakeSite({"a": None, "b": None}))
    run(db, FakeSite({"a": None}))  # b not listed, but its link still works
    assert jobs_by_ext(db)["b"]["status"] == "open"


def test_failed_listing_never_delists(db):
    run(db, FakeSite({"a": None, "b": None, "c": None}))
    r = run(db, FakeSite({"a": None, "b": None, "c": None}, dead={"b", "c"}, fail_listing=True))
    assert not r.complete and r.closed == 0
    assert all(j["status"] == "open" for j in jobs_by_ext(db).values())


def test_big_drop_only_closes_jobs_whose_links_are_dead(db):
    run(db, FakeSite({str(i): None for i in range(10)}))
    # 8 jobs vanish from the listing; only 3 of them have dead links.
    r = run(db, FakeSite({"0": None, "1": None}, dead={"2", "3", "4"}))
    assert r.complete and r.closed == 3
    assert "previous run listed 10" in r.message


def test_expired_by_closing_date(db):
    run(db, FakeSite({"past": TODAY - timedelta(days=1), "today": TODAY, "none": None}))
    assert expire_jobs(db, TODAY) == 1
    jobs = jobs_by_ext(db)
    assert (jobs["past"]["status"], jobs["past"]["closed_reason"]) == ("closed", "expired")
    assert jobs["today"]["status"] == "open" and jobs["none"]["status"] == "open"


def test_reopens_when_relisted_with_extended_deadline(db):
    site = FakeSite({"a": TODAY - timedelta(days=1)})
    run(db, site)
    expire_jobs(db, TODAY)
    site.jobs["a"] = TODAY + timedelta(days=10)  # deadline extended, still listed
    r = run(db, site)
    a = jobs_by_ext(db)["a"]
    assert r.reopened == 1 and a["status"] == "open"
    assert a["closing_date"] == (TODAY + timedelta(days=10)).isoformat()
    # Remembers that it came back, and from what, so the UI can flag a re-posted role.
    assert (a["reopened_from"], a["previous_closing_date"], a["reopen_count"]) == \
        ("expired", (TODAY - timedelta(days=1)).isoformat(), 1)
    assert a["reopened_at"]


def test_link_dead_needs_two_strikes(db):
    site = FakeSite({"a": None}, dead={"a"})
    sid = db.upsert_source("Fake", "fake", {})
    scrape_source(db, sid, site, SETTINGS, today=TODAY)
    db.conn.execute("UPDATE jobs SET last_checked_at = '2000-01-01'")
    assert check_links(db, sid, site, SETTINGS) == 0       # strike 1
    assert jobs_by_ext(db)["a"]["status"] == "open"
    db.conn.execute("UPDATE jobs SET last_checked_at = '2000-01-01'")
    assert check_links(db, sid, site, SETTINGS) == 1       # strike 2
    a = jobs_by_ext(db)["a"]
    assert (a["status"], a["closed_reason"]) == ("closed", "link_dead")


def test_live_check_resets_strikes(db):
    site = FakeSite({"a": None}, dead={"a"})
    sid = db.upsert_source("Fake", "fake", {})
    scrape_source(db, sid, site, SETTINGS, today=TODAY)
    db.conn.execute("UPDATE jobs SET last_checked_at = '2000-01-01'")
    check_links(db, sid, site, SETTINGS)
    site.dead.clear()
    db.conn.execute("UPDATE jobs SET last_checked_at = '2000-01-01'")
    check_links(db, sid, site, SETTINGS)
    assert jobs_by_ext(db)["a"]["dead_check_count"] == 0


def test_location_prefilter_applied_on_insert(db):
    run(db, FakeSite({"tor": None, "cgy": None},
                     locations={"cgy": "Calgary, AB, CAN"}))
    jobs = jobs_by_ext(db)
    assert jobs["tor"]["excluded_reason"] is None
    assert jobs["cgy"]["excluded_reason"] == "location"


def test_location_hint_places_campus_jobs(db):
    from seek_and_employ.pipeline import _with_location_hint
    p = _with_location_hint(JobPosting("x", "PM", "u", location="Sherbrooke 680"), {"location_hint": "Montreal, QC"})
    assert p.location == "Sherbrooke 680 (Montreal, QC)"
    p = _with_location_hint(JobPosting("x", "PM", "u", location="Montreal, QC"), {"location_hint": "Montreal, QC"})
    assert p.location == "Montreal, QC"
    site = FakeSite({"a": None}, locations={"a": "Main Campus"})
    site.config["location_hint"] = "Toronto, ON"
    run(db, site)
    assert jobs_by_ext(db)["a"]["excluded_reason"] is None


def test_french_prefilter_and_experience_ranges():
    from seek_and_employ.prefilter import exclusion_reason, max_required_years_in_text

    fr_job = JobPosting("f1", "Développeur Backend", "u", location="Toronto, ON",
                        description_text="Proficiency in French is mandatory for this role.")
    assert exclusion_reason(fr_job, ["toronto"], exclude_french=False) is None
    assert exclusion_reason(fr_job, ["toronto"], exclude_french=True) == "french"

    en_job = JobPosting("e1", "Backend Engineer", "u", location="Toronto, ON",
                        description_text="English required. French is an asset, not mandatory.")
    assert exclusion_reason(en_job, ["toronto"], exclude_french=True) is None

    assert max_required_years_in_text("Experience: 8-10 years in distributed systems") == 8
    assert max_required_years_in_text("At least 9 years of relevant experience") == 9
    assert max_required_years_in_text("5-8 years of software engineering experience") == 5
    assert max_required_years_in_text("Founded 25 years ago, serving Canadians for over 20 years") is None

    senior_job = JobPosting("s1", "Staff Engineer", "u", location="Toronto, ON",
                            description_text="Experience: 8-10 years in backend engineering.")
    assert exclusion_reason(senior_job, ["toronto"], max_required_years=7) == "experience"
    mid_job = JobPosting("m1", "Senior Engineer", "u", location="Toronto, ON",
                         description_text="5-8 years of backend engineering experience.")
    assert exclusion_reason(mid_job, ["toronto"], max_required_years=7) is None


def test_exact_duplicate_posting_is_excluded_but_distinct_same_title_kept(db):
    shared_desc = "Build scalable Python APIs, PostgreSQL data pipelines, and automated tests. " * 4
    other_desc = "Build distributed billing systems, Go services, and cloud infrastructure. " * 4

    class DupSite(BaseScraper):
        def __init__(self):
            super().__init__({"name": "Acme"}, request_delay=0)

        def list_jobs(self):
            self.expected_total = 3
            yield JobStub("1", "Backend Engineer", "https://x/1")
            yield JobStub("2", "Backend Engineer", "https://x/2")
            yield JobStub("3", "Backend Engineer", "https://x/3")

        def fetch_detail(self, stub):
            desc = shared_desc if stub.external_id in ("1", "2") else other_desc
            return JobPosting(stub.external_id, stub.title, stub.url, company="Acme",
                              location="Toronto, ON", description_text=desc)

        def is_live(self, url, meta):
            return LiveStatus.LIVE

    sid = db.upsert_source("Acme", "fake", {})
    scrape_source(db, sid, DupSite(), SETTINGS, today=TODAY)
    jobs = jobs_by_ext(db)
    assert jobs["1"]["excluded_reason"] is None
    assert jobs["2"]["excluded_reason"] == "duplicate"
    assert jobs["3"]["excluded_reason"] is None


def test_successfactors_rss_parses_pubdate():
    import xml.etree.ElementTree as ET
    from seek_and_employ.scrapers.successfactors import _parse_rss_posted_date

    item = ET.fromstring(
        "<item><title>Dev</title><pubDate>Mon, 30 Nov 2026 12:00:00 GMT</pubDate></item>"
    )
    assert _parse_rss_posted_date(item, "") == date(2026, 11, 30)

    item_no_pub = ET.fromstring("<item><title>Dev</title></item>")
    assert _parse_rss_posted_date(item_no_pub, "Posting Date: Nov 24, 2026") == date(2026, 11, 24)
