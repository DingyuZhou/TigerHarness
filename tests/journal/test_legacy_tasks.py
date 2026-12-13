"""Old journals keep working after ADR 0014 removed ``kind=workflow``.

``fixtures/legacy_journal/`` holds anonymized copies of the status.json
shapes real team journals carry: early tasks with no ``early_exit``, tasks
with C5's schedule stamps, and workflows from every era -- before
``autonomy``, with a null captain, never compiled, mid-walk, compile
failed, parked -- together with the sidecar files a workflow left beside
its status (``compile/``, ``steps/``, ``walk.json``, ``orchestration.json``,
...). Every test runs on a copy, so the fixture itself is never written.

The contract under test, per command:

- ``list`` / ``status`` / ``sweep`` / ``due`` read every shape without
  crashing; an unfinished workflow is **retired** -- listed apart, never
  actionable, never busy.
- ``claim``, ``step-done``, ``release`` and ``answer`` refuse a workflow,
  pointing at tigerharness 0.6.2, and write nothing: a rewrite would drop
  the compile keys 0.6.2 needs to load it.
- ``abort`` closes one from ``active/`` or ``needs_input/``, its sidecars
  kept.
- Rewriting a status drops the legacy keys; done entries' worklogs still
  read.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from tigerharness.journal import worklog
from tigerharness.journal.cli import main
from tigerharness.journal.models import _LEGACY_KEYS, State, Status
from tigerharness.journal.paths import JournalPaths

FIXTURE = Path(__file__).parent / "fixtures" / "legacy_journal"
PLACEHOLDER_ROOT = "/srv/teams/Example/journal"

MID_WALK = "20261201-090000-workflow-mid-walk-8c9d0e1f"
NOT_COMPILED = "20261201-100000-workflow-not-compiled-9d0e1f2a"
COMPILE_FAILED = "20261201-110000-workflow-compile-failed-0e1f2a3b"
PARKED = "20261201-120000-workflow-parked-1f2a3b4c"
DONE_WORKFLOW = "20260613-074827-workflow-full-shape-7b8c9d0e"
UNFINISHED = sorted([MID_WALK, NOT_COMPILED, COMPILE_FAILED, PARKED])


def _all_status_files(root: Path) -> list[Path]:
    return sorted(root.glob("*/*/status.json"))


@pytest.fixture
def journal(tmp_path, monkeypatch) -> JournalPaths:
    """A private copy of the legacy journal, its recorded ``journal_root``
    pointed at the copy (as it was on the team that wrote it), run from
    an empty cwd so ``due``'s billing check sees no settings."""
    root = tmp_path / "team" / "journal"
    shutil.copytree(FIXTURE, root)
    for f in root.rglob("*.json"):
        text = f.read_text(encoding="utf-8")
        if PLACEHOLDER_ROOT in text:
            f.write_text(text.replace(PLACEHOLDER_ROOT, str(root)),
                         encoding="utf-8")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    return JournalPaths(root=root)


def _run(paths: JournalPaths, *argv: str) -> int:
    return main(["--journal-dir", str(paths.root), *argv])


def _snapshot(root: Path) -> dict[str, bytes]:
    """Every task file under *root*. The per-task lock files under
    ``.locks/`` are left out: every command that may change a task takes
    its lock first, so a refusal still creates one, and it holds nothing."""
    return {str(p.relative_to(root)): p.read_bytes()
            for p in sorted(root.rglob("*"))
            if p.is_file() and p.relative_to(root).parts[0] != ".locks"}


# ---------------------------------------------------------------------------
# the model
# ---------------------------------------------------------------------------

class TestEveryShapeLoads:
    def test_fixture_covers_every_legacy_key_and_both_kinds(self):
        seen: set[str] = set()
        kinds: set[str] = set()
        for f in _all_status_files(FIXTURE):
            data = json.loads(f.read_text(encoding="utf-8"))
            seen |= set(data) & _LEGACY_KEYS
            kinds.add(data["kind"])
        assert seen == _LEGACY_KEYS
        assert kinds == {"task", "workflow"}

    @pytest.mark.parametrize(
        "status_file", _all_status_files(FIXTURE),
        ids=lambda p: p.parent.name,
    )
    def test_loads_and_rewrites_without_legacy_keys(self, status_file):
        raw = json.loads(status_file.read_text(encoding="utf-8"))
        st = Status.from_json(status_file.read_text(encoding="utf-8"))
        assert st.id == raw["id"] == status_file.parent.name
        assert st.kind == raw["kind"]
        assert st.retired is (raw["kind"] == "workflow")
        out = st.to_dict()
        assert not set(out) & _LEGACY_KEYS
        assert Status.from_dict(out) == st


# ---------------------------------------------------------------------------
# read-only commands
# ---------------------------------------------------------------------------

class TestReadCommands:
    def test_list_text(self, journal, capsys):
        assert _run(journal, "list") == 0
        out = capsys.readouterr().out
        for tid in (MID_WALK, NOT_COMPILED, COMPILE_FAILED, PARKED):
            assert tid in out
        assert "Retired (kind=workflow; this version cannot run them): 4" \
            in out
        assert "Malformed" not in out

    def test_list_json(self, journal, capsys):
        assert _run(journal, "list", "--format", "json") == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["malformed"] == []
        rows = {r["id"]: r for r in payload["active"]}
        assert set(rows) == {MID_WALK, NOT_COMPILED, COMPILE_FAILED}
        for row in rows.values():
            assert row["kind"] == "workflow"
            assert not set(row) & _LEGACY_KEYS

    def test_status(self, journal, capsys):
        assert _run(journal, "status", MID_WALK) == 0
        st = Status.from_json(capsys.readouterr().out)
        assert st.retired and st.state is State.IN_PROGRESS

    def test_sweep_files_every_unfinished_workflow_as_retired(
        self, journal, capsys,
    ):
        before = _snapshot(journal.root)
        assert _run(journal, "sweep", "--format", "json") == 0
        payload = json.loads(capsys.readouterr().out)
        assert sorted(payload["retired"]) == UNFINISHED
        assert payload["actionable"] == []
        assert payload["malformed"] == []
        assert payload["misplaced"] == []
        for bucket in ("pending", "in_progress_idle", "in_progress_busy",
                       "in_progress_crashed", "blocked"):
            assert payload[bucket] == [], bucket
        # Nothing to archive (no done task in active/), so nothing moved.
        assert payload["archived"] == []
        assert _snapshot(journal.root) == before

    def test_sweep_text(self, journal, capsys):
        assert _run(journal, "sweep") == 0
        out = capsys.readouterr().out
        assert "4 retired" in out
        assert "Retired (kind=workflow; never picked" in out
        assert f"{COMPILE_FAILED}  [blocked]" in out
        assert f"{PARKED}  [needs_input]" in out
        assert "Actionable" not in out

    def test_due_with_only_retired_work_is_nothing(self, journal, capsys):
        before = _snapshot(journal.root)
        assert _run(journal, "due") == 10
        assert "nothing due" in capsys.readouterr().out
        assert _snapshot(journal.root) == before

    def test_a_busy_workflow_does_not_hold_back_new_work(
        self, journal, capsys, sandbox_proc,
    ):
        """A retired task never counts as busy -- else a workflow a 0.6.2
        session left attached would block the queue forever. (0.6.2 never
        records an owner; give it a live one to prove the point.)"""
        sj = journal.status_json(MID_WALK)
        data = json.loads(sj.read_text(encoding="utf-8"))
        data["owner"] = sandbox_proc.other().to_dict()  # held, and alive
        sj.write_text(json.dumps(data), encoding="utf-8")
        assert _run(journal, "new", "--prd", str(_prd(journal)),
                    "--persona", "Lead") == 0
        capsys.readouterr()
        assert _run(journal, "due") == 0
        assert capsys.readouterr().out.startswith("due: ")


def _prd(journal: JournalPaths) -> Path:
    prd = journal.root.parent / "brief.md"
    prd.write_text("# A new task\n\nDo it.\n", encoding="utf-8")
    return prd


# ---------------------------------------------------------------------------
# verbs that would run a workflow
# ---------------------------------------------------------------------------

class TestRefusals:
    @pytest.mark.parametrize("task_id", [MID_WALK, NOT_COMPILED])
    def test_claim_refused_and_nothing_written(self, journal, capsys,
                                               task_id):
        before = _snapshot(journal.root)
        assert _run(journal, "claim", task_id, "--driver", "Lead") == 1
        err = capsys.readouterr().err
        assert "tigerharness[all]==0.6.2" in err
        assert f"journal abort {task_id}" in err
        assert _snapshot(journal.root) == before

    def test_step_done_refused_and_nothing_written(self, journal, capsys,
                                                   tmp_path):
        note = tmp_path / "note.md"
        note.write_text("did a step\n", encoding="utf-8")
        before = _snapshot(journal.root)
        rc = _run(journal, "step-done", "--task", MID_WALK, "--step",
                  "p1-build", "--output", str(note))
        assert rc == 1
        assert "refusing to record a step" in capsys.readouterr().err
        assert _snapshot(journal.root) == before

    @pytest.mark.parametrize("state", ["done", "blocked", "in_progress"])
    def test_release_refused_and_nothing_written(self, journal, capsys,
                                                 state):
        before = _snapshot(journal.root)
        assert _run(journal, "release", MID_WALK, "--state", state) == 1
        assert "refusing to release" in capsys.readouterr().err
        assert _snapshot(journal.root) == before


# ---------------------------------------------------------------------------
# the ways out
# ---------------------------------------------------------------------------

class TestWaysOut:
    def test_abort_from_active_keeps_the_sidecars(self, journal, capsys):
        sidecars = sorted(
            str(p.relative_to(journal.task_dir(MID_WALK)))
            for p in journal.task_dir(MID_WALK).rglob("*")
            if p.is_file() and p.name != "status.json"
        )
        assert _run(journal, "abort", MID_WALK, "--reason",
                    "superseded") == 0
        assert not journal.task_dir(MID_WALK).exists()
        done = journal.task_dir(MID_WALK, archived=True)
        for rel in sidecars:
            assert (done / rel).is_file(), rel
        raw = (done / "status.json").read_text(encoding="utf-8")
        assert not set(json.loads(raw)) & _LEGACY_KEYS
        st = Status.from_json(raw)
        assert st.state is State.DONE and st.session_ref is None
        assert "was state=in_progress, kind=workflow" in st.next_action
        capsys.readouterr()
        assert _run(journal, "sweep", "--format", "json") == 0
        assert MID_WALK not in json.loads(capsys.readouterr().out)["retired"]

    def test_abort_from_needs_input_keeps_the_questions(self, journal):
        questions = journal.needs_input_dir(PARKED) / "questions.md"
        text = questions.read_text(encoding="utf-8")
        assert _run(journal, "abort", PARKED) == 0
        assert not journal.needs_input_dir(PARKED).exists()
        done = journal.task_dir(PARKED, archived=True)
        assert (done / "questions.md").read_text(encoding="utf-8") == text
        assert (done / "walk.json").is_file()

    def test_abort_a_blocked_compile_failure(self, journal):
        assert _run(journal, "abort", COMPILE_FAILED) == 0
        assert journal.task_dir(COMPILE_FAILED, archived=True).is_dir()

    def test_abort_an_archived_workflow_is_refused(self, journal, capsys):
        assert _run(journal, "abort", DONE_WORKFLOW) == 1
        assert "no task with id" in capsys.readouterr().err

    def test_abort_after_a_refused_answer(self, journal, capsys):
        """answer would rewrite the parked status; refused, nothing
        moves, and abort is still the way out."""
        before = _snapshot(journal.root)
        assert _run(journal, "answer", PARKED, "--say", "go on") == 1
        assert "refusing to answer" in capsys.readouterr().err
        assert _snapshot(journal.root) == before
        assert _run(journal, "abort", PARKED) == 0


class TestDoneEntriesStillRead:
    def test_a_done_workflows_worklog_reads(self, journal):
        [entry] = worklog.list_entries(journal, DONE_WORKFLOW, archived=True)
        assert entry.kind == "workflow"
        assert entry.persona == "Lead"
        assert entry.step == "compile-draft"
        assert entry.verdict == "APPROVE"
