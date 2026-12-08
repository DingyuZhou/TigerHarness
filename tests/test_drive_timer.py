"""Tests for the per-team drive timer units (ADR 0014)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tigerharness import drive_timer as dt
from tigerharness import remote_control as rc
from tigerharness.cli import main as cli_main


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
    answers ``show`` with canned output per unit."""

    def __init__(self, fail: dict[str, tuple[int, str, str]] | None = None,
                 show: dict[str, str] | None = None):
        self.calls: list[list[str]] = []
        self.fail = fail or {}
        self.show = show or {}

    def __call__(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(args))
        code, out, err = self.fail.get(args[0], (0, "", ""))
        if args[0] == "show" and not code:
            out = self.show.get(args[1], "")
        return subprocess.CompletedProcess(args, code, out, err)


@pytest.fixture
def linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rc, "_is_linux", lambda: True)


def _install(tmp_path: Path, team: Path, run: Recorder | None = None,
             **kw) -> dt.Result:
    kw.setdefault("claude_bin", _claude(tmp_path))
    kw.setdefault("tigerharness_bin", _th(tmp_path))
    kw.setdefault("path_env", "/p")
    kw.setdefault("unit_dir", tmp_path / "units")
    kw.setdefault("linger_dir", tmp_path)
    kw.setdefault("user", "x")
    return dt.install(team, runner=run or Recorder(), **kw)


SERVICE = "claude-drive-shohoku.service"
TIMER = "claude-drive-shohoku.timer"


# ---------------------------------------------------------------- settings


@pytest.mark.parametrize("kw, match", [
    ({"model": "opus with spaces"}, "not a model name"),
    ({"model": '"x'}, "not a model name"),
    ({"max_budget_usd": "five"}, "positive number"),
    ({"max_budget_usd": "0"}, "positive number"),
    ({"max_budget_usd": "-1"}, "positive number"),
    ({"max_turns": 0}, "1 or more"),
    ({"interval_min": 0}, "1 minute or more"),
])
def test_settings_refuse_bad_values(kw: dict, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        dt.DriveSettings(**kw)


def test_settings_describe() -> None:
    assert dt.DriveSettings().describe() == (
        "model the CLI default, budget uncapped, turns uncapped, "
        "every 10 min after a run ends")
    s = dt.DriveSettings(model="opus[1m]", max_budget_usd="2.5", max_turns=40,
                         interval_min=30)
    assert s.describe() == ("model opus[1m], budget $2.5, turns 40, "
                            "every 30 min after a run ends")


def test_read_settings_round_trip(tmp_path: Path) -> None:
    s = dt.DriveSettings(model="claude-opus-5-5", max_budget_usd="5",
                         max_turns=200, interval_min=15)
    service, timer = tmp_path / "a.service", tmp_path / "a.timer"
    service.write_text(dt.render_service(
        team_dir=tmp_path / "My 100% Team", claude_bin=Path("/c$/claude"),
        tigerharness_bin=Path("/t/tigerharness"), path_env="/p", settings=s))
    timer.write_text(dt.render_timer(team_dir=tmp_path, settings=s))
    assert dt.read_settings(service, timer) == s


def test_read_settings_of_nothing_is_the_default(tmp_path: Path) -> None:
    assert dt.read_settings(tmp_path / "a.service", tmp_path / "a.timer") == (
        dt.DriveSettings())


def test_read_settings_ignores_a_flag_with_no_value(tmp_path: Path) -> None:
    service = tmp_path / "a.service"
    service.write_text("ExecStart=/c -p x --model\n")
    assert dt.read_settings(service, tmp_path / "t") == dt.DriveSettings()


@pytest.mark.parametrize("service_body, timer_body, match", [
    ("ExecStart=/c --max-turns many\n", "", "not a whole number"),
    ("", "OnUnitInactiveSec=1h\n", "not in minutes"),
    ("", "OnUnitInactiveSec=xmin\n", "not a whole number"),
    ("ExecStart=/c --model 'a b'\n", "", "not a model name"),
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


def test_render_service_contents(tmp_path: Path) -> None:
    team = tmp_path / "Shohoku"
    text = dt.render_service(
        team_dir=team, claude_bin=Path("/c/claude"),
        tigerharness_bin=Path("/v/bin/tigerharness"), path_env="/c:/usr/bin:/v/bin",
        settings=dt.DriveSettings())
    lines = text.splitlines()
    assert "Type=oneshot" in lines
    assert f"WorkingDirectory={team}" in lines
    assert 'Environment="PATH=/c:/usr/bin:/v/bin"' in lines
    assert f"Environment=TIGERHARNESS_DRIVE_UNIT={SERVICE}" in lines
    assert "Nice=10" in lines and "TimeoutStartSec=4h" in lines
    assert (f"ExecCondition=/v/bin/tigerharness journal --journal-dir "
            f"{team}/journal due") in lines
    assert ('ExecStart=/c/claude -p "Use the drive-journal skill: claim one '
            'actionable task and work it until it is done, blocked or needs '
            'input, then stop." --permission-mode bypassPermissions '
            '--output-format json --name drive-shohoku') in lines
    assert (f"ExecStopPost=-/v/bin/tigerharness drive-timer report "
            f"--team-dir {team}") in lines
    assert "StandardOutput=journal" in lines and "StandardError=journal" in lines
    assert "SyslogIdentifier=claude-drive-shohoku" in lines
    assert "--max-budget-usd" not in text and "--max-turns" not in text
    assert "--model" not in text and "[Install]" not in text


def test_render_service_optional_flags(tmp_path: Path) -> None:
    text = dt.render_service(
        team_dir=tmp_path, claude_bin=Path("/c"), tigerharness_bin=Path("/t"),
        path_env="/p", settings=dt.DriveSettings(
            model="opus", max_budget_usd="3", max_turns=9))
    assert "--name drive-" in text
    assert text.count(" --model opus --max-budget-usd 3 --max-turns 9\n") == 1


def test_render_service_escapes_and_quotes(tmp_path: Path) -> None:
    team = tmp_path / "My 50% $Team"
    text = dt.render_service(
        team_dir=team, claude_bin=Path("/a b/claude"),
        tigerharness_bin=Path("/v$/tigerharness"), path_env="/p%x",
        settings=dt.DriveSettings())
    esc = str(team).replace("%", "%%")
    assert f"WorkingDirectory={esc}\n" in text
    assert 'Environment="PATH=/p%%x"' in text
    exec_team = esc.replace("$", "$$")
    assert (f'ExecCondition=/v$$/tigerharness journal --journal-dir '
            f'"{exec_team}/journal" due') in text
    assert 'ExecStart="/a b/claude" -p "Use the' in text
    assert f'ExecStopPost=-/v$$/tigerharness drive-timer report --team-dir "{exec_team}"' in text


@pytest.mark.parametrize("bad", ['/a"b', "/a\\b", "/a\nExecStartPre=/bin/evil"])
def test_render_service_rejects_breakout(bad: str) -> None:
    with pytest.raises(ValueError, match="cannot put"):
        dt.render_service(team_dir=Path(bad), claude_bin=Path("/c"),
                          tigerharness_bin=Path("/t"), path_env="/p",
                          settings=dt.DriveSettings())


def test_render_timer() -> None:
    text = dt.render_timer(team_dir=Path("/t/Shohoku"),
                           settings=dt.DriveSettings(interval_min=25))
    lines = text.splitlines()
    for line in (f"Unit={SERVICE}", "OnActiveSec=2min", "OnUnitInactiveSec=25min",
                 "AccuracySec=30s", "Persistent=false", "WantedBy=timers.target"):
        assert line in lines


# ---------------------------------------------------------------- ownership


def test_owned_by_content_timer_first(tmp_path: Path) -> None:
    team, other = _team(tmp_path), _team(tmp_path, "Other")
    units = tmp_path / "units"
    units.mkdir()
    (units / SERVICE).write_text(f"WorkingDirectory={team}\n")
    (units / TIMER).write_text("[Timer]\n")
    (units / "claude-drive-renamed.service").write_text(f"WorkingDirectory={team}\n")
    (units / "claude-drive-other.service").write_text(f"WorkingDirectory={other}\n")
    (units / "claude-drive-other.timer").write_text("[Timer]\n")
    (units / "claude-rc-shohoku.service").write_text(f"WorkingDirectory={team}\n")
    assert [p.name for p in dt.owned_services(team, units)] == [
        "claude-drive-renamed.service", SERVICE]
    assert [p.name for p in dt.owned_units(team, units)] == [
        "claude-drive-renamed.service", TIMER, SERVICE]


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
    assert not list((tmp_path / "units").glob("*.tmp"))
    assert run.calls == [["daemon-reload"], ["enable", "--now", TIMER]]
    assert any("checks the journal 2 minutes after it starts" in m for m in res.messages)
    assert not any("linger" in m for m in res.messages)


def test_install_unchanged_and_linger_note(tmp_path: Path, linux: None) -> None:
    team = _team(tmp_path)
    _install(tmp_path, team, user="nobody")
    run = Recorder()
    res = _install(tmp_path, team, run, user="nobody")
    assert res.ok and not res.changed
    assert not any(m.startswith("wrote") for m in res.messages)
    assert run.calls == [["daemon-reload"], ["enable", "--now", TIMER]]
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


def test_install_derives_path_with_the_tigerharness_dir_last(
    tmp_path: Path, linux: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = _team(tmp_path)
    claude, th = _claude(tmp_path), _th(tmp_path)
    monkeypatch.setenv("PATH", "/nix/store/x/bin:/opt/bin")
    res = _install(tmp_path, team, path_env=None, claude_bin=claude,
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
                         ["try-restart", TIMER]]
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


def test_install_from_inside_the_drive_is_allowed(
    tmp_path: Path, linux: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TIGERHARNESS_DRIVE_UNIT", SERVICE)
    run = Recorder()
    assert _install(tmp_path, _team(tmp_path), run).ok
    assert not any(c[0] in ("stop", "start", "restart") for c in run.calls)


def test_install_refuses_non_linux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rc, "_is_linux", lambda: False)
    res = dt.install(_team(tmp_path), runner=Recorder())
    assert not res.ok and "systemd user units (Linux)" in res.messages[0]


def test_install_without_systemctl(tmp_path: Path, linux: None,
                                   monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rc, "_have_systemctl", lambda: False)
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
    res = dt.install(_team(tmp_path), claude_bin=_claude(tmp_path), runner=Recorder())
    assert not res.ok and "tigerharness was not found" in res.messages[0]


def test_install_refuses_a_missing_tigerharness(tmp_path: Path, linux: None) -> None:
    run = Recorder()
    res = _install(tmp_path, _team(tmp_path), run,
                   tigerharness_bin=tmp_path / "nope" / "tigerharness")
    assert not res.ok and "not an executable file" in res.messages[0]
    assert run.calls == []


def test_install_finds_the_team_venv(tmp_path: Path, linux: None) -> None:
    team = _team(tmp_path)
    th = _exe(tmp_path / ".venv" / "bin" / "tigerharness")  # the shared root's
    res = _install(tmp_path, team, tigerharness_bin=None, path_env=None)
    assert res.ok
    text = (tmp_path / "units" / SERVICE).read_text()
    assert f"ExecCondition={th} journal" in text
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
    assert res.ok and rc.read_working_directory(units / SERVICE) == team.resolve()
    # The other team's settings are not carried over.
    assert dt.current_settings(team, units) == dt.DriveSettings()


def test_install_refuses_a_second_timer_for_the_team(tmp_path: Path, linux: None) -> None:
    team, units = _team(tmp_path), tmp_path / "units"
    units.mkdir()
    (units / "claude-drive-old.service").write_text(f"WorkingDirectory={team}\n")
    res = _install(tmp_path, team)
    assert not res.ok and "already driven by claude-drive-old.service" in res.messages[0]


def test_install_refuses_unreadable_installed_settings(tmp_path: Path, linux: None) -> None:
    team, units = _team(tmp_path), tmp_path / "units"
    units.mkdir()
    (units / SERVICE).write_text(f"WorkingDirectory={team}\nExecStart=/c --max-turns x\n")
    res = _install(tmp_path, team)
    assert not res.ok and "cannot read the installed settings" in res.messages[0]


def test_install_write_failure(tmp_path: Path, linux: None) -> None:
    blocker = tmp_path / "units"
    blocker.write_text("a file where the unit dir should be")
    res = _install(tmp_path, _team(tmp_path), unit_dir=blocker)
    assert not res.ok and "could not write" in res.messages[-1]


def test_install_render_failure(tmp_path: Path, linux: None) -> None:
    res = _install(tmp_path, _team(tmp_path), path_env='/p"x')
    assert not res.ok and "cannot put" in res.messages[-1]


@pytest.mark.parametrize("verb", ["daemon-reload", "enable", "try-restart"])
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
    assert res.ok and res.unit_path.parent == rc.default_unit_dir()
    assert sandbox_systemd_user == [["daemon-reload"], ["enable", "--now", TIMER]]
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
    (rc.default_unit_dir() / SERVICE).write_text(f"WorkingDirectory={team}\n")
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
        TIMER: "ActiveState=active\nNextElapseUSecRealtime=Tue 10:20\nLastTriggerUSec=\n",
        SERVICE: "ActiveState=inactive\nResult=exit-code\nExecMainStatus=1\n"
                 "InactiveEnterTimestamp=Tue 10:10\n",
    })
    res = dt.status(team, unit_dir=tmp_path / "units", runner=run)
    assert res.ok
    text = "\n".join(res.messages)
    assert "settings:     model the CLI default" in text
    assert f"timer:        {TIMER} active, next Tue 10:20, last never" in text
    assert ("last drive:   exit-code (exit 1, ended Tue 10:10), now inactive"
            in text)
    assert "last note:    timeout: at " in text
    assert "notify_failures:   2 (last T)" in text
    assert run.calls[0][:2] == ["show", TIMER]
    assert "--property=NextElapseUSecRealtime" in run.calls[0]


def test_status_survives_systemctl_and_settings_trouble(tmp_path: Path) -> None:
    team = _team(tmp_path)
    service, _ = _owned_pair(tmp_path, team)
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


def test_status_defaults(tmp_path: Path, sandbox_systemd_user: list[list[str]]) -> None:
    team = _team(tmp_path)
    (rc.default_unit_dir() / SERVICE).write_text(f"WorkingDirectory={team}\n")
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


def _failed(status: str = "255", result: str = "exit-code") -> dict[str, str]:
    return {"SERVICE_RESULT": result, "EXIT_CODE": "exited",
            "EXIT_STATUS": status, "TIGERHARNESS_DRIVE_UNIT": SERVICE}


@pytest.mark.parametrize("env, message", [
    ({}, "not run by systemd"),
    ({"SERVICE_RESULT": "success"}, "drive ended: success"),
    ({"SERVICE_RESULT": "exec-condition"}, "nothing was due"),
])
def test_report_quiet(tmp_path: Path, env: dict, message: str) -> None:
    slack = FakeSlack()
    res = dt.report(tmp_path, env=env, notifier=lambda: slack)
    assert res.ok and message in res.messages[0] and slack.sent == []


def test_report_sends_once_a_day_per_kind(tmp_path: Path) -> None:
    team = _team(tmp_path)
    slack = FakeSlack()
    res = dt.report(team, env=_failed(), now=1000.0, notifier=lambda: slack)
    assert res.ok and "the Operator was told" in res.messages[0]
    assert len(slack.sent) == 1
    note = slack.sent[0]
    assert f"{SERVICE} did not end cleanly (result exit-code, exited 255)" in note
    assert "journalctl --user -u claude-drive-shohoku -n 50" in note
    assert "run `tigerharness journal due`" in note
    state = json.loads((team / "journal" / ".drive-timer.json").read_text())
    assert state == {"sent": {"exit-code:255": 1000.0}}
    # Same kind within a day: quiet. Another kind: sent.
    res = dt.report(team, env=_failed(), now=1000.0 + 3600, notifier=lambda: slack)
    assert res.ok and "already reported today" in res.messages[0]
    dt.report(team, env=_failed("1"), now=2000.0, notifier=lambda: slack)
    assert len(slack.sent) == 2 and "(result exit-code, exited 1)" in slack.sent[1]
    # A day later: sent again.
    dt.report(team, env=_failed(), now=1000.0 + dt.NOTE_EVERY_S, notifier=lambda: slack)
    assert len(slack.sent) == 3


def test_report_names_billing_sources(tmp_path: Path,
                                      monkeypatch: pytest.MonkeyPatch) -> None:
    team = _team(tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    slack = FakeSlack()
    dt.report(team, env={"SERVICE_RESULT": "timeout"}, notifier=lambda: slack)
    note = slack.sent[0]
    assert "did not end cleanly (result timeout). " in note
    assert "would bill the API" in note and "environment: ANTHROPIC_API_KEY" in note
    assert "sk-secret" not in note
    assert "claude-drive-shohoku.service did not" in note  # computed name


def test_report_without_slack_is_not_recorded(tmp_path: Path) -> None:
    team = _team(tmp_path)
    res = dt.report(team, env=_failed(), notifier=lambda: None)
    assert not res.ok and "no Slack credentials" in res.messages[0]
    assert not (team / "journal" / ".drive-timer.json").exists()


def test_report_failed_post_is_not_recorded(tmp_path: Path) -> None:
    team = _team(tmp_path)
    res = dt.report(team, env=_failed(), notifier=lambda: FakeSlack(ok=False))
    assert not res.ok and "the Slack note failed" in res.messages[0]
    assert not (team / "journal" / ".drive-timer.json").exists()


def test_report_unwritable_state(tmp_path: Path) -> None:
    team = _team(tmp_path)
    (team / "journal").write_text("a file where the journal should be")
    res = dt.report(team, env=_failed(), notifier=lambda: FakeSlack())
    assert res.ok and "note sent, but not recorded" in res.messages[0]


@pytest.mark.parametrize("content", ["{not json", '{"sent": []}', "[]"])
def test_report_damaged_state_reads_as_empty(tmp_path: Path, content: str) -> None:
    team = _team(tmp_path)
    (team / "journal").mkdir()
    (team / "journal" / ".drive-timer.json").write_text(content)
    slack = FakeSlack()
    assert dt.report(team, env=_failed(), notifier=lambda: slack).ok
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
    assert out.startswith(f"# {rc.default_unit_dir() / SERVICE}\n[Unit]")
    assert "--model opus" in out and "OnUnitInactiveSec=12min" in out
    assert f"{th.parent}\"" in out
    assert "# settings: model opus" in err
    assert not (rc.default_unit_dir() / SERVICE).exists()


def test_cli_show_finds_the_team_venv(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                      monkeypatch: pytest.MonkeyPatch) -> None:
    team = _team(tmp_path)
    th = _exe(team / ".venv" / "bin" / "tigerharness")
    monkeypatch.setattr(rc, "find_claude", lambda: Path("/c/claude"))
    assert dt.main(["show", "--team-dir", str(team)]) == 0
    assert f"ExecCondition={th} journal" in capsys.readouterr().out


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


def test_cli_bad_setting(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert dt.main(["install", "--team-dir", str(_team(tmp_path)),
                    "--max-turns", "0"]) == 2
    assert "--max-turns must be 1 or more" in capsys.readouterr().err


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


def test_cli_install_failure_goes_to_stderr(
    tmp_path: Path, linux: None, capsys: pytest.CaptureFixture[str],
) -> None:
    assert dt.main(["install", "--team-dir", str(tmp_path), "--force"]) == 1
    assert "not a team root" in capsys.readouterr().err


def test_cli_remove_status_report(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                  monkeypatch: pytest.MonkeyPatch) -> None:
    team = _team(tmp_path)
    (rc.default_unit_dir() / SERVICE).write_text(f"WorkingDirectory={team}\n")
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
