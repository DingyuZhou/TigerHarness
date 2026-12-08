"""Should a drive start? The drive timer's gate (ADR 0014).

``tigerharness journal due`` runs as the drive unit's ``ExecCondition``,
and ``drive-timer report`` re-runs the same check in-process to say why a
gate failed. Both go through :func:`check`.

Exit codes, chosen with the unit's gate wrapper in mind
(:data:`tigerharness.drive_timer.GATE_SCRIPT`):

- ``0`` (:data:`DUE_YES`): a drive would claim a task now;
- ``10`` (:data:`DUE_NO`): it would not. The wrapper turns exactly this
  code into a quiet skip;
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
  - pending work waits behind a busy task whose last write is more than
    :data:`STALE_AFTER_S` old. Its holder still runs (or cannot be
    checked), so nothing takes it over; a long-lived process (the VS Code
    extension's ``claude`` lives for days) that dropped the task without
    releasing it would otherwise stall the queue in silence. The Operator
    runs ``journal release`` once they know it is abandoned.

"Would claim" mirrors the ``drive-journal`` skill (step 2) exactly, which is
:meth:`SweepResult.actionable`: an idle or crashed task is resumed even
while another task is busy; a pending task waits while any task is busy
(held by a claiming process that still runs, or that cannot be checked:
see :mod:`tigerharness.journal.owner`); blocked, needs-input, retired
(``kind=workflow``) and at-the-claim-cap tasks never count, not even as
busy. Nothing else is work: the deferred inbox and recurring schedules are
gone (ADR 0014), so a leftover ``deferred/`` or ``schedule/`` folder is
not read.

Read-only by contract: the sweep runs with ``read_only=True`` and nothing
is created, moved or touched.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

from tigerharness.billing import BillingCheck, billing_check
from tigerharness.journal.paths import JournalPaths
from tigerharness.journal.sweep import age_seconds, age_text, sweep

log = logging.getLogger("tigerharness.journal.due")

DUE_YES = 0
DUE_NO = 10
DUE_REFUSED = 255

#: A busy task holding back pending work is reported once its last write
#: is this old. A drive under the timer is capped at four hours, so only a
#: session someone started by hand gets here.
STALE_AFTER_S = 6 * 3600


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
    summary: str = ""
    billing: BillingCheck = field(default_factory=BillingCheck)
    #: Why the journal could not be read; None when it could.
    error: str | None = None

    def problems(self) -> list[str]:
        """One sentence per reason this check is :data:`DUE_REFUSED`, for
        ``journal due`` and the drive timer's note. Names only, never a
        key's value."""
        if self.error:
            return [f"cannot read the journal: {self.error}"]
        out = [f"task {tid} cannot be read or is invalid: {error}. Fix or "
               f"remove it; no drive starts until then"
               for tid, error in self.malformed]
        if self.billing:
            out.append("work is waiting, but no drive starts. "
                       + self.billing.describe())
        for tid, age in self.stale:
            out.append(
                f"task {tid} is busy and has not been written for {age}, and "
                f"pending work waits behind it. If its session is gone or "
                f"has moved on, run `tigerharness journal release {tid}`; "
                f"nothing takes it over automatically")
        return out


def check(paths: JournalPaths, cwd: Path, *,
          now: float | None = None) -> DueCheck:
    """Classify the journal at *paths* for a drive started in *cwd*.

    Never raises: any failure to read the journal is a :data:`DUE_REFUSED`
    answer with :attr:`DueCheck.error` set. Billing is checked (against
    *cwd*, where the drive's session will look for settings) only when
    there is work, so an idle queue never fails on it. *now* (epoch
    seconds) is for tests.
    """
    try:
        if paths.root.exists() and not paths.root.is_dir():
            raise NotADirectoryError(f"{paths.root} is not a directory")
        result = sweep(paths, read_only=True)
    except Exception as exc:  # every failure must be 255, never a skip
        log.warning("due: cannot read the journal at %s: %s", paths.root, exc)
        return DueCheck(code=DUE_REFUSED,
                        error=f"{type(exc).__name__}: {exc}")
    now = time.time() if now is None else now
    actionable = [s.id for s in result.actionable()]
    stale: list[tuple[str, str]] = []
    if not actionable and result.pending:
        for s in result.in_progress_busy:
            age = age_seconds(s, now)
            if age is None or age > STALE_AFTER_S:
                stale.append((s.id, age_text(s, now)))
    billing = billing_check(cwd) if actionable else BillingCheck()
    malformed = [(m.task_id, m.error) for m in result.malformed]
    if malformed or billing or stale:
        code = DUE_REFUSED
    else:
        code = DUE_YES if actionable else DUE_NO
    log.info("due: exit %d (%d actionable, %d malformed, %d stale)",
             code, len(actionable), len(malformed), len(stale))
    return DueCheck(
        code=code,
        actionable=actionable,
        busy=[s.id for s in result.in_progress_busy],
        malformed=malformed,
        stale=stale,
        summary=result.to_summary(),
        billing=billing,
    )
