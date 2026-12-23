"""The package builds: ``uv build`` makes one wheel."""
from __future__ import annotations

from pathlib import Path


# ----- verify uv build works (Priority 3) --------------------------------

class TestBuildWorks:
    """Verify the package builds without errors."""

    def test_uv_build(self, tmp_path: Path):
        import subprocess
        result = subprocess.run(
            ["uv", "build", "--out-dir", str(tmp_path)],
            cwd=str(Path(__file__).resolve().parent.parent),
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0, f"Build failed:\n{result.stderr}"
        whl_files = list(tmp_path.glob("*.whl"))
        assert len(whl_files) == 1
        assert "tigerharness" in whl_files[0].name
        # tiger-memory retired in ADR 0014 (phase 6): no console script,
        # no package, no `memory` extra in the wheel.
        import zipfile
        with zipfile.ZipFile(whl_files[0]) as whl:
            names = whl.namelist()
            info = next(n for n in names if n.endswith(".dist-info/METADATA"))
            scripts = next(n for n in names
                           if n.endswith(".dist-info/entry_points.txt"))
            metadata = whl.read(info).decode()
            entry_points = whl.read(scripts).decode()
        assert "tigerharness = tigerharness.cli:main" in entry_points
        assert "tiger-memory" not in entry_points
        assert not [n for n in names if "/tiger_memory/" in n]
        assert "Provides-Extra: all" in metadata
        assert "Provides-Extra: memory" not in metadata
        # Every registered version ships: without them, every team's
        # unedited copies would read as edited and stop updating.
        src = Path(__file__).resolve().parent.parent / "src"
        registry = {str(p.relative_to(src)) for p in
                    (src / "tigerharness" / "_shipped").rglob("*") if p.is_file()}
        assert len(registry) > 200
        assert registry <= set(names)
