"""Random walks over the task states: long sequences of journal commands on
a real temporary journal, with the rules below checked after every step.

A walk is a list of steps. Each is a journal command run by one of a small
cast (the Operator's terminal, two sessions of one VS Code process, a
session in another pid namespace, two drives), or something that happens to
them: a process dies or starts, the computer restarts, the Claude plan is
used up, a command is killed between two of its writes. Which session is
alive is the fake ``/proc``'s to say, so nothing real is ever ended.

**The rules**, each from the docs, by the word its failure starts with:

- *place*: a task is in exactly one folder, the one its state belongs in,
  and the sweep files it in exactly one class (docs/journal.md); one that
  waits for an answer holds its question.
- *fields*: a claim is ``session_ref`` and ``owner`` together, on an
  ``in_progress`` task only, and only a claimed task is asked to stop;
  ``pending`` means never claimed, and only a task never claimed has an
  ``after`` list; no waits form a loop (docs/subscription-backend.md).
- *offer*: ``due`` offers resumable tasks, else pending ones while there is
  room, and starts none while the Claude plan is used up; the drive timer
  starts as many as the team's setting allows, and no more; a task the sweep
  would hand a drive can be claimed, and one it would not cannot
  (docs/drive-timer.md).
- *way_back*: a task nobody holds can be brought back to a drive by the
  journal's own commands.
- *moves*: a refused command changes nothing, and no command changes
  another task; a state changes only as the table in
  docs/subscription-backend.md ("State transitions") says.
- *holder*: a live session keeps its task until it lets go, a person forces
  it, or ``--now`` ends it; a task is busy as long as its holder runs, or
  cannot be checked; a claim makes the claimer the holder, a release leaves
  none, and a resume none that is gone (docs/journal-instant-resume.md). A
  session can always let go of its own task.
- *stop*: a stopped task is not taken until it is resumed, and the session
  working on it hears of the stop, as a drive does when the Claude plan is
  nearly used up (docs/journal.md, "Stopping a task").
- *wait*: a task starts only once each task it waits for is done and was
  not aborted.
- *counts*: ``sessions`` counts the claims, and ``max_sessions`` rises only
  as that page's field table says.
- *note*: ``next_action`` is only replaced by a command that says so.
- *words*: a claim parks again a task whose last question has no answer in
  ``journal/operator/`` (a park that was cut off, or a task put back by
  hand), and nothing else is offered and refused.

**Running it longer.** The suite walks a few fixed seeds. By hand, name the
seeds::

    JOURNAL_FUZZ=0-999 uv run pytest -q tests/journal/test_state_fuzz.py

A failure prints the rule, the shortest sequence found that breaks it, and
the seed; ``JOURNAL_FUZZ=<seed>`` walks that one again.
"""

from __future__ import annotations

import contextlib
import io
import itertools
import logging
import os
import random
import shutil
import subprocess
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from unittest import mock

import pytest

from tests.conftest import FakeUsage, usage_answer
from tests.journal.test_cli import _asked
from tests.journal.fakeproc import PIDNS, FakeProc
from tigerharness import drive_timer, stop_check, usage_guard
from tigerharness import systemd as sd
from tigerharness.journal import cli, deps, due, operator_words, owner
from tigerharness.journal.models import (
    ABORTED_PREFIX, JournalModelError, State, Status, read_status,
)
from tigerharness.journal.owner import Owner
from tigerharness.journal.paths import JournalPaths
from tigerharness.journal.sweep import SweepResult, sweep

STEPS = 120
DEFAULT_SEEDS = "0-39"

FOLDERS = ("active", "needs_input", "done")
#: The states a task may be in, by folder. ``done`` in ``active/`` waits for
#: the next sweep.
STATES_IN = {
    "active": {State.PENDING, State.IN_PROGRESS, State.PAUSED, State.BLOCKED,
               State.DONE},
    "needs_input": {State.NEEDS_INPUT},
    "done": {State.DONE},
}
#: "State transitions" in docs/subscription-backend.md, and the text below
#: the table: by command, the states it may move a task from, and to. Any
#: other command, and any other state, stays as it is.
P, I, Z, B, N, D = (State.PENDING, State.IN_PROGRESS, State.PAUSED,
                    State.BLOCKED, State.NEEDS_INPUT, State.DONE)
MOVES: dict[str, dict[State, set[State]]] = {
    # To needs_input: the task asked the Operator, and has no answer.
    "claim": {P: {I, N}, I: {B, N}},
    # From needs_input, where a park that was killed left it in active/:
    # parking it again moves the folder.
    "release": {I: {Z, B, N, D}, B: {I, N, D}, P: {D}, N: set()},
    "stop": {P: {Z}, I: {Z}},
    "resume": {Z: {P, I}},
    "answer": {N: {I}},
    "abort": {s: {D} for s in (P, I, Z, B, N)},
}

PARSER = cli.build_parser()

#: One step: who does it ("world" for what merely happens), its words (the
#: command's own, with tasks as ``t1``, ``t2``...), and, for a command that
#: is killed, before which of its writes and moves.
Step = tuple[str, tuple[str, ...], int]


class Broken(AssertionError):
    """A rule does not hold."""

    def __init__(self, rule: str, why: str) -> None:
        super().__init__(f"{rule}: {why}")
        self.rule = rule


class Killed(BaseException):
    """The command's process is killed here."""


@dataclass
class Session:
    """One of the cast, as the fake ``/proc`` has it."""

    pid: int = 0
    starttime: int = 0
    sid: str = ""
    ns: str = PIDNS
    unit: str | None = None
    #: The task a drive was started for.
    job: str = ""
    #: ``systemctl stop`` does not end it.
    stubborn: bool = False
    alive: bool = False


@dataclass(frozen=True)
class Task:
    """A task as it is on disk."""

    folder: str
    status: Status


OPERATOR = "operator"
SAME_PROCESS = ("code-a", "code-b")
DRIVES = ("drive-1", "drive-2")
SESSIONS = (*SAME_PROCESS, "boxed", *DRIVES)
#: The sessions that are not in the cast's own pid namespace.
BOXED_NS = "pid:[4026539999]"


class World:
    """A team with a journal, and the cast at work on it."""

    #: What was found out for *offer* (whether a task like this can be
    #: claimed) and for *way_back* (it can be brought back), by
    #: :meth:`_like`: finding out runs commands on a copy of the journal.
    claimable: dict[tuple, bool] = {}
    comes_back: set[tuple] = set()

    def __init__(self, home: Path, patch: pytest.MonkeyPatch,
                 usage: FakeUsage) -> None:
        self.home = home
        self.team = home / "Tigers"
        (self.team / "configs").mkdir(parents=True)
        (self.team / "configs" / "personas.yaml").write_text("personas: []\n")
        self.paths = JournalPaths(root=self.team / "journal").ensure()
        self.prd = home / "prd.md"
        self.prd.write_text("# A task\n")
        self.usage = usage
        #: What the steps made them: whether the Claude plan is used up, or
        #: was until a moment ago, and how many tasks the team works on at
        #: once.
        self.used_up = False
        self.lately = False
        self.parallel = 1
        self.proc = FakeProc(home / "proc")
        patch.chdir(self.team)
        patch.setattr(owner, "PROC_ROOT", self.proc.root)
        patch.setattr(sd, "_systemctl", self._systemctl)
        # Building it takes longer than most commands.
        patch.setattr(cli, "build_parser", lambda: PARSER)
        self._reading(10)
        self.pids = itertools.count(10_000_001)  # past any real pid
        self.cast = {OPERATOR: Session(alive=True)}
        self.cast |= {name: Session() for name in (*SESSIONS, "probe")}
        self.cast["boxed"].ns = BOXED_NS
        for name in ("code-a", "boxed", "probe"):
            self._start(name)
        #: Each task's id, by the name the steps use.
        self.ids: dict[str, str] = {}
        # What the rules remember of each task.
        self.claims: dict[str, int] = {}
        self.waits: dict[str, list[str]] = {}
        self.stopped: set[str] = set()
        self.aborted: set[str] = set()
        #: Tasks whose move a kill cut off, not yet put right.
        self.half_moved: set[str] = set()
        self.before = self.tasks()
        self.tree_before = self.tree()

    # ---- the cast ----

    def _start(self, name: str, job: str = "", stubborn: bool = False) -> None:
        """*name*'s session begins, in a new process (the VS Code process
        hosts two of them), as the drive of the task *job* if one is named."""
        unit = job and drive_timer.drive_unit_name(
            self.team.resolve(), self.ids[job]) or None
        pid = next(self.pids)
        for who in (SAME_PROCESS if name in SAME_PROCESS else (name,)):
            s = self.cast[who]
            s.pid, s.starttime, s.sid = pid, 700, f"{who}-{pid}"
            s.unit, s.job, s.stubborn, s.alive = unit, job, stubborn, True
        self.proc.add(pid, "claude", starttime=700, unit=unit)

    def _end(self, name: str, how: str = "gone") -> None:
        """*name*'s process ends: it is gone, or a zombie, or its pid is
        another process's by now."""
        s = self.cast[name]
        if not s.alive:
            return
        for other in self.cast.values():
            if other.pid == s.pid:
                other.alive = False
        self.proc.kill(s.pid)
        if how == "zombie":
            self.proc.add(s.pid, "claude", starttime=s.starttime, state="Z")
        elif how == "reused":
            self.proc.add(s.pid, "claude", starttime=s.starttime + 1)

    def _restart(self) -> None:
        """The computer restarts."""
        for name in SESSIONS:
            self._end(name)
        self.proc.boot_id = f"{self.proc.boot_id[:-2]}{next(self.pids) % 100:02d}"
        boot = self.proc.root / "sys" / "kernel" / "random" / "boot_id"
        boot.write_text(self.proc.boot_id + "\n")

    def _systemctl(self, args: list[str], timeout: float = 0,
                   ) -> "subprocess.CompletedProcess[str]":
        if args[0] == "stop":
            for name in DRIVES:
                s = self.cast[name]
                if s.unit == args[1] and not s.stubborn:
                    self._end(name)
        return subprocess.CompletedProcess(args, 0, "", "")

    def identity(self, who: str) -> Owner:
        """The owner a claim by *who* records."""
        if who == OPERATOR:  # no agent: the terminal's shell
            return Owner(os.getppid(), 100, self.proc.boot_id, PIDNS,
                         os.getuid())
        s = self.cast[who]
        return Owner(s.pid, s.starttime, self.proc.boot_id, s.ns, os.getuid(),
                     s.sid)

    def lives(self, held: Owner | None) -> bool:
        """Whether the session *held* names still runs."""
        return any(s.alive and self.identity(name) == held
                   for name, s in self.cast.items())

    def busy(self, status: Status, ns: str = PIDNS) -> bool:
        """Whether a session is on the task *status*, as far as can be told
        from the pid namespace *ns*: it runs, or is in another one of this
        boot, where nobody in *ns* can look."""
        held = status.owner
        return held is not None and (
            self.lives(held)
            or held.pidns != ns and held.boot_id == self.proc.boot_id)

    def drives(self) -> set[str]:
        """The tasks whose drive runs, claimed yet or not."""
        return {self.ids[self.cast[d].job] for d in DRIVES
                if self.cast[d].alive}

    def plan(self, used_up: bool, ago: float = 0.0) -> None:
        """The Claude plan is nearly used up, or has room again since *ago*
        seconds."""
        self.used_up = used_up
        self.lately = used_up or ago < usage_guard.LATELY_S
        self._reading(95 if used_up else 10)
        usage_guard._save_pause(self.paths, usage_guard.Pause(
            paused=used_up, why="the plan is used up",
            until=time.time() + (3600 if used_up else -ago)))

    def _reading(self, percent: int) -> None:
        """What Claude Code says of the plan from now on."""
        self.usage.out = usage_answer(percent)
        usage_guard.usage_file().unlink(missing_ok=True)

    # ---- the journal ----

    def tasks(self) -> dict[str, Task]:
        """Every task by name, in the order they were made; *place* breaks
        when one is in two folders."""
        found: dict[str, Task] = {}
        for folder in FOLDERS:
            for path in (self.paths.root / folder).iterdir():
                name = path.name.split("-")[2]
                if name in found:
                    raise Broken("place", f"{name} is in {found[name].folder}/ "
                                          f"and in {folder}/")
                found[name] = self._read(name, path)
        # Sorted, or the same seed would walk another way on another disk.
        return dict(sorted(found.items(), key=lambda kv: int(kv[0][1:])))

    def _read(self, name: str, path: Path) -> Task:
        """The task *name*, in the folder *path*."""
        try:
            status = read_status(path / "status.json", path.name)
        except (JournalModelError, OSError) as exc:
            raise Broken("place", f"{name} cannot be read: {exc}") from exc
        return Task(path.parent.name, status)

    def tree(self) -> dict[str, bytes]:
        """Every file of the journal but its locks."""
        found = {}
        for folder, _, files in os.walk(self.paths.root):
            if not folder.endswith(".locks"):
                for name in files:
                    path = os.path.join(folder, name)
                    with open(path, "rb") as fh:
                        found[path] = fh.read()
        return found

    def run(self, who: str, words: tuple[str, ...],
            paths: JournalPaths | None = None) -> int:
        """Run a journal command as *who*: its exit code."""
        s = self.cast[who]
        # The shell the command runs in, a child of the session.
        self.proc.add(os.getppid(), "bash", ppid=s.pid or 1)
        self.proc.set_pidns(s.ns)
        env = {"CLAUDE_CODE_SESSION_ID": s.sid} if s.sid else {}
        if s.unit:
            env[drive_timer.INSIDE_ENV] = s.unit
        argv = ["--journal-dir", str((paths or self.paths).root),
                *(self.ids.get(w, w) for w in words)]
        if words[:1] == ("answer",):
            # The Operator's session names the question it read.
            argv[3:3] = _asked((paths or self.paths).root, argv[3])
        said = io.StringIO()
        try:
            with (mock.patch.dict(os.environ, env),
                  contextlib.redirect_stdout(said),
                  contextlib.redirect_stderr(said)):
                return cli.main(argv)
        except Exception as exc:
            raise Broken("no traceback", f"{' '.join(words)}: {exc!r}") from exc
        finally:
            self.proc.set_pidns(PIDNS)

    @contextlib.contextmanager
    def killed_before(self, nth: int) -> Iterator[None]:
        """The command run inside is killed right before its *nth* write or
        move (0: never)."""
        left = itertools.count(nth - 1, -1)

        def or_die(do: Callable) -> Callable:
            def wrapped(*args, **kwargs):
                if next(left) == 0:
                    raise Killed
                return do(*args, **kwargs)
            return wrapped

        with (mock.patch.object(cli, "_write_atomic",
                                or_die(cli._write_atomic)),
              mock.patch.object(operator_words, "_write_atomic",
                                or_die(operator_words._write_atomic)),
              mock.patch.object(JournalPaths, "_move_task",
                                or_die(JournalPaths._move_task))):
            yield

    # ---- one step ----

    def do(self, step: Step) -> None:
        """Take *step*, and check every rule."""
        who, words, kill = step
        if who == "world":
            self._happens(*words)
            self.check()
            return
        if not self.cast[who].alive:
            return
        code: int | None  # None: it was killed
        try:
            with self.killed_before(kill):
                if words[0] == "new":
                    code = self._new(who, *words[1:])
                else:
                    code = self.run(who, words)
        except Killed:
            code = None
        if words[0] == "parallel" and code == 0:
            self.parallel = int(words[1])
        after = self.tasks()
        self._rule_moves(words, code, after)
        name = next((w for w in words if w in self.ids), "")
        if name and words[0] != "new":
            self._one_task(who, words, code, name, self.before[name],
                           after[name])
        self.check()

    def _new(self, who: str, name: str, *words: str) -> int:
        code = self.run(who, ("new", "--prd", str(self.prd), "--persona", "P",
                              "--slug", name, *words))
        for path in self.paths.active.iterdir():
            if path.name.split("-")[2] == name:
                self.ids[name] = path.name
                self.claims[name] = 0
                self.waits[name] = [w for w in words if w in self.ids]
        return code

    def _happens(self, what: str, *args: str) -> None:
        if what == "dies":
            self._end(*args)
        elif what == "starts" and not self.cast[args[0]].alive:
            self._start(args[0])
        elif what == "drive" and not self.cast[args[0]].alive:
            # A task's drive is one unit, so it has one at a time.
            if args[1] in self.ids and self.ids[args[1]] not in self.drives():
                self._start(args[0], args[1], stubborn="stubborn" in args)
        elif what == "restart":
            self._restart()
        elif what == "plan":
            self.plan(used_up=args[0] == "used-up",
                      ago=float(args[1]) if args[1:] else 0.0)

    # ---- the rules about what one command did ----

    def _one_task(self, who: str, words: tuple[str, ...], code: int | None,
                  name: str, was: Task, now: Task) -> None:
        """*who* ran the command *words* on task *name*."""
        verb, old, new = words[0], was.status, now.status
        if (new.state not in STATES_IN[now.folder]
                and name not in self.half_moved):
            if code is not None:
                raise Broken("place", f"{name} is {new.state.value} in "
                                      f"{now.folder}/")
            self.half_moved.add(name)
        self._rule_holder(who, words, code, name, old, new)
        if code is None:
            code = self._got_to(who, words, old, new)
        if verb == "after" and code == 0:
            if "--clear" in words:
                self.waits[name] = []
            elif words[2:]:
                self.waits[name] = list(words[2:])
        if verb == "abort" and new.state is State.DONE is not old.state:
            self.aborted.add(name)
        if new.stop_asked or verb == "stop" and code == 0:
            self.stopped.add(name)
        if (verb == "resume" and code == 0
                or new.state in (State.BLOCKED, State.NEEDS_INPUT, State.DONE)):
            self.stopped.discard(name)
        claimed = (verb == "claim" and code == 0
                   and old.owner != self.identity(who))
        if claimed:
            self._rule_wait_and_stop(name, old)
            self.claims[name] += 1
        if (verb == "step-done" and code == 0
                and old.state is not State.IN_PROGRESS):
            raise Broken("moves", f"step-done took a step of {name}, which is "
                                  f"{old.state.value}")
        self._rule_counts(who, verb, code, name, old, new)
        self._rule_note(words, code, name, old, new)

    def _got_to(self, who: str, words: tuple[str, ...],
                old: Status, new: Status) -> int:
        """The exit code to judge a killed command by. A command's change of
        a task's status is all there or not there at all, so it is one that
        was done (0), or one that never ran (1)."""
        if words[0] == "claim":  # one at the cap changes it, and is refused
            return 0 if new.owner == self.identity(who) else 1
        if "--now" in words and new.stop_asked:
            return 1  # it only asked the session to stop, so far
        return 0 if new != old else 1

    def _rule_moves(self, words: tuple[str, ...], code: int | None,
                    after: dict[str, Task]) -> None:
        verb, named = words[0], [w for w in words if w in self.ids][:1]
        for name, was in self.before.items():
            now = after.get(name)
            if now is None:
                raise Broken("moves", f"{name} is gone")
            if now == was:
                continue
            if verb == "sweep":
                if was.status.state is State.DONE and now.folder == "done":
                    continue
                raise Broken("moves", f"the sweep changed {name}")
            if name not in named:
                raise Broken("moves", f"{' '.join(words)} changed {name}")
            old, new = was.status.state, now.status.state
            if old is not new and new not in MOVES.get(verb, {}).get(old, set()):
                raise Broken("moves", f"{verb} made {name} {new.value} from "
                                      f"{old.value}")
        if code in (0, None):
            return
        # Three refusals change the task: a claim at the cap blocks it, one
        # of a task with an unanswered question parks it again, and `--now`
        # asks a session it cannot end to stop.
        blocked = verb == "claim" and any(
            after[n].status.state in (State.BLOCKED, State.NEEDS_INPUT)
            for n in named)
        tree = self.tree()
        if tree != self.tree_before and not blocked and "--now" not in words:
            changed = sorted(os.path.relpath(f, self.paths.root)
                             for f in tree.keys() | self.tree_before.keys()
                             if tree.get(f) != self.tree_before.get(f))
            raise Broken("moves", f"{verb} was refused (exit {code}), and "
                                  f"changed {', '.join(changed)}")

    def _rule_holder(self, who: str, words: tuple[str, ...], code: int | None,
                     name: str, old: Status, new: Status) -> None:
        me, verb = self.identity(who), words[0]
        if code == 0 and verb == "claim" and new.owner != me:
            raise Broken("holder", f"{who} claimed {name}; its owner is "
                                   f"{new.owner}")
        if code == 0 and verb in ("release", "abort", "answer") and new.owner:
            raise Broken("holder", f"{verb} left {name} held")
        if code == 0 and verb == "resume" and new.owner and not (
                self.lives(new.owner) or new.owner.pidns != me.pidns):
            raise Broken("holder", f"resume left {name} held by a session "
                                   f"that is gone")
        if code and verb == "release" and old.owner == me and not (
                "needs_input" in words and "--question" not in words):
            raise Broken("holder", f"{who} cannot let go of {name}")
        # Still alive after the command: `--now` did not end it.
        taken = self.lives(old.owner) and new.owner != old.owner
        if taken and not (
                verb in ("release", "abort") and old.owner == me
                or verb == "release" and "--force" in words
                # It cannot see whether the holder runs, so a person says.
                or verb == "release" and old.owner.pidns != me.pidns):
            raise Broken("holder", f"{who}'s {verb} took {name} from a live "
                                   f"session ({old.owner})")

    def _rule_wait_and_stop(self, name: str, old: Status) -> None:
        if name in self.stopped:
            raise Broken("stop", f"{name} was stopped, and was claimed")
        if old.sessions:
            return
        for dep in self.waits[name]:
            state = self.before[dep].status.state
            if state is not State.DONE or dep in self.aborted:
                raise Broken("wait", f"{name} waits for {dep}, which is "
                                     f"{state.value}, and was claimed")

    def _rule_counts(self, who: str, verb: str, code: int, name: str,
                     old: Status, new: Status) -> None:
        if new.sessions != self.claims[name]:
            raise Broken("counts", f"{name} was claimed {self.claims[name]} "
                                   f"times; its sessions are {new.sessions}")
        cap, at_cap = old.max_sessions, old.sessions >= old.max_sessions
        put_back = verb == "release" and new.state is State.IN_PROGRESS
        if code == 0:
            # A person gives a task nobody works on one more; a drive that
            # the usage pause cut short gets back what it used.
            if at_cap and (verb in ("resume", "answer") or put_back
                           and not self.cast[who].unit
                           and not self.busy(old, self.cast[who].ns)):
                cap = old.sessions + 1
            elif (put_back and self.cast[who].unit
                    and old.owner == self.identity(who) and self.lately):
                cap += 1
        if new.max_sessions != cap:
            raise Broken("counts", f"{verb} made the cap of {name} "
                                   f"{new.max_sessions}, not {cap}")

    def _rule_note(self, words: tuple[str, ...], code: int, name: str,
                   old: Status, new: Status) -> None:
        verb, was, now = words[0], old.next_action, new.next_action
        ok = now == was
        if verb == "release" and code == 0 and "--next-action" in words:
            ok = now == words[words.index("--next-action") + 1]
        elif verb == "answer" and code == 0:
            # One run again after a kill keeps what the first one noted.
            ok = now == words[-1] if "--note" in words else now == (
                f"Operator answered -- read their answer in "
                f"journal/operator/{old.id}.md and continue"
                if old.state is State.NEEDS_INPUT else was)
        elif verb == "claim" and new.state is State.NEEDS_INPUT is not old.state:
            ok = now.startswith("parked again by a claim: its last question")
        elif verb == "abort" and code == 0:
            ok = now.startswith(ABORTED_PREFIX)
        elif verb == "claim" and new.state is State.BLOCKED is not old.state:
            ok = now.startswith("blocked at the claim cap")
        elif verb == "stop" and code == 0 and "--now" in words and not ok:
            ok = now.startswith(cli._CUT_OFF) and was in now
        if not ok:
            raise Broken("note", f"{verb} made {name}'s next_action {now!r} "
                                 f"from {was!r}")

    # ---- the rules about where things stand ----

    def check(self) -> None:
        """Check the rules about the journal as it is now."""
        now = self.tasks()
        tree = self.tree()
        result = sweep(self.paths, read_only=True)
        checked = due.check(self.paths, self.team)
        if self.tree() != tree:
            raise Broken("moves", "`journal due` changed the journal")
        self._rule_place(now, result)
        self._rule_fields(now)
        self._rule_stop(now, checked)
        self._rule_offer(now, result, checked)
        self._rule_way_back(now)
        self.before, self.tree_before = now, tree

    def _rule_place(self, now: dict[str, Task],
                    result: SweepResult) -> None:
        for name, t in now.items():
            if t.status.state in STATES_IN[t.folder]:
                self.half_moved.discard(name)
            elif name not in self.half_moved:
                raise Broken("place", f"{name} is {t.status.state.value} in "
                                      f"{t.folder}/")
            if t.status.state is State.NEEDS_INPUT and not (
                    self.paths.root / t.folder / t.status.id / "questions.md"
                    ).is_file():
                raise Broken("place", f"{name} waits for an answer, and has "
                                      f"no question")
        if result.malformed:
            raise Broken("place", f"malformed: {result.malformed}")
        busy = sorted(self.ids[n] for n, t in now.items() if self.busy(t.status))
        if sorted(s.id for s in result.in_progress_busy) != busy:
            raise Broken("holder", f"the sweep calls busy "
                                   f"{[s.id for s in result.in_progress_busy]}; "
                                   f"a session is on {busy}")
        filed = [s.id for tasks in (
            result.pending, result.waiting, result.in_progress_idle,
            result.in_progress_busy, result.in_progress_crashed,
            result.at_cap, result.blocked, result.paused, result.needs_input)
            for s in tasks]
        open_ = [self.ids[name] for name, t in now.items()
                 if t.status.state is not State.DONE]
        if sorted(filed) != sorted(open_):
            raise Broken("place", f"the sweep files {sorted(filed)}; "
                                  f"unfinished are {sorted(open_)}")

    def _rule_fields(self, now: dict[str, Task]) -> None:
        graph = {}
        for name, t in now.items():
            s = t.status
            held = s.session_ref is not None
            if held != (s.owner is not None) or (
                    held and s.state is not State.IN_PROGRESS):
                raise Broken("fields", f"{name} is {s.state.value} with "
                                       f"session_ref {s.session_ref} and owner "
                                       f"{s.owner}")
            if s.stop_asked and not held:
                raise Broken("fields", f"{name} was asked to stop, and nobody "
                                       f"holds it")
            if s.state in (State.IN_PROGRESS, State.BLOCKED, State.NEEDS_INPUT,
                           ) and not s.sessions:
                raise Broken("fields", f"{name} is {s.state.value}, and was "
                                       f"never claimed")
            if s.state is State.PENDING and s.sessions:
                raise Broken("fields", f"{name} is pending, and was claimed")
            if s.after and (s.sessions or t.folder == "needs_input"):
                raise Broken("fields", f"{name} was started, and has an after "
                                       f"list")
            if s.state is not State.DONE:
                graph[s.id] = s.after
        while leaves := [tid for tid, after in graph.items()
                         if not any(dep in graph for dep in after)]:
            for tid in leaves:
                del graph[tid]
        if graph:
            raise Broken("fields", f"waits form a loop: {sorted(graph)}")

    def _rule_stop(self, now: dict[str, Task], checked: due.DueCheck) -> None:
        for name in self.stopped & now.keys():
            s = now[name].status
            if s.id in checked.actionable:
                raise Broken("stop", f"{name} was stopped, and is due")
        for who in SESSIONS:
            s = self.cast[who]
            mine = [t.status for t in now.values()
                    if s.alive and t.status.owner == self.identity(who)]
            if any(t.stop_asked or self.used_up and s.unit for t in mine):
                env = {drive_timer.INSIDE_ENV: s.unit} if s.unit else {}
                with mock.patch.dict(os.environ, env):
                    heard = stop_check.answer({"session_id": s.sid}, self.team)
                if heard is None:
                    raise Broken("stop", f"{who} should stop, and hears "
                                         f"nothing of it")

    def _rule_offer(self, now: dict[str, Task], result: SweepResult,
                    checked: due.DueCheck) -> None:
        resumable = [s.id for s in result.resumable()]
        pending = [s.id for s in result.pending]
        busy = {self.ids[name] for name, t in now.items() if self.busy(t.status)}
        room = len(busy) < self.parallel
        offered = resumable or (room and pending) or []
        if checked.actionable != offered:
            raise Broken("offer", f"due offers {checked.actionable}, not "
                                  f"{offered}")
        if (checked.code == due.DUE_YES) != bool(offered and not self.used_up):
            raise Broken("offer", f"due exits {checked.code} with {offered} to "
                                  f"offer, and the Claude plan "
                                  f"{'used up' if self.used_up else 'fine'} "
                                  f"({checked.problems()})")
        running = self.drives()
        start: list[str] = []
        for tid in (*resumable, *pending):
            full = len(running) + len(start) >= self.parallel
            crowd = len(busy | running | set(start)) >= self.parallel
            if tid not in running and not full and not (
                    crowd and tid in pending):
                start.append(tid)
        picks = [s.id for s in result.picks(checked.parallel, running)]
        if picks != start:
            raise Broken("offer", f"the drive timer would start {picks}, not "
                                  f"{start}, beside {sorted(running)}")
        for name, t in now.items():
            if t.folder != "active" or t.status.state is State.DONE:
                continue
            to_hand_out = t.status.id in (*resumable, *pending)
            like = self._like(now, t)
            if like not in self.claimable:
                copy = self._copy(now)
                taken = self.run("probe", ("claim", name), copy) == 0
                parked = (copy.needs_input / t.status.id).is_dir()
                if parked and not self._unanswered(t):
                    raise Broken("words", f"a claim parked {name} "
                                          f"({_shown(t)}) again, and its "
                                          f"question has its answer")
                if taken and self._unanswered(t):
                    raise Broken("words", f"{name} ({_shown(t)}) was claimed, "
                                          f"and its question has no answer")
                self.claimable[like] = taken or parked
            if self.claimable[like] != to_hand_out:
                raise Broken("offer", f"{name} ({_shown(t)}) "
                             + ("is offered, and cannot be claimed"
                                if to_hand_out else
                                "is not offered, and can be claimed"))

    def _rule_way_back(self, now: dict[str, Task]) -> None:
        for name, t in now.items():
            like = self._like(now, t)
            if (t.folder == "done" or self.lives(t.status.owner)
                    or like in self.comes_back):
                continue
            if t.status.state is State.DONE:  # finished: the sweep is due
                copy = self._copy(now)
                self.run(OPERATOR, ("sweep",), copy)
                if not (copy.done / t.status.id).is_dir():
                    raise Broken("way_back", f"{name} ({_shown(t)}) is never "
                                             f"put away")
            elif not self._can_come_back(now, name):
                raise Broken("way_back", f"no command brings {name} back "
                                         f"({_shown(t)})")
            self.comes_back.add(like)

    def _can_come_back(self, now: dict[str, Task], name: str) -> bool:
        """Whether up to four commands let a new session claim *name*."""
        # A claim that parks it again for its answer is a step too. Four,
        # not three: an unanswered question adds two (that claim, then the
        # answer) to a way back that already took two, as for a task held
        # by a dead session, asked to stop and out of tries: release
        # --force (paused), resume, claim (parked), answer. Seed 40 of the
        # wide walks.
        commands = (("resume", name), ("release", name),
                    ("answer", name, "--say", "go on"),
                    ("after", name, "--clear"), ("stop", name),
                    ("release", name, "--force"), ("claim", name))
        # Each state reached keeps the journal it was reached in: what an
        # `answer` recorded there is what the next claim reads.
        todo, seen = [(now, self.paths.root)], set()
        kept = itertools.count()
        for _ in range(5):
            reached = []
            for at, source in todo:
                if self.run("probe", ("claim", name),
                            self._copy(at, source)) == 0:
                    return True
                for words in commands:
                    copy = self._copy(at, source)
                    if self.run(OPERATOR, words, copy) != 0 and not (
                            words[0] == "claim"
                            and (copy.needs_input / self.ids[name]).is_dir()):
                        continue
                    then = dict(at)
                    for folder in FOLDERS:
                        path = copy.root / folder / self.ids[name]
                        if path.is_dir():
                            then[name] = self._read(name, path)
                    key = replace(then[name].status, updated_at="").to_json()
                    if key not in seen:
                        seen.add(key)
                        keep = self.home / f"reached-{next(kept)}"
                        shutil.rmtree(keep, ignore_errors=True)
                        shutil.copytree(copy.root, keep)
                        reached.append((then, keep))
            todo = reached
        return False

    def _like(self, now: dict[str, Task], t: Task) -> tuple:
        """Whether *t* can be claimed, or brought back, hangs on this and
        nothing else: itself, what it waits for, and the states of the
        other tasks."""
        s = t.status
        return (t.folder, s.state, bool(s.sessions), self._unanswered(t),
                s.sessions >= s.max_sessions, bool(s.stop_asked),
                s.owner and (self.lives(s.owner), self.busy(s)),
                frozenset(deps.dep_state(self.paths, dep) for dep in s.after),
                frozenset(other.status.state for other in now.values()
                          if other is not t))

    def _copy(self, now: dict[str, Task],
              source: Path | None = None) -> JournalPaths:
        """A throwaway journal with the same tasks, and the questions and
        the Operator's answers of the journal *source* (this walk's)."""
        source = source or self.paths.root
        copy = JournalPaths(root=self.home / "copy")
        shutil.rmtree(copy.root, ignore_errors=True)
        copy.ensure()
        words = source / operator_words.FOLDER
        if words.is_dir():
            shutil.copytree(words, operator_words.folder(copy))
        for t in now.values():
            folder = copy.root / t.folder / t.status.id
            folder.mkdir()
            (folder / "status.json").write_text(t.status.to_json())
            for there in FOLDERS:
                asked = source / there / t.status.id / "questions.md"
                if asked.is_file():
                    shutil.copy(asked, folder / "questions.md")
                    break
        return copy

    def _unanswered(self, t: Task) -> bool:
        """Whether *t* asked the Operator a question that has no answer in
        journal/operator/ (what a claim parks again)."""
        asked = self.paths.root / t.folder / t.status.id / "questions.md"
        question = (operator_words.last_question(asked.read_text())
                    if asked.is_file() else None)
        return question is not None and not operator_words.answered(
            self.paths, t.status.id, question)


def _shown(t: Task) -> str:
    s = t.status
    return (f"{s.state.value} in {t.folder}/, claimed {s.sessions} of "
            f"{s.max_sessions} times" + (", held" if s.session_ref else "")
            + (", asked to stop" if s.stop_asked else "")
            + (f", after {s.after}" if s.after else ""))


# ---------------------------------------------------------------- walking


@dataclass
class Walker:
    """Picks the steps of one walk."""

    rng: random.Random
    world: World
    made: int = 0
    #: The task the next step is about.
    task: str = ""
    #: How often each kind of step is picked.
    kinds: dict[str, int] = field(default_factory=lambda: {
        "new": 8, "claim": 30, "release": 18, "stop": 6, "resume": 9,
        "answer": 9, "abort": 5, "after": 4, "parallel": 2, "step-done": 2,
        "sweep": 3, "drive": 9, "starts": 5, "dies": 6, "plan": 4,
        "restart": 1})

    def step(self) -> Step:
        kinds = dict(self.kinds)
        if sum(t.status.state is not State.DONE
               for t in self.world.before.values()) >= 5:
            kinds["new"] = 0
        kind = "new"
        if self.world.before:
            self.task = self._task()
            kind = self._pick(kinds)
            t = self.world.before[self.task]
            fits = [verb for verb in MOVES if t.status.state in MOVES[verb]
                    and (verb != "release" or t.folder == "active")]
            if t.status.stop_asked:
                fits.append("resume")  # calls the stop off
            if t.status.state is State.PENDING:
                fits.append("after")
            if kind in MOVES and fits and self._chance(0.7):
                kind = self._pick({verb: self.kinds[verb] for verb in fits})
        who, words = getattr(self, "_" + kind.replace("-", "_"))()
        kill = 0
        if kind in ("answer", "abort") or "needs_input" in words:
            # Its last write is before the task's folder moves.
            kill = self.rng.choice((0, 0, 0, 1, 2, 2, 3, 3))
        elif self._chance(0.15):
            kill = self.rng.choice((1, 2))
        return who, words, kill

    def _pick(self, weights: dict[str, int]) -> str:
        return self.rng.choices(list(weights), list(weights.values()))[0]

    def _chance(self, p: float) -> bool:
        return self.rng.random() < p

    def _task(self) -> str:
        """A task, mostly one that is not finished, and often one that is
        halfway through something."""
        now = self.world.before
        halfway = [n for n, t in now.items() if n in self.world.half_moved
                   or t.status.stop_asked]
        if halfway and self._chance(0.4):
            return self.rng.choice(halfway)
        left = [n for n, t in now.items() if t.status.state is not State.DONE]
        return self.rng.choice(left if left and self._chance(0.95)
                               else list(now))

    def _who(self, *others: str) -> str:
        """Somebody who is there: a session, or one of *others*."""
        return self.rng.choice([*others, *(
            name for name in SESSIONS if self.world.cast[name].alive)]
            or [OPERATOR])

    def _holder_of(self, task: str) -> str | None:
        held = self.world.before[task].status.owner
        return next((n for n in (OPERATOR, *SESSIONS)
                     if held and self.world.cast[n].alive
                     and self.world.identity(n) == held), None)

    def _new(self):
        self.made += 1
        words = ["new", f"t{self.made}",
                 "--max-sessions", self.rng.choice("1223")]
        for dep in self.rng.sample(list(self.world.before),
                                   min(len(self.world.before), 2)):
            if self._chance(0.3):
                words += ["--after", dep]
        return OPERATOR, tuple(words)

    def _claim(self):
        who = self._who()
        job = self.world.cast[who].job
        return who, ("claim", job if job and self._chance(0.8) else self.task)

    def _release(self):
        who = self._holder_of(self.task) if self._chance(0.7) else None
        drives = [d for d in DRIVES if self.world.cast[d].alive]
        if not who and drives and self._chance(0.5):
            who = self.rng.choice(drives)  # lets go of what is not its own
        words = ["release", self.task]
        state = self.rng.choice(("", "", "", "", "done", "blocked", "blocked",
                                 "needs_input", "needs_input"))
        if state:
            words += ["--state", state]
        if state == "needs_input" and self._chance(0.9):
            words += ["--question", str(self.world.prd)]
        if self._chance(0.4):
            words += ["--next-action", f"go on from {self.rng.randrange(99)}"]
        if self._chance(0.2):
            words.append("--force")
        return who or self._who(OPERATOR), tuple(words)

    def _stop(self):
        now = ("--now",) if self._chance(0.4) else ()
        return (OPERATOR if self._chance(0.7) else self._who(OPERATOR),
                ("stop", self.task, *now))

    def _resume(self):
        return OPERATOR, ("resume", self.task)

    def _answer(self):
        note = ("--note", "do it") if self._chance(0.3) else ()
        return OPERATOR, ("answer", self.task, "--say", "go on", *note)

    def _abort(self):
        now = ("--now",) if self._chance(0.4) else ()
        return (OPERATOR if self._chance(0.7) else self._who(OPERATOR),
                ("abort", self.task, *now))

    def _after(self):
        names = list(self.world.before)
        # The tasks that wait for this one: a loop, if it waits for them.
        loops = [n for n, t in self.world.before.items()
                 if self.world.ids[self.task] in t.status.after]
        if loops and self._chance(0.5):
            names = loops
        chosen = self.rng.sample(names, min(len(names), self.rng.randint(0, 2)))
        return OPERATOR, ("after", self.task,
                          *(("--clear",) if self._chance(0.2) else chosen))

    def _parallel(self):
        return OPERATOR, ("parallel", self.rng.choice("1123"))

    def _step_done(self):
        return self._who(OPERATOR), ("step-done", "--task", self.task, "--step",
                             "review", "--output", str(self.world.prd))

    def _sweep(self):
        return self._who(OPERATOR), ("sweep",)

    def _drive(self):
        return "world", ("drive", self.rng.choice(DRIVES), self.task,
                         *(("stubborn",) if self._chance(0.2) else ()))

    def _starts(self):
        return "world", ("starts", self.rng.choice((*SAME_PROCESS, "boxed")))

    def _dies(self):
        who = self._holder_of(self.task) if self._chance(0.4) else None
        if who in (None, OPERATOR):  # a terminal's shell is not ended
            who = self.rng.choice(SESSIONS)
        return "world", ("dies", who,
                         self.rng.choice(("gone", "zombie", "reused")))

    def _plan(self):
        return "world", self.rng.choice((
            ("plan", "used-up"), ("plan", "used-up"), ("plan", "room"),
            ("plan", "room", str(usage_guard.LATELY_S))))

    def _restart(self):
        return "world", ("restart",)


def _seeds() -> list[int]:
    named = os.environ.get("JOURNAL_FUZZ") or DEFAULT_SEEDS
    first, _, last = named.partition("-")
    seeds = list(range(int(first), int(last or first) + 1))
    assert seeds, f"JOURNAL_FUZZ={named} names no seed"
    return seeds


def _walk(world: World, seed: int, steps: list[Step]) -> None:
    """Walk *seed*, adding each step to *steps*."""
    walker = Walker(random.Random(seed), world)
    for _ in range(STEPS):
        steps.append(walker.step())
        world.do(steps[-1])


def _shortest(steps: list[Step], rule: str,
              fresh: Callable[[], World]) -> tuple[list[Step], Broken]:
    """*steps* without those *rule* breaks without, and how it breaks."""
    def breaks(some: list[Step]) -> tuple[list[Step], Broken] | None:
        world = fresh()
        for n, step in enumerate(some, 1):
            try:
                world.do(step)
            except Broken as exc:
                return (some[:n], exc) if exc.rule == rule else None
        return None

    best = breaks(steps)
    assert best is not None, "a walk is the same every time"
    size = len(best[0])
    while size := size // 2:  # leave out so many at once, then fewer
        for n in reversed(range(0, len(best[0]), size)):
            best = breaks(best[0][:n] + best[0][n + size:]) or best
    return best


@pytest.mark.parametrize("seed", _seeds())
def test_walk(seed: int, tmp_path: Path, monkeypatch, sandbox_usage,
              caplog) -> None:
    # Else a failure's steps are followed by all that the commands logged.
    caplog.set_level(logging.CRITICAL)
    worlds = itertools.count()

    def fresh() -> World:
        return World(tmp_path / str(next(worlds)), monkeypatch, sandbox_usage)

    steps: list[Step] = []
    try:
        _walk(fresh(), seed, steps)
        return
    except Broken as exc:
        rule = exc.rule
    short, why = _shortest(steps, rule, fresh)
    told = "\n".join(
        f"  {who}: {' '.join(words)}"
        + (f"   (killed before its write {kill})" if kill else "")
        for who, words, kill in short)
    pytest.fail(f"seed {seed} breaks {why}\nafter:\n{told}", pytrace=False)
