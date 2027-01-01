"""The test bridge: a virtual machine tests a site in the browser of the Mac it
runs on.

No Mac here. ``stand_ins/safaridriver.py`` speaks safaridriver's HTTP and
``stand_ins/chrome.py`` Chrome's DevTools protocol, a script called ``ssh`` runs
its line on this computer, and the site comes from a throwaway git repository.
The program between them is the real one. ``test_ssh.py`` has a real ssh server.
Three tests here need a real Chrome or Chromium, and skip where there is none.
"""
from __future__ import annotations

import ast
import base64
import contextlib
import errno
import http.client
import http.server
import json
import os
import pty
import re
import select
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest

from test_bridge import (ask as ask_box, bridge, browser, chrome, commits,
                         connectors, front, hand, mac, requests, safari,
                         settings, vm, wall)
from test_bridge.requests import ACTIONS, REMOTE, Failed, Refused

PRODUCT = Path(__file__).resolve().parents[1]
STAND_INS = Path(__file__).resolve().parent / "stand_ins"
ESCAPE = "\x1b[2J\x1b]0;gone\x07"


def hold(port: int) -> socket.socket | None:
    """*port* at every address of this computer, or None where some program
    has it at one of them. Nobody can connect to what is only held."""
    both = socket.has_dualstack_ipv6()
    held = socket.socket(socket.AF_INET6 if both else socket.AF_INET)
    try:
        if both:
            held.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        held.bind(("", port))
    except OSError as error:
        held.close()
        if error.errno != errno.EADDRINUSE:
            raise
        return None
    return held


def free_ports(size: int = 50) -> Iterator[int]:
    """Ports that no program has, and that no other run of these tests gets.

    They come in blocks. Who holds the first port of one has the whole block,
    for as long as its process lives: a port that was only free a moment ago
    is another test's by the time that a site wants it. No system hands these
    out by itself (Linux begins at 32768)."""
    mine = []
    for first in range(24000, 32700, size):
        if block := hold(first):
            mine.append(block)
            for port in range(first + 1, first + size):
                if free := hold(port):
                    free.close()
                    yield port
    raise RuntimeError("no free port is left for the tests: `ss -tanp` shows "
                       "who has those from 24000 to 32699")


#: One for each `next`, in all the files of tests here.
PORTS = free_ports()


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
        self.vm = folder / "vm"
        self.origin = folder / "origin"
        shutil.copytree(PRODUCT / "sample", self.origin / "site",
                        ignore=shutil.ignore_patterns("__pycache__"))
        git(self.origin, "init", "-q", "-b", "main")
        self.first = self.commit("the site")
        # What `bridge new` makes, with a yes from before.
        self.connectors = folder / "connectors"
        assert mac.new(str(self.connectors)) == 0
        self.yes()
        # The usual port of the live line is one for all tests at once.
        self.live_port(USUAL=next(PORTS))
        self.driver = folder / "driver"
        self.driver.mkdir()
        for name in ("safaridriver", "chrome"):
            script(self.driver / name, shlex.join([
                "exec", sys.executable, str(STAND_INS / f"{name}.py"),
                str(self.driver)]) + ' "$@"')
        self.bin = folder / "bin"
        self.bin.mkdir()
        # The last word is the line for the shell over there.
        script(self.bin / "ssh",
               f'echo "$@" >> {shlex.quote(str(folder / "ssh-calls"))}\n'
               'echo "This computer is ready for a helper."\n'
               'for line; do :; done\nexec sh -c "$line"')
        (folder / "lima" / "helper").mkdir(parents=True)
        (folder / "lima" / "helper" / "ssh.config").write_text("")
        (self.home / "machine.key").write_text("test-bridge ssh-ed25519 AAAA\n")
        script(folder / "vm-bridge", shlex.join([
            "exec", sys.executable, str(STAND_INS / "vm_bridge.py"),
            str(folder)]) + ' "$@"')
        for name in ("mounts", "routes", "macs"):
            (folder / name).write_text("")
        (folder / "ports").write_text("127.0.0.9 127.0.0.9")
        self.port = next(PORTS)
        self.mac: dict[str, object] = {}
        self.others: list[str] = []
        self.answers: list[str | None] = []
        self.bridges: list[bridge.Bridge] = []

    def live_port(self, **given: float) -> None:
        """What the live line's port does otherwise than in port.py."""
        path = self.folder / "port.json"
        before = json.loads(path.read_text()) if path.exists() else {}
        path.write_text(json.dumps({**before, **given}))

    def yes(self) -> None:
        """A person's yes to the connectors as they are."""
        shutil.rmtree(self.home / "connectors.yes", ignore_errors=True)
        connectors.write(connectors.look(self.connectors),
                         self.home / "connectors.yes")

    def start(self, text: str) -> None:
        """Another connector `start`, a script for ``sh``, with a yes."""
        script(self.connectors / "start", text)
        self.yes()

    def commit(self, message: str) -> str:
        """Commit all there is in the repository."""
        git(self.origin, "add", "-A")
        git(self.origin, "commit", "-q", "--allow-empty", "-m", message)
        return git(self.origin, "rev-parse", "HEAD")

    def settings(self) -> Path:
        """Write the settings file."""
        text = lambda x: json.dumps(x)  # noqa: E731  JSON's texts are TOML's
        more = "\n".join(f"{k} = {text(v)}" for k, v in {
            "chrome": str(self.driver / "chrome"),
            # Most tests want both. A new settings file has Chrome alone.
            "browser": ["safari", "chrome"],
            "actions": [*ACTIONS, REMOTE], **self.mac}.items())
        path = self.home / "settings.toml"
        path.write_text(f"""
            [vm]
            way = "lima"
            name = "helper"
            bridge = {text(str(self.folder / "vm-bridge"))}
            folder = {text(str(self.vm))}
            [site]
            repository = {text(self.origin.as_uri())}
            branches = ["main"]
            folder = "site"
            address = "http://localhost:{self.port}"
            others = {text(self.others)}
            [mac]
            connectors = {text(str(self.connectors))}
            driver = {text(str(self.driver / "safaridriver"))}
            minutes = 30
            {more}
            """)
        return path

    def line(self) -> bridge.Bridge:
        """The Mac's program, up to its loop."""
        made = bridge.Bridge(settings.load(self.settings()))
        self.bridges.append(made)
        return made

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
    monkeypatch.setenv("TEST_BRIDGE_FOLDER", str(tmp_path / "mac"))
    monkeypatch.setenv("LIMA_HOME", str(tmp_path / "lima"))
    made = World(tmp_path)
    monkeypatch.setenv("PATH", f"{made.bin}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setattr(bridge, "typed", lambda *_: made.answers.pop(0)
                        if made.answers else "no")
    yield made
    for each in made.bridges:
        each.end("the test's own end")


def ask(line: bridge.Bridge, do: str, **fields: str) -> tuple[bool, str]:
    """What the program answers to one request."""
    ok, said, _ = line.handle(json.dumps({"do": do, **fields}))
    return ok, said


def started(world: World, **fields: str) -> bridge.Bridge:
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


# The tests' own ports.


def test_two_runs_at_once_share_no_port():
    """Nor does one get a port that some other program has."""
    look = free_ports()
    one, another = next(look), next(look)
    look.close()  # its block is free again
    ours, theirs = free_ports(), free_ports()
    with socket.create_server(("127.0.0.1", one)), \
            socket.create_server(("127.0.0.9", another)):
        got = {next(ours) for _ in range(100)}
        assert len(got) == 100 and not got & {one, another}
        assert not got & {next(theirs) for _ in range(100)}


# The requests.


@pytest.mark.parametrize(("raw", "why"), [
    ("", "not JSON"),
    ("[" * 5000, "not JSON"),
    ('"test"', "not an object"),
    ('{"do": ["test"]}', "not an object"),
    ('{"do": "run", "command": "id"}', "exactly these fields: name, inputs"),
    ('{"do": "shell"}', "no request called shell"),
    ('{"do": "run", "name": "x", "inputs": "20"}', "inputs must be at most 10"),
    ('{"do": "run", "name": "x", "inputs": [20]}', "inputs must be at most 10"),
    ('{"do": "run", "name": "x", "inputs": ["a\\nb"]}', "inputs must be"),
    ('{"do": "run", "name": ["x"], "inputs": []}', "name must be"),
    (json.dumps({"do": "run", "name": "x", "inputs": ["1"] * 11}),
     "inputs must be at most 10"),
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
    assert len(given) == bridge.MOST_REFUSED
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


def test_the_first_fetch_has_more_time(world, monkeypatch):
    """It brings all there is. A person at the Mac is told."""
    seconds = []

    def run(words, **more):
        if "fetch" in words:
            seconds.append(more["seconds"])
        return vm.run(words, **more)
    monkeypatch.setattr(commits, "run", run)
    line = started(world)
    assert "for the first time: 30 minutes at most" in world.log()
    assert ask(line, "test", branch="main")[0]
    assert seconds == [1800, 300]
    assert world.log().count("for the first time") == 1
    assert ask_box.WAIT["test"] > 1800 + 3 * bridge.QUESTION + connectors.LONGEST


def test_a_branch_that_the_settings_do_not_name(world):
    git(world.origin, "branch", "other")
    world.answers = ["yes"]
    ok, said = ask(world.line(), "test", branch="other")
    assert not ok and "not in the settings" in said
    assert not (world.home / "commits.git").exists()


def test_a_moved_folder_keeps_its_yeses(world, monkeypatch):
    """What README.md says of keeping both folders in another place."""
    line = started(world)
    assert ask(line, "done")[0]
    place = world.folder / "Work" / "bridge"
    place.mkdir(parents=True)
    world.home = world.home.rename(place / "test-bridge")
    world.connectors = world.connectors.rename(place / "my-connectors")
    monkeypatch.setenv("TEST_BRIDGE_FOLDER", str(world.home))
    assert settings.folder() == world.home
    ok, said = ask(world.line(), "test", branch="main")  # and nobody types yes
    assert ok, said
    assert world.bridges[-1].folder == world.home
    assert not (world.folder / "mac").exists()


def test_no_yes_no_start_and_no_second_question(world, capsys):
    line = world.line()
    world.answers = ["y", "yes"]
    for why in ("did not say yes", "said no to this commit"):
        ok, said = ask(line, "test", branch="main")
        assert not ok and why in said
        assert "until the bridge starts anew: Ctrl-C, then bridge" in said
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
            f"is about SOMETHING ELSE: commit {second[:12]}.") in shown
    assert "NEW:" not in shown
    world.answers = ["yes", "yes"]  # the first is only an Enter
    ok, said = ask(line, "test", branch="main")
    assert ok and second[:12] in said and world.answers == []
    assert "is about SOMETHING ELSE: commit" in capsys.readouterr().out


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
    assert len(theirs) == bridge.LISTED + 1
    for row in theirs:
        assert "  " not in re.sub(r"^ +(new|it says it does:) +", "", row), row
        assert len(row) + row.count("\u4e16") <= 80  # that one is two wide
        assert "\u3164" not in row
    assert [x for x in rows if x.startswith("NEW:")] == [
        x for x in rows if x.startswith("NEW: the machine asks to run commit "
                                        f"{running.asked[7:]}")]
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
            (str(world.home), "/Users/somebody/test-bridge"),
            (world.origin.as_uri(), "https://github.com/DingyuZhou/"
                                    "TigerHarness.git"),
            (" -- site", " -- test-bridge/sample")):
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
    for n in range(bridge.LISTED):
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
    monkeypatch.setattr(bridge, "typed", yes)
    line = world.line()
    ok, said = ask(line, "test", branch="main")
    assert ok and world.first[:12] in said
    assert (line.run / "site/site/app.py").read_bytes() == (
        PRODUCT / "sample/app.py").read_bytes()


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
    def opened(*_):
        line.site.kill()
        line.site.wait()
    monkeypatch.setattr(safari.Safari, "open", opened)
    world.answers = ["yes"]
    line = world.line()
    ok, said = ask(line, "test", branch="main")
    assert not ok and "start ended with signal 9 (SIGKILL)" in said
    assert line.run is None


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
        commits._refuse_bad_names({name: commits.File("100644", "0", 1)})


def test_a_file_is_never_written_over_or_through_a_link(tmp_path):
    (tmp_path / "there").symlink_to(tmp_path / "target")
    with pytest.raises(Refused):
        commits._write(os.fsencode(tmp_path / "there"), b"x", 0o600)
    assert not (tmp_path / "target").exists()


@pytest.mark.parametrize("most", ["MOST_FILES", "MOST_BYTES"])
def test_a_commit_that_is_too_big_is_refused(world, monkeypatch, most):
    monkeypatch.setattr(commits, most, 3)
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


# The connectors.


def test_what_bridge_new_makes_works_at_once(world):
    """With the sample site: `start` brings it up, `fill-data` fills it."""
    line = started(world)
    assert ask(line, "actions") == (True, "".join(
        f"on  {x}\n" for x in ACTIONS if x != "run") + (
        "on  chrome-remote-control\n"
        "    In a test in Chrome, opens a port in the machine, with which "
        "Playwright and its like steer it.\n"
        "on  run\n    Those of the company, each by its name:\n"
        "on  fill-data how-many\n"
        "    Adds invented customers to the test's database.\n"
        "    how-many: a whole number from 1 to 500\n"
        "on  database-read-only\n"
        "    Reads the test's database. One SQL statement a line, rows as "
        "JSON.\n"
        "    Give it your input: ... | bridge ask database-read-only. Its "
        "output and its exit code are yours."))
    assert ask(line, "run", name="fill-data", inputs=["20"]) == (
        True, "exit code 0\n20 invented customers")
    assert ask(line, "open", path="/")[0]
    assert ask(line, "text")[1].count("EditDelete") == 0
    assert ask(line, "click", target="Edit") == (
        False, "it did not work: 26 on this page are called Edit: say which "
               "with css:...")


def test_a_question_comes_before_connectors_run(world, capsys):
    """Nothing of theirs runs before it, and what runs is what it showed."""
    shutil.rmtree(world.home / "connectors.yes")
    (world.connectors / ".DS_Store").write_text("x")
    (world.connectors / ".git").mkdir()
    (world.connectors / ".git" / "config").write_text("x")
    line = world.line()
    world.answers = ["no", "yes"]
    for why in ("did not say yes", "said no to these connectors"):
        ok, said = ask(line, "test", branch="main")
        assert not ok and why in said
    assert world.answers == ["yes"] and line.run is None
    shown = capsys.readouterr().out
    assert "NEW: the machine" not in shown, "the site was asked about too"
    rows = [x.strip() for x in shown.splitlines()]
    first = rows.index("7 files (your first yes: nothing to compare with):")
    assert rows[first - 1] == f"NEW: the connectors in {world.connectors}"
    assert rows[first + 1:first + 8] == [f"new      {x}" for x in (
        ".gitignore", "README.md", "connectors.toml", "database-read-only",
        "fill-data", "filter", "start")]
    command = next(x for x in rows if x.startswith("diff -aruN "))
    read = subprocess.run(["sh", "-c", command.replace("less", "cat")],
                          capture_output=True, text=True, check=True).stdout
    assert '+exec python3 app.py --port "$BRIDGE_PORT"' in read
    assert "start, fill-data, database-read-only (live line)" in rows
    # Another start of the program, and a yes.
    line = world.line()
    world.answers = ["yes", "yes"]
    assert ask(line, "test", branch="main")[0]
    assert "yes to the connectors" in world.log()
    assert ask(line, "done")[0]
    # The same ones need no second yes.
    assert ask(line, "test", branch="main")[0]


def test_connectors_that_changed_are_asked_about_again(world, running, capsys):
    """And a test goes on with those it began with."""
    capsys.readouterr()
    script(world.connectors / "fill-data", "echo another")
    (world.connectors / "README.md").unlink()
    assert "invented" in ask(running, "run", name="fill-data",
                             inputs=["1"])[1]
    ok, said = ask(running, "test", branch="main")
    assert not ok and "did not say yes" in said
    shown = capsys.readouterr().out
    assert "  2 files changed since your last yes:\n" in shown
    assert "    deleted  README.md\n    changed  fill-data\n" in shown
    world.answers = ["yes"]
    line = world.line()
    assert ask(line, "test", branch="main")[0]
    assert ask(line, "run", name="fill-data", inputs=["1"]) == (
        True, "exit code 0\nanother")
    # Only that it is a program now: no byte of it changed.
    # Then the printed comparison shows nothing, so the question says it.
    (world.connectors / "connectors.toml").chmod(0o755)
    (world.connectors / "fill-data").chmod(0o644)
    assert not ask(line, "test", branch="main")[0]
    assert ("    may run  connectors.toml\n    may not run fill-data\n"
            in capsys.readouterr().out)


def test_connectors_that_change_after_the_question_do_not_run(
        world, monkeypatch):
    shutil.rmtree(world.home / "connectors.yes")

    def yes(*_):
        script(world.connectors / "start", "exit 7")
        return "yes"
    monkeypatch.setattr(bridge, "typed", yes)
    assert ask(world.line(), "test", branch="main")[0]


def test_an_unanswered_question_about_connectors_is_told_apart(world, capsys):
    shutil.rmtree(world.home / "connectors.yes")
    line = world.line()
    world.answers = [None]
    assert "nobody at the Mac" in ask(line, "test", branch="main")[1]
    world.yes()  # by another start of the program, say
    world.answers = ["", "yes"]
    assert ask(line, "test", branch="main")[0]
    shown = capsys.readouterr().out
    assert re.search(r"The question about the connectors \([0-9a-f]{12}\) is "
                     r"over. A new one is about SOMETHING ELSE: commit ", shown)


def test_a_file_name_of_a_connector_draws_nothing(world, capsys):
    (world.connectors / f"a{ESCAPE}\nNEW: nothing").write_text("x")
    assert not ask(world.line(), "test", branch="main")[0]
    shown = capsys.readouterr().out
    assert set(shown) - {"\n"} == {c for c in set(shown) if c.isprintable()}
    assert r"    new      a\x1b[2J\x1b]0;gone\x07\nNEW: nothing" in shown


@pytest.mark.parametrize(("name", "given", "why"), [
    ("fill-data", [], "fill-data takes 1: how-many"),
    ("fill-data", ["1", "2"], "fill-data takes 1: how-many"),
    ("fill-data", ["0"], "how-many must be a whole number from 1 to 500"),
    ("fill-data", ["501"], "from 1 to 500"),
    ("fill-data", ["20; id"], "from 1 to 500"),
    ("fill-data", ["$(id)"], "from 1 to 500"),
    ("fill-data", ["1e2"], "from 1 to 500"),
    ("fill-data", [" 20"], "from 1 to 500"),
    ("fill-data", ["+20"], "from 1 to 500"),
    ("fill-data", ["\u0662\u0660"], "from 1 to 500"),  # 20, in Arabic digits
    ("fill-data", ["9" * 200], "from 1 to 500"),
    ("choose", ["Team"], "plan must be one of free, team"),
    ("choose", ["--help"], "plan must be one of free, team"),
    ("start", [], "no connector start to run"),
    ("stop", [], "no connector stop to run"),
    ("app.py", [], "name must be a connector's name"),
    ("../start", [], "name must be a connector's name"),
    ("nope", [], "no connector nope to run")])
def test_the_machine_writes_no_word_of_a_command(world, name, given, why):
    script(world.connectors / "fill-data", "touch ran; echo ran")
    with open(world.connectors / "connectors.toml", "a") as file:
        file.write('[choose]\nabout = "x"\ncommand = ["./fill-data"]\n'
                   'seconds = 9\ninputs = [{name = "plan", '
                   'values = ["free", "team"]}]\n')
    world.yes()
    line = started(world)
    ok, said = ask(line, "run", name=name, inputs=given)
    assert not ok and said.startswith("refused: ") and why in said, said
    assert not (line.run / "connectors" / "ran").exists()
    assert line.refused == 1
    assert ask(line, "run", name="choose", inputs=["team"])[0]
    assert (line.run / "connectors" / "ran").exists()


def test_what_a_connector_gets(world, monkeypatch):
    """Its inputs as words, where the test is, and none of the Terminal's own
    variables."""
    monkeypatch.setenv("MY_TOKEN", "secret")
    script(world.connectors / "fill-data",
           'pwd; echo "$# <$1>"; env; cat; echo done; exit 3')
    world.yes()
    line = started(world)
    ok, said = ask(line, "run", name="fill-data", inputs=["007"])
    assert not ok and said.startswith("it did not work: exit code 3\n")
    lines = (world.home / "fill-data.log").read_text().splitlines()
    assert lines[:2] == [str(line.run / "connectors"), "1 <7>"]
    got = dict(x.partition("=")[::2] for x in lines[2:-1])
    for name in ("LC_CTYPE", "PWD", "OLDPWD", "SHLVL", "_", "LD_LIBRARY_PATH",
                 "PYTHONPATH"):
        got.pop(name, None)
    kept = ("HOME", "PATH", "TMPDIR", "USER", "LOGNAME", "LANG", "SHELL")
    assert got == {
        **{x: os.environ[x] for x in kept if x in os.environ},
        "BRIDGE_SITE": str(line.run / "site" / "site"),
        "BRIDGE_ADDRESS": f"http://localhost:{world.port}",
        "BRIDGE_PORT": str(world.port), "BRIDGE_TEMP": str(line.run / "temp")}


def test_the_machine_sees_output_only_where_the_entry_allows_it(world):
    names = world.connectors / "connectors.toml"
    script(world.connectors / "fill-data",
           "seq 1000; echo 'a key: secret' >&2; exit $1")
    world.yes()
    line = started(world)
    said = ask(line, "run", name="fill-data", inputs=["2"])[1]
    assert said.splitlines()[0] == "it did not work: exit code 2"
    assert said.splitlines()[1:] == [
        *map(str, range(982, 1001)), "a key: secret"]
    names.write_text(names.read_text().replace("output = true",
                                               "output = false"))
    script(world.connectors / "start", "echo 'a key: secret'; exit 5")
    world.yes()
    ok, said = ask(line, "test", branch="main")
    assert not ok and said == (
        "it did not work: start ended with exit code 5. It has to go on for "
        "as long as the site runs (start.log on the Mac says more)")
    assert "secret" in (world.home / "start.log").read_text()
    assert "secret" not in world.log().splitlines()[-1]


@pytest.mark.parametrize(("end", "how"), [
    ("exit 3", "exit code 3"), ("kill -KILL $$", "signal 9 (SIGKILL)"),
    ("exit 0", "ok")])
def test_the_person_sees_how_a_connector_ended(world, capsys, end, how):
    """In the window and in the log. What it said is in its own log."""
    script(world.connectors / "fill-data", f"echo 'a key: secret'; {end}")
    world.yes()
    ok, said = ask(started(world), "run", name="fill-data", inputs=["2"])
    assert ok == (how == "ok") and said == (
        "exit code 0" if ok else f"it did not work: {how}") + "\na key: secret"
    for told in (world.log(), capsys.readouterr().out):
        assert re.findall(r'run "fill-data" \["2"\] -> (.*)', told) == [how]
    assert connectors.ending(-250) == "signal 250", "one without a name"


def test_a_connector_that_takes_too_long_ends_with_all_it_started(world):
    names = world.connectors / "connectors.toml"
    names.write_text(names.read_text().replace("seconds = 20", "seconds = 1"))
    script(world.connectors / "fill-data",
           "sleep 300 & echo $! >&2; sleep 300")
    world.yes()
    line = started(world)
    ok, said = ask(line, "run", name="fill-data", inputs=["1"])
    assert not ok and said.endswith("it took longer than 1 s, and was ended")
    assert gone(int((world.home / "fill-data.log").read_text()))
    assert ask(line, "text")[0]  # the test goes on


def test_what_a_connector_leaves_behind_ends_with_it(world):
    script(world.connectors / "fill-data", "sleep 300 & echo $!")
    world.yes()
    said = ask(started(world), "run", name="fill-data", inputs=["1"])[1]
    assert gone(int(said.splitlines()[-1]))


def test_connectors_need_a_test_that_runs(world):
    line = world.line()
    assert ask(line, "run", name="fill-data", inputs=["1"]) == (
        False, "it did not work: no test runs now: ask for one with test "
               "BRANCH")
    assert "\non  fill-data how-many\n" in ask(line, "actions")[1]
    names = world.connectors / "connectors.toml"
    names.write_text(names.read_text().partition("[fill-data]")[0])
    assert ask(line, "actions")[1].endswith(
        "\non  run\n    There is no connector to run.")
    names.write_text("[")
    ok, said = ask(line, "actions")
    assert not ok and str(world.folder) not in said
    assert "connectors: " in world.log() and "not in order" in said


WORDS = {"open": {"path": "/"}, "click": {"target": "Export list"},
         "type": {"target": "Name", "text": "Gerda"},
         "run": {"name": "fill-data", "inputs": ["1"]}}


@pytest.mark.parametrize("off", [*ACTIONS, REMOTE])
def test_an_action_that_is_switched_off(world, off):
    """Each by itself: nothing of it happens, the others go on, and the
    machine can see which."""
    world.mac = {"browser": "chrome",
                 "actions": [x for x in (*ACTIONS, REMOTE) if x != off]}
    line = started(world)
    ok, said = ask(line, off, **WORDS.get(off, {}))
    assert not ok and f"refused: {off} is switched off" in said
    assert not (world.folder / "ssh-calls").exists() and line.live is None
    told = ask(line, "actions")[1].splitlines()
    assert [x.split()[1] for x in told if x.startswith("off ")] == [
        off, *["fill-data", "database-read-only"] * (off == "run")]
    other = "text" if off != "text" else "console"
    assert ask(line, other)[0] and ask(line, "done")[0]


def test_what_is_on_before_anybody_says_so(world):
    """In a new settings file, and in one from before there was a list."""
    line = world.settings()
    old = line.read_text()
    said = next(x for x in old.splitlines() if x.startswith("actions = "))
    line.write_text(old.replace(said, ""))
    assert settings.load(line).actions == list(ACTIONS)
    new = tomllib.loads((PRODUCT / "src/test_bridge/new/settings.toml")
                        .read_text().replace("CONNECTORS", '"~/x"'))
    assert new["mac"]["actions"] == list(ACTIONS) and REMOTE not in ACTIONS
    shown = re.search(r"^actions = .*$", (PRODUCT / "README.md").read_text(
        encoding="utf-8"), re.M)[0]
    assert tomllib.loads(shown)["actions"] == [*ACTIONS, REMOTE]


def test_stop_runs_at_the_end_and_its_trouble_is_told(world):
    """After the site has ended, and not when the site never began."""
    def with_stop(text: str) -> None:
        script(world.connectors / "stop", text)
        world.yes()
    with open(world.connectors / "connectors.toml", "a") as file:
        file.write('[stop]\nabout = "x"\ncommand = ["./stop"]\nseconds = 1\n')
    ended = world.folder / "ended"
    with_stop(f'cat "$BRIDGE_TEMP/pid" > {ended}')
    app = 'echo $$ > "$BRIDGE_TEMP/pid"\n' + (
        world.connectors / "start").read_text().replace("#!/bin/sh\n", "")
    world.start(app)
    line = started(world)
    assert not ended.exists()
    assert ask(line, "done")[0]
    assert gone(int(ended.read_text())) and "did not work" not in world.log()
    for text, why in (("exit 4", "exit code 4"), ("sleep 60", "longer than 1 s")):
        with_stop(text)
        assert ask(line, "test", branch="main")[0]
        assert ask(line, "done")[0]
        told = world.log().splitlines()[-3:]
        assert "stop did not work: " in told[0] and why in told[0]
        assert "the test is over: done" in told[1]
    ended.unlink()
    with_stop(f"touch {ended}")
    with socket.create_server(("127.0.0.1", world.port)):
        assert not ask(line, "test", branch="main")[0]
    assert not ended.exists()


def test_an_address_where_another_program_answers(world):
    with socket.create_server(("127.0.0.1", world.port)):
        world.answers = ["yes"]
        ok, said = ask(world.line(), "test", branch="main")
    assert not ok and "another program is at" in said
    assert not (world.home / "start.log").exists()


@pytest.mark.parametrize(("text", "why"), [
    ("echo hm; exit 0", "start ended with exit code 0. It has to go on for as "
                        "long as the site runs (start.log on the Mac says "
                        "more)\nhm"),
    ("echo hm; sleep 60", "start took longer than 1 s: nothing is at the "
                          "address yet (start.log on the Mac says more)\nhm")])
def test_a_site_that_does_not_start(world, text, why):
    names = world.connectors / "connectors.toml"
    names.write_text(names.read_text().replace("seconds = 60", "seconds = 1"))
    world.start(text)
    world.answers = ["yes"]
    line = world.line()
    ok, said = ask(line, "test", branch="main")
    assert (ok, said) == (False, f"it did not work: {why}")
    assert line.run is None and not list(world.home.glob("run-*"))


def test_a_command_that_is_no_program(world):
    (world.connectors / "start").chmod(0o644)
    world.yes()
    world.answers = ["yes"]
    ok, said = ask(world.line(), "test", branch="main")
    assert (ok, said) == (
        False, "it did not work: its command does not start: the log on the "
               "Mac says why")
    assert ("(./start: Permission denied. Make it a program: chmod +x ./start "
            "in the connectors folder)") in world.log()


GOOD = """
[start]
about = "x"
command = ["./start"]
seconds = 9
inputs = []
[fill]
about = "x"
command = ["./fill"]
seconds = 9
inputs = [{name = "a", from = 1, to = 2}]
"""


@pytest.mark.parametrize(("old", "new", "why"), [
    ("[start]", "[begin]", r"there is no \[start\]"),
    ("[fill]", "[Fill]", r"\[Fill\]: a name has"),
    ("[fill]", '["../x"]', "a name has"),
    ("[start]", "x = 1\n[start]", r"\[x\]: it has to be a table"),
    ("inputs = []", "shell = true", "no others: not shell"),
    ("inputs = []", 'inputs = [{name = "a", from = 1, to = 2}]',
     "takes no inputs"),
    ('about = "x"\ncommand = ["./start"]', 'command = ["./start"]',
     "it needs about"),
    ('about = "x"\ncommand = ["./fill"]', 'about = "x\\ny"\n'
     'command = ["./fill"]', "about has to be one line"),
    ('["./fill"]', '"./fill"', "command has to be a list"),
    ('["./fill"]', "[]", "command has to be a list"),
    ('["./fill"]', '["./fill", 1]', "command has to be a list"),
    ("seconds = 9\ninputs = [{", "seconds = 901\ninputs = [{", "1 to 900"),
    ("seconds = 9\ninputs = [{", "seconds = true\ninputs = [{", "1 to 900"),
    ("inputs = [{", 'output = "yes"\ninputs = [{', "true or false"),
    ('[{name = "a", from = 1, to = 2}]', '"a"', "a list of at most 10"),
    ('{name = "a", from = 1, to = 2}', "{from = 1, to = 2}", "needs a name"),
    ("from = 1, to = 2", "from = 2, to = 1", "the input a needs either"),
    ("from = 1, to = 2", "from = 1.5, to = 2", "the input a needs either"),
    ("from = 1, to = 2", "from = 1", "the input a needs either"),
    ("from = 1, to = 2", "values = []", "the input a needs either"),
    ("from = 1, to = 2", "values = [1]", "the input a needs either"),
    ("from = 1, to = 2", 'from = 1, to = 2, values = ["b"]',
     "the input a needs either"),
    ("[start]", "[start", "Expected")])
def test_connectors_that_are_refused(old, new, why):
    def of(text: str) -> dict:
        return connectors.read({"connectors.toml": (False, text.encode())})
    assert list(of(GOOD)) == ["start", "fill"]
    assert old in GOOD
    with pytest.raises(ValueError, match=why):
        of(GOOD.replace(old, new, 1))


def test_a_number_of_64_bits_is_an_input():
    low, high = -(1 << 63), (1 << 64) - 1
    one = connectors.read({"connectors.toml": (False, GOOD.replace(
        "from = 1, to = 2", f"from = {low}, to = {high}").encode())})["fill"]
    for number in (low, 0, high):
        assert one.words([str(number)]) == ["./fill", str(number)]
    for number in (low - 1, high + 1, 10 ** 30):
        with pytest.raises(requests.Refused, match="a whole number from"):
            one.words([str(number)])


@pytest.mark.skipif(os.geteuid() == 0, reason="root may read everything")
def test_a_connector_that_cannot_be_read(world):
    """Is told, and the bridge goes on."""
    line = world.line()
    (world.connectors / "start").chmod(0)
    assert not ask(line, "test", branch="main")[0]
    assert "start: Permission denied" in world.log()


def test_a_folder_of_connectors_that_is_refused(world, monkeypatch):
    folder = world.connectors
    assert set(connectors.look(folder)) == {
        "connectors.toml", "start", "fill-data", "filter", "README.md",
        "database-read-only",
        ".gitignore"}
    for make, why in (
            (lambda x: x.symlink_to("/etc/passwd"), "x is a link"),
            (lambda x: x.symlink_to("/etc"), "x is a link"),
            (os.mkfifo, "x is a link or no file"),
            (lambda x: x.write_bytes(b"x" * 20_000_001), "20 MB")):
        make(folder / "x")
        with pytest.raises(ValueError, match=why):
            connectors.look(folder)
        (folder / "x").unlink()
    monkeypatch.setattr(connectors, "MOST_FILES", 4)
    with pytest.raises(ValueError, match="more than 4 files"):
        connectors.look(folder)
    with pytest.raises(ValueError, match="No such file"):
        connectors.look(folder / "none")
    with pytest.raises(ValueError, match="there is no connectors.toml"):
        connectors.read({})


# The browser.


def name_of(line: bridge.Bridge) -> str:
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
    monkeypatch.setattr(browser, "SETTLE", 0)
    page, tries = browsing.browser, []
    given = page._script

    def loading(script, *words):
        if script == browser._LOADED:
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


@pytest.mark.parametrize("name", ["safari", "chrome"])
def test_the_window_gets_the_size_of_the_settings(world, name):
    """Or what the screen has room for: 1280 x 775 at 0, 25 here."""
    world.mac = {"size": [1000, 700], "window": "shown"}
    line = started(world, browser=name)
    assert line.browser.size == (1000, 700)
    ask(line, "done")
    world.mac["size"] = [1440, 700]
    line = world.line()
    ok, said = ask(line, "test", branch="main", browser=name)
    assert ok and said.endswith("and / is open. The window became 1280 x 700, "
                                "not 1440 x 700")
    if name == "safari":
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
        page = safari.Safari(wanted())
        page._port = server.getsockname()[1]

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
        page.until = start + 0.5
        with pytest.raises(Failed):
            page._call("GET", "/status")
        assert time.monotonic() - start < 3
        thread.join()


# Chrome alone.


def wanted(program: str = "", folder: Path = Path(), **more: object
           ) -> browser.Wanted:
    """What the settings say about a browser."""
    return browser.Wanted(**{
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
                   "--no-proxy-server", "--disable-updater-scheduler",
                   "--webrtc-ip-handling-policy=disable_non_proxied_udp"):
        assert switch in asked
    without = next(x for x in asked if x.startswith("--disable-blink-"))
    assert {"WebBluetooth", "GetDisplayMedia", "WebUSB"} <= set(
        without.partition("=")[2].split(","))
    # One list: of two such switches Chrome reads only the last.
    [off] = [x for x in asked if x.startswith("--disable-features=")]
    assert {"MacAppCodeSignClone", "MediaRouter", "Prerender2"} <= set(
        off.partition("=")[2].split(","))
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
    assert set(chrome._KEYS) == plain | set("0123456789")
    assert chrome._KEYS["\""] == ("Quote", 222, True)
    assert chrome._KEYS["7"] == ("Digit7", 55, False)
    assert chrome._KEYS[" "] == ("Space", 32, False)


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


def test_a_page_goes_to_an_address_of_the_settings(world):
    """Such as one to sign in at, in each browser. `open` leads back."""
    world.others = ["https://docs.example"]
    app = world.origin / "site" / "app.py"
    app.write_text(app.read_text().replace(
        "<table>", '<a href="https://docs.example/x">Docs</a>'))
    world.commit("another address")
    line = started(world)
    for name in ("safari", "chrome"):
        assert ask(line, "test", branch="main", browser=name)[0]
        assert ask(line, "click", target="Docs") == (True, "done")
        assert "Alva" not in ask(line, "text")[1]
        assert ask(line, "open", path="/")[0]
        assert "Alva" in ask(line, "text")[1]


def test_a_page_that_wants_to_leave_stays(world):
    app = world.origin / "site" / "app.py"
    app.write_text(app.read_text().replace(
        "<table>", '<a href="https://docs.example/x?token=secret">Docs</a>'))
    world.commit("a way out")
    line = started(world, browser="chrome")
    ok, said = ask(line, "click", target="Docs")
    assert not ok and "secret" not in said
    assert ("the page wanted to go to https://docs.example, which is not in "
            "the settings on the Mac (others)") in said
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
    monkeypatch.setattr(chrome, "_MOST_MESSAGES", 60)
    monkeypatch.setattr(chrome, "_WHILE", 0.2)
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
    assert len(heard) == browser._MOST_HEARD + 1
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
        pipe = chrome.Pipe(process, lambda *_: None)
        now = time.monotonic
        monkeypatch.setattr(chrome.time, "monotonic",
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
    who, calls = tmp_path / "front", tmp_path / "calls"
    monkeypatch.setattr(front, "_LSAPPINFO", str(script(
        tmp_path / "lsappinfo", f"""echo "$@" >> {calls}
        case $1 in
          front) echo "ASN:0x0-1c01c:";;
          info) [ "$4" = "ASN:0x0-0x1c01c:" ] || exit 1
                echo "\\"CFBundleIdentifier\\"=\\"$(cat {who})\\"";;
        esac""")))
    monkeypatch.setattr(front, "_OPEN", str(script(
        tmp_path / "open", f'echo "open $@" >> {calls}')))

    def during(before: str, after: str) -> list[str]:
        who.write_text(before)
        calls.write_text("")
        with pytest.raises(Failed), front.keeps_its_place("com.browser"):
            who.write_text(after)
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
    monkeypatch.setattr(browser, "keeps_its_place", keeps)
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
    page = chrome.Chrome(wanted(program, folder, address=address,
                                shown=shown, size=(1100, 700)))

    def does(verb: str, *words: str) -> object:
        page.until = time.monotonic() + 40
        return getattr(page, verb)(*words)

    def fails(why: str, verb: str, *words: str) -> None:
        with pytest.raises(Failed, match=why):
            does(verb, *words)
    try:
        does("start")
        assert page.size == (1100, 700)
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
        assert page._script(
            "return Array.from(document.querySelectorAll('input, select'),"
            " (x) => x.value);") == ["Ann O'Neil \u4e16", "2021-03", "g", "",
                                    "abc", "One", "", "#aabbcc", "One",
                                    "Here"]
        assert page._script("return document.title;") == "keys 11"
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
        pid = page._process and page._process.pid
        does("stop")
    assert not pid or gone(pid)
    shutil.rmtree(folder)


class SafarisWay(chrome.Chrome):
    """A browser that is here, with Safari's scripts to click and to type."""

    _hit, _write = safari.Safari._hit, safari.Safari._write


def test_safaris_scripts_in_a_real_browser(real, traps, tmp_path):
    """Not Safari, but no stand-in either."""
    program, shown = real
    folder = tmp_path / "profile"
    folder.mkdir()
    page = SafarisWay(wanted(program, folder, address=traps[0],
                             shown=shown))
    page.until = time.monotonic() + 60
    try:
        page.start()
        page.open("/")
        page.click("Go")
        page.click("Bar")
        page.type("Name", "Ann O'Neil \u4e16")
        page.type("Name", "Ann")
        page.type("Notes", "new words")
        text = page.text()
        assert "trusted false" in text and "new words" in text
        assert page._script("return document.querySelector("
                               "'[aria-label=Bar] + text').textContent;") == "bar"
        assert page._script("return [document.title, document"
                               ".getElementById('name').value];") == [
            "Traps", "Ann"], "no key was pressed"
        for name, words in (("Short", "abcd"), ("File", "/etc/passwd")):
            with pytest.raises(Failed, match="does not hold"):
                page.type(name, words)
        for name, why in (("Off", "got no click"), ("Under", "lies over it"),
                          ("Country", "it is a list")):
            with pytest.raises(Failed, match=why):
                page.click(name)
    finally:
        page.stop()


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
    # The page asks its site twice before it comes to its mistake.
    end = time.monotonic() + 20
    while "TypeError" not in (said := ask(line, "console")[1]):
        assert said == "nothing" and time.monotonic() < end, said
        time.sleep(0.1)
    assert "Bodo" not in ask(line, "text")[1]
    assert ask(line, "done")[0] and not folder.exists()


def test_the_example_as_it_was(world, real):
    """TEMPORARY (issue #174): the test before the mend, and a slow site."""
    program, shown = real
    world.mac = {"chrome": program, "window": "shown" if shown else "hidden"}
    line = started(world, browser="chrome")
    assert ask(line, "click", target="Delete Bodo Marrowick")[0]
    assert "TypeError" in ask(line, "console")[1]


# The product, and its pages.


def imported(folder: Path) -> set[str]:
    """What the code in *folder* imports, by the first word of its name."""
    found = set()
    for path in folder.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                found |= {x.name.partition(".")[0] for x in node.names}
            elif isinstance(node, ast.ImportFrom) and not node.level:
                found.add(node.module.partition(".")[0])
    return found


def test_it_needs_nothing_but_python():
    """And TigerHarness, in the same repository, does not need it."""
    assert "json" in imported(PRODUCT / "src")
    assert imported(PRODUCT / "src") <= sys.stdlib_module_names
    assert imported(PRODUCT / "sample") <= sys.stdlib_module_names
    assert "test_bridge" not in imported(PRODUCT.parent / "src")


def test_the_page_asks_as_bridge_does():
    """Every ``bridge`` line on the page is one that ``bridge`` takes, and the
    page has all of them."""
    page = (PRODUCT / "README.md").read_text(encoding="utf-8")
    lines = re.findall(r"bridge ask ([^;`|)\n]+)", page)
    asked = {ask_box._asked(shlex.split(x.replace("NAME", "its-name")))["do"]
             for x in lines}
    assert asked == set(requests.FIELDS)
    commands = set(re.findall(r"^ *(?:\S+ )*bridge (new|pair|serve|ask)\b", page,
                              re.MULTILINE))
    assert commands == {"new", "pair", "serve", "ask"}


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
        assert "start ended, and the site with it" in world.log()
    assert all(map(gone, pids))
    assert len(world.calls("Browser.close" if name == "chrome" else
                           "/session/s%201")) == 1
    assert not list(world.home.glob("run-*"))


def test_what_the_site_started_ends_too(world):
    world.start("sleep 300 & echo $! >&2\n" + (
        world.connectors / "start").read_text())
    world.answers = ["yes"]
    line = world.line()
    assert ask(line, "test", branch="main")[0]
    child = int((world.home / "start.log").read_text().splitlines()[0])
    ask(line, "done")
    assert gone(child)


@pytest.mark.parametrize(("tidy", "done"), [("sleep 0.5; ", True),
                                            ("sleep 30; ", False)])
def test_what_start_started_has_time_to_tidy_up(world, tidy, done):
    """Also when the shell that started it is gone at once."""
    child = world.folder / "child"
    ready = world.folder / "ready"
    process = subprocess.Popen(["sh", "-c", (
        f"sh -c 'trap \"{tidy}touch {child}; exit\" TERM; touch {ready}; "
        "while :; do sleep 0.05; done' & wait")], start_new_session=True)
    while not ready.exists():
        time.sleep(0.02)
    begun = time.monotonic()
    vm.stop(process, 2)
    assert child.exists() == done
    assert (time.monotonic() - begun < 1.9) == done
    with pytest.raises(ProcessLookupError):
        os.killpg(process.pid, 0)


@pytest.fixture
def signals():
    """The test may change what signals do."""
    before = {number: signal.getsignal(number) for number in vm.STOPS}
    yield
    for number, handler in before.items():
        signal.signal(number, handler)


@pytest.mark.usefixtures("signals")
def test_ctrl_c_waits_until_a_new_program_is_noted():
    noted = []
    with pytest.raises(KeyboardInterrupt):
        with vm.no_stop_yet():
            os.kill(os.getpid(), signal.SIGINT)
            noted.append(1)
    assert noted == [1]


@pytest.mark.usefixtures("signals")
def test_only_the_first_signal_ends_the_program():
    """A second one would cut short what ends the site."""
    with pytest.raises(KeyboardInterrupt):
        vm.stop_now()
    for number in vm.STOPS:
        os.kill(os.getpid(), number)


# The connection.


def test_nothing_from_the_machine_reaches_a_shell(tmp_path):
    """ssh hands its last word to a shell: it is made of the settings."""
    machine = vm.Machine("ssh", "me@vm", "~/.local/bin/bridge", "/b",
                         tmp_path / "key")
    words = machine.words("take")
    assert words[-1] == "~/.local/bin/bridge hand take /b"
    assert words[-3:-1] == ["--", "me@vm"]
    for option in ("ClearAllForwardings=yes", "ForwardAgent=no",
                   "ForwardX11=no", "BatchMode=yes", "Tunnel=no",
                   "GSSAPIDelegateCredentials=no", "ControlPath=none",
                   "StrictHostKeyChecking=yes", "KnownHostsCommand=none",
                   f'UserKnownHostsFile="{tmp_path}/key"'):
        assert words[words.index(option) - 1] == "-o"


def test_the_connection_carries_none_of_the_users_variables(
        world, monkeypatch):
    """ssh's own settings may send some along."""
    monkeypatch.setenv("MY_TOKEN", "secret")
    script(world.bin / "ssh", f"env > {world.folder}/env\n"
           "echo 'test-bridge: null'")
    assert world.line().machine.take() is None
    got = (world.folder / "env").read_text()
    assert "PATH=" in got and "secret" not in got


@pytest.mark.parametrize(("says", "why"), [
    ("exit 3", "did not answer"),
    ("echo 'Permission denied' >&2; exit 255",
     "ssh does not get in: Permission denied"),
    ("echo hello", "did not answer"),
    ("echo 'test-bridge: ['", "not JSON"),
    ("echo 'test-bridge: [1]'", "not a request"),
    ("""echo 'test-bridge: {"id": "../../x", "request": "{}"}'""",
     "not a request"),
    ("""echo 'test-bridge: {"id": "0123456789abcdef", "request": 1}'""",
     "not a request"),
    ("head -c 100000 /dev/zero", "more than 65536 bytes"),
    ("head -c 100000 /dev/zero >&2", "more than 65536 bytes"),
])
def test_a_machine_that_answers_nonsense(world, says, why):
    script(world.bin / "ssh", says)
    with pytest.raises(Failed, match=why):
        world.line().machine.take()


def test_a_connection_that_hangs_is_cut(tmp_path):
    with pytest.raises(Failed, match="took longer"):
        vm.run(["sleep", "60"], seconds=0.3, most=10)
    with pytest.raises(Failed, match="took longer"):
        vm.run(["sh", "-c", "exec >&- 2>&-; sleep 60"], seconds=0.3,
                    most=10)


def test_a_connection_that_leaves_a_program_behind_is_over():
    """ssh's shared connection stays, and holds the pipe open."""
    start = time.monotonic()
    code, out, _ = vm.run(["sh", "-c", "sleep 5 & echo hi"], seconds=4,
                               most=10)
    assert (code, out) == (0, b"hi\n")
    assert time.monotonic() - start < 3


def test_a_lost_connection_is_told_once_and_tried_again(world, monkeypatch):
    """And the wall is looked at each time before a request is taken."""
    line = world.line()
    looks = []
    monkeypatch.setattr(wall, "look", lambda *_: looks.append(1))
    tries = []

    def take():
        tries.append(1)
        if len(tries) > 5:
            raise KeyboardInterrupt
        raise Failed("away" if len(tries) < 4 else "something else")
    monkeypatch.setattr(line.machine, "take", take)
    monkeypatch.setattr(bridge.time, "sleep", lambda _: None)
    with pytest.raises(KeyboardInterrupt):
        line.serve()
    assert world.log().count("No connection: away. Trying again.") == 1
    assert world.log().count("No connection: something else.") == 1
    assert len(looks) == len(tries)


# The settings.


@pytest.mark.parametrize(("old", "new", "why"), [
    ("[mac]", "[more]\n[mac]", "no others"),
    ('way = "lima"', "", r"\[vm\] needs"),
    ('way = "lima"', 'way = "sh"', "way is not allowed"),
    ('name = "helper"', 'name = "-oProxyCommand=id"', "name is not allowed"),
    ('name = "helper"', 'name = "../helper"', "name is not allowed"),
    ("[vm]", '[vm]\npassword = "x"', "no others"),
    ("vm-bridge", "vm-bridge; id", "bridge is not allowed"),
    ("vm-bridge", "vm bridge", "bridge is not allowed"),
    ('branches = ["main"]', 'branches = ["--all"]', "branches is not allowed"),
    ('branches = ["main"]', "branches = []", "branches is not allowed"),
    ('branches = ["main"]', 'branches = ["caf\u00e9"]', "plain letters"),
    ('folder = "site"', 'folder = "../x"', "folder"),
    ('folder = "site"', 'folder = "a/../../x"', "must stay"),
    ("http://localhost", "https://example.com", "address is not allowed"),
    ("connectors = ", 'connectors = "there" # ', "connectors is not allowed"),
    ("minutes = 30", "minutes = 0", "1 to 240"),
    ("minutes = 30", "minutes = true", "1 to 240"),
    ('browser = ["safari", "chrome"]', 'browser = "firefox"', "browser is not"),
    ('browser = ["safari", "chrome"]', "browser = []", "browser is not"),
    ('browser = ["safari", "chrome"]', "browser = [[]]", "browser is not"),
    ('"chrome-remote-control"]', '"safari-remote-control"]', "actions is not"),
    ('"chrome-remote-control"]', "[]]", "actions is not"),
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
])
def test_settings_that_are_refused(world, old, new, why):
    path = world.settings()
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new, 1))
    with pytest.raises(ValueError, match=why):
        settings.load(path)


def test_a_folder_whose_name_ssh_would_read(tmp_path):
    for name in ("100%", 'a"b', "$HOME", "a\\b"):
        with pytest.raises(ValueError, match="ssh does not take"):
            settings.load(tmp_path / name / "settings.toml")


def test_the_settings_that_bridge_new_writes(tmp_path, monkeypatch, capsys):
    """They need one change at most, and hold what their words say."""
    monkeypatch.setenv("HOME", "/Users/kim")
    monkeypatch.setenv("TEST_BRIDGE_FOLDER", str(tmp_path / "own"))
    place = tmp_path / 'my "own" \u4e16'
    assert mac.new(str(place)) == 0
    found = settings.load(tmp_path / "own" / "settings.toml")
    assert found == settings.Settings(
        tmp_path / "own", "lima", "helper", "~/.local/bin/bridge",
        "~/test-bridge", "https://github.com/DingyuZhou/TigerHarness.git",
        ["main", "develop"], "test-bridge/sample", "http://localhost:3000", [],
        place, list(ACTIONS), ["chrome"], {
            "safari": "/usr/bin/safaridriver",
            "chrome": "/Applications/Google Chrome.app/Contents/MacOS/"
                      "Google Chrome"}, "hidden", (1440, 900), 30)
    assert (PRODUCT.parent / found.site_folder / "app.py").is_file()
    assert (tmp_path / "own").stat().st_mode & 0o777 == 0o700
    assert os.access(place / "start", os.X_OK)
    assert "CHANGE" in capsys.readouterr().out
    # Again: nothing that is there is written over.
    assert mac.new(str(place)) == 2
    assert mac.new(str(place / "start")) == 2
    (tmp_path / "own" / "settings.toml").write_text("mine")
    (tmp_path / "empty").mkdir()
    assert mac.new(str(tmp_path / "empty")) == 0
    assert (tmp_path / "own" / "settings.toml").read_text() == "mine"
    assert f'connectors = "{tmp_path}/empty"' in capsys.readouterr().out


@pytest.mark.parametrize("place", ["own", ".", "link"])
def test_the_connectors_get_a_folder_of_their_own(
        tmp_path, monkeypatch, capsys, place):
    """Not the bridge's, nor one around it: what it writes there would be new
    connectors at the next test."""
    home = tmp_path / "home"
    home.mkdir()
    (tmp_path / "link").symlink_to(home)
    monkeypatch.setenv("TEST_BRIDGE_FOLDER", str(home / "own"))
    assert mac.new(str(home / place if place != "link" else
                       tmp_path / "link" / "own")) == 2
    assert "own is the bridge's own folder" in capsys.readouterr().err
    assert not list(home.iterdir())
    assert mac.new(str(home / "my-connectors")) == 0


# The machine's side.


ASK = [sys.executable, "-m", "test_bridge", "ask"]


def box(*words: str, folder: Path, cwd: Path) -> subprocess.CompletedProcess:
    """``bridge ask`` with *words*."""
    return subprocess.run([*ASK, "--folder", folder, *words], cwd=cwd,
                          capture_output=True, text=True, timeout=60)


def test_ask_says_when_nobody_is_there(tmp_path):
    done = box("--wait", "0.3", "text", folder=tmp_path / "f", cwd=tmp_path)
    assert done.returncode == 3
    assert done.stderr.startswith("Nobody is there: ")
    assert os.listdir(tmp_path / "f" / "requests") == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root may write everywhere")
def test_a_picture_that_cannot_be_written(tmp_path):
    """Said before the Mac takes one."""
    (tmp_path / "shut").mkdir(mode=0o500)
    for name in ("shut/a.png", "none/a.png"):
        done = box("picture", name, folder=tmp_path / "vm", cwd=tmp_path)
        assert done.returncode == 2 and "cannot be written" in done.stderr
    assert not (tmp_path / "vm").exists()


def test_an_answer_that_is_taken_while_old_ones_go(tmp_path, monkeypatch):
    """Whoever asked takes it as soon as it is there."""
    listed = os.listdir
    monkeypatch.setattr(hand.os, "listdir", lambda x: [*listed(x), "gone"])
    hand.answer(str(tmp_path), {"id": "0" * 16, "said": "x"})
    assert (tmp_path / "answers" / f"{'0' * 16}.json").exists()


def test_ask_says_when_the_answer_does_not_come(tmp_path):
    asked = subprocess.Popen([*ASK, "--folder", tmp_path, "--wait", "3",
                              "text"], stderr=subprocess.PIPE, text=True)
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
    page = (PRODUCT / "sample" / "app.py").read_text()
    code = (PRODUCT / "sample" / "page.js").read_text()
    assert 'id="export-list"' in page and '"export-list"' not in code
    assert 'getElementById("count")' in code and 'id="count"' not in page
    assert 'type="month"' in page


def test_the_site_keeps_customers(world):
    database = world.folder / "customers.db"

    def fill(*more: str) -> int:
        return subprocess.run([sys.executable, PRODUCT / "sample" / "fill.py",
                               database, *more], capture_output=True).returncode
    assert (fill("3"), fill(), fill(), fill("3")) == (1, 0, 1, 0)
    app = subprocess.Popen(
        [sys.executable, "app.py", "--port", str(world.port)],
        cwd=PRODUCT / "sample", stderr=subprocess.DEVNULL,
        stdout=subprocess.PIPE, text=True,
        env={"SITE_DATABASE": str(database), "PYTHONUNBUFFERED": "1"})
    try:
        assert "http://localhost" in app.stdout.readline()

        def send(method, path, body="", kind="application/json"):
            with contextlib.closing(http.client.HTTPConnection(
                    "localhost", world.port, timeout=10)) as line:
                line.request(method, path, body, {"Content-Type": kind})
                return line.getresponse().read().decode()
        new = {"name": "<b>Zora", "email": "g@example.com", "city": "Oake",
               "since": "2025-01"}
        assert send("POST", "/customers", json.dumps(new)) == "Saved."
        assert "&lt;b&gt;Zora" in send("GET", "/customers")
        new["city"] = "Lanner"
        assert send("PUT", "/customers/10", json.dumps(new)) == "Saved."
        assert "<td>Lanner<td>January 2025" in send("GET", "/customers/rows")
        assert send("DELETE", "/customers/10") == "Saved."
        assert "Zora" not in send("GET", "/customers/rows")
        assert "needs a month" in send(
            "POST", "/customers", json.dumps({**new, "since": "January"}))
        assert send("DELETE", "/customers/1", kind="text/plain") == "Send JSON."
    finally:
        app.kill()
        app.communicate()


# All of it: a person at a terminal, and the machine's command.


class Terminal:
    """The Mac's program in a terminal of its own."""

    def __init__(self, world: World, verb: str = "serve") -> None:
        world.settings()
        self.keys, self.theirs = pty.openpty()
        # A session's first program that opens a terminal gets it as its own,
        # so that Ctrl-C reaches it.
        self.program = subprocess.Popen(
            ["sh", "-c", 'exec "$0" -m test_bridge "$1" <>"$2" >&0 2>&1',
             sys.executable, verb, os.ttyname(self.theirs)],
            start_new_session=True)
        self.shown = ""

    def until(self, text: str) -> None:
        """Read what it shows up to *text*."""
        while text not in self.shown:
            if not select.select([self.keys], [], [], 40)[0]:
                pytest.fail(f"went quiet without {text!r}:\n{self.shown}")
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
    left = world.home / "run-killed" / "browser"  # by one that was killed
    left.mkdir(parents=True)
    terminal = Terminal(world)
    try:
        terminal.until("looking for requests")
        os.close(terminal.theirs)  # the program has it open by now
        assert not left.parent.exists()
        terminal.type("yes\n")  # too early: for no question
        asked = subprocess.Popen(
            [*ASK, "--folder", world.vm, "test", "main",
             *(["--browser", "chrome"] if name == "Chrome"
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
        assert not bridge.someone_at(f"http://localhost:{world.port}")
        assert "the test is over: the program stops" in world.log()
    finally:
        if terminal.program.poll() is None:
            terminal.program.kill()


def test_the_program_says_what_it_needs_first(world, capsys):
    """In the order of the page: a folder, the machine, a person."""
    world.settings()

    def run(verb: str = "serve") -> str:
        done = subprocess.run(
            [sys.executable, "-m", "test_bridge", verb], input="yes\nyes\n",
            capture_output=True, text=True, timeout=30)
        assert (done.returncode, done.stdout) == (2, "")
        return done.stderr
    assert "in a Terminal" in run() and "in a Terminal" in run("pair")
    (world.home / "settings.toml").write_text("[vm]")
    assert f"{world.home}/settings.toml: it needs the tables" in run()
    (world.home / "settings.toml").unlink()
    assert "Make one with: bridge new FOLDER" in run()
    found = settings.load(world.settings())
    (world.home / "machine.key").unlink()
    assert bridge.serve(found) == 2
    assert "Run: bridge pair" in capsys.readouterr().err
    (world.connectors / "start").unlink()
    (world.connectors / "connectors.toml").unlink()
    assert bridge.serve(found) == 2
    assert "there is no connectors.toml" in capsys.readouterr().err


# The wall.


def test_a_wall_without_a_hole(world):
    """The machine tries a way to the Mac that is none, and shares nothing
    of the bridge's."""
    (world.folder / "macs").write_text("127.0.0.9")
    (world.folder / "mounts").write_text(
        f"proc /proc proc rw 0 0\nmount0 {world.connectors} virtiofs rw 0 0\n")
    line = world.line()
    wall.look(line.machine, world.home)
    assert not list(world.home.glob(".look*"))


def test_a_machine_that_reaches_the_macs_own_address(world):
    """Said so, and nothing is served."""
    (world.folder / "macs").write_text("127.0.0.1")
    terminal = Terminal(world)
    terminal.until("nothing is served.")
    terminal.until("- The machine reaches what runs on this Mac for this Mac")
    terminal.until("limactl edit helper --set '.networkOpts.hostLoopback = "
                   "false'")
    assert terminal.program.wait(20) == 1
    assert "looking for requests" not in world.log()
    assert not (world.vm / "requests").exists()


@pytest.mark.parametrize("ports", ["127.0.0.1 127.0.0.9",
                                   "127.0.0.9 127.0.0.1"])
def test_a_machine_whose_ports_open_on_the_mac(world, ports):
    """As Lima does by itself. It may do so for one kind of port alone."""
    (world.folder / "ports").write_text(ports)
    machine = world.line().machine
    with pytest.raises(wall.Open) as found:
        wall.look(machine, world.home)
    said = str(found.value)
    assert "- A port that the machine opens is open on this Mac's" in said
    assert ("""    limactl edit helper --set '.portForwards = [{"guestIP": """
            """"0.0.0.0", "guestIPMustBeZero": false, "proto": "any", """
            """"ignore": true}] + .portForwards'\n""") in said
    assert "reaches what runs" not in said and "shares a folder" not in said


def test_all_holes_are_told_at_once(world):
    """Or a person starts the machine anew for each."""
    (world.folder / "ports").write_text("127.0.0.1 127.0.0.1")
    (world.folder / "macs").write_text("127.0.0.1")
    (world.folder / "mounts").write_text("x / virtiofs rw 0 0\n")
    with pytest.raises(wall.Open) as found:
        wall.look(world.line().machine, world.home)
    said = str(found.value)
    assert said.count("\n- ") == 3 and said.count("limactl edit") == 1
    for how in ("hostLoopback = false | .portForwards = [",
                "+ .portForwards | .mounts = []'"):
        assert how in said


def test_the_machine_says_its_word_for_a_while(monkeypatch):
    """Lima needs some seconds to see a port. One that is taken is no end."""
    monkeypatch.setattr(hand, "HERE", ("127.0.0.1", "127.0.0.1"))
    with socket.create_server(("127.0.0.1", 0)) as taken:
        ports = [taken.getsockname()[1], next(PORTS)]
        hand.listen("word", ports)
        for _ in range(3):
            with socket.create_connection(("127.0.0.1", ports[1])) as line:
                assert line.recv(9) == b"word"
    assert hand.OPEN > 2 * 3  # Lima looks each 3 s


def test_the_way_out_of_the_machine_is_tried_too(world, monkeypatch):
    """Where Linux sends all else, and where ssh says the Mac calls from."""
    (world.folder / "routes").write_text(
        "Iface Destination Gateway Flags\n"
        "eth0 00000000 0205A8C0 0003\neth0 0005A8C0 00000000 0001\n")
    monkeypatch.setattr(hand, "ROUTES", str(world.folder / "routes"))
    monkeypatch.setenv("SSH_CONNECTION", "10.0.0.7 5000 10.0.0.8 22")
    assert hand.macs() == {"192.168.5.2", "host.lima.internal", "10.0.0.7"}
    (world.folder / "routes").write_text("x\neth0 00000000 0100A8C0 0003\n")
    monkeypatch.setenv("SSH_CONNECTION", "127.0.0.1 5000 127.0.0.1 22")
    assert hand.macs() == {"192.168.5.2", "host.lima.internal", "192.168.0.1"}
    monkeypatch.setattr(hand, "ROUTES", str(world.folder / "none"))
    assert hand.macs() == {*hand.LIMAS}


def test_another_caller_is_not_taken_for_the_machine(world, monkeypatch):
    """Only the word counts, and nobody can hold the look up for long."""
    def busy(port: int, word: str, paths: list[str], _: object) -> None:
        assert [Path(x).parent for x in paths] == sorted(
            [world.home, Path(wall.__file__).parent])
        assert all(word in x and os.path.exists(x) for x in paths)
        marks.extend(paths)
        for text in (b"", b"GET / HTTP/1.1\r\n\r\n", b"0" * 32, b"x" * 999):
            with socket.create_connection(("127.0.0.1", port)) as line:
                line.sendall(text)
        silent.append(socket.create_connection(("127.0.0.1", port)))
    silent: list[socket.socket] = []
    marks: list[str] = []
    machine = world.line().machine
    monkeypatch.setattr(machine, "look", busy)
    start = time.monotonic()
    wall.look(machine, world.home)
    assert time.monotonic() - start < 5
    silent[0].close()
    assert marks and not any(map(os.path.exists, marks))


def test_a_look_among_too_many_callers(world, monkeypatch):
    """It cannot tell then, and says so. Nor can they hold it up."""
    def crowd(port: int, word: str, *_: object) -> None:
        for _ in range(40):
            lines.append(socket.create_connection(("127.0.0.1", port)))
            lines[-1].close()
        with socket.create_connection(("127.0.0.1", port)) as line:
            line.sendall(word.encode())

    def slow(port: int, *_: object) -> None:
        lines.append(socket.create_connection(("127.0.0.1", port)))
        threading.Thread(target=drip, args=(lines[-1],), daemon=True).start()

    def drip(line: socket.socket) -> None:
        with contextlib.suppress(OSError):
            for _ in range(20):
                line.sendall(b"0")
                time.sleep(0.4)
    lines: list[socket.socket] = []
    machine = world.line().machine
    monkeypatch.setattr(machine, "look", crowd)
    with pytest.raises(Failed, match="is not to be seen"):
        wall.look(machine, world.home)
    monkeypatch.setattr(machine, "look", slow)
    start = time.monotonic()
    wall.look(machine, world.home)
    assert time.monotonic() - start < 5


@pytest.fixture
def shut(tmp_path):
    """A folder that nobody but root may look at, until the test is over: else
    nobody could delete it either."""
    made = tmp_path / "shut"
    made.mkdir(mode=0)
    yield made
    made.chmod(0o700)


@pytest.mark.skipif(os.geteuid() == 0, reason="root may look everywhere")
def test_a_shared_folder_that_is_shut(world, shut):
    """Whoever becomes root in the machine can read it."""
    (world.folder / "mounts").write_text(f"x {shut} vboxsf rw 0 0\n")
    with pytest.raises(wall.Open, match="which only root may look at"):
        wall.look(world.line().machine, world.home)
    # Each Linux has some of its own, and they share nothing with a Mac.
    (world.folder / "mounts").write_text("".join(
        f"{kind} {shut} {kind} rw 0 0\n" for kind in (
            "debugfs", "tracefs", "bpf", "ramfs", "overlay", "fuse.portal")))
    wall.look(world.line().machine, world.home)


@pytest.mark.parametrize(("mount", "of", "way"), [
    ("/", "", "lima"), ("mac", "", "lima"), ("a b", "mac", "ssh")])
def test_a_shared_folder_that_holds_the_bridge(world, mount, of, way):
    """At its own place, itself, or somewhere else under another name."""
    if of:  # the machine sees the Mac's folder there
        (world.folder / mount).symlink_to(world.folder / of)
    where = os.path.join(world.folder, mount)
    (world.folder / "mounts").write_text(
        f"proc /proc proc rw 0 0\nx {where.replace(' ', chr(92) + '040')} "
        "9p rw 0 0\n")
    line = world.line()
    line.machine.way = way
    with pytest.raises(wall.Open) as found:
        wall.look(line.machine, world.home)
    said = str(found.value)
    assert f"There they are at {where}" in said and "limactl" in said \
        if way == "lima" else "limactl" not in said
    assert not list(world.home.glob(".look*"))


def test_a_shared_folder_that_holds_the_program(world):
    """As the whole home folder does."""
    source = Path(wall.__file__).parent
    (world.folder / "mounts").write_text(
        f"x {source.parent.parent} virtiofs ro 0 0\n")
    with pytest.raises(wall.Open, match="holds the bridge's own files"):
        wall.look(world.line().machine, world.home)


@pytest.mark.parametrize("says", [
    "null", "[]", '{"found": 7}', '{"found": null, "more": 1}'])
def test_a_look_that_makes_no_sense(world, says):
    script(world.bin / "ssh", f"echo 'test-bridge: {says}'")
    with pytest.raises(Failed, match="makes no sense"):
        wall.look(world.line().machine, world.home)
