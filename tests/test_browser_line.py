"""The example ``examples/browser-line/``: a virtual machine tests a site in
the Safari of the Mac it runs on.

No Mac here. ``browser_line/safaridriver.py`` speaks safaridriver's HTTP, a
script called ``limactl`` runs its words on this computer, and the site comes
from a throwaway git repository. The program between them is the real one.
"""
from __future__ import annotations

import base64
import contextlib
import http.client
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
        script(self.driver / "run", shlex.join([
            "exec", sys.executable,
            str(ROOT / "tests" / "browser_line" / "safaridriver.py"),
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
            database_variable = "SITE_DATABASE"
            database = {text(str(self.database))}
            [site.environment]
            {extra}
            [mac]
            folder = {text(str(self.home))}
            driver = {text(str(self.driver / "run"))}
            minutes = 30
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

    def calls(self, path: str) -> list:
        """What the browser was sent at *path*."""
        calls = map(json.loads, (self.driver / "calls").read_text().splitlines())
        return [body for _, asked, body in calls if asked.endswith(path)]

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


@pytest.fixture
def running(world):
    """The program with a test of ``main`` that runs."""
    world.answers = ["yes"]
    line = world.line()
    ok, said = ask(line, "test", branch="main")
    assert ok, said + world.log()
    return line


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
    assert "written by: Ada <ada@example.com>" in capsys.readouterr().out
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
    theirs = [x for x in rows if re.match(r" +(new  |what:)", x)]
    assert len(theirs) == 8
    for row in theirs:
        assert "  " not in re.sub(r"^ +(new|what:) +", "", row), row
        assert len(row) + row.count("\u4e16") <= 80  # that one is two wide
        assert "\u3164" not in row
    assert [x for x in rows if x.startswith("NEW:")] == [
        x for x in rows if x.startswith("NEW: the machine asks to run commit "
                                        f"{running.asked}")]
    assert rows[-3:-1] == [f"    from commit {running.asked}",
                         "    with 7 files changed"]


def test_the_first_question_shows_the_site_and_how_to_read_it(world, capsys):
    """The files of the site stand before the many others."""
    for n in range(browser_line.LISTED):
        (world.origin / f"a{n}").write_text("somewhere-else")
    world.commit("more")
    line = world.line()
    ask(line, "test", branch="main")
    rows = [x.strip() for x in capsys.readouterr().out.splitlines()]
    first = rows.index("45 files in it, those in site first:") + 1
    assert rows[first:first + 6] == [
        f"new      site/{x}" for x in ("SPOILERS.md", "app.py", "fill.py",
                                       "page.css", "page.js")] + ["new      a0"]
    assert "with 45 files in it, 5 of them not shown" in rows
    command = next(x for x in rows if x.startswith("git --git-dir="))
    read = subprocess.run(["sh", "-c", command.replace("less", "cat")],
                          capture_output=True, text=True, check=True).stdout
    assert '+    """Serve until stopped."""' in read
    assert "somewhere-else" not in read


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
    assert f"({last[:12]}): 1, by:\n    Ada <ada@example.com>\n" in shown
    assert "  44 files changed, those in site first:\n" in shown
    for line in ("changed  site/app.py", "deleted  site/fill.py",
                 "new link site/away",
                 r"new      site/\x1b[2J\x1b]0;gone\x07\nNo files changed"):
        assert f"    {line}\n" in shown
    assert "AND 4 MORE, NOT SHOWN HERE" in shown
    assert "with 44 files changed, 4 of them not shown\n" in shown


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
    (world.origin / "away").symlink_to("/etc")
    (world.origin / ".gitattributes").write_text(
        "code working-tree-encoding=UTF-16\n")
    (world.origin / "code").write_bytes("a\n".encode("utf-16"))
    world.commit("tricks")
    out = written(world)
    assert not (out / "away").is_symlink()
    assert (out / "away").read_text() == "/etc"
    assert (out / "code").read_bytes() == b"a\n"
    assert os.access(out / "site/app.py", os.X_OK) == os.access(
        world.origin / "site/app.py", os.X_OK)


def test_a_site_folder_of_another_case_gets_no_question(world, capsys):
    """A Mac would run it, and the command to read it would show nothing."""
    git(world.origin, "mv", "site", "Site")
    world.commit("another case")
    world.answers = ["yes"]
    ok, said = ask(world.line(), "test", branch="main")
    assert not ok and "has no folder site" in said
    assert world.answers == ["yes"] and "NEW:" not in capsys.readouterr().out


def test_a_site_may_be_the_whole_repository(world):
    line = world.line()
    commit = line.commits.fetch("main")
    assert line.commits.holds(commit, ".")
    assert len(line.commits.changes(commit, None, ".")) == 5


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
    (world.origin / "Site").mkdir()
    (world.origin / "Site" / "other.py").write_text("x")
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


def test_the_steps_in_the_browser(world, running):
    assert ask(running, "open", path="/customers?a=1") == (True, "done")
    assert "Alva Quillfeather" in ask(running, "text")[1]
    assert ask(running, "type", text="-- x", target="css:#save") == (
        True, "done")
    assert ask(running, "click", target="Export list")[0]
    ok, said, picture = running.handle('{"do": "picture"}')
    assert ok and base64.b64decode(picture).startswith(b"\x89PNG")
    assert "error: clicked Export list" in ask(running, "console")[1]
    assert ask(running, "console") == (True, "nothing")
    assert ask(running, "click", target="Nope") == (
        False, "it did not work: nothing on this page is called Nope")
    assert ask(running, "click", target="Edit") == (
        False, "it did not work: 6 on this page are called Edit: say which "
               "with css:...")
    assert len(world.calls("/click")) == 1
    assert ask(running, "done")[0]
    assert ask(running, "text") == (
        False, "it did not work: no test runs now: ask for one with test "
               "BRANCH")


def test_words_from_the_machine_never_become_a_script(world, running):
    words = '"); alert(1); ("'
    ask(running, "click", target=words)
    ask(running, "type", target="Export list", text=words)
    sent = world.calls("/execute/sync")
    assert [words] in [x["args"] for x in sent]
    assert not [x for x in sent if "alert" in x["script"]]


def test_typing_never_uses_webdrivers_own(world, running):
    """That one fills a file field with any file of the Mac."""
    ask(running, "type", target="css:#save", text="/etc/passwd")
    assert world.calls("/execute/sync")
    assert not world.calls("/value")


@pytest.mark.parametrize("do", ["click", "text", "picture", "console"])
@pytest.mark.parametrize("where", [
    "https://evil.example/", "http://localhost:1/", "file:///etc/passwd",
    "http://localhost:{port}@evil.example/", "http://localhost:{port}0/",
    "about:blank"])
def test_a_page_somewhere_else_is_closed_and_not_shown(
        world, running, do, where):
    pids = running.site.pid, int((world.driver / "driver.pid").read_text())
    world.plan(url=where.format(port=world.port))
    fields = {"target": "Save"} if do == "click" else {}
    ok, said, picture = running.handle(json.dumps({"do": do, **fields}))
    assert not ok and not picture and "Alva" not in said
    assert not world.calls("/click")
    assert "the page went to" in world.log()
    assert all(map(gone, pids))


def test_a_step_that_leads_away_gives_nothing(world, running):
    """Fine before the step, elsewhere after it. Where, only the Mac hears:
    an address can hold a secret."""
    page = running.safari
    given = page._read
    where = "http://localhost:1/?token=secret"
    page._read = lambda: (given(), world.plan(url=where))[0]
    ok, said = ask(running, "text")
    assert (ok, said) == (False, "the page went to an address that is not "
                                 "allowed: closed")
    assert running.safari is None
    assert where in world.log()


def test_a_page_that_leaves_by_itself_is_closed(world, running):
    world.plan(url="https://evil.example/")
    running.watch()
    assert running.safari is None
    assert "the page went to https://evil.example/" in world.log()


def test_another_window_is_closed(world, running):
    world.plan(handles=["two", "one"])
    assert ask(running, "text")[0]
    assert {"handle": "two"} in world.calls("/window")
    world.plan(handles=["two"])
    assert not ask(running, "text")[0]
    assert running.safari is None


@pytest.mark.parametrize("plan", [
    {"text": {"a": 1}}, {"text": None}, {"broken": ["/execute/sync"]},
    {"screenshot": "not base64!"}, {"screenshot": "AAAA"}])
def test_a_browser_that_answers_nonsense(world, running, plan):
    world.plan(**plan)
    ok, said = ask(running, "picture" if "screenshot" in plan else "text")
    assert not ok and said.startswith("it did not work: ")
    if "broken" in plan:  # it may be about a page elsewhere
        assert said.endswith("the browser says: unknown error")
        assert r"(it \x1b[2Jbroke)" in world.log()


def test_a_browser_that_hangs(world, running):
    driver = int((world.driver / "driver.pid").read_text())
    os.kill(driver, signal.SIGSTOP)
    running.safari.until = time.monotonic() + 0.3
    with pytest.raises(Failed, match="did not answer"):
        running.safari.text()
    os.kill(driver, signal.SIGCONT)


def test_a_browser_that_says_a_little_all_the_time_is_cut():
    """A timeout for each read never ends that one."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        safari = line_safari.Safari("", "")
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


def test_the_page_of_the_readme_asks_as_ask_does():
    """Every ``ask.py`` line on the page is one that ``ask.py`` takes, and
    the page has them all."""
    page = (EXAMPLE / "README.md").read_text(encoding="utf-8")
    lines = re.findall(r"^\s*python3 ask\.py (.+)$|`ask\.py ([^`]+)`", page,
                       re.M)
    parser = ask_box.command_line()
    asked = {parser.parse_args(shlex.split(a or b)).do for a, b in lines}
    assert asked == set(line_requests.FIELDS)


# The end of a test.


@pytest.mark.parametrize("how", ["done", "time", "site"])
def test_the_site_and_the_browser_end(world, running, how):
    pids = running.site.pid, int((world.driver / "driver.pid").read_text())
    if how == "done":
        assert ask(running, "done")[0]
    elif how == "time":
        running.over = time.monotonic()
        running.watch()
        assert "30 minutes are up" in world.log()
    else:
        os.kill(running.site.pid, signal.SIGKILL)
        running.site.wait()
        running.watch()
        assert "the site ended" in world.log()
    assert all(map(gone, pids))
    assert ["DELETE", "/session/s%201", {}] in map(
        json.loads, (world.driver / "calls").read_text().splitlines())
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
    assert found.driver == "/usr/bin/safaridriver"
    assert (ROOT / found.site_folder / found.command[1]).is_file()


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


@pytest.mark.parametrize("end", ["ctrl-c", "ctrl-\\", "window",
                                 "two signals"])
def test_the_whole_chain(world, tmp_path, end):
    terminal = Terminal(world)
    try:
        terminal.until("looking for requests")
        os.close(terminal.theirs)  # the program has it open by now
        terminal.type("yes\n")  # too early: for no question
        asked = subprocess.Popen(
            [sys.executable, EXAMPLE / "box" / "ask.py", "--folder", world.vm,
             "test", "main"], stdout=subprocess.PIPE, text=True)
        terminal.until("anything else for no:")
        time.sleep(0.3)
        assert asked.poll() is None and not (world.driver / "calls").exists()
        terminal.type("yes\n")
        assert asked.communicate(timeout=60)[0] == (
            f"commit {world.first[:12]} of main runs, and / is open\n")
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
