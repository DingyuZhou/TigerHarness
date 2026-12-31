"""How a helper's program is installed (:mod:`tigerharness.helpers.pinned`):
at one commit, with the libraries and the build tool that commit names, by
their hashes. ``uv`` and git are stand-ins here; what the real ones refuse
is in the module's head."""
from __future__ import annotations

import io
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from tigerharness.helpers import base, github, helper, pinned, project, renew
from tigerharness.helpers.github import Unknown

COMMIT, OLD = "b" * 40, "a" * 40
TOP = Path(pinned.__file__).parents[3]


def installed() -> list[tuple]:
    did = []
    pinned.install(COMMIT, lambda *step: did.append(step))
    return did


def test_the_checked_ones_come_first_and_the_install_has_no_network():
    steps = [argv for _what, argv, _cwd, _more in installed()]
    assert [argv[:3] for argv in steps] == [
        ["git", "init", "-q"], ["git", "-C", steps[1][2]],
        ["git", "-C", steps[1][2]], ["uv", "pip", "install"],
        ["uv", "pip", "install"], ["uv", "tool", "install"]]
    assert steps[1][-2:] == [project.PROJECT_URL, COMMIT]
    assert steps[2][-3:] == [COMMIT, "--", pinned.PINS]
    pins = f"{steps[1][2]}/{pinned.PINS}"
    libraries, program, tool = steps[3:]
    assert "--require-hashes" in libraries and ":all:" in libraries
    assert libraries[-2:] == ["-r", pins]
    assert {"--require-build-hashes", "--no-deps"} <= set(program)
    assert "--offline" in tool
    for argv in (program, tool):
        assert argv[argv.index("--build-constraints") + 1] == pins
        assert argv[-1].endswith(f" @ git+{project.PROJECT_URL}@{COMMIT}")
    assert all("--no-config" in argv for argv in steps[3:])


def test_one_cache_of_its_own_and_nothing_stays():
    did = installed()
    [cache] = {more["UV_CACHE_DIR"] for *_step, more in did}
    assert renew.folder() in Path(cache).parents
    assert not Path(cache).parent.exists()
    assert {cwd for _what, _argv, cwd, _more in did} == {Path("/")}


def test_a_step_that_fails_ends_it():
    did = []

    def step(what, argv, cwd, more):
        did.append(what)
        if "libraries" in what:
            raise RuntimeError(what)
    with pytest.raises(RuntimeError):
        pinned.install(COMMIT, step)
    assert did[-1] == "checking the libraries"
    assert list(renew.folder().glob(".install-*")) == []


def test_the_pins_name_all_that_the_project_asks_for():
    """A library added to pyproject.toml without its pin would stop every
    helper's update."""
    asked = tomllib.loads((TOP / "pyproject.toml").read_text())
    names = {re.split(r"[<>=!~\[; ]", need)[0].lower() for need in (
        *asked["project"]["dependencies"],
        *asked["project"]["optional-dependencies"]["all"],
        *asked["build-system"]["requires"])}
    pins = [block for block in re.split(r"\n(?=\w)", "\n".join(
        line for line in (TOP / pinned.PINS).read_text().splitlines()
        if not line.startswith("#")))]
    held = {}
    for block in pins:
        name, _, rest = block.partition("==")
        held[name] = rest
    assert names <= held.keys()
    assert all(re.search(r"--hash=sha256:[0-9a-f]{64}", rest)
               for rest in held.values())


def test_the_small_environment(tmp_path, monkeypatch):
    monkeypatch.setattr(github, "real_home", lambda: tmp_path)
    assert pinned.small_env({
        "PATH": "/a:.:bin:/b", "HOME": "/else", "LANG": "C", "UV_INDEX": "x",
        "GIT_DIR": "x", "PYTHONPATH": "x", "https_proxy": "p"}) == {
        "LANG": "C", "https_proxy": "p", "HOME": str(tmp_path),
        "PATH": f"/a:/b:{tmp_path}/.local/bin", "GIT_TERMINAL_PROMPT": "0"}


class TestTheProgramAlone:
    """``helper update --program``, the first step of ``update --all``."""

    def go(self, monkeypatch, tip=COMMIT, code=0,
           uv=b"uv 0.13.10 (x)\n"):
        monkeypatch.setattr(project, "program_commit", lambda: OLD)

        def asked(run, clone, url, branch, fetch):
            assert (url, branch, fetch) == (
                f"{project.PROJECT_URL}.git", "develop", False)
            if tip is None:
                raise Unknown("GitHub could not be asked")
            return tip
        monkeypatch.setattr(base, "remote_tip", asked)
        ran, out = [], io.StringIO()
        monkeypatch.setattr(pinned.shutil, "which", lambda *a, **k: "uv")

        def run(argv, env, cwd, **kw):
            if argv == ["uv", "--version"]:
                return subprocess.CompletedProcess(argv, 0, uv)
            ran.append((argv, env))
            return subprocess.CompletedProcess(argv, code)
        return helper.install_newest({"PATH": "/x", "UV_INDEX": "y"}, out,
                                     run), out.getvalue(), ran

    def test_it_installs_the_newest_and_notes_it(self, monkeypatch):
        code, out, ran = self.go(monkeypatch)
        assert code == 0 and COMMIT in out and len(ran) == 6
        assert "UV_INDEX" not in ran[-1][1]
        assert ran[-1][1]["UV_CACHE_DIR"]
        assert renew.installed() == (OLD, COMMIT)

    @pytest.mark.parametrize("kw, says", [
        ({"code": 3}, "git ended with exit code 3"),
        ({"uv": b"uv 0.12.99\n"}, "update uv (`uv self update`"),
        ({"tip": ""}, "develop was not found"),
        ({"tip": None}, "could not be asked")])
    def test_what_fails_is_said(self, monkeypatch, kw, says):
        code, out, ran = self.go(monkeypatch, **kw)
        assert code == helper.REFUSED and says in out and len(ran) <= 1

    def test_the_command_is_a_persons(self, monkeypatch):
        did = []
        monkeypatch.setattr(helper, "install_newest",
                            lambda env, out: did.append(env) or 0)
        for terminal, code in ((False, helper.REFUSED), (True, 0)):
            assert helper.main(["update", "--program"], env={"A": "1"},
                               out=io.StringIO(),
                               terminal=lambda: terminal) == code
        assert did == [{"A": "1"}]


@pytest.mark.parametrize("said, why", [
    (b"uv 0.13.0\n", ""), (b"uv 0.13.10 (aarch64)\n", ""),
    (b"uv 1.0.0\n", ""), (b"what?\n", ""),
    (b"uv 0.9.30\n", "`uv` here is 0.9.30, and an update needs 0.13.0"),
    (None, "`uv --version` did not run (TimeoutExpired)")])
def test_an_old_uv_is_said(monkeypatch, said, why):
    monkeypatch.setattr(pinned.shutil, "which", lambda *a, **k: "uv")

    def run(argv, **kw):
        if said is None:
            raise subprocess.TimeoutExpired(argv, kw["timeout"])
        return subprocess.CompletedProcess(argv, 0, said)
    found = pinned.uv_problem({"PATH": "/x"}, run)
    assert found.startswith(why) and bool(found) == bool(why)


def test_the_newest_is_asked_for_and_not_fetched():
    asked = []

    def run(argv, **kw):
        asked.append(argv)
        return subprocess.CompletedProcess(
            argv, 0, f"{COMMIT}\trefs/heads/develop\n".encode(), b"")
    assert base.remote_tip(run, Path("/"), "u", "develop",
                           fetch=False) == COMMIT
    assert len(asked) == 1


def test_this_pythons_version_is_asked_for():
    assert all(f"{sys.version_info[0]}.{sys.version_info[1]}" in argv
               for _what, argv, *_rest in installed()[3:])
