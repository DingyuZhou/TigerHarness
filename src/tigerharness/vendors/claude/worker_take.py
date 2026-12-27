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
and is not skipped; and only when the same task was refused so the time
before too, a claim refused for a moment (a lock held past its wait) is
no reason to leave a task out for days (Sakuragi, T4b attack 2), nor one
refused because the team works as many tasks as its limit allows. Taken: the lease (``journal/.workers/<session
id>.json``, :func:`tigerharness.worker_wait.write_lease`) records the task
and the time, for the stop check's four-hour request, and the take record
in the worker's state folder (outside every write zone; never a lease)
counts the send-back and keeps the take's ``CLOCK_BOOTTIME``, read just
before the claim, with the task's claim count after it (what started before
it is no work of this claim: the kill paths' floor and hard stop,
:mod:`tigerharness.worker_end`).

**done <id>**, once the task's helper has returned: released (this session
holds the task no more): wait again. Still held, with no stop asked of the
task and the plan's usage pause not on, and not sent back since it was
taken, nor taken more than four hours ago (the stop check's request),
and ``take`` would hand this session a task (not refused for good, not
held back): once, a fresh ``worker-task`` helper with a fixed send-back prompt
(:data:`SEND_BACK_PROMPT`). Otherwise (sent back already, a stop, the
pause, the four hours, a refusal or a hold-back, or a take record that
cannot be read) ``done``
releases it itself,
with a fixed next action (:data:`LEFT_CLAIMED`), as work left: a stop
makes it paused, and the next drive or worker resumes it otherwise. A
counter, not a model, bounds the send-backs, and none is spent under a
stop or past the usage line: the plan's idea 3, drives that do not stop
halfway, inside the worker.

**The model** of a task's helper is that of the task's persona
(:func:`tigerharness.vendors.claude.agent_check.task_model`, one of four fixed
names): ``take``'s last line and the send-back name it, and the agent check
lets no other through. A model that the account does not have ends the helper
before it does anything. So a task on its persona's own model whose two
helpers both ended without a word in ``progress.md`` is not released as work
left, which would start it again: ``done`` blocks it, with what to change
(:data:`NO_MODEL`), and tells the Operator.

**Leftovers.** Both end, first, what a task left behind
(:func:`tigerharness.worker_end.leftovers`): every process below this
session but the session and the command itself (its chain, and its own
process session: the other end of its pipe), and the detached ones no
other worker's task can own; ``take`` before it claims.

When the journal, or any task entry in it,
cannot be read, ``done`` cannot tell whether the task is still held and
says to wait again: the wait hands out nothing meanwhile, asks again at
each look, and names the task again once it can be read.

Every read of the journal is quiet (:func:`tigerharness.worker_wait.quiet`):
the sweep's warnings may quote a task's files.
"""

from __future__ import annotations

import json
import logging
import math
import os
import sys
import time
from pathlib import Path
from typing import Callable, TextIO

from tigerharness import stop_check, usage_guard
from tigerharness.journal import owner as _owner
from tigerharness.journal.paths import JournalPaths

from . import agent_check, worker
from . import worker_end as we
from . import worker_session as ws
from . import worker_wait as ww

log = logging.getLogger("tigerharness.vendors.claude.worker_take")

#: Exit codes: taken or done (the last line says what next); refused (its
#: line says what next); refused for good.
OK = 0
REFUSED = 1
FOR_GOOD = ww.FOR_GOOD

#: The folder of take records in the worker's state folder, and the
#: ending of the record, beside a session's take record, of the last task
#: its claim was refused while it stayed due.
TAKES = "takes"
REFUSED_AFTER = ".refused"

NOT_AN_ID = "Not taken: that is not a task id. Start the wait again."
CANNOT_TELL = ("Not taken: whether this session may take a task cannot be "
               "told now. Start the wait again.")
HELD_BACK = ("Not taken: no worker takes a task now ({why}). Start the wait "
             "again.")
NOT_ITS_OWN = ("Stopped: a claim from this session would be recorded as "
               "another process's (CLAUDE_PID names another?), for every "
               "task. Start no wait.")
SKIP = ("Not taken: the claim was refused, and would be again while the task "
        "stays due. Start the wait again with `--skip {id}`.")
ONCE = ("Not taken: the claim was refused, perhaps for a moment. Start the "
        "wait again.")
NOT_FREE = ("Not taken: the task cannot be claimed now (another worker or a "
            "drive took it first, or it was stopped, blocked or answered "
            "for). Start the wait again.")
AT_LIMIT = ("Not taken: the team works as many tasks at once as its limit "
            "allows (`journal parallel`). Start the wait again.")
BILLING = ("Not taken: the claim was refused for billing (the Operator is "
           "told). Start the wait again.")
TAKEN = ("Task `{id}` is this session's now: hand it to one fresh "
         "worker-task helper (the worker skill, step 4{model}).")
#: In both, the model the helper's call must give.
ON_MODEL = ', with `model: "{model}"` in the Agent call'
DONE_NOT_AN_ID = "Not done: that is not a task id. Start the wait again."
DONE_CANNOT_TELL = ("Not done: whether this session still holds task `{id}` "
                    "cannot be told now. Start the wait again: it names the "
                    "task again once it can be told.")
RELEASED = "Released: start the wait again."
SEND_BACK = ("Task `{id}` is still claimed by this session: hand it once more "
             "to one fresh worker-task helper{model}, with exactly this "
             "prompt: {prompt}")
SEND_BACK_PROMPT = ("Use the drive-journal skill to work task `{id}`: the "
                    "helper before you ended with it still claimed. Finish it, "
                    "or release it, then stop.")
NOT_RELEASED = ("Stopped: task `{id}` could not be released. Tell the "
                "Operator: start no wait.")
#: The next action ``done`` gives a task it releases.
LEFT_CLAIMED = ("a worker's helper ended without releasing it; resume from "
                "progress.md")
#: The same for a task whose helpers could not begin, and the Operator's note.
NO_MODEL = ("its helper ended twice before it wrote anything, on the model "
            "{model}, which the `model:` line in the agent file of the "
            "task's persona names (.claude/agents/). If your plan does not "
            "have that model, change the line (`inherit`: the worker's own). "
            "It may also have been busy or at its limit. Then put the task "
            "back: tigerharness journal release {id}")
NO_MODEL_NOTE = ("{team}: a task waits for you. Its teammate is set to the "
                 "model {model}, and the work ended twice before it began. "
                 "If your plan does not have that model, change the `model:` "
                 "line in the teammate's file in .claude/agents (`inherit` "
                 "uses the team's usual one). It may also have been busy or "
                 "at its limit. Then put the task back: "
                 "tigerharness journal release {id}")
#: For a refused session, by its reason: the wait's own last line.
FOR_GOOD_LINES = {ws.SEAT_BELT: ww.FOR_GOOD_WORDS, ws.UNREAD: ww.FOR_GOOD_WORDS,
                  ws.WINDOW: ww.FOR_GOOD_WINDOW}


def _journal(team_dir: Path, argv: list[str]) -> int:
    """Run ``journal <argv>`` on the team's journal, in this process and
    quiet (:func:`tigerharness.worker_wait.quiet`); its exit code."""
    from tigerharness.journal import cli as journal_cli

    args = journal_cli.build_parser().parse_args(
        [*argv, "--journal-dir", str(team_dir / "journal")])
    with ww.quiet():
        try:
            return int(args.func(args) or 0)
        except Exception as exc:  # a journal command that breaks: refused
            log.error("worker: journal %s failed: %s", argv[0],
                      type(exc).__name__)
            return 1


def _driver(team_dir: Path) -> list[str]:
    """``--driver`` and the team's default persona, as the roster names
    it; nothing when the roster does not know that name (a typo, a
    renamed persona, an edit a drive can make): ``journal claim`` and
    ``release`` refuse an unknown driver with exit 2, which would read as
    a billing refusal and come back at every task (Akagi, T4b review)."""
    from tigerharness.init import team_default_persona
    from tigerharness.journal import cli as journal_cli

    given = team_default_persona(team_dir) or ""
    with ww.quiet():
        try:
            name, _ = journal_cli._resolve_persona(
                JournalPaths(team_dir / "journal"), given, "--driver")
        except Exception:
            name = None
    if not name:
        log.warning("worker: the team's default persona is not on its "
                    "roster; the journal records no driver")
        return []
    return ["--driver", name]


def _still_due(paths: JournalPaths, task_id: str) -> bool:
    """Whether the wait would name *task_id* again: it is resumable or
    startable by the journal's rules, and a worker may claim it."""
    try:
        result = ww.for_workers(ww.read_journal(paths))
    except Exception:
        return False
    return any(s.id == task_id for s in (*result.resumable(),
                                         *result.startable()))


# ---------------------------------------------------------------- records


def _record_take(team_dir: Path, session: ws.Session, task_id: str,
                 sent_back: bool, at: float,
                 boottime: float | None = None,
                 claims: int | None = None) -> bool:
    """Write the take record of *session* (task, when, whether it was sent
    back; and for the kill paths, :func:`tigerharness.worker_end.taken_at`:
    *boottime*, the take's ``CLOCK_BOOTTIME``, and *claims*, the task's
    claim count then, which names the claim the record belongs to) whole
    into the worker's state folder; True when written."""
    record: dict[str, object] = {"task": task_id, "at": at,
                                 "sent_back": sent_back}
    if boottime is not None:
        record["boottime"] = boottime
    if claims is not None:
        record["claims"] = claims
    body = json.dumps(record)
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


def _take_record(team_dir: Path, session: ws.Session,
                 task_id: str, home: Path | None = None) -> dict | None:
    """*session*'s take record when it is of *task_id*, else None (none,
    another task's, or one that cannot be read)."""
    try:
        with worker._state(team_dir, home or ws.passwd_home(),
                           make=False) as state:
            folder = worker._open_dir(state, TAKES)
            try:
                data = ws._read_record(folder, session.key)
            finally:
                os.close(folder)
        record = json.loads((data or b"").decode("utf-8"))
    except (OSError, worker._Refused, ws.Unknown, ValueError,
            RecursionError):
        return None
    if not (isinstance(record, dict) and record.get("task") == task_id
            and isinstance(record.get("at"), (int, float))
            and not isinstance(record.get("at"), bool)):
        return None
    return record


def _boottime(record: dict | None) -> float | None:
    """The take's ``CLOCK_BOOTTIME`` in a take record, kept as it is
    when the task is sent back."""
    value = None if record is None else record.get("boottime")
    if (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value > 0):
        return float(value)
    return None


def _claims(record: dict | None) -> int | None:
    """The claim count a take record was written at, kept as it is when
    the task is sent back."""
    value = None if record is None else record.get("claims")
    return (value if isinstance(value, int) and not isinstance(value, bool)
            else None)


def _claims_of(paths: JournalPaths, task_id: str) -> int | None:
    """How many times *task_id* has been claimed (its status's
    ``sessions``: a new claim adds one, a claim of a task held already
    does not), or None when it cannot be read."""
    from tigerharness.journal import deps
    from tigerharness.journal.models import JournalModelError

    try:
        status = deps.load(paths, task_id)
    except (JournalModelError, OSError):
        return None
    return None if status is None else status.sessions


def _sent_back_yet(team_dir: Path, session: ws.Session, task_id: str) -> bool:
    """Whether *task_id* may not be sent back again: it was, or the take
    record does not say it was taken by this session (missing, no good
    record, or cannot be read): then ``done`` releases it."""
    record = _take_record(team_dir, session, task_id)
    return record is None or record.get("sent_back") is not False


def _refused_twice(team_dir: Path, session: ws.Session,
                   task_id: str) -> bool:
    """Whether this session's claim of *task_id* (still due) was refused
    the time before too: its last refusal record names it. Records this
    one; True when that cannot be done (say skip, as before: no turn a
    minute)."""
    name = f"{session.key}{REFUSED_AFTER}"
    try:
        with worker._state(team_dir, ws.passwd_home(), make=True) as state:
            folder = worker._open_dir(state, TAKES, make=True)
            try:
                try:
                    before = ws._read_record(folder, name) == task_id.encode()
                except (worker._Refused, ws.Unknown):
                    before = False
                worker._write_at(folder, name, task_id.encode("utf-8"))
            finally:
                os.close(folder)
    except (OSError, worker._Refused) as exc:
        log.warning("worker: the refusal record cannot be written (%s)",
                    worker._said(exc))
        return True
    return before


def _forget_refusal(team_dir: Path, session: ws.Session) -> None:
    """Remove this session's refusal record (a take that went through):
    the next refusal is the first again."""
    try:
        with worker._state(team_dir, ws.passwd_home(), make=False) as state:
            folder = worker._open_dir(state, TAKES)
            try:
                os.unlink(f"{session.key}{REFUSED_AFTER}", dir_fd=folder)
            finally:
                os.close(folder)
    except (OSError, worker._Refused):
        pass


def _hands_out_nothing(team_dir: Path, session: ws.Session) -> bool:
    """Whether ``take`` would hand this session nothing now, whatever the
    task: refused for good, the worker held back, or either cannot be
    told. A send-back starts a helper too, so none then (Sakuragi, T4b
    attack 3)."""
    try:
        return bool(ws.refused(team_dir, session)
                    or ws.held_back(team_dir))
    except ws.Unknown:
        return True


def _stop_or_pause(paths: JournalPaths, task_id: str, session_id: str,
                   now: float) -> bool:
    """Whether a stop was asked of the task, the plan's usage pause is on,
    or the session's lease shows the task taken more than
    :data:`tigerharness.stop_check.TASK_HOURS` hours ago (the stop check's
    request; any of these that cannot be told counts: no send-back
    then)."""
    from tigerharness.journal.cli import _load_task

    with ww.quiet():
        try:
            status = _load_task(paths, task_id)
        except Exception:
            status = None
    if status is None or status.stop_asked:
        return True
    if stop_check.taken_long_ago(paths.root, session_id, task_id, now):
        return True
    try:
        with ww.quiet():
            return bool(usage_guard.why_paused(
                paths, now, ww.own_plan(paths)))
    except Exception:
        return True


def _on_model(team_dir: Path, task_id: str) -> str:
    """:data:`ON_MODEL` for *task_id*, "" when its persona names no model."""
    model = agent_check.task_model(team_dir, task_id)
    return ON_MODEL.format(model=model) if model else ""


def _never_began(team_dir: Path, paths: JournalPaths, task_id: str,
                 record: dict | None, now: float, clock: float) -> bool:
    """Whether *task_id* was handed over twice since it was taken (its take
    *record*), on its persona's own model, and nothing was written into its
    ``progress.md`` since: neither helper began."""
    boottime = _boottime(record)
    if (record is None or record.get("sent_back") is not True
            or boottime is None
            or not agent_check.task_model(team_dir, task_id)):
        return False
    try:
        wrote = os.lstat(paths.task_dir(task_id) / "progress.md").st_mtime
    except OSError:
        return False
    return wrote < now - (clock - boottime)


# ---------------------------------------------------------------- take


def take(team_dir: Path, task_id: str, *, out: TextIO,
         env: dict[str, str] | None = None,
         find: Callable[[Path], ws.Session] = ws.find,
         notifier: worker.Notifier | None = None,
         epoch: Callable[[], float] = time.time,
         leftovers: Callable[[Path, ws.Session], object] | None = None,
         clock: Callable[[], float] | None = None) -> int:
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
    (leftovers or we.leftovers)(team_dir, session)
    held = ww.held_by(paths, session)
    if held is not None and held != task_id:
        print(ww.HOLDS.format(id=held) if ww.is_task_id(held) else ww.HOLDS_ODD,
              file=out)
        return REFUSED
    try:
        why = ws.refused(team_dir, session)
    except ws.Unknown:
        print(CANNOT_TELL, file=out)
        return REFUSED
    if why:
        log.info("worker take: this session is refused for good (%s)", why)
        if held == task_id:  # its own task first: `done` releases it
            # (no send-back to a refused session; Akagi, T4b review)
            print(ww.HOLDS.format(id=held), file=out)
            return REFUSED
        if why != ws.WINDOW:
            print(ws.stopped_words(team_dir, why, ws.refused_tools(
                team_dir, session)), file=out)
        print(FOR_GOOD_LINES.get(why, ww.FOR_GOOD_WORDS), file=out)
        return FOR_GOOD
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
    from tigerharness.journal import cli as journal_cli

    # Before the claim: what started before it is no work of this task.
    boottime = (clock or we._clock)()
    code = _journal(team_dir, ["claim", task_id, *_driver(team_dir)])
    if code == 2 and ww._billing_refused(paths, epoch()):
        print(BILLING, file=out)
        return REFUSED
    if code == journal_cli.AT_LIMIT:  # another took the last place first
        print(AT_LIMIT, file=out)
        return REFUSED
    if code != 0:
        due = _still_due(paths, task_id)
        print(NOT_FREE if not due else SKIP.format(id=task_id)
              if _refused_twice(team_dir, session, task_id) else ONCE,
              file=out)
        return REFUSED
    now = epoch()
    _forget_refusal(team_dir, session)
    record = _take_record(team_dir, session, task_id)
    if held != task_id or record is None:
        # Held already but with no record (claimed by hand): when it was
        # claimed is not known, so no time for the kill paths, which then
        # count from the session's start and the check's first sighting.
        _record_take(team_dir, session, task_id, False, now,
                     boottime if held != task_id else None,
                     _claims_of(paths, task_id))
        taken_at = now
    else:  # a take again (after a compaction) keeps its count and its
        # time (Sakuragi, T4b attack 1); a time to come counts as now
        taken_at = record["at"] if 0 < record["at"] <= now else now
    ww.write_lease(team_dir, session,
                   _owner.session_id(env) or "", now,
                   task=task_id, taken_at=taken_at)
    log.info("worker take: task %s is this session's", task_id)
    print(TAKEN.format(id=task_id, model=_on_model(team_dir, task_id)),
          file=out)
    return OK


# ---------------------------------------------------------------- done


def done(team_dir: Path, task_id: str, *, out: TextIO,
         env: dict[str, str] | None = None,
         find: Callable[[Path], ws.Session] = ws.find,
         notifier: worker.Notifier | None = None,
         epoch: Callable[[], float] = time.time,
         leftovers: Callable[[Path, ws.Session], object] | None = None,
         clock: Callable[[], float] | None = None) -> int:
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
    (leftovers or we.leftovers)(team_dir, session)
    session_id = _owner.session_id(env) or ""
    try:
        held = ww.holding(paths, session)
    except ws.Unknown:
        print(DONE_CANNOT_TELL.format(id=task_id), file=out)
        return REFUSED
    if held is not None and held != task_id:
        print(ww.HOLDS.format(id=held) if ww.is_task_id(held) else ww.HOLDS_ODD,
              file=out)
        return REFUSED
    if held is None:
        ww.write_lease(team_dir, session, session_id, epoch())
        log.info("worker done: task %s is released", task_id)
        print(RELEASED, file=out)
        return OK
    stopped = _stop_or_pause(paths, task_id, session_id, epoch())
    record = _take_record(team_dir, session, task_id)
    if not (stopped
            or _sent_back_yet(team_dir, session, task_id)
            or _hands_out_nothing(team_dir, session)):
        if _record_take(team_dir, session, task_id, True, epoch(),
                        _boottime(record), _claims(record)):
            log.info("worker done: task %s is sent back once", task_id)
            print(SEND_BACK.format(
                id=task_id, model=_on_model(team_dir, task_id),
                prompt=SEND_BACK_PROMPT.format(id=task_id)), file=out)
            return OK
    model = agent_check.named(team_dir, agent_check.persona_of(
        team_dir, task_id)) if not stopped and _never_began(
            team_dir, paths, task_id, record, epoch(),
            (clock or we._clock)()) else ""
    if model:
        log.warning("worker done: no helper of task %s could begin on the "
                    "model %s; blocked", task_id, model)
        how = ["--state", "blocked", "--next-action",
               NO_MODEL.format(id=task_id, model=model)]
    else:
        log.warning("worker done: task %s was left claimed; released", task_id)
        how = ["--next-action", LEFT_CLAIMED]
    if _journal(team_dir, ["release", task_id, *_driver(team_dir),
                           *how]) == 0 and model:
        worker._send(NO_MODEL_NOTE.format(team=team_dir.name, id=task_id,
                                          model=model), notifier, base=team_dir)
    try:
        still = ww.holding(paths, session)
    except ws.Unknown:
        print(DONE_CANNOT_TELL.format(id=task_id), file=out)
        return REFUSED
    if still is not None:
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
