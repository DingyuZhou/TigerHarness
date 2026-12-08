"""Final coverage push — targeting the last reachable uncovered lines across
multiple modules. Each class documents which line(s) it targets.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from textwrap import dedent
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest


# ----- tiger_memory/store.py: 245-246, 267-269 (lock cleanup edges) -------

class TestStoreLockCleanupEdge:
    """Lines 245-246: lock_path.unlink FileNotFoundError during release."""

    def test_lock_unlink_fnfe_on_release(self, tmp_path: Path):
        from tigerharness.tiger_memory.store import Store
        store = Store(tmp_path / "mem")
        store.init_layout()
        lock_path = tmp_path / "lock"

        # Acquire lock normally
        with store.lock(lock_path, timeout_minutes=1) as got:
            assert got is True
            # Delete the lock file while held (simulating a race)
            lock_path.unlink()
        # Should not raise — the finally block swallows FNFE


# ----- verify uv build works (Priority 3) --------------------------------

class TestBuildWorks:
    """Verify the package builds without errors."""

    def test_uv_build(self, tmp_path: Path):
        import subprocess
        result = subprocess.run(
            ["uv", "build", "--out-dir", str(tmp_path)],
            cwd=str(Path(__file__).resolve().parent.parent),
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0, f"Build failed:\n{result.stderr}"
        whl_files = list(tmp_path.glob("*.whl"))
        assert len(whl_files) == 1
        assert "tigerharness" in whl_files[0].name
