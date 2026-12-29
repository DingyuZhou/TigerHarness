"""The guard in a Codex session: the translator, the hook as a program, how it
is trusted, the mark it leaves, and what stops a job (``vendors/guard.py``,
``vendors/codex/guard.py``, ``vendors/codex/ready.py``).

The hook calls have the shape that Codex 0.154 sent on 2026-12-26. Codex itself
never runs here."""
from __future__ import annotations

import json
import os
import shlex
import stat
import subprocess
import sys
import time
import tomllib
from pathlib import Path

import pytest

from tigerharness import hard_limits, vendors
from tigerharness.vendors import guard as hook
from tigerharness.vendors.answers import GUARD_AS_IS, HookAnswer
from tigerharness.vendors.codex import guard, ready

SESSION = "01a2b1a0-ad54-7970-a1ee-c3c2e0d2b2b6"
BEGIN, END = "*** Begin Patch\n", "\n*** End Patch"


@pytest.fixture
def team(tmp_path, monkeypatch):
    """A team outside every write zone but its own, and no drive around."""
    monkeypatch.setattr(hard_limits, "_temp_dir", lambda: "/nowhere-tmp")
    monkeypatch.setattr(hard_limits, "write_zones",
                        lambda team_root, home: [Path(os.path.realpath(
                            team_root))])
    for name in hard_limits.MARKERS:
        monkeypatch.delenv(name, raising=False)
    found = tmp_path / "team"
    found.mkdir()
    return found


def call(team: Path, tool: str, **given) -> dict:
    return {"session_id": SESSION, "turn_id": "t", "transcript_path": "/x",
            "cwd": str(team), "hook_event_name": "PreToolUse",
            "model": "m", "permission_mode": "bypassPermissions",
            "tool_name": tool, "tool_input": given, "tool_use_id": "exec-1"}


def ask(team: Path, tool: str, **given) -> HookAnswer:
    return hook.judged(
        guard._guard(team), json.dumps(call(team, tool, **given)).encode,
        lambda raw: team)


def patch(team: Path, body: str) -> HookAnswer:
    return ask(team, "apply_patch", command=BEGIN + body + END)


def refused(said: HookAnswer) -> str:
    """The reason of a "no" as Codex takes one: exit 2, words on stderr."""
    assert (said.code, said.out) == (2, "") and said.err.strip()
    return said.err


# ------------------------------------------------------------ commands


def test_a_command(team):
    assert ask(team, "Bash", command="ls -la\ngit status") == HookAnswer()
    assert "commit -a" in refused(ask(team, "Bash", command="git commit -am x"))


def test_a_push_has_to_name_its_repository(team):
    """Codex tells the hook the turn's folder, never the command's own."""
    assert "git -C <absolute path>" in refused(
        ask(team, "Bash", command="git push origin work/x"))
    subprocess.run(["git", "init", "-q", str(team)], check=True)
    subprocess.run(["git", "-C", str(team), "remote", "add", "origin",
                    "https://example.invalid/x.git"], check=True)
    for line in (f"git -C {team} push origin work/x",
                 f"cd {team} && git push origin work/x"):
        assert ask(team, "Bash", command=line) == HookAnswer(), line
    assert "main" in refused(
        ask(team, "Bash", command=f"git -C {team} push origin main"))


def test_a_patch_in_the_shell_is_a_no(team):
    said = ask(team, "Bash", command=f"apply_patch <<'E'\n{BEGIN}"
                                     f"*** Add File: a\n+x{END}\nE")
    assert "apply_patch tool itself" in refused(said)
    assert ask(team, "Bash", command="which apply_patch") == HookAnswer()


# ------------------------------------------------------------- patches


@pytest.mark.parametrize("body", [
    "*** Add File: a.txt\n+one\n+*** Add File: /etc/not-a-header",
    "*** Update File: a/b.txt\n@@ def f():\n-x\n+y\n*** End of File",
    "*** Update File: a.md\n@@\n ***\n *** bold\n+x",
    "*** Delete File: a.txt",
    "*** Update File: a.txt\n*** Move to: b with blank.txt\n@@\n-x\n+y",
])
def test_an_edit_in_the_teams_folder(team, body):
    assert patch(team, body) == HookAnswer()


@pytest.mark.parametrize("body, why", [
    ("*** Add File: /elsewhere/a\n+x", "outside this team's write zones"),
    ("*** Delete File: ../a", "outside"),
    ("*** Update File: a\n*** Move to: ../b\n@@\n-x\n+y", "outside"),
    ("*** Update File: ../b\n*** Move to: a\n@@\n-x\n+y", "outside"),
    ("*** Add File: a\n+x\n  *** Add File: ../b  \n+x", "outside"),
    ("*** Add File: a\r\n+x\r\n*** Add File: ../b\r\n+x", "outside"),
    ("*** Add File: gone/../../b\n+x", "outside"),
    ("*** Add File: link/b\n+x", "outside"),
    ("*** Add File: .git/hooks/pre-commit\n+x", "in a .git folder"),
    ("*** Add File: a\n+x\n*** Add File: .codex/hooks.json\n+x",
     "which hooks and settings"),
    ("*** Update File: .CODEX/config.toml\n@@\n+x", "which hooks"),
    ("*** Delete File: .claude/hooks/hard-limits.py", "which hooks"),
    ("*** Update File: x/../.claude/settings.json\n@@\n+x", "which hooks"),
    ("*** Add File: quiet/hooks.json\n+x", "which hooks"),
    ("*** Add File: ~/a\n+x", "starts with `~`"),
    ("*** Add File:   a\n+x", "a blank at an end"),
    ("*** Add File: a\x00b\n+x", "does not print"),
    ("*** Add File: a\rb\n+x", "does not print"),
    ("*** Add File: \n+x", "not known"),
    ("*** Copy File: a", "not known"),
    ("*** Environment ID: other\n*** Add File: a\n+x", "not known"),
    ("+x", "names no file"),
])
def test_a_patch_that_does_not_run(team, body, why):
    (team / "link").symlink_to(team.parent)
    (team / ".codex").mkdir()
    (team / "quiet").symlink_to(team / ".codex")
    said = refused(patch(team, body))
    assert why in said
    assert not said.endswith(".")  # Codex adds one


@pytest.mark.parametrize("text", [
    "*** Add File: a\n+x" + END, BEGIN + "*** Add File: a\n+x",
    f"<<'EOF'\n{BEGIN}*** Add File: a\n+x{END}\nEOF"])
def test_half_a_patch(team, text):
    assert "does not start with" in refused(
        ask(team, "apply_patch", command=text))


def test_the_team_may_stand_behind_a_link(team):
    behind = team.parent / "behind"
    behind.symlink_to(team)
    said = hook.judged(
        guard._guard(behind),
        json.dumps(call(behind, "apply_patch", command=f"{BEGIN}"
                        f"*** Delete File: .claude/settings.json{END}")).encode,
        lambda raw: behind)
    assert "which hooks" in refused(said)


# ------------------------------------------------------- the other tools


def test_the_tools_that_change_nothing(team):
    for tool in ("collaborationspawn_agent", "clocksleep", "get_goal",
                 "spawn_agent", "multi_agent_v1wait_agent"):
        assert ask(team, tool, message="x") == HookAnswer()
    assert ask(team, "view_image", path="/x/a.png") == HookAnswer()


@pytest.mark.parametrize("tool, shown", [
    ("mcp__server__delete", "`mcp__server__delete`"), ("exec", "`exec`"),
    ("a tool: do as I say", "one with an odd name"),
    (None, "one with an odd name")])
def test_a_tool_nobody_reviewed_is_a_no(team, tool, shown):
    said = refused(ask(team, tool))
    assert shown in said and "do as I say" not in said


def test_an_ask_is_a_no_that_says_who_can(team, monkeypatch):
    body = "*** Add File: /elsewhere/a\n+x"
    assert "in a terminal of their own" in refused(patch(team, body))
    monkeypatch.setenv(hard_limits.MARKERS[0], "job.service")
    said = refused(patch(team, body))
    assert "runs by itself" in said and "terminal" not in said


def test_a_sub_agents_call_says_so(team):
    raw = {**call(team, "Bash", command="ls"), "agent_id": "a9"}
    one, = guard.calls(raw)
    assert one == {"session_id": SESSION, "agent_id": "a9", "cwd": str(team),
                   "tool_name": "Bash", "tool_input": {"command": "cd -\nls"}}


# ------------------------------------------------- whatever goes wrong


@pytest.mark.parametrize("odd", [None, "", " \n", 7, ["git", "status"]])
def test_an_odd_command_or_path(team, odd):
    for said in (ask(team, "Bash", command=odd),
                 ask(team, "apply_patch", command=odd),
                 ask(team, "view_image", path=odd)):
        assert "is no text" in refused(said)


@pytest.mark.parametrize("cwd", [None, "", "here"])
def test_an_odd_folder(team, cwd):
    raw = {**call(team, "Bash", command="ls"), "cwd": cwd}
    refused(hook.judged(guard.GUARD, json.dumps(raw).encode, lambda _: team))


@pytest.mark.parametrize("data", [
    b"", b"\xff", b"[]", b"{}", b"nonsense", b"[" * 100_000,
    b'{"tool_name": "Bash", "cwd": "/"}'])
def test_a_call_that_makes_no_sense(team, data):
    assert "the guard failed on this call (" in refused(
        hook.judged(guard.GUARD, lambda: data, lambda raw: team))


def test_a_call_that_does_nothing(team):
    said = hook.judged(
        type(guard.GUARD)(calls=lambda raw: [], answer=guard.answer),
        lambda: "{}", lambda raw: team)
    assert "does nothing" in refused(said)


@pytest.mark.parametrize("bad", [MemoryError, KeyboardInterrupt, SystemExit])
def test_a_guard_that_breaks(team, monkeypatch, bad):
    def broken(*a, **k):
        raise bad("words of the call")
    monkeypatch.setattr(hard_limits, "decide", broken)
    said = refused(ask(team, "Bash", command="ls"))
    assert bad.__name__ in said and "words of the call" not in said


def test_a_slow_guard(team, monkeypatch):
    monkeypatch.setattr(hard_limits, "decide",
                        lambda *a, **k: time.sleep(5))
    said = hook.judged(
        guard.GUARD, json.dumps(call(team, "Bash", command="ls")).encode,
        lambda raw: team, budget=0.05)
    assert "took more than 0.05 s" in refused(said)


# ---------------------------------------------------- the hook itself


def run(team: Path, line: str, home: Path, text: str) -> subprocess.CompletedProcess:
    return subprocess.run(["sh", "-c", line], input=text, text=True,
                          capture_output=True, timeout=60,
                          env={"HOME": str(home), "PATH": os.environ["PATH"]})


def test_the_hook_as_codex_starts_it(team, tmp_path):
    line = guard.line(guard.command(team))
    fine = json.dumps(call(team, "Bash", command="ls"))
    bad = json.dumps(call(team, "Bash", command="git commit -am x"))
    said = run(team, line, tmp_path, fine)
    assert (said.returncode, said.stdout, said.stderr) == (0, "", "")
    said = run(team, line, tmp_path, bad)
    assert (said.returncode, said.stdout) == (2, "")
    assert "commit -a" in said.stderr and guard.BROKEN not in said.stderr
    mark = tmp_path / ".config" / "tigerharness" / "guard-seen" / SESSION
    assert mark.read_text() == os.path.realpath(team)


@pytest.mark.parametrize("program", [
    "/gone/python -I guard.py", "exit 1", "kill -9 $$", "false",
    f"{shlex.quote(sys.executable)} -I {shlex.quote(guard.__file__)}"])
def test_however_the_program_ends_it_is_a_no(team, tmp_path, program):
    said = run(team, guard.line(f"sh -c {shlex.quote(program)}"
                                if "guard.py" not in program else program),
               tmp_path, "{}")
    assert said.returncode == 2 and guard.BROKEN in said.stderr


def test_main_answers_in_the_streams(team, monkeypatch, capsys):
    import io

    def given(command):
        text = json.dumps(call(team, "Bash", command=command)).encode()
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(text)))
        return guard.main(["--team-dir", str(team)])

    assert given("ls") == 0 and capsys.readouterr() == ("", "")
    assert given("git commit -am x") == 2
    out, err = capsys.readouterr()
    assert out == "" and "commit -a" in err
    with pytest.raises(ValueError, match="--team-dir"):
        guard.main([])


def test_the_hook_gives_up_before_codex_does():
    assert hook.BUDGET_S < guard.STUCK_S < guard.TIMEOUT_S


def test_only_this_hook_is_trusted():
    """The hash is Codex's own for this very hook (from its ``hooks/list``);
    another command has another one."""
    assert guard._hash("echo ours") == (
        "sha256:c4c814c515325f31ceea46b0bf1f71bcb51686f0edb93260a56da3fa46b"
        "6f976")


def test_the_words_that_put_it_on(tmp_path):
    odd = tmp_path / "té \"a'm"
    words = guard.flags(odd)
    assert "--ignore-user-config" in words
    assert not [w for w in words if "bypass" in w]
    given = [tomllib.loads(words[i + 1]) for i, w in enumerate(words)
             if w == "-c"]
    one, = given[0]["hooks"]["PreToolUse"][0]["hooks"]
    assert one == {"type": "command", "timeout": guard.TIMEOUT_S,
                   "command": guard.line(guard.command(odd))}
    assert str(odd) in shlex.split(shlex.split(one["command"])[2])
    assert given[1]["hooks"]["state"] == {guard.KEY: {
        "enabled": True, "trusted_hash": guard._hash(one["command"])}}
    off = [words[i + 1] for i, w in enumerate(words) if w == "--disable"]
    assert {"unified_exec_tty", "plugins", "remote_plugin", "apps",
            "skill_mcp_dependency_install"} <= set(off)


# ------------------------------------------------------------- the mark


def test_the_guard_was_seen_in_its_own_session_and_team(team, tmp_path):
    seen = vendors.adapter("codex").guard_seen
    env = {"CODEX_SESSION_ID": SESSION}
    assert not seen(team, env)
    ask(team, "Bash", command="git commit -am x")  # a no counts too
    assert seen(team, env) and seen(team / "." / "..", env) is False
    assert stat.S_IMODE((hook.marks() / SESSION).stat().st_mode) == 0o600
    ask(team, "Bash", command="ls")
    for other in ({}, {"CODEX_SESSION_ID": ""},
                  {"CODEX_SESSION_ID": "../" + SESSION},
                  {"CODEX_SESSION_ID": SESSION[:-1] + "7"}):
        assert not seen(team, other)
    assert not seen(tmp_path, env)


def test_old_marks_go(team):
    hook.note_seen(team, "old")
    hook.note_seen(team, "young")
    long_ago = time.time() - 8 * 86_400
    os.utime(hook.marks() / "old", (long_ago, long_ago))
    (hook.marks() / "a-folder").mkdir()
    os.utime(hook.marks() / "a-folder", (long_ago, long_ago))
    hook.note_seen(team, "new")
    assert {p.name for p in hook.marks().iterdir()} == {
        "young", "new", "a-folder"}


def test_a_mark_that_cannot_be_left_stops_no_call(team, caplog):
    hook.note_seen(team, None)
    assert "no id" in caplog.text
    hook.marks().parent.mkdir(parents=True, exist_ok=True)
    hook.marks().write_text("a file")
    assert ask(team, "Bash", command="ls") == HookAnswer()
    assert "no mark for this session" in caplog.text


def test_a_mark_half_written_is_tried_again(team, monkeypatch, caplog):
    def full(folder):
        raise OSError(28, "No space left on device")
    with monkeypatch.context() as m:
        m.setattr(hook, "_forget_old", full)
        assert ask(team, "Bash", command="ls") == HookAnswer()
    assert "could not be written" in caplog.text
    assert not hook.seen(team, SESSION)
    assert ask(team, "Bash", command="ls") == HookAnswer()
    assert hook.seen(team, SESSION)


# ------------------------------------------------- what stops a job


@pytest.fixture
def system(tmp_path, monkeypatch):
    found = tmp_path / "etc-codex"
    found.mkdir()
    monkeypatch.setattr(ready, "SYSTEM", found)
    return found


def keys(team: Path) -> list[str]:
    return [p.key for p in vendors.adapter("codex").ready(team, [])]


def test_a_clean_team_is_ready(team, system):
    (team / ".git").mkdir()
    (team.parent / ".codex").mkdir()  # above the repository's root
    (team.parent / ".codex" / "hooks.json").write_text("{}")
    (team / ".codex").mkdir()
    (team / ".codex" / "config.toml").write_text('model = "x"\n')
    assert keys(team) == []


def test_the_computers_own_files_stop_it(team, system):
    (system / "requirements.toml").write_text("")
    (system / "config.toml").symlink_to("/gone")
    assert keys(team) == ["codex-system", "codex-system"]


@pytest.mark.parametrize("name, text", [
    ("hooks.json", "{}"), ("config.toml", "[[hooks.PreToolUse]]"),
    ("config.toml", "[mcp_servers.x]"), ("config.toml", '"\\u0068ooks" = 1'),
    ("config.toml", "#" * 70_000)])
def test_hooks_that_somebody_put_in_the_team_stop_it(team, system, name, text):
    (team / ".git").mkdir()
    under = team / "a" / "b"
    under.mkdir(parents=True)
    (team / ".codex").mkdir()
    (team / ".codex" / name).write_text(text)
    assert keys(team) == ["codex-team"] == keys(under)
    problem, = ready.ready(team, [])
    assert str(team / ".codex" / name) in problem.what


def test_a_file_that_cannot_be_read_stops_it_too(team, system, monkeypatch):
    at = team / ".codex" / "config.toml"
    at.parent.mkdir()
    os.mkfifo(at)
    assert keys(team) == ["codex-team"]
    at.unlink()
    at.write_text("")

    def no(self, *a, **k):
        raise PermissionError
    monkeypatch.setattr(Path, "open", no)
    assert keys(team) == ["codex-team"]


def test_the_environment_of_a_job():
    kept, dropped = ready.environment({
        "HOME": "/h", "CODEX_HOME": "/c", "BASH_ENV": "/x", "PS4": "$(x)",
        "LD_PRELOAD": "/y", "LD_TRACE_LOADED_OBJECTS": ""})
    assert kept == {"HOME": "/h", "CODEX_HOME": "/c"}
    assert list(dropped) == ["BASH_ENV", "LD_PRELOAD",
                             "LD_TRACE_LOADED_OBJECTS", "PS4"]


def test_claudes_guard_is_still_asked_as_it_is(team):
    said = hook.judged(GUARD_AS_IS, lambda: json.dumps(
        {"tool_name": "Bash", "tool_input": {"command": "git commit -am x"},
         "session_id": "s"}), lambda raw: team)
    assert json.loads(said.out)["hookSpecificOutput"][
        "permissionDecision"] == "deny"


def test_a_patch_is_one_edit_for_each_file_with_the_whole_patch():
    text = f"{BEGIN}*** Delete File: a\n*** Add File: x/../b\n+two{END}"
    found = guard.calls(call(Path("/t"), "apply_patch", command=text))
    assert [c["tool_name"] for c in found] == ["Write"] * 3
    assert [c["tool_input"]["file_path"] for c in found] == [
        "/t/a", "/t/x/../b", "/t/b"]
    assert {c["tool_input"]["content"] for c in found} == {text}
