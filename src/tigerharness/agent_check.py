"""A drive's check on every agent call: the agent runs here (drive-box A1).

The agent tool's ``isolation: "remote"`` starts an agent in Anthropic's
cloud, outside every hook of this computer, and no setting of Claude
Code 2.1.346 turns that off. So :func:`tigerharness.guard_check.drive_settings`
runs this file before every agent call of a drive, with the isolations it
allows as arguments (``worktree``), and the call is blocked (exit 2) when

- the call asks for any other ``isolation``, or cannot be read; or
- an agent definition the session can load (``.claude/agents/**/*.md`` in
  the project folder, the session's folder and every folder above them, and
  in ``~/.claude/agents``) names one. Claude Code applies a definition's
  ``isolation`` after this hook has run, and the call does not show it
  (attack round 2, measured). Definitions load when a session starts, so a
  drive that plants one cannot use it itself; this keeps the next drive
  from using it. Every agent call is blocked until the file is fixed: the
  refusal names it.

A definition is read with string tests only (a session wrote it; team
lessons: no regex engine on such text). Any line holding "isolation" must
be exactly ``isolation: <allowed>``; a line of the front matter with a
backslash is refused too (a YAML escape can spell the key), as is a file
too big, too many files, or one that cannot be read. Plugins' agents are
not read: a drive cannot install a plugin.

Standard library only, run as ``python -I <this file> <allowed>...``; it
works alone, as an old version unpacked by the watchdog does.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from typing import Iterable, TextIO

log = logging.getLogger("tigerharness.agent_check")

#: The largest definition read; a bigger one is refused.
FILE_MAX = 256 * 1024
#: The most definition files, and folders, read; more are refused (a
#: symlinked folder can loop).
FILES_MAX = 500
_TAG = "(drive-box A1)"


def front_matter(text: str) -> list[str] | None:
    """The lines between a definition's opening ``---`` line and the next
    line that is ``---`` (trailing blanks allowed), or None when the
    first line opens none. A line with blanks before ``---`` does not end
    it: the check then reads more, never less, than Claude Code does."""
    lines = text.lstrip("﻿").splitlines()
    if not lines or lines[0].rstrip() != "---":
        return None
    for n, line in enumerate(lines[1:], start=1):
        if line.rstrip() == "---":
            return lines[1:n]
    return lines[1:]


def definition_trouble(text: str, allowed: Iterable[str]) -> str | None:
    """Why the definition *text* may start an agent that does not run
    here, or None. With no front matter the whole file counts as one."""
    ok = {f"isolation: {value}" for value in allowed}
    for line in text.splitlines():
        if "isolation" in line.casefold() and line.strip() not in ok:
            return f"it names an isolation: {line.strip()[:120]!r}"
    head = front_matter(text)
    for line in text.splitlines() if head is None else head:
        if "\\" in line:
            return f"its front matter has a backslash: {line.strip()[:120]!r}"
    return None


def agent_folders(project: Path, cwd: Path, home: Path) -> list[Path]:
    """Every ``.claude/agents`` folder a session in *project*, working in
    *cwd*, may load definitions from, once each."""
    seen: list[Path] = []
    for start in (project, cwd):
        for folder in (start, *start.parents):
            seen.append(folder / ".claude" / "agents")
    seen.append(home / ".claude" / "agents")
    return list(dict.fromkeys(seen))


def _trouble_in(path: Path, allowed: tuple[str, ...]) -> str | None:
    try:
        if path.stat().st_size > FILE_MAX:
            return f"bigger than {FILE_MAX} bytes"
        text = path.read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        return f"cannot be read ({type(exc).__name__})"
    return definition_trouble(text, allowed)


def planted(folders: Iterable[Path], allowed: Iterable[str]) -> str | None:
    """The first definition (``*.md``, symlinked folders followed) in
    *folders* that may start an agent elsewhere, as ``"<path>: <why>"``,
    or None."""
    allowed = tuple(allowed)
    files = dirs = 0
    for folder in folders:
        if not folder.is_dir():
            continue
        for root, _subdirs, names in os.walk(folder, followlinks=True):
            dirs += 1
            if dirs > FILES_MAX:
                return f"{str(folder)!r}: more than {FILES_MAX} folders to read"
            for name in sorted(names):
                if not name.endswith(".md"):
                    continue
                files += 1
                if files > FILES_MAX:
                    return (f"{str(folder)!r}: more than {FILES_MAX} "
                            f"definitions to read")
                path = Path(root) / name
                why = _trouble_in(path, allowed)
                if why:
                    return f"{str(path)!r}: {why}"
    return None


def refuse(stderr: TextIO, why: str) -> int:
    log.info("agent call refused: %s", why)
    print(f"refused: {why} {_TAG}", file=stderr)
    return 2


def main(argv: list[str] | None = None, stdin: TextIO | None = None,
         stderr: TextIO | None = None) -> int:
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
        return refuse(stderr, f"a drive starts no agent with isolation "
                              f"{where!r}; it runs here or in a worktree")
    project = Path(os.environ.get("CLAUDE_PROJECT_DIR") or cwd)
    found = planted(agent_folders(project, cwd, Path.home()), allowed)
    if found:
        return refuse(stderr, f"an agent definition may start its agent "
                              f"outside this computer, so no agent starts "
                              f"until it is fixed or removed: {found}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
