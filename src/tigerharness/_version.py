"""Which tigerharness is running: its version and, for a git checkout (an
editable install), the commit.

Each check and each drive of the drive timer logs this as it starts
(:func:`note_in_log`), so a problem found hours after an update can be tied
to it, not guessed from the times.
"""
from __future__ import annotations

import contextlib
import logging
import os
import subprocess
import sys
from pathlib import Path

from . import __version__

log = logging.getLogger("tigerharness._version")

#: git answers in milliseconds; one that hangs must not hold up a check.
GIT_WAIT_S = 5.0


def describe(package: Path = Path(__file__).resolve().parent) -> str:
    """One line, ``tigerharness 0.7.0, commit 1a2b3c4d``; ``with uncommitted
    edits`` when the code differs from that commit, and no commit for an
    install that is no checkout. Never raises: a line for the log must not
    stop a drive."""
    said = f"tigerharness {__version__}"
    checkout = package.parents[1]  # <checkout>/src/tigerharness
    # Only the checkout's own `.git`: a venv inside some other repository
    # would have git name that one's commit.
    if not (checkout / ".git").exists():
        return said
    try:
        # One command for the commit and the edits; no lock, so it is never
        # in the way of an update that moves the checkout right now.
        proc = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(checkout), "status",
             "--porcelain=v2", "--branch", "--untracked-files=no", "--",
             str(package)],
            env={k: v for k, v in os.environ.items()
                 if not k.startswith("GIT_")},  # a git hook's, say
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            errors="replace", timeout=GIT_WAIT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        log.info("describe: git could not run: %s", exc)
        return f"{said}, commit unknown"
    commit, edits = "", False
    for line in proc.stdout.splitlines():
        if line.startswith("# branch.oid "):
            commit = line.split()[2]
        elif not line.startswith("#"):
            edits = True
    if proc.returncode or not commit:
        log.info("describe: git exits %s: %s", proc.returncode,
                 proc.stderr.strip())
        return f"{said}, commit unknown"
    return (f"{said}, commit {commit[:8]}"
            + (" with uncommitted edits" if edits else ""))


def note_in_log() -> None:
    """Write :func:`describe` to stderr when that is the system log, which
    it is in a unit of the drive timer. A person who runs the same command,
    and a script that reads what it says, get nothing extra."""
    if _stderr_is_the_log():
        # A log that went away must not stop a drive. Straight to the file:
        # in stderr's buffer, what could not be written would fail once more
        # as Python ends, and change the exit code.
        with contextlib.suppress(OSError):
            os.write(sys.stderr.fileno(), f"{describe()}\n".encode())


def _stderr_is_the_log() -> bool:
    """systemd names the log's own connection, as device and inode, in
    ``JOURNAL_STREAM`` (systemd.exec(5)). Everything the unit starts
    inherits the variable, so it alone says nothing."""
    try:
        at = os.fstat(sys.stderr.fileno())
    except (OSError, ValueError, AttributeError):  # closed, or no file
        return False
    return os.environ.get("JOURNAL_STREAM") == f"{at.st_dev}:{at.st_ino}"
