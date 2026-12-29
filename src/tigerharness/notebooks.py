"""A persona's notebook, whichever vendor's tool works their tasks (ADR 0019).

Where the notes are, and what a session is told of them, is the adapter's
answer ``notebook`` or the shim's (``shims/notebook.py``). The core does two
things with it: :func:`told` gives an unattended session's prompt its words,
and :func:`arrived` sees to the notes when the roster moved a persona to
another vendor.

**A move.** The claim is the first thing a session does for a task, on every
vendor, in a drive, a worker or a chat, and it knows both the persona and the
session's tool. So it compares that tool with the one of the last claim
(:data:`FILE` in the journal). When they differ, the notes there get a copy
beside them with the date in its name, unless git has them as they are, and
the session is told, that one time, that an earlier tool wrote them. Nobody
converts them: the session may. A session that changes notes without a claim
(a person's own chat) is not seen.

A persona of the default vendor's that no other vendor ever had is not written
down, so a team on that vendor alone gets no file and sees no change. Nothing
written down and another vendor now: an earlier tool *may* have written what
is there.

**What is trusted.** Sessions write the notes, the journal and the agent
files. So a name has to be a name before a path or a sentence is made of it
(``layout.notebook``); a message names a path and never what is in a file; and
the copy goes through no link: every folder is opened from the team's root,
one name at a time, a link in the notebook is copied as a link, and what is
neither file, folder nor link is left out.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import stat
import subprocess
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING

from . import layout, shims, usage_guard, vendors
from ._logging import ALSO_PRINTED
from .journal.lock import notebook_lock
from .journal.paths import JournalPaths

if TYPE_CHECKING:
    from .vendors.answers import Adapter, Notebook

log = logging.getLogger("tigerharness.notebooks")

#: By persona, the vendor whose session claimed a task of theirs last.
FILE = ".notebooks.json"
#: The most that is copied. A session can write any file there, one as long as
#: the disk too; past this there is no copy, and the session is told so.
MOST_BYTES = 64 * 1024 * 1024
MOST_ENTRIES = 5000
#: How long git may take to say whether it has the notes.
GIT_WAIT_S = 20.0

_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_NEW = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC


def of(team_dir: Path, adapter: Adapter, persona: str) -> Notebook:
    """*persona*'s notebook on *adapter*'s vendor; ``ValueError`` for a name
    that cannot have one, and for an answer outside the team's folder, which
    git would not keep with the team."""
    layout.notebook(team_dir, persona)  # whatever the adapter looks at
    found: Notebook = shims.answer(adapter, "notebook")(team_dir, persona)
    if ".." in found.folder.relative_to(team_dir).parts:
        raise ValueError(f"{found.folder} is not in the team's folder")
    return found


def told(team_dir: Path, adapter: Adapter, persona: str) -> str:
    """What the prompt of an unattended session on *adapter*'s vendor says of
    *persona*'s notebook, "" for nothing. Never raises: a job starts without
    the words."""
    try:
        return of(team_dir, adapter, persona).told
    except Exception as exc:
        log.warning("notebooks: a session on %s is not told of its notebook: "
                    "%r", adapter.name, exc)
        return ""


# ------------------------------------------------------------------ a move


def _read(paths: JournalPaths) -> dict[str, object]:
    try:
        return usage_guard._json_object(usage_guard._read_small(
            paths.root / FILE, usage_guard.STATE_FILE_MAX))
    except FileNotFoundError:
        return {}
    except (usage_guard.LineError, ValueError) as exc:
        log.warning("notebooks: %s cannot be used, so it counts as empty: %s",
                    paths.root / FILE, type(exc).__name__)
        return {}


def _write(paths: JournalPaths, record: dict[str, object]) -> None:
    folder = usage_guard._journal_folder(paths)
    try:
        usage_guard._replace_in(folder, FILE, json.dumps(record) + "\n")
    finally:
        os.close(folder)


def _moved(record: dict[str, object], persona: str, tool: Adapter) -> bool:
    """Whether the last claim for *persona* was another vendor's, or may have
    been (module docstring)."""
    return record.get(persona, vendors.DEFAULT_VENDOR) != tool.name


#: What a session is told when nobody can say that the notes are safe.
LEAVE = ("if an earlier tool left notes in your notebook, no safe copy of them "
         "could be made yet: use them and add your own, but change and delete "
         "none of them.")


def arrived(paths: JournalPaths, persona: str | None,
            session: Callable[[], Adapter | None], now: float) -> str:
    """What the session that holds a task of *persona* is told when an
    earlier tool wrote their notes, once; "" for nothing. Asked at each
    claim, one that the session held already too: the one before may have been
    killed in here. *session* says whose tool it runs on (None: a person's own
    claim, which changes nothing). Never raises: the claim stands. While the
    notes cannot be kept safe, or that cannot be written down, each claim says
    :data:`LEAVE` and the next one tries again."""
    try:
        team_dir = paths.root.parent
        tool = vendors.of_persona(team_dir, persona)
        if (persona is None or isinstance(tool, vendors.NoTool)
                or not _moved(_read(paths), persona, tool)):
            return ""
        here = of(team_dir, tool, persona).folder
        claimed = session()
        if claimed is None or claimed.name != tool.name:
            return ""
    except Exception as exc:
        log.warning("notebooks: whether an earlier tool wrote the notes "
                    "cannot be told: %r", exc)
        return ""
    try:
        with notebook_lock(paths):
            record = _read(paths)
            if not _moved(record, persona, tool):
                return ""  # another claim was told meanwhile
            # As it is: where it cannot be written, each claim would make
            # another copy.
            _write(paths, record)
            before = record.get(persona)
            said = _look_after(
                team_dir, persona,
                before if isinstance(before, str)
                and before in vendors.VENDORS else "", here, now)
            _write(paths, {**record, persona: tool.name})
        return said
    except Exception as exc:
        log.warning("notebooks: no safe copy of the notes an earlier tool may "
                    "have left: %r", exc, extra=ALSO_PRINTED)
        return LEAVE


def _look_after(team_dir: Path, persona: str, before: str, here: Path,
                now: float) -> str:
    """Keep the notes that the vendor *before* ("" when nobody wrote down
    which) left for *persona*, whose notebook is *here* now, and return what
    the session is told. Raises when they cannot be kept."""
    folder = of(team_dir, vendors.adapter(before), persona).folder
    if _empty(team_dir, folder):
        return ""
    where = folder.relative_to(team_dir).as_posix()
    copy = ("" if _in_git(team_dir, where) else
            _copy_beside(team_dir, folder, now))
    kept = f"as they were: `{copy}/`" if copy else "git has them as they were"
    return (f"an earlier tool {'wrote' if before else 'may have written'} the "
            f"notes in `{where}/`. Use them, and rework them as you like "
            f"({kept})." + (
                "" if folder == here else
                f" Your notebook is `{here.relative_to(team_dir).as_posix()}/` "
                f"now: carry over what is worth keeping."))


def _in_git(team_dir: Path, where: str) -> bool:
    """Whether git has every file of the folder *where* as it is now: none
    changed, new or ignored, and none that git was told not to look at. No
    when git cannot say: no repository, or a folder it cannot read."""
    flags = _git(team_dir, "ls-files", "-v", "--", where)
    return (flags is not None
            and all(line.startswith(b"H ") for line in flags.splitlines())
            and _git(team_dir, "status", "--porcelain", "--ignored",
                     "--untracked-files=all", "--", where) == b"")


def _git(team_dir: Path, *words: str) -> bytes | None:
    """What git prints; None when it failed or complained."""
    try:
        done = subprocess.run(
            ["git", "--no-optional-locks", "-c", "core.fsmonitor=false",
             "-C", str(team_dir), *words],
            env={k: v for k, v in os.environ.items()
                 if not k.startswith("GIT_")},  # another repository's, say
            stdin=subprocess.DEVNULL, capture_output=True,
            timeout=GIT_WAIT_S, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        log.info("notebooks: git could not run: %s", exc)
        return None
    return None if done.returncode or done.stderr.strip() else done.stdout


# ---------------------------------------------------------------- the copy


class _TooMuch(Exception):
    """More than :data:`MOST_BYTES` or :data:`MOST_ENTRIES`."""


@contextlib.contextmanager
def _opened(team_dir: Path, folder: Path) -> Iterator[int]:
    """The *folder* of *team_dir*, open, reached through no link."""
    fd = os.open(team_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for name in folder.relative_to(team_dir).parts:
            below = os.open(name, _DIR, dir_fd=fd)
            os.close(fd)
            fd = below
        yield fd
    finally:
        os.close(fd)


def _empty(team_dir: Path, folder: Path) -> bool:
    try:
        with _opened(team_dir, folder) as notes:
            return not os.listdir(notes)
    except FileNotFoundError:
        return True


def _copy_beside(team_dir: Path, folder: Path, now: float) -> str:
    """Copy *folder* to one beside it with the date of *now* in its name, and
    return its path in the team. The dot in that name is in no persona's."""
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    # Under another name until it is whole. (Its own: the lock is held, so one
    # that is there is what a killed claim left.)
    half = f".{folder.name}.copying"
    with (_opened(team_dir, folder) as notes,
          _opened(team_dir, folder.parent) as beside):
        shutil.rmtree(half, ignore_errors=True, dir_fd=beside)
        try:
            os.mkdir(half, _mode(os.fstat(notes).st_mode), dir_fd=beside)
            new = os.open(half, _DIR, dir_fd=beside)
            try:
                _copy(notes, new, [MOST_ENTRIES, MOST_BYTES])
            finally:
                os.close(new)
            name, n = f"{folder.name}.{day}", 1
            while _there(beside, name):  # it moved twice today
                n += 1
                name = f"{folder.name}.{day}.{n}"
            os.rename(half, name, src_dir_fd=beside, dst_dir_fd=beside)
        except BaseException:
            shutil.rmtree(half, ignore_errors=True, dir_fd=beside)
            raise
    log.info("notebooks: copied %s to %s", folder, name)
    return (folder.parent / name).relative_to(team_dir).as_posix()


def _there(folder: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _mode(mode: int) -> int:
    """A copied folder's: no wider than it was, and ours to fill."""
    return stat.S_IMODE(mode) & 0o777 | 0o700


def _copy(here: int, there: int, room: list[int]) -> None:
    """Copy what the open folder *here* holds into the open folder *there*;
    *room* is what may still be copied: entries, and bytes."""
    for name in os.listdir(here):
        room[0] -= 1
        if room[0] < 0:
            raise _TooMuch
        mode = os.stat(name, dir_fd=here, follow_symlinks=False).st_mode
        if stat.S_ISLNK(mode):
            os.symlink(os.readlink(name, dir_fd=here), name, dir_fd=there)
        elif stat.S_ISDIR(mode):
            os.mkdir(name, _mode(mode), dir_fd=there)
            below = os.open(name, _DIR, dir_fd=here)
            try:
                new = os.open(name, _DIR, dir_fd=there)
                try:
                    _copy(below, new, room)
                finally:
                    os.close(new)
            finally:
                os.close(below)
        elif stat.S_ISREG(mode):
            with (open(os.open(name, _FILE, dir_fd=here), "rb") as old,
                  open(os.open(name, _NEW, stat.S_IMODE(mode) & 0o777,
                               dir_fd=there), "wb") as copy):
                while chunk := old.read(min(1 << 20, room[1] + 1)):
                    room[1] -= len(chunk)
                    if room[1] < 0:
                        raise _TooMuch
                    copy.write(chunk)
        else:
            log.info("notebooks: %r is no file, folder or link: not copied",
                     name)
