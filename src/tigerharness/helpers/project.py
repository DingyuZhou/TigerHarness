"""Which project a helper command works for, and where its files are
(ADR 0018, sections 1 and 2).

Each project a user works with has a folder of its own under the config
root, ``projects/<owner>/<repo>/``, in lower case: the helper's trust
file, its locks and ``working/`` (the roll call's memory too). A clone
names its project in its own git config, ``tigerharness.project``, which
``helper setup`` writes, and which every command run in the clone (its
worktrees and its pre-push hook too) reads with ``git config --local``. Setup also
writes ``tigerharness.program``, the full path of the program, which the
skill runs.

A computer set up before this keeps its one project's files in the root
itself: "the old place". For one release they are read there, but only
in a clone whose ``upstream`` remote names the project the old trust
file names, so a clone of another project never uses its words or its
orders.
"""

from __future__ import annotations

import importlib.metadata
import json
import logging
import os
import re
import stat
import subprocess
from pathlib import Path
from typing import Any, Callable

from . import github
from .github import SetupError, is_commit, is_repo, load_config
from .reach import UV_CACHE
from .tool import HELPER

log = logging.getLogger(__name__)

#: The clone's git config lines.
PROJECT_KEY = "tigerharness.project"
PROGRAM_KEY = "tigerharness.program"
#: A project folder's files, and the old place's.
TRUST = "helper.json"
LEAD = "helpers.json"
#: The lead's own sign-in to GitHub (:func:`.lead.lead_gh_dir`).
LEAD_GH = "lead-gh"
#: A project folder's two names, as :func:`folder` makes them.
_OWNER = re.compile(r"[a-z0-9][a-z0-9-]*")
_NAME = re.compile(r"[a-z0-9._-]+")
#: Written into a project's folder for as long as setup moves files in.
MOVING = "moving"
#: What the tool and uv leave in the clone that git must not show as new.
IGNORED = (*HELPER.ignored, f"/{UV_CACHE}/")
#: What the clone's exclude file gets, so that git never adds them: the
#: sandbox's (the settings hold home-folder paths), which its settings'
#: writer adds first, and ``.worktrees/``, where an order ran before
#: the tool made its worktrees.
EXCLUDED = (*IGNORED, "/.worktrees/")
SETTINGS = HELPER.settings
GIT_S = 300
#: The most of the exclude file read: past it, a line may be added twice.
EXCLUDE_MAX = 1 << 20

Run = Callable[..., subprocess.CompletedProcess]


def config_root() -> Path:
    """This user's TigerHarness settings: ``~/.config/tigerharness``, in
    the home folder its password entry names, not ``$HOME``, which a
    command can set to a folder it wrote."""
    return github.real_home() / ".config" / "tigerharness"


def folder(repo: str, root: Path | None = None) -> Path:
    """The folder of project *repo* (``owner/name``): in lower case, as
    GitHub names ignore case, and one folder per owner, so that ``a-b/c``
    and ``a/b-c`` never meet."""
    owner, name = repo.lower().split("/", 1)
    return (root or config_root()) / "projects" / owner / name


#: What git's environment may say of which repository to use
#: (``git rev-parse --local-env-vars``). Git sets ``GIT_DIR`` for a hook it
#: runs from a worktree, and it wins over ``-C``: the pre-push hook's scan
#: would read the worktree where it means the clone.
REPO_ENV = frozenset({
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_COUNT", "GIT_OBJECT_DIRECTORY", "GIT_DIR", "GIT_WORK_TREE",
    "GIT_IMPLICIT_WORK_TREE", "GIT_GRAFT_FILE", "GIT_INDEX_FILE",
    "GIT_NO_REPLACE_OBJECTS", "GIT_REPLACE_REF_BASE", "GIT_PREFIX",
    "GIT_SHALLOW_FILE", "GIT_COMMON_DIR"})


def git(clone: Path, run: Run, *args: str) -> subprocess.CompletedProcess:
    """Run git in *clone*, which alone names the repository (not
    :data:`REPO_ENV`); :class:`SetupError` when it does not finish."""
    env = {k: v for k, v in os.environ.items() if k not in REPO_ENV}
    try:
        return run(["git", "-C", str(clone), *args], capture_output=True,
                   text=True, encoding="utf-8", errors="replace",
                   timeout=GIT_S, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SetupError(f"`git {args[0]}` did not finish "
                         f"({type(exc).__name__})") from None


def local(clone: Path, key: str, run: Run = subprocess.run) -> str:
    """The clone's own git config line *key*; "" when it has none. Only
    the clone's own config counts: a line in the user's, which every
    repository shares, never names a project."""
    done = git(clone, run, "config", "--local", "--get", key)
    if done.returncode == 1:  # no such line
        return ""
    if done.returncode != 0:
        raise SetupError(f"the git config of {clone} cannot be read: "
                         f"{done.stderr.strip()[:200]}")
    return done.stdout.strip()


_REMOTE = re.compile(r"[:/]([^/:]+)/([^/]+?)(?:\.git)?/*$")


def remote_repo(url: str) -> str:
    """The ``owner/name`` a remote's URL names (``https://host/o/r.git``,
    ``git@host:o/r.git``, ``ssh://git@host/o/r``); "" for another."""
    found = _REMOTE.search(url.strip())
    if not found:
        return ""
    repo = f"{found.group(1)}/{found.group(2)}"
    return repo if is_repo(repo) else ""


def upstream(clone: Path, run: Run = subprocess.run) -> str:
    """The project the clone's ``upstream`` remote names; "" when it has
    none, or one that names no ``owner/name``."""
    done = git(clone, run, "remote", "get-url", "upstream")
    return remote_repo(done.stdout) if done.returncode == 0 else ""


def check_upstream(clone: Path, repo: str, run: Run = subprocess.run) -> None:
    """:class:`SetupError` unless the clone's ``upstream`` names *repo*: a
    line changed by a mistake must not lead a command to another
    project's folder."""
    up = upstream(clone, run)
    if up.lower() != repo.lower():
        has = f"names {up}" if up else "names no GitHub project"
        raise SetupError(
            f"this clone's git config names {repo} as its project, but its "
            f"`upstream` remote {has}. Add it with `git remote add upstream "
            f"https://github.com/{repo}.git` (or `git remote set-url "
            f"upstream ...`), or run `tigerharness helper setup` for the "
            f"project it is a clone of.")


def tracks_settings(clone: Path, run: Run = subprocess.run) -> bool:
    """Does the commit checked out in *clone*, or in the worktree a
    folder of it, track ``.claude/settings.local.json``? Then git would
    overwrite the helper's own on a switch, without a word, since the
    exclude file tells it the file may go."""
    done = git(clone, run, "ls-files", "--", f":(top){SETTINGS}")
    if done.returncode != 0:
        raise SetupError(f"`git ls-files` failed in {clone}: "
                         f"{done.stderr.strip()[:200]}")
    return bool(done.stdout.strip())


def tracked_problem(clone: Path, run: Run = subprocess.run) -> str:
    """What a command says when the project tracks the settings file; ""
    when it does not."""
    if not tracks_settings(clone, run):
        return ""
    return (f"this project tracks {SETTINGS}, which holds the helper's own "
            f"lines and home-folder paths, and which git would overwrite on "
            f"a switch. A helper cannot work in it yet. Nothing was done.")


#: The line above those setup adds to a clone's exclude file.
EXCLUDE_HEAD = "# Written by `tigerharness helper setup` (ADR 0018)\n"


def exclude(clone: Path, run: Run = subprocess.run) -> list[str]:
    """Add :data:`EXCLUDED` to the clone's exclude file, which is never
    pushed (in a worktree too: git names it). The lines added."""
    done = git(clone, run, "rev-parse", "--git-path", "info/exclude")
    if done.returncode != 0 or not done.stdout.strip():
        raise SetupError(f"the exclude file of {clone} cannot be found: "
                         f"{done.stderr.strip()[:200]}")
    path = Path(done.stdout.strip())
    if not path.is_absolute():
        path = clone / path
    return add_lines(path, EXCLUDED, EXCLUDE_HEAD)


def add_lines(path: Path, lines: tuple[str, ...], head: str = ""
              ) -> list[str]:
    """Add those of *lines* missing from the exclude file at *path*, under
    *head*. The lines added. Setup runs outside the sandbox, and a session
    may write the clone's ``.git/info/``: never through a link it planted
    (here or for ``info/``; setup refuses a linked ``.git/`` first), nor
    into a pipe, a device or a file with a second name."""
    bad = (f"{path} is not a plain file with one name in a folder of the "
           f"clone's: make it one (or delete it), then run setup again")
    if path.parent.is_symlink():
        raise SetupError(bad)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT
                     | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o644)
    except OSError as exc:
        raise SetupError(f"{bad} ({type(exc).__name__})") from None
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(fd)
        raise SetupError(bad)
    with os.fdopen(fd, "r+", encoding="utf-8", errors="replace") as fh:
        text = fh.read(EXCLUDE_MAX)
        have = {line.strip() for line in text.splitlines()}
        new = [line for line in lines if line not in have]
        if new:
            if text and not text.endswith("\n"):
                fh.write("\n")
            fh.write(head + "".join(f"{line}\n" for line in new))
            log.info("added %s to %s", ", ".join(new), path)
    return new


def write_lines(clone: Path, repo: str, program: str,
                run: Run = subprocess.run) -> None:
    """Write the clone's two git config lines."""
    for key, value in ((PROJECT_KEY, repo), (PROGRAM_KEY, program)):
        done = git(clone, run, "config", "--local", key, value)
        if done.returncode != 0:
            raise SetupError(f"`git config {key}` failed in {clone}: "
                             f"{done.stderr.strip()[:200]}")


def _direct_url() -> dict[str, Any]:
    """What the installer noted of where this program came from (PEP
    610's ``direct_url.json``): empty when it noted nothing, as for one
    from an index, or the note cannot be read."""
    try:
        raw = importlib.metadata.distribution("tigerharness").read_text(
            "direct_url.json")
    except importlib.metadata.PackageNotFoundError:
        return {}
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def program_commit() -> str:
    """The commit of the project this program was built from, as the
    installer noted it; "" when it was not built from the project's own
    repository, or the note does not say."""
    info = _direct_url().get("vcs_info")
    commit = info.get("commit_id") if isinstance(info, dict) else None
    return commit if is_commit(commit) and not other_source() else ""


def editable() -> bool:
    """Is this program an editable install, such as a checkout's
    ``.venv``? Its code then changes with the checkout's branch, for every
    project the hook and the skill name it in."""
    info = _direct_url().get("dir_info")
    return isinstance(info, dict) and info.get("editable") is True


#: The project's own repository, the one place the helper's install
#: command (``helper.INSTALL``) builds from; :data:`PROJECT_SOURCE` in
#: lower case, as an installer notes it.
PROJECT_URL = "https://github.com/DingyuZhou/TigerHarness"
PROJECT_SOURCE = PROJECT_URL.lower()
#: The same as owner/name.
PROJECT_REPO = PROJECT_URL.removeprefix("https://github.com/")
#: The branch only the Operator merges into, by hand: what a helper renews
#: itself to (:mod:`.renew`).
MAIN = "main"


def other_source() -> str:
    """Where this program was built from, when that is not the project's
    own repository (:data:`PROJECT_SOURCE`) fetched with git by a branch
    or tag name, nor a package index (which notes nothing): a folder or
    file on this computer, a fork, an archive, a pull request's ref or a
    commit id (which GitHub serves from any fork through the project's
    address too), any of which a session may change; with the revision,
    for the project's own. A name is letters, digits and ``_./-``, not
    four or more hex digits alone, which may be a commit id. "" for
    those two, and for a commit id that a renewal installed, after it saw
    GitHub name it for the project's own branch (:func:`.renew.installed`:
    a note no session can write)."""
    data = _direct_url()
    if not data:
        return ""
    url, vcs = data.get("url"), data.get("vcs_info")
    if isinstance(url, str) and isinstance(vcs, dict):
        where = url.lower().removeprefix("git+").rstrip("/").removesuffix(
            ".git")
        revision = vcs.get("requested_revision") or ""
        if where == PROJECT_SOURCE and vcs.get("vcs") == "git":
            if (isinstance(revision, str) and "pull/" not in revision
                    and re.fullmatch(r"[A-Za-z0-9_./-]*", revision)
                    and not re.fullmatch(r"[0-9a-fA-F]{4,64}", revision)):
                return ""
            from .renew import installed
            if revision == vcs.get("commit_id") and revision in installed():
                return ""
            return f"{url} at {revision!r}"
    return url if isinstance(url, str) and url else "an unknown place"


def old_repo(root: Path) -> str:
    """The project the old place's trust file names; "" when there is
    none. One that cannot be read raises."""
    old = root / TRUST
    return load_config(old).repo if old.exists() else ""


def trust_file(clone: Path, root: Path | None = None,
               run: Run = subprocess.run) -> Path:
    """The trust file of the project the clone works for (ADR 0018,
    section 2, item 2): the one its git config line names, else the old
    place's, but only for a clone whose ``upstream`` names its project.
    :class:`SetupError` when neither is so."""
    root = root or config_root()
    line = local(clone, PROJECT_KEY, run)
    if line:
        if not is_repo(line):
            raise SetupError(f"this clone's git config names {line!r} as "
                             f"its project, which is no owner/name: run "
                             f"`tigerharness helper setup` in it")
        check_upstream(clone, line, run)
        here = folder(line, root)
        _half_moved(line, here, root, (here / TRUST).exists()
                    and old_repo(root).lower() == line.lower())
        return here / TRUST
    old = old_repo(root)
    if old and upstream(clone, run).lower() == old.lower():
        here = folder(old, root)
        _half_moved(old, here, root, (here / TRUST).exists())
        return root / TRUST
    raise SetupError("this clone names no project: run `tigerharness helper "
                     "setup` in it")


def _half_moved(repo: str, here: Path, root: Path, both: bool) -> None:
    """Refuse while a move of *repo*'s files from the old place into
    *here* stopped halfway, or while both places hold its trust file
    (ADR 0018, section 3)."""
    if (here / MOVING).exists():
        raise SetupError(f"moving {repo}'s files into {here} stopped "
                         f"halfway: run `tigerharness helper setup` in a "
                         f"clone of it, which finishes it")
    if both:
        raise SetupError(f"{repo} has a trust file in {here} and one in "
                         f"{root}, which an older tigerharness wrote. "
                         f"Remove one of {here / TRUST} and {root / TRUST}.")


#: Why a scan refuses when another project's private words cannot all be
#: read. It names no path: it may end up where that project's name must
#: not go.
UNREAD = ("a trust file (helper.json) or lead's list (helpers.json) of "
          "another project, in ~/.config/tigerharness/, cannot be read, so "
          "no text can be checked against its private words")


def _there(path: Path) -> bool:
    """Is there something at *path*? One that cannot be told raises
    (``Path.exists`` says no, on newer Pythons)."""
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        raise SetupError(UNREAD) from None
    return True


def _projects(root: Path) -> list[Path]:
    """Every project folder under *root*. A missing folder holds none;
    one that cannot be listed raises."""
    found = []
    try:
        owners = sorted((root / "projects").iterdir())
    except FileNotFoundError:
        return []
    except OSError:
        raise SetupError(UNREAD) from None
    for owner in owners:
        try:
            found += sorted(owner.iterdir())
        except (NotADirectoryError, FileNotFoundError):  # a stray file, or
            continue                                      # a dangling link
        except OSError:
            raise SetupError(UNREAD) from None
    return found


def word_places(root: Path) -> list[Path]:
    """Where :func:`other_words` reads under *root*: the project folders,
    the old place's trust file and lead's list, and ``forgotten/``. A
    helper's session may read them, and nothing else of *root* but its
    own project's folder (the adapter's sandbox)."""
    return [root / "projects", root / TRUST, root / LEAD, root / "forgotten"]


def closed_places(root: Path, own: Path) -> list[str]:
    """What Claude Code's Edit and Write tools may not change in *root*,
    as deny rules name them (a folder ends in ``/**``), for the project
    whose folder is *own*:

    - every project's trust file, lead's list and move marker, as
      patterns, so that a project set up later is closed too. (On Linux
      the sandbox takes no ``*`` inside a path: ``/sandbox`` warns of
      these three, and commands may not write there anyway.)
    - each other project's folder whole, as setup runs; one set up later
      is, once setup runs in this clone again. Only folders named as
      :func:`folder` names them: a stray name may not make a rule.
    - the old place's trust file and list, ``forgotten/`` and the lead's
      sign-in.

    Not *root* whole: Claude Code makes each Edit deny rule a write deny
    of its sandbox too, and that would close the lock files and
    ``working/`` that the helper's own commands write."""
    from .notebook import _same  # by the disk: a link, or another case
    every = root / "projects" / "*" / "*"
    others = [p for p in _projects(root) if not _same(p, own)
              and _OWNER.fullmatch(p.parent.name) and _NAME.fullmatch(p.name)]
    return [*(str(every / name) for name in (TRUST, LEAD, MOVING)),
            *(f"{p}/**" for p in others), str(root / TRUST), str(root / LEAD),
            f"{root / 'forgotten'}/**", f"{root / LEAD_GH}/**"]


def other_words(own: Path | None,
                root: Path | None = None) -> tuple[str, ...]:
    """The private words of every trust file and lead's list of this user
    but the trust file *own* (ADR 0018, section 2): those in the project
    folders, the old place and ``forgotten/``. No post or push of one
    project may hold another's either. A file or folder that cannot be
    read raises: the scan refuses rather than skip it. In the old place,
    the small file a lead's list leaves when it moves holds none
    (:func:`.lead.old_list`)."""
    from .lead import load_lead, old_list
    root = root or config_root()
    folders = _projects(root)
    trusts = [p / TRUST for p in folders]
    trusts += [root / TRUST, root / "forgotten" / TRUST]
    leads = [p / LEAD for p in folders]
    words: list[str] = []
    mine = own.resolve() if own else None
    try:
        for path in trusts:
            if _there(path) and path.resolve() != mine:
                words += load_config(path).private_words
        for path in leads:
            if _there(path):
                words += load_lead(path).private_words
        old = old_list(root / LEAD) if _there(root / LEAD) else None
        words += old.private_words if old else ()
    except (SetupError, OSError):
        raise SetupError(UNREAD) from None
    return tuple(dict.fromkeys(words))
