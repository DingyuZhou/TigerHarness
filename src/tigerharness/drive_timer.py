"""A drive timer per team: work the journal on a schedule (ADR 0014).

This replaces the autodrive daemon with four systemd *user* units:

- ``claude-drive-<team>.service``, the **dispatcher**: a oneshot that
  checks the journal and starts a drive for each task the team works on
  now (:func:`dispatch`), then ends, in about a second;
- ``claude-drive-<team>@.service``, the **drive** template: its instance
  ``claude-drive-<team>@<task-id>.service`` runs one ``claude -p`` session
  in the team root, with the ``drive-journal`` skill, on that one task;
- ``claude-drive-<team>.timer``, which starts the dispatcher two minutes
  after the timer starts, then a fixed interval (10 minutes by default)
  after each check ends;
- ``claude-drive-<team>.path``, the watcher, which starts the dispatcher
  as soon as a task folder appears in ``journal/active/`` (``journal
  new``, ``journal answer``) or leaves it. It has no ``[Install]``
  section: the timer ``Wants=`` it and it is ``PartOf=`` the timer, so the
  timer stays the one switch. Writes inside a task folder (a claim, a
  release with work left) and a crash change nothing it watches; the
  timer catches those.

So however many tasks a team works on at once, it has one timer, one
watcher and one gate. **How many** is the team's board setting
(``journal parallel``, :mod:`tigerharness.journal.board`), 1 by default:
the dispatcher starts drives while fewer than that many of the team's
drives run (:meth:`SweepResult.picks
<tigerharness.journal.sweep.SweepResult.picks>`). A drive is its own unit
because systemd never starts a unit that is already running: one unit
cannot run two drives. It is named after its task, so systemd itself
refuses a second drive on one task (on top of the claim lock), and the
dispatcher, not a model session, decides which task each drive gets: two
drives never race for one task, and no session starts only to find its
task gone. The drive's prompt names its task; the skill claims that one.

``tigerharness journal due`` gates every check, through a small
``/bin/sh`` wrapper (:data:`GATE_SCRIPT`). ``due`` exits 10 when no drive
would claim anything, and the wrapper turns exactly that code into a quiet
skip, so an idle queue costs a file walk and never a model session. Every
other failure, whether ``due`` refusing with 255 (an unreadable journal, or a
session that would bill the API), a crash, a usage error from an old
tigerharness or a missing binary, becomes exit 255. The unit then fails,
and ``ExecStopPost`` runs ``drive-timer report``, which DMs the Operator at
most once a day per kind of failure (a drive's, per task too). Without the
wrapper systemd would treat any exit from 1 to 254 as a skip, and a broken
tigerharness would skip every run in silence. Success is silent: the skill
itself notifies on done, blocked or needs input. Each drive runs the same
report when it stops.
After each check, skipped or not, the report also tells the Operator of a
task that has run out of tries, which no check starts a drive for.
For a team with a Slack log channel, ``run`` and ``report`` also post
the status feed (:mod:`tigerharness.drive_feed`) there. After each check
``report`` also pauses the team's running drives when the plan is
used to one of the team's usage lines (:mod:`tigerharness.usage_guard`)
or its work hours are over (:mod:`tigerharness.work_hours`).

A machine-wide limit caps how many drives run at once across every team
of this user (:mod:`tigerharness.drive_slots`). ``journal due`` also skips
quietly when every drive slot is in use, the dispatcher starts no more
drives than there are free slots, and a drive's ``ExecStart`` runs
the session through ``drive-timer run`` (:func:`run_drive`), which holds a
slot for as long as the session runs and exits as it did. A drive that
loses the last slot to another team's between the check and its start
exits :data:`NO_SLOT_EXIT`, which the unit counts as success: a quiet
skip too.

The dispatcher never overlaps itself (neither trigger starts a service
that is still running, and ``OnUnitInactiveSec`` counts from the end of
the last check), so its count of running drives cannot go stale under it.
A drive is ``Type=exec``: ``systemctl start`` returns once its process
runs, so the next check sees it. Neither unit has a start rate limit
(``StartLimitIntervalSec=0``): with systemd's default, five quick gate
skips in ten seconds (a few tasks queued behind a busy one) fail the
service and kill the watcher for good. ``RuntimeMaxSec=4h`` caps one
drive. There is no budget cap unless one is given at install time; the
Operator runs drives uncapped by design.

Each unit has a memory and a process limit (:data:`DRIVE_LIMITS`,
:data:`CHECK_LIMITS`), so a runaway (a test reading ``/dev/zero``, a fork
bomb) stays inside its own unit: the kernel stops it there and touches
nothing else. A drive may use three quarters of the computer's memory and
no swap, and a drive's processes are the first the kernel stops when the
computer as a whole runs out. A drive stopped by its limit
ends with result ``oom-kill``; the report says so in plain words
(:func:`_memory_words`) and its task is resumed as after any crash. A
process started through ``systemd-run`` or ``systemctl start`` runs in a
unit of its own, outside these limits. ``init --refresh`` writes the
limits into an installed team's units, and its ``daemon-reload`` applies
the memory and process limits to running drives at once (measured,
systemd 262); a drive started before it keeps its old OOM score.

A team installed before parallel drives has the drive in the service
itself (it runs the session); ``drive-timer install`` (or ``init
--refresh``) turns that unit into the dispatcher and adds the template,
keeping its settings. A drive still running in the old unit finishes
(the check keeps its four-hour ``TimeoutStartSec``, which a
``daemon-reload`` applies to the running unit), and no check runs until
it ends; but the same reload gives it the check's small memory limit, so
one that holds more is stopped and resumed as after a crash. (That shape
was only ever on ``develop``, 2026-12-08 to 09, and never released.)

The patterns are :mod:`tigerharness.systemd`'s, and so are its
helpers, called through the module so the suite's sandbox applies:
ownership by content (the service belongs to the team whose root is its
``WorkingDirectory``; the timer goes with the service of the same name),
``--force`` to repoint a same-named unit, atomic writes, and the same
escaping. ``TIGERHARNESS_DRIVE_UNIT=<service>`` is set in the service, so
every command the drive runs knows it lives inside the unit: ``remove``
and ``dismiss`` refuse there, because stopping the service would end them
halfway. ``install`` is safe there: it never stops or starts the service.

Linux only. What is one vendor's (the command line, the checks of its guard,
how a run ends) is asked of the adapter of the vendor that works the
team's drives (:func:`tigerharness.vendors.of_drives`, ADR 0019), and for the
task of a teammate who works on another vendor, of that one's: only when the
drive unit names it (``--also``, :func:`_also`), since a drive can write the
roster and one line there must not spend another plan.
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import json
import logging
import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Collection, Mapping, Sequence

from . import (
    _version, markers, notebooks, one_login, persona_model, shims, vendors,
)
from ._logging import ALSO_PRINTED
from . import systemd as sd
from .journal.models import Status
from .journal.sweep import SweepResult
from .vendors.answers import (
    CannotStart, Drive, Job, Problem, about_tools, describe,
    guard_is_fine, told_key,
)

if TYPE_CHECKING:
    from .vendors.answers import Adapter, Look

log = logging.getLogger("tigerharness.drive_timer")

#: Of every drive unit's name, whatever the vendor: installed units have it.
UNIT_PREFIX = "claude-drive-"
#: Set in each drive unit (to the instance's own name, ``%n``), so it
#: reaches the drive's session and every command that session runs
#: (:mod:`tigerharness.markers`, which reads it with the worker's).
INSIDE_ENV = markers.DRIVE_ENV
#: Set by systemd for ``ExecStopPost=`` (systemd.exec(5)).
RESULT_ENV = "SERVICE_RESULT"
EXIT_CODE_ENV = "EXIT_CODE"
EXIT_STATUS_ENV = "EXIT_STATUS"

#: The drive's prompt; ``{task}`` becomes the instance name (``%i``), its
#: task's id.
PROMPT = (
    "Use the drive-journal skill to work task {task}: claim that task and "
    "work it until it is done, blocked or needs input, then stop."
)
#: The task ids a drive unit can be named after: an instance name holds
#: letters, digits, ``_``, ``.`` and ``-`` only, and the whole unit name at
#: most 255 characters (:func:`drive_unit_name`). Every id ``journal new``
#: mints fits; a task folder named otherwise by hand is driven by hand.
_UNIT_TASK_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_UNIT_NAME_MAX = 255
#: ActiveStates of a drive that runs, or is starting or stopping.
_RUNNING_STATES = frozenset({"active", "activating", "deactivating",
                             "reloading", "refreshing"})
DEFAULT_INTERVAL_MIN = 10
#: Service results that are not failures: a finished drive, and the quiet
#: skip the gate wrapper asks for (``journal due`` exit 10 only).
QUIET_RESULTS = frozenset({"success", "exec-condition"})
STATE_FILE = ".drive-timer.json"
NOTE_EVERY_S = 24 * 3600
#: What the report prints when a key's note was sent in that time.
ALREADY = "already reported today"
#: Install's value for "clear this setting" (``--max-turns none``).
CLEAR = "none"

#: The unit's gate. ``$1`` is the team's tigerharness, ``$2`` the journal.
#: ``journal due`` exit 0 runs the drive; exit ``{skip}`` (``due.DUE_NO``)
#: becomes 1, which systemd's ``ExecCondition=`` treats as a quiet skip;
#: anything else, a crash or a missing binary included, becomes 255, which
#: fails the unit so ``drive-timer report`` speaks up.
GATE_SCRIPT = (
    '"$1" journal --journal-dir "$2" due; c=$?; '
    '[ "$c" -eq 0 ] && exit 0; [ "$c" -eq {skip} ] && exit 1; exit 255'
)
#: The unit's failure note. ``$1`` is the team's tigerharness, ``$2`` the
#: team root.
REPORT_SCRIPT = '"$1" drive-timer report --team-dir "$2"'
#: The drive's command. ``$1`` is the team's tigerharness, ``$2`` the team
#: root, and the rest the session's command, which ``drive-timer run``
#: starts once it holds a drive slot.
RUN_SCRIPT = 't=$1 d=$2; shift 2; exec "$t" drive-timer run --team-dir "$d" -- "$@"'
#: Added to it for each vendor that a teammate works on beside the team's own:
#: the drive may start that one's tool (ADR 0019, section 10).
ALSO_WORD = "--also"
#: The dispatcher's command. ``$1`` is the team's tigerharness, ``$2`` the
#: team root. With drives off it ends in :data:`DRIVES_OFF_WORDS`; drives
#: as the backup (the default) add nothing, so the command of every unit
#: installed before workers stays as it was.
DISPATCH_SCRIPT = 'exec "$1" drive-timer dispatch --team-dir "$2"'
DRIVES_OFF_WORDS = " --drives off"
#: When the check starts drives (``install --drives``): ``backup``, only
#: while no worker of the team is open (the adapter's ``workers.open``;
#: with no worker server that is always, as before workers); ``off``, never
#: (the check's other work goes on).
BACKUP = "backup"
OFF = "off"
DRIVES = (BACKUP, OFF)
#: How long :func:`stop_drive` waits: systemd gives a drive that ignores
#: the stop signal 90 s before it kills it, and then runs its report.
STOP_WAIT_S = 150.0
#: How long :func:`_has_job` waits. It runs in the unit's ``ExecStopPost``,
#: which systemd gives 90 s, with a Slack note still to send.
JOB_WAIT_S = 10.0
#: ``drive-timer run``'s exit when every drive slot is in use (EX_TEMPFAIL).
#: The unit lists it in ``SuccessExitStatus=``, so it is a quiet skip.
NO_SLOT_EXIT = 75
#: How long a drive waits for another job on its login: long enough for one
#: question (``tigerharness ask``), not for a drive.
LOGIN_WAIT_S = 300.0
#: ``drive-timer run``'s exit when the limit file or the slot folder
#: cannot be used: the unit fails, and the report says why.
SLOT_ERROR_EXIT = 254
#: ``drive-timer run``'s exit when the session's program cannot be
#: started, as a shell says it: 127 not found, 126 found but not runnable.
NOT_FOUND_EXIT = 127
NOT_RUNNABLE_EXIT = 126
#: ``drive-timer run``'s exit when the team's hard-limits guard is not in
#: force (the adapter's answers ``ready`` and ``look``; EX_NOPERM): no
#: session starts, the unit fails, and the report tells the Operator what
#: is wrong.
GUARD_EXIT = 77
#: The program of the health check's command, ``drive-timer run -- true``:
#: it offers no tools (:func:`_offers_no_tools`).
NO_TOOLS = "true"
#: How long the report's look at a drive's tools (the adapter's answer
#: ``look``) waits for the program's start line (:func:`_tools_problems`),
#: and how long its two looks may wait in all when new tools are turned
#: off: it runs inside ``ExecStopPost=``, which systemd ends after 90 s,
#: and a look can take up to 14 s more to stop.
REPORT_LOOK_S = 20.0
REPORT_TOTAL_S = 30.0
#: Both scripts run under ``/bin/sh`` with the paths as arguments, never
#: inside the script, so no path is parsed by the shell. It also keeps
#: tigerharness out of the executable slot, where systemd refuses a path
#: with a quote in it (a team folder named O'Neil, say).
SHELL = "/bin/sh"
#: ``$0`` of each script, so its errors name it.
GATE_NAME = "drive-gate"
REPORT_NAME = "drive-report"
RUN_NAME = "drive-run"
DISPATCH_NAME = "drive-dispatch"
#: ``drive-timer dispatch``'s exit when it could not start every drive it
#: picked (or could not tell which run): the unit fails, and the report
#: says to read the log.
DISPATCH_FAILED_EXIT = 1

#: A drive's limits, as ``[Service]`` lines. A share of the computer's
#: memory, so it fits any computer. Over 110 drives here (2026-12) the
#: median peak was 0.9 GB and 9 in 10 stayed under 2.7 GB; the two
#: biggest that ended well, 9.2 GiB (with 1 GiB of swap) and 10.7 GiB
#: (fuzzers, mutation runs and memory probes, page cache counted), fit
#: under 75% of 15.6 GiB; the two kills, 13.8 and 13.9 GiB with 5 to 6
#: GiB of swap on top, would have stopped here. No swap: swap counts too,
#: or a runaway fills it first. (A swap share is no fit for any computer:
#: systemd 262 reads ``MemorySwapMax=25%`` as a quarter of the memory, not
#: of the swap, measured on an installed unit.) The rest of the computer
#: keeps a quarter of the memory and all of the swap. Live drives ran 26
#: to 47 tasks (threads count), the fork bomb about 2,700.
#: ``OOMScoreAdjust``: when the computer as a whole runs out (two drives
#: running away at once, say), the kernel stops a drive's process before
#: anything at the user's default (200 here). ``OOMPolicy=stop``
#: (systemd's default, written out) then ends the whole drive.
DRIVE_LIMITS = (
    ("MemoryMax", "75%"),
    ("MemorySwapMax", "0"),
    ("TasksMax", "512"),
    ("OOMScoreAdjust", "500"),
    ("OOMPolicy", "stop"),
)
#: The check's limits: a fixed size, since a one-second job does not grow
#: with the computer. It peaked at 64 to 160 MiB here (2026-12-12 to 19),
#: the hand-off a drop-in runs after it included. A unit its
#: ``OnFailure=`` starts (the watchdog) runs outside them.
CHECK_LIMITS = (
    ("MemoryMax", "512M"),
    ("MemorySwapMax", "0"),
    ("TasksMax", "64"),
)
#: The cgroup v2 hierarchy, and where a process finds its own group there.
#: ``ExecStopPost=`` runs in the unit's group, so the report reads the
#: unit's memory and process counters (:func:`_memory_words`,
#: :func:`_tasks_words`).
CGROUP_ROOT = Path("/sys/fs/cgroup")
PROC_CGROUP = Path("/proc/self/cgroup")
#: The most the report reads of one kernel file.
_CGROUP_READ_MAX = 4096

_MODEL_RE = persona_model.SHAPE
_BUDGET_RE = re.compile(r"^[0-9]+(\.[0-9]+)?$")
#: systemd's prefixes on an ``Exec*=`` executable (``-`` ignores failure).
_EXEC_PREFIXES = "-@:+!"
_PROBE_TIMEOUT_S = 60.0
#: ``systemctl list-timers`` NEXT column: "Tue 2026-12-08 12:05:41 PST".
#: The first line of every unit the generator writes, followed by the
#: sha256 of the rest of the file. A unit whose stamp matches is exactly as
#: rendered; anything else (an edit, or a unit from before stamps) is
#: treated as edited by hand. The Remote Control unit carries it too.
STAMP_PREFIX = sd.STAMP_PREFIX

_NEXT_RE = re.compile(r"^\s*(\w{3} \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \S+)\s")

Runner = sd.Runner


def _command(team_dir: Path | None) -> Drive:
    """How the vendor of *team_dir*'s drives runs one: its adapter's answer
    ``command``."""
    answer: Drive = shims.answer(vendors.of_drives(team_dir), "command")
    return answer


def _cli(team_dir: Path) -> str:
    """The name of the program that works *team_dir*'s drives."""
    return vendors.VENDOR_CLIS[vendors.of_drives(team_dir).name]


# ---------------------------------------------------------------- settings


@dataclass(frozen=True)
class DriveSettings:
    """What the operator chose at install time. Validated on creation, so
    nothing that reaches a unit line can break out of it."""

    model: str | None = None
    max_budget_usd: str | None = None
    max_turns: int | None = None
    interval_min: int = DEFAULT_INTERVAL_MIN
    drives: str = BACKUP

    def __post_init__(self) -> None:
        if self.drives not in DRIVES:
            raise ValueError(f"--drives must be {' or '.join(DRIVES)}, not "
                             f"{self.drives!r}")
        if self.model is not None and not _MODEL_RE.match(self.model):
            raise ValueError(f"not a model name: {self.model!r}")
        if self.max_budget_usd is not None and not (
            _BUDGET_RE.match(self.max_budget_usd)
            and float(self.max_budget_usd) > 0
        ):
            raise ValueError(
                f"--max-budget-usd must be a positive number of dollars, "
                f"not {self.max_budget_usd!r}"
            )
        if self.max_turns is not None and self.max_turns < 1:
            raise ValueError(f"--max-turns must be 1 or more, not {self.max_turns}")
        if self.interval_min < 1:
            raise ValueError(
                f"--interval must be 1 minute or more, not {self.interval_min}"
            )

    def describe_drive(self) -> str:
        return (
            f"model {self.model or 'the CLI default'}, "
            f"budget {'$' + self.max_budget_usd if self.max_budget_usd else 'uncapped'}, "
            f"turns {self.max_turns or 'uncapped'}"
        )

    def describe(self) -> str:
        return (f"{self.describe_drive()}, every {self.interval_min} min "
                f"after a check ends, {describe_drives(self.drives)}")


def describe_drives(drives: str) -> str:
    """When the check starts drives, in words (:data:`DRIVES`)."""
    if drives == OFF:
        return "drives off (workers do the work)"
    return "drives only while no worker is open"


def _dispatch_script(drives: str) -> str:
    """The dispatcher's script for *drives* (:data:`DISPATCH_SCRIPT`)."""
    return DISPATCH_SCRIPT + (DRIVES_OFF_WORDS if drives == OFF else "")


def _run_script(also: Sequence[str]) -> str:
    """The drive's script (:data:`RUN_SCRIPT`), which may start the tools of
    the vendors *also* too."""
    words = "".join(f" {ALSO_WORD} {name}" for name in also)
    return RUN_SCRIPT.replace(' -- "$@"', f'{words} -- "$@"')


def also_in(service: Path) -> tuple[str, ...]:
    """The vendors besides the team's own whose tools the installed drives of
    *service* may start; none when that cannot be read."""
    try:
        words = _exec_words(_drive_unit(service), "ExecStart")
    except (OSError, ValueError):
        return ()
    script = words[2].split() if _runs_in_slot(words) else []
    return tuple(name for word, name in zip(script, script[1:])
                 if word == ALSO_WORD and name in vendors.VENDORS)


def may_start(team_dir: Path, vendor: str) -> bool:
    """Whether the team's drive timer may start the tool of *vendor*, another
    than the team's own. True also when the team has no timer: then nothing
    starts by itself, and nothing is to be put right in one."""
    service = sd.default_unit_dir() / service_name(team_dir)
    return (sd.read_working_directory(service) != team_dir.resolve()
            or vendor in also_in(service))


def installed_drives(team_dir: Path) -> str:
    """When the team's installed check starts drives (:data:`DRIVES`)."""
    service = sd.default_unit_dir() / service_name(team_dir)
    try:
        words = _exec_words(service, "ExecStart")
    except (OSError, ValueError):
        return BACKUP
    return OFF if words[2:3] == [_dispatch_script(OFF)] else BACKUP


class HandEdited(ValueError):
    """An installed ``ExecStart=`` holds words the generator never writes.

    A reinstall would drop them, so it refuses unless ``--force`` says to.
    """

    def __init__(self, service: Path, words: list[str]):
        self.words = words
        super().__init__(
            f"{service.name} was edited by hand: its ExecStart has "
            f"{' '.join(shlex.quote(w) for w in words)}, which the drive "
            f"timer does not write"
        )


def _exec_line_value(lines: list[str], key: str) -> str | None:
    """The last ``<key>=`` value, as systemd reads it (the last one wins)."""
    pattern = re.compile(rf"^{key}\s*=\s*(.*?)\s*$")
    value = None
    for line in lines:
        m = pattern.match(line.strip())
        if m:
            value = m.group(1)
    return value


def _exec_words(service: Path, key: str) -> list[str]:
    """The words of the unit's ``<key>=`` line, unquoted and unescaped as
    systemd does: ``%%`` everywhere, ``$$`` in the arguments only (no line:
    no words). Raises ValueError when they do not parse (unbalanced
    quotes: a hand edit)."""
    value = _exec_line_value(sd._unit_lines(service), key)
    if not value:
        return []
    try:
        words = shlex.split(value.replace("%%", "%"))
    except ValueError as exc:
        raise ValueError(f"{key}= does not parse: {exc}") from None
    return words[:1] + [w.replace("$$", "$") for w in words[1:]]


def _runs_in_slot(words: list[str]) -> bool:
    """Whether ``ExecStart=`` *words* run the session through ``drive-timer
    run`` (:data:`RUN_SCRIPT`), as units rendered since the drive limit
    do: ``/bin/sh -c <script> drive-run <tigerharness> <team> <program>
    ...``."""
    return (len(words) > 6 and words[0].lstrip(_EXEC_PREFIXES) == SHELL
            and words[1] == "-c" and words[3] == RUN_NAME)


def template_path(service: Path) -> Path:
    """The drive template beside the dispatcher *service*:
    ``claude-drive-<team>@.service``."""
    return service.with_name(service.name.removesuffix(".service") + "@.service")


def _drive_unit(service: Path) -> Path:
    """The installed unit whose ``ExecStart=`` runs the session: the drive
    template, or, for a team installed before parallel drives (no
    template), the service itself. Raises ValueError when the service is
    the dispatcher but its template is gone (:func:`template_missing`):
    the dispatcher's own ``ExecStart`` runs ``/bin/sh``, never a session."""
    template = template_path(service)
    if template.exists():
        return template
    if dispatches(service):
        raise ValueError(
            f"its drive template {template.name} is missing, so which "
            f"program the drives run, and with which settings, cannot be read")
    return service


def template_missing(service: Path) -> bool:
    """Whether *service* is the dispatcher but its drive template is gone
    (deleted by hand): no drive can start until the units are written
    again."""
    return dispatches(service) and not template_path(service).exists()


def dispatches(service: Path) -> bool:
    """Whether the installed *service* is the dispatcher, as units
    rendered since parallel drives are. False for a unit from before
    them (it runs the session itself), and for one that cannot be read."""
    try:
        words = _exec_words(service, "ExecStart")
    except (OSError, ValueError):
        return False
    return (len(words) > 3 and words[0].lstrip(_EXEC_PREFIXES) == SHELL
            and words[1] == "-c" and words[3] == DISPATCH_NAME)


def _drive_words(service: Path) -> list[str]:
    """The session's command in the installed drive, executable first
    (:func:`_drive_unit`): after the :data:`RUN_SCRIPT` wrapper, or the
    whole line in a unit from before the drive limit, which ran it
    directly. Raises ValueError as :func:`_exec_words` does."""
    words = _exec_words(_drive_unit(service), "ExecStart")
    return words[6:] if _runs_in_slot(words) else words


def runs_in_slot(service: Path) -> bool:
    """Whether the installed drive of *service* takes a drive slot. False
    for a unit from before the drive limit, and for one that cannot be
    read."""
    try:
        return _runs_in_slot(_exec_words(_drive_unit(service), "ExecStart"))
    except (OSError, ValueError):
        return False


def _written_for_another(service: Path) -> Adapter | None:
    """The vendor whose command the installed drive holds, when that is not
    the team's: the team changed its vendor since. A command that nobody
    writes is a person's edit, and None. Raises ValueError as
    :func:`_exec_words` does."""
    words = _drive_words(service)
    own = vendors.of_drives(sd.read_working_directory(service))
    if own.command is None or not own.command.read(words)[1]:
        return None
    for name in vendors.VENDORS:
        other = vendors.adapter(name)
        if (other.name != own.name and other.command is not None
                and not other.command.read(words)[1]):
            return other
    return None


def read_settings(
    service: Path, timer: Path, *, allow_unknown: bool = False,
) -> DriveSettings:
    """The settings the installed units carry: the drive's flags (as the
    vendor's adapter reads them, :attr:`Drive.read
    <tigerharness.vendors.answers.Drive.read>`) and the timer's interval.

    Raises ValueError when a value is there but not one :class:`DriveSettings`
    accepts, and :class:`HandEdited` (a ValueError) when ``ExecStart=``
    holds words the generator does not write, unless *allow_unknown*. So a
    reinstall never drops a cap or a hand-added flag silently.
    """
    found: dict[str, object] = {}
    command = _command(sd.read_working_directory(service))
    values, unknown = command.read(_drive_words(service))
    if unknown and _written_for_another(service):
        # Another tool's model and limits are not this one's.
        values, unknown = {}, []
    if unknown and not allow_unknown:
        raise HandEdited(service, unknown)
    found.update(values)
    if "max_turns" in found:
        found["max_turns"] = _int(found["max_turns"], "--max-turns")
    words = _exec_words(service, "ExecStart")
    if len(words) > 3 and words[3] == DISPATCH_NAME:
        found["drives"] = OFF if words[2] == _dispatch_script(OFF) else BACKUP
    interval = _exec_line_value(sd._unit_lines(timer), "OnUnitInactiveSec")
    if interval is not None:
        if not interval.endswith("min"):
            raise ValueError(f"OnUnitInactiveSec={interval} is not in minutes")
        found["interval_min"] = _int(interval.removesuffix("min"), "the interval")
    return DriveSettings(**found)  # type: ignore[arg-type]


def read_installed_bins(service: Path) -> tuple[Path | None, Path | None]:
    """The session's program and the ``tigerharness`` an installed service
    runs: the drive's program (:func:`_drive_words`), and the first argument
    after :data:`GATE_NAME` in the service's ``ExecCondition=``. None for a
    line that is missing, not in the generator's shape, or not an
    absolute path. Raises ValueError as :func:`_exec_words` does."""
    start = _drive_words(service)
    program = start[0].lstrip(_EXEC_PREFIXES) if start else ""
    gate = _exec_words(service, "ExecCondition")
    th = gate[4] if len(gate) > 4 and gate[3] == GATE_NAME else ""
    return tuple(  # type: ignore[return-value]
        Path(p) if os.path.isabs(p) else None for p in (program, th))


def _int(value: object, what: str) -> int:
    try:
        return int(str(value))
    except ValueError:
        raise ValueError(f"{what} is not a whole number: {value!r}") from None


# ---------------------------------------------------------------- naming


def service_name(team_dir: Path) -> str:
    return f"{UNIT_PREFIX}{sd.unit_slug(team_dir)}.service"


def timer_name(team_dir: Path) -> str:
    return f"{UNIT_PREFIX}{sd.unit_slug(team_dir)}.timer"


def path_name(team_dir: Path) -> str:
    return f"{UNIT_PREFIX}{sd.unit_slug(team_dir)}.path"


def template_name(team_dir: Path) -> str:
    return f"{UNIT_PREFIX}{sd.unit_slug(team_dir)}@.service"


def drive_pattern(team_dir: Path) -> str:
    """The glob that matches every drive unit of the team."""
    return f"{UNIT_PREFIX}{sd.unit_slug(team_dir)}@*.service"


def drive_unit_name(team_dir: Path, task_id: str) -> str | None:
    """``claude-drive-<team>@<task-id>.service``, the drive of *task_id*,
    or None when the id cannot name a unit (:data:`_UNIT_TASK_RE`)."""
    name = f"{UNIT_PREFIX}{sd.unit_slug(team_dir)}@{task_id}.service"
    if not _UNIT_TASK_RE.match(task_id) or len(name) > _UNIT_NAME_MAX:
        return None
    return name


def drive_task(team_dir: Path, unit: str) -> str | None:
    """The task id of the team's drive unit *unit*, or None when *unit* is
    not one of the team's drives."""
    prefix = f"{UNIT_PREFIX}{sd.unit_slug(team_dir)}@"
    if not (unit.startswith(prefix) and unit.endswith(".service")):
        return None
    return unit[len(prefix):-len(".service")] or None


def watched_dir(team_dir: Path) -> Path:
    """The folder the watcher watches: the journal's ``active/``."""
    return team_dir / "journal" / "active"


_arg = sd._exec_word


def _sh(script: str, name: str, *args: Path) -> str:
    """``/bin/sh -c '<script>' <name> <args>`` for an ``Exec*=`` line. The
    scripts hold no ``'``, ``%`` or backslash, so single quotes suffice."""
    words = " ".join(_arg(str(a)) for a in args)
    return f"{SHELL} -c '{script.replace('$', '$$')}' {name} {words}"


def gate_command(tigerharness_bin: Path, journal_dir: Path) -> str:
    """The ``ExecCondition=`` command (:data:`GATE_SCRIPT`)."""
    from .journal.due import DUE_NO

    return _sh(GATE_SCRIPT.replace("{skip}", str(DUE_NO)), GATE_NAME,
               tigerharness_bin, journal_dir)


# ---------------------------------------------------------------- render


_stamped = sd._stamped
stamp_matches = sd.stamp_matches


def _edited_by_hand(path: Path) -> bool:
    """An existing unit file whose render stamp does not match (a file that
    cannot be read counts as edited: nothing may overwrite it unasked)."""
    try:
        return not stamp_matches(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except (OSError, UnicodeDecodeError):
        return True


def _limit_lines(limits: tuple[tuple[str, str], ...]) -> str:
    """*limits* as unit lines, one ``Key=value`` each."""
    return "\n".join(f"{key}={value}" for key, value in limits)


def render_service(
    *, team_dir: Path, tigerharness_bin: Path, path_env: str,
    drives: str = BACKUP,
) -> str:
    """The dispatcher's text, starting drives as *drives* says
    (:data:`DRIVES`). Raises ValueError for a path that cannot be written
    into a unit (control characters, quotes, backslashes)."""
    name = service_name(team_dir)
    return _stamped(f"""\
[Unit]
Description=Journal check for team {sd._spec(team_dir.name)}: start a drive for each task due
# Two triggers start this service, and a quick burst of gate skips (tasks
# queued behind busy ones) would trip systemd's default start limit,
# failing this unit and stopping the watcher for good.
StartLimitIntervalSec=0

[Service]
Type=oneshot
WorkingDirectory={sd._spec(str(team_dir))}
Environment="PATH={sd._spec(path_env)}"
Nice=10
# A check takes about a second: it reads the journal and starts drives.
# The cap stays a drive's four hours: before parallel drives this unit was
# the drive, and an upgrade's daemon-reload re-arms a running unit's timer
# from when it started, so a shorter cap would kill a drive still running
# in it.
TimeoutStartSec=4h
# Limits: a runaway check stays inside this unit, where the kernel stops
# it and nothing else. What runs after the check in this unit (a drop-in's
# hand-off, say) has them too; a unit its OnFailure= starts does not.
{_limit_lines(CHECK_LIMITS)}
# The gate. `journal due` exit 10 (nothing a drive would claim) skips the
# check quietly. Any other failure (255 for an unreadable journal or a
# session that would bill the API, a crash, an old or missing
# tigerharness) becomes 255: the unit fails and the report below sends
# the Operator a note.
ExecCondition={gate_command(tigerharness_bin, team_dir / "journal")}
# Start {template_name(team_dir)} for each task the team works on now:
# at most `journal parallel` drives of this team at once, and no more than
# the computer's free drive slots; {describe_drives(drives)}.
ExecStart={_sh(_dispatch_script(drives), DISPATCH_NAME, tigerharness_bin, team_dir)}
ExecStopPost=-{_sh(REPORT_SCRIPT, REPORT_NAME, tigerharness_bin, team_dir)}
# Logs: journalctl --user -u {name.removesuffix(".service")}
StandardOutput=journal
StandardError=journal
SyslogIdentifier={name.removesuffix(".service")}
""")


#: Stands in for ``%i`` while a word is escaped (:func:`render_drive`):
#: plain, so quoting leaves it whole, and free of ``%`` and ``$``.
_TASK_MARK = "TIGERHARNESSTASKID"


def render_drive(
    *, team_dir: Path, program: Path, tigerharness_bin: Path,
    path_env: str, settings: DriveSettings, also: Sequence[str] = (),
) -> str:
    """The drive template's text: one instance per task, ``%i`` its id.
    *also*: the other vendors whose tools it may start.
    Raises ValueError as :func:`render_service`."""
    slug = sd.unit_slug(team_dir)
    stem = template_name(team_dir).removesuffix("@.service")
    command, cli = _command(team_dir), _cli(team_dir)
    words = " ".join(map(_arg, command.words(Job(
        program=str(program), prompt=PROMPT.replace("{task}", _TASK_MARK),
        name=f"drive-{slug}-{_TASK_MARK}", model=settings.model or "",
        max_budget_usd=settings.max_budget_usd or "",
        max_turns=str(settings.max_turns or ""))))).replace(_TASK_MARK, "%i")
    return _stamped(f"""\
[Unit]
Description=Journal drive for team {sd._spec(team_dir.name)}, task %i (one {command.called} session)
After=network-online.target
Wants=network-online.target
# A task resumed again soon after a quick end must still start.
StartLimitIntervalSec=0

[Service]
# Started by {service_name(team_dir)}, one instance per task. `exec`:
# starting it returns once the drive runs, so the next check counts it.
Type=exec
WorkingDirectory={sd._spec(str(team_dir))}
Environment="PATH={sd._spec(path_env)}"
Environment={INSIDE_ENV}=%n
Nice=10
# The hard cap on one drive. There is no budget cap unless one was given.
RuntimeMaxSec=4h
# Limits: a runaway (a test reading /dev/zero, a fork bomb) stays inside
# this drive, where the kernel stops it and nothing else; when the whole
# computer runs out, a drive goes first. A process started through
# systemd-run runs outside them. To change them, see "Limits" in
# docs/drive-timer.md: a drop-in, which a refresh leaves alone.
{_limit_lines(DRIVE_LIMITS)}
# `drive-timer run` holds a drive slot (a machine-wide limit shared by every
# team) for as long as {cli} runs, and exits as {cli} did. When another
# drive took the last slot first, it exits {NO_SLOT_EXIT}: a quiet skip.
ExecStart={_sh(_run_script(also), RUN_NAME, tigerharness_bin, team_dir)} {words}
SuccessExitStatus={NO_SLOT_EXIT}
ExecStopPost=-{_sh(REPORT_SCRIPT, REPORT_NAME, tigerharness_bin, team_dir)}
# Logs: journalctl --user -u {stem}@<task-id>
StandardOutput=journal
StandardError=journal
SyslogIdentifier=%N
""")


def render_timer(*, team_dir: Path, settings: DriveSettings) -> str:
    return _stamped(f"""\
[Unit]
Description=Start the journal drive for team {sd._spec(team_dir.name)} on a schedule
# The watcher starts and stops with this timer (it is PartOf= the timer).
Wants={path_name(team_dir)}

[Timer]
Unit={service_name(team_dir)}
# The first check comes soon after the timer starts (at boot, or install);
# each later one comes a fixed time after the last check ended, so checks
# never overlap. Drives run in units of their own and may.
OnActiveSec=2min
OnUnitInactiveSec={settings.interval_min}min
AccuracySec=30s
Persistent=false

[Install]
WantedBy=timers.target
""")


def render_path(*, team_dir: Path) -> str:
    """The watcher's text. Raises ValueError as :func:`render_service`."""
    return _stamped(f"""\
[Unit]
Description=Start the journal drive for team {sd._spec(team_dir.name)} as soon as a task lands
# Starting the timer starts this watcher (the timer Wants= it), and
# stopping or restarting the timer does the same to it: the timer is the
# one switch for the team's drives.
PartOf={timer_name(team_dir)}

[Path]
Unit={service_name(team_dir)}
# A task folder created in, moved into or moved out of active/ starts the
# check, whose gate (`journal due`) decides whether it starts a drive.
# Writes inside a task folder start nothing, and neither does a change made
# in the second or so a check runs: the timer catches those. One made while
# drives run is seen as usual. No MakeDirectory=: it would rebuild
# a team folder that was moved or deleted. A missing folder is watched
# through its parents, and its appearing counts as a change, so the first
# `journal new` of a new journal starts a drive, and the watcher works
# again once a moved team is back.
PathChanged={sd._spec(str(watched_dir(team_dir)))}
""")


# ---------------------------------------------------------------- ownership


def owned_services(team_dir: Path, unit_dir: Path) -> list[Path]:
    """Every ``claude-drive-*.service`` whose WorkingDirectory is *team_dir*,
    drive templates (``...@.service``) aside: a template goes with the
    service of its name (:func:`template_path`)."""
    team = team_dir.resolve()
    return [
        p for p in sorted(unit_dir.glob(f"{UNIT_PREFIX}*.service"))
        if "@" not in p.name and sd.read_working_directory(p) == team
    ]


def _triggers_then(service: Path) -> list[Path]:
    """*service*'s watcher and timer that exist, then *service*: the order
    to stop them in, so none can start a check once it is stopping."""
    return [u for u in (service.with_suffix(".path"),
                        service.with_suffix(".timer")) if u.exists()] + [service]


def owned_units(team_dir: Path, unit_dir: Path | None = None) -> list[Path]:
    """The team's drive-timer unit files: each owned service, preceded by
    its watcher and its timer and followed by its drive template, when
    they exist. Stopped in this order, nothing can start a new drive; the
    template's running drives are stopped by :func:`stop_target`."""
    units: list[Path] = []
    for service in owned_services(team_dir, unit_dir or sd.default_unit_dir()):
        units += _triggers_then(service)
        if template_path(service).exists():
            units.append(template_path(service))
    return units


def stop_target(unit: Path) -> str:
    """What ``systemctl stop`` takes to stop *unit*: its name, or for a
    template the glob of its instances, the running drives, say (a template
    itself is never running)."""
    return unit.name.replace("@.", "@*.")


def current_settings(
    team_dir: Path, unit_dir: Path | None = None, *, allow_unknown: bool = False,
) -> DriveSettings:
    """The installed settings of this team's drive units, or the defaults
    when it has none. Raises ValueError as :func:`read_settings` does."""
    team_dir = team_dir.resolve()
    service = (unit_dir or sd.default_unit_dir()) / service_name(team_dir)
    if sd.read_working_directory(service) != team_dir:
        return DriveSettings()
    return read_settings(service, service.with_suffix(".timer"),
                         allow_unknown=allow_unknown)


# ---------------------------------------------------------------- install


class Result(sd.Result):
    """What a command did, for the CLI to report."""

    def fail(self, message: str) -> "Result":
        self.ok = False
        self.messages.append(message)
        # Every Result is printed by the command that asked for it.
        log.warning("drive-timer: %s", message, extra=ALSO_PRINTED)
        return self


class _Refused(Exception):
    """A plan that cannot go ahead; the message says why and what to do."""


class _LeftAlone(Exception):
    """``init --refresh`` found hand-edited units and left them as they
    are; the message says so and how to take the new render."""


@dataclass(frozen=True)
class _Plan:
    service: Path
    timer: Path
    path: Path
    template: Path
    #: Where the program's path came from: "given", "installed" or "found".
    program_from: str
    settings: DriveSettings
    program: Path
    tigerharness_bin: Path
    path_env: str
    #: The tool the installed units start, when the team's is another now.
    before: str = ""
    #: The other vendors whose tools a drive may start, and what to say.
    also: tuple[str, ...] = ()
    also_said: tuple[str, ...] = ()

    def texts(self, team_dir: Path) -> dict[Path, str]:
        # The template before the service: a dispatcher must never start
        # drives from a template that is not there yet.
        return {
            self.template: render_drive(
                team_dir=team_dir, program=self.program,
                tigerharness_bin=self.tigerharness_bin,
                path_env=self.path_env, settings=self.settings,
                also=self.also),
            self.service: render_service(
                team_dir=team_dir, tigerharness_bin=self.tigerharness_bin,
                path_env=self.path_env, drives=self.settings.drives),
            self.timer: render_timer(team_dir=team_dir, settings=self.settings),
            self.path: render_path(team_dir=team_dir),
        }


def _plan(
    team_dir: Path, unit_dir: Path, *, settings: DriveSettings | None,
    program: Path | None, tigerharness_bin: Path | None,
    path_env: str | None, force: bool, refresh: bool = False,
) -> _Plan:
    """What :func:`install` would write, or :class:`_Refused`.

    A reinstall keeps what the installed units carry unless the caller
    names it: the settings, the PATH, and the paths of the session's
    program and ``tigerharness``. So ``init --refresh``, run from any shell or
    venv, re-renders the units with the binaries the Operator chose.

    A unit whose render stamp does not match was edited by hand (or comes
    from before stamps). With *refresh* that is :class:`_LeftAlone`;
    otherwise a refusal unless *force*, which says to overwrite.
    """
    service = unit_dir / service_name(team_dir)
    timer = unit_dir / timer_name(team_dir)
    path = unit_dir / path_name(team_dir)
    template = template_path(service)
    owner = sd.read_working_directory(service) if service.exists() else team_dir
    if owner != team_dir and not force:
        raise _Refused(
            f"{service.name} already drives {owner or 'an unreadable folder'}, "
            f"not {team_dir}. Two teams share a folder name; rename one, or "
            f"pass --force to repoint this unit.")
    others = [u.name for u in owned_services(team_dir, unit_dir) if u != service]
    if others:
        raise _Refused(
            f"{team_dir} is already driven by {', '.join(others)}. Two "
            f"timers on one journal would compete; remove that unit first.")
    owned = service.exists() and owner == team_dir
    installed = DriveSettings()
    program0 = th0 = before = None
    if owned:
        edited = [p.name for p in (service, timer, path, template)
                  if _edited_by_hand(p)]
        if edited and refresh:
            raise _LeftAlone(
                f"left {_and(edited)} unchanged: edited by hand (or "
                f"written before tigerharness stamped its units), so a "
                f"refresh does not overwrite it. To take the new render, run "
                f"`tigerharness drive-timer install --force --team-dir "
                f"{team_dir}`; that drops the edit.")
        try:
            installed = read_settings(service, timer, allow_unknown=force)
            program0, th0 = read_installed_bins(service)
            before = _written_for_another(service)
            if before is not None and refresh and not _a_person_asked():
                raise _LeftAlone(
                    f"note: left the drive timer as it is: it starts "
                    f"{before.title}, and configs/personas.yaml now names "
                    f"{vendors.of_drives(team_dir).title} for the team, but "
                    f"nobody was seen to ask for this. To change it, run "
                    f"`tigerharness init --refresh` in the team's folder "
                    f"yourself, or from a chat you opened. If the line is not "
                    f"yours, take it out.")
            if before is not None:
                program0 = None
        except HandEdited as exc:
            raise _Refused(
                f"{exc}. A reinstall would drop them. Pass --force to drop "
                f"them, or remove the unit and install again.") from None
        except ValueError as exc:
            raise _Refused(_unreadable(service, team_dir, exc)) from None
        if edited and not force:
            raise _Refused(
                f"{_and(edited)} {'were' if len(edited) > 1 else 'was'} "
                f"edited by hand (its render stamp does not match), and a "
                f"reinstall would overwrite the edit. Pass --force to "
                f"overwrite it, or remove the units and install again.")
    program_from = "given" if program else "installed" if program0 else "found"
    program = program or program0 or _command(team_dir).program()
    if program is None:
        cli = _cli(team_dir)
        raise _Refused(
            f"{cli} not found (looked in ~/.local/bin and on PATH). "
            f"Install {vendors.of_drives(team_dir).title}, or pass --{cli} "
            f"PATH.")
    tigerharness_bin = tigerharness_bin or th0
    if tigerharness_bin is None:
        bin_dir = sd.team_bin_dir(team_dir)
        if bin_dir is None:
            raise _Refused(
                f"the team's tigerharness was not found (looked in "
                f"{team_dir}/.venv/bin, {team_dir.parent}/.venv/bin and on "
                f"PATH, leaving out a temporary copy, such as one under "
                f"/tmp). Pass --tigerharness PATH.")
        tigerharness_bin = bin_dir / "tigerharness"
    program = program.absolute()
    tigerharness_bin = tigerharness_bin.absolute()
    if path_env is None:
        kept = (sd.read_unit_path_env(service) if owned and before is None
                else None)
        path_env = sd.path_with_bin_dir(
            kept or sd.service_path(os.environ.get("PATH", ""), program),
            tigerharness_bin.parent)
    also, path_env, said = _also(
        team_dir, also_in(service) if owned else (), path_env)
    return _Plan(
        service=service, timer=timer, path=path, template=template,
        program_from=program_from,
        settings=installed if settings is None else settings,
        program=program, tigerharness_bin=tigerharness_bin,
        path_env=path_env, before=before.title if before else "",
        also=also, also_said=said)


def _also(team_dir: Path, named: Sequence[str], path_env: str,
          ) -> tuple[tuple[str, ...], str, tuple[str, ...]]:
    """The other vendors whose tools the team's drives may start: those of
    the roster. *path_env*, the units' PATH, with the folder of each one's
    program; and what to say of them.

    The roster is a file that a drive can write, and a refresh also runs with
    nobody near (after an update, say). So one that nobody asked for
    (:func:`_a_person_asked`) names no vendor that the units have not *named*
    already; it only takes away those that left the roster."""
    wanted = vendors.others(team_dir)
    if isinstance(wanted, vendors.NoTool):
        return tuple(named), path_env, ()  # nobody knows: as it is
    also, said = [], []
    asked = bool(wanted) and _a_person_asked()
    for each in wanted:
        command: Drive = shims.answer(each, "command")
        if each.name not in named and not asked:
            said.append(
                f"note: the roster gives a teammate {each.title}, and the "
                f"timer may not start it yet: nobody was seen to ask for "
                f"this. To allow it, run `tigerharness init --refresh` in the "
                f"team's folder yourself, or from a chat you opened.")
            continue
        lacks = command.guard_lacks(team_dir, path_env)
        if lacks:
            said.append(
                f"note: the timer cannot start {each.title}: its "
                f"hard-limits guard runs {', '.join(lacks)}, which the units "
                f"cannot find or start (their PATH is {path_env}).")
            if each.name not in named:
                continue  # one named stays: the look before a drive holds it
        also.append(each.name)
        cli = vendors.VENDOR_CLIS[each.name]
        if shutil.which(cli, path=path_env) is None:
            program = command.program()
            if program is None:
                said.append(
                    f"note: `{cli}` was not found, so the tasks of the "
                    f"teammates on {each.title} wait. Install it, then run "
                    f"`tigerharness init --refresh`.")
            else:
                path_env = sd.path_with_bin_dir(path_env,
                                                program.absolute().parent)
        if each.name not in named:
            said.append(f"the timer may start {each.title} from now on, for "
                        f"the teammates whose `vendor:` names it.")
    return tuple(also), path_env, tuple(said)


def _a_person_asked() -> bool:
    """Whether somebody is there to have asked for this command: it runs under
    an agent's session that is no drive and no worker (a chat, as far as can be
    told), or in a terminal. Not in an update's own unit."""
    from .journal import limit, owner

    if markers.by_itself() or limit.in_own_unit("self", owner.PROC_ROOT):
        return False
    return owner.claiming_vendor() is not None or _has_terminal()


def _has_terminal() -> bool:
    """Whether this process has a terminal (its output may go elsewhere)."""
    try:
        os.close(os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY))
    except OSError:
        return False
    return True


def _unreadable(service: Path, team_dir: Path, exc: ValueError) -> str:
    """Why a reinstall refuses when the installed settings cannot be read,
    and the way out. ``--force`` does not render fresh from defaults: that
    would drop, without a word, whatever cap, model, interval or binaries
    the unit carries. ``remove`` first makes the reset a visible choice,
    and install then takes the settings given."""
    return (
        f"cannot read the installed settings of {service.name}: {exc}. Fix "
        f"the unit by hand, or run `tigerharness drive-timer remove "
        f"--team-dir {team_dir}` and install again with the settings you "
        f"want (--force does not reset it: that would drop its settings "
        f"silently).")


def _and(names: list[str]) -> str:
    """``a``, ``a and b``, ``a, b and c``."""
    return " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))


def _is_executable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def _probe(argv: list[str]) -> "subprocess.CompletedProcess[str]":
    """Run one preflight command. The suite replaces this with a recorder
    that succeeds (``tests/conftest.py``), so no test runs a team's binary
    by accident; tests that check the calls pass ``probe=``."""
    return subprocess.run(
        argv, check=False, capture_output=True, text=True,
        stdin=subprocess.DEVNULL, timeout=_PROBE_TIMEOUT_S,
    )


#: What the units run with the team's tigerharness, checked before any unit
#: is written: an old or broken one would fail every run.
PREFLIGHT = (("journal", "due", "--help"), ("drive-timer", "run", "--help"),
             ("drive-timer", "dispatch", "--help"),
             ("drive-timer", "report", "--help"))


def _preflight(tigerharness_bin: Path, probe: Runner) -> str | None:
    """Why *tigerharness_bin* cannot run the units' commands, or None."""
    for args in PREFLIGHT:
        argv = [str(tigerharness_bin), *args]
        shown = " ".join(args)
        try:
            proc = probe(argv)
        except (OSError, subprocess.SubprocessError) as exc:
            return f"`tigerharness {shown}` could not run: {exc}"
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "").strip().splitlines()
            return (f"`tigerharness {shown}` failed (exit {proc.returncode})"
                    f"{': ' + tail[-1] if tail else ''}")
    return None


def _systemctl_on(path_env: str) -> bool:
    """Whether *path_env*, the unit's PATH, finds ``systemctl``: the
    dispatcher runs it to start each drive. The suite replaces this with
    one that says yes (``tests/conftest.py``), since what the host has
    varies; its tests call the real one."""
    return shutil.which("systemctl", path=path_env) is not None


def _write(path: Path, text: str) -> None:
    """Write *text* to *path* atomically. The temporary file carries the
    writer's pid, so two writers at once (two drives' reports) never mix
    their halves: each replace is whole, and the last one wins."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def install(
    team_dir: Path,
    *,
    settings: DriveSettings | None = None,
    program: Path | None = None,
    tigerharness_bin: Path | None = None,
    path_env: str | None = None,
    unit_dir: Path | None = None,
    runner: Runner | None = None,
    probe: Runner | None = None,
    force: bool = False,
    start: bool = True,
    refresh: bool = False,
    linger_dir: Path = Path("/var/lib/systemd/linger"),
    user: str | None = None,
) -> Result:
    """Write the four units and, with *start*, enable and start the timer
    and start the watcher.

    Idempotent. It never starts or stops the service, so it is safe from
    inside a drive. A reinstall keeps what the installed units carry unless
    the caller gives it (:func:`_plan`): *settings* None keeps the settings,
    *path_env* None the PATH, and *program* / *tigerharness_bin* None
    the binaries. A hand-added ``ExecStart`` flag makes it refuse unless
    *force*. Before writing anything it runs the tigerharness the units
    will run (:data:`PREFLIGHT`, through *probe*) and refuses if that
    fails. A changed timer or watcher is restarted only if it is running
    (``try-restart``), so ``start=False`` (``init --refresh``) never wakes
    a timer the Operator stopped. Restarting the timer starts the watcher
    (the timer ``Wants=`` it), so a refresh that adds the watcher to a
    team installed without one turns it on exactly when the timer runs.

    A unit edited by hand (its render stamp does not match) is overwritten
    only with *force*; with *refresh* (``init --refresh``) it is left as
    it is, with a note, and the result is still ok. When the team's
    hard-limits guard is registered, the unit's PATH must find the program
    its hook runs (``python3``, or the ``#!`` interpreter of a hook
    registered by the script's path): a guard that cannot start lets every
    tool call through, and the drive runs with ``bypassPermissions``. The
    unit's PATH must also find ``systemctl``, which the dispatcher runs to
    start drives.
    """
    team_dir = team_dir.resolve()
    unit_dir = unit_dir or sd.default_unit_dir()
    result = Result(ok=True)
    if not sd._is_linux():
        return result.fail(
            f"the drive timer is four systemd user units (Linux); this "
            f"is {sys.platform!r}."
        )
    if runner is None:
        if not sd._have_systemctl():
            return result.fail(
                "systemctl not found: this machine has no systemd user "
                "manager to run the timer."
            )
        runner = sd._systemctl
    if not sd._is_team_root(team_dir):
        return result.fail(
            f"{team_dir} is not a team root (no configs/personas.yaml)."
        )
    result.unit_path = unit_dir / service_name(team_dir)
    try:
        plan = _plan(team_dir, unit_dir, settings=settings,
                     program=program, tigerharness_bin=tigerharness_bin,
                     path_env=path_env, force=force, refresh=refresh)
    except _Refused as exc:
        return result.fail(str(exc))
    except _LeftAlone as exc:
        result.messages.append(str(exc))
        log.info("drive-timer: %s", exc)
        return result
    if plan.program_from == "installed" and not _is_executable(plan.program):
        cli = _cli(team_dir)
        return result.fail(
            f"the {cli} the unit runs, {plan.program}, is not an "
            f"executable file any more. Pass --{cli} PATH.")
    if not _is_executable(plan.tigerharness_bin):
        # The unit's gate and its failure note both run it: a wrong path
        # would fail every run.
        return result.fail(
            f"{plan.tigerharness_bin} is not an executable file. Pass "
            f"--tigerharness PATH.")
    why = _preflight(plan.tigerharness_bin, probe or _probe)
    if why:
        return result.fail(
            f"{plan.tigerharness_bin} cannot run what the units need: {why}. "
            f"It is too old or broken; upgrade the team's tigerharness, or "
            f"pass --tigerharness PATH. Nothing was written.")
    if plan.before:
        result.messages.append(
            f"the timer started {plan.before} until now, and starts "
            f"{vendors.of_drives(team_dir).title} from now on. How often it "
            f"looks stays; a model or a limit given for {plan.before} goes.")
    result.messages += plan.also_said
    missing = _command(team_dir).guard_lacks(team_dir, plan.path_env)
    if missing:
        return result.fail(
            f"the team's hard-limits guard runs {', '.join(missing)}, which "
            f"the unit cannot find or start (its PATH is {plan.path_env}). "
            f"A guard that cannot start lets every tool call through, and "
            f"the drive runs with bypassPermissions. Put it on PATH (or fix "
            f"the hook) and install again. Nothing was written.")
    if not _systemctl_on(plan.path_env):
        return result.fail(
            f"the unit's PATH ({plan.path_env}) does not find systemctl, "
            f"which the check runs to start each drive. Install from a "
            f"shell whose PATH has it. Nothing was written.")

    timer, watcher = plan.timer, plan.path
    unit = plan.template  # the first one written, for the message below
    try:
        existed = {u for u in (timer, watcher) if u.exists()}
        changed: set[Path] = set()
        for unit, text in plan.texts(team_dir).items():
            previous = unit.read_text(encoding="utf-8") if unit.exists() else None
            if previous == text:
                continue
            unit_dir.mkdir(parents=True, exist_ok=True)
            _write(unit, text)
            result.changed = True
            changed.add(unit)
            result.messages.append(f"wrote {unit}")
    except (OSError, ValueError) as exc:
        return result.fail(f"could not write {unit.name}: {exc}")

    if (start or result.changed) and not sd._run(runner, ["daemon-reload"], result):
        return result
    if start and not (sd._run(runner, ["enable", "--now", timer.name], result)
                      and sd._run(runner, ["start", watcher.name], result)):
        return result
    # The watcher first: restarting the timer restarts it anyway (PartOf=).
    for unit in (watcher, timer):
        if (unit in changed and unit in existed
                and not sd._run(runner, ["try-restart", unit.name], result)):
            return result
    if start:
        result.messages.append(
            f"{timer.name} enabled: it checks the journal 2 minutes after it "
            f"starts and {plan.settings.interval_min} min after each check "
            f"ends, and {watcher.name} starts a check as soon as a task lands "
            f"in {watched_dir(team_dir)}. Each check starts a drive "
            f"({template_name(team_dir)}) for each task due, as many at once "
            f"as `tigerharness journal parallel` says. Each drive: "
            f"{plan.settings.describe_drive()}."
        )
        result.messages += _vendor_notes(team_dir, plan)
        user = user or os.environ.get("USER") or Path.home().name
        if not (linger_dir / user).exists():
            result.messages.append(
                f"note: linger is off for {user}, so the timer runs only "
                f"while you are logged in. `sudo loginctl enable-linger "
                f"{user}` starts it at boot."
            )
    return result


def _vendor_notes(team_dir: Path, plan: _Plan) -> list[str]:
    """What the team's vendor makes of the install: the limits its tool does
    not know, and the vendor test that a drive needs first (for a tool that
    can skip the guard in silence)."""
    from . import vendor_trial

    vendor = vendors.of_drives(team_dir)
    known, _ = _command(team_dir).read(_command(team_dir).words(Job(
        program=str(plan.program), prompt="x", name="x",
        max_budget_usd=plan.settings.max_budget_usd or "",
        max_turns=str(plan.settings.max_turns or ""))))
    unused = [f"--{name.replace('_', '-')}"
              for name in ("max_budget_usd", "max_turns")
              if getattr(plan.settings, name) and name not in known]
    notes = [f"note: {vendor.title} has no such limit for one job, so "
             f"{' and '.join(unused)} changes nothing."] if unused else []
    untested = (vendor_trial.refusal(vendor, str(plan.program))
                if vendor.guard_seen is not None else "")
    if untested:
        notes.append(f"note: no drive starts yet: {untested}.")
    return notes


def remove(
    team_dir: Path,
    *,
    unit_dir: Path | None = None,
    runner: Runner | None = None,
) -> Result:
    """Stop, disable and delete this team's drive units (by content).

    The watcher and the timer go first, then the dispatcher, so none can
    start a drive halfway through; then every running drive of the team
    (:func:`stop_target`). A stopped drive's task stays resumable. A unit
    that fails to stop keeps every file, so a later ``remove`` can still
    find it. Refused in a session that runs by itself (a drive, whose own
    unit it would stop halfway, or a worker: :mod:`tigerharness.markers`).
    """
    team_dir = team_dir.resolve()
    runner = runner or sd._systemctl
    result = Result(ok=True)
    refused = markers.refused("removing the drive timer")
    if refused:
        return result.fail(refused)
    services = owned_services(team_dir, unit_dir or sd.default_unit_dir())
    if not services:
        result.messages.append(f"no drive timer serves {team_dir}")
        return result
    for service in services:
        units = _triggers_then(service)
        template = template_path(service)
        targets = [u.name for u in units]
        if template.exists():
            targets.append(stop_target(template))
        if not all(sd._run(runner, ["stop", t], result) for t in targets):
            result.messages.append(f"kept {service}: a drive may still run")
            continue
        for unit in units:
            # A disable failure (never enabled, or the watcher, which has
            # no [Install] section) must not keep the file.
            sd._run(runner, ["disable", unit.name], result)
            unit.unlink(missing_ok=True)
            result.messages.append(f"removed {unit}")
        if template.exists():  # a template has nothing to disable
            template.unlink()
            result.messages.append(f"removed {template}")
        result.changed = True
    sd._run(runner, ["daemon-reload"], result)
    return result


# ---------------------------------------------------------------- status


def _show(runner: Runner, unit: str, props: list[str], result: Result) -> dict[str, str]:
    args = ["show", unit, *(f"--property={p}" for p in props)]
    try:
        proc = runner(args)
    except (OSError, subprocess.SubprocessError) as exc:
        result.fail(f"systemctl --user show {unit} could not run: {exc}")
        return {}
    if proc.returncode != 0:
        result.fail(f"systemctl --user show {unit} failed (exit {proc.returncode})")
        return {}
    return dict(
        line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line
    )


def _next_run(runner: Runner, timer: str, result: Result) -> str:
    """The timer's next elapse, from the NEXT column of ``systemctl
    list-timers``. ``show``'s ``NextElapseUSecRealtime`` is empty for a
    monotonic timer such as this one (``OnUnitInactiveSec=``), so it
    cannot be used."""
    args = ["list-timers", "--all", timer, "--no-legend"]
    try:
        proc = runner(args)
    except (OSError, subprocess.SubprocessError) as exc:
        result.fail(f"systemctl --user list-timers could not run: {exc}")
        return "unknown"
    if proc.returncode != 0:
        result.fail(f"systemctl --user list-timers failed (exit {proc.returncode})")
        return "unknown"
    for line in proc.stdout.splitlines():
        if timer not in line.split():
            continue
        m = _NEXT_RE.match(line)
        if m:
            return m.group(1)
        return "not scheduled" if line.split()[0] in ("-", "n/a") else "unknown"
    return "not scheduled"


def status(
    team_dir: Path, *, unit_dir: Path | None = None, runner: Runner | None = None,
) -> Result:
    """The timer's next run, the watcher's state, the last check's result,
    why a vendor of the team can start no job, the team's setting and its
    drives, the drive slots, the plan's
    usage, whether the status feed is on, the tools drives turned off in
    the last week, the last failure note, and the Slack notifier's
    health.
    Warns when the team folder the units run in is gone."""
    from . import drive_feed, usage_guard
    from .journal.paths import JournalPaths
    from .slack_bridge.notify_health import status_lines

    team_dir = team_dir.resolve()
    unit_dir = unit_dir or sd.default_unit_dir()
    runner = runner or sd._systemctl
    result = Result(ok=True)
    services = owned_services(team_dir, unit_dir)
    if not services:
        return result.fail(f"no drive timer serves {team_dir}")
    service = services[0]
    timer = service.with_suffix(".timer")
    watcher = service.with_suffix(".path")
    lines = result.messages
    if not team_dir.is_dir():
        lines.append(
            f"warning:      the unit's WorkingDirectory {team_dir} no longer "
            f"exists, so every drive fails to start. Move the team back, or "
            f"`drive-timer remove` and install from its new folder.")
    try:
        lines.append(f"settings:     {read_settings(service, timer).describe()}")
    except ValueError as exc:
        lines.append(f"settings:     unreadable ({exc})")
    also = also_in(service)
    if also:
        lines.append(f"teammates:    may also start "
                     f"{_and([vendors.adapter(v).title for v in also])}")
    t = _show(runner, timer.name, ["ActiveState", "LastTriggerUSec"], result)
    if t:
        lines.append(f"timer:        {timer.name} {t.get('ActiveState', '?')}, "
                     f"next {_next_run(runner, timer.name, result)}, "
                     f"last {t.get('LastTriggerUSec') or 'never'}")
    if not watcher.exists():
        lines.append(f"watcher:      not installed, so a new task waits for "
                     f"the timer. `tigerharness drive-timer install` adds it.")
    else:
        w = _show(runner, watcher.name, ["ActiveState", "SubState", "Result"],
                  result)
        if w:
            lines.append(f"watcher:      {watcher.name} "
                         f"{w.get('ActiveState', '?')} "
                         f"({w.get('SubState', '?')}, result "
                         f"{w.get('Result', '?')}), watching "
                         f"{watched_dir(team_dir)}")
    s = _show(runner, service.name, ["ActiveState", "Result", "ExecMainStatus",
                                     "InactiveEnterTimestamp"], result)
    legacy = not dispatches(service)
    label = "last drive:  " if legacy else "last check:  "
    if s and not s.get("InactiveEnterTimestamp"):
        # systemd calls a unit that never ended a success, with exit 0, and
        # forgets at each restart of the computer.
        lines.append(f"{label} none ended since this computer started, "
                     f"now {s.get('ActiveState', '?')}")
    elif s:
        lines.append(f"{label} {s.get('Result', '?')} "
                     f"(exit {s.get('ExecMainStatus', '?')}, ended "
                     f"{s['InactiveEnterTimestamp']}), "
                     f"now {s.get('ActiveState', '?')}")
    if legacy:
        lines.append(
            f"drives:       {service.name} predates parallel drives: it runs "
            f"one drive itself, whatever the team's setting. `tigerharness "
            f"drive-timer install` updates it.")
    else:
        if template_missing(service):
            lines.append(
                f"drives:       {template_path(service).name} is missing, so "
                f"no drive can start. Run `tigerharness drive-timer remove "
                f"--team-dir {team_dir}` and install again.")
        lines += _drive_lines(team_dir, runner)
    if team_dir.is_dir():
        lines += _cannot_start_lines(team_dir, service)
    lines += _parallel_lines(team_dir)
    lines += _slot_lines(team_dir, service)
    lines += usage_guard.status_lines(
        usage_guard.last(), paths=JournalPaths(root=team_dir / "journal"))
    if not legacy:  # an old unit's drive names no task to post about
        lines.append(f"status feed:  {drive_feed.status_text(team_dir)}")
    off = drive_feed.tools_off_text(team_dir, time.time())
    if off:
        lines.append(f"tools off:    {off}")
    sent = _read_state(team_dir)
    if sent:
        key, at = max(sent.items(), key=lambda kv: kv[1])
        lines.append(f"last note:    {key} at "
                     f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(at))}")
    lines += [line.strip() for line in status_lines(team_dir / "journal")]
    lines.append("all timers:   `tigerharness units` lists every timer and "
                 "service of this team")
    return result


class DriveListError(Exception):
    """``systemctl`` could not list the team's drives."""


def list_drives(team_dir: Path, runner: Runner) -> dict[str, str]:
    """``{task id: ActiveState}`` of each drive unit of the team that
    systemd has loaded: the running ones, and those that ended and are
    still listed (a failed one stays until reset). Raises
    :class:`DriveListError` when ``systemctl`` cannot say."""
    args = ["list-units", "--all", "--plain", "--no-legend", "--no-pager",
            drive_pattern(team_dir)]
    try:
        proc = runner(args)
    except (OSError, subprocess.SubprocessError) as exc:
        raise DriveListError(f"systemctl --user list-units could not run: "
                             f"{exc}") from None
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise DriveListError(f"systemctl --user list-units failed (exit "
                             f"{proc.returncode}){': ' + detail if detail else ''}")
    drives: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        words = line.split()
        task = drive_task(team_dir, words[0]) if len(words) > 2 else None
        if task is not None:
            drives[task] = words[2]
    return drives


def running_drives(team_dir: Path, runner: Runner | None = None) -> set[str]:
    """The tasks of the team whose drive runs now. Raises as
    :func:`list_drives`."""
    return {task for task, state in list_drives(
        team_dir, runner or sd._systemctl).items() if state in _RUNNING_STATES}


def stop_drive(unit: str, *, runner: Runner | None = None) -> str:
    """End the drive *unit* for ``journal stop --now``, and wait until it
    is gone: "" when it is, else why it may not be. systemd ends every
    process of the unit, and no other unit's."""
    runner = runner or functools.partial(sd._systemctl, timeout=STOP_WAIT_S)
    cmd = Result(ok=True)
    if not sd._run(runner, ["stop", unit], cmd):
        return "; ".join(cmd.messages)
    # systemd calls a stopped session's exit a failure and keeps listing the
    # unit as failed. It says no to a unit it has nothing on: no matter.
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        runner(["reset-failed", unit])
    return ""


def _drive_lines(team_dir: Path, runner: Runner) -> list[str]:
    """``status``'s line about the team's drives: which tasks have a drive
    running, and which drives failed."""
    try:
        drives = list_drives(team_dir, runner)
    except DriveListError as exc:
        return [f"drives:       cannot be listed: {exc}"]
    running = sorted(t for t, a in drives.items() if a in _RUNNING_STATES)
    failed = sorted(t for t, a in drives.items() if a == "failed")
    lines = [f"drives:       {len(running)} running"
             + (f": {', '.join(running)}" if running else "")]
    if failed:
        lines.append(
            f"failed:       {', '.join(failed)} (`systemctl --user status "
            f"{UNIT_PREFIX}{sd.unit_slug(team_dir)}@<task-id>` shows why; the "
            f"next check starts it again if the task is due)")
    return lines


def _cannot_start_lines(team_dir: Path, service: Path) -> list[str]:
    """``status``'s line for each vendor of the team, its own and its
    teammates', whose tool can start no job until a person does something
    (the vendor test, a login), whether or not a task is due. From what
    ``journal due`` asks (:func:`tigerharness.journal.due.look`), so it starts
    no session; for the team's own vendor also the vendor test, which there
    only the drive itself asks about."""
    from . import usage_guard, vendor_trial
    from .journal.due import look
    from .journal.paths import JournalPaths

    paths = JournalPaths(root=team_dir / "journal")
    lines = []
    for name in usage_guard.plans(paths):
        found = look(paths, name or usage_guard.vendor_of(paths), [], team_dir,
                     time.time(), plan=False)
        # Not a login that another job has now: that wait ends by itself.
        why = [found.why()] if found.troubles else []
        adapter = vendors.adapter(found.name)
        if found.own and adapter.guard_seen is not None:
            try:
                program = (None if _written_for_another(service)
                           else read_installed_bins(service)[0])
            except (OSError, ValueError):  # the settings line says so
                program = None
            untested = vendor_trial.refusal(
                adapter, str(program) if program else None)
            if untested:
                why.insert(0, f"{untested}.")
        if any(s.startswith("environment: ") for s in found.billing.sources):
            why.append("(This names a key set in this terminal. A job gets it "
                       "only when `systemctl --user show-environment` lists "
                       "it.)")
        if why:
            lines.append(f"cannot start: no job on {found.title} starts: "
                         # One line, whatever a refused claim's file holds.
                         f"{' '.join(' '.join(why).split())}")
    return lines


def _parallel_lines(team_dir: Path) -> list[str]:
    """``status``'s line about the team's setting (``journal parallel``)."""
    from .journal import board
    from .journal.paths import JournalPaths

    paths = JournalPaths(root=team_dir / "journal")
    try:
        parallel, from_file = board.read_parallel(paths)
    except board.BoardError as exc:
        return [f"parallel:     cannot be used, so no drive starts: {exc}"]
    source = "set" if from_file else "the default"
    return [f"parallel:     {parallel} task{'s' if parallel > 1 else ''} at "
            f"once ({source}; `tigerharness journal parallel N` sets it)"]


def _slot_lines(team_dir: Path, service: Path) -> list[str]:
    """``status``'s lines about the drive slots: how many are in use on
    this computer, whether this team's work waits for one, and whether its
    unit takes one at all. "Waiting" is the gate's own answer
    (:attr:`DueCheck.waiting_for_slot`), so status never says a drive will
    start when a slot frees while the gate would refuse it."""
    from . import drive_slots
    from .journal.due import check
    from .journal.paths import JournalPaths

    lines: list[str] = []
    if not runs_in_slot(service) and not template_missing(service):
        lines.append(
            f"drive slots:  {_drive_unit(service).name} predates the drive "
            f"limit, so its drives take no slot and are not counted. "
            f"`tigerharness drive-timer install` updates it.")
    try:
        pool = drive_slots.peek()
    except drive_slots.SlotError as exc:
        return lines + [f"drive slots:  cannot be used: {exc}"]
    source = "set" if pool.from_file else "the default"
    lines.append(f"drive slots:  {pool.describe()} on this computer (limit "
                 f"{pool.limit}, {source})")
    if pool.free:
        return lines
    if check(JournalPaths(root=team_dir / "journal"), team_dir).waiting_for_slot:
        lines.append(
            f"waiting:      work is due, but every drive slot is in use; a "
            f"drive starts at the first check after one frees")
    return lines


# ---------------------------------------------------------------- report


def _state_path(team_dir: Path) -> Path:
    return team_dir / "journal" / STATE_FILE


def _read_state(team_dir: Path) -> dict[str, float]:
    """When each kind of failure was last reported (epoch seconds). A
    missing or damaged file reads as empty, and a time that is not a
    finite number is left out: the worst case is one more note."""
    try:
        data = json.loads(_state_path(team_dir).read_text(encoding="utf-8"))
        sent = data["sent"]
        return {str(k): float(v) for k, v in sent.items()
                if isinstance(v, (int, float)) and math.isfinite(v)}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}


def _gate_failure(team_dir: Path, unit: str,
                  probe: Runner | None = None) -> tuple[str, str]:
    """Why the gate failed: its dedupe key and a sentence for the note.

    systemd does not say what the gate printed, so the same read-only check
    runs again here, in this process. The key is the first reason found,
    in this order: an unreadable journal (``gate:journal``), a task entry
    that cannot be read or is invalid (``gate:malformed``), a session that
    would not run on the subscription, or a drive's claim refused for that
    within the day (``gate:billing``; ``gate:guard`` when the guard was not
    seen in its session), pending work
    stalled behind a busy task unwritten for six hours (``gate:stale``), a
    wait that never ends (``gate:stuck``), a drive limit file or drive slots
    that cannot be used (``gate:slots``), a usage line that cannot be used,
    the team's own (``journal/usage-lines.json``) or the computer's, its
    daily share (``journal/daily-share.json``) or its
    work hours (``journal/work-hours.json``) (``gate:usage``), a board setting (``journal/board.json``) that cannot
    be used (``gate:board``).
    With none of these, :func:`_unexplained_gate` looks at the gate's own
    tigerharness (``gate:binary`` or ``gate:unknown``). Each class has its
    own key, so one failure cannot hide another for a day, and the note
    names every reason found.

    The key is "" when only what stops one vendor each made it fail, in a
    team with more than one: :func:`_tell_vendors` tells of that, by its own
    rules, whether the gate failed or not.
    """
    from .journal.due import DUE_NO, NO_GUARD, check
    from .journal.paths import JournalPaths

    journal = team_dir / "journal"
    due = check(JournalPaths(root=journal), team_dir)
    if due.error:
        return "gate:journal", (
            f"`journal due` cannot read the journal at {journal}: "
            f"{due.error}.")
    billing, problems = due.billing, due.problems()
    if due.by_vendor is not None:
        # Whatever was seen of one vendor is not this note's to tell.
        problems, billing = due.shared_problems(), None
        due.refused = None
        if not problems and due.vendors_problems():
            return "", " ".join(due.vendors_problems())
    elif not problems:
        # Nothing is due now, but the gate may have seen work that a drive
        # since finished, and refused over billing.
        billing = vendors.of_drives(team_dir).billing(team_dir)
        if billing:
            problems.append(billing.describe())
    # Only with nothing to start now: else the gate itself is broken.
    if (not problems and due.code == DUE_NO
            and _a_vendor_cannot_work(team_dir)):
        return "", "a vendor that a teammate works on cannot start"
    why = ("`journal due` refuses to start drives: "
           + " ".join(p.rstrip(".") + "." for p in problems))
    for key, found in (("gate:malformed", due.malformed),
                       ("gate:guard", not billing and due.refused
                        and due.refused.why == NO_GUARD),
                       ("gate:billing", billing or due.refused),
                       ("gate:stale", due.stale),
                       ("gate:stuck", due.stuck),
                       ("gate:slots", due.slot_error),
                       ("gate:usage", due.usage_error),
                       ("gate:board", due.board_error)):
        if found:
            return key, why
    return _unexplained_gate(team_dir, unit, probe or _probe)


def _a_vendor_cannot_work(team_dir: Path) -> bool:
    """Whether a vendor of a team with more than one is in trouble now: the
    gate may have failed over a task that is gone since."""
    from . import usage_guard
    from .journal.due import look
    from .journal.paths import JournalPaths

    paths = JournalPaths(root=team_dir / "journal")
    names = usage_guard.plans(paths)
    return len(names) > 1 and any(
        look(paths, name or usage_guard.vendor_of(paths), [], team_dir,
             time.time(), plan=False).troubles for name in names)


def _unexplained_gate(team_dir: Path, unit: str,
                      probe: Runner) -> tuple[str, str]:
    """The gate failed, yet the same check passes in this process. Blame
    the gate's own tigerharness (``gate:binary``) only when it really
    fails the install-time check (:data:`PREFLIGHT`); otherwise the cause
    is ``gate:unknown``, with the first line the gate's command prints on
    stderr when run here."""
    passes = "The same check passes when run here"
    logs_say = "The log shows the gate's own error."
    service = sd.default_unit_dir() / unit
    try:
        th = read_installed_bins(service)[1]
    except ValueError:
        th = None
    if th is None:
        return "gate:unknown", (
            f"{passes}, and which tigerharness the gate runs cannot be read "
            f"from {service}. {logs_say}")
    why = _preflight(th, probe)
    if why:
        return "gate:binary", (
            f"{passes}, but the tigerharness the gate runs is broken or too "
            f"old: {why}. Run `tigerharness drive-timer install` with a "
            f"working one.")
    line = _first_stderr_line(
        probe, [str(th), "journal", "--journal-dir",
                str(team_dir / "journal"), "due"])
    said = f" Run here, the gate's command said: {line}" if line else ""
    return "gate:unknown", (
        f"{passes}, and the gate's tigerharness ({th}) answers --help, so "
        f"the cause is not known.{said} {logs_say}")


def _guard_failure(team_dir: Path, task: str | None = None) -> tuple[str, str]:
    """Why ``drive-timer run`` refused a drive: the guard is looked at
    again here, as the gate is. Keyed by what is wrong, not by task, so the
    drives of every task due tell the Operator once a day, and a new
    problem is told at once. The drive's command is read from its
    installed unit file (a drop-in is not read); that of a teammate's *task*
    on another vendor is made again."""
    adapter = vendor_of_task(team_dir, task)
    service = sd.default_unit_dir() / service_name(team_dir)
    words: list[str] = []
    unreadable = []
    try:
        words = (_drive_words(service)
                 if task is None or adapter == vendors.of_drives(team_dir)
                 else _teammates_words(team_dir, adapter, task) or [])
    except ValueError as exc:
        unreadable = [Problem(
            "command-unreadable", f"the drive's command cannot be read "
            f"({exc})", f"`tigerharness drive-timer install --force "
            f"--team-dir {team_dir}` writes it again")]
    found = shims.answer(adapter, "ready")(team_dir, words) + unreadable
    if not found and words:
        found = _tools_problems(team_dir, words, adapter)
    if not found:
        was = ("the hard-limits guard was not in force" if adapter.login is None
               else "the guard was not in force, or who pays could not be told,")
        return "guard:gone", (
            f"{team_dir.name}: a drive did not start, because {was} "
            f"when it started. A look now finds nothing wrong in the team's guard files, in the "
            f"drive's command in its unit file, or in the tools that "
            f"command is offered. The log shows what was wrong.")
    if about_tools(found) or guard_is_fine(found):
        # The program updates itself: nobody here need have changed a thing.
        return told_key(found), (
            f"{team_dir.name}: no drive starts, because {describe(found)}")
    return told_key(found), (
        f"{team_dir.name}: no drive starts, because "
        f"{describe(found)} If nobody changed it on purpose, "
        f"find out what did before you put it back.")


def _offers_no_tools(argv: list[str]) -> bool:
    """Whether *argv*, a drive's command before the guard is added, is the
    health check's: a program named :data:`NO_TOOLS` and no other word. It
    is not looked at."""
    return len(argv) == 1 and os.path.basename(argv[0]) == NO_TOOLS


def _tools_problems(team_dir: Path, words: list[str],
                    adapter: Adapter | None = None) -> list[Problem]:
    """What a look at the tools (the answer ``look`` of *adapter*, None: the
    team's own vendor's) finds now in a drive's command *words*, so the note
    says what made ``drive-timer run`` refuse a drive when the guard's files
    are fine. Its own deadline is short: this runs in ``ExecStopPost=``."""
    adapter = adapter or vendors.of_drives(team_dir)
    look = shims.answer(adapter, "look")
    if look is None or _offers_no_tools(words):
        return []
    started = shims.answer(adapter, "command").start(team_dir, words, os.environ)
    setup = _child_setup(os.getpid(), signal.pthread_sigmask(signal.SIG_BLOCK, ()),
                         _load_prctl())
    try:
        problems: list[Problem] = look(
            started.argv, started.env, setup=setup, deadline=REPORT_LOOK_S,
            total=REPORT_TOTAL_S).problems
        return problems
    except CannotStart as exc:
        cli = vendors.VENDOR_CLIS[adapter.name]
        return [Problem(
            "tools-probe", f"the look at the tools a drive is offered "
            f"failed: {cli} cannot be started ({type(exc.cause).__name__})",
            f"the log shows what {cli} said; a drive starts once the look "
            f"works")]


def _slot_failure() -> str:
    """Why ``drive-timer run`` could not use the drive slots, found by
    looking at them again (:func:`drive_slots.peek`). A look writes
    nothing, so one that finds nothing wrong does not say that taking a
    slot works now (a full or read-only disk, say)."""
    from . import drive_slots

    try:
        drive_slots.peek()
    except drive_slots.SlotError as exc:
        return f"No drive ran: the drive slots cannot be used: {exc}"
    return ("No drive ran: the drive slots could not be used when it "
            "started, though a look at them now finds nothing wrong. The "
            "log shows why.")


def _read_kernel(path: Path) -> str:
    """The start of a small kernel file (``/proc``, ``/sys/fs/cgroup``)."""
    with open(path, "rb") as fh:
        return fh.read(_CGROUP_READ_MAX).decode("ascii")


def _own_group() -> Path | None:
    """The folder of the control group this process runs in (cgroup v2),
    or None when it cannot be told. ``ExecStopPost=`` runs in the unit's
    own group, which still holds the counters of the run that just
    ended."""
    try:
        group = next((line[3:] for line in
                      _read_kernel(PROC_CGROUP).splitlines()
                      if line.startswith("0::")), "")
    except (OSError, ValueError):
        return None
    parts = group.split("/")
    if not group.startswith("/") or ".." in parts:
        return None
    return CGROUP_ROOT.joinpath(*filter(None, parts))


def _count(path: Path, key: str) -> int:
    """The number on *key*'s line of a kernel counter file such as
    ``memory.events``. Raises OSError, ValueError or StopIteration."""
    return int(next(line[len(key) + 1:]
                    for line in _read_kernel(path).splitlines()
                    if line.startswith(key + " ")))


def _own_memory() -> tuple[bool, str] | None:
    """Whether the unit this process runs in reached its own memory limit
    (the kernel's ``oom`` count in its ``memory.events``), and that limit
    in words ("" when it has none). None when either cannot be read: no
    cgroup v2, or not run by systemd."""
    folder = _own_group()
    try:
        if folder is None:
            return None
        reached = _count(folder / "memory.events", "oom") > 0
        limit = _read_kernel(folder / "memory.max").strip()
    except (OSError, ValueError, StopIteration):
        return None
    if not limit.isdigit():
        return reached, ""
    size = int(limit)
    return reached, (f"{size / 2**30:.1f} GiB" if size >= 2**30
                     else f"{size // 2**20} MiB")


def _tasks_words(who: str) -> str:
    """A sentence for a failed unit in which a new process was refused at
    some point (the ``max`` count in its ``pids.events``): nothing is
    stopped there, new processes just cannot start, so a drive may hang or
    fail for it. "" when none was, or that cannot be read.

    Its own limit is named only when its peak reached it (``pids.peak``):
    before Linux 6.13, or with ``pids_localevents``, the count also takes
    in refusals by a limit above the unit (Sakuragi, review 2)."""
    folder = _own_group()
    try:
        if folder is None or not _count(folder / "pids.events", "max"):
            return ""
        limit = _read_kernel(folder / "pids.max").strip()
    except (OSError, ValueError, StopIteration):
        return ""
    try:
        own = (limit.isdigit() and int(_read_kernel(
            folder / "pids.peak").strip()) >= int(limit))
    except (OSError, ValueError):
        own = False
    if own:
        return (f"It reached the most processes {who} may have ({limit}), "
                f"so new ones could not start.")
    return ("At some point new processes could not start in it (its own "
            "process limit, or one above it).")


def _memory_words(who: str) -> str:
    """Why a unit that ended ``oom-kill`` (the kernel's out-of-memory
    killer stopped a process in it) ran out, in plain words. *who* is "a
    drive" or "the check". ``ExecStopPost=`` runs in the unit's own group,
    so its counters say whether it reached its own limit or the computer
    as a whole ran out (measured on systemd 262)."""
    found = _own_memory()
    if found is None:
        return ("It ran out of memory: its own limit or the computer's "
                "(the kernel's log says which: `journalctl -k -g 'out of "
                "memory'`).")
    reached, limit = found
    if reached:
        return (f"It used all the memory {who} may have"
                f"{f' ({limit})' if limit else ''}, so the computer stopped "
                f"it; nothing else was touched.")
    return ("The computer as a whole ran out of memory, so other programs "
            "may have been stopped too.")


def _first_stderr_line(probe: Runner, argv: list[str]) -> str:
    """The first non-blank stderr line of *argv* run through *probe*, or
    "" when there is none or it cannot run."""
    try:
        proc = probe(argv)
    except (OSError, subprocess.SubprocessError):
        return ""
    lines = [ln.strip() for ln in (proc.stderr or "").splitlines() if ln.strip()]
    return lines[0] if lines else ""


def report(
    team_dir: Path,
    *,
    env: Mapping[str, str] | None = None,
    now: float | None = None,
    notifier: Callable[[], object] | None = None,
    probe: Runner | None = None,
    log_notifier: Callable[[], object] | None = None,
) -> Result:
    """``ExecStopPost=``, after every check and every drive: tell the
    Operator when it did not end cleanly (:func:`_report_failure`), or the
    team's log channel (*log_notifier*) when that needs nothing of them; after
    a check, pause the running drives if the plan is nearly used up
    (:func:`tigerharness.usage_guard.after_check`), end what workers
    left behind and a worker's session past its hard stop (it runs even
    when the gate skipped the check, as this does), and do the check's
    worker duties (the workers' files, and what to open when none is): the
    adapter's ``workers.check``; and put on the board what other teams on this
    computer report, when this team takes that
    (:func:`tigerharness.local_reports.check`); in a team with more than one
    vendor, tell the Operator what stops one of them alone
    (:mod:`tigerharness.vendor_waits`); and tell the team's log
    channel, and the Operator of a task out of tries
    (:func:`tigerharness.drive_feed.unit_ended`). Only the first changes
    the result."""
    from . import drive_feed, usage_guard

    env = os.environ if env is None else env
    now = time.time() if now is None else now
    team_dir = team_dir.resolve()
    result = _report_failure(team_dir, env, now, notifier, probe,
                             log_notifier)
    if env.get(RESULT_ENV):
        task = drive_task(team_dir, env.get(INSIDE_ENV, ""))
        if task is None:
            try:
                usage_guard.after_check(team_dir, now)
            except Exception as exc:  # the gate says what needs a person
                log.warning("report: the usage guard could not run: %r", exc)
            _tell_vendors(team_dir, now, notifier, result)
            from . import local_reports

            for workers in vendors.having("workers"):
                workers.check(team_dir, notifier=notifier)  # never raises
            local_reports.check(team_dir)  # never raises
        else:
            from . import next_drive, vendor_waits

            vendor_waits.drive_ended(team_dir, task, now)  # never raises
            if (task is not None and env.get(EXIT_CODE_ENV) == "exited"
                    and env.get(EXIT_STATUS_ENV) in AT_START):
                next_drive.never_began(team_dir, task, now)  # never raises
        drive_feed.unit_ended(team_dir, task, env, now)
    return result


def _tell_vendors(team_dir: Path, now: float,
                  notifier: Callable[[], object] | None,
                  result: Result) -> None:
    """Tell the Operator what stops one vendor alone
    (:func:`tigerharness.vendor_waits.after_check`). Never raises: what
    report does next must still happen."""
    from . import vendor_waits

    def post(text: str) -> bool:
        nonlocal notifier
        if notifier is None:
            from .slack_bridge.notify import SlackNotifier
            notifier = SlackNotifier.try_load
        backend = notifier()
        sent = backend is not None and bool(
            backend.dm_text(text))  # type: ignore[attr-defined]
        result.messages.append(
            f"a teammate's work waits; the Operator was "
            f"{'told' if sent else 'NOT told, the next check tries again'}: "
            f"{text}")
        return sent

    def post_own(key: str, text: str) -> bool:
        own = _note_locked(team_dir, key, text, now, notifier, Result(ok=True))
        result.messages.extend(own.messages)
        return own.ok and not any(ALREADY in m for m in own.messages)

    try:
        vendor_waits.after_check(team_dir, now, post, post_own)
    except Exception as exc:
        result.messages.append(
            f"what stops one vendor alone could not be told: "
            f"{type(exc).__name__}: {exc}")
        log.warning("report: vendor waits: %r", exc)


def _report_failure(
    team_dir: Path, env: Mapping[str, str], now: float,
    notifier: Callable[[], object] | None, probe: Runner | None,
    log_notifier: Callable[[], object] | None = None,
) -> Result:
    """:func:`report`'s note to the Operator.

    Reads ``SERVICE_RESULT``, ``EXIT_CODE`` and ``EXIT_STATUS``, which
    systemd sets for this command. A finished drive, a quiet skip or a
    drive somebody stopped (:func:`_was_stopped`) says nothing.
    ``exit-code`` with no ``EXIT_CODE`` is the gate failing (the main
    process never ran), classified by :func:`_gate_failure`; anything else
    is the drive itself failing, keyed by result, exit status and task, and
    told in the status feed's words
    (:func:`tigerharness.drive_feed.drive_end`); a drive refused because the
    hard-limits guard is not in force (:data:`GUARD_EXIT`) is keyed by what
    is wrong instead (:func:`_guard_failure`). Each key sends one Slack
    message through the ``notify`` helpers at most once a day, recorded in
    ``journal/.drive-timer.json``: a DM, but for a drive whose failure
    stops no later drive (out of memory too) and whose task waits for
    nobody (:func:`_goes_on`), which goes to the team's log channel
    (*log_notifier*; a team with none gets the DM): its task goes on by
    itself (out of tries has a DM of its own,
    :func:`tigerharness.drive_feed.unit_ended`). A note
    that could not be sent is not recorded, so the next failure tries
    again.
    """
    from . import drive_feed

    result = Result(ok=True)
    kind = env.get(RESULT_ENV, "")
    if not kind:
        result.messages.append(
            f"no {RESULT_ENV}: not run by systemd, nothing to report")
        return result
    code, exit_status = env.get(EXIT_CODE_ENV, ""), env.get(EXIT_STATUS_ENV, "")
    unit = env.get(INSIDE_ENV) or service_name(team_dir)
    is_check = (unit == service_name(team_dir)
                and dispatches(sd.default_unit_dir() / unit))
    task = drive_task(team_dir, unit)
    if kind in QUIET_RESULTS:
        if kind == "exec-condition":
            said = "no drive: `journal due` says why, above"
        elif exit_status == str(NO_SLOT_EXIT):
            said = "no drive: another drive took the last drive slot"
            if vendor_of_task(team_dir, task).login is not None:
                said += ", or another job has the login"
        else:
            title, ending = drive_feed.drive_end(team_dir, task, env, now)
            said = (f"drive ended: {ending[0].lower()}{ending[1:]}" if title
                    else f"{'check' if is_check else 'drive'} ended: success")
        result.messages.append(said)
        return result
    if _was_stopped(team_dir, env):
        result.messages.append("drive ended: stopped")
        return result
    slots = (" " + _slot_failure()
             if code == "exited" and exit_status == str(SLOT_ERROR_EXIT) else "")
    who = "the check" if is_check else "a drive"
    memory = _memory_words(who) if kind == "oom-kill" else ""
    tasks = _tasks_words(who)
    # The unit's log too: what the report prints lands there.
    if memory:
        result.messages.append(f"out of memory: {memory}")
    if tasks:
        result.messages.append(f"process limit: {tasks}")
    limits = " ".join(filter(None, (memory, tasks)))
    routine = False  # a note that needs nothing of the Operator
    logs = f"Logs: `journalctl --user -u {unit.removesuffix('.service')} -n 50`"
    if kind == "exit-code" and not code:
        key, why = _gate_failure(team_dir, unit, probe)
        if not key:
            result.messages.append(f"check failed: {why}")
            return result
        text = (f"{team_dir.name}: no work was started, because the check "
                f"for work failed. {why}\n{logs}")
    elif is_check:
        # The check itself failed, after its gate passed: its own key, so
        # it never hides a drive's failure for a day, or the other way.
        key = f"dispatch:{kind}:{exit_status}"
        text = (f"{team_dir.name}: some work may not have started, because "
                f"the check for work did not end cleanly (result {kind}"
                f"{', exit ' + exit_status if exit_status else ''})."
                f"{' ' + limits if limits else ''}{slots}\n{logs}")
    elif kind == "exit-code" and exit_status == str(GUARD_EXIT):
        key, text = _guard_failure(team_dir, task)
        text += f"\n{logs}"
    else:
        # Why no later drive may start either, as far as can be told. Only
        # a hint, so the login is not asked after every failed drive.
        stuck = slots
        if exit_status in (str(NOT_FOUND_EXIT), str(NOT_RUNNABLE_EXIT)):
            cli = vendors.VENDOR_CLIS[vendor_of_task(team_dir, task).name]
            stuck += (f" `{cli}` could not be started, and "
                      f"drives fail until it can be.")
        billing = vendor_of_task(team_dir, task).billing(team_dir, auth=False)
        if billing:
            stuck += f" {billing.describe()} No drive starts until that is fixed."
        if exit_status not in map(str, RESERVED_EXITS):
            stuck += _model_words(team_dir, task, now)
        title, ending = drive_feed.drive_end(team_dir, task, env, now,
                                             later=not stuck)
        # By task, so that one task's failure never hides another's.
        key = f"{kind}:{exit_status}" + (f":{task}" if task else "")
        text = (f"{team_dir.name}: a drive failed"
                + (f": {title or task}" if task else "") + f"\n{ending}")
        if kind == "exit-code" and drive_feed.ended_by_stop_signal(
                team_dir, exit_status, task):
            text += " Something sent it a stop signal."
        if limits:
            text += f" {limits}"
        text += stuck
        text += f"\n{logs}"
        routine = not stuck and _goes_on(team_dir, task)
    if not routine:
        log_notifier = None
    elif log_notifier is None:
        def log_notifier() -> object:
            from .slack_bridge.notify import SlackNotifier

            return SlackNotifier.for_log_channel(team_dir)
    return _note_locked(team_dir, key, text, now, notifier, result,
                        log_notifier)


def _task_of_many(team_dir: Path, task: str | None) -> Status | None:
    """*task*, in a team that may have more than one vendor; None in others,
    or when it cannot be read."""
    return _task_of(team_dir, task) if vendors.may_name_one(team_dir) else None


def _task_of(team_dir: Path, task: str | None) -> Status | None:
    from .journal import deps
    from .journal.models import JournalModelError
    from .journal.paths import JournalPaths

    if task is None:
        return None
    try:
        return deps.load(JournalPaths(root=team_dir / "journal"), task)
    except (JournalModelError, OSError) as exc:
        log.info("cannot read %s: %s", task, exc)
        return None


def vendor_of_task(team_dir: Path, task: str | None) -> Adapter:
    """The adapter of *task*'s vendor; the team's own when there is no task,
    it cannot be read, or no tool can take it."""
    status = _task_of_many(team_dir, task)
    tool = vendors.of_persona(team_dir, status.persona) if status else None
    return (vendors.of_drives(team_dir)
            if tool is None or isinstance(tool, vendors.NoTool) else tool)


def _note_locked(team_dir: Path, key: str, text: str, now: float,
                 notifier: Callable[[], object] | None, result: Result,
                 log_notifier: Callable[[], object] | None = None) -> Result:
    """:func:`_note_once` under the lock of its record."""
    from .journal.lock import report_lock
    from .journal.paths import JournalPathError, JournalPaths

    try:
        with report_lock(JournalPaths(root=team_dir / "journal")):
            return _note_once(team_dir, key, text, now, notifier, result,
                              log_notifier)
    except JournalPathError as exc:
        # No journal, or a holder that never let go: a note sent twice
        # beats a failure nobody hears of.
        log.warning("report: sending without the record's lock: %s", exc)
        return _note_once(team_dir, key, text, now, notifier, result,
                          log_notifier)


def _model_words(team_dir: Path, task: str | None, now: float) -> str:
    """What to do when *task*'s drive ended before it claimed the task and ran
    on a model that the persona's agent file names; "" otherwise."""
    from . import drive_feed, next_drive
    from .journal.paths import JournalPaths

    status = _task_of(team_dir, task)
    if status is None or task not in next_drive.failed_starts(
            JournalPaths(root=team_dir / "journal"), now):
        return ""
    model = persona_model.of(team_dir, vendor_of_task(team_dir, task),
                             status.persona)
    return (f" It ended before it took the task. It ran on the model {model}, "
            f"which the `model:` line of .claude/agents/"
            f"{drive_feed._safe(status.persona, 40)}.md "
            f"names: if your plan does not have that model, change the line "
            f"(`inherit`: the team's usual one). The timer tries again in an "
            f"hour.") if model else ""


def _goes_on(team_dir: Path, task: str | None) -> bool:
    """Whether *task* waits for nobody: pending or in progress, for a later
    drive, or done. False when it is blocked, parked or paused (only the
    Operator moves it on), or there is no task or it cannot be read: a
    failed drive's note of such a task goes to the Operator."""
    from .journal import deps
    from .journal.models import JournalModelError, State
    from .journal.paths import JournalPaths

    if task is None:
        return False
    try:
        status = deps.load(JournalPaths(root=team_dir / "journal"), task)
    except (JournalModelError, OSError):
        return False
    return status is not None and status.state in (
        State.PENDING, State.IN_PROGRESS, State.DONE)


def _was_stopped(team_dir: Path, env: Mapping[str, str]) -> bool:
    """Whether a drive that systemd says failed was stopped instead.

    It was when the Operator had asked for its task to stop and it exited
    as its program does on a stop signal, or had to be killed; or when it
    exited so because systemd was stopping its unit (``systemctl stop``,
    the computer going down). A stop signal from anywhere else is a
    failure: nobody meant the drive to end."""
    from . import drive_feed
    from .journal import deps
    from .journal.models import JournalModelError, State
    from .journal.paths import JournalPaths

    task = drive_task(team_dir, env.get(INSIDE_ENV, ""))
    kind = env.get(RESULT_ENV)
    signalled = kind == "exit-code" and drive_feed.ended_by_stop_signal(
        team_dir, env.get(EXIT_STATUS_ENV, ""), task)
    if task is None or not (signalled or kind in ("timeout", "signal")):
        return False  # a check, or a drive that ended by itself
    try:
        status = deps.load(JournalPaths(root=team_dir / "journal"), task)
    except (JournalModelError, OSError):
        status = None
    if status is not None and (
            status.state is State.PAUSED or status.stop_asked is not None):
        return True
    return signalled and _has_job(env[INSIDE_ENV])


def _has_job(unit: str) -> bool:
    """Whether systemd has a job for *unit*. While a unit's
    ``ExecStopPost`` runs, that is the job stopping it; a unit that ended
    by itself has none (checked on a real unit, systemd 262)."""
    try:
        res = sd._systemctl(["show", "-p", "Job", "--value", unit],
                            timeout=JOB_WAIT_S)
    except (OSError, subprocess.SubprocessError):
        return False
    return res.returncode == 0 and res.stdout.strip() not in ("", "0")


def _note_once(team_dir: Path, key: str, text: str, now: float,
               notifier: Callable[[], object] | None, result: Result,
               log_notifier: Callable[[], object] | None = None) -> Result:
    """Send *text* unless *key* was reported in the last day, and record
    it: to the team's log channel through *log_notifier*, when given and
    the team has one, else to the Operator through *notifier*.
    :func:`report` holds the record's lock around this, so drives that
    fail together each see the others' records. A record dated after
    *now* counts as never sent, and is dropped: kept, it would hold the
    note back for good."""
    sent = _read_state(team_dir)
    failed = ("check" if key.startswith(("gate:", "dispatch:")) else "drive"
              ) + f" failed ({key})"
    if key in sent and 0 <= now - sent[key] < NOTE_EVERY_S:
        result.messages.append(f"{failed}; {ALREADY}")
        return result
    if notifier is None:
        from .slack_bridge.notify import SlackNotifier
        notifier = SlackNotifier.try_load
    told = "the log channel was told"
    try:
        if not _logged(log_notifier, text):
            told = "the Operator was told"
            backend = notifier()
            if backend is None:
                return result.fail(f"{failed}; no Slack credentials, note "
                                   f"not sent")
            if not backend.dm_text(text):  # type: ignore[attr-defined]
                return result.fail(f"{failed}; the Slack note failed")
    except Exception as exc:  # what report does next must still happen
        # Not its repr, which can hold the team's .env.
        return result.fail(f"{failed}; the Slack note failed: "
                           f"{type(exc).__name__}: {exc}")
    # Older ones no longer hold a note back, and there is one per task.
    sent = {k: at for k, at in sent.items() if 0 <= now - at < NOTE_EVERY_S}
    sent[key] = now
    try:
        _state_path(team_dir).parent.mkdir(parents=True, exist_ok=True)
        _write(_state_path(team_dir), json.dumps({"sent": sent}, indent=2) + "\n")
    except OSError as exc:
        result.messages.append(f"note sent, but not recorded: {exc}")
        return result
    result.messages.append(f"{failed}; {told}")
    return result


def _logged(log_notifier: Callable[[], object] | None, text: str) -> bool:
    """Whether *text* went to the team's log channel through
    *log_notifier*. False when there is none to try, the team has no log
    channel, or Slack did not take it: then the Operator gets it, since a
    note sent twice beats a failure nobody hears of."""
    if log_notifier is None:
        return False
    try:
        backend = log_notifier()
        return backend is not None and bool(
            backend.dm_text(text))  # type: ignore[attr-defined]
    except Exception as exc:  # not its repr, which can hold the .env
        log.warning("report: the log channel did not take the note (%s); "
                    "it goes to the Operator", type(exc).__name__)
        return False


# ---------------------------------------------------------------- dispatch


def held_back(team_dir: Path, adapter: Adapter, drives: str) -> str:
    """Why the timer starts no drive on the tool of *adapter* now, in a team
    with more than one vendor; "" when it may. Workers and *drives* (the
    unit's ``--drives``) hold back their own vendor alone; and one login takes
    one job at a time."""
    if drives == OFF and adapter == vendors.of_drives(team_dir):
        return "drives are off (workers do the work)"
    many = adapter.workers.open(team_dir) if adapter.workers else 0
    if many:
        return (f"{many} worker{'s are' if many > 1 else ' is'} open, and "
                f"drives are only the backup")
    holder = one_login.taken(adapter) if adapter.login is not None else ""
    return f"it works one job at a time, and {holder} has it" if holder else ""


def _by_vendor(team_dir: Path, result: SweepResult, running: set[str],
               drives: str) -> SweepResult:
    """*result* with, of the tasks a drive could take, only those whose
    vendor can start one now (:mod:`tigerharness.journal.due` looks at each;
    :func:`held_back`); it prints why the others wait."""
    from . import next_drive
    from .journal.due import check
    from .journal.paths import JournalPaths

    paths = JournalPaths(root=team_dir / "journal")
    looked = check(paths, team_dir)
    failed = next_drive.failed_starts(paths, time.time())
    may: set[str] = set()
    for v in looked.by_vendor or ():
        why = v.why()
        if not why and not looked.startable:  # the work hours, say
            why = looked.paused or "`tigerharness journal due` says why"
        adapter = vendors.adapter(v.name) if not why else None
        if adapter is not None:
            why = held_back(team_dir, adapter, drives)
        if adapter is None or why:
            print(f"drive-timer dispatch: waiting ({v.title}): "
                  f"{', '.join(v.tasks)}: {why}")
            continue
        its = result.of_vendor(v.name)
        ids = [s.id for s in its.resumable() + its.startable()]
        again = [i for i in ids if i in failed]
        if again:
            print(f"drive-timer dispatch: waiting ({v.title}): "
                  f"{', '.join(again)}: the last drive ended before it "
                  f"claimed the task, less than an hour ago")
        ids = [i for i in ids if i not in failed]
        if adapter.login is not None:
            # One that runs may have yet to take the login.
            ids = [] if running.intersection(ids) else ids[:1]
        may |= set(ids)
    return _keep(result, may)


def _but_failed(paths: JournalPaths, result: SweepResult) -> SweepResult:
    """*result* without the tasks whose last drive ended before it claimed
    them, less than an hour ago (:func:`next_drive.failed_starts`)."""
    from . import next_drive

    failed = next_drive.failed_starts(paths, time.time())
    ids = {s.id for s in result.resumable() + result.pending}
    if again := sorted(ids & failed):
        print(f"drive-timer dispatch: waiting: {', '.join(again)}: the last "
              f"drive ended before it claimed the task, less than an hour ago")
        return _keep(result, ids - failed)
    return result


def _workers_open(team_dir: Path) -> int:
    """How many workers of the team are open now, whatever its vendor."""
    return sum(w.open(team_dir) for w in vendors.having("workers"))


def dispatch(team_dir: Path, *, runner: Runner | None = None,
             drives: str = BACKUP,
             workers_open: Callable[[Path], int] | None = None) -> int:
    """The dispatcher's ``ExecStart``: start a drive for each task the team
    works on now, and exit.

    Workers come first (*drives*, the unit's ``--drives``): with drives
    ``off`` it starts none; as the ``backup`` it starts none while a worker
    of the team is open (*workers_open*: :func:`_workers_open` unless
    given), so drives
    never run beside a worker, and carry the work when none is open (after
    a restart, say). A team with no worker server has no worker open.
    With a teammate on another vendor both hold for one vendor's tasks alone
    (:func:`_by_vendor`), and drives run beside workers: all together stay
    under the setting.

    The tasks are :meth:`SweepResult.picks
    <tigerharness.journal.sweep.SweepResult.picks>` with the team's
    setting (``journal parallel``) and the drives already running (from
    ``systemctl``), cut to the computer's free drive slots. Each starts as
    ``claude-drive-<team>@<task-id>.service`` (:func:`drive_unit_name`);
    ``systemctl start`` returns once it runs (``Type=exec``). The
    dispatcher never overlaps itself, so nothing can start a drive between
    its count and its starts (a person's ``systemctl start`` aside).

    Exit 0 when every pick started, or nothing was to start.
    :data:`SLOT_ERROR_EXIT` when the drive slots cannot be used;
    :data:`DISPATCH_FAILED_EXIT` when the journal, the setting or the
    running drives cannot be read, a drive did not start, or a task due
    has an id no unit can be named after (it is skipped; a person drives
    it or makes it again). Any failure fails the unit, so the Operator
    hears of it.
    """
    from . import drive_slots
    from .journal import board
    from .journal.paths import JournalPaths
    from .journal.sweep import sweep

    team_dir = team_dir.resolve()
    runner = runner or sd._systemctl
    paths = JournalPaths(root=team_dir / "journal")
    try:
        parallel = board.read_parallel(paths)[0]
        result = sweep(paths, read_only=True)
        listed = list_drives(team_dir, runner)
    except (board.BoardError, DriveListError, OSError, ValueError) as exc:
        print(f"drive-timer dispatch: no drive started: {exc}", file=sys.stderr)
        return DISPATCH_FAILED_EXIT
    running = {t for t, a in listed.items() if a in _RUNNING_STATES}
    unnamed = [s.id for s in result.resumable() + result.pending
               if drive_unit_name(team_dir, s.id) is None]
    if unnamed:
        # Left out before picking, so they take no drive from the others.
        result = _keep(result, {s.id for s in result.resumable()
                                + result.pending}.difference(unnamed))
    many_vendors = bool(result.tools)
    if many_vendors:
        # Beside workers: what they work counts, as for the claim.
        from .journal.limit import as_claimed, worked

        result = as_claimed(_by_vendor(team_dir, result, running, drives))
    else:
        result = _but_failed(paths, result)
    picks = result.picks(parallel, running)
    if many_vendors:
        picks = picks[:max(parallel - len(running | set(worked(result))), 0)]
    idle = "none started" if picks else _why_idle(result, parallel, running)
    if many_vendors:
        pass  # by vendor, above
    elif picks and drives == OFF:
        picks, idle = [], "nothing started: drives are off (workers do the work)"
    elif picks:
        many = (workers_open or _workers_open)(team_dir)
        if many:
            picks, idle = [], (f"nothing started: {many} worker"
                               f"{'s are' if many > 1 else ' is'} open, and "
                               f"drives are only the backup")
    if picks:
        try:
            pool = drive_slots.peek()
        except drive_slots.SlotError as exc:
            print(f"drive-timer dispatch: no drive started: {exc}",
                  file=sys.stderr)
            return SLOT_ERROR_EXIT
        if pool.free < len(picks):
            print(f"drive-timer dispatch: {len(picks)} due, {pool.free} drive "
                  f"slot(s) free on this computer ({pool.describe()}); the "
                  f"rest wait for a later check")
            picks = picks[:pool.free]
        adapter = vendors.of_drives(team_dir)
        if adapter.login is not None and not many_vendors:
            holder = one_login.taken(adapter)
            if holder or len(picks) > 1:
                print(f"drive-timer dispatch: {adapter.title} works one job "
                      f"at a time on one login"
                      + (f", and {holder} has it" if holder else "")
                      + "; the rest wait for a later check")
            picks = [] if holder else picks[:1]
            idle = "none started"
    started, failed = [], []
    for task in picks:
        unit = drive_unit_name(team_dir, task.id)
        assert unit is not None  # unnamed tasks were left out
        cmd = Result(ok=True)
        if sd._run(runner, ["start", unit], cmd):
            started.append(task.id)
        else:
            failed.append(task.id)
            print(f"drive-timer dispatch: {' '.join(cmd.messages)}",
                  file=sys.stderr)
    print(f"drive-timer dispatch: {parallel} at once for this team; "
          f"{len(running)} running before this check"
          + "; " + (f"started {', '.join(started)}" if started else idle))
    for tid in unnamed:
        print(f"drive-timer dispatch: task {tid} is due, but its id cannot "
              f"name a unit (letters, digits, '_', '.' and '-' only), so "
              f"the timer cannot drive it. Drive it by hand, or make it "
              f"again with `journal new`.", file=sys.stderr)
    log.info("dispatch: %s started %s, failed %s, unnamed %s", team_dir.name,
             started, failed, unnamed)
    return DISPATCH_FAILED_EXIT if failed or unnamed else 0


def _keep(result: SweepResult, ids: set[str]) -> SweepResult:
    """*result* with, of the tasks a drive could take, only those of *ids*."""
    def keep(tasks: list[Status]) -> list[Status]:
        return [t for t in tasks if t.id in ids]
    return replace(result, pending=keep(result.pending),
                   in_progress_idle=keep(result.in_progress_idle),
                   in_progress_crashed=keep(result.in_progress_crashed))


def _why_idle(result: SweepResult, parallel: int, running: set[str]) -> str:
    """Why :func:`dispatch` picked no task, for the check's log."""
    due = {s.id for s in result.actionable(parallel)}
    if not due:
        return "nothing to start"
    if due <= running:
        return "nothing to start: each task due has its drive"
    at_work = running | {s.id for s in result.in_progress_busy}
    return f"nothing to start: {len(at_work)} at work now, so the rest wait"


# ---------------------------------------------------------------- run


#: Stop signals the wrapper outlives while the session runs, so the slot is
#: held exactly as long as it runs. systemd sends its stop signal
#: to every process of the unit (the default ``KillMode=control-group``),
#: so the session already has its own copy of those; one from anyone else (a
#: person's ``kill <MainPID>``) is passed on to it.
_WAIT_THROUGH = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
#: What the wrapper waits for: a stop signal, or its child ending.
_WAKE = {*_WAIT_THROUGH, signal.SIGCHLD}
#: Exit codes the wrapper gives meanings of its own. A session exiting
#: with one is reported as 1, so its failure is never read as a skip (75),
#: a slot problem (254) or a guard refusal (77).
RESERVED_EXITS = frozenset({NO_SLOT_EXIT, SLOT_ERROR_EXIT, NOT_FOUND_EXIT,
                            NOT_RUNNABLE_EXIT, GUARD_EXIT})
_PR_SET_PDEATHSIG = 1


def _load_prctl() -> Callable[..., int]:
    """libc's ``prctl``, loaded before the fork: the child must not import
    or load anything between fork and exec."""
    import ctypes

    return ctypes.CDLL(None, use_errno=True).prctl  # type: ignore[no-any-return]


def _child_setup(
    parent: int, mask: set[signal.Signals], prctl: Callable[..., int],
    getppid: Callable[[], int] = os.getppid,
    kill: Callable[[int, int], None] = os.kill,
) -> Callable[[], None]:
    """The ``preexec_fn`` of the session: give it back the signal mask the
    wrapper had before it blocked the stop signals, and have the kernel
    kill it when the wrapper dies, so a slot freed by the wrapper's death
    never leaves a session running without one. A wrapper that died
    before that took effect is checked for once it has."""
    def setup() -> None:
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        prctl(_PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
        if getppid() != parent:
            kill(os.getpid(), signal.SIGKILL)
    return setup


def _wait(child: "subprocess.Popen[bytes]", parent: int,
          sigwait: Callable[[set[int]], object] = signal.sigwaitinfo) -> int:
    """Wait for *child* while :data:`_WAKE` is blocked, passing each stop
    signal on to it unless *parent* (systemd, which signals the session
    itself) sent it. Whoever started the wrapper counts as systemd here: a
    test that starts it and then signals it is not "anyone else". Returns
    the child's exit code, negative for a signal."""
    while (code := child.poll()) is None:
        info = sigwait(_WAKE)
        signo, sender = info.si_signo, info.si_pid  # type: ignore[attr-defined]
        if signo != signal.SIGCHLD and sender != parent:
            child.send_signal(signo)
            try:
                print(f"drive-timer run: passed {signal.Signals(signo).name} "
                      f"from pid {sender} on to the drive's command",
                      file=sys.stderr)
            except OSError:  # a closed terminal or pipe must not end the wait
                pass
    return code


#: Exits of ``drive-timer run`` before any session began, as systemd says
#: them: the same will happen again until somebody puts it right.
AT_START = frozenset(map(str, (GUARD_EXIT, NOT_RUNNABLE_EXIT, NOT_FOUND_EXIT)))


def _teammates_words(team_dir: Path, adapter: Adapter, task: str,
                     ) -> list[str] | None:
    """The command of a drive on *task*, whose persona works on *adapter*, not
    the vendor of the team's units; None when its program is not here."""
    command: Drive = shims.answer(adapter, "command")
    program = command.program()
    if program is None:
        return None
    status = _task_of_many(team_dir, task)
    return command.words(Job(
        program=str(program), prompt=PROMPT.replace("{task}", task),
        name=f"drive-{sd.unit_slug(team_dir)}-{task}",
        model=persona_model.of(team_dir, adapter,
                               status.persona if status else None)))


def _on_its_model(team_dir: Path, unit: str, adapter: Adapter,
                  argv: list[str]) -> list[str]:
    """*argv*, the words of the drive's *unit*, on the model that the agent
    file of its task's persona names (:func:`persona_model.of`); as they are
    when it names none of the team's own vendor's, or when somebody edited
    them: another permission mode, say, is not to be lost."""
    task = drive_task(team_dir, unit)
    status = _task_of(team_dir, task)
    if (status is None or task is None
            or drive_unit_name(team_dir, task) != unit):
        return argv
    model = persona_model.of(team_dir, adapter, status.persona)
    if not model:
        return argv
    command: Drive = shims.answer(adapter, "command")
    values = command.read(argv)[0]

    def words(**limits: str) -> list[str]:
        return command.words(Job(
            program=argv[0], prompt=PROMPT.replace("{task}", task),
            name=f"drive-{sd.unit_slug(team_dir)}-{task}", **limits))

    if words(**values) != argv:
        print(f"drive-timer run: the persona's model, {model}, is not used: "
              f"this unit's command was edited by hand, so it runs as it "
              f"stands. `tigerharness drive-timer install` writes it anew.",
              file=sys.stderr)
        return argv
    print(f"drive-timer run: on the model {model}, which the persona's agent "
          f"file names", file=sys.stderr)
    return words(**{**values, "model": model})


def _with_notebook(team_dir: Path, unit: str, adapter: Adapter,
                   argv: list[str]) -> list[str]:
    """*argv* with what *adapter*'s sessions are told of the notebook of the
    task's persona (:func:`tigerharness.notebooks.told`) at the end of the
    prompt; as it is when there is nothing to tell, or no such prompt in it
    (somebody edited the unit)."""
    task = drive_task(team_dir, unit)
    status = _task_of(team_dir, task)
    if status is None or task is None or status.persona is None:
        return argv
    said = notebooks.told(team_dir, adapter, status.persona)
    prompt = PROMPT.replace("{task}", task)
    return [f"{word} {said}" if said and word == prompt else word
            for word in argv]


def _for_a_teammate(team_dir: Path, unit: str, also: Collection[str],
                    ) -> tuple[Adapter, list[str]] | int | None:
    """In the drive's *unit*, when its task's persona works on another vendor
    than the team's: that adapter and the drive's command, or the exit when
    none may start. None: the unit's own words are the ones to run."""
    task = drive_task(team_dir, unit)
    status = _task_of_many(team_dir, task)
    if (status is None or task is None
            or drive_unit_name(team_dir, task) != unit):
        return None
    tool = vendors.of_persona(team_dir, status.persona)
    if isinstance(tool, vendors.NoTool):
        print(f"drive-timer run: no drive started: {tool.why}",
              file=sys.stderr)
        return NO_SLOT_EXIT
    if tool.name == vendors.of_drives(team_dir).name:
        return None
    if tool.name not in also:
        print(f"drive-timer run: no drive started: this unit may not start "
              f"{tool.title}, which the task's persona works on. "
              f"`tigerharness init --refresh`, run by a person, allows it.",
              file=sys.stderr)
        return NO_SLOT_EXIT
    words = _teammates_words(team_dir, tool, task)
    if words is None:
        print(f"drive-timer run: cannot start "
              f"{vendors.VENDOR_CLIS[tool.name]}: it was not found",
              file=sys.stderr)
        return NOT_FOUND_EXIT
    return tool, words


def run_drive(
    team_dir: Path,
    argv: list[str],
    *,
    also: Collection[str] = (),
    env: Mapping[str, str] | None = None,
    popen: Callable[..., "subprocess.Popen[bytes]"] = subprocess.Popen,
    kill: Callable[[int, int], None] = os.kill,
    probe: Callable[..., "Look"] | None = None,
) -> int:
    """``ExecStart``: run the drive's command *argv* while holding a drive
    slot, and exit as it did.

    What is the vendor's own is asked of its adapter
    (:func:`tigerharness.vendors.of_drives`). When the task's persona works on
    another vendor, it is that one's, and the command comes from it instead
    of *argv*: only for a vendor in *also*, the unit's ``--also``, else
    :data:`NO_SLOT_EXIT` (:func:`_for_a_teammate`). The team's hard-limits guard
    not in force, or a flag in *argv* that would keep it off (``ready``,
    before any slot is taken): :data:`GUARD_EXIT`, and no session.
    Another job on a login that takes one at a time
    (:mod:`tigerharness.one_login`): before that check, which may have to ask
    who pays, it waits :data:`LOGIN_WAIT_S`, then :data:`NO_SLOT_EXIT`.
    Otherwise the program gets the guard on its own command line, and
    starts without the variables that turn every hook off or can run
    something before the guard (``command``). With a slot taken, a look
    shows what tools that command is offered (``look``, or *probe*, the
    same way; never for the health check's ``true``): a tool it must not
    have, settings that did not take effect, or a look that failed is
    :data:`GUARD_EXIT` too. New tools nobody has reviewed are turned off
    instead: the session starts on the command the look gives back, and
    what it turned off is recorded for the team to hear of once
    (:func:`tigerharness.drive_feed.tools_turned_off`). No slot free:
    :data:`NO_SLOT_EXIT`, a quiet skip. The limit or the slots unusable:
    :data:`SLOT_ERROR_EXIT`. The program not startable:
    :data:`NOT_FOUND_EXIT` or :data:`NOT_RUNNABLE_EXIT`. Otherwise its
    own exit code; when a signal ended it, the wrapper ends
    itself with the same signal (through *kill*), so systemd and
    :func:`report` see what they saw before the wrapper existed.

    The program runs as a child, not in place of this process, so the slot
    lock never reaches it or anything it starts: nothing it does can free
    the slot early, and nothing it leaves behind can hold the slot. The
    slot is freed when this process ends, however it ends, and the kernel
    kills the program when it does (:func:`_child_setup`). Stop signals are
    blocked and read with their sender (:func:`_wait`). A program exiting
    with one of :data:`RESERVED_EXITS` is reported as 1.

    In a drive's unit of a team with a log channel, the status feed
    (:mod:`tigerharness.drive_feed`) posts from a thread of its own while
    the session runs, and its output reaches the log when it ends.
    """
    env = os.environ if env is None else env
    team_dir = team_dir.resolve()
    unit = env.get(INSIDE_ENV) or service_name(team_dir)
    if not argv:
        print("drive-timer run: no command to run (give it after --)",
              file=sys.stderr)
        return 2
    adapter = vendors.of_drives(team_dir)
    from . import next_drive

    if not _offers_no_tools(argv):
        found_for = _for_a_teammate(team_dir, unit, also)
        if isinstance(found_for, int):
            return found_for
        if found_for is not None:
            adapter, argv = found_for
        else:
            argv = _on_its_model(team_dir, unit, adapter, argv)
        argv = _with_notebook(team_dir, unit, adapter, argv)
    # Before the slot: a drive that waits here holds nobody else's up.
    try:
        turn = one_login.take(
            adapter, f"a drive of {team_dir.name} ({unit})", LOGIN_WAIT_S,
            lambda said: print(f"drive-timer run: {said}", file=sys.stderr))
    except one_login.Taken as who:
        print(f"drive-timer run: no drive started: {adapter.title} works one "
              f"job at a time on one login, and {who} still has it, so a "
              f"later check starts this one", file=sys.stderr)
        return NO_SLOT_EXIT
    except OSError as exc:
        print(f"drive-timer run: no drive started: the lock of "
              f"{adapter.title}'s login cannot be used: {exc}",
              file=sys.stderr)
        return SLOT_ERROR_EXIT
    with turn:
        with one_login.lent():
            found = shims.answer(adapter, "ready")(team_dir, argv)
        if found:
            print(f"drive-timer run: no drive started in {team_dir}: "
                  f"{describe(found)}", file=sys.stderr)
            return GUARD_EXIT
        look = (None if _offers_no_tools(argv) else
                probe or shims.answer(adapter, "look"))
        task = drive_task(team_dir, unit)
        before = _task_of(team_dir, task)
        code = _run_in_turn(team_dir, adapter, turn, unit, argv, look, env,
                            popen, kill)
    after = _task_of(team_dir, task) if before else None
    if (task and before and after and code != NO_SLOT_EXIT
            and after.sessions == before.sessions
            and after.session_ref == before.session_ref):
        # The tool ended before it claimed (a model it does not know, say), so
        # no try was counted, and the next check would start it again.
        model = persona_model.of(team_dir, adapter, before.persona)
        next_drive.never_began(  # never raises
            team_dir, task, time.time(), own_model=bool(model)
            and code not in (0, *RESERVED_EXITS)
            and shims.answer(adapter, "command").read(
                argv)[0].get("model") == model)
    return code


def _run_in_turn(
    team_dir: Path, adapter: "Adapter", turn: one_login.Turn, unit: str,
    argv: list[str],
    look: Callable[..., "Look"] | None, env: Mapping[str, str],
    popen: Callable[..., "subprocess.Popen[bytes]"],
    kill: Callable[[int, int], None],
) -> int:
    """The rest of :func:`run_drive`, with the turn on the vendor's login
    taken (:mod:`tigerharness.one_login`)."""
    from . import drive_feed, drive_slots
    from .shims import limits as jobs

    started = shims.answer(adapter, "command").start(team_dir, argv,
                                                     os.environ)
    argv, child_env = started.argv, started.env
    for name, why in started.dropped.items():
        print(f"drive-timer run: {name} is set here; {argv[0]} starts "
              f"without it, since {why}", file=sys.stderr)
    try:
        lease = drive_slots.take(team_dir, unit)
    except drive_slots.SlotError as exc:
        print(f"drive-timer run: no drive started: {exc}", file=sys.stderr)
        return SLOT_ERROR_EXIT
    if lease is None:
        print(f"drive-timer run: no drive started: every drive slot on this "
              f"computer is in use, so a later check starts it. "
              f"`tigerharness drive-timer limit` shows them.", file=sys.stderr)
        return NO_SLOT_EXIT
    prctl = _load_prctl()
    if look is not None:
        try:
            verdict = look(argv, child_env, setup=_child_setup(
                os.getpid(), signal.pthread_sigmask(signal.SIG_BLOCK, ()), prctl))
        except CannotStart as exc:
            lease.release()
            print(f"drive-timer run: cannot start {argv[0]}: {exc}",
                  file=sys.stderr)
            return (NOT_FOUND_EXIT if isinstance(exc.cause, FileNotFoundError)
                    else NOT_RUNNABLE_EXIT)
        if verdict.problems:
            lease.release()
            print(f"drive-timer run: no drive started in {team_dir}: "
                  f"{describe(verdict.problems)}", file=sys.stderr)
            return GUARD_EXIT
        argv = verdict.argv
        if verdict.off:
            print(f"drive-timer run: turned off for this drive, since nobody "
                  f"has reviewed them yet: {', '.join(verdict.off)}",
                  file=sys.stderr)
            drive_feed.tools_turned_off(team_dir, verdict.off, time.time())
    _version.note_in_log()  # a drive starts here
    feed = drive_feed.open_feed(team_dir, drive_task(team_dir, unit), env,
                                adapter)
    if not _offers_no_tools(argv):
        jobs.note(adapter, time.time())
    with lease, turn:
        # SIGCHLD ignored by whoever started this process would have the
        # kernel reap the child unseen: no wake-up, and its exit code lost.
        chld = signal.signal(signal.SIGCHLD, signal.SIG_DFL)
        # Blocked before the fork, so neither a stop signal nor the child's
        # end can slip in between starting it and waiting for it.
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, _WAKE)
        try:
            try:
                child = popen(
                    argv, close_fds=True, stdout=feed.out if feed else None,
                    env=child_env,
                    preexec_fn=_child_setup(os.getpid(), mask, prctl))
            except FileNotFoundError as exc:
                print(f"drive-timer run: cannot start {argv[0]}: {exc}",
                      file=sys.stderr)
                return NOT_FOUND_EXIT
            except (OSError, subprocess.SubprocessError) as exc:
                print(f"drive-timer run: cannot start {argv[0]}: {exc}",
                      file=sys.stderr)
                return NOT_RUNNABLE_EXIT
            # After the fork, and with the stop signals still blocked, so
            # the feed's thread never takes one that is for _wait.
            if feed:
                feed.start()
            code = _wait(child, os.getppid())
        finally:
            # Drop what arrived after the child ended, then unblock.
            while signal.sigtimedwait(_WAKE, 0) is not None:
                pass
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)
            signal.signal(signal.SIGCHLD, chld)
    if feed:  # slot and login are free by now: a slow Slack holds up nothing
        feed.finish()
    if code in RESERVED_EXITS:
        print(f"drive-timer run: {argv[0]} exited {code}, which is one of "
              f"this wrapper's own codes; reported as 1.", file=sys.stderr)
        return 1
    if code >= 0:
        return code
    signum = -code
    try:
        signal.signal(signum, signal.SIG_DFL)
    except (OSError, ValueError):  # SIGKILL and SIGSTOP have no handler
        pass
    kill(os.getpid(), signum)
    # Only reached for a signal whose default is not to end the process.
    return 128 + signum


# ---------------------------------------------------------------- CLI


def _settings_from_args(args: argparse.Namespace, team_dir: Path) -> DriveSettings:
    """The installed settings, with each flag given on the command line
    replacing its one value; ``none`` clears a cap or the model. A
    hand-added ExecStart flag is not judged here: :func:`install` refuses
    it, naming it, unless ``--force``. Raises ValueError for a bad value,
    or for installed settings that cannot be read (:func:`_unreadable`)."""
    given: dict[str, object] = {}
    for name, value in (("model", args.model),
                        ("max_budget_usd", args.max_budget_usd),
                        ("max_turns", args.max_turns)):
        if value is None:
            continue
        if value.strip().lower() == CLEAR:
            given[name] = None
        else:
            given[name] = _int(value, "--max-turns") if name == "max_turns" else value
    if args.interval is not None:
        given["interval_min"] = args.interval
    if args.drives is not None:
        given["drives"] = args.drives
    try:
        installed = current_settings(team_dir, allow_unknown=True)
    except ValueError as exc:
        raise ValueError(_unreadable(
            Path(service_name(team_dir)), team_dir, exc)) from None
    return replace(installed, **given)


def _show_cmd(args: argparse.Namespace, team_dir: Path,
              settings: DriveSettings) -> int:
    unit_dir = sd.default_unit_dir()
    try:
        plan = _plan(team_dir, unit_dir, settings=settings,
                     program=args.program, tigerharness_bin=args.tigerharness,
                     path_env=None, force=args.force)
        texts = plan.texts(team_dir)
    except (_Refused, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    for i, (path, text) in enumerate(texts.items()):
        print(f"# {path}")
        print(text, end="" if i == len(texts) - 1 else "\n")
    print(f"# settings: {settings.describe()}", file=sys.stderr)
    return 0


def _limit_cmd(value: int | None) -> int:
    """``drive-timer limit [N]``."""
    from . import drive_slots, usage_guard

    if value is not None:
        refused = usage_guard.refuse_in_drive("the drive limit")
        if refused:
            print(f"error: {refused}", file=sys.stderr)
            return 1
        try:
            path = drive_slots.write_limit(value)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        except OSError as exc:
            print(f"error: cannot write the drive limit: {exc}", file=sys.stderr)
            return 1
        print(f"drive limit: {value} at once on this computer (written to "
              f"{path}). It takes effect at the next check; running drives "
              f"go on.")
    try:
        pool = drive_slots.peek()
    except drive_slots.SlotError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if value is None:
        source = (f"set in {drive_slots.limit_file()}" if pool.from_file else
                  f"the default; `tigerharness drive-timer limit N` sets it")
        print(f"drive limit: {pool.limit} at once on this computer ({source})")
    print(f"in use:      {pool.describe()}")
    return 0


def _usage_cmd(value: str | None) -> int:
    """``drive-timer usage [N]``."""
    from . import usage_guard

    if value is not None:
        refused = usage_guard.refuse_in_drive()
        if refused:
            print(f"error: {refused}", file=sys.stderr)
            return 1
        try:
            path = usage_guard.write_line(usage_guard.parse_line(value))
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        except OSError as exc:
            print(f"error: cannot write the usage line: {exc}", file=sys.stderr)
            return 1
        print(f"usage line written to {path}, for every team on this "
              f"computer that sets no line of its own. It takes effect at "
              f"the next check.")
    try:
        usage_guard.read_line()
    except usage_guard.LineError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    reading = usage_guard.read(caller_says_why=True)  # its error is a line
    for line in usage_guard.status_lines(reading):
        print(line)
    return 0


def _jobs_cmd(value: int | None) -> int:
    """``drive-timer jobs [N]``."""
    from . import usage_guard
    from .shims import limits as jobs

    if value is not None:
        refused = usage_guard.refuse_in_drive("the cap on jobs a day")
        if refused:
            print(f"error: {refused}", file=sys.stderr)
            return 1
        try:
            path = jobs.write_cap(value)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        except OSError as exc:
            print(f"error: cannot write the cap: {exc}", file=sys.stderr)
            return 1
        print(f"cap written to {path}, for every team on this computer.")
    for name in vendors.VENDORS:
        adapter = vendors.adapter(name)
        said = jobs.line(adapter, time.time())
        if said:
            print(f"{adapter.title}: {said}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tigerharness drive-timer",
        description=(
            "Work a team's journal unattended: a systemd user timer, and a "
            "watcher on journal/active/, that start a check whenever "
            "something may be due; when `journal due` finds actionable "
            "work, the check starts one drive (a session) per task, up to "
            "the team's `journal parallel` setting (ADR 0014)."
        ),
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, help_text in (
        ("install", "write the units, enable and start the timer and the "
                    "watcher (idempotent)"),
        ("show", "print the units install would write, change nothing"),
        ("remove", "stop, disable and delete the team's drive units"),
        ("status", "the next run, the watcher, the last check's result, the "
                   "drives and their slots, the plan's usage, notify health"),
        ("report", "ExecStopPost hook: DM the Operator about a failed drive"),
        ("run", "ExecStart of a drive: run the session's command while "
                "holding a drive slot"),
        ("dispatch", "ExecStart of the check: start a drive for each task "
                     "the team works on now"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--team-dir", default=".", type=Path,
                       help="the team root (default: current directory)")
        if name == "run":
            p.add_argument(ALSO_WORD, action="append", default=[],
                           choices=sorted(vendors.VENDORS), metavar="VENDOR",
                           help="another vendor whose tool may be started, "
                                "for a teammate who works on it (install "
                                "writes it from the roster)")
            p.add_argument("command", nargs=argparse.REMAINDER,
                           help="-- then the session's command to run")
        if name == "dispatch":
            p.add_argument("--drives", choices=DRIVES, default=BACKUP,
                           help="backup: start drives only while no worker "
                                "is open (default); off: start none")
        if name not in ("install", "show"):
            continue
        for cli in vendors.VENDOR_CLIS.values():
            p.add_argument(f"--{cli}", dest="program", default=None,
                           metavar="PATH",
                           type=lambda path, cli=cli: (cli, Path(path)),
                           help=f"the {cli} the drives run, for a team that "
                                f"runs on it (default: the installed unit's, "
                                f"else the one found in ~/.local/bin or on "
                                f"PATH)")
        p.add_argument("--tigerharness", default=None, type=Path,
                       help="the tigerharness the unit runs (default: the "
                            "installed unit's, else the team's .venv, its "
                            "parent's, else PATH)")
        p.add_argument("--model", default=None,
                       help="the drive's model (default: the CLI's own; "
                            "`none` clears it)")
        p.add_argument("--max-budget-usd", default=None,
                       help="a dollar cap per drive (default: none; `none` "
                            "clears it)")
        p.add_argument("--max-turns", default=None,
                       help="a turn cap per drive (default: none; `none` "
                            "clears it)")
        p.add_argument("--interval", default=None, type=int,
                       help=f"minutes from the end of one check to the "
                            f"next (default: {DEFAULT_INTERVAL_MIN})")
        p.add_argument("--drives", default=None, choices=DRIVES,
                       help="backup: the check starts drives only while no "
                            "worker of the team is open; off: it starts "
                            "none, and keeps its other work (default: the "
                            "installed unit's, else backup)")
        p.add_argument("--force", action="store_true",
                       help="repoint a same-named unit that drives another "
                            "folder, and overwrite units edited by hand "
                            "(show: print what that would write)")
    lim = sub.add_parser(
        "limit",
        help="show or set how many drives may run at once on this computer, "
             "across every team",
        description=(
            "The machine-wide drive limit: how many drives ("
            "sessions started by any team's drive timer) run at once. With "
            "no N, show it and the drives holding a slot; with N, set it "
            "(1 to 64). It takes effect at the next check; running drives "
            "are never stopped."))
    lim.add_argument("value", nargs="?", type=int, default=None,
                     metavar="N", help="the new limit")
    use = sub.add_parser(
        "usage",
        help="show how much of the plan is used, or set the line at "
             "which drives pause on this computer",
        description=(
            "The computer's usage line: when the plan's 5-hour or "
            "weekly limit is used to this percentage or past it, no new "
            "drive starts, running drives stop at their next safe point, "
            "and work goes on by itself once the plan is below it. It "
            "counts for every team on this computer that sets no line of "
            "its own: `tigerharness journal usage --five-hour N --weekly N` "
            "sets a team's, and wins. With no N, show the usage and the "
            "line; with N, set the line (1 to 100; default 75). A drive "
            "does not set it."))
    use.add_argument("value", nargs="?", default=None, metavar="N",
                     help="the new line, in percent")
    day = sub.add_parser(
        "jobs",
        help="show or set how many drives may start in 24 hours while a "
             "plan's usage cannot be read",
        description=(
            "The cap on jobs a day: for a vendor whose tool does not say "
            "how far its plan is used, at most this many drives start in 24 "
            "hours on this computer, whatever team starts them. Running "
            "drives are never stopped for it. With no N, show it; with N, "
            "set it (0 starts none). A drive does not set it."))
    day.add_argument("value", nargs="?", type=int, default=None,
                     metavar="N", help="the new cap")
    args = parser.parse_args(argv)
    if args.cmd == "limit":
        return _limit_cmd(args.value)
    if args.cmd == "usage":
        return _usage_cmd(args.value)
    if args.cmd == "jobs":
        return _jobs_cmd(args.value)
    team_dir = args.team_dir.resolve()
    if args.cmd == "run":
        command = args.command[1:] if args.command[:1] == ["--"] else args.command
        return run_drive(team_dir, command, also=args.also)
    if args.cmd == "dispatch":
        return dispatch(team_dir, drives=args.drives)

    if args.cmd in ("install", "show"):
        try:
            settings = _settings_from_args(args, team_dir)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if args.program:
            said, args.program = args.program
            if said != _cli(team_dir):
                print(f"error: this team's drives run {_cli(team_dir)}, not "
                      f"{said}: pass --{_cli(team_dir)} PATH", file=sys.stderr)
                return 2

    if args.cmd == "show":
        return _show_cmd(args, team_dir, settings)

    if args.cmd == "install":
        result = install(team_dir, settings=settings, program=args.program,
                         tigerharness_bin=args.tigerharness, force=args.force)
    elif args.cmd == "remove":
        result = remove(team_dir)
    elif args.cmd == "status":
        result = status(team_dir)
    else:
        result = report(team_dir)
    stream = sys.stdout if result.ok else sys.stderr
    for line in result.messages:
        print(line, file=stream)
    return 0 if result.ok else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
