"""An always-on Claude Code Remote Control server per team (ADR 0014).

``claude remote-control`` serves one folder to the claude.ai and Claude
mobile apps: the Operator opens a session on the phone and it runs on
this machine, in the team root, with the team's own settings. This
module installs it as a systemd *user* unit so it starts at boot (with
``loginctl enable-linger``) and comes back whenever it exits. The server
quits on its own after about ten minutes offline, and nothing in Claude
Code can change that, so ``Restart=always`` is what keeps it up.

One unit per team, named ``claude-rc-<team>.service``. Ownership is
decided by content, never by name: a unit belongs to a team when its
``WorkingDirectory=`` is that team root. That is what :func:`owned_units`
checks, and what ``tigerharness dismiss`` uses (the cross-root rule from
the 2026-06-12 bridge incident).

Choices baked into the unit, all verified on 2026-12-07/08 with Claude
Code v2.1.300:

- ``--spawn=same-dir``: every phone session works in the live team root.
  ``worktree`` would split ``journal/`` and memory across copies.
- ``--no-create-session-in-dir``: without it, every restart pre-creates
  an empty session in the app's list.
- ``--remote-control-session-name-prefix <team>``: sessions are listed
  as ``<team>-...`` instead of ``<hostname>-...``.
- An explicit ``PATH``: a systemd user unit gets only ``/usr/bin:/bin``,
  which hides ``claude``, ``git``, ``uv`` and friends from the sessions.
  The team's own ``tigerharness`` folder (:func:`team_bin_dir`) closes
  it, so skills can run ``tigerharness journal ...`` from a phone session
  while ``python3`` still resolves to the system one.
- ``TIGERHARNESS_RC_UNIT=<unit>``: every session the server spawns
  inherits it, so a command run *from a phone session* knows it lives
  inside the unit. Restarting or stopping that unit would kill the
  command halfway, so :func:`install` defers the restart and ``dismiss``
  refuses.
- Limits (:data:`LIMITS`): the server holds every phone session of the
  team, and their helpers, test runs and probes, so a runaway in one (a
  test reading ``/dev/zero``, a fork bomb) is stopped inside this unit and
  touches nothing else on the computer, as the drives' limits do for
  drives. ``OOMPolicy=continue``: a process stopped for memory ends alone,
  not every phone session of the team.

Nothing may restart an installed server unasked: that ends every phone
session of the team. So ``init --refresh`` brings an installed unit to the
current render through :func:`refresh`, which writes the file and runs only
``daemon-reload``; that puts the memory and process limits on the running
server at once (measured, systemd 262).

Linux only. The server needs the normal claude.ai login on this machine
(API keys and ``CLAUDE_CODE_OAUTH_TOKEN`` cannot start Remote Control).
"""

# vendor words left: 58 (ADR 0019)
from __future__ import annotations

import argparse
import contextlib
import errno
import logging
import os
import hashlib
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import markers
from ._logging import ALSO_PRINTED

log = logging.getLogger("tigerharness.remote_control")

UNIT_PREFIX = "claude-rc-"
#: Set in the unit, so it reaches every session the server spawns.
INSIDE_ENV = "TIGERHARNESS_RC_UNIT"
_SYSTEMCTL_TIMEOUT_S = 60.0
#: The first line of a unit the generator writes, followed by the sha256 of
#: the rest of the file. A unit whose stamp matches is exactly as rendered.
#: (The drive timer's units carry the same stamp.)
STAMP_PREFIX = "# tigerharness-render: "
#: The server's share of the computer's memory, as a drive's: the phone
#: sessions run the same work as drives (reviews, test suites, probes).
#: Measured here, the server with its sessions peaked at 737 MB and 49
#: tasks over a week (2026-12-15 to 22); past runs 78 to 252 MB.
_MEMORY_SHARE = 75
_TASKS_MAX = 512
#: The unit's limits. No swap: swap counts too, or a runaway fills it
#: first. ``OOMPolicy=continue``: the kernel stops one process and the
#: other phone sessions live on; under systemd's default, ``stop``, one
#: process stopped (even by a computer-wide shortage, as on 2026-12-15)
#: ended every phone session of the team. No ``OOMScoreAdjust``: the user
#: manager's default (200 on systemd 262) stays, under the drives' 500, so
#: in a computer-wide shortage a drive goes first.
LIMITS = (
    ("MemoryMax", f"{_MEMORY_SHARE}%"),
    ("MemorySwapMax", "0"),
    ("TasksMax", str(_TASKS_MAX)),
    ("OOMPolicy", "continue"),
)
#: :func:`refresh` writes new limits on a running server only when it uses
#: at most this share of them: a reload puts them on the server at once,
#: and the kernel then stops processes of a server over its new memory
#: limit until it fits (phone sessions, or the server, which ends them
#: all); over its new process limit, no session can start a command.
_WELL_UNDER = 0.5
#: The most :func:`refresh` reads of a unit file (ours are under 2 KiB).
_UNIT_READ_MAX = 64 * 1024

Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def _is_linux() -> bool:
    return sys.platform.startswith("linux")


def _have_systemctl() -> bool:
    return shutil.which("systemctl") is not None


def _systemctl(  # pragma: no cover - replaced by a recorder in the suite
    args: list[str], timeout: float = _SYSTEMCTL_TIMEOUT_S,
) -> "subprocess.CompletedProcess[str]":
    """Run ``systemctl --user <args>``. The suite replaces this with a
    recorder (``tests/conftest.py``), so a test can never touch the real
    user manager; tests that check the calls pass ``runner=``."""
    return subprocess.run(
        ["systemctl", "--user", *args],
        check=False, capture_output=True, text=True, timeout=timeout,
    )


def default_unit_dir(home: Path | None = None) -> Path:
    return (home or Path.home()) / ".config" / "systemd" / "user"


def unit_slug(team_dir: Path) -> str:
    """Lower-case, unit-safe form of the team folder's name."""
    slug = re.sub(r"[^a-z0-9_.-]+", "-", team_dir.name.lower()).strip("-.")
    return slug or "team"


def unit_name(team_dir: Path) -> str:
    return f"{UNIT_PREFIX}{unit_slug(team_dir)}.service"


def find_claude(
    *, home: Path | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> Path | None:
    """The ``claude`` the unit should run.

    The native installer's ``~/.local/bin/claude`` comes first: it is a
    symlink the installer moves on every update, so the unit keeps
    running the current version. It is deliberately *not* resolved.
    Otherwise the first ``claude`` on ``PATH``.
    """
    native = (home or Path.home()) / ".local" / "bin" / "claude"
    if native.exists() and os.access(native, os.X_OK):
        return native
    found = which("claude")
    return Path(found) if found else None


def _is_venv_bin(entry: str) -> bool:
    return (
        "/.venv/" in entry + "/"
        or (Path(entry).parent / "pyvenv.cfg").exists()
        or entry == os.path.join(os.environ.get("VIRTUAL_ENV", "\0"), "bin")
    )


def service_path(current_path: str, claude_bin: Path) -> str:
    """The ``PATH`` to bake into the unit.

    ``claude``'s own directory first, then the caller's ``PATH`` minus
    entries that would go stale or surprise a session: relative entries,
    ``/nix/store/...`` paths (garbage-collected on NixOS) and virtualenv
    ``bin`` directories (they would shadow the system ``python``).
    ``/usr/bin`` and ``/bin`` close the list so it is never empty.
    """
    entries = [str(claude_bin.parent)]
    for entry in current_path.split(os.pathsep):
        if not entry:
            continue
        entry = entry.rstrip("/") or "/"
        if (
            not os.path.isabs(entry)
            or entry.startswith("/nix/store/")
            or _is_venv_bin(entry)
        ):
            continue
        entries.append(entry)
    entries += ["/usr/bin", "/bin"]
    return os.pathsep.join(dict.fromkeys(entries))


def _which_tigerharness() -> str | None:
    """``tigerharness`` on this process's PATH. A function, so the suite can
    keep the host's own install out of every unit (``tests/conftest.py``)."""
    return shutil.which("tigerharness")


def _is_throwaway(bin_dir: Path) -> bool:
    """A folder that may vanish under a unit: the Nix store, a temp dir
    (``/tmp`` itself as well as ``$TMPDIR``), a tool cache (``uvx`` and
    ``pipx run`` install under ``.cache``), or a git worktree, which is
    deleted when its branch lands."""
    text = str(bin_dir) + "/"
    temps = {tempfile.gettempdir().rstrip("/") + "/", "/tmp/"}
    return (
        text.startswith("/nix/store/")
        or any(text.startswith(temp) for temp in temps)
        or "/.worktrees/" in text
        or ".cache" in bin_dir.parts
    )


def team_bin_dir(
    team_dir: Path, *, which: Callable[[], str | None] | None = None,
) -> Path | None:
    """The folder holding the team's ``tigerharness``, or None.

    ``<team>/.venv/bin`` first, then ``<team>/../.venv/bin`` (one venv for
    every team under a shared root), then the folder of the
    ``tigerharness`` on PATH unless it is a throwaway one
    (:func:`_is_throwaway`), which a unit would outlive.
    """
    for venv in (team_dir / ".venv", team_dir.parent / ".venv"):
        exe = venv / "bin" / "tigerharness"
        if exe.is_file() and os.access(exe, os.X_OK):
            return exe.parent
    found = (which or _which_tigerharness)()
    if found:
        bin_dir = Path(found).absolute().parent
        if not _is_throwaway(bin_dir):
            return bin_dir
    return None


def path_with_bin_dir(path_env: str, bin_dir: Path | None) -> str:
    """*path_env* with *bin_dir* appended last, once.

    Last on purpose: the folder is a virtualenv's ``bin``, and anywhere
    earlier its ``python3`` would shadow the system one for every session.
    """
    if bin_dir is None or str(bin_dir) in path_env.split(os.pathsep):
        return path_env
    return os.pathsep.join([path_env, str(bin_dir)]) if path_env else str(bin_dir)


def _check_value(value: str) -> str:
    """Refuse a value that could break out of its unit line."""
    if any(ord(c) < 32 or c in '"\\' for c in value):
        raise ValueError(f"cannot put {value!r} in a systemd unit")
    return value


def _spec(value: str) -> str:
    """Escape systemd's ``%`` specifiers (every field below expands them)."""
    return _check_value(value).replace("%", "%%")


#: Characters an ``Exec*=`` word may hold without quotes. Anything else is
#: special to systemd's word splitting (a space, ``'``, ``;``) or to a
#: shell, and gets double quotes.
_PLAIN_WORD_RE = re.compile(r"^[A-Za-z0-9_./:@+,=-]+$")


def _quote_word(value: str, escaped: str) -> str:
    return escaped if _PLAIN_WORD_RE.match(value) else f'"{escaped}"'


def _exec_word(value: str) -> str:
    """An argument of an ``Exec*=`` line.

    ``%`` and ``$`` are escaped (systemd expands both in arguments), and a
    word with anything but plain characters is double-quoted: systemd
    splits on spaces and treats ``'`` as a quote, so ``/home/O'Neil/x``
    would otherwise break the line. ``_check_value`` has already refused
    ``"``, ``\\`` and control characters, so nothing inside the quotes
    needs escaping. Only ``Exec*=`` lines unquote; ``WorkingDirectory=``
    is taken literally and must never be quoted.
    """
    return _quote_word(value, _spec(value).replace("$", "$$"))


def _exec_path(value: str) -> str:
    """The executable of an ``Exec*=`` line, which systemd treats apart
    from the arguments: it expands ``%`` specifiers but never ``$``, so
    ``$`` stays as it is, and it refuses any quote in the path, so a
    path with ``'`` raises ValueError (a symlink without one works).
    Verified with systemd 262 (``systemd-analyze verify``)."""
    if "'" in value:
        raise ValueError(
            f"cannot run {value!r} from a systemd unit: systemd refuses an "
            f"executable path with a quote in it. Use a path without one "
            f"(a symlink works).")
    return _quote_word(value, _spec(value))


def _digest(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _stamped(body: str) -> str:
    """*body* under its render stamp (:data:`STAMP_PREFIX`)."""
    return f"{STAMP_PREFIX}{_digest(body)}\n{body}"


def stamp_matches(text: str) -> bool:
    """Whether *text* is a unit exactly as the generator wrote it: its
    first line is a render stamp, and the stamp is the sha256 of the rest."""
    first, newline, body = text.partition("\n")
    return (bool(newline) and first.startswith(STAMP_PREFIX)
            and first.removeprefix(STAMP_PREFIX) == _digest(body))


def render_unit(
    *, team_dir: Path, claude_bin: Path, path_env: str,
) -> str:
    """The unit text, with every path absolute so ``cat`` reads cleanly,
    under its render stamp.

    Raises ValueError for a path that cannot be written into a unit
    (control characters, quotes, backslashes).
    """
    slug = unit_slug(team_dir)
    name = unit_name(team_dir)
    exe = _exec_path(str(claude_bin))
    limits = "\n".join(f"{key}={value}" for key, value in LIMITS)
    return _stamped(f"""\
[Unit]
Description=Claude Code Remote Control server for team {_spec(team_dir.name)}
After=network-online.target
Wants=network-online.target
# Never stop retrying: the server exits after ~10 minutes offline by
# design, and a long outage must not leave it dead once the network is back.
StartLimitIntervalSec=0

[Service]
Type=simple
WorkingDirectory={_spec(str(team_dir))}
Environment="PATH={_spec(path_env)}"
Environment={INSIDE_ENV}={name}
# same-dir: phone sessions work in the live team root (never worktree,
# which splits journal/ and memory across copies). No pre-created session,
# so a restart does not add an empty session to the app's list.
ExecStart={exe} remote-control --spawn=same-dir --no-create-session-in-dir --remote-control-session-name-prefix {slug}
Restart=always
# Back off from 10 s to 1 min while it keeps failing (an untrusted folder,
# a logged-out machine). systemd only resets this count on a manual start,
# so the ceiling stays low: a later network drop waits at most a minute.
# systemd < 254 ignores the two Steps keys and retries every 10 s.
RestartSec=10
RestartSteps=3
RestartMaxDelaySec=60
# Limits: a runaway in a phone session (a test reading /dev/zero, a fork
# bomb) stays inside this unit, where the kernel stops it and nothing
# else. continue: a process stopped for memory ends alone, not every phone
# session of the team. To change them, see "Memory and process limits" in
# docs/remote-control.md: a drop-in, which a refresh leaves alone.
{limits}
# Logs: journalctl --user -u {name.removesuffix(".service")}
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=default.target
""")


def _render_unit_0_7(
    *, team_dir: Path, claude_bin: Path, path_env: str,
) -> str:
    """The unit as tigerharness rendered it before the limits (0.7.x, and
    ``develop`` up to 4f6a9e7), with no render stamp. Frozen: never edit
    it. :func:`refresh` counts an unstamped unit equal to it, with the
    unit's own ``PATH`` and ``claude``, as unedited.
    Raises ValueError as :func:`render_unit`."""
    slug = unit_slug(team_dir)
    name = unit_name(team_dir)
    exe = _exec_path(str(claude_bin))
    return f"""\
[Unit]
Description=Claude Code Remote Control server for team {_spec(team_dir.name)}
After=network-online.target
Wants=network-online.target
# Never stop retrying: the server exits after ~10 minutes offline by
# design, and a long outage must not leave it dead once the network is back.
StartLimitIntervalSec=0

[Service]
Type=simple
WorkingDirectory={_spec(str(team_dir))}
Environment="PATH={_spec(path_env)}"
Environment={INSIDE_ENV}={name}
# same-dir: phone sessions work in the live team root (never worktree,
# which splits journal/ and memory across copies). No pre-created session,
# so a restart does not add an empty session to the app's list.
ExecStart={exe} remote-control --spawn=same-dir --no-create-session-in-dir --remote-control-session-name-prefix {slug}
Restart=always
# Back off from 10 s to 1 min while it keeps failing (an untrusted folder,
# a logged-out machine). systemd only resets this count on a manual start,
# so the ceiling stays low: a later network drop waits at most a minute.
# systemd < 254 ignores the two Steps keys and retries every 10 s.
RestartSec=10
RestartSteps=3
RestartMaxDelaySec=60
# Logs: journalctl --user -u {name.removesuffix(".service")}
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=default.target
"""


def _unit_lines(unit_path: Path) -> list[str]:
    """The lines of a unit file, or none when it cannot be read as one: a
    regular file of at most :data:`_UNIT_READ_MAX` bytes of UTF-8. Anyone
    can put a file in the unit folder, and a FIFO there would block this
    read for good, a link to ``/dev/zero`` fill the memory."""
    try:
        fd = os.open(unit_path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY
                     | os.O_CLOEXEC)
    except (OSError, ValueError):  # ValueError: a NUL in the path
        return []
    try:
        data = _read_regular(fd)
    finally:
        os.close(fd)
    if data is None:
        return []
    try:
        return data.decode("utf-8").splitlines()
    except ValueError:  # not text
        return []


def _read_regular(fd: int) -> bytes | None:
    """The bytes of *fd* when it is a regular file of at most
    :data:`_UNIT_READ_MAX` bytes, else None."""
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        chunks, size = [], 0
        while size <= _UNIT_READ_MAX:
            chunk = os.read(fd, _UNIT_READ_MAX + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    except OSError:
        return None
    return b"".join(chunks) if size <= _UNIT_READ_MAX else None


def _value_of(line: str, key: str) -> str | None:
    """The value of a ``key=value`` unit *line*, spaces around ``=``
    allowed, stripped; None for any other line. String tests, no regex:
    a unit file may be anyone's, and a pattern with two open-ended parts
    took seconds on one long line of spaces."""
    line = line.strip()
    if not line.startswith(key):
        return None
    rest = line[len(key):].lstrip()
    return rest[1:].strip() if rest.startswith("=") else None


def read_working_directory(unit_path: Path) -> Path | None:
    """The unit's ``WorkingDirectory=``, resolved, or None.

    The last assignment wins, as in systemd. Only an absolute path counts
    (a leading ``-`` is systemd's "ignore if missing" mark); anything
    else is None, so ownership checks fail closed. ``%%`` is turned back
    into ``%``, undoing :func:`_spec`, so a team folder with a ``%`` in
    its path still owns its units.
    """
    return _working_directory_in(_unit_lines(unit_path))


def _working_directory_in(lines: list[str]) -> Path | None:
    """:func:`read_working_directory` of a unit's *lines*."""
    value = None
    for line in lines:
        found = _value_of(line, "WorkingDirectory")
        if found is not None:
            value = found.strip('"').removeprefix("-")
    value = value.replace("%%", "%") if value else value
    if not value or not os.path.isabs(value):
        return None
    try:
        return Path(value).resolve()
    except (OSError, ValueError, RuntimeError):
        # A NUL in the path (ValueError), a loop of links (RuntimeError
        # before 3.13): no folder, so owned by nobody, never a crash of
        # whatever looks (a crashed `init --refresh` undoes a landing).
        return None


def read_unit_path_env(unit_path: Path) -> str | None:
    """The PATH an installed unit carries (``%%`` unescaped), or None."""
    return _path_env_in(_unit_lines(unit_path))


def _path_env_in(lines: list[str]) -> str | None:
    """:func:`read_unit_path_env` of a unit's *lines*."""
    for line in lines:
        value = _value_of(line, "Environment")
        if (value is not None and value.startswith('"PATH=')
                and value.endswith('"') and len(value) > len('"PATH=')):
            return value[len('"PATH='):-1].replace("%%", "%")
    return None


def owned_units(team_dir: Path, unit_dir: Path) -> list[Path]:
    """Every ``claude-rc-*.service`` whose WorkingDirectory is *team_dir*."""
    team = team_dir.resolve()
    return [
        p for p in sorted(unit_dir.glob(f"{UNIT_PREFIX}*.service"))
        if read_working_directory(p) == team
    ]


@dataclass
class Result:
    """What :func:`install` or :func:`remove` did, for the CLI to report."""
    ok: bool
    unit_path: Path | None = None
    changed: bool = False
    messages: list[str] = field(default_factory=list)

    def fail(self, message: str) -> "Result":
        self.ok = False
        self.messages.append(message)
        # Every Result is printed by the command that asked for it (or
        # joined into its reason, as drive_timer.stop_drive does).
        log.warning("remote-control: %s", message, extra=ALSO_PRINTED)
        return self


def _run(runner: Runner, args: list[str], result: Result) -> bool:
    cmd = f"systemctl --user {' '.join(args)}"
    try:
        proc = runner(args)
    except (OSError, subprocess.SubprocessError) as exc:
        result.fail(f"{cmd} could not run: {exc}")
        return False
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        result.fail(f"{cmd} failed (exit {proc.returncode})"
                    f"{': ' + detail if detail else ''}")
        return False
    return True


def _is_team_root(team_dir: Path) -> bool:
    return (team_dir / "configs" / "personas.yaml").is_file()


def _unit_path_env(target: Path, team_dir: Path, claude_bin: Path) -> str:
    """The PATH ``install`` gives the unit: the installed unit's, else this
    shell's. A unit installed before :func:`team_bin_dir` existed gains
    that folder here, and that line is its only change."""
    kept = read_unit_path_env(target) if target.exists() else None
    path_env = kept or service_path(os.environ.get("PATH", ""), claude_bin)
    return path_with_bin_dir(path_env, team_bin_dir(team_dir))


def install(
    team_dir: Path,
    *,
    claude_bin: Path | None = None,
    path_env: str | None = None,
    unit_dir: Path | None = None,
    runner: Runner | None = None,
    force: bool = False,
    linger_dir: Path = Path("/var/lib/systemd/linger"),
    user: str | None = None,
) -> Result:
    """Write, enable and start the team's unit. Idempotent.

    An unchanged unit is left running, so live phone sessions are not
    cut. A changed unit is restarted, which may end them -- unless this
    very command runs inside that unit, where the restart is deferred. A
    reinstall keeps the installed unit's PATH unless *path_env* is given,
    so running it from another shell is not a change; it only appends the
    team's ``tigerharness`` folder when that is missing
    (:func:`path_with_bin_dir`).
    """
    team_dir = team_dir.resolve()
    unit_dir = unit_dir or default_unit_dir()
    result = Result(ok=True)
    if not _is_linux():
        return result.fail(
            f"Remote Control units are systemd user units (Linux); this is "
            f"{sys.platform!r}. Run `claude remote-control --spawn=same-dir` "
            f"in {team_dir} under your own service manager instead."
        )
    if runner is None:
        if not _have_systemctl():
            return result.fail(
                "systemctl not found: this machine has no systemd user "
                "manager to run the server."
            )
        runner = _systemctl
    if not _is_team_root(team_dir):
        return result.fail(
            f"{team_dir} is not a team root (no configs/personas.yaml)."
        )
    claude_bin = claude_bin or find_claude()
    if claude_bin is None:
        return result.fail(
            "claude not found (looked in ~/.local/bin and on PATH). "
            "Install Claude Code, or pass --claude PATH."
        )
    claude_bin = claude_bin.absolute()

    target = unit_dir / unit_name(team_dir)
    result.unit_path = target
    if target.exists() and read_working_directory(target) != team_dir and not force:
        return result.fail(
            f"{target.name} already serves "
            f"{read_working_directory(target) or 'an unreadable folder'}, not "
            f"{team_dir}. Two teams share a folder name; rename one, or "
            f"pass --force to repoint this unit."
        )
    others = [u.name for u in owned_units(team_dir, unit_dir) if u != target]
    if others:
        return result.fail(
            f"{team_dir} is already served by {', '.join(others)}. Two "
            f"servers on one folder would compete; remove that unit first."
        )
    if path_env is None:
        path_env = _unit_path_env(target, team_dir, claude_bin)
    try:
        text = render_unit(team_dir=team_dir, claude_bin=claude_bin,
                           path_env=path_env)
        previous = target.read_text(encoding="utf-8") if target.exists() else None
        result.changed = previous != text
        if result.changed:
            unit_dir.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + ".tmp")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, target)
            result.messages.append(f"wrote {target}")
    except (OSError, ValueError) as exc:
        return result.fail(f"could not write {target}: {exc}")

    name = target.name
    if not (_run(runner, ["daemon-reload"], result)
            and _run(runner, ["enable", name], result)):
        return result
    restart = result.changed and previous is not None
    if restart and os.environ.get(INSIDE_ENV) == name:
        result.messages.append(
            f"{name} updated, restart deferred: this session runs under it, "
            f"and a restart would end it. Run `systemctl --user restart "
            f"{name}` from a terminal, or it applies at the next restart."
        )
    elif _run(runner, ["restart" if restart else "start", name], result):
        result.messages.append(
            f"{name} enabled and {'restarted' if restart else 'running'}"
        )
    else:
        return result
    user = user or os.environ.get("USER") or Path.home().name
    if not (linger_dir / user).exists():
        result.messages.append(
            f"note: linger is off for {user}, so the server runs only while "
            f"you are logged in. `sudo loginctl enable-linger {user}` starts "
            f"it at boot."
        )
    return result


def remove(
    team_dir: Path,
    *,
    unit_dir: Path | None = None,
    runner: Runner | None = None,
) -> Result:
    """Stop, disable and delete every unit this team owns (by content).

    A unit that fails to stop keeps its file: deleting it would leave a
    server running that no later ``remove`` could find. Refused in a
    session that runs by itself (:mod:`tigerharness.markers`): the
    server is where the Operator's own chats run.
    """
    team_dir = team_dir.resolve()
    runner = runner or _systemctl
    unit_dir = unit_dir or default_unit_dir()
    result = Result(ok=True)
    refused = markers.refused("removing the Remote Control server")
    if refused:
        return result.fail(refused)
    units = owned_units(team_dir, unit_dir)
    if not units:
        result.messages.append(f"no Remote Control unit serves {team_dir}")
        return result
    if os.environ.get(INSIDE_ENV) in {u.name for u in units}:
        return result.fail(
            f"this session runs under {os.environ[INSIDE_ENV]}; stopping it "
            f"would end this command halfway. Run remove from a terminal."
        )
    for unit in units:
        if not _run(runner, ["stop", unit.name], result):
            result.messages.append(f"kept {unit}: the server may still run")
            continue
        # A disable failure (never enabled) must not keep the file.
        _run(runner, ["disable", unit.name], result)
        unit.unlink(missing_ok=True)
        result.changed = True
        result.messages.append(f"removed {unit}")
    _run(runner, ["daemon-reload"], result)
    return result


class _LeftAlone(Exception):
    """:func:`refresh` leaves the unit as it is; the message says why."""


def _installed_claude(lines: list[str]) -> Path | None:
    """The ``claude`` an installed unit runs: the first word of its last
    ``ExecStart=``, unquoted and ``%%`` unescaped, as :func:`_exec_path`
    wrote it; None when that is not an absolute path. A word read wrong
    only makes the render differ, and the unit is left alone."""
    value = None
    for line in lines:
        found = _value_of(line, "ExecStart")
        if found is not None:
            value = found
    if not value:
        return None
    if value.startswith('"'):
        word = value[1:].partition('"')[0]
    else:
        word = value.partition(" ")[0]
    word = word.replace("%%", "%")
    return Path(word) if os.path.isabs(word) else None


def _physical_memory() -> int:
    """What systemd takes a ``MemoryMax=`` percentage of: the computer's
    memory (``MemoryMax=75%`` read back as exactly 75% of ``MemTotal``,
    systemd 262)."""
    return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")


def _size(n: int) -> str:
    return f"{n / 2**30:.1f} GiB" if n >= 2**30 else f"{n / 2**20:.0f} MiB"


def _use_check(runner: Runner, name: str, memory_max: int) -> str | None:
    """Why the limits must not be written on *name* now, or None when its
    server uses well under them (:data:`_WELL_UNDER`), or nothing runs.
    Memory and swap count together: with no swap allowed, pages coming
    back from swap count against the memory limit. Read-only."""
    args = ["show", name, "-p",
            "ActiveState,MemoryCurrent,MemorySwapCurrent,TasksCurrent"]
    try:
        proc = runner(args)
    except (OSError, subprocess.SubprocessError):
        proc = None
    if proc is None or proc.returncode != 0:
        return (f"systemd did not say how much its server uses (`systemctl "
                f"--user show {name}` failed), and limits a server is "
                f"already over would stop it")
    said = dict(line.partition("=")[::2] for line in proc.stdout.splitlines())
    state = said.get("ActiveState")
    try:
        memory = int(said.get("MemoryCurrent", ""))
        swap = int(said.get("MemorySwapCurrent", "0").replace("[not set]", "0"))
        tasks = int(said.get("TasksCurrent", ""))
    except ValueError:
        if state in ("inactive", "failed"):
            return None  # nothing runs, so nothing can be stopped
        # Only a word from this list goes into the message.
        known = state in ("active", "activating", "deactivating",
                          "reloading", "refreshing", "maintenance")
        return (f"systemd did not say how much its server uses (it is "
                f"{state if known else 'in an unknown state'}), and limits a "
                f"server is already over would stop it")
    if memory + swap <= memory_max * _WELL_UNDER and tasks <= _TASKS_MAX * _WELL_UNDER:
        return None
    return (f"its server uses {_size(memory + swap)} of memory and {tasks} "
            f"tasks now, not well under the new limits ({_size(memory_max)}, "
            f"{_TASKS_MAX} tasks); put on it now, they could end its phone "
            f"sessions")


def _read_unit_at(dir_fd: int, name: str) -> str:
    """The text of unit *name* in the folder *dir_fd*, read the safe way:
    not through a link, a regular file with one name (a second name would
    let the write below change a file elsewhere too), bounded. Raises
    :class:`_LeftAlone`."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                     | os.O_NOCTTY | os.O_CLOEXEC, dir_fd=dir_fd)
    except OSError as exc:
        raise _LeftAlone(
            "it is a symbolic link, which a refresh does not follow"
            if exc.errno == errno.ELOOP else
            f"it cannot be read ({os.strerror(exc.errno or 0)})") from None
    try:
        links = os.fstat(fd).st_nlink
        data = _read_regular(fd)
    finally:
        os.close(fd)
    if data is None:
        raise _LeftAlone(f"it is not a regular file of at most "
                         f"{_UNIT_READ_MAX // 1024} KiB")
    if links != 1:
        raise _LeftAlone(f"it has {links} names (hard links), and a refresh "
                         f"writes only a file with one")
    try:
        return data.decode("utf-8")
    except ValueError:
        raise _LeftAlone("it is not text") from None


def _write_unit_at(dir_fd: int, name: str, text: str, was: str) -> None:
    """Replace unit *name* in *dir_fd* with *text*, whole: a new file of
    its own (``O_EXCL``, so a planted name is never written through), then
    a rename, both inside the folder opened once. Not when the unit is no
    longer *was*: somebody changed it meanwhile (:class:`_LeftAlone`)."""
    tmp = f".{name}.{secrets.token_hex(8)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                 | os.O_CLOEXEC, 0o644, dir_fd=dir_fd)
    try:
        try:
            os.fchmod(fd, 0o644)
            data = memoryview(text.encode("utf-8"))
            while data:
                data = data[os.write(fd, data):]
            os.fsync(fd)
        finally:
            os.close(fd)
        if _read_unit_at(dir_fd, name) != was:
            raise _LeftAlone("it changed while the refresh read it")
        os.replace(tmp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp, dir_fd=dir_fd)
        raise


def refresh(
    team_dir: Path,
    *,
    unit_dir: Path | None = None,
    runner: Runner | None = None,
    memory: Callable[[], int] | None = None,
) -> Result | None:
    """``init --refresh``: bring the team's installed unit to the current
    render, its limits included, without restarting the server.

    Only the unit :func:`owned_units` finds for this folder, under the name
    :func:`unit_name` gives it: never one found by its name alone, which a
    copy of the team folder shares. Its ``PATH`` and ``claude`` are kept.
    It is written only when it is unedited: its render stamp matches, or it
    has none and equals the render before the limits
    (:func:`_render_unit_0_7`); any other is left alone, with a note. And
    only when its server, if running, uses well under the new limits
    (:func:`_use_check`); else nothing is written, since any later
    ``daemon-reload``, from anywhere, would apply the file. Then one
    ``daemon-reload``, which puts the memory and process limits on the
    running server at once; nothing is started, stopped or restarted.

    None when the team has no Remote Control unit: none is installed. The
    result is always ok unless a step failed; a unit left alone is a note,
    never a failure (a failed ``init --refresh`` undoes a landing).
    """
    team_dir = team_dir.resolve()
    unit_dir = unit_dir or default_unit_dir()
    owned = owned_units(team_dir, unit_dir)
    if not owned:
        return None
    result = Result(ok=True)
    name = unit_name(team_dir)
    # Their names are not printed: anyone can name a file in the folder,
    # and the landing passes these lines on to agents.
    others = sum(unit.name != name for unit in owned)
    if others:
        result.messages.append(
            f"left {others} other unit{'s' if others > 1 else ''} that "
            f"serve{'' if others > 1 else 's'} {team_dir} unchanged: "
            f"tigerharness names this team's unit {name}, so "
            f"{'they were' if others > 1 else 'it was'} not written by "
            f"tigerharness (`tigerharness units` lists them)")
    if unit_dir / name not in owned:
        return result
    result.unit_path = unit_dir / name
    try:
        dir_fd = os.open(unit_dir, os.O_RDONLY | os.O_DIRECTORY
                         | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as exc:
        result.messages.append(
            f"left {name} unchanged: its folder cannot be opened safely "
            f"({os.strerror(exc.errno or 0)})")
        return result
    try:
        _refresh_at(dir_fd, team_dir, name, result, runner or _systemctl,
                    memory or _physical_memory)
    except _LeftAlone as exc:
        result.messages.append(f"left {name} unchanged: {exc}")
    except OSError as exc:  # the new file could not be made or moved in
        result.fail(f"left {name} unchanged: it could not be written "
                    f"({os.strerror(exc.errno or 0)})")
    finally:
        os.close(dir_fd)
    for line in result.messages:
        log.info("remote-control: %s", line)
    return result


def _refresh_at(dir_fd: int, team_dir: Path, name: str, result: Result,
                runner: Runner, memory: Callable[[], int]) -> None:
    """:func:`refresh` once the unit's folder is open. Raises
    :class:`_LeftAlone`."""
    was = _read_unit_at(dir_fd, name)
    lines = was.splitlines()
    if _working_directory_in(lines) != team_dir:
        raise _LeftAlone(f"it no longer serves {team_dir}")
    claude_bin, path_env = _installed_claude(lines), _path_env_in(lines)
    if claude_bin is None or path_env is None:
        raise _LeftAlone(
            "its claude or its PATH is not in the shape tigerharness "
            "writes: edited by hand")
    try:
        text = render_unit(team_dir=team_dir, claude_bin=claude_bin,
                           path_env=path_env)
        prior = _render_unit_0_7(team_dir=team_dir, claude_bin=claude_bin,
                                 path_env=path_env)
    except ValueError:
        raise _LeftAlone("its claude or its PATH cannot be written into a "
                         "unit again: edited by hand") from None
    if was == text:
        return
    if not (was == prior or stamp_matches(was)):
        raise _LeftAlone(
            f"edited by hand (or written by something else), so a refresh "
            f"does not overwrite it. To take the new render, run "
            f"`tigerharness remote-control install --team-dir {team_dir}` "
            f"from a terminal; that restarts the server, which ends every "
            f"phone session of the team")
    memory_max = memory() * _MEMORY_SHARE // 100
    why = _use_check(runner, name, memory_max)
    if why:
        raise _LeftAlone(
            f"{why}. A later `tigerharness init --refresh` writes them once "
            f"it uses less")
    _write_unit_at(dir_fd, name, text, was)
    result.changed = True
    if _run(runner, ["daemon-reload"], result):
        result.messages.append(
            f"wrote {name}: its server may use {_size(memory_max)} of memory, "
            f"no swap and {_TASKS_MAX} tasks; a reload put the limits on "
            f"the running server, without a restart")
        return
    # Not applied: the old file goes back, or a later reload, from
    # anywhere, would apply the limits unchecked, and the next refresh,
    # finding the file current, would not look again.
    try:
        _write_unit_at(dir_fd, name, was, text)
    except (OSError, _LeftAlone):
        result.messages.append(
            f"{name} has its limits in its file, and the old file could not "
            f"be put back; the next `systemctl --user daemon-reload` puts "
            f"them on the server")
        return
    result.changed = False
    raise _LeftAlone("the reload failed, so the old file was put back; a "
                     "later `tigerharness init --refresh` tries again")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tigerharness remote-control",
        description=(
            "Run an always-on Claude Code Remote Control server for a team "
            "as a systemd user unit, so the Operator can open sessions in "
            "the team root from the Claude app (ADR 0014)."
        ),
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, help_text in (
        ("install", "write, enable and start the team's unit (idempotent)"),
        ("show", "print the unit install would write, change nothing"),
        ("remove", "stop, disable and delete the team's unit"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--team-dir", default=".", type=Path,
                       help="the team root (default: current directory)")
        if name != "remove":
            p.add_argument("--claude", default=None, type=Path,
                           help="the claude binary (default: "
                                "~/.local/bin/claude, else PATH)")
        if name == "install":
            p.add_argument("--force", action="store_true",
                           help="repoint a same-named unit that serves "
                                "another folder")
    args = parser.parse_args(argv)
    team_dir = args.team_dir.resolve()

    if args.cmd == "show":
        claude_bin = args.claude or find_claude()
        if claude_bin is None:
            print("error: claude not found; pass --claude PATH",
                  file=sys.stderr)
            return 1
        claude_bin = claude_bin.absolute()
        target = default_unit_dir() / unit_name(team_dir)
        print(render_unit(
            team_dir=team_dir, claude_bin=claude_bin,
            path_env=_unit_path_env(target, team_dir, claude_bin),
        ), end="")
        print(f"# would be saved as {target}", file=sys.stderr)
        return 0

    if args.cmd == "install":
        result = install(team_dir, claude_bin=args.claude, force=args.force)
    else:
        result = remove(team_dir)
    stream = sys.stdout if result.ok else sys.stderr
    for line in result.messages:
        print(line, file=stream)
    if args.cmd == "install" and result.ok:
        print(
            "Open the Claude app -> Code, and pick this machine to start a "
            "session in the team folder. A brand-new folder needs one "
            f"`claude` run in {team_dir} first, to accept the trust prompt.",
        )
    return 0 if result.ok else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
