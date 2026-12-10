"""Drive slots: a cap on how many drives run at once on one computer.

Every team keeps its own drive units (:mod:`tigerharness.drive_timer`);
this limit is shared by all of them, because what it protects is shared:
the computer's memory and CPUs, and the one subscription every team draws
on. A drive is a ``claude -p`` session started by a team's drive timer.
Sessions someone starts by hand do not count.

**The limit** is one number per user, in :func:`limit_file`
(``~/.config/tigerharness/drive-limit.json``, ``{"max_drives": N}``),
written by ``tigerharness drive-timer limit N``. With no file the limit is
:data:`DEFAULT_MAX_DRIVES`. A file that is there but cannot be read, or
holds anything else, is an error (:class:`SlotError`), never the default:
a typo must not silently pick a number.

**A slot** is a lock file, ``slot-<i>.lock`` in :func:`slot_dir`
(``~/.local/state/tigerharness/drive-slots/``). A drive holds one with
``flock(2)`` for as long as its ``claude`` runs: ``drive-timer run``, the
drive unit's ``ExecStart``, takes a slot (:func:`take`), runs ``claude``
as its child, and exits with it. The kernel drops a ``flock`` when the
last descriptor of the open file goes away, so a drive that crashes or
is killed frees its slot with no clean-up step and no stale state; a
reboot frees every slot.

Two drives cannot take the last slot at once: taking one, and looking at
which are free (:func:`peek`), both happen under ``pool.lock`` in the
same folder, and each slot is itself an exclusive ``flock``. Inside the
pool lock, a slot is tested by trying to lock it without waiting
(``LOCK_NB``), which is why lookers take the pool lock too: a test that
briefly locked a free slot could otherwise make a starting drive think
it taken. The pool lock is held for microseconds; a holder stuck for
:data:`POOL_WAIT_S` is an error, not a reason to skip.

The slot is the drive's, not the team's: a team that runs several drives
at once (the per-team setting that builds on this) takes one slot per
drive, from the same pool, and :class:`Holder` records the team and the
unit of each. ``slot-<i>.json`` beside each lock says who holds it; it is
only shown, never trusted, since the lock itself is the truth.

When the limit is lowered while drives run, nothing is stopped: slots
held at higher numbers still count, and new drives wait until fewer than
the limit are in use. Never delete the slot folder while drives run: a
lock on a deleted file still holds, but nothing can see it, so the
running drives would stop counting.
"""
from __future__ import annotations

import errno
import fcntl
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("tigerharness.drive_slots")

#: The limit when :func:`limit_file` does not exist. Measured on a 4-CPU,
#: 16 GB machine (2026-12-09): a drive running tigerharness's test suite
#: peaked at 318 MB (its unit's ``MemoryPeak``) and kept one CPU busy for
#: the 70 s the suite took. So memory allows far more; three keeps one CPU
#: free for interactive work, and bounds how fast unattended drives spend
#: the subscription.
DEFAULT_MAX_DRIVES = 3
#: The largest limit accepted: one slot file is tested per number.
MAX_DRIVES_CEILING = 64
LIMIT_KEY = "max_drives"
POOL_LOCK = "pool.lock"
#: How long a taker or a looker waits for the pool lock before giving up.
POOL_WAIT_S = 5.0
_POLL_S = 0.01
_SLOT_RE = re.compile(r"^slot-(0|[1-9][0-9]{0,5})\.lock$")


class SlotError(Exception):
    """The limit file or the slot folder cannot be used. The message says
    which file and why, and what fixes it."""


def _home() -> Path:
    """The home the limit and the slots live under. A function, so the
    suite can point it at a temporary folder (``tests/conftest.py``)."""
    return Path.home()


def limit_file() -> Path:
    """The one per-user file every team's drives read the limit from."""
    return _home() / ".config" / "tigerharness" / "drive-limit.json"


def slot_dir() -> Path:
    """The folder of slot locks, shared by every team of this user."""
    return _home() / ".local" / "state" / "tigerharness" / "drive-slots"


# ---------------------------------------------------------------- the limit


def check_limit(value: object) -> int:
    """*value* as a limit, or ValueError naming what is wrong."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"the limit must be a whole number, not {value!r}")
    if not 1 <= value <= MAX_DRIVES_CEILING:
        raise ValueError(f"the limit must be from 1 to {MAX_DRIVES_CEILING}, "
                         f"not {value}")
    return value


def read_limit() -> tuple[int, bool]:
    """``(limit, from_file)``: the file's limit, or the default when there
    is no file. Raises :class:`SlotError` for a file that cannot be read
    or does not hold exactly ``{"max_drives": <1..64>}``."""
    path = limit_file()
    fix = (f"Fix it, or run `tigerharness drive-timer limit N` to write it "
           f"again.")
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return DEFAULT_MAX_DRIVES, False
    except (OSError, UnicodeDecodeError) as exc:
        raise SlotError(f"cannot read the drive limit {path}: {exc}. {fix}") from None
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise SlotError(f"the drive limit {path} is not JSON ({exc}). {fix}") from None
    if not isinstance(data, dict) or set(data) != {LIMIT_KEY}:
        raise SlotError(f'the drive limit {path} must hold exactly '
                        f'{{"{LIMIT_KEY}": N}}. {fix}')
    try:
        return check_limit(data[LIMIT_KEY]), True
    except ValueError as exc:
        raise SlotError(f"the drive limit {path}: {exc}. {fix}") from None


def write_limit(value: int) -> Path:
    """Write *value* as the limit (atomically) and return the file. Raises
    ValueError for a value :func:`check_limit` refuses, OSError when the
    file cannot be written."""
    check_limit(value)
    path = limit_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({LIMIT_KEY: value}) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    log.info("drive slots: limit set to %d in %s", value, path)
    return path


# ---------------------------------------------------------------- the pool


@dataclass(frozen=True)
class Holder:
    """Who holds slot *slot*, as its ``slot-<i>.json`` says. Every field
    but *slot* is None when that file is missing or cannot be read."""

    slot: int
    team: str | None = None
    unit: str | None = None
    pid: int | None = None
    started_at: str | None = None

    def describe(self) -> str:
        if self.team is None:
            return f"slot {self.slot} (holder not recorded)"
        when = f" since {self.started_at}" if self.started_at else ""
        return f"{Path(self.team).name} ({self.unit}, pid {self.pid}{when})"


@dataclass(frozen=True)
class Pool:
    """What :func:`peek` found: the limit and the slots in use."""

    limit: int
    from_file: bool
    held: list[Holder] = field(default_factory=list)

    @property
    def free(self) -> int:
        return max(self.limit - len(self.held), 0)

    def describe(self) -> str:
        """``2 of 3 in use (Shohoku (claude-drive-shohoku.service, ...))``."""
        who = f" ({'; '.join(h.describe() for h in self.held)})" if self.held else ""
        return f"{len(self.held)} of {self.limit} in use{who}"


def _slot_lock(directory: Path, index: int) -> Path:
    return directory / f"slot-{index}.lock"


def _slot_info(directory: Path, index: int) -> Path:
    return directory / f"slot-{index}.json"


def _indexes(directory: Path) -> set[int]:
    """The numbers of the slot lock files in *directory*."""
    return {int(m.group(1)) for name in os.listdir(directory)
            if (m := _SLOT_RE.match(name))}


def _try_lock(fd: int) -> bool:
    """Lock *fd* exclusively without waiting: True if this call got it,
    False if another open file holds it."""
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
            return False
        raise
    return True


def _lock_pool(fd: int, path: Path) -> None:
    """Take the pool lock on *fd*, waiting up to :data:`POOL_WAIT_S`."""
    deadline = time.monotonic() + POOL_WAIT_S
    while not _try_lock(fd):
        if time.monotonic() >= deadline:
            raise SlotError(
                f"{path} has been locked for more than {POOL_WAIT_S:g} s, "
                f"which never happens normally (it is held for "
                f"microseconds). A process holding it is stuck: `fuser -v "
                f"{path}` names it.")
        time.sleep(_POLL_S)


def _read_holder(directory: Path, index: int) -> Holder:
    try:
        data = json.loads(_slot_info(directory, index).read_text(encoding="utf-8"))
        return Holder(slot=index, team=str(data["team"]), unit=str(data["unit"]),
                      pid=int(data["pid"]), started_at=str(data["started_at"]))
    except (OSError, ValueError, KeyError, TypeError):
        return Holder(slot=index)


def _close_all(fds: list[int]) -> None:
    for fd in fds:
        os.close(fd)


def peek() -> Pool:
    """The limit and the slots in use now. Read-only: it creates nothing,
    and with no slot folder yet no drive has ever held one. Raises
    :class:`SlotError` for a limit file :func:`read_limit` refuses, or a
    slot folder that cannot be read or whose pool lock is stuck."""
    limit, from_file = read_limit()
    directory = slot_dir()
    pool_path = directory / POOL_LOCK
    try:
        pool = os.open(pool_path, os.O_RDONLY)
    except FileNotFoundError:
        return Pool(limit=limit, from_file=from_file)
    except OSError as exc:
        raise SlotError(f"cannot open {pool_path}: {exc}") from None
    held: list[Holder] = []
    try:
        _lock_pool(pool, pool_path)
        for index in sorted(_indexes(directory)):
            try:
                fd = os.open(_slot_lock(directory, index), os.O_RDONLY)
            except FileNotFoundError:
                continue
            try:
                if not _try_lock(fd):
                    held.append(_read_holder(directory, index))
            finally:
                os.close(fd)
    except OSError as exc:
        raise SlotError(f"cannot read the drive slots in {directory}: {exc}") from None
    finally:
        os.close(pool)
    return Pool(limit=limit, from_file=from_file, held=held)


@dataclass
class Lease:
    """A slot this process holds. :meth:`release` (or leaving the ``with``
    block, or this process ending in any way) frees it."""

    slot: int
    fd: int
    info: Path

    def release(self) -> None:
        if self.fd < 0:
            return
        # The record goes first, while the slot is still ours: once the
        # lock is gone another drive may take the slot and write its own.
        try:
            self.info.unlink(missing_ok=True)
        except OSError as exc:
            log.warning("drive slots: could not remove %s: %s", self.info, exc)
        os.close(self.fd)
        self.fd = -1
        log.info("drive slots: released slot %d", self.slot)

    def __enter__(self) -> "Lease":
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


def take(team: Path, unit: str) -> Lease | None:
    """Take a free slot for a drive of *team* run by *unit*: a
    :class:`Lease`, or None when the limit's worth of slots is in use.

    Under the pool lock every slot file is tested; the drive keeps the
    lowest free number below the limit when fewer than the limit are
    held (counting held slots above it, left from a higher limit), and
    records who it is in ``slot-<i>.json``. The lock descriptor is not
    inherited by child processes, so only this process holds the slot.
    Raises :class:`SlotError` as :func:`peek` does, or when the folder
    cannot be created.
    """
    limit = read_limit()[0]
    directory = slot_dir()
    pool_path = directory / POOL_LOCK
    try:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        pool = os.open(pool_path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        raise SlotError(f"cannot set up the drive slots in {directory}: {exc}") from None
    free: dict[int, int] = {}
    try:
        _lock_pool(pool, pool_path)
        held = 0
        for index in sorted(_indexes(directory) | set(range(limit))):
            fd = os.open(_slot_lock(directory, index), os.O_RDWR | os.O_CREAT, 0o600)
            if _try_lock(fd):
                free[index] = fd
            else:
                os.close(fd)
                held += 1
        if held >= limit:
            log.info("drive slots: none free for %s (%d of %d in use)",
                     unit, held, limit)
            return None
        # Fewer than the limit are held, so one below it is free.
        chosen = min(i for i in free if i < limit)
        info = _slot_info(directory, chosen)
        record = {"team": str(team), "unit": unit, "pid": os.getpid(),
                  "started_at": datetime.now(timezone.utc).astimezone()
                  .strftime("%Y-%m-%d %H:%M:%S %Z")}
        tmp = info.with_name(f".{info.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps(record) + "\n", encoding="utf-8")
            os.replace(tmp, info)
        except OSError as exc:
            # Only who holds it goes unrecorded; the slot itself is held.
            log.warning("drive slots: could not record the holder of slot "
                        "%d in %s: %s", chosen, info, exc)
        lease = Lease(slot=chosen, fd=free.pop(chosen), info=info)
        log.info("drive slots: %s took slot %d (%d of %d in use)",
                 unit, chosen, held + 1, limit)
        return lease
    except OSError as exc:
        raise SlotError(f"cannot take a drive slot in {directory}: {exc}") from None
    finally:
        _close_all(list(free.values()))
        os.close(pool)
