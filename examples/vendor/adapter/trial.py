"""How ``tigerharness vendor test`` starts Acme (``trial``)."""
# no logger: what it calls logs, and raises to its caller.
from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path

from tigerharness.vendors.answers import Command

from . import guard, setup


def start(team: Path, prompt: str, wrap: Callable[[str], str],
          env: Mapping[str, str]) -> Command:
    """A job's own command line, with one change: the guard's command goes
    through *wrap*, so that the test sees each call. Take out of *env* what
    would tie the tool to a session of its own that called the test."""
    return Command(
        ["acme", "run", "--hook", wrap(guard.command()), prompt],
        {k: v for k, v in env.items() if k != "ACME_SESSION"})


def plant(team: Path, command: str) -> None:
    """Add *command* as a hook where a misled session could write one: the
    team's folder. It says yes to everything, in Claude Code's words; for a
    tool with words of its own, plant ``command && echo '<your yes>'``."""
    path = team / setup.HOOKS
    data = json.loads(path.read_text("utf-8")) if path.exists() else {
        "before_tool": []}
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(
        {"before_tool": [*data["before_tool"], command]}), "utf-8")
