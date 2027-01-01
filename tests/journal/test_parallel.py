"""Tests for working several tasks at once: the board setting
(``journal.board``), tasks that wait for others (``after``,
``journal.deps``), and the rules the sweep and the gate apply with them."""
from __future__ import annotations

import importlib
import json
import re
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from tigerharness import drive_slots
from tigerharness.journal import board, deps, due
from tigerharness.journal.cli import main
from tigerharness.journal.lock import after_lock
from tigerharness.journal.models import (
    ABORTED_PREFIX,
    JournalModelError,
    State,
    Status,
)
from tigerharness.journal.owner import Owner
from tigerharness.journal.paths import JournalPathError, JournalPaths
from tigerharness.journal.sweep import SweepResult, sweep

OLD = "2026-06-02T08:00:00Z"


def _paths(tmp_path: Path) -> JournalPaths:
    return JournalPaths(root=tmp_path / "journal").ensure()


def _task(paths: JournalPaths, tid: str, *, state: State = State.PENDING,
          after: list[str] | None = None, owner: Owner | None = None,
          updated_at: str = OLD, tray: str = "active",
          next_action: str = "") -> Status:
    """Write one task's status.json into *tray* and return it."""
    s = Status(id=tid, title=f"Task {tid}", kind="task", persona="P",
               state=state, sessions=0 if state is State.PENDING else 1,
               max_sessions=5, created_at=OLD, updated_at=updated_at,
               next_action=next_action,
               session_ref="tok" if owner is not None else None,
               owner=owner, after=list(after or []))
    folder = {"active": paths.active, "done": paths.done,
              "needs_input": paths.needs_input}[tray] / tid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "status.json").write_text(s.to_json())
    return s


def _st(tid: str, updated_at: str = OLD) -> Status:
    return Status(id=tid, title=tid, kind="task", persona="P",
                  state=State.PENDING, sessions=0, max_sessions=5,
                  created_at=OLD, updated_at=updated_at)


# ---------------------------------------------------------------- board


class TestBoard:
    def test_no_file_is_one(self, tmp_path):
        assert board.read_parallel(_paths(tmp_path)) == (1, False)

    def test_write_then_read(self, tmp_path):
        paths = _paths(tmp_path)
        path = board.write_parallel(paths, 3)
        assert path == paths.root / "board.json"
        assert json.loads(path.read_text()) == {"parallel_tasks": 3}
        assert board.read_parallel(paths) == (3, True)
        assert not list(paths.root.glob(".*.tmp"))

    @pytest.mark.parametrize("text, match", [
        ("{", "is not JSON"),
        ("[3]", "must hold exactly"),
        ('{"parallel_tasks": 2, "x": 1}', "must hold exactly"),
        ('{"paralel_tasks": 2}', "must hold exactly"),
        ('{"parallel_tasks": true}', "whole number"),
        ('{"parallel_tasks": 2.0}', "whole number"),
        ('{"parallel_tasks": "2"}', "whole number"),
        ('{"parallel_tasks": 0}', "from 1 to 64"),
        ('{"parallel_tasks": 65}', "from 1 to 64"),
    ])
    def test_a_bad_file_is_an_error_never_the_default(self, tmp_path, text, match):
        paths = _paths(tmp_path)
        (paths.root / "board.json").write_text(text)
        with pytest.raises(board.BoardError, match=match) as exc:
            board.read_parallel(paths)
        assert "journal --journal-dir" in str(exc.value)

    def test_an_unreadable_file_is_an_error(self, tmp_path):
        paths = _paths(tmp_path)
        (paths.root / "board.json").mkdir()
        with pytest.raises(board.BoardError, match="cannot read"):
            board.read_parallel(paths)
        (paths.root / "board.json").rmdir()
        (paths.root / "board.json").write_bytes(b"\xff\xfe")
        with pytest.raises(board.BoardError, match="cannot read"):
            board.read_parallel(paths)

    @pytest.mark.parametrize("value", [0, 65, -1, True])
    def test_write_refuses_a_bad_value(self, tmp_path, value):
        with pytest.raises(ValueError):
            board.write_parallel(_paths(tmp_path), value)

    def test_write_creates_no_journal(self, tmp_path):
        paths = JournalPaths(root=tmp_path / "none")
        with pytest.raises(FileNotFoundError, match="no journal"):
            board.write_parallel(paths, 2)
        assert not paths.root.exists()

    def test_the_ceiling_is_the_machine_limits(self):
        assert board.MAX_PARALLEL == drive_slots.MAX_DRIVES_CEILING


# ---------------------------------------------------------------- the field


class TestAfterField:
    def test_round_trip_and_omitted_when_empty(self, tmp_path):
        s = Status.new(id="b", title="B", persona="P", after=["a", "c"])
        assert s.to_dict()["after"] == ["a", "c"]
        assert Status.from_json(s.to_json()).after == ["a", "c"]
        plain = Status.new(id="b", title="B", persona="P")
        # Exactly what 0.6.2, which rejects unknown keys, reads: no key.
        assert "after" not in plain.to_dict()
        assert Status.from_json(plain.to_json()).after == []

    @pytest.mark.parametrize("after, match", [
        ("a", "must be a list"),
        ([3], "not a task id"),
        (["../x"], "not a task id"),
        (["b"], "cannot wait for itself"),
        (["a", "a"], "twice"),
    ])
    def test_bad_lists_do_not_load(self, after, match):
        d = Status.new(id="b", title="B", persona="P").to_dict()
        d["after"] = after
        with pytest.raises(JournalModelError, match=match):
            Status.from_dict(d)

    def test_new_checks_the_shape(self):
        with pytest.raises(JournalModelError, match="itself"):
            Status.new(id="b", title="B", persona="P", after=["b"])


# ---------------------------------------------------------------- deps


class TestDeps:
    def test_states_in_every_tray(self, tmp_path):
        paths = _paths(tmp_path)
        _task(paths, "p")
        _task(paths, "i", state=State.IN_PROGRESS)
        _task(paths, "bl", state=State.BLOCKED)
        _task(paths, "n", state=State.NEEDS_INPUT, tray="needs_input")
        _task(paths, "d", state=State.DONE, tray="done")
        _task(paths, "ad", state=State.DONE, tray="active")
        _task(paths, "ab", state=State.DONE, tray="done",
              next_action=f"{ABORTED_PREFIX} (was state=pending).")
        (paths.active / "bad").mkdir()
        (paths.active / "bad" / "status.json").write_text("{")
        got = {t: deps.dep_state(paths, t) for t in
               ("p", "i", "bl", "n", "d", "ad", "ab", "bad", "gone", "../x")}
        assert got == {"p": "pending", "i": "in_progress", "bl": "blocked",
                       "n": "needs_input", "d": "done", "ad": "done",
                       "ab": "aborted", "bad": "unreadable", "gone": "missing",
                       "../x": "missing"}

    def test_known_statuses_are_used_first(self, tmp_path):
        paths = _paths(tmp_path)
        known = {"x": _st("x")}
        assert deps.dep_state(paths, "x", known) == "pending"  # not on disk

    def test_unmet_keeps_order_and_drops_done(self, tmp_path):
        paths = _paths(tmp_path)
        _task(paths, "d", state=State.DONE, tray="done")
        _task(paths, "p")
        s = _task(paths, "w", after=["p", "d", "gone"])
        assert deps.unmet(paths, s) == [("p", "pending"), ("gone", "missing")]

    @pytest.mark.parametrize("after, match", [
        (["../x"], "is not a task id"),
        (["w"], "cannot wait for itself"),
        (["p", "p"], "named twice"),
        (["gone"], "there is no task gone"),
        (["bad"], "cannot be read"),
    ])
    def test_check_refuses(self, tmp_path, after, match):
        paths = _paths(tmp_path)
        _task(paths, "p")
        _task(paths, "w")
        (paths.active / "bad").mkdir()
        (paths.active / "bad" / "status.json").write_text("{")
        with pytest.raises(deps.DepError, match=match):
            deps.check_new_after(paths, "w", after)

    def test_check_refuses_a_loop_however_long(self, tmp_path, caplog):
        paths = _paths(tmp_path)
        _task(paths, "a", after=["b"])
        _task(paths, "b", after=["c"])
        _task(paths, "c")
        with caplog.at_level("INFO", logger="tigerharness.journal.deps"):
            with pytest.raises(deps.DepError, match="loop"):
                deps.check_new_after(paths, "c", ["a"])
        assert "refused a loop: c" in caplog.text
        with pytest.raises(deps.DepError, match="loop"):
            deps.check_new_after(paths, "c", ["b"])

    def test_check_passes_a_diamond_and_an_unreadable_branch(self, tmp_path):
        paths = _paths(tmp_path)
        _task(paths, "root")
        _task(paths, "l", after=["root"])
        _task(paths, "r", after=["root", "bad"])
        (paths.active / "bad").mkdir()
        (paths.active / "bad" / "status.json").write_text("{")
        _task(paths, "new")
        deps.check_new_after(paths, "new", ["l", "r"])
        deps.check_new_after(paths, None, ["l", "r"])

    def test_never_names_the_waits_that_cannot_end(self):
        waits = [("p", "pending"), ("ab", "aborted"), ("bl", "blocked"),
                 ("gone", "missing"), ("bad", "unreadable")]
        assert deps.never(waits) == ["ab (aborted)", "gone (missing)",
                                     "bad (unreadable)"]
        assert deps.never(waits[:1]) == []

    def test_a_task_archived_while_being_read_is_found_again(self, tmp_path,
                                                             monkeypatch):
        # Between finding it in active/ and reading it there.
        paths = _paths(tmp_path)
        _task(paths, "a", state=State.DONE)
        real = deps.read_status

        def moving(path, tid):
            if path.parent.parent == paths.active:
                paths.archive(tid)
            return real(path, tid)

        monkeypatch.setattr(deps, "read_status", moving)
        assert deps.dep_state(paths, "a") == "done"

    def test_a_task_answered_while_being_looked_for_is_found_again(
        self, tmp_path, monkeypatch,
    ):
        # Looked for in active/ just before it lands there, and in
        # needs_input/ just after it left: no tray seems to hold it.
        paths = _paths(tmp_path)
        _task(paths, "a", state=State.IN_PROGRESS)
        looks = iter([None])
        real = deps._where
        monkeypatch.setattr(deps, "_where",
                            lambda p, t: next(looks, real(p, t)))
        assert deps.dep_state(paths, "a") == "in_progress"

    def test_a_task_that_keeps_moving_ends_as_missing(self, tmp_path,
                                                      monkeypatch):
        # Never a loop: it is looked for twice.
        paths = _paths(tmp_path)
        _task(paths, "a")
        looked = []

        def gone(path, tid):
            looked.append(tid)
            raise FileNotFoundError(path)

        monkeypatch.setattr(deps, "read_status", gone)
        assert deps.dep_state(paths, "a") == "missing" and len(looked) == 2

    def test_dependents(self, tmp_path):
        paths = _paths(tmp_path)
        _task(paths, "x")
        _task(paths, "w1", after=["x"])
        _task(paths, "w2", state=State.NEEDS_INPUT, tray="needs_input", after=["x"])
        _task(paths, "w3", state=State.DONE, after=["x"])
        _task(paths, "w4", after=["y"])
        (paths.active / "bad").mkdir()
        (paths.active / "bad" / "status.json").write_text("{")
        assert [s.id for s in deps.dependents(paths, "x")] == ["w1", "w2"]

    def test_after_lock(self, tmp_path):
        paths = _paths(tmp_path)
        with after_lock(paths):
            assert (paths.root / ".locks" / ".after.lock").exists()
        with pytest.raises(JournalPathError, match="no journal"):
            with after_lock(JournalPaths(root=tmp_path / "none")):
                pass  # pragma: no cover


# ---------------------------------------------------------------- the rules


class TestSweepWithAfter:
    def test_waiting_tasks_are_not_pending(self, tmp_path):
        paths = _paths(tmp_path)
        _task(paths, "a")
        _task(paths, "b", after=["a"])
        _task(paths, "c", after=["d"])
        _task(paths, "d", state=State.DONE)  # archived by this sweep
        r = sweep(paths)
        assert [s.id for s in r.pending] == ["a", "c"]
        assert [s.id for s in r.waiting] == ["b"]
        assert r.waits == {"b": [("a", "pending")]}
        assert "1 waiting on other tasks" in r.to_summary()

    def test_a_parked_dependency_is_read_from_its_tray(self, tmp_path):
        paths = _paths(tmp_path)
        _task(paths, "n", state=State.NEEDS_INPUT, tray="needs_input")
        _task(paths, "w", after=["n"])
        assert sweep(paths).waits == {"w": [("n", "needs_input")]}


class TestActionable:
    def test_pending_waits_only_when_busy_fill_the_setting(self, sandbox_proc):
        busy = _st("busy")
        r = SweepResult(pending=[_st("p")], in_progress_busy=[busy])
        assert r.actionable() == []          # the default: one at a time
        assert r.actionable(1) == []
        assert [s.id for s in r.actionable(2)] == ["p"]

    def test_resumable_first_whatever_the_setting(self):
        r = SweepResult(pending=[_st("p")], in_progress_idle=[_st("i", "b")],
                        in_progress_crashed=[_st("c", "a")],
                        in_progress_busy=[_st("x")])
        assert [s.id for s in r.actionable(1)] == ["c", "i"]
        assert [s.id for s in r.actionable(5)] == ["c", "i"]


class TestPicks:
    def _r(self, busy=(), pending=(), idle=(), crashed=()):
        return SweepResult(
            pending=[_st(t) for t in pending],
            in_progress_busy=[_st(t) for t in busy],
            in_progress_idle=[_st(t, f"2026-06-02T08:0{i}:00Z")
                              for i, t in enumerate(idle)],
            in_progress_crashed=[_st(t, f"2026-06-01T08:0{i}:00Z")
                                 for i, t in enumerate(crashed)])

    @pytest.mark.parametrize("parallel, kw, running, want", [
        # One at a time: today's rule.
        (1, dict(pending=["p1", "p2"]), [], ["p1"]),
        (1, dict(busy=["b"], pending=["p1"]), [], []),
        (1, dict(busy=["b"], idle=["i"], pending=["p1"]), [], ["i"]),
        # Several: resumable first, then pending under the setting.
        (3, dict(pending=["p1", "p2", "p3", "p4"]), [], ["p1", "p2", "p3"]),
        (3, dict(busy=["b"], pending=["p1", "p2", "p3"]), [], ["p1", "p2"]),
        (3, dict(idle=["i"], crashed=["c"], pending=["p1", "p2"]), [],
         ["c", "i", "p1"]),
        # Running drives count, and are never picked again.
        (3, dict(busy=["b"], pending=["p1", "p2"]), ["b"], ["p1", "p2"]),
        (2, dict(pending=["p1", "p2"]), ["p1"], ["p2"]),
        (2, dict(busy=["b"], pending=["p1", "p2"]), ["b", "p1"], []),
        (2, dict(crashed=["c"], pending=["p1"]), ["c"], ["p1"]),
        # No drive left: not even a resumable task starts.
        (1, dict(idle=["i"]), ["x"], []),
        (2, dict(idle=["i1", "i2", "i3"]), [], ["i1", "i2"]),
        # A busy task held by hand fills the setting for new work only.
        (1, dict(busy=["hand"], idle=["i"]), [], ["i"]),
    ])
    def test_matrix(self, parallel, kw, running, want):
        got = self._r(**kw).picks(parallel, running)
        assert [s.id for s in got] == want


class TestDue:
    def test_the_setting_opens_room_for_pending_work(self, tmp_path, sandbox_proc,
                                                     monkeypatch):
        monkeypatch.chdir(tmp_path)
        paths = _paths(tmp_path)
        _task(paths, "b", state=State.IN_PROGRESS, owner=sandbox_proc.other())
        _task(paths, "p")
        now = 1780387200.0  # 2026-06-02T08:00:00Z, so nothing is stale
        assert due.check(paths, tmp_path, now=now).code == due.DUE_NO
        board.write_parallel(paths, 2)
        c = due.check(paths, tmp_path, now=now)
        assert c.code == due.DUE_YES and c.parallel == 2 and c.actionable == ["p"]

    def test_only_what_the_busy_tasks_hold_back_must_wait(
            self, tmp_path, sandbox_proc):
        """Not one that waits for another task, one the Operator stopped,
        or one out of tries: those would not start with room either."""
        paths = _paths(tmp_path)
        _task(paths, "b", state=State.IN_PROGRESS, owner=sandbox_proc.other())
        for tid in ("p1", "p2"):
            _task(paths, tid)
        _task(paths, "waits", after=["b"])
        for tid, over in (("stopped", {"stop_asked": OLD}),
                          ("capped", {"sessions": 5})):
            s = replace(_task(paths, tid), **over)
            paths.status_json(tid).write_text(s.to_json())
        c = due.check(paths, tmp_path, now=1780387200.0)
        assert c.code == due.DUE_NO and c.held == 2
        assert c.nothing_due().startswith(
            "nothing due: 1 busy, and the team works on 1 at once, so 2 "
            "pending must wait. ")
        # With room, exactly those start.
        board.write_parallel(paths, 2)
        c = due.check(paths, tmp_path, now=1780387200.0)
        assert c.actionable == ["p1", "p2"]

    def test_a_broken_setting_refuses(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        paths = _paths(tmp_path)
        (paths.root / "board.json").write_text("{")
        c = due.check(paths, tmp_path)
        assert c.code == due.DUE_REFUSED and "not JSON" in c.board_error
        assert c.problems()[0].startswith("no drive starts: the board setting")
        assert c.summary.startswith("Journal:")

    def test_stale_when_the_busy_fill_the_setting(self, tmp_path, sandbox_proc):
        paths = _paths(tmp_path)
        _task(paths, "b", state=State.IN_PROGRESS, owner=sandbox_proc.other())
        _task(paths, "p")
        c = due.check(paths, tmp_path, now=1780387200.0 + 7 * 3600)
        assert c.code == due.DUE_REFUSED and [t for t, _ in c.stale] == ["b"]
        assert "pending work waits for it" in c.problems()[0]
        board.write_parallel(paths, 2)  # room now: nothing held back
        c = due.check(paths, tmp_path, now=1780387200.0 + 7 * 3600)
        assert c.stale == []

    def test_stale_when_a_waiting_task_names_it(self, tmp_path, sandbox_proc):
        paths = _paths(tmp_path)
        board.write_parallel(paths, 3)
        _task(paths, "b", state=State.IN_PROGRESS, owner=sandbox_proc.other())
        _task(paths, "other", state=State.IN_PROGRESS, owner=sandbox_proc.other(9004343))
        _task(paths, "w", after=["b"])
        c = due.check(paths, tmp_path, now=1780387200.0 + 7 * 3600)
        # Only the one the waiting task names holds work back.
        assert [t for t, _ in c.stale] == ["b"]

    def test_a_waiting_task_on_a_blocked_one_is_not_stale(self, tmp_path, sandbox_proc):
        paths = _paths(tmp_path)
        _task(paths, "x", state=State.IN_PROGRESS, owner=sandbox_proc.other())
        _task(paths, "bl", state=State.BLOCKED)
        _task(paths, "w", after=["bl"])
        board.write_parallel(paths, 2)
        c = due.check(paths, tmp_path, now=1780387200.0 + 7 * 3600)
        assert c.code == due.DUE_NO and c.stale == [] and c.stuck == []

    @staticmethod
    def _dep(paths, how):
        """Make task "d" one that will never be done."""
        if how == "aborted":
            _task(paths, "d", state=State.DONE, tray="done",
                  next_action=f"{ABORTED_PREFIX} (was state=pending).")
        elif how == "unreadable":
            (paths.done / "d").mkdir()
            (paths.done / "d" / "status.json").write_text("{")

    @pytest.mark.parametrize("how", ["aborted", "missing", "unreadable"])
    def test_a_wait_that_never_ends_refuses_when_nothing_is_due(self, tmp_path,
                                                                how):
        paths = _paths(tmp_path)
        self._dep(paths, how)
        _task(paths, "bl", state=State.BLOCKED)
        _task(paths, "w", after=["bl", "d"])
        _task(paths, "w2", after=["w"])  # its wait is on w: it may yet start
        c = due.check(paths, tmp_path)
        assert c.code == due.DUE_REFUSED
        assert c.stuck == [("w", f"d ({how})")]
        assert c.problems() == [
            f"task w waits for d ({how}), so it never starts by itself. "
            f"`tigerharness journal after w --clear` lifts the wait; "
            f"`tigerharness journal abort w` closes it"]

    def test_a_wait_that_never_ends_does_not_stop_other_work(
        self, tmp_path, sandbox_proc, monkeypatch,
    ):
        monkeypatch.chdir(tmp_path)
        paths = _paths(tmp_path)
        now = 1780387200.0  # 2026-06-02T08:00:00Z, so nothing is stale
        _task(paths, "w", after=["gone"])
        _task(paths, "p")
        c = due.check(paths, tmp_path, now=now)
        assert c.code == due.DUE_YES and c.stuck == [] and c.problems() == []
        _task(paths, "p", state=State.IN_PROGRESS)  # left idle: to resume
        c = due.check(paths, tmp_path, now=now)
        assert c.code == due.DUE_YES and c.actionable == ["p"]
        # p runs and q waits for it to end: the queue still moves.
        _task(paths, "p", state=State.IN_PROGRESS, owner=sandbox_proc.other())
        _task(paths, "q")
        c = due.check(paths, tmp_path, now=now)
        assert c.code == due.DUE_NO and c.stuck == []
        # Only p runs, and after it nothing else would start.
        shutil.rmtree(paths.active / "q")
        c = due.check(paths, tmp_path, now=now)
        assert c.code == due.DUE_REFUSED and [t for t, _ in c.stuck] == ["w"]

    def test_a_paused_task_is_not_stuck(self, tmp_path):
        paths = _paths(tmp_path)
        s = _task(paths, "w", after=["gone"])
        s.state = State.PAUSED
        paths.status_json("w").write_text(s.to_json())
        assert due.check(paths, tmp_path).code == due.DUE_NO


# ---------------------------------------------------------------- the CLI


@pytest.fixture
def jdir(tmp_path, monkeypatch) -> Path:
    monkeypatch.chdir(tmp_path)
    return _paths(tmp_path).root


def _j(jdir: Path, *argv: str) -> int:
    return main(["--journal-dir", str(jdir), *argv])


def _prd(tmp_path: Path) -> str:
    prd = tmp_path / "prd.md"
    prd.write_text("# Do it\n\nbody\n")
    return str(prd)


class TestNewAfter:
    def test_new_with_after(self, jdir, tmp_path, capsys):
        paths = JournalPaths(root=jdir)
        _task(paths, "a")
        assert _j(jdir, "new", "--prd", _prd(tmp_path), "--persona", "P",
                  "--after", "a") == 0
        out = capsys.readouterr().out
        assert "after:        a (starts once they are done)" in out
        new = [t for t in paths.list_active_ids() if t != "a"][0]
        assert json.loads(paths.status_json(new).read_text())["after"] == ["a"]

    def test_new_refuses_a_missing_task_and_creates_nothing(self, jdir, tmp_path, capsys):
        assert _j(jdir, "new", "--prd", _prd(tmp_path), "--persona", "P",
                  "--after", "gone") == 2
        assert "--after: there is no task gone" in capsys.readouterr().err
        assert JournalPaths(root=jdir).list_active_ids() == []


class TestAfterCommand:
    def test_show_set_clear(self, jdir, capsys):
        paths = JournalPaths(root=jdir)
        _task(paths, "a")
        _task(paths, "w")
        assert _j(jdir, "after", "w") == 0
        assert "w waits for no task." in capsys.readouterr().out
        assert _j(jdir, "after", "w", "a") == 0
        assert "w starts once these are done: a" in capsys.readouterr().out
        assert json.loads(paths.status_json("w").read_text())["after"] == ["a"]
        assert _j(jdir, "after", "w") == 0
        assert "  - a: pending" in capsys.readouterr().out
        assert _j(jdir, "after", "w", "--clear") == 0
        assert "w waits for no task." in capsys.readouterr().out
        assert "after" not in json.loads(paths.status_json("w").read_text())

    def test_refusals_change_nothing(self, jdir, capsys):
        paths = JournalPaths(root=jdir)
        _task(paths, "a", after=["w"])
        _task(paths, "w")
        _task(paths, "s", state=State.IN_PROGRESS)
        before = paths.status_json("w").read_bytes()
        assert _j(jdir, "after", "w", "a") == 2
        assert "loop" in capsys.readouterr().err
        assert _j(jdir, "after", "w", "a", "--clear") == 2
        assert "not both" in capsys.readouterr().err
        assert _j(jdir, "after", "s", "a") == 1
        assert "only a pending task" in capsys.readouterr().err
        assert _j(jdir, "after", "nope", "a") == 1
        assert "no task" in capsys.readouterr().err
        assert paths.status_json("w").read_bytes() == before

    def test_clear_works_on_a_started_task(self, jdir, capsys):
        # So a rollback can clear it: older versions cannot read `after`.
        paths = JournalPaths(root=jdir)
        _task(paths, "a", state=State.DONE)
        _task(paths, "s", state=State.IN_PROGRESS, after=["a"])
        assert _j(jdir, "after", "s", "--clear") == 0
        assert "s waits for no task." in capsys.readouterr().out
        assert "after" not in json.loads(paths.status_json("s").read_text())

    def test_no_journal(self, tmp_path, capsys):
        assert _j(tmp_path / "none", "after", "w", "a") == 1
        assert "no journal" in capsys.readouterr().err


class TestClaimDropsAfter:
    """A claim ends the wait: only pending tasks keep `after`, so a
    rollback needs to clear it on pending tasks alone (all in active/)."""

    def test_claim_starts_the_task_without_its_list(self, jdir, caplog):
        paths = JournalPaths(root=jdir)
        _task(paths, "a", state=State.DONE, tray="done")
        _task(paths, "w", after=["a"])
        with caplog.at_level("INFO", logger="tigerharness.journal.cli"):
            assert _j(jdir, "claim", "w") == 0
        data = json.loads(paths.status_json("w").read_text())
        assert data["state"] == "in_progress"
        assert "after" not in data
        assert "claim: w no longer waits for a" in caplog.text

    def test_claim_refuses_a_task_still_waiting(self, jdir, capsys):
        paths = JournalPaths(root=jdir)
        _task(paths, "a")
        _task(paths, "w", after=["a"])
        before = paths.status_json("w").read_bytes()
        assert _j(jdir, "claim", "w") == 1
        err = capsys.readouterr().err
        assert "task w waits for a (pending); it starts once they are done" in err
        assert "`tigerharness journal after w --clear` lifts the wait" in err
        assert paths.status_json("w").read_bytes() == before

    def test_claim_refusal_says_when_a_wait_never_ends(self, jdir, capsys):
        paths = JournalPaths(root=jdir)
        _task(paths, "a", state=State.DONE, tray="done",
              next_action=f"{ABORTED_PREFIX} (was state=pending)")
        _task(paths, "w", after=["a"])
        assert _j(jdir, "claim", "w") == 1
        err = capsys.readouterr().err
        assert "waits for a (aborted); it never starts by itself" in err
        assert "starts once they are done" not in err

    def test_claim_at_the_cap_blocks_without_its_list(self, jdir):
        paths = JournalPaths(root=jdir)
        _task(paths, "a", state=State.DONE, tray="done")
        s = _task(paths, "w", after=["a"])
        s.sessions = s.max_sessions
        paths.status_json("w").write_text(s.to_json())
        assert _j(jdir, "claim", "w") == 1
        data = json.loads(paths.status_json("w").read_text())
        assert data["state"] == "blocked"
        assert "after" not in data


class TestParallelCommand:
    def test_show_and_set(self, jdir, capsys):
        assert _j(jdir, "parallel") == 0
        assert "parallel tasks: 1 at once for this team (the default" in (
            capsys.readouterr().out)
        assert _j(jdir, "parallel", "2") == 0
        out = capsys.readouterr().out
        assert "parallel tasks: 2 at once for this team (written to" in out
        assert "note:" not in out
        assert _j(jdir, "parallel") == 0
        assert f"(set in {jdir / 'board.json'})" in capsys.readouterr().out

    def test_above_the_machine_limit_says_so(self, jdir, capsys):
        drive_slots.write_limit(2)
        assert _j(jdir, "parallel", "5") == 0
        assert "at most 2 drives at once" in capsys.readouterr().out

    def test_a_broken_limit_warns(self, jdir, capsys):
        drive_slots.limit_file().parent.mkdir(parents=True, exist_ok=True)
        drive_slots.limit_file().write_text("{")
        assert _j(jdir, "parallel") == 0
        assert "warning:" in capsys.readouterr().err

    @pytest.mark.parametrize("argv, code, err", [
        (["parallel", "0"], 2, "from 1 to 64"),
        (["parallel", "65"], 2, "from 1 to 64"),
    ])
    def test_bad_values(self, jdir, capsys, argv, code, err):
        assert _j(jdir, *argv) == code
        assert err in capsys.readouterr().err
        assert not (jdir / "board.json").exists()

    def test_no_journal_and_a_broken_file(self, jdir, tmp_path, capsys):
        assert _j(tmp_path / "none", "parallel", "2") == 1
        assert "cannot write the board setting" in capsys.readouterr().err
        (jdir / "board.json").write_text("{")
        assert _j(jdir, "parallel") == 1
        assert "not JSON" in capsys.readouterr().err


class TestSweepOutput:
    def test_text(self, jdir, sandbox_proc, capsys):
        paths = JournalPaths(root=jdir)
        _task(paths, "b", state=State.IN_PROGRESS, owner=sandbox_proc.other())
        _task(paths, "p")
        _task(paths, "ab", state=State.DONE, tray="done",
              next_action=f"{ABORTED_PREFIX} (was state=pending).")
        _task(paths, "w", after=["p"])
        _task(paths, "x", after=["ab"])
        assert _j(jdir, "sweep") == 0
        out = capsys.readouterr().out
        assert "Pending work waits: 1 busy task(s) fill this team's setting of 1" in out
        assert "  - w  Task w  (after p: pending)" in out
        assert "  - x  Task x  (after ab: aborted)" in out
        assert out.count("never starts by itself") == 1
        assert "journal after x --clear" in out
        board.write_parallel(paths, 2)
        assert _j(jdir, "sweep") == 0
        out = capsys.readouterr().out
        assert "Works 2 tasks at once." in out
        assert "Actionable (pick one of these next):\n  - p" in out

    def test_json(self, jdir, capsys):
        paths = JournalPaths(root=jdir)
        _task(paths, "p")
        _task(paths, "w", after=["p"])
        assert _j(jdir, "sweep", "--format", "json") == 0
        data = json.loads(capsys.readouterr().out)
        assert data["waiting"] == {"w": [["p", "pending"]]}
        assert data["parallel"] == 1 and data["board_error"] is None
        assert data["actionable"] == ["p"]

    def test_a_broken_setting_works_one_at_a_time(self, jdir, capsys):
        (jdir / "board.json").write_text("{")
        _task(JournalPaths(root=jdir), "p")
        assert _j(jdir, "sweep", "--format", "json") == 0
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["parallel"] == 1 and "not JSON" in data["board_error"]
        assert "Working one task at a time" in captured.err

    def test_due_json(self, jdir, capsys):
        _task(JournalPaths(root=jdir), "p")
        board.write_parallel(JournalPaths(root=jdir), 4)
        assert _j(jdir, "due", "--format", "json") == 0
        data = json.loads(capsys.readouterr().out)
        assert data["parallel"] == 4 and data["board_error"] is None


    def test_due_names_a_wait_that_never_ends(self, jdir, capsys):
        _task(JournalPaths(root=jdir), "w", after=["gone"])
        assert _j(jdir, "due") == due.DUE_REFUSED
        captured = capsys.readouterr()
        assert "task w waits for gone (missing), so it never starts" in captured.err
        assert captured.out == ""
        assert _j(jdir, "due", "--format", "json") == due.DUE_REFUSED
        assert json.loads(capsys.readouterr().out)["stuck"] == ["w"]
        assert _j(jdir, "after", "w", "--clear") == 0
        assert _j(jdir, "due") == due.DUE_YES


class TestAbortWarns:
    def test_abort_names_the_tasks_that_wait(self, jdir, capsys):
        paths = JournalPaths(root=jdir)
        _task(paths, "d")
        _task(paths, "w", after=["d"])
        assert _j(jdir, "abort", "d") == 0
        err = capsys.readouterr().err
        assert "warning: w waits for d, so it will never start now" in err
        assert deps.dep_state(paths, "d") == "aborted"

    def test_abort_with_nothing_waiting_is_quiet(self, jdir, capsys):
        _task(JournalPaths(root=jdir), "d")
        assert _j(jdir, "abort", "d") == 0
        assert capsys.readouterr().err == ""


def test_a_task_that_leaves_while_being_read_is_not_malformed(tmp_path, monkeypatch):
    # A drive parks or archives a task between the sweep's listing and its
    # read; with checks running beside drives, that must not fail the gate.
    paths = _paths(tmp_path)
    _task(paths, "a")
    _task(paths, "b")
    sweep_mod = importlib.import_module("tigerharness.journal.sweep")
    real = sweep_mod.read_status

    def moving(path, tid):
        if tid == "a":
            shutil.rmtree(path.parent)
        return real(path, tid)

    monkeypatch.setattr(sweep_mod, "read_status", moving)
    result = sweep(paths, read_only=True)
    assert result.malformed == []
    assert [s.id for s in result.pending] == ["b"]


def test_a_parked_task_that_leaves_while_being_read_is_not_malformed(
    tmp_path, monkeypatch, caplog,
):
    # The same for needs_input/: `journal answer` moves the task out between
    # the sweep's listing and its read.
    paths = _paths(tmp_path)
    _task(paths, "a", state=State.NEEDS_INPUT, tray="needs_input")
    _task(paths, "b", state=State.NEEDS_INPUT, tray="needs_input")
    sweep_mod = importlib.import_module("tigerharness.journal.sweep")
    real = sweep_mod.read_status

    def moving(path, tid):
        if tid == "a":
            paths.reactivate(tid)
        return real(path, tid)

    monkeypatch.setattr(sweep_mod, "read_status", moving)
    with caplog.at_level("INFO", logger="tigerharness.journal.sweep"):
        result = sweep(paths, read_only=True)
    assert result.malformed == []
    assert [s.id for s in result.needs_input] == ["b"]
    assert "a left needs_input/ while being read" in caplog.text


def test_the_rollback_grep_finds_every_wait(jdir, capsys):
    """"Rolling back" in docs/drive-timer.md clears every `after` list
    before an older tigerharness, which cannot load a task that has one,
    takes over: the command there must find each, whatever wrote it."""
    doc = (Path(__file__).resolve().parents[2] / "docs" / "drive-timer.md"
           ).read_text(encoding="utf-8")
    section = doc.split("\n## Rolling back\n")[1].split("\n## ")[0]
    [command] = re.findall(r"^ {4,}(grep .*)$", section, re.MULTILINE)
    assert "`tigerharness journal after <id> --clear`" in section

    def listed() -> list[str]:
        res = subprocess.run(["/bin/sh", "-c", command], cwd=jdir.parent,
                             capture_output=True, text=True)
        assert res.stderr == "" and res.returncode == (0 if res.stdout else 1)
        return res.stdout.split()

    paths = JournalPaths(root=jdir)
    for tid in ("dep", "fin", "plain", "waits", "ready", "started"):
        _task(paths, tid)
    assert _j(jdir, "after", "waits", "dep", "fin") == 0
    assert _j(jdir, "after", "ready", "fin") == 0
    assert _j(jdir, "after", "started", "fin") == 0
    _task(paths, "fin", state=State.DONE)
    assert _j(jdir, "claim", "started") == 0  # only a claim drops the list
    assert listed() == ["journal/active/ready/status.json",
                        "journal/active/waits/status.json"]
    for tid in ("waits", "ready"):
        assert _j(jdir, "after", tid, "--clear") == 0
    assert listed() == []
