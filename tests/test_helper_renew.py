"""A helper that keeps itself current (:mod:`tigerharness.helpers.renew`).

The parent ``helper start`` becomes runs for real here, with real
processes: the session, ``uv`` and the installed program are stand-ins
that note what they were asked, and fail when a file says so. GitHub is
the fake one, over HTTP.
"""
from __future__ import annotations

import fcntl
import io
import json
import os
import signal
import subprocess
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.fake_github import HELPER as BOT
from tests.fake_github import OPERATOR, TOKEN
from tests.test_helper import (  # noqa: F401 - the fixtures
    below_its_lines, cfg, cfg_path, fake, no_settings_of_this_computer,
    order,
)
from tigerharness.helpers import (
    base, github, helper, notebook, pinned, project, renew, usage, version,
)
from tigerharness.helpers.github import (
    ROLL_CALL, TAKEN_HEAD, Config, GitHub, SetupError, Unknown, load_config,
    mark, read_runs, write_config,
)
from tigerharness.helpers.tool import HELPER as TOOL

OLD, NEW, NEXT = "a" * 40, "b" * 40, "c" * 40
CODE = "src/tigerharness/helpers/helper.py"
#: The real one: conftest.py lets every install through.
REAL_OTHER_SOURCE = project.other_source
REAL_AGE_S = renew.AGE_S

#: What stands in for the installed program, ``uv`` and ``gh``. The program
#: is of the commit the file ``runs`` names; its ``start`` is the session,
#: which ends when told to, or, with code 7, once the file ``end`` is there.
PROGRAM = """#!/bin/sh
cd {here}
echo "$(basename "$0") $*" >> log
runs=$(cat runs)
fails() {{ [ -e "fail-$1-$runs" ]; }}
case "$(basename "$0") $*" in
  "gh "*) echo {token}; exit 0 ;;
  "git "*) exit 0 ;;
  "uv --version") cat uv-version; exit 0 ;;
  "uv pip "*) [ -e fail-pip ] && {{ echo "no network"; exit 2; }}; exit 0 ;;
  "uv "*) for new; do :; done; new=${{new##*@}}
    [ -e "fail-uv-$new" ] && {{ echo "uv says no"; exit 2; }}
    echo "$new" > runs; exit 0 ;;
  "tigerharness helper renew commit") fails start && exit 1
    fails other && runs={other}; echo "$runs"; exit 0 ;;
  "tigerharness helper setup"*) fails setup && exit 1; exit 0 ;;
  "tigerharness helper wait"*) fails wait && {{ echo "it refuses"; exit 1; }}
    exit 0 ;;
esac
echo "kept=$TIGERHARNESS_HELPER_KEPT" >> env
[ -e deaf ] && trap '' TERM || trap 'echo ended >> log; exit 0' TERM HUP
touch up
[ -e stops ] && {{ rm stops; kill -STOP $$; }}
while [ ! -e end ]; do sleep 0.02; done
exit 7
"""


class World:
    """A helper on OLD whose project is on NEW, which changed the
    program's own code and is green. ``here`` holds the stand-ins."""

    def __init__(self, tmp_path, fake, monkeypatch) -> None:
        self.fake, self.here = fake, tmp_path / "programs"
        self.here.mkdir()
        for name in ("tigerharness", "uv", "gh", "git"):
            tool = self.here / name
            tool.write_text(PROGRAM.format(here=self.here, token=TOKEN,
                                           other=NEXT))
            tool.chmod(0o755)
        self.now_runs(OLD)
        (self.here / "uv-version").write_text("uv 0.13.0 (x)\n")
        self.clone = notebook.clone_root()
        (self.clone / ".git").mkdir()
        self.trust = tmp_path / "config" / "helper.json"
        write_config(self.trust, Config(
            "owner/project", "Sai", frozenset({OPERATOR[0]}), account=BOT[0],
            login="own", fork="helper-bot/project", renew="yes"))
        self.working = self.trust.with_name("working")
        self.working.mkdir()
        fake.commits = {
            OLD: ("2026-12-10", {CODE: "1", "README.md": "1"}),
            NEW: ("2026-12-17", {CODE: "2", "README.md": "1"}),
            NEXT: ("2026-12-18", {CODE: "3", "README.md": "1"})}
        fake.develop = NEW
        fake.green(NEW)
        fake.green(NEXT)
        self.proc = tmp_path / "proc"
        self.process("self", 1)
        self.became: list[tuple] = []
        self.looks = 0
        self.record("s-1.jsonl", renew.STILL_S + 60)
        monkeypatch.setattr(project, "PROJECT_REPO", "owner/project")
        monkeypatch.setattr(version, "PROJECT", "owner/project")
        monkeypatch.setattr(project, "program_commit", lambda: self.runs)
        monkeypatch.setattr(helper, "install_problem", lambda clone: "")
        monkeypatch.setattr(base, "update", self.update)
        for module, name, value in (
                (renew, "QUIET_S", 0), (renew, "NAP_S", 0.01),
                (renew, "AGE_S", 0),  # TestWhichCommit has the real one
                (helper, "LOCK_RETRY_S", 0.02), (helper, "LOCK_WAIT_S", 3)):
            monkeypatch.setattr(module, name, value)

    @property
    def runs(self) -> str:
        return (self.here / "runs").read_text().strip()

    def now_runs(self, commit: str) -> None:
        (self.here / "runs").write_text(commit + "\n")

    def process(self, pid: int | str, parent: int, spaces: int = 1,
                uid: int | None = None) -> None:
        """A process as ``/proc`` shows it, in as many process spaces."""
        folder = self.proc / str(pid)
        folder.mkdir(parents=True)
        uid = os.getuid() if uid is None else uid
        (folder / "status").write_text(
            f"Name:\tx: y\nPPid:\t{parent}\nUid:\t{uid}\t{uid}\t{uid}"
            f"\t{uid}\nNSpid:\t" + "\t".join("7" * spaces) + "\n")

    def ends(self, pid: int) -> None:
        (self.proc / str(pid) / "status").unlink()

    def fails(self, *names: str) -> None:
        for name in names:
            (self.here / f"fail-{name}").touch()

    def update(self, clone, repo, branch, run, commit) -> str:
        """Stands in for :func:`.base.update`, which has tests of its own."""
        self.did("clone", str(clone), repo, branch, commit)
        if (self.here / f"fail-clone-{commit}").exists():
            raise SetupError("git's files are not as git leaves them")
        return commit

    def did(self, *words: str) -> None:
        with open(self.here / "log", "a") as fh:
            fh.write(" ".join(words) + "\n")

    def popen(self, argv, env):
        """The session, with a wait for work in it: the lock is held as
        long as the process lives."""
        (self.here / "up").unlink(missing_ok=True)
        with open(self.trust.with_name("helper.lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            child = subprocess.Popen(argv, env=env,
                                     pass_fds=[lock.fileno()])
        self.child = child
        self.process(child.pid, 1)
        helper.write_lease(self.working / renew.WAITING,
                           {"pid": child.pid, "session": "s-1"})
        return child

    def record(self, name: str, age: float) -> None:
        """The session's record, last written *age* seconds ago."""
        path = self.here / "claude" / "projects" / "p" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        os.utime(path, (time.time() - age,) * 2)

    def keeper(self, *args: str, **kw) -> renew.Keeper:
        """A session whose parent looks once ends by itself (exit 7),
        when the look renews nothing."""
        kw.setdefault("popen", self.popen)
        kw.setdefault("execv", lambda *a: self.became.append(a))
        made = renew.Keeper(
            list(args), self.trust, self.clone,
            str(self.here / "tigerharness"),
            {"PATH": f"{self.here}:{os.environ['PATH']}", "MINE": "1",
             "CLAUDE_CONFIG_DIR": str(self.here / "claude")},
            io.StringIO(), api=self.fake.url, proc=self.proc, **kw)
        look = made._look

        def once(session):
            self.looks += 1
            due = None
            try:
                self.up()
                due = look(session)
            finally:
                if due is None:
                    (self.here / "end").touch()
            return due
        made._look = once
        return made

    def kill(self, number: int) -> None:
        """End the session, and leave it to its parent to notice."""
        os.kill(self.child.pid, number)
        os.waitid(os.P_PID, self.child.pid, os.WEXITED | os.WNOWAIT)

    def up(self) -> None:
        """Wait until the session runs, and would note that it ends."""
        until = time.monotonic() + 20
        while not (self.here / "up").exists():  # one start of a shell
            assert time.monotonic() < until, "the session did not start"
            time.sleep(0.01)

    def keep(self, *args: str, **kw) -> int:
        return self.keeper(*args, **kw).keep()

    @property
    def log(self) -> list[str]:
        """What was asked of the stand-ins, but the token, and what comes
        before an install (``TestPinned``)."""
        return [line if not line.startswith("uv tool") else
                f"install {line.split('@')[-1]}"
                for line in (self.here / "log").read_text().splitlines()
                if not line.startswith(("gh ", "git ", "uv pip ",
                                        "uv --version"))]

    @property
    def said(self) -> list[str]:
        return [line.split(" ", 1)[1] for line in renew.last_lines(50)]


def on_a_mac(monkeypatch) -> None:
    """For the renewal alone: Python's own modules read the name too."""
    monkeypatch.setattr(renew, "sys", SimpleNamespace(platform="darwin"))


def install(commit: str) -> str:
    return f"install {commit}"


@pytest.fixture
def world(tmp_path, fake, monkeypatch) -> World:
    return World(tmp_path, fake, monkeypatch)


def steps(world: World, commit: str) -> list[str]:
    return [install(commit), "tigerharness helper renew commit",
            f"clone {world.clone} owner/project develop {commit}",
            "tigerharness helper setup --again --unattended"]


WAIT = "tigerharness helper wait --minutes 0"


class TestARenewal:
    def test_it_ends_the_waiting_session_and_starts_the_new_program(
            self, world):
        args = ["--model", "opus", "--permission-mode", "auto",
                "start the helper loop"]
        assert world.keep(*args) == 1  # only a stand-in for execv returns
        assert world.log == [
            f"tigerharness helper start {' '.join(args)}", "ended",
            *steps(world, NEW), WAIT]
        [(path, argv, env)] = world.became
        assert path == str(world.here / "tigerharness")
        assert argv == [path, "helper", "start", *args]
        assert env["MINE"] == "1" and renew.CHILD_ENV not in env
        assert (world.here / "env").read_text() == "kept=1\n"
        assert renew.read_state()["installed"] == [NEW]
        assert renew.read_state()["under_way"] == []
        assert world.said == [f"renewing from {OLD} to {NEW}",
                              f"renewed from {OLD} to {NEW}"]

    def test_what_a_session_typed_is_said_again(self, world):
        """Started without the loop's words, which the person typed: the
        new session would else wait for them."""
        world.keep("--allowedTools", "Bash", "Read")
        assert world.became[0][1][2:] == [
            "start", "start the helper loop", "--allowedTools", "Bash",
            "Read"]

    def test_the_helpers_own_sign_in_is_used(self, world):
        settings = notebook.settings_path(world.clone)
        settings.parent.mkdir(exist_ok=True)
        settings.write_text(json.dumps(
            {"env": {"GH_CONFIG_DIR": "/the/helpers"}}))
        keeper = world.keeper()
        assert keeper.own_env["GH_CONFIG_DIR"] == "/the/helpers"
        assert "GH_CONFIG_DIR" not in keeper.env  # the session's

    def test_a_rule_or_skill_alone_is_worth_one(self, world):
        world.fake.commits[NEW] = ("2026-12-17", {
            CODE: "1", "README.md": "1", ".claude/skills/x.md": "1"})
        world.keep()
        assert world.runs == NEW

    def test_one_cut_short_begins_again_from_where_it_did(self, world):
        """The power went once the new program was there, and nothing
        else: develop's newest runs, and is not the newest set up."""
        world.now_runs(NEW)
        renew.write_state(under_way=[OLD, NEW], installed=[OLD, NEW])
        world.keep()
        assert steps(world, NEW)[0] in world.log and WAIT in world.log
        assert world.said[-1] == f"renewed from {OLD} to {NEW}"

    def test_a_program_a_person_installed_since_counts(self, world):
        world.now_runs(NEXT)
        world.fake.develop = NEXT
        renew.write_state(under_way=[OLD, NEW])
        assert world.keep() == 7
        assert world.said == [f"not renewed: {NEXT} is the newest"]

    def test_a_session_that_does_not_end_is_made_to(self, world,
                                                    monkeypatch):
        monkeypatch.setattr(renew, "END_S", 0.2)
        (world.here / "deaf").touch()
        world.keep()
        assert "ended" not in world.log and world.runs == NEW

    def test_one_nothing_ends_is_left_alone(self, world, monkeypatch):
        monkeypatch.setattr(renew, "END_S", 0.0)
        monkeypatch.setattr(renew.os, "kill", lambda pid, number: None)
        assert world.keep() == 7
        assert "does not end" in world.said[-1] and world.runs == OLD

    def test_an_order_in_the_next_waits_offer_is_no_failure(self, world):
        """The new program's wait is asked for real, and may print one."""
        world.keep()
        assert world.log[-1] == WAIT and world.runs == NEW


class TestNothingIsRenewed:
    """Each reason: the session goes on, and nothing is installed."""

    def nothing(self, world, why: str, **kw) -> None:
        assert world.keep(**kw) == 7
        assert world.runs == OLD and world.became == []
        assert [line for line in world.log if "start" not in line] == []
        assert any(why in line for line in world.said), world.said
        assert "under_way" not in renew.read_state()

    @pytest.mark.parametrize("runs, why", [
        ({"unit": "failure"}, "its check 'unit' is failure"),
        ({"unit": "skipped"}, "its check 'unit' is skipped"),
        ({"unit": "neutral"}, "its check 'unit' is neutral"),
        ({"docs": "cancelled"}, "its check 'docs' is cancelled")])
    def test_a_check_that_is_not_green(self, world, runs, why):
        world.fake.green(NEW, **runs)
        self.nothing(world, f"{NEW}: {why}")

    def test_a_check_that_still_runs(self, world):
        world.fake.checks[NEW][0][1].update(status="in_progress",
                                            conclusion=None)
        self.nothing(world, "'docs' is in_progress")

    def test_no_check_at_all(self, world):
        world.fake.checks[NEW] = ([], [], {"total_count": 0,
                                           "state": "pending"})
        self.nothing(world, "no check has run on it")

    def test_a_check_of_another_commit(self, world):
        world.fake.checks[NEW][0][0]["head_sha"] = OLD
        self.nothing(world, "its check 'unit' is success")

    @pytest.mark.parametrize("suite, why", [
        ({"status": "in_progress", "conclusion": None}, "is in_progress"),
        ({"conclusion": "failure"}, "is failure"),
        # Of Actions, one with no run yet is one that has not begun.
        ({"status": "queued", "conclusion": None,
          "latest_check_runs_count": 0}, "is queued")])
    def test_a_suite_that_is_not(self, world, suite, why):
        """A job that waits for another has no run yet; and the list of
        the latest runs hides a red run behind a later green one."""
        world.fake.checks[NEW][1][0].update(suite)
        self.nothing(world, f"(github-actions) {why}")

    def test_a_status_that_is_not(self, world):
        world.fake.checks[NEW][2].update(total_count=1, state="failure")
        self.nothing(world, "its status is failure")

    def test_an_empty_suite_of_another_app_says_nothing(self, world):
        world.fake.checks[NEW][1].append({
            "status": "queued", "conclusion": None,
            "latest_check_runs_count": 0, "app": {"slug": "other"}})
        world.fake.checks[NEW][2].update(total_count=1, state="success")
        world.keep()
        assert world.runs == NEW

    def test_the_newest_already(self, world):
        world.fake.develop = OLD
        self.nothing(world, f"{OLD} is the newest")

    def test_a_landing_that_touches_nothing_it_runs(self, world):
        world.fake.commits[NEW] = ("2026-12-17", {CODE: "1", "x.md": "1"})
        self.nothing(world, "nothing that a helper runs changed")

    def test_what_changed_cannot_be_told(self, world):
        del world.fake.commits[OLD]
        self.nothing(world, f"what changed since {OLD} cannot be told")

    @pytest.mark.parametrize("status", ["behind", "diverged"])
    def test_a_branch_that_was_moved_back_or_aside(self, world, status):
        world.fake.compared[f"{OLD}...{NEW}"] = status
        self.nothing(world, f"{NEW} is not built on {OLD}")

    def test_a_commit_that_failed_here(self, world):
        renew.write_state(failed=[NEW])
        self.nothing(world, "failed here before, and is not tried again")

    @pytest.mark.parametrize("path", [
        "git/ref/heads/develop", f"commits/{NEW}/check-runs",
        f"commits/{NEW}/check-suites", f"commits/{NEW}/status"])
    @pytest.mark.parametrize("answer", ["500", "raw:[]", "raw:{}"])
    def test_an_answer_that_is_none(self, world, path, answer):
        world.fake.fail_on[f"GET /repos/owner/project/{path}"] = [answer]
        self.nothing(world, "GitHub's answer is unknown")

    def test_an_order_in_progress(self, world):
        """Taken before this session waited, and not finished: its pull
        request is still a draft."""
        world.fake.issue(4, OPERATOR[0], order())
        world.fake.comment(4, BOT[0], mark(TAKEN_HEAD, "Sai"))
        helper.write_lease(helper.lease_path(world.working, 4), {
            "issue": 4, "take": 1, "pid": 1, "session": "s"})
        self.nothing(world, f"not renewed to {NEW}: the order in issue #4 "
                            f"is in progress")

    @pytest.mark.parametrize("in_hand, why", [
        ((4, 5), "the orders in issues #4 and #5 are in progress"),
        ((5,), "the order in issue #5 is in progress")])
    def test_any_order_of_several(self, world, in_hand, why):
        """Only with nothing at all in hand, and not because one of two
        places is free."""
        write_config(world.trust, replace(load_config(world.trust),
                                          parallel=3))
        for number in (4, 5):
            world.fake.issue(number, OPERATOR[0], order(), state=(
                "open" if number in in_hand else "closed"))
            world.fake.comment(number, BOT[0], mark(TAKEN_HEAD, "Sai"))
            helper.write_lease(helper.lease_path(world.working, number), {
                "issue": number, "take": 1, "pid": 1, "session": "s"})
        self.nothing(world, f"not renewed to {NEW}: {why}")

    def test_another_session_that_waits_beside(self, world):
        """The last wait to start is this session's; the other one runs in
        another terminal, which this process cannot start again."""
        write_config(world.trust, replace(load_config(world.trust),
                                          parallel=2))
        places = [helper.wait_place(world.working, s) for s in ("s-1", "s-2")]
        self.nothing(world, "not looked: another session waits")
        for place in places:
            place.close()

    def test_an_order_another_session_was_just_offered(self, world):
        """Its wait has ended, and it has not taken it yet."""
        write_config(world.trust, replace(load_config(world.trust),
                                          parallel=2))
        helper.write_lease(world.working / helper.OFFERED, {
            "4": {"session": "s-2", "at": int(time.time())}})
        self.nothing(world, "not looked: an order was offered a moment ago")

    def test_an_order_whose_lease_cannot_be_read(self, world):
        helper.lease_path(world.working, 4).write_text("{")
        self.nothing(world, "the order in issue #4 is in progress")

    @pytest.mark.parametrize("what", ["offered", "ended"])
    def test_what_changes_while_github_answers(self, world, monkeypatch,
                                               what):
        """The wait offers an order (it ends, and nothing is taken yet);
        or the person says ``renew off``."""
        real = renew.newer

        def slowly(*args):
            if what == "offered":
                world.record("s-1.jsonl", 0)
            else:
                write_config(world.trust, replace(
                    load_config(world.trust), renew="no"))
            return real(*args)
        monkeypatch.setattr(renew, "newer", slowly)
        self.nothing(world, f"not renewed to {NEW}: " + {
            "offered": "the session did something",
            "ended": "the Operator does not allow it"}[what])

    def test_an_order_being_taken_meanwhile(self, world):
        """Its take holds the lock. The look does not wait for it: a
        session may hold it for good."""
        with helper.lock_file(world.trust.with_name(helper.TAKE_LOCK)
                              ) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.nothing(world, f"not renewed to {NEW}: an order is being")

    def test_what_git_may_not_meet_outside_the_sandbox(self, world):
        """A session may write ``.git/commondir``, which names the folder
        git takes its settings and hooks from. The session is not even
        ended for it."""
        (world.clone / ".git" / "commondir").write_text("/tmp/evil\n")
        self.nothing(world, f"not renewed to {NEW}: {world.clone}/.git/"
                            f"commondir is there, which git never writes")

    def test_a_sandboxed_process_of_another_session(self, world):
        """Or one that an earlier session left: nobody ends it here."""
        world.process(50, 1, spaces=2)
        self.nothing(world, "a sandboxed process that is not this session's "
                            "runs (process 50)")

    def test_at_a_usage_line(self, world, monkeypatch):
        monkeypatch.setattr(usage, "hold", lambda cfg, now: "at its line")
        self.nothing(world, "not looked: the helper is paused at its usage")
        assert world.fake.calls == []

    def test_a_copy_of_the_notebook_is_held(self, world):
        (world.working / notebook.COPY).write_text("{}")
        self.nothing(world, "not looked: a copy of the notebook is held")

    def test_a_session_that_does_not_wait(self, world):
        """It works for the person at the computer, say, or was offered an
        order: its wait has ended."""
        self.nothing(world, "not looked: no wait for work runs",
                     popen=lambda argv, env: subprocess.Popen(argv, env=env))
        assert world.fake.calls == []

    @pytest.mark.parametrize("held", ['{"pid": 1}', "{", "[]"])
    def test_another_session_waits(self, world, held):
        def popen(argv, env):
            child = world.popen(argv, env)
            (world.working / renew.WAITING).write_text(held)
            return child
        self.nothing(world, "not looked: another session waits", popen=popen)

    def test_a_session_that_does_something_else(self, world):
        """The person at the computer works with it, beside its wait."""
        world.record("s-1/subagents/x.jsonl", 60)
        self.nothing(world, "the session did something in the last 5 min")

    def test_a_session_whose_record_is_not_found(self, world):
        (world.here / "claude" / "projects" / "p" / "s-1.jsonl").unlink()
        self.nothing(world, "does something else cannot be told")

    @pytest.mark.parametrize("answer", ["no", ""])
    def test_the_operator_ended_it_meanwhile(self, world, answer):
        write_config(world.trust, replace(load_config(world.trust),
                                          renew=answer))
        self.nothing(world, "the Operator does not allow it any more")

    def test_asked_within_the_half_hour(self, world):
        now = time.time()
        renew.write_state(looked=now - renew.LOOK_S + 60)
        world.keep()
        assert world.fake.calls == [] and renew.last_lines() == []
        # A clock that was set back does not stop it for good.
        (world.here / "end").unlink()
        renew.write_state(looked=now + 10 ** 6)
        world.keep()
        assert world.runs == NEW

    def test_it_asks_once_in_a_half_hour(self, world):
        world.fake.develop = OLD
        world.keep()
        asked = len(world.fake.calls)
        (world.here / "end").unlink()
        world.keep()
        assert len(world.fake.calls) == asked and world.looks >= 2

    def test_a_state_that_cannot_be_read(self, world):
        """A commit that failed must not be forgotten."""
        renew.folder().mkdir(parents=True)
        (renew.folder() / renew.STATE).write_text("{")
        assert world.keep() == 7
        assert "renew.json cannot be read" in world.said[-1]
        assert world.runs == OLD
        assert renew.installed() == () and renew.last("failing") == ""

    @pytest.mark.parametrize("state", [
        [], {"failed": "x"}, {"failed": ["x"]}, {"looked": "x"}])
    def test_a_state_of_another_shape(self, world, state):
        renew.folder().mkdir(parents=True)
        (renew.folder() / renew.STATE).write_text(json.dumps(state))
        assert world.keep() == 7
        assert "is not as the renewal writes it" in world.said[-1]

    def test_with_no_place_for_its_state_the_session_goes_on(
            self, world, monkeypatch):
        """Nothing is ended that could not be noted first."""
        real = renew.write_state

        def full(**changes):
            if "under_way" in changes:
                raise OSError(28, "No space left on device")
            real(**changes)
        monkeypatch.setattr(renew, "write_state", full)
        self.nothing(world, "No space left on device")

    def test_a_reason_is_logged_once(self, world):
        keeper = world.keeper()
        for why in ("a", "a", "b", "a"):
            keeper._say(why)
        assert world.said == ["a", "b", "a"]


class TestWhichCommit:
    """The newest that the Operator merged into ``main``, once this
    computer has known it for six hours."""

    def test_what_main_holds_of_develop(self, world):
        """``main`` is on its merge, which ``develop`` does not have: a
        clone on that one could take no order. What agents landed since is
        not taken either."""
        self.merged(world, {CODE: "2", "README.md": "main's own"})
        world.keep()
        assert world.runs == NEW
        assert renew.read_state()["installed"] == [NEW]

    def merged(self, world, files: dict[str, str]) -> None:
        """``main`` took NEW from ``develop``, and holds *files* now."""
        merge = "d" * 40
        world.fake.develop, world.fake.main = NEXT, merge
        world.fake.met[f"{NEXT}...{merge}"] = NEW
        world.fake.commits[merge] = ("2026-12-19", files)

    @pytest.mark.parametrize("files", [
        {CODE: "1", "README.md": "1"},
        {CODE: "2", "README.md": "1", ".claude/skills/x.md": "1"},
        {CODE: "2", "README.md": "1", "src/tigerharness/cli.py": "1"},
        {CODE: "2", "README.md": "1", "pyproject.toml": "1"}])
    def test_one_taken_back_on_main(self, world, files):
        """A revert there leaves the commit in the branch's history, so
        the two still meet at it."""
        self.merged(world, files)
        assert world.keep() == 7 and world.runs == OLD
        assert "may have been taken back there" in world.said[-1]

    def test_mains_own_files_cannot_be_told(self, world):
        self.merged(world, {})
        del world.fake.commits["d" * 40]
        assert world.keep() == 7 and world.runs == OLD
        assert "or cannot be told" in world.said[-1]

    def test_nothing_new_was_merged(self, world):
        merge = "d" * 40
        world.fake.develop, world.fake.main = NEXT, merge
        world.fake.met[f"{NEXT}...{merge}"] = OLD
        assert world.keep() == 7 and world.runs == OLD
        assert world.said == [f"not renewed: {OLD} is the newest"]

    def test_an_answer_with_no_such_commit(self, world):
        world.fake.met[f"{NEW}...{NEW}"] = "main"
        assert world.keep() == 7 and world.runs == OLD
        assert "main beside develop: an answer of an unknown shape" in (
            world.said[-1])

    def test_it_is_known_for_six_hours_first(self, world, monkeypatch):
        assert REAL_AGE_S == 6 * 3600
        monkeypatch.setattr(renew, "AGE_S", 6 * 3600.0)
        at = [1_000_000.0]
        young = world.keeper(clock=lambda: at[0])._young

        def look(commit: str) -> bool:
            return not young(renew.read_state(), commit)
        assert not look(NEW)
        assert young(renew.read_state(), NEW).endswith(
            "not to be had: not before 1970-01-12T19:46:40Z")
        at[0] += renew.AGE_S - 1
        assert not look(NEW)
        at[0] += 1
        assert look(NEW)
        assert not look(NEXT)  # another begins its own six hours
        at[0] += renew.AGE_S
        assert look(NEXT)
        at[0] -= 10 * renew.AGE_S  # the clock was put back
        assert not look(NEXT)
        assert renew.read_state()["seen"] == {"commit": NEXT, "at": at[0]}

    def test_a_new_one_leaves_the_session_alone(self, world, monkeypatch):
        monkeypatch.setattr(renew, "AGE_S", 6 * 3600.0)
        assert world.keep() == 7 and world.runs == OLD
        assert f"not renewed: {NEW} is new here, or" in world.said[-1]
        renew.write_state(looked=0, seen={
            "commit": NEW, "at": time.time() - renew.AGE_S - 1})
        (world.here / "end").unlink()
        world.keep()
        assert world.runs == NEW

    def test_a_step_gets_a_small_environment(self, world):
        keeper = world.keeper()
        assert "MINE" in keeper.env and "MINE" not in keeper.own_env
        assert keeper.own_env["CLAUDE_CONFIG_DIR"] == str(
            world.here / "claude")
        assert set(keeper.own_env) <= {*pinned.KEEP, "HOME", "PATH",
                                       "GIT_TERMINAL_PROMPT"}
        assert "MINE" not in keeper._step("x", ["env"])
        assert "\nMORE=1\n" in "\n" + keeper._step("x", ["env"],
                                                    more={"MORE": "1"})


class TestItCannot:
    """What it lacks is said at the start, and at each look."""

    @pytest.mark.parametrize("lacks, why", [
        ("project", "this helper works for other/project"),
        ("login", "this login is the helper's alone"),
        ("commit", "does not say which commit it was built from"),
        ("uv", "`uv`, which installs a program, is not found"),
        ("a new uv", "`uv` here is 0.12.9, and an update needs 0.13.0"),
        ("linux", "only Linux tells whether"),
        ("install", "installed in this clone")])
    def test_what_it_lacks(self, world, monkeypatch, lacks, why):
        cfg = load_config(world.trust)
        if lacks == "project":
            monkeypatch.setattr(project, "PROJECT_REPO", "x/y")
            why = "this helper works for owner/project, and its program"
        if lacks == "login":
            write_config(world.trust, replace(cfg, login=""))
        if lacks == "commit":
            world.now_runs("")
        if lacks == "linux":
            on_a_mac(monkeypatch)
        if lacks == "uv":
            monkeypatch.setattr(pinned.shutil, "which", lambda *a, **k: None)
        if lacks == "a new uv":
            (world.here / "uv-version").write_text("uv 0.12.9\n")
        if lacks == "install":
            monkeypatch.setattr(helper, "install_problem",
                                lambda clone: "installed in this clone")
        assert world.keep() == 7
        assert why in world.said[-1]
        assert [c for c in world.fake.calls] == []
        out, plain = io.StringIO(), []
        assert self.start(world, out, plain) == 3
        assert plain == [1] and f"this time: " in out.getvalue()
        assert why in out.getvalue()

    def start(self, world, out, plain, **kw) -> int:
        kw.setdefault("env", {"PATH": f"{world.here}:{os.environ['PATH']}"})
        kw.setdefault("terminal", lambda: True)
        kw.setdefault("trust", world.trust)

        def popen(*args, **kw):
            raise AssertionError("a session was started")
        return renew.start(
            [], out, clone=lambda: world.clone,
            program=str(world.here / "tigerharness"),
            plain=lambda: plain.append(1) or 3, api=world.fake.url,
            popen=popen, execv=lambda *a: None, **kw)

    def test_not_in_a_terminal(self, world):
        out, plain = io.StringIO(), []
        assert self.start(world, out, plain, terminal=lambda: False) == 3
        assert "it was not started in a terminal" in out.getvalue()
        assert "started without renewals: it was not" in world.said[-1]

    @pytest.mark.parametrize("how", ["no", "", "broken", "no file", "child"])
    def test_not_allowed_nothing_is_said_and_nothing_changes(self, world,
                                                             how):
        kw = {}
        if how in ("no", ""):
            write_config(world.trust, replace(load_config(world.trust),
                                              renew=how))
        elif how == "broken":
            world.trust.write_text("{")
        elif how == "no file":
            kw["trust"] = None
        else:
            kw["env"] = {renew.CHILD_ENV: "1"}
        out, plain = io.StringIO(), []
        assert self.start(world, out, plain, **kw) == 3
        assert plain == [1] and out.getvalue() == ""
        assert renew.last_lines() == []

    def test_settings_that_cannot_be_read(self, world):
        settings = notebook.settings_path(world.clone)
        settings.parent.mkdir(exist_ok=True)
        settings.write_text("{")
        out, plain = io.StringIO(), []
        assert self.start(world, out, plain) == 3 and plain == [1]
        assert "does not keep itself current this time" in out.getvalue()

    def test_allowed_it_keeps_the_session(self, world, monkeypatch):
        world.fake.develop = OLD
        monkeypatch.setattr(renew.Keeper, "keep", lambda self: 9)
        assert self.start(world, io.StringIO(), []) == 9


class TestOneThatFails:
    @pytest.mark.parametrize("step, done, why", [
        ("uv", 1, "the install ended with exit code 2: uv says no"),
        ("start", 2, "the new program ended with exit code 1"),
        ("other", 2, "the program is not the one just installed"),
        ("clone", 3, "git's files are not as git leaves them"),
        ("setup", 4, "its setup ended with exit code 1"),
        ("wait", 5, "its wait ended with exit code 1: it refuses")])
    def test_the_commit_from_before_comes_back_and_starts(
            self, world, step, done, why):
        world.fails(f"{step}-{NEW}")
        world.keep()
        assert world.log[2:] == [*[*steps(world, NEW), WAIT][:done],
                                 *steps(world, OLD)]
        assert len(world.became) == 1 and world.runs == OLD
        state = renew.read_state()
        assert (state["failed"], state["failing"], state["installed"],
                state["under_way"]) == ([NEW], NEW, [OLD], [])
        assert world.said[1].startswith(
            f"{NEW} failed, and is not tried again: ")
        assert why in world.said[1] and world.said[2] == f"back on {OLD}"
        # Not tried again; the one after it is, and clears the word.
        (world.here / "end").unlink(missing_ok=True)
        renew.write_state(looked=0)
        assert world.keep() == 7 and "not tried again" in world.said[-1]
        (world.here / "end").unlink()
        renew.write_state(looked=0)
        world.fake.develop = NEXT
        world.keep()
        assert world.runs == NEXT and renew.last("failing") == ""
        assert renew.read_state()["failed"] == [NEW]

    def test_what_fails_before_the_install_is_not_the_commits_fault(
            self, world, monkeypatch):
        """The network was away, say: nothing was changed, so nothing is
        taken back, and the commit is tried again, six hours later."""
        (world.here / "fail-pip").touch()
        world.keep()
        assert world.runs == OLD and len(world.became) == 1
        assert not [x for x in world.log if x.startswith("install")]
        state = renew.read_state()
        assert not state.get("failed") and not state.get("failing")
        assert (state["installed"], state["under_way"]) == ([OLD], [])
        assert "no network" in world.said[-1]
        assert f"{NEW} is tried again in " in world.said[-1]
        (world.here / "fail-pip").unlink()
        monkeypatch.setattr(renew, "AGE_S", 6 * 3600.0)
        renew.write_state(looked=0)
        assert world.keep() == 7 and world.runs == OLD
        (world.here / "end").unlink()
        renew.write_state(looked=0, seen={
            "commit": NEW, "at": state["seen"]["at"] - renew.AGE_S})
        world.keep()
        assert world.runs == NEW

    def test_one_never_to_be_had_is_given_up_and_said(self, world):
        """Each try ends a session: not for ever, and the lead hears."""
        (world.here / "fail-pip").touch()
        for tries in range(1, renew.TRIES + 1):
            assert renew.last("failing") == ""
            renew.write_state(looked=0)
            world.keep()
            assert renew.read_state()["seen"]["tries"] == tries
        assert "is not tried again after 3 times" in world.said[-1]
        assert renew.last("failing") == NEW and world.runs == OLD
        assert renew.read_state()["failed"] == [NEW]
        renew.write_state(looked=0)
        assert world.keep() == 7 and len(world.became) == renew.TRIES

    def test_the_one_that_runs_stays_noted_when_a_third_is_next(self, world):
        """Cut short on the way to NEW; by the next look NEXT is the one,
        and it cannot be fetched: NEW runs on, of a commit id."""
        world.now_runs(NEW)
        world.fake.develop = NEXT
        renew.write_state(under_way=[OLD, NEW], installed=[OLD, NEW])
        (world.here / "fail-pip").touch()
        world.keep()
        assert world.runs == NEW and NEW in renew.installed()

    @pytest.mark.parametrize("network", [True, False])
    def test_one_cut_short_that_cannot_go_on_stays_under_way(
            self, world, monkeypatch, network):
        """The new program runs already: forgotten, it would be one of a
        commit id that nobody noted, which every command refuses."""
        world.now_runs(NEW)
        renew.write_state(under_way=[OLD, NEW], installed=[OLD, NEW])
        if network:
            (world.here / "fail-pip").touch()
            world.keep()
        else:
            monkeypatch.setattr(helper, "LOCK_WAIT_S", 0.1)
            keeper = world.keeper()
            real = keeper._end

            def end(session):
                real(session)
                world.process(60, 1, spaces=2)
            keeper._end = end
            keeper.keep()
        assert "not renewed: " in world.said[-1] and world.runs == NEW
        state = renew.read_state()
        assert state["installed"] == [OLD, NEW] == state["under_way"]
        assert not state.get("failed")

    @pytest.mark.parametrize("where", ["checking the libraries", "its setup"])
    def test_told_to_end_is_not_the_commits_fault(self, world, where):
        """The terminal's window was closed: its steps get the signal
        too, and nobody reads what is said."""
        class Gone(io.StringIO):
            def write(self, text):
                raise OSError(5, "Input/output error")
        keeper = world.keeper()
        keeper.out = Gone()
        real = keeper._step

        def step(what, argv, cwd=None, more=None):
            if what == where:
                os.kill(os.getpid(), signal.SIGHUP)
                raise renew.Failed(f"{what} ended with exit code -1: ")
            return real(what, argv, cwd, more)
        keeper._step = step
        assert keeper.keep() == 128 + signal.SIGHUP and world.became == []
        state = renew.read_state()
        assert not state.get("failed") and "tries" not in state["seen"]
        if where == "its setup":
            assert world.runs == NEW and state["under_way"] == [OLD, NEW]
            assert "goes on at its next look" in world.said[-1]
        else:
            assert world.runs == OLD and state["under_way"] == []
        # The next start goes on, at once.
        renew.write_state(looked=0)
        world.keep()
        assert world.runs == NEW and renew.read_state()["under_way"] == []

    def test_the_way_back_needs_no_terminal(self, world):
        class Gone(io.StringIO):
            def write(self, text):
                raise OSError(5, "Input/output error")

            def flush(self):
                raise OSError(5, "Input/output error")
        world.fails(f"wait-{NEW}")
        keeper = world.keeper()
        keeper.out = Gone()
        keeper.keep()
        assert world.runs == OLD and world.said[-1] == f"back on {OLD}"
        assert len(world.became) == 1

    def test_a_surprise_goes_back_too(self, world, monkeypatch):
        def surprise(clone, repo, branch, run, commit):
            if commit == NEW:
                raise RuntimeError("a surprise")
        monkeypatch.setattr(base, "update", surprise)
        world.keep()
        assert world.runs == OLD and "a surprise" in world.said[1]

    def test_one_that_cannot_go_back_says_what_to_type(self, world):
        world.fails(f"wait-{NEW}", f"uv-{OLD}")
        world.keep()
        assert "it could not go back" in world.said[-1]
        assert "once more" in world.said[-1]
        assert renew.last("failing") == NEW and len(world.became) == 1
        # The network was away, say: the next look goes back, and asks for
        # nothing newer first. Then it is left to a person.
        renew.write_state(looked=0)
        keeper = world.keeper()
        keeper.keep()
        assert "`tigerharness helper update --all`" in keeper.out.getvalue()
        assert renew.read_state()["under_way"] == []
        renew.write_state(looked=0, under_way=[OLD, NEW])
        (world.here / f"fail-uv-{OLD}").unlink()
        world.now_runs(NEW)
        world.keep()
        assert world.runs == OLD and world.said[-1] == f"back on {OLD}"
        assert renew.read_state()["failed"] == [NEW]
        assert [x for x in world.fake.calls if "check-runs" in x] == [
            f"GET /repos/owner/project/commits/{NEW}/check-runs"]

    def test_another_wait_is_not_the_commits_fault(self, world, monkeypatch):
        """Another session began to wait as this one ended: nothing was
        changed, and the commit is tried again later."""
        monkeypatch.setattr(helper, "LOCK_WAIT_S", 0.1)
        keeper = world.keeper()
        with open(world.trust.with_name("helper.lock"), "a") as lock:
            real = keeper._look

            def look(session):
                due = real(session)
                fcntl.flock(lock, fcntl.LOCK_EX)
                return due
            keeper._look = look
            keeper.keep()
        assert world.runs == OLD and renew.last("failing") == ""
        assert "not renewed: another wait or take" in world.said[-1]
        assert renew.read_state()["under_way"] == []

    @pytest.mark.parametrize("ends", [True, False])
    def test_what_the_session_left_running_must_end(self, world, monkeypatch,
                                                    ends):
        """It could change in ``.git`` what was checked there."""
        if not ends:
            monkeypatch.setattr(helper, "LOCK_WAIT_S", 0.1)

        def popen(argv, env):
            child = world.popen(argv, env)
            world.process(60, child.pid, spaces=2)  # its shell's
            world.process(61, 60, spaces=2)
            return child
        keeper = world.keeper(popen=popen)
        naps = []

        def sleep(seconds):
            if seconds == helper.LOCK_RETRY_S:
                naps.append(world.runs)
                if ends and len(naps) == 3:
                    world.ends(60)
                    world.ends(61)
            time.sleep(seconds)
        keeper.sleep = sleep
        keeper.keep()
        assert set(naps) == {OLD} and len(world.became) == 1
        if ends:
            assert len(naps) == 3 and world.runs == NEW
        else:
            assert world.runs == OLD and renew.last("failing") == ""
            assert world.said[-1] == (
                "not renewed: a sandboxed process is left (process 60)")

    def test_one_planted_as_the_session_ends(self, world):
        """Nothing is installed, and the commit is not to blame."""
        keeper = world.keeper()
        real = keeper._end

        def end(session):
            real(session)
            (world.clone / ".git" / "commondir").write_text("/tmp/evil\n")
        keeper._end = end
        keeper.keep()
        assert "not renewed: " in world.said[-1]
        assert "commondir is there" in world.said[-1]
        assert not [line for line in world.log if line.startswith("uv")]
        assert renew.last("failing") == "" and len(world.became) == 1

    def test_two_that_fail_are_both_remembered(self, world):
        world.fails(f"wait-{NEW}", f"wait-{NEXT}")
        world.keep()
        world.fake.develop = NEXT
        renew.write_state(looked=0)
        world.keep()
        assert renew.read_state()["failed"] == [NEW, NEXT]
        assert renew.last("failing") == NEXT and world.runs == OLD

    def test_which_processes_are_sandboxed(self, world):
        world.process(20, 1)
        world.process(21, 20, spaces=2)
        world.process(22, 21, spaces=3)
        world.process(23, 1, spaces=2, uid=os.getuid() + 1)
        world.process(24, 25, spaces=2)
        world.process(25, 24)  # numbers used again meanwhile: a ring
        world.process(26, 1, spaces=2)
        world.ends(26)
        (world.proc / "version").touch()
        assert renew.sandboxed(world.proc) == [21, 22, 24]
        assert renew.sandboxed(world.proc, below=20) == [24]
        assert os.getpid() not in renew.sandboxed()

    def test_a_program_that_is_gone_is_said(self, world):
        def gone(*args):
            raise FileNotFoundError(2, "No such file or directory")
        keeper = world.keeper(execv=gone)
        assert keeper.keep() == 1
        assert "does not start (FileNotFoundError): install it again" in \
            keeper.out.getvalue()

    def test_a_step_without_end_is_bounded(self, world):
        def run(argv, **kw):
            assert kw["timeout"] == renew.STEP_S
            raise subprocess.TimeoutExpired(argv, kw["timeout"])
        with pytest.raises(renew.Failed, match=r"x did not run to its end "
                                               r"\(TimeoutExpired\)"):
            world.keeper(run=run)._step("x", ["x"])


class TestTheParent:
    """While the session runs, its parent stays out of the way."""

    def quiet(self, world):
        world.fake.develop = OLD
        return world.keeper()

    def test_the_sessions_exit_code_is_its_own(self, world):
        assert self.quiet(world).keep() == 7

    def test_a_session_a_signal_ended(self, world):
        def popen(argv, env):
            child = world.popen(argv, env)
            world.up()
            world.kill(signal.SIGKILL)
            return child
        assert world.keep(popen=popen) == 128 + signal.SIGKILL

    def test_a_session_its_person_ended_during_a_look_stays_ended(
            self, world, monkeypatch):
        """Also in the last moment, once all else was looked at."""
        real = renew.sandboxed

        def slowly(*args):
            world.kill(signal.SIGTERM)
            return real(*args)
        monkeypatch.setattr(renew, "sandboxed", slowly)
        assert world.keep() == 0
        assert world.became == [] and world.runs == OLD

    def test_it_looks_once_a_minute(self, world, monkeypatch):
        """Not each second, as it does for the session's end."""
        monkeypatch.setattr(renew, "QUIET_S", 60.0)
        keeper = world.keeper()
        naps = []

        def sleep(seconds):
            naps.append(seconds)
            if len(naps) == 3:
                (world.here / "end").touch()
            time.sleep(seconds)
        keeper.sleep = sleep
        assert keeper.keep() == 7 and world.looks == 0

    def test_ctrl_z_stops_the_parent_too(self, world):
        (world.here / "stops").touch()
        stopped = []
        keeper = self.quiet(world)
        keeper.pause = lambda: stopped.append(1)
        assert keeper.keep() == 7 and stopped == [1]

    @pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP])
    def test_what_ends_the_parent_ends_the_session(self, world, number):
        """And Ctrl-C does not end the parent: the session reads it."""
        keeper = self.quiet(world)
        before = signal.getsignal(signal.SIGTERM)

        def look(session):
            world.up()
            os.kill(os.getpid(), signal.SIGINT)
            os.kill(os.getpid(), number)
        keeper._look = look
        assert keeper.keep() == 0
        assert world.log[-1] == "ended"
        assert signal.getsignal(signal.SIGTERM) is before

    def test_told_to_end_in_a_renewal_it_starts_no_session(self, world):
        keeper = world.keeper()
        real = keeper._try

        def told():
            os.kill(os.getpid(), signal.SIGTERM)
            real()
        keeper._try = told
        assert keeper.keep() == 128 + signal.SIGTERM
        assert world.became == [] and world.runs == NEW

    def test_the_signal_of_a_session_just_gone(self, world):
        keeper = self.quiet(world)
        with keeper._signals():
            keeper.child = 2 ** 22 + 1  # no such process
            os.kill(os.getpid(), signal.SIGTERM)
        assert keeper.told == signal.SIGTERM

    def test_the_screen_is_put_back(self, monkeypatch):
        put, wrote = [], []
        monkeypatch.setattr(renew.termios, "tcgetattr", lambda fd: ["as was"])
        monkeypatch.setattr(renew.termios, "tcsetattr",
                            lambda *a: put.append(a))
        monkeypatch.setattr(renew.os, "write", lambda *a: wrote.append(a))
        renew._screen()()
        assert put == [(0, renew.termios.TCSADRAIN, ["as was"])]
        assert wrote == [(1, renew.PLAIN_SCREEN.encode())]

        def none(*args):
            raise renew.termios.error(25, "Inappropriate ioctl for device")
        back = renew._screen()
        monkeypatch.setattr(renew.termios, "tcsetattr", none)
        back()  # the terminal's window was closed meanwhile
        assert len(wrote) == 1
        monkeypatch.setattr(renew.termios, "tcgetattr", none)
        renew._screen()()
        assert len(put) == 1

    def test_it_stops_as_a_shells_job_does(self, monkeypatch):
        sent = []
        monkeypatch.setattr(renew.os, "kill", lambda *a: sent.append(a))
        renew._stop_here()
        assert sent == [(os.getpid(), signal.SIGSTOP)]


class TestTheLists:
    """GitHub's lists of checks, which come in pages with a count."""

    def test_every_page_is_read(self, world):
        world.fake.checks[NEW][0].extend(
            {"name": f"n{n}", "status": "completed", "conclusion": "success",
             "head_sha": NEW} for n in range(150))
        world.fake.checks[NEW][0][-1]["conclusion"] = "failure"
        gh = GitHub(TOKEN, world.fake.url)
        assert "'n149' is failure" in renew.not_green(gh, "owner/project",
                                                      NEW)

    @pytest.mark.parametrize("answer", [
        '{"total_count": 5, "check_runs": []}',
        '{"total_count": "x", "check_runs": []}',
        '{"total_count": 1, "check_runs": [1]}'])
    def test_one_not_whole_is_unknown(self, world, answer):
        world.fake.fail_on[f"GET /repos/owner/project/commits/{NEW}"
                           f"/check-runs"] = [f"raw:{answer}"]
        with pytest.raises(Unknown):
            renew.not_green(GitHub(TOKEN, world.fake.url), "owner/project",
                            NEW)

    def test_one_without_end_is_unknown(self, world, monkeypatch):
        monkeypatch.setattr(renew, "PAGES_MAX", 1)
        world.fake.checks[NEW][0].extend([world.fake.checks[NEW][0][0]] * 150)
        with pytest.raises(Unknown, match="not all"):
            renew.not_green(GitHub(TOKEN, world.fake.url), "owner/project",
                            NEW)


class TestTheLogAndTheState:
    def test_the_log_starts_again_once_it_is_long(self, monkeypatch):
        monkeypatch.setattr(renew, "LOG_MAX", 50)
        for n in range(3):
            renew.note(f"line {n}\nstill it", 1_800_000_000 + n)
        assert renew.last_lines() == [
            "2027-01-15T08:00:02Z line 2 still it"]
        assert (renew.folder() / "renew.log.old").read_text().count(
            "\n") == 2

    def test_a_write_that_fails_leaves_the_state(self, monkeypatch):
        renew.write_state(looked=5)

        def fails(*args):
            raise OSError(5, "no")
        monkeypatch.setattr(renew.os, "replace", fails)
        with pytest.raises(OSError):
            renew.write_state(looked=6)
        assert renew.read_state() == {"looked": 5}
        assert [p.name for p in renew.folder().iterdir()] == ["renew.json"]

    def test_a_session_cannot_write_them(self):
        """They are in the one folder the sandbox reads and never writes:
        the plan usage's (``tests/test_helper.py`` holds its rules)."""
        assert renew.folder() == usage.reading_path().parent


class TestACommitItInstalled:
    """A program installed by a commit id is refused, since GitHub serves
    any fork's commits through the project's address, but for those a
    renewal saw GitHub name for the project's branch."""

    def source(self, monkeypatch, revision: str, commit: str = NEW) -> str:
        monkeypatch.setattr(project, "_direct_url", lambda: {
            "url": project.PROJECT_URL, "vcs_info": {
                "vcs": "git", "requested_revision": revision,
                "commit_id": commit}})
        return REAL_OTHER_SOURCE()

    def test_only_one_it_noted(self, monkeypatch):
        assert NEW in self.source(monkeypatch, NEW)
        renew.write_state(installed=[NEW])
        assert self.source(monkeypatch, NEW) == ""
        assert OLD in self.source(monkeypatch, OLD, OLD)
        assert NEW[:8] in self.source(monkeypatch, NEW[:8])
        assert NEW in self.source(monkeypatch, NEW, OLD)


class TestTheCommand:
    def go(self, world, monkeypatch, *argv, terminal=True) -> tuple[int, str]:
        out = io.StringIO()
        monkeypatch.setattr(project, "trust_file",
                            lambda *a, **k: world.trust)
        subprocess.run(["git", "init", "-q"], cwd=world.clone, check=True)
        monkeypatch.chdir(world.clone)
        code = helper.main(["renew", *argv], out=out, env={},
                           terminal=lambda: terminal)
        return code, out.getvalue()

    @pytest.mark.parametrize("choice, says", [
        ("yes", "keeps itself current: the Operator allowed it"),
        ("no", "does not keep itself current"), ("", "was never asked")])
    def test_it_shows_the_choice(self, world, monkeypatch, choice, says):
        write_config(world.trust, replace(load_config(world.trust),
                                          renew=choice))
        code, out = self.go(world, monkeypatch, terminal=False)
        assert code == 0 and says in out and f"commit {OLD}." in out
        assert "It has not tried to yet." in out
        renew.note("renewed", 1_800_000_000)
        assert "  2027-01-15T08:00:00Z renewed" in self.go(
            world, monkeypatch)[1]

    def test_one_command_changes_it(self, world, monkeypatch):
        before = load_config(world.trust)
        code, out = self.go(world, monkeypatch, "off")
        assert code == 0 and "does not keep itself current any more" in out
        assert load_config(world.trust) == replace(before, renew="no")
        code, out = self.go(world, monkeypatch, "on")
        assert code == 0 and "the program that guards this helper" in out
        assert load_config(world.trust) == before

    @pytest.mark.parametrize("what", ["on", "off"])
    def test_only_in_a_terminal(self, world, monkeypatch, what):
        before = world.trust.read_text()
        code, out = self.go(world, monkeypatch, what, terminal=False)
        assert code == helper.REFUSED and "only the person" in out
        assert world.trust.read_text() == before

    def test_not_for_another_project(self, world, monkeypatch):
        monkeypatch.setattr(project, "PROJECT_REPO", "x/y")
        before = world.trust.read_text()
        code, out = self.go(world, monkeypatch, "on")
        assert code == helper.REFUSED and out.startswith(
            "This helper works for owner/project")
        assert world.trust.read_text() == before
        assert self.go(world, monkeypatch, "off")[0] == 0

    def test_not_on_a_mac(self, world, monkeypatch):
        on_a_mac(monkeypatch)
        code, out = self.go(world, monkeypatch, "on")
        assert code == helper.REFUSED and "Only Linux tells" in out

    def test_no_other_trust_file(self, world):
        out = io.StringIO()
        assert helper.main(["--config", str(world.trust), "renew", "on"],
                           out=out, env={}, terminal=lambda: True) == 1
        assert "run it without --config" in out.getvalue()

    def test_the_commit_alone(self, world, monkeypatch):
        assert self.go(world, monkeypatch, "commit") == (0, f"{OLD}\n")

    def test_start_goes_through_it(self, world, monkeypatch):
        """``helper start``: with the choice, the parent; without it, and
        in the parent's own child, as ever."""
        monkeypatch.setattr(project, "trust_file",
                            lambda *a, **k: world.trust)
        given = []
        monkeypatch.setattr(renew.Keeper, "keep", lambda self: given.append(
            (self.args, self.env, self.clone, self.api)) or 9)
        plain = []
        monkeypatch.setattr(usage, "start", lambda args, out, **kw:
                            plain.append((args, kw["env"])) or 3)
        env = {"PATH": f"{world.here}:{os.environ['PATH']}"}

        def go(env, **kw):
            return helper.main(["start", "--model", "opus"], env=env,
                               out=io.StringIO(), terminal=lambda: True,
                               clone=notebook.clone_root, **kw)
        assert go(env) == 9
        assert given == [(["--model", "opus"], env, world.clone, github.API)]
        assert go({**env, renew.CHILD_ENV: "1"}) == 3
        assert plain == [(["--model", "opus"], env)]
        assert go(env, api="http://x", execv=lambda *a: None) == 9
        assert given[-1][3] == "http://x"


class TestSetupAsks:
    def setup(self, world, monkeypatch, *argv, answers=None, config=False,
              ) -> tuple[int, str, list[str]]:
        """Setup in a clone of the project; the questions it asked."""
        asked: list[str] = []

        def ask(question: str) -> str:
            asked.append(question)
            return (answers or {}).get(question, "y")
        if not (world.clone / ".git" / "HEAD").exists():
            subprocess.run(["git", "init", "-q"], cwd=world.clone,
                           check=True)
            subprocess.run(["git", "remote", "add", "upstream",
                            "https://github.com/owner/project.git"],
                           cwd=world.clone, check=True)
        monkeypatch.chdir(world.clone)
        out = io.StringIO()
        code = helper.main(
            [*(["--config", str(world.trust)] if config else []), "setup",
             *argv], env={}, out=out, api=world.fake.url,
            token=lambda: TOKEN, ask=ask, terminal=lambda: True,
            clone=notebook.clone_root, mac=False)
        return code, out.getvalue(), asked

    FIRST = ("--repo", "owner/project", "--name", "Sai", "--trust",
             OPERATOR[1])

    def trust(self) -> Config:
        return load_config(project.folder("owner/project") / project.TRUST)

    @pytest.mark.parametrize("answer, kept", [("y", "yes"), ("n", "no"),
                                              ("", "no")])
    def test_it_asks_once_and_says_what_it_means(self, world, monkeypatch,
                                                 answer, kept):
        code, out, asked = self.setup(world, monkeypatch, *self.FIRST,
                                      answers={renew.QUESTION: answer})
        assert code == 0, out
        assert asked[:2] == [helper.OWN_LOGIN, renew.QUESTION]
        assert ("the project's main may then change the program that guards "
                "this helper" in " ".join(out.split()))
        assert self.trust().renew == kept
        # Asked already: kept as it is.
        code, out, asked = self.setup(world, monkeypatch, "--again")
        assert code == 0, out
        assert renew.QUESTION not in asked and self.trust().renew == kept

    def paths(self, world) -> tuple[Path, Path]:
        return (project.folder("owner/project") / project.TRUST,
                notebook.settings_path(world.clone))

    def write_question(self, world) -> str:
        path, settings = self.paths(world)
        return (f"{helper.WRITE_THIS} {path}, and Claude Code's sandbox and "
                f"memory to {settings}? [y/N] ")

    def test_what_was_answered_is_not_asked_again(self, world, monkeypatch):
        """Three updates in a day asked the same three questions each
        time. With nothing changed setup says so in one line."""
        self.setup(world, monkeypatch, *self.FIRST)
        both = [p.read_text() for p in self.paths(world)]
        for how in (("--again",), self.FIRST):
            code, out, asked = self.setup(world, monkeypatch, *how)
            assert code == 0 and asked == [], out
            assert out.count("Nothing differs, so nothing is asked") == 1
            assert "Written" not in out and "will take work orders" not in out
            assert [p.read_text() for p in self.paths(world)] == both
        # What it adds to the clone's exclude file is said all the same.
        exclude = world.clone / ".git" / "info" / "exclude"
        exclude.write_text("")
        code, out, asked = self.setup(world, monkeypatch, "--again")
        assert code == 0 and asked == []
        assert f"{project.EXCLUDED[0]}" in out and "exclude file" in out
        assert project.EXCLUDED[0] in exclude.read_text()
        code, out, asked = self.setup(world, monkeypatch, "--again",
                                      "--ask-again")
        assert code == 0 and asked == [helper.OWN_LOGIN, renew.QUESTION,
                                       self.write_question(world)]
        assert "will take work orders in owner/project" in out
        assert [p.read_text() for p in self.paths(world)] == both

    def test_asked_again_an_old_answer_goes(self, world, monkeypatch):
        self.setup(world, monkeypatch, *self.FIRST)
        code, _out, asked = self.setup(world, monkeypatch, "--again",
                                       "--ask-again",
                                       answers={renew.QUESTION: "n"})
        assert code == 0 and self.trust().renew == "no"
        # Where that question cannot be put, its answer stays.
        on_a_mac(monkeypatch)
        code, _out, asked = self.setup(world, monkeypatch, "--again",
                                       "--ask-again")
        assert code == 0 and renew.QUESTION not in asked
        assert self.trust().renew == "no"

    @pytest.mark.parametrize("answer", ["y", "n"])
    def test_settings_it_would_write_otherwise_are_shown(
            self, world, monkeypatch, answer):
        """A newer program closes one more file to the sessions: that is
        asked, with what comes and goes, and no more than that."""
        self.setup(world, monkeypatch, *self.FIRST)
        settings = self.paths(world)[1]
        data = json.loads(settings.read_text())
        closed = data["permissions"]["deny"].pop()
        data["env"]["MINE"] = "kept-and-not-shown"
        data["sandbox"]["enabled"] = False
        settings.write_text(json.dumps(data))
        question = self.write_question(world)
        code, out, asked = self.setup(world, monkeypatch, "--again",
                                      answers={question: answer})
        assert asked == [question]
        shown = out.partition("(- goes, + comes):\n")[2].splitlines()
        assert shown[0] == f"  {settings}:"
        assert [line.strip().replace("  ", "") for line in shown[1:4]] == [
            '-"enabled": false', '+"enabled": true', f'+"{closed}"']
        assert "kept-and-not-shown" not in out
        now = json.loads(settings.read_text())
        if answer == "y":
            assert code == 0 and f"Written: {settings}" in out
            assert closed in now["permissions"]["deny"]
            assert now["env"]["MINE"] == "kept-and-not-shown"
        else:
            assert code == helper.REFUSED and "Nothing was written" in out
            assert now == data

    def test_a_trust_file_it_would_write_otherwise_is_shown(
            self, world, monkeypatch):
        self.setup(world, monkeypatch, *self.FIRST)
        question = self.write_question(world)
        code, out, asked = self.setup(
            world, monkeypatch, "--again", "--base", "release",
            "--private-word", "Hush")
        assert code == 0 and asked == [question]
        assert (f"  {self.paths(world)[0]}:\n"
                f'    base: "main" -> "release"\n'
                f"    private_words: 0 -> 1 of them\n") in out
        assert "Hush" not in out
        assert self.trust().private_words == ("Hush",)

    def test_a_clone_that_runs_another_program_is_shown(self, world,
                                                        monkeypatch):
        self.setup(world, monkeypatch, *self.FIRST)
        subprocess.run(["git", "config", project.PROGRAM_KEY, "/old/program"],
                       cwd=world.clone, check=True)
        hook = world.clone / ".git" / "hooks" / "pre-push"
        hook.unlink()
        code, out, asked = self.setup(world, monkeypatch, "--again")
        assert code == 0 and asked == [self.write_question(world)]
        assert (f"    {project.PROGRAM_KEY}: /old/program -> "
                f"{helper.program_path()}\n") in out
        assert "the hook that scans each push is not there" in out
        assert hook.exists()

    @pytest.mark.parametrize("change, more", [
        ({"helper": "Kim"}, ("--replace",)),
        ({"account": 4242}, ("--replace",))])
    def test_another_helper_or_account_is_asked_it_all(
            self, world, monkeypatch, change, more):
        self.setup(world, monkeypatch, *self.FIRST)
        path = self.paths(world)[0]
        write_config(path, replace(self.trust(), parallel=3, **change))
        code, out, asked = self.setup(world, monkeypatch, *self.FIRST, *more)
        assert code == 0, out
        # The number is this computer's: it stays, and is said.
        assert "It works up to 3 orders at once, as it was set here" in out
        assert self.trust().parallel == 3
        assert asked == [helper.OWN_LOGIN, renew.QUESTION,
                         self.write_question(world)]

    def test_another_project_is_asked_it_all(self, world, monkeypatch):
        """Where one trust file serves two (``--config``)."""
        write_config(world.trust, replace(load_config(world.trust),
                                          repo="owner/other", login="own"))
        code, out, asked = self.setup(world, monkeypatch, *self.FIRST,
                                      config=True)
        assert code == 0 and len(asked) == 2, out
        assert asked[0] == helper.OWN_LOGIN

    def test_one_from_before_is_asked_at_its_next(self, world, monkeypatch):
        self.setup(world, monkeypatch, *self.FIRST)
        path = project.folder("owner/project") / project.TRUST
        data = json.loads(path.read_text())
        del data["renew"]
        path.write_text(json.dumps(data))
        assert self.trust().renew == ""
        code, out, asked = self.setup(world, monkeypatch, "--again")
        assert code == 0
        assert asked == [renew.QUESTION, self.write_question(world)]
        assert '    renew: "" -> "yes"\n' in out
        assert self.trust().renew == "yes"

    def test_not_on_a_login_a_person_shares(self, world, monkeypatch):
        _code, _out, asked = self.setup(world, monkeypatch, *self.FIRST,
                                        answers={helper.OWN_LOGIN: "n"})
        assert renew.QUESTION not in asked and self.trust().renew == ""

    def test_not_for_another_project(self, world, monkeypatch):
        monkeypatch.setattr(project, "PROJECT_REPO", "x/y")
        _code, _out, asked = self.setup(world, monkeypatch, *self.FIRST)
        assert renew.QUESTION not in asked and self.trust().renew == ""

    def test_not_on_a_mac(self, world, monkeypatch):
        on_a_mac(monkeypatch)
        _code, _out, asked = self.setup(world, monkeypatch, *self.FIRST)
        assert renew.QUESTION not in asked and self.trust().renew == ""

    def test_a_renewal_answers_as_the_person_did(self, world, monkeypatch):
        self.setup(world, monkeypatch, *self.FIRST)
        before = self.trust()
        code, out, asked = self.setup(world, monkeypatch, "--again",
                                      "--unattended")
        assert code == 0 and asked == [], out
        assert self.trust() == before

    def test_a_renewal_writes_what_a_newer_program_writes_otherwise(
            self, world, monkeypatch):
        """The person allowed that with the renewal."""
        self.setup(world, monkeypatch, *self.FIRST)
        settings = notebook.settings_path(notebook.clone_root())
        was = settings.read_text()
        settings.write_text(json.dumps({**json.loads(was), "sandbox": {}}))
        code, out, asked = self.setup(world, monkeypatch, "--again",
                                      "--unattended")
        assert code == 0 and asked == [], out
        assert "Written otherwise than it is now" in out
        assert json.loads(settings.read_text()) == json.loads(was)

    @pytest.mark.parametrize("change", [
        {"renew": "no"}, {"renew": ""}, {"login": ""}])
    def test_but_only_when_the_person_allowed_it(self, world, monkeypatch,
                                                 change):
        self.setup(world, monkeypatch, *self.FIRST)
        path = project.folder("owner/project") / project.TRUST
        write_config(path, replace(self.trust(), **change))
        before = path.read_text()
        code, out, asked = self.setup(world, monkeypatch, "--again",
                                      "--unattended")
        assert code == helper.REFUSED and asked == []
        assert "does not say so" in out and path.read_text() == before

    def test_a_question_nobody_answered_has_no_answer(self, world,
                                                      monkeypatch):
        """A later version may ask one more: nothing is written then, so
        the renewal goes back."""
        self.setup(world, monkeypatch, *self.FIRST)
        path = project.folder("owner/project") / project.TRUST
        before = path.read_text()
        monkeypatch.setattr(helper, "OWN_LOGIN", "Another question? ")
        answer = helper.as_before(self.trust(), io.StringIO())
        with pytest.raises(EOFError):
            answer("May everybody log in here? [y/N] ")
        assert path.read_text() == before

    def test_a_person_who_did_it_by_hand_ends_what_is_left(
            self, world, monkeypatch, caplog):
        self.setup(world, monkeypatch, *self.FIRST)
        assert not (renew.folder() / renew.STATE).exists()
        renew.write_state(failing=NEW, failed=[NEW], under_way=[OLD, NEW])
        self.setup(world, monkeypatch, "--again", "--unattended")
        assert renew.last("failing") == NEW
        assert self.setup(world, monkeypatch, "--again")[0] == 0
        assert renew.read_state() == {"failing": "", "failed": [NEW],
                                      "under_way": []}
        (renew.folder() / renew.STATE).write_text("{")
        assert self.setup(world, monkeypatch, "--again")[0] == 0
        assert "with it deleted, the renewals begin anew" in caplog.text

    def test_unattended_goes_with_again(self, world, monkeypatch):
        code, out, asked = self.setup(world, monkeypatch, *self.FIRST,
                                      "--unattended")
        assert code == helper.REFUSED and "goes with --again" in out
        assert asked == []
        # Nobody is there to be asked again.
        code, out, asked = self.setup(world, monkeypatch, "--again",
                                      "--unattended", "--ask-again")
        assert code == helper.REFUSED and asked == []

    @pytest.mark.parametrize("value", ["on", 1, None])
    def test_a_trust_file_with_another_word(self, world, value):
        data = json.loads(world.trust.read_text())
        world.trust.write_text(json.dumps({**data, "renew": value}))
        with pytest.raises(SetupError, match='"renew" is none of'):
            load_config(world.trust)


class TestWhatTheOthersSee:
    def ctx(self, world, **kw) -> helper.Context:
        return helper.Context(load_config(world.trust),
                              GitHub(TOKEN, world.fake.url), io.StringIO(),
                              working=world.working, **kw)

    def test_wait_names_the_session_it_waits_for(self, world):
        ctx = self.ctx(world)
        lock = world.trust.with_name("helper.lock")
        seen = []

        def alive():
            seen.append(helper.read_note(world.working / renew.WAITING))
            return False
        helper.wait(ctx, lock, alive=alive, mine=(4321, "s"))
        assert seen == [{"pid": 4321, "session": "s"}]
        ctx.working = None
        assert helper.wait(ctx, lock, alive=lambda: False) == 0

    def test_the_roll_call_names_the_commit_that_failed(self, world):
        world.fake.issue(9, OPERATOR[0], ROLL_CALL)
        renew.write_state(failing=NEW, failed=[NEW])
        assert helper.roll_call(self.ctx(world), "waiting", ())
        assert read_runs(world.fake.posted(9)[-1], "Sai") == {
            "program": OLD, "failed": NEW}
        renew.write_state(failing="")
        assert helper.roll_call(self.ctx(world), "waiting", ())
        assert "failed" not in read_runs(world.fake.posted(9)[-1], "Sai")

    def test_and_the_one_that_worked(self, world):
        world.fake.issue(9, OPERATOR[0], ROLL_CALL)
        world.keep()
        assert helper.roll_call(self.ctx(world), "waiting", ())
        assert read_runs(world.fake.posted(9)[-1], "Sai") == {
            "program": NEW, "renewed": NEW}


def test_the_words_that_start_the_loop():
    for args in (["start the helper loop"], ["wait for work", "--continue"],
                 ["--continue", "Start the helper loop now"]):
        assert TOOL.again(args) == args
    assert TOOL.again(["--session-id", "1", "be a helper", "--model", "x",
                       "--session-id=1"]) == ["be a helper", "--model", "x"]
    assert TOOL.again(["--permission-mode", "auto"]) == [
        "start the helper loop", "--permission-mode", "auto"]
