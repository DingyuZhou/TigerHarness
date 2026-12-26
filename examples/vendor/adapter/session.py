"""Which process is an Acme session (``session``).

The journal writes down which process holds a task, and later looks whether
that process still runs. It walks up from the claim's shell, and asks every
adapter about each process, so answer for your own program alone.
"""
# no logger: it reads what it is given; the journal logs what it decides.
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from tigerharness.journal import owner
from tigerharness.vendors.answers import Session

#: Acme puts the session's id here, in the shells it starts.
ID_ENV = "ACME_SESSION"


def session(process: owner.ProcStat, env: Mapping[str, str],
            proc_root: Path | None = None) -> Session | None:
    """By the process's name. For a tool that runs as a script of ``node``
    or ``bun``, ``owner.program_path(process, proc_root)`` is the script."""
    return Session(session_id(env)) if process.comm == "acme" else None


def session_id(env: Mapping[str, str]) -> str | None:
    """None for a tool that gives its sessions no id. When one process serves
    many sessions, their id is all that tells them apart: without one, answer
    ``Session(trouble="why")`` and the claim is refused."""
    return env.get(ID_ENV) or None
