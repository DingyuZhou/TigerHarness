"""The reader of the registry of shipped versions (tigerharness.shipped).

What the registry must hold is tests/test_skill_hash_guard.py's; here is
how it is read: what counts as a registered version, and what is an error
rather than "none registered" (which would stop every team's updates
without a word)."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from tigerharness import shipped

A, B = "a" * 64, "0123456789abcdef" * 4


def _put(root: Path, area: str, *names: str) -> Path:
    folder = root / area
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_text(name + "\n")
    return folder


def test_the_hashes_of_an_area(tmp_path: Path) -> None:
    _put(tmp_path, shipped.HARD_LIMITS, A, B)
    _put(tmp_path, shipped.skill("demo"), B)
    assert shipped.known(shipped.HARD_LIMITS, tmp_path) == {A, B}
    assert shipped.known("skills/demo", tmp_path) == {B}
    assert shipped.known(shipped.STOP_CHECK, tmp_path) == frozenset()
    assert shipped.known("skills/none", tmp_path) == frozenset()


def test_only_a_name_that_is_a_sha256_counts(tmp_path: Path) -> None:
    """Only the name: an install that keeps the files as links (a link
    farm) must not lose them all and stop every team's updates."""
    folder = _put(tmp_path, shipped.BOARD_WATCH, A, A.upper()[:-1] + "A",
                  "b" * 63, "c" * 65, "README")
    (folder / ("d" * 64)).mkdir()
    (folder / ("e" * 64)).symlink_to(folder / A)
    (folder / ("f" * 64)).symlink_to(tmp_path / "gone")
    assert shipped.known(shipped.BOARD_WATCH, tmp_path) == {
        A, "e" * 64, "f" * 64}


def test_a_missing_registry_is_a_broken_install(tmp_path: Path) -> None:
    with pytest.raises(shipped.RegistryMissing, match="Reinstall"):
        shipped.known(shipped.HARD_LIMITS, tmp_path / "gone")


@pytest.mark.parametrize("link", ["root", "skills", "area"])
def test_a_link_on_the_way_is_refused(tmp_path: Path, link: str) -> None:
    real = tmp_path / "real"
    _put(real, "skills/demo", A)
    root = tmp_path / "root"
    if link == "root":
        root.symlink_to(real)
    else:
        (root / "skills").mkdir(parents=True)
        if link == "skills":
            (root / "skills").rmdir()
            (root / "skills").symlink_to(real / "skills")
        else:
            (root / "skills" / "demo").symlink_to(real / "skills" / "demo")
    with pytest.raises(OSError):
        shipped.known("skills/demo", root)


def test_a_folder_that_cannot_be_listed_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _put(tmp_path, shipped.HARD_LIMITS, A)

    def scandir(path):
        raise PermissionError(13, "denied")
    monkeypatch.setattr(shipped.os, "scandir", scandir)
    with pytest.raises(PermissionError):
        shipped.known(shipped.HARD_LIMITS, tmp_path)


def test_a_folder_too_big_to_be_ours_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _put(tmp_path, shipped.HARD_LIMITS, A, B, "c" * 64)
    monkeypatch.setattr(shipped, "MAX_ENTRIES", 2)
    with pytest.raises(OSError, match="more than 2 entries"):
        shipped.known(shipped.HARD_LIMITS, tmp_path)
    monkeypatch.setattr(shipped, "MAX_ENTRIES", 3)
    assert len(shipped.known(shipped.HARD_LIMITS, tmp_path)) == 3


@pytest.mark.parametrize("area", ["", "skills/", "../x", "skills/../x", "./x"])
def test_an_area_is_a_plain_path_inside(tmp_path: Path, area: str) -> None:
    _put(tmp_path, "x", A)
    with pytest.raises(ValueError, match="not an area"):
        shipped.known(area, tmp_path)


def test_no_folder_is_left_open(tmp_path: Path) -> None:
    _put(tmp_path, "skills/demo", A)
    before = len(os.listdir("/proc/self/fd"))
    for area in ("skills/demo", "skills/none", "none"):
        shipped.known(area, tmp_path)
    with pytest.raises(ValueError):
        shipped.known("skills/..", tmp_path)
    assert len(os.listdir("/proc/self/fd")) == before


def test_the_package_reads_its_own_registry() -> None:
    assert shipped.ROOT == Path(shipped.__file__).with_name("_shipped")
    assert shipped.known(shipped.HARD_LIMITS)
    assert shipped.is_hash(A) and not shipped.is_hash(A.upper())
