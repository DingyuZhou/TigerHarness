"""What the drive timer's watcher sees on journal/active/ (ADR 0014).

The watcher is a systemd path unit with ``PathChanged=<team>/journal/active``.
systemd watches that folder through inotify with the mask below (systemd's
``src/core/path.c``, ``flags_table[PATH_CHANGED]``) and starts the drive
service on any event; the service's gate, ``journal due``, then decides
whether a drive runs (exit 0) or the start is a quiet skip (exit 10).

These tests put the same watch on a real journal and run the real journal
commands, so they show without systemd which commands start the service
and what the gate says when they do:

- a new task, an answered question and a resumed task fire, and the gate
  runs a drive.
  ``journal new`` fires once, when the complete task is renamed in;
- every write a drive makes either fires nothing (claim, step-done, a
  release that keeps the task in active/) or fires when nothing is due (a
  park, a sweep, an abort), so a drive cannot start the next one. A
  release with work left fires nothing: the gate would say due, and that
  is the timer's to pick up.

systemd's half (a change made while the service runs starts no second
run; a skip leaves the watcher waiting) was checked on systemd 262 with
throwaway transient units, and ``docs/drive-timer.md`` records it.
"""
from __future__ import annotations

import ctypes
import os
import struct
import sys
from pathlib import Path

import pytest

from tests.journal.test_cli import _asked
from tigerharness.journal.cli import main as journal_main
from tigerharness.journal.due import DUE_NO
from tigerharness.journal.paths import JournalPaths

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="inotify is Linux-only, as is the systemd path unit")

#: inotify event bits (linux/inotify.h).
_BITS = {
    0x004: "attrib", 0x008: "close_write", 0x040: "moved_from",
    0x080: "moved_to", 0x100: "create", 0x200: "delete",
    0x400: "delete_self", 0x800: "move_self",
}
#: systemd's mask for ``PathChanged=``: every bit above.
PATH_CHANGED = sum(_BITS)
_EVENT = struct.Struct("iIII")


class Watch:
    """An inotify watch on one folder with systemd's PathChanged mask."""

    def __init__(self, folder: Path) -> None:
        libc = ctypes.CDLL(None, use_errno=True)
        self.fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        assert self.fd >= 0, os.strerror(ctypes.get_errno())
        wd = libc.inotify_add_watch(self.fd, str(folder).encode(), PATH_CHANGED)
        assert wd >= 0, os.strerror(ctypes.get_errno())

    def events(self) -> list[tuple[str, str]]:
        """Every event since the last call, as (kind, name)."""
        out: list[tuple[str, str]] = []
        while True:
            try:
                buf = os.read(self.fd, 65536)
            except BlockingIOError:
                return out
            i = 0
            while i < len(buf):
                _wd, mask, _cookie, size = _EVENT.unpack_from(buf, i)
                name = buf[i + _EVENT.size:i + _EVENT.size + size]
                kinds = [k for bit, k in _BITS.items() if mask & bit]
                out.append((",".join(kinds), name.rstrip(b"\0").decode()))
                i += _EVENT.size + size

    def close(self) -> None:
        os.close(self.fd)


@pytest.fixture
def team(tmp_path: Path) -> Path:
    """A team root whose journal/active/ exists, as the first
    ``journal new`` leaves it."""
    team = tmp_path / "team"
    (team / "configs").mkdir(parents=True)
    (team / "configs" / "personas.yaml").write_text(
        "default_persona: Mitsui\npersonas:\n  - name: Mitsui\n")
    (team / "journal" / "active").mkdir(parents=True)
    return team


@pytest.fixture
def watch(team: Path):
    w = Watch(team / "journal" / "active")
    yield w
    w.close()


@pytest.fixture
def note(tmp_path: Path) -> str:
    path = tmp_path / "note.md"
    path.write_text("# Note\n\nDid the work.\n")
    return str(path)


def _j(team: Path, *args: str) -> int:
    return journal_main(["--journal-dir", str(team / "journal"), *args])


def _fires(watch: Watch, team: Path, *args: str) -> list[tuple[str, str]]:
    """What the watcher sees while one journal command runs."""
    watch.events()
    assert _j(team, *args) == 0, args
    return watch.events()


def _new(team: Path, tmp_path: Path, slug: str) -> str:
    prd = tmp_path / f"{slug}.md"
    prd.write_text(f"# {slug}\n\nDo {slug}.\n")
    before = set(JournalPaths(root=team / "journal").list_active_ids())
    assert _j(team, "new", "--prd", str(prd), "--slug", slug,
              "--persona", "Mitsui") == 0
    [task_id] = set(JournalPaths(root=team / "journal").list_active_ids()) - before
    return task_id


def test_the_mask_is_systemds() -> None:
    """IN_DELETE_SELF|IN_MOVE_SELF|IN_ATTRIB|IN_CLOSE_WRITE|IN_CREATE|
    IN_DELETE|IN_MOVED_FROM|IN_MOVED_TO, as path.c spells it."""
    assert PATH_CHANGED == 0x400 | 0x800 | 0x004 | 0x008 | 0x100 | 0x200 | 0x040 | 0x080


def test_a_new_task_fires_once_it_is_complete(
    team: Path, watch: Watch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    prd = tmp_path / "brief.md"
    prd.write_text("# Brief\n\nDo it.\n")
    events = _fires(watch, team, "new", "--prd", str(prd), "--slug", "brief",
                    "--persona", "Mitsui")
    [task_id] = JournalPaths(root=team / "journal").list_active_ids()
    # One rename of the finished folder: never a mkdir in active/ that the
    # gate could read before status.json exists.
    assert events == [("moved_to", task_id)]
    assert _j(team, "due") == 0


def test_an_answered_question_fires_and_is_due(
    team: Path, watch: Watch, tmp_path: Path, note: str,
) -> None:
    task_id = _new(team, tmp_path, "ask")
    assert _j(team, "claim", task_id) == 0
    assert _fires(watch, team, "release", task_id, "--state", "needs_input",
                  "--question", note) == [("moved_from", task_id)]
    assert _j(team, "due") == DUE_NO
    assert _fires(watch, team, "answer", task_id,
                  *_asked(team / "journal", task_id), "--say", "yes") == [
        ("moved_to", task_id)]
    assert _j(team, "due") == 0


def test_a_drive_cannot_start_the_next_one(
    team: Path, watch: Watch, tmp_path: Path, note: str,
) -> None:
    """A drive's own writes fire nothing, or fire with nothing due."""
    task_id = _new(team, tmp_path, "work")
    # Drive 1 claims, files a step and releases with work left: nothing
    # fires, though the task is now due again (the timer resumes it).
    assert _fires(watch, team, "sweep") == []
    assert _fires(watch, team, "claim", task_id) == []
    assert _fires(watch, team, "step-done", "--task", task_id, "--step",
                  "tests", "--output", note) == []
    assert _fires(watch, team, "release", task_id, "--next-action",
                  "go on") == []
    assert _j(team, "due") == 0
    # Drive 2 resumes it and finishes it: nothing fires, nothing is due.
    assert _fires(watch, team, "sweep") == []
    assert _fires(watch, team, "claim", task_id) == []
    assert _fires(watch, team, "release", task_id, "--state", "done",
                  "--output", note) == []
    assert _j(team, "due") == DUE_NO
    # The next sweep archives it: that fires, and the gate skips.
    assert _fires(watch, team, "sweep") == [("moved_from", task_id)]
    assert _j(team, "due") == DUE_NO


@pytest.mark.parametrize("args, fired", [
    (("--state", "blocked", "--next-action", "needs a person"), False),
    (("--state", "needs_input", "--question", "{note}"), True),
])
def test_a_drive_that_stops_short_starts_nothing(
    team: Path, watch: Watch, tmp_path: Path, note: str,
    args: tuple[str, ...], fired: bool,
) -> None:
    task_id = _new(team, tmp_path, "short")
    assert _j(team, "claim", task_id) == 0
    events = _fires(watch, team, "release", task_id,
                    *(a.replace("{note}", note) for a in args))
    assert events == ([("moved_from", task_id)] if fired else [])
    assert _j(team, "due") == DUE_NO


def test_a_resumed_task_fires_and_a_stopped_one_does_not(
    team: Path, watch: Watch, tmp_path: Path,
) -> None:
    task_id = _new(team, tmp_path, "pause")
    assert _fires(watch, team, "stop", task_id) == []
    assert _j(team, "due") == DUE_NO
    # Nothing in active/ is renamed, so `resume` touches the folder itself.
    assert _fires(watch, team, "resume", task_id) == [("attrib", "")]
    assert _j(team, "due") == 0


def test_an_abort_fires_and_the_gate_skips(
    team: Path, watch: Watch, tmp_path: Path,
) -> None:
    task_id = _new(team, tmp_path, "drop")
    assert _fires(watch, team, "abort", task_id, "--reason", "not needed") == [
        ("moved_from", task_id)]
    assert _j(team, "due") == DUE_NO


def test_a_task_queued_behind_a_busy_one_is_a_quiet_skip(
    team: Path, watch: Watch, tmp_path: Path,
) -> None:
    """Each new task fires, but none is due while this session's claim
    keeps another busy: a burst of these is a burst of quick skips, which
    is why the service has no start limit (test_drive_timer)."""
    busy = _new(team, tmp_path, "busy")
    assert _j(team, "claim", busy) == 0
    for slug in ("next-1", "next-2", "next-3"):
        watch.events()
        task_id = _new(team, tmp_path, slug)
        assert watch.events() == [("moved_to", task_id)]
        assert _j(team, "due") == DUE_NO
