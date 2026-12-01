# Seek and Employ

Seek and Employ scrapes job postings from ~100 Canadian employers' career sites, stores them in a local SQLite database, and uses **Google Gemini** (or optional Claude / local Ollama models) to:

- **Score jobs against your resume** (0–100 fit score, strengths, gaps, work mode, language requirements, and apply-next priority);
- **Analyze your resume** overall or tailored to a specific job posting (score, missing ATS keywords, concrete bullet rewrites);
- **Draft tailored cover letters** as `.docx` files modeled on your own writing sample;
- **Track your applications** across stages and export a CSV job-search log.

Everything stays local on your computer except the resume/job text sent to the AI model you configure. Sensitive files (`.env`, resumes, cover letters, `jobs.db`, logs) are gitignored by default.

---

## Requirements

- **Windows, macOS, or Linux**
- **Python 3.11 or newer** (3.12 recommended; on Windows: `winget install Python.Python.3.12`)
- **A Gemini API key** — create one in [Google AI Studio](https://aistudio.google.com/apikey) (free tier available for `gemini-2.5-flash`)
- **Optional:**
  - [Claude Code CLI](https://claude.com/claude-code) if you prefer scoring or writing cover letters with Claude (`scoring.backend: claude_cli`)
  - [Ollama](https://ollama.com) if you want to route lower-priority jobs to a free local model

---

## Quick Start (Windows PowerShell)

1. **Set up the Python environment and install dependencies:**
   ```powershell
   .\setup.ps1
   ```
   This finds Python 3.11+, creates `.venv`, installs `requirements.txt`, copies `.env.example` to `.env`, and runs the test suite.

2. **Add your Gemini API key:**
   Open `.env` (gitignored, never committed) and paste your key:
   ```env
   GEMINI_API_KEY=your_api_key_here
   ```

3. **Start the local web app:**
   ```powershell
   .\serve.ps1
   ```
   Open **http://localhost:8000** in your browser.

> **macOS / Linux:** Run `./setup.sh`, add `GEMINI_API_KEY` to `.env`, then run `./serve.sh`.

---

## Make It Yours

Before your first full scrape and scoring run, customize these settings (most can be edited directly in the web UI):

| # | What | Where | Why it matters |
|---|---|---|---|
| 1 | **Upload your resume** (`.pdf`, `.docx`, `.md`, or `.txt`) | **Profile** page (`http://localhost:8000/profile`) | Used for every job fit score, resume analysis, and cover letter. |
| 2 | **About you:** languages, location, remote/hybrid preference, target roles, salary, deal-breakers | **Profile** page | Included in the Gemini scoring prompt and shapes every score. |
| 3 | **Your area:** cities you'd commute to | **Settings › General › Your area** (`location.allowed_places` in `settings.yaml`) | Jobs strictly outside these cities (with no remote mention) are pre-filtered before AI scoring. |
| 4 | **Priority keywords:** target job titles and resume skills | **Settings › Priority keywords** (`priority:` in `settings.yaml`) | Determines which jobs are scored first (`high`, `medium`, `low`). |
| 5 | **AI model & backend** | **Settings › General › Scoring engine** (`scoring:` in `settings.yaml`) | Defaults to `gemini` with `gemini-3.5-flash-lite`. Switch to `gemini-3.5-flash`, `gemini-2.5-flash`, `gemini-2.5-pro`, or `claude_cli` anytime. |
| 6 | **Employers:** career sites to scrape | `sources.yaml` | Set `enabled: false` on any employer you don't want to track. |
| 7 | **Sample cover letter** | **Settings › Cover letter** | Enables one-click tailored cover letters on every job page. |

> **Tip:** Replace the example Toronto / Project Manager placeholders in `settings.yaml` with your own profile and keywords before your first scoring run.

---

## Using Gemini for Resume & Job Analysis

### 1. Analyze Your Resume with Gemini

**In the Web UI:**
1. Open **http://localhost:8000/profile**.
2. Upload your resume (`.pdf`, `.docx`, `.md`, or `.txt`).
3. Click **Analyze resume with AI** to get an overall score (0–100), strengths, top improvements, missing ATS keywords, and before/after bullet rewrites.

**From the Command Line:**
```powershell
# Analyze your active resume against your target roles in settings.yaml
.\.venv\Scripts\python.exe tools\analyze_resume.py

# Analyze a specific file
.\.venv\Scripts\python.exe tools\analyze_resume.py --resume resumes\resume.pdf

# Tailor feedback specifically to a scraped job posting (by job ID from the web UI URL)
.\.venv\Scripts\python.exe tools\analyze_resume.py --job-id 42

# Use Gemini 2.5 Pro for deeper analysis or output raw JSON
.\.venv\Scripts\python.exe tools\analyze_resume.py --model gemini-2.5-pro --json
```

### 2. Scrape Jobs & Score Fit with Gemini

Test a single employer first:
```powershell
.\.venv\Scripts\python.exe run_daily.py --source "BMO"
```

Run all enabled sources and score new postings with Gemini:
```powershell
.\.venv\Scripts\python.exe run_daily.py
```

Useful flags:
```powershell
# Scrape only (no AI calls)
.\.venv\Scripts\python.exe run_daily.py --scrape-only

# Score up to 25 unscored jobs with Gemini
.\.venv\Scripts\python.exe run_daily.py --score-only --limit 25

# Score or rescore specific job IDs
.\.venv\Scripts\python.exe run_daily.py --score-only --job-ids 12,40

# Score only a specific routing lane (primary | local)
.\.venv\Scripts\python.exe run_daily.py --score-only --lane primary
```

### 3. Generate Tailored Cover Letters with Gemini

1. Upload a sample cover letter in **Settings › Cover letter** (choose `gemini-2.5-flash` or `gemini-2.5-pro`).
2. Open any job in the web UI and click **Write cover letter**.
3. Seek and Employ drafts a one-page `.docx` tailored strictly to facts from your resume and sample letter.

---

## How Fit Scoring Works

Each job receives a structured 0–100 score from Gemini:

| Score | Band | Meaning |
|---|---|---|
| 85–100 | `strong` | Core work clearly matches; apply now |
| 70–84 | `good` | Competitive; address minor gaps in cover letter/interview |
| 55–69 | `possible` | Real partial match |
| 40–54 | `stretch` | Significant gaps in core requirements |
| 0–39 | `poor` | Different track or seniority mismatch |

Every score also extracts a concise summary, up to 4 strengths, up to 4 gaps, `work_mode` (`remote` / `hybrid` / `onsite`), `location_fit`, `french_requirement`, `seniority_fit`, and `stated_closing_date`.

### Optional: Local Model Routing with Ollama

To score `low`-priority jobs locally without API calls:
1. Install [Ollama](https://ollama.com) and pull a model (e.g. `ollama pull gpt-oss:20b`).
2. In `settings.yaml`, set `scoring.routing.low: local` (and optionally `medium: local`).
3. After your primary model has scored 40+ jobs, calibrate the local model's scale with:
   ```powershell
   .\.venv\Scripts\python.exe tools\eval_local.py gpt-oss:20b --think low
   ```

---

## Privacy & Git Hygiene

`.gitignore` automatically excludes sensitive and local-only data so it is never committed:
- `.env` and `.env.*` (API keys)
- `resumes/*` (except `.keep`)
- `cover_letters/*` (except `.keep`)
- `extras/*.md` personal context files (only `extras/AI Context Profile - TEMPLATE.md` is tracked)
- `jobs.db`, `*.db-wal`, `*.db-shm`, `job-search-log-*.csv`, `logs/*`, and `scoring_prompt.md`

---

## Development & Tests

Run the full test suite:
```powershell
.\.venv\Scripts\python.exe -m pytest
```

### Adding New Employers
- Probe a company's careers URL to detect its ATS platform:
  ```powershell
  .\.venv\Scripts\python.exe tools\find_platform.py companies.json
  ```
- Supported platforms: `workday`, `successfactors_rss`, `successfactors_search`, `successfactors_unify`, `avature`, `lever`, `ibm`, `taleo`, `adp_wfn`, `ukg`, `gcjobs`.
- New scrapers live in `seek_and_employ/scrapers/` (subclass `BaseScraper`, decorate with `@register("<type>")`, and import in `seek_and_employ/scrapers/__init__.py`).
- See `PLATFORMS.md` for additional researched Canadian employers.
