"""The connectors: a company's own programs, which a test may run.

They are in a folder that the company keeps. ``connectors.toml`` there names
each one. The machine chooses among them, and among the inputs that each one
allows; it writes no word of a command. The programs themselves are trusted
once a person said yes to the folder, and what runs is a copy of just that.
"""
from __future__ import annotations

import os
import re
import signal
import stat
import subprocess
import tomllib
from pathlib import Path
from typing import NamedTuple

from .requests import CONNECTOR, FIELDS, Failed, Refused, printable
from .vm import no_stop_yet, stop

NAMES = "connectors.toml"
#: Those that the bridge runs by itself: `start` has to be there.
OWN = ("start", "stop", "filter")
#: The most the folder may hold.
MOST_FILES, MOST_BYTES = 500, 20_000_000
#: The longest a connector may take, in seconds.
LONGEST = 900
#: What a log that goes on from one program to the next may hold, in bytes.
_MOST_LOG = 1_000_000
#: The longest that a filter may take for one answer, in seconds.
LONGEST_ANSWER = 20
#: How much of its output the machine may see.
LAST_LINES, LAST_BYTES = 20, 4000

#: What the folder holds: a path in it, whether it is a program, its bytes.
Files = dict[str, tuple[bool, bytes]]


class Input(NamedTuple):
    """One input: a whole number from *low* to *high*, or one of *values*."""
    name: str
    low: int
    high: int
    values: list[str]

    def rule(self) -> str:
        """What it may be."""
        return (f"one of {', '.join(self.values)}" if self.values else
                f"a whole number from {self.low} to {self.high}")

    def word(self, given: str) -> str:
        """*given* as a word of the command, or `Refused`."""
        if self.values:
            if given in self.values:
                return given
        # 20 digits hold each number of 64 bits, and so the longest IDs.
        elif re.fullmatch(r"-?[0-9]{1,20}", given, re.ASCII) \
                and self.low <= int(given) <= self.high:
            return str(int(given))
        raise Refused(f"{self.name} must be {self.rule()}")


class Connector(NamedTuple):
    """One entry of ``connectors.toml``. A *live* one has a *port* in the
    machine, or 0 for none: then it joins the input and output of whoever
    asks. It may have an *idle* limit in place of *seconds*."""
    name: str
    about: str
    command: list[str]
    seconds: int
    output: bool
    inputs: list[Input]
    live: bool = False
    port: int = 0
    idle: int = 0

    def words(self, given: list[str]) -> list[str]:
        """The command with the inputs *given*, or `Refused`."""
        if len(given) != len(self.inputs):
            raise Refused(f"{self.name} takes "
                          + (f"{len(self.inputs)}: " + ", ".join(
                              x.name for x in self.inputs)
                             if self.inputs else "no input"))
        return [*self.command, *(
            one.word(x) for one, x in zip(self.inputs, given, strict=True))]

    def told(self) -> str:
        """For the machine: how to ask for it, and what it does."""
        # One from before may have the name of a command.
        name = f"run {self.name}" if self.name in FIELDS else self.name
        lines = [" ".join([name, *(x.name for x in self.inputs)]),
                 f"    {self.about}",
                 *(f"    {x.name}: {x.rule()}" for x in self.inputs)]
        if self.live:
            lines.append("    Opens a port in the machine, and says its "
                         "address." if self.port else
                         "    Give it your input: ... | bridge ask "
                         f"{self.name}. Its output and its exit code are "
                         "yours.")
        return "\n".join(lines)


# connectors.toml.


def _is_line(value: object, most: int) -> bool:
    return isinstance(value, str) and 0 < len(value) <= most \
        and printable(value)


def _input(given: object) -> Input:
    if not isinstance(given, dict) or not _is_line(given.get("name"), 40):
        raise ValueError("each input needs a name")
    keys, name = set(given) - {"name"}, given["name"]
    if keys == {"from", "to"}:
        low, high = given["from"], given["to"]
        if type(low) is int and type(high) is int and low <= high:
            return Input(name, low, high, [])
    elif keys == {"values"}:
        values = given["values"]
        if isinstance(values, list) and values \
                and all(_is_line(x, 200) for x in values):
            return Input(name, 0, 0, values)
    raise ValueError(f"the input {name} needs either from and to, whole "
                     "numbers, or values, a list of texts")


def _connector(name: str, given: object) -> Connector:
    if not re.fullmatch(CONNECTOR, name):
        raise ValueError("a name has small letters, digits and -, at most 40")
    if not isinstance(given, dict):
        raise ValueError("it has to be a table")
    live = given.get("live", False)
    if type(live) is not bool:
        raise ValueError("live has to be true or false")
    written = given
    given = {"live": live, "inputs": [], **(
        {"port": 0, "idle": 0} if live else {"output": False}), **given}
    keys = {"live", "about", "command", "inputs", *(
        ("port", "idle") if live else ("seconds", "output"))}
    if set(given) != keys:
        odd = ", ".join(sorted(set(given) - keys))
        raise ValueError(("a live line needs about and command, and may have "
                          "port, idle and inputs, no others" if live else
                          "it needs about, command and seconds, and may have "
                          "output and inputs, no others")
                         + (f": not {odd}" if odd else ""))
    for key, most in (("port", 65535), ("idle", LONGEST)):
        if key in written and not (
                type(given[key]) is int and 1 <= given[key] <= most):
            raise ValueError(f"{key} has to be 1 to {most}")
    given = {"seconds": 1, "output": False, "port": 0, "idle": 0, **given}
    command, seconds, inputs = (given["command"], given["seconds"],
                                given["inputs"])
    if not _is_line(given["about"], 200):
        raise ValueError("about has to be one line of at most 200 characters")
    if not isinstance(command, list) or not command or not all(
            isinstance(x, str) and x and "\0" not in x for x in command):
        raise ValueError('command has to be a list of words, such as '
                         '["./start"]')
    if type(seconds) is not int or not 1 <= seconds <= LONGEST:
        raise ValueError(f"seconds has to be 1 to {LONGEST}")
    if name == "filter" and seconds > LONGEST_ANSWER:
        raise ValueError("seconds is for one answer of it, and has to be 1 to "
                         f"{LONGEST_ANSWER}")
    if type(given["output"]) is not bool:
        raise ValueError("output has to be true or false")
    if not isinstance(inputs, list) or len(inputs) > 10:
        raise ValueError("inputs has to be a list of at most 10")
    if inputs and name in OWN:
        raise ValueError("it takes no inputs: the bridge itself runs it")
    if live and name in OWN:
        raise ValueError("it is no live line: the bridge itself runs it")
    if live and name in FIELDS:
        raise ValueError(f"bridge ask {name} is a command of the bridge: "
                         "give it another name")
    return Connector(name, given["about"], command, seconds, given["output"],
                     [_input(x) for x in inputs], live, given["port"],
                     given["idle"])


def read(files: Files) -> dict[str, Connector]:
    """The connectors that *files* name; `ValueError` says what is wrong."""
    try:
        found = tomllib.loads(files[NAMES][1].decode("utf-8"))
    except KeyError:
        raise ValueError(f"there is no {NAMES}") from None
    connectors = {}
    for name, given in found.items():
        try:
            connectors[name] = _connector(name, given)
        except ValueError as error:
            raise ValueError(f"[{name}]: {error}") from None
    if "start" not in connectors:
        raise ValueError("there is no [start], which brings the site up")
    return connectors


# The folder.


def look(folder: Path) -> Files:
    """All that is in *folder*, but for git's own part and what Finder leaves;
    `ValueError` when that is too much, or no plain files."""
    files: Files = {}
    size = 0

    def fail(error: OSError) -> None:
        raise ValueError(f"{error.filename}: {error.strerror}")
    for place, folders, names in os.walk(folder, onerror=fail):
        if place == str(folder) and ".git" in folders:
            folders.remove(".git")
        for name in sorted(names + [
                x for x in folders if os.path.islink(os.path.join(place, x))]):
            path = Path(place, name)
            short = str(path.relative_to(folder))
            if name == ".DS_Store" or short == ".git":
                continue
            try:
                facts = path.lstat()
                data = path.read_bytes() if stat.S_ISREG(facts.st_mode) \
                    and facts.st_size <= MOST_BYTES else b""
            except OSError as error:
                fail(error)
            if not stat.S_ISREG(facts.st_mode):
                raise ValueError(f"{short} is a link or no file at all. Put "
                                 "the file itself there")
            size += facts.st_size
            if len(files) == MOST_FILES or size > MOST_BYTES:
                raise ValueError(f"it holds more than {MOST_FILES} files or "
                                 f"{MOST_BYTES // 1_000_000} MB. Keep packages "
                                 "and data somewhere else")
            files[short] = (bool(facts.st_mode & 0o100), data)
    return files


def write(files: Files, folder: Path) -> None:
    """Write *files* into the new *folder*."""
    folder.mkdir(mode=0o700)
    for short, (program, data) in files.items():
        path = folder / short
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(0o700 if program else 0o600)


def changes(new: Files, old: Files) -> list[tuple[str, str]]:
    """What *new* has that *old* had not: what happened to a file, and its
    path."""
    return [("deleted" if path not in new else
             "new" if path not in old else
             "changed" if new[path][1] != old[path][1] else
             # The same bytes: a comparison of the two shows nothing.
             "may run" if new[path][0] else "may not run", path)
            for path in sorted(new.keys() | old.keys())
            if new.get(path) != old.get(path)]


# Running one.


def begin(words: list[str], folder: Path, environment: dict[str, str],
          log: Path, talks: bool = False, more: bool = False
          ) -> subprocess.Popen:
    """Start *words* in *folder*, with all it says in *log*, in a process group
    of its own. One that *talks* with the bridge has two pipes for that, and
    only its errors in the log. *more*: after what is in the log already,
    unless that is much.
    Whoever calls this in the main thread holds Ctrl-C back (`no_stop_yet`)
    until the process is noted."""
    with open(log, "ab" if more else "wb",
              opener=lambda p, f: os.open(p, f, 0o600)) as said:
        if said.tell() > _MOST_LOG:
            said.truncate(0)
        try:
            return subprocess.Popen(
                words, cwd=folder, env=environment, bufsize=0,
                stdin=subprocess.PIPE if talks else subprocess.DEVNULL,
                stdout=subprocess.PIPE if talks else said, stderr=said,
                start_new_session=True)
        except OSError as error:
            raise Failed(
                "its command does not start: the log on the Mac says why",
                f"{words[0]}: {error.strerror}"
                + (f". Make it a program: chmod +x {words[0]} in the "
                   "connectors folder" if isinstance(error, PermissionError)
                   else "")) from None


def run(words: list[str], folder: Path, environment: dict[str, str],
        log: Path, seconds: float) -> int:
    """`begin`, and wait for its exit code. `Failed` when it takes longer than
    *seconds*. What it started ends with it."""
    process = None
    try:
        with no_stop_yet():
            process = begin(words, folder, environment, log)
        return process.wait(seconds)
    except subprocess.TimeoutExpired:
        raise Failed(f"it took longer than {seconds:.0f} s, and was ended"
                     ) from None
    finally:
        if process is not None:
            stop(process, 2)


def ending(code: int) -> str:
    """How a program ended that `Popen` says ended with *code*."""
    if code >= 0:
        return f"exit code {code}"
    names = {x.value: f" ({x.name})" for x in signal.Signals}
    return f"signal {-code}{names.get(-code, '')}"


def last_lines(log: Path) -> str:
    """The end of what a connector said, for the machine."""
    with open(log, "rb") as said:
        said.seek(max(0, os.fstat(said.fileno()).st_size - LAST_BYTES))
        text = said.read(LAST_BYTES).decode("utf-8", "replace")
    return "\n".join(text.splitlines()[-LAST_LINES:])
