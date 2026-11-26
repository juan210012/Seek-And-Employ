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
