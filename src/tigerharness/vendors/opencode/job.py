"""One unattended job (``command``), what stops one from starting (``ready``),
and what its output says (``ended``, ``events``). Measured on opencode 2.6.7.

**How the guard is kept on.** opencode takes a hook as a plugin only, and goes
on without one that does not load. So a job starts with every tool either off
or asking for permission, which nobody is there to give, and the plugin gives
it to the calls the guard let through (``plugin.py``).

**What else could load.** A job reads no settings from the team's folder (a
misled job may have written them) and none of the user's: its own come in
``OPENCODE_CONFIG_CONTENT``, over a folder emptied for each job. That also
turns off ``AGENTS.md`` and the team's skills, so they are named there. What
stays open: a plugin that a shell line writes into that folder while the job
runs is loaded at once. The guard's "no" still held then.
"""
# no logger: it reads what it is given; the drive timer logs what it does.
from __future__ import annotations

import json
import shutil
import signal
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from tigerharness import layout
from tigerharness.vendors import guard as hook
from tigerharness.vendors.answers import (
    DONE, FAILED, OUT_OF_PLAN, STOPPED, Command, Ended, Event, Job, Problem,
)

from . import guard, plugin

#: The computer's own settings, which win over a job's.
SYSTEM = Path("/etc/opencode")
#: What a job may ask to do. Everything else is off, and not even offered.
MAY = ("shell", "edit", "read", "glob", "grep", "skill", "subagent",
       "external_directory")
OPTIONS = ("run", "--standalone", "--format", "json")
#: How opencode names an error of a plan that is used up.
_USED_UP = ("provider.quota", "provider.chatgpt-limit",
            "provider.chatgpt-workspace-limit")


# ------------------------------------------------------------ what it runs


def program() -> Path | None:
    found = shutil.which("opencode")
    return Path(found) if found else None


def takes(model: str) -> bool:
    return model.startswith("openai/")  # the one provider a job may use


def words(job: Job) -> list[str]:
    """opencode has no limit on turns or money for a run."""
    model = ["--model", job.model] if job.model else []
    return [job.program, *OPTIONS, *model, "--", job.prompt]


def read(words: Sequence[str]) -> tuple[dict[str, str], list[str]]:
    options = [w for w in words[1:-1] if w not in (*OPTIONS, "--")]
    if options[:1] == ["--model"] and len(options) > 1:
        return {"model": options[1]}, options[2:]
    return {}, options


def _as_written(given: Sequence[str]) -> bool:
    """Whether *given* is what :func:`words` writes, word for word: another
    one (``--auto``, ``--server``) may keep the guard out."""
    return len(given) > 1 and list(given) == words(Job(
        given[0], given[-1], "", read(given)[0].get("model", "")))


def start(team: Path, words: Sequence[str], env: Mapping[str, str],
          wrap: Callable[[str], str] = str) -> Command:
    """*wrap* is the vendor test's."""
    kept, dropped = locked(env)
    if len(words) > 1:  # one word alone is the timer's health check
        kept["OPENCODE_CONFIG_CONTENT"] = settings(
            team, wrap(guard.command(team)))
    return Command(list(words), kept, dropped)


def settings(team: Path, command: str) -> str:
    def rule(action: str, resource: str, effect: str) -> dict[str, str]:
        return {"action": action, "resource": resource, "effect": effect}

    said = json.dumps({
        "plugins": [{"package": str(plugin.folder()),
                     "options": {"guard": command, "job": True}}],
        "permissions": [rule("*", "*", "deny"),
                        *(rule(each, "*", "ask") for each in MAY)],
        # No other provider: a hosted model, or a key, would be used.
        "policies": [rule("provider.use", "*", "deny"),
                     rule("provider.use", "openai", "allow"),
                     # An "always" that a person said in a chat in this folder
                     # would stand in for the plugin's yes.
                     rule("experimental.permission.save", "*", "deny")],
        "instructions": [str(team / "AGENTS.md")],
        "skills": [str(team / layout.SKILLS)],
        "share": "disabled",
        "snapshots": False,
        "update": "disable",
    })
    # opencode would put a variable or a file in the place of these.
    return said.replace("{env:", "\\u007benv:").replace(
        "{file:", "\\u007bfile:")


def locked(env: Mapping[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """*env* for an opencode that loads no plugin but those it is told to,
    and what was left out of it, each with why."""
    why = "it could change what runs before the guard, or in its place"
    dropped = {name: why for name in env if name.startswith((
        "OPENCODE", "BUN_")) or name == "NODE_OPTIONS"
        or name in hook.SHELL_ENV | hook.LOADER_ENV}
    kept = {k: v for k, v in env.items() if k not in dropped}
    # opencode runs commands in the user's shell; the guard reads them as bash.
    kept["SHELL"] = shutil.which("bash", path=env.get("PATH")) or "/bin/sh"
    return {**kept, "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
            "OPENCODE_CONFIG_DIR": str(_empty())}, dropped


def _empty() -> Path:
    """The folder that stands in for ``~/.config/opencode``, emptied: a
    plugin somebody put there would load."""
    path = plugin.real(hook.marks().parent / "opencode")
    for each in path.iterdir():
        if each.is_dir() and not each.is_symlink():
            shutil.rmtree(each)
        else:
            each.unlink(missing_ok=True)
    return path


def guard_lacks(team: Path, path: str) -> list[str]:
    """Both programs of the guard are started by their full paths."""
    return [each for each in ("/bin/sh", sys.executable)
            if not Path(each).exists()]


# ------------------------------------------------- may it start, how it went


def ready(team: Path, words: Sequence[str]) -> list[Problem]:
    found = []
    if SYSTEM.exists() or SYSTEM.is_symlink():
        found.append(Problem(
            "opencode-system", f"{SYSTEM} is there, and its settings win "
            f"over a job's: they can switch the guard off",
            "ask whoever set this computer up what it is for; while it is "
            "there, no opencode job runs by itself"))
    if len(words) > 1:
        found += _job(team, words)
    return found


def _job(team: Path, words: Sequence[str]) -> list[Problem]:
    from tigerharness import vendor_trial, vendors

    from . import login

    if not _as_written(words):
        return [Problem(
            "opencode-command", "the job's command holds words that "
            "TigerHarness does not write, and one may keep the guard out",
            f"`tigerharness drive-timer install --force --team-dir {team}` "
            f"writes it again")]
    found = []
    # opencode skips a setting it does not know without a word, so another
    # version could leave the guard out.
    untested = vendor_trial.refusal(vendors.adapter("opencode"), words[0])
    if untested:
        found.append(Problem("opencode-untested", untested,
                             "run that test (it uses a little of the plan)"))
    bill = login.billing(team)
    if bill:
        found.append(Problem(
            "opencode-billing", bill.describe().rstrip("."),
            "sign in with ChatGPT (`opencode auth login`), with no API key "
            "set or saved"))
    return found


def _lines(output: bytes) -> list[dict[str, Any]]:
    """The JSON objects in *output*, which can be cut anywhere."""
    found = []
    for line in output.splitlines():
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict):
            found.append(data)
    return found


def _part(line: dict[str, Any], key: str) -> str:
    part = line.get("part")
    return str(part.get(key, "")) if isinstance(part, dict) else ""


def events(output: bytes) -> list[Event]:
    """``end`` is the last text, once its step is over and no tool runs: a
    job that waits for a sub-agent says more after it."""
    lines = _lines(output)
    found = [Event("tool", _part(x, "tool")) for x in lines
             if x.get("type") == "tool_use"]
    if lines and lines[-1].get("type") == "step_finish" and _part(
            lines[-1], "reason") == "stop":
        found.append(Event("end", _last(lines)))
    return found


def _last(lines: Sequence[dict[str, Any]]) -> str:
    return next((_part(x, "text") for x in reversed(lines)
                 if x.get("type") == "text"), "")


def ended(output: bytes, code: int) -> Ended:
    """opencode exits 1 on an error, and says which in its output. It exits
    0 also when the model gave no answer at all: that is no finished job."""
    lines = _lines(output)
    last = _last(lines)
    error = next((x["error"] for x in reversed(lines)
                  if x.get("type") == "error"
                  and isinstance(x.get("error"), dict)), {})
    how = (DONE if code == 0 and (last or not lines) else
           OUT_OF_PLAN if error.get("type") in _USED_UP else
           STOPPED if code in (-signal.SIGTERM, 128 + signal.SIGTERM) else
           FAILED)
    return Ended(how, last or str(error.get("message", "")))
