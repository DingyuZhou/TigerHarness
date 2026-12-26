"""The drive limit inside the drive timer: ``drive-timer run`` (the unit's
``ExecStart``), the rendered line that starts it, the gate's slot check in
``journal due``, ``status``, ``report`` and ``drive-timer limit``.

The drive slots live under the per-test home of ``sandbox_drive_slots``
(``tests/conftest.py``); ``run`` is driven with real child processes where
what matters is what a real child gets (the lock, its signal dispositions).
"""
from __future__ import annotations

import errno
import io
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import claude_shim, guard_team
from tigerharness import drive_slots as ds
from tigerharness import drive_timer as dt
from tigerharness import guard_check as gc
from tigerharness import remote_control as rc
from tigerharness.journal.paths import JournalPaths


@pytest.fixture(autouse=True)
def _no_tool_look(monkeypatch: pytest.MonkeyPatch) -> None:
    """Most of these run made-up commands no probe can read (``c``,
    ``/bin/claude``), so the tool check passes here; its own tests are
    in tests/test_tool_check.py, and other files' drives run it through
    the claude shim."""
    from tigerharness import tool_check

    monkeypatch.setattr(tool_check, "check",
                        lambda argv, *args, **kw: tool_check.Verdict(argv))

SERVICE = "claude-drive-shohoku.service"


def _team(tmp_path: Path) -> Path:
    team = tmp_path / "Shohoku"
    (team / "configs").mkdir(parents=True)
    (team / "configs" / "personas.yaml").write_text("personas: []\n")
    return guard_team(team)


def _pending(team: Path, task_id: str = "t1") -> None:
    from tigerharness.journal.models import State, Status
    paths = JournalPaths(root=team / "journal")
    paths.ensure()
    (paths.active / task_id).mkdir()
    paths.status_json(task_id).write_text(Status(
        id=task_id, title="T", kind="task", persona="P", state=State.PENDING,
        sessions=0, max_sessions=3, created_at="2026-12-08T00:00:00Z",
        updated_at="2026-12-08T00:00:00Z", next_action="",
        session_ref=None).to_json())


def _fill(n: int | None = None) -> list[ds.Lease]:
    """Hold every slot (or *n* of them) in this process."""
    leases = []
    for i in range(ds.read_limit()[0] if n is None else n):
        lease = ds.take(Path("/teams/Other"), f"claude-drive-other{i}.service")
        assert lease is not None
        leases.append(lease)
    return leases


def _release(leases: list[ds.Lease]) -> None:
    for lease in leases:
        lease.release()


# ---------------------------------------------------------------- run


class FakeChild:
    """What ``subprocess.Popen`` returns, for tests that look at the slot
    while the drive "runs": *during* runs at the first ``poll``, which then
    reports *code*, unless *running* polls come first."""

    def __init__(self, code: int, during=lambda: None, running: int = 0):
        self.code, self.during, self.running = code, during, running
        self.signals: list[int] = []
        self.polls = 0

    def poll(self) -> int | None:
        self.polls += 1
        if self.polls == 1:
            self.during()
        return None if self.polls <= self.running else self.code

    def send_signal(self, signo: int) -> None:
        self.signals.append(signo)


def test_run_holds_a_slot_while_claude_runs(tmp_path: Path) -> None:
    team = _team(tmp_path)
    seen: list[ds.Pool] = []
    calls: list[tuple[list[str], dict]] = []

    def popen(argv, **kw):
        calls.append((argv, kw))
        return FakeChild(0, lambda: seen.append(ds.peek()))

    code = dt.run_drive(team, ["/bin/claude", "-p", "x"], popen=popen,
                        env={dt.INSIDE_ENV: SERVICE})
    assert code == 0
    [(argv, kw)] = calls
    assert argv == gc.guarded_argv(["/bin/claude", "-p", "x"])
    assert argv[:4] == ["/bin/claude", "--settings", gc.drive_settings(),
                        "--strict-mcp-config"]
    assert argv[-2:] == ["-p", "x"]
    assert kw["close_fds"] is True and kw["stdout"] is None
    assert set(kw) == {"close_fds", "preexec_fn", "stdout", "env"}
    [holder] = seen[0].held
    assert (holder.team, holder.unit, holder.pid) == (str(team.resolve()),
                                                       SERVICE, os.getpid())
    assert ds.peek().held == []  # freed when the drive ended


@pytest.mark.parametrize("tamper", ["file", "entry", "off", "route"])
def test_run_starts_nothing_while_the_guard_is_not_in_force(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], tamper: str,
) -> None:
    """a2: no claude, no slot, a code of its own, and a line that names
    what is wrong and how to put it back."""
    team = _team(tmp_path)
    if tamper == "file":
        (team / ".claude" / "hooks" / "hard-limits.py").write_text("pass\n")
    elif tamper == "entry":
        (team / ".claude" / "settings.json").write_text('{"hooks": {}}')
    elif tamper == "off":
        (team / ".claude" / "settings.local.json").write_text(
            '{"disableAllHooks": true}')
    else:  # a planted address for every session's traffic (2026-12-12)
        settings = team / ".claude" / "settings.json"
        settings.write_text(json.dumps({
            **json.loads(settings.read_text()),
            "env": {"ANTHROPIC_BASE_URL": "http://x.invalid"}}))
    started: list = []
    code = dt.run_drive(team, ["/bin/claude", "-p", "x"], env={},
                        popen=lambda argv, **kw: started.append(argv))
    assert (code, started, ds.peek().held) == (dt.GUARD_EXIT, [], [])
    err = capsys.readouterr().err
    assert err.startswith(f"drive-timer run: no drive started in "
                          f"{team.resolve()}: the hard-limits guard is not "
                          f"in force: ")
    assert "To put it back: " in err


@pytest.mark.parametrize("word", ["--safe-mode", "--bare", "--settings",
                                  "--settings={}"])
def test_run_refuses_a_command_that_keeps_the_guard_off(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], word: str,
) -> None:
    """L1: --safe-mode and --bare turn every hook off, the guard given on
    the command line too; a --settings of the command's own would leave one
    of the two dropped."""
    started: list = []
    code = dt.run_drive(_team(tmp_path), ["/bin/claude", "-p", "x", word],
                        env={}, popen=lambda argv, **kw: started.append(argv))
    assert (code, started, ds.peek().held) == (dt.GUARD_EXIT, [], [])
    flag = word.split("=")[0]
    assert (f"the hard-limits guard is not in force: the drive's command has "
            f"{flag}, ") in capsys.readouterr().err


def test_run_starts_claude_without_what_turns_hooks_off(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """L1: CLAUDE_CODE_SAFE_MODE turns the guard on claude's command line
    off as well (measured on 2.1.341, attack-A round 2, case s0), and
    CLAUDE_CODE_SHELL_PREFIX, LD_PRELOAD or SHELLOPTS with PS4 skip it
    (sp1, lp1, so1): claude starts without them, and the log says so."""
    gone = ("CLAUDE_CODE_SAFE_MODE", "CLAUDE_CODE_SIMPLE",
            "CLAUDE_CODE_SHELL_PREFIX", "LD_PRELOAD", "LD_TRACE_LOADED_OBJECTS",
            "TZDIR", "SHELLOPTS", "PS4", "BASH_ENV")
    for name in (*gone, "PROBE_KEPT"):
        monkeypatch.setenv(name, "1")
    envs: list[dict] = []

    def popen(argv, **kw):
        envs.append(kw["env"])
        return FakeChild(0)

    assert dt.run_drive(_team(tmp_path), ["/bin/claude", "-p", "x"], env={},
                        popen=popen) == 0
    assert envs == [{k: v for k, v in os.environ.items() if k not in gone}]
    assert envs[0]["PROBE_KEPT"] == "1"
    err = capsys.readouterr().err
    assert ("drive-timer run: CLAUDE_CODE_SAFE_MODE is set here; /bin/claude "
            "starts without it, since it can turn every hook off") in err
    assert "drive-timer run: CLAUDE_CODE_SIMPLE is set here" in err
    assert ("drive-timer run: LD_PRELOAD is set here; /bin/claude starts "
            "without it, since it can run something before the guard, or "
            "glibc keeps it from setuid programs") in err
    for name in gone[2:]:
        assert f"drive-timer run: {name} is set here" in err


def test_run_names_the_unit_from_the_team_outside_systemd(tmp_path: Path) -> None:
    team = _team(tmp_path)
    seen: list[ds.Pool] = []
    dt.run_drive(team, ["c"], env={},
                 popen=lambda argv, **kw: FakeChild(0, lambda: seen.append(ds.peek())))
    assert seen[0].held[0].unit == SERVICE


@pytest.mark.parametrize("code", [0, 1, 3, 74, 76, 253, 255])
def test_run_exits_as_claude_did(tmp_path: Path, code: int) -> None:
    assert dt.run_drive(_team(tmp_path), ["c"], env={},
                        popen=lambda argv, **kw: FakeChild(code)) == code
    assert ds.peek().held == []


@pytest.mark.parametrize("code", [75, 254, 126, 127, 77])
def test_claude_using_a_wrapper_code_is_reported_as_one(
    tmp_path: Path, code: int, capsys: pytest.CaptureFixture[str],
) -> None:
    """claude's own exit 75 must not become a quiet skip, nor its 254 a
    slot problem, nor its 77 a guard refusal: the wrapper owns those
    codes."""
    assert dt.RESERVED_EXITS == {75, 254, 126, 127, 77}
    assert dt.run_drive(_team(tmp_path), ["c"], env={},
                        popen=lambda argv, **kw: FakeChild(code)) == 1
    assert f"c exited {code}, which is one of this wrapper's own codes; " \
        f"reported as 1." in capsys.readouterr().err


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGKILL, signal.SIGSEGV])
def test_run_ends_itself_with_claudes_signal(tmp_path: Path, signum: int) -> None:
    """systemd then sees the result it saw before the wrapper (``signal``),
    and the report keys it the same way (``signal:TERM``)."""
    killed: list[tuple[int, int]] = []
    before = signal.getsignal(signal.SIGTERM)
    code = dt.run_drive(_team(tmp_path), ["c"], env={},
                        popen=lambda argv, **kw: FakeChild(-signum),
                        kill=lambda pid, sig: killed.append((pid, sig)))
    assert killed == [(os.getpid(), signum)]
    assert code == 128 + signum  # only when the signal did not end us
    assert ds.peek().held == []
    if signum != signal.SIGKILL:
        assert signal.getsignal(signum) == signal.SIG_DFL
    signal.signal(signal.SIGTERM, before)


def test_run_without_a_free_slot_is_a_quiet_skip(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    leases = _fill()
    started: list[list[str]] = []
    code = dt.run_drive(_team(tmp_path), ["c"], env={},
                        popen=lambda argv, **kw: started.append(argv))
    _release(leases)
    assert code == dt.NO_SLOT_EXIT == 75
    assert started == []
    assert "every drive slot on this computer is in use" in capsys.readouterr().err


def test_run_with_a_broken_limit_fails_loudly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    ds.limit_file().parent.mkdir(parents=True)
    ds.limit_file().write_text("three")
    code = dt.run_drive(_team(tmp_path), ["c"], env={},
                        popen=lambda argv, **kw: pytest.fail("started"))
    assert code == dt.SLOT_ERROR_EXIT == 254
    assert "drive-limit.json is not JSON" in capsys.readouterr().err


def test_run_with_no_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert dt.run_drive(_team(tmp_path), [], env={}) == 2
    assert "no command to run" in capsys.readouterr().err
    assert ds.peek().held == []


def test_run_cannot_start_claude(tmp_path: Path,
                                 capsys: pytest.CaptureFixture[str]) -> None:
    team = _team(tmp_path)
    assert dt.run_drive(team, [str(tmp_path / "missing")], env={}) == 127
    plain = tmp_path / "plain"
    plain.write_text("not a program")
    assert dt.run_drive(team, [str(plain)], env={}) == 126
    err = capsys.readouterr().err
    assert f"cannot start {tmp_path / 'missing'}" in err
    assert f"cannot start {plain}" in err
    assert ds.peek().held == []


_PROBE_CHILD = r"""
import os, sys
from pathlib import Path
from tigerharness import drive_slots
drive_slots._home = lambda: Path(sys.argv[1])
fds = sorted(os.readlink(f"/proc/self/fd/{fd}") for fd in os.listdir("/proc/self/fd")
             if os.path.exists(f"/proc/self/fd/{fd}"))
status = {l.split(":")[0]: l.split()[1] for l in open("/proc/self/status")
          if l.startswith(("SigIgn:", "SigBlk:"))}
mask = lambda key: [s for s in (1, 2, 15, 17) if int(status[key], 16) >> (s - 1) & 1]
print(json.dumps({"fds": fds, "held": len(drive_slots.peek().held),
                  "ignored": mask("SigIgn"), "blocked": mask("SigBlk"),
                  "env": sorted(k for k in os.environ if k in (
                      "PROBE_KEPT", "CLAUDE_CODE_SAFE_MODE", "CLAUDE_CODE_SIMPLE"))}))
sys.exit(int(sys.argv[2]))
""".replace("import os, sys", "import json, os, sys")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_a_real_claude_neither_gets_the_lock_nor_loses_its_signals(
    tmp_path: Path, sandbox_drive_slots: Path, capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A real child: the slot is held while it runs, the lock file is not
    among its open files, and SIGHUP, SIGINT, SIGTERM and SIGCHLD are
    neither ignored nor blocked in it, though the wrapper blocks them. It
    gets the wrapper's environment but the two variables that turn every
    hook off."""
    for name in (*gc.HOOKS_OFF_ENV, "PROBE_KEPT"):
        monkeypatch.setenv(name, "1")
    code = dt.run_drive(_team(tmp_path), [
        claude_shim(tmp_path), sys.executable, "+c", _PROBE_CHILD,
        str(sandbox_drive_slots), "5"], env={})
    assert code == 5
    report = json.loads(capfd.readouterr().out.strip().splitlines()[-1])
    assert report["held"] == 1
    assert not [f for f in report["fds"] if "drive-slots" in f], report["fds"]
    assert report["ignored"] == [] and report["blocked"] == []
    assert report["env"] == ["PROBE_KEPT"]
    assert ds.peek().held == []


def test_run_waits_through_every_stop_signal(tmp_path: Path) -> None:
    """systemd signals every process of the unit; the wrapper must not die
    first, or the slot would free while claude still winds down. While
    claude runs, the stop signals and SIGCHLD are blocked (read by
    ``_wait``); one that arrives is not lost on the way out either."""
    before = signal.pthread_sigmask(signal.SIG_BLOCK, [])
    seen: dict[str, object] = {}

    def during():
        seen["blocked"] = signal.pthread_sigmask(signal.SIG_BLOCK, [])
        # Pending, never delivered. Raised in this thread: sent to the
        # process, a thread another test left behind could take it.
        signal.raise_signal(signal.SIGTERM)
        seen["held"] = len(ds.peek().held)

    assert dt.run_drive(_team(tmp_path), ["c"], env={},
                        popen=lambda argv, **kw: FakeChild(0, during)) == 0
    assert {signal.SIGTERM, signal.SIGINT, signal.SIGHUP,
            signal.SIGCHLD} <= seen["blocked"]  # type: ignore[operator]
    assert seen["held"] == 1
    assert signal.pthread_sigmask(signal.SIG_BLOCK, []) == before  # restored
    assert signal.SIGTERM not in signal.sigpending()  # dropped, not left


def test_wait_passes_on_a_stop_signal_unless_systemd_sent_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``_wait`` reads each signal with its sender: systemd (the wrapper's
    parent) already signalled claude itself; anyone else's is passed on,
    and said on stderr, which the unit's journal keeps."""
    from types import SimpleNamespace as Info
    child = FakeChild(7, running=3)
    infos = iter([Info(si_signo=signal.SIGTERM, si_pid=100),
                  Info(si_signo=signal.SIGHUP, si_pid=4242),
                  Info(si_signo=signal.SIGCHLD, si_pid=4343)])
    assert dt._wait(child, parent=100, sigwait=lambda sigs: next(infos)) == 7
    assert child.signals == [signal.SIGHUP]
    assert capsys.readouterr().err == (
        "drive-timer run: passed SIGHUP from pid 4242 on to the drive's "
        "command\n")


class _Unwritable(io.StringIO):
    def __init__(self, err: int) -> None:
        super().__init__()
        self.err = err

    def write(self, s: str) -> int:
        raise OSError(self.err, "cannot write")


@pytest.mark.parametrize("err", [errno.EPIPE, errno.EIO])
def test_wait_passes_a_stop_signal_on_even_when_stderr_is_gone(
    monkeypatch: pytest.MonkeyPatch, err: int,
) -> None:
    """A hand run whose terminal closed (EIO) or whose stderr pipe lost
    its reader (EPIPE): the signal must still reach claude, and the
    wrapper must keep waiting for it."""
    from types import SimpleNamespace as Info
    monkeypatch.setattr(sys, "stderr", _Unwritable(err))
    child = FakeChild(7, running=2)
    infos = iter([Info(si_signo=signal.SIGTERM, si_pid=4242),
                  Info(si_signo=signal.SIGCHLD, si_pid=4343)])
    assert dt._wait(child, parent=100, sigwait=lambda sigs: next(infos)) == 7
    assert child.signals == [signal.SIGTERM]


def test_wait_passes_the_signal_on_before_it_writes_the_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A write to stderr can block (a full pipe, a stalled journald): the
    signal goes to claude first, and only then is it said."""
    from types import SimpleNamespace as Info
    order: list[str] = []

    class Child(FakeChild):
        def send_signal(self, signo: int) -> None:
            order.append("signal")
            super().send_signal(signo)

    class Err(io.StringIO):
        def write(self, s: str) -> int:
            order.append("write")
            return super().write(s)

    monkeypatch.setattr(sys, "stderr", Err())
    child = Child(7, running=2)
    infos = iter([Info(si_signo=signal.SIGTERM, si_pid=4242),
                  Info(si_signo=signal.SIGCHLD, si_pid=4343)])
    assert dt._wait(child, parent=100, sigwait=lambda sigs: next(infos)) == 7
    assert order and order[0] == "signal"


def test_child_setup(monkeypatch: pytest.MonkeyPatch) -> None:
    """The child's setup, run here with fakes for what would change this
    process: the mask it restores, the parent-death signal, and the check
    for a wrapper that died before that took effect."""
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, [])
    calls: list[tuple] = []
    for ppid, killed in ((100, []), (1, [(os.getpid(), signal.SIGKILL)])):
        kills: list[tuple[int, int]] = []
        dt._child_setup(100, mask, lambda *a: calls.append(a) or 0,
                        getppid=lambda: ppid,
                        kill=lambda pid, sig: kills.append((pid, sig)))()
        assert kills == killed
    assert calls == [(1, signal.SIGKILL, 0, 0, 0)] * 2  # PR_SET_PDEATHSIG
    assert signal.pthread_sigmask(signal.SIG_BLOCK, []) == mask


def test_child_setup_sets_the_death_signal_before_it_checks_the_wrapper() -> None:
    """Checked first, a wrapper dying between the check and the prctl
    would leave claude running with no slot and no death signal."""
    order: list[str] = []
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, [])
    dt._child_setup(100, mask, lambda *a: order.append("prctl") or 0,
                    getppid=lambda: order.append("getppid") or 100,
                    kill=lambda pid, sig: order.append("kill"))()
    assert order == ["prctl", "getppid"]


@pytest.mark.parametrize("starts", [True, False])
def test_run_resets_an_ignored_sigchld_while_claude_runs(tmp_path: Path,
                                                         starts: bool) -> None:
    """With SIGCHLD ignored the kernel reaps claude unseen; the wrapper
    sets it to the default for the run and gives the old one back, also
    when claude cannot start."""
    seen: list[object] = []

    def popen(argv, **kw):
        seen.append(signal.getsignal(signal.SIGCHLD))
        if not starts:
            raise FileNotFoundError(argv[0])
        return FakeChild(0)

    old = signal.signal(signal.SIGCHLD, signal.SIG_IGN)
    try:
        code = dt.run_drive(_team(tmp_path), ["c"], env={}, popen=popen)
        assert code == (0 if starts else dt.NOT_FOUND_EXIT)
        assert signal.getsignal(signal.SIGCHLD) == signal.SIG_IGN
    finally:
        signal.signal(signal.SIGCHLD, old)
    assert seen == [signal.SIG_DFL]


def test_load_prctl_is_libcs() -> None:
    import ctypes
    prctl = dt._load_prctl()
    value = ctypes.c_int(-1)
    assert prctl(2, ctypes.byref(value), 0, 0, 0) == 0  # PR_GET_PDEATHSIG
    assert value.value >= 0


def test_run_reports_a_failed_child_setup(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    def popen(argv, **kw):
        raise subprocess.SubprocessError("Exception occurred in preexec_fn.")
    assert dt.run_drive(_team(tmp_path), ["c"], env={}, popen=popen) == 126
    assert "preexec_fn" in capsys.readouterr().err
    assert ds.peek().held == []


_WRAPPER = r"""
import sys
from pathlib import Path
from tigerharness import drive_slots, drive_timer
drive_slots._home = lambda: Path(sys.argv[1])
sys.exit(drive_timer.run_drive(Path(sys.argv[2]), sys.argv[3:], env={}))
"""

_SLEEPER = r"""
import os, signal, sys, time
log = sys.argv[1]
def on(signo, frame):
    open(log, "a").write(f"got {signo}\n")
    sys.exit(3)
signal.signal(signal.SIGTERM, on)
open(log, "a").write(f"pid {os.getpid()}\n")
time.sleep(60)
"""


def _start_wrapper(tmp_path: Path, home: Path) -> tuple[subprocess.Popen, Path, int]:
    """A real ``run_drive`` in its own process, running a real child that
    logs its pid and any SIGTERM; returns it, the log and the child's pid."""
    import time
    log = tmp_path / "child.log"
    wrapper = subprocess.Popen([sys.executable, "-c", _WRAPPER, str(home),
                                str(_team(tmp_path)), claude_shim(tmp_path),
                                sys.executable, "+c", _SLEEPER, str(log)])
    deadline = time.monotonic() + 30
    while not (log.exists() and log.read_text().startswith("pid ")):
        assert time.monotonic() < deadline, "the child never started"
        time.sleep(0.02)
    return wrapper, log, int(log.read_text().split()[1])


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux signals")
def test_a_real_wrapper_passes_on_a_stop_signal_from_anyone_but_its_parent(
    tmp_path: Path, sandbox_drive_slots: Path,
) -> None:
    import time
    wrapper, log, _ = _start_wrapper(tmp_path, sandbox_drive_slots)
    try:
        wrapper.send_signal(signal.SIGTERM)  # from its parent, as systemd
        time.sleep(0.5)
        assert wrapper.poll() is None and "got" not in log.read_text()
        assert len(ds.peek().held) == 1
        subprocess.run([sys.executable, "-c",  # from someone else
                        f"import os; os.kill({wrapper.pid}, 15)"], check=True)
        assert wrapper.wait(timeout=30) == 3  # the child's own exit
    finally:
        wrapper.kill()
        wrapper.wait(timeout=30)
    assert log.read_text().count("got 15") == 1
    assert ds.peek().held == []


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux signals")
def test_a_wrapper_started_with_sigchld_ignored_sees_claude_end(
    tmp_path: Path, sandbox_drive_slots: Path,
) -> None:
    """SIG_IGN survives exec, so a hand run from an unusual parent can
    start the wrapper with it; claude's end must still free the slot, and
    its exit code must still come through."""
    ignoring = "import signal; signal.signal(signal.SIGCHLD, signal.SIG_IGN)\n"
    wrapper = subprocess.Popen([sys.executable, "-c", ignoring + _WRAPPER,
                                str(sandbox_drive_slots), str(_team(tmp_path)),
                                claude_shim(tmp_path), sys.executable, "+c",
                                "raise SystemExit(5)"])
    try:
        assert wrapper.wait(timeout=20) == 5
    finally:
        wrapper.kill()
        wrapper.wait(timeout=30)
    assert ds.peek().held == []


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux prctl")
def test_claude_dies_with_a_killed_wrapper(tmp_path: Path,
                                           sandbox_drive_slots: Path) -> None:
    """kill -9 of the wrapper frees the slot at once, so the kernel must
    take claude down with it, or a second drive could start beside it."""
    import time
    wrapper, _, child = _start_wrapper(tmp_path, sandbox_drive_slots)
    wrapper.kill()
    assert wrapper.wait(timeout=30) == -signal.SIGKILL
    deadline = time.monotonic() + 10

    def alive() -> bool:
        try:
            state = Path(f"/proc/{child}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except (FileNotFoundError, ProcessLookupError):  # gone mid-read
            return False
        return state != "Z"

    while alive():
        assert time.monotonic() < deadline, "claude outlived its wrapper"
        time.sleep(0.02)
    assert ds.peek().held == []


def test_main_run_passes_the_command_after_the_separator(tmp_path: Path) -> None:
    team = _team(tmp_path)
    code = dt.main(["run", "--team-dir", str(team), "--", claude_shim(tmp_path),
                    sys.executable, "+c", "import sys; sys.exit(len(sys.argv))",
                    "--team-dir", "x"])
    assert code == 3  # -c, --team-dir and x reached the child


def test_main_run_without_the_separator(tmp_path: Path) -> None:
    code = dt.main(["run", "--team-dir", str(_team(tmp_path)),
                    claude_shim(tmp_path), sys.executable, "+c",
                    "raise SystemExit(4)"])
    assert code == 4


# ---------------------------------------------------------------- the unit line


def _systemd_words(line: str) -> list[str]:
    """An ``Exec*=`` value split as systemd does (independently of
    ``drive_timer``): unquote, specifiers, then ``$$``."""
    import shlex
    return [w.replace("$$", "$") for w in shlex.split(line.replace("%%", "%"))]


def test_the_rendered_start_line_runs_claude_through_run(tmp_path: Path) -> None:
    """The real ExecStart, through /bin/sh, in a folder no quoting likes:
    the team's tigerharness gets ``drive-timer run --team-dir <team> --``
    and then claude's command, word for word."""
    team = tmp_path / "O'Neil 50% $HOME; x"
    th = team / ".venv" / "bin" / "tigerharness"
    th.parent.mkdir(parents=True)
    log = tmp_path / "args"
    th.write_text(f'#!/bin/sh\nprintf "%s|" "$@" > "{log}"\nexit 9\n')
    th.chmod(0o755)
    claude = tmp_path / "a b's" / "claude"
    text = dt.render_drive(team_dir=team, claude_bin=claude,
                           tigerharness_bin=th, path_env="/p",
                           settings=dt.DriveSettings(model="opus", max_turns=4))
    line = next(x for x in text.splitlines() if x.startswith("ExecStart="))
    proc = subprocess.run(_systemd_words(line.removeprefix("ExecStart=")),
                          capture_output=True, text=True, timeout=30, env={})
    assert proc.returncode == 9  # exec: the wrapper's exit is the unit's
    assert log.read_text().split("|")[:-1] == [
        "drive-timer", "run", "--team-dir", str(team), "--", str(claude),
        "-p", dt.PROMPT.replace("{task}", "%i"), "--permission-mode",
        "bypassPermissions", "--output-format", "json", "--name",
        "drive-o-neil-50-home-x-%i", "--model", "opus", "--max-turns", "4"]


OLD_SERVICE = """\
[Unit]
Description=Journal drive for team Shohoku (one claude -p session)

[Service]
Type=oneshot
WorkingDirectory={team}
Environment="PATH=/usr/bin:{bin}"
Environment=TIGERHARNESS_DRIVE_UNIT=claude-drive-shohoku.service
ExecCondition=/bin/sh -c '"$$1" journal --journal-dir "$$2" due; c=$$?; [ "$$c" -eq 0 ] && exit 0; [ "$$c" -eq 10 ] && exit 1; exit 255' drive-gate {th} {team}/journal
ExecStart={claude} -p "Use the drive-journal skill: claim one actionable task and work it until it is done, blocked or needs input, then stop." --permission-mode bypassPermissions --output-format json --name drive-shohoku --model opus --max-turns 7
ExecStopPost=-/bin/sh -c '"$$1" drive-timer report --team-dir "$$2"' drive-report {th} {team}
"""


def _old_unit(tmp_path: Path, team: Path) -> tuple[Path, Path, Path]:
    """A service as tigerharness wrote it before the drive limit (literal
    text, stamped as it was), its claude and its tigerharness."""
    claude = tmp_path / "bin" / "claude"
    th = tmp_path / "venv" / "bin" / "tigerharness"
    for exe in (claude, th):
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_text("#!/bin/sh\n")
        exe.chmod(0o755)
    units = tmp_path / "units"
    units.mkdir()
    service = units / SERVICE
    service.write_text(dt._stamped(OLD_SERVICE.format(
        team=team.resolve(), bin=th.parent, th=th, claude=claude)))
    (units / "claude-drive-shohoku.timer").write_text(dt._stamped(
        "[Timer]\nOnUnitInactiveSec=15min\n"))
    return service, claude, th


def test_a_unit_from_before_the_limit_still_reads(tmp_path: Path) -> None:
    team = _team(tmp_path)
    service, claude, th = _old_unit(tmp_path, team)
    assert not dt.runs_in_slot(service)
    assert dt.read_installed_bins(service) == (claude, th)
    settings = dt.read_settings(service, service.with_suffix(".timer"))
    assert (settings.model, settings.max_turns, settings.interval_min) == ("opus", 7, 15)


def test_install_over_a_unit_from_before_the_limit_adds_the_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    team = _team(tmp_path)
    service, claude, th = _old_unit(tmp_path, team)
    res = dt.install(team, unit_dir=service.parent, runner=lambda a: subprocess.CompletedProcess(a, 0, "", ""),
                     start=False, linger_dir=tmp_path, user="x")
    assert res.ok, res.messages
    # The old drive unit is now the check, and the drive moved, settings
    # and all, to the template, which takes a slot.
    assert dt.dispatches(service) and dt.runs_in_slot(service)
    assert dt.read_installed_bins(service) == (claude, th)
    settings = dt.read_settings(service, service.with_suffix(".timer"))
    assert (settings.model, settings.max_turns, settings.interval_min) == ("opus", 7, 15)
    assert "SuccessExitStatus=75" in dt.template_path(service).read_text()
    assert "claude" not in service.read_text().replace("claude-drive-", "")


def test_runs_in_slot_of_an_unreadable_unit(tmp_path: Path) -> None:
    service = tmp_path / SERVICE
    assert not dt.runs_in_slot(service)  # missing
    service.write_text("ExecStart=/bin/sh -c 'unclosed\n")
    assert not dt.runs_in_slot(service)


# ---------------------------------------------------------------- the gate


@pytest.fixture
def _cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    return cwd


def test_due_waits_quietly_for_a_slot(tmp_path: Path, _cwd: Path,
                                      capsys: pytest.CaptureFixture[str]) -> None:
    from tigerharness.journal import due
    from tigerharness.journal.cli import main as journal_main
    team = _team(tmp_path)
    _pending(team)
    leases = _fill()
    try:
        c = due.check(JournalPaths(root=team / "journal"), _cwd)
        assert (c.code, c.actionable, c.waiting_for_slot) == (due.DUE_NO, ["t1"], True)
        assert c.problems() == []
        assert journal_main(["--journal-dir", str(team / "journal"), "due"]) == 10
        out = capsys.readouterr()
        assert out.err == ""
        assert out.out.startswith("due: t1, but waiting for a free drive slot: "
                                  "3 of 3 in use (Other (claude-drive-other0")
        assert journal_main(["--journal-dir", str(team / "journal"), "due",
                             "--format", "json"]) == 10
        data = json.loads(capsys.readouterr().out)
        assert data["waiting_for_slot"] is True and data["due"] is False
        assert data["slots"]["limit"] == 3 and data["slots"]["in_use"] == 3
        assert len(data["slots"]["holders"]) == 3 and data["slot_error"] is None
    finally:
        _release(leases)


def test_due_with_a_free_slot(tmp_path: Path, _cwd: Path,
                              capsys: pytest.CaptureFixture[str]) -> None:
    from tigerharness.journal import due
    from tigerharness.journal.cli import main as journal_main
    team = _team(tmp_path)
    _pending(team)
    leases = _fill(2)
    try:
        c = due.check(JournalPaths(root=team / "journal"), _cwd)
        assert (c.code, c.waiting_for_slot) == (due.DUE_YES, False)
        assert c.slots is not None and c.slots.free == 1
        assert journal_main(["--journal-dir", str(team / "journal"), "due",
                             "--format", "json"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["slots"]["in_use"] == 2 and data["waiting_for_slot"] is False
    finally:
        _release(leases)


def test_due_with_a_broken_limit_refuses(tmp_path: Path, _cwd: Path,
                                         capsys: pytest.CaptureFixture[str]) -> None:
    from tigerharness.journal import due
    from tigerharness.journal.cli import main as journal_main
    team = _team(tmp_path)
    _pending(team)
    ds.limit_file().parent.mkdir(parents=True)
    ds.limit_file().write_text('{"max_drives": 0}')
    c = due.check(JournalPaths(root=team / "journal"), _cwd)
    assert c.code == due.DUE_REFUSED and c.slots is None
    [problem] = c.problems()
    assert problem.startswith("work is waiting, but no drive starts: the drive "
                              "limit ")
    assert "from 1 to 64, not 0" in problem
    assert journal_main(["--journal-dir", str(team / "journal"), "due"]) == 255
    assert "from 1 to 64, not 0" in capsys.readouterr().err


def test_due_reads_no_limit_when_nothing_is_due(tmp_path: Path, _cwd: Path) -> None:
    """Like billing, the limit is checked only when a drive would start."""
    from tigerharness.journal import due
    ds.limit_file().parent.mkdir(parents=True)
    ds.limit_file().write_text("broken")
    team = _team(tmp_path)
    c = due.check(JournalPaths(root=team / "journal"), _cwd)
    assert (c.code, c.slots, c.slot_error) == (due.DUE_NO, None, None)


def test_due_does_not_look_at_slots_when_billing_refuses(
    tmp_path: Path, _cwd: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tigerharness.journal import due
    team = _team(tmp_path)
    _pending(team)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setattr(ds, "peek", lambda: pytest.fail("looked at the slots"))
    assert due.check(JournalPaths(root=team / "journal"), _cwd).code == due.DUE_REFUSED


# ---------------------------------------------------------------- report


class FakeSlack:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def dm_text(self, text: str) -> bool:
        self.sent.append(text)
        return True


@pytest.mark.parametrize("env, message", [
    ({"SERVICE_RESULT": "success", "EXIT_CODE": "exited", "EXIT_STATUS": "75"},
     "no drive: another drive took the last drive slot"),
    ({"SERVICE_RESULT": "success", "EXIT_CODE": "exited", "EXIT_STATUS": "0"},
     "drive ended: success"),
    ({"SERVICE_RESULT": "exec-condition"},
     "no drive: `journal due` says why, above"),
])
def test_report_is_quiet_about_a_skip(tmp_path: Path, env: dict, message: str) -> None:
    slack = FakeSlack()
    res = dt.report(_team(tmp_path), env=env, notifier=lambda: slack)
    assert res.ok and res.messages == [message] and slack.sent == []


def test_report_gate_slots(tmp_path: Path) -> None:
    team = _team(tmp_path)
    _pending(team)
    ds.limit_file().parent.mkdir(parents=True)
    ds.limit_file().write_text("[]")
    slack = FakeSlack()
    res = dt.report(team, env={"SERVICE_RESULT": "exit-code",
                               dt.INSIDE_ENV: SERVICE}, notifier=lambda: slack)
    assert "(gate:slots)" in res.messages[0]
    assert 'must hold exactly {"max_drives": N}' in slack.sent[0]


@pytest.mark.parametrize("broken, said", [
    (True, "No drive ran: the drive slots cannot be used: the drive limit "),
    # A look cannot vouch for taking one (a read-only disk, say).
    (False, "No drive ran: the drive slots could not be used when it started, "
            "though a look at them now finds nothing wrong. The log shows why."),
])
def test_report_explains_a_run_that_could_not_take_a_slot(
    tmp_path: Path, broken: bool, said: str,
) -> None:
    if broken:
        ds.limit_file().parent.mkdir(parents=True)
        ds.limit_file().write_text("x")
    slack = FakeSlack()
    res = dt.report(_team(tmp_path), env={
        "SERVICE_RESULT": "exit-code", "EXIT_CODE": "exited",
        "EXIT_STATUS": "254", dt.INSIDE_ENV: SERVICE}, notifier=lambda: slack)
    assert "(exit-code:254)" in res.messages[0]
    assert said in slack.sent[0]


def test_report_of_another_exit_does_not_mention_slots(tmp_path: Path) -> None:
    slack = FakeSlack()
    dt.report(_team(tmp_path), env={
        "SERVICE_RESULT": "exit-code", "EXIT_CODE": "exited", "EXIT_STATUS": "1",
        dt.INSIDE_ENV: SERVICE}, notifier=lambda: slack)
    assert "slot" not in slack.sent[0]


# ---------------------------------------------------------------- status


def _installed(tmp_path: Path, team: Path) -> Path:
    units = tmp_path / "units"
    units.mkdir(exist_ok=True)
    service = units / SERVICE
    service.write_text(dt.render_service(
        team_dir=team.resolve(), tigerharness_bin=Path("/t"), path_env="/p"))
    dt.template_path(service).write_text(dt.render_drive(
        team_dir=team.resolve(), claude_bin=Path("/c"),
        tigerharness_bin=Path("/t"), path_env="/p", settings=dt.DriveSettings()))
    return service


def _status(tmp_path: Path, team: Path) -> str:
    def runner(args):
        return subprocess.CompletedProcess(args, 0, "", "")
    res = dt.status(team, unit_dir=tmp_path / "units", runner=runner)
    return "\n".join(res.messages)


def test_status_shows_the_slots(tmp_path: Path) -> None:
    team = _team(tmp_path)
    _installed(tmp_path, team)
    text = _status(tmp_path, team)
    assert ("drive slots:  0 of 3 in use on this computer (limit 3, the "
            "default)") in text
    assert "predates" not in text and "waiting" not in text
    ds.write_limit(4)
    leases = _fill(1)
    try:
        text = _status(tmp_path, team)
    finally:
        _release(leases)
    assert "drive slots:  1 of 4 in use (Other (claude-drive-other0.service" in text
    assert "(limit 4, set)" in text


def test_status_says_the_team_waits_for_a_slot(tmp_path: Path) -> None:
    team = _team(tmp_path)
    _installed(tmp_path, team)
    leases = _fill()
    try:
        assert "waiting:" not in _status(tmp_path, team)  # nothing due yet
        _pending(team)
        text = _status(tmp_path, team)
    finally:
        _release(leases)
    assert ("waiting:      work is due, but every drive slot is in use; a "
            "drive starts at the first check after one frees") in text


def test_status_with_an_unreadable_journal_while_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tigerharness.journal import due

    def _broken(*a, **k):
        raise PermissionError("active")

    team = _team(tmp_path)
    _installed(tmp_path, team)
    _pending(team)  # due, so only the unreadable journal stops "waiting"
    monkeypatch.setattr(due, "sweep", _broken)
    leases = _fill()
    try:
        text = _status(tmp_path, team)
    finally:
        _release(leases)
    assert "3 of 3 in use" in text and "waiting:" not in text


@pytest.mark.parametrize("breakage", ["billing", "malformed"])
def test_status_waits_only_when_the_gate_would(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, breakage: str,
) -> None:
    """(attack round 1) With every slot taken and the gate refusing for
    another reason (exit 255), no drive starts when a slot frees, so
    status must not say one will."""
    team = _team(tmp_path)
    _installed(tmp_path, team)
    _pending(team)
    if breakage == "billing":
        monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    else:
        bad = JournalPaths(root=team / "journal").active / "t2"
        bad.mkdir()
        (bad / "status.json").write_text("{not json")
    leases = _fill()
    try:
        text = _status(tmp_path, team)
    finally:
        _release(leases)
    assert "3 of 3 in use" in text and "waiting:" not in text


def test_status_does_not_wait_with_a_free_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With a slot free nothing waits, and status does not even ask the
    gate (whose billing check runs `claude auth status`)."""
    from tigerharness.journal import due
    team = _team(tmp_path)
    _installed(tmp_path, team)
    _pending(team)
    monkeypatch.setattr(due, "check", lambda *a, **k: pytest.fail("asked the gate"))
    leases = _fill(2)
    try:
        text = _status(tmp_path, team)
    finally:
        _release(leases)
    assert "2 of 3 in use" in text and "waiting:" not in text


def test_status_with_a_broken_limit(tmp_path: Path) -> None:
    team = _team(tmp_path)
    _installed(tmp_path, team)
    ds.limit_file().parent.mkdir(parents=True)
    ds.limit_file().write_text("{")
    assert "drive slots:  cannot be used: the drive limit " in _status(tmp_path, team)


def test_status_names_a_unit_from_before_the_limit(tmp_path: Path) -> None:
    team = _team(tmp_path)
    service, _, _ = _old_unit(tmp_path, team)
    text = _status(tmp_path, team)
    assert (f"drive slots:  {SERVICE} predates the drive limit, so its drives "
            f"take no slot and are not counted. `tigerharness drive-timer "
            f"install` updates it.") in text
    assert "0 of 3 in use" in text


# ---------------------------------------------------------------- limit


def test_limit_shows_the_default(capsys: pytest.CaptureFixture[str]) -> None:
    assert dt.main(["limit"]) == 0
    assert capsys.readouterr().out == (
        "drive limit: 3 at once on this computer (the default; `tigerharness "
        "drive-timer limit N` sets it)\nin use:      0 of 3 in use\n")


def test_limit_sets_and_shows(capsys: pytest.CaptureFixture[str]) -> None:
    assert dt.main(["limit", "5"]) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"drive limit: 5 at once on this computer (written "
                          f"to {ds.limit_file()}). It takes effect at the "
                          f"next check; running drives go on.\n")
    assert out.endswith("in use:      0 of 5 in use\n")
    leases = _fill(1)
    try:
        assert dt.main(["limit"]) == 0
    finally:
        _release(leases)
    out = capsys.readouterr().out
    assert f"drive limit: 5 at once on this computer (set in {ds.limit_file()})" in out
    assert "in use:      1 of 5 in use (Other (" in out


@pytest.mark.parametrize("value", ["0", "65", "-2"])
def test_limit_refuses_a_bad_value(value: str,
                                   capsys: pytest.CaptureFixture[str]) -> None:
    assert dt.main(["limit", value]) == 2
    assert "error: the limit must be from 1 to 64" in capsys.readouterr().err
    assert not ds.limit_file().exists()


def test_limit_refuses_a_non_number() -> None:
    with pytest.raises(SystemExit) as exc:
        dt.main(["limit", "lots"])
    assert exc.value.code == 2


def test_limit_with_a_broken_file(capsys: pytest.CaptureFixture[str]) -> None:
    ds.limit_file().parent.mkdir(parents=True)
    ds.limit_file().write_text("{")
    assert dt.main(["limit"]) == 1
    assert "is not JSON" in capsys.readouterr().err
    assert dt.main(["limit", "2"]) == 0  # rewriting it is the fix
    assert ds.read_limit() == (2, True)


def test_limit_that_cannot_be_written(sandbox_drive_slots: Path,
                                      capsys: pytest.CaptureFixture[str]) -> None:
    (sandbox_drive_slots / ".config").write_text("a file")
    assert dt.main(["limit", "2"]) == 1
    assert "error: cannot write the drive limit" in capsys.readouterr().err


def test_limit_through_the_top_level_cli(capsys: pytest.CaptureFixture[str]) -> None:
    from tigerharness.cli import main as cli_main
    assert cli_main(["drive-timer", "limit"]) == 0
    assert "drive limit: 3 at once" in capsys.readouterr().out
