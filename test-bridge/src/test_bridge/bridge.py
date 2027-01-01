"""``bridge serve``: lets a virtual machine test a site in this Mac's browser.

It reads the settings, looks at its own wall, asks the machine for requests,
and runs a commit or a connector that it has not run before only after a
person typed yes. Ctrl-C ends it, the site and the browser. README.md has the
steps, and what this does not protect.
"""
from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import json
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import datetime
from pathlib import Path

from . import connectors, wall
from .browser import Browser, Left, Wanted
from .chrome import Chrome
from .commits import FIRST, Repository
from .live import Filter, Live
from .person import Book, show, some, typed
from .programs import Own
from .requests import ACTIONS, REMOTE, Failed, Refused, clean, read
from .settings import BROWSERS, Settings
from .vm import (STOPS, Machine, Stranger, no_stop_yet, small_environment,
                 stop, stop_now)

#: How long the question for a yes waits, in seconds.
QUESTION = 300
#: How many files the question lists. All of it has to fit in a window of 24
#: rows: nobody reads what has scrolled away.
LISTED = 6
#: The one about the connectors has fewer other rows, and `bridge new` makes 7.
CONNECTORS_LISTED = 10
#: So many requests that are not allowed, and the program ends.
MOST_REFUSED = 50
#: How many live lines of the company's own may be open at a time. With all its
#: clients one has some 35 files open, and a Mac's Terminal allows a program 256.
MOST_LINES = 5
#: The time for one step in the browser, in seconds.
STEP = 60
#: How a person takes a no back. No request does: the machine could ask until
#: they are tired of it.
AGAIN = "a no holds until the bridge starts anew: Ctrl-C, then bridge serve"


class Ended(Failed):
    """A connector ran, and its program ended like this, with another exit
    code than 0. What it *said* goes to the machine alone: its log has it."""

    def __init__(self, how: str, said: str) -> None:
        super().__init__(how + said)
        self.how = how


def someone_at(address: str) -> bool:
    """Whether a program answers at *address*, on either loopback address."""
    port = int(address.rpartition(":")[2])
    for host in ("127.0.0.1", "::1"):
        with contextlib.suppress(OSError), \
                socket.create_connection((host, port), timeout=2):
            return True
    return False


class Allowed:
    """The commits that got a yes, the last one last, in ``allowed.json``. A
    yes is for a commit of one repository, and for one folder of it."""

    def __init__(self, folder: Path, settings: Settings) -> None:
        self.path = folder / "allowed.json"
        self._for = {"repository": settings.repository,
                     "folder": settings.site_folder}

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


class Bridge:
    """The whole program: one test at a time."""

    def __init__(self, settings: Settings) -> None:
        self.settings, self.folder = settings, settings.folder
        self.book = Book(settings.folder)
        self.machine = machine_of(settings)
        self.commits = Repository(settings.repository,
                                  settings.folder / "commits.git",
                                  settings.site_folder)
        self.allowed = Allowed(settings.folder, settings)
        self.said_no: set[str] = set()  # commits, and connectors by `_mark`
        self.asked = ""  # what the last question was about
        self.away = False  # nobody answered it
        self.refused = 0
        self.looked = False  # at the wall, since the connection was there
        self.site: subprocess.Popen | None = None
        self.browser: Browser | None = None
        self.live: Live | None = None
        #: The company's own live lines that are open, by name and inputs.
        self.lines: dict[tuple[str, ...], Own] = {}
        self.logs: set[str] = set()  # of theirs, begun in this test
        self.run: Path | None = None
        self.over = 0.0
        #: Those of the test that runs, and what is in their environment.
        self.connectors: dict[str, connectors.Connector] = {}
        self.environment: dict[str, str] = {}

    # The person's yes.

    def _ready(self, about: str) -> None:
        """Before a question about *about*. Whoever comes back to one that is
        over may take this one for it."""
        if self.away:
            show()
            show(f"The question about {self.asked} is over. A new one is about "
                 + ("the same." if about == self.asked else
                    f"SOMETHING ELSE: {about}."))
            self._typed("Press Enter to see it:")
        self.asked = about  # from here on it is the one they saw
        show()

    def _typed(self, question: str) -> str:
        """The person's answer; `Failed` when there is none."""
        self.away = True
        answer = typed(question, QUESTION)
        if answer is None:
            raise Failed("nobody at the Mac answered in "
                         f"{QUESTION // 60} minutes: ask again")
        self.away = False
        return answer

    @staticmethod
    def _list(changes: list[tuple[str, str]], read_them: str,
              most: int = LISTED) -> None:
        """The files, as many as fit, and the command that shows all."""
        for what, path in changes[:most]:
            show(f"    {what:<8} ", path)
        hidden = len(changes) - most
        if hidden > 0:
            show(f"    AND {hidden} MORE, NOT SHOWN HERE")
        show("  To read what is in them, in another Terminal window:")
        show(f"    {read_them} | cat -v | less")

    def last(self) -> str | None:
        """The last commit that got a yes and is still here."""
        return next((c for c in reversed(self.allowed.commits())
                     if self.commits.has(c)), None)

    def ask(self, commit: str, branch: str) -> bool:
        """Show *commit* to the person at the Mac, and whether they said yes.
        `Failed` when nobody answers. What the commit says is never the end of
        a question, and never more than a row."""
        git, folder = self.commits, self.settings.site_folder
        self._ready(f"commit {commit[:12]}")
        last = self.last()
        about, changes = git.about(commit), git.changes(commit, last)
        show(f"NEW: the machine asks to run commit {commit}")
        show(f"  of branch {branch} of {self.settings.repository}")
        # What the commit says about itself, true or not.
        show("  it says it is by: ", about["author"])
        show("  it says it does:  ", about["subject"])
        if last:
            count, people = git.people(commit, last)
            show(f"  {some(count, 'commit')} since your last yes ({last[:12]}), by:")
            for name in people[:2]:
                show("    ", name)
            if len(people) > 2:
                show(f"    AND {len(people) - 2} MORE PEOPLE")
        show(f"  {some(len(changes), 'file')} in {folder} "
             + ("changed since then:" if last else "(your first yes: nothing "
                "to compare with):"))
        where = "" if folder == "." else f" -- {shlex.quote(folder)}"
        self._list(changes,
                   f"git --git-dir={shlex.quote(str(git.folder))} diff --text "
                   f"{last or git.nothing()} {commit}{where}")
        show("  Yes has the connector start run it, with all your rights on "
             "this Mac.")
        return self._typed("Type yes to run it, anything else for no:") == "yes"

    def _may_run(self, commit: str, branch: str) -> None:
        """`Refused` unless *commit*'s site has a person's yes, now or from
        before."""
        last = self.last()
        if last and not self.commits.changes(commit, last):
            if commit != last:
                self.book.tell(f"no question: the site in commit {commit} is "
                               f"the same as in {last}, which got your yes")
        elif commit not in self.allowed.commits():
            if not self.ask(commit, branch):
                self.said_no.add(commit)
                raise Refused(f"the person at the Mac did not say yes ({AGAIN})")
            self.allowed.add(commit)
            self.book.tell(f"yes to commit {commit}")

    def _connectors(self) -> tuple[connectors.Files,
                                   dict[str, connectors.Connector]]:
        """The connectors folder as it is now, and those it names."""
        folder = self.settings.connectors
        try:
            files = connectors.look(folder)
            return files, connectors.read(files)
        except ValueError as error:
            raise Failed("the connectors on the Mac are not in order: its "
                         "log says why", f"{folder}: {error}") from None

    def _may_connect(self, files: connectors.Files,
                     named: dict[str, connectors.Connector]) -> None:
        """`Refused` unless *files* are just those of a person's yes. The copy
        that they read is the one that the yes keeps."""
        yes, new = (self.folder / f"connectors.{x}" for x in ("yes", "new"))
        yes.mkdir(mode=0o700, exist_ok=True)
        changes = connectors.changes(files, connectors.look(yes))
        if not changes:
            return
        mark = _mark(files)
        if mark in self.said_no:
            raise Refused("the person at the Mac said no to these connectors "
                          f"({AGAIN})")
        self._ready(f"the connectors ({mark[:12]})")
        shutil.rmtree(new, ignore_errors=True)
        connectors.write(files, new)
        show(f"NEW: the connectors in {self.settings.connectors}")
        show(f"  {some(len(changes), 'file')} "
             + ("changed since your last yes:" if any(yes.iterdir()) else
                "(your first yes: nothing to compare with):"))
        self._list(changes, shlex.join(["diff", "-aruN", str(yes), str(new)]),
                   CONNECTORS_LISTED)
        show("  Yes lets a test run these programs, with all your rights on "
             "this Mac:")
        show("    ", ", ".join(x.name + " (live line)" * x.live
                               for x in named.values()))
        if self._typed("Type yes to let it, anything else for no:") != "yes":
            self.said_no.add(mark)
            raise Refused(f"the person at the Mac did not say yes ({AGAIN})")
        shutil.rmtree(yes)
        os.rename(new, yes)
        self.book.tell(f"yes to the connectors ({mark[:12]})")

    # One test: the commit, the yes, the site, the browser.

    def begin(self, branch: str, browser: str) -> str:
        """Start *branch*'s commit and *browser* on it."""
        settings = self.settings
        if branch not in settings.branches:
            raise Refused(f"branch {branch} is not in the settings")
        if browser not in settings.browsers:
            raise Refused(f"the browser {browser} is not in the settings")
        self.end("another test begins")
        if self.commits.empty():
            self.book.tell("the repository comes here for the first time: "
                           f"{FIRST // 60} minutes at most")
        commit = self.commits.fetch(branch)
        if commit in self.said_no:
            raise Refused("the person at the Mac said no to this commit "
                          f"({AGAIN})")
        if not self.commits.files(commit):
            # Asked before the yes, by git's exact names: a Mac's disk takes
            # Site for site, and the command to read it would show nothing.
            raise Failed(f"the commit has no folder {settings.site_folder}")
        files, named = self._connectors()
        self._may_connect(files, named)
        self._may_run(commit, branch)
        if someone_at(settings.address):
            raise Failed(f"another program is at {settings.address} on the "
                         "Mac already: it has to stop first")
        self.run = Path(tempfile.mkdtemp(prefix="run-", dir=self.folder))
        self.commits.write_out(commit, self.run / "site")
        connectors.write(files, self.run / "connectors")
        for name in ("temp", "browser"):
            (self.run / name).mkdir()
        self.connectors = named
        self.environment = {
            **small_environment("LANG", "SHELL"),
            "BRIDGE_SITE": str(self.run / "site" / settings.site_folder),
            "BRIDGE_ADDRESS": settings.address,
            "BRIDGE_PORT": settings.address.rpartition(":")[2],
            "BRIDGE_TEMP": str(self.run / "temp")}
        self._start()
        self.over = time.monotonic() + settings.minutes * 60
        self.browser = BROWSERS[browser](Wanted(
            settings.programs[browser], settings.address,
            tuple(settings.others), settings.size, settings.window == "shown",
            self.run / "browser"))
        self.browser.until = time.monotonic() + STEP
        # Once as soon as its window is there, and again if it comes late.
        with self.browser.behind():
            with self.browser.behind():
                self.browser.start()
            self.browser.open("/")
        self._still_there()
        width, height = self.browser.size
        return (f"commit {commit[:12]} of {branch} runs in "
                f"{self.browser.name}, and / is open"
                + ("" if (width, height) == settings.size else
                   f". The window became {width} x {height}, not "
                   f"{settings.size[0]} x {settings.size[1]}"))

    def _start(self) -> None:
        """Have the connector `start` bring the site up."""
        one = self.connectors["start"]
        with no_stop_yet():
            self.site = connectors.begin(
                one.command, self.run / "connectors", self.environment,
                self._log("start"))
        end = time.monotonic() + one.seconds
        while not someone_at(self.settings.address):
            self._still_there()
            if time.monotonic() > end:
                raise self._trouble(one, f"start took longer than {one.seconds}"
                                         " s: nothing is at the address yet")
            time.sleep(0.1)
        self._still_there()

    def _still_there(self) -> None:
        """`Failed` when `start` has ended. If something is at the address all
        the same, it may be anybody's."""
        code = self.site.poll()
        if code is not None:
            raise self._trouble(
                self.connectors["start"],
                f"start ended with {connectors.ending(code)}. It has to go on "
                "for as long as the site runs")

    def _log(self, name: str) -> Path:
        return self.folder / f"{name}.log"

    def _said(self, one: connectors.Connector) -> str:
        """The last lines of *one*, where its entry lets the machine see
        them."""
        last = connectors.last_lines(self._log(one.name)) if one.output else ""
        return last and f"\n{last}"

    def _trouble(self, one: connectors.Connector, what: str) -> Failed:
        return Failed(f"{what} ({one.name}.log on the Mac says more)"
                      + self._said(one))

    def connect(self, name: str, given: list[str]) -> str:
        """Run the connector *name* with the inputs *given*: its exit code,
        and its last lines. Or the address of its line, if it is live."""
        one = self.connectors.get(name)
        if one is None or name in connectors.OWN:
            raise Refused(f"there is no connector {name} to run: actions "
                          "lists them")
        words = one.words(given)
        if one.live:
            return self._line(one, words)
        code = connectors.run(
            words, self.run / "connectors", self.environment, self._log(name),
            min(one.seconds, max(1, self.over - time.monotonic())))
        if code:
            raise Ended(connectors.ending(code), self._said(one))
        return f"exit code 0{self._said(one)}"

    def _stop(self) -> None:
        """Run the connector `stop`, if there is one."""
        if "stop" not in self.connectors:
            return
        one = self.connectors["stop"]
        self.book.tell(f"stop runs, for {one.seconds} s at most")
        try:
            code = connectors.run(one.command, self.run / "connectors",
                                  self.environment, self._log("stop"),
                                  one.seconds)
            why = connectors.ending(code) if code else ""
        except Failed as failed:
            why = str(failed)
        if why:
            self.book.tell(f"stop did not work: {why}. stop.log says more")

    # The live lines of the company's own.

    def _line(self, one: connectors.Connector, words: list[str]) -> str:
        """Open the live line of *one* with the command *words*: the address
        in the machine that a client connects to."""
        key = (name := one.name, *words[len(one.command):])
        if key in self.lines:
            return self.lines[key].address
        if len(self.lines) == MOST_LINES:
            self._make_room()
        log, run = self._log(name), self.run / "connectors"
        if name not in self.logs:
            log.unlink(missing_ok=True)
            self.logs.add(name)
        environment = self.environment
        its = self.lines[key] = Own(
            self.machine, one.port or None, one.idle,
            lambda: connectors.begin(words, run, environment, log, talks=True,
                                     more=True),
            lambda text: self.book.note(f"{' '.join(key)}: {text}"),
            self.book.later)
        try:
            its.start()
        except Failed:
            its.close("it did not start")
            del self.lines[key]
            raise
        return its.address

    def _make_room(self) -> None:
        """Close the live line that has been unused longest."""
        free = [x for x in self.lines if self.lines[x].free()]
        if not free:
            raise Failed(
                f"{MOST_LINES} live lines are in use, the most at a time. Ask "
                "again when one of their callers is done. A line with a port "
                "stays until the test is over: bridge ask done")
        key = min(free, key=lambda x: self.lines[x].used)
        self.lines[key].close("another one needs its place")
        del self.lines[key]
        self.book.note(f"the live line {' '.join(key)} is closed: unused, and "
                       "another one needs its place")

    # The live line to Chrome.

    def _may_steer(self, one: connectors.Connector | None) -> None:
        """`Refused` unless a person said yes to the live line as it is now:
        without a filter, or with just the filter *one*."""
        path = self.folder / "live.yes"
        now = json.dumps(one and [one.about, one.command, one.seconds])
        with contextlib.suppress(FileNotFoundError):
            if path.read_text(encoding="utf-8") == now:
                return
        mark = f"live {now}"
        if mark in self.said_no:
            raise Refused("the person at the Mac said no to the live line "
                          f"({AGAIN})")
        self._ready("the live line")
        show(f"NEW: {REMOTE}: a program in the machine steers this "
             "Chrome")
        if one:
            show("  Your filter sees each message first, and may refuse it:")
            show("    ", shlex.join(one.command))
            show("    ", one.about)
            show("  What it lets through is done, and can be more than you "
                 "think of: this Chrome")
            show("  can read files of this Mac that you can read, and write "
                 "some.")
        else:
            show("  NO FILTER is set. So whoever controls the machine can use "
                 "this Chrome fully,")
            show("  which includes reading files of this Mac that you can "
                 "read, and writing some.")
            show("  A filter is a program of yours that sees each message and "
                 "may refuse it.")
        show("  Making one that fits is the job of whoever runs this bridge "
             "(README.md).")
        if self._typed("Type yes to open it, anything else for no:") != "yes":
            self.said_no.add(mark)
            raise Refused(f"the person at the Mac did not say yes ({AGAIN})")
        fresh = path.with_suffix(".new")
        fresh.write_text(now, encoding="utf-8")
        os.replace(fresh, path)
        self.book.tell("yes to the live line, " + (
            f"with the filter {shlex.join(one.command)}" if one else
            "without a filter"))

    def steer(self) -> str:
        """Open the live line: the address in the machine that a client
        connects to."""
        if self.live is not None:
            if self.live.busy:
                raise Failed("a client is connected to the live line already: "
                             "one at a time")
            return self.live.address
        if not isinstance(self.browser, Chrome):
            raise Failed("the live line is there for a test in Chrome alone")
        one = self.connectors.get("filter")
        self._may_steer(one)
        self.watch()  # a person takes minutes to answer
        if self.browser is None:
            raise Failed("the test is over by now. Start another with test "
                         "BRANCH, and ask again: the yes at the Mac holds")
        self.browser.until = time.monotonic() + STEP
        self.live = Live(self.machine, self.browser, one and (lambda: Filter(
            one, self.run / "connectors", self.environment,
            self._log("filter"))))
        try:
            self.live.start()
        except Failed:
            self._unsteer("it did not start")
            raise
        return self.live.address

    def _unsteer(self, why: str) -> None:
        """Close the live line, and have the browser as it was before it."""
        live = self.live
        live.close(why)  # Ctrl-C meanwhile: `end` waits for it again
        self.live = None
        self.book.tell(
            f"the live line is closed: {live.why}"
            + (f" ({live.more})" if live.more else "")
            + (f". The filter refused {some(live.refused, 'message')}"
               if live.refused else ""))
        if not self.browser.lent:
            return
        self.browser.until = time.monotonic() + STEP
        try:
            with self.browser.behind():
                self.browser.take_back()
                self.browser.open("/")
        except (Failed, Left) as trouble:
            self.end(f"after the live line: {trouble}")

    def end(self, why: str) -> None:
        """End the live lines, the browser and the site, if any, and tidy
        up. Did Ctrl-C cut it short? Then `serve` calls it once more."""
        for line in self.lines.values():  # all at once
            line.cut("the test is over")
        while self.lines:
            key = next(iter(self.lines))
            self.lines[key].close("the test is over")
            del self.lines[key]
        if self.run is None:
            return
        try:
            if self.live is not None:
                self.live.close("the test is over")
                self.live = None
        finally:
            self._end(why)

    def _end(self, why: str) -> None:
        try:
            if self.browser is not None:
                self.browser.stop()
        finally:
            if self.site is not None:
                stop(self.site, 5)
                self._stop()
            for _ in range(50):  # what is just ending may still write there
                shutil.rmtree(self.run, ignore_errors=True)
                if not self.run.exists():
                    break
                time.sleep(0.1)
            else:
                self.book.tell(f"could not delete {self.run}: do it by hand")
            self.site = self.browser = self.run = None
            self.connectors, self.logs = {}, set()
            self.book.tell(f"the test is over: {why}")

    def watch(self) -> None:
        """Between requests: end a test whose time is up, whose site is gone,
        or whose page went elsewhere by itself."""
        self.book.catch_up()
        for key, line in list(self.lines.items()):
            if line.over():
                line.close("")
                del self.lines[key]
                self.book.tell(f"the live line {' '.join(key)} is closed: "
                               f"{line.why}")
        if self.live is not None and self.live.over():
            self._unsteer("")
        if self.browser is None or self.site is None:
            return
        if time.monotonic() > self.over:
            self.end(f"{self.settings.minutes} minutes are up")
        elif self.site.poll() is not None:
            self.end("start ended, and the site with it")
        elif self.live is None:  # else its client may lead the page
            self.browser.until = time.monotonic() + 15
            try:
                self.browser.check()
            except Left as left:
                self.end(f"the page went to {left}")
            except Failed as failed:
                self.end(str(failed))

    # The requests.

    def do(self, request: dict) -> tuple[str, str]:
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
        if verb == "actions":
            return self._actions(), ""
        if verb not in self.settings.actions:
            raise Refused(f"{verb} is switched off. The person at the Mac can "
                          "add it to the list actions in settings.toml "
                          "(README.md has the whole line), and start the "
                          "bridge again")
        if self.browser is None:
            raise Failed("no test runs now: ask for one with test BRANCH")
        if verb == "run":
            return self.connect(request["name"], request["inputs"]), ""
        if verb == REMOTE:
            return self.steer(), ""
        self.browser.until = min(time.monotonic() + STEP, self.over + 1)
        fields = {k: v for k, v in request.items() if k != "do"}
        given = getattr(self.browser, verb)(**fields)
        if verb == "picture":
            # The person at the Mac wants to see it too, and it is here.
            path = self.folder / "picture.png"
            fresh = path.with_suffix(".new")
            fresh.write_bytes(base64.b64decode(given))
            os.replace(fresh, path)
            self.book.tell(f"to see it: open {path}")
            return "a picture", given
        return given or ("nothing" if verb == "console" else "done"), ""

    def _actions(self) -> str:
        """What the machine may ask for in a test, and what is off."""
        named = [x for x in (self.connectors or self._connectors()[1]).values()
                 if x.name not in connectors.OWN]
        told = [*(x for x in ACTIONS if x != "run"),
                f"{REMOTE}\n    In a test in Chrome, opens a port in the "
                "machine, with which Playwright and its like steer it.",
                "run\n    " + ("Those of the company, each by its name:"
                               if named else "There is no connector to run.")]
        on = [f"{'on ' if x.split()[0] in self.settings.actions else 'off'} {x}"
              for x in told]
        return "\n".join([*on, *(f"{on[-1][:3]} {x.told()}" for x in named)])

    def handle(self, raw: str) -> tuple[bool, str, str]:
        """Answer one request, and write both down."""
        asked, ok, picture, why, how = raw, False, "", "", ""
        try:
            request = read(raw)
            asked = " ".join([request["do"], *(
                json.dumps(request[k], ensure_ascii=False)
                for k in request if k != "do")])
            said, picture = self.do(request)
            ok = True
            if request["do"] != "run" or not any(
                    x.address == said and x.expect(asked)
                    for x in self.lines.values()):  # else the log waits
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
            how = failed.how if isinstance(failed, Ended) else ""
        if not ok:
            self.book.tell(f"{clean(asked, 300)} -> {how or said + why}")
        return ok, said, picture

    def serve(self) -> None:
        """Look for requests until Ctrl-C."""
        told = ""  # why there is no connection, once for each reason
        show("Trying the wall between this Mac and the machine: some 10 s.")
        while self.refused < MOST_REFUSED:
            self.watch()
            try:
                if not self.looked:
                    # Each time anew: the machine may have been changed.
                    wall.look(self.machine, self.folder)
                    self.looked = True
                    self.book.tell("looking for requests in "
                                   f"{self.settings.name} (Ctrl-C ends it all)")
                found = self.machine.take()
                told = ""
                if found is None:
                    continue
                ok, said, picture = self.handle(found[1])
                self.machine.answer(found[0], ok, said, picture)
            except Failed as failed:
                self.looked = False
                if str(failed) != told:
                    self.book.explain(f"No connection: {failed}"
                                      + ("" if isinstance(failed, Stranger)
                                         else ". Trying again."))
                told = str(failed)
                time.sleep(3)
        self.book.tell(f"{MOST_REFUSED} requests were not allowed: stopped. "
                       "Read the log before you start this again.")


def _mark(files: connectors.Files) -> str:
    """A short name for just these files."""
    return hashlib.sha256(repr(sorted(files.items())).encode()).hexdigest()


def machine_of(settings: Settings) -> Machine:
    """The machine that *settings* name."""
    return Machine(settings.way, settings.name, settings.bridge,
                   settings.vm_folder, settings.folder / "machine.key")


def serve(settings: Settings) -> int:
    """The program: 0 after Ctrl-C, 1 when it stopped itself, 2 when it
    cannot start."""
    try:
        connectors.read(connectors.look(settings.connectors))
    except ValueError as error:
        print(f"{settings.connectors}: {error}.", file=sys.stderr)
        if not (settings.connectors / connectors.NAMES).exists():
            print("Make a new folder with: bridge new FOLDER", file=sys.stderr)
        return 2
    if not (settings.folder / "machine.key").is_file():
        print("This bridge was not introduced to a machine yet. Run: bridge "
              "pair", file=sys.stderr)
        return 2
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
        for left in settings.folder.glob("run-*"):  # by a crash, or kill -9
            shutil.rmtree(left, ignore_errors=True)
        bridge = Bridge(settings)
        try:
            bridge.serve()
            return 1
        except KeyboardInterrupt:
            return 0
        except wall.Open as found:
            bridge.book.explain(str(found))
            return 1
        except Exception:
            # Not raised on: a traceback shows what it is about as it is.
            for text in traceback.format_exc().splitlines():
                bridge.book.tell(text)
            return 1
        finally:
            # Nothing may cut this short: it is what ends the site.
            for number in STOPS:
                signal.signal(number, signal.SIG_IGN)
            with contextlib.suppress(OSError):  # the Terminal may be gone
                print(flush=True)
            bridge.end("the program stops")
