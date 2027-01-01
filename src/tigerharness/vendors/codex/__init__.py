"""Codex's adapter (ADR 0019): the second one that runs a team."""
# no logger: what it calls logs, and raises to its caller.
from __future__ import annotations

from pathlib import Path

from tigerharness.vendors import answers
from tigerharness.vendors.answers import (
    Adapter, Ask, Drive, Found, Sessions, found, later,
)


def _find() -> Found | None:
    from . import command

    here = command.program()
    return found(None if here is None else str(here))


def _login() -> Path:
    from . import billing

    return billing.codex_auth_json()


ADAPTER = Adapter(
    name="chatgpt",
    title="Codex",
    plan="ChatGPT",
    find=_find,
    billing=later(f"{__name__}.billing", "billing_check"),
    login=_login,
    command=Drive(called="codex exec",
                  words=later(f"{__name__}.command", "words"),
                  start=later(f"{__name__}.command", "start"),
                  read=later(f"{__name__}.command", "read"),
                  program=later(f"{__name__}.command", "program"),
                  guard_lacks=later(f"{__name__}.command", "guard_lacks"),
                  takes=later(f"{__name__}.command", "takes")),
    ended=later(f"{__name__}.events", "ended"),
    session=Sessions(of=later(f"{__name__}.session", "session"),
                     id=later(f"{__name__}.session", "session_id"),
                     helper=later(f"{__name__}.session", "helper")),
    ready=later(f"{__name__}.ready", "ready"),
    guard=answers.Guard(calls=later(f"{__name__}.guard", "calls"),
                        answer=later(f"{__name__}.guard", "answer")),
    guard_seen=later(f"{__name__}.guard", "guard_seen"),
    setup=answers.Setup(
        **{name: later(f"{__name__}.setup", name) for name in (
            "create", "refresh", "memory", "loads", "hears_stop",
            "agent_note", "leftovers", "trust", "persona_files",
            "left")}),
    trial=answers.Trial(
        uses="three short jobs, under two minutes and some 270,000 tokens in "
             "all, most of them cached",
        start=later(f"{__name__}.trial", "start"),
        plant=later(f"{__name__}.trial", "plant")),
    backend=later(f"{__name__}.codex_exec", "CodexExecBackend"),
    ask=Ask(config=later(f"{__name__}.ask", "ask"), runs="codex exec",
            names="codex (also chatgpt, openai)",
            about="codex runs without the ChatGPT account's apps or a web "
                  "tool",
            billing=later(f"{__name__}.billing", "asked")),
    limits=later(f"{__name__}.account", "limits"),
    capped=True,
    events=later(f"{__name__}.events", "events"),
)
