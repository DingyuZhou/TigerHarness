"""The small file a module leaves at its old path (ADR 0019, section 6).

A new version changes the code under a running team: installed units, hook
commands and open worker sessions name files by their old path. So a file
that moves leaves a small one behind, whose whole text is :func:`text`::

    python -c "from tigerharness import _moved; print(_moved.text(
        'web_check.py', 'vendors/claude/web_check.py'), end='')" > ...

It works for each way in:

- **imported** (``from tigerharness import web_check``): the importer gets
  the new module itself, the same object, so a test's stand-in or a flag
  set through either name is seen through both;
- **started by its path** (``python -I .../web_check.py``, a hook): the new
  file runs in its place, as ``__main__``;
- **loaded by its path** (``spec_from_file_location`` and
  ``exec_module``): the new file's names land in the module being loaded.

The last two go by the files' places alone and import nothing of
tigerharness: under ``-I`` that could be another copy of it, or none. A
hook whose new file is gone, or whose way to it is broken, exits 2, as ``python`` does for a missing
file: Claude Code blocks the call then, where any other failure lets it
through.

This file is loaded by its path as well: standard library only.
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

_TEXT = '''\
"""Moved to ``{new}`` (ADR 0019, section 6)."""
import importlib.util
import pathlib
import sys

try:
    _root = pathlib.Path(__file__).parents[{up}]
    _spec = importlib.util.spec_from_file_location(
        f"{{_root.name}}._moved", _root / "_moved.py")
    _moved = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_moved)
    _stand_in = _moved.stand_in
except Exception as exc:
    if __name__ != "__main__":
        raise
    print(f"tigerharness: {{type(exc).__name__}}: {{exc}}", file=sys.stderr)
    sys.exit(2)
_stand_in(globals(), "{new}")
'''


def text(old: str, new: str) -> str:
    """The small file for *old*, whose code is now in *new* (both relative
    to the ``tigerharness`` folder)."""
    return _TEXT.format(new=new, up=old.count("/"))


def stand_in(namespace: dict[str, Any], new: str) -> None:
    """Be *new* for whoever loads the old file, whose globals are
    *namespace* (module docstring)."""
    root = Path(__file__).parent
    old = Path(namespace["__file__"]).relative_to(root)
    name = namespace["__name__"]
    loading = sys.modules.get(name)
    if (name == ".".join((root.name, *old.with_suffix("").parts))
            and loading is not None and vars(loading) is namespace):
        # import hands out whatever stands here once this file has run.
        sys.modules[name] = importlib.import_module(
            ".".join((root.name, *Path(new).with_suffix("").parts)))
        return
    path = root / new
    try:
        source = path.read_bytes()
    except OSError as exc:
        if name != "__main__":
            raise
        print(f"tigerharness: {path}: {exc.strerror}", file=sys.stderr)
        sys.exit(2)
    namespace["__file__"] = str(path)
    exec(compile(source, str(path), "exec", dont_inherit=True), namespace)
