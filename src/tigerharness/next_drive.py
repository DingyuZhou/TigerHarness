"""What the drive timer would start next, by vendor, in a team with more than
one (ADR 0019, section 10, point 2).

Workers take the tasks of their own vendor, so full workers would never let
another teammate have a turn. A worker therefore leaves a free place for an
older task of another vendor, but only on proof that somebody comes for it:
after each check, the board full or not, the timer writes here which task of
each vendor it starts as soon as there is a place (:func:`after_check`), and
:func:`named` gives that word while it is younger than :data:`FRESH_S`. No
timer, no word.

It names no task whose last drive ended before it claimed it
(:func:`never_began`): the place would stay empty. The dispatcher leaves such a
task alone for :data:`RETRY_S` too, so that it does not take the turn of the others at every
check.

A drive can write both files. What they hold is a task's id to look up on the
board, never words to show. A team with one vendor has no word for workers, and a
failed start only of a drive on its persona's own model.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from . import usage_guard, vendors
from .journal.due import DueCheck
from .journal.lock import report_lock
from .journal.paths import JournalPathError, JournalPaths
from .journal.sweep import SweepResult

log = logging.getLogger("tigerharness.next_drive")

FILE = ".next-drives.json"
FAILED_FILE = ".failed-starts.json"
#: How long a word counts: two checks, as the timer runs by default.
FRESH_S = 1200.0
#: How long a task whose drive ended before it claimed it is left alone.
RETRY_S = 3600.0


def _read(paths: JournalPaths, name: str) -> dict[str, object]:
    try:
        return usage_guard._json_object(usage_guard._read_small(
            paths.root / name, usage_guard.STATE_FILE_MAX))
    except FileNotFoundError:
        return {}
    except (OSError, usage_guard.LineError, ValueError) as exc:
        log.warning("next drive: %s cannot be used, so it counts as empty: %s",
                    paths.root / name, type(exc).__name__)
        return {}


def _write(paths: JournalPaths, name: str, data: dict[str, object]) -> None:
    folder = usage_guard._journal_folder(paths)
    try:
        usage_guard._replace_in(folder, name, json.dumps(data) + "\n")
    finally:
        os.close(folder)


def _since(at: object, now: float) -> float | None:
    """The seconds since *at*; None when it is no time, or yet to come."""
    if isinstance(at, bool) or not isinstance(at, (int, float)):
        return None
    try:
        return now - at if now >= at else None
    except OverflowError:  # an integer of 400 digits
        return None


def forget(paths: JournalPaths, now: float) -> None:
    """Delete the word for workers, and the failed starts once each is over."""
    over = [] if failed_starts(paths, now) else [FAILED_FILE]
    for name in (FILE, *over):
        try:
            (paths.root / name).unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            log.warning("next drive: cannot delete %s: %s", name, exc)


# ------------------------------------------------------- the word for workers


def named(paths: JournalPaths, now: float) -> dict[str, str]:
    """By vendor, the id of the task that the timer starts next, as its last
    check said; empty when that was more than :data:`FRESH_S` ago."""
    data = _read(paths, FILE)
    age = _since(data.get("at"), now)
    tasks = data.get("next")
    if age is None or age >= FRESH_S or not isinstance(tasks, dict):
        return {}
    return {name: task for name, task in tasks.items()
            if isinstance(task, str)}


def places_kept(paths: JournalPaths, result: SweepResult, view: SweepResult,
                task: str, now: float) -> dict[str, str]:
    """By vendor, the tasks a session leaves a free place for before it takes
    *task*: those that go before it on the board (*result*), that the timer
    starts next (:func:`named`), and that are not among the ones the session
    may claim (*view*, :meth:`SweepResult.for_session`). Reads no file while
    nothing goes before it."""
    mine = {s.id for s in view.resumable() + view.startable()}
    order = [s.id for s in result.resumable() + result.startable()]
    before = [i for i in order[:order.index(task)] if i not in mine]
    if not before:
        return {}
    said, own = named(paths, now), usage_guard.vendor_of(paths)
    kept = {}
    for each in before:
        tool = result.tools.get(each)
        if not isinstance(tool, vendors.NoTool):
            name = tool.name if tool else own
            if said.get(name) == each:
                kept[name] = each
    return kept


def after_check(team_dir: Path, paths: JournalPaths, found: SweepResult,
                check: DueCheck, now: float) -> None:
    """Write the word for *found*, what a sweep of the board just said, and
    *check*, what ``due`` made of it."""
    _write(paths, FILE, {"at": now, "next": _next(
        team_dir, paths, found, check, now)})


def _next(team_dir: Path, paths: JournalPaths, found: SweepResult,
          check: DueCheck, now: float) -> dict[str, str]:
    from . import drive_slots, drive_timer, work_hours
    from .journal import due

    if (check.shared_problems() or work_hours.closed(paths, now)
            or not drive_slots.peek().free):
        return {}  # nothing starts, whoever's task it is
    running = drive_timer.running_drives(team_dir)
    failed = failed_starts(paths, now)
    looked = {v.name: v for v in check.by_vendor or ()}
    out: dict[str, str] = {}
    own = usage_guard.vendor_of(paths)
    for name in sorted({own, *(tool.name for tool in found.tools.values()
                               if not isinstance(tool, vendors.NoTool))}):
        its = found.of_vendor(name)
        queue = [s for s in its.resumable() + its.startable()
                 if s.id not in failed
                 and drive_timer.drive_unit_name(team_dir, s.id) is not None]
        # Its drive runs and has yet to claim it: the place is this one's.
        begun = [s for s in queue if s.id in running]
        if queue and not begun:
            if drive_timer.held_back(team_dir, vendors.adapter(name),
                                     drive_timer.installed_drives(team_dir)):
                continue
            free = looked.get(name) or due.look(paths, name, queue, team_dir,
                                                now)
            begun = queue if free.free else []
        if begun:
            out[name] = begun[0].id
    return out


# ------------------------------------------------- drives that ended at once


def failed_starts(paths: JournalPaths, now: float) -> set[str]:
    """The tasks whose last drive ended before it claimed them, less than
    :data:`RETRY_S` ago."""
    return {task for task, at in _read(paths, FAILED_FILE).items()
            if (age := _since(at, now)) is not None and age < RETRY_S}


def never_began(team_dir: Path, task: str, now: float,
                own_model: bool = False) -> None:
    """A drive of *task* ended before it claimed it: the guard, a program that
    cannot start, a tool that gave up. No try is counted then, so the next
    check would start it again, before all others, for ever. In a team with one
    vendor only when it ran on a model of its persona's own (*own_model*), which
    the account may not have: whatever else ends a drive there ends them all.
    Never raises."""
    try:
        if not own_model and (not vendors.may_name_one(team_dir)
                              or not vendors.others(team_dir)):
            return
        paths = JournalPaths(root=team_dir / "journal")
        try:
            with report_lock(paths):  # drives may end together
                _note(paths, task, now)
        except JournalPathError as exc:
            log.warning("next drive: noting %s without the lock: %s", task,
                        exc)
            _note(paths, task, now)
        log.warning("next drive: the drive of %s ended before it claimed the "
                    "task; the timer tries it again in an hour", task)
    except Exception as exc:
        log.warning("next drive: how the drive of %s ended is not noted: %r",
                    task, exc)


def _note(paths: JournalPaths, task: str, now: float) -> None:
    before = _read(paths, FAILED_FILE)
    _write(paths, FAILED_FILE, {
        **{t: before[t] for t in failed_starts(paths, now)}, task: now})
