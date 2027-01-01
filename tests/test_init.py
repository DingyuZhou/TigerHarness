"""Tests for tigerharness.init team-based scaffolding."""
from __future__ import annotations

import argparse
import builtins
import logging
import os
import json
import runpy
import subprocess
from pathlib import Path

import pytest

from tigerharness import init as init_module
from tigerharness import shipped
from tigerharness.init import (
    _GITIGNORE,
    _GITIGNORE_APPEND_HEADER,
    _gitignore_groups,
    _scaffold_repos_yaml,
    _append_persona_to_yaml,
    _command_prefix,
    _format_path,
    _prompt_choice,
    _prompt_optional_text,
    _prompt_text,
    _prompt_yes_no,
    _validate_name,
    _write_if_missing,
    add_persona,
    create_team,
    discover_teams,
    ensure_agents_skills_link,
    init,
    install_bundled_skills,
    list_personas_in_team,
    main,
    sync_gitignore,
)
from tigerharness.vendors.claude import setup as claude_setup
from tigerharness.vendors.claude.setup import (
    BOARD_WATCH_HOOK_ENTRY,
    HARD_LIMITS_HOOK_ENTRY,
    STOP_CHECK_HOOK_ENTRY,
)


def _scaffold_claude_dir(team: Path) -> list[Path]:
    """A new team's ``.claude/``, as :func:`create_team` makes it."""
    link = ensure_agents_skills_link
    return [*claude_setup.create(team), *install_bundled_skills(team).created,
            *filter(None, [link(team)])]


# ---------------------------------------------------------------------------
# Name validation
# ---------------------------------------------------------------------------

class TestValidateName:
    @pytest.mark.parametrize("name", [
        "chief", "scout-7", "Q_master", "a", "X1", "team-99",
    ])
    def test_accepts_valid(self, name: str):
        assert _validate_name(name, kind="persona") == name

    @pytest.mark.parametrize("name", [
        # Single internal spaces are valid in a TEAM name: space-separated
        # words, each starting with an alphanumeric.
        "Chuan Ying", "Chuan Ying Wu", "Tiger Team", "9 to 5",
    ])
    def test_team_accepts_spaced(self, name: str):
        assert _validate_name(name, kind="team") == name

    @pytest.mark.parametrize("name", [
        "Chuan Ying", "Chuan Ying Wu", "9 to 5",
    ])
    def test_persona_refuses_spaces(self, name: str):
        """A persona name is its agent file's name (ADR 0014), which
        Claude Code takes as one word."""
        with pytest.raises(ValueError, match="no spaces"):
            _validate_name(name, kind="persona")

    def test_strips_whitespace(self):
        assert _validate_name("  chief  ", kind="persona") == "chief"

    def test_strips_whitespace_around_spaced_name(self):
        assert _validate_name(" Tiger Team ", kind="team") == "Tiger Team"

    @pytest.mark.parametrize("name", [
        "", "   ", "chief/scout", "..", ".hidden", "-leading-dash",
        "with/slash", "with\\back", "weird:char",
        "../escape", "name.with.dot",
        # Space edge classes: only single INTERNAL ASCII spaces are
        # valid. (Leading/trailing spaces are stripped before
        # validation, so they are exercised in the accept tests.)
        "Chuan  Ying",      # consecutive spaces
        "Chuan\tYing",      # tab
        "Chuan\u00a0Ying",  # unicode (non-breaking) space
        "Chuan -Ying",      # word starting with non-alphanumeric
        # ASCII-only lock: non-ASCII letters stay rejected so the
        # error text keeps describing the real rule.
        "\u5bab\u57ce",        # 宫城
        "\u5bab\u57ce \u826f\u7530",  # 宫城 良田
    ])
    def test_rejects_invalid(self, name: str):
        with pytest.raises(ValueError, match="(invalid|cannot be empty)"):
            _validate_name(name, kind="persona")

    def test_kind_appears_in_error(self):
        with pytest.raises(ValueError, match="team"):
            _validate_name("bad/name", kind="team")


# ---------------------------------------------------------------------------
# Filesystem helpers
# ---------------------------------------------------------------------------

class TestWriteIfMissing:
    def test_creates_file_and_parent(self, tmp_path: Path):
        f = tmp_path / "sub" / "deep" / "test.txt"
        assert _write_if_missing(f, "hello") is True
        assert f.read_text() == "hello"

    def test_skips_existing(self, tmp_path: Path):
        f = tmp_path / "test.txt"
        f.write_text("original")
        assert _write_if_missing(f, "replacement") is False
        assert f.read_text() == "original"


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------

class TestDiscoverTeams:
    def test_empty_dir(self, tmp_path: Path):
        assert discover_teams(tmp_path) == []

    def test_nonexistent_dir(self, tmp_path: Path):
        assert discover_teams(tmp_path / "missing") == []

    def test_search_root_itself_is_team(self, tmp_path: Path):
        (tmp_path / "configs").mkdir()
        (tmp_path / "configs" / "personas.yaml").write_text("personas: []\n")
        assert discover_teams(tmp_path) == [tmp_path]

    def test_finds_child_teams_sorted(self, tmp_path: Path):
        for name in ("zebras", "alphas", "mids"):
            d = tmp_path / name / "configs"
            d.mkdir(parents=True)
            (d / "personas.yaml").write_text("personas: []\n")
        # Add a non-team subdir as noise
        (tmp_path / "junk").mkdir()
        # And a file at the top level
        (tmp_path / "stray.txt").write_text("x")
        teams = discover_teams(tmp_path)
        assert [t.name for t in teams] == ["alphas", "mids", "zebras"]

    def test_skips_dirs_without_personas_yaml(self, tmp_path: Path):
        (tmp_path / "almost" / "configs").mkdir(parents=True)
        # configs/ exists but no personas.yaml
        assert discover_teams(tmp_path) == []


class TestListPersonasInTeam:
    def test_empty_team(self, tmp_path: Path):
        (tmp_path / "personas").mkdir()
        assert list_personas_in_team(tmp_path) == []

    def test_no_personas_dir(self, tmp_path: Path):
        assert list_personas_in_team(tmp_path) == []

    def test_lists_only_dirs_with_prompt(self, tmp_path: Path):
        personas = tmp_path / "personas"
        personas.mkdir()
        # Valid
        (personas / "chief").mkdir()
        (personas / "chief" / "prompt.md").write_text("you are chief")
        (personas / "scout").mkdir()
        (personas / "scout" / "prompt.md").write_text("you are scout")
        # Invalid: dir without prompt.md
        (personas / "halfbaked").mkdir()
        # Invalid: file, not dir
        (personas / "stray.md").write_text("x")
        assert list_personas_in_team(tmp_path) == ["chief", "scout"]

    def test_agent_files_and_prompts_together(self, tmp_path: Path):
        """A native persona (agent file) and an older one (prompt.md) are
        both personas; one with both is listed once."""
        agents = tmp_path / ".claude" / "agents"
        agents.mkdir(parents=True)
        (agents / "Ayako.md").write_text("---\nname: Ayako\n---\n")
        (agents / "Anzai.md").write_text("---\nname: Anzai\n---\n")
        (agents / "not a name.md").write_text("x")  # not a persona name
        (agents / "notes.txt").write_text("x")
        (tmp_path / "personas" / "Anzai").mkdir(parents=True)
        (tmp_path / "personas" / "Anzai" / "prompt.md").write_text("old")
        (tmp_path / "personas" / "Akagi").mkdir()
        (tmp_path / "personas" / "Akagi" / "prompt.md").write_text("old")
        assert list_personas_in_team(tmp_path) == ["Akagi", "Anzai", "Ayako"]


# ---------------------------------------------------------------------------
# create_team
# ---------------------------------------------------------------------------

class TestCreateTeam:
    def test_creates_full_scaffold(self, tmp_path: Path):
        team = tmp_path / "tigers"
        created = create_team(team, include_slack=True)
        assert (team / ".gitignore").exists()
        assert (team / "configs" / "personas.yaml").exists()
        assert (team / "configs" / ".env").exists()
        assert (team / "skills" / "README.md").exists()
        # charter + knowledge: the team's entry point + curated base.
        assert (team / "charter" / "README.md").exists()
        assert (team / "knowledge" / "README.md").exists()
        charter_text = (team / "charter" / "README.md").read_text()
        assert "Team charter -- tigers" in charter_text
        assert "First-read checklist" in charter_text
        knowledge_text = (team / "knowledge" / "README.md").read_text()
        assert "Team knowledge -- tigers" in knowledge_text
        # AGENTS.md + CLAUDE.md: the auto-loaded vendor-neutral entry point
        assert (team / "AGENTS.md").exists()
        assert (team / "CLAUDE.md").exists()
        # .claude/ directory scaffolded
        assert (team / ".claude" / "settings.json").exists()
        settings_text = (team / ".claude" / "settings.json").read_text()
        # No env: nothing reads TIGERHARNESS_PERSONAS_CONFIG any more.
        assert "TIGERHARNESS_PERSONAS_CONFIG" not in settings_text
        assert "env" not in json.loads(settings_text)
        # Skills copied from package
        assert (team / ".claude" / "skills" / "slack-notify" / "SKILL.md").exists()
        # gitignore excludes secrets, the task queue's runtime state and
        # this machine's settings; the notebooks stay committed.
        gi_text = (team / ".gitignore").read_text()
        # Compare *pattern* lines, not raw text: the comments legitimately
        # mention paths that must stay tracked, so a substring check on the
        # whole file reads a comment as a rule.
        gi_rules = {
            line for line in (ln.strip() for ln in gi_text.splitlines())
            if line and not line.startswith("#")
        }
        assert "configs/.env" in gi_rules
        # The team-root task queue is runtime state; the leading slash pins
        # the rule to the root journal/.
        assert "/journal/" in gi_rules
        assert ".claude/settings.local.json" in gi_rules
        # tiger-memory retired (ADR 0014): no memories/ rules, no store
        # defaults, and the notebooks are committed.
        assert not [r for r in gi_rules if r.startswith("memories/")]
        assert ".claude/agent-memory/" not in gi_rules
        assert not (team / "configs" / "tiger-memory.defaults.yaml").exists()
        assert not (team / "memories").exists()
        # personas.yaml header references team name
        assert "Team: tigers" in (team / "configs" / "personas.yaml").read_text()
        # Base paths (8: gitignore, personas.yaml, .env, skills README,
        # charter README, knowledge README, AGENTS.md, CLAUDE.md) +
        # settings.json + 2 skills = 11.
        assert len(created) >= 11

    def test_entry_point_files_wired(self, tmp_path: Path):
        """AGENTS.md is the vendor-neutral entry point; CLAUDE.md imports
        it so Claude Code loads the same source. AGENTS.md must stay
        persona-name-agnostic (point at default_persona, not a hardcoded
        name) and keep the conditional rule that stops it overwriting a
        launcher-assigned persona."""
        team = tmp_path / "shohoku"
        create_team(team, include_slack=False)

        agents = (team / "AGENTS.md").read_text()
        # Team name interpolated, not a generic doc.
        assert "shohoku -- agent session bootstrap" in agents
        # Default resolved from personas.yaml, never a hardcoded name.
        assert "default_persona" in agents
        assert "configs/personas.yaml" in agents
        # Conditional rule: an already-assigned persona is not overwritten.
        assert "If your system prompt already names a specific" in agents
        # Routes to the charter (the operating manual) rather than duplicating it.
        assert "charter/README.md" in agents
        # The voice-only / no --driver caveat is preserved.
        assert "--driver" in agents
        # Regression: the generic template scaffolds arbitrary teams, so it
        # must not leak the Shohoku/Slam Dunk roster as hardcoded examples.
        for leaked in ("Rukawa", "Anzai", "Sakuragi", "Ayako"):
            assert leaked not in agents, f"template leaks persona name: {leaked}"

        claude = (team / "CLAUDE.md").read_text()
        # Thin pointer that imports the single source of truth.
        assert "@AGENTS.md" in claude

    def test_skip_slack(self, tmp_path: Path):
        team = tmp_path / "tigers"
        create_team(team, include_slack=False)
        assert not (team / "configs" / ".env").exists()
        assert (team / "configs" / "personas.yaml").exists()
        # charter + knowledge: scaffolded regardless of slack opt-in
        assert (team / "charter" / "README.md").exists()
        assert (team / "knowledge" / "README.md").exists()

    def test_charter_and_knowledge_seeded_for_team_name(self, tmp_path: Path):
        """Charter and knowledge READMEs interpolate the team name in
        their headers -- so the team isn't reading a generic doc."""
        team = tmp_path / "shohoku"
        create_team(team, include_slack=False)
        assert (
            "Team charter -- shohoku"
            in (team / "charter" / "README.md").read_text()
        )
        assert (
            "Team knowledge -- shohoku"
            in (team / "knowledge" / "README.md").read_text()
        )

    def test_charter_links_to_knowledge_index(self, tmp_path: Path):
        """The charter's 'Using team knowledge' section must point at
        ../knowledge/ so personas know where the reference base lives.
        Without this, the team's entry-point doc is incoherent."""
        team = tmp_path / "tigers"
        create_team(team, include_slack=False)
        charter = (team / "charter" / "README.md").read_text()
        assert "../knowledge/" in charter
        assert "INDEX.md" in charter

    def test_knowledge_readme_excludes_governance_and_journal(
        self, tmp_path: Path,
    ):
        """The knowledge README's 'doesn't belong here' list must
        explicitly mention `../charter/` (governance lives there, not
        here) and `../task_journal/` (runtime artifact). Without these
        pointers, the knowledge folder becomes a dumping ground."""
        team = tmp_path / "tigers"
        create_team(team, include_slack=False)
        kb = (team / "knowledge" / "README.md").read_text()
        assert "../charter/" in kb

    def test_first_read_order_project_before_notebook(
        self, tmp_path: Path,
    ):
        """The charter's first-read checklist puts the project's own
        README before the persona's notebook. A new persona needs to
        orient on the project first; its notes are most useful once that
        context is established. Nothing points at tiger-memory."""
        team = tmp_path / "tigers"
        create_team(team, include_slack=False)
        charter = (team / "charter" / "README.md").read_text()
        knowledge = (team / "knowledge" / "README.md").read_text()
        # Anchor on a substring unique to each step so the test pins
        # the ORDER, not just the existence of each line.
        project_idx = charter.find("project repo's top-level `README.md`")
        notebook_idx = charter.find(
            "`../.claude/agent-memory/<persona>/MEMORY.md`"
        )
        assert project_idx > 0, "project README step missing from charter"
        assert notebook_idx > 0, "notebook step missing from charter"
        assert project_idx < notebook_idx, (
            "first-read checklist has the notebook before project README "
            "-- new personas should orient on the project first"
        )
        for text in (charter, knowledge):
            assert "tiger-memory" not in text
            assert "briefing" not in text
            assert "memories/" not in text
        assert "`../.claude/agent-memory/<persona>/`" in knowledge

    def test_idempotent(self, tmp_path: Path):
        team = tmp_path / "tigers"
        create_team(team, include_slack=True)
        # Second run creates nothing
        created = create_team(team, include_slack=True)
        assert created == []


class TestScaffoldClaudeDir:
    """_scaffold_claude_dir creates .claude/settings.json + skills."""

    def test_settings_json_written(self, tmp_path: Path):
        team = tmp_path / "myteam"
        team.mkdir()
        created = _scaffold_claude_dir(team)
        settings = team / ".claude" / "settings.json"
        assert settings.exists()
        assert settings in created
        text = settings.read_text()
        assert json.loads(text) == {
            "hooks": {"PreToolUse": [HARD_LIMITS_HOOK_ENTRY],
                      "PostToolUse": [STOP_CHECK_HOOK_ENTRY],
                      "SessionStart": [BOARD_WATCH_HOOK_ENTRY]}}
        # Nothing machine-specific (T6 portability): the same checked-in
        # settings file must work on every machine.
        assert "myteam" not in text

    def test_add_persona_backfills_repos_yaml(self, tmp_path: Path):
        # Sakuragi (b2 defense): an existing pre-T6 team that re-runs
        # init to add a persona must adopt repos.yaml -- create_team
        # is not the only door into an aging team.
        team = tmp_path / "teams" / "oldteam"
        (team / "configs").mkdir(parents=True)
        (team / "configs" / "personas.yaml").write_text(
            "personas_dir: ../personas\npersonas: []\n"
        )
        add_persona(team, "newbie")
        assert (team / "configs" / "repos.yaml").exists()

    def test_repos_yaml_detection_hit(self, tmp_path: Path, capsys):
        # Layout: tmp/projects/{tigerharness, teams/myteam}
        proj = tmp_path / "projects" / "tigerharness"
        proj.mkdir(parents=True)
        # The REAL spelling -- the fixture must match reality or the
        # test verifies the code against itself (b2-haruko lesson).
        (proj / "pyproject.toml").write_text(
            '[project]\nname = "TigerHarness"\n'
        )
        team = tmp_path / "projects" / "teams" / "myteam"
        team.mkdir(parents=True)
        path = _scaffold_repos_yaml(team)
        assert path is not None and path.exists()
        text = path.read_text()
        assert "team_root: ." in text
        assert "project: ../../tigerharness" in text
        # Said, not silent: a new user whose clone sits nearby would
        # otherwise find their team pointed at it without being told.
        err = capsys.readouterr().err
        assert "names ../../tigerharness as the team's project" in err
        assert "TigerHarness checkout found nearby" in err

    def test_repos_yaml_detection_hit_lowercase_name(self, tmp_path: Path):
        proj = tmp_path / "projects" / "tigerharness"
        proj.mkdir(parents=True)
        (proj / "pyproject.toml").write_text(
            '[project]\nname = "tigerharness"\n'
        )
        team = tmp_path / "projects" / "teams" / "myteam"
        team.mkdir(parents=True)
        path = _scaffold_repos_yaml(team)
        assert path is not None
        assert "project: ../../tigerharness" in path.read_text()

    def test_detection_walks_past_odd_children(self, tmp_path: Path):
        # Non-dir sibling, dir without pyproject, unreadable pyproject
        # (a directory), then the real hit -- all in one walk.
        projects = tmp_path / "projects"
        (projects / "teams" / "myteam").mkdir(parents=True)
        (projects / "loose-file.txt").write_text("not a dir")
        (projects / "no-pyproject").mkdir()
        weird = projects / "weird"
        (weird / "pyproject.toml").mkdir(parents=True)  # read -> OSError
        proj = projects / "zz-tigerharness"
        proj.mkdir()
        (proj / "pyproject.toml").write_text(
            '[project]\nname = "TigerHarness"\n')
        team = projects / "teams" / "myteam"
        path = _scaffold_repos_yaml(team)
        assert path is not None
        assert "project: ../../zz-tigerharness" in path.read_text()

    def test_detection_tolerates_unreadable_pyproject_and_other_names(
        self, tmp_path: Path, monkeypatch,
    ):
        from tigerharness.init import _detect_project_dir
        projects = tmp_path / "projects"
        team = projects / "teams" / "myteam"
        team.mkdir(parents=True)
        other = projects / "aa-other"
        other.mkdir()
        (other / "pyproject.toml").write_text(
            '[project]\nname = "somethingelse"\n')
        secret = projects / "bb-secret"
        secret.mkdir()
        (secret / "pyproject.toml").write_text("locked")
        real_read = Path.read_text

        def flaky_read(self, *a, **k):
            if "bb-secret" in str(self):
                raise OSError("permission denied")
            return real_read(self, *a, **k)

        monkeypatch.setattr(Path, "read_text", flaky_read)
        proj = projects / "zz-tigerharness"
        proj.mkdir()
        (proj / "pyproject.toml").write_text(
            '[project]\nname = "TigerHarness"\n')
        assert _detect_project_dir(team) == proj

    def test_detection_tolerates_unstatable_sibling(
        self, tmp_path: Path, monkeypatch,
    ):
        """A level-mate whose entries can't even be stat()ed (e.g.
        /tmp's systemd-private-* dirs, mode 700 root-owned) must be
        skipped, not crash init: pathlib's is_file() re-raises EACCES
        -- only the ENOENT class is swallowed. Regression: found by
        the fresh-init smoke run against a real /tmp."""
        from tigerharness.init import _detect_project_dir
        projects = tmp_path / "projects"
        team = projects / "teams" / "myteam"
        team.mkdir(parents=True)
        locked = projects / "aa-locked"
        locked.mkdir()
        (locked / "pyproject.toml").write_text("secret")
        real_is_file = Path.is_file

        def denied_is_file(self):
            if "aa-locked" in str(self):
                raise PermissionError(13, "Permission denied", str(self))
            return real_is_file(self)

        monkeypatch.setattr(Path, "is_file", denied_is_file)
        proj = projects / "zz-tigerharness"
        proj.mkdir()
        (proj / "pyproject.toml").write_text(
            '[project]\nname = "TigerHarness"\n')
        assert _detect_project_dir(team) == proj

    def test_detection_tolerates_unlistable_parent(
        self, tmp_path: Path, monkeypatch,
    ):
        from tigerharness.init import _detect_project_dir
        import os
        team = tmp_path / "projects" / "teams" / "myteam"
        team.mkdir(parents=True)
        real_scandir = os.scandir

        def flaky_scandir(path):
            if os.path.basename(path) == "teams":
                raise OSError("denied")
            return real_scandir(path)

        monkeypatch.setattr(os, "scandir", flaky_scandir)
        # teams/ unlistable -> level skipped; nothing matches above.
        assert _detect_project_dir(team) is None

    def test_detection_probes_only_folders_with_a_pyproject(
        self, tmp_path: Path, monkeypatch,
    ):
        """A crowded level (a /tmp, a test run's base folder) costs one
        cheap probe per folder: the pathlib checks run only where a
        pyproject.toml is. Per folder they made init take seconds in
        the suite. The first hit in sorted order still wins, through a
        link too."""
        import os
        from tigerharness.init import _detect_project_dir
        projects = tmp_path / "projects"
        team = projects / "teams" / "myteam"
        team.mkdir(parents=True)
        for i in range(40):  # (sorted before the hit, so all are seen)
            (projects / f"aa-empty-{i:02d}").mkdir()
        checkout = tmp_path / "elsewhere" / "tigerharness"
        checkout.mkdir(parents=True)
        (checkout / "pyproject.toml").write_text(
            '[project]\nname = "tigerharness"\n')
        (projects / "bb-link").symlink_to(checkout)
        later = projects / "cc-tigerharness"
        later.mkdir()
        (later / "pyproject.toml").write_text(
            '[project]\nname = "tigerharness"\n')
        probed = []
        real_is_file = Path.is_file
        real_scandir = os.scandir

        def counting_is_file(self):
            probed.append(self.parent.name)
            return real_is_file(self)

        class LastNameFirst:
            """A listing in reverse sorted order: the search sorts."""

            def __init__(self, path):
                with real_scandir(path) as entries:
                    self.entries = sorted(entries, key=lambda e: e.name,
                                          reverse=True)

            def __enter__(self):
                return iter(self.entries)

            def __exit__(self, *exc):
                return False

        monkeypatch.setattr(Path, "is_file", counting_is_file)
        monkeypatch.setattr(os, "scandir", LastNameFirst)
        assert _detect_project_dir(team) == projects / "bb-link"
        assert probed == ["bb-link"]

    def test_detection_stops_at_filesystem_root(self):
        from tigerharness.init import _detect_project_dir
        from pathlib import Path as _P
        # parent == current short-circuits the walk; read-only probe.
        assert _detect_project_dir(_P("/")) is None

    def test_repos_yaml_detection_miss_writes_placeholder(
        self, tmp_path: Path, capsys,
    ):
        team = tmp_path / "teams" / "myteam"
        team.mkdir(parents=True)
        path = _scaffold_repos_yaml(team)
        assert path is not None
        text = path.read_text()
        assert "# project:" in text and "set me" in text
        assert "no project yet" in capsys.readouterr().err

    def test_project_is_the_folder_named(self, tmp_path: Path, capsys):
        """``--project`` beats a checkout nearby, and the guard reads it."""
        from tigerharness.hard_limits import _repos_paths
        near = tmp_path / "tigerharness"
        near.mkdir()
        (near / "pyproject.toml").write_text('[project]\nname = "TigerHarness"\n')
        site = tmp_path / "code" / "web site"
        site.mkdir(parents=True)
        args = ["--team", "t", "--persona", "a", "--yes", "--no-remote-control",
                "--dir", str(tmp_path / "teams"), "--project", str(site)]
        assert main(args) == 0
        team = tmp_path / "teams" / "t"
        assert site.resolve() in _repos_paths(team)
        assert near.resolve() not in _repos_paths(team)
        charter = (team / "charter" / "README.md").read_text()
        assert charter.count(f"`{site.resolve()}`") == 2
        assert charter.count("TODO") == 2  # the mission, what it does not own
        said = capsys.readouterr()
        assert "checkout found nearby" not in said.err
        assert "TODOs: the Mission, what it does not own\n" in said.out
        # Another persona: the team keeps its project, and says so.
        args[3] = "b"
        args[-1] = str(near)
        assert main(args) == 0
        assert "--project is ignored" in capsys.readouterr().err
        assert site.resolve() in _repos_paths(team)

    @pytest.mark.parametrize("name, why", [
        ("gone", "there is no such folder"), ("a # b", "takes a path of"),
        ("it's", "takes a path of"), ("end ", "takes a path of")])
    def test_a_project_the_file_cannot_name_is_refused(
        self, tmp_path: Path, capsys, name: str, why: str,
    ):
        if name != "gone":
            (tmp_path / name).mkdir()
        assert main(["--team", "t", "--persona", "a", "--yes",
                     "--no-remote-control", "--dir", str(tmp_path),
                     "--project", str(tmp_path / name)]) == 1
        assert why in capsys.readouterr().err
        assert not (tmp_path / "t").exists()

    def test_repos_yaml_never_clobbers_existing(self, tmp_path: Path):
        team = tmp_path / "myteam"
        (team / "configs").mkdir(parents=True)
        existing = team / "configs" / "repos.yaml"
        existing.write_text("team_root: .\nproject: /custom/spot\n")
        assert _scaffold_repos_yaml(team) is None
        assert existing.read_text() == "team_root: .\nproject: /custom/spot\n"

    def test_skills_copied(self, tmp_path: Path):
        team = tmp_path / "myteam"
        team.mkdir()
        created = _scaffold_claude_dir(team)
        assert (team / ".claude" / "skills" / "slack-notify" / "SKILL.md").exists()
        assert (
            team / ".claude" / "skills" / "tigerharness-basics" / "SKILL.md"
        ).exists()
        # At least settings.json + 2 skills
        assert len(created) >= 3

    def test_idempotent(self, tmp_path: Path):
        team = tmp_path / "myteam"
        team.mkdir()
        _scaffold_claude_dir(team)
        created = _scaffold_claude_dir(team)
        assert created == []

    # The next two point the installer at a folder of their own: with the
    # package's own folder renamed away for a moment, now and then a test
    # in another process (``-n``) read it just then and failed.

    def test_no_bundled_skills_dir_is_fine(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ):
        """When _bundled_skills doesn't exist, only settings.json and the
        three hooks are created."""
        import tigerharness.init as init_mod
        team = tmp_path / "myteam"
        team.mkdir()
        monkeypatch.setattr(init_mod, "_bundled_skills_dir",
                            lambda: tmp_path / "gone")
        created = _scaffold_claude_dir(team)
        # settings.json and the guard still created, but no skills
        assert (team / ".claude" / "settings.json").exists()
        assert not (team / ".claude" / "skills").exists()
        assert created == [
            team / "CLAUDE.md",
            team / ".claude" / "settings.json",
            team / ".claude" / "hooks" / "hard-limits.py",
            team / ".claude" / "hooks" / "board-watch.py",
            team / ".claude" / "hooks" / "stop-check.py",
        ]

    def test_skill_dir_without_skill_md_skipped(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ):
        """A subdirectory in _bundled_skills with no SKILL.md is skipped."""
        import tigerharness.init as init_mod
        team = tmp_path / "myteam"
        team.mkdir()
        fake_skills = tmp_path / "fake_skills"
        (fake_skills / "real-skill").mkdir(parents=True)
        (fake_skills / "real-skill" / "SKILL.md").write_text("# real\n")
        (fake_skills / "empty-dir").mkdir()  # no SKILL.md
        monkeypatch.setattr(init_mod, "_bundled_skills_dir",
                            lambda: fake_skills)
        _scaffold_claude_dir(team)
        # real-skill, NOT empty-dir (nor any of the package's own)
        assert [p.name for p in (team / ".claude" / "skills").iterdir()] == [
            "real-skill"]
        assert (team / ".claude" / "skills" / "real-skill" / "SKILL.md").exists()


# ---------------------------------------------------------------------------
# Journal write-guard PreToolUse hook wiring
# ---------------------------------------------------------------------------



class TestJournalGuardHelpers:
    """Unit coverage for the hook-merge helpers."""

class TestScaffoldClaudeDirExistingSettings:
    """_scaffold_claude_dir never rewrites an existing settings.json
    (idle-compact is configured per-lane in slack-bridge.yaml, never in
    settings.json). The create-when-missing path is covered by
    TestScaffoldClaudeDir.test_settings_json_written."""

    def test_existing_settings_left_untouched(self, tmp_path: Path):
        """An existing settings.json is preserved byte-for-byte --
        scaffolding never rewrites an operator's settings."""
        team = tmp_path / "tigers"
        (team / ".claude").mkdir(parents=True)
        settings_path = team / ".claude" / "settings.json"
        original = json.dumps({"env": {"KEEP": "1"}}) + "\n"
        settings_path.write_text(original, encoding="utf-8")
        created = _scaffold_claude_dir(team)
        assert settings_path not in created
        assert settings_path.read_text() == original
        # No idle/compact env key is ever injected.
        assert "COMPACT" not in settings_path.read_text().upper()

    def test_malformed_existing_settings_not_in_created(self, tmp_path: Path):
        team = tmp_path / "myteam"
        (team / ".claude").mkdir(parents=True)
        settings_path = team / ".claude" / "settings.json"
        settings_path.write_text("{ broken", encoding="utf-8")
        created = _scaffold_claude_dir(team)
        assert settings_path not in created
        assert settings_path.read_text() == "{ broken"


# ---------------------------------------------------------------------------
# add_persona / _append_persona_to_yaml
# ---------------------------------------------------------------------------

class TestAppendPersonaToYaml:
    def test_creates_file_when_missing(self, tmp_path: Path):
        yp = tmp_path / "configs" / "personas.yaml"
        assert _append_persona_to_yaml(yp, "chief", "desc", "tigers") is True
        text = yp.read_text()
        assert "Team: tigers" in text
        assert "- name: chief" in text
        assert 'description: "desc"' in text
        # The first persona added becomes the team's default.
        assert "default_persona: chief" in text

    def test_seeds_default_persona_into_empty_scaffold(self, tmp_path: Path):
        """create_team pre-writes preamble + vendor block + a bare
        `personas:` before the first recruit; that empty roster is not a
        hand-managed file, so the first recruit becomes default_persona
        exactly as on the fresh-file path (the AGENTS.md bootstrap and
        `journal new` without --persona both read that key)."""
        from tigerharness.init import _personas_yaml_header
        yp = tmp_path / "personas.yaml"
        yp.write_text(_personas_yaml_header("tigers", vendor="claude"))
        assert _append_persona_to_yaml(yp, "chief", "desc", "tigers") is True
        text = yp.read_text()
        assert "default_persona: chief" in text
        assert text.index("default_persona: chief") < text.index("personas:\n  - name: chief")
        # The vendor block written by create_team survives, once.
        assert text.count("default_vendor: claude") == 1
        # A second recruit does not touch it.
        assert _append_persona_to_yaml(yp, "scout", "desc", "tigers") is True
        assert yp.read_text().count("default_persona:") == 1

    def test_does_not_inject_default_persona_into_existing_file(
        self, tmp_path: Path,
    ):
        """An existing personas.yaml that has no default_persona: line
        is left alone -- silently mid-file editing could surprise an
        operator who's been managing the yaml by hand. default_persona
        is only seeded when this function creates a fresh file."""
        yp = tmp_path / "personas.yaml"
        yp.write_text("personas:\n  - name: scout\n")
        _append_persona_to_yaml(yp, "chief", "desc", "tigers")
        text = yp.read_text()
        # No default_persona injected.
        assert "default_persona:" not in text
        # Both personas still in the file.
        assert "- name: scout" in text
        assert "- name: chief" in text

    def test_does_not_clobber_existing_default_persona(
        self, tmp_path: Path,
    ):
        """If the yaml already has a default_persona: line, leave it
        alone -- the operator's choice wins over any change."""
        yp = tmp_path / "personas.yaml"
        yp.write_text(
            "default_persona: scout\n"
            "personas:\n  - name: scout\n"
        )
        _append_persona_to_yaml(yp, "chief", "desc", "tigers")
        text = yp.read_text()
        # Scout still the default; only one default_persona line.
        assert "default_persona: scout" in text
        assert text.count("default_persona:") == 1

    def test_appends_to_existing(self, tmp_path: Path):
        yp = tmp_path / "personas.yaml"
        yp.write_text("personas:\n  - name: scout\n")
        assert _append_persona_to_yaml(yp, "chief", "desc", "tigers") is True
        text = yp.read_text()
        assert "- name: scout" in text
        assert "- name: chief" in text

    def test_idempotent_when_present(self, tmp_path: Path):
        yp = tmp_path / "personas.yaml"
        yp.write_text("personas:\n  - name: chief\n")
        assert _append_persona_to_yaml(yp, "chief", "desc", "tigers") is False

    def test_handles_missing_trailing_newline(self, tmp_path: Path):
        yp = tmp_path / "personas.yaml"
        yp.write_text("personas:\n  - name: scout")  # no trailing \n
        _append_persona_to_yaml(yp, "chief", "desc", "tigers")
        text = yp.read_text()
        # No collapsed lines
        assert "scout\n  - name: chief" in text

    def test_idempotency_check_is_indent_anchored(self, tmp_path: Path):
        """Idempotency must not false-positive on substrings inside
        descriptions or comments. The check anchors on the 2-space
        indent that `_PERSONA_ENTRY` emits."""
        yp = tmp_path / "personas.yaml"
        # Description happens to contain the bare substring "- name: chief".
        yp.write_text(
            "personas:\n"
            "  - name: scout\n"
            "    description: \"reports to - name: chief upstream\"\n"
        )
        # Chief is NOT actually registered yet -- the substring is just noise.
        assert _append_persona_to_yaml(yp, "chief", "the boss", "tigers") is True
        text = yp.read_text()
        # Chief now appears as a real entry
        assert text.count("  - name: chief\n") == 1


class TestAddPersona:
    def test_creates_agent_file_and_registers(self, tmp_path: Path):
        team = tmp_path / "tigers"
        create_team(team, include_slack=False)
        created = add_persona(team, "chief")
        agent = team / ".claude" / "agents" / "chief.md"
        assert agent.exists()
        # ADR 0014: the agent file is the persona; no prompt.md, and no
        # tiger-memory store (its notebook is .claude/agent-memory/chief/).
        assert not (team / "personas").exists()
        assert not (team / "memories").exists()
        # registry updated
        text = (team / "configs" / "personas.yaml").read_text()
        assert "- name: chief" in text
        # both paths returned (agent file, yaml updated)
        assert created == [agent, team / "configs" / "personas.yaml"]

    def test_agent_file_front_matter(self, tmp_path: Path):
        """The first persona is the team default: its description is the
        roster's. Every later one says it is used only when named, so
        Claude Code does not hand it work on its own."""
        import yaml as _yaml
        team = tmp_path / "tigers"
        create_team(team, include_slack=False)
        add_persona(team, "chief",
                    description='the boss: says "go"')
        add_persona(team, "scout")

        def front(name: str) -> dict:
            text = (team / ".claude" / "agents" / f"{name}.md").read_text()
            head, sep, body = text[4:].partition("\n---\n\n")
            assert text.startswith("---\n") and sep
            assert body.startswith(f"You are {name}, part of team tigers.")
            return _yaml.safe_load(head)

        assert front("chief") == {
            "name": "chief", "description": 'the boss: says "go"',
            "model": "inherit", "memory": "project"}
        assert front("scout") == {
            "name": "scout", "model": "inherit", "memory": "project",
            "description": "Use only when the Operator or a task names "
                           "scout. scout on team tigers"}

    def test_agent_body_wires_charter_knowledge_and_notebook(
        self, tmp_path: Path,
    ):
        """The agent file wires in the team's charter + knowledge as the
        first thing a persona reads, and its own notebook -- not the
        tiger-memory briefing. Paths are team-root relative: the session
        runs at the team root."""
        team = tmp_path / "tigers"
        create_team(team, include_slack=False)
        add_persona(team, "chief")
        body = (team / ".claude" / "agents" / "chief.md").read_text()
        assert "Before you start work" in body
        assert "`charter/README.md`" in body
        # INDEX.md is the primary entry; README is the fallback.
        idx_pos = body.find("`knowledge/INDEX.md`")
        readme_pos = body.find("`knowledge/README.md`")
        assert 0 < idx_pos < readme_pos
        assert "`.claude/agent-memory/chief/`" in body
        assert "../" not in body
        assert "briefing" not in body

    def test_raises_when_persona_exists(self, tmp_path: Path):
        team = tmp_path / "tigers"
        create_team(team, include_slack=False)
        add_persona(team, "chief")
        with pytest.raises(ValueError, match="already exists"):
            add_persona(team, "chief")

    def test_custom_description(self, tmp_path: Path):
        team = tmp_path / "tigers"
        create_team(team, include_slack=False)
        add_persona(
            team, "chief",
            description="the boss",
        )
        assert 'description: "the boss"' in (team / "configs" / "personas.yaml").read_text()

    def test_default_description(self, tmp_path: Path):
        team = tmp_path / "tigers"
        create_team(team, include_slack=False)
        add_persona(team, "scout")
        text = (team / "configs" / "personas.yaml").read_text()
        assert 'description: "scout on team tigers"' in text

    def test_raises_when_an_older_prompt_exists(self, tmp_path: Path):
        """A persona from before ADR 0014 (prompt.md, no agent file) is
        not recreated: --refresh makes its agent file from the prompt."""
        team = tmp_path / "tigers"
        create_team(team, include_slack=False)
        (team / "personas" / "chief").mkdir(parents=True)
        (team / "personas" / "chief" / "prompt.md").write_text("old\n")
        with pytest.raises(ValueError, match="init --refresh"):
            add_persona(team, "chief")
        assert not (team / ".claude" / "agents" / "chief.md").exists()

    def test_raises_on_a_dangling_agent_file_link(self, tmp_path: Path):
        team = tmp_path / "tigers"
        create_team(team, include_slack=False)
        agents = team / ".claude" / "agents"
        agents.mkdir(parents=True)
        (agents / "chief.md").symlink_to(tmp_path / "nowhere.md")
        with pytest.raises(ValueError, match="already exists"):
            add_persona(team, "chief")

    def test_refuses_a_spaced_name(self, tmp_path: Path):
        """A direct caller gets the same rule as the CLI."""
        with pytest.raises(ValueError, match="no spaces"):
            add_persona(tmp_path / "tigers", "Chuan Ying")
        assert not (tmp_path / "tigers").exists()

    def test_works_without_pre_created_team(self, tmp_path: Path):
        """add_persona creates the personas.yaml even when team scaffold is absent."""
        team = tmp_path / "tigers"
        # No create_team call -- add_persona handles fresh dir.
        created = add_persona(team, "chief")
        assert (team / ".claude" / "agents" / "chief.md").exists()
        assert (team / "configs" / "personas.yaml").exists()
        # agent file + yaml + backfilled repos.yaml = 3 paths
        assert len(created) == 3
        assert (team / "configs" / "repos.yaml").exists()

    def test_partial_recovery_yaml_present(self, tmp_path: Path):
        """If the yaml entry exists but the agent file does not,
        add_persona creates only the agent file (idempotent on yaml)."""
        team = tmp_path / "tigers"
        create_team(team, include_slack=False)
        # Pre-add the yaml entry
        yp = team / "configs" / "personas.yaml"
        yp.write_text(yp.read_text() + "  - name: chief\n    cwd: .\n")

        created = add_persona(team, "chief")
        # Only the agent file was newly created
        assert created == [team / ".claude" / "agents" / "chief.md"]


# ---------------------------------------------------------------------------
# Interactive prompts
# ---------------------------------------------------------------------------

class TestPromptText:
    def test_returns_input(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(builtins, "input", lambda _: "scout")
        assert _prompt_text("name") == "scout"

    def test_returns_default_on_empty(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(builtins, "input", lambda _: "")
        assert _prompt_text("name", default="chief") == "chief"

    def test_strips_whitespace(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(builtins, "input", lambda _: "  scout  ")
        assert _prompt_text("name") == "scout"

    def test_reprompts_when_blank_and_no_default(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        answers = iter(["", "  ", "chief"])
        monkeypatch.setattr(builtins, "input", lambda _: next(answers))
        assert _prompt_text("name") == "chief"


class TestPromptYesNo:
    @pytest.mark.parametrize("ans,expected", [
        ("y", True), ("Y", True), ("yes", True), ("YES", True),
        ("n", False), ("N", False), ("no", False), ("NO", False),
    ])
    def test_explicit_answers(
        self, monkeypatch: pytest.MonkeyPatch, ans: str, expected: bool
    ):
        monkeypatch.setattr(builtins, "input", lambda _: ans)
        assert _prompt_yes_no("?", default=True) is expected

    def test_default_true_on_empty(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(builtins, "input", lambda _: "")
        assert _prompt_yes_no("?", default=True) is True

    def test_default_false_on_empty(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(builtins, "input", lambda _: "")
        assert _prompt_yes_no("?", default=False) is False

    def test_reprompts_on_garbage(self, monkeypatch: pytest.MonkeyPatch):
        answers = iter(["maybe", "huh", "y"])
        monkeypatch.setattr(builtins, "input", lambda _: next(answers))
        assert _prompt_yes_no("?", default=False) is True


class TestPromptChoice:
    def test_picks_choice(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ):
        monkeypatch.setattr(builtins, "input", lambda _: "2")
        assert _prompt_choice("Pick", ["a", "b", "c"], default_idx=0) == 1

    def test_default_on_empty(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ):
        monkeypatch.setattr(builtins, "input", lambda _: "")
        assert _prompt_choice("Pick", ["a", "b"], default_idx=1) == 1

    def test_reprompts_on_invalid(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ):
        answers = iter(["abc", "99", "0", "1"])
        monkeypatch.setattr(builtins, "input", lambda _: next(answers))
        assert _prompt_choice("Pick", ["a", "b"], default_idx=0) == 0


# ---------------------------------------------------------------------------
# init() orchestration -- non-interactive paths
# ---------------------------------------------------------------------------

class TestInitNonInteractive:
    def test_new_team_and_persona(self, tmp_path: Path):
        team_dir, persona, created = init(
            persona="chief",
            team="tigers",
            include_slack=True,
            search_root=tmp_path,
        )
        assert persona == "chief"
        assert team_dir == (tmp_path / "tigers").resolve()
        assert (team_dir / ".claude" / "agents" / "chief.md").exists()
        assert (team_dir / "configs" / "personas.yaml").exists()
        assert (team_dir / "configs" / ".env").exists()
        # tiger-memory retired (ADR 0014): no store, no store config.
        assert not (team_dir / "memories").exists()
        assert not (team_dir / "configs" / "tiger-memory.defaults.yaml").exists()
        assert created

    def test_no_slack(self, tmp_path: Path):
        team_dir, _, _ = init(
            persona="scout",
            team="tigers",
            include_slack=False,
            search_root=tmp_path,
        )
        assert not (team_dir / "configs" / ".env").exists()
        assert (team_dir / ".claude" / "agents" / "scout.md").exists()

    def test_adds_to_existing_team(self, tmp_path: Path):
        init(
            persona="chief",
            team="tigers",
            include_slack=False,
            search_root=tmp_path,
        )
        # Second persona joins same team
        team_dir, _, _ = init(
            persona="scout",
            team="tigers",
            include_slack=False,
            search_root=tmp_path,
        )
        text = (team_dir / "configs" / "personas.yaml").read_text()
        assert "- name: chief" in text
        assert "- name: scout" in text

    def test_personas_yaml_has_no_bridge_fields(self, tmp_path: Path):
        """`personas_dir`, `cwd`, `prompt_file` and `extra.add_dirs` were
        read only by the retired bridge (phase 5); a new roster carries
        none of them, not even as a commented hint."""
        team_dir, _, _ = init(
            persona="chief", team="tigers",
            include_slack=False,
            search_root=tmp_path,
        )
        text = (team_dir / "configs" / "personas.yaml").read_text()
        for field in ("personas_dir", "cwd:", "prompt_file", "add_dirs",
                      "extra:", "slack-bridge"):
            assert field not in text, field
        assert "  - name: chief\n" in text
        assert "../.claude/agents/<name>.md" in text
        readme = (team_dir / "skills" / "README.md").read_text()
        assert "add_dirs" not in readme

    def test_slack_prompt_skipped_when_env_exists(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """Re-running init on a team whose .env exists must not re-ask."""
        # Seed team with .env
        init(
            persona="chief", team="tigers",
            include_slack=True,
            search_root=tmp_path,
        )
        # Now add scout interactively: nothing is asked (no memory
        # question since tiger-memory retired; slack is not re-asked).
        def _no_prompt(prompt):
            raise AssertionError(f"unexpected prompt: {prompt}")
        monkeypatch.setattr(builtins, "input", _no_prompt)
        team_dir, _, _ = init(
            persona="scout", team="tigers",
            search_root=tmp_path,
        )
        # .env still exists, scout was added, no errors
        assert (team_dir / "configs" / ".env").exists()
        assert (team_dir / ".claude" / "agents" / "scout.md").exists()

    def test_existing_team_slack_request_creates_env(self, tmp_path: Path):
        init(
            persona="chief",
            team="tigers",
            include_slack=False,
            search_root=tmp_path,
        )
        # Add scout WITH slack now -- .env should appear
        team_dir, _, _ = init(
            persona="scout",
            team="tigers",
            include_slack=True,
            search_root=tmp_path,
        )
        assert (team_dir / "configs" / ".env").exists()

    def test_raises_on_duplicate_persona(self, tmp_path: Path):
        init(
            persona="chief",
            team="tigers",
            include_slack=False,
            search_root=tmp_path,
        )
        with pytest.raises(ValueError, match="already exists"):
            init(
                persona="chief",
                team="tigers",
                include_slack=False,
                search_root=tmp_path,
            )

    def test_custom_team_dir(self, tmp_path: Path):
        custom = tmp_path / "elsewhere" / "mybox"
        team_dir, _, _ = init(
            persona="chief",
            team_dir=custom,
            include_slack=False,
            search_root=tmp_path,
        )
        assert team_dir == custom.resolve()
        assert team_dir.name == "mybox"
        assert (team_dir / ".claude" / "agents" / "chief.md").exists()

    def test_team_dir_with_explicit_team_name(self, tmp_path: Path):
        custom = tmp_path / "elsewhere"
        team_dir, _, _ = init(
            persona="chief",
            team="tigers",
            team_dir=custom,
            include_slack=False,
            search_root=tmp_path,
        )
        # team_dir override wins; team name is just used for templates
        assert team_dir == custom.resolve()


# ---------------------------------------------------------------------------
# init() orchestration -- interactive paths
# ---------------------------------------------------------------------------

class TestInitInteractive:
    def test_full_interactive_no_existing_teams(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """Interactive prompts in order: persona name -> team name ->
        slack y/n. The multi-team question went with the bridge (phase 5),
        the memory question with tiger-memory (phase 6): the answers run
        out if anything else is asked."""
        answers = iter([
            "chief",     # persona name
            "tigers",    # team name (new)
            "y",         # slack? yes
        ])
        monkeypatch.setattr(builtins, "input", lambda _: next(answers))
        team_dir, persona, created = init(search_root=tmp_path)
        assert persona == "chief"
        assert not (team_dir / "memories").exists()
        assert team_dir.name == "tigers"
        assert (team_dir / ".claude" / "agents" / "chief.md").exists()
        # No bridge index or lane file, whatever the Slack answer.
        assert not (tmp_path / "slack-bridge.yaml").exists()
        assert not (team_dir / "configs" / "slack-bridge.yaml").exists()

    def test_interactive_picks_existing_team(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        # Seed an existing team
        init(
            persona="scout",
            team="tigers",
            include_slack=False,
            search_root=tmp_path,
        )
        answers = iter([
            "chief",     # persona name
            "1",         # choose first existing team
            "n",         # slack? no
        ])
        monkeypatch.setattr(builtins, "input", lambda _: next(answers))
        team_dir, persona, _ = init(search_root=tmp_path)
        assert persona == "chief"
        assert team_dir.name == "tigers"
        assert "- name: scout" in (team_dir / "configs" / "personas.yaml").read_text()
        assert "- name: chief" in (team_dir / "configs" / "personas.yaml").read_text()

    def test_interactive_create_new_team_with_existing_present(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        # Seed an existing team
        init(
            persona="scout",
            team="tigers",
            include_slack=False,
            search_root=tmp_path,
        )
        answers = iter([
            "alpha",     # persona name
            "2",         # choose "Create new team"
            "lions",     # new team name
            "n",         # slack? no
        ])
        monkeypatch.setattr(builtins, "input", lambda _: next(answers))
        team_dir, _, _ = init(search_root=tmp_path)
        assert team_dir.name == "lions"
        assert (team_dir / ".claude" / "agents" / "alpha.md").exists()
        # original team untouched
        assert (tmp_path / "tigers" / ".claude" / "agents" / "scout.md").exists()


# ---------------------------------------------------------------------------
# _format_path
# ---------------------------------------------------------------------------

class TestFormatPath:
    def test_relative_under_base(self, tmp_path: Path):
        p = tmp_path / "x" / "y.txt"
        assert _format_path(p, tmp_path) == "x/y.txt"

    def test_outside_base_returns_absolute(self, tmp_path: Path):
        p = Path("/etc/hosts")
        assert _format_path(p, tmp_path) == "/etc/hosts"


class TestCommandPrefix:
    """`_command_prefix()` returns "uv run " when `tigerharness` isn't on PATH.

    Driven entirely by `shutil.which("tigerharness")`. We monkeypatch
    that lookup so the tests are independent of the host environment.
    """

    def test_on_path_returns_empty(self, monkeypatch: pytest.MonkeyPatch):
        from tigerharness import init as init_mod
        monkeypatch.setattr(
            init_mod.shutil, "which",
            lambda name: "/usr/local/bin/tigerharness" if name == "tigerharness" else None,
        )
        assert _command_prefix() == ""

    def test_off_path_returns_uv_run(self, monkeypatch: pytest.MonkeyPatch):
        from tigerharness import init as init_mod
        monkeypatch.setattr(init_mod.shutil, "which", lambda name: None)
        assert _command_prefix() == "uv run "

    def test_under_uv_run_returns_uv_run(self, monkeypatch: pytest.MonkeyPatch):
        """`uv run` puts `.venv/bin` on this process's PATH, not on the
        shell the user pastes the hint into."""
        from tigerharness import init as init_mod
        monkeypatch.setattr(
            init_mod.shutil, "which",
            lambda name: "/teams/.venv/bin/tigerharness")
        monkeypatch.setenv("UV_RUN_RECURSION_DEPTH", "1")
        assert _command_prefix() == "uv run "


# ---------------------------------------------------------------------------
# CLI main()
# ---------------------------------------------------------------------------

class TestMain:
    def test_non_interactive_yes(self, tmp_path: Path, capsys: pytest.CaptureFixture):
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief",
            "--team", "tigers",
            "--yes",
        ])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Created" in out
        assert (tmp_path / "tigers" / ".claude" / "agents" / "chief.md").exists()
        assert (tmp_path / "tigers" / "configs" / ".env").exists()
        assert not (tmp_path / "tigers" / "memories").exists()

    def test_no_slack_flag(self, tmp_path: Path):
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "scout",
            "--team", "tigers",
            "--no-slack",
            "--yes",
        ])
        assert rc == 0
        assert not (tmp_path / "tigers" / "configs" / ".env").exists()

    def test_no_memory_flag_is_gone(self, tmp_path: Path, capsys):
        """Phase 6 retired tiger-memory, and with it `--no-memory`: a
        usage error now (an accepted break, listed in
        docs/upgrading.md)."""
        with pytest.raises(SystemExit) as exc:
            main(["--dir", str(tmp_path), "--persona", "scout",
                  "--team", "tigers", "--no-memory", "--yes"])
        assert exc.value.code == 2
        assert "unrecognized arguments: --no-memory" in capsys.readouterr().err
        assert not (tmp_path / "tigers").exists()

    def test_yes_without_persona_defaults_to_assistant(self, tmp_path: Path):
        rc = main(["--dir", str(tmp_path), "--team", "tigers", "--yes",
                   "--no-slack"])
        assert rc == 0
        assert (tmp_path / "tigers" / ".claude" / "agents" / "assistant.md"
                ).exists()

    @pytest.mark.parametrize("flag", ["--multi-team", "--no-multi-team"])
    def test_multi_team_flags_are_gone(self, tmp_path: Path, capsys, flag):
        """Phase 5 retired the bridge, and with it multi-team mode: both
        flags are usage errors now (an accepted break, listed in
        docs/upgrading.md)."""
        with pytest.raises(SystemExit) as exc:
            main(["--dir", str(tmp_path), "--persona", "scout",
                  "--team", "tigers", flag, "--yes"])
        assert exc.value.code == 2
        assert f"unrecognized arguments: {flag}" in capsys.readouterr().err
        assert not (tmp_path / "tigers").exists()

    def test_yes_defaults_to_first_existing_team(self, tmp_path: Path):
        """With --yes and no --team, the first existing team is used
        deterministically -- no prompt, no EOFError."""
        # Seed
        main([
            "--dir", str(tmp_path),
            "--persona", "scout",
            "--team", "tigers",
            "--yes", "--no-slack",
        ])
        # Now without --team
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief",
            "--yes", "--no-slack",
        ])
        assert rc == 0
        assert (tmp_path / "tigers" / ".claude" / "agents" / "chief.md").exists()
        # No second team was spuriously created (check directories only).
        team_dirs = sorted(p.name for p in tmp_path.iterdir() if p.is_dir())
        assert team_dirs == ["tigers"]

    def test_invalid_persona_name_returns_1(
        self, tmp_path: Path, capsys: pytest.CaptureFixture
    ):
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "bad/name",
            "--team", "tigers",
            "--yes",
        ])
        assert rc == 1
        assert "invalid persona name" in capsys.readouterr().err

    def test_invalid_team_name_returns_1(
        self, tmp_path: Path, capsys: pytest.CaptureFixture
    ):
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief",
            "--team", "../escape",
            "--yes",
        ])
        assert rc == 1
        assert "invalid team name" in capsys.readouterr().err

    def test_duplicate_persona_returns_1(
        self, tmp_path: Path, capsys: pytest.CaptureFixture
    ):
        main([
            "--dir", str(tmp_path),
            "--persona", "chief", "--team", "tigers", "--yes",
        ])
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief", "--team", "tigers", "--yes",
        ])
        assert rc == 1
        err = capsys.readouterr().err
        assert "already exists" in err

    def test_keyboard_interrupt_returns_130(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture,
    ):
        def _interrupt(_):
            raise KeyboardInterrupt
        monkeypatch.setattr(builtins, "input", _interrupt)
        rc = main(["--dir", str(tmp_path)])
        assert rc == 130
        assert "aborted" in capsys.readouterr().err

    def test_eof_returns_130(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ):
        def _eof(_):
            raise EOFError
        monkeypatch.setattr(builtins, "input", _eof)
        rc = main(["--dir", str(tmp_path)])
        assert rc == 130

    def test_team_dir_arg(self, tmp_path: Path):
        custom = tmp_path / "boxes" / "mybox"
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief",
            "--team-dir", str(custom),
            "--yes",
        ])
        assert rc == 0
        assert (custom / ".claude" / "agents" / "chief.md").exists()

    def test_via_top_level_cli(self, tmp_path: Path):
        from tigerharness.cli import main as cli_main
        rc = cli_main([
            "init",
            "--dir", str(tmp_path),
            "--persona", "scout",
            "--team", "tigers",
            "--yes",
        ])
        assert rc == 0
        assert (tmp_path / "tigers" / ".claude" / "agents" / "scout.md").exists()

    def test_next_steps_output_includes_paths(
        self, tmp_path: Path, capsys: pytest.CaptureFixture
    ):
        main([
            "--dir", str(tmp_path),
            "--persona", "chief",
            "--team", "tigers",
            "--yes",
        ])
        out = capsys.readouterr().out
        assert "Next steps" in out
        assert "tigers/.claude/agents/chief.md" in out
        # Charter customization gets a nudge on first scaffold -- the
        # seeded charter ships with TODO markers users often forget.
        assert "tigers/charter/README.md" in out
        assert "Mission" in out
        assert "tigers/configs/.env" in out
        # tiger-memory retired (ADR 0014): no memory config to review.
        assert "tiger-memory" not in out and "memories/" not in out
        # F-1: the commands work as printed: cd into the team (absolute
        # here, since the team is not below the working directory), then
        # journal new; no env var to export.
        assert ("  To run tasks (the journal), from the team folder:\n"
                f"    cd {tmp_path / 'tigers'}\n") in out
        assert "export" not in out and "PERSONAS_CONFIG" not in out
        assert "journal new --persona chief --prd <brief.md>" in out

    def test_next_steps_work_as_printed(self, tmp_path: Path, capsys,
                                        monkeypatch):
        from tigerharness.journal.cli import main as journal_main
        monkeypatch.chdir(tmp_path)
        assert main(["--persona", "chief", "--team", "tigers",
                     "--yes"]) == 0
        lines = capsys.readouterr().out.splitlines()
        cd = lines.index("    cd tigers")
        command = lines[cd + 1].split("journal ", 1)[1].split()
        brief = tmp_path / "brief.md"
        brief.write_text("# First task\n")
        command[command.index("<brief.md>")] = str(brief)
        monkeypatch.chdir(tmp_path / "tigers")
        assert journal_main(command) == 0
        assert len(list((tmp_path / "tigers" / "journal" / "active"
                         ).iterdir())) == 1

    def test_next_steps_charter_nudge_only_on_first_scaffold(
        self, tmp_path: Path, capsys: pytest.CaptureFixture
    ):
        """The charter-customization step appears the first time a team
        is scaffolded (the TODOs are fresh), but NOT on re-runs (the
        team may have already filled in the charter). Tying the nudge
        to ``charter in created`` prevents nagging existing teams."""
        # First run: charter step should appear.
        main([
            "--dir", str(tmp_path),
            "--persona", "chief",
            "--team", "tigers",
            "--yes",
        ])
        first_out = capsys.readouterr().out
        assert "tigers/charter/README.md" in first_out

        # Second run: add another persona to the same team. Charter
        # already exists, so the nudge must NOT fire again.
        main([
            "--dir", str(tmp_path),
            "--persona", "scout",
            "--team", "tigers",
            "--yes",
        ])
        second_out = capsys.readouterr().out
        assert "tigers/charter/README.md" not in second_out
        # Confirm the run actually did something else (sanity check
        # the re-run wasn't a no-op that would trivially pass).
        assert "tigers/.claude/agents/scout.md" in second_out

    @pytest.mark.parametrize("goal", [None, "Keep the site fast"])
    def test_next_steps_names_only_the_todos_left(
        self, tmp_path: Path, capsys: pytest.CaptureFixture, goal,
    ):
        """--goal fills the Mission: the charter step must not send a new
        user looking for a Mission TODO the file no longer has."""
        main(["--dir", str(tmp_path), "--persona", "chief", "--team",
              "tigers", "--no-remote-control", "--yes",
              *(["--goal", goal] if goal else [])])
        out = capsys.readouterr().out
        charter = (tmp_path / "tigers" / "charter" / "README.md").read_text()
        step = next(line for line in out.splitlines() if "Customize" in line)
        assert "the project the team owns, what it does not own" in step
        assert ("the Mission" in step) is (goal is None)
        assert ("> TODO:" in charter) is (goal is None)

    def test_next_steps_uses_uv_run_prefix_when_off_path(
        self, tmp_path: Path, capsys: pytest.CaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """In a `uv add` install, `tigerharness` is in .venv/bin (off PATH).
        The "To run tasks" snippet must prefix the runnable command with
        `uv run` so copy-paste from the user's shell actually works."""
        from tigerharness import init as init_mod
        monkeypatch.setattr(init_mod.shutil, "which", lambda name: None)
        main([
            "--dir", str(tmp_path),
            "--persona", "chief",
            "--team", "tigers",
            "--yes",
        ])
        out = capsys.readouterr().out
        assert "uv run tigerharness journal new --persona chief" in out
        # Every `tigerharness <subcommand>` invocation must be prefixed.
        assert (
            out.count("tigerharness journal new")
            == out.count("uv run tigerharness journal new")
        )

    def test_next_steps_uses_bare_command_when_on_path(
        self, tmp_path: Path, capsys: pytest.CaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """When `tigerharness` is on PATH (pip / pipx / uv tool install),
        no `uv run` prefix is needed -- printed commands stay bare."""
        from tigerharness import init as init_mod
        monkeypatch.setattr(
            init_mod.shutil, "which",
            lambda name: "/usr/local/bin/tigerharness" if name == "tigerharness" else None,
        )
        main([
            "--dir", str(tmp_path),
            "--persona", "chief",
            "--team", "tigers",
            "--yes",
        ])
        out = capsys.readouterr().out
        # The journal scaffold is the Next Steps hint.
        assert "tigerharness journal new --persona chief" in out
        assert "uv run tigerharness" not in out

    def test_next_steps_numbering_is_sequential_no_gaps(
        self, tmp_path: Path, capsys: pytest.CaptureFixture
    ):
        """Skipping --no-slack must not leave a gap in the numbered list.
        On a fresh team scaffold that leaves two steps: edit the agent
        file, customize the seeded charter (tiger-memory's optional
        review step went with it in phase 6)."""
        main([
            "--dir", str(tmp_path),
            "--persona", "chief",
            "--team", "tigers",
            "--no-slack",
            "--yes",
        ])
        out = capsys.readouterr().out
        assert "  1. Edit" in out
        assert "  2. Customize" in out
        assert "  3." not in out
        # And no .env step (it was skipped)
        assert "Fill in" not in out

    def test_nothing_to_do_branch(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture,
    ):
        """If init() returns an empty created list, main prints 'Nothing to do'."""
        from tigerharness import init as init_mod
        team = (tmp_path / "tigers").resolve()

        def _stub(**_kwargs):
            return team, "chief", []

        monkeypatch.setattr(init_mod, "init", _stub)
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief", "--team", "tigers", "--yes",
        ])
        assert rc == 0
        assert "Nothing to do" in capsys.readouterr().out


class TestRefreshSkills:
    """`tigerharness init --refresh-skills` brings an existing team's
    bundled skills current without touching personas: installs missing
    skills, refreshes any skill byte-identical to a previously-shipped
    version, and leaves hand-edited skills alone. Idempotent."""

    def test_installs_missing_bundled_skills(
        self, tmp_path: Path, capsys: pytest.CaptureFixture,
    ):
        # First scaffold a team via --yes (this copies whatever skills
        # were bundled at that moment).
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief", "--team", "tigers", "--yes",
        ])
        assert rc == 0
        team_dir = tmp_path / "tigers"
        # Remove a bundled skill from the team to simulate "team was
        # scaffolded BEFORE this skill was added to the bundle."
        target = team_dir / ".claude" / "skills" / "journal-new" / "SKILL.md"
        if target.exists():
            target.unlink()
            target.parent.rmdir()
        capsys.readouterr()
        # Refresh should reinstall it.
        rc = main(["--dir", str(tmp_path), "--refresh-skills"])
        assert rc == 0
        assert target.is_file()
        out = capsys.readouterr().out
        assert "Installed" in out
        assert "journal-new" in out

    def test_refresh_installs_tigerharness_basics(
        self, tmp_path: Path, capsys: pytest.CaptureFixture,
    ):
        """A team scaffolded before the tigerharness-basics skill existed
        picks it up via --refresh-skills (the brief's acceptance path)."""
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief", "--team", "tigers", "--yes",
        ])
        assert rc == 0
        team_dir = tmp_path / "tigers"
        target = (
            team_dir / ".claude" / "skills" / "tigerharness-basics"
            / "SKILL.md"
        )
        assert target.is_file()  # fresh scaffold already installs it
        target.unlink()
        target.parent.rmdir()
        capsys.readouterr()
        rc = main(["--dir", str(tmp_path), "--refresh-skills"])
        assert rc == 0
        assert target.is_file()
        out = capsys.readouterr().out
        assert "Installed" in out
        assert "tigerharness-basics" in out

    def test_idempotent_when_nothing_missing(
        self, tmp_path: Path, capsys: pytest.CaptureFixture,
    ):
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief", "--team", "tigers", "--yes",
        ])
        assert rc == 0
        capsys.readouterr()
        rc = main(["--dir", str(tmp_path), "--refresh-skills"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Nothing to do" in out

    def test_does_not_clobber_hand_edited_skill(self, tmp_path: Path):
        """If the team has a hand-edited SKILL.md, refresh leaves it
        alone -- the operator's local edit always wins."""
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief", "--team", "tigers", "--yes",
        ])
        assert rc == 0
        target = (
            tmp_path / "tigers" / ".claude" / "skills"
            / "journal-new" / "SKILL.md"
        )
        target.write_text("# hand-edited; do not overwrite\n")
        rc = main(["--dir", str(tmp_path), "--refresh-skills"])
        assert rc == 0
        assert "do not overwrite" in target.read_text()

    def test_refresh_updates_unmodified_prior_and_keeps_handedited(
        self, tmp_path: Path, capsys: pytest.CaptureFixture,
        registry,
    ):
        """A skill byte-identical to a *prior shipped* version is refreshed
        to the current bundled version (the team never customized it);
        a hand-edited skill is left alone."""
        import hashlib
        from pathlib import Path as _Path
        import tigerharness.init as _init

        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief", "--team", "tigers", "--yes",
        ])
        assert rc == 0
        skills = tmp_path / "tigers" / ".claude" / "skills"
        dj = skills / "drive-journal" / "SKILL.md"
        jn = skills / "journal-new" / "SKILL.md"
        # drive-journal: overwrite with a synthetic *prior shipped* version.
        prior = "# drive-journal -- an earlier shipped version\n"
        dj.write_text(prior)
        # journal-new: a genuine hand-edit (matches no shipped version).
        jn.write_text("# hand-edited journal-new\nkeep me\n")
        registry(shipped.skill("drive-journal"),
                 hashlib.sha256(prior.encode()).hexdigest())
        capsys.readouterr()
        rc = main(["--dir", str(tmp_path), "--refresh-skills"])
        assert rc == 0
        # drive-journal refreshed to the exact current bundled content.
        bundled = (
            _Path(_init.__file__).parent / "_bundled_skills"
            / "drive-journal" / "SKILL.md"
        ).read_text(encoding="utf-8")
        assert dj.read_text(encoding="utf-8") == bundled
        # journal-new hand-edit preserved.
        assert "keep me" in jn.read_text()
        out = capsys.readouterr().out
        assert "Refreshed" in out
        assert "Left" in out and "hand-edited" in out

    def _retired_team(self, tmp_path, registry, body):
        """A scaffolded team holding a copy of a retired skill, whose only
        shipped version (for this test) is ``version``."""
        import hashlib

        assert main([
            "--dir", str(tmp_path),
            "--persona", "chief", "--team", "tigers", "--yes",
        ]) == 0
        version = "# journal-autodrive -- a shipped version\n"
        registry(shipped.skill("journal-autodrive"),
                 hashlib.sha256(version.encode()).hexdigest())
        target = (tmp_path / "tigers" / ".claude" / "skills"
                  / "journal-autodrive" / "SKILL.md")
        target.parent.mkdir(parents=True)
        target.write_text(version if body is None else body, encoding="utf-8")
        return target

    def test_refresh_removes_an_unedited_retired_skill(
        self, tmp_path: Path, capsys: pytest.CaptureFixture,
        registry,
    ):
        target = self._retired_team(tmp_path, registry, None)
        capsys.readouterr()
        assert main(["--dir", str(tmp_path), "--refresh"]) == 0
        assert not target.exists() and not target.parent.exists()
        out = capsys.readouterr().out
        assert "Removed 1 retired skill(s)" in out
        assert "journal-autodrive" in out
        # Idempotent: the second run has nothing left to retire.
        assert main(["--dir", str(tmp_path), "--refresh"]) == 0
        assert "Nothing to do" in capsys.readouterr().out

    def test_refresh_keeps_an_edited_retired_skill_and_says_so(
        self, tmp_path: Path, capsys: pytest.CaptureFixture,
        registry,
    ):
        target = self._retired_team(tmp_path, registry, "# mine\nkeep\n")
        capsys.readouterr()
        assert main(["--dir", str(tmp_path), "--refresh"]) == 0
        assert target.read_text(encoding="utf-8") == "# mine\nkeep\n"
        out = capsys.readouterr().out
        assert "note: retired, left in place: " in out
        assert "journal-autodrive" in out
        assert "Nothing to do" in out  # nothing else changed

    def test_retiring_keeps_a_folder_that_holds_other_files(
        self, tmp_path: Path, registry,
    ):
        target = self._retired_team(tmp_path, registry, None)
        (target.parent / "notes.md").write_text("team notes\n")
        assert main(["--dir", str(tmp_path), "--refresh"]) == 0
        assert not target.exists()
        assert (target.parent / "notes.md").is_file()

    def test_plain_init_never_retires(
        self, tmp_path: Path, registry,
    ):
        """Without ``--refresh`` existing files are never touched, and a
        retired skill's copy is one of them."""
        import tigerharness.init as _init

        target = self._retired_team(tmp_path, registry, None)
        sync = _init.install_bundled_skills(tmp_path / "tigers")
        assert target.is_file() and not sync.retired_removed

    @pytest.mark.parametrize("name, last_ship", [
        # e8c4aae, the last ship (v0.6.0-v0.6.2)
        ("journal-autodrive",
         "7d0a00959dd208f66a685fd7515f114b181a5000ba7b5f1f8fc9b4e5be35a7c6"),
        # ce7c31b, the last ship (v0.6.0-v0.6.2); Shohoku's copy is this one
        ("workflow-append-steps",
         "231e5ad5fb3f75be6590455824887fc2a58e1340a14255b0e7a3c29b39228e14"),
        # 34a1609, the last commit on this branch to carry it
        ("sweep-memory",
         "4476204178cc5946e670b4bf6262b986af2d8ee67cd187fd80f402bf225fe91e"),
        # e8c4aae, the last release (v0.6.0-v0.6.2); Shohoku's copy is this one
        ("sweep-memory",
         "fed46d260479de281cc1c324ad98cb594943176064683f5a00de62481b2212cd"),
    ])
    def test_retired_skill_covers_its_last_ship(self, name, last_ship):
        """These skills left the bundle in ADR 0014 (autodrive in C2, the
        workflow step-append skill with the compiler in C6, sweep-memory
        with tiger-memory in C6.3). Each last shipped hash must be
        retirable, and a retired skill must not also be bundled or tracked
        as current/prior."""
        import tigerharness.init as _init

        assert name in _init._RETIRED_SKILLS
        assert last_ship in shipped.known(shipped.skill(name))
        bundled = {p.parent.name
                   for p in _init._bundled_skills_dir().glob("*/SKILL.md")}
        for name in _init._RETIRED_SKILLS:
            assert name not in bundled

    def test_refresh_with_no_settings_file_is_fine(
        self, tmp_path: Path, capsys: pytest.CaptureFixture,
    ):
        """A team dir with no .claude/settings.json (only skills) refreshes
        without crashing: it gets a settings.json holding the guard's, the
        board watch's and the stop check's entries."""
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief", "--team", "tigers", "--yes",
        ])
        assert rc == 0
        settings = tmp_path / "tigers" / ".claude" / "settings.json"
        settings.unlink()
        capsys.readouterr()
        rc = main(["--dir", str(tmp_path), "--refresh-skills"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Added the board watch to .claude/settings.json" in out
        assert "Added the hard-limits guard to .claude/settings.json" in out
        assert "note: .claude" not in out
        assert "Nothing to do" not in out
        assert json.loads(settings.read_text()) == {
            "hooks": {"PreToolUse": [HARD_LIMITS_HOOK_ENTRY],
                      "SessionStart": [BOARD_WATCH_HOOK_ENTRY],
                      "PostToolUse": [STOP_CHECK_HOOK_ENTRY]}}

    def test_explicit_team_flag(
        self, tmp_path: Path, capsys: pytest.CaptureFixture,
    ):
        """When >1 team exists, --team disambiguates."""
        for t in ("tigers", "shohoku"):
            rc = main([
                "--dir", str(tmp_path),
                "--persona", "chief", "--team", t, "--yes",
            ])
            assert rc == 0
        # Wipe a skill from one team so refresh has something to do.
        target = (
            tmp_path / "shohoku" / ".claude" / "skills"
            / "journal-new" / "SKILL.md"
        )
        target.unlink()
        target.parent.rmdir()
        capsys.readouterr()
        # --refresh-skills with no team picker -> error because
        # multiple teams exist.
        rc = main(["--dir", str(tmp_path), "--refresh-skills"])
        assert rc == 1
        err = capsys.readouterr().err
        assert "multiple teams" in err
        # Disambiguate.
        rc = main([
            "--dir", str(tmp_path), "--refresh-skills",
            "--team", "shohoku",
        ])
        assert rc == 0
        assert target.is_file()

    def test_explicit_team_dir(
        self, tmp_path: Path, capsys: pytest.CaptureFixture,
    ):
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief", "--team", "tigers", "--yes",
        ])
        assert rc == 0
        team_dir = tmp_path / "tigers"
        target = team_dir / ".claude" / "skills" / "journal-new" / "SKILL.md"
        target.unlink()
        target.parent.rmdir()
        capsys.readouterr()
        rc = main([
            "--refresh-skills", "--team-dir", str(team_dir),
        ])
        assert rc == 0
        assert target.is_file()

    def test_team_dir_not_a_team_errors(
        self, tmp_path: Path, capsys: pytest.CaptureFixture,
    ):
        notateam = tmp_path / "notateam"
        notateam.mkdir()
        rc = main([
            "--refresh-skills", "--team-dir", str(notateam),
        ])
        assert rc == 1
        assert "not a team" in capsys.readouterr().err

    def test_unknown_team_name_errors(
        self, tmp_path: Path, capsys: pytest.CaptureFixture,
    ):
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief", "--team", "tigers", "--yes",
        ])
        assert rc == 0
        capsys.readouterr()
        rc = main([
            "--dir", str(tmp_path), "--refresh-skills",
            "--team", "nonexistent",
        ])
        assert rc == 1
        assert "no team named 'nonexistent'" in capsys.readouterr().err

    def test_no_teams_errors(
        self, tmp_path: Path, capsys: pytest.CaptureFixture,
    ):
        rc = main(["--dir", str(tmp_path), "--refresh-skills"])
        assert rc == 1
        assert "no teams found" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# .gitignore top-up (sync_gitignore / --refresh)
# ---------------------------------------------------------------------------

class TestGitignoreGroups:
    """`_gitignore_groups` pairs each comment block with the patterns it
    introduces, so an appended rule carries its rationale."""

    def test_comment_block_binds_to_following_patterns(self):
        groups = _gitignore_groups("# why\na/\nb/\n")
        assert groups == [(["# why"], ["a/", "b/"])]

    def test_new_comment_block_starts_a_new_group(self):
        groups = _gitignore_groups("# one\na/\n# two\nb/\n")
        assert groups == [(["# one"], ["a/"]), (["# two"], ["b/"])]

    def test_blank_line_closes_a_group(self):
        groups = _gitignore_groups("# one\na/\n\nb/\n")
        assert groups == [(["# one"], ["a/"]), ([], ["b/"])]

    def test_dangling_comment_with_no_patterns_is_dropped(self):
        # Both a trailing block and one orphaned by a blank line: neither
        # introduces a pattern, so neither can be appended.
        assert _gitignore_groups("# orphan\n\n# trailing\n") == []

    def test_indentation_and_blank_only_input(self):
        assert _gitignore_groups("   \n\n") == []
        assert _gitignore_groups("  a/  \n") == [([], ["a/"])]


class TestSyncGitignore:
    """`sync_gitignore` seeds a missing .gitignore and, on refresh, tops
    up an existing one append-only."""

    def _rules(self, path: Path) -> set[str]:
        return {
            line for line in (
                raw.strip() for raw in path.read_text().splitlines()
            )
            if line and not line.startswith("#")
        }

    def test_creates_when_absent(self, tmp_path: Path):
        result = sync_gitignore(tmp_path)
        assert result.created is True
        assert result.changed is True
        assert result.appended == []
        assert (tmp_path / ".gitignore").read_text() == _GITIGNORE

    def test_existing_untouched_without_refresh(self, tmp_path: Path):
        gi = tmp_path / ".gitignore"
        gi.write_text("configs/.env\n")
        result = sync_gitignore(tmp_path)
        assert result.created is False
        assert result.changed is False
        assert gi.read_text() == "configs/.env\n"

    def test_refresh_appends_only_missing_rules(self, tmp_path: Path):
        """The real regression: a team scaffolded before
        `.claude/settings.local.json` shipped never saw it, because the
        old code only wrote .gitignore when absent."""
        gi = tmp_path / ".gitignore"
        gi.write_text(
            "# my own rule\n"
            "scratch/\n"
            "configs/.env\n"
            "/journal/\n"
        )
        result = sync_gitignore(tmp_path, refresh=True)
        assert result.created is False
        assert ".claude/settings.local.json" in result.appended
        # Already-present rules are not re-appended.
        assert "configs/.env" not in result.appended
        assert "/journal/" not in result.appended
        text = gi.read_text()
        # The team's own rule survives, in place, first.
        assert text.startswith("# my own rule\nscratch/\n")
        # The append block is marked and carries the explaining comment.
        assert _GITIGNORE_APPEND_HEADER in text
        assert "saves permission answers there" in text
        # Every shipped rule now present.
        assert self._rules(_write_template(tmp_path)) <= self._rules(gi)

    def test_refresh_is_idempotent(self, tmp_path: Path):
        gi = tmp_path / ".gitignore"
        gi.write_text("configs/.env\n")
        assert sync_gitignore(tmp_path, refresh=True).appended
        after_first = gi.read_text()
        second = sync_gitignore(tmp_path, refresh=True)
        assert second.appended == []
        assert second.changed is False
        assert gi.read_text() == after_first

    def test_refresh_on_current_file_is_a_noop(self, tmp_path: Path):
        gi = tmp_path / ".gitignore"
        gi.write_text(_GITIGNORE)
        result = sync_gitignore(tmp_path, refresh=True)
        assert result.appended == []
        assert gi.read_text() == _GITIGNORE

    def test_refresh_never_removes_or_reorders(self, tmp_path: Path):
        """Append-only is the whole safety property: whatever the team had
        is still there, in the same order, byte for byte."""
        original = (
            "# team rules\n"
            "*.tmp\n"
            "!keep.tmp\n"
            "notes/private/\n"
        )
        gi = tmp_path / ".gitignore"
        gi.write_text(original)
        sync_gitignore(tmp_path, refresh=True)
        assert gi.read_text().startswith(original)

    def test_refresh_tolerates_missing_trailing_newline(self, tmp_path: Path):
        gi = tmp_path / ".gitignore"
        gi.write_text("configs/.env")  # no trailing newline
        sync_gitignore(tmp_path, refresh=True)
        text = gi.read_text()
        assert "configs/.env\n" in text
        assert text.endswith("\n")
        assert "configs/.env#" not in text  # never glued to the next line

    # A team that keeps journal/OPERATING.md in git writes `/journal/*` and
    # `!/journal/OPERATING.md` in place of `/journal/` (the docs say how).
    # Git never looks inside a folder ignored whole, so a `/journal/`
    # appended after them would ignore OPERATING.md again.
    _TRACKS_OPERATING = "configs/.env\n/journal/*\n!/journal/OPERATING.md\n"

    def _ignored(self, team: Path, rel: str) -> bool:
        """Whether git itself ignores *rel* in *team* (a scratch repo)."""
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("GIT_")}
        # The user's own git settings stay out, with the ignore file git
        # reads by default (~/.config/git/ignore) when no config names one.
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                   XDG_CONFIG_HOME=str(team / ".git" / "no-config"))
        if not (team / ".git").exists():
            subprocess.run(["git", "init", "-q", str(team)], check=True,
                           env=env)
        done = subprocess.run(
            ["git", "-C", str(team), "check-ignore", "-q", "--no-index",
             rel], env=env)
        assert done.returncode in (0, 1), done
        return done.returncode == 0

    def test_refresh_keeps_a_tracked_journal_file_tracked(
            self, tmp_path: Path):
        gi = tmp_path / ".gitignore"
        gi.write_text(self._TRACKS_OPERATING)
        result = sync_gitignore(tmp_path, refresh=True)
        assert "/journal/" not in result.appended
        assert "/journal/" not in self._rules(gi)
        # What git does with the result: the one file stays tracked, the
        # rest of the journal, and its machine-local state, stay out.
        assert not self._ignored(tmp_path, "journal/OPERATING.md")
        assert self._ignored(tmp_path, "journal/active/t/status.json")
        assert self._ignored(tmp_path, "journal/.locks/t.lock")
        # The other shipped rules still came in, and a second refresh
        # adds nothing.
        assert "/journal/.locks/" in result.appended
        after_first = gi.read_text()
        assert sync_gitignore(tmp_path, refresh=True).appended == []
        assert gi.read_text() == after_first

    @pytest.mark.parametrize("line", [
        "/journal/*", "/journal/**", "journal/*", "journal/**",
    ])
    def test_refresh_reads_folder_star_as_covering_the_folder(
            self, tmp_path: Path, line: str):
        (tmp_path / ".gitignore").write_text(f"{line}\n")
        assert "/journal/" not in sync_gitignore(
            tmp_path, refresh=True).appended
        assert self._ignored(tmp_path, "journal/active/t/status.json")

    def test_a_nested_shipped_folder_is_covered_the_same_way(
            self, tmp_path: Path):
        (tmp_path / ".gitignore").write_text(
            "/journal/.locks/*\n/.claude/agent-memory-local/**\n")
        appended = sync_gitignore(tmp_path, refresh=True).appended
        assert "/journal/.locks/" not in appended
        assert ".claude/agent-memory-local/" not in appended
        assert "/journal/.board-watch/" in appended

    @pytest.mark.parametrize("line", [
        "!/journal/*",          # a negation ignores nothing
        "/journal/*.json",      # only some of it
        "/journal/active/*",    # only a folder inside it
        "/journal",             # covers it, but stays verbatim-only
        "/journal/*/",          # only the folders in it
        "# /journal/*",         # a comment
    ])
    def test_refresh_still_appends_the_folder_for_other_lines(
            self, tmp_path: Path, line: str):
        (tmp_path / ".gitignore").write_text(f"{line}\n")
        assert "/journal/" in sync_gitignore(
            tmp_path, refresh=True).appended
        assert self._ignored(tmp_path, "journal/OPERATING.md")

    def test_a_shipped_file_line_is_not_covered_by_a_star_under_it(
            self, tmp_path: Path):
        # `X/*` ignores what is inside a folder X, not a file named X.
        (tmp_path / ".gitignore").write_text(
            "/journal/.usage-pause.json/*\n")
        assert "/journal/.usage-pause.json" in sync_gitignore(
            tmp_path, refresh=True).appended
        assert self._ignored(tmp_path, "journal/.usage-pause.json")

    # Lines git reads differently from Python's strip()/splitlines(): git
    # keeps leading spaces and tabs, and ends a line at a newline only.
    @pytest.mark.parametrize("line", [
        "  /journal/*",
        "/journal/*\t",
        "/journal/*" + chr(0xA0),
        "x" + chr(0x1C) + "/journal/*",
        "x" + chr(0x2028) + "/journal/*",
    ])
    def test_a_line_git_reads_otherwise_does_not_count(
            self, tmp_path: Path, line: str):
        (tmp_path / ".gitignore").write_text(f"{line}\n", encoding="utf-8")
        assert "/journal/" in sync_gitignore(
            tmp_path, refresh=True).appended
        assert self._ignored(tmp_path, "journal/OPERATING.md")

    def test_a_secret_line_git_does_not_read_is_added_back(
            self, tmp_path: Path):
        (tmp_path / ".gitignore").write_text("  configs/.env\n")
        assert not self._ignored(tmp_path, "configs/.env")
        assert "configs/.env" in sync_gitignore(
            tmp_path, refresh=True).appended
        assert self._ignored(tmp_path, "configs/.env")

    @pytest.mark.parametrize("text", [
        "/journal/*   \n!/journal/OPERATING.md\n",     # trailing spaces
        "/journal/*\r\n!/journal/OPERATING.md\r\n",    # CRLF
    ])
    def test_a_line_git_reads_the_same_still_counts(
            self, tmp_path: Path, text: str):
        (tmp_path / ".gitignore").write_bytes(text.encode())
        assert "/journal/" not in sync_gitignore(
            tmp_path, refresh=True).appended
        assert not self._ignored(tmp_path, "journal/OPERATING.md")
        assert self._ignored(tmp_path, "journal/active/t/status.json")

    def test_an_unanchored_folder_is_not_covered_by_a_top_level_star(
            self, tmp_path: Path, monkeypatch):
        # `build/` ignores a build folder at any depth; `build/*` only the
        # top one, so the shipped line still goes in.
        monkeypatch.setattr("tigerharness.init._GITIGNORE", "# x\nbuild/\n")
        (tmp_path / ".gitignore").write_text("build/*\n")
        assert sync_gitignore(tmp_path, refresh=True).appended == ["build/"]


def _write_template(tmp_path: Path) -> Path:
    """Helper: the shipped template written to a scratch file, so a test
    can diff a team's rules against it."""
    ref = tmp_path / "_template.gitignore"
    ref.write_text(_GITIGNORE)
    return ref


class TestRefreshSyncsGitignore:
    """`init --refresh` brings skills AND .gitignore current in one go."""

    def _scaffold(self, tmp_path: Path) -> Path:
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief", "--team", "tigers", "--yes",
        ])
        assert rc == 0
        return tmp_path / "tigers"

    def test_refresh_flag_tops_up_stale_gitignore(
        self, tmp_path: Path, capsys: pytest.CaptureFixture,
    ):
        team = self._scaffold(tmp_path)
        # Simulate a team scaffolded from an older template.
        (team / ".gitignore").write_text(
            "# Tigerharness team -- secrets and runtime state\n"
            "configs/.env\n"
        )
        capsys.readouterr()
        rc = main(["--dir", str(tmp_path), "--refresh"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Appended" in out
        assert ".claude/settings.local.json" in out
        assert ".claude/settings.local.json" in (team / ".gitignore").read_text()

    def test_refresh_skills_alias_also_syncs_and_warns(
        self, tmp_path: Path, capsys: pytest.CaptureFixture,
    ):
        team = self._scaffold(tmp_path)
        (team / ".gitignore").write_text("configs/.env\n")
        capsys.readouterr()
        rc = main(["--dir", str(tmp_path), "--refresh-skills"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "note: --refresh-skills now syncs .gitignore too" in out
        assert "/journal/.locks/" in (team / ".gitignore").read_text()

    def test_no_deprecation_note_for_refresh(
        self, tmp_path: Path, capsys: pytest.CaptureFixture,
    ):
        self._scaffold(tmp_path)
        capsys.readouterr()
        rc = main(["--dir", str(tmp_path), "--refresh"])
        assert rc == 0
        assert "note: --refresh-skills" not in capsys.readouterr().out

    def test_recreates_a_deleted_gitignore(
        self, tmp_path: Path, capsys: pytest.CaptureFixture,
    ):
        team = self._scaffold(tmp_path)
        (team / ".gitignore").unlink()
        capsys.readouterr()
        rc = main(["--dir", str(tmp_path), "--refresh"])
        assert rc == 0
        assert "Created .gitignore" in capsys.readouterr().out
        assert (team / ".gitignore").read_text() == _GITIGNORE

    def test_nothing_to_do_mentions_both(
        self, tmp_path: Path, capsys: pytest.CaptureFixture,
    ):
        self._scaffold(tmp_path)
        capsys.readouterr()
        rc = main(["--dir", str(tmp_path), "--refresh"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Nothing to do" in out
        assert ".gitignore" in out


# ---------------------------------------------------------------------------
# Bundled drive-journal skill content + mirror invariant
# ---------------------------------------------------------------------------

class TestBundledDriveJournalSkill:
    """The bundled drive-journal skill is design copy (no behavior), but
    two of its contracts are load-bearing and easy to drop on a rewrite,
    so pin them."""

    def _bundled(self, name: str) -> Path:
        import tigerharness.init as _init
        return (
            Path(_init.__file__).parent / "_bundled_skills" / name / "SKILL.md"
        )

    def test_skill_teaches_per_persona_memory_gates(self):
        """The skill is read top-to-bottom and `claim`s in step 2 BEFORE it
        loads OPERATING.md in step 3 -- so the per-persona-memory gates have
        to live in the skill itself, or a Slack-driven drive claims without
        --driver and silently skips per-persona memory. (This regressed once
        when the skill was rewritten as a lazy-load checklist; pin it.)"""
        text = self._bundled("drive-journal").read_text(encoding="utf-8")
        assert "--driver" in text          # attribution at claim/release
        assert "--output" in text          # the note is the ticket (done gate)
        assert "journal step-done" in text  # a step's note, mid-task
        # --driver must appear at the claim step, not only at release --
        # claim happens before OPERATING.md is read. Anchor on the claim
        # command itself: the billing note near the top names the verb too.
        claim_idx = text.index("tigerharness journal claim <id>")
        assert "--driver" in text[claim_idx:claim_idx + 600]

    def test_step_done_taught_in_its_new_shape(self):
        """C6 removed the graph walk: step-done records one step's note for
        a kind=task, attributed with --persona when another persona did it.
        The skill must teach that shape, not the old --verdict APPROVE edge
        router or the compile verbs."""
        text = self._bundled("drive-journal").read_text(encoding="utf-8")
        assert "--persona <P>" in text
        assert "pass|fail|n/a" in text
        assert "land-compile" not in text
        assert "graph walk" not in text.lower()

    def test_helpers_run_in_the_foreground(self):
        """A drive that ended its turn to wait for a helper ended its
        session, which killed the helper and left the task claimed."""
        text = " ".join(
            self._bundled("drive-journal").read_text(encoding="utf-8").split())
        assert ("Run helper sessions (and `tigerharness ask`) in the "
                "foreground, and") in text
        assert "never end your turn to wait for one" in text

    def test_retired_workflow_tasks_never_picked(self):
        """The pick order must say retired (old kind=workflow) tasks never
        count, or a drive reading the sweep could stall on one -- and
        journal due, which mirrors this order, would disagree with it."""
        text = self._bundled("drive-journal").read_text(encoding="utf-8")
        assert "**Retired** tasks" in text
        assert "not resumable, not busy, not pending" in text

    def test_no_bundled_text_relies_on_tiger_memory(self):
        """ADR 0014 (C6.3): a drive loads the task persona from its agent
        file and notebook, and nothing sends a session to tiger-memory, its
        briefing, or the retired sweep. The basics skill may name the
        store only to say how to leave it (`memory export`)."""
        from tigerharness.journal.operating_template import OPERATING_MD

        skills = Path(self._bundled("drive-journal")).parent.parent
        texts = {p.parent.name: p.read_text(encoding="utf-8")
                 for p in sorted(skills.glob("*/SKILL.md"))}
        texts["OPERATING.md"] = OPERATING_MD
        assert "sweep-memory" not in texts
        for name, text in texts.items():
            for gone in ("sweep-memory", "tigerharness tiger-memory",
                         "briefing", "idle-maintenance", "compact-idle",
                         "memories/"):
                assert gone not in text, f"{name} still says {gone!r}"
            if name != "tigerharness-basics":
                assert "tiger-memory" not in text, name
        for name in ("drive-journal", "OPERATING.md"):
            assert ".claude/agents/<persona>.md" in texts[name], name
            assert ".claude/agent-memory/<persona>/MEMORY.md" in texts[name], name


# Canonical invocation anchors for the tigerharness-basics skill. ONE
# home for these strings (the SKILL.md is authored against this list):
# each anchor is the exact backticked form the doc must use, so a CLI
# rename or a doc rewrite that drops a sub-command fails here instead
# of shipping silently. Plain `in` checks on short aliases ("j", "tm")
# would pass any text -- hence full backticked forms only.
_BASICS_SKILL_ANCHORS = [
    "`tigerharness init`",
    "`tigerharness dismiss`",
    "`tigerharness journal` (alias: `j`)",
    # Not `tigerharness tiger-memory`: ADR 0014 retires it, and the skill
    # teaches only the one-off export to the native notebooks.
    "`tigerharness memory export`",
    "`tigerharness notify`",
    "`--refresh`",
    "## Recruiting a new persona",
]


class TestBundledBasicsSkill:
    """The tigerharness-basics skill teaches the CLI surface and team
    layout; pin its load-bearing claims so drift fails loudly."""

    def _text(self) -> str:
        import tigerharness.init as _init
        p = (
            Path(_init.__file__).parent / "_bundled_skills"
            / "tigerharness-basics" / "SKILL.md"
        )
        return p.read_text(encoding="utf-8")

    def test_anchored_invocation_forms(self):
        """Every dispatched sub-command (and the two walkthroughs the
        brief demands) appears in its canonical anchored form."""
        text = self._text()
        for anchor in _BASICS_SKILL_ANCHORS:
            assert anchor in text, f"missing anchor: {anchor!r}"

    def test_describes_skill_only_driving(self):
        """The skill must repeat the rail rule: journal driving is
        skill-only, never CLI-driven."""
        text = self._text()
        assert "drive-journal" in text
        assert "journal-new" in text
        assert "skill-only" in text

    def test_workflow_mode_not_taught(self):
        """ADR 0014 removed kind=workflow; the basics skill must not send a
        team to the playbook folder or the compile preflight, and must say
        what happens to the workflow tasks an older journal still holds."""
        text = self._text()
        assert "--kind workflow" not in text
        assert "validate-personas" not in text
        assert "workflow/<name>.md" not in text
        assert "retired" in text
        assert "journal abort" in text


# ---------------------------------------------------------------------------
# Integration: generated artifacts actually work
# ---------------------------------------------------------------------------

class TestGeneratedConfigLoads:
    """End-to-end check that what `init` writes is consumable -- the
    personas.yaml parses and each roster name has its agent file, found
    by ``persona_file`` (where the journal and dismiss look)."""

    def test_personas_yaml_loads_and_resolves_prompt(self, tmp_path: Path):
        import yaml as _yaml
        team_dir, _, _ = init(
            persona="chief", team="tigers",
            include_slack=False,
            search_root=tmp_path,
        )
        data = _yaml.safe_load(
            (team_dir / "configs" / "personas.yaml").read_text()
        )
        personas = data["personas"]
        assert len(personas) == 1
        chief = personas[0]
        assert chief["name"] == "chief"
        assert set(chief) == {"name", "description"}
        from tigerharness.journal.scaffold import persona_file
        agent = persona_file(team_dir, chief["name"])
        assert agent == team_dir / ".claude" / "agents" / "chief.md"
        assert "You are chief, part of team tigers" in agent.read_text()
        # The main session runs as chief and loads chief's notebook.
        settings = json.loads(
            (team_dir / ".claude" / "settings.local.json").read_text())
        assert settings == {"autoMemoryDirectory": str(
            team_dir.resolve() / ".claude" / "agent-memory" / "chief")}

    def test_two_personas_both_load(self, tmp_path: Path):
        import yaml as _yaml
        team_dir, _, _ = init(
            persona="chief", team="tigers",
            include_slack=False,
            search_root=tmp_path,
        )
        init(
            persona="scout", team="tigers",
            include_slack=False,
            search_root=tmp_path,
        )
        data = _yaml.safe_load(
            (team_dir / "configs" / "personas.yaml").read_text()
        )
        names = [p["name"] for p in data["personas"]]
        assert names == ["chief", "scout"]
        from tigerharness.journal.scaffold import persona_file
        for p in data["personas"]:
            assert persona_file(team_dir, p["name"]) is not None
        # The second persona leaves the default persona's notebook setting.
        settings = json.loads(
            (team_dir / ".claude" / "settings.local.json").read_text())
        assert settings["autoMemoryDirectory"].endswith(
            "/.claude/agent-memory/chief")

class TestPromptOptionalText:
    def test_empty_input_returns_empty(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(builtins, "input", lambda _: "")
        assert _prompt_optional_text("anything") == ""

    def test_returns_stripped_input(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(builtins, "input", lambda _: "  hello  ")
        assert _prompt_optional_text("q") == "hello"


# ---------------------------------------------------------------------------
# Space-containing names (init side)
# ---------------------------------------------------------------------------

class TestSlackOptionalAndInitExtras:
    """Items 2 + 4 of the 2026-06-12 multiroot task: Slack is genuinely
    optional (zero artifacts on opt-out), and init can capture an
    initial team goal + persona traits without ever calling an LLM."""

    def test_no_slack_creates_zero_slack_artifacts(self, tmp_path: Path):
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief", "--team", "tigers",
            "--no-slack", "--yes",
        ])
        assert rc == 0
        team = tmp_path / "tigers"
        assert not (team / "configs" / ".env").exists()
        assert not (team / "configs" / "slack-bridge.yaml").exists()
        assert not (tmp_path / "slack-bridge.yaml").exists()
        assert not (tmp_path / "multi-bridge.env").exists()

    def test_interactive_decline_also_creates_zero_artifacts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys,
    ):
        responses = iter([
            "n",  # slack?
            "n",  # memory?
            "",   # default model vendor -> Enter = claude
            "",   # default model id -> skip
            "",   # goal
            "",   # traits
        ])
        monkeypatch.setattr(builtins, "input", lambda _: next(responses))
        rc = main([
            "--no-remote-control",
            "--no-drive-timer",
            "--dir", str(tmp_path),
            "--persona", "chief", "--team", "tigers",
        ])
        assert rc == 0
        team = tmp_path / "tigers"
        assert not (team / "configs" / ".env").exists()
        assert not (team / "configs" / "slack-bridge.yaml").exists()
        # The decline path tells the user how to enable Slack later.
        assert "Slack skipped" in capsys.readouterr().out

    def test_explicit_no_slack_flag_skips_the_hint(
        self, tmp_path: Path, capsys,
    ):
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief", "--team", "tigers",
            "--no-slack", "--yes",
        ])
        assert rc == 0
        assert "Slack skipped" not in capsys.readouterr().out

    def test_slack_yes_prints_token_walkthrough(
        self, tmp_path: Path, capsys,
    ):
        """The just-created .env gets the step-by-step app/token
        walkthrough, not a bare 'fill it in'. Notify only sends, so the
        walkthrough asks for the bot token and three bot scopes: no
        Socket Mode, no app-level token, no read scopes (phase 5)."""
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief", "--team", "tigers",
            "--yes",
        ])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Slack setup walkthrough" in out
        assert "xoxb-" in out
        assert "api.slack.com/apps" in out
        assert "`chat:write`, `im:write`, `files:write`" in out
        for gone in ("xapp-", "Socket Mode", "SLACK_APP_TOKEN",
                     "connections:write", "im:history", "im:read",
                     "files:read"):
            assert gone not in out, gone
        env = (tmp_path / "tigers" / "configs" / ".env").read_text()
        assert "SLACK_BOT_TOKEN=" in env
        assert "SLACK_ALLOWED_USER_IDS=" in env
        assert "SLACK_APP_TOKEN" not in env
        assert not (tmp_path / "tigers" / "configs" / "slack-bridge.yaml").exists()
        assert not (tmp_path / "slack-bridge.yaml").exists()

    def test_goal_flag_seeds_charter_mission(self, tmp_path: Path):
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief", "--team", "tigers",
            "--no-slack", "--yes",
            "--goal", "Ship the v1 data pipeline by August.",
        ])
        assert rc == 0
        charter = (tmp_path / "tigers" / "charter" / "README.md").read_text()
        assert "Ship the v1 data pipeline by August." in charter
        assert "TODO: One paragraph" not in charter
        assert "Operator's words at init time" in charter

    def test_traits_flag_lands_verbatim_with_expansion_instruction(
        self, tmp_path: Path,
    ):
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief", "--team", "tigers",
            "--no-slack", "--yes",
            "--traits", "Stoic, dry humor, allergic to scope creep.",
        ])
        assert rc == 0
        prompt = (
            tmp_path / "tigers" / ".claude" / "agents" / "chief.md"
        ).read_text()
        assert "Stoic, dry humor, allergic to scope creep." in prompt
        assert "Initial personality traits (Operator's words" in prompt
        assert "First-session instruction" in prompt

    def test_no_traits_no_block(self, tmp_path: Path):
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief", "--team", "tigers",
            "--no-slack", "--yes",
        ])
        assert rc == 0
        prompt = (
            tmp_path / "tigers" / ".claude" / "agents" / "chief.md"
        ).read_text()
        assert "Initial personality traits" not in prompt

    def test_yes_mode_never_prompts_for_extras(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ):
        """--yes must stay fully non-interactive: a prompt firing here
        would hang scripted callers."""
        def explode(_):
            raise AssertionError("input() called under --yes")
        monkeypatch.setattr(builtins, "input", explode)
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief", "--team", "tigers",
            "--no-slack", "--yes",
        ])
        assert rc == 0


class TestSpacedNames:
    """End-to-end coverage for space-containing team names.

    A team name accepts space-separated words ([A-Za-z0-9][A-Za-z0-9_-]*
    joined by single spaces); these tests pin the user-visible surfaces:
    folder scaffolding, shell-snippet quoting, and --team-dir basename
    derivation. A persona name is one word since ADR 0014 (it names the
    agent file); the interactive prompt, where a spaced name was first
    reported, now refuses one.
    """

    def test_interactive_prompt_refuses_spaced_persona(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture,
    ):
        """A spaced persona name was accepted before ADR 0014; it now
        names an agent file, which Claude Code takes as one word, so the
        interactive answer is refused before anything is written."""
        from tigerharness import init as init_mod
        monkeypatch.setattr(
            init_mod, "_prompt_text", lambda *a, **k: "Chuan Ying"
        )
        rc = main([
            "--no-remote-control",
            "--no-drive-timer",
            "--dir", str(tmp_path),
            "--team", "tigers",
            "--no-slack",
            "--vendor", "claude",
        ])
        assert rc == 1
        assert "no spaces" in capsys.readouterr().err
        assert not (tmp_path / "tigers").exists()

    def test_spaced_team_scaffolds_and_quotes_paths(
        self, tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch,
    ):
        monkeypatch.chdir(tmp_path)
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "ayako",
            "--team", "Tiger Team",
            "--no-slack", "--yes",
        ])
        assert rc == 0
        assert (
            tmp_path / "Tiger Team" / ".claude" / "agents" / "ayako.md"
        ).exists()
        out = capsys.readouterr().out
        # The cd line embeds the spaced team name; it must arrive
        # shell-quoted.
        assert "    cd 'Tiger Team'\n" in out

    def test_team_dir_basename_with_space_accepted(self, tmp_path: Path):
        # --team-dir derives the team name from an existing folder's
        # basename (init.py team derivation); a single internal space
        # must now pass validation.
        team_dir = tmp_path / "Tiger Team"
        team_dir.mkdir()
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "ayako",
            "--team-dir", str(team_dir),
            "--no-slack", "--yes",
        ])
        assert rc == 0
        assert (team_dir / ".claude" / "agents" / "ayako.md").exists()

    def test_team_dir_basename_double_space_rejected(
        self, tmp_path: Path, capsys: pytest.CaptureFixture,
    ):
        team_dir = tmp_path / "Bad  Team"
        team_dir.mkdir()
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "ayako",
            "--team-dir", str(team_dir),
            "--no-slack", "--yes",
        ])
        assert rc != 0
        assert "invalid team name" in capsys.readouterr().err

    def test_golden_unspaced_output_unchanged(
        self, tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch,
    ):
        """Regression lock: for space-free names the printed snippets
        are byte-identical to the pre-spaces behavior -- shlex.quote
        leaves shell-safe strings unquoted, so legacy users see no
        change. Golden lines captured from the pre-change output.
        """
        monkeypatch.chdir(tmp_path)
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief",
            "--team", "tigers",
            "--no-slack", "--yes",
        ])
        assert rc == 0
        out = capsys.readouterr().out
        assert "    cd tigers\n" in out
        assert "--persona chief --prd <brief.md>" in out


# ---------------------------------------------------------------------------
# Team default model vendor (ADR 0011)
# ---------------------------------------------------------------------------

class TestTeamVendorBlock:
    def test_create_team_writes_the_vendor_block(self, tmp_path: Path):
        """0.7: the roster names a vendor and no model; the template says
        where the model lives instead."""
        team = tmp_path / "tigers"
        create_team(team, include_slack=False, default_vendor="chatgpt")
        text = (team / "configs" / "personas.yaml").read_text()
        assert "default_vendor: chatgpt\n" in text
        assert "default_model" not in text
        assert "runs on these" not in text
        assert "`model: inherit`" in text
        assert text.index("default_vendor:") < text.index("personas:\n")

    def test_create_team_default_and_inherit_spellings(self, tmp_path: Path):
        create_team(tmp_path / "a", include_slack=False)
        assert "default_vendor: claude\n" in (tmp_path / "a" / "configs" / "personas.yaml").read_text()
        create_team(tmp_path / "b", include_slack=False, default_vendor="default")
        assert "default_vendor: claude\n" in (tmp_path / "b" / "configs" / "personas.yaml").read_text()

    def test_create_team_rejects_unknown_vendor(self, tmp_path: Path):
        with pytest.raises(ValueError, match="unknown model vendor 'gemini'"):
            create_team(tmp_path / "x", include_slack=False, default_vendor="gemini")

    def test_persona_entry_carries_vendor_hints(self, tmp_path: Path):
        team = tmp_path / "tigers"
        create_team(team, include_slack=False)
        add_persona(team, "chief")
        text = (team / "configs" / "personas.yaml").read_text()
        assert "    # vendor: default" in text
        assert "# model:" not in text

    def test_fresh_yaml_from_add_persona_gets_the_block(self, tmp_path: Path):
        team = tmp_path / "tigers"
        team.mkdir()
        add_persona(team, "chief")
        text = (team / "configs" / "personas.yaml").read_text()
        assert "default_persona: chief\n" in text
        assert "default_vendor: claude\n" in text

    def test_vendor_choices_put_the_default_first(self):
        from tigerharness.init import _vendor_choices
        choices = _vendor_choices()
        assert choices[0] == "claude" and "chatgpt" in choices[1:]
        assert choices[1:] == sorted(choices[1:])

    def test_main_flags_write_the_block_and_warn_when_cli_missing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture,
    ):
        from tigerharness import init as init_mod
        monkeypatch.setattr(init_mod.shutil, "which", lambda _name: None)
        rc = main([
            "--dir", str(tmp_path), "--team", "tigers", "--persona", "chief",
            "--yes", "--no-slack", "--vendor", "ChatGPT",
        ])
        assert rc == 0
        text = (tmp_path / "tigers" / "configs" / "personas.yaml").read_text()
        assert "default_vendor: chatgpt\n" in text
        assert "default_model" not in text
        err = capsys.readouterr().err
        assert "vendor 'chatgpt'" in err and "`codex` is not on PATH" in err

    def test_main_rejects_unknown_vendor(self, tmp_path: Path, capsys: pytest.CaptureFixture):
        rc = main([
            "--dir", str(tmp_path), "--team", "tigers", "--persona", "chief",
            "--yes", "--no-slack", "--vendor", "gemini",
        ])
        assert rc == 1
        assert "unknown model vendor 'gemini'" in capsys.readouterr().err
        assert not (tmp_path / "tigers" / "configs" / "personas.yaml").exists()

    def test_interactive_vendor_choice_asks_no_model(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ):
        """Picking chatgpt's number selects it, and no model question
        follows: a persona's model is its agent file's `model:` line."""
        from tigerharness.init import _vendor_choices
        calls: list[str] = []

        def _input(prompt: str) -> str:
            calls.append(prompt)
            if prompt.startswith("Selection"):
                return str(_vendor_choices().index("chatgpt") + 1)
            raise EOFError
        monkeypatch.setattr(builtins, "input", _input)
        rc = main([
            "--dir", str(tmp_path), "--team", "tigers", "--persona", "chief",
            "--no-slack",
        ])
        assert rc == 0
        text = (tmp_path / "tigers" / "configs" / "personas.yaml").read_text()
        assert "default_vendor: chatgpt\n" in text
        assert "default_model" not in text
        assert not any("model" in c.lower() for c in calls), calls

    def test_existing_team_is_not_asked(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        team = tmp_path / "tigers"
        create_team(team, include_slack=False, default_vendor="chatgpt")
        answers = iter([""])  # traits only
        monkeypatch.setattr(builtins, "input", lambda _: next(answers))
        rc = main([
            "--dir", str(tmp_path), "--team", "tigers", "--persona", "scout",
            "--no-slack",
        ])
        assert rc == 0
        text = (team / "configs" / "personas.yaml").read_text()
        assert text.count("default_vendor:") == 1 and "default_vendor: chatgpt" in text


# ---------------------------------------------------------------------------
# .agents/skills symlink + runtime glossary (ADR 0011, skills for every vendor)
# ---------------------------------------------------------------------------

class TestAgentsSkillsLink:
    def test_new_team_gets_the_link(self, tmp_path: Path):
        from tigerharness.init import AGENTS_SKILLS_LINK_TARGET
        team = tmp_path / "tigers"
        created = create_team(team, include_slack=False)
        link = team / ".agents" / "skills"
        assert link in created
        assert link.is_symlink()
        assert os.readlink(link) == str(AGENTS_SKILLS_LINK_TARGET)
        # Resolves to the real skills folder, so Codex sees the same files.
        assert (link / "drive-journal" / "SKILL.md").is_file()
        assert link.resolve() == (team / ".claude" / "skills").resolve()

    def test_idempotent(self, tmp_path: Path):
        from tigerharness.init import ensure_agents_skills_link
        team = tmp_path / "tigers"
        create_team(team, include_slack=False)
        assert ensure_agents_skills_link(team) is None

    def test_real_directory_is_left_alone(self, tmp_path: Path, caplog):
        from tigerharness.init import ensure_agents_skills_link
        team = tmp_path / "tigers"
        (team / ".claude" / "skills").mkdir(parents=True)
        (team / ".agents" / "skills" / "mine").mkdir(parents=True)
        with caplog.at_level(logging.WARNING, logger="tigerharness.init"):
            assert ensure_agents_skills_link(team) is None
        assert "not a symlink" in caplog.text
        assert (team / ".agents" / "skills" / "mine").is_dir()

    def test_symlink_refused_by_os_is_a_warning(self, tmp_path: Path, monkeypatch, caplog):
        from tigerharness.init import ensure_agents_skills_link

        def boom(self, target, target_is_directory=False):
            raise OSError("symlinks not permitted")
        monkeypatch.setattr(Path, "symlink_to", boom)
        (tmp_path / "tigers" / ".claude" / "skills").mkdir(parents=True)
        with caplog.at_level(logging.WARNING, logger="tigerharness.init"):
            assert ensure_agents_skills_link(tmp_path / "tigers") is None
        assert "could not create" in caplog.text

    def test_refresh_creates_the_link_on_an_older_team(self, tmp_path: Path, capsys):
        team = tmp_path / "tigers"
        create_team(team, include_slack=False)
        (team / ".agents" / "skills").unlink()
        rc = main(["--refresh", "--team-dir", str(team), "--dir", str(tmp_path)])
        assert rc == 0
        assert (team / ".agents" / "skills").is_symlink()
        assert "Linked" in capsys.readouterr().out
        # And a second refresh has nothing to do.
        rc = main(["--refresh", "--team-dir", str(team), "--dir", str(tmp_path)])
        assert rc == 0
        assert "Nothing to do" in capsys.readouterr().out

    def test_agents_md_carries_the_glossary(self, tmp_path: Path):
        team = tmp_path / "tigers"
        create_team(team, include_slack=False)
        text = (team / "AGENTS.md").read_text()
        assert "## Runtime glossary" in text
        assert "helper session" in text and "spawn_agent" in text
        assert "`.agents/skills` is a symlink" in text

    def test_no_skills_folder_means_no_link(self, tmp_path: Path):
        from tigerharness.init import ensure_agents_skills_link
        team = tmp_path / "tigers"
        team.mkdir()
        assert ensure_agents_skills_link(team) is None
        assert not (team / ".agents").exists()

    def test_existing_team_notes_that_vendor_flags_are_ignored(self, tmp_path: Path, capsys: pytest.CaptureFixture):
        team = tmp_path / "tigers"
        create_team(team, include_slack=False)
        rc = main([
            "--dir", str(tmp_path), "--team", "tigers", "--persona", "scout",
            "--yes", "--no-slack", "--vendor", "chatgpt",
        ])
        assert rc == 0
        assert "--vendor is ignored" in capsys.readouterr().err
        assert "default_vendor: claude" in (team / "configs" / "personas.yaml").read_text()


class TestVendorCliWarningIsHostIndependent:
    """Both sides of the "is the vendor's CLI on PATH?" check must be
    exercised regardless of the host: CI has no `claude`, a dev box has
    one, and neither may decide the coverage gate."""

    def test_cli_present_prints_no_warning(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture,
    ):
        from tigerharness import init as init_mod
        monkeypatch.setattr(init_mod.shutil, "which", lambda name: f"/opt/bin/{name}")
        rc = main([
            "--dir", str(tmp_path), "--team", "tigers", "--persona", "chief",
            "--yes", "--no-slack",
        ])
        assert rc == 0
        assert "is not on PATH" not in capsys.readouterr().err


# ---------------------------------------------------------------------------
# --refresh: the journal's OPERATING.md and AGENTS.md passages (C9)
# ---------------------------------------------------------------------------

#: ``_AGENTS_MD`` as released in v0.6.0-v0.6.2 (git show
#: v0.6.2:src/tigerharness/init.py), copied so the test needs no git. Every
#: team scaffolded on a 0.6 release holds this text with its own name.
_AGENTS_MD_V062 = """\
# {team} -- agent session bootstrap

This file is loaded automatically into context at the start of every
session whose working directory is the **{team}** team root, for **all**
personas. It is vendor-neutral: Claude Code loads it via `CLAUDE.md`
(which imports this file); Codex, Cursor, and other agents read it as
`AGENTS.md` directly.

{team} is a roster of named AI personas that collaborate on a shared
project. The roster is in `configs/personas.yaml`; each persona's operating
prompt is `personas/<Name>/prompt.md`.

## Which persona are you?

- **If your system prompt already names a specific team member** (you were
  launched as one of the personas in `configs/personas.yaml`), you are that
  persona -- follow it and ignore the default below.
- **Otherwise** -- a hand-started session with no persona identity -- adopt
  the team default before any substantive work: read the `default_persona`
  field in `configs/personas.yaml`, open that persona's
  `personas/<Name>/prompt.md`, and hold that role for the session.
  `configs/personas.yaml` is the source of truth; if `default_persona`
  changes, follow it.

Adopting a persona here sets **voice and role only**. It does not set the
journal `--driver` flag (a launch-time argument), so tiger-memory
attribution still routes exactly as the launcher configured it.

## The operating manual lives elsewhere

This bootstrap is deliberately thin. For the team's mission, scope,
permissions, and conventions, read **`charter/README.md`** -- the operating
manual -- before substantive work. Other key locations:

- **`knowledge/INDEX.md`** (or `knowledge/README.md` until an INDEX exists)
  -- the team's curated reference base.
- **`configs/personas.yaml`** -- the roster, the default persona, and the
  team's default model vendor (`default_vendor` / `default_model`; a
  persona entry may override with its own `vendor:` / `model:`). A
  persona's vendor + model is also its **drive lane**: `journal sweep
  --driver <you>` marks work `[mine]` or not yours, and `claim` /
  `step-done --driver <you>` refuse other-lane work (exit 3; `--any-lane`
  overrides).
- **`.claude/skills/<name>/SKILL.md`** -- the team's skills (drive-journal,
  journal-new, sweep-memory, ...), written once for every vendor.
  Claude Code discovers them there; `.agents/skills` is a symlink to the
  same folder so Codex discovers the very same files. Any other agent
  reads a skill's `SKILL.md` directly whenever its description matches
  the task at hand.
- A journal's **`OPERATING.md`** governs task/queue work; drive it through
  the `drive-journal` skill and `tigerharness journal` CLIs -- never
  hand-edit journal state. Whether a Slack-spawned session may drive is
  the team knob `TIGERHARNESS_JOURNAL_SLACK_DRIVES=1` in `configs/.env`
  (off by default: then Slack schedules, never drives).

## Runtime glossary (the vendor-neutral words the skills use)

The skills are one set of files read by every vendor, so they name
capabilities, not products. When a skill says:

- **helper session** (also *sub-agent*): an isolated child agent you
  spawn for one bounded job, which returns a short result while the bulky
  work stays in its own context -- the **Task tool** in Claude Code,
  **`spawn_agent`** in Codex.
- **headless CLI session**: an agent started non-interactively by a
  program -- **`claude -p`** (Claude Code) or **`codex exec`** (Codex).
  The journal's "never drive from a headless CLI / cron / API" rule means
  these; autodrive is the Operator-sanctioned exception.
- **the agent app**: the interactive Claude Code or Codex session a human
  is sitting in -- the subscription rail.
"""


#: Shohoku's AGENTS.md as the native-persona trial left it (P-3).
_SHOHOKU_TRIAL_AGENTS_MD = (
    Path(__file__).resolve().parent / "fixtures" / "agents_md"
    / "shohoku-trial.md").read_text(encoding="utf-8")


class TestRefreshAgentsMd:
    def _write(self, team: Path, text: str) -> Path:
        team.mkdir(parents=True, exist_ok=True)
        path = team / "AGENTS.md"
        path.write_text(text, encoding="utf-8")
        return path

    def test_a_v062_file_becomes_the_current_template(self, tmp_path: Path):
        from tigerharness.init import (
            _AGENTS_MD, add_lessons, refresh_agents_md)
        team = tmp_path / "Shohoku"
        path = self._write(team, _AGENTS_MD_V062.format(team="Shohoku"))
        result = refresh_agents_md(team)
        assert add_lessons(team).loaded
        assert path.read_text(encoding="utf-8") == _AGENTS_MD.format(
            team="Shohoku")
        assert len(result.replaced) == 9
        assert result.stale == []

    def test_every_passage_lands_in_the_current_template(self):
        """A row whose current text is not in ``_AGENTS_MD`` would rewrite
        a team's file into something init no longer ships."""
        from tigerharness.init import _AGENTS_MD, _AGENTS_MD_PASSAGES
        for label, shipped, current, marker in _AGENTS_MD_PASSAGES:
            assert current in _AGENTS_MD, label
            assert shipped not in _AGENTS_MD, label
            assert marker in shipped and marker not in current, label

    def test_current_file_is_left_alone(self, tmp_path: Path):
        from tigerharness.init import _AGENTS_MD, refresh_agents_md
        team = tmp_path / "t"
        text = _AGENTS_MD.format(team="t")
        path = self._write(team, text)
        result = refresh_agents_md(team)
        assert (result.replaced, result.stale) == ([], [])
        assert path.read_text(encoding="utf-8") == text

    def test_reworded_passage_is_named_not_rewritten(self, tmp_path: Path):
        """Shohoku's own wording of the Slack-drives line: the shipped text
        is gone, the marker is not, so a person has to fix it."""
        from tigerharness.init import refresh_agents_md
        team = tmp_path / "t"
        text = _AGENTS_MD_V062.format(team="t").replace(
            "  hand-edit journal state. Whether a Slack-spawned session may "
            "drive is\n"
            "  the team knob `TIGERHARNESS_JOURNAL_SLACK_DRIVES=1` in "
            "`configs/.env`\n"
            "  (off by default: then Slack schedules, never drives).\n",
            "  hand-edit journal state. Slack-spawned sessions may drive "
            "here:\n"
            "  `TIGERHARNESS_JOURNAL_SLACK_DRIVES=1` in `configs/.env` "
            "(ADR 0013).\n",
        )
        path = self._write(team, text)
        result = refresh_agents_md(team)
        assert result.stale == ["the Slack-drives knob (removed in ADR 0014)"]
        assert len(result.replaced) == 8
        after = path.read_text(encoding="utf-8")
        assert "Slack-spawned sessions may drive here" in after
        assert "drive lane" not in after

    def test_marker_is_found_however_the_team_wrapped_it(
        self, tmp_path: Path,
    ):
        """Shohoku's own --driver line breaks inside the marker words."""
        from tigerharness.init import refresh_agents_md
        team = tmp_path / "t"
        self._write(team, "Adopting a persona does not set the journal "
                          "`--driver` flag (a\nlaunch-time argument), so ...\n")
        assert refresh_agents_md(team).stale == ["the --driver paragraph"]

    def test_the_trial_passages_of_a_live_team_are_replaced(
        self, tmp_path: Path,
    ):
        """P-3: Shohoku's AGENTS.md as the native-persona trial left it
        (the v0.6.2 file plus the trial's loading rule, --driver sentence
        and its own Slack-drives line) comes out native-only, with one
        note: the Slack-drives line is the team's own decision."""
        from tigerharness.init import (
            _AGENTS_MD, _AGENTS_MD_LESSONS, refresh_agents_md)
        team = tmp_path / "Shohoku"
        path = self._write(team, _SHOHOKU_TRIAL_AGENTS_MD)
        result = refresh_agents_md(team)
        after = path.read_text(encoding="utf-8")
        assert result.stale == ["the Slack-drives knob (removed in ADR 0014)"]
        assert len(result.replaced) == 8
        for gone in ("Legacy persona", "briefing", "prompt.md",
                     "tiger-memory", "launch-time", "trial", "default_model"):
            assert gone not in after, gone
        current = _AGENTS_MD.format(team="Shohoku")
        start = current.index("**Loading a persona.**")
        end = current.index("## The operating manual")
        assert current[start:end].replace(_AGENTS_MD_LESSONS, "") in after
        assert "\"hi 彩子\"" in after  # the team's own line stays

    def test_no_marker_is_in_the_current_template(self):
        """A marker the current template says would name a passage that
        was already replaced (markers are checked after every row)."""
        from tigerharness.init import _AGENTS_MD, _AGENTS_MD_PASSAGES
        flat = " ".join(_AGENTS_MD.split())
        for label, _, _, marker in _AGENTS_MD_PASSAGES:
            assert marker not in flat, label

    def test_a_legacy_persona_rule_is_named(self, tmp_path: Path):
        """The native-persona trial's own AGENTS.md (Shohoku, phase 3)
        reworded the loading rule and kept a "legacy persona" branch that
        reads personas/<Name>/prompt.md: no shipped text to replace, but
        the old path shows the rule needs a person."""
        from tigerharness.init import refresh_agents_md
        team = tmp_path / "t"
        trial = _AGENTS_MD_V062.format(team="t").replace(
            "  field in `configs/personas.yaml`, open that persona's\n"
            "  `personas/<Name>/prompt.md`, and hold that role for the "
            "session.\n",
            "  field in `configs/personas.yaml`, load that persona (below), "
            "and hold\n  that role for the session.\n",
        ) + ("\n- **Legacy persona** -- everyone else. Read "
             "`personas/<Name>/prompt.md`\n  and the memory briefing.\n")
        path = self._write(team, trial)
        result = refresh_agents_md(team)
        assert result.stale == [
            "the persona-loading rule (agent files replace prompt.md in "
            "ADR 0014)"]
        assert "the roster sentence (agent files replace prompt.md in " \
               "ADR 0014)" in result.replaced
        assert "**Legacy persona**" in path.read_text(encoding="utf-8")

    def test_the_teams_own_words_draw_no_note(self, tmp_path: Path):
        """R-8: the topic words of a removed passage, in the team's own
        text, are not the passage."""
        from tigerharness.init import _AGENTS_MD, refresh_agents_md
        team = tmp_path / "t"
        self._write(team, _AGENTS_MD.format(team="t") + (
            "\n## History\n\nWe ran autodrive until December; each "
            "persona had a drive lane then.\n"))
        assert refresh_agents_md(team).stale == []

    def test_the_old_passages_wrapped_otherwise_are_named(self, tmp_path):
        from tigerharness.init import refresh_agents_md
        team = tmp_path / "t"
        self._write(team, (
            "drive **drive lane**: refuse other-lane work (exit 3;\n"
            "`--any-lane`\n   overrides).\nmeans these; autodrive is the\n"
            "Operator-sanctioned exception.\n"))
        assert refresh_agents_md(team).stale == [
            "the drive-lane rules (removed in ADR 0014)",
            "the headless-CLI rule and autodrive (removed in ADR 0014)"]

    def test_team_text_outside_the_passages_is_kept(self, tmp_path: Path):
        from tigerharness.init import refresh_agents_md
        team = tmp_path / "t"
        text = ("# Our own notes\n\n" + _AGENTS_MD_V062.format(team="t")
                + "\n## Local rule\n\nKeep this.\n")
        path = self._write(team, text)
        refresh_agents_md(team)
        after = path.read_text(encoding="utf-8")
        assert after.startswith("# Our own notes\n")
        assert after.endswith("## Local rule\n\nKeep this.\n")

    def test_missing_file(self, tmp_path: Path):
        from tigerharness.init import refresh_agents_md
        result = refresh_agents_md(tmp_path)
        assert (result.replaced, result.stale) == ([], [])
        assert not (tmp_path / "AGENTS.md").exists()

    def test_unreadable_file_is_left_alone(self, tmp_path: Path, caplog):
        from tigerharness.init import refresh_agents_md
        (tmp_path / "AGENTS.md").write_bytes(b"\xff\xfe not utf-8")
        with caplog.at_level("WARNING", logger="tigerharness.init"):
            result = refresh_agents_md(tmp_path)
        assert (result.replaced, result.stale) == ([], [])
        assert "cannot read" in caplog.text
        assert (tmp_path / "AGENTS.md").read_bytes() == b"\xff\xfe not utf-8"


class TestRefreshJournalContract:
    """``init --refresh`` brings ``journal/OPERATING.md`` and the changed
    AGENTS.md passages current, and leaves edited copies alone."""

    def _team(self, tmp_path: Path, capsys) -> Path:
        rc = main([
            "--dir", str(tmp_path),
            "--persona", "chief", "--team", "tigers", "--yes",
        ])
        assert rc == 0
        capsys.readouterr()
        return tmp_path / "tigers"

    def _refresh(self, tmp_path: Path, capsys) -> str:
        assert main(["--dir", str(tmp_path), "--refresh"]) == 0
        return capsys.readouterr().out

    def test_unedited_prior_operating_md_is_refreshed(
        self, tmp_path: Path, capsys, registry,
    ):
        import hashlib
        from tigerharness.journal.operating_template import OPERATING_MD
        team = self._team(tmp_path, capsys)
        op = team / "journal" / "OPERATING.md"
        op.parent.mkdir()
        prior = "# OPERATING.md -- an earlier ship\n"
        op.write_text(prior, encoding="utf-8")
        registry(shipped.OPERATING_MD, hashlib.sha256(prior.encode()).hexdigest())
        out = self._refresh(tmp_path, capsys)
        assert op.read_text(encoding="utf-8") == OPERATING_MD
        assert "Refreshed the unmodified tigers/journal/OPERATING.md" in out
        # A second run has nothing left to do.
        assert "Nothing to do" in self._refresh(tmp_path, capsys)

    def test_edited_operating_md_is_kept_and_named(
        self, tmp_path: Path, capsys,
    ):
        team = self._team(tmp_path, capsys)
        op = team / "journal" / "OPERATING.md"
        op.parent.mkdir()
        op.write_text("# our own contract\n", encoding="utf-8")
        out = self._refresh(tmp_path, capsys)
        assert op.read_text(encoding="utf-8") == "# our own contract\n"
        assert "Nothing to do" in out
        note, = [line for line in out.splitlines()
                 if "OPERATING.md was edited" in line]
        assert note.startswith("note: tigers/journal/OPERATING.md")
        # Git ignores the file: "delete it" would lose the team's own rules.
        assert "rename it and run --refresh again" in note
        assert "delete" not in note

    def test_journal_without_contract_gets_one(self, tmp_path: Path, capsys):
        from tigerharness.journal.operating_template import OPERATING_MD
        team = self._team(tmp_path, capsys)
        (team / "journal").mkdir()
        out = self._refresh(tmp_path, capsys)
        assert (team / "journal" / "OPERATING.md").read_text(
            encoding="utf-8") == OPERATING_MD
        assert "Wrote the shipped journal contract" in out

    def test_no_journal_is_not_created(self, tmp_path: Path, capsys):
        team = self._team(tmp_path, capsys)
        out = self._refresh(tmp_path, capsys)
        assert not (team / "journal").exists()
        assert "Nothing to do" in out

    def test_v062_agents_md_passages_are_replaced(
        self, tmp_path: Path, capsys,
    ):
        from tigerharness.init import _AGENTS_MD
        team = self._team(tmp_path, capsys)
        (team / "AGENTS.md").write_text(
            _AGENTS_MD_V062.format(team="tigers"), encoding="utf-8")
        (team / "knowledge" / "team-lessons.md").unlink()  # newer than 0.6.2
        out = self._refresh(tmp_path, capsys)
        assert (team / "AGENTS.md").read_text(encoding="utf-8") == (
            _AGENTS_MD.format(team="tigers"))
        assert "Updated 9 unedited passage(s) of tigers/AGENTS.md" in out
        assert "  the drive-lane rules (removed in ADR 0014)" in out

    def test_reworded_agents_md_passage_is_named(
        self, tmp_path: Path, capsys,
    ):
        from tigerharness.init import _AGENTS_MD
        team = self._team(tmp_path, capsys)
        text = _AGENTS_MD.format(team="tigers") + (
            "\nRemember: autodrive is the Operator-sanctioned exception "
            "here.\n")
        (team / "AGENTS.md").write_text(text, encoding="utf-8")
        out = self._refresh(tmp_path, capsys)
        assert (team / "AGENTS.md").read_text(encoding="utf-8") == text
        assert "Nothing to do" in out
        assert ("note: tigers/AGENTS.md still has the headless-CLI rule and "
                "autodrive (removed in ADR 0014), reworded") in out


class TestRefreshLeftovers:
    """R-13: ``init --refresh`` names what the removed features left
    behind, one line each, and changes none of it."""

    def _team(self, tmp_path: Path, capsys) -> Path:
        assert main(["--dir", str(tmp_path), "--persona", "chief",
                     "--team", "tigers", "--yes"]) == 0
        capsys.readouterr()
        return tmp_path / "tigers"

    def _refresh(self, tmp_path: Path, capsys) -> str:
        assert main(["--dir", str(tmp_path), "--refresh"]) == 0
        return capsys.readouterr().out

    def test_a_clean_team_has_none(self, tmp_path: Path, capsys):
        from tigerharness.init import leftover_notes
        team = self._team(tmp_path, capsys)
        assert leftover_notes(team) == []
        assert "note:" not in self._refresh(tmp_path, capsys)

    def test_every_leftover_is_named(self, tmp_path: Path, capsys,
                                     sandbox_proc):
        team = self._team(tmp_path, capsys)
        env = team / "configs" / ".env"
        env.write_text(
            "SLACK_BOT_TOKEN=xoxb-secret\n"
            "TIGERHARNESS_AUTODRIVE_INTERVAL=600\n"
            "export TIGERHARNESS_AUTODRIVE_AUTOSTART=1\n"
            "# TIGERHARNESS_AUTODRIVE_OLD=1\n"
            "TIGERHARNESS_JOURNAL_SLACK_DRIVES=1\n"
            "TIGERHARNESS_AUTODRIVE_INTERVAL=300\n", encoding="utf-8")
        (team / "configs" / "workflow.yaml").write_text("steps: []\n")
        (team / "workflow").mkdir()
        (team / "workflow" / "release.md").write_text("# r\n")
        (team / "workflow" / "review.md").write_text("# r\n")
        deferred = team / "journal" / "deferred"
        (deferred / "20261201-ask").mkdir(parents=True)
        live = sandbox_proc.other(pid=9004242)
        (team / "journal" / ".autodrive.json").write_text(
            json.dumps({"pid": live.pid, "in_flight": 0}))
        before = env.read_bytes()
        out = self._refresh(tmp_path, capsys)
        assert ("note: configs/.env still sets "
                "TIGERHARNESS_AUTODRIVE_INTERVAL, "
                "TIGERHARNESS_AUTODRIVE_AUTOSTART, "
                "TIGERHARNESS_JOURNAL_SLACK_DRIVES; nothing reads them") in out
        assert "TIGERHARNESS_AUTODRIVE_OLD" not in out
        assert "600" not in out and "xoxb" not in out
        assert "note: configs/workflow.yaml is left over" in out
        assert "note: workflow/ holds 2 playbook(s)" in out
        assert "note: journal/deferred/ holds 1 entry;" in out
        assert (f"note: journal/.autodrive.json names pid {live.pid}, "
                f"and a process with that number is running") in out
        assert f"`ps -p {live.pid} -o args`" in out
        assert env.read_bytes() == before
        assert (deferred / "20261201-ask").is_dir()

    @pytest.mark.parametrize("state", [
        None, "{half", '{"pid": null}', '{"pid": true}', '{"pid": -3}',
        '["pid"]', '{"pid": 9004343}'])
    def test_an_autodrive_state_without_a_live_pid_is_quiet(
        self, tmp_path: Path, sandbox_proc, state,
    ):
        from tigerharness.init import leftover_notes
        team = tmp_path / "t"
        (team / "journal").mkdir(parents=True)
        sandbox_proc.other(pid=9004343)
        sandbox_proc.kill(9004343)
        if state is not None:
            (team / "journal" / ".autodrive.json").write_text(state)
        assert leftover_notes(team) == []

    def test_an_unreadable_folder_is_no_note(self, tmp_path: Path,
                                             monkeypatch):
        from tigerharness import init as _init
        (tmp_path / "workflow").mkdir()

        def _denied(self, pattern):
            raise PermissionError(13, "denied")

        monkeypatch.setattr(Path, "glob", _denied)
        assert _init._listing(tmp_path / "workflow", "*.md") == []

    def test_deferred_entries_are_counted(self, tmp_path: Path):
        from tigerharness.init import leftover_notes
        deferred = tmp_path / "journal" / "deferred"
        (deferred / "a").mkdir(parents=True)
        (deferred / "b").mkdir()
        assert leftover_notes(tmp_path) == [
            "note: journal/deferred/ holds 2 entries; the inbox is retired "
            "and no drive reads it. Make each a task (`tigerharness journal "
            "new`), then delete it."]


class TestRosterModelNote:
    """0.7 reads no model from the roster: a persona's model is the
    ``model:`` line of its agent file. ``init --refresh``, and ``init`` on
    an existing team, name a roster that still sets one, and change
    nothing."""

    _OLD_ROSTER = (
        "default_persona: chief\n"
        "default_vendor: claude\n"
        'default_model: "claude-opus-5"\n'
        "personas:\n"
        "  - name: chief\n"
        '    description: "c"\n'
        "  - name: Rukawa\n"
        "    vendor: chatgpt\n"
        "    model: gpt-6-astra\n"
        "  - name: Sakuragi\n"
        "    model: default\n"
    )

    def _team(self, tmp_path: Path, capsys) -> Path:
        assert main(["--dir", str(tmp_path), "--persona", "chief",
                     "--team", "tigers", "--yes", "--no-slack"]) == 0
        capsys.readouterr()
        return tmp_path / "tigers"

    def test_refresh_names_the_model_lines(self, tmp_path: Path, capsys):
        team = self._team(tmp_path, capsys)
        roster = team / "configs" / "personas.yaml"
        roster.write_text(self._OLD_ROSTER, encoding="utf-8")
        assert main(["--dir", str(tmp_path), "--refresh"]) == 0
        out = capsys.readouterr().out
        # Sakuragi's `model: default` sets nothing, so it is not named.
        assert [line for line in out.splitlines()
                if line.startswith("note: configs/personas.yaml")] == [
            "note: configs/personas.yaml sets a model for the team "
            "(`default_model`), Rukawa; tigerharness no longer reads them. "
            "A persona uses the calling session's model (`model: inherit` in "
            "its agent file); to pin one, set `model:` in "
            ".claude/agents/<Name>.md. Delete those lines from the roster."]
        assert roster.read_text(encoding="utf-8") == self._OLD_ROSTER

    def test_one_line_reads_singular(self, tmp_path: Path):
        from tigerharness.init import roster_model_note
        (tmp_path / "configs").mkdir()
        (tmp_path / "configs" / "personas.yaml").write_text(
            "personas:\n  - name: Rukawa\n    model: gpt-6-astra\n")
        note = roster_model_note(tmp_path)
        assert note.startswith("note: configs/personas.yaml sets a model "
                               "for Rukawa; tigerharness no longer reads "
                               "it.")
        assert note.endswith("Delete that line from the roster.")

    def test_a_0_6_roster_that_set_no_model_draws_none(
        self, tmp_path: Path, capsys,
    ):
        """Shohoku's shape: `default_model: ""` and only the commented
        hints a 0.6.x init wrote."""
        team = self._team(tmp_path, capsys)
        (team / "configs" / "personas.yaml").write_text(
            "default_persona: chief\n"
            "default_vendor: claude\n"
            'default_model: ""\n'
            "personas:\n"
            "  - name: chief\n"
            '    description: "c"\n'
            "    # vendor: default   # claude | chatgpt | default\n"
            "    # model: default    # a model id, or default\n",
            encoding="utf-8")
        assert main(["--dir", str(tmp_path), "--refresh"]) == 0
        assert "sets a model" not in capsys.readouterr().out

    def test_a_new_team_draws_none(self, tmp_path: Path, capsys):
        from tigerharness.init import leftover_notes
        team = self._team(tmp_path, capsys)
        assert leftover_notes(team) == []

    def test_init_on_an_existing_roster_names_it(self, tmp_path: Path,
                                                 capsys):
        team = self._team(tmp_path, capsys)
        roster = team / "configs" / "personas.yaml"
        roster.write_text(self._OLD_ROSTER, encoding="utf-8")
        assert main(["--dir", str(tmp_path), "--persona", "scout",
                     "--team", "tigers", "--yes", "--no-slack"]) == 0
        err = capsys.readouterr().err
        assert err.count("sets a model for the team (`default_model`), "
                         "Rukawa;") == 1
        agent = (team / ".claude" / "agents" / "scout.md").read_text()
        assert "\nmodel: inherit\n" in agent

    def test_an_unreadable_roster_draws_none(self, tmp_path: Path):
        from tigerharness.init import roster_model_note
        assert roster_model_note(tmp_path) == ""
        (tmp_path / "configs").mkdir()
        (tmp_path / "configs" / "personas.yaml").write_text("personas: [x\n")
        assert roster_model_note(tmp_path) == ""

    def test_without_pyyaml_it_stays_quiet(self, tmp_path: Path,
                                           monkeypatch, caplog):
        """The roster reader's "pyyaml is not installed" warning comes
        from the vendor note and the agent-file pass already; this note
        does not repeat it."""
        import sys as _sys
        from tigerharness.init import roster_model_note
        (tmp_path / "configs").mkdir()
        (tmp_path / "configs" / "personas.yaml").write_text(
            "default_model: opus\n")
        assert roster_model_note(tmp_path).startswith("note:")
        monkeypatch.setitem(_sys.modules, "yaml", None)
        with caplog.at_level(logging.WARNING):
            assert roster_model_note(tmp_path) == ""
        assert caplog.text == ""

    def test_the_model_flag_is_gone(self, tmp_path: Path, capsys):
        with pytest.raises(SystemExit) as exc:
            main(["--dir", str(tmp_path), "--persona", "chief", "--team",
                  "tigers", "--yes", "--model", "opus"])
        assert exc.value.code == 2
        assert "unrecognized arguments: --model" in capsys.readouterr().err
        assert not (tmp_path / "tigers").exists()


class TestRefreshMemoryLeftovers:
    """Phase 6: ``init --refresh`` names what retired tiger-memory left --
    the drive-thread registry, ``memories/``, the team defaults file, a
    SessionStart hook or settings ``env`` entry for it, and each
    ``personas/<Name>/prompt.md`` an agent file replaced -- by name only,
    and changes none of it."""

    _SWEEP_HOOK = {"matcher": "startup", "hooks": [{
        "type": "command",
        "command": 'bash "$CLAUDE_PROJECT_DIR/.claude/hooks/sweep-bootstrap.sh"',
    }]}

    def _team(self, tmp_path: Path, capsys) -> Path:
        assert main(["--dir", str(tmp_path), "--persona", "chief",
                     "--team", "tigers", "--yes"]) == 0
        capsys.readouterr()
        return tmp_path / "tigers"

    def test_every_memory_leftover_is_named_and_kept(
        self, tmp_path: Path, capsys,
    ):
        team = self._team(tmp_path, capsys)
        registry = team / "journal" / ".drive-sessions.json"
        registry.parent.mkdir(parents=True, exist_ok=True)
        registry.write_text('{"171.99": {"task_id": "t1"}}')
        store = team / "memories" / "chief" / "journal" / "skills.md"
        store.parent.mkdir(parents=True)
        store.write_text("secret skill\n")
        defaults = team / "configs" / "tiger-memory.defaults.yaml"
        defaults.write_text("sweep:\n  floor_hours: 12\n")
        settings = team / ".claude" / "settings.json"
        data = json.loads(settings.read_text())
        data["hooks"]["SessionStart"] = [
            self._SWEEP_HOOK,
            {"hooks": [{"type": "command",
                        "command": "tigerharness journal sweep"}]},
            BOARD_WATCH_HOOK_ENTRY,
        ]
        # Keys, not values (D-4): NOTES_DIR names tiger-memory only in its
        # value, so it is the team's business.
        data["env"] = {"TIGER_MEMORY_CONFIG": "/secret/path.yaml",
                       "NOTES_DIR": "memories/chief/tiger-memory.config.yaml",
                       "TIGERHARNESS_PERSONAS_CONFIG": "configs/personas.yaml"}
        settings.write_text(json.dumps(data))
        local = team / ".claude" / "settings.local.json"
        local_data = json.loads(local.read_text())
        # One hook at a time (D-4): "echo keep" shares a group with the
        # doctor hook and is not named with it.
        local_data["hooks"] = {"SessionStart": [
            self._SWEEP_HOOK,
            {"hooks": [{"type": "command", "command": "echo keep"},
                       {"type": "command", "command": "tiger-memory doctor"}]},
        ]}
        local_data["env"] = {"TIGER_MEMORY_CLI": "/bin/tm",
                             "TIGERHARNESS_SWEEP_FLOOR": "12", "KEEP": "1"}
        local.write_text(json.dumps(local_data))
        from tigerharness import systemd as sd
        unit_dir = sd.default_unit_dir()
        (unit_dir / "tigermemory-doctor.service").write_text(
            f"[Service]\nWorkingDirectory={team}\n"
            f"ExecStart={team}/scripts/doctor_cron.py\n")
        (unit_dir / "tigermemory-doctor.timer").write_text(
            "[Timer]\nOnCalendar=daily\n")
        for name in ("chief", "scout"):
            _prompt(team, name, f"You are {name}.\n")
        (team / ".claude" / "agents" / "scout.md").write_text("x\n")
        _prompt(team, "ghost", "No agent file yet.\n")
        files = [registry, store, defaults, settings, local,
                 *sorted((team / "personas").rglob("*.md")),
                 *sorted(unit_dir.iterdir())]
        before = {f: f.read_bytes() for f in files}
        assert main(["--dir", str(tmp_path), "--refresh"]) == 0
        out = capsys.readouterr().out
        notes = [ln for ln in out.splitlines() if ln.startswith("note:")]
        assert notes == [
            "note: journal/.drive-sessions.json is the retired drive-thread "
            "registry; nothing reads it since tiger-memory retired. Delete "
            "it.",
            "note: memories/ holds tiger-memory stores, which nothing reads "
            "any more. Copy each persona's into its notebook with "
            "`tigerharness memory export` (it never overwrites a notebook), "
            "curate the result, then delete memories/.",
            "note: configs/tiger-memory.defaults.yaml is left over; only "
            "tiger-memory read it. Delete it.",
            "note: .claude/settings.json has 1 SessionStart hook naming "
            "tiger-memory or its sweep (group 1 hook 1), both retired; it "
            "can only fail now. Remove that hook and any script it runs; "
            "any other hook in the same group stays.",
            "note: .claude/settings.json sets TIGER_MEMORY_CONFIG in its env "
            "for tiger-memory, which is retired; nothing reads it. Delete "
            "that entry.",
            "note: .claude/settings.json sets TIGERHARNESS_PERSONAS_CONFIG in "
            "its env; nothing reads it (tigerharness finds the roster in the "
            "team folder). Delete that entry.",
            "note: .claude/settings.local.json has 2 SessionStart hooks "
            "naming tiger-memory or its sweep (group 1 hook 1, group 2 hook "
            "2), both retired; each can only fail now. Remove those hooks "
            "and any script they run; any other hook in the same group "
            "stays.",
            "note: .claude/settings.local.json sets TIGER_MEMORY_CLI in its "
            "env for tiger-memory, which is retired; nothing reads it. "
            "Delete that entry.",
            f"note: {unit_dir} holds the retired tiger-memory doctor's units "
            "for this team: tigermemory-doctor.service, "
            "tigermemory-doctor.timer. What they run is gone; disable the "
            "timer, then remove the units and the script they run "
            "(docs/upgrading.md in the tigerharness repo).",
            "note: personas/<Name>/prompt.md is left over for chief, scout: "
            "each has its agent file (.claude/agents/<Name>.md), which is "
            "what loads now. Trim the agent file to what the persona needs, "
            "then delete its personas/<Name>/ folder.",
            "note: .claude/agents/ also holds scout.md, which matches no "
            "roster persona; a refresh leaves it as it is.",
        ]
        for secret in ("/secret/path.yaml", "/bin/tm", "secret skill",
                       "sweep-bootstrap", "171.99", "doctor_cron"):
            assert secret not in out
        assert {f: f.read_bytes() for f in files} == before

    def test_one_env_entry_reads_singular(self, tmp_path: Path):
        from tigerharness.init import leftover_notes
        (tmp_path / ".claude").mkdir()
        (tmp_path / ".claude" / "settings.json").write_text(
            json.dumps({"env": {"TIGER_MEMORY_CONFIG": "x"}}))
        assert leftover_notes(tmp_path) == [
            "note: .claude/settings.json sets TIGER_MEMORY_CONFIG in its env "
            "for tiger-memory, which is retired; nothing reads it. Delete "
            "that entry."]

    @pytest.mark.parametrize("text", [
        "{oops", "[]", '"hooks"', '{"hooks": []}',
        '{"hooks": {"SessionStart": {"matcher": "sweep"}}}',
        '{"hooks": {"SessionStart": [{"hooks": [{"command": '
        '"tigerharness journal sweep --format json"}]}]}}',
        '{"hooks": {"PreToolUse": [{"hooks": [{"command": "sweep.sh"}]}]}}',
        '{"env": ["TIGER_MEMORY_CONFIG"]}',
        # D-4: env is judged by key, never by value.
        '{"env": {"NOTES": "memories/x/tiger-memory.config.yaml", '
        '"SWEEP_EVERY": "12"}}',
        # D-4: the journal's own sweep, with flags or by its alias j.
        '{"hooks": {"SessionStart": [{"hooks": [{"command": '
        '"tigerharness journal --journal-dir journal sweep --format json"}, '
        '{"command": "uv run tigerharness j sweep"}, '
        '{"command": "python -m tigerharness.journal sweep"}]}]}}',
        '{"hooks": {"SessionStart": [{"matcher": "sweep", "hooks": "x"}]}}',
    ])
    def test_settings_without_memory_entries_are_quiet(
        self, tmp_path: Path, text: str,
    ):
        from tigerharness.init import leftover_notes
        (tmp_path / ".claude").mkdir()
        (tmp_path / ".claude" / "settings.json").write_text(text)
        assert leftover_notes(tmp_path) == []

    def test_a_prompt_without_an_agent_file_is_not_this_note(
        self, tmp_path: Path,
    ):
        """That persona still loads from its prompt; the agent-file refresh
        names it instead."""
        from tigerharness.init import leftover_notes
        _prompt(tmp_path, "scout", "You are scout.\n")
        (tmp_path / "memories").write_text("a file, not the stores folder")
        (tmp_path / "journal").mkdir()
        (tmp_path / "journal" / ".drive-sessions.json").mkdir()
        assert leftover_notes(tmp_path) == []


class TestRefreshBridgeLeftovers:
    """Phase 5: ``init --refresh`` names what the retired inbound Slack
    bridge left -- its lane file, the root's index and env file, its
    ``.env`` keys, and any unit still serving the root -- and changes none
    of it."""

    def _team(self, tmp_path: Path, capsys) -> Path:
        assert main(["--dir", str(tmp_path), "--persona", "chief",
                     "--team", "tigers", "--yes"]) == 0
        capsys.readouterr()
        return tmp_path / "tigers"

    def _unit(self, unit_dir: Path, name: str, env_file: Path) -> Path:
        unit_dir.mkdir(parents=True, exist_ok=True)
        unit = unit_dir / name
        unit.write_text(
            "[Service]\nExecStart=/venv/bin/python -m tigerharness.slack_bridge\n"
            f"EnvironmentFile={env_file}\n", encoding="utf-8")
        return unit

    def test_every_bridge_leftover_is_named_and_kept(
        self, tmp_path: Path, capsys, sandbox_systemd_user,
    ):
        from tigerharness import systemd as sd
        team = self._team(tmp_path, capsys)
        fragment = team / "configs" / "slack-bridge.yaml"
        fragment.write_text("allowed_user_ids:\n  - U0CEO\n")
        (tmp_path / "slack-bridge.yaml").write_text("lanes:\n  - tigers\n")
        multi_env = tmp_path / "multi-bridge.env"
        multi_env.write_text("SLACK_BOT_TOKEN=xoxb-x\n")
        env = team / "configs" / ".env"
        env.write_text("SLACK_BOT_TOKEN=xoxb-secret\n"
                       "SLACK_APP_TOKEN=xapp-secret\n"
                       "export SLACK_NOTIFY_CHANNEL=C0OPS\n"
                       "TIGER_MEMORY_CLI=/bin/tm\n"
                       "SLACK_APP_TOKEN=xapp-again\n", encoding="utf-8")
        unit_dir = sd.default_unit_dir()
        mine = self._unit(unit_dir, "slack-bridge-root-aa.service", multi_env)
        theirs = self._unit(unit_dir, "slack-bridge-other-bb.service",
                            tmp_path.parent / "elsewhere" / "multi-bridge.env")
        before = {p: p.read_bytes() for p in (fragment, env, multi_env, mine)}
        assert main(["--dir", str(tmp_path), "--refresh"]) == 0
        out = capsys.readouterr().out
        assert "note: configs/slack-bridge.yaml is the retired Slack bridge's lane file" in out
        assert f"note: {tmp_path / 'slack-bridge.yaml'} is the retired Slack bridge's lane index" in out
        assert f"note: {multi_env} is the retired Slack bridge's environment file" in out
        assert ("note: configs/.env still sets SLACK_APP_TOKEN, "
                "TIGER_MEMORY_CLI; only the retired "
                "Slack bridge read them. Delete those lines. Revoke the "
                "app-level token in Slack too.") in out
        assert f"note: {mine} runs the retired Slack bridge for {tmp_path}" in out
        assert theirs.name not in out
        assert "xapp" not in out and "C0OPS" not in out and "/bin/tm" not in out
        assert "docs/upgrading.md" in out
        assert {p: p.read_bytes() for p in before} == before
        assert theirs.exists()
        assert not [c for c in sandbox_systemd_user
                    if "slack-bridge" in " ".join(c)]

    def test_a_unit_owned_through_its_bridges_config_is_named(
        self, tmp_path: Path,
    ):
        """An env file parked outside the root still ties the unit to it
        when the bridges-config it names lives inside (dismiss's rule)."""
        from tigerharness.init import leftover_notes
        root = tmp_path / "root"
        team = root / "tigers"
        (team / "configs").mkdir(parents=True)
        parked = tmp_path / "parked.env"
        parked.write_text(
            f"TIGERHARNESS_BRIDGES_CONFIG={root / 'slack-bridge.yaml'}\n")
        home = tmp_path / "home"
        unit = self._unit(home / ".config" / "systemd" / "user",
                          "slack-bridge-root-cc.service", parked)
        notes = leftover_notes(team, home=home)
        assert notes == [f"note: {unit} runs the retired Slack bridge for "
                         f"{root}, which this tigerharness no longer has. "
                         f"Stop, disable and remove it (docs/upgrading.md "
                         f"in the tigerharness repo)."]

    def test_refresh_from_inside_another_root_names_only_its_own_unit(
        self, tmp_path: Path, monkeypatch,
    ):
        """H1 (phase 5 review), the real tiger-teams layout: each root's
        ``multi-bridge.env`` says ``TIGERHARNESS_BRIDGES_CONFIG=slack-bridge.yaml``
        (relative to the unit's WorkingDirectory). Refreshing a team of one
        root must not name the other root's bridge, wherever it runs from:
        standing in the refreshed root used to resolve the other unit's
        relative config into it."""
        from tigerharness.init import leftover_notes
        home = tmp_path / "home"
        unit_dir = home / ".config" / "systemd" / "user"
        unit_dir.mkdir(parents=True)
        units = {}
        for name in ("tiger-teams", "my-teams"):
            root = tmp_path / name
            (root / "team" / "configs").mkdir(parents=True)
            env = root / "multi-bridge.env"
            env.write_text("TIGERHARNESS_BRIDGES_CONFIG=slack-bridge.yaml\n")
            units[name] = unit_dir / f"slack-bridge-{name}-1.service"
            units[name].write_text(f"[Service]\nWorkingDirectory={root}\n"
                                   f"EnvironmentFile=-{env}\n")
        for cwd in ("tiger-teams", "my-teams"):
            monkeypatch.chdir(tmp_path / cwd)
            notes = leftover_notes(tmp_path / "tiger-teams" / "team", home=home)
            unit_notes = [n for n in notes
                          if "runs the retired Slack bridge" in n]
            assert unit_notes == [
                f"note: {units['tiger-teams']} runs the retired Slack bridge "
                f"for {tmp_path / 'tiger-teams'}, which this tigerharness no "
                f"longer has. Stop, disable and remove it "
                f"(docs/upgrading.md in the tigerharness repo)."]

    def test_unreadable_units_are_no_note(self, tmp_path: Path, monkeypatch):
        from tigerharness import dismiss
        from tigerharness.init import leftover_notes
        team = tmp_path / "root" / "tigers"
        (team / "configs").mkdir(parents=True)
        unit_dir = tmp_path / "home" / ".config" / "systemd" / "user"
        self._unit(unit_dir, "slack-bridge-x.service", tmp_path / "root" / "e")

        def _denied(path):
            raise PermissionError(13, "denied")

        monkeypatch.setattr(dismiss, "_read_env_files_from_unit", _denied)
        assert leftover_notes(team, home=tmp_path / "home") == []

        def _no_listing(self, pattern):
            raise PermissionError(13, "denied")

        monkeypatch.setattr(Path, "glob", _no_listing)
        assert dismiss.bridge_units_of_root(tmp_path, unit_dir) == []

    def test_no_app_token_no_revoke_advice(self, tmp_path: Path):
        from tigerharness.init import leftover_notes
        team = tmp_path / "root" / "tigers"
        (team / "configs").mkdir(parents=True)
        (team / "configs" / ".env").write_text(
            "TIGER_MEMORY_CLI=/bin/tm\nSLACK_NOTIFY_CHANNEL=C0\n")
        assert leftover_notes(team, home=tmp_path / "home") == [
            "note: configs/.env still sets TIGER_MEMORY_CLI; only the "
            "retired Slack bridge read them. Delete those lines."]

    def test_a_clean_team_and_root_have_none(self, tmp_path: Path, capsys):
        from tigerharness.init import leftover_notes
        team = self._team(tmp_path, capsys)
        assert leftover_notes(team) == []


# ---------------------------------------------------------------------------
# Native personas (ADR 0014, phase 6): agent files and autoMemoryDirectory
# ---------------------------------------------------------------------------

def _roster_team(tmp_path: Path, roster: str) -> Path:
    team = tmp_path / "Shohoku"
    (team / "configs").mkdir(parents=True)
    (team / "configs" / "personas.yaml").write_text(roster, encoding="utf-8")
    return team


def _prompt(team: Path, name: str, text: str | bytes) -> Path:
    path = team / "personas" / name / "prompt.md"
    path.parent.mkdir(parents=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding="utf-8")
    return path


def _front(path: Path) -> tuple[dict, str]:
    import yaml as _yaml
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    head, sep, body = text[4:].partition("\n---\n\n")
    assert sep
    return _yaml.safe_load(head), body


class TestAutoMemoryDirectory:
    """``sync_memory``: the default persona's notebook
    loads in the main session through the machine-local setting, merged
    into ``.claude/settings.local.json`` and never clobbered."""

    def _team(self, tmp_path: Path, default: str = "Ayako") -> Path:
        return _roster_team(
            tmp_path, f"default_persona: {default}\npersonas:\n"
                      f"  - name: {default}\n")

    def _settings(self, team: Path) -> Path:
        return team / ".claude" / "settings.local.json"

    def test_a_missing_file_is_created(self, tmp_path: Path):
        from tigerharness.init import sync_memory
        team = self._team(tmp_path)
        result = sync_memory(team)
        target = team.resolve() / ".claude" / "agent-memory" / "Ayako"
        assert (result.status, result.target) == ("added", target)
        assert json.loads(self._settings(team).read_text()) == {
            "autoMemoryDirectory": str(target)}
        assert result.note() == ""

    def test_other_keys_and_mode_are_kept(self, tmp_path: Path):
        from tigerharness.init import sync_memory
        team = self._team(tmp_path)
        settings = self._settings(team)
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps(
            {"permissions": {"allow": ["Bash(ls)"]}, "env": {"X": "1"}}))
        settings.chmod(0o600)
        assert sync_memory(team).status == "added"
        data = json.loads(settings.read_text())
        assert list(data) == ["permissions", "env", "autoMemoryDirectory"]
        assert data["permissions"] == {"allow": ["Bash(ls)"]}
        assert settings.stat().st_mode & 0o777 == 0o600
        assert [p.name for p in settings.parent.iterdir()] == [
            "settings.local.json"]  # no temp file left behind

    def test_the_same_folder_is_a_no_op(self, tmp_path: Path, monkeypatch):
        from tigerharness.init import sync_memory
        monkeypatch.setenv("HOME", str(tmp_path))
        team = self._team(tmp_path)
        settings = self._settings(team)
        settings.parent.mkdir(parents=True)
        for value in (
            str(team.resolve() / ".claude" / "agent-memory" / "Ayako"),
            "~/Shohoku/.claude/agent-memory/Ayako/",
        ):
            settings.write_text(json.dumps({"autoMemoryDirectory": value}))
            before = settings.read_bytes()
            result = sync_memory(team)
            assert (result.status, result.note()) == ("current", "")
            assert settings.read_bytes() == before

    @pytest.mark.parametrize("value", [
        "/somewhere/else", "Shohoku/.claude/agent-memory/Ayako", 5, None])
    def test_another_value_is_left_with_a_note(self, tmp_path: Path, value):
        from tigerharness.init import sync_memory
        team = self._team(tmp_path)
        settings = self._settings(team)
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"autoMemoryDirectory": value}))
        before = settings.read_bytes()
        result = sync_memory(team)
        if value is None:  # an explicit null is "absent": it is set
            assert result.status == "added"
            return
        assert result.status == "different"
        assert settings.read_bytes() == before
        assert result.note().startswith(
            f"note: .claude/settings.local.json sets autoMemoryDirectory "
            f"to {json.dumps(value)}, not the default persona's notebook")

    @pytest.mark.parametrize("content,detail", [
        (b'{"permissions": ', "not valid JSON"),
        (b'["a list"]', "it is not a JSON object"),
        (b'\xff\xfe{}', "cannot read it"),
    ])
    def test_an_unusable_file_is_left_with_a_note(
        self, tmp_path: Path, content: bytes, detail: str,
    ):
        from tigerharness.init import sync_memory
        team = self._team(tmp_path)
        settings = self._settings(team)
        settings.parent.mkdir(parents=True)
        settings.write_bytes(content)
        result = sync_memory(team)
        assert result.status == "unreadable"
        assert detail in result.detail
        assert settings.read_bytes() == content
        assert "Add \"autoMemoryDirectory\": " in result.note()

    def test_a_symlinked_file_is_left(self, tmp_path: Path):
        from tigerharness.init import sync_memory
        team = self._team(tmp_path)
        real = tmp_path / "shared.json"
        real.write_text("{}")
        self._settings(team).parent.mkdir(parents=True)
        self._settings(team).symlink_to(real)
        result = sync_memory(team)
        assert (result.status, result.detail) == (
            "unreadable", "it is a symlink")
        assert real.read_text() == "{}"

    def test_a_change_during_the_merge_wins(self, tmp_path: Path, monkeypatch):
        """Claude Code may save a permission answer while init runs: the
        merge then gives up rather than overwrite it."""
        from tigerharness import init as init_mod
        team = self._team(tmp_path)
        settings = self._settings(team)
        real_replace = init_mod._replace_file

        def racing(path, text, *, expected):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{"permissions": {}}')  # Claude Code, meanwhile
            real_replace(path, text, expected=expected)

        monkeypatch.setattr(claude_setup, "_replace_file", racing)
        result = init_mod.sync_memory(team)
        assert result.status == "unreadable"
        assert "changed while being merged" in result.detail
        assert settings.read_text() == '{"permissions": {}}'
        assert [p.name for p in settings.parent.iterdir()] == [
            "settings.local.json"]

    def test_a_failed_write_is_reported(self, tmp_path: Path, monkeypatch):
        from tigerharness import init as init_mod

        def denied(path, text, *, expected):
            raise PermissionError(13, "denied")

        monkeypatch.setattr(claude_setup, "_replace_file", denied)
        result = init_mod.sync_memory(self._team(tmp_path))
        assert result.status == "unreadable"
        assert result.detail.startswith("cannot write it:")

    @pytest.mark.parametrize("roster", [
        "personas:\n  - name: Ayako\n",
        "default_persona: Chuan Ying\npersonas:\n  - name: Chuan Ying\n",
    ])
    def test_no_usable_default_persona(self, tmp_path: Path, roster: str):
        from tigerharness.init import sync_memory
        team = _roster_team(tmp_path, roster)
        result = sync_memory(team)
        assert result.status == "no-default"
        assert not self._settings(team).exists()
        assert "names no default_persona" in result.note()


class TestTeamDefaultPersona:
    def test_alias_is_resolved(self, tmp_path: Path):
        from tigerharness.init import team_default_persona
        team = _roster_team(tmp_path, (
            "default_persona: Mumu\npersonas:\n"
            "  - name: Kogure\n    aliases: [Mumu]\n"))
        assert team_default_persona(team) == "Kogure"

    @pytest.mark.parametrize("line,expected", [
        ('default_persona: "Ayako"  # the manager\n', "Ayako"),
        ("default_persona: 'Ayako'\n", "Ayako"),
        ("default_persona: Ayako\n", "Ayako"),
        ('default_persona: ""\n', None),
        ("# default_persona: Ayako\n", None),
    ])
    def test_without_pyyaml_the_line_is_read(
        self, tmp_path: Path, monkeypatch, line: str, expected,
    ):
        import sys as _sys
        from tigerharness.init import team_default_persona
        monkeypatch.setitem(_sys.modules, "yaml", None)
        team = _roster_team(tmp_path, line + "personas:\n  - name: Ayako\n")
        assert team_default_persona(team) == expected

    def test_unreadable_or_missing_roster(self, tmp_path: Path, monkeypatch):
        import sys as _sys
        from tigerharness.init import team_default_persona
        monkeypatch.setitem(_sys.modules, "yaml", None)
        assert team_default_persona(tmp_path) is None
        team = _roster_team(tmp_path, "")
        (team / "configs" / "personas.yaml").write_bytes(b"\xffdefault")
        assert team_default_persona(team) is None


#: A prompt.md as v0.4.0-v0.6.2 scaffolded it, with the shipped gate.
_V062_PROMPT = """\
You are {persona}, part of team Shohoku.

## Before you start work (read these first)

1. `../charter/README.md` -- the team's charter.

**Session-start gate:** before your first substantive reply in a new
session, read `../memories/{persona}/briefing/README.md` (your
persistent cross-session memory) and follow it -- do not answer
questions about project state before you have. When memory shapes an
answer, say so ("per my memory: ..."). The briefing pays off most once
you've oriented on the team's charter and the project the team owns.

## Working style
"""

#: The v0.3.x gate.
_V03_PROMPT = """\
You are {persona}.

If you have a tiger-memory briefing at
`../memories/{persona}/briefing/README.md`, read that too -- it's
your persistent cross-session memory. The briefing is most useful
once you've already oriented on the team's charter and the project
the team owns.

## Working style"""


class TestWriteMissingAgentFiles:
    """``init --refresh`` gives every roster persona that still has only
    ``personas/<Name>/prompt.md`` an agent file, once."""

    _ROSTER = """\
default_persona: Anzai
default_vendor: claude
personas:
  - name: Ayako
  - name: Anzai
    description: "Coach Anzai: planner"
  - name: Akagi
  - name: Mitsui
    vendor: chatgpt
  - name: Rukawa
  - name: Chuan Ying
  - just a string
  - name: ""
  - name: 5
  - name: Kogure
    description: 5
  - name: Haruko
    vendor: chatgtp
"""

    def _team(self, tmp_path: Path) -> Path:
        team = _roster_team(tmp_path, self._ROSTER)
        ayako = team / ".claude" / "agents" / "Ayako.md"
        ayako.parent.mkdir(parents=True)
        ayako.write_text("hand-curated\n")
        _prompt(team, "Ayako", "old Ayako prompt\n")
        _prompt(team, "Anzai", _V062_PROMPT.format(persona="Anzai"))
        _prompt(team, "Akagi", _V03_PROMPT.format(persona="Akagi"))
        _prompt(team, "Mitsui", "You are Mitsui.\n\n**Session-start gate:** "
                "read `memories/Mitsui/briefing/README.md` first.\n")
        _prompt(team, "Kogure", b"\xff not utf-8")
        _prompt(team, "Haruko", "You are Haruko.\n")
        return team

    def test_the_whole_roster(self, tmp_path: Path):
        from tigerharness.init import write_missing_agent_files
        team = self._team(tmp_path)
        result = write_missing_agent_files(team)
        agents = team / ".claude" / "agents"
        assert result.created == [agents / "Anzai.md", agents / "Akagi.md",
                                  agents / "Mitsui.md", agents / "Haruko.md"]
        # A hand-curated agent file is never touched.
        assert (agents / "Ayako.md").read_text() == "hand-curated\n"

        front, body = _front(agents / "Anzai.md")
        assert front == {"name": "Anzai", "model": "inherit",
                         "memory": "project",
                         "description": "Coach Anzai: planner"}  # default
        assert "Session-start gate" not in body and "briefing" not in body
        assert body.startswith("You are Anzai, part of team Shohoku.")
        assert "## Working style" in body
        front, body = _front(agents / "Akagi.md")
        assert front["description"] == (
            "Use only when the Operator or a task names Akagi. Akagi on "
            "team Shohoku")
        assert "briefing" not in body
        assert body == "You are Akagi.\n\n## Working style\n"
        # Mitsui's own gate wording goes too: any paragraph naming the
        # briefing does.
        assert _front(agents / "Mitsui.md")[1] == "You are Mitsui.\n"

        assert result.notes == [
            "note: Mitsui works on Codex (`vendor:` in configs/personas.yaml)"
            ": the drive timer starts Mitsui's tasks there, once you ran "
            "`tigerharness init --refresh` yourself. A session of Claude Code "
            "cannot be Mitsui: to give Mitsui work, `tigerharness journal new "
            "--persona Mitsui`. For a question, `tigerharness ask codex "
            "<prompt.md>`, with .claude/agents/Mitsui.md named in the prompt.",
            "note: Rukawa has no agent file and no personas/Rukawa/prompt.md "
            "to make one from; write .claude/agents/Rukawa.md by hand.",
            "note: skipped persona 'Chuan Ying': an agent file's name may use "
            "only letters, digits, '-' and '_'. Rename the persona to give "
            "it one.",
            result.notes[3],
            result.notes[4],
            "note: the new agent files leave out each prompt paragraph that "
            "sent the persona to the retired tiger-memory briefing (removed: "
            "Anzai.md 1, Akagi.md 1, Mitsui.md 1); review those files. Each "
            "personas/<Name>/prompt.md is unchanged.",
        ]
        assert result.notes[3].startswith(
            "note: Kogure's agent file was not written: cannot read "
            "personas/Kogure/prompt.md (")
        assert result.notes[4].startswith(
            "note: Haruko's vendor in configs/personas.yaml cannot be read")
        # Run again: everything that could be written was; nothing changes.
        again = write_missing_agent_files(team)
        assert again.created == []
        assert [n for n in again.notes if "Mitsui" in n] == []

    def test_a_file_written_meanwhile_is_kept(self, tmp_path: Path,
                                              monkeypatch):
        from tigerharness import init as init_mod
        team = _roster_team(tmp_path, "personas:\n  - name: Akagi\n")
        _prompt(team, "Akagi", "You are Akagi.\n")

        def raced(path, text):
            raise FileExistsError(17, "exists")

        monkeypatch.setattr(init_mod, "_write_new_file", raced)
        result = init_mod.write_missing_agent_files(team)
        assert (result.created, result.notes) == ([], [])

    def test_a_failed_write_is_named(self, tmp_path: Path, monkeypatch):
        from tigerharness import init as init_mod
        team = _roster_team(tmp_path, "personas:\n  - name: Akagi\n")
        _prompt(team, "Akagi", "You are Akagi.\n")

        def denied(path, text):
            raise PermissionError(13, "denied")

        monkeypatch.setattr(init_mod, "_write_new_file", denied)
        result = init_mod.write_missing_agent_files(team)
        assert result.created == []
        assert result.notes == [
            "note: could not write .claude/agents/Akagi.md ([Errno 13] "
            "denied)."]

    def test_an_unreadable_roster_writes_nothing(self, tmp_path: Path,
                                                 monkeypatch):
        import sys as _sys
        from tigerharness.init import write_missing_agent_files
        team = _roster_team(tmp_path, "personas: [\n")
        _prompt(team, "Akagi", "You are Akagi.\n")
        result = write_missing_agent_files(team)
        assert result.created == []
        assert result.notes[0].startswith(
            "note: no agent files were written: ")
        assert "not valid YAML" in result.notes[0]
        monkeypatch.setitem(_sys.modules, "yaml", None)
        assert write_missing_agent_files(team).notes == [
            "note: no agent files were written: configs/personas.yaml "
            "could not be read as a roster (reading it needs PyYAML, from "
            "tigerharness[all])."]

    def test_a_roster_without_personas_is_quiet(self, tmp_path: Path):
        from tigerharness.init import write_missing_agent_files
        team = _roster_team(tmp_path, "default_persona: Ayako\n")
        result = write_missing_agent_files(team)
        assert (result.created, result.notes) == ([], [])


_BRIEFING_FIXTURE = (Path(__file__).resolve().parent / "fixtures"
                     / "briefing_gates" / "prompt.md")


class TestBriefingParagraphs:
    """P-4: an agent file made from a prompt leaves out every paragraph
    that sends the persona to the retired briefing, in the shapes real
    prompts used (``tests/fixtures/briefing_gates``)."""

    _ROSTER = "default_persona: Lead\npersonas:\n  - name: Lead\n" \
              "  - name: Kaito\n"

    def test_the_real_prompt_shapes(self, tmp_path: Path):
        from tigerharness.init import write_missing_agent_files
        team = _roster_team(tmp_path, self._ROSTER)
        text = _BRIEFING_FIXTURE.read_text(encoding="utf-8")
        prompt = _prompt(team, "Kaito", text)
        result = write_missing_agent_files(team)
        body = _front(team / ".claude" / "agents" / "Kaito.md")[1]
        assert "briefing" not in body
        kept = [
            "You are Kaito, the harbor master of team Harbor.",
            "## Where you live and where you work\n\n- **Home base**",
            "## Memory model\n\nAcross separate conversations",
            "old notes live under `memories/Kaito/journal/`.\n\n"
            "## Working style",
            "## Working style\n\nPlain words, short reports.\n",
        ]
        assert all(k in body for k in kept)
        assert body.endswith("Plain words, short reports.\n")
        assert body.count("\n\n") == text.count("\n\n") - 3
        assert prompt.read_text(encoding="utf-8") == text
        assert result.notes == [
            "note: Lead has no agent file and no personas/Lead/prompt.md to "
            "make one from; write .claude/agents/Lead.md by hand.",
            "note: the new agent files leave out each prompt paragraph that "
            "sent the persona to the retired tiger-memory briefing (removed: "
            "Kaito.md 3); review those files. Each personas/<Name>/prompt.md "
            "is unchanged."]

    def test_a_crlf_prompt_splits_the_same(self, tmp_path: Path):
        from tigerharness.init import _drop_briefing_paragraphs
        text = _BRIEFING_FIXTURE.read_text(encoding="utf-8")
        lf, n_lf = _drop_briefing_paragraphs(text)
        crlf, n_crlf = _drop_briefing_paragraphs(text.replace("\n", "\r\n"))
        assert n_lf == n_crlf == 3
        assert crlf == lf.replace("\n", "\r\n")

    @pytest.mark.parametrize("text, out, n", [
        ("A\n\nsee memories/X/briefing/\n", "A\n", 1),
        ("read briefing/README.md\n\n\n  \nB\n", "B\n", 1),
        ("A\n\nB\n", "A\n\nB\n", 0),
        ("A", "A", 0),
        ("A\n\nmemories/X/briefing\n\nB", "A\n\nB", 1),
        ("only memories/X/briefing/README.md\n", "", 1),
    ])
    def test_paragraph_edges(self, text, out, n):
        from tigerharness.init import _drop_briefing_paragraphs
        assert _drop_briefing_paragraphs(text) == (out, n)

    def test_a_one_paragraph_prompt_is_copied_whole(self, tmp_path: Path):
        from tigerharness.init import write_missing_agent_files
        team = _roster_team(tmp_path, self._ROSTER)
        _prompt(team, "Kaito", "You are Kaito; read "
                "`memories/Kaito/briefing/README.md` first.\n")
        result = write_missing_agent_files(team)
        assert _front(team / ".claude" / "agents" / "Kaito.md")[1] == (
            "You are Kaito; read `memories/Kaito/briefing/README.md` "
            "first.\n")
        assert result.notes[-1] == (
            "note: personas/Kaito/prompt.md is one paragraph that names the "
            "tiger-memory briefing, so .claude/agents/Kaito.md copies it "
            "whole; edit the briefing out by hand.")


class TestExistingAgentFiles:
    """P-1: a persona that already has a hand-made agent file under
    another name gets no second one."""

    _ROSTER = """\
default_persona: Angre
personas:
  - name: Angre
    aliases: [Angre, 昂热]
  - name: Chuanying
    aliases: [chuanying, 传鹰]
  - name: Huangrong
    aliases: [Huangrong, 黄蓉, Ronger]
  - name: Li
  - name: Lin
  - name: Nuonuo
"""

    def _team(self, tmp_path: Path) -> Path:
        team = _roster_team(tmp_path, self._ROSTER)
        agents = team / ".claude" / "agents"
        agents.mkdir(parents=True)
        (agents / "Writer-ChuanYing.md").write_text(
            "---\nname: writer-chuanying\ntools: Read, Write\n---\n\nx\n")
        (agents / "architect.md").write_text(
            "---\nname: 黄蓉\ndescription: architect\n---\n\nx\n")
        (agents / "Lin.md").write_text("no front matter\n")
        (agents / "tools-only.md").write_text("---\nname: [unclosed\n---\n")
        (agents / "unterminated.md").write_text("---\nname: x\n")
        (agents / "seq.md").write_text("---\nname: [a, b]\n---\n")
        (agents / "binary.md").write_bytes(b"\xff\xfe")
        for name in ("Angre", "Chuanying", "Huangrong", "Li", "Lin", "Nuonuo"):
            _prompt(team, name, f"You are {name}.\n")
        return team

    def test_a_matching_file_means_no_second_agent(self, tmp_path: Path):
        from tigerharness.init import write_missing_agent_files
        team = self._team(tmp_path)
        agents = team / ".claude" / "agents"
        result = write_missing_agent_files(team)
        # Lin.md is Lin's own, not a copy of Li's: Li still gets one.
        assert result.created == [agents / "Angre.md", agents / "Li.md",
                                  agents / "Nuonuo.md"]
        assert not (agents / "Chuanying.md").exists()
        assert not (agents / "Huangrong.md").exists()
        assert result.notes == [
            "note: skipped Chuanying: .claude/agents/Writer-ChuanYing.md "
            "already looks like Chuanying's agent file (its name contains "
            "'Chuanying'), so no .claude/agents/Chuanying.md was written "
            "beside it. Rename it to .claude/agents/Chuanying.md and add "
            "`memory: project` to its front matter, or merge the two by "
            "hand.",
            "note: skipped Huangrong: .claude/agents/architect.md already "
            "looks like Huangrong's agent file (its name contains '黄蓉'), "
            "so no .claude/agents/Huangrong.md was written beside it. Rename "
            "it to .claude/agents/Huangrong.md and add `memory: project` to "
            "its front matter, or merge the two by hand.",
            "note: .claude/agents/ also holds binary.md, seq.md, "
            "tools-only.md, unterminated.md, which match no roster persona; "
            "a refresh leaves them as they are.",
        ]
        again = write_missing_agent_files(team)
        assert again.created == [] and len(again.notes) == 3

    def test_without_pyyaml_only_file_names_match(self, tmp_path: Path,
                                                  monkeypatch):
        import sys as _sys
        from tigerharness import init as init_mod
        path = tmp_path / "a.md"
        path.write_text("---\nname: 黄蓉\n---\n")
        assert init_mod._agent_front_name(path) == "黄蓉"
        monkeypatch.setitem(_sys.modules, "yaml", None)
        assert init_mod._agent_front_name(path) == ""


class TestAgentFileRendering:
    @pytest.mark.parametrize("name", ["123", "true", "null", "1e3", "~"])
    def test_a_name_yaml_would_retype_stays_a_string(self, name):
        import yaml as _yaml
        from tigerharness.init import render_agent_file
        text = render_agent_file(name, "d", "x\n", is_default=True)
        assert _yaml.safe_load(text[4:text.index("\n---\n")])["name"] == name

    def test_the_description_names_the_roster_aliases(self):
        from tigerharness.init import _agent_description
        aliases = ["Anzai", "安西教练", "Anxi  jiaolian", "anxi JIAOLIAN", 5,
                   None, "  "]
        assert _agent_description("Anzai", "Coach.", is_default=False,
                                  aliases=aliases) == (
            "Use only when the Operator or a task names Anzai (安西教练, "
            "Anxi jiaolian). Coach.")
        assert _agent_description("Anzai", "Coach.", is_default=False,
                                  aliases="Anxi") == (
            "Use only when the Operator or a task names Anzai. Coach.")
        assert _agent_description("Anzai", "Coach.", is_default=True,
                                  aliases=aliases) == "Coach."

    def test_a_body_without_a_final_newline_gets_one(self):
        from tigerharness.init import render_agent_file
        text = render_agent_file("Ayako", "", "You are Ayako.",
                                 is_default=True)
        assert text == ('---\nname: "Ayako"\ndescription: ""\n'
                        'model: inherit\nmemory: project\n---\n\n'
                        'You are Ayako.\n')

    def test_an_empty_description_keeps_the_lead(self):
        from tigerharness.init import _agent_description
        assert _agent_description("Akagi", "  \n", is_default=False) == (
            "Use only when the Operator or a task names Akagi.")

    def test_description_is_one_line(self):
        from tigerharness.init import render_agent_file
        text = render_agent_file(
            "Akagi", "captain of\nthe team: \"tall\"", "x\n",
            is_default=True)
        assert 'description: "captain of the team: \\"tall\\""\n' in text

    def test_an_agent_file_is_never_replaced(self, tmp_path: Path):
        """The O_EXCL create is the last guard behind every exists()
        check: a file that appeared meanwhile is never truncated."""
        from tigerharness.init import _write_new_file
        path = tmp_path / ".claude" / "agents" / "Ayako.md"
        _write_new_file(path, "first\n")
        with pytest.raises(FileExistsError):
            _write_new_file(path, "second\n")
        assert path.read_text() == "first\n"

    def test_gitignore_keeps_machine_local_settings_out(self):
        assert ".claude/settings.local.json" in _GITIGNORE.splitlines()
        assert ".claude/agent-memory-local/" in _GITIGNORE.splitlines()
        assert ".claude/agent-memory/" not in _GITIGNORE.splitlines()


class TestNativePersonaCli:
    """``init`` and ``init --refresh`` end to end."""

    def _team(self, tmp_path: Path, capsys) -> Path:
        assert main(["--dir", str(tmp_path), "--persona", "chief",
                     "--team", "tigers", "--yes"]) == 0
        capsys.readouterr()
        return tmp_path / "tigers"

    def _refresh(self, tmp_path: Path, capsys) -> str:
        assert main(["--dir", str(tmp_path), "--refresh"]) == 0
        return capsys.readouterr().out

    def test_new_team_output_names_the_agent_file(self, tmp_path, capsys):
        assert main(["--dir", str(tmp_path), "--persona", "chief",
                     "--team", "tigers", "--yes"]) == 0
        out = capsys.readouterr().out
        assert "  tigers/.claude/agents/chief.md\n" in out
        assert "  tigers/.claude/settings.local.json\n" in out
        assert "1. Edit tigers/.claude/agents/chief.md (the persona's " \
               "agent file" in out

    def test_refresh_writes_agent_files_and_the_setting_once(
        self, tmp_path: Path, capsys,
    ):
        team = self._team(tmp_path, capsys)
        (team / "configs" / "personas.yaml").write_text(
            (team / "configs" / "personas.yaml").read_text()
            + "  - name: scout\n")
        _prompt(team, "scout", "You are scout.\n")
        (team / ".claude" / "settings.local.json").unlink()
        out = self._refresh(tmp_path, capsys)
        assert ("Wrote 1 agent file(s) from personas/<Name>/prompt.md "
                "(written once: edit them; a refresh never rewrites them):\n"
                "  tigers/.claude/agents/scout.md\n") in out
        assert ("Set autoMemoryDirectory in tigers/.claude/"
                "settings.local.json to the default persona's notebook: "
                f"{team.resolve() / '.claude' / 'agent-memory' / 'chief'}"
                ) in out
        # The prompt it came from is named as left over, and kept.
        notes = [ln for ln in out.splitlines() if ln.startswith("note:")]
        assert notes == [
            "note: personas/<Name>/prompt.md is left over for scout: each "
            "has its agent file (.claude/agents/<Name>.md), which is what "
            "loads now. Trim the agent file to what the persona needs, then "
            "delete its personas/<Name>/ folder."]
        assert (team / "personas" / "scout" / "prompt.md").is_file()
        assert "Nothing to do" in self._refresh(tmp_path, capsys)

    def test_notes_are_printed_when_nothing_changed(
        self, tmp_path: Path, capsys,
    ):
        team = self._team(tmp_path, capsys)
        (team / ".claude" / "settings.local.json").write_text(
            '{"autoMemoryDirectory": "/elsewhere"}')
        (team / "configs" / "personas.yaml").write_text(
            (team / "configs" / "personas.yaml").read_text()
            + "  - name: ghost\n")
        out = self._refresh(tmp_path, capsys)
        assert "Nothing to do" in out
        assert "note: ghost has no agent file" in out
        assert ('note: .claude/settings.local.json sets autoMemoryDirectory '
                'to "/elsewhere"') in out

    def test_init_notes_a_settings_file_it_left(self, tmp_path, capsys):
        team = self._team(tmp_path, capsys)
        (team / ".claude" / "settings.local.json").write_text("{oops")
        assert main(["--dir", str(tmp_path), "--persona", "scout",
                     "--team", "tigers", "--yes"]) == 0
        err = capsys.readouterr().err
        assert "note: .claude/settings.local.json was left as it is " \
               "(not valid JSON" in err
        assert (team / ".claude" / "settings.local.json").read_text() == \
            "{oops"

    def test_a_persona_on_another_vendor_gets_a_note(self, tmp_path, capsys):
        self._team(tmp_path, capsys)
        roster = tmp_path / "tigers" / "configs" / "personas.yaml"
        roster.write_text(roster.read_text() + "  - name: scout\n"
                          "    vendor: chatgpt\n")
        assert main(["--dir", str(tmp_path), "--persona", "scout",
                     "--team", "tigers", "--yes"]) == 0
        err = capsys.readouterr().err
        assert "note: scout works on Codex (`vendor:` in configs/personas.yaml)" in err
        assert (tmp_path / "tigers" / ".claude" / "agents" / "scout.md"
                ).is_file()

    def test_an_older_persona_is_pointed_at_refresh(self, tmp_path, capsys):
        team = self._team(tmp_path, capsys)
        _prompt(team, "scout", "You are scout.\n")
        assert main(["--dir", str(tmp_path), "--persona", "scout",
                     "--team", "tigers", "--yes"]) == 1
        assert "init --refresh" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# configs/.env is private (a4: init left it as the umask made it, 0644)
# ---------------------------------------------------------------------------

class TestEnvFileMode:
    @pytest.fixture(autouse=True)
    def open_umask(self):
        """The common umask, under which the old init wrote 0644."""
        old = os.umask(0o022)
        yield
        os.umask(old)

    @staticmethod
    def _mode(path: Path) -> int:
        return path.stat().st_mode & 0o777

    def test_a_new_team_gets_it_private(self, tmp_path: Path):
        team = tmp_path / "tigers"
        create_team(team, include_slack=True)
        assert self._mode(team / "configs" / ".env") == 0o600

    def test_slack_added_to_an_existing_team_gets_it_private(self, tmp_path: Path):
        init(persona="chief", team="tigers", include_slack=False,
             search_root=tmp_path)
        team_dir, _, _ = init(persona="scout", team="tigers",
                              include_slack=True, search_root=tmp_path)
        assert self._mode(team_dir / "configs" / ".env") == 0o600

    def test_write_if_missing_keeps_its_plain_mode_by_default(self, tmp_path: Path):
        assert _write_if_missing(tmp_path / "a" / "f", "x")
        assert self._mode(tmp_path / "a" / "f") == 0o644
        assert not _write_if_missing(tmp_path / "a" / "f", "y", 0o600)
        assert (tmp_path / "a" / "f").read_text() == "x"

    def test_a_link_to_nothing_is_never_written_through(self, tmp_path: Path):
        """N1: it ended init in a traceback. Writing through it would put
        the token's template wherever the link points."""
        team = tmp_path / "tigers"
        (team / "configs").mkdir(parents=True)
        target = tmp_path / "elsewhere" / "planted.env"
        (team / "configs" / ".env").symlink_to(target)
        create_team(team, include_slack=True)
        assert not target.exists() and not target.parent.exists()
        assert (team / "configs" / ".env").is_symlink()

    def _refresh(self, tmp_path: Path, capsys) -> str:
        capsys.readouterr()
        assert main(["--refresh", "--dir", str(tmp_path), "--team", "tigers"]) == 0
        return capsys.readouterr().out

    def test_refresh_never_changes_a_file_through_a_linked_folder(
        self, tmp_path: Path, capsys,
    ):
        """N2: a configs/ folder that is a symlink leads outside the team
        just as a linked configs/.env does."""
        assert main(["--dir", str(tmp_path), "--team", "tigers", "--persona",
                     "chief", "--yes", "--no-slack", "--no-remote-control"]) == 0
        configs = tmp_path / "tigers" / "configs"
        shared = tmp_path / "shared-configs"
        configs.rename(shared)
        configs.symlink_to(shared)
        (shared / ".env").write_text("SLACK_BOT_TOKEN=xoxb-1\n")
        (shared / ".env").chmod(0o640)
        out = self._refresh(tmp_path, capsys)
        assert ("note: configs/ is a symlink, so configs/.env leads to a file "
                "that group or others can open (mode 640), so it was left as "
                "it is") in out
        assert self._mode(shared / ".env") == 0o640

    def test_refresh_makes_an_open_one_private(self, tmp_path: Path, capsys):
        assert main(["--dir", str(tmp_path), "--team", "tigers", "--persona",
                     "chief", "--yes", "--no-slack", "--no-remote-control"]) == 0
        env = tmp_path / "tigers" / "configs" / ".env"
        env.write_text("SLACK_BOT_TOKEN=xoxb-1\n")
        env.chmod(0o644)
        out = self._refresh(tmp_path, capsys)
        assert ("Made configs/.env private (mode 600, was 644): it holds the "
                "Slack token.") in out
        assert "Nothing to do" not in out
        assert self._mode(env) == 0o600
        assert env.read_text() == "SLACK_BOT_TOKEN=xoxb-1\n"
        out = self._refresh(tmp_path, capsys)
        assert "Nothing to do" in out and "configs/.env" not in out

    def test_refresh_never_changes_what_a_link_points_to(
        self, tmp_path: Path, capsys,
    ):
        """chmod follows a link, and its file may be outside the team."""
        assert main(["--dir", str(tmp_path), "--team", "tigers", "--persona",
                     "chief", "--yes", "--no-slack", "--no-remote-control"]) == 0
        shared = tmp_path / "shared.env"
        shared.write_text("SLACK_BOT_TOKEN=xoxb-1\n")
        shared.chmod(0o640)
        (tmp_path / "tigers" / "configs" / ".env").symlink_to(shared)
        out = self._refresh(tmp_path, capsys)
        assert "Nothing to do" in out
        assert ("note: configs/.env links to a file that group or others can "
                "open (mode 640), so it was left as it is") in out
        assert self._mode(shared) == 0o640
        shared.chmod(0o600)
        assert "configs/.env" not in self._refresh(tmp_path, capsys)

    def test_what_cannot_be_made_private_is_said(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ):
        from tigerharness import init as init_mod

        team = tmp_path / "t"
        assert init_mod.make_env_private(team).status == "missing"
        (team / "configs").mkdir(parents=True)
        env = team / "configs" / ".env"
        env.write_text("x")
        env.chmod(0o604)

        def chmod(path, mode):
            raise PermissionError(1, "not yours")
        monkeypatch.setattr(init_mod.os, "chmod", chmod)
        got = init_mod.make_env_private(team)
        assert (got.status, got.line) == ("left", (
            "note: group or others can open configs/.env (mode 604), and it "
            "could not be made private: PermissionError: [Errno 1] not yours"))
        monkeypatch.undo()
        env.unlink()
        (team / "configs").rmdir()
        (team / "configs").write_text("not a folder")
        got = init_mod.make_env_private(team)
        assert got.status == "left"
        assert got.line.startswith("note: configs/.env cannot be checked "
                                   "(NotADirectoryError: ")


# ------------------------------------------- what the agent check refuses


class TestAgentCheckNote:
    """An agent file init writes may hold what the agent check refuses:
    it is written all the same, and a note says so (Sakuragi, T3 attack
    5). Only drives and workers run the check."""

    @pytest.mark.parametrize("description, why, who", [
        ("Reviews *.py files", "has a '*' (a YAML alias)", "drives and workers"),
        ('Says "done" when done', "has a backslash", "drives and workers"),
        ("Works in isolation", "names an isolation", "drives and workers"),
        ("Runs reviews in the background", "holds the word 'background'",
         "workers"),
    ])
    def test_recruiting_one_says_so(self, tmp_path: Path, description: str,
                                    why: str, who: str) -> None:
        team = tmp_path / "t"
        add_persona(team, "lead")
        notes: list[str] = []
        add_persona(team, "scout", description=description, notes=notes)
        assert (team / ".claude" / "agents" / "scout.md").exists()
        assert len(notes) == 1
        assert notes[0].startswith(f"note: .claude/agents/scout.md {why}")
        assert notes[0].endswith(
            f"; until that changes, {who} start no agent (the agent "
            f"check). Change those words there and in configs/personas.yaml"
            f": its description, or the persona's or the team's name it "
            f"quotes.")

    def test_a_plain_one_says_nothing(self, tmp_path: Path) -> None:
        notes: list[str] = []
        add_persona(tmp_path / "t", "scout", description="Reviews code",
                    notes=notes)
        add_persona(tmp_path / "t", "lead", description="Reviews *.py")
        assert notes == []

    def test_init_prints_it(self, tmp_path: Path, capsys) -> None:
        """A persona's name is in its description: one named Isolation."""
        init(persona="Isolation", team="tigers", include_slack=False,
             search_root=tmp_path)
        assert ("note: .claude/agents/Isolation.md names an isolation other "
                "than a worktree; until that changes, drives and workers "
                "start no agent") in capsys.readouterr().err

    def test_the_old_teams_refresh_says_so(self, tmp_path: Path) -> None:
        from tigerharness.init import write_missing_agent_files
        team = _roster_team(tmp_path, "personas:\n  - name: Akagi\n"
                                      "    description: Reviews *.py\n")
        _prompt(team, "Akagi", "You are Akagi.\n")
        result = write_missing_agent_files(team)
        assert result.created == [team / ".claude" / "agents" / "Akagi.md"]
        assert result.notes == [
            "note: .claude/agents/Akagi.md has a '*' (a YAML alias) in its "
            "front matter; until that changes, drives and workers start no "
            "agent (the agent check). Change those words there and in "
            "configs/personas.yaml: its description, or the persona's or "
            "the team's name it quotes."]


@pytest.mark.parametrize("flag", [None, True, False])
def test_what_a_team_goes_without_is_said_once(
        flag, tmp_path, made_up_vendor, capsys, sandbox_systemd_user):
    made_up_vendor()
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "personas.yaml").write_text(
        "default_vendor: made-up\n")
    init_module._maybe_install_remote_control(tmp_path, argparse.Namespace(
        remote_control=flag, yes=False))
    assert capsys.readouterr().out == (
        "\nOn Made Up a team goes without: sessions on your phone (Remote "
        "Control); workers; a chat that wakes up when a task finishes; web "
        "pages in unattended work (such a task asks you instead); what a job "
        "cost in money. The rest works as on any vendor (https://github.com/"
        "DingyuZhou/TigerHarness/blob/main/docs/vendors.md).\n")
    assert sandbox_systemd_user == []
