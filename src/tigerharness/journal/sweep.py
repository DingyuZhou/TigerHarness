"""The lazy sweep: classify ``active/`` and surface a summary.

Called by the ``drive-journal`` skill at the start of every drive, and
read-only by ``journal due`` for the drive timer. It is **non-AI** --
plain Python -- and side-effecting only in two precise ways:

1. Archive any task whose ``state`` is ``done`` (move ``active/<id>``
   to ``done/<id>``), under the task's lock, skipping one another
   command holds.
2. Surface a structured summary so the driver can decide what to pick
   up next.

It classifies each ``in_progress`` task as **idle** (detached --
``session_ref`` cleared), **busy** (attached, and the process that
claimed it is still running, or nobody can tell whether it is), or
**crashed** (attached, and that process is gone -- or the claim predates
ADR 0014 and names no process). A task of a kind this version no longer
runs (``kind=workflow``, ADR 0014) is filed as **retired** whatever its
state, short of ``done``. A pending, idle or crashed task that has had
``max_sessions`` claims is filed **at the claim cap**: the next claim
would only block it, so it is not offered to a drive. A pending task
whose ``after`` names a task that is not done yet is filed **waiting**
(:mod:`tigerharness.journal.deps`). A task the Operator stopped is filed
**paused** (:func:`is_paused`). A task whose folder holds the important
mark is listed in ``important`` (:mod:`tigerharness.journal.important`),
and goes first inside its group.
That's it. The sweep does NOT mutate ``status.json``; the
classification is advisory. The driver may then pick up a **crashed**
task as a rescue (``journal claim`` records the new owner).

Liveness is a fact about a process, not a timeout: see
:mod:`tigerharness.journal.owner`. A busy task whose owner cannot be
checked (another pid namespace, ``hidepid``) is never taken over
automatically; the Operator releases it.
"""

from __future__ import annotations

import logging

from collections.abc import Callable, Collection, Iterable
from pathlib import Path
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from tigerharness import vendors
from tigerharness._logging import ALSO_PRINTED
from tigerharness.journal import deps as _deps, important as _important
from tigerharness.journal import owner as _owner
from tigerharness.journal.lock import TaskLockTimeout, task_lock
from tigerharness.journal.models import (
    JournalModelError,
    State,
    Status,
    parse_utc,
    read_status,
)
from tigerharness.journal.paths import JournalPaths

if TYPE_CHECKING:
    from tigerharness.vendors.answers import Adapter

log = logging.getLogger("tigerharness.journal.sweep")


def in_progress_class(status: Status, *, proc_root: Path | None = None) -> str:
    """Classify an ``in_progress`` task:

    - ``"idle"``    -- detached (``session_ref`` is None): cleanly handed
      off, answered, or never claimed. Resumable **immediately**.
    - ``"busy"``    -- attached, and its owner process is alive: a live
      session holds it. Do not touch.
    - ``"unknown"`` -- attached, and whether its owner still runs cannot
      be checked from here (:attr:`owner.Liveness.UNKNOWN`). Treated as
      busy everywhere; only the Operator takes it over (``journal
      release``).
    - ``"crashed"`` -- attached, and its owner is gone, or there is no
      owner to check (a claim made before ADR 0014). Resumable (rescue).

    Raises ``JournalModelError`` on any other state (the caller gates on
    ``state``)."""
    if status.state is not State.IN_PROGRESS:
        raise JournalModelError(
            f"in_progress_class called on state={status.state.value!r}"
        )
    if status.session_ref is None:
        return "idle"
    if status.owner is None:
        return "crashed"
    return {
        _owner.Liveness.ALIVE: "busy",
        _owner.Liveness.UNKNOWN: "unknown",
        _owner.Liveness.DEAD: "crashed",
    }[_owner.is_alive(status.owner, proc_root)]


def is_paused(status: Status, *, proc_root: Path | None = None) -> bool:
    """Whether the Operator stopped this task (``journal stop``), so
    nothing may start it until ``journal resume``: it is ``paused``, or a
    stop was asked for and no session is on it any more (one that ended
    without letting go, say)."""
    if status.state is State.PAUSED:
        return True
    if status.stop_asked is None:
        return False
    if status.state is State.IN_PROGRESS:
        return in_progress_class(status, proc_root=proc_root) in (
            "idle", "crashed")
    return status.state is State.PENDING


def at_claim_cap(status: Status) -> bool:
    """True when the next claim would block the task instead of taking
    it: it has had ``max_sessions`` claims."""
    return status.sessions >= status.max_sessions


def age_seconds(status: Status, now: float) -> float | None:
    """Seconds since the task's ``updated_at`` (its last write), or None
    when that does not parse."""
    updated = parse_utc(status.updated_at)
    return None if updated is None else now - updated.timestamp()


def age_text(status: Status, now: float) -> str:
    """``3h12m``-style age of the last write, for people."""
    age = age_seconds(status, now)
    if age is None:
        return "unknown age"
    minutes = max(int(age // 60), 0)
    if minutes < 60:
        return f"{minutes}m"
    if minutes < 48 * 60:
        return f"{minutes // 60}h{minutes % 60:02d}m"
    return f"{minutes // (24 * 60)}d"


def other_tools(paths: JournalPaths, tasks: Iterable[Status],
                ) -> dict[str, Adapter | vendors.NoTool]:
    """By task id, the tool that each unfinished task of *tasks* needs when
    it is not the team's own: its persona's vendor is another, or none can
    take it (:func:`tigerharness.vendors.of_persona`). Empty for a team
    with one vendor."""
    tasks = [s for s in tasks if s.state is not State.DONE and not s.retired]
    found = vendors.not_the_teams(paths.root.parent, (s.persona for s in tasks))
    return {s.id: found[s.persona] for s in tasks if s.persona in found}


@dataclass
class MalformedEntry:
    """A task directory whose ``status.json`` could not be parsed. The
    sweep does not skip these silently -- they're returned in the
    result so the driver can surface them to the human."""

    task_id: str
    error: str


@dataclass
class SweepResult:
    """The classification + actions emitted by one sweep.

    Field meanings (per ``docs/subscription-backend.md`` "The lazy
    sweep" section):

    - ``archived``: task ids moved from ``active/`` to ``done/``.
    - ``pending``: not-yet-started tasks.
    - ``in_progress_idle``: ``in_progress`` with no session attached
      (``session_ref is None``) -- cleanly handed off, resumable
      **immediately**. The instant-resume class.
    - ``in_progress_busy``: ``in_progress`` + a session attached whose
      owner process is alive, or cannot be checked -- do not touch.
    - ``owner_unknown``: the ids among ``in_progress_busy`` whose owner
      cannot be checked (:func:`in_progress_class` ``"unknown"``). Never
      taken over automatically; the Operator can ``journal release``
      one.
    - ``in_progress_crashed``: ``in_progress`` + a session attached whose
      owner is gone (or unrecorded) -- reclaimable (rescue).
    - ``blocked``: needs human attention.
    - ``paused``: stopped by the Operator (:func:`is_paused`). Never
      actionable, never busy: ``journal resume`` puts one back. A task
      whose session is still finishing its step after a stop is busy.
    - ``needs_input``: parked tasks awaiting an Operator answer. These
      live in the ``needs_input/`` tray (not ``active/``), so they are
      surfaced for visibility but are never actionable -- the Operator
      reopens them with ``journal answer``. See
      ``docs/journal-operator-questions.md``.
    - ``waiting``: pending tasks whose ``after`` names a task that is not
      done; ``waits`` gives, by task id, each such ``(task id, state)``
      (:func:`tigerharness.journal.deps.unmet`). Not actionable until
      every one is done; one waiting on an aborted or missing task never
      is.
    - ``at_cap``: pending, idle or crashed tasks that have had
      ``max_sessions`` claims (:func:`at_claim_cap`). Not actionable: the
      next claim would only move them to ``blocked``. A person raises
      the cap or closes them.
    - ``retired``: unfinished tasks of a kind this version no longer
      runs (``kind=workflow``; see ``models.RETIRED_KINDS``), from
      ``active/`` or the ``needs_input/`` tray. Never actionable, never
      busy: nothing here can finish them, so they neither start nor block
      a drive. tigerharness 0.6.2 finishes one; ``journal abort`` closes
      one.
    - ``malformed``: task directories whose ``status.json`` failed to
      parse (the sweep does not bail; the driver decides what to do).
    - ``important``: the ids of the unfinished tasks, in ``active/`` or
      the ``needs_input/`` tray, whose folder holds the important mark
      (:mod:`tigerharness.journal.important`). They go first inside
      their group: see :meth:`resumable` and :meth:`startable`.
    - ``tools``: the tool each unfinished task needs when it is not the
      team's own (:func:`other_tools`).
    - ``team``: the folder the journal is in, whose roster says so.
    """

    archived: list[str] = field(default_factory=list)
    pending: list[Status] = field(default_factory=list)
    in_progress_idle: list[Status] = field(default_factory=list)
    in_progress_busy: list[Status] = field(default_factory=list)
    in_progress_crashed: list[Status] = field(default_factory=list)
    owner_unknown: list[str] = field(default_factory=list)
    waiting: list[Status] = field(default_factory=list)
    waits: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    at_cap: list[Status] = field(default_factory=list)
    blocked: list[Status] = field(default_factory=list)
    paused: list[Status] = field(default_factory=list)
    needs_input: list[Status] = field(default_factory=list)
    retired: list[Status] = field(default_factory=list)
    malformed: list[MalformedEntry] = field(default_factory=list)
    # Provenance check (2026-06 multiroot fix): tasks whose recorded
    # ``journal_root`` doesn't match the root they sit in -- a task
    # living in a journal it was never scheduled into. Tuples of
    # (task_id, recorded_root). ``provenance_unknown`` counts tasks
    # predating the field (reported, never guessed at).
    misplaced: list[tuple[str, str]] = field(default_factory=list)
    provenance_unknown: list[str] = field(default_factory=list)
    important: set[str] = field(default_factory=set)
    tools: dict[str, Adapter | vendors.NoTool] = field(default_factory=dict)
    team: Path | None = None

    def of_vendor(self, name: str) -> SweepResult:
        """This sweep for the sessions of the vendor *name* (as
        :attr:`Adapter.name`): of the pending, idle and crashed tasks only
        those its tool works, everything else as it is. So on the result
        :meth:`actionable` and :meth:`picks` finish before they start
        within the vendor, and count the busy tasks of all (ADR 0019,
        section 10). A task no tool can take is in no vendor's."""
        teams_own = vendors.of_drives(self.team).name == name
        return self.only(lambda tool: (
            teams_own if tool is None
            else not isinstance(tool, vendors.NoTool) and tool.name == name))

    def for_session(self, vendor: str) -> SweepResult:
        """:meth:`of_vendor` with what a session of *vendor* may claim
        (:func:`tigerharness.vendors.refusal`): this sweep itself in a team
        with one vendor."""
        if self.team is None or not vendors.may_name_one(self.team):
            return self
        # Nobody on another vendor: any session is as good as the team's own.
        return self.of_vendor(vendor if vendors.others(self.team)
                              else vendors.of_drives(self.team).name)

    def of_nobody(self) -> SweepResult:
        """The same for the tasks that no tool can take."""
        return self.only(lambda tool: isinstance(tool, vendors.NoTool))

    def only(self, wanted: Callable[[Adapter | vendors.NoTool | None], bool],
             ) -> SweepResult:
        """The same for the tasks whose entry in :attr:`tools` is *wanted*."""
        def its(tasks: list[Status]) -> list[Status]:
            return [s for s in tasks if wanted(self.tools.get(s.id))]

        return replace(self, pending=its(self.pending),
                       in_progress_idle=its(self.in_progress_idle),
                       in_progress_crashed=its(self.in_progress_crashed))

    def resumable(self) -> list[Status]:
        """Idle and crashed tasks: the important ones first, then the one
        updated longest ago first."""
        return sorted(
            self.in_progress_idle + self.in_progress_crashed,
            key=lambda s: (s.id not in self.important, s.updated_at),
        )

    def startable(self) -> list[Status]:
        """Pending tasks that wait for nothing: the important ones first,
        each group in the order the sweep found them (oldest first)."""
        return sorted(self.pending, key=lambda s: s.id not in self.important)

    def actionable(self, parallel: int = 1) -> list[Status]:
        """Tasks the driver may pick at step 2 of OPERATING.md, in
        priority order (**finish before you start**):

        1. **Resume** an in-flight task -- ``in_progress_idle`` (cleanly
           handed off) or ``in_progress_crashed`` (rescue) -- the
           important ones first, then the one updated longest ago first.
        2. Else, only while fewer than *parallel* tasks are busy (the
           team's setting, :mod:`tigerharness.journal.board`), **start**
           a ``pending`` task, the important ones first, then oldest
           first. Waiting tasks are not pending: their ``after`` tasks
           are not done yet.

        Once the team's busy tasks fill its setting and nothing is
        resumable, the result is empty: new work waits for a running
        task to finish. With the default setting of 1, a pending task
        waits while any task is busy."""
        resumable = self.resumable()
        if resumable:
            return resumable
        if len(self.in_progress_busy) >= parallel:
            return []  # the busy tasks fill the team's setting; wait
        return self.startable()

    def picks(self, parallel: int, running: Collection[str] = ()) -> list[Status]:
        """The tasks the drive timer starts a drive for now, one drive
        each, in order (:func:`tigerharness.drive_timer.dispatch`).

        *running* holds the ids of tasks whose drive is running already
        (started, perhaps not yet claimed): they are never picked again,
        and they count against *parallel*, the most drives the team runs
        at once. Resumable tasks come first, as in :meth:`actionable`,
        while drives remain; then pending tasks, while drives remain and
        the busy, running and picked tasks together stay under
        *parallel*. The machine-wide slots are the caller's to apply."""
        running = set(running)
        drives = parallel - len(running)
        in_flight = {s.id for s in self.in_progress_busy} | running
        out: list[Status] = []
        for s in self.resumable():
            if len(out) >= drives:
                return out
            if s.id not in running:
                out.append(s)
                in_flight.add(s.id)
        for s in self.startable():
            if len(out) >= drives or len(in_flight) >= parallel:
                break
            if s.id not in running:
                out.append(s)
                in_flight.add(s.id)
        return out

    def has_actionable(self) -> bool:
        return bool(self.actionable())

    def to_summary(self) -> str:
        """Human-readable one-line summary string. Used as the in-session
        line the driver surfaces to the human at the top of each drive."""
        parts = [
            f"{len(self.pending)} pending",
            f"{len(self.in_progress_idle)} resumable",
            f"{len(self.in_progress_busy)} busy",
            f"{len(self.in_progress_crashed)} crashed",
            f"{len(self.blocked)} blocked",
            f"{len(self.needs_input)} needs-input",
        ]
        if self.paused:
            parts.append(f"{len(self.paused)} paused")
        if self.waiting:
            parts.append(f"{len(self.waiting)} waiting on other tasks")
        if self.at_cap:
            parts.append(f"{len(self.at_cap)} at the claim cap")
        if self.retired:
            parts.append(f"{len(self.retired)} retired")
        if self.archived:
            parts.append(f"archived {len(self.archived)} done")
        if self.malformed:
            parts.append(f"{len(self.malformed)} malformed")
        return "Journal: " + ", ".join(parts) + "."


def _archive_done(paths: JournalPaths, task_id: str, result: SweepResult,
                  *, parked: bool = False) -> None:
    """Move a ``done`` task from ``active/`` to ``done/`` under its lock
    (:mod:`tigerharness.journal.lock`); with *parked*, from
    ``needs_input/``, where an abort that was killed before its move left it.

    ``journal abort`` writes ``done`` and then moves the task itself, both
    under that lock; a sweep reading ``done`` in between and moving it too
    would make one of the two moves fail. So the sweep waits for nobody: a
    task whose lock is held is being changed right now and is left for
    that command or the next sweep, and a task gone by the time the lock
    is had was moved by the command that held it. Any other failure is
    filed as malformed, so the driver still sees it.
    """
    folder, move = ((paths.needs_input_dir(task_id), paths.archive_parked)
                    if parked else (paths.task_dir(task_id), paths.archive))
    try:
        with task_lock(paths, task_id, wait_s=0):
            if not (folder / "status.json").is_file():
                log.info("sweep: %s left %s/ while locked; nothing to "
                         "archive", task_id, folder.parent.name)
                return
            move(task_id)
    except TaskLockTimeout:
        log.info("sweep: %s is locked by another command; not archived "
                 "this time", task_id)
        return
    except Exception as exc:  # surfaced, never raised: the sweep goes on
        result.malformed.append(MalformedEntry(
            task_id=task_id, error=f"archive failed: {exc}"))
        return
    result.archived.append(task_id)
    log.info("sweep: archived %s (done -> done/)", task_id)


def _names_root(recorded: str, root: Path) -> bool:
    """Whether *recorded*, a task's ``journal_root``, names the journal
    *root*. A drive can write the value: one that holds a NUL, or whose
    links cannot be followed (a loop or a long chain, on Python 3.11 and
    3.12), names none. (Each raised out of :func:`sweep`, as a value that
    is no text did before :meth:`Status.from_dict` refused it: no drive
    started, and the usage check wrote no pause.)"""
    try:
        return Path(recorded).resolve() == root.resolve()
    except (ValueError, OSError, RuntimeError):
        return False


def sweep(
    paths: JournalPaths,
    *,
    read_only: bool = False,
    proc_root: Path | None = None,
    caller_says_why: bool = False,
) -> SweepResult:
    """Run one sweep over ``paths.active`` and return the classification.

    ``read_only=True`` classifies without writing anything: a ``done``
    task is skipped, not archived (it is not actionable either way). ``journal due`` uses it,
    because it runs every few minutes from a systemd timer and must stay
    a pure check.

    Side effects: archives any ``state=done`` task whose lock is free
    (:func:`_archive_done`; taking it may create its lock file). No
    other writes.

    ``proc_root`` is the ``/proc`` owners are checked against (a fake
    tree in tests; see :func:`in_progress_class`). A caller that prints
    the misplaced tasks itself passes *caller_says_why*, so that the
    console names each once (:data:`tigerharness._logging.ALSO_PRINTED`).
    """
    said = ALSO_PRINTED if caller_says_why else None
    result = SweepResult(team=paths.root.parent)
    # Every status read, by id, so a waiting task's dependencies in
    # active/ are not read twice; pending tasks are split once all are in.
    known: dict[str, Status] = {}
    pending: list[Status] = []

    for task_id in paths.list_active_ids():
        status_path = paths.status_json(task_id)
        try:
            status = read_status(status_path, task_id)
        except FileNotFoundError:
            # It left active/ since the listing (a park, an archive, an
            # abort by another command): not here, so not malformed.
            log.info("sweep: %s left active/ while being read", task_id)
            continue
        except (JournalModelError, OSError) as exc:
            result.malformed.append(
                MalformedEntry(task_id=task_id, error=str(exc))
            )
            continue
        known[task_id] = status

        # Provenance check runs for every parseable status,
        # whatever its state -- a misplaced done task matters too.
        if status.journal_root is None:
            result.provenance_unknown.append(task_id)
        elif not _names_root(status.journal_root, paths.root):
            result.misplaced.append((task_id, status.journal_root))
            log.warning(
                "sweep: %s is MISPLACED -- scheduled into %s but "
                "sitting in %s", task_id, status.journal_root,
                paths.root, extra=said,
            )

        if status.state is State.DONE:
            if not read_only:
                _archive_done(paths, task_id, result)
            continue

        if _important.marked(paths.task_dir(task_id)):
            result.important.add(task_id)

        if status.retired:
            # Nothing in this version can run it. Filed apart before the
            # state checks so it is neither picked nor counted as busy: a
            # busy retired task would hold back every pending task forever.
            result.retired.append(status)
            continue

        if status.state is State.BLOCKED:
            result.blocked.append(status)
            continue

        if is_paused(status, proc_root=proc_root):
            result.paused.append(status)
            continue

        if status.state is State.NEEDS_INPUT:
            # Defensive: a parked task normally lives in the needs_input/
            # tray (scanned below), not active/. If one is found here
            # (e.g. a hand-moved dir), surface it as needs_input rather
            # than letting it fall through to the in_progress classifier.
            result.needs_input.append(status)
            continue

        if status.state is State.PENDING:
            if at_claim_cap(status):
                result.at_cap.append(status)
            else:
                pending.append(status)
            continue

        # state is IN_PROGRESS by elimination.
        klass = in_progress_class(status, proc_root=proc_root)
        log.info("sweep: %s classified %s", task_id, klass)
        if klass in ("busy", "unknown"):
            # A live (or uncheckable) holder: busy, cap or no cap. Its own
            # session may re-claim it without counting an attempt.
            result.in_progress_busy.append(status)
            if klass == "unknown":
                result.owner_unknown.append(task_id)
        elif at_claim_cap(status):
            result.at_cap.append(status)
        else:
            {
                "idle": result.in_progress_idle,
                "crashed": result.in_progress_crashed,
            }[klass].append(status)

    # Scan the needs_input/ tray (parked tasks awaiting an Operator
    # answer). They are out of the active queue -- surfaced for
    # visibility, never actionable. A malformed status here is reported
    # like any other malformed entry rather than aborting the sweep.
    for task_id in paths.list_needs_input_ids():
        status_path = paths.needs_input_dir(task_id) / "status.json"
        try:
            status = read_status(status_path, task_id)
        except FileNotFoundError:
            # As in active/: it was answered or aborted since the listing.
            log.info("sweep: %s left needs_input/ while being read", task_id)
            continue
        except (JournalModelError, OSError) as exc:
            result.malformed.append(
                MalformedEntry(task_id=task_id, error=str(exc))
            )
            continue
        if status.state is State.DONE:
            # An abort that was killed before its move.
            if not read_only:
                _archive_done(paths, task_id, result, parked=True)
            continue
        if status.retired:
            result.retired.append(status)
            continue
        if _important.marked(paths.needs_input_dir(task_id)):
            result.important.add(task_id)
        known[task_id] = status
        result.needs_input.append(status)

    for status in pending:
        unmet = _deps.unmet(paths, status, known)
        if unmet:
            result.waiting.append(status)
            result.waits[status.id] = unmet
            log.info("sweep: %s waits on %s", status.id,
                     ", ".join(f"{dep} ({state})" for dep, state in unmet))
        else:
            result.pending.append(status)
    result.tools = other_tools(paths, known.values())
    return result
