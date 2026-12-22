"""Stop check: tell a working session that its journal task should stop.

It should for one of two reasons.

``tigerharness journal stop <task-id>`` writes ``stop_asked`` into the
task's ``status.json``. A session working the task has no reason to read
that file again until it is done, so Claude Code runs this after every
tool call (a ``PostToolUse`` command hook). When the task this session
claimed was asked to stop, it adds a message to the tool's result: finish
the step in hand, log where things stand, release the task. It says so
after each call until the session lets go of the task, so a helper
session (a subagent, which shares its caller's session id) hears it, and
so does its caller when the helper returns.

The Claude plan is nearly used up, and drives pause until it has room
again: the drive timer's checks leave ``journal/.usage-pause.json``
(:mod:`tigerharness.usage_guard`). A drive, and no session a person
opened, then hears the same.

Any session can write in the journal, so each file this reads may have
been planted: a FIFO, which would hold every tool call up; a link to
``/dev/zero``, which would fill memory; JSON nested too deep to parse; a
task folder named with a sentence for the session to obey. So a file is
read only when it is a regular file, not a link, of at most
:data:`STATUS_MAX` bytes (:func:`_read`); one that is not, or will not
parse, is skipped; a folder whose name is no task id is skipped too, and
the message says the pause in fixed words, not in the file's. Many files,
each within the bound, would still take longer to read than the hook's
time: past :data:`FOLDERS_MAX` folders, or :data:`SCAN_MAX` bytes read
before a stop for the session's task is found, and when
``journal/active`` cannot be listed (a ``chmod``) or another process
holds a lease on a file the check reads, it says it could not read the
journal (:data:`UNREAD`), so that a stop hidden that way is an alarm,
not silence.

The task is found by the session id its claim recorded
(``owner.session_id``), so it reaches the drive timer's drives and a
session a person opened alike. Codex runs no hooks: there ``journal
step-done`` and ``journal claim`` say the same.

``tigerharness init`` copies this file into
``<team>/.claude/hooks/stop-check.py`` and registers the hook in
``.claude/settings.json``. It runs with the system ``python3`` on every
tool call, so it is **standard library only**, imports little, and parses
a task's file only when a stop was asked for in it. It never fails a tool
call: whatever goes wrong, it says nothing and exits 0.
"""
from __future__ import annotations

import json
import os
import stat
import sys
import time
from pathlib import Path

PROJECT_ENV = "CLAUDE_PROJECT_DIR"
EVENT = "PostToolUse"
#: Set in a drive's session (``drive_timer.INSIDE_ENV``).
DRIVE_ENV = "TIGERHARNESS_DRIVE_UNIT"
#: ``usage_guard.PAUSE_FILE``.
PAUSE_FILE = ".usage-pause.json"


#: The largest ``status.json`` or pause file read, in bytes: a bigger one
#: is no task's. ``tigerharness.journal.final_check.STATUS_MAX``, copied:
#: this hook imports nothing of tigerharness.
STATUS_MAX = 1024 * 1024
#: What a task id is made of, and its longest (``journal new``'s ids;
#: ``final_check.is_task_id`` checks their shape too, which narrows
#: nothing here: the slug between the date and the hex is free words).
_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")
ID_MAX = 80
#: The most entries of ``journal/active`` looked at, and the most bytes
#: of their ``status.json`` files read in all: a team has a few dozen
#: tasks there, of about 2 KiB each. A session can plant many files, each
#: within :data:`STATUS_MAX` (hard links cost no disk): 600 of 1 MiB took
#: 12 s to read, past the hook's 10 s, so a later task's stop went
#: untold (attack 1 of the planted-files task).
FOLDERS_MAX = 1000
SCAN_MAX = 4 * 1024 * 1024
#: What the session reads when the journal cannot be listed, holds more
#: than that, or a file in it is held (:func:`_read`). Fixed words:
#: nothing of the files.
UNREAD = (
    f"The stop check could not read this team's journal: another program "
    f"holds a file there (a lease), or `journal/active` cannot be listed, "
    f"or it holds far more than a team's tasks need (more than "
    f"{FOLDERS_MAX} entries, or more than {SCAN_MAX // (1024 * 1024)} MiB "
    f"of `status.json` files to read); a session may have planted files "
    f"there. So it cannot tell whether a journal task you work on was "
    f"asked to stop: if you work on one, look with `tigerharness journal "
    f"status <task-id>`. Tell the Operator once (a helper session: tell the "
    f"session that started you).")


class _Unreadable(Exception):
    """The journal cannot be listed, a file in it is held, or it holds
    more than the check reads in time."""


def _read(path: Path) -> bytes | None:
    """The bytes of *path*, or None when it is no regular file of at most
    :data:`STATUS_MAX` bytes: absent, a link (refused at once: the journal
    writes both files in place), a FIFO, a device, a folder or too big.
    Opened without waiting (``O_NONBLOCK``), so that a FIFO cannot hold
    the tool call up, not read at all when its size says it is too big
    (a sparse file costs no disk), and read only up to the bound.

    Raises :class:`_Unreadable` when another process holds a lease on it
    (``fcntl F_SETLEASE``; the open would wait for it to let go): the
    journal's own commands still read the file, so skipping it would
    hide its stop in silence (the final review of the planted-files
    task)."""
    flags = (os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_NOCTTY
             | os.O_CLOEXEC)
    try:
        fd = os.open(path, flags)
    except BlockingIOError:
        raise _Unreadable from None
    except (OSError, ValueError):
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > STATUS_MAX:
            return None
        chunks: list[bytes] = []
        size = 0
        while size <= STATUS_MAX:
            chunk = os.read(fd, STATUS_MAX + 1 - size)
            if not chunk:
                return b"".join(chunks)
            chunks.append(chunk)
            size += len(chunk)
        return None
    except OSError:
        return None
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _is_task_id(name: str) -> bool:
    """Whether a task folder's *name* can be a task id: the message puts
    it before the session, so a folder named with a sentence is no task."""
    return 0 < len(name) <= ID_MAX and set(name) <= _ID_CHARS


def held_task(journal: Path, session: str, asked: bool) -> str | None:
    """The id of the task that *session* holds, or None; with *asked*,
    only of one the Operator asked to stop. Raises :class:`_Unreadable`
    when ``journal/active`` cannot be listed for any reason but its
    absence (a ``chmod``: the journal still finds each task by its path,
    so a stop would hide there; a file in its place), or holds more than
    :data:`FOLDERS_MAX` entries, or more than :data:`SCAN_MAX` bytes of
    files before that task is found."""
    active = journal / "active"
    names: list[str] = []
    try:
        with os.scandir(active) as entries:
            for entry in entries:
                names.append(entry.name)
                if len(names) > FOLDERS_MAX:
                    raise _Unreadable
    except FileNotFoundError:  # no journal
        return None
    except OSError:  # one that cannot be listed: a stop may hide in it
        raise _Unreadable from None
    left = SCAN_MAX
    for name in sorted(names):
        if not _is_task_id(name):
            continue
        data = _read(active / name / "status.json")
        if data is None:
            continue
        left -= len(data)
        if left < 0:
            raise _Unreadable
        if asked and b'"stop_asked"' not in data:
            continue
        try:
            task = json.loads(data.decode("utf-8"))
            if ((task.get("stop_asked") or not asked)
                    and task["owner"]["session_id"] == session):
                return name
        except (ValueError, KeyError, TypeError, AttributeError,
                RecursionError):
            continue  # half-known or not a task: not ours to judge
    return None


def usage_pause(journal: Path) -> bool:
    """Whether drives pause now: the file says so, until a time to come,
    and why. Only whether: its sentence is not passed on, since any
    session can write the file."""
    data = _read(journal / PAUSE_FILE)
    if data is None:
        return False
    try:
        pause = json.loads(data.decode("utf-8"))
        return bool(pause["paused"] and time.time() < pause["until"]
                    and str(pause["why"]))
    except (ValueError, KeyError, TypeError, RecursionError):
        return False


def message(task: str, helper: bool, usage: bool = False) -> str:
    """What the session reads. With *usage*, the Claude plan is nearly used
    up; without it, the Operator asked."""
    asked = (f"Journal task {task} should stop for now: the Claude plan is "
             f"nearly used up, and drives pause until it has room again. "
             if usage else
             f"The Operator asked to stop journal task {task} "
             f"(`tigerharness journal status {task}` shows `stop_asked`). ")
    if helper:
        return asked + (
            "You are helping the session that works on it: finish the step "
            "you are on, start no other, and end by reporting what you have "
            "and what is left.")
    then = (", and end. A later drive goes on with it once the plan has "
            "room again; the Operator hears of the pause without you."
            if usage else
            ", which parks the task as paused, tell the Operator it is "
            "paused (with a Slack DM, if nobody is watching), and end.")
    return asked + (
        "Finish the step you are on and start no other. Leave the work easy "
        "to pick up: commit what is whole, and append to the task's "
        "progress.md what is done, what is half done and what comes next. "
        f"Then run `tigerharness journal release {task} --driver <you> "
        f"--next-action \"<where to pick up>\"`{then}")


def answer(event: dict, team: Path) -> dict | None:
    """The hook's answer to *event*, or None when it has nothing to say."""
    journal, session, usage = team / "journal", event["session_id"], False
    try:
        task = held_task(journal, session, asked=True)
        if task is None and os.environ.get(DRIVE_ENV):
            usage = usage_pause(journal)
            if usage:
                task = held_task(journal, session, asked=False)
    except _Unreadable:
        said = UNREAD
    else:
        if task is None:
            return None
        said = message(task, bool(event.get("agent_id")), usage)
    return {"hookSpecificOutput": {"hookEventName": EVENT,
                                   "additionalContext": said}}


def main() -> int:
    try:
        event = json.load(sys.stdin)
        said = answer(event, Path(os.environ.get(PROJECT_ENV) or os.getcwd()))
        if said is not None:
            print(json.dumps(said))
    except Exception:  # a hook that breaks must not break the session
        pass
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
