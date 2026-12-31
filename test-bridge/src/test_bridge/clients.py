"""The machine's end of a live line of the company's own: ``bridge hand line``,
which the Mac's program runs over ssh and keeps running. It opens a port, on
this machine's loopback alone. What a client says there goes to a program on
the Mac, one for each client, and what that writes comes back.

When the Mac says that it is over, or nothing comes from there any more, this
program ends, and the port and each connection with it.
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import pwd
import socket
import struct
import sys

from .hand import MARK
from .line import OVER, Frames, Sender, frame
from .streams import COME, One, Over, Streams

#: The Mac says each second that it is there. After so many without a word the
#: line is dead.
SILENT = 20
#: How long a client that was told all still has to hang up, and the Mac to
#: take our last words, in seconds.
GOODBYE = 2
#: So many clients are let in here. The Mac says which of them it serves, and
#: that are fewer: whoever comes too many hears so at once.
MOST = 32
#: Where Linux says whose each connection is. A program that speaks IPv6 can
#: call an address of IPv4 too, as Java does, and is in the second one.
TCP = ("/proc/net/tcp", "/proc/net/tcp6")


def _as_linux(address: tuple[str, int]) -> str:
    """*address* as it stands in `TCP`, there at the end of a longer one."""
    host = int.from_bytes(socket.inet_aton(address[0]), sys.byteorder)
    return f"{host:08X}:{address[1]:04X}"


def user(theirs: tuple[str, int], ours: tuple[str, int]) -> str:
    """Whose program it is that connects from *theirs* to *ours*."""
    there, here = _as_linux(theirs), _as_linux(ours)
    for path in TCP:
        with contextlib.suppress(OSError), open(path, encoding="ascii") as file:
            for line in file.readlines()[1:]:
                words = line.split()
                # One that has hung up belongs to nobody any more: no inode.
                if words[1].endswith(there) and words[2].endswith(here) \
                        and words[9] != "0":
                    try:
                        return pwd.getpwuid(int(words[7])).pw_name
                    except KeyError:
                        return words[7]
    return "unknown"


class _Client(One):
    """A client of the port."""

    both = True

    def __init__(self, number: int, line: socket.socket) -> None:
        line.setblocking(False)
        line.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        super().__init__(number, line.fileno(), line.fileno())
        self._line = line
        #: When it is closed, whether it has hung up or not.
        self.until = math.inf

    def end_source(self) -> None:
        self.source = None

    def end_sink(self) -> None:
        with contextlib.suppress(OSError):  # it may be gone by now
            self._line.shutdown(socket.SHUT_WR)
        self.sink = None

    def close(self, broken: bool) -> None:
        if broken:
            # A reset, not an end: half an answer must not look like a whole.
            with contextlib.suppress(OSError):
                self._line.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                                      struct.pack("ii", 1, 0))
        self._line.close()


class _Clients(Streams):
    """All clients of the port *server*."""

    def __init__(self, server: socket.socket, frames: Frames, line: int,
                 idle: float) -> None:
        # The Mac looks at the same limit, and it has a log.
        super().__init__(frames, line, idle and idle + 2, SILENT)
        self._server, self._count = server, 0

    def serve(self) -> None:
        """Until the line is over: an exception says why."""
        door = self._server.fileno()
        while True:
            if door in self.turn(*([door] if len(self.ones) < MOST else [])):
                with contextlib.suppress(OSError):  # it hung up already
                    self._let_in(*self._server.accept())

    def _let_in(self, line: socket.socket, address: tuple[str, int]) -> None:
        self._count += 1
        one = self.ones[self._count] = _Client(self._count, line)
        self.say(COME, one, user(
            address, self._server.getsockname()).encode("utf-8"))

    def gone(self, one: One) -> None:
        if not one.last:
            self.leave(one)
        # Else it gets the rest first, and `look` closes it.

    def look(self, one: One, now: float) -> None:
        if one.said or one.sink is not None:
            return
        if one.gone:
            # While it still speaks, to close it would take away what it has
            # not read yet.
            one.until = min(one.until, now + GOODBYE)
        if one.source is None or now >= one.until:
            self.leave(one, broken=False)


def main() -> int:
    """Open the port that the Mac wishes or another one, say which, and serve
    until it is over."""
    # Nothing else that this program may say gets between the frames.
    out = os.dup(1)
    os.dup2(2, 1)
    frames, sender = Frames(0, SILENT), Sender(out, GOODBYE)
    wish, why = json.loads(next(iter(frames))[1]), ""
    try:
        server = socket.create_server(("127.0.0.1", wish["port"]))
    except OSError:
        server = socket.create_server(("127.0.0.1", 0))
    first = json.dumps({"address": "127.0.0.1:%d" % server.getsockname()[1]})
    sender.raw(f"\n{MARK}{first}\n".encode("ascii"))
    clients = _Clients(server, frames, out, wish["idle"])
    try:
        clients.serve()
    except (Over, EOFError):
        pass  # the Mac knows
    except OSError as error:
        why = str(error)
    except (ValueError, KeyError):
        why = "what the Mac says makes no sense"
    server.close()
    for one in clients.ones.values():
        one.close(broken=one.sink is not None)
    if why:
        with contextlib.suppress(OSError):
            sender.raw(clients.rest + frame(OVER, why.encode("utf-8")))
    return 0
