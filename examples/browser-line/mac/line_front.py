"""Who is in front on the Mac. A browser that starts may take the place of the
program that the person works in: then that one gets it back.

macOS's own two commands do it, and neither asks for a permission. Where they
are missing, nothing happens.
"""
from __future__ import annotations

import contextlib
import re
from collections.abc import Iterator

from line_requests import Failed
from line_vm import run

_LSAPPINFO, _OPEN = "/usr/bin/lsappinfo", "/usr/bin/open"


def _say(*words: str) -> str:
    """What a command says, or nothing."""
    try:
        return run(list(words), seconds=5, most=10_000)[1].decode(
            "utf-8", "replace")
    except (OSError, Failed):
        return ""


def _in_front() -> str:
    """macOS's name for the program in front, such as com.apple.Terminal."""
    number = _say(_LSAPPINFO, "front").strip()
    if not re.fullmatch(r"ASN:[0-9a-fx:-]+", number):
        return ""
    # Some versions of macOS print the number's second half without the 0x
    # that they ask for.
    number = re.sub("-(?!0x)", "-0x", number)
    # "CFBundleIdentifier"="com.apple.Terminal"
    found = re.search(r'="([A-Za-z0-9.-]+)"', _say(
        _LSAPPINFO, "info", "-only", "bundleid", number))
    return found[1] if found else ""


@contextlib.contextmanager
def keeps_its_place(browser: str) -> Iterator[None]:
    """Whatever is in front now is so again afterwards, if *browser* (its
    name for macOS) came before it."""
    before = _in_front()
    try:
        yield
    finally:
        if before and before != browser and _in_front() == browser:
            _say(_OPEN, "-b", before)
