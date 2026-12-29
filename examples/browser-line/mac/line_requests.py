"""What the virtual machine may ask for, and nothing else.

Every byte that comes from the machine is hostile. A request is a small JSON
object: its ``do``, and for each ``do`` fixed fields, each a text with limits.
"""
from __future__ import annotations

import json
import re
import unicodedata

#: The longest request, in bytes.
LONGEST = 8192

_BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}")
_PATH = re.compile(r"/[!-~]{0,1999}")


class Refused(Exception):
    """Not allowed. The message goes to the machine: nothing of the Mac in it."""


class Failed(Exception):
    """Allowed, but it did not work. The message goes to the machine too;
    *why*, which may name things of the Mac, only to the screen and the log."""

    def __init__(self, message: str, why: str = "") -> None:
        super().__init__(message)
        self.why = why


def printable(text: str) -> bool:
    """No control characters, no line ends, and none of the private characters
    (U+E000 and on) that WebDriver takes for keys such as Command."""
    return all(c.isprintable() for c in text)


def clean(text: str, limit: int = 200) -> str:
    """*text* as one harmless line for the Terminal and the log: what could
    move the cursor, change colours, turn the writing around or sit on top of
    other letters is written out (``\\x1b``)."""
    shown = "".join(
        c if c.isprintable() and unicodedata.category(c)[0] != "M"
        else c.encode("unicode_escape").decode("ascii")
        for c in text[:limit])
    return shown[:limit] + ("..." if max(len(text), len(shown)) > limit else "")


def is_branch(text: str) -> bool:
    """A plain branch name: never an option, a range or a way out of refs/."""
    return bool(_BRANCH.fullmatch(text)) and ".." not in text


def _a_branch(text: str) -> bool:
    return is_branch(text)


def _a_path(text: str) -> bool:
    return bool(_PATH.fullmatch(text)) and "\\" not in text \
        and not text.startswith("//")


def _a_target(text: str) -> bool:
    return 0 < len(text) <= 200 and printable(text)


def _a_text(text: str) -> bool:
    return len(text) <= 500 and printable(text)


#: Each request with its fields: a check, and what to say when it fails.
FIELDS = {
    "test": {"branch": (_a_branch, "a branch name: letters, digits and . _ / -"
                                   ", at most 100, a letter or digit first")},
    "open": {"path": (_a_path, "a path that starts with one /, without spaces "
                               "or \\, at most 2000 characters")},
    "click": {"target": (_a_target, "1 to 200 characters on one line")},
    "type": {"target": (_a_target, "1 to 200 characters on one line"),
             "text": (_a_text, "at most 500 characters on one line, no keys "
                               "such as Enter")},
    "picture": {},
    "text": {},
    "console": {},
    "done": {},
}


def read(raw: str) -> dict[str, str]:
    """The request in *raw*, or `Refused` when it is not exactly one of those
    above."""
    if len(raw.encode("utf-8", "surrogatepass")) > LONGEST:
        raise Refused("the request is too long")
    try:
        request = json.loads(raw)
    except (ValueError, RecursionError):
        raise Refused("the request is not JSON") from None
    if not isinstance(request, dict) or not isinstance(request.get("do"), str):
        raise Refused("the request is not an object with a do")
    fields = FIELDS.get(request["do"])
    if fields is None:
        raise Refused(f"there is no request called {clean(request['do'], 40)}")
    if set(request) != {"do", *fields}:
        raise Refused(f"{request['do']} takes exactly these fields: "
                      f"{', '.join(fields) or 'none'}")
    for name, (fits, rule) in fields.items():
        if not isinstance(request[name], str) or not fits(request[name]):
            raise Refused(f"{name} must be {rule}")
    return request
