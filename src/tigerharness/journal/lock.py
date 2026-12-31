"""One task's lock: every command that changes a task's status holds it.

``journal claim`` reads a task, decides whether it may take it, and
writes it back. Two claimers that both read ``pending`` before either
wrote would both take it, and a re-read after the write cannot rule that
out (each re-reads its own write). So the read, the checks and the write
happen under one exclusive lock per task, and ``release``, ``answer``,
``abort`` and ``step-done`` take the same lock, so none of them
interleaves with a claim or with each other.

The lock is ``flock(2)`` on ``<journal>/.locks/<task-id>.lock``. It sits
outside the task folder because the folder moves between trays
(``active/``, ``needs_input/``, ``done/``) and every command must meet on
the same file whichever tray it found the task in. The file is never
deleted: unlinking a lock file lets a waiter lock a file nobody else will
open again. The kernel drops the lock when its holder exits, so a crash
never leaves a task locked.

Waiting is bounded (:data:`WAIT_S`): the critical sections are a few
file operations, so a lock held for longer means a stopped process, and
the command fails with a message rather than hang a drive.
"""
from __future__ import annotations

import fcntl
import logging
import os
import time
from contextlib import contextmanager
from typing import Iterator

from tigerharness._logging import ALSO_PRINTED
from tigerharness.journal.ids import is_safe_task_id
from tigerharness.journal.paths import JournalPathError, JournalPaths

log = logging.getLogger("tigerharness.journal.lock")

#: The folder under the journal root that holds the lock files.
LOCK_DIR = ".locks"
#: How long a command waits for another to finish with the task.
WAIT_S = 30.0
_POLL_S = 0.05


class TaskLockTimeout(JournalPathError):
    """Another process held the task's lock for longer than :data:`WAIT_S`."""


@contextmanager
def task_lock(paths: JournalPaths, task_id: str, *,
              wait_s: float | None = None) -> Iterator[None]:
    """Hold *task_id*'s lock for the ``with`` block.

    Raises :class:`~tigerharness.journal.paths.JournalPathError` for an
    unsafe id, a journal root that does not exist (nothing to lock, and
    nothing is created), or a lock file that cannot be created or opened
    (a read-only journal, say), and :class:`TaskLockTimeout` when the lock
    stays taken for *wait_s* seconds (default :data:`WAIT_S`).
    """
    if not is_safe_task_id(task_id):
        raise JournalPathError(f"unsafe task id {task_id!r}; refusing to lock")
    if not paths.root.is_dir():
        raise JournalPathError(
            f"no task {task_id!r}: there is no journal at {paths.root}")
    with _flock(paths, task_id, f"task {task_id!r}", wait_s):
        yield


#: The lock ``journal after`` holds while it checks for a loop and writes,
#: so two changes at once cannot each miss the other's half of a loop. Its
#: name starts with a dot, which no task id may (:func:`is_safe_task_id`).
AFTER_LOCK = ".after"


@contextmanager
def after_lock(paths: JournalPaths) -> Iterator[None]:
    """Hold the journal's :data:`AFTER_LOCK`; raises as :func:`task_lock`."""
    with _flock(paths, AFTER_LOCK, "the journal's task order", None):
        yield


#: The lock ``drive-timer report`` holds while it reads its once-a-day
#: record, sends the note and records it, so drives that fail together
#: keep each other's entries.
REPORT_LOCK = ".drive-timer-report"


@contextmanager
def report_lock(paths: JournalPaths) -> Iterator[None]:
    """Hold the journal's :data:`REPORT_LOCK`; raises as :func:`task_lock`."""
    with _flock(paths, REPORT_LOCK, "the drive timer's note record", None):
        yield


#: The lock a claim holds in a worker (the worker marker set) while it
#: checks that its session holds no other task and claims, so that two
#: claims of one session at once cannot each miss the other's (the
#: team's ``knowledge/workers-plan.md``, 3.5: one task per worker is a
#: wall). Taken before a task's lock, never after one.
WORKER_CLAIM_LOCK = ".worker-claims"


@contextmanager
def worker_claim_lock(paths: JournalPaths) -> Iterator[None]:
    """Hold the journal's :data:`WORKER_CLAIM_LOCK`; raises as
    :func:`task_lock`."""
    with _flock(paths, WORKER_CLAIM_LOCK, "the worker's claims", None):
        yield


#: The lock the drive feed holds while it looks at the board, says it went
#: empty and records that, so reports that end together say it once.
FEED_LOCK = ".drive-feed"


@contextmanager
def feed_lock(paths: JournalPaths) -> Iterator[None]:
    """Hold the journal's :data:`FEED_LOCK`; raises as :func:`task_lock`."""
    with _flock(paths, FEED_LOCK, "the drive feed's board record", None):
        yield


#: The lock a claim holds while it copies the notes an earlier tool wrote
#: and records whose they are now (:mod:`tigerharness.notebooks`). Taken
#: after a task's lock; whoever holds it takes no other.
NOTEBOOK_LOCK = ".notebooks"


@contextmanager
def notebook_lock(paths: JournalPaths) -> Iterator[None]:
    """Hold the journal's :data:`NOTEBOOK_LOCK`; raises as
    :func:`task_lock`."""
    with _flock(paths, NOTEBOOK_LOCK, "the record of the notebooks", None):
        yield


@contextmanager
def _flock(paths: JournalPaths, name: str, what: str,
           wait_s: float | None) -> Iterator[None]:
    """Hold ``<journal>/.locks/<name>.lock`` exclusively; *what* names it
    in errors."""
    if not paths.root.is_dir():
        raise JournalPathError(
            f"cannot lock {what}: there is no journal at {paths.root}")
    lock_dir = paths.root / LOCK_DIR
    try:
        lock_dir.mkdir(exist_ok=True)
        fd = os.open(lock_dir / f"{name}.lock",
                     os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644)
    except OSError as exc:
        # Callers report a JournalPathError as a one-line error and exit
        # 1; an OSError would be a traceback in the middle of a drive. The
        # console shows that line alone; a unit's journal keeps this too.
        log.warning("lock: cannot open the lock for %s: %s", name, exc,
                    extra=ALSO_PRINTED)
        raise JournalPathError(f"cannot lock {what}: {exc}") from exc
    try:
        deadline = time.monotonic() + (WAIT_S if wait_s is None else wait_s)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                pass
            if time.monotonic() >= deadline:
                # Its catcher prints it, or (the sweep) has no problem.
                log.warning("lock: %s still locked after the wait", name,
                            extra=ALSO_PRINTED)
                raise TaskLockTimeout(
                    f"{what} is locked by another journal command that has "
                    f"not finished; try again")
            time.sleep(_POLL_S)
        yield
    finally:
        os.close(fd)  # closing the descriptor releases the lock
