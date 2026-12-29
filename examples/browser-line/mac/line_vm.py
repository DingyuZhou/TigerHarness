"""The connection: always from the Mac into the virtual machine.

Nothing here listens. The Mac runs ``box/hand.py`` in the machine, through
``limactl shell`` or ``ssh``, and reads what it prints. Both ends of the
command line come from the settings alone; what the machine asked for, and what
it is answered, never stands on one.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import selectors
import shlex
import signal
import subprocess
import tempfile
import time
from collections.abc import Iterator

from line_requests import LONGEST, Failed, clean

#: What ``hand.py`` puts before its one line: a login shell may print others.
MARK = b"browser-line: "
#: How long ``hand.py`` waits for a request before it says there is none.
LOOK = 5

_ID = re.compile(r"[0-9a-f]{16}")


#: What ends this program: Ctrl-C, Ctrl-\\, a closed window, ``kill``.
STOPS = (signal.SIGINT, signal.SIGQUIT, signal.SIGHUP, signal.SIGTERM)


def stop_now(*_: object) -> None:
    """End the program, once: a second signal must not cut short what ends
    the site."""
    for number in STOPS:
        signal.signal(number, signal.SIG_IGN)
    raise KeyboardInterrupt


def small_environment(*more: str) -> dict[str, str]:
    """The few variables that a program of the Mac needs, and *more*. Not the
    rest: ssh may be set to send some along."""
    return {k: v for k, v in os.environ.items()
            if k in ("HOME", "PATH", "TMPDIR", "USER", "LOGNAME", *more)}


@contextlib.contextmanager
def no_stop_yet() -> Iterator[None]:
    """Hold Ctrl-C and its like back for a moment: a program that was just
    started must be noted before this one may end, or nobody ends it."""
    came: list[int] = []
    before = {number: signal.signal(number, lambda n, _: came.append(n))
              for number in STOPS}
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)
        if came:
            stop_now()


def stop(process: subprocess.Popen, patience: float = 0) -> None:
    """End *process* and all it started that is still in its group."""
    for number, seconds in ((signal.SIGTERM, patience), (signal.SIGKILL, 5)):
        try:
            os.killpg(process.pid, number)
        except (ProcessLookupError, PermissionError):
            pass  # all gone (a Mac says "not permitted" for a dead one)
        try:
            process.wait(seconds)
        except subprocess.TimeoutExpired:
            pass


def run(words: list[str], *, seconds: float, most: int, data: bytes = b"",
        env: dict[str, str] | None = None) -> tuple[int, bytes, bytes]:
    """Run *words*, no shell, with *data* to read: its exit code, output and
    errors. `Failed` once it takes longer than *seconds* or says more than
    *most* bytes."""
    name = os.path.basename(words[0])
    with tempfile.TemporaryFile() as given:
        given.write(data)
        given.seek(0)
        process = subprocess.Popen(
            words, stdin=given, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=env, cwd="/", start_new_session=True)
    end = time.monotonic() + seconds
    said = {process.stdout: bytearray(), process.stderr: bytearray()}
    try:
        with selectors.DefaultSelector() as ready:
            for pipe in said:
                ready.register(pipe, selectors.EVENT_READ)
            while ready.get_map():
                # Asked before the look: what it wrote is in the pipe by now.
                over = process.poll() is not None
                found = ready.select(0 if over else 0.1)
                if over and not found:
                    break  # ssh may leave one behind that holds the pipe open
                if time.monotonic() > end:
                    raise Failed(f"{name} took longer than {seconds:.0f} s")
                for key, _ in found:
                    piece = os.read(key.fd, 65536)
                    if not piece:
                        ready.unregister(key.fileobj)
                    said[key.fileobj] += piece
                    if len(said[key.fileobj]) > most:
                        raise Failed(f"{name} said more than {most} bytes")
        try:
            code = process.wait(max(0.1, end - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise Failed(f"{name} took longer than {seconds:.0f} s") from None
        return code, bytes(said[process.stdout]), bytes(said[process.stderr])
    finally:
        if process.poll() is None:
            stop(process, 2)  # git takes its lock files away
        process.stdout.close()
        process.stderr.close()


class Machine:
    """The virtual machine, as the settings name it."""

    def __init__(self, way: str, name: str, box: str, folder: str) -> None:
        self.way, self.name, self.box, self.folder = way, name, box, folder

    def words(self, verb: str) -> list[str]:
        """The command that has ``hand.py`` do *verb* in the machine."""
        there = ["python3", f"{self.box}/hand.py", verb, self.folder]
        if self.way == "limactl":
            return ["limactl", "shell", "--workdir", "/", self.name, *there]
        # Whatever ~/.ssh/config says: no port, keys, sign-in or screen of
        # the Mac goes along. (ssh hands one line to the shell over there.)
        return ["ssh", "-T", "-o", "BatchMode=yes",
                "-o", "ClearAllForwardings=yes", "-o", "ForwardAgent=no",
                "-o", "ForwardX11=no", "-o", "PermitLocalCommand=no",
                "-o", "GSSAPIDelegateCredentials=no", "-o", "Tunnel=no",
                "--", self.name, shlex.join(there)]

    def _hand(self, verb: str, data: bytes = b"") -> object:
        code, out, err = run(self.words(verb), seconds=LOOK + 25, most=65536,
                             data=data, env=small_environment(
                                 "SSH_AUTH_SOCK", "LIMA_HOME"))
        lines = [x for x in out.splitlines() if x.startswith(MARK)]
        if code or not lines:
            why = err.decode("utf-8", "replace").strip().splitlines()
            raise Failed(f"hand.py did not answer (exit {code}): "
                         f"{clean(why[-1]) if why else 'no reason given'}")
        try:
            return json.loads(lines[-1][len(MARK):])
        except (ValueError, RecursionError):
            raise Failed("hand.py's answer is not JSON") from None

    def take(self) -> tuple[str, str] | None:
        """The oldest request, its id and its text, or None."""
        found = self._hand("take")
        if found is None:
            return None
        if not isinstance(found, dict) or set(found) != {"id", "request"} \
                or not all(isinstance(x, str) for x in found.values()) \
                or not _ID.fullmatch(found["id"]) \
                or len(found["request"]) > LONGEST:
            raise Failed("hand.py's answer is not a request")
        return found["id"], found["request"]

    def answer(self, number: str, ok: bool, said: str,
               picture: str = "") -> None:
        """Hand the answer to request *number* back."""
        self._hand("answer", json.dumps(
            {"id": number, "ok": ok, "said": said, "picture": picture},
        ).encode("ascii"))
