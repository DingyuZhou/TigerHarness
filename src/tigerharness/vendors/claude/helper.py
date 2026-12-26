"""Claude Code's session on a helper computer (``helper``)."""
# no logger: what it calls logs, and raises to its caller.
from __future__ import annotations

from collections.abc import Sequence

from tigerharness import billing


def command(args: Sequence[str]) -> list[str]:
    """Raises FileNotFoundError when the program is not here."""
    claude = billing._claude_path()
    if claude is None:
        raise FileNotFoundError("claude is not on PATH")
    return [claude, *args]
