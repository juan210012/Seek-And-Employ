#!/usr/bin/env python3
"""Analyzes your resume with Gemini (or the configured primary AI backend).

  python tools/analyze_resume.py                  # analyzes active resume against target roles
  python tools/analyze_resume.py --resume path    # analyzes a specific resume file
  python tools/analyze_resume.py --job-id 42      # tailors feedback to a specific job in jobs.db
  python tools/analyze_resume.py --json           # prints raw JSON output
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from seek_and_employ.config import load_settings  # noqa: E402
from seek_and_employ.db import Database  # noqa: E402
from seek_and_employ.scoring.resume import resume_text  # noqa: E402
from seek_and_employ.scoring.resume_analyzer import analyze_resume  # noqa: E402
from seek_and_employ.scoring.scorer import make_backend  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--resume", help="path to a resume file (.pdf, .docx, .md, .txt)")
    parser.add_argument("--job-id", type=int, help="analyze resume fit for a specific job id in jobs.db")
    parser.add_argument("--model", help="override AI model (e.g. gemini-2.5-pro)")
    parser.add_argument("--json", action="store_true", dest="as_json", help="output raw JSON")
    args = parser.parse_args()

    settings = load_settings()
    scoring_cfg = dict(settings["scoring"])
    if args.model:
        scoring_cfg["model"] = args.model

    resume_path = args.resume or settings["resume"]["path"]
    if not Path(resume_path).is_file():
        print(f"Resume file not found: {resume_path}", file=sys.stderr)
        return 1
    text = resume_text(resume_path)

    job = None
    company = None
    if args.job_id is not None:
        with Database(settings["database"]) as db:
            job = db.conn.execute(
                """SELECT j.*, src.name AS source_name FROM jobs j
                   JOIN sources src ON src.id = j.source_id WHERE j.id = ?""",
                (args.job_id,),
            ).fetchone()
            if job is None:
                print(f"Job ID {args.job_id} not found in {settings['database']}", file=sys.stderr)
                return 1
            company = job["company"] or job["source_name"]

    backend = make_backend(scoring_cfg)
    report = analyze_resume(text, backend, candidate=settings.get("candidate"), job=job, company=company)

    if args.as_json:
        print(json.dumps(report, indent=2))
        return 0

    print(f"Resume Score: {report['overall_score']}/100  (model: {getattr(backend, 'name', scoring_cfg.get('model'))})")
    if job is not None:
        print(f"Target Job:   {job['title']} @ {company}")
    print(f"\nSummary:\n  {report['summary']}")
    if report["strengths"]:
        print("\nStrengths:")
        for item in report["strengths"]:
            print(f"  + {item}")
    if report["improvements"]:
        print("\nTop Improvements:")
        for item in report["improvements"]:
            print(f"  - {item}")
    if report["missing_keywords"]:
        print("\nMissing Keywords:")
        print("  " + ", ".join(report["missing_keywords"]))
    if report["bullet_rewrites"]:
        print("\nSuggested Bullet Rewrites:")
        for rw in report["bullet_rewrites"]:
            print(f"  Before: {rw['original']}")
            print(f"  After:  {rw['improved']}")
            print(f"  Why:    {rw['rationale']}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
