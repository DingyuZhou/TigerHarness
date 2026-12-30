"""What the virtual machine may ask for, and nothing else.

Every byte that comes from the machine is hostile. A request is a small JSON
object: its ``do``, and for each ``do`` fixed fields, each with limits.
"""
from __future__ import annotations

import json
import re
import unicodedata

#: The longest request, in bytes.
LONGEST = 8192

_BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}")
_PATH = re.compile(r"/[!-~]{0,1999}")
#: The name of a connector, in connectors.toml and in a request.
CONNECTOR = r"[a-z0-9][a-z0-9-]{0,39}"
#: Letters, says Unicode, that show as nothing or as a space.
_BLANK = "\u115f\u1160\u2800\u3164\uffa0"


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
    """*text* as one harmless line: what could move the cursor, change
    colours, turn the writing around, sit on top of other letters or look like
    empty space is written out (``\\x1b``)."""
    shown = "".join(
        c if c.isprintable() and unicodedata.category(c)[0] != "M"
        and c not in _BLANK
        else c.encode("unicode_escape").decode("ascii")
        for c in text[:limit])
    shown = shown.replace("  ", " \\x20")
    return shown[:limit] + ("..." if max(len(text), len(shown)) > limit else "")


def _columns(text: str) -> int:
    return sum(1 if unicodedata.east_asian_width(c) in ("Na", "N", "H") else 2
               for c in text)


def fit(text: str, room: int) -> str:
    """*text*, cleaned, in at most *room* columns: a longer one would go on in
    the next row, and could look like a line of this program there. Its middle
    goes, for a path says most at its end."""
    text = clean(text, 1000)
    if _columns(text) <= room:
        return text
    head = tail = ""
    for one, other in zip(text, reversed(text)):
        if _columns(head + one + tail) > room - 3:
            break
        head += one
        if _columns(head + other + tail) > room - 3:
            break
        tail = other + tail
    return f"{head}...{tail}"


def is_branch(text: str) -> bool:
    """A plain branch name: never an option, a range or a way out of refs/."""
    return bool(_BRANCH.fullmatch(text)) and ".." not in text


def _a_branch(text: str) -> bool:
    return is_branch(text)


def _a_browser(text: str) -> bool:
    return bool(re.fullmatch(r"[a-z]{1,20}", text))


def _a_path(text: str) -> bool:
    return bool(_PATH.fullmatch(text)) and "\\" not in text \
        and not text.startswith("//")


def _a_target(text: str) -> bool:
    return 0 < len(text) <= 200 and printable(text)


def _a_text(text: str) -> bool:
    return len(text) <= 500 and printable(text)


def _a_connector(text: str) -> bool:
    return bool(re.fullmatch(CONNECTOR, text))


def _texts(given: list) -> bool:
    return len(given) <= 10 and all(
        isinstance(x, str) and len(x) <= 200 and printable(x) for x in given)


#: Which connector, and its inputs.
_CONNECTOR = {"name": (_a_connector, "a connector's name, such as fill-data"),
              "inputs": (_texts, "at most 10 texts, each at most 200 "
                                 "characters on one line")}


#: What `is_branch` takes, in words.
BRANCH = ("plain letters (a-z, A-Z), digits and . _ / -, at most 100, a "
          "letter or digit first")
#: What the settings may switch off, each by its name in a request, and the one
#: that is off until a person switches it on.
ACTIONS = ("open", "click", "type", "text", "console", "picture", "live",
           "run")
REMOTE = "chrome-remote-control"

#: Each request with its fields: a check, and what to say when it fails.
FIELDS = {
    "test": {"branch": (_a_branch, f"a branch name: {BRANCH}"),
             "browser": (_a_browser, "a browser's name, such as chrome")},
    "open": {"path": (_a_path, "a path that starts with one /, without spaces "
                               "or \\, at most 2000 characters")},
    "click": {"target": (_a_target, "1 to 200 characters on one line")},
    "type": {"target": (_a_target, "1 to 200 characters on one line"),
             "text": (_a_text, "at most 500 characters on one line, no keys "
                               "such as Enter")},
    "actions": {},
    "run": _CONNECTOR,
    "live": _CONNECTOR,
    "picture": {},
    "text": {},
    "console": {},
    REMOTE: {},
    "done": {},
}
#: What a request may leave out: the settings say it then.
_MAY_MISS = {("test", "browser")}


def read(raw: str) -> dict:
    """The request in *raw*, or `Refused` when it is not exactly one of those
    above. Each field is a text; only ``inputs`` is a list of them."""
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
    needed = {x for x in fields if (request["do"], x) not in _MAY_MISS}
    if not {"do", *needed} <= set(request) <= {"do", *fields}:
        raise Refused(f"{request['do']} takes exactly these fields: "
                      f"{', '.join(fields) or 'none'}")
    for name, (fits, rule) in fields.items():
        if name not in request:
            continue
        kind = list if name == "inputs" else str
        if not isinstance(request[name], kind) or not fits(request[name]):
            raise Refused(f"{name} must be {rule}")
    return request
