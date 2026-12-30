"""Claude Code's session on a helper computer (``helper``): how it starts,
where it keeps its files, and what it says of the clone. The settings that
wall it in are :mod:`.sandbox`'s."""
# no logger: what it calls logs, and raises to its caller.
from __future__ import annotations

import re
import shutil
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from tigerharness import billing
from tigerharness.agent_sdk import AgentConfig
from tigerharness.helpers import github

from . import sandbox

#: Where Claude Code keeps its files, unless this says otherwise.
CLAUDE_DIR_ENV = "CLAUDE_CONFIG_DIR"
#: The sorter's flags beyond its system prompt and its turn: no tools at
#: all, no settings files (not even the user's: their skills and plugins
#: do not load), no MCP servers.
SORTER_ARGS = {"tools": "", "setting-sources": "", "strict-mcp-config": None}
#: Folders whose files the sandbox may keep a command from writing, at
#: any depth: on a Mac its rules match a name anywhere under the working
#: folder; on Linux it finds them three levels down (2.1.346 measured
#: ``.claude``'s settings, skills, agents, commands and hooks kept, and
#: placeholders for ``launch.json``, ``loop.md``, ``routines`` and the
#: like). The whole of ``.claude``, since what it keeps there changes with
#: Claude Code's version. More than it keeps is safe: the order then
#: starts from the older base.
KEPT_FOLDERS = (".claude", ".git", ".vscode", ".idea")
#: Files it may keep, at any depth: the sandbox runtime's own list, and
#: what a Claude Code session loads.
KEPT_FILES = (".mcp.json", ".gitconfig", ".gitmodules", ".bashrc",
              ".bash_profile", ".zshrc", ".zprofile", ".profile",
              ".ripgreprc", "claude.md", "claude.local.md", "agents.md")


def command(args: Sequence[str]) -> list[str]:
    """Raises FileNotFoundError when the program is not here."""
    claude = billing._claude_path()
    if claude is None:
        raise FileNotFoundError("claude is not on PATH")
    return [claude, *args]


#: What a person types to start the helper's loop, and the other words the
#: helper-loop skill goes by.
LOOP = "start the helper loop"
LOOP_WORDS = ("helper loop", "wait for work", "be a helper")


def again(args: Sequence[str]) -> list[str]:
    """*args*, with the words that start the loop when they lack them: the
    person may have typed those into the session. They come first, before
    an option that takes every word after it (``--allowedTools``). Without
    ``--session-id``: that session is there already, and Claude Code
    refuses to begin it a second time."""
    kept: list[str] = []
    for before, arg in zip(["", *args], args):
        if "--session-id" not in (before, arg.split("=")[0]):
            kept.append(arg)
    said = any(words in arg.lower() for arg in kept for words in LOOP_WORDS)
    return kept if said else [LOOP, *kept]


def start_env() -> dict[str, str]:
    """What a helper's session is started with, so that a lost connection
    does not end its work: by default Claude Code gives up a request after
    ten tries, about three minutes, its sub-agent ends in the middle of the
    order, and nothing wakes it. With its watchdog it tries on, about every
    half minute, and the work goes on by itself once the network is back
    (both measured in an open session of 2.1.346; the tries last nine
    hours or so)."""
    return {"CLAUDE_CODE_RETRY_WATCHDOG": "1",
            "CLAUDE_CODE_MAX_RETRIES": "1000"}


def folder(env: Mapping[str, str]) -> Path:
    """Claude Code's folder: the one its setting names, else the one in
    this login's home, as its password entry names it (setup opens that
    one to the sandbox)."""
    raw = env.get(CLAUDE_DIR_ENV, "").strip()
    return Path(raw).expanduser() if raw else github.real_home() / ".claude"


def record(claude: Path, session: str) -> list[Path]:
    """Claude Code's record of the session *session*: its transcript, and
    the folder its sub-agents' are in, in each project's folder."""
    if not session:
        return []
    try:
        projects = sorted((claude / "projects").iterdir())
    except OSError:
        return []
    return [p for project in projects
            for p in (project / f"{session}.jsonl", project / session)
            if p.exists()]


def notes(claude: Path, clone: Path) -> Path:
    """Claude Code's own place for the auto memory of *clone*, named after
    its path."""
    return claude / "projects" / re.sub(r"[^A-Za-z0-9]", "-",
                                        str(clone)) / "memory"


def keeps(path: str) -> bool:
    """Whether the sandbox may keep a command in a worktree from writing
    *path* (a path in the tree, ``/`` between its parts): case ignored,
    as a Mac's disk ignores it."""
    parts = path.lower().split("/")
    return (any(part in KEPT_FOLDERS for part in parts)
            or parts[-1] in KEPT_FILES)


def kept(home: Path) -> list[Path]:
    """The folders and files under *home* that hold Claude Code itself, or
    that the deny rules keep from a session."""
    return [home / ".local" / "share" / "claude",
            *(home / k.split("/**")[0] for k in sandbox.HOME_KEPT)]


def worktree(data: dict[str, Any]) -> str:
    """The setting that *data*, a clone's settings, lack to start an
    order's worktree from the clone's own HEAD; "" when they have it."""
    wanted = sandbox.WORKTREE["baseRef"]
    found = data.get("worktree")
    if isinstance(found, dict) and found.get("baseRef") == wanted:
        return ""
    return f"`worktree.baseRef` \"{wanted}\""


def warnings(claude: Path) -> list[str]:
    """What setup says of the sandbox on this computer, in sentences."""
    said = [f"{claude / name} is not kept from a session's edits, "
            f"as its name has more than letters, digits, ., _ and -: "
            f"rename it, and run setup again."
            for name in sandbox.odd_files_in(claude)]
    said += [f"{problem}: Claude Code's sandbox is weaker in this clone."
             for problem in sandbox.problems(user=claude / "settings.json")]
    lacking = sandbox.missing_tools(sys.platform.startswith("linux"),
                                    shutil.which)
    if lacking:
        said.append(
            f"Claude Code's sandbox needs {' and '.join(lacking)} "
            f"here, which this computer lacks: install bubblewrap and "
            f"socat, or Claude Code will not start in this clone.")
    return said


def sorter(rules: str, model: str | None = None) -> AgentConfig:
    """In plan mode, with :data:`SORTER_ARGS`; *rules* replace Claude
    Code's own system prompt."""
    return AgentConfig(name="sorter", model=model, instructions=rules,
                       max_turns=1, extra={
                           "permission_mode": "plan",
                           "cli_args": dict(SORTER_ARGS)})
