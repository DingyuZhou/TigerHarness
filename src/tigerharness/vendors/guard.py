"""The guard's hook for a vendor whose tool does not speak the guard's words
(ADR 0019, section 3): one runner, for every adapter with a translator.

The rules are ``hard_limits.py``'s, and an adapter's :class:`.answers.Guard`
translates. This file puts the two together (:func:`judged`) so that whatever
goes wrong is a "no": a call that cannot be read, a bug, no memory, a judgment
that takes too long. What it cannot turn into a "no" is its own end from
outside (killed, or Python that does not start): the adapter's hook command
has to do that, where the vendor's tool lets the call run.

It also leaves a mark for each session it looked at (:func:`note_seen`), which
is how a claim can tell that the hook ran there (``guard_seen``). Any session
of this user can write such a mark: it shows a hook that was skipped, not one
that somebody took out on purpose.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from tigerharness import drive_slots, hard_limits

from .answers import Guard, HookAnswer

log = logging.getLogger("tigerharness.vendors.guard")

#: How long a judgment may take, in seconds, before it is a "no". The
#: vendor's own time limit for a hook has to be longer: past that one many
#: tools run the call.
BUDGET_S = 10.0

#: How long a session's mark stays after it was made; the next call of a
#: session that still runs makes it again.
MARKS_DAYS = 7.0
_SESSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")


#: glibc's ``UNSECURE_ENVVARS`` (``sysdeps/generic/unsecvars.h``): what its
#: loader drops for a setuid program, read with ``strings`` from glibc
#: 2.44's ``ld-linux-aarch64.so.1`` (attack-A round 3). ``LD_PRELOAD``,
#: ``LD_AUDIT`` and ``LD_LIBRARY_PATH`` load code into every process a hook
#: starts, before the hook runs (``LD_PRELOAD`` measured, attack-A round 2,
#: lp1 and lp2).
LOADER_ENV = frozenset({
    "GCONV_PATH", "GETCONF_DIR", "GLIBC_TUNABLES", "HOSTALIASES", "LD_AUDIT",
    "LD_BIND_NOT", "LD_BIND_NOW", "LD_DEBUG", "LD_DEBUG_OUTPUT",
    "LD_DYNAMIC_WEAK", "LD_LIBRARY_PATH", "LD_ORIGIN_PATH", "LD_PRELOAD",
    "LD_PROFILE", "LD_PROFILE_OUTPUT", "LD_SHOW_AUXV", "LD_VERBOSE",
    "LD_WARN", "LOCALDOMAIN", "LOCPATH", "MALLOC_ARENA_MAX",
    "MALLOC_ARENA_TEST", "MALLOC_MMAP_MAX_", "MALLOC_MMAP_THRESHOLD_",
    "MALLOC_PERTURB_", "MALLOC_TOP_PAD_", "MALLOC_TRACE",
    "MALLOC_TRIM_THRESHOLD_", "NIS_PATH", "NLSPATH", "RESOLV_HOST_CONF",
    "RES_OPTIONS", "TMPDIR", "TZDIR",
})
#: What the shell a hook command runs in (``/bin/sh -c``; bash here) reads
#: from its environment before it runs the command. ``SHELLOPTS=xtrace``
#: with a ``PS4`` holding ``$(...)`` runs code ahead of the guard, and
#: ``SHELLOPTS=noexec`` runs nothing and exits 0, an allow (attack-A round
#: 3, so1 and so2). ``BASH_ENV`` names a file bash (not ``sh``) runs first,
#: and ``BASH_XTRACEFD`` sends the trace ahead of the guard's answer.
#: ``""`` turns each off: measured under ``/bin/sh`` and ``bash`` (drive 2,
#: ``r4_shell``).
SHELL_ENV = frozenset({"SHELLOPTS", "BASHOPTS", "PS4", "BASH_ENV", "ENV",
                       "BASH_XTRACEFD"})


class CannotRead(ValueError):
    """A call the translator cannot turn into the guard's words, so it does
    not run. The message goes to the session: fixed words, no text of the
    call but what :func:`name` lets through."""


def name(value: object) -> str:
    """*value* when it has the shape of a tool's name, for a message."""
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}",
                                               value):
        return f"`{value}`"
    return "one with an odd name"


def text(value: object, what: str) -> str:
    """*value*, which has to be words: the guard has no objection to an
    empty path, or to a command that is no text."""
    if not isinstance(value, str) or not value.strip():
        raise CannotRead(f"{what} is missing, or is no text")
    return value


def kept(found: Sequence[dict[str, Any]], team: Path,
         *settings: str) -> Sequence[dict[str, Any]]:
    """The calls *found*, unless an edit among them changes what switches the
    guard in this team's sessions (with links followed, and in any case):
    *settings*, the files and folders that say which hooks a tool loads. A
    name alone counts wherever it is, one with a ``/`` from the team's root."""
    here = Path(os.path.realpath(team))
    names = {each for each in settings if "/" not in each}
    own = [hard_limits._folded(here / each) for each in settings
           if each not in names]
    for call in found:
        if call["tool_name"] != "Write":
            continue
        path, cwd = call["tool_input"]["file_path"], Path(call["cwd"])
        for place in hard_limits._judged_paths(path, cwd):
            place = place and hard_limits._folded(place)
            if place and (names & set(place.parts) or any(
                    hard_limits._inside(place, each) for each in own)):
                raise CannotRead(
                    "it changes a file that says which hooks and settings a "
                    "session of this team starts with: leave that to the "
                    "person who runs the team")
    return found


def refuse(guard: Guard, why: str) -> HookAnswer:
    """A "no" of the hook's own, in the vendor's words."""
    return guard.answer(HookAnswer(out=json.dumps(
        hard_limits._decision("deny", f"Hard limit: {why}."))))


def judged(guard: Guard, read: Callable[[], str | bytes],
           team: Callable[[dict[str, Any]], Path], *,
           env: Mapping[str, str] | None = None,
           budget: float = BUDGET_S) -> HookAnswer:
    """The answer to the hook call that *read* reads, in the vendor's words.
    *team* gives the team root, from the call where the tool says it there.
    Raises only when *guard* cannot even say no."""
    found_env = os.environ if env is None else env

    def work() -> HookAnswer:
        raw = json.loads(read())
        root = team(raw)
        found = guard.calls(raw)
        if not found:
            raise CannotRead("the call does nothing that can be read")
        note_seen(root, found[0].get("session_id"))
        for call in found:
            said = hard_limits.decide(call, team_root=root, home=Path.home(),
                                      env=found_env)
            if said is not None:  # a no, or an ask: one is enough
                return guard.answer(HookAnswer(out=json.dumps(said)))
        return guard.answer(HookAnswer())

    try:
        return hard_limits._within(budget, work)
    except CannotRead as exc:
        why = f"the guard cannot judge this call, so it does not run: {exc}"
    except hard_limits._TooSlow:
        why = (f"the guard took more than {budget:g} s to judge this call, so "
               f"it does not run: write it plainer, or try again")
    except BaseException as exc:
        # Its text may hold words of the call: the type alone.
        why = (f"the guard failed on this call ({type(exc).__name__}), so it "
               f"does not run")
    return refuse(guard, why)


# ------------------------------------------------- the hook was here


def marks() -> Path:
    return drive_slots._home() / ".config" / "tigerharness" / "guard-seen"


def _mark(session: object) -> Path | None:
    if not isinstance(session, str) or not _SESSION.match(session):
        return None
    return marks() / session


def note_seen(team: Path, session: object) -> None:
    """Leave the mark that the guard looked at a call of *session* in
    *team*. A mark that cannot be left stops no call: the claim will miss
    it, and says so."""
    path = _mark(session)
    if path is None:
        log.warning("guard: a session with no id that can be marked")
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError as exc:
        if seen(team, session):  # its earlier calls left it
            return
        log.warning("guard: no mark for this session in %s: %s", path.parent,
                    type(exc).__name__)
        return
    try:
        with open(fd, "w", encoding="utf-8", errors="surrogateescape") as fh:
            fh.write(os.path.realpath(team))
        _forget_old(path.parent)
    except OSError as exc:  # a full disk: the next call tries again
        log.warning("guard: the mark for this session could not be written: "
                    "%s", type(exc).__name__)
        with contextlib.suppress(OSError):
            os.unlink(path)


def _forget_old(folder: Path) -> None:
    """Each new session's mark takes the old ones out."""
    before = time.time() - MARKS_DAYS * 86_400
    for entry in os.scandir(folder):
        try:
            if entry.stat(follow_symlinks=False).st_mtime < before:
                os.unlink(entry.path)
        except OSError:  # another session's hook was faster
            continue


def seen(team: Path, session: object) -> bool:
    """Whether the guard looked at a call of *session* in *team*."""
    path = _mark(session)
    if path is None:
        return False
    try:
        with path.open(encoding="utf-8", errors="surrogateescape") as fh:
            return fh.read(8192) == os.path.realpath(team)
    except OSError:
        return False
