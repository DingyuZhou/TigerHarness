"""Should a drive start? The drive timer's gate (ADR 0014).

``tigerharness journal due`` runs as the drive unit's ``ExecCondition``,
and ``drive-timer report`` re-runs the same check in-process to say why a
gate failed. Both go through :func:`check`.

Exit codes, chosen with the unit's gate wrapper in mind
(:data:`tigerharness.drive_timer.GATE_SCRIPT`):

- ``0`` (:data:`DUE_YES`): a drive would claim a task now;
- ``10`` (:data:`DUE_NO`): it would not. The wrapper turns exactly this
  code into a quiet skip;
- ``255`` (:data:`DUE_REFUSED`): the journal cannot be read, or there is
  work but a session here would not run on the subscription (or that could
  not be checked). The wrapper turns this, and *every other* code, into a
  failed unit, so a crash, a usage error or a missing binary is never a
  quiet skip.

"Would claim" mirrors the ``drive-journal`` skill (step 2) exactly, which is
:meth:`SweepResult.actionable`: an idle or crashed task is resumed even
while another task is busy; a pending task waits while any task is busy
(held by a claiming process that still runs: see
:mod:`tigerharness.journal.owner`);
blocked, needs-input and retired (``kind=workflow``) tasks never count,
not even as busy. Nothing else is work: the deferred inbox and recurring
schedules are gone (ADR 0014), so a leftover ``deferred/`` or
``schedule/`` folder is not read.

Read-only by contract: the sweep runs with ``read_only=True`` and nothing
is created, moved or touched.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from tigerharness.billing import BillingCheck, billing_check
from tigerharness.journal.paths import JournalPaths
from tigerharness.journal.sweep import sweep

log = logging.getLogger("tigerharness.journal.due")

DUE_YES = 0
DUE_NO = 10
DUE_REFUSED = 255


@dataclass
class DueCheck:
    """What :func:`check` found."""

    code: int
    actionable: list[str] = field(default_factory=list)
    busy: list[str] = field(default_factory=list)
    #: (task id, error) for each status.json that would not parse.
    malformed: list[tuple[str, str]] = field(default_factory=list)
    summary: str = ""
    billing: BillingCheck = field(default_factory=BillingCheck)
    #: Why the journal could not be read; None when it could.
    error: str | None = None


def check(paths: JournalPaths, cwd: Path) -> DueCheck:
    """Classify the journal at *paths* for a drive started in *cwd*.

    Never raises: any failure to read the journal is a :data:`DUE_REFUSED`
    answer with :attr:`DueCheck.error` set. Billing is checked (against
    *cwd*, where the drive's session will look for settings) only when
    there is work, so an idle queue never fails on it.
    """
    try:
        if paths.root.exists() and not paths.root.is_dir():
            raise NotADirectoryError(f"{paths.root} is not a directory")
        result = sweep(paths, read_only=True)
    except Exception as exc:  # every failure must be 255, never a skip
        log.warning("due: cannot read the journal at %s: %s", paths.root, exc)
        return DueCheck(code=DUE_REFUSED,
                        error=f"{type(exc).__name__}: {exc}")
    actionable = [s.id for s in result.actionable()]
    billing = billing_check(cwd) if actionable else BillingCheck()
    code = DUE_REFUSED if billing else DUE_YES if actionable else DUE_NO
    log.info("due: exit %d (%d actionable)", code, len(actionable))
    return DueCheck(
        code=code,
        actionable=actionable,
        busy=[s.id for s in result.in_progress_busy],
        malformed=[(m.task_id, m.error) for m in result.malformed],
        summary=result.to_summary(),
        billing=billing,
    )
