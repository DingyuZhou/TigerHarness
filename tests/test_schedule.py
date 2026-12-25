"""``tigerharness schedule``: tasks that repeat. Nothing here reaches
systemd: the units are files in the sandboxed folder, ``systemctl`` is a
recorder and ``systemd-analyze`` a stand-in."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tigerharness import cli, dismiss, schedule, units
from tigerharness import drive_timer as dt
from tigerharness import remote_control as rc
from tigerharness.journal.models import Status

BRIEF = "# Tidy the docs\n\nCut what is stale. Ünïcode, 100% and $HOME stay.\n"
TIMES = ("  Original form: Mon 09:00\n"
         "    Next elapse: Mon 2026-12-28 09:00:00 PST\n"
         "       From now: 3 days left\n"
         "   Iteration #2: Mon 2027-01-04 09:00:00 PST\n")


class Slack:
    """A stand-in notifier, and the factory that gives it."""

    def __init__(self, ok: bool = True) -> None:
        self.ok, self.texts = ok, []

    def __call__(self) -> "Slack":
        return self

    def dm_text(self, text: str) -> bool:
        self.texts.append(text)
        return self.ok


class Systemctl:
    """Records each call; *fail* names the verbs that fail."""

    def __init__(self, *fail: str, out: str = "") -> None:
        self.fail, self.out, self.calls = fail, out, []

    def __call__(self, args: list[str]):
        self.calls.append(args)
        bad = args[0] in self.fail
        return subprocess.CompletedProcess(args, int(bad), self.out,
                                           "no" if bad else "")


def _team(root: Path, name: str = "Tigers") -> Path:
    team = root / name
    (team / "configs").mkdir(parents=True)
    (team / "configs" / "personas.yaml").write_text(
        "personas:\n  - name: Ada\n    aliases: [Lady A]\n")
    agents = team / ".claude" / "agents"
    agents.mkdir(parents=True)
    (agents / "Ada.md").write_text("You are Ada.\n")
    th = team / ".venv" / "bin" / "tigerharness"
    th.parent.mkdir(parents=True)
    th.write_text("#!/bin/sh\n")
    th.chmod(0o755)
    return team


@pytest.fixture
def team(tmp_path: Path) -> Path:
    return _team(tmp_path)


@pytest.fixture
def brief(tmp_path: Path) -> Path:
    path = tmp_path / "brief.md"
    path.write_text(BRIEF, encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def analyze(monkeypatch):
    """What ``systemd-analyze calendar`` and ``<tigerharness> schedule run
    --help`` say: (exit, output) by the program's name."""
    said = {"systemd-analyze": (0, TIMES), "tigerharness": (0, "")}

    def probe(argv: list[str]):
        code, out = said[Path(argv[0]).name]
        return subprocess.CompletedProcess(argv, code, out, "")

    monkeypatch.setattr(dt, "_probe", probe)
    return said


def _add(team: Path, brief: Path, **given):
    args = {"name": "tidy", "when": "Mon 09:00", "persona": "Ada",
            "brief": brief, "runner": Systemctl(), "log_notifier": Slack()}
    return schedule.add(team, **{**args, **given})


def _tasks(team: Path) -> list[str]:
    folder = team / "journal" / "active"
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def _set_state(team: Path, task: str, state: str) -> None:
    path = team / "journal" / "active" / task / "status.json"
    path.write_text(json.dumps({**json.loads(path.read_text()),
                                "state": state}))


# ------------------------------------------------------------------- add


def test_add_writes_the_units_and_turns_the_timer_on(team, brief):
    runner, slack = Systemctl(), Slack()
    result = _add(team, brief, runner=runner, log_notifier=slack,
                  persona="lady a")
    assert result.ok and result.changed, result.messages
    timer = "claude-schedule-tigers.tidy.timer"
    assert runner.calls == [["daemon-reload"],
                            ["clean", "--what=state", timer],
                            ["enable", "--now", timer]]
    unit_dir = rc.default_unit_dir()
    service = unit_dir / "claude-schedule-tigers.tidy.service"
    text, when = service.read_text(), (unit_dir / timer).read_text()
    assert f"WorkingDirectory={team}\n" in text
    assert (f"ExecStart={team}/.venv/bin/tigerharness schedule run tidy "
            f"--team-dir {team}\n") in text
    assert "MemoryMax=" in text and "Type=oneshot\n" in text
    assert "OnCalendar=Mon 09:00\n" in when and "Persistent=true\n" in when
    assert f"Unit={service.name}\n" in when
    assert rc.stamp_matches(text) and rc.stamp_matches(when)
    assert schedule.read(service) == schedule.Schedule(
        name="tidy", when="Mon 09:00", persona="Ada",
        title="Tidy the docs", brief=BRIEF)
    assert "Mon 2026-12-28 09:00:00 PST; Mon 2027-01-04" in result.messages[0]
    assert slack.texts == ['Repeating task set up: "Tidy the docs", for Ada, '
                           'next Mon 2026-12-28 09:00:00 PST.']


def test_the_longest_brief_can_be_read_back(team, brief):
    """Its units must stay under what tigerharness reads of a unit file."""
    brief.write_text("# x\n" + "y" * (schedule.BRIEF_MAX - 4))
    assert _add(team, brief, title="t" * schedule.TITLE_MAX).ok
    s = schedule.read(schedule.owned_services(team)[0])
    assert s.brief == brief.read_text()
    brief.write_text(brief.read_text() + "y")
    result = _add(team, brief, name="other")
    assert not result.ok and "longer than 32 KB" in result.messages[0]


@pytest.mark.parametrize(("given", "said"), [
    ({"name": "Tidy"}, "small letters"),
    ({"name": "a--b"}, "small letters"),
    ({"name": "../x"}, "small letters"),
    ({"name": "x" * 31}, "at most 30"),
    ({"persona": "Bob"}, "no such persona"),
    ({"title": "a\0b"}, "no control character"),
    ({"title": "x" * 201}, "at most 200 characters"),
    ({"title": "back\\slash"}, "no backslash"),
    ({"when": "Mon 09:00\nOnBootSec=1"}, "is not a time"),
    ({"when": "%h"}, "is not a time"),
    ({"when": ""}, "is not a time"),
])
def test_add_refuses_what_no_run_could_queue(team, brief, given, said):
    runner = Systemctl()
    result = _add(team, brief, runner=runner, **given)
    assert not result.ok and said in result.messages[0]
    assert result.messages[0].endswith("Nothing was changed.")
    assert runner.calls == [] and schedule.owned_units(team) == []


@pytest.mark.parametrize(("text", "said"), [
    (b"  \n", "is empty"), (b"no heading\n", "no title"),
    (b"# \xff\n", "brief.md is not UTF-8 text"),
])
def test_add_refuses_a_brief_that_is_no_brief(team, brief, text, said):
    brief.write_bytes(text)
    result = _add(team, brief)
    assert not result.ok and said in result.messages[0]
    brief.unlink()
    assert "no file" in _add(team, brief).messages[0]


@pytest.mark.parametrize(("heading", "title"), [
    ("# \u6bcf\u5468\u3000\u6574\u7406", "\u6bcf\u5468 \u6574\u7406"),  # a full-width space
    ("\ufeff# With a BOM", "With a BOM"),
    ("# Say \"hi\" \U0001f468\u200d\U0001f4bb 100%", "Say \"hi\" \U0001f468\u200d\U0001f4bb 100%"),
])
def test_an_everyday_heading_is_a_title(team, brief, heading, title):
    brief.write_text(heading + "\n\nDo it.\n", encoding="utf-8")
    result = _add(team, brief)
    assert result.ok, result.messages
    assert schedule.read(schedule.owned_services(team)[0]).title == title


@pytest.mark.parametrize(("program", "answer", "said"), [
    ("systemd-analyze", (1, ""), "systemd does not know the time"),
    ("systemd-analyze", (0, "    Next elapse: never\n"), "never comes"),
    ("tigerharness", (2, ""), "too old or broken"),
])
def test_add_asks_first(team, brief, analyze, program, answer, said):
    analyze[program] = answer
    result = _add(team, brief)
    assert not result.ok and said in result.messages[0]


def test_add_without_systemd_analyze(team, brief, monkeypatch):
    def gone(argv):
        raise FileNotFoundError("systemd-analyze")

    monkeypatch.setattr(dt, "_probe", gone)
    result = _add(team, brief)
    assert not result.ok and "cannot ask systemd" in result.messages[0]


def test_add_needs_a_team_systemd_and_a_tigerharness(team, brief, tmp_path,
                                                     monkeypatch):
    result = _add(tmp_path, brief)
    assert not result.ok and "is not a team's folder" in result.messages[0]
    (team / ".venv" / "bin" / "tigerharness").unlink()
    result = _add(team, brief)
    assert not result.ok and "--tigerharness PATH" in result.messages[0]
    monkeypatch.setattr(rc, "_have_systemctl", lambda: False)
    result = _add(team, brief)
    assert not result.ok and "no systemctl" in result.messages[0]


@pytest.mark.parametrize("marker", ["TIGERHARNESS_DRIVE_UNIT",
                                    "TIGERHARNESS_WORKER_UNIT"])
def test_a_drive_or_a_worker_sets_up_and_removes_none(team, brief, marker,
                                                      monkeypatch):
    assert _add(team, brief).ok
    before = [u.read_bytes() for u in schedule.owned_units(team)]
    monkeypatch.setenv(marker, "x")
    runner = Systemctl()
    for result in (_add(team, brief, runner=runner, replace=True),
                   schedule.remove(team, "tidy", runner=runner)):
        assert not result.ok and "for the Operator" in result.messages[0]
    assert runner.calls == []
    assert [u.read_bytes() for u in schedule.owned_units(team)] == before


def test_replace_writes_it_anew(team, brief):
    assert _add(team, brief).ok
    result = _add(team, brief, title="Other")
    assert not result.ok and "pass --replace" in result.messages[0]
    runner, slack = Systemctl(), Slack()
    result = _add(team, brief, title="Other", replace=True, runner=runner,
                  log_notifier=slack)
    assert result.ok and result.messages[0].startswith('changed: "Other"')
    assert [c[0] for c in runner.calls] == ["stop", "daemon-reload", "clean",
                                            "enable"]
    assert "Repeating task changed" in slack.texts[0]
    assert schedule.read(schedule.owned_services(team)[0]).title == "Other"


def test_another_folders_unit_is_left_alone(team, brief, tmp_path):
    assert _add(team, brief).ok
    twin = _team(tmp_path / "elsewhere")
    result = _add(twin, brief, replace=True)
    assert not result.ok and "is another folder's" in result.messages[0]
    assert schedule.owned_services(twin) == []
    assert not schedule.remove(twin, "tidy", runner=Systemctl()).ok
    assert len(schedule.owned_units(team)) == 2


def test_a_step_of_add_that_fails_says_so(team, brief, monkeypatch):
    result = _add(team, brief, runner=Systemctl("enable"))
    assert not result.ok and "is written but not on" in result.messages[-1]
    result = _add(team, brief, replace=True, runner=Systemctl("clean"))
    assert result.ok and "a first task may be queued" in result.messages[0]
    result = _add(team, brief, replace=True, title="Other",
                  runner=Systemctl("stop"))
    assert not result.ok
    assert schedule.read(schedule.owned_services(team)[0]).title != "Other"

    def full(path, text):
        raise OSError("disk full")

    monkeypatch.setattr(dt, "_write", full)
    result = _add(team, brief, replace=True)
    assert not result.ok and "disk full. tidy is not on." in result.messages[-1]


# ------------------------------------------------------------------- run


def test_run_queues_the_brief_as_a_task(team, brief):
    _add(team, brief)
    brief.write_text("changed later")
    result = schedule.run(team, "tidy", log_notifier=Slack())
    assert result.ok, result.messages
    [task] = _tasks(team)
    assert result.messages == [f"queued {task}"]
    folder = team / "journal" / "active" / task
    assert (folder / "task.md").read_text(encoding="utf-8") == BRIEF
    status = Status.from_json((folder / "status.json").read_text())
    assert (status.title, status.persona, status.state, status.autonomy) == (
        "Tidy the docs", "Ada", "pending", "judgement")
    assert (team / "journal" / "operator").is_dir()


@pytest.mark.parametrize("state", ["pending", "in_progress", "blocked",
                                   "paused"])
def test_a_run_is_skipped_while_the_last_task_is_open(team, brief, state):
    _add(team, brief)
    _add(team, brief, name="tidy-up")
    schedule.run(team, "tidy")
    [task] = _tasks(team)
    _set_state(team, task, state)
    slack = Slack()
    result = schedule.run(team, "tidy", log_notifier=slack)
    assert result.ok and not result.changed and _tasks(team) == [task]
    assert f"{task}, is still open ({state})" in result.messages[0]
    assert f"still open ({state})" in slack.texts[0]
    # Another schedule's task, whatever its name begins with, is another's.
    assert schedule.run(team, "tidy-up").changed
    _set_state(team, task, "done")
    assert schedule.run(team, "tidy").changed


def test_a_parked_or_unreadable_task_is_open(team, brief):
    _add(team, brief)
    schedule.run(team, "tidy")
    [task] = _tasks(team)
    journal = team / "journal"
    (journal / "active" / task).rename(journal / "needs_input" / task)
    assert not schedule.run(team, "tidy").changed
    (journal / "needs_input" / task / "status.json").write_text("{")
    result = schedule.run(team, "tidy")
    assert not result.changed and "(unreadable)" in result.messages[0]
    (journal / "needs_input" / task).rename(journal / "done" / task)
    assert schedule.run(team, "tidy").changed


def test_a_run_that_fails_tells_the_operator(team, brief, monkeypatch):
    slack = Slack()
    result = schedule.run(team, "tidy", notifier=slack)
    assert not result.ok and "(it has: none)" in result.messages[0]
    _add(team, brief)
    result = schedule.run(team, "tidu", notifier=slack)
    assert not result.ok and "(it has: tidy)" in result.messages[0]
    assert slack.texts == []  # a slip of the hand: nothing waits for them
    (team / ".claude" / "agents" / "Ada.md").unlink()
    result = schedule.run(team, "tidy", notifier=slack)
    assert not result.ok and _tasks(team) == []
    assert slack.texts[-1].startswith(
        'Tigers: the repeating task "Tidy the docs" could not be queued: '
        'the team has no persona Ada.')

    def broken(*a):
        raise RuntimeError("odd")

    monkeypatch.setattr(schedule, "open_task", broken)
    result = schedule.run(team, "tidy", notifier=Slack(ok=False))
    assert not result.ok
    assert result.messages == ["tidy was not queued: odd (and the Slack note "
                               "about it did not go)"]


def test_slack_never_fails_a_run(team, brief, monkeypatch):
    """No token: no note. A Slack that raises: a warning."""
    from tigerharness.slack_bridge.notify import SlackNotifier

    asked = []
    for name in ("try_load", "for_log_channel"):
        monkeypatch.setattr(
            SlackNotifier, name, classmethod(
                lambda cls, base=None, name=name: asked.append((name, base))))
    _add(team, brief, log_notifier=None)
    agent = team / ".claude" / "agents" / "Ada.md"
    agent.rename(agent.with_suffix(".x"))
    assert not schedule.run(team, "tidy").ok
    agent.with_suffix(".x").rename(agent)
    assert asked == [("for_log_channel", team), ("try_load", team)]

    def down():
        raise OSError("down")

    schedule.run(team, "tidy")
    result = schedule.run(team, "tidy", log_notifier=down)
    assert result.ok and "skipped tidy" in result.messages[0]


def test_slack_text_is_escaped(team, brief):
    slack = Slack()
    _add(team, brief, title="a <!channel> & b", log_notifier=slack)
    assert "a &lt;!channel&gt; &amp; b" in slack.texts[0]


# ---------------------------------------------------- list, show, remove


def test_list_and_show(team, brief):
    assert schedule.listing(team).messages == ["Tigers has no repeating tasks"]
    _add(team, brief)
    timers = Systemctl(out="Mon 2026-12-28 09:00:00 PST 3 days - - "
                           "claude-schedule-tigers.tidy.timer x\n")
    [said] = schedule.listing(team, runner=timers).messages
    assert said == ('tidy: "Tidy the docs", for Ada\n'
                    '  when: "Mon 09:00", next Mon 2026-12-28 09:00:00 PST\n'
                    '  open: no task')
    schedule.run(team, "tidy")
    [said] = schedule.listing(team, runner=timers).messages
    assert f"open: {_tasks(team)[0]} (pending)" in said
    assert schedule.show(team, "tidy").messages[0].endswith(BRIEF)
    assert not schedule.show(team, "nope").ok


@pytest.mark.parametrize(("old", "new", "why"), [
    ("Persona=Ada", "", "no Persona= line"),
    ("Brief=", "Brief=?", "base64"),
    ("Brief=", "#", "no brief in it"),
])
def test_a_unit_that_holds_no_schedule_is_named(team, brief, old, new, why):
    _add(team, brief)
    [service] = schedule.owned_services(team)
    service.write_text(service.read_text().replace(old, new))
    result = schedule.listing(team, runner=Systemctl())
    assert not result.ok and why in result.messages[0]
    assert str(service) in result.messages[0]
    slack = Slack()
    assert not schedule.run(team, "tidy", notifier=slack).ok
    assert "could not be queued" in slack.texts[0]


def test_remove_ends_it_and_keeps_its_task(team, brief):
    _add(team, brief)
    _add(team, brief, name="other")
    schedule.run(team, "tidy")
    task = _tasks(team)
    assert not schedule.remove(team, "nope", runner=Systemctl()).ok
    result = schedule.remove(team, "tidy", runner=Systemctl("stop"))
    assert not result.ok and len(schedule.owned_units(team)) == 4
    runner, slack = Systemctl(), Slack()
    result = schedule.remove(team, "tidy", runner=runner, log_notifier=slack)
    assert result.ok and result.changed
    assert runner.calls == [
        ["stop", "claude-schedule-tigers.tidy.timer"],
        ["stop", "claude-schedule-tigers.tidy.service"],
        ["disable", "claude-schedule-tigers.tidy.timer"], ["daemon-reload"]]
    assert [u.name for u in schedule.owned_units(team)] == [
        "claude-schedule-tigers.other.timer",
        "claude-schedule-tigers.other.service"]
    assert slack.texts == ["Repeating task removed: tidy. It is not queued "
                           "any more."]
    assert _tasks(team) == task


def test_units_and_dismiss_know_a_schedule(team, brief):
    _add(team, brief)
    unit_dir = rc.default_unit_dir()
    files = units.files_in(unit_dir)
    assert {u.path.name: u.here for u in units.find(team, files).units} == {
        "claude-schedule-tigers.tidy.service": True,
        "claude-schedule-tigers.tidy.timer": True}
    assert set(units._made_by(team, unit_dir).values()) == {"tigerharness"}
    plan = dismiss.build_team_plan(team="Tigers", teams_root=team.parent)
    assert "claude-schedule-tigers.tidy.timer" in dismiss.render_preview(plan)


# ---------------------------------------------------------- command line


def test_the_command_line(team, brief, capsys, monkeypatch):
    monkeypatch.chdir(team)
    assert cli.main(["schedule", "add", "tidy", "--when", "Mon 09:00",
                     "--persona", "Ada", "--brief", str(brief)]) == 0
    assert "to end it: tigerharness schedule remove tidy" in (
        capsys.readouterr().out)
    assert cli.main(["schedule", "list"]) == 0
    assert 'tidy: "Tidy the docs"' in capsys.readouterr().out
    assert cli.main(["schedule", "show", "tidy"]) == 0
    assert "Cut what is stale" in capsys.readouterr().out
    assert cli.main(["schedule", "run", "tidy"]) == 0
    assert "queued " in capsys.readouterr().out
    assert cli.main(["schedule", "remove", "tidy"]) == 0
    assert "removed " in capsys.readouterr().out
    assert cli.main(["schedule", "remove", "tidy"]) == 1
    assert "no schedule 'tidy'" in capsys.readouterr().err
    assert cli.main(["schedule", "list", "--team-dir", str(brief.parent)]) == 1
    assert "is not a team's folder" in capsys.readouterr().err
    cli.main(["--help"])
    assert "schedule  " in capsys.readouterr().out
