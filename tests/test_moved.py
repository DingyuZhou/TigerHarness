"""The small file at a moved module's old path, by each way in
(``tigerharness._moved``; ADR 0019, section 6), with a throwaway package."""
from __future__ import annotations

import importlib
import importlib.util
import runpy
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from tests.test_core_names_no_vendor import (
    IMPORTED_ONLY, SRC, is_small_file,
)
from tigerharness import _moved

NEW = '''\
"""The moved one."""
from __future__ import annotations
import sys
from dataclasses import dataclass
from pathlib import Path

RULE = "the rule"
HERE = Path(__file__).name, Path(__file__).parent.name


@dataclass
class Thing:
    n: "int" = 1


def main(argv):
    print("ran", argv, HERE, __name__)
    return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''


@pytest.fixture
def package(tmp_path, monkeypatch):
    """A package with ``check.py`` and ``sub/deep.py`` moved into
    ``vendors/made_up/``. Its ``_moved.py`` hands over to this one, which
    is told that it lives there, so that what runs is what is measured; a
    process started on it reads the real file."""
    root = tmp_path / "throwaway"
    for folder in ("", "sub", "vendors", "vendors/made_up"):
        (root / folder).mkdir(exist_ok=True)
        (root / folder / "__init__.py").write_text("")
    (root / "_moved.py").write_text(
        "import sys\nif 'pytest' in sys.modules:\n"
        "    from tigerharness._moved import stand_in\nelse:\n"
        "    exec(compile(open(" + repr(_moved.__file__) + ").read(), "
        "__file__, 'exec'))\n")
    monkeypatch.setattr(_moved, "__file__", str(root / "_moved.py"))
    for old in ("check.py", "sub/deep.py"):
        new = f"vendors/made_up/{Path(old).name}"
        (root / new).write_text(NEW)
        (root / old).write_text(_moved.text(old, new))
    monkeypatch.syspath_prepend(str(tmp_path))
    yield root
    for name in [n for n in sys.modules if n.split(".")[0] == "throwaway"]:
        del sys.modules[name]


@pytest.mark.parametrize("old", ["check", "sub.deep"])
def test_imported_it_is_the_new_module_itself(package, old, monkeypatch):
    last = old.rpartition(".")[2]
    new = importlib.import_module(f"throwaway.vendors.made_up.{last}")
    module = importlib.import_module(f"throwaway.{old}")
    assert module is new is sys.modules[f"throwaway.{old}"]
    parent, _, name = f"throwaway.{old}".rpartition(".")
    assert getattr(sys.modules[parent], name) is new
    # A stand-in set through the old name is seen by the new one's code.
    monkeypatch.setattr(f"throwaway.{old}.RULE", "another")
    assert new.RULE == "another"


@pytest.mark.parametrize("old", ["check.py", "sub/deep.py"])
def test_started_by_its_path(package, old):
    done = subprocess.run(
        [sys.executable, "-I", str(package / old), "--after"],
        capture_output=True, text=True, cwd="/")
    assert done.stdout == (f"ran ['--after'] ('{Path(old).name}', 'made_up') "
                           f"__main__\n"), done.stderr
    assert done.returncode == 3 and done.stderr == ""


def test_started_by_its_path_here(package, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["check.py", "x"])
    with pytest.raises(SystemExit) as ended:
        runpy.run_path(str(package / "check.py"), run_name="__main__")
    assert ended.value.code == 3
    assert "ran ['x']" in capsys.readouterr().out


def _load(path: Path, name: str = "_some_name"):
    """As ``worker_hook._drive_rule`` loads the file beside it."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("name", ["_some_name", "throwaway.check"])
def test_loaded_by_its_path(package, name):
    module = _load(package / "check.py", name)
    assert (module.RULE, module.HERE) == ("the rule", ("check.py", "made_up"))
    assert module.Thing().n == 1
    assert module.__doc__ == "The moved one."


@pytest.mark.parametrize("gone", ["vendors/made_up/check.py", "_moved.py"])
def test_a_hook_whose_new_file_is_gone_blocks(package, gone):
    """Exit 2, as ``python`` gives for a missing file: 1 would let the
    call through."""
    (package / gone).unlink()
    done = subprocess.run([sys.executable, "-I", str(package / "check.py")],
                          capture_output=True, text=True)
    assert done.returncode == 2
    assert Path(gone).name in done.stderr and "Traceback" not in done.stderr


def test_a_hook_whose_way_there_is_broken_blocks(package):
    """An empty ``_moved.py``, say: git is writing it at this moment."""
    (package / "_moved.py").write_text("")
    done = subprocess.run([sys.executable, "-I", str(package / "check.py")],
                          capture_output=True, text=True)
    assert done.returncode == 2 and "stand_in" in done.stderr


def test_the_new_file_is_gone_here(package, capsys):
    (package / "vendors" / "made_up" / "check.py").unlink()
    with pytest.raises(FileNotFoundError):
        _load(package / "check.py")
    with pytest.raises(SystemExit) as ended:
        runpy.run_path(str(package / "check.py"), run_name="__main__")
    assert ended.value.code == 2
    assert "check.py: No such file" in capsys.readouterr().err


# ------------------------------------------------- the ones there are

SMALL = [p for p in sorted(SRC.rglob("*.py"))
         if is_small_file(p, p.read_text(encoding="utf-8"))
         and p.relative_to(SRC).as_posix() not in IMPORTED_ONLY]


@pytest.mark.parametrize("path", SMALL, ids=lambda p: p.name)
def test_each_small_file_blocks_when_its_way_there_is_broken(
        path, monkeypatch, capsys):
    """Run here, so that the lines count as run: as a hook it exits 2, for
    any other loader it raises."""
    name = ".".join(path.relative_to(SRC.parent).with_suffix("").parts)
    code = compile(path.read_text(encoding="utf-8"), str(path), "exec")

    def broken(*args):
        raise OSError("gone")

    monkeypatch.setattr(importlib.util, "spec_from_file_location", broken)
    # Its own name first: coverage measures a file by the name it first
    # sees it run under.
    with pytest.raises(OSError, match="gone"):
        exec(code, {"__name__": name, "__file__": str(path)})
    with pytest.raises(SystemExit) as ended:
        exec(code, {"__name__": "__main__", "__file__": str(path)})
    assert ended.value.code == 2
    assert capsys.readouterr().err == "tigerharness: OSError: gone\n"


@pytest.mark.parametrize("code", [
    "from tigerharness import billing as old",
    "import tigerharness.billing as old",
    "import tigerharness.vendors.claude.billing\n"
    "from tigerharness import billing as old",
])
def test_the_billing_check_by_its_old_path_is_the_new_one(code):
    """In a process of its own: here the suite has imported both already."""
    done = subprocess.run([sys.executable, "-c", code + textwrap.dedent("""
        import sys
        from tigerharness.vendors.claude import billing as new
        assert old is new is sys.modules["tigerharness.billing"]
        assert old.__name__ == "tigerharness.vendors.claude.billing"
        from tigerharness.billing import BillingCheck, billing_check
        assert billing_check is new.billing_check
        """)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


# ------------------------------------------------- vendors.py, now a folder


def test_the_old_vendors_file_wins_over_the_folder_an_undo_leaves(tmp_path):
    """git takes the new files away but not their ``__pycache__``: the
    folder ``vendors/`` stays, beside the ``vendors.py`` that is back."""
    root = tmp_path / "tigerharness"
    for name in ("vendors/__init__.py", "vendors/claude/__init__.py"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("WHICH = 'the folder'\n")
    (root / "__init__.py").write_text("")
    look = [sys.executable, "-c", textwrap.dedent("""\
        import tigerharness.vendors as v
        print(v.WHICH)
        try:
            import tigerharness.vendors.claude
        except ImportError:
            pass
        """)]
    env = {"PYTHONPATH": str(tmp_path)}

    def says() -> str:
        return subprocess.run(look, env=env, capture_output=True, text=True,
                              check=True).stdout

    assert says() == "the folder\n"
    for path in (root / "vendors").rglob("*.py"):
        path.unlink()
    assert list((root / "vendors").rglob("*.pyc"))
    (root / "vendors.py").write_text("WHICH = 'the old file'\n")
    assert says() == "the old file\n"
