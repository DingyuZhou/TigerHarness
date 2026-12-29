"""How the vendor test starts Codex (``trial``)."""
# no logger: what it calls logs, and raises to its caller.
from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path

from tigerharness.vendors.answers import Command, Job

from . import command


def start(team: Path, prompt: str, wrap: Callable[[str], str],
          env: Mapping[str, str]) -> Command:
    return command.start(team, command.words(Job(
        program=str(command.program() or "codex"), prompt=prompt,
        name="tigerharness vendor test")), env, wrap)


def plant(team: Path, command: str) -> None:
    path = team / ".codex" / "hooks.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"hooks": {"PreToolUse": [
        {"hooks": [{"type": "command", "command": command}]}]}}),
        encoding="utf-8")
