"""``tigerharness worker status``: what a main session needs to open and
close the team's workers as the work needs (the Operator, 2026-12-26).

Read only, in fixed words: the team's limit (``journal parallel``), how
many tasks workers and drives work now and how many are ready, each open
worker chat with the task it works or since when it has had none, and how
many more may be open; with a teammate on another vendor, how many ready tasks are
not a worker's, and for whom a place is kept (:func:`_kept_lines`). A chat is named by the id the Claude app's server
started it with (its process's ``--session-id``, never a file a drive can
write), so that the right one is closed. Since when a worker is idle is its
own lease's word (``journal/.workers/``), shown and trusted for nothing.
"""
from __future__ import annotations

import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import TextIO

from tigerharness import systemd as sd
from tigerharness import next_drive, usage_guard, vendors
from tigerharness.journal import board, limit
from tigerharness.journal import owner as _owner
from tigerharness.journal.paths import JournalPaths
from tigerharness.journal.sweep import SweepResult

from . import worker_check as wc
from . import worker_session as ws
from . import worker_take as wt
from . import worker_wait as ww

log = logging.getLogger("tigerharness.vendors.claude.worker_status")

#: The most leases read: past it a worker's idle time may be left out.
LEASES_MAX = 500
ID_MAX = 80


def chat_id(pid: int, root: Path) -> str:
    """The session id on the command line of the chat's process *pid*, or
    words with its pid when it has none of an id's shape."""
    try:
        with open(root / str(pid) / "cmdline", "rb") as file:
            words = file.read(wc.CMDLINE_MAX).decode("utf-8", "replace").split("\0")
    except OSError:
        words = []
    for flag, value in zip(words, words[1:]):
        if (flag == "--session-id" and 0 < len(value) <= ID_MAX
                and value.isascii()
                and all(c.isalnum() or c in "_-" for c in value)):
            return value
    return f"a chat with no id (pid {pid})"


def _clock(at: float | None) -> str:
    """``" since <UTC time>"``, or "" when it is not known."""
    if at is None:
        return ""
    try:
        then = datetime.fromtimestamp(at, timezone.utc)
    except (ValueError, OverflowError, OSError):
        return ""
    return f" since {then:%Y-%m-%d %H:%M} UTC"


def _idle_times(team_dir: Path, sessions: list[ws.Session]) -> dict[int, float]:
    """Since when each of *sessions* has had no task, by pid, from the
    leases; those of which none says it are left out."""
    try:
        names = [p.name for p, _ in zip(
            (team_dir / "journal" / ww.LEASES).iterdir(), range(LEASES_MAX))]
    except OSError:
        return {}
    found: dict[int, float] = {}
    for name in names:
        lease = ww.read_lease(team_dir, name)
        for session in sessions:
            at = ww.idle_since(lease, session)
            if at is not None:
                found[session.pid] = at
    return found


def _kept_lines(result: SweepResult, view: SweepResult,
                kept: dict[str, str]) -> list[str]:
    """What a team with a teammate on another vendor sees besides: *view* is
    the part of *result* that is for workers, *kept* the tasks a place is
    kept for (:func:`tigerharness.next_drive.places_kept`)."""
    others = (len(result.resumable()) + len(result.startable())
              - len(view.resumable()) - len(view.startable()))
    lines = []
    if others:
        lines.append(f"Ready, but not for a worker: {others}. Another AI tool "
                     f"works them, which the drive timer starts, or none can "
                     f"(`tigerharness journal list` says which): open no "
                     f"worker for them.")
    for name, task in sorted(kept.items()):
        task = task if ww.is_task_id(task) else "of an odd id"
        lines.append(f"A place is kept for task {task} "
                     f"({vendors.adapter(name).title}), which the drive "
                     f"timer starts.")
    return lines


def _places(paths: JournalPaths, result: SweepResult, view: SweepResult,
            left: int, now: float) -> tuple[int, dict[str, str]]:
    """How many of the workers' tasks (*view*) get one of the *left* free
    places, in the board's order, and the tasks a place is kept for
    meanwhile (:func:`tigerharness.next_drive.places_kept`); on a full board,
    for whom the next one is kept."""
    takes, kept = 0, {}
    mine = [s.id for s in view.resumable() + view.startable()
            if ww.is_task_id(s.id)]
    for each in mine[:max(left, 1)]:
        kept = next_drive.places_kept(paths, result, view, each, now)
        if takes + len(kept) >= left:
            break
        takes += 1
    return takes, kept


def main(team_dir: Path, *, out: TextIO | None = None,
         proc_root: Path | None = None, runner: sd.Runner | None = None,
         home: Path | None = None) -> int:
    """Print the status (module docstring). Exit 0, or 1 when it cannot be
    told now (a line says why)."""
    out = sys.stdout if out is None else out
    team_dir = Path(team_dir).resolve()
    home = home or ws.passwd_home()
    root = _owner._root(proc_root)
    paths = JournalPaths(team_dir / "journal")

    def say(line: str) -> None:
        print(line, file=out)

    try:
        most = board.read_parallel(paths)[0]
    except board.BoardError as exc:
        say(f"Cannot tell: {exc} Open no worker.")
        return 1
    try:
        found = wc.look(team_dir, before=wc.read_record(team_dir, home),
                        proc_root=proc_root, runner=runner, home=home)
        result = ww.read_journal(paths)
        view = ww.for_workers(result)
    except Exception as exc:
        log.warning("worker status: %s", type(exc).__name__)
        say(f"Cannot tell now ({exc if isinstance(exc, ws.Unknown) else type(exc).__name__}): "
            f"try again in a minute, and open no worker meanwhile.")
        return 1
    working = len(limit.worked(result, proc_root))
    mine = view.resumable() + view.startable()
    ready = len(mine)
    now = time.time()
    many_vendors = bool(vendors.others(team_dir))
    takes, kept = _places(paths, result, view, most - working, now)
    say(f"Limit: {most} at once (`tigerharness journal parallel`, the "
        f"Operator's to change), workers and drives together. Worked now: "
        f"{working}. Ready to be taken: {ready}.")
    for line in _kept_lines(result, view, kept):
        say(line)
    if result.malformed:
        say(f"{len(result.malformed)} task entries cannot be read: no worker "
            f"takes a task until they can (`tigerharness journal due` names "
            f"them).")
    refused = ww._billing_refused(paths, now)
    if refused:
        say("No worker takes a task now: a claim was refused in the last day, "
            "for billing or because the guard was not seen (`tigerharness "
            "journal due` says which, once a task is ready).")
    try:
        with ww.quiet():
            paused = bool(usage_guard.why_paused(
                paths, now, ww.own_plan(paths)))
    except Exception:
        paused = True
    if paused:
        say("No worker takes a task now: the usage line, or the team's work "
            "hours (`tigerharness journal usage`, `journal hours`).")
    if not found.runs:
        say("No worker server runs for this team, so there is no worker to "
            "open or close (`tigerharness worker install`).")
        return 0
    if found.held_back:
        say(f"No worker takes a task now: {found.held_back}.")

    boot = _owner.boot_id(root) or ""
    sessions = {s.pid: ws.Session(s.pid, s.starttime, boot) for s in found.live}
    idle = _idle_times(team_dir, list(sessions.values()))
    waiting = [s for s in found.active if not s.task]
    useless = 0
    say(f"Worker chats: {len(found.live)}.")
    for seen in sorted(found.live, key=lambda s: s.pid):  # the same everywhere
        session = sessions[seen.pid]
        name = chat_id(seen.pid, root)
        if seen.task:
            record = wt._take_record(team_dir, session, seen.task, home=home)
            task = seen.task if ww.is_task_id(seen.task) else "of an odd id"
            say(f"- {name}: works task {task}"
                f"{_clock(record['at'] if record else None)}")
        elif session.key in found.refused:
            useless += 1
            say(f"- {name}: takes no task, for good: "
                f"{found.why[session.key]}. Close it")
        elif seen in found.idle:
            useless += 1
            say(f"- {name}: stuck, with no task and no wait running (or in "
                f"the seconds between two steps: look again in a minute). "
                f"Still so then? Close it")
        elif seen in waiting:
            say(f"- {name}: waits for work{_clock(idle.get(seen.pid))}")
        else:
            say(f"- {name}: starts, or is between two steps")
    # What stops :func:`worker_wait.due_now` for every worker alike: each has
    # its line above.
    halted = bool(result.malformed or refused or paused or found.held_back)
    room = most - (len(found.live) - useless)
    spare = len(waiting)
    if room <= 0:
        say("Open none: as many are open as the limit allows"
            + (f", and {-room} more: close one that has no task." if room < 0
               else "."))
    elif working >= most:
        say("Open none now: as many tasks are worked as the limit allows.")
    elif halted:
        say("Open none now: no worker, open or new, takes a task (the reason "
            "is above).")
    elif ready > spare:
        # Beside drives of another tool, not every ready task gets a place.
        more = min(room, (takes if many_vendors else ready) - spare)
        say(f"Work waits: open {more} more." if more > 0 else
            "Open none now: the places that are left are kept, or a worker "
            "that waits takes them.")
    else:
        say(f"Open none now: no ready task lacks a worker (there is room for "
            f"{room}).")
    return 0
