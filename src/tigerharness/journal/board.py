"""The board's setting: how many tasks a team's journal is worked on at once.

One number per journal, ``parallel_tasks``, in :func:`board_file`
(``<journal>/board.json``, ``{"parallel_tasks": N}``), written by
``tigerharness journal parallel N``. With no file it is
:data:`DEFAULT_PARALLEL`, one task at a time, which is how a team works
until the Operator sets it.

It is the "N" of the gate rule: a pending task waits while the team's
busy tasks have reached it (:meth:`SweepResult.actionable
<tigerharness.journal.sweep.SweepResult.actionable>`), and the drive
timer runs at most this many drives of the team at once
(:func:`tigerharness.drive_timer.dispatch`). Every drive also takes one
of the computer's drive slots (:mod:`tigerharness.drive_slots`), so the
machine-wide limit stays the brake: a team set above it runs no more
drives than the slots allow.

A file that is there but cannot be read, or holds anything else, is an
error (:class:`BoardError`), never the default: a typo must not silently
pick a number. ``journal due`` refuses on it, so the drive timer stops
and tells the Operator; ``journal sweep`` warns and uses 1.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from tigerharness.drive_slots import MAX_DRIVES_CEILING
from tigerharness.journal.paths import JournalPaths

log = logging.getLogger("tigerharness.journal.board")

BOARD_FILE = "board.json"
PARALLEL_KEY = "parallel_tasks"
#: The setting when :func:`board_file` does not exist.
DEFAULT_PARALLEL = 1
#: The largest setting accepted: a team cannot run more drives than the
#: largest machine-wide limit allows.
MAX_PARALLEL = MAX_DRIVES_CEILING


class BoardError(Exception):
    """The board file cannot be used. The message names the file, says
    why, and says what fixes it."""


def board_file(paths: JournalPaths) -> Path:
    """The journal's board file."""
    return paths.root / BOARD_FILE


def check_parallel(value: object) -> int:
    """*value* as a setting, or ValueError naming what is wrong."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"the setting must be a whole number, not {value!r}")
    if not 1 <= value <= MAX_PARALLEL:
        raise ValueError(f"the setting must be from 1 to {MAX_PARALLEL}, "
                         f"not {value}")
    return value


def read_parallel(paths: JournalPaths) -> tuple[int, bool]:
    """``(parallel_tasks, from_file)``: the file's setting, or the default
    when there is no file. Raises :class:`BoardError` for a file that
    cannot be read or does not hold exactly ``{"parallel_tasks": <1..64>}``."""
    path = board_file(paths)
    fix = (f"Fix it, or run `tigerharness journal --journal-dir {paths.root} "
           f"parallel N` to write it again.")
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return DEFAULT_PARALLEL, False
    except (OSError, UnicodeDecodeError) as exc:
        raise BoardError(f"cannot read the board setting {path}: {exc}. {fix}") from None
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise BoardError(f"the board setting {path} is not JSON ({exc}). {fix}") from None
    if not isinstance(data, dict) or set(data) != {PARALLEL_KEY}:
        raise BoardError(f'the board setting {path} must hold exactly '
                         f'{{"{PARALLEL_KEY}": N}}. {fix}')
    try:
        return check_parallel(data[PARALLEL_KEY]), True
    except ValueError as exc:
        raise BoardError(f"the board setting {path}: {exc}. {fix}") from None


def write_parallel(paths: JournalPaths, value: int) -> Path:
    """Write *value* as the setting (atomically) and return the file.
    Raises ValueError for a value :func:`check_parallel` refuses, and
    OSError when there is no journal (nothing is created for it) or the
    file cannot be written."""
    check_parallel(value)
    if not paths.root.is_dir():
        raise FileNotFoundError(f"there is no journal at {paths.root}")
    path = board_file(paths)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({PARALLEL_KEY: value}) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    log.info("board: parallel_tasks set to %d in %s", value, path)
    return path
