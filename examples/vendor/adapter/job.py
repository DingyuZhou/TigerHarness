"""One unattended job (``command``), what stops one from starting (``ready``),
and what its output says (``ended``, ``events``)."""
# no logger: it reads what it is given; the drive timer logs what it does.
from __future__ import annotations

import json
import shutil
import signal
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from tigerharness.vendors.answers import (
    DONE, FAILED, OUT_OF_PLAN, STOPPED, Command, Ended, Event, Job, Problem,
)
from tigerharness.vendors.guard import LOADER_ENV, SHELL_ENV

from . import guard, setup

#: Variables that could run something before the guard, or in its place: the
#: shell's, the loader's, and (add your tool's own) Python's.
UNSAFE_ENV = SHELL_ENV | LOADER_ENV | {"PYTHONPATH", "PYTHONSTARTUP"}


def program() -> Path | None:
    """The program a new unit starts: a full path, since a unit has another
    PATH than your shell."""
    found = shutil.which("acme")
    return Path(found) if found else None


def words(job: Job) -> list[str]:
    """The command as a unit file holds it, without the guard: a unit that an
    older version wrote must still start. Acme has no limit on turns or money,
    and no name for a run, so those fields of the job go unused."""
    model = ["--model", job.model] if job.model else []
    return [job.program, "run", *model, job.prompt]


def read(words: Sequence[str]) -> tuple[dict[str, str], list[str]]:
    """The way back, so that a reinstall keeps the settings: the values found,
    by the name of :class:`Job`'s field, and the words that :func:`words`
    never writes (somebody's own edit)."""
    options = list(words[2:-1])
    if options[:1] == ["--model"] and len(options) > 1:
        return {"model": options[1]}, options[2:]
    return {}, options


def start(team: Path, words: Sequence[str],
          env: Mapping[str, str]) -> Command:
    """What really runs: *words* with the guard on, and *env* without what
    could switch it off. (``PYTHONPATH`` cannot, here: ``-I`` ignores it. It
    goes all the same, since nothing in a job needs it.)"""
    dropped = {name: "it could run something before the guard"
               for name in env if name in UNSAFE_ENV}
    return Command([*words[:2], "--hook", guard.command(), *words[2:]],
                   {k: v for k, v in env.items() if k not in dropped},
                   dropped)


def guard_lacks(team: Path, path: str) -> list[str]:
    """The programs the guard's hook needs and a unit would not find on
    *path*. Ours is started by the full path of this very Python."""
    return [] if Path(sys.executable).exists() else [sys.executable]


def ready(team: Path, words: Sequence[str]) -> list[Problem]:
    """Why a job must not start now: whatever would keep the guard from
    running. Look at files and words only; it is asked before every job.
    *words* is empty when only the files are asked about."""
    found = []
    if "--no-hooks" in words:
        found.append(Problem("no-hooks", "the command has --no-hooks, which "
                             "turns the guard off", "take --no-hooks out"))
    hooks = team / setup.HOOKS
    try:
        # Acme runs these as well. Each is a command outside the guard, and
        # a misled job may have written it.
        found += [Problem("other-hook", f"{hooks} runs a hook that is not "
                          f"the guard: {command}", f"take it out of {hooks}")
                  for command in setup.read(hooks)["before_tool"]
                  if command != guard.command()]
    except FileNotFoundError:
        pass  # a job brings its own hook
    except (OSError, ValueError, KeyError, TypeError):
        found.append(Problem("hooks-file", f"{hooks} cannot be read",
                             f"mend {hooks}, or delete it and run "
                             f"`tigerharness init --refresh`"))
    return found


def _lines(output: bytes) -> list[dict[str, str]]:
    """The JSON objects in *output*. It can be cut anywhere, and a job may
    print other things: what does not parse is passed over."""
    found = []
    for line in output.splitlines():
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict):
            found.append(data)
    return found


def events(output: bytes) -> list[Event]:
    """For a person who follows the job. ``end`` is the closing summary, which
    the team's Slack channel gets."""
    return [Event("end", str(x.get("text", ""))) if x.get("event") == "end"
            else Event("tool", str(x.get("tool", "")))
            for x in _lines(output) if x.get("event") in ("end", "tool")]


def ended(output: bytes, code: int) -> Ended:
    """How the job ended. *code* is negative for a signal, and *output* may be
    empty: then only the code can tell. A tool that exits 0 whatever happened
    says how it went in its output: read it there."""
    last = next((x for x in reversed(_lines(output))
                 if x.get("event") == "end"), {})
    how = (OUT_OF_PLAN if last.get("how") == "quota" else
           DONE if code == 0 else
           STOPPED if code in (-signal.SIGTERM, 128 + signal.SIGTERM) else
           FAILED)
    return Ended(how, str(last.get("text", "")))
