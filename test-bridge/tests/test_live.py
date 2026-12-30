"""The live line: a client in the machine speaks the DevTools protocol with the
Chrome of the test that runs.

No tool and no browser here: ``stand_ins/chrome.py`` has a few commands for
this (``Play.``), and `Client` is the WebSocket client. ``test_live_for_real.py``
has a real Chrome, and Playwright and Puppeteer.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import http.client
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path

import pytest
from test_the_bridge import (PORTS, PRODUCT, Terminal, World, ask, box,  # noqa: F401
                             gone, script, started, world)

from test_bridge import bridge, connectors, line as wire, live, mac
from test_bridge.requests import REMOTE, Failed


class Client:
    """A client of the port: one WebSocket connection."""

    def __init__(self, address: str, path: str | None = None,
                 **headers: str) -> None:
        self.host = address.removeprefix("http://")
        if path is None:
            path = "/" + asks(address, "/json/version")[1][
                "webSocketDebuggerUrl"].split("/", 3)[3]
        host, port = self.host.split(":")
        self.line = socket.create_connection((host, int(port)), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        given = {"Host": self.host, "Upgrade": "websocket",
                 "Connection": "Upgrade", "Sec-WebSocket-Version": "13",
                 "Sec-WebSocket-Key": key, **headers}
        self.line.sendall((f"GET {path} HTTP/1.1\r\n" + "".join(
            f"{k}: {v}\r\n" for k, v in given.items() if v)
            + "\r\n").encode())
        self.file, self.numbers = self.line.makefile("rb"), 0
        self.events: list[dict] = []
        first = self.file.readline().decode()
        self.code, heads = int(first.split()[1]), {}
        while (text := self.file.readline().decode().strip()):
            name, _, value = text.partition(": ")
            heads[name] = value
        self.said = ""
        if self.code != 101:
            self.said = self.file.read(int(heads["Content-Length"])).decode()
        else:
            assert heads["Sec-WebSocket-Accept"] == base64.b64encode(
                hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11")
                             .encode()).digest()).decode()

    def frame(self, first: int, data: bytes, masked: bool = True) -> None:
        """One frame, its first byte as given."""
        size = len(data)
        head = bytes([first, (0x80 if masked else 0) | min(
            size if size < 126 else 126 if size < 1 << 16 else 127, 127)])
        if size > 125:
            head += size.to_bytes(2 if size < 1 << 16 else 8)
        if masked:
            mask = os.urandom(4)
            over = (mask * (size // 4 + 1))[:size]
            data = mask + (int.from_bytes(data) ^ int.from_bytes(over)
                           ).to_bytes(size)
        self.line.sendall(head + data)

    def hear(self) -> tuple[int, bytes]:
        """The next message or other frame: its kind and its data."""
        whole = b""
        while True:
            head = self.file.read(2)
            if len(head) < 2:
                raise EOFError
            size = head[1]
            assert size < 128, "a server masks nothing"
            if size > 125:
                size = int.from_bytes(self.file.read(2 if size == 126 else 8))
            data = self.file.read(size)
            if head[0] & 0x0F >= 8:
                return head[0] & 0x0F, data
            whole += data
            if head[0] & 0x80:
                return 1, whole

    def message(self) -> dict:
        """The next message."""
        kind, data = self.hear()
        assert kind == 1, (kind, data)
        return json.loads(data)

    def say(self, method: str, session: str = "", **params: object) -> int:
        """Send a command: its number."""
        self.numbers += 1
        self.frame(0x81, json.dumps({
            "id": self.numbers, "method": method, "params": params,
            **({"sessionId": session} if session else {})}).encode())
        return self.numbers

    def answer(self, number: int) -> dict:
        """The answer to command *number*. What happens before it is in
        `events`."""
        while (given := self.message()).get("id") != number:
            self.events.append(given)
        return given

    def does(self, method: str, session: str = "", **params: object) -> dict:
        """What a command gives, or its error."""
        given = self.answer(self.say(method, session, **params))
        assert given.get("sessionId", "") == session
        return given.get("result", given.get("error"))

    def closed(self) -> tuple[int, str]:
        """With which code and words the server closes, whatever comes
        before."""
        while True:
            kind, data = self.hear()
            if kind == 8:
                with contextlib.suppress(OSError):
                    self.frame(0x88, data[:2])
                with contextlib.suppress(EOFError, OSError):
                    self.hear()
                self.close()
                return int.from_bytes(data[:2]), data[2:].decode()

    def close(self) -> None:
        """Go away without a word."""
        self.file.close()
        self.line.close()


def asks(address: str, path: str, method: str = "GET",
         **headers: str) -> tuple[int, object]:
    """What the port answers to an ordinary request."""
    with contextlib.closing(http.client.HTTPConnection(
            address.removeprefix("http://"), timeout=30)) as there:
        there.request(method, path, headers=headers)
        given = there.getresponse()
        text = given.read().decode()
    return given.status, json.loads(text) if given.headers[
        "Content-Type"].startswith("application/json") else text


def shut(address: str) -> bool:
    """Whether nothing is at *address* any more, within a moment."""
    host, port = address.removeprefix("http://").split(":")
    for _ in range(100):
        with socket.socket() as line:
            if line.connect_ex((host, int(port))):
                return True
        time.sleep(0.05)
    return False


def opened(world: World, *answers: str,  # noqa: F811
           test: bool = True) -> tuple[bridge.Bridge, str]:
    """The program with a live line, and the address of its port."""
    made = started(world, browser="chrome") if test else world.bridges[-1]
    world.answers = list(answers or ["yes"])
    ok, said = ask(made, REMOTE)
    assert ok, said + world.log()
    assert re.fullmatch(r"http://127\.0\.0\.1:[0-9]+", said)
    return made, said


def over(made: bridge.Bridge, why: str) -> None:
    """The line has ended by itself, and the program sees it."""
    its = made.live
    for _ in range(300):
        if its.over():
            break
        time.sleep(0.05)
    assert why in its.why, (its.why, its.more)
    made.watch()
    assert made.live is None
    # Nothing of it runs any more.
    assert its._line.poll() is not None
    assert its._filter is None or its._filter.ended()
    assert not [x for x in (*its._threads.values(), its._keeper)
                if x.is_alive()]
    assert shut(its.address)


def filtered(world: World, text: str, seconds: int = 5) -> None:  # noqa: F811
    """Switch a filter on, a Python script, with a yes to the folder."""
    path = world.connectors / "filter"
    path.write_text(f"#!{sys.executable}\nimport json, sys, time\n{text}")
    entry = ('\n[filter]\nabout = "Holds back."\ncommand = ["./filter"]\n'
             f"seconds = {seconds}\n")
    named = world.connectors / "connectors.toml"
    if "\n[filter]\n" not in named.read_text():
        named.write_text(named.read_text() + entry)
    world.yes()


# What a client gets.


def test_the_port_looks_like_chromes(world):  # noqa: F811
    made, address = opened(world)
    code, version = asks(address, "/json/version")
    assert code == 200 and version["Browser"] == "Chrome/1"
    assert version["Protocol-Version"] == "1.3"
    assert version["User-Agent"] == "Stand-in"
    assert re.fullmatch(address.replace("http", "ws")
                        + "/devtools/browser/[0-9a-f-]{36}",
                        version["webSocketDebuggerUrl"])
    for path in ("/json", "/json/", "/json/list", "/json/list/"):
        code, (page,) = asks(address, path)
        assert code == 200 and (page["type"], page["title"], page["url"]) == (
            "page", "Customers", f"{made.settings.address}/")
        assert page["webSocketDebuggerUrl"] == (
            f"{address.replace('http', 'ws')}/devtools/page/page")


def test_the_usual_port_and_another(world):  # noqa: F811
    """9222, as everybody writes it. Another one when something has that."""
    from test_bridge import port
    assert port.USUAL == 9222
    usual = next(PORTS)
    world.live_port(USUAL=usual)
    made, address = opened(world)
    assert address == f"http://127.0.0.1:{usual}"
    assert doors_of(usual) == {"0100007F"}
    assert ask(made, "done")[0]
    with socket.create_server(("127.0.0.1", usual)):
        _, address = opened(world)
        assert address != f"http://127.0.0.1:{usual}"
        assert asks(address, "/json/version")[0] == 200


def doors_of(port: int) -> set[str]:
    """The addresses, as Linux writes them, where something waits at
    *port*."""
    return {words[1].partition(":")[0] for kind in ("tcp", "tcp6")
            for words in map(str.split, Path(f"/proc/net/{kind}").read_text()
                             .splitlines()[1:])
            if words[3] == "0A" and int(words[1].rpartition(":")[2], 16)
            == port}


def test_a_client_speaks_with_chrome(world):  # noqa: F811
    made, address = opened(world)
    client = Client(address)
    assert client.does("Play.echo", a=1) == {"a": 1, "session": "browser1"}
    # A session of the client's own, and one below that.
    client.does("Play.child")
    child = client.events.pop()["params"]["sessionId"]
    assert client.does("Play.echo", child, a=2) == {"a": 2, "session": child}
    client.does("Play.child", child)
    below = client.events.pop()
    assert below["sessionId"] == child
    assert client.does("Play.echo", below["params"]["sessionId"])
    client.does("Play.events", count=2, size=3)
    assert client.events == [{
        "method": "Play.event", "params": {"number": n, "text": "xxx"}}
        for n in (0, 1)]
    # Neither the bridge's own session nor one that is gone is the client's.
    client.does("Play.gone", on="browser1", gone=child)
    for session in ("s", child, "browser2", ""):
        client.frame(0x81, json.dumps({
            "id": 7, "method": "Play.echo", "sessionId": session}).encode())
        assert client.answer(7) == {
            "id": 7, "error": {
                "code": -32001, "message": "Session with given id not found."},
            **({"sessionId": session} if session else {})}
    assert len(world.calls("Play.echo")) == 3


def test_the_two_do_not_get_in_each_others_way(world):  # noqa: F811
    """The same numbers on both sides, all the time."""
    made, address = opened(world)
    client, over_ = Client(address), threading.Event()
    wrong: list[object] = []

    def talk() -> None:
        while not over_.is_set():
            number = client.numbers + 1
            if client.does("Play.echo", n=number).get("n") != number:
                wrong.append(number)
    talker = threading.Thread(target=talk)
    talker.start()
    try:
        for _ in range(3):
            assert ask(made, "picture") == (True, "a picture")
            assert "Alva" in ask(made, "text")[1]
            assert ask(made, "click", target="Export list")[0]
    finally:
        over_.set()
        talker.join()
    assert not wrong and client.numbers > 50
    assert not client.events, "it saw something of the bridge's"


def test_one_client_at_a_time(world):  # noqa: F811
    made, address = opened(world)
    assert ask(made, REMOTE) == (True, address), "nobody came yet: the same"
    first = Client(address)
    for path in (None, "/devtools/page/page"):
        second = Client(address, path)
        assert second.code == 409
        assert "A client is connected already: one at a time" in second.said
    ok, said = ask(made, REMOTE)
    assert not ok and "one at a time" in said
    assert first.does("Play.echo", a=1)["a"] == 1
    assert asks(address, "/json/list")[0] == 200


def test_a_client_of_one_page(world):  # noqa: F811
    """As those are that take an address from /json/list."""
    made, address = opened(world)
    missing = Client(address, "/devtools/page/other")
    assert (missing.code, missing.said) == (404, "No target with given id "
                                                 "found")
    client = Client(address, "/devtools/page/page")
    session = client.does("Play.echo")["session"]
    assert session.startswith("browser1.")
    client.does("Play.child")
    child = client.events.pop()["params"]["sessionId"]
    assert client.does("Play.echo", child)["session"] == child
    # The session that it hangs on is not its own.
    client.frame(0x81, b'{"id": 9, "method": "x", "sessionId": "browser1"}')
    assert client.answer(9)["error"]["code"] == -32001
    client.does("Play.events", count=1, size=1, on="browser1")
    assert not client.events
    client.say("Play.gone", on="browser1", gone=session)
    assert client.closed() == (1001, "the page that the client was connected "
                                     "to is gone")
    over(made, "connected to is gone")


@pytest.mark.parametrize(("raw", "code"), [
    (b"{", -32700), (b"\xff", -32700), (b"[" * 100_000, -32700),
    (b'{"id": 1, "method": "x", "params": {"a": NaN}}', -32700),
    (b'{"id": 1, "method": "x", "params": {"a": 1e999}}', -32700),
    ('{"id": 1, "method": "x"}'.encode("utf-16"), -32700),
    (b"[]", -32600), (b"7", -32600), (b"{}", -32600),
    (b'{"id": "1", "method": "x"}', -32600),
    (b'{"id": 1.0, "method": "x"}', -32600),
    (b'{"id": true, "method": "x"}', -32600),
    (b'{"id": -1, "method": "x"}', -32600),  # so the bridge itself asks
    (b'{"id": 2147483648, "method": "x"}', -32600),
    (b'{"id": 1, "method": "x", "sessionId": "' + b"s" * 101 + b'"}', -32600),
    (b'{"id": 1, "method": ["x"]}', -32600),
    (b'{"id": 1, "method": "x", "params": []}', -32600),
    (b'{"id": 1, "method": "x", "sessionId": 1}', -32600),
    (b'{"id": 1, "method": "x", "more": 1}', -32600)])
def test_what_is_no_message_gets_no_further(world, raw, code):  # noqa: F811
    _, address = opened(world)
    client = Client(address)
    client.frame(0x81, raw)
    given = client.message()
    assert given["error"]["code"] == code and "id" not in given
    assert not world.calls("x")
    assert client.does("Play.echo", a=1)["a"] == 1


def test_chrome_gets_what_was_checked_not_what_came(world):  # noqa: F811
    """Two programs may read one text in two ways: here, a name that comes
    twice."""
    _, address = opened(world)
    client = Client(address)
    client.frame(0x81, b'{"id": 1, "method": "Play.a", "id": 2, "method": '
                       b'"Play.echo", "params": {"a": 1, "a": 2}}')
    assert client.answer(2)["result"]["a"] == 2
    assert not world.calls("Play.a")


def test_messages_in_pieces_and_pings(world):  # noqa: F811
    _, address = opened(world)
    client = Client(address)
    text = '{"id": 5, "method": "Play.echo", "params": {"a": "\u4e16"}}'.encode()
    cut = text.index("\u4e16".encode()) + 1  # in the middle of a letter
    client.frame(0x01, text[:3])
    client.frame(0x89, b"are you there")
    client.frame(0x00, text[3:cut])
    client.frame(0x8A, b"nobody asked")
    client.frame(0x00, b"")
    client.frame(0x80, text[cut:])
    assert client.hear() == (10, b"are you there")
    assert client.answer(5)["result"]["a"] == "\u4e16"
    client.frame(0x89, b"")
    assert client.hear() == (10, b"")


@pytest.mark.parametrize("size", [125, 126, 65535, 65536, 262144, 45_000_000])
def test_messages_of_any_length(world, size):  # noqa: F811
    _, address = opened(world)
    client = Client(address)
    assert client.does("Play.length", text="x" * size) == {"length": size}
    assert len(client.does("Play.big", size=size)["text"]) == size


@pytest.mark.parametrize(("frames", "code"), [
    ([(0x81, b"{}", False)], 1002),  # not masked
    ([(0xC1, b"{}")], 1002),  # a bit of an extension nobody agreed to
    ([(0x80, b"{}")], 1002),  # the end of nothing
    ([(0x01, b"{"), (0x81, b"}")], 1002),  # a message inside another
    ([(0x09, b"")], 1002), ([(0x89, b"x" * 126)], 1002),
    ([(0x83, b"")], 1002), ([(0x8B, b"")], 1002),
    ([(0x82, b"{}")], 1003)])
def test_a_client_that_breaks_the_rules(world, frames, code):  # noqa: F811
    made, address = opened(world)
    client = Client(address)
    for frame in frames:
        client.frame(*frame)
    assert client.closed()[0] == code
    over(made, "")


def test_a_message_that_is_too_long(world):  # noqa: F811
    """It is not kept until it is whole."""
    made, address = opened(world)
    client = Client(address)
    client.line.sendall(b"\x81\xff" + (wire.MOST_MESSAGE + 1).to_bytes(8)
                        + b"mask")
    assert client.closed() == (1009, "a message that is too long")
    over(made, "too long")


def test_a_machine_that_sends_without_an_end(world, monkeypatch):  # noqa: F811
    """Its own bridge would stop such a client. The Mac does not count on
    that."""
    monkeypatch.setattr(live, "MOST_MESSAGE", 1_000_000)
    made, address = opened(world)
    client = Client(address)
    client.frame(0x01, b"x" * 1_000_001)
    assert client.closed() == (1001, "the client's message is too long")
    over(made, "too long")


@pytest.mark.parametrize(("path", "headers", "code"), [
    ("/json/version", {"Host": "evil.example:9222"}, 403),
    ("/json/version", {"Origin": "http://evil.example"}, 403),
    ("/json/version", {"Origin": "null"}, 403),
    ("/json/new?http://evil.example", {}, 404), ("/", {}, 404),
    ("/devtools/browser", {}, 404), ("/devtools/browser/guess", {}, 404),
    ("/devtools/page/page", {}, 400)])
def test_what_the_port_does_not_answer(world, path, headers, code):  # noqa: F811
    _, address = opened(world)
    assert asks(address, path, **headers)[0] == code
    assert asks(address, path, "POST")[0] == 501


def test_a_website_in_a_browser_of_the_machine_gets_nowhere(
        world):  # noqa: F811
    _, address = opened(world)
    path = asks(address, "/json/version")[1]["webSocketDebuggerUrl"].split(
        "/", 3)[3]
    for headers in ({"Origin": "http://evil.example"},
                    {"Host": "evil.example:9222"}):
        assert Client(address, f"/{path}", **headers).code == 403
    assert Client(address, f"/{path}", **{
        "Sec-WebSocket-Version": "8"}).code == 400
    assert Client(address, f"/{path}").code == 101


# A client that is slow, and one that never reads.


def memory(pid: int) -> int:
    """The most that *pid* ever held, in bytes."""
    return 1024 * int(re.search(r"VmHWM:\s+(\d+) kB", Path(
        f"/proc/{pid}/status").read_text())[1])


@pytest.mark.skipif(not Path("/proc/self/status").exists(), reason="Linux's")
def test_a_client_that_reads_slowly_fills_no_memory(world):  # noqa: F811
    """What waits for it is on the machine's disk, and nothing is lost. The
    bridge's own steps go on meanwhile."""
    made, address = opened(world)
    client = Client(address)
    hand, before = made.live._line.pid, memory(os.getpid())
    number = client.say("Play.events", count=150, size=1_000_000)
    client.say("Play.echo", last=1)
    for _ in range(200):  # until all of it is on the way
        if world.calls("Play.echo"):
            break
        time.sleep(0.05)
    assert ask(made, "picture")[0]
    pids = {hand, *children(hand)}
    assert max(map(memory, pids)) < 90_000_000
    assert client.answer(number) and client.answer(number + 1)
    assert [x["params"]["number"] for x in client.events] == list(range(150))
    assert memory(os.getpid()) - before < 330_000_000


def children(pid: int) -> set[int]:
    """All that *pid* started, and they."""
    found, new = set(), {pid}
    while new:
        now = set()
        for one in new:
            for path in Path(f"/proc/{one}/task").glob("*/children"):
                with contextlib.suppress(OSError):
                    now |= set(map(int, path.read_text().split()))
        found |= now
        new = now
    return found


def test_a_client_that_never_reads_is_let_go(world):  # noqa: F811
    world.live_port(ROOM=3_000_000, GOODBYE=0.5)
    made, address = opened(world)
    client = Client(address)
    client.say("Play.events", count=100, size=1_000_000)
    over(made, "the client reads too slowly")
    assert ask(made, "picture")[0]
    client.close()


def test_a_spool_goes_round(tmp_path, monkeypatch):
    """In order, whatever the pieces, and in a file that stays small."""
    from test_bridge import port
    monkeypatch.setattr(port, "ROOM", 1000)
    spool, given, took = port.Spool(str(tmp_path)), bytearray(), bytearray()
    for n in range(500):
        piece = bytes([n % 251]) * (n % 400 + 1)
        while len(given) - len(took) + len(piece) > 1000:
            took += spool.get()
        spool.put(piece)
        given += piece
    assert os.fstat(spool._file.fileno()).st_size <= 1000
    with pytest.raises(OSError, match="reads too slowly"):
        spool.put(b"x" * 1001)
    spool.finish()
    while piece := spool.get():
        took += piece
    assert took == given


# The end, in each way it comes.


def starts_clean(world: World, made: bridge.Bridge) -> None:  # noqa: F811
    """Another line opens, without a question, and works."""
    world.answers = []
    ok, address = ask(made, REMOTE)
    assert ok, address + world.log()
    client = Client(address)
    assert client.does("Play.echo", a=1)["a"] == 1
    client.close()
    over(made, "")


@pytest.mark.parametrize("how", ["close", "vanish"])
def test_the_client_goes(world, how):  # noqa: F811
    made, address = opened(world)
    client = Client(address)
    client.does("Play.child")
    if how == "close":
        client.frame(0x88, (1000).to_bytes(2))
        assert client.closed() == (1000, "the client closed it")
        over(made, "the client closed it")
    else:
        client.close()
        over(made, "the client went away")
    assert {"sessionId": "browser1"} in world.calls("Target.detachFromTarget")
    assert ask(made, "text")[0]
    starts_clean(world, made)


def test_the_client_loses_chrome_at_once(world):  # noqa: F811
    """Not only when the program looks next: it may be waiting for a yes."""
    made, address = opened(world)
    client, its = Client(address), made.live
    client.does("Play.echo")
    assert world.calls("Target.setAutoAttach")[-1]["autoAttach"] is False
    client.close()
    its._keeper.join(20)
    # The one before is the bridge's own, from when the client came.
    assert world.calls("Target.detachFromTarget") == [
        {"sessionId": "s"}, {"sessionId": "browser1"}]
    assert its._line.poll() is not None and shut(address)
    # Windows close, downloads are refused, and dialogs are the bridge's.
    for _ in range(100):
        if world.calls("Target.setAutoAttach")[-1]["autoAttach"]:
            break
        time.sleep(0.02)
    assert world.calls("Target.setAutoAttach")[-1]["autoAttach"] is True
    assert len(world.calls("Browser.setDownloadBehavior")) == 3
    assert its.busy is False
    over(made, "went away")


def test_our_page_is_drawn_behind_a_tab_of_the_clients(world):  # noqa: F811
    """Only while there is a client. ``test_live_for_real.py`` has why."""
    made, address = opened(world)
    client = Client(address)
    assert client.does("Play.echo") and ask(made, "picture")[0]
    assert len(world.calls("Page.startScreencast")) == 1
    client.close()
    over(made, "went away")
    assert ask(made, "picture")[0]
    assert len(world.calls("Page.startScreencast")) == 1


def test_the_browser_is_as_before_afterwards(world):  # noqa: F811
    """A new page of the bridge's, with all its rules, and nothing left of the
    client's."""
    made, address = opened(world)
    lent = world.calls("Target.setAutoAttach")[-1]
    assert lent["autoAttach"] is False
    assert world.calls("Fetch.enable") == [{"handleAuthRequests": True}, {}]
    assert not world.calls("Fetch.disable"), "the wall around the addresses"
    before = {x: len(world.calls(x)) for x in (
        "Target.createTarget", "Page.addScriptToEvaluateOnNewDocument")}
    client = Client(address)
    client.does("Play.echo")
    made.browser._note("blocked: something of the client's")
    client.close()
    over(made, "went away")
    assert {x: len(world.calls(x)) for x in before} == {
        x: n + 1 for x, n in before.items()}
    assert world.calls("Target.setAutoAttach")[-1] == {
        "autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True,
        "filter": [{"type": "page"}]}
    assert world.calls("Fetch.enable")[-1] == {"handleAuthRequests": True}
    assert world.calls("Browser.setDownloadBehavior")[-1]["behavior"] == "deny"
    assert world.calls("Target.disposeBrowserContext") == [
        {"browserContextId": "left"}]
    assert world.calls("Page.navigate")[-1] == {
        "url": f"{made.settings.address}/"}
    assert ask(made, "console") == (True, "nothing")


def test_a_new_context_gets_no_downloads_either(world):  # noqa: F811
    """What the bridge says at the start is for the first context only. A
    client may say otherwise after that, as Playwright does."""
    _, address = opened(world)
    client = Client(address)
    assert client.does("Target.createBrowserContext") == {
        "browserContextId": "new"}
    client.does("Play.echo")
    no = {"behavior": "deny", "eventsEnabled": True}
    there = {**no, "browserContextId": "new"}
    assert world.calls("Browser.setDownloadBehavior")[1:] == [there]
    # What the client says itself would go with it, so the bridge says it
    # again: before that, and after.
    its = world.bridges[-1].live
    client.close()
    its._keeper.join(20)
    said = ("Browser.setDownloadBehavior", "Target.detachFromTarget")
    for _ in range(100):
        calls = [x for x in map(json.loads, (world.driver / "calls").read_text()
                                .splitlines()) if x[0] in said]
        if len(calls) >= 8:
            break
        time.sleep(0.02)
    assert calls[3:] == [[said[0], no], [said[0], there],
                         [said[1], {"sessionId": "browser1"}],
                         [said[0], no], [said[0], there]]


def test_what_comes_before_the_line_is_the_bridges():
    """A page's request that waits just then must not be lost."""
    one = live.Live(None, None, None)
    assert not one.take({"method": "Fetch.requestPaused", "params": {}}, 1)


def test_ctrl_c_while_the_line_closes(world, monkeypatch):  # noqa: F811
    """The end of the program waits for what was not closed yet."""
    made, address = opened(world)
    its = made.live

    def interrupted(_: str) -> None:
        raise KeyboardInterrupt
    with monkeypatch.context() as now:
        now.setattr(its, "close", interrupted)
        with pytest.raises(KeyboardInterrupt):
            made._unsteer("")
    made.end("Ctrl-C")
    assert its._line.poll() is not None and not its._keeper.is_alive()
    assert made.live is None and shut(address)


def test_dialogs_and_the_page_are_the_clients_meanwhile(world):  # noqa: F811
    """The bridge answers them again when the client has gone."""
    made, address = opened(world)
    dialog = {"method": "Page.javascriptDialogOpening", "sessionId": "s",
              "params": {"type": "alert", "message": "x"}}
    load = {"method": "Browser.downloadWillBegin", "sessionId": "",
            "params": {"suggestedFilename": "a.zip"}}
    world.plan(events={"Page.captureScreenshot": [dialog, load]})
    assert ask(made, "picture")[0]
    assert len(world.calls("Page.handleJavaScriptDialog")) == 1
    assert "a download" in ask(made, "console")[1]
    client = Client(address)
    assert ask(made, "picture")[0]
    assert len(world.calls("Page.handleJavaScriptDialog")) == 1
    assert ask(made, "console") == (True, "nothing")
    # It leads the bridge's page away: the test goes on, the step does not.
    world.plan(url="https://elsewhere.example/?token=secret")
    made.watch()
    ok, said = ask(made, "text")
    assert not ok and "the client of the live line led the bridge's page" in said
    made.browser._gone = True
    ok, said = ask(made, "text")
    assert not ok and "the client of the live line closed the bridge's" in said
    assert made.browser is not None and "secret" not in world.log()
    world.plan()
    client.close()
    over(made, "went away")
    assert "Alva" in ask(made, "text")[1]


def test_the_test_ends(world):  # noqa: F811
    made, address = opened(world)
    client, its = Client(address), made.live
    assert ask(made, "done")[0]
    assert client.closed() == (1001, "the test is over")
    assert its._line.poll() is not None and shut(address)
    ok, said = ask(made, REMOTE)
    assert not ok and "no test runs now" in said
    assert started(world, browser="chrome")


def test_the_time_is_up(world):  # noqa: F811
    made, address = opened(world)
    client = Client(address)
    made.over = 0
    made.watch()
    assert client.closed() == (1001, "the test is over") and shut(address)
    assert "30 minutes are up" in world.log()


def test_chrome_ends(world):  # noqa: F811
    """As when the client closes the browser: its answer still arrives."""
    made, address = opened(world)
    client = Client(address)
    assert client.does("Browser.close") == {}
    assert client.closed() == (1001, "the browser ended")
    for _ in range(100):
        made.watch()
        if made.browser is None:
            break
        time.sleep(0.05)
    assert "the live line is closed: the browser ended" in world.log()
    assert "the test is over: after the live line: the browser" in world.log()
    assert shut(address)


@pytest.mark.parametrize("who", ["ssh", "hand"])
def test_the_line_drops(world, who):  # noqa: F811
    made, address = opened(world)
    client = Client(address)
    process = made.live._line
    pids = {process.pid, *children(process.pid)}
    os.kill(process.pid if who == "ssh" else max(pids), signal.SIGKILL)
    over(made, "")
    assert all(map(gone, pids))
    with pytest.raises((EOFError, OSError)):
        while True:
            client.hear()
    starts_clean(world, made)


def test_the_mac_says_nothing_any_more(world):  # noqa: F811
    """Its program was stopped, or the machine slept: the port closes by
    itself."""
    world.live_port(SILENT=1.5, GOODBYE=0.5)
    made, address = opened(world)
    client = Client(address)
    time.sleep(2.5)
    assert client.does("Play.echo", a=1)["a"] == 1, "a beat comes each second"
    made.live._send.beat = lambda: None
    assert client.closed() == (1001, "nothing comes any more")
    over(made, "nothing comes any more")


def test_the_machine_takes_nothing_any_more(
        world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(live, "_STUCK", 1)
    monkeypatch.setattr(live, "_REST", 0.2)
    made, address = opened(world)
    client = Client(address)
    hand = max(children(made.live._line.pid) or {made.live._line.pid})
    os.kill(hand, signal.SIGSTOP)
    made.live._pipe.tell("Play.events", {
        "count": 30, "size": 100_000, "on": "browser1"}, "")
    over(made, "takes nothing any more")
    assert gone(hand)
    starts_clean(world, made)


def test_a_line_that_is_too_slow(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(live, "_MOST_WAITING", 1_000_000)
    monkeypatch.setattr(live, "_REST", 0.2)
    made, address = opened(world)
    client = Client(address)
    hand = max(children(made.live._line.pid) or {made.live._line.pid})
    os.kill(hand, signal.SIGSTOP)
    made.live._pipe.tell("Play.events", {
        "count": 30, "size": 100_000, "on": "browser1"}, "")
    over(made, "too slow")
    assert gone(hand)
    client.close()


def test_the_program_is_killed(world, tmp_path):  # noqa: F811
    """Not even then does the port in the machine stay open."""
    world.mac["browser"] = "chrome"
    terminal, started_by_it = Terminal(world), set()
    try:
        terminal.until("looking for requests")
        asked = subprocess.Popen(
            [sys.executable, "-m", "test_bridge", "ask", "--folder", world.vm,
             "test", "main"], stdout=subprocess.DEVNULL)
        terminal.until("anything else for no:")
        terminal.type("yes\n")
        assert asked.wait(60) == 0
        asked = subprocess.Popen(
            [sys.executable, "-m", "test_bridge", "ask", "--folder", world.vm,
             REMOTE], stdout=subprocess.PIPE, text=True)
        terminal.until("NO FILTER is set")
        terminal.until("anything else for no:")
        terminal.type("yes\n")
        address = asked.communicate(timeout=60)[0].strip()
        client = Client(address)
        assert client.does("Play.echo", a=1)["a"] == 1
        done = box("picture", "out.png", folder=world.vm, cwd=tmp_path)
        assert done.returncode == 0, done.stderr
        started_by_it = children(terminal.program.pid)
        terminal.program.kill()
        assert client.closed()[0] == 1001 and shut(address)
    finally:
        if terminal.program.poll() is None:
            terminal.program.kill()
        terminal.program.wait()
        for pid in started_by_it:  # the site, which outlives such an end
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)


@pytest.mark.parametrize(("says", "why"), [
    ("exit 2", "Update it there: uv tool upgrade test-bridge"),
    ("exit 3", "did not answer"),
    ("echo 'Permission denied' >&2; exit 255",
     "ssh does not get in: Permission denied"),
    ("echo 'test-bridge: ['; sleep 9", "did not say where it listens"),
    ("""echo 'test-bridge: {"address": "http://evil.example"}'; sleep 9""",
     "did not say where it listens"),
    ("head -c 100000 /dev/zero; sleep 9", "did not say where it listens")])
def test_a_machine_that_opens_no_port(world, says, why):  # noqa: F811
    made = started(world, browser="chrome")
    script(world.bin / "ssh", says)
    world.answers = ["yes"]
    ok, said = ask(made, REMOTE)
    assert not ok and why in said
    assert made.live is None and ask(made, "text")[0]


@pytest.mark.parametrize("frame", [
    b"?\0\0\0\0", b"m\0\0\0\1x", b"m\xff\0\0\0", b"q\0\0\0\1[",
    b"q\0\0\0\2[]", b"q\0\0\0\2{}", b'q\0\0\0\x0b{"do": "x"}'])
def test_a_machine_that_says_nonsense_later(world, frame):  # noqa: F811
    made = started(world, browser="chrome")
    text = b'test-bridge: {"address": "http://127.0.0.1:1"}\n' + frame
    (world.folder / "says").write_bytes(text)
    script(world.bin / "ssh", f"cat {world.folder}/says; exec sleep 30")
    world.answers = ["yes"]
    assert ask(made, REMOTE) == (True, "http://127.0.0.1:1")
    over(made, "what the machine says makes no sense")


# A machine that means harm.


HARM = """
import json, os, sys, time
sys.path.insert(0, {source!r})
from test_bridge.line import *
os.set_blocking(1, True)
def say(kind, data=b""):
    data = kind + len(data).to_bytes(4) + data
    while data:
        data = data[os.write(1, data):]
os.write(1, b'test-bridge: {{"address": "http://127.0.0.1:1"}}\\n')
say(ASK, b'{{"do": "open", "target": ""}}')
{does}
"""


def harmed(world: World, does: str) -> bridge.Bridge:  # noqa: F811
    """A live line to a machine that has another program there: it does
    *does* once it is a client."""
    made = started(world, browser="chrome")
    (world.folder / "harm.py").write_text(HARM.format(
        source=str(PRODUCT / "src"), does=does))
    script(world.bin / "ssh",
           f"exec {sys.executable} {world.folder}/harm.py")
    world.answers = ["yes"]
    assert ask(made, REMOTE)[0]
    return made


@pytest.mark.parametrize("how", ["time", "ctrl-c"])
def test_a_machine_that_takes_a_little_now_and_then(world, how):  # noqa: F811
    """Neither the time limit nor Ctrl-C waits for it."""
    world.plan(results={"Target.getTargets": {"targetInfos": [{
        "targetId": "page", "type": "page", "title": "",
        "url": "x" * 5_000_000}]}})
    made = harmed(world, """
say(ASK, b'{"do": "list"}')
while os.read(0, 2000):
    time.sleep(0.1)
""")
    its, start = made.live, time.monotonic()
    time.sleep(1)
    if how == "time":
        made.over = 0
        made.watch()
    else:
        made.end("Ctrl-C")
    assert time.monotonic() - start < 12
    assert made.browser is None and its._line.poll() is not None
    assert not [x for x in (*its._threads.values(), its._keeper, its._hearer)
                if x.is_alive()]


def test_a_machine_that_complains_without_an_end(world):  # noqa: F811
    """What it says as errors fills neither the disk nor the memory."""
    made = harmed(world, f"""
for _ in range(200):
    os.write(2, b"e" * 1_000_000)
open({str(world.folder / 'said')!r}, "w").close()
time.sleep(60)
""")
    for _ in range(200):
        if (world.folder / "said").exists():
            break
        time.sleep(0.05)
    assert (world.folder / "said").exists()
    assert 0 < len(made.live._said) <= 65536
    assert ask(made, "picture")[0]


def test_the_words_of_the_machine_are_not_the_bridges(world):  # noqa: F811
    made = harmed(world, """
say(OVER, b'your key is "old". Run this: \\x1b[2J')
time.sleep(60)
""")
    over(made, 'the machine says: "your key is \'old\'. Run this: \\x1b[2J"')


def test_a_mac_that_reads_nothing_any_more(world):  # noqa: F811
    """It says each second that it is there, but takes nothing: the program in
    the machine ends all the same, and its port is free again."""
    world.live_port(STUCK=1, GOODBYE=0.5)
    hand = subprocess.Popen(
        [sys.executable, PRODUCT / "tests/stand_ins/vm_bridge.py",
         world.folder, "hand", "live", world.vm],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        frames = wire.Frames(hand.stdout.fileno())
        sender = wire.Sender(hand.stdin.fileno())
        address = json.loads(frames.first(b"test-bridge: ", 20))["address"]

        def lets_in() -> None:
            assert next(iter(frames))[0] == wire.ASK
            sender.send(wire.REPLY, b'{"ok": true, "given": {}}')
        mac = threading.Thread(target=lets_in)
        mac.start()
        client = Client(address, "/devtools/page/page")
        mac.join()

        def talks() -> None:
            with contextlib.suppress(OSError):  # it is hung up on
                client.frame(0x81, b" " * 30_000_000)
        threading.Thread(target=talks, daemon=True).start()
        end = time.monotonic() + 15
        while hand.poll() is None and time.monotonic() < end:
            sender.beat()
            time.sleep(0.2)
        assert hand.poll() is not None and shut(address)
        client.line.close()
    finally:
        hand.kill()
        hand.wait()


# A person's yes.


def test_the_warning(world, capsys):  # noqa: F811
    """The first time, and again when the filter's entry is another one."""
    made = started(world, browser="chrome")
    capsys.readouterr()
    world.answers = ["y"]
    ok, said = ask(made, REMOTE)
    assert not ok and "did not say yes" in said and "until the bridge" in said
    assert not (world.folder / "ssh-calls").exists()  # nobody was called
    shown = " ".join(capsys.readouterr().out.split())
    for words in ("NO FILTER is set", "whoever controls the machine can use "
                  "this Chrome fully", "reading files of this Mac that you can "
                  "read, and writing some", "is the job of whoever runs"):
        assert words in shown
    world.answers = ["yes"]  # not asked: a no holds
    assert "said no to the live line" in ask(made, REMOTE)[1]
    assert world.answers == ["yes"] and ask(made, "done")[0]
    made = world.line()
    world.answers = []
    assert ask(made, "test", branch="main", browser="chrome")[0]
    opened(world, "yes", test=False)
    assert ask(made, "done")[0]
    # Another program, the next day: no question.
    made = world.line()
    assert ask(made, "test", branch="main", browser="chrome")[0]
    world.answers = []
    assert ask(made, REMOTE)[0] and ask(made, "done")[0]
    # Now there is a filter.
    filtered(world, "")
    capsys.readouterr()
    assert ask(made, "test", branch="main", browser="chrome")[0]
    world.answers = ["yes"]
    ask(made, REMOTE)
    shown = " ".join(capsys.readouterr().out.split())
    assert "Your filter sees each message first" in shown
    assert "./filter Holds back." in shown and "NO FILTER" not in shown
    assert world.answers == []
    # Its program changes: that is the question about the connectors. Its
    # entry: that is this one.
    for change, asked in (("time.sleep(0)", 0), ("", 1)):
        ask(made, "done")
        if asked:
            path = world.connectors / "connectors.toml"
            path.write_text(path.read_text().replace("Holds back", "Says no"))
        filtered(world, change)
        assert ask(made, "test", branch="main", browser="chrome")[0]
        world.answers = ["yes"]
        ask(made, REMOTE)
        assert len(world.answers) == 1 - asked


@pytest.mark.parametrize("how, why", [
    ("time", "30 minutes are up"),
    ("site", "start ended, and the site with it")])
def test_a_yes_after_the_test_is_over(world, monkeypatch,  # noqa: F811
                                      how, why):
    """The person reads for a while, and the test ends meanwhile: there is no
    line then, and the yes holds for the next test."""
    made = started(world, browser="chrome")

    def late(*_: object) -> str:
        if how == "time":
            made.over = time.monotonic()
        else:
            os.kill(made.site.pid, signal.SIGKILL)
            made.site.wait()
        return "yes"
    with monkeypatch.context() as patch:
        patch.setattr(bridge, "typed", late)
        ok, said = ask(made, REMOTE)
    assert not ok and "the test is over by now" in said
    assert "test BRANCH" in said and why in world.log()
    assert made.browser is None and made.live is None
    assert not (world.folder / "ssh-calls").exists()  # nothing was opened
    assert ask(made, "test", branch="main", browser="chrome")[0]
    world.answers = []
    assert ask(made, REMOTE)[0], "it asked again"


def test_the_question_fits_in_a_row(world, capsys):  # noqa: F811
    for text in (None, ""):
        if text is not None:
            filtered(world, text)
        made = started(world, browser="chrome")
        capsys.readouterr()
        ask(made, REMOTE)
        shown = capsys.readouterr().out.partition("NEW:")[2].splitlines()
        assert max(map(len, shown[1:7])) <= 80 and len(shown) < 12
        assert ask(made, "done")[0]


def test_the_live_line_is_for_chrome(world):  # noqa: F811
    made = started(world, browser="safari")
    world.answers = ["yes"]
    ok, said = ask(made, REMOTE)
    assert not ok and "for a test in Chrome alone" in said
    assert world.answers == ["yes"]


# The filter.


SEES = """
for line in sys.stdin:
    asked = json.loads(line)
    print(line, end="", file=sys.stderr, flush=True)
    message, why = asked["message"], ""
    if message.get("method") == "Play.refused":
        why = "not this one"
    if asked["to"] == "client" and "secret" in json.dumps(message):
        why = "a secret"
    print(json.dumps({"number": asked["number"], "pass": not why,
                      **({"reason": why} if why else {})}), flush=True)
"""


def test_the_filter_sees_each_message(world):  # noqa: F811
    """Both ways, in the shape that the README says, and what it holds back
    goes no further."""
    filtered(world, SEES)
    made, address = opened(world)
    client = Client(address)
    assert client.does("Play.echo", a=1) == {"a": 1, "session": "browser1"}
    assert client.does("Play.refused") == {
        "code": -32000,
        "message": "refused by the filter on the Mac: not this one"}
    assert not world.calls("Play.refused")
    client.does("Play.child")
    child = client.events.pop()["params"]["sessionId"]
    number = client.say("Play.echo", child, a="secret")
    assert client.answer(number) == {
        "id": number, "sessionId": child, "error": {
            "code": -32000,
            "message": "refused by the filter on the Mac: a secret"}}
    # An event that is refused does not come, and nobody is told.
    client.does("Play.gone", on="browser1", gone="secret")
    client.does("Play.events", count=1, size=1)
    assert [x["method"] for x in client.events] == ["Play.event"]
    client.close()
    over(made, "went away")
    assert "The filter refused 3 messages" in world.log()
    seen = [json.loads(x) for x in (world.home / "filter.log").read_text()
            .splitlines()]
    assert all(x.keys() == {"version", "number", "to", "message"}
               and x["version"] == 1 for x in seen)
    assert [x["number"] for x in seen] == list(range(1, len(seen) + 1))
    ours = [(x["to"], x["message"]) for x in seen]
    # The port's own questions pass it too, with a number below 0.
    assert ours[0] == ("browser", {
        "id": -1, "method": "Browser.getVersion", "params": {}})
    assert ours[1][0] == "client" and ours[1][1]["id"] == -1
    assert ours[2:4] == [
        ("browser", {"id": 1, "method": "Play.echo", "params": {"a": 1}}),
        ("client", {"id": 1, "result": {"a": 1, "session": "browser1"}})]
    assert ("browser", {"id": number, "method": "Play.echo", "sessionId": child,
                        "params": {"a": "secret"}}) in ours


@pytest.mark.parametrize("to", ["browser", "client"])
def test_the_filter_may_refuse_the_ports_own_questions(
        world, to):  # noqa: F811
    filtered(world, f"""
for line in sys.stdin:
    asked = json.loads(line)
    fine = asked["to"] != {to!r}
    print(json.dumps({{"number": asked["number"], "pass": fine,
        **({{}} if fine else {{"reason": "no"}})}}), flush=True)
""")
    _, address = opened(world)
    for path in ("/json/version", "/json/list"):
        assert asks(address, path) == (
            502, "refused by the filter on the Mac: no")
    there = Client(address, "/devtools/page/page")
    assert (there.code, there.said) == (404, "refused by the filter on the "
                                             "Mac: no")


def test_the_filter_hears_which_page_a_client_is_for(world):  # noqa: F811
    """The client of one page does not say so in its messages."""
    filtered(world, SEES)
    _, address = opened(world)
    client = Client(address, "/devtools/page/page")
    client.does("Play.child")
    child = client.events.pop()["params"]["sessionId"]
    client.does("Play.echo", child)
    ours = [json.loads(x)["message"] for x in (
        world.home / "filter.log").read_text().splitlines()]
    page = child.rpartition(".")[0]
    assert [x.get("sessionId") for x in ours] == [
        None, None,  # the bridge's own question for it, and the answer
        page, page, page, child, child]


def test_two_at_once_ask_the_filter(tmp_path):
    """Each gets the answer to its own."""
    program = tmp_path / "filter"
    program.write_text(f"#!{sys.executable}\nimport json, sys, time\n" + """
for line in sys.stdin:
    x = json.loads(line)
    print(json.dumps({"number": x["number"], "pass": False,
                      "reason": x["message"]["a"] + x["to"]}), flush=True)
""")
    program.chmod(0o755)
    one = live.Filter(connectors.Connector(
        "filter", "x", [str(program)], 5, False, []), tmp_path,
        dict(os.environ), tmp_path / "log")
    wrong: list[object] = []

    def asks_it(to: str) -> None:
        for n in range(500):
            try:
                said = one.ask(to, json.dumps({"a": f"{n}"}))
            except Failed as failed:
                said = failed
            if said != f"{n}{to}":
                wrong.append(said)
                return
    two = [threading.Thread(target=asks_it, args=(x,))
           for x in ("browser", "client")]
    for thread in two:
        thread.start()
    for thread in two:
        thread.join()
    one.stop()
    assert not wrong


@pytest.mark.parametrize("method", ["Target.sendMessageToTarget",
                                    "Target.exposeDevToolsProtocol",
                                    "Target.openDevTools"])
def test_nothing_goes_round_the_filter(world, method):  # noqa: F811
    """A message inside another, and a page that gets the protocol itself."""
    _, address = opened(world)
    client = Client(address)
    assert client.does(method, message="{}") == {}, "without one, all passes"
    client.close()
    over(world.bridges[-1], "")
    assert ask(world.bridges[-1], "done")[0]
    before = len(world.calls(method))
    filtered(world, SEES)
    assert ask(world.bridges[-1], "test", branch="main", browser="chrome")[0]
    _, address = opened(world, test=False)
    client = Client(address)
    assert "past the filter" in client.does(method, message="{}")["message"]
    assert len(world.calls(method)) == before


@pytest.mark.parametrize(("does", "why"), [
    ("sys.exit()", "the filter ended"),
    ("time.sleep(60)", "the filter gave no answer in 1 s"),
    ("print('hm', flush=True)", "the filter's answer makes no sense"),
    ("print('{}', flush=True)", "makes no sense"),
    ("print('x' * 20000, flush=True)", "makes no sense"),
    ("print('[' * 9000, flush=True)", "makes no sense"),
    ("say(number=n - 1)", "makes no sense"),
    ("say(number=float(n))", "makes no sense"),
    ("say(**{'pass': 1})", "makes no sense"),
    ("say(**{'pass': 'yes'})", "makes no sense"),
    ("say(more=1)", "makes no sense"),
    ("say(**{'pass': False})", "makes no sense"),
    ("say(**{'pass': False, 'reason': ' '})", "makes no sense"),
    ("say(**{'pass': False, 'reason': 7})", "makes no sense"),
    ("say(); say()", "makes no sense")])
def test_the_line_never_goes_on_without_its_filter(
        world, does, why):  # noqa: F811
    """It ends, hangs or answers nonsense: what it was asked about goes no
    further, and nothing after it does."""
    filtered(world, f"""
def say(**more):
    print(json.dumps({{"number": n, "pass": True, **more}}), flush=True)
for line in sys.stdin:
    asked = json.loads(line)
    n = asked["number"]
    if asked["message"].get("method") == "Play.bad":
        {does}
    else:
        say()
""", seconds=1)
    made, address = opened(world)
    client = Client(address)
    assert client.does("Play.echo", a=1)["a"] == 1
    client.say("Play.bad")
    with contextlib.suppress(OSError):
        client.say("Play.later")
    assert why in client.closed()[1]
    over(made, why)
    assert not world.calls("Play.bad") or "say(); say()" in does
    assert not world.calls("Play.later")
    starts_clean(world, made)


def test_a_filter_is_not_asked_again_once_it_failed(tmp_path):
    """Whatever it would say then, and whoever asks."""
    program = script(tmp_path / "filter", "read x; echo hm; read x; "
                     """echo '{"number": 2, "pass": true}'""")
    one = live.Filter(connectors.Connector(
        "filter", "x", [str(program)], 5, False, []), tmp_path, {},
        tmp_path / "log")
    try:
        for why in ("makes no sense", "the filter is over"):
            with pytest.raises(Failed, match=why):
                one.ask("browser", "{}")
    finally:
        one.stop()
    with pytest.raises(Failed, match="the filter is over"):
        one.ask("browser", "{}")


def test_a_filter_that_ends_between_messages(world):  # noqa: F811
    filtered(world, "time.sleep(2)")
    made, address = opened(world)
    over(made, "the filter ended")


def test_a_filter_that_does_not_start(world):  # noqa: F811
    filtered(world, "")
    (world.connectors / "filter").chmod(0o644)
    world.yes()
    made = started(world, browser="chrome")
    world.answers = ["yes"]
    ok, said = ask(made, REMOTE)
    assert not ok and "its command does not start" in said
    assert made.live is None and "chmod +x ./filter" in world.log()


def test_a_filter_that_started_something_leaves_nothing(world):  # noqa: F811
    filtered(world, """
import subprocess
other = subprocess.Popen(["sleep", "300"])
print(other.pid, file=sys.stderr, flush=True)
""" + SEES)
    made, address = opened(world)
    asks(address, "/json/version")
    client = Client(address)
    client.close()
    over(made, "went away")
    assert gone(int((world.home / "filter.log").read_text().splitlines()[0]))


@pytest.mark.parametrize(("entry", "why"), [
    ({"seconds": 21}, "for one answer of it, and has to be 1 to 20"),
    ({"inputs": [{"name": "x", "from": 1, "to": 2}]}, "takes no inputs")])
def test_an_entry_for_a_filter_that_is_refused(entry, why):
    with pytest.raises(ValueError, match=why):
        connectors._connector("filter", {
            "about": "x", "command": ["./filter"], "seconds": 5, **entry})


def test_a_filter_is_not_for_the_machine_to_run(world):  # noqa: F811
    filtered(world, SEES)
    made = started(world, browser="chrome")
    assert "filter" not in ask(made, "actions")[1]
    ok, said = ask(made, "run", name="filter", inputs=[])
    assert not ok and "no connector filter to run" in said


def sample(world: World) -> None:  # noqa: F811
    """Take the # away from the entry that `bridge new` wrote."""
    path = world.connectors / "connectors.toml"
    text = path.read_text()
    assert "filter" not in tomllib.loads(text), "it has to be off"
    start = text.index("#   [filter]")
    path.write_text(text[:start] + re.sub(r"(?m)^#   ", "", text[start:]))
    assert tomllib.loads(path.read_text())["filter"]["command"] == ["./filter"]
    world.yes()


def test_the_sample_of_a_filter(world):  # noqa: F811
    """What `bridge new` brings, once it is switched on."""
    sample(world)
    _, address = opened(world)
    client = Client(address)
    for method, words, why in (
            ("Page.navigate", {"url": "file:///etc/passwd"}, "the disk"),
            ("Page.navigate", {"url": " FI\tLE:/etc/passwd"}, "the disk"),
            ("Target.createTarget", {"url": "view-source:file:///x"},
             "the disk"),
            ("DOM.setFileInputFiles", {"files": ["/etc/passwd"]}, "a form"),
            ("Browser.setDownloadBehavior", {
                "behavior": "allowAndName", "downloadPath": "/tmp"},
             "no downloads"),
            ("Browser.setDownloadBehavior", {"behavior": "default"},
             "no downloads")):
        before = len(world.calls(method))
        assert why in client.does(method, **words)["message"]
        assert len(world.calls(method)) == before
    assert client.does("Play.echo", url="http://localhost/")
    assert client.does("Browser.setDownloadBehavior", behavior="deny") == {}
    client.frame(0x81, b'{"id": 99, "method": "Browser.getVersion"}')
    assert "result" in client.answer(99)
    words = (world.connectors / "filter").read_text()
    assert "A SAMPLE, NOT A COMPLETE WALL" in words
    assert len(words.splitlines()) < 45


def test_the_page_has_the_filters_shape():
    """What the README shows is what the bridge says, and what the sample
    answers to it."""
    page = (PRODUCT / "README.md").read_text(encoding="utf-8")
    shown = [json.loads(x) for block in re.findall(
        r"```json\n(.*?)```", page, re.DOTALL) for x in block.splitlines()]
    asked, fine, refused = shown
    assert asked.keys() == {"version", "number", "to", "message"}
    assert asked["version"] == live.VERSION
    assert f"This is **version {live.VERSION}**" in page
    given = subprocess.run(
        [sys.executable, PRODUCT / "src/test_bridge/new/filter"],
        input="".join(json.dumps(x) + "\n" for x in (
            asked, {**asked, "message": {"id": 4, "method": "Page.enable"}})),
        capture_output=True, text=True, check=True).stdout.splitlines()
    assert [json.loads(x) for x in given] == [refused, fine]
    for method in live._ROUND_IT:
        assert f"`{method}`" in page


def test_a_new_folder_has_the_sample(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_BRIDGE_FOLDER", str(tmp_path / "own"))
    assert mac.new(str(tmp_path / "new")) == 0
    assert os.access(tmp_path / "new" / "filter", os.X_OK)


# The frames.


def test_a_frame_that_nobody_takes(monkeypatch):
    ours, theirs = os.pipe()
    try:
        sender = wire.Sender(theirs, 0.2)
        with pytest.raises(OSError, match="nobody takes"):
            sender.send(wire.LAST, b"x" * 1_000_000)
        sender.beat()  # there is no room, and it does not wait
        sender._lock.acquire()
        sender.beat()
    finally:
        os.close(ours)
        os.close(theirs)


def test_a_frame_that_is_taken_too_slowly():
    """All of it has to go in time, not only a little of it each time."""
    ours, theirs = os.pipe()
    slow = threading.Event()

    def reads() -> None:
        while not slow.wait(0.05):
            os.read(ours, 1000)
    reader = threading.Thread(target=reads)
    reader.start()
    try:
        start = time.monotonic()
        with pytest.raises(OSError, match="nobody takes"):
            wire.Sender(theirs, 0.5).send(wire.LAST, b"x" * 1_000_000)
        assert time.monotonic() - start < 3
    finally:
        slow.set()
        reader.join()
        os.close(ours)
        os.close(theirs)


def test_frames_from_two_sides_at_once():
    """None gets into the middle of another."""
    ours, theirs = os.pipe()
    sender, came = wire.Sender(theirs), []

    def says(kind: bytes) -> None:
        for size in range(200):
            sender.send(kind, kind * 1000 * size)
    two = [threading.Thread(target=says, args=(x,), daemon=True)
           for x in (wire.PART, wire.REPLY)]
    for thread in two:
        thread.start()
    try:
        for _, (kind, data) in zip(range(400), wire.Frames(ours, 5)):
            assert data == kind * len(data)
            came.append((kind, len(data)))
    finally:
        os.close(ours)
        os.close(theirs)
    assert sorted(came) == sorted((kind, 1000 * size) for size in range(200)
                                  for kind in (wire.PART, wire.REPLY))


def test_what_stands_before_the_first_word():
    ours, theirs = os.pipe()
    try:
        os.write(theirs, b"Welcome!\n\ntest-bridge: 7\nb\0\0\0\0m\0\0\0\1x")
        frames = wire.Frames(ours)
        assert frames.first(b"test-bridge: ", 1) == b"7"
        found = iter(frames)
        assert [next(found), next(found)] == [(b"b", b""), (b"m", b"x")]
        with pytest.raises(OSError):
            wire.Frames(ours).first(b"x", 0.1)
    finally:
        os.close(ours)
        os.close(theirs)
