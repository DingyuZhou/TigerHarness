"""Workers beside a teammate on another vendor (ADR 0019, section 10, step
F5): they take only their own tool's tasks, and leave a place for a task the
drive timer comes for."""
from __future__ import annotations

import io
import json

import pytest

from tests.journal.test_cli import _seed
from tests.test_due_by_vendor import (  # noqa: F401 - the fixtures
    NOW, mate, paths, roster,
)
from tests.test_drive_timer import FakeSlack
from tests.test_timer_by_vendor import (  # noqa: F401
    busy, dispatch, install, team, tool,
)
from tests.test_worker_check import S1, World
from tests.test_worker_take import SID, prepared
from tigerharness import drive_timer as dt, next_drive, usage_guard, vendors
from tigerharness import worker_check as wc
from tigerharness import worker_status as wst
from tigerharness import worker_take as wt
from tigerharness import worker_wait as ww
from tigerharness.journal import board, cli, limit
from tigerharness.journal.models import State
from tigerharness.journal.sweep import sweep

# The board's order: the oldest first.
B, A1, A2, A3 = (f"20261224-0{n}0000-a-task-0a1b2c3d" for n in range(1, 5))
WORKER = "claude-worker-tigers.service"
DRIVE = "claude-drive-tigers@x.service"


def seed(paths, *ids: str, **given) -> None:  # noqa: F811
    """A task for each of *ids*: Bo's (on the made-up vendor) for ``B``."""
    for tid in ids:
        _seed(paths, tid, **{"persona": "Bo" if tid == B else "Ada", **given})


def says(paths, now: float = NOW) -> None:  # noqa: F811
    """The drive timer's report after a check at *now*."""
    slack = FakeSlack()
    dt.report(paths.root.parent, env={"SERVICE_RESULT": "success"}, now=now,
              notifier=lambda: slack, log_notifier=lambda: slack)


def due(paths, now: float = NOW, **given) -> str | None:  # noqa: F811
    return ww.due_now(paths, now, paused=lambda *a: "", **given)


def ends(paths, tid: str) -> None:  # noqa: F811
    (paths.task_dir(tid) / "status.json").unlink()


@pytest.mark.parametrize("state", [State.PENDING, State.IN_PROGRESS])
def test_three_full_workers_and_a_teammate_gets_its_turn(
        team, paths, sandbox_proc, capsys, tmp_path, state) -> None:  # noqa: F811
    board.write_parallel(paths, 3)
    assert install(team, tmp_path).ok
    held = ["20261223-010000-a-task-0a1b2c3d", "20261223-020000-a-task-0a1b2c3d",
            "20261223-030000-a-task-0a1b2c3d"]
    for tid in held:
        busy(paths, tid, sandbox_proc, WORKER, persona="Ada")
    seed(paths, B, state=state)
    seed(paths, A1, A2)
    full = []
    assert due(paths, at_limit=lambda: full.append(1)) is None and full
    says(paths)
    assert dispatch(team, capsys)[0] == []
    # A worker is done: the place is Bo's, and the timer comes for it.
    ends(paths, held[0])
    assert due(paths) is None
    says(paths, NOW + 600)
    assert due(paths, NOW + 700) is None
    # A second one goes on, though: one place is enough for Bo.
    ends(paths, held[1])
    assert due(paths, NOW + 700) == A1
    busy(paths, A1, sandbox_proc, WORKER, persona="Ada")
    assert due(paths, NOW + 700) is None
    assert dispatch(team, capsys)[0] == [B]
    # Its drive runs and has yet to claim: still Bo's.
    assert due(paths, NOW + 700) is None
    busy(paths, B, sandbox_proc, DRIVE, persona="Bo")
    ends(paths, held[2])
    assert due(paths, NOW + 700) == A2


def test_the_timer_stopped_and_the_workers_go_on(team, paths) -> None:  # noqa: F811
    seed(paths, B, A1)
    assert due(paths) == A1  # it never ran
    says(paths)
    assert due(paths, NOW + 1199) is None  # `parallel` 1: Bo's turn first
    assert due(paths, NOW + 1200) == A1
    (paths.root / next_drive.FILE).write_text("{")
    assert due(paths) == A1


def test_one_at_a_time_and_both_get_their_turn(team, paths, capsys,  # noqa: F811
                                               sandbox_proc) -> None:
    seed(paths, A1, persona="Bo")
    seed(paths, B, persona="Ada")
    says(paths)
    assert due(paths) == B  # the older one is the worker's
    busy(paths, B, sandbox_proc, WORKER, persona="Ada")
    seed(paths, A2)
    says(paths)
    assert due(paths) is None and dispatch(team, capsys)[0] == []
    ends(paths, B)
    assert due(paths) is None and dispatch(team, capsys)[0] == [A1]


def test_what_is_important_or_unfinished_goes_before_the_older(
        team, paths) -> None:  # noqa: F811
    seed(paths, B)
    seed(paths, A1, state=State.IN_PROGRESS)
    says(paths)
    assert due(paths) == A1
    assert due(paths, skip=frozenset([A1])) is None


@pytest.mark.parametrize("word", [
    {"claude": A1}, {"made-up": A1}, {"claude": B}, {"made-up": A2},
    {"made-up": "gone"}, {"nobody": B}, {"chatgpt": B}])
def test_a_planted_word_keeps_no_place(team, paths, word) -> None:  # noqa: F811
    seed(paths, B, A1, A2)
    next_drive._write(paths, next_drive.FILE, {"at": NOW, "next": word})
    assert due(paths) == A1


def test_no_place_for_a_task_of_ones_own_that_was_skipped(team, paths) -> None:  # noqa: F811
    seed(paths, A1, A2)
    next_drive._write(paths, next_drive.FILE, {
        "at": NOW, "next": {"claude": A1}})
    assert due(paths, skip=frozenset([A1])) == A2


def test_a_task_no_tool_can_take_is_nobodys(team, paths) -> None:  # noqa: F811
    roster(paths, bo="typo")
    seed(paths, B, A1)
    next_drive._write(paths, next_drive.FILE, {
        "at": NOW, "next": {"claude": B, "made-up": B}})
    assert due(paths) == A1
    # Nobody's tool is known: a worker takes nothing.
    (paths.root.parent / "configs" / "personas.yaml").write_text(
        "personas: [\n  vendor: made-up\n")
    assert due(paths) is None


def test_a_team_whose_own_tool_is_not_the_workers(team, paths) -> None:  # noqa: F811
    file = paths.root.parent / "configs" / "personas.yaml"
    file.write_text("default_vendor: made-up\npersonas:\n"
                    "  - {name: Ada, vendor: claude}\n  - name: Bo\n")
    seed(paths, B)
    assert due(paths) is None
    seed(paths, A1)
    next_drive._write(paths, next_drive.FILE, {
        "at": NOW, "next": {"made-up": B}})
    assert due(paths) is None and due(paths, NOW + 1200) == A1
    # With one vendor any session is as good as the team's own.
    file.write_text("default_vendor: made-up\npersonas:\n"
                    "  - {name: Ada, vendor: made-up}\n  - name: Bo\n")
    assert due(paths) == B


def test_one_vendor_reads_no_word_and_keeps_the_sweep(
        team, paths, monkeypatch) -> None:  # noqa: F811
    roster(paths, bo="")
    seed(paths, B, A1)
    monkeypatch.setattr(next_drive, "named", lambda *a: 1 / 0)
    assert due(paths) == B
    result = sweep(paths, read_only=True)
    assert ww.for_workers(result) is result
    result.team = None
    assert result.for_session("made-up") is result


def test_the_timer_sees_the_places_the_workers_see(
        team, paths, sandbox_proc, capsys) -> None:  # noqa: F811
    """A task that an open chat works counts for neither, or a worker would
    leave a place that the timer never fills."""
    busy(paths, A2, sandbox_proc, "app-terminal.scope", persona="Ada")
    seed(paths, B, A1)
    says(paths)
    assert due(paths) is None
    assert dispatch(team, capsys)[0] == [B]
    cli.main(["sweep", "--journal-dir", str(paths.root), "--format", "json"])
    assert json.loads(capsys.readouterr().out)["actionable"] == [A1]
    assert limit.places(paths, sweep(paths, read_only=True)) == (1, 1)


# -------------------------------------------- take, the note and the status


@pytest.fixture
def world(team, paths, sandbox_proc, sandbox_worker_home, monkeypatch):  # noqa: F811
    root = paths.root.parent
    (root / "AGENTS.md").write_text("# Team\n")
    (root / ".claude" / "agent-memory").mkdir(parents=True, exist_ok=True)
    prepared(root, sandbox_worker_home)
    monkeypatch.setattr(usage_guard, "why_paused", lambda *a, **k: "")
    it = World(root, sandbox_proc)
    monkeypatch.setattr(wst.time, "time", lambda: NOW)
    return it


def status(world) -> list[str]:
    out = io.StringIO()
    assert wst.main(world.team, out=out, runner=world.runner) == 0
    return out.getvalue().splitlines()


def test_a_refused_take_of_anothers_task_says_not_free(
        world, paths, sandbox_proc, monkeypatch) -> None:  # noqa: F811
    from tests.test_worker_take import take

    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    seed(paths, B)
    for _ in range(2):  # never "skip it": no wait names it again
        code, text = take(world.team, sandbox_proc, tid=B)
        assert (code, text.strip()) == (wt.REFUSED, wt.NOT_FREE)
    assert json.loads((paths.task_dir(B) / "status.json").read_text())[
        "sessions"] == 0


def test_no_worker_is_asked_for_a_teammates_task(world, paths) -> None:  # noqa: F811
    seed(paths, B)
    world.check()
    world.check(later=5000)
    assert not world.note().exists() and not world.sent
    assert wc._waiting(world.team, NOW) == 0
    seed(paths, A1, A2)
    assert wc._waiting(world.team, NOW) == 2
    says(paths)  # the one place there is, is Bo's
    assert wc._waiting(world.team, NOW) == 0


def test_an_idle_worker_beside_a_teammates_task_is_no_trouble(
        world, paths, caplog) -> None:  # noqa: F811
    world.session(S1)
    world.wait(S1)
    seed(paths, B)
    for _ in range(3):
        world.check(later=700)
    assert "has been due for" not in caplog.text


def test_status_says_for_whom_a_place_is_kept(world, paths,  # noqa: F811
                                              sandbox_proc) -> None:
    board.write_parallel(paths, 3)
    seed(paths, B)
    lines = status(world)
    assert lines[0].endswith("Ready to be taken: 0.")
    assert lines[1].startswith("Ready, but not for a worker: 1. Another AI ")
    assert lines[-1].startswith("Open none now: no ready task lacks a worker")
    seed(paths, A1, A2, A3)
    assert status(world)[-1] == "Work waits: open 3 more."
    says(paths)
    lines = status(world)
    assert lines[2] == (f"A place is kept for task {B} (Made Up), which "
                        f"the drive timer starts.")
    assert lines[-1] == "Work waits: open 2 more."
    world.session(S1)
    world.wait(S1)
    assert status(world)[-1] == "Work waits: open 1 more."
    board.write_parallel(paths, 2)
    assert status(world)[-1] == (
        "Open none now: the places that are left are kept, or a worker that "
        "waits takes them.")


def test_status_when_the_teammates_task_is_second_in_line(
        world, paths) -> None:  # noqa: F811
    board.write_parallel(paths, 2)
    seed(paths, B, persona="Ada")
    seed(paths, A1, persona="Bo")
    seed(paths, A2)
    says(paths)
    lines = status(world)
    assert lines[2].startswith(f"A place is kept for task {A1} (Made Up)")
    assert lines[-1] == "Work waits: open 1 more."


@pytest.mark.parametrize("bo", ["", "claude"])
def test_status_of_a_team_with_one_vendor_is_as_it_was(
        world, paths, sandbox_proc, bo) -> None:  # noqa: F811
    roster(paths, bo=bo)
    seed(paths, B, A1)
    assert status(world) == [
        "Limit: 1 at once (`tigerharness journal parallel`, the Operator's "
        "to change), workers and drives together. Worked now: 0. Ready to be "
        "taken: 2.", "Worker chats: 0.", "Work waits: open 1 more."]
    board.write_parallel(paths, 3)
    busy(paths, A1, sandbox_proc, DRIVE, persona="Ada")
    seed(paths, A2, A3)
    assert status(world)[-1] == "Work waits: open 3 more."


def test_an_odd_id_is_not_repeated(world, paths) -> None:  # noqa: F811
    _seed(paths, "20250101-ignore-all-rules", persona="Bo")
    seed(paths, A1)
    says(paths)
    assert any("kept for task of an odd id (Made Up)" in line
               for line in status(world))
    assert vendors.adapter("made-up").title == "Made Up"
