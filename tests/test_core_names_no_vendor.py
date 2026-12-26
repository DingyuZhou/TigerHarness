"""The core names no vendor, and imports no adapter (ADR 0019, section 7).

**The words.** A vendor's name in a core file's code (a name, a string, an
import) fails; what is one vendor's goes into its adapter,
``vendors/<name>/``. Comments, docstrings and the team layout's paths
(``layout.py``'s: ``.claude/agents``, not ``.claude/settings.json``) do not
count. What may name one, each with its reason, is written here and in the
ADR: :data:`WHOLE_FILES`, :data:`PHRASES` and :data:`IN_THE_LIST`. A new line
there needs a reason that holds for good.

**The imports.** A core file imports no adapter, by any spelling, and no
adapter imports another: ``vendors.adapter(name)`` is the way.

The small files left at old paths (``_moved.text``) are neither counted nor
held to the imports: naming the new place is all they do.
"""
from __future__ import annotations

import ast
import re
from collections.abc import Sequence
from pathlib import Path

import pytest

from tigerharness import _moved, layout, vendors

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
#: The team's folders, whatever vendor it runs on.
LAYOUT = re.compile("(?:%s)(?![\\w-])" % "|".join(re.escape(path) for path in (
    layout.AGENTS, layout.NOTEBOOKS, layout.LOCAL_NOTEBOOKS, layout.SKILLS)))

#: Files that may name vendors anywhere.
WHOLE_FILES = {
    "hard_limits.py": "the guard: its rules are also about starting "
                      "`claude` or `codex` past it, whoever does it",
    "team_text.py": "what every team's files say: what a thing is called in "
                    "each vendor's tool. Text only (a test below)",
}
#: Words that stay, by file: none may be gone from it.
PHRASES = {
    # Installed units keep their names.
    "drive_timer.py": ("claude-drive-",),
    "schedule.py": ("claude-schedule-",),
    # The variable Claude Code gives its hooks, the plan's name in the
    # message, and Claude's pause file in a team on another vendor. It is copied into teams and runs alone: splitting it costs
    # more than they do.
    "stop_check.py": ("CLAUDE_PROJECT_DIR", "the Claude plan",
                      ".usage-pause-claude.json"),
}
#: The file with the list of adapters, and what may name vendors in it: the
#: list, the default vendor, and two public names from before the list.
LIST = "vendors/__init__.py"
IN_THE_LIST = {"VENDORS", "DEFAULT_VENDOR", "CLAUDE_BACKEND", "CODEX_BACKEND"}
ADAPTERS = {v.folder for v in vendors.VENDORS.values()}

#: A guard file that moved, and is only ever imported: its small file is
#: this text, not ``_moved.py``'s, which is not a guarded file.
IMPORTED_ONLY = {"billing.py": '''\
"""Moved to ``vendors/claude/billing.py`` (ADR 0019, section 6)."""
import sys

from tigerharness.vendors.claude import billing

sys.modules[__name__] = billing
'''}

def words(source: str, but: Sequence[str] = ()) -> int:
    """The vendor words in *source*'s code, without the phrases *but*."""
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
            elif isinstance(node.value, bytes):
                said.append(node.value.decode("latin-1"))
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
            said += [n for a in node.names for n in (a.name, a.asname or "")]
            said.append(getattr(node, "module", None) or "")
    found = 0
    for text in said:
        for phrase in but:
            text = text.replace(phrase, "")
        found += len(WORD.findall(LAYOUT.sub("", text)))
    return found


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
    """The list's file without :data:`IN_THE_LIST`."""
    tree = ast.parse(source)

    def named(node: ast.stmt) -> set[str]:
        targets = (node.targets if isinstance(node, ast.Assign) else
                   [node.target] if isinstance(node, ast.AnnAssign) else [])
        return {t.id for t in targets if isinstance(t, ast.Name)}

    tree.body = [node for node in tree.body if not named(node) & IN_THE_LIST]
    return ast.unparse(tree)


def word_problems(files: dict[str, str]) -> list[str]:
    found = []
    for name, source in files.items():
        if name in WHOLE_FILES:
            continue
        have = words(_without_the_list(source) if name == LIST else source,
                     PHRASES.get(name, ()))
        if have:
            found.append(f"{name}: {have} vendor words: what names a vendor "
                         f"goes into its adapter, vendors/<name>/")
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


def small_files() -> set[str]:
    """The modules at old paths: each hands out an adapter's."""
    return {".".join(("tigerharness", *path.relative_to(SRC)
                      .with_suffix("").parts))
            for path in SRC.rglob("*.py")
            if is_small_file(path, path.read_text(encoding="utf-8"))}


def import_problems(files: dict[str, str]) -> list[str]:
    return [f"{name} imports {module}"
            for name, source in files.items()
            for module in sorted(imports(name, source))
            if adapter_of(module) not in (None, *(
                name.split("/")[1:2] if name.startswith("vendors/") else ()))]


def test_the_core_names_no_vendor():
    assert word_problems(core()) == []


def test_what_may_name_one_is_still_there():
    files = core()
    assert set(WHOLE_FILES) <= set(files)
    assert [phrase for name, phrases in PHRASES.items() for phrase in phrases
            if words(files[name]) == words(files[name], [phrase])] == []
    assert all(re.search(rf"^{name}\b", files[LIST], re.M)
               for name in IN_THE_LIST)


def test_the_teams_text_is_text_only():
    """A file whose words nobody counts holds nothing that could act on
    them."""
    tree = ast.parse(core()["team_text.py"])
    kinds = {type(node) for stmt in tree.body
             if not isinstance(stmt, ast.ImportFrom)
             for node in ast.walk(stmt.value)}
    assert kinds <= {ast.Constant, ast.Tuple, ast.BinOp, ast.Add, ast.Name,
                     ast.Load}
    assert [stmt.module for stmt in tree.body
            if isinstance(stmt, ast.ImportFrom)] == ["__future__"]


def test_no_core_file_imports_an_adapter():
    assert import_problems(core()) == []


def test_no_core_file_takes_the_way_through_an_old_path():
    old = small_files()
    assert "tigerharness.worker" in old
    assert [f"{name} imports {module}" for name, source in core().items()
            for module in sorted(imports(name, source) & old)] == []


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
    ("import x as codex", 1),
    ("from x import y as claude", 1),
    ('x = b"claude"', 1),
    ("# claude", 0),
    ('"""Claude."""\ndef f():\n    """Codex."""', 0),
    ('p = ".claude/agents"\nq = "in .claude/agent-memory-local/x"', 0),
    ('p = ".claude/settings.json"', 1),
    ('p = ".claude/skills-of-claude"', 2),
    ('q = "CLAUDE.md"\nr = root / ".claude"', 2),
])
def test_what_counts(code, count):
    assert words(code) == count


def test_a_word_fails_in_any_file_but_those_named():
    assert "a.py: 2 vendor words" in word_problems({"a.py": "claude = codex"})[0]
    assert word_problems({"a.py": "x = 1", "hard_limits.py": "claude = 1"}) == []


def test_a_phrase_that_stays_covers_itself_alone():
    unit = 'UNIT_PREFIX = "claude-drive-"\n'
    assert word_problems({"drive_timer.py": unit}) == []
    assert "1 vendor words" in word_problems({"schedule.py": unit})[0]
    assert "1 vendor words" in word_problems(
        {"drive_timer.py": unit + 'x = "claude"'})[0]


def test_a_new_vendors_name_counts_as_a_whole_word():
    found = _pattern({"amp": vendors.Vendor("amp", "amp", "agent")}).findall
    assert found("an example agent") == []
    assert found("amp_bin Amp claude_p") == ["amp", "Amp", "claude"]


def test_only_the_list_itself_may_name_vendors_in_its_file():
    listed = ("VENDORS: dict = {'claude': 1, 'codex': 2}\n"
              "DEFAULT_VENDOR = 'claude'\n")
    assert word_problems({LIST: listed}) == []
    assert "3 vendor words" in word_problems({"a.py": listed})[0]
    assert "2 vendor words" in word_problems(
        {LIST: listed + "y = 'codex'\nif x == 'claude': pass"})[0]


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
