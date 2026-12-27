"""Which worker session ran this command, and is it refused for good? (The
team's ``knowledge/workers-plan.md``, 3.2, 3.4 and 3.5 item 4.)

**The session.** A worker's sessions are the direct children of its
server, the main process of the team's worker unit
(:func:`tigerharness.worker.unit_name`; Kogure measured, T1 round 3). ``worker wait`` (and, from the plan's T4b
on, ``take``, ``done`` and ``end``) finds its own session by walking up its
own parents to the first one whose parent is that main process, which
systemd names (``MainPID``), and whose working folder is the team's
worker folder (two teams in folders of one name share a unit name). It never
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

from tigerharness import systemd as sd
from tigerharness.journal import owner as _owner

from . import worker
from .tool_check import _plain

log = logging.getLogger("tigerharness.vendors.claude.worker_session")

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
#: The most tools a message about a refused worker names.
TOOLS_SAID = 6
#: The most a record keeps (each at most 64 letters: below RECORD_MAX).
TOOLS_KEPT = 50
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


def main_pid(unit: str, runner: sd.Runner | None = None) -> int:
    """The unit's main process, as systemd says it; 0 when it has none (a
    unit that does not exist too), or this computer has no ``systemctl``.
    Raises :class:`Unknown` when systemd gives no answer in time, could not
    be asked, or answers no number: a server may run then."""
    try:
        proc = (runner or sd._systemctl)(
            ["show", "-p", "MainPID", "--value", unit])
    except subprocess.SubprocessError as exc:
        log.warning("worker session: systemctl gave no answer: %s",
                    type(exc).__name__)
        raise Unknown("systemd gave no answer in time") from None
    except (OSError, ValueError) as exc:
        log.warning("worker session: systemctl could not run: %s",
                    type(exc).__name__)
        if isinstance(exc, FileNotFoundError):
            return 0
        raise Unknown("systemd could not be asked") from None
    if proc.returncode != 0:
        log.warning("worker session: systemctl show failed (exit %d)",
                    proc.returncode)
        raise Unknown("systemd could not be asked")
    text = (proc.stdout or "").strip()
    if not text:
        return 0
    if not (text.isascii() and text.isdigit() and len(text) <= PID_DIGITS):
        log.warning("worker session: systemctl show answered no number")
        raise Unknown("systemd's answer names no process")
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


def serves_team(team_dir: Path, server: int, root: Path) -> bool:
    """Whether the main process *server* serves one of the team's own worker
    folders, the old one too: a server not restarted since ``worker install``
    moved it goes on there, and its chats can hold a task. Two teams in
    folders of one name share a unit name, and it serves one of them, never
    the folder a command names."""
    try:
        serves = os.readlink(root / str(server) / "cwd")
    except OSError:
        return False
    return serves in (str(worker.new_dir(team_dir)),
                      str(team_dir / worker.FOLDER))


def find(team_dir: Path, *, proc_root: Path | None = None,
         start_pid: int | None = None,
         runner: sd.Runner | None = None) -> Session:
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
    if not serves_team(team_dir, server, root):
        raise NotAWorker(f"the team's worker server ({unit}) does not serve "
                         f"this team's worker folder")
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
    ``EIO``), or systemd gives no answer: whether a session is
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


def _recorded(team_dir: Path, session: Session, home: Path | None
              ) -> dict | None:
    """The record of *session*, None when there is none, or ``{}`` when it
    is no good record. Raises :class:`Unknown` as :func:`belt` does."""
    home = home or passwd_home()
    try:
        with worker._state(team_dir, home, make=False) as state:
            folder = worker._open_dir(state, SESSIONS)
            try:
                data = _read_record(folder, session.key)
            except worker._Refused as exc:
                log.warning("worker session: a record %s", exc)
                return {}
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
        body = json.loads(data.decode("utf-8"))
        verdict = body.get("belt")
    except (ValueError, AttributeError, RecursionError):
        verdict = None
    if verdict not in (PASSED, REFUSED):
        log.warning("worker session: a record is not one")
        return {}
    return body


def belt(team_dir: Path, session: Session, *, home: Path | None = None
         ) -> str | None:
    """The seat belt's verdict on *session* as recorded: :data:`PASSED`,
    :data:`REFUSED`, None when there is no record, or ``""`` when there is
    one that is no good record (a link, not a regular file, a second
    name, too big, not a record). Raises :class:`Unknown` when the records
    cannot be looked at now."""
    body = _recorded(team_dir, session, home)
    return None if body is None else body.get("belt", "")


def said_tools(names: object) -> str:
    """*names*, tools the seat belt refused, for a message: those of the
    shape of Claude Code's own names (the session wrote them), at most
    :data:`TOOLS_SAID`, and how many more there are."""
    names = names if isinstance(names, list) else []
    plain = [n for n in dict.fromkeys(names)
             if isinstance(n, str) and _plain(n)][:TOOLS_SAID]
    more = len(names) - len(plain)
    if more and plain:
        plain.append(f"{more} more")
    return ", ".join(plain) or (f"{more} from outside Claude Code" if more
                                else "")


def refused_tools(team_dir: Path, session: Session, *,
                  home: Path | None = None) -> str:
    """The tools the seat belt refused *session* for (:func:`said_tools`),
    "" when its record names none or cannot be read now."""
    try:
        body = _recorded(team_dir, session, home)
    except Unknown:
        return ""
    return said_tools((body or {}).get("tools"))


def stopped_words(team_dir: Path, why: str, tools: str = "") -> str:
    """The one line a worker refused for good (*why*, of :func:`refused`)
    shows the Operator from then on: what stopped it, what they do. A
    window's is the ``worker`` skill's own."""
    what = (f"this chat was offered a tool no worker may use"
            f"{f' ({tools})' if tools else ''}" if why == SEAT_BELT else
            "the check of this chat's tools cannot be read")
    return (f"Stopped: {what}. Close this chat and tell "
            f"{worker.main_chat(team_dir)}.")


def refused(team_dir: Path, session: Session, *, home: Path | None = None
            ) -> str:
    """Why *session* is refused for good, in fixed words, or "" when it
    is not: the one answer the wait, ``take`` and the check share (module
    docstring): the seat belt refused it (:data:`SEAT_BELT`), it was open
    during a window (:data:`WINDOW`), or a record of either is no good
    record (:data:`UNREAD`). Nothing a lease says changes it, nor
    ``$HOME``. Raises :class:`Unknown` when that cannot be told now."""
    verdict = belt(team_dir, session, home=home)
    if verdict == REFUSED:
        return SEAT_BELT
    if verdict == "":
        return UNREAD
    windows = _windows(team_dir, home or passwd_home())
    if windows is None:
        return UNREAD
    boot, kept = windows
    if boot == session.boot_id and any(
            end is None or session.starttime <= end for _, end in kept):
        return WINDOW
    return ""


# ---------------------------------------------------------------- windows


#: The record of the windows in which a loadable file in the worker
#: folder was changed or added (plan 3.2), kept by the check (T5) through
#: :func:`note_window`: ``{"boot_id": <this boot>, "windows": [{"from":
#: <ticks>, "to": <ticks or null while it lasts>}, ...]}``, in clock ticks
#: since boot, as a process's start time is (``/proc/<pid>/stat``): no
#: wall clock that can be set moves it. A session is open during a window
#: when it started at or before the window's end (it is alive now, so it
#: was alive through the rest), or the window has not ended. Windows of
#: another boot hold no live session.
WINDOWS = "windows.json"
#: The most windows kept: the oldest go first, and a later window ends
#: later, so dropping one refuses nobody less.
WINDOWS_MAX = 32
WINDOW = ("it was open while a file in the worker folder that Claude Code "
          "loads was changed or added (it may have loaded it)")


def _windows(team_dir: Path, home: Path
             ) -> tuple[str, list[tuple[int, int | None]]] | None:
    """The window record as ``(boot id, [(from, to or None), ...])``:
    ``("", [])`` when there is none, None when there is one that is no
    good record (a link, a FIFO, a second name, too big, not a record).
    Raises :class:`Unknown` when it cannot be looked at now."""
    try:
        with worker._state(team_dir, home, make=False) as state:
            try:
                data = _read_record(state, WINDOWS)
            except worker._Refused as exc:
                log.warning("worker session: the window record %s", exc)
                return None
    except FileNotFoundError:
        return "", []
    except (OSError, worker._Refused) as exc:
        raise Unknown(worker._said(exc)) from None
    if data is None:
        return "", []
    try:
        body = json.loads(data.decode("utf-8"))
        boot, listed = body["boot_id"], body["windows"]
        kept = [(_ticks(w["from"]), None if w["to"] is None else _ticks(w["to"]))
                for w in listed]
        if not (isinstance(boot, str) and isinstance(listed, list)):
            raise TypeError
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        log.warning("worker session: the window record is not one")
        return None
    return boot, kept


def _ticks(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise TypeError
    return value


def uptime_ticks(proc_root: Path | None = None) -> int | None:
    """Clock ticks since boot now (``/proc/uptime``), or None."""
    try:
        text = (_owner._root(proc_root) / "uptime").read_text(
            encoding="ascii", errors="replace")
        return int(float(text.split()[0]) * os.sysconf("SC_CLK_TCK"))
    except (OSError, ValueError, IndexError):
        return None


def note_window(team_dir: Path, *, dirty: bool, since: int | None = None,
                home: Path | None = None, now: int | None = None,
                proc_root: Path | None = None) -> bool:
    """The check's look at the worker folder (T5): *dirty* when a loadable
    name differs or is extra. Opens a window, from *since* (the last clean
    look, in ticks; default now) when none is open and it is dirty; ends
    the open one now when it is clean. Written whole, under the folder's
    lock (:func:`_lock`; not written without it). A record that is no
    good record is left as it is: every session stays refused until a
    person takes it away. True when the record is as the look says."""
    home = home or passwd_home()
    now = uptime_ticks(proc_root) if now is None else now
    boot = _owner.boot_id(_owner._root(proc_root)) or ""
    if now is None or not _is_uuid(boot):
        log.error("worker session: no clock or boot id; no window noted")
        return False
    try:
        with worker._state(team_dir, home, make=True) as state:
            # Closing the folder at the end lets the lock go.
            if not _lock(state):
                raise OSError(errno.EWOULDBLOCK, "locked")
            windows = _windows(team_dir, home)
            if windows is None:
                return False
            old, kept = windows
            kept = kept if old == boot else []
            is_open = bool(kept) and kept[-1][1] is None
            if dirty and not is_open:
                kept.append((now if since is None else min(since, now), None))
            elif not dirty and is_open:
                kept[-1] = (kept[-1][0], now)
            else:
                return True
            body = {"boot_id": boot, "windows": [
                {"from": a, "to": b} for a, b in kept[-WINDOWS_MAX:]]}
            worker._write_at(state, WINDOWS, json.dumps(body).encode("utf-8"))
        return True
    except (OSError, worker._Refused, Unknown) as exc:
        log.error("worker session: the window could not be noted (%s)",
                  worker._said(exc) if not isinstance(exc, Unknown) else exc)
        return False


def held_back(team_dir: Path, *, home: Path | None = None) -> str:
    """Why no task may be handed out to any session of the team's worker
    now, in fixed words, or "": the binary ``prepare`` looked at is no
    longer the one its ``claude`` leads to
    (:func:`tigerharness.worker.binary_problem`), or a loadable name in
    the worker folder differs from ``prepare``'s copy or is extra
    (:func:`tigerharness.worker.folder_problem`, by content, not only the
    check's windows). ``take`` and the wait both ask it: a refusal that
    holds for every task makes the wait hand out nothing too."""
    home = home or passwd_home()
    return (worker.binary_problem(team_dir, home)
            or worker.folder_problem(team_dir, home))


def record(team_dir: Path, session: Session, verdict: str, *,
           home: Path | None = None, now: float | None = None,
           tools: list[str] | None = None) -> bool:
    """Record the seat belt's *verdict* on *session*, with when (epoch
    seconds) and *tools*, the names it refused (those of a plain shape are
    kept, and how many others there were). True when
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
    record_: dict[str, object] = {
        "belt": verdict, "at": time.time() if now is None else now}
    if tools:
        # Names of another shape are kept as "", so that they still count.
        record_["tools"] = [n if _plain(n) else "" for n in tools][:TOOLS_KEPT]
    body = json.dumps(record_)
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
