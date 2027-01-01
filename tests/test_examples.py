"""The sample team's skills are the packaged ones, byte for byte.

``examples/tigers`` shows what ``init`` gives a team, so its skills are
copies of the packaged ones. They have drifted before: someone changed a
packaged skill and forgot the copy.

A helper's order cannot make these copies: its push may change no
``.claude/`` file and no ``AGENTS.md``, at any depth (ADR 0015, rule 9).
So on an order's branch, ``helper/issue-<n>``, a copy that lags is a skip
and a warning that names it (pytest shows a skip's reason only with
``-rs``), and whoever lands the branch makes the copy. Everywhere
else, the landing's own run included, it is a failure.
"""
from __future__ import annotations

import os
import subprocess
import warnings
from pathlib import Path

import pytest

from tigerharness import team_text
from tigerharness.helpers.base import ORDER_BRANCH

REPO = Path(__file__).resolve().parents[1]
PACKAGED = "src/tigerharness/_bundled_skills"
COPIES = "examples/tigers/.claude/skills"


def _files(folder: str) -> dict[str, bytes]:
    """The bytes of each file under *folder*, by its path in there."""
    root = REPO / folder
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in root.rglob("*") if p.is_file()}


def _branch() -> str:
    """The branch under test: a pull request's, as GitHub names it (its
    checkout is on none), else the checkout's; "" on none."""
    named = os.environ.get("GITHUB_HEAD_REF", "")
    if named or not (REPO / ".git").exists():  # an unpacked archive
        return named
    return subprocess.run(["git", "branch", "--show-current"], cwd=REPO,
                          capture_output=True, text=True).stdout.strip()


def _lagging(problems: list[str]) -> None:
    """Fail for the copies in *problems*; on an order's branch, skip,
    and warn: pytest's usual output counts skips without their reason."""
    if not problems:
        return
    said = "\n".join(problems)
    if (os.environ.get("TIGERHARNESS_LANDING") != "1"
            and ORDER_BRANCH.fullmatch(f"refs/heads/{_branch()}")):
        said = f"an order's branch: whoever lands it does this\n{said}"
        warnings.warn(said, stacklevel=2)
        pytest.skip(said)
    pytest.fail(said, pytrace=False)


def test_the_sample_teams_bootstrap_is_what_init_writes():
    page = "examples/tigers/AGENTS.md"
    if (REPO / page).read_text("utf-8") != team_text._AGENTS_MD.format(
            team="tigers"):
        _lagging([f"{page} differs: write team_text._AGENTS_MD to it, for "
                  f"the team tigers"])


def test_the_sample_teams_pages_are_what_init_writes():
    for name, text in (("knowledge/README.md", team_text._KNOWLEDGE_README),
                       ("knowledge/team-lessons.md", team_text._TEAM_LESSONS)):
        page = REPO / "examples" / "tigers" / name
        assert page.read_text("utf-8") == text.format(team="tigers"), name


def test_the_sample_teams_skills_are_the_packaged_ones():
    packaged, copies = _files(PACKAGED), _files(COPIES)
    assert packaged, f"no skill files in {PACKAGED}"
    problems = []
    for name in sorted(packaged.keys() | copies.keys()):
        source, copy = f"{PACKAGED}/{name}", f"{COPIES}/{name}"
        if name not in copies:
            problems.append(f"{copy} is missing: copy {source} to {copy}")
        elif name not in packaged:
            problems.append(f"{copy} has no packaged original: delete it, "
                            f"or copy it to {source}")
        elif packaged[name] != copies[name]:
            problems.append(f"{copy} differs: copy {source} to {copy}")
    _lagging(problems)


@pytest.mark.parametrize("env, lags", [
    ({"GITHUB_HEAD_REF": "helper/issue-168"}, True),
    ({"GITHUB_HEAD_REF": "helper/issue-168-2"}, True),
    ({"GITHUB_HEAD_REF": "develop"}, False),
    ({"GITHUB_HEAD_REF": "helper/tidy-docs"}, False),
    ({"GITHUB_HEAD_REF": "helper/issue-168", "TIGERHARNESS_LANDING": "1"},
     False),
])
def test_a_copy_may_lag_on_an_orders_branch_only(
        monkeypatch, recwarn, env, lags):
    monkeypatch.delenv("TIGERHARNESS_LANDING", raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    _lagging([])
    with pytest.raises(pytest.skip.Exception if lags
                       else pytest.fail.Exception, match="copy a to b"):
        _lagging(["copy a to b"])
    # A skip's reason is hidden by default: the warning is what is read.
    assert ["copy a to b" in str(w.message) for w in recwarn] == [True] * lags


def test_the_branch_is_the_checkouts_own_without_githubs_word(
        monkeypatch, tmp_path):
    monkeypatch.delenv("GITHUB_HEAD_REF", raising=False)
    monkeypatch.setattr(f"{__name__}.REPO", tmp_path)
    assert _branch() == ""  # no repository
    subprocess.run(["git", "init", "-q", "-b", "helper/issue-7"],
                   cwd=tmp_path, check=True)
    assert _branch() == "helper/issue-7"
