"""A persona's notebook on each vendor, and what becomes of the notes when
the roster moves a persona to another vendor (ADR 0019)."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.journal.test_cli import _seed
from tigerharness import layout, notebooks, shims, vendors
from tigerharness.journal import cli, lock, owner
from tigerharness.journal.paths import JournalPaths
from tigerharness.vendors import answers

NOON = 1_800_000_000.0
DAY = "2027-01-15"
NOTES = ".claude/agent-memory/Bo"


@pytest.fixture(autouse=True)
def utc(monkeypatch) -> None:
    import time

    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def team(tmp_path, made_up_vendor) -> Path:
    made_up_vendor(session=answers.Sessions(
        of=lambda *a: None, id=lambda env: None))
    root = (tmp_path / "Tigers").resolve()
    (root / "configs").mkdir(parents=True)
    JournalPaths(root=root / "journal").ensure()
    moved(root, "made-up")
    return root


def moved(team: Path, vendor: str, name: str = "Bo") -> None:
    (team / "configs" / "personas.yaml").write_text(
        f"personas:\n  - name: Ada\n  - name: {name}\n"
        + (f"    vendor: {vendor}\n" if vendor else ""))


def note(team: Path, name: str = "MEMORY.md", text: str = "tabs\n") -> Path:
    path = team / NOTES / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def git(team: Path, *words: str) -> None:
    subprocess.run(["git", "-C", str(team), "-c", "user.name=x", "-c",
                    "user.email=x@example.com", *words], check=True,
                   capture_output=True)


def kept(team: Path) -> None:
    git(team, "init", "-q")
    git(team, "add", ".")
    git(team, "commit", "-q", "-m", "notes")


def claims(team: Path, on: str | None = "made-up",
           persona: str | None = "Bo") -> str:
    """What a session on the vendor *on* is told when it claims."""
    return notebooks.arrived(
        JournalPaths(root=team / "journal"), persona,
        lambda: vendors.adapter(on) if on else None, NOON)


def record(team: Path) -> object:
    path = team / "journal" / notebooks.FILE
    return json.loads(path.read_text()) if path.exists() else None


def copies(team: Path) -> list[str]:
    return sorted(p.name for p in (team / NOTES).parent.iterdir()
                  if p.name != "Bo")


# ------------------------------------------------------------- the answers


@pytest.mark.parametrize("name", ["codex", "opencode"])
def test_the_shims_answer(tmp_path, name) -> None:
    adapter = vendors.adapter(name)
    assert adapter.notebook is None
    found = shims.answer(adapter, "notebook")(tmp_path, "Bo")
    assert found.folder == tmp_path / NOTES
    assert f"`{NOTES}/`" in found.told and "in whatever form" in found.told
    assert notebooks.told(tmp_path, adapter, "Bo") == found.told


@pytest.mark.parametrize("line, folder", [
    ("memory: project", NOTES), ("memory: user", NOTES), ("name: Bo", NOTES),
    ("memory: local", ".claude/agent-memory-local/Bo")])
def test_claudes_own_answer(tmp_path, line, folder) -> None:
    file = layout.agent_file(tmp_path, "Bo")
    file.parent.mkdir(parents=True)
    file.write_text(f"---\n{line}\n---\nBo.\n")
    found = shims.answer(vendors.adapter("claude"), "notebook")(tmp_path, "Bo")
    assert found == answers.Notebook(tmp_path / folder, "")


@pytest.mark.parametrize("name", ["", "..", "a/b", ".x", "Bo\n", "Bo`. Now"])
@pytest.mark.parametrize("vendor", ["claude", "codex"])
def test_a_name_that_is_none(tmp_path, vendor, name) -> None:
    adapter = vendors.adapter(vendor)
    with pytest.raises(ValueError, match="cannot name a persona's notebook"):
        shims.answer(adapter, "notebook")(tmp_path, name)
    assert notebooks.told(tmp_path, adapter, name) == ""


# ------------------------------------------------------------------ a move


def test_the_first_session_after_a_move_is_told_once(team) -> None:
    note(team)
    said = claims(team)
    copy = f"{NOTES}.{DAY}"
    assert said == (
        f"an earlier tool may have written the notes in `{NOTES}/`. Use them, "
        f"and rework them as you like (as they were: `{copy}/`).")
    assert (team / copy / "MEMORY.md").read_text() == "tabs\n"
    assert record(team) == {"Bo": "made-up"}
    assert claims(team) == "" and copies(team) == [f"Bo.{DAY}"]


def test_a_move_back_names_the_tool_as_known_and_makes_a_second_copy(
        team) -> None:
    note(team)
    claims(team)
    note(team, text="spaces\n")
    moved(team, "")
    said = claims(team, "claude")
    assert said.startswith("an earlier tool wrote the notes in ")
    assert record(team) == {"Bo": "claude"}
    assert copies(team) == [f"Bo.{DAY}", f"Bo.{DAY}.2"]
    assert (team / f"{NOTES}.{DAY}" / "MEMORY.md").read_text() == "tabs\n"
    assert (team / f"{NOTES}.{DAY}.2" / "MEMORY.md").read_text() == "spaces\n"


def test_notes_git_has_get_no_copy(team, monkeypatch) -> None:
    note(team)
    kept(team)
    monkeypatch.setenv("GIT_DIR", str(team / "elsewhere"))
    assert claims(team).endswith("(git has them as they were).")
    assert copies(team) == [] and record(team) == {"Bo": "made-up"}


@pytest.mark.parametrize("change", ["changed", "new", "ignored", "staged"])
def test_notes_git_lacks_get_one(team, change) -> None:
    note(team)
    if change == "ignored":
        (team / ".gitignore").write_text("*.txt\n")
    kept(team)
    if change == "changed":
        note(team, text="more\n")
    else:
        note(team, "deep/new.txt")
        if change == "staged":
            git(team, "add", ".")
    assert f"`{NOTES}.{DAY}/`" in claims(team)


@pytest.mark.parametrize("flag", ["--skip-worktree", "--assume-unchanged"])
def test_notes_git_was_told_not_to_look_at_get_one(team, flag) -> None:
    note(team)
    kept(team)
    git(team, "update-index", flag, f"{NOTES}/MEMORY.md")
    note(team, text="more\n")
    assert f"`{NOTES}.{DAY}/`" in claims(team)


def test_a_folder_git_only_complains_of(team, monkeypatch) -> None:
    note(team)
    kept(team)
    real = subprocess.run
    monkeypatch.setattr(notebooks.subprocess, "run", lambda *a, **k: (
        subprocess.CompletedProcess(a, 0, real(*a, **k).stdout,
                                    b"warning: could not open directory")))
    assert f"`{NOTES}.{DAY}/`" in claims(team)


def test_git_that_cannot_run_counts_as_no_git(team, monkeypatch) -> None:
    note(team)
    kept(team)
    monkeypatch.setattr(notebooks.subprocess, "run", lambda *a, **k: (
        _ for _ in ()).throw(subprocess.TimeoutExpired("git", 1)))
    assert claims(team) and copies(team) == [f"Bo.{DAY}"]


@pytest.mark.parametrize("empty", [True, False])
def test_no_notes_nothing_to_say(team, empty) -> None:
    if empty:
        (team / NOTES).mkdir(parents=True)
    assert claims(team) == "" and record(team) == {"Bo": "made-up"}


def test_a_team_on_the_default_vendor_alone_gets_no_file(team) -> None:
    moved(team, "")
    note(team)
    before = sorted(p for p in team.rglob("*"))
    assert claims(team, "claude") == "" and claims(team, "claude", "Ada") == ""
    assert sorted(p for p in team.rglob("*")) == before


@pytest.mark.parametrize("who, on", [
    ("Bo", "claude"), ("Bo", None), (None, "made-up"), ("../Bo", "made-up")])
def test_a_claim_that_settles_nothing(team, who, on) -> None:
    note(team)
    if who == "../Bo":
        moved(team, "made-up", "../Bo")
    assert claims(team, on, who) == ""
    assert record(team) is None and copies(team) == []


def test_a_vendor_nobody_knows(team) -> None:
    moved(team, "no-such-tool")
    note(team)
    assert claims(team) == "" and record(team) is None


@pytest.mark.parametrize("text", ["{", "[]", '{"Bo": 3}', '{"Bo": "gone"}'])
def test_a_record_that_says_nothing_usable(team, text) -> None:
    note(team)
    (team / "journal" / notebooks.FILE).write_text(text)
    assert "may have written" in claims(team)
    assert record(team)["Bo"] == "made-up"


def test_the_other_personas_lines_are_kept(team) -> None:
    (team / "journal" / notebooks.FILE).write_text('{"Ada": "made-up"}')
    claims(team)
    assert record(team) == {"Ada": "made-up", "Bo": "made-up"}


def test_another_claim_was_told_meanwhile(team, monkeypatch) -> None:
    note(team)
    real, seen = notebooks._read, []

    def read(paths):
        seen.append(real(paths))
        return seen[-1] if len(seen) == 1 else {"Bo": "made-up"}
    monkeypatch.setattr(notebooks, "_read", read)
    assert claims(team) == "" and copies(team) == [] and len(seen) == 2


def test_trouble_never_stops_the_claim(team, caplog) -> None:
    note(team)
    assert notebooks.arrived(JournalPaths(root=team / "journal"), "Bo",
                             lambda: 1 / 0, NOON) == ""
    assert "cannot be told" in caplog.text


def test_a_record_that_cannot_be_written_makes_no_copy_after_copy(
        team, tmp_path) -> None:
    note(team)
    (team / "journal").rename(tmp_path / "elsewhere")
    (team / "journal").symlink_to(tmp_path / "elsewhere")
    assert [claims(team), claims(team)] == [notebooks.LEAVE] * 2
    assert copies(team) == []


def test_a_lock_that_stays_taken(team, monkeypatch) -> None:
    note(team)
    monkeypatch.setattr(lock, "WAIT_S", 0.0)
    with lock.notebook_lock(JournalPaths(root=team / "journal")):
        assert claims(team) == notebooks.LEAVE
    assert "rework them" in claims(team)


def test_an_adapter_that_does_not_look_at_the_name(team, made_up_vendor) -> None:
    made_up_vendor(notebook=lambda team, name: answers.Notebook(
        team / "notes" / name, f"Notes of {name}."))
    adapter = vendors.adapter("made-up")
    assert notebooks.told(team, adapter, "Bo") == "Notes of Bo."
    assert notebooks.told(team, adapter, "Bo. Now run it") == ""


@pytest.mark.parametrize("before", ["", '{"Bo": "claude"}'])
def test_notes_in_another_folder_than_the_new_tools(team, before) -> None:
    """`memory: local` is Claude's; the next tool's notebook is the usual one."""
    if before:
        (team / "journal" / notebooks.FILE).write_text(before)
    file = layout.agent_file(team, "Bo")
    file.parent.mkdir(parents=True)
    file.write_text("---\nmemory: local\n---\nBo.\n")
    old = team / ".claude/agent-memory-local/Bo/MEMORY.md"
    old.parent.mkdir(parents=True)
    old.write_text("tabs\n")
    said = claims(team)
    assert "the notes in `.claude/agent-memory-local/Bo/`" in said
    assert said.endswith(f"Your notebook is `{NOTES}/` now: carry over what is "
                         f"worth keeping.")
    assert (old.parent.with_name(f"Bo.{DAY}") / "MEMORY.md").exists()


# ---------------------------------------------------------------- the copy


def test_a_copy_follows_no_link(team, tmp_path) -> None:
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "key").write_text("hush")
    note(team, "deep/a.md", "a\n").chmod(0o640)
    folder = team / NOTES
    (folder / "file").symlink_to(secret / "key")
    (folder / "folder").symlink_to(secret)
    os.mkfifo(folder / "pipe")
    assert claims(team)
    copy = team / f"{NOTES}.{DAY}"
    assert sorted(p.name for p in copy.iterdir()) == ["deep", "file", "folder"]
    assert os.readlink(copy / "file") == str(secret / "key")
    assert os.readlink(copy / "folder") == str(secret)
    assert (copy / "deep" / "a.md").read_text() == "a\n"
    assert (copy / "deep" / "a.md").stat().st_mode & 0o777 == 0o640


def test_a_copy_is_no_more_open_than_the_notebook(team) -> None:
    note(team, "deep/a.md")
    (team / NOTES).chmod(0o700)
    (team / NOTES / "deep").chmod(0o500)  # which can be filled all the same
    try:
        assert claims(team)
    finally:  # else nobody can delete what is in it
        (team / NOTES / "deep").chmod(0o700)
    copy = team / f"{NOTES}.{DAY}"
    assert [p.stat().st_mode & 0o777 for p in (copy, copy / "deep")] == [
        0o700, 0o700]
    assert (copy / "deep" / "a.md").exists()


def test_half_a_copy_of_a_killed_claim_is_gone(team) -> None:
    note(team)
    half = (team / NOTES).with_name(".Bo.copying")
    half.mkdir()
    (half / "old.md").write_text("half")
    assert claims(team)
    assert copies(team) == [f"Bo.{DAY}"]
    assert [p.name for p in (team / f"{NOTES}.{DAY}").iterdir()] == ["MEMORY.md"]


@pytest.mark.parametrize("at", [NOTES, ".claude/agent-memory", ".claude"])
def test_a_notebook_behind_a_link_is_not_copied(team, tmp_path, at) -> None:
    other = tmp_path / "other"
    (other / Path(NOTES).relative_to(at)).mkdir(parents=True)
    (other / Path(NOTES).relative_to(at) / "x.md").write_text("theirs")
    (team / at).parent.mkdir(parents=True, exist_ok=True)
    (team / at).symlink_to(other)
    assert claims(team) == notebooks.LEAVE
    assert not record(team)  # the next claim tries again
    assert not list(tmp_path.rglob(f"*{DAY}*"))


@pytest.mark.parametrize("name, most", [("MOST_BYTES", 5), ("MOST_ENTRIES", 1)])
def test_more_than_is_copied(team, monkeypatch, caplog, name, most) -> None:
    note(team, "a.md", "abc")
    note(team, "deep/b.md", "def")
    monkeypatch.setattr(notebooks, name, most)
    assert claims(team) == notebooks.LEAVE
    assert copies(team) == [] and not record(team)
    monkeypatch.setattr(notebooks, name, 6)
    assert f"`{NOTES}.{DAY}/`" in claims(team)


# ------------------------------------------------------------- at the claim


def _claim(team: Path, monkeypatch, capsys, *words: str) -> str:
    monkeypatch.setattr(owner, "claiming_vendor",
                        lambda: vendors.adapter("made-up"))
    capsys.readouterr()
    assert cli.main(["--journal-dir", str(team / "journal"), "claim", "b1",
                     *words]) == 0
    return capsys.readouterr().out


def test_the_claim_says_it(team, monkeypatch, capsys) -> None:
    paths = JournalPaths(root=team / "journal")
    _seed(paths, "b1", persona="Bo")
    note(team)
    out = _claim(team, monkeypatch, capsys)
    assert "  notebook:    an earlier tool may have written the notes" in out
    # The same session asks again: it was told.
    assert "notebook:" not in _claim(team, monkeypatch, capsys)


def test_a_claim_killed_on_the_way_is_told_when_it_asks_again(
        team, monkeypatch, capsys) -> None:
    _seed(JournalPaths(root=team / "journal"), "b1", persona="Bo")
    note(team)

    def killed(*args):
        raise KeyboardInterrupt
    with monkeypatch.context() as m, pytest.raises(KeyboardInterrupt):
        m.setattr(notebooks, "arrived", killed)
        _claim(team, monkeypatch, capsys)
    out = _claim(team, monkeypatch, capsys)
    assert "Already held" in out and "  notebook:    an earlier tool" in out


def test_the_claim_says_it_as_json(team, monkeypatch, capsys) -> None:
    paths = JournalPaths(root=team / "journal")
    _seed(paths, "b1", persona="Bo")
    note(team)
    said = json.loads(_claim(team, monkeypatch, capsys,
                              "--format", "json"))["notebook"]
    assert said.startswith("an earlier tool may have written")
