"""Tests for ``tigerharness.journal.sweep``: classification + archive.

Liveness comes from the claiming process (``journal.owner``), read from
the fake ``/proc`` the autouse ``sandbox_proc`` fixture provides.
"""

from __future__ import annotations

import json

import pytest

from tigerharness.journal.models import JournalModelError, State, Status
from tigerharness.journal.owner import Owner
from tigerharness.journal.paths import JournalPaths
from tigerharness.journal.sweep import (
    MalformedEntry,
    SweepResult,
    in_progress_class,
    sweep,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _write_status(
    paths: JournalPaths,
    task_id: str,
    *,
    state: State = State.PENDING,
    updated_at: str = "2026-06-02T08:00:00Z",
    session_ref: str | None = None,
    owner: Owner | None = None,
) -> None:
    """Seed one status.json on disk in active/<task_id>/.

    ``session_ref`` is the attach token: ``None`` (default) = detached
    (an ``in_progress`` task is then *idle*/resumable); a token = a
    session is attached, and ``owner`` says which process: alive = *busy*,
    gone or None = *crashed*."""
    paths.ensure()
    (paths.active / task_id).mkdir(exist_ok=True)
    s = Status(
        id=task_id,
        title=f"Task {task_id}",
        kind="task",
        persona="P",
        state=state,
        sessions=0 if state is State.PENDING else 1,
        max_sessions=5,
        created_at="2026-06-02T08:00:00Z",
        updated_at=updated_at,
        next_action="",
        session_ref=session_ref,
        owner=owner,
    )
    paths.status_json(task_id).write_text(s.to_json())


def _attached(owner: Owner | None) -> Status:
    return Status(
        id="t", title="T", kind="task", persona="P",
        state=State.IN_PROGRESS, sessions=1, max_sessions=5,
        created_at="t", updated_at="t", session_ref="tok", owner=owner,
    )


# ---------------------------------------------------------------------------
# in_progress_class -- the busy / crashed line is the owner process
# ---------------------------------------------------------------------------

class TestInProgressClass:
    def test_detached_is_idle_whatever_the_owner(self, sandbox_proc):
        st = _attached(Owner(pid=999, starttime=1, boot_id="gone",
                             pidns="pid:[1]", uid=0))
        st.session_ref = None
        assert in_progress_class(st) == "idle"

    def test_attached_with_a_live_owner_is_busy(self, sandbox_proc):
        assert in_progress_class(_attached(sandbox_proc.other())) == "busy"

    def test_attached_owner_gone_is_crashed(self, sandbox_proc):
        owner = sandbox_proc.other()
        sandbox_proc.kill(owner.pid)
        assert in_progress_class(_attached(owner)) == "crashed"

    def test_reused_pid_is_crashed(self, sandbox_proc):
        """Same pid, later start: the kernel reused the number."""
        owner = sandbox_proc.other(starttime=700)
        sandbox_proc.add(owner.pid, "claude", starttime=900)
        assert in_progress_class(_attached(owner)) == "crashed"

    def test_owner_from_an_earlier_boot_is_crashed(self, sandbox_proc):
        live = sandbox_proc.other()
        from dataclasses import replace
        before_reboot = replace(live, boot_id="an-earlier-boot")
        assert in_progress_class(_attached(before_reboot)) == "crashed"

    def test_zombie_owner_is_crashed(self, sandbox_proc):
        owner = sandbox_proc.add(9004242, "claude", starttime=700, state="Z")
        assert in_progress_class(_attached(owner)) == "crashed"

    def test_legacy_claim_without_owner_is_crashed(self, sandbox_proc):
        """Claimed before ADR 0014: no process to check, so resumable."""
        assert in_progress_class(_attached(None)) == "crashed"

    def test_other_states_raise(self):
        st = _attached(None)
        st.state = State.PENDING
        with pytest.raises(JournalModelError):
            in_progress_class(st)

    def test_explicit_proc_root(self, tmp_path):
        """``proc_root`` overrides the default tree."""
        from tests.journal.fakeproc import FakeProc
        other = FakeProc(tmp_path / "other-proc")
        owner = other.add(77, "codex")
        assert in_progress_class(_attached(owner)) == "crashed"
        assert in_progress_class(_attached(owner),
                                 proc_root=other.root) == "busy"


# ---------------------------------------------------------------------------
# SweepResult helpers
# ---------------------------------------------------------------------------

class TestSweepResultHelpers:
    def test_actionable_resumes_in_progress_before_pending(self):
        # Finish-before-start: resumable in_progress (idle + crashed),
        # least recently updated first, come BEFORE any pending task.
        crashed_old = Status(
            id="a", title="A", kind="task", persona="P",
            state=State.IN_PROGRESS, sessions=1, max_sessions=5,
            created_at="t", updated_at="2026-06-02T08:00:00Z",
            session_ref="tok",
        )
        idle_new = Status(
            id="b", title="B", kind="task", persona="P",
            state=State.IN_PROGRESS, sessions=1, max_sessions=5,
            created_at="t", updated_at="2026-06-02T09:00:00Z",
        )
        pending = Status(
            id="c", title="C", kind="task", persona="P",
            state=State.PENDING, sessions=0, max_sessions=5,
            created_at="t", updated_at="t",
        )
        r = SweepResult(
            pending=[pending],
            in_progress_idle=[idle_new],
            in_progress_crashed=[crashed_old],
        )
        # Resumable first (least recently updated first); pending held back.
        assert [s.id for s in r.actionable()] == ["a", "b"]

    def test_actionable_waits_when_only_busy_and_pending(self):
        # A live session owns the in-flight task; do NOT start pending.
        busy = Status(
            id="a", title="A", kind="task", persona="P",
            state=State.IN_PROGRESS, sessions=1, max_sessions=5,
            created_at="t", updated_at="2026-06-02T08:00:00Z",
            session_ref="tok",
        )
        pending = Status(
            id="c", title="C", kind="task", persona="P",
            state=State.PENDING, sessions=0, max_sessions=5,
            created_at="t", updated_at="t",
        )
        r = SweepResult(pending=[pending], in_progress_busy=[busy])
        assert r.actionable() == []
        assert r.has_actionable() is False

    def test_actionable_starts_pending_when_nothing_in_progress(self):
        pending = Status(
            id="c", title="C", kind="task", persona="P",
            state=State.PENDING, sessions=0, max_sessions=5,
            created_at="t", updated_at="t",
        )
        r = SweepResult(pending=[pending])
        assert [s.id for s in r.actionable()] == ["c"]
        assert r.has_actionable() is True

    def test_has_actionable(self):
        assert SweepResult().has_actionable() is False
        pending = Status(
            id="c", title="C", kind="task", persona="P",
            state=State.PENDING, sessions=0, max_sessions=5,
            created_at="t", updated_at="t",
        )
        assert SweepResult(pending=[pending]).has_actionable() is True

    def test_to_summary_counts_and_extras(self):
        s = Status(
            id="c", title="C", kind="task", persona="P",
            state=State.PENDING, sessions=0, max_sessions=5,
            created_at="t", updated_at="t",
        )
        r = SweepResult(
            archived=["x"],
            pending=[s],
            malformed=[MalformedEntry(task_id="bad", error="parse")],
        )
        line = r.to_summary()
        assert "1 pending" in line
        assert "archived 1 done" in line
        assert "1 malformed" in line


# ---------------------------------------------------------------------------
# sweep -- the headline
# ---------------------------------------------------------------------------

class TestSweep:
    @pytest.fixture
    def paths(self, tmp_path):
        return JournalPaths(root=tmp_path).ensure()

    def test_classifies_pending_idle_busy_crashed_blocked(
        self, paths, sandbox_proc,
    ):
        live = sandbox_proc.other(pid=9004242)
        dead = sandbox_proc.other(pid=9004343)
        sandbox_proc.kill(dead.pid)
        _write_status(paths, "p1", state=State.PENDING)
        # Detached in_progress = idle/resumable, whatever its age.
        _write_status(
            paths, "ip-idle",
            state=State.IN_PROGRESS,
            updated_at="2026-06-01T08:00:00Z",
            session_ref=None,
        )
        # Attached, owner process alive = busy -- however long ago it
        # last wrote (no heartbeat to go stale).
        _write_status(
            paths, "ip-busy",
            state=State.IN_PROGRESS,
            updated_at="2026-01-01T00:00:00Z",
            session_ref="tok-busy",
            owner=live,
        )
        # Attached, owner process gone = crashed -- however recently it
        # last wrote.
        _write_status(
            paths, "ip-crashed",
            state=State.IN_PROGRESS,
            updated_at="2999-01-01T00:00:00Z",
            session_ref="tok-crash",
            owner=dead,
        )
        _write_status(paths, "bl1", state=State.BLOCKED)
        result = sweep(paths)
        assert [s.id for s in result.pending] == ["p1"]
        assert [s.id for s in result.in_progress_idle] == ["ip-idle"]
        assert [s.id for s in result.in_progress_busy] == ["ip-busy"]
        assert [s.id for s in result.in_progress_crashed] == ["ip-crashed"]
        assert [s.id for s in result.blocked] == ["bl1"]
        assert result.archived == []
        assert result.malformed == []

    def test_legacy_attached_task_without_owner_is_crashed(self, paths):
        """A task a pre-ADR-0014 drive left attached names no process:
        nothing can vouch for it, so it is resumable, not stuck busy."""
        _write_status(paths, "old", state=State.IN_PROGRESS,
                      updated_at="2999-01-01T00:00:00Z", session_ref="tok")
        result = sweep(paths)
        assert [s.id for s in result.in_progress_crashed] == ["old"]
        assert [s.id for s in result.actionable()] == ["old"]

    def test_proc_root_reaches_the_classifier(self, paths, tmp_path):
        from tests.journal.fakeproc import FakeProc
        other = FakeProc(tmp_path / "other-proc")
        _write_status(paths, "ip", state=State.IN_PROGRESS,
                      session_ref="tok", owner=other.add(77, "claude"))
        assert [s.id for s in sweep(paths).in_progress_crashed] == ["ip"]
        result = sweep(paths, proc_root=other.root)
        assert [s.id for s in result.in_progress_busy] == ["ip"]

    def test_archives_done_tasks(self, paths):
        _write_status(paths, "d1", state=State.DONE)
        _write_status(paths, "d2", state=State.DONE)
        result = sweep(paths)
        assert sorted(result.archived) == ["d1", "d2"]
        # Active is empty.
        assert paths.list_active_ids() == []
        # Done dirs exist.
        assert (paths.done / "d1").is_dir()
        assert (paths.done / "d2").is_dir()

    def test_archive_skips_a_task_another_command_holds(self, paths):
        """L3: ``abort`` writes done and then moves the task, under its
        lock. A sweep in between waits for nobody and leaves the task to
        it, so the two moves cannot race."""
        from tigerharness.journal.lock import task_lock
        _write_status(paths, "d1", state=State.DONE)
        _write_status(paths, "d2", state=State.DONE)
        with task_lock(paths, "d1"):
            result = sweep(paths)
            assert result.archived == ["d2"] and result.malformed == []
            assert paths.list_active_ids() == ["d1"]
            paths.archive("d1")  # the holder's own move succeeds
        assert sweep(paths).archived == []

    def test_archive_skips_a_task_moved_before_the_lock_was_had(
        self, paths, monkeypatch,
    ):
        """Read as done, then moved by the command that held the lock: the
        sweep finds nothing left to move and reports nothing."""
        import contextlib
        import sys

        # The package re-exports the function under the module's name.
        sweep_mod = sys.modules["tigerharness.journal.sweep"]

        @contextlib.contextmanager
        def held_until_moved(p, task_id, *, wait_s=None):
            assert wait_s == 0
            p.archive(task_id)  # the other command's move, then release
            yield

        _write_status(paths, "d1", state=State.DONE)
        monkeypatch.setattr(sweep_mod, "task_lock", held_until_moved)
        result = sweep(paths)
        assert result.archived == [] and result.malformed == []
        assert (paths.done / "d1").is_dir()

    def test_archive_failure_is_surfaced_as_malformed(self, paths):
        _write_status(paths, "d1", state=State.DONE)
        (paths.done / "d1").mkdir(parents=True)
        result = sweep(paths)
        assert result.archived == []
        [m] = result.malformed
        assert m.task_id == "d1"
        assert m.error.startswith("archive failed: cannot archive task 'd1'")

    def test_read_only_sweep_takes_no_lock(self, paths):
        _write_status(paths, "d1", state=State.DONE)
        sweep(paths, read_only=True)
        assert not (paths.root / ".locks").exists()

    def test_malformed_status_json_surfaced(self, paths):
        # A task dir with invalid JSON in status.json.
        (paths.active / "bad").mkdir()
        (paths.active / "bad" / "status.json").write_text("{not json")
        result = sweep(paths)
        assert len(result.malformed) == 1
        assert result.malformed[0].task_id == "bad"

    def test_empty_journal_returns_empty_result(self, paths):
        result = sweep(paths)
        assert result.archived == []
        assert result.pending == []
        assert result.has_actionable() is False
        assert "0 pending" in result.to_summary()

    def test_bad_owner_in_one_task_does_not_abort_sweep(self, paths):
        """A hand-edited owner that names no process flags that one task
        as malformed; the others classify normally."""
        _write_status(paths, "p1", state=State.PENDING)
        _write_status(paths, "bad-owner", state=State.IN_PROGRESS,
                      session_ref="tok")
        sj = paths.status_json("bad-owner")
        data = json.loads(sj.read_text())
        data["owner"] = {"pid": "1234"}
        sj.write_text(json.dumps(data))
        result = sweep(paths)
        assert [m.task_id for m in result.malformed] == ["bad-owner"]
        assert "owner must have pid, starttime" in result.malformed[0].error
        assert [s.id for s in result.pending] == ["p1"]

    def test_legacy_in_progress_without_session_ref_key_is_idle(self, paths):
        # A pre-instant-resume status.json with the session_ref key
        # physically absent must sweep as idle (resumable), not stuck.
        import json
        (paths.active / "legacy").mkdir()
        d = Status.new(id="legacy", title="L", persona="P").to_dict()
        d.pop("session_ref")
        d["state"] = "in_progress"
        d["sessions"] = 1
        (paths.active / "legacy" / "status.json").write_text(json.dumps(d))
        result = sweep(paths)
        assert [x.id for x in result.in_progress_idle] == ["legacy"]
        assert result.in_progress_busy == []
        assert result.in_progress_crashed == []

    def test_same_day_pending_tasks_actionable_in_scheduled_order(
        self, paths,
    ):
        """End-to-end feature pin for the HHmmSS id prefix: same-day
        pending tasks flow through list_active_ids() -> result.pending
        -> actionable() in their scheduled (time-of-day) order. Guards
        the chain against a future re-sort of pending silently
        regressing the scheduled-sequence promise."""
        import datetime as dt

        from tigerharness.journal.ids import new_task_id

        day = dict(year=2026, month=6, day=11, tzinfo=dt.timezone.utc)
        first = new_task_id(
            "zz scheduled first", now=dt.datetime(hour=9, **day),
        )
        second = new_task_id(
            "mm scheduled second",
            now=dt.datetime(hour=9, second=1, **day),
        )
        third = new_task_id(
            "aa scheduled third",
            now=dt.datetime(hour=12, minute=30, **day),
        )
        # Seed out of order; sort must come from the id, not insertion.
        for tid in (third, first, second):
            _write_status(paths, tid, state=State.PENDING)
        result = sweep(paths)
        assert [s.id for s in result.actionable()] == [
            first, second, third,
        ]

    def test_legacy_and_new_format_ids_coexist(self, paths):
        """Mixed-format journal: a legacy date-only id lists, sweeps,
        and orders lexicographically next to new-format ids (the
        accepted, documented interleave) with no migration."""
        import datetime as dt

        from tigerharness.journal.ids import new_task_id

        legacy = "20260611-add-legacy-task-12345678"
        new = new_task_id(
            "new format task",
            now=dt.datetime(
                2026, 6, 11, 14, 30, 52, tzinfo=dt.timezone.utc,
            ),
        )
        for tid in (legacy, new):
            _write_status(paths, tid, state=State.PENDING)
        result = sweep(paths)
        # Both classify as pending; order is plain lexicographic:
        # digit (1 of 143052) < letter (a of add-...).
        assert [s.id for s in result.pending] == sorted([legacy, new])
        assert [s.id for s in result.pending] == [new, legacy]


# ---------------------------------------------------------------------------
# needs_input -- the parked-question tray
# ---------------------------------------------------------------------------

def _write_needs_input(
    paths: JournalPaths,
    task_id: str,
    *,
    updated_at: str = "2026-06-26T08:00:00Z",
) -> None:
    """Seed one status.json on disk in needs_input/<task_id>/ (the
    parked tray). A parked task is state=needs_input, detached."""
    paths.ensure()
    paths.needs_input_dir(task_id).mkdir(exist_ok=True)
    s = Status(
        id=task_id,
        title=f"Task {task_id}",
        kind="task",
        persona="P",
        state=State.NEEDS_INPUT,
        sessions=1,
        max_sessions=5,
        created_at="2026-06-26T08:00:00Z",
        updated_at=updated_at,
        next_action="",
        session_ref=None,
    )
    (paths.needs_input_dir(task_id) / "status.json").write_text(s.to_json())


class TestSweepNeedsInput:
    @pytest.fixture
    def paths(self, tmp_path):
        return JournalPaths(root=tmp_path).ensure()

    def test_tray_task_surfaced_but_not_actionable(self, paths):
        # A parked task in the needs_input/ tray is surfaced for
        # visibility but is NEVER actionable (the Operator reopens it).
        _write_needs_input(paths, "parked-1")
        result = sweep(paths)
        assert [s.id for s in result.needs_input] == ["parked-1"]
        assert result.actionable() == []
        assert result.has_actionable() is False

    def test_a_done_task_in_the_tray_is_put_away(self, paths):
        """(random walk) `journal abort` of a parked task, killed between
        its write and its move: the task was listed as waiting for an
        answer ever after."""
        _write_needs_input(paths, "t1")
        path = paths.needs_input_dir("t1") / "status.json"
        path.write_text(path.read_text().replace('"needs_input"', '"done"'))
        result = sweep(paths, read_only=True)
        assert (result.archived, result.needs_input) == ([], [])
        assert path.is_file()
        result = sweep(paths)
        assert (result.archived, result.needs_input) == (["t1"], [])
        assert (paths.done / "t1").is_dir() and not path.exists()

    def test_tray_malformed_surfaced(self, paths):
        # A malformed status.json in the tray is reported like any other
        # malformed entry -- it does not abort the sweep.
        paths.needs_input_dir("bad").mkdir()
        (paths.needs_input_dir("bad") / "status.json").write_text("{not json")
        result = sweep(paths)
        assert [m.task_id for m in result.malformed] == ["bad"]
        assert result.needs_input == []

    def test_active_needs_input_defensive_branch(self, paths):
        # A needs_input status found in active/ (e.g. a hand-moved dir)
        # is surfaced as needs_input rather than falling through to the
        # in_progress classifier.
        (paths.active / "stray").mkdir()
        s = Status(
            id="stray", title="Stray", kind="task", persona="P",
            state=State.NEEDS_INPUT, sessions=1, max_sessions=5,
            created_at="2026-06-26T08:00:00Z",
            updated_at="2026-06-26T08:00:00Z",
            next_action="", session_ref=None,
        )
        paths.status_json("stray").write_text(s.to_json())
        result = sweep(paths)
        assert [s.id for s in result.needs_input] == ["stray"]
        assert result.in_progress_idle == []
        assert result.in_progress_busy == []
        assert result.in_progress_crashed == []

    def test_to_summary_includes_needs_input_count(self, paths):
        _write_needs_input(paths, "parked-1")
        _write_needs_input(paths, "parked-2")
        result = sweep(paths)
        assert "2 needs-input" in result.to_summary()

    def test_tray_coexists_with_active_queue(self, paths):
        # A parked task and an actionable pending task coexist: pending
        # is actionable, the parked one is only surfaced.
        _write_status(paths, "p1", state=State.PENDING)
        _write_needs_input(paths, "parked-1")
        result = sweep(paths)
        assert [s.id for s in result.pending] == ["p1"]
        assert [s.id for s in result.needs_input] == ["parked-1"]
        assert [s.id for s in result.actionable()] == ["p1"]


# ---------------------------------------------------------------------------
# retired kinds (ADR 0014): an old kind=workflow is listed, never run
# ---------------------------------------------------------------------------

def _write_workflow(root, task_id: str, **over) -> None:
    """A status.json as tigerharness <= 0.6.2 wrote it for a workflow,
    legacy compile keys and all."""
    import json
    data = {
        "id": task_id, "title": f"WF {task_id}", "kind": "workflow",
        "state": "pending", "persona": None, "sessions": 0,
        "max_sessions": 10, "created_at": "2026-06-26T08:00:00Z",
        "updated_at": "2026-06-26T08:00:00Z", "next_action": "",
        "session_ref": None, "compile_pending": True,
        "compile_phase": "pending", "playbook_name": "default",
    }
    data.update(over)
    (root / task_id).mkdir(parents=True)
    (root / task_id / "status.json").write_text(json.dumps(data))


class TestSweepRetired:
    @pytest.fixture
    def paths(self, tmp_path):
        return JournalPaths(root=tmp_path).ensure()

    @pytest.mark.parametrize("over", [
        {},
        {"state": "in_progress", "sessions": 1},                 # idle
        {"state": "in_progress", "sessions": 1, "session_ref": "tok",
         "owner": "live"},                                       # busy
        {"state": "in_progress", "sessions": 1, "session_ref": "tok"},  # crashed
        {"state": "blocked"},
    ], ids=["pending", "idle", "busy", "crashed", "blocked"])
    def test_every_live_state_is_retired_and_never_actionable(
        self, paths, over, sandbox_proc,
    ):
        if over.get("owner") == "live":
            over = {**over, "owner": sandbox_proc.other().to_dict()}
        _write_workflow(paths.active, "wf1", **over)
        result = sweep(paths)
        assert [s.id for s in result.retired] == ["wf1"]
        assert result.actionable() == []
        for bucket in (result.pending, result.in_progress_idle,
                       result.in_progress_busy, result.in_progress_crashed,
                       result.blocked, result.needs_input):
            assert bucket == []
        assert "1 retired" in result.to_summary()

    def test_a_busy_workflow_does_not_hold_back_pending_work(
        self, paths, sandbox_proc,
    ):
        _write_workflow(paths.active, "wf1", state="in_progress",
                        sessions=1, session_ref="tok",
                        owner=sandbox_proc.other().to_dict())
        _write_status(paths, "p1", state=State.PENDING)
        result = sweep(paths)
        assert [s.id for s in result.actionable()] == ["p1"]

    def test_a_done_workflow_is_archived_like_any_task(self, paths):
        _write_workflow(paths.active, "wf1", state="done")
        result = sweep(paths)
        assert result.archived == ["wf1"]
        assert result.retired == []
        assert (paths.done / "wf1" / "status.json").is_file()

    def test_a_parked_workflow_is_retired_not_needs_input(self, paths):
        _write_workflow(paths.needs_input, "wf1", state="needs_input",
                        sessions=1)
        result = sweep(paths)
        assert [s.id for s in result.retired] == ["wf1"]
        assert result.needs_input == []

    def test_summary_omits_retired_when_none(self, paths):
        assert "retired" not in sweep(paths).to_summary()
