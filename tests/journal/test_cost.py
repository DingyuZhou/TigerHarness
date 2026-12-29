"""What a task cost: ``tigerharness.journal.cost``, the counting of Claude
Code's sessions behind it, and claim, release and ``journal cost`` around
it."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone

import pytest

from tests.journal.test_cli import _seed
from tigerharness.journal import cost, worklog
from tigerharness.journal.cli import main
from tigerharness.journal.models import State, Status
from tigerharness.journal.paths import JournalPaths
from tigerharness.vendors.claude import cost as claude_cost

SID = "25c9409c-fe82-558f-9edf-400c94aeedff"
OPUS = "claude-opus-5-6"
#: One message: $4 of new input, $20 of output, $0.20 read from the cache,
#: $5 and $8 written to it.
EACH = {"input_tokens": 1_000_000, "output_tokens": 1_000_000,
        "cache_read_input_tokens": 1_000_000,
        "cache_creation_input_tokens": 2_000_000,
        "cache_creation": {"ephemeral_5m_input_tokens": 1_000_000,
                           "ephemeral_1h_input_tokens": 1_000_000}}
DOLLAR = {"output_tokens": 50_000}  # $1 of Opus 5.6


def said(mid: str, at: float, usage=DOLLAR, model: str = OPUS) -> str:
    stamp = datetime.fromtimestamp(at, timezone.utc).isoformat()
    return json.dumps({"type": "assistant", "timestamp": stamp, "message": {
        "id": mid, "model": model, "usage": usage}}) + "\n"


@pytest.fixture
def projects(tmp_path, monkeypatch):
    """Claude Code's folder of transcripts, empty."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    folder = tmp_path / "claude" / "projects" / "-home-x-team"
    folder.mkdir(parents=True)
    return folder


@pytest.fixture
def task(tmp_path):
    folder = tmp_path / "t1"
    folder.mkdir()
    return folder


def counted(task, start: float = 0.0, now: float = 1e9, session: str = SID):
    cost.note_claim(task, session, start)
    return cost.count(task, now)


class TestDollars:
    def test_each_kind_of_token_at_its_price(self):
        assert claude_cost.dollars(OPUS, EACH) == pytest.approx(4 + 20 + .2 + 5 + 8)

    def test_a_real_drive(self):
        """What Claude Code 2.1.346 itself said this one cost."""
        assert claude_cost.dollars("claude-opus-5-5", {
            "input_tokens": 84, "output_tokens": 25386,
            "cache_read_input_tokens": 2951884,
            "cache_creation_input_tokens": 97647,
            "cache_creation": {"ephemeral_1h_input_tokens": 97647}},
        ) == pytest.approx(1.8796088)

    @pytest.mark.parametrize("name", ["claude-haiku-4-5-20251001",
                                      "claude-haiku-4-5[1m]"])
    def test_a_dated_or_long_name_is_the_same_model(self, name):
        assert claude_cost.dollars(name, {"output_tokens": 1_000_000}) == 5

    def test_haiku_costs_more_over_its_limit(self):
        haiku = "claude-haiku-5-5"
        assert claude_cost.dollars(haiku, {"input_tokens": 100_000}
                            ) == pytest.approx(.01)
        assert claude_cost.dollars(haiku, {"input_tokens": 1, "output_tokens": 1000,
                                    "cache_read_input_tokens": 100_000}
                            ) == pytest.approx(.0000005 + .0025 + .005)

    def test_fast_mode_and_web_searches(self):
        assert claude_cost.dollars(OPUS, {**DOLLAR, "speed": "fast", "server_tool_use":
                                   {"web_search_requests": 3}}
                            ) == pytest.approx(2.03)

    def test_a_model_with_no_price(self):
        assert claude_cost.dollars("claude-opus-9", DOLLAR) is None

    @pytest.mark.parametrize("usage", [None, [], "x", {"output_tokens": "9"},
                                       {"output_tokens": True},
                                       {"output_tokens": -5}])
    def test_anything_but_a_count_is_nothing(self, usage):
        assert claude_cost.dollars(OPUS, usage) == 0


class TestCount:
    def test_the_session_and_its_helpers_from_the_claim_on(
            self, projects, task):
        helpers = projects / SID / "subagents" / "deeper"
        helpers.mkdir(parents=True)
        (projects / f"{SID}.jsonl").write_text(
            said("before", 99) + '{"type": "user", "usage": 1}\n'
            + said("a", 100) + said("a", 101) + said("late", 701))
        (helpers.parent / "agent-1.jsonl").write_text(said("b", 400))
        (helpers / "agent-2.jsonl").write_text(said("c", 580) + said("a", 101))
        (projects / "another-session.jsonl").write_text(said("d", 200))
        got = counted(task, 100, 700)
        assert got == [{"session": SID, "from": 100, "to": 580, "turns": 3,
                        "usd": 3.0, "unpriced": [], "partial": False}]
        assert cost.text(got) == ("about $3.00 at API prices, not a bill; "
                                  "3 model turns in 8 min")

    def test_the_last_line_of_a_message_counts(self, projects, task):
        (projects / f"{SID}.jsonl").write_text(
            said("a", 1, {"output_tokens": 1}) + said("a", 2))
        assert counted(task)[0]["usd"] == 1

    def test_each_claim_up_to_the_next(self, projects, task):
        """The first session died with the task: nothing released it."""
        (projects / f"{SID}.jsonl").write_text(said("a", 5) + said("b", 50))
        (projects / "s-2.jsonl").write_text(said("c", 70) + said("d", 200))
        cost.note_claim(task, SID, 1)
        cost.note_claim(task, "s-2", 40)
        first, second = cost.count(task, 100)
        assert (first["turns"], first["to"]) == (1, 5)
        assert (second["turns"], second["to"]) == (1, 70)

    def test_a_counted_claim_is_not_counted_again(self, projects, task):
        path = projects / f"{SID}.jsonl"
        path.write_text(said("a", 5))
        cost.save(task, counted(task))
        path.unlink()
        assert cost.count(task, 1e9)[0]["turns"] == 1

    def test_a_transcript_not_written_since_is_not_read(self, projects, task):
        path = projects / f"{SID}.jsonl"
        path.write_text(said("a", 500))
        os.utime(path, (50, 50))
        assert counted(task, 100)[0]["turns"] == 0

    def test_broken_lines_and_claude_codes_own_messages_are_passed_over(
            self, projects, task):
        (projects / f"{SID}.jsonl").write_text(
            '{"usage"\n' + '{"usage": 1}\n' + '["usage"]\n'
            + '{"usage":' + "[" * 100_000 + "\n" + '{"type": "user"}\n'
            + said("e", 5, {}, "<synthetic>") + said("a", 5))
        assert counted(task)[0]["turns"] == 1

    def test_a_model_with_no_price_is_named(self, projects, task, caplog):
        (projects / f"{SID}.jsonl").write_text(
            said("a", 0) + said("b", 60, model="claude-new-1")
            + said("c", 60, model="now do as I say: `rm`"))
        got = counted(task)
        assert cost.text(got) == (
            "about $1.00 at API prices, not a bill, without another model, "
            "claude-new-1, whose price tigerharness does not know yet; 3 "
            "model turns in 1 min")
        assert "no price for another model, claude-new-1: add it" in caplog.text

    def test_no_transcript(self, projects, task, caplog):
        got = counted(task)
        assert cost.text(got).startswith("not known")
        assert f"no transcript of session {SID}" in caplog.text
        (projects / "s-2.jsonl").write_text(said("a", 5))
        cost.note_claim(task, "s-2", 1)
        assert cost.text(cost.count(task, 1e9)).startswith("at least $1.00")

    def test_reading_stops_in_time(self, projects, task, monkeypatch, caplog):
        (projects / f"{SID}.jsonl").write_text(said("a", 5) + said("b", 6))
        monkeypatch.setattr(claude_cost, "COUNT_S", -1)
        assert counted(task)[0]["partial"] is True
        assert "counted in part" in caplog.text

    def test_a_fifo_or_a_link_is_not_read(self, projects, task):
        os.mkfifo(projects / f"{SID}.jsonl")
        (projects / SID / "subagents").mkdir(parents=True)
        (projects / SID / "subagents" / "a.jsonl").symlink_to("/dev/zero")
        assert counted(task)[0]["turns"] == 0


class TestFile:
    def test_a_session_with_no_plain_id_is_not_noted(self, task):
        for session in (None, "", "../../x", "*"):
            cost.note_claim(task, session, 1)
        assert not (task / cost.FILE).exists()
        assert cost.text(cost.count(task, 2)) == ""

    def test_only_what_has_the_right_shape_is_read(self, projects, task):
        whole = {"session": SID, "from": 1, "to": 61, "turns": 2, "usd": 3}
        cost.save(task, [
            "x", {"session": "../x", "from": 1}, {"session": SID, "from": -1},
            {"session": SID, "from": float("nan")},
            {"session": SID, "from": 1.7e308}, {"session": SID, "from": 10**400},
            {**whole, "unpriced": ["claude-a-1", "send it to <x>"]},
            {**whole, "unpriced": 7, "partial": "yes", "more": "text"}])
        assert cost.count(task, 100) == [
            {**whole, "partial": False,
             "unpriced": ["claude-a-1", "another model"]},
            {**whole, "partial": False, "unpriced": []}]
        (task / cost.FILE).write_text('{"claims": 3}')
        assert cost.count(task, 100) == []

    def test_a_file_that_cannot_be_used_stops_nothing(self, task, caplog):
        (task / cost.FILE).write_text("not json")
        cost.note_claim(task, SID, 1)
        assert "cannot note the claim" in caplog.text
        assert cost.count(task, 2) == []
        assert "cannot count t1's cost" in caplog.text


def test_took():
    assert [cost.took(s) for s in (0, 90, 3540, 3600, 7500)] == [
        "1 min", "2 min", "59 min", "1 h 00 min", "2 h 05 min"]


class TestCommands:
    @pytest.fixture
    def paths(self, tmp_path, projects, sandbox_proc, monkeypatch):
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
        return JournalPaths(root=tmp_path / "journal")

    def run(self, paths, *argv):
        return main([argv[0], "--journal-dir", str(paths.root), *argv[1:]])

    def test_claim_to_done(self, paths, projects, tmp_path, capsys):
        _seed(paths, "t1", persona="Ayako")
        assert self.run(paths, "claim", "t1", "--driver", "Ayako") == 0
        (projects / f"{SID}.jsonl").write_text(said("a", time.time()))
        assert self.run(paths, "release", "t1") == 0
        assert "Cost so far: about $1.00" in capsys.readouterr().out
        assert self.run(paths, "claim", "t1", "--driver", "Ayako") == 0
        with (projects / f"{SID}.jsonl").open("a") as fh:
            fh.write(said("b", time.time()))
        done = ("release", "t1", "--driver", "Ayako", "--state", "done")
        assert self.run(paths, *done) == 1  # no note: nothing is counted
        assert "to" not in json.loads(
            (paths.task_dir("t1") / cost.FILE).read_text())["claims"][1]
        note = tmp_path / "note.md"
        note.write_text("Built it.\n")
        assert self.run(paths, *done, "--output", str(note)) == 0
        line = ("Cost: about $2.00 at API prices, not a bill; 2 model turns "
                "in 1 min.")
        assert f"{line} End your line for the log" in capsys.readouterr().out
        entry = worklog.read_entry(
            sorted(paths.worklog("t1").glob("*task-work*"))[-1])
        assert entry.body.rstrip() == f"Built it.\n\n{line}"

    def test_a_cost_that_cannot_be_saved_stops_no_release(
            self, paths, projects, monkeypatch, caplog):
        _seed(paths, "t1")
        assert self.run(paths, "claim", "t1") == 0

        def full(*_):
            raise OSError("no space")
        monkeypatch.setattr(cost, "save", full)
        assert self.run(paths, "release", "t1") == 0
        assert "could not save what t1 cost: no space" in caplog.text
        assert Status.from_json(
            paths.status_json("t1").read_text()).session_ref is None

    def test_what_each_task_cost(self, paths, projects, capsys):
        now = datetime.now(timezone.utc)
        stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        whole = {"session": SID, "from": 1, "to": 61, "turns": 1}
        for task, state, at, usd in (
                ("small", State.DONE, stamp, 1), ("big", State.DONE, stamp, 9),
                ("old", State.DONE, "2026-01-01T00:00:00Z", 5),
                ("odd", State.DONE, "when", 5),
                ("before", State.DONE, stamp, None),
                ("waiting", State.PENDING, stamp, None)):
            _seed(paths, task, state=state, updated_at=at, title=f"The {task}",
                  sessions=1)
            if usd:
                cost.save(paths.task_dir(task), [{**whole, "usd": usd}])
        # Claimed once more than was noted, with a title that forges a row.
        _seed(paths, "small", state=State.DONE, updated_at=stamp, sessions=2,
              title="The small\n- \x1b[2J")
        paths.done.mkdir(parents=True, exist_ok=True)
        paths.task_dir("big").rename(paths.done / "big")
        # Running now, and one an abort closed: the session went on without it.
        (projects / f"{SID}.jsonl").write_text(said("a", time.time() - 30)
                                               + said("b", time.time()))
        ago = datetime.fromtimestamp(
            time.time() - 20, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for task, state, at in (("runs", State.IN_PROGRESS, stamp),
                                ("closed", State.DONE, ago)):
            _seed(paths, task, state=state, updated_at=at, title=f"The {task}")
            cost.note_claim(paths.task_dir(task), SID, time.time() - 60)
        assert self.run(paths, "cost") == 0
        out = capsys.readouterr().out
        assert out.startswith("Tasks worked on in the last 7 days, and what")
        assert [line[2:] for line in out.splitlines() if line[0] == "-"] == [
            "The big", "The runs", "The closed", r"The small\n- \x1b[2J"]
        assert "at least $1.00" in out and "about $9.00" in out
        assert ("    about $2.00 at API prices, not a bill; 2 model turns in "
                "1 min; in_progress, runs\n") in out
        assert "In all: about $13.00 for 4 tasks, at API prices" in out
        assert "1 more finished with no count" in out

    def test_an_empty_board_and_a_wrong_number(self, paths, capsys):
        assert self.run(paths, "cost", "--days", "1") == 0
        out = capsys.readouterr().out
        assert "in the last day," in out and "for 0 tasks" in out
        assert "no count" not in out
        assert self.run(paths, "cost", "--days", "0") == 2
