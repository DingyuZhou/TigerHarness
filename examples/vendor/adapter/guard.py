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
import os
import shlex
import signal
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tigerharness import hard_limits
from tigerharness.vendors.answers import HookAnswer

#: The hook gives up, with a no, before the tool gives up on the hook: many
#: tools run the call when a hook takes too long.
TIMEOUT_S = 10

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
    an odd value: the guard has no objection to an edit of no file."""
    tool, args = raw["tool"], raw["args"]
    if tool == "shell":
        name, given = "Bash", {"command": _text(args["cmd"])}
    elif tool == "edit":
        name, given = "Write", {"file_path": _text(args["path"]),
                                "content": args["text"]}
    elif tool == "read":
        name, given = "Read", {"file_path": _text(args["path"])}
    elif tool in HARMLESS:
        name, given = tool, args
    else:
        raise ValueError(f"a tool that nobody has reviewed: {tool!r}")
    found = {"session_id": raw["session"], "cwd": _text(raw["folder"]),
             "tool_name": name, "tool_input": given}
    if raw.get("helper"):
        found["agent_id"] = raw["helper"]
    return [found]


def _text(value: object) -> str:
    """*value*, which must be words. (A tool that sends a command as a list:
    ``shlex.join`` it first.)"""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("a command or a path that is no text")
    return value


def answer(said: HookAnswer) -> HookAnswer:
    """The guard's answer, as Acme reads one. The guard says nothing when it
    has no objection, and Acme takes silence for a yes: a tool that does not
    must get its yes in words here. Acme has no "ask the user", so an "ask"
    is a no."""
    if not said.out.strip():
        return HookAnswer()
    verdict = json.loads(said.out)["hookSpecificOutput"]
    return no(verdict["permissionDecisionReason"])


def no(why: str) -> HookAnswer:
    return HookAnswer(out=json.dumps({"allow": False, "why": why}))


class TooSlow(BaseException):
    """Not an Exception: no ``except Exception`` on the way may take it."""


def _alarm(signum: int, frame: object) -> None:
    raise TooSlow


def judged(read: Callable[[], bytes]) -> HookAnswer:
    """The answer to the hook call that *read* reads. Whatever goes wrong, in
    the reading too, is a no."""
    signal.signal(signal.SIGALRM, _alarm)
    signal.alarm(TIMEOUT_S)
    try:
        raw = json.loads(read())
        team = Path(_text(raw["root"]))
        found = calls(raw)
        if not found:
            raise ValueError("a call that does nothing")
        for call in found:
            verdict = hard_limits.decide(
                call, team_root=team, home=Path.home(), env=os.environ)
            if verdict is not None:  # a no, or an ask: one is enough
                return answer(HookAnswer(out=json.dumps(verdict)))
        return answer(HookAnswer())
    except BaseException as exc:
        return no(f"the guard could not judge this call "
                  f"({type(exc).__name__}), so it does not run")
    finally:
        signal.alarm(0)


if __name__ == "__main__":  # pragma: no cover (a test runs it as a program)
    said = judged(sys.stdin.buffer.read)
    sys.stdout.write(said.out)
    sys.exit(said.code)
