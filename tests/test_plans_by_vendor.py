"""One teammate on another vendor (ADR 0019, section 10, step F2): each
vendor's plan, pause and refused claim hold back that vendor's work alone, and
a team with one vendor writes and prints what it always did."""
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, replace
from functools import partial
from pathlib import Path

import pytest

from tests.conftest import usage_answer
from tests.journal.test_cli import _seed
from tests.test_drive_feed import Slack
from tigerharness import drive_feed, drive_slots, stop_check, vendors
from tigerharness import usage_guard as ug
from tigerharness.journal import cli, due
from tigerharness.journal.models import State
from tigerharness.journal.paths import JournalPaths
from tigerharness.vendors import guard
from tigerharness.vendors.billing import BillingCheck
from tigerharness.vendors.claude import worker_wait as ww

NOW = 1_800_000_000.0
UNIT = "TIGERHARNESS_DRIVE_UNIT"
OWN = ".usage-pause.json"
MADE_UP = ".usage-pause-made-up.json"
CLAUDE = ".usage-pause-claude.json"


class Plans:
    """How far each plan is used, as its program answers."""

    def __init__(self, claude) -> None:
        self.claude, self.made_up = claude, 10.0

    def set(self, claude: float, made_up: float) -> None:
        self.claude.out = usage_answer(claude, 10, resets_at=None)
        self.made_up = made_up


@pytest.fixture
def plans(sandbox_usage, made_up_vendor) -> Plans:
    found = Plans(sandbox_usage)
    made_up_vendor(plan="Made", limits=lambda: (
        ug.Limit("5-hour", found.made_up),))
    found.set(10, 10)
    return found


@pytest.fixture
def paths(tmp_path: Path, plans) -> JournalPaths:
    team = (tmp_path / "Tigers").resolve()
    (team / "configs").mkdir(parents=True)
    paths = JournalPaths(root=team / "journal").ensure()
    roster(paths)
    return paths


def roster(paths: JournalPaths, own: str = "claude", bo: str = "made-up") -> None:
    (paths.root.parent / "configs" / "personas.yaml").write_text(
        f"default_vendor: {own}\npersonas:\n  - name: Ada\n"
        + (f"  - name: Bo\n    vendor: {bo}\n" if bo else ""))


def check(paths: JournalPaths, at: float = NOW) -> None:
    ug.after_check(paths.root.parent, at)


def tasks(paths: JournalPaths) -> None:
    _seed(paths, "a1", persona="Ada")
    _seed(paths, "b1", persona="Bo")


def said(paths: JournalPaths, name: str) -> dict:
    return json.loads((paths.root / name).read_text())


def files(paths: JournalPaths) -> list[str]:
    return sorted(p.name for p in paths.root.iterdir() if p.is_file())


# --------------------------------------------------------------- the plan


@pytest.mark.parametrize("claude, made_up", [(90, 10), (10, 90), (90, 90),
                                             (10, 10)])
def test_each_plan_holds_back_its_own_vendor_alone(
        paths, plans, claude, made_up) -> None:
    tasks(paths)
    plans.set(claude, made_up)
    now = time.time()
    check(paths, now)
    for vendor, used, plan in ((None, claude, "Claude"),
                               ("made-up", made_up, "Made")):
        for why in (ug.why_paused(paths, now, vendor),
                    ug.asked_to_stop(paths, now, vendor)):
            assert bool(why) is (used == 90)
            assert not why or why.startswith(f"the {plan} plan is at 90% ")
        assert ug.paused_lately(paths, now, vendor) is (used == 90)
    assert bool(stop_check.usage_pause(paths.root)) is (claude == 90)
    assert said(paths, OWN)["vendor"] == "claude" if claude == 90 else (
        OWN not in files(paths))


@pytest.mark.parametrize("vendor", [None, "claude", "made-up"])
def test_a_gate_ends_the_stale_pause_of_its_own_vendor_alone(
        paths, plans, vendor) -> None:
    tasks(paths)
    plans.set(90, 90)
    now = time.time()
    check(paths, now)
    ug.write_line(95)
    assert ug.why_paused(paths, now, vendor) == ""
    assert bool(ug.asked_to_stop(paths, now)) is (vendor == "made-up")
    assert bool(ug.asked_to_stop(paths, now, "made-up")) is (
        vendor != "made-up")


def test_new_lines_end_every_vendors_pause(paths, plans) -> None:
    tasks(paths)
    plans.set(90, 90)
    now = time.time()
    check(paths, now)
    ug.write_line(95)
    ug.lines_changed(paths, now)
    assert not ug.asked_to_stop(paths, now)
    assert not ug.asked_to_stop(paths, now, "made-up")


@pytest.mark.parametrize("claude, made_up", [(90, 10), (10, 90)])
def test_claudes_hook_in_a_team_on_another_vendor(
        paths, plans, claude, made_up) -> None:
    """The team's file is then the other vendor's, and Claude's session
    goes on; Claude at its line stops it by its own."""
    roster(paths, own="made-up", bo="claude")
    tasks(paths)
    plans.set(claude, made_up)
    now = time.time()
    check(paths, now)
    if claude == 90:
        assert OWN not in files(paths) and said(paths, CLAUDE)["paused"]
        assert stop_check.usage_pause(paths.root) == stop_check.PLAN
    else:
        assert said(paths, OWN)["paused"] and CLAUDE not in files(paths)
        assert stop_check.usage_pause(paths.root) == ""
    assert bool(ug.asked_to_stop(paths, now, "claude")) is (claude == 90)
    assert bool(ug.asked_to_stop(paths, now)) is (made_up == 90)


def test_a_pause_that_names_nobody_counts_for_claude(paths) -> None:
    pause = {"paused": True, "why": "x", "until": time.time() + 60}
    for vendor, stops in ((None, True), ("claude", True), ("chatgpt", False),
                          (["claude"], False), ("", False)):
        (paths.root / OWN).write_text(json.dumps(
            pause if vendor is None else {**pause, "vendor": vendor}))
        assert bool(stop_check.usage_pause(paths.root)) is stops, vendor
    assert stop_check.OWN_PAUSE_FILE == ug.file_of(ug.PAUSE_FILE, "claude")


@pytest.mark.parametrize("at_line", ["claude", "codex"])
def test_a_command_tells_a_session_by_its_own_vendors_file(
        paths, sandbox_proc, monkeypatch, capsys, tmp_path, at_line) -> None:
    """A Codex session has no hook of ours: the claim and ``step-done`` tell
    it, by its own vendor's file."""
    roster(paths, bo="chatgpt")
    tasks(paths)
    ug._save_pause(paths, ug.Pause(True, "why", time.time() + 60),
                   None if at_line == "claude" else "chatgpt")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(UNIT, "job.service")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setenv("CODEX_SESSION_ID", "01a2b1a0-ad54")
    (tmp_path / "codex").mkdir()
    (tmp_path / "codex" / "auth.json").write_text('{"auth_mode": "chatgpt"}')
    guard.note_seen(paths.root.parent, "01a2b1a0-ad54")
    note = tmp_path / "note.md"
    note.write_text("Looked at it.")
    run = partial(_run, paths)
    for program, task, plan in (("claude", "a1", "Claude"),
                                ("codex", "b1", "ChatGPT")):
        sandbox_proc.add(os.getppid(), program)
        stops = program == at_line
        said = f"STOP: the {plan} plan is nearly used up"
        assert run("claim", task) == 0
        assert (said in capsys.readouterr().out) is stops
        assert run("step-done", "--task", task, "--step", "look",
                   "--output", str(note)) == 0
        assert (said in capsys.readouterr().out) is stops
        assert run("release", task, "--next-action", "go on") == 0
        # Only a claim that was cut short is given back.
        status = json.loads(paths.status_json(task).read_text())
        assert status["max_sessions"] - 5 == stops


def _run(paths: JournalPaths, *words: str) -> int:
    return cli.main(["--journal-dir", str(paths.root), *words])


def test_the_team_hears_which_vendors_work_pauses(paths, plans, monkeypatch,
                                                  ) -> None:
    slack = Slack()
    monkeypatch.setattr(drive_feed, "_notifier", lambda team: slack)
    tasks(paths)
    team = paths.root.parent

    def after(at: float) -> list[str]:
        before = len(slack.texts)
        check(paths, at)
        drive_feed._unit_ended(team, None, {}, at)
        return [t for t in slack.texts[before:] if "Tigers" in t]

    plans.set(10, 90)
    assert after(NOW) == [
        "Tigers pauses its work on Made Up: the Made plan is at 90% of its "
        "5-hour limit; drives pause at 75% of the 5-hour limit. No new drive "
        "on Made Up starts, and a running one stops after the step it is on. "
        "Work on Made Up goes on by itself once the plan is below that."]
    assert after(NOW + 600) == []
    plans.set(90, 10)
    first, second = after(NOW + 1200)
    assert first.startswith("Tigers pauses its work on Claude Code: the Claude")
    assert second == ("Tigers's work on Made Up goes on: the Made plan is at "
                      "10% of its 5-hour limit.")


def test_a_plan_not_read_is_told_by_vendor(paths, made_up_vendor) -> None:
    made_up_vendor()  # it does not say how far its plan is used
    _seed(paths, "b1", persona="Bo")
    told: list[str] = []
    check(paths)
    for vendor in ug.plans(paths):
        ug.tell(paths, "Tigers", lambda t: not told.append(t), vendor)
    assert len(told) == 1 and "so drives on Made Up do not pause when" in told[0]
    made_up_vendor(plan="Made", limits=lambda: (ug.Limit("weekly", 1),))
    check(paths, NOW + 600)
    ug.tell(paths, "Tigers", lambda t: not told.append(t), "made-up")
    assert "so drives on Made Up pause when" in told[1]


# --------------------------------------------------- whose work there is


def test_a_plan_is_asked_only_for_its_own_vendors_work(paths, plans) -> None:
    _seed(paths, "a1", persona="Ada")
    plans.set(90, 90)
    check(paths)
    assert files(paths) == [OWN]  # nothing of Bo's waits


def test_a_teammates_running_task_is_work(paths, plans, sandbox_proc,
                                          monkeypatch) -> None:
    team = paths.root.parent
    busy = dict(persona="Bo", state=State.IN_PROGRESS, session_ref="s")
    mine, bos = (replace(sandbox_proc.add(pid, "claude"), session_id=name)
                 for pid, name in ((9004001, "s-a"), (9004002, "s-b")))
    _seed(paths, "a1", **{**busy, "persona": "Ada"}, owner=mine)
    _seed(paths, "b1", **busy, owner=bos)
    assert not ug._has_work(team, paths, "made-up")  # a person's chat
    held = [drive_slots.Holder(0, str(team), None),
            drive_slots.Holder(1, str(team), "claude-drive-tigers@a1.service")]
    monkeypatch.setattr(drive_slots, "peek", lambda: drive_slots.Pool(
        5, False, held))
    assert ug._has_work(team, paths)
    assert not ug._has_work(team, paths, "made-up")
    # Whose drive it is counts: Bo's alone is none of the team's own.
    bobs = [drive_slots.Holder(2, str(team), "claude-drive-tigers@b1.service")]
    with monkeypatch.context() as m:
        m.setattr(drive_slots, "peek",
                  lambda: drive_slots.Pool(5, False, bobs))
        assert not ug._has_work(team, paths)
    held.append(drive_slots.Holder(2, str(team),
                                   "claude-drive-tigers@b1.service"))
    assert ug._has_work(team, paths, "made-up")
    del held[:]
    (paths.root / ug.LEASES).mkdir()
    (paths.root / ug.LEASES / f"{mine.session_id}.json").write_text("{}")
    assert not ug._has_work(team, paths, "made-up")
    (paths.root / ug.LEASES / f"{bos.session_id}.json").write_text("{}")
    assert ug._has_work(team, paths, "made-up")


# ------------------------------------------------------------- the hours


def test_the_end_of_the_hours_is_written_for_each(paths, monkeypatch) -> None:
    from tigerharness import work_hours

    tasks(paths)
    now = time.time()
    closed: list = [("it is outside this team's work hours", now + 9000)]
    monkeypatch.setattr(work_hours, "closed", lambda paths, now: closed[0])
    check(paths, now)
    assert files(paths) == [MADE_UP, OWN]
    for vendor in (None, "made-up"):
        assert ug.off_hours(paths, now, vendor)
        assert ug.why_paused(paths, now, vendor) == closed[0][0]
    closed[0] = None
    ug.hours_changed(paths, now + 1)
    for vendor in (None, "made-up"):
        assert not ug.asked_to_stop(paths, now + 2, vendor)


@pytest.mark.parametrize("in_the_way", [OWN, MADE_UP])
def test_one_vendors_trouble_leaves_the_others_check(paths, plans,
                                                     in_the_way) -> None:
    tasks(paths)
    plans.set(90, 90)
    (paths.root / in_the_way).mkdir()
    with pytest.raises(IsADirectoryError):
        check(paths)
    assert files(paths) == [MADE_UP if in_the_way == OWN else OWN]


def test_a_claude_worker_beside_a_team_on_another_vendor(paths, plans) -> None:
    roster(paths, own="made-up", bo="claude")
    _seed(paths, "20261226-000000-a-task-0123abcd", persona="Bo")
    now = time.time()
    plans.set(10, 90)
    due.record_refusal(paths, BillingCheck(), "u")
    assert ww.due_now(paths, now) is not None
    due.record_refusal(paths, BillingCheck(), "u", vendor="claude")
    assert ww.due_now(paths, now) is None
    (paths.root / ".billing-refused-claude").unlink()
    assert ww.due_now(paths, now) is not None
    plans.set(90, 10)
    assert ww.due_now(paths, now + 600) is None


@pytest.mark.parametrize("hours", [True, False])
def test_the_notice_gives_the_reason_of_its_own_vendors_file(
        paths, sandbox_proc, monkeypatch, capsys, hours) -> None:
    from tigerharness.journal.models import Status

    roster(paths, bo="chatgpt")
    _seed(paths, "b1", persona="Bo")
    until = time.time() + 60
    ug._save_pause(paths, ug.Pause(True, "why", until, hours=hours), "chatgpt")
    ug._save_pause(paths, ug.Pause(True, "why", until, hours=not hours))
    sandbox_proc.add(os.getppid(), "codex")
    monkeypatch.setenv(UNIT, "job.service")
    cli._print_stop_notice(paths, Status.from_json(
        paths.status_json("b1").read_text()))
    out = capsys.readouterr().out
    assert ("outside this team's work hours" in out) is hours
    assert ("the ChatGPT plan is nearly" in out) is not hours


# ------------------------------------------------------ the refused claim


@pytest.mark.parametrize("program", ["claude", "codex"])
def test_a_refused_claim_holds_back_its_own_vendor_alone(
        paths, sandbox_proc, monkeypatch, capsys, tmp_path, program) -> None:
    roster(paths, bo="chatgpt")
    tasks(paths)
    vendor, name, key = {
        "claude": (None, ".billing-refused", "ANTHROPIC_API_KEY"),
        "codex": ("chatgpt", ".billing-refused-chatgpt", "CODEX_API_KEY"),
    }[program]
    sandbox_proc.add(os.getppid(), program)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(UNIT, "job.service")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setenv(key, "sk-secret")
    assert _run(paths, "claim", "b1") == 2
    err = capsys.readouterr().err
    assert f"(journal/{name})" in err
    assert ("start drives on Codex (" in err) is (program == "codex")
    assert files(paths) == [name]
    monkeypatch.delenv(UNIT)
    monkeypatch.delenv(key)
    now = time.time()
    found = due.read_refusal(paths, now, vendor)
    assert found is not None and f"environment: {key}" in found.reasons
    other = None if vendor else "chatgpt"
    assert due.read_refusal(paths, now, other) is None
    # Claude's workers, and the team's own check (its drives are Claude's).
    assert ww._billing_refused(paths, now) is (program == "claude")
    assert bool(due.check(paths, paths.root.parent, now=now).refused) is (
        program == "claude")


def test_a_guard_that_was_not_seen_too(paths, sandbox_proc, monkeypatch,
                                       capsys, tmp_path) -> None:
    roster(paths, bo="chatgpt")
    _seed(paths, "b1", persona="Bo")
    sandbox_proc.add(os.getppid(), "codex")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(UNIT, "job.service")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    (tmp_path / "codex").mkdir()
    (tmp_path / "codex" / "auth.json").write_text('{"auth_mode": "chatgpt"}')
    assert _run(paths, "claim", "b1") == 1
    assert ("no drive on Codex starts (journal/.billing-refused-chatgpt)"
            in capsys.readouterr().err)
    found = due.read_refusal(paths, time.time(), "chatgpt")
    assert found is not None and found.why == due.NO_GUARD


# ------------------------------------------------------------ what goes


def leave_all(paths: JournalPaths) -> None:
    for name in (OWN, MADE_UP, CLAUDE):
        (paths.root / name).write_text("{}")
    for vendor in (None, "made-up", "claude"):
        due.record_refusal(paths, BillingCheck(), "u", vendor=vendor)


def test_the_files_of_a_vendor_that_left_go(paths) -> None:
    leave_all(paths)
    check(paths)
    kept = [".billing-refused", ".billing-refused-made-up", MADE_UP, OWN]
    assert files(paths) == kept
    (paths.root.parent / "configs" / "personas.yaml").write_text(
        "personas: [\n    vendor: made-up\n")
    check(paths)
    assert files(paths) == kept  # who is on what is not known
    roster(paths, bo="")
    check(paths)
    assert files(paths) == [".billing-refused", OWN]


def test_the_teams_files_go_when_it_moved_to_another_vendor(
        paths, plans) -> None:
    tasks(paths)
    plans.set(90, 10)
    now = time.time()
    check(paths, now)
    due.record_refusal(paths, BillingCheck(), "u")
    roster(paths, own="made-up", bo="")
    assert ug.asked_to_stop(paths, now) == ""  # it was Claude's, at once
    check(paths, now)
    assert files(paths) == []


def test_what_cannot_be_deleted_is_said(paths, caplog) -> None:
    (paths.root / CLAUDE).mkdir()
    check(paths)
    assert f"cannot delete {paths.root / CLAUDE}" in caplog.text


def test_no_journal_is_nothing_to_tidy(tmp_path) -> None:
    ug.after_check(tmp_path, NOW)
    assert list(tmp_path.iterdir()) == []


# ------------------------------------------------------- a broken roster


def test_a_roster_that_cannot_be_read(paths) -> None:
    (paths.root.parent / "configs" / "personas.yaml").write_text(
        "personas: [\n    vendor: made-up\n")
    assert ug.plans(paths) == [None]
    assert ug.other(paths, "claude") is None and ug.other(paths, None) is None
    # Never the team's file for a session of another vendor.
    assert ug.other(paths, "made-up") == "made-up"


def test_who_the_others_are(paths) -> None:
    team = paths.root.parent
    assert ug.plans(paths) == [None, "made-up"]
    assert ug.other(paths, "chatgpt") is None  # on no teammate
    (team / "configs" / "personas.yaml").write_text(
        "personas:\n  - {name: Ada, vendor: claude}\n  - Cy\n"
        "  - {name: 5, vendor: made-up}\n  - {name: Di, vendor: chatgtp}\n"
        "  - {name: Ed, vendor: made-up}\n  - {name: Bo, vendor: made-up}\n")
    assert [each.name for each in vendors.others(team)] == ["made-up"]
    assert vendors.others(None) == []


# ----------------------------------------------------------- what it shows


def test_usage_shows_each_plan(paths, plans, capsys) -> None:
    ug.write_team_lines(paths, {"5-hour": 40})
    capsys.readouterr()
    plans.set(20, 50)
    assert cli.main(["--journal-dir", str(paths.root), "usage"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[:5] == [
        "Claude Code, on the Claude plan:",
        "  plan usage:   5-hour 20%, weekly 10%, read 0 min ago",
        "Made Up, on the Made plan:",
        "  plan usage:   5-hour 50%, weekly not told, read 0 min ago",
        "  paused:       the Made plan is at 50% of its 5-hour limit; drives "
        "pause at 40% of the 5-hour limit"]
    assert [line.split(":")[0] for line in lines[5:]] == ["5-hour line",
                                                          "weekly line"]
    # The same whichever of the two is the team's own.
    roster(paths, own="made-up", bo="claude")
    assert cli.main(["--journal-dir", str(paths.root), "usage"]) == 0
    assert capsys.readouterr().out.splitlines()[:5] == [*lines[2:5], *lines[:2]]


def test_status_with_lines_that_cannot_be_used(paths) -> None:
    ug.team_file(paths).write_text("{")
    from tigerharness import work_hours

    (paths.root / work_hours.FILE).write_text("{")
    lines = ug.status_lines(ug.last(), NOW, paths)
    assert lines[-2].startswith("work hours:   cannot be used")
    assert lines[-1].startswith("usage lines:  cannot be used, so no drive")


# ------------------------------------------------- a team with one vendor


@pytest.mark.parametrize("text", [
    None, "default_vendor: claude\npersonas:\n  - name: Ada\n  - name: Bo\n",
    "personas:\n  - {name: Ada, vendor: claude}\n  - {name: Bo}\n",
    "personas: [\n    vendor: claude\n"])  # half saved
def test_a_team_with_one_vendor_sees_no_change(paths, plans, monkeypatch, text,
                                               ) -> None:
    """The files and the words as they were before there were others."""
    team, slack = paths.root.parent, Slack()
    file = team / "configs" / "personas.yaml"
    file.unlink() if text is None else file.write_text(text)
    monkeypatch.setattr(drive_feed, "_notifier", lambda team: slack)
    tasks(paths)
    plans.set(90, 90)
    check(paths)
    why = ("the Claude plan is at 90% of its 5-hour limit; drives pause at "
           "75% of the 5-hour limit")
    then = {"paused": True, "why": why, "until": NOW + 3 * 3600, "ends": 0.0,
            "told": None, "unread": "", "unread_told": False, "hours": False}
    assert (paths.root / OWN).read_text() == json.dumps(then) + "\n"
    drive_feed._unit_ended(team, None, {}, NOW)
    assert slack.texts[0] == (
        f"Tigers pauses its work: {why}. No new drive starts, and a running "
        f"one stops after the step it is on. Work goes on by itself once the "
        f"plan is below that.")
    assert (paths.root / OWN).read_text() == json.dumps(
        {**then, "told": 0.0}) + "\n"
    due.record_refusal(paths, BillingCheck(("a",)), "u")
    mark = paths.root / ".billing-refused"
    at = json.loads(mark.read_text())["refused_at"]
    assert mark.read_text() == json.dumps(
        {"refused_at": at, "unit": "u", "reasons": ["a"]}, indent=2) + "\n"
    assert files(paths) == [".billing-refused", OWN]
    assert ug.status_lines(ug.last(), NOW, paths) == [
        "plan usage:   5-hour 90%, weekly 10%, read 0 min ago",
        *(ug._line_text(ug.Line(n, 75, ug.DEFAULT), paths) for n in ug.NAMES),
        f"paused:       {why}"]
    assert {*then, "share", "line_ends"} == set(asdict(ug.Pause()))
