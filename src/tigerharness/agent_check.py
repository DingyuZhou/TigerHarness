"""A drive's check on every agent call: the agent runs here (drive-box A1).

The agent tool's ``isolation: "remote"`` starts an agent in Anthropic's
cloud, outside every hook of this computer, and no setting of Claude
Code 2.1.346 turns that off. So :func:`tigerharness.guard_check.drive_settings`
runs this file before every agent call of a drive, with the isolations it
allows as arguments (``worktree``), and the call is blocked (exit 2) when

- the call asks for any other ``isolation``, or cannot be read; or
- an agent definition the session may load names one (:func:`planted`).
  Claude Code applies a definition's ``isolation`` after this hook has
  run, and the call does not show it (attack round 2, measured).

Definitions load when a session starts, so a drive that plants one cannot
use it itself. The guard check that runs before every drive
(:func:`tigerharness.guard_check.check`) reads them the same way, so a
drive does not start, and the Operator is told, while one is there: no
drive loads it, even if it is gone again by the time it would be used.

The definitions read: ``.claude/agents/**/*.md`` in the project folder,
the session's folder and every folder above them, ``~/.claude/agents``
and ``$CLAUDE_CONFIG_DIR/agents``; symlinks followed. Their front matter
(the whole file when it opens none) is read with string tests only (a
session wrote it; team lessons: no regex engine on such text): a line
holding "isolation" must be exactly ``isolation: <allowed>``, and a line
with a backslash is refused (a YAML escape can spell the key). Anything
the check cannot read in full is refused too: a file that is not a
regular file (a FIFO would hang the check, and a hook that times out lets
the call through), one too big, too many files or folders (a symlinked
folder can loop), a folder that cannot be listed. Plugins' agents are not
read: a drive cannot install a plugin.

What the check says names the folder and a reason from a fixed list,
never the file's name or text: a drive may have written both, and a
session reads a hook's words as the hook's own (team lessons).

Standard library only, run as ``python -I <this file> <allowed>...``; it
works alone, as an old version unpacked by the watchdog does.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import sys
from pathlib import Path
from typing import Iterable, TextIO

log = logging.getLogger("tigerharness.agent_check")

#: The largest definition read; a bigger one is refused.
FILE_MAX = 256 * 1024
#: The most definition files, and folders, read; more are refused.
FILES_MAX = 500
_TAG = "(drive-box A1)"

#: Every reason the check gives: fixed words, nothing a drive wrote.
NAMES_ISOLATION = "names an isolation other than a worktree"
BACKSLASH = "has a backslash in its front matter"
NOT_A_FILE = "is not a regular file"
TOO_BIG = f"is bigger than {FILE_MAX} bytes"
UNREADABLE = "cannot be read"
UNLISTED = "cannot be listed"
TOO_MANY = f"holds more than {FILES_MAX} files or folders"


def front_matter(text: str) -> list[str] | None:
    """The lines between a definition's opening ``---`` line and the next
    line that is exactly ``---``, or None when the first line opens none.
    Lines end at ``\\n`` only. Where Claude Code may end the front matter
    sooner (at ``--- `` or `` ---``), the check reads more, never less."""
    lines = [line.removesuffix("\r")
             for line in text.removeprefix("﻿").split("\n")]
    if lines[0] != "---":
        return None
    for n, line in enumerate(lines[1:], start=1):
        if line == "---":
            return lines[1:n]
    return lines[1:]


def definition_trouble(text: str, allowed: Iterable[str]) -> str | None:
    """Why the definition *text* may start an agent that does not run
    here (one of the fixed reasons), or None."""
    ok = {f"isolation: {value}" for value in allowed}
    head = front_matter(text)
    lines = text.split("\n") if head is None else head
    for line in lines:
        if "isolation" in line.casefold() and line.strip() not in ok:
            return NAMES_ISOLATION
    if any("\\" in line for line in lines):
        return BACKSLASH
    return None


def agent_folders(project: Path, cwd: Path, home: Path,
                  config: Path | None = None) -> list[Path]:
    """Every ``agents`` folder a session in *project*, working in *cwd*,
    may load definitions from, once each."""
    seen: list[Path] = []
    for start in (project, cwd):
        for folder in (start, *start.parents):
            seen.append(folder / ".claude" / "agents")
    seen.append(home / ".claude" / "agents")
    if config is not None:
        seen.append(config / "agents")
    return list(dict.fromkeys(seen))


def _read(path: Path) -> str:
    """The text of the regular file *path* (symlinks followed), read
    without waiting and at most :data:`FILE_MAX` bytes; ValueError with a
    fixed reason otherwise."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY
                     | os.O_CLOEXEC)
    except OSError:
        raise ValueError(UNREADABLE) from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(NOT_A_FILE)
        if info.st_size > FILE_MAX:
            raise ValueError(TOO_BIG)
        chunks, size = [], 0
        while size <= FILE_MAX:
            chunk = os.read(fd, FILE_MAX + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        if size > FILE_MAX:  # a file that grew, or says it is empty
            raise ValueError(TOO_BIG)
        return b"".join(chunks).decode("utf-8")
    except OSError:
        raise ValueError(UNREADABLE) from None
    except UnicodeDecodeError:
        raise ValueError(UNREADABLE) from None
    finally:
        os.close(fd)


def _listed(folder: Path) -> bool:
    """Whether *folder* is there to read: False when it is missing or not
    a folder, ValueError when it cannot be told."""
    try:
        return stat.S_ISDIR(os.stat(folder).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        raise ValueError(UNLISTED) from None


def _stop(error: OSError) -> None:
    raise error


def planted(folders: Iterable[Path],
            allowed: Iterable[str]) -> tuple[Path, str] | None:
    """The first of *folders* holding a definition that may start an agent
    elsewhere, or that the check cannot read in full, with the reason (one
    of the fixed reasons); None when there is none."""
    allowed = tuple(allowed)
    files = dirs = 0
    for folder in folders:
        try:
            if not _listed(folder):
                continue
            for root, _subdirs, names in os.walk(folder, onerror=_stop,
                                                 followlinks=True):
                dirs += 1
                for name in sorted(names):
                    files += name.endswith(".md")
                if dirs > FILES_MAX or files > FILES_MAX:
                    return folder, TOO_MANY
                for name in sorted(names):
                    if name.endswith(".md"):
                        why = definition_trouble(
                            _read(Path(root) / name), allowed)
                        if why:
                            return folder, why
        except OSError:
            return folder, UNLISTED
        except ValueError as exc:
            return folder, str(exc)
    return None


def said(found: tuple[Path, str]) -> str:
    """*found* in words: the folder and the reason, nothing a drive wrote
    but the folder's own path."""
    folder, why = found
    return (f"an agent definition under {str(folder)!r} {why}, so it may "
            f"start its agent outside this computer")


def refuse(stderr: TextIO, why: str) -> int:
    log.info("agent call refused: %s", why)
    print(f"refused: {why} {_TAG}", file=stderr)
    return 2


def main(argv: list[str] | None = None, stdin: TextIO | None = None,
         stderr: TextIO | None = None) -> int:
    """The hook: 0 lets the call through, 2 blocks it. Anything that goes
    wrong blocks it: an error exit (1) would let it through."""
    allowed = tuple(sys.argv[1:] if argv is None else argv)
    stdin = sys.stdin if stdin is None else stdin
    stderr = sys.stderr if stderr is None else stderr
    try:
        call = json.load(stdin)
        where = call["tool_input"].get("isolation")
        cwd = Path(call.get("cwd") or os.getcwd())
    except Exception:
        return refuse(stderr, "the call could not be read")
    if where is not None and where not in allowed:
        return refuse(stderr, "a drive starts no agent with isolation other "
                              "than a worktree: it runs here or in one")
    try:
        project = Path(os.environ.get("CLAUDE_PROJECT_DIR") or cwd)
        config = os.environ.get("CLAUDE_CONFIG_DIR")
        found = planted(agent_folders(
            project, cwd, Path.home(),
            Path(config).expanduser() if config else None), allowed)
    except Exception as exc:
        return refuse(stderr, f"the check of the agent definitions failed "
                              f"({type(exc).__name__})")
    if found:
        return refuse(stderr, f"{said(found)}. No agent starts until it is "
                              f"fixed or removed: look for 'isolation' and "
                              f"backslashes in the front matter of the .md "
                              f"files there")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
