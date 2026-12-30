"""A stand-in for Chrome: the DevTools protocol over files 3 and 4, a browser
of a few lines.

``chrome.py FOLDER --remote-debugging-pipe ...``. Like the stand-in for
``safaridriver``, whose pages it has, it asks the site for real. It answers
only what chrome.py of the bridge asks, and has a few commands of its own
(``Play.``) for a client of the live line. ``FOLDER/plan.json`` makes it misbehave;
``FOLDER/calls`` gets a line for every message.
"""
from __future__ import annotations

import json
import os
import re
import sys

from safaridriver import FOLDER, PNG, Page, load, plan


class Chrome:
    """The browser, with one page."""

    def __init__(self) -> None:
        print("not for the pipe", flush=True)
        self.rest = b""
        self.url, self.page = "about:blank", Page("")
        self.bounds = {"left": 0, "top": 0, "width": 800, "height": 600}
        self.found: list[int] = []
        self.word = ""  # what the page tells once it got the click
        self.at: dict | None = None  # the field that has the keyboard
        self.marked = False
        self.sessions = 0  # so many that a client of the live line got

    # The two pipes.

    def read(self) -> dict:
        """The next message; the end when nobody is there any more."""
        pieces = [self.rest]
        while b"\0" not in pieces[-1]:  # not in all of it: some are long
            pieces.append(os.read(3, 65536))
            if not pieces[-1]:
                sys.exit()
        self.rest = b"".join(pieces)
        one, _, self.rest = self.rest.partition(b"\0")
        message = json.loads(one)
        with open(FOLDER / "calls", "a", encoding="utf-8") as calls:
            if len(one) < 100_000:
                calls.write(json.dumps([message["method"], message["params"]])
                            + "\n")
        return message

    def send(self, message: dict) -> None:
        """One message to the program."""
        data = memoryview(json.dumps(message).encode() + b"\0")
        while data:
            data = data[os.write(4, data):]

    def event(self, method: str, session: str = "s", **words: object) -> None:
        """Something that happened."""
        self.send({"method": method, "params": words, "sessionId": session})

    def until(self, *methods: str) -> dict:
        """The program's word on something that waits for it. What else it
        asks meanwhile is answered too."""
        while True:
            message = self.read()
            if message["method"] in methods:
                self.send({"id": message["id"], "result": {}})
                return message
            self.answer(message)

    # The page.

    def request(self, url: str, kind: str = "Document",
                frame: str = "page") -> bool:
        """Ask whether *url* may be asked for."""
        self.event("Fetch.requestPaused", "", requestId="r", frameId=frame,
                   request={"url": url}, resourceType=kind)
        said = self.until("Fetch.continueRequest", "Fetch.failRequest")
        assert said["params"]["requestId"] == "r"
        return said["method"] == "Fetch.continueRequest"

    def go(self, url: str) -> bool:
        """Load *url* and what it names, each when it may."""
        if not self.request(url):
            return False
        self.url, self.page, self.at = url, load(url), None
        for tag, thing in self.page.parts:
            kind = ("Document", "frame") if tag == "iframe" else (
                "Image", "page")
            with open(FOLDER / "asked", "a", encoding="utf-8") as asked:
                asked.write(json.dumps([thing, self.request(thing, *kind)])
                            + "\n")
        return True

    def click(self, thing: dict) -> None:
        """What a click on *thing* does."""
        if "disabled" in thing:
            return
        self.event("Runtime.bindingCalled", name="testBridgeHeard",
                   payload=self.word, executionContextId=7)
        self.event("Runtime.consoleAPICalled", type="error", args=[
            {"type": "string", "value": f"clicked {thing['words']}"}])
        self.event("Runtime.consoleAPICalled", type="log", args=[
            {"type": "string", "value": "of no interest"}])
        if thing["tag"] == "a":
            self.go(thing["href"])

    def key(self, words: dict) -> None:
        """A key, or a character without one."""
        if words.get("type") == "keyUp":
            return
        if words.get("key") == "Backspace":
            assert self.marked
            self.at["value"] = ""
        else:
            self.at["value"] = self.at.get("value", "") + words["text"]
        self.marked = False

    def script(self, text: str, given: list) -> object:
        """What the program's own scripts would give: a name for a thing, or
        a value."""
        things = self.page.things
        kind = re.search(r"/\* test-bridge: (\w+) \*/", text)
        if kind is None:
            if "[0].length" in text:
                return {"value": len(self.found)}
            return {"objectId": f"thing {self.found[0]}"}
        kind = kind[1]
        if kind in plan():
            return {"value": plan()[kind]}
        if kind in ("find", "css"):
            self.found = [
                n for n, x in enumerate(things)
                if given[0]["value"] in ((x.get("aria-label"), x["words"])
                                         if kind == "find" else
                                         (f"#{x.get('id')}",))]
            return {"objectId": "all"}
        if kind == "text":
            return {"value": self.page.text()}
        if kind == "loaded":
            return {"value": True}
        if kind == "error":
            return {"value": False}
        if kind == "room":
            return {"value": [0, 25, 1280, 775]}
        number = int(given[0]["objectId"].removeprefix("thing "))
        thing = things[number]
        if kind == "click":
            self.word = given[1]["value"]
            return {"value": [number, 5.5]}
        if kind == "set":
            return {"value": None}
        if kind == "focus":
            if thing.get("type") == "file":
                return {"value": -1}
            self.at, self.marked = thing, True
            return {"value": len(thing.get("value", ""))}
        assert kind == "holds", kind
        return {"value": thing.get("value", "") == given[1]["value"]}

    def play(self, method: str, words: dict, session: str) -> dict:
        """One command that no Chrome has, for the tests of the live line."""
        if method == "Play.echo":
            return {**words, "session": session}
        if method == "Play.length":
            return {"length": len(words["text"])}
        if method == "Play.big":
            return {"text": "x" * words["size"]}
        if method == "Play.events":
            for number in range(words["count"]):
                self.event("Play.event", words.get("on", session),
                           number=number, text="x" * words["size"])
        if method == "Play.child":
            self.sessions += 1
            child = f"{session}.{self.sessions}"
            self.event("Target.attachedToTarget", session, sessionId=child,
                       targetInfo={"type": "iframe", "targetId": child})
        if method == "Play.gone":
            self.event("Target.detachedFromTarget", words["on"],
                       sessionId=words["gone"], targetId="page")
        if method == "Play.lost":
            # As Chrome does for a session that ended meanwhile.
            self.send({"id": self.now, "error": {
                "code": -32001, "message": "Session with given id not found."}})
        return {}

    def do(self, method: str, words: dict, session: str) -> dict:
        """One command."""
        if method.startswith("Play."):
            return self.play(method, words, session)
        if method == "Target.attachToBrowserTarget":
            self.sessions += 1
            self.event("Target.attachedToTarget", "",
                       sessionId=f"browser{self.sessions}",
                       targetInfo={"type": "browser", "targetId": "browser"})
            return {"sessionId": f"browser{self.sessions}"}
        if method == "Browser.getVersion":
            return {"product": "Chrome/1", "protocolVersion": "1.3",
                    "userAgent": "Stand-in", "jsVersion": "1",
                    "revision": "@1"}
        if method == "Target.getTargets":
            return {"targetInfos": [
                {"targetId": "browser", "type": "browser", "title": "",
                 "url": ""},
                {"targetId": "page", "type": "page", "title": "Customers",
                 "url": self.url}]}
        if method == "Target.createBrowserContext":
            return {"browserContextId": "new"}
        if method == "Target.getBrowserContexts":
            return {"browserContextIds": ["left"]}
        if method == "Target.attachToTarget" and session:
            if words["targetId"] != "page":
                raise LookupError("No target with given id found")
            self.sessions += 1
            child = f"{session}.{self.sessions}"
            self.event("Target.attachedToTarget", session, sessionId=child,
                       targetInfo={"type": "page", "targetId": "page"})
            return {"sessionId": child}
        if method == "Target.createTarget":
            return {"targetId": "page"}
        if method == "Target.attachToTarget":
            return {"sessionId": "s"}
        if method == "Browser.getWindowForTarget":
            return {"windowId": 1, "bounds": self.bounds}
        if method == "Browser.setWindowBounds":
            self.bounds |= words["bounds"]
        elif method == "Page.getNavigationHistory":
            return {"currentIndex": 0, "entries": [
                {"url": plan().get("url", self.url)}]}
        elif method == "Page.navigate":
            gone = {"frameId": "page"}
            return gone if self.go(words["url"]) else {
                **gone, "errorText": "net::ERR_ABORTED"}
        elif method == "Page.createIsolatedWorld":
            return {"executionContextId": 7}
        elif method == "Runtime.callFunctionOn":
            return {"result": self.script(words["functionDeclaration"],
                                          words["arguments"])}
        elif method == "Input.dispatchMouseEvent":
            if words["type"] == "mouseReleased":
                self.click(self.page.things[words["x"]])
        elif method in ("Input.dispatchKeyEvent", "Input.insertText"):
            self.key(words)
        elif method == "Page.captureScreenshot":
            return {"data": plan().get("screenshot", PNG)}
        return {}

    def answer(self, message: dict) -> None:
        """Do what a message asks, or what the plan has for it."""
        now, method = plan(), message["method"]
        for event in now.get("events", {}).get(method, []):
            self.send(event)
        if method in now.get("silent", []):
            return
        if method in now.get("broken", []):
            self.send({"id": message["id"], "error": {
                "code": -32000, "message": "it \x1b[2Jbroke"}})
            return
        for text, times in now.get("raw", {}).get(method, []):
            for _ in range(times):
                try:
                    os.write(4, text.encode())
                except BrokenPipeError:
                    sys.exit()
        self.now, session = message["id"], message.get("sessionId", "")
        same = {"sessionId": session} if session else {}
        try:
            given = self.do(method, message["params"], session)
        except LookupError as error:
            self.send({"id": message["id"], **same, "error": {
                "code": -32000, "message": error.args[0]}})
            return
        if method != "Play.lost":
            self.send({"id": message["id"], **same,
                       "result": now.get("results", {}).get(method, given)})
        if method == "Browser.close":
            sys.exit()


if __name__ == "__main__":
    (FOLDER / "driver.pid").write_text(str(os.getpid()))
    (FOLDER / "switches").write_text(json.dumps(sys.argv[2:]))
    chrome = Chrome()
    while True:
        chrome.answer(chrome.read())
