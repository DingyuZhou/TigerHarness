"""The important mark: tasks the board takes before the others.

A task is important when its folder holds a regular file named
:data:`FILE` beside its ``status.json``. The board
(:mod:`tigerharness.journal.sweep`) still finishes before it starts (idle
and crashed tasks come before pending ones), and a task still waits for
its ``after`` tasks; inside each group the important tasks come first,
then the old order. A journal with no mark is ordered as before.

**A file, not a status.json field.** Older tigerharness refuses a
``status.json`` with a key it does not know (``Status.from_dict``), so a
new field would have to land in two steps a weekly merge apart, and an
undo would leave every marked task unreadable. No older code reads this
file: after an undo the marks are only ignored. It moves with the task's
folder (``active/``, ``needs_input/``, ``done/``).

**Read without opening it.** The board checks only that the name is a
regular file (``lstat``): a drive can write the folder, and a FIFO, a
link to ``/dev/zero`` or a huge file planted there must not hang or fill
the drive timer's check. A link is not a mark. What the file says is for
people (when, and how it was set); no code decides by it.

**Who marks.** Which task goes first is the Operator's call (OPERATING.md
parks priority with them), so ``journal important`` and ``journal new
--important`` refuse inside a drive, as ``journal parallel`` does: a drive
misled by what it read, or keen on its own follow-ups, would otherwise put
its own work first, and the mark would soon mean nothing. A seat belt, not
a wall: a drive that writes the file by hand, as it could hand-edit
``status.json``, is still seen, since every mark shows in ``journal list``
and the sweep, where no title can pass for it. One mark a drive may copy,
its own task's: ``journal new --important-if <task>`` marks a new task
when a task it names is marked, and records which, so the approval a
drive queues for its own important work, and the final check
(:mod:`tigerharness.journal.final_check`), are important too. Inside a
drive only the drive's own task counts, and only a mark a person set, so
an unrelated mark lends its new work nothing and copies do not chain.
``journal list`` shows a copy as ``copied``, apart from a person's
``yes``.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import stat
from pathlib import Path

from tigerharness.journal.ids import is_safe_task_id
from tigerharness.journal.paths import JournalPaths

log = logging.getLogger("tigerharness.journal.important")

#: The mark's name in a task's folder.
FILE = "important.json"

#: How a copied mark says it was set (:func:`record`'s *how*).
COPIED = "journal new --important-if"
#: How a person's marks say they were set.
BY_PERSON = frozenset({"journal important", "journal new --important"})
#: The most of a mark's text :func:`set_by_person` reads.
_READ_MAX = 4096

#: What a drive is told when it tries to set or clear a mark.
IN_DRIVE = ("a drive or a worker does not mark tasks important or clear the "
            "mark: which task goes first is the Operator's call, made in a "
            "session they opened. Nothing was changed.")


def marked(folder: Path) -> bool:
    """Whether *folder* (a task's) holds the mark: a regular file named
    :data:`FILE`. Never opens it; anything else there, or an error, is no
    mark."""
    try:
        mode = os.lstat(folder / FILE).st_mode
    except OSError:
        return False
    if stat.S_ISREG(mode):
        return True
    log.info("%s holds a %s that is no regular file: not a mark",
             folder, FILE)
    return False


def set_by_person(folder: Path) -> bool:
    """Whether the mark in *folder* says a person set it (``journal
    important`` or ``journal new --important``), not that it was copied.
    Its text is a drive's to write, so it is read once, never blocking,
    from a regular file of at most 4 KB, and decides only between two
    fixed answers; anything else is no person's mark. Not for the board's
    order, which never opens the file."""
    try:
        fd = os.open(folder / FILE, os.O_RDONLY | os.O_NOFOLLOW
                     | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > _READ_MAX:
            return False
        data = json.loads(os.read(fd, _READ_MAX).decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return False
    finally:
        os.close(fd)
    return isinstance(data, dict) and data.get("by") in BY_PERSON


def folder_of(paths: JournalPaths, task_id: str) -> Path | None:
    """The folder of the marked task *task_id*, in whichever tray it is,
    or None when it is not marked (or the name is no safe task id)."""
    if not is_safe_task_id(task_id):
        return None
    return next((tray / task_id
                 for tray in (paths.active, paths.needs_input, paths.done)
                 if marked(tray / task_id)), None)


def is_important(paths: JournalPaths, task_id: str) -> bool:
    """Whether the task *task_id* is marked, in whichever tray it is.
    False for a name that is not a safe task id."""
    return folder_of(paths, task_id) is not None


def record(how: str, now: str, sources: list[str] | None = None) -> str:
    """The mark's text: when and how it was set, and for a copied one, the
    tasks it was copied from. For people; no code reads it."""
    data: dict[str, object] = {"marked_at": now, "by": how}
    if sources:
        data["as_important_as"] = sources
    return json.dumps(data) + "\n"


def _open_folder(folder: Path) -> int:
    """*folder* open as a directory, refusing a link at its last name, so
    a task folder swapped for a link writes nothing elsewhere."""
    return os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                   | os.O_CLOEXEC)


def set_mark(folder: Path, text: str, note: str) -> bool:
    """Mark the task in *folder* with *text*, and add *note* to its
    ``progress.md``. False, changing nothing, when it is marked already.
    Raises ``OSError``."""
    from tigerharness.usage_guard import _replace_in

    fd = _open_folder(folder)
    try:
        if _is_reg(fd):
            return False
        _replace_in(fd, FILE, text)
        _append(fd, note)
        return True
    finally:
        os.close(fd)


def clear_mark(folder: Path, note: str) -> bool:
    """Take the mark off the task in *folder*, and add *note* to its
    ``progress.md``. False when it has none (a name that is not a regular
    file is no mark, and stays). Raises ``OSError``."""
    fd = _open_folder(folder)
    try:
        if not _is_reg(fd):
            return False
        os.unlink(FILE, dir_fd=fd)
        _append(fd, note)
        return True
    finally:
        os.close(fd)


def _is_reg(folder: int) -> bool:
    try:
        st = os.stat(FILE, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return stat.S_ISREG(st.st_mode)


def _append(folder: int, line: str) -> None:
    """Add *line* to ``progress.md`` in *folder*, best effort: only to a
    regular file of that name with no other name (never through a link,
    never into a file hard-linked from elsewhere, never blocking on a
    FIFO)."""
    with contextlib.suppress(OSError):
        fd = os.open("progress.md", os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW
                     | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=folder)
        try:
            st = os.fstat(fd)
            if stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
                os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)
