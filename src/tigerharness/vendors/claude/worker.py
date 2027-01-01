"""The team's worker server (goal #2; the team's ``knowledge/workers-plan.md``,
sections 3.1 to 3.3 and 3.6).

A worker is a Remote Control session that works the team's journal tasks
in place of a ``claude -p`` drive. The Operator opens one in the Claude
app, in the team's worker server: one more always-on systemd user unit per
team, ``claude-worker-<team>.service``, beside the Operator's own
``claude-rc-<team>``, serving its own folder, ``<team>/.worker/<Team>-worker``
(the app lists a server by its folder's last name, so that name says whose
worker it is). A server
takes no ``--strict-mcp-config``, ``--tools``, ``--agents`` or
``--append-system-prompt``, so everything that holds a drive in comes from
one settings file (``--settings``, read once at the server's start) and
from the files ``prepare`` writes into that folder.

``tigerharness worker``:

- ``install`` writes, enables and starts the unit (by hand only: nothing
  installs it by itself until the plan's T8); it refuses a second server
  for the folder;
- ``show`` prints the unit ``install`` would write;
- ``remove`` stops, disables and deletes it, and refuses from inside it,
  as ``dismiss`` does;
- ``prepare`` is the unit's ``ExecStartPre``: before every start of the
  server (:func:`prepare`);
- ``serve`` is its ``ExecStart``: it enters the worker folder and becomes
  the server (:func:`serve`);
- ``wait`` is run by a worker session, in the background, to wait for a
  due task (:mod:`tigerharness.worker_wait`);
- ``take`` and ``done``, run by that session, claim the task it was named
  and hand it back once the task's helper returned
  (:mod:`tigerharness.worker_take`), ending what the task left behind;
- ``end`` ends the session that holds a task (:mod:`tigerharness.worker_end`:
  ``journal stop --now``, ``abort --now`` and the check's hard stop use it).

**The settings** (:func:`worker_settings`): exactly a drive's
(:func:`tigerharness.guard_check.drive_settings`: the hard-limits guard,
the agent check, the web check, ``disableAllHooks`` false, connectors off,
other sessions' messages refused, the ``env`` blanks and the deny list)
plus the worker's own additions, all from this one function:

- more denies, :data:`WORKER_DENY`: what reaches past the session (the
  account, other sessions, claude.ai), the tools that wait for a tap on
  the Operator's phone, and the tools a drive was allowed only because
  its session ends with its turn (:data:`WORKER_TOOLS` reviews every tool
  a drive may have again, for a session that lives for days);
- MCP off (``enableAllProjectMcpServers`` false, ``allowedMcpServers``
  empty), and a ``PreToolUse`` hook that refuses every ``mcp__`` call, the
  second lock should a deny ever miss one (T1 found the ``claude-artifacts``
  server in chats the Operator opened, kept out by no key but its deny);
- the stop check, by absolute path into the installed package, as a
  drive's settings give the guard;
- the drive rule and the worker's own words as ``SessionStart`` and
  ``SubagentStart`` hook text (:mod:`tigerharness.worker_hook`), and its
  report hook, which gives the waiting session fixed words in place of a
  helper's answer (``PostToolUse`` on ``Agent|Task``; what the helper hands
  back in auto mode, :func:`tigerharness.web_check.handed_back`);
- a ``Stop`` hook that tells a waiting session, once a turn, when it ends
  its turn with no wait running (:mod:`tigerharness.worker_stop`);
- auto-compact on, set explicitly, at :data:`AUTO_COMPACT_WINDOW`, and the
  team's ``autoMemoryDirectory`` (its ``.claude/settings.local.json`` does not
  load in the worker folder);
- ``env``: the worker marker and the team's journal.

The team root reaches the guard, the agent check and the stop check as
``--team-dir <team>`` on their commands (the plan's T3), never from
``CLAUDE_PROJECT_DIR``, which in a worker is its own folder (T1); and every
check that asks "does this run by itself?" reads the worker's marker as
it does a drive's (:mod:`tigerharness.markers`). No worker server is
installed by itself before the plan's T8 (T6 installs Shohoku's by
hand).

**The folder** (:func:`worker_dir`) holds exactly what ``prepare`` writes
(:data:`WRITTEN`): ``CLAUDE.md``, the team's ``AGENTS.md`` with the team
lessons put in place of their ``@`` line (Claude Code does not follow that
import from a subfolder: T1); the two agent files, ``web-reader`` and
``worker-task``; a ``.gitignore`` that ignores the folder; and one link,
``.claude/agent-memory``, to the team's notebooks. Claude Code loads files
from the folder into every later session (settings, ``CLAUDE.local.md``,
``.mcp.json``, skills, commands, agents), and from the folders above it, so
anything else there or in ``.worker`` keeps the server down. Empty folders
do not: nothing loads from them.

**The old folder.** A server installed before 2026-12-25 serves ``.worker``
itself. The code goes live under a running server, so everything here goes
by the folder the team's installed unit names (:func:`folder_names`): the
old one until ``worker install`` moves the unit to the new one
(:func:`install`). The next start's ``prepare`` then takes the old files out
of ``.worker``, which would load into every worker below it
(:func:`clear_old_layout`).

Measured on Claude Code 2.1.346 (T2, a fake model): a persona helper
started from the worker folder gets its notebook at
``.claude/agent-memory/<Name>/`` there, and with that folder a link to
the team's, its writes land in the team's notebook; but its ``MEMORY.md``
is not loaded through the link, so the ``SubagentStart`` text names it.

**How it writes.** The settings folder, ``.worker`` and the folders in it can
all be written by a worker or a drive (they run as the Operator's user).
So every folder is opened once, from a trusted root and one name at a time
with ``O_NOFOLLOW`` (a link anywhere on the way is refused, never
followed), and every file is written whole as a new file in that folder
and renamed over its name: a link at the file or a second name (a hard
link) is replaced, and what it pointed to is left as it was. Sources (the
team's ``AGENTS.md`` and team lessons) are read the same way, and only as
regular files with one name, at most :data:`SOURCE_MAX` bytes: a FIFO
would hang the start, a link would copy any file into every worker.
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import json
import logging
import math
import os
import secrets
import shlex
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Iterator

from tigerharness import layout, markers
from tigerharness import systemd as sd
from tigerharness._logging import ALSO_PRINTED

from . import remote_control as rc
from .guard_check import DRIVE_DENY

log = logging.getLogger("tigerharness.vendors.claude.worker")

UNIT_PREFIX = "claude-worker-"
#: Set in the unit and in the settings' ``env``: every worker session has it
#: (:mod:`tigerharness.markers`, which reads it with the drive's).
INSIDE_ENV = markers.WORKER_ENV
#: Claude Code's switch that runs every helper in the background and stops
#: offering ``run_in_background``, a value the model passes then counting as
#: unset (2.1.346's own text): it would undo the agent check's rule that a
#: worker's helpers run in the foreground. The server starts without it
#: (:func:`unset_names`), and the settings set it to ``""``, off, over
#: anything a session set for later units.
FORKED_HELPERS_ENV = "CLAUDE_CODE_FORK_SUBAGENT"
#: Claude Code's switch for agent teams (2.1.346 holds it: a team's
#: teammates run on their own, beside the session, and would outlive its
#: task as a background helper would; Akagi's review of T3, L2). Unset and
#: turned off as :data:`FORKED_HELPERS_ENV` is.
AGENT_TEAMS_ENV = "CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS"
#: How full a worker's conversation gets, in tokens, before Claude Code
#: compacts it (it starts some 33,000 before that). An open worker drops
#: nothing by itself and reads all of it at each wake-up: one had 41,000 just
#: opened and 367,000 five days later, and Claude Code's own size is about
#: 400,000 on today's large models. Not 100,000: a helper gets the size of the
#: session that started it and can only lower it, so this one holds for the
#: helpers that do the work too, and of 520 of those 255 went past 100,000
#: tokens, 71 past 200,000.
AUTO_COMPACT_WINDOW = 200_000
#: The variable that sets it, not the settings key ``autoCompactWindow``: by
#: Claude Code's pages (model-config, "Set the auto-compact window") it goes
#: before a size saved or typed with ``/autocompact``, the flag and the key,
#: and the same variable in a person's shell would go before the key. In the
#: worker's settings it replaces that one, and the one in their own settings.
AUTO_COMPACT_ENV = "CLAUDE_CODE_AUTO_COMPACT_WINDOW"
#: What else a person may have set for their own sessions that would undo it:
#: a share of the size to compact at (a low one leaves no room to work), and
#: the two switches that turn compaction off. The worker server starts without
#: them (:func:`unset_names`), since ``DISABLE_COMPACT`` in a settings file can
#: only turn compaction off since 2.1.311, not on again; and the settings set
#: them to ``""``, over those in the person's own settings. (Whether that
#: still undoes a ``DISABLE_COMPACT`` there is not measured.)
COMPACT_BLANKS = ("CLAUDE_AUTOCOMPACT_PCT_OVERRIDE", "DISABLE_AUTO_COMPACT",
                  "DISABLE_COMPACT")
#: Journal commands in a worker find the team's journal through it
#: (:mod:`tigerharness.journal.paths`), from its folder.
JOURNAL_ENV = "TIGERHARNESS_JOURNAL_DIR"
#: The folder in the team root that holds the worker folder
#: (:func:`worker_dir`): the guard refuses an edit anywhere in it
#: (``hard_limits.WORKER_FOLDER``).
FOLDER = ".worker"
#: The worker's first message, the look's prompt (blocked by its hook).
LOOK_PROMPT = "work"
#: Each look's deadline and both looks' (a second when tools are turned
#: off); the unit gives ``prepare`` :data:`START_TIMEOUT` in all.
LOOK_S = 90.0
LOOKS_S = 150.0
START_TIMEOUT = "5min"
#: The most bytes of one source of the worker's ``CLAUDE.md`` (the team lessons
#: are kept under 12,000 characters).
SOURCE_MAX = 256 * 1024
#: The most entries ``prepare`` looks at in ``.worker``, and the most
#: folders deep (its own files are three deep).
ENTRIES_MAX = 1000
DEPTH_MAX = 16
#: How long ``prepare`` waits for the Operator's note to go.
NOTE_WAIT_S = 20.0
#: The team's bootstrap, and the one import put in place of its line.
BOOTSTRAP = "AGENTS.md"
IMPORTS = ("knowledge/team-lessons.md",)
#: The link to the team's notebooks, and where it points, from the team root.
NOTEBOOKS = layout.NOTEBOOKS
#: The files ``prepare`` writes into the worker folder, beside the link;
#: nothing else may be there.
WRITTEN = (".gitignore", "CLAUDE.md", ".claude/agents/web-reader.md",
           ".claude/agents/worker-task.md")
#: The settings file and the copy kept beside it (the check compares the
#: file with the copy: plan 3.3), the binary record, and the told-once
#: record.
SETTINGS = "settings.json"
PREPARED = "prepared-settings.json"
BINARY = "claude.json"
#: The folder beside them that keeps a copy of each file of
#: :data:`WRITTEN` as ``prepare`` last wrote it, under its last name (the
#: names are unique): ``worker take`` compares the worker folder with
#: these, never with a fresh render, so an edit of the team lessons is no
#: tampering (plan 3.2), and the plan's T5 writes them back from here.
COPIES = "prepared-folder"
#: The most of the binary record :func:`serve` reads.
BINARY_MAX = 16 * 1024
TOLD = "told.json"
#: A trouble is told again after this long while it lasts, as a drive's
#: (a record written ahead, or dated ahead, silences it a day at most);
#: the record keeps the last few troubles, at most this many bytes.
TOLD_AGAIN_S = 24 * 3600.0
TOLD_KEYS_MAX = 16
TOLD_MAX = 8192
#: The most files ``prepare`` reads in the unit's drop-in folder.
DROPINS_MAX = 64

#: What a worker is denied beyond a drive's
#: (:data:`~tigerharness.guard_check.DRIVE_DENY`), each with why.
#: Remote Control gives its sessions tools a ``claude -p`` drive never
#: has (T1 measured those of chats the Operator opened); and a worker's
#: session waits for days between tasks, where a drive's ended with its
#: one task.
WORKER_DENY = (
    # Reach past the session: notices and files to the Operator's apps,
    # Chrome (a project's session follows this computer's /chrome), the
    # account's bridge (``send_message``, ``create_session``,
    # ``create_trigger``), claude.ai artifacts (publishes pages: T1), and
    # other sessions or a claude.ai project (T1: W1).
    "ReadNotifications", "SendUserFile", "mcp__claude-in-chrome__*",
    "mcp__claude-code-remote", "mcp__claude-code-remote__*",
    "mcp__claude-artifacts", "mcp__claude-artifacts__*",
    # The same, built in: a chat opened from the web app is offered the
    # first three (2026-12-25; one opened on the phone is not), and 2.1.346
    # names the fourth beside them.
    "Artifact", "ArtifactComments", "ArtifactData", "ArtifactCheck",
    "SendToProject", "SendToProjectContext", "FetchInboxMessage",
    # Wait for a tap on the phone, holding a claimed task: a worker asks
    # through `journal release --state needs_input`. Plan mode's way out
    # is such a tap (W15).
    "AskUserQuestion", "ExitPlanMode", "EnterPlanMode",
    # Allowed a drive only because its session ends with its turn (W5):
    # a wake-up later with a prompt the model chose and no task claimed;
    # a command's output reaching the session after its task; a move of
    # the waiting session into a worktree, for every later task.
    "ScheduleWakeup", "Monitor", "EnterWorktree", "ExitWorktree",
)
#: Every tool a worker may be offered, reviewed for a session that lives
#: for days and takes one task after another (plan 3.3, W4 to W6): each
#: tool a drive may have (:data:`~tigerharness.guard_check.DRIVE_TOOLS`)
#: is here or in :data:`WORKER_DENY`, and the names only Remote Control
#: sessions are offered (T1) are here or denied. The first wait's
#: ``--tools`` belt (T4a) judges by this list.
WORKER_TOOLS = {
    "Bash": "the shell; the guard sees every call, and refuses a "
            "helper's background command (T3); `worker done` ends what a "
            "task left running (T4c)",
    "Read": "reads a file; the guard sees every call",
    "Edit": "edits a file; the guard sees every call",
    "Write": "writes a file; the guard sees every call",
    "NotebookEdit": "edits a notebook file; the guard sees every call",
    "Task": "starts a helper, kept on this computer by the agent check, "
            "and in the foreground in a worker (T3): a task's helper "
            "returns before the next task",
    "Agent": "the helper tool's other name (Remote Control's, and the "
             "model's)",
    "Skill": "loads one of the team's skills into this session",
    "ToolSearch": "loads the description of another tool of this list",
    "TaskStop": "stops a background command or helper of this session "
                "only",
    "McpTaskCheck": "reads how a task of an MCP server is going; no "
                    "server starts in a worker, and every mcp__ call is "
                    "refused",
    "CronList": "lists scheduled jobs; making or deleting one is denied",
    "ReportFindings": "hands a review's findings to this session's output",
    "WebSearch": "a web search; the web check keeps it to the web reader",
    "WebFetch": "reads a page; the web check keeps it to the web reader",
    "MarkChapter": "marks a point in this session's own transcript for "
                   "the app's view (Remote Control only, T1); it reaches "
                   "nothing outside the session",
    "SubagentHandback": "a helper hands its final report back to the "
                        "session that started it (Claude Code's tools "
                        "reference: given to helpers in auto mode, even "
                        "when denied; T1 saw it in a Remote Control chat); "
                        "it reaches nothing outside the session, and a "
                        "task's reaches the waiting session as fixed words "
                        "(the web check)",
}
#: The deny a look judges a worker by: a drive's and the worker's own.
#: (Claude Code's own web helper, :data:`~tigerharness.guard_check.WEB_DENY`,
#: is denied by its agent name, never offered as a tool.)
LOOK_DENY = (*DRIVE_DENY, *WORKER_DENY)

#: The ``PreToolUse`` hook that refuses every ``mcp__`` call (exit 2), in
#: fixed words. A shell line: it needs nothing to start.
MCP_REFUSAL = ("echo 'refused: a worker calls no MCP tool (mcp__); that "
               "refusal is how workers work, not an error to get around.' "
               ">&2; exit 2")

Runner = sd.Runner


# ------------------------------------------------------------------ names


def main_chat(team_dir: Path) -> str:
    """Whom the Operator tells about a worker: the team's default persona,
    by name, or "your main chat". A drive can write the roster, so only a
    name of a plain shape is said."""
    from tigerharness.init import team_default_persona

    try:
        name = team_default_persona(Path(team_dir)) or ""
    except Exception as exc:  # a message must go out whatever the roster is
        log.warning("worker: the roster cannot be read for a message: %s",
                    type(exc).__name__)
        name = ""
    return name if name.isalpha() and len(name) <= 30 else "your main chat"


def unit_name(team_dir: Path) -> str:
    return f"{UNIT_PREFIX}{sd.unit_slug(team_dir)}.service"


def own_name(team_dir: Path) -> str:
    """The worker folder's name in :data:`FOLDER`, and so the server's in
    the Claude app, which lists it by that name: ``Shohoku-worker``."""
    return f"{team_dir.name}-worker"


def new_dir(team_dir: Path) -> Path:
    """The folder ``install`` has the server serve."""
    return team_dir / FOLDER / own_name(team_dir)


def folder_names(team_dir: Path) -> tuple[str, ...]:
    """The worker folder's names, from the team root: :func:`new_dir`'s; or
    :data:`FOLDER` alone while the team's installed unit still names that
    old folder (module docstring)."""
    unit = sd.default_unit_dir() / unit_name(team_dir)
    if _named_folder(unit) == str(team_dir / FOLDER):
        return (FOLDER,)
    return (FOLDER, own_name(team_dir))


def worker_dir(team_dir: Path) -> Path:
    """The folder the team's worker server serves, or will."""
    return team_dir.joinpath(*folder_names(team_dir))


def team_above(folder: Path) -> Path:
    """The team root of the worker folder *folder*, where a worker's
    commands start, in either layout; any other folder is given back."""
    for above in (folder, folder.parent):
        if above.name == FOLDER:
            return above.parent
    return folder


def config_dir(team_dir: Path, home: Path | None = None) -> Path:
    """Where ``prepare`` keeps the settings file, its copy and the binary
    record: outside the team, so no team file names them."""
    return ((home or Path.home()) / ".config" / "tigerharness" / "workers"
            / sd.unit_slug(team_dir))


def settings_path(team_dir: Path, home: Path | None = None) -> Path:
    return config_dir(team_dir, home) / SETTINGS


def state_dir(team_dir: Path, home: Path | None = None) -> Path:
    """The worker's own state, outside every write zone (plan 3.2)."""
    return ((home or Path.home()) / ".local" / "state" / "tigerharness"
            / "workers" / sd.unit_slug(team_dir))


# --------------------------------------------------------------- settings


def _python_command(module_file: str, *args: str) -> str:
    """A hook command: this interpreter, ``-I``, the package's own file
    *module_file* and *args*, quoted for the shell a hook runs in. Each is
    named at the top of the package, where a moved one left a small file:
    an undone update takes the new file away under a running server (ADR
    0019, section 6)."""
    here = Path(__file__).resolve().parents[2] / module_file
    return " ".join(shlex.quote(part) for part in (
        sys.executable, "-I", str(here), *args))


def stop_check_command(team_dir: Path) -> str:
    return _python_command("stop_check.py", "--team-dir", str(team_dir))


def stop_command(team_dir: Path) -> str:
    """The ``Stop`` hook's command. ``|| true``: a hook file that is gone or
    broken lets the turn end (:mod:`tigerharness.worker_stop`)."""
    return _python_command("worker_stop.py", str(team_dir)) + " || true"


def hook_text_command(event: str, team_dir: Path) -> str:
    return _python_command("worker_hook.py", event, str(team_dir),
                           str(worker_dir(team_dir)))


def auto_memory(team_dir: Path) -> str | None:
    """The team's ``autoMemoryDirectory``, from its
    ``.claude/settings.local.json``, when it is a plain absolute path
    inside the team and outside ``.worker`` (a worker's memory
    written there would keep the server down at its next start); else
    None (logged). The file is read the safe way (:func:`_read_at`): a
    drive can write it; and the path is walked the same way, so a link on
    it (into ``.worker`` say) leaves it out too."""
    try:
        with _opened(team_dir) as team:
            data = _read_at(team, ".claude/settings.local.json", SOURCE_MAX)
    except FileNotFoundError:
        return None
    except (_Refused, OSError) as exc:
        log.warning("worker: the team's settings.local.json is not read: %s",
                    _said(exc))
        return None
    try:
        value = json.loads(data.decode("utf-8")).get("autoMemoryDirectory")
    except (ValueError, AttributeError):
        log.warning("worker: the team's settings.local.json is not a JSON "
                    "object")
        return None
    if value is None:
        return None
    root = str(team_dir).rstrip("/") + "/"
    own = str(team_dir / FOLDER) + "/"
    if not (isinstance(value, str) and value.startswith(root)
            and not (value.rstrip("/") + "/").startswith(own)
            and value.isprintable() and len(value) <= 4096
            and ".." not in Path(value).parts
            and os.path.normpath(value) == value.rstrip("/")):
        log.warning("worker: the team's autoMemoryDirectory is not a plain "
                    "path inside the team; the worker goes without it")
        return None
    try:
        with _opened(team_dir, *Path(value).relative_to(team_dir).parts):
            pass
    except FileNotFoundError:
        pass  # not made yet: Claude Code makes it
    except (_Refused, OSError) as exc:
        log.warning("worker: the team's autoMemoryDirectory cannot be walked "
                    "to without a link (%s); the worker goes without it",
                    _said(exc))
        return None
    return value


def worker_settings(team_dir: Path) -> str:
    """The worker server's settings JSON for the team root *team_dir*: a
    drive's plus the worker's additions (module docstring). The one
    source of both: a test holds every key of a drive's to its value."""
    from .guard_check import drive_settings

    team_dir = Path(team_dir)
    settings = json.loads(drive_settings(team_dir))
    settings["permissions"]["deny"].extend(WORKER_DENY)
    settings["enableAllProjectMcpServers"] = False
    settings["allowedMcpServers"] = []
    settings["autoCompactEnabled"] = True
    memory = auto_memory(team_dir)
    if memory:
        settings["autoMemoryDirectory"] = memory
    settings["env"].update({INSIDE_ENV: unit_name(team_dir),
                            JOURNAL_ENV: str(team_dir / "journal"),
                            FORKED_HELPERS_ENV: "", AGENT_TEAMS_ENV: "",
                            AUTO_COMPACT_ENV: str(AUTO_COMPACT_WINDOW),
                            **dict.fromkeys(COMPACT_BLANKS, "")})
    hooks = settings["hooks"]
    hooks["PreToolUse"].append({"matcher": "mcp__.*", "hooks": [
        {"type": "command", "command": MCP_REFUSAL}]})
    hooks["PostToolUse"].append({"matcher": "*", "hooks": [
        {"type": "command", "command": stop_check_command(team_dir)}]})
    hooks["PostToolUse"].append({"matcher": "Agent|Task", "hooks": [
        {"type": "command", "command": hook_text_command("report", team_dir)}]})
    hooks.setdefault("SessionStart", []).append({"hooks": [
        {"type": "command",
         "command": hook_text_command("session-start", team_dir)}]})
    hooks["SubagentStart"].append({"hooks": [
        {"type": "command",
         "command": hook_text_command("subagent-start", team_dir)}]})
    hooks.setdefault("Stop", []).append({"hooks": [
        {"type": "command", "command": stop_command(team_dir),
         "timeout": 30}]})
    return json.dumps(settings)


def look_argv(claude_bin: Path, settings: str) -> list[str]:
    """The command the tool look starts (:func:`tigerharness.tool_check.check`):
    the settings as JSON on the command line, which the look reads and
    turns tools off in, and ``--strict-mcp-config`` as a drive's command
    has it, so no ``.mcp.json`` starts a server during the look."""
    return [str(claude_bin), "--settings", settings, "--strict-mcp-config",
            "-p", "--permission-mode", "bypassPermissions", LOOK_PROMPT]


# ------------------------------------------------------- the worker folder


WEB_READER = """\
---
name: web-reader
description: {description}
tools: {tools}
---
{prompt}

One more tool may be offered to you, {handback}, and the check lets it \
through. When it is, call it once, as your last step, with your whole \
report as its message: only that reaches the drive then, not the text you \
end with.
"""

WORKER_TASK = """\
---
name: worker-task
description: "Works one journal task for this team's worker, as a drive's session would. Started only by the waiting worker session, with the prompt the worker skill gives."
---
You work one journal task for this team's worker, as a drive's session \
would: do what your prompt says, with the drive-journal skill, until the \
task is done, blocked or needs the Operator, and release it. Work as the \
task's persona. Start your own helpers (reviews, the web reader, persona \
passes) in the foreground and wait for them: every Agent call here must \
say `run_in_background: false`, and a check refuses one that leaves it out \
or says true. Start no command in the background either. Those refusals \
are how workers work, not errors to get around. Never run a `tigerharness \
worker` command: the waiting session does that once you have returned.
"""


def web_reader_file() -> str:
    """The web reader as an agent file, from :mod:`tigerharness.web_check`:
    a server takes no ``--agents``. The web check holds an agent of that
    name to the web tools (and the one that hands its report back), and
    every other agent off them, so an edited file gives it nothing more.
    Its prompt says one thing more than a drive's reader's: how it reports
    in a Remote Control chat (:data:`~tigerharness.web_check.HANDBACK`,
    which Claude Code offers in auto mode whatever ``tools`` lists)."""
    from . import web_check

    return WEB_READER.format(description=json.dumps(web_check.DESCRIPTION),
                             tools=", ".join(web_check.WEB_TOOLS),
                             prompt=web_check.PROMPT,
                             handback=web_check.HANDBACK)


def bootstrap(team_dir: Path) -> str:
    """The worker folder's ``CLAUDE.md``: the team's :data:`BOOTSTRAP` with the first
    line that imports one of :data:`IMPORTS` replaced by that file's
    text, under a first line that says so; a later line for the same
    import is dropped, so the text is at most one :data:`SOURCE_MAX` per
    source, however the bootstrap is edited. Only those: any other ``@``
    line stays as it is (Claude Code does not follow it here either), so
    no edit of the bootstrap can copy another team file, a secret say,
    into every worker. Raises :class:`_Refused` for a source that is not
    a regular file with one name of at most :data:`SOURCE_MAX` bytes of
    UTF-8, or that is missing."""
    with _opened(team_dir) as team:
        text = _source(team, BOOTSTRAP)
        lines = []
        done: set[str] = set()
        for line in text.splitlines(keepends=True):
            name = line.strip().removeprefix("@")
            if line.strip().startswith("@") and name in IMPORTS:
                if name not in done:
                    done.add(name)
                    lines.append(_source(team, name).rstrip("\n") + "\n")
            else:
                lines.append(line)
    head = (f"<!-- Written by `tigerharness worker prepare` from {BOOTSTRAP} "
            f"and {', '.join(IMPORTS)} (put in place of its import line, "
            f"which Claude Code does not follow in this folder). Do not edit "
            f"it: the worker writes it anew. -->\n\n")
    return head + "".join(lines)


def _source(team: int, name: str) -> str:
    try:
        return _read_at(team, name, SOURCE_MAX).decode("utf-8")
    except FileNotFoundError:
        raise _Refused(f"the team's {name} is missing") from None
    except UnicodeDecodeError:
        raise _Refused(f"the team's {name} is not text") from None
    except _Refused as exc:
        raise _Refused(f"the team's {name} {exc}") from None


def _own_prefix(team_dir: Path) -> str:
    """Where the worker folder is in :data:`FOLDER`, as a prefix of the
    paths in that: ``Shohoku-worker/``, or "" for the old folder."""
    return "".join(f"{name}/" for name in folder_names(team_dir)[1:])


def planted(team_dir: Path, top: int) -> list[str]:
    """What is in :data:`FOLDER` (open as *top*) that ``prepare`` does not
    write, as paths inside it: a file or link off :data:`WRITTEN` in the
    worker folder or anywhere outside it (Claude Code loads from the
    folders above a session's too), one of those names that is not a
    regular file, and the notebook link when it is not exactly ours. Empty
    folders are not
    listed: nothing loads from one. More than :data:`ENTRIES_MAX` entries,
    or folders more than :data:`DEPTH_MAX` deep, are a find of their own.
    A temp file ``prepare`` left when it was killed while writing
    (:func:`_write_at`: a regular file of that name, beside one of its
    files) is deleted, not listed."""
    found: list[str] = []
    seen = [0]
    link = str(team_dir / NOTEBOOKS)
    own = _own_prefix(team_dir)
    written = {own + name for name in WRITTEN}

    def walk(fd: int, where: str, depth: int) -> None:
        if depth > DEPTH_MAX:
            raise _Refused(f"it holds folders more than {DEPTH_MAX} deep")
        with os.scandir(fd) as entries:
            listed = sorted(entries, key=lambda e: e.name)
        for entry in listed:
            seen[0] += 1
            if seen[0] > ENTRIES_MAX:
                raise _Refused(f"it holds more than {ENTRIES_MAX} entries")
            path = f"{where}{entry.name}"
            if entry.is_symlink():
                if (path != own + NOTEBOOKS
                        or os.readlink(entry.name, dir_fd=fd) != link):
                    found.append(path)
            elif entry.is_dir(follow_symlinks=False):
                try:
                    sub = _open_dir(fd, entry.name)
                except _Refused:  # its message would hold the name
                    raise _Refused("a folder in it changed while it was "
                                   "looked through") from None
                try:
                    walk(sub, path + "/", depth + 1)
                finally:
                    os.close(sub)
            elif path in written and entry.is_file(follow_symlinks=False):
                pass
            elif _left_by_prepare(where, entry.name, written) and entry.is_file(
                    follow_symlinks=False):
                os.unlink(entry.name, dir_fd=fd)
            else:
                found.append(path)

    walk(top, "", 0)
    return found


def loadable(path: str) -> bool:
    """Whether Claude Code may load the file at *path* in :data:`FOLDER`
    into a session (plan 3.2): anything under a ``.claude/``
    folder, a ``CLAUDE*.md`` or a ``.mcp.json``, in any folder (Claude
    Code loads a subfolder's ``.claude/skills`` once a file beside it is
    read, and keeps it for every later helper: Sakuragi measured, T4b
    attack 1). (A link is loadable wherever it is: :func:`folder_problem`
    judges links on their own.)"""
    parts = path.split("/")
    name = parts[-1]
    return (".claude" in parts or name == ".mcp.json"
            or (name.upper().startswith("CLAUDE")
                and name.lower().endswith(".md")))


#: The most bytes of one file of :data:`WRITTEN`, or of its copy:
#: ``CLAUDE.md`` holds two sources of at most :data:`SOURCE_MAX` each.
COPY_MAX = 3 * SOURCE_MAX
#: :func:`folder_problem`'s answers, in fixed words.
FOLDER_DIFFERS = ("a file in the worker folder that Claude Code loads differs "
                  "from what `worker prepare` wrote, or is one it did not "
                  "write")
FOLDER_UNREAD = "the worker folder cannot be looked through"
COPIES_UNREAD = ("the copies of the worker folder's files that `worker "
                 "prepare` keeps cannot be read")


def folder_problem(team_dir: Path, home: Path | None = None) -> str:
    """Why the worker folder is not as ``prepare`` left it, in fixed
    words, or "": every loadable name in :data:`FOLDER`, which holds it
    (:func:`loadable`, or a link), is one of :data:`WRITTEN` with the very
    bytes of its copy (:data:`COPIES`), or the notebook link as ``prepare`` makes it; and
    none of the loadable ones of :data:`WRITTEN` is missing. Compared with
    the copies, never with a fresh render: a source that moved on is no
    tampering (plan 3.2). Read only: nothing is deleted or written, no
    link is followed, every file is read as :func:`_read_at` reads, and
    the walk is bounded as :func:`planted`'s. Anything that cannot be
    looked at counts as a difference (fail closed); the names are never
    said, only logged by how many."""
    team_dir = Path(team_dir)
    home = home or Path.home()
    wanted = [name for name in WRITTEN if loadable(name)]
    try:
        copies = _copies(team_dir, home, wanted)
    except (OSError, _Refused, ValueError) as exc:
        log.warning("worker: the folder copies cannot be read (%s)",
                    _said(exc))
        return COPIES_UNREAD
    try:
        with _opened(team_dir, FOLDER) as fd:
            odd = _differences(team_dir, fd, copies)
    except (OSError, _Refused) as exc:
        log.warning("worker: the worker folder cannot be looked through "
                    "(%s)", _said(exc))
        return FOLDER_UNREAD
    if odd:
        log.warning("worker: %d loadable name(s) in %s differ from what "
                    "prepare wrote, or are extra", odd, worker_dir(team_dir))
        return FOLDER_DIFFERS
    return ""


def _copies(team_dir: Path, home: Path,
            names: Iterable[str]) -> dict[str, bytes]:
    """``prepare``'s copies (:data:`COPIES`) of *names*, which are of
    :data:`WRITTEN`; raises when one cannot be read."""
    folders = config_dir(team_dir, home).relative_to(home).parts
    with _opened(home.resolve(), *folders, COPIES) as folder:
        return {name: _read_at(folder, name.rpartition("/")[2], COPY_MAX)
                for name in names}


def _differences(team_dir: Path, top: int,
                 copies: dict[str, bytes]) -> int:
    """How many loadable names in :data:`FOLDER` (open as *top*) are extra
    or differ from *copies* (by their names in the worker folder), the
    missing ones of *copies* counted too (:func:`folder_problem`). Raises
    :class:`_Refused` past :data:`ENTRIES_MAX` entries or
    :data:`DEPTH_MAX` folders."""
    odd = 0
    seen = [0]
    found: set[str] = set()
    link = str(team_dir / NOTEBOOKS)
    own = _own_prefix(team_dir)
    copies = {own + name: data for name, data in copies.items()}

    def walk(fd: int, where: str, depth: int) -> None:
        nonlocal odd
        if depth > DEPTH_MAX:
            raise _Refused(f"it holds folders more than {DEPTH_MAX} deep")
        with os.scandir(fd) as entries:
            listed = sorted(entries, key=lambda e: e.name)
        for entry in listed:
            seen[0] += 1
            if seen[0] > ENTRIES_MAX:
                raise _Refused(f"it holds more than {ENTRIES_MAX} entries")
            path = f"{where}{entry.name}"
            if entry.is_symlink():
                if (path != own + NOTEBOOKS
                        or os.readlink(entry.name, dir_fd=fd) != link):
                    odd += 1
            elif entry.is_dir(follow_symlinks=False):
                try:
                    sub = _open_dir(fd, entry.name)
                except (FileNotFoundError, _Refused):
                    # Swapped or gone since it was listed: a difference,
                    # never said by its name, which anyone who can write
                    # in the folder picks (Sakuragi, T4b attack 2).
                    odd += 1
                    continue
                try:
                    walk(sub, path + "/", depth + 1)
                finally:
                    os.close(sub)
            elif path in copies:
                found.add(path)
                try:
                    same = _read_at(fd, entry.name, COPY_MAX) == copies[path]
                except (FileNotFoundError, _Refused):
                    same = False
                odd += not same
            elif loadable(path):
                odd += 1

    walk(top, "", 0)
    return odd + len(set(copies) - found)


def _left_by_prepare(where: str, name: str, written: set[str]) -> bool:
    """Whether *name* in the folder *where* is :func:`_write_at`'s temp
    name for one of the paths *written*: ``.<name>.<16 hex digits>.tmp``."""
    stem, dot, tail = name.removesuffix(".tmp").rpartition(".")
    return (name.endswith(".tmp") and name.startswith(".") and bool(dot)
            and len(tail) == 16 and all(c in "0123456789abcdef" for c in tail)
            and f"{where}{stem[1:]}" in written)


# ------------------------------------------------------------- safe files


class _Refused(Exception):
    """A folder or file is not what it must be; the message says how, in
    fixed words."""


def _open_dir(parent: int, name: str, *, make: bool = False) -> int:
    """The folder *name* in *parent*, opened without following a link;
    made (mode 700) when missing and *make*. Raises :class:`_Refused` for a
    link or anything else that is not a folder, FileNotFoundError for a
    missing one. A folder it makes is 700 whatever the umask."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        return os.open(name, flags, dir_fd=parent)
    except FileNotFoundError:
        if not make:
            raise
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise _Refused(f"{name} is a link or not a folder") from None
        raise
    try:
        os.mkdir(name, 0o700, dir_fd=parent)
    except FileExistsError:
        return _open_dir(parent, name)
    fd = _open_dir(parent, name)
    try:
        os.fchmod(fd, 0o700)  # the umask may have taken a bit the owner needs
    except BaseException:
        os.close(fd)
        raise
    return fd


@contextlib.contextmanager
def _opened(root: Path, *names: str, make: bool = False) -> Iterator[int]:
    """The folder *root*/*names*, opened one name at a time from *root*
    (absolute, and trusted as it is: the team root the unit names, or the
    home folder), each without following a link."""
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for name in names:
            sub = _open_dir(fd, name, make=make)
            os.close(fd)
            fd = sub
        yield fd
    finally:
        os.close(fd)


def _read_at(root: int, relpath: str, limit: int) -> bytes:
    """The bytes of *relpath* below the folder *root*: every folder on the
    way and the file itself opened without following a link, and the file
    a regular file with one name of at most *limit* bytes (a FIFO is
    opened without blocking, and refused). Raises FileNotFoundError when
    it is missing, :class:`_Refused` otherwise."""
    *folders, name = relpath.split("/")
    fds: list[int] = []
    try:
        fd = root
        for folder in folders:
            fd = _open_dir(fd, folder)
            fds.append(fd)
        try:
            file = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                           | os.O_NOCTTY | os.O_CLOEXEC, dir_fd=fd)
        except OSError as exc:
            if exc.errno == errno.ENOENT:
                raise FileNotFoundError(relpath) from None
            raise _Refused("is a link" if exc.errno == errno.ELOOP else
                           "cannot be read") from None
        try:
            info = os.fstat(file)
            if not stat.S_ISREG(info.st_mode):
                raise _Refused("is not a regular file")
            if info.st_nlink != 1:
                raise _Refused("has more than one name (a hard link)")
            data = b""
            while len(data) <= limit:
                chunk = os.read(file, limit + 1 - len(data))
                if not chunk:
                    break
                data += chunk
        finally:
            os.close(file)
        if len(data) > limit:
            raise _Refused(f"is bigger than {limit // 1024} KiB")
        return data
    finally:
        for fd in fds:
            os.close(fd)


def _write_at(folder: int, name: str, data: bytes, mode: int = 0o600) -> None:
    """*data* as the file *name* in *folder*, whole: a new file of its own
    (``O_EXCL``, never through a planted name), then a rename over *name*,
    which replaces a link or a second name there and leaves what they
    pointed to as it was."""
    tmp = f".{name}.{secrets.token_hex(8)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                 | os.O_CLOEXEC, mode, dir_fd=folder)
    try:
        try:
            os.fchmod(fd, mode)
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, name, src_dir_fd=folder, dst_dir_fd=folder)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp, dir_fd=folder)
        raise


def folder_files(team_dir: Path) -> dict[str, bytes]:
    """What ``prepare`` writes for each name of :data:`WRITTEN`, rendered
    now (raises as :func:`bootstrap`)."""
    return {".gitignore": b"*\n",
            "CLAUDE.md": bootstrap(team_dir).encode("utf-8"),
            ".claude/agents/web-reader.md": web_reader_file().encode("utf-8"),
            ".claude/agents/worker-task.md": WORKER_TASK.encode("utf-8")}


def _write_folder(team_dir: Path, worker: int,
                  files: dict[str, bytes] | None = None) -> dict[str, bytes]:
    """Write what ``prepare`` puts in the worker folder, open as *worker*
    (:data:`WRITTEN`, from *files* or :func:`folder_files`, and the
    notebook link when it is missing); returns what it wrote."""
    files = folder_files(team_dir) if files is None else files
    for name in WRITTEN:
        write_written(worker, name, files[name])
    link_notebooks(team_dir, worker)
    return files


def write_written(worker: int, name: str, data: bytes) -> None:
    """*data* as *name* of :data:`WRITTEN` in the worker folder, open as
    *worker*: its folders opened (made, 700, when missing) without
    following a link, the file written whole (:func:`_write_at`, 644)."""
    *folders, base = name.split("/")
    fds: list[int] = []
    try:
        fd = worker
        for folder in folders:
            fd = _open_dir(fd, folder, make=True)
            fds.append(fd)
        _write_at(fd, base, data, 0o644)
    finally:
        for fd in fds:
            os.close(fd)


def link_notebooks(team_dir: Path, worker: int) -> None:
    """Make the link to the team's notebooks (:data:`NOTEBOOKS`) in the
    worker folder, open as *worker*, when it is missing, or where a folder
    of empty folders stands; raises :class:`_Refused` when anything else
    is there."""
    claude = _open_dir(worker, ".claude", make=True)
    try:
        name = NOTEBOOKS.rpartition("/")[2]
        target = str(team_dir / NOTEBOOKS)
        try:
            os.symlink(target, name, dir_fd=claude)
        except FileExistsError:
            # Ours, a link elsewhere (the check puts it back: plan 3.2), or
            # a folder of empty folders, which goes: Claude Code makes
            # `agent-memory/<Name>/` when a helper starts without the link.
            with contextlib.suppress(OSError, _Refused):
                if os.readlink(name, dir_fd=claude) != target:
                    os.unlink(name, dir_fd=claude)
                    os.symlink(target, name, dir_fd=claude)
            with contextlib.suppress(OSError, _Refused):
                _remove_empty(claude, name, [0])
                os.symlink(target, name, dir_fd=claude)
        try:
            made = os.readlink(name, dir_fd=claude) == target
        except OSError:
            made = False
        if not made:
            raise _Refused(f"{_own_prefix(team_dir)}{NOTEBOOKS} in {FOLDER} "
                           f"holds files where the link to the team's "
                           f"notebooks goes: move it out")
    finally:
        os.close(claude)


@contextlib.contextmanager
def opened_folder(team_dir: Path) -> Iterator[tuple[int, int]]:
    """:data:`FOLDER` and the worker folder in it, both open (one folder,
    opened twice, in the old layout), neither through a link."""
    with (_opened(team_dir, FOLDER) as top,
          _opened(team_dir, *folder_names(team_dir)) as worker):
        yield top, worker


def clear_old_layout(team_dir: Path, home: Path) -> None:
    """Delete from :data:`FOLDER` what ``prepare`` wrote there while a
    server served that folder itself: each file of :data:`WRITTEN` that
    still has the bytes of its copy, the notebook link as ``prepare`` makes
    it (the link, never what it leads to), then the folders they leave
    empty. Whatever else is there stays, and :func:`planted` names it. Only
    for a unit that serves the new folder (module docstring)."""
    copies: dict[str, bytes] = {}
    try:
        copies = _copies(team_dir, home, WRITTEN)
    except FileNotFoundError:
        return  # no start before this one
    except (OSError, _Refused) as exc:
        log.warning("worker: the copies of the worker's files cannot be read "
                    "(%s), so any the old server left in %s stay there",
                    _said(exc), team_dir / FOLDER)
    gone = 0
    for path in (*copies, NOTEBOOKS):
        *folders, name = path.split("/")
        with (contextlib.suppress(OSError, _Refused),
              _opened(team_dir, FOLDER, *folders) as fd):
            if (os.readlink(name, dir_fd=fd) == str(team_dir / NOTEBOOKS)
                    if path == NOTEBOOKS else
                    _read_at(fd, name, COPY_MAX) == copies[path]):
                os.unlink(name, dir_fd=fd)
                gone += 1
    if not gone:
        return
    with (contextlib.suppress(OSError, _Refused),
          _opened(team_dir, FOLDER) as fd):
        _remove_empty(fd, ".claude", [0])
    log.info("worker: %d file(s) of the server that served %s itself taken "
             "out of it", gone, team_dir / FOLDER)


def _remove_empty(parent: int, name: str, seen: list[int],
                  depth: int = 0) -> None:
    """Delete the folder *name* in *parent* when it holds only folders
    that hold nothing else, through descriptors, never following a link;
    raises OSError or :class:`_Refused` otherwise (bounded as
    :func:`planted`)."""
    if depth > DEPTH_MAX:
        raise _Refused("too deep")
    fd = _open_dir(parent, name)
    try:
        with os.scandir(fd) as entries:
            listed = [(e.name, e.is_dir(follow_symlinks=False))
                      for e in entries]
        for sub, folder in listed:
            seen[0] += 1
            if not folder or seen[0] > ENTRIES_MAX:
                raise _Refused("not empty")
            _remove_empty(fd, sub, seen, depth + 1)
    finally:
        os.close(fd)
    os.rmdir(name, dir_fd=parent)


# --------------------------------------------------------------- prepare


@dataclass(frozen=True)
class Trouble:
    """Why ``prepare`` keeps the server down: *key* for the told-once
    record, *what* for the Operator, in fixed words."""

    key: str
    what: str


Notifier = Callable[[], object]
Look = Callable[..., object]


def prepare(
    team_dir: Path,
    claude_bin: Path,
    *,
    home: Path | None = None,
    look: Look | None = None,
    notifier: Notifier | None = None,
    now: Callable[[], float] = time.time,
) -> int:
    """The unit's ``ExecStartPre``: 0 lets the server start, 1 keeps it
    down (systemd tries again, backing off to a minute).

    In order: the unit still starts what ``install`` wrote
    (:func:`unit_problem`); the worker folder holds nothing ``prepare``
    does not write (:func:`planted`); the hard-limits guard is in force
    (:func:`tigerharness.guard_check.check`, as before every drive);
    ``prepare`` writes the folder (:func:`_write_folder`); the tool look
    (:func:`tigerharness.tool_check.check`, or *look*) runs in the worker
    folder on :func:`worker_settings`, judged by the worker's rules
    (:data:`LOOK_DENY`, :data:`WORKER_TOOLS`), and its answer's settings,
    with any tools it turned off denied, are written to the settings file
    and to the copy beside it, with the ``claude`` binary the look ran.
    The server starts only on that file: with tools turned off, the first
    settings would offer one nobody reviewed. The folder is looked through
    again after the look, which takes minutes. Tools turned off go to the
    drives' record, so the team hears of each once
    (:func:`tigerharness.drive_feed.tools_turned_off`).

    Anything wrong, a ``claude`` that cannot be started or a crash of
    ``prepare`` too, keeps the server down and tells the Operator once a
    day (:func:`_tell`) while it lasts; a start that works clears the
    record, so the next trouble is told at once. Runs with the team root
    as its folder (the Slack credentials are found from there); the look
    runs in the worker folder."""
    team_dir = Path(team_dir).resolve()
    home = home or Path.home()
    if not sd._is_team_root(team_dir):
        print(f"worker prepare: {team_dir} is not a team root (no "
              f"configs/personas.yaml)", file=sys.stderr)
        return 1
    os.chdir(team_dir)
    try:
        trouble, verdict = _prepare(team_dir, Path(claude_bin), home, look,
                                    now)
    except Exception as exc:  # a crash keeps it down too, and is told
        log.error("worker: prepare failed: %s", type(exc).__name__,
                  exc_info=True)
        trouble, verdict = Trouble("worker-error", (
            f"its start check itself failed ({type(exc).__name__}; the log of "
            f"{unit_name(team_dir)} has the details)")), None
    if trouble is not None:
        print(f"worker prepare: the worker server stays down: {trouble.what}",
              file=sys.stderr)
        _tell(team_dir, home, trouble, notifier, now)
        return 1
    _clear_told(team_dir, home)
    off = getattr(verdict, "off", ())
    if off:
        from tigerharness import drive_feed

        print(f"worker prepare: turned off in the worker, since nobody has "
              f"reviewed them yet: {', '.join(off)}", file=sys.stderr)
        drive_feed.tools_turned_off(team_dir, tuple(off), now())
    print(f"worker prepare: {unit_name(team_dir)} may start", file=sys.stderr)
    return 0


def _prepare(team_dir: Path, claude_bin: Path, home: Path,
             look: Look | None, now: Callable[[], float]
             ) -> tuple[Trouble | None, object]:
    """:func:`prepare`'s steps: the trouble, or None and the look's
    verdict."""
    from . import guard_check, tool_check, worker_hook

    if worker_hook.plain_root(str(team_dir)) is None:
        return Trouble("worker-root", (
            f"the team folder's path is not plain (printable ASCII, no "
            f"backquote, at most {worker_hook.ROOT_MAX} characters), and the "
            f"worker's start texts must name it")), None
    changed = unit_problem(team_dir, claude_bin, home)
    if changed:
        name = unit_name(team_dir)
        return Trouble("worker-unit", (
            f"{name} does not start what `tigerharness worker install` wrote: "
            f"{changed}. In a terminal, look at it (`systemctl --user cat "
            f"{name}`), take out what changed it, and run `tigerharness worker "
            f"install --team-dir {team_dir}`; the server starts by itself "
            f"within a minute")), None
    # Resolved once: the flags check, the look and the record name this
    # binary, and serve starts only it, so a Claude Code update moving the
    # link during the look cannot start a server the look never saw.
    binary = Path(os.path.realpath(claude_bin))
    with contextlib.ExitStack() as opened:
        try:
            with _opened(team_dir, *folder_names(team_dir), make=True):
                pass
            top, worker = opened.enter_context(opened_folder(team_dir))
        except (_Refused, OSError) as exc:
            return Trouble("worker-folder", f"{worker_dir(team_dir)} cannot be "
                           f"opened as a folder of its own ({_said(exc)})"), None
        if folder_names(team_dir) != (FOLDER,):
            clear_old_layout(team_dir, home)
        trouble = _planted_trouble(team_dir, top)
        if trouble:
            return trouble, None
        problems = guard_check.check(team_dir)
        if problems:
            return Trouble(guard_check.key(problems),
                           guard_check.describe(problems)), None
        try:
            written = _write_folder(team_dir, worker)
        except (_Refused, OSError) as exc:
            return Trouble("worker-write", f"the worker's files in "
                           f"{worker_dir(team_dir)} could not be written "
                           f"({_said(exc)})"), None
        flags = _flags_problem(binary, _look_env(os.environ),
                               _in_folder(worker))
        if flags:
            return Trouble("worker-flags", (
                f"{unit_name(team_dir)} cannot start its server: {flags}")), None
        try:
            verdict = (look or tool_check.check)(
                look_argv(binary, worker_settings(team_dir)),
                _look_env(os.environ), setup=_in_folder(worker),
                deadline=LOOK_S, total=LOOKS_S, deny=LOOK_DENY,
                reviewed=WORKER_TOOLS)
        except tool_check.CannotStart as exc:
            return Trouble("worker-cannot-start", (
                f"{claude_bin} cannot be started "
                f"({type(exc.cause).__name__}), so the tools a worker would "
                f"be offered cannot be looked at")), None
        problems = getattr(verdict, "problems", None)
        if problems:
            return _look_trouble(team_dir, problems), verdict
        # Again: the look takes up to LOOKS_S, and the server must not
        # start on a folder this check would refuse.
        trouble = _planted_trouble(team_dir, top)
        if trouble:
            return trouble, verdict
        if not _same_folder(team_dir, worker):
            return Trouble("worker-folder", (
                f"{worker_dir(team_dir)} was replaced by another while it "
                f"was looked at")), verdict
    try:
        _record(team_dir, home, claude_bin, binary, verdict.argv[2],  # type: ignore[attr-defined]
                now(), written)
    except (_Refused, OSError) as exc:
        return Trouble("worker-settings", (
            f"the worker's settings could not be written to "
            f"{config_dir(team_dir, home)} ({_said(exc)})")), verdict
    return None, verdict


def _same_folder(team_dir: Path, worker: int) -> bool:
    """Whether the worker folder at its path is still the one open as
    *worker* (a folder renamed away, with another made in its place,
    would pass a second look through the old one)."""
    try:
        with _opened(team_dir, *folder_names(team_dir)) as fd:
            there = os.fstat(fd)
        mine = os.fstat(worker)
    except (_Refused, OSError):
        return False
    return (there.st_dev, there.st_ino) == (mine.st_dev, mine.st_ino)


def _planted_trouble(team_dir: Path, top: int) -> Trouble | None:
    """The trouble of a :data:`FOLDER` (open as *top*) that holds what
    ``prepare`` does not write, or cannot be looked through; else None."""
    try:
        found = planted(team_dir, top)
    except (_Refused, OSError) as exc:
        return Trouble("worker-folder", f"{team_dir / FOLDER} cannot "
                       f"be looked through ({_said(exc)})")
    if not found:
        return None
    log.warning("worker: not written by prepare, in %s: %s",
                team_dir / FOLDER, json.dumps(found[:50]))
    many = len(found)
    return Trouble("worker-planted", (
        f"{team_dir / FOLDER} holds {many} "
        f"{'thing' if many == 1 else 'things'} the worker did not put "
        f"there (the names are in the log of {unit_name(team_dir)}). "
        f"Claude Code loads files from that folder into every worker, "
        f"so none opens until only the worker's own files are left: "
        f"look at them, move them out, and the server starts by itself "
        f"within a minute"))


#: The Operator's words for each kind of problem the tool look finds
#: (:data:`tigerharness.tool_check.KEYS`): the look's own words speak of
#: drives, whose check it is, and these of the worker. The tools' names
#: are in the log, with the look's own words.
LOOK_WORDS = {
    "tools-command": "the worker's look command was refused",
    "tools-probe": "the look at the tools a worker is offered failed",
    "tools-settings": "the worker's settings did not take effect, so its "
                      "guard and its denied tools would be missing too",
    "tools-denied": "a worker would be offered a tool its settings deny",
    "tools-unreviewed": "a worker would be offered a tool nobody has "
                        "reviewed for workers",
    "tools-missing": "a worker would not be offered a tool the workers need",
    "tools-still-offered": "a worker would still be offered a tool its "
                           "settings deny, so a new tool cannot be turned off",
}


def _look_trouble(team_dir: Path, problems: list) -> Trouble:
    """The trouble of the tool look's *problems*, in the worker's words
    (:data:`LOOK_WORDS`), under the told-once key a drive's would have."""
    from . import guard_check

    log.warning("worker: the tool look: %s", guard_check.describe(problems))
    said = dict.fromkeys(LOOK_WORDS.get(p.key, "the tool look found a problem")
                         for p in problems)
    name = unit_name(team_dir)
    return Trouble(guard_check.key(problems), (
        f"the tools a worker would be offered are not as reviewed: "
        f"{'; '.join(said)} (the log of {name} names them). Drives are "
        f"looked at on their own. In a session of your own, ask a teammate: "
        f"\"the worker server's tool look stopped it: read its log "
        f"(journalctl --user -u {name.removesuffix('.service')}), review "
        f"what it names for workers, and land that change\""))


def _said(exc: BaseException) -> str:
    """*exc* in a few fixed words: its own text for :class:`_Refused`, the
    error's name for an OSError (whose text may hold a path)."""
    if isinstance(exc, _Refused):
        return str(exc)
    return os.strerror(exc.errno) if getattr(exc, "errno", None) else type(exc).__name__


def _look_env(environ: "os._Environ[str] | dict[str, str]") -> dict[str, str]:
    """The look's environment: *environ* without what turns every hook off
    or runs something before the guard, as a drive's (the unit unsets them
    too: :data:`UNSET`)."""
    from . import guard_check

    dropped = guard_check.HOOKS_OFF_ENV | guard_check.START_ENV
    return {k: v for k, v in environ.items() if k not in dropped}


def _in_folder(worker: int) -> Callable[[], None]:
    """The look's ``preexec_fn``: start ``claude`` in the worker folder,
    by its descriptor, so no link moved in since can send it elsewhere."""
    def setup() -> None:
        os.fchdir(worker)
    return setup


def _record(team_dir: Path, home: Path, claude_bin: Path, binary: Path,
            settings: str, at: float,
            written: dict[str, bytes] | None = None) -> None:
    """Write the settings file, the copy beside it, the binary record
    (*claude_bin* as the unit names it, and the *binary* it led to when
    the look ran) and the copies of the worker folder's files as
    *written* (:data:`COPIES`) into :func:`config_dir`, opened one name at
    a time from *home*."""
    data = settings.encode("utf-8")
    record = json.dumps({"claude": str(claude_bin), "binary": str(binary),
                         "at": at}) + "\n"
    names = config_dir(team_dir, home).relative_to(home).parts
    with _opened(home.resolve(), *names, make=True) as folder:
        os.fchmod(folder, 0o700)
        copies = _open_dir(folder, COPIES, make=True)
        try:
            for name, body in (written or {}).items():
                _write_at(copies, name.rpartition("/")[2], body)
        finally:
            os.close(copies)
        _write_at(folder, PREPARED, data)
        _write_at(folder, SETTINGS, data)
        _write_at(folder, BINARY, record.encode("utf-8"))


def _state(team_dir: Path, home: Path, *, make: bool) -> contextlib.AbstractContextManager[int]:
    names = state_dir(team_dir, home).relative_to(home).parts
    return _opened(home.resolve(), *names, make=make)


def _told(team_dir: Path, home: Path, now: float) -> dict[str, float]:
    """The troubles told, each with when: empty when there is no record,
    or none that can be read. Only a finite time no later than *now* is
    believed: a session can write the record, and an entry dated ahead
    would hold its note back, or push the others out."""
    try:
        with _state(team_dir, home, make=False) as folder:
            data = _read_at(folder, TOLD, TOLD_MAX)
        told = json.loads(data.decode("utf-8")).get("told")
    except (OSError, _Refused, ValueError, AttributeError, RecursionError):
        return {}
    if not isinstance(told, dict):
        return {}
    kept = {}
    for key, at in told.items():
        if not (isinstance(key, str) and isinstance(at, (int, float))
                and not isinstance(at, bool)):
            continue
        try:
            at = float(at)
        except OverflowError:
            continue
        if math.isfinite(at) and at <= now:
            kept[key] = at
    return kept


def _keep_told(team_dir: Path, home: Path, told: dict[str, float]) -> None:
    """Write *told*, the last :data:`TOLD_KEYS_MAX` of it, as the record."""
    kept = dict(sorted(told.items(), key=lambda item: item[1])[-TOLD_KEYS_MAX:])
    with _state(team_dir, home, make=True) as folder:
        _write_at(folder, TOLD, json.dumps({"told": kept}).encode("utf-8"))


def _tell(team_dir: Path, home: Path, trouble: Trouble,
          notifier: Notifier | None, now: Callable[[], float]) -> None:
    """Send the Operator one DM for *trouble*, unless it was told less
    than :data:`TOLD_AGAIN_S` ago: systemd starts ``prepare`` again every
    minute. Recorded before it is sent, and taken back when Slack does not
    take it, to be tried at the next start. A record that cannot be
    written does not silence it: the DM goes anyway, and says it may come
    again (a drive can make the record unwritable; team lessons: record
    elsewhere, or send it anyway). Never raises."""
    try:
        _tell_once(team_dir, home, trouble, notifier, now)
    except Exception as exc:  # the server stays down anyway; say so
        log.error("worker: the Operator's note failed: %s",
                  type(exc).__name__, exc_info=True)


def _tell_once(team_dir: Path, home: Path, trouble: Trouble,
               notifier: Notifier | None, now: Callable[[], float]) -> None:
    """:func:`_tell`'s steps."""
    at = now()
    told = _told(team_dir, home, at)
    last = told.get(trouble.key)
    if last is not None and 0 <= at - last < TOLD_AGAIN_S:
        log.info("worker: the Operator was told of this already (%s)",
                 trouble.key)
        return
    try:
        _keep_told(team_dir, home, {**told, trouble.key: at})
        recorded = True
    except (OSError, _Refused) as exc:
        log.warning("worker: the note could not be recorded (%s); it goes "
                    "anyway", _said(exc))
        recorded = False
    again = ("you hear of this once a day while it lasts." if recorded else
             f"its record of what it told you cannot be written "
             f"({state_dir(team_dir, home)}), so you may hear this at every "
             f"try until that is put right.")
    text = (f"{team_dir.name}: no worker can open, because the worker server "
            f"stays down: {trouble.what.rstrip('.')}. It tries again every "
            f"minute; {again}")
    if not _send(text, notifier) and recorded:
        with contextlib.suppress(OSError, _Refused):
            _keep_told(team_dir, home, told)


#: The told-once key of a binary that changed under a running server.
BINARY_KEY = "worker-binary"


def tell_binary(team_dir: Path, home: Path | None = None,
                notifier: Notifier | None = None,
                now: Callable[[], float] = time.time) -> None:
    """Tell the Operator once a day, in fixed words, that the workers
    take no task until the worker server is restarted (:data:`BINARY_MOVED`);
    recorded as :func:`_tell` records (taken back when Slack does not take
    it; sent anyway when the record cannot be written). Never raises."""
    team_dir = Path(team_dir)
    home = home or Path.home()
    try:
        at = now()
        told = _told(team_dir, home, at)
        last = told.get(BINARY_KEY)
        if last is not None and 0 <= at - last < TOLD_AGAIN_S:
            return
        try:
            _keep_told(team_dir, home, {**told, BINARY_KEY: at})
            recorded = True
        except (OSError, _Refused) as exc:
            log.warning("worker: the note could not be recorded (%s); it "
                        "goes anyway", _said(exc))
            recorded = False
        text = (f"{team_dir.name}: the workers take no task, since Claude "
                f"Code was updated under the worker server, which still runs "
                f"the old one. Restart it from a terminal: "
                f"{restart_command(team_dir)} (its start looks at the new "
                f"one; open worker chats close, so open them again after).")
        # From the team root, never the current folder: a worker's is its
        # own, where a session could put a `.env` of its own.
        if not _send(text, notifier, base=team_dir) and recorded:
            with contextlib.suppress(OSError, _Refused):
                _keep_told(team_dir, home, told)
    except Exception as exc:
        log.error("worker: the Operator's note failed: %s",
                  type(exc).__name__)


def _send(text: str, notifier: Notifier | None,
          base: Path | None = None) -> bool:
    """Send *text* as a DM, in a thread waited for :data:`NOTE_WAIT_S`
    (a socket's timeout bounds each read, not the call), with Slack's
    markup characters escaped here, where it is sent (a path in it is a
    team's). The credentials are the team's, found from *base* (its root;
    default: the current folder, which is the team root in ``prepare``).
    True when it went."""
    sent: list[bool] = []

    def send() -> None:
        try:
            from tigerharness.slack_bridge.notify import SlackNotifier, slack_escape

            backend = (SlackNotifier.try_load(base=base) if notifier is None
                       else notifier())
            sent.append(bool(backend is not None and backend.dm_text(  # type: ignore[attr-defined]
                slack_escape(text))))
        except Exception as exc:  # not its repr, which can hold the .env
            log.warning("worker: the Slack note failed: %s", type(exc).__name__)

    thread = threading.Thread(target=send, daemon=True)
    thread.start()
    thread.join(NOTE_WAIT_S)
    if not sent or not sent[0]:
        log.warning("worker: the Operator's note did not go")
        return False
    return True


def post_log(team_dir: Path, text: str,
             channel: Notifier | None = None) -> bool:
    """Post *text* in the team's log channel (*channel* is for tests);
    False when it did not go. A team with no channel has the log."""
    try:
        if channel is None:
            from tigerharness.slack_bridge.notify import SlackNotifier

            backend = SlackNotifier.for_log_channel(team_dir)
        else:
            backend = channel()
    except Exception as exc:  # not its repr, which can hold the .env
        log.warning("worker: the log channel cannot be found: %s",
                    type(exc).__name__)
        return False
    return backend is None or _send(text, lambda: backend)


def _clear_told(team_dir: Path, home: Path) -> None:
    with contextlib.suppress(OSError, _Refused):
        with _state(team_dir, home, make=False) as folder:
            os.unlink(TOLD, dir_fd=folder)


# ----------------------------------------------------------------- the unit


#: Limits: the Remote Control unit's (:data:`tigerharness.remote_control.LIMITS`,
#: ``OOMPolicy=continue``: a hog dies alone and the other workers go on),
#: and a drive's ``OOMScoreAdjust``: when the computer runs out, workers go
#: first, before the Operator's own chat (plan 3.6).
LIMITS = (*rc.LIMITS, ("OOMScoreAdjust", "500"))


def unset_names() -> list[str]:
    """What the unit takes out of the user manager's environment: what turns
    every hook off, runs something before the guard, sends the traffic
    elsewhere, starts helpers that run on their own
    (:data:`FORKED_HELPERS_ENV`, :data:`AGENT_TEAMS_ENV`), or keeps a worker
    from being compacted at its size (:data:`COMPACT_BLANKS`). A drive's
    ``claude`` starts without the first three (``drive-timer run``); the
    server's starts straight from systemd, whose environment any session
    can change (``systemctl --user set-environment``)."""
    from . import guard_check

    return sorted(guard_check.HOOKS_OFF_ENV | guard_check.START_ENV
                  | guard_check.ROUTE_ENV
                  | {FORKED_HELPERS_ENV, AGENT_TEAMS_ENV, *COMPACT_BLANKS})


#: The server's own flags (``claude remote-control``), each looked for in
#: its ``--help`` before every start (:func:`_flags_problem`): a Claude Code
#: update that renamed one would have the server fail at every start, with
#: ``prepare`` passing and nobody told. And the values they need.
SERVER_FLAGS = ("--spawn", "--no-create-session-in-dir", "--no-chrome",
                "--remote-control-session-name-prefix", "--settings",
                "--permission-mode")
SERVER_VALUES = ("same-dir", "bypassPermissions")
#: How long that ``--help`` may take, and the most of it read.
HELP_S = 30.0
HELP_MAX = 256 * 1024


def server_argv(team_dir: Path, claude_bin: Path,
                home: Path | None = None) -> list[str]:
    """The server :func:`serve` becomes: Remote Control in the worker
    folder, on the settings file ``prepare`` writes. ``--no-chrome``: no
    worker gets this computer's Chrome; ``bypassPermissions``: nobody
    approves a worker's tool calls."""
    return [str(claude_bin), "remote-control", "--spawn=same-dir",
            "--no-create-session-in-dir", "--no-chrome",
            "--remote-control-session-name-prefix",
            f"{sd.unit_slug(team_dir)}-worker",
            "--settings", str(settings_path(team_dir, home)),
            "--permission-mode", "bypassPermissions"]


def unit_command(tigerharness_bin: Path, word: str, team_dir: Path,
                 claude_bin: Path) -> str:
    """The unit's ``tigerharness worker <word>`` line (``prepare``,
    ``serve``). Raises ValueError for a path that cannot be written into a
    unit."""
    return " ".join([sd._exec_path(str(tigerharness_bin)), "worker", word,
                     "--team-dir", sd._exec_word(str(team_dir)),
                     "--claude", sd._exec_word(str(claude_bin))])


def _runtime_units() -> Path:
    """The user manager's runtime unit folder (``systemctl --user edit
    --runtime`` writes there): by the user's id, not ``XDG_RUNTIME_DIR``,
    which any session can change in the manager's environment."""
    return Path(f"/run/user/{os.getuid()}/systemd/user")


def _dropin_folders(unit: Path, runtime: Path | None) -> list[Path]:
    """The drop-in folders systemd reads for *unit* in its own folder and
    in the runtime one (``systemctl --user edit [--runtime]``): the
    unit's own, the ones of each ``-`` prefix of its name, and
    ``service.d``."""
    parts = unit.name.removesuffix(".service").split("-")
    names = ["service.d", *(f"{'-'.join(parts[:n])}-.service.d"
                            for n in range(1, len(parts))), f"{unit.name}.d"]
    bases = [unit.parent, *([runtime] if runtime else [])]
    return [base / name for base in bases for name in names]


def unit_problem(team_dir: Path, claude_bin: Path, home: Path) -> str | None:
    """How the team's unit and its drop-ins do not run exactly the
    ``prepare`` and ``serve`` lines ``install`` wrote, in fixed words;
    None when they do. A drive's wrapper checks its own command the same
    way: an alarm for a well-meant edit (by hand, or ``systemctl --user
    edit``, ``--runtime`` too), not a lock, since whoever can write a unit
    chooses the program anyway. Not read: drop-ins in ``/etc`` and the
    other folders a person rarely writes. The server's folder and
    environment are :func:`serve`'s own, so a drop-in that changes
    ``WorkingDirectory=`` or resets ``UnsetEnvironment=`` changes nothing
    that matters."""
    tigerharness_bin = _tigerharness_bin(team_dir)
    if tigerharness_bin is None:
        return "no tigerharness for it to run was found"
    try:
        wanted = {key: [unit_command(tigerharness_bin, word, team_dir,
                                     claude_bin)]
                  for key, word in (("ExecStartPre", "prepare"),
                                    ("ExecStart", "serve"))}
    except ValueError:
        return "its paths cannot be written into a unit"
    unit = sd.default_unit_dir(home) / unit_name(team_dir)
    lines = sd._unit_lines(unit)
    if not lines:
        return "its unit file cannot be read"
    confs: list[Path] = []
    for folder in _dropin_folders(unit, _runtime_units()):
        try:
            with os.scandir(folder) as entries:
                for count, entry in enumerate(entries):
                    if count >= DROPINS_MAX:
                        return f"it has more than {DROPINS_MAX} drop-in entries"
                    if entry.name.endswith(".conf"):
                        confs.append(folder / entry.name)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return "one of its drop-in folders cannot be listed"
    found: dict[str, list[str]] = {key: [] for key in wanted}
    for part in (unit, *sorted(confs, key=lambda p: p.name)):
        part_lines = lines if part == unit else sd._unit_lines(part)
        if not part_lines and not _empty_file(part):
            return "one of its drop-ins cannot be read as text"
        for line in part_lines:
            for key in wanted:
                value = sd._value_of(line, key)
                if value is not None:
                    found[key] = [*found[key], value] if value else []
    if found != wanted:
        return ("its ExecStart or ExecStartPre was changed (by an edit or a "
                "drop-in)")
    return None


def _empty_file(path: Path) -> bool:
    """Whether *path* is an empty regular file (following a link, as
    systemd does)."""
    try:
        info = path.stat()
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_size == 0


def _offers(text: str, flag: str) -> bool:
    """Whether the help *text* names *flag*, as ``--flag`` or ``--[no-]``
    (string tests: the text is a program's output)."""
    name = flag[2:]
    if name.startswith("no-"):
        return f"--{name}" in text or f"--[no-]{name[3:]}" in text
    return (any(f"{flag}{end}" in text for end in (" ", "\n", "=", ","))
            or f"--[no-]{name}" in text)


def _flags_problem(claude_bin: Path, env: dict[str, str],
                   setup: Callable[[], None]) -> str | None:
    """Whether ``claude remote-control --help`` names every flag and value
    the server is started with (:data:`SERVER_FLAGS`, :data:`SERVER_VALUES`),
    in fixed words; None when it does. The look runs ``claude -p``, never
    the server's own command. The help goes to a file, not a pipe (a child
    it leaves cannot hold a pipe open), at most :data:`HELP_MAX` of it is
    read, and its process group is killed after :data:`HELP_S`."""
    import signal
    import tempfile

    with tempfile.TemporaryFile() as out:
        try:
            child = subprocess.Popen(
                [str(claude_bin), "remote-control", "--help"],
                stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                env=env, preexec_fn=setup, start_new_session=True)
        except OSError as exc:
            return f"its claude cannot be started ({type(exc).__name__})"
        try:
            child.wait(HELP_S)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                os.killpg(child.pid, signal.SIGKILL)
            child.wait()
            return "its claude did not answer `remote-control --help` in time"
        out.seek(0)
        text = out.read(HELP_MAX).decode("utf-8", "replace")
    missing = [*(f for f in SERVER_FLAGS if not _offers(text, f)),
               *(v for v in SERVER_VALUES if v not in text)]
    if missing:
        return (f"its claude's `remote-control --help` does not name "
                f"{', '.join(missing)}, which the server is started with (a "
                f"Claude Code update may have renamed it)")
    return None


def _binary_record(team_dir: Path, home: Path) -> dict | None:
    """``prepare``'s binary record; None when there is none that can be
    read."""
    try:
        names = config_dir(team_dir, home).relative_to(home).parts
        with _opened(home.resolve(), *names) as folder:
            data = _read_at(folder, BINARY, BINARY_MAX)
        record = json.loads(data.decode("utf-8"))
    except (OSError, _Refused, ValueError, RecursionError):
        return None
    return record if isinstance(record, dict) else None


def _recorded_binary(team_dir: Path, home: Path) -> str | None:
    """The binary ``prepare`` looked at last, from its record; None when
    there is none that can be read."""
    binary = (_binary_record(team_dir, home) or {}).get("binary")
    return binary if isinstance(binary, str) else None


#: :func:`binary_problem`'s answers, in fixed words.
BINARY_MOVED = ("Claude Code was updated under the worker server: the claude "
                "it starts leads to another binary than the one `worker "
                "prepare` looked at")
BINARY_UNREAD = "the record of the binary `worker prepare` looked at cannot be read"


def binary_problem(team_dir: Path, home: Path | None = None) -> str:
    """Why no task may be handed out for the binary, in fixed words, or
    "": the ``claude`` the unit names (``prepare``'s record) still leads
    to the binary ``prepare`` looked at (plan 3.3: new sessions keep
    running the server's binary, so an update reaches workers only through
    a restart, and the tool look never saw the new one). A record that
    cannot be read, or a link that cannot be followed, counts as a
    change."""
    record = _binary_record(Path(team_dir), home or Path.home()) or {}
    claude, binary = record.get("claude"), record.get("binary")
    if not (isinstance(claude, str) and isinstance(binary, str)
            and os.path.isabs(claude)):
        return BINARY_UNREAD
    try:
        now = os.path.realpath(claude, strict=True)
    except (OSError, RecursionError, ValueError):
        return BINARY_MOVED
    return "" if now == binary else BINARY_MOVED


def serve(team_dir: Path, claude_bin: Path, home: Path | None = None) -> int:
    """The unit's ``ExecStart``: become the server (:func:`server_argv`)
    in the worker folder, entered through a descriptor opened one name at
    a time from the team root without following a link (the unit's
    ``WorkingDirectory=`` may be missing, and the folder a link since
    ``prepare``), with :func:`unset_names` taken out of the environment in
    code too (a drop-in can reset ``UnsetEnvironment=``), as ``drive-timer
    run`` does for a drive. It starts the binary ``prepare`` looked at
    (its record), and only while *claude_bin* still leads there: after a
    Claude Code update it returns 1, and systemd's restart runs
    ``prepare`` again. Returns 1 when the folder cannot be entered or
    claude not started; otherwise it does not return."""
    team_dir = Path(team_dir).resolve()
    home = home or Path.home()
    binary = _recorded_binary(team_dir, home)
    if binary is None or binary != os.path.realpath(claude_bin):
        print(f"worker serve: {claude_bin} no longer leads to the binary "
              f"`worker prepare` looked at (a Claude Code update?); the next "
              f"start looks again", file=sys.stderr)
        return 1
    argv = server_argv(team_dir, Path(binary), home)
    try:
        with _opened(team_dir, *folder_names(team_dir)) as worker:
            os.fchdir(worker)
    except (_Refused, OSError) as exc:
        print(f"worker serve: {worker_dir(team_dir)} cannot be entered "
              f"({_said(exc)})", file=sys.stderr)
        return 1
    dropped = set(unset_names())
    env = {key: value for key, value in os.environ.items()
           if key not in dropped}
    try:
        os.execve(argv[0], argv, env)
    except OSError as exc:
        print(f"worker serve: {argv[0]} cannot be started ({_said(exc)})",
              file=sys.stderr)
    return 1


def render_unit(*, team_dir: Path, claude_bin: Path, tigerharness_bin: Path,
                path_env: str) -> str:
    """The unit's text, under its render stamp. Raises ValueError for a
    path that cannot be written into a unit."""
    name = unit_name(team_dir)
    prepare_cmd = unit_command(tigerharness_bin, "prepare", team_dir,
                               claude_bin)
    serve_cmd = unit_command(tigerharness_bin, "serve", team_dir, claude_bin)
    limits = "\n".join(f"{key}={value}" for key, value in LIMITS)
    return sd._stamped(f"""\
[Unit]
Description=Claude Code worker server for team {sd._spec(team_dir.name)} (journal tasks)
After=network-online.target
Wants=network-online.target
# Never stop retrying, as the Remote Control server: it exits after ~10
# minutes offline, and prepare keeps it down while something is wrong.
StartLimitIntervalSec=0

[Service]
Type=simple
# "-": a missing folder still lets prepare run (and make it, or say why
# not); serve enters it itself, never through a link.
WorkingDirectory=-{sd._spec(str(new_dir(team_dir)))}
Environment="PATH={sd._spec(path_env)}"
Environment={INSIDE_ENV}={name}
Environment="{JOURNAL_ENV}={sd._spec(str(team_dir / 'journal'))}"
# What turns every hook off, runs something before the guard, sends the
# traffic elsewhere, starts helpers on their own or keeps a chat from being
# compacted: never from the user manager's environment.
UnsetEnvironment={' '.join(unset_names())}
# Before every start: this unit starts what install wrote, the folder
# holds only the worker's files, the guard is in force, the tools are as
# reviewed; then the settings file is written. Anything wrong keeps the
# server down and tells the Operator, once a day while it lasts.
ExecStartPre={prepare_cmd}
TimeoutStartSec={START_TIMEOUT}
# serve becomes `claude remote-control` in the worker folder, on the
# settings prepare just wrote, with --no-chrome and bypassPermissions
# (nobody approves a worker's tool calls).
ExecStart={serve_cmd}
Restart=always
RestartSec=10
RestartSteps=3
RestartMaxDelaySec=60
# Limits, for all of the team's workers together (plan 3.6).
{limits}
Nice=10
# Logs: journalctl --user -u {name.removesuffix(".service")}
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=default.target
""")


def owned_units(team_dir: Path, unit_dir: Path) -> list[Path]:
    """Every unit file in *unit_dir* that serves the worker folder of
    *team_dir* (its ``WorkingDirectory=``; the old folder too), whatever
    its name: one folder has one server. The unit of the team's own name counts too when the
    folder has become a link (``read_working_directory`` resolves it), so
    ``remove`` and ``dismiss`` still find it."""
    team_dir = team_dir.resolve()
    folders = (new_dir(team_dir), team_dir / FOLDER)
    own = unit_name(team_dir)
    return [p for p in sorted(unit_dir.glob("*.service"))
            if sd.read_working_directory(p) in folders
            or (p.name == own and _named_folder(p) in map(str, folders))]


def _named_folder(unit: Path) -> str | None:
    """The unit's last ``WorkingDirectory=`` as written, not resolved
    (``-`` and quotes taken off, ``%%`` read as ``%``): a folder that has
    become a link still names this team's, never another's."""
    value = None
    for line in sd._unit_lines(unit):
        found = sd._value_of(line, "WorkingDirectory")
        if found is not None:
            value = found.strip('"').removeprefix("-").replace("%%", "%")
    return value


def _tigerharness_bin(team_dir: Path) -> Path | None:
    bin_dir = sd.team_bin_dir(team_dir)
    return bin_dir / "tigerharness" if bin_dir else None


def _worker_command(team_dir: Path, word: str) -> str:
    """The team's ``worker <word>`` command, for a message to a person:
    whole, since a plain terminal may not find ``tigerharness``, and may be
    in any folder."""
    return shlex.join([str(_tigerharness_bin(team_dir) or "tigerharness"),
                       "worker", word, "--team-dir", str(team_dir)])


def restart_command(team_dir: Path) -> str:
    """The command that restarts the team's worker server, for a message to
    a person."""
    return _worker_command(team_dir, "restart")


class Result(sd.Result):
    """What :func:`install`, :func:`restart` or :func:`remove` did."""

    def fail(self, message: str) -> "Result":
        self.ok = False
        self.messages.append(message)
        log.warning("worker: %s", message, extra=ALSO_PRINTED)
        return self


def _inside(names: list[str]) -> str | None:
    """The one of the units *names* this process runs in, by its marker or
    its control group (a marker can be unset)."""
    from tigerharness import units

    marked = os.environ.get(INSIDE_ENV)
    return marked if marked in names else units.unit_inside(names)


def install(team_dir: Path, *, claude_bin: Path | None = None,
            unit_dir: Path | None = None, runner: Runner | None = None,
            home: Path | None = None,
            linger_dir: Path = Path("/var/lib/systemd/linger"),
            user: str | None = None) -> Result:
    """Write, enable and start the team's worker server. Idempotent: an
    unchanged unit is left running. Refuses a second server for the
    folder, and a unit of this name that serves another folder. A unit
    that serves the old folder is moved to the new one (module docstring),
    but not from inside a worker: its chat would go on in a folder that is
    no longer the server's. A changed unit is restarted, which closes every
    open worker chat, so not while one is in the middle of a task
    (:func:`_busy`)."""
    team_dir = team_dir.resolve()
    unit_dir = unit_dir or sd.default_unit_dir(home)
    result = Result(ok=True)
    if not sd._is_linux():
        return result.fail(f"the worker server is a systemd user unit "
                           f"(Linux); this is {sys.platform!r}")
    if runner is None:
        if not sd._have_systemctl():
            return result.fail("systemctl not found: this machine has no "
                               "systemd user manager to run the server")
        runner = sd._systemctl
    if not sd._is_team_root(team_dir):
        return result.fail(f"{team_dir} is not a team root (no "
                           f"configs/personas.yaml)")
    claude_bin = claude_bin or rc.find_claude(home=home)
    if claude_bin is None:
        return result.fail("claude not found (looked in ~/.local/bin and on "
                           "PATH); pass --claude PATH")
    claude_bin = claude_bin.absolute()
    tigerharness_bin = _tigerharness_bin(team_dir)
    if tigerharness_bin is None:
        return result.fail(f"no tigerharness for the unit to run: none in "
                           f"{team_dir}/.venv, {team_dir.parent}/.venv or on "
                           f"PATH (outside a temporary folder)")
    target = unit_dir / unit_name(team_dir)
    result.unit_path = target
    folder = new_dir(team_dir)
    serves = sd.read_working_directory(target)
    if target.exists() and serves not in (folder, team_dir / FOLDER):
        return result.fail(
            f"{target.name} already serves {serves or 'an unreadable folder'}, "
            f"not {folder}: two teams share a folder name")
    others = [u.name for u in owned_units(team_dir, unit_dir) if u != target]
    if others:
        return result.fail(f"{folder} is already served by "
                           f"{', '.join(others)}: one folder has one server")
    try:
        with _opened(team_dir, FOLDER, own_name(team_dir), make=True):
            pass
    except (_Refused, OSError) as exc:
        return result.fail(f"{folder} cannot be made a folder of its own "
                           f"({_said(exc)})")
    path_env = sd.path_with_bin_dir(
        sd.service_path(os.environ.get("PATH", ""), claude_bin),
        tigerharness_bin.parent)
    try:
        text = render_unit(team_dir=team_dir, claude_bin=claude_bin,
                           tigerharness_bin=tigerharness_bin,
                           path_env=path_env)
        previous = target.read_text(encoding="utf-8") if target.exists() else None
        result.changed = previous != text
        restart = result.changed and previous is not None
        inside = restart and _inside([target.name])
        moving = serves == team_dir / FOLDER
        if inside and moving:
            return result.fail(
                f"{target.name} moves to {folder}, which closes every worker "
                f"chat, and this session is one: run install from a terminal "
                f"or a chat outside the worker server")
        busy = "" if inside or not restart else _busy(team_dir)
        if busy:
            return result.fail(f"nothing changed: {target.name} must restart, "
                               f"which closes every open worker chat, and "
                               f"{busy}")
        if result.changed:
            unit_dir.mkdir(parents=True, exist_ok=True)
            units = os.open(unit_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            try:  # a new file renamed over the name, never through a link
                _write_at(units, target.name, text.encode("utf-8"), 0o644)
            finally:
                os.close(units)
            result.messages.append(f"wrote {target}")
            if moving:
                result.messages.append(f"the worker server moves from "
                                       f"{team_dir / FOLDER} to {folder}")
    except (OSError, ValueError) as exc:
        return result.fail(f"could not write {target}: {exc}")
    name = target.name
    # Said when a step after the write fails: run again, install finds the
    # unit unchanged and only starts it, and a server that still runs goes on
    # as it was, in the old folder after a move.
    undone = (f"{name} is written, but its server was not restarted: run "
              f"`{restart_command(team_dir)}` from a terminal")
    if not (sd._run(runner, ["daemon-reload"], result)
            and sd._run(runner, ["enable", name], result)):
        return result.fail(undone) if restart else result
    # Again, right before the stop: a task can be taken since the first look.
    # Install run again would only start it: the unit is the new one by now.
    busy = "" if inside or not restart else _busy(
        team_dir, f"run `{restart_command(team_dir)}` from a terminal")
    if busy:
        return result.fail(f"{name} is written, but its server was not "
                           f"restarted: that closes every open worker chat, "
                           f"and {busy}")
    if inside:
        result.messages.append(
            f"{name} updated, restart deferred: this session runs under it. "
            f"Run `{restart_command(team_dir)}` from a terminal.")
    elif sd._run(runner, ["restart" if restart else "start", name], result):
        result.messages.append(
            f"{name} enabled and {'restarted' if restart else 'started'}")
        if restart:
            result.messages.append("worker chats that were open are closed: "
                                   "open new ones")
        elif previous is not None:  # `start` leaves a running server alone
            result.messages.append(
                f"if it was running already, it goes on as it was: after an "
                f"install that did not restart it, run "
                f"`{restart_command(team_dir)}` from a terminal")
    else:
        return result.fail(undone) if restart else result
    user = user or os.environ.get("USER") or Path.home().name
    if not (linger_dir / user).exists():
        result.messages.append(
            f"note: linger is off for {user}, so the server runs only while "
            f"you are logged in. `sudo loginctl enable-linger {user}` starts "
            f"it at boot.")
    return result


def _busy(team_dir: Path, then: str = "run this again") -> str:
    """Why the team's worker server must not be restarted now, or "": a
    process of its unit holds a task by the journal's claims, or that cannot
    be told, as while a chat is open and a task's entry cannot be read. A
    restart ends the whole unit, so the unit's processes are what is asked
    (:mod:`tigerharness.worker_end`), never which folder the server is in (a
    server not restarted since an :func:`install` that moved it is in the old
    one) nor what systemd calls its main process. *then* is what the person
    does once nothing is in the way."""
    from tigerharness.journal import owner as _owner
    from tigerharness.journal.paths import JournalPaths

    from . import worker_end, worker_session

    unit, root = unit_name(team_dir), _owner._root(None)
    unsure = "whether one is in the middle of a task cannot be told now"
    try:
        procs = worker_end._list(root, unit)
        holders, unread = worker_end._holders(
            JournalPaths(team_dir / "journal"), root, unit)
    except worker_session.Unknown as exc:
        return f"{unsure} ({exc}): in a minute, {then}"
    tasks = [worker_end._named(h.task) for h in holders if h.ppid != -1]
    if tasks:
        return (f"{len(tasks)} of them {'is' if len(tasks) == 1 else 'are'} "
                f"in the middle of a task ({', '.join(tasks)}). Write in each "
                f"such chat: \"finish this task, then start no new wait\"; once "
                f"it has stopped, {then}. A chat that no longer "
                f"answers: `{_worker_command(team_dir, 'end')} <task>` ends "
                f"it, and the next worker resumes its task")
    if holders:
        return (f"{unsure} (a process that holds one cannot be looked at): "
                f"in a minute, {then}")
    stats = [_owner.read_stat(p.pid, root) for p in procs.values()
             if p.ppid in procs]
    if unread and any(stat is not None
                      and _owner.agent_name(stat, root) == "claude"
                      for stat in stats):
        named = ", ".join(sorted(set(unread) - {"", worker_end.PAST_CAP}))
        return (f"{unsure}: a chat is open, and the journal has an entry that "
                f"cannot be read{f' ({named})' if named else ''}. Put its "
                f"status.json in {team_dir / 'journal' / 'active'} right, or "
                f"close the worker chats once none is working, then {then}")
    return ""


def restart(team_dir: Path, *, unit_dir: Path | None = None,
            runner: Runner | None = None, home: Path | None = None) -> Result:
    """Restart the team's worker server, which closes every open worker
    chat: not while one is in the middle of a task, or while that cannot be
    told (:func:`_busy`). systemd reads the unit files anew first, so the
    server starts from the unit on disk also after an :func:`install` that
    could not have them read; the look comes after that, right before the
    stop, since a task can be taken while systemd reads. Refused in a
    session that runs by itself, and from inside the server, whose stop would
    end this command halfway. A task taken between the look and the stop is
    cut off, and shows as crashed."""
    team_dir = team_dir.resolve()
    runner = runner or sd._systemctl
    result = Result(ok=True)
    name = unit_name(team_dir)
    refused = markers.refused("restarting the worker server")
    if refused:
        return result.fail(refused)
    if name not in [u.name for u in owned_units(
            team_dir, unit_dir or sd.default_unit_dir(home))]:
        return result.fail(f"no worker server {name} serves "
                           f"{worker_dir(team_dir)}: nothing to restart")
    if _inside([name]):
        return result.fail(f"this session runs under {name}; restarting it "
                           f"would end this command halfway. Run restart "
                           f"from a terminal.")
    if not sd._run(runner, ["daemon-reload"], result):
        return result.fail(f"{name} was not restarted")
    busy = _busy(team_dir)
    if busy:
        return result.fail(f"not restarted: that closes every open worker "
                           f"chat, and {busy}")
    if sd._run(runner, ["restart", name], result):
        result.changed = True
        result.messages.append(f"{name} restarted; worker chats that were "
                               f"open are closed: open new ones")
    return result


def remove(team_dir: Path, *, unit_dir: Path | None = None,
           runner: Runner | None = None, home: Path | None = None) -> Result:
    """Stop, disable and delete every unit that serves the team's worker
    folder. Refuses from inside one: stopping it would end this command
    halfway. A unit that fails to stop keeps its file. The folder and the
    settings stay: ``install`` uses them again; the record of what the
    Operator was told goes, so a server installed again tells anew. Refused
    in a session that runs by itself (:mod:`tigerharness.markers`)."""
    team_dir = team_dir.resolve()
    runner = runner or sd._systemctl
    unit_dir = unit_dir or sd.default_unit_dir(home)
    result = Result(ok=True)
    refused = markers.refused("removing the worker server")
    if refused:
        return result.fail(refused)
    units = owned_units(team_dir, unit_dir)
    if not units:
        result.messages.append(f"no worker server serves {worker_dir(team_dir)}")
        return result
    inside = _inside([u.name for u in units])
    if inside:
        return result.fail(f"this session runs under {inside}; stopping it "
                           f"would end this command halfway. Run remove from "
                           f"a terminal.")
    for unit in units:
        if not sd._run(runner, ["stop", unit.name], result):
            result.messages.append(f"kept {unit}: the server may still run")
            continue
        sd._run(runner, ["disable", unit.name], result)
        unit.unlink(missing_ok=True)
        result.changed = True
        result.messages.append(f"removed {unit}")
    if result.changed:
        _clear_told(team_dir, home or Path.home())
    sd._run(runner, ["daemon-reload"], result)
    return result


# ------------------------------------------------------------------ the CLI


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tigerharness worker",
        description=(
            "The team's worker server: Remote Control sessions that work the "
            "journal's tasks, with a drive's locks, in "
            "<team>/.worker/<Team>-worker (docs/remote-control.md, \"The "
            "worker server\"). Nothing installs it by itself."),
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, help_text in (
        ("install", "write, enable and start the team's worker server"),
        ("show", "print the unit install would write, change nothing"),
        ("restart", "restart the team's worker server, but not while a "
                    "worker is in the middle of a task"),
        ("remove", "stop, disable and delete the team's worker server"),
        ("prepare", "the server's ExecStartPre: check, then write its "
                    "settings and folder"),
        ("serve", "the server's ExecStart: become the server in the worker "
                  "folder"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--team-dir", default=".", type=Path,
                       help="the team root (default: current directory)")
        if name not in ("restart", "remove"):
            p.add_argument("--claude", default=None, type=Path,
                           help="the claude binary (default: "
                                "~/.local/bin/claude, else PATH)")
    p = sub.add_parser(
        "wait", help="a worker session waits for a due task, as a background "
                     "command (exit 0: read what it printed; 1: refused; 3: "
                     "refused for good)")
    p.add_argument("--team-dir", default=".", type=Path,
                   help="the team root (default: current directory)")
    p.add_argument("--tools", default=None, metavar="NAMES",
                   help="every tool this session can call or load, deferred "
                        "ones too, separated by commas (the first wait of a "
                        "session must give it)")
    p.add_argument("--skip", action="append", default=[], metavar="TASK",
                   help="leave this task out (again for each)")
    for name, help_text in (
        ("take", "a waiting worker session claims the due task it was named "
                 "(one task per session)"),
        ("done", "after the task's helper returned: wait again, send the "
                 "task back once, or release it"),
        ("status", "the team's open workers: which task each works, or since "
                   "when it waits, and how many more may be open"),
        ("end", "end the worker session that holds the task, and everything "
                "below it (the Operator's, and the check's at four and a "
                "half hours; never from inside a worker)"),
    ):
        p = sub.add_parser(name, help=help_text)
        if name != "status":
            p.add_argument("task_id", metavar="TASK", help="the task's id")
        p.add_argument("--team-dir", default=None, type=Path,
                       help="the team root (default: the folder above, in "
                            "a worker's own folder; else the current one)")
    args = parser.parse_args(argv)
    if args.team_dir is None:
        # A worker's commands start in its folder (plan 3.2): the worker
        # found there is still checked to be this team's.
        here = Path.cwd()
        args.team_dir = team_above(here)
    team_dir = args.team_dir.resolve()
    if args.cmd == "wait":
        from . import worker_wait

        return worker_wait.main(team_dir, args.tools, skip=args.skip)
    if args.cmd in ("take", "done"):
        from . import worker_take

        return worker_take.main(team_dir, args.cmd, args.task_id)
    if args.cmd == "status":
        from . import worker_status

        return worker_status.main(team_dir)
    if args.cmd == "end":
        from . import worker_end

        return worker_end.main_end(team_dir, args.task_id)
    if args.cmd in ("show", "prepare", "serve"):
        claude_bin = args.claude or rc.find_claude()
        if claude_bin is None:
            print("error: claude not found; pass --claude PATH",
                  file=sys.stderr)
            return 1
        if args.cmd == "prepare":
            return prepare(team_dir, claude_bin.absolute())
        if args.cmd == "serve":
            return serve(team_dir, claude_bin.absolute())
        tigerharness_bin = _tigerharness_bin(team_dir)
        if tigerharness_bin is None:
            print("error: no tigerharness for the unit to run",
                  file=sys.stderr)
            return 1
        path_env = sd.path_with_bin_dir(
            sd.service_path(os.environ.get("PATH", ""), claude_bin.absolute()),
            tigerharness_bin.parent)
        print(render_unit(team_dir=team_dir, claude_bin=claude_bin.absolute(),
                          tigerharness_bin=tigerharness_bin,
                          path_env=path_env), end="")
        print(f"# would be saved as {sd.default_unit_dir() / unit_name(team_dir)}",
              file=sys.stderr)
        return 0
    if args.cmd == "install":
        result = install(team_dir, claude_bin=args.claude)
    elif args.cmd == "restart":
        result = restart(team_dir)
    else:
        result = remove(team_dir)
    stream = sys.stdout if result.ok else sys.stderr
    for line in result.messages:
        print(line, file=stream)
    if args.cmd == "install" and result.ok:
        print(f"To open a worker: in the Claude app, under Code, pick "
              f"{own_name(team_dir)}, start a chat there and send: work. Each "
              f"chat you open there is one more worker, which takes the "
              f"team's tasks one after another. Or tell "
              f"{main_chat(team_dir)}: open a worker.")
    return 0 if result.ok else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
