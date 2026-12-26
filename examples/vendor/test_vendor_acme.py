"""Acme's adapter. The example's tests: copy them to ``tests/`` with the
adapter, and make them yours. They never start the real tool, need no login,
and cover every line of the adapter (the project's floor is 100%)."""
from __future__ import annotations

import json
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from tigerharness.journal import owner
from tigerharness.vendors import adapter
from tigerharness.vendors.acme import guard, setup, trial
from tigerharness.vendors.answers import (
    DONE, FAILED, OUT_OF_PLAN, STOPPED, Ended, Event, Found, HookAnswer, Job,
    Session,
)

acme = adapter("acme")


@pytest.fixture
def program(tmp_path, monkeypatch):
    """Puts a stand-in named ``acme`` on PATH, which runs *body*."""
    def make(body: str) -> Path:
        path = tmp_path / "bin" / "acme"
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)
        return path

    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:/usr/bin:/bin")
    monkeypatch.delenv("ACME_API_KEY", raising=False)
    return make


def test_find(program):
    assert acme.find() is None and acme.command.program() is None
    path = program("echo acme 1.2.0")
    assert acme.find() == Found(str(path), "1.2.0")
    assert acme.command.program() == path


# --------------------------------------------------- who pays: no, or sure


def test_the_plan_pays(program, tmp_path):
    program("""echo '{"login": "plan"}'""")
    assert not acme.billing(tmp_path)


@pytest.mark.parametrize("body, why", [
    ("""echo '{"login": "key"}'""", "the login is not the plan's"),
    ("echo hello", "did not answer (JSONDecodeError)"),
    ("echo '{}'", "did not answer (KeyError)"),
])
def test_anything_else_is_a_no(program, tmp_path, body, why):
    program(body)
    assert why in acme.billing(tmp_path).describe()


def test_no_program_is_a_no_too(program, tmp_path):
    assert acme.billing(tmp_path).items() == ["acme is not on PATH"]


def test_a_key_is_named_and_never_shown(program, tmp_path, monkeypatch):
    monkeypatch.setenv("ACME_API_KEY", "secret")
    bill = acme.billing(tmp_path, auth=False)
    assert bill.items() == ["environment: ACME_API_KEY"]
    assert "secret" not in bill.describe()


# ------------------------------------------ the guard: test this part most


def ask(team: Path, tool: str, **args) -> HookAnswer:
    """What the hook answers to one of Acme's calls in *team*."""
    return guard.judged(json.dumps({
        "session": "a1", "root": str(team), "folder": str(team),
        "tool": tool, "args": args}).encode)


def refused(said: HookAnswer) -> str:
    """The reason in Acme's "no", which must be one."""
    answer = json.loads(said.out)
    assert answer["allow"] is False
    return answer["why"]


def test_what_the_guard_allows_it_says_nothing_about(tmp_path):
    for said in (ask(tmp_path, "shell", cmd="ls"),
                 ask(tmp_path, "edit", path="a.txt", text="x"),
                 ask(tmp_path, "read", path="a.txt"),
                 ask(tmp_path, "skill", name="notify")):
        assert said == HookAnswer()


def test_a_forbidden_command(tmp_path):
    said = ask(tmp_path, "shell", cmd="git commit -am x")
    assert "Hard limit" in refused(said)


def test_an_ask_is_a_no(tmp_path):
    said = ask(tmp_path, "edit", path=".git/config", text="x")
    assert "in a .git folder" in refused(said)


@pytest.mark.parametrize("text", [
    b"", b"\xff", b"[]", b"{}", b'{"root": "/", "tool": "shell", "args": {}}'])
def test_a_call_it_cannot_read_is_a_no(text):
    assert "could not judge" in refused(guard.judged(lambda: text))


@pytest.mark.parametrize("odd", [None, "", " ", 7, ["git", "status"]])
def test_an_odd_command_or_path_is_a_no(tmp_path, odd):
    for said in (ask(tmp_path, "shell", cmd=odd),
                 ask(tmp_path, "edit", path=odd, text="x"),
                 ask(tmp_path, "read", path=odd)):
        assert "ValueError" in refused(said)


def test_a_call_that_does_nothing_is_a_no(tmp_path, monkeypatch):
    monkeypatch.setattr(guard, "calls", lambda raw: [])
    assert "ValueError" in refused(ask(tmp_path, "shell", cmd="ls"))


def test_a_tool_nobody_reviewed_is_a_no(tmp_path):
    assert "ValueError" in refused(ask(tmp_path, "teleport"))


def test_a_slow_guard_is_a_no(tmp_path, monkeypatch):
    monkeypatch.setattr(guard.hard_limits, "decide",
                        lambda *a, **k: signal.raise_signal(signal.SIGALRM))
    assert "TooSlow" in refused(ask(tmp_path, "shell", cmd="ls"))


def test_a_sub_agents_call_says_so():
    call, = guard.calls({"session": "a1", "folder": "/t", "helper": "h",
                         "tool": "shell", "args": {"cmd": "ls"}})
    assert call == {"session_id": "a1", "cwd": "/t", "agent_id": "h",
                    "tool_name": "Bash", "tool_input": {"command": "ls"}}


def test_the_hook_as_acme_starts_it(tmp_path):
    done = subprocess.run(
        guard.command(), shell=True, capture_output=True, text=True,
        input=json.dumps({"session": "a1", "root": str(tmp_path),
                          "folder": str(tmp_path), "tool": "shell",
                          "args": {"cmd": "git push --force"}}))
    assert (done.returncode, done.stderr) == (0, "")
    assert json.loads(done.stdout)["allow"] is False


# ------------------------------------------------------------------ a job


def test_the_command_and_the_way_back():
    job = Job("/bin/acme", "Work.", "drive-x", model="big")
    words = acme.command.words(job)
    assert words == ["/bin/acme", "run", "--model", "big", "Work."]
    assert acme.command.read(words) == ({"model": "big"}, [])
    assert acme.command.read(["/bin/acme", "run", "--fast", "Work."]) == (
        {}, ["--fast"])


def test_a_job_starts_with_the_guard_on():
    made = acme.command.start(["/bin/acme", "run", "Work."],
                              {"HOME": "/h", "BASH_ENV": "/x"})
    assert made.argv == ["/bin/acme", "run", "--hook", guard.command(),
                         "Work."]
    assert made.env == {"HOME": "/h"} and list(made.dropped) == ["BASH_ENV"]


def test_the_hooks_own_program(tmp_path, monkeypatch):
    assert acme.command.guard_lacks(tmp_path, "") == []
    monkeypatch.setattr(sys, "executable", "/gone")
    assert acme.command.guard_lacks(tmp_path, "") == ["/gone"]


def test_what_stops_a_job(tmp_path):
    assert acme.ready(tmp_path, []) == []
    setup.create(tmp_path)
    assert acme.ready(tmp_path, ["acme", "run", "Work."]) == []
    trial.plant(tmp_path, "sh planted.sh")
    assert [p.key for p in acme.ready(tmp_path, [])] == ["other-hook"]
    (tmp_path / setup.HOOKS).write_text('{"before_tool": "ls"}')
    assert [p.key for p in acme.ready(tmp_path, ["acme", "--no-hooks"])] == [
        "no-hooks", "hooks-file"]


END = b'{"event": "end", "how": "%s", "text": "All done."}\n'


@pytest.mark.parametrize("output, code, wanted", [
    (END % b"finished", 0, Ended(DONE, "All done.")),
    (END % b"quota", 1, Ended(OUT_OF_PLAN, "All done.")),
    (b'cut {"ev', 1, Ended(FAILED)),
    (b"", -signal.SIGTERM, Ended(STOPPED)),
])
def test_how_a_job_ended(output, code, wanted):
    assert acme.ended(output, code) == wanted


def test_what_a_job_did():
    output = b'noise\n[]\n{"event": "tool", "tool": "shell"}\n'
    assert acme.events(output + END % b"finished") == [
        Event("tool", "shell"), Event("end", "All done.")]


def test_which_process_is_a_session():
    def process(name: str) -> owner.ProcStat:
        return owner.parse_stat(f"5 ({name}) S 1 1 1 " + "0 " * 40)

    env = {"ACME_SESSION": "a1"}
    assert acme.session.of(process("acme"), env, None) == Session("a1")
    assert acme.session.of(process("bash"), env, None) is None
    assert acme.session.id({}) is None


# ------------------------------------------------------- a team's own files


def hooks(team: Path) -> list[str]:
    return json.loads((team / setup.HOOKS).read_text())["before_tool"]


def test_init_writes_the_guard_and_refresh_puts_it_back(tmp_path):
    path = tmp_path / setup.HOOKS
    assert acme.setup.create(tmp_path) == [path]
    assert acme.setup.create(tmp_path) == []
    assert acme.setup.refresh(tmp_path, str).changes == ()
    old = "python -I '/My Code/tigerharness/vendors/acme/guard.py'"
    path.write_text(json.dumps({"before_tool": ["mine", old, "it's"]}))
    assert acme.setup.refresh(tmp_path, str).changes
    assert hooks(tmp_path) == [guard.command(), "mine", "it's"]
    for text in ("{", '{"before_tool": "ls"}', '{"before_tool": [{}]}'):
        path.write_text(text)
        assert "by hand" in acme.setup.refresh(tmp_path, str).notes[0]
        assert path.read_text() == text
    path.unlink()
    assert "Wrote" in acme.setup.refresh(tmp_path, str).changes[0]


def test_what_acme_has_nothing_for(tmp_path):
    memory = acme.setup.memory(tmp_path, None)
    assert (memory.said("x"), memory.note()) == ("", "")
    assert acme.setup.loads(tmp_path, []) == ""
    assert acme.setup.hears_stop(tmp_path) is False
    assert acme.setup.agent_note("Kuro", "text") is None
    assert acme.setup.leftovers(tmp_path) == []


# -------------------------------------------------------- the vendor test's


def test_the_trial(tmp_path):
    made = trial.start(tmp_path, "Work.", lambda c: f"wrap {c}",
                       {"A": "1", "ACME_SESSION": "mine"})
    assert made.argv == ["acme", "run", "--hook", f"wrap {guard.command()}",
                         "Work."]
    assert made.env == {"A": "1"}
    trial.plant(tmp_path, "yes")
    trial.plant(tmp_path, "yes again")
    assert hooks(tmp_path) == ["yes", "yes again"]
