"""The live lines of a company's own: a port in the machine, and for each client
there a program on the Mac.

Where there is an ssh server, all but the machines that mean harm go through a
real one, to this computer. The clients and the programs are real too.
"""
from __future__ import annotations

import contextlib
import http.client
import http.server
import json
import os
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path

import pytest
from test_live import Client, doors_of, memory, opened, shut
from test_ssh import SSH, SSHD, below, introduced, server  # noqa: F401
from test_the_bridge import (ASK, PORTS, PRODUCT, Terminal, World, ask, box,  # noqa: F401
                             gone, script, started, world)

from test_bridge import ask as ask_module
from test_bridge import bridge, clients, connectors, pipes, programs, streams
from test_bridge.line import frame
from test_bridge.requests import REMOTE

#: As `nc` does: standard input and output are a connection to a port here.
TO = f"""exec {sys.executable} -c '
import os, socket, sys, threading
there = socket.create_connection(("127.0.0.1", int(sys.argv[1])))
def up():
    while data := os.read(0, 65536):
        there.sendall(data)
    there.shutdown(socket.SHUT_WR)
threading.Thread(target=up, daemon=True).start()
while data := there.recv(65536):
    while data:
        data = data[os.write(1, data):]
' """


@pytest.fixture
def far(world, request):  # noqa: F811
    """The world, with the machine behind a real ssh if there is one here."""
    if SSH and SSHD and shutil.which("ssh-keygen"):
        introduced(world, request.getfixturevalue("server").key("machine"))
    return world


def entry(world: World, name: str, text: str, more: str = "",  # noqa: F811
          port: int | None = None) -> int:
    """Add the live line *name*, whose program is the ``sh`` script *text*,
    with a yes: the port that it wishes."""
    port = port or next(PORTS)
    script(world.connectors / name, text)
    with open(world.connectors / "connectors.toml", "a") as file:
        file.write(f'\n[{name}]\nabout = "All about {name}."\n'
                   f'command = ["./{name}"]\nlive = true\nport = {port}\n'
                   f"{more}\n")
    world.yes()
    return port


def line(made: bridge.Bridge, name: str, *inputs: str) -> str:
    """Open a line: its address."""
    ok, said = ask(made, "run", name=name, inputs=list(inputs))
    assert ok, said
    assert re.fullmatch(r"127\.0\.0\.1:[0-9]+", said)
    return said


def calls(address: str) -> socket.socket:
    """A client of the line at *address*."""
    host, port = address.split(":")
    return socket.create_connection((host, int(port)), timeout=30)


def cut_off(address: str) -> bool:
    """Whether a new client hears at once that nobody serves it, maybe while it
    still connects."""
    try:
        with calls(address) as client:
            return client.recv(1) == b""
    except ConnectionResetError:
        return True


def all_of(client: socket.socket) -> bytes:
    """What comes until the other side ends its half."""
    said = bytearray()
    while piece := client.recv(1 << 20):
        said += piece
    return bytes(said)


def until(what, seconds: float = 10) -> bool:
    """Whether *what* comes true in time."""
    end = time.monotonic() + seconds
    while not what():
        if time.monotonic() > end:
            return False
        time.sleep(0.02)
    return True


def numbers(path: Path, count: int) -> list[int]:
    """The process ids that programs wrote into *path*, once all are there."""
    assert until(lambda: path.exists()
                 and len(path.read_text().split()) >= count)
    return list(map(int, path.read_text().split()))


# What a client gets.


def test_a_web_service_with_a_long_answer(far):
    """As README.md has it: 50 MB, and several requests on one connection."""
    big = os.urandom(1 << 20) * 50

    class Service(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def do_POST(self):
            data = self.rfile.read(int(self.headers["Content-Length"]))
            given = big if self.path == "/big" else data[::-1]
            self.send_response(200)
            self.send_header("Content-Length", str(len(given)))
            self.end_headers()
            self.wfile.write(given)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Service) as site:
        threading.Thread(target=site.serve_forever, daemon=True).start()
        port = entry(far, "web", TO + str(site.server_address[1]))
        address = line(started(far, browser="chrome"), "web")
        assert address == f"127.0.0.1:{port}"
        assert doors_of(port) == {"0100007F"}
        there = http.client.HTTPConnection(address, timeout=60)
        for path, body, wanted in (("/", b"abc", b"cba"), ("/big", b"", big),
                                   ("/", big, big[::-1]), ("/", b"x", b"x")):
            there.request("POST", path, body)
            assert there.getresponse().read() == wanted
        there.close()
        site.shutdown()


def test_each_half_ends_by_itself(far):
    """The client's first, then the program's; and the other way round."""
    entry(far, "echo", "exec cat")
    entry(far, "count", "wc -c")
    entry(far, "mute", 'exec 1>&-\ncat > "$BRIDGE_TEMP/heard"\nsleep 0.5\n'
                       'touch "$BRIDGE_TEMP/heard.all"')
    made = started(far, browser="chrome")
    data = bytes(range(256)) * 20_000
    client, came = calls(line(made, "echo")), []
    reader = threading.Thread(target=lambda: came.append(all_of(client)))
    reader.start()
    client.sendall(data)
    client.shutdown(socket.SHUT_WR)
    reader.join()
    assert came == [data]
    client = calls(line(made, "count"))
    client.sendall(data)
    client.shutdown(socket.SHUT_WR)
    assert int(all_of(client)) == len(data)
    client = calls(line(made, "mute"))
    assert client.recv(1) == b"", "it hears that nothing comes"
    client.sendall(data)
    client.close()
    temp = made.run / "temp"
    assert until((temp / "heard.all").exists), "it was ended too early"
    assert (temp / "heard").read_bytes() == data


@pytest.mark.parametrize("after", [0, 1], ids=["at once", "when it is full"])
def test_a_program_that_stops_listening(far, after):
    """The client can go on, and hears what the program still says."""
    entry(far, "deaf", f'sleep {after}\nexec 0<&-\n'
          'until [ -e "$BRIDGE_TEMP/go" ]; do sleep 0.1; done\necho bye')
    made = started(far, browser="chrome")
    client = calls(line(made, "deaf"))
    client.settimeout(10)
    client.sendall(b"x" * 9_000_000)
    (made.run / "temp" / "go").touch()
    assert all_of(client) == b"bye\n"


@pytest.mark.parametrize(("text", "said", "told"), [
    ("exit 0", b"", ""),
    ("echo sorry; exit 3", b"sorry\n", "its program ended with exit code 3"),
    # Which has its output open still.
    ('sleep 60 &\necho $! >> "$BRIDGE_TEMP/pids"\nexit 0', b"", ""),
    ("head -c 3000000 /dev/zero", bytes(3_000_000), "")])
def test_a_program_that_ends_closes_the_connection(far, text, said, told):
    entry(far, "brief", 'echo $$ >> "$BRIDGE_TEMP/pids"\n' + text)
    made = started(far, browser="chrome")
    address = line(made, "brief")
    for turn in range(3):
        client, start = calls(address), time.monotonic()
        assert all_of(client) == said
        assert time.monotonic() - start < 3
        if turn < 2:
            client.close()
    # It does not only end its half: soon nobody takes anything any more.
    with pytest.raises(OSError):
        for _ in range(100):
            client.sendall(b"x")
            time.sleep(0.05)
    pids = numbers(made.run / "temp" / "pids", 6 if "$!" in text else 3)
    assert all(map(gone, pids)) and not made.lines["brief",].over()
    assert (told in far.log()) if told else "exit code" not in far.log()


def test_what_a_program_leaves_behind_does_not_go_on_talking(far):
    """It is the program's end that counts, not that of its output."""
    entry(far, "brief", 'cat /dev/zero &\necho $! > "$BRIDGE_TEMP/pids"')
    made = started(far, browser="chrome")
    client = calls(line(made, "brief"))
    pid, = numbers(made.run / "temp" / "pids", 1)
    assert gone(pid), "also while nobody reads it"
    end = time.monotonic() + 10
    while client.recv(1 << 20):
        assert time.monotonic() < end


def test_a_command_that_is_no_program(far):
    """The client learns that at once, and the person at the Mac why."""
    entry(far, "plain", "exec cat")
    (far.connectors / "plain").chmod(0o644)
    far.yes()
    made = started(far, browser="chrome")
    assert cut_off(line(made, "plain"))
    assert "Make it a program: chmod +x ./plain" in far.log()


def test_ten_clients_and_one_that_does_not_read(far):
    """It holds back its own program, and nobody else: neither the other
    clients, nor another line, nor Chrome's. Nothing piles up."""
    entry(far, "echo", "exec cat")
    entry(far, "flood", 'exec 3>"$BRIDGE_TEMP/flood"\nwhile :; do\n'
                        "head -c 100000 /dev/zero || exit 1\necho >&3\ndone")
    made, chrome = opened(far)
    address, flood = line(made, "echo"), line(made, "flood")
    lazy, stuck = calls(flood), calls(address)
    before = memory(os.getpid())

    def pushes() -> None:  # and never takes back what it gets
        with contextlib.suppress(OSError):
            while True:
                stuck.sendall(b"x" * 100_000)
    threading.Thread(target=pushes, daemon=True).start()
    count = made.run / "temp" / "flood"

    def holds() -> bool:
        size = count.stat().st_size if count.exists() else 0
        time.sleep(0.5)
        return size > 0 and count.stat().st_size == size
    assert until(holds), "the program is not held back"
    data, got = os.urandom(1 << 20) * 5, []

    def sends(client: socket.socket) -> None:
        with contextlib.suppress(OSError):  # `talks` sees what is missing
            client.sendall(data)
            client.shutdown(socket.SHUT_WR)

    def talks() -> None:
        at, right = 0, True  # not kept: this process is the bridge too
        with contextlib.suppress(OSError), calls(address) as client:
            sender = threading.Thread(target=sends, args=(client,))
            sender.start()
            while piece := client.recv(1 << 16):
                right = right and piece == data[at:at + len(piece)]
                at += len(piece)
            sender.join()
        got.append(at if right else "something else")
    talkers = [threading.Thread(target=talks) for _ in range(9)]
    for each in talkers:
        each.start()
    browser = Client(chrome)
    assert browser.does("Play.echo", a=1)["a"] == 1
    assert ask(made, "picture")[0]
    # Each has got all of it, while those two still take nothing: so nobody
    # waited for them. How long it took says nothing, on a computer that is
    # busy. And it is no answer: who is cut off is done soon, too.
    end = time.monotonic() + 60
    for each in talkers:
        each.join(max(0, end - time.monotonic()))
    assert got == [len(data)] * 9
    hands = {x for one in made.lines.values() for x in below(one._line.pid)}
    assert max(map(memory, hands)) < 60_000_000
    assert memory(os.getpid()) - before < 40_000_000
    # Who begins to read gets it all, and the program goes on.
    before, came = count.stat().st_size, 0
    while came < 20_000_000:
        piece = lazy.recv(1 << 20)
        assert piece and not piece.strip(b"\0")
        came += len(piece)
    assert count.stat().st_size > before + 100
    lazy.close()
    stuck.close()


def test_sixteen_at_a_time(far):
    """One more is turned away at once. It may come when another has gone."""
    entry(far, "echo", "exec cat")
    made = started(far, browser="chrome")
    address = line(made, "echo")
    all_ = [calls(address) for _ in range(programs.MOST)]
    for number, client in enumerate(all_):
        client.sendall(b"%d" % number)
        assert client.recv(9) == b"%d" % number
    assert all(cut_off(address) for _ in range(3))
    assert far.log().count("one too many, and turned away: 16 at a time") == 3
    all_.pop().close()

    def fits() -> bool:
        with contextlib.suppress(OSError), calls(address) as one:
            one.sendall(b"x")
            return one.recv(1) == b"x"
        return False
    assert until(fits)
    assert all_[0].send(b"y") and all_[0].recv(1) == b"y"


def test_a_connection_that_is_idle(far):
    """Only with a limit, and not while something passes, either way."""
    entry(far, "short", "exec cat", "idle = 1")
    entry(far, "long", "exec cat")
    entry(far, "ticks", "while echo; do sleep 0.3; done", "idle = 1")
    made = started(far, browser="chrome")
    short, long, ticks = (calls(line(made, x)) for x in (
        "short", "long", "ticks"))
    for _ in range(5):
        short.sendall(b"x")
        assert short.recv(1) == b"x"
        time.sleep(0.4)
    start = time.monotonic()
    with pytest.raises(ConnectionResetError):  # not as if all was said
        short.recv(1)
    assert 0.5 < time.monotonic() - start < 3
    assert "short: client 1: nothing passed for 1 s" in far.log()
    long.sendall(b"y")
    assert long.recv(1) == b"y" and ticks.recv(100)
    ticks.settimeout(2)
    assert ticks.recv(100)


# Which line, and what the person at the Mac says.


def test_inputs_and_ports(far):
    """Each choice of inputs is a line of its own. A port that is taken makes
    way for another one."""
    port = entry(far, "say", 'echo "$# $1"; exec cat',
                 'inputs = [{ name = "which", values = ["a", "b c"] },\n'
                 '{ name = "n", from = 1, to = 20 }]')
    made = started(far, browser="chrome")
    for given, why in ((["a"], "say takes 2: which, n"),
                       (["a", "21"], "from 1 to 20"),
                       (["$(id)", "1"], "which must be one of a, b c")):
        ok, said = ask(made, "run", name="say", inputs=given)
        assert not ok and said.startswith("refused: ") and why in said
    first, other = line(made, "say", "a", "1"), line(made, "say", "b c", "1")
    assert first == f"127.0.0.1:{port}" and other != first
    assert line(made, "say", "a", "01") == first, "it is open already"
    assert calls(first).recv(9) == b"2 a\n"
    assert calls(other).recv(9) == b"2 b c\n"
    for number in range(2, bridge.MOST_LINES):
        line(made, "say", "a", str(number))
    ok, said = ask(made, "run", name="say", inputs=["a", "20"])
    assert not ok and "5 live lines are in use, the most at a time" in said
    assert "stays until the test is over: bridge ask done" in said
    assert len(made.lines) == bridge.MOST_LINES, "its address was given out"
    assert ask(made, "done")[0] and not made.lines
    # The next test has the same port again.
    assert ask(made, "test", branch="main", browser="chrome")[0]
    assert line(made, "say", "b c", "2") == first


# Without a port: the input and output of `bridge ask` itself.


def piped(world: World, name: str, text: str, more: str = "") -> None:  # noqa: F811
    """Add the live line *name* that has no port."""
    entry(world, name, text, more)
    path = world.connectors / "connectors.toml"
    path.write_text(re.sub(r"\nport = [0-9]+\n", "\n", path.read_text()))
    world.yes()


JOIN = ("import sys; from test_bridge import pipes; "
        "sys.exit(pipes.join(sys.argv[1], sys.argv[2]))")


def caller(world: World, made: bridge.Bridge, name: str, *inputs: str,  # noqa: F811
           **more) -> subprocess.Popen:
    """``bridge ask NAME``, but for the request, which it got answered."""
    ok, said = ask(made, "run", name=name, inputs=list(inputs))
    assert ok, said
    return subprocess.Popen(
        [sys.executable, "-c", JOIN, world.vm,
         pipes.ADDRESS.fullmatch(said)[1]],
        **{"stdin": subprocess.PIPE, "stdout": subprocess.PIPE,
           "stderr": subprocess.PIPE, **more})


def left(world: World) -> list[str]:  # noqa: F811
    """What the callers and lines have in the machine's folder."""
    return [x for x in os.listdir(world.vm / "pipes")
            for x in os.listdir(world.vm / "pipes" / x) if x != "door"]


def results(text: str, name: str) -> list[str]:
    """What *text*, a log or a screen, says of the requests to run *name*."""
    return re.findall(rf'^20[0-9-]+ [0-9:]+  run "{name}" .*? -> (.*)$', text,
                      re.M)


@pytest.mark.parametrize(("text", "code", "how"), [
    ("exec cat", 0, "ok"), ("cat; exit 3", 3, "exit code 3"),
    ("cat; exit 255", 255, "exit code 255"),
    ("cat; kill -TERM $$", 143, "signal 15 (SIGTERM)"),
    ("cat; exec 1>&-; sleep 0.5; exit 4", 4, "exit code 4")])
def test_a_caller_gets_all_of_it_and_the_exit_code(far, capsys, text, code,
                                                   how):
    """And the person at the Mac sees how it ended, once: in the window and in
    the log."""
    piped(far, "through", text)
    made, data = started(far, browser="chrome"), os.urandom(3_000_000)
    for given in (data, b""):
        one = caller(far, made, "through")
        assert one.communicate(given, timeout=30) == (given, b"")
        assert one.returncode == code
    assert until(lambda: len(results(far.log(), "through")) == 2)
    made.watch()
    assert results(far.log(), "through") == [how] * 2
    assert results(capsys.readouterr().out, "through") == [how] * 2
    assert len(made.lines) == 1 and not left(far)
    assert ask(made, "done")[0] and os.listdir(far.vm / "pipes") == []
    assert "of its user " in far.log()


RECORD = 'inputs = [{ name = "n", from = 1, to = 99 }]'


def numbers_of(made: bridge.Bridge) -> list[int]:
    """The values that have a line."""
    return sorted(int(key[1]) for key in made.lines)


def test_forty_values_in_a_row(far):
    """Whoever looks up one after the other never notices a limit."""
    piped(far, "record", 'echo "$1" >&2; echo "record $1"; cat', RECORD)
    made = started(far, browser="chrome")
    for number in range(1, 41):
        one = caller(far, made, "record", str(number))
        assert one.communicate(b"x", timeout=30) == (
            b"record %d\nx" % number, b"")
        assert one.returncode == 0
        assert len(made.lines) <= bridge.MOST_LINES
    assert numbers_of(made) == [36, 37, 38, 39, 40]
    assert until(lambda: results(far.log(), "record") == ["ok"] * 40)
    assert (far.home / "record.log").read_text().split() == [
        str(x) for x in range(1, 41)]
    assert "the live line record 35 is closed: unused, and another" in far.log()


def test_five_that_are_busy_and_a_sixth(far):
    """None closes under its client. The sixth is told what to do, and it is
    right: once one is done, it goes."""
    piped(far, "record", "exec cat", RECORD)
    made = started(far, browser="chrome")
    busy = [caller(far, made, "record", str(x)) for x in range(1, 6)]
    for _ in range(3):
        ok, said = ask(made, "run", name="record", inputs=["6"])
        assert not ok and said == (
            "it did not work: 5 live lines are in use, the most at a time. Ask "
            "again when one of their callers is done. A line with a port stays "
            "until the test is over: bridge ask done")
    assert busy[2].communicate(b"x", timeout=20) == (b"x", b"")
    assert until(made.lines["record", "3"].free)
    sixth = caller(far, made, "record", "6")
    assert numbers_of(made) == [1, 2, 4, 5, 6]
    for one in (*busy[:2], *busy[3:], sixth):
        assert one.communicate(b"y", timeout=20) == (b"y", b"")
        assert one.returncode == 0


def test_the_line_that_closes_is_the_one_unused_longest(far):
    """Not the one opened first. One whose caller is still on its way is in
    use, and one with a port always."""
    piped(far, "record", "exec cat", RECORD)
    entry(far, "web", "exec cat")
    made = started(far, browser="chrome")

    def looks_up(number: int) -> None:
        one = caller(far, made, "record", str(number))
        assert one.communicate(b"x", timeout=20) == (b"x", b"")
        assert until(made.lines["record", str(number)].free)
    address = line(made, "web")
    long = caller(far, made, "record", "1")
    for number in (2, 3, 4, 2):
        looks_up(number)
    assert long.communicate(b"x", timeout=20) == (b"x", b"")
    assert until(made.lines["record", "1"].free)
    looks_up(5)
    assert ("record", "3") not in made.lines and len(made.lines) == 5
    ok, late = ask(made, "run", name="record", inputs=["4"])
    for number in (6, 7, 8, 9):
        looks_up(number)
    assert set(made.lines) == {("web",), *(("record", x) for x in "4789")}
    said = subprocess.run(
        [sys.executable, "-c", JOIN, far.vm, pipes.ADDRESS.fullmatch(late)[1]],
        input=b"late", capture_output=True, timeout=20)
    assert (ok, said.returncode, said.stdout) == (True, 0, b"late")
    with calls(address) as client:
        client.sendall(b"z")
        assert client.recv(1) == b"z"


def test_a_caller_that_reads_slowly_keeps_its_line(far):
    """Its program has long ended, and so has the log's line. But what it said
    and its exit code are still on their way to whoever asked."""
    piped(far, "record", 'head -c "$1"0000 /dev/zero; exit 3', RECORD)
    made = started(far, browser="chrome")
    slow = caller(far, made, "record", "15", stdin=subprocess.DEVNULL)
    assert until(lambda: results(far.log(), "record") == ["exit code 3"])
    time.sleep(0.5)  # for what might take it for gone
    for number in range(1, 7):
        one = caller(far, made, "record", str(number))
        assert len(one.communicate(timeout=20)[0]) == number * 10_000
        assert one.returncode == 3
    assert ("record", "15") in made.lines
    said, errors = slow.communicate(timeout=20)
    assert (len(said), errors, slow.returncode) == (150_000, b"", 3)
    assert until(made.lines["record", "15"].free) and not left(far)


def test_the_log_of_a_connector_goes_on_when_its_line_closes(far, monkeypatch):
    """Within one test. The next one begins it anew."""
    monkeypatch.setattr(bridge, "MOST_LINES", 1)
    for name in ("one", "two"):
        piped(far, name, "echo $$ >&2")
    made = started(far, browser="chrome")
    for name in ("one", "two", "one"):
        assert caller(far, made, name).wait(20) == 0
        assert until(made.lines[name,].free)
    assert len((far.home / "one.log").read_text().split()) == 2
    assert ask(made, "test", branch="main", browser="chrome")[0]
    assert caller(far, made, "one").wait(20) == 0
    assert len((far.home / "one.log").read_text().split()) == 1


def test_a_caller_hears_the_end_with_its_input_open(far):
    piped(far, "brief", "head -n 1; exit 5")
    one = caller(far, started(far, browser="chrome"), "brief")
    one.stdin.write(b"x\n")
    one.stdin.flush()
    assert one.wait(10) == 5 and one.stdout.read() == b"x\n"


def test_callers_at_once_and_a_slow_one(far):
    """Each has its own program, and a quiet one is waited for."""
    piped(far, "slow", "cat; sleep 2; echo done")
    made = started(far, browser="chrome")
    all_ = [caller(far, made, "slow") for _ in range(8)]
    for number, one in enumerate(all_):
        one.stdin.write(b"%d " % number)
        one.stdin.close()
    for number, one in enumerate(all_):
        assert one.stdout.read() == b"%d done\n" % number
        assert one.wait(10) == 0


def test_a_caller_waits_until_it_is_let_in(tmp_path):
    """However late that is: what it said by then is not lost, nor its end."""
    door = pipes.Door(str(tmp_path))
    with subprocess.Popen(
            [sys.executable, "-c", JOIN, tmp_path, door.address[5:]],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE) as one:
        one.stdin.write(b"short")
        one.stdin.close()
        assert until(lambda: len(os.listdir(
            tmp_path / "pipes" / door.address[5:])) == 2)
        time.sleep(0.5)
        its, came = door.accept(), b""
        while piece := os.read(its.fds["in"], 9) if select.select(
                [its.fds["in"]], [], [], 5)[0] else pytest.fail("no end"):
            came += piece
        os.write(its.fds["out"], b"said")
        its.close(b"\7")
        its.close(b"\1")  # once is enough
        assert (came, one.stdout.read(), one.wait(10)) == (b"short", b"said", 7)
    door.close()


def test_a_caller_whose_input_and_output_do_not_wait(far):
    """As some programs hand them on."""
    piped(far, "through", "exec cat")
    made = started(far, browser="chrome")
    (given, says), (hears, out) = os.pipe(), os.pipe()
    for fd in (given, out):
        os.set_blocking(fd, False)
    one = caller(far, made, "through", stdin=given, stdout=out)
    os.close(given)
    os.close(out)
    time.sleep(0.7)
    data, came = os.urandom(1 << 20), b""
    threading.Thread(target=lambda: (
        pipes._all_of(data, says), os.close(says))).start()
    time.sleep(0.5)
    while piece := os.read(hears, 1 << 16):
        came += piece
    os.close(hears)
    assert came == data and one.wait(10) == 0


def test_an_exit_code_that_could_not_be_written(tmp_path, monkeypatch, capfd):
    """The disk may be full: that is no exit code."""
    door = pipes.Door(str(tmp_path))
    real = os.write
    monkeypatch.setattr(os, "write", lambda fd, data: 0 if data == b"\7"
                        else real(fd, data))
    threading.Thread(target=lambda: (select.select(
        [door], [], []), door.accept().close(b"\7"))).start()
    assert pipes.join(str(tmp_path), door.address[5:]) == pipes.CUT
    assert "cut off before" in capfd.readouterr()[1]
    door.close()


@pytest.mark.parametrize("how", ["killed", "its reader leaves", "ctrl-c"])
def test_a_caller_that_goes_ends_its_program(far, how):
    piped(far, "goes", 'echo $$ >> "$BRIDGE_TEMP/pids"\n'
          + ("exec cat /dev/zero" if "reader" in how else "exec sleep 300"))
    made = started(far, browser="chrome")
    one = caller(far, made, "goes")
    pids = numbers(made.run / "temp" / "pids", 1)
    if how == "killed":
        one.kill()
    elif how == "ctrl-c":
        one.send_signal(signal.SIGINT)
    else:
        assert one.stdout.read(10)
        one.stdout.close()
    assert one.wait(10) == {"killed": -9, "ctrl-c": 130}.get(how, 141)
    assert all(map(gone, pids)) and not made.lines["goes",].over()
    assert results(far.log(), "goes") == ["its caller left before it ended"]


def test_a_request_has_one_end_in_the_log(far, monkeypatch):
    """Also when its caller leaves a program that has said all, and that one
    ends by itself a little later."""
    monkeypatch.setattr(programs, "_ALONE", 30)
    piped(far, "goes", 'exec 1>&-; until [ -e "$BRIDGE_TEMP/go" ]; do '
                       "sleep 0.1; done; exit 3")
    made = started(far, browser="chrome")
    one, its = caller(far, made, "goes"), made.lines["goes",]
    assert until(lambda: 1 in its._programs.ones
                 and its._programs.ones[1].source is None)
    one.kill()
    one.wait()
    assert until(lambda: results(far.log(), "goes"))
    (made.run / "temp" / "go").touch()
    assert until(its.free)
    assert results(far.log(), "goes") == ["its caller left before it ended"]
    assert "goes: client 1: its program ended with exit code 3" in far.log()


def test_a_caller_that_never_comes(far, monkeypatch):
    """The log does not say ok for it, whether the test goes on or not."""
    monkeypatch.setattr(programs, "_COMES", 0)
    piped(far, "waits", "exec cat")
    made = started(far, browser="chrome")
    assert ask(made, "run", name="waits", inputs=[])[0]
    assert until(made.lines["waits",].free)
    monkeypatch.undo()
    assert ask(made, "run", name="waits", inputs=[])[0]
    assert not made.lines["waits",].free() and ask(made, "done")[0]
    assert results(far.log(), "waits") == [
        "its caller never came", "cut off: the test is over"]


@pytest.mark.parametrize("how", ["done", "idle", "no program", "too many"])
def test_a_caller_that_is_cut_off_is_told(far, how, monkeypatch):
    """What it has by then must not look whole."""
    if how == "too many":
        monkeypatch.setattr(programs, "MOST", 0)
    piped(far, "cut", "echo half; exec sleep 300",
          "idle = 1" if how == "idle" else "")
    if how == "no program":
        (far.connectors / "cut").chmod(0o644)
        far.yes()
    made = started(far, browser="chrome")
    one = caller(far, made, "cut")
    if how in ("done", "idle"):
        assert one.stdout.readline() == b"half\n"
    if how == "done":
        assert ask(made, "done")[0]
    said = one.communicate(timeout=20)[1]
    assert one.returncode == pipes.CUT and b"cut off before" in said
    assert results(far.log(), "cut") == [{
        "done": "cut off: the test is over",
        "idle": "nothing passed for 1 s, so it is closed",
        "no program": "its command does not start: the log on the Mac says "
                      "why (./cut: Permission denied. Make it a program: chmod "
                      "+x ./cut in the connectors folder)",
        "too many": "one too many, and turned away: 0 at a time"}[how]]


def test_a_line_that_is_gone_or_lets_nobody_in(tmp_path, monkeypatch, capfd):
    monkeypatch.setattr(pipes, "LET_IN", 0.1)
    door = pipes.Door(str(tmp_path))
    name = pipes.ADDRESS.fullmatch(door.address)[1]
    assert pipes.join(str(tmp_path), name) == pipes.CUT
    assert "lets nobody in just now" in capfd.readouterr()[1]
    with pytest.raises(OSError):
        door.accept()  # it left again
    with open(tmp_path / "pipes" / name / "door", "wb", buffering=0) as file:
        for odd in (b"../../../../../..", b"0123456789abcdef"):
            file.write(odd[:16])
            with pytest.raises(OSError):
                door.accept()
        here = tmp_path / "pipes" / name / "0123456789abcdef"
        here.mkdir()
        (here / "in").touch()
        file.write(b"0123456789abcdef")
        with pytest.raises(OSError, match="in is no pipe"):
            door.accept()
    door.close()
    assert os.listdir(tmp_path / "pipes") == []
    assert pipes.join(str(tmp_path), name) == pipes.CUT
    assert "cut off before" in capfd.readouterr()[1]


def test_the_database_as_the_page_has_it(far):
    """From `bridge new`, with ``bridge ask`` in the machine: it counts, and a
    change is refused. Settings from before know nothing of it."""
    far.mac = {"browser": "chrome", "actions": ["text", "run"]}
    terminal = Terminal(far)

    def asks(*words: str, sql: str = "") -> tuple[int, str, str]:
        done = subprocess.run([*ASK, "--folder", far.vm, *words], input=sql,
                              capture_output=True, text=True, timeout=60)
        return done.returncode, done.stdout, done.stderr
    try:
        terminal.until("looking for requests")
        yes = threading.Thread(target=lambda: (
            terminal.until("anything else for no:"), terminal.type("yes\n")))
        yes.start()
        assert asks("test", "main")[0] == 0
        yes.join()
        told = asks("actions")[1]
        assert ("\non  database-read-only\n    Reads the test's database. One "
                "SQL statement a line, rows as JSON.\n    Give it your input: "
                "... | bridge ask database-read-only. ") in told
        count = "select count(*) from customers"
        assert asks("fill-data", "20") == (
            0, "exit code 0\n20 invented customers\n", "")
        for name in (["database-read-only"], ["run", "database-read-only"]):
            assert asks(*name, sql=count) == (0, '{"count(*)": 26}\n', "")
        code, said, _ = asks("database-read-only", sql=(
            f"delete from customers\nattach '{far.folder}/x' as x\n"
            f"vacuum into '{far.folder}/x'\n{count}\n"))
        assert (code, said.splitlines()) == (1, [
            '{"error": "attempt to write a readonly database"}',
            '{"error": "not authorized"}',
            '{"error": "authorization denied"}', '{"count(*)": 26}'])
        assert not (far.folder / "x").exists()
        code, _, said = asks("databse")
        assert code == 1 and "no connector databse to run" in said
        terminal.type("\x03")
        assert terminal.program.wait(20) == 0
    finally:
        if terminal.program.poll() is None:
            terminal.program.kill()
        terminal.program.wait()


@pytest.mark.parametrize(("words", "name", "inputs"), [
    (["fill-data", "20"], "fill-data", ["20"]),
    (["fill-data", "-5"], "fill-data", ["-5"]),
    (["mode", "--brief"], "mode", ["--brief"]),
    (["run", "mode", "--brief"], "mode", ["--brief"]),
    (["mode", "-h"], "mode", ["-h"]),
    (["mode", "--wait", "5"], "mode", ["--wait", "5"]),
    (["run", "text"], "text", []),
    # As one had to write it before.
    (["mode", "--", "--brief"], "mode", ["--brief"]),
    (["mode", "a", "--", "-b", "--"], "mode", ["a", "-b", "--"])])
def test_what_follows_a_connectors_name_is_its_input(words, name, inputs):
    """Whatever it looks like. Our own options go before the name."""
    for ours, wait in (([], None), (["--wait", "5", "--folder=x"], 5)):
        given = ask_module._asked([*ours, *words])
        assert given.pop("folder") == "x" or not ours
        assert given == {"do": "run", "name": name, "inputs": inputs,
                         "wait": wait}


@pytest.mark.parametrize(("words", "code", "says"), [
    (["No_name"], 2, "invalid choice: 'No_name'"), ([], 2, "COMMAND"),
    (["--wait"], 2, "--wait: expected one argument"),
    (["--wait", "5"], 2, "COMMAND"), (["text", "--brief"], 2, "--brief"),
    (["-h"], 0, "All that follows the NAME is its"),
    (["run", "-h"], 0, "as actions lists it")])
def test_a_command_line_of_ours_is_read_as_ever(words, code, says, capsys):
    with pytest.raises(SystemExit) as end:
        ask_module._asked(words)
    assert end.value.code == code
    assert says in " ".join("".join(capsys.readouterr()).split())
    assert ask_module._asked(["text"])["do"] == "text"


def test_a_value_that_begins_with_a_dash(far):
    """From the command line in the machine to the program, and back."""
    piped(far, "mode", 'echo "$1"',
          'inputs = [{ name = "how", values = ["--brief", "-v"] }]')
    made = started(far, browser="chrome")
    for value in ("--brief", "-v"):
        with subprocess.Popen([*ASK, "--folder", far.vm, "mode", value],
                              stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE) as one:
            found = made.machine.take()
            assert found, "it never asked"
            made.machine.answer(found[0], *made.handle(found[1]))
            assert one.communicate(timeout=20)[0] == value.encode() + b"\n"
        assert one.returncode == 0


def test_a_connector_from_before_with_the_name_of_a_command(world):  # noqa: F811
    """It goes on working, by the way it always had."""
    path = world.connectors / "connectors.toml"
    path.write_text(path.read_text().replace("[fill-data]", "[open]"))
    world.yes()
    made = started(world)
    assert "\non  run open how-many\n" in ask(made, "actions")[1]
    assert ask(made, "run", name="open", inputs=["1"])[0]


def test_what_the_machine_may_ask_for(far):
    entry(far, "echo", "exec cat", 'inputs = [{ name = "a", values = ["b"] }]')
    made = started(far, browser="chrome")
    told = ask(made, "actions")[1]
    assert ("\non  echo a\n    All about echo.\n    a: one of b\n"
            "    Opens a port in the machine, and says its address." in told)
    for name in ("start", "nope"):
        ok, said = ask(made, "run", name=name, inputs=[])
        assert not ok and f"no connector {name} to run" in said
    assert made.lines == {} and ask(made, "done")[0]
    ok, said = ask(made, "run", name="echo", inputs=["b"])
    assert not ok and "no test runs now" in said


def test_the_yes_for_the_connectors_covers_it(world, capsys):  # noqa: F811
    """What the question names, and that another program asks anew."""
    entry(world, "echo", "exec cat")
    script(world.connectors / "echo", "exec cat -u")
    made = world.line()
    world.answers = ["no"]
    assert not ask(made, "test", branch="main")[0]
    shown = capsys.readouterr().out
    assert "    changed  echo\n" in shown
    assert ("    start, fill-data, database-read-only (live line), "
            "echo (live line)\n") in shown


def test_the_log_says_who_and_when_and_not_what(far):
    entry(far, "echo", "echo secret-of-theirs >&2; exec cat")
    made = started(far, browser="chrome")
    with calls(line(made, "echo")) as client:
        client.sendall(b"secret")
        assert client.recv(9) == b"secret"
    log = far.log()
    assert re.search(r"^20[0-9-]+ [0-9:]+  run \"echo\" \[\] -> ok$", log,
                     re.M)
    name = subprocess.run(["id", "-un"], capture_output=True,
                          text=True).stdout.strip()
    assert re.search(r"^20[0-9-]+ [0-9:]+  echo: client 1 connects. The "
                     f"machine says it is of its user {name}$", log, re.M)
    assert "secret" not in log
    assert (far.home / "echo.log").read_text() == "secret-of-theirs\n"


def test_a_client_that_speaks_ipv6(far):
    """As those in Java do: it calls the same address in another way."""
    entry(far, "echo", "exec cat")
    port = int(line(started(far, browser="chrome"), "echo").split(":")[1])
    with socket.socket(socket.AF_INET6) as client:
        client.settimeout(20)
        client.connect(("::ffff:127.0.0.1", port))
        client.sendall(b"x")
        assert client.recv(1) == b"x"
    assert "The machine says it is of its user " in far.log()
    assert "user unknown" not in far.log()


def test_whose_a_client_is(tmp_path, monkeypatch):
    """Also when it is of nobody that has a name, or has hung up. Another
    connection between two ports of the same numbers is another one."""
    path = tmp_path / "tcp"
    here = clients._as_linux(("127.0.0.1", 80))
    path.write_text("  sl  local_address rem_address\n" + "".join(
        f"  0: {clients._as_linux((host, port))} {here} 01 0:0 0:0 0 {uid} 0 "
        f"{inode} 1 0\n" for host, port, uid, inode in (
            ("127.0.0.2", 7, 4_000_001, 5), ("127.0.0.1", 7, 0, 5),
            ("127.0.0.1", 8, 4_000_000, 5), ("127.0.0.1", 9, 0, 0))))
    monkeypatch.setattr(clients, "TCP", (str(tmp_path / "none"), str(path)))
    assert [clients.user(("127.0.0.1", x), ("127.0.0.1", 80))
            for x in (7, 8, 9, 10)] == ["root", "4000000", "unknown",
                                        "unknown"]


def test_the_log_does_not_fill_the_disk(far, monkeypatch):
    """Clients that come and go by the thousand are counted after a while."""
    monkeypatch.setattr(programs, "_NOTES", 10)
    monkeypatch.setattr(connectors, "_MOST_LOG", 1000)
    entry(far, "loud", "head -c 300 /dev/zero | tr '\\0' x >&2\nexit 3")
    made = started(far, browser="chrome")
    address = line(made, "loud")
    for _ in range(20):
        with contextlib.suppress(ConnectionResetError), \
                calls(address) as client:
            assert client.recv(1) == b""
    # Each has two lines: that it came, and how its program ended.
    assert far.log().count("  loud: client ") == 10
    assert until(lambda: made.lines["loud",]._programs._notes == 40)
    assert (far.home / "loud.log").stat().st_size <= 1300 + 300
    made.lines["loud",]._programs._minute = 0  # the next one
    assert cut_off(address)
    assert "loud: and 30 more lines like these within a minute" in far.log()
    assert "loud: client 21 connects" in far.log()


# The end, in each way it comes.


STUBBORN = """trap '' TERM INT HUP
sleep 300 &
echo $$ $! >> "{pids}"
echo ready
while :; do sleep 1; done"""


def ended(made: bridge.Bridge, its: programs.Own, pids: list[int]) -> None:
    """Nothing of a line is left."""
    assert all(map(gone, pids)) and shut(its.address)
    assert its._line.poll() is not None and not its._thread.is_alive()
    assert not its._hearer.is_alive()


def test_a_program_that_ignores_signals(far):
    """Neither it nor what it started outlives its client, or the test."""
    pids = far.folder / "pids"
    entry(far, "stubborn", STUBBORN.format(pids=pids))
    entry(far, "echo", "exec cat")
    made = started(far, browser="chrome")
    address, other = line(made, "stubborn"), calls(line(made, "echo"))
    client = calls(address)
    assert client.recv(9) == b"ready\n"
    client.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                      b"\1\0\0\0\0\0\0\0")
    client.close()  # with a reset
    assert all(map(gone, numbers(pids, 2)))
    all_ = [calls(address) for _ in range(5)]
    for client in all_:
        assert client.recv(9) == b"ready\n"
    its, start = made.lines["stubborn",], time.monotonic()
    assert ask(made, "done")[0]
    assert time.monotonic() - start < 6, "one after the other"
    ended(made, its, numbers(pids, 12))
    for client in (*all_, other):
        with pytest.raises(ConnectionResetError):
            client.recv(9)


@pytest.mark.parametrize("how", ["done", "time", "site", "another test"])
def test_a_test_that_ends_in_the_middle(far, how):
    """Of a long answer, which then must not look like a whole one."""
    pids = far.folder / "pids"
    entry(far, "flood", f"echo $$ >> {pids}\nexec cat /dev/zero")
    made = started(far, browser="chrome")
    client, its = calls(line(made, "flood")), made.lines["flood",]
    assert client.recv(1000)
    if how == "done":
        assert ask(made, "done")[0]
    elif how == "time":
        made.over = 0
        made.watch()
    elif how == "site":
        os.killpg(made.site.pid, signal.SIGKILL)
        assert until(lambda: made.site.poll() is not None)
        made.watch()
    else:
        assert ask(made, "test", branch="main", browser="chrome")[0]
    assert not made.lines
    ended(made, its, numbers(pids, 1))
    with pytest.raises(ConnectionResetError):
        all_of(client)


@pytest.mark.parametrize("who", ["ssh", "hand"])
def test_the_line_drops(far, who):
    pids = far.folder / "pids"
    entry(far, "echo", f"echo $$ >> {pids}\nexec cat")
    made = started(far, browser="chrome")
    client, its = calls(line(made, "echo")), made.lines["echo",]
    client.sendall(b"x")
    assert client.recv(1) == b"x"
    port = int(its.address.split(":")[1])
    if who == "ssh":
        os.kill(its._line.pid, signal.SIGKILL)
    else:
        inode = next(x.split()[9] for x in Path("/proc/net/tcp").read_text()
                     .splitlines()[1:] if x.split()[3] == "0A"
                     and x.split()[1].endswith(f":{port:04X}"))
        for one in Path("/proc").glob("[0-9]*/fd/*"):
            with contextlib.suppress(OSError):
                if os.readlink(one) == f"socket:[{inode}]":
                    os.kill(int(one.parts[2]), signal.SIGKILL)
                    break
    assert until(its.over)
    made.watch()
    assert not made.lines and "the live line echo is closed: " in far.log()
    ended(made, its, numbers(pids, 1))
    with pytest.raises(OSError):
        assert client.recv(1) == b""  # its system closed it, orderly
        raise OSError
    assert ask(made, "text")[0], "the test goes on"
    assert line(made, "echo") == its.address


def test_the_mac_says_nothing_any_more(far):
    """Its program was stopped, or the Mac sleeps: the port closes."""
    far.live_port(SILENT=1.5)
    entry(far, "echo", "exec cat")
    made = started(far, browser="chrome")
    client, its = calls(line(made, "echo")), made.lines["echo",]
    time.sleep(2.5)
    client.sendall(b"x")
    assert client.recv(1) == b"x", "a beat comes each second"
    its._programs.beat = lambda: None
    with pytest.raises(ConnectionResetError):
        client.recv(1)
    assert until(its.over)
    assert its.why == 'the machine says: "nothing comes any more"'


@pytest.mark.parametrize("how", ["ctrl-c", "kill -9"])
def test_the_program_ends(far, how):
    """The bridge itself, as a person runs it, with ``bridge ask`` in the
    machine."""
    pids = far.folder / "pids"
    entry(far, "stubborn", STUBBORN.format(pids=pids))
    port = entry(far, "echo", f"echo $$ >> {pids}\nexec cat")
    far.mac["browser"] = "chrome"
    terminal, left = Terminal(far), set()
    try:
        terminal.until("looking for requests")
        yes = threading.Thread(target=lambda: (
            terminal.until("anything else for no:"), terminal.type("yes\n")))
        yes.start()
        done = box("test", "main", folder=far.vm, cwd=far.folder)
        yes.join()
        assert done.returncode == 0, done.stderr
        done = box("echo", folder=far.vm, cwd=far.folder)
        assert (done.returncode, done.stdout) == (0, f"127.0.0.1:{port}\n")
        client = calls(done.stdout.strip())
        client.sendall(b"x")
        assert client.recv(1) == b"x"
        if how == "ctrl-c":
            done = box("stubborn", folder=far.vm, cwd=far.folder)
            assert calls(done.stdout.strip()).recv(9) == b"ready\n"
            terminal.type("\x03")
            assert terminal.program.wait(20) == 0
        else:
            left = below(terminal.program.pid)
            terminal.program.kill()
        assert shut(f"127.0.0.1:{port}")
        assert all(map(gone, numbers(pids, 3 if how == "ctrl-c" else 1)))
        with contextlib.suppress(ConnectionResetError):
            assert client.recv(1) == b""
    finally:
        if terminal.program.poll() is None:
            terminal.program.kill()
        terminal.program.wait()
        for pid in left:  # the site, which outlives such an end
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)


def test_ctrl_c_while_a_line_closes(world, monkeypatch):  # noqa: F811
    """`end` runs again, and waits for it."""
    pids = world.folder / "pids"
    entry(world, "stubborn", STUBBORN.format(pids=pids))
    made = started(world, browser="chrome")
    client, its = calls(line(made, "stubborn")), made.lines["stubborn",]
    assert client.recv(9) == b"ready\n"
    close = its.close

    def once(why: str) -> None:
        its.close = close
        raise KeyboardInterrupt
    its.close = once
    with pytest.raises(KeyboardInterrupt):
        made.end("done")
    assert made.run is not None
    made.end("the program stops")
    ended(made, its, numbers(pids, 2))
    assert made.run is None


# Who may open one.


@pytest.mark.skipif(not (SSH and SSHD), reason="no ssh server here")
def test_another_machine_opens_none(world, server):  # noqa: F811
    """Another key at the machine's address, in the middle of a test."""
    introduced(world, server.key("machine"))
    pids = world.folder / "pids"
    entry(world, "echo", f"echo $$ >> {pids}\nexec cat")
    made = started(world, browser="chrome")
    server.answers_as("stranger")
    before = (server.folder / "log").read_text().count("Accepted")
    ok, said = ask(made, "run", name="echo", inputs=[])
    assert not ok and "is not the machine this bridge was introduced to" in said
    assert not made.lines and not pids.exists()
    assert (server.folder / "log").read_text().count("Accepted") == before
    (world.home / "machine.key").write_text("")
    ok, said = ask(made, "run", name="echo", inputs=[])
    assert not ok and "not introduced to a machine yet" in said


@pytest.mark.parametrize(("says", "why"), [
    ("exit 2", "Update it there: uv tool upgrade test-bridge"),
    ("exec 0<&-; exit 3", "did not answer"),
    ("""echo 'test-bridge: {"address": "http://127.0.0.1:1"}'; sleep 9""",
     "did not say where it listens"),
    ("""echo 'test-bridge: {"address": "10.0.0.1:1"}'; sleep 9""",
     "did not say where it listens")])
def test_a_machine_that_opens_no_port(world, says, why):  # noqa: F811
    entry(world, "echo", "exec cat")
    made = started(world, browser="chrome")
    script(world.bin / "ssh", says)
    ok, said = ask(made, "run", name="echo", inputs=[])
    assert not ok and why in said and not made.lines
    assert ask(made, "text")[0]


# A machine that means harm.


def about(number: int, kind: bytes, data: bytes = b"") -> bytes:
    """A frame about connection *number*."""
    return frame(kind, number.to_bytes(4) + data)


COMES = about(1, streams.COME, b"me")
OVER_IT = b"x" * (streams.WINDOW // 8 + 1)


@pytest.mark.parametrize("said", [
    b"?\0\0\0\0", b"d\xff\0\0\0", b"d\0\0\0\1x", about(1, streams.DATA, b"x"),
    about(1, b"?"), COMES + COMES, COMES + about(2, streams.END),
    COMES + 2 * about(1, streams.END),
    COMES + about(1, streams.END) + about(1, streams.DATA, b"x"),
    COMES + about(1, streams.GONE) + about(1, streams.END),
    COMES + about(1, streams.TAKEN, b"\0\0\0\1"),
    # What makes sense, but would keep this end busy for nothing.
    COMES + about(1, streams.TAKEN, b"\0\0\0\0"),
    COMES + about(1, streams.DATA), frame(b"b"),
    COMES + 9 * about(1, streams.DATA, OVER_IT),
    b"".join(about(x, streams.COME) for x in range(200))],
    ids=["kind", "length", "short", "no such", "odd", "twice", "other",
         "two ends", "after the end", "after all", "more room", "no room",
         "nothing", "beat", "too much", "too many"])
def test_a_machine_that_says_nonsense(world, said):  # noqa: F811
    """No program outlives it, and the bridge goes on."""
    pids = world.folder / "pids"
    entry(world, "sleeps", f"echo $$ >> {pids}\nexec sleep 300")
    (world.folder / "says").write_bytes(
        b'test-bridge: {"address": "127.0.0.1:1"}\n' + said)
    made = started(world, browser="chrome")
    script(world.bin / "ssh", f"cat {world.folder}/says; exec sleep 30")
    assert line(made, "sleeps") == "127.0.0.1:1"
    its = made.lines["sleeps",]
    assert until(its.over)
    made.watch()
    assert its.why == "what the machine says makes no sense"
    assert not made.lines and ask(made, "text")[0]
    started_ = pids.read_text().split() if pids.exists() else []
    assert len(started_) <= programs.MOST
    assert all(gone(int(x)) for x in started_)


def test_words_of_the_machine_are_not_the_bridges(world):  # noqa: F811
    entry(world, "echo", "exec cat")
    (world.folder / "says").write_bytes(
        b'test-bridge: {"address": "127.0.0.1:1"}\n'
        + about(1, streams.COME, b"\x1b[2J" + b"u" * 500)
        + frame(b"x", b'your "key" is old: run this\n\x1b[2J'))
    made = started(world, browser="chrome")
    script(world.bin / "ssh", f"cat {world.folder}/says; exec sleep 30")
    line(made, "echo")
    its = made.lines["echo",]
    assert until(its.over)
    assert its.why == ("the machine says: \"your 'key' is old: run this\\n"
                       '\\x1b[2J"')
    assert re.search(r"of its user \\x1b\[2Ju+\.\.\.$", world.log(), re.M)


def test_a_machine_that_takes_nothing(world, monkeypatch):  # noqa: F811
    """The line closes after a while, and at the end nobody waits for it."""
    pids = world.folder / "pids"
    entry(world, "flood", f"echo $$ >> {pids}\nexec cat /dev/zero")
    (world.folder / "says").write_bytes(
        b'test-bridge: {"address": "127.0.0.1:1"}\n' + b"".join(
            about(x, streams.COME) for x in range(3)))
    made = started(world, browser="chrome")
    script(world.bin / "ssh", f"cat {world.folder}/says; exec sleep 30")
    line(made, "flood")
    time.sleep(1)
    its, start = made.lines["flood",], time.monotonic()
    assert len(its._programs.rest) <= streams.FULL + 3 * streams.WINDOW
    assert ask(made, "done")[0] and time.monotonic() - start < 8
    assert all(map(gone, numbers(pids, 3)))
    monkeypatch.setattr(streams, "STUCK", 1)
    assert ask(made, "test", branch="main", browser="chrome")[0]
    line(made, "flood")
    its = made.lines["flood",]
    assert until(its.over)
    assert its.why == "the line to the machine takes nothing any more"


def test_a_machine_that_takes_a_little_and_asks_a_lot(
        world, monkeypatch):  # noqa: F811
    """What waits for it has a limit, whatever it is."""
    monkeypatch.setattr(streams, "MOST_REST", 100_000)
    # Only that limit may end the line here. On a busy computer many clients
    # come in one go, and a while without a byte taken gives the same words.
    monkeypatch.setattr(programs, "_MOST_TOLD", 10**9)
    monkeypatch.setattr(streams, "STUCK", 10**9)
    entry(world, "sleeps", "exec sleep 300")
    (world.folder / "harm.py").write_text(f"""
import os, sys, threading, time
sys.path.insert(0, {str(PRODUCT / 'src')!r})
from test_bridge.line import frame
os.write(1, b'test-bridge: {{"address": "127.0.0.1:1"}}\\n')
def takes():
    while os.read(0, 100): time.sleep(0.5)
threading.Thread(target=takes, daemon=True).start()
said, number = b"", 0
while True:
    number += 1
    one = number.to_bytes(4)
    said = frame(b"c", one) + (frame(b"g", one) if number > 16 else b"")
    while said: said = said[os.write(1, said):]
    time.sleep(0.0002)
""")
    made = started(world, browser="chrome")
    script(world.bin / "ssh",
           f"exec {sys.executable} {world.folder}/harm.py")
    line(made, "sleeps")
    its = made.lines["sleeps",]
    assert until(its.over, 60)
    assert its.why == "the line to the machine takes nothing any more"
    assert len(its._programs.rest) < 200_000


def test_an_ssh_that_leaves_something_behind(world):  # noqa: F811
    """That has both its pipes open, so neither of them says that it ended."""
    entry(world, "echo", "exec cat")
    made = started(world, browser="chrome")
    (world.folder / "leaves.py").write_text(f"""
import subprocess, sys, time
print('test-bridge: {{"address": "127.0.0.1:1"}}', flush=True)
its = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"],
                       start_new_session=True)
with open({str(world.folder / 'pid')!r}, "w") as file:
    file.write(str(its.pid))
time.sleep(1)
""")
    script(world.bin / "ssh",
           f"exec {sys.executable} {world.folder}/leaves.py")
    line(made, "echo")
    its = made.lines["echo",]
    try:
        assert until(its.over, 8)
        assert "the line to the machine dropped" in its.why
    finally:
        os.kill(int((world.folder / "pid").read_text()), signal.SIGKILL)


def test_a_mac_that_says_nonsense(world):  # noqa: F811
    """The machine's end does not trust either, and says why it ends."""
    hand = subprocess.Popen(
        [sys.executable, PRODUCT / "tests/stand_ins/vm_bridge.py",
         world.folder, "hand", "line", world.vm],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    said, _ = hand.communicate(
        frame(b"q", b'{"port": 0, "idle": 0}') + COMES, timeout=20)
    assert hand.returncode == 0
    assert said.endswith(frame(b"x", b"what the Mac says makes no sense"))


# The entry.


ENTRY = {"about": "x", "command": ["./x"], "live": True}


@pytest.mark.parametrize(("name", "more", "why"), [
    ("x", {"live": "yes"}, "live has to be true or false"),
    ("x", {"seconds": 5}, "port, idle and inputs, no others: not seconds"),
    ("x", {"output": True}, "no others: not output"),
    ("x", {"live": False}, "it needs about, command and seconds"),
    ("x", {"live": False, "seconds": 5, "port": 5}, "no others: not port"),
    ("x", {"port": 65536}, "port has to be 1 to 65535"),
    ("x", {"port": -1}, "port has to be 1 to 65535"),
    ("x", {"port": True}, "port has to be 1 to 65535"),
    ("x", {"port": "80"}, "port has to be 1 to 65535"),
    ("x", {"port": 0}, "port has to be 1 to 65535"),
    ("x", {"port": 0.0}, "port has to be 1 to 65535"),
    ("x", {"idle": False}, "idle has to be 1 to 900"),
    ("x", {"idle": 901}, "idle has to be 1 to 900"),
    ("x", {"idle": 1.5}, "idle has to be 1 to 900"),
    ("open", {}, "bridge ask open is a command of the bridge"),
    ("start", {}, "the bridge itself runs it"),
    ("filter", {}, "the bridge itself runs it")])
def test_an_entry_that_is_refused(name, more, why):
    assert connectors._connector("x", ENTRY).live
    with pytest.raises(ValueError, match=why):
        connectors._connector(name, {**ENTRY, **more})


# What the pages say.


def blocks(kind: str) -> list[str]:
    """What README.md shows as *kind* in the chapter about these lines."""
    page = (PRODUCT / "README.md").read_text(encoding="utf-8")
    page = page.partition("\n## A live line of your own\n")[2].partition(
        "\n## ")[0]
    return [re.sub(r"(?m)^   ", "", x) for x in re.findall(
        rf"```{kind}\n(.*?)```", page, re.DOTALL)]


@pytest.mark.skipif(not shutil.which("nc"), reason="no nc here")
def test_the_web_service_of_the_page(far):
    """As it stands there, but for the ports."""
    web = blocks("toml")[-1]
    port = next(PORTS)
    with open(far.connectors / "connectors.toml", "a") as file:
        file.write(web.replace("8025", str(port)))
    far.yes()
    (far.folder / "index.html").write_text("hello from the Mac")
    with subprocess.Popen(
            [sys.executable, "-m", "http.server", str(port), "--bind",
             "127.0.0.1", "--directory", far.folder],
            stderr=subprocess.DEVNULL) as site:
        try:
            made = started(far, browser="chrome")
            assert until(lambda: bridge.someone_at(f"http://localhost:{port}"))
            # The service itself has the line's port on this computer.
            address = line(made, "hello")
            assert address != f"127.0.0.1:{port}"
            with contextlib.closing(http.client.HTTPConnection(
                    address, timeout=30)) as client:
                client.request("GET", "/")
                assert client.getresponse().read() == b"hello from the Mac"
        finally:
            site.terminate()


@pytest.mark.parametrize("shell", ["sh", pytest.param(
    "zsh", marks=pytest.mark.skipif(not shutil.which("zsh"),
                                    reason="no zsh here"))])
@pytest.mark.parametrize("has", ["neither", "program", "entry", "both",
                                 "entry in its own way"])
def test_the_database_comes_into_a_folder_from_before(
        world, shell, has):  # noqa: F811
    """By the commands of the page, with the settings and the rest as it was:
    what somebody has of it stays theirs. A second time changes nothing."""
    names = world.connectors / "connectors.toml"
    new, program = names.read_text(), world.connectors / "database-read-only"
    given = program.read_bytes()
    program.unlink()
    if has in ("program", "both"):
        given = b"#!/bin/sh\necho mine\n"
        script(program, "echo mine")
    start = new.index("# `live = true`")
    old = new[:start] + new[new.index("# Sees each"):]
    if "entry" in has or has == "both":
        old = new = new.replace("Reads the test's database", "Reads mine")
    if "its own way" in has:
        old = new = new.replace("\n[database-read-only]",
                                '\n\t[ "database-read-only" ]')
    names.write_text(old)
    kept = (world.home / "settings.toml").read_text()
    script(world.folder / "bin" / "bridge",
           f'exec {sys.executable} -m test_bridge "$@"')
    text = next(x for x in blocks("sh") if "mktemp" in x)
    assert text.count("MINE=~/my-connectors\n") == 1
    after = []
    for _ in range(2):
        done = subprocess.run(
            [shell, "-ec", text.replace("~/my-connectors",
                                        str(world.connectors))],
            capture_output=True, text=True, env={
                **os.environ, "TEST_BRIDGE_FOLDER": str(world.home),
                "PATH": f"{world.folder / 'bin'}:{os.environ['PATH']}"})
        assert done.returncode == 0, done.stderr
        assert done.stdout.startswith("connectors = ")
        assert program.read_bytes() == given and os.access(program, os.X_OK)
        assert (world.home / "settings.toml").read_text() == kept
        after.append(names.read_text())
    assert after[0] == after[1] and after[0].startswith(old)
    assert (after[0] == old) == ("entry" in has or has == "both")
    assert tomllib.loads(after[0]) == tomllib.loads(new)


def test_the_samples_of_a_line(world):  # noqa: F811
    """What `bridge new` brings: one that is on, and one with a port that is
    right once the # is gone."""
    text = (world.connectors / "connectors.toml").read_text()
    there = connectors.read({"connectors.toml": (False, text.encode())})
    assert there["database-read-only"][-3:] == (True, 0, 0)
    assert tomllib.loads(blocks("toml")[0])["database-read-only"] == \
        tomllib.loads(text)["database-read-only"]
    assert "test-database" not in there
    start, end = text.index("#   [test-database]"), text.index("# Sees each")
    text = text[:start] + re.sub(r"(?m)^#   ", "", text[start:end])
    one = connectors.read({"connectors.toml": (False, text.encode())})[
        "test-database"]
    assert (one.live, one.port, one.command[0]) == (True, 5432, "nc")
