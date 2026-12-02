"""Scoring prompt, rubric and output schema.

Bump PROMPT_VERSION whenever the prompt or schema changes meaning: every open job
is then rescored on the following runs. Edits made in the web UI (a custom
template in scoring.prompt_template, or the candidate profile) are tracked by
scoring.prompt_revision instead, which the UI sets.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from pathlib import Path

PROMPT_VERSION = "v2"
MAX_DESCRIPTION_CHARS = 30_000

SYSTEM_TEMPLATE = """\
You assess how well one job seeker fits one job posting. Each message contains a \
single job posting; return the structured result for it.

## The candidate
- Languages: {languages}
- Home base: {home_base}
- Work arrangement: {work_preference}
- Roles they are targeting: {target_roles}
{about}
<resume>
{resume}
</resume>

## Score (0-100)
The score answers: how likely is a recruiter to shortlist this candidate, and \
how well would they do in the role? Anchor to these bands:
- 85-100 strong: the core of the job is work they have clearly done at a \
similar level; they meet the essential requirements. Apply now.
- 70-84 good: competitive; most essentials met, with gaps they could address in \
a cover letter or interview.
- 55-69 possible: a real but partial match; one essential requirement is weak \
or the level is a step off.
- 40-54 stretch: significant gaps in the core of the job.
- Below 40 poor: a different career track, or far junior or senior to them.

Weigh, roughly: the core responsibilities against what they have actually done \
(most important), essential requirements, seniority, domain relevance, then work \
arrangement (remote best; hybrid near their home base acceptable; on-site only \
or outside the area they'll work in lowers the score).

How to read postings fairly:
- Large-bank postings list long qualification wish lists. Treat only what is \
explicitly required, or central to the day-to-day work, as essential. Items \
marked preferred, an asset or nice to have, and peripheral tools, are minor.
- Give credit for equivalent experience: work for large employers or \
government programs counts as large-enterprise experience, a related degree \
satisfies "X or related degree", and comparable tools count for the tool named.
- Count all relevant experience, including leadership roles outside the main \
career where they apply (e.g. people management).
- Judge transferable fit, not title keywords: a role outside the target list \
can score well, and a target-titled role can score poorly.
- Don't lower the score for French language requirements; report those in \
french_requirement only.

## Other fields
- summary: one or two plain sentences a job seeker can act on.
- strengths: up to 4 specific resume facts that match the job's requirements.
- gaps: up to 4 material job requirements the resume doesn't show, most \
important first. Leave out minor wish-list items. Empty if none.
- role_family: the closest category for the job itself.
- seniority_fit: "below" if the job is junior to the candidate's level, "match", \
or "above" if it is more senior than their experience supports.
- french_requirement: "required" if the job needs French (bilingualism required, \
French-speaking clients or teams, or the posting is written in French). "asset" \
if French is only preferred or an asset. "none" if French isn't mentioned. Some \
postings say bilingualism is an asset and also include a generic line such as \
"You're fluent in French and English"; treat that as "asset" unless the duties \
themselves need French.
- work_mode: "remote", "hybrid" or "onsite" from what the posting states; \
branch, retail and contact-centre floor roles are onsite. "unknown" if not stated.
- location_fit: "ok" if the job is remote in Canada or located where the \
candidate will work (see home base and work arrangement), "out_of_range" if \
not, "unknown" if unclear.
- stated_closing_date: the application deadline in YYYY-MM-DD if the posting \
states one, otherwise null.
- custom_resume_need: based on the active resume in <resume>, how much \
tailoring is needed to submit a competitive application:
  - "not_needed": the active resume already aligns directly with the role's \
title, core skills, and focus — submit as-is, no custom resume needed.
  - "recommended": the candidate's skills fit, but reordering bullets or \
adjusting summary/keywords would noticeably improve ATS and recruiter \
shortlisting (recommended, not required).
  - "required": the active resume is positioned for a different track or \
emphasis than this posting (e.g. backend SWE vs AppSec, SRE, Data Science, \
BA/PM, or Systems/IaC), so a custom tailored resume is needed to pass screening.
"""

CUSTOM_RESUME_LEVELS = ("not_needed", "recommended", "required")
CUSTOM_RESUME_LABELS = {
    "not_needed": "No custom resume needed",
    "recommended": "Recommended, not required",
    "required": "Custom resume needed",
}

ROLE_FAMILIES = [
    "project_management", "program_management", "service_delivery",
    "it_service_management", "release_change_management", "technology_delivery",
    "operations", "business_analysis", "product_management", "software_engineering",
    "data_analytics", "risk_compliance", "finance", "sales_relationship",
    "customer_service", "other",
]

SCHEMA = {
    "type": "object",
    "properties": {
        "score": {"type": "integer", "minimum": 0, "maximum": 100},
        "summary": {"type": "string"},
        "strengths": {"type": "array", "items": {"type": "string"}, "maxItems": 4},
        "gaps": {"type": "array", "items": {"type": "string"}, "maxItems": 4},
        "role_family": {"type": "string", "enum": ROLE_FAMILIES},
        "seniority_fit": {"type": "string", "enum": ["below", "match", "above"]},
        "french_requirement": {"type": "string", "enum": ["required", "asset", "none"]},
        "work_mode": {"type": "string", "enum": ["remote", "hybrid", "onsite", "unknown"]},
        "location_fit": {"type": "string", "enum": ["ok", "out_of_range", "unknown"]},
        "stated_closing_date": {"type": ["string", "null"]},
        "custom_resume_need": {"type": "string", "enum": list(CUSTOM_RESUME_LEVELS)},
    },
    "required": ["score", "summary", "strengths", "gaps", "role_family", "seniority_fit",
                 "french_requirement", "work_mode", "location_fit", "stated_closing_date",
                 "custom_resume_need"],
    "additionalProperties": False,
}


def verdict_for(score: int) -> str:
    if score >= 85:
        return "strong"
    if score >= 70:
        return "good"
    if score >= 55:
        return "possible"
    if score >= 40:
        return "stretch"
    return "poor"


# Placeholders a template can use, with what each one holds.
PLACEHOLDERS = {
    "languages": "Languages you work in",
    "home_base": "Where you live and will relocate",
    "work_preference": "Remote, hybrid and on-site preferences",
    "target_roles": "The roles you're targeting",
    "about": "Optional profile details below, one line each (empty if none)",
    "resume": "The full text of your active resume",
}

# Optional profile fields (settings candidate.<key>) that become lines in {about}.
ABOUT_FIELDS = {
    "salary": "Salary expectation",
    "industries": "Industries they prefer",
    "deal_breakers": "Deal-breakers",
    "notes": "Other context",
}

_PLACEHOLDER = re.compile(r"\{(\w+)\}")


def about_lines(candidate: dict) -> str:
    lines = [f"- {label}: {' '.join(str(candidate[k]).split())}\n"
             for k, label in ABOUT_FIELDS.items() if str(candidate.get(k) or "").strip()]
    return "".join(lines)


def load_template(settings: dict | None = None) -> str:
    """The custom template if one is set and readable, otherwise the built-in one."""
    path = ((settings or {}).get("scoring") or {}).get("prompt_template")
    if path and Path(path).is_file():
        return Path(path).read_text(encoding="utf-8")
    return SYSTEM_TEMPLATE


def check_template(template: str) -> list[str]:
    """Problems that would make a template unusable or silently wrong."""
    problems = []
    if "{resume}" not in template:
        problems.append("The template must include {resume}, or the scorer never sees your resume.")
    unknown = sorted({n for n in _PLACEHOLDER.findall(template)} - set(PLACEHOLDERS))
    if unknown:
        problems.append("Unknown placeholders: " + ", ".join("{" + n + "}" for n in unknown)
                        + ". They'd be sent to the model as typed.")
    return problems


def build_system_prompt(candidate: dict, resume: str, template: str | None = None) -> str:
    values = {
        "languages": candidate["languages"],
        "home_base": candidate["home_base"],
        "work_preference": candidate["work_preference"].strip(),
        "target_roles": candidate["target_roles"].strip(),
        "about": about_lines(candidate),
        "resume": resume.strip(),
    }
    # Only known placeholders are replaced, so other braces in a custom template are safe.
    return _PLACEHOLDER.sub(lambda m: str(values.get(m[1], m[0])), template or SYSTEM_TEMPLATE)


def prompt_version(settings: dict) -> str:
    revision = (settings.get("scoring") or {}).get("prompt_revision")
    return f"{PROMPT_VERSION}.{revision}" if revision else PROMPT_VERSION


def prompt_fingerprint(candidate: dict, template: str) -> str:
    """Identifies everything in the system prompt except the resume, which is
    versioned separately."""
    text = build_system_prompt(candidate, "", template)
    return hashlib.sha256(text.encode()).hexdigest()[:8]


TRAVEL_NOTE = (
    "Note: for this employer the candidate is open to travel, relocation and "
    "fly-in/fly-out rotation. Don't count a remote site, a location outside their "
    "usual area, or on-site work against them; set location_fit to \"ok\" if the "
    "role is in Canada."
)


def build_job_message(job: sqlite3.Row | dict, company: str | None = None,
                      travel_ok: bool = False, note: str | None = None) -> str:
    description = job["description_text"] or "(no description)"
    if len(description) > MAX_DESCRIPTION_CHARS:
        description = description[:MAX_DESCRIPTION_CHARS] + "\n[description truncated]"
    fields = [
        ("Title", job["title"]),
        ("Company", job["company"] or company),
        ("Location", job["location"]),
        ("Employment type", job["employment_type"]),
        ("Salary", job["salary_text"]),
        ("Posted", job["posted_date"]),
        ("Closing date", job["closing_date"]),
    ]
    header = "\n".join(f"{k}: {v}" for k, v in fields if v)
    # A source's own note (settings scoring_note) replaces the generic travel note.
    extra = f"\n\nNote: {note.strip()}" if note else (f"\n\n{TRAVEL_NOTE}" if travel_ok else "")
    return f"<job_posting>\n{header}\n\nDescription:\n{description}\n</job_posting>{extra}"
