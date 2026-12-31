"""The drive timer starts a drive on its task's vendor (ADR 0019, section 10,
step F4): which tasks get one, what runs, what the unit has to say first, and
the word for the workers."""
from __future__ import annotations

import dataclasses
import json
import os
import shlex
from pathlib import Path

import pytest

from tests.conftest import guard_team, usage_answer
from tests.journal.test_cli import _seed
from tests.test_drive_timer import FakeSlack
from tests.test_drive_timer_parallel import Systemd, _line
from tests.test_due_by_vendor import (  # noqa: F401 - the fixtures
    NOW, SIGNED_OUT, Mate, look, mate, out, paths, roster, tasks,
)
from tigerharness import (
    drive_feed, drive_slots, drive_timer as dt, init, markers, next_drive,
    one_login, persona_model, shims, systemd as sd, vendor_waits, vendors,
)
from tigerharness.journal import board, due, owner
from tigerharness.journal.lock import TaskLockTimeout
from tigerharness.journal.models import State
from tigerharness.journal.paths import JournalPaths
from tigerharness.vendors import answers
from tigerharness.vendors.answers import (
    DONE, STOPPED, CannotStart, Drive, Ended, Event, Look, Problem,
)


class Tool:
    """The made-up vendor's program: a script that writes its words down."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir()
        self.program = folder / "madeup"
        self.said = folder / "said"
        self.does("exit 0")

    def does(self, line: str) -> None:
        self.program.write_text(
            f"#!/bin/sh\nprintf '%s\\n' \"$@\" > {self.said}\n{line}\n")
        self.program.chmod(0o755)

    def drive(self, **given: object) -> Drive:
        return dataclasses.replace(Drive(
            called="madeup run",
            words=lambda job: [job.program, "run", job.name, job.model,
                               job.prompt],
            start=lambda team, words, env: answers.Command(
                [*words, "guarded"], dict(env)),
            read=lambda words: ({}, list(words[1:])),
            program=lambda: self.program if self.program.exists() else None,
            guard_lacks=lambda team, path: [],
            takes=lambda model: model.startswith("made")), **given)


@pytest.fixture
def tool(tmp_path) -> Tool:
    return Tool(tmp_path / "madeup-bin")


@pytest.fixture
def team(paths, mate, tool, made_up_vendor):  # noqa: F811
    """A Claude team whose Bo works on the made-up vendor."""
    made_up_vendor(
        command=tool.drive(), find=lambda: answers.Found("/bin/madeup", "1"),
        billing=lambda *a, **k: mate.bill,
        ready=lambda team, words: list(mate.problems),
        ended=lambda output, code: Ended(STOPPED if code == 9 else DONE),
        events=lambda output: [Event("end", "made-up's last words")],
        limits=None)
    return guard_team(paths.root.parent)


def bins(tmp_path: Path) -> dict:
    out = {}
    for name in ("claude", "tigerharness"):
        path = tmp_path / "bins" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("#!/bin/sh\n")
        path.chmod(0o755)
        out["program" if name == "claude" else "tigerharness_bin"] = path
    return out


def install(team: Path, tmp_path: Path, **given) -> dt.Result:
    return dt.install(team, **{**bins(tmp_path), "path_env": "/usr/bin",
                               **given})


def service(team: Path) -> Path:
    return sd.default_unit_dir() / dt.service_name(team)


def units(team: Path) -> dict[str, str]:
    return {p.name: p.read_text() for p in sorted(
        sd.default_unit_dir().glob("claude-drive-*"))}


def nobody_near(monkeypatch) -> None:
    monkeypatch.setattr(owner, "claiming_vendor", lambda **k: None)


# --------------------------------------------------- what the unit may start


def test_install_writes_the_teammates_vendor(team, tmp_path, tool) -> None:
    res = install(team, tmp_path)
    assert res.ok, res.messages
    assert dt.also_in(service(team)) == ("made-up",)
    drive = units(team)["claude-drive-tigers@.service"]
    assert ('drive-timer run --team-dir "$$d" --also made-up -- "$$@"'
            in drive)
    # Found by the units too, after the team's own programs.
    assert sd.read_unit_path_env(service(team)) == f"/usr/bin:{tool.folder}"
    assert "the timer may start Made Up from now on" in "\n".join(res.messages)
    assert dt._runs_in_slot(dt._exec_words(
        dt.template_path(service(team)), "ExecStart"))
    # Again: nothing to write, nothing to say.
    res = install(team, tmp_path)
    assert res.ok and not res.changed
    assert "Made Up" not in "\n".join(res.messages)
    assert ("teammates:    may also start Made Up" in dt.status(
        team, runner=Systemd()).messages)


@pytest.mark.parametrize("text", [
    "personas:\n  - name: Ada\n  - name: Bo\n",
    "personas:\n  - {name: Ada, vendor: claude}\n  - {name: Bo}\n"])
def test_a_team_with_one_vendor_has_the_units_it_had(
        team, tmp_path, monkeypatch, text, capfd) -> None:
    file = team / "configs" / "personas.yaml"
    file.write_text(text)
    monkeypatch.setattr(dt, "_a_person_asked", lambda: 1 / 0)  # not asked
    res = install(team, tmp_path)
    assert res.ok, res.messages
    assert "Made Up" not in "\n".join(res.messages)
    given = bins(tmp_path)
    path = "/usr/bin"
    here = units(team)
    assert dt.RUN_SCRIPT.replace("$", "$$") in here[
        "claude-drive-tigers@.service"]
    assert here["claude-drive-tigers@.service"] == dt.render_drive(
        team_dir=team, path_env=path, settings=dt.DriveSettings(), **given)
    assert here["claude-drive-tigers.service"] == dt.render_service(
        team_dir=team, path_env=path,
        tigerharness_bin=given["tigerharness_bin"])
    assert not any(line.startswith("teammates:") for line in dt.status(
        team, runner=Systemd()).messages)
    # And no file of its own, whatever happens to a drive or a check.
    journal = JournalPaths(root=team / "journal")
    _seed(journal, "a1", persona="Ada")
    slack = FakeSlack()
    for env in ({"SERVICE_RESULT": "exit-code", "EXIT_CODE": "exited",
                 "EXIT_STATUS": "126", "TIGERHARNESS_DRIVE_UNIT":
                 dt.drive_unit_name(team, "a1")}, {"SERVICE_RESULT": "success"}):
        dt.report(team, env=env, now=NOW, notifier=lambda: slack)
    assert not (journal.root / next_drive.FILE).exists()
    assert not (journal.root / next_drive.FAILED_FILE).exists()
    # What a drive of it runs is its unit's words, as they are.
    monkeypatch.setattr(dt, "_run_in_turn", lambda team, adapter, turn, unit,
                        argv, *rest: (adapter.name, argv))
    words = vendors.adapter("claude").command.words(answers.Job(
        program="/c", prompt="x", name="n"))
    assert drive(team, "a1", argv=words) == ("claude", words)


def test_a_roster_line_and_an_update_start_nothing(team, tmp_path, tool,
                                                   monkeypatch, capfd) -> None:
    """A drive wrote the line; a landing's refresh runs with nobody near."""
    roster(JournalPaths(root=team / "journal"), bo="")
    assert install(team, tmp_path, path_env=None).ok
    before = units(team)
    roster(JournalPaths(root=team / "journal"))
    nobody_near(monkeypatch)
    res = init._refresh_drive_timer(team)
    assert res is not None and res.ok and units(team) == before
    note, = [m for m in res.messages if "Made Up" in m]
    assert note.startswith("note: the roster gives a teammate Made Up, and "
                           "the timer may not start it yet")
    # So the check starts nothing for it, and not even asks its program.
    journal = JournalPaths(root=team / "journal")
    tasks(journal)
    c = look(journal)
    assert c.startable == ["a1"]
    assert list(c.by_vendor[1].troubles) == [due.UNNAMED]
    assert "if you did not, take the line out" in c.by_vendor[1].why()
    run = Systemd()
    board.write_parallel(journal, 3)
    assert dt.dispatch(team, runner=run) == 0
    assert run.started == [dt.drive_unit_name(team, "a1")]
    # And a drive that is started by hand does not either.
    assert drive(team, "b1") == dt.NO_SLOT_EXIT
    assert "this unit may not start Made Up" in capfd.readouterr().err
    assert not tool.said.exists()
    # A person's refresh allows it; a later one with nobody near keeps it.
    monkeypatch.setattr(dt, "_a_person_asked", lambda: True)
    assert init._refresh_drive_timer(team).ok
    assert dt.also_in(service(team)) == ("made-up",)
    monkeypatch.setattr(dt, "_a_person_asked", lambda: False)
    assert not init._refresh_drive_timer(team).changed
    assert look(journal).startable == ["a1", "b1"]
    # A roster nobody can read changes nothing; the line taken out does.
    file = team / "configs" / "personas.yaml"
    text = file.read_text()
    file.write_text("personas: [\n  vendor: made-up\n")
    assert not init._refresh_drive_timer(team).changed
    file.write_text(text.replace("    vendor: made-up\n", ""))
    assert init._refresh_drive_timer(team).changed
    assert dt.also_in(service(team)) == ()


def test_who_counts_as_a_person(monkeypatch, sandbox_proc) -> None:
    assert dt._a_person_asked()  # a chat: a claude above, no marker
    for marker in markers.MARKERS:
        with monkeypatch.context() as m:
            m.setenv(marker, "x")
            assert not dt._a_person_asked()
    # A variable can be unset; the unit it runs in cannot.
    (sandbox_proc.root / "self").mkdir(exist_ok=True)
    cgroup = sandbox_proc.root / "self" / "cgroup"
    cgroup.write_text("0::/user.slice/claude-drive-tigers@a1.service\n")
    assert not dt._a_person_asked()
    cgroup.write_text("0::/user.slice/some-update.service\n")
    assert dt._a_person_asked()
    nobody_near(monkeypatch)
    assert not dt._a_person_asked()  # an update's own unit
    monkeypatch.setattr(dt, "_has_terminal", lambda: True)
    assert dt._a_person_asked()


_REAL_TERMINAL = dt._has_terminal


@pytest.mark.parametrize("there", [True, False])
def test_a_terminal(monkeypatch, there, tmp_path) -> None:
    real, asked = os.open, []

    def fake(path, flags, *rest, **more):
        if path != "/dev/tty":
            return real(path, flags, *rest, **more)
        asked.append(path)
        if not there:
            raise OSError("no terminal")
        return real(os.devnull, os.O_RDWR)
    monkeypatch.setattr(os, "open", fake)
    assert _REAL_TERMINAL() is there and asked


def test_what_keeps_a_vendor_out_or_waiting(team, tmp_path, tool, monkeypatch,
                                            made_up_vendor) -> None:
    made_up_vendor(command=tool.drive(guard_lacks=lambda t, p: ["python3"]))
    res = install(team, tmp_path)
    assert res.ok and "its hard-limits guard runs python3" in "\n".join(
        res.messages)
    assert dt.also_in(service(team)) == ()
    # One that is named stays through a passing fault: no person is asked again.
    made_up_vendor(command=tool.drive())
    tool.program.unlink()
    said = "\n".join(install(team, tmp_path).messages)
    assert "note: `madeup` was not found, so the tasks" in said
    made_up_vendor(command=tool.drive(guard_lacks=lambda t, p: ["python3"]))
    assert "its hard-limits guard runs python3" in "\n".join(
        install(team, tmp_path).messages)
    assert dt.also_in(service(team)) == ("made-up",)


def test_the_teams_own_vendor_changes_only_when_a_person_asks(
        team, tmp_path, monkeypatch, tool) -> None:
    file = team / "configs" / "personas.yaml"
    file.write_text("personas:\n  - name: Ada\n")
    assert install(team, tmp_path).ok
    before = units(team)
    file.write_text("default_vendor: made-up\n" + file.read_text())
    monkeypatch.setattr(dt, "_a_person_asked", lambda: False)
    res = init._refresh_drive_timer(team)
    assert res.ok and not res.changed and units(team) == before
    assert "it starts Claude Code, and configs/personas.yaml now names Made Up" in (
        "\n".join(res.messages))
    monkeypatch.setattr(dt, "_a_person_asked", lambda: True)
    assert init._refresh_drive_timer(team).changed
    assert str(tool.program) in units(team)["claude-drive-tigers@.service"]


def test_units_that_cannot_be_read(team, tmp_path) -> None:
    assert dt.also_in(service(team)) == ()  # none installed
    assert dt.may_start(team, "made-up") and dt.installed_drives(team) == "backup"
    assert install(team, tmp_path, settings=dt.DriveSettings(drives="off")).ok
    assert dt.installed_drives(team) == "off"
    assert dt.may_start(team, "made-up") and not dt.may_start(team, "chatgpt")
    text = service(team).read_text()
    service(team).write_text(text.replace("ExecStart=", "ExecStart='"))
    dt.template_path(service(team)).unlink()
    assert dt.also_in(service(team)) == ()
    assert dt.installed_drives(team) == "backup"


# --------------------------------------------------------- which drives start


def dispatch(team: Path, capsys, running=(), **given) -> tuple[list[str], str]:
    run = Systemd([_line(t, team="tigers") for t in running])
    capsys.readouterr()
    assert dt.dispatch(team, runner=run, **given) == 0
    return ([dt.drive_task(team, u) for u in run.started],
            capsys.readouterr().out)


@pytest.mark.parametrize("claude, made_up, starts", [
    (10, "ok", ["a1", "b1"]), (10, "out", ["a1"]), (90, "ok", ["b1"]),
    (90, "out", [])])
def test_a_drive_starts_when_its_own_tool_can(
        team, paths, mate, capsys, claude, made_up, starts) -> None:  # noqa: F811
    tasks(paths)
    board.write_parallel(paths, 3)
    mate.claude.out = usage_answer(claude, 10, resets_at=None)
    if made_up == "out":
        mate.bill = SIGNED_OUT
    begun, said = dispatch(team, capsys)
    assert begun == starts
    assert ("waiting (Claude Code): a1: the Claude plan" in said) is (
        claude == 90)
    assert ("waiting (Made Up): b1: A session here" in said) is (
        made_up == "out")


def open_workers(monkeypatch, many: int) -> None:
    real = vendors.adapter

    def adapter(name):
        found = real(name)
        if found.workers is None:
            return found
        return dataclasses.replace(found, workers=dataclasses.replace(
            found.workers, open=lambda team: many))
    monkeypatch.setattr(vendors, "adapter", adapter)


def test_workers_and_drives_off_hold_back_their_own_vendor_alone(
        team, paths, capsys, monkeypatch) -> None:  # noqa: F811
    tasks(paths)
    board.write_parallel(paths, 3)
    begun, said = dispatch(team, capsys, drives="off")
    assert begun == ["b1"] and "a1: drives are off (workers do the" in said
    for many, words in ((1, "1 worker is open"), (2, "2 workers are open")):
        open_workers(monkeypatch, many)
        begun, said = dispatch(team, capsys)
        assert begun == ["b1"] and f"a1: {words}, and drives are" in said


def busy(paths, tid, sandbox_proc, cgroup: str, **given) -> None:  # noqa: F811
    held = sandbox_proc.other()
    (sandbox_proc.root / str(held.pid) / "cgroup").write_text(
        f"0::/{cgroup}\n")
    _seed(paths, tid, state=State.IN_PROGRESS, session_ref="t", owner=held,
          updated_at="2199-01-01T00:00:00Z", **given)


def test_workers_and_drives_stay_under_one_limit(
        team, paths, capsys, monkeypatch, sandbox_proc) -> None:  # noqa: F811
    """An unfinished task goes first, but not past what the claim allows."""
    _seed(paths, "b1", persona="Bo", state=State.IN_PROGRESS)
    busy(paths, "a1", sandbox_proc, "claude-worker-tigers.service",
         persona="Ada")
    board.write_parallel(paths, 1)
    assert dispatch(team, capsys)[0] == []
    board.write_parallel(paths, 2)
    assert dispatch(team, capsys)[0] == ["b1"]
    assert dispatch(team, capsys, running=["b1"])[0] == []


def test_the_oldest_task_first_whichever_vendors(team, paths, capsys) -> None:  # noqa: F811
    _seed(paths, "t1", persona="Bo")
    _seed(paths, "t2", persona="Ada")
    assert dispatch(team, capsys)[0] == ["t1"]
    # Its drive ended at its start: the others get their turn for an hour.
    env = {"SERVICE_RESULT": "exit-code", "EXIT_CODE": "exited",
           "TIGERHARNESS_DRIVE_UNIT": dt.drive_unit_name(team, "t1")}
    slack = FakeSlack()

    def ended(status: str) -> None:
        dt.report(team, env={**env, "EXIT_STATUS": status},
                  notifier=lambda: slack, log_notifier=lambda: slack)
    for status in ("77", "126", "127"):
        ended(status)
        begun, said = dispatch(team, capsys)
        assert begun == ["t2"] and "t1: the last drive ended before it" in said
    assert "`madeup` could not be started" in slack.sent[-1]
    (paths.root / next_drive.FAILED_FILE).unlink()
    for status in ("75", "1"):  # it waited for its login; it got going
        ended(status)
        assert dispatch(team, capsys)[0] == ["t1"]


@pytest.mark.parametrize("line", ["exit 1", "exit 0", "exit 127"])
def test_a_tool_that_gives_up_before_the_claim_holds_up_nobody(
        team, paths, tool, capsys, line) -> None:  # noqa: F811
    """A `model:` the tool does not know, say: no try is counted."""
    _seed(paths, "t1", persona="Bo", state=State.IN_PROGRESS, sessions=1)
    _seed(paths, "t2", persona="Ada")
    tool.does(line)
    assert dispatch(team, capsys)[0] == ["t1"]
    drive(team, "t1", ["made-up"])
    assert dispatch(team, capsys)[0] == ["t2"]


def test_a_drive_that_claimed_may_go_on_at_once(team, paths, tool,  # noqa: F811
                                                monkeypatch) -> None:
    tasks(paths)
    task = paths.task_dir("b1") / "status.json"

    def claims(*a, **k) -> int:
        task.write_text(json.dumps(
            {**json.loads(task.read_text()), "sessions": 1}))
        return 1
    monkeypatch.setattr(dt, "_run_in_turn", claims)
    assert drive(team, "b1", ["made-up"]) == 1
    assert not (paths.root / next_drive.FAILED_FILE).exists()
    monkeypatch.setattr(dt, "_run_in_turn", lambda *a: dt.NO_SLOT_EXIT)
    assert drive(team, "b1", ["made-up"]) == dt.NO_SLOT_EXIT
    assert not (paths.root / next_drive.FAILED_FILE).exists()


def test_one_job_at_a_time_on_a_teammates_login(
        team, paths, tool, capsys, monkeypatch, made_up_vendor) -> None:  # noqa: F811
    made_up_vendor(command=tool.drive(), login=lambda: Path("/x"), limits=None)
    for tid, who in (("b1", "Bo"), ("b2", "Bo"), ("c1", "Ada"), ("c2", "Ada")):
        _seed(paths, tid, persona=who)
    board.write_parallel(paths, 3)
    assert dispatch(team, capsys)[0] == ["b1", "c1", "c2"]
    monkeypatch.setattr(one_login, "taken", lambda a: "a drive of Lions")
    begun, said = dispatch(team, capsys)
    assert begun == ["c1", "c2"]
    assert "b1, b2: it works one job at a time, and a drive of Lions" in said
    # Its drive runs and has yet to take the login: no second beside it.
    monkeypatch.setattr(one_login, "taken", lambda a: "")
    board.write_parallel(paths, 5)
    assert dispatch(team, capsys, running=["b1"])[0] == ["c1", "c2"]


def test_a_look_that_says_nothing_can_start(team, paths, capsys, monkeypatch,  # noqa: F811
                                            ) -> None:
    from tigerharness import work_hours

    tasks(paths)
    monkeypatch.setattr(work_hours, "closed", lambda p, now: ("too late", 1.0))
    begun, said = dispatch(team, capsys)
    assert begun == [] and "waiting (Made Up): b1: too late" in said


# -------------------------------------------------------------- what it runs


def drive(team: Path, task: str, also=(), argv=("/bin/false", "x"), **given,
          ) -> int:
    return dt.run_drive(team, list(argv), also=also, env={
        markers.DRIVE_ENV: str(dt.drive_unit_name(team, task))}, **given)


def test_a_teammates_drive_runs_its_own_tool(team, paths, tool) -> None:  # noqa: F811
    tasks(paths)
    tool.does("exit 3")
    assert drive(team, "b1", ["made-up"]) == 3
    prompt = dt.PROMPT.format(task="b1")
    # Its tool loads no notebook, so the prompt names it.
    assert tool.said.read_text().splitlines() == [
        "run", "drive-tigers-b1", "",
        f"{prompt} {shims.answer(vendors.adapter('made-up'), 'notebook')(team, 'Bo').told}",
        "guarded"]


@pytest.mark.parametrize("persona, own", [
    ("Bo", lambda team, name: answers.Notebook(team / "notes")),  # loads them
    ("../Bo", None),  # names no notebook
    ("Bo", lambda team, name: 1 / 0),
])
def test_a_prompt_with_nothing_to_add(team, paths, tool, made_up_vendor,  # noqa: F811
                                      persona, own) -> None:
    made_up_vendor(command=tool.drive(), **({"notebook": own} if own else {}))
    _seed(paths, "b1", persona=persona)
    words = ["x", dt.PROMPT.format(task="b1")]
    assert dt._with_notebook(team, dt.drive_unit_name(team, "b1"),
                             vendors.adapter("made-up"), words) == words


def test_a_prompt_somebody_rewrote_and_a_check_stay(team, paths) -> None:  # noqa: F811
    tasks(paths)
    made, unit = vendors.adapter("made-up"), dt.drive_unit_name(team, "b1")
    assert dt._with_notebook(team, unit, made, ["Work b1."]) == ["Work b1."]
    for other in (dt.drive_unit_name(team, "gone"), "tigers-check"):
        prompt = [dt.PROMPT.format(task="b1")]
        assert dt._with_notebook(team, other, made, prompt) == prompt


def test_the_default_vendors_prompt_is_as_before(team, paths) -> None:  # noqa: F811
    tasks(paths)
    words = ["claude", "-p", dt.PROMPT.format(task="a1")]
    assert dt._with_notebook(team, dt.drive_unit_name(team, "a1"),
                             vendors.adapter("claude"), words) == words


def test_the_cli_takes_the_units_words(team, paths, tool, monkeypatch,  # noqa: F811
                                       tmp_path) -> None:
    """The installed line, as systemd and the shell hand it on."""
    tasks(paths)
    assert install(team, tmp_path).ok
    words = dt._exec_words(dt.template_path(service(team)), "ExecStart")
    line = shlex.split(words[2].partition("exec ")[2])
    assert line[:2] == ["$t", "drive-timer"]
    argv = [w for w in line[2:] if w != "$@"]
    argv[argv.index("$d")] = str(team)
    monkeypatch.setenv(markers.DRIVE_ENV, dt.drive_unit_name(team, "b1"))
    assert dt.main([*argv, *words[6:]]) == 0
    assert tool.said.exists()


@pytest.mark.parametrize("front, model", [
    ("model: made-2", "made-2"), ("model: 'made-2'  # fast", "made-2"),
    ("name: Bo", ""), ("model: inherit", ""), ("model: opus", ""),
    ("model: made-2 --yolo", ""), ("model: -made", ""), (None, "")])
def test_the_teammates_model(team, paths, tool, front, model) -> None:  # noqa: F811
    tasks(paths)
    if front is not None:
        file = team / ".claude" / "agents" / "Bo.md"
        file.parent.mkdir(parents=True)
        file.write_text(f"---\nname: Bo\n{front}\n---\nmodel: made-9\n")
    assert drive(team, "b1", ["made-up"]) == 0
    assert tool.said.read_text().splitlines()[2] == model


def test_a_file_that_names_no_model(team, tool) -> None:
    file = team / ".claude" / "agents" / "Bo.md"
    file.parent.mkdir(parents=True)
    its = vendors.adapter("made-up")
    for text in ("model: made-2\n", "---\nmodel: made-2\n"):
        file.write_text(text)
        assert persona_model.of(team, its, "Bo") == ""
    for persona in (None, "", "../agents/Bo", "a\0b"):
        assert persona_model.of(team, its, persona) == ""
    file.write_text("---\nmodel: made-2\n---\n")
    assert persona_model.of(team, its, "Bo") == "made-2"
    plain = dataclasses.replace(its, command=tool.drive(takes=None))
    assert persona_model.of(team, plain, "Bo") == ""


@pytest.mark.parametrize("vendor, yes, no", [
    ("claude", ["opus[1m]", "Sonnet", "claude-opus-5-6"], ["gpt-6-astra"]),
    ("chatgpt", ["gpt-6-astra"], ["opus[1m]", "claude-opus-5-6"]),
    ("opencode", ["openai/gpt-6-astra"], ["opus", "gpt-6-astra"])])
def test_whose_model_a_name_is(vendor, yes, no) -> None:
    takes = vendors.adapter(vendor).command.takes
    assert all(map(takes, yes)) and not any(map(takes, no))


def test_drives_that_do_not_start(team, paths, tool, capfd) -> None:  # noqa: F811
    tasks(paths)
    tool.program.unlink()
    assert drive(team, "b1", ["made-up"]) == dt.NOT_FOUND_EXIT
    assert "cannot start madeup: it was not found" in capfd.readouterr().err
    roster(paths, bo="mistyped")
    assert drive(team, "b1", ["made-up"]) == dt.NO_SLOT_EXIT
    assert "none of" in capfd.readouterr().err


def test_whose_words_a_unit_runs(team, paths) -> None:  # noqa: F811
    """Another vendor's only for a task there is, in that task's own unit."""
    tasks(paths)
    (paths.active / "bad").mkdir()
    (paths.active / "bad" / "status.json").write_text("{")
    for unit in ("claude-drive-tigers.service", "x", dt.drive_unit_name(
            team, "a1"), dt.drive_unit_name(team, "gone"),
            dt.drive_unit_name(team, "bad")):
        assert dt._for_a_teammate(team, unit, ("made-up",)) is None
    assert drive(team, "b1", argv=["true"]) == 0  # the health check


# ------------------------------------------------------------ how it is read


def failed(team: Path, status: str, now: float = NOW) -> tuple[dt.Result, list]:
    slack = FakeSlack()
    res = dt.report(team, env={
        "SERVICE_RESULT": "exit-code", "EXIT_CODE": "exited",
        "EXIT_STATUS": status, "TIGERHARNESS_DRIVE_UNIT":
        dt.drive_unit_name(team, "b1")}, now=now, notifier=lambda: slack,
        log_notifier=lambda: slack)
    return res, slack.sent


def test_a_guard_that_is_off_is_told_of_its_own_tool(team, paths, mate) -> None:  # noqa: F811
    tasks(paths)
    mate.problems = (Problem("made-hook", "its hook is gone", "put it back"),)
    said, = failed(team, "77")[1]
    assert "the hard-limits guard is not in force: its hook is gone" in said
    mate.problems = ()
    said, = failed(team, "77")[1]
    assert "A look now finds nothing wrong" in said


@pytest.mark.parametrize("does, key", [
    (Look([], [Problem("tools-odd", "an odd tool", "look")]), "tools-odd"),
    (CannotStart(OSError("no")), "madeup cannot be started")])
def test_the_look_at_a_teammates_tools(team, paths, tool, made_up_vendor,  # noqa: F811
                                       does, key) -> None:
    tasks(paths)
    asked = []

    def its_look(argv, env, **given):
        asked.append(argv)
        if isinstance(does, Exception):
            raise does
        return does
    made_up_vendor(command=tool.drive(), look=its_look,
                   ended=lambda o, c: Ended(DONE))
    said, = failed(team, "77")[1]
    assert (key if "start" in key else "an odd tool") in said
    assert asked[0][0] == str(tool.program) and asked[0][-1] == "guarded"


def test_an_end_is_read_by_the_drives_own_tool(team, paths, monkeypatch,  # noqa: F811
                                               ) -> None:
    tasks(paths)
    assert "Something sent it a stop signal" in failed(team, "9")[1][0]
    assert not drive_feed.ended_by_stop_signal(team, "9", "a1")
    assert not drive_feed.ended_by_stop_signal(team, "9")
    monkeypatch.setattr(drive_feed, "_notifier", lambda team: FakeSlack())
    feed = drive_feed.open_feed(team, "b1", {}, vendors.adapter("made-up"))
    assert feed is not None
    feed.finish()
    assert feed._record["summary"] == "made-up's last words"


def test_the_feed_of_a_drive_gets_its_own_tool(team, paths, monkeypatch,  # noqa: F811
                                               ) -> None:
    tasks(paths)
    asked = []
    monkeypatch.setattr(drive_feed, "open_feed", lambda team, task, env,
                        adapter: asked.append((task, adapter.name)))
    assert drive(team, "b1", ["made-up"]) == 0
    assert asked == [("b1", "made-up")]


def test_a_drive_that_found_the_login_taken(team, paths, tool,  # noqa: F811
                                            made_up_vendor) -> None:
    tasks(paths)
    made_up_vendor(command=tool.drive(), login=lambda: Path("/x"),
                   ended=lambda o, c: Ended(DONE))
    res = dt.report(team, env={
        "SERVICE_RESULT": "success", "EXIT_CODE": "exited",
        "EXIT_STATUS": "75", "TIGERHARNESS_DRIVE_UNIT":
        dt.drive_unit_name(team, "b1")}, now=NOW)
    assert res.messages[0].endswith("or another job has the login")


def test_the_tools_a_teammates_drive_turned_off(
        team, paths, tool, made_up_vendor, monkeypatch) -> None:  # noqa: F811
    made_up_vendor(command=tool.drive(),
                   new_tool=lambda name: name == "made_new")
    drive_feed.tools_turned_off(team, ("made_new",), NOW)
    assert "made_new" in drive_feed.tools_off_text(team, NOW)
    posted = []
    monkeypatch.setattr(drive_feed, "_post",
                        lambda slack, text, *rest: posted.append(text) or "1")
    drive_feed._tell_tools_off(paths, "Tigers", object(), NOW)
    assert posted[0].startswith("Tigers: Made Up offers the drives a new tool")


# ------------------------------------------------------ the word for workers


def word(team: Path, now: float = NOW) -> dict[str, str]:
    """What the check's report leaves for the workers."""
    env = {"SERVICE_RESULT": "exec-condition"}
    dt.report(team, env=env, now=now, notifier=lambda: FakeSlack())
    return next_drive.named(JournalPaths(root=team / "journal"), now)


def test_the_word_while_the_board_is_full(
        team, paths, mate, monkeypatch, sandbox_proc) -> None:  # noqa: F811
    busy(paths, "a0", sandbox_proc, "claude-worker-tigers.service",
         persona="Ada")
    open_workers(monkeypatch, 1)
    tasks(paths)
    assert look(paths).code == 10 and look(paths).by_vendor == []
    assert word(team) == {"made-up": "b1"}  # and none for the workers' own
    assert next_drive.named(paths, NOW + 1199) == {"made-up": "b1"}
    assert next_drive.named(paths, NOW + 1200) == {}
    assert next_drive.named(paths, NOW - 1) == {}
    # No word for a task that would not start.
    mate.bill = SIGNED_OUT
    assert word(team) == {}
    mate.bill = type(SIGNED_OUT)()
    for status in ("77", "126", "127"):
        failed(team, status)
        assert word(team) == {}
    assert word(team, NOW + 3600) == {"made-up": "b1"}
    (paths.root / next_drive.FAILED_FILE).unlink()
    with monkeypatch.context() as m:
        m.setattr(drive_slots, "peek", lambda: drive_slots.Pool(
            1, False, [drive_slots.Holder(0)]))
        assert word(team) == {}
    # Without a worker the team's own is named too: the timer starts it.
    open_workers(monkeypatch, 0)
    assert word(team) == {"made-up": "b1", "claude": "a1"}


def test_a_drive_that_has_yet_to_claim_keeps_its_place(
        team, paths, tool, monkeypatch, made_up_vendor) -> None:  # noqa: F811
    """It has the login itself by then."""
    made_up_vendor(command=tool.drive(), login=lambda: Path("/x"), limits=None)
    _seed(paths, "b1", persona="Bo")
    _seed(paths, "b2", persona="Bo")
    monkeypatch.setattr(one_login, "taken", lambda a: "a drive of Tigers")
    assert word(team) == {}
    monkeypatch.setattr(sd, "_systemctl",
                        Systemd([_line("b2", team="tigers")]))
    assert word(team) == {"made-up": "b2"}


def test_the_word_goes_with_the_other_vendors_tasks(
        team, paths, monkeypatch, caplog) -> None:  # noqa: F811
    tasks(paths)
    assert "made-up" in word(team)
    failed(team, "77")
    paths.task_dir("b1").rename(paths.root / "b1")
    word(team)
    assert not (paths.root / next_drive.FILE).exists()
    # A start that failed counts for its hour, whoever's tasks are left.
    assert next_drive.failed_starts(paths, NOW) == {"b1"}
    next_drive.forget(paths, NOW + 3601)
    assert not (paths.root / next_drive.FAILED_FILE).exists()
    # What cannot be written is no word, and stops nothing else.
    (paths.root / "b1").rename(paths.task_dir("b1"))
    monkeypatch.setattr(next_drive, "_write", lambda *a: 1 / 0)
    assert word(team) == {}
    assert (paths.root / vendor_waits.FILE).exists()
    failed(team, "77")
    assert "how the drive of b1 ended is not noted" in caplog.text


def test_files_a_drive_wrote(paths, team, monkeypatch, caplog) -> None:  # noqa: F811
    for text in ("{", "[]", '{"at": true, "next": {}}', '{"at": "x"}',
                 f'{{"at": {NOW}, "next": []}}',
                 f'{{"at": -1{"0" * 400}, "next": {{"made-up": "x"}}}}',
                 f'{{"at": {NOW}, "next": {{"made-up": 3}}}}',
                 f'{{"at": NaN, "next": {{"made-up": "x"}}}}'):
        (paths.root / next_drive.FILE).write_text(text)
        assert next_drive.named(paths, NOW) == {}, text
    (paths.root / next_drive.FAILED_FILE).write_text(json.dumps(
        {"b1": NOW + 9, "b2": "x", "b3": NOW - 9, "b4": NOW - 9999,
         "b6": -10**400}))
    assert next_drive.failed_starts(paths, NOW) == {"b3"}

    def timeout(*a, **k):
        raise TaskLockTimeout("held")
    monkeypatch.setattr(next_drive, "report_lock", timeout)
    next_drive.never_began(team, "b5", NOW)
    assert next_drive.failed_starts(paths, NOW) == {"b3", "b5"}
    # A folder at its name cannot be deleted: said, not raised.
    (paths.root / next_drive.FILE).unlink()
    (paths.root / next_drive.FILE).mkdir()
    next_drive.forget(paths, NOW)
    assert "cannot delete .next-drives.json" in caplog.text
