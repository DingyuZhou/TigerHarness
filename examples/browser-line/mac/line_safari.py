"""Safari, through ``safaridriver`` (W3C WebDriver: JSON over local HTTP).

What the machine asked for goes to Safari as data, an argument of the fixed
scripts below, and never as a script. The page is hostile as well: what it
says is checked for its kind and size, and handed on as text.
"""
from __future__ import annotations

import base64
import http.client
import json
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from urllib.parse import quote

from line_requests import Failed, clean
from line_vm import no_stop_yet, small_environment, stop

#: The key WebDriver gives an element under.
_ELEMENT = "element-6066-11e4-a52e-4f735466cecf"
_MOST_ANSWER = 40_000_000
_MOST_TEXT = 100_000
_MOST_HEARD = 200

#: The things on the page that a person would call by these words.
_FIND = """/* browser-line: find */
const plain = (x) => String(x || "").replace(/\\s+/g, " ").trim().toLowerCase();
const wanted = plain(arguments[0]);
const names = (e) => [
  e.getAttribute("aria-label"), e.innerText, e.placeholder, e.title,
  ["button", "submit", "reset"].includes(e.type) ? e.value : "",
  ...Array.from(e.labels || [], (label) => label.innerText)];
return Array.from(document.querySelectorAll(
  "a[href], button, input, select, textarea, summary, [role=button], " +
  "[role=link], [role=tab], [role=menuitem], [role=checkbox], [onclick], " +
  "[contenteditable=true]"))
  .filter((e) => e.getClientRects().length && names(e).map(plain).includes(wanted))
  .slice(0, 50);
"""

#: Types as an edit of the page, not with WebDriver's own typing: that fills a
#: file field with whatever file of the Mac the text names, and takes some
#: characters for keys such as Command. A script can do neither.
_TYPE = """/* browser-line: type */
const [field, text] = arguments;
field.focus();
if (field.select) field.select(); else getSelection().selectAllChildren(field);
if (text) document.execCommand("insertText", false, text);
else document.execCommand("delete");
return (field.select ? field.value : field.innerText) === text;
"""

_TEXT = """/* browser-line: text */
return document.body ? document.body.innerText.slice(0, arguments[0]) : "";
"""

#: Puts itself into the page once, then gives what it has heard since the last
#: time. What it misses is in the README.
_CONSOLE = """/* browser-line: console */
const key = "__browserLineHeard";
if (!window[key]) {
  const heard = [];
  Object.defineProperty(window, key, {value: heard});
  const note = (kind, make) => {
    try {
      if (heard.length < 100) heard.push(kind + ": " + String(make()).slice(0, 500));
    } catch (e) { heard.push(kind + ": (cannot be shown)"); }
  };
  for (const kind of ["error", "warn"]) {
    const real = console[kind];
    console[kind] = function (...words) {
      note(kind, () => words.map(String).join(" "));
      return real.apply(console, words);
    };
  }
  addEventListener("error", (e) => note("error", () => e.message
    ? e.message + " (" + e.filename + ":" + e.lineno + ")"
    : "could not load " + (e.target.src || e.target.href)), true);
  addEventListener("unhandledrejection",
    (e) => note("error", () => "unhandled rejection: " + e.reason));
}
return window[key].splice(0);
"""


class Left(Exception):
    """The page is no longer at the allowed address. The message says where
    it is: that is for the Mac alone, for an address can hold a secret."""


class Safari:
    """One clean window. Every step ends with a look at where the page is."""

    def __init__(self, driver: str, address: str) -> None:
        self.driver, self.address = driver, address
        #: When the request being worked on has to be over.
        self.until = 0.0
        self.heard: list[str] = []
        self._process: subprocess.Popen | None = None
        self._session = self._window = ""
        self._port = 0

    def _call(self, method: str, path: str, body: dict | None = None) -> object:
        """The driver's answer to one command, by ``self.until`` at the
        latest."""
        left = self.until - time.monotonic()
        if left <= 0:
            raise Failed("the browser took too long")
        line = http.client.HTTPConnection("localhost", self._port, timeout=left)
        try:
            line.connect()
            # The timeout above is for each read. This one is for the call.
            end = threading.Timer(left, _hang_up, [line.sock])
            end.daemon = True
            end.start()
            try:
                line.request(method, path,
                             None if body is None else json.dumps(body),
                             {"Content-Type": "application/json; charset=utf-8"})
                answer = line.getresponse()
                data = answer.read(_MOST_ANSWER + 1)
            finally:
                end.cancel()
        except (OSError, http.client.HTTPException):
            raise Failed("the browser did not answer") from None
        finally:
            line.close()
        if len(data) > _MOST_ANSWER:
            raise Failed("the browser's answer is too long")
        try:
            value = json.loads(data)["value"]
        except (ValueError, RecursionError, LookupError, TypeError):
            raise Failed("the browser's answer makes no sense") from None
        if answer.status != 200:
            error = value if isinstance(value, dict) else {}
            raise Failed(clean(f"the browser says: {error.get('error')}"),
                         str(error.get("message")))
        return value

    def _do(self, method: str, path: str, body: dict | None = None) -> object:
        return self._call(method, f"/session/{self._session}{path}", body)

    def _script(self, script: str, *arguments: object) -> object:
        return self._do("POST", "/execute/sync",
                        {"script": script, "args": list(arguments)})

    def start(self) -> None:
        """Start the driver and have it open its window."""
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self._port = free.getsockname()[1]
        try:
            with no_stop_yet():
                self._process = subprocess.Popen(
                    [self.driver, "-p", str(self._port)],
                    env=small_environment("LANG"), cwd="/",
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            raise Failed("the browser's driver does not start") from None
        while True:
            if self._process.poll() is not None:
                raise Failed("the browser's driver ended at once")
            try:
                self._call("GET", "/status")
                break
            except Failed:
                if time.monotonic() > self.until:
                    raise
                time.sleep(0.1)
        made = self._call("POST", "/session", {"capabilities": {
            "alwaysMatch": {"browserName": "safari"}}})
        if not isinstance(made, dict) \
                or not isinstance(made.get("sessionId"), str):
            raise Failed("the browser gave no session")
        self._session = quote(made["sessionId"], safe="")
        self._do("POST", "/timeouts",
                 {"pageLoad": 30_000, "script": 10_000, "implicit": 0})
        self._window = self._text_of(self._do("GET", "/window"))

    def stop(self) -> None:
        """Close the window and end the driver, whatever state they are in."""
        if self._process is None:
            return
        self.until = time.monotonic() + 5
        try:
            if self._session:
                self._do("DELETE", "")
        except Failed:
            pass  # the driver goes next, and its window with it
        finally:
            stop(self._process, 2)
            self._process, self._session = None, ""

    @staticmethod
    def _text_of(value: object) -> str:
        if not isinstance(value, str):
            raise Failed("the browser's answer makes no sense")
        return value

    def check(self) -> None:
        """Close every other window, and raise `Left` unless ours is at the
        allowed address."""
        windows = self._do("GET", "/window/handles")
        if not isinstance(windows, list) or self._window not in windows:
            raise Left("a window that is gone")
        for other in windows:
            if other != self._window:
                self._do("POST", "/window", {"handle": other})
                self._do("DELETE", "/window")
                self._do("POST", "/window", {"handle": self._window})
        url = self._text_of(self._do("GET", "/url"))
        if not url.startswith(f"{self.address}/"):
            raise Left(clean(url))

    def _listen(self) -> None:
        heard = self._script(_CONSOLE)
        if isinstance(heard, list):
            self.heard += [clean(x, 600) for x in heard if isinstance(x, str)]
            del self.heard[_MOST_HEARD:]

    def _step(self, action: Callable[..., object], *words: str) -> object:
        """Do *action* on a page that is at the allowed address before it and
        after it. What it gave is handed on only then."""
        if action != self._open:
            self.check()
            self._listen()
        try:
            given = action(*words)
        finally:
            self.check()
        self._listen()
        return given

    def _find(self, target: str) -> dict[str, str]:
        """The one thing called *target* (or ``css:...``)."""
        if target.startswith("css:"):
            found = self._do("POST", "/elements", {
                "using": "css selector", "value": target[4:]})
        else:
            found = self._script(_FIND, target)
        if not isinstance(found, list):
            raise Failed("the browser's answer makes no sense")
        if len(found) != 1:
            raise Failed(f"{len(found) or 'nothing'} on this page "
                         f"{'are' if found else 'is'} called {clean(target)}"
                         + (": say which with css:..." if found else ""))
        one = found[0].get(_ELEMENT) if isinstance(found[0], dict) else None
        return {_ELEMENT: self._text_of(one)}

    def _open(self, path: str) -> None:
        self._do("POST", "/url", {"url": self.address + path})

    def _click(self, target: str) -> None:
        one = quote(self._find(target)[_ELEMENT], safe="")
        self._do("POST", f"/element/{one}/click", {})

    def _type(self, target: str, text: str) -> None:
        if self._script(_TYPE, self._find(target), text) is not True:
            raise Failed("the field does not hold that text now: too long for "
                         "it, or not a field to type in")

    def _picture(self) -> str:
        picture = self._text_of(self._do("GET", "/screenshot"))
        try:
            data = base64.b64decode(picture, validate=True)
        except ValueError:
            data = b""
        if not data.startswith(b"\x89PNG\r\n"):
            raise Failed("the browser gave no picture")
        return picture

    def _read(self) -> str:
        return self._text_of(self._script(_TEXT, _MOST_TEXT))[:_MOST_TEXT]

    def open(self, path: str) -> None:
        """Go to *path* of the allowed address."""
        self._step(self._open, path)

    def click(self, target: str) -> None:
        """Click the one thing called *target*."""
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
        heard, self.heard = self.heard, []
        return "\n".join(heard)


def _hang_up(line: socket.socket) -> None:
    try:
        line.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass  # it was over just now
