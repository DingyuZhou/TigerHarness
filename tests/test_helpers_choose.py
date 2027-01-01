"""Tests for ADR 0016 on the lead's side (:mod:`tigerharness.helpers.choose`):
tasks for any helper, the pick, the ping and the re-assign. Each of the
ADR's rules has a test here that fails without it, against
:mod:`tests.fake_github`, with a real journal in a temp folder.
"""
from __future__ import annotations

import email.message
import http.client
import io
import json
import shutil
import urllib.error
from datetime import datetime, timezone

import pytest

from tigerharness import usage_guard
from tigerharness.helpers import choose, github, lead, usage
from tigerharness.helpers.github import (
    ANSWER_HEAD, HERE_HEAD, HERE_V1_HEAD, ORDER_END, ORDER_HEAD, PING_HEAD,
    RETURNED_HEAD, ROLL_CALL, TAKEN_HEAD, Unknown, find_order, mark,
    numbered, numbered_mark,
)
from tigerharness.helpers.helper import REFUSED
from tigerharness.journal import scaffold
from tigerharness.journal.paths import JournalPaths
from tests.fake_github import HELPER, OPERATOR, STRANGER, Pull
from tests.test_helpers_lead import (  # noqa: F401 - the fixtures
    NOON, Board, Slack, ck, fake, order_file, root, run, status_of, task, team,
)

SAI, RUKAWA = HELPER, STRANGER  # (account, login)
ACCOUNTS = {"Sai": SAI[0], "Rukawa": RUKAWA[0]}
ROLL = 50  # the roll call; the first issue the lead opens is the next
ISSUE = 51
ORDER = "Fix the parser: it drops the last line."
REPO = "/repos/owner/project"
#: What the Operator hears of a task the board did not take back.
NOT_BACK = ("No helper is free for a job, and it could not be put back on the "
            "lead's board. Ask the lead to take it up.")


@pytest.fixture
def path(tmp_path, root):
    """The lead's list: Sai, then Rukawa."""
    p = tmp_path / "helpers.json"
    lead.write_lead(p, lead.LeadConfig("owner/project", str(root), (
        lead.Known("Sai", SAI[0], SAI[1]),
        lead.Known("Rukawa", RUKAWA[0], RUKAWA[1])), ("Acme-Secret",)))
    return p


@pytest.fixture
def other(root) -> str:
    """A second task on the board."""
    return scaffold.new_task(prd_text="# Tidy the docs\n\nAnother brief.",
                             persona="Ayako",
                             paths=JournalPaths(root=root)).task_id


def at(minutes: float) -> float:
    return NOON + minutes * 60


def stamp(minutes: float) -> str:
    return datetime.fromtimestamp(at(minutes), timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def roll(fake, *names, day="2026-12-17", head=HERE_HEAD, line="waiting"):
    """The roll call, with a line of each of *names*."""
    if ROLL not in fake.issues:
        fake.issue(ROLL, OPERATOR[0], f"{ROLL_CALL}\nWho is around.")
    for name in names:
        fake.comment(ROLL, ACCOUNTS[name], f"{mark(head, name)}\n{line} · {day}")


def for_any(fake, path, task, tmp_path, priority="P2", minutes=0):
    code, out = run(fake, path, "send", task, "--to", "any", "--order",
                    str(order_file(tmp_path)), "--title", "Fix the parser",
                    "--priority", priority, now=at(minutes))
    assert code == 0, out


def check(fake, path, root, minutes=0, slack=None, board=None, logged=None):
    """A check at *minutes*: *slack* is the Operator's DM, and *logged* the
    team's log channel (the DM too, when not given)."""
    return lead.check(ck(fake, path, root, now=at(minutes), slack=slack,
                         board=board, lead_id=OPERATOR[0],
                         lead_login=OPERATOR[1], routine=logged))


def state(root) -> dict:
    return json.loads(lead.state_path(root).read_text())


def change(root, how) -> None:
    data = state(root)
    how(data)
    lead.write_state(root, data)


def lead_says(fake, number=ISSUE) -> list[str]:
    return [b for a, b in fake.issues[number].comments if a == OPERATOR[0]]


def take(fake, name="Sai", number=ISSUE):
    fake.comment(number, ACCOUNTS[name], mark(TAKEN_HEAD, name))


def sent_to(task, name, number=ISSUE) -> str:
    return f"task {task}: order sent to {name} in issue #{number}"


def given(fake, path, root, task, tmp_path, priority="P2", *also):
    """Task *task*, for any helper, sent to Sai in issue #51 at noon;
    *also* are seen in the roll call too."""
    roll(fake, "Sai", *also)
    for_any(fake, path, task, tmp_path, priority)
    assert check(fake, path, root) == [f"task {task}: issue #{ISSUE} opened",
                                       sent_to(task, "Sai")]


# ------------------------------------------------------------- the send

class TestSendForAny:
    def test_it_posts_nothing_and_pauses_the_task(self, fake, path, root,
                                                  task, tmp_path):
        """Rule 1: an order for any helper never goes to GitHub as such."""
        code, out = run(fake, path, "send", task, "--to", "Any", "--order",
                        str(order_file(tmp_path)), "--title", "Fix the parser",
                        "--priority", "P1")
        assert code == 0 and "for any helper (P1)" in out
        assert [c for c in fake.calls if not c.startswith("GET")] == []
        assert status_of(root, task) == "paused"
        assert state(root)["any"] == {task: {
            "priority": "P1", "title": "Fix the parser", "order": ORDER,
            "since": stamp(0), "asked": []}}

    @pytest.mark.parametrize("to", ["any", "Sai"])
    def test_a_token_github_refuses_pauses_nothing(self, fake, path, root,
                                                    task, tmp_path, to):
        """The sign-in is tried before the task is paused, for any helper
        too, and a refused token says how to make another."""
        out = io.StringIO()
        code = lead.main(["--config", str(path), "send", task, "--to", to,
                          "--order", str(order_file(tmp_path)), "--title",
                          "Fix the parser", "--priority", "P2"], out=out,
                         api=fake.url, token=lambda: "a-token-it-refuses",
                         journal=Board(), notify=Slack(),
                         clock=lambda: NOON)
        assert code == REFUSED
        assert "GitHub refused the lead's token" in out.getvalue()
        assert lead.SIGN_IN_DOC in out.getvalue()
        assert status_of(root, task) != "paused"
        assert not lead.state_path(root).exists() or state(root).get(
            "any", {}) == {}

    def test_it_refuses_an_issue_a_task_sent_and_a_bad_priority(
            self, fake, path, root, task, tmp_path):
        code, out = run(fake, path, "send", task, "--to", "any", "--order",
                        str(order_file(tmp_path)), "--issue", "5")
        assert code == REFUSED and "--title, not --issue" in out
        for_any(fake, path, task, tmp_path)
        code, out = run(fake, path, "send", task, "--to", "any", "--order",
                        str(order_file(tmp_path)), "--title", "T")
        assert code == REFUSED and "is for any helper already" in out
        code = lead.send(github.GitHub("fake-token", fake.url),
                         lead.load_lead(path), task, "any",
                         order_file(tmp_path), "T", None, io.StringIO(), Board(), NOON, "P9")
        assert code == REFUSED

    def test_a_title_github_would_refuse_is_refused(self, fake, path, root,
                                                   task, tmp_path):
        """Not retried at every check unseen (review finding)."""
        code, out = run(fake, path, "send", task, "--to", "any", "--order",
                        str(order_file(tmp_path)), "--title", "x" * 257)
        assert code == REFUSED and "at most 256 characters" in out
        code, out = run(fake, path, "send", task, "--to", "any", "--order",
                        str(order_file(tmp_path)), "--title", "x" * 256)
        assert code == 0, out

    def test_a_task_that_does_not_pause_is_not_taken(self, fake, path, root,
                                                     task, tmp_path):
        code, out = run(fake, path, "send", task, "--to", "any", "--order",
                        str(order_file(tmp_path)), "--title", "T",
                        board=Board(works=False))
        assert code == REFUSED and "is not paused" in out
        assert not lead.state_path(root).exists()


# ------------------------------------------------------------- the pick

class TestPick:
    def test_a_seen_free_helper_gets_a_named_order(self, fake, path, root,
                                                   task, tmp_path):
        """Rules 1 and 4: the order names one helper, in an issue of its
        own with the task's title and priority."""
        given(fake, path, root, task, tmp_path)
        issue = fake.issues[ISSUE]
        assert (issue.title, issue.labels, issue.author) == (
            "Fix the parser", ["P2"], OPERATOR[0])
        assert "<!-- tigerharness:task key=" in issue.body
        [order] = lead_says(fake)
        assert order.startswith(mark(ORDER_HEAD, "Sai") + "\n")
        assert order.endswith(ORDER_END) and find_order(order, "Sai") == ORDER
        rec = state(root)["sent"][str(ISSUE)]
        assert (rec["helper"], rec["any"]) == ("Sai", task)
        assert check(fake, path, root, 1) == []

    @pytest.mark.parametrize("why", [
        "not seen", "seen with here v1", "seen two days ago", "outside its "
        "hours", "on another order", "quiet in the last day",
        "asked before", "paused at its usage line", "paused, usage unread"])
    def test_rule_4_passes_over_a_helper(self, fake, path, root, task,
                                         tmp_path, why):
        if why == "not seen":
            roll(fake, "Rukawa")
        elif why == "seen with here v1":
            roll(fake, "Rukawa")
            roll(fake, "Sai", head=HERE_V1_HEAD)
        elif why == "seen two days ago":
            roll(fake, "Rukawa")
            roll(fake, "Sai", day="2026-12-15")
        else:
            # The paused lines are the helper's own (step 5's roll call).
            roll(fake, "Sai", line={
                "on another order": "on #7",
                "paused at its usage line": usage.Hold(
                    (usage_guard.Limit("5-hour", 55.0, at(60)),),
                    (("5-hour", 50),), at(60)).roll_line(),
                "paused, usage unread": usage.Hold().roll_line(),
            }.get(why, "waiting"))
            roll(fake, "Rukawa")
        if why == "outside its hours":  # noon UTC on a Thursday
            assert lead.main(["--config", str(path), "hours", "Sai", "--zone",
                              "UTC", "--hours", "fri 09:00-10:00"],
                             out=io.StringIO()) == 0
        for_any(fake, path, task, tmp_path)
        if why == "quiet in the last day":
            change(root, lambda d: d.setdefault("quiet", {}).update(
                Sai=stamp(-23 * 60)))
        if why == "asked before":
            change(root, lambda d: d["any"][task]["asked"].append("SAI"))
        assert check(fake, path, root)[-1] == sent_to(task, "Rukawa")

    def test_last_seen_paused_is_passed_over_while_unreadable(
            self, fake, path, root, task, tmp_path):
        """By its hours alone, but not one the last good read showed
        paused at its usage line (review finding)."""
        seen = {"day": "2026-12-17", "v2": True}
        lead.write_state(root, {"sent": {}, "reviewed": [], "roll": {
            "issue": ROLL, "seen": {
                "Sai": {**seen, "line": usage.Hold().roll_line(),
                        "account": SAI[0]},
                "Rukawa": {**seen, "line": "waiting",
                           "account": RUKAWA[0]}}}})
        roll(fake)
        for_any(fake, path, task, tmp_path)
        fake.fail_on[f"GET {REPO}/issues/{ROLL}/comments"] = ["500", "500"]
        assert check(fake, path, root)[-1] == sent_to(task, "Rukawa")

    def test_seen_yesterday_and_quiet_a_day_ago_count(self, fake, path, root,
                                                      task, tmp_path):
        roll(fake, "Sai", day="2026-12-16")
        for_any(fake, path, task, tmp_path)
        change(root, lambda d: d.setdefault("quiet", {}).update(
            Sai=stamp(-24 * 60)))
        assert check(fake, path, root)[-1] == sent_to(task, "Sai")

    def test_with_no_helper_free_the_lead_works_it(self, fake, path, root,
                                                   task, tmp_path):
        """Rule 7: then it is the lead's own, and no helper gets it later."""
        roll(fake)
        for_any(fake, path, task, tmp_path)
        slack, board = Slack(), Board()
        assert check(fake, path, root, slack=slack, board=board) == [
            f"task {task}: no helper is free, the lead works it"]
        assert board.calls[-1] == [
            "--journal-dir", str(root), "resume", task, "--by",
            "the helpers check (no helper is free for it, so the lead works "
            "it)"]
        assert status_of(root, task) == "pending"
        assert slack.said == [f"Task {task} (P2): no helper is free for it, "
                              f"so the lead works it itself."]
        roll(fake, "Sai")
        assert check(fake, path, root, 1) == [] and state(root)["any"] == {}
        assert ISSUE not in fake.issues

    def test_a_resume_that_fails_is_said(self, fake, path, root, task,
                                         tmp_path):
        roll(fake)
        for_any(fake, path, task, tmp_path)
        slack, logged = Slack(), Slack()
        check(fake, path, root, slack=slack, board=Board(answer=1),
              logged=logged)
        assert slack.said == [NOT_BACK]
        assert logged.said[1] == (f"Resuming task {task} failed: run "
                                  f"`tigerharness journal resume {task}`.")

    def test_a_resume_a_check_did_not_reach_is_done_at_the_next(
            self, fake, path, root, task, tmp_path):
        """A crash between the record and the board (review finding: the
        task stayed paused, the Operator told the lead works it)."""
        roll(fake)
        check(fake, path, root)
        change(root, lambda d: d.update({"resume": [task]}))
        board = Board()
        check(fake, path, root, 1, board=board)
        assert board.calls == [["--journal-dir", str(root), "resume", task,
                                "--by", "the helpers check (no helper is "
                                "free for it, so the lead works it)"]]
        assert state(root)["resume"] == []

    @pytest.mark.parametrize("left,wait", [(100.0, "30.0"), (35.0, "25.0")])
    def test_the_resume_waits_no_longer_than_the_check_may(
            self, fake, path, root, task, tmp_path, left, wait):
        """The task's lock is waited for at most the journal's own wait,
        and never past the check's end, less a Slack message's time."""
        roll(fake)
        for_any(fake, path, task, tmp_path)
        board = Board()
        lead.check(ck(fake, path, root, now=at(0), board=board,
                      lead_id=OPERATOR[0], lead_login=OPERATOR[1],
                      deadline=left, ticks=lambda: 0.0))
        assert board.calls[-1][-2:] == ["--wait", wait]

    def test_a_resume_the_board_refuses_is_said(self, fake, path, root,
                                                task, tmp_path):
        """A board that raises fails the resume like one that answers no:
        the Operator hears it, and the rest of the check goes on (review
        findings)."""
        roll(fake)
        check(fake, path, root)
        change(root, lambda d: d.update({"resume": [task]}))
        code, out = run(fake, path, "send", task, "--to", "Sai", "--order",
                        str(order_file(tmp_path)), "--title", "T")
        assert code == REFUSED and "is going back on the board" in out

        class Broken(Board):
            def __call__(self, argv):
                raise OSError("the board is away")
        slack, logged = Slack(), Slack()
        check(fake, path, root, 1, board=Broken(), slack=slack, logged=logged)
        assert state(root)["resume"] == []
        assert slack.said == [NOT_BACK]
        assert logged.said == [f"Resuming task {task} failed: run "
                               f"`tigerharness journal resume {task}`."]

    def test_the_record_says_so_before_the_board(self, fake, path, root,
                                                 task, tmp_path):
        """A crash between the two leaves the task paused, never with a
        helper too (review finding: worked twice)."""
        roll(fake)
        for_any(fake, path, task, tmp_path)
        seen = []

        class Looking(Board):
            def __call__(self, argv):
                seen.append((state(root)["any"], state(root)["resume"]))
                return super().__call__(argv)
        check(fake, path, root, board=Looking())
        assert seen == [({}, [task])]

    def test_the_most_urgent_goes_first(self, fake, path, root, task, other,
                                        tmp_path):
        """Rules 8 and 4: P0 before P2, though newer; and a helper is named
        once in a check."""
        roll(fake, "Sai")
        for_any(fake, path, task, tmp_path, "P2")
        for_any(fake, path, other, tmp_path, "P0", minutes=1)
        assert check(fake, path, root, 2) == [
            f"task {other}: issue #{ISSUE} opened", sent_to(other, "Sai"),
            f"task {task}: no helper is free, the lead works it"]

    def test_the_older_goes_first_among_equals(self, fake, path, root, task,
                                               other, tmp_path):
        roll(fake, "Sai")
        for_any(fake, path, other, tmp_path, "P1")
        for_any(fake, path, task, tmp_path, "P1", minutes=1)
        assert check(fake, path, root, 2)[:2] == [
            f"task {other}: issue #{ISSUE} opened", sent_to(other, "Sai")]

    def test_an_order_in_doubt_keeps_its_helper_busy(self, fake, path, root,
                                                     task, other, tmp_path):
        """Rule 4 counts the posts it noted in this check."""
        roll(fake, "Sai")
        for_any(fake, path, task, tmp_path, "P0")
        for_any(fake, path, other, tmp_path, "P1")
        fake.fail_on[f"POST {REPO}/issues/{ISSUE}/comments"] = ["late"]
        assert check(fake, path, root) == [
            f"task {task}: issue #{ISSUE} opened",
            f"task {other}: no helper is free, the lead works it"]

    def test_a_helper_with_a_ready_pull_request_is_free(
            self, fake, path, root, task, other, tmp_path):
        given(fake, path, root, task, tmp_path)
        take(fake)
        fake.issues[ROLL].comments[0] = (SAI[0], f"{mark(HERE_HEAD, 'Sai')}"
                                                 f"\non #{ISSUE} · 2026-12-17")
        fake.pulls = [(f"{SAI[1]}:helper/issue-{ISSUE}", False, "open")]
        for_any(fake, path, other, tmp_path, minutes=1)
        assert check(fake, path, root, 2)[-1] == sent_to(other, "Sai",
                                                          ISSUE + 1)

    def test_a_title_that_would_leak_goes_to_the_operator(
            self, fake, path, root, task, tmp_path):
        roll(fake, "Sai")
        for_any(fake, path, task, tmp_path)
        cfg = lead.load_lead(path)
        lead.write_lead(path, lead.LeadConfig(cfg.repo, cfg.journal,
                                              cfg.helpers, ("parser",)))
        slack, logged = Slack(), Slack()
        [line] = check(fake, path, root, slack=slack, logged=logged)
        assert line.startswith(f"task {task}: goes to the Operator: its "
                               f"title would leak")
        assert ISSUE not in fake.issues and state(root)["any"] == {}
        assert slack.said == [lead.stopped(choose.SECRET)]
        assert "It stays paused" in logged.said[0]


# ------------------------------------------------- posts in doubt (rule 5)

class TestTakenBack:
    """One worker per task: a task the board resumed, finished or lost
    goes to no helper, and its order is withdrawn (review finding)."""

    @staticmethod
    def resume(root, task):
        lead_board = Board()
        lead_board(["--journal-dir", str(root), "resume", task])

    def test_before_it_is_placed(self, fake, path, root, task, tmp_path):
        roll(fake, "Sai")
        for_any(fake, path, task, tmp_path)
        self.resume(root, task)
        slack = Slack()
        assert check(fake, path, root, slack=slack) == [
            f"task {task}: no longer goes to a helper: it is pending on the "
            f"board"]
        assert ISSUE not in fake.issues and state(root)["any"] == {}
        assert slack.said == [f"Task {task} no longer goes to a helper: it "
                              f"is pending on the board."]

    def test_its_order_is_withdrawn_and_goes_to_no_other(
            self, fake, path, root, task, tmp_path):
        given(fake, path, root, task, tmp_path, "P2", "Rukawa")
        take(fake)
        self.resume(root, task)
        assert check(fake, path, root, 1) == [
            f"issue #{ISSUE}: withdrawn from Sai: the lead took its task "
            f"back",
            f"task {task}: no longer goes to a helper: it is pending on the "
            f"board"]
        assert lead_says(fake)[-1].endswith(
            "withdrew this work order from helper Sai: the lead took its "
            "task back.")
        assert check(fake, path, root, 2) == []
        assert state(root)["any"] == {} and state(root)["sent"] == {}
        assert not any("Rukawa" in s for s in lead_says(fake))

    @pytest.mark.parametrize("how", ["done", "gone"])
    def test_one_finished_or_gone_is_ended(self, fake, path, root, task,
                                           tmp_path, how):
        roll(fake, "Sai")
        for_any(fake, path, task, tmp_path)
        folder = root / "active" / task
        if how == "done":
            status = json.loads((folder / "status.json").read_text())
            status["state"] = "done"
            (folder / "status.json").write_text(json.dumps(status))
            folder.rename(root / "done" / task)
        else:
            shutil.rmtree(folder)
        assert check(fake, path, root) == [
            f"task {task}: no longer goes to a helper: it "
            + ("is done on the board" if how == "done"
               else "is gone from the board")]
        assert ISSUE not in fake.issues

    def test_a_status_it_cannot_read_waits(self, fake, path, root, task,
                                           tmp_path):
        roll(fake, "Sai")
        for_any(fake, path, task, tmp_path)
        (root / "active" / task / "status.json").write_text("{")
        assert check(fake, path, root) == []
        assert task in state(root)["any"] and ISSUE not in fake.issues

    def test_a_ready_ones_task_finished_is_no_withdrawal(
            self, fake, path, root, task, tmp_path):
        """Landed, its review finishes the task: the order is the review's,
        and once its issue closes the task ends with no message (review
        finding: "It stays paused" after every landing)."""
        given(fake, path, root, task, tmp_path)
        take(fake)
        fake.pulls = [(f"{SAI[1]}:helper/issue-{ISSUE}", False, "open")]
        [line] = check(fake, path, root, 5)
        assert line.startswith("pull request #1: review task ")
        status = json.loads(
            (root / "active" / task / "status.json").read_text())
        status["state"] = "done"
        (root / "active" / task / "status.json").write_text(
            json.dumps(status))
        fake.issues[ISSUE].state = "closed"
        slack = Slack()
        assert check(fake, path, root, 10, slack=slack) == [
            f"task {task}: ended: its issue #{ISSUE} was closed"]
        assert slack.said == []
        assert not any("withdrew" in s for s in lead_says(fake))

    def test_an_order_not_taken_yet_is_withdrawn_too(self, fake, path, root,
                                                     task, tmp_path):
        given(fake, path, root, task, tmp_path)
        self.resume(root, task)
        assert check(fake, path, root, 1) == [
            f"issue #{ISSUE}: withdrawn from Sai: the lead took its task "
            f"back",
            f"task {task}: no longer goes to a helper: it is pending on the "
            f"board"]
        assert state(root)["any"] == {} and state(root)["sent"] == {}

    def test_an_order_in_doubt_is_not_posted_once_taken_back(
            self, fake, path, root, task, tmp_path):
        """Review finding: an order not shown was posted again."""
        roll(fake, "Sai")
        for_any(fake, path, task, tmp_path)
        fake.fail_on[f"POST {REPO}/issues/{ISSUE}/comments"] = ["500"]
        check(fake, path, root)
        assert state(root)["any"][task]["pending"]["kind"] == "order"
        self.resume(root, task)
        assert check(fake, path, root, 1) == [
            f"task {task}: no longer goes to a helper: it is pending on the "
            f"board"]
        assert lead_says(fake) == [] and state(root)["any"] == {}

    def test_its_issue_closed_says_no_resume(self, fake, path, root, task,
                                             tmp_path):
        """Review finding: "It stays paused" for a task resumed already."""
        given(fake, path, root, task, tmp_path)
        take(fake)
        self.resume(root, task)
        fake.issues[ISSUE].state = "closed"
        slack = Slack()
        assert check(fake, path, root, 1, slack=slack) == [
            f"task {task}: ended: its issue #{ISSUE} was closed"]
        assert slack.said == [f"Task {task} ended: its issue #{ISSUE} was "
                              f"closed."]

    def test_a_status_it_cannot_read_keeps_the_pings(self, fake, path, root,
                                                      task, tmp_path):
        """Review finding: an unreadable status froze a taken order."""
        given(fake, path, root, task, tmp_path, "P0")
        take(fake)
        (root / "active" / task / "status.json").write_text("{")
        assert check(fake, path, root, 15) == [f"task {task}: asked Sai (n=1)"]

    @pytest.mark.parametrize("seen", ["meanwhile", "before"])
    def test_a_ready_ones_task_resumed_stays_the_reviews(
            self, fake, path, root, task, tmp_path, seen):
        """A pull request made ready as the task was resumed is reviewed,
        never withdrawn (review finding: a resume raced it)."""
        given(fake, path, root, task, tmp_path)
        take(fake)
        fake.pulls = [(f"{SAI[1]}:helper/issue-{ISSUE}", False, "open")]
        if seen == "before":
            [line] = check(fake, path, root, 5)
            assert line.startswith("pull request #1: review task ")
        self.resume(root, task)
        lines = check(fake, path, root, 10)
        if seen == "meanwhile":
            [line] = lines
            assert line.startswith("pull request #1: review task ")
        assert not any("withdr" in x for x in lines)
        assert not any("withdrew" in s for s in lead_says(fake))
        assert task in state(root)["any"]


class TestBusy:
    def test_an_ended_order_waiting_for_its_message_keeps_nobody_busy(
            self, fake, path, root, task, other, tmp_path):
        """Review finding: with Slack down, its helper stayed busy, and
        every task went to the lead."""
        roll(fake, "Sai")
        code, out = run(fake, path, "send", other, "--to", "Sai", "--order",
                        str(order_file(tmp_path)), "--title", "T")
        assert code == 0, out
        [number] = [n for n in fake.issues if n != ROLL]
        fake.issues[number].state = "closed"
        check(fake, path, root, slack=Slack(False))
        assert state(root)["sent"][str(number)]["ended"] is True
        for_any(fake, path, task, tmp_path)
        assert check(fake, path, root, 1, slack=Slack(False))[-1] == sent_to(
            task, "Sai", number + 1)


class TestPostsInDoubt:
    def test_an_issue_whose_answer_was_lost_is_found(self, fake, path, root,
                                                     task, tmp_path):
        roll(fake, "Sai")
        for_any(fake, path, task, tmp_path)
        fake.fail_on[f"POST {REPO}/issues"] = ["late"]
        assert check(fake, path, root) == []
        assert check(fake, path, root, 1) == [sent_to(task, "Sai")]
        assert sorted(fake.issues) == [ROLL, ISSUE]

    @pytest.mark.parametrize("trouble", ["500", "raw:[]"])
    def test_an_issue_not_opened_is_opened_at_the_next_check(
            self, fake, path, root, task, tmp_path, trouble):
        roll(fake, "Sai")
        for_any(fake, path, task, tmp_path)
        fake.fail_on[f"POST {REPO}/issues"] = [trouble]
        assert check(fake, path, root) == []
        assert check(fake, path, root, 1) == [
            f"task {task}: issue #{ISSUE} opened", sent_to(task, "Sai")]
        assert sorted(fake.issues) == [ROLL, ISSUE]

    def test_a_strange_list_of_issues_changes_nothing(self, fake, path,
                                                      root, task, tmp_path):
        roll(fake, "Sai")
        for_any(fake, path, task, tmp_path)
        fake.fail_on[f"POST {REPO}/issues"] = ["late"]
        check(fake, path, root)
        fake.fail_on[f"GET {REPO}/issues"] = ["raw:{}"]
        assert check(fake, path, root, 1) == []
        assert state(root)["any"][task]["pending"]["kind"] == "open"

    def test_an_order_whose_answer_was_lost_is_not_posted_again(
            self, fake, path, root, task, tmp_path):
        roll(fake, "Sai")
        for_any(fake, path, task, tmp_path)
        fake.fail_on[f"POST {REPO}/issues/{ISSUE}/comments"] = ["late"]
        assert check(fake, path, root) == [f"task {task}: issue #{ISSUE} "
                                           f"opened"]
        assert check(fake, path, root, 1) == [sent_to(task, "Sai")]
        assert len(lead_says(fake)) == 1

    @pytest.mark.parametrize("trouble", ["500", "raw:[]"])
    def test_an_order_not_posted_is_posted_once(self, fake, path, root,
                                                task, tmp_path, trouble):
        roll(fake, "Sai")
        for_any(fake, path, task, tmp_path)
        fake.fail_on[f"POST {REPO}/issues/{ISSUE}/comments"] = [trouble]
        check(fake, path, root)
        assert check(fake, path, root, 1) == [sent_to(task, "Sai")]
        assert len(lead_says(fake)) == 1  # "raw:" answers without posting

    def test_an_order_in_doubt_for_a_helper_since_removed_goes_to_the_operator(
            self, fake, path, root, task, tmp_path):
        """Its order may stand: naming another helper there would make two
        (review finding)."""
        roll(fake, "Sai", "Rukawa")
        for_any(fake, path, task, tmp_path)
        fake.fail_on[f"POST {REPO}/issues/{ISSUE}/comments"] = ["late"]
        check(fake, path, root)
        cfg = lead.load_lead(path)
        lead.write_lead(path, lead.LeadConfig(cfg.repo, cfg.journal,
                                              cfg.helpers[1:]))
        assert check(fake, path, root, 1) == [
            f"task {task}: goes to the Operator: helper Sai, whose order in "
            f"issue #{ISSUE} is in doubt, is no longer in the list"]

    def test_an_order_in_doubt_past_the_read_limit_goes_to_the_operator(
            self, fake, path, root, task, tmp_path, monkeypatch):
        """Not paused for good, its helper busy (review finding)."""
        roll(fake, "Sai")
        for_any(fake, path, task, tmp_path)
        fake.fail_on[f"POST {REPO}/issues/{ISSUE}/comments"] = ["late"]
        check(fake, path, root)
        monkeypatch.setattr(github, "MAX_PAGES", 1)
        monkeypatch.setattr(github, "PER_PAGE", 2)
        fake.comment(ISSUE, STRANGER[0] + 1, "Spam.")  # 2: at the limit
        start = len(fake.calls)
        assert check(fake, path, root, 1) == [
            f"task {task}: goes to the Operator: its issue #{ISSUE} is past "
            f"the read limit, and the order there may still stand"]
        assert state(root)["any"] == {}
        assert f"GET {REPO}/issues/{ISSUE}/comments" not in fake.calls[start:]

    def test_a_withdrawal_answered_strangely_is_in_doubt(
            self, fake, path, root, task, tmp_path):
        """Rules 2 and 6: not counted as made (review finding: two orders
        stood in the issue)."""
        given(fake, path, root, task, tmp_path, "P2", "Rukawa")
        fake.fail_on[f"POST {REPO}/issues/{ISSUE}/comments"] = ["raw:[]"]
        assert check(fake, path, root, 60) == []
        assert state(root)["any"][task]["pending"]["kind"] == "withdraw"
        assert check(fake, path, root, 61) == [
            f"issue #{ISSUE}: withdrawn from Sai: it was not taken in time",
            sent_to(task, "Rukawa")]

    def test_an_order_that_would_leak_goes_to_the_operator(
            self, fake, path, root, task, tmp_path):
        """A private word added after the send (review finding: posted):
        no issue opens for an order that cannot go."""
        roll(fake, "Sai")
        for_any(fake, path, task, tmp_path)
        cfg = lead.load_lead(path)
        lead.write_lead(path, lead.LeadConfig(cfg.repo, cfg.journal,
                                              cfg.helpers, ("drops",)))
        assert check(fake, path, root) == [
            f"task {task}: goes to the Operator: its order would leak (line "
            f"2: private word 1 of this project)"]
        assert ISSUE not in fake.issues

    def test_a_task_marked_private_after_the_send_goes_to_the_operator(
            self, fake, path, root, task, tmp_path):
        """As ``send`` refuses it: no issue opened, no order posted."""
        roll(fake, "Sai")
        for_any(fake, path, task, tmp_path)
        (root / "active" / task / lead.PRIVATE).touch()
        slack, logged = Slack(), Slack()
        assert check(fake, path, root, slack=slack, logged=logged) == [
            f"task {task}: goes to the Operator: it is marked private"]
        assert ISSUE not in fake.issues and state(root)["any"] == {}
        assert slack.said == [lead.stopped(choose.SECRET)]
        assert "It stays paused" in logged.said[0]

    def test_an_order_whose_task_now_holds_its_words_is_not_given_again(
            self, fake, path, root, task, tmp_path):
        """Each post reads the task's files anew: a re-assign included."""
        given(fake, path, root, task, tmp_path, "P2", "Rukawa")
        with (root / "active" / task / "progress.md").open("a") as fh:
            fh.write(f"\nSent: {ORDER}\n")
        assert check(fake, path, root, 60) == [
            f"issue #{ISSUE}: withdrawn from Sai: it was not taken in time",
            f"task {task}: goes to the Operator: its order holds words of "
            f"its files (line 1 of the order goes on with 8 words in a row "
            f"of progress.md)"]
        assert not any(find_order(s, "Rukawa") for s in lead_says(fake))

    def test_an_order_naming_this_computer_goes_to_the_operator(
            self, fake, path, root, task, tmp_path):
        """One kept from before this check named this computer's folders
        is posted to no helper."""
        from pathlib import Path
        roll(fake, "Sai")
        for_any(fake, path, task, tmp_path)
        change(root, lambda d: d["any"][task].update(
            order=f"Look in {Path.home()} for the log."))
        assert check(fake, path, root)[-1].startswith(
            f"task {task}: goes to the Operator: its order would leak "
            f"(line 1: the home folder")
        assert ISSUE not in fake.issues

    def test_an_order_in_doubt_survives_a_task_file_it_cannot_read(
            self, fake, path, root, task, tmp_path):
        """Rule 5 with the files read anew: an order whose post is in
        doubt and whose task's file cannot be read at the next check is
        posted once, when it can be."""
        roll(fake, "Sai")
        for_any(fake, path, task, tmp_path)
        fake.fail_on[f"POST {REPO}/issues/{ISSUE}/comments"] = ["500"]
        assert check(fake, path, root) == [
            f"task {task}: issue #{ISSUE} opened"]
        brief = root / "active" / task / "task.md"
        brief.chmod(0)
        try:
            assert check(fake, path, root, 1) == []
        finally:
            brief.chmod(0o600)
        assert check(fake, path, root, 2) == [sent_to(task, "Sai")]
        assert len([s for s in lead_says(fake)
                    if find_order(s, "Sai") == ORDER]) == 1
        assert state(root)["any"][task]["asked"] == ["Sai"]

    def test_a_helper_named_as_this_computers_user_gets_its_order(
            self, fake, path, root, task, tmp_path, monkeypatch):
        """Only the task's own words are looked at for this computer's
        names, as ``send`` does: not the order's marker line."""
        monkeypatch.setattr(lead, "_user_name", lambda: "sai")
        given(fake, path, root, task, tmp_path)

    def test_a_title_naming_this_computer_opens_no_issue(
            self, fake, path, root, task, tmp_path):
        from pathlib import Path
        roll(fake, "Sai")
        for_any(fake, path, task, tmp_path)
        change(root, lambda d: d["any"][task].update(
            title=f"Logs in {Path.home()}"))
        assert check(fake, path, root)[-1].startswith(
            f"task {task}: goes to the Operator: its title would leak "
            f"(line 1: the home folder")
        assert ISSUE not in fake.issues

    def test_an_order_that_would_leak_to_the_helper_picked_opens_no_issue(
            self, fake, path, root, task, tmp_path):
        """The order is checked at the issue's opening as it goes to the
        helper picked, its name in it."""
        roll(fake, "Sai")
        for_any(fake, path, task, tmp_path)
        cfg = lead.load_lead(path)
        lead.write_lead(path, lead.LeadConfig(cfg.repo, cfg.journal,
                                              cfg.helpers, ("sai",)))
        assert check(fake, path, root) == [
            f"task {task}: goes to the Operator: its order would leak (line "
            f"1: private word 1 of this project)"]
        assert ISSUE not in fake.issues

    def test_a_task_file_it_cannot_read_waits_for_the_next_check(
            self, fake, path, root, task, tmp_path):
        roll(fake, "Sai")
        for_any(fake, path, task, tmp_path)
        brief = root / "active" / task / "task.md"
        brief.chmod(0)
        try:
            assert check(fake, path, root) == []
            assert ISSUE not in fake.issues and task in state(root)["any"]
        finally:
            brief.chmod(0o600)
        assert check(fake, path, root, 1) == [
            f"task {task}: issue #{ISSUE} opened", sent_to(task, "Sai")]

    def test_a_task_whose_issue_is_gone_goes_to_the_operator(
            self, fake, path, root, task, tmp_path):
        given(fake, path, root, task, tmp_path)
        check(fake, path, root, 60)  # withdrawn; nobody else: the lead
        change(root, lambda d: d.setdefault("any", {}).update({task: {
            "priority": "P2", "title": "T", "order": ORDER, "since": stamp(0),
            "asked": ["Sai"], "issue": ISSUE}}))
        Board()(["--journal-dir", str(root), "stop", task])  # for any again
        del fake.issues[ISSUE]
        assert check(fake, path, root, 61) == []  # not for one 404
        fake.fail_on[f"GET {REPO}"] = ["404"]  # this sign-in lost access
        assert check(fake, path, root, 61 + 480) == []
        assert task in state(root)["any"]
        assert check(fake, path, root, 62 + 480) == [
            f"task {task}: goes to the Operator: its issue #{ISSUE} has been "
            f"gone for 480 minutes"]

    def test_a_good_read_cut_short_in_placing_starts_the_count_again(
            self, fake, path, root, task, tmp_path):
        """Review finding: the record was written only when the task's
        placing ended, not when the check ran out of time."""
        given(fake, path, root, task, tmp_path)
        check(fake, path, root, 60)  # withdrawn; nobody else: the lead
        change(root, lambda d: d.setdefault("any", {}).update({task: {
            "priority": "P0", "title": "T", "order": ORDER, "since": stamp(0),
            "asked": ["Sai"], "issue": ISSUE}}))
        Board()(["--journal-dir", str(root), "stop", task])  # for any again
        read = f"GET {REPO}/issues/{ISSUE}"
        fake.fail_on[read] = ["404", "", "404"]
        check(fake, path, root, 61)
        assert state(root)["any"][task]["gone_since"] == stamp(61)
        start = len(fake.calls)
        c = ck(fake, path, root, now=at(71), lead_id=OPERATOR[0],
               lead_login=OPERATOR[1], deadline=100.0,
               ticks=lambda: 1000.0 * (read in fake.calls[start:]))
        lead.check(c)
        assert c.late and "gone_since" not in state(root)["any"][task]
        assert check(fake, path, root, 91) == []

    def test_a_task_whose_issue_answered_404_once_stays(
            self, fake, path, root, task, tmp_path):
        """Review finding: one stray 404 sent a task to the Operator while
        its order, in doubt, could stand in that issue. Another failure,
        or a good read, starts the count again."""
        given(fake, path, root, task, tmp_path)
        check(fake, path, root, 60)  # withdrawn; nobody else: the lead
        change(root, lambda d: d.setdefault("any", {}).update({task: {
            "priority": "P2", "title": "T", "order": ORDER, "since": stamp(0),
            "asked": ["Sai"], "issue": ISSUE}}))
        Board()(["--journal-dir", str(root), "stop", task])  # for any again
        issue = fake.issues.pop(ISSUE)
        check(fake, path, root, 61)
        assert state(root)["any"][task]["gone_since"] == stamp(61)
        fake.fail_on[f"GET {REPO}/issues/{ISSUE}"] = ["500"]
        check(fake, path, root, 62)
        assert "gone_since" not in state(root)["any"][task]
        check(fake, path, root, 63)
        fake.issues[ISSUE] = issue
        roll(fake, "Sai", "Rukawa")
        check(fake, path, root, 64)
        assert task in state(root)["any"]
        assert "gone_since" not in state(root)["any"][task]


class TestMessages:
    def test_while_slack_fails_the_rest_wait_and_the_oldest_go(
            self, fake, path, root, task, tmp_path):
        """One try a check, not one each; and no file that grows for ever
        (review finding)."""
        roll(fake)
        check(fake, path, root)
        change(root, lambda d: d.update({"tell": [
            {"text": f"m{i}"} for i in range(choose.TELL_MAX + 2)]}))
        tried = []
        check(fake, path, root, slack=lambda text: tried.append(text) or False)
        assert tried == ["m2"]
        assert [m["text"] for m in state(root)["tell"]][:1] == ["m2"]
        assert len(state(root)["tell"]) == choose.TELL_MAX

    def test_a_message_that_fails_is_sent_at_the_next_check(
            self, fake, path, root, task, tmp_path):
        """Review finding: the Operator was never told."""
        roll(fake)
        for_any(fake, path, task, tmp_path)
        check(fake, path, root, slack=Slack(False))
        assert len(state(root)["tell"]) == 1
        slack = Slack()
        check(fake, path, root, 1, slack=slack)
        assert slack.said[0].startswith(f"Task {task} (P2): no helper")
        assert state(root)["tell"] == []

    def test_one_whose_fate_is_unknown_waits_before_it_is_sent_again(
            self, fake, path, root, task, tmp_path):
        roll(fake)
        for_any(fake, path, task, tmp_path)
        check(fake, path, root, slack=lambda text: None)
        slack = Slack()
        check(fake, path, root, 59, slack=slack)
        assert slack.said == []
        check(fake, path, root, 60, slack=slack)
        assert len(slack.said) == 1


# ----------------------------------------------- not taken, and withdrawn

def withdrawal(name: str) -> str:
    return mark(ORDER_HEAD, name)


class TestNotTaken:
    @pytest.mark.parametrize("priority,minutes", [("P0", 30), ("P2", 60)])
    def test_an_order_not_taken_goes_to_the_next_helper(
            self, fake, path, root, task, tmp_path, priority, minutes):
        """Step 3, rules 2 and 3: withdrawn within its waiting time and an
        hour, before another helper is named in the issue."""
        given(fake, path, root, task, tmp_path, priority, "Rukawa")
        assert check(fake, path, root, minutes - 1) == []
        assert check(fake, path, root, minutes) == [
            f"issue #{ISSUE}: withdrawn from Sai: it was not taken in time",
            sent_to(task, "Rukawa")]
        says = lead_says(fake)
        assert says[1].startswith(withdrawal("Sai") + "\nThe lead withdrew")
        assert ORDER_END not in says[1]
        assert find_order(says[2], "Rukawa") == ORDER
        data = state(root)
        assert data["any"][task]["asked"] == ["Sai", "Rukawa"]
        assert data["withdrawn"] == [{"account": SAI[0], "branch":
                                      f"helper/issue-{ISSUE}", "issue": ISSUE,
                                      "at": stamp(minutes)}]
        assert "quiet" not in data

    def test_only_the_account_the_check_signs_in_as_speaks_for_the_lead(
            self, fake, path, root, task, tmp_path):
        """An order's record names no account for the lead: in its issue,
        only the account this check signs in as withdraws or asks, also
        when an older record names another."""
        given(fake, path, root, task, tmp_path)
        assert "lead" not in state(root)["sent"][str(ISSUE)]
        change(root, lambda d: d["sent"][str(ISSUE)].update(lead=4242))
        fake.comment(ISSUE, 4242, f"{withdrawal('Sai')}\nWithdrawn.")
        assert check(fake, path, root, 1) == []
        assert state(root)["sent"][str(ISSUE)]["helper"] == "Sai"

    def test_a_withdrawal_whose_answer_was_lost_is_not_posted_again(
            self, fake, path, root, task, tmp_path):
        given(fake, path, root, task, tmp_path)
        fake.fail_on[f"POST {REPO}/issues/{ISSUE}/comments"] = ["late"]
        assert check(fake, path, root, 60) == []
        assert check(fake, path, root, 61) == [
            f"issue #{ISSUE}: withdrawn from Sai: it was not taken in time",
            f"task {task}: no helper is free, the lead works it"]
        assert len([s for s in lead_says(fake) if "withdrew" in s]) == 1

    def test_a_withdrawal_not_posted_is_posted_again(self, fake, path, root,
                                                     task, tmp_path):
        given(fake, path, root, task, tmp_path)
        fake.fail_on[f"POST {REPO}/issues/{ISSUE}/comments"] = ["500"]
        assert check(fake, path, root, 60) == []
        assert check(fake, path, root, 61)[0] == (
            f"issue #{ISSUE}: withdrawn from Sai: it was not taken in time")
        assert len([s for s in lead_says(fake) if "withdrew" in s]) == 1

    def test_the_lead_works_it_and_says_so_in_the_issue(
            self, fake, path, root, task, tmp_path):
        given(fake, path, root, task, tmp_path)
        check(fake, path, root, 60)
        assert lead_says(fake)[-1] == ("No helper is free for this: the "
                                       "lead works it itself.")

    def test_a_note_or_comment_that_fails_changes_nothing(
            self, fake, path, root, task, tmp_path):
        """The record holds what happened; the messages are best effort."""
        given(fake, path, root, task, tmp_path)
        fake.fail_on[f"POST {REPO}/issues/{ISSUE}/comments"] = ["", "500"]
        assert check(fake, path, root, 60, slack=Slack(False))[-1] == (
            f"task {task}: no helper is free, the lead works it")
        assert state(root)["any"] == {} and "withdrew" in lead_says(fake)[-1]

    def test_a_returned_order_goes_to_the_next_helper(self, fake, path, root,
                                                      task, tmp_path):
        given(fake, path, root, task, tmp_path, "P2", "Rukawa")
        take(fake)
        fake.comment(ISSUE, SAI[0], f"{mark(RETURNED_HEAD, 'Sai')}\nToo big.")
        slack = Slack()
        assert check(fake, path, root, 5, slack=slack) == [
            f"issue #{ISSUE}: Sai gave it back", sent_to(task, "Rukawa")]
        assert slack.said == [f"Task {task} (P2): helper Sai gave it back in "
                              f"issue #{ISSUE} (its reason: https://github.com"
                              f"/owner/project/issues/{ISSUE}); the order went "
                              f"to helper Rukawa, in issue #{ISSUE}."]
        assert [b["helper"] for b in state(root)["back"]] == ["Sai"]

    def test_an_order_withdrawn_by_hand_goes_to_the_next_helper(
            self, fake, path, root, task, tmp_path):
        given(fake, path, root, task, tmp_path, "P2", "Rukawa")
        fake.comment(ISSUE, OPERATOR[0], withdrawal("Sai"))
        assert check(fake, path, root, 5) == [
            f"issue #{ISSUE}: Sai lost it", sent_to(task, "Rukawa")]


# ----------------------------------------------------------------- ping

class TestPing:
    def pinged(self, fake, path, root, task, tmp_path, *also):
        """P0 (30 minutes), taken at noon, pinged at 15, shown at 20."""
        given(fake, path, root, task, tmp_path, "P0", *also)
        take(fake)
        assert check(fake, path, root, 14) == []
        assert check(fake, path, root, 15) == [f"task {task}: asked Sai (n=1)"]
        assert numbered(lead_says(fake)[-1], PING_HEAD, "Sai") == 1
        assert check(fake, path, root, 20) == []
        assert state(root)["sent"][str(ISSUE)]["ping"]["shown"] == stamp(20)

    def answer(self, fake, n, minutes):
        """Sai's one answer comment, holding *n*, made at *minutes*."""
        body = numbered_mark(ANSWER_HEAD, "Sai", n)
        for i, (a, b) in enumerate(fake.issues[ISSUE].comments):
            if a == SAI[0] and ANSWER_HEAD in b:
                fake.issues[ISSUE].comments[i] = (a, body)
                return
        fake.comment(ISSUE, SAI[0], body)
        fake.times[(ISSUE, len(fake.issues[ISSUE].comments))] = stamp(minutes)

    def test_no_answer_sends_the_task_to_the_next_helper(
            self, fake, path, root, task, tmp_path):
        """Rules 10 and 11: a working read half the waiting time after the
        one that showed the ping, with no sign of life."""
        self.pinged(fake, path, root, task, tmp_path, "Rukawa")
        slack = Slack()
        assert check(fake, path, root, 34) == []
        assert check(fake, path, root, 35, slack=slack) == [
            f"issue #{ISSUE}: withdrawn from Sai: it did not answer whether "
            f"it is still there", sent_to(task, "Rukawa")]
        assert slack.said == [f"Task {task} (P0): helper Sai did not answer "
                              f"in issue #{ISSUE}; the order went to helper "
                              f"Rukawa, in issue #{ISSUE}."]
        data = state(root)
        assert data["quiet"] == {"Sai": stamp(35)}
        assert data["withdrawn"][0]["branch"] == f"helper/issue-{ISSUE}"

    def test_an_answer_is_life_and_the_next_ping_edits_the_same_comment(
            self, fake, path, root, task, tmp_path):
        self.pinged(fake, path, root, task, tmp_path)
        self.answer(fake, 1, 22)
        assert check(fake, path, root, 25) == []
        assert check(fake, path, root, 39) == []
        assert check(fake, path, root, 40) == [f"task {task}: asked Sai (n=2)"]
        pings = [s for s in lead_says(fake) if PING_HEAD in s]
        assert len(pings) == 1 and numbered(pings[0], PING_HEAD, "Sai") == 2

    def test_an_answer_to_an_older_ping_is_no_life(self, fake, path, root,
                                                   task, tmp_path):
        self.pinged(fake, path, root, task, tmp_path)
        self.answer(fake, 1, 22)
        check(fake, path, root, 25)
        check(fake, path, root, 40)  # n=2
        check(fake, path, root, 41)  # shown
        assert check(fake, path, root, 56)[0].startswith(
            f"issue #{ISSUE}: withdrawn from Sai")

    def test_a_comment_after_the_ping_is_life(self, fake, path, root, task,
                                              tmp_path):
        self.pinged(fake, path, root, task, tmp_path)
        fake.comment(ISSUE, SAI[0], "Still on it.")
        fake.times[(ISSUE, len(fake.issues[ISSUE].comments))] = stamp(22)
        assert check(fake, path, root, 35) == []
        assert check(fake, path, root, 37) == [f"task {task}: asked Sai (n=2)"]

    def test_a_stranger_answering_is_no_life(self, fake, path, root, task,
                                             tmp_path):
        self.pinged(fake, path, root, task, tmp_path)
        fake.comment(ISSUE, RUKAWA[0], numbered_mark(ANSWER_HEAD, "Sai", 1))
        assert check(fake, path, root, 35)[0].startswith(
            f"issue #{ISSUE}: withdrawn from Sai")

    def test_a_failed_read_is_no_silence(self, fake, path, root, task,
                                         tmp_path):
        """After a failed read, the lead asks again, and the answer half
        starts over: an outage never causes a re-assign."""
        self.pinged(fake, path, root, task, tmp_path)
        fake.fail_on[f"GET {REPO}/issues/{ISSUE}"] = ["500"]
        assert check(fake, path, root, 30) == []
        assert check(fake, path, root, 35) == [f"task {task}: asked Sai (n=2)"]
        assert check(fake, path, root, 36) == []
        assert check(fake, path, root, 50) == []
        assert check(fake, path, root, 51)[0].startswith(
            f"issue #{ISSUE}: withdrawn from Sai")

    def test_a_check_that_reads_nothing_is_a_failed_read(
            self, fake, path, root, task, tmp_path):
        """Each check asks who the lead is first: in an outage that fails,
        and no issue is read (review finding: the first working read after
        it withdrew a helper that could not answer)."""
        self.pinged(fake, path, root, task, tmp_path)
        fake.fail_on["GET /user"] = ["500"]
        with pytest.raises(Unknown):
            lead.check(ck(fake, path, root, now=at(30)))
        assert state(root)["sent"][str(ISSUE)]["ping"]["failed"] is True
        assert check(fake, path, root, 36) == [f"task {task}: asked Sai (n=2)"]

    @pytest.mark.parametrize("failing,cut,failed", [
        (f"{REPO}/issues/{ISSUE}", f"{REPO}/issues/{ISSUE}", [True, True]),
        (f"{REPO}/pulls", f"{REPO}/pulls", [True, True]),
        (f"{REPO}/issues/{ISSUE + 1}", f"{REPO}/issues/{ISSUE + 1}",
         [None, True]),
        (None, f"{REPO}/issues/{ISSUE}", [None, None]),
        ("deleted", f"{REPO}/issues/{ISSUE}", [True, None]),
        ("flooded", f"{REPO}/issues/{ISSUE}", [None]),
        ("lost", REPO, [True, True]),
    ])
    def test_a_check_cut_short_in_an_outage_fails_the_reads_it_missed(
            self, fake, path, root, task, other, tmp_path, failing, cut,
            failed, monkeypatch):
        """Review finding: in an outage that lets the first call through,
        the orders the check did not reach were not marked. One it read is
        not, nor any when nothing failed: then it was only slow."""
        roll(fake, "Sai", "Rukawa")
        for_any(fake, path, task, tmp_path, "P0")
        for_any(fake, path, other, tmp_path, "P0")
        check(fake, path, root)
        take(fake, "Sai", ISSUE)
        take(fake, "Rukawa", ISSUE + 1)
        check(fake, path, root, 15)
        check(fake, path, root, 20)
        if failing == "deleted":  # a 404 is no outage (review finding)
            del fake.issues[ISSUE]
        elif failing == "lost":  # gone long enough, but is the project?
            del fake.issues[ISSUE]
            change(root, lambda d: d["sent"][str(ISSUE)].update(
                {"gone_since": stamp(0)}))
            fake.fail_on[f"GET {REPO}"] = ["404"]
        elif failing == "flooded":  # nor is a flood (review finding)
            monkeypatch.setattr(github, "MAX_PAGES", 1)
            monkeypatch.setattr(github, "PER_PAGE", 2)
            for _ in range(3):
                fake.comment(ISSUE, STRANGER[0] + 1, "Spam.")
        elif failing:
            fake.fail_on[f"GET {failing}"] = ["500"]
        start = len(fake.calls)
        c = ck(fake, path, root, now=at(30), lead_id=OPERATOR[0],
               lead_login=OPERATOR[1], deadline=100.0,
               ticks=lambda: 1000.0 * (f"GET {cut}" in fake.calls[start:]))
        lead.check(c)
        assert c.late
        assert [r["ping"].get("failed") for r in
                state(root)["sent"].values()] == failed

    @pytest.mark.parametrize("trouble,failed", [("500", True), ("slow", None)])
    def test_orders_not_reached_in_an_outage_are_failed_reads(
            self, fake, path, root, task, other, tmp_path, monkeypatch,
            trouble, failed):
        """Review finding: a failed read that took the orders' half left
        the others unmarked, and the first good read after the outage
        withdrew a helper. A flood is no outage: it would start the
        others' answer half again at every check."""
        roll(fake, "Sai", "Rukawa")
        for_any(fake, path, task, tmp_path, "P0")
        for_any(fake, path, other, tmp_path, "P0")
        check(fake, path, root)
        take(fake, "Sai", ISSUE)
        take(fake, "Rukawa", ISSUE + 1)
        check(fake, path, root, 15)
        check(fake, path, root, 20)
        if trouble == "slow":
            monkeypatch.setattr(github, "PER_PAGE", 1)
            slow = f"GET {REPO}/issues/{ISSUE}/comments"
        else:
            fake.fail_on[f"GET {REPO}/issues/{ISSUE}"] = [trouble]
            slow = f"GET {REPO}/issues/{ISSUE}"
        start = len(fake.calls)
        c = ck(fake, path, root, now=at(30), lead_id=OPERATOR[0],
               lead_login=OPERATOR[1], deadline=50.0,
               ticks=lambda: 20.0 * fake.calls[start:].count(slow))
        lead.check(c)
        assert not c.late
        assert f"GET {REPO}/issues/{ISSUE + 1}" not in fake.calls[start:]
        assert state(root)["sent"][str(ISSUE + 1)]["ping"].get(
            "failed") is failed

    def test_a_ping_not_shown_yet_is_not_asked_again_for_it(
            self, fake, path, root, task, tmp_path):
        """Only a shown ping's answer half starts over."""
        given(fake, path, root, task, tmp_path, "P0")
        take(fake)
        assert check(fake, path, root, 15) == [f"task {task}: asked Sai (n=1)"]
        fake.fail_on["GET /user"] = ["500"]
        with pytest.raises(Unknown):
            lead.check(ck(fake, path, root, now=at(16)))
        assert check(fake, path, root, 20) == []
        assert state(root)["sent"][str(ISSUE)]["ping"]["shown"] == stamp(20)

    def test_no_ping_while_the_pull_requests_cannot_be_read(
            self, fake, path, root, task, tmp_path):
        """Rule 6: an unknown answer changes nothing."""
        given(fake, path, root, task, tmp_path, "P0")
        take(fake)
        fake.fail_on[f"GET {REPO}/pulls"] = ["500"]
        assert check(fake, path, root, 15) == []
        assert lead_says(fake)[-1].startswith(mark(ORDER_HEAD, "Sai"))

    def test_a_ping_whose_answer_was_lost_is_not_made_again(
            self, fake, path, root, task, tmp_path):
        given(fake, path, root, task, tmp_path, "P0")
        take(fake)
        fake.fail_on[f"POST {REPO}/issues/{ISSUE}/comments"] = ["late"]
        assert check(fake, path, root, 15) == []
        assert check(fake, path, root, 16) == [f"task {task}: asked Sai (n=1)"]
        assert state(root)["sent"][str(ISSUE)]["ping"]["shown"] == stamp(16)
        assert len([s for s in lead_says(fake) if PING_HEAD in s]) == 1

    @pytest.mark.parametrize("trouble", ["500", "raw:[]"])
    def test_a_ping_not_made_is_made_once(self, fake, path, root, task,
                                          tmp_path, trouble):
        given(fake, path, root, task, tmp_path, "P0")
        take(fake)
        fake.fail_on[f"POST {REPO}/issues/{ISSUE}/comments"] = [trouble]
        assert check(fake, path, root, 15) == []
        assert check(fake, path, root, 16) == [f"task {task}: asked Sai (n=1)"]
        assert len([s for s in lead_says(fake) if PING_HEAD in s]) == 1

    def test_a_ping_a_working_read_lacks_is_made_again(
            self, fake, path, root, task, tmp_path):
        given(fake, path, root, task, tmp_path, "P0")
        take(fake)
        check(fake, path, root, 15)
        fake.issues[ISSUE].hidden = {len(fake.issues[ISSUE].comments)}
        assert check(fake, path, root, 20) == [f"task {task}: asked Sai (n=2)"]

    def test_a_deleted_ping_is_made_anew(self, fake, path, root, task,
                                         tmp_path):
        self.pinged(fake, path, root, task, tmp_path)
        place = len(fake.issues[ISSUE].comments)
        fake.issues[ISSUE].deleted = {place}
        assert check(fake, path, root, 25) == []  # that read fails
        assert check(fake, path, root, 26) == [f"task {task}: asked Sai (n=2)"]
        data = state(root)
        assert data["any"][task]["ping_id"] == ISSUE * 1000 + place + 1
        assert ISSUE * 1000 + place not in data["sent"][str(ISSUE)]["seen"]

    def test_an_order_named_by_hand_is_never_pinged(self, fake, path, root,
                                                    task, tmp_path):
        """Rule 10: only a task for any helper."""
        code, out = run(fake, path, "send", task, "--to", "Sai", "--order",
                        str(order_file(tmp_path)), "--title", "T")
        assert code == 0, out
        take(fake, number=1)
        for minutes in (100, 600, 1500):
            check(fake, path, root, minutes)
        assert not any(PING_HEAD in b for _a, b in fake.issues[1].comments)


# -------------------------------------------------- its pull request

class TestPullRequest:
    def test_one_ready_and_landed_between_two_checks_ends_the_task(
            self, fake, path, root, task, tmp_path):
        """Rule 10: it has been ready (review finding: the lead pinged,
        withdrew, and sent a task that had landed)."""
        given(fake, path, root, task, tmp_path, "P0", "Rukawa")
        take(fake)
        fake.pulls = [(f"{SAI[1]}:fix-parser", False, "closed")]
        fake.pull_extra[1] = {"body": f"Work order: #{ISSUE}",
                              "merged_at": "2026-12-17T12:10:00Z"}
        assert check(fake, path, root, 20) == [
            f"issue #{ISSUE}: its pull request #1 landed"]
        assert not any(PING_HEAD in s for s in lead_says(fake))

    def test_the_closed_ones_are_read_once_a_check(self, fake, path, root,
                                                   task, other, tmp_path):
        roll(fake, "Sai", "Rukawa")
        for_any(fake, path, task, tmp_path)
        for_any(fake, path, other, tmp_path)
        check(fake, path, root)
        take(fake, "Sai", ISSUE)
        take(fake, "Rukawa", ISSUE + 1)
        fake.calls.clear()
        fake.queries.clear()
        check(fake, path, root, 5)
        closed = [q for c, q in zip(fake.calls, fake.queries)
                  if c == f"GET {REPO}/pulls" and q.get("state") == ["closed"]]
        assert len(closed) == 1

    def test_a_strange_list_of_closed_ones_changes_nothing(
            self, fake, path, root, task, tmp_path):
        given(fake, path, root, task, tmp_path, "P0")
        take(fake)
        fake.fail_on[f"GET {REPO}/pulls"] = ["", "raw:{}"]
        assert check(fake, path, root, 20) == []
        assert "failing_since" in state(root)["sent"][str(ISSUE)]

    def test_one_of_a_newer_order_for_the_same_helper_is_not_closed(
            self, fake, path, root, task, tmp_path):
        """Rule 14 is about the withdrawn order only."""
        given(fake, path, root, task, tmp_path)
        check(fake, path, root, 60)  # withdrawn; the lead works it
        code, out = run(fake, path, "send", task, "--to", "Sai", "--order",
                        str(order_file(tmp_path)), "--issue", str(ISSUE),
                        now=at(61))
        assert code == 0, out
        take(fake)
        self.ready(fake, "fix-parser", f"Work order: #{ISSUE}")
        [line] = check(fake, path, root, 62)
        assert line.startswith("pull request #1: review task ")

    def test_one_tried_that_now_answers_a_newer_order_is_reviewed(
            self, fake, path, root, task, tmp_path):
        given(fake, path, root, task, tmp_path)
        check(fake, path, root, 60)
        fake.issue(1, SAI[0], "a pull request", pull_request=True)
        self.ready(fake)
        fake.fail_on[f"PATCH {REPO}/issues/1"] = ["502"]
        check(fake, path, root, 61)
        assert state(root)["close_again"] == [1]
        code, out = run(fake, path, "send", task, "--to", "Sai", "--order",
                        str(order_file(tmp_path)), "--issue", str(ISSUE),
                        now=at(62))
        assert code == 0, out
        take(fake)
        start = len(fake.calls)
        [line] = check(fake, path, root, 63)
        assert line.startswith("pull request #1: review task ")
        assert f"PATCH {REPO}/issues/1" not in fake.calls[start:]

    def test_a_draft_is_closed_too(self, fake, path, root, task, tmp_path):
        """A draft for a withdrawn order is closed while the lead keeps
        the withdrawal: made ready later, it is still no review task."""
        given(fake, path, root, task, tmp_path)
        check(fake, path, root, 60)
        fake.issue(1, SAI[0], "a pull request", pull_request=True)
        self.ready(fake, draft=True)
        assert check(fake, path, root, 61) == [
            "pull request #1: closed, its order was withdrawn"]
        self.ready(fake)
        days = 31 * 24 * 60
        assert check(fake, path, root, days) == []
        assert check(fake, path, root, days + 1) == []
        assert not [p for p in (root / "active").iterdir()
                    if "review" in p.name]

    def ready(self, fake, ref=f"helper/issue-{ISSUE}", body=None,
              draft=False):
        fake.pulls = [(f"{SAI[1]}:{ref}", draft, "open")]
        if body:
            fake.pull_extra[1] = {"body": body}

    @pytest.mark.parametrize("ref,body", [
        (f"helper/issue-{ISSUE}", None), (f"helper/issue-{ISSUE}-2", None),
        ("fix-parser", f"Fixes it.\n\nWork order: #{ISSUE}\n")])
    def test_a_ready_one_ends_the_pings(self, fake, path, root, task,
                                        tmp_path, ref, body):
        given(fake, path, root, task, tmp_path, "P0")
        take(fake)
        self.ready(fake, ref, body)
        [line] = check(fake, path, root, 5)
        assert line.startswith("pull request #1: review task ")
        fake.pulls = [(f"{SAI[1]}:{ref}", True, "open")]  # a draft again
        for minutes in (20, 40, 60):
            assert check(fake, path, root, minutes) == []
        assert not any(PING_HEAD in s for s in lead_says(fake))

    @pytest.mark.parametrize("ref,body", [
        (f"helper/issue-{ISSUE}0", None), ("fix-parser", None),
        ("fix-parser", f"Work order: #{ISSUE}0"),
        ("fix-parser", f"```\nWork order: #{ISSUE}\n```")])
    def test_another_is_not_its_own(self, fake, path, root, task, tmp_path,
                                    ref, body):
        given(fake, path, root, task, tmp_path, "P0")
        take(fake)
        self.ready(fake, ref, body)
        check(fake, path, root, 5)
        assert check(fake, path, root, 15)[-1] == (f"task {task}: asked Sai "
                                                   f"(n=1)")

    @pytest.mark.parametrize("state_", ["open", "closed"])
    @pytest.mark.parametrize("author,owner", [(None, STRANGER[0]),
                                              (STRANGER[0], None)])
    def test_one_its_helper_did_not_open_from_its_own_repository_is_not(
            self, fake, path, root, task, tmp_path, state_, author, owner):
        """Its author and its head's owner are both the helper's account:
        another's, at the order's branch, neither becomes a review task
        nor lands the task, and the pings go on."""
        given(fake, path, root, task, tmp_path, "P0")
        take(fake)
        fake.pulls = [Pull(f"{SAI[1]}:helper/issue-{ISSUE}", False, state_,
                           author=author, owner=owner)]
        fake.pull_extra[1] = {"merged_at": "2026-12-17T12:04:00Z"}
        assert check(fake, path, root, 5) == []
        assert task in state(root)["any"]
        assert check(fake, path, root, 15)[-1] == (f"task {task}: asked Sai "
                                                   f"(n=1)")

    def test_one_landed_ends_the_task(self, fake, path, root, task, tmp_path):
        given(fake, path, root, task, tmp_path, "P0")
        take(fake)
        self.ready(fake)
        check(fake, path, root, 5)
        fake.pulls = [(f"{SAI[1]}:helper/issue-{ISSUE}", False, "closed")]
        fake.pull_extra[1] = {"merged_at": "2026-12-17T12:30:00Z"}
        assert check(fake, path, root, 30) == [
            f"issue #{ISSUE}: its pull request #1 landed"]
        data = state(root)
        assert (data["any"], data["sent"]) == ({}, {})

    def test_one_landed_is_said_once(self, fake, path, root, task, tmp_path):
        """Also when the check ended between the word and the closing."""
        given(fake, path, root, task, tmp_path, "P0")
        take(fake)
        fake.pulls = [(f"{SAI[1]}:helper/issue-{ISSUE}", False, "closed")]
        fake.pull_extra[1] = {"merged_at": "2026-12-17T12:30:00Z"}
        closing = f"PATCH /repos/owner/project/issues/{ISSUE}"
        fake.fail_on = {closing: ["500"] * 9}
        assert check(fake, path, root, 30, logged=Slack()) == []
        fake.fail_on = {}
        assert check(fake, path, root, 40, logged=Slack()) == [
            f"issue #{ISSUE}: its pull request #1 landed"]
        assert [b for b in lead_says(fake) if b.startswith("Done: ")] == [
            "Done: pull request #1 is merged."]

    def test_one_landed_whose_issue_was_closed_by_hand(
            self, fake, path, root, task, tmp_path):
        """No word of a job that stopped (the board pauses it still)."""
        given(fake, path, root, task, tmp_path, "P0")
        take(fake)
        fake.pulls = [(f"{SAI[1]}:helper/issue-{ISSUE}", False, "closed")]
        fake.pull_extra[1] = {"merged_at": "2026-12-17T12:30:00Z"}
        fake.issues[ISSUE].state = "closed"
        slack, logged = Slack(), Slack()
        assert check(fake, path, root, 30, slack=slack, logged=logged) == [
            f"issue #{ISSUE}: its pull request #1 landed"]
        assert slack.said == [] and "is merged." in logged.said[0]
        data = state(root)
        assert (data["any"], data["sent"]) == ({}, {})

    def test_one_closed_unlanded_goes_to_the_next_helper(
            self, fake, path, root, task, tmp_path):
        """Rule 2: the order is withdrawn before another helper is named."""
        given(fake, path, root, task, tmp_path, "P0", "Rukawa")
        take(fake)
        self.ready(fake)
        check(fake, path, root, 5)
        fake.pulls = [(f"{SAI[1]}:helper/issue-{ISSUE}", False, "closed")]
        slack = Slack()
        assert check(fake, path, root, 30, slack=slack) == [
            f"issue #{ISSUE}: withdrawn from Sai: its pull request #1 was "
            f"closed unlanded", sent_to(task, "Rukawa")]
        assert slack.said == [f"Task {task} (P0): helper Sai's pull request "
                              f"#1 was closed unlanded; the order went to "
                              f"helper Rukawa, in issue #{ISSUE}."]
        says = lead_says(fake)
        assert says[-2].startswith(withdrawal("Sai") + "\nThe lead withdrew")
        assert find_order(says[-1], "Rukawa") == ORDER

    def test_a_strange_answer_about_it_changes_nothing(
            self, fake, path, root, task, tmp_path):
        given(fake, path, root, task, tmp_path, "P0")
        take(fake)
        self.ready(fake)
        check(fake, path, root, 5)
        fake.pulls = []
        fake.fail_on[f"GET {REPO}/pulls/1"] = ["raw:[]"]
        assert check(fake, path, root, 30) == []
        assert str(ISSUE) in state(root)["sent"]

    @pytest.mark.parametrize("ref,body", [
        (f"helper/issue-{ISSUE}", None),
        ("fix-parser", f"Work order: #{ISSUE}")])
    def test_one_for_a_withdrawn_order_is_closed_once(
            self, fake, path, root, task, tmp_path, ref, body):
        """Rule 14: never landed, and no review task."""
        given(fake, path, root, task, tmp_path)
        check(fake, path, root, 60)
        fake.issue(1, SAI[0], "a pull request", pull_request=True)
        self.ready(fake, ref, body)
        assert check(fake, path, root, 61) == [
            "pull request #1: closed, its order was withdrawn"]
        assert fake.pulls[0].state == "closed"
        assert "it is not landed" in fake.issues[1].comments[0][1]
        fake.pulls[0] = (f"{SAI[1]}:{ref}", False, "open")  # a list behind
        assert check(fake, path, root, 62) == []
        assert not [p for p in (root / "active").iterdir()
                    if "review" in p.name]

    def test_a_comment_that_fails_still_counts_it_closed(
            self, fake, path, root, task, tmp_path):
        given(fake, path, root, task, tmp_path)
        check(fake, path, root, 60)
        fake.issue(1, SAI[0], "a pull request", pull_request=True)
        self.ready(fake)
        fake.fail_on[f"POST {REPO}/issues/1/comments"] = ["500"]
        assert check(fake, path, root, 61) == [
            "pull request #1: closed, its order was withdrawn"]
        assert fake.pulls[0].state == "closed"
        assert fake.issues[1].comments == []

    @pytest.mark.parametrize("trouble", [
        "403", "404", "410", "422",
        '403 {"message": "Resource not accessible by personal access '
        'token"}', "403 [", "403 []", "403 " + "[" * 2000 + "]" * 2000,
        '403 {"message": "' + "x" * 4096 + ' rate limit"}',
        '403 {"message": ["rate limit"]}', '403 {"message": 5}',
        "403 chunked", "403 unsized"])
    def test_one_github_will_not_let_it_close_is_left_to_the_operator(
            self, fake, path, root, task, tmp_path, trouble,
            deep_json_refused):
        """It is closed as an issue. One GitHub will not let the lead
        close gets one comment saying so, the Operator hears once, and it
        is not tried again, nor ever reviewed."""
        given(fake, path, root, task, tmp_path)
        check(fake, path, root, 60)
        fake.issue(1, SAI[0], "a pull request", pull_request=True)
        self.ready(fake)
        fake.fail_on[f"PATCH {REPO}/issues/1"] = [trouble]
        slack, logged = Slack(), Slack()
        assert check(fake, path, root, 61, slack=slack, logged=logged) == [
            "pull request #1: not closed, GitHub refused; left to the "
            "Operator"]
        assert f"PATCH {REPO}/pulls/1" not in fake.calls
        assert [b for _, b in fake.issues[1].comments] == [choose.LEFT_LINE]
        assert slack.said == [
            "A helper sent in work for a job that was taken back, and GitHub "
            "did not let the lead turn it down. Close it yourself, without "
            "merging it: https://github.com/owner/project/issues/1"]
        assert logged.said[-1] == (
            "Pull request #1 answers a work order the lead withdrew, so it "
            "is never landed. GitHub did not let the lead close it (GitHub "
            f"answered {trouble[:3]}).")
        start = len(fake.calls)
        days = 31 * 24 * 60
        for now in (62, days, days + 1):
            assert check(fake, path, root, now, slack=slack) == []
        assert f"PATCH {REPO}/issues/1" not in fake.calls[start:]
        assert len(fake.issues[1].comments) == 1 and len(slack.said) == 1
        assert not [p for p in (root / "active").iterdir()
                    if "review" in p.name]
        assert bool(deep_json_refused) is trouble.startswith("403 [[")

    def test_a_check_cut_short_after_the_comment_comments_once(
            self, fake, path, root, task, tmp_path, monkeypatch):
        """The refusal is noted, and the Operator's message queued, before
        the comment is posted."""
        given(fake, path, root, task, tmp_path)
        check(fake, path, root, 60)
        fake.issue(1, SAI[0], "a pull request", pull_request=True)
        self.ready(fake)
        fake.fail_on[f"PATCH {REPO}/issues/1"] = ["403"]
        real = github.GitHub.call

        class Cut(BaseException):
            pass

        def call(gh, method, url, *args, **kw):
            answer = real(gh, method, url, *args, **kw)
            if method == "POST" and url.endswith("/issues/1/comments"):
                raise Cut
            return answer
        monkeypatch.setattr(github.GitHub, "call", call)
        slack = Slack()
        with pytest.raises(Cut):
            check(fake, path, root, 61, slack=slack, logged=Slack())
        monkeypatch.setattr(github.GitHub, "call", real)
        for now in (62, 63):
            check(fake, path, root, now, slack=slack, logged=Slack())
        assert [b for _, b in fake.issues[1].comments] == [choose.LEFT_LINE]
        assert len(slack.said) == 1

    @pytest.mark.parametrize("trouble", [
        "502", "429", "403 x-ratelimit-remaining: 0", "403 retry-after: 60",
        '403 {"message": "You have exceeded a secondary rate limit."}',
        '403 {"message": "API Rate Limit exceeded."}', "403 cut",
        "403 chunked cut",
        '422 {"message": "Validation Failed: the endpoint has been '
        'spammed."}'])
    def test_a_close_with_no_answer_is_tried_at_the_next_check(
            self, fake, path, root, task, tmp_path, trouble):
        """No reply, a server's error, or a rate limit: not a refusal."""
        given(fake, path, root, task, tmp_path)
        check(fake, path, root, 60)
        fake.issue(1, SAI[0], "a pull request", pull_request=True)
        self.ready(fake)
        fake.fail_on[f"PATCH {REPO}/issues/1"] = [trouble]
        slack = Slack()
        assert check(fake, path, root, 61, slack=slack) == []
        assert state(root)["close_again"] == [1]
        assert slack.said == [] and fake.issues[1].comments == []
        assert check(fake, path, root, 62, slack=slack) == [
            "pull request #1: closed, its order was withdrawn"]
        assert state(root)["close_again"] == []
        assert state(root)["closed_pulls"] == [1]
        assert [b for _, b in fake.issues[1].comments] == [
            choose.CLOSED_LINE]
        assert slack.said == []

    @pytest.mark.parametrize("broken", [
        TimeoutError("timed out"), http.client.IncompleteRead(b"{"),
        ValueError("read length must be non-negative or -1")])
    def test_a_refusal_whose_answer_breaks_off_is_not_known(self, broken):
        """Whether it marks a rate limit cannot be told: it is tried
        again, as any answer not had."""
        class Body:
            def read(self, size=-1):
                raise broken

            def close(self):
                pass
        exc = urllib.error.HTTPError("https://api.github.com/x", 403, "no",
                                     email.message.Message(), Body())
        assert github._throttled(exc)

    @pytest.mark.parametrize("size,coding,cut", [
        ("\u00b2", None, False), ("9" * 5000, None, True),
        ("0" * 12 + "2", None, False), ("0" * 12 + "3", None, True),
        ("3 \t", None, True), ("3", "identity", True),
        ("3", "Chunked", False)])
    def test_a_refusal_is_held_to_its_length_as_far_as_it_reads(
            self, size, coding, cut):
        """Its two bytes are whole, or cut short, by the length given;
        a chunked answer has none to be held to."""
        headers = email.message.Message()
        headers["Content-Length"] = size
        if coding:
            headers["Transfer-Encoding"] = coding
        exc = urllib.error.HTTPError("https://api.github.com/x", 403, "no",
                                     headers, io.BytesIO(b"{}"))
        assert github._throttled(exc) is cut

    def test_one_with_no_answer_for_a_month_is_still_not_reviewed(
            self, fake, path, root, task, tmp_path):
        given(fake, path, root, task, tmp_path)
        check(fake, path, root, 60)
        fake.issue(1, SAI[0], "a pull request", pull_request=True)
        self.ready(fake)
        fake.fail_on[f"PATCH {REPO}/issues/1"] = ["502"]
        assert check(fake, path, root, 61) == []
        days = 31 * 24 * 60
        fake.fail_on[f"PATCH {REPO}/issues/1"] = ["502", "502"]
        assert check(fake, path, root, days) == []
        assert state(root)["withdrawn"] == []
        assert state(root)["close_again"] == [1]
        assert check(fake, path, root, days + 1) == []
        assert not [p for p in (root / "active").iterdir()
                    if "review" in p.name]
        assert check(fake, path, root, days + 2) == [
            "pull request #1: closed, its order was withdrawn"]

    def test_one_closed_is_never_reviewed_once_its_order_is_forgotten(
            self, fake, path, root, task, tmp_path):
        given(fake, path, root, task, tmp_path)
        check(fake, path, root, 60)
        fake.issue(1, SAI[0], "a pull request", pull_request=True)
        self.ready(fake)
        assert check(fake, path, root, 61) == [
            "pull request #1: closed, its order was withdrawn"]
        self.ready(fake)
        days = 31 * 24 * 60
        assert check(fake, path, root, days) == []
        assert state(root)["withdrawn"] == []
        assert check(fake, path, root, days + 1) == []
        assert not [p for p in (root / "active").iterdir()
                    if "review" in p.name]

    @pytest.mark.parametrize("ref", [f"helper/issue-{ISSUE}-2",
                                     f"helper/issue-{ISSUE}-fix"])
    def test_one_on_another_branch_of_a_withdrawn_order_is_closed(
            self, fake, path, root, task, tmp_path, ref):
        """As a pull request counts for an order, so it counts for one
        withdrawn: on any branch of that order's issue."""
        given(fake, path, root, task, tmp_path)
        check(fake, path, root, 60)
        fake.issue(1, SAI[0], "a pull request", pull_request=True)
        self.ready(fake, ref)
        assert check(fake, path, root, 61) == [
            "pull request #1: closed, its order was withdrawn"]

    def test_one_on_another_issues_branch_is_reviewed(
            self, fake, path, root, task, tmp_path):
        given(fake, path, root, task, tmp_path)
        check(fake, path, root, 60)
        self.ready(fake, f"helper/issue-{ISSUE}0")
        [line] = check(fake, path, root, 61)
        assert line.startswith("pull request #1: review task ")

    def test_another_of_the_helpers_is_reviewed(self, fake, path, root, task,
                                                tmp_path):
        given(fake, path, root, task, tmp_path)
        check(fake, path, root, 60)
        self.ready(fake, "helper/issue-7")
        [line] = check(fake, path, root, 61)
        assert line.startswith("pull request #1: review task ")


# ----------------------------------------------------- reads that fail

class TestReads:
    def test_an_issue_unreadable_past_its_waiting_time_is_told_once(
            self, fake, path, root, task, tmp_path):
        """Rule 16: the order stays."""
        given(fake, path, root, task, tmp_path, "P0")
        take(fake)
        fake.fail_on[f"GET {REPO}/issues/{ISSUE}"] = ["500"] * 4
        slack, logged = Slack(), Slack()
        for minutes in (5, 34, 35, 40):
            check(fake, path, root, minutes, slack=slack, logged=logged)
        assert slack.said == [
            "The lead has not been able to read a job of your helper Sai on "
            "GitHub for 30 minutes. Was its issue deleted or moved, or does "
            "the lead's GitHub token no longer reach the project?"]
        assert logged.said == [
            f"Issue #{ISSUE} (task {task}) has not been readable "
            f"for 30 minutes: deleted, moved, or not in the "
            f"repository of the lead's token? The lead keeps "
            f"trying."]
        assert str(ISSUE) in state(root)["sent"]
        check(fake, path, root, 41)
        assert "failing_since" not in state(root)["sent"][str(ISSUE)]

    def test_an_issue_gone_past_its_waiting_time_goes_to_the_operator(
            self, fake, path, root, task, tmp_path):
        """A 404 is no outage, but no order either (review finding: the
        task and its helper were held for good)."""
        given(fake, path, root, task, tmp_path, "P0")
        take(fake)
        del fake.issues[ISSUE]
        assert check(fake, path, root, 5) == []
        fake.fail_on[f"GET {REPO}"] = ["404"]  # this sign-in lost access
        assert check(fake, path, root, 35) == []
        assert check(fake, path, root, 36) == [
            f"task {task}: goes to the Operator: its issue #{ISSUE} has been "
            f"gone for 30 minutes"]
        assert state(root)["any"] == {} and state(root)["sent"] == {}

    def test_a_good_read_cut_short_starts_the_404_count_again(
            self, fake, path, root, task, tmp_path):
        """Review finding: the count's clear sat where a check that ran
        out of time after the issue read never reached it."""
        given(fake, path, root, task, tmp_path, "P0")
        take(fake)
        read = f"{REPO}/issues/{ISSUE}"
        fake.fail_on[f"GET {read}"] = ["404", "", "404"]
        check(fake, path, root, 5)
        start = len(fake.calls)
        c = ck(fake, path, root, now=at(20), lead_id=OPERATOR[0],
               lead_login=OPERATOR[1], deadline=100.0,
               ticks=lambda: 1000.0 * (f"GET {read}/comments"
                                       in fake.calls[start:]))
        lead.check(c)
        assert c.late
        assert "gone_since" not in state(root)["sent"][str(ISSUE)]
        done = check(fake, path, root, 35)
        assert not any("Operator" in line for line in done)

    def test_one_404_after_other_failures_ends_nothing(
            self, fake, path, root, task, tmp_path):
        """Not "gone for 30 minutes" when only the last read said so
        (review finding: in an outage, the helper would work on while the
        Operator works the task too)."""
        given(fake, path, root, task, tmp_path, "P0")
        take(fake)
        # Another failure, or a good read (""), starts the count again.
        fake.fail_on[f"GET {REPO}/issues/{ISSUE}"] = [
            "500", "404", "500", "404", "", "404", "404", "404", "404"]
        for minutes in (5, 20, 35, 50, 60, 70, 85, 95):
            done = check(fake, path, root, minutes)  # 60: a ping, no more
            assert not any("Operator" in line for line in done), minutes
        assert check(fake, path, root, 100) == [
            f"task {task}: goes to the Operator: its issue #{ISSUE} has been "
            f"gone for 30 minutes"]

    def test_an_issue_too_slow_to_read_leaves_time_for_the_rest(
            self, fake, path, root, task, other, tmp_path, monkeypatch):
        """Under the read limit, its slow pages took each check's time, so
        no other task was placed (review finding). Its read fails, as one
        that cannot be read, and the check goes on."""
        roll(fake, "Sai", "Rukawa")
        for_any(fake, path, task, tmp_path, "P0")
        check(fake, path, root)
        take(fake, "Sai", ISSUE)
        for _ in range(4):
            fake.comment(ISSUE, STRANGER[0] + 1, "Spam.")
        for_any(fake, path, other, tmp_path, "P0", minutes=1)
        monkeypatch.setattr(github, "PER_PAGE", 2)
        page = f"GET {REPO}/issues/{ISSUE}/comments"
        c = ck(fake, path, root, now=at(2), lead_id=OPERATOR[0],
               lead_login=OPERATOR[1], deadline=60.0,
               ticks=lambda: 20.0 * fake.calls.count(page))
        assert lead.check(c)[-1] == sent_to(other, "Rukawa", ISSUE + 1)
        assert not c.late
        assert "failing_since" in state(root)["sent"][str(ISSUE)]

    def test_an_issue_past_the_read_limit_goes_to_the_operator(
            self, fake, path, root, task, tmp_path, monkeypatch):
        given(fake, path, root, task, tmp_path)
        take(fake)
        monkeypatch.setattr(github, "MAX_PAGES", 1)
        monkeypatch.setattr(github, "PER_PAGE", 2)
        slack, logged = Slack(), Slack()
        start = len(fake.calls)
        assert check(fake, path, root, 5, slack=slack, logged=logged)[0] == (
            f"task {task}: goes to the Operator: its issue #{ISSUE} is past "
            f"the read limit, and the order there may still stand")
        # Known by its count: no page read (review finding: a flood of
        # slow pages took each check's time).
        assert f"GET {REPO}/issues/{ISSUE}/comments" not in fake.calls[start:]
        assert state(root)["sent"] == {} and state(root)["any"] == {}
        # The second is the list of issues: this test cuts every read short.
        assert slack.said[0] == lead.stopped(lead.TOO_LONG)
        assert len(slack.said) == 2 and "gets to new ones late" in (
            slack.said[1])
        assert "It stays paused" in logged.said[0]

    def test_a_post_seen_before_that_a_list_lacks_fails_the_read(
            self, fake, path, root, task, tmp_path):
        """Read by its id: still there, the pages shifted."""
        given(fake, path, root, task, tmp_path)
        take(fake)
        check(fake, path, root, 1)
        fake.issues[ISSUE].hidden = {2}
        check(fake, path, root, 2)
        rec = state(root)["sent"][str(ISSUE)]
        assert rec["failing_since"] == stamp(2)
        assert ISSUE * 1000 + 2 in rec["seen"]

    def test_a_post_deleted_is_forgotten_and_only_that_read_fails(
            self, fake, path, root, task, tmp_path):
        given(fake, path, root, task, tmp_path)
        take(fake)
        check(fake, path, root, 1)
        fake.issues[ISSUE].deleted = {2}
        check(fake, path, root, 2)
        rec = state(root)["sent"][str(ISSUE)]
        assert "failing_since" in rec and ISSUE * 1000 + 2 not in rec["seen"]
        check(fake, path, root, 3)
        assert "failing_since" not in state(root)["sent"][str(ISSUE)]

    def test_a_comment_whose_account_was_deleted_stays_known(
            self, fake, path, root, task, tmp_path):
        """It shows another account, and is still in the list: no read
        fails for it."""
        given(fake, path, root, task, tmp_path)
        take(fake)
        check(fake, path, root, 1)
        fake.issues[ISSUE].comments[1] = (12345, mark(TAKEN_HEAD, "Sai"))
        check(fake, path, root, 2)
        assert "failing_since" not in state(root)["sent"][str(ISSUE)]

    def test_a_comment_of_a_strange_shape_fails_the_read(
            self, fake, path, root, task, tmp_path):
        given(fake, path, root, task, tmp_path)
        fake.fail_on[f"GET {REPO}/issues/{ISSUE}/comments"] = [
            'raw:[{"user": {"id": 100}, "body": "x"}]']
        check(fake, path, root, 1)
        assert "failing_since" in state(root)["sent"][str(ISSUE)]

    def test_a_closed_issue_ends_the_task(self, fake, path, root, task,
                                          tmp_path):
        given(fake, path, root, task, tmp_path)
        fake.issues[ISSUE].state = "closed"
        slack = Slack()
        assert check(fake, path, root, 1, slack=slack) == [
            f"task {task}: ended: its issue #{ISSUE} was closed"]
        assert state(root)["any"] == {} and state(root)["sent"] == {}

    def test_an_issue_closed_before_its_next_order_ends_the_task(
            self, fake, path, root, task, tmp_path):
        given(fake, path, root, task, tmp_path)
        check(fake, path, root, 60)  # withdrawn; the lead works it...
        # ...unless a helper was free: put it back as one for any helper.
        change(root, lambda d: d.setdefault("any", {}).update({task: {
            "priority": "P2", "title": "T", "order": ORDER, "since": stamp(0),
            "asked": ["Sai"], "issue": ISSUE}}))
        fake.issues[ISSUE].state = "closed"
        assert check(fake, path, root, 61) == [
            f"task {task}: ended: its issue #{ISSUE} was closed"]

    def test_a_strange_issue_changes_nothing(self, fake, path, root, task,
                                             tmp_path):
        given(fake, path, root, task, tmp_path)
        check(fake, path, root, 60)
        change(root, lambda d: d.setdefault("any", {}).update({task: {
            "priority": "P2", "title": "T", "order": ORDER, "since": stamp(0),
            "asked": ["Sai"], "issue": ISSUE}}))
        fake.fail_on[f"GET {REPO}/issues/{ISSUE}"] = ["raw:[]"]
        assert check(fake, path, root, 61) == []
        assert task in state(root)["any"]

    def test_a_helper_no_longer_listed_sends_it_to_the_operator(
            self, fake, path, root, task, tmp_path):
        given(fake, path, root, task, tmp_path)
        cfg = lead.load_lead(path)
        lead.write_lead(path, lead.LeadConfig(cfg.repo, cfg.journal,
                                              cfg.helpers[1:]))
        assert check(fake, path, root, 1) == [
            f"task {task}: goes to the Operator: the helper of its order in "
            f"issue #{ISSUE} is no longer in the list"]

    def test_an_order_whose_task_is_gone_is_forgotten(self, fake, path, root,
                                                      task, tmp_path):
        given(fake, path, root, task, tmp_path)
        change(root, lambda d: d["any"].clear())
        assert check(fake, path, root, 1) == [
            f"issue #{ISSUE}: its task is gone"]
        assert state(root)["sent"] == {}

    @pytest.mark.parametrize("where,value", [
        ("any", []), ("any.<id>", "../x"), ("any.priority", "P9"),
        ("any.title", " "), ("any.title", 5), ("any.order", ""),
        ("any.since", "noon"), ("any.asked", "Sai"), ("any.asked", ["S ai"]),
        ("any.pending", {"kind": "post", "at": "2026-12-17T12:00:00Z"}),
        ("any.pending", {"kind": "order", "helper": "S ai",
                         "at": "2026-12-17T12:00:00Z"}),
        ("any.pending", {"kind": "ping", "n": 0,
                         "at": "2026-12-17T12:00:00Z"}),
        ("any.pending", {"kind": "withdraw", "why": "x", "quiet": False,
                         "note": "", "branch": "main",
                         "at": "2026-12-17T12:00:00Z"}),
        ("any.pending", {"kind": ["open"]}), ("any.issue", "51"),
        ("any.key", "zz"), ("any.key", "0123456789abcde-"), ("any.note", 5),
        ("any.gone_since", "x"), ("any.ping_id", 0), ("any.ping_n", -1),
        ("sent.any", "../x"), ("sent.ended", "yes"), ("sent.gone_since", 5),
        ("sent.ready", 1), ("sent.seen", ["1"]),
        ("sent.ping", {"n": 1, "at": "2026-12-17T12:00:00Z"}),
        ("sent.ping", {"n": 1, "at": "2026-12-17T12:00:00Z", "shown": "x"}),
        ("sent.ping", {"n": 1, "at": "2026-12-17T12:00:00Z", "shown": None,
                       "failed": "y"}),
        ("sent.answered", {"n": 1}), ("resume", ["../x"]), ("resume", "x"),
        ("roll", []), ("roll.issue", "50"), ("roll.told", [1]),
        ("roll.seen_in", "50"),
        ("roll.own", {"S ai": {"line": "w", "day": "d", "v2": True,
                               "account": 1}}),
        ("roll.seen", {"Sai": {"line": "w", "day": "d", "v2": "yes",
                               "account": 1}}),
        ("withdrawn", [{"account": 1}]),
        ("withdrawn", [{"account": 1, "branch": "helper/issue-1-1",
                        "issue": 1, "at": "2026-12-17T12:00:00Z"}]),
        ("tell", [{"text": 5}]), ("tell", [{"text": "x", "tried": "noon"}]),
        ("quiet", {"Sai": "noon"}), ("quiet", []), ("closed_pulls", ["1"]),
        ("close_again", [0])])
    def test_a_record_field_not_as_written_stops_the_check(
            self, fake, path, root, task, tmp_path, where, value):
        """Every field of a task for any helper is checked when the record
        is read: one not as the check writes it stops the check before it
        reaches GitHub or the board."""
        given(fake, path, root, task, tmp_path)
        data = state(root)
        top, _, field = where.partition(".")
        if top == "any" and field == "<id>":
            data["any"][value] = data["any"].pop(task)
        elif top == "any" and field:
            data["any"][task][field] = value
        elif top == "sent" and field:
            data["sent"][str(ISSUE)][field] = value
        elif top == "roll" and field:
            data["roll"][field] = value
        else:
            data[top] = value
        lead.state_path(root).write_text(json.dumps(data))
        board, start = Board(), len(fake.calls)
        with pytest.raises(github.SetupError,
                           match="is not the lead's record"):
            check(fake, path, root, 1, board=board)
        assert board.calls == [] and fake.calls[start:] == []

    def test_old_withdrawals_are_forgotten_after_30_days(
            self, fake, path, root, task, tmp_path):
        roll(fake)
        lead.write_state(root, {"sent": {}, "reviewed": [], "withdrawn": [
            {"account": 1, "branch": "helper/issue-1", "issue": 1,
             "at": stamp(-31 * 1440)},
            {"account": 2, "branch": "helper/issue-2", "issue": 2,
             "at": stamp(-29 * 1440)},
        ]})
        check(fake, path, root)
        assert [w["account"] for w in state(root)["withdrawn"]] == [2]


# ------------------------------------------------------------ roll call

class TestRollCall:
    def test_the_first_check_opens_it_and_the_next_finds_it(
            self, fake, path, root):
        check(fake, path, root)
        [number] = fake.issues
        issue = fake.issues[number]
        assert ROLL_CALL in issue.body and issue.title == "Roll call of the " \
                                                          "helpers"
        check(fake, path, root, 1)
        assert list(fake.issues) == [number]
        assert state(root)["roll"]["issue"] == number

    def test_one_whose_answer_was_lost_is_found(self, fake, path, root):
        fake.fail_on[f"POST {REPO}/issues"] = ["late"]
        check(fake, path, root)
        assert "issue" not in state(root)["roll"]
        check(fake, path, root, 1)
        assert list(fake.issues) == [1] and state(root)["roll"]["issue"] == 1

    def test_a_strange_answer_opening_it_is_not_noted(self, fake, path, root):
        fake.fail_on[f"POST {REPO}/issues"] = ["raw:[]"]
        check(fake, path, root)
        assert "issue" not in state(root)["roll"]

    def test_a_deleted_one_is_replaced(self, fake, path, root, task,
                                       tmp_path):
        """Not "unreadable" forever (review finding)."""
        check(fake, path, root)
        del fake.issues[1]
        for_any(fake, path, task, tmp_path)
        slack = Slack()
        check(fake, path, root, 1, slack=slack)
        assert fake.issues[1].body.startswith(ROLL_CALL)
        assert state(root)["roll"]["issue"] == 1
        assert not any("cannot be read" in x for x in slack.said)

    def test_none_is_opened_without_helpers(self, fake, tmp_path, root):
        p = tmp_path / "h.json"
        lead.write_lead(p, lead.LeadConfig("owner/project", str(root)))
        check(fake, p, root)
        assert fake.issues == {}

    def test_one_closed_or_not_the_leads_is_not_used(self, fake, path, root,
                                                     task, tmp_path):
        roll(fake, "Sai")
        fake.issue(60, RUKAWA[0], f"{ROLL_CALL}\nA stranger's.")
        fake.comment(60, RUKAWA[0], f"{mark(HERE_HEAD, 'Rukawa')}\nwaiting · "
                                    f"2026-12-17")
        check(fake, path, root)
        assert state(root)["roll"]["issue"] == ROLL
        fake.issues[ROLL].state = "closed"
        fake.issue(70, OPERATOR[0], f"{ROLL_CALL}\nA new one.")
        fake.comment(70, SAI[0], f"{mark(HERE_HEAD, 'Sai')}\nwaiting · "
                                 f"2026-12-17")
        for_any(fake, path, task, tmp_path)
        assert check(fake, path, root, 1)[-1] == sent_to(task, "Sai", 71)
        assert state(root)["roll"]["issue"] == 70

    def test_a_flooded_one_is_closed_and_the_last_good_read_used(
            self, fake, path, root, task, tmp_path, monkeypatch):
        roll(fake, "Sai", "Sai", "Sai")
        lead.write_state(root, {"sent": {}, "reviewed": [], "roll": {
            "issue": ROLL, "seen": {"Sai": {"line": "waiting",
                                            "day": "2026-12-01",
                                            "v2": True, "account": SAI[0]}}}})
        for_any(fake, path, task, tmp_path)
        monkeypatch.setattr(github, "MAX_PAGES", 1)
        monkeypatch.setattr(github, "PER_PAGE", 3)  # 3 comments: at the limit
        slack = Slack()
        start = len(fake.calls)
        assert check(fake, path, root, slack=slack)[-1] == sent_to(task, "Sai")
        assert f"GET {REPO}/issues/{ROLL}/comments" not in fake.calls[start:]
        assert fake.issues[ROLL].state == "closed"
        assert "flooded past what a check can read" in slack.said[0]
        assert "issue" not in state(root)["roll"]

    def test_the_lines_seen_before_a_flood_still_count(
            self, fake, path, root, task, tmp_path):
        """The new roll call starts empty, and helpers write once a day
        (review finding: every task went to the lead until the next
        day)."""
        today = {"line": "waiting", "day": "2026-12-17", "v2": True}
        lead.write_state(root, {"sent": {}, "reviewed": [], "roll": {
            "seen_in": 49, "own": {"Sai": today | {"account": SAI[0]},
                                   "Gone": today | {"account": 7}}}})
        for_any(fake, path, task, tmp_path)
        assert check(fake, path, root)[-1] == sent_to(task, "Sai", 2)
        assert list(state(root)["roll"]["seen"]) == ["Sai"]

    @pytest.mark.parametrize("change", ["another name", "another account"])
    def test_a_carried_line_counts_only_for_the_same_account_and_name(
            self, fake, path, root, task, tmp_path, change):
        """Review finding: one whose account now writes as another name,
        or whose name is listed with another account, never sees the
        order."""
        today = {"line": "waiting", "day": "2026-12-17", "v2": True}
        account = SAI[0] if change == "another name" else 7
        lead.write_state(root, {"sent": {}, "reviewed": [], "roll": {
            "seen_in": 49, "own": {"Sai": today | {"account": account}}}})
        roll(fake)
        if change == "another name":
            fake.comment(ROLL, SAI[0], f"{mark(HERE_HEAD, 'Sakuragi')}\n"
                                       f"waiting · 2026-12-17")
        for_any(fake, path, task, tmp_path)
        assert check(fake, path, root)[-1].endswith("the lead works it")

    def test_a_line_that_changed_name_in_the_same_roll_call_is_gone(
            self, fake, path, root, task, tmp_path):
        """Lines carry over only from an earlier roll call (review
        finding)."""
        roll(fake, "Sai")
        c = ck(fake, path, root, now=at(0), lead_id=OPERATOR[0],
               lead_login=OPERATOR[1])
        data = {"sent": {}, "reviewed": []}
        assert list(choose.read_roll(c, data)) == ["Sai"]
        fake.issues[ROLL].comments[0] = (
            SAI[0], f"{mark(HERE_HEAD, 'Sakuragi')}\nwaiting · 2026-12-17")
        assert choose.read_roll(c, data) == {}

    def test_a_line_gone_from_the_same_roll_call_is_gone(self, fake, path,
                                                        root):
        roll(fake, "Sai")
        c = ck(fake, path, root, now=at(0), lead_id=OPERATOR[0],
               lead_login=OPERATOR[1])
        data = {"sent": {}, "reviewed": []}
        assert list(choose.read_roll(c, data)) == ["Sai"]
        fake.issues[ROLL].deleted.add(1)
        assert choose.read_roll(c, data) == {}

    def test_the_newest_open_roll_call_is_read(self, fake, path, root, task,
                                               tmp_path):
        """Not an older one left open."""
        fake.issue(ROLL - 10, OPERATOR[0], f"{ROLL_CALL}\nWho is around.")
        roll(fake, "Sai")
        for_any(fake, path, task, tmp_path)
        assert check(fake, path, root)[-1] == sent_to(task, "Sai")
        assert state(root)["roll"]["issue"] == ROLL

    def test_a_slow_one_is_closed_as_a_flood(self, fake, path, root, task,
                                             tmp_path, monkeypatch):
        """Under the read limit, but too slow to read in a check (review
        finding: each check ran out of time on it)."""
        roll(fake, "Sai", "Sai", "Sai")
        for_any(fake, path, task, tmp_path)
        monkeypatch.setattr(github, "PER_PAGE", 1)
        page = f"GET {REPO}/issues/{ROLL}/comments"
        slack = Slack()
        c = ck(fake, path, root, now=at(0), lead_id=OPERATOR[0],
               lead_login=OPERATOR[1], slack=slack, deadline=60.0,
               ticks=lambda: 20.0 * fake.calls.count(page))
        lead.check(c)
        assert not c.late and fake.issues[ROLL].state == "closed"
        assert "flooded past what a check can read" in slack.said[0]

    def test_a_flooded_one_that_will_not_close_is_said(
            self, fake, path, root, task, other, tmp_path, monkeypatch):
        roll(fake, "Sai", "Sai", "Sai")
        lead.write_state(root, {"sent": {}, "reviewed": [],
                                "roll": {"issue": ROLL}})
        for_any(fake, path, task, tmp_path)
        monkeypatch.setattr(github, "MAX_PAGES", 1)
        monkeypatch.setattr(github, "PER_PAGE", 3)
        fake.fail_on[f"PATCH {REPO}/issues/{ROLL}"] = ["500", "500"]
        slack = Slack()
        check(fake, path, root, slack=slack)
        assert fake.issues[ROLL].state == "open"
        assert state(root)["roll"]["issue"] == ROLL
        assert "flooded" in slack.said[0]
        for_any(fake, path, other, tmp_path, minutes=1)  # reads it again
        check(fake, path, root, 1, slack=slack)
        assert len([x for x in slack.said if "flooded" in x]) == 1

    def test_one_that_cannot_be_read_is_told_once(self, fake, path, root,
                                                  task, other, tmp_path):
        roll(fake, "Sai")
        lead.write_state(root, {"sent": {}, "reviewed": [], "roll": {
            "issue": ROLL, "seen": {"Rukawa": {"line": "waiting",
                                               "day": "2026-12-01",
                                               "v2": True,
                                               "account": RUKAWA[0]}}}})
        for_any(fake, path, task, tmp_path)
        fake.fail_on[f"GET {REPO}/issues/{ROLL}/comments"] = ["500", "500"]
        slack = Slack()
        assert check(fake, path, root, slack=slack)[-1] == sent_to(task,
                                                                    "Rukawa")
        for_any(fake, path, other, tmp_path, minutes=1)
        check(fake, path, root, 2, slack=slack)  # Rukawa is busy now
        assert slack.said.count("The roll call of the helpers cannot be "
                                "read: helpers are picked by their hours "
                                "meanwhile.") == 1
        assert state(root)["roll"]["told"] == ["unreadable"]
        third = scaffold.new_task(prd_text="# Third\n\nA third brief.",
                                  persona="Ayako",
                                  paths=JournalPaths(root=root)).task_id
        for_any(fake, path, third, tmp_path, minutes=3)
        assert check(fake, path, root, 4)[-1] == sent_to(third, "Sai",
                                                          ISSUE + 1)
        assert state(root)["roll"]["told"] == []

    def test_no_roll_call_found_is_said_once_as_unreadable(
            self, fake, path, root, task, tmp_path):
        roll(fake, "Sai")
        for_any(fake, path, task, tmp_path)
        fake.fail_on[f"GET {REPO}/issues"] = ["500", "500"]
        slack = Slack()
        check(fake, path, root, slack=slack)
        assert slack.said[0].startswith("The roll call of the helpers cannot "
                                        "be read")

    def test_a_name_that_differs_is_told_once(self, fake, path, root, task,
                                              other, tmp_path):
        roll(fake, "Rukawa")
        fake.comment(ROLL, 12345, f"{mark(HERE_HEAD, 'Sai')}\nwaiting · "
                                  f"2026-12-17")  # not an account listed
        fake.comment(ROLL, SAI[0], f"{mark(HERE_HEAD, 'Sakuragi')}\nwaiting · "
                                   f"2026-12-17")
        for_any(fake, path, task, tmp_path)
        slack = Slack()
        assert check(fake, path, root, slack=slack)[-1] == sent_to(task,
                                                                    "Rukawa")
        assert slack.said == [
            "Your helper Sai calls itself Sakuragi on its own computer, so it "
            "never sees a job for Sai. Set it up there again, under the name "
            "Sai."]
        for_any(fake, path, other, tmp_path, minutes=1)
        check(fake, path, root, 2, slack=slack)  # the roll call read again
        assert len([x for x in slack.said if "Sakuragi" in x]) == 1


# ------------------------------------------------------ hours and waiting

class TestHoursAndWaiting:
    def main(self, path, *argv):
        out = io.StringIO()
        code = lead.main(["--config", str(path), *argv], out=out)
        return code, out.getvalue()

    def test_hours_are_set_shown_and_cleared(self, path):
        code, out = self.main(path, "hours", "sai", "--zone", "UTC",
                              "--hours", "fri,sat 22:00-24:00",
                              "--hours", "sun 03:00-05:00")
        assert code == 0 and out.splitlines() == [
            f"Written: {path}",
            "Sai: helper-bot (account 900), looks for work in these hours: "
            "fri,sat 22:00-24:00; sun 03:00-05:00, UTC's time"]
        sai = lead.load_lead(path).helpers[0]
        assert (sai.zone, sai.hours) == ("UTC", ("fri,sat 22:00-24:00",
                                                 "sun 03:00-05:00"))
        assert sai.inside(datetime(2026, 12, 18, 23, tzinfo=timezone.utc)
                          .timestamp())
        assert not sai.inside(NOON)
        code, out = self.main(path, "hours", "Sai")
        assert code == 0 and not out.startswith("Written")
        code, out = self.main(path, "hours", "Sai", "--any-time")
        assert code == 0 and "at any time, UTC's time" in out
        assert lead.load_lead(path).helpers[0].inside(NOON)

    @pytest.mark.parametrize("argv,words", [
        (["Nobody"], "No helper 'Nobody'"),
        (["Sai", "--any-time", "--hours", "mon 09:00-10:00"], "not both"),
        (["Sai", "--zone", "Mars/Olympus"], "no time zone"),
        (["Sai", "--hours", "someday"], "--hours:")])
    def test_hours_refuse(self, path, argv, words):
        before = path.read_text()
        code, out = self.main(path, "hours", *argv)
        assert code == REFUSED and words in out
        assert path.read_text() == before

    def test_waiting_times_are_set_and_shown(self, path):
        code, out = self.main(path, "waiting", "P0", "45")
        assert code == 0 and out.splitlines()[-1] == (
            "Waiting times, in minutes (half to be quiet before the lead "
            "asks, half to answer): P0 45, P1 120, P2 480, P3 1440")
        assert lead.load_lead(path).waiting["P0"] == 45
        code, out = self.main(path, "list")
        assert "P0 45" in out and "looks for work at any time" in out

    @pytest.mark.parametrize("argv", [["P0", "29"], ["P3", "1441"], ["P1"]])
    def test_waiting_refuses_outside_its_bounds(self, path, argv):
        code, out = self.main(path, "waiting", *argv)
        assert code == REFUSED and "from 30 to 1440" in out

    @pytest.mark.parametrize("entry,words", [
        ({"waiting": []}, '"waiting"'), ({"waiting": {"P0": 10}}, '"waiting"'),
        ({"waiting": {"P4": 60}}, '"waiting"'),
        ({"waiting": {"P0": 60.0}}, '"waiting"'),
        ({"zone": "Mars/Olympus"}, "time zone"), ({"hours": "fri"}, "time zone"),
        ({"hours": [1]}, "time zone"), ({"hours": ["someday"]}, "the hours of")])
    def test_the_list_refuses_strange_hours_and_waiting(self, path, entry,
                                                        words):
        data = json.loads(path.read_text())
        if "waiting" in entry:
            data["waiting"] = entry["waiting"]
        else:
            data["helpers"]["Sai"].update(entry)
        path.write_text(json.dumps(data))
        with pytest.raises(lead.SetupError, match=words):
            lead.load_lead(path)

    def test_an_older_list_reads_with_the_defaults(self, path):
        data = json.loads(path.read_text())
        del data["waiting"]
        for h in data["helpers"].values():
            del h["zone"], h["hours"]
        path.write_text(json.dumps(data))
        cfg = lead.load_lead(path)
        assert cfg.waiting == lead.WAITING and cfg.helpers[0].hours == ()
