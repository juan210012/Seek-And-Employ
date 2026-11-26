"""Scores with Claude Code in headless mode (`claude -p`), signed in with a Claude
subscription, so usage counts against the plan's limits instead of API billing."""

from __future__ import annotations

import atexit
import glob
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


class UsageLimitError(RuntimeError):
    """The model or subscription's usage/rate limit was hit; stop and resume on a later run."""


_LIMIT_HINTS = ("usage limit", "rate limit", "limit reached", "limit will reset", "429")


def find_cli(configured: str | None = None) -> str:
    candidates = [configured, shutil.which("claude"),
                  str(Path.home() / ".claude/local/claude"),
                  str(Path.home() / ".claude/local/claude.exe"),
                  str(Path.home() / ".local/bin/claude"),
                  str(Path.home() / ".local/bin/claude.exe")]
    # The VS Code extension bundles the CLI; take the newest installed version.
    for ext_pattern in (
        ".vscode/extensions/anthropic.claude-code-*/resources/native-binary/claude",
        ".vscode/extensions/anthropic.claude-code-*/resources/native-binary/claude.exe",
    ):
        candidates += sorted(
            glob.glob(str(Path.home() / ext_pattern)),
            key=os.path.getmtime, reverse=True,
        )
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    raise FileNotFoundError(
        "Claude Code CLI not found. Install it (https://claude.com/claude-code) or "
        "set scoring.claude_cli_path in settings.yaml."
    )


class ClaudeCLIBackend:
    def __init__(self, model: str = "sonnet", timeout: int = 240, cli_path: str | None = None):
        self.model = model
        self.timeout = timeout
        self.cli = find_cli(cli_path)
        # Run from an empty directory so no project CLAUDE.md or settings get loaded.
        self.workdir = tempfile.mkdtemp(prefix="seek-and-employ-claude-")
        atexit.register(shutil.rmtree, self.workdir, True)
        self.env = os.environ.copy()
        # An API key would take precedence over the subscription login and bill the API.
        self.env.pop("ANTHROPIC_API_KEY", None)
        self.env.pop("ANTHROPIC_AUTH_TOKEN", None)

    def score(self, system_prompt: str, message: str, schema: dict) -> dict:
        data = self._run(system_prompt, message, ["--json-schema", json.dumps(schema)])
        result = data.get("structured_output")
        if result is None:
            result = json.loads(data.get("result") or "null")
        if not isinstance(result, dict):
            raise RuntimeError("claude returned no structured output")
        return result

    def write(self, system_prompt: str, message: str) -> str:
        """Free-text reply (e.g. a cover letter)."""
        text = (self._run(system_prompt, message, []).get("result") or "").strip()
        if not text:
            raise RuntimeError("claude returned an empty reply")
        return text

    def _run(self, system_prompt: str, message: str, extra: list[str]) -> dict:
        cmd = [
            self.cli, "-p",
            "--output-format", "json",
            "--model", self.model,
            "--tools", "",
            "--no-session-persistence",
            "--strict-mcp-config",
            "--setting-sources", "",
            "--system-prompt", system_prompt,
            *extra,
        ]
        try:
            proc = subprocess.run(cmd, input=message, capture_output=True, text=True,
                                  timeout=self.timeout, cwd=self.workdir, env=self.env)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"claude timed out after {self.timeout}s") from None

        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError:
            detail = (proc.stderr or proc.stdout).strip()[-500:]
            self._raise_if_limited(detail, None)
            raise RuntimeError(f"claude exited {proc.returncode}: {detail}") from None

        if data.get("is_error") or data.get("subtype") != "success":
            detail = str(data.get("result") or data.get("subtype"))
            self._raise_if_limited(detail, data.get("api_error_status"))
            raise RuntimeError(f"claude error: {detail[:500]}")
        return data

    @staticmethod
    def _raise_if_limited(detail: str, status):
        if status == 429 or any(h in detail.lower() for h in _LIMIT_HINTS):
            raise UsageLimitError(detail[:300])
