"""A helper keeps itself current, when the Operator allowed it (ADR 0015,
rule 9, "How a helper renews itself").

``helper start`` becomes the tool's session, as ever, unless the trust
file says ``"renew": "yes"``: then it stays, outside the session's
sandbox, as the session's parent (:class:`Keeper`), since only the process
that holds the terminal can start a session in it again. While the
session waits for work, it looks at most every :data:`LOOK_S` whether the
project's :data:`.project.MAIN` has something newer that a helper runs,
and has had it for :data:`AGE_S`. It then ends the
session, does what ``helper update --all`` does, tries the new program,
and becomes the new program's ``helper start``. When the new one fails, it
puts the commit from before back, and never tries that one again.

What a session could steer is not read:

- the project is the trust file's, the branch is the one the Operator
  merges into by hand, never the one agents land on, the commit is
  GitHub's answer (:func:`newer`), and every check GitHub shows for it is
  green (:func:`not_green`);
- this computer has known the commit for six hours by its own clock, since
  a commit's date is whatever its author wrote: time to take a bad one
  back, on that branch too (:func:`newer`);
- the libraries and the build tool are those the commit names, by their
  hashes, and a step gets a few named variables, no more (:mod:`.pinned`);
- what runs now is the installer's own note of the program's commit, not
  the clone's HEAD, which a session can move;
- exactly that commit is installed, by its id, since the branch may move
  after the look. A commit id in the installer's note is otherwise a
  reason to refuse a program (:func:`.project.other_source`): it is one of
  the renewal's own when :data:`STATE` names it, in a folder that the
  sandbox and the deny rules keep a session from writing.

Nothing of the session may run once git and the installer do, outside the
sandbox, in a clone whose ``.git`` it writes: a process left behind could
change there what was checked (:func:`sandboxed`). Only Linux tells, so
only there a helper renews itself.

A session can keep a renewal away (a wait that never runs, a lease never
finished, a process left running), which leaves the helper as it is today. :data:`LOG`, beside the
state, says when, from which commit to which, and why not.
"""
from __future__ import annotations

import contextlib
import io
import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
import termios
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence, TextIO

from . import base, github, pinned, project, usage
from .github import Config, GitHub, SetupError, Unknown, is_commit
from .tool import HELPER, settings_path

log = logging.getLogger(__name__)

#: At most this often GitHub is asked for something newer.
LOOK_S = 1800.0
#: How long this computer must have known a commit before it installs it.
AGE_S = 6 * 3600.0
#: So many times a commit may fail to be fetched or built, each
#: :data:`AGE_S` after the last, before it counts as one that failed.
TRIES = 3
#: How often the parent looks whether the helper waits, once a look at
#: GitHub is due.
QUIET_S = 60.0
#: How long the session must have done nothing: the person at the computer
#: may work with it while it waits for orders.
STILL_S = 300.0
#: How often it looks whether the session has ended.
NAP_S = 1.0
#: How long a session told to end may take, before it is made to.
END_S = 30.0
#: The longest one step of a renewal may take.
STEP_S = 900.0
#: The state's file and the log's, in :func:`folder`.
STATE = "renew.json"
LOG = "renew.log"
#: Past this many bytes the log starts again, the old one kept beside it.
LOG_MAX = 1 << 19
#: The most of a failed step's own words the log takes.
WORDS_MAX = 600
#: Set for the ``helper start`` that the parent runs: it becomes the
#: session, and keeps no parent of its own.
CHILD_ENV = "TIGERHARNESS_HELPER_KEPT"
#: ``wait``'s note, in ``working/``, of the session it waits for.
WAITING = "waiting.json"
#: The most pages of checks read of one commit.
PAGES_MAX = 10
#: What a terminal is put back to when a session was ended: the plain
#: screen, a cursor, no mouse or paste reports, plain text.
PLAIN_SCREEN = ("\x1b[?1049l\x1b[?25h\x1b[?1000l\x1b[?1002l\x1b[?1003l"
                "\x1b[?1006l\x1b[?2004l\x1b[0m\r\n")

#: What setup asks the person, and ``renew on`` says.
MEANS = (f"the project's {project.MAIN} may then change the program that "
         f"guards this helper, and this clone's rules and skills, with "
         f"nobody looking here. Whoever merges into it decides what runs on "
         f"this login, outside the sandbox, {AGE_S / 3600:.0f} hours later, "
         f"once its checks on GitHub are all green. It "
         "happens only while the helper waits for work and has no order in "
         "progress, and a commit that fails here is taken back")
QUESTION = "May this helper keep itself current? [y/N] "


# ------------------------------------------------------- the state, the log

def folder() -> Path:
    """Where the state and the log are: beside the plan's usage, which a
    session reads and never writes."""
    return usage.reading_folder(github.real_home())


def read_state() -> dict[str, Any]:
    """The renewal's state: ``installed`` (the commits it installs by
    their id), ``failed`` (those never tried again), ``failing`` (the one
    that failed last, until another works), ``renewed`` (the one that
    worked last), ``looked`` (when GitHub was asked last), ``seen`` (the
    commit to renew to, since when it is known, and how often it could not
    be fetched or built) and ``under_way`` (from which commit to which, while it
    runs). Empty when there is none; :class:`.github.SetupError` for one
    that cannot be read, since a commit that failed must not be
    forgotten."""
    path = folder() / STATE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as exc:
        raise SetupError(f"{path} cannot be read ({type(exc).__name__}): "
                         f"with it deleted, the renewals begin anew") from None
    if not (isinstance(data, dict)
            and all(isinstance(data.get(key, []), list)
                    and all(is_commit(c) for c in data.get(key, []))
                    for key in ("installed", "failed", "under_way"))
            and isinstance(data.get("looked", 0), (int, float))
            and isinstance(data.get("seen", {}), dict)
            and isinstance(data.get("seen", {}).get("at", 0),
                           (int, float))):
        raise SetupError(f"{path} is not as the renewal writes it: with it "
                         f"deleted, the renewals begin anew")
    return data


def write_state(**changes: Any) -> None:
    """Write the state with *changes*, aside first, then in place."""
    data = {**read_state(), **changes}
    path = folder() / STATE
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".renew-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, indent=1) + "\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def installed() -> tuple[str, ...]:
    """The commits a renewal installed by their id; none when that cannot
    be told."""
    try:
        return tuple(read_state().get("installed", ()))
    except SetupError as exc:
        log.warning("helper: %s", exc)
        return ()


def last(what: str) -> str:
    """For the roll call: the commit whose renewal failed last
    (``failing``), "" when none did or another worked since; or the one
    that worked last (``renewed``)."""
    try:
        commit = read_state().get(what)
    except SetupError as exc:
        log.warning("helper: %s", exc)
        return ""
    return commit if is_commit(commit) else ""


def by_hand() -> None:
    """The person at the computer did the setup, as the last step of
    bringing the helper up to date: what a renewal left behind is over."""
    try:
        if read_state().keys() & {"failing", "under_way"}:
            write_state(failing="", under_way=[])
    except (OSError, SetupError) as exc:
        log.warning("helper: the renewal's state stays as it was: %s", exc)


def note(text: str, now: float) -> None:
    """Add a line to the log: the time (UTC), and *text*."""
    path = folder() / LOG
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(FileNotFoundError):
        if path.stat().st_size > LOG_MAX:
            os.replace(path, path.with_name(LOG + ".old"))
    line = "".join(c if c.isprintable() else " " for c in text)
    when = datetime.fromtimestamp(now, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f"{when} {line}\n")


def last_lines(most: int = 10) -> list[str]:
    try:
        return (folder() / LOG).read_text(
            encoding="utf-8", errors="replace").splitlines()[-most:]
    except FileNotFoundError:
        return []


# ------------------------------------------------------ is there something?

def another_project(cfg: Config) -> str:
    """Why a helper with the trust file *cfg* cannot renew itself: it
    works for another project than the one its program is built from, whose
    branch says nothing of the program; "" when it can."""
    if cfg.repo.lower() == project.PROJECT_REPO.lower():
        return ""
    return (f"this helper works for {cfg.repo}, and its program comes from "
            f"{project.PROJECT_REPO}: only a helper of that project keeps "
            f"itself current")


def no_linux() -> str:
    """Why a helper on this system cannot renew itself; "" on Linux."""
    return "" if sys.platform == "linux" else (
        "only Linux tells whether a sandboxed process of the session is left")


def sandboxed(proc: Path = Path("/proc"), below: int = 0) -> list[int]:
    """The processes of this login that run in a sandbox: in a process
    space of their own inside this one's, as bubblewrap gives each command
    of a session, and as a process cannot leave or hide (``NSpid`` in its
    ``status``, which everybody may read). Those *below* a process are left
    out. One that ends meanwhile is none; another failure raises."""
    def status(name: str) -> dict[str, str]:
        text = (proc / name / "status").read_text(encoding="utf-8",
                                                  errors="replace")
        return {key: value.strip() for key, _sep, value in (
            line.partition(":") for line in text.splitlines())}
    depth = len(status("self")["NSpid"].split())
    parents, found = {}, []
    for name in os.listdir(proc):
        if not name.isdigit():
            continue
        try:
            of = status(name)
        except (FileNotFoundError, ProcessLookupError):
            continue
        parents[int(name)] = int(of["PPid"])
        if (int(of["Uid"].split()[0]) == os.getuid()
                and len(of["NSpid"].split()) > depth):
            found.append(int(name))

    def is_below(pid: int) -> bool:
        seen: set[int] = set()
        while pid not in (0, below) and pid not in seen:
            seen.add(pid)
            pid = parents.get(pid, 0)
        return pid == below != 0
    return sorted(pid for pid in found if not is_below(pid))


def cannot(cfg: Config, clone: Path, env: dict[str, str],
           run: Callable[..., subprocess.CompletedProcess]) -> str:
    """Why this helper cannot renew itself, whatever GitHub holds; "" when
    it can. *env* is what its steps get."""
    from . import helper
    why = (another_project(cfg) or no_linux()
           or helper.install_problem(clone))
    if why:
        return why
    if cfg.login != "own":
        return "setup was not told that this login is the helper's alone"
    if not project.program_commit():
        return "the program does not say which commit it was built from"
    return pinned.uv_problem(env, run)


def _listed(gh: GitHub, path: str, key: str) -> list[dict[str, Any]]:
    """Every item of a list GitHub gives as an object with its count."""
    found: list[dict[str, Any]] = []
    for page in range(1, PAGES_MAX + 1):
        answer = gh.call("GET", path, {"per_page": 100, "page": page})
        items = answer.get(key) if isinstance(answer, dict) else None
        if not (isinstance(items, list) and type(answer.get("total_count"))
                is int and all(isinstance(i, dict) for i in items)):
            raise Unknown(f"{key}: an answer of an unknown shape")
        found += items
        if len(found) >= answer["total_count"]:
            return found
        if not items:
            break
    raise Unknown(f"{key}: not all in the answers")


def not_green(gh: GitHub, repo: str, commit: str) -> str:
    """Why the checks GitHub shows for *commit* are not all green; ""
    when they are. Green is ``success`` alone: a check that was skipped, or
    ended neutral, checked nothing. None at all is not green either.

    Read three ways. Each check run must be a success. So must each check
    suite, which goes on while a job that waits for another has no run yet,
    and which keeps the red of a push that a later run of the same name, in
    another suite, would hide from the list of the latest runs. (A suite
    another app than Actions made with no run in it is passed over: GitHub
    makes one for each app installed, and most never end.) And the commit's
    statuses, the older way, when it has any."""
    at = f"/repos/{repo}/commits/{commit}"
    runs = _listed(gh, f"{at}/check-runs", "check_runs")
    if not runs:
        return "no check has run on it"
    for run in runs:
        if (run.get("head_sha"), run.get("status"), run.get("conclusion")
                ) != (commit, "completed", "success"):
            return (f"its check {str(run.get('name'))[:80]!r} is "
                    f"{run.get('conclusion') or run.get('status')}")
    for suite in _listed(gh, f"{at}/check-suites", "check_suites"):
        app = suite.get("app")
        slug = app.get("slug") if isinstance(app, dict) else None
        if suite.get("latest_check_runs_count") == 0 and (
                slug != "github-actions"):
            continue
        if (suite.get("status"), suite.get("conclusion")) != (
                "completed", "success"):
            return (f"a suite of its checks ({str(slug)[:40]}) is "
                    f"{suite.get('conclusion') or suite.get('status')}")
    answer = gh.call("GET", f"{at}/status")
    if not (isinstance(answer, dict)
            and type(answer.get("total_count")) is int):
        raise Unknown("a commit's status: an answer of an unknown shape")
    if answer["total_count"] and answer.get("state") != "success":
        return f"its status is {answer.get('state')}"
    return ""


def newer(gh: GitHub, cfg: Config, before: str, failed: Sequence[str]
          ) -> tuple[str, str]:
    """The commit to renew to from *before*, or "" and why not: the newest
    of the orders' own branch that :data:`.project.MAIN` holds too. Not
    MAIN's own newest: that is the merge, which the other branch may never
    get, and a clone on it could take no order (:func:`.base.choose`).
    MAIN's newest must hold all that is installed as that commit does,
    though: what is taken back on MAIN, a merge or one change of it, stays
    in its history. (Not only :data:`.version.PROGRAM`, which says what is
    worth an update: a command loads more, and a build runs more.)"""
    from . import version
    held = version.Project(gh, cfg.base).tip()
    main = version.Project(gh, project.MAIN).tip()
    # Page 2 of a comparison: its state, without every file's changes.
    answer = gh.call("GET", f"/repos/{cfg.repo}/compare/{held}...{main}",
                     {"per_page": 1, "page": 2})
    met = answer.get("merge_base_commit") if isinstance(answer, dict) else 0
    tip = met.get("sha") if isinstance(met, dict) else None
    if not is_commit(tip):
        raise Unknown(f"{project.MAIN} beside {cfg.base}: an answer of an "
                      f"unknown shape")
    looked = version.Project(gh, cfg.base, tip)
    if tip == before:
        return "", f"{before} is the newest"
    if tip in failed:
        return "", f"{tip} failed here before, and is not tried again"

    def counts(path: str) -> bool:
        return path in version.PROGRAM or HELPER.keeps(path)
    part = looked.part(before, counts)
    if part.old is None:
        return "", f"what changed since {before} cannot be told"
    if not part.old:
        return "", (f"nothing that a helper runs changed from {before} to "
                    f"{tip}")
    answer = gh.call("GET", f"/repos/{cfg.repo}/compare/{before}...{tip}",
                     {"per_page": 1, "page": 2})
    if not isinstance(answer, dict) or answer.get("status") != "ahead":
        return "", f"{tip} is not built on {before}"
    if looked.part(main, lambda path: counts(path) or path.startswith(
            "src/") or path == "pyproject.toml").old is not False:
        return "", (f"{project.MAIN} is on {main}, whose program or rules "
                    f"are not those of {tip}, or cannot be told: something "
                    f"of that one may have been taken back there")
    why = not_green(gh, cfg.repo, tip)
    return ("", f"{tip}: {why}") if why else (tip, "")


# ------------------------------------------------------------- the parent

class Failed(Exception):
    """A step of the renewal did not work: which, and how."""


class Busy(Failed):
    """Something of the helper still runs, or its session left in ``.git``
    what git may not meet outside the sandbox: nothing was changed."""


def _screen() -> Callable[[], None]:
    """What puts the terminal back as it is now, once a session was
    ended; nothing when this is no terminal."""
    try:
        kept = termios.tcgetattr(0)
    except (termios.error, OSError):
        return lambda: None

    def back() -> None:
        with contextlib.suppress(termios.error, OSError):  # it is gone
            termios.tcsetattr(0, termios.TCSADRAIN, kept)
            os.write(1, PLAIN_SCREEN.encode())
    return back


def _stop_here() -> None:
    os.kill(os.getpid(), signal.SIGSTOP)


@dataclass
class Keeper:
    """``helper start`` where the Operator allowed renewals: the session's
    parent, in its terminal."""

    #: What was given after ``helper start``: the tool's own options.
    args: list[str]
    trust: Path
    clone: Path
    #: The path the program is run by, now and once it is a new one.
    program: str
    env: dict[str, str]
    out: TextIO
    api: str = github.API
    #: The tests' stand-ins.
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run
    popen: Callable[..., Any] = subprocess.Popen
    execv: Callable[[str, list[str], dict[str, str]], object] = os.execve
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.time
    pause: Callable[[], None] = _stop_here
    proc: Path = Path("/proc")
    #: The session's process while it runs, the signal that told this one
    #: to end, and the last reason the log gave: the next is logged when
    #: it is another.
    child: int = field(default=0, init=False)
    told: int = field(default=0, init=False)
    #: Has this renewal come to the step that replaces the program? What
    #: fails before it changed nothing here.
    begun: bool = field(default=False, init=False)
    said: str = field(default="", init=False)

    def __post_init__(self) -> None:
        home = github.real_home()
        # With the helper's own sign-in, which a terminal may not name.
        self.own_env = pinned.small_env({
            **self.env,
            "GH_CONFIG_DIR": str(HELPER.gh_folder(
                self.env, HELPER.read(settings_path(self.clone)), self.clone,
                home))})

    # ------------------------------------------------------- the session

    def keep(self) -> int:
        """Run the session until it ends, or a renewal is due: then renew,
        and become the program's ``helper start`` again. The session's
        exit code, or 1 when nothing can be started."""
        screen = _screen()
        with self._signals():
            session = self.popen(
                [self.program, "helper", "start", *self.args],
                env={**self.env, CHILD_ENV: "1"})
            due = self._watch(session)
            if due is None:
                code = session.returncode
                return code if code >= 0 else 128 - code
            screen()
            # Before the program's files change under this process.
            again = HELPER.again(self.args)
            self.renew(*due)
            if self.told:
                return 128 + self.told
        with contextlib.suppress(OSError):
            self.out.flush()
        try:
            self.execv(self.program, [self.program, "helper", "start",
                                      *again], self.env)
        except OSError as exc:
            self._tell(f"{self.program} does not start "
                       f"({type(exc).__name__}): install it again, "
                       f"docs/add-a-computer.md, \"To bring it up to date\"")
        return 1

    @contextlib.contextmanager
    def _signals(self) -> Iterator[None]:
        """Ctrl-C is the session's to read; what tells this process to end
        is passed on to it. As functions, which no program started from
        here inherits: the session gets the signals as they were."""
        def passed(number: int, frame: object) -> None:
            self.told = number
            if self.child:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(self.child, number)

        def not_ours(number: int, frame: object) -> None:
            pass
        before = {number: signal.signal(number, act) for number, act in (
            (signal.SIGINT, not_ours), (signal.SIGQUIT, not_ours),
            (signal.SIGTERM, passed), (signal.SIGHUP, passed))}
        try:
            yield
        finally:
            for number, act in before.items():
                signal.signal(number, act)

    def _watch(self, session: Any) -> tuple[str, str] | None:
        """Wait for *session* to end: None. Or, once a renewal is due, end
        it: from which commit to which."""
        self.child, next_at = session.pid, self.clock() + QUIET_S
        while not self._ended(session):
            if self.clock() >= next_at:
                next_at = self.clock() + QUIET_S
                logging.disable()  # the terminal is the session's
                try:
                    due = self._look(session)
                except Exception as exc:  # it may not take the session along
                    self._say(f"not renewed: {type(exc).__name__}: {exc}")
                    due = None
                finally:
                    logging.disable(logging.NOTSET)
                if due:
                    return due
            self.sleep(NAP_S)
        return None

    def _ended(self, session: Any) -> bool:
        """Has the session ended? One that stopped (Ctrl-Z) stops this
        process too, so that the shell gets its terminal back."""
        if session.returncode is not None:
            return True
        pid, status = os.waitpid(session.pid, os.WNOHANG | os.WUNTRACED)
        if pid and os.WIFSTOPPED(status):
            self.pause()
            os.kill(session.pid, signal.SIGCONT)
            return False
        if pid:
            session.returncode = os.waitstatus_to_exitcode(status)
            self.child = 0
        return bool(pid)

    def _end(self, session: Any) -> None:
        """End the session, which only waits."""
        for number in (signal.SIGTERM, signal.SIGKILL):
            os.kill(session.pid, number)
            until = self.clock() + END_S
            while self.clock() < until:
                if self._ended(session):
                    return
                self.sleep(NAP_S)
        raise Failed(f"the session (process {session.pid}) does not end")

    # ---------------------------------------------------------- the look

    def _say(self, why: str) -> None:
        """Log *why* nothing was renewed, once for each reason."""
        if why != self.said:
            self.said = why
            with contextlib.suppress(OSError):
                note(why, self.clock())

    def _look(self, session: Any) -> tuple[str, str] | None:
        """When GitHub was not asked in the last :data:`LOOK_S`, and the
        helper only waits: is there something newer, and green? Then end
        the session, while nothing can be taken, and say from which commit
        to which."""
        from . import helper
        state = read_state()
        if 0 <= self.clock() - state.get("looked", 0) < LOOK_S:
            return None
        cfg = github.load_config(self.trust)
        busy = self._busy(cfg, session.pid)
        if busy:
            self._say(f"not looked: {busy}")
            return None
        write_state(looked=self.clock())
        why = cannot(cfg, self.clone, self.own_env, self.run)
        if why:
            self._say(f"not renewed: {why}")
            return None
        # One cut short (the power went) goes on from where it began,
        # unless a person installed another program since.
        before = runs = project.program_commit()
        cut = state.get("under_way", [])
        failed = state.get("failed", [])
        if before in cut:
            before = cut[0]
        gh = GitHub(github.gh_token(partial(
            self.run, env=self.own_env, cwd="/")), self.api)
        try:
            # On its way back from one that failed: there is no other.
            if before in cut and cut[1] in failed:
                after, why = cut[1], ""
            else:
                after, why = newer(gh, cfg, before, failed)
                young = self._young(state, after) if after else ""
                if young:
                    after, why = "", young
        except Unknown as exc:
            after, why = "", f"GitHub's answer is unknown ({exc})"
        if not after:
            self._say(f"not renewed: {why}")
            return None
        try:
            base.refuse_links(self.clone / ".git")
        except SetupError as exc:
            self._say(f"not renewed to {after}: {exc}")
            return None
        # `take` waits for this lock: an order offered from now on is not
        # taken, and the next session is offered it again.
        lock = helper.setup_lock(self.trust.with_name(helper.TAKE_LOCK))
        if lock is None:
            self._say(f"not renewed to {after}: an order is being taken")
            return None
        with lock:
            # The trust file again, too: the Operator may have ended it.
            busy = self._busy(github.load_config(self.trust), session.pid)
            # Any order at all, whatever number may be worked at once, and
            # whichever session's.
            held = [] if busy else helper.holding(helper.Context(
                cfg, gh, io.StringIO(),
                working=self.trust.with_name("working")), 0, False,
                mark=False)
            others = sandboxed(self.proc, session.pid)
            if held:
                named = helper.issues([n for n, _take in held])
                busy = (f"the order in issue {named} is in progress"
                        if len(held) == 1 else
                        f"the orders in issues {named} are in progress")
            elif others:
                busy = (f"a sandboxed process that is not this session's "
                        f"runs (process {others[0]})")
            if busy:
                self._say(f"not renewed to {after}: {busy}")
                return None
            if self._ended(session):  # by the person, meanwhile
                return None
            # While the session still runs: with no state, no renewal.
            # The one that runs may be neither, after one cut short.
            write_state(installed=sorted({before, after, runs}),
                        under_way=[before, after])
            self._end(session)
        return before, after

    def _young(self, state: dict[str, Any], commit: str) -> str:
        """Why *commit* is too new to install, "" when it is not: noted at
        the first look that would have renewed to it, and again when it
        could not be fetched or built (:meth:`renew`)."""
        now, seen = self.clock(), state.get("seen", {})
        since = seen.get("at", now) if seen.get("commit") == commit else now
        if since >= now:  # first seen now, or the clock was put back
            since = now
            write_state(seen={"commit": commit, "at": now})
        if now - since >= AGE_S:
            return ""
        when = datetime.fromtimestamp(since + AGE_S, timezone.utc)
        return (f"{commit} is new here, or was not to be had: not before "
                f"{when:%Y-%m-%dT%H:%M:%SZ}")

    def _busy(self, cfg: Config, session: int) -> str:
        """Why the helper does more than wait, as this computer's own
        files say, or may not renew; "" when the process *session* runs a
        wait, which has offered nothing (it ends when it does), and does
        nothing else."""
        from . import helper, notebook
        if cfg.renew != "yes":
            return "the Operator does not allow it any more"
        if usage.hold(cfg, self.clock()):
            return "the helper is paused at its usage lines"
        working = self.trust.with_name("working")
        if os.path.lexists(working / notebook.COPY):
            return "a copy of the notebook is held"
        free = helper.setup_lock(self.trust.with_name("helper.lock"))
        if free:
            free.close()
            return "no wait for work runs"
        try:
            by = helper.read_note(working / WAITING)
            pid, name = by.get("pid"), str(by.get("session"))
        except (OSError, ValueError, RecursionError, AttributeError):
            pid, name = None, ""
        if pid != session or len(helper.waits_running(working)) > 1:
            return "another session waits for work"
        now = self.clock()
        if helper._offered(working, now):  # to another one, or this
            return "an order was offered a moment ago"
        record = HELPER.record(HELPER.folder(self.env), helper.session_id(
            {helper.SESSION_ENV: name}))
        if not record:
            return "whether the session does something else cannot be told"
        if now - max(helper._newest(path) for path in record) < STILL_S:
            return f"the session did something in the last {STILL_S / 60:.0f} "\
                   f"minutes"
        return ""

    # ------------------------------------------------------- the renewal

    def renew(self, before: str, after: str) -> None:
        """Bring the program and the clone from *before* to *after*, and
        try them; when that fails, or did (the way back was cut short),
        back to *before*. What fails before the program is replaced (the
        network is away, the disk is full) says nothing of the commit: it
        is tried again, six hours later, :data:`TRIES` times. Nor does what fails once this
        process was told to end, which its steps are told too: the next
        look goes on from there. Whatever happens is in the log, and
        nothing it meets is raised: a session is started again either
        way."""
        from . import moving  # noqa: F401  before the program's files change
        again = self.begun = False
        try:
            failed = read_state().get("failed", [])
            again = after in failed
            if not again:
                self._tell(f"renewing from {before} to {after}")
                try:
                    self._bring(after)
                    self._try()
                    write_state(installed=[after], under_way=[], failing="",
                                renewed=after)
                    self._tell(f"renewed from {before} to {after}")
                    return
                except Exception as exc:
                    log.info("helper start: a renewal failed", exc_info=True)
                    if not self.begun:
                        self._not_begun(before, after, exc)
                        return
                    if self.told:
                        self._tell(f"told to end on the way from {before} to "
                                   f"{after}: it goes on at its next look")
                        return
                    write_state(failed=[*failed, after], failing=after)
                    self._tell(f"{after} failed, and is not tried again: "
                               f"{exc}")
            self._bring(before)
            write_state(installed=[before], under_way=[])
            self._tell(f"back on {before}")
        except Exception as exc:
            log.info("helper start: a renewal broke off", exc_info=True)
            self._tell(f"it could not go back to {before}: "
                       f"{type(exc).__name__}: {exc}. "
                       + ("In a terminal here, once this helper has ended: "
                          "`tigerharness helper update --all`" if again else
                          "It tries that once more, at its next look"))
            if again:
                with contextlib.suppress(OSError, SetupError):
                    write_state(under_way=[])

    def _not_begun(self, before: str, after: str, why: Exception) -> None:
        """The program is as it was. One that an earlier renewal, cut
        short, had replaced already stays noted as under way."""
        if project.program_commit() == before:
            write_state(installed=[before], under_way=[])
        if self.told or isinstance(why, Busy):
            self._tell(f"not renewed: {why}")
            return
        state = read_state()
        tries = state.get("seen", {}).get("tries", 0) + 1
        write_state(seen={"commit": after, "at": self.clock(),
                          "tries": tries})
        if tries >= TRIES:  # each one ends a session: the lead is told
            write_state(failed=[*state.get("failed", []), after],
                        failing=after)
        self._tell(f"not renewed: {why}. Nothing was changed; {after} is " + (
            f"not tried again after {tries} times" if tries >= TRIES else
            f"tried again in {AGE_S / 3600:.0f} hours"))

    def _tell(self, text: str) -> None:
        """Log *text*, and show it, unless the terminal is gone."""
        with contextlib.suppress(OSError):
            note(text, self.clock())
        with contextlib.suppress(OSError):
            print(f"== This helper: {text}", file=self.out, flush=True)

    @contextlib.contextmanager
    def _alone(self) -> Iterator[None]:
        """While no wait and no take of the project runs, and nothing else
        in a sandbox: the wait of the session that ended ends within a
        minute or so."""
        from . import helper, moving
        until = self.clock() + helper.LOCK_WAIT_S
        while True:
            with moving.held(self.trust.parent) as free:
                left = sandboxed(self.proc)
                if free and not left:
                    yield
                    return
            if self.clock() >= until:
                raise Busy(f"a sandboxed process is left (process {left[0]})"
                           if left else
                           "another wait or take of this helper runs")
            self.sleep(helper.LOCK_RETRY_S)

    def _bring(self, commit: str) -> None:
        """What ``helper update --all`` does, for exactly *commit*: the
        program (:func:`.pinned.install`), which must then say that it is that commit's; the clone,
        once git's files in it are checked (:func:`.base.update`); and the
        setup, by the program just installed."""
        cfg = github.load_config(self.trust)
        with self._alone():
            # Before the program is a new one: it is not the commit's fault.
            try:
                base.refuse_links(self.clone / ".git")
            except SetupError as exc:
                raise Busy(str(exc)) from None
            pinned.install(commit, self._install_step)
            says = self._step("the new program", [
                self.program, "helper", "renew", "commit"]).split()
            if says != [commit]:
                raise Failed("the program is not the one just installed")
            base.update(self.clone, cfg.repo, cfg.base, self.run, commit)
            self._step("its setup", [self.program, "helper", "setup",
                                     "--again", "--unattended"])

    def _install_step(self, what: str, argv: list[str], cwd: Path,
                      more: dict[str, str]) -> str:
        self.begun = self.begun or what == pinned.INSTALL
        return self._step(what, argv, cwd, more)

    def _try(self) -> None:
        """The new program's ``wait`` must look for work, and refuse
        nothing. An order it finds is only named, and offered again."""
        self._step("its wait", [self.program, "helper", "wait", "--minutes",
                                "0"])

    def _step(self, what: str, argv: list[str], cwd: Path | None = None,
              more: dict[str, str] | None = None) -> str:
        """Run *argv*, bounded, with *more* variables: what it said. Into a file, not a pipe,
        which a process it leaves behind would hold open."""
        with tempfile.TemporaryFile() as said:
            try:
                done = self.run(argv, env={**self.own_env, **(more or {})},
                                cwd=cwd or self.clone, stdout=said, stderr=subprocess.STDOUT,
                                timeout=STEP_S)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise Failed(f"{what} did not run to its end "
                             f"({type(exc).__name__})") from None
            said.seek(0)
            words = said.read().decode("utf-8", "replace")
        if done.returncode != 0:
            raise Failed(f"{what} ended with exit code {done.returncode}: "
                         f"{' '.join(words.split())[-WORDS_MAX:]}")
        return words


def start(args: list[str], out: TextIO, *, trust: Path | None,
          clone: Callable[[], Path], program: str, env: dict[str, str],
          terminal: Callable[[], bool], plain: Callable[[], int],
          **stand_ins: Any) -> int:
    """``helper start``: a :class:`Keeper` when the trust file *trust*
    allows renewals and this helper can make them, else *plain*, which
    becomes the session. Said and logged, when it is allowed and cannot."""
    try:
        cfg = None if trust is None else github.load_config(trust)
    except SetupError:
        cfg = None  # the session's own commands say what is wrong
    if cfg is None or cfg.renew != "yes" or env.get(CHILD_ENV):
        return plain()
    try:
        keeper = Keeper(args, trust, clone(), program, env, out, **stand_ins)
        why = (cannot(cfg, keeper.clone, keeper.own_env, keeper.run)
               or ("" if terminal() else "it was not started in a terminal"))
    except (SetupError, OSError) as exc:
        why = str(exc)
    if why:
        with contextlib.suppress(OSError):
            note(f"started without renewals: {why}", time.time())
        print(f"This helper does not keep itself current this time: {why}.",
              file=out)
        return plain()
    return keeper.keep()


# ------------------------------------------------------------ helper renew

def show(cfg: Config) -> list[str]:
    """``helper renew``: whether it is allowed, and the log's end."""
    allowed = {"yes": "This helper keeps itself current: the Operator "
                      "allowed it. `tigerharness helper renew off` ends that.",
               "no": "This helper does not keep itself current. "
                     "`tigerharness helper renew on` allows it.",
               }.get(cfg.renew, "Whether this helper may keep itself current "
                                "was never asked: `tigerharness helper renew "
                                "on` allows it.")
    runs = project.program_commit()
    lines = last_lines()
    return [allowed, f"Its program is of commit {runs or '(not known)'}.",
            *([f"The end of {folder() / LOG}:", *(f"  {x}" for x in lines)]
              if lines else ["It has not tried to yet."])]


def allow(path: Path, cfg: Config, on: bool, out: TextIO) -> int:
    """``helper renew on`` and ``off``: write the choice."""
    why = (another_project(cfg) or no_linux()) if on else ""
    if why:
        print(f"{why[0].upper()}{why[1:]}. Nothing was written.", file=out)
        return 1
    github.write_config(path, replace(cfg, renew="yes" if on else "no"))
    said = (f"This helper may keep itself current: "
            f"{MEANS}. It begins the next time "
            f"`tigerharness helper start` runs. `tigerharness helper renew "
            f"off` ends it at once." if on else
            "This helper does not keep itself current any more: somebody "
            "runs `tigerharness helper update --all` here.")
    print(f"Written: {path}. {said}", file=out)
    return 0
