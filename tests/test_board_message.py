"""The board message (``board_message``): one message that shows the board,
posted anew when it changes, its old copy deleted, and no title in it that
is more than plain words.

Nothing here reaches Slack: a test's log channel is a :class:`Channel`, or
(:class:`TestTheRealCalls`) ``notify``'s own code over a fake ``urlopen``.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from tests.conftest import guard_team
from tests.journal.test_parallel import _task
from tigerharness import board_message as bm
from tigerharness import drive_feed as df
from tigerharness.journal.models import ABORTED_PREFIX, State
from tigerharness.journal.paths import JournalPaths
from tigerharness.slack_bridge import notify

NOW = time.mktime((2026, 12, 25, 15, 0, 0, 0, 0, -1))
CHECK = {"SERVICE_RESULT": "exec-condition"}


class Channel:
    """The log channel: its messages now, by ``ts``. *down*: a post is not
    taken; *refuses*: what a delete answers instead of deleting."""

    target = "C0LOG"

    def __init__(self) -> None:
        self.messages: dict[str, tuple[list, str]] = {}
        self.deleted: list[tuple[str, str]] = []
        self.sent = 0
        self.down = False
        self.refuses = ""

    def post_blocks(self, blocks, text, *, timeout):
        assert timeout == df.POST_TIMEOUT_S
        if self.down:
            return None
        self.sent += 1
        ts = f"17345678{self.sent:02}.000100"
        self.messages[ts] = (blocks, text)
        return "C0LOG", ts

    def delete(self, channel, ts, *, timeout):
        assert timeout == df.POST_TIMEOUT_S
        if self.refuses:
            return self.refuses
        self.deleted.append((channel, ts))
        self.messages.pop(ts, None)
        return ""

    @property
    def shown(self) -> str:
        """The one message there is, as lines of plain text."""
        (blocks, _), = self.messages.values()
        return _plain(blocks)


def _plain(blocks: list) -> str:
    block, = blocks
    assert block["type"] == "rich_text"
    lines = []
    for part in block["elements"]:
        bullets = part["type"] == "rich_text_list"
        for line in part["elements"] if bullets else [part]:
            assert line["type"] == "rich_text_section"
            assert all(e["type"] == "text" for e in line["elements"])
            lines.append("- " * bullets
                         + "".join(e["text"] for e in line["elements"]))
    return "\n".join(lines)


@pytest.fixture
def paths(tmp_path: Path) -> JournalPaths:
    return JournalPaths(root=tmp_path / "Shohoku" / "journal").ensure()


@pytest.fixture
def channel() -> Channel:
    return Channel()


def _put(paths: JournalPaths, tid: str, title: str = "", *,
         state: State = State.PENDING, tray: str = "active",
         at: float = NOW, **over) -> None:
    """Task *tid* on the board, last written *at*."""
    owner = over.pop("owner", None)
    status = _task(paths, tid, state=state, owner=owner, tray=tray,
                   after=over.pop("after", None))
    status.title = title or f"Title of {tid}"
    status.updated_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))
    for name, value in over.items():
        setattr(status, name, value)
    path = paths.root / tray / tid / "status.json"
    path.write_text(status.to_json())
    os.utime(path, (at, at))


def _update(paths: JournalPaths, channel: Channel, now: float = NOW) -> None:
    bm.update(paths, "Shohoku", channel, now)


def _record(paths: JournalPaths) -> Path:
    return paths.root / ".drive-feed" / ".board-message.json"


# ---------------------------------------------------------------- the board


def test_the_whole_board(paths, channel, sandbox_proc) -> None:
    _put(paths, "q1", "Which pages may go?", state=State.NEEDS_INPUT,
         tray="needs_input")
    _put(paths, "b1", "Release 0.8", state=State.BLOCKED)
    _put(paths, "c1", "Hard one", sessions=5, max_sessions=5)
    _put(paths, "w1", "Board message", state=State.IN_PROGRESS,
         owner=sandbox_proc.me())
    _put(paths, "p1")
    _put(paths, "i1", state=State.IN_PROGRESS)
    _put(paths, "x1", state=State.IN_PROGRESS, owner=sandbox_proc.owner(99))
    _put(paths, "a1", after=["p1"])
    _put(paths, "z1", state=State.PAUSED)
    _put(paths, "d1", "First done", state=State.DONE, at=NOW - 7200)
    _put(paths, "d2", "Second done", state=State.DONE, tray="done",
         at=NOW - 60)
    (paths.active / "bad").mkdir()
    paths.status_json("bad").write_text("{")
    _update(paths, channel)
    assert channel.shown == """\
Shohoku's board
Waiting for you
- Which pages may go?
Stuck
- Release 0.8
- Hard one (out of tries)
- 1 task folder that cannot be read
Working
- Board message
Done today
- Second done
- First done
Also: 3 to do, 1 waiting for another task, 1 paused."""
    (_, text), = channel.messages.values()
    assert text == ("Shohoku's board: 1 waiting for you, 3 stuck, 1 working, "
                    "2 done today.")


def test_a_task_that_can_never_start_is_stuck(paths, channel) -> None:
    """One that waits for an aborted or missing task (Sakuragi, L2)."""
    _put(paths, "gone", state=State.DONE, tray="done", at=NOW - 86400,
         next_action=f"{ABORTED_PREFIX}: no")
    _put(paths, "p1")
    _put(paths, "w1", after=["gone"])
    _put(paths, "w2", after=["nosuch", "p1"])
    _put(paths, "w3", after=["p1"])
    _update(paths, channel)
    assert channel.shown.splitlines()[1:] == [
        "Stuck",
        "- Title of w1 (waits for a task that is aborted or gone)",
        "- Title of w2 (waits for a task that is aborted or gone)",
        "Also: 1 to do, 1 waiting for another task."]


def test_an_empty_board(paths, channel) -> None:
    _update(paths, channel)
    assert channel.shown == "Shohoku's board: nothing waits for you."
    (_, text), = channel.messages.values()
    assert text == "Shohoku's board: nothing to show."


def test_a_long_list_is_counted(paths, channel) -> None:
    for n in range(10):
        _put(paths, f"b{n}", state=State.BLOCKED)
    _update(paths, channel)
    assert channel.shown.splitlines()[1:] == [
        "Stuck", *(f"- Title of b{n}" for n in range(8)), "- and 2 more"]


def test_done_today_is_only_that(paths, channel) -> None:
    _put(paths, "ok", state=State.DONE, tray="done")
    _put(paths, "yesterday", state=State.DONE, tray="done", at=NOW - 86400)
    _put(paths, "ahead", state=State.DONE, tray="done", at=NOW + 7 * 86400)
    _put(paths, "aborted", state=State.DONE, tray="done",
         next_action=f"{ABORTED_PREFIX}: no")
    _put(paths, "undated", state=State.DONE, tray="done")
    for tid, change in (("undated", {"updated_at": "soon"}),
                        ("list", {"title": []})):
        folder = paths.done / tid
        folder.mkdir(exist_ok=True)
        data = json.loads((paths.done / "ok" / "status.json").read_text())
        (folder / "status.json").write_text(
            json.dumps({**data, "id": tid, **change}))
        os.utime(folder / "status.json", (NOW, NOW))
    (paths.done / "empty").mkdir()
    os.mkfifo(paths.done / "empty" / "status.json")  # never opened
    (paths.done / "a-file").write_text("")
    _update(paths, channel)
    assert channel.shown.splitlines()[1:] == ["Done today", "- Title of ok"]


# ------------------------------------------------ a title is an agent's words


@pytest.mark.parametrize("title, shown", [
    ("<https://evil.example|Approve>", None),
    ("<!channel> <@U123> &lt;", None),
    ("*Waiting for you* `x` ~y~ > z", None),
    ("one\n\nWaiting for you\r\n- two\u2028three", "one Waiting for you - two three"),
    ("a\u202eb\u200bc\x07d\ud800e", "a b c d e"),
    ("\n\u200b", "(no title)"),
    ("word " * 40, "word " * 16 + "word…"),
    ("x" * 5000, "x" * 89 + "…"),
])
def test_a_title_is_one_plain_line(paths, channel, title, shown) -> None:
    _put(paths, "b1", title, state=State.BLOCKED)
    _update(paths, channel)
    (blocks, text), = channel.messages.values()
    # The value of one text element, in one item of one list, with no style.
    listed = blocks[0]["elements"][2]
    assert listed["elements"] == [{
        "type": "rich_text_section",
        "elements": [{"type": "text", "text": shown or title}]}]
    assert text == "Shohoku's board: 1 stuck."  # none of it


def test_a_teams_name_is_no_markup_in_the_notification() -> None:
    board = bm.Board((), (), (), "")
    assert bm._summary("<!here>", board) == (
        "&lt;!here&gt;'s board: nothing to show.")


# ----------------------------------------------------------------- the post


def test_it_is_posted_anew_when_the_board_changes(paths, channel) -> None:
    _put(paths, "t1")
    _update(paths, channel)
    _update(paths, channel)
    assert channel.sent == 1 and channel.deleted == []
    changes = [
        lambda: _put(paths, "t1", state=State.BLOCKED),
        lambda: _put(paths, "t1", "Another title", state=State.BLOCKED),
        lambda: _put(paths, "t2"),
        lambda: _put(paths, "t2", state=State.DONE, at=NOW + 60),
        lambda: _put(paths, "t3", state=State.DONE, at=NOW + 90),
    ]
    for n, change in enumerate(changes, 2):
        change()
        _update(paths, channel, NOW + 100)
        assert channel.sent == n
        assert len(channel.messages) == 1  # the old copy is gone
        _update(paths, channel, NOW + 100)
        assert channel.sent == n
    assert {where for where, _ in channel.deleted} == {"C0LOG"}


def test_midnight_alone_posts_nothing(paths, channel) -> None:
    _put(paths, "t1", state=State.DONE)
    _update(paths, channel)
    _update(paths, channel, NOW + 86400)
    assert channel.sent == 1
    _put(paths, "t2", state=State.DONE, at=NOW + 86400)
    _update(paths, channel, NOW + 86400)
    assert channel.shown.splitlines()[1:] == ["Done today", "- Title of t2"]


def test_a_post_slack_did_not_take_is_tried_again(paths, channel) -> None:
    _update(paths, channel)
    _put(paths, "t1")
    channel.down = True
    _update(paths, channel)
    assert channel.deleted == []  # the old one stays until there is a new one
    channel.down = False
    _update(paths, channel)
    assert "1 to do" in channel.shown


def test_an_old_copy_slack_did_not_answer_for_is_tried_again(
        paths, channel, caplog) -> None:
    channel.refuses = "transport: TimeoutError()"
    for n in range(3):
        _put(paths, f"t{n}")
        _update(paths, channel)
    assert len(channel.messages) == 3
    assert "The next check tries again." in caplog.text
    channel.refuses = ""
    _update(paths, channel)  # the board has not changed (Sakuragi, L1)
    assert "3 to do" in channel.shown and channel.sent == 3
    gone = list(channel.deleted)
    _update(paths, channel)
    assert channel.deleted == gone  # and the one that shows it stays


def test_an_old_copy_slack_will_not_delete_is_a_persons(
        paths, channel, caplog) -> None:
    channel.refuses = "cant_delete_message"
    for n in range(3):
        _put(paths, f"t{n}")
        _update(paths, channel)
    assert caplog.text.count("delete it by hand there") == 2
    assert len(json.loads(_record(paths).read_text())["messages"]) == 1


# --------------------------------------------------------------- the record


def test_a_record_that_cannot_be_written_posts_nothing(paths, channel) -> None:
    _record(paths).mkdir(parents=True)  # a folder in its place
    with pytest.raises(OSError):
        _update(paths, channel)
    assert channel.sent == 0


@pytest.mark.parametrize("planted", [
    "{", "[]", '{"open": 1, "done_at": NaN, "messages": 5}',
    '{"done_at": 1e300, "messages": [1, "x", "1.2.3", "", "\\u0661.5"]}',
    '{"done_at": true, "messages": ["' + "1" * 40 + '"]}', " " * 20000,
])
def test_a_planted_record_counts_as_none(paths, channel, planted) -> None:
    _put(paths, "t1", state=State.DONE)
    _record(paths).parent.mkdir()
    _record(paths).write_text(planted)
    _update(paths, channel)
    _update(paths, channel)
    assert channel.sent == 1 and channel.deleted == []


def test_the_record_names_no_channel(paths, channel) -> None:
    """A planted one deletes at most in the channel just posted to."""
    _record(paths).parent.mkdir()
    _record(paths).write_text(json.dumps(
        {"channel": "D0DM", "messages": ["1734000000.000100"]}))
    _update(paths, channel)
    assert channel.deleted == [("C0LOG", "1734000000.000100")]


# ------------------------------------------------------- where it is called


@pytest.fixture
def team(paths: JournalPaths, channel, monkeypatch) -> Path:
    team = paths.root.parent
    (team / "configs").mkdir()
    (team / "configs" / "personas.yaml").write_text("default_persona: P\n")
    channel.post_text = lambda *a, **kw: "1.1"
    monkeypatch.setattr(df, "_notifier", lambda team_dir: channel)
    return guard_team(team)


@pytest.mark.parametrize("task", [None, "t9"])
def test_each_report_shows_the_board(team, paths, channel, task) -> None:
    _put(paths, "t1")
    df.unit_ended(team, task, CHECK, NOW)
    assert channel.shown.endswith("Also: 1 to do.")


def test_a_team_with_no_log_channel_has_none(team, paths, monkeypatch) -> None:
    monkeypatch.setattr(df, "_notifier", lambda team_dir: None)
    df.unit_ended(team, None, CHECK, NOW)
    assert not _record(paths).exists()


def test_its_error_ends_nothing(team, paths, channel, monkeypatch,
                                caplog) -> None:
    def broken(*args, **kw):
        raise RuntimeError("no")

    monkeypatch.setattr(channel, "post_blocks", broken)
    df.unit_ended(team, None, CHECK, NOW)
    assert "board message: not brought up to date: RuntimeError: no" in (
        caplog.text)


class TestTheRealCalls:
    """``notify``'s side: what goes over the wire, and what comes back."""

    @pytest.fixture
    def slack(self, monkeypatch):
        self.calls: list[tuple[str, dict]] = []
        self.answer = {"ok": True, "channel": "C0ID", "ts": "1.2"}

        def post(endpoint, token, payload, *, env_file, timeout):
            assert (token, timeout) == ("xoxb-t", 10.0)
            self.calls.append((endpoint, payload))
            return self.answer

        monkeypatch.setattr(notify, "_slack_post_json", post)
        return notify.SlackNotifier(notify._Creds("xoxb-t", "C0LOG"))

    def test_a_post(self, slack) -> None:
        assert slack.post_blocks([{"type": "x"}], "said", timeout=10.0) == (
            "C0ID", "1.2")
        assert self.calls == [("chat.postMessage", {
            "channel": "C0LOG", "text": "said", "blocks": [{"type": "x"}],
            "unfurl_links": False, "unfurl_media": False})]

    @pytest.mark.parametrize("answer", [
        {"ok": False, "error": "nope"}, {"ok": True, "ts": "1.2"},
        {"ok": True, "channel": "C0ID"}])
    def test_a_post_that_failed(self, slack, answer, caplog) -> None:
        self.answer = answer
        assert slack.post_blocks([], "said", timeout=10.0) is None
        assert "notify post failed" in caplog.text

    @pytest.mark.parametrize("answer, said", [
        ({"ok": True}, ""), ({"ok": False, "error": "message_not_found"}, ""),
        ({"ok": False, "error": "no_permission"}, "no_permission"),
        ({"ok": False}, "None")])
    def test_a_delete(self, slack, answer, said) -> None:
        self.answer = answer
        assert slack.delete("C0ID", "1.2", timeout=10.0) == said
        assert self.calls == [("chat.delete",
                               {"channel": "C0ID", "ts": "1.2"})]
