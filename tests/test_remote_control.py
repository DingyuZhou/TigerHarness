"""Tests for the per-team Remote Control systemd unit (ADR 0014)."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tigerharness import remote_control as rc
from tigerharness import systemd as sd
from tigerharness.cli import main as cli_main

# Captured at import, before the autouse sandbox replaces them.
_REAL_HAVE_SYSTEMCTL = sd._have_systemctl
_REAL_WHICH_TIGERHARNESS = sd._which_tigerharness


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
    monkeypatch.setattr(sd, "_is_linux", lambda: True)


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
    assert sd._is_linux()
    monkeypatch.setattr(rc.sys, "platform", "darwin")
    assert not sd._is_linux()


def test_default_unit_dir_with_explicit_home(tmp_path: Path) -> None:
    assert sd.default_unit_dir(tmp_path) == (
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


def test_service_path_drops_virtualenvs(tmp_path: Path,
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text("")
    monkeypatch.setenv("VIRTUAL_ENV", "/home/u/.virtualenvs/x")
    got = sd.service_path(f"{venv}/bin:/home/u/.virtualenvs/x/bin:/opt/bin",
                          Path("/c/claude"))
    assert got.split(os.pathsep) == ["/c", "/opt/bin", "/usr/bin", "/bin"]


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
    got = sd.service_path(current, Path("/home/u/.local/bin/claude"))
    assert got.split(os.pathsep) == [
        "/home/u/.local/bin", "/run/current-system/sw/bin", "/usr/bin", "/", "/bin",
    ]


# ---------------------------------------------------------------- render


def _write(path: Path, text: str) -> Path:
    path.write_text(text)
    return path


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
    assert "RestartMaxDelaySec=60\n" in text
    assert "Environment=TIGERHARNESS_RC_UNIT=claude-rc-shohoku.service\n" in text
    assert "StartLimitIntervalSec=0\n" in text
    assert "WantedBy=default.target\n" in text
    assert "--spawn=worktree" not in text
    assert "journalctl --user -u claude-rc-shohoku" in text


def test_render_unit_escapes_specifiers(tmp_path: Path) -> None:
    text = rc.render_unit(team_dir=tmp_path / "a%b", claude_bin=Path("/c$/claude"),
                          path_env="/p%x")
    assert "WorkingDirectory=" + str(tmp_path) + "/a%%b\n" in text
    assert 'Environment="PATH=/p%%x"' in text
    # systemd never expands $ in the executable path: it stays single.
    assert 'ExecStart="/c$/claude" remote-control' in text


def test_render_unit_for_a_team_named_o_neil(tmp_path: Path) -> None:
    """WorkingDirectory= is taken literally (quotes would make it a
    relative path, `systemd-analyze verify` says), so it stays bare."""
    team = tmp_path / "O'Neil"
    text = rc.render_unit(team_dir=team, claude_bin=Path("/c/claude"),
                          path_env="/p")
    assert f"WorkingDirectory={team}\n" in text
    assert "Remote Control server for team O'Neil\n" in text
    assert sd.read_working_directory(_write(tmp_path / "u", text)) == team


def test_render_unit_refuses_a_claude_path_with_a_quote(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="refuses an executable path with a quote"):
        rc.render_unit(team_dir=tmp_path, claude_bin=Path("/home/o'neil/claude"),
                       path_env="/p")


@pytest.mark.parametrize("value, word", [
    ("/usr/bin/claude", "/usr/bin/claude"),
    ("/a b/claude", '"/a b/claude"'),
    ("/a$b%c/claude", '"/a$b%%c/claude"'),
])
def test_exec_path(value: str, word: str) -> None:
    assert sd._exec_path(value) == word


@pytest.mark.parametrize("value, word", [
    ("/usr/bin/claude", "/usr/bin/claude"),
    ("opus-4.5:x@y+z,w=v", "opus-4.5:x@y+z,w=v"),
    ("/a b", '"/a b"'),
    ("/O'Neil", '"/O\'Neil"'),
    ("/a;b", '"/a;b"'),
    ("/a$b%c", '"/a$$b%%c"'),
    ("opus[1m]", '"opus[1m]"'),
])
def test_exec_word(value: str, word: str) -> None:
    assert sd._exec_word(value) == word


@pytest.mark.parametrize("bad", ['/a"b', "/a\\b", "/a\nExecStartPre=/bin/evil"])
def test_render_unit_rejects_breakout(bad: str) -> None:
    with pytest.raises(ValueError, match="cannot put"):
        rc.render_unit(team_dir=Path(bad), claude_bin=Path("/c"), path_env="/p")


def test_render_unit_quotes_a_spaced_claude_path(tmp_path: Path) -> None:
    text = rc.render_unit(team_dir=tmp_path, claude_bin=Path("/My Apps/claude"),
                          path_env="/p")
    assert 'ExecStart="/My Apps/claude" remote-control' in text


# ---------------------------------------------------------------- ownership


@pytest.mark.parametrize("body, expected", [
    ('WorkingDirectory="/srv/a"\n', "/srv/a"),
    ("WorkingDirectory=-/srv/a\n", "/srv/a"),
    ("WorkingDirectory=/srv/a\nWorkingDirectory=/srv/b\n", "/srv/b"),
    ("WorkingDirectory=Shohoku\n", None),      # relative: fail closed
    ("WorkingDirectory=~/x\n", None),
    ("WorkingDirectory=\n", None),
    ("ExecStart=/bin/true\n", None),
])
def test_read_working_directory(tmp_path: Path, body: str, expected: str | None) -> None:
    unit = tmp_path / "u.service"
    unit.write_text("[Service]\n" + body)
    got = sd.read_working_directory(unit)
    assert got == (Path(expected).resolve() if expected else None)


def test_read_working_directory_missing_file(tmp_path: Path) -> None:
    assert sd.read_working_directory(tmp_path / "missing.service") is None


def test_read_unit_path_env(tmp_path: Path) -> None:
    unit = tmp_path / "u.service"
    unit.write_text('[Service]\nEnvironment="PATH=/a%%b:/c"\n')
    assert sd.read_unit_path_env(unit) == "/a%b:/c"
    unit.write_text("[Service]\n")
    assert sd.read_unit_path_env(unit) is None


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


def test_reinstall_keeps_the_installed_path(tmp_path: Path, linux: None,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """A reinstall from another shell (another PATH) is not a change."""
    team, units, claude = _team(tmp_path), tmp_path / "units", _claude(tmp_path)
    kw = dict(claude_bin=claude, unit_dir=units, linger_dir=tmp_path, user="x")
    monkeypatch.setenv("PATH", "/first/bin")
    rc.install(team, runner=Recorder(), **kw)
    monkeypatch.setenv("PATH", "/second/bin")
    run = Recorder()
    res = rc.install(team, runner=run, **kw)
    assert not res.changed and run.calls[-1][0] == "start"
    assert "/first/bin" in res.unit_path.read_text()


def test_install_inside_own_unit_defers_restart(
    tmp_path: Path, linux: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    team, units, claude = _team(tmp_path), tmp_path / "units", _claude(tmp_path)
    kw = dict(claude_bin=claude, unit_dir=units, linger_dir=tmp_path, user="x")
    rc.install(team, path_env="/old", runner=Recorder(), **kw)
    monkeypatch.setenv("TIGERHARNESS_RC_UNIT", "claude-rc-shohoku.service")
    run = Recorder()
    res = rc.install(team, path_env="/new", runner=run, **kw)
    assert res.ok and res.changed
    assert [c[0] for c in run.calls] == ["daemon-reload", "enable"]
    assert any("restart deferred" in m for m in res.messages)


def test_install_refuses_a_second_server_for_the_team(tmp_path: Path, linux: None) -> None:
    team, units = _team(tmp_path), tmp_path / "units"
    units.mkdir()
    (units / "claude-rc-shohoku-old.service").write_text(f"WorkingDirectory={team}\n")
    run = Recorder()
    res = rc.install(team, claude_bin=_claude(tmp_path), path_env="/p",
                     unit_dir=units, runner=run)
    assert not res.ok and "already served by claude-rc-shohoku-old.service" in res.messages[0]
    assert run.calls == [] and not (units / "claude-rc-shohoku.service").exists()


def test_install_write_failure(tmp_path: Path, linux: None) -> None:
    blocker = tmp_path / "units"
    blocker.write_text("a file where the unit dir should be")
    res = rc.install(_team(tmp_path), claude_bin=_claude(tmp_path), path_env="/p",
                     unit_dir=blocker, runner=Recorder())
    assert not res.ok and "could not write" in res.messages[-1]


def test_install_without_systemctl(tmp_path: Path, linux: None,
                                   monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sd, "_have_systemctl", lambda: False)
    res = rc.install(_team(tmp_path))
    assert not res.ok and "systemctl not found" in res.messages[0]


def test_have_systemctl_reflects_which(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rc.shutil, "which", lambda _: None)
    assert _REAL_HAVE_SYSTEMCTL() is False
    monkeypatch.setattr(rc.shutil, "which", lambda _: "/bin/systemctl")
    assert _REAL_HAVE_SYSTEMCTL() is True


@pytest.mark.parametrize("exc", [FileNotFoundError("systemctl"),
                                 subprocess.TimeoutExpired("systemctl", 60)])
def test_runner_exceptions_become_failures(tmp_path: Path, linux: None,
                                           exc: Exception) -> None:
    def _boom(args: list[str]) -> subprocess.CompletedProcess[str]:
        raise exc
    res = rc.install(_team(tmp_path), claude_bin=_claude(tmp_path), path_env="/p",
                     unit_dir=tmp_path / "u", runner=_boom)
    assert not res.ok and "could not run" in res.messages[-1]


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
    assert res.unit_path.parent == sd.default_unit_dir()
    assert sandbox_systemd_user[0] == ["daemon-reload"]
    assert any(f"linger is off for {Path.home().name}" in m for m in res.messages)


def test_install_refuses_non_linux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sd, "_is_linux", lambda: False)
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
    assert res.ok and sd.read_working_directory(unit) == team.resolve()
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


def test_remove_keeps_a_unit_that_would_not_stop(tmp_path: Path) -> None:
    team = _team(tmp_path)
    units = tmp_path / "units"
    units.mkdir()
    mine = units / "claude-rc-shohoku.service"
    mine.write_text(f"WorkingDirectory={team}\n")
    run = Recorder(fail={"stop": (1, "", "no bus")})
    res = rc.remove(team, unit_dir=units, runner=run)
    assert mine.exists() and not res.changed and not res.ok
    assert ["disable", mine.name] not in run.calls
    assert any("kept" in m for m in res.messages)


def test_remove_refuses_from_inside(tmp_path: Path,
                                    monkeypatch: pytest.MonkeyPatch) -> None:
    team = _team(tmp_path)
    units = tmp_path / "units"
    units.mkdir()
    (units / "claude-rc-shohoku.service").write_text(f"WorkingDirectory={team}\n")
    monkeypatch.setenv("TIGERHARNESS_RC_UNIT", "claude-rc-shohoku.service")
    run = Recorder()
    res = rc.remove(team, unit_dir=units, runner=run)
    assert not res.ok and run.calls == [] and "from a terminal" in res.messages[0]


def test_remove_nothing(tmp_path: Path) -> None:
    run = Recorder()
    res = rc.remove(_team(tmp_path), unit_dir=tmp_path, runner=run)
    assert res.ok and not res.changed and run.calls == []
    assert "no Remote Control unit serves" in res.messages[0]


def test_remove_defaults(tmp_path: Path, sandbox_systemd_user: list[list[str]]) -> None:
    team = _team(tmp_path)
    (sd.default_unit_dir() / "claude-rc-shohoku.service").write_text(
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
    assert out.startswith(sd.STAMP_PREFIX) and "/c/claude remote-control" in out
    assert out.partition("\n")[2].startswith("[Unit]")
    assert "claude-rc-shohoku.service" in err


def test_cli_show_prints_what_a_reinstall_writes(
    tmp_path: Path, linux: None, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reinstall keeps the installed unit's PATH, so show does too."""
    team = _team(tmp_path)
    claude = str(_claude(tmp_path))
    assert rc.main(["install", "--team-dir", str(team), "--claude", claude]) == 0
    unit = sd.default_unit_dir() / "claude-rc-shohoku.service"
    monkeypatch.setenv("PATH", "/another/shell/bin")
    capsys.readouterr()
    assert rc.main(["show", "--team-dir", str(team), "--claude", claude]) == 0
    assert capsys.readouterr().out == unit.read_text()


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
    assert (sd.default_unit_dir() / "claude-rc-shohoku.service").exists()
    assert rc.main(["remove", "--team-dir", str(team)]) == 0
    assert "removed" in capsys.readouterr().out


def test_cli_install_failure_goes_to_stderr(
    tmp_path: Path, linux: None, capsys: pytest.CaptureFixture[str],
) -> None:
    assert rc.main(["install", "--team-dir", str(tmp_path), "--force"]) == 1
    out, err = capsys.readouterr()
    assert "not a team root" in err and "Open the Claude app" not in out


# ---------------------------------------------------------------- team bin dir


def _exe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return path


def test_team_bin_dir_prefers_the_team_venv(tmp_path: Path) -> None:
    team = _team(tmp_path)
    _exe(tmp_path / ".venv" / "bin" / "tigerharness")
    own = _exe(team / ".venv" / "bin" / "tigerharness")
    assert sd.team_bin_dir(team, which=lambda: "/opt/bin/tigerharness") == own.parent


def test_team_bin_dir_then_the_shared_root_venv(tmp_path: Path) -> None:
    team = _team(tmp_path)
    (team / ".venv" / "bin").mkdir(parents=True)
    (team / ".venv" / "bin" / "tigerharness").write_text("")  # not executable
    shared = _exe(tmp_path / ".venv" / "bin" / "tigerharness")
    assert sd.team_bin_dir(team, which=lambda: None) == shared.parent


@pytest.mark.parametrize("found, expected", [
    ("/opt/th/bin/tigerharness", "/opt/th/bin"),
    ("/nix/store/abc-th/bin/tigerharness", None),
    ("/home/u/.cache/uv/archive-v0/x/bin/tigerharness", None),
    (None, None),
])
def test_team_bin_dir_falls_back_to_path(tmp_path: Path, found: str | None,
                                         expected: str | None) -> None:
    got = sd.team_bin_dir(_team(tmp_path), which=lambda: found)
    assert got == (Path(expected) if expected else None)


def test_team_bin_dir_skips_a_temp_dir_install(tmp_path: Path) -> None:
    import tempfile
    found = str(Path(tempfile.gettempdir()) / "venv-x" / "bin" / "tigerharness")
    assert sd.team_bin_dir(_team(tmp_path), which=lambda: found) is None


@pytest.mark.parametrize("found", [
    "/tmp/venv-x/bin/tigerharness",          # /tmp even when TMPDIR is elsewhere
    "/home/u/th/.worktrees/slim/.venv/bin/tigerharness",
])
def test_team_bin_dir_skips_tmp_and_worktrees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, found: str,
) -> None:
    import tempfile
    monkeypatch.setattr(tempfile, "gettempdir", lambda: "/var/elsewhere")
    assert sd.team_bin_dir(_team(tmp_path), which=lambda: found) is None
    # A folder merely named like them is kept.
    assert sd.team_bin_dir(_team(tmp_path / "t"),
                           which=lambda: "/tmpx/bin/tigerharness") == Path("/tmpx/bin")


def test_team_bin_dir_default_lookup_is_sandboxed(tmp_path: Path) -> None:
    assert sd.team_bin_dir(_team(tmp_path)) is None


def test_which_tigerharness_reads_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rc.shutil, "which", lambda name: f"/x/bin/{name}")
    assert _REAL_WHICH_TIGERHARNESS() == "/x/bin/tigerharness"


@pytest.mark.parametrize("path_env, bin_dir, expected", [
    ("/a:/usr/bin", None, "/a:/usr/bin"),
    ("/a:/usr/bin", Path("/v/bin"), "/a:/usr/bin:/v/bin"),
    ("/a:/v/bin:/usr/bin", Path("/v/bin"), "/a:/v/bin:/usr/bin"),
    ("", Path("/v/bin"), "/v/bin"),
])
def test_path_with_bin_dir(path_env: str, bin_dir: Path | None, expected: str) -> None:
    assert sd.path_with_bin_dir(path_env, bin_dir) == expected


def test_install_adds_the_team_bin_dir_last(
    tmp_path: Path, linux: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    team, claude = _team(tmp_path), _claude(tmp_path)
    th = _exe(team / ".venv" / "bin" / "tigerharness")
    monkeypatch.setenv("PATH", "/opt/bin")
    res = rc.install(team, claude_bin=claude, unit_dir=tmp_path / "u",
                     runner=Recorder(), linger_dir=tmp_path, user="x")
    assert (f'Environment="PATH={claude.parent}:/opt/bin:/usr/bin:/bin:'
            f'{th.parent}"') in res.unit_path.read_text()


def test_upgrade_changes_only_the_path_line(
    tmp_path: Path, linux: None,
) -> None:
    """A unit written before team_bin_dir existed gains the folder on its
    next install, and nothing else about it changes."""
    team, units, claude = _team(tmp_path), tmp_path / "units", _claude(tmp_path)
    kw = dict(claude_bin=claude, unit_dir=units, linger_dir=tmp_path, user="x")
    rc.install(team, path_env="/old:/usr/bin", runner=Recorder(), **kw)
    before = (units / "claude-rc-shohoku.service").read_text()
    th = _exe(team / ".venv" / "bin" / "tigerharness")
    run = Recorder()
    res = rc.install(team, runner=run, **kw)
    after = res.unit_path.read_text()
    assert res.changed and run.calls[-1] == ["restart", "claude-rc-shohoku.service"]
    # The body under the render stamp; the stamp follows the body.
    assert sd.stamp_matches(after)
    assert after.partition("\n")[2] == before.partition("\n")[2].replace(
        'PATH=/old:/usr/bin"', f'PATH=/old:/usr/bin:{th.parent}"')
    run = Recorder()
    assert not rc.install(team, runner=run, **kw).changed
    assert run.calls[-1][0] == "start"


def test_cli_show_includes_the_team_bin_dir(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    team = _team(tmp_path)
    th = _exe(team / ".venv" / "bin" / "tigerharness")
    assert rc.main(["show", "--team-dir", str(team), "--claude", "/opt/claude"]) == 0
    assert f':{th.parent}"' in capsys.readouterr().out


def test_a_public_name_that_moved_is_still_here():
    """For a script written before ``tigerharness.systemd`` (ADR 0019,
    section 6). A private one is not: a stand-in set here would do
    nothing."""
    assert rc.default_unit_dir is sd.default_unit_dir
    for gone in ("_systemctl", "nothing"):
        with pytest.raises(AttributeError, match=gone):
            getattr(rc, gone)
