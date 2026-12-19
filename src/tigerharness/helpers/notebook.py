"""A helper's notebook (ADR 0017, part 1).

The notebook is a folder of TigerHarness's, named after the project
(:func:`default_folder`), that Claude Code uses as the clone's auto
memory: ``helper setup`` writes it into the trust file and, as
``autoMemoryDirectory``, into the clone's ``.claude/settings.local.json``,
which wins over a checked-in ``.claude/settings.json``. ``helper wait``
refuses while that line is missing or names another folder
(:func:`setting_problem`): without it Claude Code would quietly keep the
notes in its own place, named after the clone's path.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable

from .github import SetupError

log = logging.getLogger(__name__)

#: The clone's own settings, which git does not track.
SETTINGS = Path(".claude") / "settings.local.json"
#: The setting that moves Claude Code's auto memory.
SETTING = "autoMemoryDirectory"
GIT_S = 300


def data_home() -> Path:
    """Where this user's programs keep data they keep: ``~/.local/share``."""
    return Path.home() / ".local" / "share"


def default_folder(repo: str) -> Path:
    """The notebook of project *repo* (``owner/name``): in lower case, as
    GitHub names ignore case, and one folder per owner, so that ``a-b/c``
    and ``a/b-c`` never meet."""
    owner, name = repo.lower().split("/", 1)
    return data_home() / "tigerharness" / "notebooks" / owner / name


def clone_root(run: Callable[..., subprocess.CompletedProcess]
               = subprocess.run) -> Path:
    """The top folder of the clone this command runs in."""
    try:
        done = run(["git", "rev-parse", "--show-toplevel"],
                   capture_output=True, text=True, encoding="utf-8",
                   errors="replace", timeout=GIT_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SetupError(f"`git rev-parse` did not finish "
                         f"({type(exc).__name__})") from None
    if done.returncode != 0 or not done.stdout.strip():
        raise SetupError("this folder is in no git clone: run it in the "
                         "project's clone")
    return Path(done.stdout.strip())


def _within(inner: Path, outer: Path) -> bool:
    return inner == outer or outer in inner.parents


def chosen_folder(raw: str, clone: Path, config_dir: Path) -> Path:
    """*raw* as the notebook: a full path, or one that starts with ``~/``,
    its links resolved. :class:`SetupError` for one inside, or holding,
    the clone (git treats an ignored file as disposable) or the trust
    file's folder (the notes stay apart from who may give orders)."""
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise SetupError(f"the notebook {raw}: give a full path, or one "
                         f"that starts with ~/. Nothing was written.")
    real = path.resolve()
    for other, what in ((clone.resolve(), "the clone"),
                        (config_dir.resolve(), "the trust file's folder")):
        if _within(real, other) or _within(other, real):
            raise SetupError(f"the notebook {real} is inside, or holds, "
                             f"{what}, {other}: choose another with "
                             f"--notebook. Nothing was written.")
    return real


def claude_place(claude: Path, clone: Path) -> Path:
    """Claude Code's own place for the auto memory of *clone*, named after
    its path."""
    return claude / "projects" / re.sub(r"[^A-Za-z0-9]", "-",
                                        str(clone)) / "memory"


def copy_notes(old: Path, new: Path) -> tuple[list[str], list[str]]:
    """Copy the note files in *old* into *new*: (copied, kept), the names
    of those copied, and of those left out because *new* has one of that
    name already. A link or a folder is left out; a missing *old* holds
    none."""
    try:
        entries = sorted(old.iterdir())
    except FileNotFoundError:
        return [], []
    except OSError as exc:
        raise SetupError(f"{old} cannot be read ({type(exc).__name__})") \
            from None
    copied, kept = [], []
    for entry in entries:
        if entry.is_symlink() or not entry.is_file():
            continue
        target = new / entry.name
        if os.path.lexists(target):
            kept.append(entry.name)
            continue
        shutil.copy2(entry, target)
        copied.append(entry.name)
    return copied, kept


def settings_path(clone: Path) -> Path:
    return clone / SETTINGS


def read_settings(path: Path) -> dict[str, Any]:
    """The clone's local settings; none when the file is missing."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as exc:
        raise SetupError(f"{path} cannot be read ({type(exc).__name__}): "
                         f"fix it, or move it aside") from None
    if not isinstance(data, dict):
        raise SetupError(f"{path} is not a JSON object: fix it, or move it "
                         f"aside")
    return data


def write_setting(path: Path, folder: Path) -> Any:
    """Name *folder* as Claude Code's memory in the local settings at
    *path*, keeping all else there: aside first, then put in place, with
    the old file's mode. Returns the value it had."""
    data = read_settings(path)
    old = data.get(SETTING)
    data[SETTING] = str(folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}")
    try:
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        if path.exists():
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return old


def setting_problem(notebook: str, clone: Path) -> str:
    """"" when the trust file names a notebook and the clone's local
    settings name that same folder; else what is wrong, in a sentence."""
    if not notebook:
        return "the trust file names no notebook"
    path = settings_path(clone)
    try:
        raw = read_settings(path).get(SETTING)
    except SetupError as exc:
        return str(exc)
    if not isinstance(raw, str) or not raw.strip():
        return f"{path} does not name the notebook as {SETTING}"
    if Path(raw).expanduser().resolve() != Path(notebook).resolve():
        return (f"{path} names {raw} as Claude Code's memory, not the "
                f"notebook {notebook}")
    return ""


def setup_hint(problem: str) -> str:
    """What ``wait`` and ``notebook before`` print when the notebook is
    not set up in this clone."""
    return (f"The notebook is not set up in this clone: {problem}. Without "
            f"it, Claude Code keeps this clone's notes elsewhere. Run "
            f"`tigerharness helper setup` again here, with the same --repo, "
            f"--name and --trust: it keeps the trust file's notebook "
            f"(ADR 0017). Nothing else was done.")
