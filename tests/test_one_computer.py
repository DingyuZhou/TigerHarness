"""Every run of the suite sees the same computer (:mod:`tests.one_computer`)."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests import one_computer


def test_only_the_listed_programs_are_found() -> None:
    """Each folder on PATH is the suite's own: none of this computer's."""
    stand_ins, python, programs = os.environ["PATH"].split(os.pathsep)
    assert os.listdir(stand_ins) == ["codex"]
    assert python == os.path.dirname(sys.executable)
    assert set(os.listdir(programs)) <= set(one_computer.PROGRAMS)
    assert shutil.which("git") == f"{programs}/git"
    assert shutil.which("claude") is None


def test_the_home_and_the_shell_are_the_suites_own() -> None:
    assert Path.home().parent.name.startswith("tigerharness-tests-")
    seen = subprocess.run(["env"], capture_output=True, text=True,
                          check=True).stdout
    assert "\nTZ=UTC\n" in f"\n{seen}"
    assert not {"XDG_CONFIG_HOME", "SHELL", "EDITOR", "LC_ALL"} & {
        line.partition("=")[0] for line in seen.splitlines()}


def test_every_folder_is_listed_backwards(tmp_path: Path) -> None:
    for name in ("b", "c", "a"):
        (tmp_path / name).touch()
    assert os.listdir(tmp_path) == ["c", "b", "a"]
    assert [p.name for p in tmp_path.iterdir()] == ["c", "b", "a"]
    assert next(os.walk(tmp_path))[2] == ["c", "b", "a"]
    with os.scandir(tmp_path) as entries:
        assert next(entries).name == "c"
    assert next(entries, None) is None  # closed, as the real one is
    with pytest.raises(FileNotFoundError):
        os.scandir(tmp_path / "gone")


def test_plain_start_drops_what_the_shell_brings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """A program and a variable of this computer alone are gone; uv's
    folders are found from the home the run came with."""
    mine = tmp_path / "bin"
    mine.mkdir()
    for name in ("only-mine", "git"):
        (mine / name).write_text("#!/bin/sh\n")
        (mine / name).chmod(0o755)
    monkeypatch.setattr(os, "environ", {
        "PATH": str(mine), "HOME": str(tmp_path), "ONLY_MINE": "1", "CI": "1",
        "GITHUB_ACTIONS": "true", "GITHUB_HEAD_REF": "helper/issue-1",
        "PYTEST_ADDOPTS": "-x", "TIGERHARNESS_LANDING": "1"})
    top = one_computer.plain_start()
    try:
        assert os.environ == {
            "PATH": f"{os.path.dirname(sys.executable)}:{top}/bin",
            "HOME": f"{top}/home", "LANG": "C.UTF-8", "TZ": "UTC",
            "GITHUB_HEAD_REF": "helper/issue-1",
            "PYTEST_ADDOPTS": "-x", "TIGERHARNESS_LANDING": "1",
            "UV_CACHE_DIR": f"{tmp_path}/.cache/uv",
            "UV_PYTHON_INSTALL_DIR": f"{tmp_path}/.local/share/uv/python"}
        assert os.readlink(top / "bin" / "git") == str(mine / "git")
        assert os.listdir(top / "bin") == ["git"]
    finally:
        shutil.rmtree(top)
