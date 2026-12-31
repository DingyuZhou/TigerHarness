"""The sample team's skills are the packaged ones, byte for byte.

``examples/tigers`` shows what ``init`` gives a team, so its skills are
copies of the packaged ones. They have drifted before: someone changed a
packaged skill and forgot the copy.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tigerharness import team_text

REPO = Path(__file__).resolve().parents[1]
PACKAGED = "src/tigerharness/_bundled_skills"
COPIES = "examples/tigers/.claude/skills"


def _files(folder: str) -> dict[str, bytes]:
    """The bytes of each file under *folder*, by its path in there."""
    root = REPO / folder
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in root.rglob("*") if p.is_file()}


def test_the_sample_teams_pages_are_what_init_writes():
    for name, text in (("AGENTS.md", team_text._AGENTS_MD),
                       ("knowledge/README.md", team_text._KNOWLEDGE_README),
                       ("knowledge/team-lessons.md", team_text._TEAM_LESSONS)):
        page = REPO / "examples" / "tigers" / name
        assert page.read_text("utf-8") == text.format(team="tigers"), name


def test_the_sample_teams_skills_are_the_packaged_ones():
    packaged, copies = _files(PACKAGED), _files(COPIES)
    assert packaged, f"no skill files in {PACKAGED}"
    problems = []
    for name in sorted(packaged.keys() | copies.keys()):
        source, copy = f"{PACKAGED}/{name}", f"{COPIES}/{name}"
        if name not in copies:
            problems.append(f"{copy} is missing: copy {source} to {copy}")
        elif name not in packaged:
            problems.append(f"{copy} has no packaged original: delete it, "
                            f"or copy it to {source}")
        elif packaged[name] != copies[name]:
            problems.append(f"{copy} differs: copy {source} to {copy}")
    if problems:
        pytest.fail("\n".join(problems), pytrace=False)
