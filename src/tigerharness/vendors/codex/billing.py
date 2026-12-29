"""Would a Codex session bill anything but the ChatGPT plan? Read first: the
environment, and the login Codex saved (``auth.json``).

:func:`billing_check` is for unattended work, :func:`asked` for one question a
person or a session asks (``tigerharness ask``). The first asks more: a missing
login file is "cannot tell", and Codex itself has to say that the ChatGPT login
pays and that the account has bought no credits, which Codex would spend once
the plan is used up (:mod:`.account`; no model call).
"""
# no logger: the answer names what it found, and its callers log it.
from __future__ import annotations

import os
from pathlib import Path

from tigerharness.vendors.billing import (
    BillingCheck, _default_home, _read_json,
)

#: With one of these set, ``codex exec`` signs in with an API key and
#: bills the OpenAI API, not the ChatGPT subscription.
CODEX_API_KEY_ENV_VARS = ("OPENAI_API_KEY", "CODEX_API_KEY")
#: Moves Codex's own state (``auth.json``) out of ``~/.codex``.
CODEX_HOME_ENV = "CODEX_HOME"
#: The field ``codex login --with-api-key`` saves the key in.
CODEX_AUTH_KEY_FIELD = "OPENAI_API_KEY"


def codex_auth_json() -> Path:
    """Where Codex keeps its login: ``$CODEX_HOME/auth.json``, else
    ``~/.codex/auth.json`` (the home is the shared one, so the suite's
    sandboxed home applies here too)."""
    home = os.environ.get(CODEX_HOME_ENV)
    root = Path(home).expanduser() if home else _default_home() / ".codex"
    return root / "auth.json"


def codex_auth_sources(path: Path) -> list[str]:
    """An API-key login saved in Codex's ``auth.json``: a set
    ``OPENAI_API_KEY`` field, or an auth mode naming an API key. Presence
    only, never the key. A file that exists but cannot be read or parsed
    is reported too: it cannot rule a key out."""
    data, why = _read_json(path)
    if why:
        return [f"{why}; the Codex login cannot be checked"]
    if not isinstance(data, dict):
        return []
    found = []
    if data.get(CODEX_AUTH_KEY_FIELD):
        found.append(f"{path}: {CODEX_AUTH_KEY_FIELD} (an API-key login)")
    mode = data.get("auth_mode")
    if isinstance(mode, str) and "api" in mode.lower().replace("_", ""):
        found.append(f"{path}: auth_mode {mode!r}")
    return found


def _sources() -> tuple[str, ...]:
    return (*(f"environment: {name}" for name in CODEX_API_KEY_ENV_VARS
              if os.environ.get(name)),
            *codex_auth_sources(codex_auth_json()))


def asked(folder: Path) -> BillingCheck:
    """Before one question: a key found, or a login file that cannot be
    read, refuses it. Without a login file it goes ahead."""
    return BillingCheck(sources=_sources())


def billing_check(folder: Path, *, auth: bool = True) -> BillingCheck:
    """No login file is "cannot tell": Codex can keep its login elsewhere.
    *auth* false: only the files are read, and Codex is not asked."""
    login, sources = codex_auth_json(), _sources()
    if not login.exists():
        return BillingCheck(sources=sources,
                            unchecked=(f"{login} (no login there)",))
    if sources or not auth:
        return BillingCheck(sources=sources)
    from . import account

    other, unchecked = account.trouble()
    return BillingCheck(login=other, unchecked=unchecked)
