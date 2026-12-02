import threading

import pytest

from seek_and_employ.db import Database
from seek_and_employ.models import JobPosting
from seek_and_employ.prefilter import exclusion_reason
from seek_and_employ.scoring.claude_cli import UsageLimitError
from seek_and_employ.scoring.prompt import build_job_message, verdict_for
from seek_and_employ.scoring.scorer import score_jobs

RESULT = {"score": 81, "summary": "Good fit.", "strengths": ["PMP"], "gaps": [],
          "role_family": "project_management", "seniority_fit": "match",
          "french_requirement": "none", "work_mode": "hybrid", "location_fit": "ok",
          "stated_closing_date": "2026-10-30", "custom_resume_need": "recommended"}


class FakeBackend:
    def __init__(self, fail_after=None):
        self.calls = 0
        self.fail_after = fail_after
        self.lock = threading.Lock()

    def score(self, system, message, schema):
        with self.lock:
            self.calls += 1
            n = self.calls
        assert "<resume>" in system and "<job_posting>" in message
        if self.fail_after is not None and n > self.fail_after:
            raise UsageLimitError("usage limit reached")
        return dict(RESULT)


@pytest.fixture
def setup(tmp_path):
    resume = tmp_path / "resume.txt"
    resume.write_text("Jane Doe\nPMP, 8 years project management")
    settings = {
        "resume": {"label": "main", "path": str(resume)},
        "scoring": {"model": "fake", "max_per_run": 50, "concurrency": 2},
        "candidate": {"languages": "English", "home_base": "Toronto", "work_preference": "Remote",
                      "target_roles": "PM"},
    }
    db = Database(str(tmp_path / "t.db"))
    sid = db.upsert_source("S", "fake", {})
    for i in range(5):
        db.insert_job(sid, JobPosting(f"j{i}", f"Job {i}", "u", description_text=f"d{i}"))
    db.insert_job(sid, JobPosting("ex", "Excluded", "u", description_text="d"),
                  excluded_reason="location")
    yield db, settings
    db.close()


def test_scores_only_unscored_open_jobs(setup):
    db, settings = setup
    backend = FakeBackend()
    counts = score_jobs(db, settings, backend=backend)
    assert counts["scored"] == 5 and backend.calls == 5  # excluded job skipped
    row = db.conn.execute("SELECT * FROM scores LIMIT 1").fetchone()
    assert row["verdict"] == "good" and row["work_mode"] == "hybrid"
    assert row["custom_resume_need"] == "recommended"

    # Nothing left to do on the next run.
    assert score_jobs(db, settings, backend=FakeBackend())["queued"] == 0

    # An edited description is rescored.
    db.conn.execute("UPDATE jobs SET description_hash = 'changed' WHERE external_id = 'j0'")
    assert score_jobs(db, settings, backend=FakeBackend())["scored"] == 1


def test_llm_closing_date_only_fills_gaps(setup):
    db, settings = setup
    db.conn.execute("UPDATE jobs SET closing_date = '2026-12-01' WHERE external_id = 'j0'")
    score_jobs(db, settings, backend=FakeBackend())
    rows = {r["external_id"]: r for r in db.conn.execute("SELECT * FROM jobs")}
    assert rows["j0"]["closing_date"] == "2026-12-01"
    assert (rows["j1"]["closing_date"], rows["j1"]["closing_date_source"]) == ("2026-10-30", "llm")


def test_stops_cleanly_on_usage_limit(setup):
    db, settings = setup
    counts = score_jobs(db, settings, backend=FakeBackend(fail_after=2))
    assert counts["stopped_on_limit"] and counts["scored"] == 2
    # The remainder is picked up next time.
    assert score_jobs(db, settings, backend=FakeBackend())["scored"] == 3


def test_verdict_bands():
    assert [verdict_for(s) for s in (90, 70, 55, 40, 10)] == \
        ["strong", "good", "possible", "stretch", "poor"]


def test_job_message_includes_fields():
    msg = build_job_message({"title": "PM", "company": "BMO", "location": "Toronto",
                             "employment_type": None, "salary_text": "$1 - $2",
                             "posted_date": None, "closing_date": "2026-10-19",
                             "description_text": "Do things"})
    assert "Title: PM" in msg and "Salary: $1 - $2" in msg and "Employment type" not in msg


@pytest.mark.parametrize("location,desc,expected", [
    ("Toronto, ON, CAN", "", None),
    ("Calgary, AB, CAN; MONTREAL, QC, CAN", "", None),
    ("Calgary, AB, CAN", "Hybrid in Calgary", "location"),
    ("Calgary, AB, CAN", "This role can be fully remote", None),
    ("Montréal, QC, CA", "", None),                      # accents ignored
    ("MONTRÉAL, Quebec, Canada", "", None),
    ("Canada, ON, CA", "", None),                        # province only: could be anywhere
    ("Quebec", "", None),
    ("Quebec, Quebec", "", "location"),                  # Quebec City
    ("Lévis; Montréal", "", None),
    (None, "", None),
])
def test_location_prefilter(location, desc, expected):
    job = JobPosting("x", "Manager", "u", location=location, description_text=desc)
    assert exclusion_reason(job, ["toronto", "montreal"]) == expected


def test_missing_resume_falls_back_to_stored_copy(setup, tmp_path):
    db, settings = setup
    score_jobs(db, settings, backend=FakeBackend(), limit=1)   # stores the resume
    settings["resume"]["path"] = str(tmp_path / "moved.docx")
    counts = score_jobs(db, settings, backend=FakeBackend())
    assert counts["scored"] == 4 and counts["failed"] == 0


def test_cosmetic_resume_edit_does_not_rescore(setup, tmp_path):
    db, settings = setup
    score_jobs(db, settings, backend=FakeBackend())
    resume = tmp_path / "resume.txt"
    resume.write_text("JANE   DOE\nPMP, 8 years project management")   # case + spacing only
    assert score_jobs(db, settings, backend=FakeBackend())["queued"] == 0
    resume.write_text("Jane Doe\nPMP, 9 years project management")       # real change
    assert score_jobs(db, settings, backend=FakeBackend())["queued"] == 5


def test_travel_ok_skips_location_filter_but_not_country():
    job = JobPosting("x", "Project Manager", "u", location="Baker Lake, NU, CA", country="CA",
                     description_text="Fly-in/fly-out site")
    assert exclusion_reason(job, ["toronto"]) == "location"
    assert exclusion_reason(job, ["toronto"], travel_ok=True) is None
    job.country = "US"
    assert exclusion_reason(job, ["toronto"], ["CA"], travel_ok=True) == "country"


def test_travel_note_only_for_travel_ok_jobs():
    job = {"title": "PM", "company": "Agnico", "location": "Nunavut", "employment_type": None,
           "salary_text": None, "posted_date": None, "closing_date": None, "description_text": "x"}
    assert "fly-in/fly-out" not in build_job_message(job)
    assert "fly-in/fly-out" in build_job_message(job, travel_ok=True)


def test_source_note_replaces_travel_note():
    job = {"title": "Staff Officer", "company": "NATO", "location": "Brussels, Belgium", "employment_type": None,
           "salary_text": None, "posted_date": None, "closing_date": None, "description_text": "x"}
    msg = build_job_message(job, travel_ok=True, note="Open to relocating internationally for NATO.")
    assert "relocating internationally" in msg and "fly-in/fly-out" not in msg


def test_gemini_backend_score_write_and_rate_limit():
    import json
    from types import SimpleNamespace

    from seek_and_employ.scoring.gemini import GeminiBackend
    from seek_and_employ.scoring.prompt import SCHEMA

    class FakeModels:
        def __init__(self, replies):
            self.replies = iter(replies)

        def generate_content(self, **kwargs):
            nxt = next(self.replies)
            if isinstance(nxt, Exception):
                raise nxt
            return SimpleNamespace(text=nxt)

    client = SimpleNamespace(models=FakeModels([
        "not json",
        json.dumps(RESULT),
        "Dear Hiring Manager,\n\nI am applying.",
        RuntimeError("429 RESOURCE_EXHAUSTED: quota exceeded"),
    ]))
    backend = GeminiBackend(model="gemini-2.5-flash", client=client)
    out = backend.score("sys", "msg", SCHEMA)
    assert out["score"] == 81 and out["work_mode"] == "hybrid"
    assert backend.write("sys", "msg").startswith("Dear Hiring Manager")
    with pytest.raises(UsageLimitError):
        backend.score("sys", "msg", SCHEMA)


def test_resume_analyzer_with_and_without_job():
    from seek_and_employ.scoring.resume_analyzer import analyze_resume

    class FakeBackend:
        def score(self, system, message, schema):
            assert "<resume>" in message
            return {
                "overall_score": 105,  # clamped to 100
                "summary": "Solid resume.",
                "strengths": ["Clear metrics"],
                "improvements": ["Trim older roles"],
                "missing_keywords": ["Python"],
                "bullet_rewrites": [],
            }

    report = analyze_resume("Jane Doe\nSoftware Engineer", FakeBackend(),
                            candidate={"target_roles": "Backend Engineer"})
    assert report["overall_score"] == 100 and report["missing_keywords"] == ["Python"]


def test_custom_resume_need_schema_normalize_and_migration(tmp_path):
    import sqlite3
    from seek_and_employ.scoring.prompt import CUSTOM_RESUME_LEVELS, SCHEMA
    from seek_and_employ.scoring.scorer import normalize

    assert "custom_resume_need" in SCHEMA["properties"]
    assert SCHEMA["properties"]["custom_resume_need"]["enum"] == list(CUSTOM_RESUME_LEVELS)
    assert "custom_resume_need" in SCHEMA["required"]

    assert normalize({"score": 80, "custom_resume_need": "required"})["custom_resume_need"] == "required"
    assert normalize({"score": 80, "custom_resume_need": "bogus"})["custom_resume_need"] is None
    assert normalize({"score": 80})["custom_resume_need"] is None

    # Simulate an existing DB created before custom_resume_need existed.
    p = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(p))
    conn.execute("CREATE TABLE scores (id INTEGER PRIMARY KEY, job_id INTEGER, score INTEGER)")
    conn.execute("INSERT INTO scores (job_id, score) VALUES (1, 77)")
    conn.commit()
    conn.close()

    db = Database(str(p))
    cols = {r["name"] for r in db.conn.execute("PRAGMA table_info(scores)")}
    assert "custom_resume_need" in cols
    assert db.conn.execute("SELECT custom_resume_need FROM scores WHERE job_id = 1").fetchone()[0] is None
    db.close()
