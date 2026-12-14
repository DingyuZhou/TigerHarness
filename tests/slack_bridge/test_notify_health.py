"""Regression tests for the notify transport-health counter.

The loudness mechanism for the TLS incident: the notifier is the one
subsystem whose failure cannot announce itself, so it records consecutive
transport failures to a JSON sidecar and ``tigerharness drive-timer
status`` prints them back -- where the operator already looks when he asks
"why have I heard nothing?".

The writer lives in ``slack_bridge`` and the reader in ``drive_timer``; the
data travels writer -> file -> reader. The test that matters most here is
therefore the one that pins *both halves to the same resolved root* in a
single test -- two tests that each pass against their own idea of where the
file lives would agree with each other and still not deliver a byte.
"""
from __future__ import annotations

import json
import stat

import pytest

from tigerharness import drive_timer
from tigerharness import remote_control as rc
from tigerharness.slack_bridge import notify_health


def _status_text(team) -> str:
    """``drive-timer status`` for *team*, with a minimal pair of units in
    the sandboxed unit dir (``tests/conftest.py``)."""
    service = rc.default_unit_dir() / drive_timer.service_name(team)
    service.write_text(f"[Service]\nWorkingDirectory={team}\n")
    service.with_suffix(".timer").write_text("[Timer]\n")
    res = drive_timer.status(team)
    assert res.ok, res.messages
    return "\n".join(res.messages)


@pytest.fixture
def team_journal(tmp_path, monkeypatch):
    """A team root whose cwd-based resolution and the writer's own
    ``default_journal_root()`` land on the same directory."""
    team = tmp_path / "team"
    (team / "configs").mkdir(parents=True)
    (team / "configs" / "personas.yaml").write_text(
        "default_persona: Anzai\n", encoding="utf-8"
    )
    journal = team / "journal"
    journal.mkdir()
    monkeypatch.chdir(team)
    monkeypatch.delenv("TIGERHARNESS_JOURNAL_DIR", raising=False)
    return journal


# ---------------------------------------------------------------------------
# Writer -> reader, end to end, at ONE resolved root
# ---------------------------------------------------------------------------

def test_writer_and_reader_meet_at_the_same_root(team_journal):
    """The load-bearing test: a real ``record_transport`` failure written
    through ``default_journal_root()`` from the team root (where a drive's
    session runs) is read back by a real ``drive-timer status`` for that
    team. No path is hand-passed between the halves."""
    notify_health.record_transport(False, error="ssl: CERTIFICATE_VERIFY_FAILED")

    out = _status_text(team_journal.parent)
    assert "notify_failures:   1" in out
    assert "notify_last_error: ssl: CERTIFICATE_VERIFY_FAILED" in out


def _write_sidecar(root, *, count: int, error: str = "", updated_at: str = "T0") -> None:
    (root / notify_health.SIDECAR_NAME).write_text(
        json.dumps(
            {
                "consecutive_failures": count,
                "last_error": error,
                "updated_at": updated_at,
            }
        ),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# The counter itself
# ---------------------------------------------------------------------------

def test_consecutive_failures_increment(team_journal):
    for _ in range(3):
        notify_health.record_transport(False, error="boom")
    payload = json.loads(
        (team_journal / notify_health.SIDECAR_NAME).read_text(encoding="utf-8")
    )
    assert payload["consecutive_failures"] == 3
    assert payload["last_error"] == "boom"
    assert payload["updated_at"].endswith("Z")


def test_success_resets_the_counter(team_journal):
    notify_health.record_transport(False, error="boom")
    notify_health.record_transport(True)
    payload = json.loads(
        (team_journal / notify_health.SIDECAR_NAME).read_text(encoding="utf-8")
    )
    assert payload["consecutive_failures"] == 0
    assert payload["last_error"] == ""


def test_success_on_a_healthy_host_never_touches_disk(team_journal):
    """Every successful post must not rewrite a file. A notifier that
    fsyncs a sidecar on each heartbeat is a worse citizen than the bug."""
    notify_health.record_transport(True)
    assert not (team_journal / notify_health.SIDECAR_NAME).exists()
    # ...and not once the sidecar exists but already reads healthy.
    _write_sidecar(team_journal, count=0)
    before = (team_journal / notify_health.SIDECAR_NAME).read_text(encoding="utf-8")
    notify_health.record_transport(True)
    assert (team_journal / notify_health.SIDECAR_NAME).read_text(encoding="utf-8") == before


def test_sidecar_is_not_world_readable(team_journal):
    notify_health.record_transport(False, error="boom")
    mode = (team_journal / notify_health.SIDECAR_NAME).stat().st_mode
    assert not mode & (stat.S_IRWXG | stat.S_IRWXO)


def test_no_temp_files_are_left_behind(team_journal):
    for _ in range(3):
        notify_health.record_transport(False, error="boom")
    leftovers = [p.name for p in team_journal.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


# ---------------------------------------------------------------------------
# The writer never raises into the notify path
# ---------------------------------------------------------------------------

def test_missing_journal_root_is_a_silent_no_op(tmp_path, monkeypatch):
    monkeypatch.setenv("TIGERHARNESS_JOURNAL_DIR", str(tmp_path / "absent"))
    notify_health.record_transport(False, error="boom")
    assert not (tmp_path / "absent").exists()


def test_an_unwritable_root_is_logged_not_raised(team_journal, caplog, monkeypatch):
    """The whole point of the sidecar is to report a failure. If recording
    the failure could itself raise, the notifier would crash on exactly the
    host this feature exists for."""
    def _boom(*a, **k):
        raise OSError("read-only file system")

    monkeypatch.setattr(notify_health.tempfile, "mkstemp", _boom)
    with caplog.at_level("WARNING", logger="tigerharness.slack_bridge.notify_health"):
        assert notify_health.record_transport(False, error="boom") is None
    assert "could not record transport health" in caplog.text


# ---------------------------------------------------------------------------
# The reader degrades to silence, never to noise
# ---------------------------------------------------------------------------

def test_absent_sidecar_renders_nothing(tmp_path):
    assert notify_health.status_lines(tmp_path) == []


@pytest.mark.parametrize(
    "body",
    ["", "not json at all", "[]", '{"consecutive_failures": "not-a-number"}', "{}"],
    ids=["empty", "garbage", "wrong-type", "unparseable-count", "missing-key"],
)
def test_corrupt_sidecar_renders_nothing(tmp_path, body):
    (tmp_path / notify_health.SIDECAR_NAME).write_text(body, encoding="utf-8")
    assert notify_health.status_lines(tmp_path) == []


def test_healthy_sidecar_renders_nothing(tmp_path):
    _write_sidecar(tmp_path, count=0, error="")
    assert notify_health.status_lines(tmp_path) == []


def test_failure_without_an_error_string_renders_one_line(tmp_path):
    _write_sidecar(tmp_path, count=2, error="")
    assert notify_health.status_lines(tmp_path) == [
        "  notify_failures:   2 (last T0)"
    ]


def test_missing_updated_at_renders_unknown(tmp_path):
    _write_sidecar(tmp_path, count=2, error="", updated_at="")
    assert notify_health.status_lines(tmp_path) == [
        "  notify_failures:   2 (last unknown)"
    ]


def test_corrupt_sidecar_does_not_break_status(team_journal):
    """``status`` must keep working -- a corrupt sidecar is a bad counter,
    not a broken command."""
    (team_journal / notify_health.SIDECAR_NAME).write_text("{{{", encoding="utf-8")
    out = _status_text(team_journal.parent)
    assert "settings:" in out and "notify_" not in out


# ---------------------------------------------------------------------------
# Where it surfaces in `drive-timer status`
# ---------------------------------------------------------------------------

def test_labels_do_not_collide_with_other_status_lines(team_journal):
    """The notify labels are distinct (``notify_failures`` /
    ``notify_last_error``) so an operator, or a grep, cannot read a TLS
    failure as a drive failure."""
    _write_sidecar(team_journal, count=5, error="ssl: boom")
    out = _status_text(team_journal.parent)
    assert "notify_failures:   5 (last T0)" in out
    assert "notify_last_error: ssl: boom" in out
    assert "\nlast_error" not in out


# ---------------------------------------------------------------------------
# The seam's boundary: what counts as a transport failure
# ---------------------------------------------------------------------------

def test_an_http_error_status_is_not_a_transport_failure(team_journal):
    """``_put_bytes`` returning False on a 500 is Slack saying no, not the
    transport failing. Counting it would make the counter a general error
    tally and blunt the one signal it exists to carry."""
    from unittest.mock import MagicMock, patch

    from tigerharness.slack_bridge.notify import _put_bytes

    resp = MagicMock()
    resp.status = 500
    resp.__enter__ = MagicMock(return_value=resp)
    resp.__exit__ = MagicMock(return_value=False)
    with patch(
        "tigerharness.slack_bridge.notify.urllib.request.urlopen", return_value=resp
    ):
        assert _put_bytes("https://upload.url", b"data") is False
    assert not (team_journal / notify_health.SIDECAR_NAME).exists()


# ---------------------------------------------------------------------------
# Counted in the journal of the team whose .env the send read
# ---------------------------------------------------------------------------

def _team(root, name: str = "team"):
    """A team root (``configs/personas.yaml``) with a journal and a
    ``configs/.env`` holding a bot token and the Operator's id."""
    team = root / name
    (team / "configs").mkdir(parents=True)
    (team / "configs" / "personas.yaml").write_text("default_persona: Anzai\n")
    (team / "configs" / ".env").write_text(
        "SLACK_BOT_TOKEN=xoxb-test\nSLACK_ALLOWED_USER_IDS=U0OPERATOR\n"
        "SLACK_NOTIFY_CHANNEL=C0LOG\n")
    (team / "journal").mkdir()
    return team


@pytest.fixture
def nowhere(monkeypatch):
    """Every send goes to a port on localhost that nobody listens on: the
    connection is refused, a real transport failure, and nothing leaves
    this computer."""
    import socket

    from tigerharness.slack_bridge import notify

    with socket.create_server(("127.0.0.1", 0)) as sock:
        port = sock.getsockname()[1]
    monkeypatch.setattr(notify, "_API_BASE", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("no_proxy", "*")  # nor through the machine's proxy
    monkeypatch.delenv("TIGERHARNESS_JOURNAL_DIR", raising=False)


def _count(journal) -> int:
    data = json.loads((journal / notify_health.SIDECAR_NAME).read_text())
    return data["consecutive_failures"]


def test_a_unit_that_names_its_team_only_by_its_env_file(
        tmp_path, monkeypatch, nowhere, sandbox_state_home):
    """The brief's case: a unit run from the home folder (not a team root)
    whose ``TIGERHARNESS_SLACK_ENV`` is a team's ``configs/.env``. Its
    failed send is counted in that team's journal, and ``drive-timer
    status`` for that team prints it: writer and reader at one file, with
    no path handed between them. The per-user fallback gets nothing."""
    from tigerharness.slack_bridge import notify

    team = _team(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    fallback = sandbox_state_home / "tigerharness-journal"
    fallback.mkdir()  # it exists on a real computer
    monkeypatch.chdir(home)
    monkeypatch.setenv("TIGERHARNESS_SLACK_ENV", str(team / "configs" / ".env"))

    assert notify.main(["text", "the drive failed"]) == 1

    assert _count(team / "journal") == 1
    out = _status_text(team)
    assert "notify_failures:   1 (last " in out
    assert "notify_last_error: POST chat.postMessage: URLError(" in out
    assert list(fallback.iterdir()) == [] and list(home.iterdir()) == []


def test_a_send_with_no_team_records_nothing(
        tmp_path, monkeypatch, nowhere, sandbox_state_home):
    """No team named by the file, the environment or the current folder:
    nothing is written, not even into the per-user fallback journal, which
    no reader looks at. The sender has its exit code and log line."""
    from tigerharness.slack_bridge import notify

    loose = tmp_path / "loose"
    (loose / "configs").mkdir(parents=True)  # a configs/ that is no team's
    (loose / "configs" / ".env").write_text(
        "SLACK_BOT_TOKEN=xoxb-test\nSLACK_ALLOWED_USER_IDS=U0OPERATOR\n")
    fallback = sandbox_state_home / "tigerharness-journal"
    fallback.mkdir()
    monkeypatch.chdir(loose)

    assert notify.main(["text", "hello"]) == 1

    assert list(fallback.iterdir()) == []
    assert sorted(p.name for p in loose.rglob("*")) == [".env", "configs"]


def test_the_env_file_s_team_comes_first(tmp_path, monkeypatch, nowhere):
    """Run from team B with ``TIGERHARNESS_JOURNAL_DIR`` set, on team A's
    file: the token is A's, and A's journal is where A's readers look."""
    from tigerharness.slack_bridge import notify

    a, b = _team(tmp_path, "A"), _team(tmp_path, "B")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(b)
    monkeypatch.setenv("TIGERHARNESS_JOURNAL_DIR", str(elsewhere))
    monkeypatch.setenv("TIGERHARNESS_SLACK_ENV", str(a / "configs" / ".env"))

    assert notify.main(["text", "hello"]) == 1

    assert _count(a / "journal") == 1
    assert list(elsewhere.iterdir()) == []
    assert not (b / "journal" / notify_health.SIDECAR_NAME).exists()


def test_a_dotenv_in_the_team_root_names_the_team_too(
        tmp_path, monkeypatch, nowhere):
    """``<team>/.env``, the other place notify reads from a team's folder;
    named here by a relative path, run from the team's parent."""
    from tigerharness.slack_bridge import notify

    team = _team(tmp_path)
    (team / "configs" / ".env").rename(team / ".env")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TIGERHARNESS_SLACK_ENV", "team/.env")
    assert notify._read_slack_bridge_dotenv().path == team / ".env"

    assert notify.main(["text", "hello"]) == 1

    assert _count(team / "journal") == 1


def test_the_log_channel_sender_counts_in_its_own_team(
        tmp_path, monkeypatch, nowhere):
    """The drive feed asks for its team's notifier by folder, whatever the
    current folder is: its failures land in that team."""
    from tigerharness.slack_bridge.notify import SlackNotifier

    team = _team(tmp_path)
    monkeypatch.chdir(tmp_path)
    slack = SlackNotifier.for_log_channel(team)
    assert slack is not None and slack.target == "C0LOG"

    assert slack.post_text("drive started") is None

    assert _count(team / "journal") == 1


def test_a_send_that_gets_through_resets_the_same_file(tmp_path, monkeypatch):
    """The reset finds the file the failures went to; a reset elsewhere
    would leave the team's count, and the board watch's alert, up for
    good."""
    from unittest.mock import MagicMock, patch

    from tigerharness.slack_bridge import notify

    team = _team(tmp_path)
    _write_sidecar(team / "journal", count=4, error="POST x: TimeoutError()")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TIGERHARNESS_JOURNAL_DIR", raising=False)
    monkeypatch.setenv("TIGERHARNESS_SLACK_ENV", str(team / "configs" / ".env"))
    resp = MagicMock()
    resp.read.return_value = b'{"ok": true, "ts": "1.2"}'
    resp.__enter__ = MagicMock(return_value=resp)
    resp.__exit__ = MagicMock(return_value=False)
    with patch("tigerharness.slack_bridge.notify.urllib.request.urlopen",
               return_value=resp):
        assert notify.main(["text", "hello"]) == 0

    assert _count(team / "journal") == 0


def test_journal_for_each_rung(tmp_path, monkeypatch):
    team = _team(tmp_path)
    loose = tmp_path / "loose"
    (loose / "configs").mkdir(parents=True)
    monkeypatch.chdir(loose)
    monkeypatch.delenv("TIGERHARNESS_JOURNAL_DIR", raising=False)
    journal_for = notify_health.journal_for
    assert journal_for(team / "configs" / ".env") == team / "journal"
    assert journal_for(team / ".env") == team / "journal"
    # A configs/ folder of no team, and no file at all: no journal...
    assert journal_for(loose / "configs" / ".env") is None
    assert journal_for(None) is None
    # ...unless the environment or the current folder names one.
    monkeypatch.chdir(team)
    assert journal_for(loose / "configs" / ".env") == team / "journal"
    monkeypatch.setenv("TIGERHARNESS_JOURNAL_DIR", str(loose))
    assert journal_for(None) == loose


def test_every_step_of_a_file_upload_counts_in_the_team(
        tmp_path, monkeypatch):
    """A file sent from outside the team, failing at the DM channel, then
    at the upload itself: each failure is counted in the team of the
    ``.env``, and the steps that got through reset that same count."""
    import urllib.error
    from unittest.mock import MagicMock, patch

    from tigerharness.slack_bridge import notify

    team = _team(tmp_path)
    report = tmp_path / "report.txt"
    report.write_text("the report")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TIGERHARNESS_JOURNAL_DIR", raising=False)
    monkeypatch.setenv("TIGERHARNESS_SLACK_ENV", str(team / "configs" / ".env"))
    answers = {
        "conversations.open": {"ok": True, "channel": {"id": "D1"}},
        "files.getUploadURLExternal": {
            "ok": True, "upload_url": "https://files.invalid/u", "file_id": "F1"},
    }
    failing: set[str] = set()

    def urlopen(req, timeout, context):
        url = req.full_url
        step = "upload" if url.startswith("https://files.invalid") else url.rsplit("/", 1)[1]
        if step in failing:
            raise urllib.error.URLError(ConnectionRefusedError(111, "refused"))
        resp = MagicMock(status=200)
        resp.read.return_value = json.dumps(answers.get(step, {})).encode()
        resp.__enter__ = MagicMock(return_value=resp)
        resp.__exit__ = MagicMock(return_value=False)
        return resp

    journal = team / "journal"
    with patch("tigerharness.slack_bridge.notify.urllib.request.urlopen", urlopen):
        failing.add("conversations.open")
        assert notify.main(["file", "--file", str(report)]) == 1
        data = json.loads((journal / notify_health.SIDECAR_NAME).read_text())
        assert data["consecutive_failures"] == 1
        assert data["last_error"].startswith("POST conversations.open: URLError(")

        failing.clear()
        failing.add("upload")
        assert notify.main(["file", "--file", str(report)]) == 1
        data = json.loads((journal / notify_health.SIDECAR_NAME).read_text())
        # Reset by the two steps that got through, then counted again.
        assert data["consecutive_failures"] == 1
        assert data["last_error"].startswith("upload-URL POST: URLError(")
    assert not (tmp_path / "journal").exists()


def test_a_linked_env_file_counts_in_the_team_it_links_to(
        tmp_path, monkeypatch, nowhere):
    """``TIGERHARNESS_SLACK_ENV`` may name a link kept elsewhere: the team
    is the one that holds the file it links to."""
    from tigerharness.slack_bridge import notify

    team = _team(tmp_path)
    links = tmp_path / "links"
    links.mkdir()
    (links / "slack.env").symlink_to(team / "configs" / ".env")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TIGERHARNESS_SLACK_ENV", str(links / "slack.env"))

    assert notify.main(["text", "hello"]) == 1

    assert _count(team / "journal") == 1
    assert sorted(p.name for p in links.iterdir()) == ["slack.env"]


def test_a_link_that_cannot_be_followed_names_no_team(tmp_path, monkeypatch):
    from pathlib import Path

    def cannot(self, strict=False):
        raise RuntimeError("Symlink loop")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TIGERHARNESS_JOURNAL_DIR", raising=False)
    monkeypatch.setattr(Path, "resolve", cannot)
    assert notify_health.journal_for(tmp_path / "x" / ".env") is None
