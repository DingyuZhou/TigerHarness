"""Which login pays for an Acme session (``billing``).

Unattended work runs on a plan, never on a pay-per-use key. Two halves, and a
session must pass both: nothing in the environment overrides the login, and
the tool itself says that the plan pays. "Cannot tell" is a no. Name where a
key was found, never the key.
"""
# no logger: the answer names what it found, and its callers log it.
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from tigerharness.vendors.billing import BillingCheck

#: Set, Acme bills this key and not the plan.
KEY_ENV = "ACME_API_KEY"
#: How long Acme may take to say who is logged in.
TIMEOUT_S = 20.0


def billing(folder: Path, *, auth: bool = True) -> BillingCheck:
    """*auth* false: start no program (for a caller that only reports)."""
    sources = (f"environment: {KEY_ENV}",) if os.environ.get(KEY_ENV) else ()
    unchecked = _login(folder) if auth else ()
    return BillingCheck(sources=sources, unchecked=unchecked)


def _login(folder: Path) -> tuple[str, ...]:
    """Why Acme's own word is not "the plan pays", empty when it is."""
    program = shutil.which("acme")
    if program is None:
        return ("acme is not on PATH",)
    try:
        done = subprocess.run(
            [program, "login-status"], cwd=folder, capture_output=True,
            text=True, stdin=subprocess.DEVNULL, timeout=TIMEOUT_S)
        login = json.loads(done.stdout)["login"]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError,
            TypeError) as exc:
        return (f"`acme login-status` did not answer ({type(exc).__name__})",)
    return () if login == "plan" else ("the login is not the plan's",)
