"""A runaway drive stays in its own unit: the memory and process limits
the drive timer writes into its units, and what the report says when a
limit stops one."""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_drive_timer import (
    SERVICE, TEMPLATE, FakeSlack, Recorder, _drive_end, _install, _task, _team,
)
from tigerharness import drive_timer as dt


def _service_lines(text: str) -> list[str]:
    """The lines of *text*'s ``[Service]`` section."""
    lines = text.splitlines()
    return lines[lines.index("[Service]") + 1:]


DRIVE = ["MemoryMax=75%", "MemorySwapMax=0", "TasksMax=512",
         "OOMScoreAdjust=500", "OOMPolicy=stop"]
CHECK = ["MemoryMax=512M", "MemorySwapMax=0", "TasksMax=64"]


def test_a_drive_has_its_limits(tmp_path: Path) -> None:
    """Each limit once, in [Service], beside the four-hour cap; no swap,
    or a runaway fills the swap first."""
    text = dt.render_drive(
        team_dir=tmp_path / "Shohoku", claude_bin=Path("/c/claude"),
        tigerharness_bin=Path("/v/bin/tigerharness"), path_env="/p",
        settings=dt.DriveSettings())
    lines = _service_lines(text)
    at = lines.index("RuntimeMaxSec=4h")
    assert lines[at + 6:at + 11] == DRIVE
    for line in DRIVE:
        assert text.splitlines().count(line) == 1
    # A share of the memory fits any computer; a swap share does not
    # (systemd 262 reads it as a share of the memory).
    assert "MemoryMax=75%" in lines and "MemorySwapMax=0" in lines
    assert "docs/drive-timer.md" in lines[at + 5]


def test_the_check_has_small_limits_of_its_own(tmp_path: Path) -> None:
    text = dt.render_service(
        team_dir=tmp_path / "Shohoku",
        tigerharness_bin=Path("/v/bin/tigerharness"), path_env="/p")
    lines = _service_lines(text)
    at = lines.index("TimeoutStartSec=4h")
    assert lines[at + 4:at + 7] == CHECK
    # Not a drive's: the check never raises its own OOM score.
    assert "OOMScoreAdjust" not in text and "75%" not in text


def test_the_limits_are_the_constants() -> None:
    """One home for each number: the unit lines come from the constants."""
    assert [f"{k}={v}" for k, v in dt.DRIVE_LIMITS] == DRIVE
    assert [f"{k}={v}" for k, v in dt.CHECK_LIMITS] == CHECK


def test_a_refresh_brings_the_limits_to_an_installed_team(
    tmp_path: Path, linux: None,
) -> None:
    """An installed team's units, rendered before the limits, get them from
    ``init --refresh`` (which develop.py runs after each landing): nobody
    edits a config file, and the reload applies them to running drives."""
    team = _team(tmp_path)
    assert _install(tmp_path, team).ok
    units = tmp_path / "units"
    for name in (SERVICE, TEMPLATE):
        body = (units / name).read_text().partition("\n")[2]
        old = "\n".join(line for line in body.splitlines()
                        if line not in DRIVE + CHECK) + "\n"
        assert old != body
        (units / name).write_text(dt._stamped(old))
    run = Recorder()
    res = _install(tmp_path, team, run, start=False, refresh=True)
    assert res.ok and res.changed
    assert set(DRIVE) <= set((units / TEMPLATE).read_text().splitlines())
    assert set(CHECK) <= set((units / SERVICE).read_text().splitlines())
    # A reload, and nothing started or stopped.
    assert run.calls == [["daemon-reload"]]


@pytest.fixture
def linux(monkeypatch: pytest.MonkeyPatch) -> None:
    from tigerharness import remote_control as rc

    monkeypatch.setattr(rc, "_is_linux", lambda: True)


# ------------------------------------------------- what the report says


def _cgroup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *,
            oom: str = "1", limit: str = "12530352128",
            group: str = "/user.slice/app.slice/claude-drive-x@t1.service",
            events: str | None = None, pids_hit: str = "0",
            pids_max: str = "512", pids_peak: str | None = None) -> Path:
    """Fake ``/proc/self/cgroup`` and the unit's group under a fake
    ``/sys/fs/cgroup``, as the kernel shows them (systemd 262, 6.18)."""
    proc = tmp_path / "proc-cgroup"
    proc.write_text(f"0::{group}\n")
    root = tmp_path / "cgroup"
    folder = root.joinpath(*filter(None, group.split("/")))
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "memory.events").write_text(
        events if events is not None else
        f"low 0\nhigh 0\nmax 37\noom {oom}\noom_kill 1\noom_group_kill 0\n")
    (folder / "memory.max").write_text(f"{limit}\n")
    (folder / "pids.events").write_text(f"max {pids_hit}\n")
    (folder / "pids.max").write_text(f"{pids_max}\n")
    # A refusal by its own limit: the peak reached it.
    (folder / "pids.peak").write_text(
        f"{pids_peak if pids_peak is not None else pids_max}\n")
    monkeypatch.setattr(dt, "PROC_CGROUP", proc)
    monkeypatch.setattr(dt, "CGROUP_ROOT", root)
    return folder


OWN = ("It used all the memory a drive may have (11.7 GiB), so the computer "
       "stopped it; nothing else was touched.")
COMPUTER = ("The computer as a whole ran out of memory, so other programs may "
            "have been stopped too.")
UNKNOWN = ("It ran out of memory: its own limit or the computer's (the "
           "kernel's log says which: `journalctl -k -g 'out of memory'`).")
OOM = {"SERVICE_RESULT": "oom-kill", "EXIT_CODE": "exited",
       "EXIT_STATUS": "143"}


@pytest.mark.parametrize("state, after", [
    ("in_progress", "The task is not finished. A later drive resumes it."),
    ("blocked", "The task is blocked."),
])
def test_a_drive_its_limit_stopped_is_told_in_plain_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str, after: str,
) -> None:
    """The Operator's note and the unit's log say the drive used all the
    memory it may have, that nothing else was touched, and whether its
    task goes on (as after any crash)."""
    _cgroup(tmp_path, monkeypatch)
    team = _team(tmp_path)
    _task(team, state=state, title="Fuzz the guard")
    slack = FakeSlack()
    res = dt.report(team, env=_drive_end("t1", **OOM), notifier=lambda: slack)
    assert slack.sent == [
        "Shohoku: a drive failed: Fuzz the guard\n"
        f"Failed (out of memory). {after} {OWN}\n"
        "Logs: `journalctl --user -u claude-drive-shohoku@t1 -n 50`"]
    assert res.ok and res.messages[0] == f"out of memory: {OWN}"
    assert res.messages[1] == ("drive failed (oom-kill:143:t1); the Operator "
                               "was told")


def test_a_check_its_limit_stopped_says_its_own_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_drive_timer import _write_units

    _cgroup(tmp_path, monkeypatch, limit=str(512 * 2**20))
    team = _team(tmp_path)
    _write_units(dt.rc.default_unit_dir() / SERVICE, team_dir=team,
                 claude_bin=Path("/c"), tigerharness_bin=Path("/t"))
    slack = FakeSlack()
    res = dt.report(team, env={**OOM, "TIGERHARNESS_DRIVE_UNIT": SERVICE},
                    notifier=lambda: slack)
    assert res.ok and len(slack.sent) == 1
    assert slack.sent[0].splitlines()[0] == (
        "Shohoku: some work may not have started, because the check for work "
        "did not end cleanly (result oom-kill, exit 143). It used all the "
        "memory the check may have (512 MiB), so the computer stopped it; "
        "nothing else was touched.")


def test_when_the_computer_ran_out_the_note_says_others_may_be_hit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _cgroup(tmp_path, monkeypatch, oom="0")
    team = _team(tmp_path)
    _task(team)
    slack = FakeSlack()
    dt.report(team, env=_drive_end("t1", **OOM), notifier=lambda: slack)
    assert slack.sent[0].splitlines()[1].endswith(f"resumes it. {COMPUTER}")


@pytest.mark.parametrize("oom, limit, said", [
    ("1", "12530352128", (True, "11.7 GiB")),
    ("3", str(2**30), (True, "1.0 GiB")),
    ("1", str(512 * 2**20), (True, "512 MiB")),
    ("1", "max", (True, "")),  # no limit of its own: no size to give
    ("0", "12530352128", (False, "11.7 GiB")),
])
def test_the_units_own_counters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, oom: str, limit: str,
    said: tuple[bool, str],
) -> None:
    _cgroup(tmp_path, monkeypatch, oom=oom, limit=limit)
    assert dt._own_memory() == said


def test_a_limit_of_its_own_with_no_size_is_said_without_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _cgroup(tmp_path, monkeypatch, limit="max")
    assert dt._memory_words("a drive") == (
        "It used all the memory a drive may have, so the computer stopped "
        "it; nothing else was touched.")


@pytest.mark.parametrize("how", [
    "no proc file", "cgroup v1", "relative", "climbs out", "nul", "no events",
    "no oom line", "odd line", "not a number", "no max", "not ascii",
])
def test_counters_that_cannot_be_read_say_either(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str,
) -> None:
    """Whatever cannot be read leaves the note saying where to look, never
    a guess, and never an error that stops the report."""
    folder = _cgroup(tmp_path, monkeypatch)
    proc = dt.PROC_CGROUP
    # Where a reader that took a wrong line would look: counters that
    # would pass are planted there, so only refusing the line passes.
    for wrong in ("", "user.slice/x.service", "evil"):
        _cgroup(tmp_path, monkeypatch, group=f"/{wrong}")
    proc.write_text(f"0::/{folder.relative_to(dt.CGROUP_ROOT)}\n")
    if how == "no proc file":
        proc.unlink()
    elif how == "cgroup v1":
        proc.write_text("12:memory:/user.slice\n1:name=systemd:/x\n")
    elif how == "relative":
        proc.write_text("0::user.slice/x.service\n")
    elif how == "climbs out":
        proc.write_text("0::/user.slice/../evil\n")
    elif how == "nul":
        proc.write_bytes(b"0::/user.slice/x\x00y\n")
    elif how == "no events":
        (folder / "memory.events").unlink()
    elif how == "no oom line":
        (folder / "memory.events").write_text("low 0\nmax 3\n")
    elif how == "odd line":
        (folder / "memory.events").write_text("oom\n")
    elif how == "not a number":
        (folder / "memory.events").write_text("oom many\n")
    elif how == "no max":
        (folder / "memory.max").unlink()
    else:
        (folder / "memory.events").write_bytes("oom 1\nh\u00e9 0\n".encode())
    assert dt._own_memory() is None
    assert dt._memory_words("a drive") == UNKNOWN


def test_a_big_kernel_file_is_read_only_in_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What lies past the bound is never read: a counter there is not
    seen, while one inside it is."""
    folder = _cgroup(tmp_path, monkeypatch)
    pad = "x 0\n" * dt._CGROUP_READ_MAX
    (folder / "memory.events").write_text(pad + "oom 1\n")
    assert dt._own_memory() is None
    (folder / "memory.events").write_text("oom 1\n" + pad)
    assert dt._own_memory() == (True, "11.7 GiB")


@pytest.mark.parametrize("kind", ["exit-code", "timeout", "signal", "core-dump"])
def test_only_an_out_of_memory_end_reads_the_counters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    _cgroup(tmp_path, monkeypatch)
    team = _team(tmp_path)
    _task(team)
    slack = FakeSlack()
    res = dt.report(team, env=_drive_end("t1", SERVICE_RESULT=kind),
                    notifier=lambda: slack)
    assert "memory" not in slack.sent[0]
    assert not any(m.startswith("out of memory") for m in res.messages)


# ------------------------------------------------- the process limit


TASKS = ("It reached the most processes a drive may have (512), so new ones "
         "could not start.")


@pytest.mark.parametrize("env", [
    {}, {"SERVICE_RESULT": "timeout", "EXIT_CODE": "killed"},
    {"SERVICE_RESULT": "signal", "EXIT_CODE": "killed", "EXIT_STATUS": "KILL"},
])
def test_a_failed_drive_that_reached_its_process_limit_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env: dict[str, str],
) -> None:
    """Nothing is stopped at the process limit, so the drive fails some
    other way (a hang until its time is up, say); the note says why."""
    _cgroup(tmp_path, monkeypatch, oom="0", pids_hit="165")
    team = _team(tmp_path)
    _task(team)
    slack = FakeSlack()
    res = dt.report(team, env=_drive_end("t1", **env), notifier=lambda: slack)
    ending = slack.sent[0].splitlines()[1]
    assert ending.endswith(f"A later drive resumes it. {TASKS}")
    assert "memory" not in ending
    assert res.messages[0] == f"process limit: {TASKS}"


def test_both_limits_both_said_memory_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _cgroup(tmp_path, monkeypatch, pids_hit="3")
    team = _team(tmp_path)
    _task(team)
    slack = FakeSlack()
    res = dt.report(team, env=_drive_end("t1", **OOM), notifier=lambda: slack)
    assert slack.sent[0].splitlines()[1].endswith(
        f"A later drive resumes it. {OWN} {TASKS}")
    assert res.messages[:2] == [f"out of memory: {OWN}",
                                f"process limit: {TASKS}"]


def test_a_check_that_reached_its_process_limit_says_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_drive_timer import _write_units

    _cgroup(tmp_path, monkeypatch, oom="0", pids_hit="1", pids_max="64")
    team = _team(tmp_path)
    _write_units(dt.rc.default_unit_dir() / SERVICE, team_dir=team,
                 claude_bin=Path("/c"), tigerharness_bin=Path("/t"))
    slack = FakeSlack()
    dt.report(team, env={"SERVICE_RESULT": "exit-code", "EXIT_CODE": "exited",
                         "EXIT_STATUS": "1", "TIGERHARNESS_DRIVE_UNIT": SERVICE},
              notifier=lambda: slack)
    assert slack.sent[0].splitlines()[0].endswith(
        "(result exit-code, exit 1). It reached the most processes the check "
        "may have (64), so new ones could not start.")


ABOVE = ("At some point new processes could not start in it (its own "
         "process limit, or one above it).")


@pytest.mark.parametrize("how, said", [
    ("not reached", ""),
    ("own limit", TASKS),
    # A refusal the drive's own limit cannot have made, or cannot be
    # shown to have: before Linux 6.13 its count takes in those by a limit
    # above it (review 2).
    ("peak below its limit", ABOVE),
    ("no limit of its own", ABOVE),
    ("no pids.peak", ABOVE),
    ("pids.peak not a number", ABOVE),
    ("no events", ""), ("no max line", ""), ("not a number", ""),
    ("a longer key first", ""),
    ("no group", ""), ("no pids.max", ""),
])
def test_the_process_counters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str, said: str,
) -> None:
    folder = _cgroup(
        tmp_path, monkeypatch, pids_hit="0" if how == "not reached" else "2",
        pids_max="max" if how == "no limit of its own" else "512",
        pids_peak="511" if how == "peak below its limit" else None)
    if how == "no pids.peak":
        (folder / "pids.peak").unlink()
    elif how == "pids.peak not a number":
        (folder / "pids.peak").write_text("many\n")
    elif how == "no events":
        (folder / "pids.events").unlink()
    elif how == "no max line":
        (folder / "pids.events").write_text("maxed 2\n")
    elif how == "not a number":
        (folder / "pids.events").write_text("max lots\n")
    elif how == "a longer key first":  # only the key itself counts
        (folder / "pids.events").write_text("maxy 3\nmax 0\n")
    elif how == "no group":
        dt.PROC_CGROUP.write_text("0::relative\n")
    elif how == "no pids.max":
        (folder / "pids.max").unlink()
    assert dt._tasks_words("a drive") == said


def test_a_drive_that_ended_well_says_nothing_of_its_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _cgroup(tmp_path, monkeypatch, pids_hit="9")
    team = _team(tmp_path)
    _task(team)
    slack = FakeSlack()
    res = dt.report(team, env=_drive_end("t1", SERVICE_RESULT="success",
                                         EXIT_STATUS="0"),
                    notifier=lambda: slack)
    assert slack.sent == [] and not any("limit" in m for m in res.messages)
