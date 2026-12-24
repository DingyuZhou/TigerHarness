"""The kill paths of the team's worker: ``worker end``, what a task leaves
behind, and the check's sweep and hard stop (the team's
``knowledge/workers-plan.md``, 3.5 item 4 and "Stops that do not need the
model"; section 7's T4c row).

Many sessions share one worker unit, so a stop can no longer end the whole
unit, as it ends a drive: this ends exactly one session's processes, and
what a task left behind.

**The unit's processes.** Only a process whose control group names the
team's worker unit (:func:`tigerharness.worker.unit_name`, never a name
from the environment), as ``/proc`` says it, is ever ended. The unit's
main process (``MainPID``, the server, as systemd says it) and everything
below it are the server, its sessions (its direct children) and their
work. A process in the unit that is not below the main process detached
itself (``setsid``, a double fork): its parent is the user manager now, so
no session's tree says whose it is.

**How a process is ended** (:class:`_Ending`): it is opened by pidfd, and
only then its start time (the one listed; not exited) and its control
group (still the unit's) are read again, so a pid that was reused since the
listing is never signalled. The main process, this process and its parents
are never signalled. Each is stopped first (``SIGSTOP``: a stopped process
starts no other), the tree is listed again until nothing new is below, and
then all of them are killed (``SIGKILL``) through the same handles; one
that left the unit meanwhile is let go on (``SIGCONT``). Only counts and
pids are logged: a process's name is the session's text.

**done and take** (:func:`leftovers`), from the waiting session (found from
their own parents, :func:`tigerharness.worker_session.find`), end:

- every process below their own session's ``claude`` but that process and
  their own chain (the command and its parents: a ``done`` moved to the
  background past its timeout keeps its shells);
- of the detached ones, only those that started before every other process
  in the unit that holds a task by the journal's claims (each owner
  checked against ``/proc``; a lease says nothing): a process older than a
  session cannot be that session's work. The processes are listed before
  the claims are read, so a claim that lands after the read cannot own one
  of them; and only those listed then are ended. While any task entry
  cannot be read, no detached one is ended.

**worker end <task>** (:func:`end`) ends the session that holds the task,
from the journal claim's owner, never a lease: it must be alive, run in the
team's worker unit, not be its main process, have the main process as its
parent and be a ``claude``. It ends that session and everything below it,
then waits until the session is gone; the next check sees the task as
crashed, and the next worker resumes it. It refuses to run inside the
worker unit (no worker ends a worker); ``journal stop --now`` and ``abort
--now`` end a worker's session through it, and the check does, below.

**The check** (:func:`check`), after each run of the drive timer's check
(its report, which runs even when the gate skips): the hard stop ends a
session :data:`HARD_STOP_S` after the check first saw it hold its task, by
the check's own clock (``CLOCK_BOOTTIME``, which a session cannot set), kept
in the worker's state folder outside every write zone
(:data:`HELD`); no lease, claim time or other file a session writes moves
it. Then the sweep ends the detached processes older than every process
holding a task (all of them when none holds one). A task entry that cannot
be read ends no detached one, and the Operator hears so once a day, the
task named by its id only.
"""
from __future__ import annotations

import json
import logging
import math
import os
import signal
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Protocol

from . import remote_control as rc
from . import worker
from . import worker_session as ws
from .journal import owner as _owner
from .journal.paths import JournalPaths

log = logging.getLogger("tigerharness.worker_end")

#: The hard stop: four and a half hours after the check first saw a
#: session hold its task (the stop check asks at four, by the lease).
HARD_STOP_S = 4.5 * 3600
#: The check's record of when it first saw each session hold its task.
HELD = "held.json"
#: The most bytes of that record, and of entries in it.
HELD_MAX = 64 * 1024
HELD_ENTRIES_MAX = 256
#: The told-once key and the words of a task entry that cannot be read.
UNREAD_KEY = "worker-leftovers-unread"
#: How many times the tree below a session is listed again while it is
#: stopped, and the most processes one ending holds open (a pidfd each;
#: the unit's ``TasksMax`` is 512): past it, one is killed at once.
ROUNDS = 16
HOLD_MAX = 600
#: How many ``/proc`` entries one listing looks at.
SCAN_MAX = 1 << 20
#: How long :func:`end` waits for the session to be gone, and between looks.
END_WAIT_S = 10.0
END_NAP_S = 0.05
#: The check's wait (its report has other work after it; the next check
#: looks again).
CHECK_END_WAIT_S = 3.0


class Signaller(Protocol):
    """How a process is opened and signalled: pidfds, unless a test gives
    another."""

    def open(self, pid: int) -> int: ...

    def send(self, handle: int, sig: int) -> None: ...

    def close(self, handle: int) -> None: ...


class _Pidfd:
    def open(self, pid: int) -> int:
        return os.pidfd_open(pid)

    def send(self, handle: int, sig: int) -> None:
        signal.pidfd_send_signal(handle, sig)

    def close(self, handle: int) -> None:
        os.close(handle)


#: The signaller every function uses unless given one; the suite replaces
#: it with one that refuses (``tests/conftest.py``), so no test signals a
#: real process by a fake tree's pid.
SIGNALLER: Signaller = _Pidfd()


@dataclass(frozen=True)
class Proc:
    """A process of the unit, as listed."""

    pid: int
    ppid: int
    starttime: int
    comm: str


@dataclass
class Ended:
    """What one ending did, in counts: below the session, detached; and
    whether detached ones were left alone because a task entry cannot be
    read (*unread*: the ids that can be named, ``""`` for one that has no
    task id's shape)."""

    below: int = 0
    detached: int = 0
    unread: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- listing


def _list(root: Path, unit: str) -> dict[int, Proc]:
    """Every process whose control group names *unit*, by pid; a process
    that exits as it is read is left out. Raises :class:`ws.Unknown` when
    ``/proc`` cannot be listed."""
    procs: dict[int, Proc] = {}
    try:
        entries = os.scandir(root)
    except OSError as exc:
        raise ws.Unknown(os.strerror(exc.errno or 0)) from None
    with entries:
        for n, entry in enumerate(entries):
            if n >= SCAN_MAX:
                log.warning("worker end: /proc has more than %d entries; "
                            "the rest are not looked at", SCAN_MAX)
                break
            name = entry.name
            if not (name.isascii() and name.isdigit()):
                continue
            pid = int(name)
            if not ws._in_unit(root, pid, unit):
                continue
            stat = _owner.read_stat(pid, root)
            if (stat is None or stat.pid != pid
                    or stat.state in _owner._EXITED_STATES):
                continue
            procs[pid] = Proc(pid, stat.ppid, stat.starttime, stat.comm)
    return procs


def _below(procs: dict[int, Proc], pid: int, top: int) -> bool:
    """Whether process *pid* of the listing is below *top*: its parents,
    within the listing, lead to it."""
    seen: set[int] = set()
    proc = procs.get(pid)
    while proc is not None and proc.pid not in seen and len(seen) < _owner._MAX_DEPTH:
        seen.add(proc.pid)
        if proc.ppid == top:
            return True
        proc = procs.get(proc.ppid)
    return False


def _chain(root: Path, pid: int) -> set[int]:
    """*pid* and its parents: never signalled."""
    return {s.pid for s in _owner._ancestors(pid, root)}


# ---------------------------------------------------------------- ending


class _Ending:
    """Stop the processes given, then kill them all at once (module
    docstring). Use as a ``with`` block: leaving it kills what was
    stopped."""

    def __init__(self, unit: str, root: Path, keep: Iterable[int],
                 signaller: Signaller | None = None) -> None:
        self.unit = unit
        self.root = root
        self.keep = set(keep)
        self.signaller = signaller or SIGNALLER
        self.held: dict[tuple[int, int], int] = {}
        #: Every process tried once, held or not: one that cannot be
        #: stopped is not tried again at each look.
        self.tried: set[tuple[int, int]] = set()
        #: Killed at once, past :data:`HOLD_MAX`.
        self.overflow = 0

    def __enter__(self) -> "_Ending":
        return self

    def _same(self, pid: int, starttime: int) -> bool:
        stat = _owner.read_stat(pid, self.root)
        return (stat is not None and stat.starttime == starttime
                and stat.state not in _owner._EXITED_STATES
                and ws._in_unit(self.root, pid, self.unit))

    def stop(self, proc: Proc) -> bool:
        """Stop *proc* (module docstring); True when it is held now."""
        key = (proc.pid, proc.starttime)
        if key in self.held:
            return True
        if proc.pid in self.keep or proc.pid <= 1:
            return False
        self.tried.add(key)
        try:
            handle = self.signaller.open(proc.pid)
        except OSError:
            return False  # gone already
        try:
            if self._same(proc.pid, proc.starttime):
                if len(self.held) >= HOLD_MAX:
                    self.signaller.send(handle, signal.SIGKILL)
                    self.overflow += 1
                    self.signaller.close(handle)
                    return False
                self.signaller.send(handle, signal.SIGSTOP)
                self.held[key] = handle
                return True
        except OSError:
            pass
        self.signaller.close(handle)
        return False

    def __exit__(self, *exc: object) -> None:
        self.kill()

    def kill(self) -> int:
        """Kill every process held (one that left the unit goes on);
        how many were killed."""
        killed = 0
        held, self.held = self.held, {}
        for (pid, starttime), handle in held.items():
            try:
                if self._same(pid, starttime):
                    self.signaller.send(handle, signal.SIGKILL)
                    killed += 1
                else:
                    self.signaller.send(handle, signal.SIGCONT)
            except OSError:
                pass
            finally:
                self.signaller.close(handle)
        return killed


def _stop_tree(ending: _Ending, root: Path, unit: str, top: int,
               first: dict[int, Proc], prune: int | None = None) -> None:
    """Stop every process below *top* (those the ending keeps aside, and
    *prune* and everything below it: the command itself), listing the
    unit again until nothing new is there."""
    procs = first
    for _ in range(ROUNDS):
        new = [p for p in procs.values()
               if p.pid not in ending.keep and p.pid != prune
               and _below(procs, p.pid, top)
               and not (prune is not None and _below(procs, p.pid, prune))
               and (p.pid, p.starttime) not in ending.tried]
        if not new:
            return
        for proc in new:
            ending.stop(proc)
        procs = _list(root, unit)
    log.warning("worker end: still more below process %d after %d looks",
                top, ROUNDS)


# ---------------------------------------------------------------- holders


@dataclass(frozen=True)
class Holder:
    """A live process in the unit that holds a task by its claim, or an
    owner whose liveness cannot be checked (*ppid* -1: it counts for the
    floor, never for a hard stop)."""

    task: str
    owner: _owner.Owner
    ppid: int

    @property
    def key(self) -> str:
        return f"{self.owner.boot_id}.{self.owner.pid}.{self.owner.starttime}"


def _holders(paths: JournalPaths, root: Path, unit: str
             ) -> tuple[list[Holder], list[str]]:
    """The live holders in *unit* by the journal's claims, and the tasks
    whose entries cannot be read (their ids where they have a task id's
    shape, else ``""``). Raises :class:`ws.Unknown` when the journal cannot
    be read at all."""
    from . import worker_wait as ww

    try:
        result = ww.read_journal(paths)
    except Exception as exc:
        log.warning("worker end: the journal cannot be read: %s",
                    type(exc).__name__)
        raise ws.Unknown("the journal cannot be read") from None
    unread = [m.task_id if ww.is_task_id(m.task_id) else ""
              for m in result.malformed]
    holders = []
    for status in (*result.in_progress_busy, *result.in_progress_crashed,
                   *result.in_progress_idle):
        held = status.owner
        if held is None:
            continue
        if _owner.is_alive(held, root) is _owner.Liveness.UNKNOWN:
            # Whether it runs here cannot be told: what started after it
            # may be its work (fail closed).
            holders.append(Holder(task=status.id, owner=held, ppid=-1))
            continue
        if not _owner.runs_in_unit(held, unit, root):
            continue
        stat = _owner.read_stat(held.pid, root)
        if stat is None or stat.starttime != held.starttime:
            continue
        holders.append(Holder(task=status.id, owner=held, ppid=stat.ppid))
    return holders, unread


def _named(task_id: str) -> str:
    """*task_id* for a log line, when it has a task id's shape: a status
    file's id is text a session can write."""
    from . import worker_wait as ww

    return task_id if ww.is_task_id(task_id) else "(an odd id)"


def _detached(procs: dict[int, Proc], server: int, floor: float
              ) -> list[Proc]:
    """The detached processes of the listing (not the server, not below
    it) that started before *floor*."""
    return [p for p in procs.values()
            if p.pid != server and not _below(procs, p.pid, server)
            and p.starttime < floor]


def _floor(holders: Iterable[Holder]) -> float:
    """The start time of the oldest holder: no detached process that
    started at or after it is ended (:data:`math.inf` when none)."""
    return min((h.owner.starttime for h in holders), default=math.inf)


# ---------------------------------------------------------------- done, take


def leftovers(team_dir: Path, session: ws.Session, *,
              proc_root: Path | None = None, runner: rc.Runner | None = None,
              signaller: Signaller | None = None,
              me: int | None = None) -> Ended:
    """End what a task left behind, for ``done`` and ``take`` run by
    *session* (module docstring). *me* is this command's process (default:
    this one). Never raises: what cannot be told ends nothing more."""
    team_dir = Path(team_dir).resolve()
    unit = worker.unit_name(team_dir)
    root = _owner._root(proc_root)
    me = os.getpid() if me is None else me
    ended = Ended()
    try:
        server = ws.main_pid(unit, runner)
        if server <= 1:
            return ended
        first = _list(root, unit)  # before the claims are read
        try:
            holders, ended.unread = _holders(
                JournalPaths(team_dir / "journal"), root, unit)
        except ws.Unknown:
            holders, ended.unread = [], [""]
        own = _chain(root, me)
        keep = own | {server, session.pid}
        with _Ending(unit, root, keep, signaller) as ending:
            if session.pid in first and first[session.pid].starttime == session.starttime:
                _stop_tree(ending, root, unit, session.pid, first, me)
            ended.below = len(ending.held) + ending.overflow
            if not ended.unread:
                others = [h for h in holders
                          if (h.owner.pid, h.owner.starttime)
                          != (session.pid, session.starttime)]
                for proc in _detached(first, server, _floor(others)):
                    ending.stop(proc)
            ended.detached = len(ending.held) + ending.overflow - ended.below
    except ws.Unknown as exc:
        log.warning("worker end: leftovers not looked at: %s", exc)
    except Exception as exc:  # the command's own work must go on
        log.error("worker end: leftovers: %s", type(exc).__name__)
    if ended.below or ended.detached:
        log.info("worker end: ended %d left below the session, %d detached",
                 ended.below, ended.detached)
    if ended.unread:
        log.warning("worker end: no detached process ended: a task entry "
                    "cannot be read")
    return ended


# ---------------------------------------------------------------- end


def _serves(team_dir: Path, server: int, root: Path) -> bool:
    """Whether the main process *server* serves the team's own worker
    folder: two teams in folders of one name share a unit name
    (:func:`tigerharness.worker_session.find` checks the same)."""
    try:
        serves = os.readlink(root / str(server) / "cwd")
    except OSError:
        return False
    return serves == str(worker.worker_dir(team_dir))


def _session_problem(owner: _owner.Owner, unit: str, server: int,
                     root: Path) -> str:
    """Why the claim's *owner* is no session of the worker server that
    ``end`` may end, in fixed words, or ""."""
    if owner.pid == server:
        return ("its claim names the worker server's main process, which "
                "serves every worker")
    if not _owner.runs_in_unit(owner, unit, root):
        return "the session that holds it does not run in the team's worker server"
    stat = _owner.read_stat(owner.pid, root)
    if stat is None or stat.starttime != owner.starttime:
        return "the session that holds it cannot be read"
    if stat.ppid != server:
        return ("the process that holds it is no session of the worker "
                "server (its parent is not the server)")
    if _owner.agent_name(stat, root) != "claude":
        return "the process that holds it is no claude session"
    return ""


def end(team_dir: Path, owner: _owner.Owner, *,
        proc_root: Path | None = None, runner: rc.Runner | None = None,
        signaller: Signaller | None = None,
        wait_s: float = END_WAIT_S) -> str:
    """End the worker session that is the claim's *owner*, and everything
    below it, and wait until it is gone: "" when it is (or was gone
    already), else why not, in fixed words (module docstring)."""
    team_dir = Path(team_dir).resolve()
    unit = worker.unit_name(team_dir)
    root = _owner._root(proc_root)
    if ws._in_unit(root, os.getpid(), unit):
        return "this runs inside the team's worker server, and a worker ends no worker"
    if _owner.is_alive(owner, root) is _owner.Liveness.DEAD:
        return ""
    try:
        server = ws.main_pid(unit, runner)
    except ws.Unknown:
        return "systemd gave no answer in time"
    if server <= 1:
        return "the team's worker server has no main process"
    if not _serves(team_dir, server, root):
        return "the worker server of that name does not serve this team's folder"
    why = _session_problem(owner, unit, server, root)
    if why:
        return why
    try:
        first = _list(root, unit)
    except ws.Unknown as exc:
        return f"the processes cannot be listed ({exc})"
    session = first.get(owner.pid)
    if session is None or session.starttime != owner.starttime:
        return "the session that holds it cannot be read"
    own = _chain(root, os.getpid())
    with _Ending(unit, root, own | {server}, signaller) as ending:
        if not ending.stop(session):
            return "the session that holds it could not be stopped"
        _stop_tree(ending, root, unit, owner.pid, first)
        count = len(ending.held) + ending.overflow
    log.info("worker end: ended the session of pid %d and %d below it",
             owner.pid, count - 1)
    deadline = time.monotonic() + wait_s
    while _owner.is_alive(owner, root) is not _owner.Liveness.DEAD:
        if time.monotonic() >= deadline:
            return "it still runs"
        time.sleep(END_NAP_S)
    return ""


def main_end(team_dir: Path, task_id: str) -> int:
    """``tigerharness worker end <task>``: end the worker session that
    holds *task_id*, under the task's lock."""
    import sys

    from . import worker_wait as ww
    from .journal import cli as journal_cli
    from .journal import deps
    from .journal.models import JournalModelError, State

    team_dir = Path(team_dir).resolve()
    if not ww.is_task_id(task_id):
        print("error: that is not a task id.", file=sys.stderr)
        return 1
    paths = JournalPaths(team_dir / "journal")

    def locked() -> int:
        try:
            status = deps.load(paths, task_id)
        except (JournalModelError, OSError) as exc:
            print(f"error: task {task_id} cannot be read: "
                  f"{type(exc).__name__}", file=sys.stderr)
            return 1
        if status is None or status.state is not State.IN_PROGRESS \
                or status.owner is None:
            print(f"error: no session holds task {task_id}.", file=sys.stderr)
            return 1
        if _owner.is_alive(status.owner) is _owner.Liveness.DEAD:
            print(f"The session that held task {task_id} is gone already. "
                  f"The task reads as crashed, and the next worker resumes "
                  f"it from its progress.md.")
            return 0
        why = end(team_dir, status.owner)
        if why:
            print(f"error: not ended: {why}.", file=sys.stderr)
            return 1
        print(f"Ended the worker session that held task {task_id}. The task "
              f"reads as crashed now, and the next worker resumes it from "
              f"its progress.md.")
        return 0
    return journal_cli._run_locked(paths, task_id, locked)


# ---------------------------------------------------------------- the check


def _clock() -> float:
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def _read_held(state: int, boot: str) -> dict[tuple[str, str], float]:
    """The record of when each session was first seen holding its task,
    as ``{(session key, task): seconds}`` of this boot; empty when there is
    none, it is another boot's, or it is no good record (it is written
    anew)."""
    try:
        data = worker._read_at(state, HELD, HELD_MAX)
        body = json.loads(data.decode("utf-8"))
        if body.get("boot_id") != boot:
            return {}
        kept = {}
        for entry in body["seen"][:HELD_ENTRIES_MAX]:
            since = entry["since"]
            if (isinstance(entry["session"], str) and isinstance(entry["task"], str)
                    and isinstance(since, (int, float))
                    and not isinstance(since, bool) and math.isfinite(since)):
                kept[(entry["session"], entry["task"])] = float(since)
        return kept
    except FileNotFoundError:
        return {}
    except (OSError, worker._Refused, ValueError, KeyError, TypeError,
            AttributeError, RecursionError) as exc:
        log.warning("worker check: the record of held tasks is no good "
                    "record (%s); it is written anew",
                    worker._said(exc) if isinstance(exc, (OSError, worker._Refused))
                    else type(exc).__name__)
        return {}


def _keep_held(state: int, boot: str,
               seen: dict[tuple[str, str], float]) -> None:
    body = {"boot_id": boot, "seen": [
        {"session": s, "task": t, "since": at}
        for (s, t), at in list(seen.items())[:HELD_ENTRIES_MAX]]}
    worker._write_at(state, HELD, json.dumps(body).encode("utf-8"))


def _hard_stops(team_dir: Path, holders: list[Holder], server: int,
                now: float, boot: str, home: Path) -> list[Holder]:
    """Note when each session holding a task was first seen holding it
    (the check's own clock, *now*), and return those held
    :data:`HARD_STOP_S` or longer. A record that cannot be written ends
    nobody this time."""
    sessions = [h for h in holders if h.ppid == server]
    try:
        with worker._state(team_dir, home, make=True) as state:
            old = _read_held(state, boot)
            seen = {}
            for h in sessions:
                since = old.get((h.key, h.task))
                seen[(h.key, h.task)] = (since if since is not None
                                         and since <= now else now)
            _keep_held(state, boot, seen)
    except (OSError, worker._Refused) as exc:
        log.error("worker check: the record of held tasks cannot be kept "
                  "(%s); no hard stop this time", worker._said(exc))
        return []
    return [h for h in sessions if now - seen[(h.key, h.task)] >= HARD_STOP_S]


def _tell_unread(team_dir: Path, unread: list[str], home: Path, epoch: float,
                 notifier: worker.Notifier | None) -> None:
    """Tell the Operator once a day that no detached process of the workers
    is ended while a task entry cannot be read (recorded as
    :func:`tigerharness.worker.tell_binary` records). Never raises."""
    try:
        told = worker._told(team_dir, home, epoch)
        last = told.get(UNREAD_KEY)
        if last is not None and 0 <= epoch - last < worker.TOLD_AGAIN_S:
            return
        try:
            worker._keep_told(team_dir, home, {**told, UNREAD_KEY: epoch})
            recorded = True
        except (OSError, worker._Refused) as exc:
            log.warning("worker check: the note could not be recorded (%s); "
                        "it goes anyway", worker._said(exc))
            recorded = False
        named = next((tid for tid in unread if tid), "")
        what = f"task {named} cannot be read" if named else (
            "a task entry cannot be read")
        text = (f"{team_dir.name}: leftovers not ended: {what}. Processes a "
                f"worker's task left behind are not cleaned up until it can "
                f"be read again (`tigerharness journal list` names it). You "
                f"hear of this once a day while it lasts.")
        if not worker._send(text, notifier, base=team_dir) and recorded:
            worker._keep_told(team_dir, home, told)
    except Exception as exc:
        log.error("worker check: the Operator's note failed: %s",
                  type(exc).__name__)


def check(team_dir: Path, *, proc_root: Path | None = None,
          runner: rc.Runner | None = None,
          signaller: Signaller | None = None,
          notifier: worker.Notifier | None = None,
          home: Path | None = None,
          clock: Callable[[], float] = _clock,
          epoch: Callable[[], float] = time.time) -> Ended:
    """The check's hard stop and sweep (module docstring). Does nothing
    when the team's worker server does not run. Never raises."""
    ended = Ended()
    try:
        _check(Path(team_dir).resolve(), ended, proc_root, runner, signaller,
               notifier, home or ws.passwd_home(), clock, epoch)
    except Exception as exc:  # the rest of the check's report must go on
        log.error("worker check: %s", type(exc).__name__)
    return ended


def _check(team_dir: Path, ended: Ended, proc_root: Path | None,
           runner: rc.Runner | None, signaller: Signaller | None,
           notifier: worker.Notifier | None, home: Path,
           clock: Callable[[], float], epoch: Callable[[], float]) -> None:
    unit = worker.unit_name(team_dir)
    root = _owner._root(proc_root)
    try:
        server = ws.main_pid(unit, runner)
    except ws.Unknown:
        log.warning("worker check: systemd gave no answer in time; nothing "
                    "looked at")
        return
    if server <= 1:
        return  # no worker server runs
    if not _serves(team_dir, server, root):
        log.info("worker check: the worker server does not serve this team's "
                 "folder; nothing looked at")
        return
    boot = _owner.boot_id(root) or ""
    first = _list(root, unit)  # before the claims are read
    paths = JournalPaths(team_dir / "journal")
    try:
        holders, ended.unread = _holders(paths, root, unit)
    except ws.Unknown:
        holders, ended.unread = [], [""]
    if ws._is_uuid(boot):
        for h in _hard_stops(team_dir, holders, server, clock(), boot, home):
            why = end(team_dir, h.owner, proc_root=proc_root, runner=runner,
                      signaller=signaller, wait_s=CHECK_END_WAIT_S)
            if why:
                log.error("worker check: the hard stop of task %s failed: %s",
                          _named(h.task), why)
            else:
                log.warning("worker check: task %s was held past %g hours: "
                            "its session was ended", _named(h.task),
                            HARD_STOP_S / 3600)
    else:
        log.error("worker check: this boot's id cannot be read; no hard stop")
    detached = _detached(first, server, _floor(holders))
    if ended.unread:
        if _detached(first, server, math.inf):
            _tell_unread(team_dir, ended.unread, home, epoch(), notifier)
        log.warning("worker check: no detached process ended: a task entry "
                    "cannot be read")
        return
    with _Ending(unit, root, _chain(root, os.getpid()) | {server},
                 signaller) as ending:
        for proc in detached:
            ending.stop(proc)
        ended.detached = len(ending.held) + ending.overflow
    if ended.detached:
        log.info("worker check: ended %d detached process(es) left by "
                 "workers", ended.detached)
