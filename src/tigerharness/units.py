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
- it has none, or one that holds the team's folder (the home folder, say),
  and its ``ExecStart=`` names a path inside the team's folder and none
  elsewhere in the home folder or beside the team, or
- its unit file itself is kept inside the team's folder.

A service whose ``ExecStart=`` names the team's folder otherwise may be
another folder's (a backup of several teams): it is listed, and ``dismiss``
names it and leaves it. A timer, watcher or socket goes with the service it
starts.

The view reads the files in ``~/.config/systemd/user`` and those of every
unit systemd has loaded from elsewhere, such as a timer started with
``systemd-run --user``, which is in no folder anybody looks in.
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from . import dismiss
from . import drive_timer as dt
from . import remote_control as rc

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
_CATCH_UP_RE = re.compile(r"^Persistent\s*=\s*(1|yes|true|on)$", re.I)
_INSTANCE_RE = re.compile(r"@.+(?=\.service$)")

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
    #: The service it is, or starts.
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


def _works_in(path: Path, team: Path, home: Path) -> bool | None:
    """Whether the service *path* works in *team*: True, False when it
    only names the folder, None when it does neither (the module's
    docstring has the rule). Raises OSError or ValueError when a file of
    its cannot be read."""
    inside = dismiss._resolves_inside
    cwd = dismiss._read_working_directory_from_unit(path)
    if inside(cwd, team) or inside(path, team):
        return True
    paths = dismiss._exec_start_paths(path, cwd)
    if not any(inside(p, team) for p in paths):
        return None
    if cwd is not None and not inside(team, cwd):
        return False
    return not any(
        (inside(p, home) or inside(p, team.parent))
        and not inside(p, team) and not inside(team, p) for p in paths)


def _template(name: str) -> str:
    """``x@y.service`` -> ``x@.service``; any other name as it is."""
    return _INSTANCE_RE.sub("@", name)


def _service_of(trigger: Path) -> str:
    """The service *trigger* starts."""
    service = f"{trigger.stem}.service"
    for line in dismiss._unit_lines_with_dropins(trigger):
        m = _SERVICE_LINE_RE.match(line)
        if m:
            service = dismiss._unquote(m.group(1))
    return service


def find(team_dir: Path, files: Iterable[Path], *,
         home: Path | None = None) -> Found:
    """Which of the unit *files* are the team's, services first."""
    team, home = team_dir.resolve(), home or Path.home()
    files = list(files)
    units: dict[str, Unit] = {}
    unreadable: list[Path] = []
    for path in files:
        if path.suffix == ".service":
            try:
                here = _works_in(path, team, home)
            except (OSError, ValueError):
                unreadable.append(path)
                continue
            if here is not None:
                units[path.name] = Unit(path, path.name, here)
    services = dict(units)
    for path in files:
        if path.suffix in TRIGGERS:
            try:
                name = _service_of(path)
            except (OSError, ValueError):
                unreadable.append(path)
                continue
            service = services.get(name) or services.get(_template(name))
            if service:
                units[path.name] = Unit(path, service.service, service.here)
    return Found(tuple(units.values()), tuple(unreadable))


def _own_cgroup() -> str:
    """This process's control groups; "" where they cannot be read."""
    try:
        return Path("/proc/self/cgroup").read_text(encoding="utf-8")
    except OSError:
        return ""


def unit_inside(names: Iterable[str]) -> str | None:
    """The one of the units *names* that this process runs inside, if any:
    stopping it would end the process."""
    around = {_template(part) for part in re.split(r"[/\n]", _own_cgroup())}
    return next((n for n in names if n in around), None)


# ------------------------------------------------------------------- the view


class _Systemd:
    """What the view asks systemd and its journal, and what it could not
    find out (``problems``)."""

    def __init__(self, runner: rc.Runner, journal: JournalRunner) -> None:
        self.runner, self.journal = runner, journal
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

    def loaded_files(self) -> list[Path]:
        """The file of every unit systemd has loaded: ``--all``, or it
        leaves out those that are not running now."""
        out = self.ask(["show", "--all", "*", "--property=FragmentPath"],
                       "only the unit folder was looked in")
        return sorted({Path(line.split("=", 1)[1])
                       for line in out.splitlines()
                       if line.startswith("FragmentPath=/")})

    def show(self, names: list[str]) -> dict[str, dict[str, str]]:
        """What systemd says about each unit."""
        if not names:
            return {}
        out = self.ask(["show", *names,
                        *(f"--property={p}" for p in _PROPERTIES)],
                       "how the units are cannot be said")
        blocks = [dict(line.split("=", 1) for line in block.splitlines()
                       if "=" in line) for block in out.split("\n\n")]
        return {b["Id"]: b for b in blocks if "Id" in b}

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
        result = rc.Result(ok=True)
        said = dt._next_run(self.runner, timer, result)
        self.problems += result.messages
        return said

    def failures(self) -> dict[str, list[float]]:
        """Service (a template for its instances) -> when it failed, in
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
                failed.setdefault(_template(entry["USER_UNIT"]), []).append(at)
            except (ValueError, KeyError, TypeError):
                continue  # a line of some other kind
        return failed


@dataclass(frozen=True)
class Survey:
    team_dir: Path
    rows: list[dict]
    problems: list[str]


def survey(team_dir: Path, *, unit_dir: Path | None = None,
           runner: rc.Runner | None = None,
           journal: JournalRunner | None = None) -> Survey:
    """Every service that works in *team_dir*, or names it, with what
    starts it and how it is doing. Raises OSError when the unit folder
    cannot be listed."""
    team_dir = team_dir.resolve()
    unit_dir = unit_dir or rc.default_unit_dir()
    systemd = _Systemd(runner or rc._systemctl, journal or _journalctl)
    files = files_in(unit_dir)
    names = {p.name for p in files}
    files += [p for p in systemd.loaded_files() if p.name not in names
              and p.suffix in (".service", *TRIGGERS)]
    found = find(team_dir, files)
    systemd.problems += [f"cannot be read, so it may be the team's: {p}"
                         for p in found.unreadable]
    services = [u for u in found.units if u.path.suffix == ".service"]
    templates = [u.service for u in services if "@." in u.service]
    said = systemd.show(sorted(u.path.name for u in found.units
                               if u.path.name not in templates))
    instances = systemd.instances(templates)
    failures = systemd.failures()
    made = _made_by(team_dir, unit_dir)
    rows = []
    for unit in sorted(services, key=lambda u: u.service):
        triggers = [_trigger(u.path, said.get(u.path.name, {}), systemd)
                    for u in found.units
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
        *rc.owned_units(team_dir, unit_dir),
        *dt.owned_units(team_dir, unit_dir)])
    return made


def _trigger(path: Path, said: dict[str, str], systemd: _Systemd) -> dict:
    """What starts a service, when, and whether it is on."""
    when, catch_up = [], ""
    for line in dismiss._unit_lines_with_dropins(path):
        m = _WHEN_LINE_RE.match(line)
        if m:
            when.append(f"{m.group(1)}={m.group(2)}")
        elif _CATCH_UP_RE.match(line):
            catch_up = "catches up a missed run at boot"
    on = said.get("ActiveState") == "active"
    return {"unit": path.name, "when": ", ".join(when), "catch_up": catch_up,
            "on": on,
            "next": systemd.next_run(path.name)
            if on and path.suffix == ".timer" else ""}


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
            state = (f"next {t['next']}" if t["next"] else "on") \
                if t["on"] else "OFF: it starts nothing"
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
    if not rc._is_team_root(team_dir):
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
