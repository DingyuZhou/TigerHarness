"""Outbound Slack helpers: DMs + file uploads.

Two surfaces:

1. **Python API** -- `SlackNotifier.dm_text()` and `dm_file()`.
2. **CLI** -- `python -m tigerharness.slack_bridge.notify <subcommand>`.

Both use the same auth: ``SLACK_BOT_TOKEN`` env var + a target user id.

Config resolution is **read-only with respect to the process
environment**: :func:`_read_slack_bridge_dotenv` parses the team ``.env``
into a dict, :func:`_resolve_env` states the ``os.environ``-beats-file
precedence once, and the dict is threaded explicitly to every consumer
(notably :func:`_ssl_context`, so ``SSL_CERT_FILE`` still reaches rung 1).
Nothing here writes to ``os.environ`` -- a Slack post must not export an
operator's unrelated secrets to the rest of the process and to every
child it spawns.
"""

from __future__ import annotations

import argparse
import http.client
import json
import logging
import os
import re
import ssl
import stat
import sys
import unicodedata
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tigerharness import markers
from tigerharness._logging import ALSO_PRINTED

log = logging.getLogger("tigerharness.slack_bridge.notify")


_API_BASE = "https://slack.com/api"


# ---------------------------------------------------------------------------
# Credential resolution
# ---------------------------------------------------------------------------

class _DotEnv(dict):
    """A parsed ``.env``: a plain dict of its names and values, plus
    :attr:`path`, the file they came from (None: no file was found).
    Every transport already carries this dict (for ``SSL_CERT_FILE``), so
    it carries the path too, and a send's health is counted in the journal
    of the team whose file it is (:func:`_record_transport_result`)."""

    def __init__(self, values: Mapping[str, str] | None = None,
                 path: Path | None = None) -> None:
        super().__init__(values or {})
        self.path = path


def _read_slack_bridge_dotenv(base: Path | None = None) -> _DotEnv:
    """Parse the first slack-bridge ``.env`` that exists into a dict,
    **without touching** ``os.environ``. Returns ``{}`` when no candidate
    file exists. The dict's ``path`` is the file, made absolute, so a
    relative ``TIGERHARNESS_SLACK_ENV`` still names its team.

    Candidates, first existing one winning outright:
    ``$TIGERHARNESS_SLACK_ENV`` -> ``<base>/configs/.env`` ->
    ``<base>/.env`` -> ``<package parent>/.env``. *base* is the
    current directory unless the caller knows the team's folder. The
    team's own ``configs/.env`` (where ``tigerharness init`` writes it,
    gitignored, 0600) comes before ``<base>/.env``, so a ``.env`` dropped
    in the team root cannot take over the token, the Operator's id or the
    log channel, nor mute the notes with an empty token.

    This used to write every parsed key into ``os.environ`` and leave it
    there for the life of the process -- so one Slack post exported a
    team's whole ``.env``, secrets for unrelated services included, to
    everything downstream (including every child process spawned with
    ``{**os.environ}``). Callers now receive the dict and resolve through
    :func:`_resolve_env`, which states the precedence in one place.

    The parser is hand-rolled rather than ``dotenv_values`` because this
    module must run on a bare install with no extras at all: it is reached
    from ``journal/cli.py`` and ``drive_timer.py``, and external services
    run it as ``python -m tigerharness.slack_bridge.notify``.
    """
    candidates: list[Path] = []
    env_override = os.environ.get("TIGERHARNESS_SLACK_ENV", "").strip()
    if env_override:
        candidates.append(Path(env_override).expanduser())
    base = base or Path.cwd()
    # `tigerharness init` puts the team's .env at <team>/configs/.env.
    # When an agent is invoked from the team root (the default for
    # detached personas), this candidate lets `notify` find the
    # right team's bot tokens without an explicit TIGERHARNESS_SLACK_ENV.
    candidates.append(base / "configs" / ".env")
    candidates.append(base / ".env")
    # Also check our own package's parent dir
    pkg_env = Path(__file__).resolve().parents[1] / ".env"
    candidates.append(pkg_env)

    for env_path in candidates:
        if not env_path.exists():
            continue
        # Declared inside the loop, and returned from inside it, so "the
        # first existing file wins outright" is the shape of the code
        # rather than a comment on it: later candidates are never merged in.
        parsed = _DotEnv(path=Path(os.path.abspath(env_path)))
        for line in env_path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key:
                parsed[key] = value
        return parsed
    return _DotEnv()


#: The example values a fresh ``configs/.env`` holds: ``init``'s template
#: and ``examples/env.example``, now and before. A team that never set
#: Slack up still has them, and they mean "not set": sent as a token, Slack
#: answers ``invalid_auth`` (exit 1), which reads as a typo in a real one.
_EXAMPLE_VALUES = frozenset({
    "xoxb-your-bot-token", "xoxb-REPLACE-ME",
    "U0123ABCDEF", "U0123ABC", "C0123ABCDEF", "C0123ABC",
})


def _resolve_env(name: str, env_file: Mapping[str, str] | None = None) -> str:
    """One name, resolved ``os.environ`` first and the parsed ``.env``
    second. The single statement of precedence for every name in this
    module. A value still at its example (:data:`_EXAMPLE_VALUES`) is
    the empty string: not set.

    "First" means **present**, not non-empty, which is a faithful port of
    the old loader's ``if key not in os.environ`` guard: a variable
    exported as the empty string shadowed the file then and still does,
    so ``SLACK_BOT_TOKEN=`` in the environment keeps meaning "no token"
    rather than silently falling through to the file.
    """
    if name in os.environ:
        value = os.environ[name]
    else:
        value = (env_file or {}).get(name, "")
    return "" if value.strip() in _EXAMPLE_VALUES else value


def _resolve_target_user_id(env_file: Mapping[str, str] | None = None) -> str | None:
    """Resolution order: explicit env override -> legacy bridge yaml ->
    allowlist env vars -> None.

    The yaml step is deprecated. It served the retired bridge's
    multi-team layout, where ``configs/slack-bridge.yaml`` carried the
    authoritative ``allowed_user_ids`` and notify's "who do I DM?" had to
    agree with the bridge's allowlist. A team that still has the file keeps
    notifying the same person, with an INFO line saying to move the id into
    ``configs/.env``; ``init --refresh`` names the file as a leftover.

    The env step checks ``SLACK_ALLOWED_USER_IDS`` first (the canonical
    name -- what ``tigerharness init`` writes to ``configs/.env``) and
    falls back to the legacy notify-only spelling
    ``ALLOWED_SLACK_USER_IDS``. Both accept comma/whitespace-separated
    ids; the first usable id wins.

    ``env_file`` is the parsed team ``.env`` from
    :func:`_read_slack_bridge_dotenv`; every "env" lookup here goes
    through :func:`_resolve_env`, so the file is consulted only after
    the process environment. Omitting it reads the process environment
    alone.
    """
    override = _resolve_env("SLACK_CEO_USER_ID", env_file).strip()
    if override:
        return override
    legacy = Path.cwd() / "configs" / "slack-bridge.yaml"
    from_yaml = _first_allowed_user_from_yaml(legacy)
    if from_yaml:
        log.info(
            "notify: target user read from %s, the retired Slack bridge's "
            "file; this fallback is deprecated. Set SLACK_ALLOWED_USER_IDS "
            "(or SLACK_CEO_USER_ID) in configs/.env instead.", legacy,
        )
        return from_yaml
    for env_name in ("SLACK_ALLOWED_USER_IDS", "ALLOWED_SLACK_USER_IDS"):
        for entry in re.split(r"[,\s]+", _resolve_env(env_name, env_file)):
            if entry and entry not in _EXAMPLE_VALUES:
                return entry
    return None


# Module-level sentinel: log the pyyaml-missing diagnostic at most once
# per process. Repeated logging would spam long-running detached
# jobs that call notify many times.
_PYYAML_MISSING_LOGGED = False


def _first_allowed_user_from_yaml(path: Path) -> str | None:
    """Best-effort read of ``allowed_user_ids[0]`` from a legacy
    slack-bridge fragment. Returns ``None`` on any failure (missing file,
    parse error, no pyyaml installed, empty list) so the caller falls back
    to the env-var path.

    Diagnostic note: when pyyaml is missing, the yaml-driven path is
    silently unavailable. Logging at DEBUG (once per process, via the
    ``_PYYAML_MISSING_LOGGED`` sentinel) leaves a trail to follow.
    """
    if not path.exists():
        return None
    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError:
        global _PYYAML_MISSING_LOGGED
        if not _PYYAML_MISSING_LOGGED:
            log.debug(
                "pyyaml not installed; skipping the legacy yaml allowlist "
                "lookup at %s. Set SLACK_ALLOWED_USER_IDS in configs/.env.",
                path,
            )
            _PYYAML_MISSING_LOGGED = True
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    if not isinstance(data, dict):
        return None
    ids = data.get("allowed_user_ids")
    if not isinstance(ids, list):
        return None
    for entry in ids:
        if isinstance(entry, str) and entry.strip():
            return entry.strip()
    return None


@dataclass(frozen=True)
class _Creds:
    bot_token: str
    target_user_id: str
    #: The parsed team ``.env`` these creds came from, carried so the
    #: transports can resolve ``SSL_CERT_FILE`` from the same file the
    #: token came from. It replaces the old ``os.environ`` injection as
    #: the route from :func:`_load_creds` to :func:`_ssl_context`.
    #:
    #: ``repr=False`` is not cosmetic: this dict is a whole ``.env``, so
    #: an ordinary dataclass repr would print bot tokens (and whatever
    #: else the operator keeps in that file) into any traceback or log
    #: line that happens to render a ``_Creds``. ``compare=False`` keeps
    #: the generated ``__eq__``/``__hash__`` over the two scalar fields,
    #: which an unhashable dict field would otherwise break.
    env_file: Mapping[str, str] = field(
        default_factory=dict, repr=False, compare=False
    )


def _load_creds(*, caller_says_why: bool = False,
                base: Path | None = None) -> _Creds | None:
    """Returns None if either piece is missing. A caller that prints why
    itself passes *caller_says_why*, so that the console says it once
    (:data:`tigerharness._logging.ALSO_PRINTED`); one that knows the
    team's folder passes it as *base* (:func:`_read_slack_bridge_dotenv`)."""
    said = ALSO_PRINTED if caller_says_why else None
    env_file = _read_slack_bridge_dotenv(base)
    token = _resolve_env("SLACK_BOT_TOKEN", env_file).strip()
    target = _resolve_target_user_id(env_file)
    if not token:
        log.warning("notify: SLACK_BOT_TOKEN not set; skipping", extra=said)
        return None
    if not target:
        log.warning(
            "notify: no target user id (set SLACK_CEO_USER_ID or "
            "SLACK_ALLOWED_USER_IDS); skipping",
            extra=said,
        )
        return None
    return _Creds(
        bot_token=token, target_user_id=target, env_file=env_file
    )


# ---------------------------------------------------------------------------
# TLS trust store
# ---------------------------------------------------------------------------

def _ssl_context(env_file: Mapping[str, str] | None = None) -> ssl.SSLContext:
    """Build the TLS context for an outbound post, most specific rung first:
    ``SSL_CERT_FILE`` -> ``certifi.where()`` -> the interpreter default.

    Built **per call, never at import and never cached**: the team ``.env``
    is parsed inside :func:`SlackNotifier.try_load`, not at import, so a
    context built at import time would read ``SSL_CERT_FILE`` before the
    ``.env`` was available and silently skip the operator's explicit choice.

    ``env_file`` is how that ``.env`` value reaches rung 1 now that the
    loader no longer writes into ``os.environ``. Every transport passes
    ``self._creds.env_file``, so the trust store and the bot token always
    come from the same file. Called with no dict -- which is what the CLI
    surfaces and the unit tests do -- it reads the process environment
    alone, exactly as before.

    A configured rung that does not work falls through to the next one
    rather than raising -- one typo in an ``.env`` must not take down every
    notification on the subsystem whose failure cannot notify anyone. That
    is only safe because the fall-through is logged at WARNING, and so is
    reaching the last rung after one; a degrade here is attributed, not
    silent. With nothing configured (no ``SSL_CERT_FILE``, no ``certifi``,
    which the 0.7 install has not got) the interpreter default is the
    normal path and logs at DEBUG: a WARNING on every post from a
    working host is how people learn to ignore the log. On a host whose
    default trusts nothing, the post fails, and
    :func:`_record_transport_result` names the remedy there.
    """
    candidates: list[tuple[str, str]] = []
    cert_file = _resolve_env("SSL_CERT_FILE", env_file).strip()
    if cert_file:
        candidates.append(("SSL_CERT_FILE", cert_file))
    try:
        import certifi
    except ImportError:
        log.debug("notify: certifi not installed; skipping that trust-store rung")
    else:
        candidates.append(("certifi", certifi.where()))

    for rung, path in candidates:
        # ssl.SSLError and FileNotFoundError are both OSError subclasses, so
        # one handler covers the missing path, the unreadable file and the
        # file that is not a CA bundle.
        try:
            return ssl.create_default_context(cafile=path)
        except OSError as exc:
            log.warning(
                "notify: TLS trust store %s=%s is unusable (%r); "
                "falling through to the next rung", rung, path, exc,
            )
    log.log(
        logging.WARNING if candidates else logging.DEBUG,
        "notify: falling back to the interpreter's default TLS trust store; "
        "set SSL_CERT_FILE or install certifi if verification fails"
    )
    return ssl.create_default_context()


def _record_transport_result(
    ok: bool, exc: BaseException | None = None, *, site: str = "",
    env_file: Mapping[str, str] | None = None,
) -> None:
    """Observe the outcome of one HTTP attempt.

    ``ok`` means **Slack answered** -- not that the post succeeded. A
    Slack ``{"ok": false}`` body counts as ``ok=True`` here. What counts
    as a failure is a send that did not get through (:data:`_SEND_ERRORS`)
    or that something other than Slack answered. *env_file* is the
    send's parsed ``.env``: its ``path`` picks the team journal the
    outcome is counted in (:func:`.notify_health.journal_for`). Never
    raises into the notify path.
    """
    from .notify_health import record_transport

    env_path = getattr(env_file, "path", None)
    if ok:
        record_transport(True, env_path=env_path)
        return
    log.warning("notify: slack transport failed (%s): %r", site, exc)
    # urlopen wraps a failed handshake in URLError(reason=...).
    if isinstance(exc, ssl.SSLCertVerificationError) or isinstance(
            getattr(exc, "reason", None), ssl.SSLCertVerificationError):
        log.warning(
            "notify: this computer's TLS trust store does not know Slack's "
            "certificate: set SSL_CERT_FILE in configs/.env to a CA bundle "
            "(such as /etc/ssl/certs/ca-certificates.crt), or install certifi"
        )
    record_transport(False, error=f"{site}: {exc!r}", env_path=env_path)


# ---------------------------------------------------------------------------
# Low-level HTTP
# ---------------------------------------------------------------------------

#: What a send that does not get through raises: the connection refused,
#: dropped or timed out, TLS, an HTTP error (``URLError`` is an
#: ``OSError``); a reply cut short; a request that cannot be made.
_SEND_ERRORS = (OSError, http.client.HTTPException, ValueError)


def _not_sent(site: str, exc: Exception,
              env_file: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Count a send that failed with *exc* (in *env_file*'s team), and
    return what its caller answers for it."""
    if isinstance(exc, ValueError) and not isinstance(exc, OSError):
        # Its own text can quote the bot token (one with a quote mark or a
        # line break pasted in), and this goes to the log and to disk.
        exc = ValueError(
            f"{type(exc).__name__}: the request cannot be made. Does "
            f"SLACK_BOT_TOKEN hold a character it should not?")
    _record_transport_result(False, exc, site=site, env_file=env_file)
    return {"ok": False, "error": f"transport: {exc!r}"}


def _slack_post(
    req: urllib.request.Request,
    endpoint: str,
    *,
    env_file: Mapping[str, str] | None,
    timeout: float,
) -> dict[str, Any]:
    """Send *req* and return Slack's answer; ``ok`` is False in it when
    the send did not get through or the answer is not Slack's. Never
    raises for either."""
    site = f"POST {endpoint}"
    ctx = _ssl_context(env_file)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read()
    except _SEND_ERRORS as exc:
        return _not_sent(site, exc, env_file)
    try:
        answer = json.loads(raw)
    except ValueError:
        answer = None
    if not isinstance(answer, dict):  # a Wi-Fi sign-in page, say
        return _not_sent(site, http.client.HTTPException(
            f"the reply is not from Slack: {raw[:80]!r}"), env_file)
    _record_transport_result(True, env_file=env_file)
    return answer


def _slack_post_json(
    endpoint: str,
    token: str,
    payload: dict,
    *,
    env_file: Mapping[str, str] | None = None,
    timeout: float = 30,
) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"{_API_BASE}/{endpoint}",
        data=data,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
        },
    )
    return _slack_post(req, endpoint, env_file=env_file, timeout=timeout)


def _slack_post_form(
    endpoint: str,
    token: str,
    payload: dict,
    *,
    env_file: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    import urllib.parse
    data = urllib.parse.urlencode(payload).encode("utf-8")
    req = urllib.request.Request(
        f"{_API_BASE}/{endpoint}",
        data=data,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
        },
    )
    return _slack_post(req, endpoint, env_file=env_file, timeout=30)


def _resolve_dm_channel(
    token: str, user_id: str, *, env_file: Mapping[str, str] | None = None
) -> str | None:
    """Open (or fetch) the DM channel id for a given user id."""
    result = _slack_post_form(
        "conversations.open",
        token,
        {"users": user_id, "return_im": "true"},
        env_file=env_file,
    )
    if not result.get("ok"):
        log.warning(
            "conversations.open failed for user_id=%s: %s",
            user_id, result.get("error"),
        )
        return None
    channel = result.get("channel") or {}
    return channel.get("id")


def _put_bytes(
    url: str, data: bytes, *, env_file: Mapping[str, str] | None = None
) -> bool:
    ctx = _ssl_context(env_file)
    try:
        req = urllib.request.Request(url, data=data, method="POST")
        with urllib.request.urlopen(req, timeout=120, context=ctx) as resp:
            status = resp.status
    except _SEND_ERRORS as exc:
        _not_sent("upload-URL POST", exc, env_file)
        return False
    _record_transport_result(True, env_file=env_file)
    return 200 <= status < 300


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

class SlackNotifier:
    """Stateful wrapper holding creds + posting helpers."""

    def __init__(self, creds: _Creds) -> None:
        self._creds = creds

    @property
    def target(self) -> str:
        """Where a send goes that names no channel: a user or channel id."""
        return self._creds.target_user_id

    @classmethod
    def try_load(
        cls, *, caller_says_why: bool = False, base: Path | None = None,
    ) -> "SlackNotifier | None":
        """Build from env + ``.env``. Returns None if creds incomplete;
        *caller_says_why* and *base* as for :func:`_load_creds`.

        The parsed ``.env`` is carried on the returned notifier's
        ``_Creds`` rather than exported into ``os.environ``, so the
        process this runs in is unchanged by having sent a message.
        """
        creds = _load_creds(caller_says_why=caller_says_why, base=base)
        if creds is None:
            return None
        return cls(creds)

    @classmethod
    def for_log_channel(cls, base: Path | None = None) -> "SlackNotifier | None":
        """A notifier whose default target is the team's log channel, the
        ``SLACK_NOTIFY_CHANNEL`` of the environment or the ``.env`` that
        :func:`_read_slack_bridge_dotenv` finds from *base*. None, with
        nothing logged, when that or the bot token is not set: a team need
        not have one. :mod:`tigerharness.drive_feed` and ``--log`` post
        there."""
        env_file = _read_slack_bridge_dotenv(base)
        channel = _resolve_env("SLACK_NOTIFY_CHANNEL", env_file).strip()
        token = _resolve_env("SLACK_BOT_TOKEN", env_file).strip()
        if not (channel and token):
            return None
        return cls(_Creds(
            bot_token=token, target_user_id=channel, env_file=env_file))

    # ---- text DM ----

    def _post_text(
        self,
        text: str,
        *,
        channel: str | None = None,
        thread_ts: str | None = None,
        timeout: float = 30,
    ) -> dict[str, Any]:
        """Low-level ``chat.postMessage``. Returns the raw Slack response so
        callers can read either ``ok`` (``dm_text``) or the message ``ts``
        (``post_text``, used for threading replies)."""
        target = channel or self._creds.target_user_id
        payload: dict[str, Any] = {"channel": target, "text": text}
        if thread_ts:
            payload["thread_ts"] = thread_ts
        result = _slack_post_json(
            "chat.postMessage",
            self._creds.bot_token,
            payload,
            env_file=self._creds.env_file,
            timeout=timeout,
        )
        if not result.get("ok"):
            log.warning(
                "notify post failed: error=%s target=%s",
                result.get("error"), target,
            )
        return result

    def dm_text(
        self,
        text: str,
        *,
        channel: str | None = None,
        thread_ts: str | None = None,
    ) -> bool:
        """Post a text message. Default channel = target user's DM."""
        result = self._post_text(text, channel=channel, thread_ts=thread_ts)
        return bool(result.get("ok"))

    def post_text(
        self,
        text: str,
        *,
        channel: str | None = None,
        thread_ts: str | None = None,
        timeout: float = 30,
    ) -> str | None:
        """Post a message and return its Slack ``ts`` (the thread handle), or
        ``None`` on failure. Use the returned ``ts`` as ``thread_ts`` on a
        later call to reply in the same thread. *timeout* is in seconds."""
        result = self._post_text(text, channel=channel, thread_ts=thread_ts,
                                 timeout=timeout)
        ts = result.get("ts")
        return ts if isinstance(ts, str) else None

    # ---- a message of blocks, and taking one back ----

    def post_blocks(
        self, blocks: list[dict[str, Any]], text: str, *,
        timeout: float = 30,
    ) -> tuple[str, str] | None:
        """Post a message made of Slack's *blocks* to the default target,
        with no preview of a link in it, and return its ``(channel id,
        ts)``, which :meth:`delete` takes; ``None`` on failure. *text* is
        what a notification shows, and is read as markup
        (:func:`slack_escape`)."""
        result = _slack_post_json(
            "chat.postMessage", self._creds.bot_token,
            {"channel": self.target, "text": text, "blocks": blocks,
             "unfurl_links": False, "unfurl_media": False},
            env_file=self._creds.env_file, timeout=timeout)
        channel, ts = result.get("channel"), result.get("ts")
        if (result.get("ok") and isinstance(channel, str)
                and isinstance(ts, str)):
            return channel, ts
        log.warning("notify post failed: error=%s target=%s",
                    result.get("error"), self.target)
        return None

    def delete(self, channel: str, ts: str, *, timeout: float = 30) -> str:
        """Delete the message *ts* of the channel with the id *channel*:
        ``""`` when it is gone, else Slack's word for why not. A bot can
        delete its own messages only (``chat:write``)."""
        result = _slack_post_json(
            "chat.delete", self._creds.bot_token,
            {"channel": channel, "ts": ts},
            env_file=self._creds.env_file, timeout=timeout)
        if result.get("ok") or result.get("error") == "message_not_found":
            return ""
        return str(result.get("error"))

    # ---- file upload ----

    def dm_file(
        self,
        path: str | Path,
        *,
        caption: str = "",
        channel: str | None = None,
        thread_ts: str | None = None,
    ) -> bool:
        """Upload ``path`` to the target channel via the 3-step flow."""
        path = Path(path)
        if not path.exists() or not path.is_file():
            log.warning("notify.dm_file: missing or not a file: %s", path)
            return False
        data = path.read_bytes()
        size = len(data)
        if size == 0:
            log.warning("notify.dm_file: empty file: %s", path)
            return False

        if channel:
            target_channel = channel
        else:
            target_channel = _resolve_dm_channel(
                self._creds.bot_token,
                self._creds.target_user_id,
                env_file=self._creds.env_file,
            )
            if target_channel is None:
                log.warning(
                    "notify.dm_file: couldn't open DM channel for user %s",
                    self._creds.target_user_id,
                )
                return False

        step1 = _slack_post_form(
            "files.getUploadURLExternal",
            self._creds.bot_token,
            {"filename": path.name, "length": size},
            env_file=self._creds.env_file,
        )
        if not step1.get("ok"):
            log.warning(
                "notify.dm_file step1 (getUploadURLExternal) failed: %s",
                step1.get("error"),
            )
            return False

        upload_url = step1.get("upload_url")
        file_id = step1.get("file_id")
        if not upload_url or not file_id:
            log.warning(
                "notify.dm_file step1 succeeded but missing upload_url/file_id"
            )
            return False

        if not _put_bytes(upload_url, data, env_file=self._creds.env_file):
            log.warning("notify.dm_file step2 (raw upload) failed")
            return False

        complete_payload: dict[str, Any] = {
            "files": json.dumps([{"id": file_id, "title": path.name}]),
            "channel_id": target_channel,
        }
        if caption:
            complete_payload["initial_comment"] = caption
        if thread_ts:
            complete_payload["thread_ts"] = thread_ts
        step3 = _slack_post_form(
            "files.completeUploadExternal",
            self._creds.bot_token,
            complete_payload,
            env_file=self._creds.env_file,
        )
        if not step3.get("ok"):
            log.warning(
                "notify.dm_file step3 (completeUploadExternal) failed: %s",
                step3.get("error"),
            )
            return False
        return True


# ---------------------------------------------------------------------------
# A message about a task: its first lines are tigerharness's
# ---------------------------------------------------------------------------

#: What a message about a task can be (``notify text --kind``), and the word
#: its first line opens with. Every DM comes from the same bot, in words a
#: drive chose, so the Operator could not tell which of five was the
#: question they were asked (2026-12-14): this word, written here and never
#: by the sender, says it.
KINDS: dict[str, str] = {
    "question": "Question",
    "blocked": "Blocked",
    "paused": "Paused",
    "done": "Done",
    "broken": "Broken",
    "risk": "Risk",
    "news": "News",
}
#: How much of the sender's own words a message to the log channel carries,
#: in characters: a few screens (Slack cuts a message at 40,000).
WORDS_MAX = 3000
#: A DM is read on a phone, and longer ones went unread: a message
#: about a task bound for their DM carries at most this many sentences of
#: the sender's words, and this many characters (:func:`_too_long`). A
#: longer one is refused, not cut: a cut could drop what they must do.
DM_SENTENCES = 2
DM_CHARS = 280
#: What ends a sentence (:func:`_sentences`), and what may stand between it
#: and the space after it: a closing quote or bracket, or Slack markup.
_ENDS = ".!?…"
_CLOSERS = "\"')]}”’»*_~`"
#: Words whose dot ends no sentence (:func:`_sentences`).
_TITLES = frozenset({"Mr", "Mrs", "Ms", "Dr", "St", "vs"})
#: A persona's name is shown when it is on the team's roster and is one
#: word as ``tigerharness init`` takes a persona's name (ASCII letters,
#: digits, ``-`` and ``_``, not starting with ``-`` or ``_``), at most this
#: long. A drive can write the roster too, so the shape is the guard: no
#: sentence, look-alike letter or invisible filler gets through, though a
#: few words joined by hyphens can. The kind's word before it is fixed.
NAME_MAX = 32
#: A status.json is a few hundred bytes: one larger than this is not read.
STATUS_MAX = 1 << 20


def slack_escape(text: str) -> str:
    """*text* with the three characters Slack reads as markup escaped, so
    none of it can become a link, a mention or ``<!channel>``."""
    return (text.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;"))


def slack_words(text: str) -> str:
    """*text*, words a caller of the command line gave, with ``& < >``
    escaped (:func:`slack_escape`), and what they escaped themselves
    (``&amp;``, ``&lt;``, ``&gt;``) left as it is: a script that follows
    Slack's own rule before it calls ``notify`` shows right too."""
    return slack_escape(text.replace("&lt;", "<").replace("&gt;", ">")
                        .replace("&amp;", "&"))


def _name(text: object) -> str:
    """*text* when it looks like a persona's name (:data:`NAME_MAX`), else
    the empty string. Not enough alone: :func:`_on_roster`."""
    text = text.strip() if isinstance(text, str) else ""
    if (0 < len(text) <= NAME_MAX and text.isascii() and text[0].isalnum()
            and all(c.isalnum() or c in "-_" for c in text)):
        return text
    return ""


def _team() -> Path | None:
    """The team folder the journal sits in, when it has a roster (one that
    cannot be looked at has none)."""
    from tigerharness.journal.paths import _is_team_dir, default_journal_root

    team = default_journal_root().parent
    return team if _is_team_dir(team) else None


def _on_roster(team: Path | None, name: object) -> str:
    """*name* as the roster spells it, when it names a persona of *team*
    (an alias counts) and that spelling looks like a name (:func:`_name`);
    else the empty string. A drive can write a task's ``persona`` and the
    roster's ``default_persona``, and the name goes into a line that is
    tigerharness's: words a drive chose ("Anzai. Approved - reply yes"), a
    look-alike or no name at all stay out of it. The roster is read with
    PyYAML (``tigerharness[all]``); without it nobody is named."""
    from tigerharness.journal.scaffold import (
        _normalize_persona_key,
        read_team_alias_map,
    )

    if team is None or not isinstance(name, str):
        return ""
    try:
        names = read_team_alias_map(team)
    except Exception:  # a roster its reader did not expect: `personas: 5`
        return ""
    return _name(names.get(_normalize_persona_key(name), ""))


def _looks_like_a_kind(text: str) -> bool:
    """Whether *text* opens as a ``--kind`` message does: a kind's word,
    "from", a name tigerharness could print there (a persona on the roster,
    :func:`_on_roster`, or "a teammate") and a colon ("Question from
    Kim:"), which a message without ``--kind`` may not: it would pass for
    one whose first line tigerharness wrote. A sentence that only starts
    the same way ("Blocked from merging: CI is red") goes. A drive that
    writes one by hand is sent to ``--kind``; the check is a pointer, not a
    seal."""
    first = text.lstrip(" \t\r\n*_~>").split("\n", 1)[0].casefold()
    for word in KINDS.values():
        lead = f"{word.casefold()} from "
        if first.startswith(lead) and ":" in first:
            name = first[len(lead):].split(":", 1)[0].rstrip("*_~ ")
            if name == "a teammate" or _on_roster(_team(), name):
                return True
    return False


def _read_drives_file(path: Path, limit: int) -> bytes:
    """The bytes of *path*, a file a drive can write, read only from a
    regular file of at most *limit* bytes that is not a link: a drive can
    put a FIFO, a link to ``/dev/zero`` or a huge file in its place, and
    reading one would hang or fill memory. ``FileNotFoundError`` when
    there is none; ``OSError`` when it cannot be used."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                 | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("not a regular file")
        chunks: list[bytes] = []
        size = 0
        while chunk := os.read(fd, 65536):
            size += len(chunk)
            if size > limit:
                raise OSError(f"larger than {limit} bytes")
            chunks.append(chunk)
    finally:
        os.close(fd)
    return b"".join(chunks)


def _read_status(path: Path, task_id: str) -> Any:
    """The :class:`~tigerharness.journal.models.Status` in *path*, as
    :func:`~tigerharness.journal.models.read_status` reads it, but only
    from a regular file of at most :data:`STATUS_MAX` bytes
    (:func:`_read_drives_file`). ``FileNotFoundError`` when there is none;
    ``OSError`` or ``ValueError`` when it cannot be used."""
    from tigerharness.journal.models import JournalModelError, Status

    status = Status.from_json(
        _read_drives_file(path, STATUS_MAX).decode("utf-8"))
    if status.id != task_id:
        raise JournalModelError(f"status.json says id {status.id!r}, but its "
                                f"folder is {task_id!r}")
    return status


def _shown(text: str) -> str:
    """The sender's own *text* as it shows: each line break Python knows
    (``\\u2028`` and its kin too) a line of its own, control and format
    characters made spaces, no space at a line's end and no blank line at
    either end. Empty when *text* says nothing."""
    lines = ["".join(" " if unicodedata.category(c)[0] == "C" else c
                     for c in line).rstrip()
             for line in text.strip().splitlines()]
    while lines and not lines[-1]:
        lines.pop()
    while lines and not lines[0]:
        lines.pop(0)
    return "\n".join(lines)


#: The longest task title in a message, in characters.
TITLE_MAX = 90


def _quoted_title(title: str) -> str:
    """A task's *title*, which a drive wrote, as one quoted value: control
    and format characters dropped, runs of whitespace made one space, cut to
    :data:`TITLE_MAX`, and in double quotes with every quote and backslash
    inside escaped. The board watch quotes it the same way, in a file that
    runs without this package."""
    text = " ".join("".join(
        " " if unicodedata.category(c)[0] == "C" else c
        for c in str(title)).split())
    if len(text) > TITLE_MAX:
        text = text[:TITLE_MAX - 3].rstrip() + "..."
    return json.dumps(text, ensure_ascii=False)


def _quoted_words(text: str) -> list[str]:
    """The sender's own *text* as Slack quote lines: cut to
    :data:`WORDS_MAX` characters, as it shows (:func:`_shown`), ``& < >``
    escaped, and every line opened with ``>``, so none of it can pass for
    one of tigerharness's lines above it. Empty when *text* says nothing."""
    text = text.strip()
    if len(text) > WORDS_MAX:
        text = text[:WORDS_MAX - 1].rstrip() + "…"
    text = _shown(text)
    return [("> " + slack_escape(line) if line.strip() else ">")
            for line in text.splitlines()]


def find_task(task_id: str) -> tuple[Any, str, str]:
    """Journal task *task_id*, as ``(status, tray, "")``: its
    :class:`~tigerharness.journal.models.Status` and the tray it is in
    (``active``, ``needs_input`` or ``done``, looked at in the order a task
    moves through them). ``(None, "", why)`` when there is no such task or
    its ``status.json`` cannot be read or is invalid."""
    from tigerharness.journal.paths import (
        JournalPathError,
        JournalPaths,
        default_journal_root,
    )

    paths = JournalPaths(root=default_journal_root())
    try:
        places = [("active", paths.status_json(task_id)),
                  ("needs_input",
                   paths.needs_input_dir(task_id) / "status.json"),
                  ("done", paths.status_json(task_id, archived=True))]
    except JournalPathError as exc:
        return None, "", str(exc)
    for tray, path in places:
        try:
            return _read_status(path, task_id), tray, ""
        except FileNotFoundError:
            continue
        # A file a drive wrote can make the model's checks raise more than
        # its own error: a list for a kind, an infinite count, a number too
        # long to read, or JSON nested past Python's recursion limit.
        except (OSError, ValueError, TypeError, OverflowError,
                RecursionError) as exc:
            return None, "", (f"task {task_id} cannot be read or is invalid "
                              f"({path}): {exc}")
    return None, "", f"no task {task_id} in the journal {paths.root}"


def _sentences(text: str) -> int:
    """How many sentences *text* holds: each ends with a line, or with
    ``.``, ``!``, ``?`` or ``…`` (closing quotes, brackets or markup may
    follow) before a space. "0.7.1" ends none, nor does the dot of a
    single letter ("e.g.", "U.S.", "3 p.m."), of a title (:data:`_TITLES`)
    or of a list's number at a line's start ("1. Yes"); "etc." ends one,
    as it often does: a DM refused for that is sent again in other words.
    Linear in *text*: each dot looks back at most four characters."""
    count = 0
    for line in text.splitlines():
        said, i, n = False, 0, len(line)
        start, first = -1, True  # where the word began; the line's first?
        while i < n:
            c = line[i]
            i += 1
            if c.isspace():
                first = first and start < 0
                start = -1
                continue
            at = i - 1
            if start < 0:
                start = at
            if c in _ENDS:
                while i < n and line[i] in _ENDS + _CLOSERS:
                    i += 1
                if said and (i == n or line[i].isspace()) and not (
                        c == "." and _no_end(line, start, at, first)):
                    count, said = count + 1, False
            else:
                said = True
        count += said
    return count


def _no_end(line: str, start: int, at: int, first: bool) -> bool:
    """Whether the dot at *at*, in the word of *line* that begins at
    *start* (the line's first word when *first*), shortens a word rather
    than ending a sentence (:func:`_sentences`)."""
    letter = at - 1 >= start and line[at - 1].isalpha()
    if letter and (at - 1 == start or line[at - 2] == "."):
        return True  # "e.g.", "U.S.", "p.m.", "a."
    if at - start > 3:
        return False
    stem = line[start:at]
    return stem in _TITLES or (first and stem.isdigit())


def _too_long(words: str) -> str:
    """Why the sender's *words* are too long for a DM (:data:`DM_SENTENCES`,
    :data:`DM_CHARS`), in fixed words and counts; "" when they fit."""
    text = _shown(words)
    sentences, chars = _sentences(text), len(text)
    if sentences <= DM_SENTENCES and chars <= DM_CHARS:
        return ""
    return (f"a DM to the Operator carries at most {DM_SENTENCES} short "
            f"sentences of your words ({DM_CHARS} characters), and these "
            f"are {sentences} sentence{'' if sentences == 1 else 's'} and "
            f"{chars} characters. Keep what it "
            f"means for them and what they must do")


def _for_the_log(kind: str, words: str, alone: bool) -> str:
    """Why a message of *kind* about a task, sent with neither ``--log``
    nor ``--channel``, goes to the team's log channel and not to the
    Operator's DM, in fixed words; "" when it goes to the DM. A stopped
    task never does, whoever sends it: the Operator got three such DMs in
    two hours for stops that were a teammate's, and knows of their own
    (2026-12-30). From a drive or a worker (*alone*) only what waits for
    them does: a question, a block and a break always, a risk when its
    words say what they must do."""
    if kind == "paused":
        return "whoever stopped the task knows it"
    if alone and kind in ("done", "news"):
        return "from a drive or a worker, done and news go there"
    if alone and kind == "risk" and not _quoted_words(words):
        return ("from a drive or a worker, a risk with no words of what the "
                "Operator must do goes there")
    return ""


def about_task(kind: str, task_id: str) -> tuple[Any, str]:
    """Journal task *task_id*, which a message of *kind* is about, as
    ``(status, "")`` (:func:`find_task`), or ``(None, why not)``. A
    question is refused unless its task is parked in ``needs_input/``:
    that is where the Operator's answer goes."""
    status, tray, why = find_task(task_id)
    if status is None:
        return None, why
    if kind == "question" and not (tray == "needs_input"
                                   and status.state.value == "needs_input"):
        return None, (f"task {task_id} is not waiting for an answer (it is "
                      f"{status.state.value}, in {tray}/). Park it first: "
                      f"`tigerharness journal release {task_id} --driver "
                      f"<you> --state needs_input --question <file>`; then "
                      f"send this")
    return status, ""


def task_message(kind: str, status: Any, words: str,
                 dm: bool = True) -> tuple[str, str]:
    """The text of a message of *kind* (:data:`KINDS`) about the journal
    task *status* (:func:`about_task`), as ``(text, "")``, or ``("", why
    not)``.

    Its first line is tigerharness's, never the sender's: what the message
    is, whose task it is (the task's persona, :func:`_on_roster`) and the
    task's title, quoted as the board watch quotes text a drive wrote
    (backticks made quotes), so the Operator can tell
    a question from any other DM at a glance. The sender's *words*, if
    any, follow, every line of them quoted (:func:`_quoted_words`). Bound
    for the Operator's DM (*dm*), the words must fit a phone
    (:func:`_too_long`), and a question ends with where to answer it: in
    their chat with the team's default persona, who has the commands
    (they stay in ``questions.md``)."""
    from tigerharness.journal.scaffold import resolve_default_persona

    too_long = _too_long(words) if dm else ""
    if too_long:
        return "", (too_long + ("; the rest stays in questions.md" if
                                kind == "question" else
                                "; put the rest in progress.md, or send it "
                                "with --log too"))
    team = _team()
    persona = _on_roster(team, status.persona) or "a teammate"
    # A backtick could open a code block that runs on into the lines below.
    title = _quoted_title(status.title).replace("`", "'")
    lines = [f"*{KINDS[kind]} from {persona}:* {slack_escape(title)}",
             *_quoted_words(words)]
    if kind == "question":
        try:
            default = resolve_default_persona(team) if team else None
        except Exception:  # a roster its reader did not expect: `personas: 5`
            default = None
        who = _on_roster(team, default)
        lines.append(f"Answer in your chat with {who}." if who
                     else "Answer in a session of the team.")
    return "\n".join(lines), ""


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def resolve_task_origin(task_id: str) -> tuple[str, str]:
    """Read ``(thread_ts, channel)`` from a journal task's
    ``deferred_origin.json`` sidecar. Looks in ``active/`` then ``done/``
    then ``needs_input/`` under the resolved journal root. Only the
    retired ``journal materialize`` wrote the sidecar (ADR 0014 removed
    it), so this serves tasks materialized before the upgrade.

    Fallback contract (the wrong-thread fix's safety net): a corrupt
    sidecar, or one without a ``thread_ts``, logs a WARNING and returns
    ``("", "")`` so the caller keeps the current default behavior
    (top-level operator DM) instead of failing the notify. A missing one
    does the same with a DEBUG line only: no task since 0.7 has one, and
    ``--task`` names the task of every ``--kind`` message.
    ``channel`` is empty for pre-channel-field sidecars.
    """
    from tigerharness.journal.paths import default_journal_root

    root = default_journal_root()
    for tray in ("active", "done", "needs_input"):
        sidecar = root / tray / task_id / "deferred_origin.json"
        if not sidecar.is_file():
            continue
        try:
            data = json.loads(sidecar.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            log.warning(
                "notify --task %s: %s unreadable (%s); falling back to "
                "the default DM", task_id, sidecar, exc,
            )
            return "", ""
        if not isinstance(data, dict):
            data = {}
        thread_ts = str(data.get("thread_ts") or "").strip()
        channel = str(data.get("channel") or "").strip()
        if not thread_ts:
            log.warning(
                "notify --task %s: %s has no thread_ts; falling back to "
                "the default DM", task_id, sidecar,
            )
            return "", ""
        return thread_ts, channel
    log.debug(
        "notify --task %s: no deferred_origin.json under %s "
        "(active/done/needs_input); falling back to the default DM",
        task_id, root,
    )
    return "", ""


def _routing_from_args(args: argparse.Namespace) -> tuple[str, str]:
    """Resolve ``(channel, thread_ts)`` for a CLI send. Explicit
    ``--thread`` / ``--channel`` always win; otherwise ``--task``
    threads to the task's recorded origin (thread_ts + channel when the
    sidecar has one). Not a question: it goes to the Operator's DM, and a
    drive can write a sidecar that names any channel."""
    channel = getattr(args, "channel", "") or ""
    thread = getattr(args, "thread", "") or ""
    if (not thread and getattr(args, "task", "")
            and getattr(args, "kind", None) != "question"):
        origin_thread, origin_channel = resolve_task_origin(args.task)
        thread = origin_thread
        if not channel:
            channel = origin_channel
    return channel, thread


def _open_send(
    args: argparse.Namespace,
) -> tuple[SlackNotifier | None, str | None, str | None, bool]:
    """The notifier, channel and thread of a CLI send, and whether it goes
    to the team's log channel. ``--log`` goes there, whatever ``--task``
    says; a team that has none gets it where it would go without
    ``--log``, so nothing is lost. The notifier is None when there is no
    token or nobody to send to."""
    if args.log:
        n = SlackNotifier.for_log_channel()
        if n is not None:
            return n, n.target, args.thread or None, True
    n = SlackNotifier.try_load(caller_says_why=True)
    if n is None:
        print("error: slack creds not configured: notify found no bot "
              "token or member ID, or only the example ones. Put yours in "
              "configs/.env as SLACK_BOT_TOKEN and SLACK_ALLOWED_USER_IDS, "
              "and run notify from the team's folder (the same name set in "
              "your shell wins over the file).", file=sys.stderr)
        return None, None, None, False
    if args.log:
        log.info("notify --log: no log channel (SLACK_NOTIFY_CHANNEL) is "
                 "set; sending a DM instead")
    channel, thread = _routing_from_args(args)
    return n, channel or None, thread or None, False


def _sent(moved: str = "") -> int:
    """Say on stdout that Slack took the message, and return exit code 0:
    with *moved*, why it went to the log channel and not to the Operator's
    DM (:func:`_for_the_log`). A stdout that cannot take the line (a
    reader that left, a full disk) changes neither: an error here would
    get the message sent twice."""
    try:
        print(f"Sent to the team's log channel, not the Operator's DM: "
              f"{moved}." if moved else "Sent to Slack.", flush=True)
    except OSError:
        sys.stdout = None  # or Python flushes it again on exit: code 120
    return 0


def _refused(why: str) -> int:
    print(f"error: nothing sent: {why}", file=sys.stderr)
    return 2


#: Why a drive or a worker sends nothing to the Operator's DM but a message
#: about a task that waits for them (``notify text --kind``).
DM_ONLY = ("from a drive or a worker, the Operator's DM takes only a message "
           "about a task that waits for them: `--kind question|blocked|broken"
           "|risk --task <task-id>`. Anything else goes to the team's log "
           "channel: add --log")


def _cmd_text(args: argparse.Namespace) -> int:
    text = args.text or ""
    placed = bool(args.log or args.channel)
    alone = markers.by_itself() and not placed
    moved = ""
    if args.kind:  # before anything is sent: a wrong task sends nothing
        status, why = about_task(args.kind, args.task)
        if status is None:
            return _refused(why)
        moved = "" if placed else _for_the_log(args.kind, text, alone)
        if moved:  # a --thread given is the DM's, not the channel's
            args.log, args.thread = True, ""
        text, why = task_message(args.kind, status, text,
                                 dm=not (args.log or args.channel))
        if not text:
            return _refused(why)
    elif alone:
        return _refused(DM_ONLY)
    elif _looks_like_a_kind(text):
        return _refused("a message that opens like \"Question from Kim:\" is "
                        "written by tigerharness: `tigerharness notify text "
                        "'<your words>' --kind <kind> --task <task-id>`. A "
                        "message about no task: start it another way.")
    else:
        text = slack_words(text)
    if args.kind == "paused" and not args.channel and not _resolve_env(
            "SLACK_NOTIFY_CHANNEL", _read_slack_bridge_dotenv()).strip():
        # A team with no log channel gets the rest of --log as a DM. Before
        # _open_send, which needs a token and logs that DM. Exit 0: whoever
        # stopped, on a team without Slack too, has nothing to mend.
        print("Nothing sent: the team has no log channel "
              "(SLACK_NOTIFY_CHANNEL is not set), and a stopped task is no "
              "DM: whoever stopped it knows it.")
        return 0
    n, channel, thread, to_log = _open_send(args)
    if n is None:
        return 2
    ok = n.dm_text(text, channel=channel, thread_ts=thread)
    return _sent(moved if to_log else "") if ok else 1


def _cmd_file(args: argparse.Namespace) -> int:
    if markers.by_itself() and not (args.log or args.channel):
        return _refused("from a drive or a worker, a file goes to the team's "
                        "log channel: add --log")
    n, channel, thread, _ = _open_send(args)
    if n is None:
        return 2
    ok = n.dm_file(
        args.file, caption=slack_words(args.comment or ""),
        channel=channel, thread_ts=thread,
    )
    return _sent() if ok else 1


def main(argv: list[str] | None = None) -> int:
    from tigerharness._logging import configure_cli_logging
    configure_cli_logging(default="INFO")
    p = argparse.ArgumentParser(
        prog="tigerharness notify",
        description="Send the Operator a Slack message or a file: by DM, or "
                    "with --log to the team's log channel. From a drive or a "
                    "worker, the DM takes only --kind question, blocked, "
                    "broken, and risk when it says what the Operator must "
                    "do; done and news go to the log channel. --kind paused "
                    "goes there from any session.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    task_help = (
        "Journal task id: the task the message is about. With --kind, the "
        "first line names it. A task made from a Slack message before 0.7 "
        "also recorded the thread it came from, and the message goes into "
        "that thread (--thread/--channel/--log override it); any other "
        "task's goes where it would without --task."
    )

    log_help = (
        "Post to the team's log channel (SLACK_NOTIFY_CHANNEL in "
        "configs/.env) instead of the operator DM: routine news. A team "
        "without one gets the DM."
    )

    t = sub.add_parser("text", help="Send a text message.")
    t.add_argument("text", nargs="?", default=None,
                   help="The message, shown as written (no hidden links or "
                        "mentions). With --kind it is the sender's own "
                        "words, and may be left out.")
    t.add_argument(
        "--kind", choices=list(KINDS), default=None,
        help="What the message is about the task --task names (needed "
             "with it): tigerharness writes the first line itself, with "
             "this word, the task's persona and its title; the text "
             "follows, quoted, and to the Operator's DM at most two short "
             "sentences (280 characters); a question then says where to "
             "answer. A question's task must be parked in needs_input/ "
             "(journal release --state needs_input).")
    to = t.add_mutually_exclusive_group()
    to.add_argument("--log", action="store_true", help=log_help)
    to.add_argument("--channel", default="",
                    help="Post to this channel id instead of the operator DM.")
    t.add_argument("--thread", default="",
                   help="Reply in this thread_ts.")
    t.add_argument("--task", default="", help=task_help)
    t.set_defaults(func=_cmd_text)

    f = sub.add_parser("file", help="Upload a file.")
    f.add_argument("--file", required=True, help="Path to the file to upload.")
    f.add_argument("--comment", default="", help="Caption.")
    to = f.add_mutually_exclusive_group()
    to.add_argument("--log", action="store_true", help=log_help)
    to.add_argument("--channel", default="",
                    help="Upload to this channel id instead of the operator "
                         "DM.")
    f.add_argument("--thread", default="",
                   help="Share into this thread_ts.")
    f.add_argument("--task", default="", help=task_help)
    f.set_defaults(func=_cmd_file)

    args = p.parse_args(argv)
    if args.cmd == "text" and args.kind and not args.task:
        t.error("--kind needs --task: the task the message is about")
    if args.cmd == "text" and args.kind == "question" and (
            args.log or args.channel):
        t.error("a question goes to the Operator's DM: leave out --log and "
                "--channel")
    if args.cmd == "text" and args.text is None and not args.kind:
        t.error("the message text is needed (only --kind may go without)")
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
