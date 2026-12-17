"""In which hours a helper looks at GitHub.

The hours are this computer's local time, one window per text:
``22:00-24:00`` every day, ``fri,sat 03:00-05:00`` on those days. A window
that ends before it starts runs past midnight and belongs to the day it
starts on: ``fri 23:00-02:00`` is Friday night. With no window, any time
will do. Read with plain string tests.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY = 24 * 60


@dataclass(frozen=True)
class Window:
    """Days of the week (0 is Monday), and minutes after midnight; an
    ``end`` at or before ``start`` is on the next day."""

    days: frozenset[int]
    start: int
    end: int

    def text(self) -> str:
        days = ",".join(DAYS[d] for d in sorted(self.days))
        span = f"{_clock(self.start)}-{_clock(self.end)}"
        return span if len(self.days) == 7 else f"{days} {span}"


def _clock(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _minutes(text: str) -> int:
    hours, colon, mins = text.partition(":")
    if not (colon and len(hours) == 2 and len(mins) == 2
            and hours.isdigit() and mins.isdigit() and hours.isascii()
            and mins.isascii() and int(mins) < 60
            and int(hours) * 60 + int(mins) <= DAY):
        raise ValueError(f"{text!r} is not a time like 22:00")
    return int(hours) * 60 + int(mins)


def parse(spec: str) -> Window:
    """The window *spec* names: ``[days ]HH:MM-HH:MM``. ValueError, in
    words a person can act on, when it names none."""
    parts = spec.lower().split()
    if len(parts) not in (1, 2):
        raise ValueError(f"{spec!r} is not like \"fri,sat 22:00-24:00\"")
    days = frozenset(range(7))
    if len(parts) == 2:
        names = parts[0].split(",")
        unknown = [n for n in names if n not in DAYS]
        if unknown:
            raise ValueError(f"{unknown[0]!r} is not a day: use "
                             f"{', '.join(DAYS)}")
        days = frozenset(DAYS.index(n) for n in names)
    start, dash, end = parts[-1].partition("-")
    if not dash:
        raise ValueError(f"{parts[-1]!r} is not like 22:00-24:00")
    first, last = _minutes(start), _minutes(end)
    if first == DAY or first == last:
        raise ValueError(f"{parts[-1]!r} is no window: a whole day is "
                         f"00:00-24:00")
    return Window(days, first, last)


def is_open(windows: Iterable[Window], when: datetime) -> bool:
    """Is *when* in one of *windows*? Always, when there is none."""
    windows = list(windows)
    minute, day = when.hour * 60 + when.minute, when.weekday()
    for w in windows:
        if w.start < w.end:
            if day in w.days and w.start <= minute < w.end:
                return True
        elif (day in w.days and minute >= w.start) or (
                (day - 1) % 7 in w.days and minute < w.end):
            return True
    return not windows


def next_open(windows: Iterable[Window], when: datetime) -> datetime:
    """The first moment from *when* on that one of *windows* is open."""
    windows = list(windows)
    if is_open(windows, when):
        return when
    midnight = when.replace(hour=0, minute=0, second=0, microsecond=0)
    return min(midnight + timedelta(days=k, minutes=w.start)
               for k in range(8) for w in windows
               if (when.weekday() + k) % 7 in w.days
               and midnight + timedelta(days=k, minutes=w.start) > when)
