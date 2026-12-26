"""The core names no vendor, and imports no adapter (ADR 0019, section 7).

**The words.** A vendor's name in a core file's code (a name, a string, an
import) is counted; comments, docstrings and the team layout's paths
(``.claude/...``, ``CLAUDE.md``) are not. What is left is written in the
file itself, on a line of its own::

    # vendor words left: 12 (ADR 0019)

so that two branches that lower two files' counts never meet in one list.
The number is exact: lower it in the commit that takes words out. It never
goes up: vendor's code belongs in its adapter, ``vendors/<name>/``. A file
without the line has none. The files whose text has a reason to stay as it
is are in :data:`KEPT_HERE`.

**The imports.** A core file imports no adapter, by any spelling, and no
adapter imports another: ``vendors.adapter(name)`` is the way.

The small files left at old paths (``_moved.text``) are neither counted nor
held to the imports: naming the new place is all they do.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from tigerharness import _moved, vendors

SRC = Path(__file__).resolve().parents[1] / "src" / "tigerharness"

FIRST = {"claude", "anthropic", "codex", "openai", "chatgpt"}


def _pattern(listed: dict[str, vendors.Vendor]) -> re.Pattern[str]:
    """The companies and products of the first two adapters, and the name
    and folder of each one added since. Those as whole words: ``amp`` is in
    "example", and a program may be called ``agent``."""
    since = {word.lower() for name, v in listed.items()
             for word in (name, v.folder)} - FIRST
    return re.compile("|".join([*sorted(FIRST), *(
        rf"(?<![a-z]){re.escape(w)}(?![a-z])" for w in sorted(since))]), re.I)


WORD = _pattern(vendors.VENDORS)
#: A folder's name, so with no word before its dot (``vendors.claude``).
LAYOUT = re.compile(r"(?<!\w)\.claude(?=[/\"' ]|$)|CLAUDE\.md", re.I)
LINE = re.compile(r"^# vendor words left: (\d+) \(ADR 0019\)$", re.M)

#: Counts kept here, not in the file: they are copied into teams,
#: which know a shipped version by its hash. ``stop_check.py``'s two
#: stay: the variable Claude Code gives its hooks, and the plan's name in the
#: message. Splitting a file that must run alone costs more than they do.
KEPT_HERE = {"hard_limits.py": 18, "board_watch.py": 16, "stop_check.py": 2}
#: A guard file that moved, and is only ever imported: its small file is
#: this text, not ``_moved.py``'s, which is not a guarded file.
IMPORTED_ONLY = {"billing.py": '''\
"""Moved to ``vendors/claude/billing.py`` (ADR 0019, section 6)."""
import sys

from tigerharness.vendors.claude import billing

sys.modules[__name__] = billing
'''}
#: All the words there were when these lines were written. A sum past this
#: means that somebody raised one; below it, whoever reviews a branch
#: watches for a line that goes up.
AT_THE_START = 691

#: The file with the list of adapters.
LIST = "vendors/__init__.py"
ADAPTERS = {v.folder for v in vendors.VENDORS.values()}
#: It moved into its adapter, and is counted no more.
del KEPT_HERE["board_watch.py"]


def words(source: str) -> int:
    """The vendor words in *source*'s code."""
    tree = ast.parse(source)
    docs = {id(node.body[0].value) for node in ast.walk(tree)
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                                 ast.AsyncFunctionDef))
            and node.body and isinstance(node.body[0], ast.Expr)}
    said: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant):
            if isinstance(node.value, str) and id(node) not in docs:
                said.append(node.value)
        elif isinstance(node, ast.Name):
            said.append(node.id)
        elif isinstance(node, ast.Attribute):
            said.append(node.attr)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                               ast.ClassDef)):
            said.append(node.name)
        elif isinstance(node, (ast.arg, ast.keyword)):
            said.append(node.arg or "")
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            said += [a.name for a in node.names]
            said.append(getattr(node, "module", None) or "")
    return sum(len(WORD.findall(LAYOUT.sub("", text))) for text in said)


def is_small_file(path: Path, source: str) -> bool:
    """Whether *path* is exactly what a moved module leaves behind."""
    if IMPORTED_ONLY.get(path.relative_to(SRC).as_posix()) == source:
        return True
    new = re.search(r'stand_in\(globals\(\), "([^"]+)"\)\n\Z', source)
    old = path.relative_to(SRC).as_posix()
    return new is not None and source == _moved.text(old, new[1])


def core() -> dict[str, str]:
    """Each core file's source, by its path in the package."""
    found = {}
    for path in sorted(SRC.rglob("*.py")):
        parts = path.relative_to(SRC).parts
        source = path.read_text(encoding="utf-8")
        if not ((parts[0] == "vendors" and len(parts) > 2)
                or is_small_file(path, source)):
            found["/".join(parts)] = source
    return found


def _without_the_list(source: str) -> str:
    """The list of adapters names every vendor, and grows by one line for
    each new one."""
    tree = ast.parse(source)
    tree.body = [node for node in tree.body
                 if not (isinstance(node, ast.AnnAssign)
                         and isinstance(node.target, ast.Name)
                         and node.target.id == "VENDORS")]
    return ast.unparse(tree)


def count_problems(files: dict[str, str]) -> list[str]:
    found, total = [], 0
    for name, source in files.items():
        lines = [int(n) for n in LINE.findall(source)]
        want = KEPT_HERE.get(name, lines[0] if lines else 0)
        have = words(_without_the_list(source) if name == LIST else source)
        total += have
        if len(lines) > 1 or (lines and name in KEPT_HERE):
            found.append(f"{name}: one place for its count")
        elif have > want:
            found.append(
                f"{name}: {have} vendor words, {want} allowed: what names a "
                f"vendor goes into its adapter, vendors/<name>/")
        elif have < want:
            found.append(f"{name}: {have} vendor words left, not {want}: "
                         f"lower its count")
    if total > AT_THE_START:
        found.append(f"{total} vendor words in the core, more than the "
                     f"{AT_THE_START} there were at the start")
    return found


def imports(name: str, source: str) -> set[str]:
    """Every module *source*, the package's file *name*, imports or may
    import (``from a import b`` counts as ``a`` and ``a.b``), and every
    module of ``vendors`` that a string names."""
    package = ["tigerharness", *name.split("/")[:-1]]
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = (package[:len(package) - node.level + 1]
                    if node.level else [])
            module = ".".join([*base, *filter(None, [node.module])])
            found |= {module, *(f"{module}.{a.name}" for a in node.names)}
        elif (isinstance(node, ast.Constant) and isinstance(node.value, str)
              and (said := re.search(r"\bvendors\.(\w+)", node.value))):
            found.add(f"tigerharness.{said[0]}")
    return found


def adapter_of(module: str) -> str | None:
    parts = module.split(".")
    return (parts[2] if parts[:2] == ["tigerharness", "vendors"]
            and len(parts) > 2 and parts[2] in ADAPTERS else None)


def import_problems(files: dict[str, str]) -> list[str]:
    return [f"{name} imports {module}"
            for name, source in files.items()
            for module in sorted(imports(name, source))
            if adapter_of(module) not in (None, *(
                name.split("/")[1:2] if name.startswith("vendors/") else ()))]


def test_the_core_names_no_vendor_it_did_not_name():
    assert count_problems(core()) == []


def test_the_files_whose_count_is_kept_here_exist():
    assert set(KEPT_HERE) <= set(core())


def test_no_core_file_imports_an_adapter():
    assert import_problems(core()) == []


def test_no_adapter_imports_another():
    files = {p.relative_to(SRC).as_posix(): p.read_text(encoding="utf-8")
             for folder in ADAPTERS
             for p in (SRC / "vendors" / folder).rglob("*.py")}
    assert len(files) > 2
    assert import_problems(files) == []


# ------------------------------------------------------ planted breaks


@pytest.mark.parametrize("code, count", [
    ('x = "ask claude"', 1),
    ("claude_bin = 1", 1),
    ("def run_codex(openai_key): pass", 2),
    ("f(anthropic=1)", 1),
    ("from x.claude_p import y", 1),
    ("a.ChatGPT", 1),
    ('load(".vendors.claude")', 1),
    ('f"{a} Claude {b}"', 1),
    ("# claude", 0),
    ('"""Claude."""\ndef f():\n    """Codex."""', 0),
    ('p = ".claude/agents"\nq = "CLAUDE.md"\nr = root / ".claude"', 0),
])
def test_what_counts(code, count):
    assert words(code) == count


def test_a_count_that_grew_fails():
    line = "# vendor words left: 1 (ADR 0019)\n"
    assert count_problems({"a.py": line + "claude = 1"}) == []
    assert "2 vendor words, 1 allowed" in count_problems(
        {"a.py": line + "claude = codex"})[0]
    assert "1 vendor words, 0 allowed" in count_problems(
        {"a.py": "claude = 1"})[0]


def test_a_count_that_was_not_lowered_fails():
    line = "# vendor words left: 2 (ADR 0019)\n"
    assert "lower its count" in count_problems({"a.py": line + "claude"})[0]
    assert "one place" in count_problems({"a.py": line * 2})[0]
    assert "one place" in count_problems({"stop_check.py": line})[0]


def test_a_new_vendors_name_counts_as_a_whole_word():
    found = _pattern({"amp": vendors.Vendor("amp", "amp", "agent")}).findall
    assert found("an example agent") == []
    assert found("amp_bin Amp claude_p") == ["amp", "Amp", "claude"]


def test_a_new_vendor_is_one_line_in_the_list():
    line = "# vendor words left: 1 (ADR 0019)\nx = 'claude'\n"
    listed = "VENDORS: dict = {'claude': 1, 'codex': 2}\n"
    assert count_problems({LIST: line + listed}) == []
    assert "3 vendor words" in count_problems({"a.py": line + listed})[0]
    assert "2 vendor words" in count_problems(
        {LIST: line + listed + "y = 'codex'"})[0]


def test_a_raised_line_shows_in_the_sum():
    n = AT_THE_START + 1
    source = f"# vendor words left: {n} (ADR 0019)\nx = '{'codex ' * n}'"
    assert [p for p in count_problems({"a.py": source}) if "at the start" in p]


@pytest.mark.parametrize("name, code", [
    ("a.py", "import tigerharness.vendors.claude"),
    ("a.py", "from tigerharness.vendors import claude"),
    ("a.py", "from tigerharness.vendors.codex import ADAPTER"),
    ("a.py", "from .vendors.claude import limits"),
    ("a.py", "def f():\n    from .vendors import codex"),
    ("journal/a.py", "from ..vendors import claude"),
    ("journal/a.py", 'load("tigerharness.vendors.claude.cost")'),
    ("a.py", 'import_module(".vendors.claude", "tigerharness")'),
    ("vendors/a.py", "from . import claude"),
    ("shims/a.py", "from ..vendors.claude import limits"),
    ("vendors/codex/a.py", "from ..claude import limits"),
    ("vendors/codex/a.py", "from tigerharness.vendors.claude import limits"),
])
def test_an_adapter_imported_fails(name, code):
    assert len(import_problems({name: code})) >= 1


@pytest.mark.parametrize("name, code", [
    ("a.py", "from .vendors import adapter"),
    ("a.py", "from tigerharness.vendors.answers import Adapter"),
    ("vendors/claude/a.py", "from .limits import limits"),
    ("vendors/claude/a.py", "from tigerharness import billing"),
])
def test_what_may_be_imported(name, code):
    assert import_problems({name: code}) == []


def test_a_small_file_is_known_by_its_whole_text(tmp_path):
    text = _moved.text("old.py", "vendors/claude/old.py")
    assert is_small_file(SRC / "old.py", text)
    assert not is_small_file(SRC / "old.py", "import claude\n" + text)
    assert not is_small_file(SRC / "journal" / "old.py", text)


def test_the_billing_checks_small_file_is_known_by_its_whole_text():
    text = IMPORTED_ONLY["billing.py"]
    assert is_small_file(SRC / "billing.py", text)
    assert not is_small_file(SRC / "billing.py", text + "x = 1\n")
    assert not is_small_file(SRC / "other.py", text)
