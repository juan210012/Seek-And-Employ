"""Apply-next ranking: which good-fit jobs to apply to first.

Separate from the fit score. Fit says how well a job matches the resume; this
adds timing signals that make applying now worth more: a fresh posting (early
applicants get read), a re-posted role (often unfilled), a deadline coming up,
and remote or hybrid work. Weights live in settings `apply_ranking`.
"""

from __future__ import annotations

from datetime import date

DEFAULTS = {
    "min_fit": 55,          # only jobs with at least this fit score are ranked
    "fit": 60,              # a fit of 100 is worth this many points
    "posted_2_days": 15,
    "posted_7_days": 10,
    "posted_14_days": 5,
    "reposted": 10,         # deadline passed, then re-posted: often unfilled
    "back_online": 3,       # vanished from the listing, then came back
    "closes_3_days": 12,
    "closes_7_days": 8,
    "closes_14_days": 3,
    "remote": 5,
    "hybrid": 2,
}
REPOST_RECENT_DAYS = 14


def weights(settings: dict) -> dict:
    return {**DEFAULTS, **(settings.get("apply_ranking") or {})}


def _days_ago(value: str | None, today: date) -> int | None:
    if not value:
        return None
    try:
        return (today - date.fromisoformat(value[:10])).days
    except ValueError:
        return None


def _band(days: int | None, w: dict, key: str) -> int:
    """Points for the tightest of the 2/3, 7 and 14 day bands that `days` falls in."""
    if days is None or days < 0:
        return 0
    for limit, suffix in ((2, "2_days"), (3, "3_days"), (7, "7_days"), (14, "14_days")):
        name = f"{key}_{suffix}"
        if name in w and days <= limit:
            return w[name]
    return 0


def apply_priority(job: dict, w: dict, today: date | None = None) -> tuple[int, list[tuple[str, int]]]:
    """(0-100 priority, [(reason, points)...]) for a scored, open job."""
    today = today or date.today()
    reasons = [(f"Fit {job['score']}", round(job["score"] * w["fit"] / 100))]

    # The employer's posting date when known; a re-post refreshes it.
    age = _days_ago(job.get("posted_date"), today)
    if age is None:
        age = _days_ago(job.get("first_seen_at"), today)
    points = _band(age, w, "posted")
    if points:
        reasons.append(("Posted today" if age == 0 else f"Posted {age}d ago", points))

    reopened = _days_ago(job.get("reopened_at"), today)
    if job.get("reposted") and reopened is not None and reopened <= REPOST_RECENT_DAYS:
        if job.get("reopened_from") == "expired":
            reasons.append(("Re-posted", w["reposted"]))
        else:
            reasons.append(("Back online", w["back_online"]))

    left = job.get("days_left")
    points = _band(left, w, "closes")
    if points:
        reasons.append(("Closes today" if left == 0 else f"Closes in {left}d", points))

    mode = job.get("work_mode")
    if mode in ("remote", "hybrid") and w.get(mode):
        reasons.append((mode.capitalize(), w[mode]))

    total = min(100, sum(p for _, p in reasons if p > 0))
    return total, [(label, p) for label, p in reasons if p]


def rank(jobs: list[dict], settings: dict, today: date | None = None) -> list[dict]:
    """Adds apply_priority / apply_reasons to each job and sorts best first.
    Ties go to the better fit, then the newer job."""
    w = weights(settings)
    for job in jobs:
        job["apply_priority"], job["apply_reasons"] = apply_priority(job, w, today)
    return sorted(jobs, key=lambda j: (j["apply_priority"], j["score"] or 0, j["first_seen_at"]),
                  reverse=True)


def eligible_sql(settings: dict) -> str:
    """Rankable jobs, as a condition on the web app's job columns."""
    min_fit = int(weights(settings)["min_fit"])
    return (f"status = 'open' AND score >= {min_fit} AND exclusion IS NULL "
            "AND NOT hidden AND NOT applied")


