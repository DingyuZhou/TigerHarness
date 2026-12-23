"""The words a worker's sessions get when they start (knowledge/workers-plan.md,
3.3): a worker server takes no ``--append-system-prompt``, so its settings
(:func:`tigerharness.worker.worker_settings`) give them as hook text.

    python3 -I worker_hook.py session-start <team root>
    python3 -I worker_hook.py subagent-start <team root>

``session-start``, the ``SessionStart`` hook: the drive rule
(:data:`tigerharness.web_check.DRIVE_RULE`, the web only through the web
reader) and what a worker is: where it runs, that it works tasks with the
``worker`` skill, and that every Agent call must say
``run_in_background: false`` (the waiting session's own hand-off of a task
is one), which a check refuses otherwise. Only this text says the session
is a worker: a task's helpers are never told so.

``subagent-start``, beside the web check's own ``--start`` hook (the
helpers' web rule): the same refusal, no background commands, and where a
persona's notebook is. In a worker a helper's notebook folder is
``.worker/.claude/agent-memory/<Name>/``, a link ``prepare`` writes to the
team's; its ``MEMORY.md`` is not loaded through that link (measured on
Claude Code 2.1.346, T2), so the text says to read it. The web reader gets
nothing: its own prompt says what it may use.

Every word is fixed but the team root, which comes from the hook's command
in the worker's settings file (written by ``worker prepare``) and is
printed only when it is an absolute path of plain characters. The hook
reads no file and nothing a session wrote, beyond comparing its input's
``agent_type`` with the web reader's name. Standard library only, and the
web check is loaded from beside this file, as ``-I`` runs it.
"""
from __future__ import annotations

import importlib.util
import json
import logging
import os
import sys
from pathlib import Path
from typing import TextIO

log = logging.getLogger("tigerharness.worker_hook")

#: The longest team root printed.
ROOT_MAX = 1024

WORKER_TEXT = """\
In this folder this session is a worker of the team at {team}: it runs on \
this computer, in {team}/.worker (not in a cloud container), and works the \
team's journal tasks one after another with the `worker` skill, which says \
each step. Journal commands find the team's journal from here; begin any \
other command that needs the team root with `cd {team} &&`. Every Agent \
call in a worker must say `run_in_background: false`, the hand-off of a \
task too: left out, the helper runs in the background, and a check refuses \
such a call. That refusal is how workers work, not an error to get \
around."""

HELPER_TEXT = """\
This helper works inside a worker of the team at {team} (the team root; \
this session sits in {team}/.worker). Every Agent call here must say \
`run_in_background: false`: left out, a helper runs in the background, and \
a check refuses such a call. Start no command in the background either. \
Those refusals are how workers work, not errors to get around. If you are \
one of the team's personas, your notebook is \
{team}/.claude/agent-memory/<your name>/: in a worker its MEMORY.md is not \
loaded by itself, so read it before you start, and keep your notes \
there."""


def plain_root(text: object) -> str | None:
    """*text* when it may be printed as the team root: an absolute path of
    at most :data:`ROOT_MAX` printable ASCII characters with no backquote,
    else None."""
    if not (isinstance(text, str) and os.path.isabs(text)
            and 0 < len(text) <= ROOT_MAX and text.isascii()
            and text.isprintable() and "`" not in text):
        return None
    return text


def _drive_rule() -> str:
    """The web check's drive rule, from the file beside this one."""
    spec = importlib.util.spec_from_file_location(
        "_tigerharness_web_check", Path(__file__).with_name("web_check.py"))
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return str(module.DRIVE_RULE)


def session_text(team: str) -> str:
    """The ``SessionStart`` text for the team root *team*."""
    return f"{_drive_rule()}\n\n{WORKER_TEXT.format(team=team)}"


def helper_text(team: str) -> str:
    """The ``SubagentStart`` text for the team root *team*."""
    return HELPER_TEXT.format(team=team)


def _context(event: str, text: str) -> str:
    return json.dumps({"hookSpecificOutput": {
        "hookEventName": event, "additionalContext": text}})


def main(argv: list[str] | None = None, stdin: TextIO | None = None,
         stdout: TextIO | None = None) -> int:
    """The hook (module docstring). Exit 0 always: a start hook cannot
    block, and one that fails says nothing; exit 2 for words it does not
    take."""
    argv = sys.argv[1:] if argv is None else argv
    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    if len(argv) != 2 or argv[0] not in ("session-start", "subagent-start"):
        print("worker hook: give session-start or subagent-start and the "
              "team root", file=sys.stderr)
        return 2
    team = plain_root(argv[1])
    if team is None:
        log.warning("worker hook: the team root is not a plain absolute path")
        return 0
    if argv[0] == "session-start":
        print(_context("SessionStart", session_text(team)), file=stdout)
        return 0
    try:
        reader = json.load(stdin).get("agent_type") == "web-reader"
    except Exception:  # a helper it cannot name gets the text
        reader = False
    if not reader:
        print(_context("SubagentStart", helper_text(team)), file=stdout)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
