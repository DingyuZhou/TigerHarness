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
reading.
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

if TYPE_CHECKING:
    from .journal.paths import JournalPaths

log = logging.getLogger("tigerharness.usage_guard")

#: The line when :func:`line_file` does not exist, in percent of a limit.
DEFAULT_LINE = 85
LINE_KEY = "pause_at_percent"
#: How long a reading, or a failure to get one, is reused. Shorter than the
#: drive timer's ten minutes, so each of its checks reads afresh; the
#: watcher's, several in a row perhaps, share one.
FRESH_S = 300.0
#: How long the last good reading counts while newer ones fail.
TRUST_S = 3600.0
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
#: How long the pause file counts. Each check renews it, so one left by a
#: timer somebody stopped cannot hold a drive for good.
PAUSE_FOR_S = 1800.0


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
    """A line as a person types it: ``85`` or ``85%``."""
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
    Times are epoch seconds, 0 for never."""

    tried_at: float = 0.0
    error: str = ""
    read_at: float = 0.0
    limits: tuple[Limit, ...] = ()

    def current(self, now: float) -> list[Limit]:
        """The limits this still says something about: none once it is old
        (:data:`TRUST_S`), and none that has reset since."""
        if not 0 <= now - self.read_at < TRUST_S:
            return []
        return [w for w in self.limits if w.resets_at is None or w.resets_at > now]

    def over(self, line: int, now: float) -> list[Limit]:
        """The limits used to *line* percent or past it."""
        return [w for w in self.current(now) if w.percent >= line]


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
                  for name, percent, resets_at in data["limits"]))
    except (OSError, ValueError, KeyError, TypeError):
        return Reading()


def read(now: float | None = None) -> Reading:
    """How far the plan is used: the reading on file while it is fresh
    (:data:`FRESH_S`), else a new one. Never raises."""
    now = time.time() if now is None else now
    reading = last()
    if 0 <= now - reading.tried_at < FRESH_S:
        return reading
    try:
        reading = Reading(tried_at=now, read_at=now, limits=_ask())
    except Exception as exc:  # whatever it answers must not stop work
        why = (str(exc) if isinstance(exc, _NoReading)
               else f"claude's answer is not understood ({exc!r})")
        log.warning("usage guard: cannot read the plan usage: %s", why)
        reading = replace(reading, tried_at=now, error=why)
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


def _load_pause(paths: "JournalPaths") -> dict[str, Any]:
    """The team's pause file; empty when there is none to read."""
    try:
        data = json.loads((paths.root / PAUSE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def asked_to_stop(paths: "JournalPaths", now: float | None = None) -> str:
    """Why the team's running drives should stop, or "" when they need
    not."""
    now = time.time() if now is None else now
    pause = _load_pause(paths)
    try:
        return str(pause["why"]) if now < pause["until"] else ""
    except (KeyError, TypeError):
        return ""


def _has_work(team_dir: Path, paths: "JournalPaths") -> bool:
    """Whether a pause would hold anything back: a drive of the team runs,
    or one would start."""
    from .journal import board
    from .journal.sweep import sweep

    return (any(h.team == str(team_dir) for h in drive_slots.peek().held)
            or bool(sweep(paths, read_only=True).actionable(
                board.read_parallel(paths)[0])))


def after_check(team_dir: Path, now: float) -> None:
    """After each check of *team_dir*'s drive timer: pause its running
    drives, or let them be, by what the plan usage is now.

    The pause file also remembers what the team's log channel was last
    told (``told``: that work is paused), for :func:`tell`."""
    from .journal.paths import JournalPaths

    paths = JournalPaths(root=team_dir / "journal")
    path = paths.root / PAUSE_FILE
    before = _load_pause(paths)
    if not before and not _has_work(team_dir, paths):
        return
    line = read_line()[0]
    reading = read(now)
    over = reading.over(line, now)
    told = bool(before.get("told"))
    if over:
        # No longer than until the limit resets: then drives may go on,
        # whether or not a check has run.
        ends = max(math.inf if w.resets_at is None else w.resets_at for w in over)
        _write(path, {"paused": True, "told": told, "why": _why(over, line),
                      "until": min(now + PAUSE_FOR_S, ends)})
    elif told:
        _write(path, {"paused": False, "told": True, "why": "",
                      "until": 0, "now": _standing(reading, now)})
    else:
        path.unlink(missing_ok=True)
    if bool(over) != bool(before.get("paused")):
        log.info("usage guard: %s %s", team_dir.name,
                 "paused" if over else "goes on")


def _standing(reading: Reading, now: float) -> str:
    """How far the plan is used, for the line that says work goes on."""
    current = reading.current(now)
    if current:
        return "the Claude plan is at " + " and ".join(w.used() for w in current)
    if reading.error:
        return f"the Claude plan's usage cannot be read: {reading.error}"
    return "the Claude plan's limit has reset"


def tell(paths: "JournalPaths", team: str, post: Callable[[str], bool]) -> None:
    """Tell the team's log channel, once, that work pauses, and once that
    it goes on. *post* says whether the message went out; one that did not
    is tried again at the next check."""
    pause = _load_pause(paths)
    paused = bool(pause.get("paused"))
    if paused == bool(pause.get("told")):
        return
    if paused:
        text = (f"{team} pauses its work: {pause['why']}. No new drive starts, "
                f"and a running one stops after the step it is on. Work goes "
                f"on by itself once the plan is below that.")
    else:
        text = f"{team}'s work goes on: {pause['now']}."
    if not post(text):
        return
    if paused:
        _write(paths.root / PAUSE_FILE, {**pause, "told": True})
    else:
        (paths.root / PAUSE_FILE).unlink(missing_ok=True)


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
            f"{name} {shown[name].percent:g}%{shown[name].resets()}"
            if name in shown else f"{name} not told" for _, name in LIMITS)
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
