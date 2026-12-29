"""What stops a Codex job from starting (``ready``), and the environment one
is started with.

A job starts with ``--ignore-user-config`` and one trusted hook
(:func:`.guard.flags`), so what the user's own Codex folder and the team's
``.codex`` bring (hooks, plugins, MCP servers, settings) does not run in it:
measured on Codex 0.154, each of them trusted by the user. The words of the
user's skills and of ``AGENTS.md`` there still reach it, as the user's own do
in any session of theirs. Looked at here:

- the computer's own files in ``/etc/codex``, which Codex loads all the same.
  They can take every hook but an administrator's away, or add some;
- hooks and MCP servers in the team's ``.codex`` (and in the folders above it,
  up to the repository's root), but for the one hook that ``init`` writes
  there (:func:`.setup.ours`). A job does not load them, but a chat you open
  there may: somebody put them there.

And, before a job (*words* given): that its command is the one TigerHarness
writes, that this very version of Codex passed the vendor test, since a Codex
that reads its hooks another way skips the guard without a word, and that the
ChatGPT login pays.
"""
# no logger: the drive timer logs what stops a job.
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from tigerharness.vendors.answers import Problem
from tigerharness.vendors.guard import LOADER_ENV, SHELL_ENV

#: The computer's own files. A name in `tests` points elsewhere.
SYSTEM = Path("/etc/codex")
_SYSTEM_FILES = ("config.toml", "managed_config.toml", "requirements.toml",
                 "hooks.json")
#: The words of a team's settings file that make it more than a taste.
_LOUD = ("hook", "mcp_servers")
#: How much of a settings file is read; a longer one is reported.
_MOST = 65_536


def environment(env: Mapping[str, str]) -> tuple[dict[str, str],
                                                 dict[str, str]]:
    """*env* without what could run something before the hook, or keep its
    shell from running it (``SHELLOPTS=noexec``), and what was left out."""
    why = "it can run something before the guard, or in its place"
    dropped = {name: why for name in sorted(
        env.keys() & (SHELL_ENV | LOADER_ENV | {"LD_TRACE_LOADED_OBJECTS"}))}
    return {k: v for k, v in env.items() if k not in dropped}, dropped


def ready(team: Path, words: Sequence[str]) -> list[Problem]:
    # A lone `true` is the drive timer's health check: no Codex, no bill.
    job = words and list(words) != ["true"]
    return _files(team) + (_job(team, words) if job else [])


def _job(team: Path, words: Sequence[str]) -> list[Problem]:
    from tigerharness import vendor_trial, vendors

    from . import billing, command

    if not command.as_written(words):
        return [Problem(
            "codex-command", "the job's command holds words that "
            "TigerHarness does not write, and one may keep the guard out",
            f"`tigerharness drive-timer install --force --team-dir {team}` "
            f"writes it again")]
    found = []
    untested = vendor_trial.refusal(vendors.adapter("chatgpt"), words[0])
    if untested:
        found.append(Problem("codex-untested", untested,
                             "run that test (it uses a little of the plan); drives "
                             "go on by themselves once it has passed"))
    bill = billing.billing_check(team)
    if bill:
        found.append(Problem("codex-billing", bill.describe().rstrip("."),
                             "sign in with ChatGPT (`codex login`), with no "
                             "API key set and no credits bought"))
    return found


def _files(team: Path) -> list[Problem]:
    from . import setup

    found = [Problem(
        "codex-system", f"{path} is there, and Codex loads it before any "
        f"job: it can switch hooks off or add some",
        "ask whoever set this computer up what it is for; while it is there, "
        "no Codex job runs by itself")
        for path in (SYSTEM / name for name in _SYSTEM_FILES)
        if path.exists() or path.is_symlink()]
    for folder in _folders(team):
        for path, loud in ((folder / ".codex" / "hooks.json", ("",)),
                           (folder / ".codex" / "config.toml", _LOUD)):
            if _says(path, loud) and not (
                    path.name == "hooks.json" and _is_ours(path, setup.ours)):
                found.append(Problem(
                    "codex-team", f"{path} names hooks or MCP servers, and "
                    f"TigerHarness did not write it",
                    "look at the file, and take out what you did not put "
                    "there"))
    return found


def _folders(team: Path) -> list[Path]:
    """*team* and the folders above it, up to the repository's root: where
    Codex looks for a ``.codex``. No repository: *team* alone."""
    above = [team, *team.parents]
    root = next((i for i, folder in enumerate(above)
                 if (folder / ".git").exists()), 0)
    return above[:root + 1]


def _is_ours(path: Path, ours: Callable[[str], bool]) -> bool:
    """Whether the whole file is one that ``init`` wrote."""
    try:
        with path.open("rb") as fh:
            return ours(fh.read(_MOST).decode("utf-8"))
    except (OSError, ValueError):
        return False


def _says(path: Path, words: Sequence[str]) -> bool:
    """Whether the file *path* holds one of *words*; one that is there and
    cannot be read counts."""
    try:
        if not path.is_file():  # nothing, or a folder or a pipe
            return path.is_symlink() or path.exists()
        with path.open("rb") as fh:
            data = fh.read(_MOST + 1)
    except OSError:
        return True
    text = data.decode("utf-8", "replace").lower()
    return len(data) > _MOST or "\\" in text or any(w in text for w in words)
