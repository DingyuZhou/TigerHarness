"""One job at a time on one login, for a vendor whose jobs must not share
one (ADR 0019, section 9).

Such a vendor's program keeps its login in a file, and renews it there: two
jobs that renew it at once can sign each other out. So whoever starts one of
its programs, a drive, ``tigerharness ask``, the vendor test or a reading of
the plan's limits, takes the login's **turn** first (:func:`take`), and
waits for it with a time limit and a message.

Which file it is, the adapter says (its field ``login``; None for a vendor
whose jobs may share). The turn is a lock file of our own
(:func:`turns`), one for each login file, held with ``flock(2)`` by the
process that started the program: the kernel gives it back when that process
ends, however it ends. Beside it, a small file says who holds it, only to be
shown.

It holds back what TigerHarness starts, not a chat a person opens with the
same login.
"""
from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import time
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from . import drive_slots, usage_guard
from .vendors.answers import Adapter

log = logging.getLogger("tigerharness.one_login")

#: How often a waiting job looks again.
POLL_S = 0.5
#: Whether the code that runs now uses the turn its own process holds
#: (:func:`lent`). Another thread does not see it.
_LENT: ContextVar[bool] = ContextVar("lent", default=False)


class Taken(Exception):
    """Another job has the login's turn. The message says whose it is;
    *inside* is whether that job is the one that asks (a session's own
    command): waiting would never end."""

    def __init__(self, who: str, inside: bool = False):
        super().__init__(who)
        self.inside = inside


@dataclass
class Turn:
    """The turn this process holds, until :meth:`release`, the end of the
    ``with`` block or its own end. *fd* is None for a vendor that needs
    none. *info* says who holds it, and goes first: a name left behind
    would be taken for the next one's."""

    fd: int | None = None
    info: Path | None = None

    def release(self) -> None:
        if self.fd is not None:
            if self.info is not None:
                with contextlib.suppress(OSError):
                    self.info.unlink()
            os.close(self.fd)
            self.fd = None

    def __enter__(self) -> "Turn":
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


def turns() -> Path:
    return (drive_slots._home() / ".local" / "state" / "tigerharness"
            / "logins")


def _files(login: Path) -> tuple[Path, Path]:
    """The lock of *login*'s turn, and the file that says who holds it."""
    name = hashlib.sha256(os.path.realpath(login).encode(
        "utf-8", "surrogateescape")).hexdigest()[:16]
    return turns() / f"{name}.lock", turns() / f"{name}.json"


def _ours(pid: int) -> bool:
    """Whether the process *pid* is this one, or started it."""
    from .journal.owner import _ancestors

    return pid == os.getpid() or any(
        each.pid == pid for each in _ancestors(os.getpid(), None))


def _holder(info: Path) -> Taken:
    try:
        said = usage_guard._json_object(usage_guard._read_small(info, 4096))
        what, pid = str(said["what"]), int(said["pid"])
        minutes = max(int((time.time() - float(said["since"])) // 60), 0)
    except (OSError, usage_guard.LineError, ValueError, KeyError, TypeError,
            OverflowError):
        return Taken("another job")
    return Taken(f"{usage_guard._printable(what, 200)} (pid {pid}, for "
                 f"{minutes} min)", _ours(pid))


def _try(login: Path, what: str) -> Turn:
    """The turn for *what* ("" for a look, which leaves no name), or
    :class:`Taken`. OSError when it cannot be told."""
    lock, info = _files(login)
    lock.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    turn = Turn(os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600))
    try:
        assert turn.fd is not None
        if not drive_slots._try_lock(turn.fd):
            raise _holder(info)
        if what:
            turn.info = info
            try:
                usage_guard._write(info, {"what": what, "pid": os.getpid(),
                                          "since": time.time()})
            except OSError as exc:  # only who holds it goes unsaid
                log.warning("one login: cannot note who holds it: %s", exc)
    except BaseException:
        turn.release()
        raise
    return turn


@contextlib.contextmanager
def lent() -> Iterator[None]:
    """Within it, :func:`take` hands out the turn this process holds: for a
    drive that asks who pays before it starts its program."""
    was = _LENT.set(True)
    try:
        yield
    finally:
        _LENT.reset(was)


def take(adapter: Adapter, what: str, wait_s: float = 0.0,
         say: Callable[[str], None] | None = None) -> Turn:
    """The turn on *adapter*'s login for *what* ("a drive of Tigers"),
    waiting up to *wait_s* for it; *say* gets one line when a wait begins.
    Raises :class:`Taken` when it was not free in that time, or at once
    when the job that asks runs inside the one that holds it; OSError when
    the lock cannot be used."""
    if adapter.login is None or _LENT.get():
        return Turn()
    login = adapter.login()
    until = time.monotonic() + wait_s
    told = False
    while True:
        try:
            return _try(login, what)
        except Taken as taken:
            if taken.inside or time.monotonic() >= until:
                raise
            if say is not None and not told:
                told = True
                say(f"{adapter.title} works one job at a time on one login, "
                    f"and {taken} has it: waiting up to {wait_s / 60:g} "
                    f"minutes")
        time.sleep(POLL_S)


def taken(adapter: Adapter) -> str:
    """Who has the turn on *adapter*'s login now, "" for nobody."""
    try:
        take(adapter, "").release()
    except Taken as who:
        return str(who)
    except OSError as exc:
        log.warning("one login: cannot tell who has it: %s", exc)
    return ""
