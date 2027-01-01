"""What stops one vendor alone, in a team with more than one (ADR 0019,
section 10, point 6): who hears of it, and what the board says.

``journal due`` goes on while one vendor's tasks can start, so its failure
does not tell the Operator of another vendor's trouble. After each check of
the drive timer, :func:`after_check` looks at each vendor that has work, keeps
what stops it in one file of the journal (:data:`FILE`), and tells the
Operator:

- what only a person can put right: at once for the team's own vendor, and
  for a teammate's once it has held a task for :data:`TROUBLE_S`;
- a plan that is used up, once it has held a teammate's task for
  :data:`PLAN_S` (the log channel hears of the pause itself at once,
  :func:`tigerharness.usage_guard.tell`). Not one used only to the team's
  daily share: that wait is planned.

Each once, and again only after that vendor worked in between: a session has
claimed one of its tasks since (:func:`_worked`). The record is by vendor and
by kind of trouble, so none hides behind another.

``journal list`` and ``sweep`` give the reason by task from the same file
(:func:`by_task`): the last check's, in the fixed words of :data:`WORDS`. A
drive can write the file, and a session reads what they print.

A team with one vendor has no such file, and nothing here does anything.
"""
from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import next_drive, usage_guard, vendors
from .journal import cost, deps, due
from .journal.models import State, Status
from .journal.paths import JournalPaths
from .journal.sweep import SweepResult, sweep

if TYPE_CHECKING:
    from .vendors.answers import Adapter

log = logging.getLogger("tigerharness.vendor_waits")

FILE = ".vendor-waits.json"
#: How long a teammate's vendor holds a task before the Operator hears of it:
#: for what a person must put right, and for a plan that is used up.
TROUBLE_S = 3600.0
PLAN_S = 86_400.0
#: How long the board repeats what a check found: with no newer check (no
#: timer, say) nobody knows.
SHOWN_S = 3600.0
#: The vendor's name in the file for the tasks that no tool can take.
NOBODY = "none"

#: What the board says, by the kinds of :mod:`tigerharness.journal.due`.
WORDS = {
    due.NO_TOOL: "no tool can take it: see the `vendor:` lines in "
                 "configs/personas.yaml",
    due.NO_PROGRAM: "its tool's program was not found",
    due.UNTESTED: "this version of its tool has not passed the vendor test",
    due.UNNAMED: "the drive timer may not start its tool before a person "
                 "runs `tigerharness init --refresh`",
    due.UNGUARDED: "the hard-limits guard would not be in force in its tool",
    due.BILLING: "its tool is signed out, or its plan might not pay",
    due.REFUSED: "a drive's claim was refused, since its plan might not pay",
    due.GUARD: "a drive's claim was refused, since nothing showed the guard",
    due.JOBS: "the cap on its tool's jobs a day cannot be read",
    due.BROKEN: "whether its tool can work could not be told",
    due.PLAN: "its tool's plan is used to the team's line, or its jobs of "
              "the day are",
    due.SHARE: "its tool's plan is used to the team's daily share",
    due.LOGIN: "another job has its tool's login",
}

#: By vendor, by kind: ``since`` when it holds a task, when the Operator was
#: ``told`` (0: not yet), and whether the last check found it (``now``).
Record = dict[str, dict[str, dict[str, Any]]]


def _load(paths: JournalPaths) -> tuple[float, Record]:
    """When the file was written, and what it holds; nothing for a file that
    is not there or not as written here: a drive can write it."""
    try:
        data = usage_guard._json_object(usage_guard._read_small(
            paths.root / FILE, usage_guard.STATE_FILE_MAX))
        return float(data["at"]), {
            str(name): {kind: {"since": float(e["since"]),
                               "told": float(e["told"]),
                               "now": e["now"] is True}
                        for kind, e in kinds.items() if kind in WORDS}
            for name, kinds in data["vendors"].items()}
    except FileNotFoundError:
        pass
    except (OSError, usage_guard.LineError, ValueError, KeyError, TypeError,
            AttributeError, OverflowError) as exc:
        log.warning("vendor waits: %s cannot be used, so what it held is "
                    "forgotten: %s", paths.root / FILE, type(exc).__name__)
    return 0.0, {}


def _save(paths: JournalPaths, record: Record, now: float) -> None:
    text = json.dumps({"at": now, "vendors": {
        name: kinds for name, kinds in record.items() if kinds}}) + "\n"
    folder = usage_guard._journal_folder(paths)
    try:
        usage_guard._replace_in(folder, FILE, text)
    finally:
        os.close(folder)


def _forget(paths: JournalPaths) -> None:
    try:
        (paths.root / FILE).unlink()
    except FileNotFoundError:
        return
    except OSError as exc:
        log.warning("vendor waits: cannot delete %s: %s", paths.root / FILE,
                    exc)


# ------------------------------------------------------------- whether it worked


def _tool(name: str, tool: "Adapter | vendors.NoTool | None", own: str) -> bool:
    """Whether *tool*, what a sweep says of a task, is the vendor *name*."""
    if tool is None:
        return name == own
    return name == (NOBODY if isinstance(tool, vendors.NoTool) else tool.name)


def _worked(kinds: dict[str, dict[str, Any]], folders: Iterable[Path],
            ) -> dict[str, dict[str, Any]]:
    """*kinds* without those told of before a session claimed a task in one
    of *folders*: it worked since, so a new trouble is news."""
    claims = [0.0]
    for folder in folders:
        try:
            claims += [c["from"] for c in cost._claims(folder)]
        except (OSError, usage_guard.LineError, ValueError) as exc:
            log.info("vendor waits: no claims to read in %s: %s", folder,
                     type(exc).__name__)
    last = max(claims)
    return {kind: e for kind, e in kinds.items()
            if not e["told"] or e["told"] >= last}


def drive_ended(team_dir: Path, task: str, now: float) -> None:
    """After a drive of *task*: its vendor may have worked. A check in ten
    minutes no longer sees a short one's. Never raises."""
    try:
        if vendors.may_name_one(team_dir):
            _drive_ended(JournalPaths(root=team_dir / "journal"), task, now)
    except Exception as exc:
        log.warning("vendor waits: after the drive of %s: %r", task, exc)


def _drive_ended(paths: JournalPaths, task: str, now: float) -> None:
    at, record = _load(paths)
    where, status = deps._where(paths, task), deps.load(paths, task)
    if not record or where is None or status is None:
        return
    tool = vendors.of_persona(paths.root.parent, status.persona)
    name = NOBODY if isinstance(tool, vendors.NoTool) else tool.name
    before = record.get(name, {})
    after = _worked(before, [where.parent])
    if after != before:
        _save(paths, {**record, name: after}, at)


# ------------------------------------------------------------- after a check


def after_check(team_dir: Path, now: float,
                post: Callable[[str], bool],
                post_own: Callable[[str, str], bool]) -> None:
    """After a check of *team_dir*'s drive timer. *post* sends the Operator a
    note of a teammate's vendor; *post_own* one of the team's own, by the key
    a failed gate would give it, so that neither is told what the other told.
    Each says whether it went out now; one that did not is tried again at the
    next check, so one held back by its key goes out once the day is over."""
    paths = JournalPaths(root=team_dir / "journal")
    if not vendors.may_name_one(team_dir):
        next_drive.forget(paths, now)
        return _forget(paths)
    found = sweep(paths, read_only=True)
    at, record = _load(paths)
    if not found.tools:
        # Nobody waits for another vendor: a failed gate tells of the team's
        # own. What was told stays told.
        kept = {name: {k: {**e, "now": False} for k, e in kinds.items()
                       if e["told"]} for name, kinds in record.items()}
        if kept != record:
            _save(paths, kept, now)
        next_drive.forget(paths, now)
        return
    check = due.check(paths, team_dir, now=now)
    try:
        next_drive.after_check(team_dir, paths, found, check, now)
    except Exception as exc:  # no word: the workers keep no place
        log.warning("vendor waits: what starts next is not written: %r", exc)
    if check.by_vendor is None:
        return  # the journal or the board: a failed gate tells of it
    own = usage_guard.vendor_of(paths)
    looked = {v.name or NOBODY: v for v in check.by_vendor}
    new: Record = {}
    for name in sorted({*record, *looked}):
        kinds = _worked(record.get(name, {}), [
            paths.task_dir(s.id) for s in found.in_progress_busy
            if _tool(name, found.tools.get(s.id), own)])
        new[name] = _step(kinds, looked.get(name), now,
                          _queued(found, name, own))
    tell: list[tuple[due.VendorDue, list[str]]] = []
    for name, v in looked.items():
        kinds = _to_tell(new[name], v, now)
        if kinds:
            tell.append((v, kinds))
    # Saved first: a file that cannot be written would tell at every check.
    # The team's own is told all the same; its key keeps it to once a day.
    try:
        _save(paths, new, now)
        saved = True
    except OSError as exc:
        saved = False
        log.warning("vendor waits: %s cannot be saved, so only trouble of "
                    "the team's own vendor is told: %s", paths.root / FILE, exc)
    for v, kinds in tell:
        text = _note(team_dir.name, v, kinds)
        if (post_own(_key(kinds[0]), text) if v.own
                else saved and post(text)):
            for kind in kinds:
                new[v.name or NOBODY][kind]["told"] = now
            log.info("vendor waits: the Operator was told of %s: %s",
                     v.title, ", ".join(kinds))
            if saved:
                _save(paths, new, now)


def _queued(found: SweepResult, name: str, own: str) -> bool:
    """Whether a task waits to be started by *name*, though perhaps not now:
    the board is full."""
    return any(_tool(name, found.tools.get(s.id), own)
               for s in found.pending + found.resumable())


def _step(kinds: dict[str, dict[str, Any]], v: due.VendorDue | None,
          now: float, queued: bool) -> dict[str, dict[str, Any]]:
    """What a vendor's record is after this check, which found *v* (None: it
    did not look, since no task of its could start whatever its state)."""
    if v is None and queued:
        return kinds
    is_now = v.kinds() if v else []
    # Told, it stays: only work in between makes it news.
    # A plan nobody asked this time may be used up still.
    unasked = {due.PLAN} if v and not v.plan_asked else set()
    kept = {k: {**e, "now": k in is_now} for k, e in kinds.items()
            if k in is_now or e["told"] or k in unasked}
    for k in is_now:
        kept.setdefault(k, {"since": now, "told": 0.0, "now": True})
    return kept


def _to_tell(kinds: dict[str, dict[str, Any]], v: due.VendorDue,
             now: float) -> list[str]:
    def after(kind: str) -> float | None:
        if kind in v.troubles:
            return 0.0 if v.own else TROUBLE_S
        return PLAN_S if kind == due.PLAN and not v.own else None

    return [k for k in v.kinds() if (wait := after(k)) is not None
            and not kinds[k]["told"] and now - kinds[k]["since"] >= wait]


def _key(kind: str) -> str:
    """The key a failed gate gives the same trouble of the team's own
    (:func:`tigerharness.drive_timer._gate_failure`), but for a refused
    claim: under the same key it would hide a login that ends that day."""
    return {due.GUARD: "gate:guard", due.JOBS: "gate:usage",
            due.REFUSED: "gate:refused",
            due.BROKEN: "gate:vendor"}.get(kind, "gate:billing")


def _note(team: str, v: due.VendorDue, kinds: list[str]) -> str:
    """Which teammate waits, for what, and what to do."""
    from .drive_feed import _safe

    who = " and ".join(_safe(p, 40) for p in v.personas if p) or "a teammate"
    if v.own:
        return (f"{team}: no work starts on {v.title}, the team's own tool. "
                f"{_said(v, kinds)}")
    if kinds == [due.PLAN]:
        return (f"{team}: the work of {who} has waited a day for {v.title}: "
                f"{v.paused}. It goes on by itself once the plan allows it. "
                f"To have the team's own tool do it, take the `vendor:` line "
                f"of {who} out of configs/personas.yaml.")
    for_whom = f" for {v.title}" if v.name else ""
    return f"{team}: the work of {who} waits{for_whom}. {_said(v, kinds)}"


def _said(v: due.VendorDue, kinds: list[str]) -> str:
    said = " ".join(v.troubles[k].rstrip(".") + "." for k in kinds)
    return said[:1].upper() + said[1:]


# ------------------------------------------------------------- the board


def by_task(paths: JournalPaths, tasks: Iterable[Status],
            tools: "dict[str, Adapter | vendors.NoTool]",
            now: float | None = None) -> dict[str, str]:
    """Why those of *tasks* that no session is on do not start, by task id,
    as the last check found it; *tools* as a sweep says. Empty for a team
    with one vendor, or with no check in the last hour."""
    if not tools:
        return {}
    now = time.time() if now is None else now
    at, record = _load(paths)
    if not 0 <= now - at < SHOWN_S:
        return {}
    own, out = usage_guard.vendor_of(paths), {}
    for s in tasks:
        if s.state is not State.PENDING and not (
                s.state is State.IN_PROGRESS and s.session_ref is None):
            continue
        said = [WORDS[kind] for name, kinds in record.items()
                if _tool(name, tools.get(s.id), own)
                for kind, e in kinds.items() if e["now"]]
        if said:
            out[s.id] = "; ".join(said)
    return out
