"""``tigerharness worker status``: what a main session needs to open and
close the team's workers as the work needs (the Operator, 2026-12-26).

Read only, in fixed words: the team's limit (``journal parallel``), how
many tasks workers and drives work now and how many are ready, each open
worker chat with its size and the task it works or since when it has had
none, and how many more may be open; with a teammate on another vendor, how
many ready tasks are not a worker's, and for whom a place is kept
(:func:`_kept_lines`). A chat is named by the id the Claude app's server
started it with (its process's ``--session-id``, never a file a drive can
write), so that the right one is closed. Since when a worker is idle is its
own lease's word (``journal/.workers/``), shown and trusted for nothing.

**How big a chat is** (:func:`_size`): the tokens its model read for its last
answer, from the end of its transcript, which its lease names. An open chat
drops nothing and reads all of it at each wake-up, so one past :data:`BIG`
that waits with no task is to be closed for a fresh one, and the last line
counts as if it were closed. Never one that holds a task, nor any while the
sweep finds a task entry it cannot read (it may hold that one), nor one
between two steps (it may be taking one). Both files can be written by the chat itself, so a
size moves nothing but that advice, and whatever is odd in them is "size not
known".
"""
from __future__ import annotations

import heapq
import json
import logging
import os
import stat
import sys
import time
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from typing import TextIO

from tigerharness import systemd as sd
from tigerharness import next_drive, usage_guard, vendors
from tigerharness.journal import board, limit
from tigerharness.journal import owner as _owner
from tigerharness.journal.paths import JournalPaths
from tigerharness.journal.sweep import SweepResult

from . import worker
from . import worker_check as wc
from . import worker_session as ws
from . import worker_take as wt
from . import worker_wait as ww
from .cost import SYNTHETIC

log = logging.getLogger("tigerharness.vendors.claude.worker_status")

#: The most leases read, those written last, of the most looked at. Every chat
#: leaves one for good: past these a worker's idle time and size may be left
#: out.
LEASES_MAX = 500
LEASES_SEEN = 20_000
ID_MAX = 80
#: The tokens past which a chat that waits is to be closed for a fresh one,
#: which begins at about 41,000 (measured on a team's worker, 2026-12).
BIG = 100_000
#: The bytes read of a transcript, from its end, and the sizes believed, in
#: tokens: what Claude Code sends before any work is more than the least, and
#: the most is ten times what today's largest models take.
TAIL = 256 * 1024
SIZES = range(1_000, 10_000_000)
#: What Claude Code counts of a request's context, in an answer's ``usage``.
CONTEXT = ("input_tokens", "cache_read_input_tokens",
           "cache_creation_input_tokens")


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


def _written(path: Path) -> float:
    """When *path* was written last; 0 when that cannot be told."""
    try:
        return path.lstat().st_mtime
    except OSError:
        return 0.0


def _leases(team_dir: Path, sessions: list[ws.Session]
            ) -> tuple[dict[int, float], dict[int, list[str]]]:
    """What the leases say of *sessions*, by pid: since when each has had no
    task (those of which none says it are left out), and its session ids,
    more than one after a ``/clear``."""
    idle: dict[int, float] = {}
    ids: dict[int, list[str]] = {}
    try:
        names = [p.name for p in heapq.nlargest(
            LEASES_MAX, islice((team_dir / "journal" / ww.LEASES).iterdir(),
                               LEASES_SEEN), key=_written)]
    except OSError:
        return idle, ids
    for name in names:
        lease = ww.read_lease(team_dir, name)
        for session in sessions:
            at = ww.idle_since(lease, session)
            if at is not None:
                idle[session.pid] = at
            if (ww.is_lease_of(lease, session)
                    and ww.is_session_id(name.removesuffix(".json"))):
                ids.setdefault(session.pid, []).append(
                    name.removesuffix(".json"))
    return idle, ids


# ------------------------------------------------------------ how big it is


def _end_of(path: Path) -> bytes:
    """The last :data:`TAIL` bytes of the transcript at *path*, from the start
    of a line on. Neither its folder nor the file is opened through a link,
    and only a regular file is read; raises :class:`worker._Refused` or
    OSError."""
    with worker._opened(path.parent.parent, path.parent.name) as inside:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                     | os.O_NOCTTY | os.O_CLOEXEC, dir_fd=inside)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise worker._Refused("is not a regular file")
        cut = max(info.st_size - TAIL, 0)
        with open(fd, "rb", closefd=False) as file:
            file.seek(cut)
            data = file.read(TAIL)
    finally:
        os.close(fd)
    # What is left of the line the cut is in is no line.
    return data.partition(b"\n")[2] if cut else data


def _tokens(line: bytes) -> int | None:
    """The size that *line* of a transcript gives the main conversation: 0
    when it says that one before it no longer holds, or gives none that can
    be believed; None when it is no answer of that conversation's model."""
    if b'"usage"' not in line and b'"compact_boundary"' not in line:
        return None
    try:
        record = json.loads(line)
    except (ValueError, RecursionError):  # the line being written now, say
        return None
    if not isinstance(record, dict) or record.get("isSidechain"):
        return None
    if record.get("subtype") == "compact_boundary":
        return 0
    said = record.get("message")
    if (record.get("type") != "assistant" or not isinstance(said, dict)
            or said.get("model") == SYNTHETIC):
        return None
    usage = said.get("usage")
    parts = ([usage.get(key, 0) for key in CONTEXT]
             if isinstance(usage, dict) else [])
    if not all(type(n) is int and 0 <= n < SIZES.stop for n in parts):
        return 0
    return sum(parts) if sum(parts) in SIZES else 0


def _size(folders: list[Path], ids: list[str]) -> int | None:
    """How many tokens the chat with the session ids *ids* holds (module
    docstring), from the transcript written last of those in Claude Code's
    *folders*, the only one read; None when it is not known."""
    try:
        newest = max((path for folder in folders for name in ids for path in
                      (folder / "projects").glob(f"*/{name}.jsonl")
                      if not (path.is_symlink() or path.parent.is_symlink())),
                     key=_written, default=None)
        end = _end_of(newest) if newest else b""
    except (OSError, worker._Refused) as exc:
        log.info("worker status: a transcript cannot be read (%s)",
                 worker._said(exc))
        return None
    found = (_tokens(line) for line in reversed(end.split(b"\n")))
    return next((n for n in found if n is not None), 0) or None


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
    idle, ids = _leases(team_dir, list(sessions.values()))
    folders = list(dict.fromkeys(Path(f) for f in (
        os.environ.get("CLAUDE_CONFIG_DIR"), home / ".claude") if f))
    sizes = {pid: _size(folders, ids.get(pid, [])) for pid in sessions}
    waiting = [s for s in found.active if not s.task]
    big = [] if result.malformed else [
        s for s in waiting if (sizes[s.pid] or 0) > BIG]
    useless = sum(not s.task and (sessions[s.pid].key in found.refused
                                  or s in found.idle) for s in found.live)
    # With those closed that the lines below say to close: how many places
    # are free, and how many of the big ones get a fresh one in their place.
    room = most - (len(found.live) - useless - len(big))
    fresh = min(len(big), max(room, 0))
    say(f"Worker chats: {len(found.live)}.")
    for seen in sorted(found.live, key=lambda s: s.pid):  # the same everywhere
        session = sessions[seen.pid]
        size = sizes[seen.pid]
        name = (f"{chat_id(seen.pid, root)}, "
                + (f"{round(size / 1000)} thousand tokens" if size else
                   "size not known"))
        if seen.task:
            record = wt._take_record(team_dir, session, seen.task, home=home)
            task = seen.task if ww.is_task_id(seen.task) else "of an odd id"
            say(f"- {name}: works task {task}"
                f"{_clock(record['at'] if record else None)}")
        elif session.key in found.refused:
            say(f"- {name}: takes no task, for good: "
                f"{found.why[session.key]}. Close it")
        elif seen in found.idle:
            say(f"- {name}: stuck, with no task and no wait running (or in "
                f"the seconds between two steps: look again in a minute). "
                f"Still so then? Close it")
        elif seen in waiting:
            say(f"- {name}: waits for work{_clock(idle.get(seen.pid))}"
                + ("" if seen not in big else
                   ". It has grown big, and reads all of that each time it "
                   "wakes: close this one"
                   + (", open a fresh one" if fresh == len(big) else "")))
        else:
            say(f"- {name}: starts, or is between two steps")
    # What stops :func:`worker_wait.due_now` for every worker alike: each has
    # its line above.
    halted = bool(result.malformed or refused or paused or found.held_back)
    spare = len(waiting)  # a big one's fresh one waits in its place
    more = 0
    # Beside drives of another tool, not every ready task gets a place.
    if not (working >= most or halted) and ready > spare:
        more = max(0, min(room - fresh,
                          (takes if many_vendors else ready) - spare))
    if fresh:
        ones = "the big one" if len(big) == 1 else f"the {len(big)} big ones"
        say(f"Open {fresh + more} once you have closed {ones}" + (
            f": {fresh} in {'its' if fresh == 1 else 'their'} place, {more} "
            f"more for the work that waits." if more else ", and no more."))
    elif room <= 0:
        say("Open none: as many are open as the limit allows"
            + (f", and {-room} more: close one that has no task." if room < 0
               else "."))
    elif working >= most:
        say("Open none now: as many tasks are worked as the limit allows.")
    elif halted:
        say("Open none now: no worker, open or new, takes a task (the reason "
            "is above).")
    elif ready > spare:
        say(f"Work waits: open {more} more." if more else
            "Open none now: the places that are left are kept, or a worker "
            "that waits takes them.")
    else:
        say(f"Open none now: no ready task lacks a worker (there is room for "
            f"{room}).")
    return 0
