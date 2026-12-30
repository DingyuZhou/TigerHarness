"""What the program asks of a browser, whichever it is.

Each browser is a file of its own, with one class made from `Browser`. A third
one needs its file, and its name and program in settings.py (``BROWSERS``
and the settings).

What the machine asked for goes to a page as data, an argument of the fixed
scripts below, and never as a script. The page is hostile as well: what it
says is checked for its kind and size, and handed on as text.
"""
from __future__ import annotations

import base64
import contextlib
import time
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from .front import keeps_its_place
from .requests import Failed, clean

#: The most a browser may answer at once, in bytes.
MOST_ANSWER = 40_000_000
_MOST_TEXT = 100_000
_MOST_HEARD = 200
#: How long after a step a new page has begun to load, in seconds.
SETTLE = 0.3

#: The things on the page that a person would call by these words.
FIND = """/* test-bridge: find */
const plain = (x) => String(x || "").replace(/\\s+/g, " ").trim().toLowerCase();
const wanted = plain(arguments[0]);
const names = (e) => [
  e.getAttribute("aria-label"), e.innerText, e.placeholder, e.title,
  ["button", "submit", "reset"].includes(e.type) ? e.value : "",
  ...Array.from(e.labels || [], (label) => label.innerText),
  // Without the choices of a list that stands in its label.
  ...Array.from(e.labels || [], (label) => Array.from(label.childNodes)
    .filter((n) => !n.contains(e)).map((n) => n.textContent).join(" "))];
return Array.from(document.querySelectorAll(
  "a[href], button, input, select, textarea, summary, [role=button], " +
  "[role=link], [role=tab], [role=menuitem], [role=checkbox], [onclick], " +
  "[contenteditable=true]"))
  .filter((e) => e.getClientRects().length && names(e).map(plain).includes(wanted))
  .slice(0, 50);
"""

#: Where to click `one`: `at`, once it is in sight and nothing lies over it.
#: The start of each browser's own script for a click.
AIM = """
const [one] = arguments;
if (one instanceof HTMLSelectElement) return "choices";
one.scrollIntoView({block: "center", inline: "center", behavior: "instant"});
const box = one.getClientRects()[0];
if (!box) return "covered";
const at = {clientX: box.left + box.width / 2, clientY: box.top + box.height / 2};
const top = document.elementFromPoint(at.clientX, at.clientY);
if (![one, ...(one.labels || [])].some((e) => e.contains(top))) return "covered";
"""

#: What a field holds. In one that takes any writing, a browser puts another
#: kind of space where two meet, and a line end last.
HELD = """
const held = (f) => f.select ? f.value
  : f.innerText.replace(/\\u00a0/g, " ").replace(/\\n$/, "");
"""

#: Why a click did not happen, by the word a script gives.
_NO_CLICK = {
    "covered": "not clicked: something else lies over it, or it is not to be "
               "seen",
    "unheard": "not clicked: it got no click. It may be switched off "
               "(disabled), or the page took it away",
    "choices": "not clicked: it is a list to choose from. Use type, with the "
               "words of a choice",
}

#: Fills what has no text to type: a list to choose from, and the fields for a
#: date, a time, a colour or a number on a line. Gives null for other things.
_SET = """/* test-bridge: set */
const [field, text] = arguments;
const plain = (x) => x.replace(/\\s+/g, " ").trim();
// By itself, or with the group or the part of a form that it is in.
const off = (e) => e.matches(":disabled");
let value = text;
if (field instanceof HTMLSelectElement) {
  const found = Array.from(field.options).filter((o) => plain(o.label) === plain(text));
  if (found.length !== 1 || off(found[0])) return false;
  value = found[0].value;
} else if (!(field instanceof HTMLInputElement) || !["date", "month", "week",
    "time", "datetime-local", "color", "range"].includes(field.type)) return null;
// A colour is kept in small letters.
if (field.type === "color") value = text.toLowerCase();
if (off(field) || field.readOnly) return false;
field.focus();
// Not `field.value =`: some pages put a setter of their own before it.
Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field), "value")
  .set.call(field, value);
for (const kind of ["input", "change"])
  field.dispatchEvent(new Event(kind, {bubbles: true}));
return field.value === value;
"""

_TEXT = """/* test-bridge: text */
return document.body ? document.body.innerText.slice(0, arguments[0]) : "";
"""

_LOADED = """/* test-bridge: loaded */
return document.readyState === "complete";
"""

#: The room for a window: where it starts, and how much there is.
_ROOM = """/* test-bridge: room */
return [screen.availLeft || 0, screen.availTop || 0,
        screen.availWidth, screen.availHeight];
"""


class Left(Exception):
    """The page is no longer at an allowed address. The message says where
    it is: that is for the Mac alone, for an address can hold a secret."""


class Wanted(NamedTuple):
    """What the settings say about a browser."""
    program: str
    #: The address of the site, and the others that a page may load from and
    #: go to.
    address: str
    others: tuple[str, ...]
    size: tuple[int, int]
    shown: bool
    #: A new folder for all it keeps, which goes at the end.
    folder: Path


class Browser:
    """One clean window. Every step ends with a look at where the page is."""

    #: What a person calls it, and what macOS does.
    name = bundle = ""

    def __init__(self, wanted: Wanted) -> None:
        self.wanted, self.address = wanted, wanted.address
        #: Whether a window of it can come in front of the person.
        self.in_sight = True
        #: The size its window got.
        self.size = wanted.size
        #: When the request being worked on has to be over.
        self.until = 0.0
        self.heard: list[str] = []

    # What each browser does in its own way.

    def start(self) -> None:
        """Start the browser, with an empty page in a window of `size`."""
        raise NotImplementedError

    def stop(self) -> None:
        """Close it and all it started, whatever state it is in."""
        raise NotImplementedError

    def check(self) -> None:
        """Close every other window, and raise `Left` unless ours is at an
        allowed address."""
        raise NotImplementedError

    def _script(self, script: str, *arguments: object) -> object:
        """What the fixed *script* gives in the page."""
        raise NotImplementedError

    def _all(self, target: str) -> tuple[int, object]:
        """How many things are called *target* (or ``css:...``), and the first
        of them, as `_script` takes it."""
        raise NotImplementedError

    def _go(self, path: str) -> None:
        raise NotImplementedError

    def _hit(self, thing: object) -> object:
        """Click *thing*: "clicked" once it got the click, or a word of
        `_NO_CLICK`."""
        raise NotImplementedError

    def _write(self, thing: object, text: str) -> bool:
        """Put *text* in place of what *thing* holds: whether it does now."""
        raise NotImplementedError

    def _shot(self) -> object:
        """A PNG of the window, in base64."""
        raise NotImplementedError

    def _listen(self) -> None:
        """Hear what the page's console got, where nothing tells it."""

    # What they have in common.

    def _allowed(self, url: str) -> bool:
        """Whether the settings let a page load from *url* and go there."""
        return url.startswith(tuple(
            f"{x}/" for x in (self.address, *self.wanted.others)))

    def _hear(self, line: str) -> None:
        if len(self.heard) < _MOST_HEARD:
            self.heard.append(clean(line, 600))
        elif len(self.heard) == _MOST_HEARD:
            self.heard.append("(there was more, and it was not kept)")

    def _room(self) -> tuple[int, int, int, int]:
        """Where on the screen the window goes: left, top, and as much of the
        settings' size as there is room for."""
        room = self._script(_ROOM)
        if not isinstance(room, list) or len(room) != 4 or not all(
                type(x) in (int, float) and abs(x) < 100_000 for x in room):
            raise Failed("the browser's answer makes no sense")
        left, top, width, height = map(int, room)
        return left, top, min(self.size[0], width), min(self.size[1], height)

    def _settle(self, seconds: float) -> bool:
        """Wait until the page has loaded: whether it did in *seconds*."""
        end = min(time.monotonic() + seconds, self.until)
        while time.monotonic() < end:
            try:
                if self._script(_LOADED) is True:
                    return True
            except Failed:
                pass  # between two pages
            time.sleep(0.05)
        return False

    def _rest(self) -> None:
        """Let what a step set off begin, and load. A link's page comes a
        moment after the click: without this the next request would still see
        the old one."""
        time.sleep(SETTLE)
        self._settle(10)

    def _step(self, action: Callable[..., object], *words: str) -> object:
        """Do *action* on a page that is at an allowed address before it and
        after it. What it gave is handed on only then."""
        if action != self._go:
            self.check()
            self._listen()
        try:
            given = action(*words)
        finally:
            self.check()
        self._listen()
        return given

    def _find(self, target: str) -> object:
        """The one thing called *target* (or ``css:...``)."""
        found, one = self._all(target)
        if found != 1:
            raise Failed(f"{found or 'nothing'} on this page "
                         f"{'are' if found else 'is'} called {clean(target)}"
                         + (": say which with css:..." if found else ""))
        return one

    def _click(self, target: str) -> None:
        said = self._hit(self._find(target))
        if said != "clicked":
            raise Failed(_NO_CLICK.get(said if isinstance(said, str) else "",
                                       "the browser's answer makes no sense"))
        self._rest()

    def _type(self, target: str, text: str) -> None:
        field = self._find(target)
        done = self._script(_SET, field, text)
        if done is None:
            done = self._write(field, text)
        if done is not True:
            raise Failed("the field does not hold that text now: too long for "
                         "it, not a field to type in, or no such choice")
        self._rest()  # some lists lead to another page

    def _picture(self) -> str:
        picture = self._shot()
        try:
            data = base64.b64decode(picture, validate=True)
        except (ValueError, TypeError):
            data = b""
        if not data.startswith(b"\x89PNG\r\n"):
            raise Failed("the browser gave no picture")
        return picture

    def _read(self) -> str:
        text = self._script(_TEXT, _MOST_TEXT)
        if not isinstance(text, str):
            raise Failed("the browser's answer makes no sense")
        return text[:_MOST_TEXT]

    def behind(self) -> contextlib.AbstractContextManager:
        """The program in front of the person now is so again after this, if a
        window of this browser came before it."""
        return keeps_its_place(self.bundle) if self.in_sight \
            else contextlib.nullcontext()

    # The requests.

    def open(self, path: str) -> None:
        """Go to *path* of the site."""
        self._step(self._go, path)

    def click(self, target: str) -> None:
        """Click the one thing called *target*. A page may open a window with
        it, in front of all others, before `check` closes that."""
        with self.behind():
            self._step(self._click, target)

    def type(self, target: str, text: str) -> None:
        """Empty the field called *target* and type *text* into it."""
        self._step(self._type, target, text)

    def picture(self) -> str:
        """What the window shows: a PNG, in base64."""
        return self._step(self._picture)

    def text(self) -> str:
        """The words on the page."""
        return self._step(self._read)

    def console(self) -> str:
        """The errors and warnings since the last time, a line for each."""
        self._step(lambda: None)
        # Another thread may hear more meanwhile.
        heard = self.heard[:]
        del self.heard[:len(heard)]
        return "\n".join(heard)
