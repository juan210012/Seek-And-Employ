"""Profile (resume, about you), scoring prompt and settings pages."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

from fastapi import APIRouter, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from ruamel.yaml.scalarstring import DoubleQuotedScalarString

from ..db import now_iso, resume_hash
from ..scoring.claude_cli import UsageLimitError
from ..scoring.gemini import GeminiError
from ..scoring.prompt import (ABOUT_FIELDS, PLACEHOLDERS, SCHEMA, SYSTEM_TEMPLATE, about_lines,
                              build_job_message, check_template, load_template,
                              prompt_fingerprint, prompt_version)
from ..scoring.resume import RESUME_TYPES, resume_text
from ..scoring.resume_analyzer import analyze_resume
from ..scoring.scorer import DEFAULT_ROUTING, is_primary_lane, keep_scores_before, make_backend
from ..settings_store import SettingsError
from . import state
from .state import cfg, templates

router = APIRouter()

TEMPLATE_FILE = "scoring_prompt.md"
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
LOCAL_SECONDS_PER_JOB = 9   # rough estimate for local Ollama models

NOTICES = {
    "profile": "Profile saved.",
    "profile_unchanged": "Profile saved. Nothing the scorer reads changed, so scores stay as they are.",
    "resume": "Resume updated. It's used from the next scoring run.",
    "same_resume": "That file has the same text as your current resume, so nothing changed.",
    "discarded": "Upload discarded.",
    "prompt": "Scoring prompt saved. It's used from the next scoring run.",
    "prompt_reset": "Scoring prompt reset to the built-in default.",
    "prompt_unchanged": "No changes to save.",
    "settings": "Settings saved. They take effect on the next run.",
}
ERRORS = {
    "type": "Upload a .docx, .pdf, .txt or .md file.",
    "size": "That file is over 10 MB.",
    "unreadable": "Couldn't read any text from that file.",
    "empty": "Found almost no text in that file. If it's a scanned PDF, upload the Word version instead.",
}

# Profile fields: settings candidate.<key>. in_prompt marks what the scorer reads.
PROFILE_FIELDS = [
    {"key": "name", "label": "Your name", "kind": "text", "in_prompt": False,
     "help": "Used to greet you. Not sent to the scorer."},
    {"key": "languages", "label": "Languages", "kind": "text", "in_prompt": True, "required": True,
     "help": "Say clearly what you can't do, e.g. \"English only. Does not speak French.\""},
    {"key": "home_base", "label": "Where you live", "kind": "text", "in_prompt": True,
     "required": True, "help": "Include where you'd relocate, if anywhere."},
    {"key": "work_preference", "label": "Work arrangement", "kind": "textarea", "in_prompt": True,
     "required": True, "help": "Remote, hybrid and on-site: what's fine and what isn't."},
    {"key": "target_roles", "label": "Roles you're targeting", "kind": "textarea",
     "in_prompt": True, "required": True},
]
EXTRA_FIELDS = [
    {"key": "salary", "label": ABOUT_FIELDS["salary"], "kind": "text", "in_prompt": True,
     "placeholder": "e.g. $110,000+ base"},
    {"key": "industries", "label": ABOUT_FIELDS["industries"], "kind": "text", "in_prompt": True,
     "placeholder": "e.g. Government, defence, banking"},
    {"key": "deal_breakers", "label": ABOUT_FIELDS["deal_breakers"], "kind": "textarea",
     "in_prompt": True, "placeholder": "e.g. Commission-based pay, 24/7 on-call"},
    {"key": "notes", "label": "Anything else the scorer should know", "kind": "textarea",
     "in_prompt": True,
     "placeholder": "e.g. Eligible for a security clearance. Open to fly-in/fly-out work."},
]

LANES = [("primary", "Primary AI"), ("local", "Local model")]
SETTINGS_PAGES = {
    "general": [
        {"title": "Scoring engine",
         "desc": "Which model scores which jobs. Each job gets a priority from the keywords on the "
                 "Priority keywords tab.",
         "fields": [
             {"key": "scoring.backend", "label": "Primary AI backend", "kind": "select",
              "options": [("gemini", "Gemini API (recommended)"),
                          ("claude_cli", "Claude Code CLI")]},
             {"key": "scoring.model", "label": "Primary AI model", "kind": "select",
              "options": [("gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite (fastest, recommended)"),
                          ("gemini-3.5-flash", "Gemini 3.5 Flash (balanced)"),
                          ("gemini-2.5-flash", "Gemini 2.5 Flash"),
                          ("gemini-2.5-pro", "Gemini 2.5 Pro (most thorough)"),
                          ("sonnet", "Claude Sonnet"),
                          ("opus", "Claude Opus"),
                          ("haiku", "Claude Haiku")]},
             {"key": "scoring.priorities", "label": "Score these priority levels", "kind": "checks",
              "options": [("high", "High"), ("medium", "Medium"), ("low", "Low")]},
             {"key": "scoring.routing.high", "label": "High priority jobs go to", "kind": "select", "options": LANES},
             {"key": "scoring.routing.medium", "label": "Medium priority jobs go to", "kind": "select", "options": LANES},
             {"key": "scoring.routing.low", "label": "Low priority jobs go to", "kind": "select", "options": LANES},
             {"key": "scoring.max_per_run", "label": "Jobs scored per run, per model", "kind": "int", "min": 1},
             {"key": "scoring.concurrency", "label": "Concurrent scoring requests", "kind": "int", "min": 1, "max": 10},
             {"key": "scoring.local.model", "label": "Local model (Ollama)", "kind": "text",
              "help": "If you change this, rerun tools/eval_local.py to recalibrate its scores."},
         ]},
        {"title": "Apply-next ranking",
         "desc": "Orders good-fit jobs you haven't applied to by how worthwhile applying now is. "
                 "Each signal adds points; the total is capped at 100. Changing these never "
                 "rescores anything.",
         "fields": [
             {"key": "apply_ranking.min_fit", "label": "Smallest fit score to rank", "kind": "int", "min": 0, "max": 100, "help": "Jobs below this aren't ranked."},
             {"key": "apply_ranking.fit", "label": "Points for a perfect fit", "kind": "int", "min": 0, "help": "Fit is scaled to this: a fit of 70 earns 70% of it."},
             {"key": "apply_ranking.posted_2_days", "label": "Posted in the last 2 days", "kind": "int", "min": 0},
             {"key": "apply_ranking.posted_7_days", "label": "Posted in the last week", "kind": "int", "min": 0},
             {"key": "apply_ranking.posted_14_days", "label": "Posted in the last 2 weeks", "kind": "int", "min": 0},
             {"key": "apply_ranking.reposted", "label": "Re-posted after its deadline", "kind": "int", "min": 0, "help": "Often means the role wasn't filled."},
             {"key": "apply_ranking.back_online", "label": "Back online after vanishing", "kind": "int", "min": 0},
             {"key": "apply_ranking.closes_3_days", "label": "Deadline within 3 days", "kind": "int", "min": 0},
             {"key": "apply_ranking.closes_7_days", "label": "Deadline within a week", "kind": "int", "min": 0},
             {"key": "apply_ranking.closes_14_days", "label": "Deadline within 2 weeks", "kind": "int", "min": 0},
             {"key": "apply_ranking.remote", "label": "Remote", "kind": "int", "min": 0},
             {"key": "apply_ranking.hybrid", "label": "Hybrid", "kind": "int", "min": 0},
         ]},
        {"title": "Your area",
         "desc": "Jobs located only outside these places, with no sign of remote work, are excluded "
                 "before scoring. Applies to jobs found from now on.",
         "fields": [
             {"key": "location.allowed_places", "label": "Places", "kind": "list",
              "help": "One per line. Matching ignores case and accents."},
         ]},
        {"title": "Job filters & company blacklist",
         "desc": "Hide stale postings, automatically disqualify overly senior year requirements, "
                 "and block companies you don't want on your screen.",
         "fields": [
             {"key": "filters.blocked_companies", "label": "Blacklisted companies", "kind": "list",
              "help": "One per line (e.g. accenture, amazon). Matches employer name or source, case-insensitive. Takes effect immediately in the UI."},
             {"key": "filters.max_required_years", "label": "Max required years of experience", "kind": "int",
              "min": 0, "max": 25, "optional": True,
              "help": "Postings explicitly requiring more than this many years (e.g. 8+ or 10+ when set to 7) are automatically excluded. Leave empty or 0 to disable."},
             {"key": "filters.max_age_days", "label": "Default max posting age (days)", "kind": "int",
              "min": 0, "max": 365, "optional": True,
              "help": "Hide postings older than this many days by default in Discover & Dashboard (empty or 0 = show any age)."},
         ]},
        {"title": "Dashboard",
         "fields": [
             {"key": "tracking.daily_goal", "label": "Daily application goal", "kind": "int",
              "min": 1, "optional": True, "help": "Leave empty to hide the goal."},
         ]},
        {"title": "Scraping and link checks",
         "fields": [
             {"key": "scraping.request_delay_seconds", "label": "Pause between requests (seconds)",
              "kind": "float", "min": 0},
             {"key": "scraping.min_listing_ratio", "label": "Smallest listing still trusted",
              "kind": "float", "min": 0, "max": 1,
              "help": "As a share of the last run's count. A smaller listing delists nothing."},
             {"key": "link_check.recheck_days", "label": "Recheck each link every (days)", "kind": "int", "min": 1},
             {"key": "link_check.max_per_run", "label": "Link checks per run", "kind": "int", "min": 0},
             {"key": "link_check.dead_strikes_to_close", "label": "Failed checks before closing a job",
              "kind": "int", "min": 1},
         ]},
    ],
    "keywords": [
        {"title": "Priority keywords",
         "desc": "Decide the order jobs are scored in and which model scores them. Changes apply to "
                 "jobs that haven't been scored yet, on the next run. A trailing * matches word "
                 "stems (pharmac* matches pharmacist).",
         "fields": [
             {"key": "priority.title_high", "label": "Target titles: high priority", "kind": "list",
              "help": "One match in the job title makes it high priority."},
             {"key": "priority.title_medium", "label": "Related titles: medium priority", "kind": "list",
              "help": "Medium on their own, high with enough resume keywords in the posting."},
             {"key": "priority.title_low", "label": "Other career tracks: always low", "kind": "list"},
             {"key": "priority.resume_keywords", "label": "Skills from your resume", "kind": "list",
              "help": "Counted in the job description."},
             {"key": "priority.medium_keyword_hits", "label": "Resume keywords for at least medium",
              "kind": "int", "min": 1},
             {"key": "priority.high_keyword_hits", "label": "Resume keywords to lift a related title to high",
              "kind": "int", "min": 1},
         ]},
    ],
}
SETTINGS_TABS = [("general", "General", "/settings"), ("prompt", "Scoring prompt", "/settings/prompt"),
                 ("keywords", "Priority keywords", "/settings/keywords"),
                 ("cover", "Cover letter", "/settings/cover-letter"),
                 ("advanced", "Advanced", "/settings/advanced")]


def lookup(data: dict, dotted: str):
    for part in dotted.split("."):
        if not isinstance(data, dict):
            return None
        data = data.get(part)
    return data


def lines(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        line = line.strip()
        if line and line not in out:
            out.append(line)
    return out


# --- rescoring --------------------------------------------------------------

def rescore_workload() -> dict:
    """How much scoring a full rescore of open jobs would queue, by model."""
    scoring = cfg()["scoring"]
    levels = scoring.get("priorities") or ["high", "medium", "low"]
    routing = {**DEFAULT_ROUTING, **(scoring.get("routing") or {})}
    work = {"primary": 0, "local": 0, "skipped": 0}
    for level, n in state.db.conn.execute(
            """SELECT COALESCE(priority, 'low'), COUNT(*) FROM jobs
               WHERE status = 'open' AND excluded_reason IS NULL GROUP BY 1"""):
        if level not in levels:
            work["skipped"] += n
        else:
            lane = routing.get(level, "primary")
            bucket = "primary" if is_primary_lane(lane) else "local"
            work[bucket] += n
    work["local_hours"] = max(1, round(work["local"] * LOCAL_SECONDS_PER_JOB / 3600))
    return work


def scope_changes(scope: str) -> dict:
    """'new' keeps every existing score; 'rescore' queues every open job again."""
    if scope == "rescore":
        return {"scoring.keep_scores_before": None}
    return {"scoring.keep_scores_before": DoubleQuotedScalarString(now_iso())}


def active_resume() -> dict | None:
    row = state.db.conn.execute(
        "SELECT * FROM resumes WHERE is_active = 1 ORDER BY id DESC LIMIT 1").fetchone()
    return dict(row) if row else None


def resume_dir() -> Path:
    return state.store.root / "resumes"


def settings_path(path: Path) -> str:
    """Path as written in settings.yaml: relative POSIX path when inside its folder."""
    try:
        return path.resolve().relative_to(state.store.root).as_posix()
    except ValueError:
        return str(path.resolve())


def make_analyzer(settings: dict):
    """Creates the configured primary AI backend for resume analysis. Tests replace this."""
    return make_backend(settings.get("scoring") or {})


# --- profile ----------------------------------------------------------------

@router.get("/profile", response_class=HTMLResponse)
def profile(request: Request, saved: str = "", error: str = ""):
    resume = active_resume()
    history = [
        dict(r) | {"exists": Path(r["file_path"]).is_file(), "file_name": Path(r["file_path"]).name}
        for r in state.db.conn.execute(
            "SELECT id, label, file_path, created_at, is_active, length(text) AS chars, text "
            "FROM resumes ORDER BY created_at DESC")
    ]
    return templates.TemplateResponse(request, "profile.html", {
        "nav": "profile", "candidate": cfg()["candidate"], "fields": PROFILE_FIELDS,
        "extra_fields": EXTRA_FIELDS, "resume": resume, "history": history,
        "resume_file": Path(cfg()["resume"]["path"]).name, "work": rescore_workload(),
        "notice": NOTICES.get(saved), "error": ERRORS.get(error), "accept": ",".join(RESUME_TYPES),
    })


@router.post("/profile/resume/analyze")
def analyze_active_resume():
    """Analyzes the active resume with the configured primary AI model (Gemini by default)."""
    resume = active_resume()
    if not resume:
        return JSONResponse({"error": "Upload a resume first before running analysis."}, status_code=400)
    settings = cfg()
    try:
        backend = make_analyzer(settings)
        report = analyze_resume(resume["text"], backend, candidate=settings.get("candidate"))
    except UsageLimitError:
        return JSONResponse({"error": "Your AI rate/usage limit has been reached. Try again shortly."}, status_code=429)
    except (FileNotFoundError, GeminiError) as e:
        return JSONResponse({"error": str(e)}, status_code=500)
    except Exception as e:
        return JSONResponse({"error": f"Resume analysis failed: {str(e)[:300]}"}, status_code=502)
    return JSONResponse(report | {"model": getattr(backend, "name", settings["scoring"].get("model"))})


@router.post("/profile")
async def save_profile(request: Request):
    form = await request.form()
    candidate = cfg()["candidate"]
    template = load_template(cfg())
    before = prompt_fingerprint(candidate, template)
    updated, changes = dict(candidate), {}
    for field in PROFILE_FIELDS + EXTRA_FIELDS:
        value = " ".join(str(form.get(field["key"], "")).split())
        if field.get("required") and not value:
            continue  # keep the old value rather than blank a field the prompt needs
        updated[field["key"]] = value or None
        changes[f"candidate.{field['key']}"] = value or None
    after = prompt_fingerprint(updated, template)
    if after != before:
        changes["scoring.prompt_revision"] = after
        changes.update(scope_changes(str(form.get("scope", "new"))))
    state.store.update(changes)
    return RedirectResponse("/profile?saved=" + ("profile" if after != before else "profile_unchanged"),
                            status_code=303)


# --- resume -----------------------------------------------------------------

@router.post("/profile/resume")
async def upload_resume(file: UploadFile):
    name = Path(file.filename or "").name
    suffix = Path(name).suffix.lower()
    if suffix not in RESUME_TYPES:
        return RedirectResponse("/profile?error=type", status_code=303)
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        return RedirectResponse("/profile?error=size", status_code=303)
    folder = resume_dir()
    folder.mkdir(exist_ok=True)
    stem = re.sub(r"[^\w.\- ]+", "", Path(name).stem).strip() or "resume"
    dest = folder / f"{date.today().isoformat()}-{stem}{suffix}"
    n = 2
    while dest.exists():
        dest = folder / f"{date.today().isoformat()}-{stem}-{n}{suffix}"
        n += 1
    dest.write_bytes(data)
    try:
        text = resume_text(str(dest))
    except Exception:
        dest.unlink()
        return RedirectResponse("/profile?error=unreadable", status_code=303)
    if len(text.split()) < 50:
        dest.unlink()
        return RedirectResponse("/profile?error=empty", status_code=303)
    current = active_resume()
    if current and current["text_hash"] == resume_hash(text):
        dest.unlink()
        return RedirectResponse("/profile?saved=same_resume", status_code=303)
    return RedirectResponse(f"/profile/resume/review?file={dest.name}", status_code=303)


def candidate_resume(file: str = "", resume_id: int | None = None) -> tuple[Path, str, bool]:
    """(path, text, is_new_upload) for a pending upload or an earlier version."""
    if file:
        path = (resume_dir() / Path(file).name).resolve()
        if path.parent != resume_dir().resolve() or not path.is_file():
            raise HTTPException(404, "That upload is gone. Upload the file again.")
        return path, resume_text(str(path)), True
    row = state.db.conn.execute("SELECT file_path, text FROM resumes WHERE id = ?",
                                (resume_id,)).fetchone()
    if not row or not Path(row["file_path"]).is_file():
        raise HTTPException(404, "That resume file no longer exists.")
    return Path(row["file_path"]), resume_text(row["file_path"]), False


@router.get("/profile/resume/review", response_class=HTMLResponse)
def review_resume(request: Request, file: str = "", resume_id: int | None = None):
    path, text, is_new = candidate_resume(file, resume_id)
    current = active_resume()
    return templates.TemplateResponse(request, "resume_review.html", {
        "nav": "profile", "path": path, "text": text, "words": len(text.split()),
        "current": current, "current_words": len((current or {}).get("text", "").split()),
        "file": file, "resume_id": resume_id, "is_new": is_new, "work": rescore_workload(),
    })


@router.post("/profile/resume/use")
def use_resume(file: str = Form(""), resume_id: int | None = Form(None), scope: str = Form("new")):
    path, text, _ = candidate_resume(file, resume_id)
    label = cfg()["resume"].get("label", "main")
    state.db.upsert_resume(label, str(path), text)
    state.store.update({"resume.path": settings_path(path), **scope_changes(scope)})
    return RedirectResponse("/profile?saved=resume", status_code=303)


@router.post("/profile/resume/discard")
def discard_resume(file: str = Form(...)):
    path = (resume_dir() / Path(file).name).resolve()
    if path.parent == resume_dir().resolve() and path.is_file() \
            and path != Path(cfg()["resume"]["path"]).resolve():
        path.unlink()
    return RedirectResponse("/profile?saved=discarded", status_code=303)


# --- scoring prompt ---------------------------------------------------------

def example_job() -> str:
    row = state.db.conn.execute(
        """SELECT j.*, src.name AS source_name FROM jobs j JOIN sources src ON src.id = j.source_id
           WHERE j.status = 'open' AND j.priority = 'high' AND j.description_text IS NOT NULL
           ORDER BY j.first_seen_at DESC LIMIT 1""").fetchone()
    if not row:
        return "(No open jobs yet.)"
    return build_job_message(row, company=row["source_name"])


def prompt_page(request: Request, template: str, errors: list[str] | None = None,
                notice: str | None = None, status: int = 200):
    settings = cfg()
    resume = active_resume()
    candidate = settings["candidate"]
    values = {
        "languages": candidate.get("languages", ""), "home_base": candidate.get("home_base", ""),
        "work_preference": (candidate.get("work_preference") or "").strip(),
        "target_roles": (candidate.get("target_roles") or "").strip(),
        "about": about_lines(candidate), "resume": (resume or {}).get("text", "").strip(),
    }
    custom_path = settings["scoring"].get("prompt_template")
    fields = [(name, spec.get("enum") or [spec.get("type")]) for name, spec in SCHEMA["properties"].items()]
    return templates.TemplateResponse(request, "prompt.html", {
        "nav": "settings", "tab": "prompt", "tabs": SETTINGS_TABS, "template": template,
        "is_custom": bool(custom_path and Path(custom_path).is_file()),
        "version": prompt_version(settings), "placeholders": PLACEHOLDERS,
        "values_json": json.dumps(values).replace("</", "<\\/"), "example_job": example_job(), "schema_fields": fields,
        "errors": errors or [], "notice": notice, "work": rescore_workload(),
        "kept_since": keep_scores_before(settings),
    }, status_code=status)


@router.get("/settings/prompt", response_class=HTMLResponse)
def prompt_editor(request: Request, saved: str = ""):
    return prompt_page(request, load_template(cfg()), notice=NOTICES.get(saved))


@router.post("/settings/prompt", response_class=HTMLResponse)
def save_prompt(request: Request, action: str = Form("save"), template: str = Form(""),
                scope: str = Form("new")):
    candidate = cfg()["candidate"]
    before = prompt_fingerprint(candidate, load_template(cfg()))
    if action == "reset":
        new_template, changes = SYSTEM_TEMPLATE, {"scoring.prompt_template": None}
    else:
        new_template = template.replace("\r\n", "\n")
        problems = check_template(new_template)
        if problems:
            return prompt_page(request, new_template, errors=problems, status=400)
        (state.store.root / TEMPLATE_FILE).write_text(new_template, encoding="utf-8")
        changes = {"scoring.prompt_template": TEMPLATE_FILE}
    after = prompt_fingerprint(candidate, new_template)
    if after != before:
        changes["scoring.prompt_revision"] = after
        changes.update(scope_changes(scope))
    state.store.update(changes)
    if action == "reset":
        (state.store.root / TEMPLATE_FILE).unlink(missing_ok=True)
    code = "prompt_reset" if action == "reset" else "prompt" if after != before else "prompt_unchanged"
    return RedirectResponse(f"/settings/prompt?saved={code}", status_code=303)


# --- settings ---------------------------------------------------------------

def parse_field(field: dict, form) -> object:
    """The form's value for a field, typed. Raises ValueError with a message."""
    raw = form.get(field["key"], "")
    kind = field["kind"]
    if kind == "checks":
        picked = [v for v, _ in field["options"] if v in form.getlist(field["key"])]
        if not picked:
            raise ValueError("Pick at least one.")
        return picked
    if kind == "list":
        return lines(str(raw))
    raw = str(raw).strip()
    if kind == "select":
        if raw not in [v for v, _ in field["options"]]:
            raise ValueError("Pick one of the options.")
        return raw
    if kind == "text":
        if not raw:
            raise ValueError("Required.")
        return raw
    if not raw and field.get("optional"):
        return None
    try:
        value = int(raw) if kind == "int" else float(raw)
    except ValueError:
        raise ValueError("Enter a whole number." if kind == "int" else "Enter a number.") from None
    if "min" in field and value < field["min"]:
        raise ValueError(f"Must be at least {field['min']}.")
    if "max" in field and value > field["max"]:
        raise ValueError(f"Must be at most {field['max']}.")
    return value


def settings_page(request: Request, tab: str, values: dict | None = None,
                  errors: dict | None = None, notice: str | None = None, status: int = 200):
    sections = SETTINGS_PAGES[tab]
    if values is None:
        values = {f["key"]: lookup(cfg(), f["key"]) for s in sections for f in s["fields"]}
        for key in ("scoring.routing.high", "scoring.routing.medium", "scoring.routing.low"):
            if key in values and values[key] in ("gemini", "claude"):
                values[key] = "primary"
    return templates.TemplateResponse(request, "settings.html", {
        "nav": "settings", "tab": tab, "tabs": SETTINGS_TABS, "sections": sections,
        "values": values, "errors": errors or {}, "notice": notice,
    }, status_code=status)


def settings_form(tab: str):
    async def save(request: Request):
        form = await request.form()
        values, errors, changes = {}, {}, {}
        for section in SETTINGS_PAGES[tab]:
            for field in section["fields"]:
                try:
                    values[field["key"]] = changes[field["key"]] = parse_field(field, form)
                except ValueError as e:
                    errors[field["key"]] = str(e)
                    values[field["key"]] = form.get(field["key"], "")
        if errors:
            return settings_page(request, tab, values, errors, status=400)
        state.store.update(changes)
        return RedirectResponse(f"{request.url.path}?saved=settings", status_code=303)
    return save


@router.get("/settings", response_class=HTMLResponse)
def settings_general(request: Request, saved: str = ""):
    return settings_page(request, "general", notice=NOTICES.get(saved))


@router.get("/settings/keywords", response_class=HTMLResponse)
def settings_keywords(request: Request, saved: str = ""):
    return settings_page(request, "keywords", notice=NOTICES.get(saved))


router.add_api_route("/settings", settings_form("general"), methods=["POST"])
router.add_api_route("/settings/keywords", settings_form("keywords"), methods=["POST"])


@router.post("/settings/block-company")
def block_company(company: str = Form(...), back: str = Form("/jobs")):
    name = company.strip()
    if name:
        current = list((cfg().get("filters") or {}).get("blocked_companies") or [])
        if not any(c.strip().lower() == name.lower() for c in current):
            current.append(name.lower())
            state.store.update({"filters.blocked_companies": current})
    dest = back if back.startswith("/") and not back.startswith("//") else "/jobs"
    return RedirectResponse(dest, status_code=303)


@router.get("/settings/advanced", response_class=HTMLResponse)
def settings_advanced(request: Request, saved: str = ""):
    return templates.TemplateResponse(request, "settings_advanced.html", {
        "nav": "settings", "tab": "advanced", "tabs": SETTINGS_TABS, "text": state.store.raw(),
        "path": state.store.path, "notice": NOTICES.get(saved), "error": None})


@router.post("/settings/advanced", response_class=HTMLResponse)
def save_advanced(request: Request, text: str = Form(...)):
    text = text.replace("\r\n", "\n")
    try:
        state.store.write_raw(text)
    except SettingsError as e:
        return templates.TemplateResponse(request, "settings_advanced.html", {
            "nav": "settings", "tab": "advanced", "tabs": SETTINGS_TABS, "text": text,
            "path": state.store.path, "notice": None, "error": str(e)}, status_code=400)
    return RedirectResponse("/settings/advanced?saved=settings", status_code=303)
