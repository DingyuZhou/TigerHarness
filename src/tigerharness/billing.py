"""Moved to ``vendors/claude/billing.py`` (ADR 0019, section 6)."""
import sys

from tigerharness.vendors.claude import billing

sys.modules[__name__] = billing
