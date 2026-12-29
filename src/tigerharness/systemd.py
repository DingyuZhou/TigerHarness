"""What tigerharness's systemd *user* units share, whatever they start: the
folder they stand in, ``systemctl``, the ``PATH`` they carry, how a value is
written into a unit and read back, and the stamp of an unedited one.

The drive timer, the schedule and a vendor's own servers (its adapter's
phone sessions and workers) build on it. **Whose a unit is** is decided by
its ``WorkingDirectory=`` (:func:`read_working_directory`), never by its
name.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ._logging import ALSO_PRINTED

log = logging.getLogger("tigerharness.systemd")

_SYSTEMCTL_TIMEOUT_S = 60.0
#: The first line of a unit the generator writes, followed by the sha256 of
#: the rest of the file. A unit whose stamp matches is exactly as rendered.
#: (The drive timer's units carry the same stamp.)
STAMP_PREFIX = "# tigerharness-render: "

#: The most read of a unit file (ours are under 2 KiB).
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


def _is_venv_bin(entry: str) -> bool:
    return (
        "/.venv/" in entry + "/"
        or (Path(entry).parent / "pyvenv.cfg").exists()
        or entry == os.path.join(os.environ.get("VIRTUAL_ENV", "\0"), "bin")
    )


def service_path(current_path: str, program: Path) -> str:
    """The ``PATH`` to bake into the unit.

    The vendor's *program*'s own directory first, then the caller's ``PATH`` minus
    entries that would go stale or surprise a session: relative entries,
    ``/nix/store/...`` paths (garbage-collected on NixOS) and virtualenv
    ``bin`` directories (they would shadow the system ``python``).
    ``/usr/bin`` and ``/bin`` close the list so it is never empty.
    """
    entries = [str(program.parent)]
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


@dataclass
class Result:
    """What an install or a removal did, for the CLI to report."""
    ok: bool
    unit_path: Path | None = None
    changed: bool = False
    messages: list[str] = field(default_factory=list)

    def fail(self, message: str) -> "Result":
        self.ok = False
        self.messages.append(message)
        # Every Result is printed by the command that asked for it (or
        # joined into its reason, as drive_timer.stop_drive does).
        log.warning("units: %s", message, extra=ALSO_PRINTED)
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
