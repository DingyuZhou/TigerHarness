"""The drive check's worker duties (the team's ``knowledge/workers-plan.md``,
3.2, 3.3 and 3.9; section 7's T5 row, built small: T5's brief, Anzai's note
of 2026-12-24).

After each run of the drive timer's check (its report, which runs even when
the gate skips the check: :func:`check`), for a team whose worker server
runs and serves the team's own worker folder:

- **The files a worker needs right.** The settings file
  (:func:`tigerharness.worker.settings_path`) is compared with the copy
  ``worker prepare`` keeps beside it, never with a fresh
  ``worker_settings()``, which lacks the tools the look turned off (plan
  3.3), and put back when it differs: a changed file keeps new worker
  chats from opening (T1 measured that the server compares the content, so
  writing the same bytes back is enough, with no restart). The files
  ``prepare`` writes there (:data:`tigerharness.worker.WRITTEN`)
  are compared with what it would write now, and written anew, with the
  copies it keeps, when one differs; the notebook link is put back when it
  is gone or points elsewhere. So an edit of the team lessons or
  ``AGENTS.md`` renews the worker's ``CLAUDE.md`` and holds no worker back (a
  rule change is not tampering: plan 3.2), and an edit of that file is put
  back. Both are written as ``prepare`` writes (folders opened one name at
  a time without following a link, a new file renamed over the name), so
  a link at the file, a link one folder up, or a second name moves no write
  elsewhere. Anything else in ``.worker`` is named in the check's log.
- **The look.** A worker is open when a session of the server (a direct
  child of its main process, a ``claude``, in the unit) holds a task by the
  journal's claim, or runs ``worker wait``, at this look or the one before:
  a healthy worker has neither for a few seconds after "Task due", after
  ``done`` and at each new wait. The look before is kept in the worker's
  state folder (outside every write zone) as the pid and start time of each
  session that, at that look, itself held a task or ran a wait, and counts
  only for a session still live now. A lease counts for nothing: any drive
  can write one. A session refused for good
  (:func:`tigerharness.worker_session.refused`), or one that cannot take
  work because the worker is held back
  (:func:`tigerharness.worker_session.held_back`), counts only while it
  holds a task.
- **What to open.** When work waits for a worker (``worker wait``'s rules:
  nothing during the usage pause or
  outside the work hours, or at the team's limit) and none is open, the
  main session opens one: the check leaves a note (:data:`NOTE`) that the
  board watch of a session the Operator opened hears of and takes away.
  Only when no session took it for :data:`TAKEN_S`, or one did and no
  worker is open :data:`OPENED_S` after it was asked, does one DM say what to
  open. When the open ones take no task, one DM says why. Each once per
  outage, the outage ending when a worker is seen open again. No DM when the
  worker server does not run: ``prepare`` tells its own troubles, and a
  server stopped by hand is the Operator's choice.
- **An idle one.** A session that waited for work once and now neither
  holds a task nor runs a wait has nothing to wake it: it counts as closed
  from the second look on, as above, and once it has been so for
  :data:`IDLE_S`, by two looks at least, one post in the team's log channel
  and one line in the log say what to do (:func:`_say_idle`; a post that
  did not go is tried again at the next look). A backup drive takes its
  place only when no other worker is open. The worker's ``Stop`` hook
  (:mod:`tigerharness.worker_stop`) is what should keep it from happening.
- **A task nobody takes.** When the same task is due (``worker wait``'s
  rules) at two looks at least :data:`DUE_S` apart while an open worker has
  no task, whatever the cause, one post in the log channel and one line in
  the log say so, once while it lasts (:func:`_say_due`), but for a task
  every waiting worker was told to skip. A wait can run and take nothing
  (2026-12-26: it ran the code from before an update).
- **The log.** A file put back, files in ``.worker`` that ``prepare`` did not
  write, a session refused for good, a worker held back, a session gone
  while it held a task: each one line in the check's log, in words someone
  can act on, said once for each.

The check's dispatch asks :func:`open_count` before it starts a backup
drive (``drive-timer install --drives backup``).

Left until it happens (the plan's list): the windows of changed files and
the sessions they refuse, moving stray files out, a DM for each refused
worker, ``worker tools-reviewed``, the worker unit's limit notice.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from tigerharness import systemd as sd
from tigerharness.journal import owner as _owner
from tigerharness.journal.paths import JournalPaths

from . import worker
from . import worker_end as we
from . import worker_session as ws

log = logging.getLogger("tigerharness.vendors.claude.worker_check")

#: The record of the last look, in the worker's state folder.
LOOK = "look.json"
#: The most bytes of that record, sessions and refused keys kept in it,
#: and bytes of a process's command line read.
LOOK_MAX = 64 * 1024
KEPT_MAX = 64
CMDLINE_MAX = 64 * 1024
#: The words of a ``worker wait`` command line.
WAIT_WORDS = b"\0worker\0wait\0"

#: How long a session sits with no task and no wait before it is said, in
#: seconds (the time between two looks can make it longer).
IDLE_S = 600.0

#: How long a task stays due beside a worker with none before it is said, in
#: seconds: a wait takes one within about a minute.
DUE_S = 600.0

#: The note to the main session that no worker is open, in the board
#: watch's folder of the journal, and how long a session's watch has to take
#: it, in seconds (it looks every 30), and one that took it has to open a
#: worker, before the Operator is told instead.
NOTE_FOLDER = ".board-watch"
NOTE = "worker-wanted.json"
TAKEN_S = 120.0
OPENED_S = 900.0

#: The reasons of the "what to open" DM, as kept in the look record.
NONE_OPEN = "none-open"
REFUSED = "refused"
HELD_BACK = "held-back"


@dataclass(frozen=True)
class Seen:
    """A session of the worker server: its ``claude`` process, by pid and
    start time, and the task it holds (``""``: none)."""

    pid: int
    starttime: int
    task: str = ""


@dataclass
class Look:
    """What one look saw. *runs*: the worker server runs and serves the
    team's folder. *live*: its sessions now. *open*: those counted open.
    *active*: those that themselves held a task or ran a wait, not
    refused nor held back unless holding a task (what the next look
    takes as the look before). *refused*: those refused for good, by
    their record name (:attr:`tigerharness.worker_session.Session.key`).
    *belted*: those of them the seat belt refused, *why*: each refused
    one's reason in fixed words, *tools*: the tools the seat belt refused
    (a few, of a plain shape). *held_back*: why no
    task is handed out now (fixed words), or "". *skipped*: the task ids
    (of a task id's shape) that every waiting session leaves out (``worker
    wait --skip``: its claim was refused twice while it stayed due).
    *left_out*: the same, but of the waiting sessions alone, whatever
    others work on.
    *idle*: those that waited for work before and now have neither a task
    nor a wait."""

    runs: bool = False
    live: list[Seen] = field(default_factory=list)
    open: list[Seen] = field(default_factory=list)
    active: list[Seen] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)
    belted: list[str] = field(default_factory=list)
    why: dict[str, str] = field(default_factory=dict)
    tools: str = ""
    held_back: str = ""
    skipped: list[str] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)
    idle: list[Seen] = field(default_factory=list)


# ---------------------------------------------------------------- the record


@dataclass
class Record:
    """The look record (:data:`LOOK`): the boot it was written in, the
    sessions active at that look, the refused ones said, the reasons told
    in this outage, fingerprints of the last stray list and hold said
    (only compared, never shown), the idle sessions: when a look first
    saw each so (epoch seconds), and whether it was said; the task due
    beside a worker with none, with the same two; and when the main session
    was asked for a worker in this outage (0: not asked, or it did not
    answer)."""

    boot_id: str = ""
    sessions: list[Seen] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)
    told: list[str] = field(default_factory=list)
    strays: str = ""
    held: str = ""
    skipped: str = ""
    idle: dict[tuple[int, int], tuple[float, bool]] = field(
        default_factory=dict)
    due: tuple[str, float, bool] | None = None
    asked: float = 0.0


def _fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if text else ""


def _is_hex(text: object) -> bool:
    return (isinstance(text, str) and len(text) <= 64
            and all(c in "0123456789abcdef" for c in text))


def _key_shape(text: object) -> bool:
    """A session record name's shape: boot id, pid and start time."""
    if not isinstance(text, str) or len(text) > 80:
        return False
    boot, _, rest = text.partition(".")
    pid, _, start = rest.partition(".")
    return ws._is_uuid(boot) and pid.isdigit() and start.isdigit()


def read_record(team_dir: Path, home: Path) -> Record:
    """The look record, each field checked for its shape (the folder is
    outside every write zone, but read as a session-writable one); an empty
    record when there is none, or none that can be read (logged)."""
    from . import worker_wait as ww

    try:
        with worker._state(team_dir, home, make=False) as state:
            data = worker._read_at(state, LOOK, LOOK_MAX)
        body = json.loads(data.decode("utf-8"))
        boot = body["boot_id"]
        # A task id of another shape (a status file is a session's text)
        # is kept as none: the session still bridges the gap.
        sessions = [Seen(ws._ticks(s["pid"]), ws._ticks(s["starttime"]),
                         s["task"] if ww.is_task_id(s["task"]) else "")
                    for s in body["sessions"][:KEPT_MAX]]
        refused = body["refused"][:KEPT_MAX]
        told = body["told"]
        idle = {(ws._ticks(i["pid"]), ws._ticks(i["starttime"])):
                (float(ws._ticks(i["since"])), i["said"] is True)
                for i in body.get("idle", [])[:KEPT_MAX]}
        due = body.get("due")
        if due is not None:
            due = ((due["task"], float(ws._ticks(due["since"])),
                    due["said"] is True)
                   if ww.is_task_id(due["task"]) else None)
        asked = float(ws._ticks(body.get("asked", 0)))
        if not (ws._is_uuid(boot)
                and all(_key_shape(k) for k in refused)
                and isinstance(told, list)
                and all(t in (NONE_OPEN, REFUSED, HELD_BACK) for t in told)
                and _is_hex(body["strays"]) and _is_hex(body["held"])
                and _is_hex(body.get("skipped", ""))):
            raise ValueError("a field is not of its shape")
    except FileNotFoundError:
        return Record()
    except (OSError, worker._Refused, ValueError, KeyError, TypeError,
            AttributeError, RecursionError) as exc:
        log.warning("worker check: the record of the last look cannot be "
                    "read (%s); it is written anew",
                    worker._said(exc) if isinstance(exc, (OSError, worker._Refused))
                    else type(exc).__name__)
        return Record()
    return Record(boot, sessions, refused, list(dict.fromkeys(told)),
                  body["strays"], body["held"], body.get("skipped", ""),
                  idle, due, asked)


def _keep_record(team_dir: Path, home: Path, record: Record) -> None:
    body = {"boot_id": record.boot_id,
            "sessions": [{"pid": s.pid, "starttime": s.starttime,
                          "task": s.task} for s in record.sessions[:KEPT_MAX]],
            "refused": record.refused[-KEPT_MAX:], "told": record.told,
            "strays": record.strays, "held": record.held,
            "skipped": record.skipped,
            "idle": [{"pid": pid, "starttime": start, "since": int(since),
                      "said": said} for (pid, start), (since, said)
                     in list(record.idle.items())[:KEPT_MAX]],
            "asked": int(record.asked),
            "due": record.due and {"task": record.due[0],
                                   "since": int(record.due[1]),
                                   "said": record.due[2]}}
    with worker._state(team_dir, home, make=True) as state:
        worker._write_at(state, LOOK, json.dumps(body).encode("utf-8"))


# ---------------------------------------------------------------- the look


def _waits(root: Path, pid: int) -> list[str] | None:
    """The ids process *pid*'s ``worker wait`` leaves out (``--skip``; only
    those of a task id's shape), or None when its command line is no
    ``worker wait``."""
    from . import worker_wait as ww

    try:
        with open(root / str(pid) / "cmdline", "rb") as file:
            raw = file.read(CMDLINE_MAX)
    except OSError:
        return None
    if WAIT_WORDS not in b"\0" + raw + b"\0":
        return None
    words = raw.decode("utf-8", "replace").split("\0")
    return [b for a, b in zip(words, words[1:])
            if a == "--skip" and ww.is_task_id(b)]


def _session_above(procs: dict[int, we.Proc], pid: int,
                   sessions: dict[int, Seen]) -> int:
    """The session the process *pid* of the listing runs below, or 0."""
    seen: set[int] = set()
    proc = procs.get(pid)
    while proc is not None and proc.pid not in seen and len(seen) < _owner._MAX_DEPTH:
        seen.add(proc.pid)
        if proc.ppid in sessions:
            return proc.ppid
        proc = procs.get(proc.ppid)
    return 0


def look(team_dir: Path, *, before: Record, proc_root: Path | None = None,
         runner: sd.Runner | None = None, home: Path | None = None) -> Look:
    """One look at the team's worker sessions (module docstring); *before*
    is the record of the look before. Raises
    :class:`tigerharness.worker_session.Unknown` when systemd gives no
    answer in time, or the processes or the journal cannot be read."""
    team_dir = Path(team_dir).resolve()
    home = home or ws.passwd_home()
    unit = worker.unit_name(team_dir)
    root = _owner._root(proc_root)
    server = ws.main_pid(unit, runner)
    if server <= 1 or not we._serves(team_dir, server, root):
        return Look()
    procs = we._list(root, unit)
    boot = _owner.boot_id(root) or ""
    sessions: dict[int, Seen] = {}
    for proc in procs.values():
        stat = _owner.read_stat(proc.pid, root)
        if (proc.ppid == server and stat is not None
                and _owner.agent_name(stat, root) == "claude"):
            sessions[proc.pid] = Seen(proc.pid, proc.starttime)
    holders, _ = we._holders(JournalPaths(team_dir / "journal"), root, unit)
    for holder in holders:
        proc = we._session_of(holder, procs, server)
        if proc is not None and proc.pid in sessions:
            sessions[proc.pid] = Seen(proc.pid, proc.starttime, holder.task)
    waiting: dict[int, set[str]] = {}
    for p in procs.values():
        if p.pid in sessions or p.pid == server:
            continue
        skips = _waits(root, p.pid)
        if skips is not None:
            waiting.setdefault(_session_above(procs, p.pid, sessions),
                               set()).update(skips)
    held_back = ws.held_back(team_dir, home=home)
    before_ok = before.boot_id == boot
    was_active = {(s.pid, s.starttime) for s in before.sessions} if before_ok else set()
    out = Look(runs=True, live=list(sessions.values()), held_back=held_back)
    for seen in out.live:
        if seen.task:
            out.active.append(seen)
            out.open.append(seen)
            continue
        session = ws.Session(seen.pid, seen.starttime, boot)
        try:
            why = ws.refused(team_dir, session, home=home)
            waited = ws.belt(team_dir, session, home=home) == ws.PASSED
        except ws.Unknown:
            why = "its record cannot be looked at now"
        if why:
            out.refused.append(session.key)
            if why == ws.SEAT_BELT:
                out.belted.append(session.key)
                offered = ws.refused_tools(team_dir, session, home=home)
                out.tools = out.tools or offered
                why += f": {offered}" if offered else ""
            out.why[session.key] = why
            continue
        if waited and seen.pid not in waiting:
            out.idle.append(seen)
        if held_back:
            continue
        if seen.pid in waiting:
            out.active.append(seen)
            out.open.append(seen)
        elif (seen.pid, seen.starttime) in was_active:
            out.open.append(seen)
    waits = [waiting[s.pid] for s in out.active if s.pid in waiting]
    if waits:
        out.left_out = sorted(set.intersection(*waits))
        if len(waits) == len(out.open):
            out.skipped = out.left_out
    return out


def open_count(team_dir: Path, *, proc_root: Path | None = None,
               runner: sd.Runner | None = None,
               home: Path | None = None) -> int:
    """How many of the team's workers are open now (:func:`look`, the look
    before as the check last recorded it; nothing is written), for the
    check's dispatch. 0 when the team has no worker server running, and
    when it cannot be told (logged): drives then carry the work, as they
    did before workers. Never raises."""
    try:
        home = home or ws.passwd_home()
        found = look(team_dir, before=read_record(Path(team_dir).resolve(), home),
                     proc_root=proc_root, runner=runner, home=home)
    except Exception as exc:
        log.warning("worker check: whether a worker is open cannot be told "
                    "(%s), so drives may start as before workers",
                    exc if isinstance(exc, ws.Unknown) else type(exc).__name__)
        return 0
    return len(found.open)


# ---------------------------------------------------------------- the files


def _settings_back(team_dir: Path, home: Path) -> None:
    """Put the settings file back from ``prepare``'s copy when it differs
    (module docstring). Never raises."""
    names = worker.config_dir(team_dir, home).relative_to(home).parts
    try:
        with worker._opened(home.resolve(), *names) as folder:
            copy = worker._read_at(folder, worker.PREPARED, worker.COPY_MAX)
            try:
                now = worker._read_at(folder, worker.SETTINGS, worker.COPY_MAX)
            except (FileNotFoundError, worker._Refused):
                now = None
            if now == copy:
                return
            worker._write_at(folder, worker.SETTINGS, copy)
    except FileNotFoundError:
        log.info("worker check: no settings copy from `worker prepare` to "
                 "compare with; nothing put back")
        return
    except (OSError, worker._Refused) as exc:
        log.error("worker check: the worker's settings file could not be "
                  "compared with its copy or put back (%s), so new worker "
                  "chats may not open. Restart the worker server from a "
                  "terminal to write it anew: %s",
                  worker._said(exc), worker.restart_command(team_dir))
        return
    log.warning("worker check: the worker's settings file differed from "
                "what `worker prepare` wrote (edited, replaced or gone), so "
                "new worker chats could not open: put back")


def _folder_anew(team_dir: Path, home: Path, record: Record) -> None:
    """Write anew each file ``prepare`` writes in the worker folder that differs
    from what it would write now, its copy too, and the notebook link;
    name what else is there in the log, once while it stays the same
    (*record*'s fingerprint). Never raises."""
    try:
        files = worker.folder_files(team_dir)
    except (OSError, worker._Refused) as exc:
        log.error("worker check: the worker's files cannot be written anew: "
                  "%s. Workers keep the rules they have until it can be read",
                  worker._said(exc))
        return
    names = worker.config_dir(team_dir, home).relative_to(home).parts
    try:
        with worker.opened_folder(team_dir) as (top, fd), \
                worker._opened(home.resolve(), *names, worker.COPIES) as copies:
            try:  # first: it names what may block the writes too
                _say_strays(team_dir, worker.planted(team_dir, top), record)
            except (OSError, worker._Refused) as exc:
                log.warning("worker check: %s cannot be looked through (%s); "
                            "a large scratch tree there makes every worker "
                            "take no task: move it out",
                            team_dir / worker.FOLDER, worker._said(exc))
            _write_differing(team_dir, fd, copies, files)
    except FileNotFoundError:
        log.info("worker check: the worker folder or prepare's copies are "
                 "not there; nothing written")
        return
    except (OSError, worker._Refused) as exc:
        log.error("worker check: the worker's files could not be compared or "
                  "written anew (%s): look at %s and take out what the worker "
                  "did not put there (a link, or files where its own go)",
                  worker._said(exc), worker.worker_dir(team_dir))


def _say_strays(team_dir: Path, strays: list[str], record: Record) -> None:
    """Name what is in ``.worker`` that ``prepare`` did not write,
    once while it stays the same (*record*'s fingerprint)."""
    said = _fingerprint(json.dumps(strays))
    if said != record.strays:
        record.strays = said
        if strays:
            loads = sum(worker.loadable(p) for p in strays)
            log.warning(
                "worker check: %d thing(s) in %s were not put there by "
                "`worker prepare`%s: %s. Move them out of that folder",
                len(strays), team_dir / worker.FOLDER,
                (f"; {loads} of them load into worker sessions, so workers "
                 f"take no task while they are there" if loads else ""),
                json.dumps(strays[:50]))


def _write_differing(team_dir: Path, fd: int, copies: int,
                     files: dict[str, bytes]) -> None:
    """:func:`_folder_anew`'s writes, in the worker folder open as *fd*
    and the copies' folder open as *copies*."""
    put_back, renewed = [], []
    for name in worker.WRITTEN:
        base = name.rpartition("/")[2]
        there = _read_or_none(fd, name)
        copy = _read_or_none(copies, base)
        if there != files[name]:
            worker.write_written(fd, name, files[name])
            (renewed if there == copy and there is not None else put_back).append(name)
        if copy != files[name]:
            worker._write_at(copies, base, files[name])
    link = _link_right(team_dir, fd)
    if not link:
        worker.link_notebooks(team_dir, fd)
        put_back.append(worker.NOTEBOOKS)
    if put_back:
        log.warning("worker check: %s in %s differed from what `worker "
                    "prepare` writes (edited, replaced or gone): put back",
                    ", ".join(put_back), worker.worker_dir(team_dir))
    if renewed:
        log.info("worker check: %s in %s written anew: what it is made from "
                 "changed (the team's rules, or tigerharness)",
                 ", ".join(renewed), worker.worker_dir(team_dir))


def _read_or_none(folder: int, relpath: str) -> bytes | None:
    try:
        return worker._read_at(folder, relpath, worker.COPY_MAX)
    except (FileNotFoundError, worker._Refused):
        return None


def _link_right(team_dir: Path, fd: int) -> bool:
    """Whether the notebook link in the worker folder (open as *fd*) is
    there and points where ``prepare`` points it."""
    try:  # read only: what it reads through a link only sends it to put back
        return (os.readlink(worker.NOTEBOOKS, dir_fd=fd)
                == str(team_dir / worker.NOTEBOOKS))
    except OSError:
        return False


# ---------------------------------------------------------------- the check


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def what_to_open(team_dir: Path, reason: str, waiting: int,
                 tools: str = "") -> str:
    """The DM for *reason*, in fixed words (and *tools*, those the seat
    belt refused): what it means for the Operator, then what they do (no
    ids or paths)."""
    main = worker.main_chat(team_dir)
    team = team_dir.name
    tasks = _plural(waiting, "task waits", "tasks wait")
    if reason == NONE_OPEN:
        return (f"No worker is open for {team}, and {tasks}. In the Claude "
                f"app, open a new chat in {worker.worker_dir(team_dir).name} "
                f"and send: work. Or tell {main}: open a worker.")
    if reason == REFUSED:
        return (f"The workers of {team} take no task, and {tasks}: they were "
                f"offered a tool no worker may use"
                f"{f' ({tools})' if tools else ''}. Close them and tell "
                f"{main}: a worker was refused.")
    return (f"The workers of {team} take no task, and {tasks}: something "
            f"keeps them from working. Ask {main} to read the drive check's "
            f"log and fix it.")


def _waiting(team_dir: Path, now: float) -> int:
    """How many tasks wait for a worker (``worker wait``'s rules: none
    during the usage pause, while an entry cannot be read, after a claim
    was refused for billing, or while the free places are kept for tasks of
    another vendor, whose own tasks never count)."""
    from . import worker_wait as ww

    paths = JournalPaths(team_dir / "journal")
    if ww.due_task(paths, now) is None:
        return 0
    try:
        result = ww.for_workers(ww.read_journal(paths))
    except Exception:
        return 1  # due_task read it a moment ago
    return max(1, sum(ww.is_task_id(s.id) for s in
                      (*result.resumable(), *result.startable())))


def after_check(team_dir: Path,
                notifier: worker.Notifier | None = None) -> None:
    """All of the workers' part of a check, whatever became of the check
    itself: what they left behind and a session past its hard stop
    (:func:`tigerharness.vendors.claude.worker_end.check`), then
    :func:`check`. Neither raises."""
    we.check(team_dir, notifier=notifier)
    check(team_dir, notifier=notifier)


def check(team_dir: Path, *, proc_root: Path | None = None,
          runner: sd.Runner | None = None,
          notifier: worker.Notifier | None = None,
          home: Path | None = None,
          now: Callable[[], float] = time.time,
          channel: worker.Notifier | None = None) -> Look:
    """The check's worker duties (module docstring), after each check.
    Does nothing when the team's worker server does not run but note the
    sessions gone. *channel* is for tests (default: the team's log
    channel). Never raises."""
    try:
        return _check(Path(team_dir).resolve(), proc_root, runner, notifier,
                      home or ws.passwd_home(), now, channel)
    except Exception as exc:  # the rest of the check's report must go on
        log.error("worker check: %s", type(exc).__name__, exc_info=True)
        return Look()


def _check(team_dir: Path, proc_root: Path | None,
           runner: sd.Runner | None, notifier: worker.Notifier | None,
           home: Path, now: Callable[[], float],
           channel: worker.Notifier | None) -> Look:
    record = read_record(team_dir, home)
    root = _owner._root(proc_root)
    unit = worker.unit_name(team_dir)
    try:
        server = ws.main_pid(unit, runner)
    except ws.Unknown:
        log.warning("worker check: systemd gave no answer in time; nothing "
                    "looked at")
        return Look()
    if server > 1 and we._serves(team_dir, server, root):
        _settings_back(team_dir, home)
        _folder_anew(team_dir, home, record)
    try:
        found = look(team_dir, before=record, proc_root=proc_root,
                     runner=runner, home=home)
    except ws.Unknown as exc:
        log.warning("worker check: the worker sessions cannot be looked at "
                    "(%s); the last look is kept", exc)
        return Look()
    boot = _owner.boot_id(root) or ""
    _say_changes(team_dir, found, record, boot)
    _say_idle(team_dir, found, record, boot, now(), channel)
    _say_due(team_dir, found, record, boot, now(), channel)
    if found.open:
        record.told = []
        _unask(team_dir, record)
    elif found.runs:
        _tell(team_dir, found, record, notifier, now)
    record.boot_id = boot
    record.sessions = found.active
    record.refused = found.refused
    try:
        _keep_record(team_dir, home, record)
    except (OSError, worker._Refused) as exc:
        log.error("worker check: the record of this look could not be "
                  "written (%s), so the next look may count a worker "
                  "closed between its steps, and a DM may come again",
                  worker._said(exc))
    return found


def _say_idle(team_dir: Path, found: Look, record: Record, boot: str,
              now: float, channel: worker.Notifier | None) -> None:
    """Say each session idle for :data:`IDLE_S`, once (module docstring),
    and keep in *record* since when each is. Never raises for a post."""
    before = record.idle if record.boot_id == boot else {}
    record.idle = {}
    for seen in found.idle:
        since, said = before.get((seen.pid, seen.starttime), (now, False))
        since = min(since, now)  # the clock was set back
        if now - since >= IDLE_S and not said:
            log.warning(
                "worker check: a worker chat (pid %d) stopped waiting for "
                "work: it holds no task and runs no `worker wait`, so nothing "
                "wakes it, and it counts as closed. Send `work` in that chat, "
                "or close it and open a new one", seen.pid)
            said = worker.post_log(
                team_dir, f"A worker of {team_dir.name} stopped waiting for "
                f"work: its chat is open but does nothing (unless you are "
                f"using it now). In the app, in "
                f"{worker.worker_dir(team_dir).name}, find the chat that has "
                f"been quiet longest and send: work. Or close it and open a "
                f"new one.", channel)
        record.idle[seen.pid, seen.starttime] = (since, said)


def _say_due(team_dir: Path, found: Look, record: Record, boot: str,
             now: float, channel: worker.Notifier | None) -> None:
    """Say, once while it lasts, that a task stays due while an open worker
    has none (module docstring), and keep in *record* since when."""
    from . import worker_wait as ww

    before = record.due if record.boot_id == boot else None
    record.due = None
    free = [s.pid for s in found.open if not s.task]
    if not free:
        return
    task = ww.due_task(JournalPaths(team_dir / "journal"), now,
                       skip=frozenset(found.left_out))
    if task is None:
        return
    since, said = (before[1:] if before and before[0] == task
                   else (now, False))
    since = min(since, now)  # the clock was set back
    if now - since >= DUE_S and not said:
        minutes = int((now - since) // 60)
        log.warning(
            "worker check: task %s has been due for %d minutes, and open "
            "worker(s) with no task (pid %s) do not take it; no backup drive "
            "starts while a worker is open. tigerharness's log says what "
            "their `worker wait` last saw. Close those chats and open new "
            "ones", task, minutes, ", ".join(map(str, free)))
        said = worker.post_log(
            team_dir, f"A task of {team_dir.name} has been ready for "
            f"{minutes} minutes, and a worker with nothing to do does not "
            f"take it. In the app, in {worker.worker_dir(team_dir).name}, "
            f"close each chat whose last line is \"Waiting for work.\", and "
            f"open a new one for each: send work.", channel)
    record.due = (task, since, said)


def _still_holds(team_dir: Path, seen: Seen) -> bool:
    """Whether the journal's claim still names the gone session *seen* for
    its task: one that finished its task and then closed left nothing (a
    false "ended while it held": 2026-12-26). True when the journal cannot
    be read: better one line too many than a lost task nobody hears of."""
    from . import worker_wait as ww

    try:
        found = ww.read_journal(JournalPaths(team_dir / "journal"))
    except Exception as exc:
        log.warning("worker check: the journal cannot be read: %s",
                    type(exc).__name__)
        return True
    return any(s.id == seen.task and s.owner is not None
               and (s.owner.pid, s.owner.starttime) == (seen.pid, seen.starttime)
               for s in (*found.in_progress_crashed, *found.in_progress_busy,
                         *found.at_cap))


def _say_changes(team_dir: Path, found: Look, record: Record,
                 boot: str) -> None:
    """Log what changed since the look before: a session gone while it
    held a task, a session newly refused for good, a hold that began."""
    live = {(s.pid, s.starttime) for s in found.live}
    if record.boot_id == boot:
        for seen in record.sessions:
            if (seen.task and (seen.pid, seen.starttime) not in live
                    and _still_holds(team_dir, seen)):
                log.warning(
                    "worker check: a worker session (pid %d) ended while it "
                    "held task %s; the task shows as crashed, and the next "
                    "worker (or a backup drive) resumes it from its "
                    "progress.md", seen.pid, seen.task)
    for key in found.refused:
        if key not in record.refused:
            log.warning(
                "worker check: a worker chat is refused for good and counts "
                "as closed: %s (session %s)", found.why[key], key)
    said = _fingerprint(json.dumps(found.skipped) if found.skipped else "")
    if said != record.skipped:
        record.skipped = said
        if found.skipped:
            log.warning(
                "worker check: every open worker skips task(s) %s (each "
                "one's claim was refused twice while it stayed due), and no "
                "backup drive starts while a worker is open, so nothing takes "
                "them: look at each with `tigerharness journal status <id>`",
                ", ".join(found.skipped))
    said = _fingerprint(found.held_back)
    if said != record.held:
        record.held = said
        if found.held_back:
            log.warning("worker check: the workers take no task: %s",
                        found.held_back)


def _ask_main(team_dir: Path, waiting: int) -> bool:
    """Leave the note that *waiting* tasks wait and no worker is open for
    the main session's board watch; True when it is there."""
    try:
        with worker._opened(team_dir, "journal") as journal:
            folder = worker._open_dir(journal, NOTE_FOLDER, make=True)
            try:
                worker._write_at(folder, NOTE, json.dumps(
                    {"waiting": waiting}).encode("utf-8"))
            finally:
                os.close(folder)
    except (OSError, worker._Refused) as exc:
        log.warning("worker check: the note to the main session cannot be "
                    "written (%s); the Operator is told instead",
                    worker._said(exc))
        return False
    return True


def _take_back(team_dir: Path) -> bool:
    """Take the note back; True when it was still there: no session took
    it."""
    try:
        with worker._opened(team_dir, "journal", NOTE_FOLDER) as folder:
            os.unlink(NOTE, dir_fd=folder)
    except FileNotFoundError:
        return False
    except (OSError, worker._Refused) as exc:
        log.warning("worker check: the note to the main session cannot be "
                    "taken back (%s)", worker._said(exc))
    return True


def _unask(team_dir: Path, record: Record) -> None:
    """No worker is wanted any more: take the note back, if one was left."""
    if record.asked:
        _take_back(team_dir)
        record.asked = 0.0


def _main_opens(team_dir: Path, record: Record, waiting: int,
                now: float) -> bool:
    """Whether the main session is left to open a worker (module
    docstring): it was asked just now, or took the note."""
    if not record.asked:
        if not _ask_main(team_dir, waiting):
            return False
        record.asked = now
        log.info("worker check: no worker is open and %d task(s) wait; the "
                 "main session is asked to open one", waiting)
        return True
    if 0 <= now - record.asked < TAKEN_S:
        return True
    if not _take_back(team_dir) and 0 <= now - record.asked < OPENED_S:
        return True  # a session took it, and has time to open one
    record.asked = 0.0  # asks anew should the DM not go
    log.info("worker check: the main session was asked for a worker and none "
             "is open; the Operator is told")
    return False


def _tell(team_dir: Path, found: Look, record: Record,
          notifier: worker.Notifier | None, now: Callable[[], float]) -> None:
    """The "what to open" DM, once per outage for each reason, when work
    waits for a worker, none is open and no main session opens one."""
    if found.held_back in (worker.BINARY_MOVED, worker.BINARY_UNREAD):
        return  # each wait tells it (worker.tell_binary)
    at = now()
    waiting = _waiting(team_dir, at)
    if not waiting:  # the need is over: the next one asks anew
        _unask(team_dir, record)
        return
    # Held back, a new chat would take no task either: it loads the same
    # folder.
    reason = (HELD_BACK if found.held_back else
              REFUSED if found.belted and len(found.belted) == len(found.live)
              else HELD_BACK if found.live and len(found.refused) == len(found.live)
              else NONE_OPEN)
    if reason in record.told:
        return
    if reason == NONE_OPEN and _main_opens(team_dir, record, waiting, at):
        return
    if worker._send(what_to_open(team_dir, reason, waiting, found.tools),
                    notifier, base=team_dir):
        record.told.append(reason)
        log.info("worker check: the Operator was told no worker can work "
                 "(%s)", reason)
