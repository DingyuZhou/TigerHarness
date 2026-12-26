"""One question to ``codex exec`` (``ask``).

A read-only call runs in Codex's read-only sandbox, a writing one may edit
its folder. A folder's own config, hooks and rules load only once you have
marked that folder trusted.

Every Codex call, read-only or not, runs without the ChatGPT account's
connected apps (GitHub writes, deploys), image generation and the web tool,
which Codex 0.154 offers by default: the ``codex_exec`` backend turns them
off on every call (``_TOOLS_OFF_ARGV``), and nothing here turns them back
on. A review that should check a web page gets its text in the prompt.
"""
# no logger: what it calls logs, and raises to its caller.
from __future__ import annotations

from tigerharness.agent_sdk import AgentConfig
from tigerharness.ask import mode


def ask(prompt: str, *, write: bool = False,
        model: str | None = None) -> AgentConfig:
    return AgentConfig(name="ask", model=model,
                       extra={"permission_mode": mode(write)})
