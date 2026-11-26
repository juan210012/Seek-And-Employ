#!/usr/bin/env python3
"""Compares a local Ollama model with the primary model scores already stored.

  python tools/eval_local.py qwen3:14b --n 30
  python tools/eval_local.py gpt-oss:20b --think low --ref-model gemini-2.5-flash

Samples low-priority jobs that the primary model scored (the jobs the local lane will
handle), spread across score bands and French/work-mode flags, scores them
with the local model, and reports agreement and speed. Nothing is saved.
"""

from __future__ import annotations

import argparse
import random
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from seek_and_employ.config import load_settings  # noqa: E402
from seek_and_employ.db import Database  # noqa: E402
from seek_and_employ.scoring.ollama import OllamaBackend  # noqa: E402
from seek_and_employ.scoring.prompt import SCHEMA, build_job_message, build_system_prompt, verdict_for  # noqa: E402
from seek_and_employ.text import french_required_by_text  # noqa: E402


def sample(db: Database, n: int, seed: int, ref_model: str) -> list:
    rows = db.conn.execute("""
        SELECT j.*, s.score AS ref_score, s.french_requirement AS ref_french,
               s.work_mode AS ref_mode, s.location_fit AS ref_loc
        FROM jobs j JOIN scores s ON s.job_id = j.id AND s.model = ?
        WHERE j.priority = 'low' AND j.description_text <> ''""", (ref_model,)).fetchall()
    rng = random.Random(seed)
    buckets = {}
    for r in rows:
        band = "55+" if r["ref_score"] >= 55 else "40-54" if r["ref_score"] >= 40 \
            else "20-39" if r["ref_score"] >= 20 else "<20"
        buckets.setdefault(band, []).append(r)
        if r["ref_french"] in ("required", "asset"):
            buckets.setdefault("french:" + r["ref_french"], []).append(r)
    picked, seen = [], set()
    quota = {"55+": n // 5, "40-54": n // 5, "20-39": n // 5, "<20": n // 5,
             "french:required": n // 10, "french:asset": n // 10}
    for band, k in quota.items():
        pool = [r for r in buckets.get(band, []) if r["id"] not in seen]
        for r in rng.sample(pool, min(k, len(pool))):
            picked.append(r)
            seen.add(r["id"])
    return picked


def spearman(a: list[float], b: list[float]) -> float:
    def ranks(xs):
        order = sorted(range(len(xs)), key=lambda i: xs[i])
        r = [0.0] * len(xs)
        for rank, i in enumerate(order):
            r[i] = rank
        return r
    ra, rb = ranks(a), ranks(b)
    return statistics.correlation(ra, rb)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("model")
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--think", default="false", help="false | true | low | medium | high")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--ref-model", help="reference model in scores table (defaults to scoring.model)")
    args = ap.parse_args()
    think = {"false": False, "true": True}.get(args.think, args.think)

    settings = load_settings()
    ref_model = args.ref_model or settings["scoring"].get("model", "gemini-2.5-flash")
    db = Database(settings["database"])
    resume = db.conn.execute("SELECT text FROM resumes WHERE is_active = 1").fetchone()[0]
    system = build_system_prompt(settings["candidate"], resume)
    travel = {r[0] for r in db.conn.execute(
        "SELECT id FROM sources WHERE json_extract(config_json, '$.travel_ok')")}
    backend = OllamaBackend(args.model, think=think,
                            num_ctx=settings["scoring"]["local"].get("num_ctx", 12288))

    jobs = sample(db, args.n, args.seed, ref_model)
    print(f"{args.model} (think={think}) on {len(jobs)} jobs {ref_model} already scored\n")
    ref, got, times, failures = [], [], [], 0
    french_ok = mode_ok = band_ok = 0
    french_misses = []
    for i, j in enumerate(jobs, 1):
        t = time.time()
        try:
            out = backend.score(system, build_job_message(j, travel_ok=j["source_id"] in travel), SCHEMA)
        except Exception as e:
            failures += 1
            print(f"  {i:2} FAILED {j['title'][:50]}: {e}")
            continue
        took = time.time() - t
        times.append(took)
        s = max(0, min(100, int(out["score"])))
        if french_required_by_text(j["title"], j["description_text"] or ""):
            out["french_requirement"] = "required"   # same guardrail the scorer applies
        ref.append(j["ref_score"]); got.append(s)
        french_ok += out["french_requirement"] == j["ref_french"]
        if out["french_requirement"] != j["ref_french"] and "required" in (out["french_requirement"], j["ref_french"]):
            french_misses.append(f"{j['title'][:40]}: sonnet={j['ref_french']} local={out['french_requirement']}")
        mode_ok += out["work_mode"] == j["ref_mode"]
        band_ok += verdict_for(s) == verdict_for(j["ref_score"])
        print(f"  {i:2} sonnet {j['ref_score']:3}  local {s:3}  {took:4.0f}s  {j['title'][:55]}")

    n = len(got)
    if not n:
        print("no successful scores")
        return
    diffs = [g - r for g, r in zip(got, ref)]
    print(f"""
valid replies      {n}/{len(jobs)} ({failures} failed)
rank agreement     {spearman(ref, got):.2f}  (Spearman; 1.0 = same order as Sonnet)
mean |difference|  {statistics.mean(abs(d) for d in diffs):.1f} points
mean bias          {statistics.mean(diffs):+.1f} points (local minus Sonnet)
same verdict band  {band_ok}/{n}
French requirement {french_ok}/{n} agree
work mode          {mode_ok}/{n} agree
speed              {statistics.mean(times):.0f}s per job avg, {max(times):.0f}s max (~{3600 / statistics.mean(times):.0f} jobs/hour)""")
    # Least-squares line mapping local scores onto Sonnet's scale.
    mx, my = statistics.mean(got), statistics.mean(ref)
    var = sum((g - mx) ** 2 for g in got)
    if var:
        scale = sum((g - mx) * (r - my) for g, r in zip(got, ref)) / var
        offset = my - scale * mx
        cal = [max(0, min(100, round(scale * g + offset))) for g in got]
        cal_band = sum(verdict_for(c) == verdict_for(r) for c, r in zip(cal, ref))
        print(f"""calibration        score * {scale:.3f} + {offset:.1f}  ->  mean |difference| """
              f"""{statistics.mean(abs(c - r) for c, r in zip(cal, ref)):.1f}, same band {cal_band}/{n}""")
    if french_misses:
        print("French disagreements involving 'required':")
        for m in french_misses:
            print("  ", m)


if __name__ == "__main__":
    main()
