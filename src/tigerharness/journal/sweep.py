"""The lazy sweep: classify ``active/`` and surface a summary.

Called by the ``drive-journal`` skill at the start of every drive, and
read-only by ``journal due`` for the drive timer. It is **non-AI** --
plain Python -- and side-effecting only in two precise ways:

1. Archive any task whose ``state`` is ``done`` (move ``active/<id>``
   to ``done/<id>``).
2. Surface a structured summary so the driver can decide what to pick
   up next.

It classifies each ``in_progress`` task as **idle** (detached --
``session_ref`` cleared), **busy** (attached, and the process that
claimed it is still running), or **crashed** (attached, and that process
is gone -- or the claim predates ADR 0014 and names no process). A task
of a kind this version no longer runs (``kind=workflow``, ADR 0014) is
filed as **retired** whatever its state, short of ``done``.
That's it. The sweep does NOT mutate ``status.json``; the
classification is advisory. The driver may then pick up a **crashed**
task as a rescue (``journal claim`` records the new owner).

Liveness is a fact about a process, not a timeout: see
:mod:`tigerharness.journal.owner`.
"""

from __future__ import annotations

import logging

from pathlib import Path
from dataclasses import dataclass, field

from tigerharness.journal import owner as _owner
from tigerharness.journal.models import (
    JournalModelError,
    State,
    Status,
)
from tigerharness.journal.paths import JournalPaths

log = logging.getLogger("tigerharness.journal.sweep")


def in_progress_class(status: Status, *, proc_root: Path | None = None) -> str:
    """Classify an ``in_progress`` task:

    - ``"idle"``    -- detached (``session_ref`` is None): cleanly handed
      off, answered, or never claimed. Resumable **immediately**.
    - ``"busy"``    -- attached, and its owner process is alive: a live
      session holds it. Do not touch.
    - ``"crashed"`` -- attached, and its owner is gone, or there is no
      owner to check (a claim made before ADR 0014, or on a host without
      ``/proc``). Resumable (rescue).

    Raises ``JournalModelError`` on any other state (the caller gates on
    ``state``)."""
    if status.state is not State.IN_PROGRESS:
        raise JournalModelError(
            f"in_progress_class called on state={status.state.value!r}"
        )
    if status.session_ref is None:
        return "idle"
    if status.owner is not None and _owner.is_alive(status.owner, proc_root):
        return "busy"
    return "crashed"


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
      owner process is alive -- a live session owns it; do not touch.
    - ``in_progress_crashed``: ``in_progress`` + a session attached whose
      owner is gone (or unrecorded) -- reclaimable (rescue).
    - ``blocked``: needs human attention.
    - ``needs_input``: parked tasks awaiting an Operator answer. These
      live in the ``needs_input/`` tray (not ``active/``), so they are
      surfaced for visibility but are never actionable -- the Operator
      reopens them with ``journal answer``. See
      ``docs/journal-operator-questions.md``.
    - ``retired``: unfinished tasks of a kind this version no longer
      runs (``kind=workflow``; see ``models.RETIRED_KINDS``), from
      ``active/`` or the ``needs_input/`` tray. Never actionable, never
      busy: nothing here can finish them, so they neither start nor block
      a drive. tigerharness 0.6.2 finishes one; ``journal abort`` closes
      one.
    - ``malformed``: task directories whose ``status.json`` failed to
      parse (the sweep does not bail; the driver decides what to do).
    """

    archived: list[str] = field(default_factory=list)
    pending: list[Status] = field(default_factory=list)
    in_progress_idle: list[Status] = field(default_factory=list)
    in_progress_busy: list[Status] = field(default_factory=list)
    in_progress_crashed: list[Status] = field(default_factory=list)
    blocked: list[Status] = field(default_factory=list)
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

    def actionable(self) -> list[Status]:
        """Tasks the driver may pick at step 2 of OPERATING.md, in
        priority order (**finish before you start**):

        1. **Resume** an in-flight task -- ``in_progress_idle`` (cleanly
           handed off) or ``in_progress_crashed`` (rescue) -- sorted by
           *oldest* ``updated_at`` so the longest-untouched goes first.
        2. Only if nothing is in progress at all, **start** a ``pending``
           task.

        If a task is ``in_progress_busy`` (a live session owns it) and
        nothing is resumable, the result is empty: the driver waits
        rather than starting new work, so a later task cannot begin
        before the in-flight one finishes (it may depend on it)."""
        resumable = sorted(
            self.in_progress_idle + self.in_progress_crashed,
            key=lambda s: s.updated_at,
        )
        if resumable:
            return resumable
        if self.in_progress_busy:
            return []  # a live session owns the in-flight task; wait
        return list(self.pending)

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
        if self.retired:
            parts.append(f"{len(self.retired)} retired")
        if self.archived:
            parts.append(f"archived {len(self.archived)} done")
        if self.malformed:
            parts.append(f"{len(self.malformed)} malformed")
        return "Journal: " + ", ".join(parts) + "."


def sweep(
    paths: JournalPaths,
    *,
    read_only: bool = False,
    proc_root: Path | None = None,
) -> SweepResult:
    """Run one sweep over ``paths.active`` and return the classification.

    ``read_only=True`` classifies without writing anything: a ``done``
    task is skipped, not archived (it is not actionable either way). ``journal due`` uses it,
    because it runs every few minutes from a systemd timer and must stay
    a pure check.

    Side effects: archives any ``state=done`` task. No other writes.

    ``proc_root`` is the ``/proc`` owners are checked against (a fake
    tree in tests; see :func:`in_progress_class`).
    """
    result = SweepResult()

    for task_id in paths.list_active_ids():
        status_path = paths.status_json(task_id)
        try:
            status = Status.from_json(status_path.read_text())
        except (JournalModelError, OSError) as exc:
            result.malformed.append(
                MalformedEntry(task_id=task_id, error=str(exc))
            )
            continue

        # Provenance check runs for every parseable status,
        # whatever its state -- a misplaced done task matters too.
        if status.journal_root is None:
            result.provenance_unknown.append(task_id)
        elif Path(status.journal_root).resolve() != paths.root.resolve():
            result.misplaced.append((task_id, status.journal_root))
            log.warning(
                "sweep: %s is MISPLACED -- scheduled into %s but "
                "sitting in %s", task_id, status.journal_root,
                paths.root,
            )

        if status.state is State.DONE:
            if read_only:
                continue
            # Archive: move active/<id>/ -> done/<id>/.
            try:
                paths.archive(task_id)
                result.archived.append(task_id)
                log.info("sweep: archived %s (done -> done/)", task_id)
            except Exception as exc:  # pragma: no cover - defensive
                # Surface as malformed-shaped so the driver still sees it.
                result.malformed.append(MalformedEntry(
                    task_id=task_id,
                    error=f"archive failed: {exc}",
                ))
            continue

        if status.retired:
            # Nothing in this version can run it. Filed apart before the
            # state checks so it is neither picked nor counted as busy: a
            # busy retired task would hold back every pending task forever.
            result.retired.append(status)
            continue

        if status.state is State.BLOCKED:
            result.blocked.append(status)
            continue

        if status.state is State.NEEDS_INPUT:
            # Defensive: a parked task normally lives in the needs_input/
            # tray (scanned below), not active/. If one is found here
            # (e.g. a hand-moved dir), surface it as needs_input rather
            # than letting it fall through to the in_progress classifier.
            result.needs_input.append(status)
            continue

        if status.state is State.PENDING:
            result.pending.append(status)
            continue

        # state is IN_PROGRESS by elimination (the enum has 4 values).
        klass = in_progress_class(status, proc_root=proc_root)
        log.info("sweep: %s classified %s", task_id, klass)
        {
            "idle": result.in_progress_idle,
            "busy": result.in_progress_busy,
            "crashed": result.in_progress_crashed,
        }[klass].append(status)

    # Scan the needs_input/ tray (parked tasks awaiting an Operator
    # answer). They are out of the active queue -- surfaced for
    # visibility, never actionable. A malformed status here is reported
    # like any other malformed entry rather than aborting the sweep.
    for task_id in paths.list_needs_input_ids():
        status_path = paths.needs_input_dir(task_id) / "status.json"
        try:
            status = Status.from_json(status_path.read_text())
        except (JournalModelError, OSError) as exc:
            result.malformed.append(
                MalformedEntry(task_id=task_id, error=str(exc))
            )
            continue
        if status.retired:
            result.retired.append(status)
            continue
        result.needs_input.append(status)

    return result
