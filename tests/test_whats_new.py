"""``tigerharness whats-new``: the list of what a team can switch on holds to
commands and pages that exist, and an update tells each thing once."""
from __future__ import annotations

import contextlib
import io
import json
import logging
import re
import shlex
from pathlib import Path

import pytest

from tests.test_docs_links import _anchors, _links
from tigerharness import __version__, cli, init, vendors, whats_new, work_hours
from tigerharness import systemd as sd
from tigerharness.journal import board
from tigerharness.journal.paths import JournalPaths
from tigerharness.vendors.claude import board_watch, worker

DOCS = Path(__file__).resolve().parents[1] / "docs"
IDS = [t.id for t in whats_new.THINGS]


@pytest.fixture
def team(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(init, "_command_prefix", lambda: "")
    team = tmp_path / "Sai"
    for folder in ("configs", "journal", ".claude/agents"):
        (team / folder).mkdir(parents=True)
    (team / "configs" / "personas.yaml").write_text(
        "personas:\n  - name: Ada\n")
    agent(team, "inherit")
    return team


def agent(team: Path, model: str) -> None:
    (team / ".claude" / "agents" / "Ada.md").write_text(
        f"---\nname: Ada\nmodel: {model}\n---\nHi.\n")


def unit(name: str, folder: Path) -> None:
    path = sd.default_unit_dir() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"[Service]\nWorkingDirectory={folder}\n")


def record(team: Path) -> dict:
    return json.loads((team / "journal" / whats_new.RECORD).read_text())


def note(team: Path) -> Path:
    return team / "journal" / whats_new.NOTE_FOLDER / whats_new.NOTE


# ------------------------------------------------------------- the list

def _help(words: list[str]) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), pytest.raises(SystemExit) as end:
        cli.main([*words, "--help"])
    assert end.value.code == 0
    return out.getvalue()


def _check_command(command: str) -> None:
    """*command* names a command there is, with options it takes."""
    program, *words = shlex.split(command)
    assert program == "tigerharness"
    said = _help(words[:2])
    assert f"usage: tigerharness {' '.join(words[:2])}" in said
    for option in (w for w in words if w.startswith("--")):
        assert option in said


@pytest.mark.parametrize("thing", whats_new.THINGS, ids=IDS)
def test_each_thing_names_a_command_and_a_page_that_exist(thing) -> None:
    _check_command(thing.command)
    page, _, anchor = thing.page.partition("#")
    text = (DOCS / page).read_text(encoding="utf-8")
    assert not anchor or anchor in _anchors(text)
    assert re.fullmatch(r"\d+\.\d+\.\d+", thing.since)
    assert ([int(n) for n in thing.since.split(".")]
            <= [int(n) for n in __version__.split("+")[0].split(".")[:3]])


def test_the_ids_are_the_lists_own() -> None:
    assert len(set(IDS)) == len(IDS)


def test_a_command_that_is_not_there_fails_the_check() -> None:
    with pytest.raises(AssertionError):
        _check_command("tigerharness worker instal")
    with pytest.raises(AssertionError):
        _check_command("tigerharness schedule add --whenever")


def test_the_upgrade_guides_table_has_every_thing() -> None:
    text = (DOCS / "upgrading.md").read_text(encoding="utf-8")
    part = text.split("\n## Switch on what is new\n")[1].split("\n## ")[0]
    rows = [r for r in part.splitlines() if r.startswith("| ")][1:]
    assert len(rows) == len(whats_new.THINGS)
    for thing, row in zip(whats_new.THINGS, rows, strict=True):
        assert _links(row) == [thing.page]
        command = " ".join(shlex.split(thing.command)[:3])
        assert f"`{command}`" in row
        assert ("After 0.8.0" in row) == (thing.since == "0.8.0")


def test_each_way_in_leads_to_the_list() -> None:
    text = (DOCS / "upgrading.md").read_text(encoding="utf-8")
    for part in text.split("\n## ")[1:]:
        if part.startswith("From 0."):
            if part.startswith("From 0.6"):  # its steps go on to Rolling back
                part = text.split("\n## From 0.6\n")[1]
            assert "(#switch-on-what-is-new)" in part


def test_the_note_is_the_board_watchs() -> None:
    assert ((whats_new.NOTE_FOLDER, whats_new.NOTE)
            == (board_watch.STATE_DIR, board_watch.NEWS_NOTE))


# ------------------------------------------------------------- the refresh

def refresh(team: Path, capsys) -> str:
    capsys.readouterr()
    assert cli.main(["init", "--refresh", "--team-dir", str(team)]) == 0
    return capsys.readouterr().out


def test_a_refresh_tells_what_is_new_once(team: Path, capsys) -> None:
    said = refresh(team, capsys)
    assert "tigerharness worker install" in said
    assert said.count("new since") == len(IDS)
    assert "Tell the Operator" in said and note(team).exists()
    assert record(team)["last"] == record(team)["told"] == sorted(IDS)
    note(team).unlink()
    again = refresh(team, capsys)
    assert "Nothing to do" in again and "new since" not in again
    assert not note(team).exists()


def test_a_later_update_tells_only_its_own(team: Path, capsys) -> None:
    (team / "journal" / whats_new.RECORD).write_text(json.dumps(
        {"told": [i for i in IDS if i != "hours"], "last": ["workers"]}))
    said = "\n".join(whats_new.tell(team))
    assert "journal hours" in said and "worker install" not in said
    assert cli.main(["whats-new", "--team-dir", str(team)]) == 0
    new, old = capsys.readouterr().out.split("Also there")
    assert "journal hours" in new and "worker install" in old


def test_what_the_team_has_is_never_offered(team: Path, capsys) -> None:
    unit(worker.unit_name(team), worker.new_dir(team))
    unit("claude-schedule-Sai.tidy.service", team)
    paths = JournalPaths(root=team / "journal")
    work_hours.write(paths, work_hours.Hours(work_hours.parse("22:00-07:00")))
    board.write_parallel(paths, 2)
    agent(team, "sonnet")
    (team / "configs" / "personas.yaml").write_text(
        "personas:\n  - name: Ada\n  - name: Bo\n    vendor: chatgpt\n")
    assert whats_new.tell(team) == []
    assert record(team) == {"told": sorted(IDS), "last": []}
    assert not note(team).exists()
    assert whats_new.main(["--team-dir", str(team)]) == 0
    assert capsys.readouterr().out == (
        f"On already: {', '.join(t.name for t in whats_new.THINGS)}.\n")


def test_one_task_at_a_time_is_not_several(team: Path, capsys) -> None:
    board.write_parallel(JournalPaths(root=team / "journal"), 1)
    assert "journal parallel 2" in "\n".join(whats_new.tell(team))
    assert whats_new.main(["--team-dir", str(team)]) == 0
    said = capsys.readouterr().out
    assert "journal parallel 2" in said and "On already" not in said


def test_what_no_chat_was_told_yet_stays_new(team: Path, capsys) -> None:
    """A refresh before the next chat opens must not take away what that
    chat was to say; once a chat took the note, only the newest is new."""
    paths = JournalPaths(root=team / "journal")
    (paths.root / work_hours.FILE).write_text("{oops")
    whats_new.tell(team)
    rest = sorted(i for i in IDS if i != "hours")
    assert record(team)["last"] == rest
    work_hours.write(paths, work_hours.Hours(work_hours.parse("22:00-07:00")))
    assert whats_new.tell(team) == []
    assert note(team).exists()
    assert record(team) == {"told": sorted(IDS), "last": rest}
    assert whats_new.main(["--team-dir", str(team)]) == 0
    assert "New with the last update" in capsys.readouterr().out

    # A chat took the note, and an update offers one thing more: only that.
    work_hours.write(paths, work_hours.Hours(()))
    (team / "journal" / whats_new.RECORD).write_text(json.dumps(
        {"told": rest, "last": rest}))
    note(team).unlink()
    assert "journal hours" in "\n".join(whats_new.tell(team))
    assert record(team)["last"] == ["hours"]


def test_an_update_with_nothing_to_offer_keeps_what_the_last_one_said(
        team: Path, capsys) -> None:
    """The chat took the note and has not run the command yet: a refresh in
    between that only finds a thing already on leaves it its list."""
    paths = JournalPaths(root=team / "journal")
    (paths.root / work_hours.FILE).write_text("{oops")
    whats_new.tell(team)
    assert board_watch.claim_news(paths.root) and not note(team).exists()
    work_hours.write(paths, work_hours.Hours(work_hours.parse("22:00-07:00")))
    assert whats_new.tell(team) == [] and not note(team).exists()
    assert record(team) == {"told": sorted(IDS),
                            "last": sorted(i for i in IDS if i != "hours")}
    assert whats_new.main(["--team-dir", str(team)]) == 0
    assert "New with the last update" in capsys.readouterr().out


def test_a_note_that_could_not_be_left_is_tried_again(
        team: Path, caplog) -> None:
    in_the_way = team / "journal" / whats_new.NOTE_FOLDER
    in_the_way.write_text("")
    assert "worker install" in "\n".join(whats_new.tell(team))
    assert "the next refresh may say it again" in caplog.text
    in_the_way.unlink()
    assert "worker install" in "\n".join(whats_new.tell(team))
    assert note(team).exists() and record(team)["last"] == sorted(IDS)
    assert whats_new.tell(team) == []


def test_a_team_whose_ai_has_no_workers_is_not_offered_them(
        team: Path) -> None:
    (team / "configs" / "personas.yaml").write_text(
        "default_vendor: chatgpt\npersonas:\n  - name: Ada\n")
    assert vendors.of_drives(team).workers is None
    assert "worker install" not in "\n".join(whats_new.tell(team))
    assert "workers" not in record(team)["told"]


def test_a_team_with_no_journal_yet_is_told_later(team: Path) -> None:
    (team / "journal").rmdir()
    assert whats_new.tell(team) == []
    assert not (team / "journal").exists()


def test_what_cannot_be_read_is_not_offered_and_said_in_the_log(
        team: Path, caplog) -> None:
    (team / "journal" / work_hours.FILE).write_text("{oops")
    (team / "configs" / "personas.yaml").write_text(
        "personas:\n  - name: Ada\n    vendor: nobody\n")
    said = "\n".join(whats_new.tell(team))
    assert "journal hours" not in said and "worker install" in said
    assert "hours" not in record(team)["told"]
    assert "cannot tell whether" in caplog.text


@pytest.mark.parametrize("body", ["{oops", "[]", '{"told": 3, "last": []}'])
def test_a_record_that_cannot_be_read_counts_as_none(
        team: Path, body: str, caplog) -> None:
    (team / "journal" / whats_new.RECORD).write_text(body)
    assert "worker install" in "\n".join(whats_new.tell(team))
    assert "counts as empty" in caplog.text
    assert record(team)["told"] == sorted(IDS)


def test_a_record_that_cannot_be_written_still_tells(
        team: Path, monkeypatch, caplog) -> None:
    def full(*a) -> None:
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(whats_new.usage_guard, "_replace_in", full)
    with caplog.at_level(logging.WARNING):
        assert "worker install" in "\n".join(whats_new.tell(team))
    assert "cannot be kept" in caplog.text


def test_a_link_for_the_watchs_folder_moves_no_write(
        team: Path, tmp_path: Path) -> None:
    (tmp_path / "away").mkdir()
    (team / "journal" / whats_new.NOTE_FOLDER).symlink_to(tmp_path / "away")
    assert whats_new.tell(team)
    assert list((tmp_path / "away").iterdir()) == []


# ------------------------------------------------------------- the command

def test_the_command_outside_a_team_says_where_to_go(
        tmp_path: Path, capsys) -> None:
    assert whats_new.main(["--team-dir", str(tmp_path)]) == 1
    assert "--team-dir" in capsys.readouterr().err


def test_the_command_with_nothing_for_the_team(
        team: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(whats_new, "THINGS", ())
    assert whats_new.main(["--team-dir", str(team)]) == 0
    assert "Nothing here" in capsys.readouterr().out
