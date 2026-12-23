"""Every version of a file a refresh updates that went live, by sha256.

``init --refresh`` replaces a team's copy of a skill, a hook or
``OPERATING.md`` only when the copy's sha256 is registered here (the team
never edited it), and ``guard check`` takes a team's guard as a shipped one
only when its hash is registered here. A copy whose hash is not here is
hand-edited: it is left alone, and never updated again.

**The layout.** ``_shipped/<area>/<sha256>``: one small file per version,
named by its hash (line 1 repeats it; any further lines are ``# ``
comments). The areas are the files a team holds (:data:`HARD_LIMITS`,
:data:`BOARD_WATCH`, :data:`STOP_CHECK`, :data:`OPERATING_MD`, and
``skills/<name>`` for each skill, :func:`skill`).

**Who writes it: the landing, not the branch.** The team's landing
(``develop.py land`` and ``sync``) adds the hash of every version it puts
live on ``develop``, before its suite runs, and refuses any other change
here. A branch that changes a shipped file therefore registers nothing:
two branches that change the same file never conflict over hashes, and
the second needs no hash of the first. On ``develop`` every shipped file's
current version is registered, so every version a team was ever given is.
``tests/test_skill_hash_guard.py`` checks that, and tells a change that
went past the landing (a pull request into ``main``) which file to add.

A file per version, never edited, never removed: two merges that add the
same version add the same bytes, which git merges cleanly; there is no
shared line to conflict on.
"""
from __future__ import annotations

import os
from pathlib import Path

#: The registry's folder, in the package.
ROOT = Path(__file__).resolve().parent / "_shipped"

#: The areas of the hooks and of the journal's ``OPERATING.md``.
HARD_LIMITS = "hard-limits"
BOARD_WATCH = "board-watch"
STOP_CHECK = "stop-check"
OPERATING_MD = "operating-md"

#: More entries than an area could hold: a folder this big is not ours.
MAX_ENTRIES = 10_000

_HEX = frozenset("0123456789abcdef")


class RegistryMissing(RuntimeError):
    """The package has no ``_shipped`` folder: a broken install."""


def skill(name: str) -> str:
    """The area of the bundled skill *name* (its folder's name)."""
    return f"skills/{name}"


def is_hash(name: str) -> bool:
    """A sha256 as the registry names it: 64 lowercase hex digits."""
    return len(name) == 64 and set(name) <= _HEX


def known(area: str, root: Path | None = None) -> frozenset[str]:
    """The hashes registered for *area*: the names in its folder that are
    64 lowercase hex digits and not folders (only the name counts, never
    what the file holds; anything else there is not a hash, and ignored).

    An area with no folder has none: a file that has not shipped yet. A
    registry with no root folder at all is a broken install and raises
    :class:`RegistryMissing`: read as empty, it would make every team's
    unedited copies look edited, and they would stop updating without a
    word. Each folder is opened without following a link (a link there is
    not ours, and raises ``OSError``), and any other listing error raises
    too: a folder read wrongly as empty forgets every version in it."""
    parts = area.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"not an area: {area!r}")
    base = ROOT if root is None else root
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        fd = os.open(base, flags)
    except FileNotFoundError:
        raise RegistryMissing(
            f"{base} is missing: tigerharness is not installed whole, so it "
            f"cannot tell a shipped copy from an edited one. Reinstall it."
        ) from None
    try:
        for part in parts:
            try:
                inner = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                return frozenset()
            os.close(fd)
            fd = inner
        found = set()
        with os.scandir(fd) as entries:
            for count, entry in enumerate(entries):
                if count >= MAX_ENTRIES:
                    raise OSError(f"{base}/{area} holds more than "
                                  f"{MAX_ENTRIES} entries")
                if is_hash(entry.name) and not entry.is_dir(
                        follow_symlinks=False):
                    found.add(entry.name)
        return frozenset(found)
    finally:
        os.close(fd)
