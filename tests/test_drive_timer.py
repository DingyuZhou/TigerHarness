"""Tests for the per-team drive timer units (ADR 0014)."""
from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.conftest import guard_team
from tigerharness import drive_timer as dt
from tigerharness import remote_control as rc
from tigerharness import systemd as sd
from tigerharness.cli import main as cli_main
from tigerharness.vendors.claude import command

# Captured at import, before the autouse sandbox replaces them.
_REAL_PROBE = dt._probe
_REAL_GUARD_CHECK = command.guard_lacks


def _team(tmp_path: Path, name: str = "Shohoku") -> Path:
    team = tmp_path / name
    (team / "configs").mkdir(parents=True)
    (team / "configs" / "personas.yaml").write_text("personas: []\n")
    return team


def _exe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return path


def _claude(tmp_path: Path) -> Path:
    return _exe(tmp_path / "bin" / "claude")


def _th(tmp_path: Path) -> Path:
    return _exe(tmp_path / "venv" / "bin" / "tigerharness")


class Recorder:
    """A systemctl runner that records argv, fails on chosen verbs, and
    answers ``show`` with canned output per unit and ``list-timers`` with
    *timers*."""

    def __init__(self, fail: dict[str, tuple[int, str, str]] | None = None,
                 show: dict[str, str] | None = None, timers: str = ""):
        self.calls: list[list[str]] = []
        self.fail = fail or {}
        self.show = show or {}
        self.timers = timers

    def __call__(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(args))
        code, out, err = self.fail.get(args[0], (0, "", ""))
        if args[0] == "show" and not code:
            out = self.show.get(args[1], "")
        if args[0] == "list-timers" and not code:
            out = self.timers
        return subprocess.CompletedProcess(args, code, out, err)


class Probe:
    """A preflight runner: records argv, answers each with *code*."""

    def __init__(self, code: int = 0, err: str = "", raises: Exception | None = None):
        self.calls: list[list[str]] = []
        self.code, self.err, self.raises = code, err, raises

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        if self.raises:
            raise self.raises
        return subprocess.CompletedProcess(argv, self.code, "", self.err)


@pytest.fixture
def linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sd, "_is_linux", lambda: True)


def _install(tmp_path: Path, team: Path, run: Recorder | None = None,
             **kw) -> dt.Result:
    kw.setdefault("program", _claude(tmp_path))
    kw.setdefault("tigerharness_bin", _th(tmp_path))
    kw.setdefault("path_env", "/p")
    kw.setdefault("unit_dir", tmp_path / "units")
    kw.setdefault("linger_dir", tmp_path)
    kw.setdefault("user", "x")
    return dt.install(team, runner=run or Recorder(), **kw)


SERVICE = "claude-drive-shohoku.service"
TIMER = "claude-drive-shohoku.timer"
WATCHER = "claude-drive-shohoku.path"
TEMPLATE = "claude-drive-shohoku@.service"


def _write_units(service: Path, *, team_dir: Path, program: Path,
                 tigerharness_bin: Path, path_env: str = "/p",
                 settings: dt.DriveSettings | None = None) -> Path:
    """Write the dispatcher *service* and its drive template beside it, as
    install does; return the template."""
    settings = settings or dt.DriveSettings()
    service.write_text(dt.render_service(
        team_dir=team_dir, tigerharness_bin=tigerharness_bin, path_env=path_env,
        drives=settings.drives))
    template = dt.template_path(service)
    template.write_text(dt.render_drive(
        team_dir=team_dir, program=program,
        tigerharness_bin=tigerharness_bin, path_env=path_env, settings=settings))
    return template

#: The timer as tigerharness rendered it before the watcher (a 0.7 checkout
#: of 2026-12-09, never on PyPI): the live Shohoku unit's bytes, team path
#: aside.
TIMER_BEFORE_WATCHER = dt._stamped("""\
[Unit]
Description=Start the journal drive for team Shohoku on a schedule

[Timer]
Unit=claude-drive-shohoku.service
# The first check comes soon after the timer starts (at boot, or install);
# each later one comes a fixed time after the last run ended, so drives
# never overlap.
OnActiveSec=2min
OnUnitInactiveSec=10min
AccuracySec=30s
Persistent=false

[Install]
WantedBy=timers.target
""")


# ---------------------------------------------------------------- settings


@pytest.mark.parametrize("kw, match", [
    ({"model": "opus with spaces"}, "not a model name"),
    ({"model": '"x'}, "not a model name"),
    ({"max_budget_usd": "five"}, "positive number"),
    ({"max_budget_usd": "0"}, "positive number"),
    ({"max_budget_usd": "-1"}, "positive number"),
    ({"max_turns": 0}, "1 or more"),
    ({"interval_min": 0}, "1 minute or more"),
    ({"drives": "on"}, "--drives must be backup or off"),
])
def test_settings_refuse_bad_values(kw: dict, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        dt.DriveSettings(**kw)


def test_settings_describe() -> None:
    assert dt.DriveSettings().describe() == (
        "model the CLI default, budget uncapped, turns uncapped, "
        "every 10 min after a check ends, drives only while no worker is "
        "open")
    s = dt.DriveSettings(model="opus[1m]", max_budget_usd="2.5", max_turns=40,
                         interval_min=30)
    assert s.describe() == ("model opus[1m], budget $2.5, turns 40, "
                            "every 30 min after a check ends, drives only "
                            "while no worker is open")
    assert dt.DriveSettings(drives="off").describe().endswith(
        "drives off (workers do the work)")


def test_read_settings_round_trip(tmp_path: Path) -> None:
    s = dt.DriveSettings(model="claude-opus-5-5", max_budget_usd="5",
                         max_turns=200, interval_min=15)
    service, timer = tmp_path / "a.service", tmp_path / "a.timer"
    _write_units(service, team_dir=tmp_path / "My 100% Team",
                 program=Path("/c$/claude"),
                 tigerharness_bin=Path("/t/tigerharness"), settings=s)
    timer.write_text(dt.render_timer(team_dir=tmp_path, settings=s))
    assert dt.read_settings(service, timer) == s
    assert dt.dispatches(service) and dt.runs_in_slot(service)


def test_read_settings_round_trip_with_drives_off(tmp_path: Path) -> None:
    s = dt.DriveSettings(drives=dt.OFF)
    service, timer = tmp_path / "a.service", tmp_path / "a.timer"
    _write_units(service, team_dir=tmp_path / "t", program=Path("/c"),
                 tigerharness_bin=Path("/t"), settings=s)
    assert dt.read_settings(service, timer) == s
    words = dt._exec_words(service, "ExecStart")
    assert words[2].endswith(" --drives off") and dt.dispatches(service)
    _write_units(service, team_dir=tmp_path / "t", program=Path("/c"),
                 tigerharness_bin=Path("/t"))
    assert dt.read_settings(service, timer).drives == dt.BACKUP
    # As the backup, the check runs the command it ran before workers.
    assert dt._exec_words(service, "ExecStart")[2] == (
        'exec "$1" drive-timer dispatch --team-dir "$2"')


def test_read_settings_of_nothing_is_the_default(tmp_path: Path) -> None:
    assert dt.read_settings(tmp_path / "a.service", tmp_path / "a.timer") == (
        dt.DriveSettings())


def test_read_settings_round_trip_with_an_apostrophe(tmp_path: Path) -> None:
    team = tmp_path / "O'Neil $x"
    s = dt.DriveSettings(model="opus[1m]", max_turns=3)
    service, timer = tmp_path / "a.service", tmp_path / "a.timer"
    claude, th = tmp_path / "b$n" / "claude", team / ".venv" / "bin" / "tigerharness"
    _write_units(service, team_dir=team, program=claude, tigerharness_bin=th,
                 settings=s)
    timer.write_text(dt.render_timer(team_dir=team, settings=s))
    assert dt.read_settings(service, timer) == s
    assert dt.read_installed_bins(service) == (claude, th)


def test_read_settings_ignores_a_flag_with_no_value(tmp_path: Path) -> None:
    service = tmp_path / "a.service"
    service.write_text("ExecStart=/c -p x --model\n")
    assert dt.read_settings(service, tmp_path / "t") == dt.DriveSettings()


def test_read_settings_reads_flag_equals_value(tmp_path: Path) -> None:
    service = tmp_path / "a.service"
    service.write_text('ExecStart=/c -p "x y" --model=opus --max-turns=3 '
                       '--max-budget-usd 2 --name=drive-a --model=\n')
    assert dt.read_settings(service, tmp_path / "t") == dt.DriveSettings(
        model="opus", max_turns=3, max_budget_usd="2")


def test_read_settings_refuses_words_it_does_not_write(tmp_path: Path) -> None:
    service = tmp_path / "a.service"
    service.write_text("ExecStart=/c -p x --verbose --max-turns 4 "
                       "--add-dir=/srv 'stray word'\n")
    with pytest.raises(dt.HandEdited) as exc:
        dt.read_settings(service, tmp_path / "t")
    assert exc.value.words == ["--verbose", "--add-dir=/srv", "stray word"]
    assert "--verbose --add-dir=/srv 'stray word', which the drive timer" in str(exc.value)
    assert dt.read_settings(service, tmp_path / "t", allow_unknown=True) == (
        dt.DriveSettings(max_turns=4))


@pytest.mark.parametrize("body, bins", [
    ("", (None, None)),
    ("ExecStart=claude -p x\nExecCondition=/bin/sh -c 'x' drive-gate th /j\n",
     (None, None)),
    ("ExecStart=-/c/claude\nExecCondition=/bin/sh -c 'x' other /t/th /j\n",
     (Path("/c/claude"), None)),
    ("ExecCondition=/bin/sh -c 'x' drive-gate\n", (None, None)),
    ("ExecCondition=/bin/sh -c 'x' drive-gate /t/t$$h /j\n", (None, Path("/t/t$h"))),
])
def test_read_installed_bins(tmp_path: Path, body: str, bins: tuple) -> None:
    service = tmp_path / "a.service"
    service.write_text(body)
    assert dt.read_installed_bins(service) == bins


@pytest.mark.parametrize("service_body, timer_body, match", [
    ("ExecStart=/c --max-turns many\n", "", "not a whole number"),
    ("", "OnUnitInactiveSec=1h\n", "not in minutes"),
    ("", "OnUnitInactiveSec=xmin\n", "not a whole number"),
    ("ExecStart=/c --model 'a b'\n", "", "not a model name"),
    ("ExecStart=/c --model 'a\n", "", "does not parse"),
])
def test_read_settings_refuses_hand_edits(tmp_path: Path, service_body: str,
                                          timer_body: str, match: str) -> None:
    service, timer = tmp_path / "a.service", tmp_path / "a.timer"
    service.write_text(service_body)
    timer.write_text(timer_body)
    with pytest.raises(ValueError, match=match):
        dt.read_settings(service, timer)


# ---------------------------------------------------------------- render


def test_names() -> None:
    assert dt.service_name(Path("/t/Sai Team")) == "claude-drive-sai-team.service"
    assert dt.timer_name(Path("/t/Sai Team")) == "claude-drive-sai-team.timer"
    assert dt.path_name(Path("/t/Sai Team")) == "claude-drive-sai-team.path"
    assert dt.watched_dir(Path("/t/Sai Team")) == Path("/t/Sai Team/journal/active")


def test_render_service_contents(tmp_path: Path) -> None:
    """The dispatcher: the gate, then `drive-timer dispatch`, a short
    oneshot; no claude and no drive slot of its own."""
    team = tmp_path / "Shohoku"
    text = dt.render_service(team_dir=team,
                             tigerharness_bin=Path("/v/bin/tigerharness"),
                             path_env="/c:/usr/bin:/v/bin")
    lines = text.splitlines()
    assert "Type=oneshot" in lines
    # No start limit: with systemd's default, five quick gate skips in ten
    # seconds fail the unit and stop the watcher for good.
    assert lines.index("StartLimitIntervalSec=0") < lines.index("[Service]")
    assert f"WorkingDirectory={team}" in lines
    assert 'Environment="PATH=/c:/usr/bin:/v/bin"' in lines
    # A drive's cap, not a check's: an upgrade's daemon-reload applies it
    # to a drive still running in this unit from before parallel drives.
    assert "Nice=10" in lines and "TimeoutStartSec=4h" in lines
    assert ("ExecCondition=/bin/sh -c '\"$$1\" journal --journal-dir \"$$2\" "
            "due; c=$$?; [ \"$$c\" -eq 0 ] && exit 0; [ \"$$c\" -eq 10 ] && "
            "exit 1; exit 255' drive-gate /v/bin/tigerharness "
            f"{team}/journal") in lines
    assert ("ExecStart=/bin/sh -c 'exec \"$$1\" drive-timer dispatch "
            f"--team-dir \"$$2\"' drive-dispatch /v/bin/tigerharness {team}"
            ) in lines
    assert ("ExecStopPost=-/bin/sh -c '\"$$1\" drive-timer report --team-dir "
            f"\"$$2\"' drive-report /v/bin/tigerharness {team}") in lines
    assert "StandardOutput=journal" in lines and "StandardError=journal" in lines
    assert "SyslogIdentifier=claude-drive-shohoku" in lines
    assert "claude" not in text.replace("claude-drive-", "")
    assert "TIGERHARNESS_DRIVE_UNIT" not in text and "SuccessExitStatus" not in text
    assert "[Install]" not in text


def test_render_drive_contents(tmp_path: Path) -> None:
    """The drive template: one claude -p per task instance, through the
    slot wrapper, named and prompted with its task (%i)."""
    team = tmp_path / "Shohoku"
    text = dt.render_drive(
        team_dir=team, program=Path("/c/claude"),
        tigerharness_bin=Path("/v/bin/tigerharness"), path_env="/c:/usr/bin:/v/bin",
        settings=dt.DriveSettings())
    lines = text.splitlines()
    assert "Type=exec" in lines and "RuntimeMaxSec=4h" in lines
    assert "TimeoutStartSec=4h" not in text and "ExecCondition" not in text
    assert lines.index("StartLimitIntervalSec=0") < lines.index("[Service]")
    assert f"WorkingDirectory={team}" in lines
    assert 'Environment="PATH=/c:/usr/bin:/v/bin"' in lines
    assert "Environment=TIGERHARNESS_DRIVE_UNIT=%n" in lines
    assert "Nice=10" in lines
    assert ("ExecStart=/bin/sh -c 't=$$1 d=$$2; shift 2; exec \"$$t\" "
            "drive-timer run --team-dir \"$$d\" -- \"$$@\"' drive-run "
            f"/v/bin/tigerharness {team} "
            '/c/claude -p "Use the drive-journal skill to work task %i: claim '
            'that task and work it until it is done, blocked or needs input, '
            'then stop." --permission-mode bypassPermissions '
            '--output-format json --name drive-shohoku-%i') in lines
    # A drive that lost the last slot after the check is a quiet skip.
    assert lines.index("SuccessExitStatus=75") > lines.index(
        next(x for x in lines if x.startswith("ExecStart=")))
    assert ("ExecStopPost=-/bin/sh -c '\"$$1\" drive-timer report --team-dir "
            f"\"$$2\"' drive-report /v/bin/tigerharness {team}") in lines
    assert "SyslogIdentifier=%N" in lines
    assert "--max-budget-usd" not in text and "--max-turns" not in text
    assert "--model" not in text and "[Install]" not in text


def test_the_drive_prompt_names_the_instance_only_where_meant(tmp_path: Path) -> None:
    """%i is written raw in exactly the prompt, the session name and the
    description; every other % in the text is escaped."""
    text = dt.render_drive(
        team_dir=tmp_path / "A 50% team", program=Path("/c%d/claude"),
        tigerharness_bin=Path("/t"), path_env="/p", settings=dt.DriveSettings())
    body = text.split("\n", 1)[1]
    raw = [m for m in __import__("re").findall(r"(?<!%)%[a-zA-Z]", body.replace("%%", ""))]
    assert sorted(raw) == ["%N", "%i", "%i", "%i", "%n"]
    assert dt._TASK_MARK not in text


def test_render_service_optional_flags(tmp_path: Path) -> None:
    text = dt.render_drive(
        team_dir=tmp_path, program=Path("/c"), tigerharness_bin=Path("/t"),
        path_env="/p", settings=dt.DriveSettings(
            model="opus", max_budget_usd="3", max_turns=9))
    assert "--name drive-" in text
    assert text.count(" --model opus --max-budget-usd 3 --max-turns 9\n") == 1


def test_render_service_escapes_and_quotes(tmp_path: Path) -> None:
    team = tmp_path / "My 50% $Team"
    service = dt.render_service(team_dir=team,
                                tigerharness_bin=Path("/v$/tigerharness"),
                                path_env="/p%x")
    drive = dt.render_drive(
        team_dir=team, program=Path("/a b/claude"),
        tigerharness_bin=Path("/v$/tigerharness"), path_env="/p%x",
        settings=dt.DriveSettings())
    esc = str(team).replace("%", "%%")
    exec_team = esc.replace("$", "$$")
    for text in (service, drive):
        assert f"WorkingDirectory={esc}\n" in text
        assert 'Environment="PATH=/p%%x"' in text
        assert f'drive-report "/v$$/tigerharness" "{exec_team}"\n' in text
    assert (f'drive-gate "/v$$/tigerharness" "{exec_team}/journal"\n') in service
    assert (f'drive-dispatch "/v$$/tigerharness" "{exec_team}"\n') in service
    assert (f'drive-run "/v$$/tigerharness" "{exec_team}" "/a b/claude" -p '
            f'"Use the') in drive


def test_render_service_takes_a_claude_path_with_a_quote(tmp_path: Path) -> None:
    """claude is an argument of the run wrapper now, not the executable,
    where systemd refuses a quote; read back, it is the same path."""
    team = _team(tmp_path)
    service = tmp_path / dt.service_name(team)
    template = _write_units(service, team_dir=team, program=Path("/o'neil/claude"),
                            tigerharness_bin=Path("/t"))
    assert '"/o\'neil/claude" -p ' in template.read_text()
    assert dt.read_installed_bins(service) == (Path("/o'neil/claude"), Path("/t"))


def test_the_report_runs_through_sh_with_systemds_variables(tmp_path: Path) -> None:
    team = tmp_path / "O'Neil 50% $HOME"
    th = team / ".venv" / "bin" / "tigerharness"
    log = tmp_path / "args"
    _exe(th).write_text(f'#!/bin/sh\nprintf "%s|" "$@" "$SERVICE_RESULT" > "{log}"\n'
                        "exit 7\n")
    service = dt.render_service(team_dir=team, tigerharness_bin=th, path_env="/p")
    drive = dt.render_drive(team_dir=team, program=Path("/c"),
                            tigerharness_bin=th, path_env="/p",
                            settings=dt.DriveSettings())
    for text in (service, drive):
        line = next(x for x in text.splitlines() if x.startswith("ExecStopPost=-"))
        words = _systemd_words(line.removeprefix("ExecStopPost=-"))
        log.unlink(missing_ok=True)
        proc = subprocess.run(words, capture_output=True, text=True, timeout=30,
                              env={"SERVICE_RESULT": "timeout"})
        assert proc.returncode == 7  # the unit's "-" prefix ignores it
        assert log.read_text() == f"drive-timer|report|--team-dir|{team}|timeout|"


def test_the_dispatch_runs_through_sh(tmp_path: Path) -> None:
    team = tmp_path / "O'Neil 50% $HOME; x"
    th = team / ".venv" / "bin" / "tigerharness"
    log = tmp_path / "args"
    _exe(th).write_text(f'#!/bin/sh\nprintf "%s|" "$@" > "{log}"\nexit 3\n')
    text = dt.render_service(team_dir=team, tigerharness_bin=th, path_env="/p")
    line = next(x for x in text.splitlines() if x.startswith("ExecStart="))
    proc = subprocess.run(_systemd_words(line.removeprefix("ExecStart=")),
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 3  # exec: the dispatch's own exit
    assert log.read_text() == f"drive-timer|dispatch|--team-dir|{team}|"


def _systemd_words(line: str) -> list[str]:
    """An ``Exec*=`` value split as systemd does: unquote, specifiers,
    then ``$$`` (written here independently of ``drive_timer``)."""
    import shlex
    return [w.replace("$$", "$") for w in shlex.split(line.replace("%%", "%"))]


@pytest.mark.parametrize("due_exit, gate_exit", [
    (0, 0), (10, 1), (1, 255), (2, 255), (254, 255), (255, 255), (None, 255),
])
def test_the_gate_skips_only_on_ten(tmp_path: Path, due_exit: int | None,
                                    gate_exit: int) -> None:
    """The rendered ExecCondition, run through /bin/sh with a fake
    tigerharness in a folder no shell or systemd quoting likes. None: the
    binary is missing."""
    team = tmp_path / "O'Neil 50% $HOME; x"
    th = team / ".venv" / "bin" / "tigerharness"
    log = tmp_path / "args"
    if due_exit is not None:
        _exe(th).write_text(f'#!/bin/sh\nprintf "%s|" "$@" > "{log}"\n'
                            f"exit {due_exit}\n")
    text = dt.render_service(team_dir=team, tigerharness_bin=th, path_env="/p")
    line = next(x for x in text.splitlines() if x.startswith("ExecCondition="))
    words = _systemd_words(line.removeprefix("ExecCondition="))
    assert words[:2] == ["/bin/sh", "-c"]
    proc = subprocess.run(words, capture_output=True, text=True, timeout=30)
    assert proc.returncode == gate_exit
    if due_exit is not None:
        assert log.read_text() == f"journal|--journal-dir|{team}/journal|due|"


def test_the_gate_uses_due_exit_codes() -> None:
    from tigerharness.journal import due
    cmd = dt.gate_command(Path("/t"), Path("/j"))
    assert f'-eq {due.DUE_NO} ] && exit 1' in cmd.replace("$$", "$")


@pytest.mark.parametrize("bad", ['/a"b', "/a\\b", "/a\nExecStartPre=/bin/evil"])
def test_render_service_rejects_breakout(bad: str) -> None:
    with pytest.raises(ValueError, match="cannot put"):
        dt.render_service(team_dir=Path(bad), tigerharness_bin=Path("/t"),
                          path_env="/p")
    with pytest.raises(ValueError, match="cannot put"):
        dt.render_drive(team_dir=Path(bad), program=Path("/c"),
                        tigerharness_bin=Path("/t"), path_env="/p",
                        settings=dt.DriveSettings())


def test_render_timer() -> None:
    text = dt.render_timer(team_dir=Path("/t/Shohoku"),
                           settings=dt.DriveSettings(interval_min=25))
    lines = text.splitlines()
    for line in (f"Unit={SERVICE}", "OnActiveSec=2min", "OnUnitInactiveSec=25min",
                 "AccuracySec=30s", "Persistent=false", "WantedBy=timers.target"):
        assert line in lines
    # Starting the timer starts the watcher.
    assert lines.index(f"Wants={WATCHER}") < lines.index("[Timer]")


def test_render_path() -> None:
    text = dt.render_path(team_dir=Path("/t/Shohoku"))
    lines = text.splitlines()
    assert dt.stamp_matches(text)
    assert lines.index(f"PartOf={TIMER}") < lines.index("[Path]")
    for line in (f"Unit={SERVICE}", "PathChanged=/t/Shohoku/journal/active"):
        assert lines.index(line) > lines.index("[Path]")
    # The watcher creates nothing: MakeDirectory= rebuilt a team folder that
    # was moved or deleted, and a start condition on the team left the
    # watcher off after the folder came back. systemd watches a missing
    # folder through its parents instead, and counts its appearing as a
    # change.
    assert not [s for s in lines if s.startswith(("MakeDirectory", "Condition"))]
    # No [Install]: the timer's Wants= starts it, so nothing enables it.
    assert "[Install]" not in text and "WantedBy" not in text


def test_render_path_escapes_specifiers() -> None:
    text = dt.render_path(team_dir=Path("/t/My 50% Team"))
    assert "PathChanged=/t/My 50%% Team/journal/active\n" in text
    assert "for team My 50%% Team as soon" in text
    with pytest.raises(ValueError):
        dt.render_path(team_dir=Path('/t/Bad"Name'))


# ---------------------------------------------------------------- ownership


def test_owned_by_content_triggers_first(tmp_path: Path) -> None:
    team, other = _team(tmp_path), _team(tmp_path, "Other")
    units = tmp_path / "units"
    units.mkdir()
    (units / SERVICE).write_text(f"WorkingDirectory={team}\n")
    (units / TIMER).write_text("[Timer]\n")
    (units / WATCHER).write_text("[Path]\n")
    (units / "claude-drive-renamed.service").write_text(f"WorkingDirectory={team}\n")
    (units / "claude-drive-other.service").write_text(f"WorkingDirectory={other}\n")
    (units / "claude-drive-other.timer").write_text("[Timer]\n")
    (units / "claude-rc-shohoku.service").write_text(f"WorkingDirectory={team}\n")
    assert [p.name for p in dt.owned_services(team, units)] == [
        "claude-drive-renamed.service", SERVICE]
    assert [p.name for p in dt.owned_units(team, units)] == [
        "claude-drive-renamed.service", WATCHER, TIMER, SERVICE]


def test_current_settings(tmp_path: Path) -> None:
    team, units = _team(tmp_path), tmp_path / "units"
    assert dt.current_settings(team, units) == dt.DriveSettings()
    units.mkdir()
    (units / SERVICE).write_text("WorkingDirectory=/elsewhere\nExecStart=/c --max-turns 3\n")
    assert dt.current_settings(team, units) == dt.DriveSettings()
    (units / SERVICE).write_text(f"WorkingDirectory={team}\nExecStart=/c --max-turns 3\n")
    assert dt.current_settings(team, units) == dt.DriveSettings(max_turns=3)


# ---------------------------------------------------------------- install


def test_install_fresh(tmp_path: Path, linux: None) -> None:
    team, run = _team(tmp_path), Recorder()
    (tmp_path / "x").write_text("")  # linger on for user x
    res = _install(tmp_path, team, run)
    assert res.ok and res.changed and res.unit_path == tmp_path / "units" / SERVICE
    assert (tmp_path / "units" / SERVICE).exists()
    assert (tmp_path / "units" / TIMER).exists()
    assert (tmp_path / "units" / WATCHER).exists()
    assert (tmp_path / "units" / TEMPLATE).exists()
    assert not list((tmp_path / "units").glob("*.tmp"))
    assert not list((tmp_path / "units").glob(".*"))
    assert run.calls == [["daemon-reload"], ["enable", "--now", TIMER],
                         ["start", WATCHER]]
    # It creates no journal: the first `journal new` does, and the watcher
    # sees that first task land (systemd watches a missing folder through
    # its parents and fires when it appears).
    assert not (team / "journal").exists()
    assert res.messages[-1] == (
        f"{TIMER} enabled: it checks the journal 2 minutes after it starts "
        f"and 10 min after each check ends, and {WATCHER} starts a check as "
        f"soon as a task lands in {team.resolve()}/journal/active. Each check "
        f"starts a drive ({TEMPLATE}) for each task due, as many at once as "
        f"`tigerharness journal parallel` says. Each drive: model the CLI "
        f"default, budget uncapped, turns uncapped.")
    assert not any("linger" in m for m in res.messages)


def test_install_unchanged_and_linger_note(tmp_path: Path, linux: None) -> None:
    team = _team(tmp_path)
    _install(tmp_path, team, user="nobody")
    run = Recorder()
    res = _install(tmp_path, team, run, user="nobody")
    assert res.ok and not res.changed
    assert not any(m.startswith("wrote") for m in res.messages)
    assert run.calls == [["daemon-reload"], ["enable", "--now", TIMER],
                         ["start", WATCHER]]
    assert any("linger is off for nobody" in m for m in res.messages)


def test_install_keeps_settings_and_path(tmp_path: Path, linux: None) -> None:
    team = _team(tmp_path)
    s = dt.DriveSettings(model="opus", max_turns=7, interval_min=20)
    kept = f"/kept:{_th(tmp_path).parent}"
    _install(tmp_path, team, settings=s, path_env=kept)
    res = _install(tmp_path, team, path_env=None)
    assert not res.changed
    assert dt.current_settings(team, tmp_path / "units") == s
    assert f'PATH={kept}"' in (tmp_path / "units" / SERVICE).read_text()


def test_reinstall_reads_the_binaries_back(
    tmp_path: Path, linux: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reinstall (or init --refresh) from another shell keeps the claude
    and tigerharness the Operator installed with."""
    team = _team(tmp_path)
    claude, th = _claude(tmp_path), _th(tmp_path)
    assert _install(tmp_path, team, program=claude, tigerharness_bin=th).ok
    _exe(team / ".venv" / "bin" / "tigerharness")
    monkeypatch.setattr(rc, "find_claude", lambda: _exe(tmp_path / "other" / "claude"))
    probe = Probe()
    res = _install(tmp_path, team, program=None, tigerharness_bin=None,
                   probe=probe)
    assert res.ok and not res.changed
    assert dt.read_installed_bins(tmp_path / "units" / SERVICE) == (claude, th)
    assert probe.calls[0][0] == str(th)
    # Named explicitly, a path wins.
    other = _exe(tmp_path / "v2" / "bin" / "tigerharness")
    res = _install(tmp_path, team, program=None, tigerharness_bin=other,
                   path_env="/p")
    assert res.changed
    assert dt.read_installed_bins(tmp_path / "units" / SERVICE) == (claude, other)


def test_reinstall_refuses_when_the_installed_claude_is_gone(
    tmp_path: Path, linux: None,
) -> None:
    team = _team(tmp_path)
    claude = _exe(tmp_path / "old" / "claude")
    _install(tmp_path, team, program=claude)
    claude.unlink()
    res = _install(tmp_path, team, program=None)
    assert not res.ok and "is not an executable file any more" in res.messages[0]
    assert "--claude PATH" in res.messages[0]


def test_preflight_runs_the_units_commands(tmp_path: Path, linux: None) -> None:
    probe, th = Probe(), _th(tmp_path)
    assert _install(tmp_path, _team(tmp_path), probe=probe, tigerharness_bin=th).ok
    assert probe.calls == [[str(th), "journal", "due", "--help"],
                           [str(th), "drive-timer", "run", "--help"],
                           [str(th), "drive-timer", "dispatch", "--help"],
                           [str(th), "drive-timer", "report", "--help"]]


@pytest.mark.parametrize("probe, detail", [
    (Probe(2, "usage: ...\nerror: argument cmd: invalid choice: 'due'\n"),
     "`tigerharness journal due --help` failed (exit 2): error: argument cmd: "
     "invalid choice: 'due'"),
    (Probe(1), "`tigerharness journal due --help` failed (exit 1)."),
    (Probe(raises=subprocess.TimeoutExpired("th", 60)),
     "`tigerharness journal due --help` could not run"),
])
def test_preflight_failure_writes_nothing(tmp_path: Path, linux: None,
                                          probe: Probe, detail: str) -> None:
    run = Recorder()
    res = _install(tmp_path, _team(tmp_path), run, probe=probe)
    assert not res.ok and detail in res.messages[0]
    assert "too old or broken" in res.messages[0]
    assert "Nothing was written" in res.messages[0]
    assert not (tmp_path / "units").exists() and run.calls == []


def test_real_probe_runs_the_binary(tmp_path: Path) -> None:
    script = _exe(tmp_path / "th")
    script.write_text('#!/bin/sh\necho "$*" >&2\nexit 3\n')
    proc = _REAL_PROBE([str(script), "journal", "due", "--help"])
    assert proc.returncode == 3 and proc.stderr == "journal due --help\n"


def test_reinstall_refuses_hand_added_flags_unless_forced(
    tmp_path: Path, linux: None,
) -> None:
    team = _team(tmp_path)
    _install(tmp_path, team, settings=dt.DriveSettings(max_turns=9))
    service = tmp_path / "units" / TEMPLATE  # the drive carries the flags
    service.write_text(service.read_text().replace(
        "--max-turns 9", "--max-turns 9 --verbose --debug=api"))
    edited = service.read_text()
    run = Recorder()
    res = _install(tmp_path, team, run)
    assert not res.ok and run.calls == [] and service.read_text() == edited
    assert "--verbose --debug=api" in res.messages[0]
    assert "Pass --force to drop them" in res.messages[0]
    res = _install(tmp_path, team, run, settings=dt.DriveSettings(max_turns=9))
    assert not res.ok  # explicit settings do not bypass the check
    res = _install(tmp_path, team, run, force=True)
    assert res.ok and "--verbose" not in service.read_text()
    assert dt.current_settings(team, tmp_path / "units") == dt.DriveSettings(max_turns=9)


def test_install_derives_path_with_the_tigerharness_dir_last(
    tmp_path: Path, linux: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = _team(tmp_path)
    claude, th = _claude(tmp_path), _th(tmp_path)
    monkeypatch.setenv("PATH", "/nix/store/x/bin:/opt/bin")
    res = _install(tmp_path, team, path_env=None, program=claude,
                   tigerharness_bin=th)
    assert res.ok
    assert (f'Environment="PATH={claude.parent}:/opt/bin:/usr/bin:/bin:'
            f'{th.parent}"') in (tmp_path / "units" / SERVICE).read_text()


def test_timer_change_restarts_only_a_running_timer(tmp_path: Path, linux: None) -> None:
    team = _team(tmp_path)
    _install(tmp_path, team)
    run = Recorder()
    res = _install(tmp_path, team, run, settings=dt.DriveSettings(interval_min=30))
    assert res.changed
    assert run.calls == [["daemon-reload"], ["enable", "--now", TIMER],
                         ["start", WATCHER], ["try-restart", TIMER]]
    assert res.messages[0] == f"wrote {tmp_path / 'units' / TIMER}"


def test_service_change_leaves_the_timer_alone(tmp_path: Path, linux: None) -> None:
    team = _team(tmp_path)
    _install(tmp_path, team)
    run = Recorder()
    res = _install(tmp_path, team, run, settings=dt.DriveSettings(max_turns=5))
    assert res.changed and ["try-restart", TIMER] not in run.calls


def test_refresh_mode_never_starts(tmp_path: Path, linux: None) -> None:
    team = _team(tmp_path)
    _install(tmp_path, team)
    run = Recorder()
    res = _install(tmp_path, team, run, start=False)
    assert res.ok and not res.changed and run.calls == []
    assert res.messages == []
    res = _install(tmp_path, team, run, start=False,
                   settings=dt.DriveSettings(interval_min=11))
    assert res.changed
    assert run.calls == [["daemon-reload"], ["try-restart", TIMER]]


def test_refresh_adds_the_watcher_to_a_team_installed_without_one(
    tmp_path: Path, linux: None,
) -> None:
    """A team installed before the watcher has a service and a timer. A
    refresh adds the watcher and restarts the changed timer only if it
    runs, which starts the watcher through the timer's Wants=; a stopped
    timer stays stopped, and so does the watcher."""
    team = _team(tmp_path)
    _install(tmp_path, team)
    units = tmp_path / "units"
    (units / WATCHER).unlink()
    (units / TIMER).write_text(TIMER_BEFORE_WATCHER)
    run = Recorder()
    res = _install(tmp_path, team, run, start=False, refresh=True)
    assert res.ok and res.changed
    assert res.messages == [f"wrote {units / TIMER}", f"wrote {units / WATCHER}"]
    assert f"Wants={WATCHER}" in (units / TIMER).read_text()
    assert dt.stamp_matches((units / WATCHER).read_text())
    assert run.calls == [["daemon-reload"], ["try-restart", TIMER]]


def test_a_changed_watcher_restarts_only_if_it_runs(
    tmp_path: Path, linux: None,
) -> None:
    team = _team(tmp_path)
    _install(tmp_path, team)
    watcher = tmp_path / "units" / WATCHER
    watcher.write_text(dt._stamped(
        watcher.read_text().partition("\n")[2].replace(f"PartOf={TIMER}\n", "")))
    run = Recorder()
    res = _install(tmp_path, team, run, start=False, refresh=True)
    assert res.ok and res.changed and f"PartOf={TIMER}" in watcher.read_text()
    assert run.calls == [["daemon-reload"], ["try-restart", WATCHER]]


def test_a_refresh_takes_the_new_comments_and_restarts_only_the_triggers(
    tmp_path: Path, linux: None,
) -> None:
    """The timer and the watcher as rendered before parallel drives, whose
    comments speak of drives where they now mean checks. A refresh rewrites
    the two and restarts each only if it runs; the check and the drives,
    which may be running, are not touched."""
    team = _team(tmp_path)
    _install(tmp_path, team)
    units = tmp_path / "units"
    for name, new, old in (
        (TIMER, "last check ended, so checks\n# never overlap. Drives run in "
                "units of their own and may.",
         "last run ended, so drives\n# never overlap."),
        (WATCHER, "a change made\n# in the second or so a check runs",
         "a change made while\n# a drive runs"),
    ):
        body = (units / name).read_text().partition("\n")[2]
        assert new in body
        (units / name).write_text(dt._stamped(body.replace(new, old)))
    before = {p.name: p.read_text() for p in units.iterdir()}
    run = Recorder()
    res = _install(tmp_path, team, run, start=False, refresh=True)
    assert res.ok
    assert {p.name for p in units.iterdir()
            if p.read_text() != before[p.name]} == {TIMER, WATCHER}
    assert run.calls == [["daemon-reload"], ["try-restart", WATCHER],
                         ["try-restart", TIMER]]


def test_install_from_inside_the_drive_is_allowed(
    tmp_path: Path, linux: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TIGERHARNESS_DRIVE_UNIT", SERVICE)
    run = Recorder()
    assert _install(tmp_path, _team(tmp_path), run).ok
    # It starts the watcher, never the service it runs inside.
    assert not any(c[0] in ("stop", "restart") or SERVICE in c for c in run.calls)
    assert ["start", WATCHER] in run.calls


def test_install_refuses_non_linux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sd, "_is_linux", lambda: False)
    res = dt.install(_team(tmp_path), runner=Recorder())
    assert not res.ok and "systemd user units (Linux)" in res.messages[0]


def test_install_without_systemctl(tmp_path: Path, linux: None,
                                   monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sd, "_have_systemctl", lambda: False)
    res = dt.install(_team(tmp_path))
    assert not res.ok and "systemctl not found" in res.messages[0]


def test_install_refuses_non_team_root(tmp_path: Path, linux: None) -> None:
    res = dt.install(tmp_path, runner=Recorder())
    assert not res.ok and "not a team root" in res.messages[0]


def test_install_without_claude(tmp_path: Path, linux: None,
                                monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rc, "find_claude", lambda: None)
    res = dt.install(_team(tmp_path), runner=Recorder())
    assert not res.ok and "claude not found" in res.messages[0]


def test_install_without_tigerharness(tmp_path: Path, linux: None) -> None:
    res = dt.install(_team(tmp_path), program=_claude(tmp_path), runner=Recorder())
    assert not res.ok and "tigerharness was not found" in res.messages[0]


def test_install_refuses_a_missing_tigerharness(tmp_path: Path, linux: None) -> None:
    run, probe = Recorder(), Probe()
    res = _install(tmp_path, _team(tmp_path), run, probe=probe,
                   tigerharness_bin=tmp_path / "nope" / "tigerharness")
    assert not res.ok and "not an executable file" in res.messages[0]
    assert run.calls == [] and probe.calls == []


def test_install_finds_the_team_venv(tmp_path: Path, linux: None) -> None:
    team = _team(tmp_path)
    th = _exe(tmp_path / ".venv" / "bin" / "tigerharness")  # the shared root's
    res = _install(tmp_path, team, tigerharness_bin=None, path_env=None)
    assert res.ok
    text = (tmp_path / "units" / SERVICE).read_text()
    assert f"drive-gate {th} " in text
    assert text.count(f":{th.parent}\"") == 1


def test_install_name_collision_and_force(tmp_path: Path, linux: None) -> None:
    team = _team(tmp_path / "a")
    elsewhere = _team(tmp_path / "b")
    units = tmp_path / "units"
    units.mkdir()
    (units / SERVICE).write_text(
        f"WorkingDirectory={elsewhere}\nExecStart=/c --max-turns 2\n")
    run = Recorder()
    res = _install(tmp_path, team, run)
    assert not res.ok and "already drives" in res.messages[0] and run.calls == []
    res = _install(tmp_path, team, run, force=True)
    assert res.ok and sd.read_working_directory(units / SERVICE) == team.resolve()
    # The other team's settings are not carried over.
    assert dt.current_settings(team, units) == dt.DriveSettings()


def test_install_refuses_a_second_timer_for_the_team(tmp_path: Path, linux: None) -> None:
    team, units = _team(tmp_path), tmp_path / "units"
    units.mkdir()
    (units / "claude-drive-old.service").write_text(f"WorkingDirectory={team}\n")
    res = _install(tmp_path, team)
    assert not res.ok and "already driven by claude-drive-old.service" in res.messages[0]


@pytest.mark.parametrize("force", [False, True])
def test_install_refuses_unreadable_installed_settings(
    tmp_path: Path, linux: None, force: bool,
) -> None:
    """R-10: --force does not render fresh from defaults over a unit it
    cannot read; that would drop its settings without a word."""
    team, units = _team(tmp_path), tmp_path / "units"
    units.mkdir()
    text = f"WorkingDirectory={team}\nExecStart=/c --max-turns x\n"
    (units / SERVICE).write_text(text)
    res = _install(tmp_path, team, force=force)
    assert not res.ok and "cannot read the installed settings" in res.messages[0]
    assert (f"run `tigerharness drive-timer remove --team-dir {team.resolve()}` "
            f"and install again") in res.messages[0]
    assert "--force does not reset it" in res.messages[0]
    assert (units / SERVICE).read_text() == text


# ---------------------------------------------------------------- stamps


def test_units_carry_a_render_stamp(tmp_path: Path, linux: None) -> None:
    """R-2: the first line is the sha256 of the rest."""
    import hashlib

    team = _team(tmp_path)
    assert _install(tmp_path, team).ok
    for name in (SERVICE, TIMER, WATCHER):
        text = (tmp_path / "units" / name).read_text()
        first, _, body = text.partition("\n")
        assert first == dt.STAMP_PREFIX + hashlib.sha256(body.encode()).hexdigest()
        assert dt.stamp_matches(text)
        assert not dt.stamp_matches(text.replace("[Unit]", "[Unit] "))
    assert not dt.stamp_matches("")
    assert not dt.stamp_matches(dt.STAMP_PREFIX + "abc")  # no body line
    assert not dt.stamp_matches("[Unit]\nDescription=x\n")


def test_an_unreadable_unit_counts_as_edited(tmp_path: Path) -> None:
    assert not dt._edited_by_hand(tmp_path / "missing.service")
    (tmp_path / "dir.service").mkdir()
    assert dt._edited_by_hand(tmp_path / "dir.service")
    (tmp_path / "bad.service").write_bytes(b"\xff\xfe")
    assert dt._edited_by_hand(tmp_path / "bad.service")


@pytest.mark.parametrize("change", [
    ("--permission-mode bypassPermissions", "--permission-mode acceptEdits"),
    ("--output-format json", "--output-format stream-json"),
    ("--name drive-shohoku", "--name drive-other"),
    ("Nice=10\n", "Nice=10\nCPUQuota=50%%\n"),
    ("RuntimeMaxSec=4h", "RuntimeMaxSec=8h"),
])
def test_reinstall_refuses_any_hand_edit_unless_forced(
    tmp_path: Path, linux: None, change: tuple[str, str],
) -> None:
    """R-2: a changed fixed flag or an extra line is an edit too, not only
    a flag the generator does not know (the stamp is the test)."""
    team = _team(tmp_path)
    _install(tmp_path, team)
    service = tmp_path / "units" / TEMPLATE
    edited = service.read_text().replace(*change)
    assert edited != service.read_text()
    service.write_text(edited)
    run = Recorder()
    res = _install(tmp_path, team, run)
    assert not res.ok and run.calls == [] and service.read_text() == edited
    assert (f"{TEMPLATE} was edited by hand (its render stamp does not "
            f"match)") in res.messages[0]
    assert "Pass --force to overwrite it" in res.messages[0]
    assert _install(tmp_path, team, run, force=True).ok
    assert dt.stamp_matches(service.read_text())


def test_reinstall_names_every_edited_unit(tmp_path: Path, linux: None) -> None:
    team = _team(tmp_path)
    _install(tmp_path, team)
    for name in (SERVICE, TIMER, WATCHER):
        path = tmp_path / "units" / name
        path.write_text(path.read_text() + "# mine\n")
    res = _install(tmp_path, team)
    assert f"{SERVICE}, {TIMER} and {WATCHER} were edited by hand" in res.messages[0]


def test_reinstall_refuses_an_edited_watcher_unless_forced(
    tmp_path: Path, linux: None,
) -> None:
    team = _team(tmp_path)
    _install(tmp_path, team)
    watcher = tmp_path / "units" / WATCHER
    edited = watcher.read_text().replace("journal/active", "journal")
    watcher.write_text(edited)
    run = Recorder()
    res = _install(tmp_path, team, run)
    assert not res.ok and run.calls == [] and watcher.read_text() == edited
    assert f"{WATCHER} was edited by hand" in res.messages[0]
    res = _install(tmp_path, team, run, start=False, refresh=True)
    assert res.ok and not res.changed and watcher.read_text() == edited
    assert res.messages[0].startswith(f"left {WATCHER} unchanged")
    assert _install(tmp_path, team, run, force=True).ok
    assert "journal/active\n" in watcher.read_text()


def test_refresh_leaves_edited_units_with_a_note(tmp_path: Path, linux: None) -> None:
    team = _team(tmp_path)
    _install(tmp_path, team)
    for name in (SERVICE, TIMER):
        path = tmp_path / "units" / name
        path.write_text(path.read_text() + "# mine\n")
    run = Recorder()
    res = _install(tmp_path, team, run, start=False, refresh=True)
    assert res.ok and not res.changed and run.calls == []
    assert res.messages == [
        f"left {SERVICE} and {TIMER} unchanged: edited by hand (or written "
        f"before tigerharness stamped its units), so a refresh does not "
        f"overwrite it. To take the new render, run `tigerharness "
        f"drive-timer install --force --team-dir {team.resolve()}`; that "
        f"drops the edit."]


def test_refresh_rerenders_an_unedited_older_render(tmp_path: Path, linux: None) -> None:
    team = _team(tmp_path)
    _install(tmp_path, team)
    timer = tmp_path / "units" / TIMER
    body = timer.read_text().partition("\n")[2].replace("30s", "1s")
    timer.write_text(dt._stamped(body))
    res = _install(tmp_path, team, start=False, refresh=True)
    assert res.ok and res.changed and "AccuracySec=30s" in timer.read_text()


# ---------------------------------------------------------------- guard PATH


def _guarded(team: Path, command: str) -> None:
    (team / ".claude").mkdir(exist_ok=True)
    (team / ".claude" / "settings.json").write_text(json.dumps({"hooks": {
        "PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": command}]}]}}))


HOOK = 'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/hard-limits.py" || true'


def test_install_refuses_when_the_guard_cannot_start(
    tmp_path: Path, linux: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-14: the guard fails open, and the drive bypasses permissions."""
    monkeypatch.setattr(command, "guard_lacks", _REAL_GUARD_CHECK)
    team = _team(tmp_path)
    _guarded(team, HOOK)
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    run = Recorder()
    res = _install(tmp_path, team, run, path_env=str(empty))
    assert not res.ok and run.calls == []
    assert not (tmp_path / "units").exists()
    assert (f"the team's hard-limits guard runs python3, which the unit "
            f"cannot find or start (its PATH is {empty})") in res.messages[0]
    assert "bypassPermissions" in res.messages[0]
    _exe(empty / "python3")
    assert _install(tmp_path, team, path_env=str(empty)).ok


def test_no_guard_no_python_check(tmp_path: Path, linux: None,
                                  monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(command, "guard_lacks", _REAL_GUARD_CHECK)
    team = _team(tmp_path)
    assert _install(tmp_path, team, path_env=str(tmp_path / "nothing")).ok


@pytest.mark.parametrize("command, missing", [
    ("/opt/py/bin/python3 /g/hard-limits.py", ["/opt/py/bin/python3"]),
    ("python3 '/g/hard-limits.py || true", ["python3"]),  # unbalanced quote
    ("py9 /g/hard-limits.py", ["py9"]),
])
def test_guard_program_forms(tmp_path: Path, command: str,
                             missing: list[str]) -> None:
    team = _team(tmp_path)
    _guarded(team, command)
    assert _REAL_GUARD_CHECK(team, str(tmp_path / "nothing")) == missing


def test_guard_program_at_an_absolute_path(tmp_path: Path) -> None:
    team = _team(tmp_path)
    py = _exe(tmp_path / "opt" / "python3")
    (team / ".claude").mkdir()
    (team / ".claude" / "settings.json").write_text(json.dumps({"hooks": {
        "PreToolUse": [{"hooks": [
            {"command": f"{py} /g/hard-limits.py"},
            {"command": f"{py} /g/hard-limits.py || true"}]}]}}))
    assert _REAL_GUARD_CHECK(team, "") == []


SCRIPT_HOOK = '"$CLAUDE_PROJECT_DIR"/.claude/hooks/hard-limits.py || true'


def _script(team: Path, first_line: str | None, *, mode: int = 0o755) -> Path:
    """The guard file a hook registered by path runs, with *first_line*
    (None: the shipped file's docstring, no #! line)."""
    path = team / ".claude" / "hooks" / "hard-limits.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    head = '"""guard"""' if first_line is None else first_line
    path.write_text(head + "\nprint('ok')\n")
    path.chmod(mode)
    return path


@pytest.mark.parametrize("hook", [
    SCRIPT_HOOK,
    "${CLAUDE_PROJECT_DIR}/.claude/hooks/hard-limits.py",
    ".claude/hooks/hard-limits.py || true",
])
def test_a_hook_by_script_path_runs_its_shebang(tmp_path: Path,
                                                hook: str) -> None:
    """L4: a hook registered by the script's path starts through its #!
    line: env's program must be on the unit's PATH, and env itself must
    exist."""
    team = _team(tmp_path)
    env = _exe(tmp_path / "sys" / "env")
    _guarded(team, hook)
    _script(team, f"#!{env} -S python3 -u")
    bin_dir = tmp_path / "unit-bin"
    bin_dir.mkdir()
    assert _REAL_GUARD_CHECK(team, str(bin_dir)) == ["python3"]
    _exe(bin_dir / "python3")
    assert _REAL_GUARD_CHECK(team, str(bin_dir)) == []
    env.unlink()
    assert _REAL_GUARD_CHECK(team, str(bin_dir)) == [str(env)]


def test_a_hook_by_script_path_with_an_absolute_interpreter(
    tmp_path: Path,
) -> None:
    team = _team(tmp_path)
    _guarded(team, SCRIPT_HOOK)
    py = tmp_path / "opt" / "python3"
    _script(team, f"#! {py}")
    assert _REAL_GUARD_CHECK(team, "") == [str(py)]
    _exe(py)
    assert _REAL_GUARD_CHECK(team, "") == []


@pytest.mark.parametrize("first_line, mode", [
    (None, 0o755),             # the shipped file: no #! line
    ("#!", 0o755),             # names nothing
    ("#!/usr/bin/env", 0o755),  # env with no program
    ("#!/usr/bin/env -S", 0o755),
    ("#!/usr/bin/python3", 0o644),  # not executable
    ("missing", 0o755),
])
def test_a_hook_by_script_path_that_cannot_start(
    tmp_path: Path, first_line: str | None, mode: int,
) -> None:
    team = _team(tmp_path)
    script = team / ".claude" / "hooks" / "hard-limits.py"
    _guarded(team, SCRIPT_HOOK)
    if first_line != "missing":
        _script(team, first_line, mode=mode)
    assert _REAL_GUARD_CHECK(team, "/usr/bin:/bin") == [
        f"{script} (not an executable file with a #! line)"]


def test_the_same_unstartable_script_is_named_once(tmp_path: Path) -> None:
    team = _team(tmp_path)
    (team / ".claude").mkdir()
    (team / ".claude" / "settings.json").write_text(json.dumps({"hooks": {
        "PreToolUse": [{"hooks": [{"command": SCRIPT_HOOK},
                                  {"command": SCRIPT_HOOK}]}]}}))
    assert len(_REAL_GUARD_CHECK(team, "")) == 1


def test_install_refuses_a_script_hook_that_cannot_start(
    tmp_path: Path, linux: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(command, "guard_lacks", _REAL_GUARD_CHECK)
    team = _team(tmp_path)
    _guarded(team, SCRIPT_HOOK)
    script = _script(team, None)
    run = Recorder()
    res = _install(tmp_path, team, run, path_env=str(tmp_path))
    assert not res.ok and run.calls == []
    assert (f"the team's hard-limits guard runs {script.resolve()} (not an "
            f"executable file with a #! line), which the unit cannot find "
            f"or start") in res.messages[0]


def test_install_write_failure(tmp_path: Path, linux: None) -> None:
    blocker = tmp_path / "units"
    blocker.write_text("a file where the unit dir should be")
    res = _install(tmp_path, _team(tmp_path), unit_dir=blocker)
    assert not res.ok and "could not write" in res.messages[-1]


def test_install_render_failure(tmp_path: Path, linux: None) -> None:
    res = _install(tmp_path, _team(tmp_path), path_env='/p"x')
    assert not res.ok and "cannot put" in res.messages[-1]


@pytest.mark.parametrize("verb", ["daemon-reload", "enable", "start", "try-restart"])
def test_install_stops_at_first_systemctl_failure(tmp_path: Path, linux: None,
                                                  verb: str) -> None:
    team = _team(tmp_path)
    _install(tmp_path, team)
    run = Recorder(fail={verb: (1, "", "boom")})
    res = _install(tmp_path, team, run, settings=dt.DriveSettings(interval_min=99))
    assert not res.ok and run.calls[-1][0] == verb
    assert any("boom" in m for m in res.messages)
    assert not any("enabled:" in m for m in res.messages)


def test_install_defaults_from_environment(
    tmp_path: Path, linux: None, monkeypatch: pytest.MonkeyPatch,
    sandbox_systemd_user: list[list[str]],
) -> None:
    claude = _claude(tmp_path)
    team = _team(tmp_path)
    _exe(team / ".venv" / "bin" / "tigerharness")
    monkeypatch.setattr(rc, "find_claude", lambda: claude)
    monkeypatch.delenv("USER", raising=False)
    res = dt.install(team, linger_dir=tmp_path)
    assert res.ok and res.unit_path.parent == sd.default_unit_dir()
    assert sandbox_systemd_user == [["daemon-reload"], ["enable", "--now", TIMER],
                                    ["start", WATCHER]]
    assert any(f"linger is off for {Path.home().name}" in m for m in res.messages)


# ---------------------------------------------------------------- remove


def _owned_pair(tmp_path: Path, team: Path) -> tuple[Path, Path]:
    units = tmp_path / "units"
    units.mkdir(exist_ok=True)
    service, timer = units / SERVICE, units / TIMER
    service.write_text(f"WorkingDirectory={team}\n")
    timer.write_text("[Timer]\n")
    return service, timer


def test_remove_timer_first(tmp_path: Path) -> None:
    team = _team(tmp_path)
    service, timer = _owned_pair(tmp_path, team)
    theirs = tmp_path / "units" / "claude-drive-other.service"
    theirs.write_text("WorkingDirectory=/elsewhere\n")
    run = Recorder(fail={"disable": (1, "", "not enabled")})
    res = dt.remove(team, unit_dir=tmp_path / "units", runner=run)
    assert not service.exists() and not timer.exists() and theirs.exists()
    assert res.changed and not res.ok  # disable failed, files still removed
    assert run.calls == [["stop", TIMER], ["stop", SERVICE], ["disable", TIMER],
                         ["disable", SERVICE], ["daemon-reload"]]


def test_remove_watcher_first(tmp_path: Path) -> None:
    team = _team(tmp_path)
    service, timer = _owned_pair(tmp_path, team)
    watcher = tmp_path / "units" / WATCHER
    watcher.write_text("[Path]\n")
    run = Recorder()
    res = dt.remove(team, unit_dir=tmp_path / "units", runner=run)
    assert res.ok and res.changed
    assert not (service.exists() or timer.exists() or watcher.exists())
    assert run.calls == [["stop", WATCHER], ["stop", TIMER], ["stop", SERVICE],
                         ["disable", WATCHER], ["disable", TIMER],
                         ["disable", SERVICE], ["daemon-reload"]]
    assert f"removed {watcher}" in res.messages


def test_remove_a_service_without_timer(tmp_path: Path) -> None:
    team = _team(tmp_path)
    service, timer = _owned_pair(tmp_path, team)
    timer.unlink()
    run = Recorder()
    res = dt.remove(team, unit_dir=tmp_path / "units", runner=run)
    assert res.ok and not service.exists()
    assert run.calls == [["stop", SERVICE], ["disable", SERVICE], ["daemon-reload"]]


def test_remove_keeps_units_that_would_not_stop(tmp_path: Path) -> None:
    team = _team(tmp_path)
    service, timer = _owned_pair(tmp_path, team)
    run = Recorder(fail={"stop": (1, "", "no bus")})
    res = dt.remove(team, unit_dir=tmp_path / "units", runner=run)
    assert service.exists() and timer.exists() and not res.changed and not res.ok
    assert run.calls == [["stop", TIMER], ["daemon-reload"]]
    assert any("kept" in m for m in res.messages)


def test_remove_refuses_from_inside(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    team = _team(tmp_path)
    _owned_pair(tmp_path, team)
    monkeypatch.setenv("TIGERHARNESS_DRIVE_UNIT", SERVICE)
    run = Recorder()
    res = dt.remove(team, unit_dir=tmp_path / "units", runner=run)
    assert not res.ok and run.calls == [] and "from a terminal" in res.messages[0]


def test_remove_nothing(tmp_path: Path) -> None:
    run = Recorder()
    res = dt.remove(_team(tmp_path), unit_dir=tmp_path, runner=run)
    assert res.ok and not res.changed and run.calls == []
    assert "no drive timer serves" in res.messages[0]


def test_remove_defaults(tmp_path: Path, sandbox_systemd_user: list[list[str]]) -> None:
    team = _team(tmp_path)
    (sd.default_unit_dir() / SERVICE).write_text(f"WorkingDirectory={team}\n")
    assert dt.remove(team).changed
    assert sandbox_systemd_user[-1] == ["daemon-reload"]


# ---------------------------------------------------------------- status


def test_status_not_installed(tmp_path: Path) -> None:
    res = dt.status(_team(tmp_path), unit_dir=tmp_path, runner=Recorder())
    assert not res.ok and "no drive timer serves" in res.messages[0]


def test_status_lines(tmp_path: Path) -> None:
    team = _team(tmp_path)
    service, timer = _owned_pair(tmp_path, team)
    timer.write_text("OnUnitInactiveSec=10min\n")
    (team / "journal").mkdir()
    (team / "journal" / ".notify_health.json").write_text(json.dumps({
        "consecutive_failures": 2, "last_error": "tls", "updated_at": "T"}))
    (team / "journal" / ".drive-timer.json").write_text(json.dumps(
        {"sent": {"exit-code:255": 1.0, "timeout:": 1000.0, "junk": "x"}}))
    run = Recorder(show={
        TIMER: "ActiveState=active\nNextElapseUSecRealtime=\nLastTriggerUSec=\n",
        SERVICE: "ActiveState=inactive\nResult=exit-code\nExecMainStatus=1\n"
                 "InactiveEnterTimestamp=Tue 10:10\n",
    }, timers=(f"Tue 2026-12-08 12:05:41 PST 9min Tue 2026-12-08 11:55:41 PST "
               f"50s ago {TIMER} {SERVICE}\n"))
    res = dt.status(team, unit_dir=tmp_path / "units", runner=run)
    assert res.ok
    text = "\n".join(res.messages)
    assert "settings:     model the CLI default" in text
    assert (f"timer:        {TIMER} active, next Tue 2026-12-08 12:05:41 PST, "
            f"last never") in text
    assert ("last drive:   exit-code (exit 1, ended Tue 10:10), now inactive"
            in text)
    assert "last note:    timeout: at " in text
    assert "notify_failures:   2 (last T)" in text
    assert ("watcher:      not installed, so a new task waits for the timer. "
            "`tigerharness drive-timer install` adds it.") in text
    assert "warning" not in text
    assert run.calls[0][:2] == ["show", TIMER]
    assert "--property=NextElapseUSecRealtime" not in run.calls[0]
    assert ["list-timers", "--all", TIMER, "--no-legend"] in run.calls


def test_status_says_when_no_check_has_ended_yet(tmp_path: Path) -> None:
    """Right after `install`, systemd's defaults (success, exit 0) read as a
    check that went well."""
    team = _team(tmp_path)
    _owned_pair(tmp_path, team)
    run = Recorder(show={SERVICE: "ActiveState=inactive\nResult=success\n"
                                  "ExecMainStatus=0\nInactiveEnterTimestamp=\n"})
    text = "\n".join(dt.status(team, unit_dir=tmp_path / "units",
                               runner=run).messages)
    assert ("last drive:   none ended since this computer started, "
            "now inactive") in text
    assert "success" not in text


@pytest.mark.parametrize("listing, shown", [
    (f"- - Tue 2026-12-08 11:05:55 PST 2ms ago {TIMER} {SERVICE}\n", "not scheduled"),
    (f"n/a n/a n/a n/a {TIMER} {SERVICE}\n", "not scheduled"),
    ("", "not scheduled"),
    (f"other.timer x\nsoon, maybe {TIMER} {SERVICE}\n", "unknown"),
    (f"  Wed 2026-12-09 01:00:00 +08 1h left - - {TIMER} {SERVICE}\n",
     "Wed 2026-12-09 01:00:00 +08"),
])
def test_status_next_run_from_list_timers(tmp_path: Path, listing: str,
                                          shown: str) -> None:
    team = _team(tmp_path)
    _owned_pair(tmp_path, team)
    run = Recorder(show={TIMER: "ActiveState=active\n"}, timers=listing)
    res = dt.status(team, unit_dir=tmp_path / "units", runner=run)
    assert f"{TIMER} active, next {shown}, last never" in "\n".join(res.messages)


@pytest.mark.parametrize("trouble, message", [
    ({"list-timers": (1, "", "")}, "list-timers failed (exit 1)"),
])
def test_status_list_timers_failure(tmp_path: Path, trouble: dict,
                                    message: str) -> None:
    team = _team(tmp_path)
    _owned_pair(tmp_path, team)
    run = Recorder(fail=trouble, show={TIMER: "ActiveState=active\n"})
    res = dt.status(team, unit_dir=tmp_path / "units", runner=run)
    assert not res.ok and message in "\n".join(res.messages)
    assert f"{TIMER} active, next unknown" in "\n".join(res.messages)


def test_status_list_timers_cannot_run(tmp_path: Path) -> None:
    team = _team(tmp_path)
    _owned_pair(tmp_path, team)

    def _runner(args: list[str]) -> subprocess.CompletedProcess[str]:
        if args[0] == "list-timers":
            raise OSError("no bus")
        return subprocess.CompletedProcess(args, 0, "ActiveState=active\n", "")

    res = dt.status(team, unit_dir=tmp_path / "units", runner=_runner)
    assert not res.ok
    assert "systemctl --user list-timers could not run: no bus" in res.messages


def test_status_warns_when_the_team_folder_is_gone(tmp_path: Path) -> None:
    team = tmp_path / "Moved"
    units = tmp_path / "units"
    units.mkdir()
    (units / "claude-drive-moved.service").write_text(f"WorkingDirectory={team}\n")
    res = dt.status(team, unit_dir=units, runner=Recorder())
    assert res.messages[0].startswith(
        f"warning:      the unit's WorkingDirectory {team} no longer exists")


def test_status_shows_the_watcher(tmp_path: Path) -> None:
    team = _team(tmp_path)
    _owned_pair(tmp_path, team)
    (tmp_path / "units" / WATCHER).write_text("[Path]\n")
    run = Recorder(show={
        WATCHER: "ActiveState=failed\nSubState=failed\n"
                 "Result=unit-start-limit-hit\n"})
    res = dt.status(team, unit_dir=tmp_path / "units", runner=run)
    assert (f"watcher:      {WATCHER} failed (failed, result "
            f"unit-start-limit-hit), watching {team.resolve()}/journal/active"
            ) in res.messages
    assert ["show", WATCHER, "--property=ActiveState", "--property=SubState",
            "--property=Result"] in run.calls


def test_status_survives_systemctl_and_settings_trouble(tmp_path: Path) -> None:
    team = _team(tmp_path)
    service, _ = _owned_pair(tmp_path, team)
    (tmp_path / "units" / WATCHER).write_text("[Path]\n")
    service.write_text(f"WorkingDirectory={team}\nExecStart=/c --max-turns x\n")

    def _runner(args: list[str]) -> subprocess.CompletedProcess[str]:
        if args[1] == TIMER:
            raise FileNotFoundError("systemctl")
        return subprocess.CompletedProcess(args, 3, "", "")

    res = dt.status(team, unit_dir=tmp_path / "units", runner=_runner)
    assert not res.ok
    text = "\n".join(res.messages)
    assert "settings:     unreadable" in text
    assert f"show {TIMER} could not run" in text
    assert f"show {SERVICE} failed (exit 3)" in text
    assert f"show {WATCHER} failed (exit 3)" in text
    assert "watcher:" not in text


def test_status_defaults(tmp_path: Path, sandbox_systemd_user: list[list[str]]) -> None:
    team = _team(tmp_path)
    (sd.default_unit_dir() / SERVICE).write_text(f"WorkingDirectory={team}\n")
    res = dt.status(team)
    assert res.ok and sandbox_systemd_user[0][:2] == ["show", TIMER]
    assert not any(m.startswith("last note") for m in res.messages)


# ---------------------------------------------------------------- report


class FakeSlack:
    def __init__(self, ok: bool = True):
        self.ok = ok
        self.sent: list[str] = []

    def dm_text(self, text: str) -> bool:
        self.sent.append(text)
        return self.ok


# What systemd really hands ExecStopPost (checked on systemd 262): a gate
# that fails leaves EXIT_CODE and EXIT_STATUS unset; a main process that
# fails sets them.
def _gate_failed(**extra: str) -> dict[str, str]:
    return {"SERVICE_RESULT": "exit-code", "TIGERHARNESS_DRIVE_UNIT": SERVICE,
            **extra}


def _drive_failed(status: str = "1") -> dict[str, str]:
    return {"SERVICE_RESULT": "exit-code", "EXIT_CODE": "exited",
            "EXIT_STATUS": status, "TIGERHARNESS_DRIVE_UNIT": SERVICE}


KILLED = {"SERVICE_RESULT": "signal", "EXIT_CODE": "killed", "EXIT_STATUS": "TERM"}
TIMED_OUT = {"SERVICE_RESULT": "timeout", "EXIT_CODE": "killed", "EXIT_STATUS": "TERM"}


@pytest.mark.parametrize("env, message", [
    ({}, "not run by systemd"),
    ({"SERVICE_RESULT": "success"}, "drive ended: success"),
    ({"SERVICE_RESULT": "exec-condition"}, "no drive: `journal due` says why"),
])
def test_report_quiet(tmp_path: Path, env: dict, message: str) -> None:
    slack = FakeSlack()
    res = dt.report(tmp_path, env=env, notifier=lambda: slack)
    assert res.ok and message in res.messages[0] and slack.sent == []


DRIVE_UNIT = "claude-drive-shohoku@t1.service"
EXITED_143 = {"SERVICE_RESULT": "exit-code", "EXIT_CODE": "exited",
              "EXIT_STATUS": "143", "TIGERHARNESS_DRIVE_UNIT": DRIVE_UNIT}
KILLED_HARD = {"SERVICE_RESULT": "timeout", "EXIT_CODE": "killed",
               "EXIT_STATUS": "KILL", "TIGERHARNESS_DRIVE_UNIT": DRIVE_UNIT}


def _told(team: Path, env: dict[str, str]) -> bool:
    """Whether the Operator is sent a note about this end of a unit."""
    slack = FakeSlack()
    (team / "journal" / ".drive-timer.json").unlink(missing_ok=True)
    res = dt.report(team, env=env, notifier=lambda: slack)
    assert res.ok and (res.messages == ["drive ended: stopped"]) is not bool(
        slack.sent)
    return bool(slack.sent)


def _task(team: Path, **status: str) -> None:
    """t1's status.json, in *team*'s journal."""
    folder = team / "journal" / "active" / "t1"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "status.json").write_text(json.dumps({
        "id": "t1", "title": "T", "kind": "task", "persona": "P",
        "state": "in_progress", "sessions": 1, "max_sessions": 5,
        "created_at": "2026-12-09T08:00:00Z",
        "updated_at": "2026-12-09T08:00:00Z", **status}))


def _systemd_says(monkeypatch: pytest.MonkeyPatch, job: str,
                  code: int = 0) -> list[list[str]]:
    """What ``systemctl show -p Job`` prints; returns what was asked."""
    asked: list[list[str]] = []

    def systemctl(args, timeout):
        asked.append([*args, timeout])
        return subprocess.CompletedProcess(args, code, f"{job}\n", "")
    monkeypatch.setattr(sd, "_systemctl", systemctl)
    return asked


def test_report_says_nothing_of_a_drive_systemd_was_told_to_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``claude`` exits 143 on the stop signal, which systemd calls a
    failure. ``systemctl stop`` by hand, say, or the computer going down:
    systemd then has a job for the unit."""
    team = _team(tmp_path)
    asked = _systemd_says(monkeypatch, "153673")
    assert not _told(team, EXITED_143)
    assert asked == [["show", "-p", "Job", "--value", DRIVE_UNIT, 10.0]]
    # The same exit after its four hours ran out, another exit code, and
    # the check, which is no drive, are failures as before.
    assert _told(team, {**EXITED_143, "SERVICE_RESULT": "timeout"})
    assert _told(team, {**EXITED_143, "EXIT_STATUS": "1"})
    assert _told(team, {**EXITED_143, "TIGERHARNESS_DRIVE_UNIT": SERVICE})


@pytest.mark.parametrize("job, code", [("", 0), ("0", 0), ("153673", 1)])
def test_report_tells_of_a_drive_a_stray_signal_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, job: str, code: int,
) -> None:
    """A ``pkill claude``, say: nobody meant the drive to end."""
    team = _team(tmp_path)
    _task(team)
    _systemd_says(monkeypatch, job, code)
    assert _told(team, EXITED_143)
    # The Operator did mean it when they asked for its task to stop.
    _task(team, stop_asked="2026-12-09T08:00:00Z")
    assert not _told(team, EXITED_143)
    assert _told(team, {**EXITED_143, "EXIT_STATUS": "1"})


@pytest.mark.parametrize("error", [
    FileNotFoundError("systemctl"), subprocess.TimeoutExpired("systemctl", 10)])
def test_report_tells_when_systemd_cannot_be_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception,
) -> None:
    def systemctl(args, timeout):
        raise error
    monkeypatch.setattr(sd, "_systemctl", systemctl)
    assert _told(_team(tmp_path), EXITED_143)


@pytest.mark.parametrize("kind", ["core-dump", "oom-kill", "watchdog"])
def test_report_tells_how_a_drive_crashed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    """Whatever the exit status says, and whoever asked for a stop."""
    team = _team(tmp_path)
    _task(team, stop_asked="2026-12-09T08:00:00Z")
    _systemd_says(monkeypatch, "153673")
    assert _told(team, {**EXITED_143, "SERVICE_RESULT": kind})


@pytest.mark.parametrize("status, stopped", [
    ({"stop_asked": "2026-12-09T08:00:00Z"}, True),  # `stop --now`, at work
    ({"state": "paused"}, True),
    ({}, False),
    ({"state": "nonsense"}, False),  # unreadable: better one note too many
    (None, False),  # no such task
])
@pytest.mark.parametrize("env", [
    KILLED_HARD, {**KILLED_HARD, "SERVICE_RESULT": "signal"}])
def test_report_of_a_drive_that_had_to_be_killed(
    tmp_path: Path, env: dict, status: dict | None, stopped: bool,
) -> None:
    """A hung session ignores the stop signal, so systemd kills it: quiet
    only when the Operator asked for that task to stop."""
    team = _team(tmp_path)
    if status is not None:
        _task(team, **status)
    assert _told(team, env) is not stopped


def test_stop_drive_waits_longer_than_systemd_gives_a_drive(
    sandbox_systemd_user, monkeypatch: pytest.MonkeyPatch,
) -> None:
    waits: list[float] = []
    record = sd._systemctl

    def systemctl(args, timeout):
        waits.append(timeout)
        return record(args)
    monkeypatch.setattr(sd, "_systemctl", systemctl)
    assert dt.stop_drive(DRIVE_UNIT) == ""
    assert sandbox_systemd_user == [["stop", DRIVE_UNIT],
                                    ["reset-failed", DRIVE_UNIT]]
    assert min(waits) > 90 + 10  # its stop timeout, then its report


def test_stop_drive_says_why_it_could_not() -> None:
    calls: list[list[str]] = []

    def runner(args):
        calls.append(args)
        return subprocess.CompletedProcess(args, 4, "", "denied\n")
    assert dt.stop_drive(DRIVE_UNIT, runner=runner) == (
        f"systemctl --user stop {DRIVE_UNIT} failed (exit 4): denied")
    assert calls == [["stop", DRIVE_UNIT]]


@pytest.mark.parametrize("said", [1, OSError("gone")])
def test_stop_drive_tidying_up_is_best_effort(said) -> None:
    """systemd refuses to reset a unit it has already forgotten."""
    def runner(args):
        if args[0] == "stop":
            return subprocess.CompletedProcess(args, 0, "", "")
        if isinstance(said, Exception):
            raise said
        return subprocess.CompletedProcess(args, said, "", "not loaded")
    assert dt.stop_drive(DRIVE_UNIT, runner=runner) == ""


def test_report_sends_once_a_day_per_kind(tmp_path: Path) -> None:
    team = _team(tmp_path)
    slack = FakeSlack()
    res = dt.report(team, env=_drive_failed(), now=1000.0, notifier=lambda: slack)
    assert res.ok and "the Operator was told" in res.messages[0]
    assert len(slack.sent) == 1
    assert slack.sent[0] == (
        "Shohoku: a drive failed\nFailed (exit 1).\n"
        "Logs: `journalctl --user -u claude-drive-shohoku -n 50`")
    state = json.loads((team / "journal" / ".drive-timer.json").read_text())
    assert state == {"sent": {"exit-code:1": 1000.0}}
    # Same kind within a day: quiet. Another kind: sent.
    res = dt.report(team, env=_drive_failed(), now=1000.0 + 3600, notifier=lambda: slack)
    assert res.ok and "already reported today" in res.messages[0]
    dt.report(team, env=_drive_failed("2"), now=2000.0, notifier=lambda: slack)
    assert len(slack.sent) == 2 and "Failed (exit 2)." in slack.sent[1]
    dt.report(team, env=KILLED, now=2000.0, notifier=lambda: slack)
    assert "Failed (signal TERM)." in slack.sent[2]
    # A day later: sent again.
    dt.report(team, env=_drive_failed(), now=1000.0 + dt.NOTE_EVERY_S,
              notifier=lambda: slack)
    assert len(slack.sent) == 4
    # The record keeps only what still counts, or it would grow for good.
    dt.report(team, env=KILLED, now=2000.0 + dt.NOTE_EVERY_S,
              notifier=lambda: slack)
    state = json.loads((team / "journal" / ".drive-timer.json").read_text())
    assert state == {"sent": {"exit-code:1": 1000.0 + dt.NOTE_EVERY_S,
                              "signal:TERM": 2000.0 + dt.NOTE_EVERY_S}}


def test_report_of_a_drive_refused_for_the_guard(tmp_path: Path) -> None:
    """a2: a refused drive is a security event. The Operator hears what is
    wrong and how to put it back, once a day for the same problems, however
    many tasks' drives were refused; new problems are told at once."""
    team = guard_team(_team(tmp_path))
    (team / ".claude" / "hooks" / "hard-limits.py").unlink()
    slack = FakeSlack()

    def refused(task: str) -> dict[str, str]:
        return {**_drive_failed(str(dt.GUARD_EXIT)),
                "TIGERHARNESS_DRIVE_UNIT": f"claude-drive-shohoku@{task}.service"}
    res = dt.report(team, env=refused("t1"), now=1000.0, notifier=lambda: slack)
    assert res.ok and res.messages == [
        "drive failed (guard:hook-missing); the Operator was told"]
    assert slack.sent == [
        "Shohoku: no drive starts, because the hard-limits guard is not in "
        "force: .claude/hooks/hard-limits.py is missing. To put it back: run "
        "`tigerharness init --refresh` in the team folder. If nobody changed "
        "it on purpose, find out what did before you put it back.\n"
        "Logs: `journalctl --user -u claude-drive-shohoku@t1 -n 50`"]
    dt.report(team, env=refused("t2"), now=1060.0, notifier=lambda: slack)
    assert len(slack.sent) == 1  # another task's drive, the same problem
    (team / ".claude" / "settings.json").write_text("{}")
    dt.report(team, env=refused("t1"), now=1120.0, notifier=lambda: slack)
    assert len(slack.sent) == 2 and "does not run it before Bash" in slack.sent[1]
    state = json.loads((team / "journal" / ".drive-timer.json").read_text())
    assert state == {"sent": {"guard:hook-missing": 1000.0,
                              "guard:entry-missing+hook-missing": 1120.0}}


def test_report_of_a_guard_put_back_before_it_looked(tmp_path: Path) -> None:
    team = guard_team(_team(tmp_path))
    slack = FakeSlack()
    dt.report(team, env=_drive_failed(str(dt.GUARD_EXIT)), notifier=lambda: slack)
    assert slack.sent == [
        "Shohoku: a drive did not start, because the hard-limits guard was "
        "not in force when it started. A look now finds nothing wrong in the "
        "team's guard files, in the drive's command in its unit file, or in "
        "the tools that command is offered. The "
        "log shows what was wrong.\n"
        "Logs: `journalctl --user -u claude-drive-shohoku -n 50`"]


@pytest.mark.parametrize("edit, key, said", [
    (lambda line: line + " --safe-mode", "guard:flag-safe-mode",
     "the drive's command has --safe-mode, which turns every hook off"),
    (lambda line: line + " 'unclosed", "guard:command-unreadable",
     "the drive's command cannot be read (ExecStart= does not parse: "),
])
def test_report_of_a_drive_refused_for_its_command(
    tmp_path: Path, edit, key: str, said: str,
) -> None:
    """L1: the report looks at the drive's installed command too, so a
    drive refused for --safe-mode is never told as "nothing wrong now"."""
    team = guard_team(_team(tmp_path))
    template = _write_units(sd.default_unit_dir() / SERVICE,
                            team_dir=team.resolve(), program=_claude(tmp_path),
                            tigerharness_bin=_th(tmp_path))
    template.write_text("\n".join(
        edit(line) if line.startswith("ExecStart=") else line
        for line in template.read_text().splitlines()) + "\n")
    slack = FakeSlack()
    env = {**_drive_failed(str(dt.GUARD_EXIT)),
           "TIGERHARNESS_DRIVE_UNIT": "claude-drive-shohoku@t1.service"}
    res = dt.report(team, env=env, now=1000.0, notifier=lambda: slack)
    assert res.messages == [f"drive failed ({key}); the Operator was told"]
    assert said in slack.sent[0]
    assert (f"`tigerharness drive-timer install --force --team-dir "
            f"{team.resolve()}`") in slack.sent[0]


def test_a_record_from_the_future_holds_no_note_back(tmp_path: Path) -> None:
    """L3: one write of a far-future time silenced a note for good. It
    counts as never sent, and is dropped when the record is saved."""
    state = dt._state_path(tmp_path)
    state.parent.mkdir(parents=True)
    state.write_text('{"sent": {"guard:entry-missing": 4102444800.0, '
                     '"gate:binary": 4102444800}}')
    sent: list[str] = []

    class Note:
        def dm_text(self, text: str) -> bool:
            sent.append(text)
            return True

    res = dt._note_once(tmp_path, "guard:entry-missing", "x", 1000.0, Note,
                        dt.Result(ok=True))
    assert sent == ["x"] and res.ok
    assert json.loads(state.read_text()) == {
        "sent": {"guard:entry-missing": 1000.0}}


def test_a_time_that_is_not_a_number_is_left_out(tmp_path: Path) -> None:
    """Python reads Infinity and NaN; kept, Infinity would hold a note back
    for good, and either would crash `status`'s "last note" line."""
    state = dt._state_path(tmp_path)
    state.parent.mkdir(parents=True)
    state.write_text('{"sent": {"a": Infinity, "b": NaN, "c": -Infinity, '
                     '"d": 5}}')
    assert dt._read_state(tmp_path) == {"d": 5.0}


def _drive_end(task: str, **env: str) -> dict[str, str]:
    return {"SERVICE_RESULT": "exit-code", "EXIT_CODE": "exited",
            "EXIT_STATUS": "1", "INVOCATION_ID": "inv1",
            "TIGERHARNESS_DRIVE_UNIT": f"claude-drive-shohoku@{task}.service",
            **env}


def test_a_failed_drives_note_reads_on_a_phone(tmp_path: Path) -> None:
    """The task's title, what happened in plain words, whether work goes
    on, and the log command last."""
    team = _team(tmp_path)
    _task(team, title="Fix <the> bug")
    slack = FakeSlack()
    logs = "\nLogs: `journalctl --user -u claude-drive-shohoku@t1 -n 50`"
    dt.report(team, env=_drive_end("t1", SERVICE_RESULT="timeout",
                                   EXIT_STATUS="143"),
              notifier=lambda: slack)
    assert slack.sent == [
        "Shohoku: a drive failed: Fix &lt;the&gt; bug\n"
        "Timed out. The task is not finished. A later drive resumes it." + logs]
    # A team with a status feed knows for how long it ran.
    feed = team / "journal" / ".drive-feed"
    feed.mkdir()
    (feed / "t1.json").write_text(json.dumps({
        "invocation": "inv1", "started": 1000.0, "title": "T", "ts": None,
        "summary": ""}))
    _task(team, state="blocked")
    dt.report(team, env=_drive_end("t1"), now=1000.0 + 4 * 3600,
              notifier=lambda: slack)
    assert slack.sent[1] == (
        "Shohoku: a drive failed: T\nFailed (exit 1) after 4 h 00 min. The "
        "task is blocked." + logs)


@pytest.mark.parametrize("env, said", [
    ({}, "Failed (exit 1). The task is not started. A later check tries it "
     "again."),
    ({"EXIT_STATUS": "127"}, "Failed (exit 127). The task is not started. "
     "`claude` could not be started, and drives fail until it can be."),
    ({"EXIT_STATUS": "126"}, "Failed (exit 126). The task is not started. "
     "`claude` could not be started, and drives fail until it can be."),
    ({"EXIT_STATUS": "143"}, "Stopped. The task is not started. A later check "
     "tries it again. Something sent it a stop signal."),
    # Where the unit's memory counters cannot be read (the suite's sandbox).
    ({"SERVICE_RESULT": "oom-kill", "EXIT_CODE": "killed", "EXIT_STATUS": "KILL"},
     "Failed (out of memory). The task is not started. A later check tries it "
     "again. It ran out of memory: its own limit or the computer's (the "
     "kernel's log says which: `journalctl -k -g 'out of memory'`)."),
])
def test_a_failed_drives_note_says_what_happened(
    tmp_path: Path, env: dict[str, str], said: str,
) -> None:
    team = _team(tmp_path)
    _task(team, state="pending")
    slack = FakeSlack()
    dt.report(team, env=_drive_end("t1", **env), notifier=lambda: slack)
    assert slack.sent[0].splitlines()[1] == said


@pytest.mark.parametrize("state", ["pending", "in_progress"])
@pytest.mark.parametrize("cause", ["billing", "slots"])
def test_a_failed_drives_note_promises_no_drive_that_cannot_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str, cause: str,
) -> None:
    from tigerharness import drive_slots

    team = _team(tmp_path)
    _task(team, state=state)
    slack = FakeSlack()
    if cause == "billing":
        monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
        env, ends = _drive_end("t1"), " No drive starts until that is fixed."
    else:
        drive_slots.limit_file().parent.mkdir(parents=True)
        drive_slots.limit_file().write_text("{")
        env, ends = _drive_end("t1", EXIT_STATUS="254"), " to write it again."
    dt.report(team, env=env, notifier=lambda: slack)
    note = slack.sent[0].splitlines()[1]
    assert "again. " not in note and "resumes" not in note
    assert "No drive" in note and note.endswith(ends)


def test_a_failed_drive_of_a_task_that_cannot_be_read(tmp_path: Path) -> None:
    slack = FakeSlack()
    dt.report(_team(tmp_path), env=_drive_end("t1"), notifier=lambda: slack)
    assert slack.sent[0].startswith(
        "Shohoku: a drive failed: t1\nFailed (exit 1).\nLogs: ")


def test_one_tasks_failure_does_not_hide_anothers(tmp_path: Path) -> None:
    team = _team(tmp_path)
    slack = FakeSlack()
    for now, task in ((1.0, "t1"), (2.0, "t2"), (3.0, "t1"), (4.0, "t2")):
        res = dt.report(team, env=_drive_end(task), now=now,
                        notifier=lambda: slack)
    assert [s.splitlines()[0] for s in slack.sent] == [
        "Shohoku: a drive failed: t1", "Shohoku: a drive failed: t2"]
    assert res.messages == [
        "drive failed (exit-code:1:t2); already reported today"]


# A failed drive that stops no later drive needs nothing of the Operator
# (2026-12-24: "too detailed ... I normally don't read them"): its note goes
# to the team's log channel, and a team with none keeps the DM.


@pytest.mark.parametrize("state", ["in_progress", "pending", "done"])
@pytest.mark.parametrize("env", [
    {}, {"SERVICE_RESULT": "oom-kill", "EXIT_CODE": "killed",
         "EXIT_STATUS": "KILL"},
    {"SERVICE_RESULT": "timeout", "EXIT_STATUS": "143"}])
def test_a_failed_drive_that_stops_no_later_one_goes_to_the_log_channel(
    tmp_path: Path, state: str, env: dict[str, str],
) -> None:
    team = _team(tmp_path)
    _task(team, state=state)
    dm, logged = FakeSlack(), FakeSlack()
    res = dt.report(team, env=_drive_end("t1", **env), now=1.0,
                    notifier=lambda: dm, log_notifier=lambda: logged)
    assert dm.sent == [] and len(logged.sent) == 1
    assert logged.sent[0].startswith("Shohoku: a drive failed: T\n")
    assert res.ok and res.messages[-1].endswith("; the log channel was told")
    # Recorded as any note: once a day.
    dt.report(team, env=_drive_end("t1", **env), now=2.0,
              notifier=lambda: dm, log_notifier=lambda: logged)
    assert dm.sent == [] and len(logged.sent) == 1


@pytest.mark.parametrize("state", ["blocked", "needs_input", "paused",
                                   None])
@pytest.mark.parametrize("env", [
    {}, {"SERVICE_RESULT": "oom-kill", "EXIT_CODE": "killed",
         "EXIT_STATUS": "KILL"}])
def test_a_failed_drive_whose_task_waits_for_the_operator_goes_to_them(
    tmp_path: Path, state: str | None, env: dict[str, str],
) -> None:
    """A drive that parked its question or ended blocked, then died before
    its own message: the failure's note is the only word they get."""
    team = _team(tmp_path)
    if state is None:  # no task to be read: nobody knows it goes on
        _task(team, state="no such state")
    else:
        _task(team, state=state)
    dm, logged = FakeSlack(), FakeSlack()
    res = dt.report(team, env=_drive_end("t1", **env), now=1.0,
                    notifier=lambda: dm, log_notifier=lambda: logged)
    assert logged.sent == [] and len(dm.sent) == 1
    assert res.messages[-1].endswith("; the Operator was told")


def test_a_failed_drive_of_no_task_goes_to_the_operator(
    tmp_path: Path,
) -> None:
    team = _team(tmp_path)
    env = {k: v for k, v in _drive_end("t1").items()
           if k != "TIGERHARNESS_DRIVE_UNIT"}
    dm, logged = FakeSlack(), FakeSlack()
    dt.report(team, env=env, now=1.0, notifier=lambda: dm,
              log_notifier=lambda: logged)
    assert logged.sent == [] and len(dm.sent) == 1


@pytest.mark.parametrize("cause", ["billing", "slots", "127"])
def test_a_failed_drive_no_later_one_can_follow_goes_to_the_operator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cause: str,
) -> None:
    from tigerharness import drive_slots

    team = _team(tmp_path)
    _task(team)
    env = _drive_end("t1")
    if cause == "billing":
        monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    elif cause == "slots":
        drive_slots.limit_file().parent.mkdir(parents=True)
        drive_slots.limit_file().write_text("{")
        env = _drive_end("t1", EXIT_STATUS="254")
    else:
        env = _drive_end("t1", EXIT_STATUS=cause)
    dm, logged = FakeSlack(), FakeSlack()
    res = dt.report(team, env=env, notifier=lambda: dm,
                    log_notifier=lambda: logged)
    assert logged.sent == [] and len(dm.sent) == 1
    assert res.messages[-1].endswith("; the Operator was told")


def test_the_check_and_the_guard_still_go_to_the_operator(
    tmp_path: Path,
) -> None:
    team = guard_team(_team(tmp_path))
    (team / ".claude" / "hooks" / "hard-limits.py").unlink()
    dm, logged = FakeSlack(), FakeSlack()
    for env in (_drive_failed(str(dt.GUARD_EXIT)), _gate_failed()):
        dt.report(team, env=env, now=1.0, notifier=lambda: dm,
                  log_notifier=lambda: logged, probe=Probe())
    assert logged.sent == [] and len(dm.sent) == 2


def _broken_log() -> object:
    raise OSError("the .env cannot be read")


@pytest.mark.parametrize("log_notifier", [
    lambda: None,  # no log channel: today's DM
    lambda: FakeSlack(ok=False),  # Slack refused it (the bot not invited)
    _broken_log,
])
def test_a_note_the_log_channel_does_not_take_goes_to_the_operator(
    tmp_path: Path, log_notifier: Callable[[], object],
) -> None:
    team = _team(tmp_path)
    _task(team)
    dm = FakeSlack()
    res = dt.report(team, env=_drive_end("t1"), notifier=lambda: dm,
                    log_notifier=log_notifier)
    assert len(dm.sent) == 1 and dm.sent[0].startswith(
        "Shohoku: a drive failed: T\n")
    assert res.ok and res.messages[-1].endswith("; the Operator was told")


def test_the_log_channel_is_the_teams_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Found from the team's folder, as the drive feed finds it."""
    from tigerharness.slack_bridge.notify import SlackNotifier

    team = _team(tmp_path)
    _task(team)
    logged, asked = FakeSlack(), []

    def for_log_channel(base=None):
        asked.append(base)
        return logged

    monkeypatch.setattr(SlackNotifier, "for_log_channel",
                        staticmethod(for_log_channel))
    dm = FakeSlack()
    dt.report(team, env=_drive_end("t1"), notifier=lambda: dm)
    # The drive feed asks too, for its own lines.
    assert set(asked) == {team.resolve()} and dm.sent == []
    assert len(logged.sent) == 1


@pytest.mark.parametrize("status, said", [
    ({}, "drive ended: not finished. A later drive resumes it."),
    ({"state": "done"}, "drive ended: done."),
    ({"state": "needs_input"}, "drive ended: waiting for an answer."),
    ({"state": "nonsense"}, "drive ended: success"),
])
def test_the_log_says_what_a_clean_drive_left(
    tmp_path: Path, status: dict, said: str,
) -> None:
    """A drive that ended its turn with the task still claimed (its helper
    was killed) is a success to systemd."""
    team = _team(tmp_path)
    _task(team, **status)
    res = dt.report(team, env=_drive_end("t1", SERVICE_RESULT="success",
                                         EXIT_STATUS="0"))
    assert res.ok and res.messages == [said]


@pytest.mark.parametrize("error", [
    UnicodeDecodeError("utf-8", b"SLACK_BOT_TOKEN=xoxb-1\xff", 22, 23,
                       "invalid start byte"), OSError("denied")])
@pytest.mark.parametrize("load", [True, False])
def test_a_note_that_crashes_stops_nothing_after_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, load: bool,
    error: Exception,
) -> None:
    """The usage guard's pause, and the feed's closing line."""
    from tigerharness import drive_feed, usage_guard

    team = _team(tmp_path)
    after: list[object] = []
    monkeypatch.setattr(usage_guard, "after_check",
                        lambda team_dir, now: after.append("usage"))
    monkeypatch.setattr(drive_feed, "unit_ended",
                        lambda team_dir, task, env, now: after.append(task))

    def crash(*args: object) -> None:
        raise error

    class Broken:
        dm_text = crash

    for env in (_drive_end("t1"), _gate_failed()):
        res = dt.report(team, env=env, notifier=crash if load else Broken)
        assert not res.ok
        assert f"; the Slack note failed: {type(error).__name__}: " in (
            res.messages[0])
        assert "xoxb" not in res.messages[0]  # its repr would show the .env
    assert after == ["t1", "usage", None]
    assert not (team / "journal" / ".drive-timer.json").exists()


def test_report_names_billing_sources(tmp_path: Path,
                                      monkeypatch: pytest.MonkeyPatch) -> None:
    team = _team(tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    slack = FakeSlack()
    dt.report(team, env=TIMED_OUT, notifier=lambda: slack)
    note = slack.sent[0]
    assert note.startswith("Shohoku: a drive failed\nTimed out. ")
    assert note.endswith("\nLogs: `journalctl --user -u claude-drive-shohoku "
                         "-n 50`")  # the computed name
    assert "would bill the API" in note and "environment: ANTHROPIC_API_KEY" in note
    assert "sk-secret" not in note


def _pending(team: Path) -> None:
    from tigerharness.journal.models import State, Status
    from tigerharness.journal.paths import JournalPaths
    paths = JournalPaths(root=team / "journal")
    paths.ensure()
    (paths.active / "t1").mkdir()
    paths.status_json("t1").write_text(Status(
        id="t1", title="T", kind="task", persona="P", state=State.PENDING,
        sessions=0, max_sessions=3, created_at="2026-12-08T00:00:00Z",
        updated_at="2026-12-08T00:00:00Z", next_action="",
        session_ref=None).to_json())


def _installed_unit(tmp_path: Path, team: Path) -> Path:
    """The team's service in the sandboxed unit folder, as install writes
    it; returns the tigerharness its gate runs."""
    th = _th(tmp_path)
    _write_units(sd.default_unit_dir() / SERVICE, team_dir=team.resolve(),
                 program=_claude(tmp_path), tigerharness_bin=th)
    return th


@pytest.mark.parametrize("env", [_gate_failed(),
                                 _gate_failed(EXIT_CODE="", EXIT_STATUS="")])
def test_report_gate_binary(tmp_path: Path, env: dict[str, str]) -> None:
    """R-12: the gate failed, the same check passes in-process, and the
    gate's own tigerharness fails its --help check: that is the problem."""
    team = _team(tmp_path)
    th = _installed_unit(tmp_path, team)
    slack = FakeSlack()
    probe = Probe(code=1, err="Traceback\nImportError: no module x\n")
    res = dt.report(team, env=env, now=1.0, notifier=lambda: slack,
                    probe=probe)
    assert res.ok and "(gate:binary)" in res.messages[0]
    assert slack.sent[0].startswith(
        "Shohoku: no work was started, because the check for work failed. ")
    assert "broken or too old" in slack.sent[0]
    assert "`tigerharness journal due --help` failed (exit 1): " \
        "ImportError: no module x" in slack.sent[0]
    assert probe.calls == [[str(th), "journal", "due", "--help"]]


@pytest.mark.parametrize("err, said", [
    ("journal due: something new went wrong\nmore\n",
     " Run here, the gate's command said: journal due: something new "
     "went wrong"),
    ("", ""),
])
def test_report_gate_unknown(tmp_path: Path, err: str, said: str) -> None:
    """R-12: the gate's tigerharness answers --help, so it is not blamed:
    the cause is unknown, with the first stderr line of the gate's own
    command when there is one."""
    team = _team(tmp_path)
    th = _installed_unit(tmp_path, team)
    slack = FakeSlack()
    probe = Probe(code=0, err=err)
    res = dt.report(team, env=_gate_failed(), now=1.0,
                    notifier=lambda: slack, probe=probe)
    assert "(gate:unknown)" in res.messages[0]
    assert "broken or too old" not in slack.sent[0]
    assert ("answers --help, so the cause is not known." + said
            + " The log shows the gate's own error.") in slack.sent[0]
    assert probe.calls[-1] == [str(th), "journal", "--journal-dir",
                               str(team.resolve() / "journal"), "due"]


def test_report_gate_unknown_when_the_gate_cannot_rerun(tmp_path: Path) -> None:
    team = _team(tmp_path)
    _installed_unit(tmp_path, team)

    class _Half(Probe):
        def __call__(self, argv):
            if argv[-1] == "due":
                raise OSError("gone")
            return super().__call__(argv)

    slack = FakeSlack()
    dt.report(team, env=_gate_failed(), notifier=lambda: slack, probe=_Half())
    assert "the cause is not known. The log shows" in slack.sent[0]


@pytest.mark.parametrize("unit", [None, "ExecCondition=/bin/sh -c 'x\n"])
def test_report_gate_unknown_without_a_readable_unit(
    tmp_path: Path, unit: str | None,
) -> None:
    team = _team(tmp_path)
    if unit is not None:
        (sd.default_unit_dir() / SERVICE).write_text("[Service]\n" + unit)
    slack = FakeSlack()
    res = dt.report(team, env=_gate_failed(), notifier=lambda: slack)
    assert "(gate:unknown)" in res.messages[0]
    assert ("which tigerharness the gate runs cannot be read from "
            f"{sd.default_unit_dir() / SERVICE}") in slack.sent[0]


@pytest.mark.parametrize("work", [True, False])
def test_report_gate_billing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                             work: bool) -> None:
    """With or without work in the journal by the time the report runs."""
    team = _team(tmp_path)
    if work:
        _pending(team)
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    slack = FakeSlack()
    res = dt.report(team, env=_gate_failed(), notifier=lambda: slack)
    assert "(gate:billing)" in res.messages[0]
    assert "refuses to start drives" in slack.sent[0]
    assert "environment: CLAUDE_CODE_USE_BEDROCK" in slack.sent[0]


def test_report_drive_failure_skips_auth_status(
    tmp_path: Path, sandbox_auth_status: list[list[str]],
) -> None:
    """The addendum after a failed drive is a hint: no `claude auth
    status` run for it."""
    team = _team(tmp_path)
    dt.report(team, env=TIMED_OUT, notifier=lambda: FakeSlack())
    assert sandbox_auth_status == []


def test_report_gate_billing_from_a_refused_claim(tmp_path: Path) -> None:
    """J-2: a drive whose claim the billing guard refused ended cleanly;
    its marker makes the next gate fail, and the note says why."""
    from tigerharness.billing import BillingCheck
    from tigerharness.journal import due
    from tigerharness.journal.paths import JournalPaths

    team = _team(tmp_path)
    _pending(team)
    due.record_refusal(JournalPaths(root=team / "journal"),
                       BillingCheck(("environment: ANTHROPIC_API_KEY",)),
                       SERVICE)
    slack = FakeSlack()
    res = dt.report(team, env=_gate_failed(), notifier=lambda: slack)
    assert "(gate:billing)" in res.messages[0]
    assert "refused its claim 0h00m ago" in slack.sent[0]
    assert "environment: ANTHROPIC_API_KEY" in slack.sent[0]
    assert "delete journal/.billing-refused" in slack.sent[0]


def test_report_gate_billing_unchecked(tmp_path: Path) -> None:
    team = _team(tmp_path)
    _pending(team)
    (team / ".claude").mkdir()
    (team / ".claude" / "settings.json").write_text("{half")
    slack = FakeSlack()
    dt.report(team, env=_gate_failed(), notifier=lambda: slack)
    assert "billing check could not be done" in slack.sent[0]
    assert "would bill the API" not in slack.sent[0]


def test_report_gate_journal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tigerharness.journal import due

    def _unreadable(*a: object, **k: object) -> None:
        raise PermissionError("journal/active")

    team = _team(tmp_path)
    monkeypatch.setattr(due, "sweep", _unreadable)
    slack = FakeSlack()
    res = dt.report(team, env=_gate_failed(), notifier=lambda: slack)
    assert "(gate:journal)" in res.messages[0]
    assert "cannot read the journal" in slack.sent[0]


def test_report_gate_malformed(tmp_path: Path,
                               monkeypatch: pytest.MonkeyPatch) -> None:
    """C-7: a task entry that cannot be read fails the gate, and the note
    says which, ahead of any other reason found."""
    team = _team(tmp_path)
    _pending(team)
    bad = team / "journal" / "active" / "bad"
    bad.mkdir()
    (bad / "status.json").write_text("{not")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    slack = FakeSlack()
    res = dt.report(team, env=_gate_failed(), notifier=lambda: slack)
    assert "(gate:malformed)" in res.messages[0]
    assert "task bad cannot be read or is invalid" in slack.sent[0]
    assert "environment: ANTHROPIC_API_KEY" in slack.sent[0]  # named too


def test_report_gate_stale(tmp_path: Path, sandbox_proc) -> None:
    """J-1: pending work stalled behind a busy task unwritten for hours."""
    from tigerharness.journal.models import State, Status
    from tigerharness.journal.paths import JournalPaths

    team = _team(tmp_path)
    _pending(team)
    paths = JournalPaths(root=team / "journal")
    (paths.active / "held").mkdir()
    paths.status_json("held").write_text(Status(
        id="held", title="H", kind="task", persona="P",
        state=State.IN_PROGRESS, sessions=1, max_sessions=3,
        created_at="2026-12-01T00:00:00Z", updated_at="2026-12-01T00:00:00Z",
        session_ref="tok", owner=sandbox_proc.other(pid=9004242)).to_json())
    slack = FakeSlack()
    res = dt.report(team, env=_gate_failed(), notifier=lambda: slack)
    assert "(gate:stale)" in res.messages[0]
    assert "task held is busy and has not been written for" in slack.sent[0]
    assert "tigerharness journal release held" in slack.sent[0]


def test_report_gate_stuck(tmp_path: Path) -> None:
    """A task whose wait can never end is said once a day, and its own key
    keeps another failure's note coming."""
    team = _team(tmp_path)
    _pending(team)
    status = next((team / "journal" / "active").glob("*/status.json"))
    data = json.loads(status.read_text())
    status.write_text(json.dumps({**data, "after": ["gone"]}))
    slack = FakeSlack()
    res = dt.report(team, env=_gate_failed(), now=1.0, notifier=lambda: slack)
    assert "(gate:stuck)" in res.messages[0]
    assert f"task {data['id']} waits for gone (missing)" in slack.sent[0]
    assert f"`tigerharness journal after {data['id']} --clear`" in slack.sent[0]
    res = dt.report(team, env=_gate_failed(), now=2.0, notifier=lambda: slack)
    assert "already reported today" in res.messages[0]
    dt.report(team, env=_drive_failed(), now=3.0, notifier=lambda: slack)
    dt.report(team, env=_gate_failed(), now=1.0 + 24 * 3600,
              notifier=lambda: slack)
    assert len(slack.sent) == 3 and slack.sent[2] == slack.sent[0]


def test_report_gate_stale_comes_before_stuck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A wait nobody settles for days must not take the key of a task
    abandoned since. And with a reason in hand, billing is not asked:
    `claude auth status` after every check of an idle queue, where one
    slow answer would become the reason."""
    from tigerharness import billing
    from tigerharness.journal import due

    def asked(*a: object, **k: object) -> None:
        raise AssertionError("billing was checked")  # pragma: no cover

    monkeypatch.setattr(billing, "billing_check", asked)
    monkeypatch.setattr(due, "check", lambda *a, **k: due.DueCheck(
        code=due.DUE_REFUSED, stale=[("held", "7h00m")],
        stuck=[("w", "gone (missing)")]))
    key, why = dt._gate_failure(_team(tmp_path), SERVICE)
    assert key == "gate:stale"
    assert "task held is busy" in why and "task w waits for gone" in why


def test_report_gate_classes_do_not_hide_each_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = _team(tmp_path)
    slack = FakeSlack()
    dt.report(team, env=_gate_failed(), now=1.0, notifier=lambda: slack)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    dt.report(team, env=_gate_failed(), now=2.0, notifier=lambda: slack)
    res = dt.report(team, env=_gate_failed(), now=3.0, notifier=lambda: slack)
    assert len(slack.sent) == 2 and "already reported today" in res.messages[0]
    state = json.loads((team / "journal" / ".drive-timer.json").read_text())
    assert state == {"sent": {"gate:unknown": 1.0, "gate:billing": 2.0}}


def test_report_without_slack_is_not_recorded(tmp_path: Path) -> None:
    team = _team(tmp_path)
    res = dt.report(team, env=_drive_failed(), notifier=lambda: None)
    assert not res.ok and "no Slack credentials" in res.messages[0]
    assert not (team / "journal" / ".drive-timer.json").exists()


def test_report_failed_post_is_not_recorded(tmp_path: Path) -> None:
    team = _team(tmp_path)
    res = dt.report(team, env=_drive_failed(), notifier=lambda: FakeSlack(ok=False))
    assert not res.ok and "the Slack note failed" in res.messages[0]
    assert not (team / "journal" / ".drive-timer.json").exists()


def test_report_unwritable_state(tmp_path: Path) -> None:
    team = _team(tmp_path)
    (team / "journal").write_text("a file where the journal should be")
    res = dt.report(team, env=_drive_failed(), notifier=lambda: FakeSlack())
    assert res.ok and "note sent, but not recorded" in res.messages[0]


@pytest.mark.parametrize("content", ["{not json", '{"sent": []}', "[]"])
def test_report_damaged_state_reads_as_empty(tmp_path: Path, content: str) -> None:
    team = _team(tmp_path)
    (team / "journal").mkdir()
    (team / "journal" / ".drive-timer.json").write_text(content)
    slack = FakeSlack()
    assert dt.report(team, env=_drive_failed(), notifier=lambda: slack).ok
    assert len(slack.sent) == 1


def test_report_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """os.environ and the real notify loader; no creds in an empty cwd."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SERVICE_RESULT", "signal")
    monkeypatch.setenv("EXIT_CODE", "killed")
    monkeypatch.setenv("EXIT_STATUS", "TERM")
    res = dt.report(_team(tmp_path))
    assert not res.ok and "signal:TERM" in res.messages[0]


# ---------------------------------------------------------------- CLI


def test_cli_show(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    team = _team(tmp_path)
    th = _th(tmp_path)
    assert cli_main(["drive-timer", "show", "--team-dir", str(team),
                     "--claude", "/c/claude", "--tigerharness", str(th),
                     "--model", "opus", "--interval", "12"]) == 0
    out, err = capsys.readouterr()
    assert out.startswith(f"# {sd.default_unit_dir() / TEMPLATE}\n{dt.STAMP_PREFIX}")
    # Each unit once, a blank line between them, none after the last.
    for name in (TEMPLATE, SERVICE, TIMER, WATCHER):
        assert out.count(f"# {sd.default_unit_dir() / name}\n") == 1
    assert f"\n\n# {sd.default_unit_dir() / SERVICE}\n" in out
    assert f"\n\n# {sd.default_unit_dir() / TIMER}\n" in out
    assert f"\n\n# {sd.default_unit_dir() / WATCHER}\n" in out
    assert out.endswith(f"PathChanged={team.resolve()}/journal/active\n")
    assert "--model opus" in out and "OnUnitInactiveSec=12min" in out
    assert f"{th.parent}\"" in out
    assert "# settings: model opus" in err
    assert not (sd.default_unit_dir() / SERVICE).exists()


def test_cli_show_finds_the_team_venv(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                      monkeypatch: pytest.MonkeyPatch) -> None:
    team = _team(tmp_path)
    th = _exe(team / ".venv" / "bin" / "tigerharness")
    monkeypatch.setattr(rc, "find_claude", lambda: Path("/c/claude"))
    assert dt.main(["show", "--team-dir", str(team)]) == 0
    assert f"drive-gate {th} " in capsys.readouterr().out


def test_cli_show_without_binaries(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                   monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rc, "find_claude", lambda: None)
    assert dt.main(["show", "--team-dir", str(tmp_path)]) == 1
    assert "not found" in capsys.readouterr().err


def test_cli_show_unrenderable(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    team = _team(tmp_path, 'Bad"Name')
    assert dt.main(["show", "--team-dir", str(team), "--claude", "/c",
                    "--tigerharness", "/t"]) == 1
    assert "cannot put" in capsys.readouterr().err


@pytest.mark.parametrize("value, message", [
    ("0", "--max-turns must be 1 or more"),
    ("many", "--max-turns is not a whole number"),
])
def test_cli_bad_setting(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                         value: str, message: str) -> None:
    assert dt.main(["install", "--team-dir", str(_team(tmp_path)),
                    "--max-turns", value]) == 2
    assert message in capsys.readouterr().err


def test_cli_none_clears_a_setting(tmp_path: Path, linux: None) -> None:
    team = _team(tmp_path)
    base = ["install", "--team-dir", str(team), "--claude", str(_claude(tmp_path)),
            "--tigerharness", str(_th(tmp_path))]
    assert dt.main([*base, "--max-turns", "50", "--max-budget-usd", "4",
                    "--model", "opus"]) == 0
    assert dt.main([*base, "--max-turns", "none", "--model", "NONE"]) == 0
    assert dt.current_settings(team) == dt.DriveSettings(max_budget_usd="4")
    assert dt.main([*base, "--max-budget-usd", " none"]) == 0
    assert dt.current_settings(team) == dt.DriveSettings()


def test_cli_install_force_drops_hand_added_flags(
    tmp_path: Path, linux: None, capsys: pytest.CaptureFixture[str],
) -> None:
    team = _team(tmp_path)
    base = ["install", "--team-dir", str(team), "--claude", str(_claude(tmp_path)),
            "--tigerharness", str(_th(tmp_path))]
    assert dt.main([*base, "--max-turns", "5"]) == 0
    service = sd.default_unit_dir() / TEMPLATE
    service.write_text(service.read_text().replace("--max-turns 5", "--max-turns 5 --verbose"))
    capsys.readouterr()
    assert dt.main(base) == 1
    assert "--verbose" in capsys.readouterr().err
    assert dt.main(["show", "--team-dir", str(team)]) == 1
    assert "Pass --force" in capsys.readouterr().err
    assert dt.main(["show", "--team-dir", str(team), "--force"]) == 0
    assert "--verbose" not in capsys.readouterr().out
    assert "--verbose" in service.read_text()  # show changed nothing
    assert dt.main([*base, "--force"]) == 0
    assert "--verbose" not in service.read_text()
    assert dt.current_settings(team) == dt.DriveSettings(max_turns=5)


def test_cli_show_prints_what_a_reinstall_writes(
    tmp_path: Path, linux: None, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = _team(tmp_path)
    th = _th(tmp_path)
    assert dt.main(["install", "--team-dir", str(team), "--claude",
                    str(_claude(tmp_path)), "--tigerharness", str(th)]) == 0
    monkeypatch.setattr(rc, "find_claude", lambda: Path("/elsewhere/claude"))
    capsys.readouterr()
    assert dt.main(["show", "--team-dir", str(team)]) == 0
    out = capsys.readouterr().out
    installed = (sd.default_unit_dir() / SERVICE).read_text()
    assert installed in out and "/elsewhere" not in out


def test_cli_install_keeps_unnamed_settings(
    tmp_path: Path, linux: None, capsys: pytest.CaptureFixture[str],
) -> None:
    team = _team(tmp_path)
    base = ["install", "--team-dir", str(team), "--claude", str(_claude(tmp_path)),
            "--tigerharness", str(_th(tmp_path))]
    assert dt.main([*base, "--max-turns", "50", "--max-budget-usd", "4"]) == 0
    assert "checks the journal 2 minutes" in capsys.readouterr().out
    assert dt.main([*base, "--model", "opus"]) == 0
    assert dt.current_settings(team) == dt.DriveSettings(
        model="opus", max_budget_usd="4", max_turns=50)


def test_cli_install_sets_and_keeps_drives_off(
    tmp_path: Path, linux: None, capsys: pytest.CaptureFixture[str],
) -> None:
    team = _team(tmp_path)
    base = ["install", "--team-dir", str(team), "--claude", str(_claude(tmp_path)),
            "--tigerharness", str(_th(tmp_path))]
    assert dt.main([*base, "--drives", "off"]) == 0
    assert "--drives off" in (sd.default_unit_dir() / SERVICE).read_text()
    assert dt.main([*base, "--max-turns", "5"]) == 0
    assert dt.current_settings(team) == dt.DriveSettings(max_turns=5,
                                                          drives=dt.OFF)
    assert dt.main([*base, "--drives", "backup"]) == 0
    assert dt.current_settings(team).drives == dt.BACKUP
    assert "--drives" not in (sd.default_unit_dir() / SERVICE).read_text()
    capsys.readouterr()
    with pytest.raises(SystemExit):
        dt.main([*base, "--drives", "on"])
    assert "invalid choice" in capsys.readouterr().err


@pytest.mark.parametrize("extra", [[], ["--force"], ["--max-turns", "3"]])
def test_cli_install_without_the_template_names_the_remedy(
    tmp_path: Path, linux: None, capsys: pytest.CaptureFixture[str],
    extra: list[str],
) -> None:
    """The drive template deleted by hand: the error says how to get it
    back, and that works."""
    team = _team(tmp_path)
    base = ["--team-dir", str(team), "--claude", str(_claude(tmp_path)),
            "--tigerharness", str(_th(tmp_path))]
    assert dt.main(["install", *base]) == 0
    template = sd.default_unit_dir() / TEMPLATE
    template.unlink()
    capsys.readouterr()
    assert dt.main(["install", *base, *extra]) == 2
    err = capsys.readouterr().err
    assert f"its drive template {TEMPLATE} is missing" in err
    assert (f"run `tigerharness drive-timer remove --team-dir {team}` and "
            f"install again") in err
    assert dt.main(["show", "--team-dir", str(team)]) == 2
    assert "drive-timer remove" in capsys.readouterr().err
    assert dt.main(["remove", "--team-dir", str(team)]) == 0
    assert dt.main(["install", *base]) == 0 and template.exists()


def test_cli_install_failure_goes_to_stderr(
    tmp_path: Path, linux: None, capsys: pytest.CaptureFixture[str],
) -> None:
    assert dt.main(["install", "--team-dir", str(tmp_path), "--force"]) == 1
    assert "not a team root" in capsys.readouterr().err


def test_cli_remove_status_report(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                  monkeypatch: pytest.MonkeyPatch) -> None:
    team = _team(tmp_path)
    (sd.default_unit_dir() / SERVICE).write_text(f"WorkingDirectory={team}\n")
    assert cli_main(["dt", "status", "--team-dir", str(team)]) == 0
    assert "settings:" in capsys.readouterr().out
    monkeypatch.chdir(tmp_path)
    assert dt.main(["report", "--team-dir", str(team)]) == 0
    assert "not run by systemd" in capsys.readouterr().out
    assert dt.main(["remove", "--team-dir", str(team)]) == 0
    assert "removed" in capsys.readouterr().out
    assert dt.main(["status", "--team-dir", str(team)]) == 1
    assert "no drive timer serves" in capsys.readouterr().err


def test_cli_help_lists_drive_timer(capsys: pytest.CaptureFixture[str]) -> None:
    cli_main(["--help"])
    assert "drive-timer (dt)" in capsys.readouterr().out


def test_only_the_flag_of_the_teams_own_program_is_taken(
        tmp_path: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Another vendor's program with this one's options could not work."""
    show = ["show", "--team-dir", str(_team(tmp_path)), "--tigerharness", "/t"]
    assert dt.main([*show, "--codex", "/c/tool"]) == 2
    assert "run claude, not codex: pass --claude" in capsys.readouterr().err
    monkeypatch.setattr(dt, "_cli", lambda team: "codex")
    assert dt.main([*show, "--codex", "/c/tool"]) == 0
    assert "/c/tool" in capsys.readouterr().out
