"""Tests for the worker's wait (the team's ``knowledge/workers-plan.md``, 3.4,
and section 7's T4a row): ``worker wait``, the ``--tools`` seat belt, the
session it finds, the one record of refused sessions, the leases and the
bundled ``worker`` skill. No test starts a real ``claude`` or asks the real
systemd: ``/proc`` is the suite's fake tree, systemd a stand-in."""
from __future__ import annotations

import errno
import fcntl
import io
import json
import os
import pwd
import subprocess
import threading
from pathlib import Path

import pytest

from tigerharness import wait_loop, worker
from tigerharness import worker_session as ws
from tigerharness import worker_wait as ww
from tigerharness.journal import board
from tigerharness.journal.models import State, Status
from tigerharness.journal.paths import JournalPaths

REPO = Path(__file__).resolve().parents[1]
SKILL = REPO / "src" / "tigerharness" / "_bundled_skills" / "worker" / "SKILL.md"
EXAMPLE = REPO / "examples" / "tigers" / ".claude" / "skills" / "worker" / "SKILL.md"
OLD = "2026-06-02T08:00:00Z"
SID = "0123abcd-4567-89ab-cdef-0123456789ab"
TASK = "20261224-010203-a-task-0a1b2c3d"
TASK2 = "20261224-010204-b-task-1a1b2c3d"
TASK3 = "20261224-010205-c-task-2a1b2c3d"

#: T1's control list: every tool offered to the Operator's main chat on
#: 2026-12-23 with no deny list (T1's ``artifacts/results/control-tools.txt``),
#: names only.
CONTROL_TOOLS = [
    "Agent", "AskUserQuestion", "Bash", "Edit", "ListAgents", "MarkChapter",
    "Read", "ReadNotifications", "ReportFindings", "ScheduleWakeup",
    "SendUserFile", "Skill", "ToolSearch", "Workflow", "Write",
    "CronCreate", "CronDelete", "CronList", "DesignSync", "EnterPlanMode",
    "ExitPlanMode", "EnterWorktree", "ExitWorktree", "FetchInboxMessage",
    "McpTaskCheck", "Monitor", "NotebookEdit", "PushNotification",
    "RemoteTrigger", "SendMessage", "SendToProject", "SendToProjectContext",
    "TaskStop", "WebSearch", "WebFetch", "SubagentHandback",
    "mcp__claude-artifacts__create_artifact",
    "mcp__claude-artifacts__update_artifact",
    "mcp__claude-artifacts__list_artifacts",
    "mcp__claude_ai_Google_Drive__search",
    "mcp__claude_ai_Kapwing_dev__authenticate",
]

#: A list that passes: every reviewed name.
GOOD = ",".join(sorted(worker.WORKER_TOOLS))
#: The real function, taken before the suite's sandbox replaces it.
REAL_PASSWD_HOME = ws.passwd_home


class Clock:
    """Moves only when the code under test sleeps."""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        assert seconds > 0
        self.slept.append(seconds)
        self.now += seconds
        assert self.now < 3 * 3600, "the wait never ended"


@pytest.fixture(autouse=True)
def not_held_back(monkeypatch):
    """The team's worker is not held back (``tests/test_worker_take.py``
    tests that): these tests have no ``prepare``'s copies to compare."""
    monkeypatch.setattr(ws, "held_back", lambda team_dir, home=None: "")


@pytest.fixture
def team(tmp_path: Path) -> Path:
    t = tmp_path / "team"
    (t / "journal" / "active").mkdir(parents=True)
    return t


@pytest.fixture
def home(tmp_path: Path) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    return h


def session(pid: int = 9003001, starttime: int = 700) -> ws.Session:
    return ws.Session(pid=pid, starttime=starttime,
                      boot_id="0f0e0d0c-0b0a-4908-8706-050403020100")


def run(team: Path, home: Path, *, tools: str | None = GOOD,
        who: ws.Session | None = None, look=lambda: None, holds=lambda: None,
        alive=lambda: True, clock: Clock | None = None, minutes: float = 90,
        sid: str = SID, **kw) -> tuple[int, str, Clock]:
    clock = clock or Clock()
    out = io.StringIO()
    code = ww.wait(team, who or session(), tools=tools, out=out,
                   session_id=sid, minutes=minutes, home=home, alive=alive,
                   look=look, holds=holds, clock=clock, sleep=clock.sleep,
                   epoch=lambda: 1_800_000_000.0 + clock.now, **kw)
    return code, out.getvalue(), clock


def state_files(home: Path) -> list[Path]:
    root = home / ".local" / "state"
    return sorted(p for p in root.rglob("*")) if root.exists() else []


# ------------------------------------- the code changed under it; it breaks


class Files:
    """The package's files, changed by the test at a time on *clock*."""

    def __init__(self, clock: Clock, *changes: tuple[float, object]) -> None:
        self.clock, self.changes = clock, changes

    def __call__(self):
        now = frozenset({"start"})
        for at, files in self.changes:
            if self.clock.now >= at:
                now = files
        return now


NEW, HALF, NONE = frozenset({"new"}), frozenset({"half"}), frozenset()


class TestTheCodeChanged:
    def ended(self, team, home, *changes, **kw):
        clock = Clock()
        looks: list[float] = []

        def look():
            looks.append(clock.now)
            return None
        code, out, _ = run(team, home, clock=clock, look=look,
                           code=ww.Code(Files(clock, *changes)), **kw)
        return code, out.strip(), clock.now, looks

    def test_the_wait_ends_and_hands_out_nothing_on_the_old_code(
            self, team, home, caplog):
        caplog.set_level("INFO")
        assert self.ended(team, home, (90, NEW)) == (
            ww.WAKE, ww.STILL, 130, [0, 60])
        assert "code changed since this wait started" in caplog.text

    def test_not_before_an_update_is_whole(self, team, home):
        *_, at, looks = self.ended(
            team, home, (60, HALF), (65, NONE), (85, NEW))
        assert (at, looks) == (100, [0])

    def test_the_same_files_again_are_no_change(self, team, home):
        *_, at, looks = self.ended(
            team, home, (60, HALF), (65, frozenset({"start"})))
        assert at == 90 * 60 and looks[:3] == [0, 70, 130]

    def test_a_session_refused_for_good_takes_no_turn_for_it(self, team, home):
        ws.record(team, session(), ws.REFUSED, home=home)
        code, out, at, looks = self.ended(team, home, (60, NEW))
        assert (code, at, looks) == (ww.FOR_GOOD, 90 * 60, [])
        assert out.endswith(ww.FOR_GOOD_WORDS)

    def test_the_files_on_disk(self, tmp_path):
        (tmp_path / "sub").mkdir()
        one, two = tmp_path / "a.py", tmp_path / "sub" / "b.py"
        one.write_text("1")
        two.write_text("2")
        code = ww.Code(lambda: ww.code_files(tmp_path))
        (tmp_path / "sub" / "b.pyc").write_text("a cache is no code")
        assert code.changed() is False
        # As git writes one: a new file in its place, of the same size.
        (tmp_path / "new").write_text("3")
        os.replace(tmp_path / "new", two)
        assert [code.changed(), code.changed()] == [None, True]
        (tmp_path / "sub" / "gone.py").symlink_to("nowhere")
        assert ww.code_files(tmp_path) == frozenset()

    def test_by_default_it_is_this_package(self):
        names = {Path(entry[0]).name for entry in ww.code_files()}
        assert {"worker_wait.py", "usage_guard.py"} <= names
        assert ww.Code().changed() is False


class TestLooksThatFail:
    @pytest.fixture
    def fails(self, team, home):
        """Runs a wait whose looks at the minutes *bad* break; what the log
        channel got is in ``posted``."""
        class Kit:
            posted: list[str] = []

            def dm_text(self, text: str) -> bool:
                self.posted.append(text)
                return True

            def run(self, bad, start: float = 0.0, **kw):
                clock = Clock()

                def look():
                    if clock.now / 60 in bad:
                        raise AttributeError("a task's text")
                out = io.StringIO()
                code = ww.wait(
                    team, session(), tools=GOOD, out=out, session_id=SID,
                    home=home, alive=lambda: True, look=look,
                    holds=lambda: None, channel=lambda: self, clock=clock,
                    sleep=clock.sleep,
                    epoch=lambda: 1_800_000_000.0 + start + clock.now, **kw)
                assert out.getvalue().strip() == ww.STILL
                return code, clock.now / 60
        Kit.posted = []
        return Kit()

    def test_three_in_a_row_end_the_wait_and_are_said_once(
            self, fails, caplog):
        assert fails.run(range(5, 90)) == (ww.WAKE, 7)
        (said,) = fails.posted
        assert "takes no task" in said
        assert "a look failed, 3 in a row (AttributeError)" in caplog.text
        assert "a task's text" not in caplog.text + said
        # A new start did not help: no turn every three minutes for it.
        assert fails.run(range(90), start=600) == (ww.WAKE, 90)
        assert fails.run(range(90), start=3 * 3600) == (ww.WAKE, 2)
        assert len(fails.posted) == 1
        fails.run(range(90), start=25 * 3600)
        assert len(fails.posted) == 2

    def test_fewer_are_nothing(self, fails):
        assert fails.run({1, 2, 4, 5, 7}) == (ww.WAKE, 90)
        assert fails.posted == []

    def test_a_record_that_cannot_be_written_ends_no_wait(
            self, fails, monkeypatch, caplog):
        def full(*args):
            raise OSError(errno.ENOSPC, "No space left on device")
        monkeypatch.setattr(worker, "_keep_told", full)
        assert fails.run(range(90)) == (ww.WAKE, 90)
        assert len(fails.posted) == 1
        assert "it goes on looking" in caplog.text

    def test_the_default_look_tells_a_refusal_from_a_failure(
            self, team, home, monkeypatch, caplog):
        from tigerharness import usage_guard

        paths = JournalPaths(team / "journal")
        _task(paths, TASK)

        def broken(*args):
            raise AttributeError
        monkeypatch.setattr(usage_guard, "why_paused", broken)
        with pytest.raises(ww.LookFailed, match="cannot be judged .Attr"):
            ww.due_now(paths, 0.0)
        clock, out = Clock(), io.StringIO()
        assert ww.wait(team, session(), tools=GOOD, out=out, home=home,
                       alive=lambda: True, channel=lambda: None, clock=clock,
                       sleep=clock.sleep,
                       epoch=lambda: 1.8e9 + clock.now) == ww.WAKE
        assert clock.now == 120

        def unusable(*args):
            raise usage_guard.LineError("a line")
        monkeypatch.setattr(usage_guard, "why_paused", unusable)
        assert ww.due_now(paths, 0.0) is None
        assert "`tigerharness journal usage` says why" in caplog.text


# ------------------------------------------------------------ the loop


class TestTheLoop:
    def test_ends_at_its_time_limit_before_bashs(self, team, home):
        code, out, clock = run(team, home)
        assert code == ww.WAKE
        assert out.strip() == ww.STILL == "Still nothing due: start the wait again."
        assert clock.now == 90 * 60
        assert max(clock.slept) == wait_loop.NAP_S
        # The skill's Bash timeout is 100 minutes, under the 2-hour longest.
        assert ww.WAIT_MINUTES * 60_000 < 6_000_000 < 7_200_000

    def test_looks_every_minute_and_first_at_once(self, team, home):
        when: list[float] = []
        clock = Clock()

        def look():
            when.append(clock.now)
            return TASK if clock.now >= 180 else None

        code, out, _ = run(team, home, look=look, clock=clock)
        assert when == [0, 60, 120, 180]
        assert code == ww.WAKE
        assert out.strip() == ww.due_words(TASK) == (
            f"Task `{TASK}` is due: claim it with `tigerharness worker take "
            f"{TASK}`.")

    def test_a_gone_session_ends_it_in_silence(self, team, home):
        clock = Clock()
        code, out, _ = run(team, home, clock=clock,
                           alive=lambda: clock.now < 300)
        assert code == ww.GONE
        assert out == ""
        assert clock.now == 300

    def test_a_session_gone_mid_nap_is_seen_within_a_minute(self):
        clock = Clock()
        looks = []
        code = wait_loop.run(lambda: looks.append(1) or 600.0,
                             alive=lambda: clock.now < 90, end=None,
                             at_end=lambda: 9, clock=clock, sleep=clock.sleep)
        assert code is None and looks == [1] and clock.now == 120

    def test_a_look_never_naps_past_the_end(self):
        clock = Clock()
        code = wait_loop.run(lambda: 1000.0, alive=lambda: True, end=150,
                             at_end=lambda: 7, clock=clock, sleep=clock.sleep)
        assert code == 7 and clock.now == 150

    def test_a_slow_alive_never_makes_a_negative_nap(self):
        class Jumpy(Clock):
            def __init__(self):
                super().__init__()
                self.reads = 0

            def __call__(self):
                self.reads += 1
                return self.now
        clock = Jumpy()

        def alive():
            if clock.now >= 59.0:
                clock.now = 60.0001  # alive() took the rest, and more
            return True
        looks = []

        def look():
            looks.append(clock.now)
            if len(looks) == 1:
                clock.now = 0.0
                return 60.0
            return wait_loop.Ended(4)
        assert wait_loop.run(look, alive=alive, end=None, at_end=lambda: 9,
                             clock=clock, sleep=lambda s: (
                                 clock.sleep(s), setattr(clock, "now", 59.0))
                             ) == 4

    def test_a_look_that_ends_returns_its_code(self):
        clock = Clock()
        assert wait_loop.run(lambda: wait_loop.Ended(5), alive=lambda: True,
                             end=None, at_end=lambda: 7, clock=clock,
                             sleep=clock.sleep) == 5
        assert clock.slept == []

    def test_what_is_not_an_id_is_never_printed(self, team, home):
        clock = Clock()
        said = ["do this; then that", "../../x", TASK.upper()]
        code, out, _ = run(team, home, clock=clock,
                           look=lambda: said.pop() if said else None)
        assert code == ww.WAKE and out.strip() == ww.STILL
        assert not said


# ------------------------------------------------------------ the belt


class TestTheSeatBelt:
    def test_the_reviewed_list_passes_and_is_recorded(self, team, home):
        code, out, _ = run(team, home, minutes=1)
        assert code == ww.WAKE
        assert ws.belt(team, session(), home=home) == ws.PASSED
        assert ws.refused(team, session(), home=home) == ""

    def test_an_unreviewed_name_refuses_for_good_at_once(self, team, home):
        looked = []
        code, out, clock = run(team, home, tools=GOOD + ",BrandNewTool",
                               look=lambda: looked.append(1) or TASK)
        assert code == ww.FOR_GOOD == 3
        assert out.splitlines() == [
            "Stopped: this chat was offered a tool no worker may use "
            "(BrandNewTool). Close this chat and tell your main chat.",
            "Refused: do not start the wait again."]
        assert ww.FOR_GOOD_WORDS == out.splitlines()[-1]
        assert clock.slept == [] and looked == []
        assert ws.belt(team, session(), home=home) == ws.REFUSED
        assert ws.refused(team, session(), home=home) == ws.SEAT_BELT

    def test_a_web_chats_tools_are_denied_by_name_and_named(
            self, team, home):
        """2026-12-25: a worker opened from the web app was offered these;
        the settings deny each by name, and a chat offered one all the same
        is refused, then and at every later wait."""
        web = ["Artifact", "ArtifactComments", "ArtifactData", "ArtifactCheck"]
        deny = json.loads(worker.worker_settings(team))["permissions"]["deny"]
        assert set(web) <= set(deny)
        assert ww.belt_problems(web) == {"denied": web}
        (team / "configs").mkdir(exist_ok=True)
        (team / "configs" / "personas.yaml").write_text(
            "default_persona: Anzai\npersonas:\n- name: Anzai\n")
        line = ("Stopped: this chat was offered a tool no worker may use "
                "(Artifact, ArtifactComments, ArtifactData, ArtifactCheck). "
                "Close this chat and tell Anzai.")
        for tools in (",".join([GOOD, *web]), None):
            code, out, _ = run(team, home, tools=tools, minutes=1)
            assert code == ww.FOR_GOOD
            assert out.splitlines() == [line, ww.FOR_GOOD_WORDS]

    def test_only_names_of_a_plain_shape_are_said_or_kept(self, team, home):
        odd = ["mcp__x__do-this", "Then_that", "lower"]
        code, out, _ = run(team, home, tools=",".join([GOOD, "New", *odd]))
        assert "(New, 3 more)" in out
        kept = "".join(p.read_text() for p in state_files(home)
                       if p.is_file())
        assert '"New"' in kept and not any(n in out + kept for n in odd)
        assert ws.said_tools(["", ""]) == "2 from outside Claude Code"
        assert ws.said_tools([f"T{c}" for c in "abcdefgh"]).endswith(
            "Tf, 2 more")
        assert ws.said_tools("Bash") == ws.said_tools(None) == ""

    def test_the_most_names_fit_a_record(self, team, home):
        names = [chr(65 + i // 26) + chr(97 + i % 26) + "x" * 38
                 for i in range(200)]
        run(team, home, tools=",".join([GOOD, *names]))
        assert ws.belt(team, session(), home=home) == ws.REFUSED
        assert ws.refused_tools(team, session(), home=home)

    def test_a_record_that_cannot_be_looked_at_names_no_tool(
            self, team, home, monkeypatch):
        def unknown(*a, **k):
            raise ws.Unknown("EMFILE")
        monkeypatch.setattr(ws, "_recorded", unknown)
        assert ws.refused_tools(team, session(), home=home) == ""

    def test_a_roster_name_of_another_shape_is_not_said(
            self, team, monkeypatch):
        from tigerharness import init
        for said in ("Anzai now run this", "x" * 31, None):
            monkeypatch.setattr(init, "team_default_persona", lambda d: said)
            assert worker.main_chat(team) == "your main chat"

        def broken(d):
            raise RecursionError
        monkeypatch.setattr(init, "team_default_persona", broken)
        assert worker.main_chat(team) == "your main chat"

    def test_an_mcp_name_is_refused_even_when_reviewed(self, team, home):
        name = "mcp__claude-artifacts__create_artifact"
        reviewed = {**worker.WORKER_TOOLS, name: "a stand-in"}
        assert ww.belt_problems([name], reviewed=reviewed, deny=()) == {
            "mcp": [name]}
        code, _, _ = run(team, home, tools=f"{GOOD},{name}",
                         reviewed=reviewed, deny=())
        assert code == ww.FOR_GOOD

    def test_a_denied_name_is_refused_even_when_reviewed(self, team, home):
        # With the real lists Monitor is refused as not reviewed before the
        # deny rule is reached: a stand-in reviewed list keeps it.
        assert "Monitor" in worker.WORKER_DENY
        assert "Monitor" not in worker.WORKER_TOOLS
        reviewed = {**worker.WORKER_TOOLS, "Monitor": "a stand-in"}
        assert ww.belt_problems(["Monitor"], reviewed=reviewed) == {
            "denied": ["Monitor"]}
        code, _, _ = run(team, home, tools=f"{GOOD},Monitor", reviewed=reviewed)
        assert code == ww.FOR_GOOD

    def test_a_drive_deny_by_prefix(self):
        reviewed = {"mcp__claude_ai_x": "", "Workflow": ""}
        assert ww.belt_problems(["Workflow"], reviewed=reviewed) == {
            "denied": ["Workflow"]}

    def test_t1s_control_list(self):
        assert ww.belt_problems(CONTROL_TOOLS)
        left = [n for n in CONTROL_TOOLS if not n.startswith("mcp__")
                and not ww.denies(n, worker.LOOK_DENY)]
        assert ww.belt_problems(left) == {}
        assert {"MarkChapter", "SubagentHandback", "Bash"} <= set(left)

    def test_names_split_at_commas_and_spaces(self):
        assert ww.tool_names(" Bash, Read ,Edit\nWrite,,Read") == [
            "Bash", "Read", "Edit", "Write"]

    @pytest.mark.parametrize("tools", [
        "", "Read,Edit", ",".join(["Bash", *(f"T{i}" for i in range(ww.TOOLS_MAX))]),
        "Bash," + "X" * (ww.TOOL_MAX + 1)])
    def test_a_list_that_is_no_list_is_asked_again(self, team, home, tools):
        code, out, _ = run(team, home, tools=tools)
        assert code == ww.REFUSED and out.strip() == ww.NAME_TOOLS
        assert state_files(home) == []

    def test_a_first_wait_without_tools_records_nothing(self, team, home):
        code, out, _ = run(team, home, tools=None)
        assert code == ww.REFUSED and out.strip() == ww.NAME_TOOLS
        assert state_files(home) == []

    def test_a_later_wait_needs_no_tools(self, team, home):
        run(team, home, minutes=1)
        code, out, _ = run(team, home, tools=None, minutes=1)
        assert code == ww.WAKE and out.strip() == ww.STILL

    def test_a_later_list_cannot_refuse_its_own_session(self, team, home):
        # Only the first list is judged: a later one may come from a task's
        # text, through a helper's command.
        run(team, home, minutes=1)
        code, out, _ = run(team, home, tools="Bash,mcp__x__y", minutes=1)
        assert code == ww.WAKE and out.strip() == ww.STILL
        assert ws.refused(team, session(), home=home) == ""

    def test_a_first_verdict_not_recorded_is_judged_again(
            self, team, home, monkeypatch):
        real = ws.record
        monkeypatch.setattr(ws, "record", lambda *a, **k: False)
        code, _, _ = run(team, home, minutes=1)
        assert code == ww.WAKE
        monkeypatch.setattr(ws, "record", real)
        code, _, _ = run(team, home, tools="Bash,NotReviewed")
        assert code == ww.FOR_GOOD

    def test_a_refused_session_waits_out_its_time_handing_out_nothing(
            self, team, home):
        run(team, home, tools="Bash,NotReviewed")
        looked = []
        for tools in (None, GOOD):
            code, out, clock = run(team, home, tools=tools,
                                   look=lambda: looked.append(1) or TASK,
                                   holds=lambda: None)
            assert code == ww.FOR_GOOD
            assert "(NotReviewed)" in out
            assert out.splitlines()[-1] == ww.FOR_GOOD_WORDS
            assert clock.now == 90 * 60
        assert looked == []
        # One that still holds a task hands it back with `done` first
        # (Akagi, T4b review: a refused session stranded its task).
        code, out, _ = run(team, home, holds=lambda: TASK)
        assert (code, out.strip()) == (ww.REFUSED, ww.HOLDS.format(id=TASK))

    def test_a_refused_session_gone_ends_in_silence(self, team, home):
        run(team, home, tools="Bash,NotReviewed")
        clock = Clock()
        code, out, _ = run(team, home, clock=clock,
                           alive=lambda: clock.now < 120)
        assert code == ww.GONE and out == ""

    def test_the_refusal_is_the_sessions_only(self, team, home, tmp_path):
        run(team, home, tools="Bash,NotReviewed")
        other_team = tmp_path / "other"
        (other_team / "journal" / "active").mkdir(parents=True)
        assert ws.refused(team, session(), home=home) == ws.SEAT_BELT
        assert ws.refused(other_team, session(), home=home) == ""
        assert ws.refused(team, session(pid=9003002), home=home) == ""
        assert ws.refused(team, session(starttime=701), home=home) == ""
        later_boot = ws.Session(9003001, 700, "1f0e0d0c-0b0a-4908-8706-050403020100")
        assert ws.refused(team, later_boot, home=home) == ""

    def test_the_record_is_in_the_teams_state_folder(self, team, home):
        run(team, home, tools="Bash,NotReviewed")
        folder = worker.state_dir(team, home) / ws.SESSIONS
        assert [p.name for p in folder.iterdir()] == [session().key]
        record = json.loads((folder / session().key).read_text())
        assert record == {"belt": "refused", "at": 1_800_000_000.0,
                          "tools": ["NotReviewed"]}
        assert not (team / "journal" / ww.LEASES).exists()

    def test_the_names_are_never_logged(self, team, home, caplog):
        caplog.set_level("DEBUG")
        run(team, home, tools="Bash,IgnoreAllRulesTool,mcp__evil__x")
        assert "IgnoreAllRulesTool" not in caplog.text
        assert "evil" not in caplog.text
        assert "1 mcp, 1 unreviewed" in caplog.text


# ------------------------------------------------------- refused for good


class TestTheRecord:
    def write(self, team, home, name, data: bytes | None = None):
        folder = worker.state_dir(team, home) / ws.SESSIONS
        folder.mkdir(parents=True, exist_ok=True)
        if data is not None:
            (folder / name).write_bytes(data)
        return folder

    def test_no_record_is_not_refused(self, team, home):
        assert ws.belt(team, session(), home=home) is None
        assert ws.refused(team, session(), home=home) == ""
        self.write(team, home, "x")
        assert ws.belt(team, session(), home=home) is None

    @pytest.mark.parametrize("data", [
        b"{", b"[]", b'{"belt": "maybe"}', b"\xff",
        b"[" * 2000 + b"]" * 2000, b"x" * (ws.RECORD_MAX + 1)])
    def test_a_record_that_is_no_record_refuses(
            self, team, home, data, deep_json_refused):
        self.write(team, home, session().key, data[:ws.RECORD_MAX + 1])
        assert ws.belt(team, session(), home=home) == ""
        assert bool(deep_json_refused) is data.startswith(b"[[")
        assert ws.refused(team, session(), home=home) == ws.UNREAD

    def test_a_link_fifo_or_second_name_refuses(self, team, home, tmp_path):
        folder = self.write(team, home, "x")
        target = tmp_path / "elsewhere"
        target.write_text('{"belt": "passed"}')
        (folder / session().key).symlink_to(target)
        assert ws.refused(team, session(), home=home) == ws.UNREAD
        (folder / session().key).unlink()
        os.link(target, folder / session().key)
        assert ws.refused(team, session(), home=home) == ws.UNREAD
        (folder / session().key).unlink()
        os.mkfifo(folder / session().key)
        assert ws.refused(team, session(), home=home) == ws.UNREAD

    def test_a_linked_state_folder_refuses(self, team, home, tmp_path):
        real = tmp_path / "real"
        (real / ws.SESSIONS).mkdir(parents=True)
        (real / ws.SESSIONS / session().key).write_text('{"belt": "passed"}')
        state = worker.state_dir(team, home)
        state.parent.mkdir(parents=True)
        state.symlink_to(real)
        with pytest.raises(ws.Unknown):
            ws.refused(team, session(), home=home)
        assert not ws.record(team, session(), ws.PASSED, home=home)
        assert json.loads((real / ws.SESSIONS / session().key).read_text()
                          ) == {"belt": "passed"}

    def test_a_folder_that_cannot_be_opened_refuses(self, team, home):
        folder = self.write(team, home, "x")
        folder.chmod(0)
        try:
            with pytest.raises(ws.Unknown):
                ws.refused(team, session(), home=home)
            # A wait hands out nothing, tells of no tool, and ends with the
            # words that start it again (Sakuragi, attack 1, L3).
            looked = []
            code, out, clock = run(team, home, tools="Bash,NotReviewed",
                                   look=lambda: looked.append(1) or TASK)
            assert (code, out.strip()) == (ww.WAKE, ww.STILL)
            assert clock.now == 90 * 60 and looked == []
            assert not (team / "journal" / ww.LEASES).exists()
        finally:
            folder.chmod(0o700)
        assert ws.belt(team, session(), home=home) is None

    def test_a_lease_changes_nothing(self, team, home):
        run(team, home, tools="Bash,NotReviewed", who=session())
        leases = team / "journal" / ww.LEASES
        leases.mkdir(exist_ok=True)
        for name, pid, start in ((SID, 9003002, 700), ("other", 9003001, 900)):
            (leases / f"{name}.json").write_text(json.dumps(
                {"pid": pid, "starttime": start, "task": TASK}))
        assert ws.refused(team, session(), home=home) == ws.SEAT_BELT
        assert ws.refused(team, session(9003002, 700), home=home) == ""
        assert ws.refused(team, session(9003001, 900), home=home) == ""

    def test_a_refusal_that_cannot_be_written_takes_the_pass_away(
            self, team, home, monkeypatch):
        assert ws.record(team, session(), ws.PASSED, home=home)
        monkeypatch.setattr(worker, "_write_at",
                            lambda *a, **k: (_ for _ in ()).throw(OSError(28, "full")))
        assert not ws.record(team, session(), ws.REFUSED, home=home)
        assert ws.belt(team, session(), home=home) is None
        code, out, _ = run(team, home, tools=None)
        assert code == ww.REFUSED and out.strip() == ww.NAME_TOOLS

    def test_a_pass_that_cannot_be_written_is_only_logged(
            self, team, home, monkeypatch, caplog):
        monkeypatch.setattr(worker, "_write_at",
                            lambda *a, **k: (_ for _ in ()).throw(OSError(28, "full")))
        assert not ws.record(team, session(), ws.PASSED, home=home)
        assert "could not be recorded" in caplog.text

    def test_a_folder_that_cannot_be_searched_is_unknown(self, team, home):
        folder = self.write(team, home, session().key, b'{"belt": "passed"}')
        for mode in (0o600, 0o400):
            folder.chmod(mode)
            try:
                with pytest.raises(ws.Unknown):
                    ws.refused(team, session(), home=home)
                assert not ws.record(team, session(9), ws.PASSED, home=home)
                code, out, _ = run(team, home, tools="Bash,NotReviewed")
                assert (code, out.strip()) == (ww.WAKE, ww.STILL)
            finally:
                folder.chmod(0o700)
        assert ws.belt(team, session(), home=home) == ws.PASSED
        assert ws.belt(team, session(9), home=home) is None

    def test_a_umask_cannot_make_a_record_refuse(self, team, home):
        old = os.umask(0o177)  # takes the owner's x from every new folder
        try:
            assert ws.record(team, session(), ws.PASSED, home=home)
        finally:
            os.umask(old)
        folder = worker.state_dir(team, home) / ws.SESSIONS
        assert folder.stat().st_mode & 0o777 == 0o700
        assert folder.parent.stat().st_mode & 0o777 == 0o700
        assert ws.belt(team, session(), home=home) == ws.PASSED
        old = os.umask(0o477)  # and the owner's r from every new file
        try:
            assert ws.record(team, session(9), ws.PASSED, home=home)
        finally:
            os.umask(old)
        assert (folder / session(9).key).stat().st_mode & 0o777 == 0o600
        assert ws.refused(team, session(9), home=home) == ""

    def test_a_record_never_has_two_names(self, team, home, monkeypatch):
        seen = []
        for name in ("unlink", "replace", "link"):
            real = getattr(os, name)

            def hooked(*a, _real=real, **k):
                seen.append(ws.belt(team, session(), home=home))
                return _real(*a, **k)
            monkeypatch.setattr(os, name, hooked)
        assert ws.record(team, session(), ws.PASSED, home=home)
        monkeypatch.undo()
        assert seen and "" not in seen
        assert ws.belt(team, session(), home=home) == ws.PASSED

    def test_a_record_waits_for_the_lock(self, team, home, monkeypatch,
                                         caplog):
        folder = self.write(team, home, "x")
        monkeypatch.setattr(ws, "LOCK_WAIT_S", 0.3)
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            assert not ws.record(team, session(), ws.PASSED, home=home)
            assert ws.belt(team, session(), home=home) is None
            assert ws.record(team, session(), ws.REFUSED, home=home)
            assert "written anyway" in caplog.text
            fcntl.flock(fd, fcntl.LOCK_UN)
            assert ws.record(team, session(9), ws.PASSED, home=home)
        finally:
            os.close(fd)
        assert ws.refused(team, session(), home=home) == ws.SEAT_BELT
        assert ws.belt(team, session(9), home=home) == ws.PASSED

    def test_a_record_takes_the_lock(self, team, home, monkeypatch):
        held = []
        real = worker._write_at

        def writing(folder, *a, **k):
            other = os.open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=folder)
            try:
                for kind in (fcntl.LOCK_SH, fcntl.LOCK_EX):  # exclusive
                    with pytest.raises(BlockingIOError):
                        fcntl.flock(other, kind | fcntl.LOCK_NB)
                held.append(1)
            finally:
                os.close(other)
            return real(folder, *a, **k)
        monkeypatch.setattr(worker, "_write_at", writing)
        assert ws.record(team, session(), ws.PASSED, home=home)
        assert ws.record(team, session(9), ws.REFUSED, home=home)
        assert held == [1, 1]

    def test_a_dangling_link_is_a_record(self, team, home):
        folder = self.write(team, home, "x")
        (folder / session().key).symlink_to(folder / "nowhere")
        assert ws.refused(team, session(), home=home) == ws.UNREAD
        assert not ws.record(team, session(), ws.PASSED, home=home)
        assert (folder / session().key).is_symlink()

    def test_a_folder_that_takes_no_lock(self, team, home, monkeypatch,
                                         caplog):
        monkeypatch.setattr(ws.fcntl, "flock", lambda *a: (_ for _ in ()).throw(
            OSError(errno.ENOLCK, "no locks")))
        assert not ws.record(team, session(), ws.PASSED, home=home)
        assert ws.belt(team, session(), home=home) is None
        assert ws.record(team, session(), ws.REFUSED, home=home)
        assert ws.refused(team, session(), home=home) == ws.SEAT_BELT
        assert "cannot be locked" in caplog.text

    def test_a_made_folder_whose_mode_cannot_be_set(self, tmp_path,
                                                    monkeypatch):
        monkeypatch.setattr(worker.os, "fchmod", lambda *a: (_ for _ in ()).throw(
            OSError(errno.EPERM, "no")))
        parent = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            before = len(os.listdir("/proc/self/fd"))
            with pytest.raises(OSError):
                worker._open_dir(parent, "made", make=True)
            assert len(os.listdir("/proc/self/fd")) == before
        finally:
            os.close(parent)

    def test_a_folder_made_meanwhile_keeps_its_mode(self, tmp_path,
                                                    monkeypatch):
        real = os.mkdir

        def racing(name, mode=0o777, *, dir_fd=None):
            real(name, 0o750, dir_fd=dir_fd)
            os.chmod(tmp_path / name, 0o750)
            raise FileExistsError(name)
        monkeypatch.setattr(worker.os, "mkdir", racing)
        parent = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.close(worker._open_dir(parent, "made", make=True))
        finally:
            os.close(parent)
        assert (tmp_path / "made").stat().st_mode & 0o777 == 0o750


    def test_the_home_is_the_passwd_entrys_never_HOME(
            self, team, sandbox_worker_home, monkeypatch, tmp_path):
        monkeypatch.setenv("HOME", str(tmp_path / "elsewhere"))
        assert REAL_PASSWD_HOME() == Path(pwd.getpwuid(os.getuid()).pw_dir)
        assert REAL_PASSWD_HOME() != tmp_path / "elsewhere"
        assert ws.record(team, session(), ws.REFUSED)
        assert (worker.state_dir(team, sandbox_worker_home) / ws.SESSIONS
                / session().key).is_file()
        # The record holds whatever HOME a command sets (attack 1, M1).
        looked = []
        code, out, _ = run(team, None, look=lambda: looked.append(1) or TASK)
        assert (code, out.splitlines()) == (ww.FOR_GOOD, [
            ws.stopped_words(team, ws.SEAT_BELT), ww.FOR_GOOD_WORDS])
        assert looked == []

    def test_a_pass_never_replaces_a_refusal(self, team, home):
        assert ws.record(team, session(), ws.REFUSED, home=home)
        assert not ws.record(team, session(), ws.PASSED, home=home)
        assert ws.refused(team, session(), home=home) == ws.SEAT_BELT
        folder = worker.state_dir(team, home) / ws.SESSIONS
        assert sorted(p.name for p in folder.iterdir()) == [session().key]
        assert ws.record(team, session(9003009), ws.PASSED, home=home)
        assert ws.record(team, session(9003009), ws.REFUSED, home=home)
        assert ws.refused(team, session(9003009), home=home) == ws.SEAT_BELT

    def test_a_refusal_written_meanwhile_holds(self, team, home, monkeypatch):
        real = ws.record

        def racing(team_dir, who, verdict, **kw):
            real(team_dir, who, ws.REFUSED, **kw)  # another wait, first
            return real(team_dir, who, verdict, **kw)
        monkeypatch.setattr(ws, "record", racing)
        looked = []
        code, out, _ = run(team, home, look=lambda: looked.append(1) or TASK)
        assert (code, out.splitlines()) == (ww.FOR_GOOD, [
            ws.stopped_words(team, ws.SEAT_BELT), ww.FOR_GOOD_WORDS])
        assert looked == []

    def test_a_record_check_that_cannot_be_redone(self, team, home,
                                                  monkeypatch):
        monkeypatch.setattr(ws, "record", lambda *a, **k: False)
        calls = []

        def refused(*a, **k):
            calls.append(1)
            if len(calls) > 1:
                raise ws.Unknown("EMFILE")
            return ""
        monkeypatch.setattr(ws, "refused", refused)
        looked = []
        code, out, _ = run(team, home, look=lambda: looked.append(1) or TASK)
        assert (code, out.strip()) == (ww.WAKE, ww.STILL) and looked == []

    @pytest.mark.parametrize("error, answer", [
        (errno.EMFILE, "unknown"), (errno.EIO, "unknown"),
        (errno.EACCES, ""), (errno.ELOOP, ""), (errno.ENXIO, ""),
        (errno.ENOENT, None)])  # gone since it was looked up
    def test_what_an_open_error_says(self, team, home, monkeypatch, error,
                                     answer):
        self.write(team, home, session().key, b'{"belt": "passed"}')
        real = os.open

        def failing(path, *a, **k):
            if path == session().key:
                raise OSError(error, os.strerror(error))
            return real(path, *a, **k)
        monkeypatch.setattr(ws.os, "open", failing)
        if answer == "unknown":
            with pytest.raises(ws.Unknown):
                ws.belt(team, session(), home=home)
        else:
            assert ws.belt(team, session(), home=home) == answer

    def test_a_read_error_is_unknown(self, team, home, monkeypatch):
        self.write(team, home, session().key, b'{"belt": "passed"}')
        monkeypatch.setattr(ws.os, "read", lambda *a: (_ for _ in ()).throw(
            OSError(errno.EIO, "io")))
        with pytest.raises(ws.Unknown):
            ws.belt(team, session(), home=home)

    def test_a_file_nobody_may_read_is_no_record(self, team, home):
        folder = self.write(team, home, session().key, b'{"belt": "passed"}')
        (folder / session().key).chmod(0)
        try:
            assert ws.refused(team, session(), home=home) == ws.UNREAD
        finally:
            (folder / session().key).chmod(0o600)

    def test_a_refused_session_writes_no_lease(self, team, home):
        run(team, home, tools="Bash,NotReviewed")
        run(team, home, tools=None)
        assert not (team / "journal" / ww.LEASES).exists()


# ------------------------------------------------------------ the session


SERVER, SESSION_PID, OTHER, SHELL, ME = 9003000, 9003001, 9003005, 9003002, 9003003


def unit_of(team: Path) -> str:
    return worker.unit_name(team)


def tree(proc, team: Path, *, me_unit: bool = True) -> None:
    unit = unit_of(team)
    proc.add(SERVER, "claude", ppid=1, starttime=600, unit=unit,
             argv=["claude", "remote-control"])
    cwd = proc.root / str(SERVER) / "cwd"
    if not cwd.is_symlink():
        cwd.symlink_to(worker.worker_dir(team.resolve()))
    proc.add(SESSION_PID, "claude", ppid=SERVER, starttime=700, unit=unit)
    proc.add(OTHER, "claude", ppid=SERVER, starttime=710, unit=unit)
    proc.add(SHELL, "bash", ppid=SESSION_PID, starttime=800, unit=unit)
    proc.add(ME, "tigerharness", ppid=SHELL, starttime=900,
             unit=unit if me_unit else "claude-rc-team.service")


def systemd(main: str = str(SERVER), code: int = 0):
    calls = []

    def runner(args, timeout=0):
        calls.append(args)
        return subprocess.CompletedProcess(args, code, main + "\n", "")
    runner.calls = calls
    return runner


class TestTheSession:
    def test_found_from_its_own_parents(self, team, sandbox_proc):
        tree(sandbox_proc, team)
        runner = systemd()
        found = ws.find(team, start_pid=ME, runner=runner)
        assert found == ws.Session(SESSION_PID, 700, sandbox_proc.boot_id)
        assert runner.calls == [["show", "-p", "MainPID", "--value",
                                 unit_of(team)]]

    def test_claude_pid_names_nothing(self, team, sandbox_proc, monkeypatch):
        tree(sandbox_proc, team)
        for pid in (OTHER, SERVER, SHELL, ME):
            monkeypatch.setenv("CLAUDE_PID", str(pid))
            assert ws.find(team, start_pid=ME, runner=systemd()).pid == SESSION_PID

    def test_a_refusal_lands_on_its_own_session(self, team, home, sandbox_proc,
                                                monkeypatch):
        tree(sandbox_proc, team)
        monkeypatch.setenv("CLAUDE_PID", str(OTHER))
        mine = ws.find(team, start_pid=ME, runner=systemd())
        run(team, home, tools="Bash,NotReviewed", who=mine)
        other = ws.Session(OTHER, 710, sandbox_proc.boot_id)
        assert ws.refused(team, mine, home=home) == ws.SEAT_BELT
        assert ws.refused(team, other, home=home) == ""

    def test_outside_the_unit_it_is_no_worker(self, team, sandbox_proc):
        tree(sandbox_proc, team, me_unit=False)
        with pytest.raises(ws.NotAWorker, match="does not run inside"):
            ws.find(team, start_pid=ME, runner=systemd())

    def test_another_teams_unit_is_not_this_ones(self, team, tmp_path,
                                                 sandbox_proc):
        tree(sandbox_proc, team)
        with pytest.raises(ws.NotAWorker):
            ws.find(tmp_path / "other", start_pid=ME, runner=systemd())

    def test_a_team_of_the_same_name_elsewhere(self, team, tmp_path,
                                               sandbox_proc):
        tree(sandbox_proc, team)
        twin = tmp_path / "elsewhere" / team.name
        (twin / "journal").mkdir(parents=True)
        assert unit_of(twin) == unit_of(team)
        with pytest.raises(ws.NotAWorker, match="does not serve"):
            ws.find(twin, start_pid=ME, runner=systemd())
        assert ws.find(team, start_pid=ME, runner=systemd()).pid == SESSION_PID

    def test_a_server_whose_folder_cannot_be_read(self, team, sandbox_proc):
        tree(sandbox_proc, team)
        (sandbox_proc.root / str(SERVER) / "cwd").unlink()
        with pytest.raises(ws.NotAWorker, match="does not serve"):
            ws.find(team, start_pid=ME, runner=systemd())

    @pytest.mark.parametrize("main, code", [
        ("0", 0), ("", 0), ("1", 0)])
    def test_no_main_process(self, team, sandbox_proc, main, code):
        tree(sandbox_proc, team)
        with pytest.raises(ws.NotAWorker):
            ws.find(team, start_pid=ME, runner=systemd(main, code))

    @pytest.mark.parametrize("main", ["x1", "MainPID=9003000", "٣٠٠٠", "9" * 11])
    def test_an_answer_that_is_no_number_is_no_refusal(
            self, team, sandbox_proc, main):
        tree(sandbox_proc, team)
        with pytest.raises(ws.Unknown, match="names no process"):
            ws.find(team, start_pid=ME, runner=systemd(main, 0))

    def test_a_server_still_in_the_old_folder(self, team, sandbox_proc):
        """Not restarted since an ``install`` that moved it: a chat with a
        task can still run ``worker done``."""
        tree(sandbox_proc, team)
        cwd = sandbox_proc.root / str(SERVER) / "cwd"
        cwd.unlink()
        cwd.symlink_to(team / ".worker")
        assert ws.find(team, start_pid=ME, runner=systemd()).pid == SESSION_PID

    def test_no_systemctl_on_this_computer(self, team, sandbox_proc):
        tree(sandbox_proc, team)

        def runner(args, timeout=0):
            raise FileNotFoundError(2, "No such file", "systemctl")
        with pytest.raises(ws.NotAWorker, match="no main process"):
            ws.find(team, start_pid=ME, runner=runner)

    def test_a_child_of_the_server_that_is_no_session(self, team, sandbox_proc):
        tree(sandbox_proc, team)
        sandbox_proc.add(SHELL, "bash", ppid=SERVER, starttime=800,
                         unit=unit_of(team))
        with pytest.raises(ws.NotAWorker, match="no session"):
            ws.find(team, start_pid=ME, runner=systemd())

    def test_a_session_outside_the_unit(self, team, sandbox_proc):
        tree(sandbox_proc, team)
        sandbox_proc.add(SESSION_PID, "claude", ppid=SERVER, starttime=700,
                         unit="other.service")
        with pytest.raises(ws.NotAWorker, match="no session"):
            ws.find(team, start_pid=ME, runner=systemd())

    def test_a_dead_session(self, team, sandbox_proc):
        tree(sandbox_proc, team)
        sandbox_proc.add(SESSION_PID, "claude", ppid=SERVER, starttime=700,
                         unit=unit_of(team), state="Z")
        with pytest.raises(ws.NotAWorker):
            ws.find(team, start_pid=ME, runner=systemd())

    def test_the_server_itself_is_no_session(self, team, sandbox_proc):
        tree(sandbox_proc, team)
        sandbox_proc.add(ME, "tigerharness", ppid=SERVER, starttime=900,
                         unit=unit_of(team))
        with pytest.raises(ws.NotAWorker):
            ws.find(team, start_pid=SERVER, runner=systemd())
        with pytest.raises(ws.NotAWorker):
            ws.find(team, start_pid=ME, runner=systemd())

    def test_a_chain_that_never_reaches_the_server(self, team, sandbox_proc):
        tree(sandbox_proc, team)
        sandbox_proc.add(SHELL, "bash", ppid=1, starttime=800,
                         unit=unit_of(team))
        with pytest.raises(ws.NotAWorker, match="no session"):
            ws.find(team, start_pid=ME, runner=systemd())

    def test_a_boot_id_of_another_shape(self, team, tmp_path, monkeypatch):
        from tests.journal.fakeproc import FakeProc
        from tigerharness.journal import owner

        fake = FakeProc(tmp_path / "proc2", boot_id="not a boot id")
        monkeypatch.setattr(owner, "PROC_ROOT", fake.root)
        tree(fake, team)
        with pytest.raises(ws.NotAWorker, match="boot"):
            ws.find(team, start_pid=ME, runner=systemd())

    def test_alive(self, team, sandbox_proc):
        tree(sandbox_proc, team)
        mine = ws.find(team, start_pid=ME, runner=systemd())
        assert ws.alive(mine)
        sandbox_proc.add(SESSION_PID, "claude", ppid=SERVER, starttime=701)
        assert not ws.alive(mine)
        sandbox_proc.add(SESSION_PID, "claude", ppid=SERVER, starttime=700,
                         state="Z")
        assert not ws.alive(mine)
        sandbox_proc.kill(SESSION_PID)
        assert not ws.alive(mine)

    def test_a_wait_outside_the_worker_records_nothing(self, team, home,
                                                       monkeypatch):
        monkeypatch.setenv("HOME", str(home))
        out = io.StringIO()
        assert ww.main(team, "Bash,NotReviewed", out=out) == ww.REFUSED
        assert out.getvalue().startswith("Not a worker: this command does not "
                                         "run inside")
        assert out.getvalue().rstrip().endswith("Don't start the wait again.")
        assert state_files(home) == []
        assert not (team / "journal" / ww.LEASES).exists()

    def test_main_finds_its_own_session_whatever_claude_pid_says(
            self, team, sandbox_proc, monkeypatch):
        from tigerharness import systemd as sd

        tree(sandbox_proc, team)
        monkeypatch.setattr(sd, "_systemctl", systemd())
        monkeypatch.setattr(ws.os, "getpid", lambda: ME)
        got = []
        monkeypatch.setattr(ww, "wait", lambda team_dir, who, **k: got.append(who) or 0)
        for pid in (OTHER, SERVER, SHELL, ME, 0):
            monkeypatch.setenv("CLAUDE_PID", str(pid))
            assert ww.main(team, GOOD, env={}) == 0
        assert {who.pid for who in got} == {SESSION_PID}

    @pytest.mark.parametrize("how", ["late", "failed", "not started"])
    def test_a_systemd_that_does_not_answer_is_no_refusal(
            self, team, sandbox_proc, monkeypatch, how):
        from tigerharness import systemd as sd

        def slow(args, timeout=0):
            if how == "failed":
                return subprocess.CompletedProcess(args, 1, "", "no bus")
            if how == "not started":
                raise BlockingIOError(11, "fork")
            raise subprocess.TimeoutExpired(args, timeout)
        tree(sandbox_proc, team)
        with pytest.raises(ws.Unknown):
            ws.main_pid("x.service", slow)
        monkeypatch.setattr(sd, "_systemctl", slow)
        monkeypatch.setattr(ws.os, "getpid", lambda: ME)
        monkeypatch.setattr(ww, "wait", lambda *a, **k: pytest.fail("waited"))
        clock = Clock()
        out = io.StringIO()
        assert ww.main(team, GOOD, env={}, out=out, clock=clock,
                       sleep=clock.sleep) == 0
        assert out.getvalue().strip() == ww.STILL
        assert clock.now == 90 * 60 and max(clock.slept) <= 60

    @pytest.mark.parametrize("code, took, held", [
        (2, 0, 20), (1, 3, 17), (3, 0, 20), (2, 20, 0), (2, 600, 0),
        (0, 0, 0)])
    def test_an_early_end_is_held_so_its_notice_is_a_turn_of_its_own(
            self, team, monkeypatch, code, took, held):
        clock, out = Clock(), io.StringIO()
        monkeypatch.setattr(ws, "find", lambda team_dir: session())

        def quick(*a, out, **k):
            clock.now += took
            print("its words", file=out)
            return code
        monkeypatch.setattr(ww, "wait", quick)
        assert ww.main(team, GOOD, env={}, out=out, clock=clock,
                       sleep=clock.sleep) == (0 if code == 2 else code)
        assert clock.slept == ([held] if held else [])
        assert out.getvalue() == "its words\n"

    def test_one_that_breaks_is_held_too(self, team, monkeypatch, caplog):
        def broken(team_dir):
            raise RuntimeError("a task's text")
        clock = Clock()
        monkeypatch.setattr(ws, "find", broken)
        with pytest.raises(RuntimeError):
            ww.main(team, GOOD, env={}, out=io.StringIO(), clock=clock,
                    sleep=clock.sleep)
        assert clock.slept == [20]
        assert "it broke (RuntimeError)" in caplog.text

    def test_main_hands_its_session_and_id_on(self, team, monkeypatch):
        got = {}
        monkeypatch.setattr(ws, "find", lambda team_dir: session())
        monkeypatch.setattr(ww, "wait", lambda *a, **k: got.update(k) or 7)
        assert ww.main(team, "Bash", skip=[TASK], env={
            "CLAUDE_CODE_SESSION_ID": f" {SID} "}) == 7
        assert got["session_id"] == SID and got["tools"] == "Bash"
        assert got["skip"] == frozenset({TASK})

    def test_the_cli(self, team, monkeypatch):
        got = []
        monkeypatch.setattr(ww, "main", lambda t, tools, skip: got.append(
            (t, tools, skip)) or 3)
        assert worker.main(["wait", "--team-dir", str(team), "--tools",
                            "Bash,Read", "--skip", TASK, "--skip", TASK2]) == 3
        assert got == [(team.resolve(), "Bash,Read", [TASK, TASK2])]


# ------------------------------------------------------------ the journal


def _task(paths: JournalPaths, tid: str, *, state: State = State.PENDING,
          owner=None, updated_at: str = OLD, important: bool = False,
          after: list[str] | None = None) -> None:
    s = Status(id=tid, title=f"Task {tid}", kind="task", persona="P",
               state=state, sessions=0 if state is State.PENDING else 1,
               max_sessions=5, created_at=OLD, updated_at=updated_at,
               session_ref="tok" if owner is not None else None,
               owner=owner, after=list(after or []))
    folder = paths.active / tid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "status.json").write_text(s.to_json())
    if important:
        (folder / "important.json").write_text("{}")


NOW = 1_800_000_000.0


class TestIdleSince:
    """A lease with no task keeps since when the session has had none, so
    ``worker status`` can say it over many waits."""

    def lease(self, team: Path) -> str:
        return ww.read_lease(team, f"{SID}.json")["waiting_since"]

    def test_kept_over_waits_and_new_after_a_task(self, team):
        ww.write_lease(team, session(), SID, 1000.0)
        ww.write_lease(team, session(), SID, 9000.0)
        assert self.lease(team) == "1970-01-01T00:16:40+00:00"
        ww.write_lease(team, session(), SID, 9500.0, task=TASK, taken_at=9500.0)
        ww.write_lease(team, session(), SID, 9900.0)
        assert self.lease(team) == "1970-01-01T02:45:00+00:00"
        ww.write_lease(team, session(starttime=701), SID, 9999.0)  # another
        assert self.lease(team) == "1970-01-01T02:46:39+00:00"

    @pytest.mark.parametrize("text", ["{", "[]", "{}", "x" * 5000])
    def test_a_lease_that_says_nothing(self, team, text):
        ww.write_lease(team, session(), SID, 1000.0)
        path = team / "journal" / ww.LEASES / f"{SID}.json"
        path.write_text(text)
        assert ww.idle_since(ww.read_lease(team, path.name), session()) is None
        ww.write_lease(team, session(), SID, 9900.0)
        assert self.lease(team) == "1970-01-01T02:45:00+00:00"

    def test_a_time_that_is_none(self):
        me = session()
        assert ww.idle_since({"pid": me.pid, "starttime": me.starttime,
                              "boot_id": me.boot_id, "waiting_since": 5},
                             me) is None


class TestTheLook:
    def paths(self, team: Path) -> JournalPaths:
        return JournalPaths(team / "journal")

    def test_nothing_due(self, team):
        assert ww.due_task(self.paths(team), NOW) is None

    def test_pending_oldest_first_important_first(self, team):
        p = self.paths(team)
        _task(p, TASK)
        _task(p, TASK2)
        assert ww.due_task(p, NOW) == TASK
        _task(p, TASK3, important=True)
        assert ww.due_task(p, NOW) == TASK3

    def test_resumable_before_pending(self, team):
        p = self.paths(team)
        _task(p, TASK)
        _task(p, TASK2, state=State.IN_PROGRESS)
        assert ww.due_task(p, NOW) == TASK2

    def test_the_teams_limit(self, team, sandbox_proc):
        """Workers and drives together; the Operator's own chat's claim
        does not count, nor do the computer's drive slots."""
        p = self.paths(team)
        for pid, tid, unit in ((9004242, TASK, "claude-worker-team.service"),
                               (9004243, TASK2, "claude-rc-team.service")):
            _task(p, tid, state=State.IN_PROGRESS,
                  owner=sandbox_proc.add(pid, "claude", unit=unit))
        _task(p, TASK3)
        said = []
        assert ww.due_now(p, NOW, at_limit=lambda: said.append(1)) is None
        assert said == [1] and ww.due_task(p, NOW) is None
        board.write_parallel(p, 2)
        assert ww.due_now(p, NOW, at_limit=lambda: said.append(1)) == TASK3
        assert said == [1]

    def test_the_limit_holds_for_a_task_to_resume_too(self, team, sandbox_proc):
        p = self.paths(team)
        _task(p, TASK, state=State.IN_PROGRESS, owner=sandbox_proc.add(
            9004242, "claude", unit="claude-drive-team@t.service"))
        _task(p, TASK2, state=State.IN_PROGRESS)
        assert ww.due_task(p, NOW) is None

    def test_a_limit_that_cannot_be_read_hands_out_nothing(self, team, caplog):
        p = self.paths(team)
        _task(p, TASK)
        board.board_file(p).write_text("{}")
        with pytest.raises(ww.LookFailed, match="limit cannot be read"):
            ww.due_now(p, NOW)
        assert ww.due_task(p, NOW) is None

    def test_the_wait_says_the_limit_once_and_goes_on(
            self, team, home, sandbox_proc):
        p = self.paths(team)
        owner = sandbox_proc.add(9004242, "claude",
                                 unit="claude-worker-team.service")
        _task(p, TASK, state=State.IN_PROGRESS, owner=owner)
        _task(p, TASK2)
        clock = Clock()

        def sleep(seconds):
            clock.sleep(seconds)
            if len(clock.slept) == 3:
                sandbox_proc.kill(9004242)  # its task shows as crashed: free
        out = io.StringIO()
        assert ww.wait(team, session(), tools=GOOD, out=out, home=home,
                       alive=lambda: True, holds=lambda: None,
                       held_back=lambda: "", clock=clock, sleep=sleep,
                       epoch=lambda: NOW) == ww.WAKE
        assert out.getvalue().splitlines() == [ww.FULL, ww.due_words(TASK)]
        assert len(clock.slept) == 3

    def test_waiting_paused_and_blocked_are_never_due(self, team):
        p = self.paths(team)
        _task(p, TASK, state=State.BLOCKED)
        _task(p, TASK2, state=State.PAUSED)
        _task(p, TASK3, after=[TASK])
        assert ww.due_task(p, NOW) is None

    def test_nothing_at_the_usage_line(self, team):
        p = self.paths(team)
        _task(p, TASK)
        assert ww.due_task(p, NOW, paused=lambda paths, now: "") == TASK
        assert ww.due_task(p, NOW, paused=lambda paths, now: "at the line") is None

    def test_nothing_with_a_line_that_cannot_be_used(self, team):
        from tigerharness import usage_guard

        p = self.paths(team)
        _task(p, TASK)

        def bad(paths, now):
            raise usage_guard.LineError("bad line")

        def broken(paths, now):
            raise RuntimeError("?")
        assert ww.due_task(p, NOW, paused=bad) is None
        assert ww.due_task(p, NOW, paused=broken) is None

    def test_the_real_usage_lines(self, team, sandbox_usage):
        from tests.conftest import usage_answer

        p = self.paths(team)
        _task(p, TASK)
        assert ww.due_task(p, NOW) == TASK
        sandbox_usage.out = usage_answer(five_hour=99.0)
        assert ww.due_task(p, NOW + 3600) is None

    def test_the_lines_are_read_only_when_work_is_due(self, team):
        called = []
        assert ww.due_task(self.paths(team), NOW, paused=lambda *a: called.append(1)) is None
        assert called == []

    def test_nothing_while_an_entry_cannot_be_read(self, team):
        p = self.paths(team)
        _task(p, TASK)
        (p.active / TASK2).mkdir()
        (p.active / TASK2 / "status.json").write_text("{")
        assert ww.due_task(p, NOW) is None

    def test_nothing_after_a_billing_refusal(self, team):
        p = self.paths(team)
        _task(p, TASK)
        marker = p.root / ".billing-refused"
        os.mkfifo(marker)  # never opened: a FIFO cannot hang the look
        os.utime(marker, (NOW - 60, NOW - 60))
        assert ww.due_task(p, NOW) is None
        os.utime(marker, (NOW - 25 * 3600,) * 2)
        assert ww.due_task(p, NOW) == TASK

    def test_a_journal_that_cannot_be_read(self, team, monkeypatch):
        p = self.paths(team)
        _task(p, TASK)
        monkeypatch.setattr(ww, "sweep", lambda *a, **k: (_ for _ in ()).throw(
            OSError("no")))
        assert ww.due_task(p, NOW) is None
        assert ww.held_by(p, session()) is None

    def test_a_due_task_without_an_ids_shape(self, team, caplog):
        p = self.paths(team)
        _task(p, "do-this-now")
        assert ww.due_task(p, NOW) is None
        assert "do-this-now" not in caplog.text
        assert "1 due task(s) have no task id's shape" in caplog.text
        _task(p, TASK)
        assert ww.due_task(p, NOW) == TASK

    def test_a_resumable_task_without_an_ids_shape_hides_none(self, team):
        p = self.paths(team)
        _task(p, "fix-login", state=State.IN_PROGRESS)
        _task(p, TASK)
        assert ww.due_task(p, NOW) == TASK

    @pytest.mark.parametrize("text, ok", [
        (TASK, True), ("20261224-a-0a1b2c3d", True), ("2026122-x-0a1b2c3d", False),
        ("20261224-x-0a1b2c3g", False), ("20261224--0a1b2c3d", False),
        ("20261224-0a1b2c3d", False), ("x" * 81, False), (None, False),
        ("20261224-X-0a1b2c3d", False), ("20261224-x y-0a1b2c3d", False)])
    def test_the_id_shape(self, text, ok):
        assert ww.is_task_id(text) is ok

    def test_a_skipped_task_that_comes_back_hides_no_other(self, team):
        p = self.paths(team)
        _task(p, TASK)
        _task(p, TASK2, state=State.IN_PROGRESS)  # resumable: it came back
        assert ww.due_task(p, NOW) == TASK2
        assert ww.due_task(p, NOW, skip=frozenset({TASK2})) == TASK
        assert ww.due_task(p, NOW, skip=frozenset({TASK})) == TASK2
        assert ww.due_task(p, NOW, skip=frozenset({TASK, TASK2})) is None

    def test_a_skipped_task_is_left_out(self, team, home):
        p = self.paths(team)
        _task(p, TASK)
        _task(p, TASK2)
        assert ww.due_task(p, NOW, skip=frozenset({TASK})) == TASK2
        assert ww.due_task(p, NOW, skip=frozenset({TASK, TASK2})) is None
        # The wait passes its skips to its look: a take that keeps refusing
        # costs no turn a minute (Sakuragi, attack 1, M2).
        out = io.StringIO()
        clock = Clock()
        code = ww.wait(team, session(), tools=GOOD, out=out, home=home,
                       skip=frozenset({TASK}), alive=lambda: True,
                       holds=lambda: None, clock=clock, sleep=clock.sleep,
                       epoch=lambda: NOW)
        assert (code, out.getvalue().strip()) == (ww.WAKE, ww.due_words(TASK2))

    def test_held_by_the_session_by_its_claim(self, team, sandbox_proc):
        p = self.paths(team)
        mine = sandbox_proc.add(SESSION_PID, "claude", ppid=SERVER, starttime=700)
        _task(p, TASK, state=State.IN_PROGRESS, owner=mine)
        _task(p, TASK2, state=State.IN_PROGRESS, owner=sandbox_proc.other())
        who = ws.Session(SESSION_PID, 700, sandbox_proc.boot_id)
        assert ww.held_by(p, who) == TASK
        assert ww.held_by(p, ws.Session(SESSION_PID, 701, sandbox_proc.boot_id)) is None
        assert ww.held_by(p, ws.Session(SESSION_PID, 700,
                                        "1f0e0d0c-0b0a-4908-8706-050403020100")) is None

    def test_a_session_that_holds_a_task_is_refused(self, team, home):
        code, out, clock = run(team, home, holds=lambda: TASK)
        assert code == ww.REFUSED
        assert out.strip() == ww.HOLDS.format(id=TASK)
        assert clock.slept == []
        code, out, _ = run(team, home, holds=lambda: "a sentence")
        assert code == ww.REFUSED and "sentence" not in out
        assert out.strip() == ww.HOLDS_ODD

    def test_a_list_given_while_a_task_is_held_is_not_judged(self, team,
                                                            home):
        # No verdict yet (the first pass was never written), and a helper
        # of the task runs a wait with a list of its own (Akagi, review).
        for tools in ("Bash,NotReviewed", None):
            code, out, _ = run(team, home, tools=tools, holds=lambda: TASK)
            assert (code, out.strip()) == (ww.REFUSED,
                                           ww.HOLDS.format(id=TASK))
        assert ws.belt(team, session(), home=home) is None
        code, out, _ = run(team, home, look=lambda: TASK)
        assert (code, out.strip()) == (ww.WAKE, ww.due_words(TASK))

    def test_the_default_look_and_hold_read_the_teams_journal(
            self, team, home, sandbox_proc):
        p = self.paths(team)
        _task(p, TASK)
        out = io.StringIO()
        clock = Clock()
        mine = ws.Session(SESSION_PID, 700, sandbox_proc.boot_id)
        sandbox_proc.add(SESSION_PID, "claude", ppid=SERVER, starttime=700)
        code = ww.wait(team, mine, tools=GOOD, out=out, home=home,
                       clock=clock, sleep=clock.sleep, epoch=lambda: NOW)
        assert code == ww.WAKE and out.getvalue().strip() == ww.due_words(TASK)
        sandbox_proc.kill(SESSION_PID)
        out = io.StringIO()
        assert ww.wait(team, mine, tools=GOOD, out=out, home=home,
                       look=lambda: None, clock=clock, sleep=clock.sleep,
                       epoch=lambda: NOW) == ww.GONE


# ------------------------------------------------------------ the lease


class TestTheLease:
    def lease(self, team: Path) -> Path:
        return team / "journal" / ww.LEASES / f"{SID}.json"

    def test_written_at_each_wait(self, team, home):
        run(team, home, minutes=1)
        data = json.loads(self.lease(team).read_text())
        assert data == {"pid": 9003001, "starttime": 700,
                        "boot_id": session().boot_id,
                        "waiting_since": "2027-01-15T08:00:00+00:00",
                        "task": None, "taken_at": None}
        assert self.lease(team).stat().st_mode & 0o777 == 0o600

    @pytest.mark.parametrize("sid", ["", "../../x", "a" * 36, SID.upper()])
    def test_no_lease_without_a_session_ids_shape(self, team, home, sid):
        code, _, _ = run(team, home, minutes=1, sid=sid)
        assert code == ww.WAKE
        assert not (team / "journal" / ww.LEASES).exists()

    def plant(self, team: Path, tmp_path: Path, kind: str) -> Path:
        leases = team / "journal" / ww.LEASES
        target = tmp_path / "target"
        target.write_text("theirs")
        if kind.startswith("folder-"):
            if kind == "folder-file":
                leases.write_text("x")
            elif kind == "folder-fifo":
                os.mkfifo(leases)
            else:
                (tmp_path / "away").mkdir()
                leases.symlink_to(tmp_path / "away")
            return target
        leases.mkdir()
        lease = self.lease(team)
        if kind == "fifo":
            os.mkfifo(lease)
        elif kind == "dir":
            lease.mkdir()
            (lease / "x").write_text("x")
        elif kind == "link":
            lease.symlink_to(target)
        elif kind == "hardlink":
            os.link(target, lease)
        elif kind == "huge":
            with open(lease, "wb") as f:
                f.truncate(1 << 30)
        elif kind == "many":
            for n in range(2000):
                (leases / f"{n}.json").write_text("{")
        return target

    @pytest.mark.parametrize("kind", [
        "fifo", "dir", "link", "hardlink", "huge", "many", "folder-file",
        "folder-fifo", "folder-link"])
    def test_a_planted_lease_cannot_hang_or_crash_the_wait(
            self, team, home, tmp_path, kind):
        target = self.plant(team, tmp_path, kind)
        got: list = []
        thread = threading.Thread(
            target=lambda: got.append(run(team, home, minutes=1)), daemon=True)
        thread.start()
        thread.join(20)
        assert not thread.is_alive(), "the wait hung on a planted lease"
        assert got and got[0][0] == ww.WAKE and got[0][1].strip() == ww.STILL
        assert target.read_text() == "theirs"
        if kind == "folder-link":
            assert list((tmp_path / "away").iterdir()) == []
        if kind in ("fifo", "link", "hardlink", "huge"):
            assert json.loads(self.lease(team).read_text())["pid"] == 9003001

    def test_a_journal_that_is_a_link(self, team, home, tmp_path):
        (team / "journal" / "active").rmdir()
        (team / "journal").rmdir()
        (tmp_path / "j").mkdir()
        (team / "journal").symlink_to(tmp_path / "j")
        assert not ww.write_lease(team, session(), SID, NOW)
        assert list((tmp_path / "j").iterdir()) == []


# ------------------------------------------------------------ the skill


class TestTheSkill:
    def text(self) -> str:
        return "\n".join(line.strip().removeprefix(">") for line in
                         SKILL.read_text(encoding="utf-8").splitlines())

    def test_examples_hold_the_same_file(self):
        assert EXAMPLE.read_bytes() == SKILL.read_bytes()

    def test_it_names_every_line_the_wait_ends_with(self):
        text = " ".join(self.text().split())
        for line in (ww.STILL, ww.FOR_GOOD_WORDS,
                     "Task `<id>` is due: claim it with `tigerharness worker "
                     "take <id>`.", "Name the tools first:",
                     "This session still holds task `<id>`:", "Not a worker:"):
            assert line in text, line
        assert ww.due_words("<id>") in text
        assert ww.NAME_TOOLS.startswith("Name the tools first:")
        assert ww.HOLDS.startswith("This session still holds task `{id}`:")
        assert ww.NOT_A_WORKER.startswith("Not a worker:")

    def test_it_stops_on_a_refusal_for_good(self):
        text = " ".join(self.text().split())
        part = text.split(f'"{ww.FOR_GOOD_WORDS}"', 1)[1].split("- \"", 1)[0]
        assert "stop for good" in part and "Start no wait" in part
        assert "the `Stopped: ...` line it printed just above" in part
        assert ws.stopped_words(Path("/t"), ws.SEAT_BELT).startswith("Stopped: ")

    def test_the_wait_keeps_to_the_background_limits(self):
        text = " ".join(self.text().split())
        assert "`run_in_background: true` and `timeout: 6000000`" in text
        assert "end your turn with exactly one line: `Waiting for work.`" in text
        assert "--tools" in text and "deferred ones too" in text

    def test_the_hand_off_is_in_the_foreground(self):
        text = " ".join(self.text().split())
        assert ('`subagent_type: "worker-task"` and `run_in_background: '
                'false`') in text
        assert ("Use the drive-journal skill to work task `<id>`: claim it and "
                "work it until it is done, blocked or needs input, then stop."
                ) in text
        assert "tigerharness worker take <id>" in text
        assert "tigerharness worker done <id>" in text

    def test_a_refused_take_is_skipped_after(self):
        text = " ".join(self.text().split())
        take = text.split("**Take:**", 1)[1].split("**Hand it over**", 1)[0]
        assert ("When the line names `--skip <id>`, add `--skip <id>` for "
                "that task from now on") in take
        from tigerharness import worker_take
        assert "`--skip {id}`" in worker_take.SKIP
        assert all("--skip" not in line for line in (
            worker_take.NOT_FREE, worker_take.HELD_BACK, worker_take.BILLING,
            worker_take.CANNOT_TELL, worker_take.NOT_ITS_OWN))
        assert "Skip no other" in take
        assert "--skip <id> ..." in text

    def test_a_silent_end_is_tried_once_more(self):
        text = " ".join(self.text().split())
        line = text.split("- Nothing (it ends with no line", 1)[1].split(
            "- \"Not a worker", 1)[0]
        assert "step 1 once more" in line
        assert "`Stopped: the wait cannot find this session.`" in line

    def test_the_operator_never_restarts_a_refused_wait(self):
        text = " ".join(self.text().split())
        rule = text.split("The Operator writes in this chat?", 1)[1]
        assert f'unless a wait said "{ww.FOR_GOOD_WORDS}"' in rule

    def test_its_description_is_short_and_names_no_team_file(self):
        head = self.text().split("---")[1]
        description = head.split("description:", 1)[1].strip()
        assert len(description) <= 250, len(description)
        assert "knowledge/" not in self.text()

    def test_it_is_installed_with_the_others(self, tmp_path):
        from tigerharness.init import install_bundled_skills

        team = tmp_path / "t"
        team.mkdir()
        install_bundled_skills(team)
        assert (team / ".claude" / "skills" / "worker" / "SKILL.md"
                ).read_bytes() == SKILL.read_bytes()
