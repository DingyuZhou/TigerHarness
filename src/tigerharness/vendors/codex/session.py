"""Which process is a Codex session, and its id (``session``)."""
# no logger: it reads what it is given; the journal logs what it decides.
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path, PurePosixPath

from tigerharness.journal import owner
from tigerharness.vendors.answers import Session

#: The session's id in its shells, its sub-agents' too (theirs is
#: ``CODEX_THREAD_ID``).
ID_ENV = "CODEX_SESSION_ID"
THREAD_ENV = "CODEX_THREAD_ID"
#: The first word of the program that Codex runs a command under in its own
#: sandbox, the first process of a process space of the command's own.
SANDBOX = "codex-linux-sandbox"


def session(process: owner.ProcStat, env: Mapping[str, str],
            proc_root: Path | None = None) -> Session | None:
    """By the process's name, else the script an npm install runs
    (``codex.js``). Trouble is a claim made in Codex's own sandbox, where
    that process ends with the command and nobody outside can look it up
    (the task would read as busy for ever), and one without an id under
    ``codex remote-control``, one process for many sessions."""
    path = owner.program_path(process, proc_root)
    if process.comm != "codex" and (path is None or path.stem != "codex"):
        return None
    argv, found = owner.argv_of(process.pid, proc_root), session_id(env)
    if argv and PurePosixPath(argv[0]).name == SANDBOX:
        return Session(found, trouble=(
            "this command runs in Codex's own sandbox, which hides the "
            "session from everybody else, so nobody could tell when its "
            "claim is over. Work the task in a session with that sandbox "
            "off (`codex --sandbox danger-full-access`: it may then run "
            "commands without asking, and the guard is what stands in its "
            "way), or let the drive timer do it"))
    if found is None and "remote-control" in argv:
        return Session(trouble=(
            f"pid {process.pid} is Codex's remote control, which hosts many "
            f"sessions, and nothing tells this one apart"))
    return Session(found)


def session_id(env: Mapping[str, str]) -> str | None:
    return env.get(ID_ENV, "").strip() or None


def helper(env: Mapping[str, str]) -> bool:
    """Whether *env* is a sub-agent's shell: its thread is not the
    session's own. Where no thread is named, no."""
    thread = env.get(THREAD_ENV, "").strip()
    return bool(thread) and thread != session_id(env)
