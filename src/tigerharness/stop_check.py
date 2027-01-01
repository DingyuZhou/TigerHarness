"""Stop check: tell a working session that its journal task should stop.

It should for one of two reasons.

``tigerharness journal stop <task-id>`` writes ``stop_asked`` into the
task's ``status.json``. A session working the task has no reason to read
that file again until it is done, so Claude Code runs this after every
tool call (a ``PostToolUse`` command hook). When the task this session
claimed was asked to stop, it adds a message to the tool's result: finish
the step in hand, log where things stand, release the task. It says so
after each call until the session lets go of the task, so a helper
session (a subagent, which shares its caller's session id) hears it, and
so does its caller when the helper returns.

The Claude plan is nearly used up, and drives pause until it has room
again: the drive timer's checks leave ``journal/.usage-pause.json``
(:mod:`tigerharness.usage_guard`). A session that runs by itself, a drive
or a worker (either marker, :data:`MARKERS`), and no session a person
opened, then hears the same. So it does outside the team's work hours,
which the same file marks (``hours``; :mod:`tigerharness.work_hours`), and
once the team's daily share of the plan is used for today (``share``).
In a team whose own vendor is another and where a teammate works on Claude,
Claude's pause is in :data:`OWN_PAUSE_FILE`, and the other file says whose it
is: a session here stops for Claude's alone (:func:`usage_pause`).

In a worker (the worker marker set), the helper that works a task (agent
type :data:`TASK_AGENT`) hears a driver's message, not a helper's: it
holds the task as a drive's session does, and releases it itself. The
worker's waiting session (no ``agent_id``) works no task: it hears to
hand the task back with ``tigerharness worker done``, which releases it
without a send-back under any of these requests. A marker only makes
this check say more, never less.

A worker also hears the same request once the task it holds was taken
more than :data:`TASK_HOURS` hours ago, by its session's lease
(``journal/.workers/<session id>.json``, which ``worker take`` writes; the
team's ``knowledge/workers-plan.md``, 3.5). A lease is a file the session
can write, so it only decides when this request comes (one set later only
delays it): the hard stop never reads it. It is read as nothing else here
is: a regular file, not a link, never waited on, at most
:data:`LEASE_MAX` bytes, its session id of a session id's shape, and its
task the one the session holds; a lease that is anything else asks
nothing.

**New words in the brief.** ``tigerharness journal tell`` adds a part to
the end of the task's ``task.md`` and, while a claim on the task stands,
leaves ``journal/.brief-news-<task id>.json``, which names that claim's
``session_ref``. The session that holds the task by that claim hears once,
in fixed words (:data:`NEW_PART`), to read it; any other claim reads the
whole brief anyway. A helper hears nothing and leaves the file for its
caller, and so does a worker's waiting session for the helper that works
the task. The file is locked while it is told and goes only once the
words are printed (:func:`main`): calls that end together tell it once,
and a hook that is killed tells it again at the next call. A session that
should stop hears that alone. The file is read as a lease is, and one that
is anything else is nothing new.

**The team.** ``--team-dir <absolute path>``, given in a worker's
settings (``tigerharness.worker.worker_settings``), names the team root:
there ``CLAUDE_PROJECT_DIR`` is the worker's own folder, which holds no
journal. Without it, the team is ``CLAUDE_PROJECT_DIR``, else the current
folder, as before, marker or not; never a variable when it is given.

Any session can write in the journal, so each file this reads may have
been planted: a FIFO, which would hold every tool call up; a link to
``/dev/zero``, which would fill memory; JSON nested too deep to parse; a
task folder named with a sentence for the session to obey. So a file is
read only when it is a regular file, not a link, of at most
:data:`STATUS_MAX` bytes (:func:`_read`); one that is not, or will not
parse, is skipped; a folder whose name is no task id is skipped too, and
the message says the pause in fixed words, not in the file's. Many files,
each within the bound, would still take longer to read than the hook's
time: past :data:`FOLDERS_MAX` folders, or :data:`SCAN_MAX` bytes read
before a stop for the session's task is found, and when
``journal/active`` cannot be listed (a ``chmod``), the check says it
could not read the journal (:data:`UNREAD`), so that a stop hidden that
way is an alarm, not silence. So it does, when it did not find the
session's task, for a skipped ``status.json`` that the journal still
reads (:class:`_Held`: a lease, a link to a regular file, one too big).

The task is found by the session id its claim recorded
(``owner.session_id``), so it reaches the drive timer's drives and a
session a person opened alike. No hook of ours runs in a Codex session
yet, nor in another tool's (Codex has hooks; ``init`` writes it none):
there ``journal step-done`` and ``journal claim`` say the same.

``tigerharness init`` copies this file into
``<team>/.claude/hooks/stop-check.py`` and registers the hook in
``.claude/settings.json``. It runs with the system ``python3`` on every
tool call, so it is **standard library only** and imports little. It
never fails a tool call: whatever goes wrong, it says nothing and exits 0.
"""
from __future__ import annotations

import errno
import fcntl
import json
import os
import stat
import sys
import time
from datetime import datetime
from pathlib import Path

PROJECT_ENV = "CLAUDE_PROJECT_DIR"
EVENT = "PostToolUse"
#: Set in a session that runs by itself: a drive's, a worker's
#: (``tigerharness.markers.MARKERS``, copied: this hook imports nothing of
#: tigerharness; a test holds the two equal).
DRIVE_ENV = "TIGERHARNESS_DRIVE_UNIT"
WORKER_ENV = "TIGERHARNESS_WORKER_UNIT"
MARKERS = (DRIVE_ENV, WORKER_ENV)
#: The agent type a worker gives the helper that works one task
#: (``tigerharness.worker.WORKER_TASK``'s name).
TASK_AGENT = "worker-task"
TEAM_FLAG = "--team-dir"
#: ``usage_guard.PAUSE_FILE``.
PAUSE_FILE = ".usage-pause.json"
#: This vendor's pause file in a team on another one
#: (``usage_guard.file_of``).
OWN_PAUSE_FILE = ".usage-pause-claude.json"
#: Why drives pause (:func:`usage_pause`).
PLAN = "plan"
OFF_HOURS = "off hours"
SHARE = "share"
#: The worker's leases in the journal (``worker_wait.LEASES``), the most
#: bytes of one read, and how long a worker works a task before it is
#: asked to stop (plan 3.5).
LEASES = ".workers"
LEASE_MAX = 4096
TASK_HOURS = 4
#: The start of the name of the file that says a task's brief has a part its
#: session was not told of (``tigerharness.journal.tell`` writes it; the
#: task's id and ``.json`` follow), and the most bytes of one read.
NEWS = ".brief-news-"
NEWS_MAX = 4096
#: What that session reads: fixed words, never the part's own, since what a
#: hook says is taken as an order.
NEW_PART = ("Journal task {task}: its brief has a new part at its end, added "
            "while you work on it. Read the end of "
            "`journal/active/{task}/task.md` now, and note in the task's "
            "progress.md that you did.")


#: The largest ``status.json`` or pause file read, in bytes: a bigger one
#: is no task's. ``tigerharness.journal.final_check.STATUS_MAX``, copied:
#: this hook imports nothing of tigerharness.
STATUS_MAX = 1024 * 1024
#: What a task id is made of, and its longest (``journal new``'s ids;
#: ``final_check.is_task_id`` checks their shape too, which narrows
#: nothing here: the slug between the date and the hex is free words).
_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")
ID_MAX = 80
#: The most entries of ``journal/active`` looked at, and the most bytes
#: of their ``status.json`` files read in all: a team has a few dozen
#: tasks there, of about 2 KiB each. A session can plant many files, each
#: within :data:`STATUS_MAX` (hard links cost no disk): 600 of 1 MiB took
#: 12 s to read, past the hook's 10 s, so a later task's stop went
#: untold (attack 1 of the planted-files task).
FOLDERS_MAX = 1000
SCAN_MAX = 4 * 1024 * 1024
#: What the session reads when the journal cannot be listed, holds more
#: than that, or has a task file the check does not read (:class:`_Held`)
#: and the session's task was not found. Fixed words: nothing of the files.
UNREAD = (
    f"The stop check could not read this team's journal: `journal/active` "
    f"cannot be listed, or a task's `status.json` is one it does not read "
    f"(another program holds it, it is a link, or it is over "
    f"{STATUS_MAX // (1024 * 1024)} MiB), or it holds far more than a "
    f"team's tasks need (more than {FOLDERS_MAX} entries, or more than "
    f"{SCAN_MAX // (1024 * 1024)} MiB of `status.json` files to read); a "
    f"session may have planted files there. So it cannot tell whether a "
    f"journal task you work on was asked to stop: if you work on one, look "
    f"with `tigerharness journal status <task-id>`. Tell the Operator once "
    f"(a helper session: tell the session that started you).")


class _Unreadable(Exception):
    """The journal cannot be listed, a task file in it is one the check
    does not read (:class:`_Held`) and the session's task was not found,
    or it holds more than the check reads in time."""


class _Held(Exception):
    """A file the journal's own reader still reads (it follows a link to a
    regular file, waits for a lease and has no bound), which this check
    does not: another process holds a lease on it (``fcntl
    F_SETLEASE``), it is a link to a regular file, or it is over
    :data:`STATUS_MAX`. Skipped in silence, a ``status.json`` like that
    would hide its stop while ``journal status`` still shows it (the
    final review, and attack 4, of the planted-files task)."""


def _read(path: Path) -> bytes | None:
    """The bytes of *path*, a regular file of at most :data:`STATUS_MAX`
    bytes; None when there is none the journal would read either (absent,
    a FIFO, a device, a folder, a link to none of those); :class:`_Held`
    raised for one it would (a lease, a link, too big). A link is not
    followed (the journal writes both files in place), nor waited on: it
    is opened without waiting (``O_NONBLOCK``), so that a FIFO cannot hold
    the tool call up, not read at all when its size says it is too big
    (a sparse file costs no disk), and read only up to the bound."""
    flags = (os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_NOCTTY
             | os.O_CLOEXEC)
    try:
        fd = os.open(path, flags)
    except BlockingIOError:  # a lease
        raise _Held from None
    except (OSError, ValueError) as exc:
        if (getattr(exc, "errno", None) == errno.ELOOP
                and _leads_to_a_file(path)):
            raise _Held from None
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None
        if info.st_size > STATUS_MAX:
            raise _Held
        chunks: list[bytes] = []
        size = 0
        while size <= STATUS_MAX:
            chunk = os.read(fd, STATUS_MAX + 1 - size)
            if not chunk:
                return b"".join(chunks)
            chunks.append(chunk)
            size += len(chunk)
        raise _Held
    except OSError:
        return None
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _leads_to_a_file(path: Path) -> bool:
    """Whether the link at *path* leads to a regular file, which the
    journal would read (``stat`` opens nothing, so a FIFO cannot wait)."""
    try:
        return stat.S_ISREG(os.stat(path).st_mode)
    except (OSError, ValueError):
        return False


def _is_task_id(name: str) -> bool:
    """Whether a task folder's *name* can be a task id: the message puts
    it before the session, so a folder named with a sentence is no task."""
    return 0 < len(name) <= ID_MAX and set(name) <= _ID_CHARS


def held_task(journal: Path, session: str, asked: bool,
              holds: list[tuple[str, object]] | None = None) -> str | None:
    """The id of the task that *session* holds, or None; with *asked*,
    only of one the Operator asked to stop. *holds* gets the id and the
    ``session_ref`` of each task it holds that was looked at. Raises
    :class:`_Unreadable`
    when ``journal/active`` cannot be listed for any reason but its
    absence (a ``chmod``: the journal still finds each task by its path,
    so a stop would hide there; a file in its place), or holds more than
    :data:`FOLDERS_MAX` entries, or more than :data:`SCAN_MAX` bytes of
    files before that task is found, or when that task is not found and a
    file was skipped that the journal reads (:class:`_Held`). Each file is
    parsed: a byte test for the key would miss it spelled with an escape
    (``"stop\\u005fasked"``), which ``journal status`` reads."""
    active = journal / "active"
    names: list[str] = []
    try:
        with os.scandir(active) as entries:
            for entry in entries:
                names.append(entry.name)
                if len(names) > FOLDERS_MAX:
                    raise _Unreadable
    except FileNotFoundError:  # no journal
        return None
    except OSError:  # one that cannot be listed: a stop may hide in it
        raise _Unreadable from None
    left = SCAN_MAX
    held = False
    for name in sorted(names):
        if not _is_task_id(name):
            continue
        try:
            data = _read(active / name / "status.json")
        except _Held:
            held = True
            continue
        if data is None:
            continue
        left -= len(data)
        if left < 0:
            raise _Unreadable
        try:
            task = json.loads(data.decode("utf-8"))
            if task["owner"]["session_id"] != session:
                continue
            if holds is not None:
                holds.append((name, task.get("session_ref")))
            if task.get("stop_asked") or not asked:
                return name
        except (ValueError, KeyError, TypeError, AttributeError,
                RecursionError):
            continue  # half-known or not a task: not ours to judge
    if held:
        raise _Unreadable
    return None


def usage_pause(journal: Path) -> str:
    """:data:`PLAN`, :data:`OFF_HOURS` or :data:`SHARE` when drives on this
    vendor pause now: its own file says so, else the team's
    (:func:`_pause_in`); else ""."""
    return (_pause_in(journal / OWN_PAUSE_FILE)
            or _pause_in(journal / PAUSE_FILE))


def _pause_in(path: Path) -> str:
    """Which of :func:`usage_pause`'s it is when the file at *path* says that
    drives pause, until a time to come, and why, and names no other vendor
    (a team with one names none); else "". Only that: its
    sentence is not passed on, since any session can write the file. One held, a link or too big is no pause,
    as for the drive timer's own reader (``usage_guard._read_small``)."""
    try:
        data = _read(path)
    except _Held:
        return ""
    if data is None:
        return ""
    try:
        pause = json.loads(data.decode("utf-8"))
        if ("vendor" in pause and OWN_PAUSE_FILE
                != f".usage-pause-{pause['vendor']}.json"):
            return ""
        if not (pause["paused"] and time.time() < pause["until"]
                and str(pause["why"])):
            return ""
        return (OFF_HOURS if pause.get("hours") else
                SHARE if pause.get("share") else PLAN)
    except (ValueError, KeyError, TypeError, AttributeError,
            RecursionError):
        return ""


def _is_session_id(text: object) -> bool:
    """Whether *text* has a session id's shape (a UUID), as a lease's
    name: nothing else is put in a path."""
    if not isinstance(text, str):
        return False
    groups = text.split("-")
    return ([len(g) for g in groups] == [8, 4, 4, 4, 12]
            and all(c in "0123456789abcdef" for c in "".join(groups)))


def taken_long_ago(journal: Path, session: str, task: str,
                   now: float) -> bool:
    """Whether *session*'s lease says it took *task* more than
    :data:`TASK_HOURS` hours before *now* (the module docstring says how
    it is read). Never raises, never waits."""
    if not _is_session_id(session):
        return False
    flags = (os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_NOCTTY
             | os.O_CLOEXEC)
    try:
        fd = os.open(journal / LEASES / f"{session}.json", flags)
    except (OSError, ValueError):
        return False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return False
        data = os.read(fd, LEASE_MAX + 1)  # a sparse file: no more read
        if len(data) > LEASE_MAX:
            return False
        lease = json.loads(data.decode("utf-8"))
        if lease.get("task") != task:
            return False
        taken = datetime.fromisoformat(lease["taken_at"]).timestamp()
        return now - taken > TASK_HOURS * 3600
    except Exception:  # anything else is no lease
        return False
    finally:
        os.close(fd)


def news(journal: Path, task: str, ref: object) -> int | None:
    """The open file that says *task*'s brief has a part which the claim
    *ref* was not told of, or None: there is none, it is another claim's,
    it is no such file (the module docstring says how it is read), or
    another call is telling it right now. It is locked until it is closed:
    whoever says the words takes the file away first. Never raises, never
    waits."""
    flags = (os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_NOCTTY
             | os.O_CLOEXEC)
    try:
        fd = os.open(journal / f"{NEWS}{task}.json", flags)
    except (OSError, ValueError):
        return None
    try:
        if stat.S_ISREG(os.fstat(fd).st_mode):
            data = os.read(fd, NEWS_MAX + 1)  # a sparse file: no more read
            if (len(data) <= NEWS_MAX and isinstance(ref, str)
                    and json.loads(data.decode("utf-8"))["session_ref"] == ref
                    and _mine_to_tell(fd)):
                return fd
    except Exception:  # anything else is nothing new
        pass
    os.close(fd)
    return None


def _mine_to_tell(fd: int) -> bool:
    """Lock the file *fd*: False while another call holds it, or once one
    told it and took it away. Where the file system has no locks, True: told
    twice is better than never."""
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    except OSError:
        pass
    return os.fstat(fd).st_nlink > 0


def by_itself(env) -> bool:
    """Whether *env* marks a session that runs by itself: any value but
    the empty one (``tigerharness.markers.by_itself``)."""
    return any(env.get(name) for name in MARKERS)


def message(task: str, helper: bool, usage: bool = False,
            hours: bool = False, waiting: bool = False,
            off_hours: bool = False, share: bool = False) -> str:
    """What the session reads. With *usage*, the Claude plan is nearly used
    up; with *hours*, a worker has worked the task for more than
    :data:`TASK_HOURS` hours; with *off_hours*, the team's work hours are
    over; with *share*, its daily share of the plan is used for today; with
    none, the Operator asked. *waiting*:
    a worker's waiting session, which works no task itself (its helper
    does) and hands it back with ``worker done`` (Sakuragi, T4b attack
    1: it heard a driver's words)."""
    asked = (f"Journal task {task} should stop for now: the Claude plan is "
             f"nearly used up, and drives pause until it has room again. "
             if usage else
             f"Journal task {task} should stop for now: it is outside this "
             f"team's work hours, and its unattended work waits until they "
             f"begin again. "
             if off_hours else
             f"Journal task {task} should stop for now: the Claude plan is "
             f"used as far as this team's daily share allows today, and its "
             f"unattended work waits until the share allows more. "
             if share else
             f"Journal task {task} should stop for now: this worker took it "
             f"more than {TASK_HOURS} hours ago, and a later drive or worker "
             f"goes on with it from where it is left. "
             if hours else
             f"The Operator asked to stop journal task {task} "
             f"(`tigerharness journal status {task}` shows `stop_asked`). ")
    if waiting:
        return asked + (
            "Do no part of it in this session. Once its helper has returned, "
            f"run `tigerharness worker done {task}` (the worker skill, step "
            "5): it hands the task back.")
    if helper:
        return asked + (
            "You are helping the session that works on it: finish the step "
            "you are on, start no other, and end by reporting what you have "
            "and what is left.")
    then = (", and end. A later drive or worker goes on with it once the "
            "plan has room again; the Operator hears of the pause without "
            "you."
            if usage else
            ", and end. A later drive or worker goes on with it once the "
            "work hours begin; there is no need to tell the Operator."
            if off_hours else
            ", and end. A later drive or worker goes on with it once the "
            "share allows more; there is no need to tell the Operator."
            if share else
            ", and end."
            if hours else
            ", which parks the task as paused, and end. If nobody is "
            "watching, first say where it stopped, not who asked, in one "
            "line to the team's log channel: `tigerharness notify text "
            f"'<where it stopped>' --kind paused --task {task} --log`. No "
            "DM: whoever stopped it knows.")
    return asked + (
        "Finish the step you are on and start no other. Leave the work easy "
        "to pick up: commit what is whole, and append to the task's "
        "progress.md what is done, what is half done and what comes next. "
        f"Then run `tigerharness journal release {task} --driver <you> "
        f"--next-action \"<where to pick up>\"`{then}")


def answer(event: dict, team: Path, env=None,
           told: list[tuple[Path, int]] | None = None) -> dict | None:
    """The hook's answer to *event*, or None when it has nothing to say:
    the Operator's stop; else, in a drive or a worker (*env*, default this
    process's environment), the pause for the plan or the work hours; else, when either look
    could not read the journal (:class:`_Unreadable`), the alarm. (One
    that cannot read it does not keep the next from being tried: a planted
    file would otherwise hide a drive's pause behind the alarm, attack
    5.) With none of these requests, and for the session that works the
    task alone, the new part of its brief (:func:`news`), beside the alarm
    if there is one. *told* gets each file that says so, and its open
    descriptor: the caller takes the file away once the answer is out, and
    closes it. Without *told*, none is looked for."""
    env = os.environ if env is None else env
    journal, session, usage = team / "journal", event["session_id"], ""
    task, unread = None, False
    holds: list[tuple[str, object]] = []
    try:
        task = held_task(journal, session, asked=True, holds=holds)
    except _Unreadable:
        unread = True
    if task is None and by_itself(env):
        usage = usage_pause(journal)
        if usage:
            try:
                task = held_task(journal, session, asked=False)
            except _Unreadable:
                unread = True
    hours = False
    if task is None and env.get(WORKER_ENV):
        try:
            held = held_task(journal, session, asked=False)
        except _Unreadable:
            held, unread = None, True
        if held is not None and taken_long_ago(journal, session, held,
                                               time.time()):
            task, hours = held, True
    helper = bool(event.get("agent_id")) and not (
        env.get(WORKER_ENV) and event.get("agent_type") == TASK_AGENT)
    waiting = bool(env.get(WORKER_ENV)) and not event.get("agent_id")
    if task is not None:
        said = message(task, helper, usage == PLAN, hours, waiting,
                       usage == OFF_HOURS, usage == SHARE)
    else:
        says = [UNREAD] if unread else []
        if told is not None and not helper and not waiting:
            for name, ref in holds:
                fd = news(journal, name, ref)
                if fd is not None:
                    told.append((journal / f"{NEWS}{name}.json", fd))
                    says.append(NEW_PART.format(task=name))
        if not says:
            return None
        said = "\n\n".join(says)
    return {"hookSpecificOutput": {"hookEventName": EVENT,
                                   "additionalContext": said}}


def team_root(argv: list[str], env) -> Path:
    """The team root: the absolute path after :data:`TEAM_FLAG` in *argv*,
    else ``CLAUDE_PROJECT_DIR``, else the current folder (as before the
    flag). A flag with no absolute path after it counts as not given."""
    if TEAM_FLAG in argv:
        at = argv.index(TEAM_FLAG) + 1
        if at < len(argv) and os.path.isabs(argv[at]):
            return Path(argv[at])
    return Path(env.get(PROJECT_ENV) or os.getcwd())


def main(argv: list[str] | None = None) -> int:
    told: list[tuple[Path, int]] = []
    try:
        argv = sys.argv[1:] if argv is None else argv
        event = json.load(sys.stdin)
        said = answer(event, team_root(argv, os.environ), told=told)
        if said is not None:
            print(json.dumps(said), flush=True)
            for path, _ in told:  # after the words: twice, never not at all
                os.unlink(path)
    except Exception:  # a hook that breaks must not break the session
        pass
    for _, fd in told:
        os.close(fd)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
