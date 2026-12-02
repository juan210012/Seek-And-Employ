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

from fastapi import FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from ..db import now_iso
from ..scoring.prompt import CUSTOM_RESUME_LABELS, CUSTOM_RESUME_LEVELS, ROLE_FAMILIES, prompt_version
from ..scoring.scorer import keep_scores_before
from . import account, capture, cover_letters, ranking, reporting, state
from .state import cfg, templates

app = FastAPI(title="Seek and Employ")
app.include_router(account.router)
app.include_router(capture.router)
app.include_router(cover_letters.router)

PAGE_SIZE = 40


def daily_goal() -> int | None:
    return (cfg().get("tracking") or {}).get("daily_goal")

# Why a scored job is excluded from Matches, given the candidate's constraints.
EXCLUSION_SQL = """
CASE
  WHEN j.excluded_reason = 'source' THEN 'Excluded source'
  WHEN j.excluded_reason = 'duplicate' THEN 'Duplicate posting'
  WHEN j.excluded_reason = 'company' THEN 'Blacklisted company'
  WHEN j.excluded_reason = 'country' THEN 'Outside Canada'
  WHEN j.excluded_reason = 'location' THEN 'Outside your area (pre-filter)'
  WHEN j.excluded_reason = 'french' THEN 'French required'
  WHEN j.excluded_reason = 'experience' THEN 'Experience requirement too high'
  WHEN sc.french_requirement = 'required' THEN 'French required'
  WHEN json_extract(src.config_json, '$.travel_ok') THEN NULL
  WHEN sc.work_mode = 'onsite' THEN 'On-site only'
  WHEN sc.location_fit = 'out_of_range' AND sc.work_mode <> 'remote' THEN 'Outside your area'
END
"""


def _blocked_companies() -> list[str]:
    raw = (cfg().get("filters") or {}).get("blocked_companies") or []
    return [str(x).strip().lower() for x in raw if str(x).strip()]


def _default_max_age_days() -> int:
    raw = (cfg().get("filters") or {}).get("max_age_days")
    try:
        return max(0, int(raw)) if raw is not None else 0
    except (TypeError, ValueError):
        return 0


def _not_blocked_sql() -> tuple[str, list]:
    """SQL predicate + params excluding jobs matching filters.blocked_companies."""
    blocked = _blocked_companies()
    if not blocked:
        return "1", []
    parts, params = [], []
    for name in blocked:
        parts.append("(lower(COALESCE(company, '')) NOT LIKE ? AND lower(COALESCE(source_name, '')) NOT LIKE ?)")
        like = f"%{name}%"
        params.extend([like, like])
    return " AND ".join(parts), params


def _blocked_any_sql() -> tuple[str, list]:
    """SQL predicate + params matching jobs from filters.blocked_companies."""
    blocked = _blocked_companies()
    if not blocked:
        return "0", []
    parts, params = [], []
    for name in blocked:
        parts.append("(lower(COALESCE(company, '')) LIKE ? OR lower(COALESCE(source_name, '')) LIKE ?)")
        like = f"%{name}%"
        params.extend([like, like])
    return "(" + " OR ".join(parts) + ")", params


def _age_cutoff_sql(days: int) -> tuple[str, list]:
    if not days or days <= 0:
        return "1", []
    cutoff = (date.today() - timedelta(days=days)).isoformat()
    return "COALESCE(posted_date, substr(first_seen_at, 1, 10)) >= ?", [cutoff]


def _scored_within_sql(scored_within: str) -> tuple[str, list]:
    val = (scored_within or "").strip().lower()
    if not val:
        return "1", []
    if val == "today":
        cutoff = date.today().isoformat()
        return "scored_at IS NOT NULL AND scored_at >= ?", [cutoff]
    if val == "1":
        cutoff = (datetime.now() - timedelta(hours=24)).isoformat(timespec="seconds")
        return "scored_at IS NOT NULL AND scored_at >= ?", [cutoff]
    if val.isdigit() and int(val) > 0:
        cutoff = (date.today() - timedelta(days=int(val))).isoformat()
        return "scored_at IS NOT NULL AND scored_at >= ?", [cutoff]
    return "1", []


BASE_SQL = f"""
SELECT j.*, src.name AS source_name,
       COALESCE(NULLIF(trim(j.company), ''), src.name) AS employer,
       COALESCE(json_extract(src.config_json, '$.industry'), 'Other') AS industry,
       sc.score, sc.verdict, sc.summary, sc.strengths_json, sc.gaps_json, sc.role_family,
       sc.seniority_fit, sc.french_requirement, sc.work_mode, sc.location_fit,
       sc.custom_resume_need, sc.model, sc.prompt_version, sc.scored_at, sc.resume_id AS score_resume_id,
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


def ranked(where: str, params: list, sstate, max_age_days: int | None = None) -> list[dict]:
    """Rankable jobs matching `where`, best apply-next priority first."""
    clauses = [ranking.eligible_sql(cfg())]
    all_params: list = []
    nb_sql, nb_params = _not_blocked_sql()
    if nb_sql != "1":
        clauses.append(nb_sql)
        all_params.extend(nb_params)
    age_days = _default_max_age_days() if max_age_days is None else max_age_days
    age_sql, age_params = _age_cutoff_sql(age_days)
    if age_sql != "1":
        clauses.append(age_sql)
        all_params.extend(age_params)
    if where and where != "1":
        clauses.append(f"({where})")
        all_params.extend(params)
    rows = state.db.conn.execute(
        f"SELECT * FROM ({BASE_SQL}) WHERE {' AND '.join(clauses)}", all_params)
    return ranking.rank([decorate(r, sstate) for r in rows], cfg())


SORTS = {
    "score": "score IS NULL, score DESC, "
             "CASE priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, first_seen_at DESC",
    "scored": "scored_at IS NULL, scored_at DESC, score DESC",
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
    job["posted_days_ago"] = None
    if job.get("posted_date"):
        try:
            job["posted_days_ago"] = (today - date.fromisoformat(job["posted_date"][:10])).days
        except ValueError:
            pass
    job["scored_days_ago"] = None
    if job.get("scored_at"):
        try:
            job["scored_days_ago"] = (today - date.fromisoformat(job["scored_at"][:10])).days
        except ValueError:
            pass
    job["custom_resume_label"] = CUSTOM_RESUME_LABELS.get(job.get("custom_resume_need"))
    if not job["exclusion"]:
        comp = (job.get("company") or "").lower()
        src = (job.get("source_name") or "").lower()
        if any(b in comp or b in src for b in _blocked_companies()):
            job["exclusion"] = "Blacklisted company"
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
    nb_sql, nb_params = _not_blocked_sql()
    apply_next = ranked("1", [], sstate)
    new_match_count = state.db.conn.execute(
        f"SELECT COUNT(*) FROM ({BASE_SQL}) WHERE {matches} AND {nb_sql} AND first_seen_at >= ? AND score >= 40",
        (*nb_params, new_cutoff())).fetchone()[0]
    closing = [decorate(r, sstate) for r in state.db.conn.execute(
        f"""SELECT * FROM ({BASE_SQL}) WHERE {matches} AND {nb_sql} AND NOT applied
              AND closing_date BETWEEN ? AND ? AND (score >= 40 OR starred)
            ORDER BY closing_date, score DESC LIMIT 5""",
        (*nb_params, today.isoformat(), (today + timedelta(days=7)).isoformat()))]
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
             source: list[str] = Query(default=[]), source_mode: str = "include",
             role: str = "", sort: str = "score", new: str = "",
             work: str = "", loc: str = "", closes: str = "", hide_applied: str = "",
             industry: str = "", priority: str = "", reposted: str = "",
             max_age: str = "", scored_within: str = "", custom_resume: str = "",
             page: int = 1):
    if view not in VIEWS:
        view = "next"
    selected_sources = [s.strip() for s in source if s and s.strip()]
    source_mode = "exclude" if source_mode == "exclude" else "include"
    default_age = _default_max_age_days()
    # On primary discovery views, apply settings default max_age unless user explicitly picks "all" or a value.
    if max_age == "all":
        effective_age = 0
        age_select = "all"
    elif max_age.isdigit():
        effective_age = int(max_age)
        age_select = max_age
    elif view in ("next", "matches", "unscored") and default_age > 0:
        effective_age = default_age
        age_select = str(default_age)
    else:
        effective_age = 0
        age_select = "all"

    where, params = [], []
    nb_sql, nb_params = _not_blocked_sql()
    blk_sql, blk_params = _blocked_any_sql()

    if view == "excluded":
        # Include dynamically blacklisted companies in Excluded too.
        base_cond = view_condition(view)
        if blk_sql != "0":
            where.append(f"(({base_cond}) OR (status = 'open' AND NOT hidden AND {blk_sql}))")
            params.extend(blk_params)
        else:
            where.append(base_cond)
    else:
        where.append(view_condition(view))
        if view in ("next", "matches", "unscored") and nb_sql != "1":
            where.append(nb_sql)
            params.extend(nb_params)

    age_sql, age_params = _age_cutoff_sql(effective_age)
    if age_sql != "1":
        where.append(age_sql)
        params.extend(age_params)

    user_filters = []
    user_params = []
    if q:
        q_stripped = q.strip().lstrip("#")
        if q_stripped.isdigit():
            user_filters.append("(id = ? OR title LIKE ? OR description_text LIKE ? OR location LIKE ?)")
            user_params += [int(q_stripped), f"%{q}%", f"%{q}%", f"%{q}%"]
        else:
            user_filters.append("(title LIKE ? OR description_text LIKE ? OR location LIKE ? OR company LIKE ?)")
            user_params += [f"%{q}%"] * 4
    if min_score.isdigit():
        user_filters.append("score >= ?")
        user_params.append(int(min_score))
    if selected_sources:
        marks = ",".join("?" * len(selected_sources))
        if source_mode == "exclude":
            user_filters.append(f"(employer NOT IN ({marks}) AND source_name NOT IN ({marks}))")
        else:
            user_filters.append(f"(employer IN ({marks}) OR source_name IN ({marks}))")
        user_params.extend(selected_sources)
        user_params.extend(selected_sources)
    sc_sql, sc_params = _scored_within_sql(scored_within)
    if sc_sql != "1":
        user_filters.append(sc_sql)
        user_params.extend(sc_params)
    if role:
        user_filters.append("role_family = ?")
        user_params.append(role)
    if new:
        user_filters.append("first_seen_at >= ?")
        user_params.append(new_cutoff())
    if priority in ("high", "medium", "low"):
        user_filters.append("COALESCE(priority, 'low') = ?")
        user_params.append(priority)
    if custom_resume in CUSTOM_RESUME_LEVELS:
        user_filters.append("custom_resume_need = ?")
        user_params.append(custom_resume)
    if industry:
        user_filters.append("industry = ?")
        user_params.append(industry)
    if work in WORK_FILTERS:
        user_filters.append(WORK_FILTERS[work])
    if loc:
        user_filters.append("location LIKE ?")
        user_params.append(f"%{loc}%")
    if closes.isdigit():
        user_filters.append("closing_date BETWEEN ? AND ?")
        user_params += [date.today().isoformat(),
                        (date.today() + timedelta(days=int(closes))).isoformat()]
    if hide_applied:
        user_filters.append("NOT applied")
    if reposted:
        user_filters.append("reopened_at IS NOT NULL")

    where.extend(user_filters)
    params.extend(user_params)

    filtered = f"SELECT * FROM ({BASE_SQL}) WHERE {' AND '.join(where)}"
    sstate = scoring_state()
    if view == "next":
        # Ranked in Python (a few hundred jobs), so the list, dashboard and job page agree.
        everything = ranked(" AND ".join(user_filters) or "1", user_params, sstate, max_age_days=effective_age)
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

    # Tab counts respect live blacklist and default age cutoff on discovery tabs.
    count_exprs, count_params = [], []
    def_age_sql, def_age_params = _age_cutoff_sql(default_age)
    for key in VIEWS:
        cond = view_condition(key)
        if key in ("next", "matches", "unscored"):
            sub = [cond]
            if nb_sql != "1":
                sub.append(nb_sql)
                count_params.extend(nb_params)
            if def_age_sql != "1":
                sub.append(def_age_sql)
                count_params.extend(def_age_params)
            cond = " AND ".join(sub)
        elif key == "excluded" and blk_sql != "0":
            cond = f"(({cond}) OR (status = 'open' AND NOT hidden AND {blk_sql}))"
            count_params.extend(blk_params)
        count_exprs.append(f"SUM(CASE WHEN {cond} THEN 1 ELSE 0 END) AS {key}")
    counts = dict(state.db.conn.execute(
        "SELECT " + ", ".join(count_exprs) + f" FROM ({BASE_SQL})", count_params).fetchone())

    employer_rows = state.db.conn.execute(
        """SELECT DISTINCT COALESCE(NULLIF(trim(j.company), ''), src.name) AS emp
           FROM jobs j JOIN sources src ON src.id = j.source_id
           WHERE j.excluded_reason IS NULL
           UNION
           SELECT name AS emp FROM sources
           ORDER BY 1 COLLATE NOCASE"""
    ).fetchall()
    employers = [r[0] for r in employer_rows if r[0]]
    selected_set = set(selected_sources)
    # Show selected employers first in the picker so active selections are always visible.
    employers_ordered = [e for e in employers if e in selected_set] + [
        e for e in employers if e not in selected_set
    ]
    sources = [r["name"] for r in state.db.conn.execute("SELECT name FROM sources ORDER BY name")]
    industries = [r[0] for r in state.db.conn.execute(
        """SELECT DISTINCT COALESCE(json_extract(config_json, '$.industry'), 'Other')
           FROM sources ORDER BY 1""")]
    query_pairs = [(k, v) for k, v in request.query_params.multi_items() if k != "page" and v]
    advanced = any([role, priority, industry, closes, hide_applied, custom_resume])
    age_options = sorted({7, 14, 30, 60, 90} | ({default_age} if default_age > 0 else set()))
    return templates.TemplateResponse(request, "list.html", {
        "nav": "jobs", "jobs": jobs, "view": view, "views": VIEWS, "counts": counts, "q": q,
        "min_score": min_score, "selected_sources": selected_sources, "source_mode": source_mode,
        "employers": employers_ordered, "role": role, "sort": sort, "new": new,
        "work": work, "loc": loc, "closes": closes, "hide_applied": hide_applied,
        "industry": industry, "industries": industries, "priority": priority,
        "max_age": age_select, "age_options": age_options, "scored_within": scored_within,
        "custom_resume": custom_resume, "custom_resume_options": list(CUSTOM_RESUME_LABELS.items()),
        "queued_levels": cfg()["scoring"].get("priorities") or ["high", "medium", "low"],
        "sources": sources, "roles": ROLE_FAMILIES, "total": total, "page": page,
        "pages": pages, "page_size": PAGE_SIZE, "page_query": urlencode(query_pairs, doseq=True),
        "advanced": advanced, "filtered": bool(user_filters) or (max_age != ""),
        "reposted": reposted,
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
