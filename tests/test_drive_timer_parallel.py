"""Tests for the drive timer running several drives of one team: the
dispatcher (``drive_timer.dispatch``), one drive unit per task from the
template, and what install, remove, status and report do with them."""
from __future__ import annotations

import contextlib
import subprocess
import threading
import time
from pathlib import Path

import pytest

from tests.journal.test_parallel import _task
from tigerharness import drive_slots as ds
from tigerharness import drive_timer as dt
from tigerharness import systemd as sd
from tigerharness.journal import board
from tigerharness.journal.models import State
from tigerharness.journal.paths import JournalPaths

SERVICE = "claude-drive-shohoku.service"
TEMPLATE = "claude-drive-shohoku@.service"
PATTERN = "claude-drive-shohoku@*.service"
_REAL_SYSTEMCTL_ON = dt._systemctl_on


def _team(tmp_path: Path) -> Path:
    team = tmp_path / "Shohoku"
    (team / "configs").mkdir(parents=True)
    (team / "configs" / "personas.yaml").write_text("personas: []\n")
    return team.resolve()


def _journal(team: Path) -> JournalPaths:
    return JournalPaths(root=team / "journal").ensure()


def _units(team: Path, unit_dir: Path | None = None) -> Path:
    """The team's dispatcher and template, rendered; returns the service."""
    unit_dir = unit_dir or sd.default_unit_dir()
    unit_dir.mkdir(parents=True, exist_ok=True)
    service = unit_dir / dt.service_name(team)
    service.write_text(dt.render_service(
        team_dir=team, tigerharness_bin=Path("/t"), path_env="/p"))
    dt.template_path(service).write_text(dt.render_drive(
        team_dir=team, program=Path("/c"), tigerharness_bin=Path("/t"),
        path_env="/p", settings=dt.DriveSettings()))
    return service


def _line(task: str, active: str = "active", team: str = "shohoku") -> str:
    return (f"claude-drive-{team}@{task}.service loaded {active} running "
            f"Journal drive for team X, task {task}")


class Systemd:
    """A systemctl runner: answers ``list-units`` with *listed* lines,
    records every call, and fails the verbs or units in *fail*."""

    def __init__(self, listed: list[str] | None = None,
                 fail: dict[str, int] | None = None,
                 raises: Exception | None = None):
        self.listed, self.fail, self.raises = listed or [], fail or {}, raises
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(args))
        if self.raises and args[0] == "list-units":
            raise self.raises
        code = self.fail.get(args[-1], self.fail.get(args[0], 0))
        out = ("\n".join(self.listed) + "\n" if args[0] == "list-units" else
               "ActiveState=inactive\nResult=success\nExecMainStatus=0\n"
               if args[0] == "show" else "")
        return subprocess.CompletedProcess(args, code, out if not code else "",
                                           "boom" if code else "")

    @property
    def started(self) -> list[str]:
        return [c[1] for c in self.calls if c[0] == "start"]


# ---------------------------------------------------------------- names


def test_names() -> None:
    team = Path("/t/Sai Team")
    assert dt.template_name(team) == "claude-drive-sai-team@.service"
    assert dt.drive_pattern(team) == "claude-drive-sai-team@*.service"
    assert dt.drive_unit_name(team, "20261209-x-1a2b3c4d") == (
        "claude-drive-sai-team@20261209-x-1a2b3c4d.service")
    assert dt.drive_unit_name(team, "Old_id.v2") == "claude-drive-sai-team@Old_id.v2.service"
    for bad in ("a b", "a:b", "-a", "é", "a%i", "x" * 240):
        assert dt.drive_unit_name(team, bad) is None, bad
    assert dt.drive_task(team, "claude-drive-sai-team@t-1.service") == "t-1"
    for other in ("claude-drive-sai-team@.service", "claude-drive-sai-team.service",
                  "claude-drive-sai@t.service", "claude-drive-sai-team@t.timer"):
        assert dt.drive_task(team, other) is None, other


def test_template_and_legacy_units(tmp_path: Path) -> None:
    service = tmp_path / SERVICE
    assert dt.template_path(service) == tmp_path / TEMPLATE
    assert dt._drive_unit(service) == service  # no template: a legacy unit
    assert not dt.dispatches(service)  # missing
    service.write_text("ExecStart=/bin/sh -c 'unclosed\n")
    assert not dt.dispatches(service)
    service.write_text("ExecStart=/c/claude -p x\n")
    assert not dt.dispatches(service)
    _units(_team(tmp_path), tmp_path)
    assert dt.dispatches(service) and dt._drive_unit(service) == tmp_path / TEMPLATE


def test_stop_target(tmp_path: Path) -> None:
    assert dt.stop_target(tmp_path / TEMPLATE) == PATTERN
    assert dt.stop_target(tmp_path / SERVICE) == SERVICE


def test_ownership_keeps_the_template_with_its_service(tmp_path: Path) -> None:
    team = _team(tmp_path)
    service = _units(team, tmp_path / "units")
    assert dt.owned_services(team, tmp_path / "units") == [service]
    assert dt.owned_units(team, tmp_path / "units") == [service,
                                                        dt.template_path(service)]


# ---------------------------------------------------------------- install


def test_install_refuses_without_systemctl_on_the_units_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sd, "_is_linux", lambda: True)
    monkeypatch.setattr(dt, "_systemctl_on", lambda path_env: False)
    team = _team(tmp_path)
    claude = tmp_path / "bin" / "claude"
    th = tmp_path / "venv" / "bin" / "tigerharness"
    for exe in (claude, th):
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_text("#!/bin/sh\n")
        exe.chmod(0o755)
    res = dt.install(team, program=claude, tigerharness_bin=th, path_env="/p",
                     unit_dir=tmp_path / "units", runner=Systemd())
    assert not res.ok and "does not find systemctl" in res.messages[0]
    assert not (tmp_path / "units").exists()


def test_systemctl_on_is_a_path_lookup(tmp_path: Path) -> None:
    assert not _REAL_SYSTEMCTL_ON(str(tmp_path))
    exe = tmp_path / "systemctl"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    assert _REAL_SYSTEMCTL_ON(f"/nowhere:{tmp_path}")


# ---------------------------------------------------------------- dispatch


@pytest.fixture
def team(tmp_path: Path) -> Path:
    team = _team(tmp_path)
    _units(team)
    return team


def test_dispatch_starts_one_drive_per_task_up_to_the_setting(
    team: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _journal(team)
    for t in ("t1", "t2", "t3"):
        _task(paths, t)
    board.write_parallel(paths, 2)
    run = Systemd()
    assert dt.dispatch(team, runner=run) == 0
    assert run.calls[0] == ["list-units", "--all", "--plain", "--no-legend",
                            "--no-pager", PATTERN]
    assert run.started == ["claude-drive-shohoku@t1.service",
                           "claude-drive-shohoku@t2.service"]
    assert "2 at once for this team; 0 running before this check; started t1, t2" in (
        capsys.readouterr().out)


def test_dispatch_counts_running_drives_and_skips_their_tasks(
    team: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _journal(team)
    for t in ("t1", "t2", "t3"):
        _task(paths, t)
    board.write_parallel(paths, 2)
    run = Systemd([_line("t1"), _line("gone", "failed"), _line("old", "inactive"),
                   "claude-drive-sai@t2.service loaded active running x", "junk"])
    assert dt.dispatch(team, runner=run) == 0
    assert run.started == ["claude-drive-shohoku@t2.service"]
    run = Systemd([_line("t1"), _line("t2", "activating")])
    assert dt.dispatch(team, runner=run) == 0
    assert run.started == []
    assert "2 running before this check; nothing to start: 2 at work now, so " \
        "the rest wait\n" in capsys.readouterr().out


def test_dispatch_says_why_it_starts_nothing(
    team: Path, capsys: pytest.CaptureFixture[str], sandbox_proc,
) -> None:
    def said(*lines: str) -> str:
        assert dt.dispatch(team, runner=Systemd(list(lines))) == 0
        return capsys.readouterr().out.strip().split("check; ")[1]

    paths = _journal(team)
    assert said() == "nothing to start"
    # Started, and not claimed yet, so the gate still says it is due.
    _task(paths, "t1")
    assert said(_line("t1")) == "nothing to start: each task due has its drive"
    # A task in somebody's hands takes a place too.
    _task(paths, "t2")
    board.write_parallel(paths, 2)
    _task(paths, "held", state=State.IN_PROGRESS,
          owner=sandbox_proc.other(pid=9004242))
    assert said(_line("t1")) == (
        "nothing to start: 2 at work now, so the rest wait")
    ds.write_limit(1)
    lease = ds.take(Path("/other"), "claude-drive-other@x.service")
    try:
        assert said() == "none started"
    finally:
        lease.release()


def test_dispatch_on_a_login_that_takes_one_job_at_a_time(
        team: Path, monkeypatch, tmp_path, capsys) -> None:
    from dataclasses import replace as with_

    from tigerharness import one_login, vendors

    vendor = with_(vendors.of_drives(team), login=lambda: tmp_path / "login")
    monkeypatch.setattr(vendors, "of_drives", lambda team: vendor)
    monkeypatch.setattr(one_login, "_ours", lambda pid: False)
    paths = _journal(team)
    for tid in ("a", "b"):
        _task(paths, tid)
    board.write_parallel(paths, 2)
    systemd = Systemd()
    with one_login.take(vendor, "a question"):
        assert dt.dispatch(team, runner=systemd) == 0
    assert systemd.started == []
    assert "and a question (pid" in capsys.readouterr().out
    assert dt.dispatch(team, runner=systemd) == 0
    assert len(systemd.started) == 1
    assert "one job at a time on one login; the rest wait" in (
        capsys.readouterr().out)
    # One task, and nobody has the login: nothing to say.
    board.write_parallel(paths, 1)
    assert dt.dispatch(team, runner=systemd) == 0
    assert len(systemd.started) == 2
    assert "one login" not in capsys.readouterr().out


def test_dispatch_with_the_default_is_one_at_a_time(team: Path) -> None:
    paths = _journal(team)
    _task(paths, "t1")
    _task(paths, "t2")
    run = Systemd()
    assert dt.dispatch(team, runner=run) == 0
    assert run.started == ["claude-drive-shohoku@t1.service"]


def test_dispatch_resumes_a_crashed_task_first(team: Path, sandbox_proc) -> None:
    paths = _journal(team)
    _task(paths, "p")
    dead = sandbox_proc.other(9005151)
    sandbox_proc.kill(9005151)
    _task(paths, "c", state=State.IN_PROGRESS, owner=dead)
    run = Systemd()
    assert dt.dispatch(team, runner=run) == 0
    assert run.started == ["claude-drive-shohoku@c.service"]


def test_dispatch_never_starts_more_than_the_free_slots(
    team: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _journal(team)
    for t in ("t1", "t2", "t3"):
        _task(paths, t)
    board.write_parallel(paths, 3)
    ds.write_limit(2)
    lease = ds.take(Path("/other"), "claude-drive-other@x.service")
    try:
        run = Systemd()
        assert dt.dispatch(team, runner=run) == 0
    finally:
        lease.release()
    assert run.started == ["claude-drive-shohoku@t1.service"]
    assert "3 due, 1 drive slot(s) free on this computer" in capsys.readouterr().out


def test_dispatch_with_broken_slots(team: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _task(_journal(team), "t1")
    ds.limit_file().parent.mkdir(parents=True, exist_ok=True)
    ds.limit_file().write_text("{")
    run = Systemd()
    assert dt.dispatch(team, runner=run) == dt.SLOT_ERROR_EXIT
    assert run.started == [] and "no drive started" in capsys.readouterr().err


def test_dispatch_needs_no_slot_when_nothing_is_due(team: Path) -> None:
    ds.limit_file().parent.mkdir(parents=True, exist_ok=True)
    ds.limit_file().write_text("{")
    assert dt.dispatch(team, runner=Systemd()) == 0


def test_dispatch_says_when_a_start_fails(team: Path, capsys: pytest.CaptureFixture[str]) -> None:
    paths = _journal(team)
    _task(paths, "t1")
    _task(paths, "t2")
    board.write_parallel(paths, 2)
    run = Systemd(fail={"claude-drive-shohoku@t1.service": 1})
    assert dt.dispatch(team, runner=run) == dt.DISPATCH_FAILED_EXIT
    assert run.started == ["claude-drive-shohoku@t1.service",
                           "claude-drive-shohoku@t2.service"]
    captured = capsys.readouterr()
    assert "systemctl --user start claude-drive-shohoku@t1.service failed" in captured.err
    assert "started t2" in captured.out
    run = Systemd(fail={"start": 1})
    assert dt.dispatch(team, runner=run) == dt.DISPATCH_FAILED_EXIT
    assert "none started" in capsys.readouterr().out


@pytest.mark.parametrize("run", [Systemd(fail={"list-units": 1}),
                                 Systemd(raises=OSError("no bus"))])
def test_dispatch_fails_when_it_cannot_count_the_drives(
    team: Path, run: Systemd, capsys: pytest.CaptureFixture[str],
) -> None:
    _task(_journal(team), "t1")
    assert dt.dispatch(team, runner=run) == dt.DISPATCH_FAILED_EXIT
    assert run.started == [] and "list-units" in capsys.readouterr().err


def test_dispatch_fails_on_a_broken_setting(team: Path, capsys: pytest.CaptureFixture[str]) -> None:
    paths = _journal(team)
    _task(paths, "t1")
    (paths.root / "board.json").write_text("{")
    run = Systemd()
    assert dt.dispatch(team, runner=run) == dt.DISPATCH_FAILED_EXIT
    assert run.calls == [] and "not JSON" in capsys.readouterr().err


def test_dispatch_fails_on_an_unreadable_journal(
    team: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import importlib
    sweep_mod = importlib.import_module("tigerharness.journal.sweep")

    def boom(paths, **kw):
        raise PermissionError("denied")
    monkeypatch.setattr(sweep_mod, "sweep", boom)
    assert dt.dispatch(team, runner=Systemd()) == dt.DISPATCH_FAILED_EXIT


def test_dispatch_leaves_out_a_task_no_unit_can_name(
    team: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _journal(team)
    _task(paths, "a@b")
    _task(paths, "t2")
    run = Systemd()
    assert dt.dispatch(team, runner=run) == dt.DISPATCH_FAILED_EXIT
    # It took no drive from the task after it.
    assert run.started == ["claude-drive-shohoku@t2.service"]
    assert "task a@b is due, but its id cannot name a unit" in capsys.readouterr().err


def test_dispatch_cli(team: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = []
    monkeypatch.setattr(dt, "dispatch",
                        lambda t, drives: seen.append((t, drives)) or 7)
    assert dt.main(["dispatch", "--team-dir", str(team)]) == 7
    assert dt.main(["dispatch", "--team-dir", str(team), "--drives",
                    "off"]) == 7
    assert seen == [(team, "backup"), (team, "off")]


# ---------------------------------------------------------------- remove


def test_remove_stops_every_drive_and_deletes_the_template(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(dt.INSIDE_ENV, raising=False)
    team = _team(tmp_path)
    units = tmp_path / "units"
    service = _units(team, units)
    (units / "claude-drive-shohoku.timer").write_text("[Timer]\n")
    run = Systemd()
    res = dt.remove(team, unit_dir=units, runner=run)
    assert res.ok
    assert [c for c in run.calls if c[0] == "stop"] == [
        ["stop", "claude-drive-shohoku.timer"], ["stop", SERVICE], ["stop", PATTERN]]
    assert ["disable", TEMPLATE] not in run.calls
    assert not service.exists() and not (units / TEMPLATE).exists()
    assert f"removed {units / TEMPLATE}" in res.messages


def test_remove_keeps_everything_when_a_drive_will_not_stop(tmp_path: Path) -> None:
    team = _team(tmp_path)
    units = tmp_path / "units"
    service = _units(team, units)
    res = dt.remove(team, unit_dir=units, runner=Systemd(fail={PATTERN: 1}))
    assert not res.ok and service.exists() and (units / TEMPLATE).exists()
    assert any("kept" in m for m in res.messages)


def test_remove_refuses_in_a_drive_or_a_worker(tmp_path: Path,
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """Either marker, whatever unit it names: a drive of this team (whose
    own unit it would stop), another team's, a worker (T3)."""
    team = _team(tmp_path)
    units = tmp_path / "units"
    service = _units(team, units)
    for marker, unit in ((dt.INSIDE_ENV, "claude-drive-shohoku@t1.service"),
                         (dt.INSIDE_ENV, "claude-drive-sai@t1.service"),
                         ("TIGERHARNESS_WORKER_UNIT", "claude-worker-shohoku.service")):
        monkeypatch.setenv(marker, unit)
        run = Systemd()
        res = dt.remove(team, unit_dir=units, runner=run)
        assert not res.ok and f"runs by itself ({marker} is set" in res.messages[0]
        assert unit not in res.messages[0]  # the value is no message's
        assert run.calls == [] and service.exists()
        monkeypatch.delenv(marker)


# ---------------------------------------------------------------- status


def _status(team: Path, run: Systemd) -> str:
    return "\n".join(dt.status(team, runner=run).messages)


def test_status_shows_the_check_the_drives_and_the_setting(team: Path) -> None:
    board.write_parallel(_journal(team), 2)
    text = _status(team, Systemd([_line("t1"), _line("t2", "failed")]))
    assert "last check:" in text and "last drive:" not in text
    assert "drives:       1 running: t1" in text
    assert "failed:       t2 (`systemctl --user status claude-drive-shohoku@<task-id>`" in text
    assert "parallel:     2 tasks at once (set;" in text
    assert "predates" not in text


def test_status_with_no_drives_and_the_default(team: Path) -> None:
    text = _status(team, Systemd())
    assert "drives:       0 running\n" in text + "\n" and "failed:" not in text
    assert "parallel:     1 task at once (the default;" in text


def test_status_when_drives_cannot_be_listed_or_the_setting_is_broken(team: Path) -> None:
    (_journal(team).root / "board.json").write_text("{")
    text = _status(team, Systemd(fail={"list-units": 1}))
    assert "drives:       cannot be listed: systemctl --user list-units failed" in text
    assert "parallel:     cannot be used, so no drive starts:" in text


def test_status_of_a_unit_from_before_parallel_drives(tmp_path: Path) -> None:
    team = _team(tmp_path)
    service = sd.default_unit_dir() / SERVICE
    service.parent.mkdir(parents=True, exist_ok=True)
    service.write_text(f"[Service]\nWorkingDirectory={team}\nExecStart=/c -p x\n")
    text = _status(team, Systemd())
    assert "last drive:" in text and "predates parallel drives" in text
    assert "drives:       0 running" not in text


# ---------------------------------------------------------------- report


def _failed(**kw: str) -> dict[str, str]:
    env = {"SERVICE_RESULT": "exit-code", "EXIT_CODE": "exited", "EXIT_STATUS": "1"}
    env.update(kw)
    return env


class Notes:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def __call__(self) -> "Notes":
        return self

    def dm_text(self, text: str) -> bool:
        self.sent.append(text)
        return True


def test_a_failed_check_has_its_own_key(team: Path) -> None:
    notes = Notes()
    res = dt.report(team, env=_failed(), now=1000.0, notifier=notes)
    assert res.ok and res.messages == [
        "check failed (dispatch:exit-code:1); the Operator was told"]
    assert notes.sent[0].startswith(
        "Shohoku: some work may not have started, because the check for work "
        "did not end cleanly (result exit-code, exit 1).\nLogs: ")
    # A drive failing the same way the same day is still reported.
    drive = _failed(TIGERHARNESS_DRIVE_UNIT="claude-drive-shohoku@t1.service")
    res = dt.report(team, env=drive, now=1001.0, notifier=notes)
    assert res.messages == [
        "drive failed (exit-code:1:t1); the Operator was told"]
    assert "a drive failed: t1\nFailed (exit 1)." in notes.sent[1]
    assert "journalctl --user -u claude-drive-shohoku@t1 -n 50" in notes.sent[1]
    assert not list((team / "journal").glob(".*.tmp"))


def test_a_check_and_a_drive_that_went_well_are_told_apart(team: Path) -> None:
    ended = {"SERVICE_RESULT": "success", "EXIT_CODE": "exited", "EXIT_STATUS": "0"}
    for unit, what in (("claude-drive-shohoku@t1.service", "drive"),
                       (SERVICE, "check")):
        res = dt.report(team, env={**ended, dt.INSIDE_ENV: unit})
        assert res.messages == [f"{what} ended: success"]
    # A unit from before parallel drives runs claude itself.
    service = sd.default_unit_dir() / SERVICE
    service.write_text(f"[Service]\nWorkingDirectory={team}\nExecStart=/c -p x\n")
    res = dt.report(team, env={**ended, dt.INSIDE_ENV: SERVICE})
    assert res.messages == ["drive ended: success"]


def test_a_check_with_broken_slots_says_why(team: Path) -> None:
    ds.limit_file().parent.mkdir(parents=True, exist_ok=True)
    ds.limit_file().write_text("{")
    notes = Notes()
    dt.report(team, env=_failed(EXIT_STATUS="254"), now=1000.0, notifier=notes)
    assert "the drive slots cannot be used" in notes.sent[0]


def test_a_gate_failed_on_a_broken_setting_says_so(team: Path) -> None:
    # Not `gate:unknown` ("the same check passes when run here"): the
    # check fails here too, and the note names the file.
    (_journal(team).root / "board.json").write_text("{")
    notes = Notes()
    res = dt.report(team, env={"SERVICE_RESULT": "exit-code",
                               dt.INSIDE_ENV: SERVICE},
                    now=1000.0, notifier=notes)
    assert "check failed (gate:board)" in res.messages[0]
    assert "board.json is not JSON" in notes.sent[0]
    assert "passes when run here" not in notes.sent[0]


class SlowNotes(Notes):
    """A Slack round trip that takes a moment, so reports overlap."""

    def dm_text(self, text: str) -> bool:
        time.sleep(0.2)
        return super().dm_text(text)


def test_drives_failing_together_keep_each_others_record(team: Path) -> None:
    # Each drive's ExecStopPost runs report at once; the record's lock
    # makes the second read the first's record before it writes its own.
    _journal(team)
    notes = SlowNotes()
    envs = [_failed(TIGERHARNESS_DRIVE_UNIT=f"claude-drive-shohoku@t{n}.service")
            for n in range(3)]
    threads = [threading.Thread(target=dt.report, args=(team,),
                                kwargs={"env": env, "now": 1000.0,
                                        "notifier": notes})
               for env in envs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(notes.sent) == 3
    assert set(dt._read_state(team)) == {f"exit-code:1:t{n}" for n in range(3)}


def test_a_report_without_its_lock_still_tells(team: Path, monkeypatch,
                                               caplog) -> None:
    from tigerharness.journal import lock

    @contextlib.contextmanager
    def stuck(paths):
        raise lock.TaskLockTimeout("locked")
        yield  # pragma: no cover

    monkeypatch.setattr(lock, "report_lock", stuck)
    notes = Notes()
    with caplog.at_level("WARNING", logger="tigerharness.drive_timer"):
        res = dt.report(team, env=_failed(), now=1000.0, notifier=notes)
    assert res.ok and len(notes.sent) == 1
    assert "sending without the record's lock: locked" in caplog.text


def _installed(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    """A team with all four units installed; returns team, units, claude, th."""
    team = _team(tmp_path)
    claude = tmp_path / "bin" / "claude"
    th = tmp_path / "venv" / "bin" / "tigerharness"
    for exe in (claude, th):
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_text("#!/bin/sh\n")
        exe.chmod(0o755)
    units = tmp_path / "units"
    res = dt.install(team, program=claude, tigerharness_bin=th,
                     path_env="/p", unit_dir=units, runner=Systemd())
    assert res.ok, res.messages
    return team, units, claude, th


@pytest.mark.parametrize("force", [False, True])
def test_reinstall_without_the_template_never_takes_sh_for_claude(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, force: bool,
) -> None:
    monkeypatch.setattr(sd, "_is_linux", lambda: True)
    team, units, _, th = _installed(tmp_path)
    (units / TEMPLATE).unlink()
    before = (units / SERVICE).read_text()
    res = dt.install(team, tigerharness_bin=th, path_env="/p", unit_dir=units,
                     runner=Systemd(), force=force)
    assert not res.ok
    assert f"its drive template {TEMPLATE} is missing" in res.messages[0]
    assert "drive-timer remove" in res.messages[0]
    assert not (units / TEMPLATE).exists()
    assert (units / SERVICE).read_text() == before


def test_status_says_the_template_is_missing(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(sd, "_is_linux", lambda: True)
    team, units, _, _ = _installed(tmp_path)
    monkeypatch.setattr(sd, "default_unit_dir", lambda: units)
    (units / TEMPLATE).unlink()
    text = _status(team, Systemd())
    assert f"drives:       {TEMPLATE} is missing, so no drive can start" in text
    assert "predates" not in text
