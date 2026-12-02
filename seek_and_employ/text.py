"""Text helpers shared by scrapers: HTML to text, deadline and salary extraction."""

from __future__ import annotations

import re
from datetime import date, datetime

from bs4 import BeautifulSoup

_BLOCK_TAGS = ["p", "div", "li", "br", "h1", "h2", "h3", "h4", "tr", "ul", "ol"]


def html_to_text(html: str) -> str:
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    for li in soup.find_all("li"):
        li.insert_before("\n• ")
    for tag in soup.find_all(_BLOCK_TAGS):
        tag.insert_after("\n")
    text = soup.get_text()
    lines = [re.sub(r"[ \t\xa0]+", " ", line).strip() for line in text.splitlines()]
    text = "\n".join(lines)
    text = re.sub(r"•\s*\n+", "• ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


_DATE_PATTERNS = [
    (re.compile(r"\d{4}-\d{2}-\d{2}"), "%Y-%m-%d"),
    (re.compile(r"\d{1,2}/\d{1,2}/\d{4}"), "slash"),
    (re.compile(r"(?:January|February|March|April|May|June|July|August|September|"
                r"October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|"
                r"Nov|Dec)\.? \d{1,2},? \d{4}", re.I), "month"),
]

_DEADLINE_LABEL = re.compile(
    r"(?:application\s+deadline|posting\s+(?:end|close|closing)\s+date|closing\s+date|"
    r"applications?\s+(?:will\s+)?close(?:s)?(?:\s+on)?|apply\s+by|deadline\s+to\s+apply)"
    r"\s*[:\-]?\s*",
    re.I,
)


def parse_date(s: str) -> date | None:
    s = s.strip()
    for pattern, fmt in _DATE_PATTERNS:
        m = pattern.match(s)
        if not m:
            continue
        raw = m.group(0)
        try:
            if fmt == "slash":
                a, b, y = (int(x) for x in raw.split("/"))
                # North American sites use MM/DD/YYYY; swap only if that is impossible.
                month, day = (a, b) if a <= 12 else (b, a)
                return date(y, month, day)
            if fmt == "month":
                raw = re.sub(r"[.,]", "", raw).replace("Sept ", "Sep ")
                for f in ("%B %d %Y", "%b %d %Y"):
                    try:
                        return datetime.strptime(raw, f).date()
                    except ValueError:
                        pass
                return None
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            return None
    return None


_POSTED_LABEL = re.compile(
    r"(?:posting\s+date|date\s+posted|posted\s+(?:on|date)|date\s+published)"
    r"\s*[:\-]?\s*",
    re.I,
)


def parse_deadline(text: str) -> date | None:
    """Finds an explicitly stated application deadline in a job description."""
    for m in _DEADLINE_LABEL.finditer(text or ""):
        d = parse_date(text[m.end():m.end() + 40])
        if d:
            return d
    return None


def parse_posted_date(text: str) -> date | None:
    """Finds an explicitly stated posting date in a job description."""
    for m in _POSTED_LABEL.finditer(text or ""):
        d = parse_date(text[m.end():m.end() + 40])
        if d:
            return d
    return None


_SALARY = re.compile(
    r"\$\s?\d[\d,]*(?:\.\d+)?\s*[kK]?\s*(?:-|–|to)\s*\$\s?\d[\d,]*(?:\.\d+)?\s*[kK]?"
)


def parse_salary(text: str) -> str | None:
    m = _SALARY.search(text or "")
    return re.sub(r"\s+", " ", m.group(0)).strip() if m else None


_REMOTE = re.compile(
    r"\bremote\b|work\s+from\s+home|\bwfh\b|telecommut|"
    r"(?:full[- ]time|100\s*%)\s+telework|\btelework(?:ing)?\s+(?:position|role|job)\b|"
    r"\bvirtual\s+(?:role|position|job|work|team|first)\b|\bwork(?:ing)?\s+virtually\b|"
    r"anywhere\s+in\s+canada|\btélétravail\b",
    re.I,
)


def mentions_remote(text: str) -> bool:
    return bool(_REMOTE.search(text or ""))


_FR_WORDS = set("""le la les des du de et est une un pour dans avec sur nous vous votre vos
    poste équipe expérience compétences connaissance responsabilités exigences atout
    emploi travail entreprise clients aux au ces cette qui que être avoir""".split())
_EN_WORDS = set("""the and is a an for in with on we you your our role team experience skills
    knowledge responsibilities requirements job work company clients to of this that be have""".split())
# French must be named: "bilingual ... required" alone often means Spanish, Mandarin, etc.
_FRENCH_REQUIRED = re.compile(
    r"\bfrench\b[^.\n]{0,40}\b(?:is |are )?(?:required|mandatory|essential)\b|"
    r"\bbilingualism (?:is )?(?:required|mandatory|essential)\b|"
    r"\bbilingual\s*[-–]\s*imperative\b|\bfrench essential\b|"   # GC Jobs language requirements
    r"\bin both (?:english and french|french and english)\b|"
    r"\bbilinguisme (?:requis|obligatoire|essentiel)\b|"
    r"\bfran[cç]ais (?:requis|obligatoire|essentiel)\b|\bmaîtrise du français\b",
    re.I,
)


# "French is an asset, not mandatory" must not count as required.
_SOFTENER = re.compile(r"\b(?:asset|preferred|desirable|nice to have|not|optional)\b", re.I)


_OTHER_LANGUAGE = re.compile(
    r"\b(?:spanish|portuguese|mandarin|cantonese|punjabi|hindi|arabic|tagalog|italian|german)\b", re.I)


def mostly_french(text: str) -> bool:
    """True when a posting is written mainly in French."""
    words = re.findall(r"[a-zàâçéèêëîïôûùüÿœ']+", (text or "").lower())
    fr = sum(w in _FR_WORDS for w in words)
    en = sum(w in _EN_WORDS for w in words)
    return fr >= 15 and fr > 1.5 * en


def french_required_by_text(title: str, text: str) -> bool:
    """Deterministic check that only ever raises the French flag: the posting
    is in French, or it says French/bilingualism is required."""
    if mostly_french(f"{title}\n{text}"):
        return True
    for m in _FRENCH_REQUIRED.finditer(text or ""):
        window = text[max(0, m.start() - 60):m.end() + 60]
        if not _SOFTENER.search(m.group(0)) and not _OTHER_LANGUAGE.search(window):
            return True
    return False
