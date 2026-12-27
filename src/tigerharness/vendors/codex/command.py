"""Codex's command line for one unattended job (``command``)."""
# no logger: what it calls logs, and raises to its caller.
from __future__ import annotations

import shutil
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from tigerharness import vendors
from tigerharness.agent_sdk.backends.codex_exec import _toml_string
from tigerharness.vendors.answers import Command, Job

from . import guard, ready

#: Codex's own sandbox is off: a claim made inside it cannot be followed,
#: since each command gets a process space of its own there. So a job has
#: the trust a Claude drive has: what holds it is the guard
#: (``docs/security.md``).
OPTIONS = ("exec", "--json", "--skip-git-repo-check",
           "--dangerously-bypass-approvals-and-sandbox")

#: What a job is told besides the team's own files: what it does not have.
RULES = (
    "You work by yourself: nobody reads along or answers. You have no web "
    "and no connected apps here, and must not fetch pages through commands "
    "either (curl, wget, a script). When the task needs a web page, park it: "
    "release it as `needs_input` with a question that names the page and "
    "what you need from it. For a second pair of eyes use a sub-agent, and "
    "wait for it before you end; `tigerharness ask codex` would wait for "
    "your own login, so it is refused. A sub-agent that is to work as a "
    "teammate is told, in its task, to read that teammate's persona file, "
    "`.claude/agents/<Name>.md`, first. After each step, `tigerharness "
    "journal step-done`, or claiming your task again, tells you whether you "
    "were asked to stop.")
#: Added in a team where not everybody works on one vendor (ADR 0019,
#: section 10, point 4).
MIXED = (
    " In this team some teammates work in another vendor's tool: `vendor:` "
    "of their entry in `configs/personas.yaml` says so, or `default_vendor:` "
    "there when the entry has none. You run in Codex (`chatgpt` there), so "
    "only a teammate who works on Codex can be your sub-agent; any other "
    "would be Codex under their name. Give another one's part to them as a "
    "job: `tigerharness journal new --persona <Name>`, then release your task "
    "with `--after <that job>`. For a question that only needs reading: "
    "`tigerharness ask <their vendor>`, with their persona file in the "
    "prompt (a vendor that takes no questions: a job).")

#: Claude Code's short names for a model, which Codex does not know. (Its full
#: ids hold "claude".)
_CLAUDES = frozenset({"opus", "sonnet", "haiku", "fable", "opusplan", "best"})


def takes(model: str) -> bool:
    name = model.lower().partition("[")[0]  # "opus[1m]"
    return name not in _CLAUDES and "claude" not in name


def program() -> Path | None:
    found = shutil.which("codex")
    return Path(found) if found else None


def words(job: Job) -> list[str]:
    """A job's command as its unit file has it: without the guard, which
    :func:`start` puts on. Codex has no name for a run and no limit on its
    turns or its money, so those of the job go unused."""
    model = ["-m", job.model] if job.model else []
    return [job.program, *OPTIONS, *model, job.prompt]


def read(words: Sequence[str]) -> tuple[dict[str, str], list[str]]:
    """The way back: the model, and every word that :func:`words` does not
    write."""
    rest = list(words[1:])
    if tuple(rest[:len(OPTIONS)]) == OPTIONS:
        rest = rest[len(OPTIONS):]
    values = {}
    if len(rest) > 2 and rest[0] == "-m" and not rest[1].startswith("-"):
        values["model"] = rest[1]
        rest = rest[2:]
    if rest and not rest[-1].startswith("-"):
        rest.pop()  # the prompt
    return values, rest


def as_written(words: Sequence[str]) -> bool:
    """Whether *words* are what :func:`words` writes, word for word: no
    option that switches hooks off (``--disable hooks``), trusts any
    (``--dangerously-bypass-hook-trust``) or brings settings (``-p``)."""
    values, unknown = read(words)
    return bool(words) and not unknown and list(words) == [
        words[0], *OPTIONS, *(["-m", values["model"]] if values else []),
        words[-1]]


def start(team: Path, words: Sequence[str], env: Mapping[str, str],
          wrap: Callable[[str], str] = str) -> Command:
    """*words* with the guard on, and what a job here goes without; *wrap*
    is the vendor test's."""
    kept, dropped = ready.environment(env)
    if len(words) == 1:  # the health check's
        return Command(list(words), kept, dropped)
    rules = RULES + (MIXED if vendors.others(team) else "")
    return Command([*words[:-1], *guard.flags(team, wrap),
                    "-c", f"developer_instructions={_toml_string(rules)}",
                    words[-1]], kept, dropped)


def guard_lacks(team: Path, path: str) -> list[str]:
    """The guard's hook starts two programs by their full paths, whatever
    *path* is."""
    return [each for each in ("/bin/sh", sys.executable)
            if not Path(each).exists()]
