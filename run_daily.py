#!/usr/bin/env python3
"""Daily job run: scrape every enabled source, close stale jobs, score new ones.

  python run_daily.py                              # everything
  python run_daily.py --scrape-only --source BMO
  python run_daily.py --score-only --limit 10
  python run_daily.py --score-only --job-ids 12,40
  python run_daily.py --score-only --lane local    # low-priority jobs, local model
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date

from seek_and_employ.config import PROJECT_ROOT, load_settings, load_sources
from seek_and_employ.db import Database
from seek_and_employ.pipeline import check_links, expire_jobs, scrape_source
from seek_and_employ.scoring.scorer import NoResumeError, score_jobs
from seek_and_employ.scrapers import make_scraper

log = logging.getLogger("run_daily")


def setup_logging():
    log_dir = PROJECT_ROOT / "logs"
    log_dir.mkdir(exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if not root.handlers:
        for handler in (logging.StreamHandler(sys.stdout),
                        logging.FileHandler(log_dir / f"run_{date.today()}.log", encoding="utf-8")):
            handler.setFormatter(fmt)
            root.addHandler(handler)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    stage = parser.add_mutually_exclusive_group()
    stage.add_argument("--scrape-only", action="store_true", help="skip LLM scoring")
    stage.add_argument("--score-only", action="store_true", help="skip scraping")
    parser.add_argument("--source", help="only this source (name from sources.yaml)")
    parser.add_argument("--limit", type=int, help="max jobs to score this run")
    parser.add_argument("--job-ids", help="score (or rescore) these job ids, comma-separated")
    parser.add_argument("--lane", choices=["primary", "gemini", "claude", "local"],
                        help="score only this lane (see scoring.routing in settings.yaml)")
    args = parser.parse_args()

    setup_logging()
    settings = load_settings()
    db = Database(settings["database"])
    failures = 0

    if not args.score_only:
        sources = [s for s in load_sources() if s.get("enabled", True)]
        if args.source:
            sources = [s for s in sources if s["name"].lower() == args.source.lower()]
            if not sources:
                log.error("no enabled source named %r in sources.yaml", args.source)
                return 2
        delay = settings.get("scraping", {}).get("request_delay_seconds", 0.5)
        for source in sources:
            log.info("=== %s (%s) ===", source["name"], source["type"])
            try:
                scraper = make_scraper(source, request_delay=delay)
                source_id = db.upsert_source(source["name"], source["type"], source)
                result = scrape_source(db, source_id, scraper, settings)
                check_links(db, source_id, scraper, settings)
                failures += not result.complete
            except Exception:
                log.exception("%s failed", source["name"])
                failures += 1
        expire_jobs(db)

    if not args.scrape_only:
        log.info("=== scoring ===")
        try:
            ids = [int(i) for i in args.job_ids.split(",")] if args.job_ids else None
            counts = score_jobs(db, settings, limit=args.limit, job_ids=ids,
                                lanes=[args.lane] if args.lane else None)
            log.info("scoring: %s", counts)
        except NoResumeError as e:
            log.error("scoring failed: %s", e)
            failures += 1
        except Exception:
            log.exception("scoring failed")
            failures += 1

    db.close()
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
