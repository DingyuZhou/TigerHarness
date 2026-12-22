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
the message says the pause in fixed words, not in the file's.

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
#: What a task id is made of, and its longest (``journal new``'s ids,
#: as the board watch and ``journal final-check`` check them).
_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")
ID_MAX = 80


def _read(path: Path) -> bytes | None:
    """The bytes of *path*, or None when it is no regular file of at most
    :data:`STATUS_MAX` bytes: absent, a link (refused at once: the journal
    writes both files in place), a FIFO, a device, a folder or too big.
    Opened without waiting (``O_NONBLOCK``), so that a FIFO cannot hold
    the tool call up, and read only up to the bound."""
    flags = (os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_NOCTTY
             | os.O_CLOEXEC)
    try:
        fd = os.open(path, flags)
    except (OSError, ValueError):
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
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
    only of one the Operator asked to stop."""
    for path in sorted(journal.glob("active/*/status.json")):
        if not _is_task_id(path.parent.name):
            continue
        data = _read(path)
        if data is None or (asked and b'"stop_asked"' not in data):
            continue
        try:
            task = json.loads(data.decode("utf-8"))
            if ((task.get("stop_asked") or not asked)
                    and task["owner"]["session_id"] == session):
                return path.parent.name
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
    task = held_task(journal, session, asked=True)
    if task is None and os.environ.get(DRIVE_ENV):
        usage = usage_pause(journal)
        if usage:
            task = held_task(journal, session, asked=False)
    if task is None:
        return None
    return {"hookSpecificOutput": {
        "hookEventName": EVENT,
        "additionalContext": message(task, bool(event.get("agent_id")), usage)}}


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
