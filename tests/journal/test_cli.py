"""Tests for ``tigerharness.journal.cli``: new / list / status / sweep."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import time
from dataclasses import replace
from pathlib import Path

import pytest

from tigerharness.journal import worklog
from tigerharness.journal.cli import build_parser, main
from tigerharness.journal.models import State, Status, _utcnow_iso
from tigerharness.journal.paths import JournalPaths


def _seed(paths: JournalPaths, task_id: str, **over) -> None:
    paths.ensure()
    (paths.active / task_id).mkdir(exist_ok=True)
    base = dict(
        id=task_id, title=f"Task {task_id}", kind="task", persona="P",
        state=State.PENDING, sessions=0, max_sessions=5,
        created_at="2026-06-02T08:00:00Z",
        updated_at="2026-06-02T08:00:00Z",
        next_action="", session_ref=None,
    )
    base.update(over)
    s = Status(**base)
    paths.status_json(task_id).write_text(s.to_json())


def _asked(journal_dir, task_id: str) -> list[str]:
    """``--asked`` and the digits of what the task's questions.md asks,
    as the Operator's session reads them before it answers (`journal
    answer` refuses without them)."""
    from tigerharness.journal import operator_words

    paths = JournalPaths(root=Path(journal_dir))
    text = ""
    for folder in (paths.needs_input_dir(task_id), paths.task_dir(task_id)):
        q = folder / "questions.md"
        if q.is_file():
            text = operator_words.read_text(q)
            break
    return ["--asked", operator_words.question_sha256(
        operator_words.asked_text(text))[:operator_words.ASKED_HEX]]


def _seed_workflow(paths: JournalPaths, task_id: str, *,
                   tray: str = "active", **over) -> Path:
    """Write a status.json in the shape tigerharness <= 0.6.2 left for a
    ``kind=workflow`` task, legacy compile keys included. This version
    reads it as a retired task; it can no longer build one."""
    data = {
        "id": task_id, "title": "Old workflow", "kind": "workflow",
        "state": "pending", "persona": "Akagi", "sessions": 0,
        "max_sessions": 10, "created_at": "2026-06-02T08:00:00Z",
        "updated_at": "2026-06-02T08:00:00Z", "next_action": "",
        "session_ref": None, "compile_pending": False,
        "compile_phase": "complete", "playbook_name": "default",
    }
    data.update(over)
    paths.ensure()
    task_dir = getattr(paths, tray) / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    sj = task_dir / "status.json"
    sj.write_text(json.dumps(data, indent=2) + "\n")
    return sj


def _note(tmp_path, text="Did the step; notes here.\n", name="note.md"):
    p = tmp_path / name
    p.write_text(text)
    return str(p)


@pytest.fixture
def journal_dir(tmp_path):
    return tmp_path / "journal"


# ---------------------------------------------------------------------------
# parser
# ---------------------------------------------------------------------------

class TestParser:
    def test_requires_subcommand(self):
        with pytest.raises(SystemExit):
            build_parser().parse_args([])

    def test_unknown_subcommand(self):
        with pytest.raises(SystemExit):
            build_parser().parse_args(["frobnicate"])

    #: Each verb with the arguments it cannot do without.
    VERBS = {
        "new": [], "final-check": ["20261213-002121-t-0a1b2c3d"],
        "list": [], "status": ["t1"], "sweep": [], "due": [],
        "claim": ["t1"], "release": ["t1"], "stop": ["t1"],
        "resume": ["t1"], "answer": ["t1", "--say", "x"], "abort": ["t1"],
        "step-done": ["--task", "t1", "--step", "s", "--output", "n.md"],
        "after": ["t1", "t0"], "important": ["t1"], "parallel": ["2"],
        "usage": ["--five-hour", "40"], "cost": [], "hours": ["22-7"],
        "operator-ok": ["a" * 40],
    }

    def test_every_verb_is_listed(self, capsys):
        with pytest.raises(SystemExit):
            build_parser().parse_args(["--help"])
        listed = capsys.readouterr().out.split("{", 1)[1].split("}")[0]
        assert set(listed.split(",")) == set(self.VERBS)

    @pytest.mark.parametrize("verb", VERBS)
    def test_journal_dir_goes_before_or_after_the_verb(self, verb):
        def got(*argv):
            return build_parser().parse_args(argv).journal_dir
        rest = self.VERBS[verb]
        assert got(verb, *rest) == ""
        assert got("--journal-dir", "X", verb, *rest) == "X"
        assert got(verb, "--journal-dir", "X", *rest) == "X"
        assert got(verb, *rest, "--journal-dir=X") == "X"
        # Given twice, the later one wins, as with any option.
        assert got("--journal-dir", "X", verb, *rest,
                   "--journal-dir", "Y") == "Y"

    def test_journal_dir_after_the_verb_is_the_one_used(
        self, journal_dir, capsys,
    ):
        _seed(JournalPaths(root=journal_dir), "t1")
        assert main(["list", "--journal-dir", str(journal_dir)]) == 0
        assert "t1" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# new
# ---------------------------------------------------------------------------

class TestCmdNew:
    def test_creates_task_and_prints_summary(
        self, tmp_path, journal_dir, capsys,
    ):
        prd = tmp_path / "brief.md"
        prd.write_text("# Cache eviction\nAdd LRU to redis.\n")
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--prd", str(prd), "--persona", "Mitsui",
            "--max-sessions", "3",
        ])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Scaffolded:" in out
        assert "Cache eviction" in out
        # File landed on disk.
        paths = JournalPaths(root=journal_dir)
        assert paths.list_active_ids()

    def test_max_sessions_defaults_to_five(self, tmp_path, journal_dir,
                                           capsys):
        """The claim cap: five drives at a task before a person looks."""
        prd = tmp_path / "brief.md"
        prd.write_text("# T\nbody\n")
        paths = JournalPaths(root=journal_dir)
        assert main(["--journal-dir", str(journal_dir),
                     "new", "--prd", str(prd), "--persona", "P"]) == 0
        assert "max_sessions: 5" in capsys.readouterr().out
        tid = paths.list_active_ids()[0]
        assert Status.from_json(
            paths.status_json(tid).read_text()).max_sessions == 5

    def test_early_exit_flag_is_gone(self, tmp_path, journal_dir, capsys):
        """It switched the session cascade, which ADR 0014 removed."""
        prd = tmp_path / "brief.md"
        prd.write_text("# T\nbody\n")
        with pytest.raises(SystemExit) as exc:
            main(["--journal-dir", str(journal_dir), "new", "--prd",
                  str(prd), "--persona", "P", "--early-exit"])
        assert exc.value.code == 2
        assert "--early-exit" in capsys.readouterr().err

    def test_autonomy_defaults_ask_and_flag_sets_judgement(
        self, tmp_path, journal_dir,
    ):
        prd = tmp_path / "brief.md"
        prd.write_text("# T\nbody\n")
        paths = JournalPaths(root=journal_dir)
        # Default: no --autonomy -> ask (pause on judgment calls).
        assert main(["--journal-dir", str(journal_dir),
                     "new", "--prd", str(prd), "--persona", "P"]) == 0
        tid = paths.list_active_ids()[0]
        assert Status.from_json(
            paths.status_json(tid).read_text()
        ).autonomy == "ask"
        # With --autonomy judgement -> persona may self-resolve
        # yellow-light calls (logged); red-light stays non-overridable.
        assert main(["--journal-dir", str(journal_dir), "new", "--prd",
                     str(prd), "--persona", "P",
                     "--autonomy", "judgement"]) == 0
        other = [i for i in paths.list_active_ids() if i != tid][0]
        assert Status.from_json(
            paths.status_json(other).read_text()
        ).autonomy == "judgement"

    def test_missing_prd_returns_2(self, journal_dir, capsys):
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--prd", "/nope/missing.md", "--persona", "P",
        ])
        assert rc == 2
        assert "not found" in capsys.readouterr().err

    def test_a_value_the_task_cannot_have_returns_2(
        self, tmp_path, journal_dir, capsys,
    ):
        prd = tmp_path / "b.md"
        prd.write_text("# T\nb\n")
        assert main([
            "--journal-dir", str(journal_dir), "new", "--prd", str(prd),
            "--persona", "P", "--max-sessions", "0",
        ]) == 2
        assert "max_sessions must be >= 1" in capsys.readouterr().err
        assert JournalPaths(root=journal_dir).list_active_ids() == []

    @pytest.mark.parametrize("kind", ["lab-notebook", "workflow"])
    def test_unsupported_kind_returns_2(
        self, tmp_path, journal_dir, capsys, kind,
    ):
        """argparse rejects every --kind but `task`: kind=workflow went
        with the compiler (ADR 0014), and the help says where it lives
        on."""
        prd = tmp_path / "b.md"
        prd.write_text("# T\nb\n")
        with pytest.raises(SystemExit) as exc:
            main([
                "--journal-dir", str(journal_dir),
                "new", "--prd", str(prd), "--persona", "P",
                "--kind", kind,
            ])
        assert exc.value.code == 2
        assert "invalid choice" in capsys.readouterr().err

    def test_kind_task_still_accepted(self, tmp_path, journal_dir):
        """Skills and scripts pass --kind task; it stays valid."""
        prd = tmp_path / "b.md"
        prd.write_text("# T\nb\n")
        assert main([
            "--journal-dir", str(journal_dir), "new", "--kind", "task",
            "--prd", str(prd), "--persona", "P",
        ]) == 0

    def test_explicit_title_propagates(
        self, tmp_path, journal_dir, capsys,
    ):
        prd = tmp_path / "b.md"
        prd.write_text("# From PRD\nbody\n")
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--prd", str(prd), "--persona", "P",
            "--title", "Explicit",
            "--slug", "short",
        ])
        assert rc == 0
        paths = JournalPaths(root=journal_dir)
        tid = paths.list_active_ids()[0]
        assert "-short-" in tid
        status = Status.from_json(paths.status_json(tid).read_text())
        assert status.title == "Explicit"

    def test_blank_persona_returns_2(
        self, tmp_path, journal_dir, capsys,
    ):
        prd = tmp_path / "b.md"
        prd.write_text("# T\nbody\n")
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--prd", str(prd), "--persona", "   ",
        ])
        assert rc == 2
        assert "persona" in capsys.readouterr().err.lower()

    @pytest.mark.parametrize("flag", [
        "--playbook", "--task-brief", "--brief-file", "--captain", "--team",
    ])
    def test_workflow_flags_are_gone(
        self, tmp_path, journal_dir, capsys, flag,
    ):
        prd = tmp_path / "b.md"
        prd.write_text("# T\nb\n")
        with pytest.raises(SystemExit) as exc:
            main([
                "--journal-dir", str(journal_dir),
                "new", "--prd", str(prd), "--persona", "P", flag, "x",
            ])
        assert exc.value.code == 2
        assert "unrecognized arguments" in capsys.readouterr().err

    def test_task_mode_requires_prd(self, journal_dir, capsys):
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--persona", "P",
        ])
        assert rc == 2
        assert "--prd is required" in capsys.readouterr().err

    def test_task_mode_requires_persona(self, tmp_path, journal_dir, capsys):
        prd = tmp_path / "b.md"
        prd.write_text("# T\nb\n")
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--prd", str(prd),
        ])
        assert rc == 2
        err = capsys.readouterr().err
        assert "--persona is required" in err
        # Mentions the team default fallback so the operator knows
        # where to set a default.
        assert "default_persona" in err

    def test_task_mode_uses_team_default_persona_when_omitted(
        self, tmp_path, journal_dir, capsys, monkeypatch,
    ):
        """When the cwd is a team root with `default_persona: X` in
        personas.yaml, `journal new --kind task` omits `--persona` and
        falls back to X."""
        # Stand up a fake team root with default_persona and chdir to it.
        team = tmp_path / "teams" / "Tigers"
        (team / "configs").mkdir(parents=True)
        (team / "configs" / "personas.yaml").write_text(
            "default_persona: Scout\n"
            "personas:\n  - name: Scout\n"
        )
        # Scout's prompt.md must exist for the validate-persona check.
        (team / "personas" / "Scout").mkdir(parents=True)
        (team / "personas" / "Scout" / "prompt.md").write_text("hi\n")
        monkeypatch.chdir(team)
        prd = tmp_path / "b.md"
        prd.write_text("# T\nb\n")
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--prd", str(prd),
        ])
        assert rc == 0, capsys.readouterr().err
        # The scaffolder used the team default.
        paths = JournalPaths(root=journal_dir)
        tid = paths.list_active_ids()[0]
        s = Status.from_json(paths.status_json(tid).read_text())
        assert s.persona == "Scout"

    def test_task_mode_explicit_persona_overrides_default(
        self, tmp_path, journal_dir, capsys, monkeypatch,
    ):
        """An explicit `--persona Chief` wins over the team default."""
        team = tmp_path / "teams" / "Tigers"
        (team / "configs").mkdir(parents=True)
        (team / "configs" / "personas.yaml").write_text(
            "default_persona: Scout\n"
            "personas:\n  - name: Scout\n  - name: Chief\n"
        )
        for p in ("Scout", "Chief"):
            (team / "personas" / p).mkdir(parents=True)
            (team / "personas" / p / "prompt.md").write_text("hi\n")
        monkeypatch.chdir(team)
        prd = tmp_path / "b.md"
        prd.write_text("# T\nb\n")
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--prd", str(prd), "--persona", "Chief",
        ])
        assert rc == 0
        paths = JournalPaths(root=journal_dir)
        tid = paths.list_active_ids()[0]
        s = Status.from_json(paths.status_json(tid).read_text())
        assert s.persona == "Chief"

    def test_task_mode_default_persona_resolves_alias(
        self, tmp_path, journal_dir, capsys, monkeypatch,
    ):
        """If the team writes `default_persona: Mumu` and Mumu is an
        alias of Kogure, the scaffolded task uses the canonical
        Kogure as the assignee."""
        team = tmp_path / "teams" / "Shohoku"
        (team / "configs").mkdir(parents=True)
        (team / "configs" / "personas.yaml").write_text(
            "default_persona: Mumu\n"
            "personas:\n"
            "  - name: Kogure\n"
            "    aliases: [Mumu]\n"
        )
        (team / "personas" / "Kogure").mkdir(parents=True)
        (team / "personas" / "Kogure" / "prompt.md").write_text("hi\n")
        monkeypatch.chdir(team)
        prd = tmp_path / "b.md"
        prd.write_text("# T\nb\n")
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--prd", str(prd),
        ])
        assert rc == 0, capsys.readouterr().err
        paths = JournalPaths(root=journal_dir)
        tid = paths.list_active_ids()[0]
        s = Status.from_json(paths.status_json(tid).read_text())
        assert s.persona == "Kogure"

    def test_task_mode_explicit_persona_passes_through_unvalidated(
        self, tmp_path, journal_dir, capsys, monkeypatch,
    ):
        """Iteration on the review fix: explicit --persona is NOT
        roster-validated. Phase 1 behaviour preserved -- the operator
        typing the value seconds ago can correct the late "no
        prompt.md" error from the legacy loader. Only the default_persona
        fallback path gets the safety gate (it's a yaml typo that
        sticks around).
        """
        team = tmp_path / "teams" / "Tigers"
        (team / "configs").mkdir(parents=True)
        (team / "configs" / "personas.yaml").write_text(
            "personas:\n  - name: Scout\n"
        )
        (team / "personas" / "Scout").mkdir(parents=True)
        (team / "personas" / "Scout" / "prompt.md").write_text("hi\n")
        monkeypatch.chdir(team)
        prd = tmp_path / "b.md"
        prd.write_text("# T\nb\n")
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--prd", str(prd), "--persona", "Mistui",  # typo
        ])
        # Phase 1 behaviour: stored as-is, no early error.
        assert rc == 0, capsys.readouterr().err
        paths = JournalPaths(root=journal_dir)
        tid = paths.list_active_ids()[0]
        s = Status.from_json(paths.status_json(tid).read_text())
        assert s.persona == "Mistui"

    def test_task_mode_default_persona_typo_rejected(
        self, tmp_path, journal_dir, capsys, monkeypatch,
    ):
        """default_persona in personas.yaml pointing at a non-existent
        persona is also rejected -- the typo would otherwise affect
        every subsequent scaffold."""
        team = tmp_path / "teams" / "Tigers"
        (team / "configs").mkdir(parents=True)
        (team / "configs" / "personas.yaml").write_text(
            "default_persona: Mistui\n"  # typo (Mitsui)
            "personas:\n  - name: Mitsui\n"
        )
        (team / "personas" / "Mitsui").mkdir(parents=True)
        (team / "personas" / "Mitsui" / "prompt.md").write_text("hi\n")
        monkeypatch.chdir(team)
        prd = tmp_path / "b.md"
        prd.write_text("# T\nb\n")
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--prd", str(prd),
        ])
        assert rc == 2
        err = capsys.readouterr().err
        assert "'Mistui'" in err
        assert "default_persona" in err
        # Error message points specifically at the yaml file the
        # operator needs to fix.
        assert "personas.yaml" in err
        assert str(team / ".claude" / "agents" / "Mistui.md") in err

    def test_task_mode_default_persona_with_only_an_agent_file(
        self, tmp_path, journal_dir, capsys, monkeypatch,
    ):
        """ADR 0014: a native persona is its agent file and has no
        prompt.md; it is a valid default_persona."""
        team = tmp_path / "teams" / "Tigers"
        (team / "configs").mkdir(parents=True)
        (team / "configs" / "personas.yaml").write_text(
            "default_persona: Scout\n"
            "personas:\n  - name: Scout\n"
        )
        (team / ".claude" / "agents").mkdir(parents=True)
        (team / ".claude" / "agents" / "Scout.md").write_text(
            "---\nname: Scout\n---\n\nYou are Scout.\n")
        monkeypatch.chdir(team)
        prd = tmp_path / "b.md"
        prd.write_text("# T\nb\n")
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--prd", str(prd),
        ])
        assert rc == 0, capsys.readouterr().err
        paths = JournalPaths(root=journal_dir)
        tid = paths.list_active_ids()[0]
        s = Status.from_json(paths.status_json(tid).read_text())
        assert s.persona == "Scout"

    def test_task_mode_no_persona_and_no_default_still_errors(
        self, tmp_path, journal_dir, capsys, monkeypatch,
    ):
        """A cwd that IS a team root but has no `default_persona:` key
        still errors when --persona is omitted (same as Phase 1)."""
        team = tmp_path / "teams" / "Plain"
        (team / "configs").mkdir(parents=True)
        (team / "configs" / "personas.yaml").write_text(
            "personas:\n  - name: Mitsui\n"
        )
        monkeypatch.chdir(team)
        prd = tmp_path / "b.md"
        prd.write_text("# T\nb\n")
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--prd", str(prd),
        ])
        assert rc == 2
        assert "--persona is required" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------

class TestCmdList:
    def test_empty(self, journal_dir, capsys):
        rc = main(["--journal-dir", str(journal_dir), "list"])
        assert rc == 0
        got = capsys.readouterr()
        # It says which folder it read; that one was named, so no note.
        assert got.out == f"No active tasks in {journal_dir}.\n"
        assert got.err == ""

    def test_empty_table_when_active_exists_but_no_tasks(
        self, journal_dir, capsys,
    ):
        """Covers the path where ``active/`` exists on disk (so the
        ``not paths.active.is_dir()`` early-out doesn't fire) but is
        empty (so the row+malformed lists are both empty)."""
        JournalPaths(root=journal_dir).ensure()
        rc = main(["--journal-dir", str(journal_dir), "list"])
        assert rc == 0
        assert "No active tasks" in capsys.readouterr().out

    def test_empty_json(self, journal_dir, capsys):
        rc = main([
            "--journal-dir", str(journal_dir),
            "list", "--format", "json",
        ])
        assert rc == 0
        assert json.loads(capsys.readouterr().out) == {
            "journal": str(journal_dir), "active": [], "needs_input": [],
            "malformed": [], "important": []}

    def test_renders_table(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "20260602-a-11111111", state=State.PENDING)
        _seed(paths, "20260602-b-22222222", state=State.IN_PROGRESS,
              sessions=1)
        rc = main(["--journal-dir", str(journal_dir), "list"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "20260602-a-11111111" in out
        assert "20260602-b-22222222" in out
        assert "pending" in out
        assert "KIND" in out
        # Task kind shown in its own column.
        assert "task" in out

    def test_retired_workflow_row_and_note(self, journal_dir, capsys):
        """An old kind=workflow task still lists (kind column, (none)
        for a null captain), and a note says this version cannot run it
        and how to finish or close it."""
        paths = JournalPaths(root=journal_dir)
        _seed_workflow(paths, "20260602-w-33333333", persona=None,
                       compile_phase="drafting", compile_pending=True)
        _seed(paths, "20260602-a-11111111")
        rc = main(["--journal-dir", str(journal_dir), "list"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "20260602-w-33333333" in out
        assert "workflow" in out
        assert "(none)" in out
        assert "drafting" not in out  # compile phase is no longer shown
        assert "Retired (kind=workflow; this version cannot run them): 1" in out
        assert "tigerharness 0.6.2" in out
        assert "journal abort <id>" in out

    def test_done_workflow_gets_no_retired_note(self, journal_dir, capsys):
        """A DONE workflow still in active/ (sweep archives it next) is
        listed but not counted as needing a way out."""
        paths = JournalPaths(root=journal_dir)
        _seed_workflow(paths, "20260602-w-33333333", state="done")
        rc = main(["--journal-dir", str(journal_dir), "list"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "20260602-w-33333333" in out
        assert "Retired" not in out

    def test_json_drops_legacy_compile_fields(self, journal_dir, capsys):
        """JSON rows are Status.to_dict(): legacy compile keys are read
        and dropped, never echoed."""
        paths = JournalPaths(root=journal_dir)
        _seed_workflow(paths, "20260602-w-44444444", compile_pending=True,
                       compile_phase="pending")
        rc = main([
            "--journal-dir", str(journal_dir),
            "list", "--format", "json",
        ])
        assert rc == 0
        row = json.loads(capsys.readouterr().out)["active"][0]
        assert row["kind"] == "workflow"
        for key in ("compile_pending", "compile_phase", "playbook_name"):
            assert key not in row

    def test_renders_json(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "20260602-a-11111111")
        rc = main([
            "--journal-dir", str(journal_dir),
            "list", "--format", "json",
        ])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert isinstance(payload, dict)
        row = payload["active"][0]
        assert row["id"] == "20260602-a-11111111"
        assert payload["malformed"] == []
        assert Status.from_dict(row).id == "20260602-a-11111111"

    def test_malformed_surfaced(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir).ensure()
        (paths.active / "20260602-bad-99999999").mkdir()
        (paths.active / "20260602-bad-99999999" / "status.json").write_text(
            "{not json"
        )
        rc = main(["--journal-dir", str(journal_dir), "list"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Malformed" in out
        assert "20260602-bad-99999999" in out

    @staticmethod
    def _list(journal_dir, capsys, *extra):
        assert main(["--journal-dir", str(journal_dir), "list", *extra]) == 0
        return capsys.readouterr().out

    def _states(self, journal_dir, capsys):
        """The STATE column by task id, read by the header's offset."""
        table = self._list(journal_dir, capsys).split("\n\n")[0]
        header, _, *rows = table.splitlines()
        at = header.index("STATE")
        return {row.split()[0]: row[at:header.index("KIND")].strip()
                for row in rows}

    @staticmethod
    def _seed_parked(paths, task_id, **over):
        _seed(paths, task_id, **{"state": State.NEEDS_INPUT, **over})
        paths.park(task_id)

    def test_a_parked_task_is_shown(self, journal_dir, capsys):
        """It waits for the Operator: right after a park the list once
        said "No active tasks."."""
        paths = JournalPaths(root=journal_dir)
        self._seed_parked(paths, "p1", persona="Mitsui", title="Which one?")
        out = self._list(journal_dir, capsys)
        assert "No active tasks" not in out
        assert out.splitlines()[-1].split() == [
            "p1", "needs_input", "task", "Mitsui", "Which", "one?"]
        # The tasks in active/ come first.
        _seed(paths, "t1")
        assert self._states(journal_dir, capsys) == {
            "t1": "pending", "p1": "needs_input"}
        payload = json.loads(self._list(journal_dir, capsys, "--format", "json"))
        assert [s["id"] for s in payload["active"]] == ["t1"]
        assert [s["id"] for s in payload["needs_input"]] == ["p1"]
        assert payload["needs_input"][0]["title"] == "Which one?"

    def test_a_tray_task_something_was_cut_off_on(self, journal_dir, capsys):
        """An answer killed before its move left in_progress in the tray,
        an abort left done: the one still waits, the other is closed."""
        paths = JournalPaths(root=journal_dir)
        self._seed_parked(paths, "p1", state=State.IN_PROGRESS, sessions=1)
        self._seed_parked(paths, "p2", state=State.DONE)
        assert self._states(journal_dir, capsys) == {
            "p1": "needs_input", "p2": "done"}

    def test_an_unreadable_or_retired_task_in_the_tray(
        self, journal_dir, capsys,
    ):
        paths = JournalPaths(root=journal_dir)
        self._seed_parked(paths, "bad")
        (paths.needs_input_dir("bad") / "status.json").write_text("{")
        _seed_workflow(paths, "wf", tray="needs_input", state="needs_input")
        out = self._list(journal_dir, capsys)
        assert "Malformed (status.json unreadable): 1\n  - bad" in out
        assert "Retired (kind=workflow; this version cannot run them): 1" in out

    def test_the_state_says_why_no_drive_takes_it(
        self, journal_dir, capsys, sandbox_proc,
    ):
        paths = JournalPaths(root=journal_dir)
        gone = sandbox_proc.other(pid=4343)
        sandbox_proc.kill(4343)
        last = dict(state=State.IN_PROGRESS, sessions=5)
        _seed(paths, "busy", session_ref="held",
              owner=sandbox_proc.other(pid=4242), **last)
        _seed(paths, "idle", **last)
        _seed(paths, "crashed", session_ref="gone", owner=gone, **last)
        _seed(paths, "blocked", state=State.BLOCKED, sessions=5)
        _seed(paths, "stopped", stop_asked="2026-06-02T08:00:00Z", **last)
        _seed(paths, "more", state=State.IN_PROGRESS, sessions=4)
        _seed_workflow(paths, "wf", state="in_progress", sessions=10)
        _seed(paths, "dep", state=State.DONE)
        _seed(paths, "ready", after=["dep"])
        _seed(paths, "waits", after=["dep", "idle"])
        _seed(paths, "both", after=["idle"], sessions=5)  # as the sweep has it
        assert self._states(journal_dir, capsys) == {
            # A session is on its last try: it is not out of them yet.
            "busy": "in_progress",
            "idle": "out of tries", "crashed": "out of tries",
            "blocked": "blocked", "stopped": "paused",
            "more": "in_progress", "wf": "in_progress",
            "dep": "done", "ready": "pending", "waits": "waiting",
            "both": "out of tries",
        }
        # The JSON keeps the state on disk.
        payload = json.loads(self._list(journal_dir, capsys, "--format", "json"))
        assert {s["id"]: s["state"] for s in payload["active"]}["idle"] == (
            "in_progress")

    def test_the_longest_id_fits_its_column(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        long = "20260602-080000-" + "x" * 40 + "-11111111"
        assert len(long) == 65
        _seed(paths, long)
        self._seed_parked(paths, "short")
        header, rule, *rows = self._list(journal_dir, capsys).splitlines()
        at = header.index("STATE")
        assert at == 67 and rule.startswith("-" * 65 + "  --")
        assert [row[at:at + 12].strip() for row in rows] == [
            "pending", "needs_input"]

    def test_a_task_that_moves_while_it_is_read(
        self, journal_dir, capsys, monkeypatch,
    ):
        """Another command takes it out of active/ after the listing: not
        malformed. Parked after it was read, it is shown once."""
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1")
        _seed(paths, "t2")
        from tigerharness.journal import cli
        real = cli.read_status

        def read(path, task_id):
            if task_id == "t1":
                paths.archive("t1")
            status = real(path, task_id)
            if path.parent.parent == paths.active:
                paths.park("t2")
            return status
        monkeypatch.setattr(cli, "read_status", read)
        out = self._list(journal_dir, capsys)
        assert "Malformed" not in out
        assert [row.split()[:2] for row in out.splitlines()[2:]] == [
            ["t2", "pending"]]


class TestTheWrongFolder:
    """Run where no journal is named, a command reads the per-user one,
    and says so: an empty board there is not the team's."""

    @pytest.fixture(autouse=True)
    def _cwd(self, tmp_path, monkeypatch):
        cwd = tmp_path / "cwd"
        cwd.mkdir()
        monkeypatch.chdir(cwd)
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
        self.root = tmp_path / "state" / "tigerharness-journal"
        return cwd

    @pytest.mark.parametrize("argv, code, said", [
        (["list"], 0, "No active tasks in {root}.\n"),
        (["due"], 10, "nothing due"), (["sweep"], 0, "Journal: 0 pending"),
        (["list", "--format", "json"], 0, '"journal": "{root}"'),
        (["due", "--format", "json"], 10, '"journal": "{root}"'),
        (["sweep", "--format", "json"], 0, '"actionable": []'),
    ])
    def test_it_is_named(self, argv, code, said, _cwd, capsys):
        assert main(argv) == code
        got = capsys.readouterr()
        assert said.format(root=self.root) in got.out
        if "json" in argv:
            json.loads(got.out)
        assert got.err == (
            f"note: read the per-user journal, {self.root}, because {_cwd} "
            f"is not a team folder. To see a team's tasks, run this from "
            f"the team's folder.\n")

    @pytest.mark.parametrize("named", ["flag", "env", "team"])
    @pytest.mark.parametrize("verb", ["list", "due", "sweep"])
    def test_no_note_where_the_journal_is_the_one_meant(
        self, verb, named, _cwd, monkeypatch, capsys,
    ):
        argv = [verb]
        if named == "flag":
            argv += ["--journal-dir", str(self.root)]
        elif named == "env":
            monkeypatch.setenv("TIGERHARNESS_JOURNAL_DIR", str(self.root))
        else:
            (_cwd / "configs").mkdir()
            (_cwd / "configs" / "personas.yaml").write_text("personas: []\n")
        assert main(argv) in (0, 10)
        assert capsys.readouterr().err == ""


class TestNotInActive:
    """A task that is parked or closed: the commands that work on one in
    active/ say where it is instead."""

    VERBS = [["status", "t1"], ["claim", "t1"], ["release", "t1"],
             ["resume", "t1"], ["after", "t1"],
             ["step-done", "--task", "t1", "--step", "s", "--output", "n.md"]]

    @pytest.mark.parametrize("argv", VERBS, ids=lambda a: a[0])
    def test_a_parked_task(self, journal_dir, capsys, argv):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.NEEDS_INPUT)
        paths.park("t1")
        assert main(["--journal-dir", str(journal_dir), *argv]) == 1
        assert capsys.readouterr().err == (
            f"error: task t1 waits for the Operator's answer. Leave it; "
            f"`tigerharness journal answer t1`, once they have "
            f"answered, puts it back. It is in {paths.needs_input}\n")

    @pytest.mark.parametrize("state, kind, broken", [
        ("needs_input", "task", False), ("in_progress", "task", False),
        ("done", "task", False), ("in_progress", "held", False),
        ("needs_input", "workflow", False), ("needs_input", "task", True),
    ])
    def test_answer_is_named_only_when_it_would_work(
        self, journal_dir, capsys, state, kind, broken,
    ):
        """It refuses a tray task that is retired, done (an abort cut off),
        attached or unreadable."""
        paths = JournalPaths(root=journal_dir)
        if kind == "workflow":
            _seed_workflow(paths, "t1", tray="needs_input", state=state)
        else:
            _seed(paths, "t1", state=State(state),
                  session_ref="held" if kind == "held" else None)
            paths.park("t1")
        if broken:
            (paths.needs_input_dir("t1") / "status.json").write_text("{")
        def run(verb):
            rc = main(["--journal-dir", str(journal_dir), verb, "t1",
                       *(["--say", "go on", *_asked(journal_dir, "t1")]
                         if verb == "answer" else [])])
            return rc, capsys.readouterr().err
        rc, said = run("status")
        assert rc == 1
        assert f" in {paths.needs_input}" in said
        works = run("answer")[0] == 0
        assert ("journal answer" in said) is works
        assert (", not in active/\n" in said) is not works

    @pytest.mark.parametrize("argv", VERBS, ids=lambda a: a[0])
    def test_a_closed_task(self, journal_dir, capsys, argv):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.DONE)
        paths.archive("t1")
        assert main(["--journal-dir", str(journal_dir), *argv]) == 1
        assert capsys.readouterr().err == (
            f"error: task t1 is closed (finished, or aborted): it is in "
            f"{paths.done}\n")


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------

class TestCmdStatus:
    def test_prints_json_of_known_task(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "20260602-a-11111111")
        rc = main([
            "--journal-dir", str(journal_dir),
            "status", "20260602-a-11111111",
        ])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["id"] == "20260602-a-11111111"

    def test_retired_workflow_status_round_trips(self, journal_dir, capsys):
        """`journal status` on an old kind=workflow task prints a JSON
        that parses back into the same Status, legacy keys dropped."""
        paths = JournalPaths(root=journal_dir)
        _seed_workflow(paths, "20260602-w-55555555", compile_pending=True,
                       compile_phase="pending")
        rc = main([
            "--journal-dir", str(journal_dir),
            "status", "20260602-w-55555555",
        ])
        assert rc == 0
        out = capsys.readouterr().out
        assert "compile_phase" not in out
        round_tripped = Status.from_json(out)
        assert round_tripped.kind == "workflow"
        assert round_tripped.retired

    def test_unknown_task_returns_1(self, journal_dir, capsys):
        # Ensure structure exists so missing-id is what we test, not
        # missing-dir.
        JournalPaths(root=journal_dir).ensure()
        rc = main([
            "--journal-dir", str(journal_dir),
            "status", "20260602-nope-99999999",
        ])
        assert rc == 1
        assert "no task" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# sweep
# ---------------------------------------------------------------------------

class TestCmdSweep:
    def test_empty_prints_summary(self, journal_dir, capsys):
        rc = main(["--journal-dir", str(journal_dir), "sweep"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "0 pending" in out

    def test_archives_and_lists_actionable(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "p1", state=State.PENDING)
        _seed(paths, "d1", state=State.DONE)
        # Detached in_progress -> idle/resumable.
        _seed(paths, "ip-idle", state=State.IN_PROGRESS,
              updated_at="2026-06-02T08:00:00Z")
        rc = main(["--journal-dir", str(journal_dir), "sweep"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Archived" in out and "d1" in out
        # Finish-before-start: the resumable in_progress task is the
        # pick, ahead of the pending one.
        assert "Actionable" in out and "ip-idle" in out
        assert "1 resumable" in out
        assert "1 pending" in out

    def test_blocked_and_malformed_surfaced(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "bl1", state=State.BLOCKED)
        # Malformed
        (paths.active / "bad").mkdir()
        (paths.active / "bad" / "status.json").write_text("{not")
        rc = main(["--journal-dir", str(journal_dir), "sweep"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Blocked" in out
        assert "bl1" in out
        assert "Malformed" in out

    def test_json_format(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "p1", state=State.PENDING)
        rc = main([
            "--journal-dir", str(journal_dir),
            "sweep", "--format", "json",
        ])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["pending"] == ["p1"]
        assert payload["actionable"] == ["p1"]

    def test_text_lists_busy_tasks(self, journal_dir, capsys,
                                   sandbox_proc):
        paths = JournalPaths(root=journal_dir)
        # Attached, and the claiming process runs -> busy, shown with the
        # process that holds it, however old its last write.
        _seed(paths, "b1", state=State.IN_PROGRESS, session_ref="held",
              updated_at="2026-06-02T08:00:00Z",
              owner=sandbox_proc.other(pid=4242))
        rc = main(["--journal-dir", str(journal_dir), "sweep"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Busy" in out
        assert ("b1  Task b1  (held by pid 4242 (claude); last written "
                in out)
        assert "d ago)" in out
        assert "cannot tell whether" not in out

    def test_busy_shows_its_age(self, journal_dir, capsys, sandbox_proc,
                                monkeypatch):
        """J-1: how long since a busy task was written, so an abandoned
        claim stands out."""
        from tigerharness.journal import cli as _cli
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "b1", state=State.IN_PROGRESS, session_ref="held",
              updated_at="2026-06-02T08:00:00Z",
              owner=sandbox_proc.other(pid=4242))
        noon = 1780401600.0  # 2026-06-02T12:00:00Z
        monkeypatch.setattr(_cli.time, "time", lambda: noon)
        assert main(["--journal-dir", str(journal_dir), "sweep"]) == 0
        assert "last written 4h00m ago" in capsys.readouterr().out
        monkeypatch.setattr(_cli.time, "time", lambda: noon - 4 * 3600 + 90)
        assert main(["--journal-dir", str(journal_dir), "sweep",
                     "--format", "json"]) == 0
        assert json.loads(capsys.readouterr().out)["busy_age"] == {"b1": "1m"}

    def test_an_owner_that_cannot_be_checked_is_busy_with_a_note(
        self, journal_dir, capsys, sandbox_proc,
    ):
        """C-5: the owner is another user's process, hidden from this
        reader. Busy -- never taken over -- and the Operator is told how
        to free it."""
        paths = JournalPaths(root=journal_dir)
        hidden = sandbox_proc.owner(4242, 700, uid=os.getuid() + 1)
        _seed(paths, "u1", state=State.IN_PROGRESS, session_ref="held",
              owner=hidden)
        _seed(paths, "p1")
        assert main(["--journal-dir", str(journal_dir), "sweep"]) == 0
        out = capsys.readouterr().out
        assert "1 busy" in out and "Actionable" not in out
        assert "cannot tell whether that process still runs" in out
        assert "tigerharness journal release u1" in out
        assert main(["--journal-dir", str(journal_dir), "sweep",
                     "--format", "json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["owner_unknown"] == ["u1"]
        assert payload["in_progress_busy"] == ["u1"]
        assert payload["actionable"] == []

    def test_tasks_at_the_claim_cap_are_listed_not_offered(
        self, journal_dir, capsys, sandbox_proc,
    ):
        """L-4: the next claim would only block them."""
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "c1", state=State.IN_PROGRESS, sessions=5,
              max_sessions=5)
        _seed(paths, "p1", max_sessions=1, sessions=1)
        assert main(["--journal-dir", str(journal_dir), "sweep"]) == 0
        out = capsys.readouterr().out
        assert "2 at the claim cap" in out
        assert "`tigerharness journal release <id>` allows one more" in out
        assert "c1  [in_progress]  Task c1  (5/5 claims)" in out
        assert "p1  [pending]  Task p1  (1/1 claims)" in out
        assert "Actionable" not in out
        assert main(["--journal-dir", str(journal_dir), "sweep",
                     "--format", "json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["at_cap"] == ["c1", "p1"]
        assert payload["actionable"] == []

    def test_stuck_timeout_flag_is_gone(self, journal_dir, capsys):
        with pytest.raises(SystemExit):
            main(["--journal-dir", str(journal_dir), "sweep",
                  "--stuck-timeout", "60"])
        assert "--stuck-timeout" in capsys.readouterr().err

    def test_retired_workflows_listed_apart_never_actionable(
        self, journal_dir, capsys, sandbox_proc,
    ):
        """Old kind=workflow tasks -- busy, idle or parked -- go in their
        own section with the way out, and never into actionable/busy."""
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "p1", state=State.PENDING)
        _seed_workflow(paths, "wf-busy", state="in_progress",
                       session_ref="held",
                       owner=sandbox_proc.other().to_dict())
        _seed_workflow(paths, "wf-parked", tray="needs_input",
                       state="needs_input")
        rc = main(["--journal-dir", str(journal_dir), "sweep"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "2 retired" in out
        assert "Retired (kind=workflow; never picked" in out
        assert "wf-busy  [in_progress]  Old workflow" in out
        assert "wf-parked  [needs_input]  Old workflow" in out
        assert "Busy" not in out
        rc = main(["--journal-dir", str(journal_dir), "sweep",
                   "--format", "json"])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert sorted(payload["retired"]) == ["wf-busy", "wf-parked"]
        assert payload["actionable"] == ["p1"]
        assert payload["in_progress_busy"] == []


# ---------------------------------------------------------------------------
# default journal dir (no --journal-dir arg)
# ---------------------------------------------------------------------------

class TestDefaultJournalDir:
    def test_uses_env_override(
        self, tmp_path, monkeypatch, capsys,
    ):
        """Without ``--journal-dir`` the CLI falls back to
        ``default_journal_root()``, which reads the env."""
        target = tmp_path / "from-env"
        monkeypatch.setenv("TIGERHARNESS_JOURNAL_DIR", str(target))
        rc = main(["sweep"])
        assert rc == 0
        # The sweep ensured active/ exists.
        assert (target / "active").is_dir()


# ---------------------------------------------------------------------------

class TestCmdClaimRelease:
    def test_claim_pending_starts_and_attaches(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1",
                   "--format", "json"])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["task_id"] == "t1"
        assert payload["session_ref"]
        assert payload["sessions"] == 1
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.IN_PROGRESS
        assert s.session_ref == payload["session_ref"]

    def test_claim_idle_in_progress_resumes_and_bumps_sessions(self, journal_dir):
        paths = JournalPaths(root=journal_dir)
        # Detached in_progress -> idle; resumable immediately.
        _seed(paths, "t1", state=State.IN_PROGRESS, sessions=1,
              updated_at="2026-06-02T08:00:00Z")
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1"])
        assert rc == 0
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.session_ref is not None
        assert s.sessions == 2

    def test_claim_records_this_session_as_owner(self, journal_dir,
                                                 capsys, sandbox_proc):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1"])
        assert rc == 0
        out = capsys.readouterr().out
        me = sandbox_proc.me()
        assert f"owner:       pid {me.pid} (claude)" in out
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.owner == me

    def test_claim_busy_refused(self, journal_dir, capsys, sandbox_proc):
        """Another live session holds it -- however old its last write."""
        paths = JournalPaths(root=journal_dir)
        other = sandbox_proc.other(pid=4242)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="held",
              updated_at="2026-01-01T00:00:00Z", owner=other)
        before = paths.status_json("t1").read_bytes()
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1"])
        assert rc == 1
        err = capsys.readouterr().err
        assert "busy" in err and "pid 4242 (claude)" in err
        assert "journal release t1" in err
        assert paths.status_json("t1").read_bytes() == before  # not stolen

    @pytest.mark.parametrize("how", ["exited", "reused", "legacy"])
    def test_claim_crashed_is_reclaimable(self, journal_dir, sandbox_proc,
                                          how):
        """The owner is gone (exited, or its pid now names another
        process), or the claim predates owners: a rescue, however recent
        its last write."""
        paths = JournalPaths(root=journal_dir)
        owner = sandbox_proc.other(pid=4242, starttime=700)
        if how == "exited":
            sandbox_proc.kill(4242)
        elif how == "reused":
            sandbox_proc.add(4242, "bash", starttime=701)
        else:
            owner = None
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="dead",
              sessions=1, updated_at="2999-01-01T00:00:00Z", owner=owner)
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1"])
        assert rc == 0
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.session_ref not in (None, "dead")  # re-attached, ours
        assert s.owner == sandbox_proc.me()
        assert s.sessions == 2

    def test_reclaim_by_the_same_session_is_a_no_op(self, journal_dir,
                                                    capsys):
        """A drive that claims again (after a compaction, say) is told it
        already holds the task; nothing changes, no attempt is counted."""
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        assert main(["--journal-dir", str(journal_dir), "claim", "t1",
                     "--driver", "P"]) == 0
        capsys.readouterr()
        before = paths.status_json("t1").read_bytes()
        entries = worklog.list_entries(paths, "t1")
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1",
                   "--driver", "P", "--format", "json"])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["already_held"] is True
        assert payload["sessions"] == 1
        assert payload["session_ref"] == Status.from_json(
            before.decode()).session_ref
        assert paths.status_json("t1").read_bytes() == before
        assert worklog.list_entries(paths, "t1") == entries  # no new trace
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1"])
        assert rc == 0
        assert "Already held by this session: t1" in capsys.readouterr().out
        assert paths.status_json("t1").read_bytes() == before

    def test_reclaim_by_the_same_session_ignores_the_cap(self, journal_dir):
        """Holding it is not a new attempt, so the cap does not bite."""
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING, max_sessions=1)
        assert main(["--journal-dir", str(journal_dir), "claim", "t1"]) == 0
        assert main(["--journal-dir", str(journal_dir), "claim", "t1"]) == 0
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.IN_PROGRESS and s.sessions == 1

    def test_claim_without_proc_is_refused(
        self, journal_dir, capsys, monkeypatch, tmp_path,
    ):
        """C-5: a claim nobody could check would read as crashed to every
        other drive, so it is not made."""
        from tigerharness.journal import owner as _owner
        monkeypatch.setattr(_owner, "PROC_ROOT", tmp_path / "no-proc")
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        before = paths.status_json("t1").read_bytes()
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1"])
        assert rc == 1
        err = capsys.readouterr().err
        assert "cannot identify the session claiming t1" in err
        assert "boot id or pid namespace" in err
        assert paths.status_json("t1").read_bytes() == before

    def test_claim_held_by_an_uncheckable_owner_is_refused(
        self, journal_dir, capsys, sandbox_proc,
    ):
        """C-5: unknown liveness never authorizes a takeover."""
        paths = JournalPaths(root=journal_dir)
        hidden = sandbox_proc.owner(4242, 700, uid=os.getuid() + 1)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="held",
              sessions=1, owner=hidden)
        before = paths.status_json("t1").read_bytes()
        assert main(["--journal-dir", str(journal_dir), "claim", "t1"]) == 1
        err = capsys.readouterr().err
        assert "cannot be checked from here" in err
        assert "journal release t1" in err
        assert paths.status_json("t1").read_bytes() == before

    def test_same_process_other_session_is_refused(
        self, journal_dir, capsys, sandbox_proc, monkeypatch,
    ):
        """J-1: the VS Code extension's claude hosts many sessions. The
        same process with another session id is another holder."""
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1")
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-a")
        assert main(["--journal-dir", str(journal_dir), "claim", "t1"]) == 0
        capsys.readouterr()
        before = paths.status_json("t1").read_bytes()
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-b")
        assert main(["--journal-dir", str(journal_dir), "claim", "t1"]) == 1
        err = capsys.readouterr().err
        assert "another session of the same process" in err
        assert "session session-a" in err and "session-b" in err
        assert paths.status_json("t1").read_bytes() == before
        monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
        assert main(["--journal-dir", str(journal_dir), "claim", "t1"]) == 1
        assert "this session is unnamed" in capsys.readouterr().err
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-a")
        assert main(["--journal-dir", str(journal_dir), "claim", "t1"]) == 0
        assert "Already held by this session" in capsys.readouterr().out

    def test_claim_done_refused(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.DONE)
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1"])
        assert rc == 1
        assert "not claimable" in capsys.readouterr().err

    def test_release_detaches_and_keeps_in_progress(self, journal_dir,
                                                    sandbox_proc):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok",
              updated_at="2026-06-02T08:00:00Z", owner=sandbox_proc.me())
        rc = main(["--journal-dir", str(journal_dir), "release", "t1",
                   "--next-action", "resume here"])
        assert rc == 0
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.session_ref is None  # detached -> instantly resumable
        assert s.owner is None
        # Nobody holds it, so the file has no owner key (0.6.2 reads it).
        assert "owner" not in json.loads(paths.status_json("t1").read_text())
        assert s.state is State.IN_PROGRESS
        assert s.next_action == "resume here"

    def test_release_to_done(self, journal_dir):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok")
        rc = main(["--journal-dir", str(journal_dir), "release", "t1",
                   "--state", "done"])
        assert rc == 0
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.DONE
        assert s.session_ref is None

    def test_release_to_done_leaves_the_session_that_did(
            self, journal_dir, monkeypatch):
        """For that session's board watch; status.json holds no new key,
        which an older tigerharness would not read."""
        paths = JournalPaths(root=journal_dir)
        run = ["--journal-dir", str(journal_dir), "release", "t1"]
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-1")
        for state in ("in_progress", "blocked"):
            _seed(paths, "t1", state=State.IN_PROGRESS, sessions=2)
            assert main([*run, "--state", state]) == 0
            assert not paths.done_by("t1").exists()
        before = set(json.loads(paths.status_json("t1").read_text()))
        assert main([*run, "--state", "done"]) == 0
        assert json.loads(paths.done_by("t1").read_text()) == {
            "session": "s-1", "sessions": 2}
        assert set(json.loads(paths.status_json("t1").read_text())) == before

    def test_the_session_is_left_before_the_task_reads_done(
            self, journal_dir, monkeypatch):
        """Its watch may read the board at any moment."""
        from tigerharness.journal import cli

        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS)
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-1")
        seen = []
        monkeypatch.setattr(cli, "_write_status_atomic", lambda p, s: seen.append(
            (s.state, p.done_by(s.id).is_file())))
        assert main(["--journal-dir", str(journal_dir), "release", "t1",
                     "--state", "done"]) == 0
        assert seen == [(State.DONE, True)]

    def test_release_to_done_outside_a_session_leaves_none(
            self, journal_dir, monkeypatch):
        """Not even one left by a release that failed."""
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, sessions=2)
        paths.done_by("t1").write_text('{"session": "s-1", "sessions": 2}')
        monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
        assert main(["--journal-dir", str(journal_dir), "release", "t1",
                     "--state", "done"]) == 0
        assert not paths.done_by("t1").exists()

    def test_a_session_note_that_cannot_be_written_does_not_stop_a_release(
            self, journal_dir, monkeypatch, caplog):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS)
        paths.done_by("t1").mkdir()  # a folder is in the way
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-1")
        assert main(["--journal-dir", str(journal_dir), "release", "t1",
                     "--state", "done"]) == 0
        assert "could not write" in caplog.text
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.DONE

    def test_release_session_ref_mismatch_refused(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="real",
              updated_at="2026-06-02T08:00:00Z")
        rc = main(["--journal-dir", str(journal_dir), "release", "t1",
                   "--session-ref", "wrong"])
        assert rc == 1
        assert "does not match" in capsys.readouterr().err
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.session_ref == "real"  # untouched

    def test_release_to_blocked(self, journal_dir):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok")
        rc = main(["--journal-dir", str(journal_dir), "release", "t1",
                   "--state", "blocked", "--next-action", "needs human"])
        assert rc == 0
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.BLOCKED
        assert s.session_ref is None
        assert s.next_action == "needs human"

    @pytest.mark.parametrize("held", ["idle", "crashed"])
    def test_claim_at_cap_self_heals_to_blocked(self, journal_dir, capsys,
                                                sandbox_proc, held):
        """max_sessions caps claims: each is one drive at the task, so
        the claim after the last allowed one blocks it for a person."""
        paths = JournalPaths(root=journal_dir)
        over = {}
        if held == "crashed":
            dead = sandbox_proc.other(pid=4242)
            sandbox_proc.kill(4242)
            over = dict(session_ref="dead", owner=dead)
        _seed(paths, "t1", state=State.IN_PROGRESS, sessions=3,
              max_sessions=3, **over)
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1"])
        assert rc == 1
        err = capsys.readouterr().err
        assert "claimed 3 times without finishing (max_sessions=3)" in err
        assert "marked blocked" in err
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.BLOCKED    # self-healed, not run past cap
        assert s.session_ref is None
        assert s.owner is None
        assert s.sessions == 3             # NOT bumped to 4
        assert "blocked at the claim cap: 3 drives" in s.next_action
        assert "progress.md" in s.next_action

    OUT_OF_TRIES = ("It is out of tries: it has used up its claims (3 of 3), "
                    "so no drive takes it. A person can give it one more: "
                    "`tigerharness journal release t1`.")

    @pytest.mark.parametrize("state, held, sessions, cap", [
        (State.BLOCKED, None, 3, 4),            # out of claims: one more
        (State.BLOCKED, None, 2, 3),            # claims left: none added
        (State.IN_PROGRESS, None, 3, 4),        # idle, and out of claims
        (State.IN_PROGRESS, "crashed", 3, 4),
        (State.IN_PROGRESS, None, 2, 3),
        (State.IN_PROGRESS, "me", 3, 3),        # a drive letting go adds none
        (State.IN_PROGRESS, "unknown", 3, 3),   # it may be at work yet
    ])
    def test_release_lets_a_task_run_again(
        self, journal_dir, capsys, sandbox_proc, state, held, sessions, cap,
    ):
        """`release` is how a person puts a task back; at its claim cap no
        drive would ever be offered it. The session that had its last
        claim does not refill it as it lets go, and says where that leaves
        the task."""
        paths = JournalPaths(root=journal_dir)
        owner = {None: None, "me": sandbox_proc.me(),
                 "crashed": sandbox_proc.owner(99),
                 "unknown": sandbox_proc.owner(4242, 700,
                                               uid=os.getuid() + 1)}[held]
        _seed(paths, "t1", state=state, sessions=sessions, max_sessions=3,
              owner=owner, session_ref="tok" if held else None)
        run = ["--journal-dir", str(journal_dir)]
        assert main([*run, "release", "t1"]) == 0
        out = capsys.readouterr().out
        assert ("it gets one more" in out) == (cap == 4)
        assert (self.OUT_OF_TRIES in out) == (sessions == cap)
        s = Status.from_json(paths.status_json("t1").read_text())
        assert (s.state, s.max_sessions) == (State.IN_PROGRESS, cap)
        if sessions == cap:
            # What the message says works: nobody holds the task now.
            assert main([*run, "release", "t1"]) == 0
            assert "it gets one more" in capsys.readouterr().out
        assert main([*run, "claim", "t1"]) == 0

    @pytest.mark.parametrize("marker", ["TIGERHARNESS_DRIVE_UNIT",
                                        "TIGERHARNESS_WORKER_UNIT"])
    @pytest.mark.parametrize("state, held", [
        (State.BLOCKED, False), (State.IN_PROGRESS, False),
        (State.IN_PROGRESS, True)])
    def test_a_drive_never_refills_a_task(
        self, journal_dir, capsys, sandbox_proc, monkeypatch, state, held,
        marker,
    ):
        """Or the cap would stop nothing; nor does a worker."""
        monkeypatch.setenv(marker, "claude-x.service")
        paths = JournalPaths(root=journal_dir)
        crashed = (dict(owner=sandbox_proc.owner(99), session_ref="tok")
                   if held else {})
        _seed(paths, "t1", state=state, sessions=3, max_sessions=3, **crashed)
        for _ in range(2):
            assert main(["--journal-dir", str(journal_dir), "release",
                         "t1"]) == 0
            assert self.OUT_OF_TRIES in capsys.readouterr().out
        s = Status.from_json(paths.status_json("t1").read_text())
        assert (s.state, s.max_sessions) == (State.IN_PROGRESS, 3)

    @pytest.mark.parametrize("to", ["blocked", "needs_input", "done"])
    def test_out_of_tries_is_said_only_of_work_left(
        self, journal_dir, capsys, tmp_path, to,
    ):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, sessions=3,
              max_sessions=3)
        question = tmp_path / "q.md"
        question.write_text("Which?\n")
        assert main(["--journal-dir", str(journal_dir), "release", "t1",
                     "--state", to, "--question", str(question)]) == 0
        out = capsys.readouterr().out
        assert "out of tries" not in out and "one more" not in out

    def test_a_stopped_task_out_of_tries_is_paused(
        self, journal_dir, capsys, sandbox_proc,
    ):
        """`journal resume` gives it one more."""
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, sessions=3,
              max_sessions=3, owner=sandbox_proc.owner(99),
              session_ref="tok", stop_asked="2026-12-10T08:00:00Z")
        run = ["--journal-dir", str(journal_dir)]
        assert main([*run, "release", "t1"]) == 0
        out = capsys.readouterr().out
        assert "now paused" in out and "one more" not in out
        s = Status.from_json(paths.status_json("t1").read_text())
        assert (s.state, s.max_sessions) == (State.PAUSED, 3)

    @pytest.mark.parametrize("state", ["in_progress", "blocked", "needs_input"])
    @pytest.mark.parametrize("after", [[], ["t0"]])
    def test_release_refuses_a_task_nobody_claimed(
        self, journal_dir, tmp_path, capsys, state, after,
    ):
        """(random walk) It made the task one that was started, so a drive
        took it though what it waits for was not done."""
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t0", state=State.BLOCKED, sessions=1)
        _seed(paths, "t1", after=after)
        before = paths.status_json("t1").read_bytes()
        run = ["--journal-dir", str(journal_dir)]
        assert main([*run, "release", "t1", "--state", state, "--question",
                     _note(tmp_path)]) == 1
        err = capsys.readouterr().err
        assert "t1 is pending: no session has claimed it" in err
        assert "`tigerharness journal stop t1` holds it back" in err
        assert ("It waits for t0; `tigerharness journal after t1 --clear`"
                in err) == bool(after)
        assert paths.status_json("t1").read_bytes() == before
        assert main([*run, "claim", "t1"]) == (1 if after else 0)

    def test_a_task_nobody_claimed_can_be_marked_done(self, journal_dir):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1")
        assert main(["--journal-dir", str(journal_dir), "release", "t1",
                     "--state", "done"]) == 0
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.DONE

    def test_releasing_a_blocked_task_as_done_adds_no_claim(
        self, journal_dir, capsys,
    ):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.BLOCKED, sessions=3, max_sessions=3)
        assert main(["--journal-dir", str(journal_dir), "release", "t1",
                     "--state", "done"]) == 0
        assert "claims" not in capsys.readouterr().out
        s = Status.from_json(paths.status_json("t1").read_text())
        assert (s.state, s.max_sessions) == (State.DONE, 3)

    def test_claims_up_to_the_cap_then_block(self, journal_dir, capsys,
                                             sandbox_proc):
        """End to end: each drive claims once and stops short; the cap
        lets exactly max_sessions of them in."""
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING, max_sessions=2)
        for n in (1, 2):
            assert main(["--journal-dir", str(journal_dir), "claim",
                         "t1"]) == 0
            sandbox_proc.me(starttime=500 + n)  # that drive's session ends
        assert main(["--journal-dir", str(journal_dir), "claim", "t1"]) == 1
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.BLOCKED and s.sessions == 2

    def test_two_processes_claiming_at_once_exactly_one_wins(
        self, journal_dir, sandbox_proc,
    ):
        """C-1, for real: two processes released by one barrier claim the
        same pending task. Each is its own session (its own session id)
        and sleeps between its read and its write, wide enough that
        without the lock both read ``pending`` and both write -- the race
        the re-read used to miss. With the lock, exactly one wins and the
        other finds the task busy; ``sessions`` counts one claim."""
        import multiprocessing

        from tigerharness.journal import cli as _cli

        paths = JournalPaths(root=journal_dir)
        # Both children's parent is this process: make it a claude session.
        sandbox_proc.add(os.getpid(), "claude", starttime=800)
        ctx = multiprocessing.get_context("fork")
        for round_no in range(3):
            task = f"race{round_no}"
            _seed(paths, task)
            barrier = ctx.Barrier(2)
            results = ctx.Queue()

            def claimer(session: str, pause: float) -> None:
                os.environ["CLAUDE_CODE_SESSION_ID"] = session
                real_write = _cli._write_status_atomic

                def slow_write(p, status):
                    time.sleep(pause)
                    real_write(p, status)

                _cli._write_status_atomic = slow_write
                barrier.wait()
                with open(os.devnull, "w") as quiet:
                    with contextlib.redirect_stdout(quiet), \
                            contextlib.redirect_stderr(quiet):
                        rc = main(["--journal-dir", str(journal_dir),
                                   "claim", task])
                results.put((session, rc))

            procs = [ctx.Process(target=claimer, args=("s-a", 0.05)),
                     ctx.Process(target=claimer, args=("s-b", 0.3))]
            for proc in procs:
                proc.start()
            for proc in procs:
                proc.join(30)
                assert proc.exitcode == 0
            rcs = dict(results.get(timeout=5) for _ in procs)
            assert sorted(rcs.values()) == [0, 1], rcs
            winner = next(sess for sess, rc in rcs.items() if rc == 0)
            s = Status.from_json(paths.status_json(task).read_text())
            assert s.sessions == 1
            assert s.owner.session_id == winner

    def test_release_refuses_a_done_task(self, journal_dir, capsys):
        # `release` must not resurrect a terminal (done) task.
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.DONE)
        rc = main(["--journal-dir", str(journal_dir), "release", "t1",
                   "--state", "in_progress"])
        assert rc == 1
        assert "done" in capsys.readouterr().err
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.DONE  # not resurrected

    def test_claim_refuses_retired_workflow(self, journal_dir, capsys):
        """claim refuses an old kind=workflow task, names the release
        that can still run it and the abort that closes it, and writes
        nothing -- the status bytes stay identical."""
        paths = JournalPaths(root=journal_dir)
        sj = _seed_workflow(paths, "wf1")
        before = sj.read_bytes()
        rc = main(["--journal-dir", str(journal_dir), "claim", "wf1",
                   "--driver", "Anzai"])
        assert rc == 1
        err = capsys.readouterr().err
        assert "kind=workflow" in err
        assert "tigerharness[all]==0.6.2" in err
        assert "journal abort wf1" in err
        assert sj.read_bytes() == before
        assert worklog.list_entries(paths, "wf1") == []

    @pytest.mark.parametrize("argv", [["wf1", "--clear"], ["wf1", "t2"]])
    def test_after_refuses_a_retired_workflow(self, journal_dir, capsys,
                                              argv):
        """A rewrite would drop the compile keys 0.6.2 needs."""
        paths = JournalPaths(root=journal_dir)
        sj = _seed_workflow(paths, "wf1")
        before = sj.read_bytes()
        assert main(["--journal-dir", str(journal_dir), "after", *argv]) == 1
        assert "refusing to change what it waits for" in capsys.readouterr().err
        assert sj.read_bytes() == before

    @pytest.mark.parametrize("argv", [
        ["release", "wf1", "--state", "blocked", "--next-action", "stuck"],
        ["release", "wf1", "--state", "done", "--driver", "Anzai"],
        ["release", "wf1"],
    ])
    def test_release_refuses_a_retired_workflow(self, journal_dir, capsys,
                                                argv):
        """release would rewrite the status and drop the compile keys
        0.6.2 needs to load it -- closing the way to finish it -- so it
        refuses, bytes untouched, no worklog entry."""
        paths = JournalPaths(root=journal_dir)
        sj = _seed_workflow(paths, "wf1", state="in_progress", sessions=1,
                            session_ref="old-holder")
        before = sj.read_bytes()
        assert main(["--journal-dir", str(journal_dir), *argv]) == 1
        err = capsys.readouterr().err
        assert "refusing to release" in err
        assert "journal abort wf1" in err
        assert sj.read_bytes() == before
        assert worklog.list_entries(paths, "wf1") == []

    def test_claim_unknown_task_errors(self, journal_dir, capsys):
        rc = main(["--journal-dir", str(journal_dir), "claim", "nope"])
        assert rc == 1
        assert "no task" in capsys.readouterr().err

    def test_release_unknown_task_errors(self, journal_dir, capsys):
        rc = main(["--journal-dir", str(journal_dir), "release", "nope"])
        assert rc == 1
        assert "no task" in capsys.readouterr().err

    def test_claim_stuck_timeout_flag_is_gone(self, journal_dir, capsys):
        with pytest.raises(SystemExit):
            main(["--journal-dir", str(journal_dir), "claim", "t1",
                  "--stuck-timeout", "60"])
        assert "--stuck-timeout" in capsys.readouterr().err


class TestReleaseOriginThreadLine:
    """``release`` prints an ``origin thread:`` cue when the task's
    deferred_origin.json records a Slack origin -- the wrong-thread
    fix's human-facing half (the driver composing the notify sees where
    the Operator asked, and that ``notify --task`` routes there)."""

    def _origin(self, paths: JournalPaths, task_id: str, data) -> None:
        (paths.active / task_id / "deferred_origin.json").write_text(
            data if isinstance(data, str) else json.dumps(data)
        )

    def test_release_prints_origin_line(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok")
        self._origin(paths, "t1", {
            "thread_ts": "1786460709.118669", "channel": "D0B4L5V7RFG",
        })
        rc = main(["--journal-dir", str(journal_dir), "release", "t1",
                   "--state", "done"])
        assert rc == 0
        out = capsys.readouterr().out
        assert (
            "origin thread: 1786460709.118669 (channel D0B4L5V7RFG)" in out
        )
        assert "--task" in out

    def test_release_without_sidecar_has_no_line(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok")
        rc = main(["--journal-dir", str(journal_dir), "release", "t1"])
        assert rc == 0
        assert "origin thread" not in capsys.readouterr().out

    def test_park_prints_origin_line_despite_tray_move(
        self, tmp_path, journal_dir, capsys
    ):
        """The sidecar is read BEFORE the active/ -> needs_input/ move;
        the cue must survive the park."""
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok")
        self._origin(paths, "t1", {"thread_ts": "1.618"})
        q = tmp_path / "q.md"
        q.write_text("**Question:** which?\n")
        rc = main(["--journal-dir", str(journal_dir), "release", "t1",
                   "--state", "needs_input", "--question", str(q)])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Parked t1" in out
        assert "origin thread: 1.618 --" in out  # no channel suffix
        # The command that tells the Operator, with who asks and about what.
        assert ("`tigerharness notify text '<what you ask: at most two short "
                "sentences>' --kind question --task t1`") in out

    @pytest.mark.parametrize("payload", [
        "{not json",
        json.dumps([1, 2]),
        json.dumps({"channel": "DONLY"}),  # no thread_ts
        json.dumps({"thread_ts": "   "}),
    ])
    def test_unusable_sidecars_are_silent(
        self, journal_dir, capsys, payload
    ):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok")
        self._origin(paths, "t1", payload)
        rc = main(["--journal-dir", str(journal_dir), "release", "t1"])
        assert rc == 0
        assert "origin thread" not in capsys.readouterr().out


def _killed(*args, **kwargs):
    """Stands in for the step of a command its process dies at."""
    raise KeyboardInterrupt


class TestNeedsInputParkAndAnswer:
    """``release --state needs_input`` parks a task to the needs_input/
    tray with a questions.md Q block; ``answer`` re-enters it to active/
    as in_progress (idle). See docs/journal-operator-questions.md."""

    def _question(self, tmp_path, text="**Question:** which cache?\n"):
        q = tmp_path / "q.md"
        q.write_text(text)
        return str(q)

    def test_park_moves_to_tray_and_writes_questions(self, tmp_path, journal_dir,
                                                     sandbox_proc):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok",
              owner=sandbox_proc.me())
        rc = main(["--journal-dir", str(journal_dir), "release", "t1",
                   "--state", "needs_input",
                   "--question", self._question(tmp_path)])
        assert rc == 0
        # Moved out of active/ into needs_input/.
        assert not paths.task_dir("t1").exists()
        assert paths.needs_input_dir("t1").is_dir()
        s = Status.from_json(
            (paths.needs_input_dir("t1") / "status.json").read_text()
        )
        assert s.state is State.NEEDS_INPUT
        assert s.session_ref is None  # detached
        assert s.owner is None
        q = (paths.needs_input_dir("t1") / "questions.md").read_text()
        assert "# Operator questions -- t1" in q
        assert "## Q1" in q
        assert "**Status:** OPEN" in q
        assert "which cache?" in q
        assert "journal answer t1" in q

    def test_park_asker_defaults_to_persona_else_driver(
        self, tmp_path, journal_dir,
    ):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok",
              persona="Mitsui")
        # No --driver -> asker falls back to the assigned persona.
        main(["--journal-dir", str(journal_dir), "release", "t1",
              "--state", "needs_input", "--question", self._question(tmp_path)])
        q = (paths.needs_input_dir("t1") / "questions.md").read_text()
        assert "asked by Mitsui" in q

    def test_park_uses_driver_as_asker(self, tmp_path, journal_dir):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok")
        main(["--journal-dir", str(journal_dir), "release", "t1",
              "--state", "needs_input", "--driver", "Anzai",
              "--question", self._question(tmp_path)])
        q = (paths.needs_input_dir("t1") / "questions.md").read_text()
        assert "asked by Anzai" in q

    def test_park_requires_question(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok")
        rc = main(["--journal-dir", str(journal_dir), "release", "t1",
                   "--state", "needs_input"])
        assert rc == 1
        assert "question is the ticket" in capsys.readouterr().err
        # No mutation, no move: still active + in_progress.
        assert paths.task_dir("t1").is_dir()
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.IN_PROGRESS

    def test_park_empty_question_refused(self, tmp_path, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok")
        rc = main(["--journal-dir", str(journal_dir), "release", "t1",
                   "--state", "needs_input",
                   "--question", self._question(tmp_path, "   \n")])
        assert rc == 1
        assert "empty" in capsys.readouterr().err
        assert paths.task_dir("t1").is_dir()  # untouched

    def test_park_unreadable_question_refused(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok")
        rc = main(["--journal-dir", str(journal_dir), "release", "t1",
                   "--state", "needs_input",
                   "--question", str(journal_dir / "nope.md")])
        assert rc == 1
        assert "cannot read" in capsys.readouterr().err

    def test_answer_reactivates_to_idle_in_progress(self, tmp_path, journal_dir):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok")
        main(["--journal-dir", str(journal_dir), "release", "t1",
              "--state", "needs_input", "--question", self._question(tmp_path)])
        rc = main(["--journal-dir", str(journal_dir), "answer", "t1", *_asked(journal_dir, "t1"), "--say", "go on"])
        assert rc == 0
        assert paths.task_dir("t1").is_dir()           # back in active/
        assert not paths.needs_input_dir("t1").exists()  # gone from tray
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.IN_PROGRESS
        assert s.session_ref is None  # idle, instantly resumable
        assert s.next_action == ("Operator answered -- read their answer in "
                                 "journal/operator/t1.md and continue")

    def test_answer_with_note_overrides_next_action(self, tmp_path, journal_dir):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok")
        main(["--journal-dir", str(journal_dir), "release", "t1",
              "--state", "needs_input", "--question", self._question(tmp_path)])
        main(["--journal-dir", str(journal_dir), "answer", "t1", *_asked(journal_dir, "t1"), "--say", "go on",
              "--note", "use redis LRU"])
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.next_action == "use redis LRU"

    def test_answer_at_the_claim_cap_allows_one_more_claim(
        self, tmp_path, journal_dir,
    ):
        """Or no drive would ever be offered the Operator's answer."""
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok",
              sessions=5, max_sessions=5)
        main(["--journal-dir", str(journal_dir), "release", "t1",
              "--state", "needs_input", "--question", self._question(tmp_path)])
        assert main(["--journal-dir", str(journal_dir), "answer", "t1", *_asked(journal_dir, "t1"), "--say", "go on"]) == 0
        s = Status.from_json(paths.status_json("t1").read_text())
        assert (s.sessions, s.max_sessions) == (5, 6)
        assert main(["--journal-dir", str(journal_dir), "claim", "t1"]) == 0

    def test_answer_unknown_task_errors(self, journal_dir, capsys):
        rc = main(["--journal-dir", str(journal_dir), "answer", "nope", "--say", "go on"])
        assert rc == 1
        assert "no task 'nope'" in capsys.readouterr().err
        JournalPaths(root=journal_dir).ensure()
        assert main(["--journal-dir", str(journal_dir), "answer", "nope", "--say", "go on"]) == 1
        assert "no parked task 'nope'" in capsys.readouterr().err

    def test_answer_wrong_state_refused(self, journal_dir, capsys):
        # A dir in the tray whose state is NOT needs_input is refused.
        paths = JournalPaths(root=journal_dir)
        paths.ensure()
        paths.needs_input_dir("t1").mkdir(parents=True)
        s = Status(
            id="t1", title="T", kind="task", persona="P",
            state=State.BLOCKED, sessions=1, max_sessions=5,
            created_at="2026-06-02T08:00:00Z",
            updated_at="2026-06-02T08:00:00Z",
        )
        status_json = paths.needs_input_dir("t1") / "status.json"
        answer = ["--journal-dir", str(journal_dir), "answer", "t1", *_asked(journal_dir, "t1"), "--say", "go on"]
        for wrong in (dict(), dict(state=State.IN_PROGRESS, session_ref="x")):
            status_json.write_text(replace(s, **wrong).to_json())
            assert main(answer) == 1
            assert ("is in needs_input/ but state="
                    in capsys.readouterr().err)
        _seed(paths, "t2")
        assert main(["--journal-dir", str(journal_dir), "answer", "t2",
                     "--say", "go on"]) == 1
        assert "has no question waiting for an answer: it is pending" in (
            capsys.readouterr().err)

    def test_answer_finishes_one_that_was_cut_off(
        self, journal_dir, capsys, monkeypatch, sandbox_proc,
    ):
        """(random walk) `journal answer`, killed between its write and its
        move: no command found the task again."""
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.NEEDS_INPUT, sessions=1)
        shutil.move(paths.active / "t1", paths.needs_input / "t1")
        run = ["--journal-dir", str(journal_dir)]
        with monkeypatch.context() as m, pytest.raises(KeyboardInterrupt):
            m.setattr(JournalPaths, "reactivate", _killed)
            main([*run, "answer", "t1", *_asked(journal_dir, "t1"), "--say", "go on", "--note", "use plan B"])
        assert main([*run, "answer", "t1", *_asked(journal_dir, "t1"), "--say", "go on"]) == 0
        assert "moved needs_input/ -> active/" in capsys.readouterr().out
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.next_action == "use plan B"  # the one that was killed said so
        assert not paths.needs_input_dir("t1").exists()
        assert main([*run, "claim", "t1"]) == 0

    def test_the_note_of_the_answer_run_again_wins(self, journal_dir):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, sessions=1,
              next_action="use plan B")
        shutil.move(paths.active / "t1", paths.needs_input / "t1")
        assert main(["--journal-dir", str(journal_dir), "answer", "t1", *_asked(journal_dir, "t1"), "--say", "go on",
                     "--note", "use plan C"]) == 0
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.next_action == "use plan C"

    def test_answer_a_park_that_was_cut_off(
        self, tmp_path, journal_dir, capsys, monkeypatch, sandbox_proc,
    ):
        """(random walk) A park, killed between its write and its move: the
        task waits for its answer in active/, where a drive could claim it
        and `answer` did not look."""
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, sessions=1,
              session_ref="tok", owner=sandbox_proc.me())
        run = ["--journal-dir", str(journal_dir)]
        park = [*run, "release", "t1", "--state", "needs_input",
                "--question", self._question(tmp_path)]
        with monkeypatch.context() as m, pytest.raises(KeyboardInterrupt):
            m.setattr(JournalPaths, "park", _killed)
            main(park)
        # Nor may it be taken back unanswered.
        for words in (["claim", "t1"], ["release", "t1"],
                      ["release", "t1", "--state", "blocked"]):
            assert main([*run, *words]) == 1
            assert ("task t1 waits for the Operator's answer. Leave it; "
                    "`tigerharness journal answer t1`, once they "
                    "have answered") in capsys.readouterr().err
        os.utime(paths.active, (1, 1))
        assert main([*run, "answer", "t1", *_asked(journal_dir, "t1"), "--say", "go on"]) == 0
        # The drive timer's watcher looks at the journal when it changes.
        assert paths.active.stat().st_mtime > 1
        assert "Answered t1: (state=in_progress, idle)" in capsys.readouterr().out
        s = Status.from_json(paths.status_json("t1").read_text())
        assert (s.state, s.session_ref) == (State.IN_PROGRESS, None)

    def test_a_park_that_was_cut_off_can_be_run_again(
        self, tmp_path, journal_dir,
    ):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.NEEDS_INPUT, sessions=1)
        assert main(["--journal-dir", str(journal_dir), "release", "t1",
                     "--state", "needs_input", "--question",
                     self._question(tmp_path)]) == 0
        assert (paths.needs_input_dir("t1") / "questions.md").is_file()
        assert not paths.task_dir("t1").exists()

    def test_a_park_that_was_cut_off_has_its_question(
        self, tmp_path, journal_dir, monkeypatch, sandbox_proc,
    ):
        """(random walk) The question was written last, so a park that was
        killed waited for the answer to a question nobody could read."""
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, sessions=1,
              session_ref="tok", owner=sandbox_proc.me())
        with monkeypatch.context() as m, pytest.raises(KeyboardInterrupt):
            m.setattr("tigerharness.journal.cli._append_question_block", _killed)
            main(["--journal-dir", str(journal_dir), "release", "t1", "--state",
                  "needs_input", "--question", self._question(tmp_path)])
        s = Status.from_json(paths.status_json("t1").read_text())
        assert (s.state, s.session_ref) == (State.IN_PROGRESS, "tok")

    def test_answer_a_task_that_asked_nothing(self, journal_dir, capsys):
        """The usual wrong turn: answering a task that is not parked. The
        refusal says so in a user's words, not as a folder/state mismatch."""
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        before = paths.status_json("t1").read_bytes()
        assert main(["--journal-dir", str(journal_dir), "answer", "t1", *_asked(journal_dir, "t1"), "--say", "go on"]) == 1
        err = capsys.readouterr().err
        assert "has no question waiting for an answer: it is pending" in err
        assert "refusing" not in err
        assert paths.status_json("t1").read_bytes() == before

    def test_answer_active_collision_refused(self, tmp_path, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok")
        main(["--journal-dir", str(journal_dir), "release", "t1",
              "--state", "needs_input", "--question", self._question(tmp_path)])
        # A same-id dir reappears in active/ -> reactivate must refuse.
        (paths.active / "t1").mkdir()
        rc = main(["--journal-dir", str(journal_dir), "answer", "t1", *_asked(journal_dir, "t1"), "--say", "go on"])
        assert rc == 1
        assert "already exists" in capsys.readouterr().err
        # Parked status untouched (still needs_input in the tray).
        s = Status.from_json(
            (paths.needs_input_dir("t1") / "status.json").read_text()
        )
        assert s.state is State.NEEDS_INPUT

    def test_questions_md_numbers_across_parks(self, tmp_path, journal_dir):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok")
        main(["--journal-dir", str(journal_dir), "release", "t1",
              "--state", "needs_input",
              "--question", self._question(tmp_path, "first ask\n")])
        main(["--journal-dir", str(journal_dir), "answer", "t1", *_asked(journal_dir, "t1"), "--say", "go on"])
        # Park a second time -> Q2 appends, header not duplicated.
        main(["--journal-dir", str(journal_dir), "release", "t1",
              "--state", "needs_input",
              "--question", self._question(tmp_path, "second ask\n")])
        q = (paths.needs_input_dir("t1") / "questions.md").read_text()
        assert "## Q1" in q and "## Q2" in q
        assert q.count("# Operator questions -- t1") == 1
        assert "first ask" in q and "second ask" in q


# ---------------------------------------------------------------------------
# Phase 1b: per-persona worklog side-effects on claim / release
# ---------------------------------------------------------------------------

class TestClaimDriverWorklog:
    """``--driver`` makes ``claim`` leave a thin driver trace; without it
    the plain subscription backend keeps its no-worklog behaviour."""

    def test_no_driver_writes_no_worklog(self, journal_dir):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        assert main(["--journal-dir", str(journal_dir), "claim", "t1"]) == 0
        assert worklog.list_entries(paths, "t1") == []
        assert not paths.worklog("t1").exists()

    def test_pending_claim_records_new(self, journal_dir):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1",
                   "--driver", "Anzai"])
        assert rc == 0
        [e] = worklog.list_entries(paths, "t1")
        assert e.persona == "Anzai"
        assert e.step == "drive"
        assert e.reason == "new"
        assert e.role == "driver"
        assert e.kind == "task"
        assert "Drove" in e.body

    def test_idle_resume_records_resume(self, journal_dir):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, sessions=1,
              updated_at="2026-06-02T08:00:00Z")
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1",
                   "--driver", "Anzai"])
        assert rc == 0
        [e] = worklog.list_entries(paths, "t1")
        assert e.reason == "resume"

    def test_crashed_rescue_records_rescue(self, journal_dir):
        paths = JournalPaths(root=journal_dir)
        # Attached, but the claiming process is gone.
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="dead",
              updated_at="2026-06-02T08:00:00Z")
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1",
                   "--driver", "Anzai"])
        assert rc == 0
        [e] = worklog.list_entries(paths, "t1")
        assert e.reason == "rescue"

    def test_worklog_write_failure_is_warned_not_fatal(
        self, journal_dir, capsys, monkeypatch,
    ):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)

        def _boom(*a, **k):
            raise OSError("disk full")

        monkeypatch.setattr(worklog, "write_entry", _boom)
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1",
                   "--driver", "Anzai"])
        # The claim itself still succeeds; the trace is best-effort.
        assert rc == 0
        assert "warning" in capsys.readouterr().err.lower()
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.IN_PROGRESS


class TestClaimDriveThreadIsGone:
    """The drive-session registry (``journal/.drive-sessions.json``) told
    tiger-memory which transcripts to skip; it went with tiger-memory
    (ADR 0014, phase 6). ``--drive-thread`` is a usage error, and the
    retired bridge's ``TIGERHARNESS_SLACK_THREAD_TS`` is ignored."""

    def test_drive_thread_flag_is_gone(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        with pytest.raises(SystemExit) as exc:
            main(["--journal-dir", str(journal_dir), "claim", "t1",
                  "--driver", "Anzai", "--drive-thread", "171.99"])
        assert exc.value.code == 2
        assert "--drive-thread" in capsys.readouterr().err
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.PENDING

    def test_thread_env_writes_no_registry(self, journal_dir, monkeypatch):
        monkeypatch.setenv("TIGERHARNESS_SLACK_THREAD_TS", "555.42")
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        assert main(["--journal-dir", str(journal_dir), "claim", "t1",
                     "--driver", "Anzai"]) == 0
        assert not (journal_dir / ".drive-sessions.json").exists()
        # --driver still records who drove.
        notes = list(paths.worklog("t1").glob("*-anzai-drive.md"))
        assert len(notes) == 1


class TestReleaseTaskCompletionGate:
    """Marking a kind=task DONE in a drive requires the assigned persona's
    work note (--output): the note is the ticket to advance."""

    def _note(self, tmp_path, text="Implemented X; tests green.\n"):
        p = tmp_path / "note.md"
        p.write_text(text)
        return str(p)

    def test_done_with_output_writes_persona_entry(
        self, journal_dir, tmp_path,
    ):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok",
              persona="Rukawa")
        rc = main(["--journal-dir", str(journal_dir), "release", "t1",
                   "--state", "done", "--driver", "Anzai",
                   "--output", self._note(tmp_path)])
        assert rc == 0
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.DONE
        [e] = worklog.list_entries(paths, "t1")
        assert e.persona == "Rukawa"          # the assignee, not the driver
        assert e.step == "task-work"
        assert "Implemented X" in e.body

    def test_done_without_output_refused(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok",
              persona="Rukawa")
        rc = main(["--journal-dir", str(journal_dir), "release", "t1",
                   "--state", "done", "--driver", "Anzai"])
        assert rc == 1
        assert "--output" in capsys.readouterr().err
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.IN_PROGRESS   # NOT marked done
        assert worklog.list_entries(paths, "t1") == []

    def test_done_with_empty_output_refused(
        self, journal_dir, tmp_path, capsys,
    ):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok",
              persona="Rukawa")
        rc = main(["--journal-dir", str(journal_dir), "release", "t1",
                   "--state", "done", "--driver", "Anzai",
                   "--output", self._note(tmp_path, "   \n")])
        assert rc == 1
        assert "empty" in capsys.readouterr().err
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.IN_PROGRESS

    def test_done_with_unreadable_output_refused(
        self, journal_dir, tmp_path, capsys,
    ):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok",
              persona="Rukawa")
        missing = str(tmp_path / "nope.md")
        rc = main(["--journal-dir", str(journal_dir), "release", "t1",
                   "--state", "done", "--driver", "Anzai",
                   "--output", missing])
        assert rc == 1
        assert "cannot read" in capsys.readouterr().err
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.IN_PROGRESS

    def test_done_with_note_write_failure_refused(
        self, journal_dir, tmp_path, capsys, monkeypatch,
    ):
        # A disk failure writing the work note must refuse CLEANLY (rc=1),
        # leaving the task in_progress + resumable -- not escape as a
        # traceback out of an un-guarded main(). Mirrors the step-done gate.
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok",
              persona="Rukawa")

        def _boom(*a, **k):
            raise OSError("disk full")

        monkeypatch.setattr(worklog, "write_entry", _boom)
        rc = main(["--journal-dir", str(journal_dir), "release", "t1",
                   "--state", "done", "--driver", "Anzai",
                   "--output", self._note(tmp_path)])
        assert rc == 1
        assert "could not write the work note" in capsys.readouterr().err
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.IN_PROGRESS   # NOT marked done -> resumable

    def test_clean_stop_in_progress_needs_no_output(self, journal_dir):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok",
              persona="Rukawa")
        rc = main(["--journal-dir", str(journal_dir), "release", "t1",
                   "--driver", "Anzai"])
        assert rc == 0
        assert worklog.list_entries(paths, "t1") == []  # no note on a pause

    def test_no_driver_done_keeps_plain_behaviour(self, journal_dir):
        # The plain subscription backend (no --driver) marks done with no
        # note requirement and no worklog side-effect.
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok",
              persona="Rukawa")
        rc = main(["--journal-dir", str(journal_dir), "release", "t1",
                   "--state", "done"])
        assert rc == 0
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.DONE
        assert worklog.list_entries(paths, "t1") == []

    def test_full_drive_cycle_two_entries(self, journal_dir, tmp_path):
        # claim (driver trace) + release done (assignee work note) leave
        # two correctly-attributed entries for the one task.
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING, persona="Rukawa")
        assert main(["--journal-dir", str(journal_dir), "claim", "t1",
                     "--driver", "Anzai"]) == 0
        assert main(["--journal-dir", str(journal_dir), "release", "t1",
                     "--state", "done", "--driver", "Anzai",
                     "--output", self._note(tmp_path)]) == 0
        entries = worklog.list_entries(paths, "t1")
        assert [(e.seq, e.persona, e.step) for e in entries] == [
            (1, "Anzai", "drive"),
            (2, "Rukawa", "task-work"),
        ]


# ---------------------------------------------------------------------------
# step-done: one step's note, filed in a persona's memory (ADR 0014 shape)
# ---------------------------------------------------------------------------

_STEP_ROSTER = """\
default_persona: Ayako
personas:
  - name: Ayako
  - name: Akagi
    aliases: [Gori]
"""


class TestStepDone:
    """``journal step-done --task ID --step NAME --output FILE
    [--persona P] [--verdict pass|fail|n/a]`` writes one worklog entry
    and one progress.md line on a claimed kind=task, and nothing else."""

    @pytest.fixture
    def team(self, tmp_path):
        """A team folder whose journal/ is the journal under test, so
        --persona resolves against its roster."""
        team = tmp_path / "team"
        (team / "configs").mkdir(parents=True)
        (team / "configs" / "personas.yaml").write_text(_STEP_ROSTER)
        return team

    def _claimed(self, journal_dir, task_id="t1", persona="Ayako"):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, task_id, state=State.IN_PROGRESS, sessions=1,
              persona=persona, session_ref="me")
        return paths

    def _run(self, journal_dir, output, *extra, task="t1", step="review"):
        return main(["--journal-dir", str(journal_dir), "step-done",
                     "--task", task, "--step", step, "--output", output,
                     *extra])

    def test_default_persona_is_the_assignee(self, journal_dir, tmp_path,
                                             capsys):
        paths = self._claimed(journal_dir)
        before = json.loads(paths.status_json("t1").read_text())
        assert self._run(journal_dir, _note(tmp_path)) == 0
        [e] = worklog.list_entries(paths, "t1")
        assert (e.persona, e.step, e.kind) == ("Ayako", "review", "task")
        assert e.objective == "Task t1"
        assert e.verdict is None
        assert e.ended_at
        assert "Did the step" in e.body
        # No state, no heartbeat, no hand-off: only updated_at moves, to
        # the step's own time.
        after = json.loads(paths.status_json("t1").read_text())
        assert after["updated_at"] == e.ended_at != before["updated_at"]
        assert {**after, "updated_at": None} == {**before, "updated_at": None}
        progress = paths.progress_md("t1").read_text()
        assert progress.count("\n") == 1
        assert "step-done `review` by Ayako: worklog/0001-ayako-review.md" \
            in progress
        out = capsys.readouterr().out
        assert "step-done: review by Ayako" in out
        assert "0001-ayako-review.md" in out

    def test_persona_alias_is_canonicalized(self, team, tmp_path, capsys):
        journal_dir = team / "journal"
        paths = self._claimed(journal_dir)
        rc = self._run(journal_dir, _note(tmp_path), "--persona", " gori ",
                       "--verdict", "pass", "--format", "json")
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert data["persona"] == "Akagi"
        assert data["verdict"] == "pass"
        assert data["step"] == "review"
        assert data["task_id"] == "t1"
        assert data["worklog_seq"] == 1
        assert data["worklog_path"].endswith("0001-akagi-review.md")
        [e] = worklog.list_entries(paths, "t1")
        assert (e.persona, e.verdict) == ("Akagi", "pass")
        assert "(pass) by Akagi" in paths.progress_md("t1").read_text()

    def test_unknown_persona_is_refused(self, team, tmp_path, capsys):
        journal_dir = team / "journal"
        paths = self._claimed(journal_dir)
        rc = self._run(journal_dir, _note(tmp_path), "--persona", "Mitsui")
        assert rc == 2
        err = capsys.readouterr().err
        assert "'Mitsui' is not on the roster" in err
        assert "personas.yaml" in err
        assert worklog.list_entries(paths, "t1") == []

    @pytest.mark.parametrize("blank", ["", "  "])
    def test_blank_persona_is_refused(self, journal_dir, tmp_path, capsys,
                                      blank):
        paths = self._claimed(journal_dir)
        rc = self._run(journal_dir, _note(tmp_path), "--persona", blank)
        assert rc == 2
        assert "--persona cannot be blank" in capsys.readouterr().err
        assert worklog.list_entries(paths, "t1") == []

    def test_no_team_root_takes_the_name_as_given(self, journal_dir,
                                                  tmp_path):
        paths = self._claimed(journal_dir)
        assert self._run(journal_dir, _note(tmp_path),
                         "--persona", "Rukawa") == 0
        [e] = worklog.list_entries(paths, "t1")
        assert e.persona == "Rukawa"

    def test_blank_step_is_refused(self, journal_dir, tmp_path, capsys):
        paths = self._claimed(journal_dir)
        assert self._run(journal_dir, _note(tmp_path), step="  ") == 2
        assert "--step cannot be blank" in capsys.readouterr().err
        assert worklog.list_entries(paths, "t1") == []

    def test_empty_note_is_refused(self, journal_dir, tmp_path, capsys):
        paths = self._claimed(journal_dir)
        assert self._run(journal_dir, _note(tmp_path, text=" \n")) == 1
        assert "is empty" in capsys.readouterr().err
        assert worklog.list_entries(paths, "t1") == []
        assert not paths.progress_md("t1").exists()

    def test_unreadable_note_is_refused(self, journal_dir, tmp_path, capsys):
        paths = self._claimed(journal_dir)
        assert self._run(journal_dir, str(tmp_path / "missing.md")) == 1
        assert "cannot read --output" in capsys.readouterr().err
        assert worklog.list_entries(paths, "t1") == []

    @pytest.mark.parametrize("state", [State.PENDING, State.BLOCKED,
                                       State.DONE])
    def test_unclaimed_task_is_refused(self, journal_dir, tmp_path, capsys,
                                       state):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=state)
        assert self._run(journal_dir, _note(tmp_path)) == 1
        assert "Claim it first" in capsys.readouterr().err
        assert worklog.list_entries(paths, "t1") == []

    def test_session_ref_mismatch_is_refused(self, journal_dir, tmp_path,
                                             capsys):
        paths = self._claimed(journal_dir)
        rc = self._run(journal_dir, _note(tmp_path), "--session-ref", "other")
        assert rc == 1
        assert "does not match the current holder" in capsys.readouterr().err
        assert worklog.list_entries(paths, "t1") == []

    def test_session_ref_match_records(self, journal_dir, tmp_path):
        paths = self._claimed(journal_dir)
        assert self._run(journal_dir, _note(tmp_path),
                         "--session-ref", "me") == 0
        assert len(worklog.list_entries(paths, "t1")) == 1

    def test_unknown_task(self, journal_dir, tmp_path, capsys):
        JournalPaths(root=journal_dir).ensure()
        assert self._run(journal_dir, _note(tmp_path), task="nope") == 1
        assert "no task" in capsys.readouterr().err

    def test_retired_workflow_is_refused(self, journal_dir, tmp_path, capsys):
        paths = JournalPaths(root=journal_dir)
        sj = _seed_workflow(paths, "wf1", state="in_progress", sessions=1,
                            session_ref="me")
        before = sj.read_bytes()
        assert self._run(journal_dir, _note(tmp_path), task="wf1") == 1
        err = capsys.readouterr().err
        assert "refusing to record a step" in err
        assert "tigerharness[all]==0.6.2" in err
        assert "journal abort wf1" in err
        assert sj.read_bytes() == before
        assert not paths.worklog("wf1").exists()

    def test_bad_verdict_is_an_argparse_error(self, journal_dir, tmp_path,
                                              capsys):
        self._claimed(journal_dir)
        with pytest.raises(SystemExit) as exc:
            self._run(journal_dir, _note(tmp_path), "--verdict", "APPROVE")
        assert exc.value.code == 2

    def test_lane_flag_is_gone(self, journal_dir, tmp_path, capsys):
        self._claimed(journal_dir)
        with pytest.raises(SystemExit) as exc:
            self._run(journal_dir, _note(tmp_path), "--any-lane")
        assert exc.value.code == 2

    def test_driver_is_accepted_and_ignored(self, journal_dir, tmp_path,
                                            capsys):
        """L-2: older AGENTS.md copies pass --driver to every journal
        command. The note's owner is still --persona (or the assignee),
        and the name is not even checked against the roster."""
        self._claimed(journal_dir)
        assert self._run(journal_dir, _note(tmp_path), "--driver",
                         "Nobody-on-the-roster", "--format", "json") == 0
        assert json.loads(capsys.readouterr().out)["persona"] == "Ayako"

    def test_worklog_write_failure_records_nothing(
        self, journal_dir, tmp_path, capsys, monkeypatch,
    ):
        paths = self._claimed(journal_dir)

        def _boom(*a, **k):
            raise OSError("disk full")

        monkeypatch.setattr(worklog, "write_entry", _boom)
        assert self._run(journal_dir, _note(tmp_path)) == 1
        assert "could not write the worklog entry" in capsys.readouterr().err
        assert not paths.progress_md("t1").exists()

    def test_progress_append_failure_only_warns(
        self, journal_dir, tmp_path, capsys,
    ):
        """The note is what memory needs; a progress.md that cannot be
        appended to warns instead of failing (a retry would write the
        note twice)."""
        paths = self._claimed(journal_dir)
        paths.progress_md("t1").mkdir()  # a directory cannot be opened
        assert self._run(journal_dir, _note(tmp_path)) == 0
        captured = capsys.readouterr()
        assert "progress.md line could not be appended" in captured.err
        assert "step-done: review by Ayako" in captured.out
        assert len(worklog.list_entries(paths, "t1")) == 1

    def test_a_task_with_recent_steps_is_not_stale(
        self, journal_dir, tmp_path, sandbox_proc,
    ):
        """M1: journal due measures a busy task's age from updated_at, so
        a task whose session keeps recording steps never trips the
        six-hour alert, however long ago it was claimed."""
        from tigerharness.journal import due as _due
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, sessions=1,
              persona="Ayako", session_ref="me",
              updated_at="2000-01-01T00:00:00Z",
              owner=sandbox_proc.other(pid=4242))
        _seed(paths, "p1")
        before = _due.check(paths, tmp_path)
        assert before.code == 255 and [t for t, _ in before.stale] == ["t1"]
        assert self._run(journal_dir, _note(tmp_path)) == 0
        after = _due.check(paths, tmp_path)
        assert after.code == 10 and after.stale == []
        assert after.busy == ["t1"]

    def test_updated_at_write_failure_only_warns(
        self, journal_dir, tmp_path, capsys, monkeypatch,
    ):
        """Like the progress line: the note is written, and a retry would
        write it twice."""
        from tigerharness.journal import cli as journal_cli

        def _boom(*a, **k):
            raise OSError("read-only")

        paths = self._claimed(journal_dir)
        before = paths.status_json("t1").read_bytes()
        monkeypatch.setattr(journal_cli, "_write_status_atomic", _boom)
        assert self._run(journal_dir, _note(tmp_path)) == 0
        captured = capsys.readouterr()
        assert "updated_at could not be refreshed: read-only" in captured.err
        assert "step-done: review by Ayako" in captured.out
        assert len(worklog.list_entries(paths, "t1")) == 1
        assert paths.status_json("t1").read_bytes() == before

    def test_two_steps_two_entries(self, journal_dir, tmp_path):
        paths = self._claimed(journal_dir)
        assert self._run(journal_dir, _note(tmp_path), step="draft") == 0
        assert self._run(journal_dir, _note(tmp_path), "--verdict", "fail",
                         step="check") == 0
        entries = worklog.list_entries(paths, "t1")
        assert [(e.seq, e.step, e.verdict) for e in entries] == [
            (1, "draft", None), (2, "check", "fail"),
        ]
        assert len(paths.progress_md("t1").read_text().splitlines()) == 2


# ---------------------------------------------------------------------------
# abort: close a task without finishing it
# ---------------------------------------------------------------------------

class TestAbort:
    def _abort(self, journal_dir, task_id, *extra):
        return main(["--journal-dir", str(journal_dir), "abort", task_id,
                     *extra])

    def test_aborts_an_active_task_with_reason(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="held",
              sessions=1)
        (paths.task_dir("t1") / "artifacts").mkdir()
        (paths.task_dir("t1") / "artifacts" / "x.txt").write_text("keep")
        assert self._abort(journal_dir, "t1", "--reason", " superseded ") == 0
        assert "Stopped for good (aborted): t1." in capsys.readouterr().out
        assert not paths.task_dir("t1").exists()
        done = paths.task_dir("t1", archived=True)
        assert (done / "artifacts" / "x.txt").read_text() == "keep"
        s = Status.from_json((done / "status.json").read_text())
        assert s.state is State.DONE
        assert s.session_ref is None
        assert s.next_action == (
            "Aborted by `tigerharness journal abort` (was state=in_progress, "
            "kind=task). Reason: superseded"
        )

    def test_refused_while_another_live_session_holds_it(
        self, journal_dir, capsys, sandbox_proc,
    ):
        """Closing it under a running session would leave that session
        working on a task that is gone."""
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="held",
              sessions=1, owner=sandbox_proc.other(pid=4242))
        before = paths.status_json("t1").read_bytes()
        assert self._abort(journal_dir, "t1") == 1
        err = capsys.readouterr().err
        assert "held by a session that is running, or cannot be checked " \
            "(pid 4242 (claude))" in err
        assert "tigerharness journal stop t1" in err
        assert "tigerharness journal release t1 --force" in err
        assert paths.status_json("t1").read_bytes() == before
        # release by a person, then abort: the way the refusal points.
        assert main(["--journal-dir", str(journal_dir), "release",
                     "t1", "--force"]) == 0
        assert self._abort(journal_dir, "t1") == 0

    @pytest.mark.parametrize("holder", ["me", "dead"])
    def test_allowed_for_its_own_holder_or_a_dead_one(
        self, journal_dir, sandbox_proc, holder,
    ):
        paths = JournalPaths(root=journal_dir)
        if holder == "me":
            owner = sandbox_proc.me()
        else:
            owner = sandbox_proc.other(pid=4242)
            sandbox_proc.kill(4242)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="held",
              sessions=1, owner=owner)
        assert self._abort(journal_dir, "t1") == 0
        s = Status.from_json(
            paths.status_json("t1", archived=True).read_text())
        assert s.state is State.DONE
        assert s.owner is None and s.session_ref is None

    def test_a_journal_that_cannot_be_locked_exits_1_cleanly(
        self, journal_dir, capsys,
    ):
        """L4: a lock file that cannot be created (read-only journal) is a
        one-line error and exit 1, never a traceback."""
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1")
        (journal_dir / ".locks").write_text("not a folder")
        assert self._abort(journal_dir, "t1") == 1
        assert "error: cannot lock task 't1': " in capsys.readouterr().err
        assert paths.status_json("t1").is_file()

    def test_aborts_a_parked_task_without_reason(self, journal_dir):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS)
        paths.status_json("t1").write_text(
            paths.status_json("t1").read_text().replace(
                '"in_progress"', '"needs_input"'))
        paths.park("t1")
        assert self._abort(journal_dir, "t1", "--reason", "  ") == 0
        assert not paths.needs_input_dir("t1").exists()
        s = Status.from_json(
            paths.status_json("t1", archived=True).read_text())
        assert s.state is State.DONE
        assert s.next_action.endswith("(was state=needs_input, kind=task).")

    def test_aborts_a_retired_workflow_with_its_legacy_files(
        self, journal_dir,
    ):
        paths = JournalPaths(root=journal_dir)
        _seed_workflow(paths, "wf1", state="in_progress", sessions=2,
                       session_ref="old")
        (paths.task_dir("wf1") / "compile").mkdir()
        (paths.task_dir("wf1") / "compile" / "graph.json").write_text("{}")
        assert self._abort(journal_dir, "wf1") == 0
        done = paths.task_dir("wf1", archived=True)
        assert (done / "compile" / "graph.json").read_text() == "{}"
        raw = (done / "status.json").read_text()
        assert "compile_phase" not in raw
        assert "kind=workflow" in Status.from_json(raw).next_action

    def test_already_done_is_refused(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.DONE)
        before = paths.status_json("t1").read_bytes()
        assert self._abort(journal_dir, "t1") == 1
        assert "already done" in capsys.readouterr().err
        assert paths.status_json("t1").read_bytes() == before

    def test_missing_task(self, journal_dir, capsys):
        JournalPaths(root=journal_dir).ensure()
        assert self._abort(journal_dir, "nope") == 1
        assert "no task with id 'nope'" in capsys.readouterr().err

    def test_unsafe_id(self, journal_dir, capsys):
        assert self._abort(journal_dir, "../escape") == 1
        assert "unsafe task id" in capsys.readouterr().err

    def test_malformed_status(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir).ensure()
        (paths.active / "bad").mkdir()
        (paths.active / "bad" / "status.json").write_text("{not json")
        assert self._abort(journal_dir, "bad") == 1
        assert "cannot read" in capsys.readouterr().err
        assert (paths.active / "bad").is_dir()

    def test_done_collision_refused_before_any_write(self, journal_dir,
                                                     capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        paths.task_dir("t1", archived=True).mkdir(parents=True)
        before = paths.status_json("t1").read_bytes()
        assert self._abort(journal_dir, "t1") == 1
        assert "refusing to overwrite history" in capsys.readouterr().err
        assert paths.status_json("t1").read_bytes() == before

    def test_archive_failure_reported(self, journal_dir, capsys,
                                      monkeypatch):
        from tigerharness.journal.paths import JournalPathError

        def _boom(self, task_id):
            raise JournalPathError("raced")

        monkeypatch.setattr(JournalPaths, "archive", _boom)
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        assert self._abort(journal_dir, "t1") == 1
        assert "archive failed: raced" in capsys.readouterr().err
        # Left done in active/: the next sweep archives it.
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.DONE


class TestClaimBillingGuard:
    """ADR 0014 retired the Slack rail: any session may claim. One guard
    replaces it. Inside the drive timer's unit (``TIGERHARNESS_DRIVE_UNIT``
    set) ``claim`` refuses with exit 2, before touching the task, when a
    session here would bill the API, and leaves ``journal/.billing-refused``
    for ``journal due`` (J-2).

    Every test runs in its own empty cwd: the guard checks the cwd's
    ``.claude`` settings, which is where the drive's session starts."""

    UNIT = "TIGERHARNESS_DRIVE_UNIT"

    @pytest.fixture(autouse=True)
    def _cwd(self, tmp_path, monkeypatch):
        cwd = tmp_path / "cwd"
        cwd.mkdir()
        monkeypatch.chdir(cwd)
        return cwd

    def _claim(self, journal_dir, *extra):
        return main(["--journal-dir", str(journal_dir), "claim", "t1",
                     *extra])

    def test_a_session_the_retired_bridge_spawned_may_claim(
        self, journal_dir, monkeypatch,
    ):
        monkeypatch.setenv("TIGERHARNESS_SLACK_THREAD_TS", "555.42")
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        assert self._claim(journal_dir, "--driver", "Anzai") == 0
        assert not (journal_dir / ".drive-sessions.json").exists()

    def test_allow_api_drive_flag_is_gone(self, journal_dir):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        with pytest.raises(SystemExit) as exc:
            self._claim(journal_dir, "--allow-api-drive")
        assert exc.value.code == 2

    def test_drive_unit_with_env_key_refuses_and_changes_nothing(
        self, journal_dir, monkeypatch, capsys, caplog,
    ):
        monkeypatch.setenv(self.UNIT, "claude-drive-t.service")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret-value")
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        before = paths.status_json("t1").read_bytes()
        with caplog.at_level(logging.WARNING, logger="tigerharness.journal.cli"):
            assert self._claim(journal_dir, "--driver", "Anzai") == 2
        err = capsys.readouterr().err
        assert "claim refused" in err
        assert "claude-drive-t.service" in err
        assert "environment: ANTHROPIC_API_KEY" in err
        assert "sk-secret-value" not in err + caplog.text
        assert "would bill the API" in caplog.text
        assert paths.status_json("t1").read_bytes() == before

    def test_a_refused_claim_leaves_the_marker_due_reads(
        self, journal_dir, monkeypatch, capsys,
    ):
        """J-2: the refused session ends cleanly, so the timer would say
        nothing. The marker turns the next gate into a 255 while work
        waits; deleting it clears that."""
        from tigerharness.journal import due

        monkeypatch.setenv(self.UNIT, "claude-drive-t.service")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret-value")
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        assert self._claim(journal_dir) == 2
        assert "journal/.billing-refused" in capsys.readouterr().err
        marker = journal_dir / due.REFUSAL_MARKER
        data = json.loads(marker.read_text())
        assert data["unit"] == "claude-drive-t.service"
        assert data["reasons"] == ["environment: ANTHROPIC_API_KEY"]
        assert "sk-secret-value" not in marker.read_text()
        monkeypatch.delenv("ANTHROPIC_API_KEY")
        monkeypatch.delenv(self.UNIT)
        assert main(["--journal-dir", str(journal_dir), "due"]) == 255
        err = capsys.readouterr().err
        assert "refused its claim 0h00m ago" in err
        assert "(environment: ANTHROPIC_API_KEY)" in err
        assert main(["--journal-dir", str(journal_dir), "due", "--format",
                     "json"]) == 255
        assert json.loads(capsys.readouterr().out)["billing_refused"] is True
        marker.unlink()
        assert main(["--journal-dir", str(journal_dir), "due"]) == 0

    def test_a_marker_that_cannot_be_written_still_refuses(
        self, journal_dir, monkeypatch, capsys, caplog,
    ):
        from tigerharness.journal import due

        monkeypatch.setenv(self.UNIT, "claude-drive-t.service")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        (journal_dir / due.REFUSAL_MARKER).mkdir()  # in the way
        with caplog.at_level(logging.WARNING, logger="tigerharness.journal.due"):
            assert self._claim(journal_dir) == 2
        assert "could not write" in caplog.text
        assert "claim refused" in capsys.readouterr().err

    def test_a_refusal_creates_no_journal(self, tmp_path, monkeypatch,
                                          capsys):
        monkeypatch.setenv(self.UNIT, "claude-drive-t.service")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
        missing = tmp_path / "no-journal"
        assert main(["--journal-dir", str(missing), "claim", "t1"]) == 2
        assert "claim refused" in capsys.readouterr().err
        assert not missing.exists()

    def test_drive_unit_with_settings_env_key_refuses(
        self, journal_dir, monkeypatch, capsys, _cwd,
    ):
        """The case ``journal due`` cannot see: a settings file's ``env``
        block reaches the session, not systemd's ExecCondition."""
        (_cwd / ".claude").mkdir()
        (_cwd / ".claude" / "settings.local.json").write_text(
            json.dumps({"env": {"ANTHROPIC_API_KEY": "sk-x"}}),
            encoding="utf-8",
        )
        monkeypatch.setenv(self.UNIT, "claude-drive-t.service")
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        assert self._claim(journal_dir) == 2
        assert "env.ANTHROPIC_API_KEY" in capsys.readouterr().err
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.PENDING and s.session_ref is None

    def test_drive_unit_on_the_subscription_claims(
        self, journal_dir, monkeypatch,
    ):
        monkeypatch.setenv(self.UNIT, "claude-drive-t.service")
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        assert self._claim(journal_dir) == 0
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.IN_PROGRESS

    def test_api_key_outside_the_drive_unit_is_not_checked(
        self, journal_dir, monkeypatch,
    ):
        """A person started this session and chose how it bills."""
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-x")
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        assert self._claim(journal_dir) == 0

    def test_empty_drive_unit_is_treated_as_unset(
        self, journal_dir, monkeypatch,
    ):
        monkeypatch.setenv(self.UNIT, "")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-x")
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        assert self._claim(journal_dir) == 0


# ---------------------------------------------------------------------------
# --driver after the drive lanes were removed (ADR 0014): it still names the
# persona whose memory a claim/release attributes, and is only recorded by
# sweep. No verb gates work on the owner persona's vendor.
# ---------------------------------------------------------------------------

_MIXED_ROSTER = """\
default_persona: Ayako
default_vendor: claude
personas:
  - name: Ayako
  - name: Akagi
  - name: Rukawa
    vendor: chatgpt
    model: gpt-6-astra
"""


class TestDriverWithoutLanes:
    @pytest.fixture
    def team(self, tmp_path):
        (tmp_path / "configs").mkdir()
        (tmp_path / "configs" / "personas.yaml").write_text(_MIXED_ROSTER)
        return tmp_path

    def _task(self, journal_dir, task_id, persona):
        paths = JournalPaths(root=journal_dir)
        paths.ensure()
        st = Status.new(id=task_id, title=f"T {task_id}", persona=persona)
        (paths.active / task_id).mkdir(parents=True, exist_ok=True)
        paths.status_json(task_id).write_text(st.to_json())
        return paths

    def test_sweep_records_the_driver_and_nothing_else(
        self, team, journal_dir, capsys,
    ):
        self._task(journal_dir, "t-ayako", "Ayako")
        self._task(journal_dir, "t-rukawa", "Rukawa")
        rc = main(["--journal-dir", str(journal_dir), "sweep",
                   "--driver", "Ayako", "--format", "json"])
        assert rc == 0
        with_driver = json.loads(capsys.readouterr().out)
        assert with_driver.pop("driver") == "Ayako"
        assert with_driver["actionable"] == ["t-ayako", "t-rukawa"]
        rc = main(["--journal-dir", str(journal_dir), "sweep", "--format", "json"])
        assert rc == 0
        assert json.loads(capsys.readouterr().out) == with_driver
        rc = main(["--journal-dir", str(journal_dir), "sweep", "--driver", "Ayako"])
        out = capsys.readouterr().out
        assert "t-rukawa  [pending]  T t-rukawa\n" in out
        assert "lane" not in out.lower() and "[mine]" not in out

    def test_sweep_ignores_a_malformed_vendor(self, team, journal_dir):
        (team / "configs" / "personas.yaml").write_text(
            "personas:\n  - name: Ayako\n    vendor: gemini\n")
        self._task(journal_dir, "t1", "Ayako")
        assert main(["--journal-dir", str(journal_dir), "sweep",
                     "--driver", "Ayako"]) == 0

    def test_claim_takes_work_owned_on_another_vendor(
        self, team, journal_dir, capsys,
    ):
        paths = self._task(journal_dir, "t-rukawa", "Rukawa")
        rc = main(["--journal-dir", str(journal_dir), "claim", "t-rukawa",
                   "--driver", "Ayako", "--format", "json"])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert "lane" not in data
        st = Status.from_json(paths.status_json("t-rukawa").read_text())
        assert st.state is State.IN_PROGRESS and st.sessions == 1
        # The driver's memory trace still lands under --driver.
        entries = list(paths.worklog("t-rukawa").glob("*-ayako-drive.md"))
        assert len(entries) == 1

    def test_claim_ignores_a_malformed_vendor(self, team, journal_dir):
        (team / "configs" / "personas.yaml").write_text(
            "personas:\n  - name: Ayako\n    vendor: gemini\n")
        self._task(journal_dir, "t1", "Ayako")
        assert main(["--journal-dir", str(journal_dir), "claim", "t1",
                     "--driver", "Ayako"]) == 0

    def test_any_lane_is_gone(self, journal_dir, capsys):
        with pytest.raises(SystemExit) as exc:
            main(["--journal-dir", str(journal_dir), "claim", "t1",
                  "--any-lane"])
        assert exc.value.code == 2
        assert "unrecognized arguments: --any-lane" in capsys.readouterr().err


@pytest.mark.parametrize("verb", ["defer", "materialize", "schedule"])
def test_removed_scheduling_verbs_are_rejected(journal_dir, capsys, verb):
    """The deferred inbox and recurring schedules are gone (ADR 0014)."""
    with pytest.raises(SystemExit) as exc:
        main(["--journal-dir", str(journal_dir), verb])
    assert exc.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# due (the drive timer's ExecCondition gate, ADR 0014)
# ---------------------------------------------------------------------------

class TestDue:
    """``journal due``: 0 work, 10 none, 255 unreadable or would bill the API.

    Every test runs in its own empty cwd: ``due`` checks the cwd's
    ``.claude`` settings, which is where the drive's session starts."""

    @pytest.fixture(autouse=True)
    def _cwd(self, tmp_path, monkeypatch):
        cwd = tmp_path / "cwd"
        cwd.mkdir()
        monkeypatch.chdir(cwd)
        return cwd

    def _due(self, journal_dir, *extra):
        return main(["--journal-dir", str(journal_dir), "due", *extra])

    @pytest.fixture(autouse=True)
    def _proc(self, sandbox_proc):
        self.proc = sandbox_proc

    def _busy(self, paths, task_id="ip", *, updated_at=None):
        """Attached; the claiming process (another session) runs. Written
        just now unless *updated_at* says otherwise."""
        _seed(paths, task_id, state=State.IN_PROGRESS, session_ref="held",
              updated_at=updated_at or _utcnow_iso(),
              owner=self.proc.other(pid=4242))

    def _crashed(self, paths, task_id="cr"):
        """Attached; the claiming process is gone."""
        owner = self.proc.other(pid=4343)
        self.proc.kill(4343)
        _seed(paths, task_id, state=State.IN_PROGRESS, session_ref="gone",
              updated_at="2999-01-01T00:00:00Z", owner=owner)

    def test_exit_codes_match_the_gate(self):
        from tigerharness.journal import due
        assert (due.DUE_YES, due.DUE_NO, due.DUE_REFUSED) == (0, 10, 255)

    def test_missing_journal_is_nothing_due_and_creates_nothing(
        self, journal_dir, capsys,
    ):
        assert self._due(journal_dir) == 10
        assert "nothing due" in capsys.readouterr().out
        assert not journal_dir.exists()

    def test_pending_task_is_due(self, journal_dir, capsys):
        _seed(JournalPaths(root=journal_dir), "p1")
        assert self._due(journal_dir) == 0
        assert capsys.readouterr().out.strip() == "due: p1"

    def test_done_task_is_left_in_place_and_not_due(self, journal_dir):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "d1", state=State.DONE)
        assert self._due(journal_dir) == 10
        assert (paths.active / "d1").is_dir()
        assert not (paths.done / "d1").exists()

    def test_pending_waits_behind_a_busy_task(self, journal_dir, capsys):
        """drive-journal step 2b: a busy task holds back new work, so a
        drive would stop without claiming. Blocked never counts."""
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "b1", state=State.BLOCKED)
        self._busy(paths)
        _seed(paths, "p1")
        assert self._due(journal_dir) == 10
        assert capsys.readouterr().out.startswith(
            "nothing due: 1 busy, and the team works on 1 at once, so 1 "
            "pending must wait. Journal: 1 pending, ")

    def test_nothing_due_says_what_holds_pending_work_back(
        self, journal_dir, capsys,
    ):
        from tigerharness.journal import board
        paths = JournalPaths(root=journal_dir)
        for n in range(3):  # one more than the setting: a person's session
            self._busy(paths, f"b{n}")
        for n in range(5):
            _seed(paths, f"p{n}")
        board.write_parallel(paths, 2)
        assert self._due(journal_dir) == 10
        assert capsys.readouterr().out.startswith(
            "nothing due: 3 busy, and the team works on 2 at once, so 5 "
            "pending must wait. Journal: 5 pending, ")

    def test_nothing_due_names_no_busy_task_that_holds_nothing_back(
        self, journal_dir, capsys,
    ):
        self._busy(JournalPaths(root=journal_dir))
        assert self._due(journal_dir) == 10
        assert capsys.readouterr().out.startswith(
            "nothing due. Journal: 0 pending, 0 resumable, 1 busy, ")

    @pytest.mark.parametrize("resumable", ["idle", "crashed"])
    def test_a_resumable_task_is_due_beside_a_busy_one(
        self, journal_dir, capsys, resumable,
    ):
        """drive-journal step 2a comes before 2b: an idle or crashed task
        is resumed even while another is busy, so a drive would claim."""
        paths = JournalPaths(root=journal_dir)
        self._busy(paths)
        _seed(paths, "p1")
        if resumable == "idle":
            _seed(paths, "r1", state=State.IN_PROGRESS, session_ref=None)
        else:
            self._crashed(paths, "r1")
        assert self._due(journal_dir, "--format", "json") == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["actionable"] == ["r1"] and payload["busy"] == ["ip"]

    def test_the_owners_vendor_does_not_matter(self, journal_dir, _cwd):
        """No drive lanes (ADR 0014): a drive claims any actionable task,
        whatever vendor its persona runs on, so ``due`` filters on none."""
        (_cwd / "configs").mkdir()
        (_cwd / "configs" / "personas.yaml").write_text(_MIXED_ROSTER)
        _seed(JournalPaths(root=journal_dir), "p1", persona="Rukawa")
        assert self._due(journal_dir) == 0

    def test_leftover_inbox_and_schedules_are_not_work(
        self, journal_dir, capsys,
    ):
        """The deferred inbox and recurring schedules are gone (ADR 0014)
        and no drive reads them, so their leftover folders must not wake
        one."""
        JournalPaths(root=journal_dir).ensure()
        (journal_dir / "deferred" / "20261208-ask").mkdir(parents=True)
        (journal_dir / "deferred" / "20261208-ask" / "payload.md").write_text("x")
        (journal_dir / "schedule").mkdir()
        (journal_dir / "schedule" / "daily.json").write_text(
            '{"id": "daily", "next_due": "2000-01-01T00:00:00Z"}')
        assert self._due(journal_dir) == 10
        assert "nothing due" in capsys.readouterr().out

    def test_due_writes_nothing_anywhere(self, tmp_path, journal_dir, _cwd,
                                         monkeypatch, capsys):
        """A whole-tree snapshot (names, sizes, mtimes) before and after:
        every kind of entry, both formats, and a billing refusal."""
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "p1")
        _seed(paths, "d1", state=State.DONE)
        _seed(paths, "b1", state=State.BLOCKED)
        _seed(paths, "i1", state=State.IN_PROGRESS, session_ref=None)
        self._busy(paths)
        self._crashed(paths)
        (paths.active / "bad").mkdir()
        (paths.active / "bad" / "status.json").write_text("{not")
        (journal_dir / "deferred" / "20261208-ask").mkdir(parents=True)
        (journal_dir / "deferred" / "20261208-ask" / "payload.md").write_text("x")
        (_cwd / ".claude").mkdir()
        (_cwd / ".claude" / "settings.json").write_text("{}")
        self._busy(paths, "old", updated_at="2000-01-01T00:00:00Z")

        def snapshot():
            return {
                str(f.relative_to(tmp_path)): (f.is_dir(), f.stat().st_size,
                                               f.stat().st_mtime_ns)
                for f in sorted(tmp_path.rglob("*"))
            }

        before = snapshot()
        assert self._due(journal_dir) == 255  # the malformed entry
        assert self._due(journal_dir, "--format", "json") == 255
        monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
        assert self._due(journal_dir) == 255
        assert snapshot() == before

    def test_work_with_an_api_key_is_refused(self, journal_dir, monkeypatch,
                                             capsys):
        _seed(JournalPaths(root=journal_dir), "p1")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret-value")
        assert self._due(journal_dir) == 255
        out, err = capsys.readouterr()
        assert "would bill the API" in err
        assert "environment: ANTHROPIC_API_KEY" in err
        assert "sk-secret-value" not in out + err

    def test_settings_in_the_cwd_count(self, journal_dir, _cwd, capsys):
        _seed(JournalPaths(root=journal_dir), "p1")
        (_cwd / ".claude").mkdir()
        (_cwd / ".claude" / "settings.json").write_text(
            '{"env": {"ANTHROPIC_AUTH_TOKEN": "t"}}')
        assert self._due(journal_dir) == 255
        assert "env.ANTHROPIC_AUTH_TOKEN" in capsys.readouterr().err

    def test_unparseable_settings_say_the_check_could_not_be_done(
        self, journal_dir, _cwd, capsys,
    ):
        _seed(JournalPaths(root=journal_dir), "p1")
        (_cwd / ".claude").mkdir()
        (_cwd / ".claude" / "settings.local.json").write_text("{half")
        assert self._due(journal_dir) == 255
        err = capsys.readouterr().err
        assert "billing check could not be done" in err
        assert "would bill the API" not in err

    def test_no_work_ignores_billing(self, journal_dir, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
        assert self._due(journal_dir) == 10

    def test_journal_that_is_a_file_is_unreadable(self, tmp_path, capsys):
        root = tmp_path / "journal"
        root.write_text("not a folder")
        assert self._due(root) == 255
        assert "cannot read the journal" in capsys.readouterr().err

    def test_any_error_exits_255_not_a_skip(self, journal_dir, monkeypatch,
                                            capsys):
        from tigerharness.journal import due

        def _boom(*a, **k):
            raise RuntimeError("sweep blew up")

        _seed(JournalPaths(root=journal_dir), "p1")
        monkeypatch.setattr(due, "sweep", _boom)
        assert self._due(journal_dir) == 255
        assert "RuntimeError: sweep blew up" in capsys.readouterr().err

    @pytest.mark.parametrize("work", [True, False])
    @pytest.mark.parametrize("content, why", [
        ("{not", "not valid JSON"),
        ('{"id": "bad"}', "missing required keys"),
        (b"\xff\xfe", "not UTF-8"),
    ])
    def test_an_invalid_task_entry_refuses(self, journal_dir, capsys, work,
                                           content, why):
        """C-7 / L-5: a task that cannot be read is a 255 whether or not
        other work waits -- a journal holding nothing else included --
        never a quiet 10 and never a drive past it."""
        paths = JournalPaths(root=journal_dir)
        if work:
            _seed(paths, "p1")
        paths.ensure()
        (paths.active / "bad").mkdir()
        sj = paths.active / "bad" / "status.json"
        if isinstance(content, bytes):
            sj.write_bytes(content)
        else:
            sj.write_text(content)
        assert self._due(journal_dir) == 255
        err = capsys.readouterr().err
        assert "task bad cannot be read or is invalid" in err
        assert why in err
        assert "no drive starts until then" in err

    def test_an_id_that_is_not_its_folders_refuses(self, journal_dir,
                                                   capsys):
        """C-8: a copied status.json naming another task is invalid."""
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "p1")
        (paths.active / "copy").mkdir()
        (paths.active / "copy" / "status.json").write_text(
            paths.status_json("p1").read_text())
        assert self._due(journal_dir, "--format", "json") == 255
        payload = json.loads(capsys.readouterr().out)
        assert payload["malformed"] == ["copy"]
        assert "says id 'p1', but its folder is 'copy'" in \
            payload["problems"][0]

    def test_an_unreadable_parked_task_refuses_too(self, journal_dir,
                                                   capsys):
        paths = JournalPaths(root=journal_dir)
        paths.ensure()
        (paths.needs_input / "q1").mkdir()
        (paths.needs_input / "q1" / "status.json").write_text("{not")
        assert self._due(journal_dir) == 255
        assert "task q1 cannot be read" in capsys.readouterr().err

    def test_a_stale_busy_task_holding_back_pending_work_refuses(
        self, journal_dir, capsys,
    ):
        """J-1: a claim abandoned by a long-lived process (still alive)
        stalls the queue. After six hours unwritten it is reported --
        never taken over."""
        paths = JournalPaths(root=journal_dir)
        self._busy(paths, updated_at="2000-01-01T00:00:00Z")
        _seed(paths, "p1")
        before = paths.status_json("ip").read_bytes()
        assert self._due(journal_dir) == 255
        err = capsys.readouterr().err
        assert "task ip is busy and has not been written for" in err
        assert "tigerharness journal release ip" in err
        assert paths.status_json("ip").read_bytes() == before
        assert self._due(journal_dir, "--format", "json") == 255
        assert json.loads(capsys.readouterr().out)["stale"] == ["ip"]

    @pytest.mark.parametrize("case", ["fresh", "no-pending", "resumable"])
    def test_a_stale_busy_task_alone_is_not_reported(self, journal_dir,
                                                     case):
        """Fresh, holding nothing back, or with other work to run: no
        alert."""
        paths = JournalPaths(root=journal_dir)
        self._busy(paths, updated_at=(
            None if case == "fresh" else "2000-01-01T00:00:00Z"))
        if case != "no-pending":
            _seed(paths, "p1")
        if case == "resumable":
            _seed(paths, "r1", state=State.IN_PROGRESS)
        assert self._due(journal_dir) == (0 if case == "resumable" else 10)

    def test_stale_threshold_and_unparseable_age(self, journal_dir):
        from tigerharness.journal import due as _due
        paths = JournalPaths(root=journal_dir)
        self._busy(paths, updated_at="2026-06-02T08:00:00Z")
        _seed(paths, "p1")
        at = 1780387200.0  # 2026-06-02T08:00:00Z
        assert _due.check(paths, Path.cwd(),
                          now=at + 6 * 3600).code == 10
        late = _due.check(paths, Path.cwd(), now=at + 6 * 3600 + 1)
        assert late.code == 255 and late.stale == [("ip", "6h00m")]
        self._busy(paths, updated_at="yesterday-ish")
        odd = _due.check(paths, Path.cwd(), now=at)
        assert odd.stale == [("ip", "unknown age")]

    def _marker(self, paths, *, age_s=0.0, content=None):
        from tigerharness.billing import BillingCheck
        from tigerharness.journal import due as _due
        paths.ensure()
        _due.record_refusal(paths, BillingCheck(("environment: X_KEY",)),
                            "claude-drive-t.service")
        marker = paths.root / _due.REFUSAL_MARKER
        if content is not None:
            marker.write_bytes(content)
        stamp = time.time() - age_s
        os.utime(marker, (stamp, stamp))
        return marker

    def test_a_recent_billing_refusal_refuses_while_work_waits(
        self, journal_dir, capsys,
    ):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "p1")
        self._marker(paths, age_s=90 * 60)
        assert self._due(journal_dir) == 255
        err = capsys.readouterr().err
        assert "refused its claim 1h30m ago" in err
        assert "(environment: X_KEY)" in err

    def test_a_billing_refusal_a_day_old_is_ignored(self, journal_dir):
        from tigerharness.journal import due as _due
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "p1")
        self._marker(paths, age_s=_due.REFUSAL_TTL_S + 1)
        assert self._due(journal_dir) == 0

    def test_a_billing_refusal_without_work_is_ignored(self, journal_dir):
        self._marker(JournalPaths(root=journal_dir))
        assert self._due(journal_dir) == 10

    @pytest.mark.parametrize("content", [b"{half", b'{"unit": "u"}',
                                         b'{"reasons": 3}', b"\xff"])
    def test_a_billing_refusal_that_cannot_be_read_still_counts(
        self, journal_dir, capsys, content,
    ):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "p1")
        marker = self._marker(paths, content=content)
        assert self._due(journal_dir) == 255
        assert f"({marker} cannot be read)" in capsys.readouterr().err

    def test_a_task_at_its_claim_cap_is_not_due(self, journal_dir, capsys):
        """L-4: the next claim would only block it."""
        _seed(JournalPaths(root=journal_dir), "c1", state=State.IN_PROGRESS,
              sessions=3, max_sessions=3)
        assert self._due(journal_dir) == 10
        assert "1 at the claim cap" in capsys.readouterr().out

    @pytest.mark.parametrize("key, expected", [(None, 0), ("k", 255)])
    def test_json(self, journal_dir, monkeypatch, capsys, key, expected):
        _seed(JournalPaths(root=journal_dir), "p1")
        if key:
            monkeypatch.setenv("ANTHROPIC_API_KEY", key)
        assert self._due(journal_dir, "--format", "json") == expected
        payload = json.loads(capsys.readouterr().out)
        assert payload["exit"] == expected
        assert payload["due"] is (expected == 0)
        assert payload["actionable"] == ["p1"]
        assert payload["api_billing"] == (
            ["environment: ANTHROPIC_API_KEY"] if key else [])
        assert payload["other_login"] == []
        assert payload["billing_unchecked"] == [] and payload["error"] is None

    def test_json_names_another_login_apart(self, journal_dir, monkeypatch,
                                            capsys):
        """A login auth status shows that is not the subscription's is
        listed as such, not as API billing."""
        import subprocess

        from tigerharness import billing

        answer = ('{"loggedIn": true, "authMethod": "third_party", '
                  '"apiProvider": "bedrock"}')
        monkeypatch.setattr(
            billing, "_run_auth_status",
            lambda argv, cwd, timeout: subprocess.CompletedProcess(
                argv, 0, answer, ""))
        _seed(JournalPaths(root=journal_dir), "p1")
        assert self._due(journal_dir, "--format", "json") == 255
        payload = json.loads(capsys.readouterr().out)
        assert payload["api_billing"] == [] and payload["billing_unchecked"] == []
        assert payload["other_login"] == [
            "claude auth status: authMethod 'third_party', apiProvider "
            "'bedrock' (not the claude.ai subscription login)"]
        assert "not the claude.ai subscription login" in payload["problems"][0]

    def test_json_when_idle(self, journal_dir, capsys):
        assert self._due(journal_dir, "--format", "json") == 10
        payload = json.loads(capsys.readouterr().out)
        assert payload["due"] is False and payload["actionable"] == []

    def test_json_when_unreadable(self, tmp_path, capsys):
        root = tmp_path / "journal"
        root.write_text("not a folder")
        assert self._due(root, "--format", "json") == 255
        payload = json.loads(capsys.readouterr().out)
        assert payload["error"].startswith("NotADirectoryError")

    def test_help_documents_the_exit_codes(self, capsys):
        with pytest.raises(SystemExit):
            main(["due", "--help"])
        out = " ".join(capsys.readouterr().out.split())
        assert ("0 work is due; 10 nothing is due, or work is due but every "
                "drive slot on this computer is in use") in out
        assert "; 255 the journal cannot be read" in out


# ---------------------------------------------------------------------------
# --driver resolves through the roster (L-1, L-8)
# ---------------------------------------------------------------------------

class TestDriverResolvesThroughTheRoster:
    """``--driver`` names whose memory the driver trace lands in, so it
    resolves the way step-done's ``--persona`` does."""

    @pytest.fixture
    def team(self, tmp_path):
        team = tmp_path / "team"
        (team / "configs").mkdir(parents=True)
        (team / "configs" / "personas.yaml").write_text(_STEP_ROSTER)
        return team

    def _pending(self, team, task_id="t1"):
        paths = JournalPaths(root=team / "journal")
        _seed(paths, task_id, persona="Ayako")
        return paths

    def test_claim_alias_is_canonicalized(self, team, capsys):
        paths = self._pending(team)
        assert main(["--journal-dir", str(paths.root), "claim", "t1",
                     "--driver", " gori "]) == 0
        [e] = worklog.list_entries(paths, "t1")
        assert e.persona == "Akagi" and e.role == "driver"

    def test_new_persona_goes_through_the_roster(self, team, capsys):
        """A drive adopts the persona by its agent file, so an alias is
        resolved and an unknown name is refused when the task is queued."""
        paths = JournalPaths(root=team / "journal")
        brief = team / "brief.md"
        brief.write_text("# Do it\n\nNow.\n")
        argv = ["--journal-dir", str(paths.root), "new", "--prd", str(brief)]
        assert main([*argv, "--persona", "gori"]) == 0
        [task_id] = paths.list_active_ids()
        assert Status.from_json(
            paths.status_json(task_id).read_text()).persona == "Akagi"
        capsys.readouterr()
        assert main([*argv, "--persona", "Typo"]) == 2
        assert "--persona 'Typo' is not on the roster" in capsys.readouterr().err
        assert paths.list_active_ids() == [task_id]

    def test_sweep_names_the_parked_tasks(self, team, capsys):
        paths = JournalPaths(root=team / "journal")
        _seed(paths, "t1", state=State.NEEDS_INPUT)
        paths.park("t1")
        argv = ["--journal-dir", str(paths.root), "sweep"]
        assert main(argv) == 0
        out = capsys.readouterr().out
        assert "waiting for the Operator's answer):\n  - t1  Task t1" in out
        assert main([*argv, "--format", "json"]) == 0
        assert json.loads(capsys.readouterr().out)["needs_input"] == ["t1"]

    def test_sweep_echoes_the_canonical_name(self, team, capsys):
        paths = self._pending(team)
        assert main(["--journal-dir", str(paths.root), "sweep",
                     "--driver", "GORI", "--format", "json"]) == 0
        assert json.loads(capsys.readouterr().out)["driver"] == "Akagi"

    @pytest.mark.parametrize("verb", ["claim", "release", "sweep"])
    def test_unknown_driver_is_refused_and_changes_nothing(self, team,
                                                           capsys, verb):
        paths = self._pending(team)
        before = paths.status_json("t1").read_bytes()
        argv = ["--journal-dir", str(paths.root), verb]
        argv += [] if verb == "sweep" else ["t1"]
        assert main([*argv, "--driver", "Mitsui"]) == 2
        err = capsys.readouterr().err
        assert "--driver 'Mitsui' is not on the roster" in err
        assert paths.status_json("t1").read_bytes() == before
        assert not (paths.root / ".locks").exists()

    def test_blank_driver_is_refused(self, team, capsys):
        paths = self._pending(team)
        assert main(["--journal-dir", str(paths.root), "claim", "t1",
                     "--driver", "  "]) == 2
        assert "--driver cannot be blank" in capsys.readouterr().err

    def test_release_records_the_canonical_asker(self, team, tmp_path):
        paths = self._pending(team)
        assert main(["--journal-dir", str(paths.root), "claim", "t1"]) == 0
        assert main(["--journal-dir", str(paths.root), "release", "t1",
                     "--driver", "gori", "--state", "needs_input",
                     "--question", _note(tmp_path, "Which one?\n")]) == 0
        questions = (paths.needs_input / "t1" / "questions.md").read_text()
        assert "asked by Akagi" in questions

    @pytest.mark.parametrize("roster", [
        "personas: [unclosed\n",      # malformed YAML
        "personas: []\n",             # lists nobody
    ])
    def test_unreadable_roster_takes_the_name_as_given(self, team, capsys,
                                                       roster):
        """L-8: refusing every name would stop every drive over a roster
        problem the drive cannot fix."""
        (team / "configs" / "personas.yaml").write_text(roster)
        paths = self._pending(team)
        assert main(["--journal-dir", str(paths.root), "claim", "t1",
                     "--driver", "Mitsui"]) == 0
        assert "taking --driver 'Mitsui' as given" in \
            capsys.readouterr().err
        [e] = worklog.list_entries(paths, "t1")
        assert e.persona == "Mitsui"

    def test_unreadable_roster_and_step_done_persona(self, team, tmp_path,
                                                     capsys):
        (team / "configs" / "personas.yaml").write_text("personas: []\n")
        paths = JournalPaths(root=team / "journal")
        _seed(paths, "t1", state=State.IN_PROGRESS, sessions=1,
              session_ref="me")
        assert main(["--journal-dir", str(paths.root), "step-done",
                     "--task", "t1", "--step", "review", "--output",
                     _note(tmp_path), "--persona", "Kogure"]) == 0
        assert "taking --persona 'Kogure' as given" in \
            capsys.readouterr().err
        [e] = worklog.list_entries(paths, "t1")
        assert e.persona == "Kogure"


# ---------------------------------------------------------------------------
# status.json must name its own folder (C-8); every changer locks (C-1)
# ---------------------------------------------------------------------------

class TestInvalidTaskEntriesAreRefused:
    def _copy(self, journal_dir, tray="active", **over):
        """A status.json copied from task p1 into folder 'copy'."""
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "p1", **over)
        folder = getattr(paths, tray) / "copy"
        folder.mkdir(parents=True)
        (folder / "status.json").write_text(
            paths.status_json("p1").read_text())
        return paths, folder / "status.json"

    @pytest.mark.parametrize("argv", [
        ["claim", "copy"],
        ["release", "copy"],
        ["status", "copy"],
        ["step-done", "--task", "copy", "--step", "s", "--output", "x"],
        ["abort", "copy"],
    ])
    def test_a_mismatched_id_is_refused(self, journal_dir, capsys, argv):
        paths, sj = self._copy(journal_dir, state=State.IN_PROGRESS,
                               session_ref=None, sessions=1)
        before = sj.read_bytes()
        assert main(["--journal-dir", str(journal_dir), *argv]) == 1
        err = capsys.readouterr().err
        assert "says id 'p1', but its folder is 'copy'" in err
        assert sj.read_bytes() == before
        assert paths.status_json("p1").read_bytes() != b""

    def test_answer_refuses_a_mismatched_parked_task(self, journal_dir,
                                                     capsys):
        _, sj = self._copy(journal_dir, tray="needs_input",
                           state=State.NEEDS_INPUT)
        before = sj.read_bytes()
        assert main(["--journal-dir", str(journal_dir), "answer",
                     "copy", "--say", "go on"]) == 1
        assert "says id 'p1'" in capsys.readouterr().err
        assert sj.read_bytes() == before

    def test_list_counts_it_as_malformed(self, journal_dir, capsys):
        self._copy(journal_dir)
        assert main(["--journal-dir", str(journal_dir), "list", "--format",
                     "json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["malformed"] == ["copy"]

    def test_unparseable_status_names_the_error(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        paths.ensure()
        (paths.active / "bad").mkdir()
        (paths.active / "bad" / "status.json").write_text("{not")
        assert main(["--journal-dir", str(journal_dir), "claim", "bad"]) == 1
        err = capsys.readouterr().err
        assert "task 'bad' cannot be read or is invalid" in err
        assert "not valid JSON" in err

    def test_status_of_an_unsafe_id(self, journal_dir, capsys):
        assert main(["--journal-dir", str(journal_dir), "status",
                     "../x"]) == 1
        assert "unsafe task id" in capsys.readouterr().err

    @pytest.mark.parametrize("verb", ["claim", "release"])
    def test_missing_task_in_an_existing_journal(self, journal_dir, capsys,
                                                 verb):
        JournalPaths(root=journal_dir).ensure()
        assert main(["--journal-dir", str(journal_dir), verb, "nope"]) == 1
        assert capsys.readouterr().err == (
            f"error: no task with id 'nope' in {journal_dir}\n")

    @pytest.mark.parametrize("argv", [
        ["claim", "t1"], ["release", "t1"], ["answer", "t1", "--say", "go on"],
        ["abort", "t1"],
        ["step-done", "--task", "t1", "--step", "s", "--output", "x"],
    ])
    def test_every_changer_waits_for_the_tasks_lock(
        self, journal_dir, capsys, monkeypatch, argv,
    ):
        """C-1: a command that finds the task locked past the wait changes
        nothing and says so."""
        from tigerharness.journal import lock
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, sessions=1,
              session_ref="me")
        before = paths.status_json("t1").read_bytes()
        monkeypatch.setattr(lock, "WAIT_S", 0.05)
        with lock.task_lock(paths, "t1"):
            assert main(["--journal-dir", str(journal_dir), *argv]) == 1
        assert "locked by another journal command" in capsys.readouterr().err
        assert paths.status_json("t1").read_bytes() == before


class TestAbortUnderAnUncheckableOwner:
    def test_refused(self, journal_dir, capsys, sandbox_proc):
        """C-5: unknown liveness is treated as busy here too."""
        paths = JournalPaths(root=journal_dir)
        hidden = sandbox_proc.owner(4242, 700, uid=os.getuid() + 1)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="held",
              sessions=1, owner=hidden)
        assert main(["--journal-dir", str(journal_dir), "abort", "t1"]) == 1
        assert "cannot be checked" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# rolling back to 0.6.2 (J-4)
# ---------------------------------------------------------------------------

#: The keys tigerharness 0.6.2's Status accepted for a kind=task.
_KEYS_0_6_2 = {
    "id", "title", "kind", "state", "persona", "sessions", "max_sessions",
    "created_at", "updated_at", "next_action", "session_ref", "autonomy",
    "journal_root", "early_exit", "compile_pending", "compile_phase",
    "playbook_name", "schedule_def", "schedule_due",
}


class TestRollbackShape:
    """0.6.2 rejects keys it does not know, ``owner`` among them. A
    claimed task carries one; every way out of a claim drops it, so
    releasing every in_progress task before a rollback is enough
    (docs/drive-timer.md, "Rolling back")."""

    def test_a_claim_writes_owner_and_release_drops_it(self, journal_dir):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1")
        assert main(["--journal-dir", str(journal_dir), "claim", "t1"]) == 0
        claimed = json.loads(paths.status_json("t1").read_text())
        assert "owner" in claimed and not set(claimed) <= _KEYS_0_6_2
        assert main(["--journal-dir", str(journal_dir), "release", "t1"]) == 0
        released = json.loads(paths.status_json("t1").read_text())
        assert "owner" not in released
        assert set(released) <= _KEYS_0_6_2

    def test_blocking_at_the_cap_drops_owner_too(self, journal_dir,
                                                 sandbox_proc):
        paths = JournalPaths(root=journal_dir)
        dead = sandbox_proc.other(pid=4242)
        sandbox_proc.kill(4242)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="x",
              sessions=5, max_sessions=5, owner=dead)
        assert main(["--journal-dir", str(journal_dir), "claim", "t1"]) == 1
        blocked = json.loads(paths.status_json("t1").read_text())
        assert blocked["state"] == "blocked"
        assert set(blocked) <= _KEYS_0_6_2
