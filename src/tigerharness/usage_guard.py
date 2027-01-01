"""Usage guard: pause the drives when the AI plan is nearly used up.

The drives of every team on one vendor, and the Operator's own sessions,
draw on one plan with a 5-hour and a weekly limit. When either is used to
**its line** or past it, the team's drives pause, and go on by themselves
once it is below the line again. Each limit's line (:func:`read_lines`) is,
first found:

1. **the team's own**, in its journal (:func:`team_file`,
   ``journal/usage-lines.json``: ``{"5-hour": 40, "weekly": 75}``, either
   alone), written by ``tigerharness journal usage --five-hour N --weekly
   N``. Only code with that command reads it: an older 0.7 build (GitHub's
   ``main`` of 2026-12-10 to 2026-12-20, or an undo) uses the next two, so
   the file never breaks it;
2. **the computer's**, one line for both limits of every team that sets
   none (:func:`line_file`, ``{"pause_at_percent": N}``), written by
   ``tigerharness drive-timer usage N``; its shape is the one that older
   build reads;
3. :data:`DEFAULT_LINE` percent.

**A daily share** (:func:`share_file`, ``journal/daily-share.json``:
``{"percent_a_day": N}``, written by ``journal usage --daily N``; none
unless a team sets one) spreads a team's work over the plan's week. The
week starts seven days before the weekly limit resets, and is cut into
seven days of 24 hours from that moment. On day *d* the team's drives
pause at ``min(weekly line, d x N)``: what nobody used is there the next
day. The reading is the whole plan's, other teams and the Operator's chats
included, so the team with a share steps back for the one without. The
share is part of the weekly :class:`Line`, so that whoever asks
(:meth:`Reading.over`) gets one answer. It has a file of its own, since
released versions refuse a key they do not know in the lines' file: one
that does not know the share just forgets it. A plan that does not say when
its week resets is held by its weekly line alone.

The usage reading is one per vendor for the computer (:func:`usage_file`):
every team on that vendor draws on the same plan, and one at its line never
pauses a team on another (:func:`vendor_of`). Neither command sets a line
when run as typed in a drive or a worker (:func:`refuse_in_drive`): a seat
belt, not a wall.

Every file here is one a drive can write or plant (the journal, and today
``~/.config`` and ``~/.local/state`` too), so each is read by
:func:`_read_small` (never waits, never follows a link in the journal,
size capped, no regex) and written by :func:`_replace_in` (a new file with
a random name, renamed over the old one through the folder's descriptor).
At or past a line:

- **No new drive:** the gate, ``journal due``, skips quietly
  (:func:`why_paused`).
- **Running drives stop** at their next safe point. ``drive-timer
  report``, which runs after every check (so about every ten minutes),
  leaves ``journal/.usage-pause.json`` (:func:`after_check`). The team's
  stop check (:mod:`tigerharness.stop_check`), which runs after each of a
  session's tool calls, reads it and tells a drive to finish its step and
  release its task with work left. Such a task is plain idle: the gate
  holds it back now, and any check after the pause starts it again. No
  task is put in a state somebody has to take it out of.
- **The two agree.** The gate reads the lines and the usage now, the file
  is up to ten minutes old. So the gate, as it lets work start, ends a
  pause the file still holds (:func:`_end_stale`), and new lines do so at
  once (:func:`lines_changed`). Otherwise what starts would be told to
  stop at its first step, and a worker would take it again each minute.

Only drives pause: a session a person opened is theirs to spend.

A team's work hours (:mod:`tigerharness.work_hours`) hold its work back
the same way: :func:`why_paused` says so first, and the pause file is
marked (:attr:`Pause.hours`), so that the stop check gives the right
reason and nothing is posted about a planned pause. Nor is anything about
one that only the daily share asks for (:attr:`Pause.share`).

**A teammate on another vendor** (ADR 0019, section 10) has that vendor's
plan, pause and pause file, against the same lines. A function here that
takes a *vendor* means the team's own by None, and by a name one of the
other vendors its roster uses (:func:`other` makes the one or the other of
a session's vendor); :func:`file_of` names the files.

**The reading** is the ``limits`` answer of the vendor's adapter
(:class:`tigerharness.vendors.answers.Adapter`). Claude's comes from Claude
Code itself, with no prompt and so no tokens, in about a second. It is kept
in :func:`usage_file` for every team on the computer, and reused for
:data:`FRESH_S`; for a caller that asks with its lines (a helper's
reader, ``journal usage``), while it holds that work at one of them, only
for :data:`AT_LINE_S`, so that a limit reset early (before its time)
shows within a minute or two. The answer's shape is not a published
interface: any surprise in it is a failed reading. A vendor that does not
say how far its plan is used pauses no running drive (:func:`_untold`):
``drive-timer status`` says so, and the team is told once. What holds back
new ones is then a cap on the jobs of a day (:mod:`tigerharness.shims.limits`),
which also counts for a vendor that asks for it while its reading fails.

**A failed reading never stops work.** The last good one still counts for
:data:`TRUST_S`, since usage only goes up until its limit resets, so a
network that drops for a minute does not start every drive at 95%. After
that work goes on, and ``drive-timer status`` says why there is no
reading. When none has worked for a while (:meth:`Reading.unreadable`),
the team is told that nothing pauses its drives, and told again once one
does (:func:`tell`): a Claude Code update must not switch the guard off
unseen.
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import secrets
import stat
import time
from dataclasses import asdict, astuple, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Mapping

from . import drive_slots, shims, vendors
from ._logging import ALSO_PRINTED
from .vendors.answers import NotRead

if TYPE_CHECKING:
    from .journal.paths import JournalPaths
    from .vendors.answers import Adapter

log = logging.getLogger("tigerharness.usage_guard")

#: The line when :func:`line_file` does not exist, in percent of a limit.
DEFAULT_LINE = 75
LINE_KEY = "pause_at_percent"
#: How long a reading, or a failure to get one, is reused. Shorter than the
#: drive timer's ten minutes, so each of its checks reads afresh; the
#: watcher's, several in a row perhaps, share one.
FRESH_S = 300.0
#: How long a reading is reused while it holds the work of a caller that
#: gives its lines (:func:`read`) at one of them, and its last try worked:
#: a limit reset early shows within about two minutes, not five. Shorter
#: than a helper's reader's look (a minute and the ask), so each look asks
#: again, and no caller asks more than about once a minute. Asking costs no
#: tokens: a second and one ``claude`` process of about 150 MiB (measured
#: 2026-12-24, Claude Code 2.1.346), which answers from its own copy for
#: about 60 s. Tools that ask that endpoint each 30 to 60 s have been
#: refused with HTTP 429: after a failed try the reading waits
#: :data:`FRESH_S` again. The team's gate and check give no lines, and keep
#: :data:`FRESH_S` (:func:`why_paused`).
AT_LINE_S = 55.0
#: How long the last good reading counts while newer ones fail.
TRUST_S = 3600.0
#: The team is told that the plan cannot be read after this long, and this
#: many tries in a row: a computer that wakes up with no network yet may
#: fail a try hours after the last one.
UNREAD_S = 1800.0
UNREAD_TRIES = 3
#: The limits that count, as people name them: the keys of a team's file,
#: and what every adapter calls them.
NAMES = ("5-hour", "weekly")
#: The ``journal usage`` flag that sets each limit's line, by its name.
FLAGS = {"5-hour": "--five-hour", "weekly": "--weekly"}

#: A team's own lines, in its journal (:func:`team_file`).
TEAM_FILE = "usage-lines.json"
#: A team's daily share of the weekly limit, in its journal
#: (:func:`share_file`), and its one key.
SHARE_FILE = "daily-share.json"
SHARE_KEY = "percent_a_day"
#: The plan's week, for the daily share: plain seconds before its reset, so
#: a day is 24 hours also when the clocks change.
DAY_S = 86400.0
WEEK_DAYS = 7
#: The most a team's file, or the computer's, is read of. A drive can write
#: the journal, so the file may be anything: 4 KiB is ten times what it
#: needs.
TEAM_FILE_MAX = 4096
#: The most the pause file and the shared reading are read of. What this
#: module writes in them is a few hundred bytes: two limits, sentences of
#: fixed words, and why a reading failed; never more than a few KiB, since
#: each text in them is bounded (:data:`WHY_MAX`, :data:`REASON_MAX`).
STATE_FILE_MAX = 65536
#: The most characters kept of why a reading failed (:func:`_printable`):
#: the text may come from a file any team's drive can write, and it reaches
#: Slack, a log line and command output.
REASON_MAX = 200
#: The most characters a pause file's sentence keeps (:class:`Pause`). One
#: this module makes, two limits and their lines, is about 200.
WHY_MAX = 1000
#: The reset times a reading may name (an adapter reads an ISO time): a
#: datetime's years 1 to 9999, and a day either side for its UTC offset.
#: ``time.localtime`` shows each.
_EARLIEST = datetime.min.replace(tzinfo=timezone.utc).timestamp() - 86400
_LATEST = datetime.max.replace(tzinfo=timezone.utc).timestamp() + 86400
#: Where a line comes from (:class:`Line`).
TEAM, COMPUTER, DEFAULT = "team", "computer", "default"

#: Under the journal root while the team's drives are paused. The stop
#: check reads ``until`` and ``why``. This name is the one of the team's own
#: vendor (:func:`file_of`).
PAUSE_FILE = ".usage-pause.json"
#: The workers' leases in the journal (``worker_wait.LEASES``, which
#: imports this module).
LEASES = ".workers"
#: How long the pause file counts. Each check renews it (every ten minutes,
#: unless ``--interval`` says otherwise), so one left by a timer somebody
#: stopped cannot hold a drive for good.
PAUSE_FOR_S = 3 * 3600.0
#: How long after a pause a drive may still let go of its task because of
#: it: the step it had to finish first. Short, or a task that never gets done
#: would keep getting its claims back.
LATELY_S = 1800.0
#: Reset times closer than this are the same one: Claude Code's vary by a
#: second.
SAME_S = 300.0
#: :attr:`Pause.told` once what the team was told of has room again, while
#: its daily share still holds its work back: a time before any other.
TOLD_IS_OVER = -DAY_S


# ---------------------------------------------------------------- the line


class LineError(Exception):
    """The line's file cannot be used. The message says why, and what
    fixes it."""


def line_file() -> Path:
    """The one per-user file that sets the line for every team."""
    return drive_slots._home() / ".config" / "tigerharness" / "usage-line.json"


def check_line(value: object, what: str = "the line") -> int:
    """*value* as a line (or as *what*), or ValueError naming what is
    wrong."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{what} must be a whole number, not {value!r}")
    if not 1 <= value <= 100:
        raise ValueError(f"{what} must be from 1 to 100 percent, not {value}")
    return value


def parse_line(text: str, what: str = "the line") -> int:
    """A line (or *what*) as a person types it: ``75`` or ``75%``."""
    try:
        value = int(text.strip().removesuffix("%"))
    except ValueError:
        raise ValueError(f"{what} must be a whole number, not {text!r}") from None
    return check_line(value, what)


def read_line() -> tuple[int, bool]:
    """``(line, from_file)``: the file's line, or the default when there is
    no file. Raises :class:`LineError` for a file that cannot be read or
    holds anything else: a typo must not silently pick a number. The
    message has fixed words only, as :func:`read_team_lines`' does: a
    drive's shell can write ``~/.config`` today. The file may be a link
    (a person may keep their settings so); what it leads to is read as
    :func:`_read_small` reads anything."""
    path = line_file()
    fix = "Fix it, or run `tigerharness drive-timer usage N` to write it again."
    try:
        data = _json_object(_read_small(path, follow=True))
        if set(data) != {LINE_KEY}:
            raise ValueError("other keys")
        return check_line(data[LINE_KEY]), True
    except FileNotFoundError:
        return DEFAULT_LINE, False
    except LineError as exc:
        raise LineError(f"the usage line {path} {exc}. {fix}") from None
    except ValueError:
        raise LineError(f'the usage line {path} must hold exactly '
                        f'{{"{LINE_KEY}": N}}, N a whole number from 1 to '
                        f'100. {fix}') from None


def write_line(value: int) -> Path:
    """Write *value* as the line and return the file. Raises ValueError for
    a value :func:`check_line` refuses, OSError when it cannot be
    written."""
    _write(line_file(), {LINE_KEY: check_line(value)})
    log.info("usage guard: line set to %d%%", value)
    return line_file()


def _write(path: Path, data: dict[str, Any]) -> None:
    """Write *data* to *path*, a file of this user's own (``~/.config``,
    ``~/.local/state``), making its folder if need be. Through
    :func:`_replace_in`, so a link planted at a temporary name moves
    nothing; the folder itself may be a link, as a person's settings
    folder may."""
    path.parent.mkdir(parents=True, exist_ok=True)
    folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        _replace_in(folder, path.name, json.dumps(data) + "\n")
    finally:
        os.close(folder)


def refuse_in_drive(what: str = "a usage line") -> str:
    """Why this process may not set *what* (a usage line, ``journal
    parallel``, ``drive-timer limit``), or "" when it may. A drive or a
    worker may not (:func:`tigerharness.markers.by_itself`): how much of
    the plan they spend is the Operator's call. A seat belt, not a wall: it
    refuses the command as typed there, by the unit's variable, and stops
    none that means to get around it (``TIGERHARNESS_DRIVE_UNIT=`` before
    the command, or a file written by hand)."""
    from . import markers

    if markers.by_itself():
        return (f"a drive or a worker does not set {what}: how much of the "
                f"{_plan(vendors.DEFAULT_VENDOR)} drives "
                f"and workers spend is for the Operator to decide, in a "
                f"session they opened. Nothing was changed.")
    return ""


# ------------------------------------------------------- a team's own lines


@dataclass(frozen=True)
class Line:
    """One limit's line: *percent*, and where it comes from (*source*:
    :data:`TEAM`, :data:`COMPUTER` or :data:`DEFAULT`). *daily* is the
    team's share of the limit a day (the weekly one's alone), None for
    none."""

    limit: str
    percent: int
    source: str
    daily: int | None = None

    def _days(self, used: "Limit") -> list[tuple[float, int]]:
        """With a share: when each day of the plan's week begins, and the
        percent drives pause at on it. Empty when there is no share, or
        *used*, the limit as read, does not say when it resets."""
        if self.daily is None or used.resets_at is None:
            return []
        start = used.resets_at - WEEK_DAYS * DAY_S
        return [(start + day * DAY_S, min(self.percent, (day + 1) * self.daily))
                for day in range(WEEK_DAYS)]

    def today(self, used: "Limit", now: float) -> tuple[int, float | None]:
        """The percent drives pause at now, and until when that counts
        (None when not told). Before the week's start, as an odd reset time
        puts it, it is day one; after its end, day seven."""
        days = self._days(used)
        if not days:
            return self.percent, used.resets_at
        day = sum(begins <= now for begins, _ in days[1:])
        return days[day][1], [*(begins for begins, _ in days),
                              used.resets_at][day + 1]

    def goes_on(self, used: "Limit") -> float | None:
        """When *used*, a limit at today's line, has room again: on the
        first day whose line is above it, else when it resets (None when
        not told)."""
        return next((begins for begins, percent in self._days(used)
                     if percent > used.percent), used.resets_at)

    def by_share(self, used: "Limit") -> bool:
        """Whether *used*, a limit at today's line, is there for the share
        alone: below the line itself."""
        return used.percent < self.percent


def team_file(paths: "JournalPaths") -> Path:
    """The team's own lines, in its journal."""
    return paths.root / TEAM_FILE


def _team_fix(paths: "JournalPaths") -> str:
    return (f"Fix it, or run `tigerharness journal --journal-dir {paths.root} "
            f"usage --five-hour N --weekly N` to write it again.")


def _read_small(path: Path | str, limit: int = TEAM_FILE_MAX, *,
                follow: bool = False, dir_fd: int | None = None) -> bytes:
    """The bytes of *path*, a regular file of at most *limit* bytes. Never
    waits: a FIFO or a device is refused once open (``O_NONBLOCK``). A link
    is refused at once (``O_NOFOLLOW``), unless *follow*, for a file of a
    person's own settings; then what it leads to must be a regular file
    too. A relative *path* is in the folder open as *dir_fd*, when given.
    Raises FileNotFoundError when there is none, :class:`LineError` with
    fixed words for anything else."""
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC
    if not follow:
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags, dir_fd=dir_fd)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise LineError(f"cannot be opened ({exc.strerror})") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise LineError("is not a regular file")
        raw = b""
        while chunk := os.read(fd, limit + 1 - len(raw)):
            raw += chunk
            if len(raw) > limit:
                raise LineError(f"is larger than {limit} bytes")
        return raw
    except OSError as exc:
        raise LineError(f"cannot be read ({exc.strerror})") from None
    finally:
        os.close(fd)


def _json_object(raw: bytes) -> dict[str, Any]:
    """One JSON object from *raw*, or ValueError. No regex reads the text:
    :meth:`json.JSONDecoder.raw_decode` scans it in C, after a plain
    ``strip``."""
    text = raw.decode("utf-8").strip(" \t\r\n")
    try:
        data, end = json.JSONDecoder().raw_decode(text)
    except RecursionError:
        raise ValueError("nested too deep") from None
    if end != len(text) or not isinstance(data, dict):
        raise ValueError("not one JSON object")
    return data


def _parse_team(raw: bytes) -> dict[str, int]:
    """A team's lines from its file's bytes, or ValueError."""
    data = _json_object(raw)
    if not set(data) <= set(NAMES):
        raise ValueError("an unknown key")
    return {name: check_line(data[name]) for name in NAMES if name in data}


def read_team_lines(paths: "JournalPaths") -> dict[str, int]:
    """The team's own lines, by limit name (see :data:`NAMES`); none when
    it has no file. Raises :class:`LineError` for a file that cannot be
    read or holds anything else. The message has fixed words only, never
    what the file holds: a drive can write it, and the message reaches the
    Operator's DM and the output an agent reads."""
    path = team_file(paths)
    try:
        lines = _parse_team(_read_small(path))
    except FileNotFoundError:
        return {}
    except LineError as exc:
        raise LineError(f"this team's usage lines file {path} {exc}. "
                        f"{_team_fix(paths)}") from None
    except ValueError:
        raise LineError(
            f'this team\'s usage lines file {path} must hold one JSON object '
            f'with "5-hour", "weekly" or both, each a whole number from 1 to '
            f'100 (say {{"5-hour": 40, "weekly": 75}}). {_team_fix(paths)}'
        ) from None
    return lines


def read_lines(paths: "JournalPaths") -> dict[str, Line]:
    """The line of each limit for the team of *paths*, by limit name in
    :data:`NAMES`' order: its own, else the computer's, else the default;
    the weekly one with the team's daily share. The computer's file is read
    only for a limit the team sets no line for. Raises :class:`LineError` as
    :func:`read_team_lines`, :func:`read_share` and :func:`read_line` do."""
    own = read_team_lines(paths)
    share = read_share(paths)
    lines = {name: Line(name, own[name], TEAM) for name in NAMES if name in own}
    if len(lines) < len(NAMES):
        line, from_file = read_line()
        for name in NAMES:
            lines.setdefault(name, Line(name, line,
                                        COMPUTER if from_file else DEFAULT))
    lines["weekly"] = replace(lines["weekly"], daily=share)
    return {name: lines[name] for name in NAMES}


def share_file(paths: "JournalPaths") -> Path:
    """The team's daily share of the weekly limit, in its journal."""
    return paths.root / SHARE_FILE


def read_share(paths: "JournalPaths") -> int | None:
    """The percent of the weekly limit the team may use a day, None when it
    set no share. Raises :class:`LineError`, in fixed words, for a file that
    cannot be read or holds anything else, as :func:`read_team_lines`
    does."""
    path = share_file(paths)
    fix = (f"Fix it, or run `tigerharness journal --journal-dir {paths.root} "
           f"usage --daily N` (or `--daily none`) to write it again.")
    try:
        data = _json_object(_read_small(path))
        if set(data) != {SHARE_KEY}:
            raise ValueError("other keys")
        return check_line(data[SHARE_KEY])
    except FileNotFoundError:
        return None
    except LineError as exc:
        raise LineError(f"this team's daily share file {path} {exc}. "
                        f"{fix}") from None
    except ValueError:
        raise LineError(f'this team\'s daily share file {path} must hold '
                        f'exactly {{"{SHARE_KEY}": N}}, N a whole number from '
                        f'1 to 100. {fix}') from None


def write_share(paths: "JournalPaths", value: int | None) -> Path:
    """Make *value* the team's daily share and return the file; None deletes
    it. Written, and raising, as :func:`write_team_lines`."""
    body = {} if value is None else {SHARE_KEY: check_line(value)}
    _write_own(paths, SHARE_FILE, body)
    path = share_file(paths)
    log.warning("usage guard: this team's daily share of the weekly limit is "
                "now %s, in %s", "none" if value is None else f"{value}%",
                path, extra=ALSO_PRINTED)
    return path


def write_team_lines(paths: "JournalPaths", lines: Mapping[str, int]) -> Path:
    """Make *lines* the team's own lines and return the file; with none
    left, delete it, so that the computer's line counts again. Raises
    ValueError for a name or value it does not take, OSError when there is
    no journal (none is made) or the file cannot be written."""
    if not set(lines) <= set(NAMES):
        raise ValueError(f"a team's usage lines are named {' and '.join(NAMES)}")
    body = {name: check_line(lines[name]) for name in NAMES if name in lines}
    path = team_file(paths)
    _write_own(paths, TEAM_FILE, body)
    log.warning("usage guard: this team's own usage lines are now %s, in %s",
                ", ".join(f"{name} {body[name]}%" for name in body) or "none",
                path, extra=ALSO_PRINTED)
    return path


def _write_own(paths: "JournalPaths", name: str, body: dict[str, int]) -> None:
    """Write *body* as the team's file *name*, or delete that with nothing
    in it. A drive can write the journal, so a link it swapped in must move
    nothing: the journal folder is opened once, without following a link,
    and the temporary file is made (``O_EXCL``, never ``O_TRUNC``), renamed
    over the file and deleted through that descriptor."""
    folder = _journal_folder(paths)
    try:
        if body:
            _replace_in(folder, name, json.dumps(body) + "\n")
        else:
            try:
                os.unlink(name, dir_fd=folder)
            except FileNotFoundError:
                pass
    finally:
        os.close(folder)


def _journal_folder(paths: "JournalPaths") -> int:
    """The journal folder, open to write in through its descriptor. A
    drive can write the journal, so one swapped for a link is refused
    (``O_NOFOLLOW``), and no journal is made: FileNotFoundError."""
    try:
        return os.open(paths.root, os.O_RDONLY | os.O_DIRECTORY
                       | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        raise FileNotFoundError(f"there is no journal at {paths.root}") from None


def _replace_in(folder: int, name: str, text: str) -> None:
    """Write *text* as *name* in the folder open as *folder*: a new file
    with a random name (``O_EXCL``, so never one somebody planted, and
    never ``O_TRUNC``), then a rename over the old one. A link at either
    name moves nothing: the rename replaces the link itself."""
    tmp = f".{name}.{secrets.token_hex(8)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                 | os.O_CLOEXEC, 0o644, dir_fd=folder)
    try:
        try:
            data = text.encode("utf-8")
            while data:
                data = data[os.write(fd, data):]
        finally:
            os.close(fd)
        os.replace(tmp, name, src_dir_fd=folder, dst_dir_fd=folder)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp, dir_fd=folder)
        raise


# ---------------------------------------------------------------- the vendor


def vendor_of(paths: "JournalPaths") -> str:
    """The vendor whose plan the drives of the team of *paths* use."""
    return vendors.of_drives(paths.root.parent).name


def file_of(name: str, vendor: str | None) -> str:
    """The name of *vendor*'s own of a file that a journal keeps once per
    vendor, *name* being the team's own vendor's (None): hooks and open
    workers know that one. ``.usage-pause.json`` is
    ``.usage-pause-chatgpt.json`` for a teammate on that vendor."""
    if vendor is None:
        return name
    bare = name.removesuffix(".json")
    return f"{bare}-{vendor}{name[len(bare):]}"


def other(paths: "JournalPaths", vendor: str | None) -> str | None:
    """*vendor* when it is another than the team's own and its roster gives
    it to a teammate, else None: the team's own is what counts then, also
    for a session of a vendor the roster does not use."""
    found = vendors.others(paths.root.parent)
    if isinstance(found, vendors.NoTool):  # never the team's file for it
        return None if vendor in (None, vendor_of(paths)) else vendor
    return vendor if any(vendor == each.name for each in found) else None


def plans(paths: "JournalPaths") -> list[str | None]:
    """Each vendor whose plan the team's work uses, the team's own (None)
    first."""
    found = vendors.others(paths.root.parent)
    return [None, *([] if isinstance(found, vendors.NoTool) else
                    [each.name for each in found])]


def for_each_plan(paths: "JournalPaths",
                  do: Callable[[str | None], None]) -> None:
    """*do* for each of :func:`plans`. One that fails keeps no other from
    its turn; the first error is raised once all had theirs."""
    failed: Exception | None = None
    for vendor in plans(paths):
        try:
            do(vendor)
        except Exception as exc:
            failed = failed or exc
    if failed is not None:
        raise failed


def named(paths: "JournalPaths") -> dict[str, str]:
    """What a file of the team's own vendor says of whose it is: nothing
    when the team has one vendor, so the file is as it always was. With
    more, the vendor: another's session must not take it for its own, nor
    must a team that moved to another vendor since."""
    return {"vendor": vendor_of(paths)} if len(plans(paths)) > 1 else {}


def _plan(vendor: str) -> str:
    """*vendor*'s plan, for a sentence: "Claude plan"."""
    adapter = vendors.adapter(vendor)
    return f"{adapter.plan or adapter.title} plan"


# ---------------------------------------------------------------- the reading


@dataclass(frozen=True)
class Limit:
    """One limit of the plan: how much of it is used, and when that starts
    from zero again (epoch seconds; None when not told)."""

    name: str
    percent: float
    resets_at: float | None = None

    def used(self) -> str:
        return f"{self.percent:g}% of its {self.name} limit"

    def shown(self, now: float) -> str:
        if self.resets_at is not None and self.resets_at <= now:
            return f"{self.name} has reset since"
        return f"{self.name} {self.percent:g}%{self.resets()}"

    def resets(self, what: str = "resets") -> str:
        """When it resets (or *what* happens), for a sentence; "" when not
        told, or for a time this computer's calendar does not hold
        (:func:`last` keeps none)."""
        at = "" if self.resets_at is None else _at(self.resets_at)
        return f" ({what} {at})" if at else ""


def _at(when: float) -> str:
    """*when* on this computer's clock, for a sentence; "" for a time its
    calendar does not hold."""
    try:
        # To the nearest minute: Claude Code says 08:29:59.8 for 08:30.
        return time.strftime("%a %H:%M %Z", time.localtime(when + 30))
    except (OverflowError, OSError, ValueError):
        return ""


@dataclass(frozen=True)
class Reading:
    """The last good reading (*limits*, at *read_at*) and the last try at
    one (*tried_at*; *error* says why it failed, "" when it did not).
    *failures* counts the tries that failed since the last good one, and
    *failing_since* is when the first of them did. Times are epoch
    seconds, 0 for never."""

    tried_at: float = 0.0
    error: str = ""
    read_at: float = 0.0
    limits: tuple[Limit, ...] = ()
    failures: int = 0
    failing_since: float = 0.0

    def trusted(self, now: float) -> bool:
        """Whether the last good reading is young enough to count
        (:data:`TRUST_S`)."""
        return 0 <= now - self.read_at < TRUST_S

    def current(self, now: float) -> list[Limit]:
        """The limits this still says something about: none once it is old
        (:meth:`trusted`), and none that has reset since."""
        if not self.trusted(now):
            return []
        return [w for w in self.limits if w.resets_at is None or w.resets_at > now]

    def over(self, lines: Mapping[str, Line], now: float) -> list[Limit]:
        """The limits used to their line (*lines*, by limit name) or past
        it, the line being today's where there is a daily share. A limit
        with no line is never over. Nothing else decides this."""
        return [w for w in self.current(now) if w.name in lines
                and w.percent >= lines[w.name].today(w, now)[0]]

    def unreadable(self) -> bool:
        """Whether the plan has been unreadable long enough to say so."""
        return (self.failures >= UNREAD_TRIES
                and self.tried_at - self.failing_since >= UNREAD_S)


def usage_file(vendor: str = vendors.DEFAULT_VENDOR) -> Path:
    """Where the last reading of *vendor*'s plan is kept, for every team of
    this user. The default vendor's keeps the name and the shape it had
    before there were others: older code, another team's install say, reads
    and writes the same file."""
    of = "" if vendor == vendors.DEFAULT_VENDOR else f"-{vendor}"
    return (drive_slots._home() / ".local" / "state" / "tigerharness"
            / f"plan-usage{of}.json")


def last(path: Path | None = None) -> Reading:
    """The reading on file (at *path*, else :func:`usage_file`); an empty
    one when there is none or it cannot be read. Every team's drives can
    write the file, so only what :func:`read` itself could have written
    is kept (:func:`_kept`): times that are numbers, and why it failed
    only as :func:`_printable` makes it. A record with a time that is not
    a number (``1e400`` reads as infinity) counts as none."""
    try:
        data = _json_object(_read_small(path or usage_file(), STATE_FILE_MAX))
        times = (float(data["tried_at"]), float(data["read_at"]),
                 # Not in a record an earlier version left.
                 float(data.get("failing_since", 0)))
        if not all(map(math.isfinite, times)):
            raise ValueError("a time that is not a number")
        return Reading(times[0], _printable(_text(data["error"]), REASON_MAX),
                       times[1], _kept(data["limits"]),
                       int(data.get("failures", 0)), times[2])
    except (OSError, LineError, ValueError, KeyError, TypeError,
            OverflowError, RecursionError):
        return Reading()


def _kept(limits: Any) -> tuple[Limit, ...]:
    """The limits of a reading on file worth keeping: only those named in
    :data:`NAMES`, so no other name reaches a pause's sentence, a drive's
    hook message or Slack; the first of each, as a real reading has one,
    so no sentence grows with copies; and only with a percent that is a
    number and a reset time a calendar holds, so each can be shown.
    Raises as :func:`last` catches for an entry that is no limit."""
    kept: dict[str, Limit] = {}
    for name, percent, resets_at in limits:
        if name not in NAMES or name in kept:
            continue
        percent = float(percent)
        resets_at = None if resets_at is None else float(resets_at)
        if math.isfinite(percent) and (resets_at is None
                                       or _EARLIEST <= resets_at <= _LATEST):
            kept[name] = Limit(name, percent, resets_at)
    return tuple(kept.values())


def _text(value: Any) -> str:
    """*value*, which only text may be: what this module writes there is
    always a string. Raises TypeError for anything else. ``str()`` would
    print a list too, and whether a deep one overflows depends on the
    Python and its stack, so no file is read as one."""
    if not isinstance(value, str):
        raise TypeError(f"text expected, not {type(value).__name__}")
    return value


def _printable(text: str, limit: int) -> str:
    """*text*, cut to *limit* characters, with each that is not printable
    made a space (a newline, a line separator) or ``?`` (a control
    character, the escape that starts a terminal's codes, an invisible
    one). For text from a file a drive can write: it must not move a
    terminal's cursor, start a new line in a log or a Slack line, or go on
    for pages."""
    return "".join(c if c.isprintable() else " " if c.isspace() else "?"
                   for c in text[:limit])


def _untold(vendor: str, now: float) -> Reading | None:
    """The reading of a plan whose vendor does not say how far it is used
    (ADR 0019): never a pause, and at once worth telling the team
    (:meth:`Reading.unreadable`). None for any other vendor. Never kept in a
    file."""
    adapter = vendors.adapter(vendor)
    if adapter.limits is not None:
        return None
    return Reading(tried_at=now, failures=UNREAD_TRIES, error=(
        f"{adapter.title} does not say how far its plan is used"))


def read(now: float | None = None, *, caller_says_why: bool = False,
         lines: Mapping[str, Line] | None = None,
         vendor: str = vendors.DEFAULT_VENDOR) -> Reading:
    """How far *vendor*'s plan is used: the reading on file while it is fresh
    (:data:`FRESH_S`; :data:`AT_LINE_S` while it is at or past one of the
    caller's *lines*, by limit name, and its last try worked), else a new
    one. Never raises. A caller that prints the reading's error itself
    passes *caller_says_why*, so that the console shows it once
    (:data:`tigerharness._logging.ALSO_PRINTED`)."""
    now = time.time() if now is None else now
    untold = _untold(vendor, now)
    if untold is not None:
        return untold
    path = usage_file(vendor)
    reading = last(path)
    held = bool(lines) and not reading.error and bool(reading.over(lines, now))
    if 0 <= now - reading.tried_at < (AT_LINE_S if held else FRESH_S):
        return reading
    try:
        reading = Reading(tried_at=now, read_at=now, limits=shims.answer(
            vendors.adapter(vendor), "limits")())
    except Exception as exc:  # whatever it answers must not stop work
        why = _printable(str(exc) if isinstance(exc, NotRead)
                         else f"{vendors.VENDOR_CLIS[vendor]}'s answer is "
                              f"not understood ({exc!r})",
                         REASON_MAX)
        log.warning("usage guard: cannot read the plan usage: %s", why,
                    extra=ALSO_PRINTED if caller_says_why else None)
        since = reading.failing_since if reading.failures else now
        reading = replace(reading, tried_at=now, error=why,
                          failures=reading.failures + 1,
                          failing_since=min(since, now))
    try:
        _write(path, {**asdict(reading), "limits": [
            astuple(w) for w in reading.limits]})
    except OSError as exc:
        log.warning("usage guard: cannot save the reading: %s", exc)
    return reading


# ---------------------------------------------------------------- pausing


def _why(over: list[Limit], lines: Mapping[str, Line], vendor: str,
         now: float) -> str:
    """Each limit *over* its line, and that line; for one at the team's
    daily share, that, and when work goes on: fixed words and numbers only,
    since the sentence reaches a drive's hook message."""
    def line(w: Limit) -> str:
        its = lines[w.name]
        if not its.by_share(w):
            return f"{its.percent}% of the {w.name} limit"
        return (f"{its.today(w, now)[0]}% of the {w.name} limit today (this "
                f"team's share: {its.daily}% a day)")

    ends = (_goes_on(over, lines)
            if any(lines[w.name].by_share(w) for w in over) else 0.0)
    return (f"the {_plan(vendor)} is at "
            + " and ".join(w.used() + w.resets() for w in over)
            + "; drives pause at " + " and ".join(map(line, over))
            + (f", and go on {_at(ends)} at the earliest" if ends else ""))


def _goes_on(over: list[Limit], lines: Mapping[str, Line]) -> float:
    """When the last of the limits *over* their lines has room again; 0
    when one does not say when it resets."""
    ends = [lines[w.name].goes_on(w) for w in over]
    return 0.0 if None in ends else max(ends)  # type: ignore[type-var]


def _look(paths: "JournalPaths", now: float, vendor: str,
          ) -> tuple[Reading, dict[str, Line], list[Limit]]:
    """*vendor*'s reading, the lines of the team of *paths*, and the limits
    used to them: what the gate and the check after it both go by. Raises
    :class:`LineError` as :func:`read_lines` does."""
    lines = read_lines(paths)
    # At a line too, a reading is kept FRESH_S, not AT_LINE_S: each worker's
    # wait asks this every minute, a team may sit at its weekly line for
    # days, and a reading the endpoint refuses for an hour lets drives
    # start (TRUST_S), so asking more often would be a risk, not only a
    # cost. The timer's checks are ten minutes apart, and `journal usage`
    # asks sooner, for the team's next check too.
    reading = read(now, vendor=vendor)
    return reading, lines, reading.over(lines, now)


def why_paused(paths: "JournalPaths", now: float | None = None,
               vendor: str | None = None) -> str:
    """Why no drive of the team of *paths* on *vendor* may start now, or ""
    when one may: outside its work hours, or the plan is used to a line. Raises
    :class:`LineError` as :func:`read_lines` does, and for a work hours
    file that cannot be used. A pause file that still says otherwise when
    the hours and the plan hold nothing back is ended (:func:`_end_stale`)."""
    return held_back(paths, now, vendor)[0]


def held_back(paths: "JournalPaths", now: float | None = None,
              vendor: str | None = None) -> tuple[str, bool]:
    """:func:`why_paused`, and whether the team's daily share alone holds
    its work back: that is planned, and nobody gets a message about it."""
    from . import work_hours

    now = time.time() if now is None else now
    closed = work_hours.closed(paths, now)
    if closed:
        return closed[0], False
    vendor = vendor or vendor_of(paths)
    reading, lines, over = _look(paths, now, vendor)
    if over:
        return _why(over, lines, vendor, now), _share_alone(over, lines)
    _end_stale(paths, reading, now, vendor)
    from .shims import limits as jobs

    # Nothing says how far the plan is used: a cap on jobs, for a vendor
    # that has one. It holds new ones back, and stops none that runs.
    return ("" if reading.current(now)
            else jobs.why(vendors.adapter(vendor), now)), False


def _share_alone(over: list[Limit], lines: Mapping[str, Line]) -> bool:
    """Whether none of the limits *over* is at its line itself, only at the
    team's share for today."""
    return all(lines[w.name].by_share(w) for w in over)


@dataclass(frozen=True)
class Pause:
    """A team's pause file. *why* is a sentence: why its drives pause, or
    how the plan stands since they do not. Drives are asked to stop before
    *until*. *ends* is when the limits behind it have room again: their
    reset, or the day the team's daily share allows more (0 when not told),
    and *told* what that was when the team was last told of a pause, None
    once it has been told that work goes on. *unread* is why the plan
    cannot be read, once that is worth telling, and "" while it can;
    *unread_told* is whether the team was told so last. *hours*: the pause
    is the end of the team's work hours, not the plan's. *share*: only the
    team's daily share asks for it. Both are planned, so nobody is told.
    *line_ends*: the share is one part of it, and a limit at its own line
    another: when that part ends, as *ends* says it, and the only part that
    is told; None when there are not both.

    Its texts are bounded when it is made (:func:`_printable`, to
    :data:`WHY_MAX` and :data:`REASON_MAX`), whatever the reading or an old
    file held: written out, it is a few KiB at most, far under what its
    reader takes (:data:`STATE_FILE_MAX`)."""

    paused: bool = False
    why: str = ""
    until: float = 0.0
    ends: float = 0.0
    told: float | None = None
    unread: str = ""
    unread_told: bool = False
    hours: bool = False
    share: bool = False
    line_ends: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "why", _printable(self.why, WHY_MAX))
        object.__setattr__(self, "unread", _printable(self.unread, REASON_MAX))

    def idle(self) -> bool:
        """Whether nothing here is left for a check to take back or tell."""
        return not (self.paused or self.told is not None
                    or bool(self.unread) != self.unread_told)

    def shared(self) -> bool:
        """Whether the team's daily share is any part of what asks for
        it."""
        return self.share or self.line_ends is not None


def _load_pause(paths: "JournalPaths", vendor: str | None = None) -> Pause:
    """The team's pause file for *vendor*; no pause when there is none to
    read, or it says it is another vendor's (:func:`named`). A drive
    can write the journal, so the file may be a FIFO, a link, huge or
    nonsense: each counts as no pause, as no file does, read the way
    :func:`_read_small` reads (never waiting, never following a link). The
    next check with something to keep there (a pause, or a plan that
    cannot be read) writes a good one over it; until then none is
    needed."""
    try:
        data = _json_object(_read_small(paths.root / file_of(
            PAUSE_FILE, vendor), STATE_FILE_MAX))
        if "vendor" in data and data["vendor"] != (vendor or vendor_of(paths)):
            return Pause()
        told, line_ends = data["told"], data.get("line_ends")
        return Pause(bool(data["paused"]), _text(data["why"]),
                     float(data["until"]), float(data["ends"]),
                     None if told is None else float(told),
                     # Not in a file an earlier version left.
                     _text(data.get("unread") or ""),
                     bool(data.get("unread_told")),
                     bool(data.get("hours")), bool(data.get("share")),
                     None if line_ends is None else float(line_ends))
    except (OSError, LineError, ValueError, KeyError, TypeError,
            OverflowError, RecursionError):
        return Pause()


def _pause_text(paths: "JournalPaths", pause: Pause,
                vendor: str | None) -> str:
    said = asdict(pause)
    if not pause.shared():  # the file is as it was before there was one
        del said["share"], said["line_ends"]
    return json.dumps({**said, **({} if vendor else named(paths))}) + "\n"


def _save_pause(paths: "JournalPaths", pause: Pause,
                vendor: str | None = None) -> None:
    """Write the team's pause file for *vendor* through the journal's descriptor
    (:func:`_replace_in`): a link planted at a temporary name, or at the
    file's own, moves nothing. Raises OSError, as for a journal swapped
    for a link; the callers log it."""
    text = _pause_text(paths, pause, vendor)
    folder = _journal_folder(paths)
    try:
        _replace_in(folder, file_of(PAUSE_FILE, vendor), text)
    finally:
        os.close(folder)


def asked_to_stop(paths: "JournalPaths", now: float | None = None,
                  vendor: str | None = None) -> str:
    """Why the team's running drives on *vendor* should stop, or "" when
    they need not."""
    now = time.time() if now is None else now
    pause = _load_pause(paths, vendor)
    return pause.why if pause.paused and now < pause.until else ""


def off_hours(paths: "JournalPaths", now: float | None = None,
              vendor: str | None = None) -> bool:
    """Whether :func:`asked_to_stop` asks because the team's work hours
    are over, not for the plan."""
    return (bool(asked_to_stop(paths, now, vendor))
            and _load_pause(paths, vendor).hours)


def by_share(paths: "JournalPaths", now: float | None = None,
             vendor: str | None = None) -> bool:
    """Whether :func:`asked_to_stop` asks for the team's daily share
    alone."""
    return (bool(asked_to_stop(paths, now, vendor))
            and _load_pause(paths, vendor).share)


def hours_changed(paths: "JournalPaths", now: float) -> None:
    """After ``journal hours``: a pause the old hours made ends now, or
    when the new ones begin, not at the next check, or a task a worker
    takes before that would be told to stop. A pause for the plan stays,
    and one to begin waits for the check."""
    from . import work_hours

    def change(vendor: str | None) -> None:
        pause = _load_pause(paths, vendor)
        if pause.paused and pause.hours:
            closed = work_hours.closed(paths, now)
            _save_pause(paths, replace(
                pause, paused=bool(closed), hours=bool(closed),
                why=closed[0] if closed else pause.why,
                until=min(pause.until, closed[1] if closed else now)), vendor)

    for_each_plan(paths, change)


def _end_stale(paths: "JournalPaths", reading: Reading, now: float,
               vendor: str) -> None:
    """End the pause that the file for *vendor* (a name, the team's own
    too) still holds, though neither the work hours nor *reading* pauses
    drives now: the lines were raised, or a limit reset early, since the
    timer's last check. What the team was told stays, so that the next
    check tells it that work goes on. Never raises: a file that cannot be
    written is logged, and the next check ends the pause."""
    key = None if vendor == vendor_of(paths) else vendor
    pause = _load_pause(paths, key)
    if not (pause.paused and now < pause.until):
        return
    ended = _ended(pause, reading, now, vendor)
    try:
        _save_pause(paths, ended, key)
    except OSError as exc:
        log.warning("usage guard: work may start, but the pause file cannot "
                    "be written, so what starts is told to stop until the "
                    "next check: %s", exc)
        return
    log.warning("usage guard: %s's pause is over before the next check: %s",
                paths.root.parent.name, ended.why if reading.current(now)
                else f"no reading of the {_plan(vendor)} counts now")


def _ended(pause: Pause, reading: Reading, now: float, vendor: str) -> Pause:
    """*pause*, over now."""
    return replace(pause, paused=False, hours=False, share=False,
                   line_ends=None, why=_standing(reading, now, vendor),
                   until=min(pause.until, now))


def _begun(pause: Pause, over: list[Limit], lines: Mapping[str, Line],
           now: float, vendor: str) -> Pause:
    """*pause*, for the limits *over* their lines now."""
    ends = _goes_on(over, lines)
    at_line = [w for w in over if not lines[w.name].by_share(w)]
    # What the team was told of has room again when only the share is left:
    # the next limit at its own line is news, whenever that one ends.
    told = (pause.told if at_line or pause.told is None else TOLD_IS_OVER)
    # Drives may go on when there is room again, before any check.
    return replace(pause, paused=True, hours=False, share=not at_line,
                   line_ends=(_goes_on(at_line, lines)
                              if 0 < len(at_line) < len(over) else None),
                   why=_why(over, lines, vendor, now), ends=ends, told=told,
                   until=min(now + PAUSE_FOR_S, ends or math.inf))


def lines_changed(paths: "JournalPaths", now: float) -> None:
    """After ``journal usage`` set the lines or the daily share: a pause
    they no longer ask for ends now, not at the next check, for the work
    that runs, and one that a share is or was part of ends when they say
    now. One they ask for only now begins at the next check."""
    def look(vendor: str | None) -> None:
        if not (asked_to_stop(paths, now, vendor)
                and why_paused(paths, now, vendor)):
            return
        before = _load_pause(paths, vendor)
        name = vendor or vendor_of(paths)
        _, lines, over = _look(paths, now, name)
        if not over or before.hours:
            return
        pause = _begun(before, over, lines, now, name)
        if before.shared() or pause.shared():
            _save_pause(paths, pause, vendor)
            _log_begun(paths.root.parent.name, before, pause)

    try:
        for_each_plan(paths, look)
    except LineError as exc:  # the work hours' file: no drive starts either
        log.warning("usage guard: whether a pause is over cannot be told: %s",
                    exc)
    except OSError as exc:
        log.warning("usage guard: a pause keeps its old end until the next "
                    "check: its file cannot be written: %s", exc)


def _log_begun(team: str, before: Pause, pause: Pause) -> None:
    """Log that *team* pauses for the plan, unless it did for the same kind
    of reason. A warning, so that a unit's log shows it: for a planned pause
    it is all there is, so one that turns into the other kind is logged
    too."""
    if before.hours or not before.paused or before.share != pause.share:
        log.warning("usage guard: %s pauses: %s", team, pause.why)


def paused_lately(paths: "JournalPaths", now: float | None = None,
                  vendor: str | None = None) -> bool:
    """Whether a drive on *vendor* that lets go of its task now may have
    been asked to:
    the pause can end while it finishes its step."""
    now = time.time() if now is None else now
    return now - LATELY_S < _load_pause(paths, vendor).until


def _has_work(team_dir: Path, paths: "JournalPaths",
              vendor: str | None = None) -> bool:
    """Whether a pause would hold anything back: a drive of the team runs,
    a worker holds a task (it has no drive slot, but a lease named by its
    session), or a drive would start. Not for a chat a person opened: it
    does not pause. Yes when that cannot be told. Only the tasks that the
    tool of *vendor* works count (None: the team's own)."""
    from . import drive_timer
    from .journal import board
    from .journal.sweep import sweep

    try:
        running = [h for h in drive_slots.peek().held
                   if h.team == str(team_dir)]
        if running and not vendors.may_name_one(team_dir):
            return True
        found = sweep(paths, read_only=True)
        if found.tools or vendor is not None:
            tools = found.tools

            def its(tool: "Adapter | vendors.NoTool | None") -> bool:
                # What no tool can take now, but may be at work, is the team's.
                return (vendor is None
                        if tool is None or isinstance(tool, vendors.NoTool)
                        else tool.name == vendor)

            running = [h for h in running if its(tools.get(
                drive_timer.drive_task(team_dir, h.unit or "") or ""))]
            found = replace(found.only(its), in_progress_busy=[
                s for s in found.in_progress_busy if its(tools.get(s.id))])
        if running:
            return True
        return (any(s.owner is not None and os.path.lexists(
                        paths.root / LEASES / f"{s.owner.session_id}.json")
                    for s in found.in_progress_busy)
                or bool(found.actionable(board.read_parallel(paths)[0])))
    except (drive_slots.SlotError, board.BoardError):
        return True


def _tidy(paths: "JournalPaths") -> None:
    """Delete what the journal keeps for a vendor that no longer works for
    the team: its pause and the mark of its refused claim, under the names
    of its own, and under the team's when they say they are another's (the
    team moved to another vendor). Nothing while the roster cannot be read."""
    from .journal.due import REFUSAL_MARKER

    used = vendors.others(paths.root.parent)
    if isinstance(used, vendors.NoTool):
        return
    gone = [file_of(name, vendor) for name in (PAUSE_FILE, REFUSAL_MARKER)
            for vendor in vendors.VENDORS
            if all(vendor != each.name for each in used)]
    for name in (PAUSE_FILE, REFUSAL_MARKER):
        with contextlib.suppress(OSError, LineError, ValueError):
            data = _json_object(_read_small(paths.root / name, STATE_FILE_MAX))
            if "vendor" in data and data["vendor"] != vendor_of(paths):
                gone.append(name)
    try:
        folder = _journal_folder(paths)
    except OSError:  # no journal, or none to write in: nothing to tidy
        return
    try:
        for name in gone:
            try:
                os.unlink(name, dir_fd=folder)
            except FileNotFoundError:
                continue
            except OSError as exc:
                log.warning("usage guard: cannot delete %s: %s",
                            paths.root / name, exc)
            else:
                log.info("usage guard: %s is gone: no teammate works on that "
                         "vendor now", paths.root / name)
    finally:
        os.close(folder)


def after_check(team_dir: Path, now: float) -> None:
    """After each check of *team_dir*'s drive timer: pause its running
    drives, or let them be, those of each vendor by its own plan
    (:func:`_after_check`)."""
    from .journal.paths import JournalPaths

    paths = JournalPaths(root=team_dir / "journal")
    _tidy(paths)
    for_each_plan(paths, lambda vendor: _after_check(team_dir, paths, now,
                                                     vendor))


def _after_check(team_dir: Path, paths: "JournalPaths", now: float,
                 other: str | None) -> None:
    """Pause the running drives on one vendor (*other* than the team's
    own, or None), or let them be, by the team's work hours, then by how far
    the plan is used now against the team's lines (:func:`read_lines`), and
    note a plan that cannot be read. Outside its hours the plan is not
    looked at."""
    from . import work_hours

    before = _load_pause(paths, other)
    if before.idle() and not _has_work(team_dir, paths, other):
        return
    closed = work_hours.closed(paths, now)
    if closed:
        _save_pause(paths, replace(before, paused=True, hours=True,
                                   share=False, line_ends=None,
                                   why=closed[0],
                                   until=min(now + PAUSE_FOR_S, closed[1])),
                    other)
        if not (before.paused and before.hours):
            log.info("usage guard: %s rests: %s", team_dir.name, closed[0])
        return
    vendor = other or vendor_of(paths)
    reading, lines, over = _look(paths, now, vendor)
    pause = before
    if over:
        pause = _begun(before, over, lines, now, vendor)
    elif before.paused or before.told is not None:
        pause = _ended(before, reading, now, vendor)
    # A pause the team knows of ends with the reason, so also when that is
    # only that no reading counts any more. Once the team was told that the
    # plan cannot be read, only a good reading ends that.
    unread = (reading.unreadable() or before.unread_told
              or before.told is not None and not reading.current(now))
    pause = replace(pause, unread=reading.error if unread else "")
    if pause != before:
        _save_pause(paths, pause, other)
    if over:
        _log_begun(team_dir.name, before, pause)
    elif before.hours:
        log.info("usage guard: %s's work hours have begun", team_dir.name)
    elif before.paused:  # a warning, so that a unit's log shows it
        log.warning("usage guard: %s's pause is over: %s", team_dir.name,
                    f"how far the {_plan(vendor)} is used cannot be read: "
                    f"{pause.unread}" if pause.unread else pause.why)


def _standing(reading: Reading, now: float, vendor: str) -> str:
    """How far the plan is used, for the line that says work goes on."""
    current = reading.current(now)
    if current:
        return (f"the {_plan(vendor)} is at "
                + " and ".join(w.used() for w in current))
    return f"the {_plan(vendor)}'s limit has reset"


def tell(paths: "JournalPaths", team: str, post: Callable[[str], bool],
         other: str | None = None) -> None:
    """Tell the team that work pauses, that on *other* or on its own vendor
    (a team with more than one is told which), and then that it goes on:
    once each,
    and again when a pause comes to last longer than it was told (the
    weekly limit is used up too, say). The same for a plan that cannot be
    read, and then can. One line at most: one about a pause also says
    whether the plan can be read, and a pause that still stands comes
    first. *post* says whether a message went out; one that did not is
    tried again at the next check.

    Nothing is posted that cannot be saved: a journal swapped for a link,
    or one nobody may write in, would post the same line at every check.
    So the journal is opened, and found writable, first; the line is saved
    through that descriptor once it went out. A post that never returns
    (the process ends first) saved nothing, so it is tried again. Outside
    the team's work hours nothing is told, nor of a pause that only its daily
    share asks for: those are planned. A pause the team was told of that
    turns into a planned one is not over, so its end is told when work does
    go on. What a planned one turns into is news, but not how long the
    share's part of it comes to last."""
    pause = _load_pause(paths, other)
    planned = pause.paused and (pause.hours or pause.share)
    if planned and (pause.hours or not pause.unread_told):
        return  # but that the plan can be read again is no news of the pause
    from .shims import limits as jobs

    vendor = other or vendor_of(paths)
    plan = _plan(vendor)
    on = (f" on {vendors.adapter(vendor).title}"
          if len(plans(paths)) > 1 else "")
    cannot = (f"how far the {plan} is used cannot be read, so drives{on} do "
              f"not pause when it is nearly used up"
              + ("; at most so many start in a day instead (`tigerharness "
                 "drive-timer jobs`)" if jobs.holds(vendors.adapter(vendor))
                 else "")
              + f". The reason: {pause.unread}")
    if pause.paused and not planned:
        ends = pause.ends if pause.line_ends is None else pause.line_ends
        if pause.told is not None and ends <= pause.told + SAME_S:
            return
        text = (f"{team} pauses its work{on}: {pause.why}. No new drive{on} "
                f"starts, and a running one stops after the step it is on. "
                f"Work{on} goes on by itself once "
                + ("there is room again." if pause.shared()
                   else "the plan is below that."))
        told = replace(pause, told=ends, unread_told=False)
    elif pause.told is not None:
        # Not "goes on" then: with no login, say, no drive starts at all.
        text = (f"{team}'s pause{on} is over: {cannot}." if pause.unread
                else f"{team}'s work{on} goes on: {pause.why}.")
        told = replace(pause, told=None, unread_told=bool(pause.unread))
    elif pause.unread and not pause.unread_told:
        text = f"{team}: {cannot}."
        told = replace(pause, unread_told=True)
    elif pause.unread_told and not pause.unread:
        text = (f"{team}: how far the {plan} is used can be read again, "
                f"so drives{on} pause when it is nearly used up.")
        told = replace(pause, unread_told=False)
    else:
        return
    saved = _pause_text(paths, told, other)
    try:
        folder = _journal_folder(paths)
    except OSError as exc:
        log.warning("usage guard: %s is not told: its pause file cannot be "
                    "saved: %s", team, exc)
        return
    try:
        if not os.access(".", os.W_OK, dir_fd=folder):
            log.warning("usage guard: %s is not told: its pause file cannot "
                        "be saved: no file can be made in %s", team, paths.root)
            return
        if post(text):
            # Raises OSError when the journal fails only now; the caller logs it.
            _replace_in(folder, file_of(PAUSE_FILE, other), saved)
    finally:
        os.close(folder)


# ---------------------------------------------------------------- status


def _ago(seconds: float) -> str:
    minutes = max(int(seconds // 60), 0)
    if minutes < 60:
        return f"{minutes} min ago"
    if minutes < 48 * 60:
        return f"{minutes // 60} h ago"
    return f"{minutes // (24 * 60)} days ago"


def status_lines(reading: Reading, now: float | None = None,
                 paths: "JournalPaths | None" = None) -> list[str]:
    """The last reading, or why there is none, then the lines: with the
    team's *paths* (``drive-timer status``, ``journal usage``), its work
    hours, when it set any, each limit's line and where it comes from, its
    daily share, when it set one, and whether the team pauses;
    without (``drive-timer usage``), the computer's line alone. Teams may
    set their own lines, so without a team there is none to call paused.
    *reading* is the default vendor's: for a team on another one, that
    vendor's last is shown in its place. A team that uses more than one
    gets each plan's lines, from its last reading on file, then what holds
    for all."""
    now = time.time() if now is None else now
    vendor = vendors.DEFAULT_VENDOR if paths is None else vendor_of(paths)
    if paths is not None and len(used := plans(paths)) > 1:
        return _each_plans_lines([name or vendor for name in used], now, paths)
    if vendor != vendors.DEFAULT_VENDOR:
        reading = _untold(vendor, now) or last(usage_file(vendor))
    lines = _reading_lines(reading, now)
    if paths is not None:
        lines += _hours_line(paths, now)
    try:
        if paths is None:
            line, from_file = read_line()
            source = "set" if from_file else "the default"
            return lines + [
                f"usage line:   drives pause at {line}% ({source}; "
                f"`tigerharness drive-timer usage N` sets it) for each team "
                f"without its own (`tigerharness journal usage`, in a team's "
                f"folder, shows that team's lines and whether it pauses)"]
        limits = read_lines(paths)
        lines += [_line_text(w, paths) for w in limits.values()]
        lines += _share_line(limits, reading, now, paths)
    except LineError as exc:
        label = "usage line:  " if paths is None else "usage lines: "
        return lines + [f"{label} cannot be used, so no drive starts: {exc}"]
    from .shims import limits as jobs

    lines += filter(None, [jobs.line(vendors.adapter(vendor), now)])
    over = reading.over(limits, now)
    if over:
        lines.append(f"paused:       {_why(over, limits, vendor, now)}")
    return lines


def _share_line(lines: Mapping[str, Line], reading: Reading, now: float,
                paths: "JournalPaths") -> list[str]:
    """The team's daily share, when it set one: how much a day, and what
    that allows today on the plan of *reading*, until when. Nothing, once
    the plan goes unread for so long that no reading counts: drives start
    then. One that is only old is no such case: the next check reads anew."""
    line = lines.get("weekly")
    if line is None or line.daily is None:
        return []
    week = [w for w in reading.limits if w.name == line.limit
            and w.resets_at is not None and w.resets_at > now]
    if reading.error and not reading.trusted(now):
        stands = ("it holds nothing back now: the plan cannot be read, and "
                  "no reading of the last hour says how far it is used")
    elif week:
        percent, until = line.today(week[0], now)
        stands = (f"drives pause at {percent}% today, until "
                  f"{_at(until or 0.0)}")
    else:
        stands = ("it holds nothing back now, only the weekly line does: no "
                  "reading says when the plan's week resets")
    return [f"daily share:  {line.daily}% of the weekly limit a day: {stands} "
            f"(this team's own, in {share_file(paths)})"]


def _hours_line(paths: "JournalPaths", now: float) -> list[str]:
    """The team's work hours, when it set any."""
    from . import work_hours

    try:
        hours = work_hours.status_line(paths, now)
    except LineError as exc:
        hours = f"work hours:   cannot be used, so no drive starts: {exc}"
    return [hours] if hours else []


def _each_plans_lines(used: list[str], now: float,
                      paths: "JournalPaths") -> list[str]:
    """:func:`status_lines` for a team that uses more than one plan, of
    the vendors *used*: the last reading of each."""
    from .shims import limits as jobs

    limits: dict[str, Line] = {}
    try:
        limits = read_lines(paths)
        shared = [_line_text(w, paths) for w in limits.values()]
    except LineError as exc:
        shared = [f"usage lines:  cannot be used, so no drive starts: {exc}"]
    lines = []
    for vendor in used:
        reading = _untold(vendor, now) or last(usage_file(vendor))
        adapter = vendors.adapter(vendor)
        lines.append(f"{adapter.title}, on the {_plan(vendor)}:")
        its = _reading_lines(reading, now)
        its += _share_line(limits, reading, now, paths)
        its += filter(None, [jobs.line(adapter, now)])
        over = reading.over(limits, now)
        if over:
            its.append(f"paused:       {_why(over, limits, vendor, now)}")
        lines += [f"  {line}" for line in its]
    return lines + _hours_line(paths, now) + shared


def _line_text(line: Line, paths: "JournalPaths") -> str:
    """One limit's line, for a team, and where it comes from."""
    own = (f"`tigerharness journal usage {FLAGS[line.limit]} N` sets this "
           f"team's own")
    source = {TEAM: f"this team's own, in {team_file(paths)}",
              COMPUTER: f"this computer's, in {line_file()}; {own}",
              DEFAULT: f"the default; {own}"}[line.source]
    return (f"{line.limit + ' line:':<14}drives pause at {line.percent}% "
            f"({source})")


def _reading_lines(reading: Reading, now: float) -> list[str]:
    """The last reading, or why there is none."""
    lines = []
    if reading.error:
        lines.append(f"plan usage:   cannot be read: {reading.error} (tried "
                     f"{_ago(now - reading.tried_at)})")
    if reading.limits:
        shown = {w.name: w for w in reading.limits}
        says = ", ".join(
            shown[name].shown(now) if name in shown else f"{name} not told"
            for name in NAMES)
        lines.append(f"{'last reading: ' if reading.error else 'plan usage:   '}"
                     f"{says}, read {_ago(now - reading.read_at)}")
    elif not reading.error:
        lines.append("plan usage:   not read yet (a check reads it when work "
                     "is due)")
    return lines
