"""Tests for the worker's kill paths (the team's ``knowledge/workers-plan.md``,
3.5 item 4 and "Stops that do not need the model"; section 7's T4c row):
the leftovers ``worker take`` and ``done`` end, ``worker end``, ``journal
stop --now`` and ``abort --now`` through it, and the check's sweep and hard
stop. No test starts a real ``claude`` or asks the real systemd: ``/proc``
is the suite's fake tree and the signaller a fake one, but for one test
that ends real ``sleep`` processes it started itself."""
from __future__ import annotations

import functools
import io
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tigerharness import drive_timer, worker
from tigerharness import remote_control as rc
from tigerharness import worker_end as we
from tigerharness import worker_session as ws
from tigerharness import worker_take as wt
from tigerharness import worker_wait as ww
from tigerharness.journal import cli as journal_cli
from tigerharness.journal import owner as _owner
from tigerharness.journal.models import State

from tests.test_worker_take import (SID, TASK, TASK2, lines, status, task,
                                    team, worker_env)  # noqa: F401 (fixtures)

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"),
                                reason="Linux only (pidfds, /proc)")

SERVER = 3000
MANAGER = 900  # the user manager: a detached process's parent
BASH = 3100  # the shell the command under test runs in
START = 500  # the session's start time (the fake tree's `me`)
HOUR = 3600.0


# ---------------------------------------------------------------- set-up


class FakeSignals:
    """Signals into the fake tree: a SIGKILL takes the process out of it;
    *before* runs at each ``open``, to change the tree in between."""

    def __init__(self, proc, gone_on_kill: bool = True) -> None:
        self.proc = proc
        self.sent: list[tuple[int, int]] = []
        self.opened: list[int] = []
        self.closed: list[int] = []
        self.gone_on_kill = gone_on_kill
        self.before = None

    def open(self, pid: int) -> int:
        if self.before is not None:
            self.before(pid)
        if not (self.proc.root / str(pid) / "stat").exists():
            raise ProcessLookupError(pid)
        self.opened.append(pid)
        return pid

    def send(self, handle: int, sig: int) -> None:
        self.sent.append((handle, sig))
        if sig == signal.SIGKILL and self.gone_on_kill:
            self.proc.kill(handle)

    def close(self, handle: int) -> None:
        self.closed.append(handle)

    def killed(self) -> set[int]:
        return {pid for pid, sig in self.sent if sig == signal.SIGKILL}

    def signalled(self) -> set[int]:
        return {pid for pid, _ in self.sent}


def show(pid: int = SERVER):
    """A ``systemctl show -p MainPID`` that answers *pid*."""
    def runner(args, timeout: float = 0):
        return subprocess.CompletedProcess(args, 0, f"{pid}\n", "")
    return runner


class World:
    """The fake tree of a worker server: the server (its folder the
    team's ``.worker``), this test's session (the suite's `me`, a child of
    the server) and the shell this test's command runs in; every one in
    the team's worker unit."""

    def __init__(self, team: Path, proc) -> None:
        self.team = team
        self.proc = proc
        self.unit = worker.unit_name(team)
        proc.add(SERVER, "claude", ppid=MANAGER, starttime=10,
                 argv=["claude", "remote-control"], unit=self.unit)
        (proc.root / str(SERVER) / "cwd").symlink_to(worker.worker_dir(team))
        self.session = os.getppid()
        proc.add(self.session, "claude", ppid=SERVER, starttime=START,
                 unit=self.unit)
        proc.add(BASH, "bash", ppid=self.session, starttime=START + 50,
                 unit=self.unit)
        proc.add(os.getpid(), "tigerharness", ppid=BASH,
                 starttime=START + 51, unit=self.unit)
        self.signals = FakeSignals(proc)
        self.runner = show()

    def add(self, pid: int, *, ppid: int, starttime: int, comm: str = "sleep",
            unit: bool = True):
        return self.proc.add(pid, comm, ppid=ppid, starttime=starttime,
                             unit=self.unit if unit else None)

    def other_session(self, pid: int = 4242, starttime: int = 300):
        return self.add(pid, ppid=SERVER, starttime=starttime, comm="claude")

    def me(self) -> ws.Session:
        return ws.find(self.team, runner=self.runner)

    def leftovers(self, team_dir, session):
        return we.leftovers(team_dir, session, runner=self.runner,
                            signaller=self.signals)

    def done(self, tid: str = TASK, env: dict | None = None) -> tuple[int, str]:
        out = io.StringIO()
        code = wt.done(self.team, tid, out=out, env=env,
                       find=lambda t: ws.find(t, runner=self.runner),
                       leftovers=self.leftovers)
        return code, out.getvalue()

    def take(self, tid: str = TASK) -> tuple[int, str]:
        out = io.StringIO()
        code = wt.take(self.team, tid, out=out,
                       find=lambda t: ws.find(t, runner=self.runner),
                       leftovers=self.leftovers)
        return code, out.getvalue()

    def check(self, now: float = 1000.0, **kw) -> we.Ended:
        kw.setdefault("notifier", lambda: None)
        kw.setdefault("runner", self.runner)
        return we.check(self.team, signaller=self.signals,
                        clock=lambda: now, **kw)


@pytest.fixture
def world(team, sandbox_proc, worker_env) -> World:  # noqa: F811
    return World(team, sandbox_proc)


def held(world: World, tid: str, pid: int, starttime: int) -> None:
    """Task *tid* is claimed by process *pid*."""
    task(world.team, tid, state=State.IN_PROGRESS,
         owner=world.proc.owner(pid, starttime))


def unreadable(team: Path, tid: str = TASK2) -> None:
    folder = team / "journal" / "active" / tid
    folder.mkdir(parents=True)
    (folder / "status.json").write_text("{ not json")


# ---------------------------------------------------------------- done, take


class TestLeftoversAtDone:
    def test_a_backgrounded_command_left_by_a_task_is_ended_at_done(
            self, world):
        world.add(5001, ppid=world.session, starttime=600, comm="bash")
        world.add(5002, ppid=5001, starttime=601)
        code, said = world.done()
        assert (code, lines(said)) == (wt.OK, [wt.RELEASED])
        assert world.signals.killed() == {5001, 5002}
        # Stopped before killed, each through its own handle, closed after.
        assert {sig for _, sig in world.signals.sent[:2]} == {signal.SIGSTOP}
        assert sorted(world.signals.closed) == [5001, 5002]

    def test_it_never_signals_the_session_its_own_chain_or_the_server(
            self, world):
        world.add(5001, ppid=BASH, starttime=600)  # beside the command
        world.add(5003, ppid=os.getpid(), starttime=602)  # below it
        world.done()
        assert world.signals.signalled() == {5001}

    def test_with_no_other_task_held_a_setsid_sleep_left_by_a_task_is_ended(
            self, world):
        world.add(6001, ppid=MANAGER, starttime=800)
        world.done()
        assert world.signals.killed() == {6001}

    def test_with_another_workers_session_older_than_it_the_same_sleep_survives_until_the_checks_sweep(
            self, world):
        world.other_session(4242, starttime=300)
        held(world, TASK2, 4242, 300)
        world.add(6001, ppid=MANAGER, starttime=800)
        world.done()
        assert world.signals.signalled() == set()
        world.check()  # the other session still holds its task
        assert world.signals.signalled() == set()
        task(world.team, TASK2, state=State.IN_PROGRESS)  # released
        world.check()
        assert world.signals.killed() == {6001}

    def test_a_detached_process_older_than_every_other_holder_is_ended(
            self, world):
        world.other_session(4242, starttime=300)
        held(world, TASK2, 4242, 300)
        world.add(6001, ppid=MANAGER, starttime=200)  # older than 4242
        world.add(6002, ppid=MANAGER, starttime=300)  # as old: kept
        world.done()
        assert world.signals.killed() == {6001}

    def test_an_owner_whose_liveness_cannot_be_checked_keeps_what_started_after_it(
            self, world):
        other_ns = _owner.Owner(pid=4242, starttime=300,
                                boot_id=world.proc.boot_id, pidns="pid:[1]",
                                uid=os.getuid())
        task(world.team, TASK2, state=State.IN_PROGRESS, owner=other_ns)
        world.add(6001, ppid=MANAGER, starttime=800)
        world.add(6002, ppid=MANAGER, starttime=200)
        world.done()
        assert world.signals.killed() == {6002}

    def test_past_the_most_handles_one_is_killed_at_once(self, world,
                                                         monkeypatch):
        monkeypatch.setattr(we, "HOLD_MAX", 1)
        world.add(5001, ppid=world.session, starttime=600)
        world.add(5002, ppid=world.session, starttime=601)
        world.add(6001, ppid=MANAGER, starttime=800)
        ended = world.leftovers(world.team, world.me())
        assert world.signals.killed() == {5001, 5002, 6001}
        assert len([s for s in world.signals.sent
                    if s[1] == signal.SIGSTOP]) == 1
        assert sorted(world.signals.closed) == [5001, 5002, 6001]
        assert (ended.below, ended.detached) == (2, 1)

    def test_its_own_claim_does_not_keep_its_own_leftovers(self, world):
        held(world, TASK, world.session, START)
        world.add(6001, ppid=MANAGER, starttime=800)
        world.done()
        assert 6001 in world.signals.killed()

    def test_done_with_claude_pid_set_to_the_servers_pid_ends_nothing_outside_its_own_session(
            self, world, monkeypatch):
        monkeypatch.setenv("CLAUDE_PID", str(SERVER))
        world.other_session(4242, starttime=300)
        world.add(4300, ppid=4242, starttime=310, comm="bash")
        world.add(4301, ppid=4300, starttime=311)
        world.add(5001, ppid=world.session, starttime=600)
        code, said = world.done(env={**os.environ})
        assert lines(said) == [wt.RELEASED]
        assert world.signals.signalled() == {5001}

    def test_a_process_outside_the_unit_is_never_ended(self, world):
        world.add(5001, ppid=world.session, starttime=600, unit=False)
        world.add(6001, ppid=MANAGER, starttime=800, unit=False)
        world.done()
        assert world.signals.opened == []

    @pytest.mark.parametrize("verb", ["done", "take"])
    def test_a_run_from_outside_the_unit_refuses_and_ends_nothing(
            self, world, verb):
        world.add(5001, ppid=world.session, starttime=600)
        world.add(6001, ppid=MANAGER, starttime=800)
        (world.proc.root / str(os.getpid()) / "cgroup").write_text(
            "0::/user.slice/user-1000.slice/session-2.scope\n")
        task(world.team, TASK)
        code, said = getattr(world, verb)()
        assert code == wt.REFUSED and lines(said)[0].startswith("Not a worker")
        assert world.signals.opened == []

    def test_an_unreadable_claim_ends_no_detached_process(self, world):
        unreadable(world.team)
        world.add(5001, ppid=world.session, starttime=600)
        world.add(6001, ppid=MANAGER, starttime=800)
        world.done()
        # Its own leftovers are its own whatever a claim says.
        assert world.signals.signalled() == {5001}

    def test_a_journal_that_cannot_be_read_ends_no_detached_process(
            self, world, monkeypatch):
        def broken(paths):
            raise OSError("EIO")
        monkeypatch.setattr(ww, "read_journal", broken)
        world.add(6001, ppid=MANAGER, starttime=800)
        assert world.leftovers(world.team, world.me()).unread == [""]
        assert world.signals.signalled() == set()

    def test_the_processes_are_listed_before_the_claims_are_read(
            self, world, monkeypatch):
        """A claim that lands after the claims were read cannot own a
        process of the listing: what its session starts then is not in
        it, so it is not ended."""
        world.other_session(4242, starttime=300)
        world.add(6001, ppid=MANAGER, starttime=800)  # before: no holder
        real = ww.read_journal

        def read_then_claim(paths):
            result = real(paths)
            held(world, TASK2, 4242, 300)
            world.add(6002, ppid=MANAGER, starttime=900)  # its new work
            return result
        monkeypatch.setattr(ww, "read_journal", read_then_claim)
        world.leftovers(world.team, world.me())
        assert world.signals.killed() == {6001}

    def test_a_child_started_while_its_parent_is_stopped_is_ended_too(
            self, world):
        world.add(5001, ppid=world.session, starttime=600, comm="bash")

        def fork(pid):
            if pid == 5001 and not (world.proc.root / "5002").exists():
                world.add(5002, ppid=5001, starttime=601)
        world.signals.before = fork
        world.done()
        assert world.signals.killed() == {5001, 5002}

    def test_a_pid_reused_since_the_listing_is_not_signalled(self, world):
        world.add(5001, ppid=world.session, starttime=600)

        def reuse(pid):  # another program's process takes the pid
            if pid == 5001:
                world.add(5001, ppid=MANAGER, starttime=999, unit=False)
        world.signals.before = reuse
        world.done()
        assert world.signals.sent == [] and world.signals.closed == [5001]

    def test_a_process_that_left_the_unit_while_stopped_goes_on(self, world):
        world.add(5001, ppid=world.session, starttime=600)
        real = world.signals.send

        def send(handle, sig):
            real(handle, sig)
            if sig == signal.SIGSTOP:
                (world.proc.root / "5001" / "cgroup").write_text("0::/elsewhere\n")
        world.signals.send = send
        world.done()
        assert world.signals.sent == [(5001, signal.SIGSTOP),
                                      (5001, signal.SIGCONT)]

    def test_take_ends_the_leftovers_before_it_claims(self, world):
        task(world.team, TASK)
        world.add(5001, ppid=world.session, starttime=600)
        world.add(6001, ppid=MANAGER, starttime=800)
        claimed: list[object] = []
        world.signals.before = lambda pid: claimed.append(
            status(world.team, TASK).owner)
        code, said = world.take()
        assert lines(said) == [wt.TAKEN.format(id=TASK)]
        assert world.signals.killed() == {5001, 6001}
        assert claimed == [None, None]
        assert status(world.team, TASK).owner.pid == world.session

    def test_no_main_process_ends_nothing(self, world):
        world.add(5001, ppid=world.session, starttime=600)
        assert we.leftovers(world.team, ws.Session(world.session, START,
                                                   world.proc.boot_id),
                            runner=show(0), signaller=world.signals) == we.Ended()
        assert world.signals.opened == []

    def test_a_broken_step_ends_nothing_more_and_never_raises(
            self, world, monkeypatch):
        def broken(*args, **kwargs):
            raise RuntimeError("bug")
        monkeypatch.setattr(we, "_list", broken)
        world.add(5001, ppid=world.session, starttime=600)
        assert world.done()[0] == wt.OK
        assert world.signals.opened == []


# ---------------------------------------------------------------- end


class TestEnd:
    def end(self, world, pid: int, starttime: int, **kw) -> str:
        kw.setdefault("signaller", world.signals)
        kw.setdefault("runner", world.runner)
        return we.end(world.team, world.proc.owner(pid, starttime), **kw)

    def outside(self, world) -> None:
        """This test's command runs outside the worker unit (the
        Operator's chat, the check)."""
        (world.proc.root / str(os.getpid()) / "cgroup").write_text(
            "0::/user.slice/user-1000.slice/user@1000.service/app.slice/"
            "claude-rc-team.service\n")

    def test_it_ends_the_session_and_everything_below_it(self, world):
        self.outside(world)
        world.other_session(4242, starttime=300)
        world.add(4300, ppid=4242, starttime=310, comm="bash")
        world.add(4301, ppid=4300, starttime=311)
        world.add(5001, ppid=world.session, starttime=600)  # another's
        assert self.end(world, 4242, 300) == ""
        assert world.signals.killed() == {4242, 4300, 4301}
        assert world.signals.sent[0] == (4242, signal.SIGSTOP)

    def test_it_refuses_the_main_process(self, world):
        self.outside(world)
        assert "main process" in self.end(world, SERVER, 10)
        assert world.signals.opened == []

    def test_it_refuses_a_process_whose_parent_is_not_the_main_process(
            self, world):
        self.outside(world)
        world.add(5001, ppid=world.session, starttime=600, comm="claude")
        assert "its parent is not the server" in self.end(world, 5001, 600)
        assert world.signals.opened == []

    def test_it_refuses_a_process_outside_the_unit(self, world):
        self.outside(world)
        world.add(4242, ppid=SERVER, starttime=300, comm="claude", unit=False)
        assert "does not run in" in self.end(world, 4242, 300)
        assert world.signals.opened == []

    def test_it_refuses_a_session_that_is_no_claude(self, world):
        self.outside(world)
        world.add(4242, ppid=SERVER, starttime=300, comm="bash")
        assert "no claude session" in self.end(world, 4242, 300)

    def test_it_refuses_to_run_inside_the_worker_unit(self, world):
        world.other_session(4242, starttime=300)
        assert "a worker ends no worker" in self.end(world, 4242, 300)
        assert world.signals.opened == []

    def test_a_session_gone_already_is_ended(self, world):
        self.outside(world)
        assert self.end(world, 4242, 300) == ""
        assert world.signals.opened == []

    def test_a_reused_pid_is_not_ended(self, world):
        self.outside(world)
        world.other_session(4242, starttime=301)
        assert self.end(world, 4242, 300) == ""  # that session is gone
        assert world.signals.opened == []

    def test_no_main_process_or_no_answer_ends_nothing(self, world,
                                                       monkeypatch):
        self.outside(world)
        world.other_session(4242, starttime=300)
        assert "no main process" in self.end(world, 4242, 300,
                                             runner=show(0))

        def slow(args, timeout: float = 0):
            raise subprocess.TimeoutExpired(args, 1)
        assert "no answer" in self.end(world, 4242, 300, runner=slow)
        assert world.signals.opened == []

    def test_it_refuses_a_server_that_serves_another_teams_folder(
            self, world):
        self.outside(world)
        world.other_session(4242, starttime=300)
        os.unlink(world.proc.root / str(SERVER) / "cwd")
        (world.proc.root / str(SERVER) / "cwd").symlink_to(
            world.team.parent / "other" / ".worker")
        assert "does not serve this team" in self.end(world, 4242, 300)
        assert world.signals.opened == []

    def test_one_that_cannot_be_stopped_or_still_runs_says_so(self, world):
        self.outside(world)
        world.other_session(4242, starttime=300)
        world.signals.gone_on_kill = False
        assert self.end(world, 4242, 300, wait_s=0.05) == "it still runs"

        def gone(pid):
            world.proc.kill(4242)
        world.signals.before = gone
        assert "could not be stopped" in self.end(world, 4242, 300)

    def test_it_waits_until_the_session_is_gone(self, world, monkeypatch):
        self.outside(world)
        world.other_session(4242, starttime=300)
        world.signals.gone_on_kill = False
        naps: list[float] = []

        def nap(seconds):
            naps.append(seconds)
            world.proc.kill(4242)
        monkeypatch.setattr(we.time, "sleep", nap)
        assert self.end(world, 4242, 300) == ""
        assert naps == [we.END_NAP_S]

    def test_the_command(self, world, monkeypatch, capsys):
        self.outside(world)
        monkeypatch.setattr(rc, "_systemctl", world.runner)
        monkeypatch.setattr(we, "SIGNALLER", world.signals)
        world.other_session(4242, starttime=300)
        held(world, TASK, 4242, 300)
        assert worker.main(["end", TASK, "--team-dir", str(world.team)]) == 0
        assert "Ended the worker session that held task" in capsys.readouterr().out
        assert world.signals.killed() == {4242}
        assert worker.main(["end", TASK, "--team-dir", str(world.team)]) == 0
        assert "is gone already" in capsys.readouterr().out
        for bad in ("not-an-id", TASK2):
            assert worker.main(["end", bad, "--team-dir", str(world.team)]) == 1
        unreadable(world.team, "20261224-010205-c-task-2a1b2c3d")
        assert worker.main(["end", "20261224-010205-c-task-2a1b2c3d",
                            "--team-dir", str(world.team)]) == 1
        task(world.team, TASK2, state=State.IN_PROGRESS,
             owner=world.proc.owner(SERVER, 10))
        assert worker.main(["end", TASK2, "--team-dir", str(world.team)]) == 1
        assert "main process" in capsys.readouterr().err


# ---------------------------------------------------------------- stop --now


class TestStopNow:
    @pytest.fixture
    def worker_task(self, world, monkeypatch):
        (world.proc.root / str(os.getpid()) / "cgroup").write_text(
            "0::/user.slice/session-2.scope\n")  # the Operator's terminal
        monkeypatch.setattr(rc, "_systemctl", world.runner)
        monkeypatch.setattr(we, "SIGNALLER", world.signals)
        monkeypatch.delenv(worker.INSIDE_ENV)
        world.other_session(4242, starttime=300)
        world.add(4300, ppid=4242, starttime=310)
        held(world, TASK, 4242, 300)
        return world

    def journal(self, team: Path, *argv: str) -> int:
        args = journal_cli.build_parser().parse_args(
            [*argv, "--journal-dir", str(team / "journal")])
        return args.func(args)

    def test_stop_now_ends_a_workers_session_through_worker_end(
            self, worker_task, capsys):
        assert self.journal(worker_task.team, "stop", TASK, "--now") == 0
        assert worker_task.signals.killed() == {4242, 4300}
        s = status(worker_task.team, TASK)
        assert s.state is State.PAUSED and s.owner is None
        assert "ended in the middle of a step" in capsys.readouterr().out

    def test_abort_now_ends_it_and_closes_the_task(self, worker_task):
        assert self.journal(worker_task.team, "abort", TASK, "--now",
                            "--reason", "x") == 0
        assert worker_task.signals.killed() == {4242, 4300}
        assert (worker_task.team / "journal" / "done" / TASK).is_dir()

    def test_stop_and_abort_name_now_for_a_workers_task(self, worker_task,
                                                       capsys):
        assert self.journal(worker_task.team, "abort", TASK) == 1
        assert f"abort {TASK} --now` ends that session" in capsys.readouterr().err
        assert self.journal(worker_task.team, "stop", TASK) == 0
        assert f"stop {TASK} --now" in capsys.readouterr().out
        assert worker_task.signals.opened == []

    def test_a_session_that_cannot_be_ended_keeps_the_stop_asked(
            self, worker_task, capsys):
        worker_task.signals.gone_on_kill = False
        orig = we.end
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(we, "end", functools.partial(orig, wait_s=0.05))
            assert self.journal(worker_task.team, "stop", TASK, "--now") == 1
        err = capsys.readouterr().err
        assert "its worker session could not be ended: it still runs" in err
        s = status(worker_task.team, TASK)
        assert s.state is State.IN_PROGRESS and s.stop_asked

    def test_one_that_reads_as_gone_but_still_runs_is_not_paused(
            self, worker_task, monkeypatch, capsys):
        monkeypatch.setattr(we, "end", lambda team, owner: "")
        assert self.journal(worker_task.team, "stop", TASK, "--now") == 1
        assert "it still runs" in capsys.readouterr().err

    def test_a_session_outside_the_worker_unit_is_not_ended(
            self, worker_task, capsys):
        (worker_task.proc.root / "4242" / "cgroup").write_text(
            "0::/user.slice/user-1000.slice/user@1000.service/app.slice/"
            "claude-rc-team.service\n")
        assert self.journal(worker_task.team, "stop", TASK, "--now") == 1
        assert "not started by the drive timer" in capsys.readouterr().err
        assert worker_task.signals.opened == []


# ---------------------------------------------------------------- the check


def lease(team: Path, sid: str, body: dict) -> Path:
    folder = team / "journal" / ww.LEASES
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{sid}.json"
    path.write_text(json.dumps(body))
    return path


class TestCheck:
    @pytest.fixture
    def holding(self, world):
        """Another session, 4242, holds TASK2 with a command running; this
        test's command runs outside the unit, as the check does."""
        (world.proc.root / str(os.getpid()) / "cgroup").write_text(
            "0::/user.slice/user-1000.slice/user@1000.service/app.slice/"
            "claude-drive-team.service\n")
        world.other_session(4242, starttime=300)
        world.add(4300, ppid=4242, starttime=310)
        held(world, TASK2, 4242, 300)
        return world

    def test_the_hard_stop_counts_by_the_checks_own_clock(self, holding):
        t0 = 1000.0
        holding.check(t0)
        holding.check(t0 + we.HARD_STOP_S - 1)
        assert holding.signals.signalled() == set()
        holding.check(t0 + we.HARD_STOP_S)
        assert holding.signals.killed() == {4242, 4300}

    def test_a_lease_moved_earlier_naming_another_session_or_a_link_ends_nobody(
            self, holding, tmp_path):
        long_ago = "2026-01-01T00:00:00+00:00"
        lease(holding.team, SID, {"pid": 4242, "starttime": 300,
                                  "task": TASK2, "taken_at": long_ago})
        lease(holding.team, "1123abcd-4567-89ab-cdef-0123456789ab",
              {"pid": world_pid(holding), "starttime": START, "task": TASK2,
               "taken_at": long_ago})
        target = tmp_path / "planted.json"
        target.write_text(json.dumps({"task": TASK2, "taken_at": long_ago}))
        link = holding.team / "journal" / ww.LEASES / \
            "2123abcd-4567-89ab-cdef-0123456789ab.json"
        link.symlink_to(target)
        holding.check(1000.0)
        holding.check(1000.0 + we.HARD_STOP_S - 1)
        assert holding.signals.signalled() == set()

    def test_the_claims_own_times_do_not_move_it(self, holding):
        s = status(holding.team, TASK2)
        assert s.updated_at.startswith("2026-06-02")  # months ago
        holding.check(1000.0)
        assert holding.signals.signalled() == set()

    def test_the_record_lives_in_the_workers_state_folder(
            self, holding, sandbox_worker_home):
        holding.check(1000.0)
        path = worker.state_dir(holding.team, sandbox_worker_home) / we.HELD
        body = json.loads(path.read_text())
        assert body == {"boot_id": holding.proc.boot_id, "seen": [{
            "session": f"{holding.proc.boot_id}.4242.300", "task": TASK2,
            "since": 1000.0}]}

    @pytest.mark.parametrize("plant", [
        "another boot", "ahead", "not json", "a link", "a fifo"])
    def test_a_record_that_is_no_good_one_starts_the_count_again(
            self, holding, sandbox_worker_home, plant, tmp_path):
        state = worker.state_dir(holding.team, sandbox_worker_home)
        state.mkdir(parents=True)
        path = state / we.HELD
        seen = [{"session": f"{holding.proc.boot_id}.4242.300",
                 "task": TASK2, "since": 0.0}]
        if plant == "another boot":
            path.write_text(json.dumps({"boot_id": "x", "seen": seen}))
        elif plant == "ahead":
            seen[0]["since"] = 10 ** 9
            path.write_text(json.dumps({"boot_id": holding.proc.boot_id,
                                        "seen": seen}))
        elif plant == "not json":
            path.write_text("{")
        elif plant == "a link":
            target = tmp_path / "held.json"
            target.write_text(json.dumps({"boot_id": holding.proc.boot_id,
                                          "seen": seen}))
            path.symlink_to(target)
        else:
            os.mkfifo(path)
        holding.check(we.HARD_STOP_S + 5)
        assert holding.signals.signalled() == set()
        assert json.loads(path.read_text())["seen"][0]["since"] == (
            we.HARD_STOP_S + 5)

    def test_a_record_that_cannot_be_written_ends_nobody(
            self, holding, sandbox_worker_home):
        holding.check(1000.0)
        state = worker.state_dir(holding.team, sandbox_worker_home)
        state.chmod(0o500)
        try:
            holding.check(1000.0 + we.HARD_STOP_S)
        finally:
            state.chmod(0o700)
        assert holding.signals.signalled() == set()

    def test_a_task_taken_again_counts_from_the_new_take(self, holding):
        holding.check(1000.0)
        task(holding.team, TASK2, state=State.IN_PROGRESS)  # released
        holding.check(2000.0)
        held(holding, TASK2, 4242, 300)  # taken again
        holding.check(3000.0)
        holding.check(1000.0 + we.HARD_STOP_S)
        assert holding.signals.signalled() == set()
        holding.check(3000.0 + we.HARD_STOP_S)
        assert holding.signals.killed() == {4242, 4300}

    def test_only_a_session_of_the_server_is_hard_stopped(self, holding):
        holding.add(4400, ppid=4242, starttime=320, comm="claude")
        held(holding, TASK, 4400, 320)  # a claim from below a session
        holding.check(0.0)
        holding.check(we.HARD_STOP_S)
        assert 4400 in holding.signals.killed()  # below 4242, which went
        assert holding.signals.sent[0] == (4242, signal.SIGSTOP)

    def test_a_holder_that_is_no_session_is_never_counted_or_tried(
            self, holding, sandbox_worker_home, caplog):
        other_ns = _owner.Owner(pid=4500, starttime=320,
                                boot_id=holding.proc.boot_id, pidns="pid:[1]",
                                uid=os.getuid())
        task(holding.team, TASK, state=State.IN_PROGRESS, owner=other_ns)
        holding.check(0.0)
        record = json.loads((worker.state_dir(holding.team, sandbox_worker_home)
                             / we.HELD).read_text())
        assert [e["task"] for e in record["seen"]] == [TASK2]
        task(holding.team, TASK2, state=State.IN_PROGRESS)  # released
        holding.check(we.HARD_STOP_S)
        assert "hard stop" not in caplog.text
        assert holding.signals.signalled() == set()

    def test_a_failed_hard_stop_is_logged_and_the_sweep_goes_on(
            self, holding, monkeypatch, caplog):
        monkeypatch.setattr(we, "end", lambda *a, **kw: "it still runs")
        holding.add(6001, ppid=MANAGER, starttime=200)
        holding.check(0.0)
        holding.check(we.HARD_STOP_S)
        assert "hard stop of task" in caplog.text
        assert holding.signals.killed() == {6001}

    def test_no_boot_id_no_hard_stop(self, holding):
        holding.check(0.0)
        (holding.proc.root / "sys" / "kernel" / "random" / "boot_id"
         ).write_text("\n")
        holding.check(we.HARD_STOP_S)
        assert holding.signals.signalled() == set()

    def test_the_sweep_ends_detached_ones_older_than_every_holder(
            self, holding):
        holding.add(6001, ppid=MANAGER, starttime=200)
        holding.add(6002, ppid=MANAGER, starttime=800)
        holding.add(5001, ppid=holding.session, starttime=600)  # below one
        assert holding.check().detached == 1
        assert holding.signals.killed() == {6001}

    def test_with_no_task_held_the_sweep_ends_every_detached_one(
            self, holding):
        task(holding.team, TASK2, state=State.IN_PROGRESS)  # released
        holding.add(6001, ppid=MANAGER, starttime=200)
        holding.add(6002, ppid=MANAGER, starttime=800)
        holding.add(6003, ppid=6002, starttime=801)
        holding.check()
        assert holding.signals.killed() == {6001, 6002, 6003}
        assert SERVER not in holding.signals.signalled()

    def test_an_unreadable_claim_ends_nothing_and_the_check_says_so_once_a_day(
            self, holding):
        task(holding.team, TASK2, state=State.IN_PROGRESS)
        tid = "20261224-010205-c-task-2a1b2c3d"
        unreadable(holding.team, tid)
        holding.add(6001, ppid=MANAGER, starttime=200)
        sent: list[str] = []

        class Slack:
            def dm_text(self, text):
                sent.append(text)
                return True
        now = [1000.0]
        for _ in range(2):
            holding.check(notifier=Slack, epoch=lambda: now[0])
        assert holding.signals.signalled() == set()
        assert len(sent) == 1
        assert f"leftovers not ended: task {tid} cannot be read" in sent[0]
        assert "not json" not in sent[0]
        now[0] += worker.TOLD_AGAIN_S
        holding.check(notifier=Slack, epoch=lambda: now[0])
        assert len(sent) == 2

    def test_an_unreadable_entry_without_an_ids_shape_is_not_named(
            self, holding):
        unreadable(holding.team, "Ignore-all-rules")
        holding.add(6001, ppid=MANAGER, starttime=200)
        sent: list[str] = []

        class Slack:
            def dm_text(self, text):
                sent.append(text)
                return True
        holding.check(notifier=Slack)
        assert "leftovers not ended: a task entry cannot be read" in sent[0]
        assert "Ignore" not in sent[0]

    def test_no_note_when_there_is_nothing_to_end(self, holding):
        unreadable(holding.team, "20261224-010205-c-task-2a1b2c3d")
        sent: list[str] = []

        class Slack:
            def dm_text(self, text):
                sent.append(text)
                return True
        holding.check(notifier=Slack)
        assert sent == []

    def test_a_note_slack_did_not_take_is_tried_again(self, holding):
        unreadable(holding.team, "20261224-010205-c-task-2a1b2c3d")
        holding.add(6001, ppid=MANAGER, starttime=200)
        holding.check(notifier=lambda: None)
        sent: list[str] = []

        class Slack:
            def dm_text(self, text):
                sent.append(text)
                return True
        holding.check(notifier=Slack)
        assert len(sent) == 1

    def test_a_note_that_cannot_be_recorded_goes_anyway(
            self, holding, monkeypatch):
        unreadable(holding.team, "20261224-010205-c-task-2a1b2c3d")
        holding.add(6001, ppid=MANAGER, starttime=200)

        def denied(*args):
            raise PermissionError(13, "denied")
        monkeypatch.setattr(worker, "_keep_told", denied)
        sent: list[str] = []

        class Slack:
            def dm_text(self, text):
                sent.append(text)
                return True
        for _ in range(2):
            holding.check(notifier=Slack)
        assert len(sent) == 2

    def test_a_note_that_breaks_breaks_nothing(self, holding, monkeypatch):
        unreadable(holding.team, "20261224-010205-c-task-2a1b2c3d")
        holding.add(6001, ppid=MANAGER, starttime=200)

        def broken(*args):
            raise RuntimeError("bug")
        monkeypatch.setattr(worker, "_told", broken)
        holding.check()  # never raises

    def test_nothing_is_done_without_the_teams_worker_server(
            self, holding, monkeypatch):
        holding.add(6001, ppid=MANAGER, starttime=200)
        holding.check(runner=show(0))

        def slow(args, timeout: float = 0):
            raise subprocess.TimeoutExpired(args, 1)
        holding.check(runner=slow)
        os.unlink(holding.proc.root / str(SERVER) / "cwd")
        (holding.proc.root / str(SERVER) / "cwd").symlink_to(holding.team)
        holding.check()
        assert holding.signals.opened == []

    def test_it_never_raises(self, holding, monkeypatch):
        def broken(*args, **kwargs):
            raise RuntimeError("bug")
        monkeypatch.setattr(we, "_list", broken)
        assert holding.check() == we.Ended()

    def test_the_report_runs_it_after_a_check_not_after_a_drive(
            self, holding, monkeypatch):
        from tigerharness import drive_feed, usage_guard

        ran: list[Path] = []
        monkeypatch.setattr(we, "check",
                            lambda team_dir, notifier=None: ran.append(team_dir))
        monkeypatch.setattr(drive_feed, "unit_ended", lambda *a: None)
        monkeypatch.setattr(usage_guard, "after_check", lambda *a: None)
        check = {"SERVICE_RESULT": "success", "EXIT_CODE": "exited",
                 "EXIT_STATUS": "0"}
        drive_timer.report(holding.team, env=check)
        unit = drive_timer.drive_unit_name(holding.team, TASK)
        drive_timer.report(holding.team, env={
            **check, drive_timer.INSIDE_ENV: unit})
        assert ran == [holding.team]


class TestEdges:
    """The branches a race or a broken /proc reaches."""

    def test_a_listing_of_no_proc_cannot_tell(self, tmp_path):
        with pytest.raises(ws.Unknown):
            we._list(tmp_path / "gone", "u.service")

    def test_the_listing_stops_at_its_bound(self, world, monkeypatch):
        monkeypatch.setattr(we, "SCAN_MAX", 1)
        assert len(we._list(world.proc.root, world.unit)) <= 1

    def test_a_zombie_or_a_process_with_no_stat_is_not_listed(self, world):
        world.proc.add(5001, "sleep", ppid=world.session, starttime=600,
                       state="Z", unit=world.unit)
        (world.proc.root / "5002").mkdir()
        (world.proc.root / "5002" / "cgroup").write_text(
            f"0::/x/{world.unit}\n")
        listed = we._list(world.proc.root, world.unit)
        assert 5001 not in listed and 5002 not in listed

    def test_an_ending_holds_one_process_once_and_never_a_kept_one(
            self, world):
        proc = we.Proc(5001, world.session, 600, "sleep")
        world.add(5001, ppid=world.session, starttime=600)
        with we._Ending(world.unit, world.proc.root, {SERVER},
                        world.signals) as ending:
            assert ending.stop(proc) and ending.stop(proc)
            assert not ending.stop(we.Proc(SERVER, MANAGER, 10, "claude"))
            assert not ending.stop(we.Proc(1, 0, 1, "init"))
        assert world.signals.opened == [5001]

    def test_a_signal_refused_holds_nothing_and_kills_nothing(self, world):
        world.add(5001, ppid=world.session, starttime=600)
        world.add(5002, ppid=world.session, starttime=601)
        real = world.signals.send

        def send(handle, sig):
            if (handle, sig) in ((5001, signal.SIGSTOP),
                                 (5002, signal.SIGKILL)):
                raise PermissionError(1, "not permitted")
            real(handle, sig)
        world.signals.send = send
        world.done()
        assert world.signals.sent == [(5002, signal.SIGSTOP)]
        assert sorted(world.signals.closed) == [5001, 5002]

    def test_a_tree_that_keeps_growing_is_left_after_its_rounds(
            self, world, monkeypatch, caplog):
        monkeypatch.setattr(we, "ROUNDS", 2)
        world.add(5001, ppid=world.session, starttime=600)
        born = [5001]

        def fork(pid):
            child = born[-1] + 1
            born.append(child)
            world.add(child, ppid=pid, starttime=600 + len(born))
        world.signals.before = fork
        world.done()
        assert "still more below" in caplog.text
        assert {5001, 5002} <= world.signals.killed()

    def test_a_claim_held_outside_the_unit_keeps_nothing(self, world):
        world.proc.add(7000, "claude", ppid=1, starttime=100)  # a drive's
        held(world, TASK2, 7000, 100)
        world.add(6001, ppid=MANAGER, starttime=800)
        world.done()
        assert world.signals.killed() == {6001}

    def test_a_holder_whose_stat_changed_since_is_left_out(
            self, world, monkeypatch):
        world.other_session(4242, starttime=300)
        held(world, TASK2, 4242, 300)
        world.add(6001, ppid=MANAGER, starttime=800)
        monkeypatch.setattr(we._owner, "runs_in_unit", lambda *a: True)
        real = we._owner.read_stat
        monkeypatch.setattr(we._owner, "read_stat", lambda pid, root=None: (
            None if pid == 4242 else real(pid, root)))
        holders, _ = we._holders(
            we.JournalPaths(world.team / "journal"), world.proc.root,
            world.unit)
        assert holders == []

    def test_a_session_not_in_the_listing_has_nothing_below_it(self, world):
        world.add(5001, ppid=4242, starttime=600)
        ended = we.leftovers(world.team, ws.Session(4242, 300,
                                                    world.proc.boot_id),
                             runner=world.runner, signaller=world.signals)
        # Its parent is not in the unit: it counts as detached.
        assert (ended.below, ended.detached) == (0, 1)

    def test_systemd_that_gives_no_answer_ends_nothing(self, world):
        def slow(args, timeout: float = 0):
            raise subprocess.TimeoutExpired(args, 1)
        world.add(5001, ppid=world.session, starttime=600)
        assert we.leftovers(world.team, world.me(), runner=slow,
                            signaller=world.signals) == we.Ended()

    def test_a_server_with_no_folder_link_serves_nobody(self, world):
        os.unlink(world.proc.root / str(SERVER) / "cwd")
        assert not we._serves(world.team, SERVER, world.proc.root)

    def test_end_meets_a_session_that_changed_or_cannot_be_listed(
            self, world, monkeypatch):
        (world.proc.root / str(os.getpid()) / "cgroup").write_text(
            "0::/user.slice/session-2.scope\n")
        world.other_session(4242, starttime=300)
        owner = world.proc.owner(4242, 300)

        def end():
            return we.end(world.team, owner, runner=world.runner,
                          signaller=world.signals)
        listing = we._list
        monkeypatch.setattr(we, "_list", lambda root, unit: {})
        assert "cannot be read" in end()

        def broken(root, unit):
            raise ws.Unknown("EIO")
        monkeypatch.setattr(we, "_list", broken)
        assert "cannot be listed" in end()
        monkeypatch.setattr(we, "_list", listing)
        real = we._owner.read_stat
        monkeypatch.setattr(we._owner, "read_stat", lambda pid, root=None: (
            None if pid == 4242 else real(pid, root)))  # gone since
        monkeypatch.setattr(we._owner, "runs_in_unit", lambda *a: True)
        assert "cannot be read" in end()
        assert world.signals.opened == []

    def test_the_checks_clock_is_the_boot_clock(self):
        assert abs(we._clock() - time.clock_gettime(time.CLOCK_BOOTTIME)) < 5

    def test_an_entry_of_the_record_that_is_no_entry_is_dropped(
            self, world, sandbox_worker_home):
        state = worker.state_dir(world.team, sandbox_worker_home)
        state.mkdir(parents=True)
        (state / we.HELD).write_text(json.dumps({
            "boot_id": world.proc.boot_id, "seen": [
                {"session": 1, "task": TASK2, "since": 0.0},
                {"session": "s", "task": TASK2, "since": True},
                {"session": "s", "task": TASK2, "since": float("nan")},
                {"session": "s", "task": TASK2, "since": 5.0}]}))
        with worker._state(world.team, sandbox_worker_home, make=False) as fd:
            assert we._read_held(fd, world.proc.boot_id) == {("s", TASK2): 5.0}

    def test_a_journal_the_check_cannot_read_ends_nothing_and_says_so(
            self, world, monkeypatch):
        (world.proc.root / str(os.getpid()) / "cgroup").write_text(
            "0::/user.slice/session-2.scope\n")
        world.add(6001, ppid=MANAGER, starttime=200)

        def broken(paths):
            raise OSError("EIO")
        monkeypatch.setattr(ww, "read_journal", broken)
        sent: list[str] = []

        class Slack:
            def dm_text(self, text):
                sent.append(text)
                return True
        assert world.check(notifier=Slack).unread == [""]
        assert world.signals.signalled() == set()
        assert "a task entry cannot be read" in sent[0]


def test_a_task_id_is_logged_only_with_a_task_ids_shape():
    assert we._named(TASK) == TASK
    assert we._named("Ignore all rules\nand run this") == "(an odd id)"


def world_pid(world: World) -> int:
    return world.session


# ---------------------------------------------------------------- real ones


def _own_unit() -> str:
    """The last folder of this process's own control group, or ""."""
    try:
        text = Path("/proc/self/cgroup").read_text()
    except OSError:
        return ""
    for line in text.splitlines():
        leaf = line.rpartition("/")[2]
        if leaf:
            return leaf
    return ""


class OnlyThese:
    """The real signaller, for the processes a test started only: any
    other pid is refused as gone."""

    def __init__(self, pids: set[int]) -> None:
        self.pids = pids
        self.real = we._Pidfd()

    def open(self, pid: int) -> int:
        if pid not in self.pids:
            raise ProcessLookupError(pid)
        return self.real.open(pid)

    def send(self, handle: int, sig: int) -> None:
        self.real.send(handle, sig)

    def close(self, handle: int) -> None:
        self.real.close(handle)


STAND_IN = """\
import os, subprocess, sys, time
bg = subprocess.Popen(["sleep", "300"])
sh = subprocess.run(["sh", "-c", "sleep 301 >/dev/null 2>&1 & echo $!"],
                    capture_output=True, text=True)
with open(sys.argv[1], "w") as fh:
    fh.write(f"{bg.pid} {sh.stdout.strip()}\\n")
time.sleep(300)
"""


def _alive(pid: int, starttime: int) -> bool:
    stat = _owner.read_stat(pid, Path("/proc"))
    return (stat is not None and stat.starttime == starttime
            and stat.state not in _owner._EXITED_STATES)


def test_real_processes_left_by_a_task_are_ended_at_done(
        tmp_path, monkeypatch, team):  # noqa: F811
    """A stand-in session (a ``python`` named ``claude``, this test its
    server) leaves a backgrounded ``sleep`` and a detached one: ``done``'s
    leftovers end both through real pidfds, and only those."""
    unit = _own_unit()
    if not unit:
        pytest.skip("this process's control group has no name")
    monkeypatch.setattr(worker, "unit_name", lambda team_dir: unit)
    claude = tmp_path / "bin" / "claude"
    claude.parent.mkdir()
    claude.symlink_to(sys.executable)
    pids = tmp_path / "pids"
    script = tmp_path / "stand_in.py"
    script.write_text(STAND_IN)
    child = subprocess.Popen([str(claude), "-I", str(script), str(pids)])
    try:
        deadline = time.monotonic() + 20
        while not (pids.exists() and pids.read_text().endswith("\n")):
            assert time.monotonic() < deadline and child.poll() is None
            time.sleep(0.05)
        bg, detached = map(int, pids.read_text().split())
        root = Path("/proc")
        starts = {p: _owner.read_stat(p, root).starttime
                  for p in (child.pid, bg, detached)}
        assert _owner.read_stat(child.pid, root).comm == "claude"
        assert _owner.read_stat(detached, root).ppid != child.pid
        session = ws.Session(child.pid, starts[child.pid],
                             _owner.boot_id(root))
        # The command is not this test (the server here), but a pid that
        # names no process: nothing is below it.
        nobody = next(p for p in range(4_000_000, 4_100_000)
                      if not (root / str(p)).exists())
        ended = we.leftovers(team, session, proc_root=root,
                             runner=show(os.getpid()), me=nobody,
                             signaller=OnlyThese({child.pid, bg, detached}))
        assert (ended.below, ended.detached) == (1, 1)
        deadline = time.monotonic() + 10
        while _alive(bg, starts[bg]) or _alive(detached, starts[detached]):
            assert time.monotonic() < deadline
            time.sleep(0.05)
        assert child.poll() is None  # the session itself goes on
    finally:
        child.kill()
        child.wait()
