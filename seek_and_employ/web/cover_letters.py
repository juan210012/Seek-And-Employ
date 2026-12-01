"""Cover letters: the sample letter in settings, and per-job letters written by AI."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from fastapi import APIRouter, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from .. import cover_letter as cl
from ..db import now_iso
from ..scoring.claude_cli import ClaudeCLIBackend, UsageLimitError
from ..scoring.gemini import GeminiBackend, GeminiError
from ..scoring.resume import RESUME_TYPES, resume_text
from . import state
from .account import MAX_UPLOAD_BYTES, SETTINGS_TABS, active_resume, settings_path
from .state import cfg, templates

router = APIRouter()

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MODELS = [
    ("gemini-2.5-flash", "Gemini 2.5 Flash (recommended, fast)"),
    ("gemini-2.5-pro", "Gemini 2.5 Pro (most thorough Gemini)"),
    ("gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite (fastest, lowest cost)"),
    ("gemini-3.5-flash", "Gemini 3.5 Flash (balanced)"),
    ("sonnet", "Claude Sonnet (via Claude Code CLI)"),
    ("opus", "Claude Opus (via Claude Code CLI)"),
    ("haiku", "Claude Haiku (via Claude Code CLI)"),
]
NOTICES = {"sample": "Sample cover letter saved. It's used for every new letter.",
           "settings": "Cover letter settings saved."}
ERRORS = {"type": "Upload a .docx, .pdf, .txt or .md file.",
          "size": "That file is larger than 10 MB.",
          "unreadable": "That file couldn't be read. Try saving it as .docx or .txt.",
          "empty": "That file has very little text. Upload your full sample cover letter."}


def letters_dir() -> Path:
    return state.store.root / "cover_letters"


def make_writer(settings: dict):
    """Creates a Gemini or Claude writer matching the configured cover-letter model.
    Tests replace this."""
    scoring = settings.get("scoring") or {}
    model = cl.settings_of(settings).get("model") or cl.DEFAULT_MODEL
    if model.startswith("gemini"):
        return GeminiBackend(model=model, timeout=180, api_key=scoring.get("api_key"))
    return ClaudeCLIBackend(model=model, timeout=360, cli_path=scoring.get("claude_cli_path"))


# --- settings ----------------------------------------------------------------

@router.get("/settings/cover-letter", response_class=HTMLResponse)
def cover_settings(request: Request, saved: str = "", error: str = ""):
    settings = cfg()
    conf = cl.settings_of(settings)
    sample = cl.sample_text(settings)
    return templates.TemplateResponse(request, "cover_letter_settings.html", {
        "nav": "settings", "tab": "cover", "tabs": SETTINGS_TABS,
        "sample": sample, "sample_file": Path(conf["sample_path"]).name if conf.get("sample_path") else None,
        "instructions": conf.get("instructions") or "", "model": conf.get("model") or cl.DEFAULT_MODEL,
        "models": MODELS, "accept": ",".join(RESUME_TYPES), "has_resume": bool(active_resume()),
        "notice": NOTICES.get(saved), "error": ERRORS.get(error),
    })


@router.post("/settings/cover-letter/sample")
async def upload_sample(file: UploadFile):
    name = Path(file.filename or "").name
    suffix = Path(name).suffix.lower()
    if suffix not in RESUME_TYPES:
        return RedirectResponse("/settings/cover-letter?error=type", status_code=303)
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        return RedirectResponse("/settings/cover-letter?error=size", status_code=303)
    folder = letters_dir()
    folder.mkdir(exist_ok=True)
    stem = re.sub(r"[^\w.\- ]+", "", Path(name).stem).strip() or "sample"
    dest = folder / f"sample-{date.today().isoformat()}-{stem}{suffix}"
    dest.write_bytes(data)
    try:
        text = resume_text(str(dest))
    except Exception:
        dest.unlink()
        return RedirectResponse("/settings/cover-letter?error=unreadable", status_code=303)
    if len(text.split()) < 80:
        dest.unlink()
        return RedirectResponse("/settings/cover-letter?error=empty", status_code=303)
    state.store.update({"cover_letter.sample_path": settings_path(dest)})
    return RedirectResponse("/settings/cover-letter?saved=sample", status_code=303)


@router.post("/settings/cover-letter")
def save_cover_settings(instructions: str = Form(""), model: str = Form(cl.DEFAULT_MODEL)):
    if model not in dict(MODELS):
        raise HTTPException(400)
    state.store.update({"cover_letter.instructions": instructions.strip() or None,
                        "cover_letter.model": model})
    return RedirectResponse("/settings/cover-letter?saved=settings", status_code=303)


# --- per-job letters -----------------------------------------------------------

def job_letters(job_id: int) -> list[dict]:
    return [dict(r) | {"name": Path(r["file_path"]).name} for r in state.db.conn.execute(
        "SELECT id, file_path, model, created_at FROM cover_letters WHERE job_id = ? "
        "ORDER BY created_at DESC, id DESC", (job_id,)) if Path(r["file_path"]).is_file()]


def fail(message: str, status: int = 400):
    return JSONResponse({"error": message}, status_code=status)


@router.post("/job/{job_id}/cover-letter")
def write_cover_letter(job_id: int):
    """Writes a letter with Claude and returns it as a .docx download (or a JSON
    error the page shows)."""
    settings = cfg()
    job = state.db.conn.execute(
        """SELECT j.*, src.name AS source_name FROM jobs j JOIN sources src ON src.id = j.source_id
           WHERE j.id = ?""", (job_id,)).fetchone()
    if not job:
        raise HTTPException(404)
    sample = cl.sample_text(settings)
    if not sample:
        return fail("Add a sample cover letter first, in Settings > Cover letter.")
    resume = active_resume()
    if not resume:
        return fail("Add your resume first, on the Profile page.")
    company = job["company"] or job["source_name"]
    try:
        writer = make_writer(settings)
        text = cl.clean(writer.write(cl.build_prompt(settings),
                                     cl.build_message(job, company, resume["text"], sample)))
    except UsageLimitError:
        return fail("Your AI rate/usage limit has been reached. Try again shortly.", 429)
    except (FileNotFoundError, GeminiError) as e:
        return fail(str(e), 500)
    except Exception as e:
        return fail(f"Couldn't write the letter: {str(e)[:300]}", 502)

    path = letters_dir() / "generated" / cl.filename(company, job["title"])
    n = 2
    while path.exists():
        path = path.with_name(f"{path.stem.rsplit(' (', 1)[0]} ({n}).docx")
        n += 1
    cl.to_docx(text, path)
    model = getattr(writer, "model", None)
    state.db.conn.execute(
        "INSERT INTO cover_letters (job_id, file_path, model, created_at) VALUES (?, ?, ?, ?)",
        (job_id, str(path), model, now_iso()))
    state.db.conn.commit()
    return FileResponse(path, media_type=DOCX, filename=path.name)


@router.get("/cover-letters/{letter_id}")
def download_cover_letter(letter_id: int):
    row = state.db.conn.execute("SELECT file_path FROM cover_letters WHERE id = ?",
                                (letter_id,)).fetchone()
    if not row or not Path(row["file_path"]).is_file():
        raise HTTPException(404)
    path = Path(row["file_path"])
    return FileResponse(path, media_type=DOCX, filename=path.name)
