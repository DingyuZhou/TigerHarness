"""Claude Code's sandbox around a helper's clone (ADR 0015, rule 9).

``tigerharness helper setup`` writes it into the clone's
``.claude/settings.local.json``, which git does not commit: it names this
computer's folders. From the next session started in the clone:

- each Bash command, a sub-agent's too, runs inside the sandbox and may
  not be run outside it. It reads nothing of the home folder but the
  clone, TigerHarness's folder, the helper's own GitHub CLI folder, git's
  settings and the programs it runs. It writes the clone (uv's cache is
  there too), the helper's two lock files and its notes in ``working/``.
  Its hosts are GitHub's and PyPI's;
- Claude Code's Read, Edit and Write tools, which the sandbox does not
  bind, refuse files outside the clone, and deny rules keep Edit and
  Write off the clone's own settings, skills, hooks and git settings.

The sandbox is a layer, not a boundary: Claude Code's documentation says
so. On a Mac it does not wall off the login's keychain (a program reaches
it through the system, and ``/usr/bin/security`` still runs when its file
may not be read), so there only a computer login of the helper's own
counts as a wall.
"""

from __future__ import annotations

import errno
import json
import os
import plistlib
import pwd
import stat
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

#: uv's cache, in the clone: one in the home folder would be shared with
#: programs that run outside the sandbox.
UV_CACHE = ".uv-cache"

#: What git in the clone must not show as new: the settings file, the
#: worktrees Claude Code makes for a sub-agent, and uv's cache.
IGNORED = ("/.claude/settings.local.json", "/.claude/worktrees/",
           f"/{UV_CACHE}/")

#: git's own settings files under ``~/.config/git``, and not its
#: ``credentials`` file there.
GIT_FILES = ("config", "ignore", "attributes")

#: Files in the clone that Claude Code's Edit and Write tools must leave
#: alone: what the next session loads, and what git runs.
KEPT = (".claude/settings.json", ".claude/settings.local.json",
        ".claude/skills/**", ".claude/hooks/**", ".claude/agents/**",
        ".claude/commands/**", ".git/hooks/**", ".git/config")

#: The programs a helper's commands run, whose folders it must read.
PROGRAMS = ("git", "gh", "uv")

#: Where an administrator's settings for Claude Code live: they outrank
#: the clone's own (managed-settings.json and its managed-settings.d).
MANAGED = (Path("/Library/Application Support/ClaudeCode"),
           Path("/etc/claude-code"))
#: The same, given by a Mac's device management: for the computer, and
#: for one login (``{user}``).
MANAGED_PLISTS = (
    "/Library/Managed Preferences/com.anthropic.claudecode.plist",
    "/Library/Managed Preferences/{user}/com.anthropic.claudecode.plist")


def user_settings() -> Path:
    """The login's own Claude Code settings."""
    return Path.home() / ".claude" / "settings.json"


def settings_path(clone: Path) -> Path:
    """The clone's own Claude Code settings, which git does not commit."""
    return clone / ".claude" / "settings.local.json"


def read(path: Path) -> dict[str, Any]:
    """The settings file at *path*, empty when there is none:
    :class:`SetupError` when it is there but not as Claude Code reads
    it."""
    try:
        data = (json.loads(path.read_text(encoding="utf-8"))
                if path.exists() else {})
    except (OSError, ValueError, RecursionError) as exc:
        raise SetupError(f"{path} cannot be read ({type(exc).__name__}): "
                         f"mend or move it, then run setup again") from None
    perms = data.get("permissions", {}) if isinstance(data, dict) else None
    if not (isinstance(perms, dict)
            and isinstance(perms.get("deny", []), list)
            and isinstance(data.get("env", {}), dict)):
        raise SetupError(f"{path} is not as Claude Code reads it: mend or "
                         f"move it, then run setup again")
    return data


def gh_folder(env: dict[str, str], settings: dict[str, Any], clone: Path,
              home: Path) -> Path:
    """The GitHub CLI folder the helper signs in through: the one
    ``GH_CONFIG_DIR`` names in the clone's settings, which a session
    gets, else in setup's own environment, else the CLI's usual place.
    (A sign-in kept elsewhere stays outside the sandbox: gh then fails
    there, and says so.)"""
    named = settings.get("env", {}).get("GH_CONFIG_DIR")
    if not (isinstance(named, str) and named):
        named = env.get("GH_CONFIG_DIR", "")
    if not named:
        return home / ".config" / "gh"
    folder = Path(named).expanduser()
    return folder if folder.is_absolute() else clone / folder


def program_folders(home: Path, which: Callable[[str], str | None],
                    ) -> list[Path]:
    """The folders under *home* that hold git, gh or uv, as the PATH finds
    them and where they really are."""
    found: list[Path] = []
    for name in PROGRAMS:
        where = which(name)
        if where:
            found += [p for p in dict.fromkeys(
                (Path(where).parent, Path(where).resolve().parent))
                if home in p.parents and p not in found]
    return found


def block(clone: Path, trust: Path, home: Path, gh: Path, mac: bool,
          programs: list[Path]) -> dict[str, Any]:
    """What setup puts into the clone's settings: ``sandbox``, the
    permissions that keep Claude Code's file tools in the clone, the
    ``deny`` rules, and uv's cache in ``env``."""
    reads = list(dict.fromkeys([
        clone, trust.parent, gh, home / ".gitconfig",
        *(home / ".config" / "git" / name for name in GIT_FILES),
        home / ".local" / "bin", home / ".local" / "share" / "uv",
        *programs]))
    sandbox: dict[str, Any] = {
        "enabled": True,
        "failIfUnavailable": True,
        "allowUnsandboxedCommands": False,
        "network": {"allowedDomains": list(HOSTS)},
        "filesystem": {
            "denyRead": ["~/"],
            "allowRead": [str(p) for p in reads],
            "allowWrite": [*(str(trust.parent / name) for name in LOCKS),
                           str(trust.parent / WORKING)],
        },
    }
    if mac:
        # gh checks GitHub's certificate through the system, which the
        # stricter network wall keeps it from.
        sandbox["enableWeakerNetworkIsolation"] = True
    return {
        "sandbox": sandbox,
        "permissions": {"blockReadsOutsideWorkingDirectories": True,
                        "blockWritesOutsideWorkingDirectories": True},
        # "//" starts a path from the top folder; "/" alone would start
        # it from the session's own folder, a worktree's too.
        "deny": [f"Edit(/{trust})",
                 *(f"Edit(/{clone}/{name})" for name in KEPT)],
        "env": {"UV_CACHE_DIR": str(clone / UV_CACHE)},
    }


def merged(data: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any]:
    """The settings file *data* (:func:`read`) with *settings*
    (:func:`block`) put in, keeping all else it holds."""
    perms = data.get("permissions", {})
    deny = perms.get("deny", [])
    return {**data, "sandbox": settings["sandbox"],
            "env": {**data.get("env", {}), **settings["env"]},
            "permissions": {**perms, **settings["permissions"],
                            "deny": deny + [rule for rule in settings["deny"]
                                            if rule not in deny]}}


def _replace(path: Path, text: str) -> None:
    """Write *text* to *path* aside first, then put it in place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write(clone: Path, trust: Path, data: dict[str, Any]) -> Path:
    """Write *data* (:func:`merged`) as the clone's settings file; make
    the lock files and the folder the sandbox lets a command write (they
    must exist for it to) and uv's cache; and keep the files git must not commit out of
    its sight."""
    path = settings_path(clone)
    _replace(path, json.dumps(data, indent=2) + "\n")
    trust.parent.mkdir(parents=True, exist_ok=True)
    for name in LOCKS:
        (trust.parent / name).touch()
    (trust.parent / WORKING).mkdir(exist_ok=True)
    (clone / UV_CACHE).mkdir(exist_ok=True)
    exclude = clone / ".git" / "info" / "exclude"
    had = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    new = [line for line in IGNORED if line not in had.splitlines()]
    if new:
        _replace(exclude, had + ("\n" if had and not had.endswith("\n")
                                 else "") + "\n".join(new) + "\n")
    return path


def _opened(data: Any) -> list[str]:
    """How settings *data* open the sandbox."""
    walls = data.get("sandbox") if isinstance(data, dict) else None
    if not isinstance(walls, dict):
        return []
    found = []
    if walls.get("enabled") is False:
        found.append("turns Claude Code's sandbox off")
    if walls.get("allowUnsandboxedCommands") is True:
        found.append("lets commands run outside Claude Code's sandbox")
    if walls.get("excludedCommands"):
        found.append("runs some commands outside Claude Code's sandbox "
                     "(excludedCommands)")
    return found


def problems(roots: tuple[Path, ...] | None = None,
             plists: tuple[str, ...] | None = None,
             user: Path | None = None) -> list[str]:
    """What opens Claude Code's sandbox on this computer, in sentences:
    an administrator's settings that turn it off or let commands out of
    it; the login's own settings that let commands out of it (the
    clone's turn it on over theirs); and any of those files that cannot
    be read."""
    roots = MANAGED if roots is None else roots
    plists = MANAGED_PLISTS if plists is None else plists
    user = user_settings() if user is None else user
    found: list[str] = []
    files: list[Path] = []
    for root in roots:
        files.append(root / "managed-settings.json")
        try:
            files += sorted(Path(entry.path) for entry in
                            os.scandir(root / "managed-settings.d")
                            if entry.name.endswith(".json"))
        except FileNotFoundError:
            pass
        except OSError as exc:
            found.append(f"{root / 'managed-settings.d'} cannot be read "
                         f"({type(exc).__name__})")
    login = pwd.getpwuid(os.getuid()).pw_name
    files += [Path(p.format(user=login)) for p in plists]
    for path in [*files, user]:
        try:
            raw = path.read_bytes()
            data: Any = (plistlib.loads(raw) if path.suffix == ".plist"
                         else json.loads(raw))
        except FileNotFoundError:
            continue
        except (OSError, ValueError, plistlib.InvalidFileException,
                RecursionError) as exc:
            found.append(f"{path} cannot be read ({type(exc).__name__})")
            continue
        found += [f"{path} {how}" for how in _opened(data)
                  if path != user or not how.startswith("turns")]
    return found


def missing_tools(linux: bool, which: Callable[[str], str | None]) -> list[str]:
    """What Claude Code's sandbox needs on Linux and this computer lacks."""
    return [tool for tool in ("bwrap", "socat") if linux and not which(tool)]


def walled(trust: Path) -> bool:
    """Whether something this process cannot change keeps it from writing
    the trust file: a sandbox, or the rights of a file not its own. A
    file of its own that is merely read-only is no wall: it could make it
    writable again. Opens the file to add to it, and adds nothing."""
    try:
        info = os.stat(trust)
    except OSError as exc:
        raise SetupError(f"{trust} cannot be read "
                         f"({type(exc).__name__})") from None
    if info.st_uid == os.getuid() and not info.st_mode & stat.S_IWUSR:
        return False
    try:
        fd = os.open(trust, os.O_WRONLY | os.O_APPEND)
    except OSError as exc:
        # Refused, or a read-only mount, as Linux's sandbox has it.
        if isinstance(exc, PermissionError) or exc.errno == errno.EROFS:
            return True
        raise SetupError(f"{trust} cannot be opened "
                         f"({type(exc).__name__})") from None
    os.close(fd)
    return False
