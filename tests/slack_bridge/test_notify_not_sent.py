"""A send that does not get through: ``notify`` exits 1, says why in its
log, and counts it, whatever the connection does.

Nothing here reaches Slack: ``notify`` posts to a socket on localhost.
"""
from __future__ import annotations

import http.client
import json
import socket
import ssl
import threading
from unittest.mock import patch

import pytest

from tigerharness.slack_bridge import notify, notify_health

URLOPEN = "tigerharness.slack_bridge.notify.urllib.request.urlopen"


@pytest.fixture
def journal(tmp_path, monkeypatch):
    """The journal of the team ``notify`` runs in, with a bot token."""
    team = tmp_path / "team"
    (team / "configs").mkdir(parents=True)
    (team / "configs" / "personas.yaml").write_text("personas: []\n")
    (team / "journal").mkdir()
    monkeypatch.chdir(team)
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-secret")
    monkeypatch.setenv("SLACK_CEO_USER_ID", "U0")
    return team / "journal"


@pytest.fixture
def slack(monkeypatch):
    """Serve one connection: ``slack(bytes)`` answers the request with
    those bytes and hangs up; ``slack(None)`` never answers."""
    monkeypatch.setenv("no_proxy", "*")  # nor through the machine's proxy
    sockets: list[socket.socket] = []
    done = threading.Event()

    def serve(answer: bytes | None) -> None:
        server = socket.create_server(("127.0.0.1", 0))
        sockets.append(server)
        monkeypatch.setattr(
            notify, "_API_BASE", f"http://127.0.0.1:{server.getsockname()[1]}")

        def run() -> None:
            conn, _ = server.accept()
            with conn, conn.makefile("rb") as request:
                # All of it: hanging up on unread bytes resets the
                # connection, which can cost the client the answer.
                length = 0
                while (line := request.readline().strip()):
                    if line.lower().startswith(b"content-length:"):
                        length = int(line.split(b":")[1])
                request.read(length)
                if answer is None:
                    done.wait(30)
                else:
                    conn.sendall(answer)
        thread = threading.Thread(target=run, daemon=True)
        thread.start()

    yield serve
    done.set()
    for server in sockets:
        server.close()


def _counted(journal) -> tuple[int, str]:
    data = json.loads((journal / notify_health.SIDECAR_NAME).read_text())
    return data["consecutive_failures"], data["last_error"]


def _page(body: bytes) -> bytes:
    return b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body)


@pytest.mark.parametrize("answer, why", [
    (b"", "RemoteDisconnected"),
    (b"HTTP/1.1 200 OK\r\nContent-Length: 99\r\n\r\n{\"ok\"", "IncompleteRead"),
    (b"garbage\r\n\r\n", "BadStatusLine"),
    (b"HTTP/1.1 500 Sorry\r\nContent-Length: 0\r\n\r\n", "HTTPError 500"),
    (_page(b"<html>Sign in to the Wi-Fi</html>"),
     "the reply is not from Slack: b'<html>Sign in"),
    (_page(b""), "the reply is not from Slack: b''"),
    (_page(b"\xff\x00\xff"), "the reply is not from Slack"),
    (_page(b'["ok"]'), "the reply is not from Slack"),
])
def test_notify_survives_what_the_connection_does(
    journal, slack, caplog, answer: bytes, why: str,
) -> None:
    slack(answer)
    assert notify.main(["text", "hi"]) == 1
    count, error = _counted(journal)
    assert count == 1 and error.startswith("POST chat.postMessage: ")
    assert why in error
    assert any(why in r.getMessage() and "slack transport failed" in r.getMessage()
               for r in caplog.records)


def test_a_slack_that_never_answers(journal, slack) -> None:
    slack(None)
    result = notify._slack_post_json("chat.postMessage", "xoxb-t", {}, timeout=0.2)
    assert result["ok"] is False and "TimeoutError" in result["error"]
    assert _counted(journal)[0] == 1


def test_a_reply_that_comes_after_failures_clears_the_count(journal, slack) -> None:
    slack(b"")
    assert notify.main(["text", "hi"]) == 1
    slack(_page(b'{"ok": true, "ts": "1.0"}'))
    assert notify.main(["text", "hi"]) == 0
    assert _counted(journal) == (0, "")


def test_a_long_page_is_cut_short(journal, slack) -> None:
    slack(_page(b"x" * 5000))
    assert notify.main(["text", "hi"]) == 1
    assert len(_counted(journal)[1]) < 250


@pytest.mark.parametrize("token", ["“xoxb-secret”", "xoxb-\nsecret"])
def test_a_token_no_request_can_carry_is_not_shown(
    journal, monkeypatch, caplog, capfd, token: str,
) -> None:
    """Pasted with quote marks or a line break: http.client's error quotes
    it, and the log and the health file are read by others."""
    monkeypatch.setattr(notify, "_API_BASE", "http://127.0.0.1:1")
    monkeypatch.setenv("SLACK_BOT_TOKEN", token)
    assert notify.main(["text", "hi"]) == 1
    count, error = _counted(journal)
    assert count == 1 and "the request cannot be made" in error
    out, err = capfd.readouterr()
    assert "secret" not in error + caplog.text + out + err


@pytest.mark.parametrize("error", [
    http.client.RemoteDisconnected("gone"), TimeoutError("slow"),
    http.client.IncompleteRead(b""), ConnectionResetError(),
    ValueError("no host given")])
def test_an_upload_that_is_cut_off(journal, error: Exception) -> None:
    with patch(URLOPEN, side_effect=error):
        assert notify._put_bytes("https://upload.url", b"data") is False
    count, said = _counted(journal)
    assert count == 1 and said.startswith("upload-URL POST: ")


def test_an_upload_to_no_url(journal) -> None:
    assert notify._put_bytes("not-a-url", b"data") is False
    assert _counted(journal)[0] == 1


def test_a_tls_error_keeps_its_own_words(journal) -> None:
    """It is a ValueError as well, and what it says helps."""
    error = ssl.SSLCertVerificationError(1, "certificate verify failed")
    assert isinstance(error, ValueError)
    notify._not_sent("POST x", error)
    assert "certificate verify failed" in _counted(journal)[1]


def test_a_file_whose_upload_cannot_start(journal, slack, tmp_path) -> None:
    slack(b"")
    (tmp_path / "a.txt").write_text("a")
    assert notify.main(["file", "--file", str(tmp_path / "a.txt")]) == 1
    assert _counted(journal)[1].startswith("POST conversations.open: ")
