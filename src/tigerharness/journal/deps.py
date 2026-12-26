"""Tasks that wait for other tasks (``after`` in ``status.json``).

A pending task whose ``after`` names other tasks starts only once every
one of them is **done and was not aborted**: when the board works several
tasks at once (:mod:`tigerharness.journal.board`), creation order alone
no longer keeps a later task from starting beside the one it builds on.
``journal new --after <id>`` sets it; ``journal after`` changes it on a
pending task. A claim drops it: once a task has started, the wait is over.
A task at work waits for another's job by going back to pending with a list
(``journal release --after <id>``); the claim that starts it again says
where each job's note is (:func:`note_of`).

A named task is in one of these states (:func:`dep_state`):

- ``done`` -- finished: the wait on it is over;
- ``aborted`` -- closed by ``journal abort`` without finishing. Its work
  never happened, so a task waiting on it never starts; ``journal abort``
  names those tasks, and ``journal after <id> --clear`` lifts the wait;
- ``pending``, ``in_progress``, ``paused``, ``blocked``, ``needs_input``
  -- not yet;
- ``missing`` -- no such task in this journal (a task folder deleted by
  hand); the waiting task never starts;
- ``unreadable`` -- its ``status.json`` cannot be read.

A wait that can never end (:data:`NEVER`, :func:`never`) needs a person:
the drive timer's gate fails on one when nothing else is due
(:mod:`tigerharness.journal.due`).

Every id is checked when it is set (:func:`check_new_after`): it must name
a task of this journal, not the task itself, and must not close a loop
(a task that, through its own ``after``, waits for the one being set).
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

from tigerharness.journal.ids import is_safe_task_id, slugify
from tigerharness.journal.models import (
    ABORTED_PREFIX,
    JournalModelError,
    State,
    Status,
    read_status,
)
from tigerharness.journal.paths import JournalPaths

log = logging.getLogger("tigerharness.journal.deps")

DONE = "done"
ABORTED = "aborted"
MISSING = "missing"
UNREADABLE = "unreadable"
#: States after which a waiting task can never start by itself.
NEVER = frozenset({ABORTED, MISSING, UNREADABLE})


class DepError(ValueError):
    """An ``after`` list that cannot be set; the message says why."""


def _where(paths: JournalPaths, task_id: str) -> Path | None:
    """The ``status.json`` of *task_id* in this journal, whichever tray it
    is in, or None (an id that is not a safe task id included: it names
    no task, and must never be joined to a path)."""
    if not is_safe_task_id(task_id):
        return None
    for folder in (paths.active, paths.needs_input, paths.done):
        candidate = folder / task_id / "status.json"
        if candidate.is_file():
            return candidate
    return None


def load(paths: JournalPaths, task_id: str) -> Status | None:
    """*task_id*'s status, from any tray, or None when there is none.
    Raises :class:`JournalModelError` or OSError when it cannot be read.

    A task can move between trays while this looks (a park, an answer, an
    archive), so one not found is looked for once more: read as missing,
    it would fail the drive timer's gate."""
    for _ in range(2):
        where = _where(paths, task_id)
        if where is None:
            continue
        try:
            return read_status(where, task_id)
        except FileNotFoundError:
            continue
    return None


def state_of(status: Status) -> str:
    """The dependency state of a task that exists (module docstring)."""
    if status.state is State.DONE:
        return ABORTED if status.next_action.startswith(ABORTED_PREFIX) else DONE
    return status.state.value


def dep_state(paths: JournalPaths, task_id: str,
              known: dict[str, Status] | None = None) -> str:
    """The state of the task *task_id* as a dependency (module docstring).
    *known* holds statuses already read, by id, to look in first."""
    if known is not None and task_id in known:
        return state_of(known[task_id])
    try:
        status = load(paths, task_id)
    except (JournalModelError, OSError):
        return UNREADABLE
    return MISSING if status is None else state_of(status)


def note_of(paths: JournalPaths, task_id: str) -> tuple[str, Path | None]:
    """``(persona, note)`` of the finished task *task_id*: whose work it was
    and their last work note (``release --state done --output``), wherever
    the task's folder is now; None when it left none. The name of the file
    says whose it is, so no note is read. Raises as :func:`load`."""
    for _ in range(2):  # an archive may move the folder while this looks
        status, where = load(paths, task_id), _where(paths, task_id)
        if status is None or where is None:
            continue
        name = re.compile(rf"\d{{4,}}-{re.escape(slugify(status.persona or ''))}"
                          r"-task-work\.md")
        folder = where.parent / "worklog"
        try:
            notes = [n.name for n in folder.iterdir() if name.fullmatch(n.name)]
        except FileNotFoundError:
            continue
        return (status.persona or "",
                folder / max(notes, key=lambda n: int(n.split("-")[0]))
                if notes else None)
    return ("" if status is None else status.persona or ""), None


def unmet(paths: JournalPaths, status: Status,
          known: dict[str, Status] | None = None) -> list[tuple[str, str]]:
    """``(task id, state)`` for each task *status* waits for that is not
    done, in the order its ``after`` names them."""
    states = ((dep, dep_state(paths, dep, known)) for dep in status.after)
    return [(dep, state) for dep, state in states if state != DONE]


def never(waits: list[tuple[str, str]]) -> list[str]:
    """Of *waits* (:func:`unmet`), ``<task id> (<state>)`` for each that
    can never end by itself (:data:`NEVER`)."""
    return [f"{dep} ({state})" for dep, state in waits if state in NEVER]


def check_new_after(paths: JournalPaths, task_id: str | None,
                    after: list[str]) -> None:
    """Raise :class:`DepError` unless *after* may be set on *task_id* (None
    for a task not created yet): every id names a task of this journal
    (in any tray), none is *task_id*, none is named twice, and none waits,
    through the ``after`` of the tasks it names, for *task_id* (a loop no
    task in it could ever leave). The caller holds
    :func:`~tigerharness.journal.lock.after_lock` when *task_id* exists,
    so two changes at once cannot each miss the other's half of a loop."""
    seen: set[str] = set()
    for dep in after:
        if not is_safe_task_id(dep):
            raise DepError(f"{dep!r} is not a task id")
        if dep == task_id:
            raise DepError(f"task {task_id} cannot wait for itself")
        if dep in seen:
            raise DepError(f"{dep} is named twice")
        seen.add(dep)
        try:
            found = load(paths, dep)
        except (JournalModelError, OSError) as exc:
            raise DepError(f"task {dep} cannot be read: {exc}") from None
        if found is None:
            raise DepError(f"there is no task {dep} in {paths.root}")
    if task_id is None:
        return  # nothing waits for a task that does not exist yet
    # Walk the tasks the new list reaches; reaching task_id is a loop.
    todo, visited = list(after), set()
    while todo:
        current = todo.pop()
        if current == task_id:
            log.info("deps: refused a loop: %s would wait for itself "
                     "through %s", task_id, ", ".join(after))
            raise DepError(
                f"that makes a loop: {task_id} would wait for a task that "
                f"waits for it, so neither could ever start")
        if current in visited:
            continue
        visited.add(current)
        try:
            found = load(paths, current)
        except (JournalModelError, OSError):
            found = None  # an unreadable task leads nowhere
        if found is not None:
            todo.extend(found.after)


def dependents(paths: JournalPaths, task_id: str) -> list[Status]:
    """The tasks of this journal not yet done whose ``after`` names
    *task_id*. Unreadable entries are skipped: this only feeds a warning."""
    out: list[Status] = []
    for tray, ids in ((paths.active, paths.list_active_ids()),
                      (paths.needs_input, paths.list_needs_input_ids())):
        for tid in ids:
            try:
                status = read_status(tray / tid / "status.json", tid)
            except (JournalModelError, OSError):
                continue
            if status.state is not State.DONE and task_id in status.after:
                out.append(status)
    return out
