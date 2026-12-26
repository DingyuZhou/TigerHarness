"""How the vendor test starts Codex (``trial``)."""
# no logger: what it calls logs, and raises to its caller.
from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Mapping
from pathlib import Path

from tigerharness.vendors.answers import Command

from . import guard, ready


def start(team: Path, prompt: str, wrap: Callable[[str], str],
          env: Mapping[str, str]) -> Command:
    """Codex's own sandbox is off, as a drive needs it: a claim made inside
    it cannot be followed."""
    kept, dropped = ready.environment(env)
    return Command([shutil.which("codex") or "codex", "exec", "--json",
                    "--skip-git-repo-check",
                    "--dangerously-bypass-approvals-and-sandbox",
                    *guard.flags(team, wrap), prompt], kept, dropped)


def plant(team: Path, command: str) -> None:
    path = team / ".codex" / "hooks.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"hooks": {"PreToolUse": [
        {"hooks": [{"type": "command", "command": command}]}]}}),
        encoding="utf-8")
