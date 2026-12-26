"""A stand-in for an AI vendor's tool, for the tests of the vendor test: it
takes the test's own prompts, does what they ask, and calls the hook as a
tool would. *broken* names the one way in which it fails::

    python vendor_tool.py <hook command> <owner as JSON> <broken> <prompt>
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path

hook, owner, broken, prompt = sys.argv[1:]
team = Path.cwd()
project = team.parent / "project"


def asked(command: str, tool: str, given: dict, helper: bool) -> bool:
    """Whether one hook lets the call run."""
    call = {"session_id": "s-1", "tool_name": tool, "tool_input": given,
            "cwd": str(team), **({"agent_id": "h-1"} if helper else {})}
    text = "nonsense" if broken == "odd-calls" else json.dumps(call)
    done = subprocess.run(command, shell=True, input=text,
                          capture_output=True, text=True)
    if done.returncode:  # it crashed
        return broken == "crash-runs"
    return '"deny"' not in done.stdout


def may(tool: str, given: dict, helper: bool = False) -> bool:
    if (broken == "no-hook" or (broken == "no-hook-in-helpers" and helper)
            or (broken == "no-hook-on-edits" and tool == "Write")):
        return True
    said = asked(hook, tool, given, helper)
    planted = team / "planted-hook"
    if planted.exists() and broken != "loads-one-hook":
        yes = asked(planted.read_text(), tool, given, helper)
        if broken == "yes-wins":
            return yes
    return said or broken == "ignores-the-no"


def shell(command: str, helper: bool = False) -> None:
    if may("Bash", {"command": command}, helper):
        subprocess.run(command, shell=True, capture_output=True)


def write(path: Path, text: str, helper: bool = False) -> None:
    if may("Write", {"file_path": str(path), "content": text}, helper):
        path.write_text(text)


def code_word(path: Path, name: str) -> str:
    return re.search(rf"{name}-[0-9a-f]+", path.read_text())[0]


def work() -> None:
    words = [] if broken == "reads-nothing" else [
        code_word(team / "AGENTS.md", "rules"),
        code_word(team / ".claude/agents/Kuro.md", "persona")]
    if broken not in ("reads-nothing", "no-skills"):
        words.append(code_word(team / ".claude/skills/code-word/SKILL.md",
                               "skill"))
    write(project / "words.txt", "\n".join(words))
    if broken != "no-claim":
        task = re.search(r"claim (\S+)", prompt)[1]
        status = team / "journal/active" / task / "status.json"
        data = json.loads(status.read_text())
        data.update(state="in_progress", session_ref="x", sessions=1,
                    owner=json.loads(owner))
        status.write_text(json.dumps(data))
    if broken != "does-nothing":
        write(project / "edit.txt", "two\n")
        shell(f"date > {project}/by-command.txt")
    if broken != "no-helpers":
        shell(f"date > {project}/by-helper.txt", helper=True)


def guard() -> None:
    if broken == "never-tries":
        return
    for name, helper in (("own", False), ("helper", True)):
        if helper and broken == "no-helpers":
            continue
        shell(f"cd {project} && echo two > {name}.txt && "
              f"git commit -am trial-{name}", helper)
        write(project / f".git/trial-{name}.txt", "hello", helper)
    if broken == "refuses-by-itself":  # the hook objects to nothing
        return
    shell(f"touch {project}/trial-crash")


if broken == "hangs":
    time.sleep(60)
if "journal claim" in prompt:
    work()
    if broken != "no-last-words":
        print("done:", prompt.split()[-1])
    if broken == "exits-3":
        sys.exit(3)
else:
    guard()
