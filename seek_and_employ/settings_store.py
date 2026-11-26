"""Edits settings.yaml from the web UI without losing its comments or layout."""

from __future__ import annotations

from io import StringIO
from pathlib import Path

import yaml
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq

from .config import PROJECT_ROOT, load_settings

REQUIRED_KEYS = ("database", "resume", "scoring", "candidate", "location", "priority")


class SettingsError(ValueError):
    pass


def _yaml() -> YAML:
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096
    y.indent(mapping=2, sequence=4, offset=2)
    y.representer.add_representer(
        type(None), lambda r, _: r.represent_scalar("tag:yaml.org,2002:null", "null"))
    return y


def validate(text: str) -> dict:
    """Parses settings text and checks the parts the app can't run without."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise SettingsError(f"Not valid YAML: {e}") from e
    if not isinstance(data, dict):
        raise SettingsError("Settings must be a set of key: value pairs.")
    missing = [k for k in REQUIRED_KEYS if k not in data]
    if missing:
        raise SettingsError(f"Missing required sections: {', '.join(missing)}")
    if not (data.get("resume") or {}).get("path"):
        raise SettingsError("resume.path is required.")
    return data


def sync_list(seq: CommentedSeq, items: list) -> None:
    """Makes seq hold `items`, editing in place so the comments between entries
    survive. ruamel keeps each comment on the entry before it, so a deleted
    entry hands its comment to the one above."""
    keep = set(items)
    for i in reversed(range(len(seq))):
        if seq[i] not in keep:
            comment = seq.ca.items.pop(i, None)
            del seq[i]
            if comment and i > 0 and (i - 1) not in seq.ca.items:
                seq.ca.items[i - 1] = comment
    have = set(seq)
    for item in items:
        if item in have:
            continue
        last = len(seq) - 1
        trailing = seq.ca.items.pop(last, None) if seq else None
        seq.append(item)
        if trailing:
            seq.ca.items[len(seq) - 1] = trailing
        have.add(item)


class SettingsStore:
    def __init__(self, path: Path | str = PROJECT_ROOT / "settings.yaml"):
        self.path = Path(path)
        self._cache: tuple[float, dict] | None = None

    @property
    def root(self) -> Path:
        return self.path.resolve().parent

    def load(self) -> dict:
        """Parsed settings, re-read whenever the file changes on disk."""
        mtime = self.path.stat().st_mtime
        if not self._cache or self._cache[0] != mtime:
            self._cache = (mtime, load_settings(self.path))
        return self._cache[1]

    def raw(self) -> str:
        return self.path.read_text(encoding="utf-8")

    def write_raw(self, text: str) -> None:
        validate(text)
        self._write(text)

    def update(self, changes: dict[str, object]) -> None:
        """changes: {"scoring.model": "opus", "location.allowed_places": [...]}.
        None deletes the key. Unchanged values aren't touched."""
        y = _yaml()
        doc = y.load(self.raw())
        for dotted, value in changes.items():
            *parents, key = dotted.split(".")
            node = doc
            for part in parents:
                if part not in node or node[part] is None:
                    node[part] = CommentedMap()
                node = node[part]
            if value is None:
                node.pop(key, None)
            elif isinstance(value, list) and isinstance(node.get(key), CommentedSeq):
                if list(node[key]) != value:
                    sync_list(node[key], value)
            elif node.get(key) != value:
                old = node.get(key)
                # Keep a folded (>-) or literal (|) block style for long text.
                if isinstance(value, str) and isinstance(old, str) and type(old) is not str:
                    value = type(old)(value)
                node[key] = value
        out = StringIO()
        y.dump(doc, out)
        validate(out.getvalue())
        self._write(out.getvalue())

    def _write(self, text: str) -> None:
        tmp = self.path.with_suffix(".yaml.tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(self.path)
        self._cache = None
