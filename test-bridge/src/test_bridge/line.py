"""What goes over a live line, a connection that stays open: small frames, the
same in both directions.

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
PIECE, MOST_FRAME = 1 << 18, 1 << 24
#: The longest message, in bytes: Chrome takes no longer one from a pipe.
MOST_MESSAGE = 100_000_000
#: The most that may stand before the machine's first word: a login shell can
#: say something of its own.
_MOST_BEFORE = 65536


class Quiet(OSError):
    """Nothing came for too long."""


def frame(kind: bytes, data: bytes = b"") -> bytes:
    """One frame, as it goes over the line."""
    return _HEAD.pack(kind, len(data)) + data


class Frames:
    """The frames that come in at the file *fd*. `EOFError` at its end, and
    `Quiet` when nothing comes for *patience* seconds."""

    def __init__(self, fd: int, patience: float | None = None) -> None:
        self.fd, self._patience, self._rest = fd, patience, bytearray()

    def _more(self, patience: float | None) -> None:
        if not select.select([self.fd], [], [], patience)[0]:
            raise Quiet("nothing comes any more")
        piece = os.read(self.fd, 1 << 16)
        if not piece:
            raise EOFError
        self._rest += piece

    def _whole(self) -> tuple[bytes, bytes] | None:
        """The next frame, if all of it is here."""
        if len(self._rest) < _HEAD.size:
            return None
        kind, size = _HEAD.unpack_from(self._rest)
        if size > MOST_FRAME:
            raise ValueError("a frame is too long")
        end = _HEAD.size + size
        if len(self._rest) < end:
            return None
        data = bytes(self._rest[_HEAD.size:end])
        del self._rest[:end]
        return kind, data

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
            if found := self._whole():
                yield found
            else:
                self._more(self._patience)

    def ready(self) -> Iterator[tuple[bytes, bytes]]:
        """Those that are whole by now, after one look at what has come. It
        never waits."""
        yield from iter(self._whole, None)  # before it may be the end
        with contextlib.suppress(Quiet):
            self._more(0)
        yield from iter(self._whole, None)


class Sender:
    """Puts frames into the file *fd*, each whole, from any thread. `OSError`
    when one is not taken in *patience* seconds: all of it, so that whoever
    takes a little now and then holds nobody up."""

    def __init__(self, fd: int, patience: float | None = None) -> None:
        self._fd, self._patience = fd, patience
        self._lock = threading.Lock()
        os.set_blocking(fd, False)

    def send(self, kind: bytes, data: bytes = b"",
             within: float | None = None) -> None:
        """One frame. It has *within* seconds, if not the usual ones."""
        self.raw(frame(kind, data), within)

    def raw(self, data: bytes, within: float | None = None) -> None:
        """*data* as it is: the first word, before any frame."""
        seconds = self._patience if within is None else within
        end = None if seconds is None else time.monotonic() + seconds
        if not self._lock.acquire(timeout=-1 if seconds is None else seconds):
            raise Quiet("nobody takes anything any more")
        try:
            left = memoryview(data)
            while left:
                if not select.select([], [self._fd], [], end and max(
                        0, end - time.monotonic()))[1]:
                    raise Quiet("nobody takes anything any more")
                left = left[os.write(self._fd, left):]
        finally:
            self._lock.release()

    def beat(self) -> None:
        """A sign of life, if there is room for it now. It never waits: where
        there is no room, something else is on its way. So few bytes go whole
        or not at all."""
        if self._lock.acquire(blocking=False):
            try:
                if select.select([], [self._fd], [], 0)[1]:
                    with contextlib.suppress(BlockingIOError):
                        os.write(self._fd, frame(BEAT))
            finally:
                self._lock.release()

    def message(self, text: bytes) -> None:
        """A message, in pieces. Only one thread may send these."""
        while len(text) > PIECE:
            self.send(PART, text[:PIECE])
            text = text[PIECE:]
        self.send(LAST, text)
