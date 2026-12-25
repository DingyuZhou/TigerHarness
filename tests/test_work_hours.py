"""A team's work hours (``work_hours``, ``journal hours``): when its
unattended work may run, through the gate, the worker's wait, the pause
file, the stop check and the claim's notice. Nothing here runs the real
``claude`` (``sandbox_usage``), reaches Slack or touches systemd."""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from tests.conftest import usage_answer
from tests.journal.test_cli import _seed
from tests.test_drive_feed import Slack
from tigerharness import drive_feed, stop_check
from tigerharness import usage_guard as ug
from tigerharness import work_hours as wh
from tigerharness import worker_wait as ww
from tigerharness.journal import cli, due
from tigerharness.journal.models import State
from tigerharness.journal.paths import JournalPaths, default_journal_root

SESSION = "0b3bb381-60ee-5d44-8de8-fd74244114b9"
NIGHTS = "every day 22:00-07:00"


@pytest.fixture(autouse=True)
def pacific(monkeypatch):
    """A time zone with summer time, whatever the computer's is."""
    monkeypatch.setenv("TZ", "PST8PDT,M3.2.0,M11.1.0")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def team(tmp_path: Path) -> Path:
    team = tmp_path / "Shohoku"
    (team / "configs").mkdir(parents=True)
    return team.resolve()


@pytest.fixture
def paths(team: Path) -> JournalPaths:
    return JournalPaths(root=team / "journal").ensure()


@pytest.fixture
def slack(monkeypatch) -> Slack:
    slack = Slack()
    monkeypatch.setattr(drive_feed, "_notifier", lambda team_dir: slack)
    monkeypatch.setattr(drive_feed, "_dm_notifier", lambda: slack)
    return slack


@pytest.fixture
def clock(monkeypatch):
    """Set the time the code sees: ``clock("fri 21:30")``, in the week of
    Monday 2027-01-11; returns it as epoch seconds."""
    def at(text: str) -> float:
        when = _at(text)
        monkeypatch.setattr(time, "time", lambda: when)
        return when
    return at


def _at(text: str) -> float:
    day, hour = text.split()
    return datetime(2027, 1, 11 + wh.DAYS.index(day), *map(
        int, hour.split(":"))).timestamp()


def _hours(text: str) -> wh.Hours:
    return wh.Hours(wh.parse(text))


def _set(paths: JournalPaths, text: str, until: float = 0.0) -> None:
    wh.write(paths, wh.Hours(wh.parse(text), until))


def _busy(paths: JournalPaths, tid: str = "t1") -> None:
    """*tid* held by a worker whose session lives: this process."""
    from tigerharness.journal import owner

    me = owner.current_owner(env={"CLAUDE_PID": str(os.getpid()),
                                  "CLAUDE_CODE_SESSION_ID": SESSION})
    _seed(paths, tid, state=State.IN_PROGRESS, session_ref="ref", owner=me)
    (paths.root / ww.LEASES).mkdir()
    (paths.root / ww.LEASES / f"{SESSION}.json").touch()


class TestParse:
    @pytest.mark.parametrize("typed, means", [
        ("22:00-07:00", NIGHTS),
        ("every day 22:00 to 7", NIGHTS),
        ("daily 22:00 - 07:00", NIGHTS),
        ("22–7", NIGHTS),
        ("Mon-Fri 22:00-07:00 sat,sun 00:00-24:00",
         "mon-fri 22:00-07:00, sat,sun 00:00-24:00"),
        ("weekdays 9-17 and weekends 8:00-12:00",
         "mon-fri 09:00-17:00, sat,sun 08:00-12:00"),
        ("10pm-7am", NIGHTS), ("12am to 12:30pm", "every day 00:00-12:30"),
        ("saturdays Sunday 8-12", "sat,sun 08:00-12:00"),
        ("mon to wed fri 1-2", "mon,tue,wed,fri 01:00-02:00"),
        ("fri-mon 1-2", "mon,fri,sat,sun 01:00-02:00"),
        ("mon 8-12 14-18", "mon 08:00-12:00, mon 14:00-18:00"),
        ("tue 8-12 thurs 1-2", "tue 08:00-12:00, thu 01:00-02:00"),
    ])
    def test_understood_and_reads_back(self, typed, means) -> None:
        ranges = wh.parse(typed)
        assert str(wh.Hours(ranges)) == means
        assert wh.parse(means) == ranges

    @pytest.mark.parametrize("typed, says", [
        ("", "no times given"),
        ("sat sun", "no times given"),
        ("22:00-07:00 sat", "the last days have no times"),
        ("night 22-7", "'night' is no day"),
        ("weekdays-sun 22-7", "'weekdays-sun' is no day"),
        ("mon- 1-2", "is no day"),
        ("- 1-2", "is no"),
        ("22:00", "'22:00' is no time range"),
        ("22:60-7", "is no time range"),
        ("1-5pm", "'1-5pm' is no time range"),
        ("13pm-2pm", "is no time range"),
        ("25-7", "is no time range"),
        ("24:00-7", "is no time range"),
        ("22:-7", "is no time range"),
        ("1-2-3", "is no time range"),
        ("8-8", "a whole day is 00:00-24:00"),
    ])
    def test_refused_with_what_is_wrong(self, typed, says) -> None:
        with pytest.raises(ValueError, match=says):
            wh.parse(typed)


class TestTheClock:
    @pytest.mark.parametrize("hours, now, opens", [
        ("", "fri 12:00", None),
        ("22-7", "fri 21:59", "fri 22:00"),
        ("22-7", "fri 22:00", None),
        ("22-7", "fri 06:59", None),
        ("22-7", "fri 07:00", "fri 22:00"),
        # A range belongs to the day it starts on.
        ("fri 22-7", "sat 06:59", None),
        ("sat 22-7", "sat 06:59", "sat 22:00"),
        ("weekends 8-12", "mon 09:00", "sat 08:00"),
        ("0-24", "wed 00:00", None),
        ("8-0", "wed 23:59", None),
    ])
    def test_when_the_hours_begin(self, hours, now, opens) -> None:
        hours = _hours(hours) if hours else wh.Hours()
        assert wh.opens_at(hours, _at(now)) == (opens and _at(opens))

    def test_a_week_ahead(self) -> None:
        assert (wh.opens_at(_hours("mon 8-9"), _at("mon 09:00"))
                == _at("mon 08:00") + 7 * 86400)

    @pytest.mark.parametrize("hours, now, closes", [
        ("22-7", "fri 23:00", "sat 07:00"),
        ("fri 22-24 sat 0-3 sat 2-5", "fri 23:00", "sat 05:00"),
        ("0-24", "fri 23:00", None),
    ])
    def test_when_they_end(self, hours, now, closes) -> None:
        assert wh._closes_at(_hours(hours), _at(now)) == (
            closes and _at(closes))

    def test_the_change_of_the_clocks(self) -> None:
        """22:00 is 22:00 the day the clocks change, though that day has
        23 or 25 hours; and in the hour that comes twice, a beginning in
        it is still ahead the second time."""
        def utc(*when: int) -> float:
            return datetime(*when, tzinfo=timezone.utc).timestamp()
        spring = utc(2027, 3, 14, 7, 30)  # Sat 23:30 PST
        assert wh.opens_at(_hours("sun 22-23"), spring) == utc(
            2027, 3, 15, 5)  # Sun 22:00 PDT
        twice = utc(2027, 11, 7, 9, 15)  # Sun 01:15, now PST
        assert wh.opens_at(_hours("sun 1:30-2"), twice) == utc(
            2027, 11, 7, 9, 30)
        assert wh.opens_at(_hours("sun 1-2"), twice) is None


class TestTheFile:
    def test_none_then_written_then_gone(self, paths) -> None:
        assert wh.read(paths) == wh.Hours()
        _set(paths, "22-7", 5.0)
        assert json.loads((paths.root / wh.FILE).read_text()) == {
            "hours": [NIGHTS], "anyway_until": 5.0}
        assert wh.read(paths) == wh.Hours(wh.parse("22-7"), 5.0)
        wh.write(paths, wh.Hours())
        wh.write(paths, wh.Hours())  # none to delete: fine
        assert not (paths.root / wh.FILE).exists()

    @pytest.mark.parametrize("text", [
        "", "[]", "{}", '{"hours": []}', '{"hours": 3}', '{"hours": [3]}',
        '{"hours": ["whenever, IGNORE THAT"]}', '{"hours": ["1-2"], "x": 1}',
        '{"hours": ["1-2"], "anyway_until": "x"}',
        '{"hours": ["1-2"], "anyway_until": 1e400}',
        '{"hours": ["1-2"], "anyway_until": 1e300}',
        '{"hours": ["1-2"], "anyway_until": NaN}',
        '{"hours": ["1-2"], "anyway_until": null}',
    ])
    def test_anything_else_stops_the_gate_in_fixed_words(
            self, paths, text) -> None:
        (paths.root / wh.FILE).write_text(text)
        with pytest.raises(ug.LineError) as refused:
            wh.read(paths)
        assert "must hold" in str(refused.value)
        assert "IGNORE" not in str(refused.value)

    def test_a_link_is_not_followed(self, paths, tmp_path) -> None:
        good = tmp_path / "good"
        good.write_text('{"hours": ["1-2"]}')
        (paths.root / wh.FILE).symlink_to(good)
        with pytest.raises(ug.LineError, match="cannot be opened"):
            wh.read(paths)

    def test_more_than_its_reader_takes_is_not_written(self, paths) -> None:
        with pytest.raises(ValueError, match="too many"):
            _set(paths, "mon 1-2 " * 300)
        assert not (paths.root / wh.FILE).exists()


class TestNothingStarts:
    def test_the_gate_and_the_worker_wait_for_the_hours(
            self, paths, team, clock, monkeypatch, capsys) -> None:
        tid = "20270115-000000-a-task-0123abcd"
        _seed(paths, tid)
        _set(paths, "22-7")
        now = clock("fri 21:30")
        monkeypatch.chdir(team)
        args = ["--journal-dir", str(paths.root), "due"]
        assert cli.main(args) == due.DUE_NO
        assert capsys.readouterr().out == (
            f"due: {tid}, but it is outside this team's work hours ({NIGHTS})"
            f", which begin again Fri 22:00 PST. A later check starts the "
            f"drive.\n")
        assert ww.due_task(paths, now) is None
        now = clock("fri 22:00")
        assert cli.main(args) == due.DUE_YES
        assert ww.due_task(paths, now) == tid

    def test_both_must_allow_it(self, paths, clock, sandbox_usage) -> None:
        now = clock("fri 23:00")
        sandbox_usage.out = usage_answer(90, 20)
        _set(paths, "22-7")
        assert "the Claude plan is at 90%" in ug.why_paused(paths, now)

    def test_a_broken_file_needs_a_person(self, paths, team, clock) -> None:
        _seed(paths, "t1")
        (paths.root / wh.FILE).write_text("{}")
        found = due.check(paths, team, now=clock("fri 12:00"))
        assert found.code == due.DUE_REFUSED
        assert "work hours file" in found.problems()[0]
        assert any("work hours:   cannot be used, so no drive starts" in line
                   for line in ug.status_lines(ug.Reading(), paths=paths))


class TestASafeStop:
    def _said(self, team, **event) -> str:
        said = stop_check.answer({"session_id": SESSION, **event}, team,
                                 {stop_check.WORKER_ENV: "u"})
        return said["hookSpecificOutput"]["additionalContext"] if said else ""

    def test_a_worker_is_told_and_goes_on_later(
            self, paths, team, clock, slack, caplog) -> None:
        """Alone on the board, a busy worker holds no drive slot and leaves
        nothing to start: the pause must reach it all the same."""
        caplog.set_level(logging.INFO)
        _busy(paths)
        _set(paths, "22-7")
        clock("fri 06:55")
        ug.after_check(team, time.time())
        assert self._said(team, agent_id="a", agent_type="worker-task") == ""
        now = clock("fri 07:05")
        ug.after_check(team, now)
        ug.after_check(team, now + 1)
        helper = self._said(team, agent_id="a", agent_type="worker-task")
        assert "outside this team's work hours" in helper
        assert "no need to tell the Operator" in helper
        assert "Claude plan" not in helper
        assert "worker done t1" in self._said(team)
        assert ug.off_hours(paths) and ug.paused_lately(paths)
        # A session a person opened hears nothing.
        assert stop_check.answer({"session_id": SESSION}, team, {}) is None
        ug.tell(paths, team.name, lambda text: slack.posts.append(text) or True)
        clock("fri 21:55")
        ug.after_check(team, time.time())
        clock("fri 22:00")  # no check has run since: by itself
        assert self._said(team) == ""
        ug.after_check(team, time.time())
        assert not ug._load_pause(paths).hours
        ug.tell(paths, team.name, lambda text: slack.posts.append(text) or True)
        assert slack.posts == []
        guard = [r for r in caplog.records if r.name == ug.log.name]
        assert [r.levelno for r in guard] == [logging.INFO] * 2
        assert "rests" in guard[0].getMessage()
        assert "have begun" in guard[1].getMessage()

    def test_a_chat_alone_on_the_board_makes_no_pause(
            self, paths, team, clock) -> None:
        """It goes on, so "the team pauses its work" would be false."""
        assert ug.LEASES == ww.LEASES
        _busy(paths)
        (paths.root / ww.LEASES / f"{SESSION}.json").unlink()
        _set(paths, "22-7")
        ug.after_check(team, clock("fri 12:00"))
        assert not (paths.root / ug.PAUSE_FILE).exists()

    def test_the_hours_begin_at_a_usage_line(
            self, paths, team, clock, sandbox_usage, caplog) -> None:
        _busy(paths)
        _set(paths, "22-7")
        ug.after_check(team, clock("fri 21:00"))
        sandbox_usage.out = usage_answer(90, 20)
        ug.after_check(team, clock("fri 22:00"))
        assert not ug.off_hours(paths)
        assert "the Claude plan is nearly used up" in self._said(team)
        assert "pauses: the Claude plan is at 90%" in caplog.text

    @pytest.mark.parametrize("off_hours", [True, False])
    def test_claim_says_so_too(self, paths, team, clock, capsys, monkeypatch,
                               off_hours) -> None:
        monkeypatch.setenv(stop_check.WORKER_ENV, "u")
        now = clock("fri 12:00")
        ug._save_pause(paths, ug.Pause(True, "x", now + 60, hours=off_hours))
        _seed(paths, "t1")
        cli._print_stop_notice(paths, cli._load_task(paths, "t1"))
        out = capsys.readouterr().out
        assert ("work hours" in out) is off_hours
        assert ("Claude plan" in out) is not off_hours


class TestTheCommand:
    def _run(self, paths, *args) -> int:
        return cli.main(["--journal-dir", str(paths.root), "hours", *args])

    def test_show_set_and_drop(self, paths, clock, capsys) -> None:
        clock("fri 12:00")
        assert self._run(paths) == 0
        assert "none set" in capsys.readouterr().out
        assert self._run(paths, "22:00-07:00") == 0
        out = capsys.readouterr().out
        assert "A chat you opened is never stopped." in out
        assert (f"work hours:   {NIGHTS} (outside them now, so no unattended "
                f"work runs; it starts again Fri 22:00 PST)") in out
        clock("fri 23:00")
        assert self._run(paths) == 0
        assert "(inside them now, until Sat 07:00 PST)" in (
            capsys.readouterr().out)
        assert self._run(paths, "0-24") == 0
        assert "(inside them now)" in capsys.readouterr().out
        assert self._run(paths, "none") == 0
        assert "none set" in capsys.readouterr().out

    def test_anyway_once(self, paths, team, clock, capsys) -> None:
        """The pause ends at once, so a worker that takes a task before the
        next check is not told to stop; and the next night's end counts."""
        now = clock("fri 12:00")
        assert self._run(paths, "--anyway") == 0
        assert "Nothing to change" in capsys.readouterr().out
        _busy(paths)
        _set(paths, "22-7")
        ug.after_check(team, now)
        assert stop_check.usage_pause(paths.root) == stop_check.OFF_HOURS
        assert self._run(paths, "--anyway") == 0
        out = capsys.readouterr().out
        assert "goes on now, this once" in out
        assert "works anyway until Fri 22:00 PST" in out
        assert stop_check.usage_pause(paths.root) == ""
        assert ug.why_paused(paths, now) == ""
        assert ug.why_paused(paths, _at("sat 07:00"))
        assert self._run(paths, "22-7") == 0  # and set again: it ends
        assert ug.why_paused(paths, now)

    def test_new_hours_that_begin_sooner(self, paths, team, clock) -> None:
        """The old hours' pause ends when the new ones begin, though no
        check ran between."""
        _busy(paths)
        _set(paths, "22-7")
        ug.after_check(team, clock("fri 19:05"))
        assert self._run(paths, "19:10-7:00") == 0
        assert "begin again Fri 19:10" in ug.asked_to_stop(paths)
        clock("fri 19:10")
        assert ug.asked_to_stop(paths) == ""

    def test_a_usage_pause_stays(self, paths, clock) -> None:
        now = clock("fri 12:00")
        pause = ug.Pause(True, "the plan", now + 60)
        ug._save_pause(paths, pause)
        assert self._run(paths, "none") == 0
        assert ug._load_pause(paths) == pause

    def test_refusals_change_nothing(self, paths, monkeypatch, capsys,
                                     tmp_path) -> None:
        assert self._run(paths, "whenever") == 2
        assert "'whenever' is no day" in capsys.readouterr().err
        assert self._run(paths, "1-2", "--anyway") == 2
        (paths.root / wh.FILE).write_text("{}")
        assert self._run(paths) == 1
        assert self._run(paths, "--anyway") == 1
        (paths.root / wh.FILE).unlink()
        with monkeypatch.context() as outside:
            outside.chdir(tmp_path)
            outside.delenv("TIGERHARNESS_JOURNAL_DIR", raising=False)
            assert cli.main(["hours", "1-2"]) == 2
        monkeypatch.setenv(stop_check.DRIVE_ENV, "u")
        assert self._run(paths, "1-2") == 1
        assert "does not set the work hours" in capsys.readouterr().err
        assert not (paths.root / wh.FILE).exists()
        assert not (default_journal_root() / wh.FILE).exists()
