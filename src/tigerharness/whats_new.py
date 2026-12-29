"""What a team can switch on, told once after an update (``tigerharness
whats-new``).

An update brings new things, and some do nothing until somebody switches
them on. A team that updated from 0.7 to 0.8.0 by the guide went on as
before: nothing had told it that it could have workers (2026-12-27).
:data:`THINGS` is the one list of them. It is told three ways:

- ``init --refresh`` prints what is new for the team (:func:`tell`), each
  thing once per team: ``journal/.whats-new.json`` keeps their ids. No
  version is compared, since an older team has no record of the one it had.
- It leaves a note, :data:`NOTE`, which the board watch of the next session a
  person opens takes away: that session is told, in fixed words, to run the
  command and tell the Operator. The watch runs in no drive and no worker.
- ``tigerharness whats-new`` shows it again at any time, and changes nothing.

A thing the team has on already is never offered; one whose state cannot be
read is left for the next refresh, and the log says so. A team with no
journal has had no task yet: a refresh tells it nothing until it has one.

**A new thing that somebody has to switch on gets its line here**, in the
same change (CONTRIBUTING.md), and in the table of ``docs/upgrading.md``;
``tests/test_whats_new.py`` holds both to commands and pages that exist. Not
in the list: taking other teams' reports (``report --take``), which is for
the one team on a computer that works on TigerHarness itself.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import usage_guard, vendors
from .journal.paths import JournalPaths

log = logging.getLogger("tigerharness.whats_new")

DOCS = "https://github.com/DingyuZhou/TigerHarness/blob/main/docs"
#: What the team was told, in its journal: ``{"told": [ids], "last": [ids]}``,
#: *last* being those of the newest update that offered any, and of earlier
#: ones while no chat has taken the note yet.
RECORD = ".whats-new.json"
#: The note for the board watch, and the watch's folder in the journal
#: (``board_watch.NEWS_NOTE`` and ``STATE_DIR``; a test holds them equal).
NOTE_FOLDER = ".board-watch"
NOTE = "whats-new.json"


@dataclass(frozen=True)
class Thing:
    """One thing to switch on: new since the release *since* (the last one
    without it), what it *gives* in plain words, the *command*, the *page* in
    ``docs/``, and whether a team has it *on* (None: it is not for that
    team)."""

    id: str
    since: str
    name: str
    gives: str
    command: str
    page: str
    on: Callable[[Path], bool | None]


def _workers(team: Path) -> bool | None:
    from . import systemd

    server = vendors.of_drives(team).workers
    if server is None:
        return None
    return bool(server.owned(team, systemd.default_unit_dir()))


def _schedule(team: Path) -> bool:
    from . import schedule

    return bool(schedule.owned_services(team))


def _hours(team: Path) -> bool:
    from . import work_hours

    return bool(work_hours.read(JournalPaths(root=team / "journal")).ranges)


def _parallel(team: Path) -> bool:
    from .journal import board

    return board.read_parallel(JournalPaths(root=team / "journal"))[0] > 1


def _other_ai(team: Path) -> bool | None:
    found = vendors.others(team)
    return None if isinstance(found, vendors.NoTool) else bool(found)


def _model(team: Path) -> bool:
    from . import persona_model
    from .init import list_personas_in_team

    return any(persona_model.named(team, name)
               for name in list_personas_in_team(team))


THINGS = (
    Thing("workers", "0.7.0", "Workers",
          "You open a chat in the app on your phone, and it does one task "
          "from the list after another while you can watch. Advised if you "
          "use the app. With no such chat open, tasks are worked as they "
          "are now.",
          "tigerharness worker install",
          "remote-control.md#from-drives-to-workers", _workers),
    Thing("schedule", "0.7.0", "Tasks that repeat",
          "The same task goes on the list by itself every day, week or "
          "month.",
          'tigerharness schedule add weekly-tidy --when "Mon 09:00" '
          '--persona <Name> --brief tidy.md',
          "journal.md#tasks-that-repeat", _schedule),
    Thing("hours", "0.7.0", "Work hours",
          "The team works by itself only at the hours you choose, such as at "
          "night.",
          "tigerharness journal hours 22:00-07:00",
          "drive-timer.md#work-hours", _hours),
    Thing("parallel", "0.7.0", "Several tasks at once",
          "Two or more tasks are worked on side by side. More gets done, and "
          "your plan is used up faster.",
          "tigerharness journal parallel 2",
          "drive-timer.md#several-tasks-at-once", _parallel),
    Thing("other-ai", "0.8.0", "A teammate on another company's AI",
          "One teammate works with another AI than the rest, so that a "
          "second AI checks the work. It needs a paid plan there too. The "
          "command shows who uses which AI now; the page has the steps.",
          "tigerharness vendor team",
          "drive-timer.md#a-teammate-on-another-vendor", _other_ai),
    Thing("model", "0.8.0", "A model for one teammate",
          "One teammate always uses the AI model you name: a smaller one for "
          "simple work, say. The command shows who uses which now; the page "
          "has the line to write.",
          "tigerharness vendor team",
          "native-personas.md#which-model-a-persona-uses", _model),
)


def _state(thing: Thing, team: Path) -> bool | None:
    """Has *team* the *thing* on? None: not for this team, or not known."""
    try:
        return thing.on(team)
    except Exception as exc:  # what is new must never fail an update
        log.warning("whats-new: cannot tell whether %s has \"%s\" on, so it "
                    "is not offered now: %s: %s", team, thing.name,
                    type(exc).__name__, exc)
        return None


def _read(team: Path) -> tuple[set[str], set[str]]:
    """The ids told so far, and those of the last update; none when the
    record is not there or holds anything else (told once more, then)."""
    path = team / "journal" / RECORD
    try:
        data = usage_guard._json_object(usage_guard._read_small(path))
        return ({str(i) for i in data["told"]}, {str(i) for i in data["last"]})
    except FileNotFoundError:
        pass
    except (OSError, usage_guard.LineError, ValueError, TypeError, KeyError,
            RecursionError) as exc:
        log.warning("whats-new: %s cannot be read, so it counts as empty: "
                    "%s", path, exc)
    return set(), set()


def _write(folder: int, name: str, data: dict[str, object]) -> None:
    usage_guard._replace_in(folder, name, json.dumps(data) + "\n")


def _leave_note(journal: int) -> None:
    """The note for the board watch, in its folder (made if missing)."""
    try:
        os.mkdir(NOTE_FOLDER, dir_fd=journal)
    except FileExistsError:
        pass
    folder = os.open(NOTE_FOLDER, os.O_RDONLY | os.O_DIRECTORY
                     | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=journal)
    try:
        _write(folder, NOTE, {"new": True})
    finally:
        os.close(folder)


def _lines(things: list[Thing]) -> list[str]:
    from .init import _command_prefix

    prefix = _command_prefix()
    return [line for t in things for line in (
        f"  - {t.name} (new since {t.since}). {t.gives}",
        f"      {prefix}{t.command}",
        f"      {DOCS}/{t.page}")]


def tell(team: Path) -> list[str]:
    """What ``init --refresh`` prints at its end: the things *team* does not
    have on and was not told of yet, then nothing more of them. Never
    raises for what it cannot read or write; the log says it."""
    if not (team / "journal").is_dir():
        return []
    told, last = _read(team)
    states = {t.id: _state(t, team) for t in THINGS if t.id not in told}
    known = {i for i, on in states.items() if on is not None}
    new = [t for t in THINGS if states.get(t.id) is False]
    if not known:
        return []
    try:
        journal = usage_guard._journal_folder(
            JournalPaths(root=team / "journal"))
        try:
            # What the last note stands for stays new while no chat took it,
            # and while nothing newer is offered: the chat that took it may
            # not have run the command yet.
            waiting = last if not new or os.path.lexists(
                team / "journal" / NOTE_FOLDER / NOTE) else set()
            # The note first: one that fails is then not recorded as told,
            # and the next refresh tries again.
            if new:
                _leave_note(journal)
            _write(journal, RECORD, {
                "told": sorted(told | known),
                "last": sorted(waiting | {t.id for t in new})})
        finally:
            os.close(journal)
    except OSError as exc:
        log.warning("whats-new: what %s was told cannot be kept, so the next "
                    "refresh may say it again: %s", team, exc)
    if not new:
        return []
    from .init import _command_prefix

    return ["", "New in TigerHarness, and not switched on in this team:",
            *_lines(new),
            "Tell the Operator about these in plain words, and switch on only "
            "what they choose. Run the commands in the team's folder. This is "
            f"said once; `{_command_prefix()}tigerharness whats-new` shows it "
            "again."]


def show(team: Path) -> list[str]:
    """What the command prints."""
    _, last = _read(team)
    states = {t.id: _state(t, team) for t in THINGS}
    off = [t for t in THINGS if states[t.id] is False]
    new = [t for t in off if t.id in last]
    rest = [t for t in off if t.id not in last]
    on = [t.name for t in THINGS if states[t.id]]
    out: list[str] = []
    if new:
        out += ["New with the last update, and not switched on:", *_lines(new)]
    if rest:
        out += ["Also there, and not switched on:", *_lines(rest)]
    if on:
        out.append(f"On already: {', '.join(on)}.")
    if off:
        out.append("Switch on only what the Operator chooses. Run the "
                   "commands in the team's folder.")
    return out or ["Nothing here is for this team."]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tigerharness whats-new",
        description="What this version of tigerharness can do for the team "
                    "once somebody switches it on: what the team does not "
                    "use yet, what each thing gives, its command and its "
                    "page. Changes nothing.")
    parser.add_argument("--team-dir", type=Path, default=Path("."),
                        help="the team's folder (default: the current one)")
    team = parser.parse_args(argv).team_dir.resolve()
    if not (team / "configs" / "personas.yaml").is_file():
        print(f"tigerharness whats-new: {team} is not a team's folder (no "
              f"configs/personas.yaml). Go to it, or name it with "
              f"--team-dir.", file=sys.stderr)
        return 1
    print("\n".join(show(team)))
    return 0
