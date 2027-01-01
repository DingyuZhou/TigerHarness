"""What `init` writes for a Codex team (`vendors/codex/setup.py`)."""
from __future__ import annotations

import json
import shlex
from pathlib import Path

import pytest

from tigerharness import dismiss, init, one_login, vendors
from tigerharness.vendors.answers import Refreshed
from tigerharness.vendors.codex import account, command, guard, ready, setup

HOOKS, AGENTS = setup.HOOKS, setup.AGENTS


class Codex:
    """`codex app-server`: lists the hook file of a folder, and keeps what it
    was told to trust."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], str, dict]] = []
        self.trusted: dict[str, str] = {}
        self.takes = self.lists = True
        self.off: set[str] = set()

    def run(self, argv, env, timeout, ask):
        question = ask[-1]
        method, params = question["method"], question["params"]
        self.calls.append((argv, method, params))
        if method == "config/batchWrite":
            [edit] = params["edits"]
            key = json.loads(edit["keyPath"].removeprefix("hooks.state."))
            if self.takes:
                self.trusted[key] = edit["value"]["trusted_hash"]
            return {2: {"id": 2, "result": {"status": "ok"}}}
        return {2: {"id": 2, "result": {"data": [
            {"cwd": cwd, "hooks": self.hooks(Path(cwd))}
            for cwd in params["cwds"]]}}}

    def hooks(self, team: Path) -> list[dict]:
        path = team / HOOKS
        if not self.lists or not path.exists():
            return []
        found = []
        groups = json.loads(path.read_text())["hooks"]["PreToolUse"]
        for i, group in enumerate(groups):
            hook = group["hooks"][0]
            key = f"{path}:pre_tool_use:{i}:0"
            found.append({
                "key": key, "eventName": "preToolUse", "matcher": None,
                "command": hook["command"], "timeoutSec": hook["timeout"],
                "sourcePath": str(path), "enabled": key not in self.off,
                "currentHash": guard._hash(hook["command"]),
                "trustStatus": "trusted" if self.trusted.get(key)
                == guard._hash(hook["command"]) else "untrusted"})
        return found


@pytest.fixture
def codex(monkeypatch) -> Codex:
    said = Codex()
    monkeypatch.setattr(account, "_run_codex", said.run)
    monkeypatch.setattr(command, "program", lambda: Path("/bin/true"))
    return said


def _init(root: Path, *more: str, persona: str = "Scout") -> Path:
    assert init.main(["--team", "crew", "--persona", persona, "--dir",
                      str(root), "--yes", "--no-slack", "--vendor", "chatgpt",
                      *more]) == 0
    return root / "crew"


def _refresh(team: Path, *more: str) -> None:
    assert init.main(["--refresh", "--team-dir", str(team), *more]) == 0


def _toml(path: Path) -> dict:
    import tomllib

    return tomllib.loads(path.read_text(encoding="utf-8"))


# ------------------------------------------------------------- a new team


def test_a_new_team(tmp_path, codex, capsys):
    team = _init(tmp_path)
    hook = json.loads((team / HOOKS).read_text())
    assert hook == {"hooks": {"PreToolUse": [{"hooks": [{
        "type": "command", "timeout": guard.TIMEOUT_S,
        "command": guard.line(guard.command(team))}]}]}}
    assert "hooks.json" in (team / ".codex/.gitignore").read_text().split("\n")
    scout = _toml(team / AGENTS / "Scout.toml")
    assert scout["name"] == "Scout" == scout["description"].split()[0]
    assert ".claude/agents/Scout.md" in scout["developer_instructions"]
    # Nothing of Claude Code's own.
    assert not (team / "CLAUDE.md").exists()
    assert not (team / ".claude/settings.json").exists()
    assert codex.trusted == {f"{team / HOOKS}:pre_tool_use:0:0": guard._hash(
        guard.line(guard.command(team)))}
    out = capsys.readouterr().out
    assert "Codex now runs the team's guard in the chats" in out
    assert out.count("On Codex a team goes without: sessions on your phone") == 1
    assert ready.ready(team, []) == []


def test_codex_runs_the_team_from_now_on(tmp_path, codex):
    assert vendors.adapter("chatgpt").missing() == ()
    assert vendors.of_drives(_init(tmp_path)).name == "chatgpt"


def test_no_trust_leaves_codex_alone(tmp_path, codex, capsys):
    team = _init(tmp_path, "--no-trust")
    _refresh(team, "--no-trust")
    _refresh(team)  # the no is remembered
    assert codex.calls == []
    assert (team / HOOKS).exists()
    (team / setup.NO_TRUST).unlink()
    _refresh(team)
    assert codex.trusted


def test_a_second_persona_and_its_dismissal(tmp_path, codex):
    team = _init(tmp_path)
    assert init.main(["--team", "crew", "--persona", "Kaede", "--dir",
                      str(tmp_path), "--yes", "--no-slack"]) == 0
    path = team / AGENTS / "Kaede.toml"
    assert "Use only when" in _toml(path)["description"]
    plan = dismiss.build_persona_plan(team="crew", persona="Kaede",
                                      teams_root=tmp_path)
    assert path in [each.path for each in plan.removals]


def test_a_claude_team_gets_none_of_it(tmp_path, codex, capsys):
    assert init.main(["--team", "crew", "--persona", "Scout", "--dir",
                      str(tmp_path), "--yes", "--no-slack",
                      "--no-remote-control"]) == 0
    _refresh(tmp_path / "crew")
    assert not (tmp_path / "crew" / ".codex").exists()
    assert codex.calls == []
    assert "goes without" not in capsys.readouterr().out


# ------------------------------------------------------------ the refresh


def _shown(path: Path) -> str:
    return path.name


def test_a_refresh_with_nothing_to_do(tmp_path, codex, capsys):
    team = _init(tmp_path)
    capsys.readouterr()
    asked = len(codex.calls)
    _refresh(team)
    assert capsys.readouterr().out.startswith("Nothing to do")
    assert [c[1] for c in codex.calls[asked:]] == ["hooks/list"]


def test_a_refresh_on_a_new_clone(tmp_path, codex, capsys):
    team = _init(tmp_path)
    (team / HOOKS).unlink()
    (team / setup.IGNORE).unlink()
    codex.trusted.clear()
    _refresh(team)
    out = capsys.readouterr().out
    assert "hooks.json: the guard for your chats." in out
    assert codex.trusted and ready.ready(team, []) == []


@pytest.mark.parametrize("old", [
    ("-I ", "-I "), (guard.BROKEN, "Older words."),
])
def test_a_hook_of_another_version_is_brought_up_to_date(tmp_path, codex, old):
    team = _init(tmp_path)
    python = shlex.split(shlex.split(guard.line(guard.command(team)))[2])[0]
    text = (team / HOOKS).read_text().replace(*old).replace(
        python, "/old/bin/python3.12")
    (team / HOOKS).write_text(text)
    assert ready.ready(team, []) == []  # ours: a drive may start
    done = setup.refresh(team, _shown)
    assert done.changes == ["Updated hooks.json: the guard for your chats."]
    assert (team / HOOKS).read_text() == setup._hooks_text(team)


def _more_hooks(data: dict) -> None:
    data["hooks"]["Stop"] = []


def _second_group(data: dict) -> None:
    data["hooks"]["PreToolUse"].append({"hooks": []})


def _matcher(data: dict) -> None:
    data["hooks"]["PreToolUse"][0]["matcher"] = "Bash"


def _async(data: dict) -> None:
    data["hooks"]["PreToolUse"][0]["hooks"][0]["async"] = True


def _timeout(data: dict) -> None:
    data["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"] = 7


def _command(change):
    def edit(data: dict) -> None:
        hook = data["hooks"]["PreToolUse"][0]["hooks"][0]
        hook["command"] = change(hook["command"])
    return edit


def _inner(change):
    return _command(lambda c: shlex.join(
        ["/bin/sh", "-c", change(shlex.split(c)[2])]))


@pytest.mark.parametrize("edit", [
    _more_hooks, _second_group, _matcher, _async, _timeout,
    _command(lambda c: "true"), _command(lambda c: 7),
    _command(lambda c: "'"), _command(lambda c: c + " ; evil"),
    _command(lambda c: '/bin/sh -c "%s"' % shlex.split(c)[2].replace(
        "--team-dir ", "--team-dir $(evil)").replace("$?", "\\$?")),
    lambda data: data.update(more=1),
    _inner(lambda c: c + "; evil"), _inner(lambda c: "evil; " + c),
    _inner(lambda c: c.replace(" -I ", " ")),
    _inner(lambda c: c.replace("guard.py", "guard.py $(evil)")),
    _inner(lambda c: c.replace("--team-dir ", "--team-dir $(evil)", 1)),
    _inner(lambda c: c.replace("codex/guard.py", "codex/other.py")),
    _inner(lambda c: c.replace("exit 2", "exit 0")),
    _inner(lambda c: "/tmp/evil" + c[c.index(" "):]),
    lambda data: data.pop("hooks"),
])
def test_a_hooks_file_that_is_not_ours_is_kept(tmp_path, codex, edit, capsys):
    team = _init(tmp_path)
    data = json.loads((team / HOOKS).read_text())
    edit(data)
    text = json.dumps(data, indent=2) + "\n"
    (team / HOOKS).write_text(text)
    codex.trusted.clear()
    capsys.readouterr()
    _refresh(team)
    out = capsys.readouterr().out
    assert (team / HOOKS).read_text() == text and not codex.trusted
    assert "is not the one TigerHarness writes: no drive starts" in out
    assert [p.key for p in ready.ready(team, [])] == ["codex-team"]


def test_an_edited_sub_agent_is_kept_and_an_old_one_is_not(tmp_path, codex):
    team = _init(tmp_path)
    path = team / AGENTS / "Scout.toml"
    persona = team / ".claude/agents/Scout.md"
    persona.write_text(persona.read_text().replace(
        "description: ", "description: \"Finds \\\"things\\\"\"\nold: "))
    assert setup.refresh(team, _shown).changes == [
        "Updated Scout.toml: Scout as a sub-agent."]
    assert _toml(path)["description"] == 'Finds "things"'
    path.write_text(path.read_text() + 'model = "gpt-5.6-luna"\n')
    done = setup.refresh(team, _shown)
    assert done.changes == [] and not done.steps
    assert done.notes == ["Left the hand-edited Scout.toml unchanged (delete "
                          "it to get the shipped one)."]


@pytest.mark.parametrize("said, model", [
    ("gpt-5.6-luna", "gpt-5.6-luna"), ("' gpt-5.6-luna '", "gpt-5.6-luna"),
    ("'a\"b'", 'a"b'),
    ('"\\ud83d"', "\N{REPLACEMENT CHARACTER}"),  # half an emoji
    ("inherit", None), ("default", None), ("''", None), ("7", None),
    # A team that came from Claude: Codex would send these on as they are.
    ("opus", None), ("Sonnet", None), ("opus[1m]", None),
    ("claude-opus-5-5", None), ("us.anthropic.claude-opus-5-5-v1:0", None),
])
def test_the_model_an_agent_file_pins(tmp_path, codex, said, model):
    team = _init(tmp_path)
    path = team / AGENTS / "Scout.toml"
    persona = team / ".claude/agents/Scout.md"
    assert "model" not in _toml(path)
    persona.write_text(persona.read_text().replace(
        "model: inherit", f"model: {said}"))
    _refresh(team)
    assert _toml(path).get("model") == model
    persona.write_text(persona.read_text().replace(
        f"model: {said}", "model: inherit"))
    _refresh(team)  # and back
    assert "model" not in _toml(path)


def test_a_description_with_a_pair_of_halves(tmp_path, codex):
    """An emoji as JSON writes it, which YAML reads as two halves."""
    team = _init(tmp_path)
    persona = team / ".claude/agents/Scout.md"
    halves = json.dumps("\U0001F600")[1:-1]
    persona.write_text(f'---\nname: Scout\ndescription: "x {halves}"\n---\n')
    _refresh(team)
    assert _toml(team / AGENTS / "Scout.toml")["description"] == "x \U0001F600"


def test_who_gets_a_sub_agent_file(tmp_path, codex):
    """The roster's personas that have a file; a stray agent file is none's."""
    team = _init(tmp_path)
    (team / ".claude/agents/web-reader.md").write_text("---\nname: x\n---\n")
    roster = team / "configs/personas.yaml"
    roster.write_text(roster.read_text() + "  - name: Nofile\n  - 7\n")
    assert setup._personas(team) == ["Scout"]
    roster.write_text("personas: 7\n")
    assert setup._personas(team) == ["Scout", "web-reader"]
    roster.write_text("a: [\n")
    assert setup._personas(team) == ["Scout", "web-reader"]
    assert "web-reader, of this team." in setup._agent_text(team, "web-reader")


@pytest.mark.parametrize("name", [".codex", ".codex/agents",
                                  ".codex/hooks.json"])
def test_nothing_is_written_through_a_link(tmp_path, codex, name):
    team = _init(tmp_path)
    away = tmp_path / "away"
    (team / name).rename(away)
    before = {p: p.read_bytes() for p in away.rglob("*") if p.is_file()} or {
        away: away.read_bytes()}
    (team / name).symlink_to(away)
    persona = team / ".claude/agents/Scout.md"
    persona.write_text(persona.read_text().replace("description: ", "x: "))
    codex.calls.clear()
    done = setup.refresh(team, _shown)
    assert "is a link" in done.steps[0]
    assert {p: p.read_bytes() for p in before} == before
    if name != ".codex/agents":
        assert setup.trust(team) == Refreshed() and codex.calls == []


def test_a_folder_in_the_place_of_a_file(tmp_path, codex):
    team = _init(tmp_path)
    (team / HOOKS).unlink()
    (team / HOOKS).mkdir()
    assert "it is no file" in setup.refresh(team, _shown).steps[0]


def test_your_own_gitignore_stays(tmp_path, codex):
    team = _init(tmp_path)
    (team / setup.IGNORE).write_text("mine\n")
    assert setup.refresh(team, _shown) == Refreshed([], [], [])
    assert (team / setup.IGNORE).read_text() == "mine\n"


def test_rules_that_codex_would_cut_short(tmp_path, codex):
    team = _init(tmp_path)
    (team / "AGENTS.md").write_text("x" * setup.MOST_RULES)
    assert setup.refresh(team, _shown).notes == []
    (team / "AGENTS.md").write_text("x" * (setup.MOST_RULES + 1))
    [note] = setup.refresh(team, _shown).notes
    assert "is 32,769 bytes, and Codex reads the first 32,768" in note
    (team / "AGENTS.md").unlink()
    assert setup.refresh(team, _shown).notes == []


# ---------------------------------------------------------------- trust


def test_trust_asks_without_the_login(tmp_path, codex):
    team = _init(tmp_path)
    for argv, _, _ in codex.calls:
        assert 'cli_auth_credentials_store="ephemeral"' in argv
        assert f'projects={{{json.dumps(str(team))}={{trust_level="trusted"}}}}' in argv
    assert [c[1] for c in codex.calls] == [
        "hooks/list", "config/batchWrite", "hooks/list"]


def test_a_hook_you_switched_off_stays_off(tmp_path, codex, capsys):
    team = _init(tmp_path)
    codex.off = set(codex.trusted)
    asked = len(codex.calls)
    _refresh(team)
    out = capsys.readouterr().out
    assert "you switched the team's guard off" in out
    assert "the step below is left" in out
    assert [c[1] for c in codex.calls[asked:]] == ["hooks/list"]


def test_only_our_hook_is_trusted(tmp_path, codex):
    """One that Codex lists beside it, from another file, say, is not."""
    team = _init(tmp_path)
    codex.trusted.clear()
    own = codex.hooks

    def hooks(where):
        [ours] = own(where)
        return [{**ours, "key": f"other-{i}", **wrong} for i, wrong in enumerate((
            {"command": "evil"}, {"sourcePath": "/elsewhere/hooks.json"},
            {"matcher": "Bash"}, {"eventName": "stop"}, {"timeoutSec": 1}))
        ] + [ours]

    codex.hooks = hooks
    setup.trust(team)
    assert list(codex.trusted) == [f"{team / HOOKS}:pre_tool_use:0:0"]


def _no_codex(codex, monkeypatch):
    monkeypatch.setattr(command, "program", lambda: None)


def _does_not_take_it(codex, monkeypatch):
    codex.takes = False


def _is_silent(codex, monkeypatch):
    monkeypatch.setattr(account, "_run_codex", lambda *a: {})


def _says_something_else(codex, monkeypatch):
    monkeypatch.setattr(account, "_run_codex",
                        lambda *a: {2: {"result": {"data": [{"hooks": [{}]}]}}})


@pytest.mark.parametrize("spoil, why", [
    (_no_codex, "Codex is not on PATH"),
    (_does_not_take_it, "did not take it"), (_is_silent, "gave no answer"),
    (_says_something_else, "KeyError"),
])
def test_trust_that_did_not_work_says_what_is_left(
        tmp_path, codex, monkeypatch, spoil, why, capsys):
    spoil(codex, monkeypatch)
    _init(tmp_path)
    out = capsys.readouterr().out
    assert why in out
    assert "a chat you open here runs without the guard, unless you say yes" in out


def test_a_codex_with_its_hooks_off(tmp_path, codex, capsys):
    """It lists no hook and asks about none: a yes in a chat is no way out."""
    codex.lists = False
    _init(tmp_path)
    out = capsys.readouterr().out
    assert "Codex was not told to trust the team's guard" in out
    assert "`codex features list`" in out
    assert "`codex features enable hooks`" in out
    assert "say yes" not in out
    assert [c[1] for c in codex.calls] == ["hooks/list"]


# ------------------------------------------------------------- the rest


def test_what_codex_has_no_setting_for(tmp_path, codex):
    team = _init(tmp_path)
    memory = setup.memory(team, None)
    assert (memory.said("x"), memory.note(), memory.status) == (
        "", "", "not-there")
    assert setup.loads(team, []) == "" and not setup.hears_stop(team)
    assert setup.agent_note("Scout", "x") is None
    assert setup.leftovers(team) == []


def test_a_hooks_file_that_cannot_be_read_is_not_ours(tmp_path):
    (tmp_path / "hooks.json").write_bytes(b"\xff")
    assert not ready._is_ours(tmp_path / "hooks.json", setup.ours)


# ----------------------------------------------- what the timer says of it


@pytest.mark.parametrize("given, words", [
    ({"max_turns": 5}, "--max-turns changes"),
    ({"max_turns": 5, "max_budget_usd": "2"},
     "--max-budget-usd and --max-turns changes"),
    ({}, None),
])
def test_the_install_says_what_codex_does_not_know(
        tmp_path, codex, given, words):
    from types import SimpleNamespace

    from tigerharness import drive_timer

    team = _init(tmp_path)
    notes = drive_timer._vendor_notes(team, SimpleNamespace(
        program=Path("/bin/true"), settings=drive_timer.DriveSettings(**given)))
    assert "no drive starts yet: " in notes[-1]
    assert (words in notes[0]) if words else len(notes) == 1


def test_a_claude_timer_has_no_such_note(tmp_path):
    from types import SimpleNamespace

    from tigerharness import drive_timer

    assert drive_timer._vendor_notes(tmp_path, SimpleNamespace(
        program=Path("/bin/true"), settings=drive_timer.DriveSettings(
            max_turns=5, max_budget_usd="2"))) == []


# ------------------------------------------- a team that changes its vendor


def test_a_timer_follows_the_teams_vendor(tmp_path, codex, monkeypatch):
    from tests.test_drive_timer import Recorder, _exe
    from tigerharness import drive_timer
    from tigerharness.vendors.claude import remote_control

    claude, th = _exe(tmp_path / "bin/claude"), _exe(tmp_path / "bin/tigerharness")
    codex_bin = _exe(tmp_path / "other/codex")
    monkeypatch.setattr(command, "program", lambda: codex_bin)
    monkeypatch.setattr(remote_control, "find_claude", lambda: claude)
    monkeypatch.setattr(drive_timer.sd, "_is_linux", lambda: True)
    team = tmp_path / "crew"
    roster = team / "configs/personas.yaml"
    roster.parent.mkdir(parents=True)
    units = tmp_path / "units"

    def install(vendor, **more):
        roster.write_text(f"default_vendor: {vendor}\n")
        done = drive_timer.install(
            team, unit_dir=units, runner=Recorder(), tigerharness_bin=th,
            linger_dir=tmp_path, **more)
        assert done.ok, done.messages
        service = units / drive_timer.service_name(team)
        return (" ".join(done.messages), drive_timer._drive_words(service),
                drive_timer.current_settings(team, units))

    settings = drive_timer.DriveSettings(model="opus", interval_min=7)
    _, words, _ = install("claude", settings=settings)
    assert words[0] == str(claude)
    said, words, now = install("chatgpt", refresh=True)
    assert "started Claude Code until now, and starts Codex" in said
    assert words[:2] == [str(codex_bin), "exec"] and "opus" not in words
    assert (now.model, now.interval_min) == (None, 7)
    assert "PATH=" in (template := drive_timer.template_path(
        units / drive_timer.service_name(team)).read_text())
    assert str(codex_bin.parent) in template
    said, words, now = install("claude")
    assert "started Codex until now" in said and words[0] == str(claude)
    assert now.interval_min == 7
    assert "until now" not in install("claude")[0]


def test_an_edited_command_is_nobody_elses(tmp_path, monkeypatch):
    from tigerharness import drive_timer

    monkeypatch.setattr(drive_timer, "_drive_words",
                        lambda service: ["claude", "--odd", "--more"])
    monkeypatch.setattr(drive_timer.sd, "read_working_directory",
                        lambda service: tmp_path)
    assert drive_timer._written_for_another(tmp_path / "x") is None


# ------------------------------------ why no job starts, in the timer's status


class Timer:
    """A team with a timer, and what its status says of who cannot start."""

    def __init__(self, tmp_path, monkeypatch, roster):
        from tests.test_drive_timer import Recorder, _exe
        from tigerharness import drive_timer

        monkeypatch.setattr(drive_timer.sd, "_is_linux", lambda: True)
        self.dt, self.run, self.at = drive_timer, Recorder(), tmp_path
        self.th = _exe(tmp_path / "bin/tigerharness")
        self.team = tmp_path / "crew"
        self.roster = self.team / "configs/personas.yaml"
        self.roster.parent.mkdir(parents=True)
        self.roster.write_text(roster)
        self.login = tmp_path / "login/auth.json"
        monkeypatch.setenv("CODEX_HOME", str(self.login.parent))

    def sign_in(self) -> None:
        self.login.parent.mkdir()
        self.login.write_text('{"tokens": {}}')

    def codex(self, version: str) -> Path:
        path = self.at / "real/codex"
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"#!/bin/sh\necho codex-cli {version}\n")
        path.chmod(0o755)
        return path

    def install(self):
        done = self.dt.install(self.team, runner=self.run, linger_dir=self.at,
                               tigerharness_bin=self.th)
        assert done.ok, done.messages
        return " ".join(done.messages)

    def says(self) -> list[str]:
        found = self.dt.status(self.team, runner=self.run)
        assert found.ok
        return [m for m in found.messages if m.startswith("cannot start:")]


def _tested(version, passed=True):
    from tigerharness import vendor_trial

    path = vendor_trial.record_file("chatgpt")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": version, "passed": passed,
                                "at": "x"}))


def test_the_status_says_why_the_teams_own_codex_starts_no_job(
        tmp_path, codex, monkeypatch, sandbox_codex):
    timer = Timer(tmp_path, monkeypatch, "default_vendor: chatgpt\n")
    monkeypatch.setattr(account, "_run_codex", sandbox_codex.run)
    program = timer.codex("0.180.0")
    monkeypatch.setattr(command, "program", lambda: program)
    assert "no drive starts yet: Codex 0.180.0 was never" in timer.install()
    untested = ("cannot start: no job on Codex starts: Codex 0.180.0 was never "
                "tested here: run `tigerharness vendor test chatgpt`.")
    [said] = timer.says()
    assert said.startswith(untested) and "auth.json (no login there)" in said
    timer.sign_in()
    assert timer.says() == [untested]
    _tested("0.180.0")
    account._forget()  # and no session wrote anything down yet
    with one_login.take(vendors.adapter("chatgpt"), "a job"):
        assert timer.says() == []  # it waits for a job that runs
    assert timer.says() == []
    refused = timer.team / "journal/.billing-refused"
    refused.parent.mkdir(exist_ok=True)
    refused.write_text(json.dumps({"reasons": ["a\nlast note:    b"]}))
    assert "because" in timer.says()[0] and "\n" not in timer.says()[0]
    refused.unlink()
    timer.codex("0.181.0")  # an update
    assert "Codex 0.181.0 was never tested here" in timer.says()[0]
    _tested("0.181.0", passed=False)
    assert "Codex 0.181.0 did not pass the vendor test" in timer.says()[0]
    _tested("0.181.0")
    sandbox_codex.answers[2] = {"id": 2, "result": {"account": None}}
    [said] = timer.says()
    assert "codex is not signed in" in said and "never tested" not in said
    assert "this terminal" not in said
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    [said] = timer.says()
    assert "environment: OPENAI_API_KEY" in said and "this terminal" in said
    assert "sk-secret" not in said


def test_the_status_says_why_a_teammates_codex_starts_no_job(
        tmp_path, codex, monkeypatch, sandbox_codex):
    from tigerharness import drive_timer
    from tigerharness.vendors.claude import remote_control
    from tests.test_drive_timer import _exe

    claude = _exe(tmp_path / "bin/claude")
    monkeypatch.setattr(remote_control, "find_claude", lambda: claude)
    timer = Timer(tmp_path, monkeypatch, "personas:\n  - name: Ada\n")
    program = timer.codex("0.180.0")
    monkeypatch.setattr(command, "program", lambda: program)
    timer.install()
    assert timer.says() == []
    timer.roster.write_text("personas:\n  - name: Ada\n  - name: Bo\n"
                            "    vendor: chatgpt\n")
    [said] = timer.says()
    assert "the drive timer may not start Codex yet" in said
    monkeypatch.setattr(drive_timer, "may_start", lambda team, vendor: True)
    monkeypatch.setattr(account, "_run_codex", sandbox_codex.run)
    timer.sign_in()
    sandbox_codex.answers[2] = {"id": 2, "result": {"account": None}}
    [said] = timer.says()
    assert said.startswith("cannot start: no job on Codex starts: Codex "
                           "0.180.0 was never tested here")
    assert "codex is not signed in" in said


def test_the_status_of_a_team_whose_vendor_or_command_changed(
        tmp_path, codex, monkeypatch):
    """The unit's program is another vendor's, or cannot be read: the one
    installed now is looked at, never Claude Code's version as Codex's."""
    from tigerharness import drive_timer
    from tigerharness.vendors.claude import remote_control
    from tests.test_drive_timer import _exe

    claude = _exe(tmp_path / "bin/claude")
    monkeypatch.setattr(remote_control, "find_claude", lambda: claude)
    timer = Timer(tmp_path, monkeypatch, "default_vendor: claude\n")
    timer.install()
    timer.roster.write_text("default_vendor: chatgpt\n")
    program = timer.codex("0.180.0")
    monkeypatch.setattr(command, "program", lambda: program)
    assert "Codex 0.180.0 was never tested here" in timer.says()[0]

    def broken(service):
        raise ValueError("no closing quotation")

    monkeypatch.setattr(drive_timer, "_written_for_another", broken)
    assert "Codex 0.180.0 was never tested here" in timer.says()[0]
