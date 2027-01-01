"""Important tasks first: the mark (``journal.important``), the order the
sweep gives with it, the ``journal important`` verb, ``journal new
--important`` / ``--important-if``, what ``list`` and ``sweep`` show, and
the final check of an important task."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from tigerharness import drive_timer
from tigerharness.journal import important as imp
from tigerharness.journal import scaffold
from tigerharness.journal.cli import main
from tigerharness.journal.models import State, Status
from tigerharness.journal.owner import Owner
from tigerharness.journal.paths import JournalPaths
from tigerharness.journal.sweep import SweepResult, sweep

OLD = "2026-06-02T08:00:00Z"
NEWER = "2026-06-03T08:00:00Z"
DRIVE = "TIGERHARNESS_DRIVE_UNIT"
A, B, C, D = ("20260601-a-0000000a", "20260602-b-0000000b",
              "20260603-c-0000000c", "20260604-d-0000000d")


def _paths(tmp_path: Path) -> JournalPaths:
    return JournalPaths(root=tmp_path / "journal").ensure()


def _task(paths: JournalPaths, tid: str, *, state: State = State.PENDING,
          updated_at: str = OLD, tray: str = "active",
          after: list[str] | None = None, owner: Owner | None = None,
          mark: bool = False) -> Status:
    s = Status(id=tid, title=f"Task {tid[9]}", kind="task", persona="P",
               state=state, sessions=0 if state is State.PENDING else 1,
               max_sessions=5, created_at=OLD, updated_at=updated_at,
               session_ref="tok" if owner is not None else None,
               owner=owner, after=list(after or []))
    folder = getattr(paths, tray) / tid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "status.json").write_text(s.to_json())
    (folder / "progress.md").write_text(f"# Progress: {tid}\n\n")
    if mark:
        (folder / imp.FILE).write_text(imp.record("journal important", OLD))
    return s


@pytest.fixture
def jdir(tmp_path, monkeypatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(DRIVE, raising=False)
    return _paths(tmp_path).root


def _j(jdir: Path, *argv: str) -> int:
    return main(["--journal-dir", str(jdir), *argv])


def _ids(tasks: list[Status]) -> list[str]:
    return [s.id for s in tasks]


# ---------------------------------------------------------------- the mark


class TestMarked:
    def test_only_a_regular_file_is_a_mark(self, tmp_path, caplog):
        caplog.set_level("INFO", logger="tigerharness.journal.important")
        folder = tmp_path / "t"
        folder.mkdir()
        assert not imp.marked(folder)
        assert not imp.marked(tmp_path / "missing")
        (tmp_path / "real").write_text("{}")
        os.symlink(tmp_path / "real", folder / imp.FILE)
        assert not imp.marked(folder)  # a link is no mark
        (folder / imp.FILE).unlink()
        os.symlink(tmp_path / "nowhere", folder / imp.FILE)
        assert not imp.marked(folder)
        (folder / imp.FILE).unlink()
        (folder / imp.FILE).mkdir()
        assert not imp.marked(folder)
        (folder / imp.FILE).rmdir()
        assert caplog.text.count("that is no regular file: not a mark") == 3
        (folder / imp.FILE).write_text("")  # what it says does not count
        assert imp.marked(folder)

    def test_a_planted_fifo_never_hangs_the_board(self, tmp_path):
        paths = _paths(tmp_path)
        _task(paths, A)
        os.mkfifo(paths.task_dir(A) / imp.FILE)
        os.symlink("/dev/zero", paths.task_dir(A) / "x")
        started = time.monotonic()
        result = sweep(paths, read_only=True)
        assert time.monotonic() - started < 5
        assert result.important == set()
        assert _ids(result.actionable()) == [A]

    def test_is_important_looks_in_every_tray(self, tmp_path):
        paths = _paths(tmp_path)
        _task(paths, A, mark=True)
        _task(paths, B, tray="needs_input", state=State.NEEDS_INPUT, mark=True)
        _task(paths, C, tray="done", state=State.DONE, mark=True)
        _task(paths, D)
        assert [imp.is_important(paths, t) for t in (A, B, C, D)] == [
            True, True, True, False]
        assert not imp.is_important(paths, "../" + A)
        assert not imp.is_important(paths, "20260605-gone-0000000e")

    def test_set_by_person_reads_only_a_clean_small_record(
            self, tmp_path, deep_json_refused):
        folder = tmp_path / "t"
        folder.mkdir()
        mark = folder / imp.FILE
        cases = [
            (imp.record("journal important", OLD), True),
            (imp.record("journal new --important", OLD), True),
            (imp.record(imp.COPIED, OLD, [A]), False),
            ("{", False), ("[1]", False), ('{"by": 1}', False),
            ("[" * 4000 + "]" * 0, False),
            ('{"by": "journal important", "x": "' + "y" * 5000 + '"}', False),
        ]
        for text, want in cases:
            mark.write_text(text)
            assert imp.set_by_person(folder) is want, text[:40]
        assert len(deep_json_refused) == 1
        mark.write_bytes(b"\xff\xfe")
        assert imp.set_by_person(folder) is False
        mark.unlink()
        assert imp.set_by_person(folder) is False
        os.mkfifo(mark)
        started = time.monotonic()
        assert imp.set_by_person(folder) is False  # never waits on it
        assert time.monotonic() - started < 5
        mark.unlink()
        (tmp_path / "real").write_text(imp.record("journal important", OLD))
        os.symlink(tmp_path / "real", mark)
        assert imp.set_by_person(folder) is False

    def test_record_is_for_people(self):
        assert json.loads(imp.record("x", OLD)) == {"marked_at": OLD,
                                                    "by": "x"}
        assert json.loads(imp.record("y", OLD, [A]))["as_important_as"] == [A]


# ---------------------------------------------------------------- the order


class TestOrder:
    def test_nothing_marked_keeps_the_old_order(self, tmp_path):
        paths = _paths(tmp_path)
        for tid in (D, B, A, C):
            _task(paths, tid)
        result = sweep(paths, read_only=True)
        assert result.important == set()
        assert _ids(result.actionable()) == [A, B, C, D]
        assert _ids(result.picks(2)) == [A, B]
        paths2 = _paths(tmp_path / "two")
        _task(paths2, A, state=State.IN_PROGRESS, updated_at=NEWER)
        _task(paths2, B, state=State.IN_PROGRESS, updated_at=OLD)
        assert _ids(sweep(paths2, read_only=True).actionable()) == [B, A]

    def test_a_marked_pending_task_starts_first(self, tmp_path):
        paths = _paths(tmp_path)
        _task(paths, A)
        _task(paths, B)
        _task(paths, C, mark=True)
        _task(paths, D, mark=True)
        result = sweep(paths, read_only=True)
        assert result.important == {C, D}
        assert _ids(result.actionable()) == [C, D, A, B]
        assert _ids(result.startable()) == [C, D, A, B]
        assert _ids(result.picks(3)) == [C, D, A]
        assert _ids(result.picks(3, running=[C])) == [D, A]

    def test_a_marked_halfway_task_resumes_first(self, tmp_path):
        paths = _paths(tmp_path)
        _task(paths, A, state=State.IN_PROGRESS, updated_at=OLD)
        _task(paths, B, state=State.IN_PROGRESS, updated_at=NEWER, mark=True)
        assert _ids(sweep(paths, read_only=True).actionable()) == [B, A]

    def test_halfway_tasks_still_come_before_a_marked_new_one(self, tmp_path):
        paths = _paths(tmp_path)
        _task(paths, A, state=State.IN_PROGRESS)
        _task(paths, B, mark=True)
        result = sweep(paths, read_only=True)
        assert _ids(result.actionable()) == [A]
        assert _ids(result.picks(2)) == [A, B]

    def test_waits_and_the_setting_still_hold(self, tmp_path, sandbox_proc):
        paths = _paths(tmp_path)
        _task(paths, A)
        _task(paths, B, after=[A], mark=True)  # waits for A, marked or not
        result = sweep(paths, read_only=True)
        assert _ids(result.waiting) == [B]
        assert _ids(result.actionable()) == [A]
        paths2 = _paths(tmp_path / "two")
        _task(paths2, A, state=State.IN_PROGRESS, owner=sandbox_proc.other())
        _task(paths2, B, mark=True)
        busy = sweep(paths2, read_only=True)
        assert _ids(busy.in_progress_busy) == [A]
        assert busy.actionable(1) == [] and busy.picks(1) == []
        assert _ids(busy.actionable(2)) == [B]

    def test_a_parked_task_shows_its_mark_and_stays_parked(self, tmp_path):
        paths = _paths(tmp_path)
        _task(paths, A, tray="needs_input", state=State.NEEDS_INPUT, mark=True)
        _task(paths, B)
        result = sweep(paths, read_only=True)
        assert result.important == {A}
        assert _ids(result.actionable()) == [B]

    def test_a_result_built_by_hand_orders_the_same(self):
        def st(tid: str) -> Status:
            return Status(id=tid, title=tid, kind="task", persona="P",
                          state=State.PENDING, sessions=0, max_sessions=5,
                          created_at=OLD, updated_at=OLD)
        r = SweepResult(pending=[st(A), st(B)], important={B})
        assert _ids(r.actionable()) == [B, A]


# ---------------------------------------------------------------- the verb


class TestVerb:
    def test_mark_again_clear_again(self, jdir, capsys, caplog):
        paths = JournalPaths(root=jdir)
        _task(paths, A)
        with caplog.at_level("INFO", logger="tigerharness.journal.cli"):
            assert _j(jdir, "important", A) == 0
        assert "is important: the board takes it" in capsys.readouterr().out
        assert f"important: {A} marked" in caplog.text
        mark = paths.task_dir(A) / imp.FILE
        assert json.loads(mark.read_text())["by"] == "journal important"
        first = mark.read_bytes()
        assert _j(jdir, "important", A) == 0
        assert "is important already" in capsys.readouterr().out
        assert mark.read_bytes() == first
        assert _j(jdir, "important", A, "--clear") == 0
        assert "no longer important" in capsys.readouterr().out
        assert not mark.exists()
        assert _j(jdir, "important", A, "--clear") == 0
        assert "was not marked important" in capsys.readouterr().out
        progress = paths.progress_md(A).read_text()
        assert progress.count("Marked important (`journal important`)") == 1
        assert progress.count("No longer important") == 1
        assert not list(paths.task_dir(A).glob(".*.tmp"))

    @pytest.mark.parametrize("marker", [DRIVE, "TIGERHARNESS_WORKER_UNIT"])
    @pytest.mark.parametrize("clear", [[], ["--clear"]])
    def test_a_drive_may_not_mark_or_clear(self, jdir, capsys, monkeypatch,
                                           clear, marker):
        paths = JournalPaths(root=jdir)
        _task(paths, A, mark=bool(clear))
        before = sorted(p.name for p in paths.task_dir(A).iterdir())
        monkeypatch.setenv(marker, "claude-drive-t@x.service")
        assert _j(jdir, "important", A, *clear) == 1
        assert "a drive or a worker does not mark tasks important" in (
            capsys.readouterr().err)
        assert sorted(p.name for p in paths.task_dir(A).iterdir()) == before
        assert "important" not in paths.progress_md(A).read_text()

    def test_a_parked_task_can_be_marked(self, jdir, capsys):
        paths = JournalPaths(root=jdir)
        _task(paths, A, tray="needs_input", state=State.NEEDS_INPUT)
        assert _j(jdir, "important", A) == 0
        assert imp.marked(paths.needs_input_dir(A))

    def test_refusals(self, jdir, capsys):
        paths = JournalPaths(root=jdir)
        _task(paths, A, tray="done", state=State.DONE)
        assert _j(jdir, "important", A) == 1
        assert "is closed" in capsys.readouterr().err
        _task(paths, B, state=State.DONE)  # done, not yet archived
        assert _j(jdir, "important", B) == 1
        assert "nothing left to order" in capsys.readouterr().err
        assert not imp.marked(paths.task_dir(B))
        assert _j(jdir, "important", C) == 1
        assert "no task" in capsys.readouterr().err
        _task(paths, D)
        paths.status_json(D).write_text("{")
        assert _j(jdir, "important", D) == 1
        assert "cannot be read or is invalid" in capsys.readouterr().err
        assert not imp.marked(paths.task_dir(D))
        assert _j(jdir, "important", "../x") == 1
        assert "unsafe task id" in capsys.readouterr().err

    def test_a_task_folder_swapped_for_a_link_writes_nothing(self, jdir,
                                                              tmp_path,
                                                              capsys):
        paths = JournalPaths(root=jdir)
        _task(paths, A)
        elsewhere = tmp_path / "elsewhere"
        paths.task_dir(A).rename(elsewhere)
        os.symlink(elsewhere, paths.task_dir(A))
        assert _j(jdir, "important", A) == 1
        assert "cannot change the important mark" in capsys.readouterr().err
        assert not (elsewhere / imp.FILE).exists()

    def test_links_planted_in_the_folder_move_nothing(self, jdir, tmp_path):
        paths = JournalPaths(root=jdir)
        _task(paths, A)
        victim = tmp_path / "victim"
        victim.write_text("keep\n")
        folder = paths.task_dir(A)
        os.symlink(victim, folder / imp.FILE)
        (folder / "progress.md").unlink()
        os.symlink(victim, folder / "progress.md")
        assert _j(jdir, "important", A, "--clear") == 0  # a link: no mark
        assert (folder / imp.FILE).is_symlink()
        assert _j(jdir, "important", A) == 0
        assert not (folder / imp.FILE).is_symlink()
        assert imp.marked(folder)
        assert victim.read_text() == "keep\n"

    def test_a_progress_fifo_is_skipped_without_blocking(self, jdir):
        paths = JournalPaths(root=jdir)
        _task(paths, A)
        _task(paths, B)
        for tid in (A, B):
            paths.progress_md(tid).unlink()
            os.mkfifo(paths.progress_md(tid))
        assert _j(jdir, "important", A) == 0  # no reader: not opened
        reader = os.open(paths.progress_md(B), os.O_RDONLY | os.O_NONBLOCK)
        try:
            assert _j(jdir, "important", B) == 0  # opened, not a file
            assert os.read(reader, 10) == b""  # nothing was written to it
        finally:
            os.close(reader)
        assert imp.marked(paths.task_dir(A)) and imp.marked(paths.task_dir(B))

    def test_a_hard_linked_progress_is_left_alone(self, jdir, tmp_path):
        """A progress.md that is a second name of a file outside the team
        gets no line, marking or clearing: the Operator runs this outside
        a drive, so the append must not write through a planted link."""
        paths = JournalPaths(root=jdir)
        _task(paths, A)
        victim = tmp_path / "victim"
        victim.write_text("keep\n")
        progress = paths.progress_md(A)
        progress.unlink()
        os.link(victim, progress)
        assert _j(jdir, "important", A) == 0
        assert imp.marked(paths.task_dir(A))
        assert _j(jdir, "important", A, "--clear") == 0
        assert not imp.marked(paths.task_dir(A))
        assert victim.read_text() == "keep\n"
        assert os.stat(victim).st_nlink == 2  # still linked, not replaced

    def test_no_progress_file_is_no_error(self, jdir):
        paths = JournalPaths(root=jdir)
        _task(paths, A)
        paths.progress_md(A).unlink()
        assert _j(jdir, "important", A) == 0
        assert imp.marked(paths.task_dir(A))


# ---------------------------------------------------------------- new


def _prd(tmp_path: Path) -> str:
    prd = tmp_path / "prd.md"
    prd.write_text("# Do it\n\nbody\n")
    return str(prd)


class TestNew:
    def _made(self, out: str) -> str:
        return out.split("Scaffolded: ", 1)[1].split()[0]

    def test_important(self, jdir, tmp_path, capsys):
        assert _j(jdir, "new", "--prd", _prd(tmp_path), "--persona", "P",
                  "--important") == 0
        out = capsys.readouterr().out
        assert "important:    yes" in out
        folder = JournalPaths(root=jdir).task_dir(self._made(out))
        assert json.loads((folder / imp.FILE).read_text())["by"] == (
            "journal new --important")

    def test_unmarked_says_nothing_new(self, jdir, tmp_path, capsys):
        assert _j(jdir, "new", "--prd", _prd(tmp_path), "--persona", "P") == 0
        out = capsys.readouterr().out
        assert "important:" not in out
        assert not imp.marked(JournalPaths(root=jdir).task_dir(
            self._made(out)))

    @pytest.mark.parametrize("marker", [DRIVE, "TIGERHARNESS_WORKER_UNIT"])
    def test_a_drive_may_not_ask_for_it(self, jdir, tmp_path, capsys,
                                        monkeypatch, marker):
        monkeypatch.setenv(marker, "claude-drive-t@x.service")
        assert _j(jdir, "new", "--prd", _prd(tmp_path), "--persona", "P",
                  "--important") == 1
        assert "a drive or a worker does not mark" in capsys.readouterr().err
        assert JournalPaths(root=jdir).list_active_ids() == []

    def test_a_worker_holding_no_task_copies_no_mark(self, jdir, tmp_path,
                                                     capsys, monkeypatch):
        """A worker copies only the mark of the task its session holds (the
        plan's T4b; ``tests/test_worker_take.py`` has the held one): here
        it holds none, so nothing is copied; the task is still made, and a
        note says so."""
        paths = JournalPaths(root=jdir)
        _task(paths, A, tray="done", state=State.DONE, mark=True)
        monkeypatch.setenv("TIGERHARNESS_WORKER_UNIT",
                           "claude-worker-t.service")
        assert _j(jdir, "new", "--prd", _prd(tmp_path), "--persona", "P",
                  "--important-if", A) == 0
        assert ("a drive or a worker copies only the mark of its own task "
                "(none here)") in capsys.readouterr().err
        made = paths.list_active_ids()
        assert len(made) == 1
        assert not imp.is_important(paths, made[0])

    def test_important_if_copies_a_mark(self, jdir, tmp_path, capsys,
                                        caplog):
        paths = JournalPaths(root=jdir)
        _task(paths, A, tray="done", state=State.DONE, mark=True)
        _task(paths, B)
        with caplog.at_level("INFO", logger="tigerharness.journal.cli"):
            assert _j(jdir, "new", "--prd", _prd(tmp_path), "--persona",
                      "P", "--important-if", B, "--important-if", A,
                      "--important-if", A) == 0
        out = capsys.readouterr().out
        assert "important:    yes" in out
        data = json.loads((paths.task_dir(self._made(out)) / imp.FILE)
                          .read_text())
        assert data["by"] == "journal new --important-if"
        assert data["as_important_as"] == [A]
        assert f"new: important, as {A} is" in caplog.text

    def test_a_drive_copies_only_its_own_tasks_mark(self, jdir, tmp_path,
                                                     capsys, monkeypatch):
        """The approval a drive queues for its own important work is
        important; an unrelated marked task lends a drive's new task
        nothing (review 1, medium)."""
        paths = JournalPaths(root=jdir)
        _task(paths, A, state=State.IN_PROGRESS, mark=True)  # the drive's
        _task(paths, C, mark=True)                           # somebody's
        unit = drive_timer.drive_unit_name(tmp_path, A)
        assert unit is not None
        monkeypatch.setenv(DRIVE, unit)
        assert _j(jdir, "new", "--prd", _prd(tmp_path), "--persona", "P",
                  "--important-if", C, "--important-if", A) == 0
        out, err = capsys.readouterr()
        assert "important:    yes" in out
        data = json.loads((paths.task_dir(self._made(out)) / imp.FILE)
                          .read_text())
        assert data["as_important_as"] == [A]
        assert (f"a drive or a worker copies only the mark of its own task "
                f"({A}), so "
                f"{C} gave none.") in err

    def test_a_drive_does_not_copy_a_copy(self, jdir, tmp_path, capsys,
                                          monkeypatch):
        """Review 2, low: one important task's approval is important, not
        every task the drives after it queue."""
        paths = JournalPaths(root=jdir)
        _task(paths, A, state=State.IN_PROGRESS)
        (paths.task_dir(A) / imp.FILE).write_text(
            imp.record(imp.COPIED, OLD, [B]))
        monkeypatch.setenv(DRIVE, drive_timer.drive_unit_name(tmp_path, A))
        assert _j(jdir, "new", "--prd", _prd(tmp_path), "--persona", "P",
                  "--important-if", A) == 0
        out, err = capsys.readouterr()
        assert not imp.marked(paths.task_dir(self._made(out)))
        assert f"the mark of {A} is itself a copy" in err
        monkeypatch.delenv(DRIVE)  # a person may: the final check of it
        assert _j(jdir, "new", "--prd", _prd(tmp_path), "--persona", "P",
                  "--important-if", A) == 0
        assert imp.marked(paths.task_dir(self._made(
            capsys.readouterr().out)))

    def test_a_linked_journal_folder_still_finds_the_own_task(
            self, tmp_path, capsys, monkeypatch):
        """Review 2, low: the team folder is the one the unit was named for,
        though journal/ is a link to elsewhere."""
        team = tmp_path / "Team"
        team.mkdir()
        real = _paths(tmp_path / "store")
        os.symlink(real.root, team / "journal")
        _task(real, A, state=State.IN_PROGRESS, mark=True)
        monkeypatch.setenv(DRIVE, drive_timer.drive_unit_name(team, A))
        for cwd, journal in ((tmp_path, str(team / "journal")),
                             (team, "journal")):
            monkeypatch.chdir(cwd)
            assert main(["--journal-dir", journal, "new", "--prd",
                         _prd(tmp_path), "--persona", "P",
                         "--important-if", A]) == 0
            out = capsys.readouterr().out
            assert imp.marked(real.task_dir(self._made(out)))
        monkeypatch.setenv("TIGERHARNESS_JOURNAL_DIR", "journal")  # no flag
        assert main(["new", "--prd", _prd(tmp_path), "--persona", "P",
                     "--important-if", A]) == 0
        assert imp.marked(real.task_dir(self._made(capsys.readouterr().out)))

    @pytest.mark.parametrize("unit", [
        "claude-drive-elsewhere@20260603-c-0000000c.service", "odd"])
    def test_a_drive_cannot_borrow_an_unrelated_mark(self, jdir, tmp_path,
                                                      capsys, monkeypatch,
                                                      unit):
        paths = JournalPaths(root=jdir)
        _task(paths, C, mark=True)
        _task(paths, D)
        own = drive_timer.drive_unit_name(tmp_path, D)
        monkeypatch.setenv(DRIVE, unit if unit != "odd" else own)
        assert _j(jdir, "new", "--prd", _prd(tmp_path), "--persona", "P",
                  "--important-if", C) == 0
        out, err = capsys.readouterr()
        assert "important:" not in out
        assert not imp.marked(paths.task_dir(self._made(out)))
        assert (f"its own task ({D if unit == 'odd' else 'none here'}), "
                f"so {C} gave none") in err
        assert _j(jdir, "sweep", "--format", "json") == 0
        assert json.loads(capsys.readouterr().out)["actionable"][0] == C

    def test_important_if_an_unmarked_task_marks_nothing(self, jdir,
                                                         tmp_path, capsys):
        paths = JournalPaths(root=jdir)
        _task(paths, B)
        assert _j(jdir, "new", "--prd", _prd(tmp_path), "--persona", "P",
                  "--important-if", B,
                  "--important-if", "20260609-gone-0000000f") == 0
        out = capsys.readouterr().out
        assert "important:" not in out
        assert not imp.marked(paths.task_dir(self._made(out)))

    def test_important_if_takes_only_task_ids(self, jdir, tmp_path, capsys):
        assert _j(jdir, "new", "--prd", _prd(tmp_path), "--persona", "P",
                  "--important-if=../x", "--important-if=a/b") == 2
        err = capsys.readouterr().err
        assert "not a task id: '../x', 'a/b'. Nothing was created." in err
        assert JournalPaths(root=jdir).list_active_ids() == []

    def test_the_mark_is_written_before_the_status(self, tmp_path,
                                                   monkeypatch):
        paths = _paths(tmp_path)
        written: list[str] = []
        real = scaffold._write_atomic

        def spy(path, text):
            written.append(Path(path).name)
            return real(path, text)

        monkeypatch.setattr(scaffold, "_write_atomic", spy)
        scaffold.new_task(prd_text="# T\n", persona="P", paths=paths,
                          important=imp.record("t", OLD))
        assert written.index(imp.FILE) < written.index("status.json")


# ---------------------------------------------------------------- shows


class TestShows:
    def test_list(self, jdir, capsys):
        paths = JournalPaths(root=jdir)
        _task(paths, A)
        assert _j(jdir, "list") == 0
        plain = capsys.readouterr().out
        assert "IMPORTANT" not in plain and "yes" not in plain
        assert _j(jdir, "list", "--format", "json") == 0
        assert json.loads(capsys.readouterr().out)["important"] == []
        _task(paths, B, mark=True)
        _task(paths, C, tray="needs_input", state=State.NEEDS_INPUT, mark=True)
        assert _j(jdir, "list") == 0
        head, rule, *rows = capsys.readouterr().out.splitlines()
        assert head.split() == ["ID", "STATE", "KIND", "PERSONA",
                                "IMPORTANT", "TITLE"]
        col = head.index("IMPORTANT")
        assert {r.split()[0]: r[col:col + 9].strip() for r in rows} == {
            A: "", B: "yes", C: "yes"}
        assert {r.split()[0]: r[col + 11:] for r in rows} == {
            A: "Task a", B: "Task b", C: "Task c"}
        assert _j(jdir, "list", "--format", "json") == 0
        assert json.loads(capsys.readouterr().out)["important"] == [B, C]

    def test_a_copy_shows_as_copied(self, jdir, capsys):
        paths = JournalPaths(root=jdir)
        _task(paths, A, mark=True)
        _task(paths, B)
        (paths.task_dir(B) / imp.FILE).write_text(
            imp.record(imp.COPIED, OLD, [A]))
        assert _j(jdir, "list") == 0
        head, rule, *rows = capsys.readouterr().out.splitlines()
        col = head.index("IMPORTANT")
        assert [r[col:col + 9].strip() for r in rows] == ["yes", "copied"]

    def test_a_title_cannot_start_a_line(self, jdir, capsys):
        """Review 2, low: control characters in a title are escaped."""
        paths = JournalPaths(root=jdir)
        _task(paths, A, mark=True)
        odd = _task(paths, B)
        odd.title = f"x\n{A}  pending  task  P  yes  y\rz\u2028w"
        paths.status_json(B).write_text(odd.to_json())
        for argv in (["list"], ["sweep"]):
            assert _j(jdir, *argv) == 0
            out = capsys.readouterr().out
            assert "\r" not in out and "\u2028" not in out
            assert "x\\n" in out and "y\\rz\\u2028w" in out
            assert len(out.splitlines()) == len(
                out.replace("\\n", "").splitlines())

    def test_a_title_cannot_pass_for_the_mark(self, jdir, capsys):
        """Review 1, low: the mark is shown where no title reaches."""
        paths = JournalPaths(root=jdir)
        _task(paths, A, mark=True)
        fake = _task(paths, B)
        fake.title = "[important] fake"
        paths.status_json(B).write_text(fake.to_json())
        assert _j(jdir, "list") == 0
        head, rule, *rows = capsys.readouterr().out.splitlines()
        col = head.index("IMPORTANT")
        assert [r[col:col + 9].strip() for r in rows] == ["yes", ""]
        assert _j(jdir, "sweep") == 0
        out = capsys.readouterr().out
        assert f"  - [important] {A}  [pending]  Task a" in out
        assert f"  - {B}  [pending]  [important] fake" in out

    def test_sweep(self, jdir, capsys):
        paths = JournalPaths(root=jdir)
        _task(paths, A)
        _task(paths, B, mark=True)
        _task(paths, C, after=[A], mark=True)
        assert _j(jdir, "sweep") == 0
        out = capsys.readouterr().out
        assert f"  - [important] {B}  [pending]  Task b" in out
        assert out.index(f"  - [important] {B}") < out.index(
            f"  - {A}  [pending]")
        assert f"  - [important] {C}  Task c  (after {A}: pending)" in out
        assert _j(jdir, "sweep", "--format", "json") == 0
        data = json.loads(capsys.readouterr().out)
        assert data["important"] == [B, C]
        assert data["actionable"] == [B, A]


# ---------------------------------------------------------------- final check


FINISHED = "20261213-002121-ship-it-b6478c3f"
ROUTINE = "20261213-002122-docs-0a1b2c3d"


@pytest.mark.parametrize("marked, want", [((FINISHED,), True), ((), False)])
def test_the_final_check_of_an_important_task_is_important(
        tmp_path, monkeypatch, marked, want):
    monkeypatch.delenv(DRIVE, raising=False)
    monkeypatch.chdir(tmp_path)
    paths = _paths(tmp_path)
    for tid in (FINISHED, ROUTINE):
        folder = paths.done / tid
        folder.mkdir()
        (folder / "status.json").write_text(json.dumps(
            {"id": tid, "state": "done"}))
        if tid in marked:
            (folder / imp.FILE).write_text("{}")
    assert main(["--journal-dir", str(paths.root), "final-check",
                 "--persona", "P", FINISHED, ROUTINE]) == 0
    [check] = paths.list_active_ids()
    assert imp.marked(paths.task_dir(check)) is want
    if want:
        assert json.loads((paths.task_dir(check) / imp.FILE).read_text())[
            "as_important_as"] == [FINISHED]
