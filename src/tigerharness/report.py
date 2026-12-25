"""``tigerharness report``: a bug report on tigerharness, ready to post.

An issue on the public repository is how a team tells the people who make
tigerharness that it broke. The report starts as a file a session wrote: its
first line is the title, the rest says what happened, the command and its
error. This command adds the versions, takes out what must not go public
(:func:`scrub`), shows what is left, and prints a link that opens GitHub's
new-issue page filled in. **A person reads it there and submits it**: this
command sends nothing and asks nothing of the network, so no team needs a
GitHub token and no session can post a team's text by itself.

What it takes out is what a machine can know: keys and tokens, the values of
the ``.env`` files, home folders, the user name, email addresses. A project's
name or a customer's is for the person to see, which is why the text is shown.
"""
from __future__ import annotations

import argparse
import logging
import os
import platform
import re
import sys
import urllib.parse
from collections import Counter
from pathlib import Path

from ._version import describe
from .helpers.github import TOKEN_HEADS, clean, leaks
from .helpers.lead import COMMON_USERS, _user_name
from .helpers.project import PROJECT_URL

log = logging.getLogger("tigerharness.report")

NEW_ISSUE = f"{PROJECT_URL}/issues/new"
#: GitHub's private form for a security hole.
PRIVATE = f"{PROJECT_URL}/security/advisories/new"

#: The longest link. GitHub refuses an address of about 8,000 characters,
#: and its sign-in page carries the whole address once more.
LINK_MAX = 6000
#: The most of a report read, in bytes: far more than fits in a link.
FILE_MAX = 64 * 1024
TITLE_MAX = 200

#: A value shorter than this is no secret ("true", a port).
SECRET_MIN = 8
#: What the name of an environment variable that holds a secret contains.
SECRET_NAMES = ("TOKEN", "SECRET", "PASSWORD", "PASSWD", "KEY", "CREDENTIAL")
#: User names that are words of a report on tigerharness.
NO_USERS = {"claude", "codex", "tigerharness"}
ENV_FILES = ("configs/.env", ".env", ".env.local")

# Every pattern has a bounded length, so a long line costs no more than its
# length times that bound.
_TOKEN = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    + "|".join(map(re.escape, (*TOKEN_HEADS, "sk-", "eyJ", "AIza", "hf_",
                               "npm_", "pypi-")))
    + r")[A-Za-z0-9_-]{16,}(?:\.[A-Za-z0-9_-]{4,}){0,2}")
_LOGIN = re.compile(r"://[^\s/@]{1,512}@")
_BEARER = re.compile(r"(?i)\b(bearer|basic) [A-Za-z0-9+/=._~-]{16,}")
_HOME = re.compile(r"/(?:home|Users)/[A-Za-z0-9._-]{1,64}")
_EMAIL = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}"
                    r"@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){1,8}")
#: Not addresses, though they look like one: a systemd unit's name
#: (``claude-drive-team@job.service``) and git's own login.
_NOT_EMAIL = (".service", ".timer", ".scope", ".slice", ".socket", ".path")

FORM = """

**What happened, and what I expected:**


**The command:**


**Its error, or the lines of the log:**

"""


def _values(path: Path) -> list[str]:
    """The values in a ``.env`` file."""
    found = []
    for line in path.read_text(errors="replace").splitlines():
        name, eq, value = line.strip().partition("=")
        if eq and not name.startswith("#"):
            found += [value.strip().strip("\"'"),
                      value.split(" #")[0].strip().strip("\"'")]
    return found


def secrets(cwd: Path) -> tuple[list[str], list[str]]:
    """What must never be in a report: the values in the ``.env`` files of
    *cwd* and of each folder above it, and of the environment's variables
    named like a secret. The longest first. Also the files that could not be
    read, whose values nobody looked for."""
    found = [v for k, v in os.environ.items()
             if any(word in k.upper() for word in SECRET_NAMES)]
    unread = []
    paths = [folder / name for folder in (cwd, *cwd.parents)
             for name in ENV_FILES]
    if os.environ.get("TIGERHARNESS_SLACK_ENV"):
        paths.append(Path(os.environ["TIGERHARNESS_SLACK_ENV"]))
    for path in paths:
        try:
            if path.is_file():
                found += _values(path)
        except OSError as exc:
            log.warning("report: %s could not be read (%s)", path,
                        type(exc).__name__)
            unread.append(str(path))
    return (sorted({v for v in found if len(v) >= SECRET_MIN}, key=len,
                   reverse=True), unread)


def _team(cwd: Path) -> Path | None:
    """The team folder *cwd* is in, if any."""
    return next((f for f in (cwd, *cwd.parents)
                 if (f / "configs" / "personas.yaml").is_file()), None)


def scrub(text: str, cwd: Path, private: list[str]) -> tuple[str, Counter]:
    """*text* without what must not go public, each find replaced by a word
    in brackets that says what stood there (square ones: GitHub hides a
    `<word>` as a tag it does not know), and how many of each."""
    took: Counter = Counter()

    def swap(pattern: re.Pattern, new, what: str) -> None:
        nonlocal text
        text, n = pattern.subn(new, text)
        if n:
            took[what] += n

    for value in private:
        swap(re.compile(re.escape(value)), "[secret]", "a secret's value")
    swap(_TOKEN, "[token]", "a token")
    swap(_LOGIN, "://[login]@", "a login in an address")
    swap(_BEARER, r"\1 [token]", "a token")
    team = _team(cwd)
    if team is not None:
        swap(re.compile(re.escape(str(team)) + r"(?![A-Za-z0-9_-])"),
             "[team]", "the team's folder")
    if Path.home().parent != Path.home():
        swap(re.compile(re.escape(str(Path.home())) + r"(?![A-Za-z0-9_-])"),
             "~", "a home folder")
    swap(_HOME, "~", "a home folder")

    def address(m: re.Match) -> str:
        if m[0].startswith("git@") or m[0].endswith(_NOT_EMAIL):
            return m[0]
        took["an email address"] += 1
        return "[email]"

    text = _EMAIL.sub(address, text)
    user = _user_name()
    if user.casefold() not in COMMON_USERS | NO_USERS:
        swap(re.compile(r"(?<![A-Za-z0-9_])" + re.escape(user)
                        + r"(?![A-Za-z0-9_])"), "[user]", "the user name")
    return text, took


def where() -> str:
    """The versions a report needs."""
    return (f"{describe()}; Python {platform.python_version()}; "
            f"{platform.platform()}")


def link(title: str, body: str) -> str:
    asked = {"title": title} if title else {}
    return f"{NEW_ISSUE}?{urllib.parse.urlencode({**asked, 'body': body})}"


def _refuse(why: str) -> int:
    print(f"tigerharness report: {why}", file=sys.stderr)
    log.info("report: refused")
    return 1


def report(path: Path, cwd: Path) -> int:
    try:
        with path.open("rb") as fh:
            raw = fh.read(FILE_MAX + 1)
    except OSError as exc:
        return _refuse(f"cannot read {path}: {exc.strerror}")
    if len(raw) > FILE_MAX:
        return _refuse(f"{path} is over {FILE_MAX // 1024} KB: keep the "
                       "command and the end of its error")
    private, unread = secrets(cwd)
    text, took = scrub(clean(raw.decode(errors="replace"), FILE_MAX), cwd,
                       private)
    left = leaks(text)
    if left:
        return _refuse(f"{path}: {', '.join(left)}. Take it out, then run "
                       "this again")
    title, _, body = text.strip().partition("\n")
    title, body = title.lstrip("# ").strip(), body.strip()
    if not title or not body:
        return _refuse(f"{path} needs a title in its first line, and under "
                       "it what happened, the command and its error")
    if len(title) > TITLE_MAX:
        return _refuse(f"the title, the first line of {path}, is over "
                       f"{TITLE_MAX} characters: shorten it")
    body = f"{body}\n\n---\n{where()}"
    url = link(title, body)
    if len(url) > LINK_MAX:
        return _refuse(
            f"the report is too long for a link: {len(url)} characters, once "
            f"written as an address, of at most {LINK_MAX}. Shorten {path}: "
            "the command and the end of its error are enough")
    print("This is what everybody will be able to read:\n")
    print(f"# {title}\n\n{body}\n")
    print("Taken out: " + (", ".join(f"{what} ({n}x)" for what, n
                                     in sorted(took.items()))
                           or "nothing") + ".")
    for name in unread:
        print(f"careful: {name} could not be read, so its values were not "
              "looked for.")
    print(f"Still a private name in it, or words of the team's work? Change "
          f"{path} and run this again.\n")
    print("Nothing was sent. To post it, a person opens this link, reads the "
          "page and submits it:\n")
    print(f"{url}\n")
    _say_private()
    log.info("report: a link of %d characters, %d things taken out",
             len(url), sum(took.values()))
    return 0


def _say_private() -> None:
    print("A security hole goes to nobody but the project's maintainers. Do "
          f"not open the link above; use {PRIVATE}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tigerharness report",
        description="A bug report on tigerharness: a link that opens "
                    "GitHub's new-issue page filled in, for a person to read "
                    "and submit. Sends nothing by itself.")
    parser.add_argument(
        "file", nargs="?", type=Path,
        help="the report: a title in the first line, then what happened, the "
             "command and its error. Keys, .env values, home folders, the "
             "user name and email addresses are taken out of what is shown "
             "and linked; the file stays as it is. Without a file, the link "
             "opens an empty form with the versions in it")
    args = parser.parse_args(argv)
    if args.file is not None:
        return report(args.file, Path.cwd())
    body = f"{FORM}---\n{where()}"
    print("Open this link, fill the page in and submit it. Everybody can "
          "read it there, so leave out names, keys and private text:\n")
    print(f"{link('', body)}\n")
    _say_private()
    log.info("report: the empty form's link")
    return 0
