"""The files Claude Code reads in a team's folder: the adapter's ``setup``.

``tigerharness init`` makes what every team has (the folders, the roster,
``AGENTS.md``, the journal, the notebooks, the skills); this file adds what
only Claude Code reads:

- ``CLAUDE.md``, which imports ``AGENTS.md``;
- ``.claude/settings.json``, which starts the team's three hooks, and the
  copies of their files in ``.claude/hooks/``: the hard-limits guard
  (:mod:`tigerharness.hard_limits`), the board watch (``board_watch.py``
  beside this file) and the stop check (:mod:`tigerharness.stop_check`);
- in a team with a teammate on another vendor, ``Agent(<Name>)`` for them in
  ``permissions.deny`` of that file, and ``.claude/not-offered``, which names
  the ones init wrote (:func:`_offer`);
- ``autoMemoryDirectory`` in ``.claude/settings.local.json``, which loads
  the default persona's notebook.

:func:`create` writes them for a new team and :func:`refresh`, for ``init
--refresh``, brings an existing team's up to date. Neither loses an edit: a
hook file that matches no shipped version, a command or an entry made by
hand and any other key of a settings file stay as they are, and a refresh
says what is left to do by hand.
"""
from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tigerharness import layout, shipped, vendors
from tigerharness.init import (
    _AGENT_NAME_RE, _ChangedUnderUs, _install_hook_copy, _replace_file, _write_if_missing,
)
from tigerharness.vendors.answers import Notebook, Refreshed

log = logging.getLogger("tigerharness.vendors.claude.setup")

#: The team's settings, relative to its root: checked in, so nothing in it
#: is this machine's.
SETTINGS = Path(".claude") / "settings.json"

#: ``CLAUDE.md``: a thin pointer that imports AGENTS.md so Claude Code auto-loads
#: the same vendor-neutral source. All actual guidance lives in AGENTS.md.
_CLAUDE_MD = """\
# {team} team

Single source of truth is `AGENTS.md` (the vendor-neutral session
bootstrap). It is imported below so Claude Code loads it automatically in
every session that starts in this folder. Do not duplicate guidance here --
edit `AGENTS.md`.

@AGENTS.md
"""

#: The team's hard-limits guard (ADR 0014): ``tigerharness.hard_limits``
#: copied into the team and run by Claude Code before every Bash and
#: file-edit call. Standard library only, so the system ``python3`` runs it.
#: ``-I`` (isolated, as for every hook here): the hook's own folder is not
#: on ``sys.path`` and ``PYTHON*`` variables are ignored, so a ``json.py``
#: planted next to it cannot run in place of the module it imports.
#: ``|| true``: a missing or broken guard file must not block every tool
#: call (``python3 missing.py`` exits 2, and exit 2 blocks).
HARD_LIMITS_HOOK = Path(".claude") / "hooks" / "hard-limits.py"
HARD_LIMITS_COMMAND = 'python3 -I "$CLAUDE_PROJECT_DIR/.claude/hooks/hard-limits.py" || true'
#: The tools the guard must run before; ``drive-timer run`` refuses a drive
#: when the guard's matcher leaves one out (:mod:`tigerharness.guard_check`).
GUARDED_TOOLS = ("Bash", "Edit", "Write", "MultiEdit", "NotebookEdit")
#: The tools the guard also runs before, where it refuses only the lead's
#: token (``hard_limits.READ_TOOLS``). A drive needs no matcher to name
#: them: a team's entry from before them does not.
READ_TOOLS = ("Read", "Grep", "Glob")
#: The tools besides Bash whose ``command`` runs in a shell, which the
#: guard reads as a Bash line (``hard_limits.SHELL_TOOLS``). A drive needs
#: no matcher to name them either.
MORE_SHELL_TOOLS = ("Monitor",)
HARD_LIMITS_HOOK_ENTRY: dict = {
    "matcher": "|".join(GUARDED_TOOLS + MORE_SHELL_TOOLS + READ_TOOLS),
    "hooks": [{
        "type": "command",
        "command": HARD_LIMITS_COMMAND,
    }],
}

# A team guard whose hash is a shipped version of hard_limits.py
# (``shipped.known(shipped.HARD_LIMITS)``) was never edited, so install and
# --refresh replace it with the current source; a guard matching none is
# hand-edited and left alone. The landing registers each version it puts
# live (see :mod:`tigerharness.shipped`): a change to hard_limits.py rolls
# nothing here.


def install_hard_limits_hook(team_dir: Path) -> str:
    """Bring the team's guard file current. Returns what happened:
    ``"created"`` (it was missing), ``"updated"`` (it matched an earlier
    ship, so it was replaced), ``"current"`` (already the shipped source)
    or ``"hand-edited"`` (it matches no ship: left alone)."""
    from tigerharness import hard_limits

    return _install_hook_copy(Path(hard_limits.__file__),
                              team_dir / HARD_LIMITS_HOOK,
                              shipped.known(shipped.HARD_LIMITS))


#: The board watch (:mod:`tigerharness.vendors.claude.board_watch`), copied into the team
#: and started by Claude Code when a session opens. ``asyncRewake``: it runs
#: in the background, and its exit code 2 wakes the session with the board
#: update it printed. ``timeout`` must stay equal to
#: ``board_watch.HOOK_TIMEOUT_S``: Claude Code kills the hook at its timeout,
#: so the watch ends just before it. No ``|| true`` here, unlike the guard:
#: that would turn the waking exit code 2 into 0.
BOARD_WATCH_HOOK = Path(".claude") / "hooks" / "board-watch.py"
BOARD_WATCH_COMMAND = 'python3 -I "$CLAUDE_PROJECT_DIR/.claude/hooks/board-watch.py" --hook'
BOARD_WATCH_HOOK_ENTRY: dict = {
    "hooks": [{
        "type": "command",
        "command": BOARD_WATCH_COMMAND,
        "asyncRewake": True,
        "timeout": 86400,
    }],
}

# The board watch's shipped versions are ``shipped.known(shipped.BOARD_WATCH)``,
# as for the guard.


def install_board_watch_hook(team_dir: Path) -> str:
    """Bring the team's board-watch file current; the same answers as
    :func:`install_hard_limits_hook`."""
    from . import board_watch

    return _install_hook_copy(Path(board_watch.__file__),
                              team_dir / BOARD_WATCH_HOOK,
                              shipped.known(shipped.BOARD_WATCH))


#: The stop check (:mod:`tigerharness.stop_check`), copied into the team
#: and run by Claude Code after every tool call, where it adds a message
#: once the Operator asked to stop the task the session works on. ``|| true``
#: as for the guard: a missing file must not trouble every tool call.
STOP_CHECK_HOOK = Path(".claude") / "hooks" / "stop-check.py"
STOP_CHECK_COMMAND = 'python3 -I "$CLAUDE_PROJECT_DIR/.claude/hooks/stop-check.py" || true'

#: Every command an earlier tigerharness wrote into ``.claude/settings.json``
#: for one of the three hooks, and the command that replaces it.
#: ``init --refresh`` swaps a command that is exactly one of these for its
#: replacement (:func:`migrate_hook_commands`); any other command naming a
#: hook was made by hand and is left alone. ``drive-timer run`` accepts the
#: guard's old forms too (:mod:`tigerharness.guard_check`), so a team runs
#: between an upgrade and its refresh. **When a shipped command changes,
#: add the old one here.**
OLD_HOOK_COMMANDS: dict[str, str] = {
    # 2026-12-08 (caf2505): the guard, before `|| true`.
    'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/hard-limits.py"':
        HARD_LIMITS_COMMAND,
    # 2026-12-08 (3afcbd7) to 2026-12-11: before `-I`.
    'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/hard-limits.py" || true':
        HARD_LIMITS_COMMAND,
    # 2026-12-09 (f167b7f) to 2026-12-11: before `-I`.
    'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/board-watch.py" --hook':
        BOARD_WATCH_COMMAND,
    # 2026-12-09 (3ab8719) to 2026-12-11: before `-I`.
    'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/stop-check.py" || true':
        STOP_CHECK_COMMAND,
}
STOP_CHECK_HOOK_ENTRY: dict = {
    "hooks": [{
        "type": "command",
        "command": STOP_CHECK_COMMAND,
        "timeout": 10,
    }],
}

# The stop check's shipped versions are ``shipped.known(shipped.STOP_CHECK)``,
# as for the guard.


def install_stop_check_hook(team_dir: Path) -> str:
    """Bring the team's stop-check file current; the same answers as
    :func:`install_hard_limits_hook`."""
    from tigerharness import stop_check

    return _install_hook_copy(Path(stop_check.__file__),
                              team_dir / STOP_CHECK_HOOK,
                              shipped.known(shipped.STOP_CHECK))


def _hard_limits_commands(team_dir: Path) -> list[str]:
    """The PreToolUse hook commands in ``.claude/settings.json`` that run
    the guard. Anything malformed on the way reads as none."""
    return _hook_commands(team_dir, "PreToolUse", HARD_LIMITS_HOOK.name)


def _hook_commands(team_dir: Path, event: str, script: str) -> list[str]:
    """The *event* hook commands in ``.claude/settings.json`` that name
    *script*. Anything malformed on the way reads as none."""
    try:
        settings = json.loads(
            (team_dir / SETTINGS).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return []
    commands = [str(h.get("command", ""))
                for _, h in hook_objects(settings, event)]
    return [c for c in commands if script in c]


def hook_objects(settings: object,
                 event: str | None = None) -> Iterator[tuple[dict, dict]]:
    """``(entry, hook)`` for each hook object of a parsed settings file:
    the *event* ones, or every event's. A part that is not the shape
    Claude Code reads (``{"hooks": {EVENT: [{"hooks": [{...}]}]}}``) is
    passed over."""
    def pick(obj: object, key: str, kind: type) -> Any:
        value = obj.get(key) if isinstance(obj, dict) else None
        return value if isinstance(value, kind) else kind()

    hooks = pick(settings, "hooks", dict)
    for name, entries in hooks.items():
        if event is not None and name != event:
            continue
        for entry in entries if isinstance(entries, list) else []:
            for hook in pick(entry, "hooks", list):
                if isinstance(hook, dict):
                    yield entry, hook


def _board_watch_off(team_dir: Path) -> bool:
    """Did the team turn the board watch off: ``TIGERHARNESS_BOARD_WATCH``
    set to ``"0"`` in the ``env`` of ``.claude/settings.json`` or
    ``.claude/settings.local.json`` (Claude Code passes that ``env`` to
    hooks, so the watch itself sees it too)?"""
    from .board_watch import OFF_ENV

    for name in ("settings.json", "settings.local.json"):
        try:
            data = json.loads((team_dir / ".claude" / name)
                              .read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        env = data.get("env") if isinstance(data, dict) else None
        if isinstance(env, dict) and str(env.get(OFF_ENV, "")).strip() == "0":
            return True
    return False


def add_board_watch_to_settings(team_dir: Path) -> str:
    """Start the board watch in an existing team's sessions
    (:func:`_merge_hook`), or ``"off"`` when the team turned it off
    (:func:`_board_watch_off`)."""
    if _board_watch_off(team_dir):
        return "off"
    return _merge_hook(team_dir, "SessionStart", BOARD_WATCH_HOOK_ENTRY,
                       BOARD_WATCH_HOOK.name)


def add_stop_check_to_settings(team_dir: Path) -> str:
    """Run the stop check in an existing team's sessions
    (:func:`_merge_hook`)."""
    return _merge_hook(team_dir, "PostToolUse", STOP_CHECK_HOOK_ENTRY,
                       STOP_CHECK_HOOK.name)


def add_hard_limits_to_settings(team_dir: Path) -> str:
    """Run the hard-limits guard in an existing team's sessions
    (:func:`_merge_hook`). Without it no drive starts
    (:mod:`tigerharness.guard_check`), and an entry somebody removed looks
    the same on disk as one never added, so the refresh puts it in."""
    return _merge_hook(team_dir, "PreToolUse", HARD_LIMITS_HOOK_ENTRY,
                       HARD_LIMITS_HOOK.name)


@dataclass
class HookMigration:
    """What :func:`migrate_hook_commands` did: ``status`` is ``"migrated"``,
    ``"none"`` (nothing to switch), ``"unreadable"`` (left as it is;
    :func:`_merge_hook`'s note covers that file) or ``"failed"`` (it
    changed meanwhile, or could not be written). ``migrated`` names the
    hooks switched; ``hand_made`` the board watch or stop check when a
    command made by hand runs it (the guard's own note covers the guard)."""

    status: str
    migrated: list[str] = field(default_factory=list)
    hand_made: list[str] = field(default_factory=list)
    why: str = ""


def migrate_hook_commands(team_dir: Path) -> HookMigration:
    """Switch each hook command in ``.claude/settings.json`` that is exactly
    an old shipped form (:data:`OLD_HOOK_COMMANDS`) to its ``python3 -I``
    replacement, keeping the rest of the file and every other key of that
    hook. A command made by hand is never changed."""
    path = team_dir / SETTINGS
    if path.is_symlink():
        return HookMigration("unreadable")
    try:
        before = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return HookMigration("none")
    except (OSError, UnicodeDecodeError):
        return HookMigration("unreadable")
    try:
        data = json.loads(before)
    except ValueError:
        return HookMigration("unreadable")
    shipped = {HARD_LIMITS_COMMAND, BOARD_WATCH_COMMAND, STOP_CHECK_COMMAND}
    migrated, hand_made = [], []
    for _, hook in hook_objects(data):
        command = hook.get("command")
        if not isinstance(command, str):
            continue
        if command in OLD_HOOK_COMMANDS:
            hook["command"] = OLD_HOOK_COMMANDS[command]
            migrated.append(_hook_script(command))
        elif command not in shipped:
            hand_made.append(_hook_script(command))
    result = HookMigration(
        "none", list(dict.fromkeys(migrated)),
        [s for s in dict.fromkeys(hand_made)
         if s and s != HARD_LIMITS_HOOK.name])
    if not result.migrated:
        return result
    try:
        _replace_file(path, json.dumps(data, indent=2, ensure_ascii=False)
                      + "\n", expected=before)
    except _ChangedUnderUs:
        return HookMigration("failed", hand_made=result.hand_made,
                             why="it changed while being rewritten")
    except OSError as exc:
        return HookMigration("failed", hand_made=result.hand_made,
                             why=f"{type(exc).__name__}: {exc}")
    log.info("switched the hook commands of %s to python3 -I in %s",
             ", ".join(result.migrated), path)
    result.status = "migrated"
    return result


#: The guard's matchers as init wrote them before: without the tools
#: that read by path, then with them but without Monitor.
OLD_GUARD_MATCHERS = ("|".join(GUARDED_TOOLS),
                      "|".join(GUARDED_TOOLS + READ_TOOLS))
#: What :func:`widen_guard_matcher` answers, before the tools it names,
#: when the guard's entries were changed by hand and leave some out.
BY_HAND = "by hand: "


def widen_guard_matcher(team_dir: Path) -> str:
    """Widen the guard's ``PreToolUse`` entry in ``.claude/settings.json``
    whose matcher is one init wrote before (:data:`OLD_GUARD_MATCHERS`),
    whose command is the shipped one, of a ``command`` hook, and which
    holds no other hook and no key init does not write, to the current
    matcher, so that the team's own sessions, not only its
    drives, run the guard before Monitor, Read, Grep and Glob (the lead's
    token). A matcher or entry made by hand is left alone. Returns
    ``"widened"``, :data:`BY_HAND` and the tools (``|`` between them) that
    every entry of the shipped guard, all changed by hand, leaves out,
    read as Claude Code reads a matcher (an entry or hook with more keys
    than init writes, ``async`` say, may not block, and covers nothing),
    ``"none"`` (nothing to widen, or a file the other steps of a refresh
    already say they cannot read) or why the file could not be
    written."""
    from .guard_check import _ENTRY_KEYS, _HOOK_KEYS, _left_out

    path = team_dir / SETTINGS
    if path.is_symlink():
        return "none"
    try:
        before = path.read_text(encoding="utf-8")
        data = json.loads(before)
    except (OSError, UnicodeDecodeError, ValueError):
        return "none"
    found = guard = False
    extra = MORE_SHELL_TOOLS + READ_TOOLS
    left = list(extra)
    for entry, hook in hook_objects(data, "PreToolUse"):
        if hook.get("command") != HARD_LIMITS_COMMAND:
            continue
        guard = True
        if not (set(entry) <= _ENTRY_KEYS and set(hook) <= _HOOK_KEYS
                and hook.get("type") == "command"):
            continue
        # Only an entry of the guard alone: another hook in it would run
        # before Monitor, Read, Grep and Glob too.
        if (entry.get("matcher") in OLD_GUARD_MATCHERS
                and len(entry.get("hooks") or ()) == 1):
            entry["matcher"] = HARD_LIMITS_HOOK_ENTRY["matcher"]
            found = True
        # What no entry of the guard covers, together.
        left = [tool for tool in left
                if tool in _left_out(entry.get("matcher"), extra)]
    if not found:
        return BY_HAND + "|".join(left) if guard and left else "none"
    try:
        _replace_file(path, json.dumps(data, indent=2, ensure_ascii=False)
                      + "\n", expected=before)
    except _ChangedUnderUs:
        return "it changed while being rewritten"
    except OSError as exc:
        return f"{type(exc).__name__}: {exc}"
    log.info("widened the guard's matcher to %s in %s",
             HARD_LIMITS_HOOK_ENTRY["matcher"], path)
    return "widened"


def _widen_note(widened: str, entry_note: str = "") -> str:
    """The ``--refresh`` note when :func:`widen_guard_matcher` left the
    guard's entries as they were and they leave tools out (an entry to
    add beside them, for those tools: appending to a matcher made by
    hand, a pattern, say, could make one the drives cannot read), or
    could not write the file; "" otherwise. Not the first when the
    refresh's *entry_note* already gives the whole shipped entry."""
    if widened in ("widened", "none"):
        return ""
    if widened.startswith(BY_HAND):
        if entry_note:
            return ""
        tools = widened[len(BY_HAND):].split("|")
        return (f"note: the hard-limits guard's entries in "
                f".claude/settings.json were changed by hand, so they were "
                f"left as they are: sessions started here do not run the "
                f"guard before {_and_names(tools)}, which keeps them off the "
                f"lead's GitHub token. Add this entry to PreToolUse, beside "
                f"them:\n" + json.dumps(
                    {**HARD_LIMITS_HOOK_ENTRY, "matcher": "|".join(tools)},
                    indent=2))
    return (f"note: .claude/settings.json could not be rewritten "
            f"({widened}), so sessions started here do not yet run the "
            f"hard-limits guard before Monitor, Read, Grep and Glob, "
            f"which keeps "
            f"them off the lead's GitHub token. Run --refresh again.")


def _hook_script(command: str) -> str:
    """Which of the three shipped hooks *command* names ("" for none)."""
    for hook in (HARD_LIMITS_HOOK, BOARD_WATCH_HOOK, STOP_CHECK_HOOK):
        if hook.name in command:
            return hook.name
    return ""


def _migration_notes(migration: HookMigration) -> list[str]:
    """The ``--refresh`` notes :func:`migrate_hook_commands` leaves: a
    file it could not rewrite, and each hook a hand-made command runs."""
    notes = []
    if migration.status == "failed":
        notes.append(
            f"note: .claude/settings.json could not be rewritten "
            f"({migration.why}), so its hooks still run without "
            f"`python3 -I`, and a file planted next to a hook could run in "
            f"place of a module it imports. Run --refresh again.")
    shipped = {BOARD_WATCH_HOOK.name: BOARD_WATCH_COMMAND,
               STOP_CHECK_HOOK.name: STOP_CHECK_COMMAND}
    for script in migration.hand_made:
        notes.append(
            f"note: .claude/settings.json runs {script} through a command "
            f"edited by hand, so it was left as it is. The shipped command "
            f"is: {shipped[script]}")
    return notes


def _merge_hook(team_dir: Path, event: str, entry: dict, script: str) -> str:
    """Add *entry*, which runs *script*, to the *event* hooks in an
    existing team's ``.claude/settings.json``.

    The two entries added so are the only changes ``init --refresh`` makes
    to that file, merged the way :func:`sync_auto_memory_directory` merges
    its key: the entry is appended when no *event* hook runs *script*, and
    the rest of the file is kept; a team with no settings.json gets one
    holding only this entry. Returns ``"added"``, ``"present"`` or
    ``"unreadable"`` (a symlink, not a JSON object, an odd ``hooks``
    shape, or changed while being merged: left as it is, and a note asks
    for the entry by hand).
    """
    path = team_dir / SETTINGS
    if path.is_symlink():
        return "unreadable"
    try:
        before: str | None = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        before = None
    except (OSError, UnicodeDecodeError):
        return "unreadable"
    try:
        data = json.loads(before if before is not None else "{}")
    except ValueError:
        return "unreadable"
    if not isinstance(data, dict):
        return "unreadable"
    if _hook_commands(team_dir, event, script):
        return "present"
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        return "unreadable"
    entries = hooks.setdefault(event, [])
    if not isinstance(entries, list):
        return "unreadable"
    entries.append(json.loads(json.dumps(entry)))
    try:
        _replace_file(path, json.dumps(data, indent=2, ensure_ascii=False)
                      + "\n", expected=before)
    except (_ChangedUnderUs, OSError):
        return "unreadable"
    log.info("added the %s hook %s to %s", event, script, path)
    return "added"


def _settings_note(status: str, missing: str, event: str, entry: dict) -> str:
    """The ``.claude/settings.json`` step left for a hook ("" when none),
    from :func:`_merge_hook`'s answer; *missing* says what sessions do
    not do without it."""
    if status != "unreadable":
        return ""
    return (
        f"note: .claude/settings.json could not be merged (a symlink, not a "
        f"JSON object, an odd \"hooks\" shape, or it changed meanwhile), so "
        f"sessions here do not {missing}. Add this to its \"hooks\" -> "
        f"\"{event}\" list by hand:\n"
        + json.dumps(entry, indent=2)
    )


def _hard_limits_settings_note(team_dir: Path, status: str) -> str:
    """What the operator still has to change in ``.claude/settings.json``
    for the guard ("" when nothing), once
    :func:`add_hard_limits_to_settings` answered *status*: the entry to add
    by hand when the file could not be merged, or the shipped entry when
    the one there was edited by hand (a refresh never rewrites that; drives
    refuse to start until it is the shipped one)."""
    from .guard_check import entry_problem

    if status == "unreadable":
        return _settings_note(status, "run the hard-limits guard, and no "
                              "drive starts", "PreToolUse",
                              HARD_LIMITS_HOOK_ENTRY)
    problem = entry_problem(team_dir)
    if problem is None or problem.key != "entry-changed":
        return ""
    return (
        f"note: .claude/settings.json runs the hard-limits guard through an "
        f"entry edited by hand ({problem.detail}), which a refresh does not "
        f"replace, and no drive starts until it is the shipped entry. "
        f"Replace it with:\n" + json.dumps(HARD_LIMITS_HOOK_ENTRY, indent=2)
    )


def _and_names(names: list[str]) -> str:
    """``a``, ``a and b``, ``a, b and c``."""
    return (", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1
            else names[0])


def hard_limits_registered(team_dir: Path) -> bool:
    """Whether ``.claude/settings.json`` runs the guard as a PreToolUse
    hook (the command before ``|| true`` was added counts too)."""
    return bool(_hard_limits_commands(team_dir))


def create(team_dir: Path) -> list[Path]:
    """Write a new team's ``CLAUDE.md``, ``.claude/settings.json`` and hook
    files; what is there already stays (an edited hook file with a warning).
    Returns the files written.

    ``settings.json`` holds the three hooks and nothing of this machine, so
    the checked-in file works on every machine. It has no ``env``:
    tigerharness finds the roster from the team folder, so the
    ``TIGERHARNESS_PERSONAS_CONFIG`` 0.6.x wrote here is read by nothing
    (:func:`leftovers` names it).
    """
    created = []
    claude_md = team_dir / "CLAUDE.md"
    if _write_if_missing(claude_md, _CLAUDE_MD.format(team=team_dir.name)):
        created.append(claude_md)
    settings = {
        "hooks": {
            "PreToolUse": [HARD_LIMITS_HOOK_ENTRY],
            "PostToolUse": [STOP_CHECK_HOOK_ENTRY],
            "SessionStart": [BOARD_WATCH_HOOK_ENTRY],
        },
    }
    if _write_if_missing(team_dir / SETTINGS,
                         json.dumps(settings, indent=2) + "\n"):
        created.append(team_dir / SETTINGS)
    for hook, status in (
            (HARD_LIMITS_HOOK, install_hard_limits_hook(team_dir)),
            (BOARD_WATCH_HOOK, install_board_watch_hook(team_dir)),
            (STOP_CHECK_HOOK, install_stop_check_hook(team_dir))):
        if status in ("created", "updated"):
            created.append(team_dir / hook)
        elif status == "hand-edited":
            log.warning(
                "%s differs from every shipped version; leaving it alone "
                "(delete it to adopt the current one)", team_dir / hook,
            )
    return created


def refresh(team_dir: Path, shown: Callable[[Path], str]) -> Refreshed:
    """Bring an existing team's hook files and their entries in
    ``.claude/settings.json`` up to date, for ``init --refresh``; *shown* is
    how a path reads in the lines it prints."""
    # The old commands first, so the merges below see the new ones.
    migration = migrate_hook_commands(team_dir)
    widened = widen_guard_matcher(team_dir)
    guard = install_hard_limits_hook(team_dir)
    guard_settings = add_hard_limits_to_settings(team_dir)
    watch = install_board_watch_hook(team_dir)
    watch_settings = add_board_watch_to_settings(team_dir)
    check = install_stop_check_hook(team_dir)
    check_settings = add_stop_check_to_settings(team_dir)

    hooks = [
        ("board watch", BOARD_WATCH_HOOK, watch, watch_settings,
         "SessionStart): sessions started here from now on wake when a task "
         "finishes."),
        ("stop check", STOP_CHECK_HOOK, check, check_settings,
         "PostToolUse): sessions started here from now on hear when the "
         "Operator asks to stop their task."),
        ("hard-limits guard", HARD_LIMITS_HOOK, guard, guard_settings,
         "PreToolUse): sessions and drives started here from now on run it "
         "before every Bash and file-edit call."),
    ]
    changes, notes = [], []
    for what, hook, file, entry, now in hooks:
        path = shown(team_dir / hook)
        if file == "created":
            changes.append(f"Installed the {what}: {path}")
        elif file == "updated":
            changes.append(f"Refreshed the unmodified {what} to the current "
                           f"shipped version: {path}")
        elif file == "hand-edited":
            notes.append(f"Left the hand-edited {what} unchanged (delete it "
                         f"to adopt the shipped version): {path}")
        if entry == "added":
            changes.append(f"Added the {what} to .claude/settings.json "
                           f"({now}")
    if migration.migrated:
        changes.append(
            f"Switched the {_and_names(migration.migrated)} command"
            f"{'s' if len(migration.migrated) > 1 else ''} in "
            f".claude/settings.json to `python3 -I`: a file planted next to "
            f"a hook can no longer run in place of a module it imports.")
    if widened == "widened":
        changes.append(
            "Widened the hard-limits guard's matcher in "
            ".claude/settings.json to Monitor, Read, Grep and Glob: sessions "
            "started here from now on run it before those too, which keeps "
            "them off the lead's GitHub token.")
    guard_note = _hard_limits_settings_note(team_dir, guard_settings)
    # Last: every entry above is in by now.
    offered = _offer(team_dir, vendors.of_roster(team_dir))
    return Refreshed(
        changes=[*changes, *offered.changes], notes=notes,
        steps=[note for note in (
            guard_note,
            *_migration_notes(migration),
            _widen_note(widened, guard_note),
            _settings_note(watch_settings, "start the board watch",
                           "SessionStart", BOARD_WATCH_HOOK_ENTRY),
            _settings_note(check_settings, "hear when the Operator asks to "
                           "stop their task", "PostToolUse",
                           STOP_CHECK_HOOK_ENTRY),
            *offered.steps,
        ) if note])


#: The teammates whose ``Agent(<Name>)`` in ``permissions.deny`` init wrote,
#: one a line. Only those are ever taken out again: one that is not here was
#: somebody's own.
NOT_OFFERED = Path(".claude") / "not-offered"
_NOT_OFFERED_HEAD = (
    "# Teammates that `tigerharness init` keeps Claude Code from offering as "
    "agents,\n# since they work on another tool (permissions.deny in "
    "settings.json).\n")
#: This vendor's name in the roster.
NAME = "claude"


def left(team_dir: Path, shown: Callable[[Path], str]) -> Refreshed:
    """Nobody in the team works on Claude Code now: who it may offer is not
    init's to say any more."""
    tools = vendors.of_roster(team_dir)
    return _offer(team_dir, None if tools is None else {})


def _offer(team_dir: Path,
           tools: Mapping[str, str | None] | None) -> Refreshed:
    """Have Claude Code not offer a teammate of another vendor as an agent: a
    session of its own, called by that name, would be Claude and not them
    (ADR 0019, section 10, point 4). *tools* is the vendor of each persona,
    None for one nobody knows: then what is there stays.
    Whoever works on Claude again, or left the roster, is offered again, when
    it was init that wrote the line. A file that cannot be used stays as it
    is, and a step says so."""
    if tools is None:
        return Refreshed()
    away = [name for name, tool in tools.items()
            if tool not in (NAME, None) and _AGENT_NAME_RE.fullmatch(name)]
    path, record = team_dir / SETTINGS, team_dir / NOT_OFFERED
    if not away and not os.path.lexists(record):
        return Refreshed()
    try:
        listed = _plain_text(record)
        before = _plain_text(path)
        ours = [name for name in (listed or "").splitlines()
                if _AGENT_NAME_RE.fullmatch(name)]
        data = json.loads(before or "{}")
        permissions = data.setdefault("permissions", {})
        deny = permissions.setdefault("deny", [])
        if not isinstance(deny, list):
            raise ValueError("an odd permissions.deny")
        back = [name for name in ours if tools.get(name, NAME) == NAME]
        rules = [rule for rule in deny
                 if rule not in [f"Agent({name})" for name in back]]
        new = [name for name in away if f"Agent({name})" not in rules]
        # The record first: a line that is not in it would never go again.
        listed = _keep_record(record, listed, sorted({*ours, *new}))
        rules += [f"Agent({name})" for name in new]
        if rules != deny:
            permissions["deny"] = rules
            if not rules:
                del permissions["deny"]
            if not permissions:
                del data["permissions"]
            _replace_file(path, json.dumps(data, indent=2, ensure_ascii=False)
                          + "\n", expected=before)
        _keep_record(record, listed, sorted({*ours, *new} - {*back}))
    except (OSError, ValueError, TypeError, AttributeError,
            _ChangedUnderUs) as exc:
        log.warning("who Claude Code offers in %s was left as it is: %s",
                    team_dir, exc)
        return Refreshed(steps=[
            f"note: which teammates Claude Code offers as agents was left as "
            f"it is ({type(exc).__name__}: {exc}). In .claude/settings.json, "
            f"\"permissions\" -> \"deny\" should hold "
            f"{', '.join(f'Agent({name})' for name in away) or 'no teammate'}"
            f": they work on another tool. Put .claude/settings.json and "
            f"{NOT_OFFERED} right, then run `tigerharness init --refresh`."])
    changes = []
    if new:
        changes.append(
            f"Claude Code no longer offers {_and_names(new)} as an agent here "
            f"(permissions.deny in .claude/settings.json): their work runs on "
            f"another tool.")
    again = [name for name in back if f"Agent({name})" in deny]
    if again:
        changes.append(f"Took {_and_names(again)} out of permissions.deny in "
                       f".claude/settings.json, which init had put there.")
    return Refreshed(changes)


def _plain_text(path: Path) -> str | None:
    """What *path* holds, None when it is not there. ``OSError`` for a link,
    or what is no file."""
    if not os.path.lexists(path):
        return None
    if path.is_symlink() or not path.is_file():
        raise OSError(f"{path.name} is a link, or no file")
    return path.read_text(encoding="utf-8")


def _keep_record(path: Path, before: str | None,
                 names: list[str]) -> str | None:
    """Have the record *path*, which holds *before*, name *names*; what it
    holds then. No names, no file."""
    if not names:
        path.unlink(missing_ok=True)
        return None
    text = _NOT_OFFERED_HEAD + "".join(f"{name}\n" for name in names)
    if text != before:
        _replace_file(path, text, expected=before)
    return text


def hears_stop(team_dir: Path) -> bool:
    """Whether the team has the stop check."""
    return (team_dir / STOP_CHECK_HOOK).is_file()


def hears_tell(team_dir: Path) -> bool:
    """Whether the team's stop check also tells a session of a new part of
    its brief: a copy from before ``journal tell`` does not. Read with a
    bound, and never waited on: the journal's commands ask."""
    from tigerharness import stop_check
    from tigerharness.journal import operator_words

    try:
        text = operator_words.read_text(team_dir / STOP_CHECK_HOOK)
    except OSError:
        return False
    return stop_check.NEWS in text


#: The machine-local Claude Code settings file, relative to the team root.
SETTINGS_LOCAL = Path(".claude") / "settings.local.json"
#: The setting that points Claude Code's auto memory at a folder.
AUTO_MEMORY_KEY = "autoMemoryDirectory"


@dataclass
class AutoMemorySync:
    """Outcome of :func:`memory`. ``status`` is
    ``added`` (the setting was written), ``current`` (already set to the
    notebook), ``different`` (set to another folder: left alone),
    ``unreadable`` (the file could not be read, parsed or replaced: left
    alone) or ``no-default`` (no usable ``default_persona``)."""

    path: Path
    status: str
    target: Path | None = None
    detail: str = ""

    def said(self, where: str) -> str:
        """What the refresh says once the setting was written at *where*."""
        return (f"Set {AUTO_MEMORY_KEY} in {where} to the default persona's "
                f"notebook: {self.target}")

    def note(self) -> str:
        """The line to print, or "" when there is nothing to say."""
        where = SETTINGS_LOCAL.as_posix()
        if self.status == "different":
            return (f"note: {where} sets {AUTO_MEMORY_KEY} to {self.detail}, "
                    f"not the default persona's notebook {self.target}; it "
                    f"was left as it is. Change it by hand if the default "
                    f"persona's memory should load there.")
        if self.status == "unreadable":
            return (f"note: {where} was left as it is ({self.detail}), so "
                    f"{AUTO_MEMORY_KEY} is not set. Add "
                    f"\"{AUTO_MEMORY_KEY}\": \"{self.target}\" to it by hand.")
        if self.status == "no-default":
            return (f"note: configs/personas.yaml names no default_persona "
                    f"that can be read (or the name cannot name an agent), so "
                    f"{AUTO_MEMORY_KEY} was not set in {where}; the default "
                    f"persona's notebook will not load at session start.")
        return ""


def _same_folder(value: str, target: Path) -> bool:
    """Whether a settings path value names *target* (``~`` expanded; a
    relative value names nothing)."""
    path = Path(os.path.expanduser(value))
    return path.is_absolute() and path.resolve() == target.resolve()


def memory(team_dir: Path, notebook: Path | None) -> AutoMemorySync:
    """Point Claude Code's auto memory at *notebook*, the default
    persona's (None: the team names no default persona).

    The main session runs as the default persona without starting as an
    agent (an agent's body would replace Claude Code's system prompt), so
    its notebook loads through ``autoMemoryDirectory`` instead. The value
    is an absolute path, so it lives in the machine-local
    ``.claude/settings.local.json``. The file is merged, never clobbered:
    the key is added when absent, and the rest of the file is kept. A
    file that cannot be read or parsed, is a symlink, changes while being
    merged, or already names another folder is left exactly as it is.
    """
    # A Claude Code write landing after _replace_file's last re-read and
    # before its rename is lost; that window is microseconds wide, and the
    # re-read just before the rename is the accepted guard (review X-2).
    path = team_dir / SETTINGS_LOCAL
    if notebook is None:
        return AutoMemorySync(path, "no-default")
    result = AutoMemorySync(path, "unreadable", notebook)
    if path.is_symlink():
        result.detail = "it is a symlink"
        return result
    try:
        before: str | None = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        before = None
    except (OSError, UnicodeDecodeError) as exc:
        result.detail = f"cannot read it: {exc}"
        return result
    try:
        data = json.loads(before) if before is not None else {}
    except ValueError as exc:
        result.detail = f"not valid JSON: {exc}"
        return result
    if not isinstance(data, dict):
        result.detail = "it is not a JSON object"
        return result
    value = data.get(AUTO_MEMORY_KEY)
    if value is not None:
        if isinstance(value, str) and _same_folder(value, notebook):
            result.status = "current"
        else:
            result.status = "different"
            result.detail = json.dumps(value, ensure_ascii=False)
        return result
    data[AUTO_MEMORY_KEY] = str(notebook)
    try:
        _replace_file(path, json.dumps(data, indent=2, ensure_ascii=False)
                      + "\n", expected=before)
    except _ChangedUnderUs:
        result.detail = "it changed while being merged; run init again"
        return result
    except OSError as exc:
        result.detail = f"cannot write it: {exc}"
        return result
    log.info("set %s in %s to %s", AUTO_MEMORY_KEY, path, notebook)
    result.status = "added"
    return result


def loads(team_dir: Path, notebooks: Iterable[Path]) -> str:
    """The setting that loads one of *notebooks* in this team's sessions
    (``".claude/settings.local.json points autoMemoryDirectory"``), "" when
    none does or the settings cannot be read. For ``dismiss``, which only
    says so."""
    try:
        data = json.loads((team_dir / SETTINGS_LOCAL).read_text(
            encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    value = data.get(AUTO_MEMORY_KEY) if isinstance(data, dict) else None
    if not (isinstance(value, str)
            and any(_same_folder(value, n) for n in notebooks)):
        return ""
    return f"{SETTINGS_LOCAL.as_posix()} points {AUTO_MEMORY_KEY}"


def notebook(team_dir: Path, persona: str) -> Notebook:
    """Where Claude Code itself keeps *persona*'s notes, as the ``memory:``
    line of their agent file says: ``project``, which ``init`` writes, or
    ``local``. Nothing to tell a session: the team's rules and skills name
    the folder, as before. (``user`` is a folder under the user's home, so
    not an answer; the team's folder stands for it.)"""
    from tigerharness import persona_model

    folder = layout.notebook(team_dir, persona)  # refuses an odd name
    if persona_model.line(team_dir, persona, "memory") == "local":
        folder = layout.local_notebooks(team_dir) / folder.name
    return Notebook(folder)


def agent_note(name: str, text: str) -> str | None:
    """A note when the agent check would refuse *text*, the agent file
    init wrote for *name*, or None (Sakuragi, T3 attack 5). Its
    description may hold what the check takes for a way to spell a key: a
    ``*``, a ``"`` (JSON writes it ``\\"``) or the word ``isolation``,
    and in workers the word ``background`` (a persona or team of that
    name too). The file is written all the same: only drives and workers
    run the check, and a team may have neither."""
    from . import agent_check
    from .guard_check import LOCAL_ISOLATION

    why = agent_check.definition_trouble(text, LOCAL_ISOLATION)
    who = "drives and workers start"
    if why is None:
        why = agent_check.definition_trouble(text, LOCAL_ISOLATION, True)
        who = "workers start"
    if why is None:
        return None
    return (f"note: .claude/agents/{name}.md {why}; until that changes, "
            f"{who} no agent (the agent check). Change those words there "
            f"and in configs/personas.yaml: its description, or the "
            f"persona's or the team's name it quotes.")


#: Text in a SessionStart hook that marks it as tiger-memory's: the package,
#: or a sweep that is not the journal's.
_MEMORY_SETTING_RE = re.compile(r"tiger[-_ ]?memory|sweep", re.IGNORECASE)
#: The journal's own ``sweep`` (``journal`` or its alias ``j`` as a command
#: word, any flags, then ``sweep``, within one command of a command line):
#: the task queue's command, not the memory sweep.
_JOURNAL_SWEEP_RE = re.compile(
    r"(?<![\w/-])(?:j|journal)(?=\s)[^;&|\n]*?\bsweep\b", re.IGNORECASE)
#: A settings ``env`` key tiger-memory read (``TIGER_MEMORY_CONFIG``,
#: ``TIGER_MEMORY_CLI``, ...). Keys, never values: a value is the team's.
_MEMORY_ENV_KEY_RE = re.compile(r"^TIGER_?MEMORY", re.IGNORECASE)
#: A settings ``env`` key 0.6.x ``init`` wrote that nothing reads in 0.7:
#: tigerharness finds the roster from the team folder.
_PERSONAS_CONFIG_KEY = "TIGERHARNESS_PERSONAS_CONFIG"


def _mentions_memory(hook: object) -> bool:
    """Whether one SessionStart *hook* (read as JSON text) names
    tiger-memory or its sweep. The journal's own ``sweep`` does not
    count (:data:`_JOURNAL_SWEEP_RE`)."""
    text = _JOURNAL_SWEEP_RE.sub("", json.dumps(hook, ensure_ascii=False))
    return bool(_MEMORY_SETTING_RE.search(text))


def _memory_hooks(starts: list) -> list[str]:
    """Where each SessionStart hook naming tiger-memory sits, as "group G
    hook H" (1-based), judged one hook at a time so a note never takes an
    unrelated hook of the same group with it. A group without a list of
    hooks runs nothing and is passed over."""
    found: list[str] = []
    for g, group in enumerate(starts, 1):
        hooks = group.get("hooks") if isinstance(group, dict) else None
        if isinstance(hooks, list):
            found += [f"group {g} hook {h}" for h, hook in enumerate(hooks, 1)
                      if _mentions_memory(hook)]
    return found


def _settings_files(team_dir: Path) -> list[tuple[str, dict]]:
    """The team's ``.claude/settings.json`` and ``settings.local.json``
    that read as JSON objects, by file name; the others are passed over (a
    note is not worth failing a refresh over)."""
    found: list[tuple[str, dict]] = []
    for name in ("settings.json", "settings.local.json"):
        try:
            data = json.loads((team_dir / ".claude" / name).read_text(
                encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            found.append((name, data))
    return found


def leftovers(team_dir: Path) -> list[str]:
    """What an older tigerharness or the retired tiger-memory left in the
    two settings files: a SessionStart hook that runs it, an ``env`` key
    nothing reads. Read-only: names, never values."""
    notes: list[str] = []
    for name, data in _settings_files(team_dir):
        hooks = data.get("hooks")
        starts = hooks.get("SessionStart") if isinstance(hooks, dict) else None
        where = _memory_hooks(starts) if isinstance(starts, list) else []
        if where:
            one = len(where) == 1
            notes.append(
                f"note: .claude/{name} has {len(where)} SessionStart "
                f"hook{'' if one else 's'} naming tiger-memory or its sweep "
                f"({', '.join(where)}), both retired; "
                f"{'it' if one else 'each'} can only fail now. Remove "
                f"{'that hook' if one else 'those hooks'} and any script "
                f"{'it runs' if one else 'they run'}; any other hook in "
                f"the same group stays.")
        env = data.get("env")
        keys = ([k for k in env if isinstance(k, str)
                 and _MEMORY_ENV_KEY_RE.match(k)]
                if isinstance(env, dict) else [])
        if keys:
            one = len(keys) == 1
            notes.append(
                f"note: .claude/{name} sets {', '.join(keys)} in its "
                f"env for tiger-memory, which is retired; nothing reads "
                f"{'it' if one else 'them'}. Delete "
                f"{'that entry' if one else 'those entries'}.")
        if isinstance(env, dict) and _PERSONAS_CONFIG_KEY in env:
            notes.append(
                f"note: .claude/{name} sets {_PERSONAS_CONFIG_KEY} in its "
                f"env; nothing reads it (tigerharness finds the roster in "
                f"the team folder). Delete that entry.")
    return notes
