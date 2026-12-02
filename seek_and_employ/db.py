"""SQLite schema and queries."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date, datetime

from .models import JobPosting

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL UNIQUE,
    type         TEXT NOT NULL,
    config_json  TEXT NOT NULL,
    last_run_at  TEXT,
    last_status  TEXT,
    last_found   INTEGER
);

CREATE TABLE IF NOT EXISTS jobs (
    id                   INTEGER PRIMARY KEY,
    source_id            INTEGER NOT NULL REFERENCES sources(id),
    external_id          TEXT NOT NULL,
    url                  TEXT NOT NULL,
    title                TEXT NOT NULL,
    company              TEXT,
    location             TEXT,
    department           TEXT,
    employment_type      TEXT,
    salary_text          TEXT,
    posted_date          TEXT,
    closing_date         TEXT,
    closing_date_source  TEXT,              -- field | regex | llm
    description_text     TEXT,
    description_hash     TEXT,
    meta_json            TEXT,
    first_seen_at        TEXT NOT NULL,
    last_seen_at         TEXT NOT NULL,
    status               TEXT NOT NULL DEFAULT 'open',   -- open | closed
    closed_reason        TEXT,              -- expired | delisted | link_dead
    closed_at            TEXT,
    last_checked_at      TEXT,
    dead_check_count     INTEGER NOT NULL DEFAULT 0,
    excluded_reason      TEXT,              -- set by the pre-filter; skips LLM scoring
    priority             TEXT,              -- high | medium | low (scoring order)
    priority_reason      TEXT,
    reopened_at          TEXT,              -- last time a closed job came back
    reopened_from        TEXT,              -- why it had been closed: expired | delisted | link_dead
    previous_closing_date TEXT,             -- its deadline before it came back
    reopen_count         INTEGER NOT NULL DEFAULT 0,
    UNIQUE (source_id, external_id)
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS jobs_source_status ON jobs(source_id, status);
CREATE INDEX IF NOT EXISTS jobs_priority_status ON jobs(priority, status);

CREATE TABLE IF NOT EXISTS resumes (
    id          INTEGER PRIMARY KEY,
    label       TEXT NOT NULL,
    file_path   TEXT NOT NULL,
    text        TEXT NOT NULL,
    text_hash   TEXT NOT NULL UNIQUE,
    is_active   INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scores (
    id                  INTEGER PRIMARY KEY,
    job_id              INTEGER NOT NULL REFERENCES jobs(id),
    resume_id           INTEGER NOT NULL REFERENCES resumes(id),
    model               TEXT NOT NULL,
    prompt_version      TEXT NOT NULL,
    description_hash    TEXT,
    score               INTEGER NOT NULL,
    verdict             TEXT NOT NULL,
    summary             TEXT,
    strengths_json      TEXT,
    gaps_json           TEXT,
    role_family         TEXT,
    seniority_fit       TEXT,
    french_requirement  TEXT,               -- required | asset | none
    work_mode           TEXT,               -- remote | hybrid | onsite | unknown
    location_fit        TEXT,               -- ok | out_of_range | unknown
    custom_resume_need  TEXT,               -- not_needed | recommended | required
    scored_at           TEXT NOT NULL,
    UNIQUE (job_id, resume_id, model, prompt_version)
);
CREATE INDEX IF NOT EXISTS scores_job ON scores(job_id);

CREATE TABLE IF NOT EXISTS user_state (
    job_id      INTEGER PRIMARY KEY REFERENCES jobs(id),
    starred     INTEGER NOT NULL DEFAULT 0,
    hidden      INTEGER NOT NULL DEFAULT 0,
    applied     INTEGER NOT NULL DEFAULT 0,
    applied_at  TEXT,
    notes       TEXT,
    stage       TEXT,                       -- applied | screening | interview | offer | rejected | withdrawn
    stage_at    TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id      INTEGER PRIMARY KEY,
    job_id  INTEGER NOT NULL REFERENCES jobs(id),
    kind    TEXT NOT NULL,                  -- applied | unapplied | stage
    detail  TEXT,
    at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_job ON events(job_id);

CREATE TABLE IF NOT EXISTS cover_letters (
    id          INTEGER PRIMARY KEY,
    job_id      INTEGER NOT NULL REFERENCES jobs(id),
    file_path   TEXT NOT NULL,
    model       TEXT,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id           INTEGER PRIMARY KEY,
    source_id    INTEGER REFERENCES sources(id),
    stage        TEXT NOT NULL,             -- scrape | score
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    found        INTEGER DEFAULT 0,
    new          INTEGER DEFAULT 0,
    closed       INTEGER DEFAULT 0,
    errors       INTEGER DEFAULT 0,
    complete     INTEGER DEFAULT 0,
    message      TEXT
);
"""


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def resume_hash(text: str) -> str:
    """Ignores capitalization and spacing, so a cosmetic edit to the resume
    doesn't count as a new version (which would rescore every job)."""
    return text_hash(" ".join(text.casefold().split()))


def _iso(d: date | None) -> str | None:
    return d.isoformat() if d else None


class Database:
    def __init__(self, path: str):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA busy_timeout = 30000")
        self.conn.executescript(SCHEMA)
        self._migrate()

    def _migrate(self):
        """Adds columns introduced after a database was created."""
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(jobs)")}
        for name in ("priority", "priority_reason", "reopened_at", "reopened_from",
                     "previous_closing_date"):
            if name not in cols:
                self.conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} TEXT")
        if "reopen_count" not in cols:
            self.conn.execute("ALTER TABLE jobs ADD COLUMN reopen_count INTEGER NOT NULL DEFAULT 0")
        score_cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(scores)")}
        if "custom_resume_need" not in score_cols:
            self.conn.execute("ALTER TABLE scores ADD COLUMN custom_resume_need TEXT")
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(user_state)")}
        if "stage" not in cols:
            self.conn.execute("ALTER TABLE user_state ADD COLUMN stage TEXT")
            self.conn.execute("ALTER TABLE user_state ADD COLUMN stage_at TEXT")
            # Applications made before stages existed start at 'applied'.
            self.conn.execute("UPDATE user_state SET stage = 'applied', stage_at = applied_at "
                              "WHERE applied")
            self.conn.execute("INSERT INTO events (job_id, kind, at) "
                              "SELECT job_id, 'applied', applied_at FROM user_state WHERE applied")
        self.conn.commit()

    def close(self):
        self.conn.close()

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *exc):
        self.close()

    # --- sources -----------------------------------------------------------

    def upsert_source(self, name: str, type_: str, config: dict) -> int:
        self.conn.execute(
            """INSERT INTO sources (name, type, config_json) VALUES (?, ?, ?)
               ON CONFLICT(name) DO UPDATE SET type = excluded.type,
                                               config_json = excluded.config_json""",
            (name, type_, json.dumps(config, sort_keys=True)),
        )
        self.conn.commit()
        return self.conn.execute("SELECT id FROM sources WHERE name = ?", (name,)).fetchone()["id"]

    def get_source(self, source_id: int) -> sqlite3.Row:
        return self.conn.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()

    def finish_source_run(self, source_id: int, status: str, found: int | None):
        self.conn.execute(
            """UPDATE sources SET last_run_at = ?, last_status = ?,
                                  last_found = COALESCE(?, last_found) WHERE id = ?""",
            (now_iso(), status, found, source_id),
        )
        self.conn.commit()

    # --- runs --------------------------------------------------------------

    def start_run(self, stage: str, source_id: int | None = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO runs (source_id, stage, started_at) VALUES (?, ?, ?)",
            (source_id, stage, now_iso()),
        )
        self.conn.commit()
        return cur.lastrowid

    def finish_run(self, run_id: int, **counts):
        cols = ", ".join(f"{k} = ?" for k in counts)
        self.conn.execute(
            f"UPDATE runs SET finished_at = ?, {cols} WHERE id = ?",
            (now_iso(), *counts.values(), run_id),
        )
        self.conn.commit()

    # --- jobs --------------------------------------------------------------

    def get_job(self, source_id: int, external_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM jobs WHERE source_id = ? AND external_id = ?",
            (source_id, external_id),
        ).fetchone()

    def job_by_id(self, job_id: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()

    def insert_job(self, source_id: int, p: JobPosting, excluded_reason: str | None = None) -> int:
        ts = now_iso()
        cur = self.conn.execute(
            """INSERT INTO jobs (source_id, external_id, url, title, company, location,
                   department, employment_type, salary_text, posted_date, closing_date,
                   closing_date_source, description_text, description_hash, meta_json,
                   first_seen_at, last_seen_at, last_checked_at, excluded_reason)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (source_id, p.external_id, p.url, p.title, p.company, p.location,
             p.department, p.employment_type, p.salary_text, _iso(p.posted_date),
             _iso(p.closing_date), p.closing_date_source, p.description_text,
             text_hash(p.description_text), json.dumps(p.meta), ts, ts, ts, excluded_reason),
        )
        self.conn.commit()
        return cur.lastrowid

    def update_job_detail(self, job_id: int, p: JobPosting, excluded_reason: str | None):
        self.conn.execute(
            """UPDATE jobs SET url = ?, title = ?, company = ?, location = ?, department = ?,
                   employment_type = ?, salary_text = ?, posted_date = ?, closing_date = ?,
                   closing_date_source = ?, description_text = ?, description_hash = ?,
                   meta_json = ?, excluded_reason = ?
               WHERE id = ?""",
            (p.url, p.title, p.company, p.location, p.department, p.employment_type,
             p.salary_text, _iso(p.posted_date), _iso(p.closing_date), p.closing_date_source,
             p.description_text, text_hash(p.description_text), json.dumps(p.meta),
             excluded_reason, job_id),
        )
        self.conn.commit()

    def mark_seen(self, job_id: int):
        self.conn.execute("UPDATE jobs SET last_seen_at = ? WHERE id = ?", (now_iso(), job_id))
        self.conn.commit()

    def reopen(self, job_id: int, closed_reason: str | None = None,
               closing_date: str | None = None):
        """Reopens a closed job, remembering why it had closed and its old deadline:
        an expired job that comes back has usually been re-posted unfilled."""
        self.conn.execute(
            """UPDATE jobs SET status = 'open', closed_reason = NULL, closed_at = NULL,
                   dead_check_count = 0, reopened_at = ?, reopened_from = ?,
                   previous_closing_date = ?, reopen_count = reopen_count + 1
               WHERE id = ?""",
            (now_iso(), closed_reason, closing_date, job_id),
        )
        self.conn.commit()

    def close_job(self, job_id: int, reason: str):
        self.conn.execute(
            """UPDATE jobs SET status = 'closed', closed_reason = ?, closed_at = ?
               WHERE id = ? AND status = 'open'""",
            (reason, now_iso(), job_id),
        )
        self.conn.commit()

    def record_link_check(self, job_id: int, dead: bool) -> int:
        """Stores a link-check result and returns the consecutive dead count."""
        self.conn.execute(
            f"""UPDATE jobs SET last_checked_at = ?,
                   dead_check_count = {'dead_check_count + 1' if dead else '0'}
               WHERE id = ?""",
            (now_iso(), job_id),
        )
        self.conn.commit()
        return self.job_by_id(job_id)["dead_check_count"]

    def set_closing_date_if_missing(self, job_id: int, closing: str, source: str):
        self.conn.execute(
            """UPDATE jobs SET closing_date = ?, closing_date_source = ?
               WHERE id = ? AND closing_date IS NULL""",
            (closing, source, job_id),
        )
        self.conn.commit()

    def expire_jobs(self, today: date) -> int:
        cur = self.conn.execute(
            """UPDATE jobs SET status = 'closed', closed_reason = 'expired', closed_at = ?
               WHERE status = 'open' AND closing_date IS NOT NULL AND closing_date < ?""",
            (now_iso(), today.isoformat()),
        )
        self.conn.commit()
        return cur.rowcount

    def open_jobs(self, source_id: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM jobs WHERE source_id = ? AND status = 'open'", (source_id,)
        ).fetchall()

    def jobs_due_for_link_check(self, source_id: int, older_than: str, limit: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            """SELECT * FROM jobs WHERE source_id = ? AND status = 'open'
                 AND (last_checked_at IS NULL OR last_checked_at < ?)
               ORDER BY last_checked_at LIMIT ?""",
            (source_id, older_than, limit),
        ).fetchall()

    # --- resumes -----------------------------------------------------------

    def upsert_resume(self, label: str, file_path: str, text: str) -> int:
        h = resume_hash(text)
        row = self.conn.execute("SELECT id FROM resumes WHERE text_hash = ?", (h,)).fetchone()
        if row:
            resume_id = row["id"]
        else:
            resume_id = self.conn.execute(
                """INSERT INTO resumes (label, file_path, text, text_hash, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (label, file_path, text, h, now_iso()),
            ).lastrowid
        # One active resume per label: a new version replaces the old one.
        self.conn.execute(
            "UPDATE resumes SET is_active = (id = ?) WHERE label = ?", (resume_id, label)
        )
        self.conn.commit()
        return resume_id

    # --- scores ------------------------------------------------------------

    def jobs_needing_score(self, resume_id: int, prompt_version: str, limit: int,
                           priorities: list[str] | None = None,
                           keep_before: str | None = None) -> list[sqlite3.Row]:
        """Open, non-excluded jobs that no model has scored for this resume and
        prompt (or whose description changed since). A score made before
        keep_before also counts, whatever resume or prompt it used. Highest
        priority first, then newest; only the given priority levels if any are listed."""
        levels = priorities or ["high", "medium", "low"]
        marks = ",".join("?" * len(levels))
        return self.conn.execute(
            f"""SELECT j.* FROM jobs j
               WHERE j.status = 'open' AND j.excluded_reason IS NULL
                 AND NOT EXISTS (SELECT 1 FROM scores s WHERE s.job_id = j.id
                     AND ((s.resume_id = ? AND s.prompt_version = ?) OR s.scored_at < ?)
                     AND s.description_hash IS j.description_hash)
                 AND COALESCE(j.priority, 'low') IN ({marks})
               ORDER BY CASE j.priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,
                        j.first_seen_at DESC, j.id DESC
               LIMIT ?""",
            (resume_id, prompt_version, keep_before or "", *levels, limit),
        ).fetchall()

    def set_priorities(self, rows: list[tuple[str, str, int]]):
        self.conn.executemany(
            "UPDATE jobs SET priority = ?, priority_reason = ? WHERE id = ?", rows)
        self.conn.commit()

    def save_score(self, job_id: int, resume_id: int, model: str, prompt_version: str,
                   description_hash: str, result: dict):
        self.conn.execute(
            """INSERT INTO scores (job_id, resume_id, model, prompt_version, description_hash,
                   score, verdict, summary, strengths_json, gaps_json, role_family,
                   seniority_fit, french_requirement, work_mode, location_fit,
                   custom_resume_need, scored_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(job_id, resume_id, model, prompt_version) DO UPDATE SET
                   description_hash = excluded.description_hash, score = excluded.score,
                   verdict = excluded.verdict, summary = excluded.summary,
                   strengths_json = excluded.strengths_json, gaps_json = excluded.gaps_json,
                   role_family = excluded.role_family, seniority_fit = excluded.seniority_fit,
                   french_requirement = excluded.french_requirement,
                   work_mode = excluded.work_mode, location_fit = excluded.location_fit,
                   custom_resume_need = excluded.custom_resume_need,
                   scored_at = excluded.scored_at""",
            (job_id, resume_id, model, prompt_version, description_hash,
             int(result["score"]), result["verdict"], result.get("summary"),
             json.dumps(result.get("strengths", [])), json.dumps(result.get("gaps", [])),
             result.get("role_family"), result.get("seniority_fit"),
             result.get("french_requirement"), result.get("work_mode"),
             result.get("location_fit"), result.get("custom_resume_need"), now_iso()),
        )
        self.conn.commit()

    # --- user state --------------------------------------------------------

    def set_user_state(self, job_id: int, **fields):
        self.conn.execute("INSERT OR IGNORE INTO user_state (job_id) VALUES (?)", (job_id,))
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(f"UPDATE user_state SET {cols} WHERE job_id = ?",
                          (*fields.values(), job_id))
        self.conn.commit()

    def log_event(self, job_id: int, kind: str, detail: str | None = None):
        self.conn.execute("INSERT INTO events (job_id, kind, detail, at) VALUES (?, ?, ?, ?)",
                          (job_id, kind, detail, now_iso()))
        self.conn.commit()
