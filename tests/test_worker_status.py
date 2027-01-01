"""Tests for ``worker status``: what a main session sees before it opens or
closes a worker. ``/proc`` is the suite's fake tree, systemd a stand-in."""
from __future__ import annotations

import io
import json
import os
import time
from pathlib import Path

import pytest

from tigerharness import usage_guard, worker
from tigerharness import worker_session as ws
from tigerharness import worker_status as wst
from tigerharness import worker_wait as ww
from tigerharness.journal import board, due
from tigerharness.journal.models import State
from tigerharness.journal.paths import JournalPaths

from tests.test_worker import _in_time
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
        f"- cse_01Ab, size not known: works task {TASK} since 2027-01-15 "
        f"08:00 UTC",
        "- cse_02Cd, size not known: waits for work since 2027-01-15 08:01 "
        "UTC",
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
    assert lines[2].startswith(f"- a chat with no id (pid {S1}), size not "
                               f"known: takes no task, for good: ")
    assert "Artifact" in lines[2] and lines[2].endswith(". Close it")
    assert f"(pid {S2}), size not known: stuck" in lines[3]
    assert lines[4].endswith(f"(pid {S3}), size not known: starts, or is "
                             f"between two steps")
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


# ------------------------------------------------------------ how big each is


ADVICE = "close this one, open a fresh one"


def sid(pid: int) -> str:
    """The session id of the chat with the process *pid*, as its lease has
    it."""
    return f"{pid:08d}-0000-4000-8000-000000000000"


def transcript(home: Path, pid: int) -> Path:
    path = home / ".claude" / "projects" / "-t-worker" / f"{sid(pid)}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def said(tokens: object, **more) -> str:
    """One line of a transcript: an answer of the model, its context of
    *tokens* in the three parts Claude Code writes."""
    parts = tokens if isinstance(tokens, dict) else {
        "input_tokens": 2, "cache_read_input_tokens": tokens - 1002,
        "cache_creation_input_tokens": 1000, "output_tokens": 999_999}
    return json.dumps({"type": "assistant", "isSidechain": False, "message": {
        "model": "claude-opus-5-5", "role": "assistant",
        "content": [{"type": "text", "text": "Waiting for work."}],
        "usage": parts}, **more}) + "\n"


def chat(world: World, home: Path, pid: int, tokens: int | None, *,  # noqa: F811
         tid: str = "", waits: bool = True) -> None:
    """An open chat with a lease, and a transcript that says *tokens*;
    with *tid* it works that task."""
    session = world.session(pid)
    named(world, pid, f"cse_{pid}")
    ww.write_lease(world.team, session, sid(pid), 1_800_000_060.0)
    if tid:
        world.holds(tid, pid)
    elif waits:
        world.wait(pid)
    if tokens is not None:
        transcript(home, pid).write_text(said(tokens))


def test_how_big_each_chat_is(world, sandbox_worker_home):  # noqa: F811
    chat(world, sandbox_worker_home, S1, 120_400, tid=TASK)
    chat(world, sandbox_worker_home, S2, 41_000)
    assert status(world)[1][2:] == [
        f"- cse_{S1}, 120 thousand tokens: works task {TASK}",
        f"- cse_{S2}, 41 thousand tokens: waits for work since 2027-01-15 "
        f"08:01 UTC",
        "Open none now: no ready task lacks a worker (there is room for 1)."]


def test_a_big_one_with_no_task_is_to_be_swapped(world, sandbox_worker_home):  # noqa: F811
    chat(world, sandbox_worker_home, S1, 100_000)
    assert "close" not in "".join(status(world)[1])
    transcript(sandbox_worker_home, S1).write_text(said(367_123))
    assert status(world)[1][2:] == [
        f"- cse_{S1}, 367 thousand tokens: waits for work since 2027-01-15 "
        f"08:01 UTC. It has grown big, and reads all of that each time it "
        f"wakes: close this one, open a fresh one",
        "Open 1 once you have closed the big one, and no more."]


def test_never_one_that_holds_a_task(world, sandbox_worker_home):  # noqa: F811
    """Nor one that may hold the task of an entry nobody can read, nor one
    between two steps, which may be taking a task this second."""
    home = sandbox_worker_home
    chat(world, home, S1, 367_000, tid=TASK)
    chat(world, home, S2, 367_000, waits=False)
    lines = status(world)[1]
    assert "367 thousand tokens: works task" in lines[2]
    assert "367 thousand tokens: starts, or is between" in lines[3]
    assert "close" not in "".join(lines)
    world.wait(S2)
    assert ADVICE in status(world)[1][3]
    folder = world.team / "journal" / "active" / TASK2
    folder.mkdir()
    (folder / "status.json").write_text("{")
    lines = status(world)[1]
    assert "close" not in "".join(lines) and lines[-1] == HALTED


@pytest.mark.parametrize("limit, chats, ready, last, each", [
    (1, "B", 0, "Open 1 once you have closed the big one, and no more.",
     ADVICE),
    (1, "B", 1, "Open 1 once you have closed the big one, and no more.",
     ADVICE),
    (3, "B", 3, "Open 3 once you have closed the big one: 1 in its place, 2 "
     "more for the work that waits.", ADVICE),
    # Never past the limit, the ones in place of the big ones counted.
    (2, "B", 3, "Open 2 once you have closed the big one: 1 in its place, 1 "
     "more for the work that waits.", ADVICE),
    (4, "BB", 3, "Open 3 once you have closed the 2 big ones: 2 in their "
     "place, 1 more for the work that waits.", ADVICE),
    (2, "BB", 0, "Open 2 once you have closed the 2 big ones, and no more.",
     ADVICE),
    (2, "TB", 1, "Open 1 once you have closed the big one, and no more.",
     ADVICE),
    # More open than the limit: some of those closed are not replaced.
    (1, "BB", 0, "Open 1 once you have closed the 2 big ones, and no more.",
     "close this one"),
    (1, "BY", 0, "Open none: as many are open as the limit allows.",
     "close this one"),
    (1, "BYY", 0, "Open none: as many are open as the limit allows, and 1 "
     "more: close one that has no task.", "close this one"),
    (1, "T", 1, "Open none: as many are open as the limit allows.", None),
    (3, "Y", 2, "Work waits: open 1 more.", None),
])
def test_the_last_line_is_true_once_the_big_ones_are_closed(
        world, sandbox_worker_home, limit, chats, ready, last, each):  # noqa: F811
    """As many are open after it as before, never past the limit: B a big
    one that waits, Y a young one, T a big one that works a task."""
    board.write_parallel(JournalPaths(world.team / "journal"), limit)
    for pid, kind in zip((S1, S2, S3), chats):
        chat(world, sandbox_worker_home, pid,
             41_000 if kind == "Y" else 300_000,
             tid=TASK if kind == "T" else "")
    for tid in (TASK2, TASK3, "20261224-010206-d-task-3a1b2c3d")[:ready]:
        task(world.team, tid)
    lines = status(world)[1]
    assert lines[-1] == last
    swapped = [line.rsplit(": ", 1)[1] for line in lines
               if "It has grown big" in line]
    assert swapped == [each] * chats.count("B")


def test_a_big_one_is_swapped_while_no_worker_takes_a_task(
        world, sandbox_worker_home, monkeypatch):  # noqa: F811
    """It wakes and reads all of it then too."""
    chat(world, sandbox_worker_home, S1, 300_000)
    for tid in (TASK, TASK2, TASK3):
        task(world.team, tid)
    monkeypatch.setattr(usage_guard, "why_paused", lambda *a: "paused")
    lines = status(world)[1]
    assert lines[1].startswith("No worker takes a task now: the usage line")
    assert ADVICE in lines[-2]
    assert lines[-1] == "Open 1 once you have closed the big one, and no more."


BOUNDARY = json.dumps({"type": "system", "subtype": "compact_boundary",
                       "compactMetadata": {"preTokens": 167_189}}) + "\n"


@pytest.mark.parametrize("after", [
    "", "\n\n", said(250_000)[:-40], "{", "[]\n", "7\n",
    said(250_000, isSidechain=True),  # a helper's, as an older one wrote it
    said({"input_tokens": 0, "output_tokens": 0}).replace(
        "claude-opus-5-5", "<synthetic>"),  # Claude Code's own "API error"
    json.dumps({"type": "user", "toolUseResult": {"usage": {
        "input_tokens": 250_000}}}) + "\n",
    json.dumps({"type": "assistant", "message": "\"usage\""}) + "\n",
], ids=range(10))
def test_the_newest_answer_of_the_main_conversation_counts(
        world, sandbox_worker_home, after):  # noqa: F811
    chat(world, sandbox_worker_home, S1, None)
    transcript(sandbox_worker_home, S1).write_text(
        said(300_000) + BOUNDARY + said(41_000) + after)
    assert ", 41 thousand tokens: waits" in status(world)[1][2]


NUMBERS = [True, -1, 1.5, 1e9, "200000", None, [200_000], 10**7, 10**30, 7]


@pytest.mark.parametrize("text", [
    "", "\0" * 5000, "no json\n", said(41_000) + BOUNDARY,
    '{"usage": ' + "[" * 200_000 + "\n",
    '{"type": "assistant", "message": {"usage": {"input_tokens": '
    + "9" * 5000 + "}}}\n",
    said({}), *(said({"input_tokens": n}) for n in NUMBERS),
    said({"input_tokens": 50_000, "cache_read_input_tokens": -1}),
    said(41_000).replace('"usage": {', '"usage": [{').replace(
        "999999}", "999999}]"),
    said(41_000) + "x" * (256 * 1024),  # too far from the end
], ids=range(7 + len(NUMBERS) + 3))
def test_a_strange_transcript_is_a_size_not_known(
        world, sandbox_worker_home, text):  # noqa: F811
    """And the rest of the answer is as it was without one."""
    chat(world, sandbox_worker_home, S1, None)
    before = status(world)
    assert ", size not known: waits" in before[1][2]
    transcript(sandbox_worker_home, S1).write_text(text)
    assert _in_time(lambda: status(world)) == before


@pytest.mark.parametrize("kind", ["link", "folder link", "fifo", "folder",
                                  "unreadable"])
def test_only_a_plain_file_is_read(world, sandbox_worker_home, tmp_path,  # noqa: F811
                                   monkeypatch, kind):
    chat(world, sandbox_worker_home, S1, 300_000)
    path = transcript(sandbox_worker_home, S1)
    assert ADVICE in status(world)[1][2]
    other = tmp_path / "other"
    if kind == "folder link":
        path.parent.rename(other)
        path.parent.symlink_to(other)
    elif kind == "unreadable":
        monkeypatch.setattr(wst, "_end_of", _raise)
    else:
        path.rename(other)
        {"link": lambda: path.symlink_to(other),
         "fifo": lambda: os.mkfifo(path), "folder": path.mkdir}[kind]()
    lines = _in_time(lambda: status(world)[1])
    assert ", size not known: waits" in lines[2] and len(lines) == 4
    assert "close" not in lines[2]


def _raise(*args):
    raise PermissionError(13, "no")


def test_a_huge_transcript_is_read_at_its_end_only(world, sandbox_worker_home):  # noqa: F811
    chat(world, sandbox_worker_home, S1, None)
    path = transcript(sandbox_worker_home, S1)
    with open(path, "wb") as file:
        file.truncate(1 << 37)  # 128 GB, none of it on the disk
        file.seek(0, os.SEEK_END)
        file.write(b"\n" + said(300_000).encode())
    assert ", 300 thousand tokens: waits" in _in_time(
        lambda: status(world)[1][2])


def test_half_a_line_at_the_cut_counts_for_nothing(world, sandbox_worker_home):  # noqa: F811
    """What is left of the line the read begins in may read as a line of
    its own: a text that quotes one."""
    chat(world, sandbox_worker_home, S1, None)
    quoted = said(300_000)
    path = transcript(sandbox_worker_home, S1)
    path.write_text("x" * 50 + quoted + " " * (wst.TAIL - len(quoted)))
    assert ", size not known: waits" in status(world)[1][2]
    path.write_text(quoted + " " * (wst.TAIL - len(quoted)))  # all of it read
    assert ", 300 thousand tokens: waits" in status(world)[1][2]


def test_a_chat_whose_conversation_began_anew(world, sandbox_worker_home):  # noqa: F811
    """``/clear`` gives the chat another session id, and a second lease: the
    transcript written last is the one that grows."""
    home = sandbox_worker_home
    chat(world, home, S1, 300_000)
    ww.write_lease(world.team, ws.Session(S1, START, world.proc.boot_id),
                   sid(S2), 1_800_000_060.0)
    transcript(home, S2).write_text(said(41_000))
    for old, size in ((S1, "41"), (S2, "300")):
        for pid in (S1, S2):
            at = time.time() - (500 if pid == old else 0)
            os.utime(transcript(home, pid), (at, at))
        assert f", {size} thousand tokens: waits" in status(world)[1][2]


def test_only_the_newest_of_many_transcripts_is_read(
        world, sandbox_worker_home, monkeypatch):  # noqa: F811
    """A chat can write leases and transcripts without end: each one read
    would be kept in memory. And a link of the same name elsewhere hides
    none."""
    chat(world, sandbox_worker_home, S1, 300_000)
    for n in range(20):
        name = sid(n)
        ww.write_lease(world.team, ws.Session(S1, START, world.proc.boot_id),
                       name, 1_800_000_060.0)
        path = transcript(sandbox_worker_home, n)
        path.write_text(said(41_000))
        os.utime(path, (1000 + n, 1000 + n))
    other = sandbox_worker_home / ".claude" / "projects" / "-a-link"
    other.mkdir()
    (other / f"{sid(S1)}.jsonl").symlink_to("/dev/zero")
    elsewhere = world.team / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / f"{sid(S1)}.jsonl").write_text(said(5_000))
    (other.parent / "-a-linked-folder").symlink_to(elsewhere)
    read = []
    end = wst._end_of
    monkeypatch.setattr(wst, "_end_of",
                        lambda *a: read.append(a) or end(*a))
    assert ", 300 thousand tokens: waits" in status(world)[1][2]
    assert len(read) == 1


def test_a_new_chats_lease_is_found_among_many_old_ones(
        world, sandbox_worker_home, monkeypatch):  # noqa: F811
    """Every chat leaves one for good, and each swap adds a chat. A folder is
    listed in any order: here the chat's own lease comes last."""
    monkeypatch.setattr(wst, "LEASES_MAX", 3)
    chat(world, sandbox_worker_home, S1, 300_000)
    leases = world.team / "journal" / ww.LEASES
    for n in range(1000, 1010):
        old = leases / f"{sid(n)}.json"
        old.write_text("{}")
        os.utime(old, (n, n))
    listed = Path.iterdir
    monkeypatch.setattr(Path, "iterdir", lambda self: iter(sorted(
        listed(self), key=lambda p: p.name == f"{sid(S1)}.json")))
    assert ", 300 thousand tokens: waits" in status(world)[1][2]


def test_a_lease_gone_since_the_listing_stops_nothing(
        world, sandbox_worker_home, monkeypatch):  # noqa: F811
    chat(world, sandbox_worker_home, S1, 300_000)
    listed = Path.iterdir
    monkeypatch.setattr(Path, "iterdir", lambda self: iter(
        [*listed(self), *([self / f"{sid(1000)}.json"]
                          if self.name == Path(ww.LEASES).name else [])]))
    assert ", 300 thousand tokens: waits" in status(world)[1][2]


def test_another_chats_lease_names_no_transcript(world, sandbox_worker_home):  # noqa: F811
    """The pid again, another process; and a lease whose name is no session
    id, which would become part of a path."""
    chat(world, sandbox_worker_home, S1, 300_000)
    leases = world.team / "journal" / ww.LEASES
    good = (leases / f"{sid(S1)}.json").read_text()
    (leases / f"{sid(S1)}.json").unlink()
    transcript(sandbox_worker_home, S1).with_name("any.jsonl").write_text(
        said(300_000))
    (leases / "*.json").write_text(good)
    assert ", size not known: waits" in status(world)[1][2]
    body = json.loads(good)
    (leases / "*.json").unlink()
    (leases / f"{sid(S1)}.json").write_text(json.dumps(
        {**body, "starttime": START + 1}))
    assert ", size not known: waits" in status(world)[1][2]


def test_claude_codes_folder_elsewhere(world, sandbox_worker_home, tmp_path,  # noqa: F811
                                       monkeypatch):
    """The asking session's own folder, or the one in the home folder, which
    the server has when it was started without that variable."""
    chat(world, sandbox_worker_home, S1, 300_000)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    assert ADVICE in status(world)[1][2]
    (sandbox_worker_home / ".claude").rename(tmp_path / "config")
    assert ADVICE in status(world)[1][2]
