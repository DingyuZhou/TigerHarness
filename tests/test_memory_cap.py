"""A runaway test fails by itself (``tests/conftest.py``, ``cap_memory``)."""
from __future__ import annotations

import os
import resource
import subprocess
import sys
from pathlib import Path

from tests.conftest import MEMORY_CAP

#: The nap loop of 2026-12-26, whose clock stood still, in a test and in the
#: two ends of a fixture, with tests after them that need much of the cap.
RUNAWAY = """\
import resource
import pytest

def naps_for_ever(limit=1_500_000_000):
    assert resource.getrlimit(resource.RLIMIT_DATA)[0] == limit
    naps, now = [], 0.0
    while now < 1:
        naps.append(1.5 * len(naps))

@pytest.fixture
def at_setup():
    naps_for_ever()

@pytest.fixture
def at_teardown():
    yield
    naps_for_ever()

def test_a_clock_that_stands_still():
    naps_for_ever(limit=400_000_000)

def test_in_a_fixture(at_setup):
    pass

def test_in_its_end(at_teardown):
    pass

def test_after_them():
    bytearray(1_000_000_000)  # what the others filled is free again

def test_at_the_cap():
    naps_for_ever()

def test_after_it():
    bytearray(1_000_000_000)

def test_at_the_cap_twice():
    try:
        naps_for_ever()
    finally:
        raise MemoryError  # as the way out of a test may, with none left

def test_after_that():
    bytearray(1_000_000_000)

def test_at_the_cap_wrapped():
    try:
        naps_for_ever()
    except Exception as error:
        raise RuntimeError("no naps") from error

def test_after_the_wrapped():
    bytearray(1_000_000_000)

@pytest.fixture
def limit_after_a_failure():
    yield
    assert resource.getrlimit(resource.RLIMIT_DATA)[0] == 1_500_000_000

def test_that_fails_under_its_cap(limit_after_a_failure):
    assert False
"""


def test_this_run_and_what_it_starts_are_capped() -> None:
    show = "import resource; print(resource.getrlimit(resource.RLIMIT_DATA)[0])"
    child = subprocess.run([sys.executable, "-c", show], capture_output=True,
                           text=True, check=True).stdout
    soft = resource.getrlimit(resource.RLIMIT_DATA)[0]
    assert soft != resource.RLIM_INFINITY and soft <= MEMORY_CAP
    assert int(child) == soft


def test_a_runaway_test_fails_and_the_next_one_runs(tmp_path: Path) -> None:
    """The first under a lower limit of the run's own, which the cap leaves;
    the others have the cap."""
    (tmp_path / "test_runaway.py").write_text(RUNAWAY)
    low = ("import os, resource, sys; "
           "_, hard = resource.getrlimit(resource.RLIMIT_DATA); "
           "resource.setrlimit(resource.RLIMIT_DATA, (400_000_000, hard)); "
           "os.execv(sys.executable, [sys.executable, *sys.argv[1:]])")
    env = {k: v for k, v in os.environ.items() if not k.startswith("COV_")}
    run = subprocess.run(
        [sys.executable, "-c", low, "-m", "pytest", "-q", "-rN", "-p", "no:xdist",
         "-p", "no:cacheprovider", "-p", "tests.conftest",
         f"--rootdir={tmp_path}", str(tmp_path / "test_runaway.py")],
        cwd=Path(__file__).parent.parent, env=env, capture_output=True,
        text=True, timeout=120)
    # The third test passes before its fixture's end fails.
    assert "5 failed, 5 passed, 2 errors" in run.stdout, run.stdout + run.stderr
    # Each names its test and the reason. Not always the line: with no memory
    # left, Python may not get to note where it was (3.14).
    for name in ("_ test_a_clock_that_stands_still _",
                 "_ ERROR at setup of test_in_a_fixture _",
                 "_ ERROR at teardown of test_in_its_end _",
                 "_ test_at_the_cap _",
                 "_ test_at_the_cap_twice _",
                 "_ test_at_the_cap_wrapped _"):
        assert name in run.stdout, run.stdout
    assert run.stdout.count("Look for a loop that never") == 6, run.stdout
