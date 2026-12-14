"""CI guard so the bundled-skill refresh manifest never rots again.

Background: `tigerharness init --refresh-skills` only auto-updates an
on-disk skill whose hash is registered in ``init._PRIOR_SKILL_HASHES``.
When a bundled SKILL.md is edited and its OLD hash is NOT appended there,
existing teams silently stay on the stale skill (the 2026-06-13
journal-new-on-Shohoku incident). This guard makes that omission a CI
failure: ``init._CURRENT_SKILL_HASHES`` is a committed manifest of each
skill's current hash, and the test below fails if a bundled SKILL.md no
longer matches it — telling the author to (i) move the old manifest hash
into ``_PRIOR_SKILL_HASHES`` and (ii) roll the manifest.

An author can still do (ii) and forget (i). ``TestTheOldHashIsRegistered``
catches that by asking git for the files as they are on ``develop``, the
version teams hold; it covers the hooks and OPERATING.md too. Where git
has no such history (a shallow CI clone) it has nothing to say, so what
counts is the run in a full clone, before the change lands.
"""
from __future__ import annotations

import ast
import os
import subprocess
from pathlib import Path

import pytest

import tigerharness.init as _init
from tigerharness.init import (
    _CURRENT_SKILL_HASHES,
    _PRIOR_SKILL_HASHES,
    bundled_skill_hashes,
)
from tigerharness.journal import scaffold


class TestManifestTracksCurrentBundle:
    def test_manifest_matches_current_bundle(self):
        """The core guard: every bundled SKILL.md hashes to its manifest
        entry. If this fails, a skill was edited without rolling the
        manifest."""
        current = bundled_skill_hashes()
        for name, cur_hash in current.items():
            assert name in _CURRENT_SKILL_HASHES, (
                f"bundled skill {name!r} has no _CURRENT_SKILL_HASHES entry. "
                f"Add it (and move any prior hash into _PRIOR_SKILL_HASHES)."
            )
            assert cur_hash == _CURRENT_SKILL_HASHES[name], (
                f"bundled skill {name!r} changed: its SKILL.md now hashes to "
                f"{cur_hash} but the manifest says {_CURRENT_SKILL_HASHES[name]}. "
                f"Fix in init.py: (i) append the OLD hash "
                f"{_CURRENT_SKILL_HASHES[name]!r} into _PRIOR_SKILL_HASHES[{name!r}] "
                f"so existing teams auto-refresh, and (ii) set "
                f"_CURRENT_SKILL_HASHES[{name!r}] = {cur_hash!r}."
            )

    def test_manifest_covers_exactly_the_bundled_skills(self):
        """No skill is missing from the manifest and the manifest names no
        skill that no longer exists (so adding/removing a bundled skill
        forces a manifest update too)."""
        assert set(bundled_skill_hashes()) == set(_CURRENT_SKILL_HASHES)

    def test_manifest_current_is_never_listed_as_a_prior(self):
        """A skill's CURRENT hash must not appear in its own prior set --
        that would be the 'appended the NEW hash instead of the OLD one'
        slip, which stops propagation."""
        for name, cur_hash in _CURRENT_SKILL_HASHES.items():
            assert cur_hash not in _PRIOR_SKILL_HASHES.get(name, set()), (
                f"{name}: current manifest hash is also in _PRIOR_SKILL_HASHES "
                f"-- you appended the NEW hash instead of the OLD one."
            )


class TestNamedPriorFixturesRegistered:
    """The two concrete gaps the task fixes (used as acceptance fixtures)."""

    def test_journal_new_pre_defer_hash_registered(self):
        # The exact pre-defer copy refresh skipped on Shohoku.
        assert (
            "df0105db8bbfa6adfdf1ad27494712ae480e1c23fa1abc10b6d6e44404c52816"
            in _PRIOR_SKILL_HASHES["journal-new"]
        )

    def test_tigerharness_basics_has_a_prior_key(self):
        # There was no key for this skill before; it must exist now and
        # cover the pre-unit-name-change ship.
        assert "tigerharness-basics" in _PRIOR_SKILL_HASHES
        assert (
            "203ba77acfbc23ba3608b856a65a6c06d2731b8cd01da5f3169b4fcc90252ea9"
            in _PRIOR_SKILL_HASHES["tigerharness-basics"]
        )


class TestGuardDetectsUnrecordedChange:
    """Prove the guard FAILS on a simulated unrecorded skill change and
    PASSES on the current tree -- the brief's acceptance for the guard."""

    def _fake_skill(self, root: Path, name: str, body: str) -> None:
        d = root / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(body, encoding="utf-8")

    def test_unrecorded_change_is_flagged(self, tmp_path: Path):
        # A simulated bundle + its committed manifest, in sync.
        self._fake_skill(tmp_path, "demo", "v1\n")
        manifest = bundled_skill_hashes(tmp_path)
        assert bundled_skill_hashes(tmp_path) == manifest  # passes when in sync

        # Now edit the skill WITHOUT updating the manifest: the guard's
        # comparison must report the mismatch (i.e., the real guard would
        # fail CI).
        (tmp_path / "demo" / "SKILL.md").write_text("v2\n", encoding="utf-8")
        after = bundled_skill_hashes(tmp_path)
        assert after != manifest
        assert after["demo"] != manifest["demo"]

    def test_current_tree_passes_the_guard(self):
        # Sanity: against the real bundle, current == manifest (no drift).
        assert bundled_skill_hashes() == _CURRENT_SKILL_HASHES


class TestBundledSkillHashesHelper:
    def test_missing_dir_returns_empty(self, tmp_path: Path):
        assert bundled_skill_hashes(tmp_path / "nope") == {}

    def test_skill_dir_without_skill_md_is_skipped(self, tmp_path: Path):
        (tmp_path / "has").mkdir()
        (tmp_path / "has" / "SKILL.md").write_text("x\n", encoding="utf-8")
        (tmp_path / "empty").mkdir()  # no SKILL.md -> skipped
        out = bundled_skill_hashes(tmp_path)
        assert set(out) == {"has"}

    def test_default_dir_is_the_package_bundle(self):
        # No arg -> reads the package _bundled_skills (same as init uses).
        assert set(bundled_skill_hashes()) == {
            d.name
            for d in (_init._bundled_skills_dir()).iterdir()
            if (d / "SKILL.md").is_file()
        }


REPO = Path(__file__).resolve().parents[1]
SRC = "src/tigerharness"
SKILLS = f"{SRC}/_bundled_skills"
TEMPLATE = f"{SRC}/journal/operating_template.py"


def _git(repo: Path, *args: str) -> str | None:
    """What git prints, or None when it fails (or is not installed)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        proc = subprocess.run(["git", "-C", str(repo), *args], env=env,
                              capture_output=True, encoding="utf-8")
    except OSError:
        return None
    return proc.stdout if proc.returncode == 0 else None


def _known() -> dict[str, set[str]]:
    """Each file a refresh updates -> the hashes of the copies it knows."""
    known = {f"{SKILLS}/{name}/SKILL.md": set(hashes)
             for name, hashes in _init._RETIRED_SKILLS.items()}
    for name, current in _CURRENT_SKILL_HASHES.items():
        known[f"{SKILLS}/{name}/SKILL.md"] = {
            current, *_PRIOR_SKILL_HASHES.get(name, ())}
    known[f"{SRC}/hard_limits.py"] = {
        _init._CURRENT_HARD_LIMITS_HASH, *_init._PRIOR_HARD_LIMITS_HASHES}
    known[f"{SRC}/board_watch.py"] = {
        _init._CURRENT_BOARD_WATCH_HASH, *_init._PRIOR_BOARD_WATCH_HASHES}
    known[f"{SRC}/stop_check.py"] = {
        _init._CURRENT_STOP_CHECK_HASH, *_init._PRIOR_STOP_CHECK_HASHES}
    known[TEMPLATE] = {
        scaffold._CURRENT_OPERATING_HASH, *scaffold._PRIOR_OPERATING_HASHES}
    return known


def _shipped_text(path: str, source: str) -> str:
    """What a team holds of *path*: the file, or, for the template module,
    the OPERATING_MD string in it."""
    if path != TEMPLATE:
        return source
    for node in ast.parse(source).body:
        if (isinstance(node, ast.Assign)
                and [getattr(t, "id", "") for t in node.targets]
                == ["OPERATING_MD"]):
            return ast.literal_eval(node.value)
    raise AssertionError(f"no OPERATING_MD string in {path}")


def _develop(repo: Path) -> str | None:
    """The develop commit the work in *repo* started from, whose files
    teams hold: the fork point with develop, or with main in a clone that
    has no develop. None when git cannot tell."""
    for branch in ("develop", "origin/develop", "main", "origin/main"):
        base = _git(repo, "merge-base", "HEAD", branch)
        if base:
            return base.strip()
    return None


def _unregistered(repo: Path, base: str,
                  known: dict[str, set[str]]) -> list[str]:
    """The files whose version at *base* is not among the known hashes: a
    team's unedited copy of it would read as hand-edited."""
    bundled = (_git(repo, "ls-tree", "-r", "--name-only", base, "--", SKILLS)
               or "").splitlines()
    paths = {p for p in bundled if p.endswith("/SKILL.md")} | set(known)
    found = []
    for path in sorted(paths):
        source = _git(repo, "show", f"{base}:{path}")
        if source is None:
            continue  # it is new: no team has it yet
        old = _init._sha256_text(_shipped_text(path, source))
        if old not in known.get(path, set()):
            found.append(f"{path}: {old}")
    return found


class TestTheOldHashIsRegistered:
    def test_every_copy_teams_hold_now_is_known(self):
        base = _develop(REPO)
        if base is None:
            pytest.skip("no git history to compare with (a shallow clone?)")
        forgotten = _unregistered(REPO, base, _known())
        assert not forgotten, (
            "these files ship to teams and changed, and the hash of the old "
            "version is not registered, so teams would stop getting updates "
            "of them:\n" + "\n".join(forgotten) + "\n"
            "Add each hash to _PRIOR_SKILL_HASHES, "
            "_PRIOR_HARD_LIMITS_HASHES, _PRIOR_BOARD_WATCH_HASHES or "
            "_PRIOR_STOP_CHECK_HASHES in init.py (_RETIRED_SKILLS for a "
            "skill that no longer ships), or _PRIOR_OPERATING_HASHES in "
            "journal/scaffold.py. Keep the hashes already there."
        )

    def test_the_check_covers_every_file_a_refresh_updates(self):
        """A file that moves, or a new kind of file, must not drop out of
        the check unnoticed."""
        files = {p for p in _known() if not p.startswith(SKILLS)}
        shipping = files | {f"{SKILLS}/{name}/SKILL.md"
                            for name in _CURRENT_SKILL_HASHES}
        assert [p for p in shipping if not (REPO / p).is_file()] == []
        registries = {name for module in (_init, scaffold)
                      for name in vars(module) if name.startswith("_PRIOR_")}
        # One registry for all the skills, and one for each other file.
        assert len(files) == len(registries - {"_PRIOR_SKILL_HASHES"})

    # The check itself, on a small repository of its own.

    SKILL = f"{SKILLS}/demo/SKILL.md"

    @pytest.fixture
    def repo(self, tmp_path: Path) -> Path:
        if _git(tmp_path, "init", "-q", "-b", "develop") is None:
            pytest.skip("git is not installed")  # pragma: no cover
        self._commit(tmp_path, self.SKILL, "v1\n")
        return tmp_path

    def _commit(self, repo: Path, path: str, text: str) -> None:
        file = repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
        assert _git(repo, "add", path) is not None
        assert self._as_me(repo, "commit", "-qm", text) is not None

    def _as_me(self, repo: Path, *args: str) -> str | None:
        """Run git with none of this machine's signing or hooks."""
        return _git(repo, "-c", "user.name=t", "-c", "user.email=t@t",
                    "-c", "commit.gpgsign=false",
                    "-c", "core.hooksPath=/dev/null", *args)

    def _check(self, repo: Path, *texts: str) -> list[str]:
        base = _develop(repo)
        assert base
        return _unregistered(repo, base, {
            self.SKILL: {_init._sha256_text(t) for t in texts}})

    def _v1_forgotten(self, repo: Path) -> None:
        forgotten = [f"{self.SKILL}: {_init._sha256_text('v1' + chr(10))}"]
        assert self._check(repo, "v2\n") == forgotten
        assert self._check(repo, "v1\n", "v2\n") == []

    def test_a_forgotten_hash_shows_before_the_change_is_committed(self, repo):
        self._v1_forgotten(repo)

    def test_a_forgotten_hash_shows_on_the_branch(self, repo):
        _git(repo, "switch", "-qc", "work/x")
        self._commit(repo, self.SKILL, "never landed\n")
        self._commit(repo, self.SKILL, "v2\n")
        self._v1_forgotten(repo)

    def test_a_forgotten_hash_shows_on_the_merge_about_to_land(self, repo):
        """As develop.py does it: a detached merge, develop not yet moved."""
        _git(repo, "switch", "-qc", "work/x")
        self._commit(repo, self.SKILL, "v2\n")
        _git(repo, "switch", "-q", "--detach", "develop")
        assert self._as_me(repo, "merge", "-q", "--no-ff", "-m", "land",
                           "work/x") is not None
        self._v1_forgotten(repo)

    def test_an_undone_change_is_not_in_the_way(self, repo):
        """Taking a landed change out takes its registrations out too, so
        the undone version is no longer known. Asking for it here would
        stop all other work from landing until somebody added it."""
        self._commit(repo, self.SKILL, "v2\n")
        self._commit(repo, self.SKILL, "v1\n")
        assert self._check(repo, "v1\n") == []

    def test_a_removed_skill_needs_its_hash_kept(self, repo):
        base = _develop(repo)
        assert _unregistered(repo, base, {}) == [
            f"{self.SKILL}: {_init._sha256_text('v1' + chr(10))}"]

    def test_a_new_file_has_no_old_version(self, repo):
        base = _develop(repo)
        assert _unregistered(repo, base, {
            self.SKILL: {_init._sha256_text("v1\n")},
            f"{SRC}/new.py": {"of-the-new-one"}}) == []

    def test_the_template_is_its_string_not_its_module(self, repo):
        self._commit(repo, TEMPLATE, '"""Doc."""\nOPERATING_MD = """\\\nhi\n"""\n')
        base = _develop(repo)
        known = {self.SKILL: {_init._sha256_text("v1\n")}}
        assert _unregistered(
            repo, base, {**known, TEMPLATE: {_init._sha256_text("hi\n")}}) == []
        assert _unregistered(repo, base, {**known, TEMPLATE: set()}) == [
            f"{TEMPLATE}: {_init._sha256_text('hi' + chr(10))}"]

    def test_no_history_means_no_answer(self, tmp_path: Path):
        assert _develop(tmp_path) is None
