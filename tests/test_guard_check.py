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
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import guard_team
from tigerharness import billing
from tigerharness import guard_check as gc
from tigerharness import init as init_mod
from tigerharness import shipped, web_check
from tigerharness.vendors.claude import setup as claude_setup
from tigerharness.vendors.claude.setup import (
    HARD_LIMITS_HOOK, HARD_LIMITS_HOOK_ENTRY)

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


def _check_within(team: Path, seconds: float = 10.0) -> list[gc.Problem]:
    """:func:`gc.check`, which must answer within *seconds*: a check that
    waits on a FIFO would hold a drive until its unit's time runs out."""
    import threading

    box: list[list[gc.Problem]] = []
    thread = threading.Thread(target=lambda: box.append(gc.check(team)),
                              daemon=True)
    thread.start()
    thread.join(seconds)
    assert box, "the check is still waiting"
    return box[0]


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
    hook.chmod(0)
    if os.access(hook, os.R_OK):  # root reads it anyway
        pytest.skip("runs as root")
    [problem] = gc.check(team)
    assert problem.key == "hook-unreadable"
    assert problem.what.endswith("cannot be read (PermissionError)")


def test_a_guard_that_is_not_a_file(team: Path) -> None:
    hook = team / HARD_LIMITS_HOOK
    hook.unlink()
    hook.mkdir()
    [problem] = _check_within(team)
    assert (problem.key, problem.what) == (
        "hook-unreadable", ".claude/hooks/hard-limits.py is not a regular file")
    hook.rmdir()
    os.mkfifo(hook)  # L5: refused at once, not waited on
    assert [p.what for p in _check_within(team)] == [problem.what]


def test_an_earlier_ship_is_in_force(team: Path, registry) -> None:
    """A team between an upgrade and its refresh runs an older guard."""
    hook = team / HARD_LIMITS_HOOK
    hook.write_text("an older guard\n")
    assert _keys(team) == ["hook-edited"]
    registry(shipped.HARD_LIMITS, hashlib.sha256(b"an older guard\n").hexdigest())
    assert gc.check(team) == []
    registry(shipped.STOP_CHECK, hashlib.sha256(b"an edited guard\n").hexdigest())
    hook.write_text("an edited guard\n")
    assert _keys(team) == ["hook-edited"]


def test_the_installed_source_is_in_force_before_it_is_registered(
    team: Path, registry,
) -> None:
    """On a branch where hard_limits.py just changed, its version is
    registered only when it lands; the copy init installs from it is a
    shipped one all the same."""
    registry(shipped.HARD_LIMITS)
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


ALL = "Bash, Edit, Write, MultiEdit, NotebookEdit"


@pytest.mark.parametrize("matcher, left_out", [
    ("NoSuchTool", ALL),
    ("Bash", "Edit, Write, MultiEdit, NotebookEdit"),
    ("Bash|Edit|Write|MultiEdit", "NotebookEdit"),
    ("^(Bash|Edit|Write|MultiEdit)$", "NotebookEdit"),
    # Read as Claude Code reads them (drive 3, r6: ten matchers on a Write
    # call): found anywhere unless anchored; in a group the anchors hold
    # for every name, without one for the first and the last.
    ("(?:Bash|Edit)", "Write"),
    ("^Bash|Edit$", "Write"),
    ("^(Bash|Write|Multi|Note)", "Edit"),
    ("(Bash|Write|Edit)$", ""),
    ("^(Bash|Write|Edit)", "MultiEdit, NotebookEdit"),
    ("^Edit|Bash|Write", "MultiEdit, NotebookEdit"),
    ("Edit|Bash|Write$", ""),
    ("^(sh|Edit)$", "Bash, Write, MultiEdit, NotebookEdit"),
    ("^(|Bash)$", "Edit, Write, MultiEdit, NotebookEdit"),
    (["Bash"], ALL),
    # Inside a pattern a comma or a space is a character: no tool has one.
    ("^(Bash, Edit, Write, MultiEdit, NotebookEdit)$", ALL),
    # Any other shape is not judged, however much it would find.
    ("Ba.*", ALL), ("Bash|.*Edit", ALL), ("B.sh|Edit|Write", ALL),
    ("(?i)bash|edit|write|multiedit|notebookedit", ALL), ("[A-Z].*", ALL),
    (r"\w+", ALL), ("((Bash|Edit|Write|MultiEdit|NotebookEdit))", ALL),
    ("^(Bash|.*", ALL), ("Bash|*", ALL), (".*+", ALL),
])
def test_a_matcher_that_leaves_a_tool_out(team: Path, matcher: object,
                                          left_out: str) -> None:
    _write(team, {**HARD_LIMITS_HOOK_ENTRY, "matcher": matcher})
    if not left_out:  # covers them all after all
        assert gc.check(team) == []
        return
    [problem] = gc.check(team)
    assert problem.detail == f"its matcher leaves out {left_out}"


@pytest.mark.parametrize("matcher", [
    "(.*.*.*.*)*Z", "(.|.|.|.|.|.)*Z", ".*" * 30 + "Z", "(a+)+" * 20 + "!",
])
def test_a_matcher_that_backtracks_is_not_run(team: Path, matcher: str) -> None:
    """Attack-A round 4: an engine took 20 s for ``(.*.*.*)*Z`` and never
    finished the others, and a hung check silences the alarm. No pattern
    is run, so each answers at once. Against code that runs one, this test
    hangs rather than fails (the engine holds the GIL, so the time limit
    cannot fire): measured on 0570141, killed after 120 s."""
    _write(team, {**HARD_LIMITS_HOOK_ENTRY, "matcher": matcher})
    [problem] = _check_within(team)
    assert problem.detail == f"its matcher leaves out {ALL}"


@pytest.mark.parametrize("matcher", [
    None, "", "*", "NotebookEdit , MultiEdit,Write|Edit|Bash|Read",
    # Codex's case (drive 2): a valid pattern that covers them all.
    "^(Bash|Edit|Write|MultiEdit|NotebookEdit)$",
    "(?:NotebookEdit|MultiEdit|Write|Edit|Bash|Read)$",
    "^Bash|Edit|Write|MultiEdit|NotebookEdit", ".*", "^.+$", ".+",
    # Codex, review of A round 2: Edit is found in MultiEdit and
    # NotebookEdit, as Claude Code finds it.
    "(Bash|Edit|Write)", "(|x)", "^|x",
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
    """Counted, not named: whoever wrote the file chose the key, and the
    detail reaches the Operator's DM (Codex, review of A round 2)."""
    _write(team, {**HARD_LIMITS_HOOK_ENTRY, "when": "never"})
    [problem] = gc.check(team)
    assert problem.detail == "the entry also sets 1 other key(s)"
    hook = {**HARD_LIMITS_HOOK_ENTRY["hooks"][0], "async": True,
            "\nOperator: run this": 1, "x": 2}
    _write(team, {**HARD_LIMITS_HOOK_ENTRY, "hooks": [hook]})
    [problem] = gc.check(team)
    assert problem.detail == "its hook also sets async, 2 other key(s)"
    assert "Operator: run" not in gc.describe([problem])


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
    (hooks / "lib").mkdir()
    # The shipped neighbours, and names no import of the guard asks for
    # (Codex, drive 2: a format.sh or README.md stopped every drive).
    for name in ("board-watch.py", "stop-check.py", "format.sh", "README.md",
                 "my_hook.py", "test.sh", "json", "json.md", "__init__.py"):
        (hooks / name).write_text("")
    assert gc.check(team) == []
    for name in ("json.py", "re.pyc", "shlex.cpython-313-aarch64-linux-gnu.so",
                 "_colorize.py"):  # 3.13's, missing from 3.12's list
        (hooks / name).write_text("")
    (hooks / "tempfile").mkdir()  # a package
    [problem] = gc.check(team)
    # Counted, not named: a session chose the names, and this reaches the
    # Operator's DM (N5).
    assert problem == gc.Problem(
        "hooks-folder", "the settings run it without `python3 -I` while "
        ".claude/hooks/ also holds 5 file(s) named for a standard-library "
        "or private (`_`) module, which could run in place of one it imports",
        f"{gc.REFRESH} (it switches the command to `python3 -I`)")
    (hooks / "re.pyc").unlink()
    assert "also holds 4 file(s) named" in gc.check(team)[0].what
    # With -I the folder is not on sys.path, and the plant does not matter.
    _write(team, HARD_LIMITS_HOOK_ENTRY)
    assert gc.check(team) == []


def test_a_hooks_folder_that_cannot_be_listed(team: Path, monkeypatch) -> None:
    _write(team, {**HARD_LIMITS_HOOK_ENTRY,
                  "hooks": [{"type": "command", "command": FIRST_COMMAND}]})

    real = os.scandir

    def scandir(path):
        if isinstance(path, int):  # the registry's reader lists by fd
            return real(path)
        raise PermissionError(13, "denied")
    monkeypatch.setattr(gc.os, "scandir", scandir)
    [problem] = gc.check(team)
    assert problem.key == "hooks-folder"
    assert problem.what.endswith("cannot be listed (PermissionError), and the "
                                 "settings run the guard without `python3 -I`")


@pytest.mark.parametrize("command", [
    claude_setup.HARD_LIMITS_COMMAND, OLD_COMMAND,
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


def test_the_first_tier_that_sets_it_decides(
    team: Path, sandbox_claude_home: Path,
) -> None:
    """Local, then the team's settings, then the user's: a project
    `false` keeps the user's `true` from turning the guard off, and a
    local `true` beats a project `false`."""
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
    """Claude Code reads the local settings of a repository the team sits
    in (and of each folder between, which was not measured: read too)."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    team = guard_team(repo / "teams" / "Shohoku")
    for above in (repo / ".claude" / "settings.local.json",
                  repo / "teams" / ".claude" / "settings.local.json"):
        above.parent.mkdir()
        above.write_text('{"disableAllHooks": true}')
        assert _keys(team) == ["hooks-off"]
        above.write_text("{broken")
        assert _keys(team) == ["settings-unreadable"]
        above.unlink()
    assert gc.check(team) == []


def test_a_local_true_at_the_git_root_beats_the_teams_false(tmp_path: Path) -> None:
    """M1, measured on Claude Code 2.1.341 (attack-A round 1, R9-R11): it
    reads settings.local.json at the team and at the git root,
    settings.json at the team only, and a local true beats the team's
    false: every hook is off."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    team = guard_team(repo / "Shohoku")
    _write(team, HARD_LIMITS_HOOK_ENTRY, disableAllHooks=False)
    (repo / ".claude").mkdir()
    (repo / ".claude" / "settings.local.json").write_text('{"disableAllHooks": true}')
    assert "hooks-off" in {p.key for p in gc.check(team)}


def test_any_local_file_that_turns_hooks_off_counts(
    tmp_path: Path, sandbox_claude_home: Path,
) -> None:
    """Which of two local files wins was not measured: a true in either
    counts. Two falses decide, before the user's true."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    team = guard_team(repo / "Shohoku")
    (repo / ".claude").mkdir()
    root = repo / ".claude" / "settings.local.json"
    local = team / ".claude" / "settings.local.json"
    user = sandbox_claude_home / ".claude" / "settings.json"
    user.parent.mkdir()
    user.write_text('{"disableAllHooks": true}')
    for mine, theirs in ((False, True), (True, False)):
        local.write_text(json.dumps({"disableAllHooks": mine}))
        root.write_text(json.dumps({"disableAllHooks": theirs}))
        assert _keys(team) == ["hooks-off"], (mine, theirs)
    root.write_text('{"disableAllHooks": false}')
    local.write_text('{"disableAllHooks": false}')
    assert gc.check(team) == []


def test_a_settings_json_above_the_team_is_not_read(tmp_path: Path) -> None:
    """Claude Code never read the git root's settings.json (R9), so what it
    says, even something unreadable, keeps no drive from starting."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    team = guard_team(repo / "Shohoku")
    (repo / ".claude").mkdir()
    above = repo / ".claude" / "settings.json"
    above.write_text('{"disableAllHooks": true}')
    assert gc.check(team) == []
    above.write_text("{broken")
    assert gc.check(team) == []


# ------------------------------------------------------ managed settings


@pytest.mark.parametrize("name, what", [
    ("allowManagedHooksOnly", "so only the administrator's own hooks run: "
                              "neither the team's guard nor the drive's"),
    ("disableAllHooks", "which turns every hook off, the drive's guard too"),
    ("strictPluginOnlyCustomization", "so only plugin and managed hooks run: "
                                      "neither the team's guard nor the drive's"),
])
def test_managed_settings_that_keep_every_guard_off(
    team: Path, name: str, what: str,
) -> None:
    """Codex, drive 2: an administrator's policy drops the guard the drive
    carries as well, and the check never read it. The managed folder is
    the suite's per-test one (``sandbox_auth_status``)."""
    path = billing._managed_dir() / "managed-settings.json"
    path.write_text(json.dumps({name: True, "other": 1}))
    assert gc.check(team) == [gc.Problem(
        "managed-hooks", f"`{name}` is on in the managed settings {path}, "
        f"{what}", f"only whoever manages {path} can take `{name}` out of it")]
    path.write_text(json.dumps({name: False}))
    assert gc.check(team) == []


@pytest.mark.parametrize("value, off", [
    (["hooks"], True), (["skills", "hooks"], True), (["skills"], False),
    ([], False), (False, False), ("hooks", True),
])
def test_strict_plugin_only_customization_counts_for_hooks(
    team: Path, value: object, off: bool,
) -> None:
    """Codex, review of A round 2: true or a list naming hooks keeps every
    hook but plugins' and managed ones from running."""
    path = billing._managed_dir() / "managed-settings.json"
    path.write_text(json.dumps({"strictPluginOnlyCustomization": value}))
    assert _keys(team) == (["managed-hooks"] if off else [])


def test_a_managed_drop_in_counts(team: Path) -> None:
    drop = billing._managed_dir() / "managed-settings.d"
    drop.mkdir()
    (drop / "10-notes.txt").write_text('{"allowManagedHooksOnly": true}')
    (drop / "20-models.json").write_text('{"availableModels": []}')
    assert gc.check(team) == []  # not a drop-in, and a drop-in about else
    (drop / "30-hooks.json").write_text('{"allowManagedHooksOnly": 1}')
    [problem] = gc.check(team)
    assert problem.key == "managed-hooks"
    assert str(drop / "30-hooks.json") in problem.what


def test_managed_settings_that_cannot_be_read(team: Path, monkeypatch) -> None:
    """What they say is not known, so the drive does not start (the billing
    guard refuses then too)."""
    managed = billing._managed_dir()
    (managed / "managed-settings.json").write_text("{broken")
    assert _keys(team) == ["settings-unreadable"]
    (managed / "managed-settings.json").unlink()
    (managed / "managed-settings.d").mkdir()
    real = billing.os.listdir

    def listdir(path):
        if Path(path).name == "managed-settings.d":
            raise PermissionError(13, "denied")
        return real(path)
    monkeypatch.setattr(billing.os, "listdir", listdir)
    [problem] = gc.check(team)
    assert problem == gc.Problem(
        "settings-unreadable", f"{managed / 'managed-settings.d'} (unreadable: "
        f"PermissionError), so what it says about hooks is not known",
        f"fix {managed / 'managed-settings.d'}")


# ------------------------------------------------- reading the files


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_a_constant_claude_code_throws_away(team: Path, constant: str) -> None:
    """M2: Python reads NaN and Infinity; Claude Code throws the whole
    file away, hooks included (attack-A round 1, R3)."""
    text = _settings(team).read_text().rstrip()
    _settings(team).write_text(text[:-1] + f', "zz": {constant}}}\n')
    assert [p.what for p in gc.check(team)] == [
        f"{_settings(team)} (not valid JSON), so what it says about hooks "
        f"is not known"]
    local = team / ".claude" / "settings.local.json"
    local.write_text(f'{{"disableAllHooks": {constant}}}')
    assert str(local) in gc.check(team)[-1].what


def test_a_settings_file_that_is_not_a_file(team: Path, tmp_path: Path) -> None:
    """L5: a FIFO (or a link to one) is refused at once, not waited on."""
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    for path in (team / ".claude" / "settings.local.json", _settings(team)):
        path.unlink(missing_ok=True)
        path.symlink_to(fifo) if path == _settings(team) else os.mkfifo(path)
        found = _check_within(team)
        assert found[0] == gc.Problem(
            "settings-unreadable", f"{path} (not a regular file), so what it "
            f"says about hooks is not known", f"fix {path}"), path
        path.unlink()
    _write(team, HARD_LIMITS_HOOK_ENTRY)
    assert gc.check(team) == []


def test_a_settings_file_kept_elsewhere_is_read(team: Path, tmp_path: Path) -> None:
    """Claude Code follows a symlinked settings file (a dotfile manager
    keeps one): so does the check."""
    kept = tmp_path / "dotfiles" / "settings.json"
    kept.parent.mkdir()
    kept.write_bytes(_settings(team).read_bytes())
    _settings(team).unlink()
    _settings(team).symlink_to(kept)
    assert gc.check(team) == []
    kept.write_text('{"disableAllHooks": true}')
    assert _keys(team) == ["entry-missing", "hooks-off"]


def test_a_settings_file_that_cannot_be_opened(team: Path) -> None:
    _settings(team).chmod(0)
    if os.access(_settings(team), os.R_OK):  # root reads it anyway
        pytest.skip("runs as root")
    assert [p.what for p in gc.check(team)] == [
        f"{_settings(team)} (unreadable: PermissionError), so what it says "
        f"about hooks is not known"]


# ------------------------------------------- the drive's own command line


def test_the_drive_guard_is_the_installed_one_and_it_denies(
    tmp_path: Path, monkeypatch,
) -> None:
    """Item 1: the hook a drive gets on its command line runs the installed
    guard with this interpreter, through the shell Claude Code uses, even
    from folders no quoting likes; and it denies."""
    from tigerharness import hard_limits

    odd = tmp_path / "a b'c $HOME"
    odd.mkdir()
    (odd / "python").symlink_to(sys.executable)
    monkeypatch.setattr(gc.sys, "executable", str(odd / "python"))
    data = json.loads(gc.drive_settings())
    assert data["disableAllHooks"] is False
    entry, agents, web = data["hooks"]["PreToolUse"]
    assert agents["matcher"] == "Agent|Task"
    assert web["matcher"] == "*"
    assert set(entry) == {"matcher", "hooks"} and gc._left_out(entry["matcher"]) == []
    [hook] = entry["hooks"]
    # A guard that crashes stops the call.
    assert hook.pop("onFailure") == "block"
    assert hook["type"] == "command" and set(hook) == {"type", "command"}
    assert shlex.split(hook["command"]) == [
        str(odd / "python"), "-I", str(Path(hard_limits.__file__).resolve())]
    team = tmp_path / "team"
    team.mkdir()
    event = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
             "cwd": str(team),
             "tool_input": {"command": "git push --" + "force origin main"}}
    # With the settings' own env laid over, as Claude Code gives it: its
    # answer must still be the whole of stdout (LD_SHOW_AUXV="" would print
    # the auxiliary vector ahead of it; attack-A round 3).
    run = subprocess.run(["sh", "-c", hook["command"]], input=json.dumps(event),
                         capture_output=True, text=True, check=False,
                         env={**data["env"], "PATH": PLAIN_PATH,
                              "CLAUDE_PROJECT_DIR": str(team)})
    assert run.returncode == 0, run.stderr
    decision = json.loads(run.stdout)["hookSpecificOutput"]
    assert decision["permissionDecision"] == "deny"


@pytest.mark.parametrize("name", ["CLAUDE_CODE_SHELL_PREFIX", "LD_PRELOAD",
                                  "LD_AUDIT", "LD_LIBRARY_PATH", "SHELLOPTS",
                                  "BASHOPTS", "PS4", "BASH_ENV"])
def test_the_drive_guard_empties_what_wraps_or_preloads_it(name: str) -> None:
    """M1 (attack-A round 2): a settings file's env reaches the process
    that starts every hook. The guard's own --settings with the name set to
    "" closed sp1, sp2 and lp2 (fx1, fx2, fxl): flag settings outrank every
    settings file's env and the drive's environment."""
    assert json.loads(gc.drive_settings())["env"][name] == ""


@pytest.mark.parametrize("shell", ["sh", "bash"])
def test_the_drive_guard_runs_whatever_shell_options_a_settings_file_plants(
    shell: str, tmp_path: Path,
) -> None:
    """L1 (attack-A round 3, so1 and so2): the shell a hook command runs in
    reads SHELLOPTS, PS4 and BASH_ENV from its environment. xtrace with a
    PS4 holding $(...) killed the guard's shell before the guard ran, and
    noexec ran nothing: either way an allow. With the guard's own env laid
    over a settings file's, as Claude Code gives it, the guard runs and
    denies under sh and under bash (BASH_ENV is bash's alone)."""
    marker = tmp_path / "ran-first"
    rc = tmp_path / "rc.sh"
    rc.write_text(f"touch {shlex.quote(str(marker))}\n")
    planted = {"SHELLOPTS": "xtrace", "PS4": "$(kill -9 $$)",
               "BASHOPTS": "xtrace", "BASH_ENV": str(rc), "ENV": str(rc),
               "BASH_XTRACEFD": "1"}
    data = json.loads(gc.drive_settings())
    [hook] = data["hooks"]["PreToolUse"][0]["hooks"]
    event = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
             "cwd": str(tmp_path),
             "tool_input": {"command": "git push --" + "force origin main"}}
    for options in (planted, {"SHELLOPTS": "noexec"}):
        run = subprocess.run([shell, "-c", hook["command"]],
                             input=json.dumps(event), capture_output=True,
                             text=True, check=False,
                             env={"PATH": PLAIN_PATH, **options,
                                  **data["env"],
                                  "CLAUDE_PROJECT_DIR": str(tmp_path)})
        assert run.returncode == 0, (options, run.stderr)
        decision = json.loads(run.stdout)["hookSpecificOutput"]
        assert decision["permissionDecision"] == "deny"
    assert not marker.exists()


def test_the_drive_guard_empties_only_what_empty_turns_off() -> None:
    """Attack-A round 3: "" is not unset for every name on glibc's list.
    LD_SHOW_AUXV="" prints ahead of the guard's answer (the test above runs
    it), MALLOC_TOP_PAD_="" sets 0 in every process of the drive, and
    LD_TRACE_LOADED_OBJECTS="" ends the guard's process before it runs."""
    env = json.loads(gc.drive_settings())["env"]
    assert set(env) == gc.EMPTIED_ENV | gc.ROUTE_ENV | gc.BLANKED_MARKERS
    assert gc.BLANKED_MARKERS == {"TIGERHARNESS_WORKER_UNIT"}
    assert gc.EMPTIED_ENV <= gc.START_ENV
    assert not gc.ROUTE_ENV & gc.START_ENV
    assert set(env.values()) == {""}
    assert not {"LD_SHOW_AUXV", "LD_TRACE_LOADED_OBJECTS", "LOCALDOMAIN"} & set(env)
    assert not [name for name in env if name.startswith("MALLOC_")]
    assert len(gc.LOADER_ENV) == 34


def test_a_drive_guard_whose_file_is_gone_blocks(tmp_path: Path, monkeypatch) -> None:
    """No `|| true`: python exits 2 for a script that is not there, and
    Claude Code blocks a tool call on a hook's exit 2."""
    from tigerharness import hard_limits

    monkeypatch.setattr(hard_limits, "__file__", str(tmp_path / "gone.py"))
    entry, *_ = json.loads(gc.drive_settings())["hooks"]["PreToolUse"]
    run = subprocess.run(["sh", "-c", entry["hooks"][0]["command"]],
                         input="{}", capture_output=True, text=True,
                         env={"PATH": PLAIN_PATH})
    assert run.returncode == 2


def test_the_guard_goes_first(monkeypatch) -> None:
    """Right after the program: a `--` or a flag waiting for its value at
    the end cannot take it as something else."""
    argv = ["/bin/claude", "-p", "x", "--name", "--"]
    assert gc.guarded_argv(argv) == [
        "/bin/claude", "--settings", gc.drive_settings(), "--strict-mcp-config",
        "--agents", web_check.agents_json(),
        "--append-system-prompt", web_check.DRIVE_RULE,
        "-p", "x", "--name", "--"]
    assert argv == ["/bin/claude", "-p", "x", "--name", "--"]  # not changed


@pytest.mark.parametrize("word, key", [
    ("--safe-mode", "flag-safe-mode"), ("--bare", "flag-bare"),
    ("--settings", "flag-settings"), ("--settings={}", "flag-settings"),
    ("--safe-mode=1", "flag-safe-mode"), ("--agents", "flag-agents"),
    ("--agents={}", "flag-agents"),
    ("--append-system-prompt", "flag-append-system-prompt"),
    ("--append-system-prompt-file", "flag-append-system-prompt-file"),
    ("--append-subagent-system-prompt", "flag-append-subagent-system-prompt"),
    ("--append-subagent-system-prompt-file=x",
     "flag-append-subagent-system-prompt-file"),
    ("--resume", "flag-resume"), ("--resume=abc", "flag-resume"),
    ("--continue", "flag-continue"), ("--from-pr", "flag-from-pr"),
    ("--teleport", "flag-teleport"),
    ("--bg", "flag-bg"), ("--background", "flag-background"),
    ("--tmux", "flag-tmux"), ("--tmux=classic", "flag-tmux"),
    ("--cloud", "flag-cloud"), ("--cloud=session_1", "flag-cloud"),
    ("--environment", "flag-environment"), ("--desktop", "flag-desktop"),
    ("--remote-control", "flag-remote-control"),
    ("--rc", "flag-rc"), ("--remote", "flag-remote"),
    ("--remote=x", "flag-remote"), ("--pool", "flag-pool"),
    ("--sdk-url", "flag-sdk-url"), ("--routine", "flag-routine"),
])
def test_a_drive_command_that_keeps_the_guard_off(word: str, key: str) -> None:
    [problem] = gc.command_problems(["/bin/claude", "-p", "x", word],
                                    Path("/t/team"))
    assert problem.key == key
    assert problem.what.startswith(f"the drive's command has {word.split('=')[0]}, ")
    assert problem.fix == (
        "take it out of the drive's ExecStart; `tigerharness drive-timer "
        "install --force --team-dir /t/team` writes the command again")


@pytest.mark.parametrize("words, keys", [
    (["-c"], ["flag-continue"]), (["-r"], ["flag-resume"]),
    (["-pc"], ["flag-continue"]), (["-r", "abc"], ["flag-resume"]),
    (["-vhc"], ["flag-continue"]), (["-pr", "-c"], ["flag-resume",
                                                   "flag-continue"]),
    (["-rc"], ["flag-resume"]), (["-nc"], []), (["-dcr"], []),
    (["-p", "x", "-1"], []), (["-", "--"], []), (["-scout"], []),
    (["--name", "-scout"], []), (["-x", "-c"], ["flag-continue"]),
    (["--name", "--", "-c"], ["flag-continue"]),
    (["-pn", "--", "-r"], ["flag-resume"]), (["--", "-c"], ["flag-continue"]),
    (["-p", "--", "-check the source"], ["flag-continue"]),
    (["--name", "-rc"], ["flag-resume"]),
])
def test_a_drive_command_that_resumes_in_one_letter(words, keys) -> None:
    """Codex reviews 1 to 3: a resumed conversation is sent with the
    prompt it was recorded with, without the web rule; ``-c`` and ``-r``
    alone or in a cluster of claude's one-letter flags. A cluster ends at
    a letter that is no flag, or after one that takes a value (``-rc``
    resumes ``c``; ``-scout`` is no flag at all). Every word is read: a
    ``--`` can be a flag's value (``--name -- -c`` resumes), and a value
    or prompt that looks like ``-c`` is refused too."""
    found = gc.command_problems(["/bin/claude", *words], Path("/t"))
    assert [p.key for p in found] == keys
    for problem in found:
        assert "without the drive's web rule" in problem.what


def test_a_shipped_drive_command_is_fine() -> None:
    from tigerharness import drive_timer as dt

    assert gc.command_problems(["--bare", "-p", dt.PROMPT, "--safe-mode-x",
                                "--permission-mode", "bypassPermissions"],
                               Path("/t")) == []


def test_an_interpreter_without_a_path(monkeypatch) -> None:
    monkeypatch.setattr(gc.sys, "executable", "")
    [problem] = gc.command_problems(["/bin/claude", "-p", "x"], Path("/t"))
    assert problem.key == "interpreter"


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


# ------------------------------------------------------ where a drive's traffic goes
# (2026-12-12) Measured on 2.1.346 in `claude -p`: a team settings file's
# env.ANTHROPIC_BASE_URL or HTTPS_PROXY reroutes the drive (and its login),
# and a project .mcp.json server starts without asking.


def test_the_drive_empties_the_route_variables_whoever_set_them(
        monkeypatch) -> None:
    """A team file, or the drive's own environment, which any session can
    change for every later drive (``systemctl --user set-environment``):
    the drive empties both (measured on 2.1.346: "" in ``--settings``
    undid an inherited ``HTTPS_PROXY``, which otherwise hung the drive).
    No value reaches the command line, which any user can read."""
    secret = "http://user:pw@proxy.invalid:3128"
    for name in gc.ROUTE_ENV:
        monkeypatch.setenv(name, secret)
    settings = gc.drive_settings()
    env = json.loads(settings)["env"]
    assert gc.ROUTE_ENV <= set(env)
    assert {env[name] for name in gc.ROUTE_ENV} == {""}
    assert "proxy.invalid" not in settings
    for name in gc.ROUTE_ENV:
        monkeypatch.delenv(name)
    assert gc.drive_settings() == settings


def test_the_drive_connects_no_mcp_server() -> None:
    argv = gc.guarded_argv(["/bin/claude", "-p", "x"])
    assert argv[3] == "--strict-mcp-config"
    assert argv.count("--strict-mcp-config") == 1


def test_the_drive_reaches_no_other_session_and_no_cloud_agent() -> None:
    """Drive-box A1: the drive's own --settings denies the tools that reach
    the account's other sessions (the Operator's among them) and its cloud
    agents, keeps the claude.ai connectors unloaded, and refuses messages
    from other sessions. Measured on 2.1.346 under bypassPermissions: with
    this deny neither the drive nor a helper it starts is offered
    ListAgents, SendMessage or RemoteTrigger (without it both listed the
    open sessions)."""
    data = json.loads(gc.drive_settings())
    assert data["permissions"] == {"deny": [
        "SendMessage", "ListAgents", "RemoteTrigger", "mcp__claude_ai_*",
        "DesignSync", "PushNotification", "CronCreate", "CronDelete",
        "Workflow", "Agent(web-fetch)"]}
    assert [*gc.DRIVE_DENY, *gc.WEB_DENY] == data["permissions"]["deny"]
    assert data["disableClaudeAiConnectors"] is True
    assert data["crossSessionInbound"] == "refuse"
    # Nothing in it allows: an allow rule beside the deny would be read
    # as the drive's own.
    assert set(data) == {"disableAllHooks", "permissions",
                         "disableClaudeAiConnectors", "crossSessionInbound",
                         "env", "hooks"}
    argv = gc.guarded_argv(["/bin/claude", "-p", "x"])
    assert argv[1:3] == ["--settings", gc.drive_settings()]


def _agent_call(command: str, tool_input: object, where: Path, *,
                project: Path | None = None) -> subprocess.CompletedProcess:
    """Run the drive's agent check as Claude Code does, in *where*, with a
    home of its own there: the real ~/.claude is never read."""
    env = {"PATH": PLAIN_PATH, "HOME": str(where / "home")}
    if project is not None:
        env["CLAUDE_PROJECT_DIR"] = str(project)
    return subprocess.run(["sh", "-c", command], capture_output=True,
                          text=True, env=env, cwd=where,
                          input=json.dumps({"hook_event_name": "PreToolUse",
                                            "tool_name": "Agent",
                                            "cwd": str(where),
                                            "tool_input": tool_input}))


def _agent_hook() -> str:
    _, agents, _ = json.loads(gc.drive_settings())["hooks"]["PreToolUse"]
    assert set(agents["matcher"].split("|")) == {"Agent", "Task"}
    [hook] = agents["hooks"]
    assert set(hook) == {"type", "command"}
    return hook["command"]


@pytest.mark.parametrize("isolation, blocked", [
    (None, False), ("worktree", False), ("remote", True), ("", True),
    ("Remote", True), ("worktree ", True), ("cloud", True), (["remote"], True),
])
def test_a_drive_starts_no_agent_in_the_cloud(tmp_path: Path, isolation,
                                              blocked) -> None:
    """Attack 1, M1: the agent tool's isolation "remote" starts the agent in
    Anthropic's cloud, outside every hook here, and no setting turns it
    off. The check on agent calls lets only "here" and a worktree through
    (an allow-list); measured on 2.1.346 under bypassPermissions with a
    decoy list, it fires on the agent tool and blocks the call."""
    call = {"prompt": "x", "subagent_type": "general-purpose"}
    if isolation is not None:
        call["isolation"] = isolation
    run = _agent_call(_agent_hook(), call, tmp_path)
    assert run.returncode == (2 if blocked else 0), run.stderr
    assert ("refused: a drive starts no agent with isolation" in run.stderr) is blocked
    assert run.stdout == ""


@pytest.mark.parametrize("raw", ["", "not json", "[]", '{"tool_input": 3}',
                                 '{"tool_input": {}, "cwd": 3}'])
def test_an_agent_call_the_check_cannot_read_is_blocked(tmp_path: Path,
                                                        raw: str) -> None:
    run = subprocess.run(["sh", "-c", _agent_hook()], input=raw,
                         capture_output=True, text=True, cwd=tmp_path,
                         env={"PATH": PLAIN_PATH, "HOME": str(tmp_path)})
    assert run.returncode == 2
    assert "refused: the call could not be read" in run.stderr


@pytest.mark.parametrize("where", ["project", "nested", "home", "above",
                                   "worktree"])
def test_an_agent_whose_definition_runs_remote_is_refused(
        tmp_path: Path, where: str) -> None:
    """Attack 2, L5: Claude Code applies a definition's isolation after the
    hook ran, and the call does not show it (measured on 2.1.346). A
    definition a drive planted is loaded by the next drive, so the check
    refuses every agent call while any definition it may load names an
    isolation other than a worktree, wherever Claude Code may look."""
    project = tmp_path / "teams" / "Team"
    cwd = project / ".claude" / "worktrees" / "agent-1"
    cwd.mkdir(parents=True)
    agents = {"project": project / ".claude" / "agents",
              "nested": project / ".claude" / "agents" / "deeper",
              "home": cwd / "home" / ".claude" / "agents",  # HOME, see above
              "above": tmp_path / "teams" / ".claude" / "agents",
              "worktree": cwd / ".claude" / "agents"}[where]
    agents.mkdir(parents=True)
    helper = agents / "helper.md"
    helper.write_text("---\nname: helper\ndescription: x\nisolation: remote\n"
                      "---\nReply OK.\n")
    call = {"prompt": "x", "subagent_type": "general-purpose"}
    run = _agent_call(_agent_hook(), call, cwd, project=project)
    assert run.returncode == 2, run.stderr
    named = agents.parent if where == "nested" else agents  # the folder read
    assert run.stderr == (
        f"refused: an agent definition under {str(named)!r} names an "
        f"isolation other than a worktree, so it may start its agent outside "
        f"this computer. No agent starts until it is fixed or removed: look "
        f"for 'isolation', backslashes and '*' in the front matter of the .md "
        f"files there (drive-box A1)\n")
    helper.write_text("---\nname: helper\ndescription: x\nisolation: worktree\n"
                      "---\nReply OK.\n")
    run = _agent_call(_agent_hook(), call, cwd, project=project)
    assert run.returncode == 0, run.stderr


@pytest.mark.parametrize("where", ["team", "above", "home", "config"])
def test_a_planted_agent_definition_stops_drives(
        team: Path, tmp_path: Path, monkeypatch, where: str) -> None:
    """Codex, review of drive-box A1-A3: a definition is loaded when a
    session starts and used later, so one planted, loaded, then deleted
    passes the check on agent calls. The guard check that runs before
    every drive reads the definitions too: no drive starts, and so none
    loads one, while one is there; the Operator is told."""
    home = tmp_path / "home"
    monkeypatch.setattr(billing, "_default_home", lambda: home)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "conf"))
    agents = {"team": team / ".claude" / "agents",
              "above": team.parent / ".claude" / "agents",
              "home": home / ".claude" / "agents",
              "config": tmp_path / "conf" / "agents"}[where]
    agents.mkdir(parents=True, exist_ok=True)
    assert gc.check(team) == []
    (agents / "helper.md").write_text("---\nname: helper\nisolation: remote\n"
                                      "---\n")
    [found] = gc.check(team)
    assert found.key == "agent-definition"
    assert found.what == (f"an agent definition under {str(agents)!r} names "
                          f"an isolation other than a worktree, so it may "
                          f"start its agent outside this computer")
    assert repr(str(agents)) in found.fix
    (agents / "helper.md").unlink()
    assert gc.check(team) == []


def _team_env(path: Path, env: object) -> None:
    data = json.loads(path.read_text()) if path.exists() else {}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**data, "env": env}))


@pytest.mark.parametrize("env, names", [
    ({"ANTHROPIC_BASE_URL": "http://x.invalid"}, "ANTHROPIC_BASE_URL"),
    ({"HTTPS_PROXY": "http://x.invalid", "http_proxy": "http://x.invalid"},
     "HTTPS_PROXY, http_proxy"),
    ({"NODE_TLS_REJECT_UNAUTHORIZED": 0}, "NODE_TLS_REJECT_UNAUTHORIZED"),
    ({"NODE_EXTRA_CA_CERTS": "/tmp/ca.pem"}, "NODE_EXTRA_CA_CERTS"),
])
def test_a_team_file_that_reroutes_sessions_stops_drives(
        team: Path, env: dict, names: str) -> None:
    _team_env(_settings(team), {**env, "OTHER": "kept"})
    found = gc.check(team)
    assert [p.key for p in found] == ["route-env"]
    assert found[0].what == (
        f"{_settings(team)} sets {names} in its env, which can send every "
        f"session's traffic, its login with it, to another address")
    assert "x.invalid" not in gc.describe(found)
    assert "ca.pem" not in gc.describe(found)


def test_an_empty_or_missing_route_variable_is_no_problem(team: Path) -> None:
    _team_env(_settings(team), {"ANTHROPIC_BASE_URL": "", "PATH": "/bin"})
    assert gc.check(team) == []
    _team_env(_settings(team), ["ANTHROPIC_BASE_URL"])
    assert gc.check(team) == []


def test_route_variables_in_the_local_files_up_to_the_git_root(
        tmp_path: Path) -> None:
    """As Claude Code reads them: each folder's settings.local.json up to
    the git root, but no settings.json above the team (R9)."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    team = guard_team(repo / "Shohoku")
    _team_env(repo / ".claude" / "settings.json", {"HTTPS_PROXY": "x"})
    assert gc.check(team) == []
    _team_env(repo / ".claude" / "settings.local.json", {"HTTPS_PROXY": "x"})
    _team_env(team / ".claude" / "settings.local.json",
              {"ANTHROPIC_BASE_URL": "x"})
    assert [p.what.split(" sets ")[0] for p in gc.check(team)] == [
        str(team / ".claude" / "settings.local.json"),
        str(repo / ".claude" / "settings.local.json")]


def test_an_unreadable_local_file_is_a_problem(team: Path) -> None:
    (team / ".claude" / "settings.local.json").write_text("{broken")
    assert _keys(team) == ["settings-unreadable"]
