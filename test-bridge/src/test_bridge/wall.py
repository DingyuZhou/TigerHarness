"""The bridge looks at its own wall: whether the machine reaches what is on
this Mac for this Mac alone.

It opens a port on localhost, puts a file with a random name next to its own,
and has the machine try both. What counts for the port is what arrives here.
This finds a wrong setting. A machine that means harm can say that it found
nothing.
"""
from __future__ import annotations

import contextlib
import os
import secrets
import socket
from collections.abc import Iterator
from pathlib import Path

from .requests import clean
from .vm import Machine


class Open(Exception):
    """The wall has a hole. The message says which, and how to close it."""


_LIMA = """In Lima (2.3 or newer, with vmType: vz):
    limactl stop {0}
    limactl edit {0} --set '{1}'
    limactl start {0}
"""


def look(machine: Machine, folder: Path) -> None:
    """Raise `Open` when the machine reaches a port of this Mac's localhost, or
    sees *folder* (the settings, the yeses) or this program."""
    word = secrets.token_hex(16)
    with socket.create_server(("127.0.0.1", 0)) as port, \
            _marked(word, folder, Path(__file__).parent) as paths:
        found = machine.look(port.getsockname()[1], word, paths)
        heard = _heard(port, word)
    lima = machine.way == "lima"
    if heard:
        raise Open(
            "The machine reaches what runs on this Mac for this Mac alone: a "
            "word it sent came in at a port on localhost that the bridge "
            "opened to try. So it could use the site, and other programs "
            "here, without asking the bridge.\n"
            + (_LIMA.format(machine.name, ".networkOpts.hostLoopback = false")
               if lima else
               "Turn that off where the machine's network is set.\n")
            + "Then: bridge serve")
    if found is not None:
        raise Open(
            "This Mac shares a folder with the machine that holds the "
            f"bridge's own files. There they are at {clean(found)}. So it "
            "could read them, or write a yes of its own.\n"
            + (_LIMA.format(machine.name, ".mounts = []") if lima else "")
            + f"Share another folder, one without {folder} and without "
              f"{Path(__file__).parent}. Then: bridge serve")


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


def _heard(port: socket.socket, word: str) -> bool:
    """Whether *word* came in at *port*. The machine is done by now: whoever
    called waits there already, or is on its last few steps."""
    port.settimeout(1)
    with contextlib.suppress(TimeoutError):
        for _ in range(32):
            line = port.accept()[0]
            line.settimeout(1)
            with line, line.makefile("rb") as said, \
                    contextlib.suppress(OSError):
                if said.read(64) == word.encode("ascii"):
                    return True
    return False
