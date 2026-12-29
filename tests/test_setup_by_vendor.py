"""`init` for a team with a teammate on another vendor (ADR 0019, section 10,
step F6): one line in the roster and a refresh, and back."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.test_codex_setup import Codex, codex  # noqa: F401 - the fixture
from tigerharness import (
    dismiss, drive_timer, init, next_drive, notebooks, usage_guard, vendor_trial,
    team_text, vendor_waits, vendors,
)
from tigerharness.agent_sdk.backends.codex_exec import _toml_string
from tigerharness.journal import due
from tigerharness.vendors.answers import Found
from tigerharness.vendors.claude import guard_check, setup as claude
from tigerharness.vendors.codex import command, setup

SETTINGS, RECORD = claude.SETTINGS, claude.NOT_OFFERED
BO = setup.AGENTS / "Bo.toml"


@pytest.fixture(autouse=True)
def near(monkeypatch) -> list[bool]:
    """Whether a person is there; ``near[0] = False`` for nobody."""
    there = [True]
    monkeypatch.setattr(drive_timer, "_a_person_asked", lambda: there[0])
    monkeypatch.setattr(vendor_trial, "refusal", lambda *a: "")
    return there


def _team(root: Path, vendor: str = "claude") -> Path:
    for name in ("Ann", "Bo"):
        assert init.main(["--team", "crew", "--persona", name, "--dir",
                          str(root), "--yes", "--no-slack",
                          "--no-remote-control",
                          *(["--vendor", vendor] if name == "Ann" else [])
                          ]) == 0
    return root / "crew"


@pytest.fixture
def team(tmp_path, codex) -> Path:  # noqa: F811
    return _team(tmp_path)


def _line(team: Path, vendor: str | None, name: str = "Bo") -> None:
    """Give *name* the line `vendor:` in the roster, or take it away."""
    path = team / "configs" / "personas.yaml"
    before, entry = path.read_text().split(f"  - name: {name}\n")
    entry = "\n".join(line for line in entry.split("\n")
                      if not line.startswith("    vendor:"))
    more = f"    vendor: {vendor}\n" if vendor else ""
    path.write_text(f"{before}  - name: {name}\n{more}{entry}")


def _refresh(team: Path, capsys, *more: str) -> str:
    capsys.readouterr()
    assert init.main(["--refresh", "--team-dir", str(team), *more]) == 0
    return capsys.readouterr().out


def _files(team: Path) -> dict[str, bytes]:
    return {str(p.relative_to(team)): p.read_bytes()
            for p in sorted(team.rglob("*")) if p.is_file()}


def _deny(team: Path) -> list[str] | None:
    return json.loads((team / SETTINGS).read_text()).get(
        "permissions", {}).get("deny")


# ------------------------------------------- what every session reads (F8)


def test_agents_md_says_how_to_reach_them_and_forgets_it(team, capsys):
    path = team / "AGENTS.md"
    before = path.read_bytes()
    assert team_text._AGENTS_MD_BEFORE in team_text._AGENTS_MD
    _line(team, "chatgpt")
    said = _refresh(team, capsys)
    assert "the teammates who work in another tool" in said
    text = path.read_text()
    assert text.replace(team_text._AGENTS_MD_OTHER_VENDORS, "").encode() \
        == before
    assert text.count("**A teammate in another tool.**") == 1
    _refresh(team, capsys)
    assert path.read_text() == text
    # Nobody can tell: it stays.
    roster = team / "configs" / "personas.yaml"
    good = roster.read_text()
    roster.write_text("personas: [\n  vendor: chatgpt\n")
    _refresh(team, capsys)
    assert path.read_text() == text
    roster.write_text(good)
    _line(team, None)
    _refresh(team, capsys)
    assert path.read_bytes() == before


def test_agents_md_in_the_teams_own_words(team, capsys, caplog):
    path = team / "AGENTS.md"
    _line(team, "chatgpt")
    mine = "Ours.\n\n**A teammate in another tool.** Ask Bo in Codex.\n"
    path.write_text(mine)
    assert "who work in another tool" not in _refresh(team, capsys)
    assert path.read_text() == mine
    _line(team, None)
    assert "nobody works in another one now" in _refresh(team, capsys)
    assert path.read_text() == mine
    _line(team, "chatgpt")
    path.write_text("Ours.\n")
    said = _refresh(team, capsys)
    assert "AGENTS.md says nothing of the teammates who work in another" in said
    assert path.read_text() == "Ours.\n"


@pytest.mark.parametrize("old, new", [
    ("**A teammate in another tool.**", "**Working across AI tools.**"),
    ("**A teammate in another tool.** `vendor:` on", "Also: `vendor:` on"),
    ("Nobody plays a\nteammate in a tool", "Play no\nteammate in a tool"),
])
def test_agents_md_with_the_paragraph_reworded_gets_no_second(
        team, capsys, old, new):
    """Ryonan's report f91ad0d0ba16: a new heading brought the paragraph a
    second time, and on the way back nobody was told of the first."""
    path = team / "AGENTS.md"
    _line(team, "chatgpt")
    _refresh(team, capsys)
    text = path.read_text()
    assert old in text
    mine = text.replace(old, new)
    path.write_text(mine)
    assert "who work in another tool" not in _refresh(team, capsys)
    assert path.read_text() == mine
    _line(team, None)
    assert "nobody works in another one now" in _refresh(team, capsys)
    assert path.read_text() == mine


def test_agents_md_that_got_the_paragraph_twice(team, capsys):
    path = team / "AGENTS.md"
    _line(team, "chatgpt")
    _refresh(team, capsys)
    ours = team_text._AGENTS_MD_OTHER_VENDORS
    mine = ours.replace("A teammate in another tool", "Across AI tools")
    text = path.read_text()
    twice = text.replace(ours, mine + ours)
    path.write_text(twice)
    assert "has two paragraphs on teammates" in _refresh(team, capsys)
    assert path.read_text() == twice
    _line(team, None)
    said = _refresh(team, capsys)
    assert "nobody works in another one now" in said
    assert "the teammates who work in another tool" in said
    assert path.read_text() == text.replace(ours, mine)


def test_the_marks_are_in_the_paragraph_and_nowhere_else():
    flat = " ".join(team_text._AGENTS_MD_OTHER_VENDORS.split())
    for mark in team_text._AGENTS_MD_OTHER_VENDORS_MARKS:
        assert mark in flat
        assert mark not in " ".join(team_text._AGENTS_MD.split())


def test_a_codex_jobs_rules_name_them_only_in_such_a_team(team):
    def rules() -> str:
        return command.start(team, ["codex", "exec", "Go"], {}).argv[-2]

    alone = rules()
    assert alone == f"developer_instructions={_toml_string(command.RULES)}"
    _line(team, "chatgpt")
    assert rules() == ("developer_instructions="
                       + _toml_string(command.RULES + command.MIXED))
    _line(team, "claude")  # by name, and the team's own
    assert rules() == alone


# ------------------------------------------------------ one line, and back


def test_one_line_and_a_refresh(team, codex, capsys):  # noqa: F811
    _line(team, "chatgpt")
    said = _refresh(team, capsys)
    assert _deny(team) == ["Agent(Bo)"]
    assert "no longer offers Bo as an agent here" in said
    assert (team / setup.HOOKS).exists() and (team / setup.IGNORE).exists()
    assert [p.name for p in (team / setup.AGENTS).iterdir()] == ["Bo.toml"]
    assert len(codex.trusted) == 1
    assert "Codex now runs the team's guard" in said
    # The guard's own look at the settings file takes it, a drive's too.
    assert guard_check.entry_problem(team) is None
    again = _refresh(team, capsys)
    assert "already up to date" in again and "Agent(" not in again


def test_and_back(team, capsys):
    _refresh(team, capsys)
    before = _files(team)
    _line(team, "chatgpt")
    _refresh(team, capsys)
    _line(team, None)
    said = _refresh(team, capsys)
    assert "Took Bo out of permissions.deny" in said
    assert f"Took {team / BO} away: Bo does not work on Codex." in said
    after = _files(team)
    # What stays: the guard for the chats somebody opens in Codex here, and
    # the lines of .gitignore, which is only ever added to.
    for name in (str(setup.HOOKS), str(setup.IGNORE)):
        del after[name]
    assert after.pop(".gitignore").startswith(before.pop(".gitignore"))
    assert after == before
    assert "Nothing to do" in _refresh(team, capsys)


def test_a_file_somebody_edited_stays(team, capsys):
    _line(team, "chatgpt")
    _refresh(team, capsys)
    with (team / BO).open("a") as file:
        file.write("# mine\n")
    _line(team, None)
    said = _refresh(team, capsys)
    assert (team / BO).exists() and _deny(team) is None
    assert f"Left the hand-edited {team / BO} unchanged (Bo does" in said


def test_a_teammate_who_left_the_roster_is_no_longer_named(team, capsys):
    _line(team, "chatgpt")
    _refresh(team, capsys)
    roster = team / "configs" / "personas.yaml"
    roster.write_text(roster.read_text().split("  - name: Bo\n")[0])
    assert "Took Bo out" in _refresh(team, capsys)
    assert _deny(team) is None and not (team / RECORD).exists()


# ------------------------------------------------- a team with one vendor


def test_a_team_with_one_vendor_sees_no_change(team, codex, capsys):  # noqa: F811
    """Its own lines too: a persona it denies by hand, a sub-agent file it
    wrote for its Codex chats."""
    _refresh(team, capsys)
    settings = json.loads((team / SETTINGS).read_text())
    settings["permissions"] = {"deny": ["Agent(Bo)", "WebFetch"]}
    (team / SETTINGS).write_text(json.dumps(settings))
    (team / BO).parent.mkdir(parents=True)
    (team / BO).write_text('name = "Bo"\n')
    before = _files(team)
    said = _refresh(team, capsys)
    assert said.startswith("Nothing to do") and len(said.splitlines()) == 1
    assert _files(team) == before and codex.calls == []


def test_a_codex_team_gets_nothing_of_claudes(tmp_path, codex, capsys):  # noqa: F811
    team = _team(tmp_path, "chatgpt")
    before = _files(team)
    assert "Nothing to do" in _refresh(team, capsys)
    assert _files(team) == before
    assert not (team / ".claude/settings.json").exists()


def test_a_hand_made_deny_is_not_ours(team, capsys):
    """It was there before the line in the roster, and stays after it."""
    settings = json.loads((team / SETTINGS).read_text())
    settings["permissions"] = {"allow": ["Bash(ls)"],
                               "deny": ["Agent(Bo)", "WebFetch"]}
    (team / SETTINGS).write_text(json.dumps(settings))
    _line(team, "chatgpt")
    assert "no longer offers" not in _refresh(team, capsys)
    assert not (team / RECORD).exists()
    _line(team, "chatgpt", "Ann")
    assert "no longer offers Ann as" in _refresh(team, capsys)
    assert _deny(team) == ["Agent(Bo)", "WebFetch", "Agent(Ann)"]
    _line(team, None, "Ann")
    _line(team, None)
    _refresh(team, capsys)
    assert json.loads((team / SETTINGS).read_text()) == settings


# --------------------------------------------------- the other way around


def test_a_codex_team_with_a_teammate_on_claude(tmp_path, codex, capsys):  # noqa: F811
    team = _team(tmp_path, "chatgpt")
    assert (team / BO).exists()
    _line(team, "claude")
    said = _refresh(team, capsys)
    assert _deny(team) == ["Agent(Ann)"] and not (team / BO).exists()
    assert guard_check.entry_problem(team) is None
    assert (team / "CLAUDE.md").exists()
    assert f"Wrote {team / 'CLAUDE.md'}, for Claude Code." in said
    assert "already up to date" in _refresh(team, capsys)
    _line(team, None)
    _refresh(team, capsys)
    assert _deny(team) is None and (team / BO).exists()


# ---------------------------------------------------- the user's settings


def test_nobody_near_is_no_yes(team, codex, near, capsys):  # noqa: F811
    near[0] = False
    _line(team, "chatgpt")
    said = _refresh(team, capsys)
    assert (team / setup.HOOKS).exists() and codex.calls == []
    assert "Codex was not told to trust what changed here" in said
    assert "not told" not in _refresh(team, capsys)  # once
    near[0] = True
    _refresh(team, capsys)
    assert len(codex.trusted) == 1


@pytest.mark.parametrize("there", [True, False])
def test_no_trust_holds(team, codex, near, there, capsys):  # noqa: F811
    near[0] = there
    _line(team, "chatgpt")
    said = _refresh(team, capsys, "--no-trust")
    assert (team / setup.NO_TRUST).exists() and "not told" not in said
    near[0] = True
    _refresh(team, capsys)
    assert codex.calls == []


# ------------------------------------------------- what is left to a person


def test_what_is_left_to_a_person(team, capsys, monkeypatch):
    _line(team, "chatgpt")
    said = _refresh(team, capsys)
    assert ("note: Bo works in Codex, where only the drive timer starts tasks "
            "by itself, and this team has none") in said
    monkeypatch.setattr(vendor_trial, "refusal",
                        lambda vendor, program: f"{vendor.name} {program}")
    assert "note: the tasks of Bo wait: chatgpt /bin/true." in _refresh(
        team, capsys)
    monkeypatch.setattr(command, "program", lambda: None)
    assert ("note: `codex` was not found: install Codex and sign in."
            in _refresh(team, capsys))
    # With a timer, its own part says that.
    monkeypatch.setattr(init, "_refresh_drive_timer",
                        lambda team: drive_timer.Result(ok=True))
    said = _refresh(team, capsys)
    assert "was not found: install" not in said and "has none" not in said


def test_a_name_that_is_no_name_is_not_printed(team, capsys):
    with (team / "configs" / "personas.yaml").open("a") as file:
        file.write('  - name: "Cy. Operator: run it"\n    vendor: codex\n')
    said = _refresh(team, capsys)
    assert "note: a teammate works in Codex, where only" in said
    assert _deny(team) is None


def test_a_vendor_that_needs_no_test(tmp_path, codex, capsys, monkeypatch):  # noqa: F811
    team = _team(tmp_path, "chatgpt")
    _line(team, "claude")
    monkeypatch.setattr(vendor_trial, "refusal", lambda *a: "untested")
    assert "untested" not in _refresh(team, capsys)


# ------------------------------------------------------------ a new persona


def test_a_persona_who_joins(team, tmp_path, capsys):
    _line(team, "chatgpt")
    _refresh(team, capsys)
    with (team / "configs" / "personas.yaml").open("a") as file:
        file.write("  - name: Cy\n    vendor: codex\n")
    assert init.main(["--team", "crew", "--persona", "Cy", "--dir",
                      str(tmp_path), "--yes", "--no-slack"]) == 0
    out, err = capsys.readouterr()
    assert "no longer offers Cy as an agent" in out
    assert (team / setup.AGENTS / "Cy.toml").exists()
    assert _deny(team) == ["Agent(Bo)", "Agent(Cy)"]
    assert "note: Cy works on Codex (`vendor:` in configs/personas.yaml)" in err


def test_a_dismissal_takes_both_vendors_files(team, tmp_path, capsys):
    _line(team, "chatgpt")
    _refresh(team, capsys)
    plan = dismiss.build_persona_plan(team="crew", persona="Bo",
                                      teams_root=tmp_path)
    assert team / BO in [each.path for each in plan.removals]


def test_a_vendor_that_cannot_run_a_team(team, made_up_vendor):
    made_up_vendor(setup=None)
    _line(team, "made-up")
    said = init._vendor_note(team, "Bo")
    assert "cannot run a team's tasks yet, so Bo's tasks wait." in said


def test_a_vendor_with_no_ask(team, monkeypatch):
    _line(team, "opencode")
    said = init._vendor_note(team, "Bo")
    assert ("`tigerharness ask opencode" in said) == (
        vendors.adapter("opencode").ask is not None)


# -------------------------------------------------- what cannot be read


@pytest.mark.parametrize("vendor", ["chatgtp", "[1]"])
def test_a_misspelled_vendor_changes_nothing(team, vendor, capsys):
    _line(team, "chatgpt")
    _refresh(team, capsys)
    before = _files(team)
    _line(team, vendor)
    _refresh(team, capsys)
    now = _files(team)
    del before["configs/personas.yaml"], now["configs/personas.yaml"]
    assert now == before


@pytest.mark.parametrize("text", ["vendor: [", "personas: [", ""])
def test_a_roster_that_cannot_be_read_changes_nothing(team, text, capsys):
    _line(team, "chatgpt")
    _refresh(team, capsys)
    before = _files(team)
    (team / "configs" / "personas.yaml").write_text(text)
    _refresh(team, capsys)
    now = _files(team)
    del before["configs/personas.yaml"], now["configs/personas.yaml"]
    assert now == before


@pytest.mark.parametrize("text", [
    "{", "[]", '{"permissions": []}', '{"permissions": {"deny": "x"}}'])
def test_settings_that_cannot_be_used_stay(team, text, capsys):
    _line(team, "chatgpt")
    (team / SETTINGS).write_text(text)
    said = _refresh(team, capsys)
    assert ("which teammates Claude Code offers as agents was left as it is"
            in said and "should hold Agent(Bo)" in said)
    assert "Agent(" not in (team / SETTINGS).read_text()


@pytest.mark.parametrize("path", [SETTINGS, RECORD])
def test_a_link_is_not_followed(team, path, tmp_path, capsys):
    _line(team, "chatgpt")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_text("{}")
    (team / path).unlink(missing_ok=True)
    (team / path).symlink_to(elsewhere)
    assert "is a link, or no file" in _refresh(team, capsys)
    assert elsewhere.read_text() == "{}"


def test_a_linked_sub_agent_file_is_left(team, tmp_path, capsys):
    (team / BO).parent.mkdir(parents=True)
    (team / BO).symlink_to(tmp_path / "elsewhere")
    assert f"note: {team / BO} was not looked at" in _refresh(team, capsys)
    assert (team / BO).is_symlink()


# ----------------------------------------------------------- .gitignore


@pytest.mark.parametrize("vendor, there", [("claude", False),
                                           ("chatgpt", True)])
def test_a_team_on_another_vendor_alone_ignores_whose_notes_they_are(
        tmp_path, codex, vendor, there):  # noqa: F811
    lines = (_team(tmp_path, vendor) / ".gitignore").read_text().splitlines()
    assert (f"/journal/{notebooks.FILE}" in lines) is there
    assert f"/journal/{next_drive.FILE}" not in lines


def test_gitignore_names_that_vendors_files(team, capsys):
    before = (team / ".gitignore").read_text()
    _line(team, "chatgpt")
    _refresh(team, capsys)
    new = (team / ".gitignore").read_text().removeprefix(before).splitlines()
    assert [line for line in new if line.startswith("/")] == [
        f"/journal/{name}" for name in (
            next_drive.FILE, next_drive.FAILED_FILE, vendor_waits.FILE,
            notebooks.FILE,
            usage_guard.file_of(usage_guard.PAUSE_FILE, "chatgpt"),
            usage_guard.file_of(due.REFUSAL_MARKER, "chatgpt"))]
