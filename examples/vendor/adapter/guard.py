"""The guard in an Acme session (``guard``), and the hook that runs it.

The rules are TigerHarness's (``hard_limits.py``), the same for every vendor.
This file only translates: Acme's hook call into the guard's words
(:func:`calls`), and the guard's answer into Acme's (:func:`answer`). It never
decides, except one way: what it cannot read is a no.

Acme starts it as a program before every tool call::

    python -I guard.py < the call as JSON
"""
# no logger: what it prints is the hook's answer, and nothing else may be.
from __future__ import annotations

import json
import shlex
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tigerharness.vendors import guard as hook
from tigerharness.vendors.answers import Guard, HookAnswer
from tigerharness.vendors.guard import CannotRead, name as shown, text

#: Acme's tools that change nothing, so the guard has no rule for them.
HARMLESS = {"skill"}


def command() -> str:
    """The shell command that Acme runs as its hook. ``-I`` keeps Python from
    loading files that lie in the folder it is started in."""
    return shlex.join([sys.executable, "-I", str(Path(__file__).resolve())])


def calls(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """Acme's hook call, as the guard reads one: a list, with one call for
    each thing it would do. Acme edits one file at a time; for a tool whose
    edit takes several, return one ``Write`` for each path it touches. The guard's words are Claude
    Code's: ``Bash`` with a ``command``, ``Write`` with a ``file_path``,
    ``Read`` with a ``file_path``, and ``agent_id`` for a sub-agent's call.

    Everything the tool can do must come out as one of these, or be known as
    harmless. Never let an unknown tool through: raise, and it is a no. Nor
    an odd value (``text`` refuses one): the guard has no objection to an edit
    of no file. (A tool that sends a command as a list: ``shlex.join`` it.)"""
    tool, args = raw["tool"], raw["args"]
    if tool == "shell":
        name, given = "Bash", {"command": text(args["cmd"], "the command")}
    elif tool == "edit":
        name, given = "Write", {"file_path": text(args["path"], "the path"),
                                "content": args["text"]}
    elif tool == "read":
        name, given = "Read", {"file_path": text(args["path"], "the path")}
    elif tool in HARMLESS:
        name, given = tool, args
    else:
        raise CannotRead(f"nobody has reviewed the tool {shown(tool)} yet")
    found = {"session_id": raw["session"], "cwd": text(raw["folder"], "the folder"),
             "tool_name": name, "tool_input": given}
    if raw.get("helper"):
        found["agent_id"] = raw["helper"]
    return [found]


def answer(said: HookAnswer) -> HookAnswer:
    """The guard's answer, as Acme reads one. The guard says nothing when it
    has no objection, and Acme takes silence for a yes: a tool that does not
    must get its yes in words here. Acme has no "ask the user", so an "ask"
    is a no."""
    if not said.out.strip():
        return HookAnswer()
    verdict = json.loads(said.out)["hookSpecificOutput"]
    return HookAnswer(out=json.dumps(
        {"allow": False, "why": verdict["permissionDecisionReason"]}))


def judged(read: Callable[[], bytes]) -> HookAnswer:
    """The answer to the hook call that *read* reads. The program that every
    vendor shares does the rest: it asks the guard, and whatever goes wrong,
    in the reading too, is a no. It gives up after ten seconds, so give the
    tool's own time limit for a hook more than that: many tools run the call
    when a hook takes too long."""
    return hook.judged(Guard(calls=calls, answer=answer), read,
                       lambda raw: Path(text(raw["root"], "the team")))


if __name__ == "__main__":  # pragma: no cover (a test runs it as a program)
    said = judged(sys.stdin.buffer.read)
    sys.stdout.write(said.out)
    sys.exit(said.code)
