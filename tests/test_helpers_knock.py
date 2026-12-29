"""Tests for the lead's knock (:mod:`tigerharness.helpers.knock`, ADR
0016): ``helpers status``, the question before an order goes to a named
helper, and the one before the check picks a helper for any order.
"""
from __future__ import annotations

import io

import pytest

from tigerharness.helpers import choose, knock, lead
from tigerharness.helpers.github import (
    ANSWER_HEAD, HEARS_HEAD, HERE_HEAD, HERE_V1_HEAD, MOVED_HEAD, OFF_LINE,
    PING_HEAD, ROLL_CALL, Config, SetupError, find_order, mark, numbered,
    numbered_mark,
)
from tigerharness.helpers.helper import REFUSED, Post, standing
from tests.fake_github import OPERATOR, TOKEN, Pull
from tests.test_helpers_choose import (  # noqa: F401 - the fixtures
    ACCOUNTS, ISSUE, ROLL, SAI, at, change, check, for_any, given, lead_says, path,
    sent_to, stamp, state, take,
)
from tests.test_helpers_lead import (  # noqa: F401 - the fixtures
    Board, Slack, ck, fake, order_file, root, status_of, task, team,
)

LATE = -16 * 60  # minutes: the evening before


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
        slack = Slack()
        checks(fake, path, root, 140, board=Board(1), slack=slack)
        assert "Sai is offline, but its task could not be resumed" in \
            slack.said[0]
        assert "branch helper/issue-51 of" in slack.said[0]

    def test_work_that_moves_is_no_silence_of_four_hours(self, fake, path,
                                                         root, named):
        slack = Slack()

        def answers(minutes):
            moved(fake, minutes - 1, 2 if minutes < 300 else minutes - 290)
        checks(fake, path, root, 500, then=answers, slack=slack)
        assert slack.said == []
        checks(fake, path, root, 560, start=510, then=answers, slack=slack)
        assert len(slack.said) == 1 and "silent for four hours" in \
            slack.said[0]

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
