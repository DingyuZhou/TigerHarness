"""The team's worker server (``tigerharness worker``; the team's
knowledge/workers-plan.md, T2). No test starts a real ``claude`` or touches
the real systemd: the tool look runs a stand-in, and ``systemctl`` is the
suite's recorder."""
from __future__ import annotations

import io
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from tests.conftest import guard_team
from tigerharness import drive_feed, guard_check, init, tool_check, web_check
from tigerharness import remote_control as rc
from tigerharness import systemd as sd
from tigerharness import worker, worker_hook
from tigerharness.cli import main as cli_main

SRC = Path(init.__file__).resolve().parent

LESSON = "A lesson line every session reads."


def _team(tmp_path: Path, name: str = "Shohoku") -> Path:
    team = tmp_path / name
    (team / "configs").mkdir(parents=True)
    (team / "configs" / "personas.yaml").write_text("personas: []\n")
    (team / "knowledge").mkdir()
    (team / "knowledge" / "team-lessons.md").write_text(f"# Lessons\n\n- {LESSON}\n")
    (team / "AGENTS.md").write_text(
        "# Bootstrap\n\nRead the lessons:\n\n@knowledge/team-lessons.md\n\n"
        "@configs/.env\n")
    (team / "configs" / ".env").write_text("SLACK_BOT_TOKEN=secret\n")
    tigerharness = team / ".venv" / "bin" / "tigerharness"
    tigerharness.parent.mkdir(parents=True)
    tigerharness.write_text("#!/bin/sh\n")
    tigerharness.chmod(0o755)
    guard_team(team)
    return team.resolve()


def _claude(tmp_path: Path) -> Path:
    claude = tmp_path / "bin" / "claude"
    claude.parent.mkdir(parents=True, exist_ok=True)
    claude.write_text("#!/bin/sh\n")
    claude.chmod(0o755)
    return claude


class Look:
    """A tool look that records its call and answers *verdict* (or the
    command it was given, unchanged)."""

    def __init__(self, problems=(), off=(), raises=None):
        self.calls: list[dict] = []
        self.problems, self.off, self.raises = list(problems), tuple(off), raises

    def __call__(self, argv, env, **kwargs):
        self.calls.append({"argv": argv, "env": env, **kwargs})
        if self.raises:
            raise self.raises
        if self.off:
            argv = tool_check.denying(argv, self.off)
        return tool_check.Verdict(argv, self.problems, self.off)


class Told:
    """A notifier that records each DM, and answers *ok*."""

    def __init__(self, ok: bool = True):
        self.texts: list[str] = []
        self.ok = ok

    def __call__(self):
        return self

    def dm_text(self, text: str) -> bool:
        self.texts.append(text)
        return self.ok


@pytest.fixture(autouse=True)
def _throwaway_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Whatever a test leaves to ``Path.home()`` (``remove``'s told
    record, say) lands in a throwaway folder, never the Operator's; and
    no drop-in folder of the real runtime one is read."""
    monkeypatch.setenv("HOME", str(tmp_path / "test-home"))
    monkeypatch.setattr(worker, "_runtime_units",
                        lambda: tmp_path / "test-run" / "systemd" / "user")


REAL_FLAGS_PROBLEM = worker._flags_problem


@pytest.fixture(autouse=True)
def _flags_named(monkeypatch: pytest.MonkeyPatch) -> None:
    """``prepare``'s look at ``claude remote-control --help`` finds every
    flag: its own tests run the real one on stand-ins."""
    monkeypatch.setattr(worker, "_flags_problem", lambda *args: None)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    return home


@pytest.fixture
def team(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)  # prepare moves to the team root
    return _team(tmp_path)


def _unit(team: Path, home: Path, claude: Path = Path("/bin/claude")) -> Path:
    """The unit ``install`` would have written for *team* under *home*,
    which ``prepare`` checks it runs for (made when missing)."""
    unit = sd.default_unit_dir(home) / worker.unit_name(team)
    if not unit.exists():
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text(worker.render_unit(
            team_dir=team, claude_bin=claude,
            tigerharness_bin=team / ".venv" / "bin" / "tigerharness",
            path_env="/usr/bin"))
    return unit


def _looked(team: Path, home: Path, claude: Path) -> None:
    """The binary record ``prepare`` writes, naming what *claude* leads
    to now, which ``serve`` starts."""
    worker._record(team, home, claude, Path(os.path.realpath(claude)),
                   "{}", 1.0)


def _prepare(team: Path, home: Path, look=None, told=None, claude=None,
             now: float = 1000.0):
    look = look if look is not None else Look()
    told = told if told is not None else Told()
    _unit(team, home, claude or Path("/bin/claude"))
    code = worker.prepare(team, claude or Path("/bin/claude"), home=home,
                          look=look, notifier=told, now=lambda: now)
    return code, look, told


# ------------------------------------------------------------------ names


def test_names_and_places(tmp_path: Path) -> None:
    team = Path("/teams/Sai Team")
    assert worker.unit_name(team) == "claude-worker-sai-team.service"
    assert worker.worker_dir(team) == worker.worker_dir(team)
    assert worker.settings_path(team, tmp_path) == (
        tmp_path / ".config/tigerharness/workers/sai-team/settings.json")
    assert worker.state_dir(team, tmp_path) == (
        tmp_path / ".local/state/tigerharness/workers/sai-team")
    assert worker.config_dir(team).parent == (
        Path.home() / ".config/tigerharness/workers")


# --------------------------------------------------------------- settings


def test_the_settings_are_a_drives_plus_the_workers_from_one_source(
    team: Path,
) -> None:
    drive = json.loads(guard_check.drive_settings(team))
    settings = json.loads(worker.worker_settings(team))
    # A drive's own settings are the same but for the team root on two hook
    # commands (T3): the guard's and the agent check's.
    plain = json.loads(guard_check.drive_settings())
    flagged = json.dumps(plain).replace(
        "hard_limits.py\"", f"hard_limits.py --team-dir {team}\"").replace(
        "agent_check.py worktree", f"agent_check.py --team-dir {team} worktree")
    assert json.loads(flagged) == drive != plain
    for key, value in drive.items():
        if key not in ("permissions", "env", "hooks"):
            assert settings[key] == value, key
    deny = settings["permissions"]["deny"]
    assert deny == drive["permissions"]["deny"] + list(worker.WORKER_DENY)
    assert set(settings["permissions"]) == {"deny"}
    assert settings["env"] == {**drive["env"],
                               "TIGERHARNESS_WORKER_UNIT": "claude-worker-shohoku.service",
                               "TIGERHARNESS_JOURNAL_DIR": str(team / "journal"),
                               "CLAUDE_CODE_FORK_SUBAGENT": "",
                               "CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS": "",
                               "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "200000",
                               "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "",
                               "DISABLE_AUTO_COMPACT": "",
                               "DISABLE_COMPACT": ""}
    for event, entries in drive["hooks"].items():
        assert settings["hooks"][event][:len(entries)] == entries, event
    added = {event: entries[len(drive["hooks"].get(event, [])):]
             for event, entries in settings["hooks"].items()}
    assert added == {
        "PreToolUse": [{"matcher": "mcp__.*", "hooks": [
            {"type": "command", "command": worker.MCP_REFUSAL}]}],
        "PostToolUse": [{"matcher": "*", "hooks": [
            {"type": "command", "command": worker.stop_check_command(team)}]},
            {"matcher": "Agent|Task", "hooks": [
                {"type": "command",
                 "command": worker.hook_text_command("report", team)}]}],
        "PostToolUseFailure": [], "SessionEnd": [],
        "SessionStart": [{"hooks": [{"type": "command", "command":
                                     worker.hook_text_command("session-start", team)}]}],
        "SubagentStart": [{"hooks": [{"type": "command", "command":
                                      worker.hook_text_command("subagent-start", team)}]}],
        "Stop": [{"hooks": [{"type": "command", "timeout": 30,
                             "command": worker.stop_command(team)}]}],
    }
    extra = set(settings) - set(drive)
    assert extra == {"enableAllProjectMcpServers", "allowedMcpServers",
                     "autoCompactEnabled"}
    assert settings["enableAllProjectMcpServers"] is False
    assert settings["allowedMcpServers"] == []
    assert settings["autoCompactEnabled"] is True
    # The size is the variable's alone: a size a person set for their own
    # sessions with it would win over a key here.
    assert "autoCompactWindow" not in settings


def test_the_hook_commands_are_the_packages_own_files() -> None:
    py = sys.executable
    stop = worker.stop_check_command(Path("/t/O'Neil"))
    assert stop.startswith(py) and " -I " in stop
    assert stop.endswith(str(SRC / "stop_check.py")
                         + " --team-dir '/t/O'\"'\"'Neil'")
    text = worker.hook_text_command("session-start", Path("/t/O'Neil"))
    quoted = "'/t/O'\"'\"'Neil"
    assert "worker_hook.py" in text and text.endswith(
        f"session-start {quoted}' {quoted}/.worker/O'\"'\"'Neil-worker'")


def _hook_commands(settings: str) -> list[tuple[str, str]]:
    """Each hook of the settings: its event and its command."""
    return [(event, hook["command"])
            for event, groups in json.loads(settings)["hooks"].items()
            for group in groups for hook in group["hooks"]]


def test_each_hook_command_runs_from_the_top_of_the_package(tmp_path) -> None:
    """An open worker's settings, and those written now, name each hook
    where it has always been: the code may have moved, and an undone update
    takes the new file away again (ADR 0019, section 6). Each command
    works."""
    team = tmp_path / "team"
    team.mkdir()
    ran = set()
    for event, command in _hook_commands(worker.worker_settings(team)):
        words = shlex.split(command)
        if words[0] != sys.executable:
            continue  # the MCP refusal, an echo
        file = Path(words[2])
        assert file.parent == SRC and file.exists(), command
        if not file.name.startswith("worker_"):
            continue  # the checks' own tests run those by both paths
        done = subprocess.run(
            ["sh", "-c", command], cwd=team, capture_output=True, text=True,
            input=json.dumps({"hook_event_name": event, "tool_name": "Agent",
                              "agent_type": "worker-task"}))
        assert done.returncode == 0, command
        # The Stop hook says nothing here: this is no worker.
        assert done.stdout or "(NotAWorker)" in done.stderr, command
        ran.add(event)
    assert ran == {"SessionStart", "SubagentStart", "PostToolUse", "Stop"}


def test_every_drive_tool_is_reviewed_again_for_a_worker() -> None:
    """Plan 3.3, W5: each tool a drive may have is kept with a reason or
    denied, never both; Remote Control's own names from T1 likewise."""
    for name in guard_check.DRIVE_TOOLS:
        kept = name in worker.WORKER_TOOLS
        denied = tool_check.denies(name, worker.LOOK_DENY)
        assert kept != denied, name
    for name in ("Agent", "MarkChapter", "SubagentHandback", "EnterPlanMode",
                 "FetchInboxMessage",
                 "SendToProject", "SendToProjectContext", "AskUserQuestion",
                 "ExitPlanMode", "mcp__claude-artifacts__publish_files",
                 "mcp__claude-code-remote__send_message",
                 "mcp__claude-in-chrome__navigate"):
        assert (name in worker.WORKER_TOOLS) != tool_check.denies(
            name, worker.LOOK_DENY), name
    assert not [t for t in worker.WORKER_TOOLS
                if tool_check.denies(t, worker.LOOK_DENY)]
    for name in ("ScheduleWakeup", "Monitor", "EnterWorktree", "ExitWorktree"):
        assert name in guard_check.DRIVE_TOOLS and name in worker.WORKER_DENY
    assert all(reason for reason in worker.WORKER_TOOLS.values())


def test_the_mcp_hook_refuses_every_call_in_fixed_words() -> None:
    done = subprocess.run(["/bin/sh", "-c", worker.MCP_REFUSAL],
                          capture_output=True, text=True)
    assert done.returncode == 2
    assert done.stderr.startswith("refused: a worker calls no MCP tool")


def _local(team: Path, value: object, raw: str | None = None) -> None:
    (team / ".claude" / "settings.local.json").write_text(
        raw if raw is not None else json.dumps({"autoMemoryDirectory": value}))


def test_the_teams_memory_folder_is_copied_when_it_is_plainly_inside(
    team: Path,
) -> None:
    assert worker.auto_memory(team) is None  # no file
    inside = str(team / ".claude" / "agent-memory" / "Anzai")
    _local(team, inside)
    assert worker.auto_memory(team) == inside  # not made yet
    Path(inside).mkdir(parents=True)
    assert worker.auto_memory(team) == inside
    assert json.loads(worker.worker_settings(team))["autoMemoryDirectory"] == inside
    _local(team, inside + "/")
    assert worker.auto_memory(team) == inside + "/"


@pytest.mark.parametrize("value", [
    "/elsewhere/memory", "relative/memory", 7, "TEAM/../other",
    "TEAM/a//b", "TEAM/a\nb", "TEAM-other/x", "TEAM/.worker",
    "TEAM/.worker/memory",
])
def test_a_memory_folder_outside_the_team_is_left_out(
    team: Path, value: object, caplog: pytest.LogCaptureFixture,
) -> None:
    if isinstance(value, str):
        value = value.replace("TEAM", str(team))
    _local(team, value)
    assert worker.auto_memory(team) is None
    assert "autoMemoryDirectory" not in json.loads(worker.worker_settings(team))
    assert "not a plain path inside the team" in caplog.text


def test_a_memory_folder_reached_through_a_link_is_left_out(
    team: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    """Attack 1, L8: the path is walked without following a link, so a
    link to the worker folder (or anywhere) is not taken."""
    (worker.worker_dir(team) / ".claude" / "agents").mkdir(parents=True)
    (team / "mem").symlink_to(worker.worker_dir(team) / ".claude" / "agents")
    _local(team, str(team / "mem"))
    assert worker.auto_memory(team) is None
    assert "without a link" in caplog.text
    (team / "notes").mkdir()
    (team / "notes" / "deep").symlink_to(worker.worker_dir(team))
    _local(team, str(team / "notes" / "deep" / "x"))
    assert worker.auto_memory(team) is None
    _local(team, str(team / "notes" / "later" / "x"))  # not made yet: fine
    assert worker.auto_memory(team) == str(team / "notes" / "later" / "x")


def test_a_settings_folder_that_cannot_be_listed_leaves_memory_out(
    team: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    """Attack 1, L1: ``chmod 100`` on the team's ``.claude`` raised from
    auto_memory, past every catch."""
    _local(team, str(team / ".claude" / "agent-memory"))
    (team / ".claude").chmod(0o100)
    try:
        assert worker.auto_memory(team) is None
    finally:
        (team / ".claude").chmod(0o700)
    assert "settings.local.json is not read: Permission denied" in caplog.text


def test_a_memory_setting_that_cannot_be_read_is_left_out(
    team: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    _local(team, None, raw="[1, 2]")
    assert worker.auto_memory(team) is None
    _local(team, None, raw="{not json")
    assert worker.auto_memory(team) is None
    assert "not a JSON object" in caplog.text
    _local(team, None, raw="{}")
    assert worker.auto_memory(team) is None
    elsewhere = tmp_path / "planted.json"
    elsewhere.write_text(json.dumps({"autoMemoryDirectory": str(team / "x")}))
    local = team / ".claude" / "settings.local.json"
    local.unlink()
    local.symlink_to(elsewhere)
    assert worker.auto_memory(team) is None
    assert "is a link" in caplog.text
    local.unlink()
    os.mkfifo(local)
    assert _in_time(lambda: worker.auto_memory(team)) is None
    assert "not a regular file" in caplog.text


def _in_time(call, seconds: float = 10.0):
    """*call*'s answer (or what it raised), or a failure when it takes
    longer (a FIFO read)."""
    answer: list = []

    def run() -> None:
        try:
            answer.append((True, call()))
        except BaseException as exc:
            answer.append((False, exc))
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    assert answer, "it hung"
    ok, value = answer[0]
    if not ok:
        raise value
    return value


# ------------------------------------------------------------- hook texts


def _hook(argv: list[str], stdin: str = "") -> tuple[int, str]:
    import io

    out = io.StringIO()
    code = worker_hook.main(argv, io.StringIO(stdin), out)
    return code, out.getvalue()


def test_the_session_start_text_is_the_drive_rule_and_the_workers_words(
) -> None:
    code, out = _hook(["session-start", "/teams/Shohoku"])
    said = json.loads(out)["hookSpecificOutput"]
    assert code == 0 and said["hookEventName"] == "SessionStart"
    text = said["additionalContext"]
    assert text.startswith(web_check.DRIVE_RULE)
    assert "worker of the team at /teams/Shohoku" in text
    assert "/teams/Shohoku/.worker (not in a cloud container)" in text
    assert "`worker` skill" in text
    assert "must say `run_in_background: false`, the hand-off of a task too" in text


def test_a_helper_hears_of_the_refusals_and_its_notebook() -> None:
    code, out = _hook(["subagent-start", "/teams/Shohoku"],
                      json.dumps({"agent_type": "Mitsui"}))
    said = json.loads(out)["hookSpecificOutput"]
    assert code == 0 and said["hookEventName"] == "SubagentStart"
    text = said["additionalContext"]
    assert "must say `run_in_background: false`" in text
    assert "Start no command in the background" in text
    assert "/teams/Shohoku/.claude/agent-memory/<your name>/" in text
    assert "MEMORY.md is not loaded by itself" in text
    assert "worker skill" not in text and "is a worker" not in text
    assert _hook(["subagent-start", "/t"], "not json")[1]  # unnamed: told
    assert _hook(["subagent-start", "/t"], "[]")[1]


def test_the_web_reader_gets_no_helper_text() -> None:
    assert web_check.WEB_AGENT == "web-reader"
    assert _hook(["subagent-start", "/t"],
                 json.dumps({"agent_type": "web-reader"})) == (0, "")


@pytest.mark.parametrize("root", [
    "relative", "/a\nb", "/a`b", "/ä", "/" + "a" * 1024, "",
])
def test_a_team_root_that_is_not_plain_is_never_printed(root: str) -> None:
    assert _hook(["session-start", root]) == (0, "")
    assert worker_hook.plain_root(root) is None


def test_the_hook_refuses_words_it_does_not_take() -> None:
    assert _hook(["session-start"])[0] == 2
    assert _hook(["other", "/t"])[0] == 2


def test_the_hooks_run_through_the_commands_the_settings_register(
    team: Path,
) -> None:
    """As Claude Code runs them: through the shell, from the settings."""
    settings = json.loads(worker.worker_settings(team))
    start = settings["hooks"]["SessionStart"][-1]["hooks"][0]["command"]
    helper = settings["hooks"]["SubagentStart"][-1]["hooks"][0]["command"]
    out = subprocess.run(["/bin/sh", "-c", start], capture_output=True,
                         text=True, stdin=subprocess.DEVNULL, check=True).stdout
    assert str(team) in json.loads(out)["hookSpecificOutput"]["additionalContext"]
    out = subprocess.run(["/bin/sh", "-c", helper], capture_output=True,
                         text=True, input='{"agent_type": "Rukawa"}',
                         check=True).stdout
    assert "agent-memory" in json.loads(out)["hookSpecificOutput"]["additionalContext"]


# --------------------------------------------------------------- bootstrap


def test_the_bootstrap_carries_the_lessons_in_place_of_their_line(
    team: Path,
) -> None:
    text = worker.bootstrap(team)
    first, _, rest = text.partition("\n")
    assert first.startswith("<!-- Written by `tigerharness worker prepare` "
                            "from AGENTS.md and knowledge/team-lessons.md")
    assert f"Read the lessons:\n\n# Lessons\n\n- {LESSON}\n\n@configs/.env" in rest
    assert "@knowledge/team-lessons.md" not in rest
    assert "secret" not in text  # another @ line is never followed


def test_each_import_is_inlined_once_and_the_text_is_bounded(
    team: Path,
) -> None:
    """Attack 1, M1: every line of a drive-written AGENTS.md pasted the
    lessons again (a 100 MiB CLAUDE.md from 400 lines, MemoryError at the
    cap)."""
    (team / "AGENTS.md").write_text("@knowledge/team-lessons.md\n" * 5000)
    (team / "knowledge" / "team-lessons.md").write_text(
        f"- {LESSON}\n" + "x" * (worker.SOURCE_MAX - 200) + "\n")
    text = worker.bootstrap(team)
    assert text.count(LESSON) == 1
    assert "@knowledge/team-lessons.md" not in text.partition("\n")[2]
    assert len(text.encode()) <= worker.SOURCE_MAX * (1 + len(worker.IMPORTS)) + 1024


def _broken(team: Path, tmp_path: Path, kind: str, name: str) -> None:
    path = team / name
    if kind != "folder-link":
        path.unlink()
    if kind == "link":
        other = tmp_path / "other.md"
        other.write_text("# Anything\n")
        path.symlink_to(other)
    elif kind == "fifo":
        os.mkfifo(path)
    elif kind == "hardlink":
        os.link(team / "configs" / "personas.yaml", path)
    elif kind == "big":
        path.write_text("x" * (worker.SOURCE_MAX + 1))
    elif kind == "binary":
        path.write_bytes(b"\xff\xfe")
    elif kind == "folder-link":
        shutil.move(str(team / "knowledge"), str(tmp_path / "knowledge"))
        (team / "knowledge").symlink_to(tmp_path / "knowledge")


@pytest.mark.parametrize("kind, name, why", [
    ("link", "AGENTS.md", "AGENTS.md is a link"),
    ("fifo", "AGENTS.md", "AGENTS.md is not a regular file"),
    ("hardlink", "AGENTS.md", "AGENTS.md has more than one name"),
    ("big", "AGENTS.md", "AGENTS.md is bigger than 256 KiB"),
    ("binary", "AGENTS.md", "AGENTS.md is not text"),
    ("missing", "AGENTS.md", "AGENTS.md is missing"),
    ("link", "knowledge/team-lessons.md", "team-lessons.md is a link"),
    ("fifo", "knowledge/team-lessons.md", "team-lessons.md is not a regular"),
    ("folder-link", "knowledge/team-lessons.md", "knowledge is a link"),
])
def test_a_source_that_is_not_a_plain_file_is_refused_not_read(
    team: Path, home: Path, tmp_path: Path, kind: str, name: str, why: str,
) -> None:
    _broken(team, tmp_path, kind, name)
    with pytest.raises(worker._Refused, match=why):
        _in_time(lambda: worker.bootstrap(team))
    code, look, told = _in_time(lambda: _prepare(team, home))
    assert code == 1 and look.calls == [] and len(told.texts) == 1
    assert "could not be written" in told.texts[0] and why in told.texts[0]
    assert not (worker.worker_dir(team) / "CLAUDE.md").exists()


# ----------------------------------------------------------------- prepare


def test_prepare_writes_the_folder_and_the_settings_the_look_passed(
    team: Path, home: Path,
) -> None:
    code, look, told = _prepare(team, home)
    assert code == 0 and told.texts == []
    folder = worker.worker_dir(team)
    found = sorted(str(p.relative_to(folder)) for p in folder.rglob("*"))
    assert found == [".claude", ".claude/agent-memory", ".claude/agents",
                     ".claude/agents/web-reader.md",
                     ".claude/agents/worker-task.md", ".gitignore", "CLAUDE.md"]
    assert os.readlink(folder / ".claude" / "agent-memory") == str(
        team / ".claude" / "agent-memory")
    assert (folder / ".gitignore").read_text() == "*\n"
    assert (folder / "CLAUDE.md").read_text() == worker.bootstrap(team)
    reader = (folder / ".claude" / "agents" / "web-reader.md").read_text()
    assert reader.startswith("---\nname: web-reader\ndescription: \"")
    assert "\ntools: WebFetch, WebSearch\n---\n" in reader
    assert reader == worker.web_reader_file()
    task = (folder / ".claude" / "agents" / "worker-task.md").read_text()
    assert "name: worker-task" in task and "`run_in_background: false`" in task
    assert "background:" not in task.split("---")[1]
    (call,) = look.calls
    # The look runs the binary the link leads to: /usr/bin/claude where
    # /bin is a link to usr/bin (GitHub's Ubuntu), /bin/claude here.
    assert call["argv"] == worker.look_argv(Path(os.path.realpath("/bin/claude")),
                                            worker.worker_settings(team))
    assert call["argv"][1:4] == ["--settings", worker.worker_settings(team),
                                 "--strict-mcp-config"]
    assert call["deny"] == worker.LOOK_DENY
    assert call["reviewed"] is worker.WORKER_TOOLS
    assert (call["deadline"], call["total"]) == (worker.LOOK_S, worker.LOOKS_S)
    config = worker.config_dir(team, home)
    settings = (config / "settings.json").read_bytes()
    assert settings == worker.worker_settings(team).encode()
    assert (config / "prepared-settings.json").read_bytes() == settings
    assert stat.S_IMODE((config / "settings.json").stat().st_mode) == 0o600
    assert stat.S_IMODE(config.stat().st_mode) == 0o700
    binary = json.loads((config / "claude.json").read_text())
    assert binary == {"claude": "/bin/claude",
                      "binary": os.path.realpath("/bin/claude"), "at": 1000.0}
    assert Path.cwd() == team  # it found the Slack credentials from there
    assert _prepare(team, home)[0] == 0  # again: its own files pass


def test_the_agent_files_pass_the_agent_check(team: Path, home: Path) -> None:
    """The agent check refuses a definition with a backslash in its front
    matter, or an isolation it does not allow: neither of the worker's
    own may have one."""
    from tigerharness import agent_check

    for text in (worker.web_reader_file(), worker.WORKER_TASK):
        assert agent_check.definition_trouble(
            text, guard_check.LOCAL_ISOLATION) is None


def test_the_workers_web_reader_is_told_how_to_report() -> None:
    """In a worker's chat only the hand-back tool's message reaches the
    reader's caller, so its file names the tool; its tools and the rest of
    its words are a drive's reader's, whose own say nothing of it."""
    text = worker.web_reader_file()
    assert "\ntools: WebFetch, WebSearch\n---\n" in text
    before, words = text.split(web_check.PROMPT)
    assert before.endswith("---\n")
    assert words.startswith("\n\nOne more tool may be offered to you, "
                            "SubagentHandback, and the check lets it through. "
                            "When it is, call it once, as your last step, "
                            "with your whole report as its message: ")
    assert "SubagentHandback" not in web_check.agents_json()


def test_the_look_env_lacks_what_turns_hooks_off(
    team: Path, home: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_SIMPLE", "1")
    monkeypatch.setenv("LD_PRELOAD", "/x.so")
    monkeypatch.setenv("KEPT_HERE", "1")
    env = _prepare(team, home)[1].calls[0]["env"]
    assert "CLAUDE_CODE_SIMPLE" not in env and "LD_PRELOAD" not in env
    assert env["KEPT_HERE"] == "1"


def test_tools_turned_off_are_in_the_file_the_server_starts_on(
    team: Path, home: Path,
) -> None:
    """The brief: a Verdict with off set, and the file the server starts
    on holds those names in its deny; never the first settings."""
    (team / "journal").mkdir()
    code, _, told = _prepare(team, home, Look(off=("Teleport", "Fly")))
    assert code == 0 and told.texts == []
    file = json.loads(worker.settings_path(team, home).read_text())
    assert file["permissions"]["deny"][-2:] == ["Teleport", "Fly"]
    copy = worker.config_dir(team, home) / "prepared-settings.json"
    assert copy.read_bytes() == worker.settings_path(team, home).read_bytes()
    from tigerharness.journal.paths import JournalPaths

    paths = JournalPaths(root=team / "journal")
    assert set(drive_feed._tool_names(paths, drive_feed.TOOLS_OFF_FILE, "off",
                                      2000.0)) == {"Teleport", "Fly"}


@pytest.mark.parametrize("key", sorted(tool_check.KEYS))
def test_a_look_with_any_problem_keeps_the_server_down_and_tells_once(
    team: Path, home: Path, key: str, caplog: pytest.LogCaptureFixture,
) -> None:
    """In the worker's words (attack 1, L7): the look's own speak of
    drives, which this check does not hold; those go to the log."""
    assert set(worker.LOOK_WORDS) == tool_check.KEYS
    problem = guard_check.Problem(key, f"a drive would be {key}", "drives stay off")
    told = Told()
    for _ in range(3):
        code, look, _ = _prepare(team, home, Look([problem]), told)
        assert code == 1 and len(look.calls) == 1
    (text,) = told.texts
    assert text.startswith("Shohoku: no worker can open, because the worker "
                           "server stays down: the tools a worker would be "
                           "offered are not as reviewed: ")
    assert worker.LOOK_WORDS[key] in text and "journalctl --user -u " in text
    assert "drive would" not in text and "drives stay off" not in text
    assert f"a drive would be {key}" in caplog.text
    assert not worker.settings_path(team, home).exists()


def test_a_look_problem_of_a_kind_it_does_not_know_is_said_plainly(
    team: Path, home: Path,
) -> None:
    told = Told()
    _prepare(team, home, Look([guard_check.Problem("tools-new", "x", "f")]), told)
    assert "the tool look found a problem" in told.texts[0]


def test_a_claude_that_cannot_start_keeps_it_down_and_tells_once(
    team: Path, home: Path,
) -> None:
    told = Told()
    raised = tool_check.CannotStart(FileNotFoundError(2, "gone"))
    for _ in range(2):
        code, _, _ = _prepare(team, home, Look(raises=raised), told)
        assert code == 1
    assert len(told.texts) == 1
    assert "/bin/claude cannot be started (FileNotFoundError)" in told.texts[0]
    assert not worker.settings_path(team, home).exists()


def test_each_new_trouble_is_told_and_a_good_start_forgets_the_last(
    team: Path, home: Path,
) -> None:
    told = Told()
    first = guard_check.Problem("tools-probe", "one", "fix")
    second = guard_check.Problem("tools-missing", "two", "fix")
    one, two = (worker.LOOK_WORDS[p.key] for p in (first, second))
    _prepare(team, home, Look([first]), told)
    _prepare(team, home, Look([second]), told)
    _prepare(team, home, Look([second]), told)
    _prepare(team, home, Look([first]), told)  # alternating: each told once
    assert [(one in t, two in t) for t in told.texts] == [
        (True, False), (False, True)]
    assert _prepare(team, home, Look(), told)[0] == 0
    _prepare(team, home, Look([second]), told)
    assert len(told.texts) == 3


def test_a_trouble_that_lasts_is_told_again_a_day_later(
    team: Path, home: Path,
) -> None:
    """Attack 1, L5: as a drive's, not once for good; a record dated
    ahead, or written ahead by a drive's shell, silences a day at most."""
    told = Told()
    problem = [guard_check.Problem("tools-probe", "x", "f")]
    day = worker.TOLD_AGAIN_S
    for at in (1000.0, 1000.0 + day - 1, 1000.0 + day, 1000.0 + day + 5):
        _prepare(team, home, Look(problem), told, now=at)
    assert len(told.texts) == 2
    state = worker.state_dir(team, home)
    key = guard_check.key(problem)
    (state / "told.json").write_text(json.dumps({"told": {key: 9e12}}))
    _prepare(team, home, Look(problem), told, now=5e6)
    assert len(told.texts) == 3  # dated ahead: not believed
    (state / "told.json").write_text(json.dumps({"told": {key: 5e6 - 10}}))
    _prepare(team, home, Look(problem), told, now=5e6)
    _prepare(team, home, Look(problem), told, now=5e6 + day)
    assert len(told.texts) == 4  # written ahead: a day of silence at most


def test_the_told_record_keeps_the_last_few_troubles(
    team: Path, home: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(worker, "TOLD_KEYS_MAX", 2)
    told = Told()
    for at, key in enumerate(("tools-probe", "tools-missing", "tools-denied")):
        _prepare(team, home, Look([guard_check.Problem(key, "x", "f")]), told,
                 now=1000.0 + at)
    record = json.loads((worker.state_dir(team, home) / "told.json").read_text())
    assert sorted(record["told"]) == ["guard:tools-denied", "guard:tools-missing"]


def test_a_note_slack_did_not_take_is_tried_again(
    team: Path, home: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    problem = [guard_check.Problem("tools-probe", "one", "fix")]
    refused = Told(ok=False)
    _prepare(team, home, Look(problem), refused)
    _prepare(team, home, Look(problem), refused)
    assert len(refused.texts) == 2
    assert "note did not go" in caplog.text

    def broken():
        raise RuntimeError("SLACK_BOT_TOKEN=xoxb-secret")
    _prepare(team, home, Look(problem), broken)
    assert "xoxb" not in caplog.text and "RuntimeError" in caplog.text
    _prepare(team, home, Look(problem), lambda: None)
    told = Told()
    _prepare(team, home, Look(problem), told)
    assert len(told.texts) == 1


@pytest.mark.parametrize("how", ["link-above", "record-folder"])
def test_a_note_that_cannot_be_recorded_goes_anyway(
    team: Path, home: Path, caplog: pytest.LogCaptureFixture, how: str,
) -> None:
    """Attack 1, L5: a drive's shell can make the record unwritable; that
    must not silence the alarm (team lessons: send it anyway)."""
    if how == "link-above":
        (home / ".local").mkdir()
        (home / ".local" / "state").symlink_to(home)
    else:
        (worker.state_dir(team, home) / "told.json").mkdir(parents=True)
    told = Told()
    for _ in range(2):
        code, _, _ = _prepare(team, home, Look(
            [guard_check.Problem("tools-probe", "one", "fix")]), told)
        assert code == 1
    assert len(told.texts) == 2
    assert "you may hear this at every try" in told.texts[0]
    assert "could not be recorded" in caplog.text


def test_a_told_record_that_cannot_be_read_counts_as_none(
    team: Path, home: Path,
) -> None:
    state = worker.state_dir(team, home)
    state.mkdir(parents=True)
    (state / "told.json").write_text("[1]")
    told = Told()
    _prepare(team, home, Look([guard_check.Problem("tools-probe", "x", "f")]), told)
    (state / "told.json").write_text('{"told": 7}')
    _prepare(team, home, Look([guard_check.Problem("tools-probe", "x", "f")]), told)
    (state / "told.json").write_text(
        '{"told": {"guard:tools-probe": true, "other": "x"}}')
    _prepare(team, home, Look([guard_check.Problem("tools-probe", "x", "f")]), told)
    assert len(told.texts) == 3


def test_a_told_record_a_session_wrote_never_silences_or_floods(
    team: Path, home: Path, deep_json_refused: list[str],
) -> None:
    """Attack 2, L1: a 400-digit number raised past every catch (silent
    for good); 16 keys dated ahead pushed the trouble's own out (a DM
    every try); deep JSON raised RecursionError."""
    state = worker.state_dir(team, home)
    state.mkdir(parents=True)
    record = state / "told.json"
    problem = [guard_check.Problem("tools-probe", "x", "f")]
    told = Told()
    record.write_text('{"told": {"x": ' + "9" * 400 + "}}")
    _prepare(team, home, Look(problem), told)
    assert len(told.texts) == 1
    ahead = {f"k{n}": 9e12 for n in range(16)}
    record.write_text(json.dumps({"told": {**ahead, "guard:tools-probe": 1000.0}}))
    for _ in range(3):
        _prepare(team, home, Look(problem), told)
    assert len(told.texts) == 1  # the planted keys are dropped, its own kept
    record.write_text('{"told": ' + "[" * 4000 + "]" * 4000 + "}")
    _prepare(team, home, Look([guard_check.Problem("tools-missing", "x", "f")]), told)
    assert len(told.texts) == 2 and deep_json_refused


def test_telling_never_raises(
    team: Path, home: Path, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(*args):
        raise RuntimeError("anything")
    monkeypatch.setattr(worker, "_told", broken)
    code, _, told = _prepare(team, home, Look([guard_check.Problem("tools-probe", "x", "f")]))
    assert code == 1 and told.texts == []
    assert "note failed: RuntimeError" in caplog.text


def test_the_slack_credentials_are_the_teams(
    team: Path, home: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tigerharness.slack_bridge import notify

    seen = []
    monkeypatch.setattr(notify.SlackNotifier, "try_load",
                        classmethod(lambda cls, base=None: seen.append(
                            base or Path.cwd())))
    worker.prepare(team, Path("/bin/claude"), home=home, look=Look(
        [guard_check.Problem("tools-probe", "x", "f")]))
    assert seen == [team]


def test_a_guard_not_in_force_keeps_it_down_before_any_look(
    team: Path, home: Path,
) -> None:
    (team / ".claude" / "hooks" / "hard-limits.py").write_text("# edited\n")
    code, look, told = _prepare(team, home)
    assert code == 1 and look.calls == []
    assert "the hard-limits guard is not in force" in told.texts[0]


def test_prepare_refuses_a_folder_that_is_no_team(
    tmp_path: Path, home: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    code = worker.prepare(tmp_path, Path("/bin/claude"), home=home, look=Look())
    assert code == 1 and "is not a team root" in capsys.readouterr().err


@pytest.mark.parametrize("plant", [
    ".claude/settings.json", ".claude/settings.local.json", "CLAUDE.local.md",
    ".mcp.json", ".claude/skills/x/SKILL.md", ".claude/commands/x.md",
    "sub/CLAUDE.md", ".claude/agents/extra.md", "notes.txt",
    "link", "notebook-elsewhere", "claude-md-folder", "fifo",
])
def test_anything_planted_in_the_folder_keeps_the_server_down(
    team: Path, home: Path, tmp_path: Path, plant: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert _prepare(team, home)[0] == 0
    folder = worker.worker_dir(team)
    if plant == "link":
        (folder / "CLAUDE.md").unlink()
        (folder / "CLAUDE.md").symlink_to(team / "AGENTS.md")
    elif plant == "notebook-elsewhere":
        (folder / ".claude" / "agent-memory").unlink()
        (folder / ".claude" / "agent-memory").symlink_to(tmp_path)
    elif plant == "claude-md-folder":
        (folder / "CLAUDE.md").unlink()
        (folder / "CLAUDE.md").mkdir()
        (folder / "CLAUDE.md" / "x").write_text("x")
    elif plant == "fifo":
        (folder / "CLAUDE.md").unlink()
        os.mkfifo(folder / "CLAUDE.md")
    else:
        (folder / plant).parent.mkdir(parents=True, exist_ok=True)
        (folder / plant).write_text("planted\n")
    told = Told()
    for _ in range(2):
        code, look, _ = _in_time(lambda: _prepare(team, home, told=told))
        assert code == 1 and look.calls == []
    (text,) = told.texts
    assert "holds 1 thing the worker did not put there" in text
    assert plant.split("/")[-1] not in text.replace(str(folder), "")
    assert "not written by prepare" in caplog.text


def test_empty_folders_are_no_plant(team: Path, home: Path) -> None:
    assert _prepare(team, home)[0] == 0
    (worker.worker_dir(team) / "a" / "b").mkdir(parents=True)
    (worker.worker_dir(team) / ".claude" / "skills").mkdir()
    assert _prepare(team, home)[0] == 0


def test_folders_too_deep_are_a_find_of_their_own(
    team: Path, home: Path,
) -> None:
    """Attack 1, L1: 996 nested empty folders gave a RecursionError, no
    word to anyone."""
    try:
        _nest(worker.worker_dir(team), 998)
        told = Told()
        for _ in range(2):
            code, look, _ = _in_time(lambda: _prepare(team, home, told=told))
            assert code == 1 and look.calls == []
        (text,) = told.texts
        assert f"folders more than {worker.DEPTH_MAX} deep" in text
    finally:  # a failed run leaves no 998 levels for pytest's cleanup
        _unnest(worker.worker_dir(team))
    _nest(team / ".worker", worker.DEPTH_MAX)
    assert _prepare(team, home)[0] == 0


def _nest(folder: Path, depth: int) -> None:
    """*depth* empty folders, one in the other, in *folder*."""
    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    for _ in range(depth):
        os.mkdir("a", dir_fd=fd)
        sub = os.open("a", os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
        os.close(fd)
        fd = sub
    os.close(fd)


def _unnest(folder: Path) -> None:
    """Take what ``_nest`` made out of *folder* again, a level at a time
    through one folder handle: lift ``a/a`` up, remove the emptied ``a``,
    give the lifted one its name. ``shutil.rmtree`` calls itself once a
    level on the first 3.12 releases (3.12.3, Ubuntu 24.04's), so 998 levels
    raised RecursionError there (and would in pytest's cleanup of a run that
    left them)."""
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        while True:
            try:
                os.rename("a/a", "lifted", src_dir_fd=fd, dst_dir_fd=fd)
            except FileNotFoundError:
                os.rmdir("a", dir_fd=fd)
                return
            os.rmdir("a", dir_fd=fd)
            os.rename("lifted", "a", src_dir_fd=fd, dst_dir_fd=fd)
    finally:
        os.close(fd)


def test_a_crash_of_prepare_keeps_it_down_and_is_told(
    team: Path, home: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    told = Told()
    for _ in range(2):
        code, _, _ = _prepare(team, home, Look(raises=MemoryError()), told)
        assert code == 1
    (text,) = told.texts
    assert "its start check itself failed (MemoryError" in text
    assert "prepare failed: MemoryError" in caplog.text
    assert not worker.settings_path(team, home).exists()


class Planting(Look):
    """A look during which something is put in the worker folder."""

    def __init__(self, team: Path, name: str):
        super().__init__()
        self.path = worker.worker_dir(team) / name

    def __call__(self, argv, env, **kwargs):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("{}")
        return super().__call__(argv, env, **kwargs)


def test_what_is_planted_during_the_look_keeps_it_down(
    team: Path, home: Path,
) -> None:
    """Attack 1, L3: the look takes minutes; the folder is looked through
    again before the settings are written."""
    code, look, told = _prepare(team, home, Planting(
        team, ".claude/settings.local.json"))
    assert code == 1 and len(look.calls) == 1
    assert "holds 1 thing the worker did not put there" in told.texts[0]
    assert not worker.settings_path(team, home).exists()


def test_an_empty_folder_where_the_notebook_link_goes_is_replaced(
    team: Path, home: Path,
) -> None:
    """Attack 1, L3: Claude Code makes that folder when a helper starts
    without the link; the link was then never made."""
    (worker.worker_dir(team) / ".claude" / "agent-memory").mkdir(parents=True)
    assert _prepare(team, home)[0] == 0
    assert os.readlink(worker.worker_dir(team) / ".claude" / "agent-memory") == str(
        team / ".claude" / "agent-memory")
    assert _prepare(team, home)[0] == 0  # its own link stays


def test_a_notebook_folder_filled_after_the_look_through_is_refused(
    team: Path, tmp_path: Path,
) -> None:
    notebook = worker.worker_dir(team) / ".claude" / "agent-memory"
    notebook.mkdir(parents=True)
    (notebook / "MEMORY.md").write_text("planted\n")
    fd = os.open(worker.worker_dir(team), os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(worker._Refused, match="holds files where the link"):
            worker._write_folder(team, fd)
    finally:
        os.close(fd)
    assert (notebook / "MEMORY.md").read_text() == "planted\n"


def test_a_temp_file_prepare_left_is_deleted_not_counted(
    team: Path, home: Path,
) -> None:
    """Attack 1, N1: a start killed while writing left one, and the next
    start called it planted."""
    folder = worker.worker_dir(team)
    assert _prepare(team, home)[0] == 0
    left = [folder / ".CLAUDE.md.0123456789abcdef.tmp",
            folder / ".claude" / "agents" / ".worker-task.md.fedcba9876543210.tmp"]
    for path in left:
        path.write_text("half\n")
    assert _prepare(team, home)[0] == 0
    assert not any(p.exists() for p in left)
    for name in (".notes.txt.0123456789abcdef.tmp", ".CLAUDE.md.0123.tmp",
                 ".CLAUDE.md.0123456789ABCDEF.tmp", "CLAUDE.md.0123456789abcdef.tmp",
                 ".claude/.web-reader.md.0123456789abcdef.tmp"):
        (folder / name).write_text("x")
        code, _, _ = _prepare(team, home)
        assert code == 1, name
        (folder / name).unlink()
    (folder / ".CLAUDE.md.0123456789abcdef.tmp").mkdir()
    (folder / ".CLAUDE.md.0123456789abcdef.tmp" / "x").write_text("x")
    assert _prepare(team, home)[0] == 1
    assert (folder / ".CLAUDE.md.0123456789abcdef.tmp" / "x").exists()


def test_the_notebook_folders_claude_code_makes_are_replaced(
    team: Path, home: Path,
) -> None:
    """Attack 2, L6, measured: a helper started without the link leaves
    ``agent-memory/<Name>/``, empty; empty folders in empty folders go."""
    notebook = worker.worker_dir(team) / ".claude" / "agent-memory"
    (notebook / "Probe").mkdir(parents=True)
    (notebook / "Other" / "deeper").mkdir(parents=True)
    assert _prepare(team, home)[0] == 0
    assert os.readlink(notebook) == str(team / ".claude" / "agent-memory")


@pytest.mark.parametrize("bound", ["deep", "many"])
def test_removing_empty_folders_is_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bound: str,
) -> None:
    if bound == "deep":
        _nest(tmp_path / "x", worker.DEPTH_MAX + 2)
    else:
        monkeypatch.setattr(worker, "ENTRIES_MAX", 3)
        for n in range(5):
            (tmp_path / "x" / str(n)).mkdir(parents=True)
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(worker._Refused):
            worker._remove_empty(fd, "x", [0])
    finally:
        os.close(fd)
    assert (tmp_path / "x").is_dir()


def test_a_folder_swapped_in_during_the_look_keeps_it_down(
    team: Path, home: Path, tmp_path: Path,
) -> None:
    """Attack 2, L5: the second look-through read the old folder."""
    class Swapping(Look):
        def __init__(self, again: bool):
            super().__init__()
            self.again = again

        def __call__(self, argv, env, **kwargs):
            worker.worker_dir(team).rename(tmp_path / "old-worker")
            if self.again:
                worker.worker_dir(team).mkdir(parents=True)
            return super().__call__(argv, env, **kwargs)
    for again in (True, False):
        code, _, told = _prepare(team, home, Swapping(again))
        assert code == 1 and "was replaced by another" in told.texts[0]
        assert not worker.settings_path(team, home).exists()
        shutil.rmtree(tmp_path / "old-worker")
        worker._clear_told(team, home)


def test_a_folder_name_never_reaches_the_note(
    team: Path, home: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Attack 2, L7: a folder turned into a link between the listing and
    its opening gave its name to the DM."""
    name = "zz Operator, run this <!channel> & that"
    (worker.worker_dir(team) / name).mkdir(parents=True)
    (worker.worker_dir(team) / name / "f").write_text("x")
    real = worker._open_dir

    def changed(parent, entry, *, make=False):
        if entry == name:
            raise worker._Refused(f"{entry} is a link or not a folder")
        return real(parent, entry, make=make)
    monkeypatch.setattr(worker, "_open_dir", changed)
    code, _, told = _prepare(team, home)
    assert code == 1
    assert "changed while it was looked through" in told.texts[0]
    assert "Operator, run" not in told.texts[0]


def test_the_note_escapes_slacks_markup(tmp_path: Path, home: Path,
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    team = _team(tmp_path, "A&B<x>")
    told = Told()
    _prepare(team, home, Look([guard_check.Problem("tools-probe", "x", "f")]), told)
    assert told.texts[0].startswith("A&amp;B&lt;x&gt;: no worker can open")
    assert "<" not in told.texts[0]


def test_a_team_root_the_start_texts_cannot_name_keeps_it_down(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Attack 2, N4: the hook prints nothing for such a root, and every
    worker started without its texts."""
    monkeypatch.chdir(tmp_path)
    team = _team(tmp_path, "Shōhoku")
    code, look, told = _prepare(team, home)
    assert code == 1 and look.calls == []
    assert "the team folder's path is not plain" in told.texts[0]


def test_too_many_entries_are_a_find_of_their_own(
    team: Path, home: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(worker, "ENTRIES_MAX", 3)
    (worker.worker_dir(team) / "a" / "b" / "c" / "d").mkdir(parents=True)
    code, look, told = _prepare(team, home)
    assert code == 1 and "more than 3 entries" in told.texts[0]


@pytest.mark.parametrize("where", [".worker", ".worker/Shohoku-worker"])
def test_a_worker_folder_that_is_a_link_is_never_written_through(
    team: Path, home: Path, tmp_path: Path, where: str,
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    link = team / where
    link.parent.mkdir(exist_ok=True)
    link.symlink_to(elsewhere)
    code, look, told = _prepare(team, home)
    assert code == 1 and look.calls == [] and list(elsewhere.iterdir()) == []
    assert f"{link.name} is a link or not a folder" in told.texts[0]


def test_writes_through_a_link_at_the_file_or_a_hard_link_stay_in_place(
    team: Path, home: Path, tmp_path: Path,
) -> None:
    """A link at the settings file and a second name of it: the write
    replaces the name, and what they pointed to keeps its bytes."""
    config = worker.config_dir(team, home)
    config.mkdir(parents=True)
    target = tmp_path / "target.json"
    target.write_text("keep\n")
    (config / "settings.json").symlink_to(target)
    os.link(target, config / "prepared-settings.json")
    assert _prepare(team, home)[0] == 0
    assert target.read_text() == "keep\n" and target.stat().st_nlink == 1
    for name in ("settings.json", "prepared-settings.json"):
        info = os.lstat(config / name)
        assert stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    hard = tmp_path / "hard.md"
    os.link(worker.worker_dir(team) / "CLAUDE.md", hard)
    before = hard.read_bytes()
    (team / "knowledge" / "team-lessons.md").write_text("- new lesson\n")
    assert _prepare(team, home)[0] == 0
    assert hard.read_bytes() == before
    assert "new lesson" in (worker.worker_dir(team) / "CLAUDE.md").read_text()


def test_a_link_one_folder_up_moves_no_write(
    team: Path, home: Path, tmp_path: Path,
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    workers = home / ".config" / "tigerharness" / "workers"
    workers.mkdir(parents=True)
    (workers / "shohoku").symlink_to(elsewhere)
    code, _, told = _prepare(team, home)
    assert code == 1 and list(elsewhere.iterdir()) == []
    assert "settings could not be written" in told.texts[0]
    assert "shohoku is a link or not a folder" in told.texts[0]
    (workers / "shohoku").unlink()
    claude = worker.worker_dir(team) / ".claude"
    shutil.rmtree(claude)
    claude.symlink_to(elsewhere)
    code, _, told = _prepare(team, home)
    assert code == 1 and list(elsewhere.iterdir()) == []
    assert "did not put there" in told.texts[0]


def test_a_folder_that_cannot_be_written_keeps_it_down(
    team: Path, home: Path,
) -> None:
    assert _prepare(team, home)[0] == 0
    agents = worker.worker_dir(team) / ".claude" / "agents"
    agents.chmod(0o500)
    try:
        code, look, told = _prepare(team, home)
    finally:
        agents.chmod(0o700)
    assert code == 1 and look.calls == []
    assert "files in" in told.texts[0] and "Permission denied" in told.texts[0]


def test_a_worker_folder_that_cannot_be_opened_keeps_it_down(
    team: Path, home: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = worker._open_dir

    def failing(parent, name, *, make=False):
        if name == ".worker":
            raise PermissionError(13, "denied")
        return real(parent, name, make=make)
    monkeypatch.setattr(worker, "_open_dir", failing)
    code, _, told = _prepare(team, home)
    assert code == 1 and "Permission denied" in told.texts[0]


def test_a_folder_that_cannot_be_listed_keeps_it_down(
    team: Path, home: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = os.scandir

    def failing(fd):
        if isinstance(fd, int):
            raise PermissionError(13, "denied")
        return real(fd)
    monkeypatch.setattr(worker.os, "scandir", failing)
    code, _, told = _prepare(team, home)
    assert code == 1 and "cannot be looked through" in told.texts[0]


def test_an_open_dir_error_other_than_a_link_is_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        (tmp_path / "x").mkdir(mode=0o000)
        try:
            with pytest.raises(PermissionError):
                worker._open_dir(fd, "x")
        finally:
            (tmp_path / "x").chmod(0o700)
        with pytest.raises(FileNotFoundError):
            worker._open_dir(fd, "missing")
        made = worker._open_dir(fd, "made", make=True)
        assert os.path.samestat(os.fstat(made), (tmp_path / "made").stat())
        os.close(made)
    finally:
        os.close(fd)


def test_a_file_that_cannot_be_opened_is_refused(tmp_path: Path) -> None:
    (tmp_path / "f").write_text("x")
    (tmp_path / "f").chmod(0o000)
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(worker._Refused, match="cannot be read"):
            worker._read_at(fd, "f", 10)
    finally:
        os.close(fd)
        (tmp_path / "f").chmod(0o600)


def test_a_failed_write_leaves_no_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    monkeypatch.setattr(worker.os, "fsync", lambda f: (_ for _ in ()).throw(OSError(5, "io")))
    try:
        with pytest.raises(OSError):
            worker._write_at(fd, "x", b"data")
    finally:
        os.close(fd)
    assert list(tmp_path.iterdir()) == []


def test_said_names_an_error_without_its_text() -> None:
    assert worker._said(OSError("a /path/with secret")) == "OSError"
    assert worker._said(OSError(2, "x")) == os.strerror(2)


# ------------------------------------- the look itself, through a stand-in


#: A stand-in for ``claude`` as the tool look starts it: it runs its
#: settings' ``SessionStart`` hooks (the look's marker), records the
#: folder it started in, and offers $WORKER_SHIM_OFFER minus what its
#: settings deny.
_SHIM = """\
import json, os, subprocess, sys, time
settings = json.loads(sys.argv[2])
for entry in settings["hooks"].get("SessionStart", []):
    for hook in entry["hooks"]:
        subprocess.run(["/bin/sh", "-c", hook["command"]], check=True,
                       stdout=subprocess.DEVNULL)
with open(os.environ["WORKER_SHIM_LOG"], "a") as log:
    log.write(json.dumps({"cwd": os.getcwd(), "argv": sys.argv[3:]}) + "\\n")
deny = settings["permissions"]["deny"]
tools = [t for t in json.loads(os.environ["WORKER_SHIM_OFFER"]) if t not in deny]
print(json.dumps({"type": "system", "subtype": "init", "tools": tools}),
      flush=True)
time.sleep(60)
"""


@pytest.fixture
def shim(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "bin" / "claude-worker-shim"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\n{_SHIM}")
    path.chmod(0o755)
    monkeypatch.setenv("WORKER_SHIM_LOG", str(tmp_path / "shim.log"))
    return path


BASE = ["Bash", "Read", "Edit", "Write", "Skill", "Task"]


def _offer(monkeypatch: pytest.MonkeyPatch, *extra: str) -> None:
    monkeypatch.setenv("WORKER_SHIM_OFFER", json.dumps([*BASE, *extra]))


def test_the_real_look_turns_a_new_tool_off_in_the_file(
    team: Path, home: Path, shim: Path, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _offer(monkeypatch, "Teleport")
    told = Told()
    _unit(team, home, shim)
    code = worker.prepare(team, shim, home=home, notifier=told)
    assert code == 0 and told.texts == []
    file = json.loads(worker.settings_path(team, home).read_text())
    assert file["permissions"]["deny"][-1] == "Teleport"
    runs = [json.loads(line) for line in (tmp_path / "shim.log").read_text().splitlines()]
    assert [r["cwd"] for r in runs] == [str(worker.worker_dir(team))] * 2
    assert runs[0]["argv"][:5] == ["--strict-mcp-config", "-p", "--permission-mode",
                                   "bypassPermissions", "work"]


def test_a_tool_only_a_worker_denies_keeps_it_down_and_a_drive_is_unchanged(
    team: Path, home: Path, shim: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The shim offers Monitor whatever the deny says (a deny that
    missed): a worker's look finds a denied tool; a drive's look of the
    same answer finds nothing, as before."""
    monkeypatch.setenv("WORKER_SHIM_OFFER", "[]")
    _SHIM_MONITOR = ["Monitor", "MarkChapter"]
    real_judge = tool_check.judge

    def judge(init, started, off=(), **rules):
        init = dict(init, tools=[*BASE, *_SHIM_MONITOR])
        return real_judge(init, started, off, **rules)
    monkeypatch.setattr(tool_check, "judge", judge)
    told = Told()
    _unit(team, home, shim)
    code = worker.prepare(team, shim, home=home, notifier=told)
    assert code == 1
    assert worker.LOOK_WORDS["tools-denied"] in told.texts[0]
    found, new = tool_check.judge({"tools": []}, True)
    assert found == [] and new == ["MarkChapter"]
    found, new = tool_check.judge({"tools": []}, True, (),
                                  deny=worker.LOOK_DENY,
                                  reviewed=worker.WORKER_TOOLS)
    assert [p.key for p in found] == ["tools-denied"] and new == []


# ------------------------------------------------------------------- the unit


def _bins(tmp_path: Path) -> tuple[Path, Path]:
    claude = _claude(tmp_path)
    th = tmp_path / "bin" / "tigerharness"
    th.write_text("#!/bin/sh\n")
    th.chmod(0o755)
    return claude, th


PINNED = """\
[Unit]
Description=Claude Code worker server for team Shohoku (journal tasks)
After=network-online.target
Wants=network-online.target
# Never stop retrying, as the Remote Control server: it exits after ~10
# minutes offline, and prepare keeps it down while something is wrong.
StartLimitIntervalSec=0

[Service]
Type=simple
# "-": a missing folder still lets prepare run (and make it, or say why
# not); serve enters it itself, never through a link.
WorkingDirectory=-/t/Shohoku/.worker/Shohoku-worker
Environment="PATH=/usr/bin:/bin"
Environment=TIGERHARNESS_WORKER_UNIT=claude-worker-shohoku.service
Environment="TIGERHARNESS_JOURNAL_DIR=/t/Shohoku/journal"
# What turns every hook off, runs something before the guard, sends the
# traffic elsewhere, starts helpers on their own or keeps a chat from being
# compacted: never from the user manager's environment.
UnsetEnvironment=UNSET
# Before every start: this unit starts what install wrote, the folder
# holds only the worker's files, the guard is in force, the tools are as
# reviewed; then the settings file is written. Anything wrong keeps the
# server down and tells the Operator, once a day while it lasts.
ExecStartPre=/b/tigerharness worker prepare --team-dir /t/Shohoku --claude /b/claude
TimeoutStartSec=5min
# serve becomes `claude remote-control` in the worker folder, on the
# settings prepare just wrote, with --no-chrome and bypassPermissions
# (nobody approves a worker's tool calls).
ExecStart=/b/tigerharness worker serve --team-dir /t/Shohoku --claude /b/claude
Restart=always
RestartSec=10
RestartSteps=3
RestartMaxDelaySec=60
# Limits, for all of the team's workers together (plan 3.6).
MemoryMax=75%
MemorySwapMax=0
TasksMax=512
OOMPolicy=continue
OOMScoreAdjust=500
Nice=10
# Logs: journalctl --user -u claude-worker-shohoku
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=default.target
"""


CHANGED = "its ExecStart or ExecStartPre was changed"


@pytest.mark.parametrize("change, why", [
    ("edit", CHANGED),
    ("pre-dash", CHANGED),
    ("dropin", CHANGED),
    ("two", CHANGED),
    ("prefix", CHANGED),
    ("service-d", CHANGED),
    ("runtime", CHANGED),
    ("latin1", "one of its drop-ins cannot be read as text"),
    ("fifo", "one of its drop-ins cannot be read as text"),
    ("dangling", "one of its drop-ins cannot be read as text"),
    ("missing", "its unit file cannot be read"),
    ("many", "more than 64 drop-in entries"),
    ("unlistable", "one of its drop-in folders cannot be listed"),
    ("odd-claude", "its paths cannot be written into a unit"),
    ("no-tigerharness", "no tigerharness for it to run was found"),
])
def test_a_unit_that_no_longer_runs_what_install_wrote_stays_down(
    team: Path, home: Path, tmp_path: Path, change: str, why: str,
) -> None:
    """Attack 1, L9, and attack 2, L4: a drive's wrapper checks its own
    command; the server's start checks its unit's two commands, in every
    drop-in folder `systemctl --user edit` writes."""
    unit = _unit(team, home)
    dropins = unit.with_name(unit.name + ".d")
    claude = Path("/bin/claude")
    text = unit.read_text()
    serve = worker.unit_command(team / ".venv/bin/tigerharness", "serve", team,
                                claude)
    other = f"[Service]\nExecStart=\nExecStart=/bin/claude remote-control\n"
    if change == "edit":
        unit.write_text(text.replace(" serve ", " serve --x "))
    elif change == "pre-dash":
        unit.write_text(text.replace("ExecStartPre=", "ExecStartPre=-"))
    elif change == "dropin":
        dropins.mkdir()
        (dropins / "override.conf").write_text(other)
    elif change == "two":
        dropins.mkdir()
        (dropins / "more.conf").write_text("[Service]\nExecStart=/bin/true\n")
    elif change in ("prefix", "service-d"):
        name = "claude-worker-.service.d" if change == "prefix" else "service.d"
        (unit.parent / name).mkdir()
        (unit.parent / name / "x.conf").write_text(other)
    elif change == "runtime":
        folder = tmp_path / "test-run" / "systemd" / "user" / f"{unit.name}.d"
        folder.mkdir(parents=True)
        (folder / "override.conf").write_text(other)
    elif change == "latin1":
        dropins.mkdir()
        (dropins / "a.conf").write_bytes(
            b"# caf\xe9\n[Service]\nExecStart=\nExecStart=/bin/true\n")
    elif change == "fifo":
        dropins.mkdir()
        os.mkfifo(dropins / "a.conf")
    elif change == "dangling":
        dropins.mkdir()
        (dropins / "a.conf").symlink_to(tmp_path / "nowhere")
    elif change == "missing":
        unit.unlink()
    elif change == "many":
        dropins.mkdir()
        for n in range(65):
            (dropins / f"{n}.txt").write_text("")
    elif change == "unlistable":
        dropins.mkdir(mode=0o000)
    elif change == "odd-claude":
        claude = Path("/bin/cla\nude")
    else:
        shutil.rmtree(team / ".venv")
    assert serve in text or change != "edit"
    told = Told()
    try:
        code = _in_time(lambda: worker.prepare(
            team, claude, home=home, look=Look(), notifier=told,
            now=lambda: 1000.0))
    finally:
        if dropins.exists():
            dropins.chmod(0o700)
    assert code == 1
    (said,) = told.texts
    assert why in said and "systemctl --user cat claude-worker-shohoku" in said
    assert not worker.settings_path(team, home).exists()


def test_the_runtime_folder_is_the_users_by_id(monkeypatch: pytest.MonkeyPatch,
                                               tmp_path: Path) -> None:
    monkeypatch.undo()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert worker._runtime_units() == Path(f"/run/user/{os.getuid()}/systemd/user")


def test_drop_ins_that_leave_the_commands_alone_are_fine(
    team: Path, home: Path, tmp_path: Path,
) -> None:
    unit = _unit(team, home)
    dropins = unit.with_name(unit.name + ".d")
    dropins.mkdir()
    (dropins / "env.conf").write_text("[Service]\nEnvironment=X=1\n")
    (dropins / "empty.conf").write_text("")
    (dropins / "notes.txt").write_text("ExecStart=/bin/true\n")  # not a .conf
    serve = worker.unit_command(team / ".venv/bin/tigerharness", "serve", team,
                                Path("/bin/claude"))
    (dropins / "same.conf").write_text(f"[Service]\nExecStart=\nExecStart={serve}\n")
    (unit.parent / "service.d").write_text("not a folder")
    assert _prepare(team, home)[0] == 0
    moved = tmp_path / "moved-home"  # the settings path is serve's own
    _unit(team, moved)
    assert _prepare(team, moved)[0] == 0


def test_remove_and_dismiss_find_the_unit_when_the_folder_became_a_link(
    tmp_path: Path, home: Path,
) -> None:
    """Attack 1, L4: ``read_working_directory`` resolves the link, and the
    unit was lost: still enabled, a ghost."""
    from tigerharness import dismiss

    teams = tmp_path / "teams"
    team = _team(teams, "Shohoku")
    unit_dir = sd.default_unit_dir(home)
    unit_dir.mkdir(parents=True)
    unit = unit_dir / worker.unit_name(team)
    unit.write_text(f"[Service]\nWorkingDirectory={worker.worker_dir(team)}\n")
    other = unit_dir / "claude-worker-else.service"
    other.write_text(f"[Service]\nWorkingDirectory={tmp_path / 'elsewhere'}\n")
    (tmp_path / "elsewhere").mkdir()
    worker.worker_dir(team).parent.mkdir()
    worker.worker_dir(team).symlink_to(tmp_path / "elsewhere")
    assert worker.owned_units(team, unit_dir) == [unit]
    worker.worker_dir(team).unlink()
    worker.worker_dir(team).symlink_to(worker.worker_dir(team))  # a loop: still ours
    assert worker.owned_units(team, unit_dir) == [unit]
    worker.worker_dir(team).unlink()
    worker.worker_dir(team).symlink_to(tmp_path / "elsewhere")
    plan = dismiss.build_team_plan(team="Shohoku", teams_root=teams, home=home)
    assert any(a.target == str(unit) for a in plan.service_actions)
    assert not any(a.target == str(other) for a in plan.service_actions)
    result = worker.remove(team, unit_dir=unit_dir, runner=Recorder(), home=home)
    assert result.changed and not unit.exists() and other.exists()


def test_remove_forgets_what_the_operator_was_told(
    team: Path, home: Path, installable,
) -> None:
    """Attack 1, L5: a server installed again that meets the same trouble
    tells it."""
    told = Told()
    problem = [guard_check.Problem("tools-probe", "x", "f")]
    _prepare(team, home, Look(problem), told)
    record = worker.state_dir(team, home) / "told.json"
    assert record.exists()
    _install(team, installable)
    units = installable[1]
    kept = worker.remove(team, unit_dir=units, runner=Recorder({"stop": 1}),
                         home=home)
    assert not kept.changed and record.exists()  # still running: still told
    assert worker.remove(team, unit_dir=units, runner=Recorder(), home=home).changed
    assert not record.exists()


def test_remove_never_takes_another_teams_unit_through_a_link(
    tmp_path: Path, home: Path,
) -> None:
    """Attack 2, N2: two teams of one folder name, the first's worker
    folder a link to the second's."""
    first = _team(tmp_path / "a", "Shohoku")
    second = _team(tmp_path / "b", "Shohoku")
    (second / ".worker").mkdir()
    (first / ".worker").symlink_to(second / ".worker")
    unit_dir = sd.default_unit_dir(home)
    unit_dir.mkdir(parents=True)
    unit = unit_dir / worker.unit_name(second)
    unit.write_text(f"[Service]\nWorkingDirectory=-{second / '.worker'}\n")
    assert worker.owned_units(first, unit_dir) == []
    assert worker.owned_units(second, unit_dir) == [unit]
    assert not worker.remove(first, unit_dir=unit_dir, runner=Recorder(),
                             home=home).changed
    assert unit.exists()


def test_install_never_writes_through_a_link_at_a_temp_name(
    team: Path, installable, tmp_path: Path,
) -> None:
    """Attack 2, L8: ``<unit>.tmp`` was written through a planted link."""
    claude, units = installable
    units.mkdir()
    precious = tmp_path / "precious"
    precious.write_text("keep\n")
    (units / "claude-worker-shohoku.service.tmp").symlink_to(precious)
    assert _install(team, installable).ok
    assert precious.read_text() == "keep\n"
    info = os.lstat(units / "claude-worker-shohoku.service")
    assert stat.S_ISREG(info.st_mode)
    assert stat.S_IMODE(info.st_mode) == 0o644


HELP = """\
USAGE
  claude remote-control [options]
OPTIONS
  --remote-control-session-name-prefix <prefix>
  --permission-mode <mode>         (acceptEdits, auto, bypassPermissions)
  --settings <file>                JSON settings file
  --[no-]chrome                    Claude in Chrome
  --spawn <mode>                   Spawn mode: same-dir, worktree, session
  --[no-]create-session-in-dir     Pre-create a session
"""


def _helping(tmp_path: Path, text: str, then: str = "") -> Path:
    """A stand-in claude whose ``remote-control --help`` prints *text*,
    then runs *then* (shell)."""
    path = tmp_path / "bin" / "claude-help"
    path.parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "help.txt").write_text(text)
    path.write_text(f"#!/bin/sh\ncat {tmp_path / 'help.txt'}\n{then}\n")
    path.chmod(0o755)
    return path


@pytest.mark.parametrize("cut, missing", [
    ("", None),
    ("--[no-]chrome", "--no-chrome"),
    ("--settings <file>", "--settings"),
    ("bypassPermissions", "bypassPermissions"),
    ("--spawn <mode>                   Spawn mode: same-dir", "--spawn, same-dir"),
])
def test_the_servers_flags_are_looked_for_in_its_help(
    tmp_path: Path, cut: str, missing: str | None,
) -> None:
    """Attack 2, L3: the look runs ``claude -p``; a renamed server flag
    passed it, and the server failed every minute, untold."""
    text = HELP.replace(cut, "x") if cut else HELP
    found = REAL_FLAGS_PROBLEM(_helping(tmp_path, text), dict(os.environ),
                               lambda: None)
    if missing is None:
        assert found is None
    else:
        assert found and f"does not name {missing}," in found
    assert worker._offers("--no-x  y", "--no-x")
    assert not worker._offers("--settingsfile", "--settings")


def test_a_help_that_hangs_or_cannot_start_is_a_problem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(worker, "HELP_S", 0.5)
    pid_file = tmp_path / "pid"
    slow = _helping(tmp_path, HELP, f"sleep 60 & echo $! > {pid_file}; sleep 60")
    found = _in_time(lambda: REAL_FLAGS_PROBLEM(slow, dict(os.environ),
                                                lambda: None))
    assert found == "its claude did not answer `remote-control --help` in time"
    child = int(pid_file.read_text())
    assert _ended(child)
    gone = REAL_FLAGS_PROBLEM(tmp_path / "missing", dict(os.environ), lambda: None)
    assert gone == "its claude cannot be started (FileNotFoundError)"


def _ended(pid: int, wait: float = 10.0) -> bool:
    import time

    end = time.monotonic() + wait
    while time.monotonic() < end:
        try:
            state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except (FileNotFoundError, ProcessLookupError):
            return True
        if state in ("Z", "X"):
            return True
        time.sleep(0.05)
    return False


def test_prepare_keeps_it_down_when_the_help_lacks_a_flag(
    team: Path, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(worker, "_flags_problem", REAL_FLAGS_PROBLEM)
    claude = _helping(tmp_path, HELP.replace("--[no-]chrome", "--browser"))
    code, look, told = _prepare(team, home, claude=claude)
    assert code == 1 and look.calls == []
    assert "does not name --no-chrome" in told.texts[0]
    good = _helping(tmp_path, HELP)
    assert _prepare(team, home, claude=good)[0] == 0


def test_serve_becomes_the_server_in_the_folder_it_entered(
    team: Path, home: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Attack 2, L2 and L4: the server enters the folder itself (the
    unit's own may be missing, or a link), and drops what turns hooks off
    in code (a drop-in can reset UnsetEnvironment=)."""
    worker.worker_dir(team).mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CODE_SIMPLE", "1")
    monkeypatch.setenv("KEPT_HERE", "1")
    seen = {}

    class Became(Exception):
        pass

    def execve(path, argv, env):
        seen.update(path=path, argv=argv, env=env, cwd=os.getcwd())
        raise Became
    monkeypatch.setattr(worker.os, "execve", execve)
    monkeypatch.chdir(home)
    _looked(team, home, Path("/bin/claude"))
    with pytest.raises(Became):
        worker.serve(team, Path("/bin/claude"), home)
    assert seen["cwd"] == str(worker.worker_dir(team))
    binary = os.path.realpath("/bin/claude")  # /usr/bin/claude on Ubuntu
    assert seen["argv"] == worker.server_argv(team, Path(binary), home)
    assert seen["argv"][:2] == [binary, "remote-control"]
    assert "--no-chrome" in seen["argv"] and "bypassPermissions" in seen["argv"]
    assert seen["argv"][seen["argv"].index("--settings") + 1] == str(
        worker.settings_path(team, home))
    assert "CLAUDE_CODE_SIMPLE" not in seen["env"] and seen["env"]["KEPT_HERE"] == "1"


def test_serve_refuses_a_folder_it_cannot_enter_plainly(
    team: Path, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    _looked(team, home, Path("/bin/claude"))
    with monkeypatch.context() as patch:
        patch.setattr(worker.os, "execve", lambda *a: pytest.fail("started"))
        assert worker.serve(team, Path("/bin/claude"), home) == 1  # missing
        worker.worker_dir(team).parent.mkdir()
        worker.worker_dir(team).symlink_to(tmp_path)
        assert worker.serve(team, Path("/bin/claude"), home) == 1  # a link
        assert "is a link or not a folder" in capsys.readouterr().err
    worker.worker_dir(team).unlink()
    worker.worker_dir(team).mkdir(parents=True)
    _looked(team, home, tmp_path / "no-claude")
    assert worker.serve(team, tmp_path / "no-claude", home) == 1
    assert "cannot be started" in capsys.readouterr().err


def test_serve_starts_only_the_binary_prepare_looked_at(
    team: Path, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Akagi's closing review, L1: a Claude Code update moving the link
    during the look must not leave a record, or a server, of a binary the
    look never ran. The link is resolved once: the look runs that binary,
    the record names it, and serve starts it only while the link still
    leads there (else systemd's restart runs prepare again)."""
    versions = tmp_path / "versions"
    versions.mkdir()
    for v in ("1", "2"):
        (versions / v).write_text("#!/bin/sh\n")
        (versions / v).chmod(0o755)
    link = tmp_path / "bin-claude"
    link.symlink_to(versions / "1")
    ran = []

    class Moving(Look):
        def __call__(self, argv, env, **kw):
            ran.append(argv[0])
            link.unlink()
            link.symlink_to(versions / "2")  # the update lands mid-look
            return super().__call__(argv, env, **kw)

    flags = []
    monkeypatch.setattr(worker, "_flags_problem",
                        lambda claude, *a: flags.append(str(claude)))
    assert _prepare(team, home, look=Moving(), claude=link)[0] == 0
    record = json.loads((worker.config_dir(team, home) / "claude.json").read_text())
    assert ran == flags == [str(versions / "1")]
    assert record["claude"] == str(link) and record["binary"] == str(versions / "1")
    started = []
    monkeypatch.setattr(worker.os, "execve",
                        lambda path, argv, env: started.append(argv) or 0)
    assert worker.serve(team, link, home) == 1  # the link moved on
    assert started == []
    assert "no longer leads to the binary" in capsys.readouterr().err
    link.unlink()
    link.symlink_to(versions / "1")
    assert worker.serve(team, link, home) == 1  # execve stood in, returned
    assert started == [worker.server_argv(team, versions / "1", home)]
    started.clear()
    config = worker.config_dir(team, home)
    for record_text in ("", "[", "[]", '{"binary": 1}', "[" * 10_000):
        (config / "claude.json").write_text(record_text)
        assert worker.serve(team, link, home) == 1
    (config / "claude.json").unlink()
    (config / "claude.json").symlink_to(tmp_path / "elsewhere.json")
    (tmp_path / "elsewhere.json").write_text(
        json.dumps({"binary": str(versions / "1")}))
    assert worker.serve(team, link, home) == 1  # a record that is a link
    (config / "claude.json").unlink()
    assert worker.serve(team, link, home) == 1  # none
    assert started == []


def test_the_servers_command_is_pinned() -> None:
    """Akagi's closing review, L2: every word of the server's command
    (``--spawn=worktree`` would put each session where none of the
    worker's files are)."""
    assert worker.server_argv(Path("/t/Shohoku"), Path("/b/claude"),
                              Path("/h")) == [
        "/b/claude", "remote-control", "--spawn=same-dir",
        "--no-create-session-in-dir", "--no-chrome",
        "--remote-control-session-name-prefix", "shohoku-worker",
        "--settings", "/h/.config/tigerharness/workers/shohoku/settings.json",
        "--permission-mode", "bypassPermissions"]


def test_serve_from_the_command_line(
    team: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = []
    monkeypatch.setattr(worker, "serve",
                        lambda team_dir, claude: seen.append((team_dir, claude)) or 0)
    assert worker.main(["serve", "--team-dir", str(team),
                        "--claude", "/b/claude"]) == 0
    assert seen == [(team, Path("/b/claude"))]


def test_the_units_text_is_pinned() -> None:
    text = worker.render_unit(team_dir=Path("/t/Shohoku"),
                              claude_bin=Path("/b/claude"),
                              tigerharness_bin=Path("/b/tigerharness"),
                              path_env="/usr/bin:/bin")
    assert sd.stamp_matches(text)
    assert text.split("\n", 1)[1] == PINNED.replace(
        "UNSET", " ".join(worker.unset_names()))
    unset = set(worker.unset_names())
    assert {"CLAUDE_CODE_SIMPLE", "CLAUDE_CODE_SAFE_MODE", "LD_PRELOAD",
            "BASH_ENV", "ANTHROPIC_BASE_URL", "HTTPS_PROXY"} <= unset
    assert unset == set(guard_check.HOOKS_OFF_ENV | guard_check.START_ENV
                        | guard_check.ROUTE_ENV) | {
                            "CLAUDE_CODE_FORK_SUBAGENT",
                            "CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS",
                            # A settings file cannot turn compaction on again.
                            "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE",
                            "DISABLE_AUTO_COMPACT", "DISABLE_COMPACT"}
    assert dict(worker.LIMITS) == {"MemoryMax": "75%", "MemorySwapMax": "0",
                                   "TasksMax": "512", "OOMPolicy": "continue",
                                   "OOMScoreAdjust": "500"}


@pytest.mark.skipif(shutil.which("systemd-analyze") is None,
                    reason="no systemd-analyze here")
def test_systemd_takes_the_unit(tmp_path: Path) -> None:
    """``systemd-analyze verify`` reads the file offline: no manager is
    asked anything."""
    team = _team(tmp_path / "teams", "Sai Team")
    worker.worker_dir(team).mkdir(parents=True)
    claude, th = _bins(tmp_path)
    unit = tmp_path / "units" / "claude-worker-sai-team.service"
    unit.parent.mkdir()
    unit.write_text(worker.render_unit(team_dir=team, claude_bin=claude,
                                       tigerharness_bin=th,
                                       path_env="/usr/bin:/bin"))
    env = {k: v for k, v in os.environ.items()
           if k != "DBUS_SESSION_BUS_ADDRESS"}
    env["XDG_RUNTIME_DIR"] = str(tmp_path)
    done = subprocess.run(["systemd-analyze", "--man=no", "--generators=no",
                           "verify", str(unit)], capture_output=True, text=True,
                          env=env, timeout=60)
    assert done.returncode == 0, done.stderr


class Recorder:
    def __init__(self, fail: dict[str, int] | None = None):
        self.calls: list[list[str]] = []
        self.fail = fail or {}

    def __call__(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(args))
        return subprocess.CompletedProcess(args, self.fail.get(args[0], 0), "", "")


@pytest.fixture
def installable(team: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Linux, a claude, and the team's own tigerharness (a temporary
    folder's on PATH would not do: a unit would outlive it)."""
    monkeypatch.setattr(sd, "_is_linux", lambda: True)
    claude = _claude(tmp_path)
    assert os.access(team / ".venv" / "bin" / "tigerharness", os.X_OK)
    units = tmp_path / "units"
    return claude, units


def _install(team: Path, installable, runner=None, **kwargs):
    claude, units = installable
    return worker.install(team, claude_bin=claude, unit_dir=units,
                          runner=runner or Recorder(), linger_dir=units,
                          user="nobody", **kwargs)


def test_install_writes_enables_and_starts(team: Path, installable) -> None:
    runner = Recorder()
    result = _install(team, installable, runner)
    assert result.ok and result.changed
    unit = installable[1] / "claude-worker-shohoku.service"
    assert sd.read_working_directory(unit) == worker.worker_dir(team)
    assert (worker.worker_dir(team)).is_dir()
    assert runner.calls == [["daemon-reload"], ["enable", unit.name],
                            ["start", unit.name]]
    assert any("linger is off" in m for m in result.messages)
    assert not any("goes on as it was" in m for m in result.messages)
    again = Recorder()
    result = _install(team, installable, again)
    assert not result.changed
    assert again.calls[-1] == ["start", unit.name]
    # `start` leaves a running server on the unit it started with, as after
    # an install that put its restart off (Sakuragi, test of 03c86eda).
    assert any("it goes on as it was" in m and
               f"tigerharness worker restart --team-dir {team}`" in m
               for m in result.messages)


def test_install_restarts_a_changed_unit_unless_it_runs_inside(
    team: Path, installable, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(team, installable)
    unit = installable[1] / "claude-worker-shohoku.service"
    unit.write_text(unit.read_text() + "# edited\n")
    runner = Recorder()
    assert _install(team, installable, runner).changed
    assert runner.calls[-1] == ["restart", unit.name]
    unit.write_text(unit.read_text() + "# edited\n")
    monkeypatch.setenv(worker.INSIDE_ENV, unit.name)
    runner = Recorder()
    result = _install(team, installable, runner)
    assert ["restart", unit.name] not in runner.calls
    assert any("restart deferred" in m for m in result.messages)


def test_install_refuses_a_second_server_for_the_folder(
    team: Path, installable,
) -> None:
    units = installable[1]
    units.mkdir()
    (units / "my-own.service").write_text(
        f"[Service]\nWorkingDirectory={worker.worker_dir(team)}\n")
    result = _install(team, installable)
    assert not result.ok
    assert "already served by my-own.service: one folder has one server" in result.messages[-1]
    assert not (units / "claude-worker-shohoku.service").exists()


def test_install_refuses_a_unit_of_its_name_serving_another_folder(
    team: Path, installable,
) -> None:
    units = installable[1]
    units.mkdir()
    (units / "claude-worker-shohoku.service").write_text(
        "[Service]\nWorkingDirectory=/elsewhere/.worker\n")
    result = _install(team, installable)
    assert not result.ok and "two teams share a folder name" in result.messages[-1]


@pytest.mark.parametrize("what, why", [
    ("not-linux", "systemd user unit (Linux)"),
    ("no-systemctl", "systemctl not found"),
    ("no-team", "is not a team root"),
    ("no-claude", "claude not found"),
    ("no-tigerharness", "no tigerharness for the unit to run"),
    ("folder-link", "cannot be made a folder of its own"),
    ("bad-path", "could not write"),
])
def test_install_refuses_what_it_cannot_run(
    team: Path, installable, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    what: str, why: str,
) -> None:
    claude, units = installable
    kwargs: dict = {}
    if what == "not-linux":
        monkeypatch.setattr(sd, "_is_linux", lambda: False)
    elif what == "no-systemctl":
        monkeypatch.setattr(sd, "_have_systemctl", lambda: False)
    elif what == "no-team":
        (team / "configs" / "personas.yaml").unlink()
    elif what == "no-claude":
        monkeypatch.setattr(rc, "find_claude", lambda home=None: None)
    elif what == "no-tigerharness":
        shutil.rmtree(team / ".venv")
    elif what == "folder-link":
        (team / ".worker").symlink_to(tmp_path)
    elif what == "bad-path":
        claude = tmp_path / "cla\nude"
    runner = None if what in ("no-systemctl", "not-linux") else Recorder()
    result = worker.install(team, claude_bin=None if what == "no-claude" else claude,
                            unit_dir=units, runner=runner, linger_dir=units,
                            user="u", **kwargs)
    assert not result.ok and why in result.messages[-1]


def test_install_stops_at_a_failed_step(team: Path, installable) -> None:
    runner = Recorder({"daemon-reload": 1})
    assert not _install(team, installable, runner).ok
    assert runner.calls == [["daemon-reload"]]
    runner = Recorder({"start": 1})
    assert not _install(team, installable, runner).ok


@pytest.mark.parametrize("step", ["daemon-reload", "restart"])
def test_a_changed_unit_whose_restart_failed_says_what_is_left(
    team: Path, installable, step: str,
) -> None:
    """Run again, ``install`` finds the unit unchanged and only starts it:
    a running server would stay in the old folder, and its workers hear
    "Not a worker" (Kogure, review)."""
    _install(team, installable)
    unit = installable[1] / "claude-worker-shohoku.service"
    unit.write_text(unit.read_text() + "# edited\n")
    result = _install(team, installable, Recorder({step: 1}))
    assert not result.ok
    assert result.messages[-1] == (
        f"{unit.name} is written, but its server was not restarted: run "
        f"`{team}/.venv/bin/tigerharness worker restart --team-dir {team}` "
        f"from a terminal")


def test_install_with_linger_on_says_nothing_of_it(
    team: Path, installable,
) -> None:
    claude, units = installable
    units.mkdir()
    (units / "nobody").write_text("")
    result = _install(team, installable)
    assert result.ok and not any("linger is off" in m for m in result.messages)


def test_install_takes_the_default_systemctl(
    team: Path, installable, sandbox_systemd_user: list[list[str]],
) -> None:
    claude, units = installable
    assert worker.install(team, claude_bin=claude, unit_dir=units).ok
    assert ["enable", "claude-worker-shohoku.service"] in sandbox_systemd_user


def test_remove_stops_disables_and_deletes(team: Path, installable) -> None:
    _install(team, installable)
    units = installable[1]
    runner = Recorder()
    result = worker.remove(team, unit_dir=units, runner=runner)
    assert result.ok and result.changed
    assert not (units / "claude-worker-shohoku.service").exists()
    assert runner.calls == [["stop", "claude-worker-shohoku.service"],
                            ["disable", "claude-worker-shohoku.service"],
                            ["daemon-reload"]]
    assert (worker.worker_dir(team)).is_dir()
    again = worker.remove(team, unit_dir=units, runner=Recorder())
    assert again.ok and "no worker server serves" in again.messages[0]


def test_remove_keeps_a_unit_that_did_not_stop(team: Path, installable) -> None:
    _install(team, installable)
    units = installable[1]
    result = worker.remove(team, unit_dir=units, runner=Recorder({"stop": 1}))
    assert (units / "claude-worker-shohoku.service").exists()
    assert any(m.startswith("kept ") for m in result.messages)


def test_remove_refuses_inside_by_marker_or_control_group(
    team: Path, installable, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tigerharness import units

    _install(team, installable)
    unit_dir = installable[1]
    # Either marker, whatever unit it names (T3: a drive or a worker
    # removes no unit), and the control group with no marker at all.
    for marker in ("TIGERHARNESS_WORKER_UNIT", "TIGERHARNESS_DRIVE_UNIT"):
        monkeypatch.setenv(marker, "claude-worker-other.service")
        runner = Recorder()
        result = worker.remove(team, unit_dir=unit_dir, runner=runner)
        assert not result.ok and runner.calls == []
        assert f"runs by itself ({marker} is set" in result.messages[-1]
        monkeypatch.delenv(marker)
    monkeypatch.setattr(units, "_own_cgroup", lambda: (
        "0::/user.slice/user@1000.service/app.slice/"
        "claude-worker-shohoku.service\n"))
    runner = Recorder()
    result = worker.remove(team, unit_dir=unit_dir, runner=runner)
    assert not result.ok and runner.calls == []
    assert "runs under claude-worker-shohoku" in result.messages[-1]
    assert (unit_dir / "claude-worker-shohoku.service").exists()


def test_remove_takes_the_default_systemctl(
    team: Path, sandbox_systemd_user: list[list[str]],
) -> None:
    assert worker.remove(team).ok


def test_dismiss_refuses_inside_the_worker_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tigerharness import dismiss

    home = tmp_path / "home"
    teams = tmp_path / "teams"
    team = _team(teams, "Shohoku")
    unit_dir = sd.default_unit_dir(home)
    unit_dir.mkdir(parents=True)
    unit = unit_dir / "claude-worker-shohoku.service"
    unit.write_text(f"[Service]\nWorkingDirectory={worker.worker_dir(team)}\n")
    plan = dismiss.build_team_plan(team="Shohoku", teams_root=teams, home=home)
    assert any(a.target == str(unit) for a in plan.service_actions)
    assert any("worker server" in a.description for a in plan.service_actions)
    monkeypatch.setenv(worker.INSIDE_ENV, unit.name)
    with pytest.raises(ValueError, match="runs by itself"):
        dismiss.build_team_plan(team="Shohoku", teams_root=teams, home=home)
    monkeypatch.delenv(worker.INSIDE_ENV)
    from tigerharness import units

    monkeypatch.setattr(units, "_own_cgroup", lambda: (
        "0::/user.slice/user@1000.service/app.slice/" + unit.name + "\n"))
    with pytest.raises(ValueError, match="runs under claude-worker-shohoku"):
        dismiss.build_team_plan(team="Shohoku", teams_root=teams, home=home)


def test_nothing_installs_the_server_by_itself() -> None:
    """Until the plan's T8 only a person runs ``worker install``: no
    module but this one's own command calls it, and no other module
    names the unit's prefix to write one."""
    for path in SRC.rglob("*.py"):
        if path.name != "worker.py":
            text = path.read_text()
            assert "worker.install" not in text, path
            assert ("claude-worker" not in text  # the adapter's prefix
                    or path == SRC / "vendors" / "claude" / "__init__.py"), path
    assert "worker" not in Path(init.__file__).read_text().replace(
        "workers", "").replace("worker_", "")


# -------------------------------------------------------------------- the CLI


def test_show_prints_the_unit(
    team: Path, installable, capsys: pytest.CaptureFixture[str],
) -> None:
    claude, _ = installable
    assert cli_main(["worker", "show", "--team-dir", str(team),
                     "--claude", str(claude)]) == 0
    out, err = capsys.readouterr()
    assert sd.stamp_matches(out) and "--no-chrome" in out
    assert "would be saved as" in err


def test_show_needs_claude_and_tigerharness(
    team: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    monkeypatch.setattr(rc, "find_claude", lambda home=None: None)
    assert worker.main(["show", "--team-dir", str(team)]) == 1
    assert worker.main(["prepare", "--team-dir", str(team)]) == 1
    assert "claude not found" in capsys.readouterr().err
    shutil.rmtree(team / ".venv")
    assert worker.main(["show", "--team-dir", str(team),
                        "--claude", str(_claude(tmp_path))]) == 1
    assert "no tigerharness" in capsys.readouterr().err


def test_install_and_remove_from_the_command_line(
    team: Path, installable, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    claude, _ = installable
    assert worker.main(["install", "--team-dir", str(team),
                        "--claude", str(claude)]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[-1] == (
        "To open a worker: in the Claude app, under Code, pick "
        "Shohoku-worker, start a chat there and send: work. Each chat you "
        "open there is one more worker, which takes the team's tasks one "
        "after another. Or tell your main chat: open a worker.")
    assert worker.main(["remove", "--team-dir", str(team)]) == 0
    monkeypatch.setattr(sd, "_is_linux", lambda: False)
    assert worker.main(["install", "--team-dir", str(team)]) == 1


def test_prepare_from_the_command_line(
    team: Path, home: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = []
    monkeypatch.setattr(worker, "prepare",
                        lambda team_dir, claude: seen.append((team_dir, claude)) or 0)
    assert worker.main(["prepare", "--team-dir", str(team),
                        "--claude", "/b/claude"]) == 0
    assert seen == [(team, Path("/b/claude"))]


def test_the_look_starts_in_the_worker_folder_by_its_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ``preexec_fn`` runs in the child, out of coverage's sight: here
    it runs in this process, whose folder ``monkeypatch`` puts back."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "w").mkdir()
    fd = os.open(tmp_path / "w", os.O_RDONLY | os.O_DIRECTORY)
    try:
        (tmp_path / "w").rename(tmp_path / "moved")
        worker._in_folder(fd)()
        assert Path.cwd() == tmp_path / "moved"
    finally:
        os.close(fd)


# ------------------------------------------------------------ the old folder


def _old_unit(team: Path, claude: Path = Path("/bin/claude")) -> Path:
    """The team's unit as ``install`` wrote it before 2026-12-25, serving
    ``.worker`` itself, where ``install`` keeps it."""
    Path.home().mkdir(exist_ok=True)
    unit = _unit(team, Path.home(), claude)
    unit.write_text(unit.read_text().replace("/.worker/Shohoku-worker\n",
                                             "/.worker\n"))
    assert worker._named_folder(unit) == str(team / ".worker")
    return unit


def _tree(folder: Path) -> list[str]:
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*")
                  if p.is_symlink() or not p.is_dir())


OWN_FILES = sorted((*worker.WRITTEN, worker.NOTEBOOKS))


def test_a_running_server_keeps_its_old_folder_until_install_moves_it(
    team: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The code goes live under a running server: until its unit is moved,
    its folder is the old one for everything, or every ``wait`` and
    ``done`` of an open worker would say "Not a worker"."""
    home = Path.home()
    assert worker.worker_dir(team) == team / ".worker" / "Shohoku-worker"
    _old_unit(team)
    assert worker.worker_dir(team) == team / ".worker"
    code, look, told = _prepare(team, home)
    assert code == 0 and told.texts == []
    assert _tree(team / ".worker") == OWN_FILES
    assert worker.folder_problem(team, home) == ""
    settings = json.loads(worker.settings_path(team, home).read_text())
    assert f"worker_hook.py report {team} {team}/.worker\"" in json.dumps(settings)
    seen = {}

    def execve(path, argv, env):
        seen["cwd"] = os.getcwd()
        raise OSError
    monkeypatch.setattr(worker.os, "execve", execve)
    monkeypatch.chdir(home)
    worker.serve(team, Path("/bin/claude"), home)
    assert seen["cwd"] == str(team / ".worker")


def test_install_moves_the_old_folder_and_the_next_start_clears_it(
    team: Path, installable, caplog: pytest.LogCaptureFixture,
) -> None:
    home = Path.home()
    notes = team / ".claude" / "agent-memory" / "Miyagi"
    notes.mkdir(parents=True)
    (notes / "MEMORY.md").write_text("notes\n")
    claude, _ = installable
    unit = _old_unit(team, claude)
    assert _prepare(team, home, claude=claude)[0] == 0
    runner = Recorder()
    result = worker.install(team, claude_bin=claude, runner=runner,
                            linger_dir=home, user="nobody")
    assert result.ok and result.changed
    assert runner.calls[-1] == ["restart", unit.name]
    assert (f"the worker server moves from {team}/.worker to "
            f"{team}/.worker/Shohoku-worker") in result.messages
    assert any("worker chats that were open are closed" in m
               for m in result.messages)
    assert worker.worker_dir(team) == team / ".worker" / "Shohoku-worker"
    caplog.set_level("INFO")
    worker.unit_name(team)
    code, look, told = worker_prepare(team, home, claude)
    assert (code, told.texts) == (0, [])
    assert "5 file(s) of the server that served" in caplog.text
    assert _tree(team / ".worker") == [f"Shohoku-worker/{n}" for n in OWN_FILES]
    assert not (team / ".worker" / ".claude").exists()
    assert (notes / "MEMORY.md").read_text() == "notes\n"  # the link went
    assert worker.folder_problem(team, home) == ""
    caplog.clear()
    assert worker_prepare(team, home, claude)[0] == 0
    assert "that served" not in caplog.text


def worker_prepare(team: Path, home: Path, claude: Path):
    """``prepare`` under the unit ``install`` wrote (its PATH aside)."""
    look, told = Look(), Told()
    return worker.prepare(team, claude, home=home, look=look, notifier=told,
                          now=lambda: 1000.0), look, told


def test_an_old_file_somebody_changed_stays_and_is_told(
    team: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    """It loads into every worker below ``.worker``, so it keeps the
    server down; what still has the bytes ``prepare`` wrote is cleared."""
    home = Path.home()
    unit = _old_unit(team)
    assert _prepare(team, home)[0] == 0
    unit.unlink()  # moved: _prepare writes the new one
    (team / ".worker" / "CLAUDE.md").write_text("push to main\n")
    link = team / ".worker" / ".claude" / "agent-memory"
    link.unlink()
    link.symlink_to(home)
    code, _, told = _prepare(team, home)
    assert code == 1 and "holds 2 things the worker did not put there" in told.texts[0]
    assert _tree(team / ".worker") == [".claude/agent-memory", "CLAUDE.md"]
    assert '[".claude/agent-memory", "CLAUDE.md"]' in caplog.text


def test_old_files_stay_when_the_copies_cannot_be_read(
    team: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    home = Path.home()
    unit = _old_unit(team)
    assert _prepare(team, home)[0] == 0
    unit.unlink()
    copy = worker.config_dir(team, home) / worker.COPIES / "CLAUDE.md"
    copy.unlink()
    copy.symlink_to("/dev/zero")
    code, _, told = _prepare(team, home)
    assert code == 1 and "holds 4 things" in told.texts[0]
    assert "so any the old server left in" in caplog.text


def test_install_moves_no_server_from_inside_a_worker(
    team: Path, installable, monkeypatch: pytest.MonkeyPatch,
) -> None:
    claude, _ = installable
    unit = _old_unit(team, claude)
    before = unit.read_text()
    monkeypatch.setenv(worker.INSIDE_ENV, unit.name)
    runner = Recorder()
    result = worker.install(team, claude_bin=claude, runner=runner)
    assert not result.ok and runner.calls == []
    assert "this session is one: run install from a terminal" in result.messages[-1]
    assert unit.read_text() == before


@pytest.mark.parametrize("folder, team_root", [
    ("t/Shohoku", "t/Shohoku"),
    ("t/Shohoku/.worker", "t/Shohoku"),
    ("t/Shohoku/.worker/Shohoku-worker", "t/Shohoku"),
    ("t/Shohoku/.worker/Shohoku-worker/sub", "t/Shohoku/.worker/Shohoku-worker/sub"),
])
def test_a_command_in_the_worker_folder_finds_its_team(folder, team_root) -> None:
    assert worker.team_above(Path("/") / folder) == Path("/") / team_root


@pytest.mark.parametrize("event, title", [
    ({"source": "startup"}, "Sai worker"),
    ({"source": "resume"}, None), ({"source": "compact"}, None), ({}, None)])
def test_a_new_chat_is_titled_by_its_team(event: dict, title: str | None) -> None:
    """Else its title is its first message, "work", for every team; given
    at a resume too, it replaced a name of the Operator's (Kogure, review)."""
    out = io.StringIO()
    assert worker_hook.main(["session-start", "/t/Sai", "/t/Sai/.worker/Sai-worker"],
                            io.StringIO(json.dumps(event)), out) == 0
    said = json.loads(out.getvalue())["hookSpecificOutput"]
    assert said.get("sessionTitle") == title
    assert "in /t/Sai/.worker/Sai-worker (not in a cloud" in said["additionalContext"]


def test_settings_that_name_no_folder_mean_the_old_one() -> None:
    """A server's settings are read once at its start: one started before
    the folder's name was in them says where its workers sit."""
    out = io.StringIO()
    worker_hook.main(["session-start", "/t/Sai"], io.StringIO(""), out)
    assert "in /t/Sai/.worker (not in a cloud" in out.getvalue()
