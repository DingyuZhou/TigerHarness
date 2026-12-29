"""The example of a new vendor (``examples/vendor/``), added as the page
``docs/add-a-vendor.md`` says: the page's own lines, on a copy of the source.
So neither can rot."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "vendor"
PAGE = (ROOT / "docs" / "add-a-vendor.md").read_text(encoding="utf-8")

#: The end of the list in ``vendors/__init__.py``: the new line goes before it.
END = "}\n\n#: vendor name -> agent_sdk backend name."


def run(checkout: Path, *words: str) -> subprocess.CompletedProcess[str]:
    """Python on *words* in *checkout*, with its source and with the pretend
    tool on PATH, and nothing of the user's."""
    env = {**os.environ, "PYTHONPATH": str(checkout / "src"),
           "PATH": f"{EXAMPLE}{os.pathsep}{os.environ['PATH']}",
           "HOME": str(checkout / "home"), "TMPDIR": str(checkout / "tmp"),
           "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run([sys.executable, *words], cwd=checkout, env=env,
                          capture_output=True, text=True, timeout=120)


@pytest.fixture
def checkout(tmp_path):
    """A copy of the source with Acme added, by the page's own lines."""
    # (Whoever tries the page may have added it to this very source.)
    junk = shutil.ignore_patterns("__pycache__", "acme")
    shutil.copytree(ROOT / "src", tmp_path / "src", ignore=junk)
    for name in ("examples", "tests", "docs", "home", "tmp"):
        (tmp_path / name).mkdir()
    shutil.copytree(EXAMPLE, tmp_path / "examples" / "vendor",
                    ignore=shutil.ignore_patterns("__pycache__"))
    copies = re.findall(r"^cp .*examples/vendor.*$", PAGE, re.M)
    assert len(copies) == 2
    subprocess.run("\n".join(copies), shell=True, cwd=tmp_path, check=True)
    line, = re.findall(r'^ {4}"acme": Vendor\(.*\),$', PAGE, re.M)
    listed = tmp_path / "src/tigerharness/vendors/__init__.py"
    text = listed.read_text(encoding="utf-8").replace(f"{line}\n", "")
    assert text.count(END) == 1
    listed.write_text(text.replace(END, f"{line}\n{END}"), encoding="utf-8")
    return tmp_path


def test_the_example_passes_the_vendor_test(checkout):
    done = run(checkout, "-m", "tigerharness.cli", "vendor", "test", "acme",
               "--yes")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Acme 1.2.0\n" in done.stdout
    assert "sub-agents: works" in done.stdout
    assert ("a persona's notebook: works (a second job used the first one's "
            "note)" in done.stdout)
    assert "a guard that crashes stops the call: works" in done.stdout
    assert "(it ran, and the guard's no held)" in done.stdout
    said = run(checkout, "-m", "tigerharness.cli", "vendor", "list").stdout
    assert "acme: Acme, 1.2.0" in said
    assert "adapter:   complete\n  last test: passed on 1.2.0" in said


def test_the_examples_own_tests_pass_and_cover_it(checkout):
    pytest.importorskip("pytest_cov")
    done = run(checkout, "-m", "pytest", "-q", "-p", "no:cacheprovider",
               "tests/test_vendor_acme.py", "--cov=tigerharness.vendors.acme",
               "--cov-branch", "--cov-report=term-missing",
               "--cov-fail-under=100")
    assert done.returncode == 0, done.stdout + done.stderr
