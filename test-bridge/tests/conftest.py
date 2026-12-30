"""The product's own code, for the tests and for what they start: it needs no
installing. In the repository, ``tests/conftest.py`` of its root holds here too
(CI runs both suites as one)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

SOURCE = str(Path(__file__).resolve().parents[1] / "src")
sys.path.insert(0, SOURCE)
os.environ["PYTHONPATH"] = SOURCE
