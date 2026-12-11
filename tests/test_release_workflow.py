"""The release and CI workflows (security review, 2026-12-11).

A ``v*`` tag pushed to GitHub publishes tigerharness to PyPI, and every
user runs what was published. These tests hold the workflow files to what
CONTRIBUTING.md's "Releasing" says: the token is read-only by default,
every action is pinned to a full commit SHA, and the publish job waits in
the ``pypi`` environment and refuses a tag that is not on ``main``. The
on-main step is run for real, in throwaway repos laid out the way
``actions/checkout`` leaves them.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

_WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
_ON_MAIN = "Refuse a tag that is not on main"


def _load(name: str) -> tuple[dict, str]:
    text = (_WORKFLOWS / name).read_text(encoding="utf-8")
    return yaml.safe_load(text), text


def _steps(workflow: dict) -> list[dict]:
    return [step for job in workflow["jobs"].values() for step in job["steps"]]


@pytest.mark.parametrize("name", ["ci.yml", "release.yml"])
def test_token_is_read_only_and_actions_are_pinned(name: str) -> None:
    workflow, text = _load(name)
    assert workflow["permissions"] == {"contents": "read"}
    uses = [step["uses"] for step in _steps(workflow) if "uses" in step]
    assert uses
    for ref in uses:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", ref), ref
        # ... and the version that commit is, in a comment on its line
        assert re.search(re.escape(ref) + r" # v\d+\.\d+\.\d+$", text, re.M), ref


def test_publish_job_waits_for_approval_and_checks_main_first() -> None:
    workflow, _ = _load("release.yml")
    job = workflow["jobs"]["publish"]
    assert job["environment"] == "pypi"
    assert job["permissions"] == {"id-token": "write"}
    steps = job["steps"]
    assert steps[0]["uses"].startswith("actions/checkout@")
    assert steps[0]["with"]["fetch-depth"] == 0  # main must be fetched
    # The check runs before any build code (setup-uv, the build backend).
    assert steps[1]["name"] == _ON_MAIN
    assert [s.get("name") for s in steps[2:]] == [
        "Install uv", "Build sdist and wheel", "Publish to PyPI"]


def test_checkout_keeps_no_token_and_the_release_has_no_cache() -> None:
    """The publish job leaves no credential in .git/config for the build
    to read, and restores no cache another run could have written."""
    steps = _load("release.yml")[0]["jobs"]["publish"]["steps"]
    assert steps[0]["with"]["persist-credentials"] is False
    setup_uv = next(s for s in steps if s.get("name") == "Install uv")
    assert setup_uv["with"]["enable-cache"] is False


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repo as ``actions/checkout`` leaves it with ``fetch-depth: 0``:
    every branch under ``refs/remotes/origin/``, and the tags. ``v1.0.0``
    is on main, ``v1.0.1`` only on develop."""
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name, raising=False)
    for name, value in {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
                        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x.invalid",
                        "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@x.invalid"}.items():
        monkeypatch.setenv(name, value)
    origin, work = tmp_path / "origin", tmp_path / "work"
    for args in (["init", "-q", "-b", "main", str(origin)],
                 ["-C", str(origin), "commit", "-q", "--allow-empty", "-m", "a"],
                 ["-C", str(origin), "tag", "-a", "v1.0.0", "-m", "on main"],
                 ["-C", str(origin), "checkout", "-q", "-b", "develop"],
                 ["-C", str(origin), "commit", "-q", "--allow-empty", "-m", "b"],
                 ["-C", str(origin), "tag", "-a", "v1.0.1", "-m", "off main"],
                 ["clone", "-q", "--no-checkout", str(origin), str(work)]):
        subprocess.run(["git", *args], check=True, capture_output=True)
    return work


def _run_on_main_step(work: Path, tag: str) -> subprocess.CompletedProcess:
    workflow, _ = _load("release.yml")
    script = next(s["run"] for s in _steps(workflow) if s.get("name") == _ON_MAIN)
    subprocess.run(["git", "-C", str(work), "checkout", "-q", "--detach",
                    f"refs/tags/{tag}"], check=True, capture_output=True)
    # GitHub runs a `run:` step as `bash -e` with GITHUB_REF_NAME set.
    return subprocess.run(["bash", "--noprofile", "--norc", "-e", "-c", script],
                          cwd=work, env={**os.environ, "GITHUB_REF_NAME": tag},
                          capture_output=True, text=True)


def test_a_tag_on_main_is_published(checkout: Path) -> None:
    run = _run_on_main_step(checkout, "v1.0.0")
    assert run.returncode == 0, run.stdout + run.stderr
    assert "Tag v1.0.0 (" in run.stdout and ") is on main." in run.stdout


def test_a_tag_off_main_is_refused(checkout: Path) -> None:
    run = _run_on_main_step(checkout, "v1.0.1")
    assert run.returncode == 1
    assert "::error::Not published: tag v1.0.1 points at" in run.stdout
    assert "which is not on main" in run.stdout


def test_no_fetched_main_is_refused_and_says_so(checkout: Path) -> None:
    subprocess.run(["git", "-C", str(checkout), "update-ref", "-d",
                    "refs/remotes/origin/main"], check=True)
    run = _run_on_main_step(checkout, "v1.0.0")
    assert run.returncode == 1
    assert "origin/main was not fetched, so tag v1.0.0 could not be checked" in run.stdout
