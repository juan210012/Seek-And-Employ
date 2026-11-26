"""AI-powered resume analysis (overall or tailored against a specific job posting)."""

from __future__ import annotations

import json

from .prompt import about_lines, build_job_message

ANALYSIS_SCHEMA = {
    "type": "object",
    "properties": {
        "overall_score": {"type": "integer", "minimum": 0, "maximum": 100},
        "summary": {"type": "string"},
        "strengths": {"type": "array", "items": {"type": "string"}, "maxItems": 5},
        "improvements": {"type": "array", "items": {"type": "string"}, "maxItems": 6},
        "missing_keywords": {"type": "array", "items": {"type": "string"}, "maxItems": 10},
        "bullet_rewrites": {
            "type": "array",
            "maxItems": 5,
            "items": {
                "type": "object",
                "properties": {
                    "original": {"type": "string"},
                    "improved": {"type": "string"},
                    "rationale": {"type": "string"},
                },
                "required": ["original", "improved", "rationale"],
                "additionalProperties": False,
            },
        },
    },
    "required": [
        "overall_score",
        "summary",
        "strengths",
        "improvements",
        "missing_keywords",
        "bullet_rewrites",
    ],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """\
You are an expert technical recruiter and resume coach analyzing a candidate's resume.
Give honest, specific, evidence-based feedback strictly grounded in the provided resume text.

Rules:
- Never fabricate employers, metrics, dates, certifications, or skills the candidate doesn't have.
- When rewriting bullets, keep every claim truthful to the original bullet while sharpening action verbs, clarity, scope, and impact (use placeholders like [X%] only when prompting the candidate to add a real metric).
- Focus on high-impact changes: clarity, ATS keyword alignment, quantified outcomes, and conciseness.
- Return valid JSON matching the required schema.
"""


def build_analysis_message(resume_text: str, candidate: dict | None = None,
                           job=None, company: str | None = None) -> str:
    candidate = candidate or {}
    parts = []
    if candidate.get("target_roles"):
        parts.append(f"Target roles: {str(candidate['target_roles']).strip()}")
    if candidate.get("home_base"):
        parts.append(f"Location / home base: {str(candidate['home_base']).strip()}")
    if candidate.get("work_preference"):
        parts.append(f"Work preference: {str(candidate['work_preference']).strip()}")
    extra = about_lines(candidate).strip()
    if extra:
        parts.append(extra)
    context = "\n".join(parts)
    msg = ""
    if context:
        msg += f"<candidate_context>\n{context}\n</candidate_context>\n\n"
    msg += f"<resume>\n{resume_text.strip()}\n</resume>\n\n"
    if job is not None:
        msg += (
            f"{build_job_message(job, company=company)}\n\n"
            "Analyze how well this resume positions the candidate for this specific job posting, "
            "highlighting ATS keyword gaps and targeted bullet rewrites."
        )
    else:
        msg += (
            "Analyze this resume for the candidate's target roles, identifying strengths, "
            "structural/content weaknesses, missing ATS keywords, and up to 5 high-impact bullet rewrites."
        )
    return msg


def analyze_resume(resume_text: str, backend, candidate: dict | None = None,
                   job=None, company: str | None = None) -> dict:
    """Runs structured resume analysis using any backend implementing `score`."""
    message = build_analysis_message(resume_text, candidate=candidate, job=job, company=company)
    raw = backend.score(SYSTEM_PROMPT, message, ANALYSIS_SCHEMA)
    if isinstance(raw, str):
        raw = json.loads(raw)
    return {
        "overall_score": max(0, min(100, int(raw["overall_score"]))),
        "summary": str(raw.get("summary") or "").strip(),
        "strengths": list(raw.get("strengths") or [])[:5],
        "improvements": list(raw.get("improvements") or [])[:6],
        "missing_keywords": list(raw.get("missing_keywords") or [])[:10],
        "bullet_rewrites": list(raw.get("bullet_rewrites") or [])[:5],
    }
