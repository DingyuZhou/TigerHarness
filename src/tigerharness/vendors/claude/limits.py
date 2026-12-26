"""How far the Claude plan is used (``limits``)."""
# no logger: what it calls logs, and raises to its caller.
from __future__ import annotations

from tigerharness import usage_guard


def limits() -> tuple[usage_guard.Limit, ...]:
    return usage_guard._ask()
