"""The same computer for every test run, whoever's it is.

A test that leans on something only one computer has passes there and fails
on GitHub, after the change is live: a program on ``PATH`` (a real
``codex``), a file in the home folder, a variable of the shell, the order a
disk lists a folder in (ext4 orders the names by a seed of its own). So
``tests/conftest.py`` gives every run, GitHub's too, the same:

* :func:`plain_start`: a ``PATH`` with the programs in :data:`PROGRAMS` and
  the Python that runs the tests, an empty home folder, the variables in
  :data:`KEPT_ENV` only, and UTC;
* :func:`list_backwards`: every folder is listed in reverse order of name.

What stays different: the Python version, the system (Ubuntu's own paths
and versions), the speed, and the login's passwd entry. A process a test
starts has the same ``PATH``, home and variables, but lists folders as the
disk does.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

#: The programs a test finds on ``PATH``: what the suite uses and the
#: usual tools of a shell script, all of them on GitHub's Ubuntu runners.
#: A test that needs another one ("command not found",
#: ``FileNotFoundError``) adds it here, if those runners have it
#: (https://github.com/actions/runner-images); one that needs ``claude`` or
#: ``codex`` brings a stand-in. A real Chrome and a screen for it, and ``ssh``
#: with its server, are for ``test-bridge/tests/`` alone, which skip a few tests
#: where they are not.
PROGRAMS = (
    "Xvfb", "awk", "basename", "bash", "cat", "chmod", "chromium", "cmp", "cp",
    "cut", "date", "diff", "dirname", "env", "false", "find", "git",
    "google-chrome", "grep", "head", "id",
    "ln", "ls", "mkdir", "mktemp", "mv", "ps", "readlink", "realpath", "rm",
    "rmdir", "sed", "seq", "sh", "sleep", "sort", "ssh", "ssh-keygen", "sshd",
    "stat", "systemd-analyze",
    "tail", "tee", "timeout", "touch", "tr", "true", "uname", "uniq", "uv",
    "wc", "xargs",
)

#: The variables a run keeps from the shell that starts it, by the start of
#: their names: what pytest, coverage, uv and Python itself read, and what
#: tells the suite that it runs for a landing, or for which pull request's
#: branch (``tests/test_examples.py``). Not ``CI``, which GitHub sets:
#: with it pytest writes its report in another form (longer lines), and a
#: test that reads one passes here and fails there.
KEPT_ENV = (
    "COV_", "COVERAGE_", "GITHUB_HEAD_REF", "LOGNAME", "NIX_LD", "PYTEST_", "PYTHON",
    "TIGERHARNESS_LANDING", "TMPDIR", "USER", "UV_",
)


def plain_start() -> Path:
    """Give this process, and all it starts, the same surroundings on every
    computer. Returns the folder that holds them, the caller's to delete."""
    top = Path(tempfile.mkdtemp(prefix="tigerharness-tests-"))
    programs = top / "bin"
    programs.mkdir()
    for name in PROGRAMS:
        if found := shutil.which(name):
            (programs / name).symlink_to(os.path.abspath(found))
    home = top / "home"
    home.mkdir()
    uv_folders = _uv_folders()
    for name in [n for n in os.environ if not n.startswith(KEPT_ENV)]:
        del os.environ[name]
    os.environ.update(
        uv_folders,
        # The Python that runs the tests first, as `uv run` has it.
        PATH=os.pathsep.join([os.path.dirname(sys.executable),
                              str(programs)]),
        HOME=str(home), LANG="C.UTF-8", TZ="UTC")
    time.tzset()
    return top


def _uv_folders() -> dict[str, str]:
    """Where uv keeps its downloads and its Pythons: found from the real
    home, so that a test that runs uv need not download them again."""
    home = os.path.expanduser("~")
    cache = os.environ.get("XDG_CACHE_HOME") or f"{home}/.cache"
    data = os.environ.get("XDG_DATA_HOME") or f"{home}/.local/share"
    return {
        "UV_CACHE_DIR": os.environ.get("UV_CACHE_DIR") or f"{cache}/uv",
        "UV_PYTHON_INSTALL_DIR": os.environ.get("UV_PYTHON_INSTALL_DIR")
        or f"{data}/uv/python"}


def list_backwards() -> None:
    """Make ``os.listdir`` and ``os.scandir`` give every folder's names in
    reverse order, in this process. Code that wants just that order and
    forgets to sort passes: its test has to look at the sort itself."""
    listdir, scandir = os.listdir, os.scandir

    def listed(*args, **kwargs):
        return sorted(listdir(*args, **kwargs), reverse=True)

    class Scanned:
        """``os.scandir``'s answer: an iterator that can be closed."""

        def __init__(self, *args, **kwargs) -> None:
            with scandir(*args, **kwargs) as entries:
                self._left = iter(sorted(
                    entries, key=lambda entry: entry.name, reverse=True))

        def __iter__(self) -> "Scanned":
            return self

        def __next__(self) -> os.DirEntry:
            return next(self._left)

        def __enter__(self) -> "Scanned":
            return self

        def __exit__(self, *exc: object) -> None:
            self.close()

        def close(self) -> None:
            self._left = iter(())

    os.listdir, os.scandir = listed, Scanned
    os.supports_fd |= {listed, Scanned}
