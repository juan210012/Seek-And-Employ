#!/usr/bin/env python3
"""Finds which careers platform employers use, to decide how to scrape them.

  .venv/bin/python tools/find_platform.py companies.json

companies.json is a list of [group, company, [careers page URLs...]]. For each
company it fetches the pages, follows job-related links one level deep, and
reports known platform signatures (Workday, SuccessFactors, Avature, ...).
"""

from __future__ import annotations

import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse

import requests

UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/129.0 Safari/537.36"}
SIGNATURES = [
    ("workday", r"([a-z0-9-]+\.wd\d+\.myworkdayjobs\.com(?:/[a-z]{2}-[A-Z]{2})?/[A-Za-z0-9_-]+)"),
    ("avature", r"([a-z0-9.-]*avature\.net|avature\.portal)"),
    ("successfactors", r"(career\d*\.successfactors\.(?:com|eu)|rmkcdn\.successfactors\.com|https?://[a-z0-9.-]+/go/[^\"'\s]+/\d+/)"),
    ("taleo", r"([a-z0-9-]+\.taleo\.net)"),
    ("icims", r"([a-z0-9-]+\.icims\.com)"),
    ("oracle", r"([a-z0-9-]+\.fa\.[a-z0-9-]+\.oraclecloud\.com)"),
    ("smartrecruiters", r"((?:jobs|careers)\.smartrecruiters\.com/[A-Za-z0-9_-]+)"),
    ("greenhouse", r"((?:boards|job-boards)\.greenhouse\.io/[a-z0-9_-]+)"),
    ("lever", r"(jobs\.lever\.co/[a-z0-9_-]+)"),
    ("ashby", r"(jobs\.ashbyhq\.com/[A-Za-z0-9_-]+)"),
    ("dayforce", r"(jobs\.dayforcehcm\.com/[^\"'\s<]{0,40})"),
    ("ukg", r"([a-z0-9-]+\.ultipro\.(?:com|ca)|recruiting\d*\.ultipro)"),
    ("bamboohr", r"([a-z0-9-]+\.bamboohr\.com)"),
    ("jobvite", r"(jobs\.jobvite\.com/[a-z0-9_-]+)"),
    ("adp", r"(workforcenow\.adp\.com)"),
    ("phenom", r"(cdn\.phenompeople\.com)"),
    ("eightfold", r"([a-z0-9.-]+\.eightfold\.ai)"),
    ("njoyn", r"([a-z0-9-]+\.njoyn\.com)"),
    ("applytojob", r"([a-z0-9-]+\.applytojob\.com)"),
    ("clearcompany", r"([a-z0-9-]+\.hrmdirect\.com|clearcompany)"),
]
JOB_LINK = re.compile(r"(career|job|opportunit|emploi|carri|posting|openings|join)", re.I)


def scan(text: str, found: dict):
    for name, pattern in SIGNATURES:
        for m in re.findall(pattern, text, re.I):
            found.setdefault(name, set()).add(m if isinstance(m, str) else m[0])


def probe(entry):
    group, company, urls = entry
    found, notes = {}, []
    for url in urls:
        try:
            r = requests.get(url, headers=UA, timeout=25)
        except requests.RequestException as e:
            notes.append(f"{url} {type(e).__name__}")
            continue
        notes.append(f"{r.status_code} {r.url}")
        scan(r.url + " " + r.text, found)
        if found:
            break
        links = []
        for href in re.findall(r'href="([^"#]+)"', r.text):
            full = urljoin(r.url, href)
            if JOB_LINK.search(full) and full.startswith("http") and full not in links \
                    and not re.search(r"\.(css|js|png|jpg|svg|pdf)$", full):
                links.append(full)
        for link in links[:12]:
            try:
                r2 = requests.get(link, headers=UA, timeout=20)
            except requests.RequestException:
                continue
            scan(r2.url + " " + r2.text, found)
            if found:
                notes.append(f"via {urlparse(link).netloc}{urlparse(link).path[:40]}")
                break
        if found:
            break
    return group, company, {k: sorted(v)[:2] for k, v in found.items()}, notes[-1] if notes else ""


def main():
    with open(sys.argv[1], encoding="utf-8") as f:
        entries = json.load(f)
    with ThreadPoolExecutor(8) as pool:
        for group, company, platforms, note in pool.map(probe, entries):
            best = [k for k in ("workday", "avature", "successfactors") if k in platforms] or list(platforms)
            detail = " | ".join(platforms[best[0]]) if best else note
            print(f"{group[:12]:12} {company[:30]:30} {', '.join(best) or '-':20} {detail[:85]}")


if __name__ == "__main__":
    main()
