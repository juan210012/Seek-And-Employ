"""Loads settings.yaml, sources.yaml, and optional .env from the project root."""

from __future__ import annotations

from pathlib import Path

import yaml

try:
    from dotenv import load_dotenv
except ImportError:  # optional during minimal installs
    load_dotenv = None

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def load_env(root: Path = PROJECT_ROOT) -> None:
    """Loads `.env` from the project root without overriding existing shell vars."""
    if load_dotenv is not None:
        env_file = root / ".env"
        if env_file.is_file():
            load_dotenv(env_file, override=False)


load_env()


def load_settings(path: Path | None = None) -> dict:
    """Relative paths in the file are resolved against the file's own folder."""
    path = Path(path or PROJECT_ROOT / "settings.yaml")
    with open(path, encoding="utf-8") as f:
        settings = yaml.safe_load(f)
    base = path.resolve().parent
    settings["database"] = str(_resolve(settings["database"], base))
    settings["resume"]["path"] = str(_resolve(settings["resume"]["path"], base))
    scoring = settings.setdefault("scoring", {})
    if scoring.get("prompt_template"):
        scoring["prompt_template"] = str(_resolve(scoring["prompt_template"], base))
    letter = settings.get("cover_letter") or {}
    if letter.get("sample_path"):
        letter["sample_path"] = str(_resolve(letter["sample_path"], base))
    return settings


def load_sources(path: Path | None = None) -> list[dict]:
    path = path or PROJECT_ROOT / "sources.yaml"
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f).get("sources", [])


def _resolve(p: str, base: Path = PROJECT_ROOT) -> Path:
    path = Path(p).expanduser()
    return path if path.is_absolute() else (base / path).resolve()
