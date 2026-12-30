"""The commits: fetched, shown to a person, and written out byte for byte.

A commit is hostile too. So git only fetches and reads here. It never checks
out: a checkout follows what the commit's own ``.gitattributes`` says (line
ends, encodings, filters) and makes links. `Repository.write_out` writes the
files itself, from the objects of one commit id. That id is looked up once,
before a person sees it, so a branch that moves later changes nothing.
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unicodedata
from pathlib import Path
from typing import NamedTuple

from .requests import Failed, Refused, clean
from .vm import run, small_environment

#: The most a commit may hold.
MOST_FILES = 50_000
MOST_BYTES = 500_000_000

#: How long a fetch may take, in seconds: the first one brings all there is.
FIRST, NEXT = 1800, 300

_COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_LINK, _MODULE = "120000", "160000"
#: The commit asked for last. Never a name that the machine chose.
_ASKED = "refs/line/asked"


class File(NamedTuple):
    """One file of a commit."""
    mode: str
    blob: str
    size: int


class Repository:
    """The settings' repository, with a copy of it in *folder*. Of a commit
    only what is in its folder *site* counts: nothing else is shown to a
    person, and nothing else is written out."""

    def __init__(self, url: str, folder: Path, site: str = ".") -> None:
        self.url, self.folder, self.site = url, folder, site

    def _git(self, *words: str, own: bool = False, seconds: float = 60,
             most: int = 20_000_000) -> bytes:
        """What git says to *words*. Only with *own* does it read the user's
        git settings: a fetch may need their sign-in."""
        env = small_environment(
            "SSH_AUTH_SOCK", "https_proxy", "HTTPS_PROXY", "all_proxy",
            "ALL_PROXY", "no_proxy", "NO_PROXY")
        env.update(GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0",
                   GIT_ALLOW_PROTOCOL="https:ssh:file", LC_ALL="C")
        if not own:
            env.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
                       GIT_ALLOW_PROTOCOL="none")
        code, out, err = run(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "gc.auto=0",
             "-c", "maintenance.auto=false", "-c", "fetch.fsckObjects=true",
             "-c", "core.fsmonitor=false", "--no-replace-objects",
             f"--git-dir={self.folder}", *words],
            seconds=seconds, most=most, env=env)
        if code:
            why = err.decode("utf-8", "replace").strip().splitlines()
            raise Failed(f"git {words[0]} failed: the log on the Mac says why",
                         why[-1] if why else f"exit {code}")
        return out

    def empty(self) -> bool:
        """Whether nothing was fetched yet."""
        try:
            return not self._git("for-each-ref", "--count=1")
        except Failed:
            return True

    def fetch(self, branch: str) -> str:
        """The id of the commit *branch* is at now. *branch* is one of the
        settings' own."""
        seconds = FIRST if self.empty() else NEXT
        # Each time: it mends a copy that a Ctrl-C left half made.
        self._git("init", "--quiet", "--bare")
        self._git("fetch", "--quiet", "--no-tags", "--no-recurse-submodules",
                  "--no-write-fetch-head", "--", self.url,
                  f"+refs/heads/{branch}:{_ASKED}", own=True,
                  seconds=seconds)
        commit = self._git("rev-parse", "--verify", f"{_ASKED}^{{commit}}")
        found = commit.decode("ascii").strip()
        if not _COMMIT.fullmatch(found):
            raise Failed("git rev-parse did not give a commit")
        return found

    def has(self, commit: str) -> bool:
        """Whether *commit* is in the copy (a deleted copy has none)."""
        try:
            return self._git("cat-file", "-t", commit).strip() == b"commit"
        except Failed:
            return False

    def files(self, commit: str) -> dict[bytes, File]:
        """The site's files in *commit*, by their path."""
        files = {}
        listing = self._git("ls-tree", "-r", "-l", "-z", "--full-tree", commit)
        for line in listing.split(b"\0")[:-1]:
            facts, _, path = line.partition(b"\t")
            mode, _, blob, size = facts.decode("ascii").split()
            if _in(path, self.site):
                files[path] = File(mode, blob, 0 if size == "-" else int(size))
        if len(files) > MOST_FILES:
            raise Refused(f"the commit has more than {MOST_FILES} files")
        if sum(f.size for f in files.values()) > MOST_BYTES:
            raise Refused(f"the commit has more than {MOST_BYTES} bytes")
        return files

    def nothing(self) -> str:
        """The id of the empty tree, to compare a first commit with."""
        return self._git("hash-object", "-t", "tree", "--stdin").decode(
            "ascii").strip()

    def changes(self, commit: str, last: str | None) -> list[tuple[str, str]]:
        """What *commit*'s site has that *last*'s had not: what happened to a
        file, and its path."""
        new = self.files(commit)
        old = self.files(last) if last else {}
        found = []
        for path in sorted(new.keys() | old.keys()):
            if new.get(path) == old.get(path):
                continue
            what = ("deleted" if path not in new else
                    "new" if path not in old else "changed")
            kind = {_LINK: " link", _MODULE: " submodule"}.get(
                new[path].mode, "") if path in new else ""
            found.append((what + kind,
                          path.decode("utf-8", "backslashreplace")))
        return found

    def about(self, commit: str) -> dict[str, str]:
        """Who says they made *commit*, when, and its first line."""
        out = self._git("log", "-1", "--no-show-signature", "--format="
                        "%an <%ae>%x00%cn <%ce>%x00%cI%x00%s", commit, "--")
        words = out.decode("utf-8", "replace").rstrip("\n").split("\0")
        return dict(zip(("author", "committer", "date", "subject"),
                        words, strict=True))

    def people(self, commit: str, last: str) -> tuple[int, list[str]]:
        """How many commits *commit* brings after *last*, and their authors."""
        out = self._git("log", "--no-show-signature", "-z",
                        "--format=%an <%ae>", f"{last}..{commit}", "--")
        names = [x for x in out.decode("utf-8", "replace").split("\0") if x]
        return len(names), sorted(set(names))

    def write_out(self, commit: str, folder: Path) -> None:
        """Write the site's files in *commit* into the new *folder*. Links become
        small files that hold their target; submodules stay out."""
        files = {path: file for path, file in self.files(commit).items()
                 if file.mode != _MODULE}
        _refuse_bad_names(files)
        folder.mkdir(mode=0o700)
        with tempfile.TemporaryFile() as asked, \
                tempfile.TemporaryFile() as given:
            asked.write("".join(f"{f.blob}\n" for f in files.values())
                        .encode("ascii"))
            asked.seek(0)
            done = subprocess.run(
                ["git", f"--git-dir={self.folder}", "--no-replace-objects",
                 "cat-file", "--batch"], stdin=asked, stdout=given,
                stderr=subprocess.DEVNULL, timeout=300,
                env={"PATH": os.environ.get("PATH", os.defpath),
                     "GIT_CONFIG_GLOBAL": "/dev/null",
                     "GIT_CONFIG_NOSYSTEM": "1"})
            if done.returncode:
                raise Failed("git cat-file could not read the commit")
            given.seek(0)
            for path, file in files.items():
                if given.readline().split() != [
                        file.blob.encode(), b"blob", b"%d" % file.size]:
                    raise Failed("git cat-file gave another file")
                _write(os.path.join(os.fsencode(folder), path),
                       given.read(file.size),
                       0o700 if file.mode == "100755" else 0o600)
                given.read(1)


def _in(path: bytes, folder: str) -> bool:
    """Whether *path* is in *folder*; ``.`` is the whole repository."""
    return folder == "." or path.startswith(folder.encode() + b"/")


def _refuse_bad_names(paths: dict[bytes, File]) -> None:
    """A path that leaves its folder, or two that a Mac takes for one."""
    seen: dict[str, bytes] = {}
    for path in paths:
        parts = path.split(b"/")
        if any(p in (b"", b".", b"..") or p.lower() == b".git" for p in parts):
            raise Refused("the commit has a file name that is not allowed")
        for n in range(1, len(parts) + 1):
            part = b"/".join(parts[:n])
            same = unicodedata.normalize(
                "NFD", part.decode("utf-8", "surrogateescape")).casefold()
            if seen.setdefault(same, part) != part:
                raise Refused("the commit has two names that differ only in "
                              "upper and lower case")


def _write(path: bytes, data: bytes, mode: int) -> None:
    """A new file, never one that is there or that a link leads to."""
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     mode)
    except OSError:
        raise Refused("the commit has a file name this Mac cannot hold"
                      ) from None
    with os.fdopen(fd, "wb") as file:
        file.write(data)
