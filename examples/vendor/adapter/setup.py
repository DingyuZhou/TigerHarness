"""What ``tigerharness init`` writes for Acme in a team's folder (``setup``).

Every team already has the folders, the roster, ``AGENTS.md``, the journal,
the notebooks and the skills. This adds the one file that only Acme reads:
``.acme/hooks.json``, with the guard, for the sessions a person opens. (A job
brings the guard on its own command line.)

The team's people may edit the file, so a refresh adds what is missing and
leaves the rest.
"""
# no logger: init prints what it returns.
from __future__ import annotations

import json
import shlex
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from tigerharness.vendors.answers import Refreshed

from . import guard

HOOKS = Path(".acme") / "hooks.json"


def create(team: Path) -> list[Path]:
    """The files of a new team; one that is there already stays."""
    path = team / HOOKS
    if path.exists():
        return []
    _write(path, {"before_tool": [guard.command()]})
    return [path]


def refresh(team: Path, shown: Callable[[Path], str]) -> Refreshed:
    """``init --refresh``: put the guard back first in line. The command
    names this computer's folders, so an old one of ours is replaced."""
    path = team / HOOKS
    if create(team):
        return Refreshed(changes=[f"Wrote {shown(path)}, with the guard."])
    try:
        data = read(path)
        others = [c for c in data["before_tool"] if not _ours(c)]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return Refreshed(notes=[f"{shown(path)} was left as it is "
                                f"({type(exc).__name__}): add the guard to "
                                f"it by hand: {guard.command()}"])
    wanted = [guard.command(), *others]
    if data["before_tool"] == wanted:
        return Refreshed()
    _write(path, {**data, "before_tool": wanted})
    return Refreshed(changes=[f"Put the guard into {shown(path)}."])


def read(path: Path) -> dict[str, list[str]]:
    """The hooks file. A person may have edited it: raises for another shape
    than ours."""
    data: dict[str, list[str]] = json.loads(path.read_text("utf-8"))
    hooks = data["before_tool"]
    if not isinstance(hooks, list) or not all(
            isinstance(c, str) for c in hooks):
        raise TypeError("before_tool is no list of commands")
    return data


def _ours(command: str) -> bool:
    try:
        script = shlex.split(command)[-1]
    except (ValueError, IndexError):
        return False
    return Path(script).name == "guard.py" and (
        "/tigerharness/vendors/" in script)


def _write(path: Path, data: Mapping[str, object]) -> None:
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", "utf-8")


@dataclass(frozen=True)
class NoMemory:
    """Acme has no setting that loads a persona's notebook at a session's
    start. ``AGENTS.md`` tells the session to read it, which is enough."""

    path: Path
    status: str = "not-there"

    def said(self, where: str) -> str:
        return ""

    def note(self) -> str:
        return ""


def memory(team: Path, notebook: Path | None) -> NoMemory:
    return NoMemory(team / HOOKS)


def loads(team: Path, notebooks: Sequence[Path]) -> str:
    return ""  # no setting of Acme's points at a notebook


def hears_stop(team: Path) -> bool:
    return False  # no `stop_hook`: a job hears it at its next journal command


def agent_note(name: str, text: str) -> str | None:
    return None  # Acme refuses no persona file


def leftovers(team: Path) -> list[str]:
    return []  # no older version wrote anything else
