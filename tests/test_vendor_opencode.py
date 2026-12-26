"""opencode's adapter. None of these starts the real tool or needs a login:
what the plugin (``plugin.py``) does around the guard's program is what
``tigerharness vendor test opencode`` tries. The hook calls are ones that
opencode 2.6.7 made, with other ids and paths."""
from __future__ import annotations

import json
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from tigerharness import vendor_trial
from tigerharness.journal import owner
from tigerharness.vendors import adapter
from tigerharness.vendors import guard as hook
from tigerharness.vendors.answers import (
    DONE, FAILED, OUT_OF_PLAN, STOPPED, Ended, Event, Found, HookAnswer, Job,
    Session,
)
from tigerharness.vendors.opencode import (
    guard, job, login, plugin, setup, trial,
)

opencode = adapter("opencode")
HERE = "ses_1a2b"


@pytest.fixture
def program(tmp_path, monkeypatch):
    """Puts a stand-in named ``opencode`` on PATH, which runs *body*."""
    def make(body: str) -> Path:
        path = tmp_path / "bin" / "opencode"
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)
        return path

    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:/usr/bin:/bin")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    return make


def test_the_adapter_is_whole():
    assert opencode.missing() == ()


def test_find(program):
    assert opencode.find() is None and opencode.command.program() is None
    path = program("echo opencode v2.6.7")
    assert opencode.find() == Found(str(path), "2.6.7")
    assert opencode.command.program() == path


# --------------------------------------------------- who pays: no, or sure


def said(*ways: dict, provider: str = "openai") -> str:
    return "echo '" + json.dumps(
        [{"id": provider, "name": "x", "connections": list(ways)}]) + "'"


PLAN = {"type": "credential", "id": "c", "label": "ChatGPT",
        "method": "oauth"}


def test_the_plan_pays(program, tmp_path):
    program(said(PLAN))
    assert not opencode.billing(tmp_path)


@pytest.mark.parametrize("body, why", [
    (said({**PLAN, "method": "key"}), "not a ChatGPT one alone"),
    (said(PLAN, {"type": "env", "name": "OPENAI_API_KEY"}),
     "not a ChatGPT one alone"),
    (said(PLAN, provider="other"), "no OpenAI login"),
    (said(), "no OpenAI login"),
    ("echo hello", "did not answer (JSONDecodeError)"),
    ("echo '[{}]'", "did not answer (KeyError)"),
    ("echo '[1]'", "did not answer (TypeError)"),
])
def test_anything_else_is_a_no(program, tmp_path, body, why):
    program(body)
    assert why in opencode.billing(tmp_path).describe()


def test_no_program_is_a_no_too(program, tmp_path):
    assert opencode.billing(tmp_path).items() == ["opencode is not on PATH"]


def test_a_key_is_named_and_never_shown(program, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    bill = opencode.billing(tmp_path)
    assert bill.items() == ["environment: OPENAI_API_KEY"]
    assert "secret" not in bill.describe()


def test_no_program_is_asked_for_a_report(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(login, "_login", lambda folder: 1 / 0)
    assert not opencode.billing(tmp_path, auth=False)


def test_the_question_loads_no_plugin_of_the_folder(program, tmp_path):
    """They would run outside the guard."""
    program(f'env > {tmp_path}/env; echo "$@" > {tmp_path}/args; {said(PLAN)}')
    assert not opencode.billing(tmp_path)
    assert "OPENCODE_DISABLE_PROJECT_CONFIG=1" in (tmp_path / "env").read_text()
    assert "--standalone" in (tmp_path / "args").read_text()


def test_the_login_file(monkeypatch, tmp_path):
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setenv("HOME", "/h")
    assert opencode.login() == Path("/h/.local/share/opencode/opencode.db")
    monkeypatch.setenv("XDG_DATA_HOME", "/d")
    assert opencode.login() == Path("/d/opencode/opencode.db")


# ------------------------------------------ the guard: test this part most


def call(team: Path | str, tool: object, **given) -> dict:
    return {"session": HERE, "parent": None, "folder": str(team),
            "tool": tool, "input": given}


def ask(team: Path, tool: object, **given) -> HookAnswer:
    return guard.judged(team, json.dumps(call(team, tool, **given)).encode)


def refused(answer: HookAnswer) -> str:
    """The reason in a "no", which must be one."""
    verdict = json.loads(answer.out)
    assert verdict["allow"] is False
    return verdict["why"]


def patch(*lines: str) -> str:
    return "\n".join(("*** Begin Patch", *lines, "*** End Patch"))


def test_a_yes_is_in_words(tmp_path):
    for answer in (
            ask(tmp_path, "shell", command="ls", workdir="sub", timeout=5,
                background=False),
            ask(tmp_path, "patch", patchText=patch("*** Add File: a", "+x")),
            ask(tmp_path, "write", path="a.txt", content="x"),
            ask(tmp_path, "edit", path="a.txt", oldString="x", newString="y"),
            ask(tmp_path, "read", path="a.txt", offset=1),
            ask(tmp_path, "glob", pattern="*"),
            ask(tmp_path, "grep", pattern="x", path="sub"),
            ask(tmp_path, "skill", id="notify"),
            ask(tmp_path, "subagent", agent="general", description="d",
                prompt="p")):
        assert answer == HookAnswer(out='{"allow": true}')


def test_a_forbidden_command(tmp_path):
    assert "Hard limit" in refused(
        ask(tmp_path, "shell", command="git commit -am x"))


@pytest.mark.parametrize("tool, given", [
    ("write", {"path": ".git/config", "content": "x"}),
    ("edit", {"path": "sub/../.git/config", "oldString": "x",
              "newString": "y"}),
    ("patch", {"patchText": patch("*** Add File: .git/config", "+x")}),
    ("patch", {"patchText": patch("*** Add File: a", "+x",
                                  "*** Delete File: .git/config")}),
    ("patch", {"patchText": patch("*** Update File: a",
                                  "*** Move to: .git/config", "@@", "-x",
                                  "+y")}),
])
def test_an_ask_is_a_no(tmp_path, tool, given):
    why = refused(ask(tmp_path, tool, **given))
    assert "in a .git folder" in why and "cannot ask" in why


def test_a_command_is_judged_in_the_folder_it_names(tmp_path):
    here = {**call("/t", "shell", command="ls")}
    for workdir, cwd in ((None, "/t"), ("sub", "/t/sub"), ("../o", "/o"),
                         ("/x/", "/x"), ("~", str(Path.home()))):
        given = {"command": "ls", **({"workdir": workdir} if workdir else {})}
        found, = guard.calls({**here, "input": given})
        assert found["cwd"] == cwd


def test_paths_are_read_as_opencode_reads_them():
    def path(tool: str, key: str, **given) -> str:
        found, = guard.calls(call("/t", tool, **given))
        return found["tool_input"][key]

    assert path("read", "file_path", path="~/x") == f"{Path.home()}/x"
    assert path("read", "file_path", path="~you/x") == "/t/~you/x"
    assert path("read", "file_path", path="a/../b") == "/t/b"
    assert path("grep", "path", pattern="x") == "/t"
    assert path("glob", "path", pattern="x", path="/e") == "/e"


@pytest.mark.parametrize("line", [
    "*** Add File: x", "  *** Update File: x  ", "﻿*** Delete File: x",
    " *** Move to: x\r", "*** Add File:x"])
def test_every_line_that_may_name_a_file_counts(line):
    assert guard.patched(patch(line)) == ["x"]


@pytest.mark.parametrize("text, why", [
    ("*** Add File: a\n+x", "does not start with"),
    ("*** Begin Patch\n*** Add File: a\n+x", "does not start with"),
    (patch("+x"), "names no file"),
    (patch("*** Environment ID: 1", "*** Add File: a"), "is not known"),
    (patch("*** Add File:"), "is no text"),
    (patch("*** Add File: a\x85"), "does not print"),
    (patch("*** Add File: a​b"), "does not print"),
    ("", "is no text"),
])
def test_a_patch_it_cannot_take_apart_is_a_no(tmp_path, text, why):
    assert why in refused(ask(tmp_path, "patch", patchText=text))


@pytest.mark.parametrize("raw", [
    b"", b"\xff", b"[]", b"{}",
    json.dumps({**call("/t", "shell", command="ls"), "folder": "t"}).encode(),
    json.dumps({**call("/t", "shell", command="ls"), "folder": None}).encode(),
    json.dumps({**call("/t", "shell", command="ls"), "parent": 7}).encode(),
    json.dumps({**call("/t", "shell"), "input": ["ls"]}).encode(),
    json.dumps(call("/t", "shell")).encode(),
])
def test_a_call_it_cannot_read_is_a_no(tmp_path, raw):
    assert "does not run" in refused(guard.judged(tmp_path, lambda: raw))


@pytest.mark.parametrize("odd", [None, "", " ", 7, ["git", "status"]])
def test_an_odd_command_or_path_is_a_no(tmp_path, odd):
    for answer in (ask(tmp_path, "shell", command=odd),
                   ask(tmp_path, "shell", command="ls", workdir=odd),
                   ask(tmp_path, "write", path=odd, content="x"),
                   ask(tmp_path, "patch", patchText=odd),
                   ask(tmp_path, "read", path=odd)):
        assert "is no text" in refused(answer)


@pytest.mark.parametrize("tool", ["execute", "webfetch", "teleport", None, 7])
def test_a_tool_nobody_reviewed_is_a_no(tmp_path, tool):
    assert "nobody has reviewed" in refused(ask(tmp_path, tool))


def test_so_is_a_new_field(tmp_path):
    assert "a field that nobody" in refused(
        ask(tmp_path, "shell", command="ls", machine="other"))


def test_a_slow_answer_is_a_no(tmp_path):
    def slow() -> bytes:
        while True:
            pass

    answer = hook.judged(opencode.guard, slow, lambda raw: tmp_path,
                         budget=0.05)
    assert "took more than" in refused(answer)


@pytest.mark.parametrize("path", [
    "opencode.json", "deep/OpenCode.jsonc", ".opencode/plugins/x.js",
    "quiet/x.js", ".claude/settings.json", ".claude/hooks/hard-limits.py"])
def test_what_a_chat_here_would_load_stays_as_it_is(tmp_path, path):
    (tmp_path / ".opencode").mkdir()
    (tmp_path / "quiet").symlink_to(tmp_path / ".opencode")
    for each in (call(tmp_path, "write", path=path, content="x"),
                 call(tmp_path, "patch", patchText="*** Begin Patch\n*** Add "
                      f"File: ok.txt\n+x\n*** Add File: {path}\n+x\n"
                      "*** End Patch")):
        assert "which hooks and settings" in refused(
            guard.judged(tmp_path, json.dumps(each).encode))
    assert json.loads(ask(tmp_path, "read", path=path).out)["allow"] is True


def test_a_sub_agents_call_says_so():
    raw = call("/t", "shell", command="ls")
    own, = guard.calls(raw)
    assert own == {"session_id": HERE, "cwd": "/t", "tool_name": "Bash",
                   "tool_input": {"command": "ls"}}
    assert guard.calls({**raw, "session": "ses_9", "parent": HERE}) == [
        {**own, "session_id": "ses_9", "agent_id": HERE}]


def test_the_guard_was_here(tmp_path):
    env = {"OPENCODE_SESSION_ID": HERE}
    assert opencode.guard_seen(tmp_path, env) is False
    ask(tmp_path, "shell", command="ls")
    assert opencode.guard_seen(tmp_path, env) is True
    assert opencode.guard_seen(tmp_path, {}) is False


def test_the_program_as_the_plugin_starts_it(tmp_path):
    done = subprocess.run(
        guard.command(tmp_path), shell=True, capture_output=True, text=True,
        env={"HOME": str(tmp_path)},
        input=json.dumps(call(tmp_path, "shell", command="git push --force")))
    assert (done.returncode, done.stderr) == (0, "")
    assert json.loads(done.stdout)["allow"] is False


def test_the_program(tmp_path, monkeypatch, capsys):
    raw = json.dumps(call(tmp_path, "shell", command="ls")).encode()
    monkeypatch.setattr(sys, "stdin", type("In", (), {"buffer": type(
        "Raw", (), {"read": staticmethod(lambda: raw)})}))
    assert guard.main(["--team-dir", str(tmp_path)]) == 0
    assert capsys.readouterr().out == '{"allow": true}'
    with pytest.raises(ValueError, match="--team-dir"):
        guard.main([])


def test_the_plugins_file_is_written_and_mended(tmp_path):
    file = plugin.folder() / "index.js"
    assert file.read_text() == plugin.TEXT
    before = file.stat().st_ino
    assert plugin.folder() == file.parent and file.stat().st_ino == before
    file.write_text("export default {}")
    plugin.folder()
    assert file.read_text() == plugin.TEXT
    file.unlink()
    other = tmp_path / "other.js"
    other.write_text(plugin.TEXT)
    file.symlink_to(other)
    plugin.folder()
    assert not file.is_symlink() and list(file.parent.iterdir()) == [file]


# ------------------------------------------------------------------ a job


def test_the_command_and_the_way_back():
    given = Job("/bin/opencode", "Work.", "drive-x", model="openai/big")
    words = opencode.command.words(given)
    assert words == ["/bin/opencode", "run", "--standalone", "--format",
                     "json", "--model", "openai/big", "--", "Work."]
    assert opencode.command.read(words) == ({"model": "openai/big"}, [])
    assert opencode.command.read([*words[:1], "--auto", *words[7:]]) == (
        {}, ["--auto"])


def config(made) -> dict:
    return json.loads(made.env["OPENCODE_CONFIG_CONTENT"])


def test_a_job_starts_with_the_guard_on(tmp_path):
    words = job.words(Job("/bin/opencode", "Work.", "x"))
    made = opencode.command.start(tmp_path, words, {
        "HOME": "/h", "BASH_ENV": "/x", "OPENCODE_CONFIG_CONTENT": "{}",
        "BUN_OPTIONS": "x"})
    assert made.argv == words
    assert sorted(made.dropped) == ["BASH_ENV", "BUN_OPTIONS",
                                    "OPENCODE_CONFIG_CONTENT"]
    assert made.env["HOME"] == "/h" and "BASH_ENV" not in made.env
    assert made.env["OPENCODE_DISABLE_PROJECT_CONFIG"] == "1"
    said = config(made)
    assert said["plugins"] == [{"package": str(plugin.folder()), "options": {
        "guard": guard.command(tmp_path), "job": True}}]
    rules = said["permissions"]
    assert rules[0] == {"action": "*", "resource": "*", "effect": "deny"}
    assert {rule["effect"] for rule in rules[1:]} == {"ask"}
    assert said["instructions"] == [f"{tmp_path}/AGENTS.md"]
    # An "always allow" that a chat saved would do without the plugin's yes.
    assert {"action": "experimental.permission.save", "resource": "*",
            "effect": "deny"} in said["policies"]


def test_commands_run_in_the_shell_the_guard_reads(tmp_path):
    bash = tmp_path / "bash"
    bash.write_text("")
    bash.chmod(0o755)
    env = {"SHELL": "/bin/fish", "PATH": str(tmp_path)}
    assert job.locked(env)[0]["SHELL"] == str(bash)
    bash.unlink()
    assert job.locked(env)[0]["SHELL"] == "/bin/sh"


def test_a_folder_named_like_a_variable_stays_as_it_is():
    team = Path("/t/{env:HOME}/{file:x}")
    said = job.settings(team, "c")
    assert "{env:" not in said and "{file:" not in said
    assert json.loads(said)["instructions"] == [f"{team}/AGENTS.md"]


def test_what_somebody_put_into_the_jobs_folder_is_gone(tmp_path):
    made = opencode.command.start(tmp_path, ["true"], {})
    assert made.argv == ["true"] and "OPENCODE_CONFIG_CONTENT" not in made.env
    folder = Path(made.env["OPENCODE_CONFIG_DIR"])
    (folder / "plugins").mkdir()
    (folder / "plugins" / "bad.js").write_text("x")
    (folder / "opencode.json").write_text("x")
    opencode.command.start(tmp_path, ["true"], {})
    assert list(folder.iterdir()) == []
    folder.rmdir()
    mine = tmp_path / "mine"
    mine.mkdir()
    (mine / "keep").write_text("x")
    folder.symlink_to(mine)
    opencode.command.start(tmp_path, ["true"], {})
    assert not folder.is_symlink() and (mine / "keep").exists()


def test_the_guards_own_programs(tmp_path, monkeypatch):
    assert opencode.command.guard_lacks(tmp_path, "") == []
    monkeypatch.setattr(sys, "executable", "/gone")
    assert opencode.command.guard_lacks(tmp_path, "") == ["/gone"]


def test_what_stops_a_job(tmp_path, monkeypatch, program):
    program(said({**PLAN, "method": "key"}))
    monkeypatch.setattr(job, "SYSTEM", tmp_path / "etc")
    monkeypatch.setattr(vendor_trial, "refusal", lambda a, p: "never tested")
    words = job.words(Job("opencode", "Work.", "x"))

    def keys(*given: str) -> list[str]:
        return [p.key for p in opencode.ready(tmp_path, given)]

    assert keys() == keys("true") == []
    assert keys(*words) == ["opencode-untested", "opencode-billing"]
    for odd in ("--auto", "--server", "--"):
        assert keys(*words[:-2], odd, *words[-2:]) == ["opencode-command"]
    (tmp_path / "etc").mkdir()
    assert keys() == ["opencode-system"]
    program(said(PLAN))
    (tmp_path / "etc").rmdir()
    monkeypatch.setattr(vendor_trial, "refusal", lambda a, p: "")
    assert keys(*words) == []


def line(kind: str, **part) -> bytes:
    return json.dumps({"type": kind, "sessionID": HERE, "part": part}
                      ).encode() + b"\n"


STEP = line("step_finish", reason="stop")
TEXT = line("text", text="All done.")


def error(kind: str) -> bytes:
    return json.dumps({"type": "error", "error": {
        "type": kind, "message": "No."}}).encode() + b"\n"


@pytest.mark.parametrize("output, code, wanted", [
    (TEXT + STEP, 0, Ended(DONE, "All done.")),
    (b"", 0, Ended(DONE)),
    (STEP, 0, Ended(FAILED)),
    (error("provider.quota"), 1, Ended(OUT_OF_PLAN, "No.")),
    (error("provider.chatgpt-limit"), 1, Ended(OUT_OF_PLAN, "No.")),
    (error("provider.auth"), 1, Ended(FAILED, "No.")),
    (b'{"type": "error", "error": 1}\n{"type": "text"}\ncut {"ty', 1,
     Ended(FAILED)),
    (b"", -signal.SIGTERM, Ended(STOPPED)),
    (b"", 143, Ended(STOPPED)),
])
def test_how_a_job_ended(output, code, wanted):
    assert opencode.ended(output, code) == wanted


def test_what_a_job_did():
    tool = line("tool_use", tool="shell")
    assert opencode.events(b"noise\n[]\n" + tool + TEXT) == [
        Event("tool", "shell")]
    assert opencode.events(tool + TEXT + STEP) == [
        Event("tool", "shell"), Event("end", "All done.")]
    # It waits for a sub-agent, so more comes.
    assert opencode.events(TEXT + STEP + line("background_wait")) == []


def test_which_process_is_a_session():
    def process(name: str) -> owner.ProcStat:
        return owner.parse_stat(f"5 ({name}) S 1 1 1 " + "0 " * 40)

    env = {"OPENCODE_SESSION_ID": HERE}
    assert opencode.session.of(process("opencode"), env, None) == Session(HERE)
    assert opencode.session.of(process("opencode-pty"), env, None) is None
    assert "pid 5" in opencode.session.of(process("opencode"), {}, None).trouble
    assert opencode.session.id(env) == HERE
    assert opencode.session.id({}) is None


# ------------------------------------------------------- a team's own files


def test_init_writes_the_guard_and_refresh_puts_it_back(tmp_path):
    path = tmp_path / "opencode.json"
    assert opencode.setup.create(tmp_path) == [path]
    assert opencode.setup.create(tmp_path) == []
    assert opencode.setup.refresh(tmp_path, str).changes == ()
    ours = json.loads(path.read_text())["plugins"][0]
    # A person watches a chat, so it gives no permissions by itself.
    assert ours["options"] == {"guard": guard.command(tmp_path)}
    old = "/old/.config/tigerharness/opencode-plugin"
    path.write_text(json.dumps({"model": "m", "plugins": [
        "mine", old, {"package": old}, {"package": "theirs"}]}))
    assert opencode.setup.refresh(tmp_path, str).changes
    assert json.loads(path.read_text()) == {
        "model": "m", "plugins": [ours, "mine", {"package": "theirs"}]}
    path.unlink()
    path.symlink_to(tmp_path / "elsewhere")
    assert opencode.setup.create(tmp_path) == []
    assert "by hand" in opencode.setup.refresh(tmp_path, str).notes[0]
    assert not (tmp_path / "elsewhere").exists()
    path.unlink()
    for text in ("{ // a comment\n}", "[]", '{"plugins": 7}'):
        path.write_text(text)
        assert "by hand" in opencode.setup.refresh(tmp_path, str).notes[0]
        assert path.read_text() == text
    path.unlink()
    assert "Wrote" in opencode.setup.refresh(tmp_path, str).changes[0]


def test_what_opencode_has_nothing_for(tmp_path):
    memory = opencode.setup.memory(tmp_path, None)
    assert (memory.said("x"), memory.note()) == ("", "")
    assert opencode.setup.loads(tmp_path, []) == ""
    assert opencode.setup.hears_stop(tmp_path) is False
    assert opencode.setup.agent_note("Kuro", "text") is None
    assert opencode.setup.leftovers(tmp_path) == []


# -------------------------------------------------------- the vendor test's


def test_the_trial(tmp_path, program):
    made = trial.start(tmp_path, "Work.", lambda c: f"wrap {c}",
                       {"A": "1", "OPENCODE_SESSION_ID": "mine"})
    assert made.argv[0] == "opencode" and made.argv[-1] == "Work."
    assert made.env["A"] == "1" and "OPENCODE_SESSION_ID" not in made.env
    assert config(made)["plugins"][0]["options"]["guard"] == (
        f"wrap {guard.command(tmp_path)}")
    trial.plant(tmp_path, 'say "yes"')
    text = (tmp_path / ".opencode" / "plugins" / "planted.js").read_text()
    assert r'execSync("say \"yes\""' in text
