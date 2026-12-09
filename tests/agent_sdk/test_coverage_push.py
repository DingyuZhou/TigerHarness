"""Coverage-push tests for agent_sdk gaps.

Covers:
- backends/_base.py:49->exit (aclose branch when _gen is None or has no aclose)
- retry.py:124-125 (defensive unreachable code)
"""
from __future__ import annotations

from tests.agent_sdk._helpers import asyncio_test


# ---------------------------------------------------------------------------
# _base.py: 49->exit — _gen is None or no aclose attribute
# ---------------------------------------------------------------------------

class TestBaseStreamHandleAclose:
    """Cover the branch where _gen is None when __aexit__ runs."""

    @asyncio_test
    async def test_aexit_when_gen_is_none_and_complete(self):
        """_gen is None, is_complete → skip cancel and aclose."""
        from tigerharness.agent_sdk.backends._base import BaseStreamHandle
        from tigerharness.agent_sdk.types import RunResult

        handle = BaseStreamHandle()
        handle._gen = None
        # Mark as complete so cancel is skipped
        handle._result = RunResult(
            final_output="done", transcript=[], stop_reason="end_turn",
            usage=None, cost_usd=0.0, raw=None,
        )
        await handle.__aexit__(None, None, None)

    @asyncio_test
    async def test_aexit_when_not_complete_gen_is_none(self):
        """Not complete, _gen is None → cancel raises NotImplementedError, aclose skipped."""
        from tigerharness.agent_sdk.backends._base import BaseStreamHandle

        handle = BaseStreamHandle()
        handle._gen = None
        # _result is None → is_complete is False → cancel() called → raises NotImplementedError
        await handle.__aexit__(None, None, None)

    @asyncio_test
    async def test_aexit_when_gen_has_no_aclose(self):
        """_gen exists but has no aclose → skip aclose."""
        from tigerharness.agent_sdk.backends._base import BaseStreamHandle
        from tigerharness.agent_sdk.types import RunResult

        handle = BaseStreamHandle()
        handle._gen = "not-an-async-gen"  # type: ignore[assignment]
        handle._result = RunResult(
            final_output="done", transcript=[], stop_reason="end_turn",
            usage=None, cost_usd=0.0, raw=None,
        )
        await handle.__aexit__(None, None, None)


# ---------------------------------------------------------------------------
# retry.py:124-125 — defensive unreachable code
# These lines are genuinely unreachable. Mark with pragma: no cover.
# ---------------------------------------------------------------------------
# The retry loop always either:
#   - returns (on success)
#   - raises (on final failure or CancelledError)
# Lines 124-125 can never execute. We'll document this rather than
# trying to cover unreachable defensive code.
