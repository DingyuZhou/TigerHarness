"""A runaway test fails by itself (``tests/conftest.py``, ``cap_memory``)."""
from __future__ import annotations

import os
import resource
import subprocess
import sys
from pathlib import Path

from tests.conftest import MEMORY_CAP

#: The nap loop of 2026-12-26, whose clock stood still, and a test after it.
RUNAWAY = """\
def test_a_clock_that_stands_still():
    naps, now = [], 0.0
    while now < 1:
        naps.append(1.5 * len(naps))

def test_after_it():
    pass
"""


def test_this_run_and_what_it_starts_are_capped() -> None:
    show = "import resource; print(resource.getrlimit(resource.RLIMIT_DATA)[0])"
    child = subprocess.run([sys.executable, "-c", show], capture_output=True,
                           text=True, check=True).stdout
    soft = resource.getrlimit(resource.RLIMIT_DATA)[0]
    assert soft != resource.RLIM_INFINITY and soft <= MEMORY_CAP
    assert int(child) == soft


def test_a_runaway_test_fails_and_the_next_one_runs(tmp_path: Path) -> None:
    """Under a lower limit of its own (which the cap leaves), to fill less."""
    (tmp_path / "test_runaway.py").write_text(RUNAWAY)
    low = ("import os, resource, sys; "
           "_, hard = resource.getrlimit(resource.RLIMIT_DATA); "
           "resource.setrlimit(resource.RLIMIT_DATA, (400_000_000, hard)); "
           "os.execv(sys.executable, [sys.executable, *sys.argv[1:]])")
    env = {k: v for k, v in os.environ.items() if not k.startswith("COV_")}
    run = subprocess.run(
        [sys.executable, "-c", low, "-m", "pytest", "-q", "-p", "no:xdist",
         "-p", "no:cacheprovider", "-p", "tests.conftest",
         f"--rootdir={tmp_path}", str(tmp_path / "test_runaway.py")],
        cwd=Path(__file__).parent.parent, env=env, capture_output=True,
        text=True, timeout=120)
    assert "1 failed, 1 passed" in run.stdout, run.stdout + run.stderr
    assert "test_runaway.py:4: MemoryError" in run.stdout
    assert "Look for a loop that never" in run.stdout
