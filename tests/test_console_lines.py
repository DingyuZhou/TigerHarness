"""One console line per problem (``tigerharness._logging``).

On the console a problem is said once, in plain words: ``warning: ...``,
no logger name, and no log line that repeats the error the command prints
under it. A unit's log (stderr is the system log) and a person who sets
``TIGERHARNESS_LOG_LEVEL`` get the log as it always was: every record, as
``WARNING tigerharness.x.y: ...``.
"""
from __future__ import annotations

import ast
import logging
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from tigerharness import _logging
from tigerharness import drive_timer as dt
from tigerharness import remote_control as rc
from tigerharness import usage_guard
from tigerharness.vendors import answers
from tigerharness._logging import ALSO_PRINTED, ENV_VAR, configure_cli_logging
from tigerharness.billing import BillingCheck
from tigerharness.cli import main as cli_main
from tigerharness.journal import due
from tigerharness.journal.cli import main as journal_main
from tigerharness.journal.lock import TaskLockTimeout, task_lock
from tigerharness.journal.models import State, Status
from tigerharness.journal.owner import identify
from tigerharness.journal.paths import JournalPaths
from tigerharness.journal.sweep import sweep
from tigerharness.slack_bridge import notify
from tests.journal.test_cli import _seed

SRC = Path(_logging.__file__).resolve().parent
OLD = "2026-06-02T08:00:00Z"


@pytest.fixture
def fresh_root():
    """Call it first in the test: the root logger as a CLI process starts
    with it, without handlers, so that ``configure_cli_logging`` installs
    its own (``basicConfig`` does nothing while one is there). pytest adds
    its capture handlers again at the start of each phase, so a fixture
    cannot clear them for the test's body. They go back afterwards."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level

    def clear() -> None:
        root.handlers = []

    yield clear
    root.handlers = handlers
    root.setLevel(level)


def _task(root: Path, tid: str = "t1", *, state: State = State.PENDING,
          journal_root: str | None = None) -> Path:
    paths = JournalPaths(root=root).ensure()
    s = Status(id=tid, title=f"Task {tid}", kind="task", persona="P",
               state=state, sessions=0 if state is State.PENDING else 1,
               max_sessions=5, created_at=OLD, updated_at=OLD,
               journal_root=journal_root)
    (paths.active / tid).mkdir(parents=True)
    (paths.active / tid / "status.json").write_text(s.to_json())
    return root


# ------------------------------------------------- the two ways a line looks


def test_the_console_says_a_problem_once_in_plain_words(fresh_root, capsys):
    fresh_root()
    assert configure_cli_logging() == logging.WARNING
    log = logging.getLogger("tigerharness.journal.cli")
    log.warning("release refused: %s is pending", "t1", extra=ALSO_PRINTED)
    log.warning("lock: %s still locked after the wait", "t2")
    log.info("not shown at WARNING")
    assert capsys.readouterr().err.splitlines() == [
        "warning: lock: t2 still locked after the wait"]


def test_notifys_info_lines_read_the_same_way(fresh_root, capsys):
    fresh_root()
    configure_cli_logging(default="INFO")
    logging.getLogger("tigerharness.slack_bridge.notify").info(
        "notify --log: no log channel is set; sending a DM instead")
    assert capsys.readouterr().err == (
        "info: notify --log: no log channel is set; sending a DM instead\n")


def test_the_console_keeps_a_traceback(fresh_root, capsys):
    fresh_root()
    configure_cli_logging()
    try:
        raise ValueError("bad")
    except ValueError:
        logging.getLogger("tigerharness.x").exception("it broke")
    err = capsys.readouterr().err.splitlines()
    assert err[0] == "error: it broke"
    assert err[1] == "Traceback (most recent call last):"
    assert err[-1] == "ValueError: bad"


def _stderr_to(monkeypatch, path: Path):
    stream = path.open("w", encoding="utf-8")
    monkeypatch.setattr(sys, "stderr", stream)
    return stream


def _journal_stream(path: Path) -> str:
    at = os.stat(path)
    return f"{at.st_dev}:{at.st_ino}"


def test_a_units_log_keeps_every_record_as_before(fresh_root, monkeypatch,
                                                 tmp_path):
    fresh_root()
    log_file = tmp_path / "journal.log"
    stream = _stderr_to(monkeypatch, log_file)
    monkeypatch.setenv("JOURNAL_STREAM", _journal_stream(log_file))
    configure_cli_logging()
    log = logging.getLogger("tigerharness.journal.cli")
    log.warning("release refused: %s is pending", "t1", extra=ALSO_PRINTED)
    log.warning("lock: %s still locked after the wait", "t2")
    stream.flush()
    assert log_file.read_text().splitlines() == [
        "WARNING tigerharness.journal.cli: release refused: t1 is pending",
        "WARNING tigerharness.journal.cli: lock: t2 still locked after the "
        "wait"]


def test_a_drives_tool_call_is_a_console(fresh_root, monkeypatch, tmp_path):
    """Everything a unit starts inherits ``JOURNAL_STREAM``; an agent's
    command in a drive writes to a pipe, not to the log it names."""
    fresh_root()
    log_file, pipe = tmp_path / "journal.log", tmp_path / "pipe"
    log_file.touch()
    stream = _stderr_to(monkeypatch, pipe)
    monkeypatch.setenv("JOURNAL_STREAM", _journal_stream(log_file))
    configure_cli_logging()
    logging.getLogger("tigerharness.x").warning("said", extra=ALSO_PRINTED)
    logging.getLogger("tigerharness.x").warning("only here")
    stream.flush()
    assert pipe.read_text() == "warning: only here\n"


@pytest.mark.parametrize("value", ["warning", "INFO", " debug "])
def test_asking_for_the_log_gets_the_log(fresh_root, capsys, monkeypatch,
                                         value):
    fresh_root()
    monkeypatch.setenv(ENV_VAR, value)
    configure_cli_logging()
    logging.getLogger("tigerharness.journal.cli").warning(
        "release refused: t1 is pending", extra=ALSO_PRINTED)
    assert capsys.readouterr().err == (
        "WARNING tigerharness.journal.cli: release refused: t1 is pending\n")


def test_a_value_that_is_no_level_leaves_the_console(fresh_root, capsys,
                                                     monkeypatch):
    fresh_root()
    monkeypatch.setenv(ENV_VAR, "verbose")
    configure_cli_logging()
    logging.getLogger("tigerharness.x").warning("said", extra=ALSO_PRINTED)
    logging.getLogger("tigerharness.x").warning("only here")
    assert capsys.readouterr().err == "warning: only here\n"


# ------------------------------------------------------ in a real process


def _cli(args: list[str], **kw) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items()
           if k not in ("JOURNAL_STREAM", ENV_VAR)} | kw.pop("env", {})
    return subprocess.run(
        [sys.executable, "-c",
         "import sys; from tigerharness.cli import main; "
         "sys.exit(main(sys.argv[1:]))", *args],
        text=True, env=env, timeout=60, **kw)


def test_a_real_process_prints_one_line_and_logs_both(tmp_path):
    """The incident: ``journal release <pending>`` printed a WARNING with
    the logger's name above its error. In a unit the log keeps both."""
    root = _task(tmp_path / "journal")
    args = ["journal", "release", "t1", "--journal-dir", str(root)]
    console = _cli(args, capture_output=True)
    assert console.returncode == 1
    [line] = console.stderr.splitlines()
    assert line.startswith("error: task t1 is pending: no session has "
                           "claimed it")

    log_file = tmp_path / "unit.log"
    with log_file.open("w") as stderr:
        unit = _cli(args, stdout=subprocess.PIPE, stderr=stderr,
                    env={"JOURNAL_STREAM": _journal_stream(log_file)})
    assert unit.returncode == 1
    assert log_file.read_text().splitlines() == [
        "WARNING tigerharness.journal.cli: release refused: t1 is pending",
        line]


# --------------------------------------- the reported commands, one line each


def test_release_of_a_pending_task(fresh_root, capsys, tmp_path):
    fresh_root()
    root = _task(tmp_path / "journal")
    assert journal_main(["release", "t1", "--journal-dir", str(root)]) == 1
    [line] = capsys.readouterr().err.splitlines()
    assert line.startswith("error: task t1 is pending")


def test_claim_of_a_done_task(fresh_root, capsys, tmp_path):
    fresh_root()
    root = _task(tmp_path / "journal", state=State.DONE)
    assert journal_main(["claim", "t1", "--journal-dir", str(root)]) == 1
    assert capsys.readouterr().err == "error: task is done; not claimable\n"


def test_claim_where_nobody_can_be_identified(fresh_root, capsys,
                                              monkeypatch, tmp_path):
    """It printed three lines: the owner check's warning, the claim's,
    and the error."""
    fresh_root()
    from tigerharness.journal import owner as _owner
    monkeypatch.setattr(_owner, "PROC_ROOT", tmp_path / "no-proc")
    root = _task(tmp_path / "journal")
    assert journal_main(["claim", "t1", "--journal-dir", str(root)]) == 1
    [line] = capsys.readouterr().err.splitlines()
    assert line.startswith("error: claim refused: cannot identify the "
                           "session claiming t1 (cannot read the boot id")


def test_stop_now_of_a_drive_that_will_not_end(fresh_root, capsys,
                                                monkeypatch, sandbox_proc,
                                                tmp_path):
    """It printed two lines: stop --now's warning, and the error."""
    fresh_root()
    team = tmp_path / "Tigers"
    (team / "configs").mkdir(parents=True)
    (team / "configs" / "personas.yaml").write_text("personas: []\n")
    paths = JournalPaths(root=team / "journal")
    _seed(paths, "t1", state=State.IN_PROGRESS, session_ref="held",
          sessions=1,
          owner=sandbox_proc.other(unit="claude-drive-tigers@t1.service"))
    monkeypatch.setattr(dt, "stop_drive", lambda unit: "failed (exit 1)")
    assert journal_main(["stop", "t1", "--now",
                         "--journal-dir", str(paths.root)]) == 1
    [line] = capsys.readouterr().err.splitlines()
    assert line == ('error: not stopped: t1 "Task t1": its session could '
                    'not be ended: failed (exit 1). The stop stays asked '
                    'for: the task is paused as soon as that session ends, '
                    'and nothing else takes it. Run this again to retry.')


def test_drive_timer_status_before_install(fresh_root, capsys, tmp_path):
    fresh_root()
    team = tmp_path / "team"
    (team / "configs").mkdir(parents=True)
    assert cli_main(["dt", "status", "--team-dir", str(team)]) == 1
    assert capsys.readouterr().err == f"no drive timer serves {team}\n"


def test_drive_timer_usage_when_not_signed_in(fresh_root, capsys,
                                              sandbox_usage):
    fresh_root()
    sandbox_usage.error = answers.NotRead(
        "claude shows no plan limits for this login")
    assert cli_main(["dt", "usage"]) == 0
    out, err = capsys.readouterr()
    assert "plan usage:   cannot be read: claude shows no plan limits" in out
    assert err == ""


def test_notify_without_slack(fresh_root, capsys, monkeypatch, tmp_path):
    fresh_root()
    monkeypatch.chdir(tmp_path)
    assert cli_main(["notify", "text", "hi"]) == 2
    [line] = capsys.readouterr().err.splitlines()
    assert line.startswith("error: slack creds not configured")


def test_journal_due_on_a_journal_it_cannot_read(fresh_root, capsys,
                                                 tmp_path):
    fresh_root()
    (tmp_path / "file").write_text("x")
    assert journal_main(["due", "--journal-dir", str(tmp_path / "file")]) \
        == due.DUE_REFUSED
    [line] = capsys.readouterr().err.splitlines()
    assert "cannot read the journal: NotADirectoryError" in line


def test_journal_sweep_names_a_misplaced_task_once(fresh_root, capsys,
                                                   tmp_path):
    fresh_root()
    root = _task(tmp_path / "journal", journal_root=str(tmp_path / "other"))
    assert journal_main(["sweep", "--journal-dir", str(root)]) == 0
    out, err = capsys.readouterr()
    assert "  - t1  (scheduled into: " in out
    assert err == ""


# ------------------------------------- who marks a record as said elsewhere


def _said(caplog) -> list[bool]:
    return [getattr(r, "also_printed", False) for r in caplog.records
            if r.levelno >= logging.WARNING]


@pytest.mark.parametrize("says", [False, True])
def test_owner_identify(caplog, tmp_path, says):
    assert identify(proc_root=tmp_path, start_pid=1, env={},
                    caller_says_why=says)[0] is None
    assert _said(caplog) == [says]


@pytest.mark.parametrize("says", [False, True])
def test_usage_guard_read(caplog, sandbox_usage, says):
    sandbox_usage.error = answers.NotRead("not signed in")
    assert usage_guard.read(caller_says_why=says).error == "not signed in"
    assert _said(caplog) == [says]


@pytest.mark.parametrize("says", [False, True])
@pytest.mark.parametrize("env", [{}, {"SLACK_BOT_TOKEN": "xoxb-real"}])
def test_notify_creds(caplog, monkeypatch, tmp_path, says, env):
    monkeypatch.chdir(tmp_path)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert notify.SlackNotifier.try_load(caller_says_why=says) is None
    assert _said(caplog) == [says]


@pytest.mark.parametrize("says", [False, True])
def test_due_check(caplog, tmp_path, says):
    (tmp_path / "file").write_text("x")
    c = due.check(JournalPaths(root=tmp_path / "file"), tmp_path,
                  caller_says_why=says)
    assert c.code == due.DUE_REFUSED
    assert _said(caplog) == [says]


@pytest.mark.parametrize("says", [False, True])
def test_due_check_on_a_bad_board(caplog, tmp_path, says):
    root = _task(tmp_path / "journal")
    (root / "board.json").write_text("{bad")
    c = due.check(JournalPaths(root=root), tmp_path, caller_says_why=says)
    assert c.board_error
    assert _said(caplog) == [says]


@pytest.mark.parametrize("says", [False, True])
def test_sweep_of_a_misplaced_task(caplog, tmp_path, says):
    root = _task(tmp_path / "journal", journal_root=str(tmp_path / "o"))
    assert sweep(JournalPaths(root=root), read_only=True,
                 caller_says_why=says).misplaced
    assert _said(caplog) == [says]


def test_a_held_lock_is_its_catchers_to_say(caplog, tmp_path):
    paths = JournalPaths(root=_task(tmp_path / "journal"))
    with task_lock(paths, "t1"):
        with pytest.raises(TaskLockTimeout), task_lock(paths, "t1",
                                                       wait_s=0):
            pass
    assert _said(caplog) == [True]


def test_a_lock_that_cannot_open_is_its_catchers_to_say(caplog, tmp_path):
    paths = JournalPaths(root=_task(tmp_path / "journal"))
    (paths.root / ".locks").write_text("not a folder")
    with pytest.raises(Exception, match="cannot lock"), \
            task_lock(paths, "t1"):
        pass
    assert _said(caplog) == [True]


@pytest.mark.parametrize("result", [dt.Result(ok=True), rc.Result(ok=True)])
def test_a_failed_result_is_printed_by_its_command(caplog, result):
    result.fail("systemctl --user stop x failed")
    assert _said(caplog) == [True]


def test_a_recorded_billing_refusal_is_the_claims_to_say(caplog, tmp_path):
    paths = JournalPaths(root=tmp_path / "journal").ensure()
    due.record_refusal(paths, BillingCheck(), "claude-drive-x@t1.service")
    assert _said(caplog) == [True]


# --------------------------------- the guard against the next doubled line

#: A log call followed by a print to stderr that says something else, by
#: ``file:line`` of the log call, with why. Empty: every one says the same.
SAYS_SOMETHING_ELSE: dict[str, str] = {}

_LOG_NAMES = {"log", "logger", "_log", "LOG", "_logger"}
_LOUD = {"warning", "error", "exception", "critical"}
_MARKS = {"ALSO_PRINTED", "said"}


def _is_loud_log(stmt: ast.stmt) -> bool:
    call = getattr(stmt, "value", None)
    return (isinstance(stmt, ast.Expr) and isinstance(call, ast.Call)
            and isinstance(call.func, ast.Attribute)
            and call.func.attr in _LOUD
            and isinstance(call.func.value, ast.Name)
            and call.func.value.id in _LOG_NAMES)


def _prints_to_stderr(stmt: ast.stmt) -> bool:
    return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
               and n.func.id == "print"
               and any(k.arg == "file" and ast.unparse(k.value) == "sys.stderr"
                       for k in n.keywords)
               for n in ast.walk(stmt))


def _log_then_print(source: str) -> tuple[list[int], list[int]]:
    """The lines of the log calls a print to stderr follows in the same
    block: (unmarked, marked). Marked is ``extra=ALSO_PRINTED``, or
    ``extra=said`` where a function sets ``said`` from its
    ``caller_says_why``; any other ``extra=`` hides nothing."""
    bare, marked = [], []
    for node in ast.walk(ast.parse(source)):
        for field in ("body", "orelse", "finalbody"):
            block = getattr(node, field, None)
            if not isinstance(block, list):
                continue
            for i, stmt in enumerate(block):
                if _is_loud_log(stmt) and any(
                        _prints_to_stderr(s) for s in block[i + 1:]):
                    has = any(k.arg == "extra"
                              and ast.unparse(k.value) in _MARKS
                              for k in stmt.value.keywords)
                    (marked if has else bare).append(stmt.lineno)
    return bare, marked


def test_no_log_line_repeats_the_error_printed_under_it():
    """A ``log.warning`` the command follows with its own ``print(...,
    file=sys.stderr)`` is the same problem twice on the console. Pass
    ``extra=ALSO_PRINTED`` (the system log keeps it), or, when the print
    says something else, list the call in ``SAYS_SOMETHING_ELSE``."""
    found, marked = [], 0
    for path in sorted(SRC.rglob("*.py")):
        bare, done = _log_then_print(path.read_text(encoding="utf-8"))
        marked += len(done)
        found += [f"{path.relative_to(SRC)}:{n}" for n in bare]
    assert [f for f in found if f not in SAYS_SOMETHING_ELSE] == []
    assert marked >= 25  # it does see them: journal/cli.py's refusals


def test_the_guard_finds_the_shape():
    source = textwrap.dedent("""
        def refuse(x):
            if x:
                log.warning("refused: %s", x)
                print(f"error: {x}", file=sys.stderr)
                return 1
            try:
                pass
            except OSError as exc:
                log.error("cannot: %s", exc, extra=ALSO_PRINTED)
                print(f"error: {exc}", file=sys.stderr)
            log.warning("only the log")
            print("fine", file=sys.stdout)

        def decide():
            log.info("decision")
            print("error: x", file=sys.stderr)

        def hides_nothing(x):
            log.warning("refused: %s", x, extra={})
            print(f"error: {x}", file=sys.stderr)
            log.warning("refused: %s", x, extra=said)
            print(f"error: {x}", file=sys.stderr)
    """)
    bare, marked = _log_then_print(source)
    assert (sorted(bare), sorted(marked)) == ([4, 20], [10, 22])
