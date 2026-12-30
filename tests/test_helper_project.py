"""Tests for ADR 0018, sections 1, 2 and 6: a folder for each project, how
a command finds it from the clone it runs in, and what ``helper setup``
checks and writes there.

They run real git in a temporary clone, and :mod:`tests.fake_github`: on a
Mac too.
"""
from __future__ import annotations

import contextlib
import fnmatch
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from tigerharness.helpers import (
    github, helper, lead, notebook, project, sandbox, usage)
from tigerharness.helpers.github import (
    ORDER_END, ORDER_HEAD, TAKEN_HEAD, Config, SetupError, is_branch,
    load_config, mark, write_config,
)
from tests.fake_github import HELPER, OPERATOR, STRANGER, TOKEN, FakeGitHub

#: The real one, before conftest's fixture puts a per-test clone in its
#: place.
REAL_CLONE_ROOT = notebook.clone_root
REAL_EDITABLE = project.editable
REAL_OTHER_SOURCE = project.other_source


#: The real one, before the suite's sandbox replaces it in every test.
CONFIG_ROOT = project.config_root


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c",
         "init.defaultBranch=main", *args], cwd=repo, check=True,
        capture_output=True, text=True).stdout


@pytest.fixture(autouse=True)
def below_its_lines(monkeypatch):
    """The helper's plan is used below its lines, as read a minute ago
    (:mod:`.usage`; tests/test_helper.py's ``TestUsageLines`` tests them):
    these tests are about the project's folder."""
    monkeypatch.setattr(usage, "hold", lambda cfg, now: None)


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
    """A command as the person at this computer runs it in a terminal,
    answering *ask*, else "y", when setup asks."""
    out = io.StringIO()
    code = helper.main(list(argv), env={}, out=out, api=fake.url,
                       token=lambda: TOKEN, terminal=lambda: True,
                       ask=ask or (lambda question: "y"))
    return code, out.getvalue()


SETUP = ("setup", "--repo", "owner/project", "--name", "Sai", "--trust",
         OPERATOR[1])


def folder(root: Path) -> Path:
    return root / "projects" / "owner" / "project"


class TestFolder:
    def test_one_folder_per_project_in_lower_case(self, tmp_path):
        assert project.folder("Owner/Pro.ject", tmp_path) == \
            tmp_path / "projects" / "owner" / "pro.ject"
        assert project.folder("a-b/c", tmp_path) != \
            project.folder("a/b-c", tmp_path)

    def test_the_root_is_in_the_home_folder(self, monkeypatch, tmp_path,
                                            sandbox_helper_home):
        """The one the login's password entry names, not $HOME, which a
        command can set to a folder it wrote."""
        monkeypatch.setenv("HOME", str(tmp_path))
        assert CONFIG_ROOT() == (sandbox_helper_home / ".config"
                                 / "tigerharness")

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

        repo = "https://github.com/DingyuZhou/TigerHarness"
        for text, editable, source in (
                # The project's own repository, as INSTALL names it, or a
                # package index (no note): accepted.
                ('{"url": "%s", "vcs_info": {"vcs": "git", '
                 '"requested_revision": "develop"}}' % repo, False, ""),
                ('{"url": "git+%s.git/", "vcs_info": {"vcs": "git"}}' % repo,
                 False, ""),
                (None, False, ""),
                *(('{"url": "%s", "vcs_info": {"vcs": "git", '
                   '"requested_revision": "%s"}}' % (repo, name), False, "")
                  for name in ("v0.8.0", "release/1.0", "feature-Ab_c")),
                # Anywhere else: what it was built from, also a commit id,
                # which GitHub serves from any fork through the project's
                # address.
                ('{"url": "%s", "vcs_info": {"vcs": "git", '
                 '"requested_revision": "0123abc"}}' % repo, False,
                 repo + " at '0123abc'"),
                ('{"url": "%s", "vcs_info": {"vcs": "git", '
                 '"requested_revision": "beef"}}' % repo, False,
                 repo + " at 'beef'"),
                ('{"url": "%s", "vcs_info": {"vcs": "git", '
                 '"requested_revision": "v1^0"}}' % repo, False,
                 repo + " at 'v1^0'"),
                ('{"url": "%s", "vcs_info": {}}' % repo, False, repo),
                ('{"url": "%s", "vcs_info": {"vcs": "git", '
                 '"requested_revision": "refs/pull/7/head"}}' % repo, False,
                 repo + " at 'refs/pull/7/head'"),
                ('{"url": "%s", "vcs_info": {"vcs": "git", '
                 '"requested_revision": 7}}' % repo, False, repo + " at 7"),
                ('{"url": "%s", "vcs_info": {"vcs": "hg"}}' % repo, False,
                 repo),
                ('{"url": "https://github.com/helper-bot/TigerHarness", '
                 '"vcs_info": {}}', False,
                 "https://github.com/helper-bot/TigerHarness"),
                ('{"url": "%s/archive/x.zip", "archive_info": {}}' % repo,
                 False, repo + "/archive/x.zip"),
                ('{"dir_info": {"editable": true}, "url": "file:///x"}', True,
                 "file:///x"),
                ('{"url": "file:///x/clone", "dir_info": {}}', False,
                 "file:///x/clone"),
                ('{"url": 7}', False, "an unknown place"),
                ('{"dir_info": {}}', False, "an unknown place"),
                ("{", False, ""), ('["x"]', False, "")):
            monkeypatch.setattr(project.importlib.metadata, "distribution",
                                lambda name, t=text: Dist(t))
            assert REAL_EDITABLE() is editable
            assert REAL_OTHER_SOURCE() == source, text

        def missing(name):
            raise project.importlib.metadata.PackageNotFoundError(name)
        monkeypatch.setattr(project.importlib.metadata, "distribution",
                            missing)
        assert REAL_EDITABLE() is False
        assert REAL_OTHER_SOURCE() == ""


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
        assert all(f"\n{line}\n" in exclude for line in project.EXCLUDED)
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
        assert (clone / ".claude" / "settings.local.json").exists()
        (clone / ".worktrees").mkdir()
        (clone / ".worktrees" / "x").write_text("")
        assert git(clone, "status", "--porcelain") == ""

    def test_an_exclude_file_without_a_last_newline(self, clone):
        (clone / ".git" / "info").mkdir(exist_ok=True)
        (clone / ".git" / "info" / "exclude").write_text("*.tmp")
        assert project.exclude(clone) == list(project.EXCLUDED)
        text = (clone / ".git" / "info" / "exclude").read_text()
        assert text.startswith("*.tmp\n# Written by")

    def test_setup_writes_each_exclude_line_once(self, fake, clone):
        """The sandbox's settings' writer adds its lines first, and the
        project's adds only the rest."""
        assert main(fake, *SETUP)[0] == 0
        lines = (clone / ".git" / "info" / "exclude").read_text().splitlines()
        assert [x for x in lines if not x.startswith("#")] == list(
            project.EXCLUDED)

    def test_the_exclude_file_of_a_worktree_is_the_clones(self, fake, clone):
        (clone / "a").write_text("a")
        git(clone, "add", "a")
        git(clone, "commit", "-q", "-m", "a")
        tree = clone / ".worktrees" / "w"
        git(clone, "worktree", "add", "-q", str(tree))
        assert project.exclude(tree) == list(project.EXCLUDED)
        assert ".worktrees/" in (clone / ".git" / "info" / "exclude"
                                 ).read_text()

    def test_a_worktree_uses_the_settings_of_the_clone(self, fake, clone,
                                                      monkeypatch):
        """Claude Code reads the clone's .claude/settings.local.json for a
        session in one of its worktrees too: setup run there writes that
        file, and the commands run there read it."""
        monkeypatch.setattr(notebook, "clone_root", REAL_CLONE_ROOT)
        git(clone, "commit", "-q", "--allow-empty", "-m", "a")
        tree = clone / ".claude" / "worktrees" / "w"
        git(clone, "worktree", "add", "-q", str(tree))
        monkeypatch.chdir(tree)
        code, out = main(fake, *SETUP)
        assert code == 0, out
        assert (clone / ".claude" / "settings.local.json").exists()
        assert not (tree / ".claude" / "settings.local.json").exists()
        here = notebook.clone_root()
        cfg = load_config(project.trust_file(here))
        assert notebook.setting_problem(cfg.notebook, here) == ""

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
        assert code == helper.REFUSED and "is an editable install" in out
        # The install from the project, with no uv settings from here.
        assert f"`{helper.INSTALL}`" in out
        assert helper.INSTALL == (
            "uv tool install --no-config --reinstall 'tigerharness[all] @ "
            "git+https://github.com/DingyuZhou/TigerHarness@develop'")
        # Given a trust file's path too.
        given = sandbox_config_root / "given" / "helper.json"
        code, out = main(fake, "--config", str(given), *SETUP)
        assert code == helper.REFUSED and "is an editable install" in out
        assert not given.parent.exists()
        monkeypatch.setattr(project, "editable", lambda: False)
        # Nor one installed inside the clone, where a session can change
        # it (ADR 0015, rule 9).
        package = helper.PACKAGE
        for prefix, code_at in ((clone, package), (clone / ".venv", package),
                                (Path(sys.prefix),
                                 clone / "src" / "tigerharness")):
            monkeypatch.setattr(sys, "prefix", str(prefix))
            monkeypatch.setattr(helper, "PACKAGE", code_at)
            code, out = main(fake, *SETUP)
            assert code == helper.REFUSED, out
            assert "is installed in this clone" in out
        # Nor one built from anywhere but the project's own repository
        # (`uv tool install .`, a fork): a session can change what a later
        # install builds.
        monkeypatch.setattr(sys, "prefix", "/opt/th")
        monkeypatch.setattr(helper, "PACKAGE", package)
        monkeypatch.setattr(project, "other_source",
                            lambda: "file:///x/clone")
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED
        assert ("is built from file:///x/clone, not from the project's "
                "repository (https://github.com/DingyuZhou/TigerHarness) "
                "fetched with git by a branch or tag name") in out
        assert f"`{helper.INSTALL}`" in out
        monkeypatch.setattr(project, "other_source", lambda: "")
        # Nor one run as `python -m`: the hook would find one by the PATH.
        monkeypatch.setattr(sys, "prefix", "/opt/th")
        monkeypatch.setattr(helper, "PACKAGE", package)
        monkeypatch.setattr(helper, "program_path", lambda: "tigerharness")
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED
        assert "run with no `tigerharness` beside its Python" in out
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

    def test_the_small_file_a_moved_list_leaves_is_no_lead(
            self, fake, clone, sandbox_config_root):
        """Once a lead's list has moved into its project's folder, the old
        place holds a small file that is no list: setup reads past it."""
        other = project.folder("owner/other", sandbox_config_root) \
            / "helpers.json"
        lead.write_lead(other, lead.LeadConfig("owner/other", "/j"))
        lead._leave_pointer(sandbox_config_root, other, instead=False)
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
                 "--trust", OPERATOR[1])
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
        memory = folder(sandbox_config_root) / "working" / "roll-call.json"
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
        with pytest.raises(SetupError, match="not a plain file"):
            project.exclude(clone)


def old_place(root: Path, repo: str = "owner/project", **kw) -> Path:
    """A trust file in the old place, as a version before ADR 0018 wrote
    it: no base branch."""
    path = root / "helper.json"
    write_config(path, Config(repo, "Sai", frozenset({OPERATOR[0]}),
                              ("Acme",), HELPER[0], **kw))
    data = json.loads(path.read_text())
    del data["base"]
    path.write_text(json.dumps(data))
    return path


def lease(working: Path, number: int, **record) -> Path:
    """A lease, written where its session could be seen (so its process
    tells whether it still works)."""
    path = working / f"issue-{number}.json"
    helper.write_lease(path, {"issue": number, "take": 1, "seen": True,
                              **record})
    return path


def dead_pid() -> int:
    gone = subprocess.Popen(["true"])
    gone.wait()
    return gone.pid


class TestMove:
    """Section 3: setup for the old place's project moves its files into
    the project's folder, once nothing works with them."""

    def test_the_files_move_and_the_old_place_is_closed(
            self, fake, clone, sandbox_config_root):
        root = sandbox_config_root
        old_place(root, every_minutes=20)
        lease(root / "working", 3, finished=True)
        (root / "roll-call.json").write_text('{"day": "x"}')
        (root / "helper.lock").write_text("")
        # Before the move, the clone finds the old place.
        assert main(fake, "where")[1] == f"{root}\n"
        code, out = main(fake, *SETUP)
        assert code == 0, out
        here = folder(root)
        assert "Moved: this project's files" in out
        cfg = load_config(here / "helper.json")
        assert (cfg.base, cfg.every_minutes, cfg.private_words) == (
            "develop", 20, ("Acme",))
        assert (here / "working" / "issue-3.json").exists()
        assert (here / "roll-call.json").read_text() == '{"day": "x"}'
        assert not (root / "helper.json").exists()
        assert (root / "working").is_file()
        assert not (here / project.MOVING).exists()
        assert main(fake, "where")[1] == f"{here}\n"
        # An older version that writes in the old working folder fails.
        with pytest.raises(OSError):
            helper.write_lease(root / "working" / "issue-9.json", {})

    def test_a_lock_that_is_held_stops_it(self, fake, clone,
                                          sandbox_config_root):
        old_place(sandbox_config_root)
        with open(sandbox_config_root / "helper.lock", "a") as fh:
            helper.fcntl.flock(fh, helper.fcntl.LOCK_EX)
            code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "stop the helper's loop" in out
        assert "Nothing was moved" in out
        assert (sandbox_config_root / "helper.json").exists()

    def test_an_order_in_progress_stops_it_unless_anyway(
            self, fake, clone, sandbox_config_root):
        root = sandbox_config_root
        old_place(root)
        fake.issue(4, OPERATOR[0], f"{mark(ORDER_HEAD, 'Sai')}\nDo it.\n{ORDER_END}")
        fake.comment(4, HELPER[0], mark(TAKEN_HEAD, "Sai"))
        lease(root / "working", 4, pid=os.getpid())
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "issue #4's order" in out
        assert "--move-anyway" in out
        assert main(fake, *SETUP, "--move-anyway")[0] == 0
        assert (folder(root) / "working" / "issue-4.json").exists()

    @pytest.mark.parametrize("kind", ["dead", "ended", "finished"])
    def test_a_lease_nobody_works_moves_along(self, fake, clone,
                                              sandbox_config_root, kind):
        root = sandbox_config_root
        old_place(root)
        fake.issue(4, OPERATOR[0], f"{mark(ORDER_HEAD, 'Sai')}\nDo it.\n{ORDER_END}")
        if kind == "dead":
            fake.comment(4, HELPER[0], mark(TAKEN_HEAD, "Sai"))
            lease(root / "working", 4, pid=dead_pid())
        elif kind == "ended":  # never taken: no order of this helper's
            lease(root / "working", 4, pid=os.getpid())
        else:
            lease(root / "working", 4, finished=True)
        assert main(fake, *SETUP)[0] == 0

    def test_an_order_too_long_to_read_moves_along(
            self, fake, clone, sandbox_config_root, monkeypatch):
        """As take and wait judge it (ADR 0018, section 1): its issue holds
        more comments than a helper reads. A 404 does not: under
        --forget-old the project itself may be gone."""
        root = sandbox_config_root
        old_place(root)
        fake.issue(4, OPERATOR[0], f"{mark(ORDER_HEAD, 'Sai')}\nDo it.\n"
                   f"{ORDER_END}")
        for n in range(6):
            fake.comment(4, STRANGER[0], f"comment {n}")
        monkeypatch.setattr(github, "PER_PAGE", 2)
        monkeypatch.setattr(github, "MAX_PAGES", 3)
        lease(root / "working", 4, pid=os.getpid())
        code, out = main(fake, *SETUP)
        assert code == 0, out
        assert (folder(root) / "working" / "issue-4.json").exists()

    def test_an_unreadable_project_counts_as_in_progress(
            self, fake, clone, sandbox_config_root):
        root = sandbox_config_root
        old_place(root)
        lease(root / "working", 4, pid=os.getpid())
        fake.fail = ["", "", "", "", "500"]
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "issue #4's order" in out

    def test_a_running_watcher_or_a_saved_copy_stops_it(
            self, fake, clone, sandbox_config_root):
        root = sandbox_config_root
        old_place(root)
        working = root / "working"
        working.mkdir()
        lock = working / "watch-4.lock"
        with open(lock, "a") as fh:
            helper.fcntl.flock(fh, helper.fcntl.LOCK_EX)
            code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "a watcher runs" in out
        (working / notebook.COPY).mkdir()
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "notebook after" in out
        (working / notebook.COPY).rmdir()
        assert main(fake, *SETUP)[0] == 0

    def test_a_file_on_both_sides_is_never_overwritten(
            self, fake, clone, sandbox_config_root):
        root = sandbox_config_root
        old_place(root)
        here = folder(root)
        here.mkdir(parents=True)
        (here / "roll-call.json").write_text("new")
        (root / "roll-call.json").write_text("old")
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "both there" in out
        assert (here / "roll-call.json").read_text() == "new"

    def test_a_move_cut_off_is_finished_by_setup(self, fake, clone,
                                                 sandbox_config_root):
        root = sandbox_config_root
        old_place(root)
        lease(root / "working", 3, finished=True)
        here = folder(root)
        from tigerharness.helpers import moving
        moving.move(root, here)  # and then nothing: a stop
        git(clone, "config", "--local", project.PROJECT_KEY, "owner/project")
        code, out = main(fake, "where")
        assert code == helper.REFUSED and "stopped halfway" in out
        code, out = main(fake, *SETUP)
        assert code == 0, out
        assert not (here / project.MOVING).exists()
        assert main(fake, "where")[0] == 0
        # Cut off before the trust file moved: setup moves it.
        (here / project.MOVING).write_text("")
        (here / "helper.json").rename(root / "helper.json")
        assert main(fake, *SETUP)[0] == 0
        assert (here / "helper.json").exists()

    def test_move_never_moves_over_a_file(self, tmp_path):
        from tigerharness.helpers import moving
        root, into = tmp_path / "root", tmp_path / "into"
        (root / "working").mkdir(parents=True)
        (into / "working").mkdir(parents=True)
        with pytest.raises(FileExistsError):
            moving.move(root, into)
        (into / "working").rmdir()
        (root / "helper.json").write_text("old")
        (into / "helper.json").write_text("new")
        with pytest.raises(FileExistsError):
            moving.move(root, into)
        assert (into / "helper.json").read_text() == "new"

    def test_forget_old_moves_another_project_aside(
            self, fake, clone, sandbox_config_root):
        root = sandbox_config_root
        old_place(root, "owner/gone")
        lease(root / "working", 4, pid=dead_pid())
        code, out = main(fake, *SETUP, "--forget-old")
        assert code == 0, out
        aside = root / "forgotten"
        assert load_config(aside / "helper.json").repo == "owner/gone"
        assert (aside / "working" / "issue-4.json").exists()
        assert (root / "working").is_file()
        assert (folder(root) / "helper.json").exists()

    def test_forget_old_reads_a_gone_project_as_in_progress(
            self, fake, clone, sandbox_config_root):
        root = sandbox_config_root
        old_place(root, "owner/gone")
        lease(root / "working", 4, pid=os.getpid())
        code, out = main(fake, *SETUP, "--forget-old")
        assert code == helper.REFUSED and "issue #4's order" in out

    def test_forget_old_with_nothing_to_forget(self, fake, clone,
                                               sandbox_config_root):
        code, out = main(fake, *SETUP, "--forget-old")
        assert code == helper.REFUSED and "no other project's" in out
        old_place(sandbox_config_root)
        code, out = main(fake, *SETUP, "--forget-old")
        assert code == helper.REFUSED and "no other project's" in out

    def test_a_take_that_starts_meanwhile_stops_it(
            self, fake, clone, sandbox_config_root, monkeypatch):
        from tigerharness.helpers import moving
        root = sandbox_config_root
        old_place(root)
        real = moving.held

        @__import__("contextlib").contextmanager
        def taken(where):
            yield False
        monkeypatch.setattr(moving, "held", taken)
        monkeypatch.setattr(moving, "problems",
                            lambda *a, locks=True, **kw: [])
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "started meanwhile" in out
        monkeypatch.setattr(moving, "held", real)
        monkeypatch.undo()

    def test_problems_found_under_the_locks_stop_it(
            self, fake, clone, sandbox_config_root, monkeypatch):
        from tigerharness.helpers import moving
        old_place(sandbox_config_root)
        real = moving.problems
        monkeypatch.setattr(moving, "problems", lambda *a, locks=True, **kw:
                            [] if locks else ["late"])
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "Not moved: late." in out
        monkeypatch.setattr(moving, "problems", real)


class TestEveryProjectsWords:
    """Section 2, item 3: a post or push of one project holds no private
    word of another of this user's projects."""

    def test_the_words_of_every_other_file_count(self, tmp_path):
        root = tmp_path
        own = project.folder("o/mine", root) / "helper.json"
        write_config(own, Config("o/mine", "Sai", frozenset({1}), ("Mine",)))
        write_config(project.folder("o/other", root) / "helper.json",
                     Config("o/other", "Sai", frozenset({1}), ("Other",)))
        write_config(root / "helper.json",
                     Config("o/old", "Sai", frozenset({1}), ("Old",)))
        write_config(root / "forgotten" / "helper.json",
                     Config("o/gone", "Sai", frozenset({1}), ("Gone", "Old")))
        lead.write_lead(project.folder("o/led", root) / "helpers.json",
                        lead.LeadConfig("o/led", "/j", (), ("Led",)))
        lead.write_lead(root / "helpers.json",
                        lead.LeadConfig("o/led2", "/j", (), ("Led2",)))
        (root / "projects" / "stray").write_text("")
        assert project.other_words(own, root) == (
            "Other", "Old", "Gone", "Led", "Led2")
        assert "Mine" in project.other_words(root / "helper.json", root)
        assert "Mine" in project.other_words(None, root)
        # Moved: the small file left in the old place holds no word, and
        # the list is read in its project's folder.
        moved = project.folder("o/led2", root) / "helpers.json"
        lead.write_lead(moved, lead.LeadConfig("o/led2", "/j", (), ("Led2",)))
        lead._leave_pointer(root, moved, instead=True)
        assert project.other_words(own, root) == (
            "Other", "Old", "Gone", "Led", "Led2")

    def test_a_session_may_read_each_file_the_scan_reads(self, tmp_path,
                                                         monkeypatch):
        """Claude Code's sandbox opens only :func:`.project.word_places`
        of TigerHarness's folder: each place the words come from is in
        one, and a lead's sign-in is in none."""
        root = tmp_path
        for repo in ("o/mine", "o/other"):
            project.folder(repo, root).mkdir(parents=True)
        seen: list[Path] = []
        monkeypatch.setattr(project, "_there",
                            lambda path: seen.append(path) or False)
        project.other_words(project.folder("o/mine", root) / "helper.json",
                            root)
        places = project.word_places(root)

        def opened(path):
            return any(path == p or p in path.parents for p in places)
        assert len(seen) == 7 and all(opened(path) for path in seen)
        assert not opened(root / "lead-gh" / "token")

    def test_setup_lets_a_session_read_and_write_its_project_only(
            self, fake, clone, sandbox_config_root):
        project.folder("o/other", sandbox_config_root).mkdir(parents=True)
        stray = sandbox_config_root / "projects" / "o" / "we*rd"
        stray.mkdir()
        # An owner's name no project folder has, beside this project's.
        (sandbox_config_root / "projects" / "w*rd" / "project").mkdir(
            parents=True)
        # Twice: the second run finds its own folder there, and keeps it
        # open.
        assert main(fake, *SETUP)[0] == 0
        assert (folder(sandbox_config_root) / "working").is_dir()
        code, out = main(fake, *SETUP)
        assert code == 0, out
        here = folder(sandbox_config_root)
        data = json.loads((clone / ".claude" / "settings.local.json")
                          .read_text())
        walls = data["sandbox"]["filesystem"]
        assert walls["allowWrite"][:3] == [
            str(here / "helper.lock"), str(here / "helper-take.lock"),
            str(here / "working")]
        reads = walls["allowRead"]
        assert str(here) in reads and str(sandbox_config_root) not in reads
        assert all(str(p) in reads
                   for p in project.word_places(sandbox_config_root))
        # Edit and Write may change no trust file, lead's list or move
        # marker there, a project's set up later too, nor another
        # project's folder; and since each deny rule is a write deny of
        # the sandbox as well, which wins, none covers a place the
        # helper's commands write.
        other = project.folder("o/other", sandbox_config_root)
        later = project.folder("o/later", sandbox_config_root)
        rules = [rule[len("Edit(/"):-1] for rule in data["permissions"][
            "deny"]]

        def closed(path: Path) -> bool:
            """As Claude Code reads a rule: ``*`` within one name, and a
            last ``/**`` for all below."""
            for rule in rules:
                if rule.endswith("/**"):
                    if Path(rule[:-3]) in path.parents:
                        return True
                elif len(Path(rule).parts) == len(path.parts) and all(
                        fnmatch.fnmatchcase(name, part) for name, part in
                        zip(path.parts, Path(rule).parts)):
                    return True
            return False
        for place in (here / "helper.json", here / "helpers.json",
                      here / "moving", later / "helper.json",
                      later / "helpers.json", other / "working" / "x",
                      sandbox_config_root / "helper.json",
                      sandbox_config_root / "helpers.json",
                      sandbox_config_root / "forgotten" / "helper.json",
                      sandbox_config_root / "lead-gh" / "token"):
            assert closed(place), place
        for path in map(Path, walls["allowWrite"]):
            assert not closed(path) and not closed(path / "x"), path
        assert not any("we*rd" in rule or "w*rd" in rule for rule in rules)

    def test_the_own_folder_is_never_closed_whole(self, tmp_path):
        """Also named through a link (or, on a disk that ignores case,
        in other letters), as --config may name it."""
        mine = project.folder("o/mine", tmp_path)
        mine.mkdir(parents=True)
        (tmp_path / "link").symlink_to(mine)
        assert f"{mine}/**" not in project.closed_places(tmp_path,
                                                         tmp_path / "link")
        assert f"{mine}/**" in project.closed_places(tmp_path,
                                                     tmp_path / "elsewhere")

    def test_the_lead_sign_in_closed_is_the_leads(self):
        # (config_root is moved for each test; the real one is this.)
        assert lead.lead_gh_dir() == (Path.home() / ".config"
                                      / "tigerharness" / project.LEAD_GH)

    def test_a_file_that_cannot_be_read_refuses(self, tmp_path):
        (project.folder("o/bad", tmp_path)).mkdir(parents=True)
        (project.folder("o/bad", tmp_path) / "helper.json").write_text("{")
        with pytest.raises(SetupError, match="cannot be read"):
            project.other_words(tmp_path / "x.json", tmp_path)

    def test_folders_that_cannot_be_listed_refuse(self, tmp_path,
                                                  monkeypatch):
        assert project._projects(tmp_path) == []
        (tmp_path / "projects").write_text("")
        with pytest.raises(SetupError, match="cannot be read"):
            project._projects(tmp_path)
        (tmp_path / "projects").unlink()
        (tmp_path / "projects" / "o").mkdir(parents=True)
        real = Path.iterdir

        def broken(self):
            if self.name == "o":
                raise PermissionError(self)
            return real(self)
        monkeypatch.setattr(Path, "iterdir", broken)
        with pytest.raises(SetupError, match="cannot be read"):
            project._projects(tmp_path)

    def test_a_hit_says_whose_word_never_which_project(self):
        notes = helper.leaks("a Mine b\nan Other c", ["Mine"], (),
                             ["Other", "mine"])
        assert notes == ["line 1: private word 1 of this project",
                         "line 2: a private word of another project"]

    def test_a_push_with_another_projects_word_is_refused(
            self, fake, clone, sandbox_config_root):
        assert main(fake, *SETUP)[0] == 0
        write_config(project.folder("o/other", sandbox_config_root)
                     / "helper.json",
                     Config("o/other", "Kai", frozenset({1}), ("Zebra",)))
        (clone / "a.txt").write_text("a zebra here\n")
        code, out = main(fake, "scan", "a.txt")
        assert code == helper.REFUSED
        assert "a.txt: line 1: a private word of another project" in out
        assert "o/other" not in out and "Zebra" not in out

    @pytest.mark.parametrize("argv", [
        ["comment", "3"], ["pr", "--title", "T", "--head", "helper/x"]])
    def test_a_post_with_another_projects_word_is_refused(
            self, fake, clone, sandbox_config_root, tmp_path, argv):
        assert main(fake, *SETUP)[0] == 0
        write_config(project.folder("o/other", sandbox_config_root)
                     / "helper.json",
                     Config("o/other", "Kai", frozenset({1}), ("Zebra",)))
        fake.issue(3, OPERATOR[0], "Hello.")
        body = tmp_path / "body.md"
        body.write_text("a zebra here\n")
        code, out = main(fake, *argv, "--body-file", str(body))
        assert code == helper.REFUSED
        assert "line 1: a private word of another project" in out
        assert "o/other" not in out and "Zebra" not in out
        assert fake.posted(3) == [] and fake.prs == {}


class TestHooksAndProgram:
    """Section 2, item 3: the hook names the program that wrote it; hooks
    kept elsewhere are accepted only in the clone's own config, by a full
    path, running the scan; wait and check refuse when the hook git would
    run is not the scan, or the clone names another program."""

    def test_hooks_in_the_users_config_are_refused(self, fake, clone,
                                                   tmp_path, monkeypatch):
        home = tmp_path / "home"
        home.mkdir()
        (home / ".gitconfig").write_text("[core]\n\thooksPath = /h\n")
        monkeypatch.setenv("HOME", str(home))
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "global git config" in out

    def test_a_relative_hooks_path_is_refused(self, fake, clone):
        git(clone, "config", "core.hooksPath", "hooks")
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "relative" in out

    def test_a_local_hooks_path_running_the_scan_is_used(self, fake, clone,
                                                         tmp_path):
        hooks = tmp_path / "hooks"
        hooks.mkdir()
        git(clone, "config", "core.hooksPath", str(hooks))
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "as its first command" in out
        (hooks / "pre-push").write_text(
            f"#!/bin/sh\n{helper.scan_line()} || exit 1\nnpx lint\n")
        # Git ignores a hook it may not execute: so does setup.
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "chmod +x" in out
        (hooks / "pre-push").chmod(0o755)
        code, out = main(fake, *SETUP)
        assert code == 0, out
        assert "runs the scan already" in out
        assert not (clone / ".git" / "hooks" / "pre-push").exists()
        assert main(fake, "check", "1")[0] != helper.HOOK

    def test_check_and_wait_refuse_when_the_hook_is_not_the_scan(
            self, fake, clone):
        fake.issue(1, OPERATOR[0], f"{mark(ORDER_HEAD, 'Sai')}\nx\n"
                   f"{ORDER_END}")
        assert main(fake, *SETUP)[0] == 0
        hook = clone / ".git" / "hooks" / "pre-push"
        hook.write_text(helper.HOOK_HEAD + "exec true\n")
        code, out = main(fake, "check", "1")
        assert code == helper.HOOK and "does not run" in out
        code, out = main(fake, "wait", "--minutes", "0")
        assert code == helper.REFUSED and "does not run" in out
        # A project's tooling moved the hooks in the middle of an order.
        hook.unlink()
        git(clone, "config", "core.hooksPath", "/elsewhere")
        assert main(fake, "check", "1")[0] == helper.HOOK

    def test_check_refuses_another_program(self, fake, clone):
        assert main(fake, *SETUP)[0] == 0
        git(clone, "config", "--local", project.PROGRAM_KEY, "/old/venv/th")
        code, out = main(fake, "check", "1")
        assert code == helper.HOOK and "/old/venv/th" in out

    def test_every_command_refuses_a_tracked_settings_file(self, fake,
                                                           clone):
        assert main(fake, *SETUP)[0] == 0
        git(clone, "add", "-f", ".claude/settings.local.json")
        for argv in (["where"], ["scan", "-"], ["check", "1"]):
            code, out = main(fake, *argv)
            # `check` sends the order back: exit 1 would leave it taken.
            want = helper.HOOK if argv[0] == "check" else helper.REFUSED
            assert code == want and "tracks" in out, argv

    def test_a_worktree_that_tracks_the_settings_file(self, fake, clone,
                                                      monkeypatch):
        """Refused in the worktree too, from a folder of it, before the
        clone itself is switched to such a commit."""
        assert main(fake, *SETUP)[0] == 0
        git(clone, "commit", "-q", "--allow-empty", "-m", "a")
        tree = clone / ".claude" / "worktrees" / "w"
        git(clone, "worktree", "add", "-q", str(tree))
        (tree / ".claude").mkdir()
        (tree / ".claude" / "settings.local.json").write_text("{}")
        git(tree, "add", "-f", ".claude/settings.local.json")
        (tree / "sub").mkdir()
        monkeypatch.chdir(tree / "sub")
        code, out = main(fake, "where")
        assert code == helper.REFUSED and "tracks" in out
        monkeypatch.chdir(clone)
        assert main(fake, "where")[0] == 0

    def test_a_clone_that_tracks_it_refuses_in_its_worktrees_too(
            self, fake, clone, monkeypatch):
        assert main(fake, *SETUP)[0] == 0
        git(clone, "commit", "-q", "--allow-empty", "-m", "a")
        tree = clone / ".claude" / "worktrees" / "w"
        git(clone, "worktree", "add", "-q", str(tree))
        git(clone, "add", "-f", ".claude/settings.local.json")
        monkeypatch.chdir(tree)
        code, out = main(fake, "where")
        assert code == helper.REFUSED and "tracks" in out

    def test_the_old_place_is_not_checked_for_a_program(
            self, fake, clone, sandbox_config_root):
        """A clone that uses the old place, before setup moved it, keeps
        its hook as it is."""
        old_place(sandbox_config_root)
        fake.issue(1, OPERATOR[0], f"{mark(ORDER_HEAD, 'Sai')}\nx\n"
                   f"{ORDER_END}")
        assert main(fake, "check", "1")[0] == helper.REFUSED  # not taken


def order(fake, number: int, name: str = "Sai", taker: int = HELPER[0]):
    """An order for *name* in issue *number*, taken by account *taker*."""
    fake.issue(number, OPERATOR[0],
               f"{mark(ORDER_HEAD, name)}\nDo it.\n{ORDER_END}")
    fake.comment(number, taker, mark(TAKEN_HEAD, name))


class TestReview:
    """What the first review round of build step 1 found."""

    def test_the_move_waits_for_the_take_lock_too(self, fake, clone,
                                                  sandbox_config_root):
        old_place(sandbox_config_root)
        with open(sandbox_config_root / helper.TAKE_LOCK, "a") as fh:
            helper.fcntl.flock(fh, helper.fcntl.LOCK_EX)
            code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "stop the helper's loop" in out

    @pytest.mark.parametrize("taker", [HELPER[0], STRANGER[0]])
    def test_replace_waits_for_an_order_in_progress(
            self, fake, clone, sandbox_config_root, taker):
        here = folder(sandbox_config_root)
        write_config(here / "helper.json",
                     Config("owner/project", "Old", frozenset({OPERATOR[0]}),
                            (), taker))
        order(fake, 4, "Old", taker)
        lease(here / "working", 4, pid=os.getpid())
        code, out = main(fake, *SETUP, "--replace")
        assert code == helper.REFUSED and "--replace is refused" in out
        assert "issue #4" in out
        assert load_config(here / "helper.json").helper == "Old"
        # Returned: the order ended, and the helper is replaced.
        fake.comment(4, taker, mark(helper.RETURNED_HEAD, "Old"))
        assert main(fake, *SETUP, "--replace")[0] == 0
        assert load_config(here / "helper.json").helper == "Sai"

    def test_replace_checks_again_under_the_locks(
            self, fake, clone, sandbox_config_root, monkeypatch):
        from tigerharness.helpers import moving
        here = folder(sandbox_config_root)
        write_config(here / "helper.json",
                     Config("owner/project", "Old", frozenset({OPERATOR[0]}),
                            (), HELPER[0]))

        asked = []

        @contextlib.contextmanager
        def taken(where):
            asked.append(where)
            yield len(asked) == 1  # free before the question, not after
        monkeypatch.setattr(moving, "held", taken)
        code, out = main(fake, *SETUP, "--replace")
        assert code == helper.REFUSED and "started meanwhile" in out
        assert load_config(here / "helper.json").helper == "Old"

    def test_replace_while_moving(self, fake, clone, sandbox_config_root):
        path = old_place(sandbox_config_root)
        data = json.loads(path.read_text())
        path.write_text(json.dumps({**data, "helper": "Old"}))
        code, out = main(fake, *SETUP, "--replace")
        assert code == 0, out
        assert load_config(folder(sandbox_config_root)
                           / "helper.json").helper == "Sai"

    def test_forget_old_names_the_old_project(self, fake, clone,
                                              sandbox_config_root):
        old_place(sandbox_config_root, "owner/gone")
        write_config(folder(sandbox_config_root) / "helper.json",
                     Config("owner/project", "Sai", frozenset({OPERATOR[0]}),
                            ("SecretWord",), HELPER[0]))
        code, out = main(fake, *SETUP, "--forget-old")
        assert code == 0, out
        assert "owner/gone's files move aside" in out
        assert "Moved aside: owner/gone's files" in out
        assert "SecretWord" not in out

    def test_a_half_move_is_told_in_a_clone_with_no_line(
            self, fake, clone, sandbox_config_root):
        from tigerharness.helpers import moving
        root = sandbox_config_root
        old_place(root)
        (root / "working").mkdir()
        (folder(root)).mkdir(parents=True)
        (folder(root) / project.MOVING).write_text("")
        os.rename(root / "working", folder(root) / "working")
        (root / "working").write_text(moving.PLAIN)
        code, out = main(fake, "where")
        assert code == helper.REFUSED and "stopped halfway" in out
        code, out = main(fake, "notebook", "after")
        assert code == helper.REFUSED and "stopped halfway" in out
        assert main(fake, *SETUP)[0] == 0

    def test_two_trust_files_are_told_in_a_clone_with_no_line(
            self, fake, clone, sandbox_config_root):
        old_place(sandbox_config_root)
        old_place(folder(sandbox_config_root))
        code, out = main(fake, "where")
        assert code == helper.REFUSED and "and one in" in out

    def test_a_working_link_stops_the_move(self, fake, clone,
                                           sandbox_config_root, tmp_path):
        old_place(sandbox_config_root)
        (tmp_path / "elsewhere").mkdir()
        (sandbox_config_root / "working").symlink_to(tmp_path / "elsewhere")
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "is a link" in out

    def test_a_move_that_fails_says_to_run_setup_again(
            self, fake, clone, sandbox_config_root, monkeypatch):
        from tigerharness.helpers import moving
        old_place(sandbox_config_root)

        def fails(root, into, marker=True):
            raise FileExistsError("x is there already")
        monkeypatch.setattr(moving, "move", fails)
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "run setup again" in out

    def test_a_note_that_cannot_be_written_refuses(self, tmp_path):
        (tmp_path / helper.HELD).mkdir()
        with pytest.raises(SetupError, match="cannot be written"):
            helper._told(tmp_path, [(4, 1)])

    def test_an_unreadable_other_file_names_no_project(self, tmp_path):
        bad = project.folder("o/bad", tmp_path)
        bad.mkdir(parents=True)
        (bad / "helper.json").write_text("{")
        with pytest.raises(SetupError) as raised:
            project.other_words(tmp_path / "x.json", tmp_path)
        assert "o/bad" not in str(raised.value)
        assert str(tmp_path) not in str(raised.value)

    def test_an_old_git_without_show_scope_refuses(self):
        def old_git(argv, **kw):
            return subprocess.CompletedProcess(argv, 129, "", "unknown")
        with pytest.raises(SetupError, match="needs 2.31 or later"):
            helper._hook_target(old_git)

    def test_one_full_stop(self, fake, clone, tmp_path):
        assert main(fake, *SETUP)[0] == 0
        git(clone, "config", "core.hooksPath", "hooks")
        code, out = main(fake, "check", "1")
        assert code == helper.HOOK and ".." not in out

    def test_another_hook_that_runs_the_scan_is_used(self, fake, clone):
        hook = clone / ".git" / "hooks" / "pre-push"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f"#!/bin/sh\n{helper.scan_line()} || exit 1\n"
                        f"npx lint\n")
        hook.chmod(0o755)
        code, out = main(fake, *SETUP)
        assert code == 0 and "runs the scan already" in out
        assert hook.read_text().endswith("npx lint\n")
        order(fake, 1)
        assert main(fake, "check", "1")[0] == 0
        hook.write_text("#!/bin/sh\nnpx lint\n")
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "another hook" in out


@pytest.mark.parametrize("lines, runs", [
    # The three forms of docs/add-a-computer.md, step 5.
    (["exec {scan}"], True),
    (["#!/bin/sh", "# a note", "", "  {scan} || exit 1", "npx lint"], True),
    (["refs=$(cat)", "printf '%s\\n' \"$refs\" | {scan} || exit 1",
      "npx lint"], True),
    # Anything else.
    (["{scan}"], False),
    (["{scan} || exit"], False),
    (["{scan} || exit $?"], False),
    (["{scan} || exit 256"], False),
    (["{scan} || true"], False),
    (["{scan}", "npx lint"], False),
    (["# {scan} || exit 1"], False),
    (["exit 0", "{scan} || exit 1"], False),
    (["exec true", "{scan} || exit 1"], False),
    (["true || {scan} || exit 1"], False),
    (["true | {scan} || exit 1"], False),
    (['. "$(dirname "$0")/h"', "{scan} || exit 1"], False),
    (['[ "$HUSKY" = "0" ] && exit 0', "{scan} || exit 1"], False),
    (["x() {", "exit 0", "}", "{scan} || exit 1"], False),
    (["{scan} || exit 1 \\", "&& true"], False),
    (["refs=$(cat)", "{scan} || exit 1"], False),
    (["input=$(cat)", "refs=$(cat)",
      "printf '%s\\n' \"$refs\" | {scan} || exit 1"], False),
    (["refs=$(cat)", "refs=$(cat)",
      "printf '%s\\n' \"$refs\" | {scan} || exit 1"], False),
    (["RANDOM=$(cat)", "printf '%s\\n' \"$RANDOM\" | {scan} || exit 1"],
     False),
    (["refs=\"$(cat)\"", "printf '%s\\n' \"$refs\" | {scan} || exit 1"],
     False),
    (["\f# ; exit 0", "{scan} || exit 1"], False),
    (["{scan} || exit 1\r"], False),
    (["\u2028{scan} || exit 1"], False),
    ([], False),
    # The #! line: /bin/sh, by name or through env, or none.
    (["#!/usr/bin/env sh", "{scan} || exit 1"], True),
    (["# no #! line: git runs it with /bin/sh", "{scan} || exit 1"], True),
    (["#!/bin/true", "{scan} || exit 1"], False),
    (["#!/bin/sh -n", "{scan} || exit 1"], False),
    (["#!/bin/bash", "{scan} || exit 1"], False),
    (["#!/bin/sh ", "{scan} || exit 1"], False),
])
def test_runs_scan(lines, runs):
    text = "\n".join(lines).replace("{scan}", helper.scan_line())
    assert helper.runs_scan(text) is runs


def old_helper(path: Path, account: int, name: str = "Old") -> None:
    """A trust file of another helper of the project, *name*."""
    write_config(path, Config("owner/project", name,
                              frozenset({OPERATOR[0]}), (), account))


class TestReviewTwo:
    """What the second review round of build step 1 found."""

    def test_a_shared_hooks_folder_named_locally_is_refused(
            self, fake, clone, tmp_path, monkeypatch):
        shared = tmp_path / "shared"
        shared.mkdir()
        (shared / "pre-push").write_text(
            f"#!/bin/sh\n{helper.scan_line()} || exit 1\n")
        (shared / "pre-push").chmod(0o755)
        home = tmp_path / "home"
        home.mkdir()
        (home / ".gitconfig").write_text(f"[core]\n\thooksPath = {shared}\n")
        monkeypatch.setenv("HOME", str(home))
        git(clone, "config", "--local", "core.hooksPath", str(shared))
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "for every repository" in out

    def test_a_home_relative_hooks_path_reads_as_git_reads_it(
            self, fake, clone, tmp_path, monkeypatch):
        home = tmp_path / "home"
        (home / "hooks").mkdir(parents=True)
        (home / "hooks" / "pre-push").write_text(
            f"#!/bin/sh\n{helper.scan_line()} || exit 1\n")
        (home / "hooks" / "pre-push").chmod(0o755)
        monkeypatch.setenv("HOME", str(home))
        git(clone, "config", "--local", "core.hooksPath", "~/hooks")
        code, out = main(fake, *SETUP)
        assert code == 0 and "runs the scan already" in out

    def test_git_s_own_words_when_it_fails(self):
        def failing(argv, **kw):
            return subprocess.CompletedProcess(argv, 128, "",
                                               "failed to expand user dir")
        with pytest.raises(SetupError, match="failed to expand user dir"):
            helper._hook_target(failing)

    def test_a_shared_folder_that_cannot_be_read_refuses(self):
        def failing(argv, **kw):
            code = 0 if "--show-scope" in argv else 128
            return subprocess.CompletedProcess(
                argv, code, b"local\0/h\0" if code == 0 else b"", b"bad")
        with pytest.raises(SetupError, match="--global --get"):
            helper._hook_target(failing)

    def test_a_git_that_hangs_refuses(self):
        def hangs(argv, **kw):
            if "--show-scope" in argv:
                return subprocess.CompletedProcess(argv, 0, b"local\0/h\0",
                                                   b"")
            raise subprocess.TimeoutExpired(argv, 1)
        with pytest.raises(SetupError, match="did not finish"):
            helper._hook_target(hangs)

    def test_wait_reads_the_hook_s_commands(self, fake, clone):
        assert main(fake, *SETUP)[0] == 0
        order(fake, 1)
        hook = clone / ".git" / "hooks" / "pre-push"
        hook.write_text(helper.HOOK_HEAD + f"exit 0\nexec {helper.scan_line()}\n")
        assert main(fake, "check", "1")[0] == helper.HOOK

    @pytest.mark.parametrize("account", [0, 4242])
    def test_replace_when_the_old_account_cannot_be_read(
            self, fake, clone, sandbox_config_root, account):
        here = folder(sandbox_config_root)
        old_helper(here / "helper.json", account)
        # No lease: nothing to read, and GitHub is not asked.
        assert main(fake, *SETUP, "--replace")[0] == 0
        assert not any("/user/" in c for c in fake.calls)
        old_helper(here / "helper.json", account)
        path = lease(here / "working", 4, pid=dead_pid())
        code, out = main(fake, *SETUP, "--replace")
        assert code == helper.REFUSED and "cannot be read" in out
        assert str(path) in out
        lease(here / "working", 4, finished=True)
        assert main(fake, *SETUP, "--replace")[0] == 0

    def test_replace_asks_github_for_the_old_account_once(
            self, fake, clone, sandbox_config_root):
        here = folder(sandbox_config_root)
        old_helper(here / "helper.json", STRANGER[0])
        order(fake, 4, "Old", STRANGER[0])
        fake.comment(4, STRANGER[0], mark(helper.RETURNED_HEAD, "Old"))
        lease(here / "working", 4, pid=os.getpid())
        assert main(fake, *SETUP, "--replace")[0] == 0
        assert sum(c.endswith(f"/user/{STRANGER[0]}")
                   for c in fake.calls) == 1

    def test_replace_refuses_while_a_wait_runs(self, fake, clone,
                                               sandbox_config_root):
        here = folder(sandbox_config_root)
        old_helper(here / "helper.json", HELPER[0])
        with open(here / "helper.lock", "a") as fh:
            helper.fcntl.flock(fh, helper.fcntl.LOCK_EX)
            code, out = main(fake, *SETUP, "--replace")
        assert code == helper.REFUSED and "stop the helper's loop" in out

    def test_replace_refuses_a_linked_working(self, fake, clone,
                                              sandbox_config_root, tmp_path):
        here = folder(sandbox_config_root)
        old_helper(here / "helper.json", HELPER[0])
        (tmp_path / "w").mkdir()
        (here / "working").symlink_to(tmp_path / "w")
        code, out = main(fake, *SETUP, "--replace")
        assert code == helper.REFUSED and "is a link" in out

    def test_replace_checks_before_the_question_without_writing(
            self, fake, clone, sandbox_config_root):
        here = folder(sandbox_config_root)
        old_helper(here / "helper.json", HELPER[0])
        order(fake, 4, "Old")
        fake.comment(4, HELPER[0], mark(helper.RETURNED_HEAD, "Old"))
        path = lease(here / "working", 4, pid=os.getpid())
        before = path.read_text()
        code, out = main(fake, *SETUP, "--replace", ask=lambda q: "n")
        assert code != 0
        assert path.read_text() == before  # not marked: the answer was no

    def test_an_order_taken_while_the_question_waits_stops_the_move(
            self, fake, clone, sandbox_config_root):
        """The old helper, of another account, takes an order while the
        Operator reads the question: the files neither move nor is the
        helper replaced."""
        root = sandbox_config_root
        path = old_place(root)
        data = json.loads(path.read_text())
        path.write_text(json.dumps({**data, "helper": "Old",
                                    "account": STRANGER[0]}))

        def meanwhile(question):
            order(fake, 7, "Old", STRANGER[0])
            lease(root / "working", 7, pid=os.getpid())
            return "y"
        code, out = main(fake, *SETUP, "--replace", ask=meanwhile)
        assert code == helper.REFUSED and "issue #7" in out
        assert (root / "helper.json").exists()
        assert not (folder(root) / "helper.json").exists()

    def test_an_order_taken_while_the_question_waits_stops_replace(
            self, fake, clone, sandbox_config_root):
        here = folder(sandbox_config_root)
        old_helper(here / "helper.json", HELPER[0])

        def meanwhile(question):
            order(fake, 7, "Old")
            lease(here / "working", 7, pid=os.getpid())
            return "y"
        code, out = main(fake, *SETUP, "--replace", ask=meanwhile)
        assert code == helper.REFUSED and "issue #7" in out
        assert load_config(here / "helper.json").helper == "Old"

    def test_a_deleted_issue_ends_its_lease(self, fake, clone,
                                            sandbox_config_root):
        assert main(fake, *SETUP)[0] == 0
        here = folder(sandbox_config_root)
        lease(here / "working", 99, pid=os.getpid(),
              session="s9")  # no such issue
        fake.issue(5, OPERATOR[0], f"{mark(ORDER_HEAD, 'Sai')}\nDo it.\n"
                   f"{ORDER_END}")
        code, out = main(fake, "take", "5")
        assert code == 0, out
        ended = json.loads((here / "working" / "issue-99.json").read_text())
        # Who held it stays named: its session, checking later, is told
        # that the order went on without it.
        assert (ended["finished"], ended["pid"], ended["session"]) == (
            True, os.getpid(), "s9")

    def test_an_issue_too_long_to_read_ends_its_lease(
            self, fake, clone, sandbox_config_root, monkeypatch):
        """Its order can be neither checked nor returned (ADR 0015, rule
        6): it holds the project no longer."""
        assert main(fake, *SETUP)[0] == 0
        here = folder(sandbox_config_root)
        fake.issue(7, OPERATOR[0], f"{mark(ORDER_HEAD, 'Sai')}\nOld.\n"
                   f"{ORDER_END}")
        for n in range(6):
            fake.comment(7, STRANGER[0], f"comment {n}")
        lease(here / "working", 7, pid=os.getpid())
        fake.issue(5, OPERATOR[0], f"{mark(ORDER_HEAD, 'Sai')}\nDo it.\n"
                   f"{ORDER_END}")
        monkeypatch.setattr(github, "PER_PAGE", 2)
        monkeypatch.setattr(github, "MAX_PAGES", 3)
        code, out = main(fake, "take", "5")
        assert code == 0, out
        assert json.loads((here / "working" / "issue-7.json")
                          .read_text())["finished"] is True

    def test_a_pull_request_goes_to_the_projects_base(self, fake, clone,
                                                      tmp_path):
        assert main(fake, *SETUP, "--base", "release")[0] == 0
        body = tmp_path / "body.md"
        body.write_text("What changed.")
        code, out = main(fake, "pr", "--title", "T", "--head", "helper/x",
                         "--body-file", str(body))
        assert code == 0, out
        assert fake.prs[1]["base"] == "release"

    def test_forget_old_over_a_half_move_refuses(self, fake, clone,
                                                 sandbox_config_root):
        root = sandbox_config_root
        old_place(root, "owner/gone")
        gone = project.folder("owner/gone", root)
        gone.mkdir(parents=True)
        (gone / project.MOVING).write_text("")
        code, out = main(fake, *SETUP, "--forget-old")
        assert code == helper.REFUSED and "stopped halfway" in out

    def test_one_trust_file_is_not_called_two(self, fake, clone,
                                              sandbox_config_root):
        old_place(sandbox_config_root)
        git(clone, "config", "--local", project.PROJECT_KEY, "owner/project")
        code, out = main(fake, "schedule")
        assert code == helper.REFUSED and "and one in" not in out

    def test_an_unreadable_folder_is_not_skipped(self, tmp_path):
        other = project.folder("o/other", tmp_path)
        write_config(other / "helper.json",
                     Config("o/other", "Sai", frozenset({1}), ("Zebra",)))
        other.chmod(0)
        try:
            with pytest.raises(SetupError) as raised:
                project.other_words(tmp_path / "x.json", tmp_path)
        finally:
            other.chmod(0o700)
        assert str(raised.value) == project.UNREAD
        owner = other.parent
        owner.chmod(0)
        try:
            with pytest.raises(SetupError) as raised:
                project.other_words(tmp_path / "x.json", tmp_path)
        finally:
            owner.chmod(0o700)
        assert str(raised.value) == project.UNREAD

    def test_an_unreadable_file_is_not_skipped(self, tmp_path):
        other = project.folder("o/other", tmp_path)
        write_config(other / "helper.json",
                     Config("o/other", "Sai", frozenset({1}), ("Zebra",)))
        (other / "helper.json").chmod(0)
        try:
            with pytest.raises(SetupError, match="cannot be read"):
                project.other_words(tmp_path / "x.json", tmp_path)
        finally:
            (other / "helper.json").chmod(0o600)


def executable(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


class TestReviewThree:
    """What the third review round of build step 1 found."""

    def scan_hook(self, folder: Path) -> Path:
        return executable(folder / "pre-push",
                          f"#!/bin/sh\n{helper.scan_line()} || exit 1\n")

    def home(self, tmp_path, monkeypatch, hooks: str) -> Path:
        home = tmp_path / "home"
        home.mkdir()
        (home / ".gitconfig").write_text(f"[core]\n\thooksPath = {hooks}\n")
        monkeypatch.setenv("HOME", str(home))
        return home

    def test_a_shared_folder_named_with_a_tilde(self, fake, clone, tmp_path,
                                               monkeypatch):
        home = self.home(tmp_path, monkeypatch, "~/shared")
        self.scan_hook(home / "shared")
        git(clone, "config", "--local", "core.hooksPath",
            str(home / "shared"))
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "for every repository" in out

    def test_a_shared_folder_named_through_a_link(self, fake, clone,
                                                  tmp_path, monkeypatch):
        shared = tmp_path / "shared"
        self.scan_hook(shared)
        self.home(tmp_path, monkeypatch, str(shared))
        (tmp_path / "link").symlink_to(shared)
        git(clone, "config", "--local", "core.hooksPath",
            str(tmp_path / "link"))
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "for every repository" in out

    def test_a_relative_user_wide_folder_is_each_clone_s_own(
            self, fake, clone, tmp_path, monkeypatch):
        self.home(tmp_path, monkeypatch, ".githooks")
        self.scan_hook(clone / ".githooks")
        git(clone, "config", "--local", "core.hooksPath",
            str(clone / ".githooks"))
        code, out = main(fake, *SETUP)
        assert code == 0 and "runs the scan already" in out

    def test_a_local_folder_that_is_not_there(self, fake, clone, tmp_path,
                                              monkeypatch):
        self.scan_hook(tmp_path / "shared")
        self.home(tmp_path, monkeypatch, str(tmp_path / "shared"))
        git(clone, "config", "--local", "core.hooksPath",
            str(tmp_path / "missing"))
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "chmod +x" in out

    @pytest.mark.parametrize("scope", ["worktree", "command"])
    def test_a_scope_of_its_own(self, scope):
        def shown(argv, **kw):
            return subprocess.CompletedProcess(argv, 0,
                                               f"{scope}\0/h\0".encode(), b"")
        target, problem, write = helper._hook_target(shown)
        assert "remove it" in problem and not write
        assert ("--worktree --unset" in problem) is (scope == "worktree")

    def test_a_hook_git_may_not_execute_is_not_the_scan(self, fake, clone):
        assert main(fake, *SETUP)[0] == 0
        order(fake, 1)
        assert main(fake, "check", "1")[0] == 0
        (clone / ".git" / "hooks" / "pre-push").chmod(0o644)
        code, out = main(fake, "check", "1")
        assert code == helper.HOOK and "not executable" in out
        assert main(fake, *SETUP)[0] == 0  # written again, executable
        assert main(fake, "check", "1")[0] == 0

    def test_another_tool_s_hook_git_may_not_execute(self, fake, clone):
        hook = self.scan_hook(clone / ".git" / "hooks")
        hook.chmod(0o644)
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "chmod +x" in out

    def test_an_unreadable_lease_names_its_file(self, fake, clone,
                                                sandbox_config_root):
        here = folder(sandbox_config_root)
        old_helper(here / "helper.json", HELPER[0])
        (here / "working").mkdir()
        (here / "working" / "issue-4.json").write_text("{")
        code, out = main(fake, *SETUP, "--replace")
        assert code == helper.REFUSED and "cannot be read" in out
        assert str(here / "working" / "issue-4.json") in out

    def test_a_dangling_owner_link_holds_no_project(self, tmp_path):
        (tmp_path / "projects").mkdir()
        (tmp_path / "projects" / "gone").symlink_to(tmp_path / "nowhere")
        assert project.other_words(tmp_path / "x.json", tmp_path) == ()

    def test_a_shared_folder_named_in_another_case(self, fake, clone,
                                                   tmp_path, monkeypatch):
        shared = tmp_path / "shared"
        self.scan_hook(shared)
        if not (tmp_path / "Shared").exists():
            pytest.skip("this disk tells cases apart")
        self.home(tmp_path, monkeypatch, str(tmp_path / "Shared"))
        git(clone, "config", "--local", "core.hooksPath", str(shared))
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "for every repository" in out

    @pytest.mark.parametrize("text", [
        "#!/bin/sh\n#\r{scan} || exit 1\nexit 0\n",
        "#!/bin/sh\n# note\r{scan} || exit 1\rnpx lint\r",
    ])
    def test_a_carriage_return_hides_no_scan(self, fake, clone, text):
        """Read byte for byte: Python's newlines would make a line of
        each carriage return, where the shell reads one comment."""
        executable(clone / ".git" / "hooks" / "pre-push",
                   text.replace("{scan}", helper.scan_line()))
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "another hook" in out

    def test_the_line_to_run_is_quoted(self):
        assert "chmod +x '/a b/pre-push'" in helper._add_by_hand(
            Path("/a b/pre-push"))

    @pytest.mark.parametrize("end", [" ", "\t", "\r", "\n"])
    def test_a_hooks_path_read_as_git_reads_it(self, fake, clone, tmp_path,
                                               end):
        """Git keeps a last space, tab, carriage return or newline in the
        value, and looks for the hook there: so does the check."""
        self.scan_hook(tmp_path / "hooks")
        git(clone, "config", "--local", "core.hooksPath",
            f"{tmp_path / 'hooks'}{end}")
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "chmod +x" in out


class TestReviewSix:
    """What the sixth review round of build step 1 found: the check reads
    the folder git runs the hooks from, in every worktree."""

    def scan_hook(self, hooks: Path) -> Path:
        return executable(hooks / "pre-push",
                          f"#!/bin/sh\n{helper.scan_line()} || exit 1\n")

    def test_an_optional_value_git_skips_is_not_the_folder(
            self, fake, clone, tmp_path):
        """`git config --get` names the value before a last `:(optional)`
        one whose folder is missing; git runs .git/hooks."""
        self.scan_hook(tmp_path / "hooks")
        git(clone, "config", "--local", "core.hooksPath",
            str(tmp_path / "hooks"))
        assert main(fake, *SETUP)[0] == 0
        order(fake, 1)
        git(clone, "config", "--local", "--add", "core.hooksPath",
            f":(optional){tmp_path / 'missing'}")
        code, out = main(fake, "check", "1")
        assert code == helper.HOOK and "git runs the hooks from" in out

    def test_a_folder_whose_name_ends_in_a_space(self, fake, clone, tmp_path):
        self.scan_hook(tmp_path / "hooks ")
        git(clone, "config", "--local", "core.hooksPath",
            f"{tmp_path / 'hooks'} ")
        code, out = main(fake, *SETUP)
        assert code == 0 and "runs the scan already" in out

    @pytest.mark.parametrize("how", ["worktree", "branch"])
    def test_a_worktree_with_a_hooks_path_of_its_own(self, fake, clone,
                                                     tmp_path, how):
        """An order pushes from its worktree: check reads that one too."""
        assert main(fake, *SETUP)[0] == 0
        order(fake, 1)
        tree = clone / ".worktrees" / "issue-1"
        git(clone, "worktree", "add", "-q", "-b", "helper/issue-1", str(tree))
        if how == "worktree":
            git(clone, "config", "--local", "extensions.worktreeConfig",
                "true")
            git(tree, "config", "--worktree", "core.hooksPath",
                str(tmp_path / "other"))
        else:
            extra = tmp_path / "extra.gitconfig"
            extra.write_text(f"[core]\n\thooksPath = {tmp_path / 'other'}\n")
            git(clone, "config", "--local",
                "includeIf.onbranch:helper/**.path", str(extra))
        assert main(fake, "check", "1")[0] == helper.HOOK
        code, out = main(fake, "wait", "--minutes", "0")
        assert code == helper.REFUSED and f"in the worktree {tree}" in out
        # Read in the worktree itself, not in the clone's top.
        assert ("given in the worktree git config" in out) is (
            how == "worktree")

    def test_a_worktree_that_is_gone_pushes_nothing(self, fake, clone):
        assert main(fake, *SETUP)[0] == 0
        order(fake, 1)
        tree = clone / ".worktrees" / "issue-1"
        git(clone, "worktree", "add", "-q", "-b", "helper/issue-1", str(tree))
        shutil.rmtree(tree)
        assert main(fake, "check", "1")[0] == 0

    def test_setup_checks_what_it_wrote_in_every_worktree(self, fake, clone,
                                                          tmp_path):
        tree = clone / ".worktrees" / "issue-1"
        git(clone, "worktree", "add", "-q", "-b", "helper/issue-1", str(tree))
        git(clone, "config", "--local", "extensions.worktreeConfig", "true")
        git(tree, "config", "--worktree", "core.hooksPath",
            str(tmp_path / "other"))
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED
        assert "Written: .git/hooks/pre-push" in out
        assert f"not scanned yet: in the worktree {tree}" in out

    def test_a_shared_folder_whose_name_ends_in_a_space(
            self, fake, clone, tmp_path, monkeypatch):
        shared = Path(f"{tmp_path / 'hooks'} ")
        self.scan_hook(shared)
        home = tmp_path / "home"
        home.mkdir()
        git(clone, "config", "--file", str(home / ".gitconfig"),
            "core.hooksPath", str(shared))
        monkeypatch.setenv("HOME", str(home))
        git(clone, "config", "--local", "core.hooksPath", str(shared))
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "for every repository" in out

    def test_an_empty_hooks_path_is_refused(self, fake, clone):
        """Git reads it as the folder each hook runs from: no hook runs."""
        git(clone, "config", "--local", "core.hooksPath", "")
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "is relative" in out

    @pytest.mark.parametrize("fails", ["exit", "raise"])
    def test_a_hooks_folder_git_cannot_name_refuses(self, fails):
        def run(argv, **kw):
            if "config" in argv:
                return subprocess.CompletedProcess(argv, 1, b"", b"")
            if fails == "raise":
                raise OSError("gone")
            return subprocess.CompletedProcess(argv, 128, b"", b"not a repo")
        with pytest.raises(SetupError, match="rev-parse --git-path hooks"):
            helper._hook_target(run)


class TestReviewSeven:
    """What the seventh review round of build step 1 found: each worktree
    read in its own folder, and a worktree git cannot read."""

    def worktree(self, clone: Path) -> Path:
        tree = clone / ".worktrees" / "issue-1"
        git(clone, "worktree", "add", "-q", "-b", "helper/issue-1", str(tree))
        return tree

    def test_a_skipped_value_in_a_worktree_only(self, fake, clone, tmp_path):
        """The worktree's branch adds a last `:(optional)` value whose
        folder is missing: git runs .git/hooks there, not the scan."""
        executable(tmp_path / "hooks" / "pre-push",
                   f"#!/bin/sh\n{helper.scan_line()} || exit 1\n")
        git(clone, "config", "--local", "core.hooksPath",
            str(tmp_path / "hooks"))
        assert main(fake, *SETUP)[0] == 0
        order(fake, 1)
        extra = tmp_path / "extra.gitconfig"
        extra.write_text(
            f"[core]\n\thooksPath = :(optional){tmp_path / 'missing'}\n")
        git(clone, "config", "--local", "includeIf.onbranch:helper/**.path",
            str(extra))
        assert main(fake, "check", "1")[0] == 0  # no worktree on it yet
        tree = self.worktree(clone)
        code, out = main(fake, "check", "1")
        assert code == helper.HOOK
        assert f"in the worktree {tree}" in out
        assert "git runs the hooks from" in out

    @pytest.mark.parametrize("where", ["worktree", "subfolder"])
    def test_check_runs_in_a_worktree_or_a_subfolder(
            self, fake, clone, monkeypatch, where):
        """The order's sub-agent runs `check` from its worktree."""
        assert main(fake, *SETUP)[0] == 0
        order(fake, 1)
        tree = self.worktree(clone)
        here = tree if where == "worktree" else clone / "docs"
        here.mkdir(exist_ok=True)
        monkeypatch.chdir(here)
        code, out = main(fake, "check", "1")
        assert code == 0, out

    def test_a_worktree_git_cannot_read_is_named(self, fake, clone, tmp_path):
        assert main(fake, *SETUP)[0] == 0
        order(fake, 1)
        tree = tmp_path / "elsewhere"
        git(clone, "worktree", "add", "-q", "-b", "helper/issue-1", str(tree))
        (tree / ".git").unlink()
        code, out = main(fake, "check", "1")
        assert code == helper.HOOK
        assert f"in the worktree {tree}" in out and "git worktree" in out

    @pytest.mark.parametrize("breaks", ["worktree", "raises"])
    def test_the_move_ends_when_the_pushes_are_not_scanned_yet(
            self, fake, clone, sandbox_config_root, tmp_path, monkeypatch,
            breaks):
        """Setup that refuses after its writes still removes the move's
        marker: the move is done."""
        root = sandbox_config_root
        old_place(root)
        if breaks == "worktree":
            tree = self.worktree(clone)
            git(clone, "config", "--local", "extensions.worktreeConfig",
                "true")
            git(tree, "config", "--worktree", "core.hooksPath",
                str(tmp_path / "other"))
        else:
            def raises(run):
                raise SetupError("`git worktree list` failed: broken")
            monkeypatch.setattr(helper, "hook_problem", raises)
        code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "not scanned yet" in out
        assert "Moved: this project's files" in out
        assert not (folder(root) / project.MOVING).exists()
        assert main(fake, "where")[1] == f"{folder(root)}\n"

    def test_the_folder_here_that_git_cannot_read_raises(self):
        def run(argv, **kw):
            if "worktree" in argv:
                return subprocess.CompletedProcess(argv, 0, b"", b"")
            if "config" in argv:
                return subprocess.CompletedProcess(argv, 1, b"", b"")
            return subprocess.CompletedProcess(argv, 128, b"", b"not a repo")
        with pytest.raises(SetupError, match="rev-parse --git-path hooks"):
            helper.hook_problem(run)

    def test_a_worktree_in_a_folder_that_cannot_be_searched(
            self, fake, clone, tmp_path):
        """No one pushes from there; before 3.13 `Path.is_dir` raised."""
        assert main(fake, *SETUP)[0] == 0
        order(fake, 1)
        locked = tmp_path / "locked"
        git(clone, "worktree", "add", "-q", "-b", "helper/issue-1",
            str(locked / "issue-1"))
        locked.chmod(0)
        try:
            code, out = main(fake, "check", "1")
        finally:
            locked.chmod(0o755)
        assert code == 0, out


class Hung(BaseException):
    """Raised by :func:`no_hang`'s alarm: no ``except OSError`` (nor
    ``Exception``) in the code under test takes it for a failed read and
    goes on to the next one, which would then hang with no alarm left."""


@contextlib.contextmanager
def no_hang(seconds: int = 10):
    """Fail, never hang: a main-thread alarm stops a blocked read."""
    def stop(*_):
        raise Hung("it hung")
    old = signal.signal(signal.SIGALRM, stop)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


class TestPlantedFiles:
    """Review round 1 of the merge onto develop: the Operator's commands
    run outside the sandbox, and write where a session can write."""

    def test_replace_never_writes_through_a_link_at_a_lease_name(
            self, fake, clone, sandbox_config_root, tmp_path):
        """`setup --replace` marks an ended order's lease finished. Its
        file aside once had a name known in advance (the process number),
        where a session could plant a link to the Operator's files."""
        here = folder(sandbox_config_root)
        write_config(here / "helper.json",
                     Config("owner/project", "Old", frozenset({OPERATOR[0]}),
                            (), HELPER[0]))
        order(fake, 4, "Old", HELPER[0])
        fake.comment(4, HELPER[0], mark(helper.RETURNED_HEAD, "Old"))
        working = here / "working"
        lease(working, 4, pid=dead_pid(), session="$(true)")
        victim = tmp_path / "victim"
        victim.write_text("as it was\n")
        (working / f".issue-4.json.{os.getpid()}").symlink_to(victim)
        code, out = main(fake, *SETUP, "--replace")
        assert code == 0, out
        assert victim.read_text() == "as it was\n"
        lease_file = working / "issue-4.json"
        assert not lease_file.is_symlink()
        assert json.loads(lease_file.read_text())["finished"] is True

    @pytest.mark.parametrize("kind", ["link", "pipe", "hard link",
                                      "linked folder"])
    def test_the_exclude_file_is_a_plain_file_of_the_clone(
            self, clone, tmp_path, kind):
        """Setup appends to it, and a session may write `.git/info/`."""
        info = clone / ".git" / "info"
        info.mkdir(exist_ok=True)
        exclude = info / "exclude"
        exclude.unlink(missing_ok=True)
        victim = tmp_path / "victim"
        victim.write_text("as it was\n")
        if kind == "link":
            exclude.symlink_to(victim)
        elif kind == "pipe":
            os.mkfifo(exclude)
        elif kind == "hard link":
            os.link(victim, exclude)
        else:
            shutil.rmtree(info)
            elsewhere = tmp_path / "elsewhere"
            elsewhere.mkdir()
            info.symlink_to(elsewhere)
        with no_hang(), pytest.raises(SetupError, match="not a plain file"):
            project.exclude(clone)
        assert victim.read_text() == "as it was\n"
        if kind == "linked folder":
            assert not (tmp_path / "elsewhere" / "exclude").exists()

    def test_the_hook_scan_from_a_worktree_reads_the_clone(
            self, fake, clone, monkeypatch):
        """Git sets GIT_DIR for a pre-push hook it runs from a worktree,
        and GIT_DIR wins over `git -C`: the scan read the worktree's
        commit where it meant the clone's (measured with git 2.56)."""
        assert main(fake, *SETUP)[0] == 0
        git(clone, "commit", "-q", "--allow-empty", "-m", "base")
        tree = clone / ".worktrees" / "issue-1"
        git(clone, "worktree", "add", "-q", str(tree), "-b", "helper/issue-1")
        git(clone, "add", "-f", ".claude/settings.local.json")
        git(clone, "commit", "-q", "-m", "the clone's commit tracks it")
        monkeypatch.setattr(notebook, "clone_root", REAL_CLONE_ROOT)
        monkeypatch.chdir(tree)
        monkeypatch.setenv("GIT_DIR", str(clone / ".git" / "worktrees"
                                          / "issue-1"))
        monkeypatch.setattr(sys, "stdin", io.StringIO(""))
        code, out = main(fake, "scan", "--pre-push", "origin",
                         "https://github.com/helper/project.git")
        assert code == helper.REFUSED
        assert "tracks .claude/settings.local.json" in out


#: A file of the Operator's that a session must never get a copy of.
KEY = "PRIVATE KEY 7f3a\n"


class TestPlantedFilesRound2:
    """Review round 2 of the merge onto develop: the writers and readers
    the first round's fixes did not reach."""

    @staticmethod
    def plant(clone: Path, tmp_path: Path, kind: str) -> Path:
        """The clone's exclude file made *kind*; the key it may point to."""
        key = tmp_path / "id_key"
        key.write_text(KEY)
        info = clone / ".git" / "info"
        info.mkdir(exist_ok=True)
        exclude = info / "exclude"
        exclude.unlink(missing_ok=True)
        if kind == "link":
            exclude.symlink_to(key)
        elif kind == "pipe":
            os.mkfifo(exclude)
        elif kind == "linked folder":
            shutil.rmtree(info)
            (tmp_path / "elsewhere").mkdir()
            info.symlink_to(tmp_path / "elsewhere")
        else:  # the clone's whole git folder, through a link
            moved = tmp_path / "git-folder"
            (clone / ".git").rename(moved)
            (clone / ".git").symlink_to(moved)
            (moved / "info" / "exclude").unlink(missing_ok=True)
        return key

    @staticmethod
    def leaked(clone: Path) -> list[Path]:
        """The plain files of the clone that hold the key."""
        return [path for path in clone.rglob("*")
                if path.is_file() and not path.is_symlink()
                and KEY.strip() in path.read_text(errors="replace")]

    @pytest.mark.parametrize("config", [False, True])
    @pytest.mark.parametrize("kind", ["link", "pipe", "linked folder",
                                      "linked git folder"])
    def test_setup_copies_nothing_through_the_exclude_file(
            self, fake, clone, tmp_path, kind, config):
        """`sandbox.write` read the exclude file through a link a session
        planted, and wrote what it read into the clone, an SSH key too,
        before the safe writer ran; a pipe there hung setup. In the clone
        and with --config alike."""
        key = self.plant(clone, tmp_path, kind)
        given = ("--config", str(tmp_path / "c" / "helper.json"))
        with no_hang():
            code, out = main(fake, *(given if config else ()), *SETUP)
        assert code == helper.REFUSED, out
        assert ("not a plain file" if kind != "linked git folder"
                else "not in a .git folder of the clone") in out
        assert key.read_text() == KEY
        assert not (tmp_path / "elsewhere" / "exclude").exists()
        assert not (tmp_path / "git-folder" / "info" / "exclude").exists()
        # Refused before the settings are written: nothing half done.
        assert not sandbox.settings_path(clone).exists()
        assert self.leaked(clone) == []

    def test_with_config_the_lines_are_added_as_before(self, fake, clone,
                                                       tmp_path):
        exclude = clone / ".git" / "info" / "exclude"
        exclude.write_text("# git's own")
        given = ("--config", str(tmp_path / "c" / "helper.json"))
        for _ in range(2):
            assert main(fake, *given, *SETUP)[0] == 0
            assert exclude.read_text() == (
                "# git's own\n/.claude/settings.local.json\n"
                "/.claude/worktrees/\n/.uv-cache/\n")

    @pytest.mark.parametrize("kind", ["pipe", "link", "endless",
                                      "too long"])
    def test_a_note_a_session_planted_is_never_read_whole(self, tmp_path,
                                                          kind):
        """The Operator's commands (`setup --replace`, the move, `return`)
        read the leases and the roll call's note in `working/`, which a
        session writes: a pipe hung them, and a link to /dev/zero took
        all the memory it could."""
        note = tmp_path / "issue-4.json"
        real = tmp_path / "real.json"
        real.write_text(json.dumps({"issue": 4, "take": 1, "pid": 1,
                                    "session": "s"}))
        if kind == "pipe":
            os.mkfifo(note)
        elif kind == "link":
            note.symlink_to(real)
        elif kind == "endless":
            note.symlink_to("/dev/zero")
        else:
            note.write_text(json.dumps({"issue": 4, "take": 1, "pid": 1,
                                        "pad": "x" * helper.NOTE_MAX}))
        with no_hang():
            with pytest.raises((OSError, ValueError)):
                helper.read_note(note)
            assert helper.lease_state(note, 1) == "alive"
            assert helper._lease_take(note) is None
            assert helper._held_by(note) == {}

    def test_a_note_read_is_the_note(self, tmp_path):
        note = tmp_path / "issue-4.json"
        assert pytest.raises(FileNotFoundError, helper.read_note, note)
        helper.write_lease(note, {"issue": 4})
        assert helper.read_note(note) == {"issue": 4}

    def test_the_roll_calls_note_as_a_pipe_holds_nothing(self, fake,
                                                         tmp_path):
        working = tmp_path / "working"
        working.mkdir()
        os.mkfifo(working / "roll-call.json")
        cfg = Config("owner/project", "Sai", frozenset({OPERATOR[0]}), (),
                     HELPER[0])
        ctx = helper.Context(cfg, github.GitHub(TOKEN, fake.url),
                             io.StringIO(), HELPER[0], working=working)
        with no_hang():
            helper.roll_call(ctx, "waiting", (), once_a_day=True)

    @pytest.mark.parametrize("kind", ["pipe", "dangling link"])
    def test_the_move_opens_no_watch_lock_a_session_planted(
            self, fake, clone, sandbox_config_root, tmp_path, kind):
        """A pipe hung the move; a link made a file where it pointed."""
        root = sandbox_config_root
        old_place(root)
        working = root / "working"
        working.mkdir()
        lock = working / "watch-4.lock"
        made = tmp_path / "made-here"
        if kind == "pipe":
            os.mkfifo(lock)
        else:
            lock.symlink_to(made)
        with no_hang():
            code, out = main(fake, *SETUP)
        assert code == helper.REFUSED and "cannot be opened as a lock" in out
        assert not made.exists()
        lock.unlink()
        assert main(fake, *SETUP)[0] == 0

    @pytest.mark.parametrize("kind", ["pipe", "pipe being read", "link"])
    def test_a_lock_is_a_plain_file(self, tmp_path, kind):
        lock = tmp_path / "helper-take.lock"
        made = tmp_path / "made-here"
        reader = None
        if kind.startswith("pipe"):
            os.mkfifo(lock)
            if kind == "pipe being read":  # opened then: not a plain file
                reader = os.open(lock, os.O_RDONLY | os.O_NONBLOCK)
        else:
            lock.symlink_to(made)
        try:
            with no_hang(), pytest.raises(OSError):
                helper.lock_file(lock)
        finally:
            if reader is not None:
                os.close(reader)
        assert not made.exists()

    def test_return_gives_back_what_check_sent_back(self, fake, clone,
                                                    monkeypatch):
        """`check` ends with exit 6 when a commit tracks the settings
        file, and the session gives the order back: `return` refused for
        the same reason, and the order stayed taken, holding the
        project."""
        monkeypatch.setattr(helper, "detach", lambda argv: None)
        assert main(fake, *SETUP)[0] == 0
        fake.issue(4, OPERATOR[0],
                   f"{mark(ORDER_HEAD, 'Sai')}\nDo it.\n{ORDER_END}")
        assert main(fake, "take", "4")[0] == 0
        git(clone, "add", "-f", ".claude/settings.local.json")
        assert main(fake, "check", "4")[0] == helper.HOOK
        code, out = main(fake, "return", "4", "--why",
                         "this clone is not as setup left it")
        assert code == 0, out
        assert fake.posted(4)[-1].startswith(
            mark(helper.RETURNED_HEAD, "Sai"))


def plant(path: Path, kind: str, target: Path) -> None:
    """Something else than a plain file at *path*: a link to *target*
    (made first for ``link``), a pipe or a folder."""
    if kind == "dangling link":
        path.symlink_to(target)
    elif kind == "link":
        target.write_text("as it was\n")
        os.utime(target, (1, 1))
        path.symlink_to(target)
    elif kind == "pipe":
        os.mkfifo(path)
    else:
        path.mkdir()


def unplant(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        path.rmdir()
    else:
        path.unlink()


class TestPlantedFilesRound3:
    """Review round 3 of the merge onto develop: the locks setup makes, a
    lock no command can open, and the clone's ``.claude`` folder; the
    sandbox lets a session write each of them, or the folder they are
    in."""

    @pytest.mark.parametrize("name", ["helper.lock", "helper-take.lock"])
    @pytest.mark.parametrize("kind", ["dangling link", "link", "pipe",
                                      "folder"])
    def test_setup_makes_no_lock_through_a_link(
            self, fake, clone, sandbox_config_root, tmp_path, name, kind):
        """Setup touched the locks: through a link it made a file where
        the link pointed, or changed that file's times. Now it refuses,
        before the notebook and the settings are made."""
        here = folder(sandbox_config_root)
        here.mkdir(parents=True)
        target = tmp_path / "target"
        plant(here / name, kind, target)
        with no_hang():
            code, out = main(fake, *SETUP)
        assert code == helper.REFUSED, out
        assert f"{here / name} cannot be opened as a lock" in out
        assert (target.read_text() == "as it was\n"
                and target.stat().st_mtime == 1) if kind == "link" else (
            not target.exists())
        assert not sandbox.settings_path(clone).exists()
        assert not notebook.default_folder("owner/project").exists()
        assert not (here / "helper.json").exists()
        unplant(here / name)
        assert main(fake, *SETUP)[0] == 0
        assert (here / name).is_file() and not (here / name).is_symlink()

    @pytest.mark.parametrize("name", ["helper.lock", "helper-take.lock"])
    @pytest.mark.parametrize("kind", ["dangling link", "pipe"])
    def test_the_old_places_lock_is_a_refusal(
            self, fake, clone, sandbox_config_root, tmp_path, name, kind):
        """The move holds both of the old place's locks: one that is a
        link or a pipe raised out of `main`."""
        old_place(sandbox_config_root)
        made = tmp_path / "made-here"
        plant(sandbox_config_root / name, kind, made)
        with no_hang():
            code, out = main(fake, *SETUP)
        assert code == helper.REFUSED, out
        assert "cannot be opened as a lock" in out and not made.exists()
        assert not (folder(sandbox_config_root) / "helper.json").exists()
        unplant(sandbox_config_root / name)
        assert main(fake, *SETUP)[0] == 0

    @pytest.mark.parametrize("command", [
        ("setup", *SETUP[1:], "--replace"), ("take", "4"),
        ("wait", "--minutes", "0")])
    def test_a_linked_lock_is_a_refusal(self, fake, clone,
                                        sandbox_config_root, tmp_path,
                                        command):
        """`setup --replace` (of another helper), `take` and `wait` open
        a lock in the project's folder: through a link, each raised out
        of `main`."""
        assert main(fake, *SETUP)[0] == 0
        fake.issue(4, OPERATOR[0],
                   f"{mark(ORDER_HEAD, 'Sai')}\nDo it.\n{ORDER_END}")
        here = folder(sandbox_config_root)
        if command[0] == "setup":
            write_config(here / "helper.json",
                         Config("owner/project", "Old",
                                frozenset({OPERATOR[0]}), (), HELPER[0]))
        name = "helper.lock" if command[0] == "wait" else "helper-take.lock"
        lock = here / name
        lock.unlink()
        made = tmp_path / "made-here"
        lock.symlink_to(made)
        with no_hang():
            code, out = main(fake, *command)
        assert code == helper.REFUSED, out
        assert f"{lock} cannot be opened as a lock (a link)" in out
        assert not made.exists()

    def test_a_lock_that_cannot_be_made_raises_as_it_comes(
            self, tmp_path, monkeypatch):
        """Only a file that is there and not plain is a refusal; a socket
        is named as no plain file."""
        with pytest.raises(FileNotFoundError):
            helper.lock_file(tmp_path / "gone" / "helper.lock")
        monkeypatch.chdir(tmp_path)
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind("sock")
            with pytest.raises(helper.LockError, match=r"\(not a plain "):
                helper.lock_file(tmp_path / "sock")

    @pytest.mark.parametrize("kind", ["linked folder", "file", "linked file",
                                      "hard link", "pipe"])
    def test_setup_writes_no_other_projects_settings(self, fake, clone,
                                                     tmp_path, kind):
        """Setup read and wrote the settings through a linked `.claude`:
        another project's then named this one's notebook and the folders
        it may write. A linked or second-named settings file is refused
        too, and a pipe hung setup."""
        other = tmp_path / "other" / ".claude"
        other.mkdir(parents=True)
        theirs = other / "settings.local.json"
        theirs.write_text('{"env": {"THEIRS": "1"}}\n')
        mine = clone / ".claude"
        if kind == "linked folder":
            mine.symlink_to(other)
        elif kind == "file":
            mine.write_text("not a folder\n")
        else:
            mine.mkdir()
            if kind == "linked file":
                (mine / "settings.local.json").symlink_to(theirs)
            elif kind == "hard link":
                os.link(theirs, mine / "settings.local.json")
            else:
                os.mkfifo(mine / "settings.local.json")
        with no_hang():
            code, out = main(fake, *SETUP)
        assert code == helper.REFUSED, out
        assert str(mine) in out
        assert theirs.read_text() == '{"env": {"THEIRS": "1"}}\n'
        assert sorted(other.iterdir()) == [theirs]
        assert not notebook.default_folder("owner/project").exists()

    def test_the_settings_are_written_in_the_folder_read(self, clone,
                                                         tmp_path):
        """A `.claude` swapped for a link after setup read the settings
        is refused when it writes them; one with no settings file yet
        gets one, and one far too long is refused."""
        trust = tmp_path / "c" / "helper.json"
        other = tmp_path / "other"
        other.mkdir()
        (clone / ".claude").symlink_to(other)
        with pytest.raises(SetupError, match="not a folder of the clone's"):
            sandbox.write(clone, trust, {"a": 1})
        assert list(other.iterdir()) == []
        (clone / ".claude").unlink()
        (clone / ".claude").mkdir()
        path = sandbox.settings_path(clone)
        assert sandbox.read(path) == {}
        sandbox.write(clone, trust, {"a": 1})
        assert sandbox.read(path) == {"a": 1}
        assert sorted(p.name for p in path.parent.iterdir()) == [path.name]
        assert path.stat().st_mode & 0o777 == 0o600
        path.write_text(" " * (sandbox.SETTINGS_MAX + 1))
        with pytest.raises(SetupError, match="longer than 1 MiB"):
            sandbox.read(path)

    def test_a_first_setup_refused_at_the_exclude_file_makes_no_notebook(
            self, fake, clone, tmp_path):
        """It made the notebook and copied the notes first, so that the
        next setup listed them as not copied."""
        TestPlantedFilesRound2.plant(clone, tmp_path, "link")
        assert main(fake, *SETUP)[0] == helper.REFUSED
        assert not notebook.default_folder("owner/project").exists()


class TestPlantedFilesRound4:
    """Review round 4: a lock made so that setup may not open it (a
    session may `chmod 000` the locks it may write) got the advice to run
    setup in a terminal, where it ran; and the clone's `.claude` swapped
    for a link while setup asked its questions."""

    @pytest.fixture(autouse=True)
    def not_root(self):
        if os.geteuid() == 0:
            pytest.skip("root opens a file of mode 000")

    @pytest.mark.parametrize("where", ["project", "replace", "old place",
                                       "watch"])
    def test_a_lock_setup_may_not_open_is_named(
            self, fake, clone, sandbox_config_root, where):
        here = folder(sandbox_config_root)
        if where in ("project", "replace"):
            assert main(fake, *SETUP)[0] == 0
            lock = here / "helper-take.lock"
        else:
            old_place(sandbox_config_root)
            (sandbox_config_root / "working").mkdir()
            lock = sandbox_config_root / (
                "helper.lock" if where == "old place"
                else "working/watch-4.lock")
            lock.touch()
        if where == "replace":
            write_config(here / "helper.json",
                         Config("owner/project", "Old",
                                frozenset({OPERATOR[0]}), (), HELPER[0]))
        lock.chmod(0)
        try:
            code, out = main(fake, *SETUP, *(
                ("--replace",) if where == "replace" else ()))
        finally:
            lock.chmod(0o644)
        assert code == helper.REFUSED, out
        assert f"{lock} cannot be opened as a lock (no permission)" in out
        assert "run this in a terminal" not in out

    def test_a_claude_folder_swapped_while_setup_asks_makes_no_notebook(
            self, fake, clone, tmp_path):
        other = tmp_path / "other" / ".claude"
        other.mkdir(parents=True)
        asked = []

        def ask(question):
            asked.append(question)
            if len(asked) == 2:
                (clone / ".claude").rmdir()
                (clone / ".claude").symlink_to(other)
            return "y"
        (clone / ".claude").mkdir()
        code, out = main(fake, *SETUP, ask=ask)
        assert len(asked) >= 2
        assert code == helper.REFUSED, out
        assert "not a folder of the clone's own" in out
        assert not notebook.default_folder("owner/project").exists()
        assert list(other.iterdir()) == []
