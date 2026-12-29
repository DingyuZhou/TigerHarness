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
import warnings
from pathlib import Path

import pytest

import tigerharness.init as _init
from tigerharness import shipped
from tigerharness.vendors.claude import setup as claude_setup

REPO = Path(__file__).resolve().parents[1]
SRC = "src/tigerharness"
SKILLS = f"{SRC}/_bundled_skills"
TEMPLATE = f"{SRC}/journal/operating_template.py"
REGISTRY = f"{SRC}/_shipped"
#: What the landing (develop.py's live_versions) reads at most: a bigger
#: file, or more entries in the skills folder, it leaves out.
SHIPPED_MAX, SKILLS_MAX = 1 << 20, 100

#: Each shipped file that is not a skill, and its area.
FIXED = {
    f"{SRC}/hard_limits.py": shipped.HARD_LIMITS,
    f"{SRC}/vendors/claude/board_watch.py": shipped.BOARD_WATCH,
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
    out = _git_bytes(repo, *args)
    return None if out is None else out.decode("utf-8", "replace")


def _git_bytes(repo: Path, *args: str) -> bytes | None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        proc = subprocess.run(["git", "-C", str(repo), *args], env=env,
                              capture_output=True)
    except OSError:
        return None
    return proc.stdout if proc.returncode == 0 else None


class _LeftOut(Exception):
    """A version the landing takes none of (develop.py's OddFile)."""


def _known(root: Path | None = None) -> dict[str, frozenset[str]]:
    """Each file a refresh updates (bundled, retired, or the hooks and the
    template) -> the hashes registered for it, as the package reads them."""
    paths = {f"{SKILLS}/{name}/SKILL.md"
             for name in [*_bundled(), *_init._RETIRED_SKILLS]}
    return {path: shipped.known(_area(path), root)
            for path in sorted(paths | set(FIXED))}


def _template_string(source: str) -> str | None:
    """The template module's string, read as the landing reads it: the
    first top-level ``OPERATING_MD = "..."`` whose value is one string
    literal. None when it has none (or does not parse)."""
    try:
        body = ast.parse(source).body
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    for node in body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == "OPERATING_MD"
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)):
            return node.value.value
    return None


def _shipped_text(path: str, source: str) -> str:
    """What a team holds of *path*: the file, or, for the template module,
    the OPERATING_MD string in it."""
    if path != TEMPLATE:
        return source
    text = _template_string(source)
    if text is None:
        raise AssertionError(f"no OPERATING_MD string in {path}")
    return text


def _held(repo: Path, base: str, path: str) -> str | None:
    """What teams hold of *path* at *base*, read as the landing reads it:
    None when it is not there. A version the landing leaves out (a link,
    over SHIPPED_MAX bytes, not UTF-8, a template without its string)
    raises _LeftOut: no branch can register it, so asking for it would
    keep its own fix from landing."""
    entry = _git(repo, "ls-tree", "-z", base, "--", path)
    if not entry:
        return None
    mode, kind = entry.split(" ")[:2]
    if mode not in ("100644", "100755") or kind != "blob":
        raise _LeftOut("not a plain file")
    data = _git_bytes(repo, "cat-file", "blob", f"{base}:{path}")
    if data is None or len(data) > SHIPPED_MAX:
        raise _LeftOut(f"unreadable or over {SHIPPED_MAX} bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise _LeftOut("not UTF-8") from None
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if path == TEMPLATE:
        text = _template_string(text)
        if text is None:
            raise _LeftOut("no OPERATING_MD string")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise _LeftOut("text that cannot be UTF-8") from None
    return text


def _skill_paths(repo: Path, base: str) -> set[str]:
    """The SKILL.md of each bundled skill at *base*, as the landing lists
    them (a folder tigerharness would not name so, or too many: none)."""
    listed = (_git(repo, "ls-tree", "-z", base, "--", f"{SKILLS}/")
              or "").split("\0")
    entries = [e for e in listed if e]
    folders = [e.partition("\t")[2] for e in entries
               if e.split(" ")[1:2] == ["tree"]]
    names = [f.removeprefix(f"{SKILLS}/") for f in folders]
    if len(entries) > SKILLS_MAX or not all(map(_is_skill_name, names)):
        warnings.warn(f"{SKILLS} at {base[:8]}: left out, as the landing "
                      f"leaves it out", stacklevel=2)
        return set()
    return {f"{folder}/SKILL.md" for folder in folders}


def _is_skill_name(name: str) -> bool:
    chars = set("abcdefghijklmnopqrstuvwxyz0123456789")
    return (0 < len(name) <= 64 and name[0] in chars
            and set(name) <= chars | {"-"})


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
    paths = _skill_paths(repo, base) | set(known)
    found = []
    for path in sorted(paths):
        try:
            held = _held(repo, base, path)
        except _LeftOut as why:
            warnings.warn(f"{path} at {base[:8]}: left out, as the landing "
                          f"leaves it out ({why})", stacklevel=2)
            continue
        if held is None:
            continue  # it is new: no team has it yet
        old = _init._sha256_text(held)
        if old not in known.get(path, frozenset()):
            found.append(f"{REGISTRY}/{_area(path)}/{old}")
    return found


def _to_add(found: list[str], landing: bool = False) -> str:
    return (
        "\n".join(found) + "\n"
        "Each is a version of a shipped file that teams hold or are about "
        "to hold, and it is not registered, so teams holding it would never "
        "be updated again. The landing (develop.py) registers what it puts "
        "live; you see this when a change reached develop or main another "
        "way. Add each file named above, with its name as its one line, in "
        "the same branch."
        + ("" if landing else " A skill no longer bundled whose files are "
           "there already: name it in init._RETIRED_SKILLS.")
    )


def _dropped(repo: Path, base: str) -> list[str]:
    """The registry's files at *base* that *repo*'s working tree lacks."""
    listed = _git(repo, "ls-tree", "-r", "--name-only", base, "--",
                  REGISTRY)
    here = {str(p.relative_to(repo))
            for p in (repo / REGISTRY).rglob("*") if p.is_file()}
    return sorted(set((listed or "").splitlines()) - here)


#: The hash tables the registry replaced: module -> table -> its area
#: (None: a dict of skill name -> its hashes). Read only at a base that
#: still has them, the one landing that brings the registry.
_OLD_TABLES: dict[str, dict[str, str | None]] = {
    f"{SRC}/init.py": {
        "_PRIOR_SKILL_HASHES": None,
        "_CURRENT_SKILL_HASHES": None,
        "_RETIRED_SKILLS": None,
        "_PRIOR_HARD_LIMITS_HASHES": shipped.HARD_LIMITS,
        "_CURRENT_HARD_LIMITS_HASH": shipped.HARD_LIMITS,
        "_PRIOR_BOARD_WATCH_HASHES": shipped.BOARD_WATCH,
        "_CURRENT_BOARD_WATCH_HASH": shipped.BOARD_WATCH,
        "_PRIOR_STOP_CHECK_HASHES": shipped.STOP_CHECK,
        "_CURRENT_STOP_CHECK_HASH": shipped.STOP_CHECK,
    },
    f"{SRC}/journal/scaffold.py": {
        "_PRIOR_OPERATING_HASHES": shipped.OPERATING_MD,
        "_CURRENT_OPERATING_HASH": shipped.OPERATING_MD,
    },
}


def _old_tables(repo: Path, base: str) -> dict[str, set[str]] | None:
    """The hashes the old tables at *base* register, by area; None when
    *base* has the registry already (the tables are gone)."""
    if _git(repo, "cat-file", "-e", f"{base}:{REGISTRY}") is not None:
        return None
    found: dict[str, set[str]] = {}

    def add(area: str, value: object) -> None:
        hashes = {value} if isinstance(value, str) else set(value)
        assert all(isinstance(h, str) and shipped.is_hash(h)
                   for h in hashes), f"not a sha256 in {area}'s table"
        found.setdefault(area, set()).update(hashes)

    for module, tables in _OLD_TABLES.items():
        source = _git(repo, "show", f"{base}:{module}")
        assert source is not None, f"{module} is missing at {base[:8]}"
        values = {}
        for node in ast.parse(source).body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                target = node.targets[0]
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                target = node.target
            else:
                continue
            if isinstance(target, ast.Name) and target.id in tables:
                values[target.id] = ast.literal_eval(node.value)
        missing = sorted(set(tables) - set(values))
        assert not missing, (f"{module} at {base[:8]} has neither the "
                             f"registry nor its old tables {missing}")
        for name, area in tables.items():
            if area is None:
                for skill_name, hashes in values[name].items():
                    add(shipped.skill(skill_name), hashes)
            else:
                add(area, values[name])
    return found


def _ever_in_tables(repo: Path, base: str) -> set[str]:
    """Every hash a line added to the old tables' modules on develop's
    first-parent line up to *base* (merges as they changed develop): what
    develop's tables ever held, a version since dropped from them too.
    Read with string tests, no regex."""
    out = _git(repo, "log", "--first-parent", "-m", "--format=", "-p",
               "-U0", "--no-color", "--no-ext-diff", "--no-textconv", base,
               "--", *_OLD_TABLES) or ""
    return {piece for line in out.splitlines()
            if line.startswith("+") and not line.startswith("+++")
            for piece in line.replace("'", '"').split('"')
            if shipped.is_hash(piece)}


def _table_gaps(tables: dict[str, set[str]],
                known: dict[str, frozenset[str]],
                current: dict[str, str],
                ever: set[str] = frozenset()) -> list[str]:
    """Each hash the old tables register that the registry lacks, and each
    registered hash that is neither in them, nor the version this tree
    ships (*current*, by area: what the landing adds), nor one develop's
    tables ever held (*ever*: a version they dropped still went live, and
    is kept)."""
    gaps = []
    for area in sorted(set(tables) | set(known)):
        old, here = tables.get(area, set()), known.get(area, frozenset())
        gaps += [f"dropped: {REGISTRY}/{area}/{h}" for h in sorted(old - here)]
        gaps += [f"never live: {REGISTRY}/{area}/{h}"
                 for h in sorted(here - old - ever - {current.get(area)})]
    return gaps


def _registry_areas(repo: Path) -> set[str]:
    """The areas *repo*'s working tree has a folder for."""
    skills = repo / REGISTRY / "skills"
    return {*FIXED.values(),
            *(shipped.skill(p.name) for p in
              (skills.iterdir() if skills.is_dir() else ()) if p.is_dir())}


def _current_versions(repo: Path) -> dict[str, str]:
    """The area -> hash of each shipped file in *repo*'s working tree."""
    paths = {str(p.relative_to(repo))
             for p in (repo / SKILLS).glob("*/SKILL.md")}
    found = {}
    for path in sorted(paths | {p for p in FIXED if (repo / p).is_file()}):
        text = (repo / path).read_text(encoding="utf-8")
        found[_area(path)] = _init._sha256_text(_shipped_text(path, text))
    return found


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

    def test_the_registry_takes_over_the_old_tables_whole(self):
        """The landing that brings the registry (develop still has init.py's
        and scaffold.py's tables): every hash they register is registered,
        and nothing else but the versions this tree ships. Develop has no
        registry yet, so the checks above have nothing to compare with and
        the landing's gate takes any addition: without this, a hash a
        re-merge dropped, or one that never went live, lands unseen (Akagi,
        final review). Once develop has the registry, there is nothing to
        check here."""
        base = _develop(REPO)
        if base is None:
            pytest.skip("no git history to compare with (a shallow clone?)")
        tables = _old_tables(REPO, base)
        if tables is None:
            pytest.skip("develop has the registry: its old tables are gone")
        known = {area: shipped.known(area)
                 for area in set(tables) | _registry_areas(REPO)}
        gaps = _table_gaps(tables, known, _current_versions(REPO),
                           _ever_in_tables(REPO, base))
        assert gaps == [], (
            "\n".join(gaps) + "\nThe registry must hold what develop's old "
            "tables register, and nothing they never held but the versions "
            "this tree ships: add each file dropped (its name as its one "
            "line); remove each never live (no version of develop's).")

    def test_the_check_covers_every_file_a_refresh_updates(self):
        """A file that moves, or a new kind of file, must not drop out of
        the check unnoticed: each hook init installs is one FIXED names."""
        assert [p for p in FIXED if not (REPO / p).is_file()] == []
        hooks = {Path(_init.__file__).parent / f"{module}.py"
                 for module in ("hard_limits", "vendors/claude/board_watch",
                                "stop_check")}
        assert {REPO / p for p in FIXED if p != TEMPLATE} == hooks
        installs = [name for name in vars(claude_setup)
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

    def test_what_the_landing_leaves_out_is_left_out_here_too(self, repo):
        """Sakuragi, attack 2: a version develop holds that the landing
        cannot read (pushed past it) is never registered, so asking for it
        would keep its own fix from landing. Each is left out, and said."""
        link = repo / self.SKILL
        link.unlink()
        link.symlink_to("/etc/hostname")
        odd = {f"{SRC}/vendors/claude/board_watch.py": b"w" * (SHIPPED_MAX + 1),
               f"{SRC}/stop_check.py": b"\xff not utf-8\n",
               TEMPLATE: b'OPERATING_MD = "' + bytes([92]) + b'ud800"\n'}
        for path, data in odd.items():
            (repo / path).parent.mkdir(parents=True, exist_ok=True)
            (repo / path).write_bytes(data)
        assert _git(repo, "add", self.SKILL, *odd) is not None
        assert self._as_me(repo, "commit", "-qm", "odd") is not None
        with pytest.warns(UserWarning, match="left out") as said:
            assert _unregistered(repo, _develop(repo), {
                path: frozenset() for path in FIXED}) == []
        assert len(said) == 4

    def test_a_skills_folder_the_landing_would_not_list(self, repo):
        self._commit(repo, f"{SKILLS}/Odd_Name/SKILL.md", "z\n")
        with pytest.warns(UserWarning, match="left out"):
            assert _unregistered(repo, _develop(repo), {}) == []

    def test_no_history_means_no_answer(self, tmp_path: Path):
        assert _develop(tmp_path) is None

    def test_a_dropped_version_shows(self, repo):
        entry = f"{REGISTRY}/hard-limits/{'a' * 64}"
        self._commit(repo, entry, "a" * 64 + "\n")
        _git(repo, "switch", "-qc", "work/x")
        assert _dropped(repo, _develop(repo)) == []
        assert _git(repo, "rm", "-q", entry) is not None
        assert _dropped(repo, _develop(repo)) == [entry]

    OLD = {"_PRIOR_SKILL_HASHES": {"demo": {"1" * 64}},
           "_CURRENT_SKILL_HASHES": {"demo": "2" * 64},
           "_RETIRED_SKILLS": {"old": {"3" * 64, "4" * 64}},
           "_PRIOR_HARD_LIMITS_HASHES": {"5" * 64, "6" * 64},
           "_CURRENT_HARD_LIMITS_HASH": "7" * 64,
           "_PRIOR_BOARD_WATCH_HASHES": {"8" * 64},
           "_CURRENT_BOARD_WATCH_HASH": "9" * 64,
           "_PRIOR_STOP_CHECK_HASHES": {"a" * 64},
           "_CURRENT_STOP_CHECK_HASH": "b" * 64,
           "_PRIOR_OPERATING_HASHES": {"c" * 64},
           "_CURRENT_OPERATING_HASH": "d" * 64}

    def _old_layout(self, repo: Path, leave_out: str = "") -> None:
        """Commit init.py and scaffold.py with small old tables, one of
        them annotated, beside other code."""
        for module, tables in _OLD_TABLES.items():
            lines = ["import os", "def f():\n    return 1"]
            for name in tables:
                if name == leave_out:
                    continue
                note = ": dict[str, set[str]]" if name == "_RETIRED_SKILLS" \
                    else ""
                lines.append(f"{name}{note} = {self.OLD[name]!r}")
            self._commit(repo, module, "\n".join(lines) + "\n")

    def test_the_old_tables_are_read_by_area(self, repo):
        self._old_layout(repo)
        assert _old_tables(repo, _develop(repo)) == {
            "skills/demo": {"1" * 64, "2" * 64},
            "skills/old": {"3" * 64, "4" * 64},
            shipped.HARD_LIMITS: {"5" * 64, "6" * 64, "7" * 64},
            shipped.BOARD_WATCH: {"8" * 64, "9" * 64},
            shipped.STOP_CHECK: {"a" * 64, "b" * 64},
            shipped.OPERATING_MD: {"c" * 64, "d" * 64}}

    def test_a_base_with_the_registry_has_no_old_tables(self, repo):
        self._old_layout(repo)
        self._commit(repo, f"{REGISTRY}/hard-limits/{'7' * 64}", "7" * 64)
        assert _old_tables(repo, _develop(repo)) is None

    def test_a_base_with_neither_is_an_error(self, repo):
        """A table renamed or gone must not read as nothing to check."""
        self._old_layout(repo, leave_out="_PRIOR_HARD_LIMITS_HASHES")
        with pytest.raises(AssertionError, match="neither the registry"):
            _old_tables(repo, _develop(repo))

    def test_a_table_holding_something_else_is_an_error(self, repo):
        self._old_layout(repo)
        self._commit(repo, f"{SRC}/journal/scaffold.py",
                     "_PRIOR_OPERATING_HASHES = {'not a hash'}\n"
                     f"_CURRENT_OPERATING_HASH = {'d' * 64!r}\n")
        with pytest.raises(AssertionError, match="not a sha256"):
            _old_tables(repo, _develop(repo))

    def test_the_gaps_between_the_tables_and_the_registry(self):
        old = {shipped.HARD_LIMITS: {"5" * 64, "7" * 64}}
        whole = {shipped.HARD_LIMITS: frozenset(old[shipped.HARD_LIMITS])}
        assert _table_gaps(old, whole, {}) == []
        assert _table_gaps(old, {shipped.HARD_LIMITS: frozenset({"7" * 64})},
                           {}) == [f"dropped: {REGISTRY}/hard-limits/{'5' * 64}"]
        more = {shipped.HARD_LIMITS: whole[shipped.HARD_LIMITS] | {"e" * 64},
                "skills/new": frozenset({"f" * 64})}
        assert _table_gaps(old, more, {}) == [
            f"never live: {REGISTRY}/hard-limits/{'e' * 64}",
            f"never live: {REGISTRY}/skills/new/{'f' * 64}"]
        assert _table_gaps(old, more, {shipped.HARD_LIMITS: "e" * 64,
                                       "skills/new": "f" * 64}) == []
        assert _table_gaps(old, more, {}, {"e" * 64}) == [
            f"never live: {REGISTRY}/skills/new/{'f' * 64}"]

    def test_a_version_develop_dropped_from_its_tables_is_no_draft(self, repo):
        """Akagi, review 2: an old-way landing that took a prior out of
        develop's tables must not make the registry's copy of it read as
        never live (a builder told to remove it drops a version that went
        live). Merges count as they changed develop; a branch's inner
        commits never do."""
        self._old_layout(repo)
        kept = dict(self.OLD, _PRIOR_HARD_LIMITS_HASHES={"6" * 64})
        self._commit(repo, f"{SRC}/init.py", "\n".join(
            f"{name} = {kept[name]!r}"
            for name in _OLD_TABLES[f"{SRC}/init.py"]) + "\n")
        _git(repo, "switch", "-qc", "work/x")
        self._commit(repo, f"{SRC}/init.py",
                     f'_PRIOR_HARD_LIMITS_HASHES = {{"{"e" * 64}"}}\n')
        _git(repo, "switch", "-q", "develop")
        assert self._as_me(repo, "merge", "-q", "--no-ff", "-s", "ours",
                           "-m", "land, keeping develop's", "work/x") \
            is not None
        base = _develop(repo)
        ever = _ever_in_tables(repo, base)
        assert {"5" * 64, "6" * 64, "d" * 64} <= ever
        assert "e" * 64 not in ever
        now = {shipped.HARD_LIMITS: _old_tables(repo, base)[shipped.HARD_LIMITS]}
        assert now == {shipped.HARD_LIMITS: {"6" * 64, "7" * 64}}
        known = {shipped.HARD_LIMITS: frozenset(
            now[shipped.HARD_LIMITS] | {"5" * 64, "e" * 64})}
        assert _table_gaps(now, known, {}, ever) == [
            f"never live: {REGISTRY}/hard-limits/{'e' * 64}"]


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
        string from its source (``_template_string``); teams get what
        Python binds. If the two differ, the version teams get is never
        registered (Sakuragi, attack 1: a second binding)."""
        from tigerharness.journal import operating_template
        assert Path(operating_template.__file__) == REPO / TEMPLATE
        source = (REPO / TEMPLATE).read_text(encoding="utf-8")
        assert _shipped_text(TEMPLATE, source) == \
            operating_template.OPERATING_MD, (
                "bind OPERATING_MD once, to one string literal")

    def test_the_reader_reads_this_registry(self):
        """Each file teams hold has versions here. A skill new on this
        branch has none until the landing registers it (Akagi, final
        review: asking for it here made its builder register a draft)."""
        assert shipped.ROOT == REPO / REGISTRY
        base = _develop(REPO)
        for path, hashes in _known().items():
            new = base is not None and _git(
                REPO, "cat-file", "-e", f"{base}:{path}") is None
            assert hashes or new, f"{path} has no registered version"


class TestAtALanding:
    """develop.py sets TIGERHARNESS_LANDING=1 for the suite it runs on the
    merge it is about to push, after it registered that merge's versions."""

    def test_what_goes_live_is_registered(self):
        if os.environ.get("TIGERHARNESS_LANDING") != "1":
            pytest.skip("only at a landing (develop.py sets "
                        "TIGERHARNESS_LANDING=1)")
        missing = _not_registered_now(REPO, _known())
        assert missing == [], _to_add(missing, landing=True)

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
