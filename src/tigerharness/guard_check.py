"""Is the team's hard-limits guard in force? ``drive-timer run`` asks
before every drive and starts none while it is not (ADR 0014).

A drive is ``claude -p --permission-mode bypassPermissions``: nobody
approves its tool calls, and the guard (``.claude/hooks/hard-limits.py``,
a ``PreToolUse`` hook) is what stops a force-push, a push to ``main`` or a
blanket ``git add``. One edit turns it off for every later session, with
no word said: the file changed, its settings entry removed or changed, a
module planted next to it, ``disableAllHooks``. This module looks for each
of those and says what it found and how to put it back.

**A drive does not depend on those files.** :func:`guarded_argv` gives
every drive the guard on its own command line (``--settings``, with
:func:`drive_settings`): the installed package's ``hard_limits.py``, run
by the interpreter running tigerharness (an absolute path, so no
``python3`` found on ``PATH``), with ``disableAllHooks`` false. Claude
Code still runs that hook when it throws a team's ``settings.json`` away
(a ``NaN``, one value of the wrong type) and when a ``settings.local.json``
turns every hook off (measured on 2.1.341, attack-A round 2). So for
drives this check is the alarm, not the lock: what it finds means
somebody changed the guard, and interactive sessions, which only have
the team's copy, are running without it. A copy of an older shipped
guard counts as in force here (a refresh puts the current one back), and
the schema Claude Code checks a settings file against is not copied
here; neither touches a drive, which runs the installed guard.
:func:`command_problems` looks at the drive's command line for what
would still turn that hook off. The same ``--settings`` empties what a
settings file's ``env`` could use to run code before the hook
(:data:`EMPTIED_ENV`), and ``drive-timer run`` starts claude without
those and the rest of :data:`START_ENV`. It also empties what could send
the drive's traffic, its login with it, to another address
(:data:`ROUTE_ENV`), whoever set it, and the command line gets
``--strict-mcp-config``, so no MCP server a
``.mcp.json`` in the team folder lists starts, unasked, outside every hook.
And it denies the drive the tools that reach past it, to the account's
other sessions and its cloud agents (:data:`DRIVE_DENY`), and lets it
read the web only through a helper that can do nothing else
(:mod:`tigerharness.web_check`).

So a broken settings file, or one that turns hooks off, no longer leaves
a drive unguarded. A session that deliberately plants settings or hooks
is out of reach of this guard, or of any guard that runs inside Claude
Code: an ``env`` with a loader variable the ``--settings`` cannot empty
(``LD_SHOW_AUXV`` puts text ahead of the guard's answer, so its refusal
no longer reads as one), or a hook of its own,
which runs outside the guard and can rewrite a tool call after the guard
has judged it (``updatedInput``, measured in attack-A round 2).

It reads files only, so it checks the guard's own files; it is not a
security boundary. A session that can write them can change them again
once a drive has started, or get past the team's copy where no file shows
it (the environment a hook runs in, the ``python3`` an interactive
session finds on ``PATH``). What it catches is the lasting, silent change
a misled session, or a well-meant "fix", leaves behind.

In force means all of:

- ``.claude/hooks/hard-limits.py`` is a file, not a symlink, whose sha256
  is a shipped one: the installed package's own source, or a hash
  ``init.py`` keeps for ``--refresh``;
- ``.claude/settings.json`` has a ``PreToolUse`` entry, with no keys but
  ``matcher`` and ``hooks``, whose matcher covers every tool in
  :data:`~tigerharness.init.GUARDED_TOOLS` and one of whose hooks is
  exactly ``{"type": "command", "command": <a shipped command>}``. Any
  other key can keep it from blocking (``async``, ``if``, ``timeout``,
  ``shell``, ``onFailure``), so an entry with one is not the shipped one.
  A matcher counts when it is missing, ``""``, ``"*"``, a list of plain
  names split by ``|`` or ``,``, or a regular expression (Claude Code's
  reading of anything else) of a shape whose text alone shows that it
  finds every one of those tools (:data:`_NAMES_PATTERN`, such as
  ``^(Bash|Edit|...)$`` or ``(Bash|Edit|Write)``, and ``.*``);
- while a command naming the guard is an old shipped form, without
  ``python3 -I`` (:data:`~tigerharness.init.OLD_HOOK_COMMANDS`),
  ``.claude/hooks/`` holds nothing Python could import in place of a
  standard-library module (:func:`_could_shadow`): that folder comes first
  on such a hook's ``sys.path``;
- ``disableAllHooks`` is not on. Claude Code reads the value left after
  precedence, in the order measured on 2.1.341 (attack-A round 1, R9 to
  R11): ``.claude/settings.local.json`` in the team and in each folder
  above it up to the git root, then the team's ``.claude/settings.json``
  (a ``settings.json`` above the team is never read), then the user's
  settings. The first of those three tiers that sets the key decides;
  which of two local files wins was not measured, so a value other than
  ``false`` in any of them counts as on. Any value but ``false`` counts;
- no managed settings file (an administrator's: ``/etc/claude-code``)
  sets ``allowManagedHooksOnly``, ``disableAllHooks`` or (for hooks)
  ``strictPluginOnlyCustomization``, each of which keeps the drive's guard
  from running too (:func:`_managed_problem`);
- no team settings file sends sessions' traffic to another address
  (:func:`_route_problems`): not the guard itself, but the same kind of
  lasting, silent change, which every session the Operator opens in the
  team folder would follow.

A settings file that exists but cannot be read is a problem too: what it
says is not known. So is one that is not a regular file (a FIFO would
block the read), and one with ``NaN`` or ``Infinity``, which Python reads
and Claude Code throws away. So is a check that fails: it proves
nothing.

Not looked at: managed settings that are not files here (a
device-management profile, an organization's admin console), the ``env``
a session gives its hooks, and sessions that are not drives. Codex runs
no hooks at all.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shlex
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

from . import billing, markers, shipped
from .init import (
    BOARD_WATCH_HOOK,
    GUARDED_TOOLS,
    HARD_LIMITS_COMMAND,
    HARD_LIMITS_HOOK,
    MORE_SHELL_TOOLS,
    OLD_HOOK_COMMANDS,
    READ_TOOLS,
    STOP_CHECK_HOOK,
    hook_objects,
)

log = logging.getLogger("tigerharness.guard_check")

#: The fix for most problems: a refresh puts back the shipped guard file,
#: adds its settings entry, and switches an old command to ``python3 -I``.
REFRESH = "run `tigerharness init --refresh` in the team folder"
#: The keys of the shipped entry, and of its hook.
_ENTRY_KEYS = frozenset({"matcher", "hooks"})
_HOOK_KEYS = frozenset({"type", "command"})
#: A matcher Claude Code reads as exact names, not as a pattern: measured
#: on 2.1.341 (drive 3), ``Bash, Edit``, ``Bash,Edit`` and ``Bash | Edit``
#: each ran a hook on a Bash call, and ``Bas`` did not.
_PLAIN_MATCHER = re.compile(r"[A-Za-z0-9_\- ,|]*")
#: Any other matcher is a JavaScript regular expression, tested anywhere in
#: the tool's name (``^(Bash|Edit)$``, ``(Bash)``, ``B.sh`` and ``a.h`` ran
#: a hook on Bash; ``^a.h``, ``(?i)bash`` did not: measured with the plain
#: cases and in attack-A round 4). No regular expression engine runs it
#: here: a pattern can backtrack for hours (``(.*.*.*.*)*Z``, attack-A
#: round 4), and Python's is not Claude Code's (JavaScriptCore). This check
#: judges two shapes by their text alone. Literal names split by ``|``, in
#: at most one group (``(...)`` or ``(?:...)``), with ``^`` before or ``$``
#: after: read with string tests (:func:`_finds`), exactly as a regular
#: expression reads letters, digits and ``_``. And ``.*`` or ``.+``,
#: anchored or not, which find every name. Any other pattern leaves every
#: tool out: a false alarm, never a false pass. Inside a pattern, a ``,``
#: or a space is a character, not a separator, so neither is allowed in
#: those names.
_NAMES_PATTERN = re.compile(r"(?P<start>\^)?(?:\((?:\?:)?(?P<group>[A-Za-z0-9_|]+)\)"
                            r"|(?P<bare>[A-Za-z0-9_|]+))(?P<end>\$)?")
_EVERY_NAME = re.compile(r"\^?\.[*+]\$?")
#: What may sit beside the guard while an old command runs it.
_SHIPPED_HOOK_FILES = frozenset({HARD_LIMITS_HOOK.name, BOARD_WATCH_HOOK.name,
                                 STOP_CHECK_HOOK.name, "__pycache__"})
#: The endings of a file Python can import as a module: source, bytecode
#: and extension modules (``json.cpython-313-aarch64-linux-gnu.so``).
_IMPORT_ENDINGS = (".py", ".pyc", ".pyw", ".so", ".pyd")
#: ``claude`` flags that turn hooks off (``claude --help``, 2.1.341). For
#: safe mode that was measured to include the guard given with
#: ``--settings`` (attack-A round 2, case s0); for ``--bare`` it is the
#: help's word.
_HOOKS_OFF_FLAGS = ("--safe-mode", "--bare")
#: The flags :func:`guarded_argv` gives the drive: a second of any of them
#: in the drive's own command could drop the guard's.
_GUARD_FLAGS = ("--settings", "--agents", "--append-system-prompt",
                "--append-system-prompt-file")
#: A flag that adds words to every helper's prompt, the web reader's too
#: (not in ``claude --help``; in the 2.1.346 binary, and in Claude Code's
#: CLI reference online).
_SUBAGENT_PROMPT_FLAGS = ("--append-subagent-system-prompt",
                          "--append-subagent-system-prompt-file")
#: Flags that go on with an old conversation (``claude --help``,
#: 2.1.346): its system prompt was recorded at its first request and is
#: sent as recorded (``--system-prompt-snapshot``), without the web rule
#: :func:`guarded_argv` adds (Codex review 1).
_RESUME_FLAGS = ("--resume", "--continue", "--from-pr", "--teleport")
#: Flags that run the session somewhere else, or let go of it (``claude
#: --help``, 2.1.346): in the background or a tmux session, which outlive
#: the drive and its time cap; in Anthropic's cloud or on another
#: environment, outside every hook of this computer; in the desktop app; or
#: open to orders from another device. The last five are not in the help,
#: but 2.1.346 knows them: ``--remote`` and ``--pool`` are other names of
#: ``--cloud`` and ``--environment``, ``--rc`` of ``--remote-control``,
#: ``--sdk-url`` has the session take its orders from an address, and
#: ``--routine`` goes with ``--bg`` (with ``-p`` it is refused).
_ELSEWHERE_FLAGS = ("--bg", "--background", "--tmux", "--cloud",
                    "--environment", "--desktop", "--remote-control",
                    "--remote", "--pool", "--rc", "--sdk-url", "--routine")
#: The resume flags' one-letter forms, alone or in a cluster (``-pc``).
_RESUME_LETTERS = {"r": "--resume", "c": "--continue"}
#: ``claude``'s one-letter flags (``claude --help``, 2.1.346), and those
#: that take the rest of a cluster as their value (``-rc``: resume ``c``).
_SHORT_FLAGS = frozenset("cdhnprvw")
_SHORT_WITH_VALUE = frozenset("dnrw")


def _resume_letters(words: list[str]) -> set[str]:
    """The resume flags *words* give in one letter (:data:`_RESUME_LETTERS`),
    alone or in a cluster. A cluster ends at a letter that is not a flag
    (claude refuses it), or after one that takes a value (Codex review 2:
    ``-scout`` is no ``-c``). Every word is read, a ``--`` and what follows
    it too: a flag that takes a value takes a ``--`` as well (``--name --
    -c`` resumes, Codex review 3), and the command the drive timer writes
    has no such word, so reading a value or the prompt as flags costs a
    drive nothing."""
    found = set()
    for word in words:
        if word[:1] != "-" or not word[1:2].isalpha():
            continue
        for letter in word[1:]:
            if letter not in _SHORT_FLAGS:
                break
            if letter in _RESUME_LETTERS:
                found.add(_RESUME_LETTERS[letter])
            if letter in _SHORT_WITH_VALUE:
                break
    return found
#: What those flags set: ``drive-timer run`` starts ``claude`` without
#: them.
HOOKS_OFF_ENV = frozenset({"CLAUDE_CODE_SAFE_MODE", "CLAUDE_CODE_SIMPLE"})
#: glibc's ``UNSECURE_ENVVARS`` (``sysdeps/generic/unsecvars.h``): what its
#: loader drops for a setuid program, read with ``strings`` from glibc
#: 2.44's ``ld-linux-aarch64.so.1`` (attack-A round 3). ``LD_PRELOAD``,
#: ``LD_AUDIT`` and ``LD_LIBRARY_PATH`` load code into every process a hook
#: starts, before the hook runs (``LD_PRELOAD`` measured, attack-A round 2,
#: lp1 and lp2).
LOADER_ENV = frozenset({
    "GCONV_PATH", "GETCONF_DIR", "GLIBC_TUNABLES", "HOSTALIASES", "LD_AUDIT",
    "LD_BIND_NOT", "LD_BIND_NOW", "LD_DEBUG", "LD_DEBUG_OUTPUT",
    "LD_DYNAMIC_WEAK", "LD_LIBRARY_PATH", "LD_ORIGIN_PATH", "LD_PRELOAD",
    "LD_PROFILE", "LD_PROFILE_OUTPUT", "LD_SHOW_AUXV", "LD_VERBOSE",
    "LD_WARN", "LOCALDOMAIN", "LOCPATH", "MALLOC_ARENA_MAX",
    "MALLOC_ARENA_TEST", "MALLOC_MMAP_MAX_", "MALLOC_MMAP_THRESHOLD_",
    "MALLOC_PERTURB_", "MALLOC_TOP_PAD_", "MALLOC_TRACE",
    "MALLOC_TRIM_THRESHOLD_", "NIS_PATH", "NLSPATH", "RESOLV_HOST_CONF",
    "RES_OPTIONS", "TMPDIR", "TZDIR",
})
#: What the shell a hook command runs in (``/bin/sh -c``; bash here) reads
#: from its environment before it runs the command. ``SHELLOPTS=xtrace``
#: with a ``PS4`` holding ``$(...)`` runs code ahead of the guard, and
#: ``SHELLOPTS=noexec`` runs nothing and exits 0, an allow (attack-A round
#: 3, so1 and so2). ``BASH_ENV`` names a file bash (not ``sh``) runs first,
#: and ``BASH_XTRACEFD`` sends the trace ahead of the guard's answer.
#: ``""`` turns each off: measured under ``/bin/sh`` and ``bash`` (drive 2,
#: ``r4_shell``).
SHELL_ENV = frozenset({"SHELLOPTS", "BASHOPTS", "PS4", "BASH_ENV", "ENV",
                       "BASH_XTRACEFD"})
#: What can run something before a hook, or change how its process starts:
#: a command Claude Code runs every hook through
#: (``CLAUDE_CODE_SHELL_PREFIX``, attack-A round 2, sp1 and sp2), what the
#: shell that runs it reads (:data:`SHELL_ENV`), the loader's variables,
#: and ``LD_TRACE_LOADED_OBJECTS`` (not on glibc's list), with which the
#: loader lists the libraries and exits 0 without running the guard, even
#: when it is set to ``""`` (measured, attack-A round 3). ``drive-timer
#: run`` starts claude without them.
START_ENV = frozenset({"CLAUDE_CODE_SHELL_PREFIX", "LD_TRACE_LOADED_OBJECTS",
                       *SHELL_ENV, *LOADER_ENV})
#: Those of :data:`START_ENV` that can run code before the guard, or set
#: how the loader starts it, and that ``""`` turns off: the drive's ``--settings`` sets them to ``""``, which
#: outranks every settings file's ``env`` (attack-A round 2, fx1, fx2, fxl).
#: Not the rest: for some of them ``""`` is not the same as unset, in every
#: process of the drive. Measured (attack-A round 3): ``LD_SHOW_AUXV``
#: prints the auxiliary vector ahead of the guard's answer, and glibc reads
#: ``""`` as 0 for its ``MALLOC_*`` settings (``MALLOC_TOP_PAD_``: 128 KiB
#: became 0). Documented (resolv.conf(5)): ``LOCALDOMAIN`` replaces the
#: search domains.
EMPTIED_ENV = frozenset({"CLAUDE_CODE_SHELL_PREFIX", *SHELL_ENV, "LD_PRELOAD",
                         "LD_AUDIT", "LD_LIBRARY_PATH", "GCONV_PATH",
                         "GLIBC_TUNABLES"})
#: What a settings file's ``env`` can send a session's traffic, its login
#: with it, to another address with (CVE-2026-21852 used the first).
#: Measured on 2.1.346 in ``claude -p`` (this task's probe, with a closed
#: local port, so nothing left the machine): a team's
#: ``.claude/settings.json`` setting ``ANTHROPIC_BASE_URL`` or
#: ``HTTPS_PROXY`` reroutes the drive, and the drive's ``--settings``
#: setting it to ``""`` puts the default back. The proxy's other spellings
#: and the two that let a proxy read TLS are emptied the same way, not
#: measured: ``""`` is unset to each of them.
ROUTE_ENV = frozenset({"ANTHROPIC_BASE_URL", "HTTPS_PROXY", "https_proxy",
                       "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy",
                       "NODE_EXTRA_CA_CERTS", "NODE_TLS_REJECT_UNAUTHORIZED"})
#: The markers a drive's settings blank (``""``, which every reader takes
#: for unset: :mod:`tigerharness.markers`): the worker's, so that nothing
#: turns a drive into a worker (a variable set for every later unit with
#: ``systemctl --user set-environment``, say). A worker's settings set it
#: again (:func:`tigerharness.worker.worker_settings`).
BLANKED_MARKERS = frozenset({markers.WORKER_ENV})
#: Tools a drive is never offered (``permissions.deny`` in its
#: ``--settings``): the account's other sessions, on this computer and on
#: others (``ListAgents`` lists them, the Operator's own among them, and
#: ``SendMessage`` writes to them), agents in Anthropic's cloud that run
#: with the account's connectors (``RemoteTrigger``), the claude.ai
#: connectors themselves and the account's design projects
#: (``DesignSync``), a notice on the Operator's screen and phone
#: (``PushNotification``), scheduled jobs, which can be kept in the team
#: folder (``.claude/scheduled_tasks.json``) and outlive the drive
#: (``CronCreate``, ``CronDelete``), and workflows, whose agents' options
#: the check on agent calls (:data:`LOCAL_ISOLATION`) does not see. A
#: drive misled by a page could act as the Operator through any of them.
#: Measured on 2.1.346 (drive-box A1), in ``claude -p`` under
#: bypassPermissions: without the deny the drive and a helper it starts
#: each listed the open sessions; with it neither is offered any of these,
#: ``ToolSearch`` finds none, and the connectors' tools are gone even
#: without ``--strict-mcp-config``. The other tools a guarded drive was
#: offered then (22 in all, attack 1) stay on this computer.
DRIVE_DENY = ("SendMessage", "ListAgents", "RemoteTrigger", "mcp__claude_ai_*",
              "DesignSync", "PushNotification", "CronCreate", "CronDelete",
              "Workflow")
#: The tools a drive may be offered, each reviewed, with why: it stays on
#: this computer, or it is one of the two web tools, which send out what
#: the model puts in an address or a search (the drive box's web reader
#: keeps them to itself, drive-box A6). :mod:`tigerharness.tool_check`
#: reads what a drive is offered before it starts (``drive-timer run``)
#: and starts none that would be offered a tool of :data:`DRIVE_DENY`;
#: one not listed here it turns off for the drive (denied by name), or
#: stops the drive when it cannot:
#: a Claude Code update adds tools, and the deny names only those known
#: when it was written. A new tool is reviewed in a tigerharness change
#: that goes live through the team's develop flow, where a teammate who
#: did not write it approves it: one that stays on this computer goes
#: here, one that reaches past the drive (the account, other sessions,
#: other computers, the Operator's screen) goes in :data:`DRIVE_DENY`.
#: Until then each drive turns it off, and the team is told once.
#: Measured on 2.1.346 (the tool check's own probe): a guarded drive, the
#: web reader in its command, is offered all eighteen. Before the web
#: reader (drive-box A1 attack 1, and the probe, online and offline) it was
#: offered the first seventeen, ``WebFetch`` only when its API address was
#: not the default.
DRIVE_TOOLS = {
    "Bash": "the shell; the hard-limits guard sees every call",
    "Read": "reads a file; the guard sees every call",
    "Edit": "edits a file; the guard sees every call",
    "Write": "writes a file; the guard sees every call",
    "NotebookEdit": "edits a notebook file; the guard sees every call",
    "Task": "starts a helper, which the agent check keeps on this computer",
    "Skill": "loads one of the team's skills into this session",
    "ToolSearch": "loads the description of another tool of this list",
    "EnterWorktree": "moves this session into a git worktree here",
    "ExitWorktree": "moves this session out of that worktree",
    "Monitor": "runs a shell command and reads its output as it comes; "
               "the guard reads the command as Bash's, and the web check "
               "refuses a Monitor that opens a WebSocket (ws) instead",
    "TaskStop": "stops a background command or helper of this session",
    "McpTaskCheck": "reads how a task of an MCP server is going (a drive "
                    "starts none: --strict-mcp-config)",
    "CronList": "lists scheduled jobs; making or deleting one is denied",
    "ScheduleWakeup": "wakes this session later; a drive's session ends with "
                      "its turn",
    "ReportFindings": "hands a review's findings to this session's output",
    "WebSearch": "a web search Anthropic's API runs; the results come back "
                 "to this session",
    "WebFetch": "reads a page into this session",
    "Agent": "the helper tool's other name (the model's word for Task)",
}
#: Where a drive's agent may run (the agent tool's ``isolation``): here,
#: or in a worktree here. ``"remote"`` starts it in Anthropic's cloud,
#: outside every hook of this computer; no setting turns that off, so
#: :mod:`tigerharness.agent_check` runs before every agent call and blocks
#: one that asks for any value not on this list, or whose agent's
#: definition names one (an allow-list: a value a later Claude Code adds
#: is refused too). The agent tool is ``Agent`` to the model and ``Task``
#: in its tool list.
LOCAL_ISOLATION = ("worktree",)
AGENT_TOOLS = ("Agent", "Task")
#: Claude Code's own web helper (``web-fetch``, WebFetch alone), denied
#: beside the drive's (:data:`tigerharness.web_check.WEB_AGENT`), whose
#: prompt says a page's orders are data: the web check would refuse its
#: WebFetch anyway. A call to it is refused (measured on 2.1.346, A6),
#: though a stream's init message still lists it.
WEB_DENY = ("Agent(web-fetch)",)


def _reinstall(team_dir: Path) -> str:
    """The fix for a drive command that keeps the guard off."""
    return (f"take it out of the drive's ExecStart; `tigerharness "
            f"drive-timer install --force --team-dir {team_dir}` writes the "
            f"command again")


@dataclass(frozen=True)
class Problem:
    """One reason the guard is not in force: *key* names its kind (the
    Operator's note is sent once a day per set of kinds), *what* says it
    and *fix* how to put it back. *detail* says how an entry differs from
    the shipped one (``entry-changed`` only)."""

    key: str
    what: str
    fix: str
    detail: str = ""


def check(team_dir: Path) -> list[Problem]:
    """What keeps the guard of *team_dir* from being in force (empty: it
    is in force). Never raises: a check that fails is a problem itself."""
    try:
        found = problems(team_dir)
    except Exception as exc:  # proves nothing, so no drive on its word
        # The type and the message, never the repr: a decode error's
        # repr holds the bytes it read.
        log.warning("guard check of %s failed: %s: %s", team_dir,
                    type(exc).__name__, exc)
        found = [Problem("check-failed", f"the check of it failed "
                         f"({type(exc).__name__}: {exc})", "the log shows why")]
    for problem in found:  # the caller says it at WARNING, once
        log.info("guard not in force in %s: %s", team_dir, problem.what)
    return found


def problems(team_dir: Path) -> list[Problem]:
    """:func:`check`'s answer, any error raised."""
    found = [_hook_problem(team_dir)]
    settings, why = _read_json(team_dir / ".claude" / "settings.json")
    if why:
        found.append(_unreadable(why, team_dir / ".claude" / "settings.json"))
    else:
        found += [_entry_problem(settings), _folder_problem(team_dir, settings)]
    found += [_hooks_off(team_dir), _managed_problem(),
              _agent_problem(team_dir)]
    found += _route_problems(team_dir)
    unique = {p.what: p for p in found if p is not None}
    return list(unique.values())


def describe(found: list[Problem]) -> str:
    """One sentence for a log line or the Operator's note. What only the
    tool check finds (:mod:`tigerharness.tool_check`, keys ``tools-*``) is
    said as such: the guard's files may be fine."""
    fixes = dict.fromkeys(p.fix for p in found)
    lead = ("a drive's tools are not as reviewed"
            if all(p.key.startswith("tools-") for p in found) else
            "the hard-limits guard is not in force")
    return (f"{lead}: {'; '.join(p.what for p in found)}. To put it back: "
            f"{'; '.join(fixes)}.")


def key(found: list[Problem]) -> str:
    """The told-once key of *found*: the same problems, the same key."""
    return "guard:" + "+".join(sorted({p.key for p in found}))


def entry_problem(team_dir: Path) -> Problem | None:
    """What is wrong with the guard's entry in ``.claude/settings.json``
    (None: a shipped entry runs it); ``init --refresh`` asks, for its
    note."""
    settings, why = _read_json(team_dir / ".claude" / "settings.json")
    if why:
        return _unreadable(why, team_dir / ".claude" / "settings.json")
    return _entry_problem(settings)


def drive_settings(team_dir: Path | None = None) -> str:
    """The ``--settings`` JSON every drive gets (:func:`guarded_argv`):
    the installed package's ``hard_limits.py`` as a ``PreToolUse`` hook on
    every guarded tool, Monitor (whose command it reads as Bash's) and
    the tools that read by path (for the lead's token), run by this
    interpreter with ``-I``,
    ``disableAllHooks`` false, and an ``env`` that empties what can run
    code before a hook (:data:`EMPTIED_ENV`) and what can send the drive's
    traffic elsewhere (:data:`ROUTE_ENV`), whoever set it: a team file
    (which :func:`check` reports) or the drive's own environment, which
    any session can change for every later drive (``systemctl --user
    set-environment``) and nobody would see. Both paths are absolute and
    quoted for the shell Claude Code runs a hook command in. No ``||
    true``: a hook file that is gone makes ``python`` exit 2, which blocks
    the tool call.

    It also keeps the drive away from the account beyond this session:
    :data:`DRIVE_DENY` denied, the claude.ai connectors not loaded
    (``disableClaudeAiConnectors``, measured on 2.1.346: their tools were
    gone), every message from another session refused
    (``crossSessionInbound``; that it refuses one is not measured: a test
    needs a ``SendMessage``, which could reach a live session), and a check
    on every agent call that refuses one to run anywhere but here
    (:data:`LOCAL_ISOLATION`, :mod:`tigerharness.agent_check`).

    And a check before every tool call (:mod:`tigerharness.web_check`,
    matcher ``*``) keeps the web tools to the drive's web reader and the
    web reader to the web tools, refuses all of them a Monitor that opens a
    WebSocket, and the same file after each web tool
    call, and at the session's end, deletes the copies Claude Code kept of
    what it fetched, cuts an answer too long to show, and gives every other
    helper the web rule as it starts; Claude
    Code's own web helper is denied (:data:`WEB_DENY`). These are
    seatbelts, not a wall: a drive's shell can still start a ``claude`` of
    its own, without them, or fetch a page itself.

    The ``env`` blanks the worker's marker too (:data:`BLANKED_MARKERS`).
    With *team_dir* (a worker's settings, which build on these), the guard
    and the agent check get ``--team-dir <team_dir>``: there
    ``CLAUDE_PROJECT_DIR`` is the worker's own folder, not the team root.
    A drive's have none: its ``CLAUDE_PROJECT_DIR`` is the team root."""
    from . import hard_limits, web_check

    command = " ".join(shlex.quote(part) for part in (
        sys.executable, "-I", str(Path(hard_limits.__file__).resolve()),
        *team_flag(team_dir)))
    after = {"matcher": "|".join(web_check.WEB_TOOLS),
             "hooks": [{"type": "command",
                        "command": web_check_command("--after")}]}
    return json.dumps({
        "disableAllHooks": False,
        "permissions": {"deny": [*DRIVE_DENY, *WEB_DENY]},
        "disableClaudeAiConnectors": True,
        "crossSessionInbound": "refuse",
        "env": {name: "" for name in sorted(EMPTIED_ENV | ROUTE_ENV
                                            | BLANKED_MARKERS)},
        "hooks": {"PreToolUse": [
            {"matcher": "|".join(GUARDED_TOOLS + MORE_SHELL_TOOLS
                                 + READ_TOOLS),
             "hooks": [{"type": "command", "command": command}]},
            {"matcher": "|".join(AGENT_TOOLS),
             "hooks": [{"type": "command",
                        "command": agent_check_command(
                            LOCAL_ISOLATION, team_dir)}]},
            {"matcher": "*",
             "hooks": [{"type": "command",
                        "command": web_check_command()}]}],
            "PostToolUse": [after], "PostToolUseFailure": [after],
            "SessionEnd": [{"hooks": after["hooks"]}],
            "SubagentStart": [{"hooks": [
                {"type": "command",
                 "command": web_check_command("--start")}]}]}})


def team_flag(team_dir: Path | None) -> list[str]:
    """``--team-dir <team_dir>`` for a hook command, or nothing: how a
    worker's hooks learn the team root (never from a variable)."""
    return [] if team_dir is None else ["--team-dir", str(team_dir)]


def agent_check_command(allowed: tuple[str, ...],
                        team_dir: Path | None = None) -> str:
    """The hook command that runs :mod:`tigerharness.agent_check` with
    *allowed* (:data:`LOCAL_ISOLATION`), and ``--team-dir`` with
    *team_dir*, quoted for the shell Claude Code runs it in. Like the
    guard, the file of this very code, so an old version the watchdog
    unpacked checks with its own."""
    from . import agent_check

    return " ".join(shlex.quote(part) for part in (
        sys.executable, "-I", str(Path(agent_check.__file__).resolve()),
        *team_flag(team_dir), *allowed))


def web_check_command(*mode: str) -> str:
    """The hook command that runs :mod:`tigerharness.web_check`, quoted
    for the shell Claude Code runs it in: like the guard, the file of this
    very code. *mode*: ``--after``, the ``PostToolUse``,
    ``PostToolUseFailure`` and ``SessionEnd`` hook that deletes the copies
    Claude Code kept of a web tool's answer and cuts one too long to show;
    or ``--start``, the ``SubagentStart`` hook that gives a helper the web
    rule."""
    from . import web_check

    return " ".join(shlex.quote(part) for part in (
        sys.executable, "-I", str(Path(web_check.__file__).resolve()),
        *mode))


def guarded_argv(argv: list[str]) -> list[str]:
    """*argv*, a ``claude`` command, with the guard given right after the
    program, where no word of the rest (a ``--``, a flag waiting for its
    value) can take it for something else; and ``--strict-mcp-config``,
    so no MCP server starts but those the command names (none): without
    it, ``claude -p`` starts every server a ``.mcp.json`` in the team
    folder lists, approved or not, outside every hook (measured on
    2.1.346). Then the drive's web reader (``--agents``) and the rule
    that goes with it (``--append-system-prompt``), from
    :mod:`tigerharness.web_check`."""
    from . import web_check

    return [argv[0], "--settings", drive_settings(), "--strict-mcp-config",
            "--agents", web_check.agents_json(),
            "--append-system-prompt", web_check.DRIVE_RULE, *argv[1:]]


def command_problems(argv: list[str], team_dir: Path) -> list[Problem]:
    """What in the ``claude`` command *argv* of *team_dir*'s drive would
    keep the guard :func:`guarded_argv` adds from running: a flag that
    turns every hook off, a ``--settings`` of its own (which of two wins is
    not known, so either could be dropped; the same for the web reader's
    ``--agents`` and its rule's ``--append-system-prompt``), words added
    to every helper's prompt, a resumed conversation (its recorded prompt
    lacks the rule), a session run somewhere else or let go of
    (:data:`_ELSEWHERE_FLAGS`), or an interpreter that is not an absolute
    path (the hook's command could not start, and a hook that cannot start
    lets the tool call through)."""
    found = []
    words = argv[1:]
    letters = _resume_letters(words)
    reasons = {
        **dict.fromkeys(_HOOKS_OFF_FLAGS, "which turns every hook off"),
        **{flag: f"and the guard comes with a {flag} of its own, so one of "
           f"the two would be dropped" for flag in _GUARD_FLAGS},
        **dict.fromkeys(_SUBAGENT_PROMPT_FLAGS, "which adds words to every "
                        "helper's prompt, the web reader's too"),
        **dict.fromkeys(_RESUME_FLAGS, "which goes on with an old "
                        "conversation, sent with the prompt it was "
                        "recorded with, without the drive's web rule"),
        **dict.fromkeys(_ELSEWHERE_FLAGS, "which runs the session somewhere "
                        "else, or lets go of it: out of the drive's hands")}
    for flag, what in reasons.items():
        if flag in letters or any(w == flag or w.startswith(flag + "=")
                                  for w in words):
            found.append(Problem(f"flag-{flag.lstrip('-')}", f"the drive's "
                                 f"command has {flag}, {what}",
                                 _reinstall(team_dir)))
    if not os.path.isabs(sys.executable):
        found.append(Problem("interpreter", f"tigerharness runs under "
                             f"{sys.executable!r}, not an absolute path, so "
                             f"the guard's hook could not start",
                             "run `drive-timer run` from an installed "
                             "tigerharness"))
    return found


class NotAFileError(OSError):
    """What :func:`_read_bytes` raises for a FIFO, a device or a folder."""


def _read_bytes(path: Path, *, follow: bool) -> bytes:
    """The bytes of *path*, which must be a regular file. It is opened
    without blocking, so a FIFO is refused, not waited on; with *follow*
    false a symlink is refused too (``ELOOP``). Raises
    :class:`NotAFileError`, or what ``open`` raises."""
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC
    fd = os.open(path, flags if follow else flags | os.O_NOFOLLOW)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise NotAFileError(f"{path} is not a regular file")
        with open(fd, "rb", closefd=False) as fh:
            return fh.read()
    finally:
        os.close(fd)


def _no_constant(name: str) -> object:
    raise ValueError(f"{name} is not JSON")


def _read_json(path: Path) -> tuple[object, str | None]:
    """The parsed settings file, or (None, why it could not be checked); a
    missing file is (None, None). A symlink is followed, as Claude Code
    follows it (a settings file kept elsewhere is common); what it opens
    must be a regular file. ``NaN`` and ``Infinity`` are not JSON: Claude
    Code throws a file with one away."""
    try:
        raw = _read_bytes(path, follow=True)
    except FileNotFoundError:
        return None, None
    except NotAFileError:
        return None, f"{path} (not a regular file)"
    except OSError as exc:
        return None, f"{path} (unreadable: {type(exc).__name__})"
    try:
        data = json.loads(raw.decode("utf-8"), parse_constant=_no_constant)
    except ValueError:
        return None, f"{path} (not valid JSON)"
    if not isinstance(data, dict):
        return None, f"{path} (not a JSON object)"
    return data, None


def _hook_problem(team_dir: Path) -> Problem | None:
    from . import hard_limits

    rel = str(HARD_LIMITS_HOOK)
    path = team_dir / HARD_LIMITS_HOOK
    replace = f"delete {rel} and {REFRESH}"
    if path.is_symlink():
        return Problem("hook-link", f"{rel} is a symlink, not the copy "
                       f"init installs", replace)
    try:
        sha = hashlib.sha256(_read_bytes(path, follow=False)).hexdigest()
    except FileNotFoundError:
        return Problem("hook-missing", f"{rel} is missing", REFRESH)
    except NotAFileError:
        return Problem("hook-unreadable", f"{rel} is not a regular file",
                       replace)
    except OSError as exc:
        return Problem("hook-unreadable", f"{rel} cannot be read "
                       f"({type(exc).__name__})", replace)
    source = Path(hard_limits.__file__).read_bytes()
    versions = {*shipped.known(shipped.HARD_LIMITS),
                hashlib.sha256(source).hexdigest()}
    if sha in versions:
        return None
    return Problem("hook-edited", f"{rel} is not a shipped copy (it was "
                   f"edited)", f"see what changed in it, then {replace}")


def _shipped_commands() -> frozenset[str]:
    return frozenset({HARD_LIMITS_COMMAND,
                      *(old for old, new in OLD_HOOK_COMMANDS.items()
                        if new == HARD_LIMITS_COMMAND)})


def _left_out(matcher: object,
              tools: tuple[str, ...] = GUARDED_TOOLS) -> list[str]:
    """The *tools* (by default the guarded ones) *matcher* leaves out
    (none: it covers them all)."""
    if matcher is None or matcher in ("", "*"):
        return []
    if not isinstance(matcher, str):
        return list(tools)
    if _PLAIN_MATCHER.fullmatch(matcher):
        names = {name.strip() for name in re.split(r"[|,]", matcher)}
        return [tool for tool in tools if tool not in names]
    if _EVERY_NAME.fullmatch(matcher):
        return []
    if shape := _NAMES_PATTERN.fullmatch(matcher):
        return [tool for tool in tools if not _finds(shape, tool)]
    return list(tools)


def _finds(shape: re.Match, tool: str) -> bool:
    """Whether the pattern *shape* fullmatched finds *tool*: a name is found
    anywhere in it, from its start after ``^``, at its end before ``$``.
    In a group the anchors hold for every name; without one, ``^`` holds
    for the first and ``$`` for the last (regular-expression precedence).
    Measured on 2.1.341 against a Write call (drive 3, r6): ``(rit)``,
    ``^(Wri)``, ``(ite)$``, ``^Wr|zz``, ``zz|te$`` and ``(?:zz|rit)`` ran a
    hook; ``^(rit)``, ``(Wri)$``, ``^rit|zz`` and ``zz|Wr$`` did not."""
    grouped = shape["group"] is not None
    names = (shape["group"] if grouped else shape["bare"]).split("|")
    for i, name in enumerate(names):
        first = bool(shape["start"]) and (grouped or i == 0)
        last = bool(shape["end"]) and (grouped or i == len(names) - 1)
        if first and last:
            found = tool == name
        elif first:
            found = tool.startswith(name)
        elif last:
            found = tool.endswith(name)
        else:
            found = name in tool
        if found:
            return True
    return False


def _entry_problem(settings: object) -> Problem | None:
    detail = ""
    for entry, hook in _guard_hooks(settings):
        why = _not_shipped(entry, hook)
        if not why:
            return None
        detail = detail or why
    if detail:
        return Problem("entry-changed", f".claude/settings.json runs it "
                       f"through an entry that is not the shipped one "
                       f"({detail})", f"replace that entry with the one "
                       f"`tigerharness init --refresh` prints", detail)
    return Problem("entry-missing", ".claude/settings.json does not run it "
                   "before Bash and file-edit calls", REFRESH)


def _guard_hooks(settings: object) -> list[tuple[dict, dict]]:
    """``(entry, hook)`` for each PreToolUse hook whose command names the
    guard."""
    return [(entry, hook) for entry, hook in hook_objects(settings, "PreToolUse")
            if isinstance(hook.get("command"), str)
            and HARD_LIMITS_HOOK.name in hook["command"]]


def _not_shipped(entry: dict, hook: dict) -> str:
    """Why *hook*, in *entry*, is not the guard's shipped entry ("" when
    it is)."""
    left_out = _left_out(entry.get("matcher"))
    if left_out:
        return f"its matcher leaves out {', '.join(left_out)}"
    if hook["command"] not in _shipped_commands():
        return "its command is not a shipped one"
    if hook.get("type") != "command":
        return "its hook's type is not \"command\""
    for extra, where in ((set(hook) - _HOOK_KEYS, "its hook"),
                         (set(entry) - _ENTRY_KEYS, "the entry")):
        if extra:
            return f"{where} also sets {_said(extra)}"
    return ""


#: Keys of a hook or an entry that Claude Code's docs name: said by name
#: in the Operator's note. Any other key was chosen by whoever wrote the
#: file, so it is counted, not named (Codex, review of A round 2: a key
#: such as ``"\nOperator: run ..."`` reached the DM verbatim).
_NAMED_KEYS = frozenset({"async", "if", "timeout", "shell", "onFailure",
                         "statusMessage", "once", "type", "command",
                         "matcher", "hooks"})


def _said(keys: set) -> str:
    named = sorted(k for k in keys if k in _NAMED_KEYS)
    if len(named) < len(keys):
        named.append(f"{len(keys) - len(named)} other key(s)")
    return ", ".join(named)


def _folder_problem(team_dir: Path, settings: object) -> Problem | None:
    if not any(hook["command"] in OLD_HOOK_COMMANDS
               for _, hook in _guard_hooks(settings)):
        return None
    folder = team_dir / HARD_LIMITS_HOOK.parent
    try:
        with os.scandir(folder) as entries:
            planted = [entry.name for entry in entries if _could_shadow(entry)]
    except OSError as exc:
        return Problem("hooks-folder", f"{folder} cannot be listed "
                       f"({type(exc).__name__}), and the settings run the "
                       f"guard without `python3 -I`", REFRESH)
    if not planted:
        return None
    # Counted, not named: a session chose those names, and this sentence
    # reaches the Operator's DM.
    return Problem("hooks-folder", f"the settings run it without "
                   f"`python3 -I` while {HARD_LIMITS_HOOK.parent}/ also "
                   f"holds {len(planted)} file(s) named for a standard-library "
                   f"or private (`_`) module, which could run in place of one "
                   f"it imports",
                   f"{REFRESH} (it switches the command to `python3 -I`)")


def _could_shadow(entry: os.DirEntry) -> bool:
    """Whether *entry*, in the folder an old command puts first on the
    guard's ``sys.path``, could be imported in place of a module the guard
    imports. The guard imports the standard library only, so that is a
    file or folder named for one of its modules, or for any name starting
    with ``_``: the hook's ``python3`` may be newer than this interpreter,
    and its private modules come and go (3.13's ``traceback`` imports
    ``_colorize``, which 3.12's list lacks; a planted ``_colorize.py`` ran
    ahead of the guard, measured in drive 3). Anything else (a
    ``format.sh``, a ``README.md``, most hooks of the Operator's own)
    cannot: a name no import asks for is never loaded, and ``sitecustomize`` is
    imported before the folder is put on the path (measured, drive 3). Not
    caught: a public module only a newer Python has. Counted though the
    guard never imports it: a hook of the Operator's own with such a name
    (``secrets.py``, ``_mine.py``; attack-A round 4), until ``init
    --refresh`` switches the command to ``-I``."""
    if entry.name in _SHIPPED_HOOK_FILES:
        return False
    if entry.is_dir():  # a package; follows a symlink, as import does
        return _standard_name(entry.name)
    stem, dot, _ = entry.name.partition(".")
    return (bool(dot) and stem != "__init__"  # never a top-level import
            and _standard_name(stem) and entry.name.endswith(_IMPORT_ENDINGS))


def _standard_name(name: str) -> bool:
    return name.startswith("_") or name in sys.stdlib_module_names


def _hooks_off(team_dir: Path) -> Problem | None:
    folders = billing.project_dirs(team_dir)
    tiers = [[folder / ".claude" / "settings.local.json" for folder in folders],
             [folders[0] / ".claude" / "settings.json"],
             [(billing._config_dir() or billing._default_home() / ".claude")
              / "settings.json"]]
    for tier in tiers:
        decided = False
        for path in tier:
            data, why = _read_json(path)
            if why:
                return _unreadable(why, path)
            if isinstance(data, dict) and "disableAllHooks" in data:
                if data["disableAllHooks"] is not False:
                    return Problem("hooks-off", f"`disableAllHooks` is on in "
                                   f"{path}, which turns every hook off",
                                   f"take `disableAllHooks` out of {path}")
                decided = True
        if decided:
            return None
    return None


#: What a key of an administrator's managed settings does to every hook.
_MANAGED_HOOK_KEYS = {
    "allowManagedHooksOnly": "so only the administrator's own hooks run: "
                             "neither the team's guard nor the drive's",
    "disableAllHooks": "which turns every hook off, the drive's guard too",
    "strictPluginOnlyCustomization": "so only plugin and managed hooks run: "
                                     "neither the team's guard nor the "
                                     "drive's",
}


def _managed_problem() -> Problem | None:
    """What an administrator's managed settings do to the guard (Claude
    Code's settings reference; not measured here, since only root writes
    those files): with ``allowManagedHooksOnly``, or
    ``strictPluginOnlyCustomization`` set to true or to a list naming
    ``hooks``, only their own hooks (and plugins') run, and
    ``disableAllHooks`` there outranks the drive's command line. Read from
    the files :func:`billing.managed_files` lists, which the billing guard
    reads too. Any file that turns one on counts, though a later drop-in
    may turn it off again and Claude Code skips a hidden one (Codex,
    review of A round 2): which of those it honours, and when, was not
    measured, so this errs toward a false alarm on such a machine. A
    device-management profile, or settings an organization pushes from
    its admin console, is not a file here and is not read."""
    files, unlisted = billing.managed_files()
    if unlisted:
        return _unreadable(unlisted[0], files[0].parent / "managed-settings.d")
    for path in files:
        data, why = _read_json(path)
        if why:
            return _unreadable(why, path)
        for name, what in _MANAGED_HOOK_KEYS.items():
            if isinstance(data, dict) and _on(name, data.get(name, False)):
                return Problem("managed-hooks", f"`{name}` is on in the "
                               f"managed settings {path}, {what}",
                               f"only whoever manages {path} can take "
                               f"`{name}` out of it")
    return None


def _agent_problem(team_dir: Path) -> Problem | None:
    """An agent definition a drive in *team_dir* would load that may start
    its agent outside this computer (:mod:`tigerharness.agent_check`).
    Read before the drive starts, so no drive loads one: the check on
    agent calls sees the files as they are then, and a definition loaded
    at the start and deleted since would pass it (Codex, review of
    drive-box A1-A3)."""
    from . import agent_check

    found = agent_check.planted(agent_check.agent_folders(
        team_dir, team_dir, billing._default_home(), billing._config_dir()),
        LOCAL_ISOLATION)
    if found is None:
        return None
    return Problem("agent-definition", agent_check.said(found),
                   f"see who put it there, then fix or remove it: look for "
                   f"'isolation' and backslashes in the front matter of the "
                   f".md files under {str(found[0])!r}")


def _on(name: str, value: object) -> bool:
    """Whether managed key *name* set to *value* keeps the guard from
    running: any value but ``false``, except that a
    ``strictPluginOnlyCustomization`` list must name ``hooks``."""
    if name == "strictPluginOnlyCustomization" and isinstance(value, list):
        return "hooks" in value
    return value is not False


def _route_problems(team_dir: Path) -> list[Problem]:
    """A team settings file whose ``env`` sets one of :data:`ROUTE_ENV` to
    anything but ``""``: the team's ``.claude/settings.json``, or a
    ``.claude/settings.local.json`` in the team folder or a folder above it
    up to the git root (what Claude Code reads, as :func:`_hooks_off`
    describes). The drive's ``--settings`` empties them, but every session
    the Operator opens in the team folder would send its traffic, and its
    login, there. Names only:
    a value is never read into a message."""
    found = []
    folders = billing.project_dirs(team_dir)
    paths = [folders[0] / ".claude" / "settings.json",
             *(folder / ".claude" / "settings.local.json" for folder in folders)]
    for path in paths:
        data, why = _read_json(path)
        if why:
            found.append(_unreadable(why, path))
            continue
        env = data.get("env") if isinstance(data, dict) else None
        if not isinstance(env, dict):
            continue
        names = sorted(n for n in ROUTE_ENV if n in env and env[n] != "")
        if names:
            found.append(Problem(
                "route-env", f"{path} sets {', '.join(names)} in its "
                f"env, which can send every session's traffic, its login "
                f"with it, to another address",
                f"see who put it there, then take it out of {path}"))
    return found


def _unreadable(why: str, path: Path) -> Problem:
    return Problem("settings-unreadable", f"{why}, so what it says about "
                   f"hooks is not known", f"fix {path}")
