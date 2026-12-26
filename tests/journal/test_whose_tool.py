"""Whose tool a task needs (ADR 0019, section 10, step F1): what the sweep
tells apart by vendor, and what ``list``, ``status`` and ``sweep`` show."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tigerharness import vendors
from tigerharness.journal.cli import main
from tigerharness.journal.models import State, Status
from tigerharness.journal.owner import Owner
from tigerharness.journal.paths import JournalPaths
from tigerharness.journal.sweep import SweepResult, sweep

OLD = "2026-06-02T08:00:00Z"
NEW = "2026-06-03T08:00:00Z"
MIXED = """default_vendor: claude
personas:
  - name: Ada
  - name: Bo
    vendor: made-up
  - name: Di
    vendor: chatgtp
"""
#: As ``init`` writes it, and with the team's own vendor written out.
ONE_VENDOR = [
    "default_vendor: claude\npersonas:\n  - name: Ada\n"
    "    # vendor: default   # claude | chatgpt | default\n  - name: Bo\n",
    "personas:\n  - {name: Ada, vendor: claude}\n  - {name: Bo, vendor: default}\n",
    "personas: [\n",
    None,
]


@pytest.fixture
def board(tmp_path: Path, made_up_vendor) -> JournalPaths:
    made_up_vendor()
    (tmp_path / "configs").mkdir()
    _roster(tmp_path, MIXED)
    return JournalPaths(root=tmp_path / "journal").ensure()


def _roster(team: Path, text: str | None) -> None:
    path = team / "configs" / "personas.yaml"
    path.unlink(missing_ok=True)
    if text is not None:
        path.write_text(text)


def _task(paths: JournalPaths, tid: str, persona: str,
          state: State = State.PENDING, *, at: str = OLD,
          owner: Owner | None = None, tray: str = "active") -> None:
    s = Status(id=tid, title=f"Task {tid}", kind="task", persona=persona,
               state=state, sessions=0, max_sessions=5, created_at=OLD,
               updated_at=at, session_ref="tok" if owner else None,
               owner=owner, journal_root=str(paths.root))
    folder = paths.root / tray / tid
    folder.mkdir(parents=True)
    (folder / "status.json").write_text(s.to_json())


def _run(paths: JournalPaths, capsys, *argv: str) -> tuple[str, str]:
    capsys.readouterr()
    assert main(["--journal-dir", str(paths.root), *argv]) == 0
    got = capsys.readouterr()
    return got.out, got.err


def _ids(tasks: list[Status]) -> list[str]:
    return [s.id for s in tasks]


# ------------------------------------------------------------ told apart


def test_a_vendors_unfinished_task_holds_back_only_its_own(board):
    _task(board, "a-idle", "Ada", State.IN_PROGRESS)
    _task(board, "a-new", "Ada")
    _task(board, "b-new", "Bo")
    _task(board, "d-new", "Di")
    _task(board, "gone", "Nobody")
    found = sweep(board)
    assert _ids(found.actionable()) == ["a-idle"]  # as today, for everybody
    assert _ids(found.of_vendor("claude").actionable()) == ["a-idle"]
    assert _ids(found.of_vendor("claude").startable()) == ["a-new", "gone"]
    assert _ids(found.of_vendor("made-up").actionable()) == ["b-new"]
    assert _ids(found.of_vendor("made-up").picks(3)) == ["b-new"]
    # Nobody's: the misspelled one is in no vendor's.
    assert found.of_vendor("chatgpt").actionable() == []


def test_the_busy_tasks_of_all_vendors_count(board, sandbox_proc):
    _task(board, "a-busy", "Ada", State.IN_PROGRESS,
          owner=sandbox_proc.other())
    _task(board, "b-new", "Bo")
    its = sweep(board).of_vendor("made-up")
    assert _ids(its.in_progress_busy) == ["a-busy"]
    assert its.actionable(1) == [] and its.picks(1) == []
    assert _ids(its.actionable(2)) == _ids(its.picks(2)) == ["b-new"]


def test_a_crashed_task_is_its_vendors(board, sandbox_proc):
    owner = sandbox_proc.other()
    sandbox_proc.kill(owner.pid)
    _task(board, "b-new", "Bo")
    _task(board, "b-gone", "Bo", State.IN_PROGRESS, owner=owner)
    found = sweep(board)
    assert _ids(found.in_progress_crashed) == ["b-gone"]
    assert _ids(found.of_vendor("made-up").actionable()) == ["b-gone"]
    assert found.of_vendor("claude").actionable() == []


def test_a_result_built_by_hand_is_the_built_in_vendors():
    assert SweepResult().of_vendor("claude") == SweepResult()


def test_only_unfinished_tasks_get_a_tool(board):
    _task(board, "b-done", "Bo", State.DONE)
    _task(board, "b-asks", "Bo", State.NEEDS_INPUT, tray="needs_input")
    _task(board, "b-stuck", "Bo", State.BLOCKED)
    assert set(sweep(board, read_only=True).tools) == {"b-asks", "b-stuck"}


# ----------------------------------------------------------------- shown


STILL = "For now the team's own tool still works these tasks"


@pytest.fixture
def mixed(board: JournalPaths) -> JournalPaths:
    _task(board, "a", "Ada")
    _task(board, "b", "Bo")
    _task(board, "d", "Di")
    return board


def test_list_shows_the_tool(mixed, capsys):
    out, _ = _run(mixed, capsys, "list")
    head, _, *rows = out.splitlines()
    assert head.split() == ["ID", "STATE", "KIND", "PERSONA", "TOOL", "TITLE"]
    col, title = head.index("TOOL"), head.index("TITLE")
    assert [(r[col:title].strip(), r[title:]) for r in rows[:3]] == [
        ("", "Task a"), ("Made Up", "Task b"), ("none", "Task d")]
    assert STILL in out and "  - d: none (this persona's `vendor:`" in out
    assert "  - b:" not in out


def test_sweep_shows_the_tool_and_still_offers_the_task(mixed, capsys):
    out, _ = _run(mixed, capsys, "sweep")
    assert "  - b  [pending]  Task b" in out and "  - d  [pending]" in out
    said = out.split("Another tool than the team's own", 1)[1]
    assert STILL in said and "  - b  Made Up\n" in said
    assert "  - d  none (this persona's `vendor:`" in said


@pytest.mark.parametrize("command", ["list", "sweep"])
def test_the_json_names_the_vendor(mixed, capsys, command):
    data = json.loads(_run(mixed, capsys, command, "--format", "json")[0])
    assert data["tools"]["b"] == {"vendor": "made-up", "why": ""}
    assert data["tools"]["d"]["vendor"] is None
    assert "is none of" in data["tools"]["d"]["why"]
    assert set(data["tools"]) == {"b", "d"} and STILL in data["tools_note"]
    if command == "sweep":
        assert data["actionable"] == ["a", "b", "d"]


def test_status_says_it_beside_the_json(mixed, capsys):
    out, err = _run(mixed, capsys, "status", "b")
    assert json.loads(out) == json.loads(mixed.status_json("b").read_text())
    assert err.startswith("note: tool: Made Up. ") and STILL in err
    assert "none (this persona's" in _run(mixed, capsys, "status", "d")[1]
    assert _run(mixed, capsys, "status", "a")[1] == ""


@pytest.mark.parametrize("roster", ONE_VENDOR)
def test_a_team_with_one_vendor_sees_no_change(board, capsys, roster):
    """Byte for byte what 0.8.0 printed."""
    _roster(board.root.parent, roster)
    _task(board, "a", "Ada")
    _task(board, "b", "Bo", State.IN_PROGRESS)
    assert _run(board, capsys, "list") == ("""\
ID  STATE         KIND      PERSONA       TITLE
--  ------------  --------  ------------  -----
a   pending       task      Ada           Task a
b   in_progress   task      Bo            Task b
""", "")
    assert _run(board, capsys, "sweep") == ("""\
Journal: 1 pending, 1 resumable, 0 busy, 0 crashed, 0 blocked, 0 needs-input.

Actionable (pick one of these next):
  - b  [in_progress]  Task b
""", "")
    status = board.status_json("b").read_text()
    out, err = _run(board, capsys, "status", "b")
    assert (out.strip(), err) == (status.strip(), "")
    rows = [json.loads(board.status_json(t).read_text()) for t in "ab"]
    assert _run(board, capsys, "list", "--format", "json") == (json.dumps({
        "journal": str(board.root), "active": rows, "needs_input": [],
        "malformed": [], "important": []}, indent=2) + "\n", "")
    out, err = _run(board, capsys, "sweep", "--format", "json")
    assert list(json.loads(out))[-3:] == [
        "misplaced", "provenance_unknown", "important"] and err == ""
