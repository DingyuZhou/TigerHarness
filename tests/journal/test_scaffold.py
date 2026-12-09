"""Tests for ``tigerharness.journal.scaffold``: new_task end-to-end."""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path

import pytest

from tigerharness.journal.models import JournalModelError, State, Status
from tigerharness.journal.paths import JournalPaths
from tigerharness.journal.scaffold import (
    JournalScaffoldError,
    _first_h1,
    _normalize_persona_key,
    _write_atomic,
    new_task,
    read_team_alias_map,
)


# ---------------------------------------------------------------------------
# _first_h1
# ---------------------------------------------------------------------------

class TestFirstH1:
    def test_basic(self):
        assert _first_h1("# Hello\nbody") == "Hello"

    def test_skips_to_first_h1(self):
        text = "intro\n# First\n# Second\n"
        assert _first_h1(text) == "First"

    def test_strips_surrounding_whitespace(self):
        assert _first_h1("   #   Spaced   ") == "Spaced"

    def test_returns_empty_when_absent(self):
        assert _first_h1("just body, no heading") == ""

    def test_ignores_h2_and_deeper(self):
        assert _first_h1("## Sub\n### Sub\n") == ""


# ---------------------------------------------------------------------------
# _write_atomic
# ---------------------------------------------------------------------------

class TestWriteAtomic:
    def test_creates_file_with_content(self, tmp_path):
        target = tmp_path / "nested" / "out.txt"
        _write_atomic(target, "hello\n")
        assert target.read_text() == "hello\n"

    def test_replaces_existing_file_atomically(self, tmp_path):
        target = tmp_path / "out.txt"
        target.write_text("old")
        _write_atomic(target, "new")
        assert target.read_text() == "new"
        # No stray .tmp left behind.
        assert sorted(p.name for p in tmp_path.iterdir()) == ["out.txt"]


# ---------------------------------------------------------------------------
# new_task end-to-end
# ---------------------------------------------------------------------------


def _freeze_ids_clock(monkeypatch, id_mod):
    """Patch the ids module's _dt binding to a frozen UTC clock so a
    test can predict the minted <YYYYMMDD>-<HHmmSS> stamp without
    racing the wall clock across a second boundary. Returns the stamp."""
    import datetime as dt

    class _FrozenDT:
        timezone = dt.timezone

        class datetime(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 6, 11, 14, 30, 52, tzinfo=tz)

    monkeypatch.setattr(id_mod, "_dt", _FrozenDT)
    return "20260611-143052"


class TestNewTask:
    @pytest.fixture
    def paths(self, tmp_path):
        return JournalPaths(root=tmp_path / "journal")

    def test_happy_path_creates_all_artifacts(self, paths):
        prd = "# Cache eviction\nAdd LRU eviction to redis layer.\n"
        result = new_task(
            prd_text=prd,
            persona="Mitsui",
            paths=paths,
        )
        assert result.status.title == "Cache eviction"
        assert result.status.persona == "Mitsui"
        assert result.status.state is State.PENDING
        assert result.task_dir.is_dir()
        assert paths.task_md(result.task_id).read_text() == prd
        # status.json round-trips back to the same Status.
        status_on_disk = Status.from_json(
            paths.status_json(result.task_id).read_text(),
        )
        assert status_on_disk == result.status
        # progress.md seeded with H1 only.
        progress = paths.progress_md(result.task_id).read_text()
        assert progress.startswith(f"# Progress: {result.task_id}")
        # artifacts/ created.
        assert paths.artifacts(result.task_id).is_dir()
        # OPERATING.md installed at journal root.
        assert paths.operating_md.is_file()
        text = paths.operating_md.read_text()
        assert "## A drive" in text

    def test_title_arg_wins_over_prd_h1(self, paths):
        result = new_task(
            prd_text="# From PRD\nbody\n",
            persona="P",
            paths=paths,
            title="Explicit",
        )
        assert result.status.title == "Explicit"

    def test_falls_back_to_h1_when_no_title_arg(self, paths):
        result = new_task(
            prd_text="# From PRD\nbody\n",
            persona="P",
            paths=paths,
        )
        assert result.status.title == "From PRD"

    def test_falls_back_to_default_title_when_no_h1(self, paths):
        result = new_task(
            prd_text="body without heading",
            persona="P",
            paths=paths,
        )
        assert result.status.title == "task"

    def test_empty_prd_rejected(self, paths):
        with pytest.raises(JournalScaffoldError):
            new_task(prd_text="   ", persona="P", paths=paths)

    def test_scaffolds_kind_task_only(self, paths):
        """kind=workflow is gone (ADR 0014): new_task takes no kind, and
        what it writes is always a kind=task."""
        result = new_task(prd_text="# T\nb\n", persona="P", paths=paths)
        assert result.status.kind == "task"
        with pytest.raises(TypeError):
            new_task(prd_text="# T\nb\n", persona="P", paths=paths,
                     kind="workflow")

    def test_blank_persona_rejected_via_model(self, paths):
        """Even though scaffold doesn't validate persona directly, the
        Status.new layer does -- we just confirm the error surface is
        JournalScaffoldError (the model error gets re-raised)."""
        with pytest.raises(JournalScaffoldError):
            new_task(
                prd_text="# T\nbody\n",
                persona="   ",
                paths=paths,
            )

    def test_slug_overrider_lands_in_task_id(self, paths):
        result = new_task(
            prd_text="# Long Title That Would Slugify\nbody\n",
            persona="P",
            paths=paths,
            slug="short",
        )
        assert "-short-" in result.task_id

    def test_operating_md_not_overwritten_when_present(self, paths):
        paths.ensure()
        paths.operating_md.write_text("CUSTOMISED BY HUMAN")
        new_task(prd_text="# T\nbody\n", persona="P", paths=paths)
        # A hand-edited OPERATING.md (matching no shipped version) is the
        # contract -- left untouched.
        assert paths.operating_md.read_text() == "CUSTOMISED BY HUMAN"

    def test_operating_md_noop_when_already_current(self, paths):
        from tigerharness.journal.operating_template import OPERATING_MD
        paths.ensure()
        new_task(prd_text="# T\nbody\n", persona="P", paths=paths)  # creates it
        assert paths.operating_md.read_text() == OPERATING_MD
        new_task(prd_text="# U\nbody\n", persona="P", paths=paths)  # second scaffold
        assert paths.operating_md.read_text() == OPERATING_MD  # unchanged

    def test_operating_md_refreshed_when_unmodified_prior_ship(
        self, paths, monkeypatch,
    ):
        """An on-disk OPERATING.md byte-identical to a *prior shipped*
        version (the team never customized it) is refreshed to the current
        template on the next scaffold -- so a protocol update propagates."""
        import hashlib
        from tigerharness.journal.operating_template import OPERATING_MD
        paths.ensure()
        prior = "# OPERATING.md -- an earlier shipped version\nold body\n"
        paths.operating_md.write_text(prior)
        monkeypatch.setattr(
            "tigerharness.journal.scaffold._PRIOR_OPERATING_HASHES",
            {hashlib.sha256(prior.encode()).hexdigest()},
        )
        new_task(prd_text="# T\nbody\n", persona="P", paths=paths)
        # Refreshed to current (the unmodified prior ship was replaced).
        assert paths.operating_md.read_text() == OPERATING_MD

    def test_refresh_operating_md_reports_what_it_did(
        self, tmp_path, monkeypatch,
    ):
        """The four outcomes ``init --refresh`` prints from, plus the
        refresh's no-create mode."""
        import hashlib
        from tigerharness.journal.operating_template import OPERATING_MD
        from tigerharness.journal.scaffold import refresh_operating_md
        op = tmp_path / "journal" / "OPERATING.md"
        assert refresh_operating_md(op, create=False) == "absent"
        assert not op.parent.exists()
        assert refresh_operating_md(op) == "created"
        assert refresh_operating_md(op) == "current"
        prior = b"# an earlier ship\n"
        op.write_bytes(prior)
        monkeypatch.setattr(
            "tigerharness.journal.scaffold._PRIOR_OPERATING_HASHES",
            {hashlib.sha256(prior).hexdigest()},
        )
        assert refresh_operating_md(op, create=False) == "updated"
        assert op.read_text(encoding="utf-8") == OPERATING_MD
        op.write_text("# ours\n", encoding="utf-8")
        assert refresh_operating_md(op) == "hand-edited"
        assert op.read_text(encoding="utf-8") == "# ours\n"

    def test_refresh_operating_md_non_utf8_reads_as_edited(self, tmp_path):
        from tigerharness.journal.scaffold import refresh_operating_md
        op = tmp_path / "OPERATING.md"
        op.write_bytes(b"\xff\xfe")
        assert refresh_operating_md(op) == "hand-edited"
        assert op.read_bytes() == b"\xff\xfe"

    def test_collision_with_active_then_done_handled(
        self, paths, monkeypatch,
    ):
        """A scaffold should retry the uuid8 if the proposed id already
        exists in active/ OR done/. We force a collision with done/."""
        # Pre-create a done/<some-id> using the same date+slug we expect
        # the next mint to produce, and a stable uuid8 we can intercept.
        # Easiest: stub secrets.token_hex to return a colliding value
        # first, then a fresh one.
        from tigerharness.journal import ids as id_mod
        calls = []

        def fake_token_hex(n: int) -> str:
            calls.append(n)
            return "deadbeef" if len(calls) == 1 else "feedface"

        monkeypatch.setattr(id_mod.secrets, "token_hex", fake_token_hex)
        # Pre-seed done/<...>-deadbeef as if it were already archived,
        # on a frozen clock so the stamp cannot race a second tick.
        stamp = _freeze_ids_clock(monkeypatch, id_mod)
        colliding_id = f"{stamp}-collision-deadbeef"
        (paths.done / colliding_id).mkdir(parents=True)
        (paths.done / colliding_id / "status.json").write_text("{}")
        result = new_task(
            prd_text="# Collision\nbody\n",
            persona="P",
            paths=paths,
            slug="collision",
        )
        # The retry should have used feedface.
        assert result.task_id.endswith("-feedface")

    def test_id_collision_persistent_raises(
        self, paths, monkeypatch,
    ):
        """Both attempted ids collide -> the inner JournalIdError is
        re-raised as JournalScaffoldError."""
        from tigerharness.journal import ids as id_mod
        monkeypatch.setattr(
            id_mod.secrets, "token_hex", lambda n: "deadbeef",
        )
        # Pre-seed both possible ids in done/ (frozen clock: the
        # stamp is deterministic, and both attempts share it).
        stamp = _freeze_ids_clock(monkeypatch, id_mod)
        (paths.done / f"{stamp}-collision-deadbeef").mkdir(parents=True)
        (paths.done / f"{stamp}-collision-deadbeef" / "status.json").write_text("{}")
        with pytest.raises(JournalScaffoldError):
            new_task(
                prd_text="# Collision\nbody\n",
                persona="P",
                paths=paths,
                slug="collision",
            )

    def test_the_task_lands_in_active_in_one_rename(self, paths, monkeypatch):
        """The drive timer's watcher starts a drive on the change in
        active/, so the only change there is the finished folder arriving,
        after OPERATING.md."""
        from tigerharness.journal import scaffold as scaffold_mod
        real_rename = os.rename
        seen = []

        def rename(src, dst):
            src = Path(src)
            seen.append(sorted(p.name for p in src.iterdir()))
            assert src.parent == paths.root / scaffold_mod.STAGING_DIR
            assert not any(paths.active.iterdir())
            assert paths.operating_md.is_file()
            real_rename(src, dst)

        monkeypatch.setattr(scaffold_mod.os, "rename", rename)
        result = new_task(prd_text="# One\nbody\n", persona="P", paths=paths)
        assert seen == [["artifacts", "progress.md", "status.json", "task.md"]]
        assert paths.list_active_ids() == [result.task_id]
        assert not any((paths.root / scaffold_mod.STAGING_DIR).iterdir())

    def test_a_task_minted_twice_does_not_merge(self, paths, monkeypatch):
        """Another `journal new` took the same id first: rename(2) refuses
        a folder that is not empty, so neither task overwrites the other."""
        from tigerharness.journal import scaffold as scaffold_mod
        minted = []
        real_mint = scaffold_mod.new_task_id

        def mint(*args, **kwargs):
            minted.append(real_mint(*args, **kwargs))
            return minted[-1]

        def first_one_wins(_paths):
            other = paths.task_dir(minted[0])
            other.mkdir()
            (other / "status.json").write_text("the other task")

        monkeypatch.setattr(scaffold_mod, "new_task_id", mint)
        monkeypatch.setattr(scaffold_mod, "_ensure_operating_md", first_one_wins)
        with pytest.raises(JournalScaffoldError, match="could not create task"):
            new_task(prd_text="# Twice\nbody\n", persona="P", paths=paths)
        other = paths.task_dir(minted[0])
        assert [p.name for p in other.iterdir()] == ["status.json"]
        assert (other / "status.json").read_text() == "the other task"
        assert not any((paths.root / scaffold_mod.STAGING_DIR).iterdir())

    def test_a_staging_folder_it_did_not_make_is_left_alone(
        self, paths, monkeypatch,
    ):
        """The staging name is already taken: that folder is not this
        call's to delete."""
        from tigerharness.journal import scaffold as scaffold_mod
        monkeypatch.setattr(scaffold_mod.secrets, "token_hex", lambda n: "cafe0000")
        minted = []
        real_mint = scaffold_mod.new_task_id

        def mint(*args, **kwargs):
            minted.append(real_mint(*args, **kwargs))
            theirs = paths.root / scaffold_mod.STAGING_DIR / f"{minted[-1]}.cafe0000"
            theirs.mkdir(parents=True)
            (theirs / "task.md").write_text("someone else's")
            return minted[-1]

        monkeypatch.setattr(scaffold_mod, "new_task_id", mint)
        with pytest.raises(JournalScaffoldError, match="could not create task"):
            new_task(prd_text="# Taken\nbody\n", persona="P", paths=paths)
        theirs = paths.root / scaffold_mod.STAGING_DIR / f"{minted[0]}.cafe0000"
        assert (theirs / "task.md").read_text() == "someone else's"
        assert not any(paths.active.iterdir())

    def test_a_failed_build_leaves_nothing_behind(self, paths, monkeypatch):
        from tigerharness.journal import scaffold as scaffold_mod
        real_write = scaffold_mod._write_atomic

        def write(path, content):
            if path.name == "status.json":
                raise OSError(28, "No space left on device")
            real_write(path, content)

        monkeypatch.setattr(scaffold_mod, "_write_atomic", write)
        with pytest.raises(JournalScaffoldError, match="No space left"):
            new_task(prd_text="# Full\nbody\n", persona="P", paths=paths)
        assert not any(paths.active.iterdir())
        assert not any((paths.root / scaffold_mod.STAGING_DIR).iterdir())

    @staticmethod
    def _active_on_another_filesystem(monkeypatch, scaffold_mod, before=None):
        """No rename reaches active/ from .new/ (a symlink or mount)."""
        real_rename = os.rename

        def rename(src, dst):
            if Path(src).parent.name == scaffold_mod.STAGING_DIR:
                if before:
                    before(Path(dst))
                raise OSError(errno.EXDEV, os.strerror(errno.EXDEV))
            real_rename(src, dst)

        monkeypatch.setattr(scaffold_mod.os, "rename", rename)

    def test_active_on_another_filesystem_builds_in_place(
        self, paths, monkeypatch,
    ):
        """`journal new` worked there before the staging folder, so it
        builds the task in place as it used to, status.json last."""
        from tigerharness.journal import scaffold as scaffold_mod
        self._active_on_another_filesystem(monkeypatch, scaffold_mod)
        real_write = scaffold_mod._write_atomic
        seen = []

        def write(path, content):
            if path.name == "status.json" and path.parent.parent == paths.active:
                seen.append(sorted(p.name for p in path.parent.iterdir()))
            real_write(path, content)

        monkeypatch.setattr(scaffold_mod, "_write_atomic", write)
        result = new_task(prd_text="# Split\nbody\n", persona="P", paths=paths)
        assert seen == [["artifacts", "progress.md", "task.md"]]
        assert paths.list_active_ids() == [result.task_id]
        assert (result.task_dir / "task.md").read_text() == "# Split\nbody\n"
        assert not any((paths.root / scaffold_mod.STAGING_DIR).iterdir())

    def test_other_rename_errors_are_not_built_in_place(
        self, paths, monkeypatch,
    ):
        """Only EXDEV means no rename can reach active/; any other error
        is reported, not worked around."""
        from tigerharness.journal import scaffold as scaffold_mod

        def rename(src, dst):
            raise OSError(errno.EIO, os.strerror(errno.EIO))

        monkeypatch.setattr(scaffold_mod.os, "rename", rename)
        with pytest.raises(JournalScaffoldError, match="Input/output error"):
            new_task(prd_text="# Io\nbody\n", persona="P", paths=paths)
        assert not any(paths.active.iterdir())
        assert not any((paths.root / scaffold_mod.STAGING_DIR).iterdir())

    def test_a_failed_build_in_place_leaves_nothing_behind(
        self, paths, monkeypatch,
    ):
        from tigerharness.journal import scaffold as scaffold_mod
        self._active_on_another_filesystem(monkeypatch, scaffold_mod)
        real_write = scaffold_mod._write_atomic

        def write(path, content):
            if path.name == "status.json" and path.parent.parent == paths.active:
                raise OSError(errno.ENOSPC, "No space left on device")
            real_write(path, content)

        monkeypatch.setattr(scaffold_mod, "_write_atomic", write)
        with pytest.raises(JournalScaffoldError, match="No space left"):
            new_task(prd_text="# Full\nbody\n", persona="P", paths=paths)
        assert not any(paths.active.iterdir())
        assert not any((paths.root / scaffold_mod.STAGING_DIR).iterdir())

    def test_a_build_in_place_never_merges_into_another_task(
        self, paths, monkeypatch,
    ):
        from tigerharness.journal import scaffold as scaffold_mod

        def first_one_wins(task_dir):
            task_dir.mkdir()
            (task_dir / "status.json").write_text("the other task")

        self._active_on_another_filesystem(
            monkeypatch, scaffold_mod, before=first_one_wins)
        with pytest.raises(JournalScaffoldError, match="File exists"):
            new_task(prd_text="# Twice\nbody\n", persona="P", paths=paths)
        (other,) = paths.active.iterdir()
        assert [p.name for p in other.iterdir()] == ["status.json"]
        assert (other / "status.json").read_text() == "the other task"


class TestSpacedPersonaResolution:
    """Persona resolution with space-containing names."""

    def test_normalize_key_collapses_spaces(self) -> None:
        # --persona matching is case- and separator-
        # insensitive; spaces normalize to hyphens like underscores do.
        assert _normalize_persona_key("Chuan Ying") == "chuan-ying"
        assert (
            _normalize_persona_key("chuan ying")
            == _normalize_persona_key("Chuan-Ying")
            == _normalize_persona_key("chuan_ying")
        )

    def test_alias_map_spaced_canonical(self, tmp_path: Path) -> None:
        cfg_dir = tmp_path / "configs"
        cfg_dir.mkdir(parents=True)
        (cfg_dir / "personas.yaml").write_text(
            "personas:\n"
            "  - name: Chuan Ying\n"
            "    aliases: [Chuanchuan]\n",
            encoding="utf-8",
        )
        amap = read_team_alias_map(tmp_path)
        assert amap.get("chuanchuan") == "Chuan Ying"

    def test_normalized_key_collision_last_declared_wins(
        self, tmp_path: Path,
    ) -> None:
        """Documents (does not endorse) the collision behavior:
        "Chuan Ying" and "Chuan-Ying" normalize to the same key, and
        the LAST-declared canonical wins the map -- even an exact-name
        query resolves to it. Pre-existing class (underscore/hyphen
        pairs collide identically); the spaces grammar widens it.
        Filed by QA (b2) for a future guard at init time.
        """
        cfg_dir = tmp_path / "configs"
        cfg_dir.mkdir(parents=True)
        (cfg_dir / "personas.yaml").write_text(
            "personas:\n"
            "  - name: Chuan Ying\n"
            "  - name: Chuan-Ying\n",
            encoding="utf-8",
        )
        from tigerharness.journal.scaffold import canonicalize_persona
        assert canonicalize_persona(tmp_path, "Chuan Ying") == "Chuan-Ying"
