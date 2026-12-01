# Firefox Passive LinkedIn Capture Extension

Passively reads LinkedIn job postings **as you browse and expand them manually in Firefox**, and saves them straight into your local Seek and Employ database (`http://localhost:8000/api/capture`) ready for Gemini scoring.

- **Zero automated scraping or clicks** — makes zero network requests to LinkedIn.
- Deduplicates automatically by LinkedIn Job ID; if you click "See more" to expand a job description, it automatically updates the saved entry with the full text.

## Setup (30 seconds in Firefox)
1. Start your local Seek and Employ web server:
   ```powershell
   .\serve.ps1
   ```
2. In Firefox, open `about:debugging#/runtime/this-firefox`.
3. Click **Load Temporary Add-on...** and select `extensions/firefox_linkedin_capture/manifest.json`.
4. Browse `https://www.linkedin.com/jobs/` normally. A small floating pill appears at the bottom-right (`Save to Seek & Employ` + `Auto: ON/OFF`).
5. When done browsing, score your captured LinkedIn jobs with:
   ```powershell
   .\.venv\Scripts\python.exe run_daily.py --score-only
   ```
