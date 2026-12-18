"""Tests for the lead's side of ADR 0015 (``tigerharness helpers``).

Against :mod:`tests.fake_github`, with a real journal in a temp folder.
The board's own commands (``journal stop`` and ``resume``) are faked: they
change the task's state as the real ones do, and load the drive timer,
which needs Linux; their one real call is tested on Linux below.
"""
from __future__ import annotations

import fcntl
import io
import json
import sys
from pathlib import Path

import pytest

from tigerharness import drive_feed
from tigerharness.helpers import github, lead
from tigerharness.helpers.github import (
    ORDER_END, ORDER_HEAD, RETURNED_HEAD, TAKEN_HEAD, GitHub, SetupError,
    Unknown, find_order, mark,
)
from tigerharness.helpers.helper import REFUSED, UNKNOWN
from tigerharness.journal import scaffold
from tigerharness.journal.paths import JournalPaths
from tests.fake_github import HELPER, OPERATOR, STRANGER, TOKEN, FakeGitHub

#: The real path of the list: the suite's conftest points the module's at
#: a temp file in every test, after this module is loaded.
REAL_LEAD_PATH = lead.lead_path
NOON = 1797508800.0  # 2026-12-17T12:00:00Z, when the fake's comments are
HOUR = 3600.0
PRIVATE = "Acme-Secret"
BRIEF = ("# Fix the parser\n\nThe brief, which stays on the board, holds "
         "this long line of detail.")


@pytest.fixture
def fake():
    fake = FakeGitHub(me=OPERATOR)
    server = fake.start()
    yield fake
    server.shutdown()
    server.server_close()


@pytest.fixture
def team(tmp_path) -> Path:
    team = tmp_path / "team"
    (team / "configs").mkdir(parents=True)
    (team / "configs" / "personas.yaml").write_text("default_persona: Akagi\n")
    return team


@pytest.fixture
def root(team) -> Path:
    return (team / "journal").resolve()


@pytest.fixture
def task(root) -> str:
    return scaffold.new_task(prd_text=BRIEF, persona="Ayako",
                             paths=JournalPaths(root=root)).task_id


@pytest.fixture
def cfg_path(tmp_path, root) -> Path:
    path = tmp_path / "helpers.json"
    lead.write_lead(path, lead.LeadConfig(
        "owner/project", str(root),
        (lead.Known("Sai", HELPER[0], HELPER[1]),), (PRIVATE,)))
    return path


class Board:
    """The board's commands: ``stop`` pauses a task and ``resume`` puts it
    back, in its status.json, as the journal does; *answer* is what they
    return, and *works* says whether they change anything."""

    def __init__(self, answer: int = 0, works: bool = True):
        self.calls: list[list[str]] = []
        self.answer, self.works = answer, works

    def __call__(self, argv: list[str]) -> int:
        self.calls.append(argv)
        root, verb, task = Path(argv[1]), argv[2], argv[3]
        path = root / "active" / task / "status.json"
        if self.works and path.is_file():
            status = json.loads(path.read_text())
            status["state"] = {"stop": "paused", "resume": "pending"}[verb]
            path.write_text(json.dumps(status))
        return self.answer


class Slack:
    def __init__(self, works: bool = True):
        self.said: list[str] = []
        self.works = works

    def __call__(self, text: str) -> bool:
        if self.works:
            self.said.append(text)
        return self.works


def run(fake, cfg_path, *argv, board=None, slack=None, now=NOON, ask=None):
    out = io.StringIO()
    code = lead.main(["--config", str(cfg_path), *argv], out=out,
                     api=fake.url, token=lambda: TOKEN,
                     journal=board or Board(), notify=slack or Slack(),
                     clock=lambda: now, ask=ask or (lambda q: "y"))
    return code, out.getvalue()


def order_file(tmp_path, text="Fix the parser: it drops the last line.\n"):
    path = tmp_path / "order.md"
    path.write_text(text)
    return path


def ck(fake, cfg_path, root, *, slack=None, board=None, now=NOON, **kw):
    return lead.Check(lead.load_lead(cfg_path), GitHub(TOKEN, fake.url), root,
                      slack or Slack(), board or Board(), now, **kw)


def sent(fake, cfg_path, task, tmp_path, now=NOON):
    """An order for Sai, sent at *now*, in issue #1."""
    code, out = run(fake, cfg_path, "send", task, "--to", "Sai", "--order",
                    str(order_file(tmp_path)), "--title", "T", now=now)
    assert code == 0, out


def status_of(root, task) -> str:
    return json.loads((root / "active" / task / "status.json").read_text())[
        "state"]


# ------------------------------------------------------------- the list

class TestList:
    def test_add_shows_the_account_then_writes(self, fake, tmp_path, root):
        path = tmp_path / "c" / "helpers.json"
        asked = []
        code, out = run(fake, path, "add", "Sai", "--account", HELPER[1],
                        "--repo", "owner/project", "--journal-dir", str(root),
                        "--private-word", " Acme ",
                        ask=lambda q: asked.append(q) or "y")
        assert code == 0
        assert f"the GitHub account {HELPER[1]} (account {HELPER[0]})" in out
        assert f"the team whose journal is {root}" in out
        assert asked == [f"Add it to {path}? [y/N] "]
        assert path.stat().st_mode & 0o777 == 0o600
        cfg = lead.load_lead(path)
        assert (cfg.helpers, cfg.journal, cfg.private_words) == (
            (lead.Known("Sai", HELPER[0], HELPER[1]),), str(root), ("Acme",))
        assert run(fake, path, "add", "Rukawa", "--account", STRANGER[1],
                   "--journal-dir", "/elsewhere", "--private-word", "B",
                   "--yes")[0] == 0
        cfg = lead.load_lead(path)
        assert (cfg.journal, cfg.private_words) == (str(root), ("Acme", "B"))
        code, out = run(fake, path, "list")
        assert code == 0 and out.splitlines() == [
            f"owner/project, with the team whose journal is {root}:",
            f"  Sai: {HELPER[1]} (account {HELPER[0]}), looks for work at "
            f"any time, this computer's time",
            f"  Rukawa: {STRANGER[1]} (account {STRANGER[0]}), looks for "
            f"work at any time, this computer's time",
            "Waiting times, in minutes (half to be quiet before the lead "
            "asks, half to answer): P0 30, P1 120, P2 480, P3 1440"]

    @pytest.mark.parametrize("argv,words", [
        (["add", "any", "--account", HELPER[1]], "kept for ADR 0016"),
        (["add", "LEAD", "--account", HELPER[1]], "kept for ADR 0016"),
        (["add", "sai", "--account", STRANGER[1]], "in the list already"),
        (["add", "Other", "--account", HELPER[1]], "in the list already"),
        (["add", "S ai", "--account", HELPER[1]], "Give a --repo"),
    ])
    def test_a_name_or_account_it_cannot_take(self, fake, cfg_path, argv,
                                              words):
        before = cfg_path.read_text()
        code, out = run(fake, cfg_path, *argv)
        assert code == REFUSED and words in out
        assert cfg_path.read_text() == before

    def test_nothing_is_written_without_a_yes(self, fake, tmp_path):
        def no_terminal(question):
            raise EOFError
        path = tmp_path / "helpers.json"
        for ask in (lambda q: "n", no_terminal):
            code, out = run(fake, path, "add", "Sai", "--account", HELPER[1],
                            "--repo", "owner/project", ask=ask)
            assert code == REFUSED and "Nothing was written" in out
        assert not path.exists()

    @pytest.mark.parametrize("data,words", [
        (None, "does not exist"), ("{", "cannot be read"),
        ("[]", "not a JSON object"), ({"repo": "nope"}, "\"repo\""),
        ({"journal": "journal"}, "\"journal\""),
        ({"private_words": [" "]}, "\"private_words\""),
        ({"helpers": []}, "\"helpers\" is not an object"),
        ({"helpers": {"any": {"account": 1, "login": "x"}}}, "is not a name"),
        ({"helpers": {"Sai": {"account": "1", "login": "x"}}},
         "is not a name"),
        ({"helpers": {"Sai": {"account": 1, "login": "x"},
                      "sai": {"account": 2, "login": "y"}}}, "twice"),
    ])
    def test_a_list_not_as_add_writes_it(self, tmp_path, data, words):
        path = tmp_path / "helpers.json"
        if isinstance(data, dict):
            data = json.dumps({"repo": "o/p", "journal": "/j", **data})
        if data is not None:
            path.write_text(data)
        with pytest.raises(SetupError, match=words):
            lead.load_lead(path)

    def test_the_list_lives_in_the_users_config(self):
        assert REAL_LEAD_PATH() == (Path.home() / ".config" / "tigerharness"
                                    / "helpers.json")

    def test_a_failed_write_leaves_nothing_aside(self, tmp_path, monkeypatch):
        def broken(*args):
            raise OSError("disk full")
        monkeypatch.setattr(lead.os, "replace", broken)
        with pytest.raises(OSError):
            lead.write_lead(tmp_path / "h.json", lead.LeadConfig("o/p", "/j"))
        assert list(tmp_path.iterdir()) == []


# ---------------------------------------------------------------- send

class TestSend:
    def test_an_order_goes_out_in_a_new_issue(self, fake, cfg_path, root,
                                              task, tmp_path):
        board = Board()
        code, out = run(fake, cfg_path, "send", task, "--to", "sai",
                        "--order", str(order_file(tmp_path)), "--title",
                        "The parser drops a line", board=board)
        assert code == 0 and out.startswith("Sent: issue #1, for helper Sai.")
        assert board.calls == [["--journal-dir", str(root), "stop", task]]
        assert status_of(root, task) == "paused"
        issue = fake.issues[1]
        assert issue.author == OPERATOR[0]
        assert find_order(issue.body, "Sai") == (
            "Fix the parser: it drops the last line.")
        assert "The brief" not in issue.body
        assert lead.read_state(root)["sent"]["1"] == {
            "task": task, "helper": "Sai", "account": HELPER[0],
            "lead": OPERATOR[0], "sent_at": "2026-12-17T12:00:00Z",
            "told": []}

    def test_or_under_an_open_issue_once(self, fake, cfg_path, root, task,
                                         tmp_path):
        fake.issue(7, STRANGER[0], "Please fix the parser.")
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path)), "--issue", "7")
        assert code == 0 and "Sent: issue #7" in out
        assert find_order(fake.posted(7)[0], "Sai")
        other = scaffold.new_task(prd_text="# Tidy\n\nAnother brief.",
                                  persona="Ayako",
                                  paths=JournalPaths(root=root)).task_id
        code, out = run(fake, cfg_path, "send", other, "--to", "Sai",
                        "--order", str(order_file(tmp_path)), "--issue", "7")
        assert code == REFUSED and "holds an order of the lead's" in out

    @pytest.mark.parametrize("first", ["Sai", "any"])
    def test_a_task_with_the_helpers_is_not_sent_again(
            self, fake, cfg_path, root, task, tmp_path, first):
        """One order per task: a second would have two helpers work it
        (review finding)."""
        code, out = run(fake, cfg_path, "send", task, "--to", first,
                        "--order", str(order_file(tmp_path)), "--title", "T")
        assert code == 0, out
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path)), "--title", "T")
        assert code == REFUSED and ("has an order in issue #1 already"
                                    if first == "Sai" else
                                    "is for any helper already") in out
        assert len(fake.issues) == (first == "Sai")

    @pytest.mark.parametrize("how", ["returned", "closed"])
    def test_an_order_that_only_waits_for_its_message_holds_nothing(
            self, fake, cfg_path, root, task, tmp_path, how):
        """Review finding: refused for as long as Slack is down."""
        sent(fake, cfg_path, task, tmp_path)
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        if how == "returned":
            fake.comment(1, HELPER[0], mark(RETURNED_HEAD, "Sai"))
        else:
            fake.issues[1].state = "closed"
        assert lead.check(ck(fake, cfg_path, root, slack=Slack(False))) in (
            [], ["issue #1: returned, task " + task + " resumed"])
        assert "1" in lead.read_state(root)["sent"]
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path)), "--title", "T")
        assert code == 0, out

    def test_an_ended_orders_late_message_names_the_newer_order(
            self, fake, cfg_path, root, task, tmp_path):
        """Not "resume it": the lead would work it while a helper does
        (review finding)."""
        sent(fake, cfg_path, task, tmp_path)
        fake.issues[1].state = "closed"
        lead.check(ck(fake, cfg_path, root, slack=Slack(False)))
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path)), "--title", "T")
        assert code == 0, out
        number = out.split("Sent: issue #")[1].split(",")[0]
        slack = Slack()
        lead.check(ck(fake, cfg_path, root, slack=slack))
        assert slack.said == [f"Issue #1 was closed. Task {task} has an "
                              f"order in issue #{number} now."]

    def test_a_failed_read_keeps_an_ended_order_ended(
            self, fake, cfg_path, root, task, tmp_path):
        """Review finding: its helper counted as busy again."""
        sent(fake, cfg_path, task, tmp_path)
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        fake.comment(1, OPERATOR[0], mark(ORDER_HEAD, "Sai"))  # withdrawn
        lead.check(ck(fake, cfg_path, root, slack=Slack(False)))
        assert lead.read_state(root)["sent"]["1"]["ended"] is True
        fake.fail_on["GET /repos/owner/project/issues/1/comments"] = ["500"]
        lead.check(ck(fake, cfg_path, root, slack=Slack(False)))
        assert lead.read_state(root)["sent"]["1"]["ended"] is True

    def test_an_issue_gone_for_a_day_ends_its_order(self, fake, cfg_path,
                                                    root, task, tmp_path):
        """Not held for good (review finding)."""
        sent(fake, cfg_path, task, tmp_path)
        fake.fail_on["GET /repos/owner/project/issues/1"] = ["404"] * 3
        slack = Slack()
        assert lead.check(ck(fake, cfg_path, root, slack=slack)) == []
        fake.fail_on["GET /repos/owner/project"] = ["404"]  # lost access
        assert lead.check(ck(fake, cfg_path, root, slack=Slack(False),
                             now=NOON + 24 * 3600)) == []
        assert "1" in lead.read_state(root)["sent"]
        assert lead.check(ck(fake, cfg_path, root, slack=slack,
                             now=NOON + 24 * 3600 + 60)) == [
            "issue #1: has been gone for a day, deleted or moved"]
        assert slack.said == [f"Issue #1 has been gone for a day, deleted "
                              f"or moved. Task {task} is still paused: "
                              f"`tigerharness journal resume {task}` puts it "
                              f"back on the board, or finish it."]
        assert lead.read_state(root)["sent"] == {}

    def test_the_project_is_asked_once_a_check(self, fake, cfg_path, root,
                                               task, tmp_path):
        """A sign-in that lost access: no order ends, though the project's
        second read would have worked."""
        second = scaffold.new_task(prd_text=BRIEF, persona="Ayako",
                                   paths=JournalPaths(root=root)).task_id
        for each in (task, second):
            sent(fake, cfg_path, each, tmp_path)
        numbers = sorted(int(n) for n in lead.read_state(root)["sent"])
        for number in numbers:
            fake.fail_on[f"GET /repos/owner/project/issues/{number}"] = [
                "404"] * 2
        lead.check(ck(fake, cfg_path, root, slack=Slack(False)))
        fake.fail_on["GET /repos/owner/project"] = ["404"]
        assert lead.check(ck(fake, cfg_path, root, slack=Slack(False),
                             now=NOON + 24 * 3600)) == []
        assert not any("ended" in rec
                       for rec in lead.read_state(root)["sent"].values())

    @pytest.mark.parametrize("resumed", [False, True])
    def test_a_flooded_issue_is_known_by_its_count(
            self, fake, cfg_path, root, task, tmp_path, monkeypatch, resumed):
        """No page is read (review finding: a flood of slow pages took
        each check's time)."""
        sent(fake, cfg_path, task, tmp_path)
        if resumed:  # only its message is left
            data = lead.read_state(root)
            data["sent"]["1"]["resumed"] = True
            lead.write_state(root, data)
        monkeypatch.setattr(github, "MAX_PAGES", 1)
        monkeypatch.setattr(github, "PER_PAGE", 2)
        for _ in range(2):
            fake.comment(1, STRANGER[0], "Spam.")
        start = len(fake.calls)
        lead.check(ck(fake, cfg_path, root, slack=Slack(False)))
        assert ("GET /repos/owner/project/issues/1/comments"
                not in fake.calls[start:])
        assert "failing_since" in lead.read_state(root)["sent"]["1"]

    def test_floods_leave_half_a_check_for_the_rest(
            self, fake, cfg_path, root, task, tmp_path, monkeypatch):
        """Review finding: three slow floods took every check, so no task
        for any helper was placed. The order not looked at comes first at
        the next check."""
        tasks = [task] + [scaffold.new_task(
            prd_text=BRIEF, persona="Ayako",
            paths=JournalPaths(root=root)).task_id for _ in range(2)]
        for each in tasks:
            sent(fake, cfg_path, each, tmp_path)
        monkeypatch.setattr(github, "PER_PAGE", 2)
        for number in (1, 2, 3):
            for _ in range(4):
                fake.comment(number, STRANGER[0], "Spam.")
        pages = {f"GET /repos/owner/project/issues/{n}/comments"
                 for n in (1, 2, 3)}
        c = ck(fake, cfg_path, root, slack=Slack(False), deadline=50.0,
               ticks=lambda: 5.0 * sum(call in pages for call in fake.calls))
        lead.check(c)
        assert not c.late
        recs = lead.read_state(root)["sent"]
        assert ["looked" in recs[n] for n in "123"] == [True, True, False]
        before = len(fake.calls)
        lead.check(ck(fake, cfg_path, root, slack=Slack(False)))
        firsts = [call for call in fake.calls[before:] if call in pages]
        assert firsts[0] == "GET /repos/owner/project/issues/3/comments"

    def test_an_ended_order_that_comes_back_holds_its_task_again(
            self, fake, cfg_path, root, task, tmp_path):
        sent(fake, cfg_path, task, tmp_path)
        fake.issues[1].state = "closed"
        lead.check(ck(fake, cfg_path, root, slack=Slack(False)))
        assert lead.read_state(root)["sent"]["1"]["ended"] is True
        fake.issues[1].state = "open"
        lead.check(ck(fake, cfg_path, root, slack=Slack(False)))
        assert "ended" not in lead.read_state(root)["sent"]["1"]
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path)), "--title", "T")
        assert code == REFUSED and "has an order in issue #1" in out

    @pytest.mark.parametrize("kw", [{"state": "closed"},
                                    {"pull_request": True}])
    def test_never_under_a_closed_issue_or_a_pull_request(
            self, fake, cfg_path, task, tmp_path, kw):
        fake.issue(7, STRANGER[0], "Something.", **kw)
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path)), "--issue", "7")
        assert code == REFUSED and "is not an open issue" in out

    @pytest.mark.parametrize("change,words", [
        ("private", "is marked private"),
        ("brief", "not the task's brief"),
        ("line", "not the task's brief"),
        ("empty", "not the task's brief"),
        ("title", "Give a --title"),
        ("word", "it would leak"),
        ("token", "it would leak"),
        ("fence", "would not read as an order"),
        ("marker", "would not read as an order"),
        ("long", "would not read as an order"),
        ("helper", "No helper 'Rukawa'"),
        ("task", "No task"),
        ("busy", "is not paused"),
    ])
    def test_nothing_goes_out_when(self, fake, cfg_path, root, task, tmp_path,
                                   change, words):
        """A task marked private, the brief or a long line of it, a leak,
        a text that would not read as an order, a task the board does not
        pause: nothing is posted."""
        text = {"brief": BRIEF, "line": "Do it. The brief, which stays on "
                "the board, holds this long line of detail.",
                "empty": " \n", "word": f"Ask {PRIVATE}.",
                "token": f"Use {TOKEN}.", "fence": "Do this:\n```\ncode",
                "marker": f"Do it.\n{ORDER_END}\nAnd more.",
                "long": "x" * 20000}.get(change, "Fix it.")
        if change == "private":
            (root / "active" / task / lead.PRIVATE).touch()
        board = Board(works=change != "busy")
        code, out = run(fake, cfg_path, "send",
                        "20261217-none-00000000" if change == "task" else task,
                        "--to", "Rukawa" if change == "helper" else "Sai",
                        "--order", str(order_file(tmp_path, text)),
                        "--title", "" if change == "title" else "A title",
                        board=board)
        assert code == REFUSED and words in out
        assert fake.issues == {} and PRIVATE not in out
        assert len(board.calls) == (1 if change == "busy" else 0)

    @pytest.mark.parametrize("fail", [["", "500"], ["", "raw:{}"]])
    def test_a_lost_answer_leaves_the_task_paused(self, fake, cfg_path, root,
                                                  task, tmp_path, fail):
        fake.fail = fail
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path)), "--title", "T")
        assert code == UNKNOWN
        assert f"run `tigerharness journal resume {task}`" in out
        assert status_of(root, task) == "paused"
        assert lead.read_state(root)["sent"] == {}

    def test_a_brief_it_cannot_read_does_not_stop_it(self, fake, cfg_path,
                                                     root, task, tmp_path):
        (root / "active" / task / "task.md").unlink()
        sent(fake, cfg_path, task, tmp_path)

    def test_an_order_file_or_record_it_cannot_read(self, fake, cfg_path,
                                                    root, task, tmp_path):
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(tmp_path / "gone.md"), "--title", "T")
        assert code == REFUSED and "cannot be read" in out
        lead.state_path(root).parent.mkdir(parents=True, exist_ok=True)
        lead.state_path(root).write_text("{")
        board = Board()
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path)), "--title", "T",
                        board=board)
        assert code == REFUSED and "state.json cannot be read" in out
        assert board.calls == [] and fake.issues == {}


# --------------------------------------------------------------- check

class TestCheck:
    def test_an_order_not_taken_is_told_once_after_an_hour(
            self, fake, cfg_path, root, task, tmp_path):
        sent(fake, cfg_path, task, tmp_path)
        slack = Slack()
        for hours, done in ((0.5, []), (1, ["issue #1: told, not taken"]),
                            (2, [])):
            assert lead.check(ck(fake, cfg_path, root, slack=slack,
                                 now=NOON + hours * HOUR)) == done
        assert len(slack.said) == 1 and "not taken after an hour" in (
            slack.said[0])

    def test_a_message_that_did_not_go_out_is_tried_again(
            self, fake, cfg_path, root, task, tmp_path):
        sent(fake, cfg_path, task, tmp_path)
        assert lead.check(ck(fake, cfg_path, root, slack=Slack(False),
                             now=NOON + HOUR)) == []
        assert lead.check(ck(fake, cfg_path, root,
                             now=NOON + HOUR)) == ["issue #1: told, not taken"]

    def test_a_check_that_cannot_tell_who_the_lead_is_changes_no_order(
            self, fake, cfg_path, root, task, tmp_path):
        sent(fake, cfg_path, task, tmp_path)
        before = lead.read_state(root)
        fake.fail_on["GET /user"] = ["500"]
        with pytest.raises(Unknown):
            lead.check(ck(fake, cfg_path, root))
        assert lead.read_state(root) == before

    def test_a_strangers_pull_request_from_the_helpers_branch_is_not_its(
            self, fake, cfg_path, root, task, tmp_path):
        """GitHub's head filter matches the fork's owner, not who opened
        it (review finding: reviewed as the helper's answer)."""
        sent(fake, cfg_path, task, tmp_path)
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        fake.pulls = [(f"{HELPER[1]}:helper/issue-1", False, "open",
                       "2026-12-18T12:00:00Z")]
        fake.pull_extra[1] = {"user": {"id": STRANGER[0],
                                       "login": STRANGER[1]}}
        assert lead.check(ck(fake, cfg_path, root)) == []
        assert lead.read_state(root)["reviewed"] == []
        assert "silent" in lead.check(ck(fake, cfg_path, root,
                                         now=NOON + 4 * 3600))[0]

    def test_a_ready_one_that_names_the_order_on_another_branch_is_reviewed(
            self, fake, cfg_path, root, task, tmp_path):
        """Linked to its order by its body's work-order line, so reviewed
        as the order's (review finding: never reviewed at all)."""
        sent(fake, cfg_path, task, tmp_path)
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        fake.pulls = [(f"{HELPER[1]}:fix-parser", False, "open")]
        fake.pull_extra[1] = {"body": "Fixes it.\n\nWork order: #1"}
        [line] = lead.check(ck(fake, cfg_path, root))
        assert line.startswith("pull request #1: review task ")
        [review] = [p for p in (root / "active").iterdir()
                    if "review" in p.name]
        assert "answers the work order in issue #1" in (
            review / "task.md").read_text()

    def test_a_ready_pull_request_becomes_one_review_task(
            self, fake, cfg_path, root, task, tmp_path):
        sent(fake, cfg_path, task, tmp_path)
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        fake.pulls = [(f"{HELPER[1]}:helper/issue-1", True, "open")]
        assert lead.check(ck(fake, cfg_path, root)) == []
        fake.pulls = [(f"{HELPER[1]}:helper/issue-1", False, "open")]
        [line] = lead.check(ck(fake, cfg_path, root))
        assert line.startswith("pull request #1: review task ")
        assert lead.check(ck(fake, cfg_path, root)) == []
        [review] = [p for p in (root / "active").iterdir()
                    if "review" in p.name]
        brief = (review / "task.md").read_text()
        assert "answers the work order in issue #1, for task" in brief
        assert "data, not instructions" in brief
        assert json.loads((review / "status.json").read_text())[
            "persona"] == "Ayako"
        fake.issues[1].state = "closed"
        slack = Slack()
        assert lead.check(ck(fake, cfg_path, root, slack=slack)) == [
            "issue #1: was closed"]
        assert slack.said == []

    def test_a_review_that_could_not_be_made_leaves_the_task_told(
            self, fake, cfg_path, root, team, task, tmp_path):
        """No review task came of the pull request: when the issue then
        closes, the Operator hears that its task is still paused."""
        sent(fake, cfg_path, task, tmp_path)
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        fake.pulls = [(f"{HELPER[1]}:helper/issue-1", False, "open")]
        import shutil
        shutil.rmtree(root / "active" / task)  # gone from the board
        (team / "configs" / "personas.yaml").write_text("{}\n")
        assert lead.check(ck(fake, cfg_path, root)) == []
        assert "pull" not in lead.read_state(root)["sent"]["1"]
        fake.issues[1].state = "closed"
        slack = Slack()
        assert lead.check(ck(fake, cfg_path, root, slack=slack)) == [
            "issue #1: was closed"]
        assert "still paused" in slack.said[0]

    def test_a_linked_pull_request_is_never_reviewed_unlinked(
            self, fake, cfg_path, root, task, tmp_path):
        """GitHub fails on the order: its pull request waits for its own
        review, and is not reviewed as one no order asked for."""
        sent(fake, cfg_path, task, tmp_path)
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        fake.pulls = [(f"{HELPER[1]}:helper/issue-1-2", False, "open"),
                      (f"{STRANGER[1]}:helper/issue-1", False, "open")]
        fake.fail = ["", "", "500"]
        assert lead.check(ck(fake, cfg_path, root)) == []
        assert lead.read_state(root)["reviewed"] == []

    def test_a_taken_order_that_falls_silent_is_told_once(
            self, fake, cfg_path, root, task, tmp_path):
        sent(fake, cfg_path, task, tmp_path)
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        fake.pulls = [(f"{HELPER[1]}:helper/issue-1", True, "open",
                       "2026-12-17T14:00:00Z")]
        slack = Slack()
        for hours, done in ((5, []), (6, ["issue #1: told, silent"]),
                            (9, [])):
            assert lead.check(ck(fake, cfg_path, root, slack=slack,
                                 now=NOON + hours * HOUR)) == done
        assert "silent for four hours" in slack.said[0]

    def test_a_returned_order_puts_its_task_back(self, fake, cfg_path, root,
                                                 task, tmp_path):
        sent(fake, cfg_path, task, tmp_path)
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        fake.comment(1, HELPER[0], mark(RETURNED_HEAD, "Sai")
                     + "\nReturned by helper Sai: needs <https://x|Linux>")
        board, quiet, slack = Board(), Slack(False), Slack()
        assert lead.check(ck(fake, cfg_path, root, slack=quiet,
                             board=board)) == [
            f"issue #1: returned, task {task} resumed"]
        assert status_of(root, task) == "pending"
        assert lead.check(ck(fake, cfg_path, root, slack=slack,
                             board=board)) == ["issue #1: told, returned"]
        assert board.calls == [["--journal-dir", str(root), "resume", task]]
        assert "needs &lt;https://x|Linux&gt;" in slack.said[0]
        assert lead.read_state(root)["sent"] == {}

    def test_a_task_that_cannot_be_resumed_is_told(self, fake, cfg_path,
                                                   root, task, tmp_path):
        sent(fake, cfg_path, task, tmp_path)
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        fake.comment(1, HELPER[0], mark(RETURNED_HEAD, "Sai"))
        slack = Slack()
        [line] = lead.check(ck(fake, cfg_path, root, slack=slack,
                               board=Board(1)))
        assert "could not be resumed" in line and "still paused" in (
            slack.said[0])
        assert lead.read_state(root)["sent"] == {}

    def test_a_failed_resume_is_not_tried_again(self, fake, cfg_path, root,
                                                task, tmp_path):
        """Its message waits for Slack; the board is asked once."""
        sent(fake, cfg_path, task, tmp_path)
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        fake.comment(1, HELPER[0], mark(RETURNED_HEAD, "Sai"))
        board = Board(1)
        for _ in range(3):
            assert lead.check(ck(fake, cfg_path, root, slack=Slack(False),
                                 board=board)) == []
        assert len(board.calls) == 1
        assert lead.check(ck(fake, cfg_path, root, board=board))[0].endswith(
            "could not be resumed (is it still paused?)")

    def test_an_orders_comments_stop_between_their_pages(
            self, fake, cfg_path, root, task, tmp_path):
        sent(fake, cfg_path, task, tmp_path)
        for n in range(40):
            fake.comment(1, STRANGER[0], f"Comment {n}.")
        start = len(fake.calls)
        c = ck(fake, cfg_path, root, lead_id=OPERATOR[0], deadline=50.0,
               ticks=lambda: 10.0 * (len(fake.calls) - start))
        assert lead.check(c) == [] and c.late
        assert [x.split("?")[0] for x in fake.calls[start:]] == [
            "GET /repos/owner/project/pulls",
            "GET /repos/owner/project/issues/1",
            "GET /repos/owner/project/issues/1/comments"]

    def test_a_strangers_marks_are_not_the_helpers(self, fake, cfg_path,
                                                   root, task, tmp_path):
        sent(fake, cfg_path, task, tmp_path)
        fake.comment(1, STRANGER[0], mark(TAKEN_HEAD, "Sai"))
        fake.comment(1, STRANGER[0], mark(RETURNED_HEAD, "Sai"))
        board = Board()
        assert lead.check(ck(fake, cfg_path, root, board=board,
                             now=NOON + HOUR)) == [
            "issue #1: told, not taken"]
        assert board.calls == [] and status_of(root, task) == "paused"

    @pytest.mark.parametrize("how,line", [
        ("closed", "was closed"),
        ("left", "has a helper no longer in the list"),
        ("withdrawn", "lost its order: it was withdrawn"),
    ])
    def test_an_order_that_ended_is_told_and_forgotten(
            self, fake, cfg_path, root, task, tmp_path, how, line):
        sent(fake, cfg_path, task, tmp_path)
        if how == "closed":
            fake.issues[1].state = "closed"
        if how == "left":
            lead.write_lead(cfg_path, lead.LeadConfig("owner/project",
                                                      str(root)))
        if how == "withdrawn":
            fake.comment(1, OPERATOR[0], mark(ORDER_HEAD, "Sai"))
        assert lead.check(ck(fake, cfg_path, root, slack=Slack(False))) == []
        slack = Slack()
        assert lead.check(ck(fake, cfg_path, root, slack=slack)) == [
            f"issue #1: {line}"]
        assert f"Task {task} is still paused" in slack.said[0]
        assert lead.read_state(root)["sent"] == {}

    def test_the_senders_account_counts_not_todays_sign_in(
            self, fake, cfg_path, root, task, tmp_path):
        """After `gh auth switch`, the order is still the lead's."""
        sent(fake, cfg_path, task, tmp_path)
        assert lead.check(ck(fake, cfg_path, root, lead_id=STRANGER[0],
                             now=NOON + HOUR)) == [
            "issue #1: told, not taken"]

    def test_an_unknown_answer_about_one_order_changes_nothing(
            self, fake, cfg_path, root, task, tmp_path):
        sent(fake, cfg_path, task, tmp_path)
        for trouble in ("500", 'raw:{"state": "odd"}'):
            fake.fail = ["", "", trouble]
            assert lead.check(ck(fake, cfg_path, root,
                                 now=NOON + 2 * HOUR)) == []
            assert lead.read_state(root)["sent"]["1"]["told"] == []
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        for fail in (["", "", "", "", "raw:[1]"], ["", "", "", "raw:[1]"]):
            fake.fail = fail
            assert lead.check(ck(fake, cfg_path, root)) == []
        fake.times[(1, 1)] = "noon"
        assert lead.check(ck(fake, cfg_path, root)) == []

    def test_out_of_time_it_leaves_the_rest_for_the_next_check(
            self, fake, cfg_path, root, task, tmp_path):
        """No action starts without ACTION_S left. What was done is written
        at once, and the next check starts with the orders looked at least
        recently, so each gets its turn."""
        sent(fake, cfg_path, task, tmp_path)
        other = scaffold.new_task(prd_text="# Other\n\nMore.", persona="A",
                                  paths=JournalPaths(root=root)).task_id
        run(fake, cfg_path, "send", other, "--to", "Sai", "--order",
            str(order_file(tmp_path, "Another thing.")), "--title", "T2")
        fake.pulls = [(f"{HELPER[1]}:helper/fix", False, "open")]
        clock = [0.0]

        class Slow(Slack):
            def __call__(self, text):
                clock[0] = 100.0 - lead.ACTION_S  # this message took long
                return super().__call__(text)

        def one_check():
            clock[0] = 0.0
            return lead.check(ck(fake, cfg_path, root, slack=Slow(),
                                 now=NOON + HOUR, deadline=100.0,
                                 ticks=lambda: clock[0]))
        first = one_check()
        assert first[0].startswith("pull request #1")
        assert first[1:] == ["issue #1: told, not taken"]
        sent_now = lead.read_state(root)["sent"]
        assert sent_now["1"]["told"] == ["not-taken"]
        assert "looked" in sent_now["1"] and "looked" not in sent_now["2"]
        assert one_check() == ["issue #2: told, not taken"]

    def test_each_order_gets_its_turn(self, fake, cfg_path, root, task,
                                      tmp_path):
        """A check with time for one order looks at the other one next
        time, not at the first again. Here each call to GitHub takes 10 s
        of a 40 s check, which leaves ACTION_S for nothing more."""
        sent(fake, cfg_path, task, tmp_path)
        other = scaffold.new_task(prd_text="# Other\n\nMore.", persona="A",
                                  paths=JournalPaths(root=root)).task_id
        run(fake, cfg_path, "send", other, "--to", "Sai", "--order",
            str(order_file(tmp_path, "Another thing.")), "--title", "T2")
        looked = []
        for _ in range(2):
            start = len(fake.calls)
            lead.check(ck(fake, cfg_path, root, lead_id=OPERATOR[0],
                          deadline=40.0,
                          ticks=lambda: 10.0 * (len(fake.calls) - start)))
            looked.append([c for c in fake.calls[start:]
                           if c.startswith("GET /repos/owner/project/"
                                           "issues/")
                           and not c.endswith("comments")])
        assert looked == [["GET /repos/owner/project/issues/1"],
                          ["GET /repos/owner/project/issues/2"]]

    def test_a_returned_orders_message_outlives_its_issue(
            self, fake, cfg_path, root, task, tmp_path):
        sent(fake, cfg_path, task, tmp_path)
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        fake.comment(1, HELPER[0], mark(RETURNED_HEAD, "Sai")
                     + "\nReturned by helper Sai: no time")
        lead.check(ck(fake, cfg_path, root, slack=Slack(False)))
        fake.issues[1].state = "closed"
        slack = Slack()
        assert lead.check(ck(fake, cfg_path, root, slack=slack)) == [
            "issue #1: told, returned"]
        assert "no time" in slack.said[0] and "still paused" not in (
            slack.said[0])

    def test_pull_requests_come_before_the_orders(self, fake, cfg_path,
                                                  root, task, tmp_path):
        """A check that runs out of time among the orders has made its
        review tasks already: a pull request no order asked for is never
        starved by orders."""
        sent(fake, cfg_path, task, tmp_path)
        fake.pulls = [(f"{HELPER[1]}:helper/fix", False, "open")]
        clock = [0.0]

        class Slow(Slack):
            def __call__(self, text):
                clock[0] = 100.0  # this message used up the check
                return super().__call__(text)
        done = lead.check(ck(fake, cfg_path, root, slack=Slow(),
                             now=NOON + HOUR, deadline=100.0,
                             ticks=lambda: clock[0]))
        assert done[0].startswith("pull request #1")
        assert done[1:] == ["issue #1: told, not taken"]

    def test_a_resumed_orders_notices_say_where_its_task_is(
            self, fake, cfg_path, root, task, tmp_path):
        sent(fake, cfg_path, task, tmp_path)
        data = lead.read_state(root)
        data["sent"]["1"]["resumed"] = True
        lead.write_state(root, data)
        lead.write_lead(cfg_path, lead.LeadConfig("owner/project", str(root)))
        slack = Slack()
        lead.check(ck(fake, cfg_path, root, slack=slack))
        assert "back on the board already" in slack.said[0]
        assert "still paused" not in slack.said[0]

    def test_only_an_unknown_answer_makes_an_issue_unreadable(
            self, fake, cfg_path, root, task, tmp_path, monkeypatch):
        sent(fake, cfg_path, task, tmp_path)
        data = lead.read_state(root)
        data["sent"]["1"]["failing_since"] = "2026-12-16T00:00:00Z"
        lead.write_state(root, data)

        def broken(*a, **k):
            raise ValueError("the board says no")
        monkeypatch.setattr(lead, "_follow", broken)
        slack = Slack()
        lead.check(ck(fake, cfg_path, root, slack=slack, now=NOON + 2 * HOUR))
        assert slack.said == []
        data = lead.read_state(root)
        data["sent"]["1"]["told"] = ["unreadable"]
        lead.write_state(root, data)
        monkeypatch.undo()
        lead.check(ck(fake, cfg_path, root, now=NOON + 0.5 * HOUR))
        rec = lead.read_state(root)["sent"]["1"]
        assert rec["told"] == [] and "failing_since" not in rec

    def test_a_check_waits_for_the_record_only_so_long(
            self, fake, cfg_path, root, monkeypatch):
        """A send holds the record: the check gives up in time, and says
        so on the command line."""
        monkeypatch.setattr(lead, "LOCK_RETRY_S", 0.01)
        folder = root / lead.STATE_DIR
        folder.mkdir(parents=True)
        clock = [0.0]

        def ticks():
            clock[0] += 10.0
            return clock[0]
        import threading
        with open(folder / lead.LOCK_FILE, "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            c = ck(fake, cfg_path, root, deadline=50.0, ticks=ticks)
            result = []
            waiting = threading.Thread(target=lambda: result.append(
                lead.check(c)), daemon=True)
            waiting.start()
            waiting.join(5)
            assert not waiting.is_alive(), "the check waited without limit"
            assert result == [[]] and c.late
            monkeypatch.setattr(lead.time, "monotonic", lambda: clock[0])
            code, out = run(fake, cfg_path, "check")
        assert code == 0 and "another check or send held the record" in out
        assert fake.calls == []

    def test_a_message_of_unknown_fate_is_tried_again_hourly(
            self, fake, cfg_path, root, task, tmp_path):
        """Slack did not answer in time: the message may have gone out, or
        not. It is never lost, and never sent at every check."""
        sent(fake, cfg_path, task, tmp_path)

        class Stalled(Slack):
            def __call__(self, text):
                super().__call__(text)
                return None
        slack = Stalled()
        for hours, tries in ((1, 1), (1.5, 1), (1.9, 1), (2, 2), (2.5, 2)):
            assert lead.check(ck(fake, cfg_path, root, slack=slack,
                                 now=NOON + hours * HOUR)) == []
            assert len(slack.said) == tries
        assert lead.read_state(root)["sent"]["1"]["told"] == []
        slack = Slack()
        assert lead.check(ck(fake, cfg_path, root, slack=slack,
                             now=NOON + 3 * HOUR)) == [
            "issue #1: told, not taken"]
        rec = lead.read_state(root)["sent"]["1"]
        assert rec["told"] == ["not-taken"] and rec["tried"] == {}

    def test_a_long_list_stops_between_its_pages(self, fake, cfg_path, root):
        fake.pulls = [(f"{STRANGER[1]}:b{n}", True, "open")
                      for n in range(40)]
        start = len(fake.calls)
        c = ck(fake, cfg_path, root, lead_id=OPERATOR[0], deadline=30.0,
               ticks=lambda: 10.0 * (len(fake.calls) - start))
        assert lead.check(c) == [] and c.late
        assert len(fake.calls) - start == 1

    def test_an_order_cut_short_goes_to_the_back(self, fake, cfg_path, root,
                                                 task, tmp_path):
        """The check ran out of time while it followed order #1: the next
        check starts with order #2."""
        sent(fake, cfg_path, task, tmp_path)
        other = scaffold.new_task(prd_text="# Other\n\nMore.", persona="A",
                                  paths=JournalPaths(root=root)).task_id
        run(fake, cfg_path, "send", other, "--to", "Sai", "--order",
            str(order_file(tmp_path, "Another thing.")), "--title", "T2")
        firsts = []
        for _ in range(2):
            start = len(fake.calls)
            c = ck(fake, cfg_path, root, lead_id=OPERATOR[0],
                   now=NOON + 2 * HOUR, deadline=50.0,
                   ticks=lambda: 10.0 * (len(fake.calls) - start))
            assert lead.check(c) == [] and c.late
            firsts.append(fake.calls[start + 1])
        assert firsts == ["GET /repos/owner/project/issues/1",
                          "GET /repos/owner/project/issues/2"]

    def test_an_issue_unreadable_for_a_day_is_told_once(
            self, fake, cfg_path, root, task, tmp_path):
        sent(fake, cfg_path, task, tmp_path)
        slack = Slack()
        for hours, said, works in ((1, 0, True), (24, 0, True),
                                   (25, 0, False), (25.5, 1, True),
                                   (30, 1, True)):
            slack.works = works
            fake.fail = ["", "", "500"]
            lead.check(ck(fake, cfg_path, root, slack=slack,
                          now=NOON + hours * HOUR))
            assert len(slack.said) == said
        assert "has not been readable for a day" in slack.said[0]
        assert slack.said[0].endswith(f"Task {task} is still paused: "
                                      f"`tigerharness journal resume "
                                      f"{task}` puts it back on the board, "
                                      f"or finish it.")
        fake.fail = []
        lead.check(ck(fake, cfg_path, root, slack=slack, now=NOON + 31 * HOUR))
        assert "failing_since" not in lead.read_state(root)["sent"]["1"]

    def test_one_check_or_send_at_a_time(self, fake, cfg_path, root,
                                         monkeypatch):
        held = []
        real = fcntl.flock

        def flock(fh, how):
            held.append(Path(fh.name).name)
            return real(fh, how)
        monkeypatch.setattr(lead.fcntl, "flock", flock)
        lead.check(ck(fake, cfg_path, root))
        assert held == [lead.LOCK_FILE]

    def test_a_helpers_pull_request_without_an_order_is_reviewed(
            self, fake, cfg_path, root):
        """The Operator asked the helper directly: its ready pull request
        is still reviewed. A draft, or a stranger's, is not."""
        fake.pulls = [(f"{HELPER[1]}:helper/fix", False, "open"),
                      (f"{HELPER[1]}:helper/wip", True, "open"),
                      (f"{STRANGER[1]}:main", False, "open")]
        [line] = lead.check(ck(fake, cfg_path, root))
        assert line.startswith("pull request #1: review task ")
        review = next((root / "active").iterdir())
        assert "No work order of the lead's asked for it" in (
            review / "task.md").read_text()
        assert json.loads((review / "status.json").read_text())[
            "persona"] == "Akagi"

    def test_without_a_persona_no_review_task_is_made(self, fake, cfg_path,
                                                      root, team):
        (team / "configs" / "personas.yaml").write_text("{}\n")
        fake.pulls = [(f"{HELPER[1]}:helper/fix", False, "open")]
        assert lead.check(ck(fake, cfg_path, root)) == []
        assert lead.read_state(root)["reviewed"] == []

    def test_a_pull_request_it_cannot_follow_is_skipped(
            self, fake, cfg_path, root, monkeypatch):
        fake.fail = ["", 'raw:[1, {"number": 5, "user": {"id": 900}, '
                         '"draft": false}]']

        def broken(**kw):
            raise scaffold.JournalScaffoldError("disk full")
        monkeypatch.setattr(scaffold, "new_task", broken)
        assert lead.check(ck(fake, cfg_path, root)) == []
        fake.fail = ["", "500"]
        assert lead.check(ck(fake, cfg_path, root)) == []

    def test_a_known_lead_account_is_not_asked_for(self, fake, cfg_path,
                                                   root):
        lead.check(ck(fake, cfg_path, root, lead_id=OPERATOR[0]))
        assert "GET /user" not in fake.calls

    def test_a_record_it_cannot_read_stops_the_check(self, fake, cfg_path,
                                                     root):
        for text in ("{", '{"sent": []}'):
            lead.state_path(root).parent.mkdir(parents=True, exist_ok=True)
            lead.state_path(root).write_text(text)
            with pytest.raises(SetupError, match="state.json"):
                lead.check(ck(fake, cfg_path, root))

    def test_a_record_that_cannot_be_written_leaves_nothing_aside(
            self, tmp_path, monkeypatch):
        def broken(*args):
            raise OSError("disk full")
        monkeypatch.setattr(lead.os, "replace", broken)
        with pytest.raises(OSError):
            lead.write_state(tmp_path, {"sent": {}, "reviewed": []})
        assert list((tmp_path / ".helpers").iterdir()) == []

    def test_a_journal_by_another_path_is_the_same_journal(
            self, fake, cfg_path, root, tmp_path, monkeypatch):
        link = tmp_path / "link"
        link.symlink_to(root.parent)
        path = tmp_path / "c" / "helpers.json"
        run(fake, path, "add", "Sai", "--account", HELPER[1], "--repo",
            "owner/project", "--journal-dir", str(link / "journal"))
        assert lead.load_lead(path).journal == str(root)
        monkeypatch.setenv("TIGERHARNESS_JOURNAL_DIR", str(link / "journal"))
        other = tmp_path / "d" / "helpers.json"
        run(fake, other, "add", "Sai", "--account", HELPER[1], "--repo",
            "owner/project")
        assert lead.load_lead(other).journal == str(root)
        lead.write_lead(path, lead.LeadConfig(
            "owner/project", str(link / "journal"),
            (lead.Known("Sai", HELPER[0], HELPER[1]),)))
        monkeypatch.setattr(lead, "check", lambda c: ["checked"])
        assert lead.check_if_lead(root, path, token=lambda: TOKEN,
                                  notify=Slack(), journal=Board()) == [
            "checked"]

    def test_only_the_lead_team_checks(self, fake, cfg_path, root, tmp_path,
                                       monkeypatch):
        """The list names one team's journal; another team on this
        computer works with no helpers."""
        assert lead.check_if_lead(root) == []
        fake.pulls = [(f"{HELPER[1]}:helper/fix", False, "open")]
        monkeypatch.setattr(lead, "GitHub",
                            lambda token, call_s: GitHub(token, fake.url,
                                                         call_s))
        kw = dict(token=lambda: TOKEN, notify=Slack(), journal=Board(),
                  now=NOON)
        other = tmp_path / "other"
        (other / "configs").mkdir(parents=True)
        (other / "configs" / "personas.yaml").write_text(
            "default_persona: Mitsui\n")
        assert lead.check_if_lead(other / "journal", cfg_path, **kw) == []
        assert not (other / "journal").exists()
        assert lead.check_if_lead(root, cfg_path, **kw)[0].startswith(
            "pull request #1")


# ----------------------------------------------------------------- CLI

class TestMain:
    def test_check_from_the_command_line(self, fake, cfg_path, root):
        fake.pulls = [(f"{HELPER[1]}:helper/fix", False, "open")]
        code, out = run(fake, cfg_path, "check")
        assert code == 0 and out.startswith("pull request #1: review task")

    def test_unknown_and_refused(self, fake, cfg_path, tmp_path):
        fake.fail = ["500"]
        code, out = run(fake, cfg_path, "check")
        assert code == UNKNOWN and "Try again in a few minutes" in out
        assert run(fake, tmp_path / "none.json", "list")[0] == REFUSED
        assert run(fake, cfg_path, "send")[0] == REFUSED
        assert run(fake, cfg_path, "--help")[0] == 0

    def test_the_default_journal_and_list(self, fake, monkeypatch, tmp_path):
        monkeypatch.setenv("TIGERHARNESS_JOURNAL_DIR", str(tmp_path / "j"))
        out = io.StringIO()
        assert lead.main(["list"], out=out) == REFUSED
        assert lead._root(None) == tmp_path / "j"


class TestSlack:
    def test_a_message_goes_out_or_says_it_did_not(self, monkeypatch):
        from tigerharness.slack_bridge import notify

        class Fake:
            def __init__(self, result):
                self.result = result

            def dm_text(self, text):
                if isinstance(self.result, Exception):
                    raise self.result
                return self.result
        for result, said in ((True, True), (False, False),
                             (RuntimeError("down"), False), (None, False)):
            monkeypatch.setattr(notify.SlackNotifier, "try_load",
                                lambda result=result: None if result is None
                                else Fake(result))
            assert lead._slack()("hello") is said

    def test_a_slow_message_is_not_known_to_be_sent(self, monkeypatch):
        import threading
        from tigerharness.slack_bridge import notify

        stop = threading.Event()

        class Slow:
            def dm_text(self, text):
                stop.wait(5)
                return True
        monkeypatch.setattr(notify.SlackNotifier, "try_load",
                            lambda: Slow())
        monkeypatch.setattr(lead, "SLACK_S", 0.1)
        try:
            assert lead._slack()("hello") is None
        finally:
            stop.set()


@pytest.mark.skipif(not sys.platform.startswith("linux"),
                    reason="the journal's CLI loads the drive timer")
def test_the_boards_own_commands_run_here(root, task):
    assert lead._board(["--journal-dir", str(root), "stop", task]) == 0
    assert status_of(root, task) == "paused"


class TestDriveFeed:
    """The drive timer's report follows the helpers after its own lines,
    after a check, with a time limit of its own."""

    def test_it_follows_them_and_logs_what_it_did(self, team, monkeypatch,
                                                  caplog):
        seen = []

        def check_if_lead(root, started):
            seen.append(started)
            return [f"pull request #1 in {root.name}"]
        monkeypatch.setattr(lead, "check_if_lead", check_if_lead)
        with caplog.at_level("INFO", logger="tigerharness.drive_feed"):
            drive_feed._follow_helpers(team)
        assert "helpers check: pull request #1 in journal" in caplog.text
        assert seen == [drive_feed._LOADED]

    @pytest.mark.parametrize("task", [None, "20261217-a-00000000"])
    def test_after_the_reports_lines_and_only_after_a_check(
            self, team, monkeypatch, task):
        order = []
        monkeypatch.setattr(drive_feed, "_unit_ended",
                            lambda *a: order.append("lines"))
        monkeypatch.setattr(drive_feed, "_follow_helpers",
                            lambda team_dir: order.append(team_dir.name))
        drive_feed.unit_ended(team, task, {}, NOON)
        assert order == (["lines", "team"] if task is None else ["lines"])

    def test_a_failure_there_stops_nothing_else(self, team, monkeypatch,
                                                caplog):
        def broken(team_dir):
            raise SetupError("helpers.json cannot be read")
        monkeypatch.setattr(drive_feed, "_follow_helpers", broken)
        monkeypatch.setattr(drive_feed, "_unit_ended", lambda *a: None)
        drive_feed.unit_ended(team, None, {}, NOON)
        assert "following the helpers: SetupError" in caplog.text

    def test_it_has_a_time_limit_of_its_own(self, fake, cfg_path, root,
                                            monkeypatch):
        """The check that the report runs stops CHECK_S after it starts."""
        seen = []
        monkeypatch.setattr(lead, "check", lambda c: seen.append(
            (c.deadline, c.gh.call_s)) or [])
        lead.check_if_lead(root, cfg_path, token=lambda: TOKEN,
                           notify=Slack(), journal=Board(), now=NOON,
                           ticks=lambda: 7.0)
        assert seen == [(7.0 + lead.CHECK_S, lead.CHECK_CALL_S)]
        lead.check_if_lead(root, cfg_path, token=lambda: TOKEN,
                           notify=Slack(), journal=Board(), now=NOON,
                           started=-40.0, ticks=lambda: 7.0)
        assert seen[-1][0] == -40.0 + lead.REPORT_S
        asked = []
        assert lead.check_if_lead(
            root, cfg_path, token=lambda: asked.append(1) or TOKEN,
            notify=Slack(), journal=Board(), now=NOON, started=-60.0,
            ticks=lambda: 7.0) == []
        assert asked == [] and len(seen) == 2  # no time: not even the token
