"""Tests for the worker's ``Stop`` hook (:mod:`tigerharness.worker_stop`):
a waiting session that ends its turn with nothing to wake it is told once;
and for what the start hook (:mod:`tigerharness.worker_hook`) tells a worker
whose conversation was compacted, which looks at the same things."""
from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path

import pytest

import tigerharness
from tigerharness import web_check, worker, worker_hook
from tigerharness import systemd as sd
from tigerharness import worker_session as ws
from tigerharness import worker_stop as stop
from tigerharness import worker_take as wt
from tigerharness import worker_wait as ww

from tests.test_worker_check import S1, S2, START, World, world  # noqa: F401
from tests.test_worker_take import SID, TASK, task, team  # noqa: F401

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


# ---------------------------------------------------------- after a compaction


def compacted(world: World, **event) -> str:  # noqa: F811
    """What the start hook says when the worker's conversation was
    compacted, given Claude Code's own input for it."""
    out = io.StringIO()
    given = {"session_id": SID, "transcript_path": f"/h/{SID}.jsonl",
             "cwd": str(worker.worker_dir(world.team)),
             "hook_event_name": "SessionStart", "source": "compact",
             "model": "claude-opus-5-5", **event}
    assert worker_hook.main(
        ["session-start", str(world.team),
         str(worker.worker_dir(world.team))],
        io.StringIO(json.dumps(given)), out) == 0
    said = json.loads(out.getvalue())["hookSpecificOutput"]
    assert said["hookEventName"] == "SessionStart"
    assert "sessionTitle" not in said  # a name the Operator gave it stays
    return said["additionalContext"]


def test_a_compacted_worker_that_holds_a_task_hands_it_back(ended, monkeypatch):
    """Neither forgotten nor worked twice: it is sent to ``worker done`` with
    the task's id, and that command knows the task."""
    ended.holds()
    text = compacted(ended)
    assert text.startswith(worker_hook.session_text(
        str(ended.team), str(worker.worker_dir(ended.team))))
    assert f"It holds task `{TASK}`" in text
    assert "Do not take it again" in text
    assert f"`tigerharness worker done {TASK}`" in text
    assert "start the wait" not in text
    out = io.StringIO()
    monkeypatch.setattr(wt, "_hands_out_nothing", lambda *a: False)
    wt._record_take(ended.team, ended.me, TASK, False, 1.0)
    assert wt.done(ended.team, TASK, out=out, env={},
                   leftovers=lambda *a: None) == wt.OK
    last = out.getvalue().splitlines()[-1]
    assert last.startswith(f"Task `{TASK}` is still claimed by this session: "
                           f"hand it once more")


def test_a_compacted_worker_whose_wait_runs_starts_no_second_one(ended):
    ended.wait()
    text = compacted(ended)
    assert "It holds no task, and its wait" in text
    assert "start no second one" in text and "`Waiting for work.`" in text
    assert "worker done" not in text


def test_a_compacted_worker_with_neither_starts_the_wait(ended):
    """The summary may still speak of a task it took: that one is handed
    back, and only a wait names the next."""
    task(ended.team, TASK)
    ended.session(S2)
    ended.wait(S2)  # another chat's wait is not this one's
    text = compacted(ended)
    assert "It holds no task" in text and "no wait runs in it" in text
    assert "start the wait, step 1" in text
    assert TASK not in text and "worker done" not in text


@pytest.mark.parametrize("why", ["tools", "window"])
def test_a_compacted_chat_refused_for_good_starts_no_wait(
        ended, monkeypatch, why):
    """As the ``Stop`` hook leaves it alone. But a task it holds goes back
    first."""
    if why == "tools":
        ws.record(ended.team, ended.me, ws.REFUSED, home=ended.home)
    else:
        monkeypatch.setattr(ws, "refused", lambda *a, **k: ws.WINDOW)
    text = compacted(ended)
    assert "It holds no task, and it gets none for good" in text
    assert "Start no wait" in text and "step 1" not in text
    assert "`Stopped: close this chat and open a new worker.`" in text
    ended.holds()
    assert f"`tigerharness worker done {TASK}`" in compacted(ended)


def test_a_compacted_chat_with_no_record_of_a_wait_looks_itself(
        ended, monkeypatch):
    """The Operator may only talk there. Or it is a worker whose pass could
    not be recorded (``record`` says so and the wait goes on): told to start
    none, nothing would ever wake it."""
    monkeypatch.setattr(ws, "belt", lambda *a, **k: None)
    text = compacted(ended)
    assert "no wait of this chat is on record" in text
    assert "waited for work or worked a task before? Then start the wait, step 1" in text
    assert "only talks here: start none by yourself" in text
    ended.holds()
    assert f"`tigerharness worker done {TASK}`" in compacted(ended)


def test_what_a_compacted_worker_needs_besides(ended):
    for state in (lambda: None, ended.wait, ended.holds):
        state()
        text = compacted(ended)
        assert "just compacted" in text and "`worker` skill" in text
        assert "`--tools`" in text and "`--skip`" in text
        assert "the Operator asked for in this chat" in text
        assert "told this session to stop" in text


@pytest.mark.parametrize("why", ["server", "entry", "odd"])
def test_a_compacted_worker_when_it_cannot_be_told(ended, caplog, why):
    """It is sent to the wait, which says so when a task is still held."""
    if why == "server":
        ended.runner = lambda *a, **k: subprocess.CompletedProcess(
            a, 1, "", "no bus")
    elif why == "entry":
        folder = ended.team / "journal" / "active" / TASK
        folder.mkdir()
        (folder / "status.json").write_text("{")
    else:
        ended.holds("Read-the-brief")
    text = compacted(ended)
    assert "cannot be told now" in text and "Read-the-brief" not in text
    assert "start no second one" in text
    assert "it says so when this session still holds a task" in text
    assert ("cannot be told (Unknown)" in caplog.text) == (why != "odd")
    if why == "odd":
        out = io.StringIO()
        assert ww.wait(ended.team, ended.me, tools=None, out=out) == ww.REFUSED
        assert out.getvalue().startswith("Stopped: this session holds a task")


def test_another_start_hears_nothing_of_a_compaction(ended):
    ended.holds()
    for source in ("startup", "resume", "clear"):
        out = io.StringIO()
        worker_hook.main(["session-start", str(ended.team)],
                         io.StringIO(json.dumps({"source": source})), out)
        assert "compacted" not in out.getvalue() and TASK not in out.getvalue()


def test_a_compacted_helper_is_never_told_it_is_the_worker(ended):
    """Claude Code calls the same hook when a helper's conversation is
    compacted, marked with the helper (from 2.1.323): told that it is the
    worker, it would hand back the very task it works."""
    ended.holds()
    text = compacted(ended, agent_id="a1b2", agent_type="worker-task")
    assert text.startswith(web_check.HELPER_RULE)
    assert "This helper works inside a worker of the team" in text
    assert "worker done" not in text and TASK not in text
    assert "this session is a worker" not in text
    assert web_check.DRIVE_RULE not in text


def test_an_older_claude_code_marks_no_helper(ended):
    """Before 2.1.323 the event names no helper, so the words do."""
    ended.holds()
    assert "a helper that reads this goes on with its own task" in compacted(
        ended)


def test_a_compacted_web_reader_gets_nothing(ended):
    out = io.StringIO()
    assert worker_hook.main(
        ["session-start", str(ended.team)], io.StringIO(json.dumps(
            {"source": "compact", "agent_id": "a1",
             "agent_type": "web-reader"})), out) == 0
    assert out.getvalue() == ""
