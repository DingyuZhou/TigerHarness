"""A fake ``/proc`` tree for the process-owner tests (``journal.owner``).

Only the files ``journal.owner`` reads: ``<pid>/stat``, ``<pid>/cmdline``,
``<pid>/cgroup``,
``sys/kernel/random/boot_id`` and the ``self/ns/pid`` link. The
``sandbox_proc`` fixture in ``tests/conftest.py`` points
``owner.PROC_ROOT`` at one, so a test decides which processes exist
without touching a real one. Beside the run's own process, a process that
a test makes up has a number above :data:`PID_MAX`.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from tigerharness.journal.owner import Owner

BOOT_ID = "0f0e0d0c-0b0a-4908-8706-050403020100"
PIDNS = "pid:[4026531836]"
#: No process has a number above this (Linux's own bound, ``PID_MAX_LIMIT``).
#: A tree that holds the run's own process (:meth:`FakeProc.me`) takes only
#: made-up numbers above it. A lower one is, on some day, the run's own, and
#: the one entry is written over the other (GitHub, 2027-01-01: 3000 and 3100).
PID_MAX = 1 << 22


def stat_line(pid: int, comm: str, *, state: str = "S", ppid: int = 1,
              starttime: int = 100, sid: int = 0) -> str:
    """A ``/proc/<pid>/stat`` line: 52 fields, the session id at 6,
    ``starttime`` at 22."""
    fields = ([state, str(ppid), "0", str(sid)] + ["0"] * 15 + [str(starttime)]
              + ["0"] * 30)
    return f"{pid} ({comm}) {' '.join(fields)}\n"


class FakeProc:
    def __init__(self, root: Path, boot_id: str = BOOT_ID,
                 pidns: str = PIDNS) -> None:
        self.root = root
        self.holds_the_run = False
        self.boot_id = boot_id
        self.pidns = pidns
        boot = root / "sys" / "kernel" / "random"
        boot.mkdir(parents=True, exist_ok=True)
        (boot / "boot_id").write_text(boot_id + "\n", encoding="utf-8")
        self.set_pidns(pidns)

    def set_pidns(self, pidns: str) -> None:
        """Point ``self/ns/pid`` at *pidns*: the namespace the reader is
        in from now on."""
        ns = self.root / "self" / "ns"
        ns.mkdir(parents=True, exist_ok=True)
        link = ns / "pid"
        if link.is_symlink():
            link.unlink()
        link.symlink_to(pidns)
        self.pidns = pidns

    def add(self, pid: int, comm: str = "bash", *, ppid: int = 1,
            starttime: int = 100, state: str = "S",
            argv: list[str] | None = None, unit: str | None = None,
            sid: int = 0) -> Owner:
        """Make process *pid* exist, inside the systemd *unit* if one is
        given; returns the owner that names it."""
        assert (not self.holds_the_run or pid > PID_MAX
                or pid in (1, os.getpid(), os.getppid())), (
            f"{pid}: a number that this run itself may have some day; make "
            f"one up above {PID_MAX}")
        d = self.root / str(pid)
        d.mkdir(parents=True, exist_ok=True)
        (d / "stat").write_text(
            stat_line(pid, comm, state=state, ppid=ppid, starttime=starttime,
                      sid=sid),
            encoding="utf-8")
        if argv is not None:
            (d / "cmdline").write_bytes(
                b"".join(a.encode() + b"\0" for a in argv))
        if unit is not None:
            (d / "cgroup").write_text(
                "0::/user.slice/user-1000.slice/user@1000.service/app.slice/"
                f"app-claude\\x2ddrive.slice/{unit}\n", encoding="utf-8")
        return self.owner(pid, starttime)

    def owner(self, pid: int, starttime: int = 100, *,
              session_id: str | None = None,
              uid: int | None = None) -> Owner:
        """The owner a claim by *pid* records in this tree."""
        return Owner(pid=pid, starttime=starttime, boot_id=self.boot_id,
                     pidns=self.pidns,
                     uid=os.getuid() if uid is None else uid,
                     session_id=session_id)

    def kill(self, pid: int) -> None:
        """The process exits (its /proc entry goes)."""
        shutil.rmtree(self.root / str(pid))

    def me(self, comm: str = "claude", starttime: int = 500) -> Owner:
        """Make this test process's parent an agent session, so a claim
        made in-process records it: the owner a ``journal claim`` run by
        this test records."""
        self.holds_the_run = True
        return self.add(os.getppid(), comm, ppid=1, starttime=starttime)

    def other(self, pid: int = 9004242, starttime: int = 700,
              unit: str | None = None) -> Owner:
        """A different live agent session, in the systemd *unit* if one
        is given."""
        return self.add(pid, "claude", ppid=1, starttime=starttime, unit=unit)
