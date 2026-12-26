"""The team's limit on tasks worked at once, for the sessions that work by
themselves: workers and drives together never work more tasks than
``journal parallel`` says (:mod:`tigerharness.journal.board`; the Operator,
2026-12-26).

``journal claim`` asks :func:`full` under the journal's claim lock, so two
sessions that claim at the same moment cannot pass the limit; ``worker
wait`` asks it at each look, and names no task while the limit is reached.
A task that a session the Operator opened holds does not count, nor is its
claim refused: the limit is on what runs with nobody watching.
"""
from __future__ import annotations

import logging
from pathlib import Path

from . import board
from . import owner as _owner
from .paths import JournalPaths
from .sweep import SweepResult

log = logging.getLogger("tigerharness.journal.limit")

#: The most bytes read of a process's control group.
CGROUP_MAX = 65536


def in_own_unit(pid: int | str, root: Path) -> bool | None:
    """Whether the process *pid* runs in a worker server's or a drive's
    unit, by its control group (systemd puts every process of a unit in a
    folder named after it, and no variable moves one out); None when that
    cannot be read."""
    from tigerharness import drive_timer, vendors

    try:
        with open(root / str(pid) / "cgroup", "rb") as handle:
            text = handle.read(CGROUP_MAX).decode("utf-8", "replace")
    except OSError:
        return None
    prefixes = (drive_timer.UNIT_PREFIX,
                *(w.prefix for w in vendors.having("workers")))
    return any(part.startswith(prefixes)
               and part.endswith(".service")
               for line in text.splitlines() for part in line.split("/"))


def worked(result: SweepResult, proc_root: Path | None = None) -> list[str]:
    """The ids of the tasks workers and drives work on now: the busy ones
    whose owner runs in such a unit, and those where that cannot be told
    (a limit must hold then too)."""
    root = _owner._root(proc_root)
    found = []
    for status in result.in_progress_busy:
        assert status.owner is not None  # a busy task has one
        if (status.id in result.owner_unknown
                or in_own_unit(status.owner.pid, root) is not False):
            found.append(status.id)
    return found


def full(paths: JournalPaths, result: SweepResult) -> int:
    """The team's limit when workers and drives work that many tasks (or
    more) already, else 0. Raises :class:`~tigerharness.journal.board.BoardError`
    when the setting cannot be used."""
    limit = board.read_parallel(paths)[0]
    return limit if len(worked(result)) >= limit else 0
