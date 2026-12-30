"""The Mac's end of the live line: a client in the machine speaks the DevTools
protocol with the Chrome of the test that runs.

One more ssh connection stays open for it (``bridge hand live``, in port.py).
What the client says comes in over it and goes into the pipe that this program
has to Chrome already. There the client has a session of its own, and every
number and every session of its messages is checked or changed on the way. So
neither end can take the other's place.

A company's own program may look at each message and refuse it: the filter.
Without one, each message passes. With one, none passes without its word.
"""
from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import select
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

from .chrome import Chrome, Pipe
from .connectors import Connector, begin
from .line import (ASK, LAST, MOST_FRAME, MOST_MESSAGE, OVER, PART, REPLY,
                   Frames, Sender)
from .requests import Failed, clean
from .vm import MARK, Machine, no_stop_yet, reason, stop

#: The version of what a filter reads and answers. README.md has it.
VERSION = 1
#: The longest answer of a filter, in bytes.
_MOST_ANSWER = 10_000
#: How long the machine has for its first word, in seconds.
_FIRST = 30
#: How long the line has for one frame, in seconds.
_STUCK = 15
#: How much is kept of what ssh says, in bytes: the machine can say more.
_MOST_SAID = 65536
#: How much may wait here for the line, in bytes. The machine's end takes all
#: that comes, so more than this waits only when the line itself is too slow.
_MOST_WAITING = 2 * MOST_MESSAGE
#: How long Chrome has for an answer to the port's own question, in seconds.
_ANSWER = 10
#: How long what came before the end still has to go out, in seconds.
_REST = 2

#: What takes a message past the filter: one inside another, a way to the
#: protocol for the page itself, and a window that speaks the protocol. With a
#: filter, these are refused.
_ROUND_IT = ("Target.sendMessageToTarget", "Target.exposeDevToolsProtocol",
             "Target.openDevTools")
#: The parts of a message, and what each has to be.
_PARTS = {"id": int, "method": str, "params": dict, "sessionId": str}
#: The protocol's own numbers for what is wrong with a message.
_NO_JSON, _NO_REQUEST, _NO_SESSION, _REFUSED = -32700, -32600, -32001, -32000


class Filter:
    """The company's program that sees each message."""

    def __init__(self, one: Connector, folder: Path,
                 environment: dict[str, str], log: Path) -> None:
        self._seconds, self._number, self._over = one.seconds, 0, False
        self._lock = threading.Lock()
        self.process = begin(one.command, folder, environment, log, talks=True)
        for pipe in (self.process.stdin, self.process.stdout):
            os.set_blocking(pipe.fileno(), False)

    def ended(self) -> bool:
        """Whether it does not run any more."""
        return self.process.poll() is not None

    def ask(self, to: str, message: str) -> str:
        """Why *message* may not go to *to*, or nothing when it may.
        `Failed` once the filter gave no proper answer, and from then on."""
        with self._lock:
            if self._over:
                raise Failed("the filter is over")
            self._over = True  # unless all of this goes well
            self._number += 1
            line = (f'{{"version": {VERSION}, "number": {self._number}, '
                    f'"to": "{to}", "message": {message}}}\n')
            try:
                raw = self._say(line.encode("ascii"))
            except OSError:
                raise Failed("the filter ended") from None
            why = self._read(raw)
            self._over = False
            return why

    def _say(self, line: bytes) -> bytes:
        """What it answers to *line*: one line, in time."""
        into, out = (x.fileno() for x in (self.process.stdin,
                                          self.process.stdout))
        end, left, given = (time.monotonic() + self._seconds,
                            memoryview(line), b"")
        while not given.endswith(b"\n"):
            found, free, _ = select.select(
                [out], [into] if left else [], [],
                max(0, end - time.monotonic()))
            if not found and not free:
                raise Failed("the filter gave no answer in "
                             f"{self._seconds} s")
            if free:
                left = left[os.write(into, left):]
            if found:
                piece = os.read(out, 1 << 16)
                given += piece
                # Nothing may come before it has heard it all.
                if left or len(given) > _MOST_ANSWER:
                    raise Failed("the filter's answer makes no sense")
                if not piece:
                    raise Failed("the filter ended")
        return given

    def _read(self, raw: bytes) -> str:
        """What the answer *raw* means, as `ask` gives it."""
        try:
            given = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            given = None
        if isinstance(given, dict) and type(given.get("number")) is int \
                and given["number"] == self._number:
            if given.get("pass") is True \
                    and given.keys() == {"number", "pass"}:
                return ""
            if given.get("pass") is False \
                    and given.keys() == {"number", "pass", "reason"} \
                    and isinstance(given["reason"], str) \
                    and given["reason"].strip():
                return clean(given["reason"], 300)
        raise Failed("the filter's answer makes no sense",
                     clean(raw.decode("utf-8", "replace"), 300))

    def stop(self) -> None:
        """End it, and all it started."""
        stop(self.process, 2)
        with self._lock:  # whoever waits for an answer has heard of it now
            self._over = True
            self.process.stdin.close()
            self.process.stdout.close()


class Unfit(ValueError):
    """It is JSON, but no message."""


class Refusal(Exception):
    """The port's own question has no answer. The message says why."""


def read(raw: bytes) -> dict:
    """The message in *raw*; `ValueError` when it is none that Chrome takes.
    What is checked here is what goes on: written anew, not as it came."""
    def no(_: str) -> None:
        raise ValueError("JSON: no such number")
    try:
        message = json.loads(raw.decode("utf-8"), parse_constant=no)
        json.dumps(message, allow_nan=False)  # 1e999 is a number to Python
    except RecursionError:
        raise ValueError("JSON: too deep") from None
    except UnicodeDecodeError:
        raise ValueError("JSON: not UTF-8") from None
    if not isinstance(message, dict) or not {"id", "method"} <= set(
            message) <= set(_PARTS) or not all(
            type(message[x]) is _PARTS[x] for x in message) \
            or not 0 <= message["id"] < 1 << 31 \
            or len(message.get("sessionId", "")) > 100:
        raise Unfit("a message has a whole number from 0 as id, a method, and "
                    "may have params and a sessionId, no more")
    return message


def _error(number: int | None, session: str, code: int, why: str) -> dict:
    """The protocol's answer to a message that Chrome does not get."""
    return {**({} if number is None else {"id": number}),
            "error": {"code": code, "message": why},
            **({"sessionId": session} if session else {})}


class Live:
    """One live line, from its start to its end. Nothing of it is used
    twice."""

    def __init__(self, machine: Machine, browser: Chrome,
                 begun: Callable[[], Filter] | None) -> None:
        self._machine, self._browser, self._begun = machine, browser, begun
        self.address = ""
        #: Why it is over, once it is, and more of that for the Mac alone.
        self.why = self.more = ""
        #: How many messages the filter refused.
        self.refused = 0
        #: Whether a client is there.
        self.busy = False
        self._filter: Filter | None = None
        self._line: subprocess.Popen | None = None
        self._said = b""
        self._frames: Frames | None = None
        self._send: Sender | None = None
        self._pipe: Pipe | None = None
        #: The session that all of this hangs on, the one that a message of
        #: the client's without any means, and those that are the client's.
        self._base = self._root = ""
        self._sessions: set[str] = set()
        #: What Chrome was asked, by our number: the message, and who waits
        #: for the answer if it is not the client.
        self._asked: dict[int, tuple[int, str, queue.SimpleQueue | None]] = {}
        self._own = 0
        #: On its way to the client: the message, how long it was, who waits
        #: for it, and whether the filter has a say.
        self._queue: deque[tuple[dict, int, queue.SimpleQueue | None, bool]
                           ] = deque()
        self._waiting = 0
        self._news = threading.Condition()
        self._over, self._cut = threading.Event(), False
        self._ending = threading.Lock()
        self._threads = {x: threading.Thread(target=self._work, args=(x,),
                                             daemon=True)
                         for x in (self._inward, self._outward)}
        self._keeper = threading.Thread(target=self._keep, daemon=True)
        self._hearer = threading.Thread(target=self._hear, daemon=True)

    # The start and the end.

    def start(self) -> None:
        """Open it. `Failed` when that does not work: then `close` it."""
        if self._begun:
            with no_stop_yet():
                self._filter = self._begun()
        with no_stop_yet():
            self._line = self._machine.begin("live")
        self._hearer.start()
        self._frames = Frames(self._line.stdout.fileno())
        self._send = Sender(self._line.stdin.fileno(), _STUCK)
        self.address = self._first()
        self._pipe, self._base = self._browser.lend(self)
        for thread in (*self._threads.values(), self._keeper):
            thread.start()

    def _first(self) -> str:
        """Where the machine listens, by its first word."""
        try:
            word = json.loads(self._frames.first(MARK, _FIRST))
            if isinstance(word, dict) and isinstance(word.get("address"), str) \
                    and re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}",
                                     word["address"]):
                return word["address"]
        except EOFError:
            code, said = self._last_words()
            if code == 2:
                raise Failed("the machine's bridge knows no live line. Update "
                             "it there: uv tool upgrade test-bridge") from None
            raise self._machine.trouble(code, said) from None
        except (OSError, ValueError, RecursionError):
            pass
        raise Failed("the machine did not say where it listens")

    def _last_words(self) -> tuple[int, str]:
        """The exit code of a connection that is gone, and what ssh said."""
        with contextlib.suppress(subprocess.TimeoutExpired):
            self._line.wait(5)
        self._hearer.join(1)
        return self._line.returncode or 0, self._said.decode(
            "utf-8", "replace").strip()

    def _hear(self) -> None:
        """Take all that ssh and the machine say as errors, keep the last."""
        with contextlib.suppress(OSError):
            while piece := os.read(self._line.stderr.fileno(), 1 << 16):
                self._said = (self._said + piece)[-_MOST_SAID:]

    def over(self) -> bool:
        """Whether it has ended by itself."""
        return self._over.is_set()

    def _end(self, why: str, more: str = "") -> None:
        """It is over. The first one to say so gives the reason."""
        with self._ending:
            if not self._over.is_set():
                self.why, self.more = why, more
                self._over.set()
        with self._news:
            self._news.notify_all()

    def close(self, why: str) -> None:
        """End it, if it has not ended yet, and wait until all is closed."""
        self._end(why)
        if self._keeper.ident is None:
            self._shut()
        else:
            self._keeper.join()

    def _keep(self) -> None:
        """Say each second that this end is there, and see to it that no part
        goes on without the others."""
        ended = False
        while not self._over.wait(1):
            if self._filter and self._filter.ended():
                self._end("the filter ended")
            elif self._pipe.over:
                self._end(self._pipe.over)
            elif ended:
                # `_inward` had a second to hear so: something that ssh
                # started holds the pipe open.
                self._end("the line to the machine dropped")
            else:
                ended = self._line.poll() is not None
                with contextlib.suppress(OSError):  # `_inward` hears of it
                    self._send.beat()
        self._shut()

    def _shut(self) -> None:
        """Close every part, whatever state it is in."""
        inward, outward = self._threads.values()
        if outward.ident is not None:
            outward.join(_REST)
        self._cut, self.busy = True, False
        if self._base:
            self._browser.shut_out()
        if self._line is not None:
            if self._send is not None:
                # Whoever is in the middle of a frame may be stuck there.
                with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                    self._send.send(
                        OVER, self.why.encode("utf-8", "replace"), _REST)
                    self._line.wait(3)  # it says goodbye to the client
            stop(self._line)
        if self._filter is not None:
            self._filter.stop()
        for thread in (inward, outward, self._hearer):
            if thread.ident is not None:
                thread.join(5)
        if self._line is not None and not inward.is_alive():
            for pipe in (self._line.stdin, self._line.stdout,
                         self._line.stderr):
                pipe.close()

    def _work(self, loop: Callable[[], None]) -> None:
        """One of the two directions, until it ends or fails."""
        try:
            loop()
        except Failed as failed:
            self._end(str(failed), failed.why)
        except EOFError:
            if not self._over.is_set():
                code, said = self._last_words()
                self._end(
                    # So ssh ends when its own questions get no answer.
                    "nothing comes from the machine any more: it may sleep"
                    if code == 255 and not said else
                    f"the line to the machine dropped: {reason(said)}")
        except OSError:
            self._end("the line to the machine takes nothing any more")
        except (ValueError, KeyError, TypeError, RecursionError):
            self._end("what the machine says makes no sense")

    # From the client to Chrome.

    def _inward(self) -> None:
        said = bytearray()
        for kind, data in self._frames:
            if self._over.is_set():
                return
            if kind in (PART, LAST):
                if not self.busy:
                    raise ValueError
                said += data
                if len(said) > MOST_MESSAGE:
                    raise Failed("the client's message is too long")
                if kind == LAST:
                    self._pass(bytes(said))
                    said.clear()
            elif kind == ASK:
                self._answer(json.loads(data))
            elif kind == OVER:
                words = clean(data.decode("utf-8", "replace"))
                raise Failed("the machine says: \"%s\""
                             % words.replace('"', "'"))
            else:
                raise ValueError

    def _no(self, to: str, message: dict) -> str:
        """Why the filter holds *message* to *to* back, or nothing. The one
        place where it is asked, for all that goes either way."""
        if self._filter is None:
            return ""
        if self._root != self._base and message.get("id", 0) >= 0:
            # A client of one page does not say so each time. The filter hears.
            message = {"sessionId": self._root, **message}
        why = self._filter.ask(to, json.dumps(message))
        if not why and message.get("method") in _ROUND_IT:
            why = "it would take other messages past the filter"
        if why:
            self.refused += 1
            why = f"refused by the filter on the Mac: {why}"
        return why

    def _pass(self, raw: bytes) -> None:
        """Hand the client's message on, or say why not."""
        number, session = None, ""
        try:
            message = read(raw)
        except ValueError as error:
            self._put(_error(None, "", _NO_REQUEST if isinstance(error, Unfit)
                             else _NO_JSON, str(error)))
            return
        number, session = message["id"], message.get("sessionId", "")
        if "sessionId" in message and session not in self._sessions:
            self._put(_error(number, session, _NO_SESSION,
                             "Session with given id not found."))
            return
        why = self._no("browser", message)
        if why:
            self._put(_error(number, session, _REFUSED, why))
            return
        self._tell(message, session or self._root, None)

    def _tell(self, message: dict, session: str,
              box: queue.SimpleQueue | None) -> None:
        """Put *message* into Chrome's pipe, with a number of ours."""
        if self._over.is_set():
            return
        ours = self._pipe.number()
        self._asked[ours] = message["id"], message["method"], box
        self._pipe.tell(message["method"], message.get("params", {}), session,
                        ours)

    def _question(self, method: str, params: dict) -> dict:
        """What Chrome answers to the port itself. The filter has its say, as
        for a client; `Failed` when it says no, or Chrome does."""
        self._own -= 1  # no client's number, so the filter can tell
        message = {"id": self._own, "method": method, "params": params}
        why = self._no("browser", message)
        if why:
            raise Refusal(why)
        box: queue.SimpleQueue = queue.SimpleQueue()
        self._tell(message, self._base, box)
        end = time.monotonic() + _ANSWER
        while not self._over.is_set() and time.monotonic() < end:
            with contextlib.suppress(queue.Empty):
                given = box.get(timeout=0.2)
                if "result" in given:
                    return given["result"]
                raise Refusal(clean(str(given["error"]["message"]), 500))
        raise Refusal("Chrome did not answer")

    def _answer(self, asked: dict) -> None:
        """What the port in the machine wants to know for a caller."""
        try:
            given: dict = {}
            if asked["do"] == "version":
                given = self._question("Browser.getVersion", {})
            elif asked["do"] == "list":
                given = self._question("Target.getTargets", {})
            elif asked["do"] == "open":
                self._open(asked["target"])
            else:
                raise ValueError
            said = {"ok": True, "given": given}
        except Refusal as refused:
            said = {"ok": False, "why": str(refused)}
        data = json.dumps(said).encode("ascii")
        if len(data) > MOST_FRAME:
            data = b'{"ok": false, "why": "the answer is too long"}'
        self._send.send(REPLY, data)

    def _open(self, target: str) -> None:
        """A client comes, for the browser or for its page *target*."""
        if self.busy:
            raise ValueError  # the port takes one, and tells the next one so
        root = self._base
        if target:
            given = self._question("Target.attachToTarget", {
                "targetId": str(target), "flatten": True})
            root = given["sessionId"]
        self._root, self._sessions = root, {root}
        self.busy = True

    # From Chrome to the client.

    def take(self, message: dict, size: int) -> bool:
        """Whether *message*, *size* bytes from Chrome, belongs here. It runs
        in the thread that reads Chrome's pipe, so it never waits."""
        if not self._base:
            return False  # `start` is not that far yet
        number, session = message.get("id"), message.get("sessionId", "")
        asked = self._asked.pop(number, None) if type(number) is int else None
        if asked is None and session != self._base \
                and session not in self._sessions:
            return False
        if self._over.is_set() or asked is None and number is not None:
            return True
        box = None
        if asked is not None:
            message["id"], method, box = asked
            if method == "Target.createBrowserContext" \
                    and isinstance(message.get("result"), dict):
                self._browser.no_downloads(
                    str(message["result"].get("browserContextId")))
            if session in (self._base, self._root):
                message.pop("sessionId", None)
        else:
            params = message.get("params")
            other = params.get("sessionId") if isinstance(params, dict) else ""
            if message.get("method") == "Target.detachedFromTarget" \
                    and other == self._root:
                self._end("the page that the client was connected to is gone")
            if session not in self._sessions:
                return True  # of the session below a client's own page
            if message.get("method") == "Target.attachedToTarget":
                self._sessions.add(str(other))
            elif message.get("method") == "Target.detachedFromTarget":
                self._sessions.discard(str(other))
            if session == self._root:
                del message["sessionId"]
        self._put(message, size, box, True)
        return True

    def _put(self, message: dict, size: int = 1000,
             box: queue.SimpleQueue | None = None, asks: bool = False) -> None:
        with self._news:
            self._queue.append((message, size, box, asks))
            self._waiting += size
            full = self._waiting > _MOST_WAITING
            self._news.notify_all()
        if full:
            self._end("the line to the machine is too slow")

    def _outward(self) -> None:
        while True:
            with self._news:
                self._news.wait_for(
                    lambda: self._queue or self._over.is_set())
                if self._cut or not self._queue:
                    return
                message, size, box, asks = self._queue.popleft()
                self._waiting -= size
            why = self._no("client", message) if asks else ""
            if why and "id" not in message:
                continue  # an event: nobody waits for it
            if why:
                message = _error(message["id"], message.get("sessionId", ""),
                                 _REFUSED, why)
            if box is not None:
                box.put(message)
            else:
                self._send.message(json.dumps(message).encode("ascii"))
