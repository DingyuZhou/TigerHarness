"""What tools a guarded drive is offered, looked at before it starts.

A drive's ``--settings`` denies it the tools that reach past it
(:data:`~tigerharness.guard_check.DRIVE_DENY`). Two things can undo that
without a word:

- **a new tool**: Claude Code adds tools between versions, and the deny
  names only those known when it was written (attack 1 on drive-box A1
  found five that reach the account, offered until they were denied);
- **a dropped** ``--settings``: one key of a type Claude Code does not
  take drops the whole JSON, its hooks and its deny with it (measured
  with ``disableClaudeAiConnectors: "yes"``, the same attack).

So before ``drive-timer run`` starts a drive, :func:`check` starts the
drive's own command once more, reads the tools it is offered from the
first ``system``/``init`` line of ``--output-format stream-json``, and
ends it. The drive starts only when that worked, a start hook proved
the ``--settings`` took effect, no tool of the deny list is offered,
every tool the drives need is (:data:`NEEDED`), and every tool offered
is on the reviewed list (:data:`~tigerharness.guard_check.DRIVE_TOOLS`);
otherwise ``drive-timer run`` exits 77 as for any guard problem, and the
Operator is told what is wrong, once a day.

**A new tool is turned off, not a stop.** Claude Code adds tools by
itself (it updates itself, and a switch on Anthropic's side can add one
with no update), and a stop for every drive would last until a reviewed
list lands, which no drive could build or approve. So when a look's only
finding is tools nobody has reviewed, each with a name of the shape of
Claude Code's own (:func:`_plain`) and no more than :data:`OFF_MAX`,
their exact names go into the drive's ``permissions.deny`` and the
command is looked at again: the drive starts on exactly that command
(:attr:`Verdict.argv`, the second look's ``--settings`` minus its two
hooks) when the second look finds nothing at all. Anything it finds is
a stop: a name it was to turn off still offered
(``tools-still-offered``), or any other tool nobody reviewed; there is
no third look. A deny rule reads ``*`` and ``(`` as a pattern or a
specifier, so only plain names are turned off; any other (an MCP
server's, a plugin's) should not be offered at all under
``--strict-mcp-config``, and stops. Measured on 2.1.346: with
``NotebookEdit`` taken off a test copy of the reviewed list, the first
look found it, and a deny rule naming it took it out of the tools
offered, nothing else (4 of 4); the second look took 0.55-0.68 s.
``drive-timer run`` records what it turned off, and the team hears of
each tool once (:func:`tigerharness.drive_feed.tools_turned_off`).

The look makes no model call. Measured on 2.1.346 (a local listener as
the API address, recording method, path and time only): the init line
comes before any request, which leaves ~0.1 s after it; the probe's
``--settings`` adds a ``UserPromptSubmit`` hook that exits 2, which
blocks the prompt, so no request came even 3 s after init, and claude
ended by itself (3 of 3); with that hook, ``SIGTERM`` at init sent none
either (3 of 3). Without the hook, ``SIGTERM`` at init let one out (1 of
3), and ``SIGKILL`` at init none (3 of 3). So the look ends claude with
``SIGTERM`` only when its start hook ran, which proves the settings, the
prompt's hook among them, took effect: then Claude Code ends its own
hooks and removes its session record (``SIGKILL`` left one in
``~/.claude/sessions`` per look: Sakuragi, attack 1, L1), and ``SIGKILL``
follows after :data:`STOP_GRACE_S` if it is still there. In every other
case it gets ``SIGKILL`` at once. ``--max-turns 0`` does not stop the
request. The look takes about 0.6 s, most of it claude ending.
``--no-session-persistence`` keeps it out of the session list: no
transcript is written.

How the probe differs from the drive, and why each is safe:

- The flags :data:`PROBE_FLAGS` go at the end: the last
  ``--output-format`` wins over the drive's ``json`` (measured). A
  command with a ``--`` word is refused (the flags would be read as the
  prompt), and so is one whose first words are not the guard's
  ``--settings``.
- Its ``--settings`` is the drive's, with two hooks added: a
  ``SessionStart`` hook that writes a marker file (measured: it runs, and
  the file is there, before init), and the ``UserPromptSubmit`` stop. It
  holds every key of the drive's, values untouched, so a key Claude Code
  refuses drops the probe's JSON too: no marker (measured: the marker
  missing, and 25 tools offered, the denied ones among them).
- Standard input is ``/dev/null``, as under systemd (an open pipe makes
  ``claude -p`` wait ~3 s for input).
- It runs in its own process group, ended as said above, and killed
  whole when anything goes wrong; the kernel kills it if ``drive-timer
  run`` dies first (the same ``preexec_fn`` as the drive's). Hooks Claude
  Code started are in groups of their own: a ``SIGTERM`` ends them, and a
  team's ``SessionStart`` hook outlives a ``SIGKILL``, as it outlives a
  drive that crashed. The board watch exits at once in a drive.
- The ``SessionStart`` hooks of the team's, the user's and the drive's
  settings run in each look, and with ``SIGTERM`` the ``SessionEnd``
  ones too, as in a drive: a look runs before every drive, and the report
  looks again after each refused one, so a hook that says something
  (a "session ended" note) says it that much more often.

A command whose program is named ``true`` and that has no other word is
not looked at: it offers no tools, and the team's health check runs
``drive-timer run -- true`` to see the wrapper work. The command is the
drive unit's, and whoever can write that file chooses the program anyway.

Each look's own session leaves an empty folder in Claude Code's
``session-env`` (measured: one per ``claude -p``, persistence off too).
The look removes it once claude has ended: the one named by the
``session_id`` of its own init line, and only when empty. A look that
had to be killed also leaves its session record in ``sessions``
(``<pid>.json`` and ``<pid>.<64 hex>.key``, measured): those go too,
named by the look's own process id while it is not yet reaped, so no
other process can have that id (Sakuragi, attack 1 on this change, L3).

A stop holds every drive, the approvals of the develop flow among them,
so the fix happens in a session the Operator opens: the note says what
to ask for there.

What it does not see: a tool Claude Code offers later in a session than
its start, an input of a reviewed tool that its review missed or that a
later Claude Code adds under the same name (the review missed Monitor's
``ws``, which the web check refuses), and what a drive's shell can start
itself (a ``claude`` of its own, without any of this). It reads what the
drive would be offered; the drive box is what keeps a drive in.
"""

from __future__ import annotations

import json
import logging
import os
import selectors
import shlex
import shutil
import signal
import stat
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Callable, Mapping

from .guard_check import DRIVE_DENY, DRIVE_TOOLS, Problem

log = logging.getLogger("tigerharness.tool_check")

#: Added at the end of the drive's command: what makes claude print its
#: start line (``--verbose`` is required with ``-p``), and no transcript.
PROBE_FLAGS = ("--output-format", "stream-json", "--verbose",
               "--no-session-persistence")
#: How long ``drive-timer run`` waits for the start line. Claude Code
#: waits for the team's ``SessionStart`` hooks before it, and a hook may
#: take up to its timeout (60 s by default), as it would in the drive.
DEADLINE_S = 90.0
#: The most output read before the start line (the line lists every
#: skill, agent and command, ~20 KiB on this team).
READ_MAX = 8 * 1024 * 1024
#: How long claude is given to end after ``SIGTERM``: ~0.5 s, and ~2 s
#: with a ``SessionEnd`` hook slower than the ~1.5 s Claude Code gives its
#: hooks (attack 2, L1).
STOP_GRACE_S = 4.0
#: How long a killed probe is waited for.
STOP_WAIT_S = 5.0
#: The most entries of Claude Code's ``sessions`` folder looked at for a
#: killed look's record.
SESSIONS_SCAN_MAX = 10_000
#: The program of the health check's command (module docstring).
NO_TOOLS = "true"
#: The longest tool name said in a note to the Operator.
NAME_MAX = 40
#: Keys of what this check finds (:attr:`Problem.key`).
KEYS = frozenset({"tools-command", "tools-probe", "tools-settings",
                  "tools-denied", "tools-unreviewed", "tools-missing",
                  "tools-still-offered"})
#: The tools the drives need, each as the names it may have (one of them
#: must be offered): the shell (the journal's commands), the file tools
#: (notes, ``progress.md``), ``Skill`` (the journal's own steps are a
#: skill) and the helper tool (reviews, the web reader; ``Task`` in the
#: tool list, ``Agent`` to the model). Without this, a rename would take
#: one away and a drive could skip a step rather than fail. The web tools
#: are not here: a drive works without them, and 2.1.346 offers
#: ``WebFetch`` to some commands only.
NEEDED = (("Bash",), ("Read",), ("Edit",), ("Write",), ("Skill",),
          ("Task", "Agent"))
#: The most new tools one drive turns off; more at once is a stop.
OFF_MAX = 10
#: What to do about a tool nobody reviewed that was not turned off.
REVIEW = ("drives stay off until it is reviewed. In a session of your own, "
          "ask a teammate: \"review the tools the drive check stopped on, "
          "and land that change\" (the log names each one)")
#: What to do about a tool a drive's deny did not turn off.
STILL = ("drives stay off until it is reviewed, since the deny that turns a "
         "new tool off did not. In a session of your own, ask a teammate: "
         "\"Claude Code offers drives a tool their settings deny: review it, "
         "and land that change\"")
#: What to do about a tool the drives need that is gone.
GONE = ("drives stay off until tigerharness is changed to match. In a "
        "session of your own, ask a teammate: \"the drive check says a tool "
        "the drives need is gone: find out what Claude Code changed, and "
        "land the fix\"")
#: When this Claude Code does not do what the drive's settings ask.
REPAIR = ("a Claude Code update may have changed what it takes; drives "
          "stay off until tigerharness is changed to match, or that update "
          "is undone")

Setup = Callable[[], None]
#: A look's rules (:func:`judge`'s *deny* and *reviewed*), None for either
#: being a drive's.
Rules = tuple["tuple[str, ...] | None", "Mapping[str, str] | None"]


@dataclass(frozen=True)
class Verdict:
    """What :func:`check` decided. No *problems*: start *argv*, the
    drive's command with the tools in *off* denied (none: as it was
    given). Otherwise the drive does not start."""

    argv: list[str]
    problems: list[Problem] = field(default_factory=list)
    off: tuple[str, ...] = ()


class CannotStart(Exception):
    """The drive's program cannot be started at all (*cause*): the drive
    is refused as its own start would be (127 or 126), not as a guard
    problem."""

    def __init__(self, cause: OSError | subprocess.SubprocessError):
        super().__init__(str(cause))
        self.cause = cause


def offers_no_tools(argv: list[str]) -> bool:
    """Whether *argv*, a drive's command before the guard is added, is
    the health check's (:data:`NO_TOOLS` and nothing else)."""
    return len(argv) == 1 and os.path.basename(argv[0]) == NO_TOOLS


def check(argv: list[str], env: Mapping[str, str], *,
          setup: Setup | None = None, deadline: float = DEADLINE_S,
          total: float | None = None, deny: tuple[str, ...] | None = None,
          reviewed: Mapping[str, str] | None = None) -> Verdict:
    """Whether, and on what command, the drive's guarded command *argv*
    (:func:`~tigerharness.guard_check.guarded_argv`) may start, as looked
    at by starting it as a probe (module docstring), once, or twice when
    new tools are turned off, each look within *deadline* seconds and,
    with *total*, the second within what is left of that many, with the
    environment *env* the drive gets and *setup* as its ``preexec_fn``.
    Raises :class:`CannotStart` when the program cannot be started at
    all; any other failure is a problem itself. *deny* and *reviewed* are
    the rules a tool offered is judged by (:func:`judge`): a drive's when
    not given (read when called, so a script that swaps this module's
    :data:`DRIVE_TOOLS` still reaches the look), or a worker's, which
    denies more (:mod:`tigerharness.worker`)."""
    refused = _refused(argv)
    if refused:
        return Verdict(argv, [refused])
    begun = time.monotonic()
    rules = None if deny is None and reviewed is None else (deny, reviewed)
    found, new, offered = _look_once(argv, env, setup, deadline, (), rules)
    off = () if found else turn_off(new)
    if not off:
        if new:
            found.append(_unreviewed(new, "" if found else (
                f"; more than {OFF_MAX} new at once are not turned off"
                if len(new) > OFF_MAX else
                "; only a tool named as Claude Code names its own is "
                "turned off")))
        return Verdict(argv, found)
    try:
        drive = denying(argv, off)
    except ValueError as exc:
        log.warning("tool check: %s", exc)
        return Verdict(argv, [failed("the drive's --settings could not be "
                                     "read")])
    if total is not None:
        deadline = min(deadline, max(total - (time.monotonic() - begun), 0.0))
    found, new, again = _look_once(drive, env, setup, deadline, off, rules)
    if new:
        found.append(_unreviewed(new, "; it was offered once the others "
                                      "were turned off"))
    lost = [t for t in offered if again and t not in again and t not in off]
    if lost:  # an old name a deny rule also reads as this one (attack 1, N2)
        log.warning("tool check: the second look, with %s turned off, was "
                    "not offered %s", _logged(list(off)), _logged(lost))
    return Verdict(drive, found, off)


def turn_off(new: list[str]) -> tuple[str, ...]:
    """The tools of *new*, offered but not reviewed, that a drive turns off
    rather than stop: all of them when each has a built-in name
    (:func:`_plain`) and there are no more than :data:`OFF_MAX`; else
    none."""
    if len(new) > OFF_MAX or not all(_plain(name) for name in new):
        return ()
    return tuple(new)


def denying(argv: list[str], names: tuple[str, ...]) -> list[str]:
    """*argv* with *names* added to its ``--settings``'s
    ``permissions.deny``, nothing else changed. Raises ValueError when
    that is not a JSON object with such a list."""
    settings = json.loads(argv[2])
    permissions = settings.get("permissions") if isinstance(settings, dict) else None
    deny = permissions.get("deny") if isinstance(permissions, dict) else None
    if not isinstance(deny, list):
        raise ValueError("the drive's --settings has no permissions.deny list")
    deny.extend(names)
    return [argv[0], argv[1], json.dumps(settings), *argv[3:]]


def _look_once(argv: list[str], env: Mapping[str, str], setup: Setup | None,
               deadline: float, off: tuple[str, ...] = (),
               rules: Rules | None = None,
               ) -> tuple[list[Problem], list[str], list[str]]:
    """One look at *argv* (:func:`_look`): what stops the drive, the
    tools offered that nobody reviewed, apart, and every tool offered
    (none when the look failed)."""
    try:
        folder = Path(tempfile.mkdtemp(prefix="tigerharness-tools-"))
    except OSError as exc:
        return [failed(f"no folder could be made for its marker "
                       f"({type(exc).__name__})")], [], []
    try:
        return _look(argv, env, folder / "started", setup, deadline, off,
                     rules)
    except CannotStart:
        raise
    except Exception as exc:  # proves nothing, so no drive on its word
        log.warning("tool check failed: %s: %s", type(exc).__name__, exc)
        return [failed(f"it raised {type(exc).__name__}")], [], []
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _refused(argv: list[str]) -> Problem | None:
    """Why *argv* cannot be looked at, if it cannot."""
    if "--" in argv[1:]:
        return Problem("tools-command", "the drive's command has a `--` "
                       "word, after which the look at the tools it is "
                       "offered cannot add its flags",
                       "take the `--` out of the drive's ExecStart")
    if argv[1:2] != ["--settings"] or len(argv) < 3:
        return failed("the drive's command does not start with the guard's "
                       "--settings")
    return None


def probe_argv(argv: list[str], marker: Path) -> list[str]:
    """The probe's command: *argv* with the two hooks added to its
    ``--settings`` (module docstring) and :data:`PROBE_FLAGS` at the end.
    Raises ValueError when that ``--settings`` is not a JSON object whose
    ``hooks`` is one."""
    settings = json.loads(argv[2])
    hooks = settings.get("hooks") if isinstance(settings, dict) else None
    if not isinstance(hooks, dict):
        raise ValueError("the drive's --settings has no hooks object")
    for event, command in (("SessionStart", f": > {shlex.quote(str(marker))}"),
                           ("UserPromptSubmit", "exit 2")):
        entries = hooks.setdefault(event, [])
        if not isinstance(entries, list):
            raise ValueError(f"the drive's {event} hooks are not a list")
        entries.append({"hooks": [{"type": "command", "command": command}]})
    return [argv[0], argv[1], json.dumps(settings), *argv[3:], *PROBE_FLAGS]


def _look(argv: list[str], env: Mapping[str, str], marker: Path,
          setup: Setup | None, deadline: float, off: tuple[str, ...],
          rules: Rules | None = None,
          ) -> tuple[list[Problem], list[str], list[str]]:
    try:
        words = probe_argv(argv, marker)
    except ValueError as exc:
        log.warning("tool check: %s", exc)
        return [failed("the drive's --settings could not be read")], [], []
    # SIGCHLD ignored by whoever started this process would have the
    # kernel reap the probe unseen, and free its id while it is killed.
    chld = signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    try:
        with tempfile.TemporaryFile() as err:
            try:
                proc = subprocess.Popen(
                    words, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=err, env=dict(env), close_fds=True,
                    start_new_session=True, preexec_fn=setup)
            except (OSError, subprocess.SubprocessError) as exc:
                raise CannotStart(exc) from exc
            init: dict | None = None
            try:
                init, why = _read_init(proc, deadline)
            finally:
                started = init is not None and _is_file(marker)
                _stop(proc, gently=started,
                      killed=lambda pid: _forget_record(pid, env))
                if init is not None:
                    _forget(init.get("session_id"), env)
            if why:
                log.warning("tool check: %s; claude exited %s; it said: %s",
                            why, proc.returncode, json.dumps(_tail(err)))
                return [failed(why)], [], []
    finally:
        signal.signal(signal.SIGCHLD, chld)
    # A drive's look calls judge as it always has (scripts wrap it).
    found, new = (judge(init, started, off) if rules is None else
                  judge(init, started, off, deny=rules[0], reviewed=rules[1]))
    tools = init.get("tools") if isinstance(init, dict) else None
    offered = tools if isinstance(tools, list) else []
    return found, new, [t for t in offered if isinstance(t, str)]


def _forget(session: object, env: Mapping[str, str]) -> None:
    """Remove the empty folder Claude Code made in its ``session-env``
    for the look's own *session* (the ``session_id`` of its init line),
    in the config folder of the look's environment *env*. Only a name of
    a session id's shape, and only an empty folder: anything else is
    left, and logged."""
    if not _is_session_id(session):
        log.info("tool check: no session id to clean up after")
        return
    try:
        os.rmdir(os.path.join(_config(env), "session-env", str(session)))
    except FileNotFoundError:
        pass
    except OSError as exc:
        log.info("tool check: left the look's session-env folder %s: %s",
                 session, exc.strerror)


def _config(env: Mapping[str, str]) -> str:
    """Claude Code's config folder in the environment *env*."""
    return env.get("CLAUDE_CONFIG_DIR") or os.path.join(
        env.get("HOME") or os.path.expanduser("~"), ".claude")


def _forget_record(pid: int, env: Mapping[str, str]) -> None:
    """Remove the session record a killed look left in Claude Code's
    ``sessions`` folder: ``<pid>.json`` and ``<pid>.<64 hex>.key``,
    regular files only. *pid* is the look's own, ended but not reaped,
    so no other process has it; whatever else is there stays. Looks at
    no more than :data:`SESSIONS_SCAN_MAX` entries. That holds only while
    every Claude Code that writes this folder runs in the check's own pid
    namespace: a drive boxed with pids of its own (``PrivatePIDs=``) that
    shares the folder could have the same number."""
    record = f"{pid}.json"
    try:
        folder = os.open(os.path.join(_config(env), "sessions"),
                         os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                         | os.O_CLOEXEC)
    except OSError:
        return  # no folder, nothing left in it
    try:
        with os.scandir(folder) as entries:
            for seen, entry in enumerate(entries):
                if seen >= SESSIONS_SCAN_MAX:
                    log.info("tool check: stopped looking for the killed "
                             "look's session record after %d entries", seen)
                    break
                if ((entry.name == record or _is_key(entry.name, pid))
                        and entry.is_file(follow_symlinks=False)):
                    os.unlink(entry.name, dir_fd=folder)
    except OSError as exc:
        log.info("tool check: left the killed look's session record: %s",
                 exc.strerror)
    finally:
        os.close(folder)


def _is_key(name: str, pid: int) -> bool:
    """Whether *name* is ``<pid>.<64 lower-case hex>.key``."""
    lead, dot, rest = name.partition(".")
    digest, dot2, tail = rest.partition(".")
    return (lead == str(pid) and dot == dot2 == "." and tail == "key"
            and len(digest) == 64
            and all(c in "0123456789abcdef" for c in digest))


def _is_session_id(text: object) -> bool:
    """Whether *text* has the shape of a session id: a UUID, lower-case
    hex in groups of 8, 4, 4, 4 and 12."""
    if not isinstance(text, str):
        return False
    groups = text.split("-")
    return ([len(g) for g in groups] == [8, 4, 4, 4, 12]
            and all(c in "0123456789abcdef" for c in "".join(groups)))


def _read_init(proc: "subprocess.Popen[bytes]",
               deadline: float) -> tuple[dict | None, str]:
    """The start line *proc* printed, or (None, why there is none). Reads
    at most :data:`READ_MAX` bytes and waits at most *deadline* seconds;
    a line that is not JSON is skipped."""
    assert proc.stdout is not None
    fd = proc.stdout.fileno()
    end = time.monotonic() + deadline
    pending, total = bytearray(), 0
    with selectors.DefaultSelector() as selector:
        selector.register(fd, selectors.EVENT_READ)
        while True:
            left = end - time.monotonic()
            if left <= 0:
                return None, (f"claude printed no start line within "
                              f"{deadline:g} s")
            if not selector.select(left):
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                return None, "claude ended before its start line"
            total += len(chunk)
            if total > READ_MAX:
                return None, (f"claude printed more than "
                              f"{READ_MAX // 2**20} MiB before its start line")
            first, *rest = chunk.split(b"\n")
            pending += first
            for part in rest:
                line, pending = bytes(pending), bytearray(part)
                event = _event(line)
                if event is not None:
                    return event, ""


def _event(line: bytes) -> dict | None:
    """*line* if it is the start line."""
    try:
        event = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if (isinstance(event, dict) and event.get("type") == "system"
            and event.get("subtype") == "init"):
        return event
    return None


def _stop(proc: "subprocess.Popen[bytes]", *, gently: bool,
          killed: Callable[[int], None] | None = None) -> None:
    """End *proc*'s process group and reap it: *gently*, ``SIGTERM`` and
    up to :data:`STOP_GRACE_S` to end, then ``SIGKILL``; otherwise
    ``SIGKILL`` at once (module docstring). *proc* is never reaped before
    the last signal, so its id still names its group, not somebody
    else's. When ``SIGKILL`` ended it, *killed* gets its id once it has
    ended, before it is reaped."""
    by_itself = False
    try:
        if gently:
            _signal_group(proc.pid, signal.SIGTERM)
            end = time.monotonic() + STOP_GRACE_S
            while not _ended(proc.pid) and time.monotonic() < end:
                time.sleep(0.02)
            by_itself = _ended(proc.pid)
    finally:  # whatever cut the wait short
        _signal_group(proc.pid, signal.SIGKILL)
    if killed is not None and not by_itself:
        end = time.monotonic() + STOP_WAIT_S
        while not _ended(proc.pid) and time.monotonic() < end:
            time.sleep(0.02)
        if _ended(proc.pid):
            killed(proc.pid)
    try:
        proc.wait(timeout=STOP_WAIT_S)
    except subprocess.TimeoutExpired:
        log.warning("tool check: claude (pid %d) did not end after SIGKILL",
                    proc.pid)
    assert proc.stdout is not None
    proc.stdout.close()


def _signal_group(group: int, signo: int) -> None:
    try:
        os.killpg(group, signo)
    except ProcessLookupError:  # every process of the group has ended
        pass


def _ended(pid: int) -> bool:
    """Whether the child *pid* has ended, leaving it to be reaped."""
    return os.waitid(os.P_PID, pid,
                     os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None


def _tail(err: IO[bytes]) -> str:
    """The last KiB claude wrote to its standard error, for the log."""
    try:
        size = err.seek(0, os.SEEK_END)
        err.seek(max(size - 1024, 0))
        return err.read().decode("utf-8", "replace")
    except OSError as exc:
        return f"(unreadable: {type(exc).__name__})"


def _is_file(path: Path) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def judge(init: dict | None, started: bool, off: tuple[str, ...] = (),
          deny: tuple[str, ...] | None = None,
          reviewed: Mapping[str, str] | None = None,
          ) -> tuple[list[Problem], list[str]]:
    """What the start line *init* says is wrong, *started* telling whether
    the probe's start hook ran, *off* the tools the command was to turn
    off (module docstring); and apart, the tools offered that nobody has
    reviewed (:func:`check` decides what they mean). A tool *deny* names
    (:func:`denies`) offered is a problem; one neither it nor *reviewed*
    names is not reviewed. Either, not given, is a drive's, read when
    called."""
    deny = DRIVE_DENY if deny is None else deny
    reviewed = DRIVE_TOOLS if reviewed is None else reviewed
    tools = init.get("tools") if isinstance(init, dict) else None
    if not (isinstance(tools, list) and all(isinstance(t, str) for t in tools)):
        return [failed("claude's start line has no list of tool names")], []
    found = []
    if not started:
        found.append(Problem(
            "tools-settings", "a drive's --settings did not take effect (its "
            "start hook did not run), so its guard and its denied tools would "
            "be missing too", REPAIR))
    tools = list(dict.fromkeys(tools))
    denied = [t for t in tools if denies(t, deny)]
    if denied:
        found.append(Problem(
            "tools-denied", f"a drive would be offered {_said(denied)}, which "
            f"its --settings denies", REPAIR))
    still = [t for t in tools if t in off]
    if still:
        found.append(Problem(
            "tools-still-offered", f"a drive would still be offered "
            f"{_said(still)} with its --settings denying it, so a new tool "
            f"cannot be turned off", STILL))
    missing = [names[0] for names in NEEDED if not set(names) & set(tools)]
    if missing:
        found.append(Problem(
            "tools-missing", f"a drive would not be offered "
            f"{', '.join(missing)}, which the drives need (Claude Code may "
            f"have renamed it or dropped it)", GONE))
    unreviewed = [t for t in tools if t not in reviewed
                  and not denies(t, deny) and t not in off]
    if found or unreviewed:
        log.warning("tool check: offered %s, denied %s, not reviewed %s, "
                    "still offered %s, missing %s", len(tools),
                    _logged(denied), _logged(unreviewed), _logged(still),
                    _logged(missing))
    return found, unreviewed


def _unreviewed(names: list[str], why: str) -> Problem:
    """The stop for tools *names* nobody has reviewed, not turned off
    (*why*: a fixed clause, or empty)."""
    return Problem(
        "tools-unreviewed", f"a drive would be offered {_said(names)}, which "
        f"nobody has reviewed (Claude Code may have added it, in an update "
        f"or by a switch on Anthropic's side){why}", REVIEW)


def denies(tool: str, deny: tuple[str, ...] | None = None) -> bool:
    """Whether *deny* (:data:`~tigerharness.guard_check.DRIVE_DENY` unless
    given, read when called) names *tool*: exactly, or by a prefix ending
    in ``*``."""
    return any(tool.startswith(rule[:-1]) if rule.endswith("*") else tool == rule
               for rule in (DRIVE_DENY if deny is None else deny))


def _plain(name: str) -> bool:
    """Whether *name* has the shape of Claude Code's own tools' names
    (``WebFetch``): only such a name is said to the Operator. Any other
    may come from a file a session wrote (an MCP server's, a plugin's)."""
    return (0 < len(name) <= NAME_MAX and name.isascii() and name.isalpha()
            and name[0].isupper())


def _said(names: list[str]) -> str:
    plain = [n for n in names if _plain(n)]
    others = len(names) - len(plain)
    if others:
        plain.append(f"{others} other tool(s) (names in the log)")
    return ", ".join(plain)


def _logged(names: list[str]) -> str:
    """*names* for a log line: quoted, so none can end the line, and
    bounded."""
    return json.dumps([n[:100] for n in names[:50]]) + (
        f" and {len(names) - 50} more" if len(names) > 50 else "")


def failed(why: str) -> Problem:
    """The problem of a look that failed, *why* in fixed words."""
    return Problem("tools-probe", f"the look at the tools a drive is offered "
                   f"failed: {why}", "the log shows what claude said; a drive "
                   "starts once the look works")
