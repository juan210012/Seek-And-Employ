"""Local capture API for passive browser extensions (e.g. Firefox LinkedIn capture).

Lets you browse LinkedIn (or any job board) manually in your own browser and
save postings you are actively viewing directly into `jobs.db` for Gemini
scoring and tracking — with zero automated crawling against LinkedIn.
"""

from __future__ import annotations

import hashlib
import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from ..models import JobPosting
from ..prefilter import exclusion_reason
from ..priority import Prioritizer
from ..text import parse_date, parse_deadline, parse_posted_date, parse_salary
from . import state
from .state import cfg

router = APIRouter(prefix="/api/capture", tags=["capture"])

CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
}


class CapturedJob(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    url: str = Field(..., min_length=1, max_length=2000)
    company: str = Field(default="Unknown Employer", max_length=200)
    external_id: str | None = Field(default=None, max_length=200)
    location: str | None = Field(default=None, max_length=300)
    description_text: str = Field(default="")
    salary_text: str | None = Field(default=None, max_length=200)
    employment_type: str | None = Field(default=None, max_length=100)
    posted_date: str | None = Field(default=None, max_length=50)
    source: str = Field(default="LinkedIn (Manual)", max_length=120)
    industry: str = Field(default="Manual Capture", max_length=100)


def _derive_external_id(payload: CapturedJob) -> str:
    if payload.external_id and payload.external_id.strip():
        return payload.external_id.strip()
    m = re.search(r"(?:currentJobId=|/jobs/view/)(\d+)", payload.url)
    if m:
        return m.group(1)
    return hashlib.sha256(f"{payload.url}|{payload.title}".encode()).hexdigest()[:16]


@router.options("")
@router.options("/health")
def capture_preflight():
    return Response(status_code=204, headers=CORS_HEADERS)


@router.get("/health")
def capture_health():
    return JSONResponse({"ok": True, "app": "Seek and Employ"}, headers=CORS_HEADERS)


@router.post("")
def capture_job(payload: CapturedJob, request: Request):
    settings = cfg()
    ext_id = _derive_external_id(payload)
    source_id = state.db.upsert_source(
        payload.source.strip() or "LinkedIn (Manual)",
        "manual",
        {"industry": payload.industry, "manual": True},
    )

    desc = payload.description_text.strip()
    posted = (parse_date(payload.posted_date) if payload.posted_date else None) or parse_posted_date(desc)
    closing = parse_deadline(desc)
    posting = JobPosting(
        external_id=ext_id,
        title=payload.title.strip(),
        url=payload.url.strip(),
        company=payload.company.strip() or "Unknown Employer",
        location=(payload.location or "").strip() or None,
        employment_type=(payload.employment_type or "").strip() or None,
        posted_date=posted,
        closing_date=closing,
        closing_date_source="regex" if closing else None,
        salary_text=(payload.salary_text or "").strip() or parse_salary(desc),
        description_text=desc,
        meta={"captured_manually": True},
    )

    allowed = (settings.get("location") or {}).get("allowed_places") or []
    filters_cfg = settings.get("filters") or {}
    excluded = exclusion_reason(
        posting,
        allowed,
        blocked_companies=filters_cfg.get("blocked_companies") or [],
        max_required_years=filters_cfg.get("max_required_years"),
        source_name=payload.source,
        exclude_french=bool(filters_cfg.get("exclude_french", False)),
    )
    prioritizer = Prioritizer.from_settings(settings)
    priority, _reason = prioritizer.classify(posting.title, posting.description_text)

    existing = state.db.get_job(source_id, ext_id)
    if existing:
        job_id = existing["id"]
        old_len = len(existing["description_text"] or "")
        # Update if description grew (e.g., user clicked "See more") or details were missing.
        if len(desc) >= old_len:
            state.db.update_job_detail(job_id, posting, excluded)
            status = "updated"
        else:
            status = "exists"
        state.db.mark_seen(job_id)
    else:
        job_id = state.db.insert_job(source_id, posting, excluded)
        status = "saved"

    state.db.conn.execute("UPDATE jobs SET priority = ? WHERE id = ?", (priority, job_id))
    state.db.conn.commit()
    state.db.finish_source_run(source_id, "ok", None)

    return JSONResponse(
        {
            "ok": True,
            "job_id": job_id,
            "external_id": ext_id,
            "status": status,
            "priority": priority,
            "excluded_reason": excluded,
            "detail_url": f"http://localhost:8000/job/{job_id}",
        },
        headers=CORS_HEADERS,
    )
