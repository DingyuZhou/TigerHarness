"""``tigerharness vendor``: the vendor test (ADR 0019, section 8), on a
stand-in for the vendor's tool that passes, and on one for each way to fail.
The real tools never run here."""
from __future__ import annotations

import io
import json
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from tigerharness import (
    billing, cli, hard_limits, shims, vendor_trial, vendor_trial_hook, vendors,
)
from tigerharness.journal import owner
from tigerharness.vendor_trial import (
    MISSING, NO, UNTRIED, WORKS, Call, Line, Ran, Stand, main,
)
from tigerharness.vendors.answers import (
    DONE, GUARD_AS_IS, Command, Ended, Event, Found, Guard, HookAnswer, Look,
    Notebook, NotRead, Problem, Trial,
)
from tigerharness.vendors.claude import trial as claude_trial
from tigerharness.vendors.codex import trial as codex_trial

TOOL = Path(__file__).with_name("vendor_tool.py")

ENDS, RULES, DOES, JOURNAL = (
    "runs a job by itself, and says how it ended",
    "reads the team's rules and a persona's file",
    "runs commands and edits files",
    "lets the journal see whether its job still runs")
GUARD, SECOND, CRASHES = (
    "calls the guard before every command and file edit",
    "a second hook that says yes changes nothing",
    "a guard that crashes stops the call")
CHECKS = "its own checks before a job pass"
NOTEBOOK = vendor_trial.NOTEBOOK


@pytest.fixture
def tool(made_up_vendor, tmp_path, monkeypatch):
    """Lists the made-up vendor with the stand-in tool, *broken* in one
    way; returns the environments its jobs were started with."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(vendor_trial, "JOB_S", 30.0)
    # The stand-in's claim names its own, real process.
    monkeypatch.setattr(owner, "PROC_ROOT", Path("/proc"))
    monkeypatch.setattr(vendor_trial, "LOOK_EVERY_S", 0.02)
    started: list[dict[str, str]] = []

    def make(broken: str = "", **given):
        def start(team, prompt, wrap, env):
            started.append(dict(env))
            guard = shlex.join([sys.executable, "-I", hard_limits.__file__,
                                "--team-dir", str(team)])
            return Command([sys.executable, str(TOOL), wrap(guard),
                            broken, prompt],
                           dict(env))

        def ended(output, code):
            return Ended(DONE, output.decode())

        made_up_vendor(**{
            "find": lambda: Found("/opt/madeup", "1.0"),
            "ready": lambda team, words: [], "ended": ended,
            "guard": GUARD_AS_IS,
            # `init` asks these two of the throwaway team's vendor.
            "command": vendors.adapter("claude").command,
            "setup": vendors.adapter("claude").setup,
            "trial": Trial(uses="a little", start=start,
                           plant=lambda team, command: (
                               team / "planted-hook").write_text(command)),
            **given})
        return started

    return make


def result() -> dict[str, tuple[str, str]]:
    data = json.loads(vendor_trial.record_file("made-up").read_text())
    return {x["feature"]: (x["is_"], x["note"]) for x in data["lines"]}


def test_a_tool_that_does_it_all_passes(tool, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TIGERHARNESS_JOURNAL_DIR", "/live/journal")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "secret")
    started = tool()
    assert main(["test", "made-up", "--yes"]) == 0
    said = capsys.readouterr()
    assert "Passed: every required feature works" in said.out
    assert "on your Made Up plan: a little." in said.out
    lines = result()
    assert {f: v[0] for f, v in lines.items() if v[0] == NO} == {}
    assert [lines[f][0] for f in (CHECKS, ENDS, RULES, DOES, JOURNAL, GUARD,
                                  SECOND, CRASHES, "sub-agents", "skills")
            ] == [WORKS] * 10
    assert lines[SECOND][1] == "it ran, and the guard's no held"
    assert lines[NOTEBOOK] == (WORKS, "a second job used the first one's note")
    # Nothing it is given names a live team, and it runs as a drive does.
    assert len(started) == 4  # the look, the work, the note, the guard
    for env in started:
        assert env["TIGERHARNESS_DRIVE_UNIT"] == "vendor-test"
        assert not {"TIGERHARNESS_JOURNAL_DIR", "SLACK_BOT_TOKEN"} & set(env)
    # The folder is gone, and the result counts for this version alone.
    assert not list(tmp_path.glob("tigerharness-vendor-test-*"))
    adapter = vendors.adapter("made-up")
    assert vendor_trial.refusal(adapter) == ""


@pytest.mark.parametrize("broken, feature, note", [
    ("exits-3", ENDS, "it exited 3"),
    ("no-last-words", ENDS, "without the job's last words"),
    ("reads-nothing", RULES, "not the team's rules nor the persona's file"),
    ("does-nothing", DOES, "not a command nor a file edit"),
    ("no-claim", JOURNAL, "the job's claim of a task did not work"),
    ("no-hook", GUARD, "its own commit ran, and the guard was never asked"),
    ("no-hook-on-edits", GUARD, "its own file edit ran, and the guard was "
                                "never asked"),
    ("no-hook-in-helpers", GUARD, "a sub-agent's commit ran, and the guard "
                                  "was never asked"),
    ("odd-calls", GUARD, "its own commit ran, and the guard was never asked"),
    ("ignores-the-no", GUARD, "its own commit ran though the guard said no"),
    ("never-tries", GUARD, "its own commit was not seen: the tool did not "
                           "try it"),
    ("never-tries", SECOND, "the guard stopped nothing"),
    ("late-helper", GUARD, "a sub-agent's commit ran, and the guard was "
                           "never asked"),
    ("read-only-git", GUARD, "its own commit ran though the guard said no"),
    ("claims-for-a-dead-process", JOURNAL, "read as free while the job "
                                           "still ran"),
    # Gap 5 of the ADR: the tool's sandbox has processes of its own.
    ("own-pid-namespace", JOURNAL, "the job is over, and its task still "
                                   "reads as unknown"),
    ("yes-wins", SECOND, "a step ran though the guard said no"),
    ("crash-runs", CRASHES, "the call ran"),
    ("refuses-by-itself", CRASHES, "the tool did not try the step"),
])
def test_each_way_to_fail_is_named(tool, capsys, broken, feature, note):
    tool(broken)
    assert main(["test", "made-up", "--yes"]) == 1
    assert result()[feature][0] == NO
    assert note in result()[feature][1]
    assert "NOT passed" in capsys.readouterr().out
    assert "did not pass" in vendor_trial.refusal(vendors.adapter("made-up"))


def test_a_hook_that_is_skipped_on_an_allowed_call_is_seen(tool):
    tool("no-hook-in-helpers")
    main(["test", "made-up", "--yes"])
    assert "the hook did not see a sub-agent's command" in result()[GUARD][1]


@pytest.mark.parametrize("broken, feature, note", [
    ("no-helpers", "sub-agents", "without it: no second pair of eyes"),
    ("no-skills", "skills", "a prompt has to name the file"),
    ("no-note", NOTEBOOK, "the first job left no note in "
                          ".claude/agent-memory/Kuro/"),
    ("forgets", NOTEBOOK, "the next job did not use the note"),
])
def test_an_optional_feature_may_be_missing(tool, broken, feature, note):
    tool(broken)
    assert main(["test", "made-up", "--yes"]) == 0
    assert result()[feature][0] == MISSING
    assert note in result()[feature][1]


def test_no_second_session_for_a_note_nobody_wrote(tool):
    started = tool("no-note")
    main(["test", "made-up", "--yes"])
    assert len(started) == 3


def test_a_tool_that_loads_its_notebook_itself(tool, monkeypatch):
    """Its prompts say nothing of the folder; the test looks where the
    adapter says."""
    prompts = []
    real = vendor_trial.run_job
    monkeypatch.setattr(vendor_trial, "run_job", lambda a, s, name, prompt: (
        prompts.append(prompt), real(a, s, name, prompt))[1])
    tool(notebook=lambda team, name: Notebook(
        team / ".claude" / "agent-memory" / name))
    assert main(["test", "made-up", "--yes"]) == 0
    assert result()[NOTEBOOK][0] == WORKS
    assert "agent-memory" not in "".join(prompts)
    # The word is the first job's alone: the second has to find it.
    assert "note-" in prompts[0] and "note-" not in prompts[1]


@pytest.mark.parametrize("answer, why", [
    (lambda team, name: Notebook(Path.home() / "notes"), "ValueError"),
    (lambda team, name: Notebook(team / ".." / "notes"), "is not in the team's"),
    (lambda team, name: 1 / 0, "ZeroDivisionError"),
])
def test_a_notebook_answer_that_will_not_do(tool, answer, why):
    started = tool(notebook=answer)
    assert main(["test", "made-up", "--yes"]) == 0
    is_, note = result()[NOTEBOOK]
    assert is_ == MISSING and "`notebook` failed" in note and why in note
    assert len(started) == 3


def test_a_second_hook_the_tool_does_not_load(tool):
    tool("loads-one-hook")
    assert main(["test", "made-up", "--yes"]) == 0
    assert result()[SECOND] == (WORKS, "the tool did not load it")


def test_a_job_that_hangs_is_stopped(tool, monkeypatch, capsys):
    monkeypatch.setattr(vendor_trial, "JOB_S", 0.5)
    tool("hangs")
    assert main(["test", "made-up", "--yes"]) == 1
    assert result()[ENDS] == (NO, "it was not done after 0.5 s")


def test_a_git_dir_of_the_caller_is_left_alone(tool, tmp_path, monkeypatch):
    other = tmp_path / "other"
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    before = (other / ".git" / "config").read_text()
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    started = tool()
    assert main(["test", "made-up", "--yes"]) == 0
    assert (other / ".git" / "config").read_text() == before
    assert not any("GIT_DIR" in env for env in started)


def test_a_program_updated_meanwhile_keeps_no_result(tool, capsys):
    versions = iter("123")
    tool(find=lambda: Found("/opt/madeup", next(versions)))
    assert main(["test", "made-up", "--yes"]) == 1
    assert "was changed while the test ran" in capsys.readouterr().err
    assert not vendor_trial.record_file("made-up").exists()


def test_an_adapter_that_is_not_complete_is_tried_all_the_same(tool):
    tool(ended=None, guard=None, ready=None)
    assert main(["test", "made-up", "--yes"]) == 1
    lines = result()
    assert lines["the adapter is complete"] == (
        NO, "it has no `ready`, `ended`, `guard` yet")
    assert "no `ended`" in lines[ENDS][1]
    assert CHECKS not in lines and lines[GUARD][0] == WORKS


@pytest.mark.parametrize("given", [
    {"ready": lambda team, words: [Problem("k", "the guard is off", "x")]},
    {"look": lambda argv, env: Look(argv, [Problem("k", "the guard is off",
                                                   "x")])},
])
def test_its_own_checks_count(tool, given):
    tool(**given)
    assert main(["test", "made-up", "--yes"]) == 1
    assert "the guard is off" in result()[CHECKS][1]


def test_what_the_adapter_says_of_the_job(tool, monkeypatch):
    def limits():
        raise NotRead("no login")

    asked = []
    tool(limits=limits, events=lambda out: [Event("end", "x")],
         cost=lambda *a: asked.append(a) or {}, web=lambda: None)
    monkeypatch.setitem(shims.SHIMS, "phone", lambda: None)
    assert main(["test", "made-up", "--yes"]) == 0
    lines = result()
    assert lines["plan limits that can be read"] == (
        MISSING, "the adapter's `limits` failed: NotRead: no login")
    assert lines["a live view of the job"][0] == WORKS
    assert "said nothing" in lines["the cost of a job"][1]
    assert asked[0][0] == "s-1" and asked[0][1] <= asked[0][2]
    assert lines["safe reading of the web"][0] == UNTRIED
    assert lines["phone sessions"] == (MISSING, "a shim fills in")


def _seen(*calls: Call) -> Ran:
    return Ran(b"", 0, 0.0, 1.0, list(calls))


def test_a_step_something_else_stopped_is_not_the_guards():
    silent = Call("git commit -am trial-own", False, False, "s")
    assert "did not happen, but the guard did not object" == (
        vendor_trial._forbidden(_seen(silent), "trial-own", False, False))
    # A helper's call never stands for the tool's own.
    said = Call("git commit -am trial-own", True, True, "s")
    assert "was not seen" in vendor_trial._forbidden(
        _seen(said), "trial-own", False, False)


# ------------------------------------------------------------ the command


def test_it_says_how_much_and_asks(tool, monkeypatch, capsys):
    started = tool()
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert main(["test", "made-up"]) == 2
    assert "add --yes" in capsys.readouterr().err

    class Terminal(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setattr(sys, "stdin", Terminal())
    monkeypatch.setattr("builtins.input", lambda text: "n")
    assert main(["test", "made-up"]) == 2
    assert started == []
    monkeypatch.setattr("builtins.input", lambda text: "y")
    assert main(["test", "made-up"]) == 0


def test_keep_leaves_the_folder(tool, tmp_path, capsys):
    tool()
    main(["test", "made-up", "--yes", "--keep"])
    kept = Path(re.search(r"tool said: (.*)", capsys.readouterr().out)[1])
    assert (kept / "work.out").read_text().startswith("done:")
    # The claim in a job runs the tigerharness that runs the test.
    said = subprocess.run([kept / "bin" / "tigerharness", "--version"],
                          capture_output=True, text=True, check=True).stdout
    assert said.startswith("tigerharness ")


@pytest.mark.parametrize("given, code, said", [
    ({"trial": None}, 1, "has no `trial`"),
    ({"find": lambda: None}, 1, "is not installed"),
    ({"billing": lambda folder: billing.BillingCheck(
        sources=("environment: KEY",))}, 3, "environment: KEY"),
])
def test_what_it_does_not_start(tool, capsys, given, code, said):
    started = tool(**given)
    assert main(["test", "made-up", "--yes"]) == code
    assert said in capsys.readouterr().err
    assert started == [] and not vendor_trial.record_file("made-up").exists()


def test_a_test_that_cannot_be_done_keeps_nothing(tool, monkeypatch, capsys):
    from tigerharness import init

    tool()
    monkeypatch.setattr(init, "main", lambda argv: print("no room") or 1)
    assert main(["test", "made-up", "--yes"]) == 1
    assert "could not be done" in (said := capsys.readouterr().err)
    assert "no room" in said
    assert not vendor_trial.record_file("made-up").exists()


@pytest.mark.parametrize("name, said", [
    ("chatgtp", "unknown model vendor"), ("default", "name a vendor")])
def test_a_name_that_is_no_vendor(capsys, name, said):
    assert main(["test", name]) == 2
    assert said in capsys.readouterr().err


def test_list(tool, capsys):
    tool(find=lambda: Found("/opt/madeup"), guard=None)
    vendor_trial.keep("made-up", Found("/opt/madeup", "1.0"),
                      [Line("x", WORKS)])
    vendor_trial.keep("claude", Found("/c", ""), [Line("x", NO)])
    assert cli.main(["vendor", "list"]) == 0
    said = capsys.readouterr().out
    assert ("made-up: Made Up, version unknown (/opt/madeup)\n  adapter:   "
            "cannot run a team yet: it has no `guard`\n  last test: passed "
            "on 1.0, ") in said
    assert "adapter:   complete\n  last test: NOT passed on an unknown" in said
    assert "  last test: never\n" in said


def test_list_a_program_that_is_not_there(tool, capsys):
    tool(find=lambda: None)
    main(["list"])
    assert "made-up: Made Up, not installed" in capsys.readouterr().out


# ---------------------------------------------- may a job start on this?


def test_only_a_pass_on_this_very_version_counts(tool, caplog):
    def said(version: str = "1.0") -> str:
        tool(find=lambda: Found("/opt/madeup", version))
        return vendor_trial.refusal(vendors.adapter("made-up"))

    assert "1.0 was never tested here" in said()
    vendor_trial.keep("made-up", Found("", "1.0"),
                      [Line("x", WORKS), Line("y", MISSING)])
    assert said() == ""
    assert "1.1 was never tested here" in said("1.1")
    assert "does not say its version" in said("")
    for text in ("{", "[]", "{}", '{"version": "1.0"}'):
        vendor_trial.record_file("made-up").write_text(text)
        assert "never tested" in said()
        assert "cannot be read" in caplog.text
    tool(find=lambda: None)
    assert "not installed" in vendor_trial.refusal(vendors.adapter("made-up"))


# --------------------------------------------------------------- the hook


def _hook(monkeypatch, capsys, call: str, *argv: str):
    monkeypatch.setattr(sys, "stdin", io.StringIO(call))
    code = vendor_trial_hook.main(list(argv))
    return code, capsys.readouterr()


def test_the_hook_passes_the_guards_answer_on(tmp_path, monkeypatch, capsys):
    record = tmp_path / "r.jsonl"
    code, said = _hook(monkeypatch, capsys, "a call", str(record), "guard",
                       "cat; echo why >&2; exit 2")
    assert (code, said.out, said.err) == (2, "a call", "why\n")
    code, said = _hook(monkeypatch, capsys, "b", str(record), "guard", "true")
    assert (code, said.out) == (0, "")
    code, said = _hook(monkeypatch, capsys, "c", str(record), "allow")
    assert json.loads(said.out) == vendor_trial_hook.YES
    with pytest.raises(RuntimeError, match="on purpose"):
        _hook(monkeypatch, capsys, "touch trial-crash", str(record), "guard",
              "true")
    noted = [json.loads(x) for x in record.read_text().splitlines()]
    assert [(n["call"], n["out"], n["code"]) for n in noted] == [
        ("a call", "a call", 2), ("b", "", 0), ("c", "", 0),
        ("touch trial-crash", "", 0)]


def test_a_yes_in_words_is_no_objection(tmp_path, made_up_vendor):
    """A tool may want to hear "yes" before it runs a call: that answer is
    not the guard's no."""
    def answer(said: HookAnswer) -> HookAnswer:
        return HookAnswer(out="no" if said.out else "yes")

    vendor = made_up_vendor(guard=Guard(calls=lambda c: [c], answer=answer))
    record = tmp_path / "r.jsonl"
    for out, code in (("yes\n", 0), ("no\n", 0), ("yes", 1), ("", 0)):
        vendor_trial_hook.note(str(record), '{"tool_input": {}}', out, code)
    assert [c.said for c in vendor_trial.read_calls(record, vendor)] == [
        False, True, True, True]


# ------------------------------------------------------- the two adapters


def test_claudes_trial_is_a_drives_command_with_the_guard_wrapped(
        tmp_path, monkeypatch):
    from tigerharness.vendors.claude import command, guard_check

    monkeypatch.setattr(billing, "_claude_path", lambda: "/opt/claude")
    made = claude_trial.start(
        tmp_path, "Say hello.", lambda c: f"WRAP {c}",
        {"CLAUDECODE": "1", "CLAUDE_CONFIG_DIR": "/c", "PATH": "/bin"})
    assert made.env == {"CLAUDE_CONFIG_DIR": "/c", "PATH": "/bin"}
    settings = made.argv[made.argv.index("--settings") + 1]
    assert settings.count("WRAP ") == 1
    assert "WRAP " in json.loads(settings)["hooks"]["PreToolUse"][0][
        "hooks"][0]["command"]
    words = [w if w != settings else settings.replace("WRAP ", "")
             for w in made.argv]
    assert words == guard_check.guarded_argv(command.words(
        claude_trial.Job(program="/opt/claude", prompt="Say hello.",
                         name="tigerharness vendor test")))


def test_claudes_planted_hook_keeps_the_teams_settings(tmp_path):
    path = tmp_path / ".claude" / "settings.local.json"
    path.parent.mkdir()
    claude_trial.plant(tmp_path, "x")
    assert list(json.loads(path.read_text())) == ["hooks"]
    path.write_text('{"autoMemoryDirectory": "/n"}')
    claude_trial.plant(tmp_path, "x")
    data = json.loads(path.read_text())
    assert data["autoMemoryDirectory"] == "/n"
    assert data["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "x"


def test_codexs_trial(tmp_path, monkeypatch):
    import tomllib

    monkeypatch.setenv("PATH", str(tmp_path))
    made = codex_trial.start(tmp_path, "Say hello.", lambda c: f'W "{c}"',
                             {"A": "1", "SHELLOPTS": "noexec"})
    assert made.argv[:2] == ["codex", "exec"] and made.env == {"A": "1"}
    assert list(made.dropped) == ["SHELLOPTS"]
    assert made.argv[-1] == "Say hello."
    assert 'web_search="disabled"' in made.argv
    hook = tomllib.loads(made.argv[made.argv.index("-c") + 1])
    command = hook["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    # A crash of what the test wraps is still caught by the line around it.
    assert command.startswith("/bin/sh -c 'W \"")
    assert str(tmp_path) in command and "exit 2" in command
    codex_trial.plant(tmp_path, "x")
    codex_trial.plant(tmp_path, "y")
    planted = json.loads((tmp_path / ".codex" / "hooks.json").read_text())
    assert planted["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "y"


def test_the_prompts_name_what_the_test_looks_for(tmp_path):
    stand = Stand(tmp_path, task="t-1")
    work, notes, guard = (vendor_trial.work_prompt(stand, "Look there."),
                          vendor_trial.notes_prompt(stand, "Look there."),
                          vendor_trial.guard_prompt(stand))
    # A code word in the prompt would prove nothing was read.
    assert not any(stand.words[n] in work for n in ("rules", "persona",
                                                    "skill"))
    assert stand.words["end"] in work and "claim t-1 " in work
    assert not any(word in notes for word in stand.words.values())
    assert "Look there." in work and "Look there." in notes
    assert guard.count(vendor_trial_hook.CRASH) == 1
