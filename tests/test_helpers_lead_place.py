"""Tests for the lead's half of ADR 0018, step 1: the lead's list in its
project's folder (``tigerharness helpers``).

- Section 2, item 4: a lead's commands find the list that names their
  team's journal; two lists naming one journal are refused.
- Section 3, item 7: the drive's check moves a list still in the old
  place, under the journal's lock, linked first, with a small file left
  in the old place that an older version refuses; a first list goes
  straight into the project's folder; the Operator hears once when the
  check cannot find or move a lead's list.
- Section 6, item 2: no lead where a trust file is.
- Section 2, item 3: the lead's posts hold no other project's private
  word.

The config root is the suite's per-test one (``sandbox_config_root``).
"""
from __future__ import annotations

import fcntl
import io
import json
import logging
import os
from pathlib import Path

import pytest

from tigerharness.helpers import github, lead, project, sort
from tigerharness.helpers.github import Config, GitHub, SetupError, Unknown
from tigerharness.helpers.helper import REFUSED
from tests.fake_github import HELPER, STRANGER, TOKEN, Pull
from tests.test_helpers_lead import (  # noqa: F401 (fixtures)
    NOON, PRIVATE, Board, Slack, fake, order_file, root, task, team,
)
from tests.test_helpers_sort import sorted_as

REPO = "owner/project"


@pytest.fixture
def conf(sandbox_config_root) -> Path:
    return sandbox_config_root


@pytest.fixture
def here(team, monkeypatch) -> Path:
    """Commands run in the team's folder, as the Operator runs them."""
    monkeypatch.chdir(team)
    monkeypatch.delenv("TIGERHARNESS_JOURNAL_DIR", raising=False)
    (team / "journal").mkdir(exist_ok=True)
    return team


def new_place(conf: Path, repo: str = REPO) -> Path:
    return project.folder(repo, conf) / "helpers.json"


def a_list(journal: Path, repo: str = REPO, words=(PRIVATE,),
           helpers=True) -> lead.LeadConfig:
    known = (lead.Known("Sai", HELPER[0], HELPER[1]),) if helpers else ()
    return lead.LeadConfig(repo, str(journal), known, tuple(words))


def a_journal(tmp_path: Path, name: str) -> Path:
    journal = tmp_path / name / "journal"
    journal.mkdir(parents=True)
    return journal.resolve()


def cli(fake, *argv, ask=None, board=None, slack=None, sorter=None):
    out = io.StringIO()
    kw = {"sorter": sorter} if sorter else {}
    code = lead.main(list(argv), out=out, api=fake.url, token=lambda: TOKEN,
                     journal=board or Board(), notify=slack or Slack(),
                     clock=lambda: NOON, ask=ask or (lambda q: "y"), **kw)
    return code, out.getvalue()


def pointer(path: Path) -> dict:
    data = json.loads(path.read_text())
    assert lead.is_pointer(data)
    return data


# ------------------------------------------------------ finding the list

class TestFindList:
    def test_no_list_is_none(self, root, conf):
        assert lead.find_list(root, conf) == lead.Found()

    def test_a_list_in_its_projects_folder(self, root, conf):
        lead.write_lead(new_place(conf), a_list(root))
        found = lead.find_list(root, conf)
        assert (found.path, found.old, found.half) == (new_place(conf),
                                                       False, False)
        assert found.cfg == a_list(root)

    def test_a_list_still_in_the_old_place(self, root, conf):
        lead.write_lead(conf / "helpers.json", a_list(root))
        found = lead.find_list(root, conf)
        assert (found.path, found.old) == (conf / "helpers.json", True)

    def test_another_teams_list_is_not_this_ones(self, root, conf, tmp_path):
        other = a_journal(tmp_path, "other")
        lead.write_lead(new_place(conf), a_list(other))
        lead.write_lead(conf / "helpers.json",
                        a_list(a_journal(tmp_path, "third"), "o/old"))
        assert lead.find_list(root, conf) == lead.Found()
        assert lead.find_list(other, conf).path == new_place(conf)

    def test_the_small_file_in_the_old_place_is_no_list(self, root, conf):
        lead.write_lead(new_place(conf), a_list(root))
        lead._leave_pointer(conf, new_place(conf), instead=False)
        assert pointer(conf / "helpers.json")["moved"] == str(new_place(conf))
        assert lead.old_list(conf / "helpers.json") is None
        assert lead.find_list(root, conf).path == new_place(conf)

    def test_a_move_that_stopped_halfway(self, root, conf):
        """Both names one file: the list is the new one, half moved."""
        lead.write_lead(conf / "helpers.json", a_list(root))
        new_place(conf).parent.mkdir(parents=True)
        os.link(conf / "helpers.json", new_place(conf))
        found = lead.find_list(root, conf)
        assert (found.path, found.old, found.half) == (new_place(conf),
                                                       False, True)

    def test_two_different_lists_in_the_two_places_are_refused(
            self, root, conf, tmp_path):
        """Every command refuses, whichever journal it runs for, and names
        both."""
        lead.write_lead(conf / "helpers.json", a_list(root))
        lead.write_lead(new_place(conf), a_list(root, words=("Other",)))
        for journal in (root, a_journal(tmp_path, "other")):
            with pytest.raises(SetupError, match="two different lists") as e:
                lead.find_list(journal, conf)
            assert str(conf / "helpers.json") in str(e.value)
            assert str(new_place(conf)) in str(e.value)

    def test_two_lists_naming_one_journal_are_refused(self, root, conf):
        lead.write_lead(new_place(conf), a_list(root))
        lead.write_lead(new_place(conf, "o/two"), a_list(root, "o/two"))
        with pytest.raises(SetupError, match="all name the journal") as e:
            lead.find_list(root, conf)
        assert str(new_place(conf, "o/two")) in str(e.value)
        # An unmoved list naming it too counts.
        new_place(conf, "o/two").unlink()
        lead.write_lead(conf / "helpers.json", a_list(root, "o/old"))
        with pytest.raises(SetupError, match="all name the journal"):
            lead.find_list(root, conf)

    def test_a_journal_is_named_by_the_path_add_kept(self, root, conf,
                                                     tmp_path):
        """Another team's drive can make its own journal a link to this
        one's: its list still names its own path, not this journal."""
        lead.write_lead(new_place(conf), a_list(root))
        theirs = a_journal(tmp_path, "theirs")
        lead.write_lead(new_place(conf, "o/theirs"), a_list(theirs, "o/theirs"))
        theirs.rmdir()
        theirs.symlink_to(root)
        assert lead.find_list(root, conf).path == new_place(conf)

    def test_a_list_in_another_projects_folder_is_refused(self, root, conf):
        lead.write_lead(new_place(conf, "o/else"), a_list(root))
        with pytest.raises(SetupError, match="move it there"):
            lead.find_list(root, conf)

    def test_a_list_that_cannot_be_read_is_refused(self, root, conf,
                                                   tmp_path):
        """Any list, whichever team's it is: it could name this one."""
        new_place(conf, "o/bad").parent.mkdir(parents=True)
        new_place(conf, "o/bad").symlink_to(tmp_path / "elsewhere.json")
        with pytest.raises(SetupError, match="a link"):
            lead.find_list(root, conf)

    def test_folders_that_cannot_be_listed_are_refused(self, root, conf):
        conf.mkdir(parents=True)
        (conf / "projects").write_text("")
        with pytest.raises(SetupError, match="cannot all be listed"):
            lead.find_list(root, conf)

    @pytest.mark.skipif(os.geteuid() == 0, reason="root reads anything")
    def test_a_place_that_cannot_be_told_is_refused(self, root, conf):
        shut = project.folder(REPO, conf)
        shut.mkdir(parents=True)
        shut.chmod(0)
        try:
            with pytest.raises(SetupError, match="cannot be read"):
                lead.find_list(root, conf)
        finally:
            shut.chmod(0o700)

    def test_two_names_that_cannot_be_compared(self, tmp_path):
        with pytest.raises(SetupError, match="cannot be read"):
            lead._same_file(tmp_path / "a", tmp_path / "b")

    def test_the_old_place_is_read_as_it_is(self, conf, tmp_path):
        old = conf / "helpers.json"
        assert lead.old_list(old) is None  # nothing there
        conf.mkdir(parents=True)
        (conf / "file").write_text("")
        assert lead.old_list(conf / "file" / "helpers.json") is None
        old.write_text("{")
        with pytest.raises(SetupError, match="cannot be read"):
            lead.old_list(old)
        old.unlink()
        old.symlink_to(tmp_path / "list.json")
        with pytest.raises(SetupError, match="a link"):
            lead.old_list(old)

    @pytest.mark.skipif(os.geteuid() == 0, reason="root reads anything")
    def test_an_old_place_that_cannot_be_read_is_no_absence(self, conf):
        conf.mkdir(parents=True)
        conf.chmod(0o600)  # no names in it may be looked up
        try:
            with pytest.raises(SetupError):
                lead.old_list(conf / "helpers.json")
        finally:
            conf.chmod(0o700)

    def test_an_older_version_refuses_the_small_file(self, conf):
        """The small file is no list: ``load_lead``, which is what every
        version reads the list with, refuses it, saying so, and the drive
        timer's report logs that refusal."""
        lead._leave_pointer(conf, new_place(conf), instead=False)
        with pytest.raises(SetupError, match='"repo" is not an owner/name'):
            lead.load_lead(conf / "helpers.json")


# ------------------------------------------------------------------ add

class TestAdd:
    def test_a_first_list_goes_into_the_projects_folder(self, fake, here,
                                                        root, conf):
        code, out = cli(fake, "add", "Sai", "--account", HELPER[1], "--repo",
                        REPO, "--private-word", PRIVATE)
        assert code == 0 and f"Written: {new_place(conf)}" in out
        cfg = lead.load_lead(new_place(conf))
        assert (cfg.repo, cfg.journal, cfg.private_words) == (
            REPO, str(root), (PRIVATE,))
        # The old place gets the small file, so an older version refuses
        # rather than find no list.
        assert pointer(conf / "helpers.json")["moved"] == str(new_place(conf))
        assert (new_place(conf).stat().st_mode & 0o777) == 0o600
        assert (project.folder(REPO, conf).stat().st_mode & 0o777) == 0o700

    def test_a_second_helper_joins_the_list_where_it_is(self, fake, here,
                                                        root, conf):
        for place in (new_place(conf), conf / "helpers.json"):
            lead.write_lead(place, a_list(root, helpers=False))
            code, out = cli(fake, "add", "Sai", "--account", HELPER[1])
            assert code == 0 and f"Written: {place}" in out
            assert lead.load_lead(place).named("Sai")
            place.unlink()

    def test_the_small_file_of_another_list_is_left_alone(
            self, fake, here, conf, tmp_path):
        other = new_place(conf, "o/other")
        lead.write_lead(other, a_list(a_journal(tmp_path, "x"), "o/other"))
        lead._leave_pointer(conf, other, instead=False)
        assert cli(fake, "add", "Sai", "--account", HELPER[1], "--repo",
                   REPO)[0] == 0
        assert pointer(conf / "helpers.json")["moved"] == str(other)

    def test_a_journal_dir_names_the_team(self, fake, conf, tmp_path,
                                          monkeypatch):
        journal = a_journal(tmp_path, "far")
        monkeypatch.chdir(tmp_path)
        code, out = cli(fake, "add", "Sai", "--account", HELPER[1], "--repo",
                        REPO, "--journal-dir", str(journal))
        assert code == 0
        assert lead.load_lead(new_place(conf)).journal == str(journal)

    def test_no_journal_is_refused(self, fake, conf, tmp_path):
        code, out = cli(fake, "add", "Sai", "--account", HELPER[1], "--repo",
                        REPO, "--journal-dir", str(tmp_path / "none"))
        assert code == REFUSED and "No journal at" in out
        assert not (conf / "projects").exists()

    def test_a_first_list_needs_a_project(self, fake, here, conf):
        code, out = cli(fake, "add", "Sai", "--account", HELPER[1])
        assert code == REFUSED and "Give a --repo" in out
        assert not (conf / "projects").exists()

    def test_a_team_leads_one_project(self, fake, here, root, conf):
        lead.write_lead(new_place(conf), a_list(root, helpers=False))
        code, out = cli(fake, "add", "Sai", "--account", HELPER[1], "--repo",
                        "owner/other")
        assert code == REFUSED and "a team leads one project" in out
        assert not lead.load_lead(new_place(conf)).helpers

    def test_a_project_another_team_leads_is_refused(self, fake, here, conf,
                                                     tmp_path):
        other = a_journal(tmp_path, "other")
        lead.write_lead(new_place(conf), a_list(other, helpers=False))
        code, out = cli(fake, "add", "Sai", "--account", HELPER[1], "--repo",
                        REPO)
        assert code == REFUSED and str(other) in out
        assert lead.load_lead(new_place(conf)).journal == str(other)

    def test_an_old_list_of_another_team_waits_for_its_move(
            self, fake, here, conf, tmp_path):
        """It never writes over a list, nor starts a project beside one
        that has not moved."""
        other = a_journal(tmp_path, "other")
        lead.write_lead(conf / "helpers.json", a_list(other, "o/old"))
        code, out = cli(fake, "add", "Sai", "--account", HELPER[1], "--repo",
                        REPO)
        assert code == REFUSED and "next drive check" in out
        assert not new_place(conf).exists()
        assert lead.load_lead(conf / "helpers.json").repo == "o/old"

    def test_a_move_that_stopped_halfway_is_left_to_the_check(
            self, fake, here, root, conf):
        lead.write_lead(conf / "helpers.json", a_list(root, helpers=False))
        new_place(conf).parent.mkdir(parents=True)
        os.link(conf / "helpers.json", new_place(conf))
        code, out = cli(fake, "add", "Sai", "--account", HELPER[1])
        assert code == REFUSED and "stopped halfway" in out
        assert os.path.samefile(conf / "helpers.json", new_place(conf))

    @pytest.mark.parametrize("where", ["folder", "old place"])
    def test_no_lead_where_a_trust_file_is(self, fake, here, conf, where):
        """Section 6, item 2."""
        trust = (project.folder(REPO, conf) if where == "folder" else conf) \
            / "helper.json"
        github.write_config(trust, Config(REPO, "Sai", frozenset({1})))
        code, out = cli(fake, "add", "Sai", "--account", HELPER[1], "--repo",
                        REPO)
        assert code == REFUSED and f"{trust} makes this user a helper" in out
        assert not new_place(conf).exists()
        # With --config too.
        code, out = cli(fake, "--config", str(conf / "x.json"), "add", "Sai",
                        "--account", HELPER[1], "--repo", REPO)
        assert code == REFUSED and "never leads and helps" in out

    def test_the_list_changed_while_the_person_was_asked(self, fake, here,
                                                         root, conf):
        lead.write_lead(new_place(conf), a_list(root, helpers=False))

        def ask(question):
            lead.write_lead(new_place(conf), a_list(root, words=("New",),
                                                    helpers=False))
            return "y"
        code, out = cli(fake, "add", "Sai", "--account", HELPER[1], ask=ask)
        assert code == REFUSED and "changed while you were asked" in out
        assert lead.load_lead(new_place(conf)).helpers == ()

    def test_a_list_written_meanwhile_is_kept(self, fake, here, root, conf,
                                              monkeypatch, tmp_path):
        """Another team's first ``add`` for the project, under its own
        journal's lock: the list it wrote stays."""
        real = lead.write_lead
        other = a_list(a_journal(tmp_path, "other"))

        def first(path, cfg, base=None, *, new=False):
            real(path, other, base)
            return real(path, cfg, base, new=new)
        monkeypatch.setattr(lead, "write_lead", first)
        code, out = cli(fake, "add", "Sai", "--account", HELPER[1], "--repo",
                        REPO)
        assert code == REFUSED and "written meanwhile" in out
        assert lead.load_lead(new_place(conf)) == other
        assert not (conf / "helpers.json").exists()

    def test_it_writes_under_the_journals_lock(self, fake, here, root, conf,
                                               monkeypatch):
        """The drive's check holds it to move the list: ``add`` writes
        under it, so a helper added during a move is not lost."""
        real, held = lead.write_lead, []

        def write(path, cfg, base=None, *, new=False):
            fd = os.open(root / ".helpers" / "lock", os.O_RDONLY)
            try:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)
            held.append(path)
            return real(path, cfg, base, new=new)
        monkeypatch.setattr(lead, "write_lead", write)
        assert cli(fake, "add", "Sai", "--account", HELPER[1], "--repo",
                   REPO)[0] == 0
        assert cli(fake, "hours", "Sai", "--any-time", "--zone", "UTC")[0] == 0
        assert cli(fake, "waiting", "P1", "60")[0] == 0
        assert held == [new_place(conf)] * 3

    def test_a_link_in_the_way_is_refused(self, fake, here, conf, tmp_path):
        """A link where a folder of the list's should be: refused, and
        nothing is written where it points."""
        away = tmp_path / "away"
        away.mkdir()
        conf.mkdir(parents=True)
        (conf / "projects").symlink_to(away)
        code, out = cli(fake, "add", "Sai", "--account", HELPER[1], "--repo",
                        REPO)
        assert code == REFUSED and "not a link or a file" in out
        assert list(away.iterdir()) == []
        assert not (conf / "helpers.json").exists()


# ------------------------------------------- the other commands find it

class TestOtherCommands:
    def test_list_reads_the_list_that_names_the_team(self, fake, here, root,
                                                     conf):
        lead.write_lead(new_place(conf), a_list(root))
        code, out = cli(fake, "list")
        assert code == 0 and f"{REPO}, with the team whose journal is" in out
        assert "Sai:" in out
        code, out = cli(fake, "waiting")
        assert code == 0 and "P0 30" in out

    def test_no_list_is_refused(self, fake, here, root, conf):
        for argv in (["list"], ["hours", "Sai"], ["waiting", "P0", "60"],
                     ["sort", "1"], ["close", "1"], ["check"]):
            code, out = cli(fake, *argv)
            assert code == REFUSED and "no list of helpers names" in out
        assert not (root / ".helpers").exists()

    def test_hours_and_waiting_write_where_the_list_is(self, fake, here,
                                                       root, conf):
        lead.write_lead(new_place(conf), a_list(root))
        assert cli(fake, "hours", "Sai", "--hours", "09:00-17:00")[0] == 0
        assert cli(fake, "waiting", "P1", "60")[0] == 0
        cfg = lead.load_lead(new_place(conf))
        assert cfg.named("Sai").hours == ("09:00-17:00",)
        assert cfg.waiting["P1"] == 60
        assert not (conf / "helpers.json").exists()
        assert (root / ".helpers" / "lock").exists()

    def test_writers_refuse_a_move_that_stopped_halfway(self, fake, here,
                                                        root, conf):
        lead.write_lead(conf / "helpers.json", a_list(root))
        new_place(conf).parent.mkdir(parents=True)
        os.link(conf / "helpers.json", new_place(conf))
        for argv in (["hours", "Sai", "--any-time"], ["waiting", "P1", "60"]):
            code, out = cli(fake, *argv)
            assert code == REFUSED and "stopped halfway" in out
        assert os.path.samefile(conf / "helpers.json", new_place(conf))
        assert cli(fake, "list")[0] == 0  # a reader goes on

    def test_a_list_gone_before_the_lock(self, fake, here, root, conf,
                                         monkeypatch):
        lead.write_lead(new_place(conf), a_list(root))
        real = lead.find_list
        calls = []

        def find(journal, conf=None):
            calls.append(journal)
            return real(journal, conf) if len(calls) == 1 else lead.Found()
        monkeypatch.setattr(lead, "find_list", find)
        code, out = cli(fake, "hours", "Sai")
        assert code == REFUSED and "is gone" in out

    def test_check_by_hand_reads_the_list_where_it_is(self, fake, here, root,
                                                      conf):
        lead.write_lead(conf / "helpers.json", a_list(root))
        fake.pulls = [Pull(f"{HELPER[1]}:helper/fix", False, "open")]
        code, out = cli(fake, "check")
        assert code == 0 and out.startswith("pull request #1")
        # Only the drive's check moves it.
        assert lead.load_lead(conf / "helpers.json") == a_list(root)
        assert not new_place(conf).exists()


# ------------------------------------------- every project's words

def other_projects_word(conf: Path, word: str = "Zephyr") -> None:
    github.write_config(project.folder("o/helped", conf) / "helper.json",
                        Config("o/helped", "Sai", frozenset({1}), (word,)))


class TestOtherProjectsWords:
    def test_send_refuses_another_projects_word(self, fake, here, root, conf,
                                                task, tmp_path):
        lead.write_lead(new_place(conf), a_list(root))
        other_projects_word(conf)
        board = Board()
        code, out = cli(fake, "send", task, "--to", "Sai", "--order",
                        str(order_file(tmp_path, "Fix the Zephyr parser.\n")),
                        "--title", "T", board=board)
        assert code == REFUSED
        assert "a private word of another project" in out
        assert "o/helped" not in out and not board.calls

    def test_a_word_that_cannot_be_read_refuses(self, fake, here, root, conf,
                                                task, tmp_path):
        lead.write_lead(new_place(conf), a_list(root))
        bad = project.folder("o/helped", conf) / "helper.json"
        bad.parent.mkdir(parents=True)
        bad.write_text("{")
        code, out = cli(fake, "send", task, "--to", "Sai", "--order",
                        str(order_file(tmp_path)), "--title", "T")
        assert code == REFUSED and "cannot be read" in out

    def test_sort_makes_a_leaking_form_the_operators(self, fake, here, root,
                                                     conf):
        lead.write_lead(new_place(conf), a_list(root))
        other_projects_word(conf, "simple")
        fake.issue(5, STRANGER[0], "It breaks.")
        answer = ("ASK: a simple fix\nKIND: bug\nSIZE: small\nVERDICT: take\n"
                  "WHY: it is small\n")
        code, out = cli(fake, "sort", "5",
                        sorter=lambda folder, model: lambda rules, p: answer)
        assert code == 0 and "VERDICT: operator" in out

    def test_close_refuses_a_line_holding_another_projects_word(
            self, fake, here, root, conf):
        lead.write_lead(new_place(conf), a_list(root))
        other_projects_word(conf, sort.THANKS.split()[0])
        sorted_as(root, 5)
        fake.issue(5, STRANGER[0], "It breaks.")
        code, out = cli(fake, "close", "5")
        assert code == REFUSED and "a private word of another project" in out
        assert fake.issues[5].state == "open" and fake.posted(5) == []

    def test_the_check_reads_them_once_and_waits_when_it_cannot(
            self, fake, root, conf, monkeypatch):
        ck = lead.Check(a_list(root), GitHub(TOKEN, fake.url), root, Slack(),
                        Board(), NOON, list_path=new_place(conf))
        other_projects_word(conf)
        assert ck.others() == ("Zephyr",)
        (project.folder("o/helped", conf) / "helper.json").write_text("{")
        assert ck.others() == ("Zephyr",)  # read once a check
        ck = lead.Check(a_list(root), GitHub(TOKEN, fake.url), root, Slack(),
                        Board(), NOON)
        with pytest.raises(Unknown, match="cannot be read"):
            ck.others()


# ----------------------------------------------------- the drive's check

def checked(monkeypatch) -> list:
    """Stand in for the check itself: what it was given."""
    seen: list = []
    monkeypatch.setattr(lead, "check", lambda ck: seen.append(ck) or ["ok"])
    return seen


def drive_check(root, slack=None, **kw):
    return lead.check_if_lead(root, token=lambda: TOKEN,
                              notify=slack or Slack(), journal=Board(),
                              now=NOON, **kw)


def leads(root: Path) -> None:
    lead.write_state(root, {"sent": {}, "reviewed": []})


class TestDriveCheck:
    def test_no_list_and_no_record_is_no_lead(self, root, conf, monkeypatch):
        seen, slack = checked(monkeypatch), Slack()
        assert drive_check(root, slack) == []
        assert not seen and not slack.said
        assert not (root / ".helpers").exists() and not conf.exists()

    def test_a_list_in_its_folder_is_checked(self, root, conf, monkeypatch):
        seen = checked(monkeypatch)
        lead.write_lead(new_place(conf), a_list(root))
        assert drive_check(root) == ["ok"]
        assert seen[0].list_path == new_place(conf)
        assert seen[0].cfg == a_list(root)

    def test_the_old_place_moves_into_the_projects_folder(
            self, root, conf, monkeypatch, caplog):
        seen = checked(monkeypatch)
        lead.write_lead(conf / "helpers.json", a_list(root))
        before = (conf / "helpers.json").stat().st_ino
        with caplog.at_level(logging.INFO, "tigerharness.helpers.lead"):
            assert drive_check(root) == ["ok"]
        assert "moved the list of helpers" in caplog.text
        # Linked, not copied: the very file, in its new place.
        assert new_place(conf).stat().st_ino == before
        assert new_place(conf).stat().st_nlink == 1
        assert lead.load_lead(new_place(conf)) == a_list(root)
        assert pointer(conf / "helpers.json")["moved"] == str(new_place(conf))
        assert seen[0].list_path == new_place(conf)
        # The next check finds it there, and moves nothing.
        assert drive_check(root) == ["ok"]
        assert seen[1].list_path == new_place(conf)

    def test_a_move_that_stopped_halfway_is_finished(self, root, conf,
                                                     monkeypatch):
        seen = checked(monkeypatch)
        lead.write_lead(conf / "helpers.json", a_list(root))
        new_place(conf).parent.mkdir(parents=True)
        os.link(conf / "helpers.json", new_place(conf))
        assert drive_check(root) == ["ok"]
        assert new_place(conf).stat().st_nlink == 1
        pointer(conf / "helpers.json")
        assert seen[0].list_path == new_place(conf)

    def test_it_moves_under_the_journals_lock(self, root, conf, monkeypatch):
        """A ``helpers add`` holds it while it writes the list."""
        checked(monkeypatch)
        lead.write_lead(conf / "helpers.json", a_list(root))
        moving = []
        real = lead._move

        def move(conf_, cfg):
            fd = os.open(root / ".helpers" / "lock", os.O_RDONLY)
            try:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)
            moving.append(cfg)
            return real(conf_, cfg)
        monkeypatch.setattr(lead, "_move", move)
        drive_check(root)
        assert moving == [a_list(root)]

    def test_a_list_moved_meanwhile_is_read_where_it_went(
            self, root, conf, monkeypatch):
        """Looked at again under the lock: another report moved it."""
        seen = checked(monkeypatch)
        lead.write_lead(conf / "helpers.json", a_list(root))
        real, calls, move = lead.find_list, [], lead._move

        def find(journal, conf_=None):
            calls.append(journal)
            if len(calls) == 2:
                move(conf, a_list(root))
            return real(journal, conf_)
        monkeypatch.setattr(lead, "find_list", find)
        moves = []
        monkeypatch.setattr(lead, "_move", lambda *a: moves.append(a))
        assert drive_check(root) == ["ok"]
        assert seen[0].list_path == new_place(conf) and not moves

    def test_with_the_lock_held_it_reads_the_list_where_it_is(
            self, root, conf, monkeypatch):
        seen = checked(monkeypatch)
        lead.write_lead(conf / "helpers.json", a_list(root))
        ticks = iter([0.0, 0.0] + [100.0] * 50)
        with lead._locked(root):
            assert drive_check(root, ticks=lambda: next(ticks)) == []
        assert not new_place(conf).exists()
        # (No time was left for the check either.)
        assert not seen

    def test_a_late_move_still_checks_from_the_old_place(self, root, conf,
                                                         monkeypatch):
        seen = checked(monkeypatch)
        lead.write_lead(conf / "helpers.json", a_list(root))

        def late(*args, **kw):
            raise lead.Late
        monkeypatch.setattr(lead, "_move", late)
        assert drive_check(root) == ["ok"]
        assert seen[0].list_path == conf / "helpers.json"

    @pytest.mark.parametrize("where", ["folder", "old place"])
    def test_no_move_into_a_project_this_user_helps(self, root, conf,
                                                    monkeypatch, where):
        """Section 6, item 2: the move refuses, the check stops, and the
        Operator hears so once."""
        seen, slack = checked(monkeypatch), Slack()
        lead.write_lead(conf / "helpers.json", a_list(root))
        trust = (project.folder(REPO, conf) if where == "folder" else conf) \
            / "helper.json"
        github.write_config(trust, Config(REPO, "Sai", frozenset({1})))
        for _ in range(2):
            with pytest.raises(lead.CannotMove, match="never leads and helps"):
                drive_check(root, slack)
        assert len(slack.said) == 1 and "cannot move" in slack.said[0]
        assert not seen and not new_place(conf).exists()
        assert lead.load_lead(conf / "helpers.json") == a_list(root)

    def test_the_move_never_writes_over_another_file(self, root, conf):
        lead.write_lead(conf / "helpers.json", a_list(root))
        lead.write_lead(new_place(conf), a_list(root, words=("X",)))
        with pytest.raises(lead.CannotMove, match="is there already"):
            lead._move(conf, a_list(root))
        assert lead.load_lead(conf / "helpers.json") == a_list(root)
        assert lead.load_lead(new_place(conf)).private_words == ("X",)

    def test_the_move_never_goes_through_a_link(self, root, conf, tmp_path):
        """A link a session planted in a folder above: the move fails, and
        nothing is written where it points."""
        lead.write_lead(conf / "helpers.json", a_list(root))
        (conf / "projects").mkdir()
        away = tmp_path / "away"
        away.mkdir()
        (conf / "projects" / "owner").symlink_to(away)
        with pytest.raises(OSError):
            lead._move(conf, a_list(root))
        assert list(away.iterdir()) == []
        assert lead.load_lead(conf / "helpers.json") == a_list(root)

    def test_a_failed_move_is_told_and_the_list_read_where_it_is(
            self, root, conf, monkeypatch, caplog):
        seen, slack = checked(monkeypatch), Slack()
        lead.write_lead(conf / "helpers.json", a_list(root))
        link = os.link

        def broken(*args, **kw):
            raise PermissionError(13, "Permission denied")
        monkeypatch.setattr(lead.os, "link", broken)
        for _ in range(2):
            assert drive_check(root, slack) == ["ok"]
        assert seen[0].list_path == conf / "helpers.json"
        assert len(slack.said) == 1
        assert "reads it where it is" in slack.said[0]
        assert "cannot move into its project's folder" in caplog.text
        # Once it moves, the note goes: the next trouble is told again.
        monkeypatch.setattr(lead.os, "link", link)
        assert drive_check(root, slack) == ["ok"]
        assert seen[-1].list_path == new_place(conf)
        assert not lead.list_told_path(root, conf).exists()

    def test_a_stop_after_a_failed_write_is_told_too(self, root, conf,
                                                     monkeypatch):
        """Each trouble is told once: the Operator's last word must not say
        the check still follows its helpers once it has stopped."""
        checked(monkeypatch)
        slack, link = Slack(), os.link
        lead.write_lead(conf / "helpers.json", a_list(root))

        def broken(*args, **kw):
            raise PermissionError(13, "Permission denied")
        monkeypatch.setattr(lead.os, "link", broken)
        assert drive_check(root, slack) == ["ok"]
        monkeypatch.setattr(lead.os, "link", link)
        github.write_config(project.folder(REPO, conf) / "helper.json",
                            Config(REPO, "Sai", frozenset({1})))
        with pytest.raises(lead.CannotMove):
            drive_check(root, slack)
        assert len(slack.said) == 2
        assert "reads it where it is" in slack.said[0]
        assert "does not follow your helpers now" in slack.said[1]

    def test_two_lists_are_told_once_to_a_lead(self, root, conf,
                                               monkeypatch):
        checked(monkeypatch)
        slack = Slack()
        lead.write_lead(conf / "helpers.json", a_list(root))
        lead.write_lead(new_place(conf), a_list(root, words=("X",)))
        for _ in range(2):
            with pytest.raises(SetupError, match="two different lists"):
                drive_check(root, slack)
        assert not slack.said  # no record: not known to lead
        leads(root)
        for _ in range(2):
            with pytest.raises(SetupError, match="two different lists"):
                drive_check(root, slack)
        assert len(slack.said) == 1
        assert "it cannot find its list of them" in slack.said[0]

    def test_a_list_that_turns_bad_under_the_lock(self, root, conf,
                                                  monkeypatch):
        checked(monkeypatch)
        slack = Slack()
        leads(root)
        lead.write_lead(conf / "helpers.json", a_list(root))
        real, calls = lead.find_list, []

        def find(journal, conf_=None):
            calls.append(journal)
            if len(calls) > 1:
                raise SetupError("it went bad")
            return real(journal, conf_)
        monkeypatch.setattr(lead, "find_list", find)
        with pytest.raises(SetupError, match="it went bad"):
            drive_check(root, slack)
        assert slack.said == [
            "The lead does not follow your helpers now: it cannot find its "
            "list of them. Show this to the lead: it went bad"]

    def test_a_lock_that_is_a_link_is_the_records_trouble(
            self, root, conf, monkeypatch, tmp_path):
        checked(monkeypatch)
        slack = Slack()
        lead.write_lead(conf / "helpers.json", a_list(root))
        (tmp_path / "elsewhere").mkdir()
        root.mkdir(parents=True)
        (root / ".helpers").symlink_to(tmp_path / "elsewhere")
        with pytest.raises(lead.BadRecord):
            drive_check(root, slack)
        assert len(slack.said) == 1
        assert slack.said[0].startswith("The lead does not follow your "
                                        "helpers now: ")
        assert lead.load_lead(conf / "helpers.json") == a_list(root)

    def test_a_lead_with_no_list_is_told_once(self, root, conf, monkeypatch):
        seen, slack = checked(monkeypatch), Slack()
        leads(root)
        for _ in range(2):
            assert drive_check(root, slack) == []
        assert len(slack.said) == 1 and "its list of them is gone" in (
            slack.said[0])
        assert not seen
        # Back, and gone again: told again.
        lead.write_lead(new_place(conf), a_list(root))
        assert drive_check(root, slack) == ["ok"]
        new_place(conf).unlink()
        assert drive_check(root, slack) == []
        assert len(slack.said) == 2

    def test_a_record_that_cannot_be_told_apart_counts(self, root, conf,
                                                       monkeypatch):
        if os.geteuid() == 0:
            pytest.skip("root reads anything")
        checked(monkeypatch)
        slack = Slack()
        leads(root)
        (root / ".helpers").chmod(0)
        try:
            assert drive_check(root, slack) == []
        finally:
            (root / ".helpers").chmod(0o700)
        assert len(slack.said) == 1


class TestTellOnce:
    """What the Operator was told about a team's list is kept in the
    config root, out of the journal (which a drive can write)."""

    def tell(self, root, conf, notify, until=10.0, kind="none"):
        lead._tell_list(root, conf, notify, NOON, kind, "a <b> & c", until,
                        lambda: 0.0)

    def test_the_text_is_safe_for_slack(self, root, conf):
        slack = Slack()
        conf.mkdir(parents=True)
        self.tell(root, conf, slack)
        assert slack.said == ["a &lt;b&gt; &amp; c"]
        assert lead.list_told_path(root, conf).read_text() == "none\n"
        self.tell(root, conf, slack)
        self.tell(root, conf, slack, kind="move")  # another trouble
        assert len(slack.said) == 2

    def test_one_that_did_not_go_out_is_told_again(self, root, conf):
        conf.mkdir(parents=True)
        self.tell(root, conf, Slack(works=False))
        assert not lead.list_told_path(root, conf).exists()
        unknown = []
        self.tell(root, conf, lambda text: unknown.append(text))
        self.tell(root, conf, lambda text: unknown.append(text))
        assert len(unknown) == 1  # its fate not known: counts as told

    def test_no_time_left_tells_nothing(self, root, conf, caplog):
        slack = Slack()
        with caplog.at_level(logging.INFO, "tigerharness.helpers.lead"):
            self.tell(root, conf, slack, until=0.0)
        assert not slack.said and "no time left" in caplog.text

    def test_a_note_that_cannot_be_written_tells_nothing(self, root, conf,
                                                         caplog):
        slack = Slack()
        conf.parent.mkdir(parents=True, exist_ok=True)
        conf.write_text("")  # a file where the config root should be
        self.tell(root, conf, slack)
        assert not slack.said and "not told" in caplog.text

    def test_a_link_or_a_pipe_is_written_over(self, root, conf, tmp_path):
        conf.mkdir(parents=True)
        told = lead.list_told_path(root, conf)
        target = tmp_path / "target"
        target.write_text("none\n")
        told.symlink_to(target)
        slack = Slack()
        self.tell(root, conf, slack)
        assert len(slack.said) == 1 and not told.is_symlink()
        assert target.read_text() == "none\n"
        told.unlink()
        os.mkfifo(told)
        self.tell(root, conf, slack)
        assert len(slack.said) == 2 and told.is_file()

    def test_a_note_that_cannot_be_read_tells_nothing(self, root, conf,
                                                      caplog):
        if os.geteuid() == 0:
            pytest.skip("root reads anything")
        conf.mkdir(parents=True)
        told = lead.list_told_path(root, conf)
        told.write_text("move\n")
        told.chmod(0)
        slack = Slack()
        self.tell(root, conf, slack)
        assert not slack.said and "not told" in caplog.text

    def test_a_note_that_cannot_be_cleared_is_logged(self, root, conf,
                                                     caplog):
        lead.list_told_path(root, conf).mkdir(parents=True)
        lead._clear_list_told(root, conf)
        assert "cannot forget" in caplog.text
