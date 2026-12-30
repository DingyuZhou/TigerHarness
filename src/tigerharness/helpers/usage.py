"""A helper's usage lines (ADR 0015): it works only while its own Claude
plan is used below them.

Each helper has a line for each limit of its plan (the 5-hour and the
weekly one), in its trust file: 50% and 60% unless setup or ``helper
usage`` set others (:data:`.github.USAGE_LINES`).

- **The reading** is the team's own (:mod:`tigerharness.usage_guard`:
  the same question to Claude Code, the same parser, the same file). A
  helper's commands run in Claude Code's sandbox, which reaches neither
  Anthropic nor Claude Code's sign-in, so the reading is made beside the
  session instead: ``helper start``, which the person runs in a terminal
  in place of ``claude``, starts a reader (:func:`follow`) and then
  Claude Code. The sandbox may read the reading's folder, never write it.
  The reader asks each minute while the reading holds the helper at one of
  its lines (:data:`.usage_guard.AT_LINE_S`), so that a limit reset early
  shows within :data:`RESET_SHOWS_MIN` minutes; else every five.
- **The hold** (:func:`hold`): at or past a line, or with no reading made
  in the last hour (:data:`.usage_guard.TRUST_S`), the helper takes no
  work order. ``wait`` offers none (it reads the file again each minute,
  so it goes on once a limit resets), ``take`` takes none, and ``check``
  tells the sub-agent at work to stop at a safe point (exit
  :data:`PAUSED`). The roll call says so, and until when.
- **No reading is a pause, not a pass**: the lines keep the plan for the
  account's other work, and a helper's orders can wait. The messages say
  why, and what puts the reading back.

What reaches a session or GitHub here is fixed words and numbers: the
reasons a reading failed are shown only by ``helper usage``, to the
person at the computer.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, TextIO

from .. import usage_guard, vendors
from .._logging import ALSO_PRINTED
from . import github
from .github import Config, usage_lines, write_config

log = logging.getLogger("tigerharness.helpers.usage")

#: The vendor whose tool a helper runs in: no setting names another.
VENDOR = vendors.DEFAULT_VENDOR

#: The exit code of ``take`` and ``check`` while the helper is held.
PAUSED = 4
#: How often the reader asks for a reading. :func:`.usage_guard.read`
#: asks Claude Code at most every :data:`.usage_guard.FRESH_S` of these,
#: and at each while the reading holds the helper at a line.
FOLLOW_S = 60.0
#: Within how many minutes a limit reset early (before its time) shows in
#: the reading, while the reader asks at each look: its minute and the
#: minute Claude Code answers from its own copy make about two, and a slow
#: answer more. The wait looks at the reading each minute
#: (:data:`.helper.NAP_S`). The messages at a line say so (:attr:`Hold.soon`).
RESET_SHOWS_MIN = 3
#: A reading younger than this, whose last try worked, is one the reader
#: keeps asking for at each look: only then do the messages promise
#: :data:`RESET_SHOWS_MIN`.
SOON_S = 2 * FOLLOW_S
#: What a sub-agent answers when ``check`` stops it: the loop's skill
#: knows it.
ANSWER = "Paused at the usage line."


def reading_folder(home: Path) -> Path:
    """The folder of the reading in the home folder *home*: the one
    :func:`.usage_guard.usage_file` names there. The sandbox may read it,
    not write it (:func:`.sandbox.block`)."""
    return home / ".local" / "state" / "tigerharness"


def reading_path() -> Path:
    """The reading, as the reader writes it: in this login's own home
    folder, as its password entry names it, never a ``$HOME`` a command
    set (the reader is started with that home, :func:`start`)."""
    return reading_folder(github.real_home()) / usage_guard.usage_file().name


def lines(cfg: Config) -> dict[str, usage_guard.Line]:
    """The trust file's lines, as :meth:`.usage_guard.Reading.over` takes
    them."""
    return {name: usage_guard.Line(name, percent, "helper")
            for name, percent in cfg.usage_lines}


def _utc(at: float) -> str:
    """*at* to the nearest minute, in UTC, for the roll call and a
    session: the lead may be in another time zone. "" for a time no
    calendar here holds."""
    try:
        return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(at + 30))
    except (OverflowError, OSError, ValueError):
        return ""


@dataclass(frozen=True)
class Hold:
    """Why the helper takes no work order: the limits used to their line
    or past it (*over*, with their *lines*), and when the last of them
    resets (*until*, None when not told); or, with *over* empty, that no
    reading was made in the last hour."""

    over: tuple[usage_guard.Limit, ...] = ()
    lines: tuple[tuple[str, int], ...] = ()
    until: float | None = None
    #: How old the reading behind it was, in seconds, when it was looked
    #: at: the messages say so.
    age: float = 0.0
    #: Whether a limit reset early shows within :data:`RESET_SHOWS_MIN`:
    #: the reading is young (:data:`SOON_S`) and its last try worked, so
    #: the reader asks at each look. Else a reader that does not run, or
    #: tries that fail (then every five minutes), would make it untrue.
    soon: bool = False

    @property
    def unread(self) -> bool:
        return not self.over

    def why(self) -> str:
        """Each limit at its line: numbers and fixed words only."""
        line = dict(self.lines)
        return "; ".join(f"{w.percent:g}% of its {w.name} limit, its line "
                         f"{line[w.name]}%" for w in self.over)

    def read_text(self) -> str:
        """How old its number is, for a sentence."""
        return f"as read {_ago(self.age)}"

    def until_text(self) -> str:
        at = _utc(self.until) if self.until is not None else ""
        return f"until {at}" if at else "until it is below its line again"

    def roll_line(self) -> str:
        """The helper's line in the roll call (ADR 0016)."""
        if self.unread:
            return f"{github.PAUSED_LINE}: its plan usage cannot be read"
        return f"{github.PAUSED_LINE} at its usage line {self.until_text()}"


def hold(cfg: Config, now: float) -> Hold | None:
    """Why this helper takes no work order now (*now* in epoch seconds),
    or None when it may take one. No reading in the last hour holds it
    too, whatever its lines: with extra usage on, Claude Code goes on past
    the plan's limit, so nothing else would stop the helper there."""
    reading = usage_guard.last(reading_path())
    if not 0 <= now - reading.read_at < usage_guard.TRUST_S:
        return Hold()
    over = reading.over(lines(cfg), now)
    if not over:
        return None
    resets = [w.resets_at for w in over]
    until = (None if None in resets
             else max(r for r in resets if r is not None))
    age = now - reading.read_at
    return Hold(tuple(over), cfg.usage_lines, until, age,
                not reading.error and age < SOON_S)


# --------------------------------------------------------------- messages

UNREAD = ("this helper's plan usage cannot be read: no reading of it was "
          "made in the last hour")
#: What puts the reading back: the first part for whoever is at the
#: computer (``helper usage`` says it), all of it for the Operator.
REMEDY = ("the loop must be started with `tigerharness helper start` (in "
          f"place of `{vendors.VENDOR_CLIS[VENDOR]}`) in the clone, and a "
          "helper set up before that needs `tigerharness helper setup` run again there first "
          "(docs/add-a-computer.md)")
FIX = ("`tigerharness helper usage`, in a terminal in the clone, says "
       f"why; {REMEDY}")
#: What a message at a line says of a limit reset early, as the Operator
#: may: it is no wait for the reset's date.
EARLY = (f"A limit reset early, before its time, shows here within "
         f"{RESET_SHOWS_MIN} minutes")


def wait_message(held: Hold) -> str:
    """What ``wait`` prints when its time limit comes while it is held."""
    if held.unread:
        return (f"Paused: {UNREAD}, so it takes no work order. Tell the "
                f"Operator in a line, once in this session: {FIX}. Then "
                f"start the wait again.")
    early = f" {EARLY}." if held.soon else ""
    return (f"Paused at the usage line: {held.why()}, {held.read_text()}. "
            f"It takes no work order {held.until_text()}, or sooner: it "
            f"looks each minute.{early} Start the wait again, silently: "
            f"the roll call shows the pause.")


def take_message(held: Hold, number: int) -> str:
    why = (UNREAD if held.unread else f"it is at its usage line "
           f"({held.why()}), {held.read_text()}")
    early = f" {EARLY} of the reset: try again then." if held.soon else ""
    return (f"Paused: {why}. Nothing was taken. Start the wait again "
            f"without skipping issue #{number}: it offers the order again "
            f"once the helper is below its lines.{early}")


def check_message(held: Hold, number: int) -> str:
    why = (UNREAD if held.unread
           else f"this helper is at its usage line ({held.why()}), "
                f"{held.read_text()}")
    early = f" {EARLY} of the reset." if held.soon else ""
    return (f"The order in issue #{number} stands, but {why}. Stop at a "
            f"safe point: finish the git step you are on, push only whole "
            f"commits, open or mark no pull request, and answer \"{ANSWER}\" "
            f"The order stays taken, and the loop continues it once the "
            f"helper is below its lines.{early}")


# ------------------------------------------------------- reading and start


def follow(parent: int, *, trust: Path | None = None,
           beside: Callable[[bool], object] = lambda ended: None,
           read: Callable[..., object] = usage_guard.read,
           ppid: Callable[[], int] = os.getppid,
           sleep: Callable[[float], None] = time.sleep,
           clock: Callable[[], float] = time.time) -> int:
    """Keep the reading fresh while the process *parent* runs: it is
    Claude Code, which ``helper start`` became. While the reading holds
    the helper at a line of its trust file *trust*, read again at each
    look, so that a limit reset early shows soon (:data:`EARLY`). A reader
    whose parent has gone is given to another (its parent process number
    changes), and ends. At each look it calls *beside*
    (:func:`.helper.keep_watchers`) with False, and with True once *parent*
    has ended."""
    log.info("helper usage: reading the plan usage while process %d runs",
             parent)
    while ppid() == parent:
        # Never raises; a reader that died leaves the helper held.
        read(clock(), lines=_lines_in(trust))
        beside(False)
        sleep(FOLLOW_S)
    beside(True)
    log.info("helper usage: process %d has ended: the reader ends", parent)
    return 0


def _lines_in(trust: Path | None) -> dict[str, usage_guard.Line]:
    """The lines of the trust file *trust*, read again at each look, so a
    change counts at once; none when there is no such file, or it cannot
    be read: then the reader asks every five minutes, as before it knew
    them. The sandbox cannot write the file; a planted one, or a planted
    clone around the reader, changes only how often it asks."""
    if trust is None:
        return {}
    try:
        return lines(github.load_config(trust))
    except github.SetupError:
        return {}


#: How ``start`` starts the reader and becomes Claude Code: names the
#: suite replaces (``tests/conftest.py``), so no test starts either.
_spawn: Callable[..., object] = subprocess.Popen
_execv: Callable[[str, list[str], dict[str, str]], object] = os.execve
#: Set for the session ``start`` becomes: a process beside it, outside its
#: sandbox, keeps its orders' watchers running.
BESIDE_ENV = "TIGERHARNESS_HELPER_BESIDE"


def start(args: list[str], out: TextIO, *, program: str,
          spawn: Callable[..., object] | None = None,
          execv: Callable[[str, list[str], dict[str, str]], object]
          | None = None,
          env: dict[str, str] | None = None) -> int:
    """Start the reader, then become Claude Code with *args*, in
    this terminal. Returns only when it could not (exit 1)."""
    spawn = spawn or _spawn
    execv = execv or _execv
    adapter = vendors.adapter(VENDOR)
    try:
        argv = adapter.helper.command(args)  # type: ignore[union-attr]
    except FileNotFoundError as exc:
        print(f"tigerharness helper: {exc}: install {adapter.title} for this "
              f"login (docs/add-a-computer.md). Nothing was started.",
              file=out)
        return 1
    env = dict(os.environ if env is None else env)
    session = {**env, **adapter.helper.start_env(),  # type: ignore[union-attr]
               BESIDE_ENV: "1"}
    try:
        env["HOME"] = str(github.real_home())  # where reading_path() looks
        env[BESIDE_ENV] = "1"  # the watchers it starts say the same
    except github.SetupError as exc:
        print(f"tigerharness helper: {exc}. Nothing was started.", file=out)
        return 1
    try:
        spawn([program, "helper", "usage", "--follow", str(os.getpid())],
              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
              stderr=subprocess.DEVNULL, start_new_session=True, env=env,
              close_fds=True)
    except OSError as exc:
        log.warning("helper start: the reader could not start: %s", exc,
                    extra=ALSO_PRINTED)
        print(f"tigerharness helper: the reader of the plan usage could not "
              f"start ({exc.strerror or exc}): without it the helper takes "
              f"no work order. Nothing was started.", file=out)
        return 1
    log.info("helper start: the reader runs; starting %s", argv[0])
    out.flush()
    sys.stderr.flush()
    try:
        execv(argv[0], argv, session)
    except OSError as exc:
        log.warning("helper start: %s could not start: %s", argv[0], exc,
                    extra=ALSO_PRINTED)
        print(f"tigerharness helper: {argv[0]} could not start "
              f"({exc.strerror or exc}).", file=out)
    return 1


# ------------------------------------------------------------ helper usage


def describe(cfg: Config) -> str:
    line = dict(cfg.usage_lines)
    return (f"Helper {cfg.helper} takes no new work order at or past "
            f"{line['5-hour']}% of its 5-hour limit or {line['weekly']}% of "
            f"its weekly limit (its own {vendors.adapter(VENDOR).plan} plan).")


def _ago(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 1:
        return "less than a minute ago"
    return (f"{minutes} minute(s) ago" if minutes < 120
            else f"{minutes // 60} hour(s) ago")


def show(cfg: Config, now: float) -> list[str]:
    """``helper usage`` without a change: the lines, the last reading,
    and whether the helper is held, for the person at the computer."""
    reading = usage_guard.last(reading_path())
    said = [describe(cfg)]
    if reading.read_at:
        limits = ", ".join(w.shown(now) for w in reading.limits)
        said.append(f"Its plan, read {_ago(max(now - reading.read_at, 0))}: "
                    f"{limits}.")
    else:
        said.append("Its plan has not been read on this login yet.")
    if reading.error:
        said.append(f"The last try failed: {reading.error}")
    held = hold(cfg, now)
    if held is None:
        said.append("It takes work orders.")
    elif held.unread:
        said.append(f"Paused: {UNREAD}. Fix: {REMEDY}.")
    else:
        early = f" {EARLY}." if held.soon else ""
        said.append(f"Paused at its usage line ({held.why()}), "
                    f"{held.until_text()}.{early}")
    return said


def set_lines(path: Path, cfg: Config, given: dict[str, int],
              out: TextIO) -> int:
    """``helper usage --five-hour N --weekly N``: write the lines *given*
    (by limit name), keeping the other."""
    new = replace(cfg, usage_lines=usage_lines(given, dict(cfg.usage_lines)))
    if new != cfg:
        write_config(path, new)
        print(f"Written: {path}. A wait running now keeps its old lines "
              f"until it is started again.", file=out)
    print(describe(new), file=out)
    return 0
