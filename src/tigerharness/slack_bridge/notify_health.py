"""Transport-health sidecar for :mod:`tigerharness.slack_bridge.notify`.

The notifier is the one subsystem whose failure cannot announce itself --
when its TLS handshake dies, the WARNING it logs goes into a file nobody
reads. So it also writes a tiny JSON sidecar next to the journal, and
``tigerharness drive-timer status`` reads it back: the counter surfaces
where the operator already looks when he asks "why have I heard nothing?".

The data travels writer -> file -> reader so that ``slack_bridge`` need not
import the reader. Both halves anchor to the team's journal: the writer to
the ``journal/`` of the team whose ``.env`` the send read
(:func:`journal_for`), the readers to the ``<team>/journal`` folder of the
team they watch: ``tigerharness drive-timer status`` prints the count, and
the board watch (:mod:`tigerharness.board_watch`) wakes a live session
when a run of failures starts and once more when it ends. A send with no
team records nothing: no reader would ever look at the file.

Nothing here may raise into the notify path: a notifier that crashes
because it could not record that it failed is worse than the bug this
instruments.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path


log = logging.getLogger("tigerharness.slack_bridge.notify_health")


SIDECAR_NAME = ".notify_health.json"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_atomic(path: Path, payload: dict) -> None:
    """Replace ``path`` atomically -- more than one process posts.

    ``mkstemp`` creates at ``0600`` and ``os.replace`` carries that mode
    onto the target. Writer and reader are the same user by construction
    (the daemon runs as the operator), so this is correct rather than a
    downgrade to work around -- but the file is not world-readable.
    """
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=SIDECAR_NAME, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)
    os.replace(tmp, path)


def journal_for(env_path: Path | None) -> Path | None:
    """The journal a send's health is counted in, or None: nowhere.

    1. The team whose ``.env`` the send read, *env_path*: the folder
       holding it, or the one above when that is ``configs/`` (where
       ``init`` puts it), if it holds ``configs/personas.yaml``; when the
       path names no team, the same for the file it links to. So a unit
       that names its team only through ``TIGERHARNESS_SLACK_ENV``, run
       from anywhere, counts in that team, and so does the drive feed,
       which reads its team's file whatever the current folder is.
    2. ``$TIGERHARNESS_JOURNAL_DIR``, else the current folder's
       ``journal/`` when it is a team root
       (:func:`~tigerharness.journal.paths.named_journal_root`): a token
       that came from the environment.
    3. None. The per-user fallback journal has no reader: both readers
       take a team's ``journal/``, so a count there would only go stale.
       The sender still has its exit code and the WARNING line.
    """
    from tigerharness.journal.paths import _is_team_dir, named_journal_root

    if env_path is not None:
        for path in (env_path, _target(env_path)):
            folder = path.parent
            team = folder.parent if folder.name == "configs" else folder
            if _is_team_dir(team):
                return team / "journal"
    return named_journal_root()


def _target(path: Path) -> Path:
    """The file *path* links to, itself when that cannot be found."""
    try:
        return path.resolve()
    except (OSError, RuntimeError):  # RuntimeError: a loop, before 3.13
        return path


def record_transport(ok: bool, error: str = "", *,
                     env_path: Path | None = None) -> None:
    """Update the consecutive-failure counter for one transport attempt.

    ``ok=True`` resets the count; ``ok=False`` increments it. *env_path*
    is the ``.env`` the send read (None: none), which picks the journal
    (:func:`journal_for`). No journal, or one that does not exist, is a
    no-op, and every failure to record is logged and swallowed -- never
    propagated to the caller.
    """
    try:
        root = journal_for(env_path)
        if root is None or not root.is_dir():
            return
        path = root / SIDECAR_NAME
        previous = _read_raw(path)
        if ok:
            # Nothing to reset: stay off disk entirely on a healthy host
            # rather than rewriting the sidecar on every successful post.
            if previous is None or previous[0] == 0:
                return
            _write_atomic(path, {
                "consecutive_failures": 0,
                "last_error": "",
                "updated_at": _utc_now(),
            })
            return
        count = 1 if previous is None else previous[0] + 1
        _write_atomic(path, {
            "consecutive_failures": count,
            "last_error": error,
            "updated_at": _utc_now(),
        })
    except OSError as exc:
        log.warning("notify: could not record transport health (%r)", exc)


def _read_raw(path: Path) -> tuple[int, str, str] | None:
    """``(count, last_error, updated_at)``, or ``None`` when the sidecar is
    absent, unreadable, or not the shape this module writes."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        count = int(data["consecutive_failures"])
    except (OSError, ValueError, TypeError, KeyError):
        return None
    return count, str(data.get("last_error") or ""), str(data.get("updated_at") or "")


def status_lines(journal_root: Path) -> list[str]:
    """Rendered ``drive-timer status`` lines for this journal's notify health.

    Empty when the sidecar is absent, corrupt, or reports a healthy
    notifier -- ``status`` stays working and silent in every one of those
    cases. The labels are deliberately not ``last_error:``, so they read
    as the notifier's own and not as the drive's.
    """
    parsed = _read_raw(journal_root / SIDECAR_NAME)
    if parsed is None:
        return []
    count, last_error, updated_at = parsed
    if count <= 0:
        return []
    lines = [f"  notify_failures:   {count} (last {updated_at or 'unknown'})"]
    if last_error:
        lines.append(f"  notify_last_error: {last_error}")
    return lines
