"""Local web UI for browsing scored jobs and tracking applications.

  .venv/Scripts/python -m uvicorn seek_and_employ.web.app:app --port 8000
"""

from __future__ import annotations

import csv
import io
import json
import math
from datetime import date, datetime, timedelta
from urllib.parse import urlencode

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from ..db import now_iso
from ..scoring.prompt import ROLE_FAMILIES, prompt_version
from ..scoring.scorer import keep_scores_before
from . import account, cover_letters, ranking, reporting, state
from .state import cfg, templates

app = FastAPI(title="Seek and Employ")
app.include_router(account.router)
app.include_router(cover_letters.router)

PAGE_SIZE = 40


def daily_goal() -> int | None:
    return (cfg().get("tracking") or {}).get("daily_goal")

# Why a scored job is excluded from Matches, given the candidate's constraints.
EXCLUSION_SQL = """
CASE
  WHEN j.excluded_reason = 'country' THEN 'Outside Canada'
  WHEN j.excluded_reason = 'location' THEN 'Outside your area (pre-filter)'
  WHEN sc.french_requirement = 'required' THEN 'French required'
  WHEN json_extract(src.config_json, '$.travel_ok') THEN NULL
  WHEN sc.work_mode = 'onsite' THEN 'On-site only'
  WHEN sc.location_fit = 'out_of_range' AND sc.work_mode <> 'remote' THEN 'Outside your area'
END
"""

BASE_SQL = f"""
SELECT j.*, src.name AS source_name,
       COALESCE(json_extract(src.config_json, '$.industry'), 'Other') AS industry,
       sc.score, sc.verdict, sc.summary, sc.strengths_json, sc.gaps_json, sc.role_family,
       sc.seniority_fit, sc.french_requirement, sc.work_mode, sc.location_fit,
       sc.model, sc.prompt_version, sc.scored_at, sc.resume_id AS score_resume_id,
       COALESCE(us.starred, 0) AS starred, COALESCE(us.hidden, 0) AS hidden,
       COALESCE(us.applied, 0) AS applied, us.applied_at, us.notes, us.stage, us.stage_at,
       {EXCLUSION_SQL} AS exclusion
FROM jobs j
JOIN sources src ON src.id = j.source_id
LEFT JOIN scores sc ON sc.id = (
    SELECT s.id FROM scores s JOIN resumes r ON r.id = s.resume_id
    WHERE s.job_id = j.id ORDER BY r.is_active DESC, s.scored_at DESC LIMIT 1)
LEFT JOIN user_state us ON us.job_id = j.id
"""

# Filters below run against the columns BASE_SQL returns.
VIEWS = {
    "next": ("Apply next", None),   # condition depends on settings: see view_condition()
    "matches": ("Matches", "status = 'open' AND score IS NOT NULL AND exclusion IS NULL AND NOT hidden"),
    "starred": ("Saved", "starred"),
    "unscored": ("Not scored yet", "status = 'open' AND score IS NULL AND excluded_reason IS NULL AND NOT hidden"),
    "excluded": ("Excluded", "status = 'open' AND exclusion IS NOT NULL AND NOT hidden "
                             "AND COALESCE(excluded_reason, '') <> 'country'"),
    "hidden": ("Hidden", "hidden"),
    "closed": ("Closed", "status = 'closed'"),
}

def view_condition(view: str) -> str:
    return ranking.eligible_sql(cfg()) if view == "next" else VIEWS[view][1]


def ranked(where: str, params: list, sstate) -> list[dict]:
    """Rankable jobs matching `where`, best apply-next priority first."""
    rows = state.db.conn.execute(
        f"SELECT * FROM ({BASE_SQL}) WHERE {ranking.eligible_sql(cfg())} AND {where}", params)
    return ranking.rank([decorate(r, sstate) for r in rows], cfg())


SORTS = {
    "score": "score IS NULL, score DESC, "
             "CASE priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, first_seen_at DESC",
    "closing": "closing_date IS NULL, closing_date ASC, score DESC",
    "newest": "first_seen_at DESC, score DESC",
    "posted": "posted_date IS NULL, posted_date DESC, score DESC",
}

WORK_FILTERS = {
    "remote": "work_mode = 'remote'",
    "remote_hybrid": "work_mode IN ('remote', 'hybrid')",
    "hybrid": "work_mode = 'hybrid'",
}


def safe_back(back: str) -> str:
    """Only allow redirects to paths on this site."""
    return back if back.startswith("/") and not back.startswith("//") else "/"


def new_cutoff() -> str:
    return (datetime.now() - timedelta(hours=26)).isoformat()


def scoring_state() -> tuple[int | None, str, str | None]:
    """(active resume id, prompt version, keep-scores-before) for spotting outdated scores."""
    row = state.db.conn.execute("SELECT id FROM resumes WHERE is_active = 1 LIMIT 1").fetchone()
    return (row[0] if row else None, prompt_version(cfg()), keep_scores_before(cfg()))


def decorate(row, scoring: tuple | None = None) -> dict:
    job = dict(row)
    today = date.today()
    resume_id, version, keep_before = scoring or scoring_state()
    # A score from an earlier resume or prompt that's queued to be redone.
    job["outdated"] = job["score"] is not None and not (
        (job["score_resume_id"] == resume_id and job["prompt_version"] == version)
        or (keep_before and job["scored_at"] < keep_before))
    job["strengths"] = json.loads(job["strengths_json"] or "[]")
    job["gaps"] = json.loads(job["gaps_json"] or "[]")
    job["is_new"] = job["first_seen_at"] >= new_cutoff()
    job["days_left"] = None
    if job["closing_date"]:
        job["days_left"] = (date.fromisoformat(job["closing_date"]) - today).days
    # Closed, then back in the listing: an expired job back with a new deadline was re-posted,
    # which often means it wasn't filled.
    job["reposted"] = bool(job["reopened_at"]) and job["status"] == "open"
    job["reposted_after_applying"] = job["reposted"] and bool(job["applied_at"]) \
        and job["reopened_at"] > job["applied_at"]
    job["days_since_applied"] = None
    if job["applied_at"]:
        job["days_since_applied"] = (today - date.fromisoformat(job["applied_at"][:10])).days
    return job


def wants_json(request: Request) -> bool:
    return "application/json" in request.headers.get("accept", "")


def _format_last_run(dt: datetime | None) -> str:
    if dt is None:
        return ""
    hour = dt.hour % 12 or 12
    ampm = "AM" if dt.hour < 12 else "PM"
    return f"{dt:%b} {dt.day}, {hour}:{dt:%M} {ampm}"


def activity_status() -> dict:
    """What the scraper and scorer have been up to."""
    sources = state.db.conn.execute(
        "SELECT name, last_run_at, last_status FROM sources ORDER BY name").fetchall()
    today = date.today().isoformat()
    row = state.db.conn.execute(
        """SELECT SUM(status = 'open') AS open_jobs,
                  SUM(first_seen_at >= ?) AS new_jobs FROM jobs""", (new_cutoff(),)).fetchone()
    scored_today = state.db.conn.execute(
        "SELECT COUNT(*) FROM scores WHERE scored_at >= ?", (today,)).fetchone()[0]
    last = max((s["last_run_at"] for s in sources if s["last_run_at"]), default=None)
    last_dt = datetime.fromisoformat(last) if last else None
    reposted = state.db.conn.execute(
        """SELECT COUNT(*) FROM jobs WHERE status = 'open' AND reopened_at >= ?""",
        ((date.today() - timedelta(days=7)).isoformat(),)).fetchone()[0]
    return {
        "sources": len(sources), "open_jobs": row["open_jobs"] or 0,
        "new_jobs": row["new_jobs"] or 0, "scored_today": scored_today, "reposted": reposted,
        "last_run": last_dt, "last_run_label": _format_last_run(last_dt),
        "failed": [s["name"] for s in sources if s["last_status"] == "failed"],
    }


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request, range: int = 30):
    # Old bookmarks pointed at the job list on "/".
    if request.query_params.get("view") == "applied":
        return RedirectResponse("/applications", status_code=307)
    if "view" in request.query_params:
        return RedirectResponse(f"/jobs?{request.url.query}", status_code=307)
    if range not in (14, 30, 90):
        range = 30
    today = date.today()
    sstate = scoring_state()

    apps = [dict(r) | {"applied_on": date.fromisoformat(r["applied_at"][:10])}
            for r in state.db.conn.execute(
                """SELECT us.stage, COALESCE(json_extract(src.config_json, '$.industry'), 'Other')
                          AS industry, us.applied_at
                   FROM user_state us JOIN jobs j ON j.id = us.job_id
                   JOIN sources src ON src.id = j.source_id
                   WHERE us.applied AND us.applied_at IS NOT NULL""")]
    summary = reporting.summarize(apps, today)
    days = reporting.daily_counts([a["applied_on"] for a in apps], range, today)
    y_max = reporting.nice_max(max([d["n"] for d in days] + [daily_goal() or 0, 1]))

    matches = VIEWS["matches"][1]
    apply_next = ranked("1", [], sstate)
    new_match_count = state.db.conn.execute(
        f"SELECT COUNT(*) FROM ({BASE_SQL}) WHERE {matches} AND first_seen_at >= ? AND score >= 40",
        (new_cutoff(),)).fetchone()[0]
    closing = [decorate(r, sstate) for r in state.db.conn.execute(
        f"""SELECT * FROM ({BASE_SQL}) WHERE {matches} AND NOT applied
              AND closing_date BETWEEN ? AND ? AND (score >= 40 OR starred)
            ORDER BY closing_date, score DESC LIMIT 5""",
        (today.isoformat(), (today + timedelta(days=7)).isoformat()))]
    follow_ups = [decorate(r, sstate) for r in state.db.conn.execute(
        f"""SELECT * FROM ({BASE_SQL}) WHERE applied AND COALESCE(stage, 'applied') = 'applied'
              AND applied_at <= ? ORDER BY applied_at LIMIT 5""",
        ((today - timedelta(days=7)).isoformat(),))]

    return templates.TemplateResponse(request, "dashboard.html", {
        "nav": "home", "s": summary, "days": days, "y_max": y_max, "range": range,
        "goal": daily_goal(), "today": today, "now": datetime.now(),
        "name": (cfg()["candidate"].get("name") or "").split(" ")[0],
        "apply_next": apply_next[:5], "apply_next_count": len(apply_next),
        "new_match_count": new_match_count, "closing": closing, "follow_ups": follow_ups,
        "activity": activity_status(),
    })


@app.get("/jobs", response_class=HTMLResponse)
def job_list(request: Request, view: str = "next", q: str = "", min_score: str = "",
             source: str = "", role: str = "", sort: str = "score", new: str = "",
             work: str = "", loc: str = "", closes: str = "", hide_applied: str = "",
             industry: str = "", priority: str = "", reposted: str = "", page: int = 1):
    if view not in VIEWS:
        view = "next"
    where, params = [view_condition(view)], []
    if q:
        where.append("(title LIKE ? OR description_text LIKE ? OR location LIKE ?)")
        params += [f"%{q}%"] * 3
    if min_score.isdigit():
        where.append("score >= ?")
        params.append(int(min_score))
    if source:
        where.append("source_name = ?")
        params.append(source)
    if role:
        where.append("role_family = ?")
        params.append(role)
    if new:
        where.append("first_seen_at >= ?")
        params.append(new_cutoff())
    if priority in ("high", "medium", "low"):
        where.append("COALESCE(priority, 'low') = ?")
        params.append(priority)
    if industry:
        where.append("industry = ?")
        params.append(industry)
    if work in WORK_FILTERS:
        where.append(WORK_FILTERS[work])
    if loc:
        where.append("location LIKE ?")
        params.append(f"%{loc}%")
    if closes.isdigit():
        where.append("closing_date BETWEEN ? AND ?")
        params += [date.today().isoformat(),
                   (date.today() + timedelta(days=int(closes))).isoformat()]
    if hide_applied:
        where.append("NOT applied")
    if reposted:
        where.append("reopened_at IS NOT NULL")
    filtered = f"SELECT * FROM ({BASE_SQL}) WHERE {' AND '.join(where)}"
    sstate = scoring_state()
    if view == "next":
        # Ranked in Python (a few hundred jobs), so the list, dashboard and job page agree.
        everything = ranked(" AND ".join(where[1:]) or "1", params, sstate)
        for i, job in enumerate(everything, 1):
            job["rank"] = i
        total = len(everything)
    else:
        total = state.db.conn.execute(f"SELECT COUNT(*) FROM ({filtered})", params).fetchone()[0]
    pages = max(1, math.ceil(total / PAGE_SIZE))
    page = min(max(page, 1), pages)
    if view == "next":
        jobs = everything[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]
    else:
        jobs = [decorate(r, sstate) for r in state.db.conn.execute(
            f"{filtered} ORDER BY {SORTS.get(sort, SORTS['score'])} LIMIT ? OFFSET ?",
            params + [PAGE_SIZE, (page - 1) * PAGE_SIZE])]

    counts = dict(state.db.conn.execute(
        "SELECT " + ", ".join(f"SUM(CASE WHEN {cond} THEN 1 ELSE 0 END) AS {key}"
                              for key, cond in ((k, view_condition(k)) for k in VIEWS))
        + f" FROM ({BASE_SQL})").fetchone())

    sources = [r["name"] for r in state.db.conn.execute("SELECT name FROM sources ORDER BY name")]
    industries = [r[0] for r in state.db.conn.execute(
        """SELECT DISTINCT COALESCE(json_extract(config_json, '$.industry'), 'Other')
           FROM sources ORDER BY 1""")]
    query = {k: v for k, v in request.query_params.items() if k != "page" and v}
    advanced = any([source, role, priority, industry, closes, hide_applied])
    return templates.TemplateResponse(request, "list.html", {
        "nav": "jobs", "jobs": jobs, "view": view, "views": VIEWS, "counts": counts, "q": q,
        "min_score": min_score, "source": source, "role": role, "sort": sort, "new": new,
        "work": work, "loc": loc, "closes": closes, "hide_applied": hide_applied,
        "industry": industry, "industries": industries, "priority": priority,
        "queued_levels": cfg()["scoring"].get("priorities") or ["high", "medium", "low"],
        "sources": sources, "roles": ROLE_FAMILIES, "total": total, "page": page,
        "pages": pages, "page_size": PAGE_SIZE, "page_query": urlencode(query),
        "advanced": advanced, "filtered": len(where) > 1, "reposted": reposted,
    })


def applications(stage: str = "") -> list[dict]:
    sstate = scoring_state()
    sql = f"SELECT * FROM ({BASE_SQL}) WHERE applied"
    params = []
    if stage in reporting.STAGES:
        sql += " AND COALESCE(stage, 'applied') = ?"
        params.append(stage)
    return [decorate(r, sstate) for r in state.db.conn.execute(sql + " ORDER BY applied_at DESC", params)]


@app.get("/applications", response_class=HTMLResponse)
def application_list(request: Request, stage: str = ""):
    stage_counts = dict(state.db.conn.execute(
        """SELECT COALESCE(stage, 'applied'), COUNT(*) FROM user_state WHERE applied
           GROUP BY 1""").fetchall())
    return templates.TemplateResponse(request, "applications.html", {
        "nav": "apps", "apps": applications(stage), "stage": stage,
        "stage_counts": stage_counts, "total": sum(stage_counts.values()),
    })


@app.get("/applications.csv")
def application_csv():
    """Job search record in the shape Service Canada asks EI claimants to keep."""
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Date applied", "Employer", "Position", "Location", "How applied",
                "Status", "Job posting", "Notes"])
    for a in sorted(applications(), key=lambda a: a["applied_at"]):
        w.writerow([a["applied_at"][:10], a["company"] or a["source_name"], a["title"],
                    a["location"] or "", "Online, employer careers site",
                    reporting.STAGES.get(a["stage"] or "applied"), a["url"], a["notes"] or ""])
    name = f"job-search-log-{date.today().isoformat()}.csv"
    return Response(out.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/job/{job_id}", response_class=HTMLResponse)
def job_detail(request: Request, job_id: int, back: str = "/jobs"):
    row = state.db.conn.execute(f"SELECT * FROM ({BASE_SQL}) WHERE id = ?", (job_id,)).fetchone()
    if not row:
        raise HTTPException(404)
    events = state.db.conn.execute(
        "SELECT kind, detail, at FROM events WHERE job_id = ? ORDER BY at DESC, id DESC",
        (job_id,)).fetchall()
    back = safe_back(back)
    nav = "apps" if back.startswith("/applications") else "home" if back == "/" else "jobs"
    job = decorate(row)
    eligible = state.db.conn.execute(
        f"SELECT 1 FROM ({BASE_SQL}) WHERE id = ? AND {ranking.eligible_sql(cfg())}", (job_id,)).fetchone()
    if eligible:
        ranking.rank([job], cfg())
    return templates.TemplateResponse(request, "detail.html", {
        "nav": nav, "job": job, "back": back, "events": events,
        "min_fit": ranking.weights(cfg())["min_fit"],
        "letters": cover_letters.job_letters(job_id),
        "has_sample": bool((cfg().get("cover_letter") or {}).get("sample_path"))})


def set_applied(job_id: int, value: bool):
    if value:
        state.db.set_user_state(job_id, applied=1, applied_at=now_iso(), stage="applied",
                          stage_at=now_iso())
        state.db.log_event(job_id, "applied")
    else:
        state.db.set_user_state(job_id, applied=0, applied_at=None, stage=None, stage_at=None)
        state.db.log_event(job_id, "unapplied")


@app.post("/job/{job_id}/toggle/{field}")
def toggle(request: Request, job_id: int, field: str, back: str = Form("/")):
    if field not in ("starred", "hidden", "applied"):
        raise HTTPException(400)
    current = state.db.conn.execute(f"SELECT {field} FROM user_state WHERE job_id = ?",
                              (job_id,)).fetchone()
    value = 0 if current and current[0] else 1
    if field == "applied":
        set_applied(job_id, bool(value))
    else:
        state.db.set_user_state(job_id, **{field: value})
    if wants_json(request):
        body = {"field": field, "value": value}
        if field == "applied":
            body["today"] = state.db.conn.execute(
                "SELECT COUNT(*) FROM user_state WHERE applied AND applied_at >= ?",
                (date.today().isoformat(),)).fetchone()[0]
            body["goal"] = daily_goal()
        return JSONResponse(body)
    return RedirectResponse(safe_back(back), status_code=303)


@app.post("/job/{job_id}/stage")
def set_stage(request: Request, job_id: int, stage: str = Form(...), back: str = Form("/")):
    if stage not in reporting.STAGES:
        raise HTTPException(400)
    applied = state.db.conn.execute("SELECT applied FROM user_state WHERE job_id = ?",
                              (job_id,)).fetchone()
    if not (applied and applied[0]):
        set_applied(job_id, True)
    state.db.set_user_state(job_id, stage=stage, stage_at=now_iso())
    state.db.log_event(job_id, "stage", stage)
    if wants_json(request):
        return JSONResponse({"stage": stage, "label": reporting.STAGES[stage]})
    return RedirectResponse(safe_back(back), status_code=303)


@app.post("/job/{job_id}/notes")
def save_notes(request: Request, job_id: int, notes: str = Form(""), back: str = Form("/")):
    state.db.set_user_state(job_id, notes=notes.strip() or None)
    if wants_json(request):
        return JSONResponse({"ok": True})
    return RedirectResponse(safe_back(back), status_code=303)
