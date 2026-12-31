"""Many connections over one line, the same at both ends. In the machine each
is a client of the port (clients.py), on the Mac the program that runs for it
(programs.py).

One thread serves them all and never waits for one of them. What a connection
does not take yet stays here, `WINDOW` at most, and the other end reads no more
of it until there is room. So one that is slow holds back its own other end,
and nobody else.
"""
from __future__ import annotations

import math
import os
import select
import time

from .line import BEAT, OVER, Frames, Quiet, frame

#: A connection comes, its next bytes, the end of them, the end of all of it,
#: and how many of them were taken over there. Its number stands first in each,
#: in four bytes.
COME, DATA, END, GONE, TAKEN = b"c", b"d", b"e", b"g", b"t"
#: So many bytes of one connection may be under way in one direction. Both ends
#: count on it.
WINDOW = 1 << 19
#: The most that is read from a connection at once, so that all get their turn.
PIECE = 1 << 16
#: When more than this waits for the line itself, nobody is read. And more than
#: `MOST_REST` never waits: a line that takes a little now and then, while the
#: other end asks and asks, is over.
FULL, MOST_REST = 1 << 18, 1 << 22
#: How long the line may take nothing at all, in seconds.
STUCK = 15


class Over(Exception):
    """The other end says that the line is over. It has the reason, in bytes."""


class One:
    """One connection at this end: the file it is read from and the file it is
    written to, each None once that half is over."""

    #: Whether both halves are one file, which breaks as a whole.
    both = False

    def __init__(self, number: int, source: int | None,
                 sink: int | None) -> None:
        self.number, self.source, self.sink = number, source, sink
        #: What came for it and it did not take yet, how much it took since the
        #: other end was told, and how much the other end takes still.
        self.waiting, self.taken, self.room = bytearray(), 0, WINDOW
        #: What the other end said of it: END, and GONE. And whether this end
        #: said GONE.
        self.last = self.gone = self.said = False
        #: How it ended, for the other end to hear with GONE: the exit code of
        #: a program, in one byte. Nothing when it was cut off.
        self.code = b""
        #: When something of it passed here.
        self.moved = time.monotonic()

    def end_source(self) -> None:
        """Read no more of it."""
        raise NotImplementedError

    def end_sink(self) -> None:
        """Let it know that nothing more comes."""
        raise NotImplementedError

    def close(self, broken: bool) -> None:
        """Close all of it. *broken*: in the middle, and it should notice."""
        raise NotImplementedError

    def busy(self) -> bool:
        """Whether something of it goes on after it was closed."""
        return False


class Streams:
    """The connections of one line, at one of its ends. *line* is the file that
    leads to the other. A connection on which nothing passes for *idle* seconds
    is closed, if that is not 0. `Quiet` when nothing at all comes from the
    other end for *patience* seconds."""

    def __init__(self, frames: Frames, line: int, idle: float,
                 patience: float = math.inf) -> None:
        self.ones: dict[int, One] = {}
        #: What still has to go over the line.
        self.rest = bytearray()
        self._frames, self._line = frames, line
        self._idle, self._patience = idle or math.inf, patience
        self._heard = self._went = time.monotonic()
        self._looked = 0.0

    # What the two ends do each in their way.

    def come(self, number: int, data: bytes) -> None:
        """The other end says that a connection comes."""
        raise ValueError

    def gone(self, one: One) -> None:
        """The other end has closed *one*, and this one not yet."""
        raise NotImplementedError

    def look(self, one: One, now: float) -> None:
        """Whether *one* is over, for a reason that no byte tells."""
        raise NotImplementedError

    def idle(self, one: One) -> None:
        """Nothing passed on *one* for so long that it is closed now."""

    # What they have in common.

    def say(self, kind: bytes, one: One, data: bytes = b"") -> None:
        """A frame about *one*, for the other end."""
        self.rest += frame(kind, one.number.to_bytes(4) + data)

    def beat(self) -> None:
        """A sign of life, unless something else is on its way."""
        if not self.rest:
            self.rest += frame(BEAT)

    def leave(self, one: One, broken: bool = True) -> None:
        """This end has done with *one*. *broken*: in the middle."""
        one.close(broken)
        one.source = one.sink = None
        one.waiting.clear()
        one.said = True
        self.say(GONE, one, one.code)

    def turn(self, *others: int) -> list[int]:
        """Wait a moment for something to do, and do it. It gives the files
        that have something, for whoever asked about *others*."""
        ones = list(self.ones.values())
        sources = {} if len(self.rest) > FULL else {
            x.source: x for x in ones
            if x.source is not None and (x.room or x.gone)}
        sinks = {x.sink: x for x in ones if x.waiting and x.sink is not None}
        found, free, _ = select.select(
            [self._frames.fd, *others, *sources],
            [*sinks, *([self._line] if self.rest else [])], [],
            # One that has said all is over in a moment, mostly.
            0.02 if any(x.source is None and not x.said for x in ones)
            else 0.2)
        now = time.monotonic()
        for kind, data in self._frames.ready():
            self._heard = now
            self._take(kind, data)
        if now - self._heard > self._patience:
            raise Quiet("nothing comes any more")
        # Asked again: what came just now may have closed its file, and another
        # one may have that number.
        for fd in found:
            if fd in sources and sources[fd].source == fd:
                self.read(sources[fd])
        for fd in free:
            if fd in sinks and sinks[fd].sink == fd:
                self._write(sinks[fd])
        if now - self._looked >= 0.02:
            self._looked = now
            self._look(now)
        self._flush(now)
        return found

    def _take(self, kind: bytes, data: bytes) -> None:
        """What the other end says. It is not believed: `ValueError` or
        `KeyError` when it makes no sense, or only keeps this end busy."""
        if kind == BEAT and self._patience < math.inf:
            return  # who waits for no sign of life gets none
        if kind == OVER:
            raise Over(data)
        if len(data) < 4:
            raise ValueError
        number, data = int.from_bytes(data[:4]), data[4:]
        if kind == COME:
            if number in self.ones:
                raise ValueError
            self.come(number, data)
            return
        one = self.ones[number]
        if one.gone or one.last and kind in (DATA, END) \
                or not data and kind == DATA:
            raise ValueError
        if kind == DATA:
            if one.said:
                return  # it was on its way when this end closed
            one.waiting += data
            if len(one.waiting) + one.taken > WINDOW:
                raise ValueError
            self._write(one)
        elif kind == END:
            one.last = True
            self._write(one)
        elif kind == TAKEN:
            more = int.from_bytes(data)
            one.room += more
            if not more or one.room > WINDOW:
                raise ValueError
        elif kind == GONE:
            one.gone, one.code = True, data[:1]
            if not one.said:
                self.gone(one)
        else:
            raise ValueError

    def read(self, one: One, all_of_it: bool = False) -> None:
        """Hand on what *one* says now. *all_of_it*: what is not there by now
        never comes."""
        try:
            data = os.read(one.source,
                           PIECE if one.gone else min(one.room, PIECE))
        except BlockingIOError:
            if not all_of_it:
                return
            data = b""
        except OSError:
            self.leave(one)
            return
        if not data:
            one.end_source()
        if one.gone:
            return  # nobody hears it any more
        one.moved = time.monotonic()
        one.room -= len(data)
        self.say(DATA if data else END, one, data)

    def _write(self, one: One) -> None:
        """Give *one* what waits for it, as far as it takes that now."""
        done = 0
        if one.sink is None:
            done = len(one.waiting)  # it takes nothing more: this is lost
        elif one.waiting:
            try:
                done = os.write(one.sink, one.waiting[:PIECE])
            except BlockingIOError:
                pass
            except OSError:
                if one.both:
                    self.leave(one)
                    return
                one.end_sink()
                done = len(one.waiting)
        if done:
            del one.waiting[:done]
            one.taken += done
            one.moved = time.monotonic()
            if one.taken >= WINDOW // 4 and not one.said:
                self.say(TAKEN, one, one.taken.to_bytes(4))
                one.taken = 0
        if one.last and not one.waiting and one.sink is not None:
            one.end_sink()

    def _look(self, now: float) -> None:
        """What no byte tells."""
        for one in list(self.ones.values()):
            if not one.said and now - one.moved > self._idle:
                self.idle(one)
                self.leave(one)
            self.look(one, now)
            if one.said and one.gone and not one.busy():
                one.close(False)
                del self.ones[one.number]

    def _flush(self, now: float) -> None:
        """Put into the line what it takes now."""
        if len(self.rest) > MOST_REST:
            raise Quiet("the line takes too little")
        if self.rest:
            try:
                done = os.write(self._line, self.rest[:PIECE])
            except BlockingIOError:
                done = 0
            except BrokenPipeError:
                raise EOFError from None
            del self.rest[:done]
            if not done:
                if now - self._went > STUCK:
                    raise Quiet("the line takes nothing any more")
                return
        self._went = now
