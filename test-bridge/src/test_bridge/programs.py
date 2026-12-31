"""The Mac's end of a live line of the company's own: for each client in the
machine, the program that ``connectors.toml`` names runs once.

What the client sends arrives on the program's standard input, and what it
writes to its standard output goes back, bytes as they are. The end of one is
the end of the other. That is all the program has to know.
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import threading
import time
from collections.abc import Callable

from .line import ASK, Frames
from .pipes import ADDRESS
from .requests import Failed, clean
from .streams import GONE, STUCK, One, Over, Streams
from .vm import PORT, Line, Machine, stop

#: So many programs may run at a time for one line.
MOST = 16
#: So many clients the machine may tell of, those counted that are just going.
#: Its own bridge stays far below.
_MOST_TOLD = 8 * MOST
#: How long a program has to end by itself once its client is gone, and then
#: once it was asked to, in seconds.
_ALONE = _ASKED = 2
#: How long what came before the end still has to go out, in seconds.
_REST = 2
#: So many lines a minute go into the log for one line, and the rest is counted.
#: Clients can come and go by the thousand, and the disk is the Mac's.
_NOTES = 100


class _Program(One):
    """The program of one client. None, if there is none for it."""

    def __init__(self, number: int, process: subprocess.Popen | None) -> None:
        self.process, self._stopper = process, None
        #: Whether it ended by itself, so that the log should have how.
        self.itself = False
        pipes = [None, None]
        if process is not None:
            pipes = [process.stdout.fileno(), process.stdin.fileno()]
            for pipe in pipes:
                os.set_blocking(pipe, False)
        super().__init__(number, *pipes)

    def end_source(self) -> None:
        self.process.stdout.close()
        self.source = None

    def end_sink(self) -> None:
        self.process.stdin.close()
        self.sink = None

    def close(self, broken: bool) -> None:
        if self.process is not None:
            self.end_source()
            self.end_sink()
            self.finish(0)

    def finish(self, alone: float) -> None:
        """End it, and all it started, once it had *alone* seconds to do so by
        itself. Nobody waits for that here: `busy` says when it is done."""
        if self._stopper is None:
            self._stopper = threading.Thread(
                target=self._stop, args=(alone,), daemon=True)
            self._stopper.start()

    def _stop(self, alone: float) -> None:
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.process.wait(alone)
        stop(self.process, _ASKED)

    def busy(self) -> bool:
        return self.process is not None and (
            self._stopper is None or self._stopper.is_alive())

    def wait(self) -> None:
        """Until `finish` is done."""
        if self._stopper is not None:
            self._stopper.join()


class _Programs(Streams):
    """All programs of one line. *begin* starts one, and *note* writes a line
    into the log."""

    def __init__(self, begin: Callable[[], subprocess.Popen],
                 note: Callable[[str], None], frames: Frames, line: int,
                 idle: float) -> None:
        super().__init__(frames, line, idle)
        self._begin, self._write_down, self._limit = begin, note, idle
        #: How many lines this minute had for the log, and when it is over.
        self._notes, self._minute = 0, 0.0

    def _note(self, text: str) -> None:
        if time.monotonic() >= self._minute:
            self._count()
            self._minute = time.monotonic() + 60
        self._notes += 1
        if self._notes <= _NOTES:
            self._write_down(text)

    def _count(self) -> None:
        """Say how many lines the last minute had too many."""
        if self._notes > _NOTES:
            self._write_down(f"and {self._notes - _NOTES} more lines like "
                             "these within a minute, left out")
        self._notes = 0

    def come(self, number: int, data: bytes) -> None:
        if len(self.ones) >= _MOST_TOLD:
            raise ValueError
        process = None
        if sum(x.busy() for x in self.ones.values()) < MOST:
            who = clean(data.decode("utf-8", "replace"), 40)
            self._note(f"client {number} connects. The machine says it is of "
                       f"its user {who}")
            try:
                process = self._begin()
            except Failed as failed:
                self._note(f"client {number}: {failed} ({failed.why})")
        else:
            self._note(f"client {number} is one too many, and turned away: "
                       f"{MOST} at a time")
        one = self.ones[number] = _Program(number, process)
        if process is None:
            self.leave(one)

    def gone(self, one: One) -> None:
        """The program gets the rest of what its client said, and may end by
        itself. What it still says is for nobody."""
        one.itself = one.source is None  # it was done before its client
        one.last = one.said = True
        self.say(GONE, one)
        one.end_source()
        self._write(one)
        one.finish(_ALONE)

    def look(self, one: One, now: float) -> None:
        if one.process is None or one.process.poll() is None:
            return
        if not one.said:
            one.finish(0)  # what it left behind
            if one.source is not None and one.room:
                self.read(one, all_of_it=True)
            if one.source is None:
                one.itself = True
                code = one.process.returncode  # below 0 for a signal, 128 + it
                one.code = bytes([code if code >= 0 else 128 - code])
                self.leave(one, broken=False)
        if one.itself and one.process.returncode:
            one.itself = False  # once
            self._note(f"client {one.number}: its program ended with exit "
                       f"code {one.process.returncode}")

    def idle(self, one: One) -> None:
        self._note(f"client {one.number}: nothing passed for {self._limit} s, "
                   "so it is closed")

    def stop(self) -> None:
        """End them all, at once."""
        for one in self.ones.values():
            one.close(True)
        self._count()

    def wait(self) -> None:
        """Until none of them runs any more."""
        for one in self.ones.values():
            one.wait()


class Own(Line):
    """One live line of the company's own, from its start to its end. Without a
    *port* its clients are callers of ``bridge ask`` (pipes.py)."""

    def __init__(self, machine: Machine, port: int | None, idle: int,
                 begin: Callable[[], subprocess.Popen],
                 note: Callable[[str], None]) -> None:
        super().__init__(machine)
        self._wish = {"port": port, "idle": idle}
        self._begin, self._note = begin, note
        self._programs: _Programs | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        """Open it. `Failed` when that does not work: then `close` it."""
        self._connect("line", STUCK)
        with contextlib.suppress(OSError):  # `_first` says what is wrong
            self._send.send(ASK, json.dumps(self._wish).encode("ascii"))
        self.address = self._first(
            ADDRESS.pattern if self._wish["port"] is None else PORT)
        self._programs = _Programs(
            self._begin, self._note, self._frames, self._line.stdin.fileno(),
            self._wish["idle"])
        self._thread.start()

    def cut(self, why: str) -> None:
        """Have it end, if it has not ended yet, and do not wait for that."""
        self._end(why)

    def close(self, why: str) -> None:
        """`cut`, and wait until nothing of it is left."""
        self.cut(why)
        if self._thread.ident is None:
            self._shut()
        else:
            self._thread.join()

    def _run(self) -> None:
        try:
            self._work(self._serve)
        finally:
            self._end("the bridge itself failed")  # else there is a reason
            self._shut()

    def _serve(self) -> None:
        beat, dead = 0.0, False
        try:
            while not self._over.is_set():
                self._programs.turn()
                if time.monotonic() >= beat:
                    if dead:
                        # It had a second to be heard: something that ssh
                        # started holds the pipe open.
                        raise EOFError
                    dead = self._line.poll() is not None
                    self._programs.beat()
                    beat = time.monotonic() + 1
        except Over as over:
            raise self._theirs(over.args[0]) from None

    def _shut(self) -> None:
        """Close every part, whatever state it is in."""
        rest = b""
        if self._programs is not None:
            self._programs.stop()
            rest = bytes(self._programs.rest)
        self._hang_up(_REST, rest)
        if self._programs is not None:
            self._programs.wait()
        if self._hearer.ident is not None:
            self._hearer.join(5)
        self._close_pipes()
