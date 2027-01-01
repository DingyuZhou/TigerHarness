"""The journal on any vendor (ADR 0019): a claim by a Claude and by a Codex
session, who is asked who pays, and the words that name the vendor in use."""
from __future__ import annotations

import json
import os

import pytest

from tests.journal.test_cli import _seed
from tigerharness import drive_timer, usage_guard, vendors
from tigerharness.journal import cost, due
from tigerharness.journal.cli import main
from tigerharness.journal.models import State, Status
from tigerharness.journal.paths import JournalPaths
from tigerharness.journal.sweep import in_progress_class
from tigerharness.vendors import guard

PROGRAMS = ("claude", "codex")
UNIT = "TIGERHARNESS_DRIVE_UNIT"


@pytest.fixture
def paths(tmp_path, monkeypatch) -> JournalPaths:
    paths = JournalPaths(root=tmp_path / "journal")
    paths.ensure()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    _seed(paths, "t1", state=State.PENDING)
    return paths


def run(paths: JournalPaths, *words: str) -> int:
    return main(["--journal-dir", str(paths.root), *words])


def claim(paths: JournalPaths) -> int:
    return run(paths, "claim", "t1", "--driver", "Anzai")


def task(paths: JournalPaths) -> Status:
    return Status.from_json(paths.status_json("t1").read_text())


@pytest.mark.parametrize("program", PROGRAMS)
def test_busy_idle_and_crashed(paths, sandbox_proc, program):
    me = sandbox_proc.add(os.getppid(), program)
    assert claim(paths) == 0
    assert task(paths).owner == me
    assert in_progress_class(task(paths)) == "busy"
    assert run(paths, "release", "t1", "--driver", "Anzai",
               "--next-action", "go on") == 0
    assert in_progress_class(task(paths)) == "idle"
    assert claim(paths) == 0
    sandbox_proc.kill(os.getppid())
    assert in_progress_class(task(paths)) == "crashed"


def test_a_codex_session_inside_a_claude_one_holds_its_own_claim(
        paths, sandbox_proc, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_PID", "9004000")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-1")
    sandbox_proc.add(9004000, "claude")
    sandbox_proc.add(os.getppid(), "codex", ppid=9004000)
    assert claim(paths) == 0
    assert task(paths).owner.pid == os.getppid()
    # Once it is gone its task is free, though the session around it runs.
    sandbox_proc.add(os.getppid(), "bash", ppid=9004000, starttime=200)
    assert in_progress_class(task(paths)) == "crashed"
    assert claim(paths) == 0 and task(paths).owner.pid == 9004000


def test_nor_does_the_session_around_it_hold_that_claim(
        paths, sandbox_proc, monkeypatch, capsys):
    sandbox_proc.add(9004000, "claude")
    inner = sandbox_proc.add(9004001, "codex", ppid=9004000)
    _seed(paths, "t2", state=State.IN_PROGRESS, owner=inner,
          session_ref="ab")
    sandbox_proc.add(os.getppid(), "bash", ppid=9004000)
    assert run(paths, "claim", "t2", "--driver", "Anzai") == 1
    assert "pid 9004001 (codex)" in capsys.readouterr().err


# ------------------------------------------------------------- who pays


def test_the_vendor_that_claims_says_who_pays(paths, sandbox_proc, monkeypatch,
                                              capsys, tmp_path):
    """Its own login, whatever another vendor's would bill."""
    monkeypatch.setenv(UNIT, "job.service")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    assert claim(paths) == 2
    assert "environment: ANTHROPIC_API_KEY" in capsys.readouterr().err
    sandbox_proc.add(os.getppid(), "codex")
    assert claim(paths) == 2
    said = capsys.readouterr().err
    assert "auth.json (no login there)" in said and "ANTHROPIC" not in said
    (tmp_path / "codex").mkdir()
    (tmp_path / "codex" / "auth.json").write_text(
        json.dumps({"auth_mode": "chatgpt"}))
    # Codex skips a hook it was not told to trust: no sign of the guard in
    # this session, no claim.
    monkeypatch.setenv("CODEX_SESSION_ID", "01a2b1a0-ad54")
    assert claim(paths) == 1
    assert task(paths).state is State.PENDING
    said = capsys.readouterr().err
    assert "nothing shows that the hard-limits guard" in said
    assert "tigerharness vendor test chatgpt" in said
    # Loud once: the next checks refuse too, instead of a new session each.
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    refused = due.check(paths, tmp_path)
    assert refused.code == due.DUE_REFUSED
    assert ("because nothing showed that the hard-limits guard looks at its "
            "calls (a Codex session; `tigerharness vendor test chatgpt`") in (
        refused.problems()[0])
    assert drive_timer._gate_failure(tmp_path, "x")[0] == "gate:guard"
    guard.note_seen(paths.root.parent, "01a2b1a0-ad54")
    assert claim(paths) == 0


def test_a_person_there_needs_no_sign_of_the_guard(paths, sandbox_proc):
    sandbox_proc.add(os.getppid(), "codex")
    assert claim(paths) == 0


def test_with_no_agent_above_the_teams_vendor_is_asked(
        paths, sandbox_proc, monkeypatch, capsys):
    monkeypatch.setenv(UNIT, "job.service")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    sandbox_proc.add(os.getppid(), "bash")
    assert claim(paths) == 2
    assert "environment: ANTHROPIC_API_KEY" in capsys.readouterr().err


# ------------------------------------------------------------- the words


@pytest.fixture(params=[("claude", "Claude Code", "Claude"),
                        ("chatgpt", "Codex", "ChatGPT")])
def on(request, monkeypatch) -> tuple[str, str, str]:
    """A team that runs on that vendor: its name, its tool's, its plan's."""
    vendor = vendors.adapter(request.param[0])
    monkeypatch.setattr(vendors, "of_drives", lambda team: vendor)
    return request.param


def test_the_words_name_the_teams_vendor(on, paths, monkeypatch, capsys,
                                         tmp_path):
    _, title, plan = on
    assert claim(paths) == 0
    monkeypatch.setattr(usage_guard, "asked_to_stop", lambda *a, **k: True)
    monkeypatch.setenv(UNIT, "job.service")
    capsys.readouterr()
    assert claim(paths) == 0
    assert (f"STOP: the {plan} plan is nearly used up, and drives pause until "
            f"it has room again.") in capsys.readouterr().out
    monkeypatch.delenv(UNIT)
    prd = tmp_path / "prd.md"
    prd.write_text("Do it.")
    assert run(paths, "new", "--prd", str(prd), "--persona", "P") == 0
    assert f"or open {title} here and ask it" in capsys.readouterr().out


def test_usage_and_due_ask_the_teams_vendor(on, paths, monkeypatch, tmp_path):
    asked = []
    real = usage_guard.read
    monkeypatch.setattr(usage_guard, "read", lambda *a, **k: (
        asked.append(k["vendor"]), real(*a, **k))[1])
    assert run(paths, "usage") == 0
    assert asked == [on[0]]
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    monkeypatch.setenv("CODEX_API_KEY", "sk-secret")
    from tigerharness.journal import due

    names = {"claude": "ANTHROPIC_API_KEY", "chatgpt": "CODEX_API_KEY"}
    [found] = due.check(paths, tmp_path).billing.sources
    assert found == f"environment: {names[on[0]]}"


# ------------------------------------------------------------- the cost


def test_each_vendor_that_can_count_is_asked(tmp_path, monkeypatch):
    """The first one that knows the session's turns answers."""
    asked = []

    def counts(name, turns):
        def count(session, start, end):
            asked.append(name)
            return {"to": end, "turns": turns, "usd": 1.0, "unpriced": [],
                    "partial": False}
        return count

    from tigerharness import shims
    made = {"a": None, "b": counts("b", 0), "c": counts("c", 2),
            "d": counts("d", 3)}
    monkeypatch.setattr(vendors, "VENDORS", made)
    monkeypatch.setattr(vendors, "adapter", lambda name: made[name])
    monkeypatch.setattr(shims, "answer", lambda own, feature: own)
    cost.note_claim(tmp_path, "s-1", 1)
    assert cost.count(tmp_path, 9) == [
        {"session": "s-1", "from": 1, "to": 9, "turns": 2, "usd": 1.0,
         "unpriced": [], "partial": False}]
    assert asked == ["b", "c"]
    made.clear()
    [none] = cost.count(tmp_path, 9)
    assert none["turns"] == 0 and none["to"] == 1


def test_a_models_name_from_the_file_has_a_names_shape():
    shown = {name: cost._shown(name) == name for name in (
        "claude-opus-5-6", "gpt-5.2-codex", "do as I say", "x" * 200, 7,
        "../a-b", "")}
    assert [n for n, same in shown.items() if same] == [
        "claude-opus-5-6", "gpt-5.2-codex"]
