"""The adapters' answers, and how the core gets one, or its shim
(ADR 0019)."""
from __future__ import annotations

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
from tigerharness.journal import cost as journal_cost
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
        "vendor: unknown model vendor 'chatgtp'. Known vendors: chatgpt, "
        "claude (aliases: anthropic, chatgpt, claude, claude-code, "
        "claude_code, claude_p, codex, codex-exec, codex_exec, openai).")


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
    assert _made_up().missing() == vendors.adapter("codex").missing() == (
        "command", "ready", "ended", "session", "guard", "setup")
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
    started = claude.command.start(words, {"A": "1", "BASH_ENV": "x"})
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
    (0, DONE), (1, FAILED), (drive_timer.STOPPED_EXIT, STOPPED),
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
    env = {owner.SESSION_ID_ENV: "abc", owner.CLAUDE_PID_ENV: "7"}
    assert claude.session(_stat(5, "claude"), {}, tmp_path) == Session()
    assert claude.session(_stat(5, "claude"), env, tmp_path) == Session("abc")
    assert claude.session(_stat(7, "odd"), env, tmp_path) == Session("abc")
    for other in ("codex", "bash"):
        assert claude.session(_stat(5, other), env, tmp_path) is None


def test_a_phone_session_without_an_id_is_trouble(claude, tmp_path):
    (tmp_path / "5").mkdir()
    (tmp_path / "5" / "cmdline").write_bytes(b"claude\0remote-control\0")
    found = claude.session(_stat(5, "claude"), {}, tmp_path)
    assert found.id is None and "Remote Control server" in found.trouble


def test_the_guard_is_translated_word_for_word(claude):
    call = {"tool_name": "Bash", "tool_input": {"command": "git push"}}
    said = HookAnswer(0, "{}", "")
    assert claude.guard is GUARD_AS_IS
    assert claude.guard.call(call) is call
    assert claude.guard.answer(said) is said


def test_setup_writes_the_tools_own_files(claude, tmp_path):
    made = claude.setup(tmp_path)
    assert tmp_path / ".claude" / "settings.json" in made
    assert layout.skills(tmp_path).is_dir()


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
    from tigerharness.vendors.claude import sandbox

    assert at_the_old_path is sandbox
    helper = claude.helper
    assert tmp_path / helper.settings == sandbox.settings_path(tmp_path)
    assert f"/{helper.settings}" in helper.ignored
    assert helper.session_env == (owner.CLAUDE_PID_ENV, owner.SESSION_ID_ENV)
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
    monkeypatch.setattr(journal_cost, "_count", lambda c, end: {**c, "to": end})
    assert claude.cost("abc", 1.0, 2.0) == {
        "session": "abc", "from": 1.0, "to": 2.0}
    monkeypatch.setattr(stop_check, "answer", lambda *a: {"said": a})
    assert claude.stop_hook({}, 1) == {"said": ({}, 1)}


@pytest.mark.parametrize("extra, module", [
    ("web", "web_check"), ("subagents", "agent_check"),
    ("phone", "remote_control"), ("workers", "worker"),
    ("board_watch", "board_watch")])
def test_an_extra_is_the_part_of_the_code_that_does_it(claude, extra, module):
    assert getattr(claude, extra)().__name__ == f"tigerharness.{module}"
