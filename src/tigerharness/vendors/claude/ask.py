"""One question to ``claude -p``, with nothing else in reach (``ask``)."""
# no logger: what it calls logs, and raises to its caller.
from __future__ import annotations

from tigerharness import ask as core
from tigerharness.agent_sdk import AgentConfig
from tigerharness.vendors.answers import AskRefused


def ask(prompt: str, *, write: bool = False,
        model: str | None = None) -> AgentConfig:
    why = core.slash_refusal(prompt)
    if why:
        raise AskRefused(why)
    return AgentConfig(name="ask", model=model, extra=core.locked_extra(write))
