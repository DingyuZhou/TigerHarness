"""The connection: always from the Mac into the virtual machine, by ssh.

Nothing here listens. The Mac runs ``bridge hand`` in the machine and reads
what it prints. The command line is made of the settings alone; what the
machine asked for, and what it is answered, never stands on one.

Each connection is a new one, to the machine with the key in ``machine.key``
and to no other. Lima's own command would not do: it goes through a connection
that is open already, and checks a key that no person has seen, or none.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import selectors
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from .line import OVER, Frames, Sender, frame
from .requests import LONGEST, Failed, clean

#: What ``hand.py`` puts before its one line: a login shell may print others.
MARK = b"test-bridge: "
#: How long ``hand.py`` waits for a request before it says there is none.
LOOK = 5
#: The name the machine has in ``machine.key``, whatever its address is now.
ALIAS = "test-bridge"

_ID = re.compile(r"[0-9a-f]{16}")

#: Where ssh repeats what the other end said, before it looked at its key: words
#: of anybody's, over several lines if they like.
_THEIRS = re.compile(r"(Received disconnect from \S+ port \d+|Their offer"
                     r"|Bad remote protocol version identification):.*", re.S)

#: For every connection, whatever Lima's or the user's own settings for ssh
#: say. An option on the command line goes before theirs.
_ALWAYS = (
    # Who it is: the one key of our own file, and nobody else's word for it.
    f"HostKeyAlias={ALIAS}", "GlobalKnownHostsFile=/dev/null",
    "KnownHostsCommand=none", "VerifyHostKeyDNS=no", "UpdateHostKeys=no",
    "NoHostAuthenticationForLocalhost=no", "CheckHostIP=no",
    "HashKnownHosts=no",
    # Never through a connection that something else opened.
    "ControlMaster=no", "ControlPath=none",
    # No port, keys, sign-in, screen or question of the Mac goes along.
    "BatchMode=yes", "ClearAllForwardings=yes", "ForwardAgent=no",
    "ForwardX11=no", "Tunnel=no", "PermitLocalCommand=no",
    "GSSAPIDelegateCredentials=no", "RemoteCommand=none", "RequestTTY=no",
    "ConnectTimeout=10", "LogLevel=ERROR")
#: For one that stays open: ssh itself asks whether the other end is still
#: there, and ends when it hears nothing for some 15 seconds.
STAYS = ("ServerAliveInterval=5", "ServerAliveCountMax=3")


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
        if any(before[number] != signal.SIG_IGN for number in came):
            stop_now()


def _signal(group: int, number: int) -> bool:
    """Send *number* to all in *group*: whether anybody is there. A Mac says
    "not permitted" for one that is dead."""
    try:
        os.killpg(group, number)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def stop(process: subprocess.Popen, patience: float = 0) -> None:
    """End *process* and all it started that is still in its group: asked
    first, and after *patience* seconds not asked any more."""
    for number, seconds in ((signal.SIGTERM, patience), (signal.SIGKILL, 5)):
        _signal(process.pid, number)
        end = time.monotonic() + seconds
        while (process.poll() is None or _signal(process.pid, 0)) \
                and time.monotonic() < end:
            time.sleep(0.02)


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


def reason(err: str) -> str:
    """The last line of what ssh said, without words of the other end: a person
    would read them as the bridge's own."""
    said = _THEIRS.sub(r"\1 (what it said is left out)", err).splitlines()
    return clean(said[-1]) if said else "no reason given"


class Stranger(Failed):
    """Another machine answers than the one the bridge was introduced to."""


class Shut(Failed):
    """ssh did not get into the machine."""


class Machine:
    """The virtual machine, as the settings name it, and its key in the
    file *key*."""

    def __init__(self, way: str, name: str, bridge: str, folder: str,
                 key: Path) -> None:
        self.way, self.name, self.bridge = way, name, bridge
        self.folder, self.key = folder, key

    def words(self, verb: str, *, key: Path | None = None,
              more: tuple[str, ...] = ()) -> list[str]:
        """The command that has ``bridge hand`` do *verb* in the machine, with
        *more* options for ssh. With *key*, a new file, it takes whatever key
        answers and notes it there."""
        options = [*_ALWAYS, f'UserKnownHostsFile="{key or self.key}"',
                   f"StrictHostKeyChecking={'accept-new' if key else 'yes'}"]
        there = self.name
        way = ["ssh"]
        if self.way == "lima":
            there = f"lima-{self.name}"
            way += ["-F", str(lima_config(self.name))]
        for option in (*options, *more):
            way += ["-o", option]
        # ssh hands one line to the shell over there. The settings allow no
        # character in it that a shell obeys, but for a ~/ at the start.
        return [*way, "--", there,
                f"{self.bridge} hand {verb} {self.folder}"]

    def _run(self, verb: str, data: bytes = b"",
             key: Path | None = None) -> tuple[int, bytes, str]:
        code, out, err = run(self.words(verb, key=key), seconds=LOOK + 25,
                             most=65536, data=data,
                             env=small_environment("SSH_AUTH_SOCK"))
        return code, out, err.decode("utf-8", "replace").strip()

    def _known(self) -> None:
        """`Stranger` unless the file has a key at all."""
        with contextlib.suppress(OSError, ValueError):
            if len(self.key.read_text("utf-8").split()) >= 3:  # and a comment
                return
        raise Stranger("this bridge was not introduced to a machine yet, or "
                       f"{self.key} lost its key. Run: bridge pair")

    def _hand(self, verb: str, data: bytes = b"") -> object:
        self._known()
        code, out, err = self._run(verb, data)
        lines = [x for x in out.splitlines() if x.startswith(MARK)]
        if code or not lines:
            raise self.trouble(code, err)
        try:
            return json.loads(lines[-1][len(MARK):])
        except (ValueError, RecursionError):
            raise Failed("the machine's answer is not JSON") from None

    def trouble(self, code: int, err: str) -> Failed:
        """What it means that ``bridge hand`` gave no answer: ssh's exit code
        was *code*, and its errors *err*."""
        if code == 255 and "Host key verification failed" in err:
            self._known()  # it may have gone meanwhile
            return Stranger("what answers there is not the machine this "
                            "bridge was introduced to: its key is another "
                            "one. If you made the machine anew, run: bridge "
                            "pair")
        if code == 255:  # ssh's own
            return Shut(f"ssh does not get in: {reason(err)}")
        return Failed("the machine's bridge did not answer (exit "
                      f"{code}): {reason(err)}")

    def begin(self, verb: str) -> subprocess.Popen:
        """Have ``bridge hand`` do *verb* over a connection that stays. What
        its errors say is `trouble` when it ends. Whoever calls this holds
        Ctrl-C back until the process is noted."""
        self._known()
        return subprocess.Popen(
            self.words(verb, more=STAYS), stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0, cwd="/",
            env=small_environment("SSH_AUTH_SOCK"), start_new_session=True)

    def key_of(self, folder: Path) -> str:
        """The key of whatever answers now: ``ssh-ed25519 AAAA...``. Noted in
        *folder* on the way, an empty one."""
        fresh = folder / "seen"
        err = self._run("hello", key=fresh)[2]
        try:
            _, kind, key = fresh.read_text("ascii").split()[:3]
        except (OSError, ValueError):
            raise Failed(f"no machine answered: {reason(err)}") from None
        return f"{kind} {key}"

    def hello(self) -> None:
        """`Failed` unless the machine's own bridge answers."""
        self._hand("hello")

    def look(self, port: int, word: str, paths: list[str],
             mine: list[int]) -> str | None:
        """Have the machine say *word* to *port* of this Mac and at the ports
        *mine* of its own, and look for *paths* of this Mac in what it shares:
        where it found one, or None."""
        found = self._hand("look", json.dumps(
            {"port": port, "word": word, "paths": paths, "open": mine}
        ).encode("ascii"))
        if not isinstance(found, dict) or set(found) != {"found"} \
                or not isinstance(found["found"], str | None):
            raise Failed("the machine's answer makes no sense")
        return found["found"]

    def take(self) -> tuple[str, str] | None:
        """The oldest request, its id and its text, or None."""
        found = self._hand("take")
        if found is None:
            return None
        if not isinstance(found, dict) or set(found) != {"id", "request"} \
                or not all(isinstance(x, str) for x in found.values()) \
                or not _ID.fullmatch(found["id"]) \
                or len(found["request"]) > LONGEST:
            raise Failed("the machine's answer is not a request")
        return found["id"], found["request"]

    def answer(self, number: str, ok: bool, said: str,
               picture: str = "") -> None:
        """Hand the answer to request *number* back."""
        self._hand("answer", json.dumps(
            {"id": number, "ok": ok, "said": said, "picture": picture},
        ).encode("ascii"))


#: How long the machine has for its first word on a live line, in seconds.
_FIRST = 30
#: How much is kept of what ssh says, in bytes: the machine can say more.
_MOST_SAID = 65536


class Line:
    """One connection that stays, and the port that the machine opens for it:
    what each live line has. Nothing of it is used twice."""

    def __init__(self, machine: Machine) -> None:
        self._machine = machine
        self.address = ""
        #: Why it is over, once it is, and more of that for the Mac alone.
        self.why = self.more = ""
        self._line: subprocess.Popen | None = None
        self._said = b""
        self._frames: Frames | None = None
        self._send: Sender | None = None
        self._over, self._ending = threading.Event(), threading.Lock()
        self._hearer = threading.Thread(target=self._hear, daemon=True)

    def _connect(self, verb: str, stuck: float) -> None:
        """Have ``bridge hand`` do *verb*. The line has *stuck* seconds for
        one frame."""
        with no_stop_yet():
            self._line = self._machine.begin(verb)
        self._hearer.start()
        self._frames = Frames(self._line.stdout.fileno())
        self._send = Sender(self._line.stdin.fileno(), stuck)

    def _first(self, before: str = "") -> str:
        """Where the machine listens, by its first word: *before*, and a port
        of its loopback."""
        try:
            word = json.loads(self._frames.first(MARK, _FIRST))
            if isinstance(word, dict) and isinstance(word.get("address"), str) \
                    and re.fullmatch(before + r"127\.0\.0\.1:[0-9]{1,5}",
                                     word["address"]):
                return word["address"]
        except EOFError:
            code, said = self._last_words()
            if code == 2:
                raise Failed("the machine's bridge knows no live line. Update "
                             "it there: uv tool upgrade test-bridge") from None
            raise self._machine.trouble(code, said) from None
        except (OSError, ValueError, RecursionError):
            pass
        raise Failed("the machine did not say where it listens")

    def _last_words(self) -> tuple[int, str]:
        """The exit code of a connection that is gone, and what ssh said."""
        with contextlib.suppress(subprocess.TimeoutExpired):
            self._line.wait(5)
        self._hearer.join(1)
        return self._line.returncode or 0, self._said.decode(
            "utf-8", "replace").strip()

    def _hear(self) -> None:
        """Take all that ssh and the machine say as errors, keep the last."""
        with contextlib.suppress(OSError):
            while piece := os.read(self._line.stderr.fileno(), 1 << 16):
                self._said = (self._said + piece)[-_MOST_SAID:]

    def over(self) -> bool:
        """Whether it has ended by itself."""
        return self._over.is_set()

    def _end(self, why: str, more: str = "") -> None:
        """It is over. The first one to say so gives the reason."""
        with self._ending:
            if not self._over.is_set():
                self.why, self.more = why, more
                self._over.set()

    def _work(self, loop: Callable[[], None]) -> None:
        """Do *loop* until it ends or fails."""
        try:
            loop()
        except Failed as failed:
            self._end(str(failed), failed.why)
        except EOFError:
            if not self._over.is_set():
                code, said = self._last_words()
                self._end(
                    # So ssh ends when its own questions get no answer.
                    "nothing comes from the machine any more: it may sleep"
                    if code == 255 and not said else
                    f"the line to the machine dropped: {reason(said)}")
        except OSError:
            self._end("the line to the machine takes nothing any more")
        except (ValueError, KeyError, TypeError, RecursionError):
            self._end("what the machine says makes no sense")

    @staticmethod
    def _theirs(data: bytes) -> Failed:
        """Why the machine says that it is over."""
        words = clean(data.decode("utf-8", "replace"))
        return Failed("the machine says: \"%s\"" % words.replace('"', "'"))

    def _hang_up(self, rest: float, before: bytes = b"") -> None:
        """Say why it is over, after what still has to go out *before* that,
        if the machine takes it in *rest* seconds. Then end ssh."""
        if self._line is None:
            return
        if self._send is not None:
            # Whoever is in the middle of a frame may be stuck there.
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                self._send.raw(before + frame(
                    OVER, self.why.encode("utf-8", "replace")), rest)
                self._line.wait(3)  # it says goodbye to the client
        stop(self._line)

    def _close_pipes(self) -> None:
        """Once nobody reads or writes there any more."""
        if self._line is not None:
            for pipe in (self._line.stdin, self._line.stdout,
                         self._line.stderr):
                pipe.close()


def lima_config(name: str) -> Path:
    """What Lima wrote for ssh about its machine *name*: the port, the user
    and the key to sign in with."""
    home = os.environ.get("LIMA_HOME") or os.path.expanduser("~/.lima")
    path = Path(home) / name / "ssh.config"
    if not path.is_file():
        raise Failed(f"Lima has no machine called {name} here: there is no "
                     f"{path}")
    return path
