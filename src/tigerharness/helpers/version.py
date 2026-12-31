"""What a helper runs, and whether an update is worth doing.

Two things on a helper's computer can be old, until somebody updates it, or
it renews itself where the Operator allowed that (:mod:`.renew`, which asks
the same rule): its **program** (``tigerharness``, built from the project's
``develop`` on the day of its install) and its **clone** of the project.
An order gets the project's newest files whatever the clone is on, but
those the sandbox keeps a session from writing, which stay as the clone
has them (:func:`.base.fresh`). The version number
says too little: it stays the same for weeks of ``develop``. So the helper
names the commit of each in its roll-call comment
(:data:`.github.RUNS_HEAD`), and the lead looks both up on GitHub.

The rule, so that not every landing asks for an update. It is worth doing
when, between that commit and ``develop`` now,

- a file the helper's program is made of differs (:data:`PROGRAM`), or
- a file the sandbox keeps differs, for the clone: until the update, its
  sessions follow the older ones (its skills, its ``AGENTS.md``).

What a helper says of itself is text from outside: only a commit id of 40
hex digits is taken from it, never shown before GitHub's API finds it
under the project, and the day shown is that commit's. (GitHub also finds
a fork's commits there, the helper's own too: a helper that lies about
itself can choose the day, and gains nothing.)
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from typing import Any, Callable

from .github import GitHub, Gone, Unknown, is_commit
from .project import PROJECT_REPO
from .tool import HELPER
from .usage import VENDOR

log = logging.getLogger("tigerharness.helpers.version")

#: The project the helper's program is built from, and its branch.
PROJECT = PROJECT_REPO
BRANCH = "develop"
#: The code a helper's commands run: a file, or a folder with ``/`` at the
#: end. Not the lead's own (``lead``, ``choose``, ``knock`` and ``sort``),
#: nor what the whole package shares and a helper hardly uses.
PROGRAM = (
    *(f"src/tigerharness/helpers/{name}.py" for name in (
        "base", "github", "helper", "hours", "moving", "notebook",
        "parallel", "pinned", "project", "reach", "renew", "sandbox",
        "tool", "usage", "version")),
    "src/tigerharness/helpers/pins.txt",
    "src/tigerharness/usage_guard.py",
    "src/tigerharness/wait_loop.py",
    *(f"src/tigerharness/vendors/{VENDOR}/{name}.py" for name in (
        "helper", "sandbox")),
)
#: What brings a helper up to date, run by a person on its computer.
UPDATE = "tigerharness helper update --all"
PAGE = "docs/add-a-computer.md, \"To bring it up to date\""


@dataclass(frozen=True)
class Part:
    """The program or the clone: its commit, the day of that commit, and
    whether what counts for it changed since (None: not known)."""

    commit: str
    day: str = ""
    old: bool | None = None

    def shown(self) -> str:
        """Nothing GitHub does not know as the project's is shown."""
        return (f"of {self.day} ({self.commit[:8]})" if self.day
                else "of a commit that could not be looked up")


@dataclass(frozen=True)
class Runs:
    program: Part | None = None
    clone: Part | None = None

    @property
    def old(self) -> bool:
        return any(p is not None and p.old for p in (self.program,
                                                     self.clone))


class Project:
    """The commits of :data:`PROJECT` this command asked GitHub for, each
    read once, and its *branch*, whose newest is *tip* where that is
    known."""

    def __init__(self, gh: GitHub, branch: str = BRANCH, tip: str = ""
                 ) -> None:
        self.gh = gh
        self.branch = branch
        self._files: dict[str, dict[str, str]] = {}
        self._tip = tip

    def _get(self, path: str) -> dict[str, Any]:
        answer = self.gh.call("GET", f"/repos/{PROJECT}/git/{path}")
        if not isinstance(answer, dict):
            raise Unknown(f"{path.split('/')[0]}: not an object")
        return answer

    def tip(self) -> str:
        if not self._tip:
            held = self._get(f"ref/heads/{self.branch}").get("object")
            tip = held.get("sha") if isinstance(held, dict) else None
            if not is_commit(tip):
                raise Unknown(f"{self.branch}: no commit in the answer")
            self._tip = tip
        return self._tip

    def day(self, commit: str) -> str:
        by = self._get(f"commits/{commit}").get("committer")
        at = by.get("date") if isinstance(by, dict) else None
        try:
            return date.fromisoformat(at[:10]).isoformat()
        except (TypeError, ValueError):
            raise Unknown("a commit with no date") from None

    def files(self, commit: str) -> dict[str, str]:
        """Each file of *commit*: its mode (executable or not) and the id
        of what it holds. A change of either makes git write the file."""
        if commit not in self._files:
            answer = self.gh.call("GET", f"/repos/{PROJECT}/git/trees/"
                                         f"{commit}", {"recursive": "1"})
            tree = answer.get("tree") if isinstance(answer, dict) else None
            if not isinstance(tree, list) or answer.get("truncated"):
                raise Unknown("a commit's files: not all in the answer")
            self._files[commit] = {
                e["path"]: f"{e.get('mode')} {e.get('sha')}" for e in tree
                if isinstance(e, dict) and isinstance(e.get("path"), str)
                and e.get("type") != "tree"}
        return self._files[commit]

    def part(self, commit: str, counts: Callable[[str], bool]) -> Part:
        """*commit*, and whether a file that *counts* differs in
        the branch now. What GitHub does not say stays unknown: this
        never stops the command that asks."""
        day = ""
        try:
            day = self.day(commit)
            tip = self.tip()
            if commit == tip:
                return Part(commit, day, False)
            was, now = self.files(commit), self.files(tip)
        except Unknown as exc:
            log.info("helpers: what a helper runs: %s%s", exc,
                     " (no commit of the project's)"
                     if isinstance(exc, Gone) else "")
            return Part(commit, day)
        return Part(commit, day, any(
            counts(path) and was.get(path) != now.get(path)
            for path in was.keys() | now.keys()))


def runs(project: Project, repo: str, entry: dict[str, Any]) -> Runs | None:
    """What the helper of roll-call line *entry* runs, for a team that
    works on *repo*; None when it does not say (an older one). A clone of
    another project than this one is not looked up."""
    program, clone = entry.get("program"), entry.get("clone")
    if not (program or clone):
        return None
    ours = repo.lower() == PROJECT.lower()
    return Runs(
        project.part(program, PROGRAM.__contains__) if program else None,
        project.part(clone, HELPER.keeps) if clone and ours else None)


def _what(found: Runs) -> str:
    return " and ".join(
        f"{name} {part.shown()}" for name, part in (
            ("the program", found.program),
            ("the project's files", found.clone)) if part is not None)


def _why(found: Runs) -> str:
    return " and ".join(why for part, why in (
        (found.program, "the program's own code changed since"),
        (found.clone, "its sessions follow the older rules and skills there")) if
        part is not None and part.old)


def describe(name: str, found: Runs | None) -> str:
    """Of helper *name*, for ``helpers status``: what it runs, and whether
    an update is worth doing."""
    if found is None:
        return (f"{name} does not say which version it runs: it is from "
                f"before 2026-12-30, or its next line in the roll call will "
                f"say. If it stays so, update it: {PAGE}.")
    if found.program is None and found.clone is None:
        return f"{name} does not say which program it runs."
    said = f"{name} runs {_what(found)}. "
    if found.old:
        return said + (f"An update is worth doing: {_why(found)}. Once the "
                       f"helper has ended, in its clone on that computer: "
                       f"`{UPDATE}`.")
    if any(p is not None and p.old is None for p in (found.program,
                                                     found.clone)):
        return said + "Whether it is old could not be looked up."
    return said + "No update is needed: nothing it runs has changed since."


def _shown(project: Project, commit: str) -> str:
    try:
        return Part(commit, project.day(commit)).shown()
    except Unknown:
        return Part(commit).shown()


def renewed(project: Project, name: str, said: dict[str, Any]) -> str:
    """Of helper *name*, whose roll-call line (*said*) names the commit it
    ``renewed`` itself to last; "" once a person installed another."""
    if said.get("program") != said["renewed"]:
        return ""
    return (f"{name} renewed itself to the version "
            f"{_shown(project, said['renewed'])}: nothing to do. When it did "
            f"so, and from which: `tigerharness helper renew`, in its clone "
            f"on that computer.")


def failed(project: Project, name: str, said: dict[str, Any]) -> str:
    """Of helper *name*, whose roll-call line (*said*) names the commit its
    own renewal ``failed`` on."""
    commit = said["failed"]
    now = ("it could not go back to the one from before"
           if said.get("program") == commit else
           "it runs the one from before, and does not try that commit again")
    return (f"{name} tried to renew itself to the version "
            f"{_shown(project, commit)}, which failed there: {now}. Why: "
            f"`tigerharness helper renew`, in its clone on that computer.")


def stuck(name: str) -> str:
    """What the Operator hears when helper *name* runs a version that failed
    there, and could not go back."""
    return (f"Your helper {name} could not finish an update of itself, nor go "
            f"back to the version before. End the helper on that computer and "
            f"run `{UPDATE}` in its clone there.")


def warn(name: str, found: Runs | None) -> str:
    """Before an order goes to helper *name*: that it is older than what
    the order starts from; "" when it is not, or does not say."""
    if found is None or not found.old:
        return ""
    return (f"Note: {name} is older than {BRANCH}: it runs {_what(found)}, "
            f"and {_why(found)}. An order that needs newer code may come "
            f"back. To update it first, once the helper has ended, in its "
            f"clone on that computer: `{UPDATE}`.")
