"""The page of lessons that every session of a team loads: a new team has
one, an older team gets one from ``init --refresh``, and what a person wrote
is never touched."""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_init import _AGENTS_MD_V062
from tigerharness import init, vendors
from tigerharness.init import LessonsSync, add_lessons
from tigerharness.team_text import _AGENTS_MD, _AGENTS_MD_LESSONS, _TEAM_LESSONS
from tigerharness.vendors.claude import worker

LINE = "@knowledge/team-lessons.md"


@pytest.fixture
def team(tmp_path: Path, capsys) -> Path:
    assert init.main(["--dir", str(tmp_path), "--persona", "chief",
                      "--team", "tigers", "--yes"]) == 0
    capsys.readouterr()
    return tmp_path / "tigers"


@pytest.fixture
def older(team: Path) -> Path:
    """The same team, made before there was such a page."""
    (team / "knowledge" / "team-lessons.md").unlink()
    rules = team / "AGENTS.md"
    rules.write_text(rules.read_text().replace(_AGENTS_MD_LESSONS, ""))
    assert LINE not in rules.read_text()
    return team


def page(team: Path) -> Path:
    return team / "knowledge" / "team-lessons.md"


def refresh(team: Path, capsys) -> str:
    assert init.main(["--team-dir", str(team), "--refresh"]) == 0
    return capsys.readouterr().out


def both(team: Path) -> tuple[bytes, bytes, int, int]:
    rules = team / "AGENTS.md"
    return (page(team).read_bytes(), rules.read_bytes(),
            page(team).stat().st_mtime_ns, rules.stat().st_mtime_ns)


def test_a_new_team_has_the_page_and_the_line(team, capsys):
    text = page(team).read_text()
    assert text == _TEAM_LESSONS and text.endswith("## Lessons\n\n")
    assert (team / "AGENTS.md").read_text().splitlines().count(LINE) == 1
    before = both(team)
    assert "Nothing to do" in refresh(team, capsys)
    assert both(team) == before


@pytest.mark.parametrize("vendor", sorted(vendors.VENDORS))
def test_every_vendors_team_gets_it_alike(tmp_path, vendor, capsys):
    assert init.main(["--dir", str(tmp_path), "--persona", "chief", "--team",
                      "tigers", "--vendor", vendor, "--yes"]) == 0
    assert page(tmp_path / "tigers").read_text() == _TEAM_LESSONS
    assert LINE in (tmp_path / "tigers" / "AGENTS.md").read_text().splitlines()


def test_an_older_team_gets_both_once(older, capsys):
    out = refresh(older, capsys)
    assert (f"Added a page for lessons the whole team shares: {page(older)}, "
            f"and the section of AGENTS.md that loads it") in out
    assert page(older).read_text() == _TEAM_LESSONS
    assert (older / "AGENTS.md").read_text() == _AGENTS_MD.format(team="tigers")
    before = both(older)
    assert "Nothing to do" in refresh(older, capsys)
    assert both(older) == before


def test_a_worker_starts_on_what_the_refresh_wrote(older, capsys):
    refresh(older, capsys)
    text = worker.bootstrap(older)
    assert "# Team lessons" in text and LINE not in text


def test_a_teams_own_page_and_line_stay_byte_for_byte(older, capsys):
    page(older).write_text("Unsere Lektionen\n* Erst messen, dann reden.\n")
    rules = older / "AGENTS.md"
    rules.write_text(rules.read_text()
                     + "\nWhat we learned the hard way:\n- @./knowledge/"
                       "team-lessons.md\n")
    before = both(older)
    assert "Nothing to do" in refresh(older, capsys)
    assert both(older) == before


def unloaded(team: Path) -> str:
    return (f"note: {page(team)} is there, but the team's AGENTS.md does not "
            f"load it. The line `{LINE}` there would. (Left out on purpose? "
            f"Then leave it so.)")


def test_a_page_there_that_nothing_loads_is_named(older, capsys):
    """The page is the team's, and the line that is not there stays out; the
    refresh says so in one line, each time, and asks nothing."""
    page(older).write_text("mine\n")
    before = both(older)
    for _ in range(2):
        out = refresh(older, capsys)
        assert "Nothing to do" in out
        assert [x for x in out.splitlines() if "lessons" in x] == [
            unloaded(older)]
        assert both(older) == before
    # Beside other changes too, and gone once the line is there.
    (older / "AGENTS.md").write_text(f"{before[1].decode()}\n{LINE}\n")
    assert "lessons" not in refresh(older, capsys)


def test_it_is_named_beside_what_the_refresh_changed(older, capsys):
    page(older).write_text("mine\n")
    (older / ".gitignore").unlink()
    out = refresh(older, capsys)
    assert "Nothing to do" not in out and unloaded(older) in out.splitlines()


@pytest.mark.parametrize("line", [LINE, f"- @./{LINE[1:]}", "@{page}",
                                  "@~/tigers/" + LINE[1:]])
def test_a_page_that_the_rules_load_is_not_named(older, line, monkeypatch,
                                                 capsys):
    monkeypatch.setenv("HOME", str(older.parent))
    page(older).write_text("mine\n")
    (older / "AGENTS.md").write_text(
        f"# Ours\n\n{line.format(page=page(older))}\n")
    before = both(older)
    assert "lessons" not in refresh(older, capsys)
    assert both(older) == before


@pytest.mark.parametrize("line", ["@~/teams/tigers/", "@{home}/teams/tigers/"])
def test_a_path_through_a_link_to_the_teams_folder_loads_it(
        older, tmp_path, line, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    (home / "teams").symlink_to(older.parent)
    monkeypatch.setenv("HOME", str(home))
    page(older).write_text("mine\n")
    (older / "AGENTS.md").write_text(line.format(home=home) + LINE[1:] + "\n")
    assert "lessons" not in refresh(home / "teams" / "tigers", capsys)


@pytest.mark.parametrize("text", ["", "\n \n"])
def test_an_empty_page_is_how_a_team_goes_without(older, capsys, text):
    """As new-team-setup.md says: nothing is missing from a session."""
    page(older).write_text(text)
    before = both(older)
    out = refresh(older, capsys)
    assert "Nothing to do" in out and "lessons" not in out
    assert both(older) == before


def test_a_page_without_rules_is_not_named(older, capsys):
    page(older).write_text("mine\n")
    (older / "AGENTS.md").unlink()
    assert "lessons" not in refresh(older, capsys)
    assert not (older / "AGENTS.md").exists()


@pytest.mark.parametrize("linked", ["knowledge", LINE[1:], "AGENTS.md"])
def test_no_line_is_offered_for_a_link(older, tmp_path, linked):
    """With the line, a worker would refuse the linked page and not start."""
    page(older).write_text("mine\n")
    there = tmp_path / "elsewhere"
    (older / linked).rename(there)
    (older / linked).symlink_to(there)
    assert add_lessons(older) == LessonsSync()


def test_rules_that_are_not_text_are_not_judged(older):
    page(older).write_text("mine\n")
    (older / "AGENTS.md").write_bytes(b"\xff\xfe")
    assert add_lessons(older) == LessonsSync()


def test_what_a_person_changed_in_the_page_and_the_rules_stays(team, capsys):
    page(team).write_text(_TEAM_LESSONS + "- Run the slow test: it caught it.\n")
    rules = team / "AGENTS.md"
    rules.write_text(rules.read_text().replace(
        _AGENTS_MD_LESSONS, "## Lessons\n\nRead them.\n\n"))
    before = both(team)
    out = refresh(team, capsys)
    assert "Nothing to do" in out and unloaded(team) in out.splitlines()
    assert both(team) == before


@pytest.mark.parametrize("line", [LINE, f"- @./{LINE[1:]}", "@{page}",
                                  "@~/tigers/" + LINE[1:]])
def test_a_line_that_is_there_is_not_added_again(older, line, monkeypatch,
                                                 capsys):
    monkeypatch.setenv("HOME", str(older.parent))
    rules = older / "AGENTS.md"
    text = f"# Ours\n\n{line.format(page=page(older))}\n"
    rules.write_text(text)
    assert "AGENTS.md has a line of the team's own that loads it" in refresh(
        older, capsys)
    assert rules.read_text() == text
    assert page(older).read_text() == _TEAM_LESSONS


@pytest.mark.parametrize("line", [
    "`@knowledge/team-lessons.md`", "@knowledge/team-lessons.md.bak",
    "@cubs/knowledge/team-lessons.md", "me@knowledge/team-lessons.md",
    "@../cubs/knowledge/team-lessons.md",
    "<!--\n@knowledge/team-lessons.md\n-->",
    "```\n@knowledge/team-lessons.md\n```",
    "~~~ text\n@knowledge/team-lessons.md\n~~~", "@no\0path"])
def test_a_line_that_loads_something_else_or_nothing(older, line):
    rules = older / "AGENTS.md"
    rules.write_text(f"# Ours\n\n{line}\n")
    assert add_lessons(older) == LessonsSync(created=True, loaded=True)
    assert rules.read_text().startswith(f"# Ours\n\n{line}\n\n## What the")


@pytest.mark.parametrize("own_words", [False, True])
def test_the_files_own_line_endings_stay(older, own_words):
    rules = older / "AGENTS.md"
    before = (b"# Ours\r\n" if own_words else
              rules.read_bytes().replace(b"\n", b"\r\n"))
    rules.write_bytes(before)
    assert add_lessons(older).loaded
    after = rules.read_bytes()
    section = _AGENTS_MD_LESSONS.encode().replace(b"\n", b"\r\n")
    assert after.count(b"\n") == after.count(b"\r\n")
    assert after == (before + b"\r\n" + section[:-2] if own_words else
                     _AGENTS_MD.format(team="tigers").encode().replace(
                         b"\n", b"\r\n"))


def test_init_where_a_project_has_its_own_page(tmp_path):
    own = page(tmp_path / "tigers")
    own.parent.mkdir(parents=True)
    own.write_text("- ours\n")
    assert init.main(["--dir", str(tmp_path), "--persona", "chief",
                      "--team", "tigers", "--yes"]) == 0
    assert own.read_text() == "- ours\n"
    assert LINE in (tmp_path / "tigers" / "AGENTS.md").read_text().splitlines()


def test_init_where_a_project_has_its_own_rules(tmp_path, capsys):
    """Whose words stay, and which load the page from the start."""
    team = tmp_path / "tigers"
    team.mkdir()
    (team / "AGENTS.md").write_text("# Our project\n")
    assert init.main(["--dir", str(tmp_path), "--persona", "chief",
                      "--team", "tigers", "--yes"]) == 0
    said = capsys.readouterr()
    assert "Added a page for lessons the whole team shares" in said.err
    text = (team / "AGENTS.md").read_text()
    assert text.startswith("# Our project\n") and LINE in text.splitlines()
    assert page(team).read_text() == _TEAM_LESSONS


def test_init_where_a_project_has_both(tmp_path, capsys):
    team = tmp_path / "tigers"
    (team / "knowledge").mkdir(parents=True)
    page(team).write_text("- ours\n")
    (team / "AGENTS.md").write_text("# Our project\n")
    before = both(team)
    assert init.main(["--dir", str(tmp_path), "--persona", "chief",
                      "--team", "tigers", "--yes"]) == 0
    assert f"`{LINE}` there would" in capsys.readouterr().err
    assert both(team) == before


@pytest.mark.parametrize("text", [
    "# Ours", "# Ours\n", "# Ours\n\nSee `@knowledge/team-lessons.md`.\n\n\n"])
def test_rules_in_the_teams_own_words_get_it_at_the_end(older, text):
    rules = older / "AGENTS.md"
    rules.write_text(text)
    rules.chmod(0o600)
    assert add_lessons(older) == LessonsSync(created=True, loaded=True)
    after = rules.read_text()
    assert after.startswith(text) and after.endswith(f"\n\n{LINE}\n")
    assert rules.stat().st_mode & 0o777 == 0o600


def test_a_v062_team_gets_the_section_where_the_template_has_it(older):
    rules = older / "AGENTS.md"
    rules.write_text(_AGENTS_MD_V062.format(team="tigers"))
    init.refresh_agents_md(older)
    add_lessons(older)
    assert rules.read_text() == _AGENTS_MD.format(team="tigers")


@pytest.mark.parametrize("linked", ["knowledge", "AGENTS.md"])
def test_not_through_a_link(older, tmp_path, capsys, linked):
    """The files are somebody else's, and no worker starts on a link."""
    there = tmp_path / "elsewhere"
    (older / linked).rename(there)
    (older / linked).symlink_to(there)
    rules = (older / "AGENTS.md").read_text()
    out = refresh(older, capsys)
    assert f"note: the page of shared lessons was not added ({linked} is a link)" in out
    assert "put the line `@knowledge/team-lessons.md` in" in out
    assert not page(older).exists()
    assert (older / "AGENTS.md").read_text() == rules


def test_a_link_to_nothing_in_its_place_is_somebodys(older):
    page(older).symlink_to("gone.md")
    assert add_lessons(older) == LessonsSync()
    assert page(older).is_symlink()


def test_no_rules_no_page(older):
    (older / "AGENTS.md").unlink()
    assert add_lessons(older) == LessonsSync()
    assert not page(older).exists()


def test_a_page_that_cannot_be_written(older, capsys):
    (older / "knowledge" / "README.md").unlink()
    (older / "knowledge").rmdir()
    (older / "knowledge").write_text("a file\n")
    rules = (older / "AGENTS.md").read_text()
    assert "was not added (" in refresh(older, capsys)
    assert (older / "AGENTS.md").read_text() == rules


@pytest.mark.parametrize("trouble, why", [
    (init._ChangedUnderUs(), "changed meanwhile"), (OSError("full"), "full")])
def test_rules_that_cannot_be_written_take_the_page_back(
        older, monkeypatch, trouble, why):
    def fails(*args, **kwargs):
        raise trouble
    with monkeypatch.context() as m:
        m.setattr(init, "_replace_file", fails)
        assert why in add_lessons(older).note
    assert not page(older).exists()
    assert add_lessons(older).loaded  # so the next refresh does both
