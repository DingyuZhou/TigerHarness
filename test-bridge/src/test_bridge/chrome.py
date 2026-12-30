"""Chrome, without ``chromedriver``: the DevTools protocol, over two pipes.

``--remote-debugging-pipe`` has Chrome read messages from file 3 and write
them to file 4: JSON, each ended by a zero byte. No port opens, and only this
program is at the other end. The commands and events are in
https://chromedevtools.github.io/devtools-protocol/ .

Two things hold a request to an address that the settings do not name back.
Chrome resolves no other name and connects to no other number or port
(``--host-resolver-rules``): that is the wall, for WebSockets and workers too.
And it asks about each request first (``Fetch``), which stops a page from
leaving and says in the console what was held back.

A client of the live line (live.py) may use this Chrome too, in a session of
its own. Both of these hold for its pages as well.
"""
from __future__ import annotations

import contextlib
import itertools
import json
import os
import select
import subprocess
import threading
import time
from collections.abc import Callable
from typing import NamedTuple, Protocol
from urllib.parse import urlsplit

from .browser import AIM, FIND, HELD, MOST_ANSWER, Browser, Left, Wanted
from .line import MOST_MESSAGE
from .requests import Failed, clean
from .vm import no_stop_yet, small_environment, stop

#: A page that has Chrome say more than this is stopped: so many messages in so
#: many seconds.
_MOST_MESSAGES, _WHILE = 20_000, 10

#: What the page gets no part of: a script of ours runs next to the page's in a
#: world of its own, where the page cannot change what words mean. From there,
#: and only from there, `_HEARD` tells this program something.
_WORLD, _HEARD = "test-bridge", "testBridgeHeard"

#: Parts of Chrome that would show a person a question, or have macOS ask one
#: (for Bluetooth, for the screen): the page does not find them.
_WITHOUT = ("EyeDropperAPI,FedCm,GetDisplayMedia,Serial,WebBluetooth,WebHID,"
            "WebShare,WebUSB")

_SWITCHES = (
    "--remote-debugging-pipe", "--no-startup-window", "--no-first-run",
    "--no-default-browser-check", "--enable-automation",
    # Nobody is there to answer. macOS would ask for the keychain, too.
    "--deny-permission-prompts", "--use-mock-keychain",
    "--password-store=basic", "--disable-search-engine-choice-screen",
    f"--disable-blink-features={_WITHOUT}",
    # Straight to the addresses, or a proxy would ask for the others.
    "--no-proxy-server", "--webrtc-ip-handling-policy=disable_non_proxied_udp",
    # Nothing that Chrome does for itself.
    "--disable-background-networking", "--disable-component-update",
    "--disable-sync", "--disable-extensions", "--disable-default-apps",
    "--disable-domain-reliability", "--metrics-recording-only",
    "--disable-breakpad", "--mute-audio",
    "--disable-features=MediaRouter,DialMediaRouteProvider,OptimizationHints,"
    # The last one: Chrome for the Mac links its own program into a copy of its
    # app at each start, to outlive an update. macOS most likely takes that for
    # the Terminal changing an app, and shows a banner. Waking the updater may
    # do the same; it still wakes by itself.
    "Translate,Prerender2,MacAppCodeSignClone", "--disable-updater-scheduler",
    # Chrome drops keys and clicks for a page that it has not painted yet: a
    # new window on a busy computer (5 of 56 on GitHub, none of 56 with this).
    "--allow-pre-commit-input",
    # A window behind others goes on as if it were in front.
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
    "--disable-background-timer-throttling")

#: In each page before its own scripts, and in their world: takes away what
#: would bring something in front of the person, and says so in the console.
#: For a site that means no harm: a page can find ways round it.
_QUIET = """(() => {
  const say = console.warn.bind(console, "blocked: the page asked for");
  const put = (thing, name, value) => {
    if (thing && name in thing) Object.defineProperty(thing, name,
      {value, writable: true, configurable: true});
  };
  const real = window.open;
  const here = (name) => ["", "_self", "_top", "_parent"].includes(name.toLowerCase())
    || !!document.querySelector(`iframe[name="${CSS.escape(name)}"]`);
  put(window, "open", (url, name = "_blank", ...more) => {
    if (name !== "" && here(String(name))) return real.call(window, url, name, ...more);
    say("another window");
    return null;
  });
  for (const [kind, what] of [["click", "a[target], area[target]"], ["submit", "form[target]"]])
    addEventListener(kind, (e) => {
      const one = e.composedPath().find((x) => x.matches && x.matches(what));
      if (!one || e.defaultPrevented || here(one.getAttribute("target"))) return;
      e.preventDefault();
      say("another window");
    });
  if (window.navigation) navigation.addEventListener("navigate", (e) => {
    const kind = new URL(e.destination.url).protocol;
    if (!e.cancelable || /^(https?|about|blob|data|javascript):$/.test(kind)) return;
    e.preventDefault();
    say("another program, for " + kind);
  });
  put(window, "print", () => say("the printer"));
  put(window, "focus", () => {});
  for (const name of ["requestFullscreen", "webkitRequestFullscreen", "webkitRequestFullScreen"])
    put(Element.prototype, name, () => {
      say("the whole screen");
      return Promise.reject(new TypeError("Permissions check failed"));
    });
  const no = (thing, name, what) => put(thing, name, () => {
    say(what);
    return Promise.reject(new DOMException("refused", "NotAllowedError"));
  });
  no(Element.prototype, "requestPointerLock", "the mouse pointer");
  no(HTMLVideoElement.prototype, "requestPictureInPicture", "another window");
  no(window.documentPictureInPicture, "requestWindow", "another window");
  for (const kind of [HTMLInputElement, HTMLSelectElement])
    put(kind.prototype, "showPicker", () => say("a picker"));
})();"""

#: What our page is told so that the steps work in it.
_STEPS = (
    ("Page.enable", {}),
    ("Runtime.enable", {}),
    ("Log.enable", {}),
    ("Runtime.addBinding", {"name": _HEARD, "executionContextName": _WORLD}),
    ("Emulation.setFocusEmulationEnabled", {"enabled": True}),
)
#: What every page and every frame of its own process is told before it starts:
#: the same, and what answers in a person's place. A client of the live line
#: does that itself, so while there is one our page has the steps alone.
_SETUP = (
    *_STEPS,
    ("Page.setInterceptFileChooserDialog", {"enabled": True, "mode": "cancel"}),
    ("WebAuthn.enable", {"enableUI": False}),
    ("Page.addScriptToEvaluateOnNewDocument",
     {"source": _QUIET, "runImmediately": True}),
    ("Target.setAutoAttach", {
        "autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True,
        "filter": [{"type": "iframe"}]}),
)

_CSS = """/* test-bridge: css */
return Array.from(document.querySelectorAll(arguments[0])).slice(0, 50);
"""

#: Gives the place to click, and tells once the thing itself got the click.
_READY_TO_CLICK = "/* test-bridge: click */" + AIM + """
const word = arguments[1];
const hear = (e) => {
  if (!e.isTrusted || !e.composedPath().includes(one)) return;
  removeEventListener("click", hear, true);
  testBridgeHeard(word);
};
addEventListener("click", hear, true);
return [at.clientX, at.clientY];
"""

#: Goes into a field and marks all it holds. Gives how much that is, or -1 for
#: what is no field to type in, such as one for a file.
_READY_TO_TYPE = """/* test-bridge: focus */
const [field] = arguments;
const plain = field instanceof HTMLTextAreaElement
  || field instanceof HTMLInputElement
  && ["text", "search", "url", "tel", "email", "password", "number"].includes(field.type);
if (plain ? field.disabled || field.readOnly : !field.isContentEditable) return -1;
field.focus();
if (field.getRootNode().activeElement !== field) return -1;
if (plain) field.select(); else getSelection().selectAllChildren(field);
return (plain ? field.value : field.innerText).length;
"""

#: Whether Chrome shows a page of its own in the place of one that failed.
_ERROR = """/* test-bridge: error */
return location.protocol === "chrome-error:";
"""

_HOLDS = "/* test-bridge: holds */" + HELD + """
return held(arguments[0]) === arguments[1];
"""

#: The keys of a US keyboard with no letter: both characters, and the names.
_KEYS = {char: (code, number, char != pair[0]) for pair, code, number in (
    ("1!", "Digit1", 49), ("2@", "Digit2", 50), ("3#", "Digit3", 51),
    ("4$", "Digit4", 52), ("5%", "Digit5", 53), ("6^", "Digit6", 54),
    ("7&", "Digit7", 55), ("8*", "Digit8", 56), ("9(", "Digit9", 57),
    ("0)", "Digit0", 48), ("-_", "Minus", 189), ("=+", "Equal", 187),
    ("[{", "BracketLeft", 219), ("]}", "BracketRight", 221),
    ("\\|", "Backslash", 220), (";:", "Semicolon", 186), ("'\"", "Quote", 222),
    (",<", "Comma", 188), (".>", "Period", 190), ("/?", "Slash", 191),
    ("`~", "Backquote", 192), ("  ", "Space", 32)) for char in pair}
_SHIFT = 8


#: What `Target.setAutoAttach` gets so that any window but ours waits, asks for
#: nothing, and is closed, and so that windows may open.
_NO_WINDOWS = {"autoAttach": True, "waitForDebuggerOnStart": True,
               "flatten": True, "filter": [{"type": "page"}]}
_WINDOWS = {"autoAttach": False, "waitForDebuggerOnStart": False,
            "flatten": True}
#: Keeps our page drawn while a tab of the client's is in front of it: a full
#: Chrome without a window gives no picture of a tab behind another, and does
#: not say so. Nobody takes the frames, so one or two tiny ones are all.
_DRAWN = ("Page.startScreencast", {"format": "jpeg", "quality": 1,
                                   "maxWidth": 16, "maxHeight": 16})
_NO_DOWNLOADS = {"behavior": "deny", "eventsEnabled": True}


class Guest(Protocol):
    """Who else uses this Chrome: the live line."""
    #: Whether a client is connected to it.
    busy: bool

    def take(self, message: dict, size: int) -> bool:
        """Whether *message* from Chrome is for the client."""


class _Thing(NamedTuple):
    """Something on the page, by Chrome's name for it."""
    number: str


class _Nonsense(Exception):
    """A message from Chrome that is not as the protocol says."""


def _get(value: object, *path: str | int, kind: type = str) -> object:
    """What is at *path* in *value*, when it is a *kind*."""
    try:
        for step in path:
            value = value[step]
    except (LookupError, TypeError):
        raise _Nonsense from None
    if not isinstance(value, kind):
        raise _Nonsense
    return value


class Pipe:
    """Messages to Chrome and back. A thread of its own reads all the time:
    a page's requests wait for our word, also while the machine is silent."""

    def __init__(self, process: subprocess.Popen,
                 told: Callable[[str, dict, str], None]) -> None:
        self._out, self._in = process.stdin, process.stdout
        os.set_blocking(self._out.fileno(), False)
        self._told = told
        self._numbers = itertools.count(1)
        self._writing = threading.Lock()
        self._news = threading.Condition()
        self._asked, self._answer = 0, None
        #: Whoever else uses Chrome takes its own messages here, each with its
        #: length, and says whether it was one.
        self.guest: Callable[[dict, int], bool] | None = None
        #: The longest message that Chrome may send, in bytes.
        self.most = MOST_ANSWER
        #: Why nothing comes any more, once that is so.
        self.over = ""
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def number(self) -> int:
        """One that no other message has."""
        return next(self._numbers)

    def tell(self, method: str, words: dict, session: str = "",
             number: int = 0) -> None:
        """Send one message. Its answer is not waited for."""
        message = {"id": number or self.number(), "method": method,
                   "params": words}
        if session:
            message["sessionId"] = session
        data = memoryview(json.dumps(message).encode("ascii") + b"\0")
        with self._writing:
            # It has 5 s to take something, and more than that for all of a
            # long one, 30 s at most: half of it would be nonsense.
            end = time.monotonic() + 5 + len(data) / 4_000_000
            while data:
                if not select.select([], [self._out], [], min(
                        5, max(0, end - time.monotonic())))[1]:
                    raise Failed("the browser does not listen any more")
                try:
                    data = data[os.write(self._out.fileno(), data):]
                except OSError:
                    raise Failed(self.over or "the browser ended") from None

    def ask(self, method: str, words: dict, session: str,
            until: float) -> dict:
        """The answer to one message, by *until* at the latest."""
        number = self.number()
        with self._news:
            self._asked, self._answer = number, None
        self.tell(method, words, session, number)
        with self._news:
            self._news.wait_for(lambda: self._answer or self.over,
                                max(0, until - time.monotonic()))
            answer, self._asked = self._answer, 0
        if answer is None:
            raise Failed(self.over or "the browser did not answer")
        if "result" not in answer:
            error = answer.get("error")
            raise Failed(f"the browser could not do it ({method})",
                         str(error.get("message"))
                         if isinstance(error, dict) else "")
        if not isinstance(answer["result"], dict):
            raise Failed("the browser's answer makes no sense")
        return answer["result"]

    def fail(self, why: str) -> None:
        """Whoever waits for an answer gets none: *why*."""
        with self._news:
            if self._asked:
                self._answer = {"error": {"message": why}}
                self._news.notify_all()

    def _read(self) -> None:
        why = "the browser's answer makes no sense"
        try:
            self._listen()
            why = "the browser ended"
        except _Nonsense:
            pass
        except Failed as failed:
            why = str(failed)
        finally:
            with self._news:
                self.over = why
                self._news.notify_all()

    def _listen(self) -> None:
        rest, count, since = bytearray(), 0, time.monotonic()
        while piece := os.read(self._in.fileno(), 1 << 16):
            # Only the new piece is searched: the rest had no end in it.
            first, *more = piece.split(b"\0")
            rest += first
            for part in more:
                if time.monotonic() - since > _WHILE:
                    count, since = 0, time.monotonic()
                count += self._take(bytes(rest))
                if count > _MOST_MESSAGES:
                    raise Failed("the page keeps the browser too busy")
                rest = bytearray(part)
            if len(rest) > self.most:
                raise Failed("the browser's answer is too long")

    def _take(self, raw: bytes) -> bool:
        """Do what the message *raw* asks for: whether it was for us."""
        try:
            message = json.loads(raw)
        except (ValueError, RecursionError):
            raise _Nonsense from None
        if not isinstance(message, dict):
            raise _Nonsense
        guest = self.guest
        if guest is not None and guest(message, len(raw)):
            return False
        if "id" in message:
            with self._news:
                if message["id"] == self._asked:
                    self._answer = message
                    self._news.notify_all()
        else:
            self._told(_get(message, "method"),
                       _get(message, "params", kind=dict),
                       _get(message, "sessionId") if "sessionId" in message
                       else "")
        return True

    def close(self) -> None:
        """Let go, once Chrome has ended."""
        self._reader.join(5)
        if not self._reader.is_alive():
            self._out.close()
            self._in.close()


class Chrome(Browser):
    """The Chrome of the Mac, with a profile of its own in a new folder."""

    name, bundle = "Chrome", "com.google.Chrome"

    def __init__(self, wanted: Wanted) -> None:
        super().__init__(wanted)
        self.in_sight = wanted.shown
        self._process: subprocess.Popen | None = None
        self._pipe: Pipe | None = None
        #: The page: Chrome's name for it, also of its main frame, and for the
        #: messages about it.
        self._page = self._session = ""
        #: Whether its window is gone, whether it crashed, and where it wanted
        #: to go instead of an allowed address.
        self._gone, self._crashed, self._strayed = False, False, ""
        self._words = itertools.count(1)
        self._word, self._clicked = "", threading.Event()
        #: The live line, while there is one, and the session that all its
        #: client does here hangs on.
        self._guest: Guest | None = None
        self._lent = ""
        #: The contexts that its client made, each with cookies of its own.
        self._contexts: list[str] = []

    def _ask(self, method: str, words: dict | None = None,
             session: str | None = None) -> dict:
        return self._pipe.ask(method, words or {}, self._session if session
                              is None else session, self.until)

    # The start and the end.

    def _switches(self) -> list[str]:
        given = [*_SWITCHES, f"--user-data-dir={self.wanted.folder}"]
        rules = []
        for address in (self.address, *self.wanted.others):
            parts = urlsplit(address)
            port = parts.port or {"http": 80, "https": 443}[parts.scheme]
            rules.append(f"MAP {parts.hostname}:{port} {parts.hostname}")
        given.append(f"--host-resolver-rules={', '.join(rules)}, "
                     "MAP * ^NOTFOUND")
        if not self.wanted.shown:
            width, height = self.size
            given += ["--headless=new", f"--window-size={width},{height}",
                      f"--screen-info={{{width}x{height}}}"]
        return given

    def start(self) -> None:
        """Start Chrome and have it open one page."""
        program = self.wanted.program
        if not os.access(program, os.X_OK):
            raise Failed("Chrome is not where the settings on the Mac say",
                         program)
        with no_stop_yet():
            # The shell only puts the two pipes where Chrome looks for them.
            self._process = subprocess.Popen(
                ["/bin/sh", "-c",
                 'exec "$0" "$@" 3<&0 4>&1 </dev/null >/dev/null',
                 program, *self._switches()],
                env=small_environment("LANG"), cwd="/", bufsize=0,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, start_new_session=True)
        self._pipe = Pipe(self._process, self._event)
        with _sense():
            self._begin()

    def _begin(self) -> None:
        self._ask("Fetch.enable", {"handleAuthRequests": True})
        self._ask("Browser.setDownloadBehavior", _NO_DOWNLOADS)
        # In the background: not in front of what the person works on.
        made = self._ask("Target.createTarget", {
            "url": "about:blank", **({"newWindow": True, "background": True}
                                     if self.wanted.shown else {})})
        self._page = _get(made, "targetId")
        self._sit(_SETUP)
        # Any other window waits, asks for nothing, and is closed.
        self._ask("Target.setAutoAttach", _NO_WINDOWS, "")
        window = _get(self._ask("Browser.getWindowForTarget"), "windowId",
                      kind=int)
        width, height = self.size
        bounds = {"width": width, "height": height}
        if self.wanted.shown:
            bounds = dict(zip(("left", "top", "width", "height"),
                              self._room(), strict=True))
        self._ask("Browser.setWindowBounds",
                  {"windowId": window, "bounds": bounds})
        got = self._ask("Browser.getWindowForTarget")
        self.size = (_get(got, "bounds", "width", kind=int),
                     _get(got, "bounds", "height", kind=int))

    def _sit(self, setup: tuple[tuple[str, dict], ...]) -> None:
        """Speak with our page, and tell it *setup* first."""
        self._session = _get(self._ask("Target.attachToTarget", {
            "targetId": self._page, "flatten": True}, ""), "sessionId")
        for method, words in setup:
            self._ask(method, words)

    # The live line.

    def lend(self, guest: Guest) -> tuple[Pipe, str]:
        """Let *guest* use this Chrome too: the pipe, and the session for all
        that its client says. Until `take_back` windows may open, and dialogs,
        files and sign-ins are the client's."""
        self._guest = guest
        with _sense():
            self._ask("Target.setAutoAttach", _WINDOWS, "")
            self._ask("Fetch.enable", {}, "")
            before, self._session = self._session, ""
            self._ask("Target.detachFromTarget", {"sessionId": before}, "")
            self._sit((*_STEPS, _DRAWN))
            self._lent = _get(self._ask("Target.attachToBrowserTarget", {},
                                        ""), "sessionId")
        self._pipe.most = MOST_MESSAGE
        self._pipe.guest = guest.take
        return self._pipe, self._lent

    @property
    def lent(self) -> bool:
        """Whether `lend` was called, and `take_back` not yet."""
        return self._guest is not None

    def no_downloads(self, context: str) -> None:
        """Refuse them in a *context* that the client just made, too, until it
        says otherwise. Ours is for the first one only."""
        self._contexts.append(context)
        self._pipe.tell("Browser.setDownloadBehavior", {
            **_NO_DOWNLOADS, "browserContextId": context})

    def shut_out(self) -> None:
        """The client has gone: all it had here ends now, whatever this
        program is busy with. `take_back` does the rest. Any thread may call
        this, so it waits for no answer."""
        # Whoever spoke last about downloads in a context takes his word along
        # when he goes, and ours does not come back by itself. So ours is the
        # last one before, and there is one after, for what came between.
        downloads = [("Browser.setDownloadBehavior", x) for x in (
            _NO_DOWNLOADS, *({**_NO_DOWNLOADS, "browserContextId": one}
                             for one in list(self._contexts)))]
        for method, words in (
                *downloads,
                ("Target.detachFromTarget", {"sessionId": self._lent}),
                *downloads,
                # Its windows close, as any but ours. If it closed ours, the
                # last one has to stay: some Chromes end with it.
                *([] if self._gone else [
                    ("Target.setAutoAttach", _NO_WINDOWS)])):
            with contextlib.suppress(Failed):
                self._pipe.tell(method, words)

    def take_back(self) -> None:
        """Begin again with a new page, after `shut_out`: the client may have
        led ours away, or closed it."""
        with _sense():
            self._ask("Target.setAutoAttach", _WINDOWS, "")
            self._pipe.guest, self._pipe.most = None, MOST_ANSWER
            self._page = self._session = self._lent = ""
            self._contexts = []
            self._gone, self._crashed, self._strayed = False, False, ""
            self._begin()  # which closes all other pages
            self.heard.clear()
            left = self._ask("Target.getBrowserContexts", {}, "")
            for one in _get(left, "browserContextIds", kind=list):
                with contextlib.suppress(Failed):  # it is just going
                    self._ask("Target.disposeBrowserContext",
                              {"browserContextId": one}, "")
        self._guest = None

    def stop(self) -> None:
        """Close Chrome, whatever state it is in."""
        if self._process is None:
            return
        self.until = time.monotonic() + 5
        try:
            if self._pipe is not None:
                with contextlib.suppress(Failed):
                    self._ask("Browser.close", session="")
                with contextlib.suppress(subprocess.TimeoutExpired):
                    self._process.wait(5)  # it puts its profile in order
        finally:
            stop(self._process, 2)
            if self._pipe is not None:
                self._pipe.close()
            self._process = self._pipe = None

    # What Chrome tells by itself. All of this runs in the reading thread.

    def _event(self, method: str, words: dict, session: str) -> None:
        does = self._EVENTS.get(method)
        if does:
            does(self, words, session)

    def _request(self, words: dict, _: str) -> None:
        url = _get(words, "request", "url")
        number = _get(words, "requestId")
        whole_page = _get(words, "resourceType") == "Document" \
            and _get(words, "frameId") == self._page
        if self._allowed(url) or \
                not whole_page and url.startswith(("data:", "blob:")):
            self._pipe.tell("Fetch.continueRequest", {"requestId": number})
        elif whole_page:
            self._strayed = url
            self._note(f"blocked: the page wanted to go to {_origin(url)}")
            # "Aborted" leaves the page as it was.
            self._pipe.tell("Fetch.failRequest", {
                "requestId": number, "errorReason": "Aborted"})
        else:
            self._note(f"blocked: {_origin(url)} is not in the settings on "
                       "the Mac (others)")
            self._pipe.tell("Fetch.failRequest", {
                "requestId": number, "errorReason": "BlockedByClient"})

    def _sign_in(self, words: dict, _: str) -> None:
        self._note("blocked: a question for a name and a password")
        self._pipe.tell("Fetch.continueWithAuth", {
            "requestId": _get(words, "requestId"),
            "authChallengeResponse": {"response": "CancelAuth"}})

    def _dialog(self, words: dict, session: str) -> None:
        if self._guest and self._guest.busy:
            return  # its client answers
        kind = _get(words, "type")
        fine = kind in ("alert", "beforeunload")
        self._pipe.tell("Page.handleJavaScriptDialog", {"accept": fine},
                        session)
        if kind != "beforeunload":
            self._hear(f"dialog: {kind} \"{_get(words, 'message')}\" got "
                       f"{'OK' if fine else 'Cancel'}")

    def _file(self, _: dict, __: str) -> None:
        self._note("blocked: the page asked for a file, and got none")

    def _download(self, words: dict, _: str) -> None:
        if self._guest and self._guest.busy:
            return  # its client says what becomes of it
        self._note("blocked: a download, not saved: "
                   f"{_get(words, 'suggestedFilename')}")

    def _attached(self, words: dict, _: str) -> None:
        kind = _get(words, "targetInfo", "type")
        target = _get(words, "targetInfo", "targetId")
        child = _get(words, "sessionId")
        if kind == "iframe":
            for method, more in _SETUP:
                self._pipe.tell(method, more, child)
            self._pipe.tell("Runtime.runIfWaitingForDebugger", {}, child)
        elif kind != "browser" and target != self._page:
            if not self._guest:  # else it is one that the client left
                self._note("blocked: another window")
            self._pipe.tell("Target.closeTarget", {"targetId": target})

    def _detached(self, words: dict, _: str) -> None:
        if _get(words, "sessionId") == self._session:
            self._gone = True

    def _crash(self, _: dict, session: str) -> None:
        if session == self._session:
            self._crashed = True
            self._pipe.fail("the page crashed")

    def _heard_back(self, words: dict, _: str) -> None:
        if _get(words, "payload") == self._word:
            self._clicked.set()

    def _console(self, words: dict, _: str) -> None:
        kind = {"error": "error", "assert": "error", "warning": "warn"}.get(
            _get(words, "type"))
        if kind:
            self._hear(f"{kind}: " + " ".join(
                map(_shown, _get(words, "args", kind=list))))

    def _thrown(self, words: dict, _: str) -> None:
        about = _get(words, "exceptionDetails", kind=dict)
        what = f" {_shown(about['exception'])}" if "exception" in about else ""
        self._hear(f"error: {about.get('text')}{what} ({about.get('url')}:"
                   f"{_get(about, 'lineNumber', kind=int) + 1})")

    def _logged(self, words: dict, _: str) -> None:
        entry = _get(words, "entry", kind=dict)
        if entry.get("url") == f"{self.address}/favicon.ico":
            return  # Chrome asks every site for one, whatever the page says
        kind = {"error": "error", "warning": "warn"}.get(_get(entry, "level"))
        if kind:
            self._hear(f"{kind}: {_get(entry, 'text')} ({entry.get('url')})")

    _EVENTS = {
        "Fetch.requestPaused": _request,
        "Fetch.authRequired": _sign_in,
        "Page.javascriptDialogOpening": _dialog,
        "Page.fileChooserOpened": _file,
        "Browser.downloadWillBegin": _download,
        "Target.attachedToTarget": _attached,
        "Target.detachedFromTarget": _detached,
        "Inspector.targetCrashed": _crash,
        "Runtime.bindingCalled": _heard_back,
        "Runtime.consoleAPICalled": _console,
        "Runtime.exceptionThrown": _thrown,
        "Log.entryAdded": _logged,
    }

    def _note(self, line: str) -> None:
        """Hear *line*, once until the console was asked for."""
        if clean(line, 600) not in self.heard:
            self._hear(line)

    # The steps.

    def _step(self, action: Callable[..., object], *words: str) -> object:
        self._strayed = ""
        with _sense():
            return super()._step(action, *words)

    def check(self) -> None:
        """Raise `Left` unless the page is at an allowed address. Others were
        closed as they came. While the live line is open its client may lead
        our page anywhere: then only this step fails."""
        if self._gone:
            if self._guest:
                raise Failed("the client of the live line closed the bridge's "
                             "page")
            raise Left("a window that is gone")
        with _sense():
            # From the browser itself, not from the page.
            seen = self._ask("Page.getNavigationHistory")
            url = _get(seen, "entries", _get(seen, "currentIndex", kind=int),
                       "url")
        if not self._allowed(url):
            if self._guest:
                raise Failed("the client of the live line led the bridge's "
                             "page to another address")
            raise Left(clean(url))

    def _call(self, script: str, arguments: tuple[object, ...],
              by_value: bool) -> dict:
        """The result of *script*, run next to the page's own scripts."""
        if self._crashed:
            raise Failed("the page crashed: open it again")
        world = _get(self._ask("Page.createIsolatedWorld", {
            "frameId": self._page, "worldName": _WORLD}),
            "executionContextId", kind=int)
        given = self._ask("Runtime.callFunctionOn", {
            "functionDeclaration": f"function() {{{script}}}",
            "executionContextId": world, "returnByValue": by_value,
            "arguments": [{"objectId": x.number} if isinstance(x, _Thing)
                          else {"value": x} for x in arguments]})
        if "exceptionDetails" in given:
            raise Failed("that did not work in the page",
                         str(given["exceptionDetails"])[:1000])
        return _get(given, "result", kind=dict)

    def _script(self, script: str, *arguments: object) -> object:
        return self._call(script, arguments, True).get("value")

    def _all(self, target: str) -> tuple[int, object]:
        if target.startswith("css:"):
            try:
                found = self._call(_CSS, (target[4:],), False)
            except Failed as failed:
                raise Failed(f"{failed}: is {clean(target)} a CSS selector?",
                             failed.why) from None
        else:
            found = self._call(FIND, (target,), False)
        found = _Thing(_get(found, "objectId"))
        number = self._script("return arguments[0].length;", found)
        if type(number) is not int:
            raise _Nonsense
        if not number:
            return 0, None
        one = self._call("return arguments[0][0];", (found,), False)
        return number, _Thing(_get(one, "objectId"))

    def _rest(self) -> None:
        super()._rest()
        if self._crashed:
            raise Failed("the page crashed: open it again")
        self._stay()
        if self._script(_ERROR) is True:
            raise Failed("the page did not open: Chrome shows one of its own "
                         "that says why")

    def _stay(self) -> None:
        """`Failed` when the step wanted to lead the page away."""
        if self._strayed:
            raise Failed(f"the page wanted to go to {_origin(self._strayed)}, "
                         "which is not in the settings on the Mac (others). It "
                         "was not asked, and the page stays as it was",
                         self._strayed)

    def _go(self, path: str) -> None:
        self._crashed = False
        gone = self._ask("Page.navigate", {"url": self.address + path})
        self._stay()
        if gone.get("isDownload"):
            raise Failed("there is a file to download there, and no page. "
                         "Nothing was saved")
        if gone.get("errorText"):
            raise Failed(clean(f"the page did not open: {gone['errorText']}"))
        if not self._settle(30) and not self._crashed:
            raise Failed("the page did not finish loading in 30 s")
        self._rest()  # a script of the page may lead on, or away

    def _hit(self, thing: object) -> object:
        self._word = str(next(self._words))
        self._clicked.clear()
        at = self._script(_READY_TO_CLICK, thing, self._word)
        if not isinstance(at, list):
            return at
        place = {"x": _get(at, 0, kind=(int, float)),
                 "y": _get(at, 1, kind=(int, float))}
        for kind, more in (
                ("mouseMoved", {}),
                ("mousePressed", {"button": "left", "buttons": 1,
                                  "clickCount": 1}),
                ("mouseReleased", {"button": "left", "clickCount": 1})):
            self._ask("Input.dispatchMouseEvent",
                      {"type": kind, **place, **more})
        return "clicked" if self._clicked.wait(1) else "unheard"

    def _write(self, thing: object, text: str) -> bool:
        there = self._script(_READY_TO_TYPE, thing)
        if type(there) is not int or there < 0:
            return False
        if there:
            self._press("Backspace", "Backspace", 8)
        for char in text:
            if char.isascii() and char.isalpha():
                self._press(char, f"Key{char.upper()}", ord(char.upper()),
                            char, char.isupper())
            elif char in _KEYS:
                code, number, shift = _KEYS[char]
                self._press(char, code, number, char, shift)
            else:  # no key of its own: as an input method would
                self._ask("Input.insertText", {"text": char})
        return self._script(_HOLDS, thing, text) is True

    def _press(self, key: str, code: str, number: int, text: str = "",
               shift: bool = False) -> None:
        same = {"key": key, "code": code, "windowsVirtualKeyCode": number,
                "modifiers": _SHIFT if shift else 0}
        self._ask("Input.dispatchKeyEvent", {
            "type": "keyDown" if text else "rawKeyDown", "text": text, **same})
        self._ask("Input.dispatchKeyEvent", {"type": "keyUp", **same})

    def _shot(self) -> object:
        return self._ask("Page.captureScreenshot", {"format": "png"}).get(
            "data")


@contextlib.contextmanager
def _sense():
    """Nonsense from Chrome is a step that did not work."""
    try:
        yield
    except _Nonsense:
        raise Failed("the browser's answer makes no sense") from None


def _origin(url: str) -> str:
    """The part of *url* that says whom it asks: the rest may be secret, and
    so may a name and a password before it."""
    kind, _, rest = url.partition(":")
    if not rest.startswith("//"):
        return f"{kind}:"
    _, given, host = rest[2:].split("/", 1)[0].rpartition("@")
    return f"{kind}://{'...@' if given else ''}{host}"


def _shown(value: object) -> str:
    """One word of a console line: a text, or what Chrome calls the thing."""
    if not isinstance(value, dict):
        raise _Nonsense
    if "value" in value:
        given = value["value"]
        return given if isinstance(given, str) else json.dumps(given)
    return str(value.get("description", value.get("type"))).partition("\n")[0]
