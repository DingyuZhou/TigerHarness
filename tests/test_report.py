"""``tigerharness report``: what it takes out, and the link it prints."""
from __future__ import annotations

import re
import time
import urllib.parse
from pathlib import Path

import pytest

from tigerharness import report
from tigerharness.cli import main

GOOD = "# journal claim says 0 tries\n\nIt should say 5.\n\n    exit 1\n"


@pytest.fixture
def team(tmp_path, monkeypatch):
    """A team folder in a home folder, with nobody's real values about."""
    home = tmp_path / "homes" / "rei"
    root = home / "teams" / "Acme"
    (root / "configs").mkdir(parents=True)
    (root / "configs" / "personas.yaml").write_text("personas: []\n")
    monkeypatch.setenv("HOME", str(home))
    for name in ("LOGNAME", "USER"):
        monkeypatch.setenv(name, "rei")
    monkeypatch.delenv("TIGERHARNESS_SLACK_ENV", raising=False)
    monkeypatch.setattr(report, "describe", lambda: "tigerharness 9.9.9")
    monkeypatch.chdir(root)
    return root


def _run(team: Path, text: str, capsys) -> tuple[int, str, str]:
    (team / "bug.md").write_text(text)
    code = main(["report", "bug.md"])
    out, err = capsys.readouterr()
    return code, out, err


def _opened(out: str) -> dict[str, str]:
    """What GitHub's page would hold, from the printed link."""
    url = next(line for line in out.splitlines()
               if line.startswith(report.NEW_ISSUE + "?"))
    asked = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query,
                                  strict_parsing=True)
    assert all(len(v) == 1 for v in asked.values())
    return {k: v[0] for k, v in asked.items()}


def test_the_link_opens_the_page_filled_in(team, capsys):
    code, out, err = _run(team, GOOD, capsys)
    assert (code, err) == (0, "")
    page = _opened(out)
    assert page["title"] == "journal claim says 0 tries"
    assert page["body"].startswith("It should say 5.\n\n    exit 1\n\n---\n"
                                   "tigerharness 9.9.9; Python 3.")
    # The person reads the same text here, and is told that nothing went out.
    assert page["body"] in out
    assert "Taken out: nothing." in out
    assert "Nothing was sent." in out
    assert report.PRIVATE in out
    assert (team / "bug.md").read_text() == GOOD


def test_what_must_not_go_public_is_taken_out(team, capsys, monkeypatch):
    (team / "configs" / ".env").write_text(
        "# SLACK_OLD=commented-out-value\nexport SLACK_BOT_TOKEN='s3cr3t-of-"
        "the-team'\nHOOK_URL=https-hook-9911 # the hook\nDEBUG=true\nplain\n")
    (team.parent / ".env").write_text("DB=folder-above-value\n")
    away = team.parents[2] / "elsewhere.env"
    away.write_text("X=named-by-variable\n")
    monkeypatch.setenv("TIGERHARNESS_SLACK_ENV", str(away))
    monkeypatch.setenv("MY_API_KEY", "from-the-environment")
    monkeypatch.setenv("EDITOR", "vim-with-options")
    gone = [
        "s3cr3t-of-the-team", "https-hook-9911", "folder-above-value",
        "named-by-variable", "from-the-environment",
        "ghp_" + "a1B2" * 9, "sk-ant-api03-" + "x" * 40,
        "sk-proj-" + "y" * 30, "xoxb-" + "1" * 12 + "-" + "2" * 12,
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJl",
        "rei:hunter2@", "0123456789abcdefABCDEF==",
        str(team), str(team.parents[1]), "/home/mei", "/Users/kay",
        "ana.b+c@mail.example.com", "drwx rei staff", "-home-rei-teams"]
    code, out, err = _run(team, "\n".join([
        f"notify fails in {team.parents[1]}/x",
        *gone[:10], "fatal: https://rei:hunter2@git.example.com/x.git",
        "Authorization: Bearer 0123456789abcdefABCDEF==",
        f'File "{team}/run.py", {team}s, /home/mei/a /Users/kay/b',
        "write to ana.b+c@mail.example.com", "drwx rei staff",
        "-home-rei-teams", "a reindeer, vim-with-options, DEBUG=true",
        "ssh git@github.com: denied; claude-drive-acme@20261225-x.service",
        ]), capsys)
    assert (code, err) == (0, "")
    page = _opened(out)
    for text in (out, page["title"] + "\n" + page["body"]):
        for secret in gone:
            assert secret not in text, secret
    assert page["title"] == "notify fails in ~/x"
    for kept in ('File "[team]/run.py"', "~/a ~/b", "write to [email]",
                 "https://[login]@git.example.com/x.git",
                 "Authorization: Bearer [token]", "drwx [user] staff",
                 "a reindeer, vim-with-options, DEBUG=true",
                 "ssh git@github.com: denied",
                 "claude-drive-acme@20261225-x.service"):
        assert kept in page["body"], kept
    assert "a secret's value (5x)" in out
    assert "an email address (1x)" in out


def test_a_users_name_that_is_a_word_of_the_report_stays(
        team, capsys, monkeypatch):
    for user in ("claude", "dev"):
        monkeypatch.setenv("LOGNAME", user)
        _, out, _ = _run(team, "claude -p dies\nwith /dev/null", capsys)
        page = _opened(out)
        assert page["title"] == "claude -p dies"
        assert page["body"].startswith("with /dev/null\n")


def test_no_team_and_no_home(tmp_path, capsys, monkeypatch):
    """A person outside any team, whose home is ``/`` (a container)."""
    monkeypatch.setenv("HOME", "/")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "b.md").write_text(f"Fails\nin {tmp_path}/x and /etc/hosts, 1 / 2")
    assert report.main(["b.md"]) == 0
    assert "and /etc/hosts, 1 / 2" in _opened(capsys.readouterr().out)["body"]


def test_an_env_file_that_cannot_be_read_is_said(team, capsys, monkeypatch):
    env = team / "configs" / ".env"
    env.write_text("A=never-looked-for\n")

    def refuse(path):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(report, "_values", refuse)
    code, out, _ = _run(team, GOOD, capsys)
    assert code == 0
    assert f"careful: {env} could not be read" in out


def test_from_the_projects_folder_the_teams_values_go_too(
        team, tmp_path, capsys, monkeypatch):
    """The session stands in the project; the report is in its team."""
    (team / "configs" / ".env").write_text("DB=fakepass-9f8e7d\n")
    away = tmp_path / "project"
    away.mkdir()
    monkeypatch.chdir(away)
    (team / "bug.md").write_text(f"Fails\nwith fakepass-9f8e7d in {team}/x")
    assert main(["report", str(team / "bug.md")]) == 0
    out = capsys.readouterr().out
    assert _opened(out)["body"].startswith("with [secret] in [team]/x\n")
    assert "careful" not in out
    # The project's own .env says nothing of the team's.
    (away / ".env").write_text("PORT=8000\n")
    (away / "bug.md").write_text(GOOD)
    assert main(["report", "bug.md"]) == 0
    assert "so no team's .env values were looked for" in capsys.readouterr().out


@pytest.mark.parametrize("text,left", [
    ("https://hooks.slack.com/services/T0/B0/abcdefgh",
     "https://hooks.slack.com/services/[token]"),
    ("Authorization: token 0123456789abcdefABCDEF",
     "Authorization: token [token]"),
    ("X-Api-Key: abcdef0123", "X-Api-Key: [secret]"),
    ("password: correct-horse", "password: [secret]"),
    ('{"password": "hunter2-hunter2", "a": 1}',
     '{"password": "[secret]", "a": 1}'),
    ("aws_secret_access_key = AbCd/ef+gh12", "aws_secret_access_key = "
                                             "[secret]"),
    ("sk_live_" + "a1" * 12, "[token]"),
    # What a report needs stays.
    *((same, same) for same in (
        "input_tokens: 123456789", "tokens: 12.5k/200k",
        "InvalidTokenError: Signature verification failed",
        "SLACK_BOT_TOKEN: missing_scope",
        "the token TIGERHARNESS_SLACK_ENV is not set",
        "token src/tigerharness/helpers/lead.py",
        "def post(token: Optional[str], text)",
        "asks for the password:\n\ntigerharness notify text hello",
        "secret=12345678901")),
    ("@anthropic-ai/claude-code@2.0.14", "@anthropic-ai/claude-code@2.0.14"),
    ("x@job.service.d/override.conf", "x@job.service.d/override.conf"),
    ("on localhost", "on localhost"),
])
def test_shapes(team, text, left):
    (team / ".env").write_text("HOST=localhost\n")
    private, careful = report.secrets([team])
    assert careful == []
    assert report.scrub(text, [team], private)[0] == left


@pytest.mark.parametrize("text,why", [
    ("", "needs a title"),
    ("only a title\n\n", "needs a title"),
    ("###\nand a text", "needs a title"),
    ("t" * 201 + "\ntext", "over 200 characters"),
    ("title\n" + "赤" * 700, "too long for a link: 6"),
    ("title\n" + "x" * report.FILE_MAX, "over 64 KB"),
    ("title\n-----BEGIN RSA PRIVATE KEY-----\nMII", "line 2: a token or key"),
])
def test_refused(team, capsys, text, why):
    code, out, err = _run(team, text, capsys)
    assert (code, out) == (1, "")
    assert why in err


def test_a_missing_file(team, capsys):
    assert main(["report", "none.md"]) == 1
    assert "cannot read none.md: No such file" in capsys.readouterr().err


def test_without_a_file_the_link_opens_an_empty_form(team, capsys):
    assert main(["report"]) == 0
    out = capsys.readouterr().out
    page = _opened(out)
    assert "title" not in page
    assert "**The command:**" in page["body"]
    assert "tigerharness 9.9.9; Python 3." in page["body"]
    assert report.PRIVATE in out


@pytest.mark.parametrize("line", [
    "a" * 60_000, "a@" * 30_000, "://" * 20_000, "sk-" * 20_000,
    "Bearer " * 8_000, "a." * 30_000, "x@" + "a." * 30_000,
    "eyJ" + "a" * 50_000 + "." * 9_000, "/home/" * 10_000,
    "token" * 12_000, "password=" * 7_000, "token" + " " * 60_000])
def test_a_long_line_costs_little(team, line):
    started = time.thread_time()
    report.scrub(line, [team], [])
    assert time.thread_time() - started < 3


def test_the_skill_names_the_command_as_it_is():
    skill = (Path(report.__file__).parent / "_bundled_skills" / "report-bug"
             / "SKILL.md").read_text()
    assert re.search(r"`tigerharness report <file>`", skill)
