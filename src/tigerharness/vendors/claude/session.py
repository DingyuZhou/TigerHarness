"""Which process is a Claude Code session, and its id (``session``)."""
# no logger: what it calls logs, and raises to its caller.
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from tigerharness.journal import owner
from tigerharness.vendors.answers import Session


def session(process: owner.ProcStat, env: Mapping[str, str],
            proc_root: Path | None = None) -> Session | None:
    if (process.pid != owner._env_pid(env)
            and owner.agent_name(process, proc_root) != "claude"):
        return None
    found = env.get(owner.SESSION_ID_ENV, "").strip() or None
    if found is None and owner._is_remote_control(process, proc_root):
        return Session(trouble=owner.no_session_id(process.pid))
    return Session(found)
