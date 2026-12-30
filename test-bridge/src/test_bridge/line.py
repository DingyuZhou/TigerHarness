"""What goes over the live line, the one connection that stays open: small
frames, the same in both directions.

A frame is a letter, the length of the rest in four bytes, and the rest. A
message of the DevTools protocol goes in pieces, so that no end has to hold
more of it than one, and that a sign of life gets in between.
"""
from __future__ import annotations

import contextlib
import os
import select
import struct
import threading
import time
from collections.abc import Iterator

#: A piece of a message, and its last one.
PART, LAST = b"m", b"M"
#: The machine's port asks the Mac something, and the answer: JSON.
ASK, REPLY = b"q", b"r"
#: "I am still here", from the Mac.
BEAT = b"b"
#: It is over. The rest says why.
OVER = b"x"

_HEAD = struct.Struct(">cI")
#: The length of a piece, a multiple of 4, and the longest frame anybody takes.
PIECE, _MOST = 1 << 18, 1 << 24
#: The longest message, in bytes: Chrome takes no longer one from a pipe.
MOST_MESSAGE = 100_000_000
#: The most that may stand before the machine's first word: a login shell can
#: say something of its own.
_MOST_BEFORE = 65536


class Quiet(OSError):
    """Nothing came for too long."""


class Frames:
    """The frames that come in at the file *fd*. `EOFError` at its end, and
    `Quiet` when nothing comes for *patience* seconds."""

    def __init__(self, fd: int, patience: float | None = None) -> None:
        self._fd, self._patience, self._rest = fd, patience, bytearray()

    def _more(self, patience: float | None) -> None:
        if not select.select([self._fd], [], [], patience)[0]:
            raise Quiet("nothing comes any more")
        piece = os.read(self._fd, 1 << 16)
        if not piece:
            raise EOFError
        self._rest += piece

    def _next(self, size: int) -> bytes:
        while len(self._rest) < size:
            self._more(self._patience)
        given = bytes(self._rest[:size])
        del self._rest[:size]
        return given

    def first(self, mark: bytes, seconds: float) -> bytes:
        """What stands after *mark* on the first line that starts with it."""
        end, before = time.monotonic() + seconds, 0
        while True:
            line, found, _ = self._rest.partition(b"\n")
            if not found:
                if before + len(line) > _MOST_BEFORE:
                    raise ValueError("too much stands before the first word")
                self._more(max(0, end - time.monotonic()))
                continue
            before += len(line) + 1
            del self._rest[:len(line) + 1]
            if line.startswith(mark):
                return bytes(line[len(mark):])

    def __iter__(self) -> Iterator[tuple[bytes, bytes]]:
        while True:
            kind, size = _HEAD.unpack(self._next(_HEAD.size))
            if size > _MOST:
                raise ValueError("a frame is too long")
            yield kind, self._next(size)


class Sender:
    """Puts frames into the file *fd*, each whole, from any thread. `OSError`
    when nobody takes anything for *patience* seconds."""

    def __init__(self, fd: int, patience: float | None = None) -> None:
        self._fd, self._patience = fd, patience
        self._lock = threading.Lock()
        os.set_blocking(fd, False)

    def send(self, kind: bytes, data: bytes = b"") -> None:
        """One frame."""
        self.raw(_HEAD.pack(kind, len(data)) + data)

    def raw(self, data: bytes) -> None:
        """*data* as it is: the first word, before any frame."""
        with self._lock:
            left = memoryview(data)
            while left:
                if not select.select([], [self._fd], [], self._patience)[1]:
                    raise Quiet("nobody takes anything any more")
                left = left[os.write(self._fd, left):]

    def beat(self) -> None:
        """A sign of life, if there is room for it now. It never waits: where
        there is no room, something else is on its way. So few bytes go whole
        or not at all."""
        if self._lock.acquire(blocking=False):
            try:
                if select.select([], [self._fd], [], 0)[1]:
                    with contextlib.suppress(BlockingIOError):
                        os.write(self._fd, _HEAD.pack(BEAT, 0))
            finally:
                self._lock.release()

    def message(self, text: bytes) -> None:
        """A message, in pieces. Only one thread may send these."""
        while len(text) > PIECE:
            self.send(PART, text[:PIECE])
            text = text[PIECE:]
        self.send(LAST, text)
