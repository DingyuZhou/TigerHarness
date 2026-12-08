"""Would a Claude Code session started here bill the API? (ADR 0014)

The drive timer runs ``claude -p`` unattended, and that is only worth
doing on the Operator's subscription. Claude Code switches to API billing
when it finds an API key, and it looks in more than one place: the
process environment, an ``apiKeyHelper`` script, and the ``env`` block of
any settings file it loads. :func:`api_billing_sources` checks each of
them and names what it found, so ``tigerharness journal due`` can refuse
to start a session that would bill the API.

Two rules hold everywhere in this module:

- **Names only.** A key's value is never put in a message, a log line or
  an exception. The result says *where* a key is, never what it is.
- **Fail closed.** A settings file that exists but cannot be read or
  parsed counts as a source: an unreadable file cannot rule out an
  ``apiKeyHelper``, and a skipped drive costs less than a surprise bill.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

log = logging.getLogger("tigerharness.billing")

#: The environment variables that make Claude Code bill the API instead of
#: the subscription. Read from the process environment, and from the ``env``
#: block of each settings file (Claude Code exports that block into the
#: session, where a systemd ``ExecCondition`` never sees it).
API_KEY_ENV_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")


def _default_home() -> Path:
    """The home whose ``~/.claude/settings.json`` is checked. A function,
    so the suite can point it at an empty folder (``tests/conftest.py``)."""
    return Path.home()


def settings_files(team_dir: Path, home: Path) -> list[Path]:
    """The settings files a session in *team_dir* loads, in Claude Code's
    order: the project's shared and local settings, then the user's."""
    return [
        team_dir / ".claude" / "settings.json",
        team_dir / ".claude" / "settings.local.json",
        home / ".claude" / "settings.json",
    ]


def _settings_sources(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError as exc:
        return [f"{path} (unreadable: {type(exc).__name__}; an API key "
                f"there cannot be ruled out)"]
    try:
        data = json.loads(text)
    except ValueError:
        return [f"{path} (not valid JSON; an API key there cannot be "
                f"ruled out)"]
    if not isinstance(data, dict):
        return [f"{path} (not a JSON object; an API key there cannot be "
                f"ruled out)"]
    found = []
    if data.get("apiKeyHelper"):
        found.append(f"{path}: apiKeyHelper")
    env = data.get("env")
    if isinstance(env, dict):
        found += [f"{path}: env.{name}" for name in API_KEY_ENV_VARS
                  if env.get(name)]
    return found


def api_billing_sources(
    team_dir: Path | None = None, home: Path | None = None,
) -> list[str]:
    """Every reason a Claude Code session started in *team_dir* would bill
    the API; empty when it would run on the subscription.

    *team_dir* defaults to the current directory, which is where a session
    started by this process would look for its project settings (the drive
    unit's ``WorkingDirectory``). An empty variable or setting does not
    count: Claude Code ignores it too.
    """
    team_dir = team_dir if team_dir is not None else Path.cwd()
    home = home if home is not None else _default_home()
    found = [f"environment: {name}" for name in API_KEY_ENV_VARS
             if os.environ.get(name)]
    for path in settings_files(team_dir, home):
        found += _settings_sources(path)
    if found:
        log.info("billing: a session in %s would bill the API: %s",
                 team_dir, "; ".join(found))
    return found
