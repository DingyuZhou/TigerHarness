"""Whether this process runs by itself: in a drive or in a worker.

Two kinds of session work the journal with nobody watching: a drive, the
drive timer's ``claude -p`` in a unit that sets :data:`DRIVE_ENV`, and a
worker, a Remote Control session in the team's worker server, whose unit
and settings set :data:`WORKER_ENV` (the team's
``knowledge/workers-plan.md``, 3.3). tigerharness treats both alike
wherever it asks "does this run by itself?" (:func:`by_itself`): the usage
pause reaches them, the board watch stays off, they set no usage line and
answer for nobody, and they remove no unit and dismiss no team.

**A marker only tightens.** Each is a variable, and any session can set one
for later units (``systemctl --user set-environment``) or for one command.
So a marker may only make a check stricter, never stand one aside or widen
it: what a set marker does here is refuse, pause or stay quiet. (Where a
check needs the team root, the hooks take it as an argument written into the
worker's settings, never from a variable.)

"Set" means any value but the empty one: the broadest of the readings the
checks used before this module, so that no value that counted then stops
counting now. A drive's settings blank :data:`WORKER_ENV` (an empty value),
so nothing turns a drive into a worker.

The hooks that run as files of their own (the guard, the stop check, the
agent check, the board watch) import nothing of tigerharness: each keeps a
copy of :data:`MARKERS`, which a test holds equal to this one.
"""
from __future__ import annotations

import os
from typing import Mapping

#: Set in a drive's unit (``drive_timer.INSIDE_ENV``).
DRIVE_ENV = "TIGERHARNESS_DRIVE_UNIT"
#: Set in a worker's unit and settings (``worker.INSIDE_ENV``).
WORKER_ENV = "TIGERHARNESS_WORKER_UNIT"
MARKERS = (DRIVE_ENV, WORKER_ENV)


def by_itself(env: Mapping[str, str] | None = None) -> str | None:
    """The name of the first of :data:`MARKERS` set in *env* (default:
    this process's environment), or None when this runs where a person is.
    Only the name: the value is any text a session chose, never printed."""
    env = os.environ if env is None else env
    return next((name for name in MARKERS if env.get(name)), None)


def refused(what: str, env: Mapping[str, str] | None = None) -> str:
    """Why *what* is refused here, or "" when this does not run by itself:
    a drive or a worker does not do it. *what* is fixed words."""
    marker = by_itself(env)
    if marker is None:
        return ""
    return (f"this session runs by itself ({marker} is set: a drive or a "
            f"worker), and {what} is for the Operator, from a terminal or a "
            f"session they opened. Nothing was changed.")
