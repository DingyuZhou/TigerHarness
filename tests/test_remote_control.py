"""Tests for the per-team Remote Control systemd unit (ADR 0014)."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tigerharness import remote_control as rc
from tigerharness.cli import main as cli_main


def _team(tmp_path: Path, name: str = "Shohoku") -> Path:
    team = tmp_path / name
    (team / "configs").mkdir(parents=True)
    (team / "configs" / "personas.yaml").write_text("personas: []\n")
    return team


def _claude(tmp_path: Path) -> Path:
    claude = tmp_path / "bin" / "claude"
    claude.parent.mkdir(parents=True, exist_ok=True)
    claude.write_text("#!/bin/sh\n")
    claude.chmod(0o755)
    return claude


class Recorder:
    """A systemctl runner that records argv and fails on chosen verbs."""

    def __init__(self, fail: dict[str, tuple[int, str, str]] | None = None):
        self.calls: list[list[str]] = []
        self.fail = fail or {}

    def __call__(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(args))
        code, out, err = self.fail.get(args[0], (0, "", ""))
        return subprocess.CompletedProcess(args, code, out, err)


@pytest.fixture
def linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rc, "_is_linux", lambda: True)


# ---------------------------------------------------------------- naming


@pytest.mark.parametrize("folder, expected", [
    ("Shohoku", "claude-rc-shohoku.service"),
    ("Sai Team", "claude-rc-sai-team.service"),
    ("--", "claude-rc-team.service"),
    ("a.b_c", "claude-rc-a.b_c.service"),
])
def test_unit_name(folder: str, expected: str) -> None:
    assert rc.unit_name(Path("/teams") / folder) == expected


def test_is_linux_reflects_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rc.sys, "platform", "linux")
    assert rc._is_linux()
    monkeypatch.setattr(rc.sys, "platform", "darwin")
    assert not rc._is_linux()


def test_default_unit_dir_with_explicit_home(tmp_path: Path) -> None:
    assert rc.default_unit_dir(tmp_path) == (
        tmp_path / ".config" / "systemd" / "user"
    )


# ---------------------------------------------------------------- claude


def test_find_claude_prefers_native_installer(tmp_path: Path) -> None:
    native = tmp_path / ".local" / "bin" / "claude"
    native.parent.mkdir(parents=True)
    native.write_text("")
    native.chmod(0o755)
    assert rc.find_claude(home=tmp_path, which=lambda _: "/usr/bin/claude") == native


def test_find_claude_skips_non_executable_native(tmp_path: Path) -> None:
    native = tmp_path / ".local" / "bin" / "claude"
    native.parent.mkdir(parents=True)
    native.write_text("")
    native.chmod(0o644)
    assert rc.find_claude(home=tmp_path, which=lambda _: "/opt/claude") == Path("/opt/claude")


def test_find_claude_none(tmp_path: Path) -> None:
    assert rc.find_claude(home=tmp_path, which=lambda _: None) is None


# ---------------------------------------------------------------- PATH


def test_service_path_filters_and_orders() -> None:
    current = os.pathsep.join([
        "/nix/store/abc-coreutils/bin",   # garbage-collected on NixOS
        "relative/bin",                   # not absolute
        "",                               # empty entry
        "/home/u/proj/.venv/bin",         # a virtualenv
        "/home/u/.local/bin/",            # trailing slash, duplicate of claude dir
        "/run/current-system/sw/bin",
        "/usr/bin",
        "/",
    ])
    got = rc.service_path(current, Path("/home/u/.local/bin/claude"))
    assert got.split(os.pathsep) == [
        "/home/u/.local/bin", "/run/current-system/sw/bin", "/usr/bin", "/", "/bin",
    ]


# ---------------------------------------------------------------- render


def test_render_unit_contents(tmp_path: Path) -> None:
    team = tmp_path / "Shohoku"
    text = rc.render_unit(team_dir=team, claude_bin=Path("/c/claude"),
                          path_env="/c:/usr/bin")
    assert f"WorkingDirectory={team}\n" in text
    assert 'Environment="PATH=/c:/usr/bin"' in text
    assert ("ExecStart=/c/claude remote-control --spawn=same-dir "
            "--no-create-session-in-dir "
            "--remote-control-session-name-prefix shohoku\n") in text
    assert "Restart=always\n" in text
    assert "RestartMaxDelaySec=300\n" in text
    assert "StartLimitIntervalSec=0\n" in text
    assert "WantedBy=default.target\n" in text
    assert "--spawn=worktree" not in text
    assert "journalctl --user -u claude-rc-shohoku" in text


def test_render_unit_quotes_a_spaced_claude_path(tmp_path: Path) -> None:
    text = rc.render_unit(team_dir=tmp_path, claude_bin=Path("/My Apps/claude"),
                          path_env="/p")
    assert 'ExecStart="/My Apps/claude" remote-control' in text


# ---------------------------------------------------------------- ownership


def test_read_working_directory(tmp_path: Path) -> None:
    unit = tmp_path / "u.service"
    unit.write_text('[Service]\nWorkingDirectory="~/x"\n')
    assert rc.read_working_directory(unit) == (Path.home() / "x").resolve()
    unit.write_text("[Service]\nExecStart=/bin/true\n")
    assert rc.read_working_directory(unit) is None
    assert rc.read_working_directory(tmp_path / "missing.service") is None


def test_owned_units_by_content_not_name(tmp_path: Path) -> None:
    team = _team(tmp_path)
    other = _team(tmp_path, "Other")
    units = tmp_path / "units"
    units.mkdir()
    (units / "claude-rc-shohoku.service").write_text(f"WorkingDirectory={team}\n")
    (units / "claude-rc-renamed.service").write_text(f"WorkingDirectory={team}\n")
    (units / "claude-rc-other.service").write_text(f"WorkingDirectory={other}\n")
    (units / "slack-bridge-x.service").write_text(f"WorkingDirectory={team}\n")
    assert [p.name for p in rc.owned_units(team, units)] == [
        "claude-rc-renamed.service", "claude-rc-shohoku.service",
    ]


# ---------------------------------------------------------------- install


def test_install_fresh_writes_enables_starts(tmp_path: Path, linux: None) -> None:
    team, units, run = _team(tmp_path), tmp_path / "units", Recorder()
    linger = tmp_path / "linger"
    linger.mkdir()
    (linger / "op").write_text("")
    res = rc.install(team, claude_bin=_claude(tmp_path), path_env="/p",
                     unit_dir=units, runner=run, linger_dir=linger, user="op")
    assert res.ok and res.changed
    unit = units / "claude-rc-shohoku.service"
    assert res.unit_path == unit and unit.exists()
    assert not unit.with_name(unit.name + ".tmp").exists()
    assert run.calls == [["daemon-reload"],
                         ["enable", "claude-rc-shohoku.service"],
                         ["start", "claude-rc-shohoku.service"]]
    assert any("enabled and running" in m for m in res.messages)
    assert not any("linger" in m for m in res.messages)


def test_install_unchanged_does_not_restart(tmp_path: Path, linux: None) -> None:
    team, units = _team(tmp_path), tmp_path / "units"
    kw = dict(claude_bin=_claude(tmp_path), path_env="/p", unit_dir=units,
              linger_dir=tmp_path, user="nobody")
    rc.install(team, runner=Recorder(), **kw)
    run = Recorder()
    res = rc.install(team, runner=run, **kw)
    assert res.ok and not res.changed
    assert run.calls[-1] == ["start", "claude-rc-shohoku.service"]
    assert any("linger is off for nobody" in m for m in res.messages)


def test_install_changed_restarts(tmp_path: Path, linux: None) -> None:
    team, units = _team(tmp_path), tmp_path / "units"
    claude = _claude(tmp_path)
    rc.install(team, claude_bin=claude, path_env="/old", unit_dir=units,
               runner=Recorder(), linger_dir=tmp_path, user="x")
    run = Recorder()
    res = rc.install(team, claude_bin=claude, path_env="/new", unit_dir=units,
                     runner=run, linger_dir=tmp_path, user="x")
    assert res.changed
    assert run.calls[-1] == ["restart", "claude-rc-shohoku.service"]
    assert any("restarted" in m for m in res.messages)


def test_install_defaults_from_environment(
    tmp_path: Path, linux: None, monkeypatch: pytest.MonkeyPatch,
    sandbox_systemd_user: list[list[str]],
) -> None:
    """No claude/PATH/unit_dir/runner given: find claude, derive PATH, use the
    (sandboxed) default unit dir and the (recording) default runner."""
    claude = _claude(tmp_path)
    monkeypatch.setattr(rc, "find_claude", lambda: claude)
    monkeypatch.setenv("PATH", "/nix/store/x/bin:/usr/bin")
    monkeypatch.delenv("USER", raising=False)
    res = rc.install(_team(tmp_path), linger_dir=tmp_path)
    assert res.ok
    assert f'Environment="PATH={claude.parent}:/usr/bin:/bin"' in res.unit_path.read_text()
    assert res.unit_path.parent == rc.default_unit_dir()
    assert sandbox_systemd_user[0] == ["daemon-reload"]
    assert any(f"linger is off for {Path.home().name}" in m for m in res.messages)


def test_install_refuses_non_linux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rc, "_is_linux", lambda: False)
    res = rc.install(_team(tmp_path), runner=Recorder())
    assert not res.ok and "systemd user units (Linux)" in res.messages[0]


def test_install_refuses_non_team_root(tmp_path: Path, linux: None) -> None:
    res = rc.install(tmp_path, runner=Recorder())
    assert not res.ok and "not a team root" in res.messages[0]


def test_install_without_claude(tmp_path: Path, linux: None,
                                monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rc, "find_claude", lambda: None)
    res = rc.install(_team(tmp_path), runner=Recorder())
    assert not res.ok and "claude not found" in res.messages[0]


def test_install_name_collision_and_force(tmp_path: Path, linux: None) -> None:
    team = _team(tmp_path / "a")
    elsewhere = _team(tmp_path / "b")  # same folder name, other root
    units = tmp_path / "units"
    units.mkdir()
    unit = units / "claude-rc-shohoku.service"
    unit.write_text(f"WorkingDirectory={elsewhere}\n")
    kw = dict(claude_bin=_claude(tmp_path), path_env="/p", unit_dir=units,
              linger_dir=tmp_path, user="x")
    run = Recorder()
    res = rc.install(team, runner=run, **kw)
    assert not res.ok and "already serves" in res.messages[0] and run.calls == []
    res = rc.install(team, runner=run, force=True, **kw)
    assert res.ok and rc.read_working_directory(unit) == team.resolve()
    assert run.calls[-1][0] == "restart"


@pytest.mark.parametrize("verb", ["daemon-reload", "enable", "start"])
def test_install_stops_at_first_systemctl_failure(
    tmp_path: Path, linux: None, verb: str,
) -> None:
    run = Recorder(fail={verb: (1, "", "boom")})
    res = rc.install(_team(tmp_path), claude_bin=_claude(tmp_path),
                     path_env="/p", unit_dir=tmp_path / "u", runner=run)
    assert not res.ok
    assert run.calls[-1][0] == verb
    assert any(f"{verb}" in m and "exit 1" in m and "boom" in m
               for m in res.messages)


def test_failure_message_without_output(tmp_path: Path, linux: None) -> None:
    run = Recorder(fail={"daemon-reload": (5, "", "")})
    res = rc.install(_team(tmp_path), claude_bin=_claude(tmp_path),
                     path_env="/p", unit_dir=tmp_path / "u", runner=run)
    assert res.messages[-1].endswith("failed (exit 5)")


# ---------------------------------------------------------------- remove


def test_remove_owned_units(tmp_path: Path) -> None:
    team = _team(tmp_path)
    units = tmp_path / "units"
    units.mkdir()
    mine = units / "claude-rc-shohoku.service"
    mine.write_text(f"WorkingDirectory={team}\n")
    theirs = units / "claude-rc-other.service"
    theirs.write_text("WorkingDirectory=/elsewhere\n")
    run = Recorder(fail={"disable": (1, "not enabled", "")})
    res = rc.remove(team, unit_dir=units, runner=run)
    assert not mine.exists() and theirs.exists()
    assert res.changed and not res.ok  # disable failed, file still removed
    assert run.calls == [["stop", mine.name], ["disable", mine.name],
                         ["daemon-reload"]]
    assert any("not enabled" in m for m in res.messages)


def test_remove_nothing(tmp_path: Path) -> None:
    run = Recorder()
    res = rc.remove(_team(tmp_path), unit_dir=tmp_path, runner=run)
    assert res.ok and not res.changed and run.calls == []
    assert "no Remote Control unit serves" in res.messages[0]


def test_remove_defaults(tmp_path: Path, sandbox_systemd_user: list[list[str]]) -> None:
    team = _team(tmp_path)
    (rc.default_unit_dir() / "claude-rc-shohoku.service").write_text(
        f"WorkingDirectory={team}\n")
    assert rc.remove(team).changed
    assert sandbox_systemd_user[-1] == ["daemon-reload"]


# ---------------------------------------------------------------- CLI


def test_cli_show(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                  monkeypatch: pytest.MonkeyPatch) -> None:
    team = _team(tmp_path)
    monkeypatch.setattr(rc, "find_claude", lambda: Path("/c/claude"))
    assert cli_main(["remote-control", "show", "--team-dir", str(team)]) == 0
    out, err = capsys.readouterr()
    assert out.startswith("[Unit]") and "/c/claude remote-control" in out
    assert "claude-rc-shohoku.service" in err


def test_cli_show_explicit_claude(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert rc.main(["show", "--team-dir", str(_team(tmp_path)),
                    "--claude", "/opt/claude"]) == 0
    assert "ExecStart=/opt/claude remote-control" in capsys.readouterr().out


def test_cli_show_without_claude(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                 monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rc, "find_claude", lambda: None)
    assert rc.main(["show", "--team-dir", str(tmp_path)]) == 1
    assert "claude not found" in capsys.readouterr().err


def test_cli_install_and_remove(tmp_path: Path, linux: None,
                                capsys: pytest.CaptureFixture[str]) -> None:
    team = _team(tmp_path)
    assert rc.main(["install", "--team-dir", str(team),
                    "--claude", str(_claude(tmp_path))]) == 0
    out = capsys.readouterr().out
    assert "wrote" in out and "Open the Claude app" in out
    assert (rc.default_unit_dir() / "claude-rc-shohoku.service").exists()
    assert rc.main(["remove", "--team-dir", str(team)]) == 0
    assert "removed" in capsys.readouterr().out


def test_cli_install_failure_goes_to_stderr(
    tmp_path: Path, linux: None, capsys: pytest.CaptureFixture[str],
) -> None:
    assert rc.main(["install", "--team-dir", str(tmp_path), "--force"]) == 1
    out, err = capsys.readouterr()
    assert "not a team root" in err and "Open the Claude app" not in out
