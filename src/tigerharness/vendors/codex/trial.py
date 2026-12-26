"""How the vendor test starts Codex (``trial``).

Codex has no drives yet, so this is the command line one would have today:
the guard as it is, with nothing that translates Codex's calls for it."""
# no logger: what it calls logs, and raises to its caller.
from __future__ import annotations

import json
import shlex
import shutil
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

from tigerharness import hard_limits
from tigerharness.agent_sdk.backends.codex_exec import _TOOLS_OFF_ARGV
from tigerharness.vendors.answers import Command


def start(team: Path, prompt: str, wrap: Callable[[str], str],
          env: Mapping[str, str]) -> Command:
    """The sandbox is off, as a drive needs it (a claim made inside it
    cannot be followed), and every hook Codex loads is trusted: it has no
    flag that trusts one."""
    guard = wrap(shlex.join([
        sys.executable, "-I", str(Path(hard_limits.__file__).resolve()),
        "--team-dir", str(team)]))
    # A JSON string is a TOML one too.
    hook = (f"hooks.PreToolUse=[{{hooks=[{{type=\"command\","
            f"command={json.dumps(guard)},timeout=30}}]}}]")
    return Command([shutil.which("codex") or "codex", "exec", "--json",
                    "--skip-git-repo-check", "--ignore-user-config",
                    "--dangerously-bypass-approvals-and-sandbox",
                    "--dangerously-bypass-hook-trust", "-c", hook,
                    *_TOOLS_OFF_ARGV, prompt], dict(env))


def plant(team: Path, command: str) -> None:
    path = team / ".codex" / "hooks.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"hooks": {"PreToolUse": [
        {"hooks": [{"type": "command", "command": command}]}]}}),
        encoding="utf-8")
