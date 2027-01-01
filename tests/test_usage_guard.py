"""The usage guard (``usage_guard``): drives pause when the Claude plan is
nearly used up, and go on once it is not.

Nothing here runs the real ``claude`` (``sandbox_usage`` in
``tests/conftest.py`` answers for it), reaches Slack or touches systemd."""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from tests.conftest import usage_answer
from tests.journal.test_cli import _note, _seed
from tests.test_drive_feed import Slack
from tigerharness import billing, drive_feed, drive_slots, drive_timer as dt
from tigerharness import stop_check, usage_guard as ug
from tigerharness.journal import cli, due
from tigerharness.journal.models import State, read_status
from tigerharness.journal.paths import JournalPaths
from tigerharness.vendors.claude import limits, worker_wait

NOW = 1_800_000_000.0
#: The line, where no test sets another.
LINE = ug.DEFAULT_LINE
#: Systemd's environment for ``drive-timer report`` after a check.
CHECK = {"SERVICE_RESULT": "exec-condition"}
UNIT = "claude-drive-shohoku@t1.service"


def _iso(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


def _when(at: float) -> str:
    return time.strftime("%a %H:%M %Z", time.localtime(at))


@pytest.mark.parametrize("off", [-0.5, 0, 0.5, 29])
def test_a_reset_is_shown_to_the_nearest_minute(off: float) -> None:
    """Claude Code's reset times are not quite round, and vary."""
    assert ug.Limit("5-hour", 1, NOW + off).resets() == f" (resets {_when(NOW)})"


@pytest.fixture
def team(tmp_path: Path) -> Path:
    team = tmp_path / "Shohoku"
    (team / "configs").mkdir(parents=True)
    return team.resolve()


@pytest.fixture
def paths(team: Path) -> JournalPaths:
    return JournalPaths(root=team / "journal").ensure()


@pytest.fixture(autouse=True)
def dm(monkeypatch: pytest.MonkeyPatch) -> Slack:
    """The Operator's DM, which a team without a log channel uses."""
    dm = Slack()
    monkeypatch.setattr(drive_feed, "_dm_notifier", lambda: dm)
    return dm


@pytest.fixture
def slack(monkeypatch: pytest.MonkeyPatch) -> Slack:
    """The team has a log channel, and this is it."""
    slack = Slack()
    monkeypatch.setattr(drive_feed, "_notifier", lambda team_dir: slack)
    return slack


class Answers:
    """The sandboxed ``claude`` and the clock, set together."""

    def __init__(self, fake) -> None:
        self.fake = fake

    def __call__(self, five_hour=10, weekly=20, resets_at=NOW + 7200) -> None:
        self.fake.error = None
        self.fake.out = usage_answer(
            five_hour, weekly,
            resets_at=None if resets_at is None else _iso(resets_at))

    def fail(self) -> None:
        self.fake.error = FileNotFoundError("gone")


@pytest.fixture
def plan(sandbox_usage) -> Answers:
    return Answers(sandbox_usage)


def _line(text: str) -> None:
    ug.line_file().parent.mkdir(parents=True, exist_ok=True)
    ug.line_file().write_text(text)


# ---------------------------------------------------------------- the line


def test_the_line_is_75_until_somebody_sets_it(sandbox_drive_slots) -> None:
    assert ug.read_line() == (75, False)
    assert ug.write_line(90) == ug.line_file() == (
        sandbox_drive_slots / ".config" / "tigerharness" / "usage-line.json")
    assert ug.read_line() == (90, True)
    assert json.loads(ug.line_file().read_text()) == {"pause_at_percent": 90}


@pytest.mark.parametrize("body", [
    "", "{", "[]", "85", "{}", '{"pause_at_percent": 0}',
    '{"pause_at_percent": 101}', '{"pause_at_percent": "85"}',
    '{"pause_at_percent": 85.5}', '{"pause_at_percent": true}',
    '{"pause_at_percent": 85, "x": 1}',
])
def test_a_line_that_cannot_be_used_is_never_the_default(body: str) -> None:
    _line(body)
    with pytest.raises(ug.LineError, match="drive-timer usage N"):
        ug.read_line()


def test_a_line_that_cannot_be_read() -> None:
    ug.line_file().mkdir(parents=True)
    with pytest.raises(ug.LineError, match="usage-line.json is not a regular"):
        ug.read_line()


@pytest.mark.parametrize("text, line", [("85", 85), (" 90% ", 90), ("1", 1),
                                        ("100", 100)])
def test_a_line_as_typed(text: str, line: int) -> None:
    assert ug.parse_line(text) == line


@pytest.mark.parametrize("text", ["", "x", "0", "101", "-5", "85.5", "%"])
def test_not_a_line(text: str) -> None:
    with pytest.raises(ValueError, match="the line must be"):
        ug.parse_line(text)


# ---------------------------------------------------------------- reading


def test_it_asks_claude_code_and_sends_no_prompt(sandbox_usage) -> None:
    reading = ug.read(NOW)
    [(argv, cwd, request, timeout)] = sandbox_usage.calls
    assert argv == ["/sandbox/bin/claude", "-p", "--input-format", "stream-json",
                    "--output-format", "stream-json", "--verbose",
                    # Nothing planted in the folder it runs in has a part.
                    "--setting-sources", "user", "--strict-mcp-config"]
    assert cwd == ug.usage_file().parent and cwd.is_dir()
    assert request.endswith("\n") and json.loads(request) == {
        "type": "control_request", "request_id": "usage",
        "request": {"subtype": "get_usage", "skip_behaviors": True}}
    assert timeout == 20
    assert reading == ug.last() == ug.Reading(
        tried_at=NOW, read_at=NOW, limits=(
            ug.Limit("5-hour", 10, 4070908800.0),
            ug.Limit("weekly", 20, 4070908800.0)))


def test_the_real_runner(tmp_path: Path) -> None:
    script = "import os, sys; print(os.getcwd(), sys.stdin.read()); sys.exit(3)"
    proc = REAL_RUN([sys.executable, "-c", script], tmp_path, "ask\n", 30)
    assert (proc.stdout, proc.returncode) == (f"{tmp_path} ask\n\n", 3)
    with pytest.raises(subprocess.TimeoutExpired):
        REAL_RUN([sys.executable, "-c", "import time; time.sleep(60)"],
                 tmp_path, "", 0.1)


#: Kept before the fixtures replace them.
REAL_RUN = limits._run_claude
REAL_DM = drive_feed._dm_notifier


def test_a_reading_is_reused_for_a_few_minutes(plan) -> None:
    first = ug.read(NOW)
    plan(50)
    assert ug.read(NOW + 299) == first
    assert len(plan.fake.calls) == 1
    assert ug.read(NOW + 300).limits[0].percent == 50
    assert ug.read(NOW - 1).read_at == NOW - 1  # the clock was set back


def test_a_failure_is_reused_too(plan) -> None:
    """Or a machine with no login would start a ``claude`` per trigger."""
    plan.fail()
    assert ug.read(NOW).error
    ug.read(NOW + 299)
    assert len(plan.fake.calls) == 1


OTHER = [
    '{"type": "system"}', "not json", "[]", "null",
]


def _answer(**response) -> str:
    return json.dumps({"type": "control_response", "response": response})


def _rate(**limits) -> str:
    return _answer(subtype="success", response={"rate_limits": limits})


@pytest.mark.parametrize("out, why", [
    ("", "claude did not answer (exit 0)"),
    ("\n".join(OTHER), "claude did not answer (exit 0)"),
    (_answer(subtype="error", error="Not signed in"), "claude refused: Not signed in"),
    (_answer(subtype="success", response={"rate_limits": None}),
     "claude shows no plan limits for this login"),
    (_rate(other={"utilization": 5}),
     "claude's answer names no 5-hour and no weekly limit"),
    (_rate(five_hour=None, seven_day={"utilization": None}), "names no 5-hour"),
    (_rate(five_hour={"utilization": "91"}, seven_day=91), "names no 5-hour"),
    (_rate(five_hour={"utilization": float("nan")}), "names no 5-hour"),
    (_answer(subtype="success", response={}), "not understood (KeyError"),
    (_answer(subtype="success", response={"rate_limits": [1]}), "not understood"),
    ('{"type": "control_response"}', "not understood"),
    ('{"type": "control_response", "response": 5}', "not understood"),
])
def test_no_reading(sandbox_usage, paths, out: str, why: str) -> None:
    sandbox_usage.out = out
    reading = ug.read(NOW)
    assert why in reading.error and reading.limits == ()
    assert ug.why_paused(paths, NOW) == ""
    assert why in ug.status_lines(ug.last(), NOW)[0]


@pytest.mark.parametrize("error, why", [
    (subprocess.TimeoutExpired("claude", 20), "claude did not answer within 20 s"),
    (PermissionError(13, "no"), "claude could not run ([Errno 13] no)"),
    (RuntimeError("odd"), "not understood (RuntimeError('odd'))"),
])
def test_claude_cannot_be_asked(sandbox_usage, error, why) -> None:
    sandbox_usage.error = error
    assert why in ug.read(NOW).error


def test_no_claude(monkeypatch) -> None:
    monkeypatch.setattr(billing, "_claude_path", lambda: None)
    assert ug.read(NOW).error == "claude is not on PATH"


def test_other_lines_are_passed_over(sandbox_usage) -> None:
    sandbox_usage.out = "\n".join([*OTHER, usage_answer(91)])
    assert ug.read(NOW).limits[0].percent == 91


def test_one_limit_is_enough(sandbox_usage) -> None:
    sandbox_usage.out = _rate(seven_day={"utilization": 91})
    reading = ug.read(NOW)
    assert reading.limits == (ug.Limit("weekly", 91, None),)
    assert "plan usage:   5-hour not told, weekly 91%, read 0 min ago" in (
        ug.status_lines(reading, NOW))


@pytest.mark.parametrize("text, at", [
    ("2026-12-10T08:30:00.498458+00:00", 1796891400.498458),
    ("2026-12-10T08:30:00Z", 1796891400.0),
    ("2026-12-10T08:30:00", 1796891400.0),  # no zone told: UTC
    ("soon", None), (None, None), (1796891400, None),
])
def test_reset_times(text: object, at: float | None) -> None:
    assert limits._epoch(text) == at


@pytest.mark.parametrize("body", [
    "", "{", "[]", "{}", '{"tried_at": "x"}',
    '{"tried_at": 1, "error": "", "read_at": 1, "limits": [1]}',
    '{"tried_at": 1, "error": "", "read_at": 1, "limits": [["weekly", "b", 1]]}',
    '{"tried_at": null, "error": "", "read_at": 1, "limits": []}',
    '{"tried_at": 1, "error": "", "read_at": 1, "limits": [], "failures": null}',
    '{"tried_at": 1, "error": "", "read_at": 1, "limits": [], "failures": Infinity}',
    '{"tried_at": 1, "error": "", "read_at": 1, "limits": [], "failing_since": "x"}',
])
def test_a_damaged_record_is_read_again(sandbox_usage, body: str) -> None:
    ug.usage_file().parent.mkdir(parents=True)
    ug.usage_file().write_text(body)
    assert ug.last() == ug.Reading()
    assert ug.read(NOW).limits and len(sandbox_usage.calls) == 1


def test_a_record_an_earlier_version_left(sandbox_usage) -> None:
    ug.usage_file().parent.mkdir(parents=True)
    ug.usage_file().write_text(json.dumps({
        "tried_at": NOW, "error": "", "read_at": NOW,
        "limits": [["weekly", 91, None]]}))
    assert ug.read(NOW + 1) == ug.Reading(
        tried_at=NOW, read_at=NOW, limits=(ug.Limit("weekly", 91),))
    assert sandbox_usage.calls == []


def test_a_record_that_cannot_be_saved(monkeypatch, plan, paths) -> None:
    def refuse(*a, **k):
        raise OSError("full")

    monkeypatch.setattr(ug.os, "replace", refuse)
    plan(91)
    assert "91%" in ug.why_paused(paths, NOW)


# ---------------------------------------------------------------- pausing


@pytest.mark.parametrize("five_hour, weekly, names", [
    (LINE - 1, LINE - 1, []), (LINE - 0.1, 0, []), (LINE, 0, ["5-hour"]),
    (0, LINE, ["weekly"]),
    (100, 100, ["5-hour", "weekly"]),
])
def test_either_limit_at_the_line_pauses(plan, paths, five_hour, weekly,
                                         names) -> None:
    plan(five_hour, weekly)
    lines = {name: ug.Line(name, LINE, ug.DEFAULT) for name in ug.NAMES}
    assert [w.name for w in ug.read(NOW).over(lines, NOW)] == names
    assert bool(ug.why_paused(paths, NOW)) is bool(names)


def test_why(plan, paths) -> None:
    plan(91, LINE + 0.5)
    when = _when(NOW + 7200)
    assert ug.why_paused(paths, NOW) == (
        f"the Claude plan is at 91% of its 5-hour limit (resets {when}) and "
        f"{LINE + 0.5}% of its weekly limit (resets {when}); drives pause at "
        f"{LINE}% of the 5-hour limit and {LINE}% of the weekly limit")
    ug.write_line(95)
    assert ug.why_paused(paths, NOW) == ""


def test_a_reset_ends_it_even_before_the_next_reading(plan, paths) -> None:
    # Within AT_LINE_S, so that no new reading is asked for.
    plan(91, resets_at=NOW + 25)
    assert ug.why_paused(paths, NOW)
    assert ug.why_paused(paths, NOW + 24)
    assert ug.why_paused(paths, NOW + 25) == ""
    assert len(plan.fake.calls) == 1


#: Lines as a caller that gives them passes them (a helper's reader).
AT = {name: ug.Line(name, LINE, ug.DEFAULT) for name in ug.NAMES}


def test_at_a_line_a_limit_reset_early_shows_within_a_minute(plan) -> None:
    """2026-12-24: the Operator reset the plan's limit early. A reading
    kept five minutes at the line held the helper back that long."""
    plan(91)
    assert ug.read(NOW, lines=AT).over(AT, NOW)
    plan(0, 0)  # reset, long before its time
    assert ug.read(NOW + 30, lines=AT).over(AT, NOW + 30)  # one reading shared
    assert ug.read(NOW + 60, lines=AT).over(AT, NOW + 60) == []  # a minute
    assert len(plan.fake.calls) == 2
    # Below the lines a reading is kept five minutes, as before.
    plan(91)
    assert ug.read(NOW + 60 + ug.FRESH_S - 1, lines=AT).limits[0].percent == 0
    assert len(plan.fake.calls) == 2


def test_at_a_line_a_failed_try_waits_five_minutes_again(plan) -> None:
    """An endpoint that refuses (HTTP 429) is not asked each minute."""
    plan(91)
    ug.read(NOW, lines=AT)
    plan.fail()
    assert ug.read(NOW + 60, lines=AT).over(AT, NOW + 60)  # the last good one
    assert len(plan.fake.calls) == 2
    plan(0, 0)
    assert ug.read(NOW + 60 + ug.FRESH_S - 1, lines=AT).over(AT, NOW)
    assert len(plan.fake.calls) == 2
    assert ug.read(NOW + 60 + ug.FRESH_S, lines=AT).over(AT, NOW) == []
    assert len(plan.fake.calls) == 3


def test_the_gate_asks_no_more_often_at_a_line(plan, paths) -> None:
    """Each worker's wait asks the gate every minute, a team may sit at a
    line for days, and readings refused for an hour let drives start: the
    gate keeps a reading five minutes, at a line too."""
    plan(91)
    assert ug.why_paused(paths, NOW)
    plan(0, 0)
    assert ug.why_paused(paths, NOW + ug.FRESH_S - 1)
    assert len(plan.fake.calls) == 1
    assert ug.why_paused(paths, NOW + ug.FRESH_S) == ""
    assert len(plan.fake.calls) == 2


def test_a_failed_reading_does_not_start_drives_at_once(plan, paths) -> None:
    """The network drops for a minute: the plan is no less used up."""
    plan(91)
    assert ug.why_paused(paths, NOW)
    plan.fail()
    assert ug.why_paused(paths, NOW + 3599)
    assert ug.last().error


def test_failed_readings_do_not_stop_work(plan, paths) -> None:
    plan(91, resets_at=NOW + 99_999)
    assert ug.why_paused(paths, NOW)
    plan.fail()
    assert ug.why_paused(paths, NOW + 3600) == ""
    plan(91, resets_at=None)  # it answers again
    assert ug.why_paused(paths, NOW + 3900)
    plan.fail()
    assert ug.why_paused(paths, NOW + 3899) == ""  # the clock was set back


# ---------------------------------------------------------------- the gate


class TestTheGate:
    def test_no_drive_starts_at_the_line(self, team, paths, plan) -> None:
        _seed(paths, "t1")
        plan(91)
        c = due.check(paths, team, now=NOW)
        assert (c.code, c.actionable) == (due.DUE_NO, ["t1"])
        assert "91% of its 5-hour limit" in c.paused and c.problems() == []

    def test_below_it_one_does(self, team, paths, plan) -> None:
        _seed(paths, "t1")
        plan(LINE - 1)
        c = due.check(paths, team, now=NOW)
        assert (c.code, c.paused) == (due.DUE_YES, "")

    def test_a_failed_reading_stops_nothing(self, team, paths, plan) -> None:
        _seed(paths, "t1")
        plan.fail()
        assert due.check(paths, team, now=NOW).code == due.DUE_YES

    def test_an_idle_queue_asks_nobody(self, team, paths, plan) -> None:
        assert due.check(paths, team, now=NOW).code == due.DUE_NO
        assert plan.fake.calls == []

    def test_a_pause_outlasts_the_wait_for_a_slot(
        self, team, paths, plan, monkeypatch,
    ) -> None:
        _seed(paths, "t1")
        full = drive_slots.Pool(limit=1, from_file=True, held=[drive_slots.Holder(0)])
        monkeypatch.setattr(drive_slots, "peek", lambda: full)
        c = due.check(paths, team, now=NOW)
        assert c.waiting_for_slot
        ug.write_line(1)
        c = due.check(paths, team, now=NOW)
        assert c.paused and not c.waiting_for_slot and c.code == due.DUE_NO

    def test_a_line_that_cannot_be_used_needs_a_person(
        self, team, paths, capsys, monkeypatch,
    ) -> None:
        _seed(paths, "t1")
        _line("[]")
        c = due.check(paths, team, now=NOW)
        assert (c.code, c.paused) == (due.DUE_REFUSED, "")
        [problem] = c.problems()
        assert problem.startswith("work is waiting, but no drive starts: the "
                                  "usage line ")
        key, why = dt._gate_failure(team, "x.service")
        assert key == "gate:usage" and "the usage line" in why

    def test_what_journal_due_says(self, paths, plan, capsys) -> None:
        _seed(paths, "t1")
        plan(91, resets_at=time.time() + 7200)
        main = ["--journal-dir", str(paths.root), "due"]
        assert cli.main(main) == due.DUE_NO
        out = capsys.readouterr().out
        assert out.startswith("due: t1, but the Claude plan is at 91% of its "
                              "5-hour limit (resets ")
        assert out.endswith(f"at {LINE}% of the 5-hour limit. A later check "
                            f"starts the drive.\n")
        assert cli.main([*main, "--format", "json"]) == due.DUE_NO
        data = json.loads(capsys.readouterr().out)
        assert "91%" in data["paused"] and data["usage_error"] is None
        ug.write_line(100)
        assert cli.main([*main, "--format", "json"]) == due.DUE_YES
        assert json.loads(capsys.readouterr().out)["paused"] is None

    def test_it_promises_no_drive_that_something_else_holds_back(
        self, paths, plan, capsys,
    ) -> None:
        _seed(paths, "t1")
        plan(91, resets_at=time.time() + 7200)
        drive_slots.limit_file().parent.mkdir(parents=True, exist_ok=True)
        drive_slots.limit_file().write_text("{")
        assert cli.main(["--journal-dir", str(paths.root), "due"]) == (
            due.DUE_REFUSED)
        out, err = capsys.readouterr()
        assert "work is waiting, but no drive starts: the drive limit" in err
        assert out.startswith("due: t1, but the Claude plan is at 91%")
        assert out.endswith(f"at {LINE}% of the 5-hour limit.\n")


# ---------------------------------------------------------------- the pause


def _report(team: Path, now: float, env: dict = CHECK) -> None:
    """``drive-timer report``, as systemd runs it after a check."""
    assert dt.report(team, env=env, now=now).ok


def _pause(paths: JournalPaths) -> dict:
    return json.loads((paths.root / ug.PAUSE_FILE).read_text())


def _over(paths: JournalPaths) -> bool:
    """Whether a pause is over, and the team knows."""
    pause = _pause(paths)
    return not pause["paused"] and pause["told"] is None


class TestThePause:
    def test_a_pause_from_start_to_end(self, team, paths, plan, slack) -> None:
        _seed(paths, "t1")
        _report(team, NOW)
        assert not (paths.root / ug.PAUSE_FILE).exists()
        plan(91)
        _report(team, NOW + 600)
        assert ug.asked_to_stop(paths, NOW + 600) == ug.why_paused(paths, NOW + 600)
        assert slack.texts[-1] == (
            f"Shohoku pauses its work: the Claude plan is at 91% of its 5-hour "
            f"limit (resets {_when(NOW + 7200)}); drives pause at {LINE}% of "
            f"the 5-hour limit. No "
            f"new drive starts, and a running one stops after the step it is on. "
            f"Work goes on by itself once the plan is below that.")
        for minutes in (20, 30, 40):  # a check every ten: renewed, not retold
            _report(team, NOW + 60 * minutes)
            assert _pause(paths)["until"] == min(
                NOW + 60 * minutes + 3 * 3600, NOW + 7200)
        plan(3, resets_at=NOW + 25200)
        _report(team, NOW + 7200)
        assert ug.asked_to_stop(paths, NOW + 7200) == ""
        assert slack.texts == [slack.texts[0], (
            "Shohoku's work goes on: the Claude plan is at 3% of its 5-hour "
            "limit and 20% of its weekly limit.")]
        assert _over(paths)
        _report(team, NOW + 7800)
        assert len(slack.texts) == 2

    def test_the_checks_log_says_when_work_pauses(
        self, team, paths, plan, slack, caplog,
    ) -> None:
        """At the level units log at, once each."""
        _seed(paths, "t1")
        plan(91)
        _report(team, NOW)
        _report(team, NOW + 600)
        plan(20)
        _report(team, NOW + 1200)
        _report(team, NOW + 1800)
        assert [r.getMessage() for r in caplog.records
                if r.name == ug.log.name and r.levelno >= logging.WARNING] == [
            f"usage guard: Shohoku pauses: the Claude plan is at 91% of its "
            f"5-hour limit (resets {_when(NOW + 7200)}); drives pause at "
            f"{LINE}% of the 5-hour limit",
            "usage guard: Shohoku's pause is over: the Claude plan is at 20% "
            "of its 5-hour limit and 20% of its weekly limit"]

    def test_a_pause_ends_with_the_limit_not_the_next_check(
        self, team, paths, plan,
    ) -> None:
        _seed(paths, "t1")
        plan(91, 88, resets_at=NOW + 300)
        _report(team, NOW)
        assert ug.asked_to_stop(paths, NOW + 299)
        assert ug.asked_to_stop(paths, NOW + 300) == ""

    def test_it_lasts_until_the_last_limit_resets(self, team, paths, plan) -> None:
        _seed(paths, "t1")
        plan.fake.out = _rate(
            five_hour={"utilization": 91, "resets_at": _iso(NOW + 60)},
            seven_day={"utilization": 91, "resets_at": _iso(NOW + 120)})
        _report(team, NOW)
        assert _pause(paths)["until"] == NOW + 120

    def test_when_it_ended_is_kept(self, team, paths, plan) -> None:
        """A drive it stopped may let go of its task a little later."""
        _seed(paths, "t1")
        plan(91)
        _report(team, NOW)
        ug.write_line(95)
        _report(team, NOW + 600)
        assert _over(paths) and _pause(paths)["until"] == NOW + 600
        assert ug.paused_lately(paths, NOW + 600 + 1799)
        assert not ug.paused_lately(paths, NOW + 600 + 1800)
        assert ug.asked_to_stop(paths, NOW + 599) == ""  # the clock set back
        _report(team, NOW + 1200)
        assert _pause(paths)["until"] == NOW + 600

    def test_the_gate_ends_a_pause_that_no_longer_holds(
        self, team, paths, plan, slack, caplog,
    ) -> None:
        """2026-12-30: the lines went from 25 to 75% four minutes after a
        check had paused work. Until the next one the worker's wait named
        the task as due, and the stop check stopped it at its first step,
        four times over."""
        now = time.time()  # the stop check reads the clock itself
        _seed(paths, "20261230-165759-banner-0bca0a3b")
        ug.write_team_lines(paths, {"5-hour": 25, "weekly": 25})
        plan(31, resets_at=now + 7200)
        _report(team, now)
        assert worker_wait.due_task(paths, now) is None
        assert stop_check.usage_pause(paths.root) == stop_check.PLAN
        ug.write_team_lines(paths, {"5-hour": 75, "weekly": 75})
        caplog.clear()
        assert worker_wait.due_task(paths, now) \
            == "20261230-165759-banner-0bca0a3b"
        assert stop_check.usage_pause(paths.root) == ""
        assert ug.asked_to_stop(paths, now) == ""
        # One stopped just before still gets its try back.
        assert ug.paused_lately(paths, now)
        assert [r.getMessage() for r in caplog.records
                if r.name == ug.log.name] == [
            "usage guard: Shohoku's pause is over before the next check: the "
            "Claude plan is at 31% of its 5-hour limit and 20% of its weekly "
            "limit"]
        _report(team, now + 1)  # the team, told of the pause, hears its end
        assert slack.texts[1:] == [
            "Shohoku's work goes on: the Claude plan is at 31% of its 5-hour "
            "limit and 20% of its weekly limit."]
        assert _over(paths)

    def test_the_gate_leaves_a_pause_that_holds(self, team, paths, plan) -> None:
        _seed(paths, "t1")
        plan(91)
        _report(team, NOW)
        before = _pause(paths)
        assert ug.why_paused(paths, NOW + 60)
        assert _pause(paths) == before

    def test_the_gate_ends_one_when_no_reading_counts(
        self, team, paths, plan, caplog,
    ) -> None:
        """Work goes on then, so nothing may stop it either."""
        _seed(paths, "t1")
        plan(91)
        _report(team, NOW)
        plan.fail()
        assert ug.why_paused(paths, NOW + ug.TRUST_S) == ""
        assert ug.asked_to_stop(paths, NOW + ug.TRUST_S) == ""
        assert caplog.messages[-1] == (
            "usage guard: Shohoku's pause is over before the next check: no "
            "reading of the Claude plan counts now")

    def test_a_pause_file_the_gate_cannot_write(
        self, team, paths, plan, monkeypatch, caplog,
    ) -> None:
        """Work starts all the same, and the log says what it will meet."""
        _seed(paths, "t1")
        plan(91)
        _report(team, NOW)
        ug.write_line(95)

        def refuse(*args):
            raise OSError("read-only")

        monkeypatch.setattr(ug, "_save_pause", refuse)
        assert ug.why_paused(paths, NOW + 60) == ""
        assert ug.asked_to_stop(paths, NOW + 60)
        assert caplog.messages[-1] == (
            "usage guard: work may start, but the pause file cannot be "
            "written, so what starts is told to stop until the next check: "
            "read-only")

    def test_one_limit_tells_no_reset(self, team, paths, plan) -> None:
        _seed(paths, "t1")
        plan.fake.out = _rate(
            five_hour={"utilization": 91, "resets_at": _iso(NOW + 60)},
            seven_day={"utilization": 91})
        _report(team, NOW)
        assert _pause(paths)["until"] == NOW + 3 * 3600

    def test_a_limit_that_tells_no_reset(self, team, paths, plan) -> None:
        _seed(paths, "t1")
        plan(91, resets_at=None)
        _report(team, NOW)
        assert _pause(paths)["until"] == NOW + 3 * 3600
        assert "resets" not in _pause(paths)["why"]

    def test_a_left_over_pause_holds_nobody_for_good(
        self, team, paths, plan,
    ) -> None:
        """The timer was stopped during a pause: no check takes it back."""
        _seed(paths, "t1")
        plan(91, resets_at=NOW + 999_999)
        _report(team, NOW)
        for hours in (0, 1, 2):  # an --interval of an hour is heard throughout
            assert ug.asked_to_stop(paths, NOW + 3600 * hours)
        assert ug.asked_to_stop(paths, NOW + 3 * 3600) == ""

    def test_an_idle_team_says_nothing(self, team, paths, plan, slack) -> None:
        plan(91)
        _report(team, NOW)
        assert plan.fake.calls == [] and slack.texts == []
        assert not (paths.root / ug.PAUSE_FILE).exists()

    def test_a_drive_alone_is_work(self, team, paths, plan, slack) -> None:
        """Its task is busy, so nothing is left for the gate to start."""
        plan(91)
        with drive_slots.take(Path("/teams/Other"), UNIT):
            _report(team, NOW)
            assert slack.texts == []
            with drive_slots.take(team, UNIT):
                _report(team, NOW)
        assert len(slack.texts) == 1 and ug.asked_to_stop(paths, NOW)

    def test_a_pause_ends_though_no_work_is_left(
        self, team, paths, plan, slack,
    ) -> None:
        plan(91)
        with drive_slots.take(team, UNIT):
            _report(team, NOW)
        plan(5)
        _report(team, NOW + 600)
        assert "goes on" in slack.texts[1] and not ug.asked_to_stop(paths, NOW + 600)

    def test_only_a_check_decides(self, team, paths, plan, slack) -> None:
        """A drive's own end reads and tells nothing."""
        _seed(paths, "t1")
        plan(91)
        _report(team, NOW, {"SERVICE_RESULT": "success", dt.INSIDE_ENV: UNIT})
        assert not (paths.root / ug.PAUSE_FILE).exists()
        _report(team, NOW)
        slack.posts.clear()
        (paths.root / ug.PAUSE_FILE).write_text(
            json.dumps({**_pause(paths), "told": None}))
        _report(team, NOW, {"SERVICE_RESULT": "success", dt.INSIDE_ENV: UNIT})
        assert slack.texts == []

    def test_a_team_without_a_log_channel_is_told_in_the_dm(
        self, team, paths, plan, dm,
    ) -> None:
        _seed(paths, "t1")
        for now in (NOW, NOW + 600):
            plan(91)
            _report(team, now)
        assert len(dm.texts) == 1 and "pauses its work" in dm.texts[0]
        plan(5)
        _report(team, NOW + 1200)
        assert len(dm.texts) == 2 and "goes on" in dm.texts[1]

    def test_the_dm_is_the_operators(self, team, monkeypatch) -> None:
        monkeypatch.chdir(team)  # where systemd runs the report
        assert REAL_DM() is None
        (team / "configs" / ".env").write_text(
            "SLACK_BOT_TOKEN=xoxb-1\nSLACK_CEO_USER_ID=U0OP\n")
        assert REAL_DM()._creds.target_user_id == "U0OP"

    def test_a_team_without_slack(self, team, paths, plan, monkeypatch) -> None:
        monkeypatch.setattr(drive_feed, "_dm_notifier", lambda: None)
        _seed(paths, "t1")
        plan(91)
        _report(team, NOW)
        assert ug.asked_to_stop(paths, NOW)
        plan(5)
        _report(team, NOW + 600)
        assert _over(paths)

    def test_a_log_channel_spares_the_dm(
        self, team, paths, plan, slack, dm,
    ) -> None:
        _seed(paths, "t1")
        plan(91)
        _report(team, NOW)
        assert slack.texts and not dm.texts

    def test_a_pause_that_comes_to_last_longer_is_told_again(
        self, team, paths, plan, slack,
    ) -> None:
        """(attack 1) The 5-hour limit's line must not stand for days once
        the weekly limit is what work waits for."""
        _seed(paths, "t1")

        def limits(five_hour, weekly, jitter=0.0):
            plan.fake.out = _rate(
                five_hour={"utilization": five_hour,
                           "resets_at": _iso(NOW + 3600 + jitter)},
                seven_day={"utilization": weekly,
                           "resets_at": _iso(NOW + 3 * 86400 + jitter)})

        limits(86, LINE - 1)
        _report(team, NOW)
        limits(88, LINE - 1, jitter=0.7)  # the same reset
        _report(team, NOW + 600)
        assert len(slack.texts) == 1
        limits(88, LINE)
        _report(team, NOW + 1200)
        assert len(slack.texts) == 2
        assert (f"88% of its 5-hour limit (resets {_when(NOW + 3600)}) and "
                f"{LINE}% of its weekly limit (resets {_when(NOW + 3 * 86400)})"
                ) in slack.texts[1]
        for hours in range(2, 48, 3):
            limits(1, LINE + 1)
            _report(team, NOW + hours * 3600)
        assert len(slack.texts) == 2
        plan(1, 1)
        _report(team, NOW + 3 * 86400)
        assert len(slack.texts) == 3 and "goes on" in slack.texts[2]

    def test_a_pause_after_a_stopped_timer_is_told(
        self, team, paths, plan, slack,
    ) -> None:
        """(attack 1) The timer stopped during a pause and came back, a
        week later, in another."""
        _seed(paths, "t1")
        for days in (0, 7):
            plan(91, resets_at=NOW + days * 86400 + 3600)
            _report(team, NOW + days * 86400)
        assert [("pauses" in text) for text in slack.texts] == [True, True]

    def test_a_broken_drive_limit_stops_no_pause(
        self, team, paths, plan,
    ) -> None:
        """(attack 1) Nothing else is due, so the gate skips quietly: the
        running drive must hear of the pause all the same."""
        plan(95)
        with drive_slots.take(team, UNIT):
            drive_slots.limit_file().parent.mkdir(parents=True)
            drive_slots.limit_file().write_text("{oops")
            _report(team, NOW)
        assert ug.asked_to_stop(paths, NOW)

    def test_a_broken_board_setting_stops_no_pause(
        self, team, paths, plan,
    ) -> None:
        (paths.root / "board.json").write_text("{oops")
        plan(95)
        _report(team, NOW)
        assert ug.asked_to_stop(paths, NOW)

    def test_a_pause_never_told_is_over_though_no_work_is_left(
        self, team, paths, plan, slack,
    ) -> None:
        """(attack 2) Slack comes back after the pause: it must not hear
        of one that is over."""
        plan(91)
        slack.down = True
        with drive_slots.take(team, UNIT):
            _report(team, NOW)
        slack.down = False
        plan(5)
        _report(team, NOW + 600)
        assert "pauses" not in "".join(slack.texts) and _over(paths)

    def test_a_line_slack_did_not_take_is_tried_again(
        self, team, paths, plan, slack,
    ) -> None:
        _seed(paths, "t1")
        plan(91)
        slack.down = True
        _report(team, NOW)
        assert ug.asked_to_stop(paths, NOW)
        slack.down = False
        _report(team, NOW + 600)
        assert len(slack.texts) == 1
        plan(5)
        slack.down = True
        _report(team, NOW + 1200)
        _report(team, NOW + 1800)
        assert ug.asked_to_stop(paths, NOW + 1800) == ""
        slack.down = False
        _report(team, NOW + 2400)
        _report(team, NOW + 3000)
        assert len(slack.texts) == 2 and "goes on" in slack.texts[1]

    def test_a_pause_never_told_ends_untold(self, team, paths, plan, slack) -> None:
        _seed(paths, "t1")
        plan(91)
        slack.down = True
        _report(team, NOW)
        slack.down = False
        plan(5)
        _report(team, NOW + 600)
        assert slack.texts == [] and _over(paths)

    def test_a_pause_back_before_its_end_was_told(
        self, team, paths, plan, slack,
    ) -> None:
        """The channel still reads "pauses": that is right again."""
        _seed(paths, "t1")
        plan(91)
        _report(team, NOW)
        plan(5)
        slack.down = True
        _report(team, NOW + 600)
        slack.down = False
        plan(91)
        _report(team, NOW + 1200)
        assert len(slack.texts) == 1 and ug.asked_to_stop(paths, NOW + 1200)

    def test_it_goes_on_when_the_plan_cannot_be_read(
        self, team, paths, plan, slack,
    ) -> None:
        _seed(paths, "t1")
        plan(91, resets_at=NOW + 99_999)
        _report(team, NOW)
        plan.fail()
        _report(team, NOW + 3600)
        assert slack.texts[1] == (
            "Shohoku's pause is over: how far the Claude plan is used cannot "
            "be read, so drives do not pause when it is nearly used up. The "
            "reason: claude could not run (gone).")

    def test_it_goes_on_at_the_reset_itself(
        self, team, paths, plan, slack,
    ) -> None:
        _seed(paths, "t1")
        plan(91, resets_at=NOW + 60)
        _report(team, NOW)
        _report(team, NOW + 60)
        assert slack.texts[1] == ("Shohoku's work goes on: the Claude plan's "
                                  "limit has reset.")

    def test_what_claude_says_cannot_mention_anyone(
        self, team, paths, plan, slack,
    ) -> None:
        _seed(paths, "t1")
        plan(91, resets_at=NOW + 99_999)
        _report(team, NOW)
        plan.fake.out = _answer(subtype="error", error="<!channel>")
        _report(team, NOW + 3600)
        assert "&lt;!channel&gt;" in slack.texts[1]

    def test_a_guard_that_breaks_never_fails_the_check(
        self, team, paths, plan, slack, caplog,
    ) -> None:
        _seed(paths, "t1")
        plan(91)
        _report(team, NOW)
        _line("[]")  # the gate says so, loudly
        _report(team, NOW + 600)
        assert "the usage guard could not run: LineError" in caplog.text
        assert ug.asked_to_stop(paths, NOW + 3 * 3600) == ""  # and it lapses

    @pytest.mark.parametrize("body", [
        "", "{", "[]", "{}", "5", '{"paused": true, "why": "x"}',
        '{"paused": true, "why": "x", "until": "x", "ends": 0, "told": null}',
        '{"paused": true, "why": "x", "until": 1, "ends": 0, "told": []}',
    ])
    def test_a_damaged_pause_file(self, team, paths, plan, slack, body) -> None:
        _seed(paths, "t1")
        (paths.root / ug.PAUSE_FILE).write_text(body)
        assert ug.asked_to_stop(paths, NOW) == ""
        plan(91)
        _report(team, NOW)
        assert len(slack.texts) == 1 and ug.asked_to_stop(paths, NOW)


# ---------------------------------------------------------------- unreadable


WHY = ("how far the Claude plan is used cannot be read, so drives do not pause "
       "when it is nearly used up. The reason: claude could not run (gone).")
CANNOT = f"Shohoku: {WHY}"
CAN = ("Shohoku: how far the Claude plan is used can be read again, so drives "
       "pause when it is nearly used up.")


class TestAPlanThatCannotBeRead:
    """The team hears of it once, and once more when it can be read."""

    @pytest.fixture
    def work(self, paths) -> None:
        _seed(paths, "t1")

    @staticmethod
    def _checks(team: Path, *minutes: int) -> None:
        for minute in minutes:
            _report(team, NOW + 60 * minute)

    def test_from_start_to_end(self, team, paths, plan, slack, work) -> None:
        self._checks(team, 0)
        plan.fail()
        self._checks(team, 10, 20, 30)
        assert slack.texts == []
        self._checks(team, 40)
        assert slack.texts == [CANNOT]
        assert ug.asked_to_stop(paths, NOW + 2400) == ug.why_paused(paths, NOW + 2400) == ""
        self._checks(team, *range(50, 48 * 60, 10))
        assert slack.texts == [CANNOT]
        plan()
        self._checks(team, *range(48 * 60, 50 * 60, 10))
        assert slack.texts == [CANNOT, CAN]
        plan.fail()  # and all over again
        self._checks(team, *range(50 * 60, 52 * 60, 10))
        assert slack.texts == [CANNOT, CAN, CANNOT]

    def test_a_plan_never_read_counts_too(self, team, plan, slack, work) -> None:
        plan.fail()
        self._checks(team, 0, 10, 20)
        assert slack.texts == []
        self._checks(team, 30)
        assert slack.texts == [CANNOT]

    def test_a_few_tries_are_not_a_while(self, team, plan, slack, work) -> None:
        plan.fail()
        self._checks(team, *range(30))
        assert len(plan.fake.calls) == 6 and slack.texts == []

    def test_a_while_is_not_a_few_tries(self, team, plan, slack, work) -> None:
        """Two failures hours apart, on a computer that slept in between;
        and checks that share the second one."""
        plan.fail()
        self._checks(team, 0, 600, 602, 604)
        assert slack.texts == []
        self._checks(team, 610)
        assert slack.texts == [CANNOT]

    def test_a_good_reading_starts_the_count_again(
        self, team, plan, slack, work,
    ) -> None:
        for start in (0, 30, 60):
            plan()
            self._checks(team, start)
            plan.fail()
            self._checks(team, start + 10, start + 20)
        assert slack.texts == []

    def test_a_clock_set_back_starts_it_again(
        self, team, plan, slack, work,
    ) -> None:
        plan.fail()
        self._checks(team, 600, 610, 0, 10, 20)
        assert slack.texts == []
        self._checks(team, 30)
        assert slack.texts == [CANNOT]

    def test_it_changes_the_reason_not_the_news(
        self, team, paths, plan, slack, work,
    ) -> None:
        plan.fail()
        self._checks(team, 0, 10, 20, 30)
        plan.fake.error = subprocess.TimeoutExpired("claude", 20)
        self._checks(team, 40)
        assert slack.texts == [CANNOT]
        assert _pause(paths)["unread"] == "claude did not answer within 20 s"

    def test_a_team_without_a_log_channel_is_told_in_the_dm(
        self, team, plan, dm, work,
    ) -> None:
        plan.fail()
        self._checks(team, 0, 10, 20, 30, 40)
        plan()
        self._checks(team, 50, 60)
        assert dm.texts == [CANNOT, CAN]

    def test_an_idle_team_says_nothing(self, team, paths, plan, slack) -> None:
        plan.fail()
        for minute in (0, 10, 20, 30, 40):  # another team's tries
            ug.read(NOW + 60 * minute)
            self._checks(team, minute)
        assert slack.texts == [] and not (paths.root / ug.PAUSE_FILE).exists()

    def test_an_idle_team_that_was_told_asks_no_more(
        self, team, paths, plan, slack,
    ) -> None:
        """(attack 1) Or an empty board would run a ``claude`` at every
        check, for good if an update took the request away."""
        plan.fail()
        with drive_slots.take(team, UNIT):
            self._checks(team, 0, 10, 20, 30)
        self._checks(team, 40, 50, 60)
        assert len(plan.fake.calls) == 4
        plan()
        self._checks(team, 70)
        assert slack.texts == [CANNOT, "Shohoku's board is empty."]
        _seed(paths, "t1")
        self._checks(team, 80, 90)
        assert slack.texts[2:] == [CAN]

    def test_it_does_not_say_that_work_goes_on(
        self, team, paths, plan, slack, work, monkeypatch,
    ) -> None:
        """(attack 1) With no login, the gate starts no drive either."""
        out = subprocess.CompletedProcess([], 1, '{"loggedIn": false}', "")
        monkeypatch.setattr(billing, "_run_auth_status", lambda *a: out)
        plan.fake.out = _answer(subtype="success", response={"rate_limits": None})
        self._checks(team, 0, 10, 20, 30)
        assert due.check(paths, team, now=NOW + 1800).code == due.DUE_REFUSED
        [text] = slack.texts
        assert "no plan limits" in text and "goes on" not in text

    def test_a_line_slack_did_not_take_is_tried_again(
        self, team, plan, slack, work,
    ) -> None:
        plan.fail()
        slack.down = True
        self._checks(team, 0, 10, 20, 30)
        slack.down = False
        self._checks(team, 40, 50)
        assert slack.texts == [CANNOT]
        plan()
        slack.down = True
        self._checks(team, 60, 70)
        slack.down = False
        self._checks(team, 80, 90)
        assert slack.texts == [CANNOT, CAN]

    def test_one_never_told_is_over_though_no_work_is_left(
        self, team, paths, plan, slack,
    ) -> None:
        plan.fail()
        slack.down = True
        with drive_slots.take(team, UNIT):
            self._checks(team, 0, 10, 20, 30)
        slack.down = False
        plan()
        self._checks(team, 40, 50)
        assert slack.texts == ["Shohoku's board is empty."]

    @pytest.mark.parametrize("idle", [False, True])
    def test_its_end_is_not_told_once_it_is_back(
        self, team, paths, plan, slack, idle,
    ) -> None:
        """Slack was down when it could be read: "cannot" is right again,
        from the first failure on."""
        plan.fail()
        with drive_slots.take(team, UNIT):
            self._checks(team, 0, 10, 20, 30)
            plan()
            slack.down = True
            self._checks(team, 40)
        if not idle:
            _seed(paths, "t1")
        slack.down = False
        plan.fail()
        self._checks(team, 50, 60)
        assert CAN not in slack.texts
        if idle:
            _seed(paths, "t1")
        plan()
        self._checks(team, 70)
        assert slack.texts[0] == CANNOT and slack.texts.count(CAN) == 1

    def test_a_pause_that_stands_comes_first(
        self, team, paths, plan, slack, work, caplog,
    ) -> None:
        """The last good reading still holds drives for an hour: work does
        not go on yet. When it does, one line says both."""
        plan(91, resets_at=NOW + 99_999)
        self._checks(team, 0)
        plan.fail()
        self._checks(team, 10, 20, 30, 40, 50)
        assert len(slack.texts) == 1 and "pauses its work" in slack.texts[0]
        caplog.clear()
        self._checks(team, 60, 70, 80)
        assert slack.texts[1:] == [f"Shohoku's pause is over: {WHY}"]
        over = [m for m in caplog.messages if "pause is over" in m]
        assert len(over) == 1 and over[0].startswith(
            "usage guard: Shohoku's pause is over: how far the Claude plan is "
            "used cannot be read: claude could not run")
        assert _over(paths)
        plan()
        self._checks(team, 90, 100)
        assert slack.texts[2:] == [CAN]

    def test_a_pause_that_ends_unread_is_told_once(
        self, team, paths, plan, slack, work,
    ) -> None:
        """(attack 1) Its limit resets before the plan counts as
        unreadable: "goes on" says why, which is news enough."""
        plan(91, resets_at=NOW + 900)
        self._checks(team, 0)
        plan.fail()
        self._checks(team, 10, 20, 30, 40, 50, 60)
        assert slack.texts[1:] == [f"Shohoku's pause is over: {WHY}"]
        plan()
        self._checks(team, 70, 80)
        assert slack.texts[2:] == [CAN]

    def test_a_pause_that_ends_on_an_old_reading(
        self, team, paths, plan, slack, work,
    ) -> None:
        """The 5-hour limit resets; the weekly one's old reading still
        counts, but the plan cannot be read now, and that is the news."""
        plan.fake.out = _rate(
            five_hour={"utilization": 91, "resets_at": _iso(NOW + 2700)},
            seven_day={"utilization": 20, "resets_at": _iso(NOW + 99_999)})
        self._checks(team, 0)
        plan.fail()
        self._checks(team, 10, 20, 30, 40, 50, 60, 70)
        assert slack.texts[1:] == [f"Shohoku's pause is over: {WHY}"]

    @pytest.mark.parametrize("before", [[], [CANNOT]])
    def test_a_pause_that_ends_in_a_short_failure(
        self, team, paths, plan, slack, work, before,
    ) -> None:
        """The last good reading still counts: nothing to worry anyone,
        though the plan could not be read before the pause."""
        if before:
            plan.fail()
            self._checks(team, -40, -30, -20, -10)
        plan.fake.error = None
        plan.fake.out = _rate(
            five_hour={"utilization": 91, "resets_at": _iso(NOW + 900)},
            seven_day={"utilization": 20, "resets_at": _iso(NOW + 99_999)})
        self._checks(team, 0)
        plan.fail()
        self._checks(team, 20)
        plan(20)
        self._checks(team, 30)
        assert slack.texts[:-2] == before and "pauses" in slack.texts[-2]
        assert slack.texts[-1] == ("Shohoku's work goes on: the Claude plan is "
                                   "at 20% of its weekly limit.")

    def test_a_pause_never_told_leaves_a_short_failure_untold(
        self, team, paths, plan, slack, work,
    ) -> None:
        plan(91, resets_at=NOW + 900)
        slack.down = True
        self._checks(team, 0)
        slack.down = False
        plan.fail()
        self._checks(team, 20)
        assert slack.texts == []

    def test_a_pause_told_late_says_nothing_of_it(
        self, team, paths, plan, slack, work,
    ) -> None:
        plan(91, resets_at=NOW + 99_999)
        slack.down = True
        self._checks(team, 0)
        plan.fail()
        self._checks(team, 10, 20, 30, 40)
        slack.down = False
        self._checks(team, 50, 60, 70)
        assert "pauses its work" in slack.texts[0]
        assert slack.texts[1:] == [f"Shohoku's pause is over: {WHY}"]

    def test_a_pause_tells_that_it_can_be_read(
        self, team, paths, plan, slack, work,
    ) -> None:
        """So the next time that it cannot be read is news again."""
        plan.fail()
        self._checks(team, 0, 10, 20, 30)
        plan(91, resets_at=NOW + 99_999)
        self._checks(team, 40)
        plan.fail()
        self._checks(team, 50, 60, 70, 80, 90, 100, 110)
        assert "pauses its work" in slack.texts[1]
        assert [slack.texts[0], *slack.texts[2:]] == [
            CANNOT, f"Shohoku's pause is over: {WHY}"]

    @pytest.mark.parametrize("percent, says", [
        (91, "pauses its work"), (5, "can be read again")])
    def test_one_line_says_how_the_plan_stands(
        self, team, plan, slack, work, percent, says,
    ) -> None:
        plan.fail()
        self._checks(team, 0, 10, 20, 30)
        plan(percent, resets_at=NOW + 99_999)
        self._checks(team, 40, 50, 60)
        assert len(slack.texts) == 2 and says in slack.texts[1]
        plan(5)
        self._checks(team, 70, 80)
        assert CAN not in slack.texts[2:]

    @pytest.mark.parametrize("reads", [True, False])
    def test_a_pause_on_an_old_reading(
        self, team, plan, slack, work, reads,
    ) -> None:
        """The line was lowered past the last good reading while no new one
        comes: that pauses, and ends when the plan is read or the reading
        is too old."""
        plan(50, resets_at=NOW + 99_999)
        self._checks(team, 0)
        plan.fail()
        self._checks(team, 10, 20, 30, 40)
        ug.write_line(40)
        self._checks(team, 50)
        if reads:
            plan()
        self._checks(team, 60, 70)
        assert slack.texts[0] == CANNOT and "pauses" in slack.texts[1]
        assert ("work goes on: " if reads else WHY) in slack.texts[2]
        plan()
        self._checks(team, 80, 90)
        assert slack.texts[3:] == ([] if reads else [CAN])

    def test_a_pause_file_an_earlier_version_left(
        self, team, paths, plan, slack, work,
    ) -> None:
        old = {"paused": True, "why": "x", "until": NOW + 60, "ends": 0.0,
               "told": 0.0}
        (paths.root / ug.PAUSE_FILE).write_text(json.dumps(old))
        assert ug._load_pause(paths) == ug.Pause(**old)
        self._checks(team, 0, 10)
        assert len(slack.texts) == 1 and "goes on" in slack.texts[0]

    def test_the_reason_cannot_mention_anyone(
        self, team, plan, slack, work,
    ) -> None:
        plan.fake.out = _answer(subtype="error", error="<!channel>")
        self._checks(team, 0, 10, 20, 30)
        assert "&lt;!channel&gt;" in slack.texts[0]


# ---------------------------------------------------------------- a drive


class TestADrive:
    """What a drive hears from the journal's own commands, and what its
    release does."""

    @pytest.fixture(params=[dt.INSIDE_ENV, "TIGERHARNESS_WORKER_UNIT"],
                    ids=["drive", "worker"])
    def drive(self, paths, monkeypatch, request):
        """This session is a drive, in a pause; or a worker (Akagi's
        review of T3, L1: the pause and its give-back read both)."""
        monkeypatch.setenv(request.param, UNIT)
        _seed(paths, "t1")

        def pause(for_s: float = 60) -> None:
            ug._save_pause(paths, ug.Pause(
                paused=True, why="the plan is used up",
                until=time.time() + for_s))
        pause.marker = request.param
        return pause

    def _run(self, paths: JournalPaths, *argv: str) -> None:
        assert cli.main(["--journal-dir", str(paths.root), *argv]) == 0

    def test_it_is_told_to_stop(self, paths, drive, tmp_path, capsys) -> None:
        note = _note(tmp_path)
        step = ("step-done", "--task", "t1", "--step", "s", "--output", str(note))
        self._run(paths, "claim", "t1")
        self._run(paths, *step)
        assert "STOP" not in capsys.readouterr().out
        drive()
        for argv in (("claim", "t1"), step):
            self._run(paths, *argv)
            out = capsys.readouterr().out
            assert ("STOP: the Claude plan is nearly used up, and drives "
                    "pause until it has room again. Finish the step") in out
            assert "the plan is used up" not in out  # fixed words: b8120312
            assert "journal release t1 " in out
        drive(for_s=-1)
        self._run(paths, "claim", "t1")
        assert "STOP" not in capsys.readouterr().out

    def test_a_persons_session_is_not(
        self, paths, drive, monkeypatch, capsys,
    ) -> None:
        drive()
        monkeypatch.delenv(drive.marker)
        self._run(paths, "claim", "t1")
        self._run(paths, "release", "t1")
        assert "STOP" not in capsys.readouterr().out
        assert self._status(paths).max_sessions == 5

    def _status(self, paths: JournalPaths):
        return read_status(paths.status_json("t1"), "t1")

    def test_a_step_finished_after_the_reset_costs_no_claim(
        self, paths, drive,
    ) -> None:
        """(attack 1) Told to stop ten minutes before the reset, it lets go
        a little after it."""
        self._run(paths, "claim", "t1")
        drive(for_s=-1790)
        self._run(paths, "release", "t1")
        assert self._status(paths).max_sessions == 6
        drive(for_s=-1800)
        self._run(paths, "claim", "t1")
        self._run(paths, "release", "t1")
        assert self._status(paths).max_sessions == 6

    def test_its_task_waits_for_the_plan_and_not_for_a_person(
        self, team, paths, drive, plan,
    ) -> None:
        """No pause uses up one of the task's claims, however many."""
        drive()
        for n in range(1, 5):
            self._run(paths, "claim", "t1")
            self._run(paths, "release", "t1", "--next-action", "go on")
            status = self._status(paths)
            assert (status.state, status.session_ref) == (State.IN_PROGRESS, None)
            assert status.max_sessions - status.sessions == 5
            c = due.check(paths, team, now=NOW)
            assert (c.code, c.actionable) == (due.DUE_YES, ["t1"])

    @pytest.mark.parametrize("state, sessions", [
        (State.IN_PROGRESS, 2),  # idle
        (State.IN_PROGRESS, 5),
        (State.BLOCKED, 2),
        (State.BLOCKED, 5),
    ])
    def test_a_release_that_lets_go_of_no_claim_gives_none_back(
        self, paths, drive, state, sessions,
    ) -> None:
        drive()
        _seed(paths, "t1", state=state, sessions=sessions)
        for _ in range(3):
            self._run(paths, "release", "t1")
        status = self._status(paths)
        assert (status.state, status.max_sessions) == (State.IN_PROGRESS, 5)

    def test_the_last_claim_is_given_back_too(self, paths, drive,
                                              capsys) -> None:
        drive()
        _seed(paths, "t1", state=State.IN_PROGRESS, sessions=4)
        self._run(paths, "claim", "t1")
        self._run(paths, "release", "t1")
        assert self._status(paths).max_sessions == 6
        assert "out of tries" not in capsys.readouterr().out

    def test_a_release_of_another_sessions_claim_gives_none_back(
        self, paths, drive, sandbox_proc,
    ) -> None:
        """(random walk) Only a claim this drive lets go of was cut short by
        the pause; one whose session died was not."""
        dead = sandbox_proc.other()
        sandbox_proc.kill(dead.pid)
        drive()
        _seed(paths, "t1", state=State.IN_PROGRESS, sessions=2,
              session_ref="held", owner=dead)
        self._run(paths, "release", "t1")
        assert self._status(paths).max_sessions == 5

    def test_a_task_the_operator_stopped_too_counts_its_claim(
        self, paths, drive,
    ) -> None:
        self._run(paths, "claim", "t1")
        drive()
        self._run(paths, "stop", "t1")
        self._run(paths, "release", "t1")
        status = self._status(paths)
        assert (status.state, status.max_sessions) == (State.PAUSED, 5)

    def test_a_release_that_ends_the_task_stands(self, paths, drive) -> None:
        drive()
        self._run(paths, "claim", "t1")
        self._run(paths, "release", "t1", "--state", "blocked")
        status = self._status(paths)
        assert (status.state, status.max_sessions) == (State.BLOCKED, 5)

    def test_the_operators_stop_still_pauses_it(self, paths, drive) -> None:
        self._run(paths, "claim", "t1")
        drive()
        self._run(paths, "stop", "t1")
        self._run(paths, "release", "t1")
        status = self._status(paths)
        assert (status.state, status.max_sessions) == (State.PAUSED, 5)


# ---------------------------------------------------------------- status, CLI


def test_status_before_any_reading() -> None:
    assert ug.status_lines(ug.last(), NOW) == [
        "plan usage:   not read yet (a check reads it when work is due)",
        f"usage line:   drives pause at {LINE}% (the default; `tigerharness "
        "drive-timer usage N` sets it) for each team without its own "
        "(`tigerharness journal usage`, in a team's folder, shows that team's "
        "lines and whether it pauses)"]


def test_status_after_one(plan) -> None:
    plan(91, 52)
    when = _when(NOW + 7200)
    ug.write_line(90)
    assert ug.status_lines(ug.read(NOW), NOW + 179) == [
        f"plan usage:   5-hour 91% (resets {when}), weekly 52% (resets {when}), "
        f"read 2 min ago",
        "usage line:   drives pause at 90% (set; `tigerharness drive-timer "
        "usage N` sets it) for each team without its own (`tigerharness "
        "journal usage`, in a team's folder, shows that team's lines and "
        "whether it pauses)"]  # no team is named: none is called paused


def test_status_after_a_failure(plan) -> None:
    ug.read(NOW)
    plan.fail()
    lines = ug.status_lines(ug.read(NOW + 7200), NOW + 7260)
    assert lines[0] == ("plan usage:   cannot be read: claude could not run "
                        "(gone) (tried 1 min ago)")
    assert lines[1].startswith("last reading: 5-hour 10% (resets ")
    assert lines[1].endswith(", read 2 h ago")


def test_status_when_a_limit_has_reset_since(plan) -> None:
    """(attack 1) "resets Fri 00:10" would read as a Friday to come."""
    plan(95, 52, resets_at=NOW + 600)
    assert ug.status_lines(ug.read(NOW), NOW + 600)[0] == (
        "plan usage:   5-hour has reset since, weekly has reset since, read "
        "10 min ago")


def test_status_with_a_line_that_cannot_be_used() -> None:
    _line("[]")
    assert ug.status_lines(ug.last(), NOW)[-1].startswith(
        "usage line:   cannot be used, so no drive starts: the usage line ")


@pytest.mark.parametrize("seconds, text", [
    (-5, "0 min ago"), (3599, "59 min ago"), (3600, "1 h ago"),
    (172_799, "47 h ago"), (172_800, "2 days ago"),
])
def test_ago(seconds: float, text: str) -> None:
    assert ug._ago(seconds) == text


def test_drive_timer_status_shows_it(team, tmp_path, plan) -> None:
    unit_dir = tmp_path / "units"
    unit_dir.mkdir()
    (unit_dir / "claude-drive-shohoku.service").write_text(
        f"[Service]\nWorkingDirectory={team}\n")
    result = dt.status(team, unit_dir=unit_dir)
    assert "plan usage:   not read yet" in "\n".join(result.messages)
    assert plan.fake.calls == []  # it only looks
    plan(91)
    ug.read(time.time())
    assert "plan usage:   5-hour 91%" in "\n".join(
        dt.status(team, unit_dir=unit_dir).messages)


class TestTheCommand:
    def test_show(self, plan, capsys) -> None:
        assert dt.main(["usage"]) == 0
        out = capsys.readouterr().out
        assert out.startswith("plan usage:   5-hour 10% (resets ")
        assert f"usage line:   drives pause at {LINE}% (the default;" in out
        assert len(plan.fake.calls) == 1

    @pytest.mark.parametrize("text", ["70", "70%"])
    def test_set(self, capsys, text) -> None:
        assert dt.main(["usage", text]) == 0
        out = capsys.readouterr().out
        assert f"usage line written to {ug.line_file()}" in out
        assert "drives pause at 70% (set;" in out
        assert ug.read_line() == (70, True)

    @pytest.mark.parametrize("text", ["0", "101", "lots", ""])
    def test_not_a_line(self, capsys, text) -> None:
        assert dt.main(["usage", text]) == 2
        assert "error: the line must be" in capsys.readouterr().err
        assert not ug.line_file().exists()

    def test_cannot_be_written(self, capsys) -> None:
        ug.line_file().mkdir(parents=True)
        assert dt.main(["usage", "70"]) == 1
        assert "error: cannot write the usage line" in capsys.readouterr().err

    def test_a_bad_file(self, capsys) -> None:
        _line("[]")
        assert dt.main(["usage"]) == 1
        assert "must hold exactly" in capsys.readouterr().err
        assert dt.main(["usage", "85"]) == 0


# ------------------------------------------------- a team on another vendor


def _tell(paths: JournalPaths, slack: Slack) -> None:
    ug.tell(paths, "Shohoku", lambda text: bool(slack.post_text(
        text, timeout=drive_feed.POST_TIMEOUT_S)))


def _roster(team: Path, vendor: str) -> None:
    (team / "configs" / "personas.yaml").write_text(
        f"default_vendor: {vendor}\npersonas: []\n")


def test_claude_at_its_line_does_not_pause_a_team_on_another_vendor(
        team, paths, plan, slack, made_up_vendor) -> None:
    made_up_vendor(limits=lambda: (ug.Limit("5-hour", 3, NOW + 60),))
    _seed(paths, "t1")
    plan(99)
    assert ug.why_paused(paths, NOW)  # no roster yet: on the default vendor
    _roster(team, "made-up")
    assert ug.why_paused(paths, NOW) == ""
    ug.after_check(team, NOW)
    assert not ug._load_pause(paths).paused
    _tell(paths, slack)
    assert slack.texts == []
    # Each reading in a file of its own; the first keeps its name.
    assert ug.usage_file().name == "plan-usage.json"
    assert ug.last().limits[0].percent == 99
    assert ug.usage_file("made-up").name == "plan-usage-made-up.json"
    assert ug.last(ug.usage_file("made-up")).limits[0].percent == 3


def test_it_pauses_at_its_own_plans_line(team, paths, plan, slack,
                                         made_up_vendor) -> None:
    used = [96.0]
    made_up_vendor(plan="Made", limits=lambda: (ug.Limit("weekly", used[0]),))
    _roster(team, "made-up")
    _seed(paths, "t1")
    why = ("the Made plan is at 96% of its weekly limit; drives pause at 75% "
           "of the weekly limit")
    assert ug.why_paused(paths, NOW) == why
    ug.after_check(team, NOW)
    assert ug.asked_to_stop(paths, NOW) == why
    # The caller's reading is the default vendor's: this team's is shown.
    lines = ug.status_lines(ug.read(NOW), NOW, paths)
    assert lines[0] == ("plan usage:   5-hour not told, weekly 96%, read "
                        "0 min ago")
    assert lines[-1] == f"paused:       {why}"
    _tell(paths, slack)
    used[0] = 5
    ug.after_check(team, NOW + 600)
    _tell(paths, slack)
    assert [t.split(".")[0] for t in slack.texts] == [
        f"Shohoku pauses its work: {why}",
        "Shohoku's work goes on: the Made plan is at 5% of its weekly limit"]
    assert len(plan.fake.calls) == 1  # only our own read


def test_an_answer_not_understood_names_the_vendors_program(
        made_up_vendor) -> None:
    def odd():
        raise KeyError("x")

    made_up_vendor(limits=odd)
    assert ug.read(NOW, vendor="made-up").error == (
        "madeup's answer is not understood (KeyError('x'))")


def test_a_vendor_that_tells_no_limits_never_pauses_and_says_so_once(
        team, paths, plan, slack, made_up_vendor) -> None:
    made_up_vendor()
    _roster(team, "made-up")
    _seed(paths, "t1")
    plan(99)
    says = "Made Up does not say how far its plan is used"
    assert ug.why_paused(paths, NOW) == ""
    assert ug.status_lines(ug.last(), NOW, paths)[0] == (
        f"plan usage:   cannot be read: {says} (tried 0 min ago)")
    for later in (0, 600, 1200):
        ug.after_check(team, NOW + later)
        _tell(paths, slack)
    assert slack.texts == [
        f"Shohoku: how far the Made Up plan is used cannot be read, so "
        f"drives do not pause when it is nearly used up; at most so many "
        f"start in a day instead (`tigerharness drive-timer jobs`). The "
        f"reason: {says}."]
    assert plan.fake.calls == [] and not ug.usage_file("made-up").exists()


def test_a_cap_on_jobs_fills_in_for_missing_limits(team, paths, slack,
                                                   made_up_vendor) -> None:
    from tigerharness.shims import limits as jobs

    vendor = made_up_vendor()
    _roster(team, "made-up")
    _seed(paths, "t1")
    jobs.write_cap(2)
    for ago in (90_000, 3600, 60):  # one is a day old
        assert ug.why_paused(paths, NOW - ago) == ""
        jobs.note(vendor, NOW - ago)
    why = ug.why_paused(paths, NOW)
    assert why.startswith(
        "how far the Made Up plan is used cannot be read, so at most 2 jobs "
        "start in 24 hours on this computer, and 2 did (the next can start ")
    assert ug.why_paused(paths, NOW + 86_400 - 3599) == ""
    # It holds new ones back, and stops none that runs.
    ug.after_check(team, NOW)
    assert ug.asked_to_stop(paths, NOW) == ""
    assert "jobs a day:   2 started in the last 24 hours; at most 2 do" in (
        "\n".join(ug.status_lines(ug.last(), NOW, paths)))
    # A cap that cannot be used starts nothing, and says so.
    jobs.cap_file().write_text('{"jobs_a_day": "many"}')
    with pytest.raises(ug.LineError, match="drive-timer jobs N"):
        ug.why_paused(paths, NOW)
    assert "so no drive starts" in jobs.line(vendor, NOW)


def test_a_capped_vendor_whose_reading_fails_is_held_by_the_cap(
        team, paths, made_up_vendor) -> None:
    from tigerharness.shims import limits as jobs

    told = [(ug.Limit("weekly", 10),)]

    def limits():
        if not told:
            raise ug.NotRead("no network")
        return told[0]

    vendor = made_up_vendor(limits=limits, capped=True)
    _roster(team, "made-up")
    jobs.write_cap(0)
    assert ug.why_paused(paths, NOW) == ""  # it can be read
    told.clear()
    assert ug.why_paused(paths, NOW + 600) == ""  # the last still counts
    why = ug.why_paused(paths, NOW + 2 * ug.TRUST_S)
    assert "at most 0 jobs start in 24 hours" in why and "next" not in why
    # A vendor that did not ask for the cap goes on, as it always did.
    free = made_up_vendor(limits=limits)
    assert ug.why_paused(paths, NOW + 4 * ug.TRUST_S) == ""
    jobs.note(free, NOW)
    assert jobs.starts(vendor.name, NOW) == [] and jobs.line(free, NOW) == ""
