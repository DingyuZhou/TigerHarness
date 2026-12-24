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

**In a worker** (the worker marker, :data:`WORKER_ENV`, set: the team's
``knowledge/workers-plan.md``, 3.3) a helper must run in the foreground:
one in the background would go on after its task was released and taken
by the next worker, and a helper runs inside its session's process, where
no sweep can end it. So there the call is blocked too when

- its ``run_in_background`` is anything but ``false``: left out, the Agent
  tool runs the helper in the background (its own text; T1); or
- a definition the session may load gives the key ``background`` any value
  but ``false`` (Claude Code 2.1.346 reads it from the file after this
  hook, as it does ``isolation``). The key, not the word: a description
  may say "background". So a line where ``background`` is followed by a
  colon (after quotes and blanks), or that opens an explicit key (``?``),
  must be exactly ``background: false``, and no line may set an anchor
  (an alias of one could bring the word in as a key written elsewhere).

The worker's hook texts announce both. The marker only adds refusals.

**The team.** ``--team-dir <absolute path>``, given in a worker's
settings, adds the team root and the folders above it to those read; the
project folder and the session's folder are read as before. A flag with
no absolute path after it blocks every call: the command is not as the
settings write it.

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

Standard library only, run as ``python -I <this file> [--team-dir <team>]
<allowed>...``; it works alone, as an old version unpacked by the watchdog
does.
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
SETS_BACKGROUND = "gives the key 'background' a value other than false"

#: Set in a worker's session (``tigerharness.markers.WORKER_ENV``, copied:
#: this file imports nothing of tigerharness; a test holds the two equal).
WORKER_ENV = "TIGERHARNESS_WORKER_UNIT"
TEAM_FLAG = "--team-dir"
#: The one ``background`` line a definition may hold in a worker.
FOREGROUND = "background: false"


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


#: What YAML, or a lenient reader, may take for a line break inside one of
#: the check's lines (those end at ``\n`` only).
_BREAKS = ("\r", "\x85", "\u2028", "\u2029")


def _keys_background(lines: list[str]) -> bool:
    """Whether *lines* may give the key ``background`` a value other than
    false. Read with string tests, on lines split again at every other
    line break (:data:`_BREAKS`), with no idea of indentation (YAML's is
    not for string tests: a check that judged it was fooled about which
    lines are the top level, and refused honest lists). A line that is
    exactly :data:`FOREGROUND` passes; refused: one where the word (in any
    case) is followed by a colon once quotes and blanks are passed, a flow
    mapping too (``{background: true}``), wherever it stands, a value
    too (``"Background: x"``, the price of reading no quotes); one with
    the word, followed by a line that opens with a colon; one that opens
    an explicit key (``?``); and one that sets an anchor
    (:func:`_anchored`), so that no alias can bring the word in as a key
    written elsewhere (``x: &a background`` and ``*a : true``)."""
    parts = []
    for line in lines:
        for mark in _BREAKS:
            line = line.replace(mark, "\n")
        parts += [part.strip() for part in line.split("\n")]
    folded = [part.casefold() for part in parts]
    for n, line in enumerate(folded):
        if line.startswith("?") or _anchored(line):
            return True
        if parts[n] == FOREGROUND or "background" not in line:
            continue
        if any(rest.lstrip(" \t\"'").startswith(":")
               for rest in line.split("background")[1:]):
            return True
        if n + 1 < len(folded) and folded[n + 1].startswith(":"):
            return True
    return False


def _anchored(line: str) -> bool:
    """Whether the stripped *line* may set a YAML anchor: an ``&`` with a
    name after it where a node may start (the line's start, after a
    ``: ``, ``- `` or ``? ``, or after ``{``, ``[`` or ``,``), past any
    tags (``!!str``) there. Not ``R&D`` or ``Q & A`` in a value."""
    starts = [0]
    for n, char in enumerate(line):
        if char in "{[,":
            starts.append(n + 1)
        elif char in ":-?" and line[n + 1:n + 2] in (" ", "\t"):
            starts.append(n + 2)
    for start in starts:
        rest = line[start:].lstrip(" \t")
        while rest.startswith("!"):  # a tag, then the node
            rest = rest.partition(" ")[2].lstrip(" \t")
        if rest.startswith("&") and rest[1:2] not in ("", " ", "\t"):
            return True
    return False


def definition_trouble(text: str, allowed: Iterable[str],
                       foreground: bool = False) -> str | None:
    """Why the definition *text* may start an agent that does not run
    here (one of the fixed reasons), or None. With *foreground* (in a
    worker), also one that may set ``background`` to anything but
    false."""
    ok = {f"isolation: {value}" for value in allowed}
    head = front_matter(text)
    lines = text.split("\n") if head is None else head
    for line in lines:
        if "isolation" in line.casefold() and line.strip() not in ok:
            return NAMES_ISOLATION
    if any("\\" in line for line in lines):
        return BACKSLASH
    if foreground and _keys_background(_key_lines(text, head)):
        return SETS_BACKGROUND
    return None


def _key_lines(text: str, head: list[str] | None) -> list[str]:
    """The lines the ``background`` check reads: the front matter *head*;
    or, where the text opens none for :func:`front_matter` but may for a
    more lenient reader (its first line that holds anything starts with
    ``---``), the lines after that one up to the next that is exactly
    ``---``, or to the end; none when the text opens with anything else
    (no front matter, so no keys)."""
    if head is not None:
        return head
    lines = text.removeprefix("\ufeff").split("\n")
    filled = [n for n, line in enumerate(lines) if line.strip()]
    if not filled or not lines[filled[0]].strip().startswith("---"):
        return []
    rest = [line.removesuffix("\r") for line in lines[filled[0] + 1:]]
    return rest[:rest.index("---")] if "---" in rest else rest


def agent_folders(project: Path, cwd: Path, home: Path,
                  config: Path | None = None,
                  team: Path | None = None) -> list[Path]:
    """Every ``agents`` folder a session in *project*, working in *cwd*,
    may load definitions from, once each; with *team* (``--team-dir``),
    those of the team root and above it too, first."""
    seen: list[Path] = []
    for start in (*([team] if team is not None else []), project, cwd):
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


def planted(folders: Iterable[Path], allowed: Iterable[str],
            foreground: bool = False) -> tuple[Path, str] | None:
    """The first of *folders* holding a definition that may start an agent
    elsewhere (with *foreground*, in a worker: or in the background), or
    that the check cannot read in full, with the reason (one of the fixed
    reasons); None when there is none."""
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
                            _read(Path(root) / name), allowed, foreground)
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
    where = ("in the background, where it would outlive its task"
             if why == SETS_BACKGROUND else "outside this computer")
    return (f"an agent definition under {str(folder)!r} {why}, so it may "
            f"start its agent {where}")


def refuse(stderr: TextIO, why: str) -> int:
    log.info("agent call refused: %s", why)
    print(f"refused: {why} {_TAG}", file=stderr)
    return 2


def _team(argv: list[str]) -> tuple[Path | None, list[str]]:
    """The ``--team-dir`` path in *argv* and the rest of it (the allowed
    isolations); ValueError when the flag has no absolute path after it."""
    if TEAM_FLAG not in argv:
        return None, argv
    at = argv.index(TEAM_FLAG)
    if at + 1 >= len(argv) or not os.path.isabs(argv[at + 1]):
        raise ValueError
    return Path(argv[at + 1]), argv[:at] + argv[at + 2:]


def main(argv: list[str] | None = None, stdin: TextIO | None = None,
         stderr: TextIO | None = None, env=None) -> int:
    """The hook: 0 lets the call through, 2 blocks it. Anything that goes
    wrong blocks it: an error exit (1) would let it through."""
    stdin = sys.stdin if stdin is None else stdin
    stderr = sys.stderr if stderr is None else stderr
    env = os.environ if env is None else env
    try:
        team, rest = _team(list(sys.argv[1:] if argv is None else argv))
    except ValueError:
        return refuse(stderr, f"its command gives {TEAM_FLAG} without an "
                              f"absolute path")
    allowed = tuple(rest)
    worker = bool(env.get(WORKER_ENV))
    try:
        call = json.load(stdin)
        where = call["tool_input"].get("isolation")
        background = call["tool_input"].get("run_in_background")
        cwd = Path(call.get("cwd") or os.getcwd())
    except Exception:
        return refuse(stderr, "the call could not be read")
    if where is not None and where not in allowed:
        return refuse(stderr, "a drive starts no agent with isolation other "
                              "than a worktree: it runs here or in one")
    if worker and background is not False:
        return refuse(stderr, "in a worker every Agent call must say "
                              "`run_in_background: false`: left out, the "
                              "helper runs in the background, where it would "
                              "outlive its task. Call it again with that")
    try:
        project = Path(env.get("CLAUDE_PROJECT_DIR") or cwd)
        config = env.get("CLAUDE_CONFIG_DIR")
        found = planted(agent_folders(
            project, cwd, Path.home(),
            Path(config).expanduser() if config else None, team),
            allowed, worker)
    except Exception as exc:
        return refuse(stderr, f"the check of the agent definitions failed "
                              f"({type(exc).__name__})")
    if found:
        look = ("'background' (the key, or the word before a colon), '?' "
                "keys and '&' anchors" if found[1] == SETS_BACKGROUND
                else "'isolation' and backslashes")
        return refuse(stderr, f"{said(found)}. No agent starts until it is "
                              f"fixed or removed: look for {look} in the "
                              f"front matter of the .md files there")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
