"""The drive feed: what a team's drives are doing, in its Slack log channel.

The harness posts it, never the model, so it costs no tokens and goes on
when a session hangs. One thread per drive:

- **the drive starts:** a message with the task's title, persona and id;
- **every ten minutes while it runs:** a reply with the newest entry of the
  task's ``progress.md``, or that nothing new was logged;
- **the drive ends:** a reply with how it ended, how long it ran and the
  session's closing summary.

And one line in the channel when the board goes empty, when work pauses
because the Claude plan is nearly used up, and when it goes on, or when how
far the plan is used cannot be read, and then can
(:mod:`tigerharness.usage_guard`). An idle, empty board posts nothing.
Last comes the board message, one message that shows the whole board and is
posted anew when it changes (:mod:`tigerharness.board_message`).

One thing here is not the feed's: a task that has run out of tries is told
to the Operator in a DM, whether or not the team has a log channel
(:func:`_tell_out_of_tries`). And one more line in the channel (a DM for a
team with none) the first time drives turn a new tool off
(:func:`tools_turned_off`, :func:`_tell_tools_off`).

**Who posts.** ``drive-timer run``, a drive's ``ExecStart``, posts the
start and the updates (:class:`Feed`), from a thread of its own beside the
one that waits for the session. ``drive-timer report``, the
``ExecStopPost`` of every check and every drive, posts the rest
(:func:`unit_ended`): systemd runs it however the drive ended,
a kill included. The two meet in ``journal/.drive-feed/<task-id>.json``,
which holds the Slack thread and, once the session has ended, its summary.

**On or off.** The feed is on for a team whose ``configs/.env`` sets
``SLACK_NOTIFY_CHANNEL`` (and the bot token). With no log channel nothing
is posted anywhere: updates every ten minutes do not belong in the
Operator's DM, which gets what needs them, each failure, and what else a
drive chooses to say (the ``slack-notify`` skill). Only the usage guard's
lines go there instead.

**It never fails or slows a drive.** No function the drive timer calls
here raises into it, and only threads of the feed's own talk to Slack, so
the drive timer waits for Slack no longer than it chooses to: not at all
while the session runs, :data:`JOIN_S` once it has ended (its slot is
already free), and :data:`ENDED_S` in the report. (After a check of a
team that works with helpers, the report then runs the lead's check,
``helpers.lead``, within a time limit of its own.) A post that Slack
refuses or does not answer is logged and gone; only a drive's first
message is tried again, with the next update, and a line about the board,
from the usage guard or about a task out of tries, at the next check.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Mapping

from . import shims, usage_guard, vendors
from .vendors.answers import STOPPED

if TYPE_CHECKING:
    from .journal.models import Status
    from .journal.paths import JournalPaths
    from .slack_bridge.notify import SlackNotifier
    from .vendors.answers import Adapter

log = logging.getLogger("tigerharness.drive_feed")

#: The folder under the journal root that holds the feed's state.
STATE_DIR = ".drive-feed"
#: In it, whether the board had work when the feed last looked. It starts
#: with a dot, which no task id may, so it is never a drive's record.
BOARD_FILE = ".board.json"
#: And which tasks the Operator was told are out of tries: by id, how many
#: each had had.
TRIES_FILE = ".out-of-tries.json"
#: And the tools drives have turned off, since nobody had reviewed them
#: (the adapter's answer ``look``), by name, with when a drive last did;
#: ``drive-timer run`` writes it.
TOOLS_OFF_FILE = ".tools-off.json"
#: And which of them the team was told of, by name, with when; only the
#: check's report writes it.
TOOLS_TOLD_FILE = ".tools-told.json"
#: The most bytes read from either, and names kept in either: the
#: newest, by time; a time later than now by more than :data:`AHEAD_S` is
#: no time (a drive can write the file).
TOOLS_FILE_MAX = 64 * 1024
TOOLS_KEPT = 100
AHEAD_S = 300.0
#: ``drive-timer status`` lists the tools turned off this recently, the
#: newest :data:`TOOLS_SHOWN` by name.
TOOLS_SHOWN_S = 7 * 24 * 3600.0
TOOLS_SHOWN = 10
#: The most new tools said in one line.
TOOLS_TOLD_AT_ONCE = 10
#: Seconds between a running drive's updates.
EVERY_S = 600.0
#: A post's socket timeout. It does not bound the post: that timeout is for
#: each of slack.com's addresses, tried in turn (nine of them: 90 s).
POST_TIMEOUT_S = 10.0
#: So these do. How long the end of a drive waits for a post its thread has
#: already started, and how long the report waits for all its posts: until
#: it returns the unit has not ended (a new check cannot start, the drive
#: counts as running), and after 90 s systemd calls that a failure.
JOIN_S = 5.0
ENDED_S = 10.0
#: When this module was loaded: in the drive timer's report, as the report
#: began (``drive_timer.report`` loads it first). The lead's check counts
#: its time from here.
_LOADED = time.monotonic()
#: Set by systemd for every command of one run of a unit: what ties a
#: drive's record to the report that follows it.
INVOCATION_ENV = "INVOCATION_ID"
#: The longest title, progress entry, summary and line about a pause
#: posted, in characters.
TITLE_MAX = 150
ENTRY_MAX = 300
SUMMARY_MAX = 600
PAUSE_MAX = 600


# ---------------------------------------------------------------- text


def _trim(text: str, limit: int) -> str:
    """*text* cut at a word to at most *limit* characters, for a phone."""
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[:limit - 1].rsplit(None, 1)[0] + "…"


#: Markdown's ``**bold**``, but not a power (``2**10``), keyword arguments
#: (``f(**kw)``) or a glob (``src/**/*.py``).
_BOLD = re.compile(r"(?<![\w*/(])\*\*(\S(?:.*?\S)?)\*\*(?![\w*/(])")


def _safe(text: str, limit: int) -> str:
    """:func:`_trim`, with Markdown's bold made Slack's, and the three
    characters Slack reads as markup escaped, so no text can become a link
    or a mention."""
    return (_trim(_BOLD.sub(r"*\1*", text), limit).replace("&", "&amp;")
            .replace("<", "&lt;").replace(">", "&gt;"))


def _took(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes < 1:
        return "less than a minute"
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60:02d} min"


def newest_entry(text: str) -> str:
    """The newest entry of a ``progress.md``: its last line that says
    something, with the lines above it that the same bullet or paragraph
    starts on (a continued line is indented)."""
    lines = text.splitlines()
    while lines and not any(c.isalnum() for c in lines[-1]):
        lines.pop()
    entry: list[str] = []
    while lines:
        line = lines.pop()
        entry.insert(0, line.strip())
        if not line[:1].isspace() or line.lstrip().startswith(("- ", "* ")):
            break
    return re.sub(r"^(#+|[-*]) +", "", " ".join(entry).strip())


# ---------------------------------------------------------------- state


def _said(exc: BaseException) -> str:
    """*exc* for the log. Not its repr: that of a ``.env`` which is not
    UTF-8 holds the whole file, secrets included."""
    return f"{type(exc).__name__}: {exc}"


def _notifier(team_dir: Path) -> "SlackNotifier | None":
    from .slack_bridge.notify import SlackNotifier

    return SlackNotifier.for_log_channel(team_dir)


def _post(slack: "SlackNotifier", text: str,
          thread_ts: str | None = None) -> str | None:
    """Post *text* to the log channel and return its ``ts``, or None when
    it did not go out. Never raises, however ``notify`` fails."""
    try:
        return slack.post_text(text, thread_ts=thread_ts, timeout=POST_TIMEOUT_S)
    except Exception as exc:
        log.warning("drive feed: a post failed: %r", exc)
        return None


def _post_pause(slack: "SlackNotifier | None", text: str) -> bool:
    """Post a line from the usage guard, and say whether it went out. A
    team with no log channel gets it as a DM: its work may stand still for
    days, or go on with nothing to pause it."""
    slack = slack or _dm_notifier()
    return (slack is not None
            and _post(slack, _safe(text, PAUSE_MAX)) is not None)


def _dm_notifier() -> "SlackNotifier | None":
    from .slack_bridge.notify import SlackNotifier

    return SlackNotifier.try_load()


def _thread(target: Callable[..., None], *args: object) -> threading.Thread:
    """A thread that talks to Slack: a daemon, so the process ends when it
    is done whatever Slack does."""
    return threading.Thread(target=target, args=args, name="drive-feed",
                            daemon=True)


def _state_dir(paths: "JournalPaths") -> Path:
    return paths.root / STATE_DIR


def _read(path: Path) -> dict[str, Any]:
    """The JSON object in *path*; empty when there is none to read."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _task_dir(paths: "JournalPaths", task: str) -> Path:
    """Where *task* is now: a drive can park it or see it archived."""
    for tray in (paths.active, paths.needs_input):
        if (tray / task).is_dir():
            return tray / task
    return paths.done / task


def _status(paths: "JournalPaths", task: str) -> "Status | None":
    from .journal.models import JournalModelError, read_status

    try:
        return read_status(_task_dir(paths, task) / "status.json", task)
    except (OSError, JournalModelError) as exc:
        log.info("drive feed: cannot read task %s: %s", task, exc)
        return None


def _progress(paths: "JournalPaths", task: str) -> str:
    """*task*'s ``progress.md``; empty when it cannot be read."""
    try:
        return (_task_dir(paths, task) / "progress.md").read_text(
            encoding="utf-8", errors="replace")
    except OSError:
        return ""


# ---------------------------------------------------------------- a drive


class Feed:
    """One running drive's side of the feed, for ``drive-timer run``.

    The program's standard output goes to :attr:`out`, a temporary file
    with no name, because the session's closing summary is in it.
    :meth:`finish` copies it on to the unit's log. Standard error is left
    alone.
    """

    def __init__(self, team_dir: Path, task: str, slack: "SlackNotifier", *,
                 invocation: str = "", every: float = EVERY_S,
                 clock: Callable[[], float] = time.time,
                 adapter: "Adapter | None" = None) -> None:
        from .journal.paths import JournalPaths

        self._paths = JournalPaths(root=team_dir / "journal")
        self._team, self._task, self._slack = team_dir.name, task, slack
        self._adapter = adapter or vendors.of_drives(team_dir)
        self._every, self._clock = every, clock
        status = _status(self._paths, task)
        self._title = status.title if status else task
        self._persona = status.persona if status else None
        self._seen = _progress(self._paths, task)
        self._record: dict[str, Any] = {
            "invocation": invocation, "started": clock(),
            "title": self._title, "ts": None, "summary": ""}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = _thread(self._run)
        self.out = tempfile.TemporaryFile(buffering=0)

    def start(self) -> None:
        """Begin posting; the session runs. Call it with the stop signals
        blocked: the thread inherits that, so they stay the caller's.
        Never raises."""
        try:
            self._note()
            self._thread.start()
            # Loads the code that reads the ending now: the drive may run
            # for hours, and an update can change the files meanwhile.
            _summary(self._adapter, b"")
        except Exception as exc:
            log.warning("drive feed: could not start: %r", exc)

    def finish(self) -> None:
        """The session has ended: stop posting, pass its output on to the
        log, and leave its summary for :func:`unit_ended`. Never raises."""
        self._stop.set()
        try:
            self._note(summary=_summary(self._adapter,
                                        self._copy_output()))
            if self._thread.ident is not None:  # it started
                self._thread.join(JOIN_S)
        except Exception as exc:  # output nobody can read, say
            log.warning("drive feed: at the drive's end: %r", exc)

    def _note(self, **found: Any) -> None:
        """Update the drive's record, here and on disk."""
        with self._lock:
            self._record.update(found)
            try:
                _write(_record_path(self._paths, self._task), self._record)
            except OSError as exc:
                log.warning("drive feed: cannot save the record: %s", exc)

    def _copy_output(self) -> bytes:
        fd = self.out.fileno()
        data = os.pread(fd, os.fstat(fd).st_size, 0)
        left = data
        try:
            # Straight to the descriptor: bytes left in sys.stdout's buffer
            # by a failed write would change this process's exit code.
            while left:
                left = left[os.write(1, left):]
        except OSError as exc:
            log.warning("drive feed: cannot log the drive's output: %s", exc)
        return data

    def _run(self) -> None:
        self._post_start()
        while not self._stop.wait(self._every):
            try:
                self._update()
            except Exception as exc:
                log.warning("drive feed: an update failed: %r", exc)

    def _post_start(self) -> None:
        who = f"{_safe(self._persona, TITLE_MAX)}, " if self._persona else ""
        ts = _post(self._slack, f"{self._team} drive started: "
                                f"{_safe(self._title, TITLE_MAX)}\n"
                                f"{who}`{self._task}`")
        if ts:
            self._note(ts=ts)

    def _update(self) -> None:
        if not self._record["ts"]:
            self._post_start()  # Slack was down; try again
        if not self._record["ts"]:
            return
        text = _progress(self._paths, self._task)
        took = _took(self._clock() - self._record["started"])
        said = (_safe(newest_entry(text), ENTRY_MAX) if text != self._seen
                else "nothing new in the progress log since the last update.")
        if _post(self._slack, f"{took}: {said}", self._record["ts"]):
            self._seen = text


def _summary(adapter: "Adapter", output: bytes) -> str:
    """The closing summary in a drive's *output*, as its vendor's *adapter*
    reads it (its answer ``events``); "" when there is none, or the vendor
    has no such answer."""
    events = shims.answer(adapter, "events")
    said = [e.text for e in (events(output) if events else ())
            if e.kind == "end"]
    return said[-1] if said else ""


def open_feed(team_dir: Path, task: str | None,
              env: Mapping[str, str],
              adapter: "Adapter | None" = None) -> Feed | None:
    """The feed of the drive about to start on *task* with the tool of
    *adapter* (None: the team's own), or None: *task* is
    None (not a drive of the timer's), the team has no log channel, or the
    feed cannot be set up (logged)."""
    if task is None:
        return None
    try:
        slack = _notifier(team_dir)
        return slack and Feed(team_dir, task, slack,
                              invocation=env.get(INVOCATION_ENV, ""),
                              adapter=adapter)
    except Exception as exc:
        log.warning("drive feed: off for %s: %s", task, _said(exc))
        return None


# ---------------------------------------------------------------- endings


def unit_ended(team_dir: Path, task: str | None, env: Mapping[str, str],
               now: float) -> None:
    """``ExecStopPost``, after a check (*task* None) or the drive of
    *task*: reply with how the drive ended, say so when a pause has just
    begun or ended (or the plan's usage cannot be read, and then can), and
    when the board has just gone empty; after a check, tell the Operator
    of a task that has run out of tries. *env* holds what systemd sets
    there. Never raises, and returns within :data:`ENDED_S`; after a check
    of a team that works with helpers, the lead's check follows, within
    its own limit (``helpers.lead.CHECK_S``)."""
    thread = _thread(_unit_ended, team_dir, task, env, now)
    try:
        thread.start()
    except RuntimeError as exc:  # no more threads to be had
        log.warning("drive feed: %s", exc)
        return
    thread.join(ENDED_S)
    if thread.is_alive():
        log.warning("drive feed: no answer from Slack in %g s", ENDED_S)
    if task is None:
        # After the lines above, in this process: it talks to GitHub, so
        # it has a time limit of its own (lead.CHECK_S), within systemd's.
        try:
            _follow_helpers(team_dir)
        except (Exception, SystemExit) as exc:
            log.warning("drive feed: following the helpers: %s", _said(exc))


def _unit_ended(team_dir: Path, task: str | None, env: Mapping[str, str],
                now: float) -> None:
    from .journal.paths import JournalPaths

    paths = JournalPaths(root=team_dir / "journal")
    if task is None:
        try:
            _tell_out_of_tries(paths, team_dir.name)
        except Exception as exc:
            log.warning("drive feed: looking for tasks out of tries: %s",
                        _said(exc))
    try:
        slack = _notifier(team_dir)
        if task is None:
            usage_guard.for_each_plan(paths, lambda vendor: usage_guard.tell(
                paths, team_dir.name, lambda text: _post_pause(slack, text),
                vendor))
            _tell_tools_off(paths, team_dir.name, slack, now)
        if slack is None:
            return
        if task is not None:
            _drive_ended(team_dir, paths, slack, task, env, now)
        _check_board(team_dir, paths, slack)
    except Exception as exc:
        log.warning("drive feed: after %s: %s", task or "the check", _said(exc))
    else:
        _show_board(paths, team_dir.name, slack, now)  # the channel's last


def _show_board(paths: "JournalPaths", team: str, slack: "SlackNotifier",
                now: float) -> None:
    """Bring the team's board message up to date
    (:func:`tigerharness.board_message.update`). Never raises."""
    from . import board_message

    try:
        board_message.update(paths, team, slack, now)
    except Exception as exc:
        log.warning("board message: not brought up to date: %s", _said(exc))


def _record_path(paths: "JournalPaths", task: str) -> Path:
    return _state_dir(paths) / f"{task}.json"


def _record(paths: "JournalPaths", task: str,
            env: Mapping[str, str]) -> dict[str, Any]:
    """What :class:`Feed` left of the drive that just ended; empty when
    no session of its ran (no slot was free, say) or the team has no feed. A
    record of another run is an earlier drive's, left when the computer
    went down."""
    record = _read(_record_path(paths, task))
    if record and record["invocation"] != env.get(INVOCATION_ENV, ""):
        return {}
    return record


def drive_end(team_dir: Path, task: str | None, env: Mapping[str, str],
              now: float, later: bool = True) -> tuple[str, str]:
    """``(title, ending)`` of the drive that just ended, for its unit's log
    and the Operator's note: the title of its *task* ("" when that is None
    or cannot be read), and how it ended (:func:`_ending`). It says for how
    long the drive ran only before :func:`unit_ended`, and only for a team
    with a feed. Never raises."""
    from .journal.paths import JournalPaths

    if task is None:  # a unit from before parallel drives
        return "", _ending(team_dir, None, env, None)
    paths = JournalPaths(root=team_dir / "journal")
    try:
        status = _status(paths, task)
        try:
            ran = now - _record(paths, task, env)["started"]
        except (KeyError, TypeError):  # no feed, or a damaged record
            ran = None
        return (_safe(status.title, TITLE_MAX) if status else "",
                _ending(team_dir, status, env, ran, later))
    except Exception as exc:  # a file edited by hand, say
        log.warning("drive feed: at the end of %s: %s", task, _said(exc))
        return "", _ending(team_dir, None, env, None)


def _drive_ended(team_dir: Path, paths: "JournalPaths", slack: "SlackNotifier",
                 task: str, env: Mapping[str, str], now: float) -> None:
    record = _record(paths, task, env)
    if not record:
        return
    _record_path(paths, task).unlink(missing_ok=True)
    text = _ending(team_dir, _status(paths, task), env,
                   now - record["started"])
    if record["summary"]:
        text += "\n" + _safe(record["summary"], SUMMARY_MAX)
    if not record["ts"]:  # Slack was down: no thread to reply in
        text = (f"{team_dir.name} drive ended: "
                f"{_safe(record['title'], TITLE_MAX)}\n{text}")
    _post(slack, text, record["ts"])


#: What a task's state says of the drive that just ended.
_TASK_IS = {"pending": "not started", "in_progress": "not finished",
            "blocked": "blocked", "needs_input": "waiting for an answer",
            "paused": "paused", "done": "done"}


def _ending(team_dir: Path, status: "Status | None", env: Mapping[str, str],
            ran: float | None, later: bool = True) -> str:
    """How a drive ended, in one line: what became of its task, and first
    why, when the drive was stopped or failed. *ran* is None when nobody
    knows for how long; *later* is False when no later drive may start, as
    far as the caller knows."""
    from .journal.models import ABORTED_PREFIX, State
    from .journal.sweep import at_claim_cap, in_progress_class

    why = _trouble(team_dir, env)
    task, after = "", ""
    if status:
        task = _TASK_IS[status.state.value]
        if task == "done" and status.next_action.startswith(ABORTED_PREFIX):
            task = "aborted"
        elif (status.state is State.PENDING and status.sessions
                and status.after):  # `journal release --after`
            task = "waiting for another task"
        elif status.state is State.PENDING and why and not (
                status.stop_asked or status.after or at_claim_cap(status)):
            # Not after a clean end: a drive that starts nothing was told
            # not to (its claim refused over billing, say).
            after = " A later check tries it again." if later else ""
        elif status.state is State.PAUSED:
            after = f" To resume it: `tigerharness journal resume {status.id}`."
        elif status.stop_asked:
            # `stop --now` and `abort --now` say what becomes of the task
            # only once its drive, whose end this is, is gone.
            after = (" The Operator asked to stop it, so no drive goes on "
                     "with it.")
        elif status.state is State.IN_PROGRESS:
            if not at_claim_cap(status):
                after = " A later drive resumes it." if later else ""
            elif in_progress_class(status) in ("idle", "crashed"):
                task = "out of tries"
                after = (f" To give it one more: `tigerharness journal "
                         f"release {status.id}`.")
    for_long = "" if ran is None else f" after {_took(ran)}"
    if not why:
        return f"{(task or 'ended').capitalize()}{for_long}.{after}"
    return (f"{why}{for_long}."
            + (f" The task is {task}.{after}" if task else ""))


def ended_by_stop_signal(team_dir: Path, status: str,
                         task: str | None = None) -> bool:
    """Whether the exit *status* of the drive of *task*, as systemd says it,
    is how its program ends when it catches a stop signal (the answer
    ``ended`` of that task's adapter knows)."""
    from .drive_timer import vendor_of_task

    ended = shims.answer(vendor_of_task(team_dir, task), "ended")
    return status.isdecimal() and ended(b"", int(status)).how == STOPPED


def _trouble(team_dir: Path, env: Mapping[str, str]) -> str:
    """Why systemd says the drive ended, unless it ended by itself."""
    from .drive_timer import drive_task
    from .markers import DRIVE_ENV

    kind, code = env.get("SERVICE_RESULT", ""), env.get("EXIT_CODE", "")
    status = env.get("EXIT_STATUS", "")
    task = drive_task(team_dir, env.get(DRIVE_ENV, ""))
    # A stopped drive: SIGTERM ended its program, or the program caught it
    # and exited by itself, which systemd calls a failure.
    if kind in ("success", "exit-code") and (
            code == "killed" or ended_by_stop_signal(team_dir, status, task)):
        return "Stopped"
    if kind == "success":
        return ""
    return {"timeout": "Timed out",
            "oom-kill": "Failed (out of memory)",
            "exit-code": f"Failed (exit {status})",
            "signal": f"Failed (signal {status})"}.get(kind, f"Failed ({kind})")


def _check_board(team_dir: Path, paths: "JournalPaths",
                 slack: "SlackNotifier") -> None:
    """Say so, once, when the board has gone empty: it had work when the
    feed last looked, and now no drive could start on anything and none
    runs. A line Slack did not take is tried again at the next check."""
    from .journal.lock import feed_lock
    from .journal.models import State
    from .journal.sweep import sweep

    path = _state_dir(paths) / BOARD_FILE
    with feed_lock(paths):
        board = sweep(paths, read_only=True)
        if board.malformed:
            return  # nothing can tell what those hold
        work = bool(board.pending or board.in_progress_idle
                    or board.in_progress_busy or board.in_progress_crashed
                    or _drive_runs(team_dir))
        if work == bool(_read(path).get("work")):
            return
        if not work:
            paused = [s for s in board.paused if s.state is State.PAUSED]
            stopped = [s for s in board.paused if s.state is not State.PAUSED]
            left = [f"{len(tasks)} {what}" for tasks, what in (
                (board.blocked, "blocked"),
                (board.needs_input, "waiting for an answer"),
                (paused, "paused"),
                (stopped, "stopped"),
                (board.waiting, "waiting for another task"),
                (board.at_cap, "out of tries")) if tasks]
            if _post(slack, f"{team_dir.name}'s board is empty" + (
                    f", except {', '.join(left)}." if left else ".")) is None:
                return
        _write(path, {"work": work})


def _follow_helpers(team_dir: Path) -> None:
    """The lead's check of ADR 0015, when this team works with helpers:
    their ready pull requests become review tasks, and orders that came
    back or went silent are told (``tigerharness.helpers.lead``). It ends
    in time for systemd, counted from :data:`_LOADED`."""
    from .helpers.lead import check_if_lead

    for line in check_if_lead(team_dir / "journal", started=_LOADED):
        log.info("helpers check: %s", line)


def _tell_out_of_tries(paths: "JournalPaths", team: str) -> None:
    """Tell the Operator of each task that has run out of tries: the sweep
    files it at the claim cap, so no drive takes it again. Once each time
    it runs out: the record holds how many tries it had had, which a task
    given another try and out of tries again has more of. A message that
    did not go out is tried again at the next check.

    Only a check calls this, and no two checks of a team overlap."""
    from .journal import deps
    from .journal.sweep import sweep

    out = sweep(paths, read_only=True).at_cap
    path = _state_dir(paths) / TRIES_FILE
    told = _read(path)
    new = [task for task in out if told.get(task.id) != task.sessions]
    slack = _dm_notifier() if new else None
    if slack is None:
        return
    for task in new:
        tries = "1 try" if task.sessions == 1 else f"{task.sessions} tries"
        waits = ", ".join(s.title for s in deps.dependents(paths, task.id))
        text = (f"{team}: a task ran out of tries: "
                f"{_safe(task.title, TITLE_MAX)}\n"
                f"It is not done after {tries}, so no drive works on it any "
                f"more.")
        if waits:
            text += f" Waiting for it: {_safe(waits, ENTRY_MAX)}"
        text += (f"\nTo give it one more try: `tigerharness journal release "
                 f"{task.id}`")
        if _post(slack, text) is None:
            continue
        told[task.id] = task.sessions
        try:  # at once: the report may be cut off before the next post ends
            _write(path, told)
        except OSError as exc:  # it is told again, but so are the others
            log.warning("drive feed: cannot save that %s is out of tries: %s",
                        task.id, exc)


def tools_turned_off(team_dir: Path, names: tuple[str, ...],
                     now: float) -> None:
    """Record that a drive of *team_dir* turned the tools *names* off at
    *now* (the adapter's answer ``look``), so the next check
    tells the team of each new one (:func:`_tell_tools_off`). Drives that
    write at once may lose one's names: each later drive that turns the
    same tool off writes it again; and its own names are kept, however
    many newer ones the record holds. A drive can write the record, so it
    can hide a tool from the note and ``drive-timer status``: the tool
    stays off all the same. Never raises."""
    from .journal.paths import JournalPaths

    paths = JournalPaths(root=team_dir / "journal")
    try:
        off = _tool_names(paths, TOOLS_OFF_FILE, "off", now)
        for name in names:
            off.pop(name, None)
        _save_tool_names(paths, TOOLS_OFF_FILE, "off", off,
                         dict.fromkeys(names, now))
    except Exception as exc:
        log.warning("drive feed: cannot record the tools turned off: %s",
                    _said(exc))


def _tell_tools_off(paths: "JournalPaths", team: str,
                    slack: "SlackNotifier | None", now: float) -> None:
    """Tell the team, once for each, of the tools drives turn off because
    nobody has reviewed them, the newest first: in its log channel,
    *slack*, or a DM when it has none, as the usage guard's lines and
    ``notify --log`` (the slack-notify skill's rule). A name
    the installed tigerharness has reviewed since is left out. Each line
    is said at most once: nothing is posted that cannot be recorded first
    (a record that cannot be kept would have it said at every check, in
    the Operator's DM for a team with no log channel), and a line Slack
    refused is taken out of the record again, to be tried at the next
    check; one still on its way when the report's :data:`ENDED_S` end is
    not (Sakuragi, attack 2 on this change, L1). ``drive-timer status``
    lists the tool all the same. Only a check calls this, and no two
    checks of a team overlap. Never raises."""
    try:
        told = _tool_names(paths, TOOLS_TOLD_FILE, "told", now)
        off = _tool_names(paths, TOOLS_OFF_FILE, "off", now)
        new = sorted((name for name in off if name not in told),
                     key=lambda name: (-off[name], name))[:TOOLS_TOLD_AT_ONCE]
        slack = (slack or _dm_notifier()) if new else None
        if slack is None:
            return
        _save_tool_names(paths, TOOLS_TOLD_FILE, "told", told,
                         dict.fromkeys(new, now))
        one = len(new) == 1
        # A team has one vendor whose tool does this, or the team's own is it.
        whose = next(v for v in _drives_vendors(paths)
                     if v.new_tool is not None and v.new_tool(new[0]))
        text = (f"{team}: {whose.title} offers the drives "
                f"{'a new tool' if one else 'new tools'} nobody has "
                f"reviewed: {', '.join(new)}. Each drive turns "
                f"{'it' if one else 'them'} off and goes on as before, until "
                f"a tigerharness update reviews {'it' if one else 'them'}.")
        if _post(slack, text) is None:
            _save_tool_names(paths, TOOLS_TOLD_FILE, "told", told)
    except Exception as exc:  # said nowhere: drive-timer status lists it
        log.warning("drive feed: telling of the tools turned off: %s",
                    _said(exc))


def tools_off_text(team_dir: Path, now: float) -> str:
    """The tools drives turned off in the last :data:`TOOLS_SHOWN_S`, for
    ``drive-timer status``; empty when none."""
    from .journal.paths import JournalPaths

    try:
        off = _tool_names(JournalPaths(root=team_dir / "journal"),
                          TOOLS_OFF_FILE, "off", now)
    except Exception as exc:
        return f"unknown: {_said(exc)}"
    recent = sorted((name for name, at in off.items()
                     if now - at <= TOOLS_SHOWN_S),
                    key=lambda name: (-off[name], name))
    if not recent:
        return ""
    more = len(recent) - TOOLS_SHOWN
    one = len(recent) == 1
    return (f"{', '.join(recent[:TOOLS_SHOWN])}"
            f"{f' and {more} more' if more > 0 else ''}: nobody has reviewed "
            f"{'it' if one else 'them'}, so each drive turns "
            f"{'it' if one else 'them'} off")


def _drives_vendors(paths: "JournalPaths") -> "list[Adapter]":
    """The adapters that work the team's drives, its own first."""
    team_dir = paths.root.parent
    found = vendors.others(team_dir)
    return [vendors.of_drives(team_dir),
            *([] if isinstance(found, vendors.NoTool) else found)]


def _tool_names(paths: "JournalPaths", record: str, key: str,
                now: float) -> dict[str, float]:
    """The record *record* in the feed's folder: tool names, each with a
    time, under *key*, the newest :data:`TOOLS_KEPT`. A drive can write
    it, so it is read bounded, as a regular file and through no link, the
    folder's included (:func:`_feed_folder`,
    :func:`usage_guard._read_small`), and only a name the vendor's program
    may give a new tool, not reviewed since, is kept (the adapter's answer
    ``new_tool``), with a time no later than *now* and :data:`AHEAD_S` (NaN
    and infinity fail the bounds); none when there is no record or it
    cannot be read."""
    asked = [answer for v in _drives_vendors(paths)
             if (answer := shims.answer(v, "new_tool")) is not None]
    if not asked:
        return {}
    try:
        folder = _feed_folder(paths, make=False)
        try:
            raw = usage_guard._read_small(record, TOOLS_FILE_MAX, dir_fd=folder)
        finally:
            os.close(folder)
        data = usage_guard._json_object(raw)
    except FileNotFoundError:
        return {}
    except (OSError, usage_guard.LineError, ValueError) as exc:
        log.warning("drive feed: journal/%s/%s cannot be read, so it counts "
                    "as empty: %s", STATE_DIR, record, type(exc).__name__)
        return {}
    names = data.get(key)
    if not isinstance(names, dict):
        return {}
    kept = {tool: float(at) for tool, at in names.items()
            if any(new_tool(tool) for new_tool in asked) and isinstance(at, (int, float))
            and not isinstance(at, bool) and -2.0 ** 53 < at <= now + AHEAD_S}
    return dict(sorted(kept.items(), key=lambda kv: kv[1])[-TOOLS_KEPT:])


def _save_tool_names(paths: "JournalPaths", record: str, key: str,
                     names: dict[str, float],
                     first: dict[str, float] | None = None) -> None:
    """Write *first* and the newest of *names*, :data:`TOOLS_KEPT` in all,
    as the record *record* in the feed's folder, through its descriptor
    (:func:`_feed_folder`, :func:`usage_guard._replace_in`). Raises
    OSError."""
    first = first or {}
    room = max(TOOLS_KEPT - len(first), 0)
    kept = {**dict(sorted(names.items(), key=lambda kv: kv[1])[-room:]
                   if room else []), **first}
    folder = _feed_folder(paths, make=True)
    try:
        usage_guard._replace_in(folder, record,
                                json.dumps({key: kept}, indent=1) + "\n")
    finally:
        os.close(folder)


def _feed_folder(paths: "JournalPaths", *, make: bool) -> int:
    """The feed's folder in the journal, open through its descriptor; made
    first when *make* and there is none. A drive can write the journal,
    so neither the journal nor the folder is taken through a link
    (``O_NOFOLLOW``, :func:`usage_guard._journal_folder`). Raises OSError:
    FileNotFoundError when there is none."""
    root = usage_guard._journal_folder(paths)
    try:
        if make:
            with contextlib.suppress(FileExistsError):
                os.mkdir(STATE_DIR, dir_fd=root)
        return os.open(STATE_DIR, os.O_RDONLY | os.O_DIRECTORY
                       | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=root)
    finally:
        os.close(root)


def _drive_runs(team_dir: Path) -> bool:
    """Whether a drive of the team still runs: one whose task is done may
    have its last words to say, before the board is called empty."""
    from . import drive_slots

    try:
        return any(h.team == str(team_dir) for h in drive_slots.peek().held)
    except drive_slots.SlotError:
        return False


# ---------------------------------------------------------------- status


def status_text(team_dir: Path) -> str:
    """Whether the team's feed is on, for ``drive-timer status``."""
    try:
        slack = _notifier(team_dir)
    except (OSError, ValueError) as exc:
        return f"off: the team's .env cannot be read: {exc}"
    if slack is None:
        return ("off: configs/.env sets no SLACK_NOTIFY_CHANNEL (or no "
                "SLACK_BOT_TOKEN)")
    return "on, in the Slack channel SLACK_NOTIFY_CHANNEL names"
