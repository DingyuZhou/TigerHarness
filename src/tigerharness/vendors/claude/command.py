"""Claude Code's command line for one unattended job (``command``), and
what stops one from starting (``ready``)."""
# no logger: what it calls logs, and raises to its caller.
from __future__ import annotations

import shlex
import shutil
from collections.abc import Mapping, Sequence
from pathlib import Path

from tigerharness.vendors.answers import Command, Job, Problem

from . import guard_check

#: The flags that carry a :class:`Job`'s limits, each with its field.
_FLAG_FIELDS = {"--model": "model", "--max-budget-usd": "max_budget_usd",
                "--max-turns": "max_turns"}
#: Every flag :func:`words` writes, each with one value.
_KNOWN_FLAGS = frozenset({"-p", "--permission-mode", "--output-format",
                          "--name", *_FLAG_FIELDS})

#: Its short names for a model. Every full id holds "claude".
_SHORT = frozenset({"opus", "sonnet", "haiku", "fable", "opusplan", "best"})


def takes(model: str) -> bool:
    name = model.lower().partition("[")[0]  # "opus[1m]"
    return name in _SHORT or "claude" in name


def words(job: Job) -> list[str]:
    """A drive's ``claude`` command as its unit file has it: without the
    guard, which :func:`start` puts on."""
    found = [job.program, "-p", job.prompt,
             "--permission-mode", "bypassPermissions",
             "--output-format", "json", "--name", job.name]
    for flag, name in _FLAG_FIELDS.items():
        value = getattr(job, name)
        if value:
            found += [flag, value]
    return found


def read(words: Sequence[str]) -> tuple[dict[str, str], list[str]]:
    """The other way: the value of each :data:`_FLAG_FIELDS` flag in an
    installed unit's *words*, by its field, and every word :func:`words`
    does not write. ``--flag value`` and ``--flag=value`` both count; a
    flag with no value is ignored."""
    words = list(words[1:])
    values: dict[str, str] = {}
    unknown: list[str] = []
    i = 0
    while i < len(words):
        flag, eq, value = words[i].partition("=")
        if words[i].startswith("--") and eq and flag in _KNOWN_FLAGS:
            i += 1
        elif words[i] in _KNOWN_FLAGS:
            flag, value = words[i], ""
            if i + 1 < len(words):
                value = words[i + 1]
            i += 2
        else:
            unknown.append(words[i])
            i += 1
            continue
        if flag in _FLAG_FIELDS and value:
            values[_FLAG_FIELDS[flag]] = value
    return values, unknown


def start(team: Path, words: Sequence[str],
          env: Mapping[str, str]) -> Command:
    """*words* with the guard on, and *env* without what turns every hook
    off or can run something before the guard
    (:data:`~.guard_check.HOOKS_OFF_ENV`,
    :data:`~.guard_check.START_ENV`)."""
    dropped = {}
    for name in sorted((guard_check.HOOKS_OFF_ENV | guard_check.START_ENV)
                       & set(env)):
        dropped[name] = ("it can turn every hook off"
                         if name in guard_check.HOOKS_OFF_ENV else
                         "it can run something before the guard, or glibc "
                         "keeps it from setuid programs")
    return Command(guard_check.guarded_argv(list(words)),
                   {k: v for k, v in env.items() if k not in dropped}, dropped)


def ready(team_dir: Path, words: Sequence[str]) -> list[Problem]:
    return (guard_check.check(team_dir)
            + guard_check.command_problems(list(words), team_dir))


def guard_lacks(team_dir: Path, path_env: str) -> list[str]:
    """The programs the team's registered hard-limits hooks start that
    *path_env* does not find. Empty when no guard is registered.

    A hook runs ``python3 <script>`` as shipped. One registered by the
    script's own path (``"$CLAUDE_PROJECT_DIR"/.claude/hooks/
    hard-limits.py``) runs through the script's ``#!`` line, so what must
    resolve is that line's interpreter; a script that is not executable or
    has no such line is reported itself, since the shell cannot start it
    either way."""
    from .setup import HARD_LIMITS_HOOK, _hard_limits_commands

    missing: list[str] = []
    for command in _hard_limits_commands(team_dir):
        try:
            said = shlex.split(command)
        except ValueError:
            said = command.split()
        programs = [said[0] if said else "python3"]
        if Path(programs[0]).name == HARD_LIMITS_HOOK.name:
            # Relative to the hook's working directory: the team root,
            # where the drive unit starts claude.
            script = team_dir / (programs[0]
                                 .replace("${CLAUDE_PROJECT_DIR}", str(team_dir))
                                 .replace("$CLAUDE_PROJECT_DIR", str(team_dir)))
            shebang = _shebang_programs(script)
            if shebang is None or not shutil.which(str(script)):
                missing.append(f"{script} (not an executable file with a "
                               f"#! line)")
                continue
            programs = shebang
        missing += [p for p in programs if not shutil.which(p, path=path_env)]
    return list(dict.fromkeys(missing))


def _shebang_programs(script: Path) -> list[str] | None:
    """The programs *script*'s ``#!`` line starts: its interpreter, and
    for ``/usr/bin/env [-S] NAME`` also NAME, which ``env`` looks up on
    PATH. None when the script cannot be read or its first line names no
    interpreter."""
    try:
        with script.open("rb") as fh:
            first = fh.readline(512)
    except OSError:
        return None
    words = (first[2:].decode("utf-8", "replace").split()
             if first.startswith(b"#!") else [])
    if not words:
        return None
    if Path(words[0]).name != "env":
        return words[:1]
    named = [w for w in words[1:] if not w.startswith("-") and "=" not in w]
    return [words[0], named[0]] if named else None
