"""Where an order's work starts: the commit its sub-agent switches to in
the worktree Claude Code made for it (the helper-loop skill, step 4).

Claude Code makes an order's sub-agent a worktree of the clone
(``isolation: "worktree"``) from the clone's own HEAD, as setup's
``worktree.baseRef`` says (:data:`.sandbox.WORKTREE`). By default it would
start it from the fork's default branch, ``main``, which lacks the files
``develop`` keeps in ``.claude``: the switch to the order's branch then had
to write them, the sandbox refused, and the first real order came back
undone (2026-12-24).

In that worktree the sandbox keeps a command from writing some paths
(:func:`kept`): a switch that would write one fails half done, or, on
Linux, stops at the stand-ins the sandbox puts there. So ``take`` chooses
the commit to start from before it posts its mark, and the brief names it
(:func:`choose`):

- the clone's HEAD must be a commit of the project's base branch as
  GitHub has it now: asked of the project's own address
  (:func:`.helper.asking_env`), never read from a ref of the clone, which
  a session can move; else nothing is taken;
- the base's newest commit, when no kept path differs from HEAD; else
  HEAD itself, the older base, which writes nothing kept: the Operator is
  told how to bring the clone up to date;
- an order to continue merges its branch's last commit onto that start
  (a fast-forward when the branch is built on it), unless the branch
  changes a kept path since the two met: the merge would write it. The
  skill's merge finds no renames (``-X no-renames``), as :func:`changed`
  lists none: else git could carry the branch's edit of a file into the
  kept path the base moved it to.
"""

# vendor words left: 3 (ADR 0019)

from __future__ import annotations

import logging
import os
import re
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import sandbox
from .github import SetupError, Unknown

Run = Callable[..., subprocess.CompletedProcess]

log = logging.getLogger(__name__)

#: Folders whose files the sandbox may keep a command from writing, at
#: any depth: on a Mac its rules match a name anywhere under the working
#: folder; on Linux it finds them three levels down (2.1.346 measured
#: ``.claude``'s settings, skills, agents, commands and hooks kept, and
#: placeholders for ``launch.json``, ``loop.md``, ``routines`` and the
#: like). The whole of ``.claude``, since what it keeps there changes with
#: Claude Code's version. More than it keeps is safe: the order then
#: starts from the older base.
KEPT_FOLDERS = (".claude", ".git", ".vscode", ".idea")
#: Files it may keep, at any depth: the sandbox runtime's own list, and
#: what a Claude Code session loads.
KEPT_FILES = (".mcp.json", ".gitconfig", ".gitmodules", ".bashrc",
              ".bash_profile", ".zshrc", ".zprofile", ".profile",
              ".ripgreprc", "claude.md", "claude.local.md", "agents.md")

#: A commit id as git prints it (SHA-1 or SHA-256).
_COMMIT = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
#: A path name a message names as it is; any other is counted only.
_SHOWN = re.compile(r"[A-Za-z0-9._/-]{1,200}")
#: The most kept paths a message names.
SHOWN_MAX = 3


def kept(path: str) -> bool:
    """Whether the sandbox may keep a command in a worktree from writing
    *path* (a path in the tree, ``/`` between its parts): case ignored,
    as a Mac's disk ignores it."""
    parts = path.lower().split("/")
    return (any(part in KEPT_FOLDERS for part in parts)
            or parts[-1] in KEPT_FILES)


@dataclass(frozen=True)
class Start:
    """Where an order starts (:func:`choose`)."""

    #: The commit the order's branch starts from.
    commit: str
    #: The base branch's newest commit, as GitHub has it now.
    newest: str
    #: The kept paths that differ between the clone's HEAD and *newest*:
    #: none when *commit* is *newest*.
    kept: tuple[str, ...] = ()
    #: A continued order's branch's last commit ("" when it has none):
    #: merged onto *commit*.
    tip: str = ""

    def shown(self) -> str:
        """The kept paths, for a message: a few by name, the rest by
        count."""
        named = [p for p in self.kept if _SHOWN.fullmatch(p)][:SHOWN_MAX]
        rest = len(self.kept) - len(named)
        more = f", and {rest} more" if named and rest else (
            f"{rest} path(s)" if rest else "")
        return ", ".join(named) + more


class NotReached(Unknown):
    """git could not ask GitHub: no answer of GitHub's came back to it.
    Inside Claude Code's sandbox git goes out through the sandbox's
    proxy, so when GitHub's API has answered the same command, that way
    out is what failed (:func:`.helper.unknown_line`)."""


def _git(run: Run, clone: Path, *args: str) -> str:
    from .helper import _git as git, asking_env
    # The environment a remote is asked in: no GIT_* a command line sets.
    try:
        return git(run, "-C", str(clone), *args, env=asking_env())
    except SetupError as exc:  # it names the command by its first word
        raise SetupError(str(exc).replace("`git -C`", f"`git {args[0]}`", 1)
                         ) from None


def _commit(text: str, what: str) -> str:
    found = text.strip()
    if not _COMMIT.fullmatch(found):
        raise SetupError(f"{what}: git printed no commit")
    return found


def _have(run: Run, clone: Path, commit: str) -> bool:
    try:
        _git(run, clone, "cat-file", "-e", f"{commit}^{{commit}}")
    except SetupError:
        return False
    return True


def remote_tip(run: Run, clone: Path, url: str, branch: str) -> str:
    """The last commit of *branch* as the repository at *url* says now,
    fetched into the clone when it lacks it (no ref moved); "" when there
    is no such branch. :class:`.github.Unknown` when it cannot be asked."""
    ref = f"refs/heads/{branch}"
    # What git says of a remote may hold the remote's own words: logged,
    # never printed to the session.
    try:
        rows = _git(run, clone, "ls-remote", url, ref)
    except SetupError as why:
        log.info("helper: %s was not asked for %s: %s", url, branch, why)
        raise NotReached(f"{url} could not be asked for {branch}"
                         ) from None
    found = {sha for sha, _, name in (row.partition("\t")
                                      for row in rows.split("\n"))
             if name == ref and _COMMIT.fullmatch(sha)}
    if len(found) != 1:
        return ""
    tip = found.pop()
    if not _have(run, clone, tip):
        try:
            _git(run, clone, "fetch", "-q", "--no-tags",
                 "--no-write-fetch-head", "--no-recurse-submodules", url, ref)
        except SetupError as why:
            log.info("helper: %s not fetched from %s: %s", branch, url, why)
            raise NotReached(f"{branch} could not be fetched from {url}"
                             ) from None
        if not _have(run, clone, tip):
            raise Unknown(f"{url} moved {branch} while it was fetched")
    return tip


def _meet(run: Run, clone: Path, one: str, other: str) -> str:
    """Where the histories of *one* and *other* meet; "" when they do
    not (or git cannot tell)."""
    try:
        return _commit(_git(run, clone, "merge-base", one, other), "")
    except SetupError:
        return ""


def changed(run: Run, clone: Path, one: str, other: str) -> list[str]:
    """The paths that differ between the commits *one* and *other*: both
    names of a rename, since a switch writes both."""
    names = _git(run, clone, "diff", "--name-only", "-z", "--no-renames",
                 "--no-ext-diff", one, other, "--")
    return [name for name in names.split("\0") if name]


def setting_problem(clone: Path) -> str:
    """Why the clone's settings do not make Claude Code start a worktree
    from the clone's HEAD ("" when they do): a setup from before."""
    data = sandbox.read(sandbox.settings_path(clone))
    wanted = sandbox.WORKTREE["baseRef"]
    found = data.get("worktree")
    if isinstance(found, dict) and found.get("baseRef") == wanted:
        return ""
    return (f"{sandbox.settings_path(clone)} does not make Claude Code start "
            f"an order's worktree from this clone's own commit "
            f"(`worktree.baseRef` \"{wanted}\"): it would start it from the "
            f"fork's default branch, and the order would come back undone. "
            f"Nothing was taken. Tell the Operator in a line: run "
            f"`tigerharness helper setup` again in this clone, in a terminal, "
            f"with the options it was given (docs/add-a-computer.md, step 3)")


#: What the Operator does to bring the clone to the project's base
#: (:func:`update`). A command, not git's lines: git run outside the
#: sandbox must not trust what a session wrote in the clone's ``.git``.
UPDATE_LINE = ("stop the helper, then in a terminal in this clone run "
               "`tigerharness helper update`, and start the helper again")


#: The most entries :func:`links_problem` looks at.
LOOK_MAX = 200_000


def links_problem(git_dir: Path) -> str:
    """Why :func:`update` may not run git in the clone whose ``.git`` is
    *git_dir* ("" when it may): a link anywhere in it, a FIFO or a device,
    or, but in ``objects``, whose files a clone made from a folder shares,
    a file with a second name. git never makes one there, and ``git
    fsck`` does not look. git writes through them, outside the clone: a
    reflog line, which holds a branch's name, added to a shell's start-up
    file; a new file where a link points. And it reads through them: a
    FIFO, or a link to ``/dev/zero``, would hold it, or fill memory. What
    is gone by the time it is looked at is passed over: git's own clean-up
    (``gc --auto``, which goes on in the background) removes files."""
    try:
        mode = os.lstat(git_dir).st_mode
    except OSError as exc:
        return f"{git_dir} cannot be read ({type(exc).__name__})"
    if not stat.S_ISDIR(mode):
        return f"{git_dir} is a link, or not a folder"
    folders, seen = [(git_dir, False)], 0
    while folders:
        folder, shared = folders.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    seen += 1
                    if seen > LOOK_MAX:
                        return f"{git_dir} holds more than {LOOK_MAX} entries"
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        folders.append((Path(entry.path), shared or (
                            folder == git_dir and entry.name == "objects")))
                    elif stat.S_ISSOCK(info.st_mode):
                        # git's file watcher listens on one on a Mac; no
                        # read or write goes through a socket.
                        continue
                    elif (not stat.S_ISREG(info.st_mode)
                          or (info.st_nlink > 1 and not shared)):
                        rel = os.path.relpath(entry.path, git_dir)
                        named = rel if _SHOWN.fullmatch(rel) else "an entry"
                        return (f"{named} in {git_dir} is a link, a file "
                                f"with a second name, or not a plain file")
        except FileNotFoundError:
            continue
        except OSError as exc:
            return f"{folder} cannot be read ({type(exc).__name__})"
    return ""


def refuse_links(git_dir: Path) -> None:
    """:class:`.github.SetupError`, in words for the Operator, when
    :func:`links_problem` finds one in *git_dir*."""
    problem = links_problem(git_dir)
    if problem:
        raise SetupError(_moved_away(problem))


def _moved_away(why: str) -> str:
    """What :func:`update` says when the clone's ``.git`` is not as git
    leaves it: *why*, and what the Operator does."""
    shown = "".join(c if c.isprintable() else "?" for c in why)
    return (f"{shown}. git's files in this clone are not as git leaves "
            f"them: a session may have written them, so that git, run here "
            f"outside the sandbox, writes files of its choosing. Nothing was "
            f"switched. Run no other git command in this clone: move its "
            f"folder away, make a new clone and set it up again "
            f"(docs/add-a-computer.md, steps 2 and 3)")


def update(clone: Path, repo: str, base: str, run: Run = subprocess.run
           ) -> str:
    """Bring the clone to the project's *base* as GitHub has it now: what
    the Operator runs in a terminal, outside the sandbox, with no session
    in the clone (``tigerharness helper update``). The commit it switched
    the clone to.

    A session can write in the clone's ``.git`` all but its settings and
    hooks: refs (a tag or branch named ``upstream/develop`` comes before
    the remote's own), replace refs, and the object files themselves,
    under the very ids of the project's commits and files. git trusts an
    object file to hold what its id says, and a switch writes what it
    reads: a ``.claude/settings.json`` of the session's would be written
    outside the sandbox, and the next session would run its hooks. So the
    commit is the one the project's own address names, no replace ref,
    graft or commit-graph is read (:func:`.helper._git`), none of its git
    commands runs while a link is in ``.git`` (:func:`links_problem`; the
    command looks first, before every helper command's git, when run in
    the clone's top), and ``git fsck`` checks every object against its id
    before the switch: a clone that fails either is moved away, not
    mended."""
    from .helper import upstream_url
    refuse_links(clone / ".git")
    tip = remote_tip(run, clone, upstream_url(repo), base)
    if not tip:
        raise Unknown(f"the project's {base} was not found on GitHub")
    try:
        # Every object is checked; the reflogs, which a session writes
        # too, need not be read for that.
        _git(run, clone, "fsck", "--no-dangling", "--no-reflogs",
             "--no-progress")
    except SetupError as exc:
        raise SetupError(_moved_away(str(exc))) from None
    # The name `git fetch upstream` moves, which the page's lines read.
    _git(run, clone, "update-ref", "--no-deref",
         f"refs/remotes/upstream/{base}", tip)
    _git(run, clone, "switch", "-q", "--no-guess", "-C", base, tip)
    return tip


def choose(clone: Path, repo: str, base: str, fork: str = "",
           branch: str = "", run: Run = subprocess.run) -> Start:
    """Where an order of the project *repo* starts in the clone, its pull
    request going to *base* (module docstring). With *branch*, the order
    is continued: its last commit is the clone's own branch's, else the
    one the helper's *fork* holds, merged onto the start.
    :class:`.github.SetupError`, in words for the Operator, when it
    cannot start here; :class:`.github.Unknown` when GitHub cannot be
    asked."""
    from .helper import upstream_url
    problem = setting_problem(clone)
    if problem:
        raise SetupError(problem)
    here = _commit(_git(run, clone, "rev-parse", "--verify", "HEAD^{commit}"),
                   "this clone's HEAD")
    newest = remote_tip(run, clone, upstream_url(repo), base)
    if not newest:
        raise Unknown(f"the project's {base} was not found on GitHub")
    if _meet(run, clone, here, newest) != here:
        raise SetupError(
            f"this clone is on {here[:12]}, which is not a commit of the "
            f"project's {base}: Claude Code starts an order's worktree from "
            f"it. Nothing was taken. Tell the Operator in a line: "
            f"{UPDATE_LINE}")
    held = tuple(p for p in changed(run, clone, here, newest) if kept(p))
    start = Start(here if held else newest, newest, held)
    if not branch:
        return start
    tip = ""
    try:
        tip = _commit(_git(run, clone, "rev-parse", "--verify", "-q",
                           f"refs/heads/{branch}^{{commit}}"), branch)
    except SetupError:
        if fork:
            tip = remote_tip(run, clone, upstream_url(fork), branch)
    if not tip:
        return start
    met = _meet(run, clone, start.commit, tip)
    if not met:
        raise SetupError(
            f"the branch {branch} shares no history with {start.commit[:12]}"
            f": it cannot be continued here. Nothing was continued")
    blocked = [p for p in changed(run, clone, met, tip) if kept(p)]
    if blocked:
        names = Start(start.commit, newest, tuple(blocked)).shown()
        raise SetupError(
            f"the branch {branch} changes files the sandbox keeps a session "
            f"from writing ({names}), so its work cannot be taken into a "
            f"worktree here. Nothing was continued: return the order with "
            f"`helper return`, saying so")
    return Start(start.commit, newest, held, tip)
