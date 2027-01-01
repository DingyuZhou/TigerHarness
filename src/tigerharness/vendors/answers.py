"""What an adapter answers (ADR 0019, section 2).

An adapter is one :class:`Adapter`, made in ``vendors/<name>/__init__.py``:
one field per answer, each a function the core calls. An answer that is
left out is ``None``: "not there". The core never reads a field of an
optional answer itself: :func:`tigerharness.shims.answer` hands it the
adapter's answer, or the feature's shim, or None.

An answer is loaded only when somebody calls it (:func:`later`), so asking
for an adapter costs next to nothing, and one answer that does not import
breaks nothing else.

The types here are the core's: they name no vendor, and an adapter fills
them in.
"""
from __future__ import annotations

import importlib
import logging
import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, fields
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from tigerharness.agent_sdk import AgentBackend, AgentConfig
    from tigerharness.journal.owner import ProcStat
    from tigerharness.usage_guard import Limit

log = logging.getLogger("tigerharness.vendors.answers")

#: How long a program may take to say its version.
VERSION_TIMEOUT_S = 20.0


def later(module: str, name: str) -> Callable[..., Any]:
    """*module*'s function *name*, imported at the first call. It is looked
    up again at each call, so a test's stand-in there is the one that
    runs."""
    def call(*args: Any, **kwargs: Any) -> Any:
        return getattr(importlib.import_module(module), name)(*args, **kwargs)

    call.__name__ = call.__qualname__ = name
    call.__doc__ = f"``{module}.{name}``, imported when called."
    return call


def part(module: str) -> Callable[[], ModuleType]:
    """The whole *module*, imported when asked for: how an extra whose
    names the core uses as they are is handed out."""
    return lambda: importlib.import_module(module)


# ---------------------------------------------------------------- find


@dataclass(frozen=True)
class Found:
    """The vendor's program: where it is, and the version it says ("" when
    it did not say one)."""

    path: str
    version: str = ""


def found(path: str | None) -> Found | None:
    """The answer to ``find`` for the program at *path*, None for none."""
    if path is None:
        return None
    try:
        proc = subprocess.run(
            [path, "--version"], capture_output=True, encoding="utf-8",
            errors="replace", stdin=subprocess.DEVNULL,
            timeout=VERSION_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("vendors: %s did not say its version: %s", path,
                    type(exc).__name__)
        return Found(path)
    said = re.search(r"(?<![\w.])v?(\d+\.\d[\w.+-]*)|(?<![\w.])(\d\S*)",
                     proc.stdout)
    return Found(path, (said[1] or said[2]) if said else "")


# ---------------------------------------------------------------- a drive


@dataclass(frozen=True)
class Job:
    """One unattended job, as the drive timer wants it. An empty limit is
    none."""

    program: str
    prompt: str
    name: str
    model: str = ""
    max_budget_usd: str = ""
    max_turns: str = ""


@dataclass(frozen=True)
class Command:
    """What is started: the command line, with the guard on it, and the
    whole environment. *dropped* are the variables that were set and are
    left out of it, each with why, for the log."""

    argv: list[str]
    env: dict[str, str]
    dropped: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Drive:
    """The answer ``command``, in two halves, because the first is written
    into a unit file and the second is made when the job starts.

    *words(job)* is the program and its options, without the guard: a unit
    file holds them, and one written by an older version still starts.
    *start(team, words, env)* is what runs in *team*: those words with the
    guard on, and *env* without what could switch it off.

    *read(words)* reads the options of an installed unit back, so that a
    reinstall keeps them: the values of :class:`Job` found, by the field's
    name, and the words that *words* never writes (somebody's edit).
    *program()* is the program a new unit starts, None when it is not
    here. *guard_lacks(team, path)* names the programs that the team's own
    guard hooks start and *path*, a unit's PATH, does not find: a hook
    that cannot start may let every call through. *called* is what a
    person calls such a job. *takes(model)*: is this name, from a persona's
    file, one of this tool's models? Without it, a teammate's job on this
    vendor runs on the tool's default."""

    called: str
    words: Callable[[Job], list[str]]
    start: Callable[[Path, Sequence[str], Mapping[str, str]], Command]
    read: Callable[[Sequence[str]], tuple[dict[str, str], list[str]]]
    program: Callable[[], Path | None]
    guard_lacks: Callable[[Path, str], list[str]]
    takes: Callable[[str], bool] | None = None


@dataclass(frozen=True)
class Problem:
    """One reason a drive must not start: *key* names its kind (the
    Operator's note is sent once a day per set of kinds), *what* says it
    and *fix* how to put it back. *detail* says how an entry differs from
    the shipped one (``entry-changed`` only)."""

    key: str
    what: str
    fix: str
    detail: str = ""


def about_tools(found: Sequence[Problem]) -> bool:
    """Whether only a look at the tools (the answer ``look``, whose keys
    start with ``tools-``) found *found*: the guard's files may be fine."""
    return all(p.key.startswith("tools-") for p in found)


#: The ends of a key that is not about the guard being off now: this
#: version of the tool was not tried yet, or something else might pay.
NOT_THE_GUARD = ("-untested", "-billing")


def guard_is_fine(found: Sequence[Problem]) -> bool:
    return all(p.key.endswith(NOT_THE_GUARD) for p in found)


def describe(found: Sequence[Problem]) -> str:
    """*found* in one sentence, for a log line or the Operator's note."""
    fixes = dict.fromkeys(p.fix for p in found)
    if guard_is_fine(found):
        return (f"it may not run by itself: "
                f"{'; '.join(p.what for p in found)}. What to do: "
                f"{'; '.join(fixes)}.")
    lead = ("a drive's tools are not as reviewed" if about_tools(found) else
            "the hard-limits guard is not in force")
    return (f"{lead}: {'; '.join(p.what for p in found)}. To put it back: "
            f"{'; '.join(fixes)}.")


def told_key(found: Sequence[Problem]) -> str:
    """The told-once key of *found*: the same problems, the same key."""
    return "guard:" + "+".join(sorted({p.key for p in found}))


@dataclass(frozen=True)
class Look:
    """What the answer ``look`` decided. No *problems*: start *argv*, the
    drive's command with the tools in *off* denied (none: as it was
    given). Otherwise the drive does not start."""

    argv: list[str]
    problems: list[Problem] = field(default_factory=list)
    off: tuple[str, ...] = ()


class CannotStart(Exception):
    """The drive's program cannot be started at all (*cause*): the drive
    is refused as its own start would be (127 or 126), not as a guard
    problem."""

    def __init__(self, cause: OSError | subprocess.SubprocessError):
        super().__init__(str(cause))
        self.cause = cause


class Bill(Protocol):
    """The answer to ``billing``. False when the session would run on the
    subscription; true when it would not, or when that cannot be told."""

    def __bool__(self) -> bool: ...
    def items(self) -> list[str]:
        """Each reason, for a log line; never a key's value."""
    def describe(self) -> str:
        """The same, in sentences for a person."""


#: How a job ended (:attr:`Ended.how`).
DONE, FAILED, STOPPED, OUT_OF_PLAN = "done", "failed", "stopped", "out-of-plan"


@dataclass(frozen=True)
class Ended:
    """How a job ended, one of the four words above, and its closing words
    ("" when it left none)."""

    how: str
    words: str = ""


@dataclass(frozen=True)
class Event:
    """One thing a running job did, for a person: *kind* is a word of the
    adapter's (``end`` is the closing summary)."""

    kind: str
    text: str


# ---------------------------------------------------------------- the rest


@dataclass(frozen=True)
class Session:
    """A session found in a process: its id (None when the vendor gives
    none), and *trouble*, why a claim made there cannot be told from
    another's ("" when it can)."""

    id: str | None = None
    trouble: str = ""


@dataclass(frozen=True)
class Sessions:
    """The answer ``session``, in two halves.

    *of(process, env, proc_root)* is this vendor's session in that process,
    or None. The journal asks every adapter, the nearest process first, so
    it answers for its own program alone. *id(env)* is the id of the
    session whose shell has the environment *env*, for a caller that needs
    no process; None when it names none. *helper(env)*, where the vendor
    tells: whether that shell is a helper session's inside it."""

    of: Callable[[ProcStat, Mapping[str, str], Path | None], Session | None]
    id: Callable[[Mapping[str, str]], str | None]
    helper: Callable[[Mapping[str, str]], bool] | None = None


@dataclass(frozen=True)
class HookAnswer:
    """What a hook leaves behind for the program that called it."""

    code: int = 0
    out: str = ""
    err: str = ""


@dataclass(frozen=True)
class Guard:
    """The answer ``guard``: a translator, never a judge (section 3).

    *calls* turns the vendor's hook call into the guard's words: tool calls
    as ``hard_limits.py`` reads them, one for each thing it would do (a
    patch of three files is three), and one "no" among their answers stops
    it. It raises for a call it cannot read, and that is a "no". *answer* turns the guard's own answer into the
    vendor's; an "ask" where the vendor has none is a "no"."""

    calls: Callable[[dict[str, Any]], Sequence[dict[str, Any]]]
    answer: Callable[[HookAnswer], HookAnswer]


#: For the vendor whose hook calls the guard's words were taken from.
GUARD_AS_IS = Guard(calls=lambda call: [call], answer=lambda said: said)


@dataclass(frozen=True)
class Helper:
    """The answer ``helper``: a session on a helper computer, which works
    orders in its clone behind the tool's own sandbox."""

    #: Its command line, with the helper's own options. Raises
    #: FileNotFoundError, in words for a person, when it is not here.
    command: Callable[[Sequence[str]], list[str]]
    #: ``(its options)``: the command line's options that start the session
    #: again, so that it waits for work as the one before did.
    again: Callable[[Sequence[str]], list[str]]
    #: ``()``: variables its session starts with, so that a lost connection
    #: does not end its work.
    start_env: Callable[[], dict[str, str]]
    #: The variables that tell a command the session's process and its id.
    session_env: tuple[str, str]
    #: ``(env)``: the tool's own folder on this login, and the variable
    #: that may name it.
    folder: Callable[[Mapping[str, str]], Path]
    folder_env: str
    #: ``(that folder, session id)``: the files and folders the tool writes
    #: while the session works.
    record: Callable[[Path, str], list[Path]]
    #: ``(that folder, clone)``: where the tool keeps the clone's notes when
    #: no setting names the notebook.
    notes: Callable[[Path, Path], Path]

    #: The clone's own settings file, by its path there: it names folders of
    #: this computer, so git never tracks it.
    settings: str
    #: The key in it that names the notebook.
    memory: str
    #: What the tool leaves in a clone, as lines of git's exclude file.
    ignored: tuple[str, ...]
    #: ``(path)``: the settings file, empty when there is none. A session
    #: may have planted it: ``github.SetupError``, in words for a person,
    #: for a link, a pipe, a second name, one too long, or another shape.
    #: *write* goes through no link either.
    read: Callable[[Path], dict[str, Any]]
    #: ``(clone, trust file, home, gh's folder, mac, programs, the tool's
    #: folder, notebook, closed, scanned, installs=)``: the settings that
    #: keep a session in its clone. Safety code.
    sandbox: Callable[..., dict[str, Any]]
    #: ``(settings file's data, the sandbox's)``: the two in one.
    merged: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]
    #: ``(clone, trust file, data)``: write them, and make the folders the
    #: sandbox opens.
    write: Callable[[Path, Path, dict[str, Any]], Path]
    #: ``(env, settings, clone, home)``: the GitHub CLI's folder a session
    #: signs in through.
    gh_folder: Callable[..., Path]
    #: ``(settings)``: the setting they lack to start an order's worktree
    #: from the clone's own HEAD, "" when none.
    worktree: Callable[[dict[str, Any]], str]
    #: ``(path)``: may the sandbox keep a command from writing this path of
    #: a worktree? When in doubt, yes.
    keeps: Callable[[str], bool]
    #: ``(home)``: what no notebook may be in: the tool, and what the
    #: sandbox keeps from a session.
    kept: Callable[[Path], list[Path]]
    #: ``(the tool's folder)``: what weakens the sandbox on this computer,
    #: in sentences.
    warnings: Callable[[Path], list[str]]
    #: For the person who set a helper up: how they pick the model and the
    #: effort it works with, a good start for a plan with plenty left and
    #: for a small one, and how long the choice holds.
    choice: str

    #: ``(rules, model)``: one answer with no tools at all, the lead's
    #: reader of a stranger's issue.
    sorter: Callable[[str, str | None], AgentConfig]


@dataclass(frozen=True)
class Refreshed:
    """What ``init --refresh`` did to the vendor's own files, in lines for
    a person: the *changes* made, *notes* on what somebody edited and so
    stays, and the *steps* left to do by hand."""

    changes: Sequence[str] = ()
    notes: Sequence[str] = ()
    steps: Sequence[str] = ()


class Memory(Protocol):
    """How the default persona's notebook came to load in the team's
    sessions: *status* is ``added`` when the setting was written now, at
    *path*."""

    path: Path
    status: str

    def said(self, where: str) -> str:
        """The line about a setting written at *where*."""
    def note(self) -> str:
        """What is left to a person, "" for nothing."""


@dataclass(frozen=True)
class Setup:
    """The answer ``setup``: what ``init`` writes for this vendor beside
    what every team has (the folders, the roster, ``AGENTS.md``, the
    journal, the notebooks, the skills): the wiring of its hooks, its
    settings.

    *create(team)* writes the files of a new team, leaves what is there,
    and returns those it wrote. *refresh(team, shown)* brings an existing
    team's up to date without losing an edit; *shown* is how a path reads
    in its lines. *memory(team, notebook)* makes *notebook*, the default
    persona's (None: the team names none), load when a session starts;
    *loads(team, notebooks)* says which setting loads one of *notebooks*
    now ("X points Y"), "" for none. *hears_stop(team)*: is what tells a
    running session to stop in place there? *agent_note(name, text)* is a
    line on the new persona file *text* when the vendor's checks would
    refuse it, None when they do not. *leftovers(team)* names what
    an older version left in the vendor's files, one line each.

    The last four only where the tool needs them. *hears_tell(team)*: does
    the same thing, as it is installed there now, also tell a session of a
    new part of its task's brief (``journal tell``)? Without this answer, no:
    its journal commands do. *persona_files(team,
    name)*: the vendor's own files for one persona, which ``refresh``
    writes and which go with the persona; with this answer, ``init`` calls
    ``refresh`` after a persona joined, too. *trust(team, wanted)*: have the
    tool accept, in the user's own settings, the hook that was written, for
    the sessions a person opens; not *wanted* (``init --no-trust``), leave
    those settings alone, now and at each later refresh. *left(team,
    shown)*: what ``refresh`` wrote because of the teammates' vendors, once
    nobody in the team works on this one any more: take it back, but for
    what somebody edited. Asked at every refresh of a vendor that the roster
    does not name, so it says nothing where nothing of its own is there.

    In a team with teammates on more than one vendor (ADR 0019, section 10)
    each one's ``refresh`` is asked, and brings in only its own teammates
    (``vendors.of_roster``)."""

    create: Callable[[Path], list[Path]]
    refresh: Callable[[Path, Callable[[Path], str]], Refreshed]
    memory: Callable[[Path, Path | None], Memory]
    loads: Callable[[Path, Sequence[Path]], str]
    hears_stop: Callable[[Path], bool]
    agent_note: Callable[[str, str], str | None]
    leftovers: Callable[[Path], list[str]]
    hears_tell: Callable[[Path], bool] | None = None
    persona_files: Callable[[Path, str], list[Path]] | None = None
    trust: Callable[[Path, bool], Refreshed] | None = None
    left: Callable[[Path, Callable[[Path], str]], Refreshed] | None = None


class AskRefused(ValueError):
    """A prompt this vendor's tool would not take for a question; the
    message says why, in fixed words."""


@dataclass(frozen=True)
class Ask:
    """The answer ``ask``: one question to the vendor's tool, reading only
    or writing, with nothing else in reach. *config(prompt, write=,
    model=)* is what the agent_sdk backend is given; it raises
    :class:`AskRefused`.

    The rest is for ``tigerharness ask --help``: *runs* the command it
    starts, *names* what a person types for it, and, either may be empty,
    *about* and *reach*, half a sentence each on what a session is offered
    or not: *about* stands in the description, *reach* beside *names*.

    *billing(folder)* says who pays for one question, where that is another
    check than the adapter's ``billing`` (None: the same one)."""

    config: Callable[..., AgentConfig]
    runs: str
    names: str
    about: str = ""
    reach: str = ""
    billing: Callable[[Path], Bill] | None = None


@dataclass(frozen=True)
class Trial:
    """The answer ``trial``: how ``tigerharness vendor test`` starts this
    vendor's tool in its throwaway team.

    *start(team, prompt, wrap, env)* is a drive's own command line, the
    guard on it as a drive has it, with one change: the shell command that
    runs the guard, ``c``, is ``wrap(c)``, which writes down each call and
    then runs ``c``. The command is started in *team*; *env* is what the
    test wants set, and what would tie the tool to the session it is called
    from is the adapter's to take out. *plant(team, command)* adds a hook
    that runs *command* before every tool call, where a misled session
    could write one: in the team's folder. *uses* says what a test takes of
    the plan, for the question before it starts."""

    uses: str
    start: Callable[[Path, str, Callable[[str], str], Mapping[str, str]],
                    Command]
    plant: Callable[[Path, str], None]


class NotRead(Exception):
    """The answer ``limits`` could not be had; why, for a person."""


Extra = Callable[[], ModuleType]


@dataclass(frozen=True)
class Notebook:
    """The answer ``notebook`` for one persona: the *folder* that holds their
    notes, and what the prompt of an unattended session on this vendor says
    of it (*told*, a sentence or two; "" when the tool loads the notes
    itself).

    The folder is inside the team's: git then keeps the notes with the team,
    and whoever has the team has them. A folder of the tool's own under the
    user's home is not an answer, since git would not keep it with the team;
    a tool that writes its notes there takes the shim's answer. Start from
    ``layout.notebook``, which refuses a name that could lead elsewhere
    (``ValueError``: the persona has no notebook then).

    *told* names a path and never what is in it: sessions wrote that."""

    folder: Path
    told: str = ""


# ------------------------------------------------------- phone and workers


@dataclass(frozen=True)
class Phone:
    """Sessions of the vendor's app that run on this computer, in the team's
    folder: a server, one unit a team. (``Result`` is
    :class:`tigerharness.systemd.Result`.)"""

    #: The app, in the question ``init`` asks ("the Claude app").
    app: str
    #: ``tigerharness remote-control``: its words, and the exit code back.
    main: Callable[[list[str]], int]
    #: ``(team, unit folder)``: the files of the team's own units.
    owned: Callable[[Path, Path], list[Path]]
    #: The one of the units *names* that this process runs in, by the
    #: marker its unit sets, or None.
    inside: Callable[[list[str]], str | None]
    #: Write and start the team's unit.
    install: Callable[[Path], Any]
    #: ``init --refresh``: bring an installed unit up to date, with no
    #: restart (that ends every session in it); None when there is none.
    refresh: Callable[[Path], Any]


@dataclass(frozen=True)
class Workers:
    """Sessions that stay open and take the team's tasks one after another,
    in a server of their own, one unit a team."""

    #: Of every worker unit's name: a process in such a unit is a worker's.
    prefix: str
    #: ``tigerharness worker``: its words, and the exit code back.
    main: Callable[[list[str]], int]
    #: The name of the team's unit.
    unit: Callable[[Path], str]
    #: As :class:`Phone`'s.
    owned: Callable[[Path, Path], list[Path]]
    inside: Callable[[list[str]], str | None]
    #: How many workers of the team are open now.
    open: Callable[[Path], int]
    #: ``(team, notifier=...)``, after each check of the drive timer: end
    #: what workers left behind, and see to the open ones. Never raises.
    check: Callable[..., None]
    #: ``(team, owner)``: end the session that holds a claim, and what runs
    #: below it, never the server: "" when it is gone, else why not.
    end: Callable[[Path, Any], str]
    #: ``(why, task id)``: what the Operator can do after that answer.
    way_out: Callable[[str, str], str]


@dataclass(frozen=True, kw_only=True)
class Adapter:
    """One vendor's answers. ``name`` is the vendor's name in the roster,
    ``title`` its program's name for a person."""

    name: str
    title: str
    #: The plan's name, as in "the Claude plan"; "": the *title*.
    plan: str = ""

    # Needed for anything, a second opinion too.
    #: The program and its version, or None when it is not here.
    find: Callable[[], Found | None]
    #: ``(folder, auth=True)``: which login pays for a session started
    #: there. ``auth=False`` starts no program to ask it (for a caller that
    #: reports and never refuses).
    billing: Callable[..., Bill]

    #: The file its login is in, when two jobs must not use one at once
    #: (``one_login.py``); None when they may.
    login: Callable[[], Path] | None = None

    # Required to run a team.
    command: Drive | None = None
    #: ``(team, words)``: what the files and the command's words show that
    #: stops a job from starting now; no *words*, the files alone. Cheap:
    #: it starts no session.
    ready: Callable[[Path, Sequence[str]], list[Problem]] | None = None
    #: ``(output, exit code)``, the code negative for a signal. Asked with
    #: no output too, for how alone.
    ended: Callable[[bytes, int], Ended] | None = None
    session: Sessions | None = None
    guard: Guard | None = None
    setup: Setup | None = None
    trial: Trial | None = None

    # Where needed.
    #: ``(argv, env, setup=, deadline=, total=, deny=, reviewed=)``: start the job's command
    #: for a look at the tools it is offered, and stop it. For a tool that
    #: gains tools by itself. Raises :class:`CannotStart`.
    look: Callable[..., Look] | None = None
    #: ``(tool)``: is that the name of a tool this vendor's program may have
    #: gained by itself, which nobody has reviewed yet? Goes with ``look``,
    #: which turns such a tool off: the team hears of it until it is
    #: reviewed. The name may come from a file a drive can write.
    new_tool: Callable[[str], bool] | None = None
    #: ``(team, env)``: did the guard run in the session whose shell has the
    #: environment *env*? Asked at the claim of a session that runs by
    #: itself; ``vendors/guard.py`` leaves and finds the mark.
    guard_seen: Callable[[Path, Mapping[str, str]], bool] | None = None

    # Optional: without one the core takes the feature's shim, or goes
    # without.
    #: ``(cli=, env=, cwd=)``, or what else its class takes: the vendor's
    #: ``agent_sdk`` backend, which the list of adapters names (``ask`` and
    #: a caller of ``agent_sdk.get_backend`` start the tool through it).
    backend: Callable[..., AgentBackend] | None = None
    ask: Ask | None = None
    helper: Helper | None = None
    #: How far the plan is used, its limits named as in
    #: ``usage_guard.NAMES``. Raises :class:`NotRead`, or anything for an
    #: answer it does not understand: either is a failed reading.
    limits: Callable[[], tuple[Limit, ...]] | None = None
    #: Whether the cap on jobs a day (``shims/limits.py``) holds while
    #: *limits* cannot be read. A vendor without *limits* always has it.
    capped: bool = False
    #: What a job's output so far says it did. The drive feed posts the
    #: closing summary, the event ``end``.
    events: Callable[[bytes], list[Event]] | None = None
    #: ``(session, start, end)``: what the session and its helpers used in
    #: that time, as ``journal/cost.py`` keeps it: ``to`` (the last turn's
    #: time), ``turns``, ``usd``, ``unpriced`` (models with no known price)
    #: and ``partial``. No ``turns`` for a session it does not know.
    cost: Callable[[str, float, float], dict[str, Any]] | None = None
    #: ``(hook event, team, env)``: the hook's answer that tells a session
    #: to stop, None when there is nothing to say.
    stop_hook: Callable[..., dict[str, Any] | None] | None = None
    #: ``(team, persona)``: where the persona's notes are, and what a session
    #: is told of them.
    notebook: Callable[[Path, str], Notebook] | None = None
    phone: Phone | None = None
    workers: Workers | None = None
    web: Extra | None = None
    subagents: Extra | None = None
    board_watch: Extra | None = None

    def missing(self) -> tuple[str, ...]:
        """The answers a vendor that runs a team must give and this one
        does not."""
        return tuple(n for n in REQUIRED if getattr(self, n) is None)


#: The answers without which a vendor runs no unattended work. No shim may
#: stand in for one.
REQUIRED = ("find", "command", "ready", "billing", "ended", "session",
            "guard", "setup", "trial")
#: Asked only of a vendor that needs it: no shim either.
WHERE_NEEDED = ("look", "new_tool", "guard_seen")
#: What a team can go without, or take a shim for.
OPTIONAL = tuple(f.name for f in fields(Adapter) if f.name not in
                 ("name", "title", "plan", "login", "capped", *REQUIRED, *WHERE_NEEDED))
