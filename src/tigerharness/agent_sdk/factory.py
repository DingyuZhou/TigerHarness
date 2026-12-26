"""Backend registry. Switch backends by changing one string.

Built-in registrations:
    "claude_p"        -> ClaudePBackend (``vendors/claude/claude_p.py``)
                         Spawns ``claude -p`` as a subprocess. Always available;
                         requires the Claude Code CLI on ``PATH``.
    "codex_exec"      -> CodexExecBackend (``vendors/codex/codex_exec.py``)
                         Spawns ``codex exec`` as a subprocess (OpenAI's Codex
                         CLI, ChatGPT-subscription billed). Always available;
                         requires the ``codex`` CLI on ``PATH``.

They come from the list of adapters (:data:`tigerharness.vendors.VENDORS`,
ADR 0019): each vendor's adapter answers ``backend``.

Both are subscription-billed CLIs. The API-key SDK backends
(``anthropic_sdk``, the ``openai_sdk`` stub) were removed in ADR 0014.

You can register your own backends:

    from tigerharness.agent_sdk import register_backend, AgentBackend

    class MyBackend:
        # implement AgentBackend Protocol
        ...

    register_backend("mine", lambda **kw: MyBackend(**kw))
    backend = get_backend("mine")
"""

from __future__ import annotations

import logging
from functools import partial
from typing import Any, Callable

from .. import vendors
from .errors import AgentSDKError
from .types import AgentBackend

log = logging.getLogger("tigerharness.agent_sdk.factory")


_REGISTRY: dict[str, Callable[..., AgentBackend]] = {}


def register_backend(name: str, factory: Callable[..., AgentBackend]) -> None:
    """Register a backend factory under `name`. Overwrites any existing
    registration.
    """
    _REGISTRY[name] = factory


def get_backend(
    name: str = vendors.VENDOR_BACKENDS[vendors.DEFAULT_VENDOR], **kwargs: Any,
) -> AgentBackend:
    """Look up and instantiate a backend by name.

    Backend-specific kwargs are forwarded to the backend's constructor.

    Examples:
        backend = get_backend("claude_p")
        backend = get_backend("claude_p", cli="/usr/local/bin/claude")
    """
    if name not in _REGISTRY:
        raise AgentSDKError(
            f"Unknown backend {name!r}. Registered: {sorted(_REGISTRY)}. "
            "Use `register_backend` to add a custom one."
        )
    log.debug("backend resolved: %s", name)
    return _REGISTRY[name](**kwargs)


def list_backends() -> list[str]:
    """Return the names of all registered backends."""
    return sorted(_REGISTRY)


# ----- The adapters' backends -----
# An adapter is loaded when its backend is asked for, so that the SDK does
# not pay the import cost (or fail to import) for one the caller does not use.

def _from_adapter(vendor: str, **kwargs: Any) -> AgentBackend:
    adapter = vendors.adapter(vendor)
    if adapter.backend is None:
        raise AgentSDKError(
            f"{adapter.title} has no backend: its adapter "
            f"(vendors/{vendors.VENDORS[vendor].folder}/) has no `backend`")
    return adapter.backend(**kwargs)


for _vendor, _name in vendors.VENDOR_BACKENDS.items():
    register_backend(_name, partial(_from_adapter, _vendor))
