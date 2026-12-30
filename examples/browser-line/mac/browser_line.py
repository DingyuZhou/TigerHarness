#!/usr/bin/env python3
"""Lets a virtual machine test a site in this Mac's own Safari or Chrome.

Run it in the Mac's Terminal: ``python3 browser_line.py``. It reads
``settings.toml`` next to it, asks the machine for requests, and starts a
commit it has not run before only after you type yes. Ctrl-C ends it, the site
and the browser. README.md has the steps, and what this does not protect.
"""
from __future__ import annotations

import sys

if sys.version_info < (3, 11):
    sys.exit("This needs Python 3.11 or newer: brew install python, then run "
             "it again with that python3.")

import base64
import contextlib
import fcntl
import json
import os
import re
import select
import shlex
import shutil
import signal
import socket
import subprocess
import tempfile
import termios
import time
import tomllib
import traceback
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from line_browser import Browser, Left, Wanted
from line_chrome import Chrome
from line_git import Repository
from line_requests import Failed, Refused, clean, fit, is_branch, read
from line_safari import Safari
from line_vm import STOPS, Machine, no_stop_yet, stop, stop_now

#: How long the question for a yes waits, in seconds.
QUESTION = 300
#: How many files the question lists. All of it has to fit in a window of 24
#: rows: nobody reads what has scrolled away.
LISTED = 6
#: So many requests that are not allowed, and the program ends.
MOST_REFUSED = 50
#: The time for one step in the browser, in seconds.
STEP = 60
#: The browsers, by their names in the settings and in a request.
BROWSERS: dict[str, type[Browser]] = {"safari": Safari, "chrome": Chrome}


class Settings(NamedTuple):
    """``settings.toml``, checked."""
    way: str
    name: str
    box: str
    vm_folder: str
    repository: str
    branches: list[str]
    site_folder: str
    command: list[str]
    address: str
    others: list[str]
    database_variable: str
    database: str
    environment: dict[str, str]
    folder: Path
    browsers: list[str]
    programs: dict[str, str]
    window: str
    size: tuple[int, int]
    minutes: int


_PLAIN_PATH = r"/[A-Za-z0-9._/-]+"
_RULES = {
    "vm": {
        "way": r"limactl|ssh",
        "name": r"[A-Za-z0-9][A-Za-z0-9._@-]*",
        "box": _PLAIN_PATH,
        "folder": _PLAIN_PATH,
    },
    "site": {
        "repository": r"(https://|ssh://|file:///|[A-Za-z0-9._]+@)[!-~]+",
        "branches": None,
        "folder": r"[A-Za-z0-9._-][A-Za-z0-9._/-]*",
        "command": None,
        "address": r"http://(localhost|127\.0\.0\.1):[1-9][0-9]{1,4}",
        "others": None,
        "database_variable": r"[A-Z][A-Z0-9_]*",
        "database": r"[^\0]+",
        "environment": None,
    },
    "mac": {
        "folder": r"[~/][^\0]*",
        "browser": None,
        "driver": r"/[^\0]+",
        "chrome": r"/[^\0]+",
        "window": r"hidden|shown",
        "size": None,
        "minutes": None,
    },
}
#: What a settings file from before Chrome does not have yet.
_NEWER = {
    "site": {"others": []},
    "mac": {"browser": ["safari", "chrome"], "window": "hidden",
            "size": [1440, 900], "chrome": "/Applications/Google Chrome.app"
                                           "/Contents/MacOS/Google Chrome"},
}
_OTHER = re.compile(r"(https?://[a-z0-9][a-z0-9.-]*)(:[1-9][0-9]{0,4})?")


def _is_port(digits: str) -> bool:
    return int(digits) < 1 << 16


def _home(text: str) -> str:
    return os.path.expanduser(text) if text.startswith("~/") else text


def load(path: Path) -> Settings:
    """The settings in *path*; `ValueError` names what is wrong in it."""
    with path.open("rb") as file:
        found = tomllib.load(file)
    if set(found) != set(_RULES):
        raise ValueError(f"it needs the tables {', '.join(_RULES)}, no others")
    for table, rules in _RULES.items():
        if isinstance(found[table], dict):
            found[table] = {**_NEWER.get(table, {}), **found[table]}
        if not isinstance(found[table], dict) \
                or set(found[table]) != set(rules):
            raise ValueError(f"[{table}] needs {', '.join(rules)}, no others")
        for key, rule in rules.items():
            value = found[table][key]
            if rule and not (isinstance(value, str)
                             and re.fullmatch(rule, value)):
                raise ValueError(f"[{table}] {key} is not allowed: {value!r}")
    vm, site, mac = found["vm"], found["site"], found["mac"]
    if not _is_port(site["address"].rpartition(":")[2]):
        raise ValueError("[site] address has no such port: "
                         f"{site['address']!r}")
    for key, fits in (("branches", is_branch), ("command", bool)):
        value = site[key]
        if not isinstance(value, list) or not value \
                or not all(isinstance(x, str) and fits(x) for x in value):
            raise ValueError(f"[site] {key} is not allowed: {value!r}")
    if ".." in site["folder"].split("/"):
        raise ValueError("[site] folder must stay in the repository")
    environment = site["environment"]
    if not isinstance(environment, dict) \
            or not all(isinstance(x, str) for x in environment.values()):
        raise ValueError("[site.environment] takes texts only")
    if isinstance(mac["browser"], str):
        mac["browser"] = [mac["browser"]]
    for table, key, fits, why in (
            (site, "others", lambda x: isinstance(x, str)
             and (o := _OTHER.fullmatch(x))
             and _is_port((o[2] or ":443")[1:]), "a list of addresses such as "
             "https://fonts.example.com, without a path"),
            (mac, "browser", lambda x: isinstance(x, str) and x in BROWSERS,
             f"one of {', '.join(BROWSERS)}, or a list of them"),
            (mac, "size", lambda x: type(x) is int and 200 <= x <= 8000,
             "[width, height], each 200 to 8000")):
        value = table[key]
        if not isinstance(value, list) or not all(map(fits, value)) \
                or key == "browser" and not value \
                or key == "size" and len(value) != 2:
            raise ValueError(f"{key} is not allowed: {value!r}. It has to be "
                             f"{why}")
    if type(mac["minutes"]) is not int or not 1 <= mac["minutes"] <= 240:
        raise ValueError("[mac] minutes must be 1 to 240")
    return Settings(
        vm["way"], vm["name"], vm["box"], vm["folder"], site["repository"],
        site["branches"], os.path.normpath(site["folder"]), site["command"],
        site["address"], [_as_asked(x) for x in site["others"]],
        site["database_variable"], _home(site["database"]), environment,
        Path(_home(mac["folder"])), mac["browser"],
        {"safari": mac["driver"], "chrome": mac["chrome"]}, mac["window"],
        tuple(mac["size"]), mac["minutes"])


def _as_asked(address: str) -> str:
    """*address* as a browser writes it: without the usual port."""
    host, port = _OTHER.fullmatch(address).groups()
    usual = ":443" if host.startswith("https:") else ":80"
    return host + (port if port and port != usual else "")


def site_environment(settings: Settings, mine: dict[str, str]) -> dict[str, str]:
    """All that the site gets: a small environment of its own. `Refused` when
    the settings' extra variables, or *mine* (the Terminal's), name another
    database than the one allowed."""
    name = settings.database_variable
    for where, given in (("[site.environment]", settings.environment),
                         ("the Terminal's environment", mine)):
        if _home(given.get(name, settings.database)) != settings.database:
            raise Refused(f"the database address in {where} ({name}) is not "
                          "the one the settings allow")
    return {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
            "LANG": "en_US.UTF-8", **settings.environment,
            name: settings.database}


def someone_at(address: str) -> bool:
    """Whether a program answers at *address*, on either loopback address."""
    port = int(address.rpartition(":")[2])
    for host in ("127.0.0.1", "::1"):
        with contextlib.suppress(OSError), \
                socket.create_connection((host, port), timeout=2):
            return True
    return False


class Book:
    """What is told: each line on the screen and in ``log.txt``, made
    harmless first."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / "log.txt"

    def tell(self, text: str) -> None:
        """One line, with the time. The screen gets what fits in a row."""
        now = f"{datetime.now():%Y-%m-%d %H:%M:%S}  "
        with open(self.path, "a", encoding="utf-8",
                  opener=lambda p, f: os.open(p, f, 0o600)) as log:
            log.write(f"{now}{clean(text, 1000)}\n")
        self.show(now, text)

    @staticmethod
    def show(own: str = "", theirs: str = "") -> None:
        """For the screen alone: words of this program or of the settings, as
        they are, and then others', never past the end of the row."""
        room = shutil.get_terminal_size().columns - len(own) - 1
        print(own + fit(theirs, max(room, 10)), flush=True)


def _some(number: int, what: str) -> str:
    return f"{number} {what}{'' if number == 1 else 's'}"


def typed(question: str, seconds: float) -> str | None:
    """What the person at the keyboard types after *question*, or None when
    nothing comes in time. Keys typed before it do not count."""
    keys = sys.stdin.fileno()
    termios.tcflush(keys, termios.TCIFLUSH)
    print(question, end=" ", flush=True)
    if not select.select([keys], [], [], seconds)[0]:
        print("(no answer in time: this question is over)", flush=True)
        return None
    return os.read(keys, 1024).decode("utf-8", "replace").strip()


class Allowed:
    """The commits that got a yes, the last one last, in ``allowed.json``. A
    yes is for a commit of one repository, started by one command."""

    def __init__(self, folder: Path, settings: Settings) -> None:
        self.path = folder / "allowed.json"
        self._for = {"repository": settings.repository,
                     "folder": settings.site_folder,
                     "command": settings.command}

    def _read(self) -> list[dict]:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []

    def commits(self) -> list[str]:
        """The commits that may run without a question."""
        return [x["commit"] for x in self._read()
                if {k: x[k] for k in self._for} == self._for]

    def add(self, commit: str) -> None:
        """Note the yes for *commit*."""
        now = f"{datetime.now():%Y-%m-%d %H:%M:%S}"
        new = [*self._read(), {"commit": commit, "when": now, **self._for}]
        fresh = self.path.with_suffix(".new")
        fresh.write_text(json.dumps(new, indent=1), encoding="utf-8")
        os.replace(fresh, self.path)


class Line:
    """The whole program: one test at a time."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.book = Book(settings.folder)
        self.machine = Machine(settings.way, settings.name, settings.box,
                               settings.vm_folder)
        self.commits = Repository(settings.repository,
                                  settings.folder / "commits.git",
                                  settings.site_folder)
        self.allowed = Allowed(settings.folder, settings)
        self.said_no: set[str] = set()
        self.asked = ""  # the commit of the last question
        self.away = False  # nobody answered it
        self.refused = 0
        self.site: subprocess.Popen | None = None
        self.browser: Browser | None = None
        self.run: Path | None = None
        self.over = 0.0

    # One test: the commit, the yes, the site, the browser.

    def last(self) -> str | None:
        """The last commit that got a yes and is still here."""
        return next((c for c in reversed(self.allowed.commits())
                     if self.commits.has(c)), None)

    def ask(self, commit: str, branch: str) -> bool:
        """Show *commit* to the person at the Mac, and whether they said yes.
        `Failed` when nobody answers. What the commit says is never the end of
        a question, and never more than a row."""
        show, git, folder = (self.book.show, self.commits,
                             self.settings.site_folder)
        if self.away:
            # Whoever comes back may take the new question for that one.
            show()
            show(f"The question about commit {self.asked[:12]} is over. A new "
                 "one is about "
                 + ("the same commit." if commit == self.asked else
                    f"ANOTHER COMMIT, {commit[:12]}."))
            self._typed("Press Enter to see it:")
        self.asked = commit  # from here on it is the one they saw
        last = self.last()
        about, changes = git.about(commit), git.changes(commit, last)
        show()
        show(f"NEW: the machine asks to run commit {commit}")
        show(f"  of branch {branch} of {self.settings.repository}")
        # What the commit says about itself, true or not.
        show("  it says it is by: ", about["author"])
        show("  it says it does:  ", about["subject"])
        if last:
            count, people = git.people(commit, last)
            show(f"  {_some(count, 'commit')} since your last yes ({last[:12]}), by:")
            for name in people[:2]:
                show("    ", name)
            if len(people) > 2:
                show(f"    AND {len(people) - 2} MORE PEOPLE")
        show(f"  {_some(len(changes), 'file')} in {folder} "
             + ("changed since then:" if last else "(your first yes: nothing "
                "to compare with):"))
        for what, path in changes[:LISTED]:
            show(f"    {what:<8} ", path)
        hidden = len(changes) - LISTED
        if hidden > 0:
            show(f"    AND {hidden} MORE, NOT SHOWN HERE")
        where = "" if folder == "." else f" -- {shlex.quote(folder)}"
        show("  To read what is in them, in another Terminal window:")
        show(f"    git --git-dir={shlex.quote(str(git.folder))} diff --text "
             f"{last or git.nothing()} {commit}{where} | cat -v | less")
        show("  Yes runs this, with all your rights on this Mac: "
             f"{shlex.join(self.settings.command)}")
        return self._typed("Type yes to run it, anything else for no:") == "yes"

    def _typed(self, question: str) -> str:
        """The person's answer; `Failed` when there is none."""
        self.away = True
        answer = typed(question, QUESTION)
        if answer is None:
            raise Failed("nobody at the Mac answered in "
                         f"{QUESTION // 60} minutes: ask again")
        self.away = False
        return answer

    def begin(self, branch: str, browser: str) -> str:
        """Start *branch*'s commit and *browser* on it."""
        settings = self.settings
        if branch not in settings.branches:
            raise Refused(f"branch {branch} is not in the settings")
        if browser not in settings.browsers:
            raise Refused(f"the browser {browser} is not in the settings")
        self.end("another test begins")
        environment = site_environment(settings, dict(os.environ))
        commit = self.commits.fetch(branch)
        if commit in self.said_no:
            raise Refused("the person at the Mac said no to this commit")
        if not self.commits.files(commit):
            # Asked before the yes, by git's exact names: a Mac's disk takes
            # Site for site, and the command to read it would show nothing.
            raise Failed(f"the commit has no folder {settings.site_folder}")
        last = self.last()
        if last and not self.commits.changes(commit, last):
            if commit != last:
                self.book.tell(f"no question: the site in commit {commit} is "
                               f"the same as in {last}, which got your yes")
        elif commit not in self.allowed.commits():
            if not self.ask(commit, branch):
                self.said_no.add(commit)
                raise Refused("the person at the Mac did not say yes")
            self.allowed.add(commit)
            self.book.tell(f"yes to commit {commit}")
        if someone_at(settings.address):
            raise Failed(f"another program is at {settings.address} on the "
                         "Mac already: it has to stop first")
        self.over = time.monotonic() + settings.minutes * 60
        self.run = Path(tempfile.mkdtemp(prefix="run-", dir=settings.folder))
        self.commits.write_out(commit, self.run / "site")
        place = self.run / "site" / settings.site_folder
        (self.run / "home").mkdir()
        environment.setdefault("HOME", str(self.run / "home"))
        environment.setdefault("TMPDIR", str(self.run / "home"))
        with open(settings.folder / "site.log", "wb") as log:
            try:
                with no_stop_yet():
                    self.site = subprocess.Popen(
                        settings.command, cwd=place, env=environment,
                        stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                        start_new_session=True)
            except OSError:
                raise Failed("the site's command does not start") from None
        end = time.monotonic() + 30
        while not someone_at(settings.address):
            if self.site.poll() is not None or time.monotonic() > end:
                break
            time.sleep(0.1)
        if self.site.poll() is not None or time.monotonic() > end:
            raise Failed("the site did not start: site.log on the Mac says "
                         "more")
        self.browser = BROWSERS[browser](Wanted(
            settings.programs[browser], settings.address,
            tuple(settings.others), settings.size, settings.window == "shown",
            self.run / "browser"))
        self.browser.wanted.folder.mkdir()
        self.browser.until = time.monotonic() + STEP
        # Once as soon as its window is there, and again if it comes late.
        with self.browser.behind():
            with self.browser.behind():
                self.browser.start()
            self.browser.open("/")
        if self.site.poll() is not None:  # so somebody else answered there
            raise Failed("the site ended at once: site.log on the Mac says "
                         "more")
        width, height = self.browser.size
        return (f"commit {commit[:12]} of {branch} runs in "
                f"{self.browser.name}, and / is open"
                + ("" if (width, height) == settings.size else
                   f". The window became {width} x {height}, not "
                   f"{settings.size[0]} x {settings.size[1]}"))

    def end(self, why: str) -> None:
        """End the browser and the site, if any, and tidy up."""
        if self.run is None:
            return
        try:
            if self.browser is not None:
                self.browser.stop()
        finally:
            if self.site is not None:
                stop(self.site, 5)
            for _ in range(50):  # what is just ending may still write there
                shutil.rmtree(self.run, ignore_errors=True)
                if not self.run.exists():
                    break
                time.sleep(0.1)
            else:
                self.book.tell(f"could not delete {self.run}: do it by hand")
            self.site = self.browser = self.run = None
            self.book.tell(f"the test is over: {why}")

    def watch(self) -> None:
        """Between requests: end a test whose time is up, whose site is gone,
        or whose page went elsewhere by itself."""
        if self.browser is None or self.site is None:
            return
        if time.monotonic() > self.over:
            self.end(f"{self.settings.minutes} minutes are up")
        elif self.site.poll() is not None:
            self.end("the site ended")
        else:
            self.browser.until = time.monotonic() + 15
            try:
                self.browser.check()
            except Left as left:
                self.end(f"the page went to {left}")
            except Failed as failed:
                self.end(str(failed))

    # The requests.

    def do(self, request: dict[str, str]) -> tuple[str, str]:
        """What *request* gives: words, and a picture or nothing."""
        verb = request["do"]
        if verb == "test":
            try:
                return self.begin(request["branch"], request.get(
                    "browser", self.settings.browsers[0])), ""
            except BaseException:
                self.end("it did not start")
                raise
        if verb == "done":
            self.end("done")
            return "the site and the browser are closed", ""
        self.watch()
        if self.browser is None:
            raise Failed("no test runs now: ask for one with test BRANCH")
        self.browser.until = min(time.monotonic() + STEP, self.over + 1)
        fields = {k: v for k, v in request.items() if k != "do"}
        given = getattr(self.browser, verb)(**fields)
        if verb == "picture":
            # The person at the Mac wants to see it too, and it is here.
            path = self.settings.folder / "picture.png"
            fresh = path.with_suffix(".new")
            fresh.write_bytes(base64.b64decode(given))
            os.replace(fresh, path)
            self.book.tell(f"to see it: open {path}")
            return "a picture", given
        return given or ("nothing" if verb == "console" else "done"), ""

    def handle(self, raw: str) -> tuple[bool, str, str]:
        """Answer one request, and write both down."""
        asked, ok, picture, why = raw, False, "", ""
        try:
            request = read(raw)
            asked = " ".join([request["do"], *(
                json.dumps(request[k], ensure_ascii=False)
                for k in request if k != "do")])
            said, picture = self.do(request)
            ok = True
            self.book.tell(f"{asked} -> ok")
        except Refused as refused:
            said = f"refused: {refused}"
            self.refused += 1
        except Left as left:
            said = "the page went to an address that is not allowed: closed"
            why = f" ({left})"
            self.end(f"the page went to {left}")
        except Failed as failed:
            said = f"it did not work: {failed}"
            why = f" ({failed.why})" if failed.why else ""
        if not ok:
            self.book.tell(f"{clean(asked, 300)} -> {said}{why}")
        return ok, said, picture

    def serve(self) -> None:
        """Look for requests until Ctrl-C."""
        quiet = False
        while self.refused < MOST_REFUSED:
            self.watch()
            try:
                found = self.machine.take()
                quiet = False
                if found is None:
                    continue
                ok, said, picture = self.handle(found[1])
                self.machine.answer(found[0], ok, said, picture)
            except Failed as failed:
                if not quiet:
                    self.book.tell(f"no connection to the machine: {failed}. "
                                   "Trying again.")
                quiet = True
                time.sleep(3)
        self.book.tell(f"{MOST_REFUSED} requests were not allowed: stopped. "
                       "Read the log before you start this again.")


def main() -> int:
    """The program: 0 after Ctrl-C, 1 when it stopped itself, 2 when it
    cannot start."""
    sys.stdout.reconfigure(errors="backslashreplace")
    path = Path(__file__).resolve().parent / "settings.toml"
    try:
        settings = load(path)
        site_environment(settings, dict(os.environ))
    except FileNotFoundError:
        print(f"There is no {path}: copy settings.example.toml to that name "
              "and change it first.", file=sys.stderr)
        return 2
    except (ValueError, Refused) as error:
        print(f"{path}: {error}", file=sys.stderr)
        return 2
    if not sys.stdin.isatty():
        print("Run this in a Terminal: a person has to say yes.",
              file=sys.stderr)
        return 2
    settings.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(settings.folder / "lock", "w", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("It runs already, in another Terminal window.",
                  file=sys.stderr)
            return 2
        for number in STOPS:
            signal.signal(number, stop_now)
        # Asleep (Ctrl-Z), it could not end a test whose time is up.
        signal.signal(signal.SIGTSTP, signal.SIG_IGN)
        line = Line(settings)
        line.book.tell(f"looking for requests in {settings.name} (Ctrl-C "
                       "ends it all)")
        try:
            line.serve()
            return 1
        except KeyboardInterrupt:
            return 0
        except Exception:
            # Not raised on: a traceback shows what it is about as it is.
            for text in traceback.format_exc().splitlines():
                line.book.tell(text)
            return 1
        finally:
            # Nothing may cut this short: it is what ends the site.
            for number in STOPS:
                signal.signal(number, signal.SIG_IGN)
            with contextlib.suppress(OSError):  # the Terminal may be gone
                print(flush=True)
            line.end("the program stops")


if __name__ == "__main__":
    sys.exit(main())
