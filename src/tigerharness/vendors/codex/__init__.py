"""Codex's adapter (ADR 0019): the second one. Today it says where Codex is,
which login pays, and which process is its session (a person may have Codex
work a task), and holds its calls to the guard; ``tigerharness ask`` uses it
too. The rest comes with the steps that let it run a team."""
# no logger: what it calls logs, and raises to its caller.
from __future__ import annotations

import shutil
from pathlib import Path

from tigerharness.vendors import answers
from tigerharness.vendors.answers import (
    Adapter, Ask, Bill, Found, Sessions, found, later,
)


def _find() -> Found | None:
    return found(shutil.which("codex"))


def _billing(folder: Path, *, auth: bool = True) -> Bill:
    """No login file is "cannot tell": Codex can keep its login elsewhere.
    *auth* changes nothing: this reads files only."""
    from tigerharness import ask, billing

    auth = ask.codex_auth_json()
    return billing.BillingCheck(
        sources=tuple(ask.billing_sources("chatgpt", folder)),
        unchecked=() if auth.exists() else (f"{auth} (no login there)",))


ADAPTER = Adapter(
    name="chatgpt",
    title="Codex",
    plan="ChatGPT",
    find=_find,
    billing=_billing,
    session=Sessions(of=later(f"{__name__}.session", "session"),
                     id=later(f"{__name__}.session", "session_id")),
    ready=later(f"{__name__}.ready", "ready"),
    guard=answers.Guard(calls=later(f"{__name__}.guard", "calls"),
                        answer=later(f"{__name__}.guard", "answer")),
    guard_seen=later(f"{__name__}.guard", "guard_seen"),
    trial=answers.Trial(
        uses="two short jobs of under a minute, some 250,000 tokens in all, "
             "most of them cached",
        start=later(f"{__name__}.trial", "start"),
        plant=later(f"{__name__}.trial", "plant")),
    ask=Ask(config=later(f"{__name__}.ask", "ask"), runs="codex exec",
            names="codex (also chatgpt, openai)",
            about="codex runs without the ChatGPT account's apps or a web "
                  "tool"),
)
