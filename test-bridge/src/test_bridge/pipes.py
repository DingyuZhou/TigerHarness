"""The machine's side of a live line without a port. The caller of ``bridge
ask NAME`` has its input and output joined with a program on the Mac.

Between ``bridge ask`` and ``bridge hand line`` are named pipes in the bridge's
folder in the machine, for a program in a sandbox may have that folder and no
sockets. Each line has a folder there with one pipe, `DOOR`. A caller makes a
folder of its own next to it, with `PIPES`, and writes its name into the door.
"""
from __future__ import annotations

import contextlib
import os
import re
import secrets
import select
import shutil
import stat
import sys
import threading
import time

from .hand import opened

#: What an answer of the Mac says in the place of an address.
ADDRESS = re.compile(r"pipe:([0-9a-f]{16})")
#: The folder with all of it, and the name of a caller there.
FOLDER, _NAME = "pipes", re.compile(r"[0-9a-f]{16}")
DOOR = "door"
#: What the caller says, what it hears, and one that nobody writes into: its
#: end is the caller's.
PIPES = ("in", "out", "life")
#: Where the exit code is, before `out` ends. Without it, it was cut off.
CODE = "code"
#: How long the line has to let a caller in, in seconds.
LET_IN = 20
#: The exit code when no program gave one, as with ssh.
CUT = 255


def _pipe(name: str, flags: int, place: int) -> int:
    """Open the pipe *name* in the folder *place*; `OSError` if it is none."""
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=place)
    if not stat.S_ISFIFO(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(f"{name} is no pipe")
    return fd


def _folder(name: str, place: int | None = None) -> int:
    return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                   dir_fd=place)


class Caller:
    """A caller, at the line's end."""

    def __init__(self, place: int, name: str) -> None:
        self.place, self.fds = _folder(name, place), {}
        try:
            for pipe in PIPES:
                self.fds[pipe] = _pipe(
                    pipe, os.O_WRONLY if pipe == "out" else os.O_RDONLY,
                    self.place)
            os.unlink("out", dir_fd=self.place)  # so it knows that it is in
        except OSError:
            self.close(b"")
            raise
        self.user = os.fstat(self.place).st_uid

    def there(self) -> bool:
        """Whether it still runs."""
        try:
            return os.read(self.fds["life"], 1) != b""
        except BlockingIOError:
            return True

    def end(self, pipe: str) -> None:
        """Close *pipe*, once."""
        if pipe in self.fds:
            os.close(self.fds.pop(pipe))

    def finish(self, code: bytes) -> None:
        """Say the exit code, if there is one, and then that nothing more
        comes, once. It may still have to read all that."""
        if "out" not in self.fds:
            return
        with contextlib.suppress(OSError):  # it may have gone with its folder
            if code:
                fd = os.open(CODE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600,
                             dir_fd=self.place)
                os.write(fd, code)
                os.close(fd)
        self.end("in")
        self.end("out")

    def close(self, code: bytes) -> None:
        """`finish`, if that was not yet, and close it all, once."""
        if self.place is None:
            return
        self.finish(code)
        for pipe in PIPES:
            self.end(pipe)
        os.close(self.place)
        self.place = None


class Door:
    """Where callers come, at the line's end."""

    def __init__(self, folder: str) -> None:
        self._all, self._name = opened(folder, FOLDER), secrets.token_hex(8)
        os.mkdir(self._name, 0o700, dir_fd=self._all)
        self._place = _folder(self._name, self._all)
        os.mkfifo(DOOR, 0o600, dir_fd=self._place)
        # To write as well: else it would be at its end after each caller.
        self._fd = _pipe(DOOR, os.O_RDWR, self._place)
        self.address = f"pipe:{self._name}"

    def fileno(self) -> int:
        """For `select`."""
        return self._fd

    def accept(self) -> Caller:
        """Whoever comes next. `OSError` when it is gone already."""
        name = os.read(self._fd, 16).decode("ascii", "replace")
        if not _NAME.fullmatch(name):
            raise OSError("nobody has such a name")
        return Caller(self._place, name)

    def close(self) -> None:
        """Nobody comes any more, and nothing is left in the folder."""
        os.close(self._fd)
        os.close(self._place)
        shutil.rmtree(self._name, ignore_errors=True, dir_fd=self._all)
        os.close(self._all)


def _all_of(data: bytes, fd: int) -> None:
    left = memoryview(data)
    while left:
        try:
            left = left[os.write(fd, left):]
        except BlockingIOError:  # so whoever started this may have it
            select.select([], [fd], [])


def _say(fd: int) -> None:
    """All that this program's input has goes into *fd*, and then its end."""
    with contextlib.suppress(OSError):  # it was started without an input
        while True:
            try:
                data = os.read(0, 1 << 16)
            except BlockingIOError:
                select.select([0], [], [])
                continue
            if not data:
                break
            _all_of(data, fd)
    os.close(fd)


def join(folder: str, name: str) -> int:
    """Be a caller of the line *name*, with this program's input and output:
    the exit code of the program on the Mac, or `CUT`."""
    own, place = secrets.token_hex(8), None
    try:
        base = opened(folder, FOLDER)
        place = _folder(name, base)
        os.mkdir(own, 0o700, dir_fd=place)
        here = _folder(own, place)
        for pipe in PIPES:
            os.mkfifo(pipe, 0o600, dir_fd=here)
        # These two to read as well: nobody else has them open yet.
        said, _life = (_pipe(x, os.O_RDWR, here) for x in ("in", "life"))
        heard = _pipe("out", os.O_RDONLY, here)
        door = _pipe(DOOR, os.O_WRONLY, place)
        os.write(door, own.encode("ascii"))
        end = time.monotonic() + LET_IN
        while "out" in os.listdir(here):
            if time.monotonic() > end:
                print("the line to the Mac lets nobody in just now",
                      file=sys.stderr)
                return CUT
            time.sleep(0.01)
        # Not sooner: what is in a pipe goes when the last one closes it, and
        # until here nobody else has these open.
        for pipe in (said, heard):
            os.set_blocking(pipe, True)
        threading.Thread(target=_say, args=(said,), daemon=True).start()
        while data := os.read(heard, 1 << 16):
            _all_of(data, 1)
        with open(CODE, "rb", opener=lambda p, f: os.open(
                p, f | os.O_NOFOLLOW, dir_fd=here)) as file:
            if code := file.read(1):
                return code[0]
        raise OSError("it has no exit code")
    except BrokenPipeError:
        return 141  # whoever reads this has enough, as `head` does
    except KeyboardInterrupt:
        return 130
    except OSError:
        print("it was cut off before its program ended, or never began: the "
              "test may be over, or the Mac's log.txt says why",
              file=sys.stderr)
        return CUT
    finally:
        if place is not None:
            shutil.rmtree(own, ignore_errors=True, dir_fd=place)
