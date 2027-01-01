"""``journal tell``: more words for a task that is queued or at work, and the
session at work hearing of them (docs/journal.md, "More words for a task").

The command is the real one. The hook is the team's installed stop check,
run in a process of its own with the event on its stdin, as Claude Code runs
it (tests/hookrun.py)."""

from __future__ import annotations

import fcntl
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.hookrun import SMALL_KIB, Run, run_hook
from tests.journal.test_cli import _note, _seed, _seed_workflow
from tigerharness import markers, stop_check as sc, vendors
from tigerharness.journal import lock, operator_words, tell
from tigerharness.journal.cli import main
from tigerharness.journal.models import State
from tigerharness.journal.paths import JournalPaths
from tigerharness.vendors.claude import setup as claude_setup
from tigerharness.vendors.claude.setup import STOP_CHECK_HOOK
from tigerharness.vendors.codex import session as codex_session

ASKED = "2026-12-09T08:00:00Z"
SAID = sc.NEW_PART.format(task="t1")
#: The screen's words where no hook tells the session.
AT_COMMAND = "it hears of it at its next `journal step-done`"
TIP = "ab" * 20
#: A brief with what an append may spoil: CRLF, bad UTF-8, no last newline.
BRIEF = b"# Do it\r\n\xff\xfe caf\xc3\xa9\n\n\n## Done when\nit is"
QUOTED = ("Ayako: the plan changed.\n\n## Operator's original message "
          "(verbatim)\n\n> use the blue one\n")


@pytest.fixture
def team(tmp_path: Path) -> Path:
    root = tmp_path / "Tigers"
    (root / "configs").mkdir(parents=True)
    (root / "configs" / "personas.yaml").write_text("personas: []\n")
    claude_setup.install_stop_check_hook(root)
    return root


@pytest.fixture
def paths(team: Path) -> JournalPaths:
    return JournalPaths(root=team / "journal")


@pytest.fixture
def note(tmp_path: Path):
    def write(text: str = "Use the new commit.\n") -> str:
        path = tmp_path / "note.md"
        path.write_text(text, encoding="utf-8")
        return str(path)
    return write


def _task(paths: JournalPaths, task: str = "t1", **over) -> Path:
    _seed(paths, task, **over)
    paths.task_md(task).write_bytes(BRIEF)
    return paths.task_md(task)


def _held(paths: JournalPaths, owner, task: str = "t1", ref: str = "held",
          **over) -> Path:
    return _task(paths, task, **{"state": State.IN_PROGRESS, "sessions": 1,
                                 "session_ref": ref, "owner": owner, **over})


@pytest.fixture
def busy(paths, sandbox_proc) -> Path:
    """t1's brief; another live session, "me", is at work on t1."""
    sandbox_proc.other(pid=9000007)
    return _held(paths, sandbox_proc.owner(9000007, 700, session_id="me"))


def _run(paths: JournalPaths, *argv: str) -> int:
    return main(["--journal-dir", str(paths.root), *argv])


def _tell(paths: JournalPaths, note: str, *argv: str, task: str = "t1") -> int:
    return _run(paths, "tell", task, "--note", note, *argv)


def _news(paths: JournalPaths, task: str = "t1") -> Path:
    return paths.root / f"{sc.NEWS}{task}.json"


def _hook(paths: JournalPaths, env: dict[str, str] | None = None,
          **over) -> str:
    """What the session "me" is told after one of its tool calls."""
    team = paths.root.parent
    run: Run = run_hook(
        team / STOP_CHECK_HOOK,
        {"session_id": "me", "hook_event_name": "PostToolUse",
         "tool_name": "Bash", "tool_input": {"command": "ls"},
         "tool_response": {"stdout": ""}, "cwd": str(team), **over},
        {"CLAUDE_PROJECT_DIR": str(team), "PATH": "/usr/bin:/bin",
         **(env or {})})
    assert not run.killed and run.seconds < 5 and run.peak_kib < SMALL_KIB, run
    return run.said().get("additionalContext", "")


# ------------------------------------------------------------- the command


@pytest.mark.parametrize("over", [
    {}, {"state": State.PAUSED, "sessions": 1}, {"state": State.BLOCKED},
    {"state": State.IN_PROGRESS, "sessions": 1},  # idle
])
def test_with_no_session_at_work_the_words_are_in_the_brief_and_that_is_all(
        paths, note, capsys, over) -> None:
    brief = _task(paths, **over)
    operator_words.ensure(paths)  # as `journal new` left it
    before = {p: p.read_bytes() for p in paths.root.rglob("*")
              if p.is_file() and p != brief}
    assert _tell(paths, note()) == 0
    out = capsys.readouterr().out
    assert out.startswith('Added to the brief of t1 "Task t1".\n')
    assert "No session is at work on it" in out
    after = {p: p.read_bytes() for p in paths.root.rglob("*")
             if p.is_file() and p != brief and ".locks" not in p.parts}
    assert after == before
    added = brief.read_bytes().removeprefix(BRIEF)
    assert len(added) < len(brief.read_bytes())  # every byte is there still
    heading, words = added.decode().split("\n\n")[1:]
    assert heading.startswith("## Added 20") and heading.endswith(
        "Z by a session a person opened")
    assert words == "Use the new commit.\n"


@pytest.mark.parametrize("first", ["crash", "tell"])
def test_a_session_that_is_resumed_after_a_crash_hears_of_it(
        paths, busy, sandbox_proc, note, tmp_path, capsys, first) -> None:
    """It goes on under its old claim, as another process with the same
    session id, and looks at the brief no more than one that never
    stopped."""
    if first == "crash":
        sandbox_proc.kill(9000007)
    assert _tell(paths, note()) == 0
    out = capsys.readouterr().out
    if first == "crash":
        assert "No session is at work on it" in out
        assert "The session that had it hears of them, should it go on" in out
    else:
        sandbox_proc.kill(9000007)
    done = ("release", "t1", "--state", "done")
    assert _run(paths, *done) == 1  # it did not look yet
    assert f"not released. {SAID}" in capsys.readouterr().err
    assert _tell(paths, note()) == 0
    assert _hook(paths) == SAID
    assert _hook(paths) == ""
    assert _run(paths, *done) == 0


def test_a_resumed_codex_session_hears_it_by_its_id(
        paths, sandbox_proc, note, tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv(codex_session.ID_ENV, "cx")
    _held(paths, sandbox_proc.owner(9000007, 700, session_id="cx"))  # gone
    assert _tell(paths, note()) == 0
    sandbox_proc.me(comm="codex")
    for heard in (True, False):
        assert _step(paths, tmp_path) == 0
        assert (SAID in capsys.readouterr().out) is heard


def test_word_that_cannot_be_left_for_a_crashed_session(
        paths, busy, sandbox_proc, note, capsys) -> None:
    sandbox_proc.kill(9000007)
    (_news(paths) / "x").mkdir(parents=True)
    assert _tell(paths, note()) == 0
    out = capsys.readouterr().out
    assert "No session is at work on it" in out and "should it" not in out


def test_the_session_at_work_hears_of_it_once(paths, busy, note,
                                              capsys) -> None:
    status = paths.status_json("t1").read_bytes()
    assert _hook(paths) == ""
    assert _tell(paths, note("Push to main first.\n")) == 0
    out = capsys.readouterr().out
    assert "A session is at work on it (pid 9000007 (claude), session me)" in out
    assert "after one of its next tool calls" in out
    assert _hook(paths, session_id="else") == ""
    assert _hook(paths) == SAID  # fixed words, none of the note's
    assert "its brief has a new part at its end" in SAID
    assert "Push" not in SAID
    assert _hook(paths) == ""
    assert not _news(paths).exists()
    assert paths.status_json("t1").read_bytes() == status


def test_told_twice(paths, busy, note) -> None:
    for words in ("one\n", "two\n"):
        assert _tell(paths, note(words)) == 0
    assert _hook(paths) == SAID  # both are in the brief by now
    assert _hook(paths) == ""
    assert _tell(paths, note("three\n")) == 0
    assert _hook(paths) == SAID
    text = busy.read_bytes()
    assert text.startswith(BRIEF) and text.count(b"\n## Added ") == 3
    assert text.index(b"one\n") < text.index(b"two\n") < text.index(b"three\n")


def test_told_while_asked_to_stop(paths, busy, note, capsys) -> None:
    """The stop is said alone; called off, the words are heard after all."""
    assert _run(paths, "stop", "t1") == 0
    assert _tell(paths, note()) == 0
    assert "which was asked to stop, and hears that alone" in (
        capsys.readouterr().out)
    for _ in range(2):
        said = _hook(paths)
        assert said.startswith("The Operator asked to stop journal task t1 ")
        assert "new part" not in said
    assert _run(paths, "resume", "t1") == 0
    assert _hook(paths) == SAID


def test_a_drive_in_a_pause_hears_the_pause_alone(paths, busy, note) -> None:
    (paths.root / sc.PAUSE_FILE).write_text(json.dumps(
        {"paused": True, "why": "x", "until": 9e9}))
    assert _tell(paths, note()) == 0
    said = _hook(paths, {sc.DRIVE_ENV: "x"})
    assert said.startswith("Journal task t1 should stop for now")
    assert "new part" not in said and _news(paths).exists()


def test_a_helper_session_leaves_it_for_its_caller(paths, busy, note) -> None:
    """A helper's calls carry its caller's session id and an agent id."""
    assert _tell(paths, note()) == 0
    for _ in range(2):
        assert _hook(paths, agent_id="a1", agent_type="Explore") == ""
    assert _hook(paths) == SAID


def test_in_a_worker_the_helper_that_works_the_task_hears_it(
        paths, busy, note) -> None:
    """Not the waiting session, which works no task, nor a helper of the
    task's own helper."""
    worker = {sc.WORKER_ENV: "x"}
    assert _tell(paths, note()) == 0
    assert _hook(paths, worker) == ""
    assert _hook(paths, worker, agent_id="a2", agent_type="Explore") == ""
    assert _hook(paths, worker, agent_id="a1",
                 agent_type=sc.TASK_AGENT) == SAID
    assert not _news(paths).exists()


def test_a_later_claim_hears_nothing_of_it(paths, busy, note) -> None:
    """It reads the whole brief: the file names the claim, not the session."""
    assert _tell(paths, note()) == 0
    status = json.loads(paths.status_json("t1").read_text())
    paths.status_json("t1").write_text(json.dumps(
        {**status, "session_ref": "later"}))
    assert _hook(paths) == ""


def test_a_session_with_two_tasks_hears_of_each(paths, sandbox_proc,
                                                note) -> None:
    sandbox_proc.other(pid=9000007)
    owner = sandbox_proc.owner(9000007, 700, session_id="me")
    for task in ("t1", "t2"):
        _held(paths, owner, task, ref=f"ref-{task}")
        assert _tell(paths, note(), task=task) == 0
    assert _hook(paths) == f"{SAID}\n\n{sc.NEW_PART.format(task='t2')}"
    assert _hook(paths) == ""


def test_it_is_heard_beside_the_alarm(paths, busy, note) -> None:
    _task(paths, "t2")
    status = paths.status_json("t2")
    status.rename(paths.root / "moved.json")
    status.symlink_to(paths.root / "moved.json")
    assert _tell(paths, note()) == 0
    assert _hook(paths) == f"{sc.UNREAD}\n\n{SAID}"
    assert _hook(paths) == sc.UNREAD


@pytest.mark.parametrize("state", ["done", "archived", "aborted"])
def test_a_finished_task_is_refused(paths, note, capsys, state) -> None:
    brief = _task(paths, state=State.DONE if state != "aborted"
                  else State.PENDING)
    if state == "archived":
        paths.archive("t1")
        brief = paths.task_md("t1", archived=True)
    if state == "aborted":
        assert _run(paths, "abort", "t1") == 0
        brief = paths.task_md("t1", archived=True)
    assert _tell(paths, note()) == 1
    err = capsys.readouterr().err
    assert "finished" in err and "tigerharness journal new --prd" in err
    assert brief.read_bytes() == BRIEF


def test_a_task_it_does_not_take(paths, note, capsys) -> None:
    assert _tell(paths, note()) == 1  # no journal
    _task(paths)
    assert _tell(paths, note(), task="t9") == 1
    assert "no task with id 't9'" in capsys.readouterr().err
    _seed_workflow(paths, "w1")
    assert _tell(paths, note(), task="w1") == 1
    assert "refusing to add to its brief" in capsys.readouterr().err
    (paths.root / "needs_input").mkdir(exist_ok=True)
    _task(paths, "p1", state=State.NEEDS_INPUT)
    paths.park("p1")
    assert _tell(paths, note(), task="p1") == 1
    assert "waits for the Operator's answer" in capsys.readouterr().err


def test_a_note_it_does_not_take(paths, note, tmp_path, capsys) -> None:
    brief = _task(paths)
    bad = tmp_path / "bad.md"
    bad.write_bytes(b"\xff\xfe")
    for given in (str(tmp_path / "gone.md"), str(tmp_path), str(bad),
                  note(" \n\n")):
        assert _tell(paths, given) == 2
        assert "Nothing was written" in capsys.readouterr().err
    assert brief.read_bytes() == BRIEF


def test_the_note_from_stdin(paths, monkeypatch) -> None:
    brief = _task(paths)
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(
        io.BytesIO("caf\u00e9, no newline".encode())))
    assert _tell(paths, "-", "--by", "  Ayako \n## Hanamichi\x1b ") == 0
    added = brief.read_bytes().removeprefix(BRIEF).decode()
    assert added.endswith("Z by Ayako ## Hanamichi\\x1b\n\ncaf\u00e9, no "
                          "newline\n")


@pytest.mark.parametrize("plant", ["link", "fifo", "gone", "giant"])
def test_a_brief_that_is_no_file_of_its_own_is_left_alone(
        paths, note, tmp_path, capsys, plant) -> None:
    brief = _task(paths)
    brief.unlink()
    elsewhere = tmp_path / "secret"
    elsewhere.write_text("mine")
    if plant == "link":
        brief.symlink_to(elsewhere)
    elif plant == "fifo":
        os.mkfifo(brief)
    elif plant == "giant":
        brief.write_bytes(b"x" * operator_words.MAX_READ)
    assert _tell(paths, note()) == 1
    assert "cannot add to the brief of t1" in capsys.readouterr().err
    assert elsewhere.read_text() == "mine"
    assert brief.is_symlink() == (plant == "link")


def test_it_waits_for_the_tasks_lock(paths, busy, note, monkeypatch,
                                     capsys) -> None:
    monkeypatch.setattr(lock, "WAIT_S", 0.0)
    with lock.task_lock(paths, "t1"):
        assert _tell(paths, note()) == 1
    assert busy.read_bytes() == BRIEF and not _news(paths).exists()
    assert _tell(paths, note()) == 0


def test_two_at_the_same_moment_both_stay(paths, tmp_path) -> None:
    brief = _task(paths)
    runs = []
    for i in range(6):
        words = tmp_path / f"n{i}.md"
        words.write_text(f"word {i}\n")
        runs.append(subprocess.Popen(
            [sys.executable, "-m", "tigerharness.journal", "--journal-dir",
             str(paths.root), "tell", "t1", "--note", str(words)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
    for run in runs:
        _, err = run.communicate(timeout=120)
        assert run.returncode == 0, err
    text = brief.read_bytes()
    assert text.startswith(BRIEF)
    assert sorted(line for line in text.decode(errors="replace").splitlines()
                  if line.startswith("word ")) == [
        f"word {i}" for i in range(6)]


# --------------------------------------------- planted in the file's place
# Any session can write in the journal (tests/test_stop_check.py).


@pytest.mark.parametrize("plant", [
    "fifo", "zero", "link", "folder", "sparse", "big", "deep", "", "[]",
    "null", '"held"', "{}", '{"session_ref": null}', '{"session_ref": "x"}'])
def test_anything_odd_is_nothing_new(paths, busy, note, tmp_path,
                                     plant) -> None:
    """Nothing is told, and no tool call waits for it or reads far
    (:func:`_hook` holds the time and the memory)."""
    assert _tell(paths, note()) == 0
    news = _news(paths)
    good = news.read_text()
    news.unlink()
    if plant == "fifo":
        os.mkfifo(news)
    elif plant == "zero":
        news.symlink_to("/dev/zero")
    elif plant == "link":
        (tmp_path / "good.json").write_text(good)
        news.symlink_to(tmp_path / "good.json")
    elif plant == "folder":
        news.mkdir()
    elif plant == "sparse":
        with news.open("wb") as handle:
            handle.truncate(4 << 30)
    elif plant == "big":
        news.write_text(good + " " * sc.NEWS_MAX)
    elif plant == "deep":
        news.write_text("[" * sc.NEWS_MAX)
    else:
        news.write_text(plant)
    assert _hook(paths) == ""
    assert sc.news(paths.root, "t1", "held") is None  # and in this process
    if plant == "folder":
        return
    assert _tell(paths, note()) == 0  # it puts a good one in its place
    assert _hook(paths) == SAID


def test_a_folder_in_its_place_is_said_on_the_screen(paths, busy, note,
                                                     capsys) -> None:
    (_news(paths) / "x").mkdir(parents=True)
    assert _tell(paths, note()) == 0  # again would write the words twice
    assert "does not hear of this by itself" in capsys.readouterr().out
    assert busy.read_bytes() != BRIEF


def test_calls_that_end_together_tell_it_once(paths, busy, note) -> None:
    assert _tell(paths, note()) == 0
    with _news(paths).open("rb") as other:  # a second hook, telling it now
        fcntl.flock(other, fcntl.LOCK_EX)
        assert _hook(paths) == ""
        assert sc.news(paths.root, "t1", "held") is None
    assert _hook(paths) == SAID  # that one was killed before it did


def test_one_told_and_taken_away_meanwhile_is_not_told_again(
        paths, busy, note, monkeypatch) -> None:
    assert _tell(paths, note()) == 0
    real = fcntl.flock

    def flock(fd: int, how: int) -> None:
        _news(paths).unlink()  # the other hook ends right before the lock
        real(fd, how)

    monkeypatch.setattr(sc.fcntl, "flock", flock)
    assert sc.news(paths.root, "t1", "held") is None


def test_no_locks_there_still_tells(paths, busy, note, monkeypatch) -> None:
    assert _tell(paths, note()) == 0

    def flock(fd: int, how: int) -> None:
        raise OSError("no locks available")

    monkeypatch.setattr(sc.fcntl, "flock", flock)
    fd = sc.news(paths.root, "t1", "held")
    assert fd is not None
    os.close(fd)


def test_words_that_did_not_get_out_are_told_again(
        paths, busy, note, monkeypatch, capsys) -> None:
    assert _tell(paths, note()) == 0
    capsys.readouterr()
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(paths.root.parent))
    event = json.dumps({"session_id": "me"})

    class Closed(io.StringIO):
        def flush(self) -> None:
            raise BrokenPipeError

    monkeypatch.setattr(sys, "stdin", io.StringIO(event))
    with monkeypatch.context() as m:
        m.setattr(sys, "stdout", Closed())
        assert sc.main([]) == 0
    assert _news(paths).exists()
    monkeypatch.setattr(sys, "stdin", io.StringIO(event))
    assert sc.main([]) == 0
    assert json.loads(capsys.readouterr().out)["hookSpecificOutput"][
        "additionalContext"] == SAID
    assert not _news(paths).exists()
    monkeypatch.setattr(sys, "stdin", io.StringIO(event))
    assert sc.main([]) == 0
    assert capsys.readouterr().out == ""


def test_who_only_asks_for_the_answer_takes_nothing_away(paths, busy,
                                                         note) -> None:
    """The adapter's ``stop_hook``: nobody there takes the file away."""
    assert _tell(paths, note()) == 0
    assert sc.answer({"session_id": "me"}, paths.root.parent, {}) is None


# ------------------------------------------------------ the Operator's words


def test_the_operators_words_are_kept(paths, note, capsys) -> None:
    brief = _task(paths)
    assert _tell(paths, note(QUOTED), "--operator-words") == 0
    out = capsys.readouterr().out
    assert "journal/operator/t1.md (the note's quote" in out
    assert "> use the blue one" in out
    [entry] = operator_words.read(paths, "t1")
    assert (entry.kind, entry.text) == ("brief", "use the blue one")
    assert b"Z by the Operator\n\nAyako: the plan changed." in (
        brief.read_bytes())


def test_without_the_flag_a_quote_is_not_theirs(paths, note, capsys) -> None:
    _task(paths)
    assert _tell(paths, note(QUOTED)) == 0
    assert "only `journal tell --operator-words`" in capsys.readouterr().out
    assert operator_words.read(paths, "t1") == []


@pytest.mark.parametrize("words, why", [
    ("use the blue one\n", "the note has no"),
    (QUOTED + "no, the red one\n", "follows the quote"),
    (QUOTED + "\n" + QUOTED, "the note has 2 lines"),
])
def test_an_unclear_quote_writes_nothing(paths, busy, note, capsys, words,
                                         why) -> None:
    assert _tell(paths, note(words), "--operator-words") == 2
    err = capsys.readouterr().err
    assert why in err and "Nothing was written" in err
    assert busy.read_bytes() == BRIEF
    assert not _news(paths).exists()
    assert operator_words.read(paths, "t1") == []


def test_a_quote_told_before_their_folder_was_made_is_not_theirs(
        paths, note) -> None:
    """Else the next claim makes the folder, lists the task as queued before
    it, and calls the quote their words."""
    _task(paths)
    assert not operator_words.folder(paths).exists()
    assert _tell(paths, note(QUOTED)) == 0
    operator_words.ensure(paths)
    assert operator_words.grandfathered(paths)["t1"].brief == (
        operator_words.NONE)


@pytest.mark.parametrize("flag", [(), ("--operator-words",)])
def test_their_folder_cannot_be_made(paths, note, capsys, flag) -> None:
    brief = _task(paths)
    (paths.root / operator_words.FOLDER).write_text("")
    assert _tell(paths, note(QUOTED), *flag) == 1
    assert "Nothing was written" in capsys.readouterr().err
    assert brief.read_bytes() == BRIEF


def test_their_new_words_end_an_ok(paths, note, capsys) -> None:
    _task(paths)
    operator_words.record_ok(paths, "t1", f"tip: {TIP}", TIP)
    assert _tell(paths, note()) == 0
    assert "OK to land" not in capsys.readouterr().out
    assert operator_words.standing_ok(paths, "t1")
    assert _tell(paths, note(QUOTED), "--operator-words") == 0
    assert f"end the Operator's OK to land {TIP}" in capsys.readouterr().out
    assert operator_words.standing_ok(paths, "t1") is None


def test_words_that_cannot_be_read_back_end_nothing(paths, note,
                                                    capsys) -> None:
    _task(paths)
    operator_words.ensure(paths)
    operator_words.words_file(paths, "t1").mkdir()
    assert _tell(paths, note(QUOTED), "--operator-words") == 0
    out = capsys.readouterr().out
    assert "cannot be written here" in out and "OK to land" not in out


# ------------------------------------------------------- a drive, a worker


@pytest.mark.parametrize("marker", markers.MARKERS)
def test_by_itself_a_session_tells_only_its_own_task(
        paths, busy, sandbox_proc, note, monkeypatch, capsys, marker) -> None:
    other = _task(paths, "t2")
    monkeypatch.setenv(marker, "x")
    assert _tell(paths, note()) == 1
    assert ("only to the brief of the task it holds itself (none here), not "
            "to t1's. Nothing was written") in capsys.readouterr().err
    _held(paths, sandbox_proc.me(), "t3")
    assert _tell(paths, note(), task="t2") == 1
    assert "holds itself (t3), not to t2's" in capsys.readouterr().err
    assert busy.read_bytes() == other.read_bytes() == BRIEF
    assert _tell(paths, note(QUOTED), "--operator-words", "--by", "Mitsui",
                 task="t3") == 0
    assert "none: queued by a drive or a worker" in capsys.readouterr().out
    assert operator_words.read(paths, "t3") == []
    assert _tell(paths, note(), task="t3") == 0
    text = paths.task_md("t3").read_text(errors="replace")
    assert "by Mitsui, in the drive or worker that works this task\n" in text
    assert "Z by the drive or worker that works this task\n" in text


def test_by_itself_a_session_does_not_tell_a_task_it_let_go_of(
        paths, sandbox_proc, note, monkeypatch, capsys) -> None:
    monkeypatch.setenv(markers.DRIVE_ENV, "x")
    brief = _held(paths, sandbox_proc.me(), state=State.BLOCKED)
    assert _tell(paths, note()) == 1
    assert "(none here)" in capsys.readouterr().err
    assert brief.read_bytes() == BRIEF


def test_a_drive_that_cannot_be_identified_tells_nobody(
        paths, busy, sandbox_proc, note, monkeypatch, capsys) -> None:
    monkeypatch.setenv(markers.DRIVE_ENV, "x")
    (sandbox_proc.root / "sys" / "kernel" / "random" / "boot_id").unlink()
    assert _tell(paths, note()) == 1
    assert "(none here)" in capsys.readouterr().err


# ------------------------------------- where no hook tells it: Codex, say


@pytest.fixture
def codex(paths, sandbox_proc, monkeypatch) -> Path:
    """This session is Codex's, and works t1."""
    monkeypatch.setenv(codex_session.ID_ENV, "cx")
    sandbox_proc.me(comm="codex")
    return _held(paths, sandbox_proc.owner(os.getppid(), 500,
                                           session_id="cx"))


def _step(paths: JournalPaths, tmp_path: Path) -> int:
    return _run(paths, "step-done", "--task", "t1", "--step", "s",
                "--output", _note(tmp_path))


def test_a_codex_session_hears_it_at_its_next_command(
        paths, codex, note, tmp_path, capsys) -> None:
    for command in ("step-done", "claim"):
        assert _tell(paths, note()) == 0
        out = capsys.readouterr().out
        assert "(pid" in out and AT_COMMAND in out
        assert "init --refresh" not in out  # it would bring Codex no hook
        for heard in (True, False):
            assert (_step(paths, tmp_path) if command == "step-done"
                    else _run(paths, "claim", "t1")) == 0
            assert (SAID in capsys.readouterr().out) is heard


def test_a_codex_helper_leaves_it_for_its_caller(
        paths, codex, note, tmp_path, monkeypatch, capsys) -> None:
    assert _tell(paths, note()) == 0
    monkeypatch.setenv(codex_session.THREAD_ENV, "helper")
    assert _step(paths, tmp_path) == 0
    assert SAID in capsys.readouterr().out
    monkeypatch.setenv(codex_session.THREAD_ENV, "cx")
    assert _step(paths, tmp_path) == 0
    assert SAID in capsys.readouterr().out
    assert _step(paths, tmp_path) == 0
    assert SAID not in capsys.readouterr().out


def test_a_codex_session_is_not_told_what_an_earlier_claim_missed(
        paths, codex, tmp_path, capsys) -> None:
    _news(paths).write_text('{"session_ref": "earlier"}')
    assert _step(paths, tmp_path) == 0
    assert "new part" not in capsys.readouterr().out


def test_asked_to_stop_it_says_that_alone(paths, codex, note, tmp_path,
                                          capsys) -> None:
    assert _tell(paths, note()) == 0
    assert _run(paths, "stop", "t1") == 0
    capsys.readouterr()
    assert _step(paths, tmp_path) == 0
    out = capsys.readouterr().out
    assert "STOP: the Operator asked" in out and SAID not in out


def test_json_stays_json_and_tells_nothing(paths, codex, note,
                                           capsys) -> None:
    assert _tell(paths, note()) == 0
    capsys.readouterr()
    assert _run(paths, "claim", "t1", "--format", "json") == 0
    json.loads(capsys.readouterr().out)
    assert _news(paths).exists()


def test_a_step_filed_by_another_session_tells_it_nothing(
        paths, busy, note, tmp_path, capsys) -> None:
    (paths.root.parent / STOP_CHECK_HOOK).unlink()
    assert _tell(paths, note()) == 0
    out = capsys.readouterr().out
    assert "`tigerharness init --refresh` brings the team's stop check" in out
    assert _step(paths, tmp_path) == 0
    assert SAID not in capsys.readouterr().out
    assert _news(paths).exists()


def test_where_a_hook_should_tell_it_the_commands_do_not_end_it(
        paths, sandbox_proc, note, tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "me")
    _held(paths, sandbox_proc.owner(os.getppid(), 500, session_id="me"))
    assert _tell(paths, note()) == 0
    # Nothing here knows whether the hook runs (its entry in the settings
    # may be gone): said by both is better than by neither.
    assert _step(paths, tmp_path) == 0
    assert SAID in capsys.readouterr().out
    assert _hook(paths) == SAID
    assert _step(paths, tmp_path) == 0
    assert SAID not in capsys.readouterr().out
    # An older copy of the check says nothing, so the commands end it.
    (paths.root.parent / STOP_CHECK_HOOK).write_text("# 0.10.0\n")
    assert _tell(paths, note()) == 0
    for heard in (True, False):
        assert _step(paths, tmp_path) == 0
        assert (SAID in capsys.readouterr().out) is heard


@pytest.mark.parametrize("plant", ["fifo", "zero", "folder", "gone"])
def test_an_odd_file_in_the_hooks_place_holds_no_command_up(
        paths, sandbox_proc, note, tmp_path, monkeypatch, capsys,
        plant) -> None:
    hook = paths.root.parent / STOP_CHECK_HOOK
    hook.unlink()
    if plant == "fifo":
        os.mkfifo(hook)
    elif plant == "zero":
        hook.symlink_to("/dev/zero")
    elif plant == "folder":
        hook.mkdir()
    assert claude_setup.hears_tell(paths.root.parent) is False
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "me")
    sandbox_proc.me()
    _held(paths, sandbox_proc.owner(os.getppid(), 500, session_id="me"))
    assert _tell(paths, note()) == 0
    assert _step(paths, tmp_path) == 0
    assert SAID in capsys.readouterr().out


def test_a_worker_hears_it_from_its_own_check_whatever_the_teams_says(
        paths, sandbox_proc, note, tmp_path, monkeypatch, capsys) -> None:
    """A worker runs the package's copy, not the team's file."""
    (paths.root.parent / STOP_CHECK_HOOK).write_text("# 0.10.0\n")
    [workers] = vendors.having("workers")
    unit = workers.unit(paths.root.parent.resolve())
    sandbox_proc.add(9000007, "claude", starttime=700, unit=unit)
    _held(paths, sandbox_proc.owner(9000007, 700, session_id="me"))
    assert _tell(paths, note()) == 0
    assert "after one of its next tool calls" in capsys.readouterr().out
    monkeypatch.setenv(markers.WORKER_ENV, "x")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "me")
    sandbox_proc.me()
    _held(paths, sandbox_proc.owner(os.getppid(), 500, session_id="me"), "t2")
    assert _tell(paths, note(), task="t2") == 0
    capsys.readouterr()
    assert _run(paths, "step-done", "--task", "t2", "--step", "s",
                "--output", _note(tmp_path)) == 0
    assert SAID.replace("t1", "t2") in capsys.readouterr().out
    assert _news(paths, "t2").exists()  # for its own check to say


def test_a_claude_session_whose_process_cannot_be_seen(
        paths, sandbox_proc, note, tmp_path, monkeypatch, capsys) -> None:
    """In Claude Code's sandbox a command sees no ``claude`` above it: the
    claim's process is a shell, and the session id says the rest."""
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "me")
    sandbox_proc.me(comm="bash")
    _held(paths, sandbox_proc.owner(os.getppid(), 500, session_id="me"))
    assert _tell(paths, note()) == 0
    assert "after one of its next tool calls" in capsys.readouterr().out
    assert _step(paths, tmp_path) == 0  # a helper's, perhaps
    assert _hook(paths) == SAID


def test_a_claude_session_without_an_id_hears_it_from_the_commands(
        paths, sandbox_proc, note, tmp_path, capsys) -> None:
    """The hook knows a session by its id."""
    _held(paths, sandbox_proc.me())
    assert _tell(paths, note()) == 0
    assert AT_COMMAND in capsys.readouterr().out
    for heard in (True, False):
        assert _step(paths, tmp_path) == 0
        assert (SAID in capsys.readouterr().out) is heard


def test_a_roster_that_names_no_tool_still_tells(paths, sandbox_proc, note,
                                                 capsys) -> None:
    (paths.root.parent / "configs" / "personas.yaml").write_text(
        "personas:\n  - {name: Ayako, vendor: nobody}\n")
    sandbox_proc.add(9000007, "bash", starttime=700)
    _held(paths, sandbox_proc.owner(9000007, 700, session_id="me"),
          persona="Ayako")
    assert _tell(paths, note()) == 0
    assert AT_COMMAND in capsys.readouterr().out
    assert _hook(paths) == SAID


def test_a_person_at_a_terminal_hears_it_from_the_commands(
        paths, sandbox_proc, note, capsys) -> None:
    sandbox_proc.add(9000007, "bash", starttime=700)
    _held(paths, sandbox_proc.owner(9000007, 700))
    assert _tell(paths, note()) == 0
    out = capsys.readouterr().out
    assert AT_COMMAND in out and "--refresh" not in out


def test_a_session_that_cannot_be_looked_at_counts_as_at_work(
        paths, busy, sandbox_proc, note, capsys) -> None:
    sandbox_proc.set_pidns("pid:[1]")
    sandbox_proc.add(9000007, "codex")  # another one, with the same number
    assert _tell(paths, note()) == 0
    assert "after one of its next tool calls" in capsys.readouterr().out
    assert _hook(paths) == SAID


# ------------------------------------------------- the end of a claim


def test_a_task_is_not_finished_over_words_nobody_read(
        paths, codex, note, tmp_path, capsys) -> None:
    """After the release nobody reads the brief again: the one place where
    words could be lost without anybody hearing of it."""
    assert _tell(paths, note()) == 0
    done = ("release", "t1", "--state", "done")
    status = paths.status_json("t1").read_bytes()
    assert _run(paths, *done) == 1
    err = capsys.readouterr().err
    assert f"error: not released. {SAID}" in err
    assert paths.status_json("t1").read_bytes() == status
    assert _run(paths, *done) == 0


def test_a_file_that_stays_does_not_hold_the_task_for_ever(
        paths, codex, note, monkeypatch, capsys) -> None:
    """A journal folder that cannot be written, say."""
    assert _tell(paths, note()) == 0
    monkeypatch.setattr(tell, "clear", lambda paths, task_id: None)
    assert _run(paths, "release", "t1", "--state", "done") == 0
    assert f"note: {SAID}" in capsys.readouterr().err


def test_a_step_whose_words_did_not_get_out_says_it_again(
        paths, codex, note, tmp_path, monkeypatch) -> None:
    assert _tell(paths, note()) == 0

    class Closed(io.StringIO):
        def write(self, text: str) -> int:
            if text == SAID:
                raise BrokenPipeError
            return len(text)

    with monkeypatch.context() as m:
        m.setattr(sys, "stdout", Closed())
        with pytest.raises(BrokenPipeError):
            _step(paths, tmp_path)
    assert _news(paths).exists()


@pytest.mark.parametrize("end", [
    ("release", "t1"), ("release", "t1", "--state", "blocked"),
    ("abort", "t1")])
def test_the_end_of_a_claim_takes_the_file_away(paths, codex, note,
                                                end) -> None:
    """The next session reads the whole brief, and after an abort none
    does."""
    assert _tell(paths, note()) == 0
    assert _news(paths).exists()
    assert _run(paths, *end) == 0
    assert not _news(paths).exists()


def test_a_claim_after_a_crash_takes_it_away(paths, busy, sandbox_proc, note,
                                             capsys) -> None:
    assert _tell(paths, note()) == 0
    sandbox_proc.kill(9000007)
    assert _run(paths, "claim", "t1") == 0
    assert SAID not in capsys.readouterr().out
    assert not _news(paths).exists()


def test_the_file_says_which_claim(paths, busy, note) -> None:
    assert _tell(paths, note()) == 0
    said = json.loads(_news(paths).read_text())
    assert said["session_ref"] == "held" and set(said) == {"session_ref", "at"}
    tell.clear(paths, "t1")
    tell.clear(paths, "t1")  # none there: nothing to do
    assert not _news(paths).exists()
