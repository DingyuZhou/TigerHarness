"""What ``tigerharness init`` writes for opencode in a team's folder
(``setup``): ``opencode.json``, with the guard's plugin, for the sessions a
person opens there. A job does not read that file (``job.py``).

opencode finds ``AGENTS.md`` and the team's skills by itself. The team's
people may edit the file, so a refresh adds what is missing and leaves the
rest.
"""
# no logger: init prints what it returns.
from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tigerharness.vendors.answers import Refreshed

from . import guard, plugin

SETTINGS = "opencode.json"


def _entry(team: Path) -> dict[str, Any]:
    return {"package": str(plugin.folder()),
            "options": {"guard": guard.command(team)}}


def create(team: Path) -> list[Path]:
    path = team / SETTINGS
    if os.path.lexists(path):
        return []
    _write(path, {"plugins": [_entry(team)]}, None)
    return [path]


def refresh(team: Path, shown: Callable[[Path], str]) -> Refreshed:
    from tigerharness import init

    path = team / SETTINGS
    if create(team):
        return Refreshed(changes=[f"Wrote {shown(path)}, with the guard."])
    try:
        if path.is_symlink() or not path.is_file():
            raise ValueError("a link, or no file")
        before = path.read_text("utf-8")
        data = json.loads(before)
        plugins = data.get("plugins", [])
        others = [each for each in plugins if not _ours(each)]
        wanted = [_entry(team), *others]
        if plugins == wanted:
            return Refreshed()
        _write(path, {**data, "plugins": wanted}, before)
    except (OSError, ValueError, TypeError, AttributeError,
            init._ChangedUnderUs) as exc:
        return Refreshed(notes=[
            f"{shown(path)} was left as it is ({type(exc).__name__}): add "
            f"the guard to its \"plugins\" by hand: "
            f"{json.dumps(_entry(team))}"])
    return Refreshed(changes=[f"Put the guard into {shown(path)}."])


def _ours(entry: object) -> bool:
    """Whether *entry* is the guard's, also with another home's path."""
    package = entry.get("package") if isinstance(entry, dict) else entry
    return isinstance(package, str) and package.endswith(plugin.TAIL)


def _write(path: Path, data: Mapping[str, object],
           before: str | None) -> None:
    from tigerharness import init

    init._replace_file(path, json.dumps(data, indent=2) + "\n",
                       expected=before)


@dataclass(frozen=True)
class NoMemory:
    """opencode has no setting that loads a persona's notebook at a session's
    start. ``AGENTS.md`` tells the session to read it, which is enough."""

    path: Path
    status: str = "not-there"

    def said(self, where: str) -> str:
        return ""

    def note(self) -> str:
        return ""


def memory(team: Path, notebook: Path | None) -> NoMemory:
    return NoMemory(team / SETTINGS)


def loads(team: Path, notebooks: Sequence[Path]) -> str:
    return ""  # no setting of opencode's points at a notebook


def hears_stop(team: Path) -> bool:
    return False  # no `stop_hook`: a job hears it at its next journal command


def agent_note(name: str, text: str) -> str | None:
    return None  # opencode reads no persona file by itself


def leftovers(team: Path) -> list[str]:
    return []  # no older version wrote anything else
