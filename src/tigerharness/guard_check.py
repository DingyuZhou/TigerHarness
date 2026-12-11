"""Is the team's hard-limits guard in force? ``drive-timer run`` asks
before every drive and starts none while it is not (ADR 0014).

A drive is ``claude -p --permission-mode bypassPermissions``: nobody
approves its tool calls, and the guard (``.claude/hooks/hard-limits.py``,
a ``PreToolUse`` hook) is what stops a force-push, a push to ``main`` or a
blanket ``git add``. One edit turns it off for every later session, with
no word said: the file changed, its settings entry removed or changed, a
module planted next to it, ``disableAllHooks``. This module looks for each
of those and says what it found and how to put it back.

It reads files only, so it checks the guard's own files; it is not a
security boundary. A session that can write them can change them again
once a drive has started, or get past the guard where no file shows it
(the environment a hook runs in, the ``python3`` it finds). What it
catches is the lasting, silent change a misled session, or a well-meant
"fix", leaves behind.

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
  A matcher counts when it is missing, ``""``, ``"*"``, or a list of plain
  names split by ``|`` or ``,``; Claude Code reads anything else as a
  regular expression, which this check does not judge;
- while a command naming the guard is an old shipped form, without
  ``python3 -I`` (:data:`~tigerharness.init.OLD_HOOK_COMMANDS`),
  ``.claude/hooks/`` holds nothing but the three shipped hooks and
  ``__pycache__``: that folder comes first on such a hook's ``sys.path``;
- ``disableAllHooks`` is not on. Claude Code reads the value left after
  precedence, so the first file that sets it decides, in this order: the
  team's ``.claude/settings.local.json``, its ``.claude/settings.json``,
  the same two in each folder above it up to the git root, then the
  user's settings. Any value but ``false`` counts as on.

A settings file that exists but cannot be read is a problem too: what it
says is not known. So is a check that fails: it proves nothing.

Not looked at: managed settings (only root writes them), the ``env`` a
session gives its hooks, and sessions that are not drives. Codex runs no
hooks at all.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path

from . import billing
from .init import (
    BOARD_WATCH_HOOK,
    GUARDED_TOOLS,
    HARD_LIMITS_COMMAND,
    HARD_LIMITS_HOOK,
    OLD_HOOK_COMMANDS,
    STOP_CHECK_HOOK,
    _CURRENT_HARD_LIMITS_HASH,
    _PRIOR_HARD_LIMITS_HASHES,
    hook_objects,
)

log = logging.getLogger("tigerharness.guard_check")

#: The fix for most problems: a refresh puts back the shipped guard file,
#: adds its settings entry, and switches an old command to ``python3 -I``.
REFRESH = "run `tigerharness init --refresh` in the team folder"
#: The keys of the shipped entry, and of its hook.
_ENTRY_KEYS = frozenset({"matcher", "hooks"})
_HOOK_KEYS = frozenset({"type", "command"})
#: A matcher Claude Code reads as exact names, not as a pattern.
_PLAIN_MATCHER = re.compile(r"[A-Za-z0-9_\- ,|]*")
#: What may sit beside the guard while an old command runs it.
_SHIPPED_HOOK_FILES = frozenset({HARD_LIMITS_HOOK.name, BOARD_WATCH_HOOK.name,
                                 STOP_CHECK_HOOK.name, "__pycache__"})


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
    settings, why = billing._read_json(team_dir / ".claude" / "settings.json")
    if why:
        found.append(_unreadable(why, team_dir / ".claude" / "settings.json"))
    else:
        found += [_entry_problem(settings), _folder_problem(team_dir, settings)]
    found.append(_hooks_off(team_dir))
    unique = {p.what: p for p in found if p is not None}
    return list(unique.values())


def describe(found: list[Problem]) -> str:
    """One sentence for a log line or the Operator's note."""
    fixes = dict.fromkeys(p.fix for p in found)
    return (f"the hard-limits guard is not in force: "
            f"{'; '.join(p.what for p in found)}. To put it back: "
            f"{'; '.join(fixes)}.")


def key(found: list[Problem]) -> str:
    """The told-once key of *found*: the same problems, the same key."""
    return "guard:" + "+".join(sorted({p.key for p in found}))


def entry_problem(team_dir: Path) -> Problem | None:
    """What is wrong with the guard's entry in ``.claude/settings.json``
    (None: a shipped entry runs it); ``init --refresh`` asks, for its
    note."""
    settings, why = billing._read_json(team_dir / ".claude" / "settings.json")
    if why:
        return _unreadable(why, team_dir / ".claude" / "settings.json")
    return _entry_problem(settings)


def _hook_problem(team_dir: Path) -> Problem | None:
    from . import hard_limits

    rel = str(HARD_LIMITS_HOOK)
    path = team_dir / HARD_LIMITS_HOOK
    replace = f"delete {rel} and {REFRESH}"
    if path.is_symlink():
        return Problem("hook-link", f"{rel} is a symlink, not the copy "
                       f"init installs", replace)
    try:
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        return Problem("hook-missing", f"{rel} is missing", REFRESH)
    except OSError as exc:
        return Problem("hook-unreadable", f"{rel} cannot be read "
                       f"({type(exc).__name__})", replace)
    source = Path(hard_limits.__file__).read_bytes()
    shipped = {_CURRENT_HARD_LIMITS_HASH, *_PRIOR_HARD_LIMITS_HASHES,
               hashlib.sha256(source).hexdigest()}
    if sha in shipped:
        return None
    return Problem("hook-edited", f"{rel} is not a shipped copy (it was "
                   f"edited)", f"see what changed in it, then {replace}")


def _shipped_commands() -> frozenset[str]:
    return frozenset({HARD_LIMITS_COMMAND,
                      *(old for old, new in OLD_HOOK_COMMANDS.items()
                        if new == HARD_LIMITS_COMMAND)})


def _left_out(matcher: object) -> list[str]:
    """The guarded tools *matcher* leaves out (none: it covers them all)."""
    if matcher is None or matcher in ("", "*"):
        return []
    if not isinstance(matcher, str) or not _PLAIN_MATCHER.fullmatch(matcher):
        return list(GUARDED_TOOLS)
    names = {name.strip() for name in re.split(r"[|,]", matcher)}
    return [tool for tool in GUARDED_TOOLS if tool not in names]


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
            return f"{where} also sets {', '.join(sorted(extra))}"
    return ""


def _folder_problem(team_dir: Path, settings: object) -> Problem | None:
    if not any(hook["command"] in OLD_HOOK_COMMANDS
               for _, hook in _guard_hooks(settings)):
        return None
    folder = team_dir / HARD_LIMITS_HOOK.parent
    try:
        others = sorted(set(os.listdir(folder)) - _SHIPPED_HOOK_FILES)
    except OSError as exc:
        return Problem("hooks-folder", f"{folder} cannot be listed "
                       f"({type(exc).__name__}), and the settings run the "
                       f"guard without `python3 -I`", REFRESH)
    if not others:
        return None
    shown = ", ".join(others[:3]) + (f" and {len(others) - 3} more"
                                     if len(others) > 3 else "")
    return Problem("hooks-folder", f"the settings run it without "
                   f"`python3 -I` while {HARD_LIMITS_HOOK.parent}/ also "
                   f"holds {shown}, which could run in place of a module it "
                   f"imports", f"{REFRESH} (it switches the command to "
                   f"`python3 -I`)")


def _hooks_off(team_dir: Path) -> Problem | None:
    files = [folder / ".claude" / name
             for folder in billing.project_dirs(team_dir)
             for name in ("settings.local.json", "settings.json")]
    files.append((billing._config_dir() or billing._default_home() / ".claude")
                 / "settings.json")
    for path in files:
        data, why = billing._read_json(path)
        if why:
            return _unreadable(why, path)
        if isinstance(data, dict) and "disableAllHooks" in data:
            if data["disableAllHooks"] is False:
                return None
            return Problem("hooks-off", f"`disableAllHooks` is on in {path}, "
                           f"which turns every hook off",
                           f"take `disableAllHooks` out of {path}")
    return None


def _unreadable(why: str, path: Path) -> Problem:
    return Problem("settings-unreadable", f"{why}, so what it says about "
                   f"hooks is not known", f"fix {path}")
