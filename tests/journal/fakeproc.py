"""A fake ``/proc`` tree for the process-owner tests (``journal.owner``).

Only the files ``journal.owner`` reads: ``<pid>/stat``, ``<pid>/cmdline``
and ``sys/kernel/random/boot_id``. The ``fake_proc`` fixture in
``tests/journal/conftest.py`` points ``owner.PROC_ROOT`` at one, so a test
decides which processes exist without touching a real one.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from tigerharness.journal.owner import Owner

BOOT_ID = "0f0e0d0c-0b0a-4908-8706-050403020100"


def stat_line(pid: int, comm: str, *, state: str = "S", ppid: int = 1,
              starttime: int = 100) -> str:
    """A ``/proc/<pid>/stat`` line: 52 fields, ``starttime`` at 22."""
    fields = [state, str(ppid)] + ["0"] * 17 + [str(starttime)] + ["0"] * 30
    return f"{pid} ({comm}) {' '.join(fields)}\n"


class FakeProc:
    def __init__(self, root: Path, boot_id: str = BOOT_ID) -> None:
        self.root = root
        self.boot_id = boot_id
        boot = root / "sys" / "kernel" / "random"
        boot.mkdir(parents=True, exist_ok=True)
        (boot / "boot_id").write_text(boot_id + "\n", encoding="utf-8")

    def add(self, pid: int, comm: str = "bash", *, ppid: int = 1,
            starttime: int = 100, state: str = "S",
            argv: list[str] | None = None) -> Owner:
        """Make process *pid* exist; returns the owner that names it."""
        d = self.root / str(pid)
        d.mkdir(parents=True, exist_ok=True)
        (d / "stat").write_text(
            stat_line(pid, comm, state=state, ppid=ppid, starttime=starttime),
            encoding="utf-8")
        if argv is not None:
            (d / "cmdline").write_bytes(
                b"".join(a.encode() + b"\0" for a in argv))
        return Owner(pid=pid, starttime=starttime, boot_id=self.boot_id)

    def kill(self, pid: int) -> None:
        """The process exits (its /proc entry goes)."""
        shutil.rmtree(self.root / str(pid))

    def me(self, comm: str = "claude", starttime: int = 500) -> Owner:
        """Make this test process's parent an agent session, so a claim
        made in-process records it: the owner a ``journal claim`` run by
        this test records."""
        return self.add(os.getppid(), comm, ppid=1, starttime=starttime)

    def other(self, pid: int = 4242, starttime: int = 700) -> Owner:
        """A different live agent session."""
        return self.add(pid, "claude", ppid=1, starttime=starttime)
