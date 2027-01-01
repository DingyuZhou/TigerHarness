"""The worker's ``Stop`` hook: a waiting session that ends its turn with
nothing left to wake it is told so, once.

    python3 -I worker_stop.py <team root> || true

A worker's chat sleeps between tasks: only the end of its background
``worker wait`` (:mod:`tigerharness.worker_wait`) wakes it. On 2026-12-25 one
took that end's notice for its own writing, ended its turn with no wait
running, and sat for nine and a half hours beside waiting tasks. So when a
session ends its turn and holds no task, no wait runs below it
(:func:`idle`), this hook answers "block" with :data:`WORDS`, fixed words
that say what to do; the ``worker`` skill announces them.

**Bounded.** Claude Code marks the end of a turn this hook has already kept
going (``stop_hook_active``): that one always passes, so a session is told
once a turn at most. A wait's end starts a new turn, so :data:`WORDS` keep
the skill's stops too: a wait that fails each time is not started for ever. What is idle after
that, the drive timer's check says (:mod:`tigerharness.worker_check`).

**Whom it leaves alone**: a session that never waited for work (no seat
belt verdict ``passed``: the Operator may only be talking there), one refused
for good (its skill says stop), one that holds a task, a helper's own end
(another event), and any session when something cannot be told. It fails
open: a hook that breaks lets the turn end. ``|| true`` in the command
(:func:`tigerharness.worker.stop_command`) is part of that: for this event
exit 2 means "go on", and ``python`` exits 2 for a file that is gone, as it
is after an undone update under a running server.
"""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

if TYPE_CHECKING:
    from .worker_session import Session

log = logging.getLogger("tigerharness.vendors.claude.worker_stop")

WORDS = """\
The worker's stop check: this session holds no task and no `tigerharness \
worker wait` runs in it, so nothing would wake it again. If a wait ended (its \
notice, a <task-notification>, is real and never your own writing), read its \
output file and do what its last line says, as the `worker` skill's step \
2 has it. If none ended, start the wait again: step 1. End your turn as \
before, with no new wait, if a command's line or step 2 says to stop (a wait \
that failed with an error is such a stop), the Operator told you to start no \
wait, or you wait for their answer here."""


def waits(team_dir: Path, session: Session) -> bool:
    """Whether a ``worker wait`` runs below *session* of the team at
    *team_dir*. Raises :class:`tigerharness.worker_session.Unknown`."""
    from tigerharness.journal import owner
    from tigerharness.vendors.claude import worker, worker_check
    from tigerharness.vendors.claude import worker_end as we

    root = owner._root(None)
    procs = we._list(root, worker.unit_name(team_dir))
    return any(worker_check._waits(root, pid) is not None
               and we._below(procs, pid, session.pid) for pid in procs)


def idle(team_dir: Path) -> bool:
    """Whether the worker session this process runs below has nothing to
    wake it (module docstring). Raises
    :class:`tigerharness.worker_session.NotAWorker` and
    :class:`~tigerharness.worker_session.Unknown`."""
    from tigerharness.journal.paths import JournalPaths
    from tigerharness.vendors.claude import worker_session as ws
    from tigerharness.vendors.claude import worker_wait as ww

    team_dir = Path(team_dir).resolve()
    session = ws.find(team_dir)
    if (ws.belt(team_dir, session) != ws.PASSED
            or ws.refused(team_dir, session)):
        return False
    if waits(team_dir, session):
        return False
    return ww.holding(JournalPaths(team_dir / "journal"), session) is None


def main(argv: list[str] | None = None, stdin: TextIO | None = None,
         stdout: TextIO | None = None) -> int:
    """The hook. Exit 0 always; "block" only as the module docstring says."""
    argv = sys.argv[1:] if argv is None else argv
    try:
        event = json.load(stdin or sys.stdin)
        if event.get("stop_hook_active") or "agent_id" in event:
            return 0
        if not idle(Path(argv[0])):
            return 0
    except Exception as exc:  # cannot be told: the turn ends
        log.warning("worker stop: whether a wait runs cannot be told (%s); "
                    "the turn ends", type(exc).__name__)
        return 0
    print(json.dumps({"decision": "block", "reason": WORDS}),
          file=stdout or sys.stdout)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
