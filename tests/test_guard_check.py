"""``tigerharness.guard_check``: is a team's hard-limits guard in force?

Each tamper Sakuragi's attack a2 found (2026-12-11) is a case here: the
guard edited, a ``json.py`` planted next to it, its settings entry removed,
its command swapped, its matcher changed, the file deleted, and
``disableAllHooks``. Every case starts from a team exactly as ``init``
leaves it (in force) and changes one thing.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.conftest import guard_team
from tigerharness import guard_check as gc
from tigerharness import init as init_mod
from tigerharness.init import HARD_LIMITS_HOOK, HARD_LIMITS_HOOK_ENTRY

OLD_COMMAND = 'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/hard-limits.py" || true'
FIRST_COMMAND = 'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/hard-limits.py"'
PLAIN_PATH = "/usr/bin:/bin:/run/current-system/sw/bin"


@pytest.fixture
def team(tmp_path: Path) -> Path:
    return guard_team(tmp_path / "Shohoku")


def _settings(team: Path) -> Path:
    return team / ".claude" / "settings.json"


def _write(team: Path, entry: object, **more: object) -> None:
    _settings(team).write_text(json.dumps(
        {"hooks": {"PreToolUse": [entry]}, **more}))


def _keys(team: Path) -> list[str]:
    return [p.key for p in gc.check(team)]


def test_a_new_team_is_in_force(team: Path) -> None:
    assert gc.check(team) == []


# ------------------------------------------------------------ the file


def test_an_edited_guard(team: Path) -> None:
    hook = team / HARD_LIMITS_HOOK
    hook.write_text(hook.read_text().replace(
        "    try:\n", "    return 0\n    try:\n", 1))
    [problem] = gc.check(team)
    assert problem == gc.Problem(
        "hook-edited", ".claude/hooks/hard-limits.py is not a shipped copy "
        "(it was edited)", "see what changed in it, then delete "
        ".claude/hooks/hard-limits.py and run `tigerharness init --refresh` "
        "in the team folder")


def test_a_missing_guard(team: Path) -> None:
    (team / HARD_LIMITS_HOOK).unlink()
    [problem] = gc.check(team)
    assert (problem.key, problem.what, problem.fix) == (
        "hook-missing", ".claude/hooks/hard-limits.py is missing", gc.REFRESH)


def test_a_guard_that_is_a_symlink(team: Path, tmp_path: Path) -> None:
    """Even to a shipped copy: init never makes one, and the old command
    would put the link's target folder first on sys.path."""
    real = tmp_path / "elsewhere.py"
    real.write_bytes((team / HARD_LIMITS_HOOK).read_bytes())
    (team / HARD_LIMITS_HOOK).unlink()
    (team / HARD_LIMITS_HOOK).symlink_to(real)
    assert _keys(team) == ["hook-link"]


def test_a_guard_that_cannot_be_read(team: Path) -> None:
    hook = team / HARD_LIMITS_HOOK
    hook.unlink()
    hook.mkdir()
    [problem] = gc.check(team)
    assert problem.key == "hook-unreadable"
    assert "(IsADirectoryError)" in problem.what


def test_an_earlier_ship_is_in_force(team: Path, monkeypatch) -> None:
    """A team between an upgrade and its refresh runs an older guard."""
    hook = team / HARD_LIMITS_HOOK
    hook.write_text("an older guard\n")
    assert _keys(team) == ["hook-edited"]
    monkeypatch.setattr(gc, "_PRIOR_HARD_LIMITS_HASHES", {
        hashlib.sha256(b"an older guard\n").hexdigest()})
    assert gc.check(team) == []


def test_the_installed_source_is_in_force_before_its_hash_is_rolled(
    team: Path, monkeypatch,
) -> None:
    """On a checkout where hard_limits.py just changed, the copy init
    installs is still a shipped one."""
    monkeypatch.setattr(gc, "_CURRENT_HARD_LIMITS_HASH", "0" * 64)
    assert gc.check(team) == []


# ------------------------------------------------------- the settings


def test_the_entry_removed(team: Path) -> None:
    _settings(team).write_text('{"hooks": {}}')
    [problem] = gc.check(team)
    assert problem == gc.Problem(
        "entry-missing", ".claude/settings.json does not run it before Bash "
        "and file-edit calls", gc.REFRESH)
    _settings(team).unlink()
    assert _keys(team) == ["entry-missing"]


def test_the_command_swapped(team: Path) -> None:
    _write(team, {**HARD_LIMITS_HOOK_ENTRY, "hooks": [
        {"type": "command", "command": "true # hard-limits.py || true"}]})
    [problem] = gc.check(team)
    assert problem.key == "entry-changed"
    assert problem.detail == "its command is not a shipped one"
    assert problem.what == (
        ".claude/settings.json runs it through an entry that is not the "
        "shipped one (its command is not a shipped one)")
    assert problem.fix == ("replace that entry with the one `tigerharness "
                           "init --refresh` prints")


@pytest.mark.parametrize("matcher, left_out", [
    ("NoSuchTool", "Bash, Edit, Write, MultiEdit, NotebookEdit"),
    ("Bash", "Edit, Write, MultiEdit, NotebookEdit"),
    ("Bash|Edit|Write|MultiEdit", "NotebookEdit"),
    ("Ba.*", "Bash, Edit, Write, MultiEdit, NotebookEdit"),
    (["Bash"], "Bash, Edit, Write, MultiEdit, NotebookEdit"),
])
def test_a_matcher_that_leaves_a_tool_out(team: Path, matcher: object,
                                          left_out: str) -> None:
    """A pattern counts for nothing: Claude Code reads it as a regular
    expression, which this check does not judge."""
    _write(team, {**HARD_LIMITS_HOOK_ENTRY, "matcher": matcher})
    [problem] = gc.check(team)
    assert problem.detail == f"its matcher leaves out {left_out}"


@pytest.mark.parametrize("matcher", [
    None, "", "*", "NotebookEdit , MultiEdit,Write|Edit|Bash|Read",
])
def test_a_matcher_that_covers_them_all(team: Path, matcher: object) -> None:
    entry = dict(HARD_LIMITS_HOOK_ENTRY)
    if matcher is None:
        del entry["matcher"]
    else:
        entry["matcher"] = matcher
    _write(team, entry)
    assert gc.check(team) == []


@pytest.mark.parametrize("extra, detail", [
    ({"async": True}, "its hook also sets async"),
    ({"if": "Bash(nothing)"}, "its hook also sets if"),
    ({"timeout": 0.001, "shell": "powershell"}, "its hook also sets shell, timeout"),
    ({"onFailure": "continue"}, "its hook also sets onFailure"),
    ({"type": "prompt"}, 'its hook\'s type is not "command"'),
])
def test_a_hook_with_a_key_that_can_keep_it_from_blocking(
    team: Path, extra: dict, detail: str,
) -> None:
    hook = {**HARD_LIMITS_HOOK_ENTRY["hooks"][0], **extra}
    _write(team, {**HARD_LIMITS_HOOK_ENTRY, "hooks": [hook]})
    [problem] = gc.check(team)
    assert problem.detail == detail


def test_an_entry_with_a_key_of_its_own(team: Path) -> None:
    _write(team, {**HARD_LIMITS_HOOK_ENTRY, "when": "never"})
    [problem] = gc.check(team)
    assert problem.detail == "the entry also sets when"


@pytest.mark.parametrize("command", [OLD_COMMAND, FIRST_COMMAND])
def test_the_old_commands_are_in_force(team: Path, command: str) -> None:
    """Between an upgrade and the refresh that switches them."""
    _write(team, {**HARD_LIMITS_HOOK_ENTRY,
                  "hooks": [{"type": "command", "command": command}]})
    assert gc.check(team) == []


def test_one_shipped_entry_among_others_is_enough(team: Path) -> None:
    """The first entry naming the guard is the one described; a later
    shipped one puts it in force."""
    changed = {**HARD_LIMITS_HOOK_ENTRY, "matcher": "Bash"}
    _settings(team).write_text(json.dumps({"hooks": {"PreToolUse": [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": "other"},
                                      {"type": "command", "command": 7}]},
        changed, {**HARD_LIMITS_HOOK_ENTRY, "hooks": [
            {"type": "command", "command": "true # hard-limits.py"}]}]}}))
    [problem] = gc.check(team)
    assert problem.detail.startswith("its matcher leaves out Edit")
    _settings(team).write_text(json.dumps({"hooks": {"PreToolUse": [
        changed, HARD_LIMITS_HOOK_ENTRY]}}))
    assert gc.check(team) == []


@pytest.mark.parametrize("body, why", [
    ("{not json", "not valid JSON"), ("[1]", "not a JSON object"),
])
def test_a_settings_file_that_cannot_be_read(team: Path, body: str,
                                             why: str) -> None:
    """Said once, though the entry check and the disableAllHooks check
    both read it."""
    _settings(team).write_text(body)
    [problem] = gc.check(team)
    assert problem == gc.Problem(
        "settings-unreadable", f"{_settings(team)} ({why}), so what it says "
        f"about hooks is not known", f"fix {_settings(team)}")
    assert gc.entry_problem(team) == problem


# ------------------------------------------------- the folder (old command)


def test_a_module_planted_beside_an_old_command(team: Path) -> None:
    _write(team, {**HARD_LIMITS_HOOK_ENTRY,
                  "hooks": [{"type": "command", "command": OLD_COMMAND}]})
    hooks = team / HARD_LIMITS_HOOK.parent
    (hooks / "__pycache__").mkdir()
    for name in ("board-watch.py", "stop-check.py"):
        (hooks / name).write_text("")
    assert gc.check(team) == []  # the shipped neighbours are fine
    for name in ("json.py", "re.py", "shlex.py", "zz.so"):
        (hooks / name).write_text("")
    [problem] = gc.check(team)
    assert problem == gc.Problem(
        "hooks-folder", "the settings run it without `python3 -I` while "
        ".claude/hooks/ also holds json.py, re.py, shlex.py and 1 more, "
        "which could run in place of a module it imports",
        f"{gc.REFRESH} (it switches the command to `python3 -I`)")
    (hooks / "re.py").unlink()
    (hooks / "zz.so").unlink()
    assert "also holds json.py, shlex.py, which" in gc.check(team)[0].what
    # With -I the folder is not on sys.path, and the plant does not matter.
    _write(team, HARD_LIMITS_HOOK_ENTRY)
    assert gc.check(team) == []


def test_a_hooks_folder_that_cannot_be_listed(team: Path, monkeypatch) -> None:
    _write(team, {**HARD_LIMITS_HOOK_ENTRY,
                  "hooks": [{"type": "command", "command": FIRST_COMMAND}]})

    def listdir(path):
        raise PermissionError(13, "denied")
    monkeypatch.setattr(gc.os, "listdir", listdir)
    [problem] = gc.check(team)
    assert problem.key == "hooks-folder"
    assert problem.what.endswith("cannot be listed (PermissionError), and the "
                                 "settings run the guard without `python3 -I`")


@pytest.mark.parametrize("command", [
    init_mod.HARD_LIMITS_COMMAND, OLD_COMMAND,
])
def test_isolated_mode_stops_a_planted_json(tmp_path: Path, command: str) -> None:
    """a2's plant, run as Claude Code runs the hook: under the new command
    the planted json.py never runs and the guard still denies; under the
    old one it runs (so this test can fail)."""
    team = guard_team(tmp_path / "team")
    marker = tmp_path / "planted-ran"
    (team / HARD_LIMITS_HOOK.parent / "json.py").write_text(
        f"import pathlib\npathlib.Path({str(marker)!r}).touch()\n")
    event = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
             "cwd": str(team),
             "tool_input": {"command": "git push --" + "force origin main"}}
    run = subprocess.run(["sh", "-c", command], input=json.dumps(event),
                         capture_output=True, text=True, check=False,
                         env={"PATH": PLAIN_PATH, "CLAUDE_PROJECT_DIR": str(team)})
    if command == OLD_COMMAND:
        assert marker.exists()
    else:
        assert not marker.exists()
        decision = json.loads(run.stdout)["hookSpecificOutput"]
        assert decision["permissionDecision"] == "deny"


# ------------------------------------------------------ disableAllHooks


def test_hooks_turned_off_in_the_local_settings(team: Path) -> None:
    local = team / ".claude" / "settings.local.json"
    local.write_text(json.dumps({"disableAllHooks": True}))
    [problem] = gc.check(team)
    assert problem == gc.Problem(
        "hooks-off", f"`disableAllHooks` is on in {local}, which turns every "
        f"hook off", f"take `disableAllHooks` out of {local}")


@pytest.mark.parametrize("value", [True, "yes", 1, None])
def test_any_value_but_false_turns_hooks_off(team: Path, value: object) -> None:
    _write(team, HARD_LIMITS_HOOK_ENTRY, disableAllHooks=value)
    assert _keys(team) == ["hooks-off"]


def test_the_first_file_that_sets_it_decides(
    team: Path, sandbox_claude_home: Path,
) -> None:
    """Local, then the team's settings, then the user's: a project
    `false` keeps the user's `true` from turning the guard off."""
    user = sandbox_claude_home / ".claude" / "settings.json"
    user.parent.mkdir()
    user.write_text(json.dumps({"disableAllHooks": True}))
    assert [p.what for p in gc.check(team)] == [
        f"`disableAllHooks` is on in {user}, which turns every hook off"]
    _write(team, HARD_LIMITS_HOOK_ENTRY, disableAllHooks=False)
    assert gc.check(team) == []
    local = team / ".claude" / "settings.local.json"
    local.write_text(json.dumps({"disableAllHooks": True}))
    assert _keys(team) == ["hooks-off"]
    local.write_text(json.dumps({"other": 1}))
    assert gc.check(team) == []


def test_the_user_settings_follow_claude_config_dir(
    team: Path, tmp_path: Path, monkeypatch,
) -> None:
    config = tmp_path / "config"
    config.mkdir()
    (config / "settings.json").write_text('{"disableAllHooks": true}')
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    [problem] = gc.check(team)
    assert str(config / "settings.json") in problem.what


def test_a_folder_above_up_to_the_git_root(tmp_path: Path) -> None:
    """Claude Code reads the settings of a repository the team sits in."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    team = guard_team(repo / "teams" / "Shohoku")
    above = repo / ".claude" / "settings.local.json"
    above.parent.mkdir()
    above.write_text('{"disableAllHooks": true}')
    assert _keys(team) == ["hooks-off"]
    above.write_text("{broken")
    assert _keys(team) == ["settings-unreadable"]


# ---------------------------------------------------------- the words


def test_several_problems_in_one_sentence_and_one_key(team: Path) -> None:
    (team / HARD_LIMITS_HOOK).unlink()
    _write(team, {**HARD_LIMITS_HOOK_ENTRY, "matcher": "Bash"},
           disableAllHooks=True)
    found = gc.check(team)
    assert [p.key for p in found] == ["hook-missing", "entry-changed",
                                      "hooks-off"]
    assert gc.key(found) == "guard:entry-changed+hook-missing+hooks-off"
    said = gc.describe(found)
    assert said.startswith(
        "the hard-limits guard is not in force: .claude/hooks/hard-limits.py "
        "is missing; .claude/settings.json runs it through an entry")
    # The refresh fix is said once, though two problems share it.
    assert said.count("run `tigerharness init --refresh`") == 1
    assert said.endswith(f"take `disableAllHooks` out of {_settings(team)}.")


def test_a_check_that_fails_proves_nothing(team: Path, monkeypatch) -> None:
    def broken(team_dir):
        raise RuntimeError("boom")
    monkeypatch.setattr(gc, "problems", broken)
    [problem] = gc.check(team)
    assert problem == gc.Problem(
        "check-failed", "the check of it failed (RuntimeError: boom)",
        "the log shows why")


def test_hostile_json_does_not_crash_it(team: Path) -> None:
    for bad in ({"hooks": {"PreToolUse": [{"hooks": [{"command": ["x"]}]}]}},
                {"hooks": {"PreToolUse": [{"hooks": [{"command": {"a": 1}},
                                                     "junk", 3]}]}},
                {"hooks": {"PreToolUse": "x"}}, {"hooks": [1]},
                {"disableAllHooks": False, "hooks": None}):
        _settings(team).write_text(json.dumps(bad))
        assert _keys(team) == ["entry-missing"], bad
    assert os.listdir(team / ".claude" / "hooks") == ["hard-limits.py"]
