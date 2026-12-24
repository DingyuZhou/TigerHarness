"""``tigerharness worker take`` and ``worker done``: a worker takes one task
and hands it back (the team's ``knowledge/workers-plan.md``, 3.5).

Both run in the waiting session, never in a task's helper, and print only
fixed lines, a task id among them only when it has a task id's shape: what
the journal or a task's files say never reaches the waiting session (W4).
The ``worker`` skill acts on the last line. Both find their session as the
wait does (:func:`tigerharness.worker_session.find`: their own parents,
inside the team's worker unit), never from ``CLAUDE_PID``.

**take <id>** claims the task for this session, through ``journal claim``
itself (:func:`tigerharness.journal.cli.claim_as`: atomic, one task per
session under the worker marker), with the team's default persona as the
driver. It hands out nothing (no claim) when the session is refused for
good (:func:`~tigerharness.worker_session.refused`: the seat belt, or open
during a window), when it already holds another task, when the claim would
record another process than this session, or while the team's worker is
held back (:func:`~tigerharness.worker_session.held_back`: the binary the
server runs is no longer the one ``prepare`` looked at, which also tells
the Operator once a day; or a loadable name in ``.worker`` differs from
``prepare``'s copy or is extra). A claim the journal refuses says to skip
the task (``--skip <id>`` on the next wait) only when the task is still due
by the wait's rules, so it would be named, and refused, again; a task
another worker or a drive took first is busy, so the wait does not name it,
and is not skipped. Taken: the lease (``journal/.workers/<session
id>.json``, :func:`tigerharness.worker_wait.write_lease`) records the task
and the time, for the stop check's four-hour request, and the take record
in the worker's state folder (outside every write zone; never a lease)
counts the send-back.

**done <id>**, once the task's helper has returned: released (this session
holds the task no more): wait again. Still held, with no stop asked of the
task and the plan's usage pause not on, and not sent back since it was
taken: once, a fresh ``worker-task`` helper with a fixed send-back prompt
(:data:`SEND_BACK_PROMPT`). Otherwise (sent back already, a stop, the
pause, or a take record that cannot be read) ``done`` releases it itself,
with a fixed next action (:data:`LEFT_CLAIMED`), as work left: a stop
makes it paused, and the next drive or worker resumes it otherwise. A
counter, not a model, bounds the send-backs, and none is spent under a
stop or past the usage line: the plan's idea 3, drives that do not stop
halfway, inside the worker.
"""
from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Callable, Iterator, TextIO

from . import usage_guard, worker
from . import worker_session as ws
from . import worker_wait as ww
from .journal import owner as _owner
from .journal.paths import JournalPaths
from .journal.sweep import sweep

log = logging.getLogger("tigerharness.worker_take")

#: Exit codes: taken or done (the last line says what next); refused (its
#: line says what next); refused for good.
OK = 0
REFUSED = 1
FOR_GOOD = ww.FOR_GOOD

#: The folder of take records in the worker's state folder.
TAKES = "takes"

NOT_AN_ID = "Not taken: that is not a task id. Start the wait again."
CANNOT_TELL = ("Not taken: whether this session may take a task cannot be "
               "told now. Start the wait again.")
HELD_BACK = ("Not taken: no worker takes a task now ({why}). Start the wait "
             "again.")
NOT_ITS_OWN = ("Not taken: the claim would not be recorded as this session's "
               "(CLAUDE_PID names another process?). Start the wait again.")
SKIP = ("Not taken: the claim was refused, and would be again while the task "
        "stays due. Start the wait again with `--skip {id}`.")
NOT_FREE = ("Not taken: the task cannot be claimed now (another worker or a "
            "drive took it first, or it was stopped, blocked or answered "
            "for). Start the wait again.")
BILLING = ("Not taken: the claim was refused for billing (the Operator is "
           "told). Start the wait again.")
TAKEN = ("Task `{id}` is this session's now: hand it to one fresh "
         "worker-task helper (the worker skill, step 4).")
DONE_NOT_AN_ID = "Not done: that is not a task id. Start the wait again."
DONE_CANNOT_TELL = ("Not done: whether this session holds the task cannot be "
                    "told now. Run `tigerharness worker done {id}` again.")
RELEASED = "Released: start the wait again."
SEND_BACK = ("Task `{id}` is still claimed by this session: hand it once more "
             "to one fresh worker-task helper, with exactly this prompt: "
             "{prompt}")
SEND_BACK_PROMPT = ("Use the drive-journal skill to work task `{id}`: the "
                    "helper before you ended with it still claimed. Finish it, "
                    "or release it, then stop.")
NOT_RELEASED = ("Stopped: task `{id}` could not be released. Tell the "
                "Operator: start no wait.")
#: The next action ``done`` gives a task it releases.
LEFT_CLAIMED = ("a worker's helper ended without releasing it; resume from "
                "progress.md")
#: For a refused session, by its reason: the wait's own last line.
FOR_GOOD_LINES = {ws.SEAT_BELT: ww.FOR_GOOD_WORDS, ws.UNREAD: ww.FOR_GOOD_WORDS,
                  ws.WINDOW: ww.FOR_GOOD_WINDOW}


@contextlib.contextmanager
def _quiet() -> Iterator[None]:
    """Nothing the journal's commands print or log reaches the session:
    their words may hold a task's text (W4). The log's handlers write
    to a sink meanwhile."""
    handlers = [h for h in logging.getLogger().handlers
                if isinstance(h, logging.StreamHandler)]
    streams = [h.stream for h in handlers]
    for handler in handlers:
        handler.setStream(io.StringIO())
    try:
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            yield
    finally:
        for handler, stream in zip(handlers, streams):
            handler.setStream(stream)


def _journal(team_dir: Path, argv: list[str]) -> int:
    """Run ``journal <argv>`` on the team's journal, in this process and
    quiet (:func:`_quiet`); its exit code."""
    from .journal import cli as journal_cli

    args = journal_cli.build_parser().parse_args(
        [*argv, "--journal-dir", str(team_dir / "journal")])
    with _quiet():
        try:
            return int(args.func(args) or 0)
        except Exception as exc:  # a journal command that breaks: refused
            log.error("worker: journal %s failed: %s", argv[0],
                      type(exc).__name__)
            return 1


def _persona(team_dir: Path) -> str:
    from .init import team_default_persona

    return team_default_persona(team_dir) or ""


def _still_due(paths: JournalPaths, task_id: str) -> bool:
    """Whether the wait would name *task_id* again: it is resumable or
    startable by the journal's rules."""
    try:
        result = sweep(paths, read_only=True)
    except Exception:
        return False
    return any(s.id == task_id for s in (*result.resumable(),
                                         *result.startable()))


# ---------------------------------------------------------------- records


def _record_take(team_dir: Path, session: ws.Session, task_id: str,
                 sent_back: bool, at: float) -> bool:
    """Write the take record of *session* (task, when, whether it was sent
    back) whole into the worker's state folder; True when written."""
    body = json.dumps({"task": task_id, "at": at, "sent_back": sent_back})
    try:
        with worker._state(team_dir, ws.passwd_home(), make=True) as state:
            folder = worker._open_dir(state, TAKES, make=True)
            try:
                worker._write_at(folder, session.key, body.encode("utf-8"))
            finally:
                os.close(folder)
    except (OSError, worker._Refused) as exc:
        log.warning("worker: the take record cannot be written (%s)",
                    worker._said(exc))
        return False
    return True


def _sent_back_yet(team_dir: Path, session: ws.Session, task_id: str) -> bool:
    """Whether *task_id* may not be sent back again: it was, or the take
    record does not say it was taken by this session (missing, no good
    record, or cannot be read): then ``done`` releases it."""
    try:
        with worker._state(team_dir, ws.passwd_home(), make=False) as state:
            folder = worker._open_dir(state, TAKES)
            try:
                data = ws._read_record(folder, session.key)
            finally:
                os.close(folder)
        record = json.loads((data or b"").decode("utf-8"))
        return not (record.get("task") == task_id
                    and record.get("sent_back") is False)
    except (OSError, worker._Refused, ws.Unknown, ValueError,
            AttributeError, RecursionError):
        return True


def _stop_or_pause(paths: JournalPaths, task_id: str) -> bool:
    """Whether a stop was asked of the task, or the plan's usage pause is
    on (or cannot be told: no send-back then)."""
    from .journal.cli import _load_task

    with _quiet():
        try:
            status = _load_task(paths, task_id)
        except Exception:
            status = None
    if status is None or status.stop_asked:
        return True
    try:
        return bool(usage_guard.why_paused(paths, time.time()))
    except Exception:
        return True


# ---------------------------------------------------------------- take


def take(team_dir: Path, task_id: str, *, out: TextIO,
         env: dict[str, str] | None = None,
         find: Callable[[Path], ws.Session] = ws.find,
         notifier: worker.Notifier | None = None,
         epoch: Callable[[], float] = time.time) -> int:
    """``worker take <task_id>`` (module docstring)."""
    env = dict(os.environ) if env is None else env
    team_dir = Path(team_dir).resolve()
    paths = JournalPaths(team_dir / "journal")
    if not ww.is_task_id(task_id):
        print(NOT_AN_ID, file=out)
        return REFUSED
    try:
        session = find(team_dir)
    except ws.NotAWorker as exc:
        print(ww.NOT_A_WORKER.format(why=exc), file=out)
        return REFUSED
    except ws.Unknown:
        print(CANNOT_TELL, file=out)
        return REFUSED
    try:
        why = ws.refused(team_dir, session)
    except ws.Unknown:
        print(CANNOT_TELL, file=out)
        return REFUSED
    if why:
        log.info("worker take: this session is refused for good (%s)", why)
        print(FOR_GOOD_LINES.get(why, ww.FOR_GOOD_WORDS), file=out)
        return FOR_GOOD
    held = ww.held_by(paths, session)
    if held is not None and held != task_id:
        print(ww.HOLDS.format(id=held) if ww.is_task_id(held) else ww.HOLDS_ODD,
              file=out)
        return REFUSED
    back = ws.held_back(team_dir)
    if back:
        log.warning("worker take: held back: %s", back)
        if back == worker.BINARY_MOVED:
            worker.tell_binary(team_dir, ws.passwd_home(), notifier, epoch)
        print(HELD_BACK.format(why=back), file=out)
        return REFUSED
    me = _owner.current_owner(env=env)
    if me is None or (me.pid, me.starttime, me.boot_id) != (
            session.pid, session.starttime, session.boot_id):
        print(NOT_ITS_OWN, file=out)
        return REFUSED
    code = _journal(team_dir, ["claim", task_id, "--driver",
                               _persona(team_dir)])
    if code == 2:
        print(BILLING, file=out)
        return REFUSED
    if code != 0:
        print(SKIP.format(id=task_id) if _still_due(paths, task_id)
              else NOT_FREE, file=out)
        return REFUSED
    now = epoch()
    if held != task_id:  # a take again after a compaction keeps its count
        _record_take(team_dir, session, task_id, False, now)
    ww.write_lease(team_dir, session,
                   env.get(_owner.SESSION_ID_ENV, "").strip(), now,
                   task=task_id, taken_at=now)
    log.info("worker take: task %s is this session's", task_id)
    print(TAKEN.format(id=task_id), file=out)
    return OK


# ---------------------------------------------------------------- done


def done(team_dir: Path, task_id: str, *, out: TextIO,
         env: dict[str, str] | None = None,
         find: Callable[[Path], ws.Session] = ws.find,
         epoch: Callable[[], float] = time.time) -> int:
    """``worker done <task_id>`` (module docstring)."""
    env = dict(os.environ) if env is None else env
    team_dir = Path(team_dir).resolve()
    paths = JournalPaths(team_dir / "journal")
    if not ww.is_task_id(task_id):
        print(DONE_NOT_AN_ID, file=out)
        return REFUSED
    try:
        session = find(team_dir)
    except ws.NotAWorker as exc:
        print(ww.NOT_A_WORKER.format(why=exc), file=out)
        return REFUSED
    except ws.Unknown:
        print(DONE_CANNOT_TELL.format(id=task_id), file=out)
        return REFUSED
    session_id = env.get(_owner.SESSION_ID_ENV, "").strip()
    held = ww.held_by(paths, session)
    if held is not None and held != task_id:
        print(ww.HOLDS.format(id=held) if ww.is_task_id(held) else ww.HOLDS_ODD,
              file=out)
        return REFUSED
    if held is None:
        ww.write_lease(team_dir, session, session_id, epoch())
        log.info("worker done: task %s is released", task_id)
        print(RELEASED, file=out)
        return OK
    if not (_stop_or_pause(paths, task_id)
            or _sent_back_yet(team_dir, session, task_id)):
        if _record_take(team_dir, session, task_id, True, epoch()):
            log.info("worker done: task %s is sent back once", task_id)
            print(SEND_BACK.format(id=task_id, prompt=SEND_BACK_PROMPT.format(
                id=task_id)), file=out)
            return OK
    log.warning("worker done: task %s was left claimed; released", task_id)
    _journal(team_dir, ["release", task_id, "--driver", _persona(team_dir),
                        "--next-action", LEFT_CLAIMED])
    if ww.held_by(paths, session) is not None:
        print(NOT_RELEASED.format(id=task_id), file=out)
        return REFUSED
    ww.write_lease(team_dir, session, session_id, epoch())
    print(RELEASED, file=out)
    return OK


def main(team_dir: Path, word: str, task_id: str,
         out: TextIO | None = None) -> int:
    """``worker take`` or ``worker done``."""
    out = sys.stdout if out is None else out
    return (take if word == "take" else done)(team_dir, task_id, out=out)
