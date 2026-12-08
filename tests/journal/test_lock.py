"""Tests for ``tigerharness.journal.lock``: one exclusive lock per task.

The end-to-end race (two processes claiming at once) is in
``test_cli.py``; these pin the lock itself.
"""

from __future__ import annotations

import fcntl
import os

import pytest

from tigerharness.journal import lock
from tigerharness.journal.lock import TaskLockTimeout, task_lock
from tigerharness.journal.paths import JournalPathError, JournalPaths


@pytest.fixture
def paths(tmp_path) -> JournalPaths:
    return JournalPaths(root=tmp_path / "journal").ensure()


def test_creates_one_lock_file_per_task_outside_the_task(paths):
    """The task folder moves between trays; the lock does not."""
    with task_lock(paths, "t1"):
        assert (paths.root / ".locks" / "t1.lock").is_file()
    with task_lock(paths, "t1"):
        pass
    assert sorted(p.name for p in (paths.root / ".locks").iterdir()) == [
        "t1.lock"]
    assert not (paths.active / "t1").exists()


def test_a_held_lock_makes_another_holder_wait_then_give_up(paths):
    """flock locks belong to an open file, so a second open in the same
    process stands in for another process."""
    with task_lock(paths, "t1"):
        with pytest.raises(TaskLockTimeout, match="locked by another"):
            with task_lock(paths, "t1", wait_s=0.1):
                pass  # pragma: no cover - never entered
    with task_lock(paths, "t1", wait_s=0.1):
        pass  # released: free again


def test_waits_for_a_lock_that_is_released(paths, monkeypatch):
    (paths.root / ".locks").mkdir()
    held = paths.root / ".locks" / "t1.lock"
    held.touch()
    fd = os.open(held, os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    sleeps = []

    def release_on_first_sleep(seconds):
        sleeps.append(seconds)
        os.close(fd)

    monkeypatch.setattr(lock.time, "sleep", release_on_first_sleep)
    with task_lock(paths, "t1"):
        pass
    assert sleeps == [lock._POLL_S]


def test_other_tasks_are_not_blocked(paths):
    with task_lock(paths, "t1"):
        with task_lock(paths, "t2", wait_s=0):
            pass


def test_unsafe_id_is_refused(paths):
    with pytest.raises(JournalPathError, match="unsafe task id"):
        with task_lock(paths, "../x"):
            pass  # pragma: no cover - never entered


def test_no_journal_creates_nothing(tmp_path):
    paths = JournalPaths(root=tmp_path / "journal")
    with pytest.raises(JournalPathError, match="no journal at"):
        with task_lock(paths, "t1"):
            pass  # pragma: no cover - never entered
    assert not paths.root.exists()


@pytest.mark.parametrize("blocker", ["locks-dir-is-a-file", "lock-is-a-dir"])
def test_a_lock_that_cannot_be_opened_is_a_journal_path_error(paths, blocker):
    """L4: a read-only or damaged journal is a one-line refusal for the
    callers (which report JournalPathError and exit 1), not a traceback
    from mkdir or open."""
    if blocker == "locks-dir-is-a-file":
        (paths.root / lock.LOCK_DIR).write_text("not a folder")
    else:
        (paths.root / lock.LOCK_DIR / "t1.lock").mkdir(parents=True)
    with pytest.raises(JournalPathError, match="cannot lock task 't1': "):
        with task_lock(paths, "t1"):
            pass  # pragma: no cover - never entered
