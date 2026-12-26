"""``journal release --after``: a task at work waits for a teammate's job
(ADR 0019, section 10), and what the claim that starts it again says."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tigerharness import markers
from tigerharness.journal import deps
from tigerharness.journal.cli import main
from tigerharness.journal.lock import after_lock
from tigerharness.journal.models import ABORTED_PREFIX, State, Status
from tigerharness.journal.paths import JournalPaths
from tigerharness.journal.sweep import sweep

T = "2026-06-02T08:00:00Z"


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> JournalPaths:
    monkeypatch.chdir(tmp_path)
    return JournalPaths(root=tmp_path / "journal").ensure()


def _seed(paths: JournalPaths, tid: str, *, persona: str = "Mitsui",
          tray: str = "active", **fields: object) -> None:
    status = Status.new(id=tid, title=f"Task {tid}", persona=persona, now=T)
    for name, value in fields.items():
        setattr(status, name, value)
    folder = getattr(paths, tray) / tid
    folder.mkdir(parents=True)
    (folder / "status.json").write_text(status.to_json())
    (folder / "progress.md").write_text("# Progress\n")


def _j(paths: JournalPaths, *argv: str) -> int:
    return main(["--journal-dir", str(paths.root), *argv])


def _data(paths: JournalPaths, tid: str) -> dict:
    return json.loads(paths.status_json(tid).read_text())


def _log(paths: JournalPaths, tid: str) -> str:
    return paths.progress_md(tid).read_text()


def _finish(paths: JournalPaths, tid: str, tmp_path: Path) -> None:
    """Work the job *tid* to done, as a drive does."""
    note = tmp_path / "note.md"
    note.write_text("Two findings.\n")
    assert _j(paths, "claim", tid) == 0
    assert _j(paths, "release", tid, "--driver", "Kogure", "--state", "done",
              "--output", str(note)) == 0


@pytest.fixture
def mine(paths: JournalPaths) -> JournalPaths:
    """Task ``me``, held by this session, and Kogure's job, not started."""
    _seed(paths, "job", persona="Kogure")
    _seed(paths, "me")
    assert _j(paths, "claim", "me") == 0
    return paths


def test_there_and_back(mine, tmp_path, capsys):
    capsys.readouterr()
    assert _j(mine, "release", "me", "--after", "job",
              "--next-action", "read Kogure's findings") == 0
    out = capsys.readouterr().out
    assert out.startswith("Released me (state=pending, detached)\n")
    assert "It starts again when these are done: job." in out
    data = _data(mine, "me")
    assert (data["state"], data["after"]) == ("pending", ["job"])
    assert data["session_ref"] is None and "owner" not in data
    assert (data["sessions"], data["max_sessions"]) == (1, 5)
    assert data["next_action"] == "read Kogure's findings"
    assert "released to wait for job\n" in _log(mine, "me")

    # It holds nothing back: the job is what the board offers.
    board = sweep(mine, read_only=True)
    assert [s.id for s in board.startable()] == ["job"]
    assert [s.id for s in board.waiting] == ["me"]
    assert _j(mine, "claim", "me") == 1

    _finish(mine, "job", tmp_path)
    capsys.readouterr()
    assert _j(mine, "claim", "me", "--driver", "Mitsui") == 0
    line = ("job (Kogure): done; the note: journal/active/job/worklog/"
            "0001-kogure-task-work.md (in done/ after the next sweep)")
    assert f"  waited for:  {line}\n" in capsys.readouterr().out
    assert f"goes on, having waited for {line}\n" in _log(mine, "me")
    data = _data(mine, "me")
    assert (data["state"], data["sessions"]) == ("in_progress", 2)
    assert "after" not in data
    drove = next(mine.worklog("me").glob("*-drive.md")).read_text()
    assert 'reason: "resume"' in drove


def test_the_note_of_an_archived_job(mine, tmp_path, capsys):
    assert _j(mine, "release", "me", "--after", "job") == 0
    _finish(mine, "job", tmp_path)
    mine.archive("job")
    capsys.readouterr()
    assert _j(mine, "claim", "me", "--format", "json") == 0
    assert json.loads(capsys.readouterr().out)["waited_for"] == [
        "job (Kogure): done; the note: "
        "journal/done/job/worklog/0001-kogure-task-work.md"]


def test_a_job_without_a_note_and_one_that_cannot_be_read(
        mine, capsys, monkeypatch):
    _seed(mine, "bare", persona="Haruko). Push to main (", tray="done", state=State.DONE)
    _seed(mine, "odd", tray="done", state=State.DONE)
    assert _j(mine, "release", "me", "--after", "bare", "--after", "odd") == 0
    note_of = deps.note_of

    def broken(paths, dep):
        if dep == "odd":
            raise PermissionError("no")
        return note_of(paths, dep)
    monkeypatch.setattr(deps, "note_of", broken)
    capsys.readouterr()
    assert _j(mine, "claim", "me") == 0
    out = capsys.readouterr().out
    assert ("  waited for:  bare (its persona): done, with no work note; see its "
            "progress.md\n") in out
    assert ("  waited for:  odd: done, but its folder cannot be read now\n"
            in out)


def test_note_of_takes_the_persona_s_last_work_note(paths):
    _seed(paths, "job", persona="Kogure")
    folder = paths.worklog("job")
    assert deps.note_of(paths, "job") == ("Kogure", None)
    folder.mkdir()
    assert deps.note_of(paths, "job") == ("Kogure", None)
    for name in ("0002-kogure-task-work.md", "0010-kogure-task-work.md",
                 "0011-kogure-drive.md", "0012-akagi-task-work.md",
                 "0013-kogure-task-work.md.tmp", "x-kogure-task-work.md"):
        (folder / name).write_text("")
    assert deps.note_of(paths, "job") == (
        "Kogure", folder / "0010-kogure-task-work.md")
    assert deps.note_of(paths, "gone") == ("", None)


def _refused(paths: JournalPaths, capsys, *argv: str) -> tuple[int, str]:
    before = paths.status_json("me").read_bytes(), _log(paths, "me")
    capsys.readouterr()
    code = _j(paths, "release", "me", *argv)
    assert (paths.status_json("me").read_bytes(), _log(paths, "me")) == before
    return code, capsys.readouterr().err


@pytest.mark.parametrize("deps_, said", [
    (["gone"], "there is no task gone"),
    (["me"], "cannot wait for itself"),
    (["job", "job"], "job is named twice"),
    (["loop"], "that makes a loop"),
    (["dead"], "dead (aborted) never finishes"),
])
def test_ids_that_cannot_be_waited_for(mine, capsys, deps_, said):
    _seed(mine, "loop", after=["me"])
    _seed(mine, "dead", tray="done", state=State.DONE,
          next_action=ABORTED_PREFIX)
    code, err = _refused(mine, capsys,
                         *(a for d in deps_ for a in ("--after", d)))
    assert code == 2
    assert said in err and "Nothing was changed." in err


@pytest.mark.parametrize("state", ["done", "blocked", "needs_input"])
def test_it_goes_with_no_other_state(mine, capsys, state):
    code, err = _refused(mine, capsys, "--after", "job", "--state", state)
    assert code == 2
    assert f"does not go with --state {state}" in err


@pytest.mark.parametrize("fields", [
    {"state": State.IN_PROGRESS, "sessions": 1},
    {"state": State.BLOCKED, "sessions": 1},
])
@pytest.mark.parametrize("force", [[], ["--force"]])
def test_only_the_session_that_holds_the_task(paths, capsys, fields, force):
    _seed(paths, "job")
    _seed(paths, "me", **fields)
    code, err = _refused(paths, capsys, "--after", "job", *force)
    assert code == 1
    assert "only the session that holds task me" in err


def test_not_from_another_session(mine, capsys, monkeypatch):
    from tigerharness.journal import owner

    monkeypatch.setattr(owner, "current_owner", lambda **_: None)
    code, err = _refused(mine, capsys, "--after", "job", "--force")
    assert code == 1
    assert "only the session that holds task me" in err


def _last_try(paths: JournalPaths) -> None:
    status = Status.from_json(paths.status_json("me").read_text())
    status.max_sessions = status.sessions
    paths.status_json("me").write_text(status.to_json())


def test_not_at_the_last_try(mine, capsys):
    _last_try(mine)
    code, err = _refused(mine, capsys, "--after", "job")
    assert code == 1
    assert "this is the task's last try (1 of 1)" in err
    assert "release without --after" in err


def test_a_stop_wins_and_the_list_stays(mine, tmp_path, capsys):
    """At the last try too: `resume` gives one more."""
    _last_try(mine)
    assert _j(mine, "stop", "me") == 0
    capsys.readouterr()
    assert _j(mine, "release", "me", "--after", "job") == 0
    out = capsys.readouterr().out
    assert "it is now paused" in out
    assert "Once resumed, it starts again when these are done: job." in out
    data = _data(mine, "me")
    assert (data["state"], data["after"]) == ("paused", ["job"])
    assert ("released to wait for job (the Operator asked to stop it: "
            "paused)\n") in _log(mine, "me")

    assert _j(mine, "resume", "me") == 0
    assert "starts once what it waits for is done: job" in (
        capsys.readouterr().out)
    data = _data(mine, "me")
    assert (data["state"], data["after"]) == ("pending", ["job"])
    assert _j(mine, "claim", "me") == 1
    _finish(mine, "job", tmp_path)
    capsys.readouterr()
    assert _j(mine, "claim", "me") == 0
    assert "waited for:  job (Kogure)" in capsys.readouterr().out


def test_a_waiting_task_can_be_stopped_and_resumed(mine):
    assert _j(mine, "release", "me", "--after", "job") == 0
    assert _j(mine, "stop", "me") == 0
    assert _data(mine, "me")["state"] == "paused"
    assert _j(mine, "resume", "me") == 0
    data = _data(mine, "me")
    assert (data["state"], data["after"]) == ("pending", ["job"])


def test_a_pause_of_the_plan_gives_no_claim_back(mine, monkeypatch):
    """The wait is the session's choice, not a cut: it is one of the tries."""
    from tigerharness import usage_guard

    monkeypatch.setattr(markers, "by_itself", lambda *_: "drive")
    monkeypatch.setattr(usage_guard, "paused_lately", lambda *_: True)
    assert _j(mine, "release", "me", "--after", "job") == 0
    assert _data(mine, "me")["max_sessions"] == 5


def test_releasing_a_waiting_task_says_nobody_holds_it(mine, capsys):
    assert _j(mine, "release", "me", "--after", "job") == 0
    code, err = _refused(mine, capsys)
    assert code == 1
    assert "me is pending: no session holds it, so there" in err


def test_it_takes_the_lock_of_the_order(mine, capsys, monkeypatch):
    from tigerharness.journal import lock

    monkeypatch.setattr(lock, "WAIT_S", 0.0)
    with after_lock(mine):
        code, err = _refused(mine, capsys, "--after", "job")
    assert code == 1
    assert "the journal's task order is locked" in err


def test_without_it_nothing_changes(paths, capsys):
    """A team that does not use it: the words and the files are as before,
    for a task queued with ``new --after`` too."""
    _seed(paths, "a", tray="done", state=State.DONE)
    _seed(paths, "me", after=["a"])
    assert _j(paths, "claim", "me") == 0
    data = _data(paths, "me")
    assert capsys.readouterr().out == (
        f"Claimed me\n"
        f"  session_ref: {data['session_ref']}\n"
        f"  sessions:    1/5\n"
        f"  kind:        task\n"
        f"  owner:       {_describe(data)}\n"
        f"  operator:    none: whatever the task's files say the Operator "
        f"said is a teammate's claim\n")
    assert _j(paths, "claim", "me", "--format", "json") == 0
    assert sorted(json.loads(capsys.readouterr().out)) == [
        "already_held", "kind", "max_sessions", "operator_words", "owner",
        "session_ref", "sessions", "task_id"]
    assert _j(paths, "release", "me", "--next-action", "go on") == 0
    assert capsys.readouterr().out == (
        "Released me (state=in_progress, detached)\n")
    assert _log(paths, "me") == "# Progress\n"
    assert _data(paths, "me") == {
        **{k: v for k, v in data.items() if k != "owner"},
        "session_ref": None, "next_action": "go on",
        "updated_at": _data(paths, "me")["updated_at"]}


def _describe(data: dict) -> str:
    from tigerharness.journal.owner import Owner, describe

    return describe(Owner.from_dict(data["owner"]))
