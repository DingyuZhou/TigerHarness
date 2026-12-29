"""Moved to ``vendors/claude/worker_session.py`` (ADR 0019, section 6)."""
import importlib.util
import pathlib
import sys

try:
    _root = pathlib.Path(__file__).parents[0]
    _spec = importlib.util.spec_from_file_location(
        f"{_root.name}._moved", _root / "_moved.py")
    _moved = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_moved)
    _stand_in = _moved.stand_in
except Exception as exc:
    if __name__ != "__main__":
        raise
    print(f"tigerharness: {type(exc).__name__}: {exc}", file=sys.stderr)
    sys.exit(2)
_stand_in(globals(), "vendors/claude/worker_session.py")
