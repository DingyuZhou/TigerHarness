"""Tests for ADR 0018, sections 1, 2 and 6: a folder for each project, how
a command finds it from the clone it runs in, and what ``helper setup``
checks and writes there.

They run real git in a temporary clone, and :mod:`tests.fake_github`: on a
Mac too.
"""
from __future__ import annotations

import io
import json
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from tigerharness.helpers import helper, lead, notebook, project
from tigerharness.helpers.github import (
    Config, SetupError, is_branch, load_config, write_config,
)
from tests.fake_github import HELPER, OPERATOR, STRANGER, TOKEN, FakeGitHub


#: The real one, before the suite's sandbox replaces it in every test.
CONFIG_ROOT = project.config_root


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c",
         "init.defaultBranch=main", *args], cwd=repo, check=True,
        capture_output=True, text=True).stdout


@pytest.fixture
def fake():
    fake = FakeGitHub()
    server = fake.start()
    yield fake
    server.shutdown()
    server.server_close()


@pytest.fixture
def clone(tmp_path, monkeypatch) -> Path:
    """A clone of owner/project, its ``upstream`` remote naming it, that
    the commands run in, from an installed (not editable) tigerharness."""
    repo = tmp_path / "clone"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "remote", "add", "upstream",
        "https://github.com/Owner/Project.git")
    monkeypatch.setattr(notebook, "clone_root", lambda run=None: repo)
    monkeypatch.setattr(project, "editable", lambda: False)
    monkeypatch.chdir(repo)
    return repo


def main(fake, *argv, ask=None) -> tuple[int, str]:
    out = io.StringIO()
    kw = {} if ask is None else {"ask": ask}
    code = helper.main(list(argv), env={}, out=out, api=fake.url,
                       token=lambda: TOKEN, **kw)
    return code, out.getvalue()


SETUP = ("setup", "--repo", "owner/project", "--name", "Sai", "--trust",
         OPERATOR[1], "--yes")


def folder(root: Path) -> Path:
    return root / "projects" / "owner" / "project"


class TestFolder:
    def test_one_folder_per_project_in_lower_case(self, tmp_path):
        assert project.folder("Owner/Pro.ject", tmp_path) == \
            tmp_path / "projects" / "owner" / "pro.ject"
        assert project.folder("a-b/c", tmp_path) != \
            project.folder("a/b-c", tmp_path)

    def test_the_root_is_in_the_home_folder(self, monkeypatch, tmp_path):
        monkeypatch.setenv("HOME", str(tmp_path))
        assert CONFIG_ROOT() == tmp_path / ".config" / "tigerharness"

    @pytest.mark.parametrize("url,repo", [
        ("https://github.com/o/r.git", "o/r"),
        ("https://github.com/o/r", "o/r"),
        ("https://github.com/o/r/", "o/r"),
        ("git@github.com:o/r.git", "o/r"),
        ("ssh://git@github.com/o/r.git\n", "o/r"),
        ("/some/folder", "some/folder"),
        ("nothing", ""),
        ("https://github.com/o/..", ""),
    ])
    def test_a_remote_names_its_project(self, url, repo):
        assert project.remote_repo(url) == repo

    @pytest.mark.parametrize("name,ok", [
        ("develop", True), ("release/1.2", True), ("main", True),
        ("", False), ("-x", False), ("a..b", False), ("a/", False),
        ("x.lock", False), ("a b", False), ("a//b", False), (".x", False),
    ])
    def test_a_base_is_a_plain_branch_name(self, name, ok):
        assert is_branch(name) is ok

    def test_editable_is_read_from_the_install(self, monkeypatch):
        class Dist:
            def __init__(self, text):
                self.text = text

            def read_text(self, name):
                assert name == "direct_url.json"
                return self.text

        for text, editable in (
                ('{"dir_info": {"editable": true}}', True),
                ('{"dir_info": {}}', False), (None, False), ("{", False),
                ('["x"]', False)):
            monkeypatch.setattr(project.importlib.metadata, "distribution",
                                lambda name, t=text: Dist(t))
            assert project.editable() is editable

        def missing(name):
            raise project.importlib.metadata.PackageNotFoundError(name)
        monkeypatch.setattr(project.importlib.metadata, "distribution",
                            missing)
        assert project.editable() is False


class TestFinding:
    """Section 2, item 2: --config, else the clone's line, else the old
    place for a clone of its project only."""

    def test_the_clone_line_names_the_folder(self, clone,
                                             sandbox_config_root):
        git(clone, "config", "--local", project.PROJECT_KEY, "owner/project")
        assert project.trust_file(clone) == \
            folder(sandbox_config_root) / "helper.json"

    def test_a_global_line_names_no_project(self, clone, tmp_path,
                                            monkeypatch):
        home = tmp_path / "home"
        home.mkdir()
        (home / ".gitconfig").write_text(
            "[tigerharness]\n\tproject = owner/project\n")
        monkeypatch.setenv("HOME", str(home))
        with pytest.raises(SetupError, match="names no project"):
            project.trust_file(clone)

    def test_the_line_must_match_upstream(self, clone):
        git(clone, "config", "--local", project.PROJECT_KEY, "owner/other")
        with pytest.raises(SetupError, match="names Owner/Project"):
            project.trust_file(clone)
        git(clone, "remote", "remove", "upstream")
        with pytest.raises(SetupError, match="names no GitHub project"):
            project.trust_file(clone)

    def test_a_line_that_is_no_project(self, clone):
        git(clone, "config", "--local", project.PROJECT_KEY, "nope")
        with pytest.raises(SetupError, match="no owner/name"):
            project.trust_file(clone)

    def test_the_old_place_only_for_its_own_project(self, clone,
                                                    sandbox_config_root):
        old = sandbox_config_root / "helper.json"
        write_config(old, Config("owner/project", "Sai", frozenset({1})))
        assert project.trust_file(clone) == old
        write_config(old, Config("owner/other", "Sai", frozenset({1})))
        with pytest.raises(SetupError, match="names no project"):
            project.trust_file(clone)

    def test_a_move_cut_off_or_two_trust_files_refuse(self, clone,
                                                      sandbox_config_root):
        git(clone, "config", "--local", project.PROJECT_KEY, "owner/project")
        here = folder(sandbox_config_root)
        write_config(here / "helper.json",
                     Config("owner/project", "Sai", frozenset({1})))
        (here / project.MOVING).write_text("")
        with pytest.raises(SetupError, match="stopped halfway"):
            project.trust_file(clone)
        (here / project.MOVING).unlink()
        write_config(sandbox_config_root / "helper.json",
                     Config("owner/other", "Sai", frozenset({1})))
        assert project.trust_file(clone) == here / "helper.json"
        write_config(sandbox_config_root / "helper.json",
                     Config("owner/project", "Sai", frozenset({1})))
        with pytest.raises(SetupError, match="an older tigerharness"):
            project.trust_file(clone)

    def test_git_that_fails_is_said(self, clone):
        def broken(*a, **kw):
            raise OSError("no git")
        with pytest.raises(SetupError, match="did not finish"):
            project.local(clone, project.PROJECT_KEY, broken)
        with pytest.raises(SetupError, match="cannot be read"):
            project.local(clone / "missing", project.PROJECT_KEY)

    def test_where_prints_the_folder(self, fake, clone, sandbox_config_root):
        assert main(fake, *SETUP)[0] == 0
        code, out = main(fake, "where")
        assert code == 0 and out == f"{folder(sandbox_config_root)}\n"
        assert main(fake, "--config", "/x/helper.json", "where")[1] == "/x\n"


class TestSetupInAClone:
    """Setup without --config writes into the project's folder, and sets
    the clone up for it."""

    def test_it_writes_the_folder_the_lines_the_exclude_and_the_hook(
            self, fake, clone, sandbox_config_root):
        code, out = main(fake, *SETUP)
        assert code == 0, out
        path = folder(sandbox_config_root) / "helper.json"
        cfg = load_config(path)
        assert (cfg.repo, cfg.helper, cfg.base) == ("owner/project", "Sai",
                                                    "main")
        assert git(clone, "config", "--local", project.PROJECT_KEY).strip() \
            == "owner/project"
        assert git(clone, "config", "--local", project.PROGRAM_KEY).strip() \
            == helper.program_path()
        exclude = (clone / ".git" / "info" / "exclude").read_text()
        assert ".claude/settings.local.json\n.worktrees/\n" in exclude
        hook = (clone / ".git" / "hooks" / "pre-push").read_text()
        assert hook.startswith(helper.HOOK_HEAD)
        assert "--config" not in hook and "scan --pre-push" in hook
        assert "Its pull requests go to main." in out
        # Again: nothing is added twice, and the commands find it.
        assert main(fake, *SETUP)[0] == 0
        assert (clone / ".git" / "info" / "exclude").read_text() == exclude
        code, out = main(fake, "schedule")
        assert code == 0 and "every 10 minute(s)" in out

    def test_a_status_shows_no_helper_file(self, fake, clone):
        assert main(fake, *SETUP)[0] == 0
        (clone / ".claude" / "settings.local.json").exists()
        (clone / ".worktrees").mkdir()
        (clone / ".worktrees" / "x").write_text("")
        assert git(clone, "status", "--porcelain") == ""

    def test_an_exclude_file_without_a_last_newline(self, fake, clone):
        (clone / ".git" / "info").mkdir(exist_ok=True)
        (clone / ".git" / "info" / "exclude").write_text("*.tmp")
        assert main(fake, *SETUP)[0] == 0
        text = (clone / ".git" / "info" / "exclude").read_text()
        assert text.startswith("*.tmp\n# Written by")

    def test_the_exclude_file_of_a_worktree_is_the_clones(self, fake, clone):
        (clone / "a").write_text("a")
        git(clone, "add", "a")
        git(clone, "commit", "-q", "-m", "a")
        tree = clone / ".worktrees" / "w"
        git(clone, "worktree", "add", "-q", str(tree))
        assert project.exclude(tree) == list(project.EXCLUDED)
        assert ".worktrees/" in (clone / ".git" / "info" / "exclude"
                                 ).read_text()

    def test_the_base_is_given_kept_or_the_default(self, fake, clone,
                                                   sandbox_config_root):
        path = folder(sandbox_config_root) / "helper.json"
        assert main(fake, *SETUP, "--base", "develop")[0] == 0
        assert load_config(path).base == "develop"
        fake.default_branch = "trunk"
        assert main(fake, *SETUP)[0] == 0
        assert load_config(path).base == "develop"
        code, out = main(fake, *SETUP, "--base", "a..b")
        assert code == helper.REFUSED and "--base" in out

    def test_an_old_trust_file_without_a_base_keeps_develop(self, tmp_path):
        path = tmp_path / "helper.json"
        write_config(path, Config("o/p", "Sai", frozenset({1})))
        data = json.loads(path.read_text())
        del data["base"]
        path.write_text(json.dumps(data))
        assert load_config(path).base == "develop"
        data["base"] = "a b"
        path.write_text(json.dumps(data))
        with pytest.raises(SetupError, match="base"):
            load_config(path)

    def test_a_strange_default_branch_is_unknown(self, fake, clone):
        fake.default_branch = ""
        code, out = main(fake, *SETUP)
        assert code == helper.UNKNOWN and "no default branch" in out

    def test_a_key_it_does_not_know_is_kept(self, tmp_path):
        path = tmp_path / "helper.json"
        path.write_text(json.dumps({"later": {"x": 1}, "repo": "o/p"}))
        write_config(path, Config("o/p", "Sai", frozenset({1})))
        data = json.loads(path.read_text())
        assert data["later"] == {"x": 1} and data["helper"] == "Sai"
        path.write_text("[1]")
        write_config(path, Config("o/p", "Sai", frozenset({1})))
        assert "later" not in json.loads(path.read_text())
        path.write_text("{")
        with pytest.raises(SetupError, match="cannot be read"):
            write_config(path, Config("o/p", "Sai", frozenset({1})))

    def test_an_editable_install_is_refused(self, fake, clone, monkeypatch,
                                            sandbox_config_root):
        monkeypatch.setattr(project, "editable", lambda: True)
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "uv tool install" in out
        assert not (sandbox_config_root / "projects").exists()
        assert fake.calls == []

    def test_upstream_must_name_the_project(self, fake, clone):
        git(clone, "remote", "set-url", "upstream",
            "git@github.com:owner/other.git")
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "names owner/other" in out
        git(clone, "remote", "remove", "upstream")
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "is missing" in out
        assert "git remote add upstream" in out
        assert fake.calls == []

    def test_a_project_that_tracks_the_settings_file(self, fake, clone):
        (clone / ".claude").mkdir()
        (clone / ".claude" / "settings.local.json").write_text("{}")
        git(clone, "add", "-f", ".claude/settings.local.json")
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "tracks" in out
        assert git(clone, "config", "--local", "--get-regexp", ".",
                   ).count(project.PROJECT_KEY) == 0

    def test_ls_files_that_fails_is_said(self, clone):
        with pytest.raises(SetupError, match="ls-files"):
            project.tracks_settings(clone / "missing")

    def test_the_old_place_of_another_project_comes_first(
            self, fake, clone, sandbox_config_root):
        write_config(sandbox_config_root / "helper.json",
                     Config("owner/other", "Sai", frozenset({1})))
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "clone of owner/other first" in out

    def test_a_project_this_user_leads_is_refused(self, fake, clone,
                                                  sandbox_config_root):
        """Section 6, item 2: one user never leads and helps one project."""
        for path in (sandbox_config_root / "helpers.json",
                     folder(sandbox_config_root) / "helpers.json"):
            lead.write_lead(path, lead.LeadConfig("Owner/Project",
                                                  "/team/journal"))
            code, out = main(fake, *SETUP)
            assert code == helper.REFUSED and "lead of owner/project" in out
            path.unlink()
        lead.write_lead(sandbox_config_root / "helpers.json",
                        lead.LeadConfig("owner/other", "/team/journal"))
        assert main(fake, *SETUP)[0] == 0

    def test_hooks_elsewhere_are_refused(self, fake, clone):
        git(clone, "config", "core.hooksPath", "/somewhere")
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "core.hooksPath" in out

    def test_one_helper_per_project(self, fake, clone, sandbox_config_root):
        """Section 6, item 1: another name or account replaces the helper
        only with --replace."""
        assert main(fake, *SETUP)[0] == 0
        path = folder(sandbox_config_root) / "helper.json"
        other = ("setup", "--repo", "owner/project", "--name", "Kai",
                 "--trust", OPERATOR[1], "--yes")
        code, out = main(fake, *other)
        assert code == helper.REFUSED and "already has a helper" in out
        assert load_config(path).helper == "Sai"
        write_config(path, replace(load_config(path), account=STRANGER[0]))
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and f"account {STRANGER[0]}" in out
        assert main(fake, *other, "--replace")[0] == 0
        assert load_config(path).helper == "Kai"
        assert load_config(path).account == HELPER[0]

    def test_the_roll_call_day_is_forgotten_when_trust_changes(
            self, fake, clone, sandbox_config_root):
        """Section 6, item 4: the helper's line reaches the roll call the
        same day."""
        assert main(fake, *SETUP)[0] == 0
        memory = folder(sandbox_config_root) / "roll-call.json"
        memory.write_text("{}")
        assert main(fake, *SETUP)[0] == 0
        assert memory.exists()  # nothing changed
        assert main(fake, *SETUP, "--trust", STRANGER[1])[0] == 0
        assert not memory.exists()

    def test_a_trust_file_of_another_project_in_the_folder(
            self, fake, clone, sandbox_config_root):
        write_config(folder(sandbox_config_root) / "helper.json",
                     Config("owner/elsewhere", "Sai", frozenset({1})))
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "names owner/elsewhere" in out

    def test_git_config_that_cannot_be_written(self, clone):
        with pytest.raises(SetupError, match="git config"):
            project.write_lines(clone / "missing", "o/p", "/x")

    def test_a_relative_exclude_path_is_the_clones(self, clone):
        def relative(argv, **kw):
            if argv[3:5] == ["rev-parse", "--git-path"]:
                return subprocess.CompletedProcess(argv, 0,
                                                   ".git/info/exclude\n", "")
            return subprocess.run(argv, **kw)
        (clone / ".git" / "info" / "exclude").unlink()  # none yet
        assert project.exclude(clone, relative) == list(project.EXCLUDED)
        assert ".worktrees/" in (clone / ".git" / "info" / "exclude"
                                 ).read_text()

    def test_an_exclude_file_that_cannot_be_found_or_read(self, clone):
        with pytest.raises(SetupError, match="cannot be found"):
            project.exclude(clone / "missing")
        (clone / ".git" / "info").mkdir(exist_ok=True)
        (clone / ".git" / "info" / "exclude").unlink(missing_ok=True)
        (clone / ".git" / "info" / "exclude").mkdir()
        with pytest.raises(SetupError, match="cannot be read"):
            project.exclude(clone)
