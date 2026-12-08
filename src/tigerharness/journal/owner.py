"""Who holds a claimed journal task, and is that process still running?

ADR 0014 replaced the heartbeat with the process that made the claim.
A heartbeat only says when somebody last wrote ``updated_at``: a session
deep in a long step looked crashed, and a crashed one looked busy until
the timeout ran out. A process either exists or it does not.

``journal claim`` runs as a grandchild of the agent session driving the
task (Claude Code's Bash tool runs ``bash -c``, which runs
``tigerharness``). The shell lives for one command; the agent lives as
long as the session. So the owner is the nearest ancestor that is an
agent (:func:`agent_name`). With none -- a person at a terminal, some
other tool -- it is the parent process: the shell or program that ran
the claim, which is alive exactly as long as whoever claimed is there.

An :class:`Owner` is ``pid`` + ``starttime`` + ``boot_id``. A pid alone
is not an identity, because the kernel reuses pids: ``starttime`` (field
22 of ``/proc/<pid>/stat``, clock ticks since boot) tells a reused pid
from the one that claimed, and ``boot_id`` tells this boot from an
earlier one, since ``starttime`` restarts from zero at every boot.

Linux only. Without a readable ``/proc``, :func:`current_owner` returns
None: the claim records no owner, and other sessions see the task as
crashed (resumable), as they see a task claimed before ADR 0014. Two
more cases read as dead when the session is alive, so a second drive
could pick the task up: a claim made inside a separate pid namespace
(a sandbox that mounts its own ``/proc``), and an owner in another
user's processes on a ``/proc`` mounted with ``hidepid``.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

log = logging.getLogger("tigerharness.journal.owner")

#: The ``/proc`` every function reads unless given another root. Tests
#: point ``proc_root`` at a fake tree instead.
PROC_ROOT = Path("/proc")

#: Process names that mark an agent session.
AGENT_NAMES: frozenset[str] = frozenset({"claude", "codex"})

# Linux names a process after the file it executed, cut to 15 bytes, so
# the name is not always the agent's. An npm install runs the agent as
# ``node <script>``; Claude Code's native installer keeps each release at
# ``~/.local/share/claude/versions/<version>`` and links ``claude`` to it,
# so a session started by the version path, not the link, is named after
# the version (``2.1.300``). For those names only, the command line says
# which program it is.
_INTERPRETERS: frozenset[str] = frozenset({"node", "bun"})
_VERSION_NAME = re.compile(r"^\d+\.\d+\.\d+")

# Process states that mean the process has exited (a zombie waiting to be
# reaped, or dead). Its /proc entry can outlive it briefly.
_EXITED_STATES: frozenset[str] = frozenset({"Z", "X", "x"})

# How far up the tree to look. Real trees are a handful deep; the bound
# only stops a malformed (or fake) tree from looping.
_MAX_DEPTH = 64


class OwnerError(ValueError):
    """An ``owner`` value in status.json that is not a valid owner."""


@dataclass(frozen=True)
class Owner:
    """The process holding a claim. Compared whole: the same pid with a
    different ``starttime`` or ``boot_id`` is a different process."""

    pid: int
    starttime: int
    boot_id: str

    def to_dict(self) -> dict[str, Any]:
        return {"pid": self.pid, "starttime": self.starttime,
                "boot_id": self.boot_id}

    @classmethod
    def from_dict(cls, data: object) -> "Owner":
        """Build from status.json's ``owner`` object. Strict, like the
        rest of the schema: a hand-edited owner that cannot identify a
        process is an error, not a guess."""
        if not isinstance(data, dict):
            raise OwnerError(
                f"owner must be an object; got {type(data).__name__}")
        if set(data) != {"pid", "starttime", "boot_id"}:
            raise OwnerError(
                f"owner must have exactly pid, starttime and boot_id; got "
                f"{sorted(data)}")
        pid, starttime, boot = data["pid"], data["starttime"], data["boot_id"]
        # ``type(...) is int`` and not isinstance: JSON true is a bool,
        # and a bool is an int to isinstance.
        if type(pid) is not int or pid < 1:
            raise OwnerError(f"owner.pid must be an int >= 1; got {pid!r}")
        if type(starttime) is not int or starttime < 0:
            raise OwnerError(
                f"owner.starttime must be an int >= 0; got {starttime!r}")
        if not isinstance(boot, str) or not boot.strip():
            raise OwnerError(
                f"owner.boot_id must be a non-empty string; got {boot!r}")
        return cls(pid=pid, starttime=starttime, boot_id=boot)


@dataclass(frozen=True)
class ProcStat:
    """The fields of ``/proc/<pid>/stat`` this module uses."""

    pid: int
    comm: str
    state: str
    ppid: int
    starttime: int


def parse_stat(text: str) -> ProcStat | None:
    """Parse one ``/proc/<pid>/stat`` line, or None if it is malformed.

    The second field is the process name in parentheses, and the name may
    itself hold spaces and parentheses (``(a) b)``), so the name runs from
    the first ``(`` to the *last* ``)``; the rest splits on whitespace.
    """
    lpar = text.find("(")
    rpar = text.rfind(")")
    if lpar < 0 or rpar < lpar:
        return None
    rest = text[rpar + 1:].split()
    try:
        pid = int(text[:lpar])
        # rest[0] is field 3 (state), so field N is rest[N - 3].
        state, ppid, starttime = rest[0], int(rest[1]), int(rest[19])
    except (ValueError, IndexError):
        return None
    return ProcStat(pid=pid, comm=text[lpar + 1:rpar], state=state,
                    ppid=ppid, starttime=starttime)


def _root(proc_root: Path | None) -> Path:
    # Read at call time, so a test that repoints PROC_ROOT reaches every
    # default.
    return PROC_ROOT if proc_root is None else proc_root


def read_stat(pid: int, proc_root: Path | None = None) -> ProcStat | None:
    """``/proc/<pid>/stat`` parsed, or None when the process does not
    exist or its entry cannot be read or parsed."""
    try:
        text = (_root(proc_root) / str(pid) / "stat").read_text(
            encoding="utf-8", errors="replace")
    except OSError:
        return None
    return parse_stat(text)


def boot_id(proc_root: Path | None = None) -> str | None:
    """This boot's id, or None when it cannot be read."""
    try:
        text = (_root(proc_root) / "sys" / "kernel" / "random"
                / "boot_id").read_text(encoding="utf-8")
    except OSError:
        return None
    return text.strip() or None


def _argv(pid: int, proc_root: Path | None) -> list[str]:
    try:
        raw = (_root(proc_root) / str(pid) / "cmdline").read_bytes()
    except OSError:
        return []
    return [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]


def _agent_in_path(arg: str) -> str | None:
    """The agent a program path names, if it names one: its file name
    (``claude``, ``codex``, ``codex.js``), npm's ``claude-code`` package
    folder, or the native installer's ``claude/versions/<version>``."""
    path = PurePosixPath(arg)
    if path.stem in AGENT_NAMES:
        return path.stem
    if "claude-code" in path.parts:
        return "claude"
    if path.parent.name == "versions" and path.parent.parent.name == "claude":
        return "claude"
    return None


def agent_name(stat: ProcStat, proc_root: Path | None = None) -> str | None:
    """``"claude"`` or ``"codex"`` when the process is an agent session,
    else None.

    The process name decides, except for the names that hide the agent:
    an interpreter (``node``, ``bun``), whose script is the program, and
    a version number, whose executable path is. Only then is the command
    line read: matching every ancestor's command line would let any
    program with ``claude`` in an argument pass for a session.
    """
    if stat.comm in AGENT_NAMES:
        return stat.comm
    if stat.comm in _INTERPRETERS:
        # The script is the first argument that is not an option.
        script = next((a for a in _argv(stat.pid, proc_root)[1:]
                       if not a.startswith("-")), None)
        return _agent_in_path(script) if script else None
    if _VERSION_NAME.match(stat.comm):
        argv = _argv(stat.pid, proc_root)
        return _agent_in_path(argv[0]) if argv else None
    return None


def current_owner(
    *, proc_root: Path | None = None, start_pid: int | None = None,
) -> Owner | None:
    """The owner a claim made by this process records.

    Walks up from ``start_pid`` (default: this process's parent) to the
    nearest agent session; with none, the start process itself. None when
    ``/proc`` (or the boot id) cannot be read.
    """
    boot = boot_id(proc_root)
    if boot is None:
        log.warning("owner: no boot id under %s; the claim records no "
                    "owner", _root(proc_root))
        return None
    pid = os.getppid() if start_pid is None else start_pid
    first: ProcStat | None = None
    seen: set[int] = set()
    while pid > 0 and pid not in seen and len(seen) < _MAX_DEPTH:
        seen.add(pid)
        stat = read_stat(pid, proc_root)
        if stat is None:
            break
        first = first or stat
        name = agent_name(stat, proc_root)
        if name:
            log.info("owner: %s session pid %d", name, stat.pid)
            return Owner(pid=stat.pid, starttime=stat.starttime, boot_id=boot)
        pid = stat.ppid
    if first is None:
        log.warning("owner: cannot read process %d; the claim records no "
                    "owner", os.getppid() if start_pid is None else start_pid)
        return None
    log.info("owner: no agent session above pid %d; the owner is that "
             "process (%s)", first.pid, first.comm)
    return Owner(pid=first.pid, starttime=first.starttime, boot_id=boot)


def is_alive(owner: Owner, proc_root: Path | None = None) -> bool:
    """True while the process that claimed is still running: same boot,
    the pid exists, it started when the owner did, and it has not exited.

    False whenever that cannot be shown, ``/proc`` unreadable included:
    a claim nobody can vouch for is resumable, as a legacy claim with no
    owner is.
    """
    if boot_id(proc_root) != owner.boot_id:
        return False
    stat = read_stat(owner.pid, proc_root)
    return (stat is not None and stat.starttime == owner.starttime
            and stat.state not in _EXITED_STATES)


def describe(owner: Owner, proc_root: Path | None = None) -> str:
    """``pid 123 (claude)`` for messages; the name is read now, so it is
    left out once the process is gone."""
    stat = read_stat(owner.pid, proc_root)
    if stat is not None and stat.starttime == owner.starttime:
        return f"pid {owner.pid} ({stat.comm})"
    return f"pid {owner.pid}"
