#!/usr/bin/env python3
"""The Mac's hand in this machine: its program runs this, through limactl or
ssh. ``take`` prints the oldest request, ``answer`` writes an answer down.

Nobody else needs it. ``ask.py`` is the command for the machine.
"""
from __future__ import annotations

import json
import os
import re
import stat
import sys
import time

#: As in the Mac's ``line_vm.py``: what stands before the one line that counts.
MARK = "browser-line: "
#: How long ``take`` waits for a request, in seconds.
LOOK = 5
LONGEST = 8192
#: A request nobody took in this time is not wanted any more, in seconds.
STALE = 60
#: How long an answer waits for whoever asked, in seconds.
KEPT = 3600
_NAME = re.compile(r"([0-9a-f]{16})\.json")


def opened(folder: str, name: str) -> int:
    """The folder *name* in *folder*, made when missing. Never through a
    link."""
    os.makedirs(folder, mode=0o700, exist_ok=True)
    path = os.path.join(folder, name)
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)


def _read(place: int, name: str) -> str | None:
    """The text of the request *name*, which goes; None for what is no plain
    small file, or was withdrawn or left behind."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=place)
    except OSError:
        fd = None
    text = None
    if fd is not None:
        with os.fdopen(fd, "rb") as file:
            facts = os.fstat(fd)
            if stat.S_ISREG(facts.st_mode) and facts.st_size <= LONGEST \
                    and time.time() - facts.st_mtime < STALE:
                text = file.read(LONGEST).decode("utf-8", "replace")
    try:
        os.unlink(name, dir_fd=place)
    except OSError:
        return None  # withdrawn just now, or a folder
    return text


def take(folder: str, seconds: float = LOOK) -> dict[str, str] | None:
    """The oldest request, waiting up to *seconds* for one."""
    place = opened(folder, "requests")
    end = time.monotonic() + seconds
    try:
        while True:
            for name in sorted(os.listdir(place)):
                found = _NAME.fullmatch(name)
                text = _read(place, name) if found else None
                if text is not None:
                    return {"id": found[1], "request": text}
            if time.monotonic() > end:
                return None
            time.sleep(0.1)
    finally:
        os.close(place)


def answer(folder: str, given: dict) -> None:
    """Write *given* down as the answer to its request."""
    name = f"{given['id']}.json"
    if not _NAME.fullmatch(name):
        raise ValueError("not the id of a request")
    place = opened(folder, "answers")
    try:
        fresh = f"{name}.new"
        fd = os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                     | os.O_NOFOLLOW, 0o600, dir_fd=place)
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(given, file)
        os.replace(fresh, name, src_dir_fd=place, dst_dir_fd=place)
        for old in os.listdir(place):  # nobody came for these
            facts = os.stat(old, dir_fd=place, follow_symlinks=False)
            if time.time() - facts.st_mtime > KEPT:
                _read(place, old)
    finally:
        os.close(place)


if __name__ == "__main__":
    if sys.argv[1] == "take":
        print(f"\n{MARK}{json.dumps(take(sys.argv[2]))}")
    else:
        answer(sys.argv[2], json.load(sys.stdin))
        print(f"\n{MARK}null")
