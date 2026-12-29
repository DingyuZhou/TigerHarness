"""The model of one teammate: the ``model:`` line of their agent file.

A drive on a task of theirs asks it (:mod:`tigerharness.drive_timer`). A worker's
agent check reads the line for itself, since it runs without this package; a
test holds the two equal. A session can write the file, so it is read by hand,
in a bounded way (:func:`line`): no parser is to choke on it.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING

from . import layout, shims, vendors

if TYPE_CHECKING:
    from .vendors.answers import Adapter

log = logging.getLogger("tigerharness.persona_model")

FILE_MAX = 262_144
#: What a model's name looks like; the first letter keeps out an option.
SHAPE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/\[\]-]*$")
#: The longest one; a longer one, or an address, is no name to show anybody.
NAME_MAX = 100


def line(team_dir: Path, persona: str | None, key: str) -> str:
    """What *persona*'s agent file says after ``<key>:`` in its front matter;
    "" for no such line, or no such file."""
    from . import usage_guard

    if not persona or "/" in persona:
        return ""
    try:
        text = usage_guard._read_small(
            layout.agent_file(team_dir, persona), FILE_MAX,
            follow=True).decode("utf-8", "replace")
    except (OSError, usage_guard.LineError, ValueError) as exc:
        log.info("the %s of a persona cannot be read: %s", key, exc)
        return ""
    front, closed = text.removeprefix("---\n").partition("\n---")[:2]
    if not text.startswith("---\n") or not closed:
        return ""
    said = next((each.partition(":")[2] for each in front.splitlines()
                 if each.startswith(f"{key}:")), "")
    return said.partition(" #")[0].strip().strip("'\"")


def named(team_dir: Path, persona: str | None) -> str:
    """The model that *persona*'s agent file names, whoever's it is; "" for
    ``inherit``, no line, or no such file."""
    said = line(team_dir, persona, "model")
    return ("" if vendors._is_unset(said) or not SHAPE.match(said)
            or len(said) > NAME_MAX or "://" in said else said)


def of(team_dir: Path, adapter: Adapter, persona: str | None) -> str:
    """:func:`named` when it is one of *adapter*'s models; else "", the
    tool's default."""
    takes = shims.answer(adapter, "command").takes
    if takes is None:
        return ""
    said = named(team_dir, persona)
    return said if said and takes(said) else ""
