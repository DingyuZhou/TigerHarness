"""Stop check: tell a working session that its journal task should stop.

``tigerharness journal stop <task-id>`` writes ``stop_asked`` into the
task's ``status.json``. A session working the task has no reason to read
that file again until it is done, so Claude Code runs this after every
tool call (a ``PostToolUse`` command hook). When the task this session
claimed was asked to stop, it adds a message to the tool's result: finish
the step in hand, log where things stand, release the task. It says so
after each call until the session lets go of the task, so a helper
session (a subagent, which shares its caller's session id) hears it, and
so does its caller when the helper returns.

The task is found by the session id its claim recorded
(``owner.session_id``), so it reaches the drive timer's drives and a
session a person opened alike. Codex runs no hooks: there ``journal
step-done`` and ``journal claim`` say the same.

``tigerharness init`` copies this file into
``<team>/.claude/hooks/stop-check.py`` and registers the hook in
``.claude/settings.json``. It runs with the system ``python3`` on every
tool call, so it is **standard library only**, imports little, and parses
a task's file only when a stop was asked for in it. It never fails a tool
call: whatever goes wrong, it says nothing and exits 0.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

PROJECT_ENV = "CLAUDE_PROJECT_DIR"
EVENT = "PostToolUse"


def asked_task(journal: Path, session: str) -> str | None:
    """The id of the task that *session* holds and the Operator asked to
    stop, or None."""
    for path in sorted(journal.glob("active/*/status.json")):
        try:
            text = path.read_text(encoding="utf-8")
            if '"stop_asked"' not in text:
                continue
            task = json.loads(text)
            if task.get("stop_asked") and task["owner"]["session_id"] == session:
                return path.parent.name
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue  # gone, half-known or not a task: not ours to judge
    return None


def message(task: str, helper: bool) -> str:
    """What the session reads."""
    asked = (f"The Operator asked to stop journal task {task} "
             f"(`tigerharness journal status {task}` shows `stop_asked`). ")
    if helper:
        return asked + (
            "You are helping the session that works on it: finish the step "
            "you are on, start no other, and end by reporting what you have "
            "and what is left.")
    return asked + (
        "Finish the step you are on and start no other. Leave the work easy "
        "to pick up: commit what is whole, and append to the task's "
        "progress.md what is done, what is half done and what comes next. "
        f"Then run `tigerharness journal release {task} --driver <you> "
        f"--next-action \"<where to pick up>\"`, which parks the task as "
        f"paused, tell the Operator it is paused (as you would for done), "
        f"and end.")


def answer(event: dict, team: Path) -> dict | None:
    """The hook's answer to *event*, or None when it has nothing to say."""
    task = asked_task(team / "journal", event["session_id"])
    if task is None:
        return None
    return {"hookSpecificOutput": {
        "hookEventName": EVENT,
        "additionalContext": message(task, bool(event.get("agent_id")))}}


def main() -> int:
    try:
        event = json.load(sys.stdin)
        said = answer(event, Path(os.environ.get(PROJECT_ENV) or os.getcwd()))
        if said is not None:
            print(json.dumps(said))
    except Exception:  # a hook that breaks must not break the session
        pass
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
