"""Which worker session ran this command, and is it refused for good? (The
team's ``knowledge/workers-plan.md``, 3.2, 3.4 and 3.5 item 4.)

**The session.** A worker's sessions are the direct children of its
server, the main process of the team's worker unit
(:func:`tigerharness.worker.unit_name`; Kogure measured, T1 round 3). ``worker wait`` (and, from the plan's T4b
on, ``take``, ``done`` and ``end``) finds its own session by walking up its
own parents to the first one whose parent is that main process, which
systemd names (``MainPID``), and whose working folder is the team's
``.worker`` (two teams in folders of one name share a unit name). It never
takes the session from the
environment: ``CLAUDE_PID`` is a variable, and any command may set it to
name another session, or the server. The command must run inside the
unit, and so must the session, by their control groups (as
``units.unit_inside`` reads them): a drive, or a chat the Operator opened,
is no worker session, whatever it sets. Pid, start time and boot id come
from ``/proc``, never from a file a session can write.

**Refused for good.** :func:`refused` is the one answer the wait, ``take``
(T4b) and the check (T5) share. Today it has one reason: the session's
first wait failed the ``--tools`` seat belt (:mod:`tigerharness.worker_wait`),
recorded by :func:`record`. T4b adds the other (a session open while a
loadable file in ``.worker`` was changed). The record is the team's own,
in the check's state folder (:func:`tigerharness.worker.state_dir`,
outside every write zone), one file per session named by its boot id, pid
and start time; never a lease, which a session writes. The folder is read
as every folder a session can write is: opened one name at a time without
following a link, a file read only when it is a regular file with one name
under a size cap. A record that is there but is no good record (a link, a
FIFO, a second name, too big, not a record) counts as refused, with its own
reason: fail closed, since the belt cannot tell otherwise. Records that
cannot be looked at now (a folder on the way that is a link or cannot be
opened, ``EMFILE``, ``EIO``) are :class:`Unknown`: nothing is handed out,
and nobody is told a tool was offered. The home folder is the passwd
entry's, never ``$HOME``, which any command sets.
"""
from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import logging
import os
import pwd
import stat
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from . import remote_control as rc
from . import worker
from .journal import owner as _owner

log = logging.getLogger("tigerharness.worker_session")

#: The folder of session records in the worker's state folder.
SESSIONS = "sessions"
#: The most bytes of one record.
RECORD_MAX = 4096
#: The seat belt's verdicts, as recorded.
PASSED = "passed"
REFUSED = "refused"
#: :func:`refused`'s reasons, in fixed words.
SEAT_BELT = "a tool nobody reviewed was offered to it (the --tools seat belt)"
UNREAD = "its record in the worker's state folder cannot be read"
#: The longest ``MainPID`` systemd's answer may hold.
PID_DIGITS = 10


class NotAWorker(Exception):
    """This command was not started by a session of the team's worker
    server; the message says why, in fixed words."""


@dataclass(frozen=True)
class Session:
    """A worker session: its ``claude`` process, by pid and start time
    (clock ticks since boot, ``/proc/<pid>/stat``), in this boot."""

    pid: int
    starttime: int
    boot_id: str

    @property
    def key(self) -> str:
        """The session's record name: boot id, pid and start time."""
        return f"{self.boot_id}.{self.pid}.{self.starttime}"


def _is_uuid(text: str) -> bool:
    groups = text.split("-")
    return ([len(g) for g in groups] == [8, 4, 4, 4, 12]
            and all(c in "0123456789abcdef" for c in "".join(groups)))


def main_pid(unit: str, runner: rc.Runner | None = None) -> int:
    """The unit's main process, as systemd says it; 0 when it has none
    or the answer is not a number. Raises :class:`Unknown` when systemd
    gives no answer in time."""
    try:
        proc = (runner or rc._systemctl)(
            ["show", "-p", "MainPID", "--value", unit])
    except subprocess.SubprocessError as exc:
        log.warning("worker session: systemctl gave no answer: %s",
                    type(exc).__name__)
        raise Unknown("systemd gave no answer in time") from None
    except (OSError, ValueError) as exc:
        log.warning("worker session: systemctl could not run: %s",
                    type(exc).__name__)
        return 0
    text = (proc.stdout or "").strip() if proc.returncode == 0 else ""
    if not (text.isascii() and text.isdigit() and len(text) <= PID_DIGITS):
        return 0
    return int(text)


def _in_unit(root: Path, pid: int, unit: str) -> bool:
    """Whether process *pid* runs inside the unit *unit*, by its control
    group (``owner.runs_in_unit``'s reading)."""
    try:
        text = (root / str(pid) / "cgroup").read_text(encoding="utf-8",
                                                      errors="replace")
    except OSError:
        return False
    return any(unit in line.split("/") for line in text.splitlines())


def find(team_dir: Path, *, proc_root: Path | None = None,
         start_pid: int | None = None,
         runner: rc.Runner | None = None) -> Session:
    """The worker session of the team at *team_dir* that started this
    process (*start_pid*: this process, unless given), found as the module
    docstring says. Raises :class:`NotAWorker` when there is none."""
    team_dir = Path(team_dir).resolve()
    unit = worker.unit_name(team_dir)
    root = _owner._root(proc_root)
    start = os.getpid() if start_pid is None else start_pid
    if not _in_unit(root, start, unit):
        raise NotAWorker(f"this command does not run inside the team's "
                         f"worker server ({unit})")
    server = main_pid(unit, runner)
    if server <= 1:
        raise NotAWorker(f"the team's worker server ({unit}) has no main "
                         f"process")
    try:
        serves = os.readlink(root / str(server) / "cwd")
    except OSError:
        serves = ""
    if serves != str(worker.worker_dir(team_dir)):
        # Two teams in folders of one name share a unit name: the server
        # serves one of them, never the folder a command names.
        raise NotAWorker(f"the team's worker server ({unit}) does not serve "
                         f"this team's {worker.FOLDER} folder")
    for stat in _owner._ancestors(start, root):
        if stat.pid == server:
            break
        if stat.ppid != server:
            continue
        if (_owner.agent_name(stat, root) != "claude"
                or stat.state in _owner._EXITED_STATES
                or not _in_unit(root, stat.pid, unit)):
            break
        boot = _owner.boot_id(root) or ""
        if not _is_uuid(boot):
            raise NotAWorker("this boot's id cannot be read")
        return Session(pid=stat.pid, starttime=stat.starttime, boot_id=boot)
    raise NotAWorker(f"no session of the team's worker server ({unit}) "
                     f"started this command")


def alive(session: Session, proc_root: Path | None = None) -> bool:
    """Whether *session*'s process still runs: the same pid, started at
    the same time, not exited."""
    stat = _owner.read_stat(session.pid, proc_root)
    return (stat is not None and stat.starttime == session.starttime
            and stat.state not in _owner._EXITED_STATES)


# ---------------------------------------------------------------- records


class Unknown(Exception):
    """The records cannot be looked at now (a folder on the way is a link,
    not a folder, or cannot be opened or read: ``EACCES``, ``EMFILE``,
    ``EIO``), or systemd gives no answer in time: whether a session is
    refused, or a worker at all, is not known. A caller hands out nothing
    this time and asks again later; it never takes this for "not
    refused", nor for "refused for good" or "not a worker"."""


def passwd_home() -> Path:
    """This user's home folder, from the passwd entry: ``$HOME`` is a
    variable any command sets (``HOME=/tmp/x tigerharness worker wait``),
    and would lead to a folder with no record (Sakuragi, attack 1). The
    suite points it at a temporary folder (``tests/conftest.py``)."""
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


#: Errors of opening a record that say what is at its name (a planted
#: link, a socket, a file nobody may read): a record, but no good one.
_PLANTED = (errno.ELOOP, errno.EACCES, errno.EPERM, errno.ENXIO,
            errno.EOPNOTSUPP, errno.ENODEV, errno.ETXTBSY)


def _read_record(folder: int, name: str) -> bytes | None:
    """The bytes of the record *name* in *folder*: None when there is
    none; raises :class:`worker._Refused` when what is there is no good
    record (a link, not a regular file, a second name, too big), and
    :class:`Unknown` for an error that says nothing of it (``EMFILE``,
    ``EIO``, or a folder that opens but cannot be searched: the name is
    looked up before it is opened, so an ``EACCES`` of the folder is told
    from one of the file; Sakuragi, attack 2)."""
    try:
        os.stat(name, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Unknown(os.strerror(exc.errno or 0)) from None
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                     | os.O_NOCTTY | os.O_CLOEXEC, dir_fd=folder)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno in _PLANTED:
            raise worker._Refused("is not a record that can be read") from None
        raise Unknown(os.strerror(exc.errno or 0)) from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise worker._Refused("is not a regular file with one name")
        data = b""
        while len(data) <= RECORD_MAX:
            chunk = os.read(fd, RECORD_MAX + 1 - len(data))
            if not chunk:
                break
            data += chunk
    except OSError as exc:
        raise Unknown(os.strerror(exc.errno or 0)) from None
    finally:
        os.close(fd)
    if len(data) > RECORD_MAX:
        raise worker._Refused("is too big")
    return data


def belt(team_dir: Path, session: Session, *, home: Path | None = None
         ) -> str | None:
    """The seat belt's verdict on *session* as recorded: :data:`PASSED`,
    :data:`REFUSED`, None when there is no record, or ``""`` when there is
    one that is no good record (a link, not a regular file, a second
    name, too big, not a record). Raises :class:`Unknown` when the records
    cannot be looked at now."""
    home = home or passwd_home()
    try:
        with worker._state(team_dir, home, make=False) as state:
            folder = worker._open_dir(state, SESSIONS)
            try:
                data = _read_record(folder, session.key)
            except worker._Refused as exc:
                log.warning("worker session: a record %s", exc)
                return ""
            finally:
                os.close(folder)
    except FileNotFoundError:
        return None
    except (OSError, worker._Refused) as exc:
        log.warning("worker session: the records cannot be looked at (%s)",
                    worker._said(exc))
        raise Unknown(worker._said(exc)) from None
    if data is None:
        return None
    try:
        verdict = json.loads(data.decode("utf-8")).get("belt")
    except (ValueError, AttributeError, RecursionError):
        verdict = None
    if verdict not in (PASSED, REFUSED):
        log.warning("worker session: a record is not one")
        return ""
    return verdict


def refused(team_dir: Path, session: Session, *, home: Path | None = None
            ) -> str:
    """Why *session* is refused for good, in fixed words, or "" when it
    is not: the one answer the wait, ``take`` and the check share (module
    docstring). Nothing a lease says changes it, nor ``$HOME``. Raises
    :class:`Unknown` when that cannot be told now."""
    verdict = belt(team_dir, session, home=home)
    if verdict == REFUSED:
        return SEAT_BELT
    if verdict == "":
        return UNREAD
    return ""


def record(team_dir: Path, session: Session, verdict: str, *,
           home: Path | None = None, now: float | None = None) -> bool:
    """Record the seat belt's *verdict* on *session*, with when (epoch
    seconds; the check compares it with the main chat's review). True when
    it was written. Both are written whole (:func:`worker._write_at`: a
    temp file, then a rename, so the record never has two names), under a
    lock on the folder: a pass only where no record is yet, so it never
    replaces a refusal another wait of the session wrote meanwhile; a
    refusal replaces whatever is there, and is written even when the lock
    is not got within :data:`LOCK_WAIT_S`. A refusal that cannot be
    written takes away a pass recorded before, so that no later wait
    trusts it; it is logged either way."""
    assert verdict in (PASSED, REFUSED)
    home = home or passwd_home()
    body = json.dumps({"belt": verdict,
                       "at": time.time() if now is None else now})
    try:
        with worker._state(team_dir, home, make=True) as state:
            folder = worker._open_dir(state, SESSIONS, make=True)
            try:
                locked = _lock(folder)
                if verdict == PASSED:
                    if not locked:
                        raise OSError(errno.EWOULDBLOCK, "the folder is "
                                      "locked by another wait")
                    if _there(folder, session.key):
                        log.info("worker session: a record of this session "
                                 "is there already; the pass is not written")
                        return False
                elif not locked:
                    log.warning("worker session: the folder stayed locked; "
                                "the refusal is written anyway")
                worker._write_at(folder, session.key, body.encode("utf-8"))
            finally:
                os.close(folder)  # which also lets the lock go
        return True
    except (OSError, worker._Refused) as exc:
        log.error("worker session: the seat belt's %s could not be recorded "
                  "(%s)", verdict, worker._said(exc))
    if verdict == REFUSED:
        with contextlib.suppress(OSError, worker._Refused):
            with worker._state(team_dir, home, make=False) as state:
                folder = worker._open_dir(state, SESSIONS)
                try:
                    os.unlink(session.key, dir_fd=folder)
                finally:
                    os.close(folder)
    return False


#: How long a record waits for another wait's lock on the folder, and
#: between tries (seconds): a write holds it for a moment.
LOCK_WAIT_S = 5.0
LOCK_NAP_S = 0.05


def _lock(folder: int) -> bool:
    """Take the lock on *folder* (``flock`` on its descriptor; closing it
    lets it go): True when got within :data:`LOCK_WAIT_S`, False when not,
    or when the folder takes no lock (``ENOLCK``): a refusal is then
    written anyway, a pass is not. A wait stopped while it holds the lock
    cannot hang the others."""
    deadline = time.monotonic() + LOCK_WAIT_S
    while True:
        try:
            fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(LOCK_NAP_S)
        except OSError as exc:
            log.warning("worker session: the folder cannot be locked (%s)",
                        os.strerror(exc.errno or 0))
            return False


def _there(folder: int, name: str) -> bool:
    """Whether anything has the name *name* in *folder* (a link counts);
    raises OSError when that cannot be told."""
    try:
        os.stat(name, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True
