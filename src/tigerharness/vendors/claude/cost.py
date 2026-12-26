"""What a Claude Code session used, from its transcripts (``cost``)."""
# no logger: what it calls logs, and raises to its caller.
from __future__ import annotations

from typing import Any

from tigerharness.journal import cost as journal_cost


def cost(session: str, start: float, end: float) -> dict[str, Any]:
    return journal_cost._count({"session": session, "from": start}, end)
