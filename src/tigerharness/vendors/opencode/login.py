"""Which login pays for an opencode job (``billing``), and the file it is in.

A job may use the provider ``openai`` alone (``job.settings``), so only that
one's logins count. opencode prefers a saved login to a key in the
environment, but a key that is there is a no all the same.

What opencode cannot say: whether the ChatGPT plan would go on with bought
credits when it is used up.
"""
# no logger: the answer names what it found, and its callers log it.
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from tigerharness.vendors.billing import BillingCheck

from . import job

#: How long opencode may take to say who is logged in.
TIMEOUT_S = 30.0


def file() -> Path:
    """Where opencode keeps, and renews, its logins."""
    data = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(data) / "opencode" / "opencode.db"


def billing(folder: Path, *, auth: bool = True) -> BillingCheck:
    if os.environ.get("OPENAI_API_KEY"):
        return BillingCheck(sources=("environment: OPENAI_API_KEY",))
    return _login(folder) if auth else BillingCheck()


def _login(folder: Path) -> BillingCheck:
    program = shutil.which("opencode")
    if program is None:
        return BillingCheck(unchecked=("opencode is not on PATH",))
    try:
        # Its own server, and none of the folder's plugins: they would run
        # here, outside the guard.
        done = subprocess.run(
            [program, "auth", "list", "--standalone", "--format", "json"],
            cwd=folder, env=job.locked(os.environ)[0], capture_output=True,
            text=True, stdin=subprocess.DEVNULL, timeout=TIMEOUT_S)
        ways = [(way["type"], way.get("method"))
                for provider in json.loads(done.stdout)
                if provider["id"] == "openai"
                for way in provider["connections"]]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError,
            TypeError, AttributeError) as exc:
        return BillingCheck(unchecked=(
            f"`opencode auth list` did not answer ({type(exc).__name__})",))
    if not ways:
        return BillingCheck(login=("opencode has no OpenAI login",))
    if set(ways) != {("credential", "oauth")}:
        return BillingCheck(login=(
            "opencode's OpenAI login is not a ChatGPT one alone",))
    return BillingCheck()
