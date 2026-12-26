"""Which process is an opencode session, and its id (``session``).

``opencode run`` starts a server of its own, and the server the commands: the
nearest process called ``opencode`` above a command is that server, which
ends with the job. In a chat it is opencode's background service, one process
for many sessions, which stays when the chat is closed: the id tells the
sessions apart, but a claim made in a chat looks alive until the service ends.
"""
# no logger: it reads what it is given; the journal logs what it decides.
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from tigerharness.journal import owner
from tigerharness.vendors.answers import Session

#: A sub-agent's shells have the id of the sub-agent's own session here.
ID_ENV = "OPENCODE_SESSION_ID"


def session(process: owner.ProcStat, env: Mapping[str, str],
            proc_root: Path | None = None) -> Session | None:
    """By the process's name. (``opencode-pty``, between the server and a
    command, is no session.)"""
    if process.comm != "opencode":
        return None
    found = session_id(env)
    return Session(found, "" if found else (
        f"pid {process.pid} is opencode, which can host many sessions, and "
        f"{ID_ENV} does not say which one this is"))


def session_id(env: Mapping[str, str]) -> str | None:
    return env.get(ID_ENV, "").strip() or None
