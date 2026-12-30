"""The product's own code, for the tests and for what they start: it needs no
installing. TigerHarness's CI runs this suite together with its own."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

SOURCE = str(Path(__file__).resolve().parents[1] / "src")
sys.path.insert(0, SOURCE)


@pytest.fixture(autouse=True)
def product(monkeypatch):
    """What a test starts finds the code too, and no other test's program."""
    monkeypatch.setenv("PYTHONPATH", SOURCE)
    # Whoever runs the tests from a shell with job control may hand this on:
    # each `sh` would then put what it starts into a group of its own.
    monkeypatch.delenv("SHELLOPTS", raising=False)
