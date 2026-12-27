"""What is due by vendor, and who hears of trouble (ADR 0019, section 10,
step F3)."""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

import pytest

from tests.conftest import usage_answer
from tests.journal.test_cli import _seed
from tests.test_drive_timer import FakeSlack
from tigerharness import drive_slots, drive_timer as dt, vendor_waits as vw
from tigerharness import usage_guard as ug, vendor_trial, vendors
from tigerharness.journal import cli, cost, due
from tigerharness.journal.models import State, Status
from tigerharness.journal.paths import JournalPaths
from tigerharness.vendors.answers import Problem
from tigerharness.vendors.billing import BillingCheck

NOW = 1_800_000_000.0
HOUR, DAY = 3600.0, 86_400.0
GATE = {"SERVICE_RESULT": "exit-code"}
PASSED = {"SERVICE_RESULT": "success", "EXIT_CODE": "exited",
          "EXIT_STATUS": "0"}


class Mate:
    """The made-up vendor's state, as its adapter answers."""

    used = 10.0
    found: object = "here"
    bill = BillingCheck()
    problems: tuple[Problem, ...] = ()


@pytest.fixture
def mate(sandbox_usage, made_up_vendor) -> Mate:
    from tigerharness.vendors.answers import Found

    it = Mate()
    sandbox_usage.out = usage_answer(10, 10, resets_at=None)
    it.claude = sandbox_usage
    made_up_vendor(
        plan="Made", limits=lambda: (ug.Limit("5-hour", it.used),),
        find=lambda: Found("/bin/madeup", "1") if it.found else None,
        billing=lambda *a, **k: it.bill,
        ready=lambda team, words: list(it.problems))
    return it


@pytest.fixture
def paths(tmp_path: Path, mate) -> JournalPaths:
    team = (tmp_path / "Tigers").resolve()
    (team / "configs").mkdir(parents=True)
    found = JournalPaths(root=team / "journal").ensure()
    roster(found)
    return found


def roster(paths: JournalPaths, bo: str = "made-up") -> None:
    (paths.root.parent / "configs" / "personas.yaml").write_text(
        "personas:\n  - name: Ada\n  - name: Bo\n"
        + (f"    vendor: {bo}\n" if bo else ""))


def tasks(paths: JournalPaths) -> None:
    _seed(paths, "a1", persona="Ada")
    _seed(paths, "b1", persona="Bo")


def look(paths: JournalPaths, now: float = NOW) -> due.DueCheck:
    return due.check(paths, paths.root.parent, now=now)


def out(monkeypatch, on: bool = True) -> None:
    """Claude is signed out, or not."""
    if on:
        monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    else:
        monkeypatch.delenv("CLAUDE_CODE_USE_BEDROCK")


SIGNED_OUT = BillingCheck(login=("no login",))


# ------------------------------------------------------------ the exit code


@pytest.mark.parametrize("claude, made_up, code, starts", [
    ("ok", "ok", 0, ["a1", "b1"]), ("ok", "full", 0, ["a1"]),
    ("ok", "out", 0, ["a1"]), ("full", "ok", 0, ["b1"]),
    ("out", "ok", 0, ["b1"]), ("full", "full", 10, []),
    ("full", "out", 255, []), ("out", "full", 255, []),
    ("out", "out", 255, [])])
def test_each_vendor_holds_back_its_own_tasks_alone(
        paths, mate, monkeypatch, claude, made_up, code, starts) -> None:
    tasks(paths)
    if claude == "out":
        out(monkeypatch)
    mate.claude.out = usage_answer(90 if claude == "full" else 10, 10,
                                   resets_at=None)
    mate.bill = SIGNED_OUT if made_up == "out" else BillingCheck()
    mate.used = 90.0 if made_up == "full" else 10.0
    c = look(paths)
    assert (c.code, c.startable, c.actionable) == (code, starts, ["a1", "b1"])
    assert bool(c.problems()) is (code == 255)
    assert bool(c.billing) is (claude == "out")
    assert [v.free for v in c.by_vendor] == [claude == "ok", made_up == "ok"]
    assert bool(c.paused) is (code == 10)
    said = " ".join(c.problems())
    assert ("b1 cannot start (Made Up): A session here would not run" in said
            ) is (code == 255 and made_up == "out")


@pytest.mark.parametrize("how, kind, words", [
    ({"found": None}, due.NO_PROGRAM, "`madeup`, was not found. Install it"),
    ({"problems": (Problem("x-a", "a file is gone", "put it back"),
                   Problem("x-b", "one more", "do this"))}, due.UNGUARDED,
     "a file is gone. To put it right: put it back. one more. To put it "
     "right: do this."),
    ({"bill": SIGNED_OUT}, due.BILLING, "Start `madeup` and sign in"),
])
def test_what_a_teammates_vendor_lacks(paths, mate, how, kind, words) -> None:
    _seed(paths, "b1", persona="Bo")
    for name, value in how.items():
        setattr(mate, name, value)
    c = look(paths)
    assert c.code == 255 and list(c.by_vendor[0].troubles) == [kind]
    assert words in c.problems()[0]


def test_a_version_nobody_tested(paths, mate, made_up_vendor, monkeypatch,
                                 ) -> None:
    made_up_vendor(guard_seen=lambda *a: True, limits=lambda: ())
    monkeypatch.setattr(vendor_trial, "refusal", lambda a: "run the test")
    _seed(paths, "b1", persona="Bo")
    assert look(paths).by_vendor[0].troubles == {due.UNTESTED: "run the test"}
    monkeypatch.setattr(vendor_trial, "refusal", lambda a: "")
    assert look(paths).code == 0


def test_a_refused_claim_the_cap_and_an_adapter_that_fails(
        paths, mate, made_up_vendor) -> None:
    tasks(paths)
    now = time.time()
    for why, kind in ((due.NOT_THE_PLAN, due.REFUSED), (due.NO_GUARD, due.GUARD)):
        due.record_refusal(paths, SIGNED_OUT, "u", why, "made-up")
        c = look(paths, now)
        assert c.code == 0 and list(c.by_vendor[1].troubles) == [kind]
        assert "delete journal/.billing-refused-made-up;" in c.by_vendor[1].why()
    (paths.root / ".billing-refused-made-up").unlink()
    made_up_vendor()  # no limits: a cap on jobs, whose file is broken
    from tigerharness.shims import limits
    limits.cap_file().parent.mkdir(parents=True, exist_ok=True)
    limits.cap_file().write_text("{}")
    assert list(look(paths).by_vendor[1].troubles) == [due.JOBS]

    def fails(*a, **k):
        raise RuntimeError("secret")
    made_up_vendor(billing=fails)
    c = look(paths)
    assert c.code == 0 and list(c.by_vendor[1].troubles) == [due.BROKEN]
    assert "secret" not in c.by_vendor[1].why()


def test_a_login_in_use_only_waits(paths, mate, made_up_vendor, monkeypatch,
                                   ) -> None:
    from tigerharness import one_login

    made_up_vendor(login=lambda: Path("/x"),
                   billing=lambda *a: BillingCheck(unchecked=("busy",)))
    monkeypatch.setattr(one_login, "taken", lambda a: "a drive of Lions")
    _seed(paths, "b1", persona="Bo")
    c = look(paths)
    assert c.code == 10 and c.by_vendor[0].kinds() == [due.LOGIN]
    assert "a drive of Lions has it" in c.paused


def test_what_is_everybodys_stops_everybody(paths, mate, monkeypatch) -> None:
    from tigerharness import work_hours

    tasks(paths)
    (paths.active / "bad").mkdir()
    (paths.active / "bad" / "status.json").write_text("{")
    assert look(paths).code == 255 and "bad" in look(paths).problems()[0]
    shutil.rmtree(paths.active / "bad")
    ug.team_file(paths).write_text("{")
    assert look(paths).code == 255 and look(paths).usage_error
    assert look(paths).startable == []
    ug.team_file(paths).unlink()
    monkeypatch.setattr(work_hours, "closed", lambda p, now: ("too late", 1.0))
    c = look(paths)
    assert (c.code, c.paused, c.startable) == (10, "too late", [])
    monkeypatch.setattr(work_hours, "closed", lambda p, now: None)

    def broken():
        raise drive_slots.SlotError("no slots")
    monkeypatch.setattr(drive_slots, "peek", broken)
    assert (look(paths).code, look(paths).slot_error) == (255, "no slots")


def test_nothing_to_start(paths, mate, sandbox_proc) -> None:
    _seed(paths, "b0", persona="Bo", state=State.BLOCKED)
    assert (look(paths).code, look(paths).by_vendor) == (10, [])
    _seed(paths, "b2", persona="Bo", after=["gone"])
    assert look(paths).code == 255 and look(paths).stuck
    _seed(paths, "a0", persona="Ada", state=State.IN_PROGRESS,
          session_ref="t", owner=sandbox_proc.other(),
          updated_at="2026-06-02T08:00:00Z")
    _seed(paths, "b1", persona="Bo")
    assert look(paths).code == 255 and look(paths).stale


def test_an_unfinished_task_holds_back_its_own_vendor_alone(paths) -> None:
    tasks(paths)
    _seed(paths, "a0", persona="Ada", state=State.IN_PROGRESS)
    assert look(paths).startable == ["a0", "b1"]


def test_no_tool_for_a_task(paths, mate) -> None:
    roster(paths, "chatgtp")
    _seed(paths, "b1", persona="Bo")
    c = look(paths)
    assert (c.code, c.actionable) == (255, [])
    assert c.problems()[0].startswith("b1 cannot start (no tool): this ")
    _seed(paths, "a1", persona="Ada")
    assert (look(paths).code, look(paths).startable) == (0, ["a1"])


# ------------------------------------------------------------------ shown


def run(paths: JournalPaths, capsys, *words: str) -> tuple[int, str, str]:
    capsys.readouterr()
    code = cli.main(["--journal-dir", str(paths.root), *words])
    return code, *capsys.readouterr()


def test_due_says_it_by_vendor(paths, mate, capsys, monkeypatch) -> None:
    tasks(paths)
    monkeypatch.chdir(paths.root.parent)
    mate.bill = SIGNED_OUT
    code, said, err = run(paths, capsys, "due")
    assert (code, err) == (0, "")
    first, second = said.splitlines()
    assert first == "due: a1"
    assert second.startswith("waiting: b1 (Made Up): A session here would ")
    data = json.loads(run(paths, capsys, "due", "--format", "json")[1])
    assert data["due"] and not data["problems"] and not data["other_login"]
    assert data["startable"] == ["a1"] and data["actionable"] == ["a1", "b1"]
    assert [(v["vendor"], v["teams_own"], v["free"], v["tasks"])
            for v in data["by_vendor"]] == [
        ("claude", True, True, ["a1"]), ("made-up", False, False, ["b1"])]
    assert list(data["by_vendor"][1]["needs_a_person"]) == ["billing"]
    mate.bill, mate.used = BillingCheck(), 90.0
    mate.claude.out = usage_answer(90, 10, resets_at=None)
    ug.usage_file().unlink()  # the made-up plan had no reading yet
    code, said, err = run(paths, capsys, "due")
    assert (code, err) == (10, "")
    assert said.splitlines()[0] == (
        "due: a1, b1, but no vendor that has work can start now. A later "
        "check starts the drive.")
    assert [x[:19] for x in said.splitlines()[1:]] == [
        "waiting: a1 (Claude", "waiting: b1 (Made U"]


def test_the_board_gives_the_reason_by_task(paths, mate, capsys) -> None:
    now = time.time()
    tasks(paths)
    _seed(paths, "b2", persona="Bo", state=State.BLOCKED)
    mate.bill = SIGNED_OUT
    Told(paths).after(now)
    why = "  - b1: its tool is signed out, or its plan might not pay"
    for command in ("list", "sweep"):
        _, said, _ = run(paths, capsys, command)
        assert why in said.splitlines() and said.count("  - b2: ") == 0
        data = json.loads(run(paths, capsys, command, "--format", "json")[1])
        assert set(data["waits_for_tool"]) == {"b1"}
    tools = {"b1": vendors.of_persona(paths.root.parent, "Bo")}
    row = [Status.from_json(paths.status_json("b1").read_text())]
    assert vw.by_task(paths, row, tools, now + HOUR + 1) == {}
    assert vw.by_task(paths, row, {}, now) == {}
    # A drive can write the file: only our own words come out of it.
    (paths.root / vw.FILE).write_text(json.dumps({"at": now, "vendors": {
        "made-up": {"Do this!": {"since": 1, "told": 0, "now": True}}}}))
    assert vw.by_task(paths, row, tools, now) == {}
    for bad in ("[", '{"at": 1, "vendors": []}', '{"at": 1, "vendors": {"a": '
                '{"plan": {}}}}'):
        (paths.root / vw.FILE).write_text(bad)
        assert vw.by_task(paths, row, tools, now) == {}


def test_a_team_with_one_vendor_sees_no_change(paths, mate, capsys,
                                               monkeypatch) -> None:
    """Byte for byte what the version before printed, and no new file."""
    roster(paths, bo="")
    tasks(paths)
    monkeypatch.chdir(paths.root.parent)
    assert run(paths, capsys, "due") == (0, "due: a1, b1\n", "")
    data = json.loads(run(paths, capsys, "due", "--format", "json")[1])
    assert list(data) == [
        "journal", "due", "exit", "summary", "actionable", "busy", "malformed",
        "stale", "stuck", "billing_refused", "problems", "api_billing",
        "other_login", "billing_unchecked", "error", "parallel", "board_error",
        "waiting_for_slot", "slots", "slot_error", "paused", "usage_error"]
    team, slack = paths.root.parent, FakeSlack()
    assert dt.report(team, env=PASSED, now=NOW,
                     notifier=lambda: slack).messages == [
        "drive ended: success"]
    out(monkeypatch)
    code, said, err = run(paths, capsys, "due")
    assert (code, said) == (255, "") and err.startswith(
        f"journal due ({paths.root}): work is waiting, but no drive starts. ")
    res = dt.report(team, env=GATE, now=NOW, notifier=lambda: slack)
    assert res.messages == ["check failed (gate:billing); the Operator was told"]
    assert slack.sent[0].startswith(
        "Tigers: no work was started, because the check for work failed. "
        "`journal due` refuses to start drives: work is waiting, but ")
    assert not (paths.root / vw.FILE).exists()


# --------------------------------------------------------- who hears of it


class Told:
    """The timer's report after a check, with the real gate's answer."""

    def __init__(self, paths: JournalPaths, ok: bool = True) -> None:
        self.res = dt.Result(ok=True)
        self.paths, self.slack = paths, FakeSlack(ok)

    def after(self, at: float) -> list[str]:
        before = len(self.slack.sent)
        code = due.check(self.paths, self.paths.root.parent, now=at).code
        env = {0: PASSED, 10: {"SERVICE_RESULT": "exec-condition"}}.get(
            code, GATE)
        self.res = dt.report(self.paths.root.parent, env=env, now=at,
                             notifier=lambda: self.slack)
        return self.slack.sent[before:]


def claimed(paths: JournalPaths, task: str, at: float) -> None:
    cost.note_claim(paths.task_dir(task), "s-1", at)


@pytest.mark.parametrize("alone", [True, False])
def test_a_teammates_trouble_after_an_hour_once(paths, mate, alone) -> None:
    """Whether the gate fails for it or passes for the others."""
    _seed(paths, "b1", persona="Bo")
    if not alone:
        _seed(paths, "a1", persona="Ada")
    mate.bill = SIGNED_OUT
    told = Told(paths)
    assert told.after(NOW) == [] and told.after(NOW + HOUR - 1) == []
    if alone:
        assert told.res.messages[0].startswith("check failed: b1 cannot start")
    assert told.after(NOW + HOUR) == [
        "Tigers: the work of Bo waits for Made Up. A session here would not "
        "run on the subscription: no login. Start `madeup` and sign in with "
        "the plan's account, with no API key set."]
    assert told.res.ok
    assert told.after(NOW + 3 * DAY) == []
    # It comes and goes without any work in between: no news.
    mate.bill = BillingCheck()
    assert told.after(NOW + 3 * DAY + 600) == []
    mate.bill = SIGNED_OUT
    assert told.after(NOW + 5 * DAY) == told.after(NOW + 5 * DAY + HOUR) == []
    # Another trouble is.
    mate.bill, mate.found = BillingCheck(), None
    assert told.after(NOW + 6 * DAY) == []
    assert len(told.after(NOW + 6 * DAY + HOUR)) == 1


@pytest.mark.parametrize("seen_by", ["a check", "the drive's end"])
def test_work_in_between_makes_it_news(paths, mate, sandbox_proc, seen_by,
                                       ) -> None:
    tasks(paths)
    mate.bill = SIGNED_OUT
    told = Told(paths)
    told.after(NOW)
    assert len(told.after(NOW + HOUR)) == 1
    mate.bill = BillingCheck()
    claimed(paths, "b1", NOW + 2 * HOUR)
    if seen_by == "a check":
        _seed(paths, "b1", persona="Bo", state=State.IN_PROGRESS,
              session_ref="t", owner=sandbox_proc.other(),
              updated_at="2199-01-01T00:00:00Z")
        assert told.after(NOW + 2 * HOUR + 60) == []
    else:
        team = paths.root.parent
        dt.report(team, env={**PASSED, "TIGERHARNESS_DRIVE_UNIT":
                             dt.drive_unit_name(team, "b1")},
                  now=NOW + 2 * HOUR + 60, notifier=lambda: told.slack)
    _seed(paths, "b1", persona="Bo")
    mate.bill = SIGNED_OUT
    assert told.after(NOW + 3 * HOUR) == []
    assert len(told.after(NOW + 4 * HOUR)) == 1


def test_the_teams_own_at_once_and_once(paths, mate, monkeypatch) -> None:
    tasks(paths)
    out(monkeypatch)
    told = Told(paths)
    said, = told.after(NOW)
    assert said.startswith("Tigers: no work starts on Claude Code, the team's "
                           "own tool. A session here would bill the API")
    assert "CLAUDE_CODE_USE_BEDROCK" in said
    assert "check failed (gate:billing); the Operator was told" in (
        told.res.messages)
    assert told.after(NOW + 600) == [] and told.after(NOW + 2 * DAY) == []
    # The gate's own note, with nobody else's work there, has the same key.
    paths.task_dir("b1").rename(paths.root / "b1")
    assert len(told.after(NOW + 3 * DAY)) == 1
    (paths.root / "b1").rename(paths.task_dir("b1"))
    (paths.root / vw.FILE).unlink()
    assert told.after(NOW + 3 * DAY + 600) == []


def test_the_teams_own_holds_a_teammates_task_too(paths, mate, monkeypatch,
                                                  capsys) -> None:
    """Until F4: `due` finds Bo's task free, but the drive runs on Claude."""
    _seed(paths, "b1", persona="Bo")
    out(monkeypatch)
    told = Told(paths)
    said, = told.after(NOW)
    assert "no work starts on Claude Code" in said
    assert told.after(NOW + 2 * DAY) == []
    out(monkeypatch, False)
    assert told.after(NOW + 3 * DAY) == []


def test_another_trouble_of_the_teams_own_is_not_lost(paths, mate, monkeypatch,
                                                      ) -> None:
    tasks(paths)
    now = time.time()
    due.record_refusal(paths, SIGNED_OUT, "u")
    told = Told(paths)
    assert "refused its claim" in told.after(now)[0]
    (paths.root / due.REFUSAL_MARKER).unlink()
    out(monkeypatch)
    assert len(told.after(now + 600)) == 1
    # Worked in between, and out again the same day: told when the day ends.
    claimed(paths, "a1", now + 1200)
    _seed(paths, "a1", persona="Ada", state=State.IN_PROGRESS)
    dt.report(paths.root.parent, env={**PASSED, "TIGERHARNESS_DRIVE_UNIT":
                                      dt.drive_unit_name(paths.root.parent, "a1")},
              now=now + 1300, notifier=lambda: told.slack)
    assert told.after(now + 1800) == []
    assert len(told.after(now + 600 + DAY)) == 1
    assert told.after(now + 1200 + DAY) == []


def test_nights_do_not_reset_a_used_up_plan(paths, mate, monkeypatch) -> None:
    from tigerharness import work_hours

    tasks(paths)
    mate.used = 90.0
    monkeypatch.setattr(work_hours, "closed", lambda p, now: (
        ("too late", now + 1) if (now - NOW) % DAY > 16 * HOUR else None))
    told = Told(paths)
    sent = [t for h in range(48) for t in told.after(NOW + h * HOUR)
            if "waited a day" in t]
    assert len(sent) == 1


def test_a_used_up_plan_after_a_day_once(paths, mate) -> None:
    tasks(paths)
    mate.used = 90.0
    mate.claude.out = usage_answer(90, 10, resets_at=None)
    told = Told(paths)

    def mates(at: float) -> list[str]:
        return [t for t in told.after(at) if "waited a day" in t]
    assert mates(NOW) == mates(NOW + DAY - 1) == []
    said, = mates(NOW + DAY)
    assert said.startswith("Tigers: the work of Bo has waited a day for Made "
                           "Up: the Made plan is at 90% of its 5-hour limit")
    assert "take the `vendor:` line of Bo out of" in said
    assert mates(NOW + 3 * DAY) == []


def test_no_tool_is_told_after_an_hour(paths, mate) -> None:
    roster(paths, "chatgtp")
    tasks(paths)
    told = Told(paths)
    assert told.after(NOW) == []
    said, = told.after(NOW + HOUR)
    assert said.startswith("Tigers: the work of Bo waits. This persona's "
                           "`vendor:` in configs/personas.yaml is none of")


def test_the_hour_begins_again_when_its_task_is_gone(paths, mate,
                                                     sandbox_proc) -> None:
    tasks(paths)
    mate.bill = SIGNED_OUT
    told = Told(paths)
    told.after(NOW)
    _seed(paths, "b1", persona="Bo", state=State.BLOCKED)
    told.after(NOW + 600)
    _seed(paths, "b1", persona="Bo")
    assert told.after(NOW + HOUR) == []
    # A full board only hides it.
    _seed(paths, "a0", persona="Ada", state=State.IN_PROGRESS,
          session_ref="t", owner=sandbox_proc.other(),
          updated_at="2199-01-01T00:00:00Z")
    assert told.after(NOW + HOUR + 600) == []
    paths.status_json("a0").unlink()
    paths.task_dir("a0").rmdir()
    assert len(told.after(NOW + 2 * HOUR)) == 1


def test_a_note_that_did_not_go_out_is_tried_again(paths, mate, monkeypatch,
                                                   ) -> None:
    tasks(paths)
    mate.bill = SIGNED_OUT
    told = Told(paths, ok=False)
    told.after(NOW)
    assert len(told.after(NOW + HOUR)) == 1
    assert "NOT told, the next check tries again" in told.res.messages[-1]
    out(monkeypatch)
    assert len(told.after(NOW + HOUR + 60)) == 2
    from tigerharness.slack_bridge.notify import SlackNotifier
    monkeypatch.setattr(SlackNotifier, "try_load", lambda: told.slack)
    told.slack.ok = True
    dt.report(paths.root.parent, env=PASSED, now=NOW + HOUR + 120)
    assert len(told.slack.sent) == 5
    assert told.after(NOW + HOUR + 180) == []


def test_a_record_that_cannot_be_saved(paths, mate, monkeypatch) -> None:
    """A teammate's trouble is not told at every check; the team's own is
    told all the same, once a day."""
    tasks(paths)
    mate.bill = SIGNED_OUT
    told = Told(paths)
    told.after(NOW)

    def full(*a):
        raise OSError("no space")
    monkeypatch.setattr(vw, "_save", full)
    assert told.after(NOW + HOUR) == []
    out(monkeypatch)
    assert len(told.after(NOW + HOUR + 60)) == 1
    assert told.after(NOW + HOUR + 120) == []


def test_nothing_here_stops_the_report(paths, mate, monkeypatch, caplog) -> None:
    tasks(paths)

    def fails(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(vw, "_load", fails)
    res = dt.report(paths.root.parent, env=PASSED, now=NOW)
    assert "could not be told: RuntimeError: x" in res.messages[-1]
    vw.drive_ended(paths.root.parent, "b1", NOW)
    assert "after the drive of b1" in caplog.text


def test_the_file_goes_with_the_last_other_vendor(paths, mate, caplog) -> None:
    tasks(paths)
    mate.bill = SIGNED_OUT
    told = Told(paths)
    told.after(NOW)
    told.after(NOW + HOUR)
    record = paths.root / vw.FILE
    # With no task of theirs left, what was told is kept.
    _seed(paths, "b1", persona="Bo", state=State.DONE)
    told.after(NOW + HOUR + 60)
    kept = json.loads(record.read_text())["vendors"]
    assert kept == {"made-up": {"billing": {
        "since": NOW, "told": NOW + HOUR, "now": False}}}
    was = record.stat().st_mtime_ns
    told.after(NOW + HOUR + 120)
    assert record.stat().st_mtime_ns == was
    vw.drive_ended(paths.root.parent, "gone", NOW)
    vw.drive_ended(paths.root.parent, "a1", NOW)
    (paths.task_dir("b1") / cost.FILE).write_text("[")
    vw.drive_ended(paths.root.parent, "b1", NOW)
    assert record.stat().st_mtime_ns == was
    roster(paths, bo="")
    told.after(NOW + 2 * HOUR)
    assert not record.exists()
    record.mkdir()
    vw._forget(paths)
    assert "cannot delete" in caplog.text


def test_a_board_that_cannot_be_read_is_the_gates_to_tell(paths, mate) -> None:
    from tigerharness.journal import board

    tasks(paths)
    board.board_file(paths).write_text("{")
    told = Told(paths)
    said, = told.after(NOW)
    assert "check for work failed" in said and not (paths.root / vw.FILE).exists()


def test_a_task_gone_since_is_not_a_broken_gate(paths, mate) -> None:
    team = paths.root.parent
    mate.bill = SIGNED_OUT
    assert dt._gate_failure(team, "x.service")[0] == ""
    mate.bill = BillingCheck()
    assert dt._gate_failure(team, "x.service")[0] == "gate:unknown"
    tasks(paths)
    assert dt._gate_failure(team, "x.service")[0] == "gate:unknown"
    # Work can start, so a teammate's trouble does not hide a broken gate.
    mate.bill = SIGNED_OUT
    shutil.rmtree(paths.task_dir("b1"))
    assert dt._gate_failure(team, "x.service")[0] == "gate:unknown"


def test_a_failed_drives_hint_is_its_tasks_vendors(paths, mate) -> None:
    team = paths.root.parent
    tasks(paths)
    (paths.active / "bad").mkdir()
    (paths.active / "bad" / "status.json").write_text("{")
    names = {task: dt._vendor_of_task(team, task).name
             for task in (None, "a1", "b1", "bad", "gone")}
    assert names == {None: "claude", "a1": "claude", "b1": "made-up",
                     "bad": "claude", "gone": "claude"}
    mate.bill = SIGNED_OUT
    slack = FakeSlack()
    failed = {"SERVICE_RESULT": "exit-code", "EXIT_CODE": "exited",
              "EXIT_STATUS": "1"}
    for task in ("a1", "b1"):
        dt.report(team, env={**failed, "TIGERHARNESS_DRIVE_UNIT":
                             dt.drive_unit_name(team, task)}, now=NOW,
                  notifier=lambda: slack, log_notifier=lambda: None)
    assert ["no login" in t for t in slack.sent] == [False, True]


# --------------------------------------------------------------- the timer


@pytest.mark.parametrize("claude, made_up, starts", [
    (10, 10, ["a1", "b1"]), (10, 90, ["a1"]), (90, 10, []), (90, 90, [])])
def test_a_drive_starts_only_when_both_tools_could(
        paths, mate, capsys, claude, made_up, starts) -> None:
    from tigerharness.journal import board

    tasks(paths)
    board.write_parallel(paths, 3)
    mate.claude.out = usage_answer(claude, 10, resets_at=None)
    mate.used = float(made_up)
    begun = []

    def runner(args, **_):
        import subprocess
        if args[0] == "start":
            begun.append(dt.drive_task(paths.root.parent, args[1]))
        return subprocess.CompletedProcess(args, 0, "", "")
    assert dt.dispatch(paths.root.parent, runner=runner,
                       workers_open=lambda team: 0) == 0
    assert begun == starts
    assert ("waiting for their vendor" in capsys.readouterr().out) is (
        len(starts) < 2)
