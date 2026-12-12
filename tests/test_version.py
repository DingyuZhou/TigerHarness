"""Which code a check or a drive ran on (``tigerharness._version``): a real
git checkout in a temporary folder, and the two lines that name it."""
from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import claude_shim, guard_team
from tigerharness import __version__, _version

PLAIN = f"tigerharness {__version__}"


def _git(where: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(where), "-c", "user.name=T", "-c",
         "user.email=t@example.com", *args],
        check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """A checkout with the package in ``src/``, as an editable install's."""
    root = tmp_path / "checkout"
    package = root / "src" / "tigerharness"
    package.mkdir(parents=True)
    (package / "cli.py").write_text("code = 1\n")
    (root / "README.md").write_text("read me\n")
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "start")
    return root


def _package(root: Path) -> Path:
    return root / "src" / "tigerharness"


def test_a_checkout_names_its_commit(checkout: Path) -> None:
    commit = _git(checkout, "rev-parse", "HEAD")
    assert _version.describe(_package(checkout)) == (
        f"{PLAIN}, commit {commit[:8]}")


def test_it_follows_the_checkout(checkout: Path) -> None:
    before = _version.describe(_package(checkout))
    _git(checkout, "commit", "-q", "--allow-empty", "-m", "an update")
    assert _version.describe(_package(checkout)) != before


def test_a_worktree_names_its_own_commit(checkout: Path) -> None:
    """There ``.git`` is a file."""
    tree = checkout.parent / "tree"
    _git(checkout, "worktree", "add", "-q", "--detach", str(tree))
    _git(tree, "commit", "-q", "--allow-empty", "-m", "only here")
    commit = _git(tree, "rev-parse", "HEAD")
    assert commit != _git(checkout, "rev-parse", "HEAD")
    assert _version.describe(_package(tree)).endswith(f"commit {commit[:8]}")


def test_edited_code_is_not_the_commits(checkout: Path) -> None:
    """Said of the code only: other edits, and stray files, change nothing
    that runs."""
    (checkout / "README.md").write_text("edited\n")
    (_package(checkout) / "stray.py").write_text("")
    assert "edits" not in _version.describe(_package(checkout))
    (_package(checkout) / "cli.py").write_text("code = 2\n")
    assert _version.describe(_package(checkout)).endswith(
        " with uncommitted edits")


def test_another_repository_around_an_install_is_not_named(
    checkout: Path,
) -> None:
    """A venv in a project's checkout: git would name the project's commit."""
    package = checkout / ".venv" / "lib" / "site-packages" / "tigerharness"
    package.mkdir(parents=True)
    assert _version.describe(package) == PLAIN


def test_a_git_hooks_variables_do_not_mislead_it(
    checkout: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-q")
    _git(other, "commit", "-q", "--allow-empty", "-m", "another project")
    commit = _git(checkout, "rev-parse", "HEAD")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    assert _version.describe(_package(checkout)).endswith(
        f"commit {commit[:8]}")


def test_it_leaves_the_checkout_alone(checkout: Path) -> None:
    """An update moves the live checkout while checks run. A plain `git
    status` would rewrite the index, under a lock the update then finds."""
    code, index = _package(checkout) / "cli.py", checkout / ".git" / "index"
    os.utime(code, (1, 1))  # what makes it want to
    before = index.read_bytes()
    said = _version.describe(_package(checkout))
    assert ", commit " in said and not said.endswith(("unknown", "edits"))
    assert index.read_bytes() == before
    (checkout / ".git" / "index.lock").write_text("")  # an update at work
    assert _version.describe(_package(checkout)) == said


@pytest.mark.parametrize("script", [
    "exit 128",                       # a checkout git refuses to read
    "echo '# branch.oid abc'; exit 1",
    "exit 0",                         # an answer with no commit in it
    "sleep 5; echo '# branch.oid 12345678'",
])
def test_a_git_that_does_not_answer_stops_nothing(
    checkout: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    script: str,
) -> None:
    fake = tmp_path / "bin" / "git"
    fake.parent.mkdir()
    fake.write_text(f"#!/bin/sh\nexec 2>/dev/null\n{script}\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(fake.parent), prepend=":")
    monkeypatch.setattr(_version, "GIT_WAIT_S", 0.5)
    assert _version.describe(_package(checkout)) == f"{PLAIN}, commit unknown"


def test_no_git_at_all_stops_nothing(
    checkout: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert _version.describe(_package(checkout)) == f"{PLAIN}, commit unknown"


# ------------------------------------------------- the two lines in the log

#: What runs in the drive timer's units, with the line's text fixed so that
#: the test need not know this checkout's commit.
RUN = """
import sys
from pathlib import Path
from tigerharness import _version, drive_timer
from tigerharness.journal import due
from tigerharness.journal.cli import main

_version.describe = lambda: "tigerharness 9"
if sys.argv[1] == "drive":
    sys.exit(drive_timer.run_drive(
        Path.cwd(), [sys.argv[2], "/bin/sh", "-c", "echo claude >&2"], env={}))
if sys.argv[1] == "broken":
    due.check = None
sys.exit(main(["--journal-dir", "journal", "due"]))
"""


def _unit(tmp_path: Path, what: str, env: dict[str, str] | None = None,
          ) -> tuple[str, str, int]:
    """Run *what* as its unit does, with a file for the system log: what
    the log got, what stdout got, and the exit code. *env* as systemd would
    set it, or with *env* on top. The folder is the team, with its guard
    (no drive starts without one)."""
    guard_team(tmp_path)
    log = tmp_path / "log"
    with open(log, "w") as fh:
        at = os.fstat(fh.fileno())
        proc = subprocess.run(
            [sys.executable, "-c", RUN, what, claude_shim(tmp_path)],
            cwd=tmp_path,
            stdout=subprocess.PIPE, stderr=fh, text=True,
            env={**os.environ, "HOME": str(tmp_path),
                 "JOURNAL_STREAM": f"{at.st_dev}:{at.st_ino}",
                 **(env or {})})
    return log.read_text(), proc.stdout, proc.returncode


def test_each_check_says_which_code_it_runs_on(tmp_path: Path) -> None:
    """``journal due`` is the first thing a check runs. Its answer stays
    alone on stdout."""
    log, out, code = _unit(tmp_path, "check")
    assert log == "tigerharness 9\n"
    assert out.startswith("nothing due") and code == 10


def test_a_check_that_crashes_has_said_so_first(tmp_path: Path) -> None:
    """It matters most for the check that an update broke."""
    log, _, code = _unit(tmp_path, "broken")
    assert log.startswith("tigerharness 9\nTraceback") and code == 1


def test_each_drive_says_which_code_it_starts_on(tmp_path: Path) -> None:
    """Once, and before ``claude`` starts."""
    log, out, code = _unit(tmp_path, "drive")
    assert (log, out, code) == ("tigerharness 9\nclaude\n", "", 0)


@pytest.mark.parametrize("stream", ["", "8:12", "nonsense"])
@pytest.mark.parametrize("what", ["check", "drive"])
def test_nobody_else_is_told(tmp_path: Path, what: str, stream: str) -> None:
    """A session inside a drive inherits the variable, with its own stderr."""
    log, _, _ = _unit(tmp_path, what, {"JOURNAL_STREAM": stream})
    assert "tigerharness 9" not in log


@pytest.mark.parametrize("what, code", [("check", 10), ("drive", 0)])
def test_a_log_that_went_away_stops_nothing(
    tmp_path: Path, what: str, code: int,
) -> None:
    """The system log restarted: nothing reads its end any more. The line
    is lost, and that is all."""
    guard_team(tmp_path)
    read, write = os.pipe()
    os.close(read)
    at = os.fstat(write)
    try:
        # Nothing of the drive's own goes to stderr here.
        proc = subprocess.run(
            [sys.executable, "-c", RUN.replace("claude >&2", "claude"),
             what, claude_shim(tmp_path)], cwd=tmp_path,
            stdout=subprocess.PIPE, stderr=write,
            text=True, env={**os.environ, "HOME": str(tmp_path),
                            "JOURNAL_STREAM": f"{at.st_dev}:{at.st_ino}"})
    finally:
        os.close(write)
    assert proc.returncode == code
    assert proc.stdout.startswith(
        {"check": "nothing due", "drive": "claude"}[what])


@pytest.mark.parametrize("stderr", [None, io.StringIO()])
def test_a_process_without_a_stderr_stops_nothing(
    stderr: object, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "stderr", stderr)
    monkeypatch.setattr(_version, "describe", pytest.fail)
    _version.note_in_log()


def test_the_line_in_the_log_is_the_description(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In this process, where coverage counts."""
    with open(tmp_path / "log", "w") as fh:
        at = os.fstat(fh.fileno())
        monkeypatch.setenv("JOURNAL_STREAM", f"{at.st_dev}:{at.st_ino}")
        monkeypatch.setattr(sys, "stderr", fh)
        _version.note_in_log()
        monkeypatch.undo()
    assert (tmp_path / "log").read_text() == _version.describe() + "\n"
