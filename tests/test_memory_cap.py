"""A runaway test fails by itself (``tests/conftest.py``, ``cap_memory``)."""
from __future__ import annotations

import os
import re
import resource
import subprocess
import sys
import warnings
from pathlib import Path

import pytest

from tests.conftest import MEMORY_CAP, REPORT_ROOM

#: The nap loop of 2026-12-26, whose clock stood still, in a test and in the
#: two ends of a fixture, with tests after them that need much of the cap.
RUNAWAY = """\
import resource
from concurrent.futures import ThreadPoolExecutor
import pytest

def naps_for_ever():
    assert resource.getrlimit(resource.RLIMIT_DATA)[0] == 1_500_000_000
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

def test_told_with_pytest_fail():
    try:
        naps_for_ever()
    except MemoryError:
        pytest.fail("no naps")

def test_after_the_told():
    bytearray(1_000_000_000)

def test_told_with_pytest_skip():
    spare = bytearray(10_000_000)  # with none left, the skip itself may fail
    try:
        naps_for_ever()
    except MemoryError:
        del spare
        pytest.skip("no naps here")

def test_after_the_skipped():
    bytearray(1_000_000_000)

def test_in_a_thread():
    mine = bytearray(700_000_000)  # in no frame of the thread's error
    with ThreadPoolExecutor(1) as pool:
        error = pool.submit(bytearray, 900_000_000).exception()
    raise RuntimeError("no naps") from error

def test_after_the_thread():
    bytearray(1_000_000_000)

@pytest.fixture
def limit_after_a_failure():
    yield
    assert resource.getrlimit(resource.RLIMIT_DATA)[0] == 1_500_000_000

def test_that_fails_under_its_cap(limit_after_a_failure):
    assert False
"""

#: Memory so full that pluggy gets no iterator over a hook's wrappers, until
#: somebody raises the limit. Whether a real runaway leaves so little is chance
#: (its last free bytes), so here pluggy is told that it did.
NOT_A_BYTE_LEFT = """\
import resource
import pytest
from pluggy._callers import _multicall

PLUGGY = _multicall.__globals__

def not_a_byte_left():
    def needs_some(teardowns):
        if resource.getrlimit(resource.RLIMIT_DATA)[0] <= 1_500_000_000:
            raise MemoryError
        del PLUGGY["reversed"]
        return reversed(teardowns)
    PLUGGY["reversed"] = needs_some
    raise MemoryError

@pytest.fixture
def at_setup():
    not_a_byte_left()

@pytest.fixture
def at_teardown():
    yield
    not_a_byte_left()

def test_in_a_fixture(at_setup):
    pass

def test_in_the_test():
    not_a_byte_left()

def test_in_its_end(at_teardown):
    pass

def test_after_them():
    assert "reversed" not in PLUGGY
"""

#: Memory is gone while pytest notes the test's error in ``sys``: it fails half
#: way with a ``MemoryError`` that knows nothing of the test, and its next call
#: does not take the half note back.
HALF_NOTED = """\
import sys
from _pytest import runner

class Noting:
    def __getattr__(self, name):
        return getattr(sys, name)
    def __delattr__(self, name):
        delattr(sys, name)
    def __setattr__(self, name, value):
        if name != "last_traceback":
            return setattr(sys, name, value)
        runner.sys = sys
        bare = MemoryError()
        try:
            raise bare
        finally:
            bare.__context__ = None

def test_at_the_cap():
    naps = [0.0] * 150_000_000
    for name in ("last_type", "last_value", "last_traceback", "last_exc"):
        vars(sys).pop(name, None)
    runner.sys = Noting()
    raise MemoryError

def test_after_it():
    assert runner.sys is sys
    bytearray(1_000_000_000)
"""

#: A thread whose error nobody asks for: pytest words it after the test.
IN_A_THREAD = """\
from threading import Thread

def fill():
    naps = []
    while True:
        naps.append(1.5 * len(naps))

def test_a_thread():
    thread = Thread(target=fill)
    thread.start()
    thread.join()

def test_after_it():
    bytearray(1_000_000_000)
"""

#: In a run started with less than the cap.
LOWER = """\
import resource

def test_a_clock_that_stands_still():
    naps = []
    while True:
        naps.append(1.5 * len(naps))

def test_after_it():
    assert resource.getrlimit(resource.RLIMIT_DATA)[0] == 400_000_000
"""


def test_this_run_and_what_it_starts_are_capped() -> None:
    show = "import resource; print(resource.getrlimit(resource.RLIMIT_DATA)[0])"
    child = subprocess.run([sys.executable, "-c", show], capture_output=True,
                           text=True, check=True).stdout
    soft = resource.getrlimit(resource.RLIMIT_DATA)[0]
    assert soft != resource.RLIM_INFINITY and soft <= MEMORY_CAP
    assert int(child) == soft


def test_a_threads_stack_is_the_same_on_every_computer() -> None:
    """A thread counts with its whole stack, used or not. GitHub's computers
    give each 16 MB: there a test with thirty of them took 0.5 GB, and where
    the tests before it had left much, no thread started any more."""
    show = ("import re, threading; from tests import conftest; "
            "conftest.cap_memory(); "
            "held = lambda: int(re.search(r'VmData:\\s+(\\d+)', "
            "open('/proc/self/status').read())[1]); "
            "before, end = held(), threading.Event(); "
            "ten = [threading.Thread(target=end.wait) for _ in range(10)]; "
            "[x.start() for x in ten]; print((held() - before) // 10); end.set()")
    each = subprocess.run(
        ["sh", "-c", 'ulimit -s 16384; exec "$0" -c "$1"', sys.executable, show],
        capture_output=True, text=True, check=True).stdout
    # In kB. Between 8 MB and 16: a C library newer than GitHub's gives most
    # threads 2 MB for their malloc beside the stack (glibc 2.44).
    assert int(each) < 12 * 1024


def run_inner(folder: Path, tests: str, limit: int, *, cap: int,
              hard: bool = False) -> str:
    """What pytest says of ``tests``, run with our conftest from a shell with
    that limit (a hard one too, as ``ulimit -d`` sets it), whatever this run
    has. The tests need ``cap``: skipped where this run's own hard limit,
    which nothing it starts can raise, leaves no place for that."""
    most = resource.getrlimit(resource.RLIMIT_DATA)[1]
    if most != resource.RLIM_INFINITY:
        if most < cap + REPORT_ROOM:
            pytest.skip(f"needs {(cap + REPORT_ROOM) / 1e9} GB of data memory, "
                        f"and this run's hard limit is {most / 1e9} GB (ulimit -d)")
        limit = min(limit, most)
    (folder / "test_runaway.py").write_text(tests)
    start = ("import os, resource, sys; "
             "_, hard = resource.getrlimit(resource.RLIMIT_DATA); "
             "resource.setrlimit(resource.RLIMIT_DATA, "
             f"({limit}, {limit if hard else 'hard'})); "
             "os.execv(sys.executable, [sys.executable, *sys.argv[1:]])")
    env = {k: v for k, v in os.environ.items() if not k.startswith("COV_")}
    run = subprocess.run(
        [sys.executable, "-c", start, "-m", "pytest", "-q", "-rs", "-p", "no:xdist",
         "-p", "no:cacheprovider", "-p", "tests.conftest",
         f"--rootdir={folder}", str(folder / "test_runaway.py")],
        cwd=Path(__file__).parent.parent, env=env, capture_output=True,
        text=True, timeout=120)
    return run.stdout + run.stderr


def assert_each_runaway_failed_alone(said: str) -> None:
    """What pytest should say of :data:`RUNAWAY`."""
    # The second test passes before its fixture's end fails.
    assert "6 failed, 8 passed, 1 skipped, 2 errors" in said, said
    # Each names its test and the reason. Not always the line: with no memory
    # left, Python may not get to note where it was (3.14).
    for name in ("_ ERROR at setup of test_in_a_fixture _",
                 "_ ERROR at teardown of test_in_its_end _",
                 "_ test_at_the_cap _",
                 "_ test_at_the_cap_twice _",
                 "_ test_at_the_cap_wrapped _",
                 "_ test_told_with_pytest_fail _",
                 "_ test_in_a_thread _"):
        assert name in said, said
    # A skip is said to be in the test, not in pytest's own file.
    assert re.search(r"SKIPPED \[1\] \S*test_runaway\.py:\d+: no naps here", said), said
    assert said.count("Look for a loop that never") == 8, said


def test_a_runaway_test_fails_and_the_next_one_runs(tmp_path: Path) -> None:
    """Up to three runs, each a new process; one good one is enough.

    How many bytes a real runaway leaves is chance, and a rare run ends
    otherwise than it should (seen on 3.12, in a whole suite run as a systemd
    service; it stopped two landings on 2026-12-30). Known, fixed, and tested
    one by one below, with one run each: pluggy without a byte for its
    wrappers, and an error only ``sys`` still held. Not known: why one run in
    many failed after those fixes (maybe ``pytest.skip`` with nothing left,
    which RUNAWAY now keeps a little for). A cap that is broken fails all
    three; a run that failed before a good one is told as a warning. One that
    hangs is not tried again: three of those would take six minutes."""
    for left in (2, 1, 0):
        said = run_inner(tmp_path, RUNAWAY, limit=2_000_000_000,
                         cap=1_500_000_000)
        try:
            return assert_each_runaway_failed_alone(said)
        except AssertionError:
            if not left:
                raise
            warnings.warn("a run of the memory cap's test failed, and is tried "
                          f"again; it ended with:\n{said[-3000:]}", stacklevel=1)


def test_a_runaway_that_leaves_not_a_byte_does_not_end_the_run(
        tmp_path: Path) -> None:
    said = run_inner(tmp_path, NOT_A_BYTE_LEFT, limit=2_000_000_000,
                     cap=1_500_000_000)
    assert "1 failed, 2 passed, 2 errors" in said, said
    for name in ("_ ERROR at setup of test_in_a_fixture _",
                 "_ test_in_the_test _",
                 "_ ERROR at teardown of test_in_its_end _"):
        assert name in said, said
    assert said.count("Look for a loop that never") == 3, said


def test_what_only_pytests_own_note_of_the_error_holds_is_let_go(
        tmp_path: Path) -> None:
    said = run_inner(tmp_path, HALF_NOTED, limit=2_000_000_000,
                     cap=1_500_000_000)
    assert "1 failed, 1 passed" in said, said


def test_a_runaway_thread_does_not_end_the_run(tmp_path: Path) -> None:
    said = run_inner(tmp_path, IN_A_THREAD, limit=2_000_000_000,
                     cap=1_500_000_000)
    # pytest only warns of a dead thread, but fails the test where no memory
    # was left to word the warning in: that differs by Python version.
    assert re.search(r"^(1 failed, 1|2) passed", said, re.M), said


@pytest.mark.parametrize(("limit", "hard"), [
    (400_000_000, False),
    (600_000_000, True),  # less the room for the report
])
def test_a_lower_limit_of_the_run_stays_after_a_runaway(
        tmp_path: Path, limit: int, hard: bool) -> None:
    said = run_inner(tmp_path, LOWER, limit, cap=400_000_000, hard=hard)
    assert "1 failed, 1 passed" in said, said
    assert "may take 0.4 GB" in said, said
