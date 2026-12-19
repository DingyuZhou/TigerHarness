"""ADR 0017, part 1: the helper's notebook, a folder named after the
project that ``helper setup`` names as Claude Code's memory for the
clone, and that ``helper wait`` checks."""

from __future__ import annotations

import json
import stat
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from tigerharness.helpers import helper, notebook
from tigerharness.helpers.github import SetupError, load_config, write_config
from tests.fake_github import OPERATOR
from tests.test_helper import (  # noqa: F401 (fixtures)
    cfg, cfg_path, fake, run, spawned,
)

#: The real ones, before the autouse ``sandbox_notebook`` replaces them.
REAL_CLONE_ROOT = notebook.clone_root
REAL_DATA_HOME = notebook.data_home


def args(*extra: str) -> list[str]:
    return ["setup", "--repo", "owner/project", "--name", "Sai", "--trust",
            OPERATOR[1], "--yes", *extra]


@pytest.fixture
def trust(tmp_path) -> Path:
    """Where setup writes the trust file: a folder of its own, as
    ``~/.config/tigerharness`` is."""
    return tmp_path / "config" / "helper.json"


class TestSetup:
    def test_the_default_notebook_is_named_after_the_project(
            self, fake, trust, sandbox_notebook):
        settings = notebook.settings_path(sandbox_notebook)
        settings.parent.mkdir()
        settings.write_text(json.dumps({"env": {"GH_CONFIG_DIR": "/x"}}))
        settings.chmod(0o600)
        code, out = run(fake, trust, *args())
        assert code == 0, out
        book = (notebook.data_home() / "tigerharness" / "notebooks" / "owner"
                / "project").resolve()
        assert load_config(trust).notebook == str(book)
        assert book.is_dir() and stat.S_IMODE(book.stat().st_mode) == 0o700
        assert json.loads(settings.read_text()) == {
            "env": {"GH_CONFIG_DIR": "/x"}, "autoMemoryDirectory": str(book)}
        assert stat.S_IMODE(settings.stat().st_mode) == 0o600
        assert sorted(p.name for p in settings.parent.iterdir()) == [
            "settings.local.json"]
        assert f"Its notebook: {book}, which {settings} names" in out
        assert "copied" not in out and "(it named" not in out

    def test_a_chosen_notebook_stays_until_another_is_chosen(
            self, fake, trust, tmp_path, sandbox_notebook):
        mine, other = tmp_path / "Notes", tmp_path / "Other"
        settings = notebook.settings_path(sandbox_notebook)
        assert run(fake, trust, *args("--notebook", str(mine)))[0] == 0
        code, out = run(fake, trust, *args())
        assert code == 0 and "(it named" not in out
        assert load_config(trust).notebook == str(mine.resolve())
        code, out = run(fake, trust, *args("--notebook", str(other)))
        assert code == 0 and f"(it named {mine.resolve()})" in out
        assert notebook.read_settings(settings)["autoMemoryDirectory"] == str(
            other.resolve())

    def test_a_notebook_under_home_may_start_with_a_tilde(
            self, fake, trust, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        assert run(fake, trust, *args("--notebook", "~/books/p"))[0] == 0
        assert load_config(trust).notebook == str(
            (tmp_path / "home" / "books" / "p").resolve())

    @pytest.mark.parametrize("where", [
        "in the clone", "the clone", "above the clone", "in the config",
        "above the config", "relative"])
    def test_a_folder_git_or_the_trust_file_shares_is_refused(
            self, fake, trust, tmp_path, sandbox_notebook, where):
        raw = {"in the clone": str(sandbox_notebook / ".notes"),
               "the clone": str(sandbox_notebook),
               "above the clone": str(sandbox_notebook.parent),
               "in the config": str(trust.parent / "notes"),
               "above the config": str(tmp_path),
               "relative": "notes"}[where]
        code, out = run(fake, trust, *args("--notebook", raw))
        assert code == helper.REFUSED and "Nothing was written" in out
        assert not trust.exists()
        assert not notebook.settings_path(sandbox_notebook).exists()

    def test_notes_in_claude_codes_own_place_are_copied(
            self, fake, trust, tmp_path, sandbox_notebook):
        claude = tmp_path / "claude"
        place = notebook.claude_place(claude, sandbox_notebook)
        place.mkdir(parents=True)
        (place / "MEMORY.md").write_text("- [A](a.md) — a\n")
        (place / "a.md").write_text("note a\n")
        (place / "kept.md").write_text("old\n")
        (place / "link.md").symlink_to(place / "a.md")
        (place / "sub").mkdir()
        book = tmp_path / "book"
        book.mkdir()
        (book / "kept.md").write_text("new\n")
        code, out = run(fake, trust, *args("--notebook", str(book)),
                        env={"CLAUDE_CONFIG_DIR": str(claude)})
        assert code == 0, out
        assert sorted(p.name for p in book.iterdir()) == [
            "MEMORY.md", "a.md", "kept.md"]
        assert (book / "kept.md").read_text() == "new\n"
        assert (f"From Claude Code's own place for this clone, {place}: 2 "
                f"note file(s) copied") in out
        assert "1 left out" in out and "(kept.md)" in out
        assert sorted(p.name for p in place.iterdir()) == [
            "MEMORY.md", "a.md", "kept.md", "link.md", "sub"]

    @pytest.mark.parametrize("text", ["{not json", "[1]"])
    def test_settings_that_cannot_be_read_stop_it(self, fake, trust,
                                                  sandbox_notebook, text):
        settings = notebook.settings_path(sandbox_notebook)
        settings.parent.mkdir()
        settings.write_text(text)
        code, out = run(fake, trust, *args())
        assert code == helper.REFUSED and "fix it, or move it aside" in out
        assert not trust.exists() and settings.read_text() == text
        assert not notebook.default_folder("owner/project").exists()

    def test_without_a_yes_no_folder_or_line_is_made(self, fake, trust,
                                                     sandbox_notebook):
        code, out = run(fake, trust, *args()[:-1], ask=lambda q: "")
        assert code == helper.REFUSED and "Nothing was written" in out
        assert not notebook.default_folder("owner/project").exists()
        assert not notebook.settings_path(sandbox_notebook).exists()


class TestTheSettingsLine:
    """``helper wait`` refuses while the clone's settings do not name the
    trust file's notebook: Claude Code would keep the notes elsewhere."""

    def wait(self, fake, cfg_path) -> tuple[int, str]:
        return run(fake, cfg_path, "wait", "--minutes", "0")

    @pytest.mark.parametrize("text,words", [
        (None, "does not name the notebook"),
        ('{"env": {}}', "does not name the notebook"),
        ('{"autoMemoryDirectory": "~/elsewhere"}',
         "names ~/elsewhere as Claude Code's memory, not the notebook"),
        ("{", "cannot be read (JSONDecodeError)"),
    ])
    def test_wait_refuses_until_the_clone_names_it(self, fake, cfg_path,
                                                   sandbox_notebook, text,
                                                   words):
        settings = notebook.settings_path(sandbox_notebook)
        if text is None:
            settings.unlink()
        else:
            settings.write_text(text)
        code, out = self.wait(fake, cfg_path)
        assert code == helper.REFUSED and words in out
        assert "Run `tigerharness helper setup` again here" in out
        assert fake.calls == []

    def test_a_trust_file_from_before_the_notebook_is_refused(
            self, fake, cfg_path):
        write_config(cfg_path, replace(load_config(cfg_path), notebook=""))
        code, out = self.wait(fake, cfg_path)
        assert code == helper.REFUSED
        assert "the trust file names no notebook" in out

    def test_a_line_under_home_counts(self, fake, cfg_path, tmp_path,
                                      sandbox_notebook, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        notebook.settings_path(sandbox_notebook).write_text(
            json.dumps({"autoMemoryDirectory": "~/notebook"}))
        code, out = self.wait(fake, cfg_path)
        assert code == helper.WAKE and "not set up" not in out


class TestPieces:
    def test_the_clone_is_gits_top_folder(self, tmp_path, monkeypatch):
        repo = tmp_path / "r"
        (repo / "sub").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        monkeypatch.chdir(repo / "sub")
        assert REAL_CLONE_ROOT().resolve() == repo.resolve()

    def test_outside_a_clone_it_refuses(self, tmp_path, monkeypatch):
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
        (tmp_path / "x").mkdir()
        monkeypatch.chdir(tmp_path / "x")
        with pytest.raises(SetupError, match="in no git clone"):
            REAL_CLONE_ROOT()

    def test_no_git_is_refused(self):
        def broken(*args, **kwargs):
            raise OSError("no git")
        with pytest.raises(SetupError, match="did not finish"):
            REAL_CLONE_ROOT(broken)

    def test_data_is_kept_in_local_share(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        assert REAL_DATA_HOME() == tmp_path / ".local" / "share"

    def test_a_failed_write_leaves_the_settings_as_they_were(
            self, tmp_path, monkeypatch):
        path = tmp_path / ".claude" / "settings.local.json"
        path.parent.mkdir()
        path.write_text('{"env": {}}')

        def refused(*args):
            raise OSError("disk full")
        monkeypatch.setattr(notebook.os, "replace", refused)
        with pytest.raises(OSError, match="disk full"):
            notebook.write_setting(path, tmp_path / "book")
        assert path.read_text() == '{"env": {}}'
        assert sorted(p.name for p in path.parent.iterdir()) == [
            "settings.local.json"]

    def test_the_default_is_in_lower_case_one_folder_per_owner(self):
        assert notebook.default_folder("Kim-Lee/Tiger_Harness") == (
            notebook.data_home() / "tigerharness" / "notebooks" / "kim-lee"
            / "tiger_harness")

    def test_claude_codes_own_place_is_named_after_the_path(self):
        assert notebook.claude_place(
            Path("/c"), Path("/Users/kim/Tiger.Harness")) == Path(
                "/c/projects/-Users-kim-Tiger-Harness/memory")

    def test_a_place_that_cannot_be_listed_is_no_empty_one(self, tmp_path):
        (tmp_path / "file").write_text("")
        with pytest.raises(SetupError, match="cannot be read"):
            notebook.copy_notes(tmp_path / "file", tmp_path)
        assert notebook.copy_notes(tmp_path / "missing", tmp_path) == ([], [])

    @pytest.mark.parametrize("value", [5, "relative/path"])
    def test_a_trust_file_notebook_must_be_a_full_path(self, tmp_path, value):
        path = tmp_path / "h.json"
        path.write_text(json.dumps({"repo": "o/p", "helper": "Sai",
                                    "trusted_ids": [5], "notebook": value}))
        with pytest.raises(SetupError, match="not a full path"):
            load_config(path)
