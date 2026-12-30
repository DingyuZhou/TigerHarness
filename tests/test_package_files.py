"""CI guard: the package ships its code and nothing it does not need.

The wheel is the whole ``src/tigerharness`` folder, so any file left there
reaches every user: 0.6.2 shipped nearly 1,300 lines of old design notes that way.
"""
from __future__ import annotations

from pathlib import Path

_PACKAGE = Path(__file__).resolve().parents[1] / "src" / "tigerharness"

#: What ships besides the ``.py`` files.
EXPECTED = {
    "py.typed",
    "agent_sdk/README.md",
    "helpers/pins.txt",
    "_bundled_skills/drive-journal/SKILL.md",
    "_bundled_skills/journal-new/SKILL.md",
    "_bundled_skills/report-bug/SKILL.md",
    "_bundled_skills/slack-notify/SKILL.md",
    "_bundled_skills/tigerharness-basics/SKILL.md",
    "_bundled_skills/worker/SKILL.md",
}


def test_the_package_holds_no_stray_files():
    # _shipped/ is the registry of shipped versions; tests/
    # test_skill_hash_guard.py holds each file there to its shape.
    shipped = {
        str(p.relative_to(_PACKAGE)) for p in _PACKAGE.rglob("*")
        if p.is_file() and p.suffix != ".py" and "__pycache__" not in p.parts
        and p.relative_to(_PACKAGE).parts[0] != "_shipped"
    }
    assert shipped == EXPECTED
