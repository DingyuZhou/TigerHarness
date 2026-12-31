"""The Mac's hand in this machine: ``bridge hand``, which its program runs over
ssh. ``take`` prints the oldest request, ``answer`` writes an answer down,
``look`` tries the wall between the two, and ``live`` (in port.py, for Chrome)
and ``line`` (in clients.py) go on for as long as a live line does.

Nobody else needs it. ``bridge ask`` is the command for the machine.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import socket
import stat
import sys
import threading
import time

#: As in ``vm.py``: what stands before the one line that counts.
MARK = "test-bridge: "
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
            with contextlib.suppress(FileNotFoundError):  # just taken
                facts = os.stat(old, dir_fd=place, follow_symlinks=False)
                if time.time() - facts.st_mtime > KEPT:
                    _read(place, old)
    finally:
        os.close(place)


#: Where Linux says what is mounted, and where it sends what is not near.
MOUNTS, ROUTES = "/proc/self/mounts", "/proc/net/route"
#: What Lima calls the Mac.
LIMAS = ("192.168.5.2", "host.lima.internal")
#: Where `listen` opens its ports: a rule may forward one kind and not the
#: other. And for how long, in seconds: Lima looks for new ports each 3.
HERE, OPEN = ("0.0.0.0", "127.0.0.1"), 8


def macs() -> set[str]:
    """The addresses that may be the Mac's: Lima's, this machine's way out,
    and where ssh says that the Mac calls from."""
    found = {*LIMAS, *(
        x for x in os.environ.get("SSH_CONNECTION", "").split()[:1]
        if x != "::1" and not x.startswith("127."))}  # those are its own
    with contextlib.suppress(OSError), open(ROUTES, encoding="ascii") as file:
        for line in file.readlines()[1:]:
            _, to, way = line.split()[:3]
            if to == "00000000" and way != to:
                found.add(socket.inet_ntoa(bytes.fromhex(way)[::-1]))
    return found


def say(word: str, port: int) -> None:
    """Send *word* to *port* at each of `macs`, all at once. Whether it came
    is for the Mac to see."""
    def one(address: str) -> None:
        with contextlib.suppress(OSError), \
                socket.create_connection((address, port), timeout=3) as line:
            line.sendall(word.encode("ascii"))
    tries = [threading.Thread(target=one, args=(x,), daemon=True)
             for x in macs()]
    for each in tries:
        each.start()
    end = time.monotonic() + 6
    for each in tries:
        each.join(max(0, end - time.monotonic()))


def listen(word: str, ports: list[int]) -> None:
    """Say *word* to whoever calls at *ports*, one for each of `HERE`, for as
    long as this program runs."""
    def one(server: socket.socket) -> None:
        while True:
            with contextlib.suppress(OSError), server.accept()[0] as line:
                line.sendall(word.encode("ascii"))
    for address, port in zip(HERE, ports, strict=True):
        with contextlib.suppress(OSError):  # something else has it
            threading.Thread(target=one, daemon=True, args=(
                socket.create_server((address, port)),)).start()


#: How a folder of another computer is mounted here. Any Linux has more mounts
#: that only root may look into (``/sys/kernel/debug``), and those are its own.
SHARES = re.compile(r"virtiofs|9p|nfs4?|cifs|smb3|vboxsf|prl_\w+"
                    r"|fuse(?!\.(portal|gvfsd-fuse|lxcfs)$).*")


def shared(paths: list[str]) -> str | None:
    """Where one of *paths*, files of the Mac, shows in this machine. A folder
    that the Mac shares is mounted here, and holds the end of the path."""
    with open(MOUNTS, encoding="utf-8", errors="surrogateescape") as file:
        mounts = [(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)),
                          line.split()[1]), line.split()[2]) for line in file]
    for path in paths:
        parts = path.strip("/").split("/")
        for mount, kind in mounts:
            for n in range(len(parts)):
                there = os.path.join(mount, *parts[n:])
                try:
                    os.lstat(there)
                except PermissionError:
                    if not SHARES.fullmatch(kind):
                        break
                    return f"{there}, which only root may look at"
                except OSError:
                    continue
                return there
    return None


def main(words: list[str]) -> int:
    """``bridge hand VERB FOLDER``."""
    verb, folder = words
    said = None
    if verb == "live":
        from . import port
        return port.main(folder)
    if verb == "line":
        from . import clients
        return clients.main(folder)
    if verb == "take":
        said = take(folder)
    elif verb == "answer":
        answer(folder, json.load(sys.stdin))
    elif verb == "look":
        given, end = json.load(sys.stdin), time.monotonic() + OPEN
        listen(given["word"], given["open"])
        say(given["word"], given["port"])
        said = {"found": shared(given["paths"])}
        time.sleep(max(0, end - time.monotonic()))
    elif verb != "hello":
        return 2
    print(f"\n{MARK}{json.dumps(said)}")
    return 0
