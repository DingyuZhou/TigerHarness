"""The machine's end of the live line: ``bridge hand live``, which the Mac's
program runs over ssh and keeps running. It opens a port, on this machine's
loopback alone, that looks like a Chrome with a debugging port. What a client
says there goes to the Mac, and what Chrome says comes back.

It serves one client, once. When that one goes, the Mac says that it is over,
or nothing comes from there any more, this program ends, and the port with it.
"""
from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import socket
import socketserver
import sys
import tempfile
import threading
import uuid
from http.server import BaseHTTPRequestHandler

from . import websocket
from .hand import MARK
from .line import ASK, LAST, OVER, PART, PIECE, REPLY, Frames, Sender
from .requests import REMOTE

#: Where Chrome's own port usually is. Taken? Then any free one.
USUAL = 9222
#: The Mac says each second that it is there. After so many without a word the
#: line is dead.
SILENT = 20
#: How long the Mac may take for an answer to this port's own question.
ANSWER = 45
#: How much may wait for a client that reads slowly, on the disk, in bytes.
ROOM = 1 << 29
#: How long a client gets to read its last words, and the Mac to take ours, in
#: seconds.
GOODBYE = 2
#: How long the Mac may leave one frame lying, in seconds. It reads no other one
#: while its filter or Chrome is busy with the last.
STUCK = 60
#: The names for this machine that a client may call it by. A page in a browser
#: here that had its own name lead to this port comes with that one.
_HERE = re.compile(r"(localhost|127\.0\.0\.1)(:[0-9]{1,5})?", re.I)


class Spool:
    """Bytes on their way to a client, in a file without a name that is used
    round and round: a client that reads slowly fills no memory."""

    def __init__(self, folder: str) -> None:
        self._file = tempfile.TemporaryFile(dir=folder)
        self._room, self._from, self._to = ROOM, 0, 0
        self._last = False
        self._news = threading.Condition()

    def put(self, data: bytes) -> None:
        """Add *data*. `OSError` when there is no room for it."""
        fd = self._file.fileno()
        with self._news:
            if self._from == self._to:
                if self._to > PIECE:
                    os.ftruncate(fd, 0)  # the disk gets back what it lent
                self._from = self._to = 0
            if self._to - self._from + len(data) > self._room:
                raise OSError("the client reads too slowly")
            while data:
                at = self._to % self._room
                done = os.pwrite(fd, data[:self._room - at], at)
                data = data[done:]
                self._to += done
            self._news.notify_all()

    def finish(self) -> None:
        """Nothing more will come."""
        with self._news:
            self._last = True
            self._news.notify_all()

    def get(self) -> bytes:
        """The next bytes, once there are some. None are left at the end."""
        with self._news:
            self._news.wait_for(lambda: self._to > self._from or self._last)
            at = self._from % self._room
            data = os.pread(self._file.fileno(), min(
                self._to - self._from, self._room - at, PIECE), at)
            self._from += len(data)
            return data


class Port(socketserver.ThreadingTCPServer):
    """The port, and what goes through it."""

    allow_reuse_address = daemon_threads = True

    def __init__(self, folder: str, frames: Frames, sender: Sender) -> None:
        try:
            super().__init__(("127.0.0.1", USUAL), _Caller)
        except OSError:
            super().__init__(("127.0.0.1", 0), _Caller)
        self.address = "http://127.0.0.1:%d" % self.server_address[1]
        #: What nobody guesses, in the address of the browser.
        self.secret = str(uuid.uuid4())
        self.send, self._frames, self.spool = sender, frames, Spool(folder)
        self._asking, self._reply = threading.Lock(), queue.SimpleQueue()
        #: The one client has it, and never gives it back.
        self.taken = threading.Lock()
        #: Set once its connection speaks WebSocket, and once it is gone.
        self.talks, self.gone = threading.Event(), threading.Event()
        self._over, self._why = threading.Event(), (websocket.FINE, "")
        self._ending = threading.Lock()

    def handle_error(self, *_: object) -> None:
        """A caller that hangs up is no news."""

    def end(self, why: str, code: int = websocket.GOES) -> None:
        """It is over. The first one to say so gives the reason."""
        with self._ending:
            if not self._over.is_set():
                self._why = code, why
                self._over.set()

    def ask(self, what: dict) -> dict:
        """What the Mac answers to this port's own question."""
        with self._asking:
            try:
                self.send.send(ASK, json.dumps(what).encode("ascii"))
                return self._reply.get(timeout=ANSWER)
            except (OSError, queue.Empty):
                self.end("the Mac does not answer")
                return {"ok": False, "why": "the Mac does not answer"}

    def _listen(self) -> None:
        """Take what comes from the Mac, all the time: the client's way to
        read is its own matter."""
        why, first = "the line to the Mac dropped", True
        try:
            for kind, data in self._frames:
                if kind in (PART, LAST):
                    self.spool.put(websocket.text(data, first, kind == LAST))
                    first = kind == LAST
                elif kind == REPLY:
                    self._reply.put(json.loads(data))
                elif kind == OVER:
                    why = data.decode("utf-8", "replace")
                    break
        except EOFError:
            pass
        except (OSError, ValueError) as error:
            why = str(error)
        self.end(why)

    def serve(self) -> None:
        """Until it is over, for whichever reason."""
        for work in (self.serve_forever, self._listen):
            threading.Thread(target=work, daemon=True).start()
        self._over.wait()
        code, why = self._why
        if self.talks.is_set() and not self.gone.is_set():
            with contextlib.suppress(OSError):
                self.spool.put(websocket.close(code, why))
                self.spool.finish()
                self.gone.wait(GOODBYE)
        with contextlib.suppress(OSError):
            self.send.send(OVER, why.encode("utf-8"), GOODBYE)


class _Caller(BaseHTTPRequestHandler):
    """One connection to the port: a question, or the client."""

    protocol_version = "HTTP/1.1"
    #: For a caller who says nothing, in seconds. Not for the client.
    timeout = 30
    disable_nagle_algorithm = True
    server: Port

    def log_message(self, *_: object) -> None:
        """Quiet."""

    def _say(self, code: int, body: str, kind: str = "text/plain") -> None:
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", f"{kind}; charset=UTF-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        """As Chrome does, for the few paths that a client needs."""
        host, path = self.headers.get("Host", ""), self.path.partition("?")[0]
        if not _HERE.fullmatch(host) or "Origin" in self.headers:
            # A page of some website, in a browser of this machine.
            self._say(403, "Not for a page in a browser.")
            return
        there = f"ws://{host}/devtools"
        if path in ("/json/version", "/json/version/"):
            self._json("version", lambda x: {
                "Browser": x["product"],
                "Protocol-Version": x["protocolVersion"],
                "User-Agent": x["userAgent"], "V8-Version": x["jsVersion"],
                "WebKit-Version": x["revision"],
                "webSocketDebuggerUrl":
                    f"{there}/browser/{self.server.secret}"})
        elif path in ("/json", "/json/", "/json/list", "/json/list/"):
            self._json("list", lambda x: [{
                "description": "", "id": one["targetId"],
                "title": one["title"], "type": one["type"], "url": one["url"],
                "webSocketDebuggerUrl": f"{there}/page/{one['targetId']}"}
                for one in x["targetInfos"] if one["type"] != "browser"])
        elif path == f"/devtools/browser/{self.server.secret}":
            self._client("")
        elif path.startswith("/devtools/page/"):
            self._client(path.removeprefix("/devtools/page/"))
        else:
            self._say(404, "There is nothing here.")

    def _json(self, what: str, shape) -> None:
        given = self.server.ask({"do": what})
        if given["ok"]:
            self._say(200, json.dumps(shape(given["given"]), indent=1),
                      "application/json")
        else:
            self._say(502, given["why"])

    def _client(self, target: str) -> None:
        """Speak WebSocket from here on, with the browser or its page
        *target*."""
        port, key = self.server, self.headers.get("Sec-WebSocket-Key", "")
        self.close_connection = True
        if self.headers.get("Upgrade", "").lower() != "websocket" or not key \
                or self.headers.get("Sec-WebSocket-Version") != "13":
            self._say(400, "This address speaks WebSocket, version 13.")
            return
        if not port.taken.acquire(blocking=False):
            self._say(409, "A client is connected already: one at a time. When "
                           "it has gone, ask for a new line: bridge ask "
                           f"{REMOTE}")
            return
        given = port.ask({"do": "open", "target": target})
        if not given["ok"]:
            port.taken.release()
            self._say(404, given["why"])
            return
        try:
            self.send_response(101)
            for name, value in (("Upgrade", "websocket"),
                                ("Connection", "Upgrade"),
                                ("Sec-WebSocket-Accept",
                                 websocket.accept(key))):
                self.send_header(name, value)
            self.end_headers()
            self.connection.settimeout(None)
            port.talks.set()
            threading.Thread(target=self._write, daemon=True).start()
            for kind, data, last in websocket.heard(self._exactly):
                if kind == websocket.TEXT:
                    port.send.send(LAST if last else PART, data)
                elif kind == websocket.PING:
                    port.spool.put(websocket.pong(data))
                else:
                    port.end("the client closed it", websocket.FINE)
                    self._leave()
                    return
        except websocket.Broken as broken:
            port.end(str(broken), broken.code)
            self._leave()
        except (EOFError, OSError):
            port.gone.set()
            port.end("the client went away")

    def _leave(self) -> None:
        """The client gets the last frame, and closes. What it still says
        until then goes nowhere."""
        with contextlib.suppress(OSError):
            while self.connection.recv(1 << 16):
                pass
        self.server.gone.set()

    def _exactly(self, size: int) -> bytes:
        data = self.rfile.read(size)
        if len(data) < size:
            raise EOFError
        return data

    def _write(self) -> None:
        """Hand on what comes from the Mac, as fast as the client reads."""
        try:
            while data := self.server.spool.get():
                self.connection.sendall(data)
            # So the client closes as well, and `_leave` sees it.
            self.connection.shutdown(socket.SHUT_WR)
        except OSError:
            self.server.gone.set()
            self.server.end("the client went away")


def main(folder: str) -> int:
    """Open the port, say where, and serve until it is over."""
    os.makedirs(folder, mode=0o700, exist_ok=True)
    # Nothing else that this program may say gets between the frames.
    out = os.dup(1)
    os.dup2(2, 1)
    with Port(folder, Frames(0, SILENT), Sender(out, STUCK)) as port:
        first = json.dumps({"address": port.address})
        port.send.raw(f"\n{MARK}{first}\n".encode("ascii"))
        port.serve()
    sys.stdout.flush()
    return 0
