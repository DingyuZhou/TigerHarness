"""Tests for the lead's knock (:mod:`tigerharness.helpers.knock`, ADR
0016): ``helpers status``, the question before an order goes to a named
helper, and the one before the check picks a helper for any order.
"""
from __future__ import annotations

import io
import time

import pytest

from tigerharness.helpers import choose, knock, lead
from tigerharness.helpers.github import (
    ANSWER_HEAD, HEARS_HEAD, HERE_HEAD, HERE_V1_HEAD, MOVED_HEAD, OFF_LINE,
    PING_HEAD, ROLL_CALL, TAKEN_HEAD, Config, SetupError, find_order, mark,
    numbered, numbered_mark, orders_mark,
)
from tigerharness.helpers.helper import REFUSED, Post, standing
from tigerharness.journal import scaffold
from tigerharness.journal.paths import JournalPaths
from tests.fake_github import OPERATOR, TOKEN, Pull
from tests.test_helpers_choose import (  # noqa: F401 - the fixtures
    ACCOUNTS, ISSUE, ROLL, RUKAWA, SAI, at, change, check, for_any, given,
    lead_says, path, sent_to, stamp, state, take,
)
from tests.test_helpers_lead import (  # noqa: F401 - the fixtures
    Board, Slack, ck, fake, order_file, root, status_of, task, team,
)

LATE = -16 * 60  # minutes: the evening before
DAY = 24 * 3600


def here(fake, name="Sai", minutes=LATE, line="waiting", answer=0,
         head=HERE_HEAD, hears=True, day="2026-12-17"):
    """*name*'s line in the roll call, written at *minutes*."""
    if ROLL not in fake.issues:
        fake.issue(ROLL, OPERATOR[0], f"{ROLL_CALL}\nWho is around.")
    body = f"{mark(head, name)}\n{line} · {day}"
    if hears:
        body += "\n" + mark(HEARS_HEAD, name)
    if answer:
        body += "\n" + numbered_mark(ANSWER_HEAD, name, answer)
    issue = fake.issues[ROLL]
    places = [i for i, (a, _b) in enumerate(issue.comments)
              if a == ACCOUNTS[name]]
    if places:
        issue.comments[places[0]] = (ACCOUNTS[name], body)
        place = places[0] + 1
    else:
        fake.comment(ROLL, ACCOUNTS[name], body)
        place = len(issue.comments)
    fake.edited[ROLL, place] = stamp(minutes)


def asked(fake, name="Sai"):
    return numbered(fake.issues[ROLL].body, PING_HEAD, name)


def knows_the_roll(root):
    lead.write_state(root, {"sent": {}, "reviewed": [],
                            "roll": {"issue": ROLL}})


def run(fake, path, *argv, minutes=0.0, naps=None, then=None, board=None):
    """A command at *minutes*; *then* runs at each nap, with how many
    there were."""
    naps = [] if naps is None else naps

    def sleep(seconds):
        naps.append(seconds)
        if then:
            then(len(naps))
    out = io.StringIO()
    code = lead.main(["--config", str(path), *argv], out=out, api=fake.url,
                     token=lambda: TOKEN, journal=board or Board(),
                     notify=Slack(),
                     clock=lambda: at(minutes + sum(naps) / 60), sleep=sleep)
    return code, out.getvalue()


def send(fake, path, task, tmp_path, *more, **kw):
    return run(fake, path, "send", task, "--to", "Sai", "--order",
               str(order_file(tmp_path)), "--title", "T", *more, **kw)


#: Under the line of a helper from before it said what it runs.
SILENT = ("  Sai does not say which version it runs: it is from before "
          "2026-12-30, or its next line in the roll call will say. If it "
          "stays so, update it: docs/add-a-computer.md, \"To bring it up to "
          "date\".")


class TestStatus:
    def test_it_shows_what_is_known_and_asks_nobody(self, fake, path, root):
        here(fake)
        knows_the_roll(root)
        code, out = run(fake, path, "status")
        assert code == 0 and out.splitlines() == [
            "Sai: last seen 16 hour(s) ago, waiting. Whether it is on now is "
            "not known: --ask asks it.", SILENT,
            "Rukawa: never seen in the roll call."]
        assert not any(c.startswith(("PATCH", "POST")) for c in fake.calls)

    def test_one_that_answers_is_on(self, fake, path, root):
        here(fake)
        knows_the_roll(root)
        naps = []
        code, out = run(fake, path, "status", "sai", "--ask", naps=naps)
        assert code == 0 and naps == []  # no terminal kept waiting
        assert out.splitlines() == [
            "Sai: last seen 16 hour(s) ago, waiting. Asked less than a "
            "minute ago, no answer yet: one takes up to 7 minutes.", SILENT,
            "Asked Sai. One whose computer is on now answers within 7 "
            "minutes: `tigerharness helpers status` shows it then."]
        # A helper from before looks each minute, one of today each five.
        here(fake, minutes=5.5, answer=asked(fake))
        code, out = run(fake, path, "status", "Sai", minutes=6)
        assert out == ("Sai: last seen less than a minute ago, waiting. On.\n"
                       f"{SILENT}\n")
        # The issue is a roll call still, for helpers of every version.
        assert fake.issues[ROLL].body.startswith(ROLL_CALL + "\n")
        # Asked again at once, it is asked anew.
        assert asked(fake) == 1
        run(fake, path, "status", "Sai", "--ask", minutes=6)
        assert asked(fake) == 2

    def test_one_that_does_not_is_asleep_or_off(self, fake, path, root):
        here(fake)
        knows_the_roll(root)
        run(fake, path, "status", "Sai", "--ask")
        assert "no answer yet" in run(fake, path, "status", "Sai",
                                      minutes=6.9)[1]
        code, out = run(fake, path, "status", "Sai", minutes=7)
        assert code == 0 and out == (
            "Sai: last seen 16 hour(s) ago, waiting. No answer in 7 "
            "minute(s): its computer is asleep or off, or its helper session "
            f"ended.\n{SILENT}\n")
        # The knock stays for when it wakes: no new one, and shown since.
        code, out = run(fake, path, "status", minutes=60)
        assert "No answer in 60 minute(s)" in out
        run(fake, path, "status", "--ask", minutes=60)
        assert asked(fake) == 1
        # Awake, its answer shows.
        here(fake, minutes=70, answer=1)
        assert "ago, waiting. On." in run(fake, path, "status",
                                          minutes=72)[1]

    @pytest.mark.parametrize("kw,words", [
        ({"hears": False}, "too old to answer"),
        ({"line": OFF_LINE}, "Sai: off, it said so 16 hour(s) ago."),
        ({"head": HERE_V1_HEAD, "line": "on #7"},
         "On Linux it cannot answer while it works."),
        ({"line": "on #7", "minutes": -5}, "5 minute(s) ago, on #7. On."),
    ])
    def test_the_other_states(self, fake, path, root, kw, words):
        here(fake, **kw)
        if "head" in kw:  # a knock from before it took the order
            fake.issues[ROLL].body += "\n" + numbered_mark(PING_HEAD, "Sai",
                                                           1)
        knows_the_roll(root)
        assert words in run(fake, path, "status", "Sai")[1]
        if "minutes" not in kw:
            before = asked(fake)
            out = run(fake, path, "status", "Sai", "--ask")[1]
            assert asked(fake) == before and "Asked" not in out

    def test_outside_its_hours_it_is_not_asked(self, fake, path, root):
        here(fake)
        fake.issues[ROLL].body += "\n" + numbered_mark(PING_HEAD, "Sai", 1)
        knows_the_roll(root)
        assert lead.main(["--config", str(path), "hours", "Sai", "--zone",
                          "UTC", "--hours", "fri 09:00-10:00"],
                         out=io.StringIO()) == 0
        code, out = run(fake, path, "status", "Sai", "--ask")
        assert "Outside its hours" in out and "Asked" not in out

    def test_asked_a_moment_ago_by_another_command(self, fake, path, root):
        here(fake)
        fake.issues[ROLL].body += "\n" + numbered_mark(PING_HEAD, "Sai", 4)
        knows_the_roll(root)
        assert "Asked less than a minute" in run(fake, path, "status", "Sai")[1]
        assert state(root)["roll"]["knocks"] == {
            "Sai": {"n": 4, "at": stamp(0)}}

    def test_a_line_written_since_the_knock_is_an_answer(self, fake, path,
                                                         root):
        """An order taken meanwhile, say."""
        here(fake)
        knows_the_roll(root)
        run(fake, path, "status", "Sai", "--ask")
        here(fake, minutes=10, line="on #7")
        assert "on #7. On." in run(fake, path, "status", "Sai",
                                   minutes=20)[1]

    def test_a_time_of_another_shape_is_left_out(self, fake, path, root):
        here(fake)
        fake.edited[ROLL, 1] = "yesterday"
        knows_the_roll(root)
        assert "last seen on 2026-12-17, UTC, waiting." in run(
            fake, path, "status", "Sai")[1]

    def test_nothing_to_show(self, fake, path, root, tmp_path):
        code, out = run(fake, path, "status")
        assert code == REFUSED and "no roll call yet" in out
        code, out = run(fake, path, "status", "Kim")
        assert code == REFUSED and "No helper 'Kim'" in out
        empty = tmp_path / "empty.json"
        lead.write_lead(empty, lead.LeadConfig("owner/project", str(root)))
        code, out = run(fake, empty, "status")
        assert code == REFUSED and "No helper is in the list." in out

    def test_an_unread_roll_call_is_unknown(self, fake, path, root):
        here(fake)
        knows_the_roll(root)
        fake.fail_on[f"GET /repos/owner/project/issues/{ROLL}"] = ["500"]
        code, out = run(fake, path, "status")
        assert code == lead.UNKNOWN and "unknown" in out

    def test_a_line_with_no_time_shows_its_day(self):
        assert knock._when(None, {"day": "2026-12-16"}) == (
            "on 2026-12-16, UTC")


class TestSendAsks:
    def test_a_silent_helper_gets_nothing(self, fake, path, root, task,
                                          tmp_path):
        here(fake)
        knows_the_roll(root)
        board = Board()
        code, out = send(fake, path, task, tmp_path, board=board)
        assert code == REFUSED and "Sai does not answer: its computer is " \
            "asleep or off" in out and "--anyway" in out
        assert board.calls == [] and ISSUE not in fake.issues
        assert status_of(root, task) != "paused"
        # The next time it waits for the same knock, as the computer may
        # have woken just now; and it is sent all the same when asked to.
        naps = []
        assert send(fake, path, task, tmp_path, minutes=600,
                    naps=naps)[0] == REFUSED and sum(naps) == knock.ANSWER_S
        assert asked(fake) == 1
        code, out = send(fake, path, task, tmp_path, "--anyway", minutes=30)
        assert code == 0 and out.startswith(f"Sent: issue #{ISSUE}")

    def test_one_that_answers_gets_it(self, fake, path, root, task,
                                      tmp_path):
        here(fake)
        knows_the_roll(root)
        code, out = send(fake, path, task, tmp_path, then=lambda n: here(
            fake, minutes=0.2, answer=1))
        assert code == 0 and "Sent: issue" in out
        assert out.startswith("Asked Sai whether it is there. Waiting for "
                              "its answer, up to 7 minutes ...\n")

    @pytest.mark.parametrize("fails", [1, 13])
    def test_a_failed_look_meanwhile_is_no_answer(self, fake, path, root,
                                                  task, tmp_path, fails):
        """The wait goes on, and the Operator hears nothing of the blip
        (review finding)."""
        here(fake)
        knows_the_roll(root)
        code, out = send(fake, path, task, tmp_path, then=lambda n: (
            fake.fail_on.update({
                f"GET /repos/owner/project/issues/{ROLL}": ["500"] * fails})
            if n == 1 else None))
        assert code == REFUSED and "does not answer" in out
        assert "tell" not in state(root)

    def test_when_the_last_look_fails_it_says_so(self, fake, path, root,
                                                 task, tmp_path):
        here(fake)
        knows_the_roll(root)
        code, out = send(fake, path, task, tmp_path, then=lambda n:
                         fake.fail_on.update({
                             f"GET /repos/owner/project/issues/{ROLL}": [
                                 "500"]}))
        assert code == 0 and "Whether Sai is there is not known" in out

    @pytest.mark.parametrize("kw", [
        {"minutes": -10}, {"hears": False},
        {"head": HERE_V1_HEAD, "line": "on #7"}])
    def test_these_are_not_asked(self, fake, path, root, task, tmp_path, kw):
        here(fake, **kw)
        knows_the_roll(root)
        code, out = send(fake, path, task, tmp_path)
        assert code == 0 and asked(fake) is None

    def test_one_that_said_goodbye(self, fake, path, root, task, tmp_path):
        here(fake, line=OFF_LINE)
        knows_the_roll(root)
        code, out = send(fake, path, task, tmp_path)
        assert code == REFUSED and "Sai is off: it said so 16 hour(s)" in out

    def test_an_unknown_answer_stops_no_order(self, fake, path, root, task,
                                              tmp_path):
        here(fake)
        knows_the_roll(root)
        fake.fail_on[f"GET /repos/owner/project/issues/{ROLL}"] = ["500"]
        assert send(fake, path, task, tmp_path)[0] == 0


class TestCheckAsks:
    def test_it_asks_then_sends_once_it_answers(self, fake, path, root, task,
                                                tmp_path):
        here(fake)
        for_any(fake, path, task, tmp_path)
        assert check(fake, path, root) == [] and asked(fake) == 1
        here(fake, minutes=1, answer=1)
        assert check(fake, path, root, 10)[-1] == sent_to(task, "Sai")

    def test_an_answer_counts_however_late_the_next_check(
            self, fake, path, root, task, tmp_path):
        """A drive timer slower than :data:`knock.FRESH_S` must not ask
        for ever."""
        here(fake)
        for_any(fake, path, task, tmp_path)
        check(fake, path, root)
        here(fake, minutes=1, answer=1)
        assert check(fake, path, root, 120)[-1] == sent_to(task, "Sai")

    @pytest.mark.parametrize("other_took_it", [False, True])
    def test_an_answer_counts_for_one_check(self, fake, path, root, task,
                                            tmp_path, other_took_it):
        """Later the helper is asked again: it may sleep by then (review
        finding)."""
        here(fake)
        if other_took_it:
            here(fake, "Rukawa", minutes=-5)
        for_any(fake, path, task, tmp_path)
        check(fake, path, root)
        here(fake, minutes=1, answer=1)
        check(fake, path, root, 10)
        check(fake, path, root, 20)
        knock_ = state(root)["roll"]["knocks"]["Sai"]
        assert knock_["n"] == 1 and "wanted" not in knock_

    def test_a_silent_one_is_passed_over_and_said(self, fake, path, root,
                                                  task, tmp_path):
        here(fake)
        for_any(fake, path, task, tmp_path)
        check(fake, path, root)
        slack = Slack()
        assert check(fake, path, root, 1, slack=slack) == []  # may answer
        assert check(fake, path, root, 10, slack=slack) == [
            f"task {task}: no helper is free, the lead works it"]
        assert slack.said == [
            f"Task {task} (P2): helper Sai does not answer, so its computer "
            f"is asleep or off; no helper is free for it, so the lead works "
            f"it itself."]
        assert asked(fake) == 1

    def test_one_that_is_there_goes_before_one_that_may_be(
            self, fake, path, root, task, tmp_path):
        here(fake)
        here(fake, "Rukawa", minutes=-5)
        for_any(fake, path, task, tmp_path)
        assert check(fake, path, root)[-1] == sent_to(task, "Rukawa")

    def test_one_that_is_off_is_passed_over(self, fake, path, root, task,
                                            tmp_path):
        here(fake, line=OFF_LINE, minutes=-5)
        here(fake, "Rukawa", minutes=-5)
        for_any(fake, path, task, tmp_path)
        assert check(fake, path, root)[-1] == sent_to(task, "Rukawa")

    def test_a_knock_that_did_not_go_out_is_made_again(
            self, fake, path, root, task, tmp_path):
        """No silence is read from a question the helper never saw."""
        here(fake)
        for_any(fake, path, task, tmp_path)
        fake.fail_on[f"PATCH /repos/owner/project/issues/{ROLL}"] = ["500"]
        assert check(fake, path, root) == [] and asked(fake) is None
        assert check(fake, path, root, 10) == [] and asked(fake) == 2

    def test_knocks_at_others_stay(self, fake, path, root, task, tmp_path):
        here(fake)
        here(fake, "Rukawa")
        for_any(fake, path, task, tmp_path)
        check(fake, path, root)
        assert (asked(fake), asked(fake, "Rukawa")) == (1, 1)

    @pytest.mark.parametrize("knocks", [
        [], {"Sai": {"n": 0, "at": stamp(0)}}, {"Sai": {"n": 1}},
        {"Sai": {"n": 1, "at": stamp(0), "wanted": True}},
        {"S ai": {"n": 1, "at": stamp(0)}}])
    def test_a_record_of_another_shape_is_refused(self, root, knocks):
        lead.write_state(root, {"sent": {}, "reviewed": [],
                                "roll": {"knocks": knocks}})
        with pytest.raises(SetupError, match="roll: knocks"):
            lead.read_state(root)


def test_the_roll_calls_text_reads_as_one():
    assert choose.ROLL_BODY.split("\n")[0] == ROLL_CALL


def moved(fake, minutes, ago, name="Sai", number=ISSUE):
    """*name* answers the lead's newest question at *minutes*: its work
    moved *ago* minutes before."""
    here(fake, name, minutes, f"on #{number}",
         (asked(fake, name) or 0) if ROLL in fake.issues else 0)
    place = next(i for i, (a, _b) in enumerate(fake.issues[ROLL].comments)
                 if a == ACCOUNTS[name])
    account, body = fake.issues[ROLL].comments[place]
    fake.issues[ROLL].comments[place] = (
        account, body + "\n" + numbered_mark(MOVED_HEAD, name, ago))


class TestWorkingStuckOrGone:
    """The three answers while a job is out."""

    @pytest.mark.parametrize("at_,ago,words", [
        (0, 1, "on #51. Working: its work moved in the last 5 minute(s)."),
        (0, 47, "on #51. Stuck: it is on, but its work has not moved for 51 "
                "minutes."),
        (-100, 1, "on #51. Whether it is on now is not known"),
        (2, 28, "on #51. Working: its work moved in the last 30 minute(s)."),
        # Too old an answer says neither: it may have moved since.
        (2, 29, "on #51. Whether its work still moves is not known: 2 "
                "minute(s) ago it had last moved 29 minute(s) before. --ask "
                "asks it."),
        (-16, 11, "on #51. Whether its work still moves is not known: 20 "
                  "minute(s) ago"),
    ])
    def test_status_says_which(self, fake, path, root, at_, ago, words):
        moved(fake, at_, ago)
        knows_the_roll(root)
        assert words in run(fake, path, "status", "Sai", minutes=4)[1]

    def test_gone(self, fake, path, root):
        moved(fake, -40, 1)
        knows_the_roll(root)
        run(fake, path, "status", "Sai", "--ask")
        out = run(fake, path, "status", "Sai", minutes=7)[1]
        assert "No answer in 7 minute(s)" in out
        assert "Its job moves on if it stays so." in out


@pytest.fixture
def taken(fake, path, root, task, tmp_path):
    """An order for any helper, taken by Sai at noon."""
    def make(priority="P2", *also):
        given(fake, path, root, task, tmp_path, priority, *also)
        take(fake)
        moved(fake, 0, 1)
    return make


@pytest.fixture
def named(fake, path, root, task, tmp_path):
    """An order the Operator named Sai for, taken at noon."""
    here(fake, minutes=0)
    knows_the_roll(root)
    assert send(fake, path, task, tmp_path)[0] == 0
    take(fake)
    moved(fake, 0, 1)
    return task


def checks(fake, path, root, upto, every=10, start=10, then=None, **kw):
    """The lead's checks, one each ten minutes; what they did."""
    did = []
    for minutes in range(start, upto + 1, every):
        if then:
            then(minutes)
        did += check(fake, path, root, minutes, **kw)
    return did


class TestAway:
    @pytest.mark.parametrize("took", [1, 6])
    def test_the_check_asks_every_twenty_minutes(self, fake, path, root,
                                                 taken, took):
        """Of a helper that looks each minute or each five; and one that
        answers keeps its job, however long it takes."""
        taken()
        seen = []

        def answers(minutes):
            if (asked(fake) or 0) > len(seen):
                seen.append(minutes)
                moved(fake, minutes - 10 + took, 1)
        assert checks(fake, path, root, 230, then=answers) == []
        assert seen == list(range(30, 231, 20))

    @pytest.mark.parametrize("priority,minutes", [
        ("P0", 30), ("P1", 75), ("P2", 120), ("P3", 240)])
    def test_a_long_absence_moves_the_job(self, fake, path, root, task, taken,
                                          priority, minutes):
        """To the next helper that is there, with where the work so far is;
        no message to the Operator."""
        taken(priority)
        slack, log = Slack(), Slack()
        # First asked at 20 minutes.
        last = 20 + -(-minutes // 10) * 10
        did = checks(fake, path, root, last - 10, slack=slack)
        assert not any("withdrawn" in d for d in did)
        here(fake, "Rukawa", minutes=last - 1)
        c = ck(fake, path, root, now=at(last), slack=slack,
               lead_id=OPERATOR[0], lead_login=OPERATOR[1])
        c.routine = log
        did = lead.check(c)
        why = f"it did not answer for {last - 20} minutes"
        assert did == [f"issue #{ISSUE}: withdrawn from Sai: {why}",
                       sent_to(task, "Rukawa")]
        assert slack.said == [] and "went offline in issue" in log.said[0]
        order = lead_says(fake)[-1]
        assert f"branch helper/issue-51 of {SAI[1]}'s fork" in \
            find_order(order, "Rukawa")
        assert "quiet" not in state(root)  # not barred for a day

    def test_an_hour_costs_nothing(self, fake, path, root, taken):
        """A closed lid for an hour: the job stays (P1, P2, P3)."""
        taken("P1")
        did = checks(fake, path, root, 80)
        moved(fake, 81, 61)
        did += checks(fake, path, root, 100, start=90)
        assert not any("withdrawn" in d for d in did) and "away" not in state(root)["sent"][str(ISSUE)]

    def test_a_sign_of_life_in_the_issue_counts(self, fake, path, root,
                                                taken):
        taken("P1")
        checks(fake, path, root, 80)
        fake.comment(ISSUE, ACCOUNTS["Sai"], "Half done.")
        fake.edited[ISSUE, len(fake.issues[ISSUE].comments)] = stamp(85)
        assert "withdrawn" not in str(checks(fake, path, root, 100,
                                             start=90))

    def test_an_outage_of_the_leads_moves_nothing(self, fake, path, root,
                                                  taken):
        """Its own computer slept: the helper's silence starts over."""
        taken("P1")
        checks(fake, path, root, 30)
        assert "withdrawn" not in str(check(fake, path, root, 500))
        away = state(root)["sent"][str(ISSUE)]["away"]
        assert away["at"] == stamp(500)

    def test_an_unread_roll_call_is_no_silence_and_no_message(
            self, fake, path, root, taken):
        taken("P1")
        checks(fake, path, root, 90)
        slack = Slack()
        fake.fail_on[f"GET /repos/owner/project/issues/{ROLL}"] = ["500"]
        assert check(fake, path, root, 100, slack=slack) == []
        assert slack.said == [] and "tell" not in state(root)
        assert "withdrawn" in str(check(fake, path, root, 110))

    def test_the_lead_works_it_when_nobody_else_is_there(
            self, fake, path, root, task, taken):
        """It hears where the helper's work so far is."""
        taken("P0")
        board = Board()
        checks(fake, path, root, 50, board=board)
        [argv] = board.calls
        assert argv[argv.index("resume") + 1] == task
        assert "branch helper/issue-51 of" in argv[argv.index("--by") + 1]

    def test_a_check_that_ends_before_the_board_took_it_says_the_same_next(
            self, fake, path, root, task, taken):
        """What the helper left is not lost with it (Ryonan's report)."""
        taken("P0")
        checks(fake, path, root, 40)

        class Ends(Board):
            def __call__(self, argv):
                raise SystemExit
        with pytest.raises(SystemExit):
            check(fake, path, root, 50, board=Ends())
        assert status_of(root, task) == "paused"
        board = Board()
        check(fake, path, root, 60, board=board)
        [argv] = board.calls
        assert argv[argv.index("resume") + 1] == task
        assert f"branch helper/issue-51 of {SAI[1]}'s fork" in \
            argv[argv.index("--by") + 1]
        assert state(root)["resume"] == [] and \
            state(root)["resume_left"] == {}

    def test_a_board_that_refuses_the_task_is_told_with_the_branch(
            self, fake, path, root, task, taken):
        """Whoever resumes it by hand hears of the work (review finding)."""
        taken("P0")
        slack = Slack()
        checks(fake, path, root, 50, board=Board(1), slack=slack)
        [said] = [s for s in slack.said if "Resuming task" in s]
        assert f"branch helper/issue-51 of {SAI[1]}'s fork" in said

    def test_the_longest_order_still_says_where_the_work_is(
            self, fake, path, root, task, tmp_path):
        """Ryonan's report: 19,800 characters went out, and the next helper
        was never told of the branch."""
        here(fake, minutes=0)
        file = order_file(tmp_path)

        def send_any(length):
            file.write_text("y" * length)
            return run(fake, path, "send", task, "--to", "any", "--order",
                       str(file), "--title", "T", "--priority", "P0")
        code, out = send_any(19_800)
        over = int(out.split(" characters too long")[0].split()[-1])
        assert code == REFUSED and "Nothing was sent" in out
        assert status_of(root, task) != "paused"
        assert send_any(19_801 - over)[0] == REFUSED
        assert send_any(19_800 - over)[0] == 0
        check(fake, path, root)
        take(fake)
        moved(fake, 0, 1)
        checks(fake, path, root, 40)
        here(fake, "Rukawa", minutes=49)
        assert check(fake, path, root, 50)[-1] == sent_to(task, "Rukawa")
        order = find_order(lead_says(fake)[-1], "Rukawa")
        assert order.startswith("y" * (19_800 - over) + "\n\n")
        assert f"branch helper/issue-51 of {SAI[1]}'s fork" in order

    @pytest.mark.parametrize("lefts", [[], {"../x": "a:b"}, {"t": 1}])
    def test_a_record_of_what_was_left_of_another_shape_is_refused(
            self, root, lefts):
        lead.write_state(root, {"sent": {}, "reviewed": [],
                                "resume_left": lefts})
        with pytest.raises(SetupError, match="resume_left"):
            lead.read_state(root)

    def test_one_back_in_the_same_minute_does_not_work_on(
            self, fake, path, root, task, taken):
        """It answers just after the check read the roll call: its order is
        withdrawn all the same, its next look says so, and a pull request
        it opens is closed, never landed."""
        taken("P0")
        checks(fake, path, root, 40)
        check(fake, path, root, 50)
        moved(fake, 50, 1)
        posts = [Post(a, b) for a, b in
                 fake.issues[ISSUE].comments]
        assert standing(posts, Config("owner/project", "Sai", frozenset(
            {OPERATOR[0]})), ACCOUNTS["Sai"]).state == "none"
        fake.pulls.append(Pull(f"{SAI[1]}:helper/issue-51", False, "open"))
        [did] = check(fake, path, root, 60)
        assert did.startswith("pull request #1: ")  # closed or told, and
        assert state(root)["reviewed"] == []  # no review task

    def test_a_named_order_goes_back_on_the_board(self, fake, path, root,
                                                  named):
        board, slack = Board(), Slack()
        did = checks(fake, path, root, 140, board=board, slack=slack)
        assert did == [f"issue #{ISSUE}: Sai is offline, task {named} "
                       f"resumed"]
        [argv] = board.calls
        assert "Sai went offline in the middle of it. A helper worked on " \
            "this" in argv[argv.index("--by") + 1]
        assert "sent" in state(root) and state(root)["sent"] == {}
        assert state(root)["withdrawn"][0]["branch"] == "helper/issue-51"
        assert "It may go to another" not in lead_says(fake)[-1]
        assert slack.said == [
            f"Helper Sai went offline in the middle of the work order in "
            f"issue #{ISSUE}: task {named} is back on the board."]

    def test_a_withdrawal_whose_answer_was_lost(self, fake, path, root,
                                                named):
        board = Board()
        checks(fake, path, root, 130, board=board)
        fake.fail_on[f"POST /repos/owner/project/issues/{ISSUE}/comments"] \
            = ["late"]
        assert check(fake, path, root, 140, board=board) == []
        assert board.calls == []
        assert check(fake, path, root, 150, board=board) == [
            f"issue #{ISSUE}: Sai is offline, task {named} resumed"]

    def test_a_named_task_that_cannot_be_resumed_is_told(self, fake, path,
                                                         root, named):
        slack, logged = Slack(), Slack()
        checks(fake, path, root, 140, board=Board(1), slack=slack,
               logged=logged)
        assert slack.said == [
            "A job for your helper Sai has stopped: the helper went offline, "
            "and the job could not be put back on the board. Tell the lead to "
            "go on with it, or to drop it."]
        assert "Sai is offline, but its task could not be resumed" in \
            logged.said[0]
        assert "branch helper/issue-51 of" in logged.said[0]

    def test_work_that_moves_is_no_silence_of_four_hours(self, fake, path,
                                                         root, named):
        slack = Slack()

        def answers(minutes):
            moved(fake, minutes - 1, 2 if minutes < 300 else minutes - 290)
        checks(fake, path, root, 500, then=answers, slack=slack)
        assert slack.said == []
        checks(fake, path, root, 560, start=510, then=answers, slack=slack)
        assert len(slack.said) == 1 and slack.said[0].startswith(
            f"Nothing new from the work of your helper Sai since "
            f"{lead.when(at(540), at(289))}. ")

    def test_a_comment_then_silence_still_moves_it(self, fake, path, root,
                                                   named):
        """The comment only starts the silence over (review finding)."""
        checks(fake, path, root, 20)
        fake.comment(ISSUE, ACCOUNTS["Sai"], "Half done.")
        fake.edited[ISSUE, len(fake.issues[ISSUE].comments)] = stamp(21)
        assert checks(fake, path, root, 140, start=30) == []
        assert "is offline" in check(fake, path, root, 150)[0]

    def test_a_paused_helper_outside_its_hours_keeps_its_job(
            self, fake, path, root, named):
        """Only its wait answers then, and that sleeps (review finding)."""
        checks(fake, path, root, 30)
        assert lead.main(["--config", str(path), "hours", "Sai", "--zone",
                          "UTC", "--hours", "09:00-12:30"],
                         out=io.StringIO()) == 0
        here(fake, minutes=0, line="paused at its usage line")
        assert checks(fake, path, root, 230, start=40) == []

    def test_a_named_order_whose_pull_request_was_ready_stays(
            self, fake, path, root, named):
        """Merged or closed, the job was delivered (review finding)."""
        change(root, lambda d: d["sent"][str(ISSUE)].update(pull=60))
        assert "offline" not in str(checks(fake, path, root, 200))
        assert asked(fake) is None

    def test_one_that_cannot_answer_is_not_asked(self, fake, path, root,
                                                 named):
        here(fake, minutes=0, line=f"on #{ISSUE}", head=HERE_V1_HEAD)
        assert checks(fake, path, root, 200) == [] and asked(fake) is None


def test_what_a_helper_left_never_makes_an_order_too_long():
    task_ = {"order": "x" * 19_800, "left": "sai-bot:helper/issue-5"}
    assert "went offline" not in choose._order_body(task_, "Kim", "o/p")
    task_["order"] = "x"
    task_["left"] += " kim-bot:helper/issue-5"
    body = choose._order_body(task_, "Mia", "o/p")
    assert "of sai-bot's fork" in body and "of kim-bot's fork" in body
    # Room for one: the latest, who was told of the other.
    task_["order"] = "x" * (20_002 - len(body))  # one too long for both
    body = choose._order_body(task_, "Mia", "o/p")
    assert "sai-bot" not in body and "of kim-bot's fork" in body
    assert len(body) <= 20_000 and find_order(body, "Mia")


# ---------------------------------------- jobs named for it, not taken yet

def queue(fake, path, root, tmp_path, n, minutes=0):
    """*n* jobs for Sai, sent at *minutes*, in issues #51 and on."""
    here(fake, minutes=minutes)
    knows_the_roll(root)
    return [_send_one(fake, path, root, tmp_path, k, minutes)
            for k in range(n)]


def _send_one(fake, path, root, tmp_path, k, minutes):
    made = scaffold.new_task(prd_text=f"# Job {k}\n\nA brief.", persona="A",
                             paths=JournalPaths(root=root)).task_id
    code, out = send(fake, path, made, tmp_path, minutes=minutes)
    assert code == 0, out
    return made


def done(fake, minutes, number=ISSUE, n=1):
    """Pull request *n*, Sai's for the order in issue *number*, is merged at
    *minutes*."""
    while len(fake.pulls) < n:
        fake.pulls.append(Pull(f"{SAI[1]}:helper/issue-{number}", False,
                               "closed"))
    fake.pull_extra[n] = {"merged_at": stamp(minutes),
                          "merge_commit_sha": "c0" * 20}


def no_sign(since, n):
    return (f"No sign of your helper Sai since {since}, and "
            + (f"{n} jobs are" if n > 1 else "1 job is")
            + " waiting there. Is the computer awake?")


def clock(minutes, now=0):
    return lead.when(at(now or minutes), at(minutes))


class TestWaiting:
    def test_a_job_behind_another_is_no_trouble(self, fake, path, root,
                                                tmp_path):
        """The false alarm of the first day with two orders: the hour counts
        from when the one before it is done, not from when it was sent."""
        queue(fake, path, root, tmp_path, 2)
        take(fake)
        moved(fake, 0, 1)
        slack = Slack()

        def works(minutes):
            if minutes <= 300:
                moved(fake, minutes - 1, 1)
        checks(fake, path, root, 300, slack=slack, then=works)
        assert slack.said == []
        done(fake, 305)
        here(fake, minutes=305)
        checks(fake, path, root, 350, start=310, slack=slack, logged=Slack())
        assert slack.said == [] and list(state(root)["sent"]) == ["52"]
        assert state(root)["waits"]["Sai"]["busy"] == stamp(310)
        # From there on it is asked, and its silence is told.
        checks(fake, path, root, 400, start=360, slack=slack)
        assert slack.said == [no_sign(clock(305), 1)]

    @pytest.mark.parametrize("seen_taken", [True, False])
    @pytest.mark.parametrize("ready", [True, False])
    @pytest.mark.parametrize("ended", [239, 359])
    def test_a_job_done_while_the_lead_was_away(
            self, fake, path, root, tmp_path, ended, ready, seen_taken):
        """Its last look is hours old: how long the helper has had nothing
        in hand counts from the look that finds the job done, merged or
        ready."""
        queue(fake, path, root, tmp_path, 2)
        if seen_taken:
            take(fake)
            moved(fake, 0, 1)
        slack = Slack()
        check(fake, path, root, 0, slack=slack)
        if not seen_taken:
            take(fake)
        if ready:
            fake.pulls.append(Pull(f"{SAI[1]}:helper/issue-{ISSUE}", False,
                                   "open"))
        else:
            done(fake, ended)

        def waits(minutes):
            here(fake, minutes=minutes - 1, answer=asked(fake) or 0)
        back = ended + 1
        checks(fake, path, root, back + 230, start=back, slack=slack,
               logged=Slack(), then=waits)
        assert slack.said == []
        # It takes nothing for four hours from there: that is told.
        checks(fake, path, root, back + 250, start=back + 240, slack=slack,
               then=waits)
        [said] = slack.said
        assert "has taken no job for 4 hours, and 1 job is waiting" in said

    def test_a_job_closed_before_it_was_taken_starts_nothing_anew(
            self, fake, path, root, tmp_path):
        """The helper did nothing: its silence is told no later."""
        queue(fake, path, root, tmp_path, 2)
        slack = Slack()
        checks(fake, path, root, 50, slack=slack)
        fake.issues[ISSUE].state = "closed"
        checks(fake, path, root, 80, start=60, slack=slack, logged=Slack())
        assert no_sign(clock(0), 1) in slack.said

    def test_a_knock_first_and_one_message_for_all_that_waits(
            self, fake, path, root, tmp_path):
        queue(fake, path, root, tmp_path, 3)
        slack = Slack()
        # Within the hour nobody asks; then it is asked, and has its time.
        assert checks(fake, path, root, 50, slack=slack) == []
        assert asked(fake) is None
        assert checks(fake, path, root, 60, start=60, slack=slack) == []
        assert asked(fake) == 1 and slack.said == []
        assert checks(fake, path, root, 600, start=70, slack=slack) == [
            "helper Sai: told, silent while 3 jobs are waiting"]
        assert slack.said == [no_sign(clock(0), 3)]
        assert asked(fake) == 1

    def test_an_answer_is_no_silence(self, fake, path, root, tmp_path):
        queue(fake, path, root, tmp_path, 1)
        slack = Slack()

        said = []

        def answers(minutes):
            if asked(fake) not in (None, *said):
                said.append(asked(fake))
                here(fake, minutes=minutes - 5, answer=asked(fake))
        checks(fake, path, root, 230, slack=slack, then=answers)
        assert slack.said == [] and len(said) > 1

    @pytest.mark.parametrize("line,first,said", [
        ("waiting", 240, "Your helper Sai is on, but has taken no job for 4 "
         "hours, and 2 jobs are waiting there. Have a look at its session on "
         "that computer: it may say why."),
        ("paused: its plan usage cannot be read", 80,
         "Your helper Sai cannot read how much of its plan is used, so it "
         "takes no job, and 2 jobs are waiting there. On that computer, end "
         "it and start it with `tigerharness helper start`."),
        ("paused at its usage line until 2026-12-19 09:00", 0, "")])
    def test_one_that_answers_and_takes_nothing(
            self, fake, path, root, tmp_path, line, first, said):
        """Told once, though it is there: nobody else would see that its
        jobs wait for ever. Paused at its line, it goes on by itself."""
        queue(fake, path, root, tmp_path, 2)
        slack, when = Slack(), []

        def answers(minutes):
            if slack.said and not when:
                when.append(minutes - 10)
            here(fake, minutes=minutes - 1, line=line,
                 answer=asked(fake) or 0)
        checks(fake, path, root, 700, slack=slack, then=answers)
        assert slack.said == ([said] if said else [])
        assert when == [] or abs(when[0] - first) <= 20
        # Once it works, and stops again: a new trouble.
        if first:
            take(fake)
            moved(fake, 705, 1)
            checks(fake, path, root, 710, start=710, slack=slack)
            assert "idle" not in state(root)["waits"]["Sai"]

    def test_that_word_is_sent_again_when_it_did_not_go_out(
            self, fake, path, root, tmp_path):
        queue(fake, path, root, tmp_path, 1)
        here(fake, minutes=65, line="paused: its plan usage cannot be read")
        checks(fake, path, root, 70, start=70, slack=Slack(False))
        assert "idle" not in state(root)["waits"]["Sai"]
        slack = Slack()
        checks(fake, path, root, 90, start=80, slack=slack)
        assert len(slack.said) == 1

    def test_a_new_silence_is_told_again(self, fake, path, root, tmp_path):
        """Once for each: an answer between two ends the first."""
        queue(fake, path, root, tmp_path, 1)
        slack = Slack()
        checks(fake, path, root, 120, slack=slack)
        assert len(slack.said) == 1
        here(fake, minutes=125, answer=asked(fake))
        checks(fake, path, root, 130, start=130, slack=slack)
        assert "told" not in state(root)["waits"]["Sai"]
        checks(fake, path, root, 400, start=140, slack=slack)
        assert slack.said == [no_sign(clock(0), 1), no_sign(clock(125), 1)]

    def test_a_silence_after_work_is_a_new_one(self, fake, path, root,
                                               tmp_path):
        """Told, it woke, did the first job, and fell asleep with the
        second in line: no question was asked while it worked."""
        queue(fake, path, root, tmp_path, 2)
        slack = Slack()
        checks(fake, path, root, 120, slack=slack)
        assert slack.said == [no_sign(clock(0), 2)]
        take(fake)

        def works(minutes):
            moved(fake, minutes - 1, 1)
        checks(fake, path, root, 200, start=130, slack=slack, then=works)
        assert "told" not in state(root)["waits"]["Sai"]
        done(fake, 205)
        here(fake, minutes=205)
        checks(fake, path, root, 600, start=210, slack=slack, logged=Slack())
        assert slack.said[1:] == [no_sign(clock(205), 1)]

    def test_heard_of_between_two_checks_far_apart(self, fake, path, root,
                                                   tmp_path):
        """Its line is newer than the message, and old by now: the new
        silence has an hour of its own."""
        queue(fake, path, root, tmp_path, 1)
        slack = Slack()
        checks(fake, path, root, 120, slack=slack)
        here(fake, minutes=125, answer=asked(fake))
        checks(fake, path, root, 180, start=180, slack=slack)
        assert state(root)["waits"]["Sai"] == {"busy": stamp(125)}
        checks(fake, path, root, 400, start=190, slack=slack)
        assert slack.said == [no_sign(clock(0), 1), no_sign(clock(125), 1)]

    def test_all_taken_back_ends_what_was_told(self, fake, path, root,
                                               tmp_path):
        """The next job that waits there is a new matter."""
        queue(fake, path, root, tmp_path, 1)
        checks(fake, path, root, 120)
        assert "told" in state(root)["waits"]["Sai"]
        change(root, lambda d: d["sent"].clear())
        check(fake, path, root, 130)
        assert state(root)["waits"] == {}

    def test_a_job_given_back_and_sent_again_is_not_in_hand(
            self, fake, path, root, tmp_path):
        """The last line the lead knows says it is on that issue: from
        before the order went out again."""
        queue(fake, path, root, tmp_path, 1)
        change(root, lambda d: (
            d["roll"].update(seen={"Sai": {
                "line": f"on #{ISSUE}", "at": stamp(-30), "v2": True,
                "hears": True, "account": SAI[0], "day": "2026-12-17"}})))
        slack = Slack()
        checks(fake, path, root, 120, slack=slack)
        assert slack.said == [no_sign(clock(0), 1)]

    def test_out_of_time_it_still_knows_what_it_tried(self, fake, path, root,
                                                      tmp_path):
        """Whether the message for Sai went out is not known, and no time
        is left for Rukawa: the next check does not send it again."""
        queue(fake, path, root, tmp_path, 1)
        here(fake, "Rukawa", minutes=0)
        made = scaffold.new_task(prd_text="# Job R\n\nA brief.", persona="A",
                                 paths=JournalPaths(root=root)).task_id
        assert run(fake, path, "send", made, "--to", "Rukawa", "--order",
                   str(order_file(tmp_path)), "--title", "T")[0] == 0
        checks(fake, path, root, 60)
        ticks, said = [0.0], []

        def slow(text):
            said.append(text)
            ticks[0] += 1000.0
            return None
        def hurried(minutes):
            ticks[0] = 0.0
            lead.check(ck(fake, path, root, now=at(minutes), slack=slow,
                          routine=Slack(), lead_id=OPERATOR[0],
                          lead_login=OPERATOR[1], deadline=900.0,
                          ticks=lambda: ticks[0]))
        hurried(70)
        assert len(said) == 1 and state(root)["waits"]["Sai"]["tried"] == {
            "waiting": stamp(70)}
        hurried(80)
        assert not any("Sai" in text for text in said[1:])

    def test_the_words_go_to_a_person(self, fake, path, root, tmp_path):
        """No issue number, no task name, one or two sentences."""
        tasks = queue(fake, path, root, tmp_path, 2)
        slack = Slack()
        checks(fake, path, root, 120, slack=slack)
        [said] = slack.said
        assert "#" not in said and not any(t in said for t in tasks)
        assert said.count(".") + said.count("?") == 2

    def test_a_message_that_did_not_go_out_is_sent_later(
            self, fake, path, root, tmp_path):
        queue(fake, path, root, tmp_path, 1)
        assert checks(fake, path, root, 120, slack=Slack(False)) == []
        slack = Slack()
        checks(fake, path, root, 130, start=130, slack=slack)
        assert slack.said == [no_sign(clock(0), 1)]

    def test_outside_its_hours_nothing_counts(self, fake, path, root,
                                              tmp_path):
        """It looks for work from nine to one: a job sent at noon waits an
        hour of the next morning before anybody is asked."""
        assert lead.main(["--config", str(path), "hours", "Sai", "--zone",
                          "UTC", "--hours", "09:00-12:30"],
                         out=io.StringIO()) == 0
        queue(fake, path, root, tmp_path, 1)
        slack = Slack()
        nine = 21 * 60
        checks(fake, path, root, nine + 40, slack=slack)
        assert slack.said == [] and asked(fake) is None
        checks(fake, path, root, nine + 90, start=nine + 50, slack=slack)
        assert slack.said == [no_sign(f"yesterday, {clock(0)}", 1)]

    def test_what_cannot_be_read_is_no_silence(self, fake, path, root,
                                               tmp_path):
        queue(fake, path, root, tmp_path, 1)
        slack = Slack()

        def broken(minutes):
            fake.fail_on = {f"GET /repos/owner/project/issues/{ROLL}":
                            ["500"] * 9}
        checks(fake, path, root, 200, slack=slack, then=broken)
        assert slack.said == []
        # Nor is a knock that did not go out.
        fake.fail_on = {f"PATCH /repos/owner/project/issues/{ROLL}":
                        ["500"] * 9}
        checks(fake, path, root, 210, start=210, slack=slack)
        assert slack.said == [] and asked(fake) is None

    def test_an_order_that_cannot_be_read_is_not_counted(
            self, fake, path, root, tmp_path):
        """Whether it is taken is not known."""
        queue(fake, path, root, tmp_path, 1)
        change(root, lambda d: d["sent"][str(ISSUE)].update(
            failing_since=stamp(0)))
        fake.fail_on = {f"GET /repos/owner/project/issues/{ISSUE}":
                        ["500"] * 99}
        slack = Slack()
        checks(fake, path, root, 200, slack=slack)
        assert "No sign" not in str(slack.said)
        assert state(root)["waits"] == {}

    def test_a_read_that_fails_once_tells_nothing_twice(
            self, fake, path, root, tmp_path):
        queue(fake, path, root, tmp_path, 1)
        slack = Slack()
        checks(fake, path, root, 120, slack=slack)
        assert len(slack.said) == 1
        fake.fail_on = {f"GET /repos/owner/project/issues/{ISSUE}": ["500"]}
        checks(fake, path, root, 300, start=130, slack=slack)
        assert len(slack.said) == 1 and not fake.fail_on[
            f"GET /repos/owner/project/issues/{ISSUE}"]

    def test_the_roll_call_is_read_once_a_check(self, fake, path, root,
                                                tmp_path):
        """For Rukawa's work, then for what waits at Sai."""
        queue(fake, path, root, tmp_path, 2)
        change(root, lambda d: d["sent"][str(ISSUE)].update(
            helper="Rukawa", account=RUKAWA[0]))
        issue = fake.issues[ISSUE]
        issue.body = issue.body.replace("Sai", "Rukawa")
        take(fake, "Rukawa")
        here(fake, "Rukawa", minutes=55, line=f"on #{ISSUE}")
        fake.calls.clear()
        checks(fake, path, root, 60, start=60)
        assert asked(fake) == 1
        assert fake.calls.count(
            f"GET /repos/owner/project/issues/{ROLL}/comments") == 1

    def test_one_that_cannot_answer_while_it_works(self, fake, path, root,
                                                   tmp_path):
        """A helper of before says what it is on, and cannot answer then:
        believed for a day."""
        queue(fake, path, root, tmp_path, 1)
        here(fake, minutes=30, line="on #7", head=HERE_V1_HEAD)
        slack = Slack()
        checks(fake, path, root, 1400, slack=slack, every=60, start=60)
        assert slack.said == [] and asked(fake) is None
        checks(fake, path, root, 1640, slack=slack, every=60, start=1460)
        assert len(slack.said) == 1

    @pytest.mark.parametrize("kw,words", [
        ({"line": OFF_LINE}, "since {}, and 1 job is waiting there. Is it "
                             "started there?"),
        ({"hears": False}, "since {}, and 1 job is waiting there. Is it "
                           "started there?"),
        (None, "yet, and 1 job is waiting there. Is it started there?")])
    def test_one_that_is_not_there_to_be_asked(self, fake, path, root,
                                               tmp_path, kw, words):
        """Signed off, too old to hear a question, or never seen."""
        queue(fake, path, root, tmp_path, 1)
        if kw is None:
            fake.issues[ROLL].comments.clear()
        else:
            here(fake, minutes=0, **kw)
        slack = Slack()
        checks(fake, path, root, 120, slack=slack)
        assert slack.said == [
            "No sign of your helper Sai " + words.format(clock(0))]

    def test_a_job_for_any_helper_moves_by_itself(self, fake, path, root,
                                                  task, tmp_path):
        """It is not counted: it goes to the next, and nobody need act."""
        given(fake, path, root, task, tmp_path)
        slack = Slack()
        checks(fake, path, root, 200, slack=slack)
        assert "No sign" not in str(slack.said)
        assert state(root).get("waits", {}) == {}

    def test_one_no_longer_in_the_list_is_forgotten(self, fake, path, root):
        here(fake)
        lead.write_state(root, {"sent": {}, "reviewed": [],
                                "roll": {"issue": ROLL},
                                "waits": {"Old": {"told": stamp(0)}}})
        check(fake, path, root)
        assert state(root)["waits"] == {}

    @pytest.mark.parametrize("waits", [
        [], {"Sai": 1}, {"Sai": {"busy": "noon"}}, {"Sai": {"told": True}},
        {"S ai": {}}, {"Sai": {"tried": {"waiting": 1}}}])
    def test_a_record_of_another_shape_is_refused(self, root, waits):
        lead.write_state(root, {"sent": {}, "reviewed": [], "waits": waits})
        with pytest.raises(lead.BadRecord, match="waits"):
            lead.read_state(root)


class TestSilentAtWork:
    def test_it_is_asked_first_and_what_waits_behind_is_named(
            self, fake, path, root, tmp_path):
        """One message for the job that stands still and all behind it."""
        queue(fake, path, root, tmp_path, 3)
        take(fake)
        moved(fake, 0, 1)
        lead.write_lead(path, lead.LeadConfig(
            "owner/project", str(root),
            (lead.Known("Sai", SAI[0], SAI[1]),)))
        slack = Slack()

        def answers(minutes):
            # There, and nothing of its work moves.
            if asked(fake):
                moved(fake, minutes - 5, minutes - 5)
        checks(fake, path, root, 420, slack=slack, then=answers)
        [said] = slack.said
        assert said == (
            f"Nothing new from the work of your helper Sai since "
            f"{clock(0)}, and 2 jobs are waiting behind it. Its session may "
            f"be stuck: have a look at that computer.")

    @pytest.mark.parametrize("line,told", [
        ("paused at its usage line until 6 PM", 0),
        ("paused: its plan usage cannot be read", 1)])
    def test_one_paused_at_its_usage_line_goes_on_by_itself(
            self, fake, path, root, named, line, told):
        """Nobody need look at it; one that cannot read its plan stays
        paused, and somebody must."""
        slack = Slack()

        def answers(minutes):
            here(fake, minutes=minutes - 5, line=line,
                 answer=asked(fake) or 0)
        checks(fake, path, root, 420, slack=slack, then=answers)
        assert len(slack.said) == told

    def test_a_question_github_did_not_take_is_no_silence(
            self, fake, path, root, named):
        """Both computers slept for hours; the check cannot ask."""
        moved(fake, 10, 1)
        slack = Slack()
        check(fake, path, root, 10, slack=slack)
        fake.fail_on = {f"PATCH /repos/owner/project/issues/{ROLL}":
                        ["500"] * 9}
        check(fake, path, root, 400, slack=slack)
        assert slack.said == [] and asked(fake) is None

    def test_a_question_that_just_went_out_is_no_silence(
            self, fake, path, root, named):
        moved(fake, 10, 1)
        slack = Slack()
        check(fake, path, root, 10, slack=slack)
        check(fake, path, root, 400, slack=slack)
        assert slack.said == [] and asked(fake) == 1

    def test_no_word_while_a_question_stands(self, fake, path, root, named,
                                             monkeypatch):
        """Its answer, or its silence, decides: silent, the job moves."""
        monkeypatch.setattr(lead, "SILENT_S", 3600)
        slack = Slack()
        did = checks(fake, path, root, 200, slack=slack)
        assert did == [f"issue #{ISSUE}: Sai is offline, task {named} "
                       f"resumed"]
        assert "Nothing new" not in str(slack.said)


class TestInHand:
    def test_status_lists_what_it_has_and_what_waits(self, fake, path, root,
                                                     tmp_path):
        tasks = queue(fake, path, root, tmp_path, 3)
        code, out = run(fake, path, "status", "Sai", minutes=30)
        assert out.splitlines()[1:2] == [
            "  In line: " + " ".join(
                f"issue #{ISSUE + n} (task {t}), sent 30 minute(s) ago"
                + (";" if n < 2 else ".") for n, t in enumerate(tasks))]
        take(fake, number=ISSUE + 1)
        moved(fake, 30, 1, number=ISSUE + 1)
        check(fake, path, root, 31)
        code, out = run(fake, path, "status", "Sai", minutes=60)
        assert code == 0 and out.splitlines()[1:3] == [
            f"  In hand: issue #{ISSUE + 1} (task {tasks[1]}), taken 29 "
            f"minute(s) ago.",
            f"  In line behind it: issue #{ISSUE} (task {tasks[0]}), sent 60 "
            f"minute(s) ago; issue #{ISSUE + 2} (task {tasks[2]}), sent 60 "
            f"minute(s) ago."]

    def test_the_roll_call_says_it_before_a_check_saw_it_taken(
            self, fake, path, root, tmp_path):
        [made] = queue(fake, path, root, tmp_path, 1)
        here(fake, minutes=1, line=f"on #{ISSUE}")
        out = run(fake, path, "status", "Sai", minutes=2)[1]
        # When it took it, only a check that sees it says.
        assert (f"  In hand: issue #{ISSUE} (task {made}), sent 2 minute(s) "
                f"ago." in out)

    @pytest.mark.parametrize("to", ["Sai", "any"])
    def test_one_that_waits_again_is_not_in_hand(self, fake, path, root, task,
                                                 tmp_path, to):
        """The mark of its take is gone: the order stands open again."""
        if to == "any":
            given(fake, path, root, task, tmp_path)
        else:
            queue(fake, path, root, tmp_path, 1)
        take(fake)
        check(fake, path, root, 5)
        assert state(root)["sent"][str(ISSUE)]["taken"] == stamp(5)
        fake.issues[ISSUE].comments[:] = [
            c for c in fake.issues[ISSUE].comments if TAKEN_HEAD not in c[1]]
        change(root, lambda d: d["sent"][str(ISSUE)].pop("seen", None))
        check(fake, path, root, 10)
        assert "taken" not in state(root)["sent"][str(ISSUE)]

    def test_the_most_urgent_first(self):
        """As `helper wait` takes them: by priority, then by age."""
        h = lead.Known("Sai", 900, "sai-bot")
        data = {"any": {"a": {"priority": "P0"}, "b": {"priority": "P3"}},
                "sent": {
            "9": {"account": 900, "any": "a"},
            "7": {"account": 900, "any": "b"},
            "8": {"account": 900}, "6": {"account": 900},
            "5": {"account": 901}, "4": {"account": 900, "pull": 1}}}
        hand, line = knock.orders(data, h, None)
        assert hand == [] and [n for n, _rec in line] == ["9", "6", "8", "7"]


def several(fake, minutes, takes, most=2, name="Sai", **hand):
    """*name* writes at *minutes* that it takes *takes* orders at once, and
    has those of *hand*: ``n51=3`` is the one in #51, moved 3 minutes
    before (0: not said)."""
    has = {int(n[1:]): still for n, still in hand.items()}
    here(fake, name, minutes, f"on #{min(has)}" if has else "waiting",
         (asked(fake, name) or 0) if ROLL in fake.issues else 0)
    place = next(i for i, (a, _b) in enumerate(fake.issues[ROLL].comments)
                 if a == ACCOUNTS[name])
    account, body = fake.issues[ROLL].comments[place]
    fake.issues[ROLL].comments[place] = (
        account, body + "\n" + orders_mark(name, takes, most, has))


class TestSeveralAtOnce:
    """A helper whose line says it works more than one order at once (ADR
    0018, section 1, item 6): an order stands in line only when all its
    places are taken."""

    def test_a_task_for_any_helper_goes_to_a_free_place(
            self, fake, path, root, tmp_path):
        """And to the next helper, or the lead, once there is none."""
        queue(fake, path, root, tmp_path, 1)
        take(fake)
        several(fake, 0, 2, n51=0)
        made = [scaffold.new_task(prd_text=f"# Job {k}\n\nA brief.",
                                  persona="A", paths=JournalPaths(root=root)
                                  ).task_id for k in range(2)]
        for one in made:
            for_any(fake, path, one, tmp_path)
        did = check(fake, path, root, 1)
        assert sent_to(made[0], "Sai", 52) in did
        assert f"task {made[1]}: no helper is free, the lead works it" in did

    @pytest.mark.parametrize("takes, hand, busy", [
        (2, {}, False), (2, {"n51": 0}, False),
        (2, {"n51": 0, "n77": 0}, True),   # #77: not the lead's to follow
        (1, {"n51": 0}, True), (0, {}, True), (3, {"n51": 0, "n77": 0}, False),
        (2, {"n60": 0, "n61": 0}, False)])  # both done, for all it knows
    def test_who_is_busy(self, fake, path, root, takes, hand, busy):
        several(fake, 0, takes, 3, **hand)
        data = {"sent": {
            "51": {"account": SAI[0]}, "60": {"account": SAI[0], "pull": 1},
            "61": {"account": SAI[0], "ready": True}}, "any": {}}
        if "n51" not in hand:
            del data["sent"]["51"]
        c = ck(fake, path, root, now=at(0), lead_id=OPERATOR[0],
               lead_login=OPERATOR[1])
        roll = choose.read_roll(c, data)
        [h] = [h for h in c.cfg.helpers if h.name == "Sai"]
        assert choose._busy(data, h, roll) is busy
        if not busy and hand == {"n51": 0} and takes == 2:
            # One it is being sent takes the last place.
            data["any"]["t"] = {"pending": {"kind": "order",
                                            "helper": "Sai"}, "issue": 52}
            assert choose._busy(data, h, roll) is True
        # With no roll call to read, one is as many as it is trusted with.
        assert choose._busy(data, h, None) is ("51" in data["sent"])

    def test_the_hour_counts_while_a_place_is_free(self, fake, path, root,
                                                   tmp_path):
        """The second job waits, though the first is worked: a session that
        said it waits does not take it."""
        queue(fake, path, root, tmp_path, 2)
        take(fake)
        slack = Slack()

        def works(minutes):
            several(fake, minutes - 1, 2, n51=1)
        checks(fake, path, root, 230, slack=slack, then=works)
        assert slack.said == [] and "busy" not in state(root)["waits"]["Sai"]
        checks(fake, path, root, 250, start=240, slack=slack, then=works)
        [said] = slack.said
        assert "has taken no job for 4 hours, and 1 job is waiting" in said

    def test_no_hour_counts_once_all_are_taken(self, fake, path, root,
                                               tmp_path):
        """One job of a person's own hand, that the lead does not follow,
        takes a place too."""
        queue(fake, path, root, tmp_path, 2)
        take(fake)
        slack = Slack()

        def works(minutes):
            several(fake, minutes - 1, 2, n51=1, n77=1)
        checks(fake, path, root, 400, slack=slack, then=works)
        assert slack.said == []
        assert state(root)["waits"]["Sai"]["busy"] == stamp(400)
        # One ends: from there on.
        done(fake, 405)
        several(fake, 405, 2, n77=1)
        check(fake, path, root, 410, slack=slack, logged=Slack())
        assert state(root)["waits"]["Sai"]["busy"] == stamp(410)

    def test_one_that_ends_beside_a_free_place_starts_no_hour_anew(
            self, fake, path, root, tmp_path):
        queue(fake, path, root, tmp_path, 2)
        take(fake)
        slack = Slack()
        checks(fake, path, root, 50, slack=slack,
               then=lambda minutes: several(fake, minutes - 1, 2, n51=1))
        done(fake, 55)
        check(fake, path, root, 60, slack=slack, logged=Slack())
        assert "busy" not in state(root)["waits"]["Sai"]

    def test_one_that_moves_hides_no_other_that_stands_still(
            self, fake, path, root, tmp_path):
        queue(fake, path, root, tmp_path, 3)
        take(fake)
        take(fake, number=ISSUE + 1)
        slack = Slack()

        def answers(minutes):
            several(fake, minutes - 5, 2, n51=max(minutes - 5, 1), n52=1)
        checks(fake, path, root, 420, slack=slack, then=answers)
        [said] = slack.said
        assert said.startswith(f"Nothing new from the work of your helper "
                               f"Sai since {clock(0)}, and 1 job is waiting "
                               f"behind it.")
        sent = state(root)["sent"]
        assert "silent" in sent["51"]["told"]
        assert sent["52"]["told"] == []

    def test_a_dead_session_costs_the_others_no_day(self, fake, path, root,
                                                    tmp_path):
        """The session of #51 is gone, and the other one answers each
        knock: the job goes on, and the helper gets the next."""
        made = [scaffold.new_task(prd_text=f"# Job {k}\n\nA brief.",
                                  persona="A", paths=JournalPaths(root=root)
                                  ).task_id for k in range(2)]
        several(fake, 0, 2)
        for_any(fake, path, made[0], tmp_path)
        assert sent_to(made[0], "Sai", 51) in check(fake, path, root, 1)
        take(fake)
        for minutes in range(10, 900, 10):
            several(fake, minutes - 1, 2, n51=minutes)
            did = check(fake, path, root, minutes)
            if any("withdrawn from Sai" in line for line in did):
                break
        assert minutes < 890 and "quiet" not in state(root)
        several(fake, minutes, 1)
        for_any(fake, path, made[1], tmp_path)
        assert any(line.startswith(f"task {made[1]}") and "Sai" in line
                   for line in check(fake, path, root, minutes + 1))

    def test_nothing_is_behind_one_with_a_place_free(self, fake, path, root,
                                                     tmp_path):
        queue(fake, path, root, tmp_path, 2)
        take(fake)
        slack = Slack()

        def answers(minutes):
            several(fake, minutes - 5, 2, n51=max(minutes - 5, 1))
        checks(fake, path, root, 420, slack=slack, then=answers)
        assert any(said.startswith("Nothing new") and "behind" not in said
                   for said in slack.said), slack.said

    def test_status_says_how_many_it_takes_and_has(self, fake, path, root,
                                                   tmp_path):
        tasks = queue(fake, path, root, tmp_path, 3)
        several(fake, 1, 2, 3, n51=4, n52=45)
        out = run(fake, path, "status", "Sai", minutes=2)[1].splitlines()
        assert out[0] == (
            "Sai: last seen 1 minute(s) ago, on #51. It takes 2 order(s) at "
            "once now and has 2; its Operator allows 3. On. #51: Working: "
            "its work moved in the last 5 minute(s). #52: Stuck: it is on, "
            "but its work has not moved for 46 minutes.")
        assert out[1].startswith("  In hand: issue #51") and "#52" in out[1]
        assert out[2] == (f"  In line behind it: issue #53 (task {tasks[2]}),"
                          f" sent 2 minute(s) ago.")
        # A place is free: what is sent is not behind anything.
        several(fake, 1, 2, n51=0)
        out = run(fake, path, "status", "Sai", minutes=2)[1].splitlines()
        assert out[0].endswith("It takes 2 order(s) at once now and has 1. "
                               "On.")
        assert out[2].startswith("  In line: issue #52")

    @pytest.mark.parametrize("line", [
        "takes=3 of=2", "takes=2 of=2 on=x", "takes=two of=2"])
    def test_an_odd_line_is_one_place(self, fake, path, root, line):
        """As that of a helper from before it."""
        moved(fake, 0, 1)
        place = fake.issues[ROLL].comments[0]
        fake.issues[ROLL].comments[0] = (
            place[0], f"{place[1]}\n<!-- tigerharness:orders v1 helper=Sai "
                      f"{line} -->")
        knows_the_roll(root)
        out = run(fake, path, "status", "Sai", minutes=4)[1]
        assert "on #51. Working: its work moved" in out
        assert "several" not in state(root)["roll"]["own"]["Sai"]

    @pytest.mark.parametrize("value", [
        1, {}, {"takes": 3, "most": 2, "hand": {}},
        {"takes": 1, "most": 2}, {"takes": True, "most": 2, "hand": {}},
        {"takes": 1, "most": 2, "hand": {"x": 1}},
        {"takes": 1, "most": 2, "hand": {"5": -1}},
        {"takes": 1, "most": 99, "hand": {}}])
    def test_a_record_of_another_shape_is_refused(self, root, value):
        line = {"line": "waiting", "day": "2026-12-17", "v2": True,
                "account": 1}
        lead.write_state(root, {"sent": {}, "reviewed": [],
                                "roll": {"own": {"Sai": line}}})
        assert lead.read_state(root)
        change(root, lambda d: d["roll"]["own"]["Sai"].update(several=value))
        with pytest.raises(SetupError):
            lead.read_state(root)


@pytest.mark.parametrize("ago,said", [
    (0, "3 PM"), (20 * 60, "2:40 PM"), (15 * 3600, "12 AM"),
    (16 * 3600, "yesterday, 11 PM"), (3 * DAY, "December 14")])
def test_a_time_as_a_person_says_it(monkeypatch, ago, said):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    try:
        now = at(180)  # three in the afternoon, UTC
        assert lead.when(now, now - ago) == said
    finally:
        monkeypatch.undo()
        time.tzset()
