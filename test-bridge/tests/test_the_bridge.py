"""The example ``examples/browser-line/``: a virtual machine tests a site in
the Safari or the Chrome of the Mac it runs on.

No Mac here. ``browser_line/safaridriver.py`` speaks safaridriver's HTTP and
``browser_line/chrome.py`` Chrome's DevTools protocol, a script called
``limactl`` runs its words on this computer, and the site comes from a
throwaway git repository. The program between them is the real one. Three tests
need a real Chrome or Chromium, and skip where there is none.
"""
from __future__ import annotations

import base64
import contextlib
import http.client
import http.server
import json
import os
import pty
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "browser-line"
_FOLDERS = [str(EXAMPLE / "mac"), str(EXAMPLE / "box")]
sys.path[:0] = _FOLDERS
import ask as ask_box  # noqa: E402
import browser_line  # noqa: E402
import hand  # noqa: E402
import line_browser  # noqa: E402
import line_chrome  # noqa: E402
import line_front  # noqa: E402
import line_git  # noqa: E402
import line_requests  # noqa: E402
import line_safari  # noqa: E402
import line_vm  # noqa: E402
from line_requests import Failed, Refused  # noqa: E402

del sys.path[:len(_FOLDERS)]

ESCAPE = "\x1b[2J\x1b]0;gone\x07"


def git(folder: Path, *words: str) -> str:
    """git in *folder*, as somebody called Ada."""
    who = {f"GIT_{x}_{y}": z for x in ("AUTHOR", "COMMITTER")
           for y, z in (("NAME", "Ada"), ("EMAIL", "ada@example.com"))}
    return subprocess.run(
        ["git", "-C", str(folder), *words], check=True, capture_output=True,
        text=True, env={**os.environ, **who, "GIT_CONFIG_GLOBAL": "/dev/null",
                        "GIT_CONFIG_NOSYSTEM": "1"}).stdout.strip()


def script(path: Path, text: str) -> Path:
    """An executable *path* for ``sh``."""
    path.write_text(f"#!/bin/sh\n{text}\n")
    path.chmod(0o755)
    return path


def gone(pid: int) -> bool:
    """Whether *pid* ends within a moment. (One that nobody waited for yet
    has ended too.)"""
    for _ in range(100):
        try:
            state = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2]
        except OSError:
            return True
        if state.split()[0] == "Z":
            return True
        time.sleep(0.05)
    return False


class World:
    """The Mac, the machine and the repository, in one folder."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.home = folder / "mac"
        self.home.mkdir()
        self.vm = folder / "vm"
        self.origin = folder / "origin"
        shutil.copytree(EXAMPLE / "site", self.origin / "site",
                        ignore=shutil.ignore_patterns("__pycache__"))
        git(self.origin, "init", "-q", "-b", "main")
        self.first = self.commit("the site")
        self.driver = folder / "driver"
        self.driver.mkdir()
        for name in ("safaridriver", "chrome"):
            script(self.driver / name, shlex.join([
                "exec", sys.executable,
                str(ROOT / "tests" / "browser_line" / f"{name}.py"),
                str(self.driver)]) + ' "$@"')
        self.bin = folder / "bin"
        self.bin.mkdir()
        script(self.bin / "limactl",
               'echo "This computer is ready for a helper."\n'
               '[ "$1 $2 $3 $4" = "shell --workdir / helper" ] || exit 9\n'
               'shift 4; exec "$@"')
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]
        self.database = folder / "customers.db"
        subprocess.run([sys.executable, EXAMPLE / "site" / "fill.py",
                        self.database], check=True, capture_output=True)
        self.command = [sys.executable, "app.py", "--port", str(self.port)]
        self.environment: dict[str, str] = {}
        self.mac: dict[str, object] = {}
        self.others: list[str] = []
        self.answers: list[str | None] = []
        self.lines: list[browser_line.Line] = []

    def commit(self, message: str) -> str:
        """Commit all there is in the repository."""
        git(self.origin, "add", "-A")
        git(self.origin, "commit", "-q", "--allow-empty", "-m", message)
        return git(self.origin, "rev-parse", "HEAD")

    def settings(self, path: Path) -> Path:
        """Write the settings file."""
        text = lambda x: json.dumps(x)  # noqa: E731  JSON's texts are TOML's
        extra = "\n".join(f"{k} = {text(v)}"
                          for k, v in self.environment.items())
        mac = "\n".join(f"{k} = {text(v)}" for k, v in {
            "chrome": str(self.driver / "chrome"), **self.mac}.items())
        path.write_text(f"""
            [vm]
            way = "limactl"
            name = "helper"
            box = {text(str(EXAMPLE / "box"))}
            folder = {text(str(self.vm))}
            [site]
            repository = {text(self.origin.as_uri())}
            branches = ["main"]
            folder = "site"
            command = {text(self.command)}
            address = "http://localhost:{self.port}"
            others = {text(self.others)}
            database_variable = "SITE_DATABASE"
            database = {text(str(self.database))}
            [site.environment]
            {extra}
            [mac]
            folder = {text(str(self.home))}
            driver = {text(str(self.driver / "safaridriver"))}
            minutes = 30
            {mac}
            """)
        return path

    def line(self) -> browser_line.Line:
        """The Mac's program, up to its loop."""
        line = browser_line.Line(
            browser_line.load(self.settings(self.folder / "settings.toml")))
        self.lines.append(line)
        return line

    def plan(self, **how: object) -> None:
        """How the browser misbehaves from now on."""
        (self.driver / "plan.json").write_text(json.dumps(how))

    def calls(self, what: str) -> list:
        """What the browser was sent at the path *what* (Safari), or as that
        command (Chrome)."""
        calls = map(json.loads, (self.driver / "calls").read_text().splitlines())
        return [body for *_, asked, body in calls if asked.endswith(what)]

    def log(self) -> str:
        """The program's log."""
        return (self.home / "log.txt").read_text()


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A `World` whose person at the Mac types what ``world.answers`` has (or
    is away, at None), and then no."""
    made = World(tmp_path)
    monkeypatch.setenv("PATH", f"{made.bin}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("SITE_DATABASE", raising=False)
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setattr(browser_line, "typed", lambda *_: made.answers.pop(0)
                        if made.answers else "no")
    yield made
    for line in made.lines:
        line.end("the test's own end")


def ask(line: browser_line.Line, do: str, **fields: str) -> tuple[bool, str]:
    """What the program answers to one request."""
    ok, said, _ = line.handle(json.dumps({"do": do, **fields}))
    return ok, said


def started(world: World, **fields: str) -> browser_line.Line:
    """The program with a test of ``main`` that runs."""
    world.answers = ["yes"]
    line = world.line()
    ok, said = ask(line, "test", branch="main", **fields)
    assert ok, said + world.log()
    return line


@pytest.fixture
def running(world):
    """The program with a test that runs, where the browser does not matter."""
    return started(world)


@pytest.fixture(params=["safari", "chrome"])
def browsing(world, request):
    """The program with a test that runs, in each browser."""
    return started(world, browser=request.param)


@pytest.fixture
def in_chrome(world):
    """The program with a test that runs in Chrome."""
    return started(world, browser="chrome")


# The requests.


@pytest.mark.parametrize(("raw", "why"), [
    ("", "not JSON"),
    ("[" * 5000, "not JSON"),
    ('"test"', "not an object"),
    ('{"do": ["test"]}', "not an object"),
    ('{"do": "run", "command": "id"}', "no request called run"),
    ('{"do": "stop"}', "no request called stop"),
    ('{"do": "__init__"}', "no request called __init__"),
    ('{"do": "done", "path": "/"}', "exactly these fields: none"),
    ('{"do": "open"}', "exactly these fields: path"),
    ('{"do": "open", "path": 1}', "path must be"),
    ('{"do": "open", "path": "@evil.example/"}', "path must be"),
    ('{"do": "open", "path": ".evil.example/"}', "path must be"),
    ('{"do": "open", "path": "//evil.example/"}', "path must be"),
    ('{"do": "open", "path": "/\\\\evil.example/"}', "path must be"),
    ('{"do": "open", "path": "/a\\nb"}', "path must be"),
    (json.dumps({"do": "open", "path": "/" + "a" * 2000}), "path must be"),
    ('{"do": "test", "branch": "--upload-pack=id"}', "branch must be"),
    ('{"do": "test", "branch": "a..b"}', "branch must be"),
    ('{"do": "test", "branch": "main; id"}', "branch must be"),
    ('{"do": "test", "branch": "main\\n"}', "branch must be"),
    ('{"do": "test", "browser": "chrome"}', "exactly these fields: branch, "
                                            "browser"),
    ('{"do": "test", "branch": "main", "browser": "../x"}', "browser must be"),
    ('{"do": "test", "branch": "main", "browser": null}', "browser must be"),
    (json.dumps({"do": "test", "branch": "a" * 101}), "branch must be"),
    ('{"do": "click", "target": ""}', "target must be"),
    (json.dumps({"do": "click", "target": "a" * 201}), "target must be"),
    (json.dumps({"do": "type", "target": "Name", "text": "a" * 501}),
     "text must be"),
    # WebDriver's Command key, and the end of a line.
    ('{"do": "type", "target": "Name", "text": "\\ue03dv"}', "text must be"),
    ('{"do": "type", "target": "Name", "text": "a\\n"}', "text must be"),
    (json.dumps({"do": "done", "x": "a" * 8192}), "too long"),
])
def test_anything_else_is_refused_and_logged(world, raw, why):
    line = world.line()
    ok, said, picture = line.handle(raw)
    assert (ok, picture) == (False, "")
    assert said.startswith("refused: ") and why in said
    assert said in world.log()
    assert line.refused == 1


def test_after_many_refusals_the_program_stops(world, monkeypatch):
    line = world.line()
    given = []
    monkeypatch.setattr(line.machine, "take", lambda: ("0" * 16, "junk"))
    monkeypatch.setattr(line.machine, "answer", lambda *x: given.append(x))
    line.serve()
    assert len(given) == browser_line.MOST_REFUSED
    assert "stopped" in world.log().splitlines()[-1]


def test_the_screen_and_the_log_show_no_escape_codes(
        world, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "300")
    line = world.line()
    line.handle(json.dumps({"do": f"{ESCAPE}\u202e\u0301\ud800"}))
    for told in (capsys.readouterr().out, world.log()):
        assert re.search(r"\\x1b\[2J.*\\u202e\\u0301\\ud800", told)
        assert told.isprintable() or set(told) - {"\n"} <= {
            c for c in told if c.isprintable()}


# The commit, and the yes.


def test_a_branch_that_the_settings_do_not_name(world):
    git(world.origin, "branch", "other")
    world.answers = ["yes"]
    ok, said = ask(world.line(), "test", branch="other")
    assert not ok and "not in the settings" in said
    assert not (world.home / "commits.git").exists()


def test_no_yes_no_start_and_no_second_question(world, capsys):
    line = world.line()
    world.answers = ["y", "yes"]
    for why in ("did not say yes", "said no to this commit"):
        ok, said = ask(line, "test", branch="main")
        assert not ok and why in said
    assert world.answers == ["yes"]
    assert "it says it is by: Ada <ada@example.com>" in capsys.readouterr().out
    assert not (world.home / "allowed.json").exists()
    assert not (world.driver / "calls").exists()
    assert not list(world.home.glob("run-*"))


def test_a_commit_that_got_a_yes_runs_again_without_one(world, running, capsys):
    assert ask(running, "done")[0]
    capsys.readouterr()
    ok, said = ask(running, "test", branch="main")
    assert ok, said
    assert "NEW:" not in capsys.readouterr().out


def test_a_yes_is_for_one_command(world, running):
    assert ask(running, "done")[0]
    world.command = [*world.command, "--port", str(world.port)]
    ok, said = ask(world.line(), "test", branch="main")
    assert not ok and "did not say yes" in said


def test_nobody_answers_and_the_next_question_is_told_apart(world, capsys):
    """Else a yes meant for the commit they read about could go to a later
    one, whose question looks the same."""
    line = world.line()
    world.answers = [None]
    ok, said = ask(line, "test", branch="main")
    assert not ok and "nobody at the Mac answered in 5 minutes" in said
    second = world.commit("the site")
    capsys.readouterr()
    world.answers = [None]  # still away: the new question stays unseen
    assert "nobody at the Mac" in ask(line, "test", branch="main")[1]
    shown = capsys.readouterr().out
    assert (f"The question about commit {world.first[:12]} is over. A new one "
            f"is about ANOTHER COMMIT, {second[:12]}.") in shown
    assert "NEW:" not in shown
    world.answers = ["yes", "yes"]  # the first is only an Enter
    ok, said = ask(line, "test", branch="main")
    assert ok and second[:12] in said and world.answers == []
    assert "is about ANOTHER COMMIT" in capsys.readouterr().out


def test_a_commit_cannot_paint_a_question_of_its_own(world, running, capsys):
    """A long name went on in the next row of the Terminal, and could look
    like the program's own lines there."""
    ask(running, "done")
    capsys.readouterr()
    fake = "NEW: the machine asks to run commit 3f1c"
    for n in range(5):
        (world.origin / "site" / f"z{n}{' ' * 60}{fake}{' ' * 90}x").write_text("")
    (world.origin / "site" / ("\u3164" * 60)).write_text("")
    (world.origin / "site" / ("\u4e16" * 70)).write_text("")
    world.commit("typo" + " " * 70 + fake)
    ask(running, "test", branch="main")
    rows = capsys.readouterr().out.splitlines()
    theirs = [x for x in rows if re.match(r" +(new  |it says it does:)", x)]
    assert len(theirs) == browser_line.LISTED + 1
    for row in theirs:
        assert "  " not in re.sub(r"^ +(new|it says it does:) +", "", row), row
        assert len(row) + row.count("\u4e16") <= 80  # that one is two wide
        assert "\u3164" not in row
    assert [x for x in rows if x.startswith("NEW:")] == [
        x for x in rows if x.startswith("NEW: the machine asks to run commit "
                                        f"{running.asked}")]
    assert "  7 files in site changed since then:" in rows
    assert "    AND 1 MORE, NOT SHOWN HERE" in rows


def test_the_first_question_shows_the_site_alone_and_how_to_read_it(
        world, capsys):
    """What lies outside the site's folder is not written out either."""
    (world.origin / "other").write_text("somewhere-else")
    world.commit("more")
    line = world.line()
    ask(line, "test", branch="main")
    rows = [x.strip() for x in capsys.readouterr().out.splitlines()]
    first = rows.index("5 files in site (your first yes: nothing to compare "
                       "with):") + 1
    assert rows[first:first + 6] == [
        f"new      site/{x}" for x in ("SPOILERS.md", "app.py", "fill.py",
                                       "page.css", "page.js")] + [
        "To read what is in them, in another Terminal window:"]
    command = next(x for x in rows if x.startswith("git --git-dir="))
    read = subprocess.run(["sh", "-c", command.replace("less", "cat")],
                          capture_output=True, text=True, check=True).stdout
    assert '+    """Serve until stopped."""' in read
    assert "somewhere-else" not in read
    assert sorted(os.listdir(written(world))) == ["site"]


def test_the_longest_question_fits_in_a_small_window(world, running, capsys):
    """Nobody reads what has scrolled away: 24 rows of 80."""
    ask(running, "done")
    for n in range(9):
        (world.origin / "site" / f"{'long-name-' * 9}{n}").write_text("x")
        name = f"{'Somebody ' * 12}{n}"
        git(world.origin, "add", "-A")
        git(world.origin, "-c", f"user.name={name}", "commit", "-q", "-m",
            "words " * 30, f"--author={name} <a@example.com>")
    capsys.readouterr()
    ask(running, "test", branch="main")
    shown = capsys.readouterr().out.partition("NEW:")[2].partition("\n2")[0]
    assert "AND 7 MORE PEOPLE" in shown and "AND 3 MORE, NOT" in shown
    # As long as the example's own lines would be.
    for theirs, usual in (
            (str(world.home), "/Users/somebody/browser-line"),
            (world.origin.as_uri(), "https://github.com/DingyuZhou/"
                                    "TigerHarness.git"),
            (" -- site", " -- examples/browser-line/site"),
            (shlex.join(world.command), "python3 app.py --port 3100")):
        assert theirs in shown
        shown = shown.replace(theirs, usual)
    rows = sum(max(1, -(-len(x) // 80)) for x in shown.splitlines())
    assert rows + 1 <= 24, shown  # and the row of the answer


def test_the_same_site_in_another_commit_needs_no_question(
        world, running, capsys):
    """Most commits change something else. The site's folder is all that
    counts, for nothing else is written out."""
    (world.origin / "other").write_text("x")
    second = world.commit("elsewhere")
    capsys.readouterr()
    ok, said = ask(running, "test", branch="main")
    assert ok and second[:12] in said
    assert "NEW:" not in capsys.readouterr().out
    assert (f"no question: the site in commit {second} is the same as in "
            f"{world.first}, which got your yes") in world.log()
    (world.origin / "site" / "page.css").write_text("x")
    world.commit("the site")
    assert "did not say yes" in ask(running, "test", branch="main")[1]
    assert "NEW:" in capsys.readouterr().out


def test_the_question_shows_what_changed_and_nothing_a_commit_draws(
        world, running, capsys):
    ask(running, "done")
    capsys.readouterr()
    (world.origin / "site" / f"{ESCAPE}\nNo files changed").write_text("x")
    (world.origin / "site" / "app.py").write_text("changed")
    (world.origin / "site" / "fill.py").unlink()
    (world.origin / "site" / "away").symlink_to("/etc")
    for n in range(browser_line.LISTED):
        (world.origin / "site" / f"z{n}").write_text("x")
    last = world.first
    new = world.commit(f"harmless{ESCAPE}")
    assert not ask(running, "test", branch="main")[0]
    shown = capsys.readouterr().out
    assert set(shown) - {"\n"} == {c for c in set(shown) if c.isprintable()}
    assert f"commit {new}" in shown
    assert (f"  1 commit since your last yes ({last[:12]}), by:\n"
            "    Ada <ada@example.com>\n") in shown
    assert "  10 files in site changed since then:\n" in shown
    for line in ("changed  site/app.py", "deleted  site/fill.py",
                 "new link site/away",
                 r"new      site/\x1b[2J\x1b]0;gone\x07\nNo files changed"):
        assert f"    {line}\n" in shown
    assert "AND 4 MORE, NOT SHOWN HERE" in shown


def test_the_commit_on_the_screen_is_the_one_that_runs(world, monkeypatch):
    """The branch moves between the yes and the checkout."""
    def yes(*_):
        (world.origin / "site" / "app.py").write_text("raise SystemExit(7)")
        world.commit("moved")
        return "yes"
    monkeypatch.setattr(browser_line, "typed", yes)
    line = world.line()
    ok, said = ask(line, "test", branch="main")
    assert ok and world.first[:12] in said
    assert (line.run / "site/site/app.py").read_bytes() == (
        EXAMPLE / "site/app.py").read_bytes()


def test_what_a_test_changed_in_its_folder_is_not_run_again(world, running):
    (running.run / "site/site/app.py").write_text("raise SystemExit(7)")
    ok, said = ask(running, "test", branch="main")
    assert ok, said


def written(world: World) -> Path:
    """The repository's newest commit, written out."""
    line = world.line()
    folder = world.folder / "out"
    line.commits.write_out(line.commits.fetch("main"), folder)
    return folder


def test_links_and_attributes_of_a_commit_do_nothing(world):
    site = world.origin / "site"
    (site / "away").symlink_to("/etc")
    (site / ".gitattributes").write_text("code working-tree-encoding=UTF-16\n")
    (site / "code").write_bytes("a\n".encode("utf-16"))
    world.commit("tricks")
    out = written(world) / "site"
    assert not (out / "away").is_symlink()
    assert (out / "away").read_text() == "/etc"
    assert (out / "code").read_bytes() == b"a\n"
    assert os.access(out / "app.py", os.X_OK) == os.access(
        site / "app.py", os.X_OK)


def test_a_site_folder_of_another_case_gets_no_question(world, capsys):
    """A Mac would run it, and the command to read it would show nothing."""
    git(world.origin, "mv", "site", "Site")
    world.commit("another case")
    world.answers = ["yes"]
    ok, said = ask(world.line(), "test", branch="main")
    assert not ok and "has no folder site" in said
    assert world.answers == ["yes"] and "NEW:" not in capsys.readouterr().out


def test_a_site_may_be_the_whole_repository(world):
    (world.origin / "other").write_text("x")
    world.commit("more")
    commits = world.line().commits
    commit = commits.fetch("main")
    assert len(commits.changes(commit, None)) == 5
    commits.site = "."
    assert len(commits.changes(commit, None)) == 6


def test_a_copy_that_was_left_half_made_is_mended(world):
    (world.home / "commits.git").mkdir()
    assert world.line().commits.fetch("main") == world.first


def test_a_site_that_ends_at_once_is_not_the_one_that_answered(
        world, monkeypatch):
    """Somebody else is at its address then."""
    def opened(safari, _):
        line.site.kill()
        line.site.wait()
    monkeypatch.setattr(line_safari.Safari, "open", opened)
    world.answers = ["yes"]
    line = world.line()
    ok, said = ask(line, "test", branch="main")
    assert not ok and "the site ended at once" in said and line.run is None


def test_names_that_a_mac_takes_for_one_are_refused(world):
    for name in ("Page", "page"):
        (world.origin / "site" / name).mkdir()
        (world.origin / "site" / name / f"{name}.py").write_text("x")
    world.commit("two")
    with pytest.raises(Refused, match="upper and lower case"):
        written(world)


@pytest.mark.parametrize("name", [
    b"../out", b"a/../../b", b"/etc/x", b".GIT/config", b"a//b", b"./a"])
def test_names_that_leave_the_folder_are_refused(name):
    with pytest.raises(Refused, match="not allowed"):
        line_git._refuse_bad_names({name: line_git.File("100644", "0", 1)})


def test_a_file_is_never_written_over_or_through_a_link(tmp_path):
    (tmp_path / "there").symlink_to(tmp_path / "target")
    with pytest.raises(Refused):
        line_git._write(os.fsencode(tmp_path / "there"), b"x", 0o600)
    assert not (tmp_path / "target").exists()


@pytest.mark.parametrize("most", ["MOST_FILES", "MOST_BYTES"])
def test_a_commit_that_is_too_big_is_refused(world, monkeypatch, most):
    monkeypatch.setattr(line_git, most, 3)
    world.answers = ["yes"]
    ok, said = ask(world.line(), "test", branch="main")
    assert not ok and said.startswith("refused: the commit has more than 3")


def test_git_runs_nothing_that_the_users_settings_name_after_the_fetch(
        world, monkeypatch):
    """The user's own git settings may name programs; a commit could set them
    off. Only the fetch reads them, for a sign-in."""
    home = world.folder / "home"
    home.mkdir()
    (home / ".gitconfig").write_text("[log]\n\tshowSignature = nonsense\n")
    monkeypatch.setenv("HOME", str(home))
    world.answers = ["yes"]
    ok, said = ask(world.line(), "test", branch="main")
    assert ok, said


# The database, and what the site gets.


@pytest.mark.parametrize("where", ["settings", "terminal"])
def test_another_database_address_does_not_start(world, monkeypatch, where):
    other = "postgres://me:secret@production"
    if where == "settings":
        world.environment = {"SITE_DATABASE": other}
    else:
        monkeypatch.setenv("SITE_DATABASE", other)
    world.answers = ["yes"]
    ok, said = ask(world.line(), "test", branch="main")
    assert not ok and "database address" in said
    assert "secret" not in said + world.log()
    assert world.answers == ["yes"], "it asked for a yes first"


def test_the_site_gets_a_small_environment_of_its_own(world, monkeypatch):
    monkeypatch.setenv("MY_TOKEN", "secret")
    world.environment = {"MODE": "test"}
    app = world.origin / "site" / "app.py"
    app.write_text(app.read_text().replace(
        "def main() -> int:", "def main() -> int:\n"
        "    print(json.dumps(dict(os.environ)), file=sys.stderr)"))
    world.commit("tell")
    world.answers = ["yes"]
    line = world.line()
    assert ask(line, "test", branch="main")[0]
    got = json.loads((world.home / "site.log").read_text().splitlines()[0])
    assert got.pop("LC_CTYPE", None) in (None, "C.UTF-8")  # Python's own
    got.pop("LD_LIBRARY_PATH", None)  # NixOS: set by what starts Python there
    assert got == {
        "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
        "LANG": "en_US.UTF-8", "MODE": "test",
        "SITE_DATABASE": str(world.database),
        "HOME": str(line.run / "home"), "TMPDIR": str(line.run / "home")}


def test_an_address_where_another_program_answers(world):
    with socket.create_server(("127.0.0.1", world.port)):
        world.answers = ["yes"]
        ok, said = ask(world.line(), "test", branch="main")
    assert not ok and "another program is at" in said
    assert not (world.home / "site.log").exists()


@pytest.mark.parametrize(("command", "why"), [
    ([sys.executable, "-c", "pass"], "the site did not start"),
    (["no-such-program"], "the site's command does not start")])
def test_a_site_that_does_not_start(world, command, why):
    world.command, world.answers = command, ["yes"]
    line = world.line()
    ok, said = ask(line, "test", branch="main")
    assert not ok and why in said
    assert line.run is None and not list(world.home.glob("run-*"))


# The browser.


def name_of(line: browser_line.Line) -> str:
    """Which browser a test runs in, by its name in the settings."""
    return line.browser.name.lower()


def test_the_steps_in_the_browser(world, browsing):
    assert ask(browsing, "open", path="/customers?a=1") == (True, "done")
    assert "Alva Quillfeather" in ask(browsing, "text")[1]
    assert ask(browsing, "type", text="-- x", target="css:#save") == (
        True, "done")
    assert ask(browsing, "click", target="Export list")[0]
    ok, said, picture = browsing.handle('{"do": "picture"}')
    assert ok and base64.b64decode(picture).startswith(b"\x89PNG")
    # The person at the Mac sees it there.
    assert (world.home / "picture.png").read_bytes() == base64.b64decode(
        picture)
    assert f"to see it: open {world.home}/picture.png" in world.log()
    assert ask(browsing, "console") == (True, "error: clicked Export list")
    assert ask(browsing, "console") == (True, "nothing")
    assert ask(browsing, "click", target="Nope") == (
        False, "it did not work: nothing on this page is called Nope")
    assert ask(browsing, "click", target="Edit") == (
        False, "it did not work: 6 on this page are called Edit: say which "
               "with css:...")
    assert ask(browsing, "console") == (True, "nothing")
    assert ask(browsing, "done")[0]
    assert ask(browsing, "text") == (
        False, "it did not work: no test runs now: ask for one with test "
               "BRANCH")


def test_a_click_that_did_nothing_is_not_done(world, browsing):
    """With another window in front, Safari dropped WebDriver's own clicks,
    and the answer was ``done``."""
    app = world.origin / "site" / "app.py"
    app.write_text(app.read_text().replace(
        'id="export-list"', 'id="export-list" disabled'))
    world.commit("off")
    world.answers = ["yes"]
    name = name_of(browsing)
    assert ask(browsing, "test", branch="main", browser=name)[0]
    ok, said = ask(browsing, "click", target="Export list")
    assert not ok and "not clicked: it got no click" in said
    for word, why in (("covered", "something else lies over it"),
                      ("choices", "a list to choose from"),
                      ("else", "makes no sense"), (None, "makes no sense")):
        world.plan(click=word)
        ok, said = ask(browsing, "click", target="Edit Bodo Marrowick")
        assert not ok and why in said
    if name == "safari":
        assert not world.calls("/click")  # never WebDriver's own


def test_a_page_that_loads_after_a_click_is_waited_for(
        world, browsing, monkeypatch):
    monkeypatch.setattr(line_browser, "SETTLE", 0)
    page, tries = browsing.browser, []
    given = page._script

    def loading(script, *words):
        if script == line_browser._LOADED:
            tries.append(1)
            if len(tries) < 3:
                raise Failed("between two pages")
            return len(tries) > 4
        return given(script, *words)
    page._script = loading
    assert ask(browsing, "click", target="Export list")[0]
    assert len(tries) == 5


def test_words_from_the_machine_never_become_a_script(world, browsing):
    words = '"); alert(1); ("'
    ask(browsing, "click", target=words)
    ask(browsing, "type", target="css:#save", text=words)
    for call in map(json.loads,
                    (world.driver / "calls").read_text().splitlines()):
        script = call[-1].get("script", call[-1].get("functionDeclaration"))
        assert "alert(1)" not in str(script)
        if "alert(1)" in json.dumps(call):
            assert words in (call[-1].get("args") or [
                x.get("value") for x in call[-1]["arguments"]])


def test_a_file_field_gets_no_file_of_the_mac(world, browsing):
    app = world.origin / "site" / "app.py"
    app.write_text(app.read_text().replace(
        '<input name="city"', '<input type="file" id="city" name="city"'))
    world.commit("a file")
    world.answers = ["yes"]
    assert ask(browsing, "test", branch="main", browser=name_of(browsing))[0]
    ok, said = ask(browsing, "type", target="css:#city", text="/etc/passwd")
    assert not ok and "not a field to type in" in said
    assert not world.calls("/value")  # WebDriver's own would fill it
    assert not world.calls("DOM.setFileInputFiles")


@pytest.mark.parametrize("do", ["click", "text", "picture", "console"])
@pytest.mark.parametrize("where", [
    "https://evil.example/", "http://localhost:1/", "file:///etc/passwd",
    "http://localhost:{port}@evil.example/", "http://localhost:{port}0/",
    "about:blank"])
def test_a_page_somewhere_else_is_closed_and_not_shown(
        world, browsing, do, where):
    pids = browsing.site.pid, int((world.driver / "driver.pid").read_text())
    world.plan(url=where.format(port=world.port))
    fields = {"target": "Save"} if do == "click" else {}
    ok, said, picture = browsing.handle(json.dumps({"do": do, **fields}))
    assert not ok and not picture and "Alva" not in said
    assert "the page went to" in world.log()
    assert all(map(gone, pids))


def test_a_step_that_leads_away_gives_nothing(world, browsing):
    """Fine before the step, elsewhere after it. Where, only the Mac hears:
    an address can hold a secret."""
    page = browsing.browser
    given = page._read
    where = "http://localhost:1/?token=secret"
    page._read = lambda: (given(), world.plan(url=where))[0]
    ok, said = ask(browsing, "text")
    assert (ok, said) == (False, "the page went to an address that is not "
                                 "allowed: closed")
    assert browsing.browser is None
    assert where in world.log()


def test_a_page_that_leaves_by_itself_is_closed(world, browsing):
    world.plan(url="https://evil.example/")
    browsing.watch()
    assert browsing.browser is None
    assert "the page went to https://evil.example/" in world.log()


@pytest.mark.parametrize("plan", [
    {"text": {"a": 1}}, {"text": None}, {"screenshot": "not base64!"},
    {"screenshot": "AAAA"}, {"screenshot": 7}])
def test_a_browser_that_answers_nonsense(world, browsing, plan):
    world.plan(**plan)
    ok, said = ask(browsing, "picture" if "screenshot" in plan else "text")
    assert not ok and said.startswith("it did not work: ")
    assert not (world.home / "picture.png").exists()


def test_a_browser_that_hangs(world, browsing):
    driver = int((world.driver / "driver.pid").read_text())
    os.kill(driver, signal.SIGSTOP)
    browsing.browser.until = time.monotonic() + 0.3
    with pytest.raises(Failed, match="did not answer"):
        browsing.browser.text()
    os.kill(driver, signal.SIGCONT)


def test_a_browser_that_ends(world, browsing):
    os.kill(int((world.driver / "driver.pid").read_text()), signal.SIGKILL)
    assert not ask(browsing, "text")[0]
    assert browsing.browser is None  # and the site with it


@pytest.mark.parametrize("browser", ["safari", "chrome"])
def test_the_window_gets_the_size_of_the_settings(world, browser):
    """Or what the screen has room for: 1280 x 775 at 0, 25 here."""
    world.mac = {"size": [1000, 700], "window": "shown"}
    line = started(world, browser=browser)
    assert line.browser.size == (1000, 700)
    ask(line, "done")
    world.mac["size"] = [1440, 700]
    line = world.line()
    ok, said = ask(line, "test", branch="main", browser=browser)
    assert ok and said.endswith("and / is open. The window became 1280 x 700, "
                                "not 1440 x 700")
    if browser == "safari":
        asked = [x for x in world.calls("/window/rect") if x]
    else:
        asked = [x["bounds"] for x in world.calls("Browser.setWindowBounds")]
    assert [list(x.values()) for x in asked] == [[0, 25, 1000, 700],
                                                 [0, 25, 1280, 700]]


@pytest.mark.parametrize("room", [None, [0, 0, 1], [0, 0, "1", 2],
                                  [0, 0, 1e300, 2]])
def test_a_screen_that_makes_no_sense(world, room):
    """Safari's first page is one of its own, and may not say. Then the window
    gets the settings' size, as far as macOS lets it."""
    world.plan(room=room)
    world.mac = {"window": "shown"}
    line = started(world)
    assert line.browser.size == (1440, 900)
    ok, said = ask(line, "test", branch="main", browser="chrome")
    assert not ok and "makes no sense" in said


def test_which_browser(world):
    """The settings' first, unless the request names another of theirs."""
    world.mac = {"browser": ["chrome", "safari"]}
    line = started(world)
    assert line.browser.name == "Chrome"
    ok, said = ask(line, "test", branch="main", browser="safari")
    assert ok and "runs in Safari, and" in said
    ok, said = ask(line, "test", branch="main", browser="firefox")
    assert not ok and "refused: the browser firefox is not in" in said
    world.mac = {"browser": "safari"}
    line = world.line()
    ok, said = ask(line, "test", branch="main", browser="chrome")
    assert not ok and "refused: the browser chrome is not in" in said


# Safari alone.


def test_another_window_is_closed(world, running):
    world.plan(handles=["two", "one"])
    assert ask(running, "text")[0]
    assert {"handle": "two"} in world.calls("/window")
    world.plan(handles=["two"])
    assert not ask(running, "text")[0]
    assert running.browser is None


def test_a_driver_that_says_no(world, running):
    """What it says may be about a page elsewhere: only the Mac hears it."""
    world.plan(broken=["/execute/sync"])
    ok, said = ask(running, "text")
    assert not ok and said.endswith("the browser says: unknown error")
    assert r"(it \x1b[2Jbroke)" in world.log()


def test_a_browser_that_says_a_little_all_the_time_is_cut():
    """A timeout for each read never ends that one."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        safari = line_safari.Safari(wanted())
        safari._port = server.getsockname()[1]

        def trickle():
            line = server.accept()[0]
            with line, contextlib.suppress(OSError):
                line.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 99\r\n\r\n")
                for _ in range(60):
                    line.sendall(b" ")
                    time.sleep(0.1)
        thread = threading.Thread(target=trickle, daemon=True)
        thread.start()
        start = time.monotonic()
        safari.until = start + 0.5
        with pytest.raises(Failed):
            safari._call("GET", "/status")
        assert time.monotonic() - start < 3
        thread.join()


# Chrome alone.


def wanted(program: str = "", folder: Path = Path(), **more: object
           ) -> line_browser.Wanted:
    """What the settings say about a browser."""
    return line_browser.Wanted(**{
        "program": program, "address": "http://localhost:3000", "others": (),
        "size": (1000, 700), "shown": False, "folder": folder, **more})


def test_how_chrome_is_started(world, in_chrome):
    """With pipes and no port, a profile in the folder that goes, and no
    name to be found but the site's."""
    asked = json.loads((world.driver / "switches").read_text())
    assert "--remote-debugging-pipe" in asked and "--headless=new" in asked
    assert f"--user-data-dir={in_chrome.run}/browser" in asked
    assert (f"--host-resolver-rules=MAP localhost:{world.port} localhost, "
            "MAP * ^NOTFOUND") in asked
    for switch in ("--deny-permission-prompts", "--use-mock-keychain",
                   "--no-proxy-server",
                   "--webrtc-ip-handling-policy=disable_non_proxied_udp"):
        assert switch in asked
    without = next(x for x in asked if x.startswith("--disable-blink-"))
    assert {"WebBluetooth", "GetDisplayMedia", "WebUSB"} <= set(
        without.partition("=")[2].split(","))
    assert world.calls("WebAuthn.enable") == [{"enableUI": False}]
    assert world.calls("Emulation.setFocusEmulationEnabled") == [
        {"enabled": True}]
    assert world.calls("Page.setInterceptFileChooserDialog") == [
        {"enabled": True, "mode": "cancel"}]
    assert [(x["filter"], x["waitForDebuggerOnStart"])
            for x in world.calls("Target.setAutoAttach")] == [
        ([{"type": "iframe"}], True), ([{"type": "page"}], True)]
    assert world.calls("Browser.setDownloadBehavior") == [
        {"behavior": "deny", "eventsEnabled": True}]
    assert not [x for x in asked if x.startswith("--remote-debugging-port")
                or x == "--no-sandbox"]
    assert not [x for x in asked if not x.startswith("--")]
    folder = in_chrome.run
    assert ask(in_chrome, "done")[0] and not folder.exists()


def test_a_shown_window_stays_behind(world):
    world.mac = {"window": "shown"}
    started(world, browser="chrome")
    assert "--headless=new" not in (world.driver / "switches").read_text()
    assert world.calls("Target.createTarget") == [
        {"url": "about:blank", "newWindow": True, "background": True}]
    assert not world.calls("Page.bringToFront")
    assert not world.calls("Target.activateTarget")


def test_chrome_that_is_not_there(world):
    world.mac = {"browser": "chrome"}
    (world.driver / "chrome").unlink()
    world.answers = ["yes"]
    ok, said = ask(world.line(), "test", branch="main")
    assert not ok and "Chrome is not where the settings on the Mac say" in said
    assert str(world.driver) not in said and str(world.driver) in world.log()


def test_a_click_and_keys_are_real_ones(world, in_chrome):
    ask(in_chrome, "click", target="Export list")
    assert [x["type"] for x in world.calls("Input.dispatchMouseEvent")] == [
        "mouseMoved", "mousePressed", "mouseReleased"]
    assert ask(in_chrome, "type", target="css:#save", text="aB 1!-\u4e16")[0]
    keys = world.calls("Input.dispatchKeyEvent")
    assert [(x["key"], x["code"], x["modifiers"]) for x in keys
            if x["type"] == "keyDown"] == [
        ("a", "KeyA", 0), ("B", "KeyB", 8), (" ", "Space", 0),
        ("1", "Digit1", 0), ("!", "Digit1", 8), ("-", "Minus", 0)]
    assert len(keys) == 12
    assert world.calls("Input.insertText") == [{"text": "\u4e16"}]
    assert ask(in_chrome, "type", target="css:#save", text="")[0]
    assert world.calls("Input.dispatchKeyEvent")[12]["key"] == "Backspace"


def test_every_key_has_its_name():
    """All that a US keyboard writes, and nothing twice."""
    plain = {chr(n) for n in range(32, 127) if not chr(n).isalnum()}
    assert set(line_chrome._KEYS) == plain | set("0123456789")
    assert line_chrome._KEYS["\""] == ("Quote", 222, True)
    assert line_chrome._KEYS["7"] == ("Digit7", 55, False)
    assert line_chrome._KEYS[" "] == ("Space", 32, False)


def test_what_is_not_in_the_settings_is_not_asked_for(world):
    """Pictures and frames, before anything leaves."""
    world.others = ["https://fonts.example.com", "http://cdn.example:80"]
    app = world.origin / "site" / "app.py"
    where = ("https://fonts.example.com/a", "http://cdn.example/b",
             "https://fonts.example.com.evil/c", "http://fonts.example.com/d",
             "https://user@fonts.example.com/e", "ftp://fonts.example.com/f",
             f"http://localhost:{world.port}@evil/g", "data:image/png,h")
    frame = "https://fonts.example.com/i"
    app.write_text(app.read_text().replace("<table>", "".join(
        f'<img src="{x}">' for x in where) + f'<iframe src="{frame}">'
        "</iframe><iframe src='https://evil.example/i'></iframe><table>"))
    world.commit("pictures")
    line = started(world, browser="chrome")
    asked = [json.loads(x) for x in
             (world.driver / "asked").read_text().splitlines()]
    assert [x for x, went in asked if went] == [where[0], where[1], where[-1],
                                                frame]
    heard = ask(line, "console")[1].splitlines()
    assert heard == [f"blocked: {x} is not in the settings on the Mac (others)"
                     for x in ("https://fonts.example.com.evil",
                               "http://fonts.example.com",
                               "https://...@fonts.example.com",
                               "ftp://fonts.example.com",
                               "http://...@evil", "https://evil.example")]
    rules = next(x for x in json.loads((world.driver / "switches").read_text())
                 if "resolver" in x)
    assert rules.endswith(
        "MAP fonts.example.com:443 fonts.example.com, MAP cdn.example:80 "
        "cdn.example, MAP * ^NOTFOUND")


def test_a_page_that_wants_to_leave_stays(world):
    """Also to an address that a picture may come from."""
    world.others = ["https://docs.example"]
    app = world.origin / "site" / "app.py"
    app.write_text(app.read_text().replace(
        "<table>", '<a href="https://docs.example/x?token=secret">Docs</a>'))
    world.commit("a way out")
    line = started(world, browser="chrome")
    ok, said = ask(line, "click", target="Docs")
    assert not ok and "secret" not in said
    assert "the page wanted to go to https://docs.example, which is" in said
    assert "token=secret" in world.log()
    assert "Alva" in ask(line, "text")[1]
    assert ask(line, "console")[1].splitlines()[-1] == (
        "blocked: the page wanted to go to https://docs.example")
    assert ask(line, "open", path="/")[0]


def event(method: str, session: str = "s", **words: object) -> dict:
    """Something that Chrome tells by itself."""
    return {"method": method, "params": words, "sessionId": session}


@pytest.mark.parametrize(("do", "fields"), [
    ("open", {"path": "/"}), ("click", {"target": "Export list"}),
    ("type", {"target": "css:#save", "text": "x"})])
def test_a_page_that_leads_away_after_the_step(world, in_chrome, do, fields):
    """By a script of its own, as to a page to sign in: that is not done."""
    world.plan(events={"Runtime.callFunctionOn": [event(
        "Fetch.requestPaused", "", requestId="r9", frameId="page",
        resourceType="Document",
        request={"url": "http://ann:secret@login.example/?a=secret"})]})
    ok, said = ask(in_chrome, do, **fields)
    assert not ok and "wanted to go to http://...@login.example, wh" in said
    assert "secret" not in said
    assert {"requestId": "r9", "errorReason": "Aborted"} in world.calls(
        "Fetch.failRequest")
    world.plan()
    assert ask(in_chrome, do, **fields)[0]


def test_a_click_that_crashes_the_page(world, in_chrome, monkeypatch):
    """That is not done either, though the thing got its click."""
    def crash(_: float) -> bool:
        in_chrome.browser._crash({}, "s")
        return False
    monkeypatch.setattr(in_chrome.browser, "_settle", crash)
    ok, said = ask(in_chrome, "click", target="Export list")
    assert not ok and "the page crashed: open it again" in said


def test_many_messages_over_a_long_time_are_fine(
        world, in_chrome, monkeypatch):
    monkeypatch.setattr(line_chrome, "_MOST_MESSAGES", 60)
    monkeypatch.setattr(line_chrome, "_WHILE", 0.2)
    line = event("Runtime.consoleAPICalled", type="log", args=[])
    world.plan(events={"Page.captureScreenshot": [line] * 30})
    for _ in range(4):
        assert ask(in_chrome, "picture")[0]
        time.sleep(0.25)


def test_nothing_waits_for_a_person(world, in_chrome):
    """Dialogs, files, downloads and sign-ins get their answer at once, and
    the console tells."""
    world.plan(events={"Page.captureScreenshot": [
        *(event("Page.javascriptDialogOpening", type=kind, message="Sure?")
          for kind in ("confirm", "alert", "beforeunload")),
        event("Page.fileChooserOpened", mode="selectSingle"),
        event("Browser.downloadWillBegin", "", suggestedFilename="a.zip"),
        event("Fetch.authRequired", "", requestId="r7")]})
    assert ask(in_chrome, "picture")[0]
    world.plan()
    assert ask(in_chrome, "console")[1].splitlines() == [
        'dialog: confirm "Sure?" got Cancel', 'dialog: alert "Sure?" got OK',
        "blocked: the page asked for a file, and got none",
        "blocked: a download, not saved: a.zip",
        "blocked: a question for a name and a password"]
    assert world.calls("Page.handleJavaScriptDialog") == [
        {"accept": False}, {"accept": True}, {"accept": True}]
    assert world.calls("Fetch.continueWithAuth") == [{
        "requestId": "r7", "authChallengeResponse": {"response": "CancelAuth"}}]


def test_another_window_of_chrome_is_closed_before_it_loads(world, in_chrome):
    """And a frame with a process of its own gets the same rules, before it
    may go on."""
    world.plan(events={"Page.captureScreenshot": [
        event("Target.attachedToTarget", "", sessionId="s2", targetInfo={
            "type": "page", "targetId": "two"}),
        event("Target.attachedToTarget", "", sessionId="s3", targetInfo={
            "type": "page", "targetId": "page"}),
        event("Target.attachedToTarget", sessionId="s4", targetInfo={
            "type": "iframe", "targetId": "frame"})]})
    before = len(world.calls("Page.addScriptToEvaluateOnNewDocument"))
    assert ask(in_chrome, "picture")[0]
    assert world.calls("Target.closeTarget") == [{"targetId": "two"}]
    world.plan(events={"Page.captureScreenshot": [
        event("Target.attachedToTarget", "", sessionId="s5", targetInfo={
            "type": "page", "targetId": "three"})]})
    assert ask(in_chrome, "picture")[0]  # one more, told once all the same
    assert ask(in_chrome, "console")[1] == "blocked: another window"
    assert len(world.calls("Page.addScriptToEvaluateOnNewDocument")
               ) == before + 1
    assert len(world.calls("Runtime.runIfWaitingForDebugger")) == 1


def test_the_console_of_chrome(world, in_chrome):
    text = {"type": "string", "value": "a"}
    error = {"type": "object", "subtype": "error",
             "description": "TypeError: no\n    at x"}
    world.plan(events={"Page.captureScreenshot": [
        event("Runtime.consoleAPICalled", type="error", args=[
            text, {"type": "number", "value": 1.5}, error,
            {"type": "undefined"}, {"type": "object", "value": None}]),
        event("Runtime.consoleAPICalled", type="warning", args=[text]),
        event("Runtime.consoleAPICalled", type="info", args=[text]),
        event("Runtime.exceptionThrown", exceptionDetails={
            "text": "Uncaught (in promise)", "lineNumber": 48,
            "url": "http://x/page.js", "exception": error}),
        event("Runtime.exceptionThrown", exceptionDetails={
            "text": f"Uncaught{ESCAPE}", "lineNumber": 0}),
        event("Log.entryAdded", entry={
            "level": "error", "text": "Failed to load", "url": "http://x/a"}),
        event("Log.entryAdded", entry={"level": "verbose", "text": "hm"}),
        event("Log.entryAdded", entry={
            "level": "error", "text": "Failed to load",
            "url": f"{in_chrome.settings.address}/favicon.ico"}),
        event("Some.newEvent")]})
    assert ask(in_chrome, "picture")[0]
    assert ask(in_chrome, "console")[1].splitlines() == [
        "error: a 1.5 TypeError: no undefined null", "warn: a",
        "error: Uncaught (in promise) TypeError: no (http://x/page.js:49)",
        r"error: Uncaught\x1b[2J\x1b]0;gone\x07 (None:1)",
        "error: Failed to load (http://x/a)"]


def test_a_console_that_never_stops_is_cut(world, in_chrome):
    line = event("Runtime.consoleAPICalled", type="error", args=[
        {"type": "string", "value": "x" * 5000}])
    world.plan(events={"Page.captureScreenshot": [line] * 1000})
    assert ask(in_chrome, "picture")[0]
    heard = ask(in_chrome, "console")[1].splitlines()
    assert len(heard) == line_browser._MOST_HEARD + 1
    assert heard[-1] == "(there was more, and it was not kept)"
    assert max(map(len, heard)) < 700
    assert ask(in_chrome, "console") == (True, "nothing")


@pytest.mark.parametrize(("raw", "why"), [
    ([["{\0", 1]], "makes no sense"),
    ([["[" * 5000 + "\0", 1]], "makes no sense"),
    ([["7\0", 1]], "makes no sense"),
    ([["{}\0", 1]], "makes no sense"),
    ([['{"method": "Fetch.requestPaused", "params": {}}\0', 1]],
     "makes no sense"),
    ([['{"method": "Runtime.consoleAPICalled", "params": {"type": "error", '
       '"args": [7]}}\0', 1]], "makes no sense"),
    ([['{"method": "x", "params": {}}\0' * 1000, 30]],
     "the page keeps the browser too busy"),
    ([["x" * 65536, 700]], "the browser's answer is too long")])
def test_messages_that_no_chrome_sends(world, in_chrome, raw, why):
    """Whatever comes, the test ends, and the program goes on."""
    world.plan(raw={"Page.captureScreenshot": raw})
    start = time.monotonic()
    ok, said = ask(in_chrome, "picture")
    assert not ok and why in said
    assert time.monotonic() - start < 20
    world.plan()
    in_chrome.watch()
    assert in_chrome.browser is None
    world.answers = ["yes"]
    assert ask(in_chrome, "test", branch="main")[0]


def test_an_answer_that_never_comes(world, in_chrome):
    world.plan(silent=["Page.captureScreenshot"])
    in_chrome.over = time.monotonic() + 0.5
    ok, said = ask(in_chrome, "picture")
    assert (ok, said) == (False, "it did not work: the browser did not answer")


def test_an_answer_to_a_question_that_is_over(world, in_chrome):
    """It is not taken for the answer to the next one."""
    world.plan(raw={"Page.captureScreenshot": [
        [json.dumps({"id": n, "result": {"data": "old"}}) + "\0", 1]
        for n in (0, -1, 1, 2, "3", None)]})
    assert ask(in_chrome, "picture")[0]


@pytest.mark.parametrize(("method", "do"), [
    ("Page.captureScreenshot", "picture"),
    ("Page.createIsolatedWorld", "text"),
    ("Runtime.callFunctionOn", "click"),
    ("Input.dispatchMouseEvent", "click"),
    ("Page.navigate", "open")])
def test_chrome_says_no_or_nonsense(world, in_chrome, method, do):
    fields = {"click": {"target": "Export list"}, "open": {"path": "/"}}.get(
        do, {})
    world.plan(broken=[method])
    ok, said = ask(in_chrome, do, **fields)
    assert not ok and said.endswith(f"could not do it ({method})")
    assert r"(it \x1b[2Jbroke)" in world.log()
    if method in ("Input.dispatchMouseEvent", "Page.navigate"):
        return
    for given in ({}, {"result": {}}, 7,
                  {"result": {"value": 7}}, {"result": {"objectId": 7}}):
        world.plan(results={method: given})
        ok, said = ask(in_chrome, do, **fields)
        assert not ok and ("no sense" in said or "no picture" in said), given


@pytest.mark.parametrize("given", [
    {}, {"entries": [], "currentIndex": 5}, {"entries": 7, "currentIndex": 0},
    {"entries": [{"url": 7}], "currentIndex": 0}, 7])
def test_chrome_that_does_not_say_where_the_page_is(world, in_chrome, given):
    """Then nobody knows, and the test ends."""
    world.plan(results={"Page.getNavigationHistory": given})
    assert not ask(in_chrome, "text")[0]
    assert in_chrome.browser is None and "makes no sense" in world.log()


def test_a_selector_that_is_none(world, in_chrome):
    world.plan(results={"Runtime.callFunctionOn": {
        "result": {}, "exceptionDetails": {"text": ESCAPE}}})
    ok, said = ask(in_chrome, "click", target="css:!!")
    assert not ok and "is css:!! a CSS selector?" in said
    ok, said = ask(in_chrome, "click", target="Save")
    assert not ok and said.endswith("that did not work in the page")
    assert "\x1b" not in world.log()


@pytest.mark.parametrize(("given", "why"), [
    ({"isDownload": True, "errorText": "net::ERR_ABORTED"},
     "a file to download there"),
    ({"errorText": "net::ERR_CONNECTION_REFUSED"},
     "the page did not open: net::ERR_CONNECTION_REFUSED")])
def test_a_page_that_does_not_open(world, in_chrome, given, why):
    world.plan(results={"Page.navigate": given})
    ok, said = ask(in_chrome, "open", path="/")
    assert not ok and why in said


def test_a_page_that_never_finishes_loading(world, in_chrome):
    settle = in_chrome.browser._settle
    in_chrome.browser._settle = lambda seconds: settle(seconds / 100)
    world.plan(loaded=False)
    with pytest.raises(Failed, match="did not finish loading"):
        in_chrome.browser.open("/")


def test_a_page_that_crashed_can_be_opened_again(world, in_chrome):
    world.plan(silent=["Page.captureScreenshot"], events={
        "Page.captureScreenshot": [event("Inspector.targetCrashed", "other"),
                                   event("Inspector.targetCrashed")]})
    ok, said = ask(in_chrome, "picture")
    assert not ok and "(the page crashed)" in world.log()
    ok, said = ask(in_chrome, "text")
    assert not ok and "the page crashed: open it again" in said
    assert ask(in_chrome, "open", path="/")[0]
    assert ask(in_chrome, "text")[0]


def test_a_page_that_closed_itself(world, in_chrome):
    world.plan(events={"Page.captureScreenshot": [
        event("Target.detachedFromTarget", "", sessionId="s9"),
        event("Target.detachedFromTarget", "", sessionId="s")]})
    ok, said = ask(in_chrome, "picture")
    assert not ok and said.endswith("not allowed: closed")
    assert in_chrome.browser is None
    assert "the page went to a window that is gone" in world.log()


def test_chrome_that_reads_nothing_any_more(monkeypatch):
    """A full pipe holds nobody up."""
    process = subprocess.Popen(["sleep", "60"], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, bufsize=0)
    try:
        pipe = line_chrome._Pipe(process, lambda *_: None)
        now = time.monotonic
        monkeypatch.setattr(line_chrome.time, "monotonic",
                            lambda: now() * 20)
        with pytest.raises(Failed, match="does not listen"):
            pipe.tell("x", {"y": "z" * 1_000_000})
    finally:
        monkeypatch.undo()
        process.kill()
        process.wait()
    pipe.close()
    assert process.stdin.closed and process.stdout.closed


# The program in front.


def test_the_program_in_front_gets_its_place_back(tmp_path, monkeypatch):
    """macOS's two commands, played by a file that says who is in front."""
    front, calls = tmp_path / "front", tmp_path / "calls"
    monkeypatch.setattr(line_front, "_LSAPPINFO", str(script(
        tmp_path / "lsappinfo", f"""echo "$@" >> {calls}
        case $1 in
          front) echo "ASN:0x0-1c01c:";;
          info) [ "$4" = "ASN:0x0-0x1c01c:" ] || exit 1
                echo "\\"CFBundleIdentifier\\"=\\"$(cat {front})\\"";;
        esac""")))
    monkeypatch.setattr(line_front, "_OPEN", str(script(
        tmp_path / "open", f'echo "open $@" >> {calls}')))

    def during(before: str, after: str) -> list[str]:
        front.write_text(before)
        calls.write_text("")
        with pytest.raises(Failed), line_front.keeps_its_place("com.browser"):
            front.write_text(after)
            raise Failed("also then")
        return [x for x in calls.read_text().splitlines() if "open" in x]
    assert during("com.editor", "com.browser") == ["open -b com.editor"]
    assert during("com.editor", "com.editor") == []
    assert during("com.editor", "com.mail") == []  # the person's own doing
    assert during("com.browser", "com.browser") == []
    assert during("no name; at all", "com.browser") == []


@pytest.mark.parametrize(("name", "window", "kept"), [
    ("safari", "hidden", ["com.apple.Safari"]),  # the word is Chrome's alone
    ("chrome", "hidden", []), ("chrome", "shown", ["com.google.Chrome"])])
def test_a_click_that_opens_a_window(world, monkeypatch, name, window, kept):
    """The person's program is in front again after it, and after the start."""
    world.mac["window"] = window
    seen = []

    @contextlib.contextmanager
    def keeps(bundle: str):
        yield
        seen.append(bundle)
    monkeypatch.setattr(line_browser, "keeps_its_place", keeps)
    line = started(world, browser=name)
    try:
        # As soon as the window is there, and when the first page is.
        assert seen == kept * 2
        assert ask(line, "text")[0] and seen == kept * 2
        assert ask(line, "click", target="Export list")[0]
        assert seen == kept * 3
    finally:
        line.end("the test's own end")


# Chrome itself.


def real_chrome(folder: Path) -> Path | None:
    """The Chrome or Chromium of this computer, if it has one. The program
    never switches Chrome's own walls off. Here a script does it, for a test
    computer often has none of what they are built of. It also takes the
    suite's cap on memory away: Chrome asks for much more than it uses. And
    a pixel is a pixel, whatever size this computer's letters have."""
    found = shutil.which("google-chrome") or shutil.which("chromium")
    return found and script(
        folder / "real-chrome", 'ulimit -S -d "$(ulimit -H -d)"\n'
        f'exec {shlex.quote(found)} --no-sandbox '
        '--force-device-scale-factor=1 "$@"')


@pytest.fixture(params=["hidden", "shown"])
def real(request, tmp_path, monkeypatch):
    """A real Chrome, and whether its window shows."""
    program = real_chrome(tmp_path)
    if not program:
        pytest.skip("no Chrome or Chromium here")
    if request.param == "hidden":
        yield str(program), False
        return
    if not shutil.which("Xvfb"):
        pytest.skip("no screen here, and no Xvfb to stand in for one")
    ours, theirs = os.pipe()
    screen = subprocess.Popen(
        ["Xvfb", "-displayfd", str(theirs), "-screen", "0", "1280x800x24",
         "-nolisten", "tcp"], pass_fds=[theirs], stderr=subprocess.DEVNULL)
    os.close(theirs)
    try:
        with os.fdopen(ours) as told:
            number = told.readline().strip()
        program.write_text(program.read_text().replace(
            "exec ", f"DISPLAY=:{number} exec "))
        yield str(program), True
    finally:
        screen.kill()
        screen.wait()


class Elsewhere:
    """An address that nothing may connect to, nor send a word."""

    def __init__(self) -> None:
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        self.words = socket.socket(type=socket.SOCK_DGRAM)
        self.words.bind(("127.0.0.1", self.port))
        self.came: list[str] = []
        for wait, what in ((self.server.accept, "a connection"),
                           (lambda: self.words.recv(1), "a word")):
            threading.Thread(target=self._note, args=(wait, what),
                             daemon=True).start()

    def _note(self, wait, what: str) -> None:
        with contextlib.suppress(OSError):
            while wait():
                self.came.append(what)


TRAPS = """<!doctype html><title>Traps</title>
<script>
console.error("early", new Error("boom"));
early.x = 1;
</script>
<script src="/missing.js"></script>
<img src="ELSE/img"><img src="http://127.0.0.1:PORT/ip"><img src="/redirect">
<iframe src="ELSE/frame"></iframe><script src="ELSE/script.js"></script>
<iframe sandbox="allow-scripts" src="/frame"></iframe>
<link rel="preconnect" href="ELSE"><link rel="prefetch" href="ELSE/prefetch">
<label>Name <input id="name"></label>
<label>Since <input type="month"></label>
<label>Country <select><option value="f">France<option value="g">Germany
<optgroup label="Full" disabled><option>Italy</optgroup></select></label>
<label>File <input type="file"></label>
<div contenteditable="true" aria-label="Notes">old</div>
<button id="go" onclick="this.textContent = 'trusted ' + event.isTrusted">Go</button>
<button disabled>Off</button>
<button id="slip" onmousedown="this.style = 'position: fixed; left: -99px'; this.click()">Slip</button>
<label>Short <input maxlength="3"></label>
<label>Fixed <select disabled><option>One<option>Two</select></label>
<label>Read <input type="date" readonly></label>
<label>Shade <input type="color"></label>
<fieldset disabled><label>Closed <select><option>One<option>Two</select></label>
</fieldset>
<svg width="60" height="20"><rect x="40" width="20" height="20" role="button"
aria-label="Bar" onclick="this.nextElementSibling.textContent = 'bar'"/>
<text y="15">none</text></svg>
<button onclick="this.textContent = 'said ' + confirm('Sure?')">Ask</button>
<button onclick="this.textContent = 'opened ' + window.open('/two')">Open</button>
<button onclick="print()">Print</button>
<button onclick="document.body.requestPointerLock().catch(() => 0)">Lock</button>
<button onclick="documentPictureInPicture.requestWindow().catch(() => 0)">Pip</button>
<svg width="60" height="20"><a href="/two" target="_blank" id="drawn">
<text y="15">Drawn</text></a></svg> <a href="/breaks">Breaks</a>
<button onclick="document.querySelector('[type=month]').showPicker()">Pick</button>
<form action="/two" target="_blank"><button>Send</button></form>
<div style="position: relative"><button>Under</button>
<p style="position: absolute; inset: 0; margin: 0">over</p></div>
<label>Menu <select onchange="location.href = 'ELSE/menu'"><option>Here
<option>Away from here</select></label>
<button onclick="document.body.requestFullscreen().catch(() => 0)">Full</button>
<button onclick="Notification.requestPermission().then((x) =>
  { this.textContent = 'may I ' + x; })">Permit</button>
<button onclick="location.href = 'ELSE/away?token=secret'">Away</button>
<button onclick="location.href = 'mailto:a@example.com'">Write</button>
<a href="/two" target="_blank">Blank</a> <a href="/file">Load</a>
<a href="/two">Two</a>
<script>
let keys = 0;
document.getElementById("name").onkeydown = (e) => {
  if (e.isTrusted) document.title = "keys " + ++keys;
};
fetch("ELSE/fetch").catch(() => 0);
navigator.sendBeacon("ELSE/beacon", "x");
new EventSource("ELSE/events");
new WebSocket("ws://localhost:PORT/socket");
new WebSocket("ws://127.0.0.1:PORT/socket");
new Worker("/worker.js");
const talk = new RTCPeerConnection({iceServers: [
  {urls: "stun:127.0.0.1:PORT"}, {urls: "stun:localhost:PORT"}]});
talk.createDataChannel("x");
talk.createOffer().then((x) => talk.setLocalDescription(x));
// Another peer that says it is there: only --webrtc-ip-handling-policy keeps
// the words to it back, for no name is looked up and no proxy asked.
(async () => {
  const one = new RTCPeerConnection(), two = new RTCPeerConnection();
  one.createDataChannel("x");
  await one.setLocalDescription(await one.createOffer());
  await two.setRemoteDescription(one.localDescription);
  await two.setLocalDescription(await two.createAnswer());
  await one.setRemoteDescription(two.localDescription);
  await one.addIceCandidate({sdpMid: "0", sdpMLineIndex: 0, candidate:
    "candidate:1 1 udp 2113937151 127.0.0.1 PORT typ host"});
})();
</script>"""


class Traps(http.server.BaseHTTPRequestHandler):
    """A site that tries what a page may not."""

    pages: dict[str, tuple] = {}

    def do_GET(self) -> None:
        """One of `pages`."""
        if self.path == "/breaks":
            return  # and the connection ends without a word
        code, headers, text = self.pages.get(self.path, (404, {}, "none"))
        self.send_response(code)
        for name, value in {"Content-Type": "text/html", **headers}.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(text)))
        self.end_headers()
        self.wfile.write(text.encode())

    def log_message(self, *_: object) -> None:
        """Quiet."""


@pytest.fixture
def traps():
    """The site of `Traps`, its address, and an address it may not ask."""
    other = Elsewhere()
    away = f"http://localhost:{other.port}"

    def filled(text: str) -> str:
        return text.replace("ELSE", away).replace("PORT", str(other.port))
    Traps.pages = {
        "/": (200, {}, filled(TRAPS)), "/two": (200, {}, "<h1>Page two</h1>"),
        "/redirect": (302, {"Location": f"{away}/redirected"}, ""),
        "/out": (302, {"Location": f"{away}/out"}, ""),
        "/leaves": (200, {}, filled(
            "<h1>Stay</h1><script>location.href = 'ELSE/x'</script>")),
        "/refresh": (200, {}, filled('<h1>Stay</h1><meta http-equiv="refresh"'
                                     ' content="0; url=ELSE/x">')),
        "/file": (200, {"Content-Disposition": "attachment; filename=a.txt"},
                  "x"),
        "/frame": (200, {}, filled('<img src="ELSE/of-the-frame"><script>'
                                   'console.error("from the frame")</script>')),
        "/worker.js": (200, {"Content-Type": "text/javascript"}, filled(
            'fetch("ELSE/worker").catch(() => 0);'
            'new WebSocket("ws://localhost:PORT/worker");')),
        "/sign-in": (401, {"WWW-Authenticate": 'Basic realm="x"'},
                     "<h1>Who are you?</h1>")}
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Traps) as site:
        threading.Thread(target=site.serve_forever, daemon=True).start()
        yield f"http://localhost:{site.server_port}", other
        site.shutdown()
    other.server.shutdown(socket.SHUT_RDWR)
    other.server.close()
    other.words.close()


def test_a_real_chrome(real, traps, tmp_path):
    """All that the stand-in only plays."""
    program, shown = real
    address, other = traps
    folder = tmp_path / "profile"
    folder.mkdir()
    chrome = line_chrome.Chrome(wanted(program, folder, address=address,
                                       shown=shown, size=(1100, 700)))

    def does(verb: str, *words: str) -> object:
        chrome.until = time.monotonic() + 40
        return getattr(chrome, verb)(*words)

    def fails(why: str, verb: str, *words: str) -> None:
        with pytest.raises(Failed, match=why):
            does(verb, *words)
    try:
        does("start")
        assert chrome.size == (1100, 700)
        does("open", "/")
        heard = does("console")
        for line in ("error: early Error: boom",
                     "ReferenceError: early is not defined",
                     "404 (Not Found)", "error: from the frame",
                     f"blocked: http://localhost:{other.port} is not in",
                     f"blocked: http://127.0.0.1:{other.port} is not in"):
            assert line in heard, heard
        does("type", "Name", "Ann O'Neil \u4e16")
        fails("does not hold", "type", "File", "/etc/passwd")
        does("type", "Since", "2021-03")
        does("type", "Country", "Germany")
        fails("no such choice", "type", "Country", "Spain")
        fails("no such choice", "type", "Country", "Italy")
        does("type", "Shade", "#AABBCC")
        fails("too long for it", "type", "Short", "abcd")
        fails("does not hold", "type", "Fixed", "Two")
        fails("does not hold", "type", "Closed", "Two")
        fails("does not hold", "type", "Read", "2021-03-04")
        does("type", "Notes", "new words")
        assert chrome._script(
            "return Array.from(document.querySelectorAll('input, select'),"
            " (x) => x.value);") == ["Ann O'Neil \u4e16", "2021-03", "g", "",
                                    "abc", "One", "", "#aabbcc", "One",
                                    "Here"]
        assert chrome._script("return document.title;") == "keys 11"
        fails("it is a list", "click", "Country")
        fails("got no click", "click", "Off")
        fails("got no click", "click", "Slip")
        fails("something else lies over it", "click", "Under")
        for name in ("Go", "Ask", "Open", "Print", "Full", "Permit", "File",
                     "Blank", "Load", "Write"):
            does("click", name)
        text = does("text")
        for words in ("trusted true", "said false", "opened null", "may I d",
                      "new words"):
            assert words in text, text
        heard = does("console")
        for line in ('dialog: confirm "Sure?" got Cancel', "another window",
                     "the printer", "the whole screen", "asked for a file",
                     "a download, not saved: a.txt",
                     "another program, for mailto:"):
            assert line in heard, heard
        for name, line in (("Pick", "a picker"), ("Send", "another window"),
                           ("Lock", "the mouse pointer"),
                           ("Pip", "another window"),
                           ("css:#drawn", "another window"),
                           ("Blank", "another window")):
            does("click", name)
            # Not alone: the page's EventSource tries again now and then.
            heard = does("console").splitlines()
            assert f"warn: blocked: the page asked for {line}" in heard
            assert not any("Uncaught" in x for x in heard), heard
        fails("wanted to go to http://localhost", "type", "Menu",
              "Away from here")
        for path in ("/leaves", "/refresh"):
            fails("wanted to go to http://localhost", "open", path)
            assert does("text") == "Stay"
        does("open", "/")
        does("click", "Go")
        fails("wanted to go to http://localhost", "click", "Away")
        fails("wanted to go to http://localhost", "open", "/out")
        assert "trusted true" in does("text"), "the page stays as it was"
        picture = base64.b64decode(does("picture"))
        width, height = (int.from_bytes(picture[n:n + 4]) for n in (16, 20))
        assert 1000 < width <= 1100 and 500 < height <= 700
        does("click", "Two")
        assert does("text") == "Page two"
        does("open", "/")
        fails("Chrome shows one of its own", "click", "Breaks")
        does("open", "/sign-in")
        assert "Who are you?" in does("text")
        fails("a file to download", "open", "/file")
        assert other.came == []
    finally:
        pid = chrome._process and chrome._process.pid
        does("stop")
    assert not pid or gone(pid)
    shutil.rmtree(folder)


class SafarisWay(line_chrome.Chrome):
    """A browser that is here, with Safari's scripts to click and to type."""

    _hit, _write = line_safari.Safari._hit, line_safari.Safari._write


def test_safaris_scripts_in_a_real_browser(real, traps, tmp_path):
    """Not Safari, but no stand-in either."""
    program, shown = real
    folder = tmp_path / "profile"
    folder.mkdir()
    browser = SafarisWay(wanted(program, folder, address=traps[0],
                                shown=shown))
    browser.until = time.monotonic() + 60
    try:
        browser.start()
        browser.open("/")
        browser.click("Go")
        browser.click("Bar")
        browser.type("Name", "Ann O'Neil \u4e16")
        browser.type("Name", "Ann")
        browser.type("Notes", "new words")
        text = browser.text()
        assert "trusted false" in text and "new words" in text
        assert browser._script("return document.querySelector("
                               "'[aria-label=Bar] + text').textContent;") == "bar"
        assert browser._script("return [document.title, document"
                               ".getElementById('name').value];") == [
            "Traps", "Ann"], "no key was pressed"
        for name, words in (("Short", "abcd"), ("File", "/etc/passwd")):
            with pytest.raises(Failed, match="does not hold"):
                browser.type(name, words)
        for name, why in (("Off", "got no click"), ("Under", "lies over it"),
                          ("Country", "it is a list")):
            with pytest.raises(Failed, match=why):
                browser.click(name)
    finally:
        browser.stop()


def test_the_example_in_a_real_chrome(world, real):
    """The steps of the README's second try."""
    program, shown = real
    world.mac = {"chrome": program, "window": "shown" if shown else "hidden"}
    line = started(world, browser="chrome")
    folder = line.run
    assert ask(line, "type", target="Name", text="Gerda Pinfold")[0]
    assert ask(line, "click", target="Edit Bodo Marrowick")[0]
    assert "Edit Bodo Marrowick" in ask(line, "text")[1]
    assert ask(line, "console") == (True, "nothing")
    assert ask(line, "click", target="Delete Bodo Marrowick")[0]
    assert "TypeError" in ask(line, "console")[1]
    assert "Bodo" not in ask(line, "text")[1]
    assert ask(line, "done")[0] and not folder.exists()


# The page of the README.


def test_the_page_of_the_readme_asks_as_ask_does():
    """Every ``ask.py`` line on the page is one that ``ask.py`` takes, and
    the page has them all."""
    page = (EXAMPLE / "README.md").read_text(encoding="utf-8")
    lines = re.findall(r"python3 ask\.py ([^;`\n]+)|`ask\.py ([^`]+)`", page)
    parser = ask_box.command_line()
    asked = {parser.parse_args(shlex.split(a or b)).do for a, b in lines}
    assert asked == set(line_requests.FIELDS)


# The end of a test.


@pytest.mark.parametrize("how", ["done", "time", "site"])
def test_the_site_and_the_browser_end(world, browsing, how):
    pids = browsing.site.pid, int((world.driver / "driver.pid").read_text())
    name = name_of(browsing)
    if how == "done":
        assert ask(browsing, "done")[0]
    elif how == "time":
        browsing.over = time.monotonic()
        browsing.watch()
        assert "30 minutes are up" in world.log()
    else:
        os.kill(browsing.site.pid, signal.SIGKILL)
        browsing.site.wait()
        browsing.watch()
        assert "the site ended" in world.log()
    assert all(map(gone, pids))
    assert len(world.calls("Browser.close" if name == "chrome" else
                           "/session/s%201")) == 1
    assert not list(world.home.glob("run-*"))


def test_what_the_site_started_ends_too(world):
    world.command = ["sh", "-c",
                     f"sleep 300 & echo $! >&2; exec {sys.executable} app.py "
                     f"--port {world.port}"]
    world.answers = ["yes"]
    line = world.line()
    assert ask(line, "test", branch="main")[0]
    child = int((world.home / "site.log").read_text().splitlines()[0])
    ask(line, "done")
    assert gone(child)


@pytest.fixture
def signals():
    """The test may change what signals do."""
    before = {number: signal.getsignal(number) for number in line_vm.STOPS}
    yield
    for number, handler in before.items():
        signal.signal(number, handler)


@pytest.mark.usefixtures("signals")
def test_ctrl_c_waits_until_a_new_program_is_noted():
    noted = []
    with pytest.raises(KeyboardInterrupt):
        with line_vm.no_stop_yet():
            os.kill(os.getpid(), signal.SIGINT)
            noted.append(1)
    assert noted == [1]


@pytest.mark.usefixtures("signals")
def test_only_the_first_signal_ends_the_program():
    """A second one would cut short what ends the site."""
    with pytest.raises(KeyboardInterrupt):
        line_vm.stop_now()
    for number in line_vm.STOPS:
        os.kill(os.getpid(), number)


# The connection.


def test_nothing_from_the_machine_reaches_a_shell(tmp_path):
    """ssh hands its last word to a shell: it is made of the settings."""
    machine = line_vm.Machine("ssh", "me@vm", "/a/box", "/b")
    words = machine.words("take")
    assert words[-1] == "python3 /a/box/hand.py take /b"
    assert words[-3:-1] == ["--", "me@vm"]
    for option in ("ClearAllForwardings=yes", "ForwardAgent=no",
                   "ForwardX11=no", "BatchMode=yes", "Tunnel=no",
                   "GSSAPIDelegateCredentials=no"):
        assert words[words.index(option) - 1] == "-o"


def test_the_connection_carries_none_of_the_users_variables(
        world, monkeypatch):
    """ssh's own settings may send some along."""
    monkeypatch.setenv("MY_TOKEN", "secret")
    script(world.bin / "limactl", f"env > {world.folder}/env\n"
           "echo 'browser-line: null'")
    assert world.line().machine.take() is None
    got = (world.folder / "env").read_text()
    assert "PATH=" in got and "secret" not in got


@pytest.mark.parametrize(("says", "why"), [
    ("exit 3", "did not answer"),
    ("echo hello", "did not answer"),
    ("echo 'browser-line: ['", "not JSON"),
    ("echo 'browser-line: [1]'", "not a request"),
    ("""echo 'browser-line: {"id": "../../x", "request": "{}"}'""",
     "not a request"),
    ("""echo 'browser-line: {"id": "0123456789abcdef", "request": 1}'""",
     "not a request"),
    ("head -c 100000 /dev/zero", "more than 65536 bytes"),
    ("head -c 100000 /dev/zero >&2", "more than 65536 bytes"),
])
def test_a_machine_that_answers_nonsense(world, says, why):
    script(world.bin / "limactl", says)
    with pytest.raises(Failed, match=why):
        world.line().machine.take()


def test_a_connection_that_hangs_is_cut(tmp_path):
    with pytest.raises(Failed, match="took longer"):
        line_vm.run(["sleep", "60"], seconds=0.3, most=10)
    with pytest.raises(Failed, match="took longer"):
        line_vm.run(["sh", "-c", "exec >&- 2>&-; sleep 60"], seconds=0.3,
                    most=10)


def test_a_connection_that_leaves_a_program_behind_is_over():
    """ssh's shared connection stays, and holds the pipe open."""
    start = time.monotonic()
    code, out, _ = line_vm.run(["sh", "-c", "sleep 5 & echo hi"], seconds=4,
                               most=10)
    assert (code, out) == (0, b"hi\n")
    assert time.monotonic() - start < 3


def test_a_lost_connection_is_told_once_and_tried_again(world, monkeypatch):
    line = world.line()
    tries = []

    def take():
        tries.append(1)
        if len(tries) > 3:
            raise KeyboardInterrupt
        raise Failed("away")
    monkeypatch.setattr(line.machine, "take", take)
    monkeypatch.setattr(browser_line.time, "sleep", lambda _: None)
    with pytest.raises(KeyboardInterrupt):
        line.serve()
    assert world.log().count("no connection") == 1


# The settings.


@pytest.mark.parametrize(("old", "new", "why"), [
    ("[mac]", "[more]\n[mac]", "no others"),
    ('way = "limactl"', "", r"\[vm\] needs"),
    ('way = "limactl"', 'way = "sh"', "way is not allowed"),
    ('name = "helper"', 'name = "-oProxyCommand=id"', "name is not allowed"),
    ('branches = ["main"]', 'branches = ["--all"]', "branches is not allowed"),
    ('branches = ["main"]', "branches = []", "branches is not allowed"),
    ('folder = "site"', 'folder = "../x"', "folder"),
    ('folder = "site"', 'folder = "a/../../x"', "must stay"),
    ("http://localhost", "https://example.com", "address is not allowed"),
    ("minutes = 30", "minutes = 0", "1 to 240"),
    ("minutes = 30", "minutes = true", "1 to 240"),
    ("minutes = 30", 'minutes = 30\nbrowser = "firefox"', "browser is not"),
    ("minutes = 30", "minutes = 30\nbrowser = []", "browser is not"),
    ("minutes = 30", "minutes = 30\nbrowser = [[]]", "browser is not"),
    ("minutes = 30", "minutes = 30\nsize = [1440]", "size is not"),
    ("minutes = 30", "minutes = 30\nsize = [1440, true]", "size is not"),
    ("minutes = 30", "minutes = 30\nsize = [1440, 9000]", "size is not"),
    ("minutes = 30", "minutes = 30\nsize = 1440", "size is not"),
    ("minutes = 30", 'minutes = 30\nwindow = "front"', "window is not"),
    ("others = []", 'others = ["https://a.example/x"]', "without a path"),
    ("others = []", 'others = ["https://a.example, MAP * b"]', "others is"),
    ("others = []", 'others = ["https://*.example"]', "others is not"),
    ("others = []", 'others = ["ws://a.example"]', "others is not"),
    ("others = []", 'others = ["https://a.example:70000"]', "others is not"),
    ('address = "http://localhost:', 'address = "http://localhost:70000" # "',
     "no such port"),
    ("[site.environment]", "[site.environment]\nA = 1", "texts only"),
])
def test_settings_that_are_refused(world, old, new, why):
    path = world.settings(world.folder / "settings.toml")
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))
    with pytest.raises(ValueError, match=why):
        browser_line.load(path)


def test_the_settings_to_copy_are_allowed(monkeypatch):
    monkeypatch.setenv("HOME", "/Users/kim")
    found = browser_line.load(EXAMPLE / "mac" / "settings.example.toml")
    assert found.database == "/Users/kim/browser-line/customers.db"
    assert found.programs == {
        "safari": "/usr/bin/safaridriver",
        "chrome": "/Applications/Google Chrome.app/Contents/MacOS/"
                  "Google Chrome"}
    assert (found.browsers, found.window, found.size, found.others) == (
        ["safari", "chrome"], "hidden", (1440, 900), [])
    assert (ROOT / found.site_folder / found.command[1]).is_file()


def test_a_settings_file_from_before_chrome_still_works(tmp_path):
    """Somebody who has one gets Chrome with the new copy alone."""
    now = EXAMPLE / "mac" / "settings.example.toml"
    newer = [key for rules in browser_line._NEWER.values() for key in rules]
    old = [x for x in now.read_text().splitlines()
           if x.partition(" =")[0] not in newer]
    assert len(old) == len(now.read_text().splitlines()) - len(newer)
    (tmp_path / "old.toml").write_text("\n".join(old))
    assert browser_line.load(tmp_path / "old.toml") == browser_line.load(now)


# The machine's side.


def box(*words: str, folder: Path, cwd: Path) -> subprocess.CompletedProcess:
    """``ask.py`` with *words*."""
    return subprocess.run(
        [sys.executable, EXAMPLE / "box" / "ask.py", "--folder", folder,
         *words], capture_output=True, text=True, cwd=cwd, timeout=60)


def test_ask_says_when_nobody_is_there(tmp_path):
    done = box("--wait", "0.3", "text", folder=tmp_path / "f", cwd=tmp_path)
    assert done.returncode == 3
    assert done.stderr.startswith("Nobody is there: ")
    assert os.listdir(tmp_path / "f" / "requests") == []


def test_ask_says_when_the_answer_does_not_come(tmp_path):
    asked = subprocess.Popen(
        [sys.executable, EXAMPLE / "box" / "ask.py", "--folder", tmp_path,
         "--wait", "3", "text"], stderr=subprocess.PIPE, text=True)
    assert json.loads(hand.take(str(tmp_path), 10)["request"]) == {"do": "text"}
    assert "gave no answer in 3 s" in asked.communicate(timeout=30)[1]
    assert asked.returncode == 3


def test_the_hand_follows_no_links(tmp_path):
    secret = tmp_path / "secret"
    secret.write_text('{"do": "done"}')
    requests = tmp_path / "f" / "requests"
    requests.mkdir(parents=True)
    (requests / f"{1:016x}.json").symlink_to(secret)
    os.mkfifo(requests / f"{2:016x}.json")
    (requests / f"{3:016x}.json").write_text("x" * 8193)
    (requests / "other").write_text("x")
    old = requests / f"{4:016x}.json"
    old.write_text("{}")
    os.utime(old, (1, 1))
    assert hand.take(str(tmp_path / "f"), 0) is None
    assert os.listdir(requests) == ["other"] and secret.exists()
    answers = tmp_path / "f" / "answers"
    answers.mkdir()
    given = {"id": "0123456789abcdef", "ok": True}
    (answers / "0123456789abcdef.json").symlink_to(secret)
    hand.answer(str(tmp_path / "f"), given)
    assert json.loads((answers / "0123456789abcdef.json").read_text()) == given
    with pytest.raises(ValueError):
        hand.answer(str(tmp_path / "f"), {"id": "../../x"})
    shutil.rmtree(answers)
    answers.symlink_to(tmp_path)
    with pytest.raises(OSError):
        hand.answer(str(tmp_path / "f"), given)
    assert secret.read_text() == '{"do": "done"}'


# The site.


def test_the_defects_are_still_in_the_site():
    page = (EXAMPLE / "site" / "app.py").read_text()
    code = (EXAMPLE / "site" / "page.js").read_text()
    assert 'id="export-list"' in page and '"export-list"' not in code
    assert 'getElementById("count")' in code and 'id="count"' not in page
    assert 'type="month"' in page


def test_the_site_keeps_customers(world):
    app = subprocess.Popen(
        world.command, cwd=EXAMPLE / "site", stderr=subprocess.DEVNULL,
        stdout=subprocess.PIPE, text=True,
        env={"SITE_DATABASE": str(world.database), "PYTHONUNBUFFERED": "1"})
    try:
        assert "http://localhost" in app.stdout.readline()

        def send(method, path, body="", kind="application/json"):
            with contextlib.closing(http.client.HTTPConnection(
                    "localhost", world.port, timeout=10)) as line:
                line.request(method, path, body, {"Content-Type": kind})
                return line.getresponse().read().decode()
        new = {"name": "<b>Gerda", "email": "g@example.com", "city": "Oake",
               "since": "2025-01"}
        assert send("POST", "/customers", json.dumps(new)) == "Saved."
        assert "&lt;b&gt;Gerda" in send("GET", "/customers")
        new["city"] = "Lanner"
        assert send("PUT", "/customers/7", json.dumps(new)) == "Saved."
        assert "<td>Lanner<td>January 2025" in send("GET", "/customers/rows")
        assert send("DELETE", "/customers/7") == "Saved."
        assert "Gerda" not in send("GET", "/customers/rows")
        assert "needs a month" in send(
            "POST", "/customers", json.dumps({**new, "since": "January"}))
        assert send("DELETE", "/customers/1", kind="text/plain") == "Send JSON."
    finally:
        app.kill()
        app.communicate()


# All of it: a person at a terminal, and the machine's command.


class Terminal:
    """The Mac's program in a terminal of its own."""

    def __init__(self, world: World) -> None:
        mac = world.folder / "program"
        shutil.copytree(EXAMPLE / "mac", mac,
                        ignore=shutil.ignore_patterns("__pycache__"))
        world.settings(mac / "settings.toml")
        self.keys, self.theirs = pty.openpty()
        # A session's first program that opens a terminal gets it as its own,
        # so that Ctrl-C reaches it.
        self.program = subprocess.Popen(
            ["sh", "-c", 'exec "$0" "$1" <>"$2" >&0 2>&1', sys.executable,
             str(mac / "browser_line.py"), os.ttyname(self.theirs)],
            start_new_session=True)
        self.shown = ""

    def until(self, text: str) -> None:
        """Read what it shows up to *text*."""
        while text not in self.shown:
            try:
                self.shown += os.read(self.keys, 65536).decode()
            except OSError:
                pytest.fail(f"ended without {text!r}:\n{self.shown}")
        self.shown = self.shown.partition(text)[2]

    def type(self, keys: str) -> None:
        """Press *keys*."""
        os.write(self.keys, keys.encode())


@pytest.mark.parametrize(("end", "name"), [
    ("ctrl-c", "Safari"), ("ctrl-\\", "Chrome"), ("window", "Safari"),
    ("two signals", "Chrome")])
def test_the_whole_chain(world, tmp_path, end, name):
    size = "" if name == "Chrome" else (
        ". The window became 1280 x 775, not 1440 x 900")
    terminal = Terminal(world)
    try:
        terminal.until("looking for requests")
        os.close(terminal.theirs)  # the program has it open by now
        terminal.type("yes\n")  # too early: for no question
        asked = subprocess.Popen(
            [sys.executable, EXAMPLE / "box" / "ask.py", "--folder", world.vm,
             "test", "main", *(["--browser", "chrome"] if name == "Chrome"
                               else [])],  # else the settings' first one
            stdout=subprocess.PIPE, text=True)
        terminal.until("anything else for no:")
        time.sleep(0.3)
        assert asked.poll() is None and not (world.driver / "calls").exists()
        terminal.type("yes\n")
        assert asked.communicate(timeout=60)[0] == (
            f"commit {world.first[:12]} of main runs in {name}, and / is "
            f"open{size}\n")
        for words, says in (
                (["open", "/customers"], "done\n"),
                (["click", "Export list"], "done\n"),
                (["picture", "out.png"], "a picture: out.png\n")):
            done = box(*words, folder=world.vm, cwd=tmp_path)
            assert (done.returncode, done.stdout) == (0, says), done.stderr
        assert (tmp_path / "out.png").read_bytes().startswith(b"\x89PNG")
        assert "Alva" in box("text", folder=world.vm, cwd=tmp_path).stdout
        done = box("open", "//evil", folder=world.vm, cwd=tmp_path)
        assert done.returncode == 1 and "refused: path" in done.stderr
        driver = int((world.driver / "driver.pid").read_text())
        if end == "window":
            os.close(terminal.keys)
            terminal.program.wait(20)
        elif end == "two signals":  # both there when it looks
            for number in (signal.SIGSTOP, signal.SIGHUP, signal.SIGTERM,
                           signal.SIGCONT):
                terminal.program.send_signal(number)
            assert terminal.program.wait(20) == 0
        else:
            terminal.type("\x03" if end == "ctrl-c" else "\x1c")
            terminal.until("the test is over: the program stops")
            assert terminal.program.wait(20) == 0
        assert gone(driver)
        assert not browser_line.someone_at(f"http://localhost:{world.port}")
        assert "the test is over: the program stops" in world.log()
    finally:
        if terminal.program.poll() is None:
            terminal.program.kill()


def test_the_program_needs_a_person(world):
    mac = world.folder / "program"
    shutil.copytree(EXAMPLE / "mac", mac)
    (mac / "settings.toml").unlink(missing_ok=True)

    def run():
        return subprocess.run([sys.executable, mac / "browser_line.py"],
                              input="yes\nyes\n", capture_output=True,
                              text=True, timeout=30)
    done = run()
    assert done.returncode == 2 and "copy settings.example.toml" in done.stderr
    world.settings(mac / "settings.toml")
    done = run()
    assert done.returncode == 2 and "in a Terminal" in done.stderr
