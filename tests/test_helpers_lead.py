"""Tests for the lead's side of ADR 0015 (``tigerharness helpers``).

Against :mod:`tests.fake_github`, with a real journal in a temp folder.
The board's own commands (``journal stop`` and ``resume``) are faked: they
change the task's state as the real ones do, and load the drive timer,
which needs Linux; their one real call is tested on Linux below.
"""
from __future__ import annotations

import contextlib
import errno
import fcntl
import io
import json
import os
import re
import signal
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
from tests.fake_github import (
    HELPER, OPERATOR, STRANGER, TOKEN, FakeGitHub, Pull,
)

NOON = 1797508800.0  # 2026-12-17T12:00:00Z, when the fake's comments are
HOUR = 3600.0
PRIVATE = "Acme-Secret"
#: What a check did that told of one job at a helper that is silent.
SILENT = "helper Sai: told, silent while 1 job is waiting"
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

    def test_a_list_far_longer_than_add_writes_is_refused(self, tmp_path):
        """Every team's report reads it: its size is bounded."""
        path = tmp_path / "helpers.json"
        text = json.dumps({"repo": "o/p", "journal": "/j"})
        path.write_text(text + " " * (lead.LEAD_MAX - len(text)))
        assert lead.load_lead(path).repo == "o/p"
        path.write_text(text + " " * (lead.LEAD_MAX + 1 - len(text)))
        with pytest.raises(SetupError, match=f"longer than {lead.LEAD_MAX}"):
            lead.load_lead(path)

    def test_a_list_that_is_a_link_is_refused(self, fake, tmp_path, root):
        """Never read through: not by `list`, `add`, nor any team's
        report."""
        real = tmp_path / "real.json"
        lead.write_lead(real, lead.LeadConfig("o/p", str(root)))
        path = tmp_path / "helpers.json"
        path.symlink_to(real)
        with pytest.raises(SetupError, match="is a link"):
            lead.load_lead(path)
        with pytest.raises(SetupError, match="is a link"):
            lead.check_if_lead(root, path, token=lambda: TOKEN,
                               notify=Slack(), journal=Board(), now=NOON)
        for argv in (["list"], ["add", "Sai", "--account", HELPER[1]]):
            code, out = run(fake, path, *argv)
            assert code == REFUSED and "is a link" in out
        assert path.is_symlink()
        # One that names nothing is refused too, not read as no list.
        real.unlink()
        with pytest.raises(SetupError, match="is a link"):
            lead.check_if_lead(root, path, token=lambda: TOKEN,
                               notify=Slack(), journal=Board(), now=NOON)

    def test_the_check_refuses_a_list_that_is_no_plain_file(self, tmp_path,
                                                            root):
        """A pipe or a folder there, or a folder above it that cannot be
        read, stops the check with a warning: only a list that is not
        there is no list."""
        def check(path):
            return lead.check_if_lead(root, path, token=lambda: TOKEN,
                                      notify=Slack(), journal=Board(),
                                      now=NOON)
        pipe = tmp_path / "pipe" / "helpers.json"
        pipe.parent.mkdir()
        os.mkfifo(pipe)
        folder = tmp_path / "folder" / "helpers.json"
        folder.mkdir(parents=True)
        for path in (pipe, folder):
            with pytest.raises(SetupError, match="is not a plain file"):
                check(path)
        shut = tmp_path / "shut"
        shut.mkdir(mode=0o000)
        try:
            if not os.access(shut, os.R_OK):  # not as root
                with pytest.raises(SetupError, match="cannot be read"):
                    check(shut / "helpers.json")
        finally:
            shut.chmod(0o700)
        # Not there, or under a file: no list.
        assert check(tmp_path / "none.json") == []
        (tmp_path / "file").write_text("")
        assert check(tmp_path / "file" / "helpers.json") == []

    @pytest.mark.parametrize("kind", ["fifo", "folder"])
    def test_a_list_that_is_no_plain_file_is_refused(self, tmp_path, kind):
        path = tmp_path / "helpers.json"
        {"fifo": lambda: os.mkfifo(path, 0o600), "folder": path.mkdir}[kind]()
        with no_hang(), pytest.raises(SetupError, match="not a plain file"):
            lead.load_lead(path)

    def test_the_lists_live_in_the_users_config(self, root,
                                                sandbox_config_root):
        """The suite's conftest points the config root at a temp folder."""
        path = sandbox_config_root / "projects" / "owner" / "project" \
            / "helpers.json"
        lead.write_lead(path, lead.LeadConfig("owner/project", str(root)))
        assert lead.find_list(root).path == path

    @pytest.mark.parametrize("new", [False, True])
    def test_a_failed_write_leaves_nothing_aside(self, tmp_path, monkeypatch,
                                                 new):
        def broken(*args, **kw):
            raise OSError("disk full")
        monkeypatch.setattr(lead.os, "link" if new else "replace", broken)
        with pytest.raises(OSError):
            lead.write_lead(tmp_path / "h.json", lead.LeadConfig("o/p", "/j"),
                            new=new)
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
            "sent_at": "2026-12-17T12:00:00Z", "told": []}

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
        slack, logged = Slack(), Slack()
        assert lead.check(ck(fake, cfg_path, root, slack=slack)) == []
        fake.fail_on["GET /repos/owner/project"] = ["404"]  # lost access
        assert lead.check(ck(fake, cfg_path, root, slack=Slack(False),
                             now=NOON + 24 * 3600)) == []
        assert "1" in lead.read_state(root)["sent"]
        assert lead.check(ck(fake, cfg_path, root, slack=slack,
                             routine=logged,
                             now=NOON + 24 * 3600 + 60)) == [
            "issue #1: has been gone for a day, deleted or moved"]
        assert slack.said == [
            "A job for your helper Sai has stopped: its issue on GitHub is "
            "gone. Tell the lead to go on with it, or to drop it."]
        assert logged.said == [f"Issue #1 has been gone for a day, deleted "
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
        slack = Slack()
        lead.check(ck(fake, cfg_path, root, slack=slack))
        assert ("GET /repos/owner/project/issues/1/comments"
                not in fake.calls[start:])
        if resumed:  # its message goes out, and it ends
            assert slack.said[0].endswith("project/issues/1")
            assert lead.read_state(root)["sent"] == {}
        else:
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

    def test_a_brief_that_is_gone_does_not_stop_it(self, fake, cfg_path,
                                                   root, task, tmp_path):
        (root / "active" / task / "task.md").unlink()
        sent(fake, cfg_path, task, tmp_path)

    WORDS = ("Keep the cache warm on the second machine before nine, and "
             "never restart it")

    @pytest.mark.parametrize("where", [
        "task.md", "progress.md", "questions.md", "worklog/1.md",
        "artifacts/notes.txt", "operator"])
    def test_an_order_holds_no_run_of_words_from_the_tasks_files(
            self, fake, cfg_path, root, task, tmp_path, where):
        """However the order wraps them: eight words in a row from any of
        the task's files, the Operator's words about it included."""
        path = (root / "operator" / f"{task}.md" if where == "operator"
                else root / "active" / task / where)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"Some words first.\n\n{self.WORDS}.\n")
        order = ("Please:   keep  the CACHE\nwarm - on the second\n"
                 "machine, then report.")
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path, order)),
                        "--title", "T")
        assert code == REFUSED and "nor words of its files" in out
        name = (f"the Operator's words ({task}.md)" if where == "operator"
                else where)
        assert (f"(line 1 of the order goes on with 8 words in a row of "
                f"{name})") in out
        assert fake.issues == {}
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path, "Fix it.")),
                        "--title", "Keep the cache warm on the second "
                                   "machine")
        assert code == REFUSED and fake.issues == {}
        assert "(the title goes on with 8 words in a row of" in out

    def test_a_name_in_code_is_one_word(self, fake, cfg_path, root, task,
                                        tmp_path):
        """Words joined by ``_`` are one word: a test's name, quoted in
        the order and in the task's files, is no run of words."""
        name = "test_a_record_field_not_as_written_stops_it"
        (root / "active" / task / "progress.md").write_text(
            f"Ran the tests; {name} fails on the Mac.\n")
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(
                            tmp_path, f"Make {name} pass on Linux.")),
                        "--title", "T")
        assert code == 0, out

    def test_a_title_that_is_the_brief_whole_is_refused(
            self, fake, cfg_path, root, task, tmp_path):
        (root / "active" / task / "task.md").write_text("# Fix: the parser")
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path, "Fix it.")),
                        "--title", "Fix the parser")
        assert code == REFUSED and "(the title is task.md, whole)" in out
        assert fake.issues == {}

    @pytest.mark.parametrize("when", ["listed", "read", "after"])
    def test_a_task_that_moves_while_it_is_read_stops_it(
            self, fake, cfg_path, root, task, tmp_path, monkeypatch, when):
        """Its files are read from one tray: a task moved meanwhile is
        read again by a send run again."""
        import os
        JournalPaths(root=root).ensure()
        real_walk, real_open = os.walk, os.open
        here, there = root / "active" / task, root / "done" / task

        def moving_walk(top, onerror):
            for found in real_walk(top, onerror=onerror):
                if when == "listed":
                    here.rename(there)
                yield found
            if when == "after":
                here.rename(there)

        def moving_open(path, *args, **kw):
            if when == "read" and str(path).startswith(str(here)) \
                    and here.exists():
                here.rename(there)
            return real_open(path, *args, **kw)
        monkeypatch.setattr(lead.os, "walk", moving_walk)
        monkeypatch.setattr(lead.os, "open", moving_open)
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path)), "--title", "T")
        monkeypatch.undo()
        assert code == REFUSED and "moved while its files were read" in out
        assert fake.issues == {}

    def test_a_task_marked_private_as_it_moves_is_refused(
            self, fake, cfg_path, root, task, tmp_path, monkeypatch):
        """Whether it is private is read with its files, from one tray:
        a task moved, and marked, just after it was found is not sent."""
        JournalPaths(root=root).ensure()
        real = Path.is_file
        status = root / "active" / task / "status.json"

        def moving(path):
            found = real(path)
            if (path == status and found and sys._getframe(1).f_globals[
                    "__name__"] == lead.__name__):
                (root / "active" / task).rename(root / "needs_input" / task)
                (root / "needs_input" / task / lead.PRIVATE).touch()
            return found
        monkeypatch.setattr(Path, "is_file", moving)
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path)), "--title", "T")
        monkeypatch.undo()
        assert code == REFUSED and fake.issues == {}
        assert "moved while its files were read" in out

    def test_a_private_task_in_any_tray_is_refused(self, fake, cfg_path,
                                                   root, task, tmp_path):
        JournalPaths(root=root).ensure()
        (root / "active" / task).rename(root / "needs_input" / task)
        (root / "needs_input" / task / lead.PRIVATE).touch()
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path)), "--title", "T")
        assert code == REFUSED and "is marked private" in out

    def test_a_short_brief_copied_whole_is_refused(self, fake, cfg_path,
                                                   root, task, tmp_path):
        (root / "active" / task / "task.md").write_text("# Fix: the parser")
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path, "Fix the parser")),
                        "--title", "T")
        assert code == REFUSED and fake.issues == {}

    def test_links_and_odd_files_in_the_task_are_not_read(
            self, fake, cfg_path, root, task, tmp_path):
        import os
        folder = root / "active" / task
        other = tmp_path / "elsewhere.md"
        other.write_text(f"{self.WORDS}.\n")
        (folder / "linked.md").symlink_to(other)
        os.mkfifo(folder / "pipe")
        order = f"{self.WORDS}, as said elsewhere."
        sent_ok = run(fake, cfg_path, "send", task, "--to", "Sai", "--order",
                      str(order_file(tmp_path, order)), "--title", "T")
        assert sent_ok[0] == 0, sent_ok[1]

    def test_a_task_file_it_cannot_read_stops_it(self, fake, cfg_path, root,
                                                 task, tmp_path, monkeypatch):
        import os
        real = os.open

        def refusing(path, *args, **kw):
            if str(path).endswith("progress.md"):
                raise PermissionError(13, "Permission denied")
            return real(path, *args, **kw)
        monkeypatch.setattr(lead.os, "open", refusing)
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path)), "--title", "T")
        monkeypatch.undo()
        assert code == REFUSED and "cannot be read (PermissionError)" in out
        assert fake.issues == {}

    def test_a_task_folder_it_cannot_list_stops_it(
            self, fake, cfg_path, root, task, tmp_path, monkeypatch):
        def walk(top, onerror):
            onerror(PermissionError(13, "Permission denied"))
            return iter(())
        monkeypatch.setattr(lead.os, "walk", walk)
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path)), "--title", "T")
        assert code == REFUSED and "cannot be read" in out

    @pytest.mark.parametrize("where", ["home", "user", "user-title"])
    def test_an_order_never_names_this_computer(
            self, fake, cfg_path, root, task, tmp_path, monkeypatch, where):
        """The home folder, the team's folder and the user name are kept
        out like the private words, though no list names them."""
        monkeypatch.setenv("HOME", "/home/kogure")
        monkeypatch.setenv("LOGNAME", "kogure")
        order, title = {
            "home": ("Read /home/kogure/notes first.", "T"),
            "user": ("Ask Kogure's script for the list.", "T"),
            "user-title": ("Fix it.", "For kogure"),
        }[where]
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path, order)),
                        "--title", title)
        assert code == REFUSED and "it would leak" in out
        assert {"home": "line 2: the home folder",
                "user": "line 2: the user name",
                "user-title": "line 1: the user name"}[where] in out
        assert fake.issues == {} and "kogure" not in out.lower()

    @pytest.mark.parametrize("user", ["ubuntu", "Admin", "root"])
    def test_a_common_user_name_is_no_private_word(
            self, fake, cfg_path, task, tmp_path, monkeypatch, user):
        monkeypatch.setenv("LOGNAME", user)
        monkeypatch.setenv("HOME", "/")
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(
                            tmp_path, f"Run it as {user.lower()} on CI.")),
                        "--title", "T")
        assert code == 0, out

    def test_nor_the_teams_folder(self, monkeypatch):
        monkeypatch.setenv("HOME", "/home/kogure")
        monkeypatch.setenv("LOGNAME", "kogure")
        cfg = lead.LeadConfig("o/p", "/srv/teams/shohoku/journal")
        assert lead._names_this_computer(
            "Fix it.\nThe log: /SRV/teams/shohoku/journal/x.log", cfg) == [
            "line 2: the team's folder"]

    def test_a_task_with_no_folder_has_no_files_but_the_operators(
            self, root):
        paths = JournalPaths(root=root)
        files = lead._task_files(paths, "20261217-none-00000000")
        assert files.texts == [
            ("the Operator's words (20261217-none-00000000.md)", "")]
        assert files.folder is None and not files.private

    def test_a_word_that_holds_the_user_name_is_not_it(
            self, fake, cfg_path, task, tmp_path, monkeypatch):
        monkeypatch.setenv("LOGNAME", "sai")
        monkeypatch.setenv("HOME", "/")
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path, "He said so.")),
                        "--title", "T")
        assert code == 0, out

    def test_without_a_user_name_the_home_folder_names_it(self, monkeypatch,
                                                          tmp_path):
        def none():
            raise OSError("no such user")
        monkeypatch.setattr(lead.getpass, "getuser", none)
        monkeypatch.setenv("HOME", str(tmp_path / "akagi"))
        assert lead._user_name() == "akagi"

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
        """By a helper never seen, which cannot be asked whether it is
        there (``TestWaiting`` in ``test_helpers_knock.py`` has the
        rest)."""
        sent(fake, cfg_path, task, tmp_path)
        slack = Slack()
        for hours, done in ((0.5, []), (1, [SILENT]), (2, [])):
            assert lead.check(ck(fake, cfg_path, root, slack=slack,
                                 now=NOON + hours * HOUR)) == done
        assert slack.said == [
            "No sign of your helper Sai yet, and 1 job is waiting there. Is "
            "it started there?"]

    def test_a_message_that_did_not_go_out_is_tried_again(
            self, fake, cfg_path, root, task, tmp_path):
        sent(fake, cfg_path, task, tmp_path)
        assert lead.check(ck(fake, cfg_path, root, slack=Slack(False),
                             now=NOON + HOUR)) == []
        assert lead.check(ck(fake, cfg_path, root,
                             now=NOON + HOUR)) == [SILENT]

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
        assert slack.said[0] == lead.stopped(lead.CLOSED, "Sai")
        assert "still paused" in slack.said[1]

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

    @pytest.mark.parametrize("author,owner", [
        (STRANGER[0], None), (None, 777), (None, "none")])
    def test_only_the_helpers_own_pull_request_answers_its_order(
            self, fake, cfg_path, root, task, tmp_path, author, owner):
        """At the helper's branch, a pull request that another account
        opened, or whose repository is another account's (its login has
        changed hands, or it is gone), is no answer: no review task, and
        it does not keep the order from being told silent."""
        sent(fake, cfg_path, task, tmp_path)
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        fake.pulls = [Pull(f"{HELPER[1]}:helper/issue-1", False, "open",
                           "2026-12-17T17:00:00Z", author=author,
                           owner=owner)]
        if owner == "none":
            fake.fail = ["", "", "", "", 'raw:[{"number": 1, '
                         '"state": "open", '
                         '"draft": false, "user": {"id": 900}, '
                         '"head": {"ref": "helper/issue-1", "repo": null}, '
                         '"updated_at": "2026-12-17T17:00:00Z"}]']
        slack = Slack()
        assert lead.check(ck(fake, cfg_path, root, slack=slack,
                             now=NOON + 4 * HOUR)) == [
            "issue #1: told, silent"]
        assert lead.read_state(root)["reviewed"] == []
        assert not [p for p in (root / "active").iterdir()
                    if "review" in p.name]

    def test_a_helpers_pull_request_from_anothers_repository_is_not_reviewed(
            self, fake, cfg_path, root):
        fake.pulls = [Pull(f"{STRANGER[1]}:helper/fix", False, "open",
                           author=HELPER[0]),
                      Pull(f"{HELPER[1]}:helper/fix", False, "open",
                           author=HELPER[0], owner=777)]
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
        assert slack.said == [
            f"Nothing new from the work of your helper Sai since "
            f"{lead.when(NOON + 6 * HOUR, NOON + 2 * HOUR)}. Its session may "
            f"be stuck: have a look at that computer."]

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
        assert board.calls == [[
            "--journal-dir", str(root), "resume", task, "--by",
            "the helpers check (helper Sai gave back the work order in "
            "issue #1)"]]
        # Where the reason is, never its words: they are text from outside.
        assert slack.said == [
            f"Helper Sai gave back the work order in issue #1. Task {task} is "
            f"back on the board. Its reason is in the issue: "
            f"https://github.com/owner/project/issues/1"]
        assert lead.read_state(root)["sent"] == {}

    # 2026-12-24: the Operator's DM only for what waits for them.

    def test_an_order_given_back_goes_to_the_log_channel(
            self, fake, cfg_path, root, task, tmp_path):
        """Its task is back on the board by itself: nothing waits for the
        Operator."""
        sent(fake, cfg_path, task, tmp_path)
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        fake.comment(1, HELPER[0], mark(RETURNED_HEAD, "Sai"))
        lead.check(ck(fake, cfg_path, root, slack=Slack(False),
                      routine=Slack(False)))
        dm, logged = Slack(), Slack()
        assert lead.check(ck(fake, cfg_path, root, slack=dm,
                             routine=logged)) == ["issue #1: told, returned"]
        assert dm.said == [] and len(logged.said) == 1
        assert logged.said[0].startswith("Helper Sai gave back the work order")

    def test_an_ended_order_whose_task_has_a_newer_one_goes_to_the_log(
            self, fake, cfg_path, root, task, tmp_path):
        sent(fake, cfg_path, task, tmp_path)
        fake.issues[1].state = "closed"
        lead.check(ck(fake, cfg_path, root, slack=Slack(False),
                      routine=Slack(False)))
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path)), "--title", "T")
        assert code == 0, out
        dm, logged = Slack(), Slack()
        lead.check(ck(fake, cfg_path, root, slack=dm, routine=logged))
        assert dm.said == [] and len(logged.said) == 1
        assert logged.said[0].startswith("Issue #1 was closed. Task ")

    def test_an_ended_order_whose_task_is_still_paused_goes_to_the_dm(
            self, fake, cfg_path, root, task, tmp_path):
        """Only the Operator decides on it. The numbers behind what they
        hear go to the log channel."""
        sent(fake, cfg_path, task, tmp_path)
        fake.issues[1].state = "closed"
        dm, logged = Slack(), Slack()
        assert lead.check(ck(fake, cfg_path, root, slack=dm,
                             routine=logged)) == ["issue #1: was closed"]
        assert dm.said == [
            "A job for your helper Sai has stopped: its issue on GitHub was "
            "closed. Tell the lead to go on with it, or to drop it."]
        assert len(logged.said) == 1
        assert logged.said[0].startswith(f"Issue #1 was closed. Task {task} "
                                         f"is still paused")

    @pytest.mark.parametrize("now,wait", [(10.0, "30.0"), (75.0, "15.0")])
    def test_the_resume_waits_for_the_task_no_longer_than_the_check_may(
            self, fake, cfg_path, root, task, tmp_path, now, wait):
        """The board's lock is waited for at most until a Slack message's
        time before the check's end: never past it."""
        sent(fake, cfg_path, task, tmp_path)
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        fake.comment(1, HELPER[0], mark(RETURNED_HEAD, "Sai"))
        board = Board()
        lead.check(ck(fake, cfg_path, root, board=board, lead_id=OPERATOR[0],
                      deadline=100.0, ticks=lambda: now))
        assert board.calls[0][-2:] == ["--wait", wait]
        assert float(wait) <= 100.0 - lead.SLACK_S - now

    def test_a_task_that_cannot_be_resumed_is_told(self, fake, cfg_path,
                                                   root, task, tmp_path):
        sent(fake, cfg_path, task, tmp_path)
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        fake.comment(1, HELPER[0], mark(RETURNED_HEAD, "Sai"))
        slack, logged = Slack(), Slack()
        [line] = lead.check(ck(fake, cfg_path, root, slack=slack,
                               board=Board(1), routine=logged))
        assert "could not be resumed" in line and "still paused" in (
            logged.said[0])
        assert slack.said == [lead.stopped(
            "the helper gave it back, and it could not be put back on the "
            "board", "Sai")]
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
                             now=NOON + HOUR)) == [SILENT]
        assert board.calls == [] and status_of(root, task) == "paused"

    @pytest.mark.parametrize("how,line,why", [
        ("closed", "was closed", "its issue on GitHub was closed"),
        ("left", "has a helper no longer in the list",
         "that helper is no longer in the lead's list"),
        ("withdrawn", "lost its order: it was withdrawn",
         "its order was withdrawn"),
    ])
    def test_an_order_that_ended_is_told_and_forgotten(
            self, fake, cfg_path, root, task, tmp_path, how, line, why):
        sent(fake, cfg_path, task, tmp_path)
        if how == "closed":
            fake.issues[1].state = "closed"
        if how == "left":
            lead.write_lead(cfg_path, lead.LeadConfig("owner/project",
                                                      str(root)))
        if how == "withdrawn":
            fake.comment(1, OPERATOR[0], mark(ORDER_HEAD, "Sai"))
        assert lead.check(ck(fake, cfg_path, root, slack=Slack(False))) == []
        slack, logged = Slack(), Slack()
        assert lead.check(ck(fake, cfg_path, root, slack=slack,
                             routine=logged)) == [f"issue #1: {line}"]
        assert slack.said == [lead.stopped(why, "Sai")]
        assert f"Task {task} is still paused" in logged.said[0]
        assert lead.read_state(root)["sent"] == {}

    def test_the_lead_is_the_account_it_signs_in_as(
            self, fake, cfg_path, root, task, tmp_path):
        """An account the record names is not the lead's: a post of that
        account's does not withdraw the order."""
        sent(fake, cfg_path, task, tmp_path)
        data = lead.read_state(root)
        data["sent"]["1"]["lead"] = STRANGER[0]
        lead.write_state(root, data)
        fake.comment(1, STRANGER[0], mark(ORDER_HEAD, "Sai"))
        assert lead.check(ck(fake, cfg_path, root, now=NOON + HOUR)) == [
            SILENT]

    @pytest.mark.parametrize("change", [
        ("task", "--x"), ("task", "a b"), ("task", "../x"), ("task", None),
        ("account", "900"), ("account", True), ("helper", "S ai"),
        ("sent_at", "noon"), ("sent_at", "2026-12-17T12:00:00+00:00"),
        ("sent_at", "2026-13-17T12:00:00Z"),
        ("told", "not-taken"), ("tried", {"x": 1}), ("looked", 5),
        ("failing_since", ""), ("resumed", 1), ("resume_failed", "yes"),
        ("pull", 0), ("key", "x1"), ("key", "01"), ("key", "\u0661"),
        ("reviewed", ["5"]), ("rec", []), ("making", {"pull-1": "--x"}),
        ("making", {"pull-1": "a" * 41}), ("making", []),
        ("making", {"pull-1": "a"}), ("making", {"pull-1": "review-pr-2-"
                                                           "abcd1234"}),
        ("making", {"pull-1": "review-pr-1-abcd123g"}),
        ("making", {"pull-1": "review-pr-1-abcd12345"}),
        ("making", {"issue-1": "review-pr-1-abcd1234"}),
        ("making", {"pull-x": "review-pr-x-abcd1234"}),
        ("making", {"task-1": "a"}), ("sign_in_told", "noon")])
    def test_a_record_field_not_as_written_stops_it(
            self, fake, cfg_path, root, task, tmp_path, change):
        """Every field the check reads is checked: a task id that is not
        one stops the check before it reaches the board."""
        sent(fake, cfg_path, task, tmp_path)
        data = lead.read_state(root)
        field, value = change
        if field == "key":
            data["sent"][value] = data["sent"].pop("1")
        elif field in ("reviewed", "making", "sign_in_told"):
            data[field] = value
        elif field == "rec":
            data["sent"]["1"] = value
        elif value is None:
            del data["sent"]["1"][field]
        else:
            data["sent"]["1"][field] = value
        lead.state_path(root).write_text(json.dumps(data))
        board = Board()
        with pytest.raises(SetupError, match="is not the lead's record"):
            lead.check(ck(fake, cfg_path, root, board=board))
        assert board.calls == []

    @pytest.mark.parametrize("to", ["Sai", "any"])
    def test_send_names_only_a_task_id_as_the_journal_makes_them(
            self, fake, cfg_path, root, tmp_path, to):
        task = scaffold.new_task(prd_text="# X\n\nY.", persona="A",
                                 paths=JournalPaths(root=root),
                                 slug="x").task_id
        odd = task.upper()
        (root / "active" / task).rename(root / "active" / odd)
        status = json.loads((root / "active" / odd / "status.json")
                            .read_text())
        (root / "active" / odd / "status.json").write_text(
            json.dumps({**status, "id": odd}))
        board = Board()
        code, out = run(fake, cfg_path, "send", odd, "--to", to,
                        "--order", str(order_file(tmp_path)), "--title", "T",
                        board=board)
        assert code == REFUSED and "not named as the journal names" in out
        assert board.calls == [] and fake.issues == {}
        assert lead.read_state(root).get("any", {}) == {}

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
        fake.issues[1].state = fake.issues[2].state = "closed"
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
        assert first[1:] == ["issue #1: was closed"]
        sent_now = lead.read_state(root)["sent"]
        assert list(sent_now) == ["2"] and "looked" not in sent_now["2"]
        assert one_check() == ["issue #2: was closed"]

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
        assert "back on the board" in slack.said[0]
        assert "still paused" not in slack.said[0]

    def test_pull_requests_come_before_the_orders(self, fake, cfg_path,
                                                  root, task, tmp_path):
        """A check that runs out of time among the orders has made its
        review tasks already: a pull request no order asked for is never
        starved by orders."""
        sent(fake, cfg_path, task, tmp_path)
        fake.issues[1].state = "closed"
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
        assert done[1:] == ["issue #1: was closed"]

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
        assert "told" not in lead.read_state(root)["waits"]["Sai"]
        slack = Slack()
        assert lead.check(ck(fake, cfg_path, root, slack=slack,
                             now=NOON + 3 * HOUR)) == [SILENT]
        assert lead.read_state(root)["waits"]["Sai"] == {
            "told": "2026-12-17T15:00:00Z", "tried": {}}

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
        slack, logged = Slack(), Slack()
        for hours, said, works in ((1, 0, True), (24, 0, True),
                                   (25, 0, False), (25.5, 1, True),
                                   (30, 1, True)):
            slack.works = works
            fake.fail = ["", "", "500"]
            lead.check(ck(fake, cfg_path, root, slack=slack, routine=logged,
                          now=NOON + hours * HOUR))
            assert len(slack.said) == len(logged.said) == said
        assert slack.said == [
            "The lead has not been able to read a job of your helper Sai on "
            "GitHub for a day. Was its issue deleted or moved, or does the "
            "lead's GitHub token no longer reach the project?"]
        assert "has not been readable for a day" in logged.said[0]
        assert "not in the repository of the lead's token" in logged.said[0]
        assert logged.said[0].endswith(f"Task {task} is still paused: "
                                      f"`tigerharness journal resume "
                                      f"{task}` puts it back on the board, "
                                      f"or finish it.")
        fake.fail = []
        lead.check(ck(fake, cfg_path, root, slack=slack, now=NOON + 31 * HOUR))
        assert "failing_since" not in lead.read_state(root)["sent"]["1"]

    @pytest.mark.parametrize("by", ["count", "pages"])
    def test_an_issue_with_more_comments_than_it_reads_says_so(
            self, fake, cfg_path, root, task, tmp_path, monkeypatch, by):
        """Known by the issue's count, or, when that was read before the
        comments came, by their pages."""
        sent(fake, cfg_path, task, tmp_path)
        if by == "pages":
            monkeypatch.setattr(lead, "past_limit", lambda issue: False)
        monkeypatch.setattr("tigerharness.helpers.github.PER_PAGE", 1)
        monkeypatch.setattr("tigerharness.helpers.github.MAX_PAGES", 2)
        for _ in range(2):
            fake.comment(1, 4242, "A word.")
        slack, logged = Slack(), Slack()
        for hours in (1, 26):
            lead.check(ck(fake, cfg_path, root, slack=slack, routine=logged,
                          now=NOON + hours * HOUR))
        assert slack.said == [
            "The lead can no longer follow a job of your helper Sai: its "
            "issue on GitHub holds more than the lead can read. Close it, and "
            "tell the lead to give the job out again: "
            "https://github.com/owner/project/issues/1"]
        assert logged.said == [
            f"Issue #1 (task {task}) has not been readable for a day: its "
            f"comment list is too long to read (2 comments or more). Close "
            f"the issue to end the order: its pull request is not made a "
            f"review task while the order stands. Task "
            f"{task} is still paused: `tigerharness journal resume {task}` "
            f"puts it back on the board, or finish it."]
        fake.issues[1].state = "closed"
        lead.check(ck(fake, cfg_path, root, slack=slack,
                      now=NOON + 27 * HOUR))
        assert "was closed" in slack.said[-1]
        assert lead.read_state(root)["sent"] == {}

    def test_too_many_pull_requests_of_its_branch_are_said_as_such(
            self, fake, cfg_path, root, task, tmp_path, monkeypatch):
        sent(fake, cfg_path, task, tmp_path)
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        fake.pulls = [(f"{HELPER[1]}:helper/issue-1", True, "open")] * 2
        monkeypatch.setattr("tigerharness.helpers.github.PER_PAGE", 1)
        monkeypatch.setattr("tigerharness.helpers.github.MAX_PAGES", 2)
        slack, logged = Slack(), Slack()
        for hours in (1, 26):
            lead.check(ck(fake, cfg_path, root, slack=slack, routine=logged,
                          now=NOON + hours * HOUR))
        assert len(slack.said) == 1
        [said] = logged.said
        assert ("has not been readable for a day: a list the lead reads "
                f"for it is too long to read (the pull requests of branch "
                f"{HELPER[1]}:helper/issue-1: 2 or more). Close the issue to "
                f"end the order") in said
        assert "comment list" not in said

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

    @pytest.mark.parametrize("ends", ["before", "after"])
    def test_a_check_that_ends_while_it_makes_a_task_leaves_one(
            self, fake, cfg_path, root, monkeypatch, ends):
        """A check can be ended at any point (systemd ends the report at
        its limit): ended before the review task is made, or after it was
        made and before the record says so, the next check leaves one
        review task, and the record says which."""
        fake.pulls = [(f"{HELPER[1]}:helper/fix", False, "open")]
        real = scaffold.new_task

        class Ended(BaseException):
            pass

        def ended(**kw):
            if ends == "after":
                real(**kw)
            raise Ended
        monkeypatch.setattr(scaffold, "new_task", ended)
        with pytest.raises(Ended):
            lead.check(ck(fake, cfg_path, root))
        monkeypatch.setattr(scaffold, "new_task", real)
        [line] = lead.check(ck(fake, cfg_path, root))
        reviews = [p.name for p in (root / "active").iterdir()
                   if "review" in p.name]
        assert len(reviews) == 1 and line.endswith(reviews[0])
        data = lead.read_state(root)
        assert data["reviewed"] == [1] and data["making"] == {}
        assert lead.check(ck(fake, cfg_path, root)) == []

    def test_a_task_made_earlier_is_found_in_any_tray(self, root):
        paths = JournalPaths(root=root)
        assert lead._made(paths, "review-pr-1-abcd1234") is None
        paths.ensure()
        made = paths.done / "20261217-120000-review-pr-1-abcd1234-0000aaaa"
        made.mkdir()
        assert lead._made(paths, "review-pr-1-abcd1234") is None  # half
        (made / "status.json").write_text("{}")
        assert lead._made(paths, "review-pr-1-abcd1234") == made.name
        assert lead._made(paths, "review-pr-1-abcd12") is None

    def test_without_a_persona_no_review_task_is_made(self, fake, cfg_path,
                                                      root, team):
        (team / "configs" / "personas.yaml").write_text("{}\n")
        fake.pulls = [(f"{HELPER[1]}:helper/fix", False, "open")]
        assert lead.check(ck(fake, cfg_path, root)) == []
        assert lead.read_state(root)["reviewed"] == []

    def test_a_pull_request_it_cannot_follow_is_skipped(
            self, fake, cfg_path, root, monkeypatch):
        fake.fail = ["", 'raw:[1, {"number": 5, "user": {"id": 900}, '
                         '"head": {"repo": {"owner": {"id": 900}}}, '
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
        for text in ("{", "[]", '{"sent": []}'):
            lead.state_path(root).parent.mkdir(parents=True, exist_ok=True)
            lead.state_path(root).write_text(text)
            with pytest.raises(SetupError, match="state.json"):
                lead.check(ck(fake, cfg_path, root))

    def test_a_record_that_cannot_be_written_leaves_nothing_aside(
            self, tmp_path, monkeypatch):
        def broken(*args, **kw):
            raise OSError("disk full")
        monkeypatch.setattr(lead.os, "replace", broken)
        with pytest.raises(OSError):
            lead.write_state(tmp_path, {"sent": {}, "reviewed": []})
        assert list((tmp_path / ".helpers").iterdir()) == []

    def test_the_record_is_written_only_into_a_new_file_of_its_own(
            self, tmp_path, monkeypatch):
        """A link at the name it writes first is never written through;
        the record is readable by this user only."""
        import os
        other = tmp_path / "other.txt"
        other.write_text("kept\n")
        folder = tmp_path / lead.STATE_DIR
        folder.mkdir()
        monkeypatch.setattr(lead.secrets, "token_hex", lambda n: "f" * 2 * n)
        (folder / f".{lead.STATE_FILE}.{'f' * 16}").symlink_to(other)
        data = {"sent": {}, "reviewed": [3]}
        with pytest.raises(OSError):
            lead.write_state(tmp_path, data)
        assert other.read_text() == "kept\n"
        assert not lead.state_path(tmp_path).exists()
        (folder / f".{lead.STATE_FILE}.{'f' * 16}").unlink()
        lead.write_state(tmp_path, data)
        assert sorted(p.name for p in folder.iterdir()) == [lead.STATE_FILE]
        assert lead.read_state(tmp_path) == data
        assert lead.state_path(tmp_path).stat().st_mode & 0o777 == 0o600

    @pytest.mark.parametrize("what", ["link", "pipe", "folder", "long"])
    def test_a_record_that_is_no_plain_file_of_its_own_is_refused(
            self, tmp_path, monkeypatch, what):
        """It is read through its folder, never through a link, never
        waiting on a pipe, and only so much of it."""
        import os
        import threading
        other = tmp_path / "other.json"
        other.write_text('{"sent": {}, "reviewed": []}')
        path = lead.state_path(tmp_path)
        path.parent.mkdir()
        if what == "link":
            path.symlink_to(other)
        elif what == "pipe":
            os.mkfifo(path)
        elif what == "folder":
            path.mkdir()
        else:  # whole, and longer than it reads
            path.write_text('{"sent": {}, "reviewed": []}' + " " * 20)
            monkeypatch.setattr(lead, "STATE_MAX", 40)
        said = []

        def read():
            try:
                lead.read_state(tmp_path)
            except SetupError as exc:
                said.append(str(exc))
        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        reader.join(5)
        if reader.is_alive():  # free it
            with open(path, "w"):
                pass
        assert len(said) == 1 and "cannot be read" in said[0]

    def test_a_missing_record_folder_is_an_empty_record(self, tmp_path):
        assert lead.read_state(tmp_path) == {"sent": {}, "reviewed": []}
        assert not (tmp_path / lead.STATE_DIR).exists()

    @pytest.mark.parametrize("what", ["link", "pipe", "folder"])
    def test_a_lock_that_is_no_plain_file_of_its_own_is_refused(
            self, tmp_path, what):
        import os
        import threading
        other = tmp_path / "other"
        other.write_text("")
        lock = tmp_path / lead.STATE_DIR / lead.LOCK_FILE
        lock.parent.mkdir()
        {"link": lambda: lock.symlink_to(other),
         "pipe": lambda: os.mkfifo(lock), "folder": lock.mkdir}[what]()
        said = []

        def hold():
            try:
                with lead._locked(tmp_path, until=0.0):
                    said.append("held")
            except lead.BadRecord as exc:
                said.append(str(exc))
        holder = threading.Thread(target=hold, daemon=True)
        holder.start()
        holder.join(5)
        if holder.is_alive():  # free it
            os.close(os.open(lock, os.O_RDONLY | os.O_NONBLOCK))
        assert len(said) == 1 and "cannot be opened as a file of its own" in said[0]

    def test_a_lock_that_is_a_pipe_being_read_is_refused(self, tmp_path):
        """Opened, it is still no plain file."""
        import os
        lock = tmp_path / lead.STATE_DIR / lead.LOCK_FILE
        lock.parent.mkdir()
        os.mkfifo(lock)
        reader = os.open(lock, os.O_RDONLY | os.O_NONBLOCK)
        try:
            with pytest.raises(lead.BadRecord, match="not a plain file"):
                with lead._locked(tmp_path, until=0.0):
                    pass
        finally:
            os.close(reader)

    def test_a_record_folder_that_is_a_link_is_refused(self, tmp_path):
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        root = tmp_path / "journal"
        root.mkdir()
        (root / lead.STATE_DIR).symlink_to(elsewhere)
        with pytest.raises(lead.BadRecord, match="cannot be opened as a folder of its own"):
            lead.write_state(root, {"sent": {}, "reviewed": []})
        with pytest.raises(lead.BadRecord, match="cannot be opened as a folder of its own"):
            lead.read_state(root)
        with pytest.raises(lead.BadRecord, match="cannot be opened as a folder of its own"):
            with lead._locked(root):
                pass  # pragma: no cover
        assert list(elsewhere.iterdir()) == []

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


COMMIT = "c0" * 20


class TestLanded:
    """An order ends when its pull request is merged. Those who merge have
    no key for issues, so the check closes the issue, with the commit."""

    @pytest.fixture
    def taken(self, fake, cfg_path, root, task, tmp_path):
        sent(fake, cfg_path, task, tmp_path)
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        lead.check(ck(fake, cfg_path, root))

        def merge(at="2026-12-17T13:00:00Z", commit=COMMIT, **more):
            fake.pulls = [(f"{HELPER[1]}:helper/issue-1", False, "closed")]
            fake.pull_extra[1] = {"merged_at": at, **more, **(
                {"merge_commit_sha": commit} if commit else {})}
        return merge

    @staticmethod
    def go(fake, cfg_path, root, hours=2.0, dm=None, logged=None, **kw):
        return lead.check(ck(fake, cfg_path, root, now=NOON + hours * HOUR,
                             slack=dm or Slack(), routine=logged or Slack(),
                             **kw))

    @staticmethod
    def leads(fake):
        return [b for a, b in fake.issues[1].comments if a == OPERATOR[0]]

    def test_the_issue_is_closed_with_the_commit(self, fake, cfg_path, root,
                                                 task, taken):
        taken()
        dm, logged = Slack(), Slack()
        assert self.go(fake, cfg_path, root, dm=dm, logged=logged) == [
            "issue #1: its pull request #1 landed"]
        issue = fake.issues[1]
        assert (issue.state, issue.state_reason) == ("closed", "completed")
        assert self.leads(fake) == [
            f"Done: pull request #1 is merged, as {COMMIT}."]
        assert lead.read_state(root)["sent"] == {}
        assert dm.said == []
        assert logged.said == [
            f"Helper Sai's pull request #1 for issue #1 is merged. Task "
            f"{task} is still paused on the board: finish it."]

    def test_no_four_hours_silence_after_a_landing(self, fake, cfg_path,
                                                   root, taken):
        """The false alarm: nobody closed the issue, and the check said
        that the helper was silent."""
        taken()
        dm = Slack()
        for hours in (4.5, 5, 30):
            self.go(fake, cfg_path, root, hours, dm=dm)
        assert dm.said == []

    def test_a_task_off_the_board_is_not_named_as_paused(
            self, fake, cfg_path, root, task, taken):
        import shutil
        taken()
        shutil.rmtree(root / "active" / task)
        logged = Slack()
        self.go(fake, cfg_path, root, logged=logged)
        assert logged.said == ["Helper Sai's pull request #1 for issue #1 is "
                               "merged."]

    def test_one_found_by_its_work_order_line(self, fake, cfg_path, root,
                                              taken):
        """On a branch of another name: in the closed pull requests."""
        taken(body="Done.\n\nWork order: #1")
        fake.pulls = [(f"{HELPER[1]}:fix-parser", False, "closed")]
        assert self.go(fake, cfg_path, root) == [
            "issue #1: its pull request #1 landed"]

    def test_a_commit_github_does_not_name(self, fake, cfg_path, root,
                                           taken):
        taken(commit=None)
        self.go(fake, cfg_path, root)
        assert self.leads(fake) == ["Done: pull request #1 is merged."]
        assert fake.issues[1].state == "closed"

    def test_an_answer_that_was_lost_says_it_once(self, fake, cfg_path, root,
                                                  taken):
        taken()
        for fails in ({"POST /repos/owner/project/issues/1/comments":
                       ["late"]},
                      {"PATCH /repos/owner/project/issues/1": ["500"] * 9}):
            fake.fail_on = fails
            assert self.go(fake, cfg_path, root) == []
            assert "1" in lead.read_state(root)["sent"]
        fake.fail_on = {}
        assert self.go(fake, cfg_path, root) == [
            "issue #1: its pull request #1 landed"]
        assert len(self.leads(fake)) == 1
        assert fake.issues[1].state == "closed"

    def test_an_issue_somebody_else_opened_stays_open(
            self, fake, cfg_path, root, task, tmp_path):
        """And gets no word: it is theirs."""
        fake.issue(7, STRANGER[0], "It drops the last line.")
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path)), "--issue", "7")
        assert code == 0, out
        fake.comment(7, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        fake.pulls = [(f"{HELPER[1]}:helper/issue-7", False, "closed")]
        fake.pull_extra[1] = {"merged_at": "2026-12-17T13:00:00Z",
                              "merge_commit_sha": COMMIT}
        logged = Slack()
        assert self.go(fake, cfg_path, root, logged=logged) == [
            "issue #7: its pull request #1 landed"]
        issue = fake.issues[7]
        assert issue.state == "open" and lead.read_state(root)["sent"] == {}
        assert len([1 for a, _b in issue.comments
                    if a == OPERATOR[0]]) == 1  # the order, no word more
        assert "stays open: somebody else opened it" in logged.said[0]

    @pytest.mark.parametrize("who", [HELPER[0], STRANGER[0], OPERATOR[0]])
    def test_never_on_the_word_of_a_comment(self, fake, cfg_path, root,
                                            taken, who):
        fake.comment(1, who, f"Done: pull request #1 is merged, as {COMMIT}.")
        fake.pulls = [(f"{HELPER[1]}:helper/issue-1", True, "open")]
        assert self.go(fake, cfg_path, root) == []
        assert fake.issues[1].state == "open"
        assert "1" in lead.read_state(root)["sent"]

    @pytest.mark.parametrize("more", [
        {"user": {"id": STRANGER[0], "login": STRANGER[1]}},
        {"merged_at": "2026-12-17T11:00:00Z"},  # before the order was sent
        {"merged_at": None}])
    def test_a_pull_request_that_does_not_end_it(self, fake, cfg_path, root,
                                                 taken, more):
        taken()
        fake.pull_extra[1].update(more)
        assert self.go(fake, cfg_path, root) == []
        assert fake.issues[1].state == "open" and self.leads(fake) == []

    @pytest.mark.parametrize("trouble", ["403", "404", "410"])
    def test_github_will_not_let_the_lead_close_it(self, fake, cfg_path,
                                                   root, taken, trouble):
        """The order ends all the same, and the log channel hears why."""
        taken()
        fake.fail_on["PATCH /repos/owner/project/issues/1"] = [trouble] * 9
        dm, logged = Slack(), Slack()
        assert self.go(fake, cfg_path, root, dm=dm, logged=logged) == [
            "issue #1: its pull request #1 landed"]
        assert dm.said == [] and "GitHub did not let the lead close its " \
            "issue (" in logged.said[0]
        assert self.go(fake, cfg_path, root) == []

    @pytest.mark.parametrize("trouble", ["403", "410"])
    def test_a_locked_issue_is_closed_without_the_word(
            self, fake, cfg_path, root, taken, trouble):
        taken()
        fake.fail_on["POST /repos/owner/project/issues/1/comments"] = [
            trouble] * 9
        logged = Slack()
        self.go(fake, cfg_path, root, logged=logged)
        assert fake.issues[1].state == "closed" and self.leads(fake) == []
        assert "did not let" not in logged.said[0]

    @pytest.mark.parametrize("ref,ends", [
        ("helper/issue-1", False), ("helper/issue-1-3", False),
        ("helper/issue-1-2", True), ("helper/issue-1-parser", True)])
    def test_the_work_of_an_earlier_take_does_not_end_the_next(
            self, fake, cfg_path, root, taken, ref, ends):
        """Given back with its pull request open, sent again in the same
        issue, taken again: then the first one is merged."""
        fake.comment(1, HELPER[0], mark(RETURNED_HEAD, "Sai") + "\nNo.")
        fake.comment(1, OPERATOR[0],
                     f"{mark(ORDER_HEAD, 'Sai')}\nAgain.\n{ORDER_END}")
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        taken()
        fake.pulls = [(f"{HELPER[1]}:{ref}", False, "closed")]
        did = self.go(fake, cfg_path, root)
        assert (did == ["issue #1: its pull request #1 landed"]) is ends
        assert fake.issues[1].state == ("closed" if ends else "open")

    def test_an_issue_closed_by_hand_after_the_landing(self, fake, cfg_path,
                                                       root, taken):
        """The Operator hears of no job that stopped."""
        taken()
        fake.issues[1].state = "closed"
        dm = Slack()
        assert self.go(fake, cfg_path, root, dm=dm) == [
            "issue #1: its pull request #1 landed"]
        assert dm.said == [] and self.leads(fake) == []

    def test_one_closed_without_a_merge_is_told_after_four_hours(
            self, fake, cfg_path, root, taken):
        """After its review task was made: nobody else speaks for it."""
        fake.pulls = [(f"{HELPER[1]}:helper/issue-1", False, "open",
                       "2026-12-17T13:00:00Z")]
        dm = Slack()
        [made] = self.go(fake, cfg_path, root, dm=dm)
        assert "review task" in made
        assert self.go(fake, cfg_path, root, 9, dm=dm) == []
        fake.pulls = [(f"{HELPER[1]}:helper/issue-1", False, "closed",
                       "2026-12-17T22:00:00Z")]
        assert self.go(fake, cfg_path, root, 13, dm=dm) == []
        assert dm.said == []
        for hours in (14, 20):
            self.go(fake, cfg_path, root, hours, dm=dm)
        assert dm.said == [self.UNMERGED]

    UNMERGED = ("A job for your helper Sai has stopped: its pull request was "
                "closed without being merged. Tell the lead to go on with "
                "it, or to drop it.")

    @pytest.mark.parametrize("state", ["done", "in_progress"])
    def test_one_the_lead_turned_down_itself(self, fake, cfg_path, root,
                                             task, taken, state):
        """Its task is finished, or worked here: nothing has stopped."""
        record = lead.read_state(root)
        record["sent"]["1"]["pull"] = 1
        lead.write_state(root, record)
        status = root / "active" / task / "status.json"
        status.write_text(json.dumps(
            json.loads(status.read_text()) | {"state": state}))
        fake.pulls = [(f"{HELPER[1]}:helper/issue-1", False, "closed",
                       "2026-12-17T13:00:00Z")]
        dm = Slack()
        assert self.go(fake, cfg_path, root, 9, dm=dm) == []
        assert dm.said == []

    def test_a_silence_told_before_hides_no_later_word(self, fake, cfg_path,
                                                       root, taken):
        state = lead.read_state(root)
        state["sent"]["1"].update(told=["silent"], pull=1)
        lead.write_state(root, state)
        fake.pulls = [(f"{HELPER[1]}:helper/issue-1", False, "closed",
                       "2026-12-17T13:00:00Z")]
        dm = Slack()
        for hours in (6, 7):
            self.go(fake, cfg_path, root, hours, dm=dm)
        assert dm.said == [self.UNMERGED]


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


FINE = "github_pat_" + "1" * 30


class Waited(BaseException):
    """Raised by :func:`no_hang`: no ``except OSError`` of the code under
    test can take it for an error of its own, as it could a
    :class:`TimeoutError`."""


@contextlib.contextmanager
def no_hang(seconds=5.0):
    """Fail, rather than wait for good, on an open that blocks."""
    def stop(*_):
        raise Waited("it waited")
    old = signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


def token_file(home, text, folder_mode=0o700, file_mode=0o600):
    """The lead's token file, as the Operator writes it (ADR 0015, rule
    4), under *home*."""
    folder = home / ".config" / "tigerharness" / "lead-gh"
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(folder_mode)
    path = folder / "token"
    path.write_text(text)
    path.chmod(file_mode)
    return path


class TestTheLeadsSignIn:
    def test_it_is_a_fine_grained_token_from_a_file_of_its_own(
            self, monkeypatch, tmp_path):
        """Never a token from the environment."""
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("GH_TOKEN", "github_pat_" + "2" * 30)
        monkeypatch.setenv("GITHUB_TOKEN", "github_pat_" + "3" * 30)
        token_file(tmp_path, FINE + "\n")
        assert lead.lead_token() == FINE

    @pytest.mark.parametrize("text,words", [
        ("gho_" + "4" * 30, "is not a fine-grained token"),
        ("ghp_" + "4" * 30 + "\n", "is not a fine-grained token"),
        ("", "does not hold one token alone"),
        ("\n \n", "does not hold one token alone"),
        (FINE + " " + FINE, "does not hold one token alone"),
        (FINE + "\n" + FINE, "does not hold one token alone"),
        (FINE + "\u00e9", "does not hold one token alone"),
        (FINE + "\x07", "does not hold one token alone"),
        (FINE + "1" * 1024, "does not hold one token alone"),
    ])
    def test_any_other_is_refused_and_says_how_to_make_it(
            self, monkeypatch, tmp_path, text, words):
        monkeypatch.setenv("HOME", str(tmp_path))
        token_file(tmp_path, text)
        with pytest.raises(lead.SignIn) as raised:
            lead.lead_token()
        assert words in str(raised.value)
        assert "The lead's sign-in" in str(raised.value)
        assert "4" * 30 not in str(raised.value)

    @pytest.mark.parametrize("folder_mode,file_mode,words", [
        (0o750, 0o600, "its folder is open to other users: `chmod 700` it"),
        (0o701, 0o600, "its folder is open to other users: `chmod 700` it"),
        (0o700, 0o640, "it is open to other users: `chmod 600` it"),
        (0o700, 0o602, "it is open to other users: `chmod 600` it"),
    ])
    def test_one_others_may_open_is_refused(
            self, monkeypatch, tmp_path, folder_mode, file_mode, words):
        monkeypatch.setenv("HOME", str(tmp_path))
        token_file(tmp_path, FINE, folder_mode, file_mode)
        with pytest.raises(lead.SignIn, match=re.escape(words)):
            lead.lead_token()

    @pytest.mark.parametrize("owner", ["folder", "file"])
    def test_one_of_another_user_is_refused(self, monkeypatch, tmp_path,
                                            owner):
        monkeypatch.setenv("HOME", str(tmp_path))
        path = token_file(tmp_path, FINE)
        real = os.fstat
        mine = os.geteuid()
        theirs = (path.parent if owner == "folder" else path).stat().st_ino

        def fstat(fd):
            st = real(fd)
            if st.st_ino != theirs:
                return st
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev,
                                   st.st_nlink, mine + 1, st.st_gid,
                                   st.st_size, st.st_atime, st.st_mtime,
                                   st.st_ctime))
        monkeypatch.setattr(lead.os, "fstat", fstat)
        with pytest.raises(lead.SignIn, match="is not this user's"):
            lead.lead_token()

    @pytest.mark.parametrize("kind,why", [
        ("none", "cannot be read"),
        ("no folder", "cannot be read"),
        ("folder link", "its folder is a link: put the folder itself there"),
        ("file link", "it is a link: put the file itself there"),
        ("folder a file", "its folder is not a folder"),
        ("above a file", "a folder above its folder is not a folder"),
        ("fifo", "it is not a plain file")])
    def test_one_not_a_plain_file_in_a_folder_of_its_own_is_refused(
            self, monkeypatch, tmp_path, kind, why):
        monkeypatch.setenv("HOME", str(tmp_path))
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir(mode=0o700)
        (elsewhere / "token").write_text(FINE)
        (elsewhere / "token").chmod(0o600)
        folder = tmp_path / ".config" / "tigerharness" / "lead-gh"
        folder.parent.mkdir(parents=True)
        if kind == "folder link":
            folder.symlink_to(elsewhere)
        elif kind == "folder a file":
            folder.write_text(FINE)
        elif kind == "above a file":
            folder.parent.rmdir()
            folder.parent.write_text(FINE)
        elif kind != "no folder":
            folder.mkdir(mode=0o700)
        if kind == "file link":
            (folder / "token").symlink_to(elsewhere / "token")
        elif kind == "fifo":
            os.mkfifo(folder / "token", 0o600)
        with no_hang(), pytest.raises(lead.SignIn) as raised:
            lead.lead_token()
        said = str(raised.value)
        assert said.startswith(
            f"the lead's sign-in to GitHub, {folder / 'token'}")
        assert why in said

    def test_the_lead_signs_in_with_it_by_default(
            self, fake, cfg_path, root, monkeypatch, tmp_path):
        """Never with the GitHub CLI's own sign-in."""
        monkeypatch.setenv("HOME", str(tmp_path))
        gh = tmp_path / "bin" / "gh"
        gh.parent.mkdir()
        gh.write_text(f"#!/bin/sh\necho {FINE}\n")
        gh.chmod(0o755)
        monkeypatch.setenv("PATH", f"{gh.parent}{os.pathsep}"
                                   f"{os.environ['PATH']}")
        out = io.StringIO()
        assert lead.main(["--config", str(cfg_path), "check"], out=out,
                         api=fake.url) == REFUSED
        assert "the lead's sign-in to GitHub" in out.getvalue()
        token_file(tmp_path, "gho_" + "5" * 30)
        with pytest.raises(SetupError, match="not a fine-grained token"):
            lead.check_if_lead(root, cfg_path, notify=Slack(),
                               journal=Board(), now=NOON)
        assert fake.calls == []

    def test_a_lead_that_cannot_sign_in_is_told_once_a_day(
            self, fake, cfg_path, root, monkeypatch):
        """No token, or one GitHub refuses: the check follows no helper,
        and the Operator hears why in Slack, once a day."""
        monkeypatch.setattr(lead, "GitHub",
                            lambda token, call_s: GitHub(token, fake.url,
                                                         call_s))

        def none():
            raise lead.SignIn("no token")
        slack = Slack()
        expired = lambda: "github_pat_expired"  # noqa: E731
        for now, token in ((NOON, none), (NOON + HOUR, none),
                           (NOON + 25 * HOUR, expired),
                           (NOON + 26 * HOUR, expired)):
            with pytest.raises(lead.SignIn):
                lead.check_if_lead(root, cfg_path, token=token, notify=slack,
                                   journal=Board(), now=now)
        assert len(slack.said) == 2
        assert slack.said[0] == (
            "The lead cannot sign in to GitHub, so it does not follow your "
            "helpers until it can: no token")
        assert slack.said[1].startswith(
            "The lead cannot sign in to GitHub, so it does not follow your "
            "helpers until it can: GitHub refused the lead's token")
        assert "rule 4" in slack.said[1]
        assert lead.read_state(root)["sign_in_told"] == "2026-12-18T13:00:00Z"

    def test_a_time_told_still_to_come_is_told_again(
            self, fake, cfg_path, root):
        def none():
            raise lead.SignIn("no token")
        lead.write_state(root, {"sent": {}, "reviewed": [],
                                "sign_in_told": "2999-01-01T00:00:00Z"})
        slack = Slack()
        with pytest.raises(lead.SignIn):
            lead.check_if_lead(root, cfg_path, token=none, notify=slack,
                               journal=Board(), now=NOON)
        assert len(slack.said) == 1

    @pytest.mark.parametrize("said", [None, False,
                                      IsADirectoryError(21, "a folder")])
    def test_a_message_that_did_not_go_out_is_tried_again(
            self, fake, cfg_path, root, said, caplog):
        """One whose fate is not known counts as told; one whose sending
        raised (Slack's settings a folder, say) does not."""
        def none():
            raise lead.SignIn("no token")
        seen = []

        def notify(text):
            seen.append(text)
            if isinstance(said, Exception):
                raise said
            return said
        for now in (NOON, NOON + HOUR):
            with pytest.raises(lead.SignIn):
                lead.check_if_lead(root, cfg_path, token=none, notify=notify,
                                   journal=Board(), now=now)
        assert len(seen) == (1 if said is None else 2)
        assert ("sign_in_told" in lead.read_state(root)) is (said is None)
        assert ("not told that it cannot sign in: [Errno 21]"
                in caplog.text) is isinstance(said, Exception)

    def test_any_error_of_the_message_puts_the_record_back(
            self, fake, cfg_path, root, caplog, monkeypatch):
        """And comes out; a record that cannot then be put back counts as
        told, with a warning."""
        def none():
            raise lead.SignIn("no token")

        def down(text):
            raise RuntimeError("down")
        with pytest.raises(RuntimeError, match="down"):
            lead.check_if_lead(root, cfg_path, token=none, notify=down,
                               journal=Board(), now=NOON)
        assert "sign_in_told" not in lead.read_state(root)
        real = lead.write_state
        for broken in (OSError(28, "No space left on device"),
                       lead.BadRecord("the folder is a link now")):
            for notify, comes_out in ((lambda t: False, lead.SignIn),
                                      (down, RuntimeError)):
                lead.write_state(root, {"sent": {}, "reviewed": []})
                writes = []

                def once(path, data, broken=broken):
                    writes.append(data)
                    if len(writes) > 1:
                        raise broken
                    real(path, data)
                monkeypatch.setattr(lead, "write_state", once)
                caplog.clear()
                with pytest.raises(comes_out):
                    lead.check_if_lead(root, cfg_path, token=none,
                                       notify=notify, journal=Board(),
                                       now=NOON)
                monkeypatch.setattr(lead, "write_state", real)
                assert "sign_in_told" in lead.read_state(root)
                assert ("the message that it cannot sign in did not go out "
                        f"but counts as told: its record cannot be put back: "
                        f"{broken}" in caplog.text)

    def test_a_record_that_cannot_be_written_tells_nothing(
            self, fake, cfg_path, root, monkeypatch, caplog):
        """When it was told is noted before it is said: a record that
        cannot be written must not tell the Operator at every check."""
        def none():
            raise lead.SignIn("no token")

        def full(path, data):
            raise OSError(28, "No space left on device")
        monkeypatch.setattr(lead, "write_state", full)
        slack = Slack()
        for now in (NOON, NOON + HOUR):
            with pytest.raises(lead.SignIn):
                lead.check_if_lead(root, cfg_path, token=none, notify=slack,
                                   journal=Board(), now=now)
        assert slack.said == []
        assert "not told that it cannot sign in: [Errno 28]" in caplog.text

    def test_another_failure_of_github_is_not_a_sign_in(
            self, fake, cfg_path, root, monkeypatch):
        monkeypatch.setattr(lead, "GitHub",
                            lambda token, call_s: GitHub(token, fake.url,
                                                         call_s))
        fake.fail = ["500"]
        slack = Slack()
        with pytest.raises(Unknown):
            lead.check_if_lead(root, cfg_path, token=lambda: TOKEN,
                               notify=slack, journal=Board(), now=NOON)
        assert slack.said == []

    def test_with_no_time_left_it_is_told_at_the_next_check(
            self, fake, cfg_path, root):
        def none():
            raise lead.SignIn("no token")
        slack = Slack()
        with pytest.raises(lead.SignIn):
            lead.check_if_lead(root, cfg_path, token=none, notify=slack,
                               journal=Board(), now=NOON,
                               ticks=iter([0.0, 0.0, 99.0]).__next__)
        assert slack.said == []
        with pytest.raises(lead.SignIn):
            lead.check_if_lead(root, cfg_path, token=none, notify=slack,
                               journal=Board(), now=NOON)
        assert len(slack.said) == 1

    def test_when_its_record_is_busy_it_is_told_at_the_next_check(
            self, fake, cfg_path, root):
        import fcntl as locks

        def none():
            raise lead.SignIn("no token")
        slack = Slack()
        lead.write_state(root, {"sent": {}, "reviewed": []})
        with open(root / lead.STATE_DIR / lead.LOCK_FILE, "a") as held:
            locks.flock(held, locks.LOCK_EX)
            with pytest.raises(lead.SignIn):
                lead.check_if_lead(root, cfg_path, token=none, notify=slack,
                                   journal=Board(), now=NOON,
                                   ticks=iter([0.0, 0.0, 99.0, 99.0,
                                               99.0]).__next__)
        assert slack.said == []
        with pytest.raises(lead.SignIn):
            lead.check_if_lead(root, cfg_path, token=none, notify=slack,
                               journal=Board(), now=NOON)
        assert len(slack.said) == 1


class TestARecordNotAsWritten:
    """The record stops the check; the Operator hears so once a day."""

    def bad(self, root):
        (root / lead.STATE_DIR).mkdir(parents=True, exist_ok=True)
        lead.state_path(root).write_text('{"sent": {}, "reviewed": "x"}')

    def test_it_stops_the_check_and_is_told_once_a_day(
            self, fake, cfg_path, root):
        self.bad(root)
        slack = Slack()
        for now in (NOON, NOON + HOUR, NOON + 25 * HOUR):
            with pytest.raises(lead.BadRecord):
                lead.check_if_lead(root, cfg_path, token=lambda: TOKEN,
                                   notify=slack, journal=Board(), now=now)
        assert slack.said == 2 * [
            f"The lead does not follow your helpers now: "
            f"{lead.state_path(root)} is not the lead's record (reviewed). "
            f"Show this to the lead: it goes on once that file reads as the "
            f"check writes it."]
        assert fake.calls == []

    def test_one_that_cannot_be_read_is_told_too(self, fake, cfg_path, root):
        (root / lead.STATE_DIR).mkdir(parents=True)
        lead.state_path(root).write_text("{")
        slack = Slack()
        with pytest.raises(lead.BadRecord):
            lead.check_if_lead(root, cfg_path, token=lambda: TOKEN,
                               notify=slack, journal=Board(), now=NOON)
        assert slack.said[0].startswith(
            f"The lead does not follow your helpers now: "
            f"{lead.state_path(root)} cannot be read (JSONDecodeError). Show "
            f"this to the lead")

    @pytest.mark.parametrize("said", [None, False,
                                      IsADirectoryError(21, "a folder")])
    def test_a_message_that_did_not_go_out_is_tried_again(
            self, fake, cfg_path, root, said, caplog):
        """One whose fate is not known counts as told; one whose sending
        raised does not."""
        self.bad(root)
        seen = []

        def notify(text):
            seen.append(text)
            if isinstance(said, Exception):
                raise said
            return said
        for now in (NOON, NOON + HOUR):
            with pytest.raises(lead.BadRecord):
                lead.check_if_lead(root, cfg_path, token=lambda: TOKEN,
                                   notify=notify, journal=Board(), now=now)
        assert len(seen) == (1 if said is None else 2)
        assert lead.told_path(root, cfg_path.parent).exists() is (
            said is None)
        assert ("not told that its record stops it: [Errno 21]"
                in caplog.text) is isinstance(said, Exception)

    def test_any_error_of_the_message_puts_the_record_back(
            self, fake, cfg_path, root, caplog):
        """Also when the told file is gone already: no warning then."""
        self.bad(root)
        told = lead.told_path(root, cfg_path.parent)

        def down(text):
            raise RuntimeError("down")
        with pytest.raises(RuntimeError, match="down"):
            lead.check_if_lead(root, cfg_path, token=lambda: TOKEN,
                               notify=down, journal=Board(), now=NOON)
        assert not told.exists()

        def gone(text):
            told.unlink()
            return False
        caplog.clear()
        with pytest.raises(lead.BadRecord):
            lead.check_if_lead(root, cfg_path, token=lambda: TOKEN,
                               notify=gone, journal=Board(), now=NOON)
        assert not told.exists()
        assert [r for r in caplog.records if r.levelname == "WARNING"] == []

        # One that cannot be taken back (a folder now) counts as told,
        # with a warning, and what stopped the message comes out.
        def folder(text):
            told.unlink()
            (told / "x").mkdir(parents=True)
            raise RuntimeError("down")
        with pytest.raises(RuntimeError, match="down"):
            lead.check_if_lead(root, cfg_path, token=lambda: TOKEN,
                               notify=folder, journal=Board(), now=NOON)
        assert told.is_dir()
        assert ("the message that its record stops it did not go out but "
                "counts as told: its record cannot be put back"
                in caplog.text)

    @pytest.mark.parametrize("told", [
        "", "noon\n", "x" * 100, "2999-01-01T00:00:00Z\n",
        "2026-12-17T11:00:00+00:00\n", "2026-12-17T11:00:00\n"])
    def test_a_time_told_it_cannot_read_or_still_to_come_is_told_again(
            self, fake, cfg_path, root, told):
        self.bad(root)
        lead.told_path(root, cfg_path.parent).write_text(told)
        slack = Slack()
        for now in (NOON, NOON + HOUR):
            with pytest.raises(lead.BadRecord):
                lead.check_if_lead(root, cfg_path, token=lambda: TOKEN,
                                   notify=slack, journal=Board(), now=now)
        # Written over: once, not at every check.
        assert len(slack.said) == 1
        assert lead.told_path(root, cfg_path.parent).read_text() == (
            lead._stamp(NOON) + "\n")

    def test_the_time_told_is_kept_beside_the_list_one_file_a_team(
            self, fake, cfg_path, root, tmp_path):
        """Out of the journal, which the record's own trouble may be in."""
        self.bad(root)
        before = set(root.rglob("*"))
        with pytest.raises(lead.BadRecord):
            lead.check_if_lead(root, cfg_path, token=lambda: TOKEN,
                               notify=Slack(), journal=Board(), now=NOON)
        # The lock it held is all it added there.
        assert set(root.rglob("*")) - before == {
            root / lead.STATE_DIR / lead.LOCK_FILE}
        told = lead.told_path(root, cfg_path.parent)
        assert told.parent == cfg_path.parent and told.is_file()
        assert told.name.startswith(lead.RECORD_TOLD_PREFIX)
        assert told.stat().st_mode & 0o777 == 0o600
        other = tmp_path / "other" / "journal"
        other.mkdir(parents=True)
        assert lead.told_path(other, cfg_path.parent) != told
        link = tmp_path / "link"
        link.symlink_to(root)
        assert lead.told_path(link, cfg_path.parent) == told

    def test_a_journal_path_of_any_bytes_has_a_told_file(self, tmp_path):
        """A name Linux allows that is no UTF-8 (read as surrogates)."""
        odd = tmp_path / "t\udcff" / "journal"
        told = lead.told_path(odd, tmp_path)
        assert told.parent == tmp_path and told != lead.told_path(
            tmp_path / "t" / "journal", tmp_path)

    def test_with_no_time_left_it_is_told_at_the_next_check(
            self, fake, cfg_path, root):
        self.bad(root)
        slack = Slack()
        for ticks in (iter([0.0, 0.0, 99.0]).__next__, None):
            with pytest.raises(lead.BadRecord):
                lead.check_if_lead(root, cfg_path, token=lambda: TOKEN,
                                   notify=slack, journal=Board(), now=NOON,
                                   **({"ticks": ticks} if ticks else {}))
            assert len(slack.said) == (0 if ticks else 1)

    @pytest.mark.parametrize("kind", ["link", "fifo"])
    def test_a_told_file_that_is_a_link_or_a_pipe_is_written_over(
            self, fake, cfg_path, root, tmp_path, kind):
        """Never read through, nor waited on: told once, and a plain file
        of its own put in its place; what a link named stays as it is."""
        self.bad(root)
        told = lead.told_path(root, cfg_path.parent)
        elsewhere = tmp_path / "elsewhere"
        elsewhere.write_text(lead._stamp(NOON - 2 * 24 * HOUR) + "\n")
        {"link": lambda: told.symlink_to(elsewhere),
         "fifo": lambda: os.mkfifo(told, 0o600)}[kind]()
        slack = Slack()
        for now in (NOON, NOON + HOUR):
            with no_hang(), pytest.raises(lead.BadRecord):
                lead.check_if_lead(root, cfg_path, token=lambda: TOKEN,
                                   notify=slack, journal=Board(), now=now)
        assert len(slack.said) == 1
        assert not told.is_symlink() and told.is_file()
        assert told.read_text() == lead._stamp(NOON) + "\n"
        assert elsewhere.read_text() == lead._stamp(NOON - 2 * 24 * HOUR) + "\n"

    def test_a_told_file_that_is_a_folder_is_not_read_and_nothing_said(
            self, fake, cfg_path, root, tmp_path, caplog):
        """It cannot be written over: not read as "never told", which
        would tell at every check."""
        self.bad(root)
        told = lead.told_path(root, cfg_path.parent)
        told.mkdir()
        slack = Slack()
        with caplog.at_level("WARNING", logger=lead.log.name):
            for now in (NOON, NOON + HOUR):
                with no_hang(), pytest.raises(lead.BadRecord):
                    lead.check_if_lead(root, cfg_path, token=lambda: TOKEN,
                                       notify=slack, journal=Board(),
                                       now=now)
        assert slack.said == []
        assert [r.levelname for r in caplog.records] == ["WARNING"] * 2
        assert caplog.records[0].getMessage().startswith(
            "helpers check: not told that its record stops it: ")
        assert list(told.iterdir()) == []
        assert not [p for p in told.parent.iterdir()
                    if p.name.startswith(f".{told.name}.")]

    def test_a_told_file_that_is_a_folder_leaves_nothing_open(
            self, cfg_path, root):
        told = lead.told_path(root, cfg_path.parent)
        told.mkdir()
        before = len(os.listdir("/dev/fd"))
        for _ in range(3):
            assert lead._told_at(told) is None  # and not written over
        assert len(os.listdir("/dev/fd")) == before

    def test_a_told_file_that_cannot_be_read_is_not_never_told(
            self, cfg_path, root, monkeypatch):
        """Read as "never told", it would tell at every check."""
        def unreadable(*args):
            raise OSError(errno.EIO, "I/O error")
        monkeypatch.setattr(lead, "_open_own", unreadable)
        with pytest.raises(OSError, match="I/O error"):
            lead._told_at(lead.told_path(root, cfg_path.parent))

    def test_when_its_record_is_busy_it_is_told_at_the_next_check(
            self, fake, cfg_path, root):
        """One check at a time tells it."""
        self.bad(root)
        told = lead.told_path(root, cfg_path.parent)
        seen = []
        with open(root / lead.STATE_DIR / lead.LOCK_FILE, "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            lead._bad_record(root, told, seen.append, NOON,
                             lead.BadRecord("x"), 10.0,
                             iter([0.0, 99.0, 99.0]).__next__)
        assert seen == []
        lead._bad_record(root, told, seen.append, NOON, lead.BadRecord("x"),
                         10.0, iter([0.0] * 9).__next__)
        assert len(seen) == 1

    @pytest.mark.parametrize("what", ["folder", "lock"])
    def test_a_record_folder_or_lock_that_is_a_link_is_told(
            self, fake, cfg_path, root, tmp_path, what):
        """It stops the check as a record not as written does, and the
        Operator hears so once a day; nothing is written through it."""
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        root.mkdir(parents=True)
        if what == "folder":
            (root / lead.STATE_DIR).symlink_to(elsewhere)
            named = root / lead.STATE_DIR
        else:
            (root / lead.STATE_DIR).mkdir(parents=True)
            (root / lead.STATE_DIR / lead.LOCK_FILE).symlink_to(
                elsewhere / "lock")
            named = root / lead.STATE_DIR / lead.LOCK_FILE
        slack = Slack()
        for now in (NOON, NOON + HOUR, NOON + 25 * HOUR):
            with pytest.raises(lead.BadRecord):
                lead.check_if_lead(root, cfg_path, token=lambda: TOKEN,
                                   notify=slack, journal=Board(), now=now)
        assert len(slack.said) == 2
        assert slack.said[0].startswith(
            f"The lead does not follow your helpers now: {named} cannot be "
            f"opened as a ")
        assert list(elsewhere.iterdir()) == []
        assert fake.calls == []

    def test_a_record_folder_that_is_a_link_is_told_with_no_token_either(
            self, fake, cfg_path, root, tmp_path):
        def none():
            raise lead.SignIn("no token")
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        root.mkdir(parents=True)
        (root / lead.STATE_DIR).symlink_to(elsewhere)
        slack = Slack()
        with pytest.raises(lead.SignIn):
            lead.check_if_lead(root, cfg_path, token=none, notify=slack,
                               journal=Board(), now=NOON)
        [said] = slack.said
        assert "cannot be opened as a folder of its own" in said
        assert list(elsewhere.iterdir()) == []

    def test_its_words_reach_slack_as_text(self, fake, cfg_path, root):
        (root / lead.STATE_DIR).mkdir(parents=True)
        lead.state_path(root).write_text(
            '{"sent": {"<!channel>": {}}, "reviewed": []}')
        slack = Slack()
        with pytest.raises(lead.BadRecord):
            lead.check_if_lead(root, cfg_path, token=lambda: TOKEN,
                               notify=slack, journal=Board(), now=NOON)
        [said] = slack.said
        assert "&lt;!channel&gt;" in said and "<!" not in said

    @pytest.mark.parametrize("old", ["recent", "empty folder", "folder"])
    def test_an_old_told_file_in_the_journal_is_left_alone(
            self, fake, cfg_path, root, old):
        """An earlier version kept the time told in the journal: it is
        neither read nor changed, nor in the way."""
        self.bad(root)
        before = root / lead.STATE_DIR / "record-told"
        if old == "recent":
            before.write_text(lead._stamp(NOON - HOUR) + "\n")
        else:
            before.mkdir()
            if old == "folder":
                (before / "kept").write_text("")
        slack = Slack()
        for now in (NOON, NOON + HOUR):
            with pytest.raises(lead.BadRecord):
                lead.check_if_lead(root, cfg_path, token=lambda: TOKEN,
                                   notify=slack, journal=Board(), now=now)
        assert len(slack.said) == 1
        if old == "recent":
            assert before.read_text() == lead._stamp(NOON - HOUR) + "\n"
        else:
            assert before.is_dir()
            assert (before / "kept").exists() == (old == "folder")

    def test_one_that_cannot_be_noted_is_not_said(
            self, fake, cfg_path, root, monkeypatch, caplog):
        """Said only once noted: else it would come at every check."""
        self.bad(root)

        def replace(src, dst, **kw):
            raise PermissionError(errno.EACCES, "Permission denied")
        monkeypatch.setattr(lead.os, "replace", replace)
        seen = []
        with caplog.at_level("WARNING", logger=lead.log.name):
            for now in (NOON, NOON + HOUR):
                with pytest.raises(lead.BadRecord):
                    lead.check_if_lead(root, cfg_path, token=lambda: TOKEN,
                                       notify=seen.append, journal=Board(),
                                       now=now)
        assert seen == []
        assert [r.levelname for r in caplog.records] == ["WARNING"] * 2
        assert "Permission denied" in caplog.records[0].getMessage()
        # The new file it wrote aside is gone again.
        assert [p.name for p in cfg_path.parent.iterdir()
                if p.name.startswith(".")] == []

    def test_a_message_not_sent_whose_note_cannot_be_taken_back_is_logged(
            self, fake, cfg_path, root, caplog):
        """Then it waits a day: never at every check."""
        self.bad(root)
        told = lead.told_path(root, cfg_path.parent)

        def notify(text):
            told.unlink()
            told.mkdir()
            return False
        with caplog.at_level("WARNING", logger=lead.log.name):
            with pytest.raises(lead.BadRecord):
                lead.check_if_lead(root, cfg_path, token=lambda: TOKEN,
                                   notify=notify, journal=Board(), now=NOON)
        assert [r.levelname for r in caplog.records] == ["WARNING"]

    def test_with_no_token_either_the_record_is_told_first(
            self, fake, cfg_path, root):
        def none():
            raise lead.SignIn("no token")
        self.bad(root)
        slack = Slack()
        for now in (NOON, NOON + HOUR):
            with pytest.raises(lead.SignIn):
                lead.check_if_lead(root, cfg_path, token=none, notify=slack,
                                   journal=Board(), now=now)
        [said] = slack.said
        assert said.startswith("The lead does not follow your helpers now: ")
        assert "Show this to the lead" in said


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
        def load(result):
            if isinstance(result, OSError):  # its settings a folder, say
                raise result
            return None if result is None else Fake(result)
        for result, said in ((True, True), (False, False),
                             (RuntimeError("down"), False), (None, False),
                             (IsADirectoryError(21, "a folder"), False)):
            monkeypatch.setattr(notify.SlackNotifier, "try_load",
                                lambda result=result: load(result))
            assert lead._slack()("hello") is said

    def test_a_routine_message_goes_to_the_log_channel_first(
            self, monkeypatch):
        from tigerharness.slack_bridge import notify

        said: list[str] = []

        class Fake:
            def __init__(self, where, works=True):
                self.where, self.works = where, works

            def dm_text(self, text):
                said.append(self.where)
                return self.works
        for log, dm, where in (
                (Fake("log"), Fake("dm"), ["log"]),
                # No log channel: this check's log, not a person.
                (None, Fake("dm"), []), (None, None, []),
                (Fake("log", False), Fake("dm"), ["log", "dm"]),  # refused
                (Fake("log", False), None, ["log"])):
            said.clear()
            monkeypatch.setattr(notify.SlackNotifier, "for_log_channel",
                                lambda log=log: log)
            monkeypatch.setattr(notify.SlackNotifier, "try_load",
                                lambda dm=dm: dm)
            assert lead._slack(to_log=True)("hello") is (
                dm is not None or log is None or log.works)
            assert said == where
        # Without to_log, the log channel is not asked.
        said.clear()
        monkeypatch.setattr(notify.SlackNotifier, "for_log_channel",
                            lambda: Fake("log"))
        monkeypatch.setattr(notify.SlackNotifier, "try_load",
                            lambda: Fake("dm"))
        assert lead._slack()("hello") is True and said == ["dm"]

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


@pytest.mark.parametrize("exits,code", [(None, 0), (2, 2), (0, 1),
                                        ("no", 1)])
def test_a_board_command_that_exits_is_a_failure_here(monkeypatch, exits,
                                                     code):
    """Its words refused, say: argparse exits, and the caller (the drive
    timer's report) must go on."""
    import types

    def main(argv):
        if exits is None:
            return 0
        raise SystemExit(exits)
    monkeypatch.setitem(sys.modules, "tigerharness.journal.cli",
                        types.SimpleNamespace(main=main))
    assert lead._board(["resume", "--x"]) == code


@pytest.mark.skipif(not sys.platform.startswith("linux"),
                    reason="the journal's CLI loads the drive timer")
def test_the_boards_own_commands_run_here(root, task):
    import types
    assert lead._board(["--journal-dir", str(root), "stop", task]) == 0
    assert status_of(root, task) == "paused"
    check = types.SimpleNamespace(root=root, deadline=100.0,
                                  ticks=lambda: 50.0)
    assert lead._board(lead.resume_argv(
        check, task, "helper Sai gave back the work order in issue #7")) == 0
    assert status_of(root, task) == "pending"
    assert (root / "active" / task / "progress.md").read_text().endswith(
        "the helpers check (helper Sai gave back the work order in issue "
        "#7) resumed this task (`journal resume`)\n")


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

    @pytest.mark.parametrize("error", [
        SetupError("helpers.json cannot be read"), SystemExit(2)])
    def test_a_failure_there_stops_nothing_else(self, team, monkeypatch,
                                                caplog, error):
        def broken(team_dir):
            raise error
        monkeypatch.setattr(drive_feed, "_follow_helpers", broken)
        monkeypatch.setattr(drive_feed, "_unit_ended", lambda *a: None)
        drive_feed.unit_ended(team, None, {}, NOON)
        assert (f"following the helpers: {type(error).__name__}"
                in caplog.text)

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
