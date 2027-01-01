"""Should a drive start? The drive timer's gate (ADR 0014).

``tigerharness journal due`` runs as the drive unit's ``ExecCondition``,
and ``drive-timer report`` re-runs the same check in-process to say why a
gate failed. Both go through :func:`check`.

Exit codes, chosen with the unit's gate wrapper in mind
(:data:`tigerharness.drive_timer.GATE_SCRIPT`):

- ``0`` (:data:`DUE_YES`): a drive would claim a task now;
- ``10`` (:data:`DUE_NO`): it would not: nothing is due, or work is due
  but every drive slot on this computer is in use
  (:mod:`tigerharness.drive_slots`), or the Claude plan's 5-hour or
  weekly limit is used to the team's line for it or past it
  (:mod:`tigerharness.usage_guard`), or it is outside the team's work
  hours (:mod:`tigerharness.work_hours`); the drive starts at a later check.
  The wrapper turns exactly this code into a quiet skip;
- ``255`` (:data:`DUE_REFUSED`): something needs a person. The wrapper
  turns this, and *every other* code, into a failed unit, so a crash, a
  usage error or a missing binary is never a quiet skip either. The
  reasons, each named in :meth:`DueCheck.problems`:

  - the journal cannot be read;
  - a task entry cannot be read or is invalid (its ``status.json`` does
    not parse, or names another task than its folder). A drive cannot
    tell what such a task holds, so the queue is not trusted until it is
    fixed;
  - there is work, but a session here would not run on the subscription
    (or that could not be checked);
  - there is work, and a drive inside the timer refused its claim for
    billing less than :data:`REFUSAL_TTL_S` ago (:func:`record_refusal`).
    ``due`` runs as systemd's ``ExecCondition`` and cannot see what the
    session sees (the ``env`` block of a settings file Claude Code loads),
    so without the marker every run would start a session, be refused at
    the claim, and end "successfully" in silence. The marker is ignored
    once it is a day old, so a fixed setup recovers by itself;
  - there is work, but the drive limit file or the drive slots cannot be
    used (:class:`tigerharness.drive_slots.SlotError`): a typo in the
    limit must stop drives loudly, not pick a number;
  - there is work, but a usage line cannot be used: the team's own
    (``journal/usage-lines.json``), its daily share
    (``journal/daily-share.json``) or the computer's
    (:class:`tigerharness.usage_guard.LineError`), for the same reason;
  - the board setting (``journal/board.json``) cannot be used
    (:class:`tigerharness.journal.board.BoardError`), likewise;
  - pending work is held back by a busy task whose last write is more
    than :data:`STALE_AFTER_S` old: the busy tasks fill the team's
    setting, or a waiting task's ``after`` names it. Its holder still runs
    (or cannot be checked), so nothing takes it over; a long-lived process
    (the VS Code extension's ``claude`` lives for days) that dropped the
    task without releasing it would otherwise stall the queue in silence.
    The Operator runs ``journal release --force`` once they know it is
    abandoned;
  - a task waits (``after``) for one that was aborted, or is missing or
    unreadable, so it never starts by itself. Only when nothing is
    actionable or pending: a queue that moves goes on undisturbed.

**A team with more than one vendor** (``vendor:`` on a persona, ADR 0019,
section 10) is asked by vendor (:class:`VendorDue`): each one's tasks are a
queue of their own, and who pays, a refused claim, the plan's lines and, for a
teammate's, whether its program is here, tested and guarded, hold back that
vendor's tasks alone (first of all whether the timer's unit names that vendor:
:func:`tigerharness.drive_timer.may_start`). ``0`` when one vendor's can start; ``10`` when all only
wait; ``255`` when none can and one needs a person. The journal, the board,
the lines, the work hours and the drive slots are everybody's, as above. What
stops one vendor alone is told by :mod:`tigerharness.vendor_waits`.

"Would claim" mirrors the ``drive-journal`` skill (step 2) exactly, which is
:meth:`SweepResult.actionable` with the team's setting
(:mod:`tigerharness.journal.board`): an idle or crashed task is resumed
even while other tasks are busy; a pending task waits while the team's busy
tasks (held by a claiming process that still runs, or that cannot be
checked: see :mod:`tigerharness.journal.owner`) have reached its setting,
and a waiting task (its ``after`` tasks not done) is not pending; blocked,
needs-input, retired (``kind=workflow``) and at-the-claim-cap tasks never
count, not even as busy. Nothing else is work: the deferred inbox and
recurring schedules are gone (ADR 0014), so a leftover ``deferred/`` or
``schedule/`` folder is not read.

Read-only by contract: the sweep runs with ``read_only=True`` and nothing
is created, moved or touched. The drive slots are only looked at
(:func:`tigerharness.drive_slots.peek`). A new reading of the plan usage is
kept, outside the journal (:func:`tigerharness.usage_guard.read`).
One thing in the journal may change: a usage pause that no longer holds is
ended in its file (:func:`tigerharness.usage_guard.why_paused`).
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from tigerharness import (
    drive_slots, one_login, usage_guard, vendors, work_hours,
)
from tigerharness._logging import ALSO_PRINTED
from tigerharness.journal import board, deps
from tigerharness.journal.models import Status, _utcnow_iso
from tigerharness.journal.paths import JournalPaths
from tigerharness.journal.scaffold import _write_atomic
from tigerharness.journal.sweep import SweepResult, age_seconds, age_text, sweep
from tigerharness.vendors.answers import Adapter
from tigerharness.vendors.billing import BillingCheck

log = logging.getLogger("tigerharness.journal.due")

DUE_YES = 0
DUE_NO = 10
DUE_REFUSED = 255

#: A busy task holding back pending work is reported once its last write
#: is this old. A drive under the timer is capped at four hours, so only a
#: session someone started by hand gets here.
STALE_AFTER_S = 6 * 3600

#: Written in the journal by a claim the billing guard refused inside the
#: drive timer; read by :func:`check`. The name is the one of the team's own
#: vendor: a teammate's on another has a mark of its own
#: (:func:`tigerharness.usage_guard.file_of`), which holds back that
#: vendor's drives alone.
REFUSAL_MARKER = ".billing-refused"
#: How long the marker stops drives.
REFUSAL_TTL_S = 24 * 3600


#: Why a claim was refused, when the marker does not say otherwise, and the
#: other reason: a session the guard was not seen in.
NOT_THE_PLAN = "the session would not run on the subscription"
NO_GUARD = "nothing showed that the hard-limits guard looks at its calls"


def record_refusal(paths: JournalPaths, found: BillingCheck,
                   unit: str, why: str = NOT_THE_PLAN,
                   vendor: str | None = None) -> None:
    """Leave the marker :func:`check` reads, *vendor*'s (None: the team's
    own, as in :mod:`tigerharness.usage_guard`): when the claim was refused,
    inside which unit, *why* (one of the two above), and the names of what
    was *found* (never a value: :meth:`BillingCheck.items` holds places and
    names only). Best effort:
    a marker that cannot be written must not hide the refusal itself, and
    a journal that does not exist is not created for it."""
    marker = paths.root / usage_guard.file_of(REFUSAL_MARKER, vendor)
    if not paths.root.is_dir():
        log.warning("due: no journal at %s; the refusal is not recorded",
                    paths.root)
        return
    body = json.dumps({"refused_at": _utcnow_iso(), "unit": unit,
                       "reasons": found.items(),
                       **({"guard": True} if why == NO_GUARD else {}),
                       **({} if vendor else usage_guard.named(paths))},
                      indent=2) + "\n"
    try:
        _write_atomic(marker, body)
    except OSError as exc:
        log.warning("due: could not write %s: %s", marker, exc)
        return
    # The claim that records it prints the refusal, marker named.
    log.warning("due: %s refusal recorded in %s",
                "guard" if why == NO_GUARD else "billing", marker,
                extra=ALSO_PRINTED)


class Refusal(NamedTuple):
    age: str
    reasons: list[str]
    why: str = NOT_THE_PLAN


def read_refusal(paths: JournalPaths, now: float,
                 vendor: str | None = None) -> Refusal | None:
    """The age, reasons and why of *vendor*'s marker (None: the team's own)
    younger than :data:`REFUSAL_TTL_S`,
    or None. Its age is the file's own mtime, so a marker whose content
    cannot be read still counts (its reasons then say so)."""
    marker = paths.root / usage_guard.file_of(REFUSAL_MARKER, vendor)
    try:
        age = now - marker.stat().st_mtime
    except OSError:
        return None
    if age >= REFUSAL_TTL_S:
        return None
    why = NOT_THE_PLAN
    try:
        said = json.loads(marker.read_text(encoding="utf-8"))
        reasons = [str(r) for r in said["reasons"]]
        why = NO_GUARD if said.get("guard") is True else why
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        reasons = [f"{marker} cannot be read"]
    minutes = max(int(age // 60), 0)
    return Refusal(f"{minutes // 60}h{minutes % 60:02d}m", reasons, why)


def _refused_words(refused: Refusal, marker: str) -> str:
    return (f"a drive inside the timer refused its "
            f"claim {refused.age} ago because {refused.why} "
            f"({'; '.join(refused.reasons)}). Fix that, then delete "
            f"journal/{marker}; it is ignored a day after the "
            f"refusal")


#: What stops a vendor's tasks until a person does something, by the names
#: that :mod:`tigerharness.vendor_waits` keeps.
NO_TOOL, NO_PROGRAM, UNTESTED, UNGUARDED, UNNAMED = (
    "no-tool", "no-program", "untested", "unguarded", "unnamed")
BILLING, REFUSED, GUARD, JOBS, BROKEN = (
    "billing", "refused", "guard", "jobs", "broken")
#: What it only waits for: the plan, the team's daily share of it (planned,
#: so nobody is told), or a login.
PLAN, SHARE, LOGIN = "plan", "share", "login"


@dataclass
class VendorDue:
    """The tasks of one vendor that a drive would take now, in a team with
    more than one, and what stops them. For the tasks that no tool can take
    *name* is "" and *title* "no tool"."""

    name: str
    title: str
    #: Whether it is the team's own vendor.
    own: bool
    tasks: list[str]
    #: Whose tasks these are, each once.
    personas: list[str]
    #: By the names above, what a person must put right, in sentences.
    troubles: dict[str, str] = field(default_factory=dict)
    #: Why they only wait, and for which of those; "" when they do not.
    paused: str = ""
    waits_for: str = ""
    #: Whether its plan was asked: not outside the work hours, nor when
    #: something else stops it already.
    plan_asked: bool = False
    billing: BillingCheck = field(default_factory=BillingCheck)

    @property
    def free(self) -> bool:
        return not self.troubles and not self.paused

    def kinds(self) -> list[str]:
        return [*self.troubles, *filter(None, [self.waits_for])]

    def why(self) -> str:
        """What stops them, for a sentence; "" when nothing does."""
        return self.paused or " ".join(
            each.rstrip(".") + "." for each in self.troubles.values())


@dataclass
class DueCheck:
    """What :func:`check` found."""

    code: int
    actionable: list[str] = field(default_factory=list)
    busy: list[str] = field(default_factory=list)
    #: (task id, error) for each task entry that could not be read or is
    #: invalid.
    malformed: list[tuple[str, str]] = field(default_factory=list)
    #: (task id, age) for each busy task over :data:`STALE_AFTER_S` that
    #: holds back pending work.
    stale: list[tuple[str, str]] = field(default_factory=list)
    #: (task id, what it waits for) for each waiting task that never starts
    #: by itself (:func:`tigerharness.journal.deps.never`), looked at when
    #: nothing is actionable or pending.
    stuck: list[tuple[str, str]] = field(default_factory=list)
    summary: str = ""
    billing: BillingCheck = field(default_factory=BillingCheck)
    #: A recent claim refused inside the timer, for billing or the guard
    #: (:func:`read_refusal`); checked only when there is work.
    refused: Refusal | None = None
    #: Why the journal could not be read; None when it could.
    error: str | None = None
    #: The drive slots, looked at only when a drive would otherwise start
    #: (work is due, and nothing above refuses).
    slots: drive_slots.Pool | None = None
    #: Why the drive limit or the slots cannot be used; None when they can.
    slot_error: str | None = None
    #: Why drives pause, looked at when the slots are: it is outside the
    #: team's work hours, or the Claude plan is used past one of its lines
    #: (:func:`tigerharness.usage_guard.why_paused`), or another job has a
    #: login that takes one at a time. "" when they do not.
    paused: str = ""
    #: Why a usage line, or the work hours, cannot be used; None when they can.
    usage_error: str | None = None
    #: The team's setting: how many tasks it works on at once.
    parallel: int = board.DEFAULT_PARALLEL
    #: How many pending tasks wait because the busy ones fill the setting.
    held: int = 0
    #: Why the board setting cannot be used; None when it can.
    board_error: str | None = None
    #: In a team with more than one vendor, each that has a task to start,
    #: the team's own first (its :attr:`billing` and :attr:`refused` are
    #: above too), and last what no tool can take. None in a team with one.
    by_vendor: list[VendorDue] | None = None
    #: There: those of :attr:`actionable` that nothing holds back but,
    #: perhaps, a drive slot.
    startable: list[str] = field(default_factory=list)

    @property
    def waiting_for_slot(self) -> bool:
        """Work is due, and only waits for a drive slot on this computer:
        every one is in use."""
        return (self.slots is not None and not self.slots.free
                and not self.paused)

    def nothing_due(self) -> str:
        """For a check that found no task to start: why, and what the
        journal holds."""
        why = ""
        if self.held:
            why = (f": {len(self.busy)} busy, and the team works on "
                   f"{self.parallel} at once, so {self.held} pending must wait")
        return f"nothing due{why}. {self.summary}"

    def vendors_problems(self) -> list[str]:
        """Of :meth:`problems`, those of one vendor each: when none that has
        work can start."""
        found = self.by_vendor or []
        if any(v.free for v in found):
            return []
        return [f"{', '.join(v.tasks)} cannot start ({v.title}): {v.why()}"
                for v in found if v.troubles]

    def problems(self) -> list[str]:
        """One sentence per reason this check is :data:`DUE_REFUSED`, for
        ``journal due`` and the drive timer's note. Names only, never a
        key's value."""
        return self.shared_problems() + self.vendors_problems()

    def shared_problems(self) -> list[str]:
        """:meth:`problems` without :meth:`vendors_problems`: all there are
        in a team with one vendor."""
        by_vendor = self.by_vendor is not None
        if self.error:
            return [f"cannot read the journal: {self.error}"]
        if self.board_error:
            return [f"no drive starts: {self.board_error.rstrip('.')}"]
        out = [f"task {tid} cannot be read or is invalid: {error}. Fix or "
               f"remove it; no drive starts until then"
               for tid, error in self.malformed]
        if self.billing and not by_vendor:
            out.append("work is waiting, but no drive starts. "
                       + self.billing.describe())
        if self.refused and not by_vendor:
            out.append("work is waiting, but "
                       + _refused_words(self.refused, REFUSAL_MARKER))
        if self.slot_error:
            out.append(f"work is waiting, but no drive starts: "
                       f"{self.slot_error.rstrip('.')}")
        if self.usage_error:
            out.append(f"work is waiting, but no drive starts: "
                       f"{self.usage_error.rstrip('.')}")
        for tid, age in self.stale:
            out.append(
                f"task {tid} is busy and has not been written for {age}, and "
                f"pending work waits for it. If its session is gone or "
                f"has moved on, run `tigerharness journal release {tid} "
                f"--force`; nothing takes it over automatically")
        for tid, waits in self.stuck:
            out.append(
                f"task {tid} waits for {waits}, so it never starts by "
                f"itself. `tigerharness journal after {tid} --clear` lifts "
                f"the wait; `tigerharness journal abort {tid}` closes it")
        return out


def check(paths: JournalPaths, cwd: Path, *,
          now: float | None = None,
          caller_says_why: bool = False) -> DueCheck:
    """Classify the journal at *paths* for a drive started in *cwd*.

    Never raises: any failure to read the journal is a :data:`DUE_REFUSED`
    answer with :attr:`DueCheck.error` set. Billing is checked (against
    *cwd*, where the drive's session will look for settings) only when
    there is work, so an idle queue never fails on it. *now* (epoch
    seconds) is for tests. A caller that prints the error itself passes
    *caller_says_why*, so that the console shows it once
    (:data:`tigerharness._logging.ALSO_PRINTED`).
    """
    said = ALSO_PRINTED if caller_says_why else None
    try:
        if paths.root.exists() and not paths.root.is_dir():
            raise NotADirectoryError(f"{paths.root} is not a directory")
        result = sweep(paths, read_only=True)
    except Exception as exc:  # every failure must be 255, never a skip
        log.warning("due: cannot read the journal at %s: %s", paths.root, exc,
                    extra=said)
        return DueCheck(code=DUE_REFUSED,
                        error=f"{type(exc).__name__}: {exc}")
    try:
        parallel = board.read_parallel(paths)[0]
    except board.BoardError as exc:
        log.warning("due: %s", exc, extra=said)
        return DueCheck(code=DUE_REFUSED, summary=result.to_summary(),
                        board_error=str(exc))
    now = time.time() if now is None else now
    if result.tools:
        return _check_by_vendor(paths, result, parallel, cwd, now)
    actionable = [s.id for s in result.actionable(parallel)]
    stale = [] if actionable else _stale(result, now)
    stuck = [] if actionable or result.pending else _stuck(result)
    billing, login_busy = (
        _billing(vendors.adapter(usage_guard.vendor_of(paths)), cwd)
        if actionable else (BillingCheck(), ""))
    refused = read_refusal(paths, now) if actionable else None
    malformed = [(m.task_id, m.error) for m in result.malformed]
    slots: drive_slots.Pool | None = None
    slot_error: str | None = None
    paused = ""
    usage_error: str | None = None
    if malformed or billing or refused or stale or stuck:
        code = DUE_REFUSED
    elif not actionable:
        code = DUE_NO
    else:
        try:
            paused = login_busy or usage_guard.why_paused(paths, now)
            slots = drive_slots.peek()
        except usage_guard.LineError as exc:
            usage_error = str(exc)
            code = DUE_REFUSED
        except drive_slots.SlotError as exc:
            slot_error = str(exc)
            code = DUE_REFUSED
        else:
            code = DUE_YES if slots.free and not paused else DUE_NO
            if paused:
                log.info("due: work is due, but %s", paused)
            elif not slots.free:
                log.info("due: work is due, but every drive slot is in use "
                         "(%s)", slots.describe())
    log.info("due: exit %d (%d actionable, %d malformed, %d stale, %d stuck)",
             code, len(actionable), len(malformed), len(stale), len(stuck))
    return DueCheck(
        code=code,
        actionable=actionable,
        busy=[s.id for s in result.in_progress_busy],
        malformed=malformed,
        stale=stale,
        stuck=stuck,
        summary=result.to_summary(),
        billing=billing,
        refused=refused,
        slots=slots,
        slot_error=slot_error,
        paused=paused,
        usage_error=usage_error,
        parallel=parallel,
        held=0 if actionable else len(result.pending),
    )


def _check_by_vendor(paths: JournalPaths, result: SweepResult, parallel: int,
                     cwd: Path, now: float) -> DueCheck:
    """:func:`check` for a team with more than one vendor."""
    own = usage_guard.vendor_of(paths)
    names = [own, *sorted({t.name for t in result.tools.values()
                           if not isinstance(t, vendors.NoTool)})]
    from tigerharness.journal.limit import as_claimed

    usage_error = slot_error = None
    closed = ""
    try:
        usage_guard.read_lines(paths)
        closed = (work_hours.closed(paths, now) or ("",))[0]
    except usage_guard.LineError as exc:
        usage_error = str(exc)
    found = []
    counted = as_claimed(result)
    for name in names:
        tasks = counted.of_vendor(name).actionable(parallel)
        if tasks:
            found.append(look(paths, name, tasks, cwd, now,
                              plan=not (closed or usage_error)))
    nobodys = counted.of_nobody().actionable(parallel)
    if nobodys:
        whys = dict.fromkeys(tool.why for s in nobodys if isinstance(
            tool := result.tools[s.id], vendors.NoTool))
        found.append(VendorDue("", "no tool", False, [s.id for s in nobodys],
                               _personas(nobodys),
                               {NO_TOOL: ". ".join(whys)}))
    can = {tid for v in found if v.name for tid in v.tasks}
    free = {tid for v in found if v.free for tid in v.tasks}
    in_order = [s.id for s in result.resumable() + result.startable()]
    malformed = [(m.task_id, m.error) for m in result.malformed]
    stale = [] if found else _stale(result, now)
    stuck = [] if found or result.pending else _stuck(result)
    if not found:
        usage_error = None  # as with one vendor: nobody waits for it
    slots = None
    paused = ""
    if malformed or stale or stuck or usage_error:
        code = DUE_REFUSED
    elif not found:
        code = DUE_NO
    elif not free and any(v.troubles for v in found):
        code = DUE_REFUSED
    else:
        paused = closed or ("" if free else "; ".join(
            dict.fromkeys(v.paused for v in found)))
        try:
            slots = drive_slots.peek()
        except drive_slots.SlotError as exc:
            slot_error = str(exc)
            code = DUE_REFUSED
        else:
            code = DUE_YES if slots.free and not paused else DUE_NO
    for v in found:
        if not v.free:
            log.info("due: %s cannot start now (%s): %s", ", ".join(v.tasks),
                     v.title, v.why())
    log.info("due: exit %d by vendor (%d actionable, %d of them startable, "
             "%d malformed, %d stale, %d stuck)", code, len(can), len(free),
             len(malformed), len(stale), len(stuck))
    mine = next((v for v in found if v.own), None)
    return DueCheck(
        code=code,
        actionable=[tid for tid in in_order if tid in can],
        busy=[s.id for s in result.in_progress_busy],
        malformed=malformed, stale=stale, stuck=stuck,
        summary=result.to_summary(),
        billing=mine.billing if mine else BillingCheck(),
        refused=read_refusal(paths, now) if mine else None,
        slots=slots, slot_error=slot_error, paused=paused,
        usage_error=usage_error, parallel=parallel,
        held=0 if found else len(result.pending),
        by_vendor=found,
        startable=[] if closed or usage_error else [
            tid for tid in in_order if tid in free],
    )


def _personas(tasks: list[Status]) -> list[str]:
    return list(dict.fromkeys(s.persona or "" for s in tasks))


def look(paths: JournalPaths, name: str, tasks: list[Status], cwd: Path,
         now: float, *, plan: bool = True) -> VendorDue:
    """What stops *tasks*, all of the vendor *name*, now. Its plan only when
    *plan*. For another vendor than the team's own also what a drive's start
    would refuse: for the team's own that is told when it does, as in a team
    with one vendor. Never raises: an adapter that fails is a trouble of its
    vendor, and stops no other."""
    adapter = vendors.adapter(name)
    own = usage_guard.vendor_of(paths) == name
    found = VendorDue(name, adapter.title, own, [s.id for s in tasks],
                      _personas(tasks))
    try:
        _look(paths, adapter, found, cwd, now, plan)
    except Exception as exc:
        log.warning("due: cannot tell whether %s can work: %r", name, exc)
        found.troubles[BROKEN] = (
            f"whether {adapter.title} can work could not be told "
            f"({type(exc).__name__}); the journal's log has more")
    return found


def _look(paths: JournalPaths, adapter: Adapter, found: VendorDue, cwd: Path,
          now: float, plan: bool) -> None:
    other = None if found.own else adapter.name
    cli = vendors.VENDOR_CLIS[adapter.name]
    if other:
        from tigerharness import drive_timer  # which loads this module

        # First: until a person said so, not even its program is started.
        if not drive_timer.may_start(paths.root.parent, adapter.name):
            found.troubles[UNNAMED] = (
                f"the drive timer may not start {adapter.title} yet. If you "
                f"gave these tasks' teammate that `vendor:` in "
                f"configs/personas.yaml, run `tigerharness init --refresh` in "
                f"the team's folder; if you did not, take the line out")
            return
    if other and adapter.find() is None:
        found.troubles[NO_PROGRAM] = (
            f"its program, `{cli}`, was not found. Install it, and sign in "
            f"to it once")
        return
    if other and adapter.ready is not None:
        for each in adapter.ready(paths.root.parent, []):
            before = found.troubles.get(UNGUARDED)
            found.troubles[UNGUARDED] = (f"{before} " if before else "") + (
                f"{each.what}. To put it right: {each.fix}.")
    if other and adapter.guard_seen is not None:
        from tigerharness import vendor_trial  # a team with one needs none

        untested = vendor_trial.refusal(adapter)
        if untested:
            found.troubles[UNTESTED] = untested
    found.billing, busy = _billing(adapter, cwd)
    if found.billing:
        found.troubles[BILLING] = (
            f"{found.billing.describe()} Start `{cli}` and sign in with the "
            f"plan's account, with no API key set")
    refused = read_refusal(paths, now, other)
    if refused:
        found.troubles[GUARD if refused.why == NO_GUARD else REFUSED] = (
            _refused_words(refused, usage_guard.file_of(REFUSAL_MARKER,
                                                        other)))
    if found.troubles:
        return
    if busy:
        found.paused, found.waits_for = busy, LOGIN
    elif plan:
        found.plan_asked = True
        share = False
        try:
            found.paused, share = usage_guard.held_back(paths, now, other)
        except usage_guard.LineError as exc:  # the lines were read: its cap
            found.troubles[JOBS] = str(exc)
        found.waits_for = (SHARE if share else PLAN) if found.paused else ""


def _billing(adapter: Adapter, cwd: Path) -> tuple[BillingCheck, str]:
    """What *adapter* says of who pays, and "". Or, when that cannot be told
    only while another job has the login, nothing and who has it: no drive
    starts now, and nobody needs to hear of it. The drive itself asks again,
    once it has the login."""
    found = adapter.billing(cwd)
    if found.unchecked and not found.sources and not found.login:
        who = one_login.taken(adapter)
        if who:
            return BillingCheck(), (f"{adapter.title} works one job at a time "
                                    f"on one login, and {who} has it")
    return found, ""


def _stale(result: SweepResult, now: float) -> list[tuple[str, str]]:
    """``(task id, age)`` of each busy task, unwritten for more than
    :data:`STALE_AFTER_S`, that holds pending work back when nothing is
    actionable: every busy task when a pending task waits for room under
    the team's setting, and each busy task a waiting task's ``after``
    names."""
    holding = {s.id for s in result.in_progress_busy} if result.pending else set()
    for waits in result.waits.values():
        holding |= {dep for dep, _ in waits}
    out = []
    for s in result.in_progress_busy:
        age = age_seconds(s, now)
        if s.id in holding and (age is None or age > STALE_AFTER_S):
            out.append((s.id, age_text(s, now)))
    return out


def _stuck(result: SweepResult) -> list[tuple[str, str]]:
    """``(task id, what it waits for)`` of each waiting task that never
    starts by itself: at least one wait of its can never end."""
    found = ((s.id, deps.never(result.waits[s.id])) for s in result.waiting)
    return [(tid, ", ".join(never)) for tid, never in found if never]
