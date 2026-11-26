"""Application tracking numbers for the dashboard. Pure functions, no database."""

from __future__ import annotations

from collections import Counter
from datetime import date, timedelta

# Pipeline stages, in order. The last two are outcomes rather than progress.
STAGES = {
    "applied": "Applied",
    "screening": "Screening",
    "interview": "Interviewing",
    "offer": "Offer",
    "rejected": "Rejected",
    "withdrawn": "Withdrawn",
}
ACTIVE_STAGES = ("applied", "screening", "interview", "offer")
RESPONDED_STAGES = ("screening", "interview", "offer", "rejected")


def nice_max(value: int) -> int:
    """Smallest clean axis maximum at or above value."""
    for step in (2, 4, 6, 8, 10, 12, 16, 20, 24, 30, 40, 50, 60, 80, 100):
        if value <= step:
            return step
    return -(-value // 50) * 50


def daily_counts(applied_dates: list[date], days: int, today: date) -> list[dict]:
    """One entry per day for the last `days` days, oldest first."""
    counts = Counter(applied_dates)
    start = today - timedelta(days=days - 1)
    out = []
    for i in range(days):
        d = start + timedelta(days=i)
        out.append({"date": d, "n": counts.get(d, 0), "is_today": d == today,
                    "weekday": d.weekday()})
    return out


def streak(applied_dates: list[date], today: date) -> int:
    """Consecutive days with at least one application, ending today, or
    yesterday if nothing has been sent yet today."""
    days = set(applied_dates)
    d = today if today in days else today - timedelta(days=1)
    n = 0
    while d in days:
        n += 1
        d -= timedelta(days=1)
    return n


def week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def summarize(apps: list[dict], today: date) -> dict:
    """Headline numbers from applications (dicts with applied_on: date, stage, industry)."""
    dates = [a["applied_on"] for a in apps]
    this_week = week_start(today)
    last_week = this_week - timedelta(days=7)
    stages = Counter(a["stage"] or "applied" for a in apps)
    responded = sum(stages[s] for s in RESPONDED_STAGES)
    by_industry = Counter(a["industry"] for a in apps).most_common()
    if len(by_industry) > 6:
        by_industry = by_industry[:5] + [("Other", sum(n for _, n in by_industry[5:]))]
    first = min(dates) if dates else today
    active_days = (today - first).days + 1
    return {
        "total": len(apps),
        "today": sum(d == today for d in dates),
        "this_week": sum(d >= this_week for d in dates),
        "last_week": sum(last_week <= d < this_week for d in dates),
        # Same weekdays last week, so a Thursday compares Mon-Thu with Mon-Thu.
        "last_week_to_date": sum(last_week <= d <= today - timedelta(days=7) for d in dates),
        "streak": streak(dates, today),
        "per_day": round(len(apps) / active_days, 1) if apps else 0,
        "since": first,
        "stages": [(key, label, stages.get(key, 0)) for key, label in STAGES.items()],
        "active": sum(stages[s] for s in ACTIVE_STAGES),
        "interviews": stages["interview"],
        "response_rate": round(100 * responded / len(apps)) if apps else None,
        "by_industry": by_industry,
    }
