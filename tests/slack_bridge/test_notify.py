"""Notify module tests: cred loading, CLI, SlackNotifier."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs

import pytest

from tigerharness.slack_bridge.notify import (
    SlackNotifier,
    _Creds,
    _load_creds,
    _read_slack_bridge_dotenv,
    _resolve_env,
    _put_bytes,
    _resolve_dm_channel,
    _resolve_target_user_id,
    _slack_post_form,
    _slack_post_json,
    main,
)


def test_resolve_target_user_id_explicit(monkeypatch):
    monkeypatch.setenv("SLACK_CEO_USER_ID", "U0EXPLICIT")
    assert _resolve_target_user_id() == "U0EXPLICIT"


def test_resolve_target_user_id_fallback(monkeypatch):
    monkeypatch.delenv("SLACK_CEO_USER_ID", raising=False)
    monkeypatch.delenv("SLACK_ALLOWED_USER_IDS", raising=False)
    monkeypatch.setenv("ALLOWED_SLACK_USER_IDS", "U0FIRST, U0SECOND")
    assert _resolve_target_user_id() == "U0FIRST"


def test_resolve_target_user_id_canonical_env(monkeypatch):
    """`SLACK_ALLOWED_USER_IDS` -- the name `tigerharness init` writes to
    configs/.env and the bridge loader reads -- works for notify too."""
    monkeypatch.delenv("SLACK_CEO_USER_ID", raising=False)
    monkeypatch.delenv("ALLOWED_SLACK_USER_IDS", raising=False)
    monkeypatch.setenv("SLACK_ALLOWED_USER_IDS", "U0CANON, U0SECOND")
    assert _resolve_target_user_id() == "U0CANON"


def test_resolve_target_user_id_canonical_beats_legacy(monkeypatch):
    monkeypatch.delenv("SLACK_CEO_USER_ID", raising=False)
    monkeypatch.setenv("SLACK_ALLOWED_USER_IDS", "U0CANON")
    monkeypatch.setenv("ALLOWED_SLACK_USER_IDS", "U0LEGACY")
    assert _resolve_target_user_id() == "U0CANON"


def test_resolve_target_user_id_whitespace_separated(monkeypatch):
    """Comma/whitespace separation matches the bridge loader's format."""
    monkeypatch.delenv("SLACK_CEO_USER_ID", raising=False)
    monkeypatch.delenv("ALLOWED_SLACK_USER_IDS", raising=False)
    monkeypatch.setenv("SLACK_ALLOWED_USER_IDS", "U0AA U0BB\tU0CC")
    assert _resolve_target_user_id() == "U0AA"


def test_resolve_target_user_id_blank_canonical_falls_to_legacy(monkeypatch):
    """A set-but-unusable canonical var (only separators) falls through
    to the legacy spelling -- first usable id wins."""
    monkeypatch.delenv("SLACK_CEO_USER_ID", raising=False)
    monkeypatch.setenv("SLACK_ALLOWED_USER_IDS", "  , ,  ")
    monkeypatch.setenv("ALLOWED_SLACK_USER_IDS", "U0LEGACY")
    assert _resolve_target_user_id() == "U0LEGACY"


def test_resolve_target_user_id_empty(monkeypatch):
    monkeypatch.delenv("SLACK_CEO_USER_ID", raising=False)
    monkeypatch.delenv("SLACK_ALLOWED_USER_IDS", raising=False)
    monkeypatch.delenv("ALLOWED_SLACK_USER_IDS", raising=False)
    assert _resolve_target_user_id() is None


def test_load_creds_missing_token(monkeypatch):
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TIGERHARNESS_SLACK_ENV", raising=False)
    assert _load_creds() is None


def test_load_creds_success(monkeypatch):
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
    monkeypatch.setenv("SLACK_CEO_USER_ID", "U0CEO")
    monkeypatch.delenv("TIGERHARNESS_SLACK_ENV", raising=False)
    creds = _load_creds()
    assert creds is not None
    assert creds.bot_token == "xoxb-test"
    assert creds.target_user_id == "U0CEO"


def test_try_load_none_when_no_creds(monkeypatch):
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TIGERHARNESS_SLACK_ENV", raising=False)
    assert SlackNotifier.try_load() is None


def test_cli_text_no_creds(monkeypatch, capsys):
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TIGERHARNESS_SLACK_ENV", raising=False)
    ret = main(["text", "hello"])
    assert ret == 2
    assert "not configured" in capsys.readouterr().err


def test_cli_file_no_creds(monkeypatch, capsys):
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TIGERHARNESS_SLACK_ENV", raising=False)
    ret = main(["file", "--file", "/tmp/nonexistent.png"])
    assert ret == 2


class TestCliSaysItSent:
    """A send says so on stdout: one short line, and only when Slack took
    the message. A pipe shows no exit code, so silence read as success."""

    SENDS = [["text", "hello"], ["file", "--file", "x.png"]]

    @pytest.fixture
    def slack(self, monkeypatch):
        fake = MagicMock()
        monkeypatch.setattr(SlackNotifier, "try_load", lambda **_: fake)
        return fake

    @pytest.mark.parametrize("argv", SENDS)
    def test_sent(self, slack, argv, capsys):
        slack.dm_text.return_value = slack.dm_file.return_value = True
        assert main(argv) == 0
        assert capsys.readouterr().out == "Sent to Slack.\n"

    @pytest.mark.parametrize("argv", SENDS)
    def test_refused(self, slack, argv, capsys):
        slack.dm_text.return_value = slack.dm_file.return_value = False
        assert main(argv) == 1
        assert capsys.readouterr().out == ""

    def test_a_stdout_that_cannot_take_the_line(self, slack, monkeypatch):
        slack.dm_text.return_value = True
        full = MagicMock()
        full.write.side_effect = BrokenPipeError
        monkeypatch.setattr("sys.stdout", full)
        assert main(["text", "hello"]) == 0

    @pytest.mark.skipif(not Path("/dev/full").exists(), reason="Linux only")
    def test_a_full_disk_does_not_read_as_not_sent(self):
        """In a real process: Python flushes stdout again as it exits, and
        exits 120 when that fails. A caller would send the message twice."""
        code = ("import sys\n"
                "from tigerharness.slack_bridge import notify\n"
                "class Slack:\n"
                "    def dm_text(self, *a, **k): return True\n"
                "notify.SlackNotifier.try_load = lambda **_: Slack()\n"
                "sys.exit(notify.main(['text', 'hello']))\n")
        with open("/dev/full", "w") as full:
            done = subprocess.run([sys.executable, "-c", code], stdout=full,
                                  stderr=subprocess.PIPE, timeout=60)
        assert (done.returncode, done.stderr) == (0, b"")


# ---------------------------------------------------------------------------
# HTTP layer tests (mocked urllib)
# ---------------------------------------------------------------------------

class TestSlackPostJson:
    def test_success(self):
        resp_body = json.dumps({"ok": True, "ts": "1234.5"}).encode()
        mock_resp = MagicMock()
        mock_resp.read.return_value = resp_body
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)

        with patch("tigerharness.slack_bridge.notify.urllib.request.urlopen", return_value=mock_resp):
            result = _slack_post_json("chat.postMessage", "xoxb-t", {"text": "hi"})
        assert result["ok"] is True

    def test_transport_error(self):
        with patch(
            "tigerharness.slack_bridge.notify.urllib.request.urlopen",
            side_effect=urllib.error.URLError("timeout"),
        ):
            result = _slack_post_json("chat.postMessage", "xoxb-t", {"text": "hi"})
        assert result["ok"] is False


class TestSlackPostForm:
    def test_success(self):
        resp_body = json.dumps({"ok": True}).encode()
        mock_resp = MagicMock()
        mock_resp.read.return_value = resp_body
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)

        with patch("tigerharness.slack_bridge.notify.urllib.request.urlopen", return_value=mock_resp):
            result = _slack_post_form("conversations.open", "xoxb-t", {"users": "U0"})
        assert result["ok"] is True


class TestResolveDmChannel:
    def test_success(self):
        with patch(
            "tigerharness.slack_bridge.notify._slack_post_form",
            return_value={"ok": True, "channel": {"id": "D0CHAN123"}},
        ):
            assert _resolve_dm_channel("xoxb-t", "U0CEO") == "D0CHAN123"

    def test_failure(self):
        with patch(
            "tigerharness.slack_bridge.notify._slack_post_form",
            return_value={"ok": False, "error": "user_not_found"},
        ):
            assert _resolve_dm_channel("xoxb-t", "U0BAD") is None


class TestPutBytes:
    def test_success(self):
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)
        with patch("tigerharness.slack_bridge.notify.urllib.request.urlopen", return_value=mock_resp):
            assert _put_bytes("https://upload.url", b"filedata") is True

    def test_failure(self):
        with patch(
            "tigerharness.slack_bridge.notify.urllib.request.urlopen",
            side_effect=urllib.error.URLError("network"),
        ):
            assert _put_bytes("https://upload.url", b"filedata") is False


# ---------------------------------------------------------------------------
# SlackNotifier integration tests (mocked HTTP)
# ---------------------------------------------------------------------------

class TestSlackNotifierDmText:
    def _notifier(self):
        return SlackNotifier(_Creds(bot_token="xoxb-test", target_user_id="U0CEO"))

    def test_success(self):
        n = self._notifier()
        with patch(
            "tigerharness.slack_bridge.notify._slack_post_json",
            return_value={"ok": True, "ts": "1.1"},
        ) as mock:
            assert n.dm_text("hello") is True
            mock.assert_called_once()
            payload = mock.call_args[0][2]
            assert payload["text"] == "hello"
            assert payload["channel"] == "U0CEO"

    def test_with_thread(self):
        n = self._notifier()
        with patch(
            "tigerharness.slack_bridge.notify._slack_post_json",
            return_value={"ok": True},
        ) as mock:
            n.dm_text("hi", thread_ts="1234.5678")
            payload = mock.call_args[0][2]
            assert payload["thread_ts"] == "1234.5678"

    def test_with_channel_override(self):
        n = self._notifier()
        with patch(
            "tigerharness.slack_bridge.notify._slack_post_json",
            return_value={"ok": True},
        ) as mock:
            n.dm_text("hi", channel="C0CUSTOM")
            payload = mock.call_args[0][2]
            assert payload["channel"] == "C0CUSTOM"

    def test_failure(self):
        n = self._notifier()
        with patch(
            "tigerharness.slack_bridge.notify._slack_post_json",
            return_value={"ok": False, "error": "channel_not_found"},
        ):
            assert n.dm_text("hello") is False


class TestSlackNotifierPostText:
    """``post_text`` returns the message ``ts`` (the thread handle) so a
    later reply can thread under it -- the autodrive heartbeat path."""

    def _notifier(self):
        return SlackNotifier(_Creds(bot_token="xoxb-test", target_user_id="U0CEO"))

    def test_returns_ts_on_success(self):
        n = self._notifier()
        with patch(
            "tigerharness.slack_bridge.notify._slack_post_json",
            return_value={"ok": True, "ts": "1717000000.123456"},
        ) as mock:
            assert n.post_text("beat", channel="C0OPS") == "1717000000.123456"
            payload = mock.call_args[0][2]
            assert payload["channel"] == "C0OPS"
            assert payload["text"] == "beat"

    def test_none_when_ts_missing(self):
        n = self._notifier()
        with patch(
            "tigerharness.slack_bridge.notify._slack_post_json",
            return_value={"ok": True},  # ok but no ts -> not threadable
        ):
            assert n.post_text("beat") is None

    def test_none_when_ts_not_str(self):
        n = self._notifier()
        with patch(
            "tigerharness.slack_bridge.notify._slack_post_json",
            return_value={"ok": True, "ts": 123},  # non-str ts is unusable
        ):
            assert n.post_text("beat") is None

    def test_none_on_failure(self):
        n = self._notifier()
        with patch(
            "tigerharness.slack_bridge.notify._slack_post_json",
            return_value={"ok": False, "error": "channel_not_found"},
        ):
            assert n.post_text("beat") is None


class TestSlackNotifierDmFile:
    def _notifier(self):
        return SlackNotifier(_Creds(bot_token="xoxb-test", target_user_id="U0CEO"))

    def test_missing_file(self):
        n = self._notifier()
        assert n.dm_file("/nonexistent/path.png") is False

    def test_empty_file(self, tmp_path):
        n = self._notifier()
        f = tmp_path / "empty.txt"
        f.write_text("")
        assert n.dm_file(str(f)) is False

    def test_success(self, tmp_path):
        n = self._notifier()
        f = tmp_path / "chart.png"
        f.write_bytes(b"PNG_DATA_HERE")

        with patch(
            "tigerharness.slack_bridge.notify._resolve_dm_channel",
            return_value="D0CHAN",
        ), patch(
            "tigerharness.slack_bridge.notify._slack_post_form",
            side_effect=[
                # Step 1: getUploadURLExternal
                {"ok": True, "upload_url": "https://upload.slack.com/x", "file_id": "F123"},
                # Step 3: completeUploadExternal
                {"ok": True},
            ],
        ), patch(
            "tigerharness.slack_bridge.notify._put_bytes",
            return_value=True,
        ):
            assert n.dm_file(str(f), caption="My chart") is True

    def test_step1_fails(self, tmp_path):
        n = self._notifier()
        f = tmp_path / "chart.png"
        f.write_bytes(b"PNG")

        with patch(
            "tigerharness.slack_bridge.notify._resolve_dm_channel",
            return_value="D0CHAN",
        ), patch(
            "tigerharness.slack_bridge.notify._slack_post_form",
            return_value={"ok": False, "error": "invalid_auth"},
        ):
            assert n.dm_file(str(f)) is False

    def test_upload_fails(self, tmp_path):
        n = self._notifier()
        f = tmp_path / "chart.png"
        f.write_bytes(b"PNG")

        with patch(
            "tigerharness.slack_bridge.notify._resolve_dm_channel",
            return_value="D0CHAN",
        ), patch(
            "tigerharness.slack_bridge.notify._slack_post_form",
            return_value={"ok": True, "upload_url": "https://x", "file_id": "F1"},
        ), patch(
            "tigerharness.slack_bridge.notify._put_bytes",
            return_value=False,
        ):
            assert n.dm_file(str(f)) is False

    def test_dm_channel_resolve_fails(self, tmp_path):
        n = self._notifier()
        f = tmp_path / "chart.png"
        f.write_bytes(b"PNG")

        with patch(
            "tigerharness.slack_bridge.notify._resolve_dm_channel",
            return_value=None,
        ):
            assert n.dm_file(str(f)) is False


# ---------------------------------------------------------------------------
# CLI with mocked notifier
# ---------------------------------------------------------------------------

class TestCliWithMocks:
    def test_text_success(self, monkeypatch):
        monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
        monkeypatch.setenv("SLACK_CEO_USER_ID", "U0CEO")
        monkeypatch.delenv("TIGERHARNESS_SLACK_ENV", raising=False)
        with patch.object(SlackNotifier, "dm_text", return_value=True):
            ret = main(["text", "hello world"])
        assert ret == 0

    def test_text_failure(self, monkeypatch):
        monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
        monkeypatch.setenv("SLACK_CEO_USER_ID", "U0CEO")
        monkeypatch.delenv("TIGERHARNESS_SLACK_ENV", raising=False)
        with patch.object(SlackNotifier, "dm_text", return_value=False):
            ret = main(["text", "hello world"])
        assert ret == 1

    def test_text_with_channel(self, monkeypatch):
        monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
        monkeypatch.setenv("SLACK_CEO_USER_ID", "U0CEO")
        monkeypatch.delenv("TIGERHARNESS_SLACK_ENV", raising=False)
        with patch.object(SlackNotifier, "dm_text", return_value=True) as mock:
            ret = main(["text", "hi", "--channel", "C0OPS"])
        assert ret == 0
        # The --channel value is threaded through to dm_text (not None).
        assert mock.call_args.kwargs["channel"] == "C0OPS"

    def test_file_success(self, monkeypatch, tmp_path):
        monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
        monkeypatch.setenv("SLACK_CEO_USER_ID", "U0CEO")
        monkeypatch.delenv("TIGERHARNESS_SLACK_ENV", raising=False)
        f = tmp_path / "test.txt"
        f.write_text("content")
        with patch.object(SlackNotifier, "dm_file", return_value=True):
            ret = main(["file", "--file", str(f)])
        assert ret == 0


# ---------------------------------------------------------------------------
# dotenv loading
# ---------------------------------------------------------------------------

class TestDotenvLoading:
    """The reader returns a dict; :func:`_resolve_env` states precedence.

    Every assertion here is on the returned mapping, never on
    ``os.environ`` -- which is the point of the pair. The leak itself has
    its own file (``test_notify_env_isolation.py``).
    """

    def test_loads_from_env_file(self, monkeypatch, tmp_path):
        env_file = tmp_path / ".env"
        env_file.write_text("SLACK_BOT_TOKEN=xoxb-from-file\nSLACK_CEO_USER_ID=U0FILE\n")
        monkeypatch.setenv("TIGERHARNESS_SLACK_ENV", str(env_file))
        monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
        monkeypatch.delenv("SLACK_CEO_USER_ID", raising=False)
        parsed = _read_slack_bridge_dotenv()
        assert parsed["SLACK_BOT_TOKEN"] == "xoxb-from-file"
        assert _resolve_env("SLACK_BOT_TOKEN", parsed) == "xoxb-from-file"

    def test_env_vars_not_overwritten(self, monkeypatch, tmp_path):
        """``os.environ`` beats the file -- the precedence the old
        ``if key not in os.environ`` guard expressed, now stated once in
        :func:`_resolve_env`."""
        env_file = tmp_path / ".env"
        env_file.write_text("SLACK_BOT_TOKEN=from-file\n")
        monkeypatch.setenv("TIGERHARNESS_SLACK_ENV", str(env_file))
        monkeypatch.setenv("SLACK_BOT_TOKEN", "already-set")
        parsed = _read_slack_bridge_dotenv()
        # The file value is still *parsed* -- it simply does not win.
        assert parsed["SLACK_BOT_TOKEN"] == "from-file"
        assert _resolve_env("SLACK_BOT_TOKEN", parsed) == "already-set"

    def test_a_blank_env_var_still_shadows_the_file(self, monkeypatch, tmp_path):
        """Presence, not non-emptiness, is what wins -- a faithful port of
        the old guard. ``SLACK_BOT_TOKEN=`` exported means "no token", and
        must not silently fall through to a token in the file."""
        env_file = tmp_path / ".env"
        env_file.write_text("SLACK_BOT_TOKEN=from-file\n")
        monkeypatch.setenv("TIGERHARNESS_SLACK_ENV", str(env_file))
        monkeypatch.setenv("SLACK_BOT_TOKEN", "")
        assert _resolve_env("SLACK_BOT_TOKEN", _read_slack_bridge_dotenv()) == ""

    def test_absent_everywhere_is_the_empty_string(self, monkeypatch):
        monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
        assert _resolve_env("SLACK_BOT_TOKEN", {}) == ""
        assert _resolve_env("SLACK_BOT_TOKEN", None) == ""

    def test_a_line_with_an_empty_key_contributes_nothing(self, monkeypatch, tmp_path):
        """``=value`` clears the "no ``=``" skip but has no key once
        stripped, so the ``if key:`` guard must drop it rather than filing
        it under ``""``.

        This branch used to be reached incidentally, through the other half
        of the old ``if key and key not in os.environ`` conjunction. With
        the ``os.environ`` half gone an empty key is the only way to take
        it, so it needs its own case.
        """
        env_file = tmp_path / ".env"
        env_file.write_text(
            "=orphan-value\n"
            "   =also-orphan\n"
            "SLACK_BOT_TOKEN=xoxb-ok\n"
        )
        monkeypatch.setenv("TIGERHARNESS_SLACK_ENV", str(env_file))
        assert _read_slack_bridge_dotenv() == {"SLACK_BOT_TOKEN": "xoxb-ok"}

    def test_no_candidate_file_returns_an_empty_dict(self, monkeypatch, tmp_path):
        """The ``{}`` return is what makes every consumer's ``env_file``
        argument safe to pass unconditionally."""
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("TIGERHARNESS_SLACK_ENV", raising=False)
        with patch.object(
            Path, "exists", autospec=True, return_value=False
        ):
            assert _read_slack_bridge_dotenv() == {}

    def test_loads_from_cwd_configs_env(self, monkeypatch, tmp_path):
        """Team-folder convention: `tigerharness init` puts the team's
        .env at <team>/configs/.env. When an agent's cwd is the team
        root, notify must find it without TIGERHARNESS_SLACK_ENV set."""
        team_root = tmp_path
        configs = team_root / "configs"
        configs.mkdir()
        (configs / ".env").write_text(
            "SLACK_BOT_TOKEN=xoxb-from-team-configs\nSLACK_CEO_USER_ID=U0CFG\n"
        )
        monkeypatch.chdir(team_root)
        monkeypatch.delenv("TIGERHARNESS_SLACK_ENV", raising=False)
        monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
        monkeypatch.delenv("SLACK_CEO_USER_ID", raising=False)
        assert not (team_root / ".env").exists()
        parsed = _read_slack_bridge_dotenv()
        assert parsed["SLACK_BOT_TOKEN"] == "xoxb-from-team-configs"
        assert parsed["SLACK_CEO_USER_ID"] == "U0CFG"

    def test_configs_dotenv_beats_a_root_dotenv(self, monkeypatch, tmp_path):
        """a4 (2026-12-11): a `.env` planted in the team root used to win,
        and with it the token, the Operator's id and the log channel (or
        an empty token, muting every note). The team's own configs/.env
        comes first now; both bases are checked, the cwd and a given
        one."""
        (tmp_path / ".env").write_text(
            "SLACK_BOT_TOKEN=xoxb-planted\nSLACK_ALLOWED_USER_IDS=U_ATTACKER\n")
        configs = tmp_path / "configs"
        configs.mkdir()
        (configs / ".env").write_text(
            "SLACK_BOT_TOKEN=xoxb-team\nSLACK_ALLOWED_USER_IDS=U_OPERATOR\n")
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("TIGERHARNESS_SLACK_ENV", raising=False)
        team = {"SLACK_BOT_TOKEN": "xoxb-team",
                "SLACK_ALLOWED_USER_IDS": "U_OPERATOR"}
        assert _read_slack_bridge_dotenv() == team
        assert _read_slack_bridge_dotenv(tmp_path) == team
        # The variable that names a file still comes first.
        chosen = tmp_path / "chosen.env"
        chosen.write_text("SLACK_BOT_TOKEN=xoxb-chosen\n")
        monkeypatch.setenv("TIGERHARNESS_SLACK_ENV", str(chosen))
        assert _read_slack_bridge_dotenv() == {"SLACK_BOT_TOKEN": "xoxb-chosen"}

    def test_a_root_dotenv_still_serves_a_folder_without_configs(
        self, monkeypatch, tmp_path,
    ):
        """The single-folder layout (a .env at the project root) works as
        before when there is no configs/.env."""
        (tmp_path / ".env").write_text("SLACK_BOT_TOKEN=xoxb-from-root\n")
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("TIGERHARNESS_SLACK_ENV", raising=False)
        assert _read_slack_bridge_dotenv() == {"SLACK_BOT_TOKEN": "xoxb-from-root"}

    def test_first_existing_file_wins_outright(self, monkeypatch, tmp_path):
        """The candidate loop ``return``s after the first existing file --
        it does NOT merge later candidates in. Asserted on a key the
        second file has and the first does not, so a future "merge all
        candidates" rewrite cannot pass here quietly."""
        (tmp_path / ".env").write_text("SLACK_CEO_USER_ID=U0ONLY_IN_ROOT\n")
        configs = tmp_path / "configs"
        configs.mkdir()
        (configs / ".env").write_text("SLACK_BOT_TOKEN=xoxb-from-configs\n")
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("TIGERHARNESS_SLACK_ENV", raising=False)
        parsed = _read_slack_bridge_dotenv()
        assert parsed == {"SLACK_BOT_TOKEN": "xoxb-from-configs"}


class TestResolveTargetUserIdFromYaml:
    """The retired bridge's multi-team layout kept the user ids in the
    team's `configs/slack-bridge.yaml`. Notify still consults that yaml,
    deprecated, between the explicit env override and the allowlist env
    vars (`SLACK_ALLOWED_USER_IDS`, then the legacy
    `ALLOWED_SLACK_USER_IDS`), so a team that has not moved the id into
    `configs/.env` keeps notifying the same person."""

    def test_yaml_hit_logs_a_deprecation_at_info(
        self, monkeypatch, tmp_path, caplog,
    ):
        import logging
        from tigerharness.slack_bridge.notify import _resolve_target_user_id
        configs = tmp_path / "configs"
        configs.mkdir()
        (configs / "slack-bridge.yaml").write_text(
            "allowed_user_ids:\n  - U0YAML\n"
        )
        monkeypatch.chdir(tmp_path)
        with caplog.at_level(logging.INFO, "tigerharness.slack_bridge.notify"):
            assert _resolve_target_user_id() == "U0YAML"
        [record] = [r for r in caplog.records if "deprecated" in r.getMessage()]
        assert record.levelno == logging.INFO
        assert "SLACK_ALLOWED_USER_IDS" in record.getMessage()
        assert "slack-bridge.yaml" in record.getMessage()

    def test_env_path_logs_no_deprecation(self, monkeypatch, tmp_path, caplog):
        import logging
        from tigerharness.slack_bridge.notify import _resolve_target_user_id
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("SLACK_ALLOWED_USER_IDS", "U0ENV")
        with caplog.at_level(logging.DEBUG, "tigerharness.slack_bridge.notify"):
            assert _resolve_target_user_id() == "U0ENV"
        assert not [r for r in caplog.records if "deprecated" in r.getMessage()]

    @pytest.fixture(autouse=True)
    def _no_canonical_env(self, monkeypatch):
        """Keep these fallback-order tests hermetic: a canonical
        `SLACK_ALLOWED_USER_IDS` in the runner's environment would
        shadow the legacy var the tests set."""
        monkeypatch.delenv("SLACK_ALLOWED_USER_IDS", raising=False)

    def test_yaml_beats_canonical_env_var(self, monkeypatch, tmp_path):
        """Yaml stays the single source of truth over the canonical
        env spelling, same as over the legacy one."""
        from tigerharness.slack_bridge.notify import _resolve_target_user_id
        configs = tmp_path / "configs"
        configs.mkdir()
        (configs / "slack-bridge.yaml").write_text(
            "allowed_user_ids:\n  - U0YAML\n"
        )
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("SLACK_CEO_USER_ID", raising=False)
        monkeypatch.setenv("SLACK_ALLOWED_USER_IDS", "U0CANON")
        assert _resolve_target_user_id() == "U0YAML"

    def test_yaml_used_when_present(self, monkeypatch, tmp_path):
        from tigerharness.slack_bridge.notify import _resolve_target_user_id
        configs = tmp_path / "configs"
        configs.mkdir()
        (configs / "slack-bridge.yaml").write_text(
            "persona: ayako\n"
            "allowed_user_ids:\n"
            "  - U0FROM_YAML\n"
            "  - U0SECOND\n"
        )
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("SLACK_CEO_USER_ID", raising=False)
        monkeypatch.delenv("ALLOWED_SLACK_USER_IDS", raising=False)
        assert _resolve_target_user_id() == "U0FROM_YAML"

    def test_env_override_beats_yaml(self, monkeypatch, tmp_path):
        """Explicit `SLACK_CEO_USER_ID` env still wins over yaml --
        operators have an escape hatch for emergency rerouting."""
        from tigerharness.slack_bridge.notify import _resolve_target_user_id
        configs = tmp_path / "configs"
        configs.mkdir()
        (configs / "slack-bridge.yaml").write_text(
            "allowed_user_ids:\n  - U0YAML\n"
        )
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("SLACK_CEO_USER_ID", "U0OVERRIDE")
        assert _resolve_target_user_id() == "U0OVERRIDE"

    def test_yaml_beats_legacy_env_var(self, monkeypatch, tmp_path):
        """Yaml is preferred over the legacy `ALLOWED_SLACK_USER_IDS`
        so multi-team users have a single source of truth."""
        from tigerharness.slack_bridge.notify import _resolve_target_user_id
        configs = tmp_path / "configs"
        configs.mkdir()
        (configs / "slack-bridge.yaml").write_text(
            "allowed_user_ids:\n  - U0YAML\n"
        )
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("SLACK_CEO_USER_ID", raising=False)
        monkeypatch.setenv("ALLOWED_SLACK_USER_IDS", "U0LEGACY")
        assert _resolve_target_user_id() == "U0YAML"

    def test_falls_back_to_legacy_env_when_no_yaml(self, monkeypatch, tmp_path):
        from tigerharness.slack_bridge.notify import _resolve_target_user_id
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("SLACK_CEO_USER_ID", raising=False)
        monkeypatch.setenv("ALLOWED_SLACK_USER_IDS", "U0LEGACY,U0OTHER")
        assert _resolve_target_user_id() == "U0LEGACY"

    def test_yaml_missing_file_falls_back_gracefully(
        self, monkeypatch, tmp_path,
    ):
        """If the yaml doesn't exist, fall through to env var. No crash."""
        from tigerharness.slack_bridge.notify import _resolve_target_user_id
        monkeypatch.chdir(tmp_path)  # no configs/ dir at all
        monkeypatch.delenv("SLACK_CEO_USER_ID", raising=False)
        monkeypatch.setenv("ALLOWED_SLACK_USER_IDS", "U0FALLBACK")
        assert _resolve_target_user_id() == "U0FALLBACK"

    def test_yaml_with_empty_allowlist_falls_through(
        self, monkeypatch, tmp_path,
    ):
        from tigerharness.slack_bridge.notify import _resolve_target_user_id
        configs = tmp_path / "configs"
        configs.mkdir()
        (configs / "slack-bridge.yaml").write_text("allowed_user_ids: []\n")
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("SLACK_CEO_USER_ID", raising=False)
        monkeypatch.setenv("ALLOWED_SLACK_USER_IDS", "U0FALLBACK")
        assert _resolve_target_user_id() == "U0FALLBACK"

    def test_yaml_malformed_falls_through(self, monkeypatch, tmp_path):
        """Broken YAML -- don't crash, just fall through."""
        from tigerharness.slack_bridge.notify import _resolve_target_user_id
        configs = tmp_path / "configs"
        configs.mkdir()
        (configs / "slack-bridge.yaml").write_text("[ not valid yaml")
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("SLACK_CEO_USER_ID", raising=False)
        monkeypatch.setenv("ALLOWED_SLACK_USER_IDS", "U0FALLBACK")
        assert _resolve_target_user_id() == "U0FALLBACK"

    def test_yaml_non_mapping_top_level_falls_through(
        self, monkeypatch, tmp_path,
    ):
        from tigerharness.slack_bridge.notify import _resolve_target_user_id
        configs = tmp_path / "configs"
        configs.mkdir()
        (configs / "slack-bridge.yaml").write_text("- a\n- list\n")
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("SLACK_CEO_USER_ID", raising=False)
        monkeypatch.setenv("ALLOWED_SLACK_USER_IDS", "U0FALLBACK")
        assert _resolve_target_user_id() == "U0FALLBACK"

    def test_yaml_allowed_ids_not_list_falls_through(
        self, monkeypatch, tmp_path,
    ):
        from tigerharness.slack_bridge.notify import _resolve_target_user_id
        configs = tmp_path / "configs"
        configs.mkdir()
        (configs / "slack-bridge.yaml").write_text("allowed_user_ids: U0ABC\n")
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("SLACK_CEO_USER_ID", raising=False)
        monkeypatch.setenv("ALLOWED_SLACK_USER_IDS", "U0FALLBACK")
        assert _resolve_target_user_id() == "U0FALLBACK"

    def test_missing_pyyaml_logs_debug_message(
        self, monkeypatch, tmp_path, caplog,
    ):
        """When pyyaml is missing, the yaml lookup silently falls
        through -- BUT logs at DEBUG with install instructions so a
        diagnostic session can find the trail."""
        import sys
        import logging
        from tigerharness.slack_bridge import notify as notify_mod
        from tigerharness.slack_bridge.notify import (
            _first_allowed_user_from_yaml,
        )
        configs = tmp_path / "configs"
        configs.mkdir()
        (configs / "slack-bridge.yaml").write_text(
            "allowed_user_ids:\n  - U0YAML\n"
        )
        # Reset the once-only sentinel so the test isn't affected by
        # previous tests in the same process.
        monkeypatch.setattr(notify_mod, "_PYYAML_MISSING_LOGGED", False)
        # Block `yaml` so the lazy import raises ImportError.
        monkeypatch.setitem(sys.modules, "yaml", None)
        with caplog.at_level(logging.DEBUG, logger="tigerharness.slack_bridge.notify"):
            result = _first_allowed_user_from_yaml(
                tmp_path / "configs" / "slack-bridge.yaml"
            )
        assert result is None
        # Diagnostic message must include install instructions so the
        # user can figure out what to do.
        joined = " ".join(rec.message for rec in caplog.records)
        assert "pyyaml" in joined.lower()
        assert "SLACK_ALLOWED_USER_IDS" in joined  # the way off the yaml

    def test_missing_pyyaml_logs_at_most_once(
        self, monkeypatch, tmp_path, caplog,
    ):
        """Long-running processes (e.g., detached agent jobs calling
        notify many times) shouldn't spam the same diagnostic. The
        module-level sentinel keeps logging to once per process."""
        import sys
        import logging
        from tigerharness.slack_bridge import notify as notify_mod
        from tigerharness.slack_bridge.notify import (
            _first_allowed_user_from_yaml,
        )
        configs = tmp_path / "configs"
        configs.mkdir()
        (configs / "slack-bridge.yaml").write_text(
            "allowed_user_ids:\n  - U0YAML\n"
        )
        monkeypatch.setattr(notify_mod, "_PYYAML_MISSING_LOGGED", False)
        monkeypatch.setitem(sys.modules, "yaml", None)
        path = tmp_path / "configs" / "slack-bridge.yaml"
        with caplog.at_level(logging.DEBUG, logger="tigerharness.slack_bridge.notify"):
            for _ in range(5):
                _first_allowed_user_from_yaml(path)
        pyyaml_msgs = [
            rec for rec in caplog.records if "pyyaml" in rec.message.lower()
        ]
        assert len(pyyaml_msgs) == 1, (
            f"expected 1 pyyaml-missing log over 5 calls, got {len(pyyaml_msgs)}"
        )


# ---------------------------------------------------------------------------
# --task routing: the wrong-thread fix (deferred_origin.json -> thread)
# ---------------------------------------------------------------------------

class TestResolveTaskOrigin:
    """resolve_task_origin reads (thread_ts, channel) from the task's
    deferred_origin.json; every failure mode falls back to ("", "")
    with a WARNING so the notify still lands in the operator DM."""

    def _journal(self, tmp_path, monkeypatch) -> Path:
        root = tmp_path / "journal"
        monkeypatch.setenv("TIGERHARNESS_JOURNAL_DIR", str(root))
        return root

    def _write_origin(self, root: Path, tray: str, task_id: str, data) -> Path:
        task_dir = root / tray / task_id
        task_dir.mkdir(parents=True)
        sidecar = task_dir / "deferred_origin.json"
        sidecar.write_text(
            data if isinstance(data, str) else json.dumps(data)
        )
        return sidecar

    def test_reads_thread_and_channel_from_active(self, tmp_path, monkeypatch):
        from tigerharness.slack_bridge.notify import resolve_task_origin
        root = self._journal(tmp_path, monkeypatch)
        self._write_origin(root, "active", "t-1", {
            "thread_ts": "1786460709.118669", "channel": "D0B4L5V7RFG",
        })
        assert resolve_task_origin("t-1") == (
            "1786460709.118669", "D0B4L5V7RFG"
        )

    @pytest.mark.parametrize("tray", ["done", "needs_input"])
    def test_searches_done_and_needs_input_trays(
        self, tmp_path, monkeypatch, tray
    ):
        from tigerharness.slack_bridge.notify import resolve_task_origin
        root = self._journal(tmp_path, monkeypatch)
        self._write_origin(root, tray, "t-2", {"thread_ts": "1.2"})
        assert resolve_task_origin("t-2") == ("1.2", "")

    def test_pre_channel_sidecar_yields_empty_channel(
        self, tmp_path, monkeypatch
    ):
        from tigerharness.slack_bridge.notify import resolve_task_origin
        root = self._journal(tmp_path, monkeypatch)
        self._write_origin(root, "active", "t-3", {"thread_ts": "9.9"})
        assert resolve_task_origin("t-3") == ("9.9", "")

    def test_missing_sidecar_falls_back_quietly(
        self, tmp_path, monkeypatch, caplog
    ):
        """No task since 0.7 has one, and every --kind message names its
        task: a warning on each would teach drives to ignore warnings."""
        import logging
        from tigerharness.slack_bridge.notify import resolve_task_origin
        self._journal(tmp_path, monkeypatch)
        with caplog.at_level(
            logging.DEBUG, logger="tigerharness.slack_bridge.notify"
        ):
            assert resolve_task_origin("ghost") == ("", "")
        said = [r for r in caplog.records
                if "no deferred_origin.json" in r.message]
        assert [r.levelno for r in said] == [logging.DEBUG]

    def test_corrupt_sidecar_warns_and_falls_back(
        self, tmp_path, monkeypatch, caplog
    ):
        import logging
        from tigerharness.slack_bridge.notify import resolve_task_origin
        root = self._journal(tmp_path, monkeypatch)
        self._write_origin(root, "active", "t-4", "{not json")
        with caplog.at_level(
            logging.WARNING, logger="tigerharness.slack_bridge.notify"
        ):
            assert resolve_task_origin("t-4") == ("", "")
        assert any("unreadable" in r.message for r in caplog.records)

    def test_no_thread_ts_warns_and_falls_back(
        self, tmp_path, monkeypatch, caplog
    ):
        import logging
        from tigerharness.slack_bridge.notify import resolve_task_origin
        root = self._journal(tmp_path, monkeypatch)
        self._write_origin(root, "active", "t-5", {"channel": "DONLY"})
        with caplog.at_level(
            logging.WARNING, logger="tigerharness.slack_bridge.notify"
        ):
            assert resolve_task_origin("t-5") == ("", "")
        assert any("no thread_ts" in r.message for r in caplog.records)

    def test_non_object_sidecar_falls_back(self, tmp_path, monkeypatch):
        from tigerharness.slack_bridge.notify import resolve_task_origin
        root = self._journal(tmp_path, monkeypatch)
        self._write_origin(root, "active", "t-6", "[1, 2]")
        assert resolve_task_origin("t-6") == ("", "")


class TestCliLog:
    """``--log``: routine news goes to the team's log channel, so that the
    Operator's DM holds only what they want to hear. What ``urlopen`` is
    given is checked, not which helper ran: the channel decides whose
    phone buzzes."""

    SENDS = [["text", "hi"], ["file", "--file", "chart.png"]]

    @pytest.fixture
    def slack(self, tmp_path, monkeypatch):
        """Every request a send makes, as (endpoint, payload)."""
        (tmp_path / "chart.png").write_bytes(b"PNG")
        (tmp_path / "configs").mkdir()
        monkeypatch.chdir(tmp_path)
        seen: list[tuple[str, dict]] = []

        def urlopen(req, timeout, context):
            body = req.data
            if req.full_url.endswith("/upload"):
                fields = {}
            elif body.startswith(b"{"):
                fields = json.loads(body)
            else:
                fields = {k: v[0] for k, v in parse_qs(body.decode()).items()}
            seen.append((req.full_url.rsplit("/", 1)[1], fields))
            resp = MagicMock(status=200)
            resp.__enter__.return_value = resp
            resp.read.return_value = json.dumps({
                "ok": True, "ts": "1.2", "channel": {"id": "D0DM"},
                "upload_url": "https://files.slack.com/upload",
                "file_id": "F1"}).encode()
            return resp
        monkeypatch.setattr(
            "tigerharness.slack_bridge.notify.urllib.request.urlopen", urlopen)
        return seen

    def _env(self, *lines: str) -> None:
        Path("configs/.env").write_text("\n".join(lines) + "\n")

    @staticmethod
    def _went_to(seen) -> str:
        endpoint, payload = seen[-1]
        return payload["channel" if endpoint == "chat.postMessage"
                       else "channel_id"]

    TOKEN, USER = "SLACK_BOT_TOKEN=xoxb-t", "SLACK_ALLOWED_USER_IDS=U0OP"
    CHANNEL = "SLACK_NOTIFY_CHANNEL=C0LOG"

    @pytest.mark.parametrize("argv", SENDS)
    def test_goes_to_the_log_channel(self, slack, argv, capsys):
        self._env(self.TOKEN, self.USER, self.CHANNEL)
        assert main([*argv, "--log"]) == 0
        assert self._went_to(slack) == "C0LOG"
        # No DM is opened, not even on the way to the file's upload.
        assert "conversations.open" not in [e for e, _ in slack]
        assert capsys.readouterr().out == "Sent to Slack.\n"

    @pytest.mark.parametrize("argv, dm", list(zip(SENDS, ("U0OP", "D0DM"))))
    def test_without_it_the_dm_as_before(self, slack, argv, dm):
        self._env(self.TOKEN, self.USER, self.CHANNEL)
        assert main(argv) == 0
        assert self._went_to(slack) == dm

    @pytest.mark.parametrize("argv, dm", list(zip(SENDS, ("U0OP", "D0DM"))))
    @pytest.mark.parametrize("line", [
        "# SLACK_NOTIFY_CHANNEL=C0LOG", "SLACK_NOTIFY_CHANNEL="])
    def test_a_team_with_no_log_channel_gets_the_dm(
        self, slack, argv, dm, line, caplog
    ):
        self._env(self.TOKEN, self.USER, line)
        with caplog.at_level("INFO"):
            assert main([*argv, "--log"]) == 0
        assert self._went_to(slack) == dm
        assert "no log channel (SLACK_NOTIFY_CHANNEL) is set" in caplog.text

    @pytest.mark.parametrize("argv", SENDS)
    @pytest.mark.parametrize("log", [[], ["--log"]])
    @pytest.mark.parametrize("source", ["init", "example"])
    def test_a_fresh_env_is_not_set_up(self, slack, argv, log, source,
                                       capsys):
        """A team that never set Slack up still has the example values:
        they mean "not set" (exit 2), never a token to send. Sent, Slack
        answers invalid_auth (exit 1), which reads as a typo in a real one.
        The files are the real ones, the channel line uncommented too."""
        from tigerharness.init import _ENV_TEMPLATE

        root = Path(__file__).resolve().parents[2]
        text = (_ENV_TEMPLATE if source == "init" else
                (root / "examples" / "env.example").read_text())
        Path("configs/.env").write_text(
            text.replace("# SLACK_NOTIFY_CHANNEL=", "SLACK_NOTIFY_CHANNEL="))
        assert main([*argv, *log]) == 2
        assert slack == []
        assert "or only the example ones" in capsys.readouterr().err

    def test_an_example_channel_is_no_log_channel(self, slack):
        self._env(self.TOKEN, self.USER, "SLACK_NOTIFY_CHANNEL=C0123ABCDEF")
        assert main(["text", "hi", "--log"]) == 0
        assert self._went_to(slack) == "U0OP"

    def test_an_example_id_left_in_front_is_skipped(self, slack):
        self._env(self.TOKEN, "SLACK_ALLOWED_USER_IDS=U0123ABCDEF, U0OP")
        assert main(["text", "hi"]) == 0
        assert self._went_to(slack) == "U0OP"

    def test_an_exported_example_value_is_not_set(self, monkeypatch):
        monkeypatch.setenv("SLACK_BOT_TOKEN", " xoxb-your-bot-token ")
        assert _resolve_env("SLACK_BOT_TOKEN", {"SLACK_BOT_TOKEN": "x"}) == ""

    def test_needs_no_user_id(self, slack):
        self._env(self.TOKEN, self.CHANNEL)
        assert main(["text", "hi", "--log"]) == 0
        assert self._went_to(slack) == "C0LOG"

    @pytest.mark.parametrize("argv", SENDS)
    def test_no_token(self, slack, argv, capsys, caplog):
        """It names what is missing, not the log channel."""
        self._env(self.USER, self.CHANNEL)
        with caplog.at_level("INFO"):
            assert main([*argv, "--log"]) == 2
        assert "slack creds not configured" in capsys.readouterr().err
        assert "SLACK_BOT_TOKEN not set" in caplog.text
        assert "log channel" not in caplog.text and slack == []

    def test_can_reply_in_a_thread(self, slack):
        self._env(self.TOKEN, self.USER, self.CHANNEL)
        assert main(["text", "hi", "--log", "--thread", "7.7"]) == 0
        assert slack == [("chat.postMessage", {
            "channel": "C0LOG", "text": "hi", "thread_ts": "7.7"})]

    def test_beats_a_tasks_own_thread(self, slack):
        self._env(self.TOKEN, self.USER, self.CHANNEL)
        with patch("tigerharness.slack_bridge.notify.resolve_task_origin"
                   ) as resolver:
            assert main(["text", "hi", "--log", "--task", "t1"]) == 0
        resolver.assert_not_called()
        assert slack == [("chat.postMessage",
                          {"channel": "C0LOG", "text": "hi"})]

    @pytest.mark.parametrize("argv", SENDS)
    def test_not_with_a_channel_of_its_own(self, slack, argv, capsys):
        self._env(self.TOKEN, self.USER, self.CHANNEL)
        with pytest.raises(SystemExit) as exc:
            main([*argv, "--log", "--channel", "C0OPS"])
        assert exc.value.code == 2 and slack == []
        assert "not allowed with argument" in capsys.readouterr().err


class TestCliTaskRouting:
    """The CLI half: --task threads text/file sends into the recorded
    origin; explicit --thread / --channel always win."""

    def _origin(self, tmp_path, monkeypatch):
        root = tmp_path / "journal"
        monkeypatch.setenv("TIGERHARNESS_JOURNAL_DIR", str(root))
        task_dir = root / "active" / "t-live"
        task_dir.mkdir(parents=True)
        (task_dir / "deferred_origin.json").write_text(json.dumps({
            "thread_ts": "1786460709.118669", "channel": "D0B4L5V7RFG",
        }))

    def _mock_notifier(self):
        n = MagicMock()
        n.dm_text.return_value = True
        n.dm_file.return_value = True
        return n

    def test_text_task_routes_to_origin(self, tmp_path, monkeypatch):
        self._origin(tmp_path, monkeypatch)
        n = self._mock_notifier()
        with patch.object(SlackNotifier, "try_load", return_value=n):
            assert main(["text", "done!", "--task", "t-live"]) == 0
        n.dm_text.assert_called_once_with(
            "done!", channel="D0B4L5V7RFG",
            thread_ts="1786460709.118669",
        )

    def test_explicit_thread_overrides_task(self, tmp_path, monkeypatch):
        self._origin(tmp_path, monkeypatch)
        n = self._mock_notifier()
        with patch.object(SlackNotifier, "try_load", return_value=n), patch(
            "tigerharness.slack_bridge.notify.resolve_task_origin"
        ) as resolver:
            assert main([
                "text", "hi", "--task", "t-live", "--thread", "42.42",
            ]) == 0
        resolver.assert_not_called()
        n.dm_text.assert_called_once_with(
            "hi", channel=None, thread_ts="42.42",
        )

    def test_explicit_channel_kept_thread_from_task(
        self, tmp_path, monkeypatch
    ):
        self._origin(tmp_path, monkeypatch)
        n = self._mock_notifier()
        with patch.object(SlackNotifier, "try_load", return_value=n):
            assert main([
                "text", "hi", "--task", "t-live", "--channel", "COVERRIDE",
            ]) == 0
        n.dm_text.assert_called_once_with(
            "hi", channel="COVERRIDE", thread_ts="1786460709.118669",
        )

    def test_task_without_origin_falls_back_to_dm(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv(
            "TIGERHARNESS_JOURNAL_DIR", str(tmp_path / "journal")
        )
        n = self._mock_notifier()
        with patch.object(SlackNotifier, "try_load", return_value=n):
            assert main(["text", "hi", "--task", "ghost"]) == 0
        n.dm_text.assert_called_once_with(
            "hi", channel=None, thread_ts=None,
        )

    def test_file_task_routes_to_origin(self, tmp_path, monkeypatch):
        self._origin(tmp_path, monkeypatch)
        f = tmp_path / "chart.png"
        f.write_bytes(b"PNG")
        n = self._mock_notifier()
        with patch.object(SlackNotifier, "try_load", return_value=n):
            assert main([
                "file", "--file", str(f), "--comment", "cap",
                "--task", "t-live",
            ]) == 0
        n.dm_file.assert_called_once_with(
            str(f), caption="cap", channel="D0B4L5V7RFG",
            thread_ts="1786460709.118669",
        )

    def test_file_explicit_channel_and_thread(self, tmp_path, monkeypatch):
        f = tmp_path / "chart.png"
        f.write_bytes(b"PNG")
        n = self._mock_notifier()
        with patch.object(SlackNotifier, "try_load", return_value=n):
            assert main([
                "file", "--file", str(f),
                "--channel", "CX", "--thread", "7.7",
            ]) == 0
        n.dm_file.assert_called_once_with(
            str(f), caption="", channel="CX", thread_ts="7.7",
        )
