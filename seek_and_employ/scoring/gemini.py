"""Scores jobs, analyzes resumes, and writes cover letters with the Gemini API.

Uses the official `google-genai` SDK with `GEMINI_API_KEY` (or `GOOGLE_API_KEY`)
from the environment or a local `.env` file.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time

from .claude_cli import UsageLimitError
from .ollama import _check

log = logging.getLogger(__name__)

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
_LIMIT_HINTS = ("429", "resource_exhausted", "rate limit", "quota", "too many requests")
_DAILY_HINTS = ("perday", "per_day", "daily", "requestsperday")
_RETRY_DELAY_RE = re.compile(r"retry\s+(?:in|after)\s+(\d+(?:\.\d+)?)s", re.I)


_MINUTE_HINTS = ("perminute", "per_minute", "rpm", "retry in ", "retry after ")


class GeminiError(RuntimeError):
    """Raised when a Gemini API call fails."""


def resolve_api_key(api_key: str | None = None) -> str:
    key = (api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    if not key:
        raise GeminiError(
            "GEMINI_API_KEY is not set. Add GEMINI_API_KEY=your-key to a .env file in "
            "the project root (or set it in your shell environment)."
        )
    return key


class GeminiBackend:
    def __init__(self, model: str = DEFAULT_GEMINI_MODEL, timeout: int = 120,
                 api_key: str | None = None, client=None,
                 requests_per_minute: float | None = None, sleep_fn=time.sleep):
        self.model = model
        self.name = model
        self.timeout = timeout
        self._api_key = api_key
        self._client = client
        self._min_interval = (60.0 / float(requests_per_minute)) if requests_per_minute else 0.0
        self._sleep = sleep_fn
        self._pace_lock = threading.Lock()
        self._last_call = 0.0

    def _pace(self) -> None:
        if self._min_interval <= 0:
            return
        with self._pace_lock:
            now = time.monotonic()
            wait = self._min_interval - (now - self._last_call)
            if wait > 0 and self._last_call > 0:
                self._sleep(wait)
            self._last_call = time.monotonic()

    def _get_client(self):
        if self._client is not None:
            return self._client
        try:
            from google import genai
            from google.genai import types
        except ImportError as e:
            raise GeminiError(
                "google-genai is not installed. Run pip install -r requirements.txt."
            ) from e
        key = resolve_api_key(self._api_key)
        http_opts = types.HttpOptions(timeout=int(self.timeout * 1000))
        self._client = genai.Client(api_key=key, http_options=http_opts)
        return self._client

    def score(self, system_prompt: str, message: str, schema: dict) -> dict:
        """Returns a structured JSON object matching `schema`."""
        last_error: Exception | None = None
        for _ in range(2):
            text = self._generate(system_prompt, message, schema=schema, temperature=0.0)
            try:
                result = json.loads(text)
                _check(result, schema)
                return result
            except (ValueError, TypeError) as e:
                last_error = e
        raise GeminiError(f"Gemini returned invalid structured JSON after retry: {last_error}")

    def write(self, system_prompt: str, message: str) -> str:
        """Free-text reply (e.g. a cover letter)."""
        text = self._generate(system_prompt, message, schema=None, temperature=0.4).strip()
        if not text:
            raise GeminiError("Gemini returned an empty reply")
        return text

    def _generate(self, system_prompt: str, message: str, schema: dict | None,
                  temperature: float) -> str:
        client = self._get_client()
        config: dict = {
            "system_instruction": system_prompt,
            "temperature": temperature,
        }
        if schema is not None:
            config["response_mime_type"] = "application/json"
            config["response_json_schema"] = schema
        for attempt in range(2):
            self._pace()
            try:
                response = client.models.generate_content(
                    model=self.model,
                    contents=message,
                    config=config,
                )
                break
            except Exception as e:
                detail = str(e)
                low = detail.lower()
                if any(h in low for h in _LIMIT_HINTS):
                    is_daily = any(d in low for d in _DAILY_HINTS)
                    is_minute = any(m in low for m in _MINUTE_HINTS)
                    if is_minute and not is_daily and attempt == 0:
                        m = _RETRY_DELAY_RE.search(detail)
                        delay = min(float(m.group(1)) + 2.0, 65.0) if m else 30.0
                        log.info("Gemini per-minute rate limit hit; waiting %.0fs before retry...", delay)
                        self._sleep(delay)
                        continue
                    raise UsageLimitError(detail[:800]) from e
                raise GeminiError(f"Gemini API error: {detail[:600]}") from e
        text = getattr(response, "text", None) or ""
        if not text.strip():
            raise GeminiError("Gemini returned no text content")
        return text
