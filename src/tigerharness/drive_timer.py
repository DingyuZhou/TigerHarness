"""A drive timer per team: work the journal on a schedule (ADR 0014).

This replaces the autodrive daemon with two systemd *user* units:

- ``claude-drive-<team>.service``, a oneshot that runs one ``claude -p``
  session in the team root with the ``drive-journal`` skill;
- ``claude-drive-<team>.timer``, which starts that service two minutes
  after the timer starts, then a fixed interval (10 minutes by default)
  after each run ends.

``ExecCondition=tigerharness journal due`` gates every start. With nothing
actionable it exits 1 and systemd skips the run without marking anything
failed, so an idle queue costs a file walk and never a model session. It
exits 255 when the journal cannot be read or when a session would bill the
API; the unit then fails, and ``ExecStopPost`` runs ``drive-timer report``,
which DMs the Operator at most once a day per kind of failure. Success is
silent: the skill itself notifies on done, blocked or needs input.

Drives never overlap: a timer does not start a service that is still
running, and ``OnUnitInactiveSec`` counts from the end of the last run.
``TimeoutStartSec=4h`` caps one drive. There is no budget cap unless one is
given at install time; the Operator runs drives uncapped by design.

The patterns are :mod:`tigerharness.remote_control`'s, and so are its
helpers, called through the module so the suite's sandbox applies:
ownership by content (the service belongs to the team whose root is its
``WorkingDirectory``; the timer goes with the service of the same name),
``--force`` to repoint a same-named unit, atomic writes, and the same
escaping. ``TIGERHARNESS_DRIVE_UNIT=<service>`` is set in the service, so
every command the drive runs knows it lives inside the unit: ``remove``
and ``dismiss`` refuse there, because stopping the service would end them
halfway. ``install`` is safe there: it never stops or starts the service.

Linux only. The session needs the normal claude.ai login on this machine.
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
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Mapping

from . import remote_control as rc

log = logging.getLogger("tigerharness.drive_timer")

UNIT_PREFIX = "claude-drive-"
#: Set in the service, so it reaches the drive's session and every command
#: that session runs.
INSIDE_ENV = "TIGERHARNESS_DRIVE_UNIT"
#: Set by systemd for ``ExecStopPost=`` (systemd.exec(5)).
RESULT_ENV = "SERVICE_RESULT"
EXIT_CODE_ENV = "EXIT_CODE"
EXIT_STATUS_ENV = "EXIT_STATUS"

PROMPT = (
    "Use the drive-journal skill: claim one actionable task and work it "
    "until it is done, blocked or needs input, then stop."
)
DEFAULT_INTERVAL_MIN = 10
#: Service results that are not failures: a finished drive, and the quiet
#: skip ``journal due`` asks for with exit 1-254.
QUIET_RESULTS = frozenset({"success", "exec-condition"})
STATE_FILE = ".drive-timer.json"
NOTE_EVERY_S = 24 * 3600

_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/\[\]-]*$")
_BUDGET_RE = re.compile(r"^[0-9]+(\.[0-9]+)?$")
_EXEC_START_RE = re.compile(r"^ExecStart\s*=\s*(.*?)\s*$")
_INTERVAL_RE = re.compile(r"^OnUnitInactiveSec\s*=\s*(.*?)\s*$")
_FLAG_FIELDS = {"--model": "model", "--max-budget-usd": "max_budget_usd",
                "--max-turns": "max_turns"}

Runner = rc.Runner


# ---------------------------------------------------------------- settings


@dataclass(frozen=True)
class DriveSettings:
    """What the operator chose at install time. Validated on creation, so
    nothing that reaches a unit line can break out of it."""

    model: str | None = None
    max_budget_usd: str | None = None
    max_turns: int | None = None
    interval_min: int = DEFAULT_INTERVAL_MIN

    def __post_init__(self) -> None:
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

    def describe(self) -> str:
        return (
            f"model {self.model or 'the CLI default'}, "
            f"budget {'$' + self.max_budget_usd if self.max_budget_usd else 'uncapped'}, "
            f"turns {self.max_turns or 'uncapped'}, "
            f"every {self.interval_min} min after a run ends"
        )


def _exec_line_value(lines: list[str], pattern: re.Pattern[str]) -> str | None:
    value = None
    for line in lines:
        m = pattern.match(line.strip())
        if m:
            value = m.group(1)
    return value


def read_settings(service: Path, timer: Path) -> DriveSettings:
    """The settings an installed pair of units carries.

    Raises ValueError when a value is there but not one :class:`DriveSettings`
    accepts (a hand edit), so a reinstall never drops a cap silently.
    """
    found: dict[str, object] = {}
    start = _exec_line_value(rc._unit_lines(service), _EXEC_START_RE)
    if start:
        words = shlex.split(start.replace("$$", "$").replace("%%", "%"))
        for flag, name in _FLAG_FIELDS.items():
            if flag in words[:-1]:
                found[name] = words[words.index(flag) + 1]
    if "max_turns" in found:
        found["max_turns"] = _int(found["max_turns"], "--max-turns")
    interval = _exec_line_value(rc._unit_lines(timer), _INTERVAL_RE)
    if interval is not None:
        if not interval.endswith("min"):
            raise ValueError(f"OnUnitInactiveSec={interval} is not in minutes")
        found["interval_min"] = _int(interval.removesuffix("min"), "the interval")
    return DriveSettings(**found)  # type: ignore[arg-type]


def _int(value: object, what: str) -> int:
    try:
        return int(str(value))
    except ValueError:
        raise ValueError(f"{what} is not a whole number: {value!r}") from None


# ---------------------------------------------------------------- naming


def service_name(team_dir: Path) -> str:
    return f"{UNIT_PREFIX}{rc.unit_slug(team_dir)}.service"


def timer_name(team_dir: Path) -> str:
    return f"{UNIT_PREFIX}{rc.unit_slug(team_dir)}.timer"


def _arg(value: str) -> str:
    """One word of an ``Exec*=`` line: ``%`` and ``$`` escaped, and quoted
    when it holds a space (``_check_value`` has refused quotes)."""
    out = rc._spec(value).replace("$", "$$")
    return f'"{out}"' if " " in out else out


# ---------------------------------------------------------------- render


def render_service(
    *, team_dir: Path, claude_bin: Path, tigerharness_bin: Path,
    path_env: str, settings: DriveSettings,
) -> str:
    """The service text. Raises ValueError for a path that cannot be
    written into a unit (control characters, quotes, backslashes)."""
    slug = rc.unit_slug(team_dir)
    name = service_name(team_dir)
    th = _arg(str(tigerharness_bin))
    extra = ""
    if settings.model:
        extra += f" --model {_arg(settings.model)}"
    if settings.max_budget_usd:
        extra += f" --max-budget-usd {settings.max_budget_usd}"
    if settings.max_turns:
        extra += f" --max-turns {settings.max_turns}"
    return f"""\
[Unit]
Description=Journal drive for team {rc._spec(team_dir.name)} (one claude -p session)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
WorkingDirectory={rc._spec(str(team_dir))}
Environment="PATH={rc._spec(path_env)}"
Environment={INSIDE_ENV}={name}
Nice=10
# The hard cap on one drive. There is no budget cap unless one was given.
TimeoutStartSec=4h
# Exit 1 (nothing actionable) skips the run quietly. Exit 255 (unreadable
# journal, or the session would bill the API) fails the unit, and the
# report below sends the Operator a note.
ExecCondition={th} journal --journal-dir {_arg(str(team_dir / "journal"))} due
ExecStart={_arg(str(claude_bin))} -p "{rc._spec(PROMPT).replace("$", "$$")}" --permission-mode bypassPermissions --output-format json --name drive-{slug}{extra}
ExecStopPost=-{th} drive-timer report --team-dir {_arg(str(team_dir))}
# Logs: journalctl --user -u {name.removesuffix(".service")}
StandardOutput=journal
StandardError=journal
SyslogIdentifier={name.removesuffix(".service")}
"""


def render_timer(*, team_dir: Path, settings: DriveSettings) -> str:
    return f"""\
[Unit]
Description=Start the journal drive for team {rc._spec(team_dir.name)} on a schedule

[Timer]
Unit={service_name(team_dir)}
# The first check comes soon after the timer starts (at boot, or install);
# each later one comes a fixed time after the last run ended, so drives
# never overlap.
OnActiveSec=2min
OnUnitInactiveSec={settings.interval_min}min
AccuracySec=30s
Persistent=false

[Install]
WantedBy=timers.target
"""


# ---------------------------------------------------------------- ownership


def owned_services(team_dir: Path, unit_dir: Path) -> list[Path]:
    """Every ``claude-drive-*.service`` whose WorkingDirectory is *team_dir*."""
    team = team_dir.resolve()
    return [
        p for p in sorted(unit_dir.glob(f"{UNIT_PREFIX}*.service"))
        if rc.read_working_directory(p) == team
    ]


def owned_units(team_dir: Path, unit_dir: Path | None = None) -> list[Path]:
    """The team's drive units: each owned service, preceded by its timer
    when one exists, so stopping them in order cannot start a new drive."""
    units: list[Path] = []
    for service in owned_services(team_dir, unit_dir or rc.default_unit_dir()):
        timer = service.with_suffix(".timer")
        units += [timer, service] if timer.exists() else [service]
    return units


def current_settings(team_dir: Path, unit_dir: Path | None = None) -> DriveSettings:
    """The installed settings of this team's drive units, or the defaults
    when it has none. Raises ValueError as :func:`read_settings` does."""
    team_dir = team_dir.resolve()
    service = (unit_dir or rc.default_unit_dir()) / service_name(team_dir)
    if rc.read_working_directory(service) != team_dir:
        return DriveSettings()
    return read_settings(service, service.with_suffix(".timer"))


# ---------------------------------------------------------------- install


class Result(rc.Result):
    """What a command did, for the CLI to report."""

    def fail(self, message: str) -> "Result":
        self.ok = False
        self.messages.append(message)
        log.warning("drive-timer: %s", message)
        return self


def _write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def install(
    team_dir: Path,
    *,
    settings: DriveSettings | None = None,
    claude_bin: Path | None = None,
    tigerharness_bin: Path | None = None,
    path_env: str | None = None,
    unit_dir: Path | None = None,
    runner: Runner | None = None,
    force: bool = False,
    start: bool = True,
    linger_dir: Path = Path("/var/lib/systemd/linger"),
    user: str | None = None,
) -> Result:
    """Write both units and, with *start*, enable and start the timer.

    Idempotent. It never starts or stops the service, so it is safe from
    inside a drive. *settings* None keeps the installed settings (defaults
    for a new install), and a reinstall keeps the installed PATH unless
    *path_env* is given, as :func:`remote_control.install` does. A changed
    timer is restarted only if it is running (``try-restart``), so
    ``start=False`` (``init --refresh``) never wakes a timer the Operator
    stopped.
    """
    team_dir = team_dir.resolve()
    unit_dir = unit_dir or rc.default_unit_dir()
    result = Result(ok=True)
    if not rc._is_linux():
        return result.fail(
            f"the drive timer is a pair of systemd user units (Linux); this "
            f"is {sys.platform!r}."
        )
    if runner is None:
        if not rc._have_systemctl():
            return result.fail(
                "systemctl not found: this machine has no systemd user "
                "manager to run the timer."
            )
        runner = rc._systemctl
    if not rc._is_team_root(team_dir):
        return result.fail(
            f"{team_dir} is not a team root (no configs/personas.yaml)."
        )
    claude_bin = claude_bin or rc.find_claude()
    if claude_bin is None:
        return result.fail(
            "claude not found (looked in ~/.local/bin and on PATH). "
            "Install Claude Code, or pass --claude PATH."
        )
    if tigerharness_bin is None:
        bin_dir = rc.team_bin_dir(team_dir)
        if bin_dir is None:
            return result.fail(
                f"the team's tigerharness was not found (looked in "
                f"{team_dir}/.venv/bin, {team_dir.parent}/.venv/bin and on "
                f"PATH). Pass --tigerharness PATH."
            )
        tigerharness_bin = bin_dir / "tigerharness"
    claude_bin = claude_bin.absolute()
    tigerharness_bin = tigerharness_bin.absolute()
    if not (tigerharness_bin.is_file() and os.access(tigerharness_bin, os.X_OK)):
        # The unit's gate and its failure note both run it: a wrong path
        # would fail every run with nobody told.
        return result.fail(f"{tigerharness_bin} is not an executable file.")

    service = unit_dir / service_name(team_dir)
    timer = unit_dir / timer_name(team_dir)
    result.unit_path = service
    owner = rc.read_working_directory(service) if service.exists() else team_dir
    if owner != team_dir and not force:
        return result.fail(
            f"{service.name} already drives {owner or 'an unreadable folder'}, "
            f"not {team_dir}. Two teams share a folder name; rename one, or "
            f"pass --force to repoint this unit."
        )
    others = [u.name for u in owned_services(team_dir, unit_dir) if u != service]
    if others:
        return result.fail(
            f"{team_dir} is already driven by {', '.join(others)}. Two "
            f"timers on one journal would compete; remove that unit first."
        )
    try:
        if settings is None:
            settings = current_settings(team_dir, unit_dir)
    except ValueError as exc:
        return result.fail(
            f"cannot read the installed settings of {service.name}: {exc}. "
            f"Fix the unit by hand, or remove it and install again."
        )
    try:
        if path_env is None:
            kept = rc.read_unit_path_env(service) if owner == team_dir else None
            path_env = rc.path_with_bin_dir(
                kept or rc.service_path(os.environ.get("PATH", ""), claude_bin),
                tigerharness_bin.parent,
            )
        texts = {
            service: render_service(
                team_dir=team_dir, claude_bin=claude_bin,
                tigerharness_bin=tigerharness_bin, path_env=path_env,
                settings=settings),
            timer: render_timer(team_dir=team_dir, settings=settings),
        }
        timer_existed = timer.exists()
        timer_changed = False
        for path, text in texts.items():
            previous = path.read_text(encoding="utf-8") if path.exists() else None
            if previous == text:
                continue
            unit_dir.mkdir(parents=True, exist_ok=True)
            _write(path, text)
            result.changed = True
            timer_changed |= path == timer
            result.messages.append(f"wrote {path}")
    except (OSError, ValueError) as exc:
        return result.fail(f"could not write {service.name}: {exc}")

    if (start or result.changed) and not rc._run(runner, ["daemon-reload"], result):
        return result
    if start and not rc._run(runner, ["enable", "--now", timer.name], result):
        return result
    if (timer_changed and timer_existed
            and not rc._run(runner, ["try-restart", timer.name], result)):
        return result
    if start:
        result.messages.append(
            f"{timer.name} enabled: it checks the journal 2 minutes after it "
            f"starts, then {settings.describe()}."
        )
        user = user or os.environ.get("USER") or Path.home().name
        if not (linger_dir / user).exists():
            result.messages.append(
                f"note: linger is off for {user}, so the timer runs only "
                f"while you are logged in. `sudo loginctl enable-linger "
                f"{user}` starts it at boot."
            )
    return result


def remove(
    team_dir: Path,
    *,
    unit_dir: Path | None = None,
    runner: Runner | None = None,
) -> Result:
    """Stop, disable and delete this team's drive units (by content).

    The timer goes first, so it cannot start a drive halfway through. A
    running drive is stopped; its task stays resumable. A unit that fails
    to stop keeps both files, so a later ``remove`` can still find it.
    """
    team_dir = team_dir.resolve()
    runner = runner or rc._systemctl
    result = Result(ok=True)
    services = owned_services(team_dir, unit_dir or rc.default_unit_dir())
    if not services:
        result.messages.append(f"no drive timer serves {team_dir}")
        return result
    inside = os.environ.get(INSIDE_ENV)
    if inside in {s.name for s in services}:
        return result.fail(
            f"this session runs under {inside}; stopping it would end this "
            f"command halfway. Run remove from a terminal."
        )
    for service in services:
        units = [u for u in (service.with_suffix(".timer"), service) if u.exists()]
        if not all(rc._run(runner, ["stop", u.name], result) for u in units):
            result.messages.append(f"kept {service}: a drive may still run")
            continue
        for unit in units:
            # A disable failure (never enabled) must not keep the file.
            rc._run(runner, ["disable", unit.name], result)
            unit.unlink(missing_ok=True)
            result.messages.append(f"removed {unit}")
        result.changed = True
    rc._run(runner, ["daemon-reload"], result)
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


def status(
    team_dir: Path, *, unit_dir: Path | None = None, runner: Runner | None = None,
) -> Result:
    """The timer's next run, the last drive's result, the last failure
    note, and the Slack notifier's health."""
    from .slack_bridge.notify_health import status_lines

    team_dir = team_dir.resolve()
    unit_dir = unit_dir or rc.default_unit_dir()
    runner = runner or rc._systemctl
    result = Result(ok=True)
    services = owned_services(team_dir, unit_dir)
    if not services:
        return result.fail(f"no drive timer serves {team_dir}")
    service = services[0]
    timer = service.with_suffix(".timer")
    lines = result.messages
    try:
        lines.append(f"settings:     {read_settings(service, timer).describe()}")
    except ValueError as exc:
        lines.append(f"settings:     unreadable ({exc})")
    t = _show(runner, timer.name, ["ActiveState", "NextElapseUSecRealtime",
                                   "LastTriggerUSec"], result)
    if t:
        lines.append(f"timer:        {timer.name} {t.get('ActiveState', '?')}, "
                     f"next {t.get('NextElapseUSecRealtime') or 'not scheduled'}, "
                     f"last {t.get('LastTriggerUSec') or 'never'}")
    s = _show(runner, service.name, ["ActiveState", "Result", "ExecMainStatus",
                                     "InactiveEnterTimestamp"], result)
    if s:
        lines.append(f"last drive:   {s.get('Result', '?')} "
                     f"(exit {s.get('ExecMainStatus', '?')}, ended "
                     f"{s.get('InactiveEnterTimestamp') or 'never'}), "
                     f"now {s.get('ActiveState', '?')}")
    sent = _read_state(team_dir)
    if sent:
        key, at = max(sent.items(), key=lambda kv: kv[1])
        lines.append(f"last note:    {key} at "
                     f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(at))}")
    lines += [line.strip() for line in status_lines(team_dir / "journal")]
    return result


# ---------------------------------------------------------------- report


def _state_path(team_dir: Path) -> Path:
    return team_dir / "journal" / STATE_FILE


def _read_state(team_dir: Path) -> dict[str, float]:
    """When each kind of failure was last reported (epoch seconds). A
    missing or damaged file reads as empty: the worst case is one more
    note."""
    try:
        data = json.loads(_state_path(team_dir).read_text(encoding="utf-8"))
        sent = data["sent"]
        return {str(k): float(v) for k, v in sent.items()
                if isinstance(v, (int, float))}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}


def report(
    team_dir: Path,
    *,
    env: Mapping[str, str] | None = None,
    now: float | None = None,
    notifier: Callable[[], object] | None = None,
) -> Result:
    """``ExecStopPost=``: tell the Operator when a drive did not end cleanly.

    Reads ``SERVICE_RESULT``, ``EXIT_CODE`` and ``EXIT_STATUS``, which
    systemd sets for this command. A finished drive or a quiet skip says
    nothing. Anything else sends one Slack DM through the ``notify``
    helpers, at most once a day for each (result, exit status), recorded in
    ``journal/.drive-timer.json``. A note that could not be sent is not
    recorded, so the next failure tries again.
    """
    from .billing import api_billing_sources

    env = os.environ if env is None else env
    now = time.time() if now is None else now
    team_dir = team_dir.resolve()
    result = Result(ok=True)
    kind = env.get(RESULT_ENV, "")
    if not kind:
        result.messages.append(
            f"no {RESULT_ENV}: not run by systemd, nothing to report")
        return result
    if kind in QUIET_RESULTS:
        result.messages.append(
            "no drive: nothing was due" if kind == "exec-condition"
            else "drive ended: success")
        return result
    code, exit_status = env.get(EXIT_CODE_ENV, ""), env.get(EXIT_STATUS_ENV, "")
    key = f"{kind}:{exit_status}"
    sent = _read_state(team_dir)
    if key in sent and now - sent[key] < NOTE_EVERY_S:
        result.messages.append(f"drive failed ({key}); already reported today")
        return result
    unit = env.get(INSIDE_ENV) or service_name(team_dir)
    detail = " ".join(part for part in (code, exit_status) if part)
    text = (
        f"Drive timer for team {team_dir.name}: {unit} did not end cleanly "
        f"(result {kind}{', ' + detail if detail else ''}). "
        f"Logs: `journalctl --user -u {unit.removesuffix('.service')} -n 50`."
    )
    billing = api_billing_sources(team_dir)
    if billing:
        text += (" A session here would bill the API, so `journal due` "
                 "refuses to start drives. Found: " + "; ".join(billing) + ".")
    elif exit_status == "255":
        text += (" If `journal due` refused, run `tigerharness journal due` "
                 "in the team root to see why.")
    if notifier is None:
        from .slack_bridge.notify import SlackNotifier
        notifier = SlackNotifier.try_load
    backend = notifier()
    if backend is None:
        return result.fail(f"drive failed ({key}); no Slack credentials, "
                           f"note not sent")
    if not backend.dm_text(text):  # type: ignore[attr-defined]
        return result.fail(f"drive failed ({key}); the Slack note failed")
    sent[key] = now
    try:
        _state_path(team_dir).parent.mkdir(parents=True, exist_ok=True)
        _write(_state_path(team_dir), json.dumps({"sent": sent}, indent=2) + "\n")
    except OSError as exc:
        result.messages.append(f"note sent, but not recorded: {exc}")
        return result
    result.messages.append(f"drive failed ({key}); the Operator was told")
    return result


# ---------------------------------------------------------------- CLI


def _settings_from_args(args: argparse.Namespace, team_dir: Path) -> DriveSettings:
    """The installed settings, with each flag given on the command line
    replacing its one value. To clear a value, remove and reinstall."""
    given = {
        name: value for name, value in (
            ("model", args.model), ("max_budget_usd", args.max_budget_usd),
            ("max_turns", args.max_turns), ("interval_min", args.interval),
        ) if value is not None
    }
    return replace(current_settings(team_dir), **given)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tigerharness drive-timer",
        description=(
            "Work a team's journal on a schedule: a systemd user timer that "
            "starts one `claude -p` drive whenever `journal due` finds "
            "actionable work (ADR 0014)."
        ),
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, help_text in (
        ("install", "write both units, enable and start the timer (idempotent)"),
        ("show", "print the units install would write, change nothing"),
        ("remove", "stop, disable and delete the team's drive units"),
        ("status", "the next run, the last drive's result, notify health"),
        ("report", "ExecStopPost hook: DM the Operator about a failed drive"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--team-dir", default=".", type=Path,
                       help="the team root (default: current directory)")
        if name not in ("install", "show"):
            continue
        p.add_argument("--claude", default=None, type=Path,
                       help="the claude binary (default: ~/.local/bin/claude, "
                            "else PATH)")
        p.add_argument("--tigerharness", default=None, type=Path,
                       help="the tigerharness the unit runs (default: the "
                            "team's .venv, its parent's, else PATH)")
        p.add_argument("--model", default=None,
                       help="the drive's model (default: the CLI's own)")
        p.add_argument("--max-budget-usd", default=None,
                       help="a dollar cap per drive (default: none)")
        p.add_argument("--max-turns", default=None, type=int,
                       help="a turn cap per drive (default: none)")
        p.add_argument("--interval", default=None, type=int,
                       help=f"minutes from the end of one run to the next "
                            f"check (default: {DEFAULT_INTERVAL_MIN})")
        if name == "install":
            p.add_argument("--force", action="store_true",
                           help="repoint a same-named unit that drives "
                                "another folder")
    args = parser.parse_args(argv)
    team_dir = args.team_dir.resolve()

    if args.cmd in ("install", "show"):
        try:
            settings = _settings_from_args(args, team_dir)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    if args.cmd == "show":
        claude_bin = args.claude or rc.find_claude()
        bin_dir = rc.team_bin_dir(team_dir)
        th_bin = args.tigerharness or (bin_dir / "tigerharness" if bin_dir else None)
        if claude_bin is None or th_bin is None:
            print("error: claude or tigerharness not found; pass --claude "
                  "and --tigerharness", file=sys.stderr)
            return 1
        claude_bin, th_bin = claude_bin.absolute(), th_bin.absolute()
        path_env = rc.path_with_bin_dir(
            rc.service_path(os.environ.get("PATH", ""), claude_bin), th_bin.parent)
        unit_dir = rc.default_unit_dir()
        try:
            print(f"# {unit_dir / service_name(team_dir)}")
            print(render_service(team_dir=team_dir, claude_bin=claude_bin,
                                 tigerharness_bin=th_bin, path_env=path_env,
                                 settings=settings))
            print(f"# {unit_dir / timer_name(team_dir)}")
            print(render_timer(team_dir=team_dir, settings=settings), end="")
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(f"# settings: {settings.describe()}", file=sys.stderr)
        return 0

    if args.cmd == "install":
        result = install(team_dir, settings=settings, claude_bin=args.claude,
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
