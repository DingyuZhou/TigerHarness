"""More words for a task that is queued or at work: ``journal tell``.

The words go to the end of the task's ``task.md``, under a heading that
says when and by whom (:func:`append`). A session at work has read the
brief already and will not look again, so a file beside the journal's other
small ones, ``journal/.brief-news-<task id>.json``, says that it has not
heard of them yet (:func:`mark`). Whoever tells the session takes the file
away: the stop check after one of its next tool calls
(:mod:`tigerharness.stop_check`, which also reads the file for the commands
here), or, where no such hook runs, its own next ``journal claim`` or
``step-done``, and its ``release --state done`` at the latest.

**A file, not a status.json field.** An older tigerharness refuses a
``status.json`` with a key it does not know.

**It names the claim** (``session_ref``), not the session: a later claim
reads the whole brief, so a file left by an earlier one tells nobody.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
from pathlib import Path

from tigerharness import stop_check
from tigerharness.journal import operator_words
from tigerharness.journal.models import Status, _utcnow_iso
from tigerharness.journal.paths import JournalPaths
from tigerharness.journal.scaffold import _write_atomic

log = logging.getLogger("tigerharness.journal.tell")


def append(paths: JournalPaths, task_id: str, words: str, who: str) -> None:
    """Add *words* to the end of the task's ``task.md``, under a heading
    with the time and *who*; what was there stays as it was, byte for byte.
    The caller holds the task's lock, so that of two at once both stay.
    Raises ``OSError``, with nothing written, for a ``task.md`` that is
    missing, a link, no regular file, or would be too big to be read."""
    path = paths.task_md(task_id)
    old = operator_words.read_bytes(path, follow=False)
    # Level 2: it ends the brief's verbatim section, which is its last one.
    part = f"\n## Added {_utcnow_iso()} by {who}\n\n{words}"
    if old and not old.endswith(b"\n"):
        part = "\n" + part
    if not part.endswith("\n"):
        part += "\n"
    new = old + part.encode("utf-8")
    if len(new) > operator_words.MAX_READ:
        raise OSError(f"{path} would be over {operator_words.MAX_READ} bytes")
    _write_atomic(path, new)


def _file(paths: JournalPaths, task_id: str) -> Path:
    return paths.root / f"{stop_check.NEWS}{task_id}.json"


def mark(paths: JournalPaths, status: Status) -> None:
    """Say that the session at work on *status* has not heard of the new
    part yet. Whatever was there in the file's place goes; raises
    ``OSError`` when it does not (a folder)."""
    _write_atomic(_file(paths, status.id), json.dumps(
        {"session_ref": status.session_ref, "at": _utcnow_iso()}) + "\n")


def left(paths: JournalPaths, task_id: str) -> bool:
    """Whether the file is there, whatever it is: asked first, since almost
    always it is not."""
    return os.path.lexists(_file(paths, task_id))


def clear(paths: JournalPaths, task_id: str) -> None:
    """Take the file away: the claim it names is over."""
    with contextlib.suppress(OSError):
        _file(paths, task_id).unlink()


def unheard(paths: JournalPaths, status: Status, *, keep: bool) -> str:
    """What the session that holds *status* is told of a part it has not
    heard of, "" when there is none. Said here, it is not said again, but
    with *keep* (a helper session asks: its caller has yet to hear)."""
    fd = stop_check.news(paths.root, status.id, status.session_ref)
    if fd is None:
        return ""
    if not keep:
        clear(paths, status.id)
    os.close(fd)
    log.info("told the session at work on %s of the new part of its brief",
             status.id)
    return stop_check.NEW_PART.format(task=status.id)
