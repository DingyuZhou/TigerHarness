"""A drive on Codex: its command, what stops one, how one ends, who pays and
how far the plan is used (``vendors/codex/``). No test runs the real
``codex``."""
from __future__ import annotations

import json
import os
import signal
import sys
import time
from pathlib import Path

import pytest

from tigerharness import (
    drive_slots, drive_timer, one_login, usage_guard, vendor_trial, vendors,
)
from tigerharness.journal import due, owner
from tigerharness.usage_guard import Limit
from tigerharness.vendors import answers
from tigerharness.vendors.answers import (
    DONE, FAILED, OUT_OF_PLAN, STOPPED, Event, Job, NotRead, Session,
)
from tigerharness.vendors.codex import account, command, events, guard, ready

RUN = account._run_codex  # before the suite's stand-in takes its place


@pytest.fixture
def codex(tmp_path, monkeypatch) -> answers.Adapter:
    """Codex 0.154.0, installed, signed in with ChatGPT and tested."""
    monkeypatch.setattr(ready, "SYSTEM", tmp_path / "etc")
    home = tmp_path / "codex-home"
    home.mkdir()
    (home / "auth.json").write_text('{"tokens": {}}')
    monkeypatch.setenv("CODEX_HOME", str(home))
    here = tmp_path / "bin"
    here.mkdir()
    (here / "codex").write_text("#!/bin/sh\necho codex-cli 0.154.0\n")
    (here / "codex").chmod(0o755)
    monkeypatch.setenv("PATH", f"{here}:{os.environ['PATH']}")
    passed("0.154.0")
    return vendors.adapter("codex")


def passed(version: str, how: bool = True) -> None:
    path = vendor_trial.record_file("chatgpt")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": version, "passed": how, "at": "x"}))


def words_of(codex, **given) -> list[str]:
    return codex.command.words(Job(program=str(codex.command.program()),
                                   prompt="Work.", name="n", **given))


# ------------------------------------------------------------ the command


def test_a_drives_words_and_the_way_back(codex, tmp_path):
    words = words_of(codex, model="gpt-6", max_turns="3")
    assert words == [
        str(tmp_path / "bin" / "codex"), "exec", "--json",
        "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox",
        "-m", "gpt-6", "Work."]
    assert codex.command.read(words) == ({"model": "gpt-6"}, [])
    assert codex.command.read(words_of(codex)) == ({}, [])
    assert codex.command.read([]) == ({}, [])
    assert codex.command.read(["codex", "exec", "--full-auto", "x"]) == (
        {}, ["exec", "--full-auto"])


def test_what_runs_has_the_guard_and_the_rules(codex, tmp_path):
    made = codex.command.start(tmp_path, words_of(codex), {
        "A": "1", "BASH_ENV": "x"})
    flags = guard.flags(tmp_path)
    at = made.argv.index(flags[0])
    assert made.argv[at:at + len(flags)] == flags
    assert made.argv[-1] == "Work."
    assert made.argv[-2].startswith('developer_instructions="You work by')
    assert "needs_input" in made.argv[-2]
    assert made.env == {"A": "1"} and list(made.dropped) == ["BASH_ENV"]
    assert codex.command.guard_lacks(tmp_path, "") == []


def test_no_codex_here(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    codex = vendors.adapter("codex")
    assert codex.command.program() is None and codex.find() is None


# ---------------------------------------------------- what stops a drive


def keys(codex, team, words) -> list[str]:
    return [p.key for p in codex.ready(team, words)]


def test_a_drive_that_may_start(codex, tmp_path):
    for words in (words_of(codex), words_of(codex, model="gpt-6")):
        assert codex.ready(tmp_path, words) == []


@pytest.mark.parametrize("more", [
    ["--dangerously-bypass-hook-trust"], ["--disable", "hooks"],
    ["--disable=hooks"], ["-p", "mine"], ["-pmine"], ["--profile=mine"],
    ["-c", "features.hooks=false"], ["--sandbox", "read-only"], ["-m", "-p"],
])
def test_a_word_of_somebodys_own_stops_it(codex, tmp_path, more):
    words = words_of(codex)
    for at in (2, len(words) - 1, len(words)):
        found = codex.ready(tmp_path, [*words[:at], *more, *words[at:]])
        assert [p.key for p in found] == ["codex-command"], (at, more)
    assert "install --force" in found[0].fix


def test_so_does_one_that_is_gone(codex, tmp_path):
    words = words_of(codex)
    words.remove("--dangerously-bypass-approvals-and-sandbox")
    assert keys(codex, tmp_path, words) == ["codex-command"]
    assert keys(codex, tmp_path, ["codex"]) == ["codex-command"]


def test_a_version_that_has_not_passed_the_vendor_test(codex, tmp_path):
    for version, how, says in (
            ("0.153.0", True, "Codex 0.154.0 was never tested here"),
            ("0.154.0", False, "did not pass the vendor test")):
        passed(version, how)
        found = codex.ready(tmp_path, words_of(codex))
        assert [p.key for p in found] == ["codex-untested"]
        said = answers.describe(found)
        assert says in said and said.startswith("it may not run by itself: ")
        assert "guard is not in force" not in said
    # The vendor test itself asks about the files alone.
    assert codex.ready(tmp_path, []) == []


def test_another_payer(codex, tmp_path, monkeypatch, sandbox_codex):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    found = codex.ready(tmp_path, words_of(codex))
    assert [p.key for p in found] == ["codex-billing"]
    assert "environment: OPENAI_API_KEY" in found[0].what
    assert "secret" not in found[0].what and sandbox_codex.asked == 0


def test_the_timer_starts_none_and_tells_the_operator_once(
        codex, tmp_path, monkeypatch, capfd):
    monkeypatch.setattr(vendors, "of_drives", lambda team: codex)
    monkeypatch.setattr(drive_timer, "_drive_words",
                        lambda service: words_of(codex))
    passed("0.153.0")
    team = tmp_path / "team"
    (team / "journal").mkdir(parents=True)
    assert drive_timer.run_drive(team, words_of(codex), env={}
                                 ) == drive_timer.GUARD_EXIT
    assert "Codex 0.154.0 was never tested here" in capfd.readouterr().err
    sent = []

    class Note:
        def dm_text(self, text):
            sent.append(text)
            return True

    for now in (1000.0, 1600.0):
        drive_timer.report(team, env={
            "SERVICE_RESULT": "exit-code", "EXIT_CODE": "exited",
            "EXIT_STATUS": str(drive_timer.GUARD_EXIT)}, now=now,
            notifier=Note)
    assert len(sent) == 1
    assert "no drive starts, because it may not run by itself: Codex" in sent[0]
    assert "nobody changed it on purpose" not in sent[0]


def test_a_no_that_is_gone_when_the_report_looks(codex, tmp_path,
                                                 monkeypatch):
    monkeypatch.setattr(vendors, "of_drives", lambda team: codex)
    monkeypatch.setattr(drive_timer, "_drive_words",
                        lambda service: words_of(codex))
    key, said = drive_timer._guard_failure(tmp_path)
    assert key == "guard:gone" and "or who pays could not be told" in said


def test_a_drive_runs_and_ends(codex, tmp_path, monkeypatch, capfd):
    """The timer's own ``run``, with a stand-in for ``codex``."""
    monkeypatch.setattr(vendors, "of_drives", lambda team: codex)
    (tmp_path / "bin" / "codex").write_text(
        '#!/bin/sh\n[ "$1" = --version ] && echo codex-cli 0.154.0 && exit\n'
        'for last; do :; done; echo "did: $last"; exit 3\n')
    assert drive_timer.run_drive(tmp_path, words_of(codex), env={}) == 3
    assert "did: Work." in capfd.readouterr().out
    assert one_login.taken(codex) == ""


def test_the_health_check_runs_without_codex(codex, tmp_path, monkeypatch,
                                             sandbox_codex):
    monkeypatch.setattr(vendors, "of_drives", lambda team: codex)
    assert drive_timer.run_drive(tmp_path, ["true"], env={}) == 0
    assert sandbox_codex.asked == 0


def test_a_drive_waits_for_the_login_before_it_asks_who_pays(
        codex, tmp_path, monkeypatch, capfd):
    """Nobody can be asked while a question runs on the login: that is a
    wait, not a bill."""
    monkeypatch.setattr(vendors, "of_drives", lambda team: codex)
    monkeypatch.setattr(one_login, "_ours", lambda pid: False)
    monkeypatch.setattr(drive_timer, "LOGIN_WAIT_S", 0.0)
    with one_login.take(codex, "a question"):
        assert drive_timer.run_drive(tmp_path, words_of(codex), env={}
                                     ) == drive_timer.NO_SLOT_EXIT
        found, busy = due._billing(codex, tmp_path)
        assert not found and "a question (pid" in busy
        # A key found is said at once, whoever has the login.
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        assert due._billing(codex, tmp_path)[0].sources
        monkeypatch.delenv("OPENAI_API_KEY")
    assert "a question" in capfd.readouterr().err
    # Cannot tell, and nobody has the login: a no.
    (tmp_path / "codex-home" / "auth.json").unlink()
    found, busy = due._billing(codex, tmp_path)
    assert found.unchecked and busy == ""


# ------------------------------------------------------------- how it ends


def lines(*said) -> bytes:
    return b"\n".join([b"noise", *(json.dumps(x).encode() for x in said),
                       b'"a word"', b'{"type": "item.comp'])


def message(text: str) -> dict:
    return {"type": "item.completed",
            "item": {"type": "agent_message", "text": text}}


LIMIT = "You've hit your usage limit. Try again at 2:57 AM."


@pytest.mark.parametrize("output, code, how, words", [
    (lines(message("First."), message(" All done. "),
           {"type": "turn.completed"}), 0, DONE, "All done."),
    (lines(message("Hm."), {"type": "turn.failed", "error": {
        "message": LIMIT}}), 1, OUT_OF_PLAN, LIMIT),
    (lines({"type": "turn.failed", "error": "odd"}), 1, FAILED, "odd"),
    (lines({"type": "turn.failed"}), 0, FAILED, "the turn failed"),
    (lines({"type": "turn.failed"}, {"type": "other"}), 0, FAILED,
     "the turn failed"),
    (lines({"type": "turn.failed"}, {"type": "turn.completed"}), 0, DONE, ""),
    (b"", 0, DONE, ""), (b"", 1, FAILED, ""),
    (b"", -signal.SIGTERM, STOPPED, ""), (b"", 143, STOPPED, ""),
    (b"", -signal.SIGKILL, FAILED, ""),
])
def test_how_a_drive_ended(codex, output, code, how, words):
    assert codex.ended(output, code) == answers.Ended(how, words)
    assert codex.events(output) == ([Event("end", words)] if words else [])


# -------------------------------------------------------------- the session


def test_a_claim_from_inside_codexs_own_sandbox_is_refused(tmp_path):
    """There the first process is Codex's, in a process space nobody else
    can look into."""
    session = vendors.adapter("codex").session
    env = {"CODEX_SESSION_ID": " 01a2 "}
    codex = owner.parse_stat("1 (codex) S 0 1 1 " + "0 " * 40)
    (tmp_path / "1").mkdir()
    cmdline = tmp_path / "1" / "cmdline"
    for argv, trouble in (
            (b"codex-linux-sandbox\0--command-cwd\0/x\0", True),
            (b"/x/codex\0exec\0", False),
            (b"codex\0remote-control\0", False)):
        cmdline.write_bytes(argv)
        found = session.of(codex, env, tmp_path)
        assert found.id == "01a2" and bool(found.trouble) is trouble
    assert session.id(env) == "01a2" and session.id({}) is None
    cmdline.unlink()
    assert session.of(codex, {}, tmp_path) == Session()


# ----------------------------------------------------- the account it is on


def test_the_limits_codex_tells(codex, sandbox_codex):
    assert codex.limits() == (Limit("5-hour", 12), Limit("weekly", 34))
    sandbox_codex.limits["secondary"] = None
    sandbox_codex.limits["primary"] = {
        "usedPercent": 5, "windowDurationMins": 10080, "resetsAt": 99}
    assert codex.limits() == (Limit("weekly", 5, 99.0),)
    sandbox_codex.limits["primary"]["windowDurationMins"] = 60
    with pytest.raises(NotRead, match="no 5-hour and no weekly limit"):
        codex.limits()


def bill(codex, tmp_path) -> list[str]:
    return codex.billing(tmp_path).items()


def test_who_pays(codex, tmp_path, sandbox_codex):
    assert bill(codex, tmp_path) == []
    for credits, says in (
            ({"hasCredits": True, "unlimited": False}, "has bought credits"),
            ({"hasCredits": False, "unlimited": True}, "has bought credits"),
            (None, "whether the ChatGPT account has bought credits")):
        sandbox_codex.limits["credits"] = credits
        assert says in " ".join(bill(codex, tmp_path))
    sandbox_codex.answers[2]["result"]["account"] = {"type": "apiKey"}
    assert bill(codex, tmp_path) == ["Codex is not signed in with ChatGPT"]
    # The files alone, for a caller that wants no program started.
    before = sandbox_codex.asked
    assert not codex.billing(tmp_path, auth=False)
    assert sandbox_codex.asked == before


@pytest.mark.parametrize("answer, says", [
    ({}, "gave no answer (it may take 20 s)"),
    ({2: {"error": {"message": "nope"}}}, "codex refused: nope"),
    ({2: {"error": "nope"}}, "codex refused: nope"),
    ({2: {"result": {"account": None}}}, "codex is not signed in"),
    ({2: {"result": 3}}, "not understood (TypeError)"),
    ({2: {"result": {"account": {"type": "chatgpt"}}}, 3: {"result": {
        "rateLimits": {"credits": None, "secondary": None, "primary": {
            "usedPercent": float("inf"), "windowDurationMins": 300,
            "resetsAt": None}}}}}, "not understood (ValueError)"),
])
def test_cannot_tell_is_a_no(codex, tmp_path, sandbox_codex, answer, says):
    sandbox_codex.answers = answer
    assert says in " ".join(bill(codex, tmp_path))
    with pytest.raises(NotRead):
        codex.limits()


def test_codex_that_cannot_be_started(codex, tmp_path, sandbox_codex,
                                      monkeypatch):
    sandbox_codex.fails = PermissionError()
    assert "could not be asked (PermissionError)" in bill(codex, tmp_path)[0]
    monkeypatch.setattr(command, "program", lambda: None)
    assert "codex is not on PATH" in bill(codex, tmp_path)[0]


def test_the_last_answer_counts_for_a_while(codex, tmp_path, sandbox_codex,
                                            monkeypatch):
    assert bill(codex, tmp_path) == []
    sandbox_codex.fails = OSError()
    now = time.time()
    monkeypatch.setattr(account.time, "time", lambda: now + 600)
    assert bill(codex, tmp_path) == []
    assert codex.limits()[0] == Limit("5-hour", 12)
    monkeypatch.setattr(account.time, "time", lambda: now + 3000)
    assert bill(codex, tmp_path) == []
    with pytest.raises(NotRead):
        codex.limits()  # they grow: too old
    monkeypatch.setattr(account.time, "time", lambda: now + 3700)
    assert bill(codex, tmp_path) != []
    # Another login's answer never counts, nor does a broken file.
    monkeypatch.setattr(account.time, "time", lambda: now)
    account._kept_file().write_text("{}")
    assert bill(codex, tmp_path) != []
    account._kept_file().write_text('{"login": "other"}')
    assert bill(codex, tmp_path) != []


SIGNED_IN = {2: {"result": {"account": {"type": "chatgpt"}}}}


@pytest.mark.parametrize("answer", [
    {2: {"result": {"account": None}}},
    {2: {"error": {"message": "token revoked"}}},
    {**SIGNED_IN, 3: {"result": {"rateLimits": {
        "primary": None, "secondary": None, "credits": {"balance": "20"}}}}},
])
def test_a_no_is_not_overruled_by_an_older_yes(codex, tmp_path, sandbox_codex,
                                               answer):
    good = sandbox_codex.answers
    assert bill(codex, tmp_path) == []
    sandbox_codex.answers = answer
    assert bill(codex, tmp_path)
    with one_login.take(codex, "a question"):  # nor later
        assert bill(codex, tmp_path)
    # Its servers cannot be reached: the older answer counts.
    sandbox_codex.answers = good
    assert bill(codex, tmp_path) == []
    sandbox_codex.answers = {**SIGNED_IN, 3: {"error": {"message": "offline"}}}
    assert bill(codex, tmp_path) == []


def test_a_kept_answer_that_cannot_be_deleted(codex, tmp_path, sandbox_codex,
                                              caplog):
    account._kept_file().mkdir(parents=True)
    sandbox_codex.answers = {2: {"result": {"account": None}}}
    assert bill(codex, tmp_path)
    assert "its last answer cannot be deleted" in caplog.text


def test_an_answer_that_cannot_be_kept(codex, tmp_path, monkeypatch, caplog):
    def full(*args):
        raise OSError("full")

    monkeypatch.setattr(usage_guard, "_write", full)
    assert bill(codex, tmp_path) == []
    assert "cannot keep what it said" in caplog.text


def told(at: float, used: float, credits=False, limit="codex") -> str:
    when = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(at))
    return json.dumps({"timestamp": when, "type": "event_msg", "payload": {
        "type": "token_count", "rate_limits": {
            "limit_id": limit, "secondary": None, "primary": {
                "used_percent": used, "window_minutes": 300, "resets_at": 9},
            "credits": {"has_credits": credits, "unlimited": False}}}})


def test_while_a_job_runs_its_own_record_is_read(codex, tmp_path,
                                                 sandbox_codex):
    """Codex is not started beside it: both could renew the login."""
    now = time.time()
    day = tmp_path / "codex-home" / "sessions" / "2026" / "12" / "26"
    with one_login.take(codex, "a drive"):
        with pytest.raises(NotRead, match="wrote nothing down yet"):
            codex.limits()
        day.mkdir(parents=True)
        (day / "a.jsonl").write_text("\n".join([
            told(now - 60, 20), told(now - 30, 40, credits=True),
            told(now, 99, limit="another-model"), '{"payload": "token_count"}',
            '{"payload": {"type": "x", "y": "token_count"}, '
            '"z":"token_count"}', '{"type":"token_count", half']))
        (day / "b.jsonl").write_text(told(now - 300, 10) + "\n")
        (day / "c.jsonl").write_text("{}")
        (day / "notes.txt").write_text(told(now, 77))
        assert codex.limits() == (Limit("5-hour", 40, 9.0),)
        assert "bought credits" in bill(codex, tmp_path)[0]
        assert sandbox_codex.asked == 0
        (day / "a.jsonl").unlink()
        (day / "b.jsonl").write_text(told(now - 1000, 10))
        with pytest.raises(NotRead):
            codex.limits()  # too long ago
        day.chmod(0)
        try:
            with pytest.raises(NotRead):
                codex.limits()
        finally:
            day.chmod(0o755)
    assert codex.limits() == (Limit("5-hour", 12), Limit("weekly", 34))


def test_a_lock_that_cannot_be_used(codex, tmp_path):
    state = drive_slots._home() / ".local" / "state" / "tigerharness"
    state.mkdir(parents=True)
    (state / "logins").write_text("a file")
    assert "lock cannot be used" in bill(codex, tmp_path)[0]


SERVER = """import json, sys, time
for line in sys.stdin:
    said = json.loads(line)
    if said.get("method") == "account/read":
        print(json.dumps({"method": "a/note"}), flush=True)
        print(json.dumps({"id": 2, "result": 2}), flush=True)
    if said.get("id") == 3 and "slow" not in sys.argv:
        print(json.dumps({"id": 3, "result": 3}), flush=True)
"""


def test_the_real_runner(tmp_path):
    """It keeps the input open, takes the two answers and ends the server,
    also one that does not answer."""
    server = [sys.executable, "-c", SERVER]
    assert RUN(server, os.environ, 20.0) == {
        2: {"id": 2, "result": 2}, 3: {"id": 3, "result": 3}}
    start = time.monotonic()
    assert set(RUN([*server, "slow"], os.environ, 1.0)) <= {2}
    assert time.monotonic() - start < 15
    # npm's codex is a launcher: what it started is ended too.
    start = time.monotonic()
    RUN(["/bin/sh", "-c", '"$@" & wait', "sh", "sleep", "60"], os.environ, 0.5)
    assert time.monotonic() - start < 15
    with pytest.raises(ValueError):
        RUN(["/bin/sh", "-c", "echo nonsense; cat"], os.environ, 5.0)


# ----------------------------------------------------- the cap on jobs


def test_drive_timer_jobs(capsys, monkeypatch):
    main = drive_timer.main
    assert main(["jobs"]) == 0
    assert capsys.readouterr().out.startswith(
        "Codex: jobs a day:   0 started in the last 24 hours; at most 12 do")
    assert main(["jobs", "4"]) == 0
    assert "at most 4 do" in capsys.readouterr().out
    assert main(["jobs", "-1"]) == 2
    monkeypatch.setattr(usage_guard, "_write", lambda *a: (_ for _ in ()
                                                           ).throw(OSError()))
    assert main(["jobs", "5"]) == 1
    monkeypatch.setenv("TIGERHARNESS_DRIVE_UNIT", "x")
    assert main(["jobs", "5"]) == 1
    assert "for the Operator to decide" in capsys.readouterr().err


def test_a_start_that_cannot_be_counted(monkeypatch, caplog):
    from tigerharness.shims import limits as jobs

    codex = vendors.adapter("codex")
    now = time.time()
    jobs.note(codex, now)
    jobs.starts_file("chatgpt").write_text('{"starts": [1e400, "x"]}')
    # How many started is not known, so none may.
    with pytest.raises(usage_guard.LineError, match="Delete it"):
        jobs.why(codex, now)
    assert "cannot be used, so no drive starts: the list" in jobs.line(
        codex, now)
    jobs.note(codex, now)
    assert "this start is not counted: the list" in caplog.text
    jobs.starts_file("chatgpt").unlink()
    jobs.cap_file().parent.mkdir(parents=True, exist_ok=True)
    jobs.cap_file().write_text('{"jobs": 3}')
    with pytest.raises(usage_guard.LineError):
        jobs.read_cap()

    def full(*args):
        raise OSError("full")

    monkeypatch.setattr(usage_guard, "_write", full)
    jobs.note(codex, now)
    assert "this start is not counted: full" in caplog.text


def test_the_vendor_test_waits_its_turn(codex, monkeypatch, capsys):
    monkeypatch.setattr(vendor_trial, "WAIT_S", 0.0)
    with one_login.take(codex, "a drive"):
        assert vendor_trial.main(["test", "codex", "--yes"]) == 3
    # Without an answer of that job, nothing says who pays; with one, wait.
    said = capsys.readouterr().err
    assert "wrote nothing down yet" in said
    assert codex.limits()  # keeps an answer
    with one_login.take(codex, "a drive"):
        assert vendor_trial.main(["test", "codex", "--yes"]) == 1
    assert "the login is in use" in capsys.readouterr().err
