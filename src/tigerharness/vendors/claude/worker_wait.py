"""``tigerharness worker wait``: a worker waits for a task without spending
tokens (the team's ``knowledge/workers-plan.md``, 3.3 and 3.4).

The waiting session runs this as a background command, then ends its turn
with one line ("Waiting for work."): nothing reaches the model while it
runs. It shares its loop with ``helper wait`` (:mod:`tigerharness.wait_loop`).

**The look.** Every :data:`~tigerharness.wait_loop.NAP_S` it asks the
journal whether a task is due for a worker, by ``journal due``'s rules (an
idle or crashed task first, then a pending one, the important ones first;
waiting, paused, blocked, parked and at-the-cap tasks never) but not the
computer's drive slots. Workers and drives together work at most as many
tasks as ``journal parallel`` says (:mod:`tigerharness.journal.limit`): at
that limit the wait names no task, says so once (:data:`FULL`) and goes on
waiting. In a team with a teammate on another vendor only the tasks that a
worker's tool may claim are due (:func:`for_workers`), and a place that is
free is left for a task of another vendor that goes first on the board and
that the drive timer's last check named
(:func:`tigerharness.next_drive.places_kept`; ADR 0019, section 10). Nothing is due while a task entry cannot be read (the queue is
not trusted, as for drives), for a day after a claim was refused for
billing (``journal/.billing-refused``), outside the team's work hours
(:mod:`tigerharness.work_hours`), or while the Claude plan is used to one of
the team's usage lines, or while either cannot be used. A file walk; no
model. A task due: it prints, in fixed words, "Task `<id>` is due: claim it
with `tigerharness worker take <id>`.", the id only when it has a task id's
shape, and ends with exit 0: its end wakes the session whatever the code
(measured on Claude Code 2.1.346, 2026-12-28), and the Claude app shows any
other as a red "Failed". Nothing due for :data:`WAIT_MINUTES`: "Still
nothing due: start the wait again.", exit 0 too. The skill runs it under Bash's
``timeout`` of 100 minutes, below the 2-hour longest, so Claude Code's
notice never says not to start it again.

**Never an end at once.** A wait that ends within :data:`HOLD_S` of its
start (a task was due already, or a refusal) says its words and holds its
end until then (:func:`main`): Claude Code tells the session of a background
command's end, and one that comes inside the turn that started the wait was
once taken by the model for its own writing: it ended the turn, and nothing
could wake it again (2026-12-25). A turn ends 1 to 4 seconds after it
starts the wait (measured over 47 waits), so the end comes as a turn of its
own.

**Old code.** A wait lives through each update of tigerharness, and what it
loads after one no longer fits what it loaded before: on 2026-12-26 every
look of three waits failed from a landing on, each read as "nothing due",
beside a waiting task. So each look first compares the package's files with
those the wait started on (:class:`Code`): once they differ, and have stood
still for :data:`SETTLE_S` (an update writes them one after another), the
wait ends with "Still nothing due: start the wait again.", and the next one
loads the new code. Nothing is handed out meanwhile.

**A look that fails** is not "nothing due" either: after :data:`FAILS_MAX`
in a row the wait ends the same way, and the team's log channel hears it,
once a day (:func:`_failing`). When a wait of the team ended so within the
last :data:`WAIT_MINUTES`, a new start most likely does not help: this one
goes on looking to its time, so a fault that lasts costs no turn every few minutes.
The refusals above (a usage line or work hours file that cannot be used
among them) are answers, not failures.

**The session** is found from this process's own parents
(:func:`tigerharness.worker_session.find`), never from ``CLAUDE_PID``: run
from anywhere but a session of the team's worker server, the wait refuses
(exit 1) and records nothing. It ends, in silence (exit 0), once that
session is gone, and refuses to start while the session holds a task.

**The seat belt.** The first wait of a session carries ``--tools``, every
tool name the session can call or load, deferred ones too, written before
it has read any task; only that list is judged (a later one may come from
a task's text, and must not refuse its own worker), and a session with no
verdict recorded yet is judged at its next wait. The wait hands out nothing
when a name starts with
``mcp__``, is one a worker is denied (:data:`tigerharness.worker.LOOK_DENY`),
or is not on the reviewed list (:data:`tigerharness.worker.WORKER_TOOLS`).
It is the model's own word, so it catches a Claude Code update, not an
attacker. A session it refuses is refused for good, recorded in the team's
state folder by :func:`tigerharness.worker_session.record`: the wait ends at
once with exit 3 and "Refused: do not start the wait again.", on which the
``worker`` skill stops, its one line the "Stopped: ..." printed above that
(:func:`tigerharness.worker_session.stopped_words`: which tool, and to tell
the main chat); a later wait from that session hands out nothing, waits out
its time and ends with the same words and code, so a refused session takes
no turn in between. The names are the model's text: only those of the shape
of Claude Code's own are printed, recorded or logged, a few of them, and the
others counted.

``--skip <id>`` (again for each) leaves a task out of both lists, the
resumable and the pending: the skill names each task whose refused
``take`` said to skip it, so a refusal that lasts cannot make the session
take a turn a minute (Sakuragi, attacks 1 and 2). When the records
of refused sessions cannot be looked at, or systemd gives no answer in
time (:class:`~tigerharness.worker_session.Unknown`), the wait hands out
nothing and ends after its time with "Still nothing due". A session that
holds a task is told so before any list is judged. Nor is anything handed
out while the team's worker is held back
(:func:`tigerharness.worker_session.held_back`: the binary changed under
the server, which also tells the Operator once a day, or a loadable file in
``.worker`` differs from ``prepare``'s copy or is extra): ``take`` would
refuse every task, so the wait names none. A session refused because it
was open during a window (plan 3.2) ends with its own words
(:data:`FOR_GOOD_WINDOW`): reopening a chat helps there, unlike the seat
belt's.

**The lease**, ``journal/.workers/<session id>.json`` (pid, start time and
boot id, all from ``/proc``, since when it has had no task, over all its
waits since the last one; no task yet), is for
the roll call, and counts for nothing alone; a session refused for good
writes none. It is written the way files
are written in a folder a drive can write (:func:`tigerharness.worker._write_at`,
through folders opened without following a link); a lease that cannot be
written is logged, and the wait goes on. The wait reads no lease but its
own, for that time.
"""
from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Iterator, Mapping, TextIO

from tigerharness import next_drive, usage_guard, wait_loop
from tigerharness.journal import board
from tigerharness.journal import due as _due
from tigerharness.journal import limit as _limit
from tigerharness.journal import owner as _owner
from tigerharness.journal.models import Status
from tigerharness.journal.paths import JournalPaths
from tigerharness.journal.sweep import SweepResult, sweep

from . import worker
from . import worker_session as ws
from .tool_check import denies

log = logging.getLogger("tigerharness.vendors.claude.worker_wait")

#: How long one wait waits, in minutes: the skill's Bash timeout is 100.
WAIT_MINUTES = 90
#: How long after its start a wait ends at the earliest, in seconds.
HOLD_S = 20.0
#: How long the package's files must stand still after a change before the
#: wait ends for it, in seconds, and how many looks in a row may fail.
SETTLE_S = 10.0
FAILS_MAX = 3
#: The keys of the team's record of notes (:func:`tigerharness.worker._told`):
#: when a wait last ended for failed looks, and when the channel was told.
ENDED_KEY = "wait-failing-ended"
SAID_KEY = "wait-failing-said"
#: The vendor whose tool a worker runs on.
VENDOR = "claude"
#: How a wait ended: the session is gone; refused (its line says what to
#: do); news for the session (a task due, or the time is up); refused for
#: good. They are the exit codes too, but WAKE, a normal end: :func:`main`
#: ends with 0 for it.
GONE = 0
REFUSED = 1
WAKE = 2
FOR_GOOD = 3

STILL = "Still nothing due: start the wait again."
#: Said once in a wait that finds a task due with the limit reached.
FULL = ("The team works as many tasks at once as its limit allows (`journal "
        "parallel`): this wait goes on until one is finished.")
FOR_GOOD_WORDS = "Refused: do not start the wait again."
#: The last line for a session open during a window (plan 3.2): reopening
#: helps, unlike the seat belt's.
FOR_GOOD_WINDOW = ("Refused for good: this session was open while a file it "
                   "may load changed. Do not start the wait again.")
NOT_A_WORKER = ("Not a worker: {why}, so this session waits for no task "
                "here. Don't start the wait again.")
NAME_TOOLS = ("Name the tools first: the first wait of a session lists, with "
              "--tools, every tool this session can call or load, deferred "
              "ones too (Bash among them). Start the wait again with them.")
HOLDS = ("This session still holds task `{id}`: finish or release it before "
         "the next wait.")
HOLDS_ODD = ("Stopped: this session holds a task whose id has no task id's "
             "shape. Tell the Operator.")
#: The folder of leases in the journal, and the most bytes of a session id.
LEASES = ".workers"
#: A task id's shape (``stop_check``'s bound) and the most tool names read.
ID_MAX = 80
TOOLS_MAX = 500
TOOL_MAX = 200


def due_words(task_id: str) -> str:
    return (f"Task `{task_id}` is due: claim it with `tigerharness worker "
            f"take {task_id}`.")


def is_task_id(text: object) -> bool:
    """Whether *text* has a journal task id's shape: lower-case letters,
    digits and hyphens, eight digits first and eight hex digits last
    (:func:`tigerharness.journal.ids.new_task_id`), at most :data:`ID_MAX`
    long. Only such a text is ever printed."""
    if not (isinstance(text, str) and 0 < len(text) <= ID_MAX
            and set(text) <= set("abcdefghijklmnopqrstuvwxyz0123456789-")):
        return False
    parts = text.split("-")
    return (len(parts) >= 3 and all(parts)
            and len(parts[0]) == 8 and parts[0].isdigit()
            and len(parts[-1]) == 8
            and all(c in "0123456789abcdef" for c in parts[-1]))


def is_session_id(text: object) -> bool:
    """Whether *text* has a session id's shape (a UUID), as a lease's name."""
    return isinstance(text, str) and ws._is_uuid(text)


# ---------------------------------------------------------------- the belt


def tool_names(text: str) -> list[str]:
    """The names in ``--tools``: split at commas and white space, each once."""
    return list(dict.fromkeys(text.replace(",", " ").split()))


def belt_problems(names: Iterable[str], *,
                  reviewed: Mapping[str, str] | None = None,
                  deny: tuple[str, ...] | None = None) -> dict[str, list[str]]:
    """Those of *names* that fail the seat belt, by rule: ``mcp`` (a name
    that starts with ``mcp__``), ``denied`` (one *deny* names:
    :data:`~tigerharness.worker.LOOK_DENY` unless given) and
    ``unreviewed`` (one not in *reviewed*:
    :data:`~tigerharness.worker.WORKER_TOOLS` unless given), each name by
    the first rule it fails. Empty when every name passes."""
    reviewed = worker.WORKER_TOOLS if reviewed is None else reviewed
    deny = worker.LOOK_DENY if deny is None else deny
    found: dict[str, list[str]] = {}
    for name in names:
        rule = ("mcp" if name.startswith("mcp__") else
                "denied" if denies(name, deny) else
                "unreviewed" if name not in reviewed else "")
        if rule:
            found.setdefault(rule, []).append(name)
    return found


# ---------------------------------------------------------------- the code


#: The whole package's folder: a change to any of it counts.
PACKAGE = Path(__file__).resolve().parents[2]


def code_files(root: Path | None = None) -> frozenset[tuple[str, int, int, int]]:
    """Each Python file of the package (at *root*, for tests) with what
    changes when an update writes it (inode, size, time of its last write).
    Empty when they cannot be listed, as in the middle of an update."""
    found = []
    try:
        for folder, _, names in os.walk(root or PACKAGE):
            for name in names:
                if name.endswith(".py"):
                    path = os.path.join(folder, name)
                    st = os.stat(path)
                    found.append((path, st.st_ino, st.st_size, st.st_mtime_ns))
    except OSError:  # one went while they were listed
        return frozenset()
    return frozenset(found)


class Code:
    """The package's files as they were when this process started, against
    those on disk now (*files* is for tests)."""

    def __init__(self, files: Callable[[], frozenset] = code_files) -> None:
        self._files = files
        self._start = self._last = files()

    def changed(self) -> bool | None:
        """False while the files are those of the start; None when they
        are not, but changed since the last call too (or cannot be listed):
        an update may be half done; True once they stand still."""
        now, last = self._files(), self._last
        self._last = now
        if now == self._start:
            return False
        return True if now and now == last else None


# ---------------------------------------------------------------- the look


class LookFailed(Exception):
    """A look that broke, not one that found nothing; its text is fixed
    words and an exception's type."""


@contextlib.contextmanager
def quiet() -> Iterator[None]:
    """Nothing the journal's code prints or logs meanwhile reaches the
    session: its words may hold a task's text (W4), such as the sweep's
    MISPLACED warning, which names a ``status.json``'s ``journal_root``
    (Sakuragi, T4b attack 1). The root log's stream handlers write to a
    sink meanwhile, and so do stdout and stderr (Python's last-resort
    handler writes to the latter)."""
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


def read_journal(paths: JournalPaths):
    """The journal's sweep, read only and :func:`quiet`; raises what the
    sweep raises."""
    with quiet():
        return sweep(paths, read_only=True)


def for_workers(result: SweepResult) -> SweepResult:
    """*result* with only the tasks a worker may claim to start or resume:
    all of them in a team with one vendor."""
    with quiet():
        return result.for_session(VENDOR)


def due_task(paths: JournalPaths, now: float, *,
             paused: Callable[[JournalPaths, float], str] | None = None,
             skip: frozenset[str] = frozenset()) -> str | None:
    """The id of the task due for a worker now, but those in *skip*, or
    None (module docstring). *paused* is
    :func:`tigerharness.usage_guard.why_paused` unless given. Never
    raises: a look that broke (:func:`due_now`) is logged, and None."""
    try:
        return due_now(paths, now, paused=paused, skip=skip)
    except LookFailed as exc:
        log.warning("worker wait: %s; nothing is handed out", exc)
        return None


def due_now(paths: JournalPaths, now: float, *,
            paused: Callable[[JournalPaths, float], str] | None = None,
            skip: frozenset[str] = frozenset(),
            at_limit: Callable[[], None] = lambda: None) -> str | None:
    """:func:`due_task`, but raising :class:`LookFailed` when the journal
    or the team's limit cannot be read or the usage lines cannot be judged.
    *at_limit* is called when only the limit keeps a task from being due."""
    try:
        result = read_journal(paths)
        view = for_workers(result)
    except Exception as exc:
        raise LookFailed(f"the journal cannot be read "
                         f"({type(exc).__name__})") from None
    if result.malformed:
        log.info("worker wait: %d task entries cannot be read; nothing is "
                 "handed out", len(result.malformed))
        return None
    # Left out of each list before choosing: a skipped task, or one without
    # a task id's shape, that is resumable must not hide the pending ones
    # (Sakuragi, attacks 2 and 3).
    resumable, startable = view.resumable(), view.startable()
    odd = sum(not is_task_id(s.id) for s in (*resumable, *startable))
    if odd:
        log.warning("worker wait: %d due task(s) have no task id's shape",
                    odd)

    def kept(statuses: list[Status]) -> list[Status]:
        return [s for s in statuses if s.id not in skip and is_task_id(s.id)]
    tasks = kept(resumable) or kept(startable)
    if not tasks:
        return None
    if _billing_refused(paths, now):
        log.info("worker wait: a claim was refused for billing in the last "
                 "day; nothing is handed out")
        return None
    try:
        with quiet():
            why = (paused(paths, now) if paused else
                   usage_guard.why_paused(paths, now, own_plan(paths)))
    except usage_guard.LineError:  # a refusal, as for drives
        log.warning("worker wait: a usage line or the work hours cannot be "
                    "used (`tigerharness journal usage` says why); nothing "
                    "is handed out")
        return None
    except Exception as exc:
        raise LookFailed(f"the usage lines cannot be judged "
                         f"({type(exc).__name__})") from None
    if why:
        log.info("worker wait: at the usage line, or outside the work hours; "
                 "nothing is handed out")
        return None
    try:
        most, left = _limit.places(paths, result)
    except board.BoardError:
        raise LookFailed("the team's limit cannot be read (`tigerharness "
                         "journal parallel` says why)") from None
    if not left:
        log.info("worker wait: workers and drives work as many tasks as the "
                 "team's limit of %d; nothing is handed out", most)
        at_limit()
        return None
    kept = next_drive.places_kept(paths, result, view, tasks[0].id, now)
    if len(kept) >= left:
        log.info("worker wait: %d free place(s), kept for older tasks that "
                 "the drive timer starts on another vendor's tool (%s); "
                 "nothing is handed out", left, ", ".join(sorted(kept)))
        return None
    return tasks[0].id


def own_plan(paths: JournalPaths) -> str | None:
    """Whose plan and refused claims hold a worker back: Claude's, in the
    words of :mod:`tigerharness.usage_guard`."""
    with quiet():
        return usage_guard.other(paths, VENDOR)


def _billing_refused(paths: JournalPaths, now: float) -> bool:
    """Whether ``journal due`` would refuse for a claim refused for
    billing (:func:`tigerharness.journal.due.read_refusal`'s age, read
    with ``stat`` alone: no file is opened, so a FIFO cannot hang it)."""
    try:
        age = now - os.stat(paths.root / usage_guard.file_of(
            _due.REFUSAL_MARKER, own_plan(paths))).st_mtime
    except (OSError, ValueError):
        return False
    return age < _due.REFUSAL_TTL_S


def held_by(paths: JournalPaths, session: ws.Session) -> str | None:
    """The id of a task *session* holds by the journal's claims (each
    claim's owner: pid, start time and boot), or None; None too when the
    journal cannot be read (the claim, not the wait, is the wall)."""
    try:
        return holding(paths, session, strict=False)
    except ws.Unknown:
        return None


def holding(paths: JournalPaths, session: ws.Session, *,
            strict: bool = True) -> str | None:
    """:func:`held_by`, but raising :class:`ws.Unknown` when the journal
    cannot be read, and (*strict*) when any task entry cannot be: the one
    it holds may be among them."""
    try:
        result = read_journal(paths)
    except Exception as exc:
        log.warning("worker wait: the journal cannot be read: %s",
                    type(exc).__name__)
        raise ws.Unknown("the journal cannot be read") from None
    if strict and result.malformed:
        log.warning("worker: %d task entries cannot be read",
                    len(result.malformed))
        raise ws.Unknown("a task entry cannot be read")
    for status in (*result.in_progress_busy, *result.in_progress_crashed,
                   *result.in_progress_idle):
        held = status.owner
        if (held is not None and held.pid == session.pid
                and held.starttime == session.starttime
                and held.boot_id == session.boot_id):
            return status.id
    return None


# --------------------------------------------------------------- the lease


def write_lease(team_dir: Path, session: ws.Session, session_id: str,
                since: float, *, task: str | None = None,
                taken_at: float | None = None) -> bool:
    """Write the session's lease, ``journal/.workers/<session_id>.json``
    (module docstring), with the *task* ``worker take`` gave it and when
    (*taken_at*, for the stop check's four-hour request). With no *task*
    it keeps the time the session's own lease says it has had none, else
    writes *since*. True when it was written; never raises."""
    if not is_session_id(session_id):
        log.warning("worker wait: no session id of a session id's shape; "
                    "no lease")
        return False
    if task is None:
        before = idle_since(read_lease(team_dir, f"{session_id}.json"), session)
        since = since if before is None else min(before, since)
    body = {"pid": session.pid, "starttime": session.starttime,
            "boot_id": session.boot_id,
            "waiting_since": datetime.fromtimestamp(
                since, timezone.utc).isoformat(timespec="seconds"),
            "task": task if is_task_id(task) else None,
            "taken_at": None if taken_at is None else datetime.fromtimestamp(
                taken_at, timezone.utc).isoformat(timespec="seconds")}
    try:
        with worker._opened(team_dir, "journal") as journal:
            folder = worker._open_dir(journal, LEASES, make=True)
            try:
                worker._write_at(folder, f"{session_id}.json",
                                 (json.dumps(body) + "\n").encode("utf-8"))
            finally:
                os.close(folder)
    except (OSError, worker._Refused) as exc:
        log.warning("worker wait: the lease cannot be written (%s)",
                    worker._said(exc))
        return False
    return True


#: The most bytes read of a lease.
LEASE_MAX = 4096


def read_lease(team_dir: Path, name: str) -> dict | None:
    """The lease file *name*, or None when there is none that can be read.
    A drive can write it: it counts for nothing but a time shown."""
    try:
        with worker._opened(team_dir, "journal", LEASES) as folder:
            body = json.loads(worker._read_at(folder, name, LEASE_MAX))
    except (OSError, worker._Refused, ValueError, RecursionError):
        return None
    return body if isinstance(body, dict) else None


def is_lease_of(lease: dict | None, session: ws.Session) -> bool:
    """Whether *lease* names *session*: its process, by pid, start time and
    boot."""
    return lease is not None and (
        lease.get("pid"), lease.get("starttime"), lease.get("boot_id")) == (
            session.pid, session.starttime, session.boot_id)


def idle_since(lease: dict | None, session: ws.Session) -> float | None:
    """Since when *session* has had no task, by its own *lease* (epoch
    seconds), or None: another session's, one with a task, or no time."""
    if (not is_lease_of(lease, session)
            or lease.get("task") is not None):  # type: ignore[union-attr]
        return None
    try:
        return datetime.fromisoformat(
            lease["waiting_since"]).timestamp()  # type: ignore[index]
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return None


# --------------------------------------------------------- looks that fail


def _failing(team_dir: Path, home: Path | None, now: float,
             channel: worker.Notifier | None) -> bool:
    """:data:`FAILS_MAX` looks in a row failed: tell the team's log channel,
    unless it was told in the last day, and answer whether the wait ends
    now (module docstring): not when one of the team ended so lately, nor
    when that cannot be recorded (else each wait would end so)."""
    home = home or ws.passwd_home()
    told = worker._told(team_dir, home, now)
    end = now - told.get(ENDED_KEY, 0.0) >= WAIT_MINUTES * 60
    said = now - told.get(SAID_KEY, 0.0) < worker.TOLD_AGAIN_S
    if not said and worker.post_log(
            team_dir, f"The looks of a waiting worker of {team_dir.name} for "
            f"work fail, so it takes no task. It starts its wait afresh by "
            f"itself, which helps when tigerharness was just updated. If "
            f"tasks stay untaken, tigerharness's log says what fails "
            f"(\"worker wait: a look failed\").", channel):
        told[SAID_KEY] = now
    if end:
        told[ENDED_KEY] = now
    try:
        worker._keep_told(team_dir, home, told)
    except (OSError, worker._Refused) as exc:
        log.warning("worker wait: that its looks fail cannot be recorded "
                    "(%s); it goes on looking", worker._said(exc))
        return False
    return end


# ---------------------------------------------------------------- the wait


def wait(team_dir: Path, session: ws.Session, *, tools: str | None,
         out: TextIO, session_id: str = "", minutes: float = WAIT_MINUTES,
         skip: frozenset[str] = frozenset(),
         home: Path | None = None,
         alive: Callable[[], bool] | None = None,
         look: Callable[[], str | None] | None = None,
         holds: Callable[[], str | None] | None = None,
         held_back: Callable[[], str] | None = None,
         reviewed: Mapping[str, str] | None = None,
         deny: tuple[str, ...] | None = None,
         code: Code | None = None,
         channel: worker.Notifier | None = None,
         clock: Callable[[], float] = time.monotonic,
         sleep: Callable[[float], None] = time.sleep,
         epoch: Callable[[], float] = time.time) -> int:
    """Wait for a task for *session* of the team at *team_dir*, with the
    seat belt on *tools* (``--tools``; None when not given); see the module
    docstring. *alive*, *look*, *holds* and *held_back* are for tests
    (default: the session's process, :func:`due_now` and :func:`holding`
    on the team's journal, and
    :func:`tigerharness.worker_session.held_back`), as are *reviewed* and
    *deny* (the belt's lists) and *channel* (the team's log channel). *code*
    is the package as this process loaded it."""
    paths = JournalPaths(team_dir / "journal")
    alive = alive or (lambda: ws.alive(session))
    said_full = False

    def say_full() -> None:
        nonlocal said_full
        if not said_full:
            print(FULL, file=out, flush=True)
        said_full = True

    look = look or (lambda: due_now(paths, epoch(), skip=skip,
                                    at_limit=say_full))
    code = code or Code()
    holds = holds or (lambda: holding(paths, session))
    held_back = held_back or (lambda: ws.held_back(team_dir, home=home))
    start = clock()
    why, verdict, unknown, unsure = "", None, False, False
    # First of all, and before the belt judges a list: a session that
    # holds a task has read one, and a list given now may come from its
    # text (Akagi, review: a first pass that was never written); and a
    # session refused for good hands its task back with `done` before it
    # stops (Akagi, T4b review: it stranded the task). Whether it holds
    # one cannot be told (a task entry that cannot be read): it may, so no
    # list is judged and nothing is handed out until it can be told, each
    # look asking again (``found`` below); nor is it sent to `done` at
    # once, which cannot tell either (Sakuragi, T4b attack 2: the two sent
    # the session back and forth, a turn each time).
    try:
        held = holds()
    except ws.Unknown:
        held, unsure = None, True
    if held is not None:
        print(HOLDS.format(id=held) if is_task_id(held) else HOLDS_ODD,
              file=out)
        return REFUSED
    try:
        why = ws.refused(team_dir, session, home=home)
        verdict = None if why else ws.belt(team_dir, session, home=home)
    except ws.Unknown:
        unknown = True
    if unknown:
        log.warning("worker wait: the records of refused sessions cannot be "
                    "looked at; nothing is handed out in this wait")
    elif why:
        log.info("worker wait: this session is refused for good (%s); it "
                 "waits out its time", why)
    elif unsure:
        log.warning("worker wait: whether this session holds a task cannot "
                    "be told; nothing is handed out until it can")
    elif verdict == ws.PASSED:
        # Judged at the session's first wait, before it had read a task: a
        # later list may come from a task's text (a helper's command), and
        # must not refuse its own worker.
        if tools is not None:
            log.info("worker wait: the session's tools were judged at its "
                     "first wait; this list is not")
    elif tools is None:
        print(NAME_TOOLS, file=out)
        return REFUSED
    else:
        names = tool_names(tools)[:TOOLS_MAX + 1]
        if (len(names) > TOOLS_MAX or "Bash" not in names
                or any(len(n) > TOOL_MAX for n in names)):
            print(NAME_TOOLS, file=out)
            return REFUSED
        problems = belt_problems(names, reviewed=reviewed, deny=deny)
        if problems:
            log.error("worker wait: the seat belt refuses this session for "
                      "good: %s", ", ".join(f"{len(which)} {rule}" for rule, which
                                            in sorted(problems.items())))
            bad = [name for which in problems.values() for name in which]
            ws.record(team_dir, session, ws.REFUSED, home=home, now=epoch(),
                      tools=bad)
            print(ws.stopped_words(team_dir, ws.SEAT_BELT, ws.said_tools(bad)),
                  FOR_GOOD_WORDS, sep="\n", file=out)
            return FOR_GOOD
        if not ws.record(team_dir, session, ws.PASSED, home=home, now=epoch()):
            # Another wait of the session may have refused it meanwhile.
            try:
                why = ws.refused(team_dir, session, home=home)
            except ws.Unknown:
                unknown = True
    idle = unknown or bool(why)  # hands out nothing
    if not (idle or unsure):  # a lease with no task while one may be held
        # would wipe the time `take` gave it (the four hours)
        write_lease(team_dir, session, session_id, epoch())

    fails = 0

    def found() -> float | wait_loop.Ended:
        nonlocal fails
        if not why:  # one refused for good takes no turn before its time
            changed = code.changed()
            if changed is None:
                return SETTLE_S
            if changed:
                log.info("worker wait: tigerharness's code changed since this "
                         "wait started; it ends, so that the next one loads "
                         "the new code")
                print(STILL, file=out)
                return wait_loop.Ended(WAKE)
        try:
            got = one_look()
        except Exception as exc:
            fails += 1
            log.warning("worker wait: a look failed, %d in a row (%s); "
                        "nothing is handed out", fails,
                        exc if isinstance(exc, LookFailed)
                        else type(exc).__name__)
            if fails == FAILS_MAX and _failing(team_dir, home, epoch(),
                                               channel):
                print(STILL, file=out)
                return wait_loop.Ended(WAKE)
            return wait_loop.NAP_S
        fails = 0
        return got

    def one_look() -> float | wait_loop.Ended:
        nonlocal unsure
        if unsure:
            try:
                held = holds()
            except ws.Unknown:
                if not idle and held_back() == worker.BINARY_MOVED:
                    worker.tell_binary(team_dir, ws.passwd_home(), None,
                                       epoch)  # the note goes on
                return wait_loop.NAP_S
            if held is not None:
                print(HOLDS.format(id=held) if is_task_id(held) else HOLDS_ODD,
                      file=out)
                return wait_loop.Ended(REFUSED)
            unsure = False
            if not idle:
                if verdict != ws.PASSED:  # its list was not judged: the
                    print(STILL, file=out)  # next wait judges it
                    return wait_loop.Ended(WAKE)
                write_lease(team_dir, session, session_id, epoch())
        if idle:
            return wait_loop.NAP_S
        back = held_back()
        if back:
            # A refusal that holds for every task: `take` would refuse each
            # (T4a's attack 1), so nothing is named.
            log.info("worker wait: held back (%s); nothing is handed out",
                     back)
            if back == worker.BINARY_MOVED:
                worker.tell_binary(team_dir, ws.passwd_home(), None, epoch)
            return wait_loop.NAP_S
        task = look()
        if task is not None and is_task_id(task):
            log.info("worker wait: task %s is due", task)
            print(due_words(task), file=out)
            return wait_loop.Ended(WAKE)
        return wait_loop.NAP_S

    def at_end() -> int:
        # Refused, but whether it still holds a task could not be told:
        # not "for good" yet, or the skill would stop with the task held;
        # the next wait asks again (Akagi, T4b review).
        done_for = bool(why) and not unsure
        if done_for and why != ws.WINDOW:
            print(ws.stopped_words(team_dir, why, ws.refused_tools(
                team_dir, session, home=home)), file=out)
        print((FOR_GOOD_WINDOW if why == ws.WINDOW else FOR_GOOD_WORDS)
              if done_for else STILL, file=out)
        return FOR_GOOD if done_for else WAKE

    ended = wait_loop.run(found, alive=alive, end=start + minutes * 60,
                          at_end=at_end, clock=clock, sleep=sleep)
    if ended is None:
        log.info("worker wait: its session is gone")
        return GONE
    return ended


def main(team_dir: Path, tools: str | None, *,
         skip: Iterable[str] = (),
         env: Mapping[str, str] | None = None,
         out: TextIO | None = None,
         clock: Callable[[], float] = time.monotonic,
         sleep: Callable[[float], None] = time.sleep) -> int:
    """``worker wait``: :func:`_main`, its end held until :data:`HOLD_S`
    after its start (module docstring; *clock* and *sleep* are for tests).
    Not when its session is gone: nobody would read it. One that breaks is
    held too, and says so in the log."""
    out = sys.stdout if out is None else out
    start = clock()
    code = None
    try:
        code = _main(team_dir, tools, skip, env, out, clock, sleep)
        return 0 if code == WAKE else code
    except Exception as exc:
        log.error("worker wait: it broke (%s); no wait runs now",
                  type(exc).__name__)
        raise
    finally:
        left = start + HOLD_S - clock()
        if left > 0 and code != GONE:
            out.flush()  # its words are in the output file meanwhile
            sleep(left)


def _main(team_dir: Path, tools: str | None, skip: Iterable[str],
          env: Mapping[str, str] | None, out: TextIO,
          clock: Callable[[], float], sleep: Callable[[float], None]) -> int:
    """Find this command's session, then :func:`wait`."""
    loaded = Code()  # first: systemd's answer can take seconds
    env = os.environ if env is None else env
    team_dir = team_dir.resolve()
    try:
        session = ws.find(team_dir)
    except ws.NotAWorker as exc:
        log.info("worker wait: refused: %s", exc)
        print(NOT_A_WORKER.format(why=exc), file=out)
        return REFUSED
    except ws.Unknown as exc:
        # Cannot tell now (systemd gave no answer): no task, and no
        # "not a worker" that would stop a healthy one (Akagi, review).
        log.warning("worker wait: cannot tell whether this is a worker "
                    "(%s); nothing is handed out in this wait", exc)

        def at_end() -> int:
            print(STILL, file=out)
            return WAKE
        start = clock()
        code = wait_loop.run(lambda: wait_loop.NAP_S, alive=lambda: True,
                             end=start + WAIT_MINUTES * 60, at_end=at_end,
                             clock=clock, sleep=sleep)
        assert code is not None  # alive() never says no
        return code
    return wait(team_dir, session, tools=tools, out=out,
                skip=frozenset(skip), code=loaded,
                session_id=_owner.session_id(env) or "")
