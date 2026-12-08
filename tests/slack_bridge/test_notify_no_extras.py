"""Notify runs on a bare install: no Slack, YAML or dotenv library.

The inbound bridge needed ``slack_bolt`` (and with it ``slack_sdk`` and
``aiohttp``); notify never did, because it posts with ``urllib``. With the
bridge retired the ``slack`` extra is empty, so the two spellings external
services and skills call must start with none of those libraries
importable. Each case runs in a fresh interpreter whose import system
refuses them, so a module-level import anywhere on notify's path fails the
test even when the venv running it still has them installed (one synced
before the extra was emptied, or a developer's own installs).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

#: Libraries the bridge pulled in, plus the optional ones notify reaches
#: only lazily (``yaml`` for the legacy allowlist file, ``certifi`` for a
#: trust-store rung). None of them may be needed to start the CLI.
_BLOCKED = ("slack_bolt", "slack_sdk", "aiohttp", "dotenv", "yaml", "certifi")

_PRELUDE = f"""
import sys
_BLOCKED = {_BLOCKED!r}

class _Refuse:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in _BLOCKED:
            raise ImportError(f"blocked for this test: {{name}}")
        return None

for _name in list(sys.modules):
    if _name.split(".")[0] in _BLOCKED:
        del sys.modules[_name]
sys.meta_path.insert(0, _Refuse())
"""

_MODULE_FORM = _PRELUDE + """
import runpy
sys.argv = ["notify", "--help"]
runpy.run_module("tigerharness.slack_bridge.notify", run_name="__main__")
"""

_CLI_FORM = _PRELUDE + """
from tigerharness.cli import main
sys.exit(main(["notify", "--help"]))
"""

_BLOCK_WORKS = _PRELUDE + """
import slack_bolt
"""


def _run(code: str, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", code], cwd=cwd, capture_output=True,
        text=True, timeout=60,
    )


@pytest.mark.parametrize("code", [_MODULE_FORM, _CLI_FORM],
                         ids=["python-m", "tigerharness-notify"])
def test_notify_help_needs_no_slack_library(code, tmp_path):
    done = _run(code, tmp_path)
    assert done.returncode == 0, done.stderr
    assert "text" in done.stdout and "file" in done.stdout


def test_the_block_really_refuses(tmp_path):
    """Without this the two cases above could pass because the block
    never fired."""
    done = _run(_BLOCK_WORKS, tmp_path)
    assert done.returncode != 0
    assert "blocked for this test: slack_bolt" in done.stderr
