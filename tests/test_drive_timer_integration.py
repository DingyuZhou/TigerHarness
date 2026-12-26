"""init and dismiss wiring for the per-team drive timer (ADR 0014)."""
from __future__ import annotations

import builtins
import subprocess
from pathlib import Path

import pytest

from tigerharness import drive_timer as dt
from tigerharness import remote_control as rc
from tigerharness import systemd as sd
from tigerharness.dismiss import build_team_plan
from tigerharness.init import main as init_main

from .test_dismiss import _make_team

SERVICE = "claude-drive-tigers.service"
TIMER = "claude-drive-tigers.timer"
WATCHER = "claude-drive-tigers.path"


@pytest.fixture(autouse=True)
def _linux_with_binaries(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Linux, a claude, and a tigerharness in the shared root's venv (the
    teams below are created at ``tmp_path/<team>``)."""
    claude = tmp_path / "claude"
    claude.write_text("#!/bin/sh\n")
    claude.chmod(0o755)
    th = tmp_path / ".venv" / "bin" / "tigerharness"
    th.parent.mkdir(parents=True)
    th.write_text("#!/bin/sh\n")
    th.chmod(0o755)
    monkeypatch.setattr(sd, "_is_linux", lambda: True)
    monkeypatch.setattr(rc, "find_claude", lambda: claude)


def _service() -> Path:
    return sd.default_unit_dir() / SERVICE


def _argv(tmp_path: Path, *extra: str) -> list[str]:
    return ["--dir", str(tmp_path), "--team", "tigers", "--persona", "chief",
            "--no-slack",
            "--no-remote-control", *extra]


class TestInit:
    def test_yes_does_not_install(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
        sandbox_systemd_user: list[list[str]],
    ) -> None:
        assert init_main(_argv(tmp_path, "--yes")) == 0
        assert not _service().exists() and sandbox_systemd_user == []
        assert "Drive timer off -- turn it on later with" in capsys.readouterr().out

    def test_flag_installs(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
        sandbox_systemd_user: list[list[str]],
    ) -> None:
        assert init_main(_argv(tmp_path, "--yes", "--drive-timer")) == 0
        assert sd.read_working_directory(_service()) == (tmp_path / "tigers").resolve()
        assert ["enable", "--now", TIMER] in sandbox_systemd_user
        assert "checks the journal 2 minutes" in capsys.readouterr().out

    def test_existing_team_is_not_offered(
        self, tmp_path: Path, sandbox_systemd_user: list[list[str]],
    ) -> None:
        assert init_main(_argv(tmp_path, "--yes")) == 0
        assert init_main(["--dir", str(tmp_path), "--team", "tigers",
                          "--persona", "scout", "--yes", "--drive-timer"]) == 0
        assert not _service().exists()

    @pytest.mark.parametrize("answer, installed", [("", False), ("y", True)])
    def test_interactive_prompt_defaults_to_no(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        answer: str, installed: bool,
    ) -> None:
        prompts: list[str] = []

        def _input(prompt: str) -> str:
            prompts.append(prompt)
            return answer if "on a timer" in prompt else ""

        monkeypatch.setattr(builtins, "input", _input)
        assert init_main(_argv(tmp_path)) == 0
        assert any("on a timer" in p and "[y/N]" in p for p in prompts)
        assert _service().exists() is installed

    def test_interactive_eof_skips(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def _input(prompt: str) -> str:
            if "on a timer" in prompt:
                raise EOFError
            return ""

        monkeypatch.setattr(builtins, "input", _input)
        assert init_main(_argv(tmp_path)) == 0
        assert not _service().exists()

    def test_install_failure_is_a_warning_not_an_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setattr(rc, "find_claude", lambda: None)
        assert init_main(_argv(tmp_path, "--yes", "--drive-timer")) == 0
        out = capsys.readouterr().out
        assert "warning: claude not found" in out
        assert "The team was created; re-run" in out


class TestRefresh:
    def _refresh(self, tmp_path: Path) -> int:
        return init_main(["--dir", str(tmp_path), "--refresh",
                          "--team-dir", str(tmp_path / "tigers")])

    def test_no_timer_stays_quiet(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
        sandbox_systemd_user: list[list[str]],
    ) -> None:
        assert init_main(_argv(tmp_path, "--yes")) == 0
        capsys.readouterr()
        assert self._refresh(tmp_path) == 0
        out = capsys.readouterr().out
        assert "Nothing to do" in out and "Drive timer" not in out
        assert not _service().exists() and sandbox_systemd_user == []

    def test_current_units_are_nothing_to_do(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
        sandbox_systemd_user: list[list[str]],
    ) -> None:
        assert init_main(_argv(tmp_path, "--yes", "--drive-timer")) == 0
        sandbox_systemd_user.clear()
        capsys.readouterr()
        assert self._refresh(tmp_path) == 0
        assert "Nothing to do" in capsys.readouterr().out
        assert sandbox_systemd_user == []  # nothing changed, nothing started

    def test_rerenders_keeping_settings_and_never_starts(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
        sandbox_systemd_user: list[list[str]],
    ) -> None:
        assert init_main(_argv(tmp_path, "--yes", "--drive-timer")) == 0
        team = tmp_path / "tigers"
        assert dt.install(team, settings=dt.DriveSettings(max_turns=8)).ok
        timer = sd.default_unit_dir() / TIMER
        # What an older release rendered: a different body, its own stamp.
        body = timer.read_text().partition("\n")[2]
        timer.write_text(dt._stamped(body.replace("AccuracySec=30s",
                                                  "AccuracySec=1s")))
        sandbox_systemd_user.clear()
        capsys.readouterr()
        assert self._refresh(tmp_path) == 0
        out = capsys.readouterr().out
        assert "Drive timer:" in out and f"wrote {timer}" in out
        assert "AccuracySec=30s" in timer.read_text()
        assert dt.current_settings(team) == dt.DriveSettings(max_turns=8)
        assert sandbox_systemd_user == [["daemon-reload"], ["try-restart", TIMER]]

    def test_failure_is_reported(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        sandbox_systemd_user: list[list[str]],
    ) -> None:
        """An upgrade that broke the team's tigerharness: the preflight
        catches it, and the units are left as they were."""
        assert init_main(_argv(tmp_path, "--yes", "--drive-timer")) == 0
        service = _service().read_text()
        sandbox_systemd_user.clear()
        capsys.readouterr()
        monkeypatch.setattr(dt, "_probe", lambda argv: subprocess.CompletedProcess(
            argv, 1, "", "Traceback ...\nImportError: boom\n"))
        assert self._refresh(tmp_path) == 1  # R-11
        out = capsys.readouterr().out
        assert "Drive timer (failed):" in out and "ImportError: boom" in out
        assert "Nothing to do" not in out
        assert _service().read_text() == service and sandbox_systemd_user == []

    @pytest.mark.parametrize("edit", ["edited", "unstamped"])
    def test_a_hand_edited_unit_is_left_with_a_note(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
        sandbox_systemd_user: list[list[str]], edit: str,
    ) -> None:
        """R-2: a unit whose stamp does not match is the Operator's now.
        A unit from before stamps counts as edited too."""
        assert init_main(_argv(tmp_path, "--yes", "--drive-timer")) == 0
        team = (tmp_path / "tigers").resolve()
        service = _service()
        text = service.read_text()
        if edit == "edited":
            text = text.replace("TimeoutStartSec=4h", "TimeoutStartSec=9h")
            assert text != service.read_text()
        else:
            text = text.partition("\n")[2]
        service.write_text(text)
        sandbox_systemd_user.clear()
        capsys.readouterr()
        assert self._refresh(tmp_path) == 0
        out = capsys.readouterr().out
        assert "Drive timer:" in out and "Nothing to do" not in out
        assert (f"left {SERVICE} unchanged: edited by hand (or written "
                f"before tigerharness stamped its units)") in out
        assert (f"`tigerharness drive-timer install --force --team-dir "
                f"{team}`") in out
        assert service.read_text() == text and sandbox_systemd_user == []

    def test_keeps_the_installed_binaries(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """--refresh run from another venv, with claude elsewhere on PATH,
        changes nothing."""
        assert init_main(_argv(tmp_path, "--yes", "--drive-timer")) == 0
        before = _service().read_text()
        other = tmp_path / "tigers" / ".venv" / "bin" / "tigerharness"
        other.parent.mkdir(parents=True)
        other.write_text("#!/bin/sh\n")
        other.chmod(0o755)
        monkeypatch.setattr(rc, "find_claude", lambda: Path("/elsewhere/claude"))
        capsys.readouterr()
        assert self._refresh(tmp_path) == 0
        assert "Nothing to do" in capsys.readouterr().out
        assert _service().read_text() == before


class TestPercentInTheTeamPath:
    """R-9: the units escape `%` as `%%`; ownership reads it back, so a
    team under a folder with `%` in its name keeps its units through a
    refresh and a dismiss."""

    def test_refresh_and_dismiss(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
        sandbox_systemd_user: list[list[str]],
    ) -> None:
        root = tmp_path / "50%off"
        (root / ".venv" / "bin").mkdir(parents=True)
        (root / ".venv" / "bin" / "tigerharness").symlink_to(
            tmp_path / ".venv" / "bin" / "tigerharness")
        assert init_main(_argv(root, "--yes", "--drive-timer")) == 0
        team = (root / "tigers").resolve()
        assert "WorkingDirectory=" + str(team).replace("%", "%%") \
            in _service().read_text()
        assert sd.read_working_directory(_service()) == team
        assert ("PathChanged=" + str(team).replace("%", "%%") + "/journal/active"
                in (sd.default_unit_dir() / WATCHER).read_text())
        template = sd.default_unit_dir() / "claude-drive-tigers@.service"
        assert dt.owned_units(team) == [sd.default_unit_dir() / WATCHER,
                                        sd.default_unit_dir() / TIMER,
                                        _service(), template]
        capsys.readouterr()
        assert init_main(["--dir", str(root), "--refresh",
                          "--team-dir", str(team)]) == 0
        assert "Nothing to do" in capsys.readouterr().out
        plan = build_team_plan(team="tigers", teams_root=root)
        assert [s.target for s in plan.service_actions
                if s.kind == "remove_unit_file"] == [
            str(sd.default_unit_dir() / WATCHER),
            str(sd.default_unit_dir() / TIMER), str(_service()), str(template)]
        # A template never runs; its running drives are what dismiss stops.
        assert [s.target for s in plan.service_actions
                if s.kind == "stop_disable_unit"][-1] == "claude-drive-tigers@*.service"


class TestDismiss:
    def _units(self, tmp_path: Path) -> tuple[Path, Path, Path]:
        home = tmp_path / "home"
        unit_dir = sd.default_unit_dir(home)
        unit_dir.mkdir(parents=True)
        root = tmp_path / "teams"
        root.mkdir()
        _make_team(root, "shohoku", ["ayako"])
        _make_team(root, "sai", ["scout"])
        return home, unit_dir, root

    def test_owned_units_go_timer_first(self, tmp_path: Path) -> None:
        home, unit_dir, root = self._units(tmp_path)
        service = unit_dir / "claude-drive-shohoku.service"
        service.write_text(f"[Service]\nWorkingDirectory={root / 'shohoku'}\n")
        timer = unit_dir / "claude-drive-shohoku.timer"
        timer.write_text("[Timer]\n")
        theirs = unit_dir / "claude-drive-sai.service"
        theirs.write_text(f"[Service]\nWorkingDirectory={root / 'sai'}\n")
        plan = build_team_plan(team="shohoku", teams_root=root, home=home)
        assert [(s.kind, s.target) for s in plan.service_actions] == [
            ("stop_disable_unit", timer.name),
            ("remove_unit_file", str(timer)),
            ("stop_disable_unit", service.name),
            ("remove_unit_file", str(service)),
            ("daemon_reload", ""),
        ]

    def test_owned_units_go_watcher_and_timer_first(self, tmp_path: Path) -> None:
        home, unit_dir, root = self._units(tmp_path)
        service = unit_dir / "claude-drive-shohoku.service"
        service.write_text(f"[Service]\nWorkingDirectory={root / 'shohoku'}\n")
        timer = unit_dir / "claude-drive-shohoku.timer"
        timer.write_text("[Timer]\n")
        watcher = unit_dir / "claude-drive-shohoku.path"
        watcher.write_text("[Path]\n")
        plan = build_team_plan(team="shohoku", teams_root=root, home=home)
        assert [(s.kind, s.target) for s in plan.service_actions] == [
            ("stop_disable_unit", watcher.name),
            ("remove_unit_file", str(watcher)),
            ("stop_disable_unit", timer.name),
            ("remove_unit_file", str(timer)),
            ("stop_disable_unit", service.name),
            ("remove_unit_file", str(service)),
            ("daemon_reload", ""),
        ]

    def test_one_reload_with_rc_and_drive_units(self, tmp_path: Path) -> None:
        home, unit_dir, root = self._units(tmp_path)
        for name in ("claude-rc-shohoku.service", "claude-drive-shohoku.service"):
            (unit_dir / name).write_text(
                f"[Service]\nWorkingDirectory={root / 'shohoku'}\n")
        kinds = [s.kind for s in build_team_plan(
            team="shohoku", teams_root=root, home=home).service_actions]
        assert kinds.count("daemon_reload") == 1 and kinds[-1] == "daemon_reload"
        assert kinds.count("remove_unit_file") == 2

    def test_refuses_from_inside_the_drive(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        home, unit_dir, root = self._units(tmp_path)
        (unit_dir / "claude-drive-shohoku.service").write_text(
            f"[Service]\nWorkingDirectory={root / 'shohoku'}\n")
        # Since T3 a drive, or a worker, dismisses no team at all: not its
        # own, whose unit would stop it halfway, nor another.
        for marker, unit in (
                ("TIGERHARNESS_DRIVE_UNIT", "claude-drive-shohoku.service"),
                ("TIGERHARNESS_DRIVE_UNIT",
                 "claude-drive-shohoku@20261209-x-1a2b3c4d.service"),
                ("TIGERHARNESS_DRIVE_UNIT", "claude-drive-sai.service"),
                ("TIGERHARNESS_WORKER_UNIT", "claude-worker-sai.service")):
            monkeypatch.setenv(marker, unit)
            with pytest.raises(ValueError, match="from a terminal"):
                build_team_plan(team="shohoku", teams_root=root, home=home)
            monkeypatch.delenv(marker)
        for blank in ("TIGERHARNESS_DRIVE_UNIT", "TIGERHARNESS_WORKER_UNIT"):
            monkeypatch.setenv(blank, "")  # a drive's settings blank one
            assert build_team_plan(team="shohoku", teams_root=root, home=home)

    def test_the_template_goes_last_and_stops_its_drives(self, tmp_path: Path) -> None:
        home, unit_dir, root = self._units(tmp_path)
        service = unit_dir / "claude-drive-shohoku.service"
        service.write_text(f"[Service]\nWorkingDirectory={root / 'shohoku'}\n")
        template = unit_dir / "claude-drive-shohoku@.service"
        template.write_text(f"[Service]\nWorkingDirectory={root / 'shohoku'}\n")
        plan = build_team_plan(team="shohoku", teams_root=root, home=home)
        assert [(s.kind, s.target) for s in plan.service_actions] == [
            ("stop_disable_unit", service.name),
            ("remove_unit_file", str(service)),
            ("stop_disable_unit", "claude-drive-shohoku@*.service"),
            ("remove_unit_file", str(template)),
            ("daemon_reload", ""),
        ]
