import pytest

from seek_and_employ.db import Database
from seek_and_employ.models import JobPosting
from seek_and_employ.priority import Prioritizer
from seek_and_employ.scoring.scorer import score_jobs

SETTINGS = {"priority": {
    "title_high": ["project manager", "scrum master"],
    "title_medium": ["coordinator", "operations"],
    "title_low": ["intern", "pharmac*"],
    "resume_keywords": ["itil", "pmp", "servicenow", "sla", "budget", "stakeholder"],
    "medium_keyword_hits": 3, "high_keyword_hits": 5,
}}
P = Prioritizer.from_settings(SETTINGS)


@pytest.mark.parametrize("title,desc,level", [
    ("Senior Project Manager", "", "high"),
    ("Scrum Master", "", "high"),
    ("Operations Coordinator", "itil", "medium"),
    ("Operations Coordinator", "itil pmp servicenow sla budget", "high"),
    ("Analyst", "itil pmp sla", "medium"),             # description alone
    ("Analyst", "itil", "low"),
    ("Project Manager Intern", "", "low"),             # different track wins
    ("Pharmacist", "", "low"),                         # stem
    ("Internal Audit Lead", "", "low"),                # 'intern' is a whole word only
    ("Gestionnaire de projets", "", "low"),
])
def test_classify(title, desc, level):
    assert P.classify(title, desc)[0] == level


def test_queue_order_and_skipped_levels(tmp_path):
    resume = tmp_path / "r.txt"
    resume.write_text("PMP")
    settings = dict(SETTINGS, resume={"label": "main", "path": str(resume)},
                    scoring={"model": "fake", "concurrency": 1, "priorities": ["high", "medium"]},
                    candidate={"languages": "en", "home_base": "x", "work_preference": "x", "target_roles": "x"})
    db = Database(str(tmp_path / "t.db"))
    sid = db.upsert_source("S", "fake", {})
    for ext, title in [("a", "Pharmacist"), ("b", "Operations Coordinator"), ("c", "Project Manager")]:
        db.insert_job(sid, JobPosting(ext, title, "u", description_text="itil"))

    order = []

    class Backend:
        def score(self, system, message, schema):
            order.append(message.split("Title: ")[1].split("\n")[0])
            return {"score": 50, "summary": "", "strengths": [], "gaps": [], "role_family": "other",
                    "seniority_fit": "match", "french_requirement": "none", "work_mode": "remote",
                    "location_fit": "ok", "stated_closing_date": None}

    counts = score_jobs(db, settings, backend=Backend())
    assert order == ["Project Manager", "Operations Coordinator"]   # high, then medium; low skipped
    assert counts["scored"] == 2
    settings["scoring"]["priorities"] = ["high", "medium", "low"]
    assert score_jobs(db, settings, backend=Backend())["scored"] == 1


def test_routing_sends_low_to_local_lane(tmp_path, monkeypatch):
    import seek_and_employ.scoring.scorer as scorer
    resume = tmp_path / "r.txt"
    resume.write_text("PMP")
    settings = dict(SETTINGS, resume={"label": "main", "path": str(resume)},
                    scoring={"model": "sonnet", "concurrency": 1, "priorities": ["high", "medium", "low"],
                             "routing": {"high": "claude", "medium": "claude", "low": "local"},
                             "local": {"backend": "ollama", "model": "m", "concurrency": 1}},
                    candidate={"languages": "en", "home_base": "x", "work_preference": "x", "target_roles": "x"})
    db = Database(str(tmp_path / "t.db"))
    sid = db.upsert_source("S", "fake", {})
    for ext, title in [("a", "Pharmacist"), ("c", "Project Manager")]:
        db.insert_job(sid, JobPosting(ext, title, "u", description_text="x"))
    used = []

    class Fake:
        def __init__(self, name): self.name = name
        def score(self, system, message, schema):
            used.append((self.name, message.split("Title: ")[1].split("\n")[0]))
            return {"score": 50, "summary": "", "strengths": [], "gaps": [], "role_family": "other",
                    "seniority_fit": "match", "french_requirement": "none", "work_mode": "remote",
                    "location_fit": "ok", "stated_closing_date": None}

    monkeypatch.setattr(scorer, "make_backend",
                        lambda cfg: Fake("ollama:m" if cfg.get("backend") == "ollama" else "sonnet"))
    counts = score_jobs(db, settings, lanes=["local"])          # local lane only
    assert used == [("ollama:m", "Pharmacist")] and counts["scored"] == 1
    score_jobs(db, settings)                                     # remaining lane
    assert used[-1] == ("sonnet", "Project Manager")
    models = dict(db.conn.execute("select j.title, s.model from scores s join jobs j on j.id=s.job_id"))
    assert models == {"Pharmacist": "ollama:m", "Project Manager": "sonnet"}
    assert score_jobs(db, settings)["queued"] == 0               # scored by any model = done


def test_project_settings_priority_rules_cover_modern_ai_and_non_swe():
    from seek_and_employ.config import load_settings
    p = Prioritizer.from_settings(load_settings())
    assert p.classify("Senior / Staff Engineer, Applied AI", "")[0] == "high"
    assert p.classify("Forward Deployed Engineer, Sovereign AI", "")[0] == "high"
    assert p.classify("Machine Learning Engineer II", "")[0] == "high"
    assert p.classify("Application Security Engineer", "")[0] == "high"
    assert p.classify("Integration Reliability Engineer", "")[0] == "high"
    assert p.classify("Business System Analyst", "")[0] == "medium"
    assert p.classify("Digital Product Manager", "")[0] == "medium"
    assert p.classify("Associate Data Scientist", "")[0] == "medium"
    assert p.classify("Aircraft Maintenance Engineer", "")[0] == "low"
    assert p.classify("Financing Solutions Advisor", "")[0] == "low"
    assert p.classify("Marine Process Engineer", "")[0] == "low"
