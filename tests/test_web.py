"""Web UI: application tracking and the dashboard numbers, on a throwaway database."""

import shutil
from datetime import date

import pytest
import yaml
from fastapi.testclient import TestClient

from seek_and_employ.config import PROJECT_ROOT
from seek_and_employ.db import Database
from seek_and_employ.settings_store import SettingsStore
from seek_and_employ.web import app as web
from seek_and_employ.web import ranking, reporting, state

TODAY = date(2026, 10, 22)  # a Thursday


RESUME = "Project manager. " * 80


@pytest.fixture
def client(tmp_path, monkeypatch):
    shutil.copy(PROJECT_ROOT / "settings.yaml", tmp_path / "settings.yaml")
    (tmp_path / "resume.txt").write_text(RESUME)
    store = SettingsStore(tmp_path / "settings.yaml")
    store.update({"resume.path": "resume.txt", "scoring.prompt_template": None,
                  "scoring.prompt_revision": None, "scoring.keep_scores_before": None})
    db = Database(str(tmp_path / "jobs.db"))
    db.upsert_resume("main", str(tmp_path / "resume.txt"), RESUME)
    db.conn.execute("""INSERT INTO sources (name, type, config_json)
                       VALUES ('Acme', 'lever', '{"industry": "Banking"}')""")
    for ext in ("a", "b"):
        db.conn.execute(
            """INSERT INTO jobs (source_id, external_id, url, title, location, first_seen_at,
                                 last_seen_at) VALUES (1, ?, 'https://x', ?, 'Toronto', ?, ?)""",
            (ext, f"Job {ext}", "2026-10-20T09:00:00", "2026-10-22T09:00:00"))
    db.conn.commit()
    monkeypatch.setattr(state, "db", db)
    monkeypatch.setattr(state, "store", store)
    return TestClient(web.app)


def saved(client) -> dict:
    return yaml.safe_load(state.store.raw())


def test_mark_applied_then_change_stage(client):
    json = {"Accept": "application/json"}
    r = client.post("/job/1/toggle/applied", data={"back": "/"}, headers=json)
    assert r.json()["value"] == 1 and r.json()["today"] == 1
    r = client.post("/job/1/stage", data={"stage": "interview"}, headers=json)
    assert r.json() == {"stage": "interview", "label": "Interviewing"}

    row = state.db.conn.execute("SELECT applied, stage FROM user_state WHERE job_id = 1").fetchone()
    assert tuple(row) == (1, "interview")
    kinds = [r[0] for r in state.db.conn.execute("SELECT kind FROM events ORDER BY id")]
    assert kinds == ["applied", "stage"]

    page = client.get("/applications?stage=interview").text
    assert "Job a" in page and "Job b" not in page
    csv = client.get("/applications.csv").text.splitlines()
    assert csv[0].startswith("Date applied,Employer,Position")
    assert "Job a" in csv[1] and "Interviewing" in csv[1]


def test_stage_on_unapplied_job_marks_it_applied(client):
    client.post("/job/2/stage", data={"stage": "screening", "back": "/applications"})
    row = state.db.conn.execute("SELECT applied, stage FROM user_state WHERE job_id = 2").fetchone()
    assert tuple(row) == (1, "screening")


def test_unmarking_applied_clears_stage(client):
    client.post("/job/1/toggle/applied", data={"back": "/"})
    client.post("/job/1/toggle/applied", data={"back": "/"})
    row = state.db.conn.execute("SELECT applied, stage FROM user_state WHERE job_id = 1").fetchone()
    assert tuple(row) == (0, None)


def test_pages_render_and_old_links_redirect(client):
    for path in ("/", "/?range=90", "/jobs", "/jobs?view=closed&page=9", "/applications", "/job/1"):
        assert client.get(path).status_code == 200, path
    r = client.get("/?view=applied", follow_redirects=False)
    assert r.headers["location"] == "/applications"
    r = client.get("/?view=excluded&q=pm", follow_redirects=False)
    assert r.headers["location"] == "/jobs?view=excluded&q=pm"


def test_streak_counts_back_from_yesterday_when_none_today():
    d = lambda day: date(2026, 10, day)
    assert reporting.streak([d(20), d(21), d(22)], TODAY) == 3
    assert reporting.streak([d(19), d(20), d(21)], TODAY) == 3
    assert reporting.streak([d(19), d(21)], TODAY) == 1
    assert reporting.streak([d(18)], TODAY) == 0


def test_summary_compares_week_to_date():
    apps = [{"applied_on": date(2026, 10, day), "stage": stage, "industry": "Banking"}
            for day, stage in [(13, "rejected"), (14, "applied"), (17, "applied"),
                               (20, "interview"), (22, "applied")]]
    s = reporting.summarize(apps, TODAY)
    assert (s["today"], s["this_week"], s["last_week"], s["last_week_to_date"]) == (1, 2, 3, 2)
    assert s["response_rate"] == 40 and s["active"] == 4


def test_nice_max():
    assert [reporting.nice_max(n) for n in (1, 3, 11, 13, 101)] == [2, 4, 12, 16, 150]


def test_profile_change_to_scorer_fields_bumps_prompt_revision(client):
    form = {k: v for k, v in state.cfg()["candidate"].items() if isinstance(v, str)}
    client.post("/profile", data=form | {"name": "Sam Lee", "scope": "new"})
    assert "prompt_revision" not in saved(client)["scoring"]  # name isn't sent to the scorer

    client.post("/profile", data=form | {"notes": "Holds Secret clearance", "scope": "new"})
    s = saved(client)
    assert s["candidate"]["notes"] == "Holds Secret clearance"
    assert s["scoring"]["prompt_revision"] and s["scoring"]["keep_scores_before"]
    assert "# Jobs located only outside these places" in state.store.raw()  # comments kept

    client.post("/profile", data=form | {"notes": "", "scope": "rescore"})
    assert "keep_scores_before" not in saved(client)["scoring"]


def test_resume_upload_review_and_use(client):
    r = client.post("/profile/resume", files={"file": ("cv.txt", b"Release manager. " * 80)},
                    follow_redirects=False)
    assert r.headers["location"].startswith("/profile/resume/review?file=")
    name = r.headers["location"].split("file=")[1]
    assert "Release manager" in client.get(r.headers["location"]).text

    client.post("/profile/resume/use", data={"file": name, "scope": "rescore"})
    assert saved(client)["resume"]["path"] == f"resumes/{name}"
    active = state.db.conn.execute("SELECT text FROM resumes WHERE is_active = 1").fetchone()[0]
    assert active.startswith("Release manager")


def test_resume_upload_rejects_same_text_and_bad_types(client):
    r = client.post("/profile/resume", files={"file": ("same.txt", RESUME.encode())},
                    follow_redirects=False)
    assert r.headers["location"] == "/profile?saved=same_resume"
    r = client.post("/profile/resume", files={"file": ("cv.exe", b"x")}, follow_redirects=False)
    assert r.headers["location"] == "/profile?error=type"


def test_custom_prompt_saved_validated_and_reset(client):
    r = client.post("/settings/prompt", data={"template": "No resume here", "action": "save"})
    assert r.status_code == 400 and "must include {resume}" in r.text

    client.post("/settings/prompt", data={"template": "Rate fit. {resume} {about}", "action": "save",
                                          "scope": "new"})
    s = saved(client)
    assert s["scoring"]["prompt_template"] == "scoring_prompt.md"
    assert (state.store.root / "scoring_prompt.md").read_text() == "Rate fit. {resume} {about}"

    client.post("/settings/prompt", data={"action": "reset", "template": ""})
    assert "prompt_template" not in saved(client)["scoring"]
    assert not (state.store.root / "scoring_prompt.md").exists()


def test_settings_form_validates_and_saves(client):
    page = client.get("/settings").text
    assert "Primary AI model" in page
    form = {"scoring.backend": "gemini", "scoring.model": "gemini-2.5-pro",
            "scoring.priorities": ["high"], "scoring.routing.high": "primary",
            "scoring.routing.medium": "local", "scoring.routing.low": "local",
            "scoring.max_per_run": "200", "scoring.concurrency": "2", "scoring.local.model": "gpt-oss:20b",
            "location.allowed_places": "montreal\nottawa\n", "tracking.daily_goal": "",
            "scraping.request_delay_seconds": "0.5", "scraping.min_listing_ratio": "0.5",
            "link_check.recheck_days": "7", "link_check.max_per_run": "150",
            "link_check.dead_strikes_to_close": "2"}
    form |= {f"apply_ranking.{k}": str(v) for k, v in ranking.DEFAULTS.items()}
    r = client.post("/settings", data=form | {"scoring.concurrency": "50"})
    assert r.status_code == 400 and "at most 10" in r.text
    client.post("/settings", data=form)
    s = saved(client)
    assert s["scoring"]["backend"] == "gemini"
    assert s["scoring"]["model"] == "gemini-2.5-pro" and s["scoring"]["priorities"] == ["high"]
    assert s["location"]["allowed_places"] == ["montreal", "ottawa"]
    assert "daily_goal" not in (s.get("tracking") or {})


def test_advanced_editor_refuses_broken_yaml(client):
    before = state.store.raw()
    r = client.post("/settings/advanced", data={"text": "database: [unclosed"})
    assert r.status_code == 400 and state.store.raw() == before


def test_keep_scores_before_stops_a_change_from_requeueing_scored_jobs(client):
    db = state.db
    old = db.upsert_resume("main", "old.txt", "Old resume " * 60)
    db.conn.execute("""INSERT INTO scores (job_id, resume_id, model, prompt_version, score, verdict,
                       scored_at) VALUES (1, ?, 'sonnet', 'v2', 70, 'good', '2026-10-20T10:00:00')""", (old,))
    new = db.upsert_resume("main", "new.txt", "New resume " * 60)
    queued = lambda keep: [j["id"] for j in db.jobs_needing_score(new, "v2", 10, None, keep)]
    assert queued(None) == [2, 1]                    # rescore: job 1's old score doesn't count
    assert queued("2026-10-21T00:00:00") == [2]      # new jobs only: job 1 keeps its score


def test_apply_priority_adds_timing_signals_to_fit():
    w = ranking.DEFAULTS
    base = {"score": 80, "posted_date": "2026-09-01", "first_seen_at": "2026-09-01T09:00:00",
            "reposted": False, "days_left": None, "work_mode": "onsite"}
    assert ranking.apply_priority(base, w, TODAY) == (48, [("Fit 80", 48)])

    hot = base | {"posted_date": "2026-10-21", "reposted": True, "reopened_from": "expired",
                  "reopened_at": "2026-10-21T10:00:00", "days_left": 2, "work_mode": "remote"}
    total, reasons = ranking.apply_priority(hot, w, TODAY)
    assert total == 48 + 15 + 10 + 12 + 5
    assert [r[0] for r in reasons] == ["Fit 80", "Posted 1d ago", "Re-posted", "Closes in 2d", "Remote"]

    stale_repost = hot | {"reopened_at": "2026-09-20T10:00:00"}   # re-posted over 2 weeks ago
    assert "Re-posted" not in [r[0] for r in ranking.apply_priority(stale_repost, w, TODAY)[1]]


def test_rank_puts_a_timely_good_fit_above_a_slightly_better_stale_one():
    stale = {"score": 82, "posted_date": "2026-08-01", "first_seen_at": "2026-08-01", "days_left": None,
             "work_mode": None, "reposted": False}
    fresh = {"score": 72, "posted_date": "2026-10-22", "first_seen_at": "2026-10-22", "days_left": 5,
             "work_mode": "hybrid", "reposted": False}
    order = ranking.rank([stale, fresh], {}, TODAY)
    assert order[0] is fresh and fresh["apply_priority"] > stale["apply_priority"]


def test_apply_next_view_lists_only_rankable_jobs(client):
    db = state.db
    rid = db.conn.execute("SELECT id FROM resumes WHERE is_active = 1").fetchone()[0]
    for job_id, score in ((1, 75), (2, 40)):
        db.conn.execute("""INSERT INTO scores (job_id, resume_id, model, prompt_version, score, verdict,
                           scored_at, work_mode, location_fit, french_requirement)
                           VALUES (?, ?, 'sonnet', 'v2', ?, 'good', '2026-10-22T10:00:00', 'remote', 'ok', 'none')""",
                        (job_id, rid, score))
    db.conn.commit()
    page = client.get("/jobs?view=next").text
    assert "Job a" in page and "Job b" not in page and "Priority" in page
    assert "Apply next" in client.get("/").text


# --- cover letters --------------------------------------------------------------

SAMPLE_LETTER = ("Jane Doe\nToronto, ON\n\nDear Hiring Manager,\n\n"
                 + "I delivered complex programs on time and on budget for federal clients. " * 12
                 + "\n\nRegards,\nJane Doe")


class FakeWriter:
    model = "fake-model"

    def __init__(self):
        self.calls = []

    def write(self, system, message):
        self.calls.append((system, message))
        return ("Here is your cover letter:\nJane Doe\nToronto, ON\n\nDear Hiring Manager,\n\n"
                "I'm applying for **Job a** at Acme.\n\nRegards,\nJane Doe")


def test_cover_letter_needs_a_sample(client):
    r = client.post("/job/1/cover-letter")
    assert r.status_code == 400 and "sample cover letter" in r.json()["error"]
    assert "Upload a sample cover letter" in client.get("/job/1").text


def test_upload_sample_then_write_and_download_letter(client, monkeypatch):
    from io import BytesIO

    import docx

    from seek_and_employ.web import cover_letters

    r = client.post("/settings/cover-letter/sample",
                    files={"file": ("my letter.txt", SAMPLE_LETTER.encode(), "text/plain")})
    assert r.status_code == 200 and "Sample cover letter saved" in r.text
    assert saved(client)["cover_letter"]["sample_path"].startswith("cover_letters/sample-")
    client.post("/settings/cover-letter", data={"instructions": "One page, evidence-based.", "model": "opus"})
    assert saved(client)["cover_letter"]["model"] == "opus"

    writer = FakeWriter()
    monkeypatch.setattr(cover_letters, "make_writer", lambda settings: writer)
    r = client.post("/job/1/cover-letter")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/vnd.openxmlformats")
    from urllib.parse import unquote
    assert "Cover Letter - Acme - Job a" in unquote(r.headers["content-disposition"])
    paragraphs = [p.text for p in docx.Document(BytesIO(r.content)).paragraphs]
    assert paragraphs[0] == "Jane Doe\nToronto, ON"                     # header lines kept together
    assert "I'm applying for Job a at Acme." in paragraphs              # markdown and preamble removed

    system, message = writer.calls[0]
    assert "One page, evidence-based." in system
    assert "<resume>" in message and "federal clients" in message and "Title: Job a" in message

    page = client.get("/job/1").text
    assert "Write cover letter" in page and "/cover-letters/1" in page
    assert client.get("/cover-letters/1").content == r.content


def test_sample_upload_rejects_wrong_type(client):
    r = client.post("/settings/cover-letter/sample", files={"file": ("x.exe", b"MZ", "application/octet-stream")})
    assert "Upload a .docx" in r.text


def test_dashboard_renders_last_run_timestamp_cross_platform(client):
    state.db.conn.execute("UPDATE sources SET last_run_at = '2026-10-22T09:05:00' WHERE id = 1")
    state.db.conn.commit()
    r = client.get("/")
    assert r.status_code == 200 and "Oct 22, 9:05 AM" in r.text


def test_profile_resume_analyze_endpoint(client, monkeypatch):
    from seek_and_employ.web import account

    class FakeAnalyzer:
        name = "gemini-2.5-flash"

        def score(self, system, message, schema):
            assert "<resume>" in message
            return {
                "overall_score": 84,
                "summary": "Strong delivery experience; add more quantified outcomes.",
                "strengths": ["Clear project management background"],
                "improvements": ["Quantify scope and savings"],
                "missing_keywords": ["Agile", "Stakeholder management"],
                "bullet_rewrites": [{
                    "original": "Managed projects.",
                    "improved": "Delivered 5 cross-functional projects on schedule.",
                    "rationale": "Adds concrete scope and outcome.",
                }],
            }

    monkeypatch.setattr(account, "make_analyzer", lambda settings: FakeAnalyzer())
    r = client.post("/profile/resume/analyze", headers={"Accept": "application/json"})
    assert r.status_code == 200
    body = r.json()
    assert body["overall_score"] == 84 and body["model"] == "gemini-2.5-flash"
    assert body["missing_keywords"] == ["Agile", "Stakeholder management"]


def test_discover_scored_within_and_multiselect_employer_filters(client):
    from datetime import datetime, timedelta
    db = state.db
    rid = db.conn.execute("SELECT id FROM resumes WHERE is_active = 1").fetchone()[0]
    db.conn.execute("""INSERT INTO sources (name, type, config_json)
                       VALUES ('BetaCo', 'lever', '{"industry": "Tech"}')""")
    db.conn.execute("""INSERT INTO sources (name, type, config_json)
                       VALUES ('GammaInc', 'lever', '{"industry": "Tech"}')""")
    now = datetime.now()
    today_iso = now.isoformat(timespec="seconds")
    old_iso = (now - timedelta(days=10)).isoformat(timespec="seconds")
    today_date = date.today().isoformat()
    # Update existing jobs + insert 3rd job
    db.conn.execute("UPDATE jobs SET company = 'Acme', posted_date = ?, first_seen_at = ? WHERE id = 1",
                    (today_date, today_iso))
    db.conn.execute("UPDATE jobs SET source_id = 2, company = 'BetaCo', posted_date = ?, first_seen_at = ? WHERE id = 2",
                    (today_date, today_iso))
    db.conn.execute(
        """INSERT INTO jobs (source_id, external_id, url, title, company, location, posted_date,
                             first_seen_at, last_seen_at)
           VALUES (3, 'c', 'https://x', 'Job c', 'GammaInc', 'Toronto', ?, ?, ?)""",
        (today_date, today_iso, today_iso),
    )
    for jid, sc, ts in ((1, 88, today_iso), (2, 82, old_iso), (3, 79, today_iso)):
        db.conn.execute(
            """INSERT INTO scores (job_id, resume_id, model, prompt_version, score, verdict,
                                   scored_at, work_mode, location_fit, french_requirement)
               VALUES (?, ?, 'flash_lite', 'v2', ?, 'good', ?, 'remote', 'ok', 'none')""",
            (jid, rid, sc, ts),
        )
    db.conn.commit()

    # Scored today filter excludes Job b (scored 10 days ago)
    page = client.get("/jobs?view=matches&scored_within=today").text
    assert "Job a" in page and "Job c" in page and "Job b" not in page

    # Scored <= 14d includes all 3
    page = client.get("/jobs?view=matches&scored_within=14").text
    assert "Job a" in page and "Job b" in page and "Job c" in page

    # Multi-select employer INCLUDE
    page = client.get("/jobs?view=matches&source_mode=include&source=Acme&source=GammaInc").text
    assert "Job a" in page and "Job c" in page and "Job b" not in page

    # Multi-select employer EXCLUDE
    page = client.get("/jobs?view=matches&source_mode=exclude&source=Acme&source=GammaInc").text
    assert "Job b" in page and "Job a" not in page and "Job c" not in page

    # Apply next view also respects both filters
    page = client.get("/jobs?view=next&scored_within=today&source_mode=exclude&source=GammaInc").text
    assert "Job a" in page and "Job b" not in page and "Job c" not in page

    # Excluded source reason shows under Excluded tab and stays out of Matches
    db.conn.execute("UPDATE jobs SET excluded_reason = 'source' WHERE id = 3")
    db.conn.commit()
    assert "Job c" not in client.get("/jobs?view=matches").text
    excl = client.get("/jobs?view=excluded").text
    assert "Job c" in excl and "Excluded source" in excl


def test_custom_resume_need_display_and_filter(client):
    db = state.db
    rid = db.conn.execute("SELECT id FROM resumes WHERE is_active = 1").fetchone()[0]
    today_date = date.today().isoformat()
    db.conn.execute("UPDATE jobs SET posted_date = ? WHERE id IN (1, 2)", (today_date,))
    db.conn.execute(
        """INSERT INTO scores (job_id, resume_id, model, prompt_version, score, verdict,
                               scored_at, work_mode, location_fit, french_requirement, custom_resume_need)
           VALUES (1, ?, 'flash_lite', 'v2', 88, 'strong', '2026-12-02T10:00:00', 'remote', 'ok', 'none', 'not_needed')""",
        (rid,),
    )
    db.conn.execute(
        """INSERT INTO scores (job_id, resume_id, model, prompt_version, score, verdict,
                               scored_at, work_mode, location_fit, french_requirement, custom_resume_need)
           VALUES (2, ?, 'flash_lite', 'v2', 76, 'good', '2026-12-02T10:00:00', 'remote', 'ok', 'none', 'required')""",
        (rid,),
    )
    db.conn.commit()

    page = client.get("/jobs?view=matches&custom_resume=required").text
    assert "Job b" in page and "Custom resume needed" in page and "Job a" not in page

    page_none = client.get("/jobs?view=matches&custom_resume=not_needed").text
    assert "Job a" in page_none and "No custom resume needed" in page_none and "Job b" not in page_none

    detail_b = client.get("/job/2").text
    assert "Custom resume" in detail_b and "Custom resume needed" in detail_b

    # Legacy score with NULL custom_resume_need stays cleanly blank
    db.conn.execute("UPDATE scores SET custom_resume_need = NULL WHERE job_id = 1")
    db.conn.commit()
    detail_a = client.get("/job/1").text
    assert "<dt>Custom resume</dt><dd>–</dd>" in detail_a
