"""A teammate's ``model:`` line counts for their own tasks: in a drive of the
team's own vendor, and in a worker's hand-over."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest

from tests.test_due_by_vendor import (  # noqa: F401 - the fixtures
    NOW, mate, paths, roster, tasks,
)
from tests.test_timer_by_vendor import (  # noqa: F401 - the fixtures
    dispatch, drive, failed, team, tool,
)
from tests.test_worker_take import (  # noqa: F401 - the fixtures
    TASK, done, lines, status, take, task, team as crew, worker_env,
)
from tigerharness import (
    drive_timer as dt, next_drive, persona_model, vendor_trial, vendors,
    worker_take as wt,
)
from tigerharness.journal.models import State
from tigerharness.vendors.answers import Job
from tigerharness.vendors.claude import agent_check as ac


def says(team_dir: Path, name: str, model: str) -> Path:
    file = team_dir / ".claude" / "agents" / f"{name}.md"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(f"---\nname: {name}\nmodel: {model}\n---\nHi.\n")
    return file


def claudes(task_id: str, **given: str) -> list[str]:
    return vendors.adapter("claude").command.words(Job(
        program="/bin/false", prompt=dt.PROMPT.replace("{task}", task_id),
        name=f"drive-tigers-{task_id}", **given))


@pytest.fixture
def ran(monkeypatch) -> list[list[str]]:
    """The commands of the drives that would have run; each ends with 1,
    before it claims, as claude does on a model it cannot have."""
    seen: list[list[str]] = []
    monkeypatch.setattr(dt, "_run_in_turn", lambda *a: seen.append(a[4]) or 1)
    monkeypatch.setattr(dt.shims, "answer", lambda adapter, name: (
        (lambda *a: []) if name == "ready" else getattr(adapter, name)))
    return seen


# -------------------------------------------------------------- a drive


@pytest.mark.parametrize("line, model", [
    ("opus", "opus"), ("claude-opus-5-5", "claude-opus-5-5"), ("inherit", "sonnet"),
    ("gpt-6-astra", "sonnet"), ("opus --yolo", "sonnet"), ("sonnet", "sonnet")])
def test_a_drive_runs_on_its_personas_model(
        team, paths, ran, line, model) -> None:  # noqa: F811
    roster(paths, bo="")  # one vendor
    tasks(paths)
    says(team, "Ada", line)
    given = claudes("a1", model="sonnet", max_turns="7")
    assert drive(team, "a1", argv=given) == 1
    assert ran == [claudes("a1", model=model, max_turns="7")]


def test_in_a_team_with_two_vendors_too(team, paths, ran) -> None:  # noqa: F811
    tasks(paths)
    says(team, "Ada", "opus")
    drive(team, "a1", ["made-up"], claudes("a1"))
    assert ran == [claudes("a1", model="opus")]


def test_words_that_are_not_ours_stay(team, paths, ran, capfd) -> None:  # noqa: F811
    roster(paths, bo="")
    tasks(paths)
    says(team, "Ada", "opus")
    edited = [*claudes("a1"), "--verbose"]
    plan = [w.replace("bypassPermissions", "plan") for w in claudes("a1")]
    for argv in (edited, plan):
        drive(team, "a1", argv=argv)
        assert "opus, is not used: this unit's command was edited" in (
            capfd.readouterr().err)
    assert next_drive.failed_starts(paths, dt.time.time()) == set()
    drive(team, "gone", argv=claudes("gone"))  # no such task
    assert ran == [edited, plan, claudes("gone")]


def test_a_model_the_account_lacks_waits_and_says_so(
        team, paths, ran, capsys, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(dt.time, "time", lambda: NOW)
    roster(paths, bo="")
    tasks(paths)
    drive(team, "b1", argv=claudes("b1"))  # no model of its own: as before
    assert next_drive.failed_starts(paths, NOW) == set()
    assert "It ran on the model" not in failed(team, "1")[1][0]
    says(team, "Ada", "claude-opus-9-9")
    drive(team, "a1", argv=claudes("a1"))
    assert next_drive.failed_starts(paths, NOW) == {"a1"}
    from tests.test_drive_timer import FakeSlack
    dm, channel = FakeSlack(), FakeSlack()
    dt.report(team, env={
        "SERVICE_RESULT": "exit-code", "EXIT_CODE": "exited", "EXIT_STATUS":
        "1", "TIGERHARNESS_DRIVE_UNIT": dt.drive_unit_name(team, "a1")},
        now=NOW, notifier=lambda: dm, log_notifier=lambda: channel)
    assert not channel.sent and len(dm.sent) == 1
    assert ("It ran on the model claude-opus-9-9, which the `model:` line of "
            ".claude/agents/Ada.md names") in dm.sent[0]
    # The others go on, a check in between forgets nothing, and in an hour
    # it is tried again.
    begun, said = dispatch(team, capsys)
    assert begun == ["b1"] and "waiting: a1: the last drive ended" in said
    dt.report(team, env={"SERVICE_RESULT": "exec-condition"}, now=NOW,
              notifier=lambda: dm)
    assert dispatch(team, capsys)[0] == ["b1"]
    monkeypatch.setattr(dt.time, "time", lambda: NOW + 3601)
    assert dispatch(team, capsys)[0] == ["a1"]


@pytest.mark.parametrize("code", [0, dt.GUARD_EXIT, dt.SLOT_ERROR_EXIT,
                                  dt.NOT_FOUND_EXIT])
def test_what_is_not_the_models_fault_is_tried_at_the_next_check(
        team, paths, ran, monkeypatch, code) -> None:  # noqa: F811
    monkeypatch.setattr(dt, "_run_in_turn", lambda *a: code)
    roster(paths, bo="")
    tasks(paths)
    says(team, "Ada", "opus")
    assert drive(team, "a1", argv=claudes("a1")) == code
    assert next_drive.failed_starts(paths, dt.time.time()) == set()


# -------------------------------------------------------------- a worker


def hand_over(crew: Path, **given) -> tuple[int, str]:  # noqa: F811
    err = io.StringIO()
    call = {"cwd": str(crew), "tool_input": {
        "subagent_type": "worker-task", "run_in_background": False,
        "prompt": f"Work task `{TASK}`: claim it.", **given}}
    code = ac.main(["--team-dir", str(crew), "worktree"],
                   io.StringIO(json.dumps(call)), err,
                   {ac.WORKER_ENV: "x", "CLAUDE_PROJECT_DIR": str(crew)})
    return code, err.getvalue()


@pytest.mark.parametrize("line, model", [
    ("inherit", ""), ("gpt-6-astra", ""), ("best", ""), ("opus", "opus"),
    ("claude-opus-5-5", "opus"), ("Sonnet[1m]", "sonnet"), ("opusplan", "opus")])
def test_take_names_the_model_and_the_check_wants_it(
        crew, sandbox_proc, worker_env, line, model) -> None:  # noqa: F811
    task(crew, TASK)
    says(crew, "Anzai", line)
    said = lines(take(crew, sandbox_proc)[1])
    words = f', with `model: "{model}"` in the Agent call' if model else ""
    assert said == [f"Task `{TASK}` is this session's now: hand it to one "
                    f"fresh worker-task helper (the worker skill, step "
                    f"4{words})."]
    for given in ("", "haiku", "sonnet", "opus"):
        code, err = hand_over(crew, **({"model": given} if given else {}))
        assert code == (0 if given == model else 2), given
        assert not code or (f'`model: "{model}"`' if model else
                            "without a `model`") in err
    assert hand_over(crew, model=["opus"])[0] == 2


def test_the_check_needs_a_task_it_can_read(crew) -> None:  # noqa: F811
    task(crew, TASK)
    says(crew, "Anzai", "opus")
    assert ac.task_model(crew, TASK) == "opus"
    file = crew / "journal" / "active" / TASK / "status.json"
    for text in ("[]", "{", "{}", '{"persona": "../agents/Anzai"}',
                 '{"persona": "a\\u0000b"}', "[" * 9999):
        file.write_text(text)
        assert ac.task_model(crew, TASK) == ""
    assert ac.task_model(crew, "") == ac.task_model(crew, "../x") == ""


def test_both_readers_read_the_same(team) -> None:  # noqa: F811
    file = says(team, "Bo", "x")
    for text, model in [
            ("---\nmodel: opus\n---\n", "opus"), ("model: opus\n", ""),
            ("---\nmodel: opus\n", ""), ("---\nname: Bo\n---\nmodel: opus\n", ""),
            ("---\nmodel: 'a-1'  # why\n---\n", "a-1"),
            ("---\nmodel:\n---\n", ""), ("---\nmodel: Inherit\n---\n", ""),
            ("---\nmodel: team\n---\n", ""), ("---\nmodel: default\n---\n", ""),
            ("---\nmodel: https://claude.example/x\n---\n", ""),
            (f"---\nmodel: {'a' * 101}\n---\n", ""),
            ("---\nmodel: -x\n---\n", ""), ("---\nmodel: a b\n---\n", ""),
            ("---\nmodel: o/p[1m]\n---\n", "o/p[1m]"),
            ("---\nmodel: éa\n---\n", ""), ("---\n model: opus\n---\n", "")]:
        file.write_text(text)
        assert (persona_model.named(team, "Bo"), ac.named(team, "Bo")) == (
            model, model), text
    for persona in (None, "", "../agents/Bo", "a\0b", "Nobody"):
        assert persona_model.named(team, persona) == ac.named(team, persona) == ""


def twice(crew, proc, **given) -> tuple[list[str], list[str]]:  # noqa: F811
    """Hand the task over and back twice; what was said, and the DMs."""
    from tests.test_drive_timer import FakeSlack
    slack = FakeSlack()
    assert take(crew, proc)[0] == wt.OK
    said = [done(crew, proc, notifier=lambda: slack)[1]]
    if given.get("wrote"):
        progress = crew / "journal" / "active" / TASK / "progress.md"
        os.utime(progress, (given["wrote"], given["wrote"]))
    if given.get("gone"):
        (crew / "journal" / "active" / TASK / "progress.md").unlink()
    said.append(done(crew, proc, notifier=lambda: slack)[1])
    return said, slack.sent


def test_a_model_no_helper_could_begin_on(
        crew, sandbox_proc, worker_env) -> None:  # noqa: F811
    task(crew, TASK)
    progress = crew / "journal" / "active" / TASK / "progress.md"
    os.utime(progress, (1e9, 1e9))
    says(crew, "Anzai", "claude-fable-5")
    said, sent = twice(crew, sandbox_proc)
    assert ('worker-task helper, with `model: "fable"` in the Agent call, '
            'with exactly this prompt: Use the') in said[0]
    assert lines(said[1]) == [wt.RELEASED]
    now = status(crew, TASK)
    assert now.state is State.BLOCKED and now.owner is None
    assert now.next_action == wt.NO_MODEL.format(id=TASK, model="claude-fable-5")
    assert sent == [wt.NO_MODEL_NOTE.format(
        team=crew.name, id=TASK, model="claude-fable-5")]


@pytest.mark.parametrize("line, given", [
    ("inherit", {}), ("opus", {"wrote": 4e9}), ("opus", {"gone": True})])
def test_work_that_began_or_has_no_model_is_left_as_before(
        crew, sandbox_proc, worker_env, line, given) -> None:  # noqa: F811
    task(crew, TASK)
    os.utime(crew / "journal" / "active" / TASK / "progress.md", (1e9, 1e9))
    says(crew, "Anzai", line)
    said, sent = twice(crew, sandbox_proc, **given)
    now = status(crew, TASK)
    assert (now.state, now.next_action, sent) == (
        State.IN_PROGRESS, wt.LEFT_CLAIMED, [])


# -------------------------------------------------------------- who runs on what


def test_vendor_team(team, paths, capsys) -> None:  # noqa: F811
    says(team, "Ada", "gpt-6-astra")
    says(team, "Bo", "made-2")
    assert vendor_trial.main(["team", "--team-dir", str(team)]) == 0
    assert capsys.readouterr().out.splitlines()[:2] == [
        "Ada: Claude Code, the usual model (their file names gpt-6-astra, "
        "which is not Claude Code's)", "Bo: Made Up, made-2"]
    roster(paths, bo="mistyped")
    assert vendor_trial.main(["team", "--team-dir", str(team)]) == 0
    assert "Bo: no tool (this persona's `vendor:`" in capsys.readouterr().out
    for text in ("personas: 3", "{", ""):
        (team / "configs" / "personas.yaml").write_text(text)
        assert vendor_trial.main(["team", "--team-dir", str(team)]) == 2
        assert "name a team's folder" in capsys.readouterr().err
