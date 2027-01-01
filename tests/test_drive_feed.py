"""The drive feed (``drive_feed``): what a team's drives post to its Slack
log channel, and that it never fails, slows or changes a drive.

Nothing here reaches Slack: a test's notifier is a :class:`Slack` that
records its posts, or, in the end-to-end tests, a server on localhost
(:class:`SlackServer`) that the real ``notify`` code posts to.
"""
from __future__ import annotations

import http.server
import importlib
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from tests.journal.test_parallel import _task
from tests.conftest import claude_shim, guard_team, signals_blocked
from tigerharness import drive_feed as df
from tigerharness import drive_slots as ds
from tigerharness import drive_timer as dt
from tigerharness import vendors
from tigerharness.journal.models import ABORTED_PREFIX, State
from tigerharness.journal.paths import JournalPaths
from tigerharness.slack_bridge import notify

TASK = "20261209-221808-a-feed"
UNIT = f"claude-drive-shohoku@{TASK}.service"
CLEAN = {"SERVICE_RESULT": "success", "EXIT_CODE": "exited", "EXIT_STATUS": "0",
         "INVOCATION_ID": "inv1", "TIGERHARNESS_DRIVE_UNIT": UNIT}
CHECK = {"SERVICE_RESULT": "exec-condition"}
RESULT = '{"type":"result","result":"All done. <!channel>","num_turns":3}'


class Slack:
    """A log channel: records ``(text, thread_ts)`` of every post. *down*
    posts fail the way ``notify`` says so (None); *error* is raised; each
    post *takes* that many seconds."""

    def __init__(self) -> None:
        self.posts: list[tuple[str, str | None]] = []
        self.down = False
        self.error: Exception | None = None
        self.takes = 0.0

    def post_text(self, text: str, *, thread_ts: str | None = None,
                  timeout: float) -> str | None:
        assert timeout == df.POST_TIMEOUT_S
        time.sleep(self.takes)
        if self.error:
            raise self.error
        if self.down:
            return None
        self.posts.append((text, thread_ts))
        return f"ts{len(self.posts)}"

    @property
    def texts(self) -> list[str]:
        return [text for text, _ in self.posts]


@pytest.fixture
def team(tmp_path: Path) -> Path:
    """A team root as ``init`` makes it: ``configs/personas.yaml`` is what
    tells one apart (notify counts its failed sends in such a team)."""
    team = tmp_path / "Shohoku"
    (team / "configs").mkdir(parents=True)
    (team / "configs" / "personas.yaml").write_text("default_persona: P\n")
    return guard_team(team.resolve())


@pytest.fixture
def paths(team: Path) -> JournalPaths:
    return JournalPaths(root=team / "journal").ensure()


@pytest.fixture
def slack(monkeypatch: pytest.MonkeyPatch) -> Slack:
    """The team has a log channel, and this is it."""
    slack = Slack()
    monkeypatch.setattr(df, "_notifier", lambda team_dir: slack)
    return slack


@pytest.fixture(autouse=True)
def no_thread_outlives_its_test():
    """A thread left running has its signals open: it would take the
    SIGTERM another test sends this process, and end the test run."""
    before = set(threading.enumerate())
    yield
    for thread in set(threading.enumerate()) - before:
        thread.join(30)
        assert not thread.is_alive(), thread


def _until(what) -> None:
    deadline = time.monotonic() + 30
    while not what():
        assert time.monotonic() < deadline, "it never happened"
        time.sleep(0.01)


def _text(path: Path) -> str:
    """The file's text, or "" while it is not there."""
    try:
        return path.read_text()
    except FileNotFoundError:
        return ""


def _record(paths: JournalPaths) -> dict:
    return json.loads((paths.root / ".drive-feed" / f"{TASK}.json").read_text())


def _log(paths: JournalPaths, text: str) -> None:
    (paths.active / TASK / "progress.md").write_text(text)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _feed(team: Path, slack: Slack, **kw) -> tuple[df.Feed, Clock]:
    clock = Clock()
    return df.Feed(team, TASK, slack, invocation="inv1", clock=clock, **kw), clock


# ---------------------------------------------------------------- text


@pytest.mark.parametrize("text, shown", [
    ("  short  ", "short"),
    ("one two three", "one two…"),
    ("0123456789", "0123456789"),
    ("0123456789abc", "012345678…"),
])
def test_trim(text: str, shown: str) -> None:
    assert df._trim(text, 10) == shown and len(shown) <= 10


def test_text_cannot_mention_or_link() -> None:
    assert df._safe("a <!channel> & <x|y>", 99) == "a &lt;!channel&gt; &amp; &lt;x|y&gt;"


@pytest.mark.parametrize("text, shown", [
    ("**Done.** It is **b**, not c", "*Done.* It is *b*, not c"),
    ("2 ** 3 and 4 ** 5", "2 ** 3 and 4 ** 5"),
    ("**", "**"), ("****", "****"),
    ("2**10 is not 2**5", "2**10 is not 2**5"),
    ("src/**/*.py and tests/**/*.py", "src/**/*.py and tests/**/*.py"),
    ("f(**a) and g(**b)", "f(**a) and g(**b)"),
])
def test_bold_is_slacks(text: str, shown: str) -> None:
    assert df._safe(text, 99) == shown


@pytest.mark.parametrize("output, summary", [
    (b"", ""),
    (b"no json\n", ""),
    (b'{"result": "a"}\n{"result": " b "}\n{"result": 4}\n[1]\n\xff\n', "b"),
    ('{"result": "a\u2028b"}'.encode(), "a\u2028b"),
])
def test_summary(output: bytes, summary: str) -> None:
    assert df._summary(vendors.adapter("claude"), output) == summary


@pytest.mark.parametrize("seconds, shown", [
    (0, "less than a minute"), (29, "less than a minute"), (31, "1 min"),
    (600.4, "10 min"), (3570, "1 h 00 min"), (4320, "1 h 12 min"),
])
def test_took(seconds: float, shown: str) -> None:
    assert df._took(seconds) == shown


@pytest.mark.parametrize("text, entry", [
    ("", ""),
    ("# Progress: x\n", "Progress: x"),
    ("- one\n- two\n  goes on\n  and on\n\n", "two goes on and on"),
    ("- one\n  - sub a\n  - sub b\n    goes on\n", "sub b goes on"),
    ("- one\n\nplain words\n", "plain words"),
    ("- **Decision:** x\n---\n```\n", "**Decision:** x"),
    ("  indented from the start\n", "indented from the start"),
    ("- one\n\n  after a gap\n", "after a gap"),
])
def test_newest_entry(text: str, entry: str) -> None:
    assert df.newest_entry(text) == entry


# ---------------------------------------------------------------- the notifier


def test_the_log_channel_comes_from_the_teams_env_file(
    team: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    env = team / "configs" / ".env"
    assert notify.SlackNotifier.for_log_channel(team) is None  # no file
    env.write_text("SLACK_BOT_TOKEN=xoxb-1\nSLACK_ALLOWED_USER_IDS=U1\n"
                   "# SLACK_NOTIFY_CHANNEL=C1\n")
    assert notify.SlackNotifier.for_log_channel(team) is None  # a comment
    env.write_text("SLACK_NOTIFY_CHANNEL=C1\n")
    assert notify.SlackNotifier.for_log_channel(team) is None  # no token
    assert not caplog.records  # it runs at every check: never a warning
    env.write_text("SLACK_BOT_TOKEN=xoxb-1\nSLACK_NOTIFY_CHANNEL= C1 \n")
    creds = notify.SlackNotifier.for_log_channel(team)._creds
    assert (creds.bot_token, creds.target_user_id) == ("xoxb-1", "C1")
    assert creds.env_file["SLACK_NOTIFY_CHANNEL"] == "C1"
    monkeypatch.setenv("SLACK_NOTIFY_CHANNEL", "C2")
    assert notify.SlackNotifier.for_log_channel(team)._creds.target_user_id == "C2"


def test_no_secret_of_the_teams_reaches_the_log(
    team: Path, paths: JournalPaths, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An error from reading a ``.env`` that is not UTF-8 holds the file."""
    from tests.journal.test_cli import _seed

    _seed(paths, "t1", state=State.IN_PROGRESS, session_ref=None, sessions=3,
          max_sessions=3)  # out of tries, which a check tells in a DM
    (team / "configs" / ".env").write_bytes(
        b"SLACK_BOT_TOKEN=xoxb-secret\nX=\xe9\n")
    monkeypatch.chdir(team)
    assert df.open_feed(team, TASK, CLEAN) is None
    df.unit_ended(team, TASK, CLEAN, 1600.0)
    df.unit_ended(team, None, CHECK, 1600.0)
    assert [m.split(": UnicodeDecodeError: 'utf-8' codec")[0]
            for m in caplog.messages if "drive feed: " in m] == [
        f"drive feed: off for {TASK}", f"drive feed: after {TASK}",
        "drive feed: looking for tasks out of tries",
        "drive feed: after the check"]
    assert "secret" not in caplog.text


def test_status_text(team: Path) -> None:
    assert df.status_text(team).startswith("off: configs/.env sets no SLACK_NOTIFY_CHANNEL")
    env = team / "configs" / ".env"
    env.write_text("SLACK_BOT_TOKEN=xoxb-1\nSLACK_NOTIFY_CHANNEL=C1\n")
    assert df.status_text(team).startswith("on, in the Slack channel")
    env.write_bytes(b"SLACK_NOTIFY_CHANNEL=\xff\n")
    assert df.status_text(team).startswith("off: the team's .env cannot be read")


# ---------------------------------------------------------------- a drive


def test_a_drive_from_start_to_end(team: Path, paths: JournalPaths,
                                   slack: Slack) -> None:
    _task(paths, TASK, next_action="")
    _log(paths, "# Progress\n- before\n")
    feed, clock = _feed(team, slack)
    feed.start()
    _until(lambda: _record(paths)["ts"])
    assert slack.posts == [
        (f"Shohoku drive started: Task {TASK}\nP, `{TASK}`", None)]
    clock.now += 600
    feed._update()
    _log(paths, "# Progress\n- before\n- tests <pass>\n  all of them\n")
    clock.now += 600
    feed._update()
    clock.now += 600
    feed._update()
    feed.out.write(b"noise\n" + RESULT.encode() + b"\n\xff\n[1]\n{\"result\":4}\n")
    feed.finish()
    assert not feed._thread.is_alive()
    _task(paths, TASK, state=State.DONE, tray="active")
    df.unit_ended(team, TASK, CLEAN, 1000.0 + 4320)
    assert slack.posts[1:] == [
        ("10 min: nothing new in the progress log since the last update.", "ts1"),
        ("20 min: tests &lt;pass&gt; all of them", "ts1"),
        ("30 min: nothing new in the progress log since the last update.", "ts1"),
        ("Done after 1 h 12 min.\nAll done. &lt;!channel&gt;", "ts1")]
    assert not (paths.root / ".drive-feed" / f"{TASK}.json").exists()


def test_the_thread_posts_updates_until_the_drive_ends(
    team: Path, paths: JournalPaths, slack: Slack,
) -> None:
    _task(paths, TASK)
    feed, _ = _feed(team, slack, every=0.01)
    feed.start()
    _until(lambda: len(slack.posts) >= 3)
    feed.finish()
    assert not feed._thread.is_alive()
    count = len(slack.posts)
    time.sleep(0.05)
    assert len(slack.posts) == count


def test_the_pace_is_ten_minutes(team: Path, paths: JournalPaths,
                                 slack: Slack) -> None:
    waits = []

    class Stop:
        def wait(self, seconds: float) -> bool:
            waits.append(seconds)
            return len(waits) == 3

    feed = df.open_feed(team, TASK, CLEAN)
    feed._stop = Stop()
    feed._run()
    assert waits == [600, 600, 600] and len(slack.posts) == 3


def test_an_update_follows_the_task_to_its_tray(team: Path, paths: JournalPaths,
                                                slack: Slack) -> None:
    _task(paths, TASK)
    feed, _ = _feed(team, slack)
    feed._post_start()
    for tray in ("needs_input", "done"):
        (paths.active / TASK).exists() and paths.park(TASK)
        if tray == "done":
            paths.archive_parked(TASK)
        (paths.root / tray / TASK / "progress.md").write_text(f"- in {tray}\n")
        feed._update()
        assert slack.texts[-1].endswith(f": in {tray}")


def test_slack_down_at_the_start_is_tried_again(team: Path, paths: JournalPaths,
                                                slack: Slack) -> None:
    _task(paths, TASK)
    feed, _ = _feed(team, slack)
    slack.down = True
    feed._post_start()
    _log(paths, "- news\n")
    feed._update()
    assert slack.posts == [] and feed._record["ts"] is None
    slack.down = False
    feed._update()
    assert slack.texts[0].startswith("Shohoku drive started")
    assert slack.posts[1] == ("less than a minute: news", "ts1")


def test_news_slack_did_not_take_goes_out_with_the_next_update(
    team: Path, paths: JournalPaths, slack: Slack,
) -> None:
    _task(paths, TASK)
    feed, _ = _feed(team, slack)
    feed._post_start()
    _log(paths, "- news\n")
    slack.down = True
    feed._update()
    slack.down = False
    feed._update()
    assert slack.texts[1:] == ["less than a minute: news"]


def test_slack_down_to_the_end_still_tells_how_it_ended(
    team: Path, paths: JournalPaths, slack: Slack,
) -> None:
    _task(paths, TASK)
    feed, _ = _feed(team, slack)
    slack.down = True
    feed.start()
    feed.finish()
    slack.down = False
    df.unit_ended(team, TASK, CLEAN, 1000.0)
    assert slack.posts == [(f"Shohoku drive ended: Task {TASK}\n"
                            f"Not started after less than a minute.", None)]


def test_a_title_cannot_mention_anyone(team: Path, paths: JournalPaths,
                                       slack: Slack) -> None:
    status = _task(paths, TASK)
    status.title, status.persona = "<!here>", "<P>"
    paths.status_json(TASK).write_text(status.to_json())
    feed, _ = _feed(team, slack)
    feed._post_start()
    assert slack.texts == [
        f"Shohoku drive started: &lt;!here&gt;\n&lt;P&gt;, `{TASK}`"]


def test_a_task_that_cannot_be_read_is_named_by_its_id(
    team: Path, paths: JournalPaths, slack: Slack,
) -> None:
    feed, _ = _feed(team, slack)
    feed._post_start()
    feed._note()
    assert slack.texts == [f"Shohoku drive started: {TASK}\n`{TASK}`"]
    df.unit_ended(team, TASK, CLEAN, 1600.0)
    assert slack.texts[1:] == ["Ended after 10 min."]


# ---------------------------------------------------------------- trouble


def test_no_error_leaves_the_thread(team: Path, paths: JournalPaths, slack: Slack,
                                    caplog: pytest.LogCaptureFixture,
                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """Slack raising, and the feed's own code raising: logged, and the
    next update still goes out."""
    _task(paths, TASK)
    slack.error = ValueError("not JSON")
    feed, _ = _feed(team, slack, every=0.01)
    feed.start()
    _until(lambda: "a post failed: ValueError('not JSON')" in caplog.text)
    slack.error = None
    real, broken = df._progress, [True]

    def progress(*args):
        if broken:
            raise KeyError("x")
        return real(*args)

    monkeypatch.setattr(df, "_progress", progress)
    _until(lambda: "an update failed: KeyError('x')" in caplog.text)
    broken.clear()
    _until(lambda: len(slack.posts) >= 2)
    feed.finish()


def test_a_post_that_hangs_holds_the_end_up_for_seconds_at_most(
    team: Path, paths: JournalPaths, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    let_go = threading.Event()

    class Hung:
        def post_text(self, text, **kw):
            let_go.wait(30)

    monkeypatch.setattr(df, "JOIN_S", 0.05)
    feed, _ = _feed(team, Hung())
    feed.start()
    began = time.monotonic()
    feed.finish()
    assert time.monotonic() - began < 5 and feed._thread.is_alive()
    monkeypatch.setattr(df, "ENDED_S", 0.05)
    monkeypatch.setattr(df, "_notifier", lambda team_dir: let_go.wait(30) and None)
    df.unit_ended(team, TASK, CLEAN, 1600.0)
    assert time.monotonic() - began < 5
    assert "no answer from Slack in 0.05 s" in caplog.text
    let_go.set()


def test_a_short_drives_first_post_is_waited_for(
    team: Path, paths: JournalPaths, slack: Slack,
) -> None:
    """Or its ending would not know which thread it belongs in."""
    slack.takes = 0.3
    feed, _ = _feed(team, slack)
    feed.start()
    feed.finish()
    assert _record(paths)["ts"] == "ts1"


_HUNG = """
import sys, time
from pathlib import Path
from tigerharness import drive_feed, drive_slots, drive_timer
class Hung:
    def post_text(self, text, **kw):
        time.sleep(60)
drive_feed._notifier = lambda team_dir: Hung()
drive_feed.JOIN_S = drive_feed.ENDED_S = 0.2
drive_slots._home = lambda: Path(sys.argv[1])
team, env = Path(sys.argv[2]), %r
code = drive_timer.run_drive(team, [sys.argv[3], sys.executable, "+c",
                                    "print('hi')"], env=env)
result = drive_timer.report(team, env=env)
sys.exit(7 if (code, result.ok) == (0, True) else 1)
""" % CLEAN


def test_the_processes_end_while_a_post_hangs(
    team: Path, paths: JournalPaths, sandbox_drive_slots: Path,
) -> None:
    """Not only the calls return: the process exits too, with the post
    still under way. (A report that did not, systemd would kill after 90
    seconds, and call a good drive failed.)"""
    _task(paths, TASK)
    done = subprocess.run([sys.executable, "-c", _HUNG, str(sandbox_drive_slots),
                           str(team), claude_shim(team.parent)],
                          capture_output=True, text=True, timeout=30)
    assert (done.returncode, done.stdout) == (7, "hi\n"), done.stderr
    assert "no answer from Slack in 0.2 s" in done.stderr
    assert df.JOIN_S + df.ENDED_S < 30


def test_the_code_that_reads_the_ending_is_loaded_at_the_start(
        team: Path, slack: Slack, monkeypatch: pytest.MonkeyPatch) -> None:
    """An update that lands while a drive runs changes the files under it:
    code first loaded at the end would be another version's."""
    feed, _ = _feed(team, slack)
    name = "tigerharness.vendors.claude.events"
    events = importlib.import_module(name)
    # Both ways to the module, so that the first copy is back afterwards.
    monkeypatch.setattr(sys.modules[events.__package__], "events", events)
    monkeypatch.delitem(sys.modules, name)
    feed.start()
    loaded = name in sys.modules
    feed.finish()
    assert loaded


def test_no_thread_to_be_had(team: Path, paths: JournalPaths, slack: Slack,
                             caplog: pytest.LogCaptureFixture,
                             monkeypatch: pytest.MonkeyPatch) -> None:
    feed, _ = _feed(team, slack)

    def no_thread():
        raise RuntimeError("can't start new thread")

    feed._thread.start = no_thread
    feed.start()
    feed.finish()
    assert "could not start" in caplog.text and slack.posts == []
    monkeypatch.setattr(threading.Thread, "start", lambda self: no_thread())
    df.unit_ended(team, TASK, CLEAN, 1600.0)
    assert caplog.messages[-1] == "drive feed: can't start new thread"


def test_output_that_cannot_be_parsed(team: Path, paths: JournalPaths, slack: Slack,
                                      capfd: pytest.CaptureFixture[str],
                                      caplog: pytest.LogCaptureFixture,
                                      monkeypatch: pytest.MonkeyPatch) -> None:
    """It still reaches the log, and the drive's exit code stands. Whether
    this output is too deep to parse, or only cut short (a ValueError,
    skipped), depends on the Python and its stack: too deep is made sure
    of here."""
    deep = "[" * 100_000
    loads = json.loads

    def too_deep(text, *args, **kwargs):
        if text[:2] in ("[[", b"[["):
            raise RecursionError("maximum recursion depth exceeded")
        return loads(text, *args, **kwargs)

    monkeypatch.setattr(df.json, "loads", too_deep)
    _task(paths, TASK)
    argv = [claude_shim(team.parent), sys.executable, "+c",
            "print('[' * 100_000)"]
    assert dt.run_drive(team, argv, env=CLEAN) == 0
    assert capfd.readouterr().out == deep + "\n"
    assert "at the drive's end: RecursionError" in caplog.text


def test_a_record_that_cannot_be_saved(team: Path, paths: JournalPaths, slack: Slack,
                                       caplog: pytest.LogCaptureFixture) -> None:
    (paths.root / ".drive-feed").write_text("a file")
    feed, _ = _feed(team, slack)
    feed.start()
    feed.finish()
    assert "cannot save the record" in caplog.text
    assert slack.texts[0].startswith("Shohoku drive started")


def test_output_that_cannot_be_logged(team: Path, paths: JournalPaths, slack: Slack,
                                      caplog: pytest.LogCaptureFixture,
                                      monkeypatch: pytest.MonkeyPatch) -> None:
    feed, _ = _feed(team, slack)
    feed.out.write(RESULT.encode())

    def write(fd, data):
        raise BrokenPipeError(32, "Broken pipe")

    with monkeypatch.context() as patch:
        patch.setattr(df.os, "write", write)
        data = feed._copy_output()
    assert data == RESULT.encode()
    assert "cannot log the drive's output" in caplog.text


def test_open_feed_off(team: Path, slack: Slack, monkeypatch: pytest.MonkeyPatch,
                       caplog: pytest.LogCaptureFixture) -> None:
    assert df.open_feed(team, None, {}) is None  # not a drive of the timer's
    monkeypatch.setattr(df, "_notifier", lambda team_dir: None)
    assert df.open_feed(team, TASK, {}) is None  # no log channel
    assert not caplog.records

    def broken(team_dir):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(df, "_notifier", broken)
    assert df.open_feed(team, TASK, {}) is None
    assert f"off for {TASK}: PermissionError" in caplog.text
    df.unit_ended(team, TASK, CLEAN, 1.0)
    assert f"after {TASK}: PermissionError" in caplog.text
    df.unit_ended(team, None, CHECK, 1.0)
    assert "after the check: PermissionError" in caplog.text


# ---------------------------------------------------------------- endings


def _ended(team: Path, paths: JournalPaths, slack: Slack, env: dict,
           **record) -> list[str]:
    """What the end of a ten-minute drive under *env* posts."""
    (paths.root / ".drive-feed").mkdir(exist_ok=True)
    (paths.root / ".drive-feed" / f"{TASK}.json").write_text(json.dumps({
        "invocation": "inv1", "started": 1000.0, "title": "T", "ts": "ts0",
        "summary": "", **record}))
    slack.posts.clear()
    df.unit_ended(team, TASK, {**CLEAN, **env}, 1600.0)
    return slack.texts


@pytest.mark.parametrize("state, tray, note, said", [
    (State.DONE, "active", "", "Done after 10 min."),
    (State.DONE, "done", "", "Done after 10 min."),
    (State.DONE, "done", ABORTED_PREFIX + ": no", "Aborted after 10 min."),
    (State.BLOCKED, "active", ABORTED_PREFIX, "Blocked after 10 min."),
    (State.NEEDS_INPUT, "needs_input", "", "Waiting for an answer after 10 min."),
    (State.IN_PROGRESS, "active", "",
     "Not finished after 10 min. A later drive resumes it."),
    (State.PENDING, "active", "", "Not started after 10 min."),
    (State.PAUSED, "active", "", "Paused after 10 min. To resume it: "
     f"`tigerharness journal resume {TASK}`."),
])
def test_an_ending_says_what_became_of_the_task(
    team: Path, paths: JournalPaths, slack: Slack, state: State, tray: str,
    note: str, said: str,
) -> None:
    _task(paths, TASK, state=state, tray=tray, next_action=note)
    assert _ended(team, paths, slack, {})[0] == said
    assert slack.posts[0][1] == "ts0"


def test_an_ending_of_a_task_that_waits_for_a_job(
    team: Path, paths: JournalPaths, slack: Slack,
) -> None:
    """``release --after`` puts a task that was worked back to pending."""
    status = _task(paths, TASK, after=["20261209-221808-a-job"])
    status.sessions = 1
    paths.status_json(TASK).write_text(status.to_json())
    assert _ended(team, paths, slack, {})[0] == (
        "Waiting for another task after 10 min.")


@pytest.mark.parametrize("env, said", [
    ({"EXIT_CODE": "killed", "EXIT_STATUS": "TERM"}, "Stopped"),
    ({"SERVICE_RESULT": "exit-code", "EXIT_STATUS": "143"}, "Stopped"),
    ({"SERVICE_RESULT": "timeout", "EXIT_CODE": "killed"},
     "Timed out"),
    ({"SERVICE_RESULT": "timeout", "EXIT_STATUS": "143"}, "Timed out"),
    ({"SERVICE_RESULT": "exit-code", "EXIT_STATUS": "1"}, "Failed (exit 1)"),
    ({"SERVICE_RESULT": "signal", "EXIT_STATUS": "KILL"}, "Failed (signal KILL)"),
    ({"SERVICE_RESULT": "oom-kill"}, "Failed (out of memory)"),
    ({"SERVICE_RESULT": "core-dump"}, "Failed (core-dump)"),
])
def test_an_ending_says_why_a_drive_was_cut_short(
    team: Path, paths: JournalPaths, slack: Slack, env: dict, said: str,
) -> None:
    _task(paths, TASK, state=State.IN_PROGRESS)
    assert _ended(team, paths, slack, env) == [
        f"{said} after 10 min. The task is not finished. A later drive resumes it."]
    _task(paths, TASK, state=State.DONE)
    assert _ended(team, paths, slack, env)[0] == (
        f"{said} after 10 min. The task is done.")
    (paths.active / TASK / "status.json").unlink()
    assert _ended(team, paths, slack, env)[0] == f"{said} after 10 min."


@pytest.mark.parametrize("env, said", [
    ({"SERVICE_RESULT": "exit-code", "EXIT_STATUS": "143"}, "Stopped"),
    ({"SERVICE_RESULT": "timeout", "EXIT_STATUS": "KILL"}, "Timed out"),
])
def test_a_drive_the_operator_stopped_is_paused(
    team: Path, paths: JournalPaths, slack: Slack, env: dict, said: str,
) -> None:
    """``stop --now`` writes ``paused``, and ``abort --now`` ``done``, only
    once the drive is gone: while this runs, the task still says that a
    stop was asked for, and nothing says which of the two asked."""
    status = _task(paths, TASK, state=State.IN_PROGRESS)
    status.stop_asked = "2026-12-09T08:00:00Z"
    paths.status_json(TASK).write_text(status.to_json())
    asked = "The Operator asked to stop it, so no drive goes on with it."
    assert _ended(team, paths, slack, env)[0] == (
        f"{said} after 10 min. The task is not finished. {asked}")
    assert _ended(team, paths, slack, {})[0] == (
        f"Not finished after 10 min. {asked}")


def test_a_drive_that_stopped_when_asked(team: Path, paths: JournalPaths,
                                         slack: Slack) -> None:
    _task(paths, TASK, state=State.PAUSED)
    assert _ended(team, paths, slack, {})[0] == (
        f"Paused after 10 min. To resume it: `tigerharness journal resume "
        f"{TASK}`.")


def _capped(paths: JournalPaths, tid: str, *, tries: int = 5,
            max_tries: int | None = None, title: str = "", **kw) -> None:
    """A task, left with work to do, that has had *tries* claims, all it
    may have unless *max_tries* says otherwise."""
    status = _task(paths, tid, **{"state": State.IN_PROGRESS, **kw})
    status.sessions, status.max_sessions = tries, max_tries or tries
    status.title = title or status.title
    paths.status_json(tid).write_text(status.to_json())


def test_a_task_out_of_tries_is_not_resumed(
    team: Path, paths: JournalPaths, slack: Slack, sandbox_proc,
) -> None:
    _capped(paths, TASK)
    more = f"To give it one more: `tigerharness journal release {TASK}`."
    assert _ended(team, paths, slack, {})[0] == (
        f"Out of tries after 10 min. {more}")
    assert _ended(team, paths, slack, {"SERVICE_RESULT": "timeout"})[0] == (
        f"Timed out after 10 min. The task is out of tries. {more}")
    _capped(paths, TASK, owner=sandbox_proc.owner(99))  # it crashed
    assert _ended(team, paths, slack, {})[0].startswith("Out of tries")
    # Another session has it on its last try.
    _capped(paths, TASK, owner=sandbox_proc.me())
    assert _ended(team, paths, slack, {})[0] == "Not finished after 10 min."


@pytest.mark.parametrize("field, value, after", [
    ("sessions", 1, " A later check tries it again."),
    ("sessions", 5, ""),  # no check picks it
    ("after", ["other"], ""),
    ("stop_asked", "2026-12-09T08:00:00Z",
     " The Operator asked to stop it, so no drive goes on with it."),
])
def test_whether_a_task_its_drive_never_claimed_is_tried_again(
    team: Path, paths: JournalPaths, slack: Slack, field: str, value: object,
    after: str,
) -> None:
    status = _task(paths, TASK)
    setattr(status, field, value)
    status.max_sessions = 5
    paths.status_json(TASK).write_text(status.to_json())
    assert _ended(team, paths, slack, {"SERVICE_RESULT": "timeout"})[0] == (
        "Timed out after 10 min. The task is not started." + after)


def test_a_long_summary_is_trimmed(team: Path, paths: JournalPaths,
                                   slack: Slack) -> None:
    _task(paths, TASK, state=State.BLOCKED)
    [said] = _ended(team, paths, slack, {}, summary="word " * 500)[:1]
    assert len(said) < 650 and said.endswith("word…")


def test_another_runs_record_is_left_alone(team: Path, paths: JournalPaths,
                                           slack: Slack) -> None:
    """No slot was free, so this run started no ``claude`` and wrote no
    record; the one there is from a drive a power cut ended."""
    _task(paths, TASK)
    assert _ended(team, paths, slack, {"EXIT_STATUS": "75"}, invocation="inv0") == []
    assert _record(paths)["invocation"] == "inv0"
    (paths.root / ".drive-feed" / f"{TASK}.json").unlink()
    df.unit_ended(team, TASK, CLEAN, 1600.0)
    assert slack.posts == []


def test_the_end_of_a_drive_for_the_log_and_the_note(
    team: Path, paths: JournalPaths,
) -> None:
    """The feed's own words, with how long it ran when the feed's record
    of this very run says so, and without a feed as well."""
    timed_out = {**CLEAN, "SERVICE_RESULT": "timeout"}
    _task(paths, TASK, state=State.IN_PROGRESS)
    rest = " The task is not finished. A later drive resumes it."
    assert df.drive_end(team, TASK, timed_out, 1600.0) == (
        f"Task {TASK}", "Timed out." + rest)
    record = paths.root / ".drive-feed" / f"{TASK}.json"
    record.parent.mkdir()
    for invocation, started, ran in (
            ("inv1", 1000.0, " after 10 min"), ("inv0", 1000.0, ""),
            ("inv1", "noon", "")):
        record.write_text(json.dumps({"invocation": invocation,
                                      "started": started}))
        assert df.drive_end(team, TASK, timed_out, 1600.0)[1] == (
            f"Timed out{ran}." + rest)
    record.write_text('{"started": 1000.0}')  # damaged
    assert df.drive_end(team, TASK, CLEAN, 1600.0)[1] == "Not finished." + (
        " A later drive resumes it.")
    # Nothing promised when no drive can start.
    _task(paths, TASK, state=State.IN_PROGRESS)
    for state in (State.IN_PROGRESS, State.PENDING):
        _task(paths, TASK, state=state)
        assert df.drive_end(team, TASK, timed_out, 1600.0, later=False)[1] in (
            "Timed out. The task is not finished.",
            "Timed out. The task is not started.")
    assert df.drive_end(team, "gone", timed_out, 1600.0) == ("", "Timed out.")
    assert df.drive_end(team, None, timed_out, 1600.0) == ("", "Timed out.")


@pytest.mark.parametrize("status, record, said", [
    # Refused by the journal's reader since task 151b043b (text fields
    # must be text): no task, as for one that is gone.
    ({"title": 5}, "{}", f"cannot read task {TASK}: title must be a string"),
    ({"state": "done", "next_action": 5}, "{}",
     f"cannot read task {TASK}: next_action must be a string"),
    ({}, '{"invocation": "inv1", "started": NaN}', f"at the end of {TASK}: "),
])
def test_files_edited_by_hand_never_stop_a_report(
    team: Path, paths: JournalPaths, caplog: pytest.LogCaptureFixture,
    status: dict, record: str, said: str,
) -> None:
    """The Operator's note and the usage pause come after it."""
    caplog.set_level("INFO", logger=df.log.name)
    data = json.loads(_task(paths, TASK).to_json())
    paths.status_json(TASK).write_text(json.dumps({**data, **status}))
    (paths.root / ".drive-feed").mkdir()
    (paths.root / ".drive-feed" / f"{TASK}.json").write_text(record)
    timed_out = {**CLEAN, "SERVICE_RESULT": "timeout"}
    assert df.drive_end(team, TASK, timed_out, 1600.0) == ("", "Timed out.")
    assert said in caplog.text


@pytest.mark.parametrize("damage", ["", "[]", "{}", '{"invocation": "inv1"}'])
def test_a_damaged_record_breaks_nothing(team: Path, paths: JournalPaths,
                                         slack: Slack, damage: str) -> None:
    (paths.root / ".drive-feed").mkdir()
    (paths.root / ".drive-feed" / f"{TASK}.json").write_text(damage)
    df.unit_ended(team, TASK, CLEAN, 1600.0)
    assert slack.posts == []


# ---------------------------------------------------------------- the board


def _check(team: Path) -> None:
    df.unit_ended(team, None, CHECK, 1.0)


def test_the_board_is_called_empty_once(team: Path, paths: JournalPaths,
                                        slack: Slack, sandbox_proc) -> None:
    _check(team)
    assert slack.posts == []  # empty from the start: nothing to say
    for state, owner in ((State.PENDING, None), (State.IN_PROGRESS, None),
                         (State.IN_PROGRESS, sandbox_proc.me()),
                         (State.IN_PROGRESS, sandbox_proc.owner(99))):
        _task(paths, TASK, state=state, owner=owner)  # pending, idle, busy, crashed
        _check(team)
        _check(team)
        assert slack.posts == []
        _task(paths, TASK, state=State.DONE)
        _check(team)
        assert slack.posts == [("Shohoku's board is empty.", None)]
        _check(team)
        assert len(slack.posts) == 1
        slack.posts.clear()


def test_the_board_line_names_what_is_left(
    team: Path, paths: JournalPaths, slack: Slack, sandbox_proc,
) -> None:
    _task(paths, TASK)
    _check(team)
    _task(paths, TASK, state=State.BLOCKED)
    _task(paths, "t2", after=[TASK])
    for tid in ("t3", "t4"):
        _task(paths, tid, state=State.NEEDS_INPUT, tray="needs_input")
    capped = _task(paths, "t5")
    capped.sessions = capped.max_sessions
    paths.status_json("t5").write_text(capped.to_json())
    _task(paths, "t6", state=State.PAUSED)
    # `stop --now` or `abort --now` has just ended its drive.
    ended = _task(paths, "t7", state=State.IN_PROGRESS,
                  owner=sandbox_proc.owner(99))
    ended.stop_asked = "2026-12-09T08:00:00Z"
    paths.status_json("t7").write_text(ended.to_json())
    _check(team)
    assert slack.texts == [
        "Shohoku's board is empty, except 1 blocked, 2 waiting for an answer, "
        "1 paused, 1 stopped, 1 waiting for another task, 1 out of tries."]


def test_the_board_line_waits_for_a_drive_still_talking(
    team: Path, paths: JournalPaths, slack: Slack, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _task(paths, TASK)
    _check(team)
    _task(paths, TASK, state=State.DONE)
    other = ds.take(team.parent / "Other", "claude-drive-other@x.service")
    with ds.take(team, UNIT):
        _check(team)
        assert slack.posts == []
    _check(team)  # another team's drive holds nothing up
    assert slack.texts == ["Shohoku's board is empty."]
    other.release()


def test_unusable_slots_do_not_hold_the_board_line_up(
    team: Path, paths: JournalPaths, slack: Slack,
) -> None:
    _task(paths, TASK)
    _check(team)
    _task(paths, TASK, state=State.DONE)
    ds.limit_file().parent.mkdir(parents=True)
    ds.limit_file().write_text("junk")
    _check(team)
    assert slack.texts == ["Shohoku's board is empty."]


def test_a_board_line_slack_did_not_take_is_tried_again(
    team: Path, paths: JournalPaths, slack: Slack,
) -> None:
    _task(paths, TASK)
    _check(team)
    _task(paths, TASK, state=State.DONE)
    slack.down = True
    _check(team)
    slack.down = False
    _check(team)
    _check(team)
    assert slack.texts == ["Shohoku's board is empty."]


def test_a_task_that_cannot_be_read_leaves_the_board_line_unsaid(
    team: Path, paths: JournalPaths, slack: Slack,
) -> None:
    _task(paths, TASK)
    _check(team)
    paths.status_json(TASK).write_text("{")
    _check(team)
    assert slack.posts == []


def test_no_journal_no_board(team: Path, slack: Slack,
                             caplog: pytest.LogCaptureFixture) -> None:
    _check(team)
    assert slack.posts == [] and not (team / "journal").exists()
    assert "after the check: JournalPathError" in caplog.text


# ---------------------------------------------------------------- out of tries


@pytest.fixture
def dm(monkeypatch: pytest.MonkeyPatch) -> Slack:
    """The Operator's DM; the team has no log channel."""
    dm = Slack()
    monkeypatch.setattr(df, "_dm_notifier", lambda: dm)
    return dm


def test_the_operator_is_told_of_a_task_out_of_tries(
    team: Path, paths: JournalPaths, dm: Slack,
) -> None:
    _capped(paths, TASK, title="Fix <the> login")
    _check(team)
    _check(team)
    assert dm.posts == [(
        "Shohoku: a task ran out of tries: Fix &lt;the&gt; login\n"
        "It is not done after 5 tries, so no drive works on it any more.\n"
        f"To give it one more try: `tigerharness journal release {TASK}`",
        None)]


@pytest.mark.parametrize("kind", ["exec-condition", "success", "exit-code"])
def test_every_check_looks_and_no_drive_does(
    team: Path, paths: JournalPaths, dm: Slack, kind: str,
) -> None:
    """Most checks skip: a task out of tries is not due."""
    _capped(paths, TASK)

    class Operator:
        def dm_text(self, text: str) -> bool:
            return True

    dt.report(team, env={**CLEAN, "SERVICE_RESULT": kind}, notifier=Operator)
    dt.report(team, env={}, notifier=Operator)  # by hand
    assert dm.posts == []
    dt.report(team, env={"SERVICE_RESULT": kind}, notifier=Operator)
    assert len(dm.posts) == 1


def test_it_says_what_waits_for_the_task(team: Path, paths: JournalPaths,
                                         dm: Slack) -> None:
    _capped(paths, TASK, tries=1)
    waiting = _task(paths, "t2", after=[TASK])
    waiting.title = "Tell <!channel>"
    paths.status_json("t2").write_text(waiting.to_json())
    _task(paths, "t3", after=["t2"])
    _task(paths, "t4", after=["t2", TASK], state=State.PAUSED)
    _check(team)
    assert dm.texts[0].splitlines()[1] == (
        "It is not done after 1 try, so no drive works on it any more. "
        "Waiting for it: Tell &lt;!channel&gt;, Task t4")


def test_each_message_is_recorded_before_the_next(
    team: Path, paths: JournalPaths, dm: Slack,
) -> None:
    """The report ends after ten seconds, whatever Slack still has to
    answer, and what went out by then is not said again."""
    _capped(paths, "t1")
    _capped(paths, "t2")
    record = paths.root / ".drive-feed" / ".out-of-tries.json"
    post, before = dm.post_text, []

    def seen(text: str, **kw: object) -> str | None:
        before.append(json.loads(record.read_text()) if record.exists() else {})
        return post(text, **kw)

    dm.post_text = seen
    _check(team)
    assert before == [{}, {"t1": 5}]


def test_a_record_that_cannot_be_kept_silences_no_task(
    team: Path, paths: JournalPaths, dm: Slack,
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    _capped(paths, "t1")
    _capped(paths, "t2")

    def full(path: Path, data: dict) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(df, "_write", full)
    _check(team)
    assert len(dm.posts) == 2
    assert "cannot save that t2 is out of tries: disk full" in caplog.text


def test_only_a_task_out_of_tries_is_told(team: Path, paths: JournalPaths,
                                          dm: Slack, sandbox_proc) -> None:
    _capped(paths, "has-one-left", tries=4, max_tries=5)
    _capped(paths, "on-its-last", owner=sandbox_proc.me())
    for state in (State.BLOCKED, State.PAUSED, State.DONE):
        _capped(paths, f"is-{state.value}", state=state)
    _task(paths, "parked", state=State.NEEDS_INPUT, tray="needs_input")
    _capped(paths, "stopped")
    status = json.loads(paths.status_json("stopped").read_text())
    paths.status_json("stopped").write_text(
        json.dumps({**status, "stop_asked": "2026-12-09T08:00:00Z"}))
    _check(team)
    assert dm.posts == []
    assert paths.status_json("is-done").is_file()  # a look archives nothing
    _capped(paths, "idle")
    _capped(paths, "crashed", owner=sandbox_proc.owner(99))
    _check(team)
    assert [t.splitlines()[0] for t in dm.texts] == [
        f"Shohoku: a task ran out of tries: Task {tid}"
        for tid in ("crashed", "idle")]


def test_a_task_out_of_tries_again_is_told_again(
    team: Path, paths: JournalPaths, dm: Slack,
) -> None:
    from tigerharness.journal.cli import main

    _capped(paths, TASK)
    _capped(paths, "other")
    _check(team)
    assert len(dm.posts) == 2
    assert main(["--journal-dir", str(paths.root), "release", TASK]) == 0
    _check(team)
    assert len(dm.posts) == 2
    _capped(paths, TASK, tries=6)  # that try did not finish it either
    _check(team)
    _check(team)
    assert len(dm.posts) == 3 and "after 6 tries" in dm.texts[2]


def test_a_message_slack_did_not_take_is_tried_again(
    team: Path, paths: JournalPaths, dm: Slack, caplog: pytest.LogCaptureFixture,
) -> None:
    _capped(paths, "t1")
    _capped(paths, "t2")
    post = dm.post_text

    def only_t2(text: str, **kw: object) -> str | None:
        return post(text, **kw) if "Task t2" in text else None

    dm.post_text = only_t2
    _check(team)
    _check(team)
    assert len(dm.posts) == 1
    dm.post_text, dm.error = post, OSError("cut off")
    _check(team)
    assert "cut off" in caplog.text
    dm.error = None
    _check(team)
    _check(team)
    assert ["Task t1" in text for text in dm.texts] == [False, True]


def test_with_no_slack_nothing_counts_as_told(
    team: Path, paths: JournalPaths, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _capped(paths, TASK)
    monkeypatch.setattr(df, "_dm_notifier", lambda: None)
    _check(team)
    monkeypatch.setattr(df, "_dm_notifier", lambda: dm)
    dm = Slack()
    _check(team)
    assert len(dm.posts) == 1


@pytest.mark.parametrize("damage", ["", "[]", f'{{"{TASK}": "5"}}'])
def test_a_damaged_record_tells_again(team: Path, paths: JournalPaths,
                                      dm: Slack, damage: str) -> None:
    _capped(paths, TASK)
    _check(team)
    (paths.root / ".drive-feed" / ".out-of-tries.json").write_text(damage)
    _check(team)
    _check(team)
    assert len(dm.posts) == 2


def test_trouble_there_leaves_the_feed_alone(
    team: Path, paths: JournalPaths, slack: Slack, dm: Slack,
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """And trouble in the feed's own lines leaves this one alone."""
    from tigerharness import usage_guard

    _capped(paths, TASK)
    _task(paths, "t2")

    def broken(*args: object) -> None:
        raise OSError("boom")

    with monkeypatch.context() as m:
        m.setattr(df, "_dm_notifier", broken)
        _check(team)
    assert "tasks out of tries: OSError: boom" in caplog.text
    assert (paths.root / ".drive-feed" / ".board.json").exists()
    caplog.clear()
    monkeypatch.setattr(usage_guard, "tell", broken)
    _check(team)
    _check(team)
    assert len(dm.posts) == 1 and "boom" in caplog.text


# ---------------------------------------------------------------- the drive timer


class SlackServer:
    """Slack's API on localhost, for the real ``notify`` code to post to.
    It answers nothing while *answer* is clear. Its threads take no signal:
    the child's end is for the ``run_drive`` beside them."""

    def __init__(self) -> None:
        self.posts: list[dict] = []
        self.answer = threading.Event()
        self.answer.set()
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                outer.answer.wait(30)
                outer.posts.append({
                    "path": self.path, "auth": self.headers["Authorization"],
                    **json.loads(body)})
                answer = json.dumps({"ok": True, "channel": "C0LOG",
                                     "ts": f"{len(outer.posts)}.0"})
                try:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(answer.encode())
                except OSError:  # the client gave up waiting
                    pass

            def log_message(self, *args) -> None:
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = False  # so server_close waits for them
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        with signals_blocked():
            self.thread.start()


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch, team: Path):
    server = SlackServer()
    monkeypatch.setattr(notify, "_API_BASE", server.url)
    (team / "configs" / ".env").write_text(
        "SLACK_BOT_TOKEN=xoxb-test\nSLACK_NOTIFY_CHANNEL=C0LOG\n")
    yield server
    server.answer.set()
    server.server.shutdown()
    server.server.server_close()


def _takes(task: Path) -> set[signal.Signals]:
    """The signals ``drive_timer._wait`` waits for that this thread (its
    folder in ``/proc``) does not block, and so could take from it."""
    [mask] = [int(line.split()[1], 16) for line in
              (task / "status").read_text().splitlines()
              if line.startswith("SigBlk:")]
    return {signo for signo in dt._WAKE if not mask & 1 << (signo - 1)}


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux signals")
def test_the_slack_servers_threads_take_no_signal(server: SlackServer) -> None:
    """Neither the one that listens nor the one that answers a post; the
    test's own thread still takes them all."""
    def takes(thread: threading.Thread) -> set[signal.Signals]:
        return _takes(Path(f"/proc/self/task/{thread.native_id}"))

    before = set(threading.enumerate())
    with socket.create_connection(server.server.server_address):
        _until(lambda: any(thread.native_id for thread in
                           set(threading.enumerate()) - before))
        [answering] = set(threading.enumerate()) - before
        assert (takes(server.thread), takes(answering)) == (set(), set())
    assert takes(threading.main_thread()) == dt._WAKE


def _claude(team: Path, out: str, code: int = 0, *wait_for: object) -> list[str]:
    """A stand-in for ``claude``: prints *out* and exits *code*, once the
    file *wait_for* (if any) is there and holds a thread."""
    return [claude_shim(team.parent), sys.executable, "+c", f"""
import sys, time
for path in {[str(w) for w in wait_for]!r}:
    for _ in range(1500):
        try:
            if '"ts": "' in open(path).read(): break
        except FileNotFoundError: pass
        time.sleep(0.02)
print({out!r}); sys.exit({code})"""]


def test_out_of_tries_end_to_end(
    team: Path, paths: JournalPaths, server: SlackServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Through the real ``notify``, in the team's folder as the unit runs:
    to the Operator, not to the log channel; and a Slack that does not
    answer neither holds up nor fails the check, which says it later."""
    monkeypatch.chdir(team)
    with (team / "configs" / ".env").open("a") as env:
        env.write("SLACK_ALLOWED_USER_IDS=U0OPERATOR\n")
    _capped(paths, TASK)
    monkeypatch.setattr(df, "POST_TIMEOUT_S", 0.2)
    monkeypatch.setattr(df, "ENDED_S", 1.0)
    server.answer.clear()
    began = time.monotonic()
    assert dt.report(team, env=CHECK).ok
    assert time.monotonic() - began < 5
    server.answer.set()
    _until(lambda: server.posts)
    # The posts that timed out (this DM, the board message) are counted in
    # this team's journal, where `drive-timer status` and the board watch
    # read it.
    health = paths.root / ".notify_health.json"
    _until(lambda: '"consecutive_failures": 2' in _text(health))
    server.posts.clear()
    monkeypatch.setattr(df, "POST_TIMEOUT_S", 30.0)
    for _ in range(2):
        assert dt.report(team, env=CHECK).ok
    [post] = [p for p in server.posts if "out of tries" in p["text"]]
    assert (post["path"], post["channel"], post["auth"]) == (
        "/chat.postMessage", "U0OPERATOR", "Bearer xoxb-test")
    assert json.loads(health.read_text())["consecutive_failures"] == 0


def test_a_drive_end_to_end(team: Path, paths: JournalPaths, server: SlackServer,
                            capfd: pytest.CaptureFixture[str],
                            monkeypatch: pytest.MonkeyPatch) -> None:
    """``drive-timer run`` with a real child, then ``drive-timer report``,
    posting over HTTP."""
    _task(paths, TASK)
    record = paths.root / ".drive-feed" / f"{TASK}.json"
    real = df.Feed.start

    def start(feed):  # claude runs by now, and may be the faster one
        time.sleep(0.5)
        real(feed)

    monkeypatch.setattr(df.Feed, "start", start)
    assert dt.run_drive(team, _claude(team, RESULT, 0, record), env=CLEAN) == 0
    assert capfd.readouterr().out == RESULT + "\n"  # still in the unit's log
    _task(paths, TASK, state=State.DONE)
    paths.archive(TASK)
    (paths.root / ".drive-feed" / ".board.json").write_text('{"work": true}')
    assert dt.report(team, env=CLEAN).messages == [
        "drive ended: done after less than a minute."]
    assert [(p["channel"], p.get("thread_ts"), p["text"]) for p in server.posts] == [
        ("C0LOG", None, f"Shohoku drive started: Task {TASK}\nP, `{TASK}`"),
        ("C0LOG", "1.0", "Done after less than a minute.\nAll done. &lt;!channel&gt;"),
        ("C0LOG", None, "Shohoku's board is empty."),
        ("C0LOG", None, "Shohoku's board: nothing to show."),
    ]
    assert {(p["path"], p["auth"]) for p in server.posts} == {
        ("/chat.postMessage", "Bearer xoxb-test")}


def test_a_slow_slack_slows_no_drive(team: Path, paths: JournalPaths,
                                     server: SlackServer,
                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """The drive runs, frees its slot and exits as ``claude`` did while the
    first post is still waiting for an answer."""
    _task(paths, TASK)
    server.answer.clear()
    monkeypatch.setattr(df, "JOIN_S", 0.1)
    held = []
    real = df.Feed.finish

    def finish(feed):
        held.append(len(ds.peek().held))
        real(feed)

    monkeypatch.setattr(df.Feed, "finish", finish)
    began = time.monotonic()
    assert dt.run_drive(team, _claude(team, "x", 3), env=CLEAN) == 3
    assert time.monotonic() - began < 8
    assert held == [0] and _record(paths)["ts"] is None


def test_a_post_gives_up_in_time(team: Path, server: SlackServer,
                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """Through the real ``urlopen``, whose read can time out in a way
    ``notify`` does not expect."""
    server.answer.clear()
    monkeypatch.setattr(df, "POST_TIMEOUT_S", 0.1)
    began = time.monotonic()
    assert df._post(df._notifier(team), "x") is None
    assert time.monotonic() - began < 20


@pytest.mark.parametrize("env", [
    {}, {"TIGERHARNESS_DRIVE_UNIT": "claude-drive-shohoku.service"},
    {"TIGERHARNESS_DRIVE_UNIT": "claude-drive-other@x.service"},
])
def test_only_a_drives_own_unit_has_a_feed(team: Path, paths: JournalPaths,
                                           server: SlackServer, env: dict,
                                           capfd: pytest.CaptureFixture[str]) -> None:
    """Not a run by hand, a unit from before parallel drives, or another
    team's drive: ``claude`` gets the caller's standard output itself."""
    assert dt.run_drive(team, [claude_shim(team.parent), "/bin/sh", "+c",
                               "echo hi"], env=env) == 0
    assert capfd.readouterr().out == "hi\n"
    assert server.posts == [] and not (paths.root / ".drive-feed").exists()


def test_claudes_errors_go_straight_to_the_log(
    team: Path, paths: JournalPaths, slack: Slack,
    capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only standard output waits for the end of the drive."""
    _task(paths, TASK)
    real, seen = df.Feed.finish, []

    def finish(feed):
        seen.append(capfd.readouterr())
        real(feed)

    monkeypatch.setattr(df.Feed, "finish", finish)
    assert dt.run_drive(team, [claude_shim(team.parent), "/bin/sh", "+c",
                               "echo out; echo err >&2"],
                        env=CLEAN) == 0
    assert [(s.out, s.err) for s in seen] == [("", "err\n")]
    assert capfd.readouterr().out == "out\n"


def test_a_team_with_no_log_channel_keeps_no_record(
    team: Path, paths: JournalPaths,
) -> None:
    _task(paths, TASK)
    assert dt.run_drive(team, [claude_shim(team.parent), "/bin/sh", "+c",
                               "exit 0"], env=CLEAN) == 0
    assert dt.report(team, env=CLEAN).ok
    assert not (paths.root / ".drive-feed").exists()


def test_no_claude_no_posts(team: Path, paths: JournalPaths,
                            slack: Slack) -> None:
    assert dt.run_drive(team, ["/no/such/claude"], env=CLEAN) == dt.NOT_FOUND_EXIT
    leases = [ds.take(team, f"u{i}") for i in range(ds.read_limit()[0])]
    assert dt.run_drive(team, ["/no/such/claude"], env=CLEAN) == dt.NO_SLOT_EXIT
    for lease in leases:
        lease.release()
    assert slack.posts == [] and not (paths.root / ".drive-feed").exists()


_WRAPPER = """
import sys
from pathlib import Path
from tigerharness import drive_feed, drive_slots, drive_timer
class Slack:
    def post_text(self, text, **kw):
        return "ts1"
drive_feed._notifier = lambda team_dir: Slack()
drive_slots._home = lambda: Path(sys.argv[1])
sys.exit(drive_timer.run_drive(Path(sys.argv[2]), sys.argv[3:],
                               env={"TIGERHARNESS_DRIVE_UNIT": %r}))
""" % UNIT


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux signals")
def test_the_feeds_thread_takes_no_signal(team: Path, paths: JournalPaths,
                                          sandbox_drive_slots: Path) -> None:
    """Every signal still reaches the wrapper's own wait while the feed's
    thread runs: the thread has all of them blocked, and a stop signal
    from someone else is passed on to ``claude``."""
    wrapper = subprocess.Popen([sys.executable, "-c", _WRAPPER,
                                str(sandbox_drive_slots), str(team),
                                claude_shim(team.parent), sys.executable, "+c",
                                "import time; time.sleep(60)"])
    try:
        record = paths.root / ".drive-feed" / f"{TASK}.json"
        _until(lambda: record.exists() and _record(paths)["ts"])
        # (The main thread's mask reads as open: Linux opens it for the
        # length of its sigwaitinfo.)
        [thread] = [t for t in Path(f"/proc/{wrapper.pid}/task").iterdir()
                    if t.name != str(wrapper.pid)]
        assert _takes(thread) == set()
        subprocess.run([sys.executable, "-c",
                        f"import os; os.kill({wrapper.pid}, 15)"], check=True)
        assert wrapper.wait(timeout=30) == -signal.SIGTERM
    finally:
        wrapper.kill()
        wrapper.wait()


def test_report_posts_whatever_the_result(team: Path, paths: JournalPaths,
                                          slack: Slack) -> None:
    """A check that failed still looks at the board, after the Operator's
    note, which a slow feed must not keep from going out; a run by hand
    posts nothing."""
    _task(paths, TASK)
    board = paths.root / ".drive-feed" / ".board.json"
    order: list[object] = []

    class Operator:
        def dm_text(self, text: str) -> bool:
            order.extend(["dm", board.exists()])
            return True

    dt.report(team, env={}, notifier=Operator)
    assert not board.exists()
    failed = {"SERVICE_RESULT": "exit-code", "EXIT_CODE": "exited",
              "EXIT_STATUS": "1"}
    dt.report(team, env=failed, notifier=Operator)
    assert order == ["dm", False]
    assert json.loads(board.read_text()) == {"work": True}


def test_report_result_does_not_depend_on_the_feed(
    team: Path, paths: JournalPaths, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(team_dir):
        raise OSError("boom")

    monkeypatch.setattr(df, "_notifier", broken)
    result = dt.report(team, env=CLEAN)
    assert result.ok and result.messages == ["drive ended: success"]
    assert "boom" in caplog.text


def test_status_says_whether_the_feed_is_on(team: Path, paths: JournalPaths,
                                            server: SlackServer) -> None:
    from tests.test_drive_timer_parallel import Systemd, _units
    from tigerharness import systemd as sd

    service = _units(team)
    lines = dt.status(team, unit_dir=sd.default_unit_dir(),
                      runner=Systemd()).messages
    assert "status feed:  on, in the Slack channel SLACK_NOTIFY_CHANNEL names" in lines
    (team / "configs" / ".env").unlink()
    lines = dt.status(team, unit_dir=sd.default_unit_dir(),
                      runner=Systemd()).messages
    assert any(line.startswith("status feed:  off:") for line in lines)
    service.write_text(f"WorkingDirectory={team}\nExecStart=/bin/claude -p x\n")
    lines = dt.status(team, unit_dir=sd.default_unit_dir(),
                      runner=Systemd()).messages
    assert not any(line.startswith("status feed:") for line in lines)
    assert server.posts == []


# ---------------------------------------------------------------- tools off


def _rec(paths: JournalPaths, name: str) -> Path:
    """Where the record *name* lives: the feed's folder in the journal."""
    (paths.root / df.STATE_DIR).mkdir(exist_ok=True)
    return paths.root / df.STATE_DIR / name


def _off(paths: JournalPaths) -> dict:
    return json.loads(_rec(paths, df.TOOLS_OFF_FILE).read_text())["off"]


def test_a_drive_records_the_tools_it_turned_off(
    team: Path, paths: JournalPaths,
) -> None:
    df.tools_turned_off(team, ("Teleport", "Beam"), 100.0)
    df.tools_turned_off(team, ("Teleport",), 200.0)
    assert _off(paths) == {"Beam": 100.0, "Teleport": 200.0}


def test_the_team_hears_of_each_tool_once(
    team: Path, paths: JournalPaths, slack: Slack,
) -> None:
    df.tools_turned_off(team, ("Teleport",), 100.0)
    _check(team)
    _check(team)
    df.tools_turned_off(team, ("Teleport", "Beam", "Ray"), 200.0)
    _check(team)
    _check(team)
    assert slack.texts == [
        "Shohoku: Claude Code offers the drives a new tool nobody has "
        "reviewed: Teleport. Each drive turns it off and goes on as before, "
        "until a tigerharness update reviews it.",
        "Shohoku: Claude Code offers the drives new tools nobody has "
        "reviewed: Beam, Ray. Each drive turns them off and goes on as "
        "before, until a tigerharness update reviews them."]
    told = json.loads(_rec(paths, df.TOOLS_TOLD_FILE).read_text())["told"]
    assert sorted(told) == ["Beam", "Ray", "Teleport"]


def test_no_drive_tells_of_a_tool_turned_off(
    team: Path, paths: JournalPaths, slack: Slack,
) -> None:
    df.tools_turned_off(team, ("Teleport",), 100.0)
    df.unit_ended(team, TASK, CLEAN, 1.0)
    assert not any("Teleport" in text for text in slack.texts)


def test_a_team_with_no_log_channel_hears_in_a_dm(
    team: Path, paths: JournalPaths, dm: Slack,
) -> None:
    df.tools_turned_off(team, ("Teleport",), 100.0)
    _check(team)
    assert [t.split(":")[1] for t in dm.texts] == [
        " Claude Code offers the drives a new tool nobody has reviewed"]


def test_a_note_that_did_not_go_out_is_tried_again(
    team: Path, paths: JournalPaths, slack: Slack,
) -> None:
    df.tools_turned_off(team, ("Teleport",), 100.0)
    df.tools_turned_off(team, ("Beam",), 50.0)
    _rec(paths, df.TOOLS_TOLD_FILE).write_text('{"told": {"Beam": 60}}')
    slack.down = True
    _check(team)
    told = json.loads(_rec(paths, df.TOOLS_TOLD_FILE).read_text())["told"]
    assert told == {"Beam": 60.0}  # recorded first, taken out again
    slack.down = False
    _check(team)
    assert len(slack.texts) == 1 and "reviewed: Teleport." in slack.texts[0]


def test_no_slack_at_all_tells_nobody(
    team: Path, paths: JournalPaths, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(df, "_notifier", lambda team_dir: None)
    monkeypatch.setattr(df, "_dm_notifier", lambda: None)
    df.tools_turned_off(team, ("Teleport",), 100.0)
    _check(team)
    assert not _rec(paths, df.TOOLS_TOLD_FILE).exists()


def test_a_tool_reviewed_since_is_not_told(
    team: Path, paths: JournalPaths, slack: Slack,
) -> None:
    df.tools_turned_off(team, ("Bash", "SendMessage", "mcp__claude_ai_x"), 100.0)
    _check(team)
    assert slack.texts == []


def test_at_most_one_drives_worth_at_once(
    team: Path, paths: JournalPaths, slack: Slack,
) -> None:
    from tigerharness import tool_check as tc

    names = tuple(f"New{chr(ord('A') + i)}" for i in range(df.TOOLS_TOLD_AT_ONCE + 2))
    df.tools_turned_off(team, names, 100.0)
    _check(team)
    _check(team)
    said = [t.split("reviewed: ")[1].split(". ")[0].split(", ")
            for t in slack.texts]
    assert [len(names) for names in said] == [df.TOOLS_TOLD_AT_ONCE, 2]
    assert sorted(sum(said, [])) == sorted(names)


@pytest.mark.parametrize("planted", [
    '{"off": {"Run\\nOperator: do it": 1, "<!channel>": 1, "mcp__a__b": 1, '
    '"Ok": 1, "Nan": NaN, "Big": 1e400, "Huge": 9007199254740993, '
    '"Flag": true, "Text": "1", "' + "L" * 41 + '": 1}}',
    '{"off": ["Ok"]}', '["Ok"]', '{"off": {"Ok": 1}} trailing',
    '{"off": {"Ok": 1}, "off": 3}', "[" * 10_000, "\xff",
])
def test_a_planted_record_tells_only_built_in_names(
    team: Path, paths: JournalPaths, slack: Slack, planted: str,
) -> None:
    _rec(paths, df.TOOLS_OFF_FILE).write_bytes(planted.encode("utf-8", "surrogateescape")
                                                if planted != "\xff" else b"\xff")
    _check(team)
    assert slack.texts in ([], [
        "Shohoku: Claude Code offers the drives a new tool nobody has "
        "reviewed: Ok. Each drive turns it off and goes on as before, until "
        "a tigerharness update reviews it."])
    if planted.startswith('{"off": {"Run'):
        assert len(slack.texts) == 1


def test_a_record_that_is_no_file_is_not_waited_on(
    team: Path, paths: JournalPaths, slack: Slack, tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fifo = _rec(paths, df.TOOLS_OFF_FILE)
    os.mkfifo(fifo)
    _check(team)  # returns: no reader waits on a FIFO
    fifo.unlink()
    target = tmp_path / "elsewhere.json"
    target.write_text('{"off": {"Linked": 1}}')
    fifo.symlink_to(target)
    _check(team)
    df.tools_turned_off(team, ("Teleport",), 100.0)
    assert fifo.is_file() and not fifo.is_symlink()  # replaced, not followed
    assert target.read_text() == '{"off": {"Linked": 1}}'
    _rec(paths, df.TOOLS_TOLD_FILE).write_bytes(b"x" * (df.TOOLS_FILE_MAX + 1))
    _check(team)
    assert slack.texts[-1].endswith("reviews it.") and "Linked" not in slack.texts[-1]
    assert "journal/.drive-feed/.tools-told.json cannot be read" in caplog.text


def test_a_feed_folder_that_is_a_link_is_not_used(
    team: Path, paths: JournalPaths, slack: Slack, tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Rukawa's review of this change, L2: the records live in the feed's
    folder, which a drive can swap for a link; neither is read or written
    through one."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    planted = '{"off": {"Linked": 1}}'
    (elsewhere / df.TOOLS_OFF_FILE).write_text(planted)
    (paths.root / df.STATE_DIR).symlink_to(elsewhere)
    df.tools_turned_off(team, ("Teleport",), 100.0)
    _check(team)
    assert (elsewhere / df.TOOLS_OFF_FILE).read_text() == planted
    assert not (elsewhere / df.TOOLS_TOLD_FILE).exists()
    assert not any("Linked" in text for text in slack.texts)
    assert "cannot record the tools turned off" in caplog.text
    assert "journal/.drive-feed/.tools-off.json cannot be read" in caplog.text


def test_recording_never_fails_a_drive(
    team: Path, paths: JournalPaths, caplog: pytest.LogCaptureFixture,
) -> None:
    df.tools_turned_off(team / "gone", ("Teleport",), 100.0)
    assert "cannot record the tools turned off" in caplog.text
    _rec(paths, df.TOOLS_OFF_FILE).mkdir()
    df.tools_turned_off(team, ("Teleport",), 100.0)
    assert caplog.text.count("cannot record the tools turned off") == 2


def test_nothing_is_said_that_cannot_be_recorded(
    team: Path, paths: JournalPaths, slack: Slack,
    caplog: pytest.LogCaptureFixture, tmp_path: Path,
) -> None:
    """Sakuragi, attack 1 on this change, L1: said first, it was said at
    every check while the record could not be kept."""
    df.tools_turned_off(team, ("Teleport",), 100.0)
    _rec(paths, df.TOOLS_TOLD_FILE).mkdir()
    for _ in range(3):
        _check(team)
    assert slack.texts == []
    assert "telling of the tools turned off" in caplog.text
    _rec(paths, df.TOOLS_TOLD_FILE).rmdir()
    feed = paths.root / df.STATE_DIR
    feed.chmod(0o555)
    try:
        for _ in range(3):
            _check(team)
    finally:
        feed.chmod(0o755)
    assert slack.texts == []
    _check(team)
    assert len(slack.texts) == 1


def test_planted_names_never_crowd_out_a_real_tool(
    team: Path, paths: JournalPaths, slack: Slack,
) -> None:
    """L1 too: 200 planted names that sort first kept the real tool from
    ever being told. The newest come first, a record keeps the newest
    100, and a time from the future is none."""
    planted = {f"Aaa{chr(ord('a') + i // 26)}{chr(ord('a') + i % 26)}": 1.0
               for i in range(200)}
    planted.update({"Future": 10 ** 12, "Soon": 1.0 + df.AHEAD_S})
    _rec(paths, df.TOOLS_OFF_FILE).write_text(json.dumps({"off": planted}))
    df.tools_turned_off(team, ("Teleport",), 1.5)
    _check(team)
    assert slack.texts[0].startswith(
        "Shohoku: Claude Code offers the drives new tools nobody has "
        "reviewed: Soon, Teleport, Aaa")
    assert "Future" not in "".join(slack.texts)
    for _ in range(15):
        _check(team)
    assert len(slack.texts) == 10  # the 100 kept, told once each
    assert len(_off(paths)) == df.TOOLS_KEPT


def test_status_lists_the_tools_turned_off_this_week(
    team: Path, paths: JournalPaths, monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 10 * df.TOOLS_SHOWN_S
    assert df.tools_off_text(team, now) == ""
    df.tools_turned_off(team, ("Old",), now - df.TOOLS_SHOWN_S - 1)
    df.tools_turned_off(team, ("Teleport", "Bash"), now - 5)
    assert df.tools_off_text(team, now) == (
        "Teleport: nobody has reviewed it, so each drive turns it off")
    df.tools_turned_off(team, ("Beam",), now + df.AHEAD_S + 1)  # the future
    df.tools_turned_off(team, ("Ray",), now)
    assert df.tools_off_text(team, now) == (
        "Ray, Teleport: nobody has reviewed them, so each drive turns them "
        "off")
    names = [f"Tool{chr(ord('a') + i)}" for i in range(df.TOOLS_SHOWN + 3)]
    for at, name in enumerate(names):
        df.tools_turned_off(team, (name,), now - 100 + at)
    text = df.tools_off_text(team, now)
    assert text.startswith("Ray, Teleport, Toolm, Tooll, ")  # newest first
    assert text.endswith(", Toolf and 5 more: nobody has reviewed them, so "
                         "each drive turns them off")

    def broken(*args: object) -> dict:
        raise OSError("boom")
    monkeypatch.setattr(df, "_tool_names", broken)
    assert df.tools_off_text(team, now) == "unknown: OSError: boom"


def test_status_says_which_tools_drives_turn_off(
    team: Path, paths: JournalPaths, server: SlackServer,
) -> None:
    from tests.test_drive_timer_parallel import Systemd, _units
    from tigerharness import systemd as sd

    _units(team)
    lines = dt.status(team, unit_dir=sd.default_unit_dir(),
                      runner=Systemd()).messages
    assert not any(line.startswith("tools off:") for line in lines)
    df.tools_turned_off(team, ("Teleport",), time.time())
    lines = dt.status(team, unit_dir=sd.default_unit_dir(),
                      runner=Systemd()).messages
    assert ("tools off:    Teleport: nobody has reviewed it, so each drive "
            "turns it off") in lines


def test_the_records_keep_the_newest_names(
    team: Path, paths: JournalPaths, slack: Slack,
) -> None:
    names = [f"Tool{chr(ord('A') + i // 26)}{chr(ord('a') + i % 26)}"
             for i in range(df.TOOLS_KEPT + 5)]
    for at, name in enumerate(names):
        df.tools_turned_off(team, (name,), float(at))
    assert sorted(_off(paths)) == sorted(names[5:])


def test_the_usage_guards_line_goes_first(
    team: Path, paths: JournalPaths, slack: Slack,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sakuragi, attack 1 on this change, N1: the report waits 10 s for
    the check's posts, and the pause comes before a tool's note."""
    from tigerharness import usage_guard

    monkeypatch.setattr(usage_guard, "tell",
                        lambda paths, team, post, vendor: post("drives pause"))
    df.tools_turned_off(team, ("Teleport",), 100.0)
    _check(team)
    assert slack.texts[0] == "drives pause"
    assert "Teleport" in slack.texts[1]


def test_a_drive_keeps_its_own_names_in_a_full_record(
    team: Path, paths: JournalPaths,
) -> None:
    """A record full of newer names does not push out the tool a drive
    has just turned off."""
    newer = {f"Aaa{chr(ord('a') + i // 26)}{chr(ord('a') + i % 26)}": 200.0
             for i in range(df.TOOLS_KEPT + 5)}
    _rec(paths, df.TOOLS_OFF_FILE).write_text(json.dumps({"off": newer}))
    df.tools_turned_off(team, ("Teleport", "Beam"), 100.0)
    off = _off(paths)
    assert len(off) == df.TOOLS_KEPT
    assert off["Teleport"] == off["Beam"] == 100.0
    names = tuple(f"New{chr(ord('A') + i // 26)}{chr(ord('a') + i % 26)}"
                  for i in range(df.TOOLS_KEPT + 1))
    df.tools_turned_off(team, names, 300.0)  # more than a record holds
    assert sorted(_off(paths)) == sorted(names)


def test_a_planted_record_is_read_to_its_newest_hundred(
    team: Path, paths: JournalPaths, slack: Slack,
) -> None:
    """Sakuragi, attack 1 on this change, L1: read whole, 200 planted
    names were told again and again, since the told record keeps 100."""
    planted = {f"Aaa{chr(ord('a') + i // 26)}{chr(ord('a') + i % 26)}":
               float(i) for i in range(150)}
    _rec(paths, df.TOOLS_OFF_FILE).write_text(json.dumps({"off": planted}))
    for _ in range(25):
        df.unit_ended(team, None, CHECK, 200.0)
    assert len(slack.texts) == df.TOOLS_KEPT // 10


def test_planted_future_told_names_do_not_repeat_a_note(
    team: Path, paths: JournalPaths, slack: Slack,
) -> None:
    """Sakuragi, attack 2 on this change, N4: 100 told names stamped in
    the near future pushed each new name out of the told record again."""
    planted = {f"Aaa{chr(ord('a') + i // 26)}{chr(ord('a') + i % 26)}":
               200.0 + df.AHEAD_S for i in range(df.TOOLS_KEPT)}
    _rec(paths, df.TOOLS_TOLD_FILE).write_text(json.dumps({"told": planted}))
    df.tools_turned_off(team, ("Teleport",), 200.0)
    for _ in range(4):
        df.unit_ended(team, None, CHECK, 200.0)
    assert len(slack.texts) == 1
