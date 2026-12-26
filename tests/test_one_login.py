"""One job at a time on one login (``one_login.py``), and who waits for
whom."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

from tigerharness import ask, billing, drive_timer, one_login, vendors
from tigerharness.vendors.answers import Adapter


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(one_login, "POLL_S", 0.01)


def _vendor(login=None) -> Adapter:
    return Adapter(name="made-up", title="Made Up", find=lambda: None,
                   billing=lambda folder: billing.BillingCheck(), login=login)


@pytest.fixture
def codex(tmp_path, monkeypatch) -> Adapter:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    return vendors.adapter("codex")


def _elsewhere(monkeypatch):
    """As if the one that holds the turn were no process of ours."""
    monkeypatch.setattr(one_login, "_ours", lambda pid: False)


def test_a_vendor_whose_jobs_may_share_waits_for_nobody():
    with one_login.take(_vendor(), "one"), one_login.take(_vendor(), "two"):
        assert one_login.taken(_vendor()) == ""
    assert not one_login.turns().exists()
    assert vendors.adapter("claude").login is None


def test_one_at_a_time(tmp_path, codex, monkeypatch):
    _elsewhere(monkeypatch)
    said: list[str] = []
    with one_login.take(codex, "a drive of T") as turn:
        with pytest.raises(one_login.Taken) as who:
            one_login.take(codex, "a question", 0.05, said.append)
        assert str(who.value) == f"a drive of T (pid {os.getpid()}, for 0 min)"
        assert len(said) == 1 and said[0].startswith(
            f"Codex works one job at a time on one login, and {who.value} "
            f"has it: waiting up to ")
        assert one_login.taken(codex) == str(who.value)
        # Another login is another turn.
        one_login.take(_vendor(lambda: tmp_path / "other"), "x").release()
        turn.release()
        one_login.take(codex, "the next").release()
    assert one_login.taken(codex) == ""
    # No name is left for the next one that has it.
    assert not one_login._files(codex.login())[1].exists()


def test_the_turn_ends_with_the_process_that_holds_it(tmp_path, codex):
    login = codex.login()
    lock, _ = one_login._files(login)
    lock.parent.mkdir(parents=True)
    child = subprocess.Popen(
        [sys.executable, "-c", "import fcntl, sys; f = open(sys.argv[1], 'w');"
         "fcntl.flock(f, 2); print('held', flush=True); sys.stdin.read()",
         str(lock)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert child.stdout.readline() == "held\n"
    assert one_login.taken(codex) == "another job"  # nobody wrote who
    child.kill()
    child.communicate()
    assert one_login.taken(codex) == ""


def test_a_job_that_asks_for_its_own_turn_is_told_at_once(codex):
    with one_login.take(codex, "a drive"):
        with pytest.raises(one_login.Taken) as who:
            one_login.take(codex, "a question of its own", 60.0)
        assert who.value.inside
        # From a process further down too.
        code = ("from tigerharness import one_login; import sys;"
                "print(one_login._ours(int(sys.argv[1])))")
        said = subprocess.run([sys.executable, "-c", code, str(os.getpid())],
                              capture_output=True, text=True, check=True)
        assert said.stdout == "True\n"


def test_who_holds_it_is_only_shown(tmp_path, codex, monkeypatch, caplog):
    _elsewhere(monkeypatch)
    with one_login.take(codex, "x\n\x1b[1m" + "y" * 500):
        assert "\n" not in one_login.taken(codex)
        assert len(one_login.taken(codex)) < 250
        info = one_login._files(codex.login())[1]
        info.unlink()
        info.symlink_to(tmp_path / "secret")
        assert one_login.taken(codex) == "another job"

    def full(*args):
        raise OSError("full")

    monkeypatch.setattr(one_login.usage_guard, "_write", full)
    one_login.take(codex, "x").release()
    assert "cannot note who holds it: full" in caplog.text


def test_a_lock_that_cannot_be_used(codex, monkeypatch, caplog, capsys,
                                    tmp_path):
    one_login.turns().parent.mkdir(parents=True)
    one_login.turns().write_text("a file")
    assert one_login.taken(codex) == ""
    assert "cannot tell who has it" in caplog.text
    (tmp_path / "q").write_text("Is it?")
    assert ask.main(["codex", "--cwd", str(tmp_path), str(tmp_path / "q")]
                    ) == ask.EXIT_FAILED
    assert "the lock of codex's login cannot be used" in capsys.readouterr().err


@pytest.mark.parametrize("ours, says", [
    (False, "still has it: try again later"),
    (True, "this session is that job")])
def test_a_question_waits_for_a_drive(codex, monkeypatch, tmp_path, capsys,
                                      ours, says):
    monkeypatch.setattr(one_login, "_ours", lambda pid: ours)
    monkeypatch.setattr(ask, "LOGIN_WAIT_S", 0.02)
    (tmp_path / "q").write_text("Is it?")
    with one_login.take(codex, "a drive of T"):
        assert ask.main(["codex", "--cwd", str(tmp_path), str(tmp_path / "q")],
                        backend_factory=None) == ask.EXIT_FAILED
    err = capsys.readouterr().err
    assert says in err and "a drive of T" in err
    assert ("waiting up to" in err) is not ours


@pytest.fixture
def one_at_a_time(monkeypatch, tmp_path):
    """The teams' drives on a vendor whose jobs share one login."""
    from tigerharness.vendors import answers

    vendor = Adapter(
        name="made-up", title="Made Up", find=lambda: None,
        billing=lambda folder: billing.BillingCheck(),
        login=lambda: tmp_path / "login",
        command=answers.Drive(
            called="made-up", words=lambda job: [job.program],
            start=lambda team, words, env: answers.Command(list(words),
                                                           dict(env)),
            read=lambda words: ({}, []), program=lambda: None,
            guard_lacks=lambda team, path: []),
        ready=lambda team, words: [])
    monkeypatch.setattr(vendors, "of_drives", lambda team: vendor)
    monkeypatch.setitem(vendors.VENDOR_CLIS, "made-up", "made-up")
    _elsewhere(monkeypatch)
    return vendor


def test_a_drive_waits_for_a_question_and_then_for_a_later_check(
        one_at_a_time, monkeypatch, tmp_path, capfd):
    from tigerharness.shims import limits as jobs

    monkeypatch.setattr(drive_timer, "LOGIN_WAIT_S", 0.02)
    with one_login.take(one_at_a_time, "a question"):
        assert drive_timer.run_drive(tmp_path, ["false"], env={}
                                     ) == drive_timer.NO_SLOT_EXIT
    err = capfd.readouterr().err
    assert "waiting up to" in err and "a later check starts this one" in err
    assert drive_timer.run_drive(tmp_path, ["false"], env={}) == 1
    # Only the drive that started counts, and it gave the login back.
    import time
    assert len(jobs.starts("made-up", time.time())) == 1
    assert one_login.taken(one_at_a_time) == ""
    result = drive_timer.report(tmp_path, env={
        "SERVICE_RESULT": "success", "EXIT_CODE": "exited",
        "EXIT_STATUS": str(drive_timer.NO_SLOT_EXIT)})
    assert result.messages == ["no drive: another drive took the last drive "
                               "slot, or another job has the login"]


def test_a_drive_whose_logins_lock_cannot_be_used(one_at_a_time, tmp_path,
                                                  capfd):
    one_login.turns().parent.mkdir(parents=True)
    one_login.turns().write_text("a file")
    assert drive_timer.run_drive(tmp_path, ["true"], env={}
                                 ) == drive_timer.SLOT_ERROR_EXIT
    assert "the lock of Made Up's login cannot be used" in (
        capfd.readouterr().err)
