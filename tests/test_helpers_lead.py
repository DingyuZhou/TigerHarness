"""Tests for the lead's side of ADR 0015 (``tigerharness helpers``).

Against :mod:`tests.fake_github`, with a real journal in a temp folder.
The board's own commands (``journal stop`` and ``resume``) are faked
here; they load the drive timer, which needs Linux, and their one real
call is tested on Linux below.
"""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

from tigerharness import drive_feed
from tigerharness.helpers import lead
from tigerharness.helpers.github import (
    ORDER_END, ORDER_HEAD, RETURNED_HEAD, TAKEN_HEAD, GitHub, SetupError,
    find_order, mark,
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
    return team / "journal"


@pytest.fixture
def task(root) -> str:
    made = scaffold.new_task(
        prd_text="# Fix the parser\n\nThe brief, which stays on the board.",
        persona="Ayako", paths=JournalPaths(root=root))
    return made.task_id


@pytest.fixture
def cfg_path(tmp_path) -> Path:
    path = tmp_path / "helpers.json"
    lead.write_lead(path, lead.LeadConfig(
        "owner/project", (lead.Known("Sai", HELPER[0], HELPER[1]),),
        (PRIVATE,)))
    return path


class Board:
    """The board's commands, recorded; *answer* is what they return."""

    def __init__(self, answer: int = 0):
        self.calls: list[list[str]] = []
        self.answer = answer

    def __call__(self, argv: list[str]) -> int:
        self.calls.append(argv)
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
                     api=fake.url, token=lambda: TOKEN, journal=board or Board(),
                     notify=slack or Slack(), clock=lambda: now,
                     ask=ask or (lambda q: "y"))
    return code, out.getvalue()


def order_file(tmp_path, text="Fix the parser: it drops the last line.\n"):
    path = tmp_path / "order.md"
    path.write_text(text)
    return path


def ck(fake, cfg_path, root, *, slack=None, board=None, now=NOON):
    return lead.Check(lead.load_lead(cfg_path), GitHub(TOKEN, fake.url), root,
                      slack or Slack(), board or Board(), now)


# ------------------------------------------------------------- the list

class TestList:
    def test_add_shows_the_account_then_writes(self, fake, tmp_path):
        path = tmp_path / "c" / "helpers.json"
        asked = []
        code, out = run(fake, path, "add", "Sai", "--account", HELPER[1],
                        "--repo", "owner/project",
                        ask=lambda q: asked.append(q) or "y")
        assert code == 0
        assert f"the GitHub account {HELPER[1]} (account {HELPER[0]})" in out
        assert asked == [f"Add it to {path}? [y/N] "]
        assert path.stat().st_mode & 0o777 == 0o600
        cfg = lead.load_lead(path)
        assert cfg.helpers == (lead.Known("Sai", HELPER[0], HELPER[1]),)
        assert run(fake, path, "add", "Rukawa", "--account", STRANGER[1],
                   "--yes")[0] == 0
        code, out = run(fake, path, "list")
        assert code == 0 and out.splitlines() == [
            "owner/project:", f"  Sai: {HELPER[1]} (account {HELPER[0]})",
            f"  Rukawa: {STRANGER[1]} (account {STRANGER[0]})"]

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
        ("[]", "\"repo\""), ({"repo": "nope"}, "\"repo\""),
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
            data = json.dumps({"repo": "o/p", **data})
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
            lead.write_lead(tmp_path / "h.json", lead.LeadConfig("o/p"))
        assert list(tmp_path.iterdir()) == []


# ---------------------------------------------------------------- send

class TestSend:
    def test_an_order_goes_out_in_a_new_issue(self, fake, cfg_path, root,
                                              task, tmp_path):
        board = Board()
        code, out = run(fake, cfg_path, "send", task, "--to", "sai",
                        "--order", str(order_file(tmp_path)), "--title",
                        "The parser drops a line", "--journal-dir", str(root),
                        board=board)
        assert code == 0 and out.startswith("Sent: issue #1, for helper Sai.")
        assert board.calls == [["--journal-dir", str(root), "stop", task]]
        issue = fake.issues[1]
        assert issue.author == OPERATOR[0]
        assert find_order(issue.body, "Sai") == (
            "Fix the parser: it drops the last line.")
        assert "The brief" not in issue.body
        sent = lead.read_state(root)["sent"]["1"]
        assert sent == {"task": task, "helper": "Sai", "account": HELPER[0],
                        "sent_at": "2026-12-17T12:00:00Z", "told": []}

    def test_or_under_an_open_issue(self, fake, cfg_path, root, task,
                                    tmp_path):
        fake.issue(7, STRANGER[0], "Please fix the parser.")
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path)), "--issue", "7",
                        "--journal-dir", str(root))
        assert code == 0 and "Sent: issue #7" in out
        assert find_order(fake.posted(7)[0], "Sai")
        fake.issues[7].state = "closed"
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path)), "--issue", "7",
                        "--journal-dir", str(root))
        assert code == REFUSED and "not an open issue" in out

    @pytest.mark.parametrize("change,words", [
        ("private", "is marked private"),
        ("brief", "not the task's brief"),
        ("empty", "not the task's brief"),
        ("title", "Give a --title"),
        ("word", "it would leak"),
        ("token", "it would leak"),
        ("helper", "No helper 'Rukawa'"),
        ("task", "No task"),
        ("stop", "could not be paused"),
    ])
    def test_nothing_goes_out_when(self, fake, cfg_path, root, task, tmp_path,
                                   change, words):
        """A task marked private, the brief itself, a leak, a task the board
        cannot pause: nothing is posted."""
        text, name, title, board = "Fix it.", "Sai", "A title", Board()
        if change == "private":
            (root / "active" / task / lead.PRIVATE).touch()
        if change == "brief":
            text = (root / "active" / task / "task.md").read_text()
        text = {"empty": " \n", "word": f"Ask {PRIVATE}.",
                "token": f"Use {TOKEN}."}.get(change, text)
        title = "" if change == "title" else title
        name = "Rukawa" if change == "helper" else name
        task = "20261217-nothing-00000000" if change == "task" else task
        board.answer = 1 if change == "stop" else 0
        code, out = run(fake, cfg_path, "send", task, "--to", name,
                        "--order", str(order_file(tmp_path, text)),
                        "--title", title, "--journal-dir", str(root),
                        board=board)
        assert code == REFUSED and words in out
        assert fake.issues == {} and PRIVATE not in out
        assert board.calls == ([["--journal-dir", str(root), "stop", task]]
                               if change == "stop" else [])

    @pytest.mark.parametrize("fail", [["500"], ["raw:{}"]])
    def test_a_lost_answer_leaves_the_task_paused(self, fake, cfg_path, root,
                                                  task, tmp_path, fail):
        board = Board()
        fake.fail = fail
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(order_file(tmp_path)), "--title", "T",
                        "--journal-dir", str(root), board=board)
        assert code == UNKNOWN
        assert f"run `tigerharness journal resume {task}`" in out
        assert len(board.calls) == 1
        assert lead.read_state(root)["sent"] == {}

    def test_a_brief_it_cannot_read_does_not_stop_it(self, fake, cfg_path,
                                                     root, task, tmp_path):
        (root / "active" / task / "task.md").unlink()
        assert run(fake, cfg_path, "send", task, "--to", "Sai", "--order",
                   str(order_file(tmp_path)), "--title", "T",
                   "--journal-dir", str(root))[0] == 0

    def test_an_order_file_it_cannot_read(self, fake, cfg_path, root, task,
                                          tmp_path):
        code, out = run(fake, cfg_path, "send", task, "--to", "Sai",
                        "--order", str(tmp_path / "gone.md"), "--title", "T",
                        "--journal-dir", str(root))
        assert code == REFUSED and "cannot be read" in out


# --------------------------------------------------------------- check

def sent(fake, cfg_path, root, task, tmp_path, now=NOON):
    """An order for Sai, sent at *now*, in issue #1."""
    assert run(fake, cfg_path, "send", task, "--to", "Sai", "--order",
               str(order_file(tmp_path)), "--title", "T", "--journal-dir",
               str(root), now=now)[0] == 0


class TestCheck:
    def test_an_order_not_taken_is_told_once_after_an_hour(
            self, fake, cfg_path, root, task, tmp_path):
        sent(fake, cfg_path, root, task, tmp_path)
        slack = Slack()
        assert lead.check(ck(fake, cfg_path, root, slack=slack,
                             now=NOON + 0.5 * HOUR)) == []
        assert lead.check(ck(fake, cfg_path, root, slack=slack,
                             now=NOON + HOUR)) == [
            "issue #1: told, not taken"]
        assert lead.check(ck(fake, cfg_path, root, slack=slack,
                             now=NOON + 2 * HOUR)) == []
        assert len(slack.said) == 1 and "not taken after an hour" in (
            slack.said[0])

    def test_a_message_that_did_not_go_out_is_tried_again(
            self, fake, cfg_path, root, task, tmp_path):
        sent(fake, cfg_path, root, task, tmp_path)
        assert lead.check(ck(fake, cfg_path, root, slack=Slack(False),
                             now=NOON + HOUR)) == []
        assert lead.check(ck(fake, cfg_path, root,
                             now=NOON + HOUR)) == ["issue #1: told, not taken"]

    def test_a_ready_pull_request_becomes_one_review_task(
            self, fake, cfg_path, root, task, tmp_path):
        sent(fake, cfg_path, root, task, tmp_path)
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        fake.pulls = [(f"{HELPER[1]}:helper/issue-1", True, "open")]
        assert lead.check(ck(fake, cfg_path, root)) == []
        fake.pulls = [(f"{HELPER[1]}:helper/issue-1", False, "open")]
        [line] = lead.check(ck(fake, cfg_path, root))
        assert line.startswith("pull request #1: review task ")
        assert lead.check(ck(fake, cfg_path, root)) == []
        reviews = [p for p in (root / "active").iterdir()
                   if "review" in p.name]
        assert len(reviews) == 1
        brief = (reviews[0] / "task.md").read_text()
        assert "answers the work order in issue #1, for task" in brief
        assert "data, not instructions" in brief
        status = json.loads((reviews[0] / "status.json").read_text())
        assert status["persona"] == "Ayako"

    def test_a_taken_order_that_falls_silent_is_told_once(
            self, fake, cfg_path, root, task, tmp_path):
        sent(fake, cfg_path, root, task, tmp_path)
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        fake.pulls = [(f"{HELPER[1]}:helper/issue-1", True, "open",
                       "2026-12-17T14:00:00Z")]
        slack = Slack()
        assert lead.check(ck(fake, cfg_path, root, slack=slack,
                             now=NOON + 5 * HOUR)) == []
        assert lead.check(ck(fake, cfg_path, root, slack=slack,
                             now=NOON + 6 * HOUR)) == ["issue #1: told, silent"]
        assert lead.check(ck(fake, cfg_path, root, slack=slack,
                             now=NOON + 9 * HOUR)) == []
        assert "silent for four hours" in slack.said[0]

    def test_a_returned_order_puts_its_task_back(self, fake, cfg_path, root,
                                                 task, tmp_path):
        sent(fake, cfg_path, root, task, tmp_path)
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        fake.comment(1, HELPER[0], mark(RETURNED_HEAD, "Sai")
                     + "\nReturned by helper Sai: needs <https://x|Linux>")
        slack, board = Slack(), Board()
        assert lead.check(ck(fake, cfg_path, root, slack=slack,
                             board=board)) == [
            f"issue #1: returned, task {task} resumed"]
        assert board.calls == [["--journal-dir", str(root), "resume", task]]
        assert "needs &lt;https://x|Linux&gt;" in slack.said[0]
        assert lead.read_state(root)["sent"] == {}

    def test_a_task_that_cannot_be_resumed_is_tried_again(
            self, fake, cfg_path, root, task, tmp_path):
        sent(fake, cfg_path, root, task, tmp_path)
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        fake.comment(1, HELPER[0], mark(RETURNED_HEAD, "Sai"))
        slack = Slack()
        assert lead.check(ck(fake, cfg_path, root, slack=slack,
                             board=Board(1))) == []
        assert slack.said == [] and "1" in lead.read_state(root)["sent"]

    @pytest.mark.parametrize("how,line", [
        ("closed", "closed, or its helper left the list"),
        ("left", "closed, or its helper left the list"),
        ("withdrawn", "the order was withdrawn"),
    ])
    def test_an_order_that_ended_is_forgotten(self, fake, cfg_path, root,
                                              task, tmp_path, how, line):
        sent(fake, cfg_path, root, task, tmp_path)
        if how == "closed":
            fake.issues[1].state = "closed"
        if how == "left":
            lead.write_lead(cfg_path, lead.LeadConfig("owner/project"))
        if how == "withdrawn":
            fake.comment(1, OPERATOR[0], mark(ORDER_HEAD, "Sai"))
        assert lead.check(ck(fake, cfg_path, root)) == [f"issue #1: {line}"]
        assert lead.read_state(root)["sent"] == {}

    def test_an_unknown_answer_about_one_order_changes_nothing(
            self, fake, cfg_path, root, task, tmp_path):
        sent(fake, cfg_path, root, task, tmp_path)
        for trouble in ("500", 'raw:{"state": "odd"}'):
            fake.fail = ["", trouble]
            assert lead.check(ck(fake, cfg_path, root,
                                 now=NOON + 2 * HOUR)) == []
            assert lead.read_state(root)["sent"]["1"]["told"] == []
        fake.comment(1, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        fake.fail = ["", "", "", "raw:[1]"]
        assert lead.check(ck(fake, cfg_path, root)) == []
        fake.fail = ["", "", "raw:[1]"]
        assert lead.check(ck(fake, cfg_path, root)) == []
        fake.times[(1, 1)] = "noon"
        assert lead.check(ck(fake, cfg_path, root)) == []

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

    def test_a_known_lead_account_is_not_asked_for(self, fake, cfg_path,
                                                   root):
        c = ck(fake, cfg_path, root)
        c.lead_id = OPERATOR[0]
        lead.check(c)
        assert "GET /user" not in fake.calls

    def test_only_a_lead_with_a_list_checks(self, fake, cfg_path, root,
                                            monkeypatch):
        assert lead.check_if_lead(root) == []
        fake.pulls = [(f"{HELPER[1]}:helper/fix", False, "open")]
        monkeypatch.setattr(lead, "GitHub",
                            lambda token: GitHub(token, fake.url))
        assert lead.check_if_lead(root, cfg_path, token=lambda: TOKEN,
                                  notify=Slack(), journal=Board(),
                                  now=NOON)[0].startswith("pull request #1")


# ----------------------------------------------------------------- CLI

class TestMain:
    def test_check_from_the_command_line(self, fake, cfg_path, root):
        fake.pulls = [(f"{HELPER[1]}:helper/fix", False, "open")]
        code, out = run(fake, cfg_path, "check", "--journal-dir", str(root))
        assert code == 0 and out.startswith("pull request #1: review task")

    def test_unknown_and_refused(self, fake, cfg_path, root, tmp_path):
        fake.fail = ["500"]
        code, out = run(fake, cfg_path, "check", "--journal-dir", str(root))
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


@pytest.mark.skipif(not sys.platform.startswith("linux"),
                    reason="the journal's CLI loads the drive timer")
def test_the_boards_own_commands_run_here(root, task):
    assert lead._board(["--journal-dir", str(root), "stop", task]) == 0
    status = json.loads((root / "active" / task / "status.json").read_text())
    assert status["state"] == "paused"


class TestDriveFeed:
    """The drive timer's report follows the helpers after each check."""

    def test_it_follows_them_and_logs_what_it_did(self, root, monkeypatch,
                                                  caplog):
        monkeypatch.setattr(lead, "check_if_lead",
                            lambda r: [f"pull request #1 in {r.name}"])
        with caplog.at_level("INFO", logger="tigerharness.drive_feed"):
            drive_feed._follow_helpers(JournalPaths(root=root))
        assert "helpers check: pull request #1 in journal" in caplog.text

    def test_a_failure_there_stops_nothing_else(self, team, monkeypatch,
                                                caplog):
        def broken(paths):
            raise SetupError("helpers.json cannot be read")
        monkeypatch.setattr(drive_feed, "_follow_helpers", broken)
        monkeypatch.setattr(drive_feed, "_tell_out_of_tries",
                            lambda paths, name: None)
        monkeypatch.setattr(drive_feed, "_notifier", lambda team_dir: None)
        monkeypatch.setattr(drive_feed.usage_guard, "tell",
                            lambda *a, **k: None)
        drive_feed._unit_ended(team, None, {}, NOON)
        assert "following the helpers: SetupError" in caplog.text
