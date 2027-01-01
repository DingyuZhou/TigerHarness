"""``journal stop``, ``resume`` and ``abort --now``: stop a task the board
has started, and let it go on (docs/journal.md, "Stopping a task").

No test ends a real process: ``systemctl`` is the suite's recorder, or
one here that ends a process of the fake ``/proc`` tree."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from tests.journal.test_cli import _note, _seed, _seed_workflow
from tigerharness import drive_feed
from tigerharness import systemd as sd
from tigerharness.vendors.claude.setup import STOP_CHECK_HOOK
from tigerharness.journal import deps
from tigerharness.journal.cli import main
from tigerharness.journal.lock import task_lock
from tigerharness.journal.models import JournalModelError, State, Status
from tigerharness.journal.owner import runs_in_unit
from tigerharness.journal.paths import JournalPaths
from tigerharness.journal.sweep import is_paused, sweep

ASKED = "2026-12-09T08:00:00Z"
UNIT = "claude-drive-tigers@t1.service"


@pytest.fixture
def team(tmp_path: Path) -> Path:
    root = tmp_path / "Tigers"
    (root / "configs").mkdir(parents=True)
    (root / "configs" / "personas.yaml").write_text("personas: []\n")
    return root


@pytest.fixture
def paths(team: Path) -> JournalPaths:
    return JournalPaths(root=team / "journal")


def _run(paths: JournalPaths, *argv: str) -> int:
    return main(["--journal-dir", str(paths.root), *argv])


def _status(paths: JournalPaths, task: str = "t1") -> Status:
    status = deps.load(paths, task)
    assert status is not None
    return status


def _held(paths: JournalPaths, owner, **over) -> None:
    """t1, claimed by *owner*."""
    _seed(paths, "t1", **{"state": State.IN_PROGRESS, "session_ref": "held",
                          "sessions": 1, "owner": owner, **over})


@pytest.fixture
def drive(sandbox_proc, monkeypatch):
    """A live drive of t1 in its own unit, and a ``systemctl`` whose
    ``stop`` of that unit ends it. ``drive.calls`` holds what was asked of
    ``systemctl``; ``drive.on_stop`` runs while the drive still lives."""
    class Drive:
        owner = sandbox_proc.other(pid=9004242, unit=UNIT)
        calls: list[list[str]] = []
        dies = True
        code = 0
        error: Exception | None = None

        @staticmethod
        def on_stop() -> None: ...

        @staticmethod
        def revive() -> None:
            sandbox_proc.other(pid=9004242, unit=UNIT)

    live = Drive()
    live.calls = []

    def systemctl(args, timeout=0):
        live.calls.append([*args, timeout] if timeout else list(args))
        if args[0] == "stop":
            live.on_stop()
            if live.dies:
                sandbox_proc.kill(9004242)
            if live.error:
                raise live.error
        return subprocess.CompletedProcess(args, live.code, "", "no bus\n")
    monkeypatch.setattr(sd, "_systemctl", systemctl)
    return live


class TestStopAsks:
    """A session is on the task: it is asked to stop, and lets go itself."""

    def test_the_session_keeps_the_task_until_it_lets_go(
        self, paths, sandbox_proc, capsys,
    ):
        owner = sandbox_proc.other()
        _held(paths, owner)
        assert _run(paths, "stop", "t1") == 0
        out = capsys.readouterr().out
        assert out.startswith('Stopping t1 "Task t1".')
        assert "tigerharness journal resume t1" in out
        assert "this one" not in out
        status = _status(paths)
        assert status.state is State.IN_PROGRESS and status.owner == owner
        assert status.session_ref == "held"
        assert status.stop_asked == status.updated_at
        assert "asked to stop this task" in paths.progress_md("t1").read_text()
        result = sweep(paths)
        assert [s.id for s in result.in_progress_busy] == ["t1"]
        assert result.paused == []

    def test_a_drive_can_be_ended_right_now(self, paths, drive, capsys):
        _held(paths, drive.owner)
        assert _run(paths, "stop", "t1") == 0
        out = capsys.readouterr().out
        assert "tigerharness journal stop t1 --now" in out
        assert "--force" not in out
        assert drive.calls == []

    def test_a_persons_session_has_another_way_out(
        self, paths, sandbox_proc, capsys,
    ):
        """It may have moved on, and so never hear of the stop; --now
        would be refused."""
        _held(paths, sandbox_proc.other())
        assert _run(paths, "stop", "t1") == 0
        out = capsys.readouterr().out
        assert "--now" not in out
        assert "tigerharness journal release t1 --force" in out
        assert _run(paths, "release", "t1", "--force") == 0
        assert _status(paths).state is State.PAUSED

    def test_a_team_without_the_stop_check(
        self, team, paths, sandbox_proc, capsys,
    ):
        _held(paths, sandbox_proc.other())
        assert _run(paths, "stop", "t1") == 0
        assert "This team has no stop check yet" in capsys.readouterr().out
        hook = team / STOP_CHECK_HOOK
        hook.parent.mkdir(parents=True)
        hook.write_text("")
        assert _run(paths, "stop", "t1") == 0
        assert "stop check" not in capsys.readouterr().out

    def test_a_second_stop_changes_nothing(self, paths, sandbox_proc, capsys):
        _held(paths, sandbox_proc.other(), stop_asked=ASKED)
        before = paths.status_json("t1").read_bytes()
        assert _run(paths, "stop", "t1") == 0
        assert capsys.readouterr().out.startswith("Stopping t1")
        assert paths.status_json("t1").read_bytes() == before
        assert not paths.progress_md("t1").exists()

    def test_the_session_on_it_is_told_what_to_do(
        self, paths, sandbox_proc, capsys,
    ):
        """"Stop this", said in the very session that works the task."""
        _held(paths, sandbox_proc.me())
        assert _run(paths, "stop", "t1") == 0
        out = capsys.readouterr().out
        assert out.startswith("Stopping t1")
        assert "That session is this one. STOP:" in out
        assert "tigerharness journal release t1" in out
        assert "--now" not in out and "--force" not in out

    def test_an_owner_that_cannot_be_checked_is_asked(
        self, paths, sandbox_proc,
    ):
        _held(paths, sandbox_proc.other())
        sandbox_proc.set_pidns("pid:[1]")
        assert _run(paths, "stop", "t1") == 0
        assert _status(paths).stop_asked
        # It may still run, so it is being stopped, not yet paused.
        result = sweep(paths)
        assert [s.id for s in result.in_progress_busy] == ["t1"]
        assert result.paused == []

    def test_the_drives_own_release_parks_it(
        self, paths, sandbox_proc, capsys,
    ):
        """What the drive runs for any work it leaves unfinished."""
        _held(paths, sandbox_proc.me(), stop_asked=ASKED)
        assert _run(paths, "release", "t1", "--next-action", "step 3") == 0
        out = capsys.readouterr().out
        assert "is now paused" in out
        assert "tigerharness journal resume t1" in out
        assert "Send no DM: whoever stopped it knows." in out
        status = _status(paths)
        assert status.state is State.PAUSED
        assert status.next_action == "step 3"
        assert (status.owner, status.session_ref, status.stop_asked) == (
            None, None, None)

    @pytest.mark.parametrize("state", ["done", "blocked", "needs_input"])
    def test_a_release_that_ends_the_task_stands(
        self, paths, sandbox_proc, tmp_path, state,
    ):
        _held(paths, sandbox_proc.me(), stop_asked=ASKED)
        extra = (["--question", _note(tmp_path)]
                 if state == "needs_input" else [])
        assert _run(paths, "release", "t1", "--state", state, *extra) == 0
        status = _status(paths)
        assert status.state.value == state and status.stop_asked is None

    def test_a_drive_that_lost_track_hears_of_it(
        self, paths, sandbox_proc, tmp_path, capsys,
    ):
        _held(paths, sandbox_proc.me(), stop_asked=ASKED)
        for argv in (["claim", "t1"],
                     ["step-done", "--task", "t1", "--step", "review",
                      "--output", _note(tmp_path)]):
            assert _run(paths, *argv) == 0
            out = capsys.readouterr().out
            assert "STOP: the Operator asked to stop t1." in out
            assert "tigerharness journal release t1" in out
        assert _status(paths).stop_asked == ASKED  # step-done kept it

    def test_json_output_stays_json(
        self, paths, sandbox_proc, tmp_path, capsys,
    ):
        _held(paths, sandbox_proc.me(), stop_asked=ASKED)
        assert _run(paths, "claim", "t1", "--format", "json") == 0
        assert json.loads(capsys.readouterr().out)["already_held"] is True

    def test_a_drive_that_died_first_leaves_it_paused(
        self, paths, sandbox_proc, capsys,
    ):
        """The session ended (a crash, its four hours) without letting
        go: nothing takes the task over, though nothing wrote paused."""
        _held(paths, sandbox_proc.other(), stop_asked=ASKED)
        sandbox_proc.kill(9004242)
        result = sweep(paths)
        assert [s.id for s in result.paused] == ["t1"]
        assert result.actionable() == [] and result.picks(5) == []
        before = paths.status_json("t1").read_bytes()
        assert _run(paths, "claim", "t1") == 1
        assert "task t1 is paused" in capsys.readouterr().err
        assert paths.status_json("t1").read_bytes() == before
        # And a resume lets it go on.
        assert _run(paths, "resume", "t1") == 0
        assert [s.id for s in sweep(paths).actionable()] == ["t1"]


class TestStopPauses:
    """No session is on the task: it is paused at once."""

    @pytest.mark.parametrize("now", [[], ["--now"]])
    @pytest.mark.parametrize("over", [
        {}, {"state": State.IN_PROGRESS, "sessions": 2},
        {"state": State.IN_PROGRESS, "session_ref": "old", "sessions": 1},
        {"state": State.IN_PROGRESS, "session_ref": "old", "sessions": 1,
         "stop_asked": ASKED},
    ], ids=["pending", "idle", "crashed", "crashed after a stop"])
    def test_paused(self, paths, over, now, capsys, sandbox_systemd_user):
        _seed(paths, "t1", next_action="keep me", **over)
        assert _run(paths, "stop", "t1", *now) == 0
        out = capsys.readouterr().out
        assert out == ('Paused: t1 "Task t1".\n'
                       "No drive works on it until you resume it: "
                       "tigerharness journal resume t1\n")
        status = _status(paths)
        assert status.state is State.PAUSED
        assert status.next_action == "keep me"
        assert (status.session_ref, status.stop_asked) == (None, None)
        assert paths.task_dir("t1").is_dir()  # still in active/
        assert "paused" in paths.progress_md("t1").read_text()
        assert sandbox_systemd_user == []

    def test_again_says_so_and_changes_nothing(self, paths, capsys):
        _seed(paths, "t1", state=State.PAUSED, sessions=1)
        before = paths.status_json("t1").read_bytes()
        assert _run(paths, "stop", "t1") == 0
        assert capsys.readouterr().out.startswith("Paused already: t1")
        assert paths.status_json("t1").read_bytes() == before
        assert not paths.progress_md("t1").exists()

    def test_a_drive_about_to_claim_it_is_refused(self, paths, capsys):
        _seed(paths, "t1")
        assert _run(paths, "stop", "t1") == 0
        capsys.readouterr()
        assert _run(paths, "claim", "t1") == 1
        err = capsys.readouterr().err
        assert "task t1 is paused" in err
        assert "tigerharness journal resume t1" in err
        assert _status(paths).sessions == 0

    def test_other_tasks_go_on(self, paths):
        _seed(paths, "t1")
        _seed(paths, "t2")
        assert _run(paths, "stop", "t1") == 0
        result = sweep(paths)
        assert [s.id for s in result.actionable()] == ["t2"]
        assert "1 paused" in result.to_summary()

    @pytest.mark.parametrize("state, said", [
        (State.DONE, "already finished"), (State.BLOCKED, "blocked already"),
        (State.NEEDS_INPUT, "waiting for your answer already"),
    ])
    def test_nothing_to_stop(self, paths, state, said, capsys):
        _seed(paths, "t1", state=state)
        before = paths.status_json("t1").read_bytes()
        assert _run(paths, "stop", "t1", "--now") == 1
        err = capsys.readouterr().err
        assert err.startswith('error: nothing to stop: t1 "Task t1" is ')
        assert said in err
        assert paths.status_json("t1").read_bytes() == before

    def test_a_half_moved_task_is_not_copied(self, paths, capsys):
        """`journal answer`, killed between its write and its move."""
        _seed(paths, "t1", state=State.IN_PROGRESS, sessions=1)
        shutil.move(paths.active / "t1", paths.needs_input / "t1")
        assert _run(paths, "stop", "t1") == 1
        err = capsys.readouterr().err
        assert f"its folder is not in {paths.active}" in err
        assert "`tigerharness journal answer t1 --say ...` does that" in err
        assert not (paths.active / "t1").exists()

    def test_a_finished_task_already_put_away(self, paths, capsys):
        _seed(paths, "t1", state=State.DONE)
        paths.archive("t1")
        assert _run(paths, "stop", "t1") == 1
        assert "already finished" in capsys.readouterr().err

    def test_a_workflow_task_is_refused(self, paths, capsys):
        _seed_workflow(paths, "wf1")
        assert _run(paths, "stop", "wf1") == 1
        assert "refusing to stop" in capsys.readouterr().err

    @pytest.mark.parametrize("task, said", [
        ("nope", "no task with id 'nope'"), ("../x", "unsafe task id"),
    ])
    def test_no_such_task(self, paths, task, said, capsys):
        paths.ensure()
        assert _run(paths, "stop", task) == 1
        assert said in capsys.readouterr().err

    def test_an_unreadable_task(self, paths, capsys):
        _seed(paths, "t1")
        paths.status_json("t1").write_text("{")
        assert _run(paths, "stop", "t1") == 1
        assert "cannot be read or is invalid" in capsys.readouterr().err

    def test_a_progress_log_that_cannot_be_written(self, paths):
        _seed(paths, "t1")
        paths.progress_md("t1").mkdir()
        assert _run(paths, "stop", "t1") == 0
        assert _status(paths).state is State.PAUSED

    def test_after_lists_it_as_paused(self, paths):
        """A task waiting for a paused one waits on."""
        _seed(paths, "t1")
        _seed(paths, "t2", after=["t1"])
        assert _run(paths, "stop", "t1") == 0
        assert sweep(paths).waits == {"t2": [("t1", "paused")]}


class TestStopNow:
    def test_ends_that_drive_and_pauses(self, paths, drive, capsys):
        _held(paths, drive.owner, next_action="step 2")
        seen: list[Status] = []
        drive.on_stop = lambda: seen.append(_status(paths))
        assert _run(paths, "stop", "t1", "--now") == 0
        out = capsys.readouterr().out
        assert out.startswith('Paused: t1 "Task t1".')
        assert "uncommitted edits included" in out
        assert "tigerharness journal resume t1" in out
        # Only its own unit, with more patience than a drive that ignores
        # the stop signal needs.
        assert drive.calls == [["stop", UNIT, 150.0],
                               ["reset-failed", UNIT, 150.0]]
        # While it ended, the board said the truth, and the drive's own
        # report could tell it was asked for.
        assert seen[0].state is State.IN_PROGRESS and seen[0].stop_asked
        status = _status(paths)
        assert status.state is State.PAUSED and status.owner is None
        assert status.next_action.startswith("cut off mid-step")
        assert status.next_action.endswith("Its note from before: step 2")
        assert "ended mid-step" in paths.progress_md("t1").read_text()

    def test_no_journal_command_is_halfway(self, paths, drive):
        """The session is ended while the task's lock is held, so none of
        its journal commands can be in the middle of a change."""
        _held(paths, drive.owner)
        taken: list[bool] = []

        def probe():
            try:
                with task_lock(paths, "t1", wait_s=0):
                    taken.append(True)
            except Exception:
                taken.append(False)
        drive.on_stop = probe
        assert _run(paths, "stop", "t1", "--now") == 0
        assert taken == [False]
        assert _status(paths).next_action.endswith("progress.md")

    def test_twice_notes_it_once(self, paths, drive):
        _held(paths, drive.owner, next_action="step 2")
        assert _run(paths, "stop", "t1", "--now") == 0
        note = _status(paths).next_action
        _held(paths, drive.owner, next_action=note)
        drive.calls.clear()
        # (the fake drive is gone, so bring one back under the same pid)
        drive.revive()
        assert _run(paths, "stop", "t1", "--now") == 0
        assert drive.calls and _status(paths).next_action == note

    def test_after_a_polite_stop(self, paths, drive):
        _held(paths, drive.owner, stop_asked=ASKED)
        assert _run(paths, "stop", "t1", "--now") == 0
        assert _status(paths).state is State.PAUSED

    def test_a_drive_that_ended_meanwhile(self, paths, drive, capsys):
        """systemctl has nothing to stop, and nothing is left running."""
        _held(paths, drive.owner)
        drive.code = 5
        assert _run(paths, "stop", "t1", "--now") == 0
        assert _status(paths).state is State.PAUSED

    @pytest.mark.parametrize("code, error, said", [
        (1, None, "failed (exit 1): no bus"),
        (0, None, "it still runs (pid 9004242 (claude))"),
        (0, subprocess.TimeoutExpired("systemctl", 150), "timed out"),
        (0, FileNotFoundError("systemctl"), "could not run"),
    ])
    def test_a_drive_that_will_not_end(
        self, paths, drive, capsys, code, error, said,
    ):
        _held(paths, drive.owner)
        drive.dies, drive.code, drive.error = False, code, error
        assert _run(paths, "stop", "t1", "--now") == 1
        err = capsys.readouterr().err
        assert 'error: not stopped: t1 "Task t1"' in err and said in err
        status = _status(paths)
        assert status.state is State.IN_PROGRESS
        assert status.owner == drive.owner and status.stop_asked
        assert [s.id for s in sweep(paths).in_progress_busy] == ["t1"]
        # Once it does end, the task is paused, and a retry says so.
        drive.dies, drive.code, drive.error = True, 0, None
        assert _run(paths, "stop", "t1", "--now") == 0
        assert _status(paths).state is State.PAUSED

    @pytest.mark.parametrize("unit", [
        None, "claude-drive-tigers@t2.service", "claude-drive-tigers.service",
        "vscode.service",
    ])
    def test_a_session_the_board_did_not_start(
        self, paths, sandbox_proc, sandbox_systemd_user, unit, capsys,
    ):
        """A terminal, VS Code or the phone: its process may be doing
        other work, so it is never ended."""
        owner = sandbox_proc.other(unit=unit)
        _held(paths, owner)
        assert _run(paths, "stop", "t1", "--now") == 1
        err = capsys.readouterr().err
        assert "was not started by the drive timer" in err
        assert "It has been asked to stop instead" in err
        assert "`tigerharness journal stop t1`" not in err  # just tried
        assert sandbox_systemd_user == []
        status = _status(paths)
        assert status.stop_asked and status.owner == owner
        # And the way out it names works.
        assert "`tigerharness journal release t1 --force` pauses" in err
        assert _run(paths, "release", "t1", "--force") == 0
        assert _status(paths).state is State.PAUSED

    def test_a_journal_outside_a_team(
        self, tmp_path, sandbox_proc, sandbox_systemd_user, capsys,
    ):
        paths = JournalPaths(root=tmp_path / "journal")
        _held(paths, sandbox_proc.other(unit=UNIT))
        assert _run(paths, "stop", "t1", "--now") == 1
        assert _run(paths, "stop", "t1") == 0
        assert "stop check" not in capsys.readouterr().out
        assert sandbox_systemd_user == []

    def test_never_itself(
        self, paths, sandbox_proc, sandbox_systemd_user, capsys,
    ):
        _held(paths, sandbox_proc.me())
        assert _run(paths, "stop", "t1", "--now") == 1
        assert "cannot end itself" in capsys.readouterr().err
        assert sandbox_systemd_user == []
        # Its release pauses the task, as the message says.
        assert _run(paths, "release", "t1") == 0
        assert _status(paths).state is State.PAUSED

    def test_not_from_inside_that_drive(
        self, paths, drive, monkeypatch, capsys,
    ):
        """Another agent the drive started (codex, say)."""
        _held(paths, drive.owner)
        monkeypatch.setenv("TIGERHARNESS_DRIVE_UNIT", UNIT)
        assert _run(paths, "stop", "t1", "--now") == 1
        assert "inside the drive working on it" in capsys.readouterr().err
        assert drive.calls == []


class TestRunsInUnit:
    def test_only_a_live_process_of_exactly_that_unit(self, sandbox_proc):
        owner = sandbox_proc.other(unit=UNIT)
        assert runs_in_unit(owner, UNIT)
        assert not runs_in_unit(owner, "t1.service")
        assert not runs_in_unit(owner, UNIT.replace("t1", "t"))
        sandbox_proc.other(starttime=701)  # the pid, reused
        assert not runs_in_unit(owner, UNIT)
        sandbox_proc.kill(9004242)
        assert not runs_in_unit(owner, UNIT)


class TestResume:
    @pytest.mark.parametrize("sessions, state", [
        (0, State.PENDING), (2, State.IN_PROGRESS)])
    def test_back_in_the_queue(self, paths, sessions, state, capsys):
        _seed(paths, "t1", state=State.PAUSED, sessions=sessions,
              next_action="step 3")
        assert _run(paths, "resume", "t1") == 0
        out = capsys.readouterr().out
        assert out.startswith('Resumed: t1 "Task t1".')
        assert "tigerharness journal stop t1" in out
        status = _status(paths)
        assert status.state is state and status.next_action == "step 3"
        assert status.max_sessions == 5
        assert [s.id for s in sweep(paths).actionable()] == ["t1"]
        log = paths.progress_md("t1").read_text()
        assert log.endswith("resumed this task (`journal resume`)\n")

    def test_it_says_who_resumed_it(self, paths, sandbox_proc):
        _seed(paths, "t1", state=State.PAUSED)
        assert _run(paths, "resume", "t1", "--by",
                    "the helpers check  (issue #3)") == 0
        log = paths.progress_md("t1").read_text()
        assert log.endswith("the helpers check (issue #3) resumed this task "
                            "(`journal resume`)\n")
        assert "the Operator" not in log
        _held(paths, sandbox_proc.other(), stop_asked=ASKED)
        assert _run(paths, "resume", "t1", "--by", "the helpers check") == 0
        assert paths.progress_md("t1").read_text().endswith(
            "the helpers check called the stop off (`journal resume`)\n")

    def test_it_waits_for_the_tasks_lock_only_as_long_as_asked(self, paths,
                                                               capsys):
        import time
        _seed(paths, "t1", state=State.PAUSED)
        with task_lock(paths, "t1"):
            began = time.monotonic()
            assert _run(paths, "resume", "t1", "--wait", "0.2") == 1
            assert time.monotonic() - began < 5
        assert "locked by another journal command" in capsys.readouterr().err
        assert _status(paths).state is State.PAUSED
        assert _run(paths, "resume", "t1", "--wait", "0") == 0

    @pytest.mark.parametrize("wait", ["-1", "nan", "inf", "soon"])
    def test_a_wait_that_is_no_number_of_seconds(self, paths, wait):
        _seed(paths, "t1", state=State.PAUSED)
        with pytest.raises(SystemExit):
            _run(paths, "resume", "t1", "--wait", wait)
        assert _status(paths).state is State.PAUSED

    def test_wakes_the_drive_timers_watcher(self, paths):
        """It watches active/ itself, which a change inside a task's
        folder does not touch."""
        _seed(paths, "t1", state=State.PAUSED)
        os.utime(paths.active, (1, 1))
        assert _run(paths, "resume", "t1") == 0
        assert paths.active.stat().st_mtime > 1

    def test_a_watcher_that_cannot_be_woken(self, paths, monkeypatch):
        def refuse(path):
            raise PermissionError(path)
        _seed(paths, "t1", state=State.PAUSED)
        monkeypatch.setattr("tigerharness.journal.cli.os.utime", refuse)
        assert _run(paths, "resume", "t1") == 0
        assert _status(paths).state is State.PENDING

    def test_calls_off_a_stop_its_session_has_not_acted_on(
        self, paths, sandbox_proc, capsys,
    ):
        owner = sandbox_proc.other()
        _held(paths, owner, stop_asked=ASKED, sessions=4)
        assert _run(paths, "resume", "t1") == 0
        assert "The stop is called off" in capsys.readouterr().out
        status = _status(paths)
        assert status.stop_asked is None and status.owner == owner
        assert status.state is State.IN_PROGRESS
        assert status.max_sessions == 5
        assert "called the stop off" in paths.progress_md("t1").read_text()

    def test_a_session_that_stops_all_the_same_is_followed_up(
        self, paths, sandbox_proc,
    ):
        """It had read the request before the stop was called off, on the
        last claim the task has."""
        _held(paths, sandbox_proc.me(), stop_asked=ASKED, sessions=5)
        assert _run(paths, "resume", "t1") == 0
        assert _run(paths, "release", "t1", "--next-action", "go on") == 0
        assert [s.id for s in sweep(paths).resumable()] == ["t1"]

    @pytest.mark.parametrize("recorded", [True, False])
    def test_lets_go_of_a_session_that_died(
        self, paths, sandbox_proc, recorded,
    ):
        """Nothing holds it any more, and no file keeps the `owner` key
        0.6.2 cannot load (docs/drive-timer.md, "Rolling back")."""
        owner = sandbox_proc.other()
        # A claim from 0.6.x never says whose it is.
        _held(paths, owner if recorded else None, stop_asked=ASKED)
        sandbox_proc.kill(owner.pid)
        assert is_paused(_status(paths))
        assert _run(paths, "resume", "t1") == 0
        data = json.loads(paths.status_json("t1").read_text())
        assert data["session_ref"] is None
        assert not {"owner", "stop_asked"} & set(data)
        assert [s.id for s in sweep(paths).in_progress_idle] == ["t1"]
        assert ("resumed this task (`journal resume`); its last session had "
                "ended without releasing it\n"
                ) in paths.progress_md("t1").read_text()

    def test_keeps_the_claim_of_a_session_that_cannot_be_checked(
        self, paths, sandbox_proc,
    ):
        owner = replace(sandbox_proc.other(), pidns="pid:[1]")
        _held(paths, owner, stop_asked=ASKED)
        assert _run(paths, "resume", "t1") == 0
        status = _status(paths)
        assert (status.session_ref, status.owner) == ("held", owner)

    def test_out_of_tries_gets_one_more(self, paths):
        """At its claim cap no drive would ever be offered it."""
        _seed(paths, "t1", state=State.PAUSED, sessions=5)
        assert _run(paths, "resume", "t1") == 0
        assert _status(paths).max_sessions == 6
        assert [s.id for s in sweep(paths).actionable()] == ["t1"]
        assert _run(paths, "claim", "t1") == 0

    @pytest.mark.parametrize("state", [
        State.PENDING, State.IN_PROGRESS, State.BLOCKED, State.DONE])
    def test_nothing_to_resume(self, paths, state, capsys):
        _seed(paths, "t1", state=state)
        before = paths.status_json("t1").read_bytes()
        assert _run(paths, "resume", "t1") == 1
        err = capsys.readouterr().err
        assert f"is not paused (its state is {state.value})" in err
        # A blocked task has a way back; say which, and only for it.
        assert ("journal release t1" in err) == (state is State.BLOCKED)
        assert paths.status_json("t1").read_bytes() == before

    def test_no_such_task(self, paths, capsys):
        paths.ensure()
        assert _run(paths, "resume", "nope") == 1
        assert "no task with id" in capsys.readouterr().err

    def test_still_waits_for_what_it_waited_for(self, paths, capsys):
        _seed(paths, "t0")
        _seed(paths, "t1", after=["t0"])
        assert _run(paths, "stop", "t1") == 0
        capsys.readouterr()
        assert _run(paths, "resume", "t1") == 0
        out = capsys.readouterr().out
        assert "starts once what it waits for is done: t0." in out
        assert "next free drive" not in out
        # And says so when that is never.
        assert _run(paths, "stop", "t1") == 0
        assert _run(paths, "abort", "t0") == 0
        capsys.readouterr()
        assert _run(paths, "resume", "t1") == 0
        out = capsys.readouterr().out
        assert "it waits for t0 (aborted), so it never starts" in out
        assert "tigerharness journal after t1 --clear" in out
        assert [s.id for s in sweep(paths).waiting] == ["t1"]


class TestAbortStopsForGood:
    def test_a_paused_task(self, paths):
        _seed(paths, "t1", state=State.PAUSED, sessions=1)
        assert _run(paths, "abort", "t1") == 0
        assert _status(paths).state is State.DONE

    def test_now_ends_the_drive_first(self, paths, drive, capsys):
        _held(paths, drive.owner)
        assert _run(paths, "abort", "t1", "--now", "--reason", "no need") == 0
        assert "Stopped for good (aborted): t1." in capsys.readouterr().out
        assert drive.calls[0][:2] == ["stop", UNIT]
        status = _status(paths)
        assert status.state is State.DONE and status.stop_asked is None
        assert status.next_action.endswith("Reason: no need")
        assert not paths.task_dir("t1").exists()

    def test_slack_never_hears_that_it_can_be_resumed(self, paths, drive):
        """The drive's own report posts how it ended, while `abort --now`
        still waits for it."""
        seen: list[Status] = []
        drive.on_stop = lambda: seen.append(_status(paths))
        _held(paths, drive.owner, next_action="step 2")
        assert _run(paths, "abort", "t1", "--now") == 0
        said = drive_feed._ending(Path("/t"), seen[0], {
            "SERVICE_RESULT": "exit-code", "EXIT_CODE": "exited",
            "EXIT_STATUS": "143"}, 60)
        assert "paused" not in said and "resume" not in said

    def test_one_that_was_cut_off_leaves_a_task_that_can_be_done(
        self, paths, drive, sandbox_proc, tmp_path,
    ):
        """Ctrl-C while `abort --now` waits for the drive."""
        def interrupt():
            raise KeyboardInterrupt
        drive.on_stop = interrupt
        _held(paths, drive.owner, next_action="step 2")
        with pytest.raises(KeyboardInterrupt):
            _run(paths, "abort", "t1", "--now")
        sandbox_proc.kill(9004242)  # systemd ends the drive all the same
        for verb in ("stop", "resume", "claim"):
            assert _run(paths, verb, "t1") == 0
        assert _status(paths).next_action == "step 2"
        assert _run(paths, "release", "t1", "--state", "done") == 0
        assert deps.dep_state(paths, "t1") == "done"

    def test_a_plain_abort_names_now_only_for_a_drive(
        self, paths, drive, sandbox_proc, capsys,
    ):
        _held(paths, drive.owner)
        assert _run(paths, "abort", "t1") == 1
        assert "abort t1 --now" in capsys.readouterr().err
        _held(paths, sandbox_proc.other(pid=9000777))
        assert _run(paths, "abort", "t1") == 1
        err = capsys.readouterr().err
        assert "--now" not in err and "journal stop t1" in err

    def test_now_with_no_drive_is_a_plain_abort(
        self, paths, sandbox_systemd_user,
    ):
        _seed(paths, "t1")
        assert _run(paths, "abort", "t1", "--now") == 0
        assert sandbox_systemd_user == []
        assert _status(paths).state is State.DONE

    def test_a_drive_that_will_not_end_keeps_the_task(
        self, paths, drive, capsys,
    ):
        _held(paths, drive.owner, next_action="step 2")
        drive.dies = False
        assert _run(paths, "abort", "t1", "--now") == 1
        assert "its session could not be ended" in capsys.readouterr().err
        status = _status(paths)
        assert status.state is State.IN_PROGRESS
        assert status.next_action == "step 2"
        assert paths.task_dir("t1").is_dir()


class TestReleaseNeedsTheHold:
    def test_refused_while_another_session_works(
        self, paths, sandbox_proc, capsys,
    ):
        _held(paths, sandbox_proc.other())
        before = paths.status_json("t1").read_bytes()
        for extra in ([], ["--session-ref", "held"], ["--state", "done"]):
            assert _run(paths, "release", "t1", *extra) == 1
            err = capsys.readouterr().err
            assert "worked by another session that still runs (pid 9004242" in err
            assert "tigerharness journal stop t1" in err
            assert "release t1 --force" in err
            assert paths.status_json("t1").read_bytes() == before

    def test_another_session_of_the_same_process(
        self, paths, sandbox_proc, monkeypatch,
    ):
        """VS Code and the phone run several sessions in one process."""
        me = sandbox_proc.owner(os.getppid(), 500, session_id="mine")
        _held(paths, me)
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "other")
        assert _run(paths, "release", "t1") == 1
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "mine")
        assert _run(paths, "release", "t1") == 0

    def test_a_person_can_force_it(self, paths, sandbox_proc):
        _held(paths, sandbox_proc.other())
        assert _run(paths, "release", "t1", "--force") == 0
        status = _status(paths)
        assert status.state is State.IN_PROGRESS and status.owner is None

    @pytest.mark.parametrize("gone", ["dead", "uncheckable"])
    def test_allowed_when_no_session_is_known_to_run(
        self, paths, sandbox_proc, gone,
    ):
        _held(paths, sandbox_proc.other())
        if gone == "dead":
            sandbox_proc.kill(9004242)
        else:
            sandbox_proc.set_pidns("pid:[1]")
        assert _run(paths, "release", "t1") == 0

    def test_a_paused_task_is_not_released(self, paths, capsys):
        _seed(paths, "t1", state=State.PAUSED, sessions=1)
        before = paths.status_json("t1").read_bytes()
        assert _run(paths, "release", "t1", "--force") == 1
        assert "tigerharness journal resume t1" in capsys.readouterr().err
        assert paths.status_json("t1").read_bytes() == before


class TestWhatTheBoardShows:
    def test_list(self, paths, sandbox_proc, capsys):
        _seed(paths, "t1", state=State.PAUSED)
        _seed(paths, "t2", state=State.IN_PROGRESS, session_ref="held",
              sessions=1, owner=sandbox_proc.other(), stop_asked=ASKED)
        _seed(paths, "t3", state=State.IN_PROGRESS, session_ref="held",
              sessions=1, stop_asked=ASKED)
        assert _run(paths, "list") == 0
        rows = {line.split()[0]: line.split()[1]
                for line in capsys.readouterr().out.splitlines()[2:]}
        assert rows == {"t1": "paused", "t2": "stopping", "t3": "paused"}

    def test_sweep(self, paths, sandbox_proc, capsys):
        _seed(paths, "t1", state=State.PAUSED)
        _seed(paths, "t2", state=State.IN_PROGRESS, session_ref="held",
              sessions=1, owner=sandbox_proc.other(), stop_asked=ASKED)
        assert _run(paths, "sweep") == 0
        out = capsys.readouterr().out
        assert "1 busy" in out and "1 paused" in out
        assert "Paused (the Operator stopped these" in out
        assert "  - t1  Task t1" in out
        assert "asked to stop it: it pauses once its session" in out
        assert _run(paths, "sweep", "--format", "json") == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["paused"] == ["t1"]
        assert payload["stopping"] == ["t2"]

    def test_a_pending_task_with_a_stop_asked_is_paused(self, paths):
        """Only a hand-edit makes one: never picked all the same."""
        _seed(paths, "t1", stop_asked=ASKED)
        assert [s.id for s in sweep(paths).paused] == ["t1"]

    def test_a_blocked_task_stays_blocked(self, paths):
        _seed(paths, "t1", state=State.BLOCKED, stop_asked=ASKED)
        assert not is_paused(_status(paths))
        assert [s.id for s in sweep(paths).blocked] == ["t1"]


class TestOnDisk:
    def test_a_task_nobody_stopped_is_written_as_before(self, paths):
        """An older tigerharness refuses a key it does not know."""
        _seed(paths, "t1")
        assert "stop_asked" not in paths.status_json("t1").read_text()

    def test_round_trip(self, paths):
        _seed(paths, "t1", stop_asked=ASKED)
        assert json.loads(paths.status_json("t1").read_text())[
            "stop_asked"] == ASKED
        assert _status(paths).stop_asked == ASKED

    @pytest.mark.parametrize("value", ["", "soon", True, 5, ["x"]])
    def test_a_stop_asked_that_is_not_a_time(self, paths, value):
        _seed(paths, "t1")
        data = json.loads(paths.status_json("t1").read_text())
        data["stop_asked"] = value
        with pytest.raises(JournalModelError, match="stop_asked must be"):
            Status.from_dict(data)
