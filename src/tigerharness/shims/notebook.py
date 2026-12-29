"""The shim for ``notebook``: ordinary files in the team's folder.

For a vendor whose tool loads no notes from there by itself. A persona's
notebook is then the folder every team has for it (:func:`layout.notebook`),
the same one on every vendor, and an unattended session is told of it in its
prompt. What a note looks like is the session's own choice.
"""
from __future__ import annotations

from pathlib import Path

from tigerharness import layout
from tigerharness.vendors.answers import Notebook


def notebook(team: Path, persona: str) -> Notebook:
    folder = layout.notebook(team, persona)  # refuses an odd name
    return Notebook(folder, (
        f"{persona}'s notebook is the folder `{layout.NOTEBOOKS}/{persona}/`: "
        f"read what is there before you start the work. Before you stop, "
        f"write down there whatever will help next time, in whatever form "
        f"suits you."))
