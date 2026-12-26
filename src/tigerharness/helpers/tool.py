"""The vendor's tool a helper's session runs in, and the lead's sorter:
its adapter (ADR 0019), which holds all that is the vendor's own."""
# no logger: names only.
from __future__ import annotations

from pathlib import Path

from .. import vendors
from ..vendors.answers import Helper

#: No setting names another vendor for a helper.
VENDOR = vendors.DEFAULT_VENDOR
TOOL = vendors.adapter(VENDOR)
HELPER: Helper = TOOL.helper  # type: ignore[assignment]
#: The tool's name for a person, its plan's, its program's, and its backend.
TITLE, PLAN = TOOL.title, TOOL.plan or TOOL.title
PROGRAM, BACKEND = vendors.VENDORS[VENDOR].cli, vendors.VENDORS[VENDOR].backend


def settings_path(clone: Path) -> Path:
    """The tool's own settings of the clone, which git does not track."""
    return clone / HELPER.settings
