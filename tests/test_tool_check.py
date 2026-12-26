"""The tool check: what a guarded drive is offered, looked at before it
starts (:mod:`tigerharness.tool_check`).

The probe runs a stand-in for ``claude`` (:func:`_fake`), told what to do
by a plan in its environment: which lines to print, whether its
``--settings`` "took effect" (it runs the ``SessionStart`` hooks), what
to start, how long to wait. Nothing here starts a real ``claude``.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.conftest import SHIM_TOOLS, claude_shim, guard_team
from tigerharness import drive_slots as ds
from tigerharness import drive_timer as dt
from tigerharness import guard_check as gc
from tigerharness import remote_control as rc
from tigerharness import tool_check as tc

FAKE = r"""
import json, os, subprocess, sys, time
plan = json.loads(os.environ["FAKE_PLAN"])
deny = json.loads(sys.argv[2]).get("permissions", {}).get("deny", []) \
    if sys.argv[1:2] == ["--settings"] else []
if "turned_off" in plan:  # what a command that turns tools off meets
    from tigerharness import guard_check as gc
    if [d for d in deny if d not in (*gc.DRIVE_DENY, *gc.WEB_DENY)]:
        plan.update(plan["turned_off"])
mine = []
if plan.get("record"):  # Claude Code's session record, and its key
    sessions = os.path.join(os.environ["HOME"], ".claude", "sessions")
    os.makedirs(sessions, exist_ok=True)
    mine = [os.path.join(sessions, f"{os.getpid()}.json"),
            os.path.join(sessions, f"{os.getpid()}.{'ab' * 32}.key")]
    for path in mine:
        with open(path, "w") as fh:
            fh.write("{}")
if plan.get("term"):
    import signal
    def term(signo, frame):
        time.sleep(plan.get("term_after", 0))  # a slow SessionEnd hook
        with open(plan["term"], "w") as fh:
            fh.write("TERM")
        for path in mine:  # as Claude Code does when it ends
            os.unlink(path)
        sys.exit(143)
    signal.signal(signal.SIGTERM, term)
if plan.get("ignore_term"):
    import signal
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
if plan.get("log"):
    with open(plan["log"], "a") as fh:
        fh.write(json.dumps({
            "pid": os.getpid(), "pgid": os.getpgid(0), "argv": sys.argv[1:],
            "env": sorted(os.environ), "stdin": os.readlink("/proc/self/fd/0"),
        }) + "\n")
if plan.get("child"):
    kid = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    with open(plan["child"], "w") as fh:
        fh.write(str(kid.pid))
if plan.get("hooks", True):
    settings = json.loads(sys.argv[2])
    for entry in settings["hooks"].get("SessionStart", []):
        for hook in entry["hooks"]:
            subprocess.run(["/bin/sh", "-c", hook["command"]], check=True)
sys.stderr.write(plan.get("err", ""))
sys.stderr.flush()
out = sys.stdout.buffer
for chunk in plan.get("before", []) * plan.get("times", 1):
    out.write(chunk.encode())
    out.flush()
    time.sleep(plan.get("gap", 0))
if "init" in plan:
    init = dict(plan["init"])
    works = plan.get("deny_works")  # True, or the names it works for
    if works and isinstance(init.get("tools"), list):
        init["tools"] = [t for t in init["tools"] if t not in deny
                         or (works is not True and t not in works)]
    out.write((json.dumps(init) + "\n").encode())
    out.flush()
time.sleep(plan.get("then", 60))
sys.exit(plan.get("exit", 0))
"""
INIT = {"type": "system", "subtype": "init", "tools": SHIM_TOOLS}


def _fake(folder: Path) -> str:
    path = folder / "fake-claude"
    path.write_text(f"#!{sys.executable}\n{FAKE}")
    path.chmod(0o755)
    return str(path)


def _argv(program: str, *rest: str) -> list[str]:
    return gc.guarded_argv([program, "-p", "work task t1", "--output-format",
                            "json", *rest])


@pytest.fixture(autouse=True)
def _no_real_claude_folder(tmp_path: Path) -> Iterator[None]:
    """A look's clean-up falls back to this process's home when the
    drive's environment names none: make that a throwaway folder, so no
    test reaches the Operator's ``~/.claude``. Its own patch, so a test's
    ``monkeypatch.undo()`` keeps it."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("HOME", str(tmp_path / "test-home"))
        patch.delenv("CLAUDE_CONFIG_DIR", raising=False)
        yield


def _env(**plan: object) -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", ""), "FAKE_PLAN": json.dumps(plan)}


def _found(*args: object, **kw: object) -> list[gc.Problem]:
    """What :func:`tc.check` finds (its verdict's problems)."""
    return tc.check(*args, **kw).problems  # type: ignore[arg-type]


def _runs(log: Path) -> list[dict]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text().splitlines()]


def _gone(pid: int, wait: float = 10.0) -> bool:
    """Whether *pid* has ended (gone, or a zombie nobody reaped yet)."""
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


@pytest.fixture
def made(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """The marker folders the check makes."""
    folders: list[Path] = []
    real = tempfile.mkdtemp

    def mkdtemp(*args: object, **kw: object) -> str:
        folder = real(*args, **kw)  # type: ignore[arg-type]
        folders.append(Path(folder))
        return folder
    monkeypatch.setattr(tc.tempfile, "mkdtemp", mkdtemp)
    return folders


# ---------------------------------------------------------------- the look


def test_the_reviewed_tools_pass_and_the_probe_is_the_drives_command(
    tmp_path: Path, made: list[Path],
) -> None:
    log = tmp_path / "runs"
    argv = _argv(_fake(tmp_path))
    assert _found(argv, _env(init=INIT, log=str(log))) == []
    [run] = _runs(log)
    words = run["argv"]
    assert words[:1] == ["--settings"] and words[2:] == [
        *argv[3:], *tc.PROBE_FLAGS]
    settings, drive = json.loads(words[1]), json.loads(argv[2])
    marker = made[0] / "started"
    added = {"SessionStart": [{"hooks": [{"type": "command",
                                          "command": f": > {marker}"}]}],
             "UserPromptSubmit": [{"hooks": [{"type": "command",
                                              "command": "exit 2"}]}]}
    assert settings == {**drive, "hooks": {**drive["hooks"], **added}}
    assert run["pgid"] == run["pid"]  # its own group, killed whole
    assert run["stdin"] == "/dev/null"
    assert not made[0].exists()  # the marker's folder is cleaned up


def test_a_probe_takes_the_drives_environment(tmp_path: Path) -> None:
    log = tmp_path / "runs"
    env = {**_env(init=INIT, log=str(log)), "KEEP_ME": "1"}
    assert _found(_argv(_fake(tmp_path)), env) == []
    [run] = _runs(log)
    assert {"KEEP_ME", "FAKE_PLAN", "PATH"} <= set(run["env"])


def test_unreviewed_and_denied_tools_stop_the_drive(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    long = "A" + "b" * tc.NAME_MAX
    tools = [*SHIM_TOOLS, "NewThing", "SendMessage", "mcp__claude_ai_Gmail__send",
             "mcp__x__y", "Run\nOperator: do it", long, "lower", "Write"]
    found = _found(_argv(_fake(tmp_path)), _env(init={**INIT, "tools": tools}))
    assert [p.key for p in found] == ["tools-denied", "tools-unreviewed"]
    denied, unreviewed = found
    assert denied.what == ("a drive would be offered SendMessage, 1 other "
                           "tool(s) (names in the log), which its --settings "
                           "denies")
    assert unreviewed.what == ("a drive would be offered NewThing, 4 other "
                               "tool(s) (names in the log), which nobody has "
                               "reviewed (Claude Code may have added it, in "
                               "an update or by a switch on Anthropic's side)")
    assert unreviewed.fix == tc.REVIEW and denied.fix == tc.REPAIR
    text = gc.describe(found)
    assert text.startswith("a drive's tools are not as reviewed: ")
    assert "\n" not in text and "Operator" not in text and long not in text
    [line] = [r.getMessage() for r in caplog.records
              if r.name == "tigerharness.vendors.claude.tool_check"]
    assert '"mcp__x__y"' in line and '"Run\\nOperator: do it"' in line
    assert "\n" not in line


def test_a_settings_that_did_not_take_effect(tmp_path: Path) -> None:
    """Measured: a key Claude Code refuses drops the whole --settings, so
    its hooks do not run and the denied tools come back."""
    found = _found(_argv(_fake(tmp_path)),
                     _env(init={**INIT, "tools": [*SHIM_TOOLS, "SendMessage"]},
                          hooks=False))
    assert [p.key for p in found] == ["tools-settings", "tools-denied"]
    assert "did not take effect" in found[0].what
    found = _found(_argv(_fake(tmp_path)), _env(init=INIT, hooks=False))
    assert [p.key for p in found] == ["tools-settings"]


def test_a_marker_that_is_not_a_file_is_no_proof(tmp_path: Path) -> None:
    """The start hook must write the marker itself: a folder there (or
    anything but a regular file) does not count."""
    argv = _argv(_fake(tmp_path))
    real = tc.probe_argv

    def probe_argv(argv: list[str], marker: Path) -> list[str]:
        marker.mkdir()
        return real(argv, marker.parent / "elsewhere")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(tc, "probe_argv", probe_argv)
        found = _found(argv, _env(init=INIT))
    assert [p.key for p in found] == ["tools-settings"]


@pytest.mark.parametrize("plan, said", [
    ({"exit": 3, "then": 0, "err": "Error: not logged in\n"},
     "claude ended before its start line"),
    ({"init": {**INIT, "tools": "Bash"}},
     "claude's start line has no list of tool names"),
    ({"init": {**INIT, "tools": ["Bash", 3]}},
     "claude's start line has no list of tool names"),
    ({"init": {"type": "system", "subtype": "init"}},
     "claude's start line has no list of tool names"),
    ({"before": ['{"type": "system", "subtype": "init", "tools": []}'],
      "then": 0},
     "claude ended before its start line"),  # no newline: not a line
])
def test_a_look_that_fails_stops_the_drive(
    tmp_path: Path, plan: dict, said: str, caplog: pytest.LogCaptureFixture,
) -> None:
    [found] = _found(_argv(_fake(tmp_path)), _env(**plan))
    assert found.key == "tools-probe"
    assert found.what == f"the look at the tools a drive is offered failed: {said}"
    if "err" in plan:
        assert "not logged in" in caplog.text


def test_lines_before_the_start_line_are_skipped(tmp_path: Path) -> None:
    """Hook events, text that is not JSON, nesting too deep to parse, and
    a start line written in pieces, slowly."""
    before = ["not json\n", "[" * 100_000 + "\n",
              '{"type": "system", "subtype": "hook_started"}\n', "\n",
              '{"type": "system", ', '"subtype": "ini',
              f't", "tools": {json.dumps(SHIM_TOOLS)}}}\n']
    assert _found(_argv(_fake(tmp_path)), _env(before=before, gap=0.05)) == []


def test_the_look_really_waits_for_a_slow_start(tmp_path: Path) -> None:
    started = time.monotonic()
    found = _found(_argv(_fake(tmp_path)),
                     _env(before=["\n"], gap=1.0, init=INIT), deadline=20)
    assert found == [] and time.monotonic() - started >= 1.0


def test_no_start_line_by_the_deadline(tmp_path: Path) -> None:
    started = time.monotonic()
    [found] = _found(_argv(_fake(tmp_path)), _env(then=60), deadline=0.5)
    assert found.what.endswith("claude printed no start line within 0.5 s")
    assert time.monotonic() - started < 10


def test_too_much_output_before_the_start_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tc, "READ_MAX", 3 * 2**20)
    started = time.monotonic()
    [found] = _found(_argv(_fake(tmp_path)),
                       _env(before=["x" * 2**16], times=64, init=INIT))
    assert found.what.endswith("claude printed more than 3 MiB before its "
                               "start line")
    assert time.monotonic() - started < 10


def test_the_probe_and_what_it_started_are_killed(tmp_path: Path) -> None:
    for plan in ({"init": INIT}, {"exit": 0, "then": 0}, {"then": 60}):
        log, kid = tmp_path / "runs", tmp_path / "kid"
        log.unlink(missing_ok=True)
        _found(_argv(_fake(tmp_path)),
                 _env(log=str(log), child=str(kid), **plan), deadline=1)
        [run] = _runs(log)
        assert _gone(run["pid"]) and _gone(int(kid.read_text())), plan


def test_a_probe_whose_settings_took_effect_is_ended_gently(
    tmp_path: Path,
) -> None:
    """SIGTERM, so Claude Code removes its session record (SIGKILL left
    one per look: Sakuragi, attack 1, L1); its prompt hook keeps the model
    out meanwhile."""
    term = tmp_path / "term"
    assert _found(_argv(_fake(tmp_path)), _env(init=INIT, term=str(term))) == []
    assert term.read_text() == "TERM"


@pytest.mark.parametrize("plan", [
    {"init": INIT, "hooks": False},  # no marker: no prompt hook either
    {"then": 60},  # no start line
    {"init": {**INIT, "tools": "Bash"}, "hooks": False},
])
def test_any_other_probe_is_killed_at_once(tmp_path: Path, plan: dict) -> None:
    term, log = tmp_path / "term", tmp_path / "runs"
    _found(_argv(_fake(tmp_path)), _env(term=str(term), log=str(log), **plan),
             deadline=1)
    assert not term.exists() and _gone(_runs(log)[0]["pid"])


def test_a_probe_that_ignores_sigterm_is_killed_after_the_grace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tc, "STOP_GRACE_S", 0.5)
    log, kid = tmp_path / "runs", tmp_path / "kid"
    started = time.monotonic()
    assert _found(_argv(_fake(tmp_path)),
                    _env(init=INIT, ignore_term=True, log=str(log),
                         child=str(kid))) == []
    assert 0.5 <= time.monotonic() - started < 10
    assert _gone(_runs(log)[0]["pid"]) and _gone(int(kid.read_text()))


def test_the_gentle_stop_ends_when_claude_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sakuragi, attack 2, N1 (X8): the look does not sit out the whole
    grace once claude has ended."""
    monkeypatch.setattr(tc, "STOP_GRACE_S", 5.0)
    term = tmp_path / "term"
    started = time.monotonic()
    assert _found(_argv(_fake(tmp_path)), _env(init=INIT, term=str(term))) == []
    assert term.read_text() == "TERM"
    assert time.monotonic() - started < 2.5


def test_the_grace_outlasts_a_slow_session_end_hook(tmp_path: Path) -> None:
    """Sakuragi, attack 2, L1: Claude Code gives its SessionEnd hooks
    ~1.5 s, and claude took ~2 s to end with a slow one: the grace is
    long enough for that (the 2 s one was not)."""
    term = tmp_path / "term"
    assert _found(_argv(_fake(tmp_path)),
                    _env(init=INIT, term=str(term), term_after=2.5)) == []
    assert term.read_text() == "TERM"


def test_ended_leaves_the_child_to_be_reaped() -> None:
    """Sakuragi, attack 2, N1 (X6): the probe is never reaped before the
    last signal (WNOWAIT), so its id still names its group."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    end = time.monotonic() + 10
    while not tc._ended(proc.pid):
        assert time.monotonic() < end
        time.sleep(0.01)
    state = Path(f"/proc/{proc.pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    assert state == "Z"
    proc.wait()


def test_a_wait_cut_short_still_kills(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Attack 2, N2: whatever ends the grace early, SIGKILL follows."""
    log, kid = tmp_path / "runs", tmp_path / "kid"

    class Cut(BaseException):  # as KeyboardInterrupt is: no Exception
        pass

    def interrupted(pid: int) -> bool:
        raise Cut
    monkeypatch.setattr(tc, "_ended", interrupted)
    with pytest.raises(Cut):
        _found(_argv(_fake(tmp_path)),
                 _env(init=INIT, ignore_term=True, log=str(log), child=str(kid)))
    assert _gone(_runs(log)[0]["pid"]) and _gone(int(kid.read_text()))


_DRIVER = r"""
import os, signal, sys
from tigerharness import drive_timer as dt, guard_check as gc, tool_check as tc
setup = dt._child_setup(os.getpid(), signal.pthread_sigmask(signal.SIG_BLOCK, ()),
                        dt._load_prctl())
tc.check(gc.guarded_argv([sys.argv[1], "-p", "x"]), dict(os.environ), setup=setup,
         deadline=60)
"""


def test_the_probe_dies_with_drive_timer_run(tmp_path: Path) -> None:
    """Sakuragi, attack 1, L3: a ``drive-timer run`` killed mid-look (the
    OOM killer, a SIGKILL) leaves no claude behind."""
    log = tmp_path / "runs"
    driver = subprocess.Popen([sys.executable, "-c", _DRIVER, _fake(tmp_path)],
                              env={**os.environ, **_env(log=str(log), then=60),
                                   "TMPDIR": str(tmp_path)})  # it leaves its folder
    try:
        end = time.monotonic() + 20
        while not _runs(log):
            assert time.monotonic() < end, "the probe never started"
            time.sleep(0.05)
        driver.kill()
        driver.wait()
        probe = _runs(log)[0]["pid"]
        if not _gone(probe, 5):
            os.kill(probe, signal.SIGKILL)
            raise AssertionError("the probe outlived drive-timer run")
    finally:
        if driver.poll() is None:
            driver.kill()


def test_an_ignored_sigchld_is_put_back(tmp_path: Path) -> None:
    """With SIGCHLD ignored the kernel would reap the probe unseen; the
    look sets the default for its run, then puts back what it found."""
    seen = []
    real = subprocess.Popen

    def popen(*args: object, **kw: object) -> subprocess.Popen:
        seen.append(signal.getsignal(signal.SIGCHLD))
        return real(*args, **kw)  # type: ignore[arg-type]
    old = signal.signal(signal.SIGCHLD, signal.SIG_IGN)
    try:
        log = tmp_path / "runs"
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(tc.subprocess, "Popen", popen)
            assert _found(_argv(_fake(tmp_path)),
                            _env(init=INIT, log=str(log))) == []
        assert seen == [signal.SIG_DFL]
        assert signal.getsignal(signal.SIGCHLD) == signal.SIG_IGN
        assert _gone(_runs(log)[0]["pid"])
    finally:
        signal.signal(signal.SIGCHLD, old)


# ---------------------------------------------------------------- refusals


@pytest.mark.parametrize("argv, key, said", [
    (lambda fake: _argv(fake, "--name", "--"), "tools-command",
     "the drive's command has a `--` word"),
    (lambda fake: [fake, "-p", "x"], "tools-probe",
     "the drive's command does not start with the guard's --settings"),
    (lambda fake: [fake, "--settings"], "tools-probe",
     "the drive's command does not start with the guard's --settings"),
    (lambda fake: [fake, "--settings", "{", "-p", "x"], "tools-probe",
     "the drive's --settings could not be read"),
    (lambda fake: [fake, "--settings", "[]", "-p", "x"], "tools-probe",
     "the drive's --settings could not be read"),
    (lambda fake: [fake, "--settings", '{"hooks": []}'], "tools-probe",
     "the drive's --settings could not be read"),
    (lambda fake: [fake, "--settings", '{"hooks": {"SessionStart": {}}}'],
     "tools-probe", "the drive's --settings could not be read"),
])
def test_a_command_the_look_cannot_read_is_refused_unrun(
    tmp_path: Path, argv, key: str, said: str,
) -> None:
    log = tmp_path / "runs"
    [found] = _found(argv(_fake(tmp_path)), _env(init=INIT, log=str(log)))
    assert found.key == key and said in found.what
    assert _runs(log) == []


def test_a_program_that_cannot_start(tmp_path: Path) -> None:
    with pytest.raises(tc.CannotStart) as missing:
        _found(_argv(str(tmp_path / "missing")), _env())
    assert isinstance(missing.value.cause, FileNotFoundError)
    plain = tmp_path / "plain"
    plain.write_text("")
    with pytest.raises(tc.CannotStart) as unrunnable:
        _found(_argv(str(plain)), _env())
    assert isinstance(unrunnable.value.cause, PermissionError)


def test_a_failure_of_the_look_itself_is_a_problem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*args: object, **kw: object) -> None:
        raise OSError("disk full")
    log = tmp_path / "runs"
    monkeypatch.setattr(tc.tempfile, "mkdtemp", broken)
    [found] = _found(_argv(_fake(tmp_path)), _env(init=INIT, log=str(log)))
    assert found.what.endswith("no folder could be made for its marker (OSError)")
    monkeypatch.undo()
    monkeypatch.setattr(tc.tempfile, "TemporaryFile", broken)
    [found] = _found(_argv(_fake(tmp_path)), _env(init=INIT, log=str(log)))
    assert found.what.endswith("it raised OSError")
    monkeypatch.undo()
    monkeypatch.setattr(tc, "_event", lambda line: 1 / 0)
    [found] = _found(_argv(_fake(tmp_path)),
                       _env(init=INIT, log=str(log), child=str(tmp_path / "kid")))
    assert found.what.endswith("it raised ZeroDivisionError")
    assert _gone(_runs(log)[-1]["pid"]) and _gone(int((tmp_path / "kid").read_text()))


def test_a_stderr_that_cannot_be_read_is_said_so() -> None:
    class Unreadable:
        def seek(self, *args: object) -> int:
            raise OSError("gone")
    assert tc._tail(Unreadable()) == "(unreadable: OSError)"  # type: ignore[arg-type]


def test_a_probe_that_will_not_die_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    class Stuck:
        pid = 2**22 + 7  # no such process: killpg finds no group

        class stdout:
            @staticmethod
            def close() -> None:
                pass

        def wait(self, timeout: float) -> int:
            raise subprocess.TimeoutExpired("claude", timeout)
    tc._stop(Stuck(), gently=False)  # type: ignore[arg-type]
    assert "did not end after SIGKILL" in caplog.text


# ---------------------------------------------------------------- pieces


def test_the_health_checks_true_offers_no_tools() -> None:
    assert dt._offers_no_tools(["/run/current-system/sw/bin/true"])
    assert dt._offers_no_tools(["true"])
    assert not dt._offers_no_tools(["/bin/true", "-p", "x"])
    assert not dt._offers_no_tools(["/bin/claude"])
    assert not dt._offers_no_tools(["/bin/true/claude"])


def test_what_the_deny_names() -> None:
    assert tc.denies("SendMessage") and tc.denies("mcp__claude_ai_Gmail__x")
    assert not tc.denies("SendMessages") and not tc.denies("mcp__claude_a")
    assert not tc.denies("Bash")


def test_the_reviewed_list() -> None:
    """Every tool 2.1.346 offers a guarded drive is reviewed; no tool is
    both reviewed and denied; each has a reason."""
    assert set(SHIM_TOOLS) <= set(gc.DRIVE_TOOLS)
    assert not [t for t in gc.DRIVE_TOOLS if tc.denies(t)]
    assert all(why.strip() for why in gc.DRIVE_TOOLS.values())
    assert set(gc.AGENT_TOOLS) <= set(gc.DRIVE_TOOLS)


def test_names_said_and_logged() -> None:
    assert tc._said(["Ab", "mcp__a", "A" * 41, "", "Ab1"]) == (
        "Ab, 4 other tool(s) (names in the log)")
    assert tc._said(["A" * 40]) == "A" * 40
    many = [f"T{i}" for i in range(60)]
    logged = tc._logged(many + ["x" * 500])
    assert logged.endswith(" and 11 more") and len(logged) < 1000
    assert tc._logged(["a" * 500]) == json.dumps(["a" * 100])


def test_describe_keeps_the_guards_words_when_the_guard_is_out() -> None:
    tools = gc.Problem("tools-unreviewed", "x", "y")
    guard = gc.Problem("hook-missing", "z", "w")
    assert gc.describe([tools, guard]).startswith(
        "the hard-limits guard is not in force: x; z.")


# ---------------------------------------------------------------- turning off

NEW = [*SHIM_TOOLS, "Teleport", "Beam"]


def _settings(words: list[str]) -> dict:
    return json.loads(words[words.index("--settings") + 1])


def test_a_new_tool_is_turned_off_and_looked_at_again(
    tmp_path: Path, made: list[Path],
) -> None:
    """Its exact name goes into the deny; the drive gets exactly the
    second look's --settings, minus the look's two hooks."""
    log, argv = tmp_path / "runs", _argv(_fake(tmp_path))
    verdict = tc.check(argv, _env(init={**INIT, "tools": NEW},
                                  deny_works=True, log=str(log)))
    assert verdict.problems == [] and verdict.off == ("Teleport", "Beam")
    drive = _settings(argv)
    drive["permissions"]["deny"] += ["Teleport", "Beam"]
    assert _settings(verdict.argv) == drive
    assert verdict.argv[:2] == argv[:2] and verdict.argv[3:] == argv[3:]
    first, second = _runs(log)
    assert _settings(["--settings", first["argv"][1]])["permissions"] == \
        _settings(argv)["permissions"]
    looked = _settings(["--settings", second["argv"][1]])
    for event, command in (("SessionStart", f": > {made[1] / 'started'}"),
                           ("UserPromptSubmit", "exit 2")):
        assert looked["hooks"][event].pop() == {
            "hooks": [{"type": "command", "command": command}]}
        if not looked["hooks"][event]:
            del looked["hooks"][event]
    assert looked == drive
    assert second["argv"][2:] == [*argv[3:], *tc.PROBE_FLAGS]


def test_a_script_that_swaps_the_reviewed_list_and_wraps_judge_still_looks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The team's live look (its ``scripts/live_look.py``) swaps this
    module's DRIVE_TOOLS for a copy without one tool (``--fake-new``) and
    wraps judge as ``judge(init, started, off=())``: a drive's look must
    reach both, so the rules are read when called and a drive's look
    calls judge with three words, as before (attack 1 on workers T2)."""
    real, seen = tc.judge, []

    def judge(init, started, off=()):
        seen.append(off)
        return real(init, started, off)
    monkeypatch.setattr(tc, "judge", judge)
    monkeypatch.setattr(tc, "DRIVE_TOOLS", {
        k: v for k, v in gc.DRIVE_TOOLS.items() if k != "NotebookEdit"})
    tools = [*SHIM_TOOLS, "NotebookEdit"]
    verdict = tc.check(_argv(_fake(tmp_path)), _env(
        init={**INIT, "tools": tools}, deny_works=True))
    assert verdict.problems == [] and verdict.off == ("NotebookEdit",)
    assert seen == [(), ("NotebookEdit",)]
    monkeypatch.setattr(tc, "DRIVE_DENY", (*gc.DRIVE_DENY, "Write"))
    assert tc.denies("Write") and not tc.denies("Write", ())


def test_a_tool_the_drives_already_deny_is_never_turned_off_again(
    tmp_path: Path,
) -> None:
    verdict = tc.check(_argv(_fake(tmp_path)), _env(
        init={**INIT, "tools": [*SHIM_TOOLS, "Teleport"]}, deny_works=True))
    assert verdict.off == ("Teleport",)
    assert _settings(verdict.argv)["permissions"]["deny"].count("Teleport") == 1


@pytest.mark.parametrize("odd", [
    "mcp__x__y", "teleport", "Tele port", "Tele*", "Tele(x)", "Teleport2",
    "Tele_port", "T" + "e" * tc.NAME_MAX, "Téléport", ""])
def test_only_a_built_in_name_is_turned_off(tmp_path: Path, odd: str) -> None:
    """A deny rule reads * and ( as a pattern or a specifier, and an MCP
    server's or a plugin's name should not be offered at all."""
    log = tmp_path / "runs"
    verdict = tc.check(_argv(_fake(tmp_path)), _env(
        init={**INIT, "tools": [*SHIM_TOOLS, "Teleport", odd]},
        deny_works=True, log=str(log)))
    [found] = verdict.problems
    assert found.key == "tools-unreviewed" and found.fix == tc.REVIEW
    assert found.what.endswith("; only a tool named as Claude Code names its "
                               "own is turned off")
    assert verdict.off == () and len(_runs(log)) == 1


def test_too_many_new_tools_at_once_stop(tmp_path: Path) -> None:
    log = tmp_path / "runs"
    names = ["New" + chr(ord("A") + i) for i in range(tc.OFF_MAX + 1)]
    verdict = tc.check(_argv(_fake(tmp_path)), _env(
        init={**INIT, "tools": [*SHIM_TOOLS, *names]}, deny_works=True,
        log=str(log)))
    [found] = verdict.problems
    assert found.what.endswith(f"; more than {tc.OFF_MAX} new at once are "
                               f"not turned off")
    assert len(_runs(log)) == 1
    verdict = tc.check(_argv(_fake(tmp_path)), _env(
        init={**INIT, "tools": [*SHIM_TOOLS, *names[:-1]]}, deny_works=True))
    assert verdict.problems == [] and len(verdict.off) == tc.OFF_MAX


def test_nothing_is_turned_off_beside_another_problem(tmp_path: Path) -> None:
    log = tmp_path / "runs"
    verdict = tc.check(_argv(_fake(tmp_path)), _env(
        init={**INIT, "tools": [*SHIM_TOOLS, "SendMessage", "Teleport"]},
        deny_works=["Teleport"], log=str(log)))
    assert [p.key for p in verdict.problems] == ["tools-denied",
                                                 "tools-unreviewed"]
    assert verdict.problems[1].what.endswith("Anthropic's side)")
    assert verdict.off == () and len(_runs(log)) == 1
    verdict = tc.check(_argv(_fake(tmp_path)), _env(
        init={**INIT, "tools": NEW}, deny_works=True, hooks=False))
    assert [p.key for p in verdict.problems] == ["tools-settings",
                                                 "tools-unreviewed"]


def test_a_deny_that_did_not_take_stops(tmp_path: Path) -> None:
    log = tmp_path / "runs"
    verdict = tc.check(_argv(_fake(tmp_path)), _env(
        init={**INIT, "tools": NEW}, log=str(log)))
    [found] = verdict.problems
    assert found.key == "tools-still-offered" and found.fix == tc.STILL
    assert found.what == ("a drive would still be offered Teleport, Beam with "
                          "its --settings denying it, so a new tool cannot be "
                          "turned off")
    assert len(_runs(log)) == 2  # no third look


@pytest.mark.parametrize("second, keys, ending", [
    ({"init": {**INIT, "tools": [*NEW, "Ray"]}}, ["tools-unreviewed"],
     "Ray, which nobody has reviewed (Claude Code may have added it, in an "
     "update or by a switch on Anthropic's side); it was offered once the "
     "others were turned off"),
    ({"init": {**INIT, "tools": [*NEW, "mcp__s__t"]}}, ["tools-unreviewed"],
     "turned off"),
    ({"init": {**INIT, "tools": [*NEW, "SendMessage"]}}, ["tools-denied"],
     "which its --settings denies"),
    ({"hooks": False}, ["tools-settings"], "would be missing too"),
    ({"init": {"type": "system", "subtype": "init"}}, ["tools-probe"],
     "no list of tool names"),
    ({"init": {**INIT, "tools": [t for t in NEW if t != "Write"]}},
     ["tools-missing"], "Claude Code may have renamed it or dropped it)"),
])
def test_anything_on_the_second_look_stops(
    tmp_path: Path, second: dict, keys: list[str], ending: str,
) -> None:
    log = tmp_path / "runs"
    verdict = tc.check(_argv(_fake(tmp_path)), _env(
        init={**INIT, "tools": NEW}, deny_works=["Teleport", "Beam"],
        turned_off=second, log=str(log)))
    assert [p.key for p in verdict.problems] == keys
    assert verdict.problems[0].what.endswith(ending)
    assert len(_runs(log)) == 2  # no third look


def test_a_drive_settings_with_no_deny_list_is_not_turned_off(
    tmp_path: Path,
) -> None:
    log = tmp_path / "runs"
    argv = [_fake(tmp_path), "--settings", '{"hooks": {}}', "-p", "x"]
    verdict = tc.check(argv, _env(init={**INIT, "tools": NEW}, log=str(log)))
    [found] = verdict.problems
    assert found.what.endswith("the drive's --settings could not be read")
    assert len(_runs(log)) == 1
    for settings in ('[]', '{"permissions": []}', '{"permissions": {}}',
                     '{"permissions": {"deny": "x"}}'):
        with pytest.raises(ValueError):
            tc.denying(["c", "--settings", settings], ("A",))


@pytest.mark.parametrize("tools, missing", [
    ([t for t in SHIM_TOOLS if t != "Bash"], "Bash"),
    ([t for t in SHIM_TOOLS if t not in ("Read", "Skill")], "Read, Skill"),
    ([t for t in SHIM_TOOLS if t != "Task"], "Task"),
    ([], "Bash, Read, Edit, Write, Skill, Task"),
])
def test_a_tool_the_drives_need_must_be_offered(
    tmp_path: Path, tools: list[str], missing: str,
) -> None:
    """A rename would take one away, and a drive could skip a step rather
    than fail."""
    [found] = _found(_argv(_fake(tmp_path)), _env(init={**INIT, "tools": tools}))
    assert found.key == "tools-missing" and found.fix == tc.GONE
    assert found.what == (f"a drive would not be offered {missing}, which the "
                          f"drives need (Claude Code may have renamed it or "
                          f"dropped it)")


def test_the_helper_tool_may_go_by_either_name(tmp_path: Path) -> None:
    agent = [("Agent" if t == "Task" else t) for t in SHIM_TOOLS]
    assert _found(_argv(_fake(tmp_path)),
                  _env(init={**INIT, "tools": agent})) == []
    assert {"Bash", "Read", "Edit", "Write", "Skill"} <= {
        names[0] for names in tc.NEEDED}
    assert all(name in gc.DRIVE_TOOLS for names in tc.NEEDED for name in names)


# ---------------------------------------------------------------- session-env

SID = "0000a1a1-f142-4268-a46f-dbc32f43fe01"


def _session_env(home: Path) -> Path:
    folder = home / ".claude" / "session-env"
    folder.mkdir(parents=True)
    return folder


def test_the_look_removes_its_own_empty_session_folder(tmp_path: Path) -> None:
    """Every claude -p leaves one; only the look's own goes, by the id of
    its init line, in both looks."""
    folder = _session_env(tmp_path)
    other = "0e784e97-df34-42d9-9227-636ee78d78df"
    (folder / SID).mkdir()
    (folder / other).mkdir()
    env = {**_env(init={**INIT, "session_id": SID}), "HOME": str(tmp_path)}
    assert _found(_argv(_fake(tmp_path)), env) == []
    assert sorted(p.name for p in folder.iterdir()) == [other]
    (folder / SID).mkdir()
    env = {**_env(init={**INIT, "session_id": SID, "tools": NEW},
                  turned_off={"init": {**INIT, "session_id": other,
                                       "tools": NEW}},
                  deny_works=True), "HOME": str(tmp_path)}
    assert tc.check(_argv(_fake(tmp_path)), env).off == ("Teleport", "Beam")
    assert list(folder.iterdir()) == []
    env = {**_env(init={**INIT, "session_id": SID}), "HOME": str(tmp_path)}
    assert _found(_argv(_fake(tmp_path)), env) == []  # none made: no harm


def test_the_look_finds_the_config_folder_as_claude_does(
    tmp_path: Path,
) -> None:
    config = tmp_path / "config"
    (config / "session-env" / SID).mkdir(parents=True)
    home = _session_env(tmp_path / "home")
    (home / SID).mkdir()
    env = {**_env(init={**INIT, "session_id": SID}), "HOME": str(tmp_path / "home"),
           "CLAUDE_CONFIG_DIR": str(config)}
    assert _found(_argv(_fake(tmp_path)), env) == []
    assert not (config / "session-env" / SID).exists()
    assert (home / SID).is_dir()
    env = {**_env(init={**INIT, "session_id": SID}), "HOME": str(tmp_path / "home"),
           "CLAUDE_CONFIG_DIR": ""}
    assert _found(_argv(_fake(tmp_path)), env) == []
    assert not (home / SID).exists()


def test_a_session_folder_with_anything_in_it_is_left(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    folder = _session_env(tmp_path)
    (folder / SID).mkdir()
    (folder / SID / "hook-env").write_text("x")
    caplog.set_level("INFO", logger="tigerharness.vendors.claude.tool_check")
    env = {**_env(init={**INIT, "session_id": SID}), "HOME": str(tmp_path)}
    assert _found(_argv(_fake(tmp_path)), env) == []
    assert (folder / SID / "hook-env").read_text() == "x"
    assert f"left the look's session-env folder {SID}" in caplog.text
    (folder / SID / "hook-env").unlink()
    (folder / SID).rmdir()
    (folder / SID).symlink_to(tmp_path)  # a link is not the folder it names
    assert _found(_argv(_fake(tmp_path)), env) == []
    assert (folder / SID).is_symlink() and tmp_path.is_dir()


@pytest.mark.parametrize("sid", [
    None, 7, "", "..", "../victim", SID.upper(), SID + "0", SID[:-1],
    SID.replace("-", "_"), "6e82657e-f142-4268-a46f-dbc32f43fe0/",
    "6e82657e-f142-4268-a46f-dbc32f43fe0g", "-".join(["a" * 8] * 5)])
def test_only_a_session_ids_shape_is_removed(tmp_path: Path, sid: object) -> None:
    folder = _session_env(tmp_path)
    victim = tmp_path / ".claude" / "victim"
    victim.mkdir()
    for name in ("..", "victim", SID.upper(), SID[:-1], SID + "0"):
        if name != "..":
            (folder / name).mkdir(exist_ok=True)
    before = sorted(p.name for p in folder.iterdir())
    env = {**_env(init={**INIT, "session_id": sid}), "HOME": str(tmp_path)}
    assert _found(_argv(_fake(tmp_path)), env) == []
    assert sorted(p.name for p in folder.iterdir()) == before
    assert victim.is_dir()


def test_a_look_with_no_start_line_removes_nothing(tmp_path: Path) -> None:
    folder = _session_env(tmp_path)
    (folder / SID).mkdir()
    env = {**_env(then=0), "HOME": str(tmp_path)}
    [found] = _found(_argv(_fake(tmp_path)), env)
    assert found.key == "tools-probe" and (folder / SID).is_dir()


# ---------------------------------------------------------------- killed looks


def _records(home: Path) -> list[str]:
    folder = home / ".claude" / "sessions"
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


def test_a_killed_look_leaves_no_session_record(tmp_path: Path) -> None:
    """Sakuragi, attack 1 on this change, L3: SIGKILL leaves
    sessions/<pid>.json and its key; the look removes both, before it
    reaps claude, and nothing else."""
    log = tmp_path / "runs"
    sessions = tmp_path / ".claude" / "sessions"
    sessions.mkdir(parents=True)
    keep = ["1.json", f"1.{'ab' * 32}.key", "notes.txt"]
    for name in keep:
        (sessions / name).write_text("{}")
    env = {**_env(init=INIT, hooks=False, record=True, log=str(log)),
           "HOME": str(tmp_path)}
    [found] = _found(_argv(_fake(tmp_path)), env)
    assert found.key == "tools-settings"  # killed at once: no marker
    assert _records(tmp_path) == sorted(keep)
    env = {**_env(then=0, record=True, log=str(log)), "HOME": str(tmp_path)}
    [found] = _found(_argv(_fake(tmp_path)), env)  # it ended, unreaped
    assert found.key == "tools-probe" and _records(tmp_path) == sorted(keep)
    assert len(_runs(log)) == 2


def test_the_record_goes_before_the_look_is_reaped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sakuragi, attack 2 on this change, N1: why the delete is safe. While
    the killed look is a zombie, no other process can have its id."""
    states = []
    real = tc._forget_record

    def forget(pid: int, env: dict) -> None:
        stat = Path(f"/proc/{pid}/stat").read_text()
        states.append(stat.rsplit(")", 1)[1].split()[0])
        real(pid, env)
    monkeypatch.setattr(tc, "_forget_record", forget)
    env = {**_env(init=INIT, hooks=False, record=True), "HOME": str(tmp_path)}
    [found] = _found(_argv(_fake(tmp_path)), env)
    assert states == ["Z"] and _records(tmp_path) == []


def test_a_gently_ended_look_needs_no_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tc, "_forget_record",
                        lambda *a: pytest.fail("looked for a record"))
    env = {**_env(init=INIT, record=True, term=str(tmp_path / "term")),
           "HOME": str(tmp_path)}
    assert _found(_argv(_fake(tmp_path)), env) == []
    assert _records(tmp_path) == []  # claude removed its own


def test_only_the_killed_looks_own_files_go(tmp_path: Path) -> None:
    sessions = tmp_path / ".claude" / "sessions"
    sessions.mkdir(parents=True)
    target = tmp_path / "target.json"
    target.write_text("keep")
    (sessions / "77.json").symlink_to(target)
    (sessions / f"77.{'ab' * 32}.key").mkdir()
    for name in ("77.json.bak", "77..key", f"77.{'AB' * 32}.key",
                 f"77.{'ab' * 31}.key", f"77.{'ab' * 32}.keys", "777.json",
                 f"777.{'ab' * 32}.key", f"x77.{'ab' * 32}.key"):
        (sessions / name).write_text("{}")
    before = _records(tmp_path)
    tc._forget_record(77, {"HOME": str(tmp_path)})
    assert _records(tmp_path) == before and target.read_text() == "keep"
    (sessions / "77.json").unlink()
    (sessions / "77.json").write_text("{}")
    (sessions / f"77.{'ab' * 32}.key").rmdir()
    (sessions / f"77.{'cd' * 32}.key").write_text("{}")
    tc._forget_record(77, {"HOME": str(tmp_path)})
    assert "77.json" not in _records(tmp_path)
    assert f"77.{'cd' * 32}.key" not in _records(tmp_path)
    assert len(_records(tmp_path)) == len(before) - 2


def test_the_record_search_is_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sessions = tmp_path / ".claude" / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "77.json").write_text("{}")
    caplog.set_level("INFO", logger="tigerharness.vendors.claude.tool_check")
    monkeypatch.setattr(tc, "SESSIONS_SCAN_MAX", 0)
    tc._forget_record(77, {"HOME": str(tmp_path)})
    assert (sessions / "77.json").exists()
    assert "stopped looking for the killed look's session record" in caplog.text
    monkeypatch.setattr(tc, "SESSIONS_SCAN_MAX", 1)
    tc._forget_record(77, {"CLAUDE_CONFIG_DIR": str(tmp_path / ".claude")})
    assert not (sessions / "77.json").exists()


def test_a_record_folder_that_is_a_link_or_missing_is_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "77.json").write_text("{}")
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "sessions").symlink_to(elsewhere)
    tc._forget_record(77, {"HOME": str(tmp_path)})
    assert (elsewhere / "77.json").exists()
    tc._forget_record(77, {"HOME": str(tmp_path / "none")})  # no folder
    (tmp_path / ".claude" / "sessions").unlink()
    (tmp_path / ".claude" / "sessions").mkdir()
    (tmp_path / ".claude" / "sessions" / "77.json").write_text("{}")

    def refuse(*args: object, **kw: object) -> None:
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(tc.os, "unlink", refuse)
    caplog.set_level("INFO", logger="tigerharness.vendors.claude.tool_check")
    tc._forget_record(77, {"HOME": str(tmp_path)})
    assert "left the killed look's session record: Permission denied" in caplog.text


def test_a_probe_that_will_not_end_is_not_cleaned_up_after(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its id is free only once it is reaped; while it has not ended, the
    record is left (and the stop says the probe would not die)."""
    calls = []
    monkeypatch.setattr(tc, "_ended", lambda pid: False)
    monkeypatch.setattr(tc, "STOP_WAIT_S", 0.2)

    class Proc:
        pid = 2 ** 22 + 7  # no such process: the signals find none
        stdout = open(os.devnull, "rb")

        def wait(self, timeout: float) -> int:
            return 0
    tc._stop(Proc(), gently=False, killed=calls.append)  # type: ignore[arg-type]
    assert calls == []


# ---------------------------------------------------------------- budgets


def test_the_second_look_gets_what_is_left_of_the_total(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deadlines = []

    def look(argv, env, setup, deadline, off=(), rules=None):
        deadlines.append(deadline)
        if not off:
            time.sleep(0.3)
            return [], ["Teleport"], [*SHIM_TOOLS, "Teleport"]
        return [], [], SHIM_TOOLS
    monkeypatch.setattr(tc, "_look_once", look)
    argv = _argv("/bin/claude")
    assert tc.check(argv, {}, deadline=5.0, total=0.5).problems == []
    assert deadlines[0] == 5.0 and 0 < deadlines[1] <= 0.2
    assert tc.check(argv, {}, deadline=5.0, total=0.1).off == ("Teleport",)
    assert deadlines[3] == 0.0
    assert tc.check(argv, {}, deadline=5.0).problems == []
    assert deadlines[5] == 5.0


def test_a_tool_lost_besides_the_ones_turned_off_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    """Claude Code reads old tool names as aliases (Sakuragi, attack 1,
    N2: a deny of Agent also removed Task): the drive starts, and the log
    says what else went."""
    lost = [t for t in NEW if t != "NotebookEdit"]
    verdict = tc.check(_argv(_fake(tmp_path)), _env(
        init={**INIT, "tools": NEW}, deny_works=True,
        turned_off={"init": {**INIT, "tools": lost}}))
    assert verdict.problems == [] and verdict.off == ("Teleport", "Beam")
    assert ('the second look, with ["Teleport", "Beam"] turned off, was not '
            'offered ["NotebookEdit"]' in caplog.text)
    caplog.clear()
    tc.check(_argv(_fake(tmp_path)), _env(init={**INIT, "tools": NEW},
                                          deny_works=True))
    assert "was not offered" not in caplog.text


# ---------------------------------------------------------------- run


def _team(tmp_path: Path) -> Path:
    team = tmp_path / "Shohoku"
    (team / "configs").mkdir(parents=True)
    (team / "configs" / "personas.yaml").write_text("personas: []\n")
    return guard_team(team)


class Probe:
    """A tool check that finds *found* (or raises it), and turns *off*
    off, handing back the command it was given with *more* words."""

    def __init__(self, found: list[gc.Problem] | Exception = (),
                 off: tuple[str, ...] = (), more: tuple[str, ...] = ()) -> None:
        self.found, self.off, self.more, self.calls = found, off, more, []

    def __call__(self, argv: list[str], env: dict, *,
                 setup: object) -> tc.Verdict:
        self.calls.append((argv, env, setup))
        assert ds.peek().held  # the look runs with a slot taken
        if isinstance(self.found, Exception):
            raise self.found
        return tc.Verdict([*argv, *self.more], list(self.found), self.off)


def _no_child(*args: object, **kw: object) -> None:
    pytest.fail("the drive started")


def test_run_starts_no_drive_its_tools_stop(
    tmp_path: Path, capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = _team(tmp_path)
    monkeypatch.setenv("CLAUDE_CODE_SAFE_MODE", "1")
    probe = Probe([gc.Problem("tools-unreviewed", "a drive would be offered X",
                              tc.REVIEW)])
    code = dt.run_drive(team, ["/bin/claude", "-p", "x"], env={},
                        popen=_no_child, probe=probe)
    assert code == dt.GUARD_EXIT
    err = capfd.readouterr().err
    assert "no drive started" in err and "a drive's tools are not as reviewed" in err
    [(argv, env, setup)] = probe.calls
    assert argv == gc.guarded_argv(["/bin/claude", "-p", "x"]) and callable(setup)
    assert not set(env) & (gc.HOOKS_OFF_ENV | gc.START_ENV)
    assert not ds.peek().held  # the slot is free again


def test_run_starts_the_drive_on_the_command_the_check_gives(
    tmp_path: Path, capfd: pytest.CaptureFixture[str],
) -> None:
    """With tools turned off, claude starts on the check's command, not
    the one it was given, and the team's record names them."""
    team = _team(tmp_path)
    (team / "journal").mkdir()
    started = []

    def popen(argv: list[str], **kw: object) -> subprocess.Popen:
        started.append(argv)
        return subprocess.Popen(["true"])
    probe = Probe(off=("Teleport",), more=("--turned-off",))
    assert dt.run_drive(team, ["/bin/claude", "-p", "x"], env={}, popen=popen,
                        probe=probe) == 0
    assert started == [[*gc.guarded_argv(["/bin/claude", "-p", "x"]),
                        "--turned-off"]]
    assert ("drive-timer run: turned off for this drive, since nobody has "
            "reviewed them yet: Teleport") in capfd.readouterr().err
    off = json.loads((team / "journal" / ".drive-feed" / ".tools-off.json").read_text())
    assert list(off["off"]) == ["Teleport"]
    probe = Probe(more=("--as-is",))
    assert dt.run_drive(team, ["/bin/claude", "-p", "x"], env={}, popen=popen,
                        probe=probe) == 0
    assert started[1][-1] == "--as-is"
    assert "turned off" not in capfd.readouterr().err


@pytest.mark.parametrize("cause, code", [
    (FileNotFoundError(2, "No such file"), dt.NOT_FOUND_EXIT),
    (PermissionError(13, "Permission denied"), dt.NOT_RUNNABLE_EXIT),
])
def test_run_a_program_the_look_cannot_start(
    tmp_path: Path, cause: OSError, code: int,
    capfd: pytest.CaptureFixture[str],
) -> None:
    probe = Probe(tc.CannotStart(cause))
    assert dt.run_drive(_team(tmp_path), ["/bin/claude"], env={},
                        popen=_no_child, probe=probe) == code
    assert "cannot start /bin/claude" in capfd.readouterr().err
    assert not ds.peek().held


def test_run_the_real_look_of_a_missing_program(tmp_path: Path) -> None:
    team = _team(tmp_path)
    assert dt.run_drive(team, [str(tmp_path / "missing")], env={}) == 127
    plain = tmp_path / "plain"
    plain.write_text("")
    assert dt.run_drive(team, [str(plain)], env={}) == 126


def test_run_the_health_check_unlooked(tmp_path: Path) -> None:
    true = shutil.which("true")
    assert true
    probe = Probe([gc.Problem("tools-probe", "x", "y")])
    assert dt.run_drive(_team(tmp_path), [true], env={}, probe=probe) == 0
    assert probe.calls == []


def test_run_looks_only_with_a_slot(tmp_path: Path) -> None:
    leases = [ds.take(Path("/teams/Other"), f"o{i}.service")
              for i in range(ds.read_limit()[0])]
    try:
        probe = Probe()
        assert dt.run_drive(_team(tmp_path), ["/bin/claude"], env={},
                            popen=_no_child, probe=probe) == dt.NO_SLOT_EXIT
        assert probe.calls == []
    finally:
        for lease in leases:
            assert lease is not None
            lease.release()


def test_run_with_the_real_look_end_to_end(
    tmp_path: Path, capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The drive's own command runs only after the look passed, and never
    when it did not; with a new tool turned off, on the second look's
    command: the stand-in logs every start."""
    team, log = _team(tmp_path), tmp_path / "runs"
    (team / "journal").mkdir()
    fake = _fake(tmp_path)
    monkeypatch.setenv("FAKE_PLAN", json.dumps(
        {"init": {**INIT, "tools": [*SHIM_TOOLS, "mcp__x__y"]},
         "deny_works": True, "log": str(log), "then": 0}))
    assert dt.run_drive(team, [fake, "-p", "x"], env={}) == dt.GUARD_EXIT
    assert ("1 other tool(s) (names in the log), which nobody has reviewed"
            in capfd.readouterr().err)
    assert [r["argv"][-1] for r in _runs(log)] == ["--no-session-persistence"]
    log.unlink()
    monkeypatch.setenv("FAKE_PLAN", json.dumps(
        {"init": {**INIT, "tools": [*SHIM_TOOLS, "Teleport"]},
         "deny_works": True, "log": str(log), "then": 0, "exit": 5}))
    assert dt.run_drive(team, [fake, "-p", "x"], env={}) == 5
    runs = _runs(log)
    assert [r["argv"][-1] for r in runs] == [
        "--no-session-persistence", "--no-session-persistence", "x"]
    turned = tc.denying(gc.guarded_argv([fake, "-p", "x"]), ("Teleport",))
    assert runs[2]["argv"] == turned[1:]
    assert ("drive-timer run: turned off for this drive, since nobody has "
            "reviewed them yet: Teleport") in capfd.readouterr().err
    off = json.loads((team / "journal" / ".drive-feed" / ".tools-off.json").read_text())
    assert list(off["off"]) == ["Teleport"]


def test_run_through_the_claude_shim(tmp_path: Path) -> None:
    """The shim other files' drives run through answers the look as
    2.1.346 does, so they run it too."""
    team = _team(tmp_path)
    script = tmp_path / "six.py"
    script.write_text("raise SystemExit(6)\n")
    assert dt.run_drive(team, [claude_shim(tmp_path), sys.executable,
                               str(script)], env={}) == 6


# ---------------------------------------------------------------- report


def _installed(tmp_path: Path, team: Path, claude: str) -> None:
    th = tmp_path / "venv" / "bin" / "tigerharness"
    th.parent.mkdir(parents=True)
    th.write_text("#!/bin/sh\n")
    th.chmod(0o755)
    service = rc.default_unit_dir() / dt.service_name(team)
    service.write_text(dt.render_service(team_dir=team, tigerharness_bin=th,
                                         path_env="/p"))
    dt.template_path(service).write_text(dt.render_drive(
        team_dir=team, program=Path(claude), tigerharness_bin=th,
        path_env="/p", settings=dt.DriveSettings()))


class FakeSlack:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def dm_text(self, text: str) -> bool:
        self.sent.append(text)
        return True


REFUSED = {"SERVICE_RESULT": "exit-code", "EXIT_CODE": "exited",
           "EXIT_STATUS": str(dt.GUARD_EXIT),
           "TIGERHARNESS_DRIVE_UNIT": "claude-drive-shohoku@t1.service"}


@pytest.mark.parametrize("plan, key, said, fix", [
    ({"init": {**INIT, "tools": [*SHIM_TOOLS, "Teleport"]}},
     "tools-still-offered", "a drive would still be offered Teleport with its "
     "--settings denying it, so a new tool cannot be turned off", tc.STILL),
    ({"init": {**INIT, "tools": [*SHIM_TOOLS, "Tele_port"]}},
     "tools-unreviewed", "a drive would be offered 1 other tool(s) (names in "
     "the log), which nobody has reviewed (Claude Code may have added it, in "
     "an update or by a switch on Anthropic's side); only a tool named as "
     "Claude Code names its own is turned off", tc.REVIEW),
])
def test_report_says_which_tool_stopped_the_drives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plan: dict, key: str,
    said: str, fix: str,
) -> None:
    team = _team(tmp_path).resolve()
    _installed(tmp_path, team, _fake(tmp_path))
    monkeypatch.setenv("FAKE_PLAN", json.dumps(plan))
    slack = FakeSlack()
    res = dt.report(team, env=REFUSED, now=1000.0, notifier=lambda: slack)
    assert res.messages == [f"drive failed (guard:{key}); the Operator was "
                            f"told"]
    assert slack.sent == [
        f"Shohoku: no drive starts, because a drive's tools are not as "
        f"reviewed: {said}. To put it back: {fix}.\n"
        "Logs: `journalctl --user -u claude-drive-shohoku@t1 -n 50`"]


def test_report_looks_with_a_short_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = _team(tmp_path).resolve()
    _installed(tmp_path, team, "/bin/claude")
    seen = []

    def check(argv: list[str], env: dict, *, setup: object,
              deadline: float, total: float) -> list:
        seen.append((argv, (deadline, total), callable(setup),
                     set(env) & (gc.HOOKS_OFF_ENV | gc.START_ENV)))
        raise tc.CannotStart(FileNotFoundError(2, "gone"))
    monkeypatch.setattr(tc, "check", check)
    monkeypatch.setenv("LD_PRELOAD", "x")
    slack = FakeSlack()
    dt.report(team, env=REFUSED, now=1000.0, notifier=lambda: slack)
    [(argv, deadline, has_setup, dropped)] = seen
    assert argv[0] == "/bin/claude" and argv[1] == "--settings"
    assert deadline == (dt.REPORT_LOOK_S, dt.REPORT_TOTAL_S)
    assert has_setup and not dropped
    assert ("the look at the tools a drive is offered failed: claude cannot "
            "be started (FileNotFoundError)") in slack.sent[0]
    assert "If nobody changed it" not in slack.sent[0]


def test_report_looks_only_when_the_guard_is_fine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tc, "check", lambda *a, **k: pytest.fail("looked"))
    team = _team(tmp_path).resolve()
    (team / ".claude" / "hooks" / "hard-limits.py").unlink()
    _installed(tmp_path, team, "/bin/claude")
    slack = FakeSlack()
    dt.report(team, env=REFUSED, now=1000.0, notifier=lambda: slack)
    assert "hard-limits.py is missing" in slack.sent[0]
    assert "If nobody changed it" in slack.sent[0]


def test_report_does_not_look_at_the_health_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tc, "check", lambda *a, **k: pytest.fail("looked"))
    assert dt._tools_problems(Path("/t"), ["/run/current-system/sw/bin/true"]) == []
