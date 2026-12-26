"""init and dismiss wiring for the per-team Remote Control unit (ADR 0014)."""
from __future__ import annotations

import builtins
from pathlib import Path

import pytest

from tigerharness import remote_control as rc
from tigerharness import systemd as sd
from tigerharness.dismiss import build_team_plan
from tigerharness.init import main as init_main

from .test_dismiss import _make_team, _write_index


@pytest.fixture(autouse=True)
def _linux_with_claude(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    claude = tmp_path / "claude"
    claude.write_text("")
    monkeypatch.setattr(sd, "_is_linux", lambda: True)
    monkeypatch.setattr(rc, "find_claude", lambda: claude)


def _unit() -> Path:
    return sd.default_unit_dir() / "claude-rc-tigers.service"


def _argv(tmp_path: Path, *extra: str) -> list[str]:
    return ["--dir", str(tmp_path), "--team", "tigers", "--persona", "chief",
            "--no-slack", *extra]


class TestInit:
    def test_yes_installs_for_a_new_team(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
        sandbox_systemd_user: list[list[str]],
    ) -> None:
        assert init_main(_argv(tmp_path, "--yes")) == 0
        assert sd.read_working_directory(_unit()) == (tmp_path / "tigers").resolve()
        assert ["enable", "claude-rc-tigers.service"] in sandbox_systemd_user
        assert "enabled and running" in capsys.readouterr().out

    def test_existing_team_is_not_offered(
        self, tmp_path: Path, sandbox_systemd_user: list[list[str]],
    ) -> None:
        assert init_main(_argv(tmp_path, "--yes")) == 0
        sandbox_systemd_user.clear()
        assert init_main(["--dir", str(tmp_path), "--team", "tigers",
                          "--persona", "scout", "--yes"]) == 0
        assert sandbox_systemd_user == []

    def test_explicit_opt_out(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert init_main(_argv(tmp_path, "--yes", "--no-remote-control")) == 0
        assert not _unit().exists()
        assert "remote-control install --team-dir" in capsys.readouterr().out

    @pytest.mark.parametrize("answer, installed", [("", True), ("n", False)])
    def test_interactive_prompt(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        answer: str, installed: bool,
    ) -> None:
        prompts: list[str] = []

        def _input(prompt: str) -> str:
            prompts.append(prompt)
            return answer if "Remote Control" in prompt else ""

        monkeypatch.setattr(builtins, "input", _input)
        assert init_main(_argv(tmp_path)) == 0
        assert any("Remote Control" in p and "[Y/n]" in p for p in prompts)
        assert _unit().exists() is installed

    def test_interactive_eof_skips(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def _input(prompt: str) -> str:
            if "Remote Control" in prompt:
                raise EOFError
            return ""

        monkeypatch.setattr(builtins, "input", _input)
        assert init_main(_argv(tmp_path)) == 0
        assert not _unit().exists()

    def test_install_failure_is_a_warning_not_an_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setattr(rc, "find_claude", lambda: None)
        assert init_main(_argv(tmp_path, "--yes", "--remote-control")) == 0
        out = capsys.readouterr().out
        assert "warning: claude not found" in out
        assert "The team was created; re-run" in out


class TestDismiss:
    def test_owned_unit_is_stopped_and_removed(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        unit_dir = sd.default_unit_dir(home)
        unit_dir.mkdir(parents=True)
        root = tmp_path / "teams"
        root.mkdir()
        _make_team(root, "shohoku", ["ayako"])
        _make_team(root, "sai", ["scout"])
        mine = unit_dir / "claude-rc-shohoku.service"
        mine.write_text(f"[Service]\nWorkingDirectory={root / 'shohoku'}\n")
        theirs = unit_dir / "claude-rc-sai.service"
        theirs.write_text(f"[Service]\nWorkingDirectory={root / 'sai'}\n")

        plan = build_team_plan(team="shohoku", teams_root=root, home=home)
        kinds = [(s.kind, s.target) for s in plan.service_actions]
        assert kinds == [
            ("stop_disable_unit", mine.name),
            ("remove_unit_file", str(mine)),
            ("daemon_reload", ""),
        ]

    def test_bridge_unit_is_named_not_touched(self, tmp_path: Path) -> None:
        """Phase 5: dismiss stops and removes the team's Remote Control
        unit (one reload) but only names the retired bridge's unit."""
        home = tmp_path / "home"
        unit_dir = sd.default_unit_dir(home)
        unit_dir.mkdir(parents=True)
        root = tmp_path / "teams"
        root.mkdir()
        _make_team(root, "shohoku", ["ayako"], with_slack_env=True,
                   with_fragment="default_persona")
        _write_index(root, ["shohoku"])
        (root / "multi-bridge.env").write_text("TIGERHARNESS_BRIDGES_CONFIG=x\n")
        (unit_dir / "slack-bridge-teams-abc123.service").write_text(
            f"[Service]\nEnvironmentFile={root}/multi-bridge.env\n")
        (unit_dir / "claude-rc-shohoku.service").write_text(
            f"[Service]\nWorkingDirectory={root / 'shohoku'}\n")

        plan = build_team_plan(team="shohoku", teams_root=root, home=home)
        rc_unit = unit_dir / "claude-rc-shohoku.service"
        assert [(s.kind, s.target) for s in plan.service_actions] == [
            ("stop_disable_unit", rc_unit.name),
            ("remove_unit_file", str(rc_unit)),
            ("daemon_reload", ""),
        ]
        assert any("unit slack-bridge-teams-abc123.service" in r
                   for r in plan.manual_reminders)

    def test_refuses_from_inside_the_teams_own_unit(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        home = tmp_path / "home"
        unit_dir = sd.default_unit_dir(home)
        unit_dir.mkdir(parents=True)
        root = tmp_path / "teams"
        root.mkdir()
        _make_team(root, "shohoku", ["ayako"])
        (unit_dir / "claude-rc-shohoku.service").write_text(
            f"[Service]\nWorkingDirectory={root / 'shohoku'}\n")
        monkeypatch.setenv("TIGERHARNESS_RC_UNIT", "claude-rc-shohoku.service")
        with pytest.raises(ValueError, match="from a terminal"):
            build_team_plan(team="shohoku", teams_root=root, home=home)
        monkeypatch.setenv("TIGERHARNESS_RC_UNIT", "claude-rc-other.service")
        assert build_team_plan(team="shohoku", teams_root=root, home=home)

    def test_no_rc_unit_no_actions(self, tmp_path: Path) -> None:
        root = tmp_path / "teams"
        root.mkdir()
        _make_team(root, "shohoku", ["ayako"])
        plan = build_team_plan(team="shohoku", teams_root=root,
                               home=tmp_path / "home")
        assert plan.service_actions == ()
