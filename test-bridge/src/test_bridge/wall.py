"""The bridge looks at its own wall: whether the machine reaches what is on
this Mac for this Mac alone, puts something there itself, or sees the bridge's
own files.

It opens a port on localhost, puts a file with a random name next to its own,
and has the machine try both. The machine opens two ports of its own, and this
Mac tries its localhost for them. What counts for a port is what arrives here.
This finds a wrong setting. A machine that means harm can say that it found
nothing.
"""
from __future__ import annotations

import contextlib
import os
import secrets
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

from .requests import Failed, clean
from .vm import Machine

#: So many callers at the port that are not the machine, and the look says
#: that it cannot tell.
_MOST_CALLERS = 32


class Open(Exception):
    """The wall has a hole. The message says which, and how to close it."""


#: What Lima's settings have to say, for each hole.
_LOOPBACK = ".networkOpts.hostLoopback = false"
_FORWARDS = ('.portForwards = [{"guestIP": "0.0.0.0", "guestIPMustBeZero": '
             'false, "proto": "any", "ignore": true}] + .portForwards')
_MOUNTS = ".mounts = []"


def look(machine: Machine, folder: Path) -> None:
    """Raise `Open` when the machine reaches a port of this Mac's localhost,
    opens one there, or sees *folder* (the settings, the yeses) or this
    program."""
    word, program = secrets.token_hex(16), Path(__file__).parent
    with socket.create_server(("127.0.0.1", 0)) as port, \
            _marked(word, folder, program) as paths:
        with _calling(_free(2), word) as (mine, came):
            found = machine.look(port.getsockname()[1], word, paths, mine)
        heard = _heard(port, word)
    holes = []
    if heard:
        holes.append((_LOOPBACK, (
            "The machine reaches what runs on this Mac for this Mac alone: a "
            "word it sent came in at a port on localhost. So it could use the "
            "site, and other programs here, without the bridge.")))
    if came.is_set():
        holes.append((_FORWARDS, (
            "A port that the machine opens is open on this Mac's localhost "
            "too. So it could put a page of its own in the place of the "
            "site, without a yes.")))
    if found is not None:
        holes.append((_MOUNTS, (
            "This Mac shares a folder with the machine that holds the "
            f"bridge's own files. There they are at {clean(found, 1000)}. So it "
            "could read them, or write a yes of its own.")))
    if holes:
        raise Open("\n".join([
            "The wall between this Mac and the machine is open: nothing is "
            "served.", *(f"- {what}" for _, what in holes),
            *([f"To close it, in Lima 2.3 or newer with vmType: vz:\n"
               f"    limactl stop {machine.name}\n"
               f"    limactl edit {machine.name} --set "
               f"'{' | '.join(how for how, _ in holes)}'\n"
               f"    limactl start {machine.name}"]
              if machine.way == "lima" else
              ["Close it where the machine's network and its shared folders "
               "are set."]),
            *([f"To share another folder: one without {folder} and without "
               f"{program}."] if found is not None else []),
            "Then: bridge serve"]))


@contextlib.contextmanager
def _marked(word: str, *folders: Path) -> Iterator[list[str]]:
    """An empty file called after *word* in each of *folders*: the paths."""
    made: list[Path] = []
    try:
        for folder in folders:
            path = folder / f".look-{word}"
            with contextlib.suppress(OSError):  # not ours: nor the machine's
                os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                                 0o600))
                made.append(path)
        yield sorted({str(x) for x in made} | {
            os.path.realpath(x) for x in made})
    finally:
        for path in made:
            path.unlink(missing_ok=True)


def _said(line: socket.socket, word: str) -> bool:
    """Whether *line* says just *word*, within a second."""
    end, given = time.monotonic() + 1, b""
    with contextlib.suppress(OSError):
        while len(given) < len(word) \
                and (left := end - time.monotonic()) > 0:
            line.settimeout(left)
            piece = line.recv(64)
            if not piece:
                break
            given += piece
    return given == word.encode("ascii")


def _heard(port: socket.socket, word: str) -> bool:
    """Whether *word* came in at *port*. The machine is done by now: whoever
    called waits there already, or is on its last few steps."""
    port.settimeout(1)
    for _ in range(_MOST_CALLERS):
        try:
            line = port.accept()[0]
        except TimeoutError:
            return False
        with line:
            if _said(line, word):
                return True
    raise Failed("other programs on this Mac keep calling at each port that "
                 "opens: whether the machine does too is not to be seen")


def _free(number: int) -> list[int]:
    """So many ports that nothing has on this Mac now."""
    with contextlib.ExitStack() as held:
        return [held.enter_context(socket.create_server(
            ("127.0.0.1", 0))).getsockname()[1] for _ in range(number)]


@contextlib.contextmanager
def _calling(ports: list[int], word: str
             ) -> Iterator[tuple[list[int], threading.Event]]:
    """Call at *ports* on this Mac's localhost again and again meanwhile: them,
    and what is set once one of them says *word*."""
    came, over = threading.Event(), threading.Event()

    def call() -> None:
        while not over.wait(0.2):
            for port in ports:
                for host in ("127.0.0.1", "::1"):
                    with contextlib.suppress(OSError), \
                            socket.create_connection((host, port), 1) as line:
                        if _said(line, word):
                            came.set()
                            return
    caller = threading.Thread(target=call, daemon=True)
    caller.start()
    try:
        yield ports, came
    finally:
        over.set()
        caller.join()
