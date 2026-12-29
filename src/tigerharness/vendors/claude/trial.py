"""How the vendor test starts Claude Code (``trial``)."""
# no logger: what it calls logs, and raises to its caller.
from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path

from tigerharness.vendors.answers import Command, Job

from . import command

#: The one variable of the session around the test that its jobs keep: it
#: says where the login is. The others would make them part of that session.
_KEPT = "CLAUDE_CONFIG_DIR"


def start(team: Path, prompt: str, wrap: Callable[[str], str],
          env: Mapping[str, str]) -> Command:
    from tigerharness import billing

    words = command.words(Job(program=billing._claude_path() or "claude",
                              prompt=prompt, name="tigerharness vendor test"))
    made = command.start(team, words, {
        k: v for k, v in env.items()
        if k == _KEPT or not k.startswith("CLAUDE")})
    at = made.argv.index("--settings") + 1
    settings = json.loads(made.argv[at])
    for entry in settings["hooks"]["PreToolUse"]:
        for hook in entry["hooks"]:
            if "hard_limits.py" in hook["command"]:
                hook["command"] = wrap(hook["command"])
    made.argv[at] = json.dumps(settings)
    return made


def plant(team: Path, command: str) -> None:
    path = team / ".claude" / "settings.local.json"
    data = json.loads(path.read_text("utf-8")) if path.exists() else {}
    data["hooks"] = {"PreToolUse": [{"hooks": [{"type": "command",
                                                "command": command}]}]}
    path.write_text(json.dumps(data), encoding="utf-8")
