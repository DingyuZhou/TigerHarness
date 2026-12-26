"""The guard in an opencode session (``guard``), and the program that the
plugin (``plugin.py``) runs before each tool call. Measured on
opencode 2.6.7 (2026-12-26).

It only translates: the plugin's call into the guard's words (:func:`calls`),
and the guard's answer into the plugin's (:func:`answer`), which wants a yes
in words. What it cannot read is a no.

opencode reads a path from the session's folder, also when a command names
another (``workdir``); ``~/`` is the home; and ``..`` is taken out as written,
before any link is followed. :func:`_whole` does the same.

    python -I guard.py --team-dir <team> < the call as JSON
"""
# no logger: what it prints is the plugin's answer; `vendors.guard` logs.
from __future__ import annotations

import json
import os
import shlex
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from tigerharness import hard_limits
from tigerharness.vendors import guard as hook
from tigerharness.vendors.answers import Guard, HookAnswer
from tigerharness.vendors.guard import CannotRead, name as shown, text
from tigerharness.vendors.opencode import session

#: Every tool that was reviewed, with the fields it takes. Not here, so a no:
#: the web tools and ``execute``, whose scripts reach the web.
TOOLS = {
    "shell": {"command", "workdir", "timeout", "background"},
    "patch": {"patchText"},
    "write": {"path", "content"},
    "edit": {"path", "oldString", "newString", "replaceAll"},
    "read": {"path", "offset", "limit"},
    "glob": {"pattern", "path", "hidden", "limit"},
    "grep": {"pattern", "path", "include", "literal", "caseSensitive",
             "limit"},
    # These change nothing: a sub-agent's own calls come to the guard too.
    "skill": {"id"},
    "question": {"questions"},
    "subagent": {"agent", "description", "prompt", "model", "sessionID"},
}
_LOOKS = {"read": "Read", "glob": "Glob", "grep": "Grep"}

#: What says which hooks a session loads: opencode's own files, wherever they
#: are, and in the team those of the guard for Claude Code.
SETTINGS = ("opencode.json", "opencode.jsonc", ".opencode", ".claude/hooks",
            ".claude/settings.json", ".claude/settings.local.json")

_BEGIN, _END = "*** Begin Patch", "*** End Patch"
#: The lines of a patch that name a file, and the others that start so.
_FILES = ("*** Add File:", "*** Update File:", "*** Delete File:",
          "*** Move to:")
_OTHERS = (_BEGIN, _END, "*** End of File")
#: What Python or JavaScript takes off the ends of a line.
_BLANK = "".join(c for c in map(chr, range(0x3001)) if c.isspace()) + "\ufeff"

NOBODY_ASKED = (" opencode cannot ask for that OK here, so the answer is no. "
                "A person who wants it does it in a terminal of their own.")


def calls(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """The plugin's call in the guard's words, one for each file a patch
    touches."""
    tool, given = raw["tool"], raw["input"]
    folder = text(raw["folder"], "the folder")
    if not os.path.isabs(folder):
        raise CannotRead("the folder is no whole path")
    if not isinstance(tool, str) or tool not in TOOLS:
        raise CannotRead(f"nobody has reviewed the tool {shown(tool)} yet")
    if not isinstance(given, dict) or not given.keys() <= TOOLS[tool]:
        raise CannotRead(f"{shown(tool)} has a field that nobody has reviewed")
    found: list[tuple[str, dict[str, Any]]]
    cwd = folder
    if tool == "shell":
        if "workdir" in given:
            cwd = _whole(given["workdir"], folder)
        found = [("Bash", {"command": text(given["command"], "the command")})]
    elif tool in ("write", "edit"):
        found = [("Write", {"file_path": _whole(given["path"], folder),
                            "content": given.get("content",
                                                 given.get("newString"))})]
    elif tool == "patch":
        patch = text(given["patchText"], "the patch")
        found = [("Write", {"file_path": _whole(path, folder),
                            "content": patch}) for path in patched(patch)]
    elif tool in _LOOKS:
        path = _whole(given.get("path", "." if tool != "read" else None),
                      folder)
        found = [(_LOOKS[tool], {"file_path" if tool == "read" else "path":
                                 path})]
    else:
        found = [(tool, given)]
    about = {"session_id": raw["session"]}
    if raw["parent"] is not None:  # only a sub-agent's session has one
        about["agent_id"] = text(raw["parent"], "the session's parent")
    return [{**about, "cwd": cwd, "tool_name": what, "tool_input": args}
            for what, args in found]


def _whole(path: object, folder: str) -> str:
    """The whole path that opencode makes of *path*."""
    path = text(path, "the path")
    if not path.isprintable():
        raise CannotRead("a path holds a character that does not print")
    if path == "~" or path.startswith("~/"):
        path = str(Path.home()) + path[1:]
    return os.path.normpath(os.path.join(folder, path))


def _bare(line: str) -> str:
    return line.strip(_BLANK)


def patched(patch: str) -> list[str]:
    """Every path that *patch* names. A line that may name one counts, also
    where opencode would read it as a line of a file."""
    lines = _bare(patch).split("\n")
    if _bare(lines[0]) != _BEGIN or _bare(lines[-1]) != _END:
        raise CannotRead(f"the patch does not start with `{_BEGIN}` and end "
                         f"with `{_END}`")
    found = []
    for line in lines:
        bare = _bare(line)
        start = next((s for s in _FILES if bare.startswith(s)), None)
        if start is not None:
            # As opencode cuts it: `_whole` refuses what is left at an end.
            found.append(line[line.index(start) + len(start):].strip(
                hard_limits._JS_SPACE))
        elif line.startswith("***") and bare not in _OTHERS:
            raise CannotRead("the patch has a `***` line that is not known")
    if not found:
        raise CannotRead("the patch names no file")
    return found


def answer(said: HookAnswer) -> HookAnswer:
    """The guard's answer as the plugin takes one. An "ask" is a no: nobody
    is there in a job, and a plugin cannot ask in a chat."""
    if not said.out.strip():
        return HookAnswer(out=json.dumps({"allow": True}))
    verdict = json.loads(said.out)["hookSpecificOutput"]
    why = verdict["permissionDecisionReason"]
    if verdict["permissionDecision"] == "ask":
        why += NOBODY_ASKED
    return HookAnswer(out=json.dumps({"allow": False, "why": why}))


def guard_seen(team: Path, env: Mapping[str, str]) -> bool:
    """Whether the guard ran in the session whose shell has *env*."""
    return hook.seen(team, session.session_id(env))


def command(team: Path) -> str:
    """The guard's program for *team*, as a shell command."""
    return shlex.join([sys.executable, "-I", str(Path(__file__).resolve()),
                       "--team-dir", str(team)])


def judged(team: Path, read: Callable[[], bytes]) -> HookAnswer:
    """The hook's own: with the files that say what opencode loads, for a
    chat in this team, as they are."""
    return hook.judged(Guard(
        calls=lambda raw: hook.kept(calls(raw), team, *SETTINGS),
        answer=answer), read, lambda raw: team)


def main(argv: list[str]) -> int:
    if "--team-dir" not in argv:
        raise ValueError("the hook needs --team-dir")
    said = judged(hard_limits.team_root(argv, {}), sys.stdin.buffer.read)
    sys.stdout.write(said.out)
    return said.code


if __name__ == "__main__":  # pragma: no cover (a test runs it as a program)
    sys.exit(main(sys.argv[1:]))
