"""Claude Code's sandbox around a helper's clone (ADR 0015, rule 9).

``tigerharness helper setup`` writes it into the clone's
``.claude/settings.local.json``, which git does not commit: it names this
computer's folders. From the next session started in the clone, Claude
Code runs each Bash command inside it, a sub-agent's too, and no command
may leave it. A command there reads nothing of the home folder but the
clone, TigerHarness's folder, the helper's own GitHub CLI folder, git's
settings and ``~/.local``; it writes the clone, the helper's two lock
files, its notes in ``working/`` and uv's cache; it reaches GitHub and
PyPI only. Claude Code keeps the clone's ``.claude`` settings,
``.git/hooks``, ``.git/config`` and its worktrees but the session's own
out of its reach by itself.

On a Mac the sandbox does not wall off the login keychain (Claude Code's
own documentation says so); it only keeps two programs that read the
keychain for a command out of reach. A helper that shares a Mac login
with someone's GitHub sign-in in the keychain needs its own login.
"""

from __future__ import annotations

import errno
import json
import os
import plistlib
import tempfile
from pathlib import Path
from typing import Any, Callable

from .github import SetupError

#: The hosts a helper's commands reach: GitHub for git and gh, PyPI and
#: GitHub's file hosts for uv.
HOSTS = ("github.com", "api.github.com", "*.githubusercontent.com",
         "pypi.org", "files.pythonhosted.org")

#: The lock files a helper's commands write, next to the trust file.
LOCKS = ("helper.lock", "helper-take.lock")
#: The folder of the notes they keep there: one per order taken, and the
#: roll call's.
WORKING = "working"

#: What git in the clone must not show as new: the settings file, and
#: the worktrees Claude Code makes for a sub-agent.
IGNORED = ("/.claude/settings.local.json", "/.claude/worktrees/")

#: Where an administrator's settings for Claude Code live: they outrank
#: the clone's own (managed-settings.json and its managed-settings.d).
MANAGED = (Path("/Library/Application Support/ClaudeCode"),
           Path("/etc/claude-code"))
#: The same, given by a Mac's device management.
MANAGED_PLIST = Path("/Library/Managed Preferences/com.anthropic.claudecode"
                     ".plist")


def settings_path(clone: Path) -> Path:
    """The clone's own Claude Code settings, which git does not commit."""
    return clone / ".claude" / "settings.local.json"


def gh_folder(env: dict[str, str], home: Path) -> Path:
    """The GitHub CLI folder the helper signs in through: the one
    ``GH_CONFIG_DIR`` names, else the CLI's usual place. (A sign-in kept
    elsewhere stays outside the sandbox: gh then fails there, and says
    so.)"""
    if env.get("GH_CONFIG_DIR"):
        return Path(env["GH_CONFIG_DIR"])
    return home / ".config" / "gh"


def keychain_readers(git_exec: Path | None) -> list[Path]:
    """Apple's ``security`` and git's ``credential-osxkeychain``: the
    programs that read the login keychain for a command."""
    found = [Path("/usr/bin/security")]
    if git_exec is not None:
        found.append(git_exec / "git-credential-osxkeychain")
    return [p for p in found if p.exists()]


def block(clone: Path, trust: Path, home: Path, env: dict[str, str],
          mac: bool, git_exec: Path | None) -> dict[str, Any]:
    """The settings to write: ``sandbox``, and the ``deny`` rules that keep
    Claude Code's own tools, which run outside the sandbox, off the same
    files."""
    gh = gh_folder(env, home)
    reads = [clone, trust.parent, gh, home / ".gitconfig",
             home / ".config" / "git", home / ".local", home / ".cache" / "uv"]
    writes = [*(trust.parent / name for name in LOCKS),
              trust.parent / WORKING, home / ".cache" / "uv"]
    sandbox: dict[str, Any] = {
        "enabled": True,
        "failIfUnavailable": True,
        "allowUnsandboxedCommands": False,
        "network": {"allowedDomains": list(HOSTS)},
        "filesystem": {
            "denyRead": ["~/", *(str(p) for p in
                                 (keychain_readers(git_exec) if mac else []))],
            "allowRead": [str(p) for p in reads],
            "allowWrite": [str(p) for p in writes],
        },
    }
    if mac:
        # gh checks GitHub's certificate through the system, which the
        # stricter network wall keeps it from.
        sandbox["enableWeakerNetworkIsolation"] = True
    deny = [f"Edit(/{trust})", "Edit(/.claude/settings.json)",
            "Edit(/.claude/settings.local.json)", "Edit(/.git/hooks/**)",
            "Edit(/.git/config)"]
    if gh != home / ".config" / "gh":
        deny.append(f"Read(/{home / '.config' / 'gh'}/**)")
    if mac:
        deny.append(f"Read(/{home / 'Library' / 'Keychains'}/**)")
    return {"sandbox": sandbox, "deny": deny}


def merged(clone: Path, settings: dict[str, Any]) -> dict[str, Any]:
    """The clone's settings file with *settings* (:func:`block`) put in,
    keeping what else it holds: :class:`SetupError` when it is there but
    not as Claude Code reads it."""
    path = settings_path(clone)
    try:
        data = (json.loads(path.read_text(encoding="utf-8"))
                if path.exists() else {})
    except (OSError, ValueError, RecursionError) as exc:
        raise SetupError(f"{path} cannot be read ({type(exc).__name__}): "
                         f"mend or move it, then run setup again") from None
    perms = data.get("permissions", {}) if isinstance(data, dict) else None
    if not (isinstance(perms, dict)
            and isinstance(perms.get("deny", []), list)):
        raise SetupError(f"{path} is not as Claude Code reads it: mend or "
                         f"move it, then run setup again")
    deny = perms.get("deny", [])
    return {**data, "sandbox": settings["sandbox"],
            "permissions": {**perms, "deny": deny + [
                rule for rule in settings["deny"] if rule not in deny]}}


def write(clone: Path, trust: Path, data: dict[str, Any]) -> Path:
    """Write *data* (:func:`merged`) as the clone's settings file, aside
    first, then in place; and make the lock files and the folder the
    sandbox lets a command write: they must exist for it to."""
    path = settings_path(clone)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".settings-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, indent=2) + "\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    for name in LOCKS:
        (trust.parent / name).touch()
    (trust.parent / WORKING).mkdir(exist_ok=True)
    exclude = clone / ".git" / "info" / "exclude"
    had = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    new = [line for line in IGNORED if line not in had.splitlines()]
    if new:
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text(had + ("" if had.endswith("\n") or not had
                                  else "\n") + "\n".join(new) + "\n",
                           encoding="utf-8")
    return path


def managed_off(roots: tuple[Path, ...] = MANAGED,
                plist: Path = MANAGED_PLIST) -> str:
    """Which of an administrator's settings turns Claude Code's sandbox
    off on this computer, or cannot be read; "" when none does."""
    files = [p for root in roots for p in
             [root / "managed-settings.json",
              *sorted((root / "managed-settings.d").glob("*.json"))]
             if p.is_file()]
    for path in [*files, *([plist] if plist.is_file() else [])]:
        try:
            raw = path.read_bytes()
            data: Any = (plistlib.loads(raw) if path.suffix == ".plist"
                         else json.loads(raw))
        except (OSError, ValueError, plistlib.InvalidFileException,
                RecursionError) as exc:
            return f"{path} cannot be read ({type(exc).__name__})"
        sandbox = data.get("sandbox") if isinstance(data, dict) else None
        if isinstance(sandbox, dict) and sandbox.get("enabled") is False:
            return f"{path} turns Claude Code's sandbox off"
    return ""


def missing_tools(linux: bool, which: Callable[[str], str | None]) -> list[str]:
    """What Claude Code's sandbox needs on Linux and this computer lacks."""
    return [tool for tool in ("bwrap", "socat") if linux and not which(tool)]


def walled(trust: Path) -> bool:
    """Whether this process cannot write the trust file: a sandbox, or the
    file's own rights, keep it out. It opens the file to add to it, and
    adds nothing."""
    try:
        fd = os.open(trust, os.O_WRONLY | os.O_APPEND)
    except PermissionError:
        return True
    except OSError as exc:
        if exc.errno == errno.EROFS:  # a read-only mount, as Linux's
            return True
        raise SetupError(f"{trust} cannot be opened "
                         f"({type(exc).__name__})") from None
    os.close(fd)
    return False
