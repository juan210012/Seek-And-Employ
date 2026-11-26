"""Resume file (.docx, .pdf, .txt or .md) → plain text."""

from __future__ import annotations

from pathlib import Path

import docx

RESUME_TYPES = (".docx", ".pdf", ".txt", ".md")


def resume_text(path: str) -> str:
    suffix = Path(path).suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader
        pages = [page.extract_text() or "" for page in PdfReader(path).pages]
        lines = [line.strip() for page in pages for line in page.splitlines()]
        return "\n".join(line for line in lines if line)
    if suffix != ".docx":
        return Path(path).read_text(encoding="utf-8")
    document = docx.Document(path)
    lines = [p.text.strip() for p in document.paragraphs if p.text.strip()]
    for table in document.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                lines.append(" | ".join(cells))
    return "\n".join(lines)
