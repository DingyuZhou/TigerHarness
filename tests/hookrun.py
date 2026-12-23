"""Run an installed hook the way Claude Code runs it, for the tests of the
files a session can plant (task b8120312): in a process of its own, the
event on its stdin, killed after a timeout, under a cap on its address
space, and with its peak memory measured.

In the test's own process, a FIFO read by the old code hangs the suite,
and a ``/dev/zero`` read fills the machine's memory (13.9 GB, and an OOM
kill of the whole drive, team lessons 2026-12-12)."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

#: The address-space cap of a run, in bytes.
CAP = 1_500_000_000
#: The most a run may use, in KiB of peak resident memory: a bare
#: ``python3`` and the guard's own source take 30 to 100 MB.
SMALL_KIB = 200_000

#: Starts the hook as its own child, capped, and reports the child's peak
#: memory and how it ended on stderr's last line. A child's ``ru_maxrss``
#: keeps the peak of the process it was forked from (Linux carries the
#: larger over at ``exec``), and pytest's own grows past 200 MB under
#: coverage: forked from this small process instead, the hook's peak is
#: its own. Its timer kills the hook, never itself.
_LAUNCHER = r"""
import os, resource, signal, sys
hook, cap, seconds = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
pid = os.fork()
if pid == 0:
    resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
    os.execv(sys.executable, [sys.executable, "-I", hook])
signal.signal(signal.SIGALRM, lambda *_: os.kill(pid, signal.SIGKILL))
signal.alarm(seconds)
_, status, usage = os.wait4(pid, 0)
os.write(2, b"\nhookrun %d %d\n" % (usage.ru_maxrss, status))
"""


@dataclass
class Run:
    out: str        # what it printed on stdout
    seconds: float  # how long it ran, start to end
    peak_kib: int   # its peak resident memory (``ru_maxrss``)
    killed: bool    # it ran past the timeout

    def said(self) -> dict:
        """Its ``hookSpecificOutput``, or {} when it printed nothing."""
        return json.loads(self.out)["hookSpecificOutput"] if self.out else {}

    def decision(self) -> str:
        """The guard's decision: ``allow`` when it printed nothing."""
        return self.said().get("permissionDecision", "allow")


def run_hook(hook: Path, event: dict, env: dict[str, str],
             timeout: int = 30) -> Run:
    """One run of *hook* with *event*."""
    with tempfile.TemporaryFile() as err:
        start = time.monotonic()
        proc = subprocess.run(
            [sys.executable, "-I", "-c", _LAUNCHER, str(hook), str(CAP),
             str(timeout)],
            input=json.dumps(event).encode(), stdout=subprocess.PIPE,
            stderr=err, env=env, timeout=timeout + 30, check=True)
        seconds = time.monotonic() - start
        err.seek(0)
        last = err.read().decode(errors="replace").rstrip("\n").rsplit("\n", 1)[-1]
    word, peak, status = last.split()
    assert word == "hookrun", last
    status_ = int(status)
    return Run(proc.stdout.decode(), seconds, int(peak),
               os.WIFSIGNALED(status_)
               and os.WTERMSIG(status_) == signal.SIGKILL)
