"""Daily scrape → expire → link-check → delist stages.

A job is never deleted. It closes when its closing date passes (expired), when it
is missing from a complete listing and its link is dead (delisted), or when its
link is dead on consecutive checks (link_dead). It reopens if it shows up again.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .db import Database, text_hash
from .models import JobStub, LiveStatus
from .prefilter import exclusion_reason
from .scrapers import BaseScraper

log = logging.getLogger(__name__)


@dataclass
class ScrapeResult:
    found: int = 0
    new: int = 0
    reopened: int = 0
    closed: int = 0
    errors: int = 0
    complete: bool = False
    message: str = ""


MAX_CONSECUTIVE_403 = 8


def scrape_source(db: Database, source_id: int, scraper: BaseScraper, settings: dict,
                  today: date | None = None) -> ScrapeResult:
    today = today or date.today()
    allowed = settings.get("location", {}).get("allowed_places", [])
    filters_cfg = settings.get("filters") or {}
    blocked = filters_cfg.get("blocked_companies") or []
    max_years = filters_cfg.get("max_required_years")
    exclude_french = bool(filters_cfg.get("exclude_french", False))
    result = ScrapeResult()
    run_id = db.start_run("scrape", source_id)
    seen: set[str] = set()
    consecutive_403 = 0

    try:
        for stub in scraper.list_jobs():
            if stub.external_id in seen:
                continue
            seen.add(stub.external_id)
            result.found += 1
            try:
                _handle_stub(db, source_id, scraper, stub, allowed, today, result,
                             blocked=blocked, max_years=max_years, exclude_french=exclude_french)
                consecutive_403 = 0
            except Exception as e:  # one bad job shouldn't stop the source
                result.errors += 1
                log.warning("%s: failed on %s: %s", scraper.name, stub.external_id, e)
                if "403" in str(e):
                    consecutive_403 += 1
                    if consecutive_403 >= MAX_CONSECUTIVE_403:
                        raise RuntimeError(
                            f"aborted after {consecutive_403} consecutive HTTP 403 responses (site/WAF blocking detail pages)"
                        ) from e
                else:
                    consecutive_403 = 0
            if result.found % 100 == 0:
                log.info("%s: %d listed so far (%d new)", scraper.name, result.found, result.new)
        result.complete = _listing_complete(db, source_id, scraper, result, settings)
    except Exception as e:
        result.message = f"listing failed: {e}"
        log.error("%s: %s", scraper.name, result.message)

    if result.complete:
        result.closed += _delist_missing(db, source_id, scraper, seen)
    elif not result.message:
        result.message = "listing looked incomplete; skipped delisting"

    status = "ok" if result.complete and not result.errors else \
        ("partial" if result.complete else "failed")
    db.finish_source_run(source_id, status, result.found if result.complete else None)
    db.finish_run(run_id, found=result.found, new=result.new, closed=result.closed,
                  errors=result.errors, complete=int(result.complete),
                  message=result.message or None)
    log.info("%s: %s; %d listed, %d new, %d reopened, %d closed, %d errors",
             scraper.name, status, result.found, result.new, result.reopened,
             result.closed, result.errors)
    return result


def _is_exact_duplicate(db: Database, posting, exclude_job_id: int | None = None) -> bool:
    """True when an open, non-excluded job already has the exact same company,
    title, and description hash (catches mirrored postings across/within boards)."""
    desc = posting.description_text or ""
    if len(desc) < 120:
        return False
    h = text_hash(desc)
    comp = (posting.company or "").strip().lower()
    title = (posting.title or "").strip().lower()
    if exclude_job_id is not None:
        row = db.conn.execute(
            """SELECT 1 FROM jobs
               WHERE status = 'open' AND excluded_reason IS NULL AND id <> ?
                 AND description_hash = ? AND lower(COALESCE(company, '')) = ?
                 AND lower(title) = ? LIMIT 1""",
            (exclude_job_id, h, comp, title),
        ).fetchone()
    else:
        row = db.conn.execute(
            """SELECT 1 FROM jobs
               WHERE status = 'open' AND excluded_reason IS NULL
                 AND description_hash = ? AND lower(COALESCE(company, '')) = ?
                 AND lower(title) = ? LIMIT 1""",
            (h, comp, title),
        ).fetchone()
    return row is not None


def _handle_stub(db, source_id, scraper, stub: JobStub, allowed, today, result,
                 blocked=None, max_years=None, exclude_french: bool = False):
    countries = scraper.config.get("countries")
    # score_all sources keep every job for scoring, wherever it is.
    travel_ok = bool(scraper.config.get("travel_ok") or scraper.config.get("score_all"))
    existing = db.get_job(source_id, stub.external_id)
    if existing is None:
        posting = _with_location_hint(scraper.fetch_detail(stub), scraper.config)
        reason = exclusion_reason(
            posting, allowed, countries, travel_ok,
            blocked_companies=blocked, max_required_years=max_years,
            source_name=scraper.name, exclude_french=exclude_french,
        )
        if reason is None and _is_exact_duplicate(db, posting):
            reason = "duplicate"
        db.insert_job(source_id, posting, reason)
        result.new += 1
        return

    db.mark_seen(existing["id"])
    if existing["status"] == "closed":
        # Back in the listing. Refresh details in case the closing date moved.
        posting = _with_location_hint(scraper.fetch_detail(stub), scraper.config)
        reason = exclusion_reason(
            posting, allowed, countries, travel_ok,
            blocked_companies=blocked, max_required_years=max_years,
            source_name=scraper.name, exclude_french=exclude_french,
        )
        if reason is None and _is_exact_duplicate(db, posting, exclude_job_id=existing["id"]):
            reason = "duplicate"
        db.update_job_detail(existing["id"], posting, reason)
        if posting.closing_date is None or posting.closing_date >= today:
            db.reopen(existing["id"], existing["closed_reason"], existing["closing_date"])
            result.reopened += 1


def _with_location_hint(posting, config: dict):
    """Some sites name buildings or campuses instead of cities ("Sherbrooke 680",
    "Main Campus"); a source's `location_hint` adds the city so the location
    filter and the LLM can place the job."""
    hint = config.get("location_hint")
    if hint and hint.lower() not in (posting.location or "").lower():
        posting.location = f"{posting.location} ({hint})" if posting.location else hint
    return posting


def _listing_complete(db, source_id, scraper, result: ScrapeResult, settings) -> bool:
    if result.found == 0:
        result.message = "listing returned no jobs"
        return False
    if scraper.expected_total and result.found < scraper.expected_total * 0.95:
        result.message = f"listed {result.found} of {scraper.expected_total} reported"
        return False
    previous = db.get_source(source_id)["last_found"]
    ratio = settings.get("scraping", {}).get("min_listing_ratio", 0.5)
    if previous and result.found < previous * ratio:
        # A real drop or a broken listing. Delisting still needs each missing
        # job's own link to be dead, so it's safe to carry on; just flag it.
        result.message = f"listed {result.found}, previous run listed {previous}; links verified"
        log.warning("%s: %s", scraper.name, result.message)
    return True


def _delist_missing(db, source_id, scraper, seen: set[str]) -> int:
    """Open jobs absent from a complete listing close if their link is also dead.
    A live or unreachable link keeps them open: two signals are needed."""
    closed = 0
    for job in db.open_jobs(source_id):
        if job["external_id"] in seen:
            continue
        status = scraper.is_live(job["url"], json.loads(job["meta_json"] or "{}"))
        db.record_link_check(job["id"], dead=status is LiveStatus.DEAD)
        if status is LiveStatus.DEAD:
            db.close_job(job["id"], "delisted")
            closed += 1
    return closed


def expire_jobs(db: Database, today: date | None = None) -> int:
    n = db.expire_jobs(today or date.today())
    log.info("expired %d jobs past their closing date", n)
    return n


def check_links(db: Database, source_id: int, scraper: BaseScraper, settings: dict) -> int:
    """Re-verifies open jobs whose link hasn't been checked recently. Closes after
    N consecutive dead results so one bad response can't close a job."""
    cfg = settings.get("link_check", {})
    cutoff = (datetime.now() - timedelta(days=cfg.get("recheck_days", 7))).isoformat()
    strikes = cfg.get("dead_strikes_to_close", 2)
    closed = 0
    jobs = db.jobs_due_for_link_check(source_id, cutoff, cfg.get("max_per_run", 150))
    for job in jobs:
        status = scraper.is_live(job["url"], json.loads(job["meta_json"] or "{}"))
        if status is LiveStatus.UNKNOWN:
            continue
        dead_count = db.record_link_check(job["id"], dead=status is LiveStatus.DEAD)
        if dead_count >= strikes:
            db.close_job(job["id"], "link_dead")
            closed += 1
    log.info("%s: link-checked %d jobs, closed %d", scraper.name, len(jobs), closed)
    return closed
