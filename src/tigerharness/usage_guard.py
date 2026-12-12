"""Usage guard: pause the drives when the Claude plan is nearly used up.

Every team's drives, and the Operator's own sessions, draw on one Claude
plan with a 5-hour and a weekly limit. When either is used to **the line**
or past it (:data:`DEFAULT_LINE` percent; ``tigerharness drive-timer usage
N`` sets it), drives pause, and go on by themselves once it is below the
line again:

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

Only drives pause: a session a person opened is theirs to spend.

**The reading** comes from Claude Code itself (:func:`_ask`), through its
own sign-in, with no prompt and so no tokens. It takes about a second, and
is kept in :func:`usage_file` for every team on the computer, and reused
for :data:`FRESH_S`. The answer's shape is not a published interface: any
surprise in it is a failed reading.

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

import json
import logging
import math
import os
import subprocess
import time
from dataclasses import asdict, astuple, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from . import billing, drive_slots
from ._logging import ALSO_PRINTED

if TYPE_CHECKING:
    from .journal.paths import JournalPaths

log = logging.getLogger("tigerharness.usage_guard")

#: The line when :func:`line_file` does not exist, in percent of a limit.
DEFAULT_LINE = 75
LINE_KEY = "pause_at_percent"
#: How long a reading, or a failure to get one, is reused. Shorter than the
#: drive timer's ten minutes, so each of its checks reads afresh; the
#: watcher's, several in a row perhaps, share one.
FRESH_S = 300.0
#: How long the last good reading counts while newer ones fail.
TRUST_S = 3600.0
#: The team is told that the plan cannot be read after this long, and this
#: many tries in a row: a computer that wakes up with no network yet may
#: fail a try hours after the last one.
UNREAD_S = 1800.0
UNREAD_TRIES = 3
#: How long ``claude`` may take to answer.
ASK_TIMEOUT_S = 20.0
#: Asks ``claude`` for the plan usage and nothing else. Without
#: ``skip_behaviors`` it would scan a week of local transcripts too.
ASK_ARGS = ("-p", "--input-format", "stream-json",
            "--output-format", "stream-json", "--verbose")
ASK_REQUEST = {"type": "control_request", "request_id": "usage", "request": {
    "subtype": "get_usage", "skip_behaviors": True}}
#: The limits that count, as Claude Code names them and as people do.
LIMITS = (("five_hour", "5-hour"), ("seven_day", "weekly"))

#: Under the journal root while the team's drives are paused. The stop
#: check reads ``until`` and ``why``.
PAUSE_FILE = ".usage-pause.json"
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


# ---------------------------------------------------------------- the line


class LineError(Exception):
    """The line's file cannot be used. The message says why, and what
    fixes it."""


def line_file() -> Path:
    """The one per-user file that sets the line for every team."""
    return drive_slots._home() / ".config" / "tigerharness" / "usage-line.json"


def check_line(value: object) -> int:
    """*value* as a line, or ValueError naming what is wrong."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"the line must be a whole number, not {value!r}")
    if not 1 <= value <= 100:
        raise ValueError(f"the line must be from 1 to 100 percent, not {value}")
    return value


def parse_line(text: str) -> int:
    """A line as a person types it: ``75`` or ``75%``."""
    try:
        value = int(text.strip().removesuffix("%"))
    except ValueError:
        raise ValueError(f"the line must be a whole number, not {text!r}") from None
    return check_line(value)


def read_line() -> tuple[int, bool]:
    """``(line, from_file)``: the file's line, or the default when there is
    no file. Raises :class:`LineError` for a file that cannot be read or
    holds anything else: a typo must not silently pick a number."""
    path = line_file()
    fix = "Fix it, or run `tigerharness drive-timer usage N` to write it again."
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return DEFAULT_LINE, False
    except (OSError, ValueError) as exc:
        raise LineError(f"cannot read the usage line {path}: {exc}. {fix}") from None
    if not isinstance(data, dict) or set(data) != {LINE_KEY}:
        raise LineError(f'the usage line {path} must hold exactly '
                        f'{{"{LINE_KEY}": N}}. {fix}')
    try:
        return check_line(data[LINE_KEY]), True
    except ValueError as exc:
        raise LineError(f"the usage line {path}: {exc}. {fix}") from None


def write_line(value: int) -> Path:
    """Write *value* as the line and return the file. Raises ValueError for
    a value :func:`check_line` refuses, OSError when it cannot be
    written."""
    _write(line_file(), {LINE_KEY: check_line(value)})
    log.info("usage guard: line set to %d%%", value)
    return line_file()


def _write(path: Path, data: dict[str, Any]) -> None:
    """Write *data* to *path* atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data) + "\n", encoding="utf-8")
    os.replace(tmp, path)


# ---------------------------------------------------------------- the reading


class _NoReading(Exception):
    """Claude Code did not say how far the plan is used; why, for a
    person."""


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

    def resets(self) -> str:
        if self.resets_at is None:
            return ""
        # To the nearest minute: Claude Code says 08:29:59.8 for 08:30.
        at = time.localtime(self.resets_at + 30)
        return f" (resets {time.strftime('%a %H:%M %Z', at)})"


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

    def current(self, now: float) -> list[Limit]:
        """The limits this still says something about: none once it is old
        (:data:`TRUST_S`), and none that has reset since."""
        if not 0 <= now - self.read_at < TRUST_S:
            return []
        return [w for w in self.limits if w.resets_at is None or w.resets_at > now]

    def over(self, line: int, now: float) -> list[Limit]:
        """The limits used to *line* percent or past it."""
        return [w for w in self.current(now) if w.percent >= line]

    def unreadable(self) -> bool:
        """Whether the plan has been unreadable long enough to say so."""
        return (self.failures >= UNREAD_TRIES
                and self.tried_at - self.failing_since >= UNREAD_S)


def usage_file() -> Path:
    """Where the last reading is kept, for every team of this user."""
    return (drive_slots._home() / ".local" / "state" / "tigerharness"
            / "plan-usage.json")


def last() -> Reading:
    """The reading on file; an empty one when there is none."""
    try:
        data = json.loads(usage_file().read_text(encoding="utf-8"))
        return Reading(
            float(data["tried_at"]), str(data["error"]), float(data["read_at"]),
            tuple(Limit(str(name), float(percent),
                        None if resets_at is None else float(resets_at))
                  for name, percent, resets_at in data["limits"]),
            # Not in a record an earlier version left.
            int(data.get("failures", 0)), float(data.get("failing_since", 0)))
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return Reading()


def read(now: float | None = None, *,
         caller_says_why: bool = False) -> Reading:
    """How far the plan is used: the reading on file while it is fresh
    (:data:`FRESH_S`), else a new one. Never raises. A caller that prints
    the reading's error itself passes *caller_says_why*, so that the
    console shows it once (:data:`tigerharness._logging.ALSO_PRINTED`)."""
    now = time.time() if now is None else now
    reading = last()
    if 0 <= now - reading.tried_at < FRESH_S:
        return reading
    try:
        reading = Reading(tried_at=now, read_at=now, limits=_ask())
    except Exception as exc:  # whatever it answers must not stop work
        why = (str(exc) if isinstance(exc, _NoReading)
               else f"claude's answer is not understood ({exc!r})")
        log.warning("usage guard: cannot read the plan usage: %s", why,
                    extra=ALSO_PRINTED if caller_says_why else None)
        since = reading.failing_since if reading.failures else now
        reading = replace(reading, tried_at=now, error=why,
                          failures=reading.failures + 1,
                          failing_since=min(since, now))
    try:
        _write(usage_file(), {**asdict(reading), "limits": [
            astuple(w) for w in reading.limits]})
    except OSError as exc:
        log.warning("usage guard: cannot save the reading: %s", exc)
    return reading


def _run_claude(argv: list[str], cwd: Path, request: str,
                timeout: float) -> "subprocess.CompletedProcess[str]":
    """The real runner. A function, so the suite replaces it
    (``tests/conftest.py``); tests never run a real ``claude``."""
    return subprocess.run(argv, cwd=cwd, input=request, capture_output=True,
                          encoding="utf-8", errors="replace", timeout=timeout,
                          check=False)


def _ask() -> tuple[Limit, ...]:
    """Ask Claude Code how far the plan is used. It runs in a folder of
    our own, so no team's hooks or settings have a part in it. Raises
    :class:`_NoReading`, or anything at all for an answer of another
    shape."""
    claude = billing._claude_path()
    if claude is None:
        raise _NoReading("claude is not on PATH")
    cwd = usage_file().parent
    try:
        cwd.mkdir(parents=True, exist_ok=True)
        proc = _run_claude([claude, *ASK_ARGS], cwd,
                           json.dumps(ASK_REQUEST) + "\n", ASK_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise _NoReading(f"claude did not answer within "
                         f"{ASK_TIMEOUT_S:g} s") from None
    except OSError as exc:
        raise _NoReading(f"claude could not run ({exc})") from None
    for text in proc.stdout.splitlines():
        try:
            answer = json.loads(text)
        except ValueError:
            continue
        if isinstance(answer, dict) and answer.get("type") == "control_response":
            return _limits(answer["response"])
    raise _NoReading(f"claude did not answer (exit {proc.returncode})")


def _limits(response: dict[str, Any]) -> tuple[Limit, ...]:
    if response["subtype"] != "success":
        raise _NoReading(f"claude refused: {str(response.get('error'))[:200]}")
    limits = response["response"]["rate_limits"]
    if not limits:
        raise _NoReading("claude shows no plan limits for this login")
    found = []
    for key, name in LIMITS:
        limit = limits.get(key)
        percent = limit.get("utilization") if isinstance(limit, dict) else None
        if isinstance(percent, (int, float)) and math.isfinite(percent):
            found.append(Limit(name, percent, _epoch(limit.get("resets_at"))))
    if not found:
        raise _NoReading("claude's answer names no 5-hour and no weekly limit")
    return tuple(found)


def _epoch(value: object) -> float | None:
    """An ISO time as epoch seconds, or None when it is not one."""
    try:
        at = datetime.fromisoformat(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).timestamp()


# ---------------------------------------------------------------- pausing


def _why(over: list[Limit], line: int) -> str:
    return ("the Claude plan is at "
            + " and ".join(w.used() + w.resets() for w in over)
            + f"; drives pause at {line}%")


def why_paused(now: float | None = None) -> str:
    """Why no drive may start now, or "" when one may. Raises
    :class:`LineError` as :func:`read_line` does."""
    now = time.time() if now is None else now
    line = read_line()[0]
    over = read(now).over(line, now)
    return _why(over, line) if over else ""


@dataclass(frozen=True)
class Pause:
    """A team's pause file. *why* is a sentence: why its drives pause, or
    how the plan stands since they do not. Drives are asked to stop before
    *until*. *ends* is when the limits behind it reset (0 when not told),
    and *told* what that was when the team was last told of a pause, None
    once it has been told that work goes on. *unread* is why the plan
    cannot be read, once that is worth telling, and "" while it can;
    *unread_told* is whether the team was told so last."""

    paused: bool = False
    why: str = ""
    until: float = 0.0
    ends: float = 0.0
    told: float | None = None
    unread: str = ""
    unread_told: bool = False

    def idle(self) -> bool:
        """Whether nothing here is left for a check to take back or tell."""
        return not (self.paused or self.told is not None
                    or bool(self.unread) != self.unread_told)


def _load_pause(paths: "JournalPaths") -> Pause:
    """The team's pause file; no pause when there is none to read."""
    try:
        data = json.loads((paths.root / PAUSE_FILE).read_text(encoding="utf-8"))
        told = data["told"]
        return Pause(bool(data["paused"]), str(data["why"]),
                     float(data["until"]), float(data["ends"]),
                     None if told is None else float(told),
                     # Not in a file an earlier version left.
                     str(data.get("unread") or ""),
                     bool(data.get("unread_told")))
    except (OSError, ValueError, KeyError, TypeError):
        return Pause()


def _save_pause(paths: "JournalPaths", pause: Pause) -> None:
    _write(paths.root / PAUSE_FILE, asdict(pause))


def asked_to_stop(paths: "JournalPaths", now: float | None = None) -> str:
    """Why the team's running drives should stop, or "" when they need
    not."""
    now = time.time() if now is None else now
    pause = _load_pause(paths)
    return pause.why if pause.paused and now < pause.until else ""


def paused_lately(paths: "JournalPaths", now: float | None = None) -> bool:
    """Whether a drive that lets go of its task now may have been asked to:
    the pause can end while it finishes its step."""
    now = time.time() if now is None else now
    return now - LATELY_S < _load_pause(paths).until


def _has_work(team_dir: Path, paths: "JournalPaths") -> bool:
    """Whether a pause would hold anything back: a drive of the team runs,
    or one would start. Yes when that cannot be told."""
    from .journal import board
    from .journal.sweep import sweep

    try:
        return (any(h.team == str(team_dir) for h in drive_slots.peek().held)
                or bool(sweep(paths, read_only=True).actionable(
                    board.read_parallel(paths)[0])))
    except (drive_slots.SlotError, board.BoardError):
        return True


def after_check(team_dir: Path, now: float) -> None:
    """After each check of *team_dir*'s drive timer: pause its running
    drives, or let them be, by what the plan usage is now, and note a plan
    that cannot be read."""
    from .journal.paths import JournalPaths

    paths = JournalPaths(root=team_dir / "journal")
    before = _load_pause(paths)
    if before.idle() and not _has_work(team_dir, paths):
        return
    line = read_line()[0]
    reading = read(now)
    over = reading.over(line, now)
    pause = before
    if over:
        resets = [w.resets_at for w in over]
        ends = 0.0 if None in resets else max(resets)  # type: ignore[type-var]
        # Drives may go on when the limit resets, before any check.
        pause = replace(before, paused=True, why=_why(over, line), ends=ends,
                        until=min(now + PAUSE_FOR_S, ends or math.inf))
    elif before.paused or before.told is not None:
        pause = replace(before, paused=False, why=_standing(reading, now),
                        until=min(before.until, now))
    # A pause the team knows of ends with the reason, so also when that is
    # only that no reading counts any more. Once the team was told that the
    # plan cannot be read, only a good reading ends that.
    unread = (reading.unreadable() or before.unread_told
              or before.told is not None and not reading.current(now))
    pause = replace(pause, unread=reading.error if unread else "")
    if pause != before:
        _save_pause(paths, pause)
    # Warnings, so that a unit's log shows them.
    if over and not before.paused:
        log.warning("usage guard: %s pauses: %s", team_dir.name, pause.why)
    elif before.paused and not over:
        log.warning("usage guard: %s's pause is over: %s", team_dir.name,
                    f"how far the Claude plan is used cannot be read: "
                    f"{pause.unread}" if pause.unread else pause.why)


def _standing(reading: Reading, now: float) -> str:
    """How far the plan is used, for the line that says work goes on."""
    current = reading.current(now)
    if current:
        return "the Claude plan is at " + " and ".join(w.used() for w in current)
    return "the Claude plan's limit has reset"


def tell(paths: "JournalPaths", team: str, post: Callable[[str], bool]) -> None:
    """Tell the team that work pauses, and then that it goes on: once each,
    and again when a pause comes to last longer than it was told (the
    weekly limit is used up too, say). The same for a plan that cannot be
    read, and then can. One line at most: one about a pause also says
    whether the plan can be read, and a pause that still stands comes
    first. *post* says whether a message went out; one that did not is
    tried again at the next check."""
    pause = _load_pause(paths)
    cannot = (f"how far the Claude plan is used cannot be read, so drives do "
              f"not pause when it is nearly used up. The reason: {pause.unread}")
    if pause.paused:
        if pause.told is not None and pause.ends <= pause.told + SAME_S:
            return
        text = (f"{team} pauses its work: {pause.why}. No new drive starts, "
                f"and a running one stops after the step it is on. Work goes "
                f"on by itself once the plan is below that.")
        told = replace(pause, told=pause.ends, unread_told=False)
    elif pause.told is not None:
        # Not "goes on" then: with no login, say, no drive starts at all.
        text = (f"{team}'s pause is over: {cannot}." if pause.unread
                else f"{team}'s work goes on: {pause.why}.")
        told = replace(pause, told=None, unread_told=bool(pause.unread))
    elif pause.unread and not pause.unread_told:
        text = f"{team}: {cannot}."
        told = replace(pause, unread_told=True)
    elif pause.unread_told and not pause.unread:
        text = (f"{team}: how far the Claude plan is used can be read again, "
                f"so drives pause when it is nearly used up.")
        told = replace(pause, unread_told=False)
    else:
        return
    if post(text):
        _save_pause(paths, told)


# ---------------------------------------------------------------- status


def _ago(seconds: float) -> str:
    minutes = max(int(seconds // 60), 0)
    if minutes < 60:
        return f"{minutes} min ago"
    if minutes < 48 * 60:
        return f"{minutes // 60} h ago"
    return f"{minutes // (24 * 60)} days ago"


def status_lines(reading: Reading, now: float | None = None) -> list[str]:
    """For ``drive-timer status`` and ``drive-timer usage``: the last
    reading, or why there is none, and the line."""
    now = time.time() if now is None else now
    lines = []
    if reading.error:
        lines.append(f"plan usage:   cannot be read: {reading.error} (tried "
                     f"{_ago(now - reading.tried_at)})")
    if reading.limits:
        shown = {w.name: w for w in reading.limits}
        says = ", ".join(
            shown[name].shown(now) if name in shown else f"{name} not told"
            for _, name in LIMITS)
        lines.append(f"{'last reading: ' if reading.error else 'plan usage:   '}"
                     f"{says}, read {_ago(now - reading.read_at)}")
    elif not reading.error:
        lines.append("plan usage:   not read yet (a check reads it when work "
                     "is due)")
    try:
        line, from_file = read_line()
    except LineError as exc:
        return lines + [f"usage line:   cannot be used, so no drive starts: {exc}"]
    source = "set" if from_file else "the default"
    lines.append(f"usage line:   drives pause at {line}% ({source}; "
                 f"`tigerharness drive-timer usage N` sets it)")
    over = reading.over(line, now)
    if over:
        lines.append(f"paused:       {_why(over, line)}")
    return lines
