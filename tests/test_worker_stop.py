"""Tests for the worker's ``Stop`` hook (:mod:`tigerharness.worker_stop`):
a waiting session that ends its turn with nothing to wake it is told once."""
from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path

import pytest

import tigerharness
from tigerharness import worker
from tigerharness import systemd as sd
from tigerharness import worker_session as ws
from tigerharness import worker_stop as stop

from tests.test_worker_check import S1, S2, START, World, world  # noqa: F401
from tests.test_worker_take import team  # noqa: F401

HOOK = 9004900

SRC = Path(tigerharness.__file__).resolve().parent


@pytest.fixture
def ended(world: World, sandbox_worker_home: Path,  # noqa: F811
          monkeypatch):
    """A worker session that waited for work once; ``turn(**event)`` ends
    its turn and gives the hook's answer."""
    session = world.session()
    ws.record(world.team, session, ws.PASSED, home=sandbox_worker_home)
    world.proc.add(HOOK, "python3", ppid=S1, starttime=START + 50,
                   unit=world.unit)
    monkeypatch.setattr(ws.os, "getpid", lambda: HOOK)
    monkeypatch.setattr(sd, "_systemctl",
                        lambda *a, **k: world.runner(*a, **k))

    def turn(text: str | None = None, **event) -> dict | None:
        out = io.StringIO()
        given = {"hook_event_name": "Stop", "stop_hook_active": False, **event}
        assert stop.main([str(world.team)], io.StringIO(
            json.dumps(given) if text is None else text), out) == 0
        return json.loads(out.getvalue()) if out.getvalue() else None
    world.turn = turn
    world.me = session
    world.home = sandbox_worker_home
    return world


def test_no_wait_and_no_task_is_told_once_a_turn(ended):
    assert ended.turn() == {"decision": "block", "reason": stop.WORDS}
    assert ended.turn(stop_hook_active=True) is None
    assert ended.turn() is not None  # the next turn


def test_a_running_wait_ends_the_turn(ended):
    ended.wait()
    assert ended.turn() is None
    ended.stop_waiting()
    assert ended.turn() is not None


def test_another_sessions_wait_is_not_this_ones(ended):
    ended.session(S2)
    ended.wait(S2)
    assert ended.turn() is not None


def test_a_session_that_holds_a_task(ended):
    ended.holds()
    assert ended.turn() is None


def test_one_refused_for_good_may_stop(ended):
    ws.record(ended.team, ended.me, ws.REFUSED, home=ended.home)
    assert ended.turn() is None


def test_one_that_passed_but_was_open_in_a_window(ended, monkeypatch):
    monkeypatch.setattr(ws, "refused", lambda *a, **k: ws.WINDOW)
    assert ended.turn() is None


def test_a_chat_that_never_waited(ended, monkeypatch):
    monkeypatch.setattr(ws, "belt", lambda *a, **k: None)
    assert ended.turn() is None


@pytest.mark.parametrize("text", ["", "[]", "{", "null"])
def test_what_cannot_be_read_lets_the_turn_end(ended, text):
    assert ended.turn(text) is None


def test_a_helpers_event_and_a_session_that_is_no_worker(ended, caplog):
    assert ended.turn(agent_id="a1") is None
    assert "cannot be told" not in caplog.text
    ended.runner = lambda *a, **k: subprocess.CompletedProcess(a, 0, "0\n", "")
    assert ended.turn() is None
    assert "cannot be told (NotAWorker)" in caplog.text


def test_the_command_never_keeps_a_turn_going_by_breaking(team, tmp_path):  # noqa: F811
    """Exit 2 would: ``python`` gives it for a file that is gone (an undone
    update under a running server)."""
    command = worker.stop_command(team)
    assert str(SRC / "worker_stop.py") in command
    for text in (command, command.replace("worker_stop.py", "gone.py")):
        done = subprocess.run(["sh", "-c", text], input="{}", text=True,
                              capture_output=True, cwd=tmp_path)
        assert (done.returncode, done.stdout) == (0, "")
    assert "can't open file" in done.stderr
