"""Claude Code's sandbox around a helper's clone (ADR 0015, rule 9).

``tigerharness helper setup`` writes it into the clone's
``.claude/settings.local.json``, which git does not commit: it names this
computer's folders. From the next session started in the clone:

- each Bash command, a sub-agent's too, runs inside the sandbox and may
  not be run outside it. Of the logins' home folders (all of ``/Users``
  on a Mac, ``/home`` elsewhere) it reads only the clone; of
  TigerHarness's folder the project folders, every project's notes
  included, and the old place's files the scan reads (not a lead's
  sign-in); the helper's notebook, the helper's own GitHub CLI folder,
  Claude Code's records of sessions (``helper watch`` reads when the
  work moved) and, on Linux, its shell snapshots (each command reads
  one), git's settings and the programs it runs (and Claude Code opens
  some of its own files). It writes the clone, uv's cache (in the
  clone, also from a worktree), the notebook, the helper's two lock
  files, its notes in ``working/`` and its temporary folder. It reads,
  and never writes, the plan usage that ``helper start`` keeps read
  beside the session (:mod:`.usage`). Its hosts are GitHub's and PyPI's;
- Claude Code's Read tool refuses files outside the clone;
- Claude Code makes a sub-agent's worktree from the clone's own HEAD
  (:data:`WORKTREE`), which :mod:`.base` checks: by default it would make
  it from the fork's default branch;
- deny rules keep Bash commands, and the Edit and Write tools, which the
  sandbox does not bind, off what decides trust and sign-in in
  TigerHarness's folder (every project's trust file, lead's list and
  move marker, other projects' folders, the lead's sign-in:
  :func:`.project.closed_places`), the program the hook runs and the
  Python it runs on, and what a session started in the clone loads or
  runs (:data:`KEPT`, :data:`HOME_KEPT`).

It is a second layer, not the wall: Claude Code's documentation calls
its sandbox no security boundary. Git data written inside it can make git
run a program later outside it, and on a Mac it leaves the login's
keychain in reach. The wall is a computer login of the helper's own.
"""

# vendor words left: 20 (ADR 0019)

from __future__ import annotations

import contextlib
import json
import os
import plistlib
import re
import pwd
import secrets
import stat
from pathlib import Path
from typing import Any, Callable

from . import github, usage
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

#: Where Claude Code starts the worktree it makes for a sub-agent
#: (``isolation: "worktree"``): from the clone's own HEAD, which
#: :func:`.base.choose` checks is a commit of the project's base branch.
#: Its default, ``fresh``, is the fork's default branch, ``main``, which
#: lacks what the sandbox keeps a command from writing there: the switch
#: to the order's branch failed (2026-12-24).
WORKTREE = {"baseRef": "head"}

#: Claude Code's own folder where it keeps the shell snapshot each
#: command reads first. Under the home folder, which a command may not
#: read: on Linux (2.1.346) every command failed without it, with no
#: output, so it is read there. It holds the PATH and Claude Code's shell
#: functions. On a Mac commands ran without it (2.1.357, 2026-12-24).
SNAPSHOTS = "shell-snapshots"

#: git's own settings files under ``~/.config/git``, and not its
#: ``credentials`` file there.
GIT_FILES = ("config", "ignore", "attributes")

#: Files in the clone that Claude Code's Edit and Write tools must leave
#: alone: what the next session loads, and what git runs.
KEPT = (".claude/settings.json", ".claude/settings.local.json",
        ".claude/skills/**", ".claude/hooks/**", ".claude/agents/**",
        ".claude/commands/**", ".claude/rules/**", ".claude/output-styles/**",
        ".claude/CLAUDE.md", "CLAUDE.md", "CLAUDE.local.md", "AGENTS.md",
        ".mcp.json", "src/**", ".venv/**", ".git/hooks/**", ".git/config")
#: What the next session, git outside the sandbox, and the login's next
#: terminal load or run from its home folder: its own Claude Code
#: settings, memory file, skills, agents, commands, hooks, rules, output
#: styles and plugins, its MCP servers (``~/.claude.json``), git's
#: settings, the shells' startup files and the common folders they load
#: from, what starts at login, ssh's settings and keys, uv's settings
#: (what an install fetches), the folder uv puts programs in, and
#: Python's own packages for this login (a ``.pth`` file there runs). Not
#: all of ``~/.claude``: Claude Code writes its records of each session
#: there (the files right in it are kept too, :func:`block`).
HOME_KEPT = (".claude/settings.json", ".claude/settings.local.json",
             ".claude/CLAUDE.md", ".claude/skills/**", ".claude/agents/**",
             ".claude/commands/**", ".claude/hooks/**", ".claude/rules/**",
             ".claude/output-styles/**", ".claude/plugins/**", ".claude.json",
             ".gitconfig", ".config/git/config", ".config/git/attributes",
             ".profile", ".bashrc", ".bash_profile", ".bash_login",
             ".bash_logout", ".zshenv", ".zprofile", ".zshrc", ".zlogin",
             ".zlogout", ".config/fish/**", "Library/LaunchAgents/**",
             ".config/systemd/user/**", ".config/autostart/**", ".ssh/**",
             ".config/uv/**", ".local/bin/**", ".config/zsh/**",
             ".oh-my-zsh/**", ".bashrc.d/**", ".bash_aliases",
             ".config/environment.d/**", ".local/lib/**",
             "Library/Python/**")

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
    """The login's own Claude Code settings, in the home folder its
    password entry names."""
    return github.real_home() / ".claude" / "settings.json"


#: A name a deny rule takes as it is: no pattern, nothing that ends it.
_PLAIN_NAME = re.compile(r"[A-Za-z0-9._-]+")


def _all_files_in(folder: Path) -> list[str]:
    """The names of what is right in *folder* and is no folder, sorted:
    none when it is missing, :class:`SetupError` when it cannot be
    listed."""
    try:
        with os.scandir(folder) as found:
            return sorted(entry.name for entry in found
                          if not entry.is_dir(follow_symlinks=False))
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise SetupError(f"{folder} cannot be listed "
                         f"({type(exc).__name__})") from None


def files_in(folder: Path) -> list[str]:
    """What is right in *folder* and is no folder (a status line's
    script, say), named only with letters, digits, ``.``, ``_`` and
    ``-``, which a deny rule takes as they are."""
    return [name for name in _all_files_in(folder)
            if _PLAIN_NAME.fullmatch(name)]


def odd_files_in(folder: Path) -> list[str]:
    """What is right in *folder*, is no folder, and is named otherwise:
    no deny rule keeps it (setup says so)."""
    return [name for name in _all_files_in(folder)
            if not _PLAIN_NAME.fullmatch(name)]


def settings_path(clone: Path) -> Path:
    """The clone's own Claude Code settings, which git does not commit."""
    return clone / ".claude" / "settings.local.json"


#: The most of the clone's settings file setup reads (as the notebook).
SETTINGS_MAX = 1 << 20


def _folder(path: Path, make: bool = False) -> int:
    """The clone's ``.claude`` folder at *path*, opened once, never
    through a link: a session writes the clone, and setup, outside the
    sandbox, would read and write another project's settings through
    it. Made when missing with *make*; else FileNotFoundError then."""
    if make:
        with contextlib.suppress(FileExistsError):
            path.mkdir()
    try:
        return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                       | os.O_CLOEXEC)
    except OSError as exc:
        if isinstance(exc, FileNotFoundError) and not make:
            raise
        raise SetupError(f"{path} is not a folder of the clone's own "
                         f"({type(exc).__name__}: a link, say): make it "
                         f"one, then run setup again") from None


def _read_bytes(path: Path) -> bytes | None:
    """The bytes of the settings file *path*, None when there is none:
    never through a link (its folder's too), a pipe or a device, nor of
    a file with a second name, nor past :data:`SETTINGS_MAX`."""
    try:
        folder = _folder(path.parent)
    except FileNotFoundError:
        return None
    try:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                     | os.O_CLOEXEC, dir_fd=folder)
    except FileNotFoundError:
        return None
    finally:
        os.close(folder)
    with os.fdopen(fd, "rb") as fh:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise SetupError(f"{path} is not a plain file with one name: "
                             f"make it one (or move it), then run setup "
                             f"again")
        raw = fh.read(SETTINGS_MAX + 1)
    if len(raw) > SETTINGS_MAX:
        raise SetupError(f"{path} is longer than {SETTINGS_MAX >> 20} MiB: "
                         f"mend or move it, then run setup again")
    return raw


def read(path: Path) -> dict[str, Any]:
    """The settings file at *path*, empty when there is none:
    :class:`SetupError` when it is there but not as Claude Code reads
    it, or not a plain file (:func:`_read_bytes`)."""
    try:
        raw = _read_bytes(path)
        data = json.loads(raw.decode("utf-8")) if raw is not None else {}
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


def homes(mac: bool) -> Path:
    """Where the logins' home folders are: a command may read none of
    them, but the helper's own paths (:func:`block`)."""
    return Path("/Users") if mac else Path("/home")


def program_folders(home: Path, which: Callable[[str], str | None],
                    *pythons: Path, top: Path | None = None) -> list[Path]:
    """The folders under *home*, or under *top* (:func:`homes`: Linuxbrew
    keeps its programs there), that hold git, gh or uv, as the PATH finds
    them and where they really are, and *pythons*: the Python setup runs
    on (the clone's ``.venv`` is made from it: pyenv's, say), and the
    install setup runs from, the program every command and the hook run
    (``uv tool``'s, wherever ``UV_TOOL_DIR`` puts it)."""
    walled = [p for p in (home, top) if p is not None]

    def inside(path: Path) -> bool:
        return any(w in path.parents for w in walled)
    found = list(dict.fromkeys(p for p in pythons if inside(p)))
    for name in PROGRAMS:
        where = which(name)
        if where:
            found += [p for p in dict.fromkeys(
                (Path(where).parent, Path(where).resolve().parent))
                if inside(p) and p not in found]
    return found


def open_homes(own: Path, top: Path, programs: tuple[Path, ...] = (),
               logins: Callable[[], list[Any]] = pwd.getpwall) -> list[Path]:
    """The other logins' home folders in *top* that this login may list
    or pass through: a session misled here could read what they keep,
    as the sandbox is no wall. Each one's login closes it with ``chmod
    700``. Not one that holds a folder of *programs* the helper runs
    (Homebrew's on Linux): closed, it would cut them off."""
    found: list[Path] = []
    for entry in logins():
        home = Path(entry.pw_dir)
        if home.parent != top or home in found or any(
                home == place or home in place.parents for place in programs):
            continue
        try:
            if os.path.samefile(home, own):
                continue
        except OSError:
            continue  # not there
        if os.access(home, os.R_OK) or os.access(home, os.X_OK):
            found.append(home)
    return sorted(found)


def block(clone: Path, trust: Path, home: Path, gh: Path, mac: bool,
          programs: list[Path], claude: Path, notebook: Path,
          closed: list[str], scanned: list[Path], *,
          installs: list[Path]) -> dict[str, Any]:
    """What setup puts into the clone's settings: ``sandbox``, the
    permission that keeps Claude Code's Read tool in the clone, the
    ``deny`` rules, uv's cache in ``env``, and where a sub-agent's
    worktree starts (:data:`WORKTREE`). (Not the one that keeps
    Edit and Write in the clone: it takes away the EnterWorktree tool.)
    Of TigerHarness's folder, a command reads the project's folder and
    the *scanned* places, whose private words the scan reads: not the
    rest, such as a lead's sign-in. Edit and Write may change neither
    the trust file nor the *closed* places (:func:`.project.closed_places`).
    Claude Code makes each Edit deny rule a write deny of the sandbox
    as well, which wins over ``allowWrite``: so no rule may cover a place
    the helper's commands write."""
    reads = list(dict.fromkeys([
        clone, trust.parent, *scanned, notebook, gh,
        usage.reading_folder(home), claude / "projects",
        *([] if mac else [claude / SNAPSHOTS]), home / ".gitconfig",
        *(home / ".config" / "git" / name for name in GIT_FILES),
        home / ".local" / "bin",
        *(home / ".local" / "share" / "uv" / name
          for name in ("python", "tools")),
        *programs]))
    sandbox: dict[str, Any] = {
        "enabled": True,
        "failIfUnavailable": True,
        "allowUnsandboxedCommands": False,
        "network": {"allowedDomains": list(HOSTS)},
        "filesystem": {
            "denyRead": ["~/", str(homes(mac))],
            "allowRead": [str(p) for p in reads],
            # uv's cache too: a session that moved into a worktree may
            # write only there, and the cache is the clone's.
            "allowWrite": [*(str(trust.parent / name) for name in LOCKS),
                           str(trust.parent / WORKING),
                           str(clone / UV_CACHE),
                           # `notebook before` and `after` (ADR 0017)
                           str(notebook)],
        },
    }
    if mac:
        # gh checks GitHub's certificate through the system, which the
        # stricter network wall keeps it from.
        sandbox["enableWeakerNetworkIsolation"] = True
    return {
        "sandbox": sandbox,
        "permissions": {"blockReadsOutsideWorkingDirectories": True},
        # "//" starts a path from the top folder; "/" alone would start
        # it from the session's own folder, a worktree's too.
        "deny": list(dict.fromkeys([
            f"Edit(/{trust})", *(f"Edit(/{place})" for place in closed),
            *(f"Edit(/{clone}/{name})" for name in KEPT),
            *(f"Edit(/{home}/{name})" for name in HOME_KEPT),
            # Claude Code's folder, wherever CLAUDE_CONFIG_DIR puts it: the
            # same, and the files right in it.
            *(f"Edit(/{claude}/{name})" for name in (
                *(name.removeprefix(".claude/") for name in HOME_KEPT
                  if name.startswith(".claude/")),
                *([] if claude == home / ".claude" else [".claude.json"]),
                *files_in(claude))),
            *(f"Edit(/{path}/**)" for path in installs),
            f"Edit(/{usage.reading_folder(home)}/**)"])),
        "env": {"UV_CACHE_DIR": str(clone / UV_CACHE)},
        "worktree": dict(WORKTREE),
    }


def merged(data: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any]:
    """The settings file *data* (:func:`read`) with *settings*
    (:func:`block`) put in, keeping all else it holds: of its own
    ``sandbox`` and ``worktree``, the keys setup does not set, also
    within its ``filesystem`` and ``network``."""
    perms = data.get("permissions", {})
    deny = perms.get("deny", [])
    had = data.get("sandbox")
    had = had if isinstance(had, dict) else {}
    walls = {**had, **settings["sandbox"]}
    for key in ("filesystem", "network"):
        if isinstance(had.get(key), dict):
            walls[key] = {**had[key], **settings["sandbox"][key]}
    trees = data.get("worktree")
    trees = trees if isinstance(trees, dict) else {}
    return {**data, "sandbox": walls,
            "env": {**data.get("env", {}), **settings["env"]},
            "worktree": {**trees, **settings["worktree"]},
            "permissions": {**perms, **settings["permissions"],
                            "deny": deny + [rule for rule in settings["deny"]
                                            if rule not in deny]}}


def _replace(path: Path, text: str) -> None:
    """Write *text* to *path* aside first, under a name nobody can know
    before, then put it in place: all in its folder opened once
    (:func:`_folder`), so never through a link a session planted."""
    folder = _folder(path.parent, make=True)
    try:
        tmp = f".{path.name}-{secrets.token_hex(8)}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                     | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(tmp, path.name, src_dir_fd=folder, dst_dir_fd=folder)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp, dir_fd=folder)
            raise
    finally:
        os.close(folder)


def write(clone: Path, trust: Path, data: dict[str, Any]) -> Path:
    """Write *data* (:func:`merged`) as the clone's settings file; make
    the folder the sandbox lets a command write (it must exist for it
    to), the plan usage's folder (the same) and uv's cache. The lock
    files are :func:`.helper.make_locks`'s and the exclude file
    :func:`.project.add_lines`'s, both made first: a session may write
    where they are, so only those open them."""
    path = settings_path(clone)
    _replace(path, json.dumps(data, indent=2) + "\n")
    trust.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    (trust.parent / WORKING).mkdir(exist_ok=True)
    usage.reading_folder(github.real_home()).mkdir(parents=True,
                                                   exist_ok=True)
    (clone / UV_CACHE).mkdir(exist_ok=True)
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
    files = walls.get("filesystem")
    if isinstance(files, dict) and files.get("disabled") is True:
        found.append("turns off the file walls of Claude Code's sandbox "
                     "(filesystem.disabled)")
    return found


def problems(roots: tuple[Path, ...] | None = None,
             plists: tuple[str, ...] | None = None,
             user: Path | None = None) -> list[str]:
    """What opens Claude Code's sandbox on this computer, in sentences:
    an administrator's settings that turn it off or let commands out of
    it, or turn off its file walls; the login's own ``excludedCommands``,
    which add to the clone's, and ``filesystem.disabled``, which the
    clone's settings cannot turn back (its others the clone's outrank);
    and any of those files that cannot be read."""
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
                  if path != user or how.endswith(("(excludedCommands)",
                                                   "(filesystem.disabled)"))]
    return found


def missing_tools(linux: bool, which: Callable[[str], str | None]) -> list[str]:
    """What Claude Code's sandbox needs on Linux and this computer lacks."""
    return [tool for tool in ("bwrap", "socat") if linux and not which(tool)]
