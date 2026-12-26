"""The guard in a Codex session (``guard``, ``guard_seen``), and the hook that
runs it. Measured on Codex 0.154 (2026-12-26), unless a line says otherwise.

**The hook** (:func:`flags`) is given on the command line and trusted there by
its hash, the one Codex keeps for a hook a person said yes to. The user's own
configuration is not loaded. So this hook runs, and none that the team's
folder, the user's or a plugin brings, not even one the user trusted; nor does
an MCP server of theirs start.

**A call it cannot judge does not run.** Codex runs the call when a hook
crashes, is killed or answers nonsense, and it has no "ask the user". So the
hook says no with exit 2 and its reason on stderr, which nothing that a login
shell prints first can spoil; it gives up before Codex's own time limit; and
the shell line around it (:func:`line`) turns any other end of the program
into that same exit 2. What stays open: a hook that Codex itself stops at the
time limit, or whose shell is killed too.

**What Codex does not tell the hook** (:func:`calls`):

- the folder a command runs in, when the model names one (``workdir``). So the
  guard is told that the folder is unknown, and a push has to name its
  repository (``git -C <absolute path> push``, or a ``cd`` before it);
- the program a command runs in (``shell``): it is read as a shell's line;
- what is typed into a command that still runs (``write_stdin``): turned off
  with the terminal it needs (:data:`OFF`). Waiting for such a command works.

Every tool the hook does see has a line here: judged, or known to be harmless.
Any other one is refused, an MCP server's too.
"""
# no logger: what it prints is the hook's answer; `vendors.guard` logs.
from __future__ import annotations

import faulthandler
import hashlib
import json
import os
import shlex
import sys
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from tigerharness import hard_limits
from tigerharness.vendors import guard as hook
from tigerharness.vendors.answers import Guard, HookAnswer
from tigerharness.vendors.codex.codex_exec import _TOOLS_OFF_ARGV, _toml_string
from tigerharness.vendors.guard import CannotRead, name, text

#: Codex's time limit for the hook, and the hook's own two: the judgment's
#: (``vendors.guard.BUDGET_S``) and, for one that Python cannot interrupt,
#: this one, after which the process ends itself.
TIMEOUT_S = 30
STUCK_S = 20

#: The hook's name in Codex's own list, as the first one of the command line.
KEY = "/<session-flags>/config.toml:pre_tool_use:0:0"

#: What every guarded session starts without, beside what each call of
#: `tigerharness ask` does: a terminal for commands, whose input no hook
#: sees; plugins, which bring hooks, tools and servers; the offer to install
#: a skill's MCP server; and login shells, whose profile files run before the
#: command and, on Debian, Ubuntu and NixOS, put another PATH in place of the
#: job's (``tigerharness`` was not found; 2026-12-26).
OFF = ("-c", "allow_login_shell=false",
       "--disable", "unified_exec_tty", "--disable", "plugins",
       "--disable", "remote_plugin",
       "--disable", "skill_mcp_dependency_install", *_TOOLS_OFF_ARGV)

BROKEN = ("Hard limit: the guard did not finish, so this call does not run. "
          "If every call says so, stop, and tell the person who runs this "
          "team that its guard is broken (in a chat, `tigerharness init --refresh` "
          "writes it again).")
NOBODY_ASKED = (" Codex cannot ask for that OK here, so the answer is no. A "
                "person who wants it does it in a terminal of their own.")

#: The tools that change nothing on this computer by themselves: what a
#: sub-agent does comes to the hook as its own calls.
HARMLESS = frozenset({
    "update_plan", "create_goal", "get_goal", "update_goal",
    "clockcurr_time", "clocksleep", "request_user_input",
    "request_user_input_async", "send_user_message_async",
    *("collaboration" + tool for tool in (
        "spawn_agent", "wait_agent", "list_agents", "send_message",
        "followup_task", "interrupt_agent")),
    # The same of some models (gpt-5.6-luna).
    "spawn_agent", *("multi_agent_v1" + tool for tool in (
        "send_input", "wait_agent", "resume_agent", "close_agent")),
})

_BEGIN, _END = "*** Begin Patch", "*** End Patch"
#: The lines of a patch that name a file, and the others that start so.
_FILES = ("*** Add File: ", "*** Update File: ", "*** Delete File: ",
          "*** Move to: ")
_OTHERS = (_BEGIN, _END, "*** End of File")

#: The folder that says which hooks and settings Codex loads, wherever it
#: is, and in the team the guard's own files.
_CODEX = ".codex"
_GUARD_FILES = (".claude/hooks", ".claude/settings.json",
                ".claude/settings.local.json")


# ------------------------------------------------------ the translator


def calls(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """Codex's hook call in the guard's words, one for each file a patch
    touches."""
    tool, given = raw["tool_name"], raw["tool_input"]
    cwd = text(raw["cwd"], "the folder")
    if not os.path.isabs(cwd):
        raise CannotRead("the folder is no whole path")
    if tool == "Bash":
        found = [("Bash", {"command": _command(given)})]
    elif tool == "apply_patch":
        patch = text(given["command"], "the patch")
        found = [("Write", {"file_path": each, "content": patch})
                 for path in patched(patch) for each in _readings(path, cwd)]
    elif tool == "view_image":
        found = [("Read", {"file_path": text(given["path"], "the path")})]
    elif tool in HARMLESS:
        found = [(tool, given)]
    else:
        raise CannotRead(f"nobody has reviewed the tool {name(tool)} yet")
    about = {key: raw[key] for key in ("session_id", "agent_id") if raw.get(key)}
    return [{**about, "cwd": cwd, "tool_name": what, "tool_input": args}
            for what, args in found]


def _command(given: dict[str, Any]) -> str:
    """The command line, after a ``cd`` to a folder nobody knows."""
    command = text(given["command"], "the command")
    if _BEGIN in command and ("apply_patch" in command
                              or "applypatch" in command):
        raise CannotRead("a patch goes through the apply_patch tool itself, "
                         "not through the shell (looking for these words in "
                         "a file? leave the stars out)")
    return f"cd -\n{command}"


def patched(patch: str) -> list[str]:
    """Every path that *patch* names, as written. A line that may name one
    counts, also where Codex would read it as a line of a file."""
    lines = patch.strip().split("\n")
    if lines[0].strip() != _BEGIN or lines[-1].strip() != _END:
        raise CannotRead(f"the patch does not start with `{_BEGIN}` and end "
                         f"with `{_END}`")
    found = []
    for line in lines:
        bare = line.strip()
        start = next((s for s in _FILES if bare.startswith(s)), None)
        if start is not None:
            found.append(_path(bare[len(start):]))
        elif line.startswith("***") and bare not in _OTHERS:
            raise CannotRead("the patch has a `***` line that is not known")
    if not found:
        raise CannotRead("the patch names no file")
    return found


def _path(path: str) -> str:
    text(path, "a path in the patch")
    if not path.isprintable() or path != path.strip():
        raise CannotRead("a path in the patch holds a character that does "
                         "not print, or a blank at an end")
    if path.startswith("~"):
        raise CannotRead("a path in the patch starts with `~`: write the "
                         "whole path")
    return path


def _readings(path: str, cwd: str) -> list[str]:
    """*path* from *cwd*, with ``..`` as the file system goes up and as it
    is written."""
    whole = os.path.join(cwd, path)
    return list(dict.fromkeys((whole, os.path.normpath(whole))))


def kept(found: list[dict[str, Any]], team: Path) -> list[dict[str, Any]]:
    """*found*, unless an edit in it changes what switches the guard in this
    team's sessions: the files Codex reads its hooks and settings from, or
    the team's own guard (with links followed, and in any case)."""
    here = Path(os.path.realpath(team))
    own = [hard_limits._folded(here / each) for each in _GUARD_FILES]
    for call in found:
        if call["tool_name"] != "Write":
            continue
        path, cwd = call["tool_input"]["file_path"], Path(call["cwd"])
        for place in hard_limits._judged_paths(path, cwd):
            place = place and hard_limits._folded(place)
            if place and (_CODEX in place.parts or any(
                    hard_limits._inside(place, each) for each in own)):
                raise CannotRead(
                    "it changes a file that says which hooks and settings a "
                    "session of this team starts with: leave that to the "
                    "person who runs the team")
    return found


# ------------------------------------------------------------ the answer


def answer(said: HookAnswer) -> HookAnswer:
    """The guard's answer as Codex takes one: nothing, or exit 2 with the
    reason. Codex runs a call that a hook would ask about, so an "ask" is a
    no, with what a person can do."""
    if not said.out.strip():
        return HookAnswer()
    verdict = json.loads(said.out)["hookSpecificOutput"]
    why = verdict["permissionDecisionReason"]
    if verdict["permissionDecision"] == "ask":
        why += NOBODY_ASKED
    return HookAnswer(code=2, err=why.removesuffix("."))  # Codex adds one


GUARD = Guard(calls=calls, answer=answer)


def _guard(team: Path) -> Guard:
    """The hook's own: with the files of *team* that stay as they are."""
    return replace(GUARD, calls=lambda raw: kept(calls(raw), team))


def guard_seen(team: Path, env: Mapping[str, str]) -> bool:
    """Whether the hook ran in the session whose shell has *env*: the
    command that asks went through it first."""
    return hook.seen(team, env.get("CODEX_SESSION_ID"))


# -------------------------------------------------------------- the hook


def command(team: Path) -> str:
    """The guard's program, as a shell command."""
    return shlex.join([sys.executable, "-I", str(Path(__file__).resolve()),
                       "--team-dir", str(team)])


def line(guard: str) -> str:
    """What Codex runs: *guard*, and exit 2 with words however it ends but
    well. In ``/bin/sh``, whatever the user's shell is."""
    return shlex.join(["/bin/sh", "-c",
                       f"{guard} || {{ [ $? = 2 ] || echo "
                       f"{shlex.quote(BROKEN)} >&2; exit 2; }}"])


def _hash(run: str) -> str:
    """How Codex names this hook when it is trusted: any change of it, its
    time limit too, is another hook."""
    known = {"event_name": "pre_tool_use", "hooks": [{
        "async": False, "command": run, "timeout": TIMEOUT_S,
        "type": "command"}]}
    return "sha256:" + hashlib.sha256(json.dumps(
        known, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False).encode()).hexdigest()


def flags(team: Path, wrap: Callable[[str], str] = str) -> list[str]:
    """The words that put the guard, and nothing else, before each call of
    ``codex exec``. *wrap* is the vendor test's."""
    run = line(wrap(command(team)))
    return ["--ignore-user-config", "--enable", "hooks",
            "-c", f'hooks.PreToolUse=[{{hooks=[{{type="command",'
                  f"command={_toml_string(run)},timeout={TIMEOUT_S}}}]}}]",
            "-c", f"hooks.state={{{_toml_string(KEY)}={{enabled=true,"
                  f'trusted_hash="{_hash(run)}"}}}}', *OFF]


def main(argv: list[str]) -> int:
    if "--team-dir" not in argv:
        raise ValueError("the hook needs --team-dir")
    team = hard_limits.team_root(argv, {})
    with open(os.devnull, "w") as nowhere:
        faulthandler.dump_traceback_later(STUCK_S, exit=True, file=nowhere)
        try:
            said = hook.judged(_guard(team), sys.stdin.buffer.read,
                               lambda raw: team)
        finally:
            faulthandler.cancel_dump_traceback_later()
    sys.stderr.write(said.err)
    return said.code


if __name__ == "__main__":  # pragma: no cover (a test runs it as a program)
    sys.exit(main(sys.argv[1:]))
