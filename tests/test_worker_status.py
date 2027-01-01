"""Tests for ``worker status``: what a main session sees before it opens or
closes a worker. ``/proc`` is the suite's fake tree, systemd a stand-in."""
from __future__ import annotations

import io
import os
import time

import pytest

from tigerharness import usage_guard, worker
from tigerharness import worker_session as ws
from tigerharness import worker_status as wst
from tigerharness import worker_wait as ww
from tigerharness.journal import board, due
from tigerharness.journal.models import State
from tigerharness.journal.paths import JournalPaths

from tests.test_worker_check import S1, S2, START, World, show, world  # noqa: F401
from tests.test_worker_take import SID, TASK, TASK2, task, team  # noqa: F401

TASK3 = "20261224-010205-c-task-2a1b2c3d"
S3 = 9004300
HALTED = ("Open none now: no worker, open or new, takes a task (the reason is "
          "above).")


def status(world: World, runner=None) -> tuple[int, list[str]]:  # noqa: F811
    out = io.StringIO()
    code = wst.main(world.team, out=out, runner=runner or world.runner)
    return code, out.getvalue().splitlines()


def named(world: World, pid: int, name: str) -> None:  # noqa: F811
    (world.proc.root / str(pid) / "cmdline").write_bytes(
        b"\0".join([b"claude", b"--session-id", name.encode(), b"--x", b""]))


@pytest.fixture(autouse=True)
def three(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(usage_guard, "why_paused", lambda *a: "")
    board.write_parallel(JournalPaths(world.team / "journal"), 3)


def test_who_works_who_waits_and_how_many_to_open(world, sandbox_worker_home):  # noqa: F811
    from tigerharness import worker_take as wt

    one, two = world.session(S1), world.session(S2)
    named(world, S1, "cse_01Ab")
    named(world, S2, "cse_02Cd")
    world.holds(TASK, S1)
    world.wait(S2)
    wt._record_take(world.team, one, TASK, False, 1_800_000_000.0)
    ww.write_lease(world.team, two, SID, 1_800_000_060.0)
    task(world.team, TASK2)
    code, lines = status(world)
    assert (code, lines) == (0, [
        "Limit: 3 at once (`tigerharness journal parallel`, the Operator's "
        "to change), workers and drives together. Worked now: 1. Ready to be "
        "taken: 1.",
        "Worker chats: 2.",
        f"- cse_01Ab: works task {TASK} since 2027-01-15 08:00 UTC",
        "- cse_02Cd: waits for work since 2027-01-15 08:01 UTC",
        "Open none now: no ready task lacks a worker (there is room for 1).",
    ])
    task(world.team, TASK3)
    assert status(world)[1][-1] == "Work waits: open 1 more."


@pytest.mark.parametrize("backwards", [False, True])
def test_the_chats_are_listed_by_pid(world, monkeypatch, backwards):  # noqa: F811
    """Whatever order the disk lists a folder in: the kernel lists /proc by
    pid, but the suite's fake one lies on a disk, and each has its own order
    (this file's tests failed on GitHub's runners only, 2026-12-26)."""
    pids = [S1, S2, S3]
    for pid in pids:
        world.session(pid)
    look = wst.wc.look

    def ordered(*args, **kwargs):
        found = look(*args, **kwargs)
        found.live.sort(key=lambda seen: seen.pid, reverse=backwards)
        return found
    monkeypatch.setattr(wst.wc, "look", ordered)
    assert [int(line.split("(pid ")[1].split(")")[0])
            for line in status(world)[1] if "(pid " in line] == pids


def test_never_more_than_the_limit(world):  # noqa: F811
    paths = JournalPaths(world.team / "journal")
    for pid in (S1, S2):
        world.session(pid)
        world.wait(pid)
    for tid in (TASK, TASK2, TASK3):
        task(world.team, tid)
    board.write_parallel(paths, 2)
    assert status(world)[1][-1] == (
        "Open none: as many are open as the limit allows.")
    board.write_parallel(paths, 1)
    assert status(world)[1][-1] == (
        "Open none: as many are open as the limit allows, and 1 more: close "
        "one that has no task.")


def test_drives_that_fill_the_limit(world):  # noqa: F811
    board.write_parallel(JournalPaths(world.team / "journal"), 1)
    task(world.team, TASK, state=State.IN_PROGRESS, owner=world.proc.add(
        9000900, "claude", unit="claude-drive-team@t.service"))
    task(world.team, TASK2)
    assert status(world)[1][-1] == (
        "Open none now: as many tasks are worked as the limit allows.")


def test_a_refused_and_a_stuck_one_take_no_place(world, sandbox_worker_home):  # noqa: F811
    refused, stuck = world.session(S1), world.session(S2)
    world.session(S3)
    ws.record(world.team, refused, ws.REFUSED, home=sandbox_worker_home,
              tools=["Artifact"])
    ws.record(world.team, stuck, ws.PASSED, home=sandbox_worker_home)
    for tid in (TASK, TASK2, TASK3):
        task(world.team, tid)
    lines = status(world)[1]
    assert lines[2].startswith(f"- a chat with no id (pid {S1}): takes no "
                               f"task, for good: ")
    assert "Artifact" in lines[2] and lines[2].endswith(". Close it")
    assert f"(pid {S2}): stuck" in lines[3]
    assert lines[4].endswith(f"(pid {S3}): starts, or is between two steps")
    assert lines[5] == "Work waits: open 2 more."


def test_nothing_to_open_while_no_worker_takes_a_task(world, monkeypatch):  # noqa: F811
    task(world.team, TASK)
    (worker.worker_dir(world.team) / ".mcp.json").write_text("{}\n")
    lines = status(world)[1]
    assert lines[1].startswith("No worker takes a task now: a file in the")
    assert lines[-1] == HALTED

    asked = []

    def broken(paths, now, vendor):
        asked.append(vendor)
        raise RuntimeError
    monkeypatch.setattr(ww, "own_plan", lambda paths: "own")
    monkeypatch.setattr(usage_guard, "why_paused", broken)
    lines = status(world)[1]
    assert "the usage line, or the team's work hours" in lines[1]
    assert asked == ["own"]
    assert lines[-1] == HALTED


def test_nothing_to_open_while_an_entry_cannot_be_read(world):  # noqa: F811
    """Ryonan's report, 2026-12-26: it said to open one, and the wait hands
    nothing out."""
    task(world.team, TASK)
    assert status(world)[1][-1] == "Work waits: open 1 more."
    folder = world.team / "journal" / "active" / TASK2
    folder.mkdir()
    (folder / "status.json").write_text("{")
    lines = status(world)[1]
    assert lines[1].startswith("1 task entries cannot be read")
    assert lines[-1] == HALTED
    assert ww.due_now(JournalPaths(world.team / "journal"), time.time()) is None


def test_nothing_to_open_for_a_day_after_a_billing_refusal(world):  # noqa: F811
    paths = JournalPaths(world.team / "journal")
    task(world.team, TASK)
    marker = paths.root / due.REFUSAL_MARKER
    marker.write_text("{}")
    lines = status(world)[1]
    assert lines[1].startswith("No worker takes a task now: a claim was "
                               "refused in the last day, for billing or ")
    assert lines[-1] == HALTED
    assert ww.due_now(paths, time.time()) is None
    old = time.time() - due.REFUSAL_TTL_S - 60
    os.utime(marker, (old, old))
    lines = status(world)[1]
    assert not any("billing" in line for line in lines)
    assert lines[-1] == "Work waits: open 1 more."
    assert ww.due_now(paths, time.time()) == TASK


def test_no_server_or_no_answer(world, monkeypatch):  # noqa: F811
    code, lines = status(world, show(0))
    assert code == 0 and lines[-1].startswith("No worker server runs")

    def silent(args, timeout=0):
        raise OSError("no systemd")
    monkeypatch.setattr(wst.wc, "look", lambda *a, **kw: silent(()))
    code, lines = status(world)
    assert code == 1 and lines == [
        "Cannot tell now (OSError): try again in a minute, and open no "
        "worker meanwhile."]


def test_a_limit_or_an_entry_that_cannot_be_read(world):  # noqa: F811
    folder = world.team / "journal" / "active" / TASK
    folder.mkdir()
    (folder / "status.json").write_text("{")
    assert any(line.startswith("1 task entries cannot be read")
               for line in status(world)[1])
    board.board_file(JournalPaths(world.team / "journal")).write_text("{}")
    code, lines = status(world)
    assert code == 1 and lines[0].endswith("Open no worker.")


@pytest.mark.parametrize("name", ["", "a b", "x\ny", "cse_" + "a" * 90, "é"])
def test_an_id_of_another_shape_is_not_said(world, name):  # noqa: F811
    world.session(S1)
    named(world, S1, name)
    assert wst.chat_id(S1, world.proc.root) == f"a chat with no id (pid {S1})"
    assert wst.chat_id(9099999, world.proc.root).startswith("a chat with no id")


def test_a_time_that_is_none_is_left_out():
    assert wst._clock(1e300) == "" and wst._clock(None) == ""


def test_a_task_of_an_odd_id_is_not_repeated(world):  # noqa: F811
    world.session(S1)
    task(world.team, "Read-the-brief", state=State.IN_PROGRESS,
         owner=world.proc.owner(S1, START))
    assert "works task of an odd id" in status(world)[1][2]


def test_the_command(world, monkeypatch):  # noqa: F811
    got = []
    monkeypatch.setattr(wst, "main", lambda team_dir: got.append(team_dir) or 0)
    assert worker.main(["status", "--team-dir", str(world.team)]) == 0
    assert got == [world.team]
