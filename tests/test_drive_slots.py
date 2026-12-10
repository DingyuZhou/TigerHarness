"""The machine-wide drive limit and its slots (:mod:`tigerharness.drive_slots`).

Every test runs against the per-test home ``sandbox_drive_slots`` gives
(``tests/conftest.py``), never the real ``~/.config`` or ``~/.local/state``.
The race and crash tests use real processes and real ``flock`` locks:
those are the two properties the brief asks to prove, and a fake lock
would prove nothing about them.
"""
from __future__ import annotations

import errno
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tigerharness import drive_slots as ds

#: Taken at import, before the autouse sandbox replaces it in each test.
_REAL_HOME = ds._home
TEAM = Path("/teams/Shohoku")
UNIT = "claude-drive-shohoku.service"


def _set_limit(home: Path, value: object) -> Path:
    path = home / ".config" / "tigerharness" / "drive-limit.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"max_drives": value}))
    return path


# ---------------------------------------------------------------- the limit


def test_paths_live_under_the_home(sandbox_drive_slots: Path) -> None:
    assert ds.limit_file() == (sandbox_drive_slots / ".config" / "tigerharness"
                               / "drive-limit.json")
    assert ds.slot_dir() == (sandbox_drive_slots / ".local" / "state"
                             / "tigerharness" / "drive-slots")


def test_real_home_is_the_users() -> None:
    """The function the sandbox replaces: the user's home, so every team's
    units (and a shell) find the same file whatever XDG says."""
    assert _REAL_HOME() == Path.home()


def test_no_file_is_the_default(sandbox_drive_slots: Path) -> None:
    assert ds.read_limit() == (ds.DEFAULT_MAX_DRIVES, False) == (3, False)


def test_write_then_read(sandbox_drive_slots: Path) -> None:
    path = ds.write_limit(5)
    assert path == ds.limit_file()
    assert json.loads(path.read_text()) == {"max_drives": 5}
    assert ds.read_limit() == (5, True)
    assert [p.name for p in path.parent.iterdir()] == [path.name]  # no tmp left


@pytest.mark.parametrize("value", [1, 64])
def test_limit_bounds_are_accepted(sandbox_drive_slots: Path, value: int) -> None:
    ds.write_limit(value)
    assert ds.read_limit() == (value, True)


@pytest.mark.parametrize("value, why", [
    (0, "from 1 to 64, not 0"), (65, "from 1 to 64, not 65"), (-1, "not -1"),
    (True, "whole number, not True"), ("3", "whole number, not '3'"),
    (2.0, "whole number, not 2.0"), (None, "whole number, not None"),
])
def test_bad_limit_values(sandbox_drive_slots: Path, value: object, why: str) -> None:
    with pytest.raises(ValueError, match=why):
        ds.write_limit(value)  # type: ignore[arg-type]
    assert not ds.limit_file().exists()
    path = _set_limit(sandbox_drive_slots, value)
    with pytest.raises(ds.SlotError) as exc:
        ds.read_limit()
    assert str(path) in str(exc.value) and why in str(exc.value)
    assert "drive-timer limit N" in str(exc.value)


@pytest.mark.parametrize("content, why", [
    ("{not json", "is not JSON"),
    ("[3]", 'must hold exactly {"max_drives": N}'),
    ("{}", 'must hold exactly {"max_drives": N}'),
    ('{"max_drive": 3}', 'must hold exactly {"max_drives": N}'),
    ('{"max_drives": 3, "extra": 1}', 'must hold exactly {"max_drives": N}'),
    ("", "is not JSON"),
])
def test_malformed_file_is_an_error_not_the_default(
    sandbox_drive_slots: Path, content: str, why: str,
) -> None:
    path = ds.limit_file()
    path.parent.mkdir(parents=True)
    path.write_text(content)
    with pytest.raises(ds.SlotError, match="drive-timer limit N") as exc:
        ds.read_limit()
    assert why in str(exc.value) and str(path) in str(exc.value)


def test_unreadable_file_is_an_error(sandbox_drive_slots: Path) -> None:
    ds.limit_file().mkdir(parents=True)  # a folder where the file goes
    with pytest.raises(ds.SlotError, match="cannot read the drive limit"):
        ds.read_limit()


def test_undecodable_file_is_an_error(sandbox_drive_slots: Path) -> None:
    ds.limit_file().parent.mkdir(parents=True)
    ds.limit_file().write_bytes(b'{"max_drives": \xff}')
    with pytest.raises(ds.SlotError, match="cannot read the drive limit"):
        ds.read_limit()


# ---------------------------------------------------------------- the pool


def test_peek_with_no_folder_creates_nothing(sandbox_drive_slots: Path) -> None:
    pool = ds.peek()
    assert (pool.limit, pool.from_file, pool.held, pool.free) == (3, False, [], 3)
    assert pool.describe() == "0 of 3 in use"
    assert list(sandbox_drive_slots.iterdir()) == []


def test_take_records_the_holder_and_peek_sees_it(sandbox_drive_slots: Path) -> None:
    with ds.take(TEAM, UNIT) as lease:
        assert lease.slot == 0
        assert oct(ds.slot_dir().stat().st_mode & 0o777) == "0o700"
        pool = ds.peek()
        [holder] = pool.held
        assert (holder.slot, holder.team, holder.unit, holder.pid) == (
            0, str(TEAM), UNIT, os.getpid())
        assert pool.free == 2
        assert pool.describe().startswith(
            f"1 of 3 in use (Shohoku ({UNIT}, pid {os.getpid()} since ")
        assert json.loads(lease.info.read_text())["team"] == str(TEAM)
        # The lock is not inherited by children (only this process holds it).
        assert not os.get_inheritable(lease.fd)
    assert not lease.info.exists()
    assert ds.peek().held == []


def test_takes_the_lowest_free_slot_and_stops_at_the_limit(
    sandbox_drive_slots: Path,
) -> None:
    leases = [ds.take(TEAM, f"u{i}") for i in range(3)]
    assert [lease.slot for lease in leases] == [0, 1, 2]  # type: ignore[union-attr]
    assert ds.take(TEAM, "u3") is None
    assert ds.peek().free == 0
    leases[1].release()  # type: ignore[union-attr]
    again = ds.take(TEAM, "u4")
    assert again is not None and again.slot == 1
    for lease in (*leases, again):
        lease.release()  # type: ignore[union-attr]
    assert ds.peek().held == []


def test_take_drops_its_probe_locks_before_the_pool_lock(
    sandbox_drive_slots: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(attack round 1) A look taken right after a drive starts must see
    the free slots free: the drive lets go of its test locks while it still
    holds the pool lock, so nobody can look in between."""
    real, seen = ds._close_all, []

    def spy(fds: list[int]) -> None:
        fd = os.open(ds.slot_dir() / ds.POOL_LOCK, os.O_RDONLY)
        try:
            seen.append(ds._try_lock(fd))  # False: the pool lock is held
        finally:
            os.close(fd)
        real(fds)

    monkeypatch.setattr(ds, "_close_all", spy)
    ds.take(TEAM, UNIT).release()  # type: ignore[union-attr]
    assert seen == [False]


def test_release_removes_the_record_while_the_slot_is_held(
    sandbox_drive_slots: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(attack round 1) The record goes while the slot is still ours, so
    it can never delete the record of the next drive to take the slot."""
    lease = ds.take(TEAM, UNIT)
    assert lease is not None
    real_unlink, seen = Path.unlink, []

    def spy(self: Path, *a: object, **k: object) -> None:
        if self == lease.info:
            fd = os.open(ds.slot_dir() / f"slot-{lease.slot}.lock", os.O_RDONLY)
            try:
                seen.append(ds._try_lock(fd))  # False: still ours
            finally:
                os.close(fd)
        real_unlink(self, *a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "unlink", spy)
    lease.release()
    assert seen == [False]


def test_release_twice_is_harmless(sandbox_drive_slots: Path) -> None:
    lease = ds.take(TEAM, UNIT)
    assert lease is not None
    lease.release()
    lease.release()
    assert lease.fd == -1


def test_a_lowered_limit_counts_slots_above_it(sandbox_drive_slots: Path) -> None:
    """Limit 3 with three drives running, then lowered to 2: nothing stops,
    and a new drive starts only once fewer than two are in use."""
    leases = [ds.take(TEAM, f"u{i}") for i in range(3)]
    ds.write_limit(2)
    leases[0].release()  # type: ignore[union-attr]
    assert len(ds.peek().held) == 2 and ds.peek().free == 0
    assert ds.take(TEAM, "new") is None  # slots 1 and 2 still count
    leases[1].release()  # type: ignore[union-attr]
    lease = ds.take(TEAM, "new")
    assert lease is not None and lease.slot == 0  # never slot 2's number
    lease.release()
    leases[2].release()  # type: ignore[union-attr]


def test_a_raised_limit_opens_new_slots(sandbox_drive_slots: Path) -> None:
    ds.write_limit(1)
    first = ds.take(TEAM, "a")
    assert first is not None and ds.take(TEAM, "b") is None
    ds.write_limit(2)
    second = ds.take(TEAM, "b")
    assert second is not None and second.slot == 1
    first.release()
    second.release()


def test_other_files_in_the_folder_are_not_slots(sandbox_drive_slots: Path) -> None:
    ds.slot_dir().mkdir(parents=True)
    for name in ("slot-01.lock", "slot-x.lock", "slot-1.lock.bak", "notes",
                 "slot-1234567.lock"):
        (ds.slot_dir() / name).write_text("")
    with ds.take(TEAM, UNIT) as lease:
        assert lease.slot == 0
        assert [h.slot for h in ds.peek().held] == [0]


def test_a_holder_without_a_record_still_counts(sandbox_drive_slots: Path) -> None:
    with ds.take(TEAM, UNIT) as lease:
        lease.info.write_text("{broken")
        [holder] = ds.peek().held
        assert holder == ds.Holder(slot=0)
        assert holder.describe() == "slot 0 (holder not recorded)"


def test_a_record_that_cannot_be_written_keeps_the_slot(
    sandbox_drive_slots: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    ds.slot_dir().mkdir(parents=True)
    (ds.slot_dir() / "slot-0.json").mkdir()  # os.replace onto a folder fails
    lease = ds.take(TEAM, UNIT)
    assert lease is not None and lease.slot == 0
    assert "could not record the holder of slot 0" in caplog.text
    assert ds.peek().held == [ds.Holder(slot=0)]
    lease.release()  # the record cannot be removed either; the slot is freed
    assert "could not remove" in caplog.text
    assert ds.peek().held == []


def test_an_unusable_folder_is_a_slot_error(sandbox_drive_slots: Path) -> None:
    (sandbox_drive_slots / ".local").write_text("a file, not a folder")
    with pytest.raises(ds.SlotError, match="cannot set up the drive slots"):
        ds.take(TEAM, UNIT)
    with pytest.raises(ds.SlotError, match="cannot open .*pool.lock"):
        ds.peek()


def test_an_unreadable_folder_is_a_slot_error(sandbox_drive_slots: Path) -> None:
    ds.take(TEAM, UNIT).release()  # type: ignore[union-attr]
    ds.slot_dir().chmod(0o300)  # the pool lock opens; the listing fails
    try:
        with pytest.raises(ds.SlotError, match="cannot read the drive slots"):
            ds.peek()
        with pytest.raises(ds.SlotError, match="cannot take a drive slot"):
            ds.take(TEAM, UNIT)
    finally:
        ds.slot_dir().chmod(0o700)


def test_a_vanished_slot_file_is_free(sandbox_drive_slots: Path,
                                      monkeypatch: pytest.MonkeyPatch) -> None:
    ds.take(TEAM, UNIT).release()  # type: ignore[union-attr]
    monkeypatch.setattr(ds, "_indexes", lambda d: {0, 7})  # slot-7 never existed
    assert ds.peek().held == []


def test_a_lock_error_is_not_taken_for_held(sandbox_drive_slots: Path,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    ds.take(TEAM, UNIT).release()  # type: ignore[union-attr]

    def _broken(fd: int, op: int) -> None:
        raise OSError(errno.ENOLCK, "no locks available")

    monkeypatch.setattr(ds.fcntl, "flock", _broken)
    with pytest.raises(ds.SlotError, match="no locks available"):
        ds.peek()
    with pytest.raises(ds.SlotError, match="no locks available"):
        ds.take(TEAM, UNIT)


def test_a_stuck_pool_lock_is_an_error_not_a_skip(
    sandbox_drive_slots: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import fcntl
    ds.take(TEAM, UNIT).release()  # type: ignore[union-attr]
    monkeypatch.setattr(ds, "POOL_WAIT_S", 0.05)
    stuck = os.open(ds.slot_dir() / ds.POOL_LOCK, os.O_RDONLY)
    fcntl.flock(stuck, fcntl.LOCK_EX)
    try:
        for call in (ds.peek, lambda: ds.take(TEAM, UNIT)):
            with pytest.raises(ds.SlotError, match="locked for more than 0.05 s"):
                call()
    finally:
        os.close(stuck)
    assert ds.peek().held == []


def test_takers_wait_for_the_pool_lock(sandbox_drive_slots: Path) -> None:
    """A taker that finds the pool lock held waits for it, then goes on."""
    import fcntl
    import threading
    ds.take(TEAM, UNIT).release()  # type: ignore[union-attr]
    held = os.open(ds.slot_dir() / ds.POOL_LOCK, os.O_RDONLY)
    fcntl.flock(held, fcntl.LOCK_EX)
    got: list[object] = []
    taker = threading.Thread(target=lambda: got.append(ds.take(TEAM, UNIT)))
    taker.start()
    time.sleep(0.1)
    assert got == []  # still waiting
    os.close(held)
    taker.join(timeout=5)
    [lease] = got
    assert isinstance(lease, ds.Lease) and lease.slot == 0
    lease.release()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_a_looker_never_makes_a_free_slot_look_taken(
    sandbox_drive_slots: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``peek`` tests a free slot by locking it for a moment. A drive that
    starts in that moment must wait for the pool lock rather than count the
    slot as taken and skip: with the limit at 1, it would never start.
    Deterministic: the drive starts exactly while the looker holds slot 0."""
    import threading
    ds.write_limit(1)
    ds.take(TEAM, UNIT).release()  # type: ignore[union-attr]
    real = ds._try_lock
    got: list[object] = []
    taker: list[threading.Thread] = []

    def hooked(fd: int) -> bool:
        ok = real(fd)
        is_slot = os.readlink(f"/proc/self/fd/{fd}").endswith("slot-0.lock")
        if ok and is_slot and threading.current_thread() is threading.main_thread():
            thread = threading.Thread(
                target=lambda: got.append(ds.take(TEAM, "starting")))
            taker.append(thread)
            thread.start()
            thread.join(0.3)  # it waits on the pool lock, not on slot 0
            assert got == []
        return ok

    monkeypatch.setattr(ds, "_try_lock", hooked)
    assert ds.peek().held == []
    taker[0].join(timeout=5)
    [lease] = got
    assert isinstance(lease, ds.Lease) and lease.slot == 0
    lease.release()


# ---------------------------------------------------------------- real processes


_CONTENDER = r"""
import os, sys, time
from pathlib import Path
from tigerharness import drive_slots
home, go = Path(sys.argv[1]), Path(sys.argv[2])
drive_slots._home = lambda: home
while not go.exists():
    time.sleep(0.001)
lease = drive_slots.take(Path("/teams/T"), "u%d" % os.getpid())
print("took %d" % lease.slot if lease else "none", flush=True)
sys.stdin.read()  # hold the slot until the test closes stdin
"""


def _contend(home: Path, n: int) -> list[str]:
    """Start *n* processes that all try to take a slot at the same moment;
    return what each got while every winner still holds its slot."""
    go = home / "go"
    procs = [subprocess.Popen(
        [sys.executable, "-c", _CONTENDER, str(home), str(go)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        for _ in range(n)]
    try:
        time.sleep(0.3)  # let them all start and spin on the go file
        go.write_text("")
        outcomes = [p.stdout.readline().strip() for p in procs]  # type: ignore[union-attr]
        assert len(ds.peek().held) == sum(o.startswith("took") for o in outcomes)
        return outcomes
    finally:
        for p in procs:
            p.stdin.close()  # type: ignore[union-attr]
            p.wait(timeout=30)
            p.stdout.close()  # type: ignore[union-attr]
        go.unlink()


@pytest.mark.parametrize("limit", [1, 3])
def test_racing_drives_take_exactly_the_limit(sandbox_drive_slots: Path,
                                              limit: int) -> None:
    """Sixteen drives start at once: exactly *limit* get a slot, each a
    different one, and none takes a slot that is already held. Run three
    times, since a race that is lost only sometimes is still lost."""
    ds.write_limit(limit)
    for _ in range(3):
        outcomes = _contend(sandbox_drive_slots, 16)
        took = sorted(o for o in outcomes if o.startswith("took"))
        assert took == [f"took {i}" for i in range(limit)], outcomes
        assert outcomes.count("none") == 16 - limit
        assert ds.peek().held == []  # all freed once the processes ended


def test_a_killed_drive_frees_its_slot(sandbox_drive_slots: Path) -> None:
    """SIGKILL leaves no chance to clean up: the kernel frees the lock."""
    ds.write_limit(1)
    go = sandbox_drive_slots / "go"
    go.write_text("")
    proc = subprocess.Popen(
        [sys.executable, "-c", _CONTENDER, str(sandbox_drive_slots), str(go)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline().strip() == "took 0"  # type: ignore[union-attr]
        [holder] = ds.peek().held
        assert holder.pid == proc.pid
        assert ds.take(TEAM, UNIT) is None
        proc.send_signal(signal.SIGKILL)
        assert proc.wait(timeout=30) == -signal.SIGKILL
    finally:
        proc.kill()
        proc.wait(timeout=30)
        proc.stdin.close()  # type: ignore[union-attr]
        proc.stdout.close()  # type: ignore[union-attr]
    assert ds.peek().held == []  # its record is left, but it does not count
    assert (ds.slot_dir() / "slot-0.json").exists()
    lease = ds.take(TEAM, UNIT)
    assert lease is not None and lease.slot == 0
    assert json.loads(lease.info.read_text())["pid"] == os.getpid()
    lease.release()
