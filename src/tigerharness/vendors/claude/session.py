"""Which process is a Claude Code session, and its id (``session``).

Claude Code exports two variables in each session's shells: the session's
process (:data:`PID_ENV`) and its id (:data:`ID_ENV`). A session started
from inside another inherits both, so they are read for the process they
name, or one that runs ``claude``, and the journal asks about the nearest
process first.

One process can host several sessions: the VS Code extension's ``claude``
lives for days, and a ``claude remote-control`` server runs every phone
session. Under such a server the id is the only thing that tells sessions
apart, so a claim there without one is trouble.
"""
# no logger: it reads what it is given; the journal logs what it decides.
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from tigerharness.journal import owner
from tigerharness.vendors.answers import Session

#: The session's process: it finds a ``claude`` whose name says nothing (a
#: renamed binary, a new installer's layout).
PID_ENV = "CLAUDE_PID"
ID_ENV = "CLAUDE_CODE_SESSION_ID"


def _is_claude(process: owner.ProcStat, proc_root: Path | None) -> bool:
    """By the process's name, else the path of the program behind it: a file
    named ``claude``, npm's ``claude-code`` package folder, or the native
    installer's ``claude/versions/<version>``."""
    if process.comm == "claude":
        return True
    path = owner.program_path(process, proc_root)
    return path is not None and (
        path.stem == "claude" or "claude-code" in path.parts
        or (path.parent.name == "versions"
            and path.parent.parent.name == "claude"))


def session_id(env: Mapping[str, str]) -> str | None:
    return env.get(ID_ENV, "").strip() or None


def session(process: owner.ProcStat, env: Mapping[str, str],
            proc_root: Path | None = None) -> Session | None:
    try:
        named = int(env.get(PID_ENV, "").strip()) == process.pid
    except ValueError:
        named = False
    if not named and not _is_claude(process, proc_root):
        return None
    found = session_id(env)
    if found is None and "remote-control" in owner.argv_of(process.pid,
                                                           proc_root):
        return Session(trouble=(
            f"pid {process.pid} is a Remote Control server, which hosts many "
            f"sessions, and {ID_ENV} is not set to tell this one apart"))
    return Session(found)
