"""Would a Claude Code session started here bill the API? (ADR 0014)

The drive timer runs ``claude -p`` unattended, and that is only worth
doing on the Operator's subscription. Claude Code leaves the subscription
when it finds an API key or is told to use a cloud provider, and it looks
in more than one place: the process environment, an ``apiKeyHelper``
script, the ``env`` block of any settings file it loads, and a Console API
key it keeps in its own ``.claude.json``. :func:`billing_check` checks each
of them and names what it found, so ``tigerharness journal due`` can refuse
to start a session that would not run on the subscription.

Two rules hold everywhere in this module:

- **Names only.** A key's value is never put in a message, a log line or
  an exception. The result says *where* a key is, never what it is.
- **Fail closed.** A file that exists but cannot be read or parsed cannot
  rule out a key, so it stops the drive too. It is reported apart from the
  keys that were found (:attr:`BillingCheck.unchecked`): the check could
  not be done, which is not the same as "would bill the API".
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("tigerharness.billing")

#: API keys: with one of these Claude Code bills the API instead of the
#: subscription. Read from the process environment, and from the ``env``
#: block of each settings file (Claude Code exports that block into the
#: session, where a systemd ``ExecCondition`` never sees it).
API_KEY_ENV_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
#: Cloud providers: with one of these switched on Claude Code runs on
#: Bedrock, Vertex AI or Microsoft Foundry and bills that account. Read from
#: the same two places.
PROVIDER_ENV_VARS = (
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
)
#: Moves Claude Code's own config (``settings.json`` and ``.claude.json``)
#: out of ``~/.claude`` and ``~``.
CONFIG_DIR_ENV = "CLAUDE_CONFIG_DIR"
#: Values Claude Code reads as "off" for a provider switch.
_OFF = frozenset({"", "0", "false", "no", "off"})


@dataclass(frozen=True)
class BillingCheck:
    """What :func:`billing_check` found. False when the session would run
    on the subscription."""

    #: Where a key or a provider switch was found ("environment:
    #: ANTHROPIC_API_KEY", "<file>: apiKeyHelper", ...).
    sources: tuple[str, ...] = ()
    #: Files that exist but could not be read or parsed, with the reason.
    unchecked: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.sources or self.unchecked)

    def items(self) -> list[str]:
        return [*self.sources, *self.unchecked]

    def describe(self) -> str:
        """One or two sentences for a person, values never included."""
        parts = []
        if self.sources:
            parts.append(
                "A session here would bill the API, not the subscription. "
                "Found: " + "; ".join(self.sources) + ".")
        if self.unchecked:
            parts.append(
                "The billing check could not be done: "
                + "; ".join(self.unchecked)
                + ". A key there cannot be ruled out.")
        return " ".join(parts)


def _default_home() -> Path:
    """The home whose ``~/.claude`` and ``~/.claude.json`` are checked. A
    function, so the suite can point it at an empty folder
    (``tests/conftest.py``)."""
    return Path.home()


def _config_dir() -> Path | None:
    value = os.environ.get(CONFIG_DIR_ENV)
    return Path(value).expanduser() if value else None


def settings_files(team_dir: Path, home: Path) -> list[Path]:
    """The settings files a session in *team_dir* loads, in Claude Code's
    order: the project's shared and local settings, then the user's
    (``$CLAUDE_CONFIG_DIR/settings.json`` when that is set)."""
    user_dir = _config_dir() or home / ".claude"
    return [
        team_dir / ".claude" / "settings.json",
        team_dir / ".claude" / "settings.local.json",
        user_dir / "settings.json",
    ]


def claude_json(home: Path) -> Path:
    """Claude Code's own state file, where a Console login keeps its API
    key: ``~/.claude.json``, or ``$CLAUDE_CONFIG_DIR/.claude.json``."""
    return (_config_dir() or home) / ".claude.json"


def _env_sources(env: object, where: str) -> list[str]:
    if not isinstance(env, dict):
        return []
    found = [f"{where}{name}" for name in API_KEY_ENV_VARS if env.get(name)]
    found += [f"{where}{name}" for name in PROVIDER_ENV_VARS
              if str(env.get(name) or "").strip().lower() not in _OFF]
    return found


def _read_json(path: Path) -> tuple[object, str | None]:
    """The parsed file, or (None, why it could not be checked). A missing
    file is (None, None): nothing there."""
    try:
        data = json.loads(path.read_bytes().decode("utf-8"))
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        return None, f"{path} (unreadable: {type(exc).__name__})"
    except ValueError:
        return None, f"{path} (not valid JSON)"
    if not isinstance(data, dict):
        return None, f"{path} (not a JSON object)"
    return data, None


def _settings_sources(path: Path) -> tuple[list[str], list[str]]:
    data, why = _read_json(path)
    if not isinstance(data, dict):
        return [], [why] if why else []
    found = [f"{path}: apiKeyHelper"] if data.get("apiKeyHelper") else []
    return found + _env_sources(data.get("env"), f"{path}: env."), []


def _claude_json_sources(path: Path) -> tuple[list[str], list[str]]:
    data, why = _read_json(path)
    if not isinstance(data, dict):
        return [], [why] if why else []
    if data.get("primaryApiKey"):
        return [f"{path}: primaryApiKey (a Console API key)"], []
    return [], []


def billing_check(
    team_dir: Path | None = None, home: Path | None = None,
) -> BillingCheck:
    """Every reason a Claude Code session started in *team_dir* would not
    run on the subscription, and every file that could not be checked.

    *team_dir* defaults to the current directory, which is where a session
    started by this process would look for its project settings (the drive
    unit's ``WorkingDirectory``). An empty variable or setting does not
    count, and neither does a provider switch set to ``0``/``false``:
    Claude Code ignores those too.
    """
    team_dir = team_dir if team_dir is not None else Path.cwd()
    home = home if home is not None else _default_home()
    sources = _env_sources(dict(os.environ), "environment: ")
    unchecked: list[str] = []
    for path in settings_files(team_dir, home):
        found, why = _settings_sources(path)
        sources += found
        unchecked += why
    found, why = _claude_json_sources(claude_json(home))
    result = BillingCheck(tuple(sources + found), tuple(unchecked + why))
    if result:
        log.info("billing: a session in %s would not run on the "
                 "subscription: %s", team_dir, "; ".join(result.items()))
    return result
