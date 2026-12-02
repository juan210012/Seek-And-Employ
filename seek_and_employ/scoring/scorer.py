"""Scores open jobs that have no score yet for the current resume and prompt.

Each priority level is routed to a lane (settings `scoring.routing`): "primary"
(or "gemini" / "claude", configured by the top-level `scoring` block) or "local"
(a model in Ollama, configured by `scoring.local`). A job counts as scored once
any model has scored it.
"""

from __future__ import annotations

import logging
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import date, datetime

from ..db import Database
from ..priority import Prioritizer
from ..text import french_required_by_text
from .claude_cli import ClaudeCLIBackend, UsageLimitError
from .gemini import DEFAULT_GEMINI_MODEL, GeminiBackend
from .ollama import OllamaBackend
from .prompt import (CUSTOM_RESUME_LEVELS, SCHEMA, build_job_message, build_system_prompt,
                     load_template, prompt_version, verdict_for)
from .resume import resume_text

log = logging.getLogger(__name__)


PRIMARY_LANES = frozenset({"primary", "gemini", "claude"})
DEFAULT_ROUTING = {"high": "primary", "medium": "primary", "low": "primary"}


def is_primary_lane(lane: str) -> bool:
    return lane in PRIMARY_LANES


def lane_config(settings: dict, lane: str) -> dict:
    """The primary lane ('primary', 'gemini', or 'claude') is configured by the
    top-level scoring keys; others by scoring.<lane> (e.g. scoring.local)."""
    cfg = settings["scoring"]
    return cfg if is_primary_lane(lane) else cfg[lane]


def make_backend(cfg: dict):
    kind = cfg.get("backend", "gemini")
    if kind == "gemini":
        return GeminiBackend(model=cfg.get("model", DEFAULT_GEMINI_MODEL),
                             timeout=cfg.get("timeout_seconds", 120),
                             api_key=cfg.get("api_key"),
                             requests_per_minute=cfg.get("requests_per_minute"))
    if kind == "claude_cli":
        backend = ClaudeCLIBackend(model=cfg.get("model", "sonnet"),
                                   timeout=cfg.get("timeout_seconds", 240),
                                   cli_path=cfg.get("claude_cli_path"))
        backend.name = cfg.get("model", "sonnet")
        return backend
    if kind == "ollama":
        return OllamaBackend(model=cfg["model"], url=cfg.get("url", "http://localhost:11434"),
                             num_ctx=cfg.get("num_ctx", 12288), think=cfg.get("think", False),
                             timeout=cfg.get("timeout_seconds", 600))
    raise ValueError(f"unknown scoring backend {kind!r}")


def normalize(result: dict) -> dict:
    result["score"] = max(0, min(100, int(result["score"])))
    result["verdict"] = verdict_for(result["score"])
    result["strengths"] = list(result.get("strengths") or [])[:4]
    result["gaps"] = list(result.get("gaps") or [])[:4]
    need = result.get("custom_resume_need")
    result["custom_resume_need"] = need if need in CUSTOM_RESUME_LEVELS else None
    return result


def score_jobs(db: Database, settings: dict, backend=None, limit: int | None = None,
               job_ids: list[int] | None = None, lanes: list[str] | None = None) -> dict:
    """Scores queued jobs lane by lane. `backend` (tests) replaces routing with a
    single lane that takes every enabled priority level."""
    cfg = settings["scoring"]
    resume_id, text = _resume(db, settings)
    system = build_system_prompt(settings["candidate"], text, load_template(settings))
    version = prompt_version(settings)
    keep_before = keep_scores_before(settings)
    limit = limit if limit is not None else cfg.get("max_per_run", 150)
    levels = cfg.get("priorities") or ["high", "medium", "low"]
    routing = {**DEFAULT_ROUTING, **(cfg.get("routing") or {})}
    totals = {"queued": 0, "scored": 0, "failed": 0, "stopped_on_limit": False}

    if job_ids:
        plan = [("primary", backend or make_backend(cfg), [db.job_by_id(i) for i in job_ids])]
    else:
        refresh_priorities(db, settings, only_unscored=True)
        if backend is not None:
            lane_levels = {"primary": levels}
        else:
            lane_levels = {}
            for level in levels:
                target = routing.get(level, "primary")
                lane_levels.setdefault(target, []).append(level)
        wanted = set(lanes) if lanes else None
        if wanted and wanted & PRIMARY_LANES:
            wanted = wanted | PRIMARY_LANES
        plan = []
        for lane, lane_lvls in lane_levels.items():
            if wanted and lane not in wanted:
                continue
            jobs = db.jobs_needing_score(resume_id, version, limit, lane_lvls, keep_before)
            if jobs:
                plan.append((lane, backend or make_backend(lane_config(settings, lane)), jobs))
        skipped = db.conn.execute(
            f"""SELECT COUNT(*) FROM jobs j WHERE j.status = 'open' AND j.excluded_reason IS NULL
                AND NOT EXISTS (SELECT 1 FROM scores s WHERE s.job_id = j.id)
                AND COALESCE(j.priority, 'low') NOT IN ({",".join("?" * len(levels))})""",
            levels).fetchone()[0]
        if skipped:
            log.info("%d unscored jobs skipped: priority not in %s", skipped, levels)

    if not plan:
        log.info("nothing to score")
        return totals
    for lane, lane_backend, jobs in plan:
        counts = _score_lane(db, settings, lane, lane_backend, jobs, resume_id, system)
        for key in ("queued", "scored", "failed"):
            totals[key] += counts[key]
        totals["stopped_on_limit"] |= counts["stopped_on_limit"]
        totals[lane] = counts
    return totals


def keep_scores_before(settings: dict) -> str | None:
    """scoring.keep_scores_before: scores made before this moment stay valid even
    though the resume or prompt has changed since (set when a change is applied
    to new jobs only)."""
    value = settings["scoring"].get("keep_scores_before")
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    return str(value) if value else None


class NoResumeError(Exception):
    """No resume file and no stored copy: nothing to score against."""


def _resume(db: Database, settings: dict) -> tuple[int, str]:
    resume_cfg = settings["resume"]
    try:
        text = resume_text(resume_cfg["path"])
        return db.upsert_resume(resume_cfg["label"], resume_cfg["path"], text), text
    except Exception as e:
        # The file may be mid-copy or renamed; keep going with the last stored copy.
        row = db.conn.execute(
            "SELECT id, text FROM resumes WHERE label = ? AND is_active = 1",
            (resume_cfg["label"],)).fetchone()
        if row is None:
            raise NoResumeError(
                f"no resume to score against: can't read {resume_cfg['path']}. Upload "
                "your resume on the Profile page (http://localhost:8000/profile).") from e
        log.warning("can't read resume %s (%s); using the copy stored on the last run",
                    resume_cfg["path"], e)
        return row["id"], row["text"]


def _score_lane(db, settings, lane, backend, jobs, resume_id, system) -> dict:
    model = getattr(backend, "name", None) or settings["scoring"].get("model", DEFAULT_GEMINI_MODEL)
    primary = is_primary_lane(lane)
    lane_cfg = settings["scoring"] if primary else settings["scoring"].get(lane, settings["scoring"])
    concurrency = lane_cfg.get("concurrency", 3)
    calibration = None if primary else lane_cfg.get("calibrate")
    counts = {"queued": len(jobs), "scored": 0, "failed": 0, "stopped_on_limit": False}
    version = prompt_version(settings)
    log.info("[%s] scoring %d jobs with %s (%s)", lane, len(jobs), model, version)
    run_id = db.start_run("score")

    travel_sources = {r[0] for r in db.conn.execute(
        "SELECT id FROM sources WHERE json_extract(config_json, '$.travel_ok')")}
    source_notes = dict(db.conn.execute(
        """SELECT id, json_extract(config_json, '$.scoring_note') FROM sources
           WHERE json_extract(config_json, '$.scoring_note') IS NOT NULL""").fetchall())
    pending_jobs = iter(jobs)
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        running = {}

        def submit_next():
            job = next(pending_jobs, None)
            if job is not None:
                message = build_job_message(job, travel_ok=job["source_id"] in travel_sources,
                                            note=source_notes.get(job["source_id"]))
                running[pool.submit(backend.score, system, message, SCHEMA)] = job

        for _ in range(concurrency):
            submit_next()
        while running:
            done, _ = wait(running, return_when=FIRST_COMPLETED)
            for fut in done:
                job = running.pop(fut)
                try:
                    raw = fut.result()
                    if calibration:
                        # Map this model's scores onto Claude's scale (see tools/eval_local.py).
                        raw["score"] = round(calibration["scale"] * int(raw["score"])
                                             + calibration["offset"])
                    result = normalize(raw)
                    # Local models miss French requirements more often than frontier models,
                    # so the text check backs them up (it can only raise the flag).
                    if not primary and result.get("french_requirement") != "required" and \
                            french_required_by_text(job["title"], job["description_text"] or ""):
                        result["french_requirement"] = "required"
                except UsageLimitError as e:
                    counts["stopped_on_limit"] = True
                    log.warning("usage limit reached, stopping; the rest carries over: %s", e)
                    continue
                except Exception as e:
                    counts["failed"] += 1
                    log.warning("scoring job %s (%s) failed: %s", job["id"], job["title"], e)
                    err_low = str(e).lower()
                    if any(tok in err_low for tok in (
                        "can't reach ollama", "not found", "not_found",
                        "no longer available", "api key not valid",
                    )):
                        # Backend is down, key is invalid, or model isn't available: fail fast.
                        counts["stopped_on_limit"] = True
                        log.error("stopping the %s lane: %s", lane, e)
                else:
                    # Database writes stay on this thread.
                    db.save_score(job["id"], resume_id, model, version,
                                  job["description_hash"], result)
                    _store_llm_closing_date(db, job["id"], result.get("stated_closing_date"))
                    counts["scored"] += 1
                    log.info("[%s %d/%d] %3d %-8s %s", lane, counts["scored"], len(jobs),
                             result["score"], result["verdict"], job["title"])
                if not counts["stopped_on_limit"]:
                    submit_next()

    db.finish_run(run_id, found=counts["queued"], new=counts["scored"],
                  errors=counts["failed"], complete=int(not counts["stopped_on_limit"]),
                  message=f"{lane}: stopped early" if counts["stopped_on_limit"] else lane)
    return counts


def refresh_priorities(db: Database, settings: dict, only_unscored: bool = False) -> int:
    """(Re)computes job priorities from the keywords in settings, so edits to
    the keyword lists take effect on the next run."""
    p = Prioritizer.from_settings(settings)
    where = (
        "WHERE excluded_reason IS NULL AND NOT EXISTS (SELECT 1 FROM scores s WHERE s.job_id = jobs.id)"
        if only_unscored else ""
    )
    rows = db.conn.execute(f"SELECT id, source_id, title, description_text FROM jobs {where}").fetchall()
    # Sources marked score_all have every job scored, so every job is high priority.
    score_all = {r[0] for r in db.conn.execute(
        "SELECT id FROM sources WHERE json_extract(config_json, '$.score_all')")}
    db.set_priorities([
        ("high", "source scores every job", r["id"]) if r["source_id"] in score_all
        else (*p.classify(r["title"], r["description_text"] or ""), r["id"])
        for r in rows])
    return len(rows)


def _store_llm_closing_date(db: Database, job_id: int, value):
    if not value:
        return
    try:
        d = date.fromisoformat(str(value)[:10])
    except ValueError:
        return
    db.set_closing_date_if_missing(job_id, d.isoformat(), "llm")
