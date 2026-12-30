"""Install a helper's program at one commit, with nothing else new.

``uv tool install`` alone takes the newest release of each library, and of
the tool that builds the package, at the moment it runs: code nobody here
has seen, run outside the sandbox. So the commit's own :data:`PINS` says
which version of each, and the hashes of its files.

``uv tool install --constraints`` reads the versions there and passes over
the hashes without a word (uv 0.13.10; a wrong one installs). What does
check them is ``uv pip install --require-hashes``, and ``uv`` for build
tools. So both run first, into a folder thrown away and with a cache of
their own, empty before; then ``uv tool install --offline`` has that cache
alone to take from (:func:`install`).
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable

from . import github, project, usage
from .tool import HELPER

log = logging.getLogger(__name__)

#: Where a commit names the libraries and the build tool, from its top.
PINS = "src/tigerharness/helpers/pins.txt"
#: Of the environment, what a step of an update gets, where it is set: who
#: runs it, the language, the tool's folder, and the way to the network.
#: Nothing else: a variable can send ``uv`` or git to another place.
KEEP = ("USER", "LOGNAME", "LANG", "LC_ALL", "TERM", "TMPDIR",
        HELPER.folder_env, "GH_CONFIG_DIR", "DBUS_SESSION_BUS_ADDRESS",
        "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy",
        "NO_PROXY", "no_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR")

#: The first ``uv`` that checks a build tool's hash when asked to
#: (``uv pip install --require-build-hashes``).
UV_MIN = (0, 13, 0)
#: The step that replaces the program: before it, nothing is changed.
INSTALL = "the install"

#: Runs one command, in a folder, with more variables: what it is, for a
#: message, first. It raises when the command fails.
Step = Callable[[str, "list[str]", Path, "dict[str, str]"], object]


def small_env(env: dict[str, str]) -> dict[str, str]:
    """The environment of an update's steps: :data:`KEEP` of *env*, this
    login's own home folder, the whole paths of ``PATH``, and uv's own
    place, for a terminal that does not look there."""
    home = github.real_home()
    paths = [p for p in (env.get("PATH") or os.defpath).split(os.pathsep)
             if os.path.isabs(p)]
    return {**{name: env[name] for name in KEEP if name in env},
            "HOME": str(home),
            "PATH": os.pathsep.join([*paths, str(home / ".local" / "bin")]),
            # git asks nobody: a sign-in it wants is a failure.
            "GIT_TERMINAL_PROMPT": "0"}


def uv_problem(env: dict[str, str],
               run: Callable[..., subprocess.CompletedProcess]
               = subprocess.run) -> str:
    """Why the ``uv`` that a step with the environment *env* finds cannot
    install the program; "" when it can, or does not say its version: the
    step itself then tells."""
    if shutil.which("uv", path=env["PATH"]) is None:
        return "`uv`, which installs a program, is not found"
    try:
        said = run(["uv", "--version"], env=env, cwd="/", timeout=60,
                   capture_output=True).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"`uv --version` did not run ({type(exc).__name__})"
    found = re.match(r"uv (\d{1,6})\.(\d{1,6})\.(\d{1,6})", said)
    if found is None:
        log.info("helper: `uv --version` names no version it can read")
        return ""
    if tuple(map(int, found.groups())) >= UV_MIN:
        return ""
    return (f"`uv` here is {'.'.join(found.groups())}, and an update needs "
            f"{'.'.join(map(str, UV_MIN))} or newer: update uv (`uv self "
            f"update`, or as you installed it)")


def install(commit: str, step: Step) -> None:
    """Install the program at *commit* of the project, for the Python this
    one runs on, each command through *step*. The folder it works in is
    where a session reads and never writes."""
    url = f"git+{project.PROJECT_URL}@{commit}"
    python = ["--python", "{}.{}".format(*sys.version_info)]
    parent = usage.reading_folder(github.real_home())
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent, prefix=".install-") as name:
        folder = Path(name)
        source, pins = folder / "source", folder / "source" / PINS
        cache = {"UV_CACHE_DIR": str(folder / "cache")}
        checked = [*python, "--target", str(folder / "checked")]
        for what, argv in (
                ("git", ["git", "init", "-q", str(source)]),
                ("fetching the commit", [
                    "git", "-C", str(source), "fetch", "-q", "--depth", "1",
                    "--no-tags", project.PROJECT_URL, commit]),
                (f"reading its {PINS}", [
                    "git", "-C", str(source), "checkout", "-q", commit, "--",
                    PINS]),
                ("checking the libraries", [
                    "uv", "pip", "install", "--no-config",
                    "--require-hashes", "--only-binary", ":all:", *checked,
                    "-r", str(pins)]),
                ("building the program", [
                    "uv", "pip", "install", "--no-config", "--no-deps",
                    *checked, "--build-constraints", str(pins),
                    "--require-build-hashes", f"tigerharness @ {url}"]),
                (INSTALL, [
                    "uv", "tool", "install", "--no-config", "--offline",
                    "--force", *python, "--constraints", str(pins),
                    "--build-constraints", str(pins),
                    f"tigerharness[all] @ {url}"])):
            step(what, argv, Path("/"), cache)
