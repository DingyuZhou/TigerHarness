"""The drive's check on agent calls (drive-box A1; attack rounds 1 and 2).

The check runs through the drive's real settings in test_guard_check.py;
here its reader meets the shapes a planted definition can take."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest

from tigerharness import agent_check as ac

ALLOWED = ("worktree",)
EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "tigers"


@pytest.mark.parametrize("text, trouble", [
    ("---\nname: a\ndescription: b\n---\nBody.\n", None),
    ("---\nname: a\nisolation: worktree\n---\n", None),
    ("---\nname: a\n  isolation: worktree  \n---\n", None),
    ("---\nname: a\nisolation: remote\n---\n", "isolation: remote"),
    ("---\nname: a\nisolation:remote\n---\n", "isolation:remote"),
    ('---\nname: a\nisolation: "worktree"\n---\n', 'isolation: "worktree"'),
    ("---\nname: a\nIsolation: remote\n---\n", "Isolation: remote"),
    ("---\nname: a\nx: {isolation: remote}\n---\n", "x: {isolation: remote}"),
    ("---\nname: a\nb: &b\n  isolation: remote\n<<: *b\n---\n",
     "isolation: remote"),
    ("---\nname: a\n? isolation\n: remote\n---\n", "? isolation"),
    ("---\nname: a\n---\nThe body says isolation too.\n", "The body says isolation too."),
    ("isolation: remote\n", "isolation: remote"),
    ("﻿---\nisolation: remote\n---\n", "isolation: remote"),
])
def test_a_definition_naming_an_isolation(text: str, trouble) -> None:
    why = ac.definition_trouble(text, ALLOWED)
    if trouble is None:
        assert why is None
    else:
        assert why == f"it names an isolation: {trouble!r}"


@pytest.mark.parametrize("text, bad", [
    # A YAML escape spells the key without the word.
    ('---\nname: a\n"isol\\u0061tion": remote\n---\n', True),
    ('---\nname: a\n"isol\\x61tion": remote\n---\n', True),
    # A line with blanks before --- does not end the front matter here.
    ('---\nname: a\n ---\n"isol\\x61tion": remote\n---\n', True),
    # No front matter: the whole file counts.
    ('\nname: a\n"isol\\x61tion": remote\n', True),
    # In the body, past the front matter, a backslash is prose.
    ("---\nname: a\n---\nC:\\Users\\x\n", False),
    ("---\nname: a\n", False),
])
def test_a_backslash_in_the_front_matter_is_refused(text: str, bad: bool) -> None:
    why = ac.definition_trouble(text, ALLOWED)
    assert (why is not None and why.startswith(
        "its front matter has a backslash: ")) is bad


def test_the_front_matter_ends_at_the_first_closing_line() -> None:
    assert ac.front_matter("---\na\n---  \nb\n---\n") == ["a"]
    assert ac.front_matter("---\na\n") == ["a"]
    assert ac.front_matter("") is None
    assert ac.front_matter("a\n---\n") is None


def test_the_teams_own_persona_files_pass() -> None:
    """The check refuses every agent call while one definition fails it:
    the persona files tigerharness ships must pass."""
    folder = EXAMPLES / ".claude" / "agents"
    assert len(list(folder.glob("*.md"))) >= 2
    assert ac.planted([folder], ALLOWED) is None


def test_every_folder_a_session_may_load_from_is_read(tmp_path: Path) -> None:
    project, home = tmp_path / "a" / "Team", tmp_path / "h"
    cwd = project / "wt"
    folders = ac.agent_folders(project, cwd, home)
    assert folders[0] == project / ".claude" / "agents"
    assert cwd / ".claude" / "agents" in folders
    assert tmp_path / ".claude" / "agents" in folders
    assert folders[-1] == home / ".claude" / "agents"
    assert len(folders) == len(set(folders))


def _agents(tmp_path: Path) -> Path:
    folder = tmp_path / ".claude" / "agents"
    folder.mkdir(parents=True)
    return folder


def test_what_cannot_be_read_is_refused(tmp_path: Path, monkeypatch) -> None:
    folder = _agents(tmp_path)
    (folder / "notes.txt").write_text("isolation: remote\n")  # not a definition
    assert ac.planted([folder, tmp_path / "gone"], ALLOWED) is None
    big = folder / "big.md"
    big.write_text("x" * (ac.FILE_MAX + 1))
    assert ac.planted([folder], ALLOWED) == (
        f"{str(big)!r}: bigger than {ac.FILE_MAX} bytes")
    big.write_bytes(b"---\n\xff\xfe\n---\n")
    assert ac.planted([folder], ALLOWED) == (
        f"{str(big)!r}: cannot be read (UnicodeDecodeError)")
    big.unlink()
    (folder / "dangling.md").symlink_to(tmp_path / "nowhere.md")
    assert ac.planted([folder], ALLOWED) == (
        f"{str(folder / 'dangling.md')!r}: cannot be read (FileNotFoundError)")


def test_too_many_definitions_are_refused(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(ac, "FILES_MAX", 3)
    folder = _agents(tmp_path)
    for n in range(4):
        (folder / f"a{n}.md").write_text("---\nname: a\n---\n")
    assert ac.planted([folder], ALLOWED) == (
        f"{str(folder)!r}: more than 3 definitions to read")


def test_a_folder_that_links_back_is_read_to_a_limit(tmp_path: Path) -> None:
    """Followed symlinked folders can loop, and two loops grow by powers of
    two: the walk stops at the limit and refuses, never hangs."""
    folder = _agents(tmp_path)
    (folder / "a").symlink_to(folder)
    (folder / "b").symlink_to(folder)
    assert ac.planted([folder], ALLOWED) == (
        f"{str(folder)!r}: more than {ac.FILES_MAX} folders to read")


def test_a_definition_in_a_linked_folder_is_read(tmp_path: Path) -> None:
    folder = _agents(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "x.md").write_text("---\nisolation: remote\n---\n")
    (folder / "linked").symlink_to(elsewhere)
    assert "it names an isolation" in ac.planted([folder], ALLOWED)


def _main(call: object, tmp_path: Path, monkeypatch,
          project: str | None = None) -> tuple[int, str]:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    if project is None:
        monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    else:
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", project)
    err = io.StringIO()
    raw = call if isinstance(call, str) else json.dumps(call)
    return ac.main(list(ALLOWED), io.StringIO(raw), err), err.getvalue()


def test_main_reads_the_call_and_the_definitions(tmp_path: Path,
                                                 monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert _main({"tool_input": {}}, tmp_path, monkeypatch) == (0, "")
    assert _main({"tool_input": {"isolation": "remote"}}, tmp_path,
                 monkeypatch)[0] == 2
    assert _main("{", tmp_path, monkeypatch) == (
        2, "refused: the call could not be read (drive-box A1)\n")
    # No cwd in the call: the check's own folder.
    (_agents(tmp_path) / "x.md").write_text("isolation: remote\n")
    code, err = _main({"tool_input": {}}, tmp_path, monkeypatch)
    assert code == 2 and "x.md" in err
    # The project folder Claude Code names is read too.
    other = tmp_path / "elsewhere"
    other.mkdir()
    (tmp_path / ".claude" / "agents" / "x.md").unlink()
    (_agents(other) / "y.md").write_text("isolation: remote\n")
    assert _main({"tool_input": {}, "cwd": str(tmp_path / "home")}, tmp_path,
                 monkeypatch) == (0, "")
    code, err = _main({"tool_input": {}, "cwd": str(tmp_path / "home")},
                      tmp_path, monkeypatch, project=str(other))
    assert code == 2 and "y.md" in err


def test_main_reads_its_own_arguments_by_default(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("sys.argv", ["agent_check.py", "worktree"])
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(
        {"tool_input": {"isolation": "worktree"}, "cwd": str(tmp_path)})))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    assert ac.main() == 0
    assert os.getcwd()  # untouched
