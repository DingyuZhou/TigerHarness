"""A stand-in for ``safaridriver``: the same HTTP, a browser of a few lines.

``safaridriver.py FOLDER -p PORT``. It really asks the site for its pages, and
knows a page by its links, buttons and fields. It runs no script of a page and
knows the program's own by their first line. ``FOLDER/plan.json`` makes it
misbehave; ``FOLDER/calls`` gets a line for every command.
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
import urllib.error
import urllib.request
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

FOLDER = Path(sys.argv[1])
ELEMENT = "element-6066-11e4-a52e-4f735466cecf"
PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n a picture").decode()


def plan() -> dict:
    """How to misbehave, as the test has it now."""
    path = FOLDER / "plan.json"
    return json.loads(path.read_text()) if path.exists() else {}


class Page(HTMLParser):
    """The words, the things to click and fill, and what else it loads."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.words: list[str] = []
        self.things: list[dict] = []
        self.parts: list[tuple[str, str]] = []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        """Note what can be used."""
        if tag in ("a", "button", "input"):
            self.things.append({**dict(attrs), "tag": tag, "words": ""})
        if tag in ("img", "iframe"):
            self.parts.append((tag, dict(attrs)["src"]))

    def handle_data(self, data):
        """Words belong to the page, and to the last thing."""
        self.words.append(data)
        if self.things and not self.things[-1]["words"]:
            self.things[-1]["words"] = data.strip()

    def text(self) -> str:
        """The words, as a person reads them."""
        return " ".join("".join(self.words).split())


def load(url: str) -> Page:
    """The page at *url*, for real when it is this computer's."""
    if not url.startswith("http://localhost:"):
        return Page("")
    try:
        with urllib.request.urlopen(url, timeout=5) as answer:
            return Page(answer.read().decode())
    except urllib.error.HTTPError as error:
        return Page(error.read().decode())


class Browser:
    """One session."""

    def __init__(self) -> None:
        self.url, self.page, self.heard = "about:blank", Page(""), []
        self.windows = ["one"]
        self.rect = {"x": 0, "y": 0, "width": 800, "height": 600}

    def go(self, url: str) -> None:
        """Load *url*."""
        self.url, self.page = url, load(url)

    def script(self, text: str, arguments: list) -> object:
        """What the program's own scripts would give."""
        kind = re.match(r"/\* browser-line: (\w+) \*/", text)[1]
        if kind in plan():
            return plan()[kind]
        if kind == "room":
            return [0, 25, 1280, 775]
        if kind == "set":
            return None
        if kind == "find":
            return [{ELEMENT: str(n)} for n, x in enumerate(self.page.things)
                    if arguments[0] in (x.get("aria-label"), x["words"])]
        if kind == "type":
            thing = self.page.things[int(arguments[0][ELEMENT])]
            if thing.get("type") == "file":
                return False
            thing["value"] = arguments[1]
            return True
        if kind == "click":
            return self.click(self.page.things[int(arguments[0][ELEMENT])])
        if kind == "loaded":
            return True
        if kind == "text":
            return self.page.text()[:arguments[0]]
        heard, self.heard = self.heard, []
        return heard

    def do(self, method: str, path: str, body: dict) -> object:
        """One command of a session."""
        if (method, path) == ("DELETE", ""):
            return None
        if path == "/timeouts":
            return None
        if path == "/window/handles":
            return plan().get("handles", self.windows)
        if path == "/window/rect":
            self.rect |= body
            return self.rect
        if path == "/window" and method == "DELETE":
            self.windows = ["one"]
            return self.windows
        if path == "/window":
            return "one"
        if path == "/url" and method == "GET":
            return plan().get("url", self.url)
        if path == "/url":
            self.go(body["url"])
            return None
        if path == "/elements":
            return [{ELEMENT: str(n)} for n, x in enumerate(self.page.things)
                    if body["value"] == f"#{x.get('id')}"]
        if path == "/execute/sync":
            return self.script(body["script"], body["args"])
        if path == "/screenshot":
            return plan().get("screenshot", PNG)
        raise AssertionError(path)

    def click(self, thing: dict) -> str:
        """What a click on *thing* does."""
        if "disabled" in thing:
            return "unheard"
        self.heard.append(f"error: clicked {thing['words']}")
        if thing.get("target") == "_blank":
            self.windows = ["one", "two"]
        elif thing["tag"] == "a":
            self.go(thing["href"])
        return "clicked"


class Handler(BaseHTTPRequestHandler):
    """The HTTP around it."""

    browser: Browser | None = None

    def _answer(self, code: int, value: object) -> None:
        data = json.dumps({"value": value}).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _any(self) -> None:
        size = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(size) or "{}")
        with open(FOLDER / "calls", "a", encoding="utf-8") as calls:
            calls.write(json.dumps([self.command, self.path, body]) + "\n")
        if self.path == "/status":
            self._answer(200, {"ready": True, "message": ""})
        elif self.path == "/session":
            assert body["capabilities"]["alwaysMatch"] == {
                "browserName": "safari"}
            Handler.browser = Browser()
            self._answer(200, {"sessionId": "s 1", "capabilities": {}})
        else:
            assert self.path.startswith("/session/s%201"), self.path
            path = self.path.removeprefix("/session/s%201")
            if path in plan().get("broken", []):
                self._answer(500, {"error": "unknown error",
                                   "message": "it \x1b[2Jbroke"})
            else:
                self._answer(200, Handler.browser.do(self.command, path, body))

    do_GET = do_POST = do_DELETE = _any

    def log_message(self, *_) -> None:
        """Quiet."""


if __name__ == "__main__":
    (FOLDER / "driver.pid").write_text(str(os.getpid()))
    assert sys.argv[2] == "-p"
    HTTPServer(("127.0.0.1", int(sys.argv[3])), Handler).serve_forever()
