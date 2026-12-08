"""Integration test for the persona-alias + default-persona features
against a realistic, real-shape fixture team (modelled on Shohoku). The
fixture lives at ``tests/journal/fixtures/shohoku_like/`` and mirrors
the production shape -- multiple personas with multilingual aliases and
a top-level ``default_persona``.

The unit tests in ``test_persona_helpers.py`` exercise each helper in
isolation with synthetic yaml strings. This test exercises the HELPERS
AGAINST A REAL FILE TREE so a future edit to either the helpers OR the
fixture (e.g. matching a change made to the real team's yaml shape)
trips the assertion before it reaches production.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tigerharness.journal.scaffold import (
    canonicalize_persona,
    read_team_alias_map,
    resolve_default_persona,
    validate_personas,
)

_FIXTURE = Path(__file__).parent / "fixtures" / "shohoku_like"


@pytest.fixture
def team_root() -> Path:
    """The on-disk fixture team root."""
    return _FIXTURE


class TestRealishTeamConfig:
    def test_alias_map_includes_multilingual_aliases(self, team_root: Path):
        m = read_team_alias_map(team_root)
        # Canonical self-maps.
        assert m["ayako"] == "Ayako"
        assert m["kogure"] == "Kogure"
        # Multi-script aliases.
        assert m["caizi"] == "Ayako"
        assert m["mumu"] == "Kogure"
        # Separator normalisation: "Anxi Jiaolian" -> "anxi-jiaolian".
        assert m["anxi-jiaolian"] == "Anzai"

    def test_default_persona_resolves_to_canonical(self, team_root: Path):
        assert resolve_default_persona(team_root) == "Ayako"

    def test_canonicalize_through_alias(self, team_root: Path):
        # Mumu -> Kogure (the case the Operator runs in production).
        assert canonicalize_persona(team_root, "Mumu") == "Kogure"
        # Case + separator collapse.
        assert canonicalize_persona(team_root, "  mumu  ") == "Kogure"
        assert canonicalize_persona(team_root, "Kogure-senpai") == "Kogure"

    def test_validate_personas_resolves_aliases(self, team_root: Path):
        """validate_personas canonicalises an alias (Mumu -> Kogure) and
        finds the prompt.md on disk. No false 'missing' report."""
        assert validate_personas(team_root, {"Mumu", "Ayako"}) == []

    def test_alias_collision_with_canonical_name_safe(
        self, tmp_path: Path,
    ):
        """A regression test using a fixture-equivalent setup but with
        an alias colliding with another persona's canonical name.
        Canonical names ALWAYS win over alias entries regardless of
        file order -- the lookup of the canonical name stays correct."""
        # Build a tiny team with Akagi (canonical) and Mitsui declaring
        # an alias "Akagi" that would (without the fix) shadow Akagi's
        # canonical lookup.
        team = tmp_path / "T"
        (team / "configs").mkdir(parents=True)
        (team / "configs" / "personas.yaml").write_text(
            "personas:\n"
            "  - name: Mitsui\n"
            "    aliases: [Akagi]\n"  # alias collides with another's canonical
            "  - name: Akagi\n"
        )
        assert canonicalize_persona(team, "Akagi") == "Akagi"
