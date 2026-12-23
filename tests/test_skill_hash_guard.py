"""The registry of shipped versions (:mod:`tigerharness.shipped`).

``init --refresh`` updates a team's copy of a skill, a hook or
``OPERATING.md`` only when its hash is registered, and ``guard check``
takes a team guard as shipped only then. A version teams were given that
is not registered leaves every team holding it on that version for good,
without a word (the 2026-06-13 journal-new-on-Shohoku incident).

Nobody registers by hand: the team's landing (``develop.py land`` and
``sync``) adds the hash of each version it puts live, and refuses any
other change to the registry. These tests check what that promises:

- every version teams hold now is registered (on a branch: the newest
  ``develop`` commit it contains; on ``develop`` itself: its own files);
- no registered version is ever dropped;
- the registry has the shape the reader and the landing expect;
- at a landing (``TIGERHARNESS_LANDING=1``, set by ``develop.py``), every
  version it is about to put live is registered: the landing's own step,
  checked by code of its own.

Where git has no history (a shallow CI clone) the first two have nothing
to say, so what counts is the run in a full clone, before the change
lands.
"""
from __future__ import annotations

import ast
import os
import subprocess
from pathlib import Path

import pytest

import tigerharness.init as _init
from tigerharness import shipped

REPO = Path(__file__).resolve().parents[1]
SRC = "src/tigerharness"
SKILLS = f"{SRC}/_bundled_skills"
TEMPLATE = f"{SRC}/journal/operating_template.py"
REGISTRY = f"{SRC}/_shipped"

#: Each shipped file that is not a skill, and its area.
FIXED = {
    f"{SRC}/hard_limits.py": shipped.HARD_LIMITS,
    f"{SRC}/board_watch.py": shipped.BOARD_WATCH,
    f"{SRC}/stop_check.py": shipped.STOP_CHECK,
    TEMPLATE: shipped.OPERATING_MD,
}


def _area(path: str) -> str:
    """The registry area of the shipped file at *path*."""
    if path in FIXED:
        return FIXED[path]
    name = path.removeprefix(f"{SKILLS}/").removesuffix("/SKILL.md")
    return shipped.skill(name)


def _bundled() -> set[str]:
    """The names of the skills the package ships."""
    return {p.parent.name
            for p in _init._bundled_skills_dir().glob("*/SKILL.md")}


def _git(repo: Path, *args: str) -> str | None:
    """What git prints, or None when it fails (or is not installed)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        proc = subprocess.run(["git", "-C", str(repo), *args], env=env,
                              capture_output=True, encoding="utf-8")
    except OSError:
        return None
    return proc.stdout if proc.returncode == 0 else None


def _known(root: Path | None = None) -> dict[str, frozenset[str]]:
    """Each file a refresh updates (bundled, retired, or the hooks and the
    template) -> the hashes registered for it, as the package reads them."""
    paths = {f"{SKILLS}/{name}/SKILL.md"
             for name in [*_bundled(), *_init._RETIRED_SKILLS]}
    return {path: shipped.known(_area(path), root)
            for path in sorted(paths | set(FIXED))}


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
    """The newest commit of develop's first-parent line that HEAD holds:
    the version teams hold, which HEAD started from. Usually that is the
    fork point; for a branch built on another branch's tip after that one
    landed, the fork point is that tip, whose versions never went live, so
    the walk goes down its first parents to develop's line. With main in a
    clone that has no develop; None when git cannot tell."""
    for branch in ("develop", "origin/develop", "main", "origin/main"):
        base = _git(repo, "merge-base", "HEAD", branch)
        if not base:
            continue
        line = set((_git(repo, "rev-list", "--first-parent", branch)
                    or "").split())
        for commit in (_git(repo, "rev-list", "--first-parent", base.strip())
                       or "").split():
            if commit in line:
                return commit
    return None


def _unregistered(repo: Path, base: str,
                  known: dict[str, frozenset[str]]) -> list[str]:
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
        if old not in known.get(path, frozenset()):
            found.append(f"{REGISTRY}/{_area(path)}/{old}")
    return found


def _to_add(found: list[str]) -> str:
    return (
        "\n".join(found) + "\n"
        "Each is a version of a shipped file that teams hold or are about "
        "to hold, and it is not registered, so teams holding it would never "
        "be updated again. The landing (develop.py) registers what it puts "
        "live; you see this when a change reached develop or main another "
        "way. Add each file named above, with its name as its one line, in "
        "the same branch. A skill no longer bundled whose files are there "
        "already: name it in init._RETIRED_SKILLS."
    )


def _dropped(repo: Path, base: str) -> list[str]:
    """The registry's files at *base* that *repo*'s working tree lacks."""
    listed = _git(repo, "ls-tree", "-r", "--name-only", base, "--",
                  REGISTRY)
    here = {str(p.relative_to(repo))
            for p in (repo / REGISTRY).rglob("*") if p.is_file()}
    return sorted(set((listed or "").splitlines()) - here)


class TestTheOldHashIsRegistered:
    def test_every_copy_teams_hold_now_is_known(self):
        base = _develop(REPO)
        if base is None:
            pytest.skip("no git history to compare with (a shallow clone?)")
        forgotten = _unregistered(REPO, base, _known())
        assert not forgotten, _to_add(forgotten)

    def test_no_registered_version_is_dropped(self):
        """A registered version taken out leaves the teams that hold it on
        it for good: the registry only grows (an undo of a landing aside,
        which develop.py makes on develop itself)."""
        base = _develop(REPO)
        if base is None:
            pytest.skip("no git history to compare with (a shallow clone?)")
        assert _dropped(REPO, base) == [], (
            "registered versions were removed; put them back")

    def test_the_check_covers_every_file_a_refresh_updates(self):
        """A file that moves, or a new kind of file, must not drop out of
        the check unnoticed: each hook init installs is one FIXED names."""
        assert [p for p in FIXED if not (REPO / p).is_file()] == []
        hooks = {Path(_init.__file__).with_name(f"{module}.py")
                 for module in ("hard_limits", "board_watch", "stop_check")}
        assert {REPO / p for p in FIXED if p != TEMPLATE} == hooks
        installs = [name for name in vars(_init)
                    if name.startswith("install_") and name.endswith("_hook")]
        assert len(installs) == len(hooks)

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
            self.SKILL: frozenset(_init._sha256_text(t) for t in texts)})

    def _v1(self) -> str:
        return f"{REGISTRY}/skills/demo/{_init._sha256_text('v1' + chr(10))}"

    def _v1_forgotten(self, repo: Path) -> None:
        assert self._check(repo, "v2\n") == [self._v1()]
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

    def test_a_branch_on_a_landed_tip_asks_for_what_develop_held(self, repo):
        """Built on work/x's tip after work/x landed: the fork point is that
        tip, whose version (x) never went live by itself. What teams held is
        develop's before the landing (v1)."""
        _git(repo, "switch", "-qc", "work/x")
        self._commit(repo, self.SKILL, "x\n")
        _git(repo, "switch", "-q", "develop")
        self._commit(repo, f"{SRC}/other.py", "o\n")
        assert self._as_me(repo, "merge", "-q", "--no-ff", "-m", "land",
                           "work/x") is not None
        _git(repo, "switch", "-qc", "work/y", "work/x")
        self._commit(repo, self.SKILL, "y\n")
        assert self._check(repo, "v1\n") == []
        assert self._check(repo, "x\n") == [self._v1()]

    def test_an_undone_change_is_not_in_the_way(self, repo):
        """Taking a landed change out takes its registrations out too, so
        the undone version is no longer known. Asking for it here would
        stop all other work from landing until somebody added it."""
        self._commit(repo, self.SKILL, "v2\n")
        self._commit(repo, self.SKILL, "v1\n")
        assert self._check(repo, "v1\n") == []

    def test_a_removed_skill_needs_its_hash_kept(self, repo):
        base = _develop(repo)
        assert _unregistered(repo, base, {}) == [self._v1()]

    def test_a_new_file_has_no_old_version(self, repo):
        base = _develop(repo)
        assert _unregistered(repo, base, {
            self.SKILL: frozenset({_init._sha256_text("v1\n")}),
            f"{SRC}/hard_limits.py": frozenset({"of-the-new-one"})}) == []

    def test_the_template_is_its_string_not_its_module(self, repo):
        self._commit(repo, TEMPLATE, '"""Doc."""\nOPERATING_MD = """\\\nhi\n"""\n')
        base = _develop(repo)
        known = {self.SKILL: frozenset({_init._sha256_text("v1\n")})}
        hi = _init._sha256_text("hi\n")
        assert _unregistered(
            repo, base, {**known, TEMPLATE: frozenset({hi})}) == []
        assert _unregistered(repo, base, {**known, TEMPLATE: frozenset()}) == [
            f"{REGISTRY}/{shipped.OPERATING_MD}/{hi}"]

    def test_no_history_means_no_answer(self, tmp_path: Path):
        assert _develop(tmp_path) is None

    def test_a_dropped_version_shows(self, repo):
        entry = f"{REGISTRY}/hard-limits/{'a' * 64}"
        self._commit(repo, entry, "a" * 64 + "\n")
        _git(repo, "switch", "-qc", "work/x")
        assert _dropped(repo, _develop(repo)) == []
        assert _git(repo, "rm", "-q", entry) is not None
        assert _dropped(repo, _develop(repo)) == [entry]


class TestTheRegistryHasItsShape:
    """What the reader and the landing (develop.py) both rely on."""

    def _entries(self) -> list[Path]:
        return sorted((REPO / REGISTRY).rglob("*"))

    def test_every_entry_is_a_hash_file_in_an_area(self):
        bundled = _bundled()
        areas = {*FIXED.values(),
                 *(shipped.skill(n) for n in bundled | _init._RETIRED_SKILLS)}
        bad = []
        for entry in self._entries():
            rel = entry.relative_to(REPO / REGISTRY)
            if entry.is_symlink():
                bad.append(f"{rel}: a link")
            elif entry.is_dir():
                if str(rel) not in areas and str(rel) != "skills":
                    bad.append(f"{rel}: not an area")
            elif str(rel.parent) not in areas or not shipped.is_hash(rel.name):
                bad.append(f"{rel}: not <area>/<sha256>")
            else:
                lines = entry.read_text(encoding="utf-8").splitlines()
                if lines[:1] != [rel.name] or any(
                        not line.startswith("#") for line in lines[1:]):
                    bad.append(f"{rel}: line 1 is not its name, or a later "
                               f"line is not a # comment")
        assert bad == [], (
            "Each file in the registry is <area>/<sha256>, its first line the "
            "hash again, any other line a # comment. A skill area belongs to "
            "a bundled skill or one named in init._RETIRED_SKILLS:\n"
            + "\n".join(bad))

    def test_a_retired_skill_keeps_its_versions(self):
        """Retiring deletes the teams' unedited copies: only the ones whose
        hash is registered."""
        for name in _init._RETIRED_SKILLS:
            assert shipped.known(shipped.skill(name)), name
            assert name not in _bundled()

    def test_the_template_is_read_as_python_binds_it(self):
        """The landing (develop.py) and these checks read the template's
        string from its source: the first ``OPERATING_MD = "..."``. Teams
        get what Python binds. If the two differ, the version teams get is
        never registered (Sakuragi, attack 1: a second binding)."""
        from tigerharness.journal.operating_template import OPERATING_MD
        source = (REPO / TEMPLATE).read_text(encoding="utf-8")
        assert _shipped_text(TEMPLATE, source) == OPERATING_MD, (
            "bind OPERATING_MD once, to one string literal")

    def test_the_reader_reads_this_registry(self):
        assert shipped.ROOT == REPO / REGISTRY
        for path, hashes in _known().items():
            assert hashes, f"{path} has no registered version"


class TestAtALanding:
    """develop.py sets TIGERHARNESS_LANDING=1 for the suite it runs on the
    merge it is about to push, after it registered that merge's versions."""

    def test_what_goes_live_is_registered(self):
        if os.environ.get("TIGERHARNESS_LANDING") != "1":
            pytest.skip("only at a landing (develop.py sets "
                        "TIGERHARNESS_LANDING=1)")
        missing = _not_registered_now(REPO, _known())
        assert missing == [], _to_add(missing)

    def test_the_check_sees_an_unregistered_version(self, tmp_path: Path):
        (tmp_path / f"{SKILLS}/demo").mkdir(parents=True)
        (tmp_path / f"{SKILLS}/demo/SKILL.md").write_text("v1\n")
        v1 = _init._sha256_text("v1\n")
        demo = f"{SKILLS}/demo/SKILL.md"
        assert _not_registered_now(tmp_path, {demo: frozenset()}) == [
            f"{REGISTRY}/skills/demo/{v1}"]
        assert _not_registered_now(tmp_path, {demo: frozenset({v1})}) == []


def _not_registered_now(repo: Path, known: dict[str, frozenset[str]]
                        ) -> list[str]:
    """The shipped files in *repo*'s working tree whose version is not
    registered."""
    paths = {str(p.relative_to(repo))
             for p in (repo / SKILLS).glob("*/SKILL.md")}
    found = []
    for path in sorted(paths | {p for p in FIXED if (repo / p).is_file()}):
        text = (repo / path).read_text(encoding="utf-8")
        now = _init._sha256_text(_shipped_text(path, text))
        if now not in known.get(path, frozenset()):
            found.append(f"{REGISTRY}/{_area(path)}/{now}")
    return found
