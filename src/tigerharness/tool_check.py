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
the ``--settings`` took effect, no tool of the deny list is offered, and
every tool offered is on the reviewed list
(:data:`~tigerharness.guard_check.DRIVE_TOOLS`); otherwise ``drive-timer
run`` exits 77 as for any guard problem, and the Operator is told what
is wrong, once a day.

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

A tool not yet reviewed stops every drive, the approvals of the develop
flow among them, so the review happens in a session the Operator opens:
the note says so.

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
#: The program of the health check's command (module docstring).
NO_TOOLS = "true"
#: The longest tool name said in a note to the Operator.
NAME_MAX = 40
#: Keys of what this check finds (:attr:`Problem.key`).
KEYS = frozenset({"tools-command", "tools-probe", "tools-settings",
                  "tools-denied", "tools-unreviewed"})
#: How a reviewed list changes (:data:`~tigerharness.guard_check.DRIVE_TOOLS`).
REVIEW = ("in a session of your own (drives stay off, reviews and "
          "approvals too), have a teammate who knows what the tool does "
          "review it and list it in tigerharness (guard_check.py: "
          "DRIVE_TOOLS if it stays on this computer, DRIVE_DENY if it "
          "reaches past the drive), then land that change through the "
          "develop flow")
#: When this Claude Code does not do what the drive's settings ask.
REPAIR = ("a Claude Code update may have changed what it takes; drives "
          "stay off until tigerharness is changed to match, or that update "
          "is undone")

Setup = Callable[[], None]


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
          setup: Setup | None = None,
          deadline: float = DEADLINE_S) -> list[Problem]:
    """What keeps the drive's guarded command *argv*
    (:func:`~tigerharness.guard_check.guarded_argv`) from starting, as
    looked at by starting it once as a probe (module docstring), with the
    environment *env* the drive gets and *setup* as its ``preexec_fn``.
    Empty: it may start. Raises :class:`CannotStart` when the program
    cannot be started at all; any other failure is a problem itself."""
    refused = _refused(argv)
    if refused:
        return [refused]
    try:
        folder = Path(tempfile.mkdtemp(prefix="tigerharness-tools-"))
    except OSError as exc:
        return [failed(f"no folder could be made for its marker "
                        f"({type(exc).__name__})")]
    try:
        return _look(argv, env, folder / "started", setup, deadline)
    except CannotStart:
        raise
    except Exception as exc:  # proves nothing, so no drive on its word
        log.warning("tool check failed: %s: %s", type(exc).__name__, exc)
        return [failed(f"it raised {type(exc).__name__}")]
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
          setup: Setup | None, deadline: float) -> list[Problem]:
    try:
        words = probe_argv(argv, marker)
    except ValueError as exc:
        log.warning("tool check: %s", exc)
        return [failed("the drive's --settings could not be read")]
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
                _stop(proc, gently=started)
            if why:
                log.warning("tool check: %s; claude exited %s; it said: %s",
                            why, proc.returncode, json.dumps(_tail(err)))
                return [failed(why)]
    finally:
        signal.signal(signal.SIGCHLD, chld)
    return judge(init, started)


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


def _stop(proc: "subprocess.Popen[bytes]", *, gently: bool) -> None:
    """End *proc*'s process group and reap it: *gently*, ``SIGTERM`` and
    up to :data:`STOP_GRACE_S` to end, then ``SIGKILL``; otherwise
    ``SIGKILL`` at once (module docstring). *proc* is never reaped before
    the last signal, so its id still names its group, not somebody
    else's."""
    try:
        if gently:
            _signal_group(proc.pid, signal.SIGTERM)
            end = time.monotonic() + STOP_GRACE_S
            while not _ended(proc.pid) and time.monotonic() < end:
                time.sleep(0.02)
    finally:  # whatever cut the wait short
        _signal_group(proc.pid, signal.SIGKILL)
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


def judge(init: dict | None, started: bool) -> list[Problem]:
    """What the start line *init* says is wrong, *started* telling whether
    the probe's start hook ran (module docstring)."""
    tools = init.get("tools") if isinstance(init, dict) else None
    if not (isinstance(tools, list) and all(isinstance(t, str) for t in tools)):
        return [failed("claude's start line has no list of tool names")]
    found = []
    if not started:
        found.append(Problem(
            "tools-settings", "a drive's --settings did not take effect (its "
            "start hook did not run), so its guard and its denied tools would "
            "be missing too", REPAIR))
    tools = list(dict.fromkeys(tools))
    denied = [t for t in tools if denies(t)]
    if denied:
        found.append(Problem(
            "tools-denied", f"a drive would be offered {_said(denied)}, which "
            f"its --settings denies", REPAIR))
    unreviewed = [t for t in tools if t not in DRIVE_TOOLS and not denies(t)]
    if unreviewed:
        found.append(Problem(
            "tools-unreviewed", f"a drive would be offered "
            f"{_said(unreviewed)}, which nobody has reviewed (a Claude Code "
            f"update may have added it)", REVIEW))
    if denied or unreviewed:
        log.warning("tool check: offered %s, denied %s, not reviewed %s",
                    len(tools), _logged(denied), _logged(unreviewed))
    return found


def denies(tool: str) -> bool:
    """Whether :data:`~tigerharness.guard_check.DRIVE_DENY` names *tool*:
    exactly, or by a prefix ending in ``*``."""
    return any(tool.startswith(rule[:-1]) if rule.endswith("*") else tool == rule
               for rule in DRIVE_DENY)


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
