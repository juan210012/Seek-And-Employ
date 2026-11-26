"""Objects the web pages share. Tests swap `db` and `store` for temporary ones."""

from __future__ import annotations

from pathlib import Path

from fastapi.templating import Jinja2Templates

from ..db import Database
from ..settings_store import SettingsStore
from .icons import ICONS
from .reporting import STAGES

store = SettingsStore()
db = Database(store.load()["database"])
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.globals.update(ICONS=ICONS, STAGES=STAGES)


def cfg() -> dict:
    """Current settings; edits to settings.yaml are picked up without a restart."""
    return store.load()
