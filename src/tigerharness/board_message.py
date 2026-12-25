"""The board message: one Slack message in the team's log channel that
shows the team's board, for one glance on a phone.

It names the tasks that wait for the Operator, those that are stuck, those
a session works on and those done today, and counts the rest. Plain code
posts it, never a model, so it costs no tokens. When the board has changed,
the new board is posted, at the bottom of the channel, and the old copy is
deleted, so there is one of it (:func:`update`).

**When.** After every check of the drive timer and at each drive's end
(:func:`tigerharness.drive_feed.unit_ended`): every ten minutes, and when a
task lands. What changes between two checks shows at the next one. A
team with no log channel (``SLACK_NOTIFY_CHANNEL``) has no board message.

**A task's title is an agent's words**, so none of them is markup here: the
message is Slack's ``rich_text`` block, where a link, a mention and bold
are elements of their own, and a title goes in as the plain value of one
(:func:`_title`), always an item of a list under a heading of ours. What a
notification shows is fixed words and counts (:func:`_summary`).

**The record**, ``journal/.drive-feed/.board-message.json``, says what the
last board showed and which message it is. A drive can write it. So the old
copies are only ever deleted in the log channel: a record can cost the team
a line of the bot's there, never a DM.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import drive_feed, usage_guard

if TYPE_CHECKING:
    from .journal.models import Status
    from .journal.paths import JournalPaths
    from .slack_bridge.notify import SlackNotifier

log = logging.getLogger("tigerharness.board_message")

#: The record, in the feed's folder, and the most bytes read from it.
RECORD = ".board-message.json"
RECORD_MAX = 16 * 1024
#: How many tasks a heading names; the rest of them are counted.
NAMED = 8
#: The longest title shown, in characters.
TITLE_MAX = 90
#: How many old copies Slack did not answer for are tried again.
OLD_MAX = 5
#: Slack's words for a delete that may work later; ``notify`` says
#: "transport: ..." when Slack was not reached. Any other is a refusal.
_LATER = ("transport:", "ratelimited", "internal_error", "fatal_error",
          "service_unavailable", "request_timeout")


@dataclass(frozen=True)
class Board:
    """What the message shows: the titles under each heading, and how many
    tasks are in none of them. *done_at* is when the newest task of *done*
    was done (0: none was today)."""

    waiting: tuple[str, ...]
    stuck: tuple[str, ...]
    working: tuple[str, ...]
    rest: str
    done: tuple[str, ...] = ()
    done_at: float = 0.0

    def open_key(self) -> str:
        """All but the done tasks, as one short value to compare."""
        said = json.dumps([self.waiting, self.stuck, self.working, self.rest])
        return hashlib.sha256(said.encode("ascii")).hexdigest()


# ---------------------------------------------------------------- the board


def look(paths: "JournalPaths", now: float) -> Board:
    """The board of the journal *paths*, at *now* (epoch seconds)."""
    from .journal import deps
    from .journal.sweep import sweep

    board = sweep(paths, read_only=True)
    broken = len(board.malformed)
    never = [task for task in board.waiting
             if deps.never(board.waits[task.id])]
    waiting = len(board.waiting) - len(never)
    rest = [f"{count} {what}" for count, what in (
        (len(board.pending + board.in_progress_idle
             + board.in_progress_crashed), "to do"),
        (waiting, "waiting for another task"),
        (len(board.paused), "paused")) if count]
    done = _done_today(paths, now)
    return Board(
        waiting=_titles(board.needs_input),
        stuck=(*_titles(board.blocked),
               *(f"{title} (out of tries)" for title in _titles(board.at_cap)),
               *(f"{title} (waits for a task that is aborted or gone)"
                 for title in _titles(never)),
               *([f"{broken} task folder{'s' if broken > 1 else ''} that "
                  f"cannot be read"] if broken else [])),
        working=_titles(board.in_progress_busy),
        rest=", ".join(rest),
        done=_titles([status for _, status in done]),
        done_at=done[0][0] if done else 0.0)


def _titles(tasks: "list[Status]") -> tuple[str, ...]:
    return tuple(_title(task.title) for task in tasks)


def _title(text: str) -> str:
    """A task's title as one plain line: control and format characters
    (new lines, bidi overrides, zero-width marks) made spaces, runs of
    spaces one, cut to :data:`TITLE_MAX`."""
    clean = "".join(" " if unicodedata.category(c)[0] == "C" else c
                    for c in text)
    return drive_feed._trim(" ".join(clean.split()), TITLE_MAX) or "(no title)"


def _done_today(paths: "JournalPaths",
                now: float) -> "list[tuple[float, Status]]":
    """The tasks done since the computer's last midnight, each with when,
    the newest first; not the aborted ones. A task is written last when it
    is done, so only a ``status.json`` written today is read; a done task
    waits in ``active/`` until a sweep archives it."""
    from .journal.models import ABORTED_PREFIX, State, parse_utc
    from .slack_bridge.notify import _read_status

    midnight = datetime.fromtimestamp(now).replace(
        hour=0, minute=0, second=0, microsecond=0).timestamp()
    done = []
    for tray in (paths.active, paths.done):
        for folder in tray.iterdir() if tray.is_dir() else ():
            path = folder / "status.json"
            try:
                info = os.lstat(path)
                if not stat.S_ISREG(info.st_mode) or info.st_mtime < midnight:
                    continue
                status = _read_status(path, folder.name)
            except (OSError, ValueError, TypeError, OverflowError,
                    RecursionError):  # none there, or the sweep says it
                continue
            at = parse_utc(status.updated_at)
            if (status.state is State.DONE and at is not None
                    and midnight <= at.timestamp() <= now + drive_feed.AHEAD_S
                    and not status.next_action.startswith(ABORTED_PREFIX)):
                done.append((at.timestamp(), status))
    return sorted(done, key=lambda one: (-one[0], one[1].id))


# -------------------------------------------------------------- the message


def blocks(team: str, board: Board) -> list[dict[str, Any]]:
    """*board* as the blocks of a Slack message (see the module's text)."""
    parts = [_line(_bold(f"{team}'s board"), *(
        [] if board.waiting else [_words(": nothing waits for you.")]))]
    for heading, titles in (("Waiting for you", board.waiting),
                            ("Stuck", board.stuck),
                            ("Working", board.working),
                            ("Done today", board.done)):
        if not titles:
            continue
        more = len(titles) - NAMED
        items = [*titles[:NAMED], *([f"and {more} more"] if more > 0 else [])]
        parts += [_line(_bold(heading)),
                  {"type": "rich_text_list", "style": "bullet",
                   "elements": [_line(_words(item)) for item in items]}]
    if board.rest:
        parts.append(_line(_words(f"Also: {board.rest}.")))
    return [{"type": "rich_text", "elements": parts}]


def _line(*elements: dict[str, Any]) -> dict[str, Any]:
    return {"type": "rich_text_section", "elements": list(elements)}


def _words(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def _bold(text: str) -> dict[str, Any]:
    return {**_words(text), "style": {"bold": True}}


def _summary(team: str, board: Board) -> str:
    """What a notification shows of *board*: counts, and no task's words."""
    from .slack_bridge.notify import slack_escape

    said = [f"{len(titles)} {what}" for titles, what in (
        (board.waiting, "waiting for you"), (board.stuck, "stuck"),
        (board.working, "working"), (board.done, "done today")) if titles]
    return slack_escape(f"{team}'s board: "
                        f"{', '.join(said) or 'nothing to show'}.")


# ----------------------------------------------------------------- the post


def update(paths: "JournalPaths", team: str, slack: "SlackNotifier",
           now: float) -> None:
    """Post *team*'s board to its log channel, *slack*, when it is not what
    the last message shows, and delete the copies before it. A new day that
    only empties "Done today" is no change: nobody is told at midnight. A
    post Slack did not take is tried again at the next check, and so is an
    old copy it did not delete, changed board or not. Raises what the
    journal's reading and the record's writing raise."""
    from .journal.lock import feed_lock

    with feed_lock(paths):
        board = look(paths, now)
        record = _read_record(paths)
        if (board.open_key() == record["open"]
                and board.done_at <= record["done_at"]):
            _delete_old(paths, slack, slack.target, record)
            return
        # First, that the record can be written: one that cannot would have
        # the board posted anew at every check, and no old copy deleted.
        _write_record(paths, record)
        sent = slack.post_blocks(blocks(team, board), _summary(team, board),
                                 timeout=drive_feed.POST_TIMEOUT_S)
        if sent is None:  # notify's log says why
            return
        channel, ts = sent
        record = {"open": board.open_key(),
                  "done_at": max(board.done_at, record["done_at"]),
                  "messages": [*record["messages"], ts][-OLD_MAX:]}
        _write_record(paths, record)
        _delete_old(paths, slack, channel, record)


def _delete_old(paths: "JournalPaths", slack: "SlackNotifier", channel: str,
                record: dict[str, Any]) -> None:
    """Delete every message of *record* but the last from *channel*, and
    keep in the record those to try again."""
    old, last = record["messages"][:-1], record["messages"][-1:]
    if old:
        left = [ts for ts in old if not _deleted(slack, channel, ts)]
        _write_record(paths, {**record, "messages": [*left, *last]})


def _deleted(slack: "SlackNotifier", channel: str, ts: str) -> bool:
    """Delete the old copy *ts*; False when that is to be tried again."""
    why = slack.delete(channel, ts, timeout=drive_feed.POST_TIMEOUT_S)
    if not why:
        return True
    later = why.startswith(_LATER)
    log.warning("board message: an old copy in the log channel was not "
                "deleted (%.80r). %s", why,
                "The next check tries again." if later else
                "Slack refuses it, so delete it by hand there.")
    return not later


# --------------------------------------------------------------- the record


def _read_record(paths: "JournalPaths") -> dict[str, Any]:
    """The record: *open* and *done_at* of the board shown last, and
    *messages*, the ``ts`` of its message, after those of the copies still
    to delete. As if none was posted when there is none, or it cannot be
    read; a drive can write it, so it is read bounded, through no link, and
    only values of the right shape count."""
    data: dict[str, Any] = {}
    try:
        folder = drive_feed._feed_folder(paths, make=False)
        try:
            data = usage_guard._json_object(
                usage_guard._read_small(RECORD, RECORD_MAX, dir_fd=folder))
        finally:
            os.close(folder)
    except FileNotFoundError:
        pass
    except (OSError, usage_guard.LineError, ValueError) as exc:
        log.warning("board message: journal/%s/%s cannot be read, so the "
                    "board is posted again: %s", drive_feed.STATE_DIR, RECORD,
                    type(exc).__name__)
    key, at, messages = (data.get(k) for k in ("open", "done_at", "messages"))
    return {
        "open": key if isinstance(key, str) else "",
        "done_at": at if type(at) is float and at < 1e11 else 0.0,
        "messages": [ts for ts in messages if _is_ts(ts)][-OLD_MAX:]
        if isinstance(messages, list) else []}


def _is_ts(ts: object) -> bool:
    """Whether *ts* is a message's name as Slack gives one:
    ``1734567890.123456``."""
    return (isinstance(ts, str) and len(ts) <= 32 and ts.isascii()
            and ts.replace(".", "", 1).isdigit())


def _write_record(paths: "JournalPaths", record: dict[str, Any]) -> None:
    folder = drive_feed._feed_folder(paths, make=True)
    try:
        usage_guard._replace_in(folder, RECORD, json.dumps(record) + "\n")
    finally:
        os.close(folder)
