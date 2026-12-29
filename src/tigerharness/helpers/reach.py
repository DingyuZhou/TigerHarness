"""What of this computer a helper's commands reach, whatever vendor's tool
the session runs in (ADR 0015, rule 9): the adapter's sandbox
(``vendors/<name>/``) opens these places and hosts, and no others."""
# no logger: setup prints what it does.
from __future__ import annotations

import os
import pwd
from pathlib import Path
from typing import Any, Callable

#: The hosts a helper's commands reach: GitHub for git and gh, PyPI and
#: GitHub's file hosts for uv.
HOSTS = ("github.com", "api.github.com", "*.githubusercontent.com",
         "pypi.org", "files.pythonhosted.org")

#: The lock files a helper's commands write, next to the trust file.
LOCKS = ("helper.lock", "helper-take.lock")
#: The folder of the notes they keep there: one per order taken, and the
#: roll call's.
WORKING = "working"

#: uv's cache, in the clone: one in the home folder would be shared with
#: programs that run outside the sandbox.
UV_CACHE = ".uv-cache"

#: git's own settings files under ``~/.config/git``, and not its
#: ``credentials`` file there.
GIT_FILES = ("config", "ignore", "attributes")

#: The programs a helper's commands run, whose folders it must read.
PROGRAMS = ("git", "gh", "uv")


def homes(mac: bool) -> Path:
    """Where the logins' home folders are: a command may read none of
    them, but the helper's own paths (:func:`block`)."""
    return Path("/Users") if mac else Path("/home")


def program_folders(home: Path, which: Callable[[str], str | None],
                    *pythons: Path, top: Path | None = None) -> list[Path]:
    """The folders under *home*, or under *top* (:func:`homes`: Linuxbrew
    keeps its programs there), that hold git, gh or uv, as the PATH finds
    them and where they really are, and *pythons*: the Python setup runs
    on (the clone's ``.venv`` is made from it: pyenv's, say), and the
    install setup runs from, the program every command and the hook run
    (``uv tool``'s, wherever ``UV_TOOL_DIR`` puts it)."""
    walled = [p for p in (home, top) if p is not None]

    def inside(path: Path) -> bool:
        return any(w in path.parents for w in walled)
    found = list(dict.fromkeys(p for p in pythons if inside(p)))
    for name in PROGRAMS:
        where = which(name)
        if where:
            found += [p for p in dict.fromkeys(
                (Path(where).parent, Path(where).resolve().parent))
                if inside(p) and p not in found]
    return found


def open_homes(own: Path, top: Path, programs: tuple[Path, ...] = (),
               logins: Callable[[], list[Any]] = pwd.getpwall) -> list[Path]:
    """The other logins' home folders in *top* that this login may list
    or pass through: a session misled here could read what they keep,
    as the sandbox is no wall. Each one's login closes it with ``chmod
    700``. Not one that holds a folder of *programs* the helper runs
    (Homebrew's on Linux): closed, it would cut them off."""
    found: list[Path] = []
    for entry in logins():
        home = Path(entry.pw_dir)
        if home.parent != top or home in found or any(
                home == place or home in place.parents for place in programs):
            continue
        try:
            if os.path.samefile(home, own):
                continue
        except OSError:
            continue  # not there
        if os.access(home, os.R_OK) or os.access(home, os.X_OK):
            found.append(home)
    return sorted(found)
