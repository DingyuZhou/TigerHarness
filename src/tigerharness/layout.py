"""The team folder's layout: where its persona files, notebooks and skills
are (ADR 0019, section 5).

They are the team's, whatever vendor it runs on, and stay where they are.
The core takes the paths from here. (Text for people, and the scripts a
hook runs by their path, which import nothing of tigerharness, spell them
out.) What only one vendor's tool reads, such as its settings files, is not
layout but that vendor's adapter's.
"""
from __future__ import annotations

import re
from pathlib import Path

#: What may name a persona's agent file and notebook folder: one word of
#: letters, digits, ``-`` and ``_``. Claude Code accepts no other agent.
PERSONA_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")

#: Relative to the team root.
AGENTS = ".claude/agents"
NOTEBOOKS = ".claude/agent-memory"
#: Notebooks that are never committed (an agent file's ``memory: local``).
LOCAL_NOTEBOOKS = ".claude/agent-memory-local"
SKILLS = ".claude/skills"


def agents(team_dir: Path) -> Path:
    """The folder of the persona files, ``<Name>.md``."""
    return team_dir / AGENTS


def agent_file(team_dir: Path, persona: str) -> Path:
    return agents(team_dir) / f"{persona}.md"


def notebooks(team_dir: Path) -> Path:
    """The folder with one notebook, a folder, per persona."""
    return team_dir / NOTEBOOKS


def notebook(team_dir: Path, persona: str) -> Path:
    """*persona*'s notebook, there or not. The name may come from a file a
    session wrote, so ``ValueError`` for one that is no
    :data:`PERSONA_NAME`: it could lead out of the folder."""
    if not PERSONA_NAME.fullmatch(persona):
        raise ValueError(f"{persona!r} cannot name a persona's notebook")
    return notebooks(team_dir) / persona


def local_notebooks(team_dir: Path) -> Path:
    return team_dir / LOCAL_NOTEBOOKS


def skills(team_dir: Path) -> Path:
    """The folder with one folder, holding a ``SKILL.md``, per skill."""
    return team_dir / SKILLS
