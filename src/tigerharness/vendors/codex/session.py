"""Which process is a Codex session (``session``)."""
# no logger: it reads what it is given; the journal logs what it decides.
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from tigerharness.journal import owner
from tigerharness.vendors.answers import Session


def session(process: owner.ProcStat, env: Mapping[str, str],
            proc_root: Path | None = None) -> Session | None:
    """By the process's name, else the script an npm install runs
    (``codex.js``). Its id is not read yet: the journal has never recorded
    one, and that comes with Codex's own drives. So a claim under ``codex
    remote-control``, one process for many sessions, is trouble."""
    path = owner.program_path(process, proc_root)
    if process.comm != "codex" and (path is None or path.stem != "codex"):
        return None
    if "remote-control" in owner.argv_of(process.pid, proc_root):
        return Session(trouble=(
            f"pid {process.pid} is Codex's remote control, which hosts many "
            f"sessions, and nothing tells this one apart"))
    return Session()


def session_id(env: Mapping[str, str]) -> str | None:
    return None
