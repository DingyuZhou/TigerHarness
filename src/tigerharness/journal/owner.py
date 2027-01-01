"""Who holds a claimed journal task, and is that process still running?

ADR 0014 replaced the heartbeat with the process that made the claim.
A heartbeat only says when somebody last wrote ``updated_at``: a session
deep in a long step looked crashed, and a crashed one looked busy until
the timeout ran out. A process either exists or it does not.

**Which process.** ``journal claim`` runs as a grandchild of the agent
session driving the task (the agent's shell tool runs ``bash -c``, which
runs ``tigerharness``). The shell lives for one command; the agent lives
as long as the session. So the owner is, in this order:

1. the nearest ancestor that is an agent's session. Which processes are,
   each vendor's adapter says (the answer ``session``, ADR 0019), and the
   claim does not know its vendor before it has looked, so every adapter is
   asked about each process, the nearest first: of a session started from
   inside another one, the inner is the one claiming, whoever's it is;
2. else, with no agent at all (a person at a terminal), the session
   leader (``getsid(0)``): the terminal's shell, alive exactly as long as
   whoever claimed is there. A leader that is only a launcher (``uv``,
   ``sh``, ``make``, ``env``, ... in :data:`LAUNCHERS`) is skipped for
   the nearest ancestor below it that is not one; when every process up
   to the leader is a launcher, the leader it is.

**Which session.** One agent process can host several sessions, so the
owner also records the session's id, where the vendor gives one: the same
process with another id is another holder. A claim that only an id could
tell from another's, made without one, is refused (:func:`identify`
returns no owner); the adapter says when that is so (``trouble``).

An :class:`Owner` is ``pid`` + ``starttime`` + ``boot_id`` + ``pidns`` +
``uid`` (+ ``session_id``). A pid alone is not an identity, because the
kernel reuses pids: ``starttime`` (field 22 of ``/proc/<pid>/stat``,
clock ticks since boot) tells a reused pid from the one that claimed,
``boot_id`` tells this boot from an earlier one, since ``starttime``
restarts from zero at every boot, and ``pidns`` (the
``/proc/self/ns/pid`` link) says which pid namespace the pid belongs to.

**Liveness has three answers** (:class:`Liveness`). *Alive* and *dead*
are facts about the process. *Unknown* is everything this module cannot
check: no boot id, a reader in another pid namespace, a ``/proc`` entry
it may not read, or a missing entry for another user's process (a
``/proc`` mounted with ``hidepid`` hides those). An unknown owner is
never taken over automatically: the sweep lists the task as busy, and
the Operator decides with ``journal release``. Linux only: without a
readable ``/proc`` nobody can be identified, so ``journal claim``
refuses rather than record a claim no other session could check.
"""

from __future__ import annotations

import enum
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Iterator, Mapping

from tigerharness import vendors
from tigerharness._logging import ALSO_PRINTED

if TYPE_CHECKING:
    from tigerharness.vendors.answers import Adapter, Session

log = logging.getLogger("tigerharness.journal.owner")

#: The ``/proc`` every function reads unless given another root. Tests
#: point ``proc_root`` at a fake tree instead.
PROC_ROOT = Path("/proc")

#: Programs that only start another one and exit with it. Never an owner
#: when a longer-lived process stands above them in the same session.
LAUNCHERS: frozenset[str] = frozenset({
    "uv", "uvx", "sh", "dash", "make", "gmake", "env", "nice", "nohup",
    "timeout", "setsid", "sudo", "doas", "xargs", "npx", "pipx",
})

# Linux names a process after the file it executed, cut to 15 bytes, so
# the name is not always the program's. An npm install runs an agent as
# ``node <script>``; an installer that keeps each release in a file named
# after its version (``.../versions/2.1.300``) and links the program's name
# to it leaves a session started by that path named after the version. For
# those names only, the command line says which program it is.
_INTERPRETERS: frozenset[str] = frozenset({"node", "bun"})
_VERSION_NAME = re.compile(r"^\d+\.\d+\.\d+")

# Interpreter options whose value is the next argument (``--require X``):
# skipped with their value when looking for the script. An option written
# ``--opt=value`` is one argument and needs no entry.
_OPTIONS_WITH_VALUE: frozenset[str] = frozenset({
    # node
    "-r", "--require", "--import", "--loader", "--experimental-loader",
    "-C", "--conditions", "--input-type", "--title", "--env-file",
    "--inspect-port", "--disable-warning", "--redirect-warnings",
    "--watch-path", "--openssl-config", "--icu-data-dir", "--stack-trace-limit",
    # bun
    "--preload", "--cwd", "--config", "--tsconfig-override",
})
# Options after which there is no script: the code is on the command line.
_INLINE_CODE: frozenset[str] = frozenset({"-e", "--eval", "-p", "--print"})

# Process states that mean the process has exited (a zombie waiting to be
# reaped, or dead). Its /proc entry can outlive it briefly.
_EXITED_STATES: frozenset[str] = frozenset({"Z", "X", "x"})

# How far up the tree to look. Real trees are a handful deep; the bound
# only stops a malformed (or fake) tree from looping.
_MAX_DEPTH = 64


class OwnerError(ValueError):
    """An ``owner`` value in status.json that is not a valid owner."""


class Liveness(str, enum.Enum):
    """What :func:`is_alive` can say about an owner. Never test one for
    truth: every member is truthy."""

    ALIVE = "alive"
    DEAD = "dead"
    UNKNOWN = "unknown"


_REQUIRED_KEYS = frozenset({"pid", "starttime", "boot_id", "pidns", "uid"})
_OPTIONAL_KEYS = frozenset({"session_id"})


@dataclass(frozen=True)
class Owner:
    """The process (and session) holding a claim. Compared whole: the same
    pid with a different ``starttime``, ``boot_id`` or ``session_id`` is a
    different holder."""

    pid: int
    starttime: int
    boot_id: str
    #: The pid namespace the pid is counted in (``pid:[4026531836]``).
    pidns: str
    #: Who runs the process: a missing entry means "exited" only for our
    #: own processes, since ``hidepid`` hides other users'.
    uid: int
    #: The claiming session's id, where its vendor gives one.
    session_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "pid": self.pid, "starttime": self.starttime,
            "boot_id": self.boot_id, "pidns": self.pidns, "uid": self.uid,
        }
        if self.session_id is not None:
            d["session_id"] = self.session_id
        return d

    @classmethod
    def from_dict(cls, data: object) -> "Owner":
        """Build from status.json's ``owner`` object. Strict, like the
        rest of the schema: a hand-edited owner that cannot identify a
        process is an error, not a guess."""
        if not isinstance(data, dict):
            raise OwnerError(
                f"owner must be an object; got {type(data).__name__}")
        keys = set(data)
        if not _REQUIRED_KEYS <= keys or keys - _REQUIRED_KEYS - _OPTIONAL_KEYS:
            raise OwnerError(
                f"owner must have pid, starttime, boot_id, pidns and uid "
                f"(and optionally session_id); got {sorted(data)}")
        pid, starttime, uid = data["pid"], data["starttime"], data["uid"]
        # ``type(...) is int`` and not isinstance: JSON true is a bool,
        # and a bool is an int to isinstance.
        if type(pid) is not int or pid < 1:
            raise OwnerError(f"owner.pid must be an int >= 1; got {pid!r}")
        if type(starttime) is not int or starttime < 0:
            raise OwnerError(
                f"owner.starttime must be an int >= 0; got {starttime!r}")
        if type(uid) is not int or uid < 0:
            raise OwnerError(f"owner.uid must be an int >= 0; got {uid!r}")
        for key in ("boot_id", "pidns"):
            value = data[key]
            if not isinstance(value, str) or not value.strip():
                raise OwnerError(
                    f"owner.{key} must be a non-empty string; got {value!r}")
        session = data.get("session_id")
        if session is not None and (
                not isinstance(session, str) or not session.strip()):
            raise OwnerError(
                f"owner.session_id must be a non-empty string; got "
                f"{session!r}")
        return cls(pid=pid, starttime=starttime, boot_id=data["boot_id"],
                   pidns=data["pidns"], uid=uid, session_id=session)


@dataclass(frozen=True)
class ProcStat:
    """The fields of ``/proc/<pid>/stat`` this module uses."""

    pid: int
    comm: str
    state: str
    ppid: int
    starttime: int
    #: The process's session id (field 6; ``setsid`` sets it).
    sid: int = 0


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
        sid = int(rest[3])
    except (ValueError, IndexError):
        return None
    return ProcStat(pid=pid, comm=text[lpar + 1:rpar], state=state,
                    ppid=ppid, starttime=starttime, sid=sid)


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


def pid_namespace(proc_root: Path | None = None) -> str | None:
    """This process's pid namespace (``pid:[4026531836]``), or None when
    the link cannot be read."""
    try:
        link = os.readlink(_root(proc_root) / "self" / "ns" / "pid")
    except OSError:
        return None
    return link.strip() or None


def argv_of(pid: int, proc_root: Path | None = None) -> list[str]:
    """Process *pid*'s command line; [] when it cannot be read."""
    try:
        raw = (_root(proc_root) / str(pid) / "cmdline").read_bytes()
    except OSError:
        return []
    return [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]


def script_of(argv: list[str]) -> str | None:
    """The script an interpreter command line runs: the first argument
    that is neither an option nor an option's value. None when there is
    none (a REPL), or when the code is inline (``-e``/``-p``).

    An option's value can look like a script (``node --require
    /x/agent.js /srv/app.js`` runs ``app.js``), so the options in
    :data:`_OPTIONS_WITH_VALUE` take the next argument with them. Bun's
    ``run`` subcommand is skipped as well (``bun run <script>``).
    """
    args = argv[1:]
    if args and PurePosixPath(argv[0]).name == "bun" and args[0] == "run":
        args = args[1:]
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            return args[i + 1] if i + 1 < len(args) else None
        if arg in _INLINE_CODE:
            return None
        if arg in _OPTIONS_WITH_VALUE:
            i += 2
            continue
        if arg.startswith("-"):
            i += 1
            continue
        return arg
    return None


def program_path(stat: ProcStat,
                 proc_root: Path | None = None) -> PurePosixPath | None:
    """The program behind a process name that hides it: the script of an
    interpreter (``node``, ``bun``), the executable of a process named
    after a version number. None for any other name, which says it itself,
    and when the command line does not tell.

    Only then is the command line read: matching every ancestor's would let
    any program with an agent's name in an argument pass for a session.
    """
    if stat.comm in _INTERPRETERS:
        found = script_of(argv_of(stat.pid, proc_root) or [stat.comm])
    elif _VERSION_NAME.match(stat.comm):
        found = next(iter(argv_of(stat.pid, proc_root)), None)
    else:
        found = None
    return PurePosixPath(found) if found else None


def _adapters() -> Iterator[Adapter]:
    """The adapters that can tell their own sessions (the others run no
    team yet)."""
    for name in vendors.VENDORS:
        adapter = vendors.adapter(name)
        if adapter.session is not None:
            yield adapter


def _session_in(stat: ProcStat, env: Mapping[str, str],
                proc_root: Path | None) -> tuple[Adapter, Session] | None:
    """The agent session that *stat* is, and its vendor's adapter."""
    for adapter in _adapters():
        found = adapter.session.of(stat, env, proc_root)
        if found is not None:
            return adapter, found
    return None


def agent_name(stat: ProcStat, proc_root: Path | None = None) -> str | None:
    """The name of the vendor whose agent session the process is, by what
    it runs; None when it is no agent."""
    found = _session_in(stat, {}, proc_root)
    return found[0].name if found else None


def session_id(env: Mapping[str, str]) -> str | None:
    """The id of the agent session whose shell has the environment *env*,
    None when it names none."""
    return next(filter(None, (a.session.id(env) for a in _adapters())), None)


def shell_vendor(env: Mapping[str, str]) -> Adapter | None:
    """The adapter of the vendor that names :func:`session_id`: for a shell
    whose session's process cannot be seen (a sandbox with processes of its
    own), where :func:`claiming_vendor` finds none."""
    return next((a for a in _adapters() if a.session.id(env)), None)


def _ancestors(start: int, proc_root: Path | None) -> list[ProcStat]:
    """*start* and its ancestors, nearest first, up to the first one that
    cannot be read, a loop, or the depth bound."""
    chain: list[ProcStat] = []
    seen: set[int] = set()
    pid = start
    while pid > 0 and pid not in seen and len(seen) < _MAX_DEPTH:
        seen.add(pid)
        stat = read_stat(pid, proc_root)
        if stat is None:
            break
        chain.append(stat)
        pid = stat.ppid
    return chain


def _session_holder(
    chain: list[ProcStat], env: Mapping[str, str], proc_root: Path | None,
) -> tuple[ProcStat, Adapter, Session] | None:
    """The nearest agent session among *chain*, or None."""
    for stat in chain:
        found = _session_in(stat, env, proc_root)
        if found is not None:
            return stat, *found
    return None


def claiming_vendor(
    *, proc_root: Path | None = None, start_pid: int | None = None,
    env: Mapping[str, str] | None = None,
) -> Adapter | None:
    """The adapter of the vendor whose session makes a claim here, found as
    :func:`identify` finds its owner; None when no agent is above us."""
    root = _root(proc_root)
    found = _session_holder(
        _ancestors(os.getppid() if start_pid is None else start_pid, root),
        os.environ if env is None else env, root)
    return found[1] if found else None


def _session_leader(chain: list[ProcStat], sid: int) -> ProcStat:
    """The owner when no agent session is above us (see the module
    docstring): the session leader, or the nearest non-launcher below it
    when the leader is a launcher."""
    leader = next((i for i, s in enumerate(chain) if s.pid == sid), None)
    if leader is not None and chain[leader].comm not in LAUNCHERS:
        return chain[leader]
    below = chain if leader is None else chain[:leader]
    for stat in below:
        if stat.comm not in LAUNCHERS:
            return stat
    return chain[leader] if leader is not None else chain[0]


def identify(
    *,
    proc_root: Path | None = None,
    start_pid: int | None = None,
    env: Mapping[str, str] | None = None,
    sid: int | None = None,
    caller_says_why: bool = False,
) -> tuple[Owner | None, str]:
    """The owner a claim made by this process records, as ``(owner,
    "")``, or ``(None, why)`` when no owner can be established.

    Walks up from *start_pid* (default: this process's parent); see the
    module docstring for the order. *env* defaults to ``os.environ`` and
    *sid* to this process's session id; tests pass both. A caller that
    prints *why* itself passes *caller_says_why*, so that the console
    shows it once (:data:`tigerharness._logging.ALSO_PRINTED`).
    """
    said = ALSO_PRINTED if caller_says_why else None
    root = _root(proc_root)
    boot = boot_id(root)
    ns = pid_namespace(root)
    if boot is None or ns is None:
        why = f"cannot read the boot id or pid namespace under {root}"
        log.warning("owner: %s; no owner", why, extra=said)
        return None, why
    env = os.environ if env is None else env
    start = os.getppid() if start_pid is None else start_pid
    chain = _ancestors(start, root)
    if not chain:
        why = f"cannot read process {start} under {root}"
        log.warning("owner: %s; no owner", why, extra=said)
        return None, why
    found = _session_holder(chain, env, root)
    if found is not None:
        holder, _, session = found
        if session.trouble:
            log.warning("owner: %s; no owner", session.trouble, extra=said)
            return None, session.trouble
        log.info("owner: session pid %d (%s)", holder.pid, holder.comm)
    else:
        holder = _session_leader(chain, os.getsid(0) if sid is None else sid)
        log.info("owner: no agent session above pid %d; the owner is pid "
                 "%d (%s)", start, holder.pid, holder.comm)
    try:
        uid = (root / str(holder.pid)).stat().st_uid
    except OSError as exc:
        why = f"cannot stat process {holder.pid} under {root}: {exc}"
        log.warning("owner: %s; no owner", why, extra=said)
        return None, why
    return Owner(pid=holder.pid, starttime=holder.starttime, boot_id=boot,
                 pidns=ns, uid=uid,
                 # A session of a vendor that gives no id keeps the one its
                 # shells were started with, another vendor's around it.
                 session_id=(found[2].id if found else None)
                 or session_id(env)), ""


def current_owner(
    *,
    proc_root: Path | None = None,
    start_pid: int | None = None,
    env: Mapping[str, str] | None = None,
    sid: int | None = None,
) -> Owner | None:
    """:func:`identify` without the reason."""
    return identify(proc_root=proc_root, start_pid=start_pid, env=env,
                    sid=sid)[0]


def is_alive(owner: Owner, proc_root: Path | None = None) -> Liveness:
    """Whether the process that claimed still runs.

    - :attr:`Liveness.DEAD`: an earlier boot, or the pid is gone (one of
      our own processes), reused (another ``starttime``), or exited (a
      zombie);
    - :attr:`Liveness.ALIVE`: same boot, same pid namespace, the pid
      exists, it started when the owner did, and it has not exited;
    - :attr:`Liveness.UNKNOWN`: anything that cannot be checked: no boot
      id or pid namespace here, a reader in another pid namespace, an
      entry that cannot be read (``hidepid=1``, permissions), or a
      missing entry for another user's process (``hidepid=2`` hides it).
    """
    root = _root(proc_root)
    boot = boot_id(root)
    if boot is None:
        return Liveness.UNKNOWN
    if boot != owner.boot_id:
        return Liveness.DEAD
    if pid_namespace(root) != owner.pidns:
        return Liveness.UNKNOWN
    try:
        text = (root / str(owner.pid) / "stat").read_text(
            encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return (Liveness.DEAD if owner.uid == os.getuid()
                else Liveness.UNKNOWN)
    except OSError:
        return Liveness.UNKNOWN
    stat = parse_stat(text)
    if stat is None:
        return Liveness.UNKNOWN
    if stat.starttime != owner.starttime or stat.state in _EXITED_STATES:
        return Liveness.DEAD
    return Liveness.ALIVE


def runs_in_unit(owner: Owner, unit: str, proc_root: Path | None = None) -> bool:
    """Whether the process that claimed runs inside the systemd unit
    *unit*, by its control group: a folder named after the unit, which
    systemd puts every process of the unit in. False when that cannot be
    read, or the process is gone."""
    root = _root(proc_root)
    try:
        text = (root / str(owner.pid) / "cgroup").read_text(
            encoding="utf-8", errors="replace")
    except OSError:
        return False
    # Read first, then check the pid is still the process that claimed.
    return (is_alive(owner, root) is Liveness.ALIVE
            and any(unit in line.split("/") for line in text.splitlines()))


def describe(owner: Owner, proc_root: Path | None = None) -> str:
    """``pid 123 (claude), session <id>`` for messages; the name is read
    now, so it is left out once the process is gone."""
    stat = read_stat(owner.pid, proc_root)
    text = f"pid {owner.pid}"
    if stat is not None and stat.starttime == owner.starttime:
        text += f" ({stat.comm})"
    if owner.session_id:
        text += f", session {owner.session_id}"
    return text
