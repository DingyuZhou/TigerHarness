"""Tests for tigerharness.dismiss.

The tests are organized around the dismiss module's surface:

  - YAML readers/editors  (line-based parsers, no pyyaml dep)
  - Plan builders         (build_team_plan, build_persona_plan)
  - Preview rendering     (render_preview)
  - Execution             (execute_plan, with injected subprocess + IO)
  - Interactive picker    (_pick_target, _prompt_yes_no)
  - main() CLI flow       (happy paths + every abort branch)
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tigerharness import dismiss as dismiss_mod
from tigerharness.dismiss import (
    _SYSTEMCTL_TIMEOUT_S,
    DismissPlan,
    FileEdit,
    FileRemoval,
    ServiceAction,
    _format_path,
    _has_persona_entry,
    _maybe_abort,
    _pick_target,
    _prompt_yes_no,
    _read_default_persona,
    _read_env_files_from_unit,
    _read_lanes_from_index,
    _read_state_dir,
    _remove_persona_entry_from_yaml,
    _unquote,
    build_persona_plan,
    build_team_plan,
    execute_plan,
    main as dismiss_main,
    render_preview,
)


# ---------------------------------------------------------------------------
# Fixtures & helpers
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _isolated_xdg_state(tmp_path, monkeypatch):
    """Point the journal's XDG root at a fresh tmp dir so the team-plan
    T8 reminder (global journal root) never depends on the developer's
    real ~/.local/state."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))


def _make_team(
    teams_root: Path,
    team: str,
    personas: list[str],
    *,
    with_slack_env: bool = False,
    with_fragment: str | None = None,  # "default_persona" or "legacy" or None
    # (the fragment is the retired bridge's configs/slack-bridge.yaml,
    # left by an older init; dismiss only reports it)
    fragment_state_dir: str | None = None,
    default_persona_value: str | None = None,
) -> Path:
    """Build a synthetic team layout under *teams_root*.

    Mirrors `tigerharness init`'s output shape so the dismiss tests
    exercise the real on-disk schema rather than a private stub.
    """
    team_dir = teams_root / team
    (team_dir / "configs").mkdir(parents=True)
    yaml_text = "personas:\n"
    for p in personas:
        yaml_text += (
            f"  - name: {p}\n"
            f'    description: "{p}"\n'
        )
    (team_dir / "configs" / "personas.yaml").write_text(yaml_text)
    for p in personas:
        pdir = team_dir / "personas" / p
        pdir.mkdir(parents=True)
        (pdir / "prompt.md").write_text(f"You are {p}.\n")
        # Memory store directory + a file inside, so removals exercise
        # the recursive-rmtree path.
        mdir = team_dir / "memories" / p
        mdir.mkdir(parents=True)
        (mdir / "tiger-memory.config.yaml").write_text("agent:\n  name: x\n")
        (mdir / "archive").mkdir()
        (mdir / "archive" / "entry.md").write_text("entry")
    if with_slack_env:
        (team_dir / "configs" / ".env").write_text("SLACK_BOT_TOKEN=xoxb-1\n")
    if with_fragment:
        default_field = (
            "persona" if with_fragment == "legacy" else "default_persona"
        )
        default_value = default_persona_value or personas[0]
        frag_lines = [
            f"# fragment for team {team}",
            f"{default_field}: {default_value}",
            "allowed_user_ids:",
            "  - U0123",
        ]
        if fragment_state_dir is not None:
            frag_lines.append(f"state_dir: {fragment_state_dir}")
        (team_dir / "configs" / "slack-bridge.yaml").write_text(
            "\n".join(frag_lines) + "\n"
        )
    return team_dir


def _write_index(teams_root: Path, lanes: list[str]) -> Path:
    """Write a top-level slack-bridge.yaml index listing *lanes*."""
    index = teams_root / "slack-bridge.yaml"
    text = "# top-level multi-bridge index\nlanes:\n"
    for ln in lanes:
        text += f"  - {ln}\n"
    index.write_text(text)
    return index


class _InputQueue:
    """Sequential input() stub. Raises IndexError if the test exhausts
    the script -- which is what we want: an exhausted queue means the
    test setup didn't anticipate the prompt sequence."""

    def __init__(self, answers: list[str]) -> None:
        self._answers = list(answers)
        self.prompts: list[str] = []

    def __call__(self, prompt: str = "") -> str:
        self.prompts.append(prompt)
        return self._answers.pop(0)


# ---------------------------------------------------------------------------
# Line-based YAML readers / editors
# ---------------------------------------------------------------------------

class TestReadLanesFromIndex:
    def test_returns_empty_when_file_missing(self, tmp_path: Path) -> None:
        assert _read_lanes_from_index(tmp_path / "missing.yaml") == []

    def test_parses_simple_lanes_list(self, tmp_path: Path) -> None:
        index = tmp_path / "slack-bridge.yaml"
        index.write_text("lanes:\n  - shohoku\n  - tigers\n")
        assert _read_lanes_from_index(index) == ["shohoku", "tigers"]

    def test_skips_comments_inside_lanes(self, tmp_path: Path) -> None:
        index = tmp_path / "slack-bridge.yaml"
        index.write_text(
            "# top comment\n"
            "lanes:\n"
            "  # mid-list comment\n"
            "  - shohoku\n"
            "  - tigers\n"
        )
        assert _read_lanes_from_index(index) == ["shohoku", "tigers"]

    def test_block_ends_at_unindented_line(self, tmp_path: Path) -> None:
        index = tmp_path / "slack-bridge.yaml"
        index.write_text(
            "lanes:\n"
            "  - shohoku\n"
            "other_section:\n"
            "  - not_a_lane\n"
        )
        assert _read_lanes_from_index(index) == ["shohoku"]

    def test_no_lanes_header_returns_empty(self, tmp_path: Path) -> None:
        index = tmp_path / "slack-bridge.yaml"
        index.write_text("# placeholder index, no lanes yet\n")
        assert _read_lanes_from_index(index) == []

    def test_blank_line_inside_lanes_block_is_skipped(
        self, tmp_path: Path
    ) -> None:
        # A blank line inside the lanes block isn't a comment, doesn't
        # terminate the block (no leading char to test), and doesn't
        # match the bullet regex -- so it's just ignored.
        index = tmp_path / "slack-bridge.yaml"
        index.write_text(
            "lanes:\n"
            "  - shohoku\n"
            "\n"
            "  - tigers\n"
        )
        assert _read_lanes_from_index(index) == ["shohoku", "tigers"]


class TestReadDefaultPersona:
    def test_returns_none_when_file_missing(self, tmp_path: Path) -> None:
        assert _read_default_persona(tmp_path / "nope.yaml") is None

    def test_reads_default_persona_field(self, tmp_path: Path) -> None:
        frag = tmp_path / "frag.yaml"
        frag.write_text("default_persona: ayako\nallowed_user_ids: []\n")
        assert _read_default_persona(frag) == "ayako"

    def test_legacy_fragment_persona_field_is_not_read(
        self, tmp_path: Path,
    ) -> None:
        """``persona:`` was the bridge fragment's old spelling; personas.yaml
        never had it, and the fragment refusal went with the bridge."""
        frag = tmp_path / "frag.yaml"
        frag.write_text("# legacy fragment\npersona: ayako\n")
        assert _read_default_persona(frag) is None

    def test_returns_none_when_field_absent(self, tmp_path: Path) -> None:
        frag = tmp_path / "frag.yaml"
        frag.write_text("allowed_user_ids: []\n")
        assert _read_default_persona(frag) is None

    def test_skips_comment_lines(self, tmp_path: Path) -> None:
        frag = tmp_path / "frag.yaml"
        frag.write_text("# default_persona: never_this\ndefault_persona: real\n")
        assert _read_default_persona(frag) == "real"


class TestReadStateDir:
    def test_returns_none_when_file_missing(self, tmp_path: Path) -> None:
        assert _read_state_dir(tmp_path / "nope.yaml") is None

    def test_reads_and_expands_tilde(self, tmp_path: Path) -> None:
        frag = tmp_path / "frag.yaml"
        frag.write_text("state_dir: ~/state/slack/x\n")
        out = _read_state_dir(frag)
        assert out is not None
        assert "~" not in str(out)
        assert str(out).endswith("/state/slack/x")

    def test_returns_none_when_field_absent(self, tmp_path: Path) -> None:
        frag = tmp_path / "frag.yaml"
        frag.write_text("default_persona: x\n")
        assert _read_state_dir(frag) is None

    def test_skips_commented_line(self, tmp_path: Path) -> None:
        frag = tmp_path / "frag.yaml"
        frag.write_text("# state_dir: ignored\ndefault_persona: y\n")
        assert _read_state_dir(frag) is None


class TestRemovePersonaEntryFromYaml:
    YAML = (
        "personas_dir: ../personas\n\n"
        "personas:\n"
        "  - name: ayako\n"
        "    cwd: ..\n"
        '    description: "manager"\n'
        "  - name: sakuragi\n"
        "    cwd: ..\n"
        '    description: "rebounds"\n'
        "  - name: rukawa\n"
        "    cwd: ..\n"
    )

    def test_remove_middle_entry(self) -> None:
        out = _remove_persona_entry_from_yaml(self.YAML, "sakuragi")
        assert "- name: sakuragi" not in out
        assert "- name: ayako" in out
        assert "- name: rukawa" in out
        # ayako's body fields stay intact
        assert '    description: "manager"' in out

    def test_remove_first_entry(self) -> None:
        out = _remove_persona_entry_from_yaml(self.YAML, "ayako")
        assert "- name: ayako" not in out
        # The body fields of ayako should also be gone
        assert '    description: "manager"' not in out
        assert "- name: sakuragi" in out

    def test_remove_last_entry(self) -> None:
        out = _remove_persona_entry_from_yaml(self.YAML, "rukawa")
        assert "- name: rukawa" not in out
        # No trailing body lines after sakuragi's description left
        assert "- name: sakuragi" in out

    def test_absent_persona_is_noop(self) -> None:
        out = _remove_persona_entry_from_yaml(self.YAML, "nobody")
        assert out == self.YAML


# ---------------------------------------------------------------------------
# Plan builders -- team
# ---------------------------------------------------------------------------

class TestBuildTeamPlan:
    def test_invalid_name_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="invalid team name"):
            build_team_plan(team="bad name!", teams_root=tmp_path)

    def test_nonexistent_team_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="not found"):
            build_team_plan(team="ghost", teams_root=tmp_path)

    def test_single_tenant_team_minimal_plan(self, tmp_path: Path) -> None:
        _make_team(tmp_path, "shohoku", ["ayako"], with_slack_env=True)
        plan = build_team_plan(
            team="shohoku", teams_root=tmp_path, home=tmp_path / "home",
        )
        assert plan.kind == "team"
        assert plan.target_name == "shohoku"
        # The team_dir is the one and only removal in single-tenant
        # without a runtime state dir.
        rm_paths = [r.path for r in plan.removals]
        assert (tmp_path / "shohoku").resolve() in rm_paths
        assert plan.edits == ()
        assert plan.service_actions == ()
        # Slack reminder is present (env file existed)
        assert any("api.slack.com" in r for r in plan.manual_reminders)

    # -- the retired Slack bridge: detected and named, never torn down --

    @staticmethod
    def _unit(home: Path, name: str, env_file: Path) -> Path:
        unit_dir = home / ".config" / "systemd" / "user"
        unit_dir.mkdir(parents=True, exist_ok=True)
        unit = unit_dir / name
        unit.write_text(f"[Service]\nEnvironmentFile={env_file}\n")
        return unit

    @staticmethod
    def _bridge_reminder(plan) -> str:
        hits = [r for r in plan.manual_reminders
                if "retired Slack bridge" in r]
        assert len(hits) <= 1
        return hits[0] if hits else ""

    def test_bridge_files_are_reported_not_touched(
        self, tmp_path: Path
    ) -> None:
        """A lane in the index, the lane's state dir and the root's env
        file are named in one reminder; none is edited or removed, and
        nothing but the team folder goes."""
        state = tmp_path / "state" / "shohoku"
        _make_team(
            tmp_path, "shohoku", ["ayako"],
            with_slack_env=True, with_fragment="default_persona",
            fragment_state_dir=str(state),
        )
        _make_team(tmp_path, "tigers", ["sai"], with_slack_env=True)
        state.mkdir(parents=True)
        index = _write_index(tmp_path, ["shohoku", "tigers"])
        (tmp_path / "multi-bridge.env").write_text("X=1\n")

        plan = build_team_plan(
            team="shohoku", teams_root=tmp_path, home=tmp_path / "home",
        )
        assert [r.path for r in plan.removals] == [
            (tmp_path / "shohoku").resolve()]
        assert plan.edits == ()
        assert plan.service_actions == ()
        reminder = self._bridge_reminder(plan)
        assert f"{index.resolve()} still lists lane 'shohoku'" in reminder
        assert f"its state for this team at {state}" in reminder
        assert f"{(tmp_path / 'multi-bridge.env').resolve()}" in reminder
        assert "docs/migrating-to-0.7.md" in reminder
        assert "dismiss no longer tears it down" in reminder

    def test_last_lane_keeps_the_index(self, tmp_path: Path) -> None:
        _make_team(tmp_path, "shohoku", ["ayako"], with_slack_env=True)
        index = _write_index(tmp_path, ["shohoku"])
        plan = build_team_plan(
            team="shohoku", teams_root=tmp_path, home=tmp_path / "home",
        )
        assert index.resolve() not in [r.path.resolve() for r in plan.removals]
        assert "still lists lane 'shohoku'" in self._bridge_reminder(plan)

    def test_root_units_are_reported_never_stopped(
        self, tmp_path: Path
    ) -> None:
        """Every scheme the bridge's units used is found by CONTENT; none
        is stopped, disabled or removed. Another root's unit and the
        single-tenant unit are not even named (the 2026-06-12 class)."""
        home = tmp_path / "home"
        root = tmp_path / "teams"
        root.mkdir()
        other = tmp_path / "my-teams"
        other.mkdir()
        _make_team(root, "shohoku", ["ayako"], with_slack_env=True)
        mine = [
            self._unit(home, "slack-bridge-multi.service",
                       root / "multi-bridge.env"),
            self._unit(home, "slack-bridge-multi-teams-abc.service",
                       root / "multi-bridge.env"),
            self._unit(home, "slack-bridge-teams-def.service",
                       root / "custom.env"),
        ]
        theirs = self._unit(home, "slack-bridge-my-teams-123.service",
                            other / "multi-bridge.env")
        single = self._unit(home, "slack-bridge.service",
                            root / "multi-bridge.env")

        plan = build_team_plan(team="shohoku", teams_root=root, home=home)
        assert not [a for a in plan.service_actions
                    if "slack-bridge" in a.target]
        reminder = self._bridge_reminder(plan)
        for unit in mine:
            assert f"unit {unit.name}" in reminder
            assert unit.exists()
        assert theirs.name not in reminder
        assert f"unit {single.name}" not in reminder

    def test_unit_owned_through_its_bridges_config(
        self, tmp_path: Path
    ) -> None:
        """An env file parked outside the root still ties its unit to the
        root when the bridges-config it names lives inside."""
        home = tmp_path / "home"
        root = tmp_path / "teams"
        root.mkdir()
        _make_team(root, "shohoku", ["ayako"])
        parked = tmp_path / "parked.env"
        parked.write_text(
            f"TIGERHARNESS_BRIDGES_CONFIG={root}/slack-bridge.yaml\n")
        unit = self._unit(home, "slack-bridge-x-1.service", parked)
        plan = build_team_plan(team="shohoku", teams_root=root, home=home)
        assert f"unit {unit.name}" in self._bridge_reminder(plan)
        assert parked.exists()

    def test_no_bridge_no_reminder(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        _make_team(tmp_path, "shohoku", ["ayako"], with_slack_env=True)
        # A state_dir that does not exist is nothing to report.
        _make_team(tmp_path, "tigers", ["sai"],
                   with_fragment="default_persona",
                   fragment_state_dir=str(tmp_path / "gone"))
        plan = build_team_plan(team="shohoku", teams_root=tmp_path, home=home)
        assert self._bridge_reminder(plan) == ""
        plan = build_team_plan(team="tigers", teams_root=tmp_path, home=home)
        assert self._bridge_reminder(plan) == ""

    def test_team_without_slack_skips_slack_reminder(
        self, tmp_path: Path
    ) -> None:
        _make_team(tmp_path, "shohoku", ["ayako"], with_slack_env=False)
        plan = build_team_plan(
            team="shohoku", teams_root=tmp_path, home=tmp_path / "home",
        )
        assert not any("api.slack.com" in r for r in plan.manual_reminders)

    def test_index_present_but_team_not_listed_is_treated_as_single_tenant(
        self, tmp_path: Path
    ) -> None:
        # An index file can exist (created by a sibling team) yet not
        # reference this team -- in which case dismissing this team
        # neither edits nor removes it, nor names a lane for it.
        _make_team(tmp_path, "shohoku", ["ayako"], with_slack_env=True)
        _make_team(tmp_path, "tigers", ["sai"], with_slack_env=True)
        _write_index(tmp_path, ["tigers"])

        plan = build_team_plan(
            team="shohoku", teams_root=tmp_path, home=tmp_path / "home",
        )
        assert plan.edits == ()
        index_in_removals = any(
            p.path.name == "slack-bridge.yaml" for p in plan.removals
        )
        assert not index_in_removals
        assert "still lists lane" not in "\n".join(plan.manual_reminders)


# ---------------------------------------------------------------------------
# Plan builders -- persona
# ---------------------------------------------------------------------------

class TestBuildPersonaPlan:
    def test_invalid_team_name_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="invalid team name"):
            build_persona_plan(
                team="bad!", persona="ayako", teams_root=tmp_path,
            )

    def test_invalid_persona_name_rejected(self, tmp_path: Path) -> None:
        _make_team(tmp_path, "shohoku", ["ayako"])
        with pytest.raises(ValueError, match="invalid persona name"):
            build_persona_plan(
                team="shohoku", persona="bad!", teams_root=tmp_path,
            )

    def test_nonexistent_team_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="team .* not found"):
            build_persona_plan(
                team="ghost", persona="ayako", teams_root=tmp_path,
            )

    def test_nonexistent_persona_rejected(self, tmp_path: Path) -> None:
        _make_team(tmp_path, "shohoku", ["ayako"])
        with pytest.raises(ValueError, match="persona .* not found"):
            build_persona_plan(
                team="shohoku", persona="ghost", teams_root=tmp_path,
            )

    def test_refuses_last_persona(self, tmp_path: Path) -> None:
        _make_team(tmp_path, "shohoku", ["ayako"])
        with pytest.raises(ValueError, match="only persona"):
            build_persona_plan(
                team="shohoku", persona="ayako", teams_root=tmp_path,
            )

    def test_bridge_fragment_default_no_longer_refuses(
        self, tmp_path: Path,
    ) -> None:
        """The bridge fragment's ``default_persona`` refusal went with
        the bridge (phase 5); only personas.yaml's default refuses."""
        _make_team(
            tmp_path, "shohoku", ["ayako", "sakuragi"],
            with_fragment="default_persona",
            default_persona_value="ayako",
        )
        plan = build_persona_plan(
            team="shohoku", persona="ayako", teams_root=tmp_path,
        )
        assert plan.target_name == "shohoku/ayako"

    def test_happy_path_single_tenant(self, tmp_path: Path) -> None:
        _make_team(tmp_path, "shohoku", ["ayako", "sakuragi"])
        plan = build_persona_plan(
            team="shohoku", persona="sakuragi", teams_root=tmp_path,
        )
        assert plan.kind == "persona"
        assert plan.target_name == "shohoku/sakuragi"
        rm_paths = [r.path for r in plan.removals]
        assert tmp_path / "shohoku" / "personas" / "sakuragi" in rm_paths
        assert tmp_path / "shohoku" / "memories" / "sakuragi" in rm_paths
        # personas.yaml edit is present
        assert len(plan.edits) == 1
        assert "- name: sakuragi" not in plan.edits[0].new_content
        assert plan.service_actions == ()

    def test_happy_path_multi_team(self, tmp_path: Path) -> None:
        _make_team(
            tmp_path, "shohoku", ["ayako", "sakuragi"],
            with_fragment="default_persona",
            default_persona_value="ayako",  # ayako is default, sakuragi is not
        )
        plan = build_persona_plan(
            team="shohoku", persona="sakuragi", teams_root=tmp_path,
        )
        assert plan.kind == "persona"
        # Multi-team adds no new files to dismiss (the fragment stays --
        # only the personas.yaml entry is removed).
        assert any(e.path.name == "personas.yaml" for e in plan.edits)

    def test_persona_without_yaml_entry_skips_edit(
        self, tmp_path: Path
    ) -> None:
        # If somehow the persona dir exists but personas.yaml doesn't
        # list them, the plan should still proceed -- just without an
        # edit. (This shouldn't normally happen, but be defensive.)
        _make_team(tmp_path, "shohoku", ["ayako", "sakuragi"])
        # Remove sakuragi's entry from yaml, leaving only the prompt dir
        yaml_path = tmp_path / "shohoku" / "configs" / "personas.yaml"
        new = _remove_persona_entry_from_yaml(
            yaml_path.read_text(), "sakuragi"
        )
        yaml_path.write_text(new)

        plan = build_persona_plan(
            team="shohoku", persona="sakuragi", teams_root=tmp_path,
        )
        assert plan.edits == ()
        # But the dir is still scheduled for removal
        assert any(
            r.path.name == "sakuragi" for r in plan.removals
        )

    def test_persona_without_memory_dir_omits_memory_removal(
        self, tmp_path: Path
    ) -> None:
        _make_team(tmp_path, "shohoku", ["ayako", "sakuragi"])
        # Wipe sakuragi's memory dir
        import shutil as _shutil
        _shutil.rmtree(tmp_path / "shohoku" / "memories" / "sakuragi")

        plan = build_persona_plan(
            team="shohoku", persona="sakuragi", teams_root=tmp_path,
        )
        mem_in_removals = any(
            r.path.name == "sakuragi"
            and "memory" in r.description
            for r in plan.removals
        )
        assert not mem_in_removals


class TestPersonaPlanNative:
    """ADR 0014: a persona is its agent file and notebook. Dismissing one
    removes ``.claude/agents/<N>.md`` and ``.claude/agent-memory/<N>/``
    (and a ``memory: local`` notebook), lists them in the dry-run, and
    refuses any of them that is a symlink or leads outside the team."""

    def _native(self, team_dir: Path, name: str) -> None:
        agents = team_dir / ".claude" / "agents"
        agents.mkdir(parents=True, exist_ok=True)
        (agents / f"{name}.md").write_text(f"---\nname: {name}\n---\n")
        for folder in ("agent-memory", "agent-memory-local"):
            notebook = team_dir / ".claude" / folder / name
            notebook.mkdir(parents=True)
            (notebook / "MEMORY.md").write_text("# notes\n")

    def test_native_persona_files_are_planned_and_previewed(
        self, tmp_path: Path,
    ) -> None:
        team_dir = _make_team(tmp_path, "shohoku", ["ayako", "sakuragi"])
        self._native(team_dir, "sakuragi")
        plan = build_persona_plan(
            team="shohoku", persona="sakuragi", teams_root=tmp_path)
        rm = [r.path for r in plan.removals]
        assert rm == [
            team_dir / ".claude" / "agents" / "sakuragi.md",
            team_dir / ".claude" / "agent-memory" / "sakuragi",
            team_dir / ".claude" / "agent-memory-local" / "sakuragi",
            team_dir / "personas" / "sakuragi",
            team_dir / "memories" / "sakuragi",
        ]
        preview = render_preview(plan, teams_root=tmp_path)
        assert "shohoku/.claude/agents/sakuragi.md" in preview
        assert "shohoku/.claude/agent-memory/sakuragi" in preview
        assert "persona notebook" in preview

    def test_a_native_only_persona_is_dismissed(self, tmp_path: Path) -> None:
        """No prompt.md, no tiger-memory store: only the native files."""
        team_dir = _make_team(tmp_path, "shohoku", ["ayako"])
        self._native(team_dir, "haruko")
        (team_dir / "configs" / "personas.yaml").write_text(
            (team_dir / "configs" / "personas.yaml").read_text()
            + "  - name: haruko\n")
        plan = build_persona_plan(
            team="shohoku", persona="haruko", teams_root=tmp_path)
        assert [r.path.name for r in plan.removals] == [
            "haruko.md", "haruko", "haruko"]
        assert execute_plan(plan, out=lambda s: None) == 0
        assert not (team_dir / ".claude" / "agents" / "haruko.md").exists()
        assert not (team_dir / ".claude" / "agent-memory" / "haruko").exists()
        assert "haruko" not in (
            team_dir / "configs" / "personas.yaml").read_text()
        assert (team_dir / "personas" / "ayako" / "prompt.md").exists()

    def test_last_native_persona_is_refused(self, tmp_path: Path) -> None:
        team_dir = _make_team(tmp_path, "shohoku", [])
        self._native(team_dir, "ayako")
        with pytest.raises(ValueError, match="only persona"):
            build_persona_plan(
                team="shohoku", persona="ayako", teams_root=tmp_path)

    def test_notebook_linked_outside_the_team_is_refused(
        self, tmp_path: Path,
    ) -> None:
        team_dir = _make_team(tmp_path, "shohoku", ["ayako", "sakuragi"])
        outside = tmp_path / "elsewhere"
        outside.mkdir()
        (outside / "MEMORY.md").write_text("not the team's\n")
        link = team_dir / ".claude" / "agent-memory" / "sakuragi"
        link.parent.mkdir(parents=True)
        link.symlink_to(outside, target_is_directory=True)
        with pytest.raises(ValueError, match="outside team 'shohoku'"):
            build_persona_plan(
                team="shohoku", persona="sakuragi", teams_root=tmp_path)
        assert (outside / "MEMORY.md").exists()

    def test_notebook_folder_linked_away_is_refused(
        self, tmp_path: Path,
    ) -> None:
        """A parent folder that leads out (agent-memory itself linked to a
        shared drive) is outside too, though the last part is no link."""
        team_dir = _make_team(tmp_path, "shohoku", ["ayako", "sakuragi"])
        shared = tmp_path / "shared"
        (shared / "sakuragi").mkdir(parents=True)
        (team_dir / ".claude").mkdir()
        (team_dir / ".claude" / "agent-memory").symlink_to(
            shared, target_is_directory=True)
        with pytest.raises(ValueError, match="leads outside"):
            build_persona_plan(
                team="shohoku", persona="sakuragi", teams_root=tmp_path)

    def test_a_linked_parent_inside_the_team_is_refused(
        self, tmp_path: Path,
    ) -> None:
        """X-1: agent-memory-local -> agent-memory/ayako keeps sakuragi's
        local notebook path inside the team while it is really a folder of
        ayako's: removing it would delete another persona's notes."""
        team_dir = _make_team(tmp_path, "shohoku", ["ayako", "sakuragi"])
        theirs = team_dir / ".claude" / "agent-memory" / "ayako" / "sakuragi"
        theirs.mkdir(parents=True)
        (theirs / "MEMORY.md").write_text("ayako's own folder\n")
        (team_dir / ".claude" / "agent-memory-local").symlink_to(
            team_dir / ".claude" / "agent-memory" / "ayako",
            target_is_directory=True)
        with pytest.raises(ValueError, match="sits under one"):
            build_persona_plan(
                team="shohoku", persona="sakuragi", teams_root=tmp_path)
        assert (theirs / "MEMORY.md").exists()

    def test_plainly_inside(self, tmp_path: Path) -> None:
        from tigerharness.dismiss import _plainly_inside
        team = tmp_path / "t"
        (team / "a").mkdir(parents=True)
        assert _plainly_inside(team / "a", team)
        assert not _plainly_inside(tmp_path / "elsewhere", team)
        (team / "loop").symlink_to(team / "loop")
        assert not _plainly_inside(team / "loop", team)

    def test_a_path_that_cannot_be_resolved_is_refused(
        self, tmp_path: Path, monkeypatch,
    ) -> None:
        from tigerharness.dismiss import _plainly_inside
        team = tmp_path / "t"
        (team / "a").mkdir(parents=True)

        def denied(self, strict=False):
            raise PermissionError(13, "denied")

        monkeypatch.setattr(Path, "resolve", denied)
        assert not _plainly_inside(team / "a", team)

    def test_agent_file_symlink_is_refused_even_inside(
        self, tmp_path: Path,
    ) -> None:
        team_dir = _make_team(tmp_path, "shohoku", ["ayako", "sakuragi"])
        agents = team_dir / ".claude" / "agents"
        agents.mkdir(parents=True)
        (agents / "sakuragi.md").symlink_to(
            team_dir / "personas" / "sakuragi" / "prompt.md")
        with pytest.raises(ValueError, match="is a symlink"):
            build_persona_plan(
                team="shohoku", persona="sakuragi", teams_root=tmp_path)

    @pytest.mark.parametrize("folder", ["agent-memory", "agent-memory-local"])
    def test_auto_memory_on_the_dismissed_notebook_is_named(
        self, tmp_path: Path, folder: str,
    ) -> None:
        """The default moved to ayako, but this machine's settings still
        load sakuragi's notebook, which the dismissal removes."""
        import json as _json
        team_dir = _make_team(tmp_path, "shohoku", ["ayako", "sakuragi"])
        self._native(team_dir, "sakuragi")
        yaml_path = team_dir / "configs" / "personas.yaml"
        yaml_path.write_text("default_persona: ayako\n" + yaml_path.read_text())
        (team_dir / ".claude" / "settings.local.json").write_text(_json.dumps(
            {"autoMemoryDirectory": str(team_dir / ".claude" / folder
                                        / "sakuragi")}))
        plan = build_persona_plan(
            team="shohoku", persona="sakuragi", teams_root=tmp_path)
        assert (
            ".claude/settings.local.json points autoMemoryDirectory at "
            "sakuragi's notebook, which this removes. Point it at the "
            "default persona's notebook, "
            f"{team_dir / '.claude' / 'agent-memory' / 'ayako'} (or delete "
            "the key and run `tigerharness init --refresh`, which sets it)."
        ) in plan.manual_reminders
        settings = team_dir / ".claude" / "settings.local.json"
        before = settings.read_bytes()
        assert execute_plan(plan, out=lambda s: None) == 0
        assert settings.read_bytes() == before  # named, never edited

    def test_auto_memory_without_a_default_says_so_plainly(
        self, tmp_path: Path, monkeypatch,
    ) -> None:
        import json as _json
        from tigerharness import dismiss as dismiss_mod
        team_dir = _make_team(tmp_path, "shohoku", ["ayako", "sakuragi"])
        (team_dir / ".claude").mkdir()
        (team_dir / ".claude" / "settings.local.json").write_text(_json.dumps(
            {"autoMemoryDirectory": str(team_dir / ".claude"
                                        / "agent-memory" / "sakuragi")}))
        note = dismiss_mod._auto_memory_reminder(team_dir, "sakuragi")
        assert "Point it at the default persona's notebook (or delete" in note

    @pytest.mark.parametrize("text", [
        None, "{oops", "[]", '{"autoMemoryDirectory": 5}',
        '{"autoMemoryDirectory": "relative/sakuragi"}',
        '{"autoMemoryDirectory": "/elsewhere/sakuragi"}',
    ])
    def test_auto_memory_elsewhere_draws_no_note(
        self, tmp_path: Path, text: str | None,
    ) -> None:
        from tigerharness import dismiss as dismiss_mod
        team_dir = _make_team(tmp_path, "shohoku", ["ayako", "sakuragi"])
        if text is not None:
            (team_dir / ".claude").mkdir()
            (team_dir / ".claude" / "settings.local.json").write_text(text)
        assert dismiss_mod._auto_memory_reminder(team_dir, "sakuragi") == ""

    def test_not_found_names_both_files(self, tmp_path: Path) -> None:
        _make_team(tmp_path, "shohoku", ["ayako"])
        with pytest.raises(ValueError, match=r"agents/ghost\.md or "):
            build_persona_plan(
                team="shohoku", persona="ghost", teams_root=tmp_path)


# ---------------------------------------------------------------------------
# render_preview
# ---------------------------------------------------------------------------

class TestPersonaPlanGapAudit:
    """T5 gap-audit patches: journal-default refusal (P5), dangling
    compile_personas reminder (P6), zombie active-task reminder (P7),
    prose-curation reminder (P10)."""

    def _add_journal_default(self, team_dir: Path, name: str) -> None:
        yaml_path = team_dir / "configs" / "personas.yaml"
        yaml_path.write_text(
            f"default_persona: {name}\n" + yaml_path.read_text()
        )

    def test_refuses_journal_default_persona(self, tmp_path: Path) -> None:
        team_dir = _make_team(tmp_path, "tigers", ["ayako", "anzai"])
        self._add_journal_default(team_dir, "ayako")
        with pytest.raises(ValueError, match="default_persona"):
            build_persona_plan(
                team="tigers", persona="ayako", teams_root=tmp_path,
            )

    def test_non_default_persona_still_dismissible(
        self, tmp_path: Path,
    ) -> None:
        team_dir = _make_team(tmp_path, "tigers", ["ayako", "anzai"])
        self._add_journal_default(team_dir, "ayako")
        plan = build_persona_plan(
            team="tigers", persona="anzai", teams_root=tmp_path,
        )
        assert plan.kind == "persona"

    def test_missing_journal_default_key_is_fine(
        self, tmp_path: Path,
    ) -> None:
        _make_team(tmp_path, "tigers", ["ayako", "anzai"])
        plan = build_persona_plan(
            team="tigers", persona="anzai", teams_root=tmp_path,
        )
        assert plan.kind == "persona"

    def test_active_task_assignment_reminds(self, tmp_path: Path) -> None:
        team_dir = _make_team(tmp_path, "tigers", ["ayako", "anzai"])
        tdir = team_dir / "journal" / "active" / "20260611-x-abc"
        tdir.mkdir(parents=True)
        (tdir / "status.json").write_text(
            '{"persona": "anzai", "state": "pending"}'
        )
        # Malformed sibling is skipped, not fatal.
        bad = team_dir / "journal" / "active" / "20260611-bad-def"
        bad.mkdir(parents=True)
        (bad / "status.json").write_text("{not json")
        plan = build_persona_plan(
            team="tigers", persona="anzai", teams_root=tmp_path,
        )
        assert any("20260611-x-abc" in r for r in plan.manual_reminders)

    def test_active_task_other_persona_not_listed(
        self, tmp_path: Path,
    ) -> None:
        # The non-matching valid-status loop branch.
        team_dir = _make_team(tmp_path, "tigers", ["ayako", "anzai"])
        tdir = team_dir / "journal" / "active" / "20260611-y-zzz"
        tdir.mkdir(parents=True)
        (tdir / "status.json").write_text(
            '{"persona": "ayako", "state": "pending"}'
        )
        plan = build_persona_plan(
            team="tigers", persona="anzai", teams_root=tmp_path,
        )
        assert not any(
            "journal/active" in r for r in plan.manual_reminders
        )

    def test_no_journal_dir_no_task_reminder(self, tmp_path: Path) -> None:
        _make_team(tmp_path, "tigers", ["ayako", "anzai"])
        plan = build_persona_plan(
            team="tigers", persona="anzai", teams_root=tmp_path,
        )
        assert not any(
            "journal/active" in r for r in plan.manual_reminders
        )

    def test_prose_reminder_only_when_docs_exist(
        self, tmp_path: Path,
    ) -> None:
        team_dir = _make_team(tmp_path, "tigers", ["ayako", "anzai"])
        plan = build_persona_plan(
            team="tigers", persona="anzai", teams_root=tmp_path,
        )
        assert not any(
            "Prose mentions" in r for r in plan.manual_reminders
        )
        (team_dir / "knowledge").mkdir()
        plan = build_persona_plan(
            team="tigers", persona="anzai", teams_root=tmp_path,
        )
        assert any("Prose mentions" in r for r in plan.manual_reminders)


class TestTeamPlanXdgJournalReminder:
    """T8: a global/XDG journal root gets a shared-state reminder on
    team dismissal; absent root stays silent."""

    def test_existing_xdg_root_reminds(
        self, tmp_path: Path, monkeypatch,
    ) -> None:
        xdg = tmp_path / "xdg-state"
        (xdg / "tigerharness-journal").mkdir(parents=True)
        monkeypatch.setenv("XDG_STATE_HOME", str(xdg))
        _make_team(tmp_path, "tigers", ["ayako"])
        plan = build_team_plan(
            team="tigers", teams_root=tmp_path, home=tmp_path,
        )
        assert any(
            "global journal root" in r for r in plan.manual_reminders
        )

    def test_absent_xdg_root_silent(
        self, tmp_path: Path, monkeypatch,
    ) -> None:
        # Isolate every input to default_journal_root() so "absent" is
        # genuinely absent -- it reads the real environment AND the real cwd
        # (not home=). Env alone is insufficient: priority #2 resolves to
        # <cwd>/journal when cwd is a team dir, so a sibling test that leaves
        # cwd inside a team root makes this one false-fail in the full suite.
        monkeypatch.delenv("TIGERHARNESS_JOURNAL_DIR", raising=False)
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
        monkeypatch.chdir(tmp_path)
        _make_team(tmp_path, "tigers", ["ayako"])
        plan = build_team_plan(
            team="tigers", teams_root=tmp_path, home=tmp_path,
        )
        assert not any(
            "global journal root" in r for r in plan.manual_reminders
        )


class TestRenderPreview:
    def test_empty_plan_still_renders(self) -> None:
        plan = DismissPlan(
            kind="team", target_name="x",
            removals=(), edits=(), service_actions=(),
            manual_reminders=(),
        )
        out = render_preview(plan)
        assert "(none)" in out
        assert "IRREVERSIBLE" in out

    def test_full_plan_renders_all_sections(self) -> None:
        plan = DismissPlan(
            kind="team", target_name="shohoku",
            removals=(FileRemoval(Path("/a/b"), "team dir"),),
            edits=(FileEdit(Path("/a/c"), "edit foo", "new"),),
            service_actions=(
                ServiceAction("daemon_reload", "", "reload"),
            ),
            manual_reminders=("delete the slack app",),
        )
        out = render_preview(plan)
        assert "REMOVE" in out
        assert "/a/b" in out
        assert "EDIT" in out
        assert "/a/c" in out
        assert "Systemd actions" in out
        assert "reload" in out
        assert "Out of scope" in out
        assert "delete the slack app" in out


# ---------------------------------------------------------------------------
# execute_plan
# ---------------------------------------------------------------------------

class _SubprocessRecorder:
    """Stand-in for subprocess.run that just records calls."""
    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.kwargs: list[dict] = []

    def __call__(self, args, **kwargs):
        self.calls.append(list(args))
        self.kwargs.append(kwargs)
        return subprocess.CompletedProcess(args, 0)


class TestExecutePlan:
    def test_removes_dir_recursively(self, tmp_path: Path) -> None:
        target = tmp_path / "victim"
        (target / "nested").mkdir(parents=True)
        (target / "nested" / "file.txt").write_text("x")
        plan = DismissPlan(
            kind="team", target_name="victim",
            removals=(FileRemoval(target, "team dir"),),
            edits=(), service_actions=(), manual_reminders=(),
        )
        out_log: list[str] = []
        errs = execute_plan(plan, out=out_log.append)
        assert errs == 0
        assert not target.exists()
        assert any("removed" in line for line in out_log)

    def test_removes_file(self, tmp_path: Path) -> None:
        f = tmp_path / "file.txt"
        f.write_text("x")
        plan = DismissPlan(
            kind="team", target_name="x",
            removals=(FileRemoval(f, "file"),),
            edits=(), service_actions=(), manual_reminders=(),
        )
        assert execute_plan(plan, out=lambda _s: None) == 0
        assert not f.exists()

    def test_silently_skips_missing_paths(self, tmp_path: Path) -> None:
        plan = DismissPlan(
            kind="team", target_name="x",
            removals=(FileRemoval(tmp_path / "absent", "missing"),),
            edits=(), service_actions=(), manual_reminders=(),
        )
        assert execute_plan(plan, out=lambda _s: None) == 0

    def test_edits_files_in_place(self, tmp_path: Path) -> None:
        f = tmp_path / "thing.yaml"
        f.write_text("old\n")
        plan = DismissPlan(
            kind="team", target_name="x",
            removals=(),
            edits=(FileEdit(f, "rewrite", "new\n"),),
            service_actions=(), manual_reminders=(),
        )
        assert execute_plan(plan, out=lambda _s: None) == 0
        assert f.read_text() == "new\n"

    def test_edit_skipped_if_path_absent(self, tmp_path: Path) -> None:
        plan = DismissPlan(
            kind="team", target_name="x",
            removals=(),
            edits=(FileEdit(tmp_path / "no", "x", "y"),),
            service_actions=(), manual_reminders=(),
        )
        assert execute_plan(plan, out=lambda _s: None) == 0

    def test_systemd_actions_emit_expected_subprocess_calls(
        self, tmp_path: Path
    ) -> None:
        unit_file = tmp_path / "slack-bridge-multi.service"
        unit_file.write_text("[Unit]\n")
        plan = DismissPlan(
            kind="team", target_name="x",
            removals=(),
            edits=(),
            service_actions=(
                ServiceAction(
                    "stop_disable_unit",
                    "slack-bridge-multi.service",
                    "stop & disable",
                ),
                ServiceAction(
                    "remove_unit_file",
                    str(unit_file),
                    "rm unit",
                ),
                ServiceAction(
                    "daemon_reload", "", "reload",
                ),
            ),
            manual_reminders=(),
        )
        recorder = _SubprocessRecorder()
        out_log: list[str] = []
        errs = execute_plan(
            plan, run_subprocess=recorder, out=out_log.append,
        )
        assert errs == 0
        assert not unit_file.exists()
        # stop + disable + daemon-reload = 3 subprocess calls. Stop is
        # blocking now (no --no-block) so that the upcoming state-dir
        # rmtree doesn't race a still-draining bridge.
        assert len(recorder.calls) == 3
        assert "stop" in recorder.calls[0]
        assert "--no-block" not in recorder.calls[0]
        assert "disable" in recorder.calls[1]
        assert "daemon-reload" in recorder.calls[2]

    def test_remove_unit_file_skips_when_already_gone(
        self, tmp_path: Path
    ) -> None:
        # A previous run (or external cleanup) may have removed the unit
        # file already. Replaying the action should be a no-op, not an
        # error.
        plan = DismissPlan(
            kind="team", target_name="x",
            removals=(), edits=(),
            service_actions=(
                ServiceAction(
                    "remove_unit_file",
                    str(tmp_path / "already-gone.service"),
                    "rm unit",
                ),
            ),
            manual_reminders=(),
        )
        out_log: list[str] = []
        errs = execute_plan(
            plan,
            run_subprocess=_SubprocessRecorder(),
            out=out_log.append,
        )
        assert errs == 0
        # No "removed ..." line printed, because the file wasn't there.
        assert not any("removed" in m for m in out_log)

    def test_unknown_service_kind_counts_as_error(self) -> None:
        plan = DismissPlan(
            kind="team", target_name="x",
            removals=(), edits=(),
            service_actions=(
                ServiceAction("totally_invented", "x", "?"),
            ),
            manual_reminders=(),
        )
        err_log: list[str] = []
        errs = execute_plan(
            plan,
            run_subprocess=_SubprocessRecorder(),
            out=lambda _s: None,
            err=err_log.append,
        )
        assert errs == 1
        assert any("unknown" in m for m in err_log)

    @pytest.mark.parametrize("fails", ["stop", "disable", "daemon-reload"])
    def test_systemctl_that_fails_is_not_called_done(self, fails: str) -> None:
        calls: list[str] = []

        def systemctl(args, **_kwargs):
            calls.append(args[2])
            return subprocess.CompletedProcess(args, 5 * (args[2] == fails))

        plan = DismissPlan(
            kind="team", target_name="x",
            removals=(), edits=(),
            service_actions=(
                ServiceAction("stop_disable_unit", "x.service", "stop"),
                ServiceAction("daemon_reload", "", "reload"),
            ),
            manual_reminders=(),
        )
        out_log: list[str] = []
        err_log: list[str] = []
        errs = execute_plan(plan, run_subprocess=systemctl,
                            out=out_log.append, err=err_log.append)
        assert calls == ["stop", "disable", "daemon-reload"]
        assert errs == len(err_log) == len(out_log) == 1
        # quiet: a unit another one starts makes `disable` explain itself
        # for 14 lines
        unit = {"stop": " x.service", "disable": " --quiet x.service",
                "daemon-reload": ""}[fails]
        assert err_log[0] == (
            f"  error: systemctl --user {fails}{unit} failed (exit 5)")
        assert ("stopped & disabled" in out_log[0]) == (fails == "daemon-reload")

    def test_oserror_during_service_action_counted(self, tmp_path: Path) -> None:
        def raising(*_args, **_kwargs):
            raise OSError("simulated systemctl failure")

        plan = DismissPlan(
            kind="team", target_name="x",
            removals=(), edits=(),
            service_actions=(
                ServiceAction(
                    "stop_disable_unit",
                    "slack-bridge-multi.service",
                    "stop & disable",
                ),
            ),
            manual_reminders=(),
        )
        err_log: list[str] = []
        errs = execute_plan(
            plan,
            run_subprocess=raising,
            out=lambda _s: None,
            err=err_log.append,
        )
        assert errs == 1
        assert any("simulated" in m for m in err_log)

    def test_oserror_during_edit_counted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Atomic edit goes tmp.write_text -> os.replace. Simulate the
        # rename step failing (e.g. permission denied on the target).
        f = tmp_path / "x.yaml"
        f.write_text("old\n")

        def raising_replace(*_args, **_kwargs):
            raise OSError("denied")

        monkeypatch.setattr(
            "tigerharness.dismiss.os.replace", raising_replace,
        )
        plan = DismissPlan(
            kind="team", target_name="x",
            removals=(),
            edits=(FileEdit(f, "rewrite", "new\n"),),
            service_actions=(), manual_reminders=(),
        )
        err_log: list[str] = []
        errs = execute_plan(
            plan, out=lambda _s: None, err=err_log.append,
        )
        assert errs == 1
        assert any("denied" in m for m in err_log)

    def test_oserror_during_removal_counted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        f = tmp_path / "x.txt"
        f.write_text("z")

        def raising_unlink(self, *_args, **_kwargs):
            raise OSError("eperm")

        monkeypatch.setattr(Path, "unlink", raising_unlink)
        plan = DismissPlan(
            kind="team", target_name="x",
            removals=(FileRemoval(f, "x"),),
            edits=(), service_actions=(), manual_reminders=(),
        )
        err_log: list[str] = []
        errs = execute_plan(
            plan, out=lambda _s: None, err=err_log.append,
        )
        assert errs == 1
        assert any("eperm" in m for m in err_log)


# ---------------------------------------------------------------------------
# _prompt_yes_no
# ---------------------------------------------------------------------------

class TestPromptYesNo:
    def test_empty_returns_default_false(self) -> None:
        q = _InputQueue([""])
        assert _prompt_yes_no("ok?", default=False, input_fn=q) is False

    def test_empty_returns_default_true(self) -> None:
        q = _InputQueue([""])
        assert _prompt_yes_no("ok?", default=True, input_fn=q) is True

    def test_yes_variants(self) -> None:
        assert _prompt_yes_no(
            "?", default=False, input_fn=_InputQueue(["y"]),
        ) is True
        assert _prompt_yes_no(
            "?", default=False, input_fn=_InputQueue(["yes"]),
        ) is True
        assert _prompt_yes_no(
            "?", default=False, input_fn=_InputQueue(["YES"]),
        ) is True

    def test_no_variants(self) -> None:
        assert _prompt_yes_no(
            "?", default=True, input_fn=_InputQueue(["n"]),
        ) is False
        assert _prompt_yes_no(
            "?", default=True, input_fn=_InputQueue(["no"]),
        ) is False

    def test_invalid_then_valid_retries(self) -> None:
        q = _InputQueue(["maybe", "huh", "y"])
        out_log: list[str] = []
        assert _prompt_yes_no(
            "?", default=False, input_fn=q, out=out_log.append,
        ) is True
        assert any("'y'" in m for m in out_log)


# ---------------------------------------------------------------------------
# _pick_target
# ---------------------------------------------------------------------------

class TestPickTarget:
    def test_no_teams_raises(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="no teams"):
            _pick_target(tmp_path, input_fn=_InputQueue([]))

    def test_flat_layout_refused(self, tmp_path: Path) -> None:
        # teams_root IS itself a team
        (tmp_path / "configs").mkdir()
        (tmp_path / "configs" / "personas.yaml").write_text(
            "personas: []\n"
        )
        with pytest.raises(ValueError, match="itself a team"):
            _pick_target(tmp_path, input_fn=_InputQueue([]))

    def test_pick_team(self, tmp_path: Path) -> None:
        # Single-team auto-skip: no Team prompt fires.
        _make_team(tmp_path, "shohoku", ["ayako"])
        q = _InputQueue(["1"])
        kind, team, persona = _pick_target(
            tmp_path, input_fn=q, out=lambda _s: None,
        )
        assert (kind, team, persona) == ("team", "shohoku", None)

    def test_pick_persona(self, tmp_path: Path) -> None:
        # Single-team auto-skip: queue is kind, persona.
        _make_team(tmp_path, "shohoku", ["ayako", "sakuragi"])
        q = _InputQueue(["2", "2"])
        kind, team, persona = _pick_target(
            tmp_path, input_fn=q, out=lambda _s: None,
        )
        assert (kind, team, persona) == ("persona", "shohoku", "sakuragi")

    def test_invalid_kind_retries(self, tmp_path: Path) -> None:
        _make_team(tmp_path, "shohoku", ["ayako"])
        q = _InputQueue(["9", "wat", "1"])
        out_log: list[str] = []
        kind, *_ = _pick_target(
            tmp_path, input_fn=q, out=out_log.append,
        )
        assert kind == "team"
        assert any("1 or 2" in m for m in out_log)

    def test_invalid_team_selection_retries(self, tmp_path: Path) -> None:
        # 2+ teams needed -- single-team case auto-skips the prompt.
        _make_team(tmp_path, "shohoku", ["ayako"])
        _make_team(tmp_path, "tigers", ["sai"])
        q = _InputQueue(["1", "99", "x", "1"])
        out_log: list[str] = []
        _pick_target(tmp_path, input_fn=q, out=out_log.append)
        assert any("number 1-2" in m for m in out_log)

    def test_invalid_persona_selection_retries(self, tmp_path: Path) -> None:
        _make_team(tmp_path, "shohoku", ["ayako", "sakuragi"])
        # Single-team auto-skips team prompt -> queue is kind + bad
        # persona inputs + valid persona idx.
        q = _InputQueue(["2", "99", "blah", "1"])
        out_log: list[str] = []
        _pick_target(tmp_path, input_fn=q, out=out_log.append)
        assert any("number 1-2" in m for m in out_log)

    def test_team_with_no_personas_for_persona_dismiss(
        self, tmp_path: Path
    ) -> None:
        # Hand-build a team with personas.yaml but no persona prompt dirs
        team_dir = tmp_path / "shell"
        (team_dir / "configs").mkdir(parents=True)
        (team_dir / "configs" / "personas.yaml").write_text(
            "personas: []\n"
        )
        # Single-team auto-skip: queue is just the kind selection.
        q = _InputQueue(["2"])
        with pytest.raises(ValueError, match="no personas"):
            _pick_target(tmp_path, input_fn=q, out=lambda _s: None)


# ---------------------------------------------------------------------------
# main() CLI flow
# ---------------------------------------------------------------------------

class TestMainCli:
    def _patch_main_io(
        self,
        monkeypatch: pytest.MonkeyPatch,
        answers: list[str],
        subprocess_recorder: _SubprocessRecorder | None = None,
    ) -> _InputQueue:
        q = _InputQueue(answers)
        monkeypatch.setattr("builtins.input", q)
        if subprocess_recorder is not None:
            monkeypatch.setattr(
                "tigerharness.dismiss.subprocess.run",
                subprocess_recorder,
            )
        return q

    def test_dry_run_exits_zero_without_changes(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _make_team(tmp_path, "shohoku", ["ayako"])
        self._patch_main_io(monkeypatch, ["1"])
        rc = dismiss_main(["--dir", str(tmp_path), "--dry-run"])
        captured = capsys.readouterr()
        assert rc == 0
        assert "dry-run" in captured.out
        # Team dir still exists
        assert (tmp_path / "shohoku").exists()

    def test_full_team_dismiss_happy_path(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))
        _make_team(tmp_path, "shohoku", ["ayako"], with_slack_env=True)

        # picker=team (auto-skip team prompt), backup=y, type-name=shohoku
        self._patch_main_io(
            monkeypatch, ["1", "y", "shohoku"],
            subprocess_recorder=_SubprocessRecorder(),
        )
        rc = dismiss_main(["--dir", str(tmp_path)])
        assert rc == 0
        assert not (tmp_path / "shohoku").exists()
        out = capsys.readouterr().out
        assert "done." in out
        assert "Remaining manual steps" in out

    def test_persona_dismiss_happy_path(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _make_team(tmp_path, "shohoku", ["ayako", "sakuragi"])
        # 2=persona-kind, (auto-skip team), 2=sakuragi, backup=y, type-name
        self._patch_main_io(
            monkeypatch, ["2", "2", "y", "shohoku/sakuragi"],
        )
        rc = dismiss_main(["--dir", str(tmp_path)])
        assert rc == 0
        assert not (tmp_path / "shohoku" / "personas" / "sakuragi").exists()
        assert not (tmp_path / "shohoku" / "memories" / "sakuragi").exists()
        yaml = (tmp_path / "shohoku" / "configs" / "personas.yaml").read_text()
        assert "sakuragi" not in yaml
        # ayako survives
        assert (tmp_path / "shohoku" / "personas" / "ayako").exists()

    def test_backup_no_aborts(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _make_team(tmp_path, "shohoku", ["ayako"])
        self._patch_main_io(monkeypatch, ["1", "n"])
        rc = dismiss_main(["--dir", str(tmp_path)])
        assert rc == 1
        out = capsys.readouterr().out
        assert "back up first" in out
        # Nothing deleted
        assert (tmp_path / "shohoku").exists()

    def test_typed_name_mismatch_aborts(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _make_team(tmp_path, "shohoku", ["ayako"])
        self._patch_main_io(monkeypatch, ["1", "y", "wrong"])
        rc = dismiss_main(["--dir", str(tmp_path)])
        assert rc == 1
        err = capsys.readouterr().err
        assert "expected" in err
        assert (tmp_path / "shohoku").exists()

    def test_value_error_in_planning_exits_one(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # No teams = ValueError from _pick_target
        self._patch_main_io(monkeypatch, [])
        rc = dismiss_main(["--dir", str(tmp_path)])
        assert rc == 1
        err = capsys.readouterr().err
        assert "no teams" in err

    def test_eof_during_picker_returns_130(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _make_team(tmp_path, "shohoku", ["ayako"])

        def raising_input(_prompt=""):
            raise EOFError

        monkeypatch.setattr("builtins.input", raising_input)
        rc = dismiss_main(["--dir", str(tmp_path)])
        assert rc == 130
        assert "aborted" in capsys.readouterr().err

    def test_eof_during_confirm_returns_130(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _make_team(tmp_path, "shohoku", ["ayako"])
        # picker answer (kind, then auto-skip team), then EOFError on backup
        answers = iter(["1"])

        def fake_input(_prompt=""):
            try:
                return next(answers)
            except StopIteration:
                raise EOFError

        monkeypatch.setattr("builtins.input", fake_input)
        rc = dismiss_main(["--dir", str(tmp_path)])
        assert rc == 130

    def test_execute_errors_propagate_as_exit_one(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _make_team(tmp_path, "shohoku", ["ayako"])
        self._patch_main_io(monkeypatch, ["1", "y", "shohoku"])

        def raising_rmtree(*_args, **_kwargs):
            raise OSError("simulated rmtree failure")

        monkeypatch.setattr(
            "tigerharness.dismiss.shutil.rmtree", raising_rmtree,
        )
        rc = dismiss_main(["--dir", str(tmp_path)])
        assert rc == 1
        err = capsys.readouterr().err
        assert "simulated" in err
        assert "completed with 1 error" in err

    def test_main_with_no_manual_reminders_omits_section(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # Persona dismiss has no manual reminders
        _make_team(tmp_path, "shohoku", ["ayako", "sakuragi"])
        self._patch_main_io(
            monkeypatch,
            ["2", "2", "y", "shohoku/sakuragi"],
        )
        rc = dismiss_main(["--dir", str(tmp_path)])
        out = capsys.readouterr().out
        assert rc == 0
        assert "Remaining manual steps" not in out


# ---------------------------------------------------------------------------
# Module entrypoint
# ---------------------------------------------------------------------------

def test_module_main_entrypoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise the `if __name__ == "__main__"` line by importing the
    module under that guard."""
    import runpy
    _make_team(tmp_path, "shohoku", ["ayako"])
    monkeypatch.setattr("sys.argv", [
        "tigerharness-dismiss", "--dir", str(tmp_path), "--dry-run",
    ])
    monkeypatch.setattr("builtins.input", _InputQueue(["1"]))
    with pytest.raises(SystemExit) as exc_info:
        runpy.run_module("tigerharness.dismiss", run_name="__main__")
    assert exc_info.value.code == 0


# ---------------------------------------------------------------------------
# CLI top-level dispatch
# ---------------------------------------------------------------------------

def test_top_level_cli_dispatches_dismiss(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from tigerharness.cli import main as cli_main
    _make_team(tmp_path, "shohoku", ["ayako"])
    monkeypatch.setattr("builtins.input", _InputQueue(["1"]))
    rc = cli_main(["dismiss", "--dir", str(tmp_path), "--dry-run"])
    assert rc == 0
    assert "Dismiss plan" in capsys.readouterr().out


def test_top_level_cli_usage_lists_dismiss(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from tigerharness.cli import main as cli_main
    rc = cli_main([])
    assert rc == 0
    out = capsys.readouterr().out
    assert "dismiss" in out


# ===========================================================================
# Critique-round fixes: B1, B2, B3, P1, P2, N1, N2, N3
# ===========================================================================

# ---------------------------------------------------------------------------
# B1 -- _has_persona_entry (whitespace-tolerant detection)
# ---------------------------------------------------------------------------

class TestHasPersonaEntry:
    def test_canonical_format(self) -> None:
        text = "personas:\n  - name: ayako\n    cwd: ..\n"
        assert _has_persona_entry(text, "ayako") is True

    def test_double_space_after_colon(self) -> None:
        # User hand-edited to "- name:  ayako" -- previously missed.
        text = "personas:\n  - name:  ayako\n    cwd: ..\n"
        assert _has_persona_entry(text, "ayako") is True

    def test_absent_persona_returns_false(self) -> None:
        text = "personas:\n  - name: ayako\n"
        assert _has_persona_entry(text, "sakuragi") is False

    def test_substring_match_does_not_count(self) -> None:
        # "ayako_extra" must not match "ayako"
        text = "personas:\n  - name: ayako_extra\n"
        assert _has_persona_entry(text, "ayako") is False

    def test_b1_persona_plan_includes_edit_for_double_spaced_entry(
        self, tmp_path: Path
    ) -> None:
        # End-to-end regression: the planning step must produce an edit
        # even when the user's personas.yaml has off-canonical whitespace.
        _make_team(tmp_path, "shohoku", ["ayako", "sakuragi"])
        yaml_path = tmp_path / "shohoku" / "configs" / "personas.yaml"
        text = yaml_path.read_text().replace(
            "  - name: sakuragi\n", "  - name:  sakuragi\n",
        )
        yaml_path.write_text(text)
        plan = build_persona_plan(
            team="shohoku", persona="sakuragi", teams_root=tmp_path,
        )
        assert plan.edits, (
            "expected an edit for a present-but-double-spaced entry"
        )
        assert "sakuragi" not in plan.edits[0].new_content


# ---------------------------------------------------------------------------
# B2 -- a state_dir from a user-edited file is never deleted
# ---------------------------------------------------------------------------

class TestPlanRefusesUnsafeStateDir:
    def test_unsafe_state_dir_skipped_with_reminder(
        self, tmp_path: Path
    ) -> None:
        # state_dir points OUTSIDE the canonical location and doesn't
        # carry the team name. dismiss deletes no bridge state now, so
        # this one is only named.
        rogue = tmp_path / "elsewhere" / "important-stuff"
        rogue.mkdir(parents=True)
        (rogue / "data").write_text("x")
        _make_team(
            tmp_path, "shohoku", ["ayako"],
            with_slack_env=True,
            with_fragment="default_persona",
            fragment_state_dir=str(rogue),
        )
        plan = build_team_plan(
            team="shohoku", teams_root=tmp_path,
            home=tmp_path / "home",
        )
        rm_paths = [r.path for r in plan.removals]
        assert rogue not in rm_paths
        assert any(
            f"its state for this team at {rogue}" in r
            for r in plan.manual_reminders
        )


# ---------------------------------------------------------------------------
# B3 -- _read_env_files_from_unit + plan integration
# ---------------------------------------------------------------------------

class TestOwnershipHelpers:
    """_resolves_inside + _read_bridges_config_from_env -- the
    content-based ownership signals behind the root-containment fix."""

    def test_resolves_inside_none_and_outside(self, tmp_path: Path) -> None:
        root = tmp_path / "root"
        root.mkdir()
        assert dismiss_mod._resolves_inside(None, root) is False
        assert dismiss_mod._resolves_inside(root / "x.env", root) is True
        assert dismiss_mod._resolves_inside(tmp_path / "y.env", root) is False

    def test_resolves_inside_oserror_counts_as_outside(
        self, tmp_path: Path, monkeypatch,
    ) -> None:
        root = tmp_path / "root"
        root.mkdir()
        target = root / "x.env"
        real_resolve = Path.resolve

        def flaky_resolve(self, *a, **k):
            if self.name == "x.env":
                raise OSError("loop")
            return real_resolve(self, *a, **k)

        monkeypatch.setattr(Path, "resolve", flaky_resolve)
        assert dismiss_mod._resolves_inside(target, root) is False

    def test_read_bridges_config_skips_comments_and_empty(
        self, tmp_path: Path,
    ) -> None:
        env = tmp_path / "a.env"
        env.write_text(
            "# a comment\n"
            "TIGERHARNESS_BRIDGES_CONFIG=\n"   # empty value -> keep looking
            "TIGERHARNESS_BRIDGES_CONFIG='/x/y.yaml'\n"
        )
        assert dismiss_mod._read_bridges_config_from_env(env, None) == Path("/x/y.yaml")

    def test_read_bridges_config_absent_or_unreadable(
        self, tmp_path: Path,
    ) -> None:
        missing = tmp_path / "missing.env"
        assert dismiss_mod._read_bridges_config_from_env(missing, None) is None
        other = tmp_path / "other.env"
        other.write_text("SOMETHING_ELSE=1\n")
        assert dismiss_mod._read_bridges_config_from_env(other, None) is None


    def test_relative_bridges_config_resolves_against_working_dir(
        self, tmp_path: Path,
    ) -> None:
        """The real tiger-teams ``multi-bridge.env`` names its config
        relative to the bridge's cwd; with no WorkingDirectory there is no
        such cwd, so the value names nothing."""
        env = tmp_path / "multi-bridge.env"
        env.write_text("TIGERHARNESS_BRIDGES_CONFIG=slack-bridge.yaml\n")
        workdir = tmp_path / "root"
        assert dismiss_mod._read_bridges_config_from_env(env, workdir) == (
            workdir / "slack-bridge.yaml")
        assert dismiss_mod._read_bridges_config_from_env(env, None) is None


class TestReadEnvFilesFromUnit:
    def test_returns_empty_when_unit_missing(self, tmp_path: Path) -> None:
        assert _read_env_files_from_unit(tmp_path / "no.service") == []

    def test_reads_single_environment_file(self, tmp_path: Path) -> None:
        unit = tmp_path / "x.service"
        unit.write_text(
            "[Unit]\nDescription=x\n"
            "[Service]\nEnvironmentFile=/etc/foo.env\nExecStart=/bin/true\n"
        )
        assert _read_env_files_from_unit(unit) == [Path("/etc/foo.env")]

    def test_expands_tilde(self, tmp_path: Path) -> None:
        unit = tmp_path / "x.service"
        unit.write_text("EnvironmentFile=~/foo.env\n")
        result = _read_env_files_from_unit(unit)
        assert len(result) == 1
        assert "~" not in str(result[0])

    def test_skips_commented_environment_file(
        self, tmp_path: Path
    ) -> None:
        unit = tmp_path / "x.service"
        unit.write_text("# EnvironmentFile=/ignored\n")
        assert _read_env_files_from_unit(unit) == []

    def test_reads_multiple_environment_file_lines(
        self, tmp_path: Path
    ) -> None:
        unit = tmp_path / "x.service"
        unit.write_text(
            "EnvironmentFile=/etc/a.env\n"
            "EnvironmentFile=/etc/b.env\n"
        )
        assert _read_env_files_from_unit(unit) == [
            Path("/etc/a.env"), Path("/etc/b.env"),
        ]


    def test_optional_marker_and_quotes_are_dropped(
        self, tmp_path: Path,
    ) -> None:
        unit = tmp_path / "x.service"
        unit.write_text(
            "EnvironmentFile=-/etc/a.env\n"
            'EnvironmentFile="-/etc/b%%.env"\n'
        )
        assert _read_env_files_from_unit(unit) == [
            Path("/etc/a.env"), Path("/etc/b%.env"),
        ]

    def test_relative_paths_never_count(self, tmp_path: Path) -> None:
        """systemd refuses a relative EnvironmentFile; resolving one
        against this process's cwd would tie the unit to wherever the
        command happens to run."""
        unit = tmp_path / "x.service"
        unit.write_text("EnvironmentFile=multi-bridge.env\n")
        assert _read_env_files_from_unit(unit) == []

    def test_drop_ins_extend_and_reset_in_name_order(
        self, tmp_path: Path,
    ) -> None:
        unit = tmp_path / "x.service"
        unit.write_text("EnvironmentFile=/etc/unit.env\n")
        dropins = tmp_path / "x.service.d"
        dropins.mkdir()
        (dropins / "20-more.conf").write_text(
            "[Service]\n; a comment\nEnvironmentFile=/etc/more.env\n")
        (dropins / "10-reset.conf").write_text(
            "[Service]\nEnvironmentFile=\nEnvironmentFile=/etc/first.env\n")
        # systemd reads only *.conf; a backup beside them is ignored.
        (dropins / "30-old.conf.bak").write_text(
            "EnvironmentFile=/etc/old.env\n")
        assert _read_env_files_from_unit(unit) == [
            Path("/etc/first.env"), Path("/etc/more.env"),
        ]

    def test_working_directory_last_assignment_wins(
        self, tmp_path: Path,
    ) -> None:
        read = dismiss_mod._read_working_directory_from_unit
        unit = tmp_path / "x.service"
        assert read(unit) is None  # no unit at all
        unit.write_text("WorkingDirectory=-/srv/a\n")
        assert read(unit) == Path("/srv/a")
        dropins = tmp_path / "x.service.d"
        dropins.mkdir()
        (dropins / "cwd.conf").write_text("WorkingDirectory=\"/srv/b\"\n")
        assert read(unit) == Path("/srv/b")
        (dropins / "cwd.conf").write_text("WorkingDirectory=relative\n")
        assert read(unit) is None
        (dropins / "cwd.conf").write_text("WorkingDirectory=\n")
        assert read(unit) is None

    def test_unreadable_drop_in_raises(
        self, tmp_path: Path, monkeypatch,
    ) -> None:
        unit = tmp_path / "x.service"
        unit.write_text("EnvironmentFile=/etc/a.env\n")
        dropins = tmp_path / "x.service.d"
        dropins.mkdir()
        (dropins / "env.conf").write_text("EnvironmentFile=/etc/b.env\n")
        real_read = Path.read_text

        def _denied(self, *a, **k):
            if self.name == "env.conf":
                raise PermissionError(13, "denied")
            return real_read(self, *a, **k)

        monkeypatch.setattr(Path, "read_text", _denied)
        with pytest.raises(OSError):
            _read_env_files_from_unit(unit)


class TestBridgeUnitsOfRootCrossRoot:
    """H1 (phase 5 review): a relative bridges-config resolves against the
    unit's WorkingDirectory, never the caller's cwd -- running refresh or
    dismiss from inside one root must not name another root's live bridge
    (the 2026-06-12 cross-root incident class)."""

    @staticmethod
    def _real_layout(root: Path, unit_dir: Path, name: str,
                     workdir: str | None = "root") -> Path:
        """The real tiger-teams layout: the unit's EnvironmentFile is the
        root's ``multi-bridge.env``, which names its config relatively."""
        root.mkdir(parents=True, exist_ok=True)
        (root / "slack-bridge.yaml").write_text("lanes:\n  - x\n")
        env = root / "multi-bridge.env"
        env.write_text("TIGERHARNESS_BRIDGES_CONFIG=slack-bridge.yaml\n")
        unit_dir.mkdir(parents=True, exist_ok=True)
        unit = unit_dir / name
        cwd_line = f"WorkingDirectory={root}\n" if workdir == "root" else ""
        unit.write_text(f"[Service]\n{cwd_line}EnvironmentFile={env}\n")
        return unit

    def test_cwd_inside_another_root_names_only_the_own_unit(
        self, tmp_path: Path, monkeypatch,
    ) -> None:
        units = tmp_path / "units"
        mine_root = tmp_path / "tiger-teams"
        theirs_root = tmp_path / "my-teams"
        mine = self._real_layout(mine_root, units, "slack-bridge-tt-1.service")
        theirs = self._real_layout(
            theirs_root, units, "slack-bridge-mt-2.service")
        for cwd in (mine_root, theirs_root, tmp_path):
            monkeypatch.chdir(cwd)
            assert dismiss_mod.bridge_units_of_root(mine_root, units) == [mine]
            assert dismiss_mod.bridge_units_of_root(
                theirs_root, units) == [theirs]

    def test_parked_env_file_with_relative_config(
        self, tmp_path: Path, monkeypatch,
    ) -> None:
        """An env file parked outside every root ties its unit to a root
        only through the config it names: relative, that is the unit's
        WorkingDirectory; with none, the unit belongs to no root, wherever
        the caller stands."""
        units = tmp_path / "units"
        units.mkdir()
        root = tmp_path / "root"
        root.mkdir()
        other = tmp_path / "other"
        other.mkdir()
        parked = tmp_path / "parked.env"
        parked.write_text("TIGERHARNESS_BRIDGES_CONFIG=slack-bridge.yaml\n")
        unit = units / "slack-bridge-x-1.service"
        unit.write_text(f"WorkingDirectory={other}\nEnvironmentFile={parked}\n")
        monkeypatch.chdir(root)
        assert dismiss_mod.bridge_units_of_root(root, units) == []
        assert dismiss_mod.bridge_units_of_root(other, units) == [unit]
        unit.write_text(f"EnvironmentFile={parked}\n")
        assert dismiss_mod.bridge_units_of_root(root, units) == []
        assert dismiss_mod.bridge_units_of_root(other, units) == []

    def test_optional_environment_file_is_read(self, tmp_path: Path) -> None:
        units = tmp_path / "units"
        units.mkdir()
        root = tmp_path / "root"
        root.mkdir()
        unit = units / "slack-bridge-r-1.service"
        unit.write_text(f"EnvironmentFile=-{root}/multi-bridge.env\n")
        assert dismiss_mod.bridge_units_of_root(root, units) == [unit]

    def test_drop_in_supplies_env_file_and_working_directory(
        self, tmp_path: Path, monkeypatch,
    ) -> None:
        units = tmp_path / "units"
        units.mkdir()
        root = tmp_path / "root"
        root.mkdir()
        parked = tmp_path / "parked.env"
        parked.write_text("TIGERHARNESS_BRIDGES_CONFIG=slack-bridge.yaml\n")
        unit = units / "slack-bridge-r-1.service"
        unit.write_text("[Service]\nExecStart=/venv/bin/python -m x\n")
        assert dismiss_mod.bridge_units_of_root(root, units) == []
        dropins = units / "slack-bridge-r-1.service.d"
        dropins.mkdir()
        (dropins / "env.conf").write_text(
            f"[Service]\nEnvironmentFile={parked}\nWorkingDirectory={root}\n")
        monkeypatch.chdir(tmp_path)
        assert dismiss_mod.bridge_units_of_root(root, units) == [unit]

    def test_unreadable_drop_in_skips_the_unit(
        self, tmp_path: Path, monkeypatch,
    ) -> None:
        units = tmp_path / "units"
        root = tmp_path / "root"
        unit = self._real_layout(root, units, "slack-bridge-r-1.service")
        dropins = units / "slack-bridge-r-1.service.d"
        dropins.mkdir()
        (dropins / "path.conf").write_text("[Service]\n")
        real_read = Path.read_text

        def _denied(self, *a, **k):
            if self.name == "path.conf":
                raise PermissionError(13, "denied")
            return real_read(self, *a, **k)

        assert dismiss_mod.bridge_units_of_root(root, units) == [unit]
        monkeypatch.setattr(Path, "read_text", _denied)
        assert dismiss_mod.bridge_units_of_root(root, units) == []

    def test_dismiss_plan_from_inside_another_root(
        self, tmp_path: Path, monkeypatch,
    ) -> None:
        """End to end: dismissing a team of one root while standing in
        another root names only this root's unit."""
        home = tmp_path / "home"
        units = home / ".config" / "systemd" / "user"
        mine_root = tmp_path / "teams"
        theirs_root = tmp_path / "my-teams"
        mine_root.mkdir()
        _make_team(mine_root, "shohoku", ["ayako"])
        mine = self._real_layout(mine_root, units, "slack-bridge-t-1.service")
        theirs = self._real_layout(
            theirs_root, units, "slack-bridge-m-2.service")
        monkeypatch.chdir(theirs_root)
        plan = build_team_plan(team="shohoku", teams_root=mine_root, home=home)
        joined = "\n".join(plan.manual_reminders)
        assert f"unit {mine.name}" in joined
        assert theirs.name not in joined


class TestPlanUsesUnitEnvFile:
    """The unit's own EnvironmentFile lines decide ownership; no env file
    is ever deleted now, owned or not."""

    def _plan(self, tmp_path: Path, unit_text: str):
        home = tmp_path / "home"
        unit_dir = home / ".config" / "systemd" / "user"
        unit_dir.mkdir(parents=True)
        (unit_dir / "slack-bridge-multi.service").write_text(unit_text)
        _make_team(
            tmp_path, "shohoku", ["ayako"],
            with_slack_env=True, with_fragment="default_persona",
        )
        _write_index(tmp_path, ["shohoku"])
        return build_team_plan(team="shohoku", teams_root=tmp_path, home=home)

    def test_custom_and_default_env_files_are_kept(self, tmp_path: Path) -> None:
        custom_env = tmp_path / "custom-bridges.env"
        custom_env.write_text("TIGERHARNESS_BRIDGES_CONFIG=...\n")
        (tmp_path / "multi-bridge.env").write_text("# default, unused\n")
        plan = self._plan(tmp_path, f"EnvironmentFile={custom_env}\n")
        rm_paths = [r.path for r in plan.removals]
        assert custom_env not in rm_paths
        assert (tmp_path / "multi-bridge.env") not in rm_paths
        joined = "\n".join(plan.manual_reminders)
        assert "unit slack-bridge-multi.service" in joined
        assert str((tmp_path / "multi-bridge.env").resolve()) in joined

    def test_unit_whose_env_file_is_elsewhere_is_not_named(
        self, tmp_path: Path,
    ) -> None:
        plan = self._plan(tmp_path, "EnvironmentFile=/nonexistent.env\n")
        assert "slack-bridge-multi.service" not in "\n".join(
            plan.manual_reminders)

    def test_unit_with_duplicate_env_files_is_named_once(
        self, tmp_path: Path,
    ) -> None:
        env_file = tmp_path / "shared.env"
        env_file.write_text("...")
        plan = self._plan(
            tmp_path,
            f"EnvironmentFile={env_file}\nEnvironmentFile={env_file}\n",
        )
        joined = "\n".join(plan.manual_reminders)
        assert joined.count("unit slack-bridge-multi.service") == 1
        assert env_file not in [r.path for r in plan.removals]


# ---------------------------------------------------------------------------
# P1 -- atomic file writes
# ---------------------------------------------------------------------------

class TestAtomicEditWrites:
    def test_uses_os_replace(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The atomic-write path goes through os.replace; verify the
        # call lands.
        f = tmp_path / "thing.yaml"
        f.write_text("old\n")
        replace_calls: list[tuple[str, str]] = []
        original = os.replace

        def recording_replace(src, dst):
            replace_calls.append((str(src), str(dst)))
            return original(src, dst)

        monkeypatch.setattr(
            "tigerharness.dismiss.os.replace", recording_replace,
        )
        plan = DismissPlan(
            kind="team", target_name="x",
            removals=(),
            edits=(FileEdit(f, "rewrite", "new\n"),),
            service_actions=(), manual_reminders=(),
        )
        assert execute_plan(plan, out=lambda _s: None) == 0
        assert f.read_text() == "new\n"
        assert len(replace_calls) == 1
        # Source path is the .dismiss-tmp scratch file
        assert replace_calls[0][0].endswith(".dismiss-tmp")
        # Destination is the real target
        assert replace_calls[0][1] == str(f)

    def test_no_tmp_file_left_after_success(
        self, tmp_path: Path
    ) -> None:
        f = tmp_path / "thing.yaml"
        f.write_text("old\n")
        plan = DismissPlan(
            kind="team", target_name="x", removals=(),
            edits=(FileEdit(f, "rewrite", "new\n"),),
            service_actions=(), manual_reminders=(),
        )
        execute_plan(plan, out=lambda _s: None)
        leftover = list(tmp_path.glob("*.dismiss-tmp"))
        assert leftover == []


# ---------------------------------------------------------------------------
# P2 -- blocking systemctl stop + timeout on all systemctl calls
# ---------------------------------------------------------------------------

class TestSystemctlBlockingAndTimeout:
    def _plan(self, unit_file: Path) -> DismissPlan:
        return DismissPlan(
            kind="team", target_name="x", removals=(), edits=(),
            service_actions=(
                ServiceAction(
                    "stop_disable_unit",
                    "slack-bridge-multi.service",
                    "stop & disable",
                ),
                ServiceAction(
                    "remove_unit_file", str(unit_file), "rm unit",
                ),
                ServiceAction(
                    "daemon_reload", "", "reload",
                ),
            ),
            manual_reminders=(),
        )

    def test_stop_is_blocking(self, tmp_path: Path) -> None:
        unit = tmp_path / "x.service"
        unit.write_text("x")
        recorder = _SubprocessRecorder()
        execute_plan(
            self._plan(unit),
            run_subprocess=recorder, out=lambda _s: None,
        )
        # First call is stop; --no-block must NOT appear.
        assert "stop" in recorder.calls[0]
        assert "--no-block" not in recorder.calls[0]

    def test_all_systemctl_calls_carry_a_timeout(
        self, tmp_path: Path
    ) -> None:
        unit = tmp_path / "x.service"
        unit.write_text("x")
        recorder = _SubprocessRecorder()
        execute_plan(
            self._plan(unit),
            run_subprocess=recorder, out=lambda _s: None,
        )
        for i, kw in enumerate(recorder.kwargs):
            assert kw.get("timeout"), (
                f"call {i} ({recorder.calls[i]}) missing timeout kwarg"
            )

    def test_timeout_expired_counts_as_error(
        self, tmp_path: Path
    ) -> None:
        unit = tmp_path / "x.service"
        unit.write_text("x")

        def hanging(*args, **kwargs):
            import subprocess as _sp
            raise _sp.TimeoutExpired(cmd=args[0], timeout=1.0)

        err_log: list[str] = []
        errs = execute_plan(
            self._plan(unit),
            run_subprocess=hanging,
            out=lambda _s: None, err=err_log.append,
        )
        # Both the stop and daemon-reload paths raise -- 2 errors.
        assert errs >= 1
        # subprocess.TimeoutExpired.__str__ produces "...timed out..."
        assert any("timed out" in m.lower() for m in err_log)


# ---------------------------------------------------------------------------
# N1 -- single-team auto-skip in the picker
# ---------------------------------------------------------------------------

class TestSingleTeamAutoSkip:
    def test_single_team_skips_team_selection_prompt(
        self, tmp_path: Path
    ) -> None:
        _make_team(tmp_path, "shohoku", ["ayako"])
        # Only one team -- after picking kind=1, no team prompt should
        # be issued. Queue has just the kind selection.
        q = _InputQueue(["1"])
        out_log: list[str] = []
        kind, team, persona = _pick_target(
            tmp_path, input_fn=q, out=out_log.append,
        )
        assert (kind, team, persona) == ("team", "shohoku", None)
        # The picker printed "Only one team available: shohoku ..."
        assert any("Only one team available" in m for m in out_log)
        # And it did NOT prompt for a team number.
        assert not any(p.startswith("Team [1-") for p in q.prompts)

    def test_two_teams_still_prompt(self, tmp_path: Path) -> None:
        _make_team(tmp_path, "shohoku", ["ayako"])
        _make_team(tmp_path, "tigers", ["sai"])
        q = _InputQueue(["1", "1"])
        _pick_target(tmp_path, input_fn=q, out=lambda _s: None)
        # Team prompt was issued
        assert any(p.startswith("Team [1-") for p in q.prompts)


# ---------------------------------------------------------------------------
# N2 -- relative paths in preview
# ---------------------------------------------------------------------------

class TestFormatPath:
    def test_returns_relative_when_under_base(self, tmp_path: Path) -> None:
        p = tmp_path / "a" / "b"
        assert _format_path(p, tmp_path) == "a/b"

    def test_returns_absolute_when_outside_base(
        self, tmp_path: Path
    ) -> None:
        p = Path("/etc/passwd")
        assert _format_path(p, tmp_path) == "/etc/passwd"

    def test_returns_absolute_when_base_is_none(
        self, tmp_path: Path
    ) -> None:
        p = tmp_path / "a"
        assert _format_path(p, None) == str(p)


class TestRenderPreviewWithTeamsRoot:
    def test_relative_paths_used_under_teams_root(
        self, tmp_path: Path
    ) -> None:
        team_path = tmp_path / "shohoku"
        plan = DismissPlan(
            kind="team", target_name="shohoku",
            removals=(FileRemoval(team_path, "team dir"),),
            edits=(), service_actions=(), manual_reminders=(),
        )
        out = render_preview(plan, teams_root=tmp_path)
        assert "shohoku" in out
        assert str(team_path) not in out  # not the absolute form

    def test_paths_outside_teams_root_stay_absolute(
        self, tmp_path: Path
    ) -> None:
        plan = DismissPlan(
            kind="team", target_name="x",
            removals=(FileRemoval(Path("/etc/passwd"), "x"),),
            edits=(), service_actions=(), manual_reminders=(),
        )
        out = render_preview(plan, teams_root=tmp_path)
        assert "/etc/passwd" in out


# ---------------------------------------------------------------------------
# N3 -- q/quit aborts the picker
# ---------------------------------------------------------------------------

class TestMaybeAbort:
    def test_q_raises(self) -> None:
        with pytest.raises(KeyboardInterrupt):
            _maybe_abort("q")

    def test_quit_raises(self) -> None:
        with pytest.raises(KeyboardInterrupt):
            _maybe_abort("quit")

    def test_uppercase_q_raises(self) -> None:
        with pytest.raises(KeyboardInterrupt):
            _maybe_abort("Q")

    def test_normal_input_passes_through(self) -> None:
        _maybe_abort("1")  # no exception


# ===========================================================================
# Second critique round: B4 (quote-stripping), B5 (relative state_dir),
# P3 (tmp cleanup), timeout bump
# ===========================================================================

# ---------------------------------------------------------------------------
# B4 -- _unquote + integration with each line reader
# ---------------------------------------------------------------------------

class TestUnquote:
    def test_double_quoted(self) -> None:
        assert _unquote('"foo"') == "foo"

    def test_single_quoted(self) -> None:
        assert _unquote("'foo'") == "foo"

    def test_unquoted_passthrough(self) -> None:
        assert _unquote("foo") == "foo"

    def test_mismatched_quotes_left_alone(self) -> None:
        # We only strip a fully-matching pair -- mismatched is suspicious
        # and we'd rather keep them visible than silently munge.
        assert _unquote("\"foo'") == "\"foo'"

    def test_single_quote_char_left_alone(self) -> None:
        # A single character can't be a quoted pair.
        assert _unquote('"') == '"'

    def test_empty_string(self) -> None:
        assert _unquote("") == ""


class TestQuotedYamlInputs:
    def test_quoted_default_persona_detected(self, tmp_path: Path) -> None:
        frag = tmp_path / "frag.yaml"
        frag.write_text('default_persona: "ayako"\n')
        assert _read_default_persona(frag) == "ayako"


    def test_quoted_state_dir_path(self, tmp_path: Path) -> None:
        frag = tmp_path / "frag.yaml"
        frag.write_text('state_dir: "~/state/x"\n')
        out = _read_state_dir(frag)
        assert out is not None
        assert '"' not in str(out)
        assert str(out).endswith("/state/x")

    def test_quoted_lane_in_index_parsed(self, tmp_path: Path) -> None:
        index = tmp_path / "slack-bridge.yaml"
        index.write_text('lanes:\n  - "shohoku"\n  - tigers\n')
        assert _read_lanes_from_index(index) == ["shohoku", "tigers"]

    def test_quoted_lane_in_index_is_read(self, tmp_path: Path) -> None:
        index = tmp_path / "slack-bridge.yaml"
        index.write_text('lanes:\n  - "shohoku"\n  - tigers\n')
        # Without _unquote the quoted lane would go unreported.
        assert _read_lanes_from_index(index) == ["shohoku", "tigers"]

    def test_quoted_default_persona_blocks_persona_dismiss(
        self, tmp_path: Path,
    ) -> None:
        # End-to-end regression: a quoted personas.yaml default_persona
        # must still trip the "can't dismiss the team's default" refusal.
        _make_team(tmp_path, "shohoku", ["ayako", "sakuragi"])
        roster = tmp_path / "shohoku" / "configs" / "personas.yaml"
        roster.write_text('default_persona: "ayako"\n' + roster.read_text())
        with pytest.raises(ValueError, match="default_persona"):
            build_persona_plan(
                team="shohoku", persona="ayako", teams_root=tmp_path,
            )


# ---------------------------------------------------------------------------
# B5 -- relative state_dir resolves against the team dir
# ---------------------------------------------------------------------------

class TestRelativeStateDir:
    def test_absolute_path_unchanged_with_base(self, tmp_path: Path) -> None:
        frag = tmp_path / "frag.yaml"
        frag.write_text("state_dir: /tmp/some/abs\n")
        result = _read_state_dir(frag, base=tmp_path)
        assert result == Path("/tmp/some/abs")

    def test_relative_path_resolved_against_base(self, tmp_path: Path) -> None:
        frag = tmp_path / "frag.yaml"
        frag.write_text("state_dir: state/x\n")
        result = _read_state_dir(frag, base=tmp_path)
        assert result == (tmp_path / "state" / "x").resolve()

    def test_relative_path_without_base_returns_relative(
        self, tmp_path: Path,
    ) -> None:
        frag = tmp_path / "frag.yaml"
        frag.write_text("state_dir: state/x\n")
        result = _read_state_dir(frag)  # no base
        assert result == Path("state/x")
        assert not result.is_absolute()

    def test_team_plan_resolves_relative_state_dir(
        self, tmp_path: Path,
    ) -> None:
        # state_dir relative to the team dir. The slack-bridge loader
        # used the same `_resolve(rel, team_dir)` convention, so the
        # reminder must name the directory the bridge really used.
        _make_team(
            tmp_path, "shohoku", ["ayako"],
            with_slack_env=True, with_fragment="default_persona",
        )
        absolute_state = tmp_path / "shohoku" / "state" / "shohoku"
        absolute_state.mkdir(parents=True)
        (absolute_state / "threads.json").write_text("{}")
        frag = tmp_path / "shohoku" / "configs" / "slack-bridge.yaml"
        frag.write_text(
            frag.read_text() + "state_dir: state/shohoku\n"
        )

        plan = build_team_plan(
            team="shohoku", teams_root=tmp_path,
            home=tmp_path / "home",
        )
        rm_paths = [r.path for r in plan.removals]
        assert absolute_state.resolve() not in rm_paths
        reminder = "\n".join(plan.manual_reminders)
        assert f"its state for this team at {absolute_state.resolve()}" in reminder


# ---------------------------------------------------------------------------
# P3 -- tmp file cleanup on os.replace failure
# ---------------------------------------------------------------------------

class TestAtomicWriteFailureCleanup:
    def test_tmp_removed_when_replace_fails(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        f = tmp_path / "thing.yaml"
        f.write_text("old\n")

        def raising_replace(*_args, **_kwargs):
            raise OSError("permission denied")

        monkeypatch.setattr(
            "tigerharness.dismiss.os.replace", raising_replace,
        )
        plan = DismissPlan(
            kind="team", target_name="x", removals=(),
            edits=(FileEdit(f, "rewrite", "new\n"),),
            service_actions=(), manual_reminders=(),
        )
        errs = execute_plan(plan, out=lambda _s: None, err=lambda _s: None)
        assert errs == 1
        # Original file untouched (atomic-write guarantee)
        assert f.read_text() == "old\n"
        # No tmp left behind
        leftover = list(tmp_path.glob("*.dismiss-tmp"))
        assert leftover == [], f"unexpected tmp leftovers: {leftover}"

    def test_no_unlink_when_write_text_failed_before_creating_tmp(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # If write_text itself raises (e.g. parent dir not writable),
        # no tmp ever exists. The cleanup must NOT then try to unlink
        # a nonexistent path -- exercises the `if tmp.exists()` False
        # branch in the cleanup block.
        f = tmp_path / "thing.yaml"
        f.write_text("old\n")

        original = Path.write_text

        def raising_write(self, *args, **kwargs):
            if str(self).endswith(".dismiss-tmp"):
                raise OSError("write_text refused")
            return original(self, *args, **kwargs)

        monkeypatch.setattr(Path, "write_text", raising_write)
        plan = DismissPlan(
            kind="team", target_name="x", removals=(),
            edits=(FileEdit(f, "rewrite", "new\n"),),
            service_actions=(), manual_reminders=(),
        )
        errs = execute_plan(plan, out=lambda _s: None, err=lambda _s: None)
        assert errs == 1
        # Original file untouched
        assert f.read_text() == "old\n"

    def test_cleanup_swallows_unlink_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # If both replace AND the cleanup-unlink fail, we still surface
        # a single edit error, not a crash. Exercises the inner
        # try/except in the cleanup block.
        f = tmp_path / "thing.yaml"
        f.write_text("old\n")

        def raising_replace(*_args, **_kwargs):
            raise OSError("replace failed")

        original_unlink = Path.unlink

        def raising_unlink(self, *args, **kwargs):
            if str(self).endswith(".dismiss-tmp"):
                raise OSError("unlink failed too")
            return original_unlink(self, *args, **kwargs)

        monkeypatch.setattr(
            "tigerharness.dismiss.os.replace", raising_replace,
        )
        monkeypatch.setattr(Path, "unlink", raising_unlink)
        plan = DismissPlan(
            kind="team", target_name="x", removals=(),
            edits=(FileEdit(f, "rewrite", "new\n"),),
            service_actions=(), manual_reminders=(),
        )
        # Should not raise, should report exactly 1 edit error.
        errs = execute_plan(plan, out=lambda _s: None, err=lambda _s: None)
        assert errs == 1


# ---------------------------------------------------------------------------
# Timeout bump -- must exceed the unit template's TimeoutStopSec=120
# ---------------------------------------------------------------------------

class TestSystemctlTimeoutExceedsDrainBudget:
    def test_timeout_constant_exceeds_unit_drain_budget(self) -> None:
        # The retired bridge unit's drain budget (120s) set this floor;
        # a stop that drains must finish before our timeout, or a clean
        # drain races with our hangup.
        assert _SYSTEMCTL_TIMEOUT_S > 120.0

    def test_actual_systemctl_calls_pass_the_constant(
        self, tmp_path: Path,
    ) -> None:
        unit = tmp_path / "x.service"
        unit.write_text("x")
        plan = DismissPlan(
            kind="team", target_name="x", removals=(), edits=(),
            service_actions=(
                ServiceAction(
                    "stop_disable_unit",
                    "slack-bridge-multi.service",
                    "stop & disable",
                ),
                ServiceAction(
                    "remove_unit_file", str(unit), "rm unit",
                ),
                ServiceAction(
                    "daemon_reload", "", "reload",
                ),
            ),
            manual_reminders=(),
        )
        recorder = _SubprocessRecorder()
        execute_plan(
            plan, run_subprocess=recorder, out=lambda _s: None,
        )
        for kw in recorder.kwargs:
            assert kw.get("timeout") == _SYSTEMCTL_TIMEOUT_S


# ===========================================================================
# Third critique round: B6 (quoted persona names in personas.yaml),
# B7 (trailing YAML comments), N5 (.git/ warning)
# ===========================================================================

# ---------------------------------------------------------------------------
# B6 -- quoted persona names in personas.yaml
# ---------------------------------------------------------------------------

class TestQuotedPersonaName:
    YAML_DOUBLE_QUOTED = (
        "personas_dir: ../personas\n\n"
        "personas:\n"
        '  - name: "ayako"\n'
        "    cwd: ..\n"
        "  - name: sakuragi\n"
        "    cwd: ..\n"
    )
    YAML_SINGLE_QUOTED = (
        "personas:\n"
        "  - name: 'ayako'\n"
        "    cwd: ..\n"
        "  - name: sakuragi\n"
        "    cwd: ..\n"
    )

    def test_has_entry_detects_double_quoted(self) -> None:
        assert _has_persona_entry(self.YAML_DOUBLE_QUOTED, "ayako") is True

    def test_has_entry_detects_single_quoted(self) -> None:
        assert _has_persona_entry(self.YAML_SINGLE_QUOTED, "ayako") is True

    def test_remover_handles_quoted_entry(self) -> None:
        out = _remove_persona_entry_from_yaml(
            self.YAML_DOUBLE_QUOTED, "ayako",
        )
        assert '- name: "ayako"' not in out
        assert "- name: sakuragi" in out

    def test_plan_includes_edit_for_quoted_entry(
        self, tmp_path: Path,
    ) -> None:
        # End-to-end: a hand-quoted entry must trigger the personas.yaml
        # edit, not just the persona-dir removal.
        _make_team(tmp_path, "shohoku", ["ayako", "sakuragi"])
        yaml_path = tmp_path / "shohoku" / "configs" / "personas.yaml"
        text = yaml_path.read_text().replace(
            "  - name: sakuragi\n", '  - name: "sakuragi"\n',
        )
        yaml_path.write_text(text)
        plan = build_persona_plan(
            team="shohoku", persona="sakuragi", teams_root=tmp_path,
        )
        assert plan.edits, "expected an edit for a quoted entry"
        assert '"sakuragi"' not in plan.edits[0].new_content


# ---------------------------------------------------------------------------
# B7 -- trailing YAML comments in value lines
# ---------------------------------------------------------------------------

class TestTrailingComments:
    def test_lane_line_with_comment_parsed(self, tmp_path: Path) -> None:
        index = tmp_path / "slack-bridge.yaml"
        index.write_text(
            "lanes:\n"
            "  - shohoku  # primary lane\n"
            "  - tigers   # secondary\n"
        )
        assert _read_lanes_from_index(index) == ["shohoku", "tigers"]

    def test_lane_line_with_comment_is_read(self, tmp_path: Path) -> None:
        index = tmp_path / "slack-bridge.yaml"
        index.write_text("lanes:\n  - shohoku  # primary\n  - tigers\n")
        assert _read_lanes_from_index(index) == ["shohoku", "tigers"]

    def test_default_persona_with_comment(self, tmp_path: Path) -> None:
        frag = tmp_path / "frag.yaml"
        frag.write_text("default_persona: ayako  # team lead\n")
        assert _read_default_persona(frag) == "ayako"

    def test_state_dir_with_comment(self, tmp_path: Path) -> None:
        frag = tmp_path / "frag.yaml"
        frag.write_text("state_dir: ~/state/x  # custom location\n")
        result = _read_state_dir(frag)
        assert result is not None
        assert str(result).endswith("/state/x")
        assert "#" not in str(result)

    def test_env_file_with_comment(self, tmp_path: Path) -> None:
        unit = tmp_path / "x.service"
        unit.write_text("EnvironmentFile=/etc/foo.env  # central\n")
        assert _read_env_files_from_unit(unit) == [Path("/etc/foo.env")]

    def test_persona_entry_with_comment(self, tmp_path: Path) -> None:
        text = (
            "personas:\n"
            "  - name: ayako  # the team manager\n"
            "    cwd: ..\n"
            "  - name: sakuragi\n"
        )
        assert _has_persona_entry(text, "ayako") is True
        out = _remove_persona_entry_from_yaml(text, "ayako")
        assert "ayako" not in out
        assert "sakuragi" in out

    def test_state_dir_path_with_literal_hash_preserved(
        self, tmp_path: Path,
    ) -> None:
        # The trailing-comment match requires whitespace before the
        # '#'; a '#' inside the path itself (no preceding space) must
        # not be treated as a comment.
        frag = tmp_path / "frag.yaml"
        frag.write_text("state_dir: /var/state-#1/shohoku\n")
        result = _read_state_dir(frag)
        assert result == Path("/var/state-#1/shohoku")


# ---------------------------------------------------------------------------
# N5 -- .git/ warning before team dismiss
# ---------------------------------------------------------------------------

class TestGitWarning:
    def test_git_repo_in_team_dir_adds_reminder(
        self, tmp_path: Path,
    ) -> None:
        _make_team(tmp_path, "shohoku", ["ayako"], with_slack_env=True)
        (tmp_path / "shohoku" / ".git").mkdir()
        (tmp_path / "shohoku" / ".git" / "HEAD").write_text(
            "ref: refs/heads/main\n"
        )
        plan = build_team_plan(
            team="shohoku", teams_root=tmp_path,
            home=tmp_path / "home",
        )
        assert any(
            "git repo" in r and "unpushed" in r
            for r in plan.manual_reminders
        ), f"missing git reminder; got {plan.manual_reminders}"

    def test_no_git_no_reminder(self, tmp_path: Path) -> None:
        _make_team(tmp_path, "shohoku", ["ayako"], with_slack_env=True)
        plan = build_team_plan(
            team="shohoku", teams_root=tmp_path,
            home=tmp_path / "home",
        )
        assert not any(
            "git repo" in r for r in plan.manual_reminders
        )


class TestPickerQuitAborts:
    def test_q_at_kind_prompt(self, tmp_path: Path) -> None:
        _make_team(tmp_path, "shohoku", ["ayako"])
        q = _InputQueue(["q"])
        with pytest.raises(KeyboardInterrupt):
            _pick_target(tmp_path, input_fn=q, out=lambda _s: None)

    def test_q_at_team_prompt(self, tmp_path: Path) -> None:
        _make_team(tmp_path, "a", ["x"])
        _make_team(tmp_path, "b", ["y"])
        q = _InputQueue(["1", "q"])
        with pytest.raises(KeyboardInterrupt):
            _pick_target(tmp_path, input_fn=q, out=lambda _s: None)

    def test_q_at_persona_prompt(self, tmp_path: Path) -> None:
        _make_team(tmp_path, "shohoku", ["ayako", "sakuragi"])
        q = _InputQueue(["2", "q"])  # kind=persona, then q on team
        # Quits at team prompt? Actually with single team it
        # auto-skips, so we land on the persona prompt. Build with 1
        # team so the persona prompt is reached directly.
        with pytest.raises(KeyboardInterrupt):
            _pick_target(tmp_path, input_fn=q, out=lambda _s: None)

    def test_q_in_main_returns_130(
        self, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _make_team(tmp_path, "shohoku", ["ayako"])
        monkeypatch.setattr("builtins.input", _InputQueue(["q"]))
        rc = dismiss_main(["--dir", str(tmp_path)])
        assert rc == 130
        assert "aborted" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Space-containing names (dismiss side)
# ---------------------------------------------------------------------------

class TestSpacedNames:
    """Space-containing names through dismiss's validators and its
    hand-rolled personas.yaml / fragment / index line parsers."""

    def test_grammar_parity_with_init(self, tmp_path: Path) -> None:
        # Same grammar as init: single internal spaces valid,
        # everything else still rejected.
        _make_team(tmp_path, "shohoku", ["Chuan Ying", "sakuragi"])
        plan = build_persona_plan(
            team="shohoku", persona="Chuan Ying", teams_root=tmp_path,
        )
        assert plan.target_name == "shohoku/Chuan Ying"

    # (Leading/trailing spaces are stripped before validation --
    # parity with init -- so only internal-spacing violations reject.)
    @pytest.mark.parametrize("bad", ["Chuan  Ying", "Chuan\tYing"])
    def test_rejects_non_grammar_spacing(
        self, tmp_path: Path, bad: str,
    ) -> None:
        _make_team(tmp_path, "shohoku", ["ayako", "sakuragi"])
        with pytest.raises(ValueError, match="invalid persona name"):
            build_persona_plan(
                team="shohoku", persona=bad, teams_root=tmp_path,
            )

    def test_plan_finds_and_removes_exactly_the_spaced_persona(
        self, tmp_path: Path,
    ) -> None:
        # The find-and-remove path: the plan must locate the spaced
        # persona's folders AND strip exactly her personas.yaml entry.
        _make_team(tmp_path, "shohoku", ["Chuan Ying", "ayako"])
        plan = build_persona_plan(
            team="shohoku", persona="Chuan Ying", teams_root=tmp_path,
        )
        rm_paths = [r.path for r in plan.removals]
        assert tmp_path / "shohoku" / "personas" / "Chuan Ying" in rm_paths
        assert tmp_path / "shohoku" / "memories" / "Chuan Ying" in rm_paths
        assert len(plan.edits) == 1
        new_yaml = plan.edits[0].new_content
        assert "- name: Chuan Ying" not in new_yaml
        assert "- name: ayako" in new_yaml

    def test_entry_detection_quoted_and_unquoted(self) -> None:
        assert _has_persona_entry("  - name: Chuan Ying\n", "Chuan Ying")
        assert _has_persona_entry('  - name: "Chuan Ying"\n', "Chuan Ying")
        assert _has_persona_entry(
            "  - name: Chuan Ying  # QA\n", "Chuan Ying"
        )
        # A spaced query must not match a prefix-only row.
        assert not _has_persona_entry("  - name: Chuan\n", "Chuan Ying")

    def test_remove_entry_quoted_form(self) -> None:
        yaml_text = (
            "personas:\n"
            '  - name: "Chuan Ying"\n'
            "    cwd: ..\n"
            "  - name: ayako\n"
            "    cwd: ..\n"
        )
        out = _remove_persona_entry_from_yaml(yaml_text, "Chuan Ying")
        assert "Chuan Ying" not in out
        assert "- name: ayako" in out

    def test_read_default_persona_spaced(self, tmp_path: Path) -> None:
        frag = tmp_path / "slack-bridge.yaml"
        frag.write_text("default_persona: Chuan Ying  # coordinator\n")
        assert _read_default_persona(frag) == "Chuan Ying"

    def test_lane_index_reads_spaced_team(self, tmp_path: Path) -> None:
        index = tmp_path / "slack-bridge.yaml"
        index.write_text("lanes:\n  - Tiger Team\n  - shohoku\n")
        assert _read_lanes_from_index(index) == ["Tiger Team", "shohoku"]


class TestMemoryDoctorUnits:
    """D-5: the retired tiger-memory doctor's units are tied to a team by
    content, as the bridge's are: WorkingDirectory or an ExecStart path in
    the team, drop-ins counted, relative paths against WorkingDirectory."""

    def _unit(self, unit_dir: Path, name: str, body: str) -> Path:
        unit_dir.mkdir(parents=True, exist_ok=True)
        path = unit_dir / name
        path.write_text(body)
        return path

    def test_the_teams_units_and_no_others(self, tmp_path: Path,
                                           monkeypatch) -> None:
        from tigerharness.dismiss import memory_doctor_units_of
        team = tmp_path / "root" / "Shohoku"
        other = tmp_path / "root" / "Sai"
        for t in (team, other):
            (t / "scripts").mkdir(parents=True)
        wd = tmp_path / "wd"
        wd.mkdir()
        units = tmp_path / "units"
        mine = [
            self._unit(units, "tigermemory-doctor.service",
                       f"[Service]\nWorkingDirectory={team}\n"
                       f"ExecStart={team}/scripts/doctor_cron.py\n"),
            self._unit(units, "tigermemory-doctor-exec.service",
                       f"[Service]\nWorkingDirectory={wd}\n"
                       f"ExecStart=-/usr/bin/python3 {team}/scripts/d.py\n"),
            self._unit(units, "tigermemory-doctor-rel.service",
                       f"[Service]\nWorkingDirectory={wd}\n"
                       f"ExecStart=python3 ../root/Shohoku/scripts/d.py\n"),
            self._unit(units, "tigermemory-doctor-opt.service",
                       f"[Service]\nExecStart=/bin/tm doctor "
                       f"--config={team}/x.yaml\n"),
            self._unit(units, "tigermemory-doctor-quote.service",
                       f"[Service]\nExecStart=/bin/sh -c 'run {team}/x\n"),
        ]
        theirs = [
            self._unit(units, "tigermemory-doctor-sai.service",
                       f"[Service]\nWorkingDirectory={other}\n"
                       f"ExecStart={other}/scripts/doctor_cron.py\n"),
            # Relative and no WorkingDirectory: never resolved against the
            # caller's cwd, even when that is the team.
            self._unit(units, "tigermemory-doctor-nowd.service",
                       "[Service]\nExecStart=scripts/doctor_cron.py\n"),
            # An empty ExecStart= resets the list, as in systemd.
            self._unit(units, "tigermemory-doctor-reset.service",
                       f"[Service]\nExecStart={team}/old.py\nExecStart=\n"
                       f"ExecStart=/bin/true\n"),
            self._unit(units, "tigermemory-doctor-sai.timer",
                       "[Timer]\nOnCalendar=daily\n"),
        ]
        # A drop-in moves this one into the team.
        moved = self._unit(units, "tigermemory-doctor-moved.service",
                           f"[Service]\nWorkingDirectory={other}\n")
        self._unit(units / "tigermemory-doctor-moved.service.d", "x.conf",
                   f"[Service]\nWorkingDirectory={team}\n")
        timers = [
            self._unit(units, "tigermemory-doctor.timer",
                       "[Timer]\nOnCalendar=daily\n"),
            self._unit(units, "tigermemory-doctor-renamed.timer",
                       "[Timer]\nUnit=\"tigermemory-doctor-exec.service\"\n"),
        ]
        (units / "tigermemory-doctor-dir.service").mkdir()  # unreadable
        (units / "tigermemory-doctor-dir.timer").mkdir()
        monkeypatch.chdir(team)
        found = memory_doctor_units_of(team, units)
        assert sorted(found) == sorted([*mine, moved, *timers])
        assert not set(theirs) & set(found)

    def test_a_unit_dir_that_cannot_be_listed(self, tmp_path: Path,
                                              monkeypatch) -> None:
        from tigerharness.dismiss import memory_doctor_units_of

        def denied(self, pattern):
            raise PermissionError(13, "denied")

        assert memory_doctor_units_of(tmp_path, tmp_path / "none") == []
        monkeypatch.setattr(Path, "glob", denied)
        assert memory_doctor_units_of(tmp_path, tmp_path) == []
