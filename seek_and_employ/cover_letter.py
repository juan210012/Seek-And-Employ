"""Writes a tailored cover letter for a job with Gemini or Claude, modelled on the
user's own sample letter, and saves it as a .docx.

Settings (all optional except the sample):
  cover_letter:
    sample_path: cover_letters/sample.docx   # uploaded in Settings > Cover letter
    instructions: Professional and evidence-based; one page.
    model: gemini-2.5-flash
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from docx import Document
from docx.shared import Inches, Pt

from .scoring.prompt import build_job_message
from .scoring.resume import resume_text

DEFAULT_MODEL = "gemini-2.5-flash"

SYSTEM = """\
You write a tailored cover letter for one job seeker, for one specific job.

Rules:
- Model the letter on the candidate's sample cover letter: match its structure, \
tone, formality and approximate length. Copy its header block (name and contact \
details) exactly, and use the same style of sign-off.
- Use only facts that appear in the resume or the sample letter. Never invent \
employers, figures, dates, certifications, tools or achievements. If the job asks \
for something the candidate doesn't have, don't claim it, and don't point out the \
gap either: lead with the closest real experience instead.
- Tailor it to this job: name the employer and the job title, and lead with the \
evidence most relevant to the posting's core responsibilities and requirements.
- Keep it to one page: 300 to 400 words, never more than 420, not counting the header.
- Date the letter {today}.
- Output only the letter, as plain text: no markdown, no headings, no notes or \
commentary before or after it. Put each header line on its own line, and separate \
paragraphs with a blank line.
"""


def settings_of(settings: dict) -> dict:
    return settings.get("cover_letter") or {}


def sample_text(settings: dict) -> str | None:
    path = settings_of(settings).get("sample_path")
    if not path or not Path(path).is_file():
        return None
    return resume_text(path)


def build_prompt(settings: dict, today: date | None = None) -> str:
    d = today or date.today()
    formatted_today = f"{d:%A, %B} {d.day}, {d:%Y}"
    system = SYSTEM.format(today=formatted_today)
    extra = (settings_of(settings).get("instructions") or "").strip()
    if extra:
        system += f"\nThe candidate's own instructions (follow them unless they conflict with the rules):\n{extra}\n"
    return system


def build_message(job, company: str, resume: str, sample: str) -> str:
    return (f"<resume>\n{resume.strip()}\n</resume>\n\n"
            f"<sample_cover_letter>\n{sample.strip()}\n</sample_cover_letter>\n\n"
            f"{build_job_message(job, company=company)}\n\n"
            "Write the cover letter for this job.")


def clean(text: str) -> str:
    """Drops any stray markdown or preamble the model adds around the letter."""
    text = text.strip().strip("`").strip()
    text = re.sub(r"^\s*(?:here(?:'s| is) [^\n]*:\s*\n)", "", text, flags=re.I)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def to_docx(text: str, path: Path) -> Path:
    """One paragraph per blank-line-separated block; line breaks kept inside a
    block (header and address lines)."""
    doc = Document()
    for section in doc.sections:
        section.top_margin = section.bottom_margin = Inches(1)
        section.left_margin = section.right_margin = Inches(1)
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(11)
    style.paragraph_format.space_after = Pt(10)
    style.paragraph_format.line_spacing = 1.08
    for block in re.split(r"\n\s*\n", text.strip()):
        para = doc.add_paragraph()
        for i, line in enumerate(block.split("\n")):
            if i:
                para.add_run().add_break()
            para.add_run(line.strip())
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    return path


def filename(company: str, title: str, today: date | None = None) -> str:
    def part(s: str) -> str:
        return re.sub(r"\s+", " ", re.sub(r"[^\w&,.() -]+", "", s or "")).strip()[:60]
    return f"Cover Letter - {part(company)} - {part(title)} - {(today or date.today()).isoformat()}.docx"
