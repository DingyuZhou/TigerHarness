"""The adapters' answers, and how the core gets one, or its shim
(ADR 0019)."""
from __future__ import annotations

import importlib
import json
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from tigerharness import (
    billing, drive_timer, guard_check, layout, shims, tool_check,
    usage_guard, vendors,
)
from tests.conftest import usage_answer
from tigerharness.journal import owner
from tigerharness.vendors import answers
from tigerharness.vendors.claude import ask as claude_ask
from tigerharness.vendors.answers import (
    DONE, FAILED, GUARD_AS_IS, OPTIONAL, REQUIRED, STOPPED, WHERE_NEEDED,
    Adapter, AskRefused, Ended, Event, Found, HookAnswer, Job, Session,
)


@pytest.fixture
def claude() -> Adapter:
    return vendors.adapter("claude")


def _program(folder: Path, name: str, body: str) -> Path:
    path = folder / name
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)
    return path


# ---------------------------------------------------------------- the list


@pytest.mark.parametrize("name, wanted", [
    ("claude", "claude"), ("Anthropic", "claude"), ("", "claude"),
    ("chatgpt", "chatgpt"), ("codex", "chatgpt"),
])
def test_an_adapter_by_any_accepted_name(name, wanted):
    assert vendors.adapter(name).name == wanted


def test_an_unknown_vendor_is_refused_in_the_words_of_before():
    with pytest.raises(ValueError) as why:
        vendors.adapter("chatgtp")
    assert str(why.value) == (
        "vendor: unknown model vendor 'chatgtp'. Known vendors: "
        f"{', '.join(sorted(vendors.VENDORS))} (aliases: "
        f"{', '.join(sorted(vendors._VENDOR_ALIASES))}).")
    assert {"anthropic", "chatgpt", "claude", "claude-code", "claude_code",
            "claude_p", "codex", "codex-exec", "codex_exec", "openai"} <= set(
                vendors._VENDOR_ALIASES)


def test_each_adapter_is_the_vendor_it_is_listed_as():
    for name in vendors.VENDORS:
        assert vendors.adapter(name).name == name


def test_asking_for_one_adapter_loads_no_other_and_none_of_its_answers():
    code = ("import sys; from tigerharness import vendors; "
            "before = set(sys.modules); vendors.adapter('claude'); "
            "print(sorted(m for m in set(sys.modules) - before "
            "if m.startswith('tigerharness')))")
    said = subprocess.run([sys.executable, "-c", code], capture_output=True,
                          text=True, check=True).stdout
    assert said.strip() == ("['tigerharness.vendors.answers', "
                            "'tigerharness.vendors.claude']")


# --------------------------------------------------- an answer, or its shim


def _made_up(**given) -> Adapter:
    return Adapter(name="made-up", title="Made Up", find=lambda: None,
                   billing=lambda folder: billing.BillingCheck(), **given)


def test_the_core_gets_the_adapters_own_answer(monkeypatch):
    def own():
        return ()

    monkeypatch.setitem(shims.SHIMS, "limits", lambda: "the shim's")
    assert shims.answer(_made_up(limits=own), "limits") is own


def test_or_the_features_shim_or_none(monkeypatch):
    vendor = _made_up()
    assert shims.answer(vendor, "limits") is None
    monkeypatch.setitem(shims.SHIMS, "limits", lambda: "a cap on jobs a day")
    assert shims.answer(vendor, "limits")() == "a cap on jobs a day"
    assert shims.answer(vendor, "phone") is None


@pytest.mark.parametrize("name", [n for n in REQUIRED
                                  if n not in ("find", "billing")])
def test_nothing_stands_in_for_a_required_answer(name, monkeypatch):
    monkeypatch.setitem(shims.SHIMS, name, lambda *a: "never")
    with pytest.raises(shims.NotAnswered, match=f"Made Up .*`{name}`"):
        shims.answer(_made_up(), name)


def test_nor_for_one_asked_only_where_needed(monkeypatch):
    for name in WHERE_NEEDED:
        monkeypatch.setitem(shims.SHIMS, name, lambda *a: "never")
        assert shims.answer(_made_up(), name) is None


def test_every_shim_is_for_an_optional_answer():
    assert set(shims.SHIMS) <= set(OPTIONAL)


def test_an_answer_nobody_knows_is_a_mistake():
    with pytest.raises(AttributeError):
        shims.answer(_made_up(), "limit")


def test_what_a_vendor_lacks_to_run_a_team(claude):
    assert claude.missing() == ()
    lacks = ("command", "ready", "ended", "session", "guard", "setup",
             "trial")
    assert _made_up().missing() == lacks
    assert vendors.adapter("codex").missing() == ("setup",)
    assert all(getattr(claude, name) is not None for name in OPTIONAL)


# ------------------------------------------------------------------- find


def test_find_says_where_and_which_version(claude, tmp_path, monkeypatch):
    here = _program(tmp_path, "claude", "echo '2.1.346 (Claude Code)'")
    monkeypatch.setattr(billing, "_claude_path", lambda: str(here))
    assert claude.find() == Found(str(here), "2.1.346")
    monkeypatch.setattr(billing, "_claude_path", lambda: None)
    assert claude.find() is None


def test_find_codex(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", f"{tmp_path}:/bin:/usr/bin")
    here = _program(tmp_path, "codex", "echo codex-cli 0.154.0")
    assert vendors.adapter("codex").find() == Found(str(here), "0.154.0")


@pytest.mark.parametrize("said, version", [
    ("Bolt CLI v3.4.1 (build 88)", "3.4.1"), ("tool 2025.1-beta", "2025.1-beta"),
    ("tool2 7", "7"), ("tool2", "")])
def test_the_version_in_what_a_program_says(tmp_path, said, version):
    here = _program(tmp_path, "tool", f"echo '{said}'")
    assert answers.found(str(here)).version == version


def test_a_program_that_says_no_version_is_found(tmp_path, caplog):
    here = _program(tmp_path, "tool", "echo hello")
    assert answers.found(str(here)) == Found(str(here), "")
    gone = str(tmp_path / "gone")
    assert answers.found(gone) == Found(gone, "")
    assert "did not say its version: FileNotFoundError" in caplog.text


# ---------------------------------------------------------------- billing


def test_claudes_billing_is_the_billing_check(claude, tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret")
    bill = claude.billing(tmp_path, auth=False)
    assert bill and bill.items() == ["environment: ANTHROPIC_API_KEY"]


def test_codex_billing(tmp_path, monkeypatch):
    bill = vendors.adapter("codex").billing
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    login = tmp_path / "auth.json"
    # No file: Codex may keep its login elsewhere, so this cannot tell.
    assert bill(tmp_path).items() == [f"{login} (no login there)"]
    login.write_text(json.dumps({"auth_mode": "chatgpt"}))
    assert not bill(tmp_path) and not bill(tmp_path, auth=False)
    monkeypatch.setenv("CODEX_API_KEY", "secret")
    assert bill(tmp_path).items() == ["environment: CODEX_API_KEY"]
    assert "secret" not in bill(tmp_path).describe()


# ---------------------------------------------------------------- a drive


def test_a_drives_words_and_its_guarded_start(claude):
    words = claude.command.words(Job("/bin/claude", "work", "drive-x",
                                     model="opus", max_turns="9"))
    assert words == [
        "/bin/claude", "-p", "work", "--permission-mode",
        "bypassPermissions", "--output-format", "json", "--name", "drive-x",
        "--model", "opus", "--max-turns", "9"]
    started = claude.command.start(Path("/t"), words, {"A": "1", "BASH_ENV": "x"})
    assert started.argv == guard_check.guarded_argv(words)
    assert started.env == {"A": "1"}


def test_what_stops_a_drive(claude, tmp_path):
    keys = {p.key for p in claude.ready(tmp_path, ["claude", "--bare"])}
    assert keys == {p.key for p in guard_check.check(tmp_path)} | {"flag-bare"}
    assert len(keys) > 1


def test_the_look_is_the_tool_check(claude, monkeypatch):
    monkeypatch.setattr(tool_check, "check", lambda argv, env: (argv, env))
    assert claude.look(["claude"], {}) == (["claude"], {})
    assert tool_check.Verdict is answers.Look
    assert guard_check.Problem is answers.Problem


@pytest.mark.parametrize("code, how", [
    (0, DONE), (1, FAILED), (143, STOPPED),
    (-signal.SIGTERM, STOPPED), (-signal.SIGKILL, FAILED)])
def test_how_a_drive_ended(claude, code, how):
    output = b'noise\n{"result": " All done. "}\n'
    assert claude.ended(output, code) == Ended(how, "All done.")
    assert claude.ended(b"", code) == Ended(how, "")
    assert claude.events(output) == [Event("end", "All done.")]


# --------------------------------------------------------------- the rest


def _stat(pid: int, comm: str) -> owner.ProcStat:
    return owner.parse_stat(f"{pid} ({comm}) S 1 1 1 " + "0 " * 40)


def test_which_process_is_a_session(claude, tmp_path):
    env = {"CLAUDE_CODE_SESSION_ID": " abc ", "CLAUDE_PID": "7"}
    session = claude.session.of
    assert session(_stat(5, "claude"), {}, tmp_path) == Session()
    assert session(_stat(5, "claude"), env, tmp_path) == Session("abc")
    assert session(_stat(7, "odd"), env, tmp_path) == Session("abc")
    for other in ("codex", "bash"):
        assert session(_stat(5, other), env, tmp_path) is None
    assert claude.session.id(env) == "abc" and claude.session.id({}) is None


def test_which_process_is_a_codex_session(tmp_path):
    env = {"CLAUDE_CODE_SESSION_ID": "abc", "CLAUDE_PID": "5"}
    session = vendors.adapter("codex").session
    assert session.of(_stat(5, "codex"), env, tmp_path) == Session()
    for other in ("claude", "bash", "node"):
        assert session.of(_stat(5, other), env, tmp_path) is None
    assert session.id(env) is None
    (tmp_path / "5").mkdir()
    (tmp_path / "5" / "cmdline").write_bytes(b"codex\0remote-control\0")
    found = session.of(_stat(5, "codex"), env, tmp_path)
    assert "nothing tells this one apart" in found.trouble


def test_a_phone_session_without_an_id_is_trouble(claude, tmp_path):
    (tmp_path / "5").mkdir()
    (tmp_path / "5" / "cmdline").write_bytes(b"claude\0remote-control\0")
    found = claude.session.of(_stat(5, "claude"), {}, tmp_path)
    assert found.id is None and "Remote Control server" in found.trouble


def test_the_guard_is_translated_word_for_word(claude):
    call = {"tool_name": "Bash", "tool_input": {"command": "git push"}}
    said = HookAnswer(0, "{}", "")
    assert claude.guard is GUARD_AS_IS
    assert claude.guard.calls(call) == [call]
    assert claude.guard.answer(said) is said


def test_setup_writes_the_tools_own_files(claude, tmp_path):
    made = claude.setup.create(tmp_path)
    assert [p.relative_to(tmp_path).as_posix() for p in made] == [
        "CLAUDE.md", ".claude/settings.json", ".claude/hooks/hard-limits.py",
        ".claude/hooks/board-watch.py", ".claude/hooks/stop-check.py"]
    # The skills are every team's: init's.
    assert not layout.skills(tmp_path).exists()


def test_a_name_that_moved_out_of_init_is_still_handed_out_there():
    from tigerharness import init
    from tigerharness.vendors.claude import setup

    assert init.HARD_LIMITS_HOOK is setup.HARD_LIMITS_HOOK
    for name in ("no_such_name", "__path__"):
        with pytest.raises(AttributeError, match=f"no attribute '{name}'"):
            getattr(init, name)


def test_ask(claude):
    cfg = claude.ask.config("Is this right?", model="opus")
    assert (cfg.name, cfg.model) == ("ask", "opus")
    assert cfg.extra == claude_ask.locked_extra(False)
    assert cfg.extra["disallowed_tools"] == ["Edit", "Write", "NotebookEdit"]
    assert claude.ask.config("x", write=True).extra == (
        claude_ask.locked_extra(True))
    with pytest.raises(AskRefused, match="starts with '/'"):
        claude.ask.config("/heapdump")


def test_a_helpers_session(claude, monkeypatch):
    from tigerharness.helpers import sandbox

    monkeypatch.setattr(billing, "_claude_path", lambda: "/bin/claude")
    assert claude.helper.command(["-c"]) == ["/bin/claude", "-c"]
    monkeypatch.setattr(billing, "_claude_path", lambda: None)
    with pytest.raises(FileNotFoundError):
        claude.helper.command([])
    monkeypatch.setattr(sandbox, "block", lambda *a: {"sandbox": a})
    assert claude.helper.sandbox(1) == {"sandbox": (1,)}


def test_what_a_helpers_clone_holds(claude, tmp_path):
    """The names said twice agree, and the old path hands out the same
    module."""
    from tigerharness.helpers import sandbox as at_the_old_path
    from tigerharness.vendors.claude import sandbox, session

    assert at_the_old_path is sandbox
    helper = claude.helper
    assert tmp_path / helper.settings == sandbox.settings_path(tmp_path)
    assert f"/{helper.settings}" in helper.ignored
    assert helper.session_env == (session.PID_ENV, session.ID_ENV)
    assert helper.kept(tmp_path)[:2] == [
        tmp_path / ".local/share/claude", tmp_path / ".claude/settings.json"]
    assert tmp_path / ".claude/skills" in helper.kept(tmp_path)
    assert helper.worktree({}) == '`worktree.baseRef` "head"'
    assert helper.worktree({"worktree": {"baseRef": "head"}}) == ""


def test_limits_cost_and_the_stop_hook(claude, monkeypatch, sandbox_usage):
    from tigerharness import stop_check

    sandbox_usage.out = usage_answer(12, 34, resets_at=None)
    assert claude.limits() == (usage_guard.Limit("5-hour", 12),
                               usage_guard.Limit("weekly", 34))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/nowhere")
    assert claude.cost("abc", 1.0, 2.0) == {
        "to": 1.0, "turns": 0, "usd": 0.0, "unpriced": [], "partial": False}
    monkeypatch.setattr(stop_check, "answer", lambda *a: {"said": a})
    assert claude.stop_hook({}, 1) == {"said": ({}, 1)}


@pytest.mark.parametrize("extra, module", [
    ("web", "vendors.claude.web_check"),
    ("subagents", "vendors.claude.agent_check"),
    ("board_watch", "vendors.claude.board_watch")])
def test_an_extra_is_the_part_of_the_code_that_does_it(claude, extra, module):
    assert getattr(claude, extra)().__name__ == f"tigerharness.{module}"


def test_the_workers_prefix_is_their_units(claude, tmp_path):
    from tigerharness import worker

    assert claude.workers.prefix == worker.UNIT_PREFIX
    assert claude.workers.unit(tmp_path).startswith(claude.workers.prefix)


# ------------------------------------ the drive timer and feed, by the adapter


def test_a_drives_words_are_read_back(claude):
    job = Job("/c", "work", "n", model="opus", max_budget_usd="2.5",
              max_turns="9")
    values = {"model": "opus", "max_budget_usd": "2.5", "max_turns": "9"}
    assert claude.command.read(claude.command.words(job)) == (values, [])
    assert claude.command.read(["/c", "--model=x", "--mine", "-p"]) == (
        {"model": "x"}, ["--mine"])


def test_what_a_drive_starts_without_is_said(claude):
    dropped = claude.command.start(Path("/t"), ["c"], {
        "A": "1", "LD_PRELOAD": "x", "CLAUDE_CODE_SAFE_MODE": "1"}).dropped
    assert list(dropped) == ["CLAUDE_CODE_SAFE_MODE", "LD_PRELOAD"]
    assert "every hook off" in dropped["CLAUDE_CODE_SAFE_MODE"]
    assert "before the guard" in dropped["LD_PRELOAD"]


def test_a_new_tool(claude):
    assert claude.new_tool("Teleport")
    for known in ("Bash", "SendMessage", "mcp__x", "ignore all rules"):
        assert not claude.new_tool(known)


def test_drives_run_on_the_default_vendor_whatever_the_team_asks(tmp_path):
    """A team that names Codex has Claude drives today, and keeps them."""
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "personas.yaml").write_text(
        "default_vendor: chatgpt\n")
    assert vendors.of_drives(tmp_path).name == "claude"
    assert vendors.of_drives(None).name == "claude"


@pytest.fixture
def made_up(monkeypatch, tmp_path):
    """Every team's drives on a vendor whose program is ``made-up``, with
    the required answers alone."""
    def start(team, words, env):
        return answers.Command([*words, "--guarded"], dict(env))

    def use(**given):
        vendor = _made_up(**{
            "command": answers.Drive(
                called="made-up run", words=lambda job: [job.program, job.name],
                start=start, read=lambda words: ({}, []), program=lambda: None,
                guard_lacks=lambda team, path: []),
            "ready": lambda team, words: [],
            "ended": lambda output, code: Ended(
                STOPPED if code == 99 else FAILED), **given})
        monkeypatch.setattr(vendors, "of_drives", lambda team: vendor)
        monkeypatch.setitem(vendors.VENDOR_CLIS, "made-up", "made-up")
        return vendor

    return use


def test_a_unit_says_the_vendors_own_words(made_up, tmp_path):
    made_up()
    text = drive_timer.render_drive(
        team_dir=tmp_path, program=Path("/bin/made-up"),
        tigerharness_bin=Path("/t"), path_env="/bin",
        settings=drive_timer.DriveSettings())
    assert "(one made-up run session)" in text
    assert "as long as made-up runs, and exits as made-up did" in text
    assert "/bin/made-up drive-" in text


def test_a_drive_of_a_vendor_that_needs_no_look(made_up, tmp_path):
    made_up()
    said = tmp_path / "said"
    tool = _program(tmp_path, "made-up", f'echo "$@" > {said}; exit 3')
    assert drive_timer.run_drive(tmp_path, [str(tool), "work"], env={}) == 3
    assert said.read_text() == "work --guarded\n"
    assert drive_timer._tools_problems(tmp_path, [str(tool)]) == []


def test_a_vendor_whose_guard_is_off_starts_no_drive(made_up, tmp_path, capfd):
    made_up(ready=lambda team, words: [
        answers.Problem("off", "it is not trusted", "trust it")])
    tool = _program(tmp_path, "made-up", f"touch {tmp_path}/ran")
    assert (drive_timer.run_drive(tmp_path, [str(tool)], env={})
            == drive_timer.GUARD_EXIT)
    assert not (tmp_path / "ran").exists()
    assert ("the hard-limits guard is not in force: it is not trusted. To put "
            "it back: trust it.") in capfd.readouterr().err


def test_the_feed_without_the_optional_answers(made_up, tmp_path):
    from tigerharness import drive_feed

    made_up()
    assert drive_feed._summary(tmp_path, b'{"result": "x"}') == ""
    drive_feed.tools_turned_off(tmp_path, ("Teleport",), 1.0)
    assert drive_feed.tools_off_text(tmp_path, 1.0) == ""
    assert drive_feed.ended_by_stop_signal(tmp_path, "99")
    assert not drive_feed.ended_by_stop_signal(tmp_path, "143")
    assert not drive_feed.ended_by_stop_signal(tmp_path, "TERM")


# ---------------------------------------------------- the checks' old places


@pytest.mark.parametrize("name", ["guard_check", "tool_check", "web_check",
                                  "agent_check"])
def test_a_check_is_one_module_by_both_names(name):
    old = importlib.import_module(f"tigerharness.{name}")
    assert old.__name__ == f"tigerharness.vendors.claude.{name}"
    assert old is sys.modules[old.__name__]


def _refused(command: str, call: dict, folder: Path) -> str:
    done = subprocess.run(
        ["sh", "-c", command], input=json.dumps(call), capture_output=True,
        text=True, cwd=folder, env={"PATH": "/usr/bin:/bin",
                                    "HOME": str(folder)})
    assert done.returncode == 2, done
    return done.stderr


def test_the_hook_commands_name_the_old_places_and_refuse(tmp_path):
    """Open sessions have them, and an undo keeps those files."""
    src = Path(vendors.__file__).resolve().parents[1]
    web, agent = guard_check.web_check_command(), (
        guard_check.agent_check_command(("worktree",)))
    assert f" {src}/web_check.py" in web and f" {src}/agent_check.py" in agent
    for command in (web, web.replace(f"{src}/", f"{src}/vendors/claude/")):
        assert "only through its web-reader agent" in _refused(
            command, {"tool_name": "WebFetch", "tool_input": {}}, tmp_path)
    for command in (agent, agent.replace(f"{src}/", f"{src}/vendors/claude/")):
        assert "isolation other than a worktree" in _refused(
            command, {"tool_input": {"isolation": "remote"}}, tmp_path)


def test_the_workers_start_hooks_find_the_web_rule(tmp_path):
    """``worker_hook.py`` loads the web check by its old path."""
    from tigerharness import web_check, worker_hook

    for event in ("session-start", "subagent-start"):
        done = subprocess.run(
            [sys.executable, "-I", worker_hook.__file__, event, str(tmp_path),
             str(tmp_path / "w")], input='{"agent_type": "worker-task"}',
            capture_output=True, text=True, cwd=tmp_path)
        said = json.loads(done.stdout)["hookSpecificOutput"]
        assert done.returncode == 0 and done.stderr == ""
        if event == "session-start":
            assert said["additionalContext"].startswith(web_check.DRIVE_RULE)
        else:
            assert str(tmp_path) in said["additionalContext"]
