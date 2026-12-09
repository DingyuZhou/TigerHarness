"""Regression: the autouse conftest fixture scrubs session env vars.

Guards the env-independence fix. ``test_bridge_var_absent_during_tests`` is
the load-bearing guard: run from inside a drive or a session the retired
bridge spawned (vars exported) — which is exactly the acceptance run — it
stays green ONLY because the autouse conftest fixture removed them. A future
edit that drops the guard (or a named var) turns it red there.
"""
from __future__ import annotations

import os

import pytest

# Session-injected vars the conftest autouse fixture scrubs (kept in sync
# with tests/conftest.py SLACK_ENV_VARS and DRIVE_ENV_VARS; asserted below so
# neither can shrink unnoticed in such a session). TIGERHARNESS_BRIDGES_CONFIG
# left with the bridge (phase 5), and TIGERHARNESS_SLACK_THREAD_TS with the
# drive-thread registry (phase 6): nothing reads either from the environment.
NAMED_BRIDGE_VARS = (
    # Set by the drive timer's unit in every drive session; it turns on
    # claim's billing check. Named here because this guard's whole value is
    # being run from inside such a session, where this var is ambient.
    "TIGERHARNESS_DRIVE_UNIT",
)


@pytest.mark.parametrize("var", NAMED_BRIDGE_VARS)
def test_bridge_var_absent_during_tests(var: str):
    """The autouse fixture removed the bridge var before this test ran —
    even if the calling shell (a bridge session) exported it."""
    assert var not in os.environ, f"{var} leaked into the test env"


def test_scrub_deletes_vars_when_present(monkeypatch: pytest.MonkeyPatch):
    """delenv(raising=False) removes the var when a bridge has set it (and is a
    no-op otherwise) — the mechanism the autouse fixture relies on."""
    for var in NAMED_BRIDGE_VARS:
        monkeypatch.setenv(var, "leaked-value")
        assert os.environ[var] == "leaked-value"
    for var in NAMED_BRIDGE_VARS:
        monkeypatch.delenv(var, raising=False)
    for var in NAMED_BRIDGE_VARS:
        assert var not in os.environ


def test_prefix_families_are_scrubbed(monkeypatch: pytest.MonkeyPatch):
    """``CLAUDE_CODE_USE_*`` is scrubbed whatever the suffix, as
    ``billing.env_sources`` matches it."""
    from tests.conftest import SCRUBBED_ENV_PREFIXES, scrub_env

    assert SCRUBBED_ENV_PREFIXES == ("CLAUDE_CODE_USE_",)
    assert not [v for v in os.environ if v.startswith(SCRUBBED_ENV_PREFIXES)]
    monkeypatch.setenv("CLAUDE_CODE_USE_SOMETHING_NEW", "1")
    monkeypatch.setenv("CLAUDE_CODE_USEFUL", "kept: not the family")
    scrub_env(monkeypatch, names=())
    assert "CLAUDE_CODE_USE_SOMETHING_NEW" not in os.environ
    assert os.environ["CLAUDE_CODE_USEFUL"] == "kept: not the family"
