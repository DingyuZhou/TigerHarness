"""Claude Code's command line for one unattended job (``command``), and
what stops one from starting (``ready``)."""
# no logger: what it calls logs, and raises to its caller.
from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from tigerharness import drive_timer, guard_check
from tigerharness.vendors.answers import Command, Job, Problem


def words(job: Job) -> list[str]:
    return drive_timer.drive_words(job)


def start(words: Sequence[str], env: Mapping[str, str]) -> Command:
    return Command(guard_check.guarded_argv(list(words)),
                   drive_timer._claude_env(env))


def ready(team_dir: Path, words: Sequence[str]) -> list[Problem]:
    return (guard_check.check(team_dir)
            + guard_check.command_problems(list(words), team_dir))
