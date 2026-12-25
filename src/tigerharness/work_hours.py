"""Work hours: when a team's unattended work may run.

Teams that share one Claude plan can take turns: each may set its own
hours (``tigerharness journal hours``), days and times of the computer's
own clock and time zone, past midnight too. None set: any time. Outside
them the team's drives and workers start nothing, and a running one makes
the same safe stop as at a usage line: both go through
:func:`tigerharness.usage_guard.why_paused` and its pause file, so what
holds for a usage pause (no claim lost, never a chat a person opened)
holds here. Quiet hours are planned, so nothing is posted about them.

The file, :data:`FILE` in the journal, is ``{"hours": ["mon-fri
22:00-07:00", ...], "anyway_until": <epoch seconds>}``; the second key
is there only after ``journal hours --anyway``, which lets the team work
now, once, until its hours next begin. A drive can write the journal, so
the file is read and written as the usage lines' is, and nothing printed
from it is its own text: only days and times this module understood.
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from . import usage_guard
from ._logging import ALSO_PRINTED

if TYPE_CHECKING:
    from .journal.paths import JournalPaths

log = logging.getLogger("tigerharness.work_hours")

FILE = "work-hours.json"
DAY_NAMES = ("monday", "tuesday", "wednesday", "thursday", "friday",
             "saturday", "sunday")
DAYS = tuple(name[:3] for name in DAY_NAMES)
_EVERY = frozenset(range(7))
_DAY_WORDS = {
    **{word: frozenset({i}) for i, name in enumerate(DAY_NAMES)
       for word in (name, f"{name}s", name[:3])},
    "tues": frozenset({1}), "thur": frozenset({3}), "thurs": frozenset({3}),
    **dict.fromkeys(("day", "days", "daily", "everyday"), _EVERY),
    **dict.fromkeys(("weekday", "weekdays"), frozenset(range(5))),
    **dict.fromkeys(("weekend", "weekends"), frozenset({5, 6})),
}
EXAMPLE = ("Say them like `mon-fri 22:00-07:00 sat,sun 08:00-12:00` "
           "(24-hour clock; no days: every day)")


@dataclass(frozen=True)
class Range:
    """From *start* to *end*, in minutes after midnight, on each of *days*
    (0 is Monday). An *end* at or before *start* is the next day's: the
    range belongs to the day it starts on."""

    days: frozenset[int]
    start: int
    end: int

    def __str__(self) -> str:
        return (f"{_days_text(self.days)} {_clock(self.start)}-"
                f"{_clock(self.end)}")


@dataclass(frozen=True)
class Hours:
    """A team's hours (none: any time), and until when it works anyway
    (epoch seconds; 0: it does not)."""

    ranges: tuple[Range, ...] = ()
    anyway_until: float = 0.0

    def __str__(self) -> str:
        return ", ".join(map(str, self.ranges))


def _clock(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _days_text(days: frozenset[int]) -> str:
    """*days* as :func:`parse` reads them, in short."""
    if days == _EVERY:
        return "every day"
    first, last = min(days), max(days)
    if last - first >= 2 and len(days) == last - first + 1:
        return f"{DAYS[first]}-{DAYS[last]}"
    return ",".join(DAYS[day] for day in sorted(days))


# ---------------------------------------------------------------- as typed


def parse(text: str) -> tuple[Range, ...]:
    """The hours a person typed (:data:`EXAMPLE`); ValueError says what is
    not understood. Days count for the times after them."""
    words = text.lower().replace("–", "-").replace(",", " ").split()
    # "22:00 to 07:00" and "22:00 - 07:00" are "22:00-07:00".
    words = " ".join("-" if word == "to" else word for word in words
                     if word not in ("and", "every")).replace(
                         " -", "-").replace("- ", "-").split()
    ranges: list[Range] = []
    days: frozenset[int] = frozenset()
    timed = False  # whether the days so far have had their times
    for word in words:
        if word[0].isdigit():
            ranges.append(Range(days or _EVERY, *_times(word)))
            timed = True
        else:
            days = _days(word) | (frozenset() if timed else days)
            timed = False
    if not ranges:
        raise ValueError(f"no times given. {EXAMPLE}")
    if not timed:
        raise ValueError(f"the last days have no times after them. {EXAMPLE}")
    return tuple(ranges)


def _days(word: str) -> frozenset[int]:
    """One day, a name for some (``weekends``), or a run (``fri-mon``)."""
    if word in _DAY_WORDS:
        return _DAY_WORDS[word]
    first, _, last = word.partition("-")
    ends = _DAY_WORDS.get(first, _EVERY), _DAY_WORDS.get(last, _EVERY)
    if any(len(end) != 1 for end in ends):
        raise ValueError(f"{word!r} is no day. {EXAMPLE}")
    (a,), (b,) = ends
    return frozenset((a + i) % 7 for i in range((b - a) % 7 + 1))


def _times(word: str) -> tuple[int, int]:
    start, _, end = word.partition("-")
    a, b = _minutes(start), _minutes(end)
    if start.endswith(("am", "pm")) != end.endswith(("am", "pm")):
        a = None  # "1-5pm": is 1 in the night, or at noon?
    if a is None or b is None or a == 24 * 60:
        raise ValueError(f"{word!r} is no time range. {EXAMPLE}")
    if a == b:
        raise ValueError(f"{word!r} starts and ends at the same time; a "
                         f"whole day is 00:00-24:00")
    return a, b


def _minutes(text: str) -> int | None:
    """``7:30``, ``7`` or ``7am`` as minutes after midnight, to 24:00;
    else None."""
    half = text[-2:] if text.endswith(("am", "pm")) else ""
    text = text.removesuffix(half)
    hour, colon, minute = text.partition(":")
    if not colon:
        minute = "00"
    if not (text.isascii() and hour.isdigit() and minute.isdigit()
            and len(hour) <= 2 and len(minute) == 2 and int(minute) < 60):
        return None
    if half:
        if not 1 <= int(hour) <= 12:
            return None
        hour = str(int(hour) % 12 + (12 if half == "pm" else 0))
    total = int(hour) * 60 + int(minute)
    return total if total <= 24 * 60 else None


# ---------------------------------------------------------------- the file


def read(paths: "JournalPaths") -> Hours:
    """The team's hours; none when it has no file. Raises
    :class:`usage_guard.LineError`, in fixed words, for a file that cannot
    be read or holds anything else: a typo must not silently let the team
    work at any time."""
    path = paths.root / FILE
    fix = (f"Fix it, or run `tigerharness journal --journal-dir {paths.root} "
           f"hours` with the hours, or `none`, to write it again.")
    try:
        data = usage_guard._json_object(usage_guard._read_small(path))
        if not {"hours"} <= set(data) <= {"hours", "anyway_until"}:
            raise ValueError("other keys")
        ranges = tuple(one for text in data["hours"] for one in parse(text))
        until = float(data.get("anyway_until", 0))
        if not ranges or not 0 <= until <= usage_guard._LATEST:
            raise ValueError("no hours, or no time")
        return Hours(ranges, until)
    except FileNotFoundError:
        return Hours()
    except usage_guard.LineError as exc:
        raise usage_guard.LineError(
            f"this team's work hours file {path} {exc}. {fix}") from None
    except (ValueError, TypeError, AttributeError, OverflowError):
        raise usage_guard.LineError(
            f'this team\'s work hours file {path} must hold {{"hours": '
            f'["mon-fri 22:00-07:00"]}}, with one or more such ranges. {fix}'
        ) from None


def write(paths: "JournalPaths", hours: Hours) -> None:
    """Make *hours* the team's; with no ranges, delete the file. Written
    as :func:`usage_guard.write_team_lines` writes. Raises ValueError for
    more than its reader takes, OSError when it cannot be written."""
    body = json.dumps({"hours": [str(one) for one in hours.ranges],
                       **({"anyway_until": hours.anyway_until}
                          if hours.anyway_until else {})}) + "\n"
    if len(body) > usage_guard.TEAM_FILE_MAX:
        raise ValueError("too many ranges")
    folder = usage_guard._journal_folder(paths)
    try:
        if hours.ranges:
            usage_guard._replace_in(folder, FILE, body)
        else:
            try:
                os.unlink(FILE, dir_fd=folder)
            except FileNotFoundError:
                pass
    finally:
        os.close(folder)
    log.warning("work hours: this team's are now %s%s", hours or "any time",
                f", and it works anyway until {_at(hours.anyway_until)}"
                if hours.anyway_until else "", extra=ALSO_PRINTED)


# ---------------------------------------------------------------- the clock


def _spans(hours: Hours, now: datetime) -> list[tuple[datetime, datetime]]:
    """Each range's start and end, as the wall clock shows them, from the
    day before *now* to a week after it, the earliest first."""
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    spans = []
    for ahead in range(-1, 9):
        day = midnight + timedelta(days=ahead)
        for one in hours.ranges:
            if day.weekday() in one.days:
                end = one.end + (24 * 60 if one.end <= one.start else 0)
                spans.append((day + timedelta(minutes=one.start),
                              day + timedelta(minutes=end)))
    return sorted(spans)


def _epoch(at: datetime, now: float) -> float:
    """The wall clock's *at*, after *now*, as epoch seconds: in the hour
    that comes twice when summer time ends, its second time if the first
    is over."""
    stamp = at.timestamp()
    return stamp if stamp > now else at.replace(fold=1).timestamp()


def opens_at(hours: Hours, now: float) -> float | None:
    """When the hours begin again (epoch seconds), or None inside them
    (or with none set)."""
    local = datetime.fromtimestamp(now).replace(fold=0)
    spans = _spans(hours, local)
    if not spans or any(start <= local < end for start, end in spans):
        return None
    return _epoch(min(start for start, _ in spans if start > local), now)


def _closes_at(hours: Hours, now: float) -> float | None:
    """When the hours that hold *now* end; None for a week or more."""
    local = until = datetime.fromtimestamp(now).replace(fold=0)
    for start, end in _spans(hours, local):
        if start <= until < end:
            until = end
    return (None if until - local >= timedelta(days=7)
            else _epoch(until, now))


def closed(paths: "JournalPaths", now: float) -> tuple[str, float] | None:
    """Why the team's unattended work waits for its hours, for a sentence,
    and until when (epoch seconds); None when it does not. Raises
    :class:`usage_guard.LineError` as :func:`read` does."""
    hours = read(paths)
    opens = opens_at(hours, now)
    if opens is None or now < hours.anyway_until:
        return None
    return (f"it is outside this team's work hours ({hours}), which begin "
            f"again {_at(opens)}", opens)


def _at(when: float) -> str:
    return time.strftime("%a %H:%M %Z", time.localtime(when))


def status_line(paths: "JournalPaths", now: float) -> str:
    """The team's hours and how they stand, or "" with none set. Raises
    :class:`usage_guard.LineError`."""
    hours = read(paths)
    if not hours.ranges:
        return ""
    opens = opens_at(hours, now)
    if opens is None:
        closes = _closes_at(hours, now)
        stands = ("inside them now" if closes is None else
                  f"inside them now, until {_at(closes)}")
    elif now < hours.anyway_until:
        stands = (f"outside them now, but it works anyway until "
                  f"{_at(hours.anyway_until)}")
    else:
        stands = (f"outside them now, so no unattended work runs; it starts "
                  f"again {_at(opens)}")
    return f"work hours:   {hours} ({stands})"
