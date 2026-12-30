"""Safari, through ``safaridriver`` (W3C WebDriver: JSON over local HTTP).

What it cannot do that Chrome can is in the README: hold a request back,
hear the console from the start, and click with a real mouse.
"""
from __future__ import annotations

import http.client
import json
import socket
import subprocess
import threading
import time
from urllib.parse import quote

from line_browser import AIM, FIND, HELD, MOST_ANSWER, Browser, Left, Wanted
from line_requests import Failed, clean
from line_vm import no_stop_yet, small_environment, stop

#: The key WebDriver gives an element under.
_ELEMENT = "element-6066-11e4-a52e-4f735466cecf"

#: Clicks by script, for WebDriver's own click does nothing while another window
#: of the Mac is in front (https://bugs.webkit.org/show_bug.cgi?id=275326), and
#: says that it did. So the page can tell it from a person's: no such event is
#: trusted, and what needs a person (a file dialog, full screen) stays shut.
#: Gives "clicked" only once the thing itself got it.
_CLICK = "/* browser-line: click */" + AIM + """
let got = false;
const hear = (e) => { if (e.target === one) got = true; };
addEventListener("click", hear, true);
const send = (Kind, name, buttons) => one.dispatchEvent(new Kind(name, {
  bubbles: true, cancelable: true, composed: true, view: window, detail: 1,
  button: 0, buttons, isPrimary: true, pointerType: "mouse", ...at}));
try {
  if (!one.disabled) {
    send(PointerEvent, "pointerdown", 1);
    if (send(MouseEvent, "mousedown", 1)) one.focus({preventScroll: true});
    send(PointerEvent, "pointerup", 0);
    send(MouseEvent, "mouseup", 0);
  }
  // What is drawn (SVG) has no click() of its own.
  if (one.click) one.click(); else send(PointerEvent, "click", 0);
} finally { removeEventListener("click", hear, true); }
return got ? "clicked" : "unheard";
"""

#: Types as an edit of the page, not with WebDriver's own typing: that fills a
#: file field with whatever file of the Mac the text names, and takes some
#: characters for keys such as Command. A script can do neither.
_TYPE = "/* browser-line: type */" + HELD + """
const [field, text] = arguments;
let heard = held(field) === text;
const hear = () => { heard = true; };
field.addEventListener("input", hear);
field.focus();
if (field.select) field.select(); else getSelection().selectAllChildren(field);
if (text) document.execCommand("insertText", false, text);
else document.execCommand("delete");
field.removeEventListener("input", hear);
return heard && held(field) === text;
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


class Safari(Browser):
    """A window of Safari's own for automation, without the user's sign-ins."""

    name, bundle = "Safari", "com.apple.Safari"

    def __init__(self, wanted: Wanted) -> None:
        super().__init__(wanted)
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
                data = answer.read(MOST_ANSWER + 1)
            finally:
                end.cancel()
        except (OSError, http.client.HTTPException):
            raise Failed("the browser did not answer") from None
        finally:
            line.close()
        if len(data) > MOST_ANSWER:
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
                    [self.wanted.program, "-p", str(self._port)],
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
        try:
            left, top, width, height = self._room()
        except Failed:  # its first page is Safari's own: it may say nothing
            left, top, width, height = 0, 0, *self.size
        self._do("POST", "/window/rect", {"x": left, "y": top, "width": width,
                                          "height": height})
        got = self._do("GET", "/window/rect")
        if not isinstance(got, dict) or not all(
                type(got.get(x)) in (int, float) for x in ("width", "height")):
            raise Failed("the browser's answer makes no sense")
        self.size = int(got["width"]), int(got["height"])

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
        for line in heard if isinstance(heard, list) else []:
            if isinstance(line, str):
                self._hear(line)

    def _all(self, target: str) -> tuple[int, object]:
        if target.startswith("css:"):
            found = self._do("POST", "/elements", {
                "using": "css selector", "value": target[4:]})
        else:
            found = self._script(FIND, target)
        if not isinstance(found, list):
            raise Failed("the browser's answer makes no sense")
        if not found:
            return 0, None
        one = found[0].get(_ELEMENT) if isinstance(found[0], dict) else None
        return len(found), {_ELEMENT: self._text_of(one)}

    def _go(self, path: str) -> None:
        self._do("POST", "/url", {"url": self.address + path})

    def _hit(self, thing: object) -> object:
        return self._script(_CLICK, thing)

    def _write(self, thing: object, text: str) -> bool:
        return self._script(_TYPE, thing, text) is True

    def _shot(self) -> object:
        return self._do("GET", "/screenshot")


def _hang_up(line: socket.socket) -> None:
    try:
        line.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass  # it was over just now
