"""A merge can bring a name defined on both sides, and the later
definition silently stands for both: develop's bounded ``_resolved`` in
the hard-limits guard and the token check's own once did, which undid
develop's bounds, and a test defined twice drops the first one unseen.
Each module and test file defines each of its names once: a top-level
function, class or assigned name, and a method of a class. A definition
under ``if`` or ``try`` is not looked at: there two ways of defining one
name are the point. Nothing here uses a property's setter or an
``@overload`` stub, which share a name by design; one that does needs a
narrow exception here."""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _twice(source: str) -> list[str]:
    """The names *source* defines more than once, at the top or in a
    class, each with the lines it is defined on."""
    found: list[str] = []

    def walk(body: list[ast.stmt], where: str) -> None:
        seen: dict[str, int] = {}
        for node in body:
            names: list[str] = []
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                 ast.ClassDef)):
                names = [node.name]
            elif isinstance(node, ast.Assign):
                names = [t.id for t in node.targets
                         if isinstance(t, ast.Name)]
            elif (isinstance(node, ast.AnnAssign) and node.value is not None
                  and isinstance(node.target, ast.Name)):
                names = [node.target.id]
            for name in names:
                if name in seen:
                    found.append(f"{where}{name}: lines {seen[name]} and "
                                 f"{node.lineno}")
                seen.setdefault(name, node.lineno)
            if isinstance(node, ast.ClassDef):
                walk(node.body, f"{where}{node.name}.")

    walk(ast.parse(source).body, "")
    return found


def test_the_check_finds_each_kind() -> None:
    source = (
        "def f(): pass\nx = 1\nclass C:\n    def t(self): pass\n"
        "    def t(self): pass\ndef f(): pass\nx: int = 2\n")
    assert _twice(source) == ["C.t: lines 4 and 5", "f: lines 1 and 6",
                              "x: lines 2 and 7"]
    assert _twice("y: int\ny = 1\nz = 1\nz += 1\n") == []
    alternatives = (
        "try:\n    import a\nexcept ImportError:\n    a = None\n"
        "if a:\n    def g(): pass\nelse:\n    def g(): pass\n")
    assert _twice(alternatives) == []


def test_no_name_is_defined_twice() -> None:
    files = sorted([*(ROOT / "src").rglob("*.py"),
                    *(ROOT / "tests").rglob("*.py")])
    assert len(files) > 50
    twice = [f"{path.relative_to(ROOT)}: {each}" for path in files
             for each in _twice(path.read_text(encoding="utf-8"))]
    assert twice == []
