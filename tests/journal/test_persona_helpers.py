"""Tests for the persona helpers in ``journal.scaffold``: the roster
alias map, persona canonicalisation, the team's ``default_persona``, and
the prompt-file check ``journal new`` runs on a defaulted persona.

(This file held the workflow-mode scaffolder's tests until ADR 0014
removed ``kind=workflow``; the helpers it shared with task mode stayed.)"""

from __future__ import annotations

from pathlib import Path

import pytest

from tigerharness.journal.scaffold import validate_personas

#: The personas every fixture team starts with.
_PERSONAS: tuple[str, ...] = ("Anzai", "Akagi", "Ayako")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_team(
    root: Path,
    *,
    personas: list[str] | None = None,
    name: str = "Shohoku",
) -> Path:
    """Build a fake team directory with the given persona registry and
    prompt.md files. Returns the team root path."""
    team = root / "teams" / name
    (team / "configs").mkdir(parents=True)
    if personas is None:
        personas = list(_PERSONAS) + ["Mitsui"]
    lines = ["personas:\n"]
    for p in personas:
        lines.append(f"  - name: {p}\n")
    (team / "configs" / "personas.yaml").write_text("".join(lines))
    for p in personas:
        pdir = team / "personas" / p
        pdir.mkdir(parents=True)
        (pdir / "prompt.md").write_text(f"You are {p}.\n")
    return team


class TestPersonaAliases:
    """Personas can carry an ``aliases:`` list in personas.yaml; the
    scaffolder resolves any alias to its canonical name before
    checking prompt.md."""

    def test_canonicalize_returns_input_when_no_alias_map(self, tmp_path):
        from tigerharness.journal.scaffold import canonicalize_persona
        # No personas.yaml -> empty alias map -> input passes through.
        team = tmp_path / "teams" / "T"
        team.mkdir(parents=True)
        assert canonicalize_persona(team, "Whoever") == "Whoever"

    def test_canonicalize_self_maps_canonical_names(self, tmp_path):
        from tigerharness.journal.scaffold import canonicalize_persona
        team = _make_team(tmp_path)  # Anzai/Akagi/Ayako/Mitsui
        assert canonicalize_persona(team, "Anzai") == "Anzai"
        assert canonicalize_persona(team, "Mitsui") == "Mitsui"

    def test_canonicalize_resolves_aliases(self, tmp_path):
        team = _make_team(tmp_path)
        # Add Kogure with alias Mumu to the team's personas.yaml.
        (team / "configs" / "personas.yaml").write_text(
            "personas:\n"
            "  - name: Anzai\n"
            "  - name: Akagi\n"
            "  - name: Ayako\n"
            "  - name: Mitsui\n"
            "  - name: Kogure\n"
            "    aliases: [Mumu, Kogure-san]\n"
        )
        from tigerharness.journal.scaffold import canonicalize_persona
        assert canonicalize_persona(team, "Mumu") == "Kogure"
        assert canonicalize_persona(team, "Kogure-san") == "Kogure"
        assert canonicalize_persona(team, "Kogure") == "Kogure"

    def test_canonicalize_is_case_and_separator_insensitive(self, tmp_path):
        team = _make_team(tmp_path)
        (team / "configs" / "personas.yaml").write_text(
            "personas:\n"
            "  - name: Kogure\n"
            "    aliases: [Mumu, Kogure-san]\n"
        )
        from tigerharness.journal.scaffold import canonicalize_persona
        assert canonicalize_persona(team, "mumu") == "Kogure"
        assert canonicalize_persona(team, "MUMU") == "Kogure"
        # Separator differences (case + dash/space/underscore) all
        # collapse to the same normalised key.
        assert canonicalize_persona(team, "kogure-SAN") == "Kogure"
        assert canonicalize_persona(team, "kogure san") == "Kogure"
        assert canonicalize_persona(team, "kogure_san") == "Kogure"
        assert canonicalize_persona(team, "  Mumu  ") == "Kogure"

    def test_unknown_name_falls_through_unchanged(self, tmp_path):
        team = _make_team(tmp_path)
        from tigerharness.journal.scaffold import canonicalize_persona
        # Unknown -> input back unchanged. The downstream missing-
        # persona check then catches it.
        assert canonicalize_persona(team, "NotAPersona") == "NotAPersona"

    def test_persona_file_takes_the_name_literally(self, tmp_path):
        """``persona_file`` does not resolve aliases (``validate_personas``
        does, before calling it), so a caller holding a real file name,
        such as dismiss, gets exactly that persona."""
        from tigerharness.journal.scaffold import persona_file
        team = _make_team(tmp_path)
        (team / "configs" / "personas.yaml").write_text(
            "personas:\n"
            "  - name: Kogure\n"
            "    aliases: [Mumu]\n"
        )
        (team / "personas" / "Kogure").mkdir(parents=True)
        (team / "personas" / "Kogure" / "prompt.md").write_text("hi\n")
        assert persona_file(team, "Mumu") is None
        assert persona_file(team, "Kogure") == (
            team / "personas" / "Kogure" / "prompt.md")

    def test_validate_personas_resolves_alias_before_check(self, tmp_path):
        from tigerharness.journal.scaffold import validate_personas
        team = _make_team(tmp_path)
        (team / "configs" / "personas.yaml").write_text(
            "personas:\n"
            "  - name: Anzai\n"
            "  - name: Akagi\n"
            "  - name: Ayako\n"
            "  - name: Kogure\n"
            "    aliases: [Mumu]\n"
        )
        (team / "personas" / "Kogure").mkdir(parents=True)
        (team / "personas" / "Kogure" / "prompt.md").write_text("hi\n")
        # Asking by alias -> alias resolves, prompt found, not missing.
        assert validate_personas(team, {"Mumu"}) == []

    def test_alias_map_non_dict_yaml_root_returns_empty(self, tmp_path):
        """Defense-in-depth: a personas.yaml whose top level is a list
        (typo / wrong file in the slot) yields an empty alias map
        rather than crashing."""
        from tigerharness.journal.scaffold import read_team_alias_map
        team = _make_team(tmp_path)
        (team / "configs" / "personas.yaml").write_text("- list at root\n")
        assert read_team_alias_map(team) == {}

    def test_alias_map_skips_non_dict_entries(self, tmp_path):
        """A `personas:` list with a stray scalar (string / int) at the
        top instead of a dict is skipped, not crashed."""
        from tigerharness.journal.scaffold import read_team_alias_map
        team = _make_team(tmp_path)
        (team / "configs" / "personas.yaml").write_text(
            "personas:\n"
            "  - just a string\n"
            "  - name: Kogure\n"
            "    aliases: [Mumu]\n"
        )
        m = read_team_alias_map(team)
        # The stray scalar dropped; Kogure entry honoured.
        assert m["kogure"] == "Kogure"
        assert m["mumu"] == "Kogure"

    def test_alias_map_skips_entries_missing_name(self, tmp_path):
        """An entry with no `name:` (or a blank one) is skipped."""
        from tigerharness.journal.scaffold import read_team_alias_map
        team = _make_team(tmp_path)
        (team / "configs" / "personas.yaml").write_text(
            "personas:\n"
            "  - description: nameless\n"
            "  - name: '   '\n"  # whitespace-only -> skipped
            "  - name: Kogure\n"
        )
        m = read_team_alias_map(team)
        # Only Kogure survives.
        assert list(m.values()) == ["Kogure"]

    def test_alias_map_skips_non_list_aliases_field(self, tmp_path):
        """A persona whose aliases field is not a list (e.g. a string)
        is honoured for its canonical name but its alias field is
        ignored rather than crashing."""
        from tigerharness.journal.scaffold import read_team_alias_map
        team = _make_team(tmp_path)
        (team / "configs" / "personas.yaml").write_text(
            "personas:\n"
            "  - name: Kogure\n"
            "    aliases: 'should be a list'\n"
        )
        m = read_team_alias_map(team)
        # Self-mapping is present; the malformed aliases field skipped.
        assert m["kogure"] == "Kogure"
        # No alias entries added.
        assert sum(1 for v in m.values() if v == "Kogure") == 1

    def test_alias_map_skips_non_string_alias_entries(self, tmp_path):
        """A stray non-string value inside the aliases list is
        skipped, not coerced."""
        from tigerharness.journal.scaffold import read_team_alias_map
        team = _make_team(tmp_path)
        (team / "configs" / "personas.yaml").write_text(
            "personas:\n"
            "  - name: Kogure\n"
            "    aliases: [Mumu, 42, '   ', '']\n"
        )
        m = read_team_alias_map(team)
        # Only Mumu (and self-Kogure) survive.
        assert m["mumu"] == "Kogure"
        assert m["kogure"] == "Kogure"
        # Nothing else.
        assert len([v for v in m.values() if v == "Kogure"]) == 2

    def test_alias_collision_with_other_personas_canonical_name_loses(
        self, tmp_path,
    ):
        """Adversarial-review fix: when an alias on persona A would
        collide with the CANONICAL name of persona B (regardless of
        file order), the canonical name's self-mapping wins.
        Otherwise lookups of B's own canonical name would silently
        misroute to A."""
        from tigerharness.journal.scaffold import canonicalize_persona
        team = _make_team(tmp_path)
        # Anzai is canonical. Rukawa declares an alias "Anzai" --
        # which would (without the fix) hijack canonical Anzai lookups
        # to point at Rukawa. The canonical layer wins.
        (team / "configs" / "personas.yaml").write_text(
            "personas:\n"
            "  - name: Anzai\n"
            "  - name: Rukawa\n"
            "    aliases: [Anzai]\n"  # collides with Anzai's canonical
        )
        assert canonicalize_persona(team, "Anzai") == "Anzai"

    def test_alias_collision_canonical_name_wins_regardless_of_order(
        self, tmp_path,
    ):
        """Same collision but with the colliding-alias entry FIRST in
        the file. Canonical name still wins -- order doesn't matter."""
        from tigerharness.journal.scaffold import canonicalize_persona
        team = _make_team(tmp_path)
        (team / "configs" / "personas.yaml").write_text(
            "personas:\n"
            "  - name: Rukawa\n"
            "    aliases: [Anzai]\n"  # appears BEFORE Anzai entry
            "  - name: Anzai\n"
        )
        assert canonicalize_persona(team, "Anzai") == "Anzai"

    def test_alias_collision_between_two_aliases_last_wins(self, tmp_path):
        """When two personas declare the SAME alias (neither matches a
        canonical name), the persona that appears LATER in the yaml
        wins -- a documented precedence policy, pinned here so a
        future refactor doesn't silently change it."""
        from tigerharness.journal.scaffold import canonicalize_persona
        team = _make_team(tmp_path)
        (team / "configs" / "personas.yaml").write_text(
            "personas:\n"
            "  - name: Akagi\n"
            "    aliases: [Captain]\n"
            "  - name: Mitsui\n"
            "    aliases: [Captain]\n"  # same alias on a later entry
        )
        # Last-wins among aliases: "Captain" resolves to Mitsui.
        assert canonicalize_persona(team, "Captain") == "Mitsui"

class TestResolveDefaultPersona:
    """Top-level ``default_persona:`` in ``configs/personas.yaml`` is
    the team's "if you don't say who, use this person" knob."""

    def test_none_when_no_yaml(self, tmp_path):
        from tigerharness.journal.scaffold import resolve_default_persona
        team = tmp_path / "teams" / "T"
        team.mkdir(parents=True)
        assert resolve_default_persona(team) is None

    def test_none_when_key_absent(self, tmp_path):
        from tigerharness.journal.scaffold import resolve_default_persona
        team = _make_team(tmp_path)
        # _make_team doesn't add default_persona -- so absent.
        assert resolve_default_persona(team) is None

    def test_returns_key_value(self, tmp_path):
        from tigerharness.journal.scaffold import resolve_default_persona
        team = _make_team(tmp_path)
        (team / "configs" / "personas.yaml").write_text(
            "default_persona: Mitsui\n"
            "personas:\n"
            "  - name: Anzai\n"
            "  - name: Mitsui\n"
        )
        assert resolve_default_persona(team) == "Mitsui"

    def test_resolves_through_alias(self, tmp_path):
        """A team can write `default_persona: Mumu` and have it resolve
        to the canonical Kogure."""
        from tigerharness.journal.scaffold import resolve_default_persona
        team = _make_team(tmp_path)
        (team / "configs" / "personas.yaml").write_text(
            "default_persona: Mumu\n"
            "personas:\n"
            "  - name: Kogure\n"
            "    aliases: [Mumu]\n"
        )
        assert resolve_default_persona(team) == "Kogure"

    def test_strips_whitespace(self, tmp_path):
        from tigerharness.journal.scaffold import resolve_default_persona
        team = _make_team(tmp_path)
        (team / "configs" / "personas.yaml").write_text(
            "default_persona: '  Mitsui  '\n"
            "personas:\n  - name: Mitsui\n"
        )
        assert resolve_default_persona(team) == "Mitsui"

    def test_blank_value_returns_none(self, tmp_path):
        from tigerharness.journal.scaffold import resolve_default_persona
        team = _make_team(tmp_path)
        (team / "configs" / "personas.yaml").write_text(
            "default_persona: '   '\n"
            "personas:\n  - name: Mitsui\n"
        )
        assert resolve_default_persona(team) is None

    def test_non_string_value_returns_none(self, tmp_path):
        from tigerharness.journal.scaffold import resolve_default_persona
        team = _make_team(tmp_path)
        (team / "configs" / "personas.yaml").write_text(
            "default_persona: 42\n"
            "personas:\n  - name: Mitsui\n"
        )
        assert resolve_default_persona(team) is None

    def test_non_dict_yaml_root_returns_none(self, tmp_path):
        from tigerharness.journal.scaffold import resolve_default_persona
        team = _make_team(tmp_path)
        (team / "configs" / "personas.yaml").write_text("- not a dict\n")
        assert resolve_default_persona(team) is None


class TestPersonaFile:
    """``persona_file``: the agent file first (ADR 0014), then the
    prompt.md of an older team."""

    def test_agent_file_wins_over_prompt(self, tmp_path):
        from tigerharness.journal.scaffold import persona_file
        team = _make_team(tmp_path)
        agent = team / ".claude" / "agents" / "Ayako.md"
        agent.parent.mkdir(parents=True)
        agent.write_text("---\nname: Ayako\n---\n")
        assert persona_file(team, "Ayako") == agent
        assert persona_file(team, "Anzai") == (
            team / "personas" / "Anzai" / "prompt.md")
        assert persona_file(team, "Nobody") is None

    def test_agent_file_alone(self, tmp_path):
        from tigerharness.journal.scaffold import persona_file
        team = tmp_path / "t"
        agent = team / ".claude" / "agents" / "Haruko.md"
        agent.parent.mkdir(parents=True)
        agent.write_text("x")
        assert persona_file(team, "Haruko") == agent

    def test_spaced_name_has_only_a_prompt(self, tmp_path):
        """An older team may have a spaced persona folder; an agent's name
        is one word, so no agent file is looked for."""
        from tigerharness.journal.scaffold import persona_file
        team = tmp_path / "t"
        (team / ".claude" / "agents").mkdir(parents=True)
        (team / ".claude" / "agents" / "Chuan Ying.md").write_text("x")
        assert persona_file(team, "Chuan Ying") is None
        (team / "personas" / "Chuan Ying").mkdir(parents=True)
        (team / "personas" / "Chuan Ying" / "prompt.md").write_text("x")
        assert persona_file(team, "Chuan Ying") == (
            team / "personas" / "Chuan Ying" / "prompt.md")

    @pytest.mark.parametrize("name", [
        "", "..", "../Ayako", "a/b", ".claude", "-x", "two  spaces"])
    def test_a_name_that_is_not_a_file_name_has_none(self, tmp_path, name):
        from tigerharness.journal.scaffold import persona_file
        team = _make_team(tmp_path)
        assert persona_file(team, name) is None


class TestValidatePersonas:
    def test_agent_file_counts(self, tmp_path):
        team = _make_team(tmp_path)
        (team / "personas" / "Akagi" / "prompt.md").unlink()
        (team / ".claude" / "agents").mkdir(parents=True)
        (team / ".claude" / "agents" / "Akagi.md").write_text("x")
        assert validate_personas(team, set(_PERSONAS)) == []
        (team / ".claude" / "agents" / "Akagi.md").write_text("")
        assert validate_personas(team, set(_PERSONAS)) == ["Akagi"]

    def test_all_present(self, tmp_path):
        team = _make_team(tmp_path)
        assert validate_personas(team, set(_PERSONAS)) == []

    def test_one_missing(self, tmp_path):
        team = _make_team(tmp_path)
        (team / "personas" / "Akagi" / "prompt.md").unlink()
        assert validate_personas(team, set(_PERSONAS)) == ["Akagi"]

    def test_empty_prompt_is_missing(self, tmp_path):
        team = _make_team(tmp_path)
        (team / "personas" / "Ayako" / "prompt.md").write_text("")
        assert validate_personas(team, set(_PERSONAS)) == ["Ayako"]

    def test_oserror_treated_as_missing(self, monkeypatch, tmp_path):
        team = _make_team(tmp_path)
        original_is_file = Path.is_file

        def _boom(self):
            if "Anzai" in str(self):
                raise OSError("simulated")
            return original_is_file(self)
        monkeypatch.setattr(Path, "is_file", _boom)
        missing = validate_personas(team, set(_PERSONAS))
        assert "Anzai" in missing
