"""The machine's end of a live line of the company's own: ``bridge hand line``,
which the Mac's program runs over ssh and keeps running. It opens a port, on
this machine's loopback alone, or a door for callers of ``bridge ask``
(pipes.py). What a client says there goes to a program on the Mac, one for each
client, and what that writes comes back.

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
from .pipes import Caller, Door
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


def _named(number: int) -> str:
    try:
        return pwd.getpwuid(number).pw_name
    except KeyError:
        return str(number)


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
                    return _named(int(words[7]))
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


class _Caller(One):
    """A caller of ``bridge ask``. It hears the end only with the exit code of
    its program, so `out` stays open until that is here."""

    both = True

    def __init__(self, number: int, its: Caller) -> None:
        super().__init__(number, its.fds["in"], its.fds["out"])
        self._its = its

    def there(self) -> bool:
        """Whether it still runs."""
        return self._its.there()

    def end_source(self) -> None:
        self._its.end("in")
        self.source = None

    def end_sink(self) -> None:
        self.sink = None

    def finish(self) -> None:
        """It has all that it gets, and may read it in its own time."""
        self._its.finish(self.code)
        self.source = None

    def close(self, broken: bool) -> None:
        self._its.close(b"" if broken else self.code)


class _Clients(Streams):
    """All clients of the port or the door *server*."""

    def __init__(self, server: socket.socket | Door, frames: Frames, line: int,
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
                    self._let_in(self._server.accept())

    def _let_in(self, found: Caller | tuple[socket.socket, tuple]) -> None:
        self._count += 1
        if isinstance(found, Caller):
            one, whose = _Caller(self._count, found), _named(found.user)
        else:
            one = _Client(self._count, found[0])
            whose = user(found[1], self._server.getsockname())
        self.ones[self._count] = one
        self.say(COME, one, whose.encode("utf-8"))

    def gone(self, one: One) -> None:
        if not one.last:
            self.leave(one)
        # Else it gets the rest first, and `look` closes it.

    def look(self, one: One, now: float) -> None:
        if one.said:
            return
        if isinstance(one, _Caller):
            if over := one.gone and one.sink is None:
                one.finish()
            # Not sooner: the Mac may close a line that has nobody, and the
            # exit code goes with it.
            if not one.there():
                self.leave(one, broken=not over)
            return
        if one.sink is not None:
            return
        if one.gone:
            # While it still speaks, to close it would take away what it has
            # not read yet.
            one.until = min(one.until, now + GOODBYE)
        if one.source is None or now >= one.until:
            self.leave(one, broken=False)


def _opened(port: int | None, folder: str) -> tuple[socket.socket | Door, str]:
    """The *port*, or another one if it is taken, or a door in *folder*, and
    how a client finds it."""
    if port is None:
        door = Door(folder)
        return door, door.address
    try:
        server = socket.create_server(("127.0.0.1", port))
    except OSError:
        server = socket.create_server(("127.0.0.1", 0))
    return server, "127.0.0.1:%d" % server.getsockname()[1]


def main(folder: str) -> int:
    """Open what the Mac wishes, say where, and serve until it is over."""
    # Nothing else that this program may say gets between the frames.
    out = os.dup(1)
    os.dup2(2, 1)
    frames, sender = Frames(0, SILENT), Sender(out, GOODBYE)
    wish, why = json.loads(next(iter(frames))[1]), ""
    server, address = _opened(wish["port"], folder)
    first = json.dumps({"address": address})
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
    for one in clients.ones.values():
        one.close(broken=one.sink is not None)
    server.close()
    if why:
        with contextlib.suppress(OSError):
            sender.raw(clients.rest + frame(OVER, why.encode("utf-8")))
    return 0
