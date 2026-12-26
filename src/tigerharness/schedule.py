"""Tasks that repeat: a timer queues the same brief again and again.

``tigerharness schedule add weekly-tidy --when "Mon 09:00" --persona Ada
--brief tidy.md`` writes two systemd *user* units: a timer that says when,
and a service that runs ``tigerharness schedule run weekly-tidy``, which
puts the brief on the team's board as a new task. A drive or a worker then
works it like any other. No model runs for the queueing itself.

**A run is skipped while the last task of the same schedule is still
open** (:func:`open_task`), so a board nobody works does not fill up with
copies of one chore. The team's log channel is told.

**The units are the only place a schedule lives**: its title, persona and
brief are in the service file, in an ``[X-Schedule]`` section (systemd
ignores sections that begin with ``X-``). So nothing in the team's folder
that a drive edits as part of its work changes what is queued next week,
and there is no second copy to compare with: a session that can write the
unit folder could plant a timer of its own anyway. ``add`` and ``remove``
refuse in a drive and in a worker (:mod:`tigerharness.markers`). Both are a
seat belt, not a wall: such a session runs as the same user.

The units are the team's by content, as the drive timer's are: the service
belongs to the team whose root is its ``WorkingDirectory``. So
``tigerharness units`` lists them and ``dismiss`` removes them with the
team.
"""

# vendor words left: 1 (ADR 0019)
from __future__ import annotations

import argparse
import base64
import json
import logging
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import drive_timer as dt
from . import markers
from . import remote_control as rc
from ._logging import ALSO_PRINTED
from .journal import operator_words, scaffold
from .journal.paths import JournalPaths

log = logging.getLogger("tigerharness.schedule")

#: Not a vendor's: installed units have this name, on any vendor.
UNIT_PREFIX = "claude-schedule-"
#: Begins the name part of each task's id, so that a run finds the last one.
SLUG_PREFIX = "repeat-"
#: A task id keeps 40 characters of its name; the prefix takes seven.
_NAME_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
NAME_MAX = 30
#: What a systemd calendar time is written with; nothing else gets into
#: the unit. systemd itself says whether it means anything.
_WHEN_RE = re.compile(r"[A-Za-z0-9 ,.:*/~_+-]{1,100}")
#: A brief this long still fits a unit file that tigerharness reads
#: (``remote_control._UNIT_READ_MAX``) once it is written as base64.
BRIEF_MAX = 32 * 1024
TITLE_MAX = 200
_BRIEF_LINE = 200

Notifier = Callable[[], object]


class Unknown(ValueError):
    """The team has no schedule of that name."""


@dataclass(frozen=True)
class Schedule:
    name: str
    when: str
    persona: str
    title: str
    brief: str


def service_name(team_dir: Path, name: str) -> str:
    """The team's part may hold a dot, *name* never does: so two teams'
    units never share a name because of where the dashes fall."""
    return f"{UNIT_PREFIX}{rc.unit_slug(team_dir)}.{name}.service"


# ---------------------------------------------------------------- the units


def render_service(team_dir: Path, tigerharness_bin: Path,
                   schedule: Schedule) -> str:
    """Raises ValueError for a text that cannot be written into a unit."""
    name = service_name(team_dir, schedule.name)
    data = base64.b64encode(schedule.brief.encode("utf-8")).decode("ascii")
    brief = "\n".join(f"Brief={data[i:i + _BRIEF_LINE]}"
                      for i in range(0, len(data), _BRIEF_LINE))
    return rc._stamped(f"""\
[Unit]
Description=Queue team {rc._spec(team_dir.name)}'s repeating task {schedule.name}

[Service]
Type=oneshot
WorkingDirectory={rc._spec(str(team_dir))}
Nice=10
TimeoutStartSec=5min
{dt._limit_lines(dt.CHECK_LIMITS)}
ExecStart={rc._exec_path(str(tigerharness_bin))} schedule run {schedule.name} --team-dir {rc._exec_word(str(team_dir))}
# Logs: journalctl --user -u {name.removesuffix(".service")}
StandardOutput=journal
StandardError=journal
SyslogIdentifier={name.removesuffix(".service")}

# What is queued. systemd ignores this section; `tigerharness schedule run`
# reads it. To read the brief: tigerharness schedule show {schedule.name}
[X-Schedule]
Persona={rc._check_value(schedule.persona)}
Title={schedule.title}
{brief}
""")


def render_timer(team_dir: Path, schedule: Schedule) -> str:
    return rc._stamped(f"""\
[Unit]
Description=When team {rc._spec(team_dir.name)}'s repeating task {schedule.name} is queued

[Timer]
Unit={service_name(team_dir, schedule.name)}
OnCalendar={schedule.when}
# A run the computer was off for comes at the next start.
Persistent=true

[Install]
WantedBy=timers.target
""")


def read(service: Path) -> Schedule:
    """The schedule in *service* and its timer. Raises ValueError when the
    file does not hold one (edited by hand, or gone)."""
    said: dict[str, str] = {}
    brief = ""
    for line in rc._unit_lines(service):
        for key in ("Persona", "Title", "Brief"):
            value = rc._value_of(line, key)
            if value is not None and key == "Brief":
                brief += value
            elif value is not None:
                said[key] = value
    when = ""
    for line in rc._unit_lines(service.with_suffix(".timer")):
        when = rc._value_of(line, "OnCalendar") or when
    try:
        text = base64.b64decode(brief, validate=True).decode("utf-8")
        if not text:
            raise ValueError("no brief in it")
        return Schedule(name=service.stem.rpartition(".")[2], when=when,
                        persona=said["Persona"], title=said["Title"],
                        brief=text)
    except KeyError as exc:
        why = f"no {exc.args[0]}= line"
    except ValueError as exc:
        why = str(exc)
    raise ValueError(f"{service} cannot be read as a schedule ({why}): set "
                     f"it up again with `tigerharness schedule add ... "
                     f"--replace`")


def owned_services(team_dir: Path, unit_dir: Path | None = None) -> list[Path]:
    """The services of the team's schedules, by their WorkingDirectory."""
    team = team_dir.resolve()
    return [p for p in sorted((unit_dir or rc.default_unit_dir()).glob(
                f"{UNIT_PREFIX}*.service"))
            if rc.read_working_directory(p) == team]


def owned_units(team_dir: Path, unit_dir: Path | None = None) -> list[Path]:
    """Each schedule's timer, when it is there, then its service."""
    return [u for service in owned_services(team_dir, unit_dir)
            for u in (service.with_suffix(".timer"), service) if u.exists()]


# ----------------------------------------------------------------- the board


def open_task(paths: JournalPaths, name: str) -> tuple[str, str] | None:
    """The last task of schedule *name* that is not done yet, as ``(id,
    state)``: waiting, being worked, blocked, paused or parked with a
    question. One whose state cannot be read counts as open."""
    its = re.compile(rf"\d{{8}}-\d{{6}}-{SLUG_PREFIX}{re.escape(name)}"
                     rf"-[0-9a-f]{{8}}")
    found = None
    for folder, ids in ((paths.active, paths.list_active_ids()),
                        (paths.needs_input, paths.list_needs_input_ids())):
        for task_id in filter(its.fullmatch, ids):
            try:
                state = str(json.loads((folder / task_id / "status.json")
                                       .read_text(encoding="utf-8"))["state"])
            except (OSError, ValueError, KeyError, TypeError):
                state = "unreadable"
            if state != "done":
                found = max(found or ("", ""), (task_id, state))
    return found


def _tell(team_dir: Path, text: str, notifier: Notifier | None, *,
          dm: bool = False) -> bool:
    """Send *text* to the team's log channel, or with *dm* to the
    Operator. True when it went. Never raises: what was done stands."""
    from .slack_bridge.notify import SlackNotifier, slack_escape

    try:
        if notifier is not None:
            backend = notifier()
        elif dm:
            backend = SlackNotifier.try_load(base=team_dir)
        else:
            backend = SlackNotifier.for_log_channel(team_dir)
        return backend is not None and bool(
            backend.dm_text(slack_escape(text)))  # type: ignore[attr-defined]
    except Exception as exc:  # not its repr, which can hold the team's .env
        log.warning("schedule: the Slack note failed: %s", type(exc).__name__)
        return False


def run(team_dir: Path, name: str, *, unit_dir: Path | None = None,
        log_notifier: Notifier | None = None,
        notifier: Notifier | None = None) -> rc.Result:
    """Queue schedule *name*'s task, unless its last one is still open.
    A failure is told to the Operator, and fails the unit; not a name
    nobody set up, which only a hand can type."""
    team_dir = team_dir.resolve()
    result = rc.Result(ok=True)
    title = name
    try:
        schedule = _find(team_dir, name, unit_dir)
        title = schedule.title
        paths = JournalPaths(root=team_dir / "journal")
        still = open_task(paths, name)
        if still:
            task_id, state = still
            result.messages.append(f"skipped {name}: its last task, "
                                   f"{task_id}, is still open ({state})")
            _tell(team_dir, f"The repeating task \"{title}\" was not queued "
                            f"again: the last one is still open ({state}).",
                  log_notifier)
            return result
        if scaffold.validate_personas(team_dir, {schedule.persona}):
            raise ValueError(f"the team has no persona {schedule.persona}")
        operator_words.ensure(paths)
        task = scaffold.new_task(
            prd_text=schedule.brief, persona=schedule.persona, paths=paths,
            title=title, slug=SLUG_PREFIX + name, autonomy="judgement")
    except Unknown as exc:
        return _fail(result, str(exc))
    except Exception as exc:  # whatever it is, somebody must hear of it
        told = _tell(team_dir, f"{team_dir.name}: the repeating task "
                     f"\"{title}\" could not be queued: {exc}. It is tried "
                     f"again at its next time; ask the team to look at it.",
                     notifier, dm=True)
        return _fail(result, f"{name} was not queued: {exc}" + (
            "" if told else " (and the Slack note about it did not go)"))
    result.changed = True
    result.messages.append(f"queued {task.task_id}")
    return result


# ------------------------------------------------------------- the commands


def _fail(result: rc.Result, message: str) -> rc.Result:
    result.ok = False
    result.messages.append(message)
    log.warning("schedule: %s", message, extra=ALSO_PRINTED)
    return result


def _find(team_dir: Path, name: str, unit_dir: Path | None) -> Schedule:
    """The team's schedule *name*. Raises :class:`Unknown` when there is
    none, ValueError when its unit cannot be read."""
    wanted = service_name(team_dir, name)
    mine = owned_services(team_dir, unit_dir)
    for service in mine:
        if service.name == wanted:
            return read(service)
    names = ", ".join(s.stem.rpartition(".")[2] for s in mine) or "none"
    raise Unknown(f"{team_dir.name} has no schedule {name!r} (it has: "
                  f"{names})")


def _next_times(when: str) -> list[str]:
    """The next three times *when* means, in systemd's words. Raises
    ValueError when it means none."""
    how = ("write it as systemd does: \"Mon 09:00\" (every Monday), "
           "\"09:00\" (every day), \"*-*-01 09:00\" (the 1st of each month)")
    if not _WHEN_RE.fullmatch(when):
        raise ValueError(f"--when {when!r} is not a time; {how}")
    try:
        proc = dt._probe(["systemd-analyze", "calendar", "--iterations=3",
                          "--", when])
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"cannot ask systemd what --when means: {exc}"
                         ) from None
    times = re.findall(r"^\s*(?:Next elapse|Iteration #\d+): (.+?)\s*$",
                       proc.stdout, re.M)
    if proc.returncode or not times:
        raise ValueError(f"systemd does not know the time --when {when!r}; "
                         f"{how}")
    if times[0] == "never":
        raise ValueError(f"--when {when!r} is in the past: it never comes")
    return times


def _schedule_of(team_dir: Path, name: str, when: str, persona: str,
                 title: str | None, brief: Path) -> Schedule:
    """The schedule the command line asks for. Raises ValueError or
    OSError when a run could not queue it."""
    if len(name) > NAME_MAX or not _NAME_RE.fullmatch(name):
        raise ValueError(f"the name {name!r} must be small letters, digits "
                         f"and single dashes, at most {NAME_MAX}")
    known = scaffold.canonicalize_persona(team_dir, persona)
    if scaffold.validate_personas(team_dir, {known}):
        raise ValueError(f"--persona {persona!r}: the team has no such "
                         f"persona")
    if not brief.is_file():
        raise ValueError(f"--brief: no file {brief}")
    try:
        text = brief.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"--brief: {brief} is not UTF-8 text") from None
    if not text.strip():
        raise ValueError(f"--brief: {brief} is empty")
    if len(text.encode("utf-8")) > BRIEF_MAX:
        raise ValueError(f"--brief: {brief} is longer than {BRIEF_MAX // 1024}"
                         f" KB; keep the long part in a file it names")
    # One line, whatever blank or line end is in it (a full-width space).
    title = " ".join((title or scaffold._first_h1(text)).split())
    if not title:
        raise ValueError("no title: give --title, or start the brief with "
                         "a \"# \" heading")
    if len(title) > TITLE_MAX or "\\" in title or any(
            ord(c) < 32 or 127 <= ord(c) < 160 for c in title):
        raise ValueError(f"the title must have at most {TITLE_MAX} "
                         f"characters, no backslash and no control "
                         f"character: give --title")
    return Schedule(name=name, when=when.strip(), persona=known, title=title,
                    brief=text)


def add(team_dir: Path, *, name: str, when: str, persona: str,
        brief: Path, title: str | None = None, replace: bool = False,
        tigerharness_bin: Path | None = None, unit_dir: Path | None = None,
        runner: rc.Runner | None = None,
        log_notifier: Notifier | None = None) -> rc.Result:
    """Write the schedule's two units and start its timer. With *replace*
    an existing schedule of the same name is written anew."""
    team_dir = team_dir.resolve()
    unit_dir = unit_dir or rc.default_unit_dir()
    result = rc.Result(ok=True)
    refused = markers.refused("setting up a repeating task")
    if refused:
        return _fail(result, refused)
    if not (rc._is_linux() and rc._have_systemctl()):
        return _fail(result, "a schedule is a systemd user timer (Linux), "
                             "and this computer has no systemctl")
    if not rc._is_team_root(team_dir):
        return _fail(result, f"{team_dir} is not a team's folder (it has no "
                             f"configs/personas.yaml)")
    runner = runner or rc._systemctl
    service = unit_dir / service_name(team_dir, name)
    timer = service.with_suffix(".timer")
    was = service.exists() or timer.exists()
    try:
        schedule = _schedule_of(team_dir, name, when, persona, title, brief)
        times = _next_times(schedule.when)
        if service.exists() and (
                owner := rc.read_working_directory(service)) != team_dir:
            raise ValueError(f"{service.name} is another folder's: {owner}. "
                             f"Give this schedule another name")
        if was and not replace:
            raise ValueError(f"there is a schedule {name!r} already: pass "
                             f"--replace to write it anew")
        found = rc.team_bin_dir(team_dir)
        th = tigerharness_bin or (found and found / "tigerharness")
        if not th:
            raise ValueError("the team's tigerharness was not found: pass "
                             "--tigerharness PATH")
        th = th.absolute()
        probe = dt._probe([str(th), "schedule", "run", "--help"])
        if probe.returncode:
            raise ValueError(f"{th} has no `schedule run`: it is too old or "
                             f"broken")
        texts = {service: render_service(team_dir, th, schedule),
                 timer: render_timer(team_dir, schedule)}
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return _fail(result, f"{exc}. Nothing was changed.")
    # Off while it changes: systemd clears a timer's memory of its last run
    # only then (below).
    if timer.exists() and not rc._run(runner, ["stop", timer.name],
                                      result):
        return result
    try:
        unit_dir.mkdir(parents=True, exist_ok=True)
        for path, text in texts.items():
            dt._write(path, text)
    except (OSError, ValueError) as exc:  # a character with no UTF-8 form
        return _fail(result, f"could not write the units: {exc}. {name} is "
                             f"not on. Once that is fixed, run this again "
                             f"with --replace")
    result.changed, result.unit_path = True, service
    for args in (["daemon-reload"], ["clean", "--what=state", timer.name],
                 ["enable", "--now", timer.name]):
        # `clean` drops the memory of the last run, which outlives the
        # files: a schedule removed in March and set up again in May would
        # otherwise catch up at once on a time it missed in between. One
        # task too early at worst, so it stops nothing (it needs the user's
        # D-Bus, which not every computer has).
        step = rc.Result(ok=True) if args[0] == "clean" else result
        if rc._run(runner, args, step):
            continue
        if step is not result:
            result.messages.append("note: a first task may be queued at once "
                                   "(" + "; ".join(step.messages) + ")")
            continue
        result.messages.append(f"{name} is written but not on. Once that "
                               f"is fixed, run this again with --replace")
        return result
    what = "changed" if was else "set up"
    result.messages += [
        f"{what}: \"{schedule.title}\" is queued for {schedule.persona} at "
        f"\"{schedule.when}\". The next times: {'; '.join(times)}",
        f"to end it: tigerharness schedule remove {name}"]
    _tell(team_dir, f"Repeating task {what}: \"{schedule.title}\", for "
                    f"{schedule.persona}, next {times[0]}.", log_notifier)
    return result


def remove(team_dir: Path, name: str, *, unit_dir: Path | None = None,
           runner: rc.Runner | None = None,
           log_notifier: Notifier | None = None) -> rc.Result:
    """Stop the schedule and delete its units. A task it queued stays."""
    team_dir = team_dir.resolve()
    runner = runner or rc._systemctl
    result = rc.Result(ok=True)
    refused = markers.refused("removing a repeating task")
    if refused:
        return _fail(result, refused)
    units = [u for u in owned_units(team_dir, unit_dir)
             if u.stem == Path(service_name(team_dir, name)).stem]
    if not units:
        return _fail(result, f"{team_dir.name} has no schedule {name!r}")
    for unit in units:
        if not rc._run(runner, ["stop", unit.name], result):
            return result
    for unit in units:
        if unit.suffix == ".timer":
            rc._run(runner, ["disable", unit.name], result)
        unit.unlink(missing_ok=True)
        result.messages.append(f"removed {unit}")
    result.changed = True
    rc._run(runner, ["daemon-reload"], result)
    _tell(team_dir, f"Repeating task removed: {name}. It is not queued "
                    f"any more.", log_notifier)
    return result


def listing(team_dir: Path, *, unit_dir: Path | None = None,
            runner: rc.Runner | None = None) -> rc.Result:
    """Each schedule: when, its next run, whose, and the task still open."""
    team_dir = team_dir.resolve()
    runner = runner or rc._systemctl
    result = rc.Result(ok=True)
    services = owned_services(team_dir, unit_dir)
    if not services:
        result.messages.append(f"{team_dir.name} has no repeating tasks")
    for service in services:
        try:
            s = read(service)
        except ValueError as exc:
            _fail(result, str(exc))
            continue
        at = dt._next_run(runner, f"{service.stem}.timer", result)
        still = open_task(JournalPaths(root=team_dir / "journal"), s.name)
        result.messages.append(
            f"{s.name}: \"{s.title}\", for {s.persona}\n"
            f"  when: \"{s.when}\", next {at}\n"
            f"  open: " + (f"{still[0]} ({still[1]}); no new one is queued "
                           f"until it is done" if still else "no task"))
    return result


def show(team_dir: Path, name: str, *,
         unit_dir: Path | None = None) -> rc.Result:
    result = rc.Result(ok=True)
    try:
        s = _find(team_dir.resolve(), name, unit_dir)
    except ValueError as exc:
        return _fail(result, str(exc))
    result.messages.append(f"{s.name}: \"{s.title}\", for {s.persona}, at "
                           f"\"{s.when}\". The brief:\n\n{s.brief}")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tigerharness schedule",
        description=(
            "Tasks that repeat: a systemd user timer puts the same brief on "
            "the team's board each time, and skips a time while the last "
            "one is still open. For the Operator: a drive or a worker sets "
            "none up and removes none."))
    sub = parser.add_subparsers(dest="cmd", required=True)
    for cmd, text in (
        ("add", "set up a repeating task, or change one (--replace)"),
        ("list", "the team's repeating tasks and when each comes next"),
        ("show", "one of them, with its brief"),
        ("remove", "end one; a task it already queued stays"),
        ("run", "queue its task now, unless the last one is still open "
                "(what the timer runs)"),
    ):
        p = sub.add_parser(cmd, help=text, description=text)
        if cmd != "list":
            p.add_argument("name", help="its short name, such as weekly-tidy")
        p.add_argument("--team-dir", default=".", type=Path,
                       help="the team root (default: current directory)")
        if cmd != "add":
            continue
        p.add_argument("--when", required=True, metavar="TIME",
                       help="when, as systemd writes it: \"Mon 09:00\", "
                            "\"09:00\" (every day), \"*-*-01 09:00\" (the "
                            "1st of each month)")
        p.add_argument("--persona", required=True, help="who gets the task")
        p.add_argument("--brief", required=True, type=Path, metavar="FILE",
                       help="the task's brief; it is copied, so a later "
                            "change of the file changes nothing")
        p.add_argument("--title", default=None,
                       help="the task's title (default: the brief's first "
                            "heading)")
        p.add_argument("--replace", action="store_true",
                       help="write an existing schedule of this name anew")
        p.add_argument("--tigerharness", default=None, type=Path,
                       help="the tigerharness the timer runs (default: the "
                            "team's)")
    args = parser.parse_args(argv)
    team_dir = args.team_dir.resolve()
    if args.cmd in ("list", "show", "remove") and not rc._is_team_root(team_dir):
        # Else a full list would be called empty from the wrong folder.
        print(f"error: {team_dir} is not a team's folder (it has no "
              f"configs/personas.yaml): run this in the team's, or pass "
              f"--team-dir", file=sys.stderr)
        return 1
    if args.cmd == "add":
        result = add(team_dir, name=args.name, when=args.when,
                     persona=args.persona, brief=args.brief, title=args.title,
                     replace=args.replace, tigerharness_bin=args.tigerharness)
    elif args.cmd == "list":
        result = listing(team_dir)
    else:
        result = {"show": show, "remove": remove, "run": run}[args.cmd](
            team_dir, args.name)
    for line in result.messages:
        print(line, file=sys.stdout if result.ok else sys.stderr)
    return 0 if result.ok else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
