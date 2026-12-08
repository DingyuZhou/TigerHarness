"""Tests for ``tigerharness.journal.cli``: new / list / status / sweep."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from tigerharness.journal import drive_sessions, worklog
from tigerharness.journal.cli import build_parser, main
from tigerharness.journal.models import State, Status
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


def _sf(id, persona, role, on_approve, on_revise, on_block):
    """A minimal valid StepFrontmatter for graph seeding."""
    from tigerharness.journal.wfcore.models import StepFrontmatter
    return StepFrontmatter(
        id=id, persona=persona, role=role,
        on_approve=on_approve, on_revise=on_revise, on_block=on_block,
        max_iters=3, timeout_sec=600,
    )


def _seed_workflow_graph(
    paths: JournalPaths, task_id: str, steps, entrypoint,
    *, state=State.IN_PROGRESS, session_ref="tok",
):
    """Seed a fully-landed kind=workflow task: status.json
    (compile_phase=complete), orchestration.json, and one steps/<id>.md
    per step. ``steps`` is a list of StepFrontmatter; edges are derived
    from each step's own routing triple.

    Goes through land-compile's own ``_render_step_file`` rather than
    rendering the frontmatter by hand, so a step carrying a ``body``
    lands here in exactly the shape a compiled task has on disk. A
    hand-rolled frontmatter-only render drifts silently the moment the
    file format grows a part."""
    from tigerharness.journal.compile_cli import _render_step_file
    from tigerharness.journal.models import CompilePhase
    from tigerharness.journal.wfcore.models import (
        Orchestration,
        WorkflowConfig,
    )
    paths.ensure()
    tdir = paths.active / task_id
    (tdir / "steps").mkdir(parents=True, exist_ok=True)
    st = Status.new_workflow(
        id=task_id, title=f"WF {task_id}", playbook_name="default",
    )
    st.state = state
    st.session_ref = session_ref
    st.compile_pending = False
    st.compile_phase = CompilePhase.COMPLETE
    paths.status_json(task_id).write_text(st.to_json())
    for sf in steps:
        (tdir / "steps" / f"{sf.id}.md").write_text(_render_step_file(sf))
    orch = Orchestration(
        task_id=task_id, team="Shohoku", playbook="default",
        playbook_sha256="0" * 64,
        steps=[sf.id for sf in steps], entrypoint=entrypoint,
        compiled_at="2026-06-02T08:00:00Z", compiled_by="Anzai",
        edges={sf.id: sf.edges for sf in steps},
        workflow_config=WorkflowConfig(human_gate=False),
    )
    (tdir / "orchestration.json").write_text(
        json.dumps(orch.to_dict(), indent=2) + "\n"
    )


def _linear_steps():
    """A 2-step linear graph: plan(Akagi) -> build(Rukawa) -> __done__.
    REVISE self-loops; BLOCK escalates."""
    return [
        _sf("plan", "Akagi", "planner", "build", "plan", "__escalate__"),
        _sf("build", "Rukawa", "developer", "__done__", "build",
            "__escalate__"),
    ]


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

    def test_early_exit_defaults_off_and_flag_turns_on(
        self, tmp_path, journal_dir,
    ):
        prd = tmp_path / "brief.md"
        prd.write_text("# T\nbody\n")
        paths = JournalPaths(root=journal_dir)
        # Default: no --early-exit -> run the full budget (exactly N).
        assert main(["--journal-dir", str(journal_dir),
                     "new", "--prd", str(prd), "--persona", "P"]) == 0
        tid = paths.list_active_ids()[0]
        assert Status.from_json(
            paths.status_json(tid).read_text()
        ).early_exit is False
        # With --early-exit -> driver may stop when done.
        assert main(["--journal-dir", str(journal_dir), "new", "--prd",
                     str(prd), "--persona", "P", "--early-exit"]) == 0
        other = [i for i in paths.list_active_ids() if i != tid][0]
        assert Status.from_json(
            paths.status_json(other).read_text()
        ).early_exit is True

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

    def test_unsupported_kind_returns_2(
        self, tmp_path, journal_dir, capsys,
    ):
        """argparse rejects arbitrary --kind values. Phase 1.5 accepts
        only `task` and `workflow`; anything else exits 2 from argparse
        with the choices-error on stderr."""
        prd = tmp_path / "b.md"
        prd.write_text("# T\nb\n")
        with pytest.raises(SystemExit) as exc:
            main([
                "--journal-dir", str(journal_dir),
                "new", "--prd", str(prd), "--persona", "P",
                "--kind", "lab-notebook",
            ])
        assert exc.value.code == 2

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

    def test_task_mode_rejects_workflow_only_flags(
        self, tmp_path, journal_dir, capsys,
    ):
        prd = tmp_path / "b.md"
        prd.write_text("# T\nb\n")
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--prd", str(prd), "--persona", "P",
            "--playbook", "default",
        ])
        assert rc == 2
        assert "workflow-only" in capsys.readouterr().err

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
# new --kind workflow
# ---------------------------------------------------------------------------

class TestCmdNewWorkflow:
    """Workflow-mode scaffolder tests. We import the helper that builds a
    team root + persona prompts from test_workflow_scaffold to stay
    consistent with the rest of Phase 1.5."""

    @pytest.fixture
    def team_root(self, tmp_path, monkeypatch):
        from tests.journal.test_workflow_scaffold import _make_team
        root = _make_team(tmp_path)
        monkeypatch.chdir(root)
        # Drop the playbook in the canonical location.
        (root / "workflow").mkdir()
        (root / "workflow" / "default.md").write_text(
            "# default\n\nAnzai drafts. Akagi reviews. Ayako reviews.\n",
        )
        return root

    def test_workflow_happy_path_inline_brief(
        self, team_root, journal_dir, capsys,
    ):
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--kind", "workflow",
            "--playbook", "default",
            "--task-brief", "Inline brief body.",
        ])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Scaffolded:" in out
        assert "kind:         workflow" in out
        assert "captain:      (none)" in out
        # task_dir landed
        paths = JournalPaths(root=journal_dir)
        assert paths.list_active_ids()

    def test_workflow_uses_playbook_default_captain_when_omitted(
        self, team_root, journal_dir, capsys,
    ):
        """If the playbook has `default_captain:` in an HTML-comment
        YAML block and the CLI omits --captain, the playbook default
        wins."""
        (team_root / "workflow" / "default.md").write_text(
            "# default\n\n"
            "<!--\n"
            "default_captain: Mitsui\n"
            "-->\n\n"
            "Anzai drafts. Akagi reviews. Ayako reviews.\n",
        )
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--kind", "workflow",
            "--playbook", "default",
            "--task-brief", "B",
        ])
        assert rc == 0, capsys.readouterr().err
        assert "captain:      Mitsui" in capsys.readouterr().out

    def test_workflow_explicit_captain_overrides_playbook_default(
        self, team_root, journal_dir, capsys,
    ):
        """An explicit --captain wins over playbook default_captain."""
        (team_root / "workflow" / "default.md").write_text(
            "<!--\ndefault_captain: Mitsui\n-->\n\n"
            "Anzai drafts. Akagi reviews. Ayako reviews.\n",
        )
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--kind", "workflow",
            "--playbook", "default",
            "--task-brief", "B",
            "--captain", "Akagi",
        ])
        assert rc == 0
        assert "captain:      Akagi" in capsys.readouterr().out

    def test_workflow_playbook_default_captain_resolves_alias(
        self, team_root, journal_dir, capsys,
    ):
        """If the playbook says `default_captain: Mumu` and Mumu
        aliases Kogure, the scaffolded task carries Kogure."""
        # Set up Kogure with Mumu alias on the team.
        (team_root / "configs" / "personas.yaml").write_text(
            "personas:\n"
            "  - name: Anzai\n"
            "  - name: Akagi\n"
            "  - name: Ayako\n"
            "  - name: Mitsui\n"
            "  - name: Kogure\n"
            "    aliases: [Mumu]\n"
        )
        (team_root / "personas" / "Kogure").mkdir(parents=True)
        (team_root / "personas" / "Kogure" / "prompt.md").write_text("hi\n")
        (team_root / "workflow" / "default.md").write_text(
            "<!--\ndefault_captain: Mumu\n-->\n\n"
            "Anzai drafts. Akagi reviews. Ayako reviews.\n",
        )
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--kind", "workflow",
            "--playbook", "default",
            "--task-brief", "B",
        ])
        assert rc == 0, capsys.readouterr().err
        assert "captain:      Kogure" in capsys.readouterr().out

    def test_workflow_brief_file(
        self, tmp_path, team_root, journal_dir, capsys,
    ):
        bf = tmp_path / "brief.md"
        bf.write_text("# Title\nFrom file.\n")
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--kind", "workflow",
            "--playbook", "default",
            "--brief-file", str(bf),
            "--captain", "Mitsui",
        ])
        assert rc == 0
        assert "captain:      Mitsui" in capsys.readouterr().out

    def test_workflow_rejects_prd(self, journal_dir, capsys):
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--kind", "workflow",
            "--prd", "/some/prd.md",
        ])
        assert rc == 2
        assert "--prd is task-only" in capsys.readouterr().err

    def test_workflow_requires_playbook(self, journal_dir, capsys):
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--kind", "workflow",
            "--task-brief", "B",
        ])
        assert rc == 2
        assert "--playbook is required" in capsys.readouterr().err

    def test_workflow_brief_mutually_exclusive(
        self, tmp_path, journal_dir, capsys,
    ):
        bf = tmp_path / "b.md"
        bf.write_text("x")
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--kind", "workflow",
            "--playbook", "default",
            "--task-brief", "B", "--brief-file", str(bf),
        ])
        assert rc == 2
        assert "mutually exclusive" in capsys.readouterr().err

    def test_workflow_brief_required(self, journal_dir, capsys):
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--kind", "workflow",
            "--playbook", "default",
        ])
        assert rc == 2
        assert "--task-brief or --brief-file is required" in \
            capsys.readouterr().err

    def test_workflow_rejects_persona(self, journal_dir, capsys):
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--kind", "workflow",
            "--playbook", "default", "--task-brief", "B",
            "--persona", "P",
        ])
        assert rc == 2
        assert "--persona is task-only" in capsys.readouterr().err

    def test_workflow_brief_file_not_found(
        self, journal_dir, team_root, capsys,
    ):
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--kind", "workflow",
            "--playbook", "default",
            "--brief-file", "/no/such/file.md",
        ])
        assert rc == 2
        assert "brief file not found" in capsys.readouterr().err

    def test_workflow_playbook_not_found(
        self, journal_dir, team_root, capsys,
    ):
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--kind", "workflow",
            "--playbook", "no-such-playbook",
            "--task-brief", "B",
        ])
        assert rc == 2
        assert "playbook no-such-playbook.md not found" in \
            capsys.readouterr().err

    def test_workflow_missing_persona_returns_2(
        self, tmp_path, monkeypatch, journal_dir, capsys,
    ):
        """If the team is missing one of the compile personas, the pre-flight
        in new_workflow_task raises MissingPersonaError which the CLI
        catches separately for a clean exit 2."""
        from tests.journal.test_workflow_scaffold import _make_team
        from tigerharness.journal.scaffold import COMPILE_PERSONAS
        partial = list(COMPILE_PERSONAS)
        partial.remove("Akagi")
        root = _make_team(tmp_path, personas=partial)
        monkeypatch.chdir(root)
        (root / "workflow").mkdir()
        (root / "workflow" / "default.md").write_text(
            "# default\nAnzai drafts.\n",
        )
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--kind", "workflow",
            "--playbook", "default", "--task-brief", "B",
        ])
        assert rc == 2
        err = capsys.readouterr().err
        assert "missing" in err.lower() and "Akagi" in err

    def test_workflow_scaffold_error_returns_2(
        self, team_root, journal_dir, capsys,
    ):
        """A blank --captain (whitespace-only) -> Status.new_workflow
        rejects via JournalModelError, which the CLI surfaces."""
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--kind", "workflow",
            "--playbook", "default", "--task-brief", "B",
            "--captain", "   ",
        ])
        assert rc == 2
        assert "captain" in capsys.readouterr().err.lower()

    def test_workflow_max_sessions_default_is_10(
        self, team_root, journal_dir, capsys,
    ):
        """--max-sessions left at the task default of 5 is treated as
        'unset' and bumped to 10 for workflow mode."""
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--kind", "workflow",
            "--playbook", "default", "--task-brief", "B",
        ])
        assert rc == 0
        out = capsys.readouterr().out
        assert "max_sessions: 10" in out

    def test_workflow_max_sessions_explicit_passes_through(
        self, team_root, journal_dir, capsys,
    ):
        rc = main([
            "--journal-dir", str(journal_dir),
            "new", "--kind", "workflow",
            "--playbook", "default", "--task-brief", "B",
            "--max-sessions", "7",
        ])
        assert rc == 0
        assert "max_sessions: 7" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------

class TestCmdList:
    def test_empty(self, journal_dir, capsys):
        rc = main(["--journal-dir", str(journal_dir), "list"])
        assert rc == 0
        assert "No active tasks" in capsys.readouterr().out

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
        assert capsys.readouterr().out.strip() == "[]"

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

    def test_renders_workflow_row(self, journal_dir, capsys):
        """Workflow row shows kind=workflow, compile phase appended to
        STATE, and (none) when captain is omitted."""
        from tigerharness.journal.models import CompilePhase
        paths = JournalPaths(root=journal_dir)
        paths.ensure()
        (paths.active / "20260602-w-33333333").mkdir(exist_ok=True)
        s = Status(
            id="20260602-w-33333333",
            title="WF",
            kind="workflow",
            persona=None,
            state=State.PENDING,
            sessions=0,
            max_sessions=10,
            created_at="2026-06-02T08:00:00Z",
            updated_at="2026-06-02T08:00:00Z",
            next_action="",
            session_ref=None,
            compile_pending=True,
            compile_phase=CompilePhase.DRAFTING,
            playbook_name="default",
        )
        paths.status_json("20260602-w-33333333").write_text(s.to_json())
        rc = main(["--journal-dir", str(journal_dir), "list"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "20260602-w-33333333" in out
        assert "workflow" in out
        assert "pending/drafting" in out
        assert "(none)" in out

    def test_json_renders_workflow_compile_fields(
        self, journal_dir, capsys,
    ):
        from tigerharness.journal.models import CompilePhase
        paths = JournalPaths(root=journal_dir)
        paths.ensure()
        (paths.active / "20260602-w-44444444").mkdir(exist_ok=True)
        s = Status(
            id="20260602-w-44444444",
            title="WF",
            kind="workflow",
            persona="Mitsui",
            state=State.PENDING,
            sessions=0,
            max_sessions=10,
            created_at="2026-06-02T08:00:00Z",
            updated_at="2026-06-02T08:00:00Z",
            next_action="",
            session_ref=None,
            compile_pending=True,
            compile_phase=CompilePhase.PENDING,
            playbook_name="default",
        )
        paths.status_json("20260602-w-44444444").write_text(s.to_json())
        rc = main([
            "--journal-dir", str(journal_dir),
            "list", "--format", "json",
        ])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        row = payload["active"][0]
        assert row["kind"] == "workflow"
        assert row["compile_pending"] is True
        assert row["compile_phase"] == "pending"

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
        # Phase 1.5 contract: kind=task JSON must NOT carry the
        # workflow-only compile fields, so the row round-trips through
        # Status.from_dict (which rejects compile_pending on task).
        assert "compile_pending" not in row
        assert "compile_phase" not in row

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
        # Task statuses must not leak workflow-only compile fields.
        assert "compile_pending" not in payload
        assert "compile_phase" not in payload

    def test_json_round_trip_workflow(self, journal_dir, capsys):
        """`journal status` output for a kind=workflow task must be
        consumable by `Status.from_json` -- i.e. must carry both
        compile_pending and compile_phase, and must NOT omit them."""
        from tigerharness.journal.models import CompilePhase, Status
        paths = JournalPaths(root=journal_dir)
        paths.ensure()
        (paths.active / "20260602-w-55555555").mkdir(exist_ok=True)
        s = Status(
            id="20260602-w-55555555",
            title="WF",
            kind="workflow",
            persona="Mitsui",
            state=State.PENDING,
            sessions=0,
            max_sessions=10,
            created_at="2026-06-02T08:00:00Z",
            updated_at="2026-06-02T08:00:00Z",
            next_action="",
            session_ref=None,
            compile_pending=True,
            compile_phase=CompilePhase.PENDING,
            playbook_name="default",
        )
        paths.status_json("20260602-w-55555555").write_text(s.to_json())
        rc = main([
            "--journal-dir", str(journal_dir),
            "status", "20260602-w-55555555",
        ])
        assert rc == 0
        # Round-trip: the printed JSON parses back into an identical Status.
        round_tripped = Status.from_json(capsys.readouterr().out)
        assert round_tripped.kind == "workflow"
        assert round_tripped.compile_pending is True
        assert round_tripped.compile_phase == CompilePhase.PENDING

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
        rc = main([
            "--journal-dir", str(journal_dir),
            "sweep", "--stuck-timeout", "1000000",  # never crashed
        ])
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

    def test_text_lists_busy_tasks(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "b1", state=State.IN_PROGRESS, session_ref="held",
              updated_at="2026-06-02T08:00:00Z")
        # huge timeout -> attached + fresh -> busy -> shown in the
        # "Busy (LEAVE ALONE...)" text section.
        rc = main(["--journal-dir", str(journal_dir), "sweep",
                   "--stuck-timeout", "100000000"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Busy" in out and "b1" in out

    def test_bad_env_stuck_timeout_returns_2(
        self, journal_dir, capsys, monkeypatch,
    ):
        monkeypatch.setenv("TIGERHARNESS_JOURNAL_STUCK_TIMEOUT", "nope")
        rc = main(["--journal-dir", str(journal_dir), "sweep"])
        assert rc == 2
        assert "must be an integer" in capsys.readouterr().err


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

    def test_claim_busy_refused(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="held",
              updated_at="2026-06-02T08:00:00Z")
        # Huge timeout -> attached + fresh -> busy -> refuse.
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1",
                   "--stuck-timeout", "100000000"])
        assert rc == 1
        assert "busy" in capsys.readouterr().err
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.session_ref == "held"  # not stolen

    def test_claim_crashed_is_reclaimable(self, journal_dir):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="dead",
              updated_at="2026-06-02T08:00:00Z")
        # Tiny timeout -> attached + stale -> crashed -> reclaimable.
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1",
                   "--stuck-timeout", "1"])
        assert rc == 0
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.session_ref is not None
        assert s.session_ref != "dead"  # re-attached with our token

    def test_claim_done_refused(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.DONE)
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1"])
        assert rc == 1
        assert "not claimable" in capsys.readouterr().err

    def test_release_detaches_and_keeps_in_progress(self, journal_dir):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok",
              updated_at="2026-06-02T08:00:00Z")
        rc = main(["--journal-dir", str(journal_dir), "release", "t1",
                   "--next-action", "resume here"])
        assert rc == 0
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.session_ref is None  # detached -> instantly resumable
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

    def test_claim_at_cap_self_heals_to_blocked(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        # in_progress, idle (detached), already at the session cap.
        _seed(paths, "t1", state=State.IN_PROGRESS, sessions=3, max_sessions=3)
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1"])
        assert rc == 1
        assert "session cap" in capsys.readouterr().err
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.BLOCKED    # self-healed, not run past cap
        assert s.session_ref is None
        assert s.sessions == 3             # NOT bumped to 4

    def test_claim_lost_when_another_session_won_the_race(
        self, journal_dir, capsys, monkeypatch,
    ):
        # The compare-and-set re-read must detect that a racing claim
        # overwrote our token, and back off (rc=1, "claim lost").
        from tigerharness.journal import cli as _cli
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        real = _cli._read_status_or_none
        calls = {"n": 0}

        def fake(p, tid):
            calls["n"] += 1
            s = real(p, tid)
            if calls["n"] >= 2 and s is not None:
                s.session_ref = "won-by-someone-else"  # simulate the race
            return s

        monkeypatch.setattr(_cli, "_read_status_or_none", fake)
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1"])
        assert rc == 1
        assert "claim lost" in capsys.readouterr().err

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

    def test_claim_then_release_workflow_preserves_compile_state(self, journal_dir):
        # claim does the workflow pickup (in_progress + attach + sessions),
        # leaving compile_pending intact; release detaches without touching it.
        paths = JournalPaths(root=journal_dir)
        paths.ensure()
        (paths.active / "wf1").mkdir()
        st = Status.new_workflow(id="wf1", title="W", playbook_name="default")
        paths.status_json("wf1").write_text(st.to_json())

        assert main(["--journal-dir", str(journal_dir), "claim", "wf1"]) == 0
        s = Status.from_json(paths.status_json("wf1").read_text())
        assert s.state is State.IN_PROGRESS
        assert s.session_ref is not None      # attached
        assert s.sessions == 1                # bumped
        assert s.compile_pending is True      # compile state untouched
        assert s.kind == "workflow"

        assert main(["--journal-dir", str(journal_dir), "release", "wf1",
                     "--next-action", "resume compile"]) == 0
        s = Status.from_json(paths.status_json("wf1").read_text())
        assert s.session_ref is None          # detached -> idle/resumable
        assert s.state is State.IN_PROGRESS
        assert s.compile_pending is True      # still mid-compile

    def test_claim_unknown_task_errors(self, journal_dir, capsys):
        rc = main(["--journal-dir", str(journal_dir), "claim", "nope"])
        assert rc == 1
        assert "no task" in capsys.readouterr().err

    def test_release_unknown_task_errors(self, journal_dir, capsys):
        rc = main(["--journal-dir", str(journal_dir), "release", "nope"])
        assert rc == 1
        assert "no task" in capsys.readouterr().err

    def test_claim_bad_env_stuck_timeout_returns_2(
        self, journal_dir, capsys, monkeypatch,
    ):
        monkeypatch.setenv("TIGERHARNESS_JOURNAL_STUCK_TIMEOUT", "notanint")
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1"])
        assert rc == 2
        assert "TIGERHARNESS_JOURNAL_STUCK_TIMEOUT" in capsys.readouterr().err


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


class TestNeedsInputParkAndAnswer:
    """``release --state needs_input`` parks a task to the needs_input/
    tray with a questions.md Q block; ``answer`` re-enters it to active/
    as in_progress (idle). See docs/journal-operator-questions.md."""

    def _question(self, tmp_path, text="**Question:** which cache?\n"):
        q = tmp_path / "q.md"
        q.write_text(text)
        return str(q)

    def test_park_moves_to_tray_and_writes_questions(self, tmp_path, journal_dir):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok")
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
        rc = main(["--journal-dir", str(journal_dir), "answer", "t1"])
        assert rc == 0
        assert paths.task_dir("t1").is_dir()           # back in active/
        assert not paths.needs_input_dir("t1").exists()  # gone from tray
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.IN_PROGRESS
        assert s.session_ref is None  # idle, instantly resumable
        assert "read questions.md" in s.next_action

    def test_answer_with_note_overrides_next_action(self, tmp_path, journal_dir):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok")
        main(["--journal-dir", str(journal_dir), "release", "t1",
              "--state", "needs_input", "--question", self._question(tmp_path)])
        main(["--journal-dir", str(journal_dir), "answer", "t1",
              "--note", "use redis LRU"])
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.next_action == "use redis LRU"

    def test_answer_unknown_task_errors(self, journal_dir, capsys):
        rc = main(["--journal-dir", str(journal_dir), "answer", "nope"])
        assert rc == 1
        assert "no parked task" in capsys.readouterr().err

    def test_answer_wrong_state_refused(self, journal_dir, capsys):
        # A dir in the tray whose state is NOT needs_input is refused.
        paths = JournalPaths(root=journal_dir)
        paths.ensure()
        paths.needs_input_dir("t1").mkdir(parents=True)
        s = Status(
            id="t1", title="T", kind="task", persona="P",
            state=State.IN_PROGRESS, sessions=1, max_sessions=5,
            created_at="2026-06-02T08:00:00Z",
            updated_at="2026-06-02T08:00:00Z",
        )
        (paths.needs_input_dir("t1") / "status.json").write_text(s.to_json())
        rc = main(["--journal-dir", str(journal_dir), "answer", "t1"])
        assert rc == 1
        assert "refusing to answer" in capsys.readouterr().err

    def test_answer_active_collision_refused(self, tmp_path, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="tok")
        main(["--journal-dir", str(journal_dir), "release", "t1",
              "--state", "needs_input", "--question", self._question(tmp_path)])
        # A same-id dir reappears in active/ -> reactivate must refuse.
        (paths.active / "t1").mkdir()
        rc = main(["--journal-dir", str(journal_dir), "answer", "t1"])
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
        main(["--journal-dir", str(journal_dir), "answer", "t1"])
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
        _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="dead",
              updated_at="2026-06-02T08:00:00Z")
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1",
                   "--driver", "Anzai", "--stuck-timeout", "1"])
        assert rc == 0
        [e] = worklog.list_entries(paths, "t1")
        assert e.reason == "rescue"

    def test_workflow_claim_records_driver_entry(self, journal_dir):
        paths = JournalPaths(root=journal_dir)
        paths.ensure()
        (paths.active / "wf1").mkdir()
        st = Status.new_workflow(id="wf1", title="W", playbook_name="default")
        paths.status_json("wf1").write_text(st.to_json())
        rc = main(["--journal-dir", str(journal_dir), "claim", "wf1",
                   "--driver", "Anzai"])
        assert rc == 0
        [e] = worklog.list_entries(paths, "wf1")
        assert e.kind == "workflow"
        assert e.reason == "new"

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


class TestClaimDriveThreadRegistry:
    """``--drive-thread`` records the drive's Slack thread to the
    drive-session registry so tiger-memory skips its transcript; without
    it, no registry is written."""

    def test_no_drive_thread_writes_no_registry(self, journal_dir, monkeypatch):
        # Hermetic: no flag AND no env var -> nothing to register.
        monkeypatch.delenv("TIGERHARNESS_SLACK_THREAD_TS", raising=False)
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        assert main(["--journal-dir", str(journal_dir), "claim", "t1",
                     "--driver", "Anzai"]) == 0
        assert not paths.drive_sessions_json.exists()

    def test_env_thread_ts_fallback_when_driver_set(
        self, journal_dir, monkeypatch,
    ):
        # Harness-enforced: the bridge sets TIGERHARNESS_SLACK_THREAD_TS;
        # with --driver, claim registers it without an explicit flag.
        monkeypatch.setenv("TIGERHARNESS_SLACK_THREAD_TS", "555.42")
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        # --allow-api-drive: with the env var set the rail guard would
        # otherwise refuse (Slack schedules, never drives); the override
        # is exactly the path where the registration fallback still fires.
        assert main(["--journal-dir", str(journal_dir), "claim", "t1",
                     "--driver", "Anzai", "--allow-api-drive"]) == 0
        assert drive_sessions.registered_threads(
            paths.drive_sessions_json
        ) == {"555.42"}
        rec = json.loads(paths.drive_sessions_json.read_text())["555.42"]
        assert rec["driver"] == "Anzai"

    def test_env_thread_ts_ignored_without_driver(
        self, journal_dir, monkeypatch,
    ):
        # The env fallback is gated on --driver: a plain (non-drive) turn
        # must not suppress its own transcript (no worklog replaces it).
        monkeypatch.setenv("TIGERHARNESS_SLACK_THREAD_TS", "555.42")
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        assert main(["--journal-dir", str(journal_dir), "claim", "t1",
                     "--allow-api-drive"]) == 0
        assert not paths.drive_sessions_json.exists()

    def test_explicit_drive_thread_beats_env(self, journal_dir, monkeypatch):
        # An explicit --drive-thread overrides the env fallback.
        monkeypatch.setenv("TIGERHARNESS_SLACK_THREAD_TS", "999.99")
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        assert main(["--journal-dir", str(journal_dir), "claim", "t1",
                     "--driver", "Anzai", "--drive-thread", "171.99",
                     "--allow-api-drive"]) == 0
        assert drive_sessions.registered_threads(
            paths.drive_sessions_json
        ) == {"171.99"}

    def test_drive_thread_registers(self, journal_dir):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1",
                   "--driver", "Anzai", "--drive-thread", "171.99"])
        assert rc == 0
        assert drive_sessions.registered_threads(
            paths.drive_sessions_json
        ) == {"171.99"}
        rec = json.loads(paths.drive_sessions_json.read_text())["171.99"]
        assert rec["task_id"] == "t1"
        assert rec["driver"] == "Anzai"

    def test_drive_thread_without_driver_registers_null_driver(
        self, journal_dir,
    ):
        # The two flags are orthogonal: a thread can be registered even
        # without a --driver trace (driver recorded as null).
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        assert main(["--journal-dir", str(journal_dir), "claim", "t1",
                     "--drive-thread", "171.99"]) == 0
        rec = json.loads(paths.drive_sessions_json.read_text())["171.99"]
        assert rec["driver"] is None

    def test_registry_write_failure_is_warned_not_fatal(
        self, journal_dir, capsys, monkeypatch,
    ):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)

        def _boom(*a, **k):
            raise OSError("disk full")

        monkeypatch.setattr(drive_sessions, "register", _boom)
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1",
                   "--driver", "Anzai", "--drive-thread", "171.99"])
        # The claim itself still succeeds; registration is best-effort.
        assert rc == 0
        assert "warning" in capsys.readouterr().err.lower()
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.IN_PROGRESS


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

    def test_workflow_done_not_gated_by_output(self, journal_dir):
        # The kind=task --output gate must NOT fire for workflows (their
        # per-step notes come from step-done). A workflow done is instead
        # gated on the walk having reached __done__ (Phase 1c) -- so seed
        # a completed walk and confirm done succeeds with no --output.
        from tigerharness.journal import walk
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        walk.write(paths, walk.WalkState(task_id="wf1", current="__done__"))
        rc = main(["--journal-dir", str(journal_dir), "release", "wf1",
                   "--state", "done", "--driver", "Anzai"])
        assert rc == 0
        s = Status.from_json(paths.status_json("wf1").read_text())
        assert s.state is State.DONE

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
# Phase 1c: step-done graph-walk gate
# ---------------------------------------------------------------------------

class TestStepDone:
    """``journal step-done`` writes the acting persona's worklog entry
    (attributed from the compiled step file) and advances the walk cursor
    in-order. The per-step counterpart to the kind=task release gate."""

    def _run(self, journal_dir, task, step, verdict, output, **extra):
        argv = ["--journal-dir", str(journal_dir), "step-done",
                "--task", task, "--step", step, "--verdict", verdict,
                "--output", output]
        for k, v in extra.items():
            argv += [f"--{k.replace('_', '-')}", v]
        return main(argv)

    def test_writes_persona_entry_and_advances(self, journal_dir, tmp_path):
        from tigerharness.journal import walk
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        rc = self._run(journal_dir, "wf1", "plan", "APPROVE",
                       _note(tmp_path))
        assert rc == 0
        [e] = worklog.list_entries(paths, "wf1")
        assert e.persona == "Akagi"          # from the step file, not a flag
        assert e.role == "planner"
        assert e.step == "plan"
        assert e.kind == "workflow"
        assert e.verdict == "APPROVE"
        assert "Did the step" in e.body
        # cursor moved to the on_approve target
        assert walk.read(paths, "wf1").current == "build"

    def test_reads_a_body_carrying_step_file(self, journal_dir, tmp_path):
        """The shape land-compile writes for every task compiled since
        step files gained bodies. The gate takes persona/role from
        between the first two delimiters, so instruction text below them
        -- which may itself contain a bare ``---`` line -- must not
        disturb the read or leak into the worklog attribution."""
        from tigerharness.journal import walk
        paths = JournalPaths(root=journal_dir)
        steps = _linear_steps()
        for sf in steps:
            sf.body = (
                f"Instructions for {sf.id}.\n\n"
                "A second paragraph, and a bare delimiter below.\n"
                "---\n"
                "persona: NotThisOne\n"
            )
        _seed_workflow_graph(paths, "wf1", steps, "plan")
        rc = self._run(journal_dir, "wf1", "plan", "APPROVE",
                       _note(tmp_path))
        assert rc == 0
        [e] = worklog.list_entries(paths, "wf1")
        assert e.persona == "Akagi"      # the frontmatter, not the body
        assert e.role == "planner"
        assert walk.read(paths, "wf1").current == "build"

    def test_advancing_the_walk_refreshes_the_heartbeat(
        self, journal_dir, tmp_path,
    ):
        """Regression for the false-crash incident: the walk cursor lives
        in walk.json, so a long workflow used to leave status.updated_at
        frozen at the last claim. Past the stuck timeout the sweep called
        a healthy task crashed and autodrive fired a rescue drive on top
        of the live session -- every interval, until the box OOM'd.
        Advancing the walk IS progress and must stamp the heartbeat."""
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        stale = "2026-01-01T00:00:00Z"
        st = Status.from_json(paths.status_json("wf1").read_text())
        st.updated_at = stale
        paths.status_json("wf1").write_text(st.to_json())
        assert self._run(journal_dir, "wf1", "plan", "APPROVE",
                         _note(tmp_path)) == 0
        after = Status.from_json(paths.status_json("wf1").read_text())
        assert after.updated_at > stale
        # Only the heartbeat moved -- step-done must not disturb the rest.
        assert after.state is st.state
        assert after.session_ref == st.session_ref
        assert after.sessions == st.sessions

    def test_heartbeat_refresh_failure_is_logged_not_fatal(
        self, journal_dir, tmp_path, monkeypatch, caplog,
    ):
        """The step is already recorded by the time the refresh runs, so a
        write failure must not fail the command -- a non-zero exit would
        invite a retry that duplicates the worklog entry. Loud warning
        instead: a silent miss re-opens the false-crash bug."""
        from tigerharness.journal import cli as journal_cli
        from tigerharness.journal import walk
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        monkeypatch.setattr(
            journal_cli, "_write_status_atomic",
            lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")),
        )
        with caplog.at_level(logging.WARNING):
            rc = self._run(journal_dir, "wf1", "plan", "APPROVE",
                           _note(tmp_path))
        assert rc == 0
        assert walk.read(paths, "wf1").current == "build"
        assert len(worklog.list_entries(paths, "wf1")) == 1
        assert "heartbeat refresh failed" in caplog.text
        assert "disk full" in caplog.text

    def test_json_output(self, journal_dir, tmp_path, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        rc = self._run(journal_dir, "wf1", "plan", "APPROVE",
                       _note(tmp_path), format="json")
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["next"] == "build"
        assert payload["terminal"] is False
        assert payload["persona"] == "Akagi"
        assert payload["worklog_seq"] == 1

    def test_revise_self_loops_then_approves(self, journal_dir, tmp_path):
        from tigerharness.journal import walk
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        assert self._run(journal_dir, "wf1", "plan", "REVISE",
                         _note(tmp_path, name="r1.md")) == 0
        # REVISE routes plan -> plan; cursor stays, entry recorded.
        assert walk.read(paths, "wf1").current == "plan"
        assert len(worklog.list_entries(paths, "wf1")) == 1
        assert self._run(journal_dir, "wf1", "plan", "APPROVE",
                         _note(tmp_path, name="r2.md")) == 0
        assert walk.read(paths, "wf1").current == "build"
        assert len(worklog.list_entries(paths, "wf1")) == 2

    def test_walk_to_done_terminal(self, journal_dir, tmp_path, capsys):
        from tigerharness.journal import walk
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        assert self._run(journal_dir, "wf1", "plan", "APPROVE",
                         _note(tmp_path, name="a.md")) == 0
        rc = self._run(journal_dir, "wf1", "build", "APPROVE",
                       _note(tmp_path, name="b.md"))
        assert rc == 0
        assert walk.read(paths, "wf1").current == "__done__"
        assert "walk complete" in capsys.readouterr().out

    def test_block_escalates(self, journal_dir, tmp_path, capsys):
        from tigerharness.journal import walk
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        rc = self._run(journal_dir, "wf1", "plan", "BLOCK", _note(tmp_path))
        assert rc == 0
        assert walk.read(paths, "wf1").current == "__escalate__"
        assert "escalated" in capsys.readouterr().out

    def test_out_of_order_refused(self, journal_dir, tmp_path, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        # The walk hasn't started; entrypoint is plan, so build is wrong.
        rc = self._run(journal_dir, "wf1", "build", "APPROVE",
                       _note(tmp_path))
        assert rc == 1
        assert "out-of-order" in capsys.readouterr().err
        assert worklog.list_entries(paths, "wf1") == []

    def test_unknown_step_refused(self, journal_dir, tmp_path, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        rc = self._run(journal_dir, "wf1", "ghost", "APPROVE",
                       _note(tmp_path))
        assert rc == 1
        assert "not in the compiled graph" in capsys.readouterr().err

    def test_terminal_walk_refuses_further(
        self, journal_dir, tmp_path, capsys,
    ):
        from tigerharness.journal import walk
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        walk.write(paths, walk.WalkState(task_id="wf1", current="__done__"))
        rc = self._run(journal_dir, "wf1", "plan", "APPROVE",
                       _note(tmp_path))
        assert rc == 1
        assert "already terminal" in capsys.readouterr().err

    def test_empty_output_refused(self, journal_dir, tmp_path, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        rc = self._run(journal_dir, "wf1", "plan", "APPROVE",
                       _note(tmp_path, "   \n"))
        assert rc == 1
        assert "empty" in capsys.readouterr().err
        assert worklog.list_entries(paths, "wf1") == []

    def test_unreadable_output_refused(self, journal_dir, tmp_path, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        rc = self._run(journal_dir, "wf1", "plan", "APPROVE",
                       str(tmp_path / "nope.md"))
        assert rc == 1
        assert "cannot read --output" in capsys.readouterr().err

    def test_non_workflow_refused(self, journal_dir, tmp_path, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.IN_PROGRESS)
        rc = self._run(journal_dir, "t1", "plan", "APPROVE", _note(tmp_path))
        assert rc == 1
        assert "workflow-only" in capsys.readouterr().err

    def test_not_landed_refused(self, journal_dir, tmp_path, capsys):
        from tigerharness.journal.models import CompilePhase
        paths = JournalPaths(root=journal_dir)
        paths.ensure()
        (paths.active / "wf1").mkdir()
        st = Status.new_workflow(id="wf1", title="W", playbook_name="default")
        st.state = State.IN_PROGRESS
        st.compile_phase = CompilePhase.DRAFTING
        paths.status_json("wf1").write_text(st.to_json())
        rc = self._run(journal_dir, "wf1", "plan", "APPROVE", _note(tmp_path))
        assert rc == 1
        assert "compile_phase=drafting" in capsys.readouterr().err

    def test_no_such_task(self, journal_dir, tmp_path, capsys):
        rc = self._run(journal_dir, "ghost", "plan", "APPROVE",
                       _note(tmp_path))
        assert rc == 1
        assert "no task" in capsys.readouterr().err

    def test_session_ref_mismatch_refused(
        self, journal_dir, tmp_path, capsys,
    ):
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan",
                             session_ref="real")
        rc = self._run(journal_dir, "wf1", "plan", "APPROVE",
                       _note(tmp_path), session_ref="stray")
        assert rc == 1
        assert "does not match" in capsys.readouterr().err

    def test_session_ref_match_allows(self, journal_dir, tmp_path):
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan",
                             session_ref="real")
        rc = self._run(journal_dir, "wf1", "plan", "APPROVE",
                       _note(tmp_path), session_ref="real")
        assert rc == 0

    def test_missing_orchestration_refused(
        self, journal_dir, tmp_path, capsys,
    ):
        from tigerharness.journal.models import CompilePhase
        paths = JournalPaths(root=journal_dir)
        paths.ensure()
        (paths.active / "wf1").mkdir()
        st = Status.new_workflow(id="wf1", title="W", playbook_name="default")
        st.state = State.IN_PROGRESS
        st.compile_pending = False
        st.compile_phase = CompilePhase.COMPLETE
        paths.status_json("wf1").write_text(st.to_json())
        rc = self._run(journal_dir, "wf1", "plan", "APPROVE", _note(tmp_path))
        assert rc == 1
        assert "no orchestration.json" in capsys.readouterr().err

    def test_malformed_orchestration_refused(
        self, journal_dir, tmp_path, capsys,
    ):
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        (paths.active / "wf1" / "orchestration.json").write_text("{bad")
        rc = self._run(journal_dir, "wf1", "plan", "APPROVE", _note(tmp_path))
        assert rc == 1
        assert "cannot read orchestration.json" in capsys.readouterr().err

    def test_invalid_orchestration_shape_refused(
        self, journal_dir, tmp_path, capsys,
    ):
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        # Valid JSON, invalid Orchestration (entrypoint not in steps).
        (paths.active / "wf1" / "orchestration.json").write_text(
            json.dumps({"task_id": "wf1", "steps": ["plan"],
                        "entrypoint": "ghost"})
        )
        rc = self._run(journal_dir, "wf1", "plan", "APPROVE", _note(tmp_path))
        assert rc == 1
        assert "malformed" in capsys.readouterr().err

    def test_corrupt_walk_json_refused(self, journal_dir, tmp_path, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        paths.walk_json("wf1").write_text("{not json")
        rc = self._run(journal_dir, "wf1", "plan", "APPROVE", _note(tmp_path))
        assert rc == 1
        assert "cannot read walk.json" in capsys.readouterr().err

    def test_step_file_unreadable_refused(
        self, journal_dir, tmp_path, capsys,
    ):
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        (paths.active / "wf1" / "steps" / "plan.md").unlink()
        rc = self._run(journal_dir, "wf1", "plan", "APPROVE", _note(tmp_path))
        assert rc == 1
        assert "cannot read step file" in capsys.readouterr().err

    def test_no_edges_for_step_refused(self, journal_dir, tmp_path, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        # Strip the edges map (valid Orchestration: edges may be a subset
        # of steps). step-done can then find no route for the step.
        orch_path = paths.active / "wf1" / "orchestration.json"
        data = json.loads(orch_path.read_text())
        data["edges"] = {}
        orch_path.write_text(json.dumps(data))
        rc = self._run(journal_dir, "wf1", "plan", "APPROVE", _note(tmp_path))
        assert rc == 1
        assert "no edges for step" in capsys.readouterr().err

    def test_worklog_write_failure_does_not_advance(
        self, journal_dir, tmp_path, capsys, monkeypatch,
    ):
        from tigerharness.journal import walk
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")

        def _boom(*a, **k):
            raise OSError("disk full")

        monkeypatch.setattr(worklog, "write_entry", _boom)
        rc = self._run(journal_dir, "wf1", "plan", "APPROVE", _note(tmp_path))
        assert rc == 1
        assert "could not write worklog" in capsys.readouterr().err
        # Walk not advanced -- no cursor written at all.
        assert walk.read(paths, "wf1") is None


class TestReleaseWorkflowGate:
    """Marking a kind=workflow DONE in a drive requires the walk to have
    reached __done__: every step that ran left its memory via step-done."""

    def test_done_with_complete_walk_allowed(self, journal_dir):
        from tigerharness.journal import walk
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        walk.write(paths, walk.WalkState(task_id="wf1", current="__done__"))
        rc = main(["--journal-dir", str(journal_dir), "release", "wf1",
                   "--state", "done", "--driver", "Anzai"])
        assert rc == 0
        s = Status.from_json(paths.status_json("wf1").read_text())
        assert s.state is State.DONE

    def test_done_refused_when_walk_incomplete(self, journal_dir, capsys):
        from tigerharness.journal import walk
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        walk.write(paths, walk.WalkState(task_id="wf1", current="build"))
        rc = main(["--journal-dir", str(journal_dir), "release", "wf1",
                   "--state", "done", "--driver", "Anzai"])
        assert rc == 1
        assert "not __done__" in capsys.readouterr().err
        s = Status.from_json(paths.status_json("wf1").read_text())
        assert s.state is State.IN_PROGRESS

    def test_done_refused_when_no_walk(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        rc = main(["--journal-dir", str(journal_dir), "release", "wf1",
                   "--state", "done", "--driver", "Anzai"])
        assert rc == 1
        assert "no walk state" in capsys.readouterr().err

    def test_done_refused_when_walk_corrupt(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        paths.walk_json("wf1").write_text("{bad")
        rc = main(["--journal-dir", str(journal_dir), "release", "wf1",
                   "--state", "done", "--driver", "Anzai"])
        assert rc == 1
        assert "cannot read walk.json" in capsys.readouterr().err

    def test_blocked_not_gated(self, journal_dir):
        # Escalation (release --state blocked) needs no walk-complete: the
        # steps that ran already left their notes via step-done.
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        rc = main(["--journal-dir", str(journal_dir), "release", "wf1",
                   "--state", "blocked", "--driver", "Anzai"])
        assert rc == 0
        s = Status.from_json(paths.status_json("wf1").read_text())
        assert s.state is State.BLOCKED

    def test_no_driver_done_not_gated(self, journal_dir):
        # The plain subscription backend (no --driver) keeps its behaviour:
        # no walk-complete requirement, no worklog side-effect.
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan")
        rc = main(["--journal-dir", str(journal_dir), "release", "wf1",
                   "--state", "done"])
        assert rc == 0
        s = Status.from_json(paths.status_json("wf1").read_text())
        assert s.state is State.DONE

    def test_full_workflow_walk_then_done(self, journal_dir, tmp_path):
        # End-to-end: claim (driver trace) -> step plan -> step build ->
        # release done. Memory: 1 driver entry + 2 step entries, each
        # attributed to the right persona.
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(paths, "wf1", _linear_steps(), "plan",
                             state=State.PENDING, session_ref=None)
        assert main(["--journal-dir", str(journal_dir), "claim", "wf1",
                     "--driver", "Anzai"]) == 0
        assert main(["--journal-dir", str(journal_dir), "step-done",
                     "--task", "wf1", "--step", "plan", "--verdict",
                     "APPROVE", "--output", _note(tmp_path, name="p.md")]) == 0
        assert main(["--journal-dir", str(journal_dir), "step-done",
                     "--task", "wf1", "--step", "build", "--verdict",
                     "APPROVE", "--output", _note(tmp_path, name="b.md")]) == 0
        assert main(["--journal-dir", str(journal_dir), "release", "wf1",
                     "--state", "done", "--driver", "Anzai"]) == 0
        entries = worklog.list_entries(paths, "wf1")
        assert [(e.persona, e.step) for e in entries] == [
            ("Anzai", "drive"),
            ("Akagi", "plan"),
            ("Rukawa", "build"),
        ]


class TestClaimRailGuard:
    """The cost-discipline rail guard: a bridge-spawned session (the
    slack bridge exports TIGERHARNESS_SLACK_THREAD_TS into every turn)
    may only SCHEDULE journal tasks, never drive them. The guard runs
    before any status read, so a refused claim changes nothing.

    Subject: the DEFAULT-OFF behaviour. ADR 0013's team knob is read from
    the process env first, so a class asserting the default must SET the
    default -- done for every test here by ``JOURNAL_RAIL_ENV_VARS`` in the
    autouse scrub in ``tests/conftest.py``. The knob-on behaviour belongs to
    ``TestSlackDrivesTeamSetting``."""

    KNOB = "TIGERHARNESS_JOURNAL_SLACK_DRIVES"
    # The knob is cleared for every test by the autouse scrub in
    # tests/conftest.py (JOURNAL_RAIL_ENV_VARS) -- one home for the whole
    # defect class, not a fixture per class. Without it these refusals
    # measure the host: on a team that adopted ADR 0013 the knob is in
    # configs/.env and its drives export it, so `claim` returns 0 where this
    # class expects 1. test_default_off_depends_on_the_knob pins the coupling.

    def test_default_off_depends_on_the_knob(self, journal_dir, monkeypatch):
        """Both directions of the same call, with ambient env the ONLY
        difference -- which is why this class clears the knob.

        Deliberately self-contained: it sets each state explicitly rather
        than relying on the autouse fixture, so it cannot pass vacuously on
        a host whose environment happens to be clean.
        """
        monkeypatch.setenv("TIGERHARNESS_SLACK_THREAD_TS", "555.42")
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        _seed(paths, "t2", state=State.PENDING)

        # Knob on -> the team permits Slack drives, so the claim lands.
        monkeypatch.setenv(self.KNOB, "1")
        assert main(["--journal-dir", str(journal_dir),
                     "claim", "t1", "--driver", "Anzai"]) == 0

        # Knob absent -> the default rail applies and the claim is refused.
        monkeypatch.delenv(self.KNOB, raising=False)
        assert main(["--journal-dir", str(journal_dir),
                     "claim", "t2", "--driver", "Anzai"]) == 1

    def test_bridge_env_refuses_claim(self, journal_dir, monkeypatch, capsys):
        monkeypatch.setenv("TIGERHARNESS_SLACK_THREAD_TS", "555.42")
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        before = paths.status_json("t1").read_bytes()
        assert main(["--journal-dir", str(journal_dir),
                     "claim", "t1", "--driver", "Anzai"]) == 1
        err = capsys.readouterr().err
        assert "claim refused" in err
        assert "TIGERHARNESS_SLACK_THREAD_TS" in err
        assert "--allow-api-drive" in err
        assert "schedule" in err
        # Guard-first placement: status.json is byte-unchanged (state
        # still pending, sessions not bumped, no session_ref).
        assert paths.status_json("t1").read_bytes() == before

    def test_refusal_logs_warning_in_claim_refused_family(
        self, journal_dir, monkeypatch, caplog,
    ):
        import logging

        monkeypatch.setenv("TIGERHARNESS_SLACK_THREAD_TS", "555.42")
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        with caplog.at_level(logging.WARNING):
            assert main(["--journal-dir", str(journal_dir),
                         "claim", "t1"]) == 1
        assert any(
            r.levelno == logging.WARNING
            and r.getMessage().startswith("claim refused:")
            and "bridge session" in r.getMessage()
            for r in caplog.records
        )

    def test_override_flag_allows_claim(self, journal_dir, monkeypatch):
        monkeypatch.setenv("TIGERHARNESS_SLACK_THREAD_TS", "555.42")
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        assert main(["--journal-dir", str(journal_dir), "claim", "t1",
                     "--driver", "Anzai", "--allow-api-drive"]) == 0
        # The deliberate override keeps the registration fallback alive.
        assert drive_sessions.registered_threads(
            paths.drive_sessions_json
        ) == {"555.42"}

    def test_no_env_claims_unaffected(self, journal_dir, monkeypatch):
        # The no-false-positive direction: interactive sessions (no env
        # var) claim exactly as before, no flag needed.
        monkeypatch.delenv("TIGERHARNESS_SLACK_THREAD_TS", raising=False)
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        assert main(["--journal-dir", str(journal_dir),
                     "claim", "t1", "--driver", "Anzai"]) == 0

    def test_bridge_env_does_not_block_scheduling(
        self, journal_dir, monkeypatch, tmp_path, capsys,
    ):
        # The schedule-only promise, pinned: with the bridge env set,
        # ``journal new`` (the LLM-free scaffolder) still works -- the
        # guard's scope is claim-only, forever.
        monkeypatch.setenv("TIGERHARNESS_SLACK_THREAD_TS", "555.42")
        prd = tmp_path / "prd.md"
        prd.write_text("# Scheduled from Slack\nbody\n", encoding="utf-8")
        assert main(["--journal-dir", str(journal_dir), "new",
                     "--prd", str(prd), "--persona", "Anzai"]) == 0
        out = capsys.readouterr().out
        assert "Scaffolded:" in out

    def test_empty_env_marker_treated_as_unset(self, journal_dir, monkeypatch):
        # Defense pin: an EMPTY env value is falsy -- the guard must
        # treat it exactly like the registration fallback does
        # (``os.environ.get(...) or None``): as unset. The bridge never
        # exports an empty thread_ts, so refusing here would only ever
        # false-positive on a degenerate shell export.
        monkeypatch.setenv("TIGERHARNESS_SLACK_THREAD_TS", "")
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "t1", state=State.PENDING)
        assert main(["--journal-dir", str(journal_dir),
                     "claim", "t1", "--driver", "Anzai"]) == 0


# ---------------------------------------------------------------------------
# Drive lanes (ADR 0012): sweep --driver, the claim/step-done lane gate,
# the handoff cue
# ---------------------------------------------------------------------------

_LANE_ROSTER = """\
default_persona: Ayako
default_vendor: claude
personas:
  - name: Ayako
  - name: Akagi
  - name: Rukawa
    vendor: chatgpt
    model: gpt-6-astra
"""


class TestLanes:
    @pytest.fixture
    def team(self, tmp_path):
        (tmp_path / "configs").mkdir()
        (tmp_path / "configs" / "personas.yaml").write_text(_LANE_ROSTER)
        return tmp_path

    def _task(self, journal_dir, task_id, persona):
        paths = JournalPaths(root=journal_dir)
        paths.ensure()
        st = Status.new(id=task_id, title=f"T {task_id}", persona=persona)
        (paths.active / task_id).mkdir(parents=True, exist_ok=True)
        paths.status_json(task_id).write_text(st.to_json())
        return paths

    def test_sweep_driver_lane_view_text(self, team, journal_dir, capsys):
        from tigerharness.journal.deferred import defer_entry
        paths = self._task(journal_dir, "t-ayako", "Ayako")
        self._task(journal_dir, "t-rukawa", "Rukawa")
        defer_entry(paths, title="d", team="T", payload_text="p", kind="task", persona="Rukawa")
        rc = main(["--journal-dir", str(journal_dir), "sweep", "--driver", "Ayako"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Lane view for driver Ayako (lane claude)." in out
        assert "t-ayako  [pending]  T t-ayako  [mine]" in out
        assert "t-rukawa  [pending]  T t-rukawa  [lane chatgpt/gpt-6-astra -- not yours; owner Rukawa]" in out
        assert "-- not yours; owner Rukawa]" in out.split("Deferred inbox")[1]

    def test_sweep_driver_lane_view_json(self, team, journal_dir, capsys):
        from tigerharness.journal.deferred import defer_entry
        paths = self._task(journal_dir, "t-ayako", "Ayako")
        self._task(journal_dir, "t-rukawa", "Rukawa")
        mine = defer_entry(paths, title="d", team="T", payload_text="p", kind="task", persona="Akagi")
        rc = main(["--journal-dir", str(journal_dir), "sweep", "--driver", "Rukawa", "--format", "json"])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert data["driver"] == "Rukawa" and data["driver_lane"] == "chatgpt/gpt-6-astra"
        assert data["actionable_mine"] == ["t-rukawa"]
        assert data["actionable_other_lane"] == ["t-ayako"]
        assert data["lanes"]["t-ayako"] == {"owner": "Ayako", "lane": "claude", "mine": False}
        assert data["deferred_lanes"][mine.id]["mine"] is False
        assert data["deferred_mine"] == []

    def test_sweep_without_driver_is_unchanged(self, team, journal_dir, capsys):
        self._task(journal_dir, "t-rukawa", "Rukawa")
        rc = main(["--journal-dir", str(journal_dir), "sweep", "--format", "json"])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert "lanes" not in data and "driver" not in data
        rc = main(["--journal-dir", str(journal_dir), "sweep"])
        out = capsys.readouterr().out
        assert "Lane view" not in out and "[mine]" not in out

    def test_sweep_driver_malformed_vendor_is_exit_2(self, team, journal_dir, capsys):
        (team / "configs" / "personas.yaml").write_text("personas:\n  - name: Ayako\n    vendor: gemini\n")
        self._task(journal_dir, "t1", "Ayako")
        rc = main(["--journal-dir", str(journal_dir), "sweep", "--driver", "Ayako"])
        assert rc == 2
        assert "unknown model vendor 'gemini'" in capsys.readouterr().err

    def test_claim_refuses_another_lane_and_changes_nothing(self, team, journal_dir, capsys):
        paths = self._task(journal_dir, "t-rukawa", "Rukawa")
        rc = main(["--journal-dir", str(journal_dir), "claim", "t-rukawa", "--driver", "Ayako"])
        assert rc == 3
        err = capsys.readouterr().err
        assert "lane mismatch: t-rukawa belongs to Rukawa on lane chatgpt/gpt-6-astra" in err
        st = Status.from_json(paths.status_json("t-rukawa").read_text())
        assert st.state is State.PENDING and st.sessions == 0 and st.session_ref is None

    def test_claim_any_lane_overrides_and_reports_driver_lane(self, team, journal_dir, capsys):
        self._task(journal_dir, "t-rukawa", "Rukawa")
        rc = main([
            "--journal-dir", str(journal_dir), "claim", "t-rukawa",
            "--driver", "Ayako", "--any-lane", "--format", "json",
        ])
        assert rc == 0
        assert json.loads(capsys.readouterr().out)["lane"] == "claude"

    def test_claim_own_lane_reports_it(self, team, journal_dir, capsys):
        self._task(journal_dir, "t-rukawa", "Rukawa")
        rc = main([
            "--journal-dir", str(journal_dir), "claim", "t-rukawa",
            "--driver", "Rukawa", "--format", "json",
        ])
        assert rc == 0
        assert json.loads(capsys.readouterr().out)["lane"] == "chatgpt/gpt-6-astra"

    def test_claim_without_driver_has_no_gate(self, team, journal_dir, capsys):
        self._task(journal_dir, "t-rukawa", "Rukawa")
        rc = main(["--journal-dir", str(journal_dir), "claim", "t-rukawa", "--format", "json"])
        assert rc == 0
        assert json.loads(capsys.readouterr().out)["lane"] is None

    def test_claim_malformed_vendor_is_exit_2(self, team, journal_dir, capsys):
        (team / "configs" / "personas.yaml").write_text("personas:\n  - name: Ayako\n    vendor: gemini\n")
        self._task(journal_dir, "t1", "Ayako")
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1", "--driver", "Ayako"])
        assert rc == 2
        assert "unknown model vendor" in capsys.readouterr().err
        # And --any-lane on the same broken roster reports no lane rather than crashing.
        rc = main(["--journal-dir", str(journal_dir), "claim", "t1", "--driver", "Ayako", "--any-lane", "--format", "json"])
        assert rc == 0
        assert json.loads(capsys.readouterr().out)["lane"] is None

    def _wf(self, journal_dir):
        paths = JournalPaths(root=journal_dir)
        steps = [
            _sf("plan", "Akagi", "planner", "build", "plan", "__escalate__"),
            _sf("build", "Rukawa", "developer", "review", "build", "__escalate__"),
            _sf("review", "Ayako", "qa", "__done__", "build", "__escalate__"),
        ]
        _seed_workflow_graph(paths, "wf1", steps, "plan")
        return paths

    def test_step_done_handoff_cue_then_lane_refusal(self, team, journal_dir, tmp_path, capsys):
        from tigerharness.journal import walk as _walk
        paths = self._wf(journal_dir)
        note = _note(tmp_path)
        # plan (Akagi, claude) as Akagi: fine, and the NEXT step is Rukawa's lane.
        rc = main([
            "--journal-dir", str(journal_dir), "step-done", "--task", "wf1",
            "--step", "plan", "--verdict", "APPROVE", "--output", note,
            "--driver", "Akagi",
        ])
        assert rc == 0
        out = capsys.readouterr().out
        assert "handoff: build belongs to Rukawa on lane chatgpt/gpt-6-astra" in out
        assert "journal release wf1 --driver Akagi" in out
        # build (Rukawa, chatgpt) as Akagi: refused, walk not advanced, no note.
        rc = main([
            "--journal-dir", str(journal_dir), "step-done", "--task", "wf1",
            "--step", "build", "--verdict", "APPROVE", "--output", note,
            "--driver", "Akagi",
        ])
        assert rc == 3
        assert "lane mismatch: wf1 belongs to Rukawa" in capsys.readouterr().err
        assert _walk.read(paths, "wf1").current == "build"
        # ... unless deliberately overridden.
        rc = main([
            "--journal-dir", str(journal_dir), "step-done", "--task", "wf1",
            "--step", "build", "--verdict", "APPROVE", "--output", note,
            "--driver", "Akagi", "--any-lane", "--format", "json",
        ])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert data["next"] == "review"
        # review is Ayako's (claude) -- same lane as Akagi: no handoff.
        assert data["handoff"] is None

    def test_step_done_json_handoff_and_no_driver(self, team, journal_dir, tmp_path, capsys):
        self._wf(journal_dir)
        note = _note(tmp_path)
        rc = main([
            "--journal-dir", str(journal_dir), "step-done", "--task", "wf1",
            "--step", "plan", "--verdict", "APPROVE", "--output", note,
            "--driver", "Akagi", "--format", "json",
        ])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert data["handoff"] == {"step": "build", "persona": "Rukawa", "lane": "chatgpt/gpt-6-astra"}
        # Without --driver there is no lane identity: no gate, no cue.
        rc = main([
            "--journal-dir", str(journal_dir), "step-done", "--task", "wf1",
            "--step", "build", "--verdict", "APPROVE", "--output", note,
            "--format", "json",
        ])
        assert rc == 0
        assert json.loads(capsys.readouterr().out)["handoff"] is None

    def test_step_done_terminal_has_no_handoff(self, team, journal_dir, tmp_path, capsys):
        paths = JournalPaths(root=journal_dir)
        _seed_workflow_graph(
            paths, "wf2",
            [_sf("plan", "Akagi", "planner", "__done__", "plan", "__escalate__")],
            "plan",
        )
        rc = main([
            "--journal-dir", str(journal_dir), "step-done", "--task", "wf2",
            "--step", "plan", "--verdict", "APPROVE", "--output", _note(tmp_path),
            "--driver", "Akagi", "--format", "json",
        ])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert data["terminal"] is True and data["handoff"] is None

    def test_step_done_handoff_check_survives_a_bad_vendor(self, team, journal_dir, tmp_path, capsys, caplog):
        (team / "configs" / "personas.yaml").write_text(
            "default_persona: Ayako\npersonas:\n  - name: Ayako\n  - name: Akagi\n  - name: Rukawa\n    vendor: gemini\n"
        )
        self._wf(journal_dir)
        with caplog.at_level(logging.WARNING, logger="tigerharness.journal.cli"):
            rc = main([
                "--journal-dir", str(journal_dir), "step-done", "--task", "wf1",
                "--step", "plan", "--verdict", "APPROVE", "--output", _note(tmp_path),
                "--driver", "Akagi", "--format", "json",
            ])
        assert rc == 0
        assert json.loads(capsys.readouterr().out)["handoff"] is None
        assert "lane check for build failed" in caplog.text

    def test_sweep_lane_verdicts(self, team, journal_dir, capsys):
        from tigerharness.journal.deferred import defer_entry
        # Nothing at all.
        JournalPaths(root=journal_dir).ensure()
        assert main(["--journal-dir", str(journal_dir), "sweep", "--driver", "Ayako"]) == 0
        assert "Lane verdict: nothing actionable on any lane." in capsys.readouterr().out
        # Only another lane's work.
        paths = self._task(journal_dir, "t-rukawa", "Rukawa")
        assert main(["--journal-dir", str(journal_dir), "sweep", "--driver", "Ayako", "--format", "json"]) == 0
        assert json.loads(capsys.readouterr().out)["lane_verdict"] == "other-lanes"
        assert main(["--journal-dir", str(journal_dir), "sweep", "--driver", "Ayako"]) == 0
        assert "end this drive WITHOUT the idle-maintenance tail" in capsys.readouterr().out
        # A deferred entry of mine counts as mine.
        defer_entry(paths, title="d", team="T", payload_text="p", kind="task", persona="Ayako")
        assert main(["--journal-dir", str(journal_dir), "sweep", "--driver", "Ayako", "--format", "json"]) == 0
        assert json.loads(capsys.readouterr().out)["lane_verdict"] == "mine"
        assert main(["--journal-dir", str(journal_dir), "sweep", "--driver", "Ayako"]) == 0
        assert "0 actionable + 1 deferred item(s) are yours -- pick one." in capsys.readouterr().out


class TestSlackDrivesTeamSetting:
    """ADR 0013: a bridge session may claim when the team permits Slack
    drives (process env, or the team's configs/.env), and is refused with a
    pointer to the knob otherwise. --allow-api-drive keeps working."""

    KNOB = "TIGERHARNESS_JOURNAL_SLACK_DRIVES"

    def _team(self, tmp_path):
        (tmp_path / "configs").mkdir()
        (tmp_path / "configs" / "personas.yaml").write_text("personas:\n  - name: Anzai\n")
        paths = JournalPaths(root=tmp_path / "journal")
        _seed(paths, "t1", state=State.PENDING)
        return paths

    def test_process_env_allows_and_registers_the_drive_thread(self, tmp_path, monkeypatch, caplog):
        paths = self._team(tmp_path)
        monkeypatch.setenv("TIGERHARNESS_SLACK_THREAD_TS", "555.42")
        monkeypatch.setenv(self.KNOB, "1")
        with caplog.at_level(logging.INFO, logger="tigerharness.journal.cli"):
            assert main(["--journal-dir", str(paths.root), "claim", "t1", "--driver", "Anzai"]) == 0
        assert "allowed by team policy" in caplog.text
        assert drive_sessions.registered_threads(paths.drive_sessions_json) == {"555.42"}

    def test_team_env_file_allows(self, tmp_path, monkeypatch):
        paths = self._team(tmp_path)
        (tmp_path / "configs" / ".env").write_text(f"{self.KNOB}=true  # Operator, 2026-09-13\n")
        monkeypatch.setenv("TIGERHARNESS_SLACK_THREAD_TS", "555.42")
        monkeypatch.delenv(self.KNOB, raising=False)
        assert main(["--journal-dir", str(paths.root), "claim", "t1", "--driver", "Anzai"]) == 0
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.IN_PROGRESS

    def test_off_or_false_still_refuses_and_names_the_knob(self, tmp_path, monkeypatch, capsys):
        paths = self._team(tmp_path)
        monkeypatch.setenv("TIGERHARNESS_SLACK_THREAD_TS", "555.42")
        for value in (None, "0", "no"):
            if value is None:
                monkeypatch.delenv(self.KNOB, raising=False)
            else:
                monkeypatch.setenv(self.KNOB, value)
            assert main(["--journal-dir", str(paths.root), "claim", "t1"]) == 1
            err = capsys.readouterr().err
            assert "does not permit Slack drives" in err and self.KNOB in err
        s = Status.from_json(paths.status_json("t1").read_text())
        assert s.state is State.PENDING and s.session_ref is None

    def test_personal_journal_reads_process_env_only(self, tmp_path, monkeypatch):
        from tigerharness.journal.cli import slack_drives_allowed
        monkeypatch.delenv(self.KNOB, raising=False)
        assert slack_drives_allowed(tmp_path / "solo" / "journal") is False
        monkeypatch.setenv(self.KNOB, "yes")
        assert slack_drives_allowed(tmp_path / "solo" / "journal") is True


# ---------------------------------------------------------------------------
# due (the drive timer's ExecCondition gate, ADR 0014)
# ---------------------------------------------------------------------------

class TestDue:
    """``journal due``: 0 work, 1 none, 255 unreadable or would bill the API.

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

    def test_missing_journal_is_nothing_due_and_creates_nothing(
        self, journal_dir, capsys,
    ):
        assert self._due(journal_dir) == 1
        assert "nothing due" in capsys.readouterr().out
        assert not journal_dir.exists()

    def test_pending_task_is_due(self, journal_dir, capsys):
        _seed(JournalPaths(root=journal_dir), "p1")
        assert self._due(journal_dir) == 0
        assert capsys.readouterr().out.strip() == "due: p1"

    def test_done_task_is_left_in_place_and_not_due(self, journal_dir):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "d1", state=State.DONE)
        assert self._due(journal_dir) == 1
        assert (paths.active / "d1").is_dir()
        assert not (paths.done / "d1").exists()

    def test_busy_or_blocked_is_not_due(self, journal_dir):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "b1", state=State.BLOCKED)
        _seed(paths, "ip", state=State.IN_PROGRESS, session_ref="held",
              updated_at="2999-01-01T00:00:00Z")
        _seed(paths, "p1")  # waits behind the busy task
        assert self._due(journal_dir) == 1

    def test_deferred_entry_is_due(self, journal_dir, capsys):
        paths = JournalPaths(root=journal_dir)
        (paths.deferred / "20261208-ask").mkdir(parents=True)
        assert self._due(journal_dir) == 0
        assert "20261208-ask" in capsys.readouterr().out

    def test_schedules_are_not_materialized(self, journal_dir, monkeypatch):
        import tigerharness.journal.schedule as schedule

        def _boom(*a, **k):
            raise AssertionError("due must not materialize schedules")

        monkeypatch.setattr(schedule, "materialize_due", _boom)
        _seed(JournalPaths(root=journal_dir), "p1")
        assert self._due(journal_dir) == 0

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

    def test_no_work_ignores_billing(self, journal_dir, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
        assert self._due(journal_dir) == 1

    def test_journal_that_is_a_file_is_unreadable(self, tmp_path, capsys):
        root = tmp_path / "journal"
        root.write_text("not a folder")
        assert self._due(root) == 255
        assert "cannot read the journal" in capsys.readouterr().err

    def test_any_error_exits_255_not_1(self, journal_dir, monkeypatch, capsys):
        _seed(JournalPaths(root=journal_dir), "p1")
        monkeypatch.setenv("TIGERHARNESS_JOURNAL_STUCK_TIMEOUT", "soon")
        assert self._due(journal_dir) == 255
        assert "must be an integer" in capsys.readouterr().err

    def test_malformed_tasks_are_named_but_do_not_block(self, journal_dir,
                                                        capsys):
        paths = JournalPaths(root=journal_dir)
        _seed(paths, "p1")
        (paths.active / "bad").mkdir()
        (paths.active / "bad" / "status.json").write_text("{not")
        assert self._due(journal_dir) == 0
        assert "malformed task bad" in capsys.readouterr().err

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

    def test_json_when_idle(self, journal_dir, capsys):
        assert self._due(journal_dir, "--format", "json") == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["due"] is False and payload["actionable"] == []
