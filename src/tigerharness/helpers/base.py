"""Where an order's work starts: the commit its sub-agent switches to in
the worktree Claude Code made for it (the helper-loop skill, step 4).

Claude Code makes an order's sub-agent a worktree of the clone
(``isolation: "worktree"``) from the clone's own HEAD, as setup's
``worktree.baseRef`` says (its adapter's ``WORKTREE``). By default it would
start it from the fork's default branch, ``main``, which lacks the files
``develop`` keeps in ``.claude``: the switch to the order's branch then had
to write them, the sandbox refused, and the first real order came back
undone (2026-12-24).

In that worktree the sandbox keeps a command from writing some paths
(the adapter's ``keeps``): a switch that would write one fails half done,
or, on Linux, stops at the stand-ins the sandbox puts there. So ``take`` chooses
the commit to start from before it posts its mark, and the brief names it
(:func:`choose`):

- the clone's HEAD must be a commit of the project's base branch as
  GitHub has it now: asked of the project's own address
  (:func:`.helper.asking_env`), never read from a ref of the clone, which
  a session can move; else nothing is taken;
- the base's newest commit, when no kept path differs from HEAD; else
  HEAD itself, which a switch in the worktree writes nothing for, and one
  more step in the worktree, ``helper fresh`` (:func:`fresh`), which
  brings it to the newest commit all the same;
- an order to continue merges its branch's last commit onto the newest
  one (a fast-forward when the branch is built on it), unless the branch
  itself changes a kept path since it left the base: the merge would
  write it. The skill's merge finds no renames (``-s recursive -X
  no-renames``; git 2.43's default strategy reads the option and finds
  them all the same), as :func:`changed` lists none: else git could carry
  the branch's edit of a file into the kept path the base moved it to.

``helper fresh`` makes the newest commit the one the worktree is on,
though the sandbox keeps some of its files from being written. The branch
and git's index are the newest commit's, whole; on the disk every file is
too, but the kept ones that differ, which stay as Claude Code wrote them,
from the clone's older commit. git is told not to look at those
(``skip-worktree``): they do not show as changed, ``git add`` refuses
them, and a commit holds the project's own newest version of each, since
that is what the index holds. The branch's work then merges as anywhere:
a merge writes only what the branch changed, and no branch of an order
changes a kept path. The pre-push scan makes sure (:func:`.helper.scan`).
An order that is about a kept file cannot be done here, and goes back.
"""

from __future__ import annotations

import logging
import os
import re
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

from .github import SetupError, Unknown
from .tool import HELPER, TITLE, settings_path

Run = Callable[..., subprocess.CompletedProcess]

log = logging.getLogger(__name__)

#: A commit id as git prints it (SHA-1 or SHA-256).
_COMMIT = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
#: A path name a message names as it is; any other is counted only.
_SHOWN = re.compile(r"[A-Za-z0-9._/-]{1,200}")
#: The most kept paths a message names.
SHOWN_MAX = 3


@dataclass(frozen=True)
class Start:
    """Where an order starts (:func:`choose`)."""

    #: The commit the order's branch starts from.
    commit: str
    #: The base branch's newest commit, as GitHub has it now.
    newest: str
    #: The kept paths that differ between the clone's HEAD and *newest*:
    #: none when *commit* is *newest*; with any, the worktree is brought
    #: to *newest* by :func:`fresh`.
    kept: tuple[str, ...] = ()
    #: A continued order's branch's last commit ("" when it has none):
    #: merged onto *commit*.
    tip: str = ""

    def shown(self) -> str:
        """The kept paths, for a message."""
        return shown(self.kept)


def shown(paths: Sequence[str], most: int = SHOWN_MAX) -> str:
    """*paths*, for a message: the first *most* by name, the rest by
    count."""
    named = [p for p in paths if _SHOWN.fullmatch(p)][:most]
    rest = len(paths) - len(named)
    more = f", and {rest} more" if named and rest else (
        f"{rest} path(s)" if rest else "")
    return ", ".join(named) + more


class NotReached(Unknown):
    """git could not ask GitHub: no answer of GitHub's came back to it.
    Inside Claude Code's sandbox git goes out through the sandbox's
    proxy, so when GitHub's API has answered the same command, that way
    out is what failed (:func:`.helper.unknown_line`)."""


def _git(run: Run, clone: Path, *args: str, index: str = "",
         stdin: str | None = None) -> str:
    """*index*: another index file than the worktree's own."""
    from .helper import _git as git, asking_env
    # The environment a remote is asked in: no GIT_* a command line sets.
    env = {**asking_env(), **({"GIT_INDEX_FILE": index} if index else {})}
    try:
        return git(run, "-C", str(clone), *args, env=env, stdin=None
                   if stdin is None else stdin.encode())
    except SetupError as exc:  # it names the command by its first word
        raise SetupError(str(exc).replace("`git -C`", f"`git {args[0]}`", 1)
                         ) from None


def _commit(text: str, what: str) -> str:
    found = text.strip()
    if not _COMMIT.fullmatch(found):
        raise SetupError(f"{what}: git printed no commit")
    return found


def head(clone: Path, run: Run = subprocess.run) -> str:
    """The commit the clone is on."""
    return _commit(_git(run, clone, "rev-parse", "--verify", "HEAD^{commit}"),
                   "this clone's HEAD")


def _have(run: Run, clone: Path, commit: str) -> bool:
    try:
        _git(run, clone, "cat-file", "-e", f"{commit}^{{commit}}")
    except SetupError:
        return False
    return True


def remote_tip(run: Run, clone: Path, url: str, branch: str,
               fetch: bool = True) -> str:
    """The last commit of *branch* as the repository at *url* says now,
    fetched into the clone when it lacks it (no ref moved), unless not to
    *fetch*; "" when there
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
    if fetch and not _have(run, clone, tip):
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
    """Why the clone's settings do not make the tool start a worktree
    from the clone's HEAD ("" when they do): a setup from before."""
    path = settings_path(clone)
    lacks = HELPER.worktree(HELPER.read(path))
    if not lacks:
        return ""
    return (f"{path} does not make {TITLE} start "
            f"an order's worktree from this clone's own commit "
            f"({lacks}): it would start it from the "
            f"fork's default branch, and the order would come back undone. "
            f"Nothing was taken. Tell the Operator in a line: run "
            f"`tigerharness helper setup` again in this clone, in a terminal, "
            f"with the options it was given (docs/add-a-computer.md, step 3)")


#: What the Operator does to bring the clone to the project's base
#: (:func:`update`). A command, not git's lines: git run outside the
#: sandbox must not trust what a session wrote in the clone's ``.git``.
UPDATE_LINE = ("stop the helper, then in a terminal in this clone run "
               "`tigerharness helper update --all`, which also brings its "
               "program up to date and starts the helper again")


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
    """:class:`.github.SetupError`, in words for the Operator, when git
    may not run in the clone of *git_dir* outside the sandbox: a
    ``commondir`` file there, which names the folder git takes its settings
    and hooks from, or what :func:`links_problem` finds. git itself runs
    for neither look."""
    from .helper import planted_commondir
    if os.path.lexists(git_dir / "commondir"):
        raise SetupError(planted_commondir(git_dir / "commondir"))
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


def update(clone: Path, repo: str, base: str, run: Run = subprocess.run,
           commit: str = "") -> str:
    """Bring the clone to the project's *base* as GitHub has it now, or to
    the *commit* of it that a renewal names (:mod:`.renew`): what the
    Operator runs in a terminal, outside the sandbox, with no session in
    the clone (``tigerharness helper update``). The commit it switched the
    clone to.

    A session can write in the clone's ``.git`` all but its settings and
    hooks: refs (a tag or branch named ``upstream/develop`` comes before
    the remote's own), replace refs, and the object files themselves,
    under the very ids of the project's commits and files. git trusts an
    object file to hold what its id says, and a switch writes what it
    reads: a ``.claude/settings.json`` of the session's would be written
    outside the sandbox, and the next session would run its hooks. A
    ``commondir`` file would even name another folder for git's settings
    and hooks. So no git command runs here while that file or a link is in
    ``.git`` (:func:`refuse_links`; the command looks first, before every
    helper command's git, when run in the clone's top), the commit is the
    one the project's own address names, no replace ref, graft or
    commit-graph is read (:func:`.helper._git`), and ``git fsck`` checks
    every object against its id before the switch: a clone that fails any
    of it is moved away, not mended."""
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
    # Asked of history once every object was checked.
    if commit and _meet(run, clone, commit, tip) != commit:
        raise SetupError(f"{commit[:12]} is not a commit of the project's "
                         f"{base}. Nothing was switched")
    # The name `git fetch upstream` moves, which the page's lines read.
    _git(run, clone, "update-ref", "--no-deref",
         f"refs/remotes/upstream/{base}", tip)
    _git(run, clone, "switch", "-q", "--no-guess", "-C", base, commit or tip)
    return commit or tip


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
    here = head(clone, run)
    newest = remote_tip(run, clone, upstream_url(repo), base)
    if not newest:
        raise Unknown(f"the project's {base} was not found on GitHub")
    if _meet(run, clone, here, newest) != here:
        raise SetupError(
            f"this clone is on {here[:12]}, which is not a commit of the "
            f"project's {base}: {TITLE} starts an order's worktree from "
            f"it. Nothing was taken. Tell the Operator in a line: "
            f"{UPDATE_LINE}")
    held = tuple(p for p in changed(run, clone, here, newest)
                 if HELPER.keeps(p))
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
    met = _meet(run, clone, newest, tip)
    if not met:
        raise SetupError(
            f"the branch {branch} shares no history with {newest[:12]}"
            f": it cannot be continued here. Nothing was continued")
    blocked = [p for p in changed(run, clone, met, tip) if HELPER.keeps(p)]
    if blocked:
        raise SetupError(
            f"the branch {branch} changes files the sandbox keeps a session "
            f"from writing ({shown(blocked)}), so its work cannot be taken into a "
            f"worktree here. Nothing was continued: return the order with "
            f"`helper return`, saying so")
    return Start(start.commit, newest, held, tip)


#: The branches an order is worked on (:func:`.helper.branch`).
ORDER_BRANCH = re.compile(r"refs/heads/helper/issue-[0-9]+(?:-[0-9]+)?")


@dataclass(frozen=True)
class Fresh:
    """What :func:`fresh` made of a worktree: the commit it is on, and the
    kept paths left there as they were."""

    commit: str
    kept: tuple[str, ...] = ()


def fresh(tree: Path, clone: Path, repo: str, base: str,
          run: Run = subprocess.run) -> Fresh:
    """Bring an order's worktree *tree* of *clone* to the newest commit of
    the project's *base*, as GitHub has it now, but the kept files, which
    stay as they are on the disk (module docstring): the order's first
    step, on its branch or on no branch yet, before any work. Run again,
    it finishes what an interrupted run left.
    :class:`.github.SetupError` when the worktree is not one to begin in:
    nothing is changed then, unless it says so."""
    from .helper import upstream_url
    top = Path(_git(run, tree, "rev-parse", "--show-toplevel")
               .removesuffix("\n"))
    if top.resolve() == clone.resolve():
        raise SetupError(f"{top} is the clone itself, not an order's "
                         f"worktree. Nothing was changed")
    try:
        on = _git(run, top, "symbolic-ref", "-q", "HEAD").strip()
    except SetupError:
        on = ""  # no branch: an order to continue, before its merge
    if on and not ORDER_BRANCH.fullmatch(on):
        raise SetupError(f"this worktree is on {on.removeprefix('refs/heads/')}"
                         f", not on an order's branch. Nothing was changed")
    here = head(top, run)
    newest = remote_tip(run, clone, upstream_url(repo), base)
    if not newest:
        raise Unknown(f"the project's {base} was not found on GitHub")
    if _meet(run, top, here, newest) != here:
        raise SetupError(f"this worktree is on {here[:12]}, which holds work "
                         f"the project's {base} does not: this is an order's "
                         f"first step, before any commit or merge. Nothing "
                         f"was changed")
    edited = [p for p in _git(run, top, "diff", "--name-only", "-z",
                              "--no-renames", "--no-ext-diff", "HEAD",
                              "--").split("\0")
              if p and not (here == newest and HELPER.keeps(p))]
    if edited:
        raise SetupError(f"this worktree holds changes not committed yet "
                         f"({shown(edited)}): this is "
                         f"an order's first step, before any work. Nothing "
                         f"was changed")
    kept = _write_all_but_kept(run, top, here, newest)
    _git(run, top, "reset", "-q", newest)
    # Read from the disk, not from the list above: a run that was
    # interrupted before this line is finished by the next.
    older = [p for p in _git(run, top, "diff-files", "--name-only", "-z")
             .split("\0") if p]
    if any(not HELPER.keeps(p) for p in older):
        raise SetupError("this worktree's files are not the newest commit's "
                         "after the switch: do no work in it, and say so")
    if older:
        _git(run, top, "update-index", "-z", "--skip-worktree", "--stdin",
             stdin="".join(f"{p}\0" for p in older))
    return Fresh(newest, tuple(sorted({*kept, *older})))


def _write_all_but_kept(run: Run, tree: Path, here: str, newest: str
                        ) -> list[str]:
    """Write into *tree*, which is on *here*, every file that *newest* has
    another version of, but the kept ones, which it returns. git writes
    them itself, from a tree made for it alone: *newest*, with *here*'s
    version of each kept path. It is in no commit."""
    rows = _git(run, tree, "diff-tree", "-r", "-z", "--no-renames", here,
                newest).split("\0")
    was = {path: meta[1:].split(" ") for meta, path in zip(rows[::2],
                                                           rows[1::2])
           if HELPER.keeps(path)}
    with tempfile.TemporaryDirectory() as folder:
        index = os.path.join(folder, "index")
        _git(run, tree, "read-tree", newest, index=index)
        # One that *here* lacks has the mode 0 there: taken out.
        _git(run, tree, "update-index", "-z", "--index-info", index=index,
             stdin="".join(f"{old} {sha}\t{path}\0" for path, (
                 old, _new, sha, *_rest) in was.items()))
        made = _git(run, tree, "write-tree", index=index).strip()
    try:
        _git(run, tree, "read-tree", "-m", "-u", here, made)
    except SetupError as exc:
        raise SetupError(f"{exc}. This worktree's files may be half written: "
                         f"do no work in it, and say so") from None
    return list(was)
