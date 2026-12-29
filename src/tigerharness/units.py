"""Every systemd user unit that works in a team's folder, in one view.

A team collects timers: tigerharness's own (the drive timer, the Remote
Control server) and those the team makes itself. ``tigerharness units``
lists them all, so that none runs on unnoticed: what starts each one, when
it runs next, how its last run ended, how often it failed this week, and
whether tigerharness or the team made it. Read-only.

**Whose a unit is** is read from its file, never from its name (the rule
:mod:`tigerharness.dismiss` has kept since the 2026-06-12 cross-root
incident), and :func:`find` is the one place that decides it, for this view
and for ``dismiss`` alike. A service *works here* when

- its ``WorkingDirectory=`` is inside the team's folder, or
- it has none, one that it can do without (``-/x``) or one that holds the
  team's folder (the home folder, say), and each of its commands runs a
  program inside the team's folder, or a shell or Python script there, or
- its unit file itself is kept inside the team's folder.

Such a service cannot run once the team's folder is gone, so ``dismiss``
deletes it. Any other that names the team's folder, anywhere, may be another
folder's (a backup of the whole home folder): it is listed, and ``dismiss``
names it and leaves it. So what a command is told, its options and a shell's
``-c`` script included, never makes it the team's. A timer, watcher or socket
goes with the service it starts.

Beside the files in ``~/.config/systemd/user``, the view reads those of every
unit systemd has loaded from elsewhere, such as a timer made with
``systemd-run --user``, which is in no folder anybody looks in, and asks
systemd what a file does not spell out (``%i``).
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from . import dismiss
from . import drive_timer as dt
from . import schedule
from . import systemd as sd
from . import vendors

log = logging.getLogger("tigerharness.units")

#: Unit kinds that start a service.
TRIGGERS = (".timer", ".path", ".socket")
#: How far back the view counts failures.
FAILED_DAYS = 7
#: The id of systemd's "Failed with result ..." message, one per failed run.
_FAILED_MESSAGE = "d9b373ed55a64feb8242e02dbe79a49c"
_JOURNAL_TIMEOUT_S = 60.0

_SERVICE_LINE_RE = re.compile(r"^(?:Unit|Service)\s*=\s*(.+?)\s*$")
_WHEN_LINE_RE = re.compile(
    r"^(On\w+|Path\w+|DirectoryNotEmpty|Listen\w+)\s*=\s*(.+?)\s*$")
_ACCEPT_RE = re.compile(r"^Accept\s*=\s*(1|yes|true|on)$", re.I)
_CATCH_UP_RE = re.compile(r"^Persistent\s*=\s*(1|yes|true|on)$", re.I)
_INSTANCE_RE = re.compile(r"@.+(?=\.(?:service|timer|path|socket)$)")
_EXEC_LINE_RE = re.compile(r"^(Exec\w+)\s*=\s*(.*)$")
#: Lines that name a folder without using it.
_PROSE_LINE_RE = re.compile(r"^(?:Description|Documentation)\s*=")
#: What may be a path in a command, whatever operators are around.
_WORD_RE = re.compile(r"[^\s`;&|<>(){}=:,]+")
_ROOT = Path("/")
#: Programs that run the script they are given, and the options of theirs
#: that leave the next word the script (``-c`` makes it a command, say).
_RUNS_A_SCRIPT_RE = re.compile(r"python[\d.]*|(?:ba|da)?sh")
_PLAIN_OPTION_RE = re.compile(r"-[BEIelux]+")

#: What systemd is asked of every unit, to see which name the folder.
_NAMES_A_FOLDER = (
    "FragmentPath", "DropInPaths", "WorkingDirectory", "Environment",
    "EnvironmentFiles", "ExecCondition", "ExecStartPre", "ExecStart",
    "ExecStartPost", "ExecReload", "ExecStop", "ExecStopPost",
)

#: What the view asks systemd about each unit.
_PROPERTIES = (
    "Id", "LoadState", "ActiveState", "SubState", "Result", "ExecMainStatus",
    "ExecMainStartTimestamp", "ActiveEnterTimestamp", "InactiveEnterTimestamp",
    "LastTriggerUSec", "WantedBy", "RequiredBy", "OnFailureOf", "OnSuccessOf",
)

JournalRunner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def _journalctl(  # pragma: no cover - replaced by a fake in the suite
    args: list[str],
) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(
        ["journalctl", "--user", *args], check=False, capture_output=True,
        text=True, timeout=_JOURNAL_TIMEOUT_S)


# ---------------------------------------------------------------- whose it is


@dataclass(frozen=True)
class Unit:
    path: Path
    #: The service it is, or starts (a template for an instance).
    service: str
    #: It works in the team's folder. False: it names the folder, but may
    #: be another's.
    here: bool


@dataclass(frozen=True)
class Found:
    units: tuple[Unit, ...]
    #: Unit files that could not be read: nobody can tell whose they are.
    unreadable: tuple[Path, ...]


def files_in(unit_dir: Path) -> list[Path]:
    """The unit files in *unit_dir*: none when there is no such folder. One
    that cannot be listed raises OSError, so that nobody takes "could not
    look" for "there are none"."""
    try:
        return sorted(p for p in unit_dir.iterdir()
                      if p.suffix in (".service", *TRIGGERS))
    except FileNotFoundError:
        return []


class _Folder:
    """The team's folder, as unit files name it."""

    def __init__(self, team_dir: Path) -> None:
        self.real = team_dir.resolve()
        self.names = {str(self.real), os.path.normpath(team_dir.absolute())}
        self._mention = re.compile("|".join(
            rf"(?<!\w){re.escape(n)}(?![\w.-])" for n in self.names))

    def holds(self, path: Path) -> bool:
        """*path* is inside, by its name or where it really is."""
        return (any(Path(os.path.normpath(path)).is_relative_to(n)
                    for n in self.names)
                or dismiss._resolves_inside(path, self.real))

    def runs(self, command: str) -> bool:
        """Whether an ``Exec...=`` *command* runs a program that is inside,
        or a shell or Python a script that is (by its full path: one that
        is looked for may be found elsewhere)."""
        try:
            first, *words = map(dismiss._expand, shlex.split(command))
        except ValueError:  # an unbalanced quote
            return False
        program = first.lstrip(dismiss._EXEC_PREFIX_CHARS)
        if ";" in words or set("@|") & set(first.removesuffix(program)):
            # Two commands, one that goes by another name, or a shell's.
            return False
        what = [program]
        if _RUNS_A_SCRIPT_RE.fullmatch(Path(program).name):
            what += [w for w in words if not _PLAIN_OPTION_RE.fullmatch(w)][:1]
        return any(w.startswith("/") and self.holds(Path(w)) for w in what)

    def named_by(self, text: str, start: Path) -> bool:
        """Whether *text*, such as a command run in *start*, names the
        folder at all."""
        text = re.sub(r"\\[abfnrtv]", " ", text)  # an escaped white space
        text = dismiss._expand(re.sub(r"[\"'\\]", "", text))
        if self._mention.search(text):
            return True
        words = {w.lstrip(dismiss._EXEC_PREFIX_CHARS)
                 for w in _WORD_RE.findall(text)}
        # A shell may ``cd`` to a folder it names.
        places = {start, *(start / w for w in words if
                           dismiss._resolves_inside(self.real, start / w))}
        return any(self.holds(p / w) for p in places for w in words)

    def has(self, unit: Path) -> bool | None:
        """Whether the service *unit* works here: True, False when it only
        names the folder, None when it does neither (the module's docstring
        has the rule). Raises OSError or ValueError when a file of its
        cannot be read."""
        cwd, needed = "", False
        commands: dict[str, list[str]] = {}
        named = False
        for line in _lines(unit):
            m = _EXEC_LINE_RE.match(line)
            if m:
                # An empty one resets the list, as in systemd.
                commands[m[1]] = ([*commands.get(m[1], []), m[2]]
                                  if m[2] else [])
            elif dismiss._WORKDIR_LINE_RE.match(line):
                value = line.split("=", 1)[1].strip()
                cwd = dismiss._unit_path_value(value)
                # With a "-" it runs on without that folder.
                needed = bool(cwd) and not dismiss._unquote(
                    value).startswith("-")
            else:
                named = named or self.named_by(line, _ROOT)
        inside = dismiss._resolves_inside
        # systemd's default is the home folder. One that is not spelled out
        # (``%t/x``) is taken for "/%t/x", where nothing is.
        start = _ROOT / Path(cwd).expanduser() if cwd else Path.home()
        if (needed and inside(start, self.real)) or inside(unit, self.real):
            return True
        all_of_them = [c for each in commands.values() for c in each]
        # A folder that holds the team's says nothing about whose it is.
        if ((not needed or inside(self.real, start)) and all_of_them
                and all(self.runs(c) for c in all_of_them)):
            return True
        if (named or (cwd and self.holds(start))
                or any(self.named_by(c, start) for c in all_of_them)):
            return False
        return None


def _lines(path: Path) -> list[str]:
    """The lines of the unit file *path* that set something."""
    return [line for line in dismiss._unit_lines_with_dropins(path)
            if not _PROSE_LINE_RE.match(line)]


def _template(name: str) -> str:
    """``x@y.service`` -> ``x@.service``; any other name as it is."""
    return _INSTANCE_RE.sub("@", name)


def _service_of(trigger: Path, lines: list[str]) -> str:
    """The service that *trigger*, whose file says *lines*, starts."""
    service = f"{trigger.stem}.service"
    for line in lines:
        m = _SERVICE_LINE_RE.match(line)
        if m:
            service = dismiss._unquote(m.group(1))
        elif _ACCEPT_RE.match(line):  # a service per connection
            service = f"{trigger.stem}@.service"
    return service


def find(team_dir: Path, files: Iterable[Path],
         said: Iterable[str] = ()) -> Found:
    """Which of the unit *files* are the team's, services first. *said*:
    the files' names of services that, systemd says, name the folder."""
    folder, files, named = _Folder(team_dir), list(files), set(said)
    units: dict[str, Unit] = {}
    unreadable: list[Path] = []
    triggers: dict[Path, str] = {}
    for path in files:
        if path.suffix in TRIGGERS:
            try:
                lines = _lines(path)
                names_it = folder.holds(path) or any(
                    folder.named_by(line, _ROOT) for line in lines)
            except (OSError, ValueError):
                unreadable.append(path)
                continue
            triggers[path] = name = _service_of(path, lines)
            if names_it:
                named |= {name, _template(name)}
    for path in files:
        if path.suffix == ".service":
            try:
                here = folder.has(path)
            except (OSError, ValueError, RuntimeError):
                unreadable.append(path)
                continue
            if here is None and path.name in named:
                here = False
            if here is not None:
                units[path.name] = Unit(path, path.name, here)
    services = dict(units)
    for path, name in triggers.items():
        service = services.get(name) or services.get(_template(name))
        if service:
            units[path.name] = Unit(path, service.service, service.here)
    return Found(tuple(units.values()), tuple(unreadable))


def look(team_dir: Path, unit_dir: Path, systemd: "Systemd") -> Found:
    """Every unit of the team: those in *unit_dir*, and those systemd has
    loaded from elsewhere. Raises OSError when *unit_dir* cannot be
    listed."""
    files = files_in(unit_dir)
    loaded = systemd.loaded()
    names = {p.name for p in files}
    files += [p for p in sorted(loaded) if p.name not in names]
    folder = _Folder(team_dir)
    return find(team_dir, files, {
        path.name for path, said in loaded.items() for unit in said
        if any(folder.named_by(value, _ROOT) for value in unit.values())})


def _own_cgroup() -> str:
    """This process's control groups; "" where they cannot be read."""
    try:
        return Path("/proc/self/cgroup").read_text(encoding="utf-8")
    except OSError:
        return ""


def unit_inside(names: Iterable[str]) -> str | None:
    """The one of the units *names* that this process runs inside, if any:
    stopping it would end the process."""
    around = set(re.split(r"[/\n]", _own_cgroup()))
    around |= set(map(_template, around))
    return next((n for n in names if n in around), None)


# ------------------------------------------------------------------- the view


class Systemd:
    """What is asked of systemd and its journal, and what could not be
    found out (``problems``)."""

    def __init__(self, runner: sd.Runner | None = None,
                 journal: JournalRunner | None = None) -> None:
        self.runner = runner or sd._systemctl
        self.journal = journal or _journalctl
        self.problems: list[str] = []

    def ask(self, args: list[str], why: str, *, journal: bool = False) -> str:
        what = "journalctl" if journal else "systemctl"
        try:
            proc = (self.journal if journal else self.runner)(args)
        except (OSError, subprocess.SubprocessError) as exc:
            self.problems.append(f"{why}: {what} could not run: {exc}")
            return ""
        if proc.returncode:
            detail = (proc.stderr or "").strip()
            self.problems.append(f"{why}: {what} failed (exit "
                                 f"{proc.returncode})"
                                 + (f": {detail}" if detail else ""))
        return proc.stdout

    def loaded(self) -> dict[Path, list[dict[str, str]]]:
        """The file of every unit systemd has loaded, and what it says of
        each (a template's instances share a file). ``--all``, or it leaves
        out those not running now."""
        out = self.ask(["show", "--all", "*",
                        *(f"--property={p}" for p in _NAMES_A_FOLDER)],
                       "only the unit folder was looked in")
        files: dict[Path, list[dict[str, str]]] = {}
        for unit in _blocks(out):
            path = Path(unit.get("FragmentPath", ""))
            if path.suffix in (".service", *TRIGGERS):
                files.setdefault(path, []).append(unit)
        return files

    def show(self, names: list[str]) -> dict[str, dict[str, str]]:
        """What systemd says about each unit."""
        if not names:
            return {}
        out = self.ask(["show", *names,
                        *(f"--property={p}" for p in _PROPERTIES)],
                       "how the units are cannot be said")
        said = _blocks(out)
        if len(said) == len(names):  # an alias answers by its real name
            return dict(zip(names, said))
        found = {b["Id"]: b for b in said if "Id" in b}
        missing = [n for n in names if n not in found]
        self.problems.append(f"systemd said nothing about "
                             f"{', '.join(missing)}")
        return found

    def instances(self, templates: list[str]) -> dict[str, list[str]]:
        """Template -> the state of each of its instances."""
        found: dict[str, list[str]] = {t: [] for t in templates}
        if not templates:
            return found
        out = self.ask(["list-units", "--all", "--plain", "--no-legend",
                        "--no-pager",
                        *(t.replace("@.", "@*.") for t in templates)],
                       "how the template units are cannot be said")
        for line in out.splitlines():
            words = line.split()
            if len(words) > 2 and _template(words[0]) in found:
                found[_template(words[0])].append(words[2])
        return found

    def next_run(self, timer: str) -> str:
        result = sd.Result(ok=True)
        said = dt._next_run(self.runner, timer, result)
        self.problems += result.messages
        return said

    def failures(self) -> dict[str, list[float]]:
        """Service (a template, for its instances) -> when it failed, in
        the last :data:`FAILED_DAYS` days."""
        out = self.ask(["--since", f"-{FAILED_DAYS}d",
                        f"MESSAGE_ID={_FAILED_MESSAGE}", "--output=json",
                        "--output-fields=USER_UNIT", "--no-pager"],
                       "what failed this week cannot be said", journal=True)
        failed: dict[str, list[float]] = {}
        for line in out.splitlines():
            try:
                entry = json.loads(line)
                at = int(entry["__REALTIME_TIMESTAMP"]) / 1e6
                for name in {entry["USER_UNIT"], _template(entry["USER_UNIT"])}:
                    failed.setdefault(name, []).append(at)
            except (ValueError, KeyError, TypeError):
                continue  # a line of some other kind
        return failed


def _blocks(out: str) -> list[dict[str, str]]:
    """The units in ``systemctl show``'s output, as its properties. One
    that is there more than once (a list) keeps all its lines."""
    found: list[dict[str, str]] = []
    for block in out.strip().split("\n\n"):
        said: dict[str, str] = {}
        for line in block.splitlines():
            key, equals, value = line.partition("=")
            if equals:
                said[key] = f"{said[key]}\n{value}" if key in said else value
        if block:
            found.append(said)
    return found


@dataclass(frozen=True)
class Survey:
    team_dir: Path
    rows: list[dict]
    problems: list[str]


def survey(team_dir: Path, *, unit_dir: Path | None = None,
           runner: sd.Runner | None = None,
           journal: JournalRunner | None = None) -> Survey:
    """Every service that works in *team_dir*, or names it, with what
    starts it and how it is doing. Raises OSError when the unit folder
    cannot be listed."""
    team_dir = team_dir.resolve()
    unit_dir = unit_dir or sd.default_unit_dir()
    systemd = Systemd(runner, journal)
    found = look(team_dir, unit_dir, systemd)
    systemd.problems += [f"cannot be read, so it may be the team's: {p}"
                         for p in found.unreadable]
    services = [u for u in found.units if u.path.suffix == ".service"]
    names = sorted(u.path.name for u in found.units)
    # systemd answers nothing at all when a template is asked about.
    said = systemd.show([n for n in names if "@." not in n])
    instances = systemd.instances([n for n in names if "@." in n])
    failures = systemd.failures()
    made = _made_by(team_dir, unit_dir)
    rows = []
    for unit in sorted(services, key=lambda u: u.service):
        triggers = [_trigger(u.path, instances.get(u.path.name, [
                        said.get(u.path.name, {}).get("ActiveState", "")]),
                        systemd) for u in found.units
                    if u.service == unit.service and u is not unit]
        failed = failures.get(unit.service, [])
        ok, last = (_instances(instances[unit.service])
                    if unit.service in instances
                    else _last_run(said.get(unit.service, {})))
        rows.append({
            "name": unit.service.removesuffix(".service"),
            "file": str(unit.path),
            "here": unit.here,
            "made_by": made.get(unit.service, "the team"),
            "triggers": triggers,
            "starts": _starts(triggers, unit.service,
                              said.get(unit.service, {})),
            "ok": ok,
            "last": last,
            "failures": len(failed),
            "last_failure": time.strftime(
                "%a %Y-%m-%d %H:%M", time.localtime(max(failed)))
            if failed else "",
        })
    log.info("%d services work in %s", len(rows), team_dir)
    return Survey(team_dir, rows, systemd.problems)


def _made_by(team_dir: Path, unit_dir: Path) -> dict[str, str]:
    """Unit name -> who made it, for those the team did not."""
    made = {p.name: "an older tigerharness" for p in [
        *dismiss.memory_doctor_units_of(team_dir, unit_dir),
        *dismiss.bridge_units_of_root(team_dir, unit_dir)]}
    made.update((p.name, "tigerharness") for p in [
        *(p for server in vendors.having("phone")
          for p in server.owned(team_dir, unit_dir)),
        *dt.owned_units(team_dir, unit_dir),
        *schedule.owned_units(team_dir, unit_dir)])
    return made


def _trigger(path: Path, states: list[str], systemd: Systemd) -> dict:
    """What starts a service, when, and whether it is on (``None``: systemd
    did not say). *states*: its own state, or its instances'."""
    when, catch_up = [], ""
    for line in dismiss._unit_lines_with_dropins(path):
        m = _WHEN_LINE_RE.match(line)
        if m:
            when.append(f"{m.group(1)}={m.group(2)}")
        elif _CATCH_UP_RE.match(line):
            catch_up = "catches up a missed run at boot"
    on = "active" in states if states != [""] else None
    return {"unit": path.name, "when": ", ".join(when), "catch_up": catch_up,
            "on": on, "state": ", ".join(states) or "none running",
            "next": systemd.next_run(path.name)
            if on and path.suffix == ".timer" and "@." not in path.name
            else ""}


def _starts(triggers: list[dict], service: str, said: dict[str, str]) -> str:
    """What starts *service*, when no timer or watcher of its own does."""
    if triggers:
        return ""
    if "@." in service:
        return "by name, one per job"
    for key, text in (("WantedBy", "with {}"), ("RequiredBy", "with {}"),
                      ("OnFailureOf", "when {} fails"),
                      ("OnSuccessOf", "when {} ends well")):
        if said.get(key):
            return text.format(said[key])
    return "nothing starts it by itself"


def _instances(states: list[str]) -> tuple[bool, str]:
    """Whether a template is well, and its running instances in words."""
    running = sum(s in dt._RUNNING_STATES for s in states)
    failed = states.count("failed")
    return not failed, (f"{running} running"
                        + (f", {failed} FAILED" if failed else ""))


def _last_run(said: dict[str, str]) -> tuple[bool | None, str]:
    """Whether a service is well (None: systemd did not say), and how its
    last run ended in words."""
    load, active = said.get("LoadState"), said.get("ActiveState", "")
    if not load:
        return None, "unknown"
    if load == "not-found":
        return False, ("systemd has not read its file: `systemctl --user "
                       "daemon-reload` makes it")
    if load != "loaded":
        return False, f"cannot start: systemd calls its file {load}"
    result, ended = said.get("Result"), said.get("InactiveEnterTimestamp")
    failing = said.get("SubState", "").startswith("auto-restart")
    if active == "failed" or result not in dt.QUIET_RESULTS:
        return False, (f"FAILED ({result}, exit {said.get('ExecMainStatus')})"
                       + (f", {ended}" if ended else "")
                       + (", being tried again" if failing else ""))
    if failing:
        return True, f"ended {ended}, being started again"
    if active in dt._RUNNING_STATES:
        return True, f"running since {said.get('ExecMainStartTimestamp')}"
    if not ended:
        return True, "no run yet since the computer started"
    if result == "exec-condition":
        return True, f"nothing to do, {ended}"
    return True, f"ok, {ended}"


def render(found: Survey) -> list[str]:
    """The view, as lines of text."""
    n = len(found.rows)
    lines = [f"{n or 'No'} service{'' if n == 1 else 's'} "
             f"work{'s' if n == 1 else ''} in {found.team_dir}"
             + (":" if n else ".")]
    for row in found.rows:
        whose = (f"made by {row['made_by']}" if row["here"] else
                 "names this folder, but may be another's")
        lines += ["", f"{row['name']} ({whose})"]
        for t in row["triggers"]:
            state = ("unknown" if t["on"] is None else
                     f"next {t['next']}" if t["next"] else
                     "on" if t["on"] else
                     f"OFF ({t['state']}): it starts nothing")
            lines.append(f"  {t['unit'].rsplit('.', 1)[1] + ':':<8} "
                         + "; ".join(x for x in (t["when"], t["catch_up"],
                                                 state) if x))
        if row["starts"]:
            lines.append(f"  starts:  {row['starts']}")
        lines.append(f"  {'last:' if '@' not in row['name'] else 'now:':<8} "
                     f"{row['last']}")
        if row["failures"]:
            lines.append(
                f"  failed:  {row['failures']} "
                f"time{'' if row['failures'] == 1 else 's'} in the last "
                f"{FAILED_DAYS} days, last {row['last_failure']}")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tigerharness units",
        description=(
            "List every systemd user unit (timer, watcher, service) that "
            "works in a team's folder: what starts it, when it runs next, "
            "how its last run ended, and who made it. Changes nothing."))
    parser.add_argument("--team-dir", default=".", type=Path,
                        help="the team root (default: current directory)")
    parser.add_argument("--json", action="store_true",
                        help="print it as JSON, for a script")
    args = parser.parse_args(argv)
    team_dir = args.team_dir.resolve()
    try:
        found = survey(team_dir)
    except OSError as exc:
        print(f"error: the unit files cannot be listed: {exc}",
              file=sys.stderr)
        return 1
    if not sd._is_team_root(team_dir):
        found.problems.insert(0, f"{team_dir} is not a team's folder (it has "
                                 f"no configs/personas.yaml)")
    if args.json:
        print(json.dumps({"team_dir": str(team_dir), "units": found.rows,
                          "problems": found.problems}, indent=2))
    else:
        print("\n".join(render(found)))
    for problem in found.problems:
        print(f"warning: {problem}", file=sys.stderr)
    return 1 if found.problems else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
