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
that left the unit meanwhile is let go on (``SIGCONT``). From the first
stop to the last kill this process holds back ``SIGTERM``, ``SIGHUP`` and
``SIGINT``, so a signal to it in between leaves no session stopped. Only
counts and pids are logged: a process's name is the session's text.

**done and take** (:func:`leftovers`), from the waiting session (found from
their own parents, :func:`tigerharness.worker_session.find`), end:

- every process below their own session's ``claude`` but that process and
  the command itself: its chain (the command and its parents: a ``done``
  moved to the background past its timeout keeps its shells) and its own
  process session, when its leader is the command or one of those parents
  (Claude Code starts each Bash call in a session of its own: the other
  end of its pipe is in it, a leftover of another call is not);
- of the detached ones, only those that started before every other task
  held now was taken (:func:`_floor`): who holds what by the journal's
  claims, each owner checked against ``/proc`` and counted for the worker
  session at or above it (a claim that no session holds counts for
  nobody, nor one whose liveness cannot be told from another pid
  namespace or user); when by ``take``'s record of that claim (the take's
  ``CLOCK_BOOTTIME`` and the task's claim count, in the worker's state
  folder outside every write zone; never a lease), else when the session
  started. What started before a task was taken is no work of it. The
  processes are listed before the claims are read, so a claim that lands
  after the read cannot own one of them; and only those listed then are
  ended. While any task
  entry cannot be read (one the journal's read leaves out without a word
  too: :func:`_skipped`), no detached one is ended.

**worker end <task>** (:func:`end`) ends the session that holds the task,
from the journal claim's owner, never a lease: it must be alive, run in the
team's worker unit, not be its main process, have the main process as its
parent and be a ``claude``. It ends that session and everything below it,
then waits until the session is gone; the next check sees the task as
crashed, and the next worker resumes it. It refuses to run inside the
worker unit (no worker ends a worker); ``journal stop --now`` and ``abort
--now`` end a worker's session through it, and the check does, below.

**The check** (:func:`check`), after each run of the drive timer's check
(its report, which runs even when the gate skips; a team without the drive
timer has neither the hard stop nor the sweep): the hard stop ends a
session :data:`HARD_STOP_S` after it took its task: the earlier of
``take``'s record of that claim and the check's first sighting of the
claim (:data:`HELD`), by the boot's clock (``CLOCK_BOOTTIME``, which a
session cannot set), both kept in the worker's state folder outside every
write zone; no lease, claim time, claim count or other file a session
writes moves it, and a look that cannot read the journal keeps the count.
A count starts again only with ``take``'s record of a new claim, or after
a release a look saw; a claim count that changes without one (a claim by
hand, an edit) goes on counting. Each hard stop holds the task's
lock and reads the claim again first; past due by
:data:`HARD_STOP_GRACE_S` it no longer waits for the lock. Then the sweep
ends the detached processes that started before every task held now was
taken (all of them when none is held). A task
entry that cannot be read ends no detached one, and the Operator hears so
once a day, the task named by its id only.

None of these ends a runaway that keeps replacing itself (a fork bomb:
each of its processes is younger than every take, and one forked after
the listing lives on; Akagi, T4c review, M1): a known gap, left until one
happens in a worker (``knowledge/workers-plan.md`` 3.6 in the team folder).
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import logging
import math
import os
import signal
import stat as _stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Protocol

from tigerharness import systemd as sd
from tigerharness.journal import owner as _owner
from tigerharness.journal.paths import JournalPaths

from . import worker
from . import worker_session as ws

log = logging.getLogger("tigerharness.vendors.claude.worker_end")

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
#: How many ``/proc`` entries one listing looks at, and ``active/``
#: entries the journal's own look does.
SCAN_MAX = 1 << 20
#: Stands in the unread tasks for the ``active/`` entries past
#: :data:`SCAN_MAX` (no task id has its shape).
PAST_CAP = "..."
#: How long :func:`end` waits for the session to be gone, and between looks.
END_WAIT_S = 10.0
END_NAP_S = 0.05
#: The check's wait (its report has other work after it; the next check
#: looks again).
CHECK_END_WAIT_S = 3.0
#: How long the check waits for a task's lock before its hard stop (a
#: journal command of the session holds it; the next check tries again).
CHECK_LOCK_WAIT_S = 5.0
#: Past its due time by this much, a hard stop no longer waits for the
#: task's lock: no journal command holds one that long, and a session must
#: not put its hard stop off by holding it (Sakuragi, T4c attack 2). It
#: counts from the due time, not from the first look that missed the lock:
#: a first look that late (after a suspend, or a stopped timer) waits
#: :data:`CHECK_LOCK_WAIT_S` only (Sakuragi, T4c attack 3).
HARD_STOP_GRACE_S = 1800.0
#: Held back from the first stop to the last kill: ended in between, this
#: process would leave a session stopped, still holding its task
#: (Sakuragi, T4c attack 1).
DEFERRED = frozenset({signal.SIGTERM, signal.SIGHUP, signal.SIGINT})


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
    #: Its process session (``setsid`` makes a new one).
    sid: int = 0


@dataclass
class Ended:
    """What one ending did, in counts: below the session, detached; and
    whether detached ones were left alone because a task entry cannot be
    read (*unread*: the ids that can be named, ``""`` for one that has no
    task id's shape, :data:`PAST_CAP` for those past the look's bound)."""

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
            procs[pid] = Proc(pid, stat.ppid, stat.starttime, stat.comm,
                              stat.sid)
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


def _command_sid(root: Path, me: int, session: int) -> int:
    """The process session of the command *me*, when its leader is the
    command or one of its parents below *session* (module docstring); 0
    when it is not (a command in the session's own process session, say):
    then only the chain is kept."""
    chain = _owner._ancestors(me, root)
    if not chain or chain[0].pid != me:
        return 0
    below: set[int] = set()
    for stat in chain:
        if stat.pid == session:
            break
        below.add(stat.pid)
    else:
        return 0  # not below the session
    sid = chain[0].sid
    return sid if sid > 1 and sid in below else 0


# ---------------------------------------------------------------- ending


class _Ending:
    """Stop the processes given, then kill them all at once (module
    docstring). Use as a ``with`` block: leaving it kills what was
    stopped."""

    def __init__(self, unit: str, root: Path, keep: Iterable[int],
                 signaller: Signaller | None = None,
                 keep_sid: int = 0) -> None:
        self.unit = unit
        self.root = root
        self.keep = set(keep)
        #: The command's own process session: never signalled (0: none).
        self.keep_sid = keep_sid
        self.signaller = signaller or SIGNALLER
        #: The signals held back before :meth:`__enter__`, put back after.
        self._mask: set[int] = set()
        self.held: dict[tuple[int, int], int] = {}
        #: Every process tried once, held or not: one that cannot be
        #: stopped is not tried again at each look.
        self.tried: set[tuple[int, int]] = set()
        #: Killed at once, past :data:`HOLD_MAX`.
        self.overflow = 0

    def __enter__(self) -> "_Ending":
        self._mask = signal.pthread_sigmask(signal.SIG_BLOCK, DEFERRED)
        return self

    def spared(self, proc: Proc) -> bool:
        """Whether *proc* is never signalled: kept aside, pid 1 or below,
        or in the command's own process session."""
        return (proc.pid in self.keep or proc.pid <= 1
                or (self.keep_sid > 1 and proc.sid == self.keep_sid))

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
        if self.spared(proc):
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
        try:
            self.kill()
        finally:
            # A signal held back meanwhile comes now, after the kills.
            signal.pthread_sigmask(signal.SIG_SETMASK, self._mask)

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
               if not ending.spared(p) and p.pid != prune
               and _below(procs, p.pid, top)
               and not (prune is not None and _below(procs, p.pid, prune))
               and (p.pid, p.starttime) not in ending.tried]
        if not new:
            return
        for proc in new:
            ending.stop(proc)
        try:
            procs = _list(root, unit)
        except ws.Unknown as exc:
            log.warning("worker end: the processes cannot be listed again "
                        "(%s); what was found is ended", exc)
            return
    log.warning("worker end: still more below process %d after %d looks",
                top, ROUNDS)


# ---------------------------------------------------------------- holders


@dataclass(frozen=True)
class Holder:
    """A live process in the unit that holds a task by its claim, or an
    owner whose liveness cannot be checked (*ppid* -1: it counts for the
    floor, never for a hard stop). *claims* is the task's claim count
    (its status's ``sessions``), which names this claim."""

    task: str
    owner: _owner.Owner
    ppid: int
    claims: int = 0


def _skipped(paths: JournalPaths) -> list[str]:
    """The task folders of ``active/`` that the journal's read leaves out
    without a word (it lists only those whose ``status.json`` is a file):
    one whose ``status.json`` is there but no regular file, or cannot be
    looked at (a folder nobody may read). Each may be a task a worker
    holds. Raises :class:`ws.Unknown` when ``active/`` cannot be listed."""
    from tigerharness.journal.ids import is_safe_task_id

    out: list[str] = []
    try:
        entries = os.scandir(paths.active)
    except FileNotFoundError:
        return out
    except OSError:
        raise ws.Unknown("the journal cannot be read") from None
    with entries:
        for n, entry in enumerate(entries):
            if n >= SCAN_MAX:
                log.warning("worker end: the journal has more than %d "
                            "entries; the rest count as unread", SCAN_MAX)
                out.append(PAST_CAP)
                break
            if not is_safe_task_id(entry.name):
                continue
            status = os.path.join(entry.path, "status.json")
            try:
                if not entry.is_dir():
                    continue
                mode = os.lstat(status).st_mode
                if _stat.S_ISLNK(mode):
                    mode = os.stat(status).st_mode
            except FileNotFoundError:
                if os.path.lexists(status):
                    out.append(entry.name)  # a link to nothing
                continue
            except OSError:
                out.append(entry.name)
                continue
            if not _stat.S_ISREG(mode):
                out.append(entry.name)
    return out


def _holders(paths: JournalPaths, root: Path, unit: str
             ) -> tuple[list[Holder], list[str]]:
    """The live holders in *unit* by the journal's claims, and the tasks
    whose entries cannot be read (their ids where they have a task id's
    shape, :data:`PAST_CAP` for those past the look's bound, else ``""``).
    Raises :class:`ws.Unknown` when the journal cannot be read at all."""
    from . import worker_wait as ww

    try:
        result = ww.read_journal(paths)
    except Exception as exc:
        log.warning("worker end: the journal cannot be read: %s",
                    type(exc).__name__)
        raise ws.Unknown("the journal cannot be read") from None
    unread = [tid if ww.is_task_id(tid) or tid == PAST_CAP else ""
              for tid in (*(m.task_id for m in result.malformed),
                          *_skipped(paths))]
    holders = []
    pidns, uid = _owner.pid_namespace(root), os.getuid()
    for status in (*result.in_progress_busy, *result.in_progress_crashed,
                   *result.in_progress_idle):
        held = status.owner
        if held is None:
            continue
        if _owner.is_alive(held, root) is _owner.Liveness.UNKNOWN:
            # Whether it runs here cannot be told: what started after it
            # may be its work (fail closed), when it could be a worker's
            # at all. One of another pid namespace or user is no worker's
            # (`unshare -p ... journal claim`: Sakuragi, T4c attack 2).
            if pidns is None or (held.pidns, held.uid) == (pidns, uid):
                holders.append(Holder(task=status.id, owner=held, ppid=-1,
                                      claims=status.sessions))
            continue
        if not _owner.runs_in_unit(held, unit, root):
            continue
        stat = _owner.read_stat(held.pid, root)
        if stat is None or stat.starttime != held.starttime:
            continue
        holders.append(Holder(task=status.id, owner=held, ppid=stat.ppid,
                              claims=status.sessions))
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


def _session_of(holder: Holder, procs: dict[int, Proc],
                server: int) -> Proc | None:
    """The worker session (a child of the server) that is the claim's
    owner or is above it in the listing; None when there is none (the
    owner is detached, or the server) or the owner's liveness cannot be
    told."""
    if holder.ppid == -1:
        return None
    proc = procs.get(holder.owner.pid)
    if proc is None or proc.starttime != holder.owner.starttime:
        return None
    seen: set[int] = set()
    while (proc is not None and proc.pid != server and proc.pid not in seen
           and len(seen) < _owner._MAX_DEPTH):
        if proc.ppid == server:
            return proc
        seen.add(proc.pid)
        proc = procs.get(proc.ppid)
    return None


def taken_at(team_dir: Path, home: Path, session: ws.Session, task: str,
             claims: int, now: float) -> float | None:
    """When *session* took *task* in its claim number *claims*, by
    ``take``'s record (the take's ``CLOCK_BOOTTIME``,
    :func:`tigerharness.worker_take.take`), or None: no record of that task,
    one of another claim (an earlier take of it), no such time in it, or
    one still to come."""
    from . import worker_take as wt

    record = wt._take_record(team_dir, session, task, home=home)
    at = wt._boottime(record)
    return (at if at is not None and at <= now
            and wt._claims(record) == claims else None)


def _floor(team_dir: Path, home: Path, holders: Iterable[Holder],
           procs: dict[int, Proc], server: int, now: float,
           mine: tuple[int, int] | None = None) -> float:
    """The start time, in clock ticks, before which a detached process is
    no work of a task held now (but by *mine*, the session running ``done``
    or ``take``; module docstring): for each holder's session, when it took
    its task by ``take``'s record, else when it started; for an owner whose
    liveness cannot be told, when it started (fail closed). A claim that no
    session holds counts for nobody. :data:`math.inf` when no task is
    held."""
    tick = os.sysconf("SC_CLK_TCK")
    floors: list[float] = []
    for h in holders:
        if (h.owner.pid, h.owner.starttime) == mine:
            continue
        if h.ppid == -1:
            floors.append(h.owner.starttime)
            continue
        s = _session_of(h, procs, server)
        if s is None or (s.pid, s.starttime) == mine:
            continue
        at = taken_at(team_dir, home, ws.Session(s.pid, s.starttime,
                                                 h.owner.boot_id),
                      h.task, h.claims, now)
        floors.append(s.starttime if at is None
                      else max(s.starttime, math.floor(at * tick)))
    return min(floors, default=math.inf)


# ---------------------------------------------------------------- done, take


def leftovers(team_dir: Path, session: ws.Session, *,
              proc_root: Path | None = None, runner: sd.Runner | None = None,
              signaller: Signaller | None = None,
              me: int | None = None, home: Path | None = None,
              clock: Callable[[], float] | None = None) -> Ended:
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
        keep = _chain(root, me) | {server, session.pid}
        detached = [] if ended.unread else _detached(first, server, _floor(
            team_dir, home or ws.passwd_home(), holders, first, server,
            (clock or _clock)(), mine=(session.pid, session.starttime)))
        with _Ending(unit, root, keep, signaller,
                     keep_sid=_command_sid(root, me, session.pid)) as ending:
            if session.pid in first and first[session.pid].starttime == session.starttime:
                _stop_tree(ending, root, unit, session.pid, first, me)
            ended.below = len(ending.held) + ending.overflow
            for proc in detached:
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


def _serves_either(team_dir: Path, server: int, root: Path) -> bool:
    """:func:`_serves`, or it still serves the team's other worker folder: a
    server not restarted since ``worker install`` moved it goes on in the
    old one, and its chats can hold a task."""
    try:
        serves = os.readlink(root / str(server) / "cwd")
    except OSError:
        return False
    return serves in (str(worker.new_dir(team_dir)),
                      str(team_dir / worker.FOLDER))


#: What :func:`end` says when it runs inside the worker server.
INSIDE = ("this runs inside the team's worker server, and a worker ends no "
          "worker")
#: What :func:`end` says of a claim's owner it may never end.
IS_SERVER = ("its claim names the worker server's main process, which serves "
             "every worker")
NOT_IN_UNIT = ("the session that holds it does not run in the team's worker "
               "server")
NOT_A_CHILD = ("the process that holds it is no session of the worker server "
               "(its parent is not the server)")
NOT_CLAUDE = "the process that holds it is no claude session"
NOT_SERVING = ("the worker server of that name does not serve this team's "
               "folder")
#: The answers of :func:`end` that a retry never changes (Akagi, T4c
#: review, L2: ``stop --now`` said to run it again).
FOR_GOOD = frozenset({IS_SERVER, NOT_IN_UNIT, NOT_A_CHILD, NOT_CLAUDE,
                      NOT_SERVING})


def way_out(why: str, task_id: str) -> str:
    """What the Operator can do when :func:`end` said *why*, as a sentence
    for ``journal stop --now`` and ``abort --now``: run it from outside the
    worker server, release the task, or run it again (the rest may pass).
    *task_id* is the journal's id of the task."""
    if why == INSIDE:
        return ("Run it from outside the worker server: a terminal, or "
                "your own chat on the team's Remote Control server")
    if why in FOR_GOOD:
        return (f"Running this again gets the same answer: once that "
                f"session is closed or busy with something else, "
                f"`tigerharness journal release {task_id} --force` pauses "
                f"the task")
    return "Run this again to retry"


def _session_problem(owner: _owner.Owner, unit: str, server: int,
                     root: Path) -> str:
    """Why the claim's *owner* is no session of the worker server that
    ``end`` may end, in fixed words, or ""."""
    if owner.pid == server:
        return IS_SERVER
    if not _owner.runs_in_unit(owner, unit, root):
        return NOT_IN_UNIT
    stat = _owner.read_stat(owner.pid, root)
    if stat is None or stat.starttime != owner.starttime:
        return "the session that holds it cannot be read"
    if stat.ppid != server:
        return NOT_A_CHILD
    if _owner.agent_name(stat, root) != "claude":
        return NOT_CLAUDE
    return ""


def end(team_dir: Path, owner: _owner.Owner, *,
        proc_root: Path | None = None, runner: sd.Runner | None = None,
        signaller: Signaller | None = None,
        wait_s: float = END_WAIT_S) -> str:
    """End the worker session that is the claim's *owner*, and everything
    below it, and wait until it is gone: "" when it is (or was gone
    already), else why not, in fixed words (module docstring)."""
    team_dir = Path(team_dir).resolve()
    unit = worker.unit_name(team_dir)
    root = _owner._root(proc_root)
    if ws._in_unit(root, os.getpid(), unit):
        return INSIDE
    if _owner.is_alive(owner, root) is _owner.Liveness.DEAD:
        return ""
    try:
        server = ws.main_pid(unit, runner)
    except ws.Unknown as exc:
        return str(exc)
    if server <= 1:
        return "the team's worker server has no main process"
    if not _serves_either(team_dir, server, root):
        return NOT_SERVING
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
    from tigerharness.journal import cli as journal_cli
    from tigerharness.journal import deps
    from tigerharness.journal.models import JournalModelError, State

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


def _read_held(state: int, boot: str
               ) -> dict[tuple[str, str, int | None], float]:
    """The record of when each session was first seen holding its task,
    as ``{(session key, task, claim count): seconds}`` of this boot (the
    count None in an entry without one); empty when there is none, it is
    another boot's, or it is no good record (it is written anew). An entry
    that is no good one is left out, not the record."""
    try:
        data = worker._read_at(state, HELD, HELD_MAX)
        body = json.loads(data.decode("utf-8"))
        if body.get("boot_id") != boot:
            return {}
        entries = body["seen"]
        if not isinstance(entries, list):
            raise TypeError
        kept = {}
        for entry in entries[:HELD_ENTRIES_MAX]:
            if not isinstance(entry, dict):
                continue
            since, key, task = (entry.get("since"), entry.get("session"),
                                entry.get("task"))
            claims = entry.get("claims")
            if (isinstance(key, str) and isinstance(task, str)
                    and isinstance(since, (int, float))
                    and not isinstance(since, bool) and math.isfinite(since)):
                kept[(key, task, claims if isinstance(claims, int)
                      and not isinstance(claims, bool) else None)] = float(since)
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
               seen: dict[tuple[str, str, int | None], float]) -> None:
    body = {"boot_id": boot, "seen": [
        {"session": s, "task": t, "claims": c, "since": at}
        for (s, t, c), at in list(seen.items())[:HELD_ENTRIES_MAX]]}
    worker._write_at(state, HELD, json.dumps(body).encode("utf-8"))


def _hard_stops(team_dir: Path, holders: list[Holder],
                procs: dict[int, Proc], server: int, now: float, boot: str,
                home: Path, unread: list[str]
                ) -> list[tuple[Holder, Proc, float]]:
    """The holders whose session has held its task :data:`HARD_STOP_S` or
    longer, each with that session (the one at or above the claim's
    owner) and since when: the earlier of ``take``'s record of that claim
    and this record's first sighting of it (the boot's clock, *now*); with
    no take record of that claim, the session's earliest count the last
    look kept, whatever its task and claim count (only ``worker take``
    writes those records: a count edited, or a claim by hand, goes on
    counting; Sakuragi, T4c attack 3). A pair this look does not see is
    let go (a release ends its count), but one of a task whose entry
    cannot be read now while its session runs. A record that cannot be
    written ends nobody this time."""
    held = [(h, s) for h in holders
            if (s := _session_of(h, procs, server)) is not None]
    live = {f"{boot}.{p.pid}.{p.starttime}" for p in procs.values()
            if p.ppid == server}

    def key(h: Holder, s: Proc) -> tuple[str, str, int | None]:
        return (f"{boot}.{s.pid}.{s.starttime}", h.task, h.claims)
    try:
        with worker._state(team_dir, home, make=True) as state:
            old = _read_held(state, boot)
            seen: dict[tuple[str, str, int | None], float] = {}
            for h, s in held:
                at = taken_at(team_dir, home, ws.Session(s.pid, s.starttime,
                                                         boot),
                              h.task, h.claims, now)
                first = old.get(key(h, s))
                if first is None and at is None:  # no take of this claim
                    first = min((since for (ks, _, _), since in old.items()
                                 if ks == key(h, s)[0]), default=None)
                seen[key(h, s)] = min(
                    (t for t in (at, first) if t is not None and t <= now),
                    default=now)
            for (session, task, claims), since in old.items():
                if task and task in unread and session in live:
                    seen.setdefault((session, task, claims), since)
            _keep_held(state, boot, seen)
    except (OSError, worker._Refused) as exc:
        log.error("worker check: the record of held tasks cannot be kept "
                  "(%s); no hard stop this time", worker._said(exc))
        return []
    return [(h, s, seen[key(h, s)]) for h, s in held
            if now - seen[key(h, s)] >= HARD_STOP_S]


def _hard_stop(team_dir: Path, paths: JournalPaths, holder: Holder,
               session: Proc, overdue: bool, proc_root: Path | None,
               runner: sd.Runner | None,
               signaller: Signaller | None) -> None:
    """End *session*, which held *holder*'s task past the hard stop, under
    the task's lock and once the claim, read again, still names the same
    owner: no journal command of the session is cut in half, and a session
    that let the task go meanwhile is not ended for it. *overdue* (past
    due by :data:`HARD_STOP_GRACE_S`): without the lock, when it cannot be
    had."""
    from tigerharness.journal import deps
    from tigerharness.journal.lock import task_lock
    from tigerharness.journal.models import JournalModelError, State
    from tigerharness.journal.paths import JournalPathError

    named = _named(holder.task)
    owner = holder.owner
    if (owner.pid, owner.starttime) != (session.pid, session.starttime):
        owner = dataclasses.replace(owner, pid=session.pid,
                                    starttime=session.starttime,
                                    session_id=None)
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(task_lock(paths, holder.task,
                                          wait_s=CHECK_LOCK_WAIT_S))
        except JournalPathError as exc:  # its lock, past the wait, too
            if not overdue:
                log.error("worker check: the hard stop of task %s waits: "
                          "its lock cannot be had (%s)", named,
                          type(exc).__name__)
                return
            log.warning("worker check: task %s is past its hard stop by "
                        "more than %d minutes and its lock cannot be had "
                        "(%s): its session is ended without it", named,
                        HARD_STOP_GRACE_S // 60, type(exc).__name__)
        try:
            status = deps.load(paths, holder.task)
        except (JournalModelError, OSError):
            status = None
        if (status is None or status.state is not State.IN_PROGRESS
                or status.owner != holder.owner):
            log.info("worker check: task %s is not held as it was; no "
                     "hard stop", named)
            return
        why = end(team_dir, owner, proc_root=proc_root, runner=runner,
                  signaller=signaller, wait_s=CHECK_END_WAIT_S)
    if why:
        log.error("worker check: the hard stop of task %s failed: %s",
                  named, why)
    else:
        log.warning("worker check: task %s was held past %g hours: its "
                    "session was ended", named, HARD_STOP_S / 3600)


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
        named = next((tid for tid in unread if tid and tid != PAST_CAP), "")
        until = ("it can be read again (`tigerharness journal list` names "
                 "it)")
        if named:
            what = f"task {named} cannot be read"
        elif PAST_CAP in unread:
            what = (f"the journal holds more task entries than the check "
                    f"reads ({SCAN_MAX})")
            until = "there are fewer"
        else:
            what = "a task entry cannot be read"
        text = (f"{team_dir.name}: leftovers not ended: {what}. Processes a "
                f"worker's task left behind are not cleaned up until "
                f"{until}. You hear of this once a day while it lasts.")
        if not worker._send(text, notifier, base=team_dir) and recorded:
            worker._keep_told(team_dir, home, told)
    except Exception as exc:
        log.error("worker check: the Operator's note failed: %s",
                  type(exc).__name__)


def check(team_dir: Path, *, proc_root: Path | None = None,
          runner: sd.Runner | None = None,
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
           runner: sd.Runner | None, signaller: Signaller | None,
           notifier: worker.Notifier | None, home: Path,
           clock: Callable[[], float], epoch: Callable[[], float]) -> None:
    unit = worker.unit_name(team_dir)
    root = _owner._root(proc_root)
    try:
        server = ws.main_pid(unit, runner)
    except ws.Unknown as exc:
        log.warning("worker check: %s; nothing looked at", exc)
        return
    if server <= 1:
        return  # no worker server runs
    if not _serves(team_dir, server, root):
        log.info("worker check: the worker server does not serve this team's "
                 "folder; nothing looked at")
        return
    boot = _owner.boot_id(root) or ""
    try:
        first = _list(root, unit)  # before the claims are read
    except ws.Unknown as exc:
        log.warning("worker check: the processes cannot be listed (%s); "
                    "nothing looked at", exc)
        return
    paths = JournalPaths(team_dir / "journal")
    now = clock()
    try:
        holders, ended.unread = _holders(paths, root, unit)
    except ws.Unknown:
        holders, ended.unread = [], [""]
        # The record of held tasks is kept as it is.
        log.warning("worker check: the journal cannot be read; no hard stop "
                    "this time")
    else:
        if ws._is_uuid(boot):
            for h, s, since in _hard_stops(team_dir, holders, first, server,
                                           now, boot, home, ended.unread):
                _hard_stop(team_dir, paths, h, s,
                           now - since >= HARD_STOP_S + HARD_STOP_GRACE_S,
                           proc_root, runner, signaller)
        else:
            log.error("worker check: this boot's id cannot be read; no hard "
                      "stop")
    detached = _detached(first, server, _floor(team_dir, home, holders, first,
                                               server, now))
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
