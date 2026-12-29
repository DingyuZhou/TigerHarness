"""The shim for ``limits``: a cap on the jobs of a day.

A vendor's tool that does not say how far its plan is used cannot be paused
at a usage line. So at most so many of its jobs *start* in 24 hours, on this
computer, whatever team starts them; one that runs is never stopped for it.
The same holds for a vendor that does say it (``Adapter.capped``) while its
answer cannot be read.

The number is one per user, for every such vendor (:func:`cap_file`,
``{"jobs_a_day": N}``, written by ``tigerharness drive-timer jobs N``), else
:data:`DEFAULT`. Each start is written down in :func:`starts_file`.

Unlike other shims this one does not answer in the adapter's shape: a count
of jobs is no share of a plan. The usage guard asks it by name.
"""
from __future__ import annotations

import logging
import math
from pathlib import Path

from tigerharness import drive_slots, usage_guard
from tigerharness.vendors.answers import Adapter

log = logging.getLogger("tigerharness.shims.limits")

#: Jobs a day when no file says otherwise. A guess on the careful side: a
#: drive may work for hours, and nobody sees how much of the plan it takes.
DEFAULT = 12
KEY = "jobs_a_day"
MOST = 1000
DAY_S = 86_400.0


def holds(adapter: Adapter) -> bool:
    """Whether the cap is there for this vendor's jobs."""
    return adapter.limits is None or adapter.capped


def cap_file() -> Path:
    return drive_slots._home() / ".config" / "tigerharness" / "jobs-a-day.json"


def starts_file(vendor: str) -> Path:
    return usage_guard.usage_file().with_name(f"jobs-{vendor}.json")


def check_cap(value: object) -> int:
    """*value* as a cap, or ValueError."""
    if type(value) is not int or not 0 <= value <= MOST:
        raise ValueError(f"the cap must be a whole number from 0 to {MOST}")
    return value


def read_cap() -> tuple[int, bool]:
    """The cap, and whether the file set it. Raises
    :class:`~tigerharness.usage_guard.LineError` for a file that is there
    and says anything else."""
    path = cap_file()
    try:
        data = usage_guard._json_object(
            usage_guard._read_small(path, 4096, follow=True))
        if set(data) != {KEY}:
            raise ValueError("another key")
        return check_cap(data[KEY]), True
    except FileNotFoundError:
        return DEFAULT, False
    except (usage_guard.LineError, ValueError):
        raise usage_guard.LineError(
            f'the cap on jobs a day {path} must hold {{"{KEY}": N}}, N a '
            f"whole number from 0 to {MOST}. `tigerharness drive-timer jobs "
            f"N` writes it again") from None


def write_cap(value: int) -> Path:
    path = cap_file()
    usage_guard._write(path, {KEY: check_cap(value)})
    log.info("jobs a day: the cap is %d now, in %s", value, path)
    return path


def starts(vendor: str, now: float) -> list[float]:
    """When *vendor*'s jobs of the last 24 hours started. Raises
    :class:`.usage_guard.LineError` for a list that cannot be read: how many
    did is not known, so none may start."""
    try:
        data = usage_guard._json_object(usage_guard._read_small(
            starts_file(vendor), usage_guard.STATE_FILE_MAX))
        found = sorted(float(at) for at in data["starts"])
    except FileNotFoundError:
        return []
    except (OSError, usage_guard.LineError, ValueError, KeyError, TypeError,
            OverflowError) as exc:
        raise usage_guard.LineError(
            f"the list of today's jobs {starts_file(vendor)} cannot be read "
            f"({type(exc).__name__}). Delete it, and they count from now"
        ) from None
    return [at for at in found
            if math.isfinite(at) and now - DAY_S < at <= now]


def note(adapter: Adapter, now: float) -> None:
    """A job of *adapter*'s vendor starts now."""
    if not holds(adapter):
        return
    try:
        usage_guard._write(starts_file(adapter.name), {
            "starts": [*starts(adapter.name, now), now][-2 * MOST:]})
    except (OSError, usage_guard.LineError) as exc:
        log.warning("jobs a day: this start is not counted: %s", exc)


def why(adapter: Adapter, now: float) -> str:
    """Why no job of this vendor may start now, "" when one may."""
    if not holds(adapter):
        return ""
    cap, made = read_cap()[0], starts(adapter.name, now)
    if len(made) < cap:
        return ""
    plan = f"the {adapter.plan or adapter.title} plan"
    again = usage_guard.Limit("", 0, made[len(made) - cap] + DAY_S).resets(
        "the next can start") if cap else ""
    return (f"how far {plan} is used cannot be read, so at most {cap} jobs "
            f"start in 24 hours on this computer, and {len(made)} did{again}")


def line(adapter: Adapter, now: float) -> str:
    """The cap and today's jobs, for ``drive-timer status``."""
    if not holds(adapter):
        return ""
    label = "jobs a day:   "
    try:
        cap, from_file = read_cap()
        made = len(starts(adapter.name, now))
    except usage_guard.LineError as exc:
        return f"{label}cannot be used, so no drive starts: {exc}"
    return (f"{label}{made} started in the last 24 "
            f"hours; at most {cap} do while the plan's usage cannot be read "
            f"({'set' if from_file else 'the default'}; `tigerharness "
            f"drive-timer jobs N` sets it)")
