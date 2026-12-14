"""CI guard: every link in the docs goes somewhere.

``test_docs_refs_guard`` checks plain-text mentions of ``docs/*.md``. This
one follows Markdown links: the file must exist and, when the link names a
section, so must that heading. Links to this repo's own pages on GitHub are
followed into the working tree, because the README is also the PyPI page and
has to use them: a relative link goes nowhere there. Last, the ADRs that
ADR 0014 replaced have to say so.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
_GITHUB = "https://github.com/DingyuZhou/TigerHarness/"
_LINK = re.compile(
    r"""\]\(\s*<?([^)\s>]+)>?(?:\s+(?:"[^"]*"|'[^']*'))?\s*\)""")
#: ``[name]: target``, what a ``[text][name]`` link points at.
_LINK_REF = re.compile(r"^ {0,3}\[[^\]^][^\]]*\]:\s*<?([^\s>]+)", re.M)
_FENCE = re.compile(r"^\s*(```+(?=[^`]*$)|~~~+)")
#: A code span, which may run over a line end but not over a blank line.
_CODE = re.compile(r"(?<!`)(`+)(?!`)(?:(?!\n\s*\n).)+?(?<!`)\1(?!`)", re.S)


def _prose(text: str) -> list[str]:
    """The lines outside fenced code blocks."""
    lines, fence = [], None
    for line in text.splitlines():
        mark = _FENCE.match(line)
        if mark and fence is None:
            fence = mark.group(1)
        elif fence and re.match(rf"^\s*{fence}{fence[0]}*\s*$", line):
            fence = None
        elif fence is None:
            lines.append(line)
    return lines


def _links(text: str) -> list[str]:
    body = _CODE.sub("``", "\n".join(_prose(text)))
    return _LINK.findall(body) + _LINK_REF.findall(body)


def _anchors(text: str) -> set[str]:
    """The ids GitHub gives a page's headings."""
    seen: dict[str, int] = {}
    out = set()
    for line in _prose(text):
        m = re.match(r"^#{1,6}\s+(.*?)\s*#*\s*$", line)
        if not m:
            continue
        title = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", m.group(1))
        slug = re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-")
        n = seen.get(slug, 0)
        seen[slug] = n + 1
        out.add(f"{slug}-{n}" if n else slug)
    return out


def _target(link: str, page: Path) -> tuple[Path, str] | None:
    """The file in this repo *link* names and its section, or None for a
    link that leaves the repo."""
    path, _, anchor = link.partition("#")
    if path.startswith(_GITHUB):
        m = re.match(r"(?:blob|tree)/main/(.*)$", path[len(_GITHUB):])
        return (_REPO_ROOT / m.group(1), anchor) if m else None
    if re.match(r"[a-z][a-z0-9+.-]*:", path):
        return None
    return (page.parent / path if path else page), anchor


def broken_links(page: Path) -> list[str]:
    """The links of *page* that name a missing file or heading."""
    bad = []
    for link in _links(page.read_text(encoding="utf-8")):
        found = _target(link, page)
        if found is None:
            continue
        target, anchor = found
        if not target.exists():
            bad.append(link)
        elif anchor and anchor not in _anchors(
                target.read_text(encoding="utf-8")):
            bad.append(link)
    return bad


def _pages() -> list[Path]:
    pages = [_REPO_ROOT / "README.md", _REPO_ROOT / "CONTRIBUTING.md"]
    for folder in ("docs", "examples", "src"):
        pages += sorted((_REPO_ROOT / folder).rglob("*.md"))
    return pages


@pytest.mark.parametrize(
    "page", _pages(), ids=lambda p: str(p.relative_to(_REPO_ROOT)))
def test_every_link_goes_somewhere(page):
    assert broken_links(page) == []


def test_readme_links_work_on_pypi():
    relative = [
        link for link in _links(
            (_REPO_ROOT / "README.md").read_text(encoding="utf-8"))
        if not link.startswith("https://")
    ]
    assert relative == [], "PyPI shows the README: use full https:// links"


def wrapped_lines(text: str) -> list[str]:
    """The lines of *text* that go on from the line before: not a heading's
    first line, a list item, a table row or code."""
    lines = _prose(text)
    return [
        line for before, line in zip(lines, lines[1:])
        if before.strip() and not before.startswith("#") and line.strip()
        and not re.match(r"\s*(\||- |\d+\. )", line)
    ]


def test_wrapped_lines_are_told_from_lists_tables_and_code():
    assert wrapped_lines(
        "## Head\ntext\n\n- a\n  - b\n1. c\n\n| d | e |\n|---|---|\n\n"
        "```\none\ntwo\n```\n") == []
    assert wrapped_lines("one\ntwo\n\n- a\n  b\n") == ["two", "  b"]


def test_release_notes_can_be_pasted_into_a_github_release():
    """There a relative link goes nowhere, and a line end inside a
    paragraph shows as a line break."""
    page = (_REPO_ROOT / "docs" / "migrating-to-0.7.md").read_text(
        encoding="utf-8")
    _, found, notes = page.partition("\n## Release notes")
    assert found and _links(notes)
    assert [x for x in _links(notes) if not x.startswith("https://")] == []
    assert wrapped_lines(notes) == [], (
        "keep each paragraph and list item on one line")


def test_the_guard_sees_a_broken_link(tmp_path):
    (tmp_path / "there.md").write_text("# A `b` & c!\n## Twice\n## Twice\n")
    page = tmp_path / "page.md"
    good = ["there.md", "there.md#a-b--c", "there.md#twice-1", "#here",
            "https://example.com/x#y", _GITHUB + "issues",
            _GITHUB + "blob/main/README.md"]
    bad = ["gone.md", "there.md#twice-2", "#nowhere",
           _GITHUB + "blob/main/gone.md"]
    page.write_text(
        "# Here\n"
        + "\n".join(f"[x]({link})" for link in good + bad)
        + "\n`[x](in-code.md)`\n```\n[x](in-a-block.md)\n# Not here\n```\n")
    assert broken_links(page) == bad


@pytest.mark.parametrize("text", [
    "Run `one\ntwo` first, then see [x](gone.md) or `other`.\n",
    "See [the timer][t].\n\n[t]: gone.md\n",
    "```x``` is inline.\n\n[x](gone.md)\n",
    "[x](gone.md 'title')\n",
    "One ` alone.\n\n[x](gone.md) and ` another.\n",
    "````\n```\n````\n[x](gone.md)\n",
])
def test_the_guard_sees_a_broken_link_however_it_is_written(text, tmp_path):
    page = tmp_path / "page.md"
    page.write_text(text)
    assert broken_links(page) == ["gone.md"]


@pytest.mark.parametrize(
    "number", ["0002", "0004", "0006", "0007", "0008", "0010", "0012", "0013"])
def test_an_adr_that_0014_replaced_says_so(number):
    (page,) = (_REPO_ROOT / "docs" / "adr").glob(f"{number}-*.md")
    head = page.read_text(encoding="utf-8").split("\n## ", 1)[0]
    assert re.search(r"status:?\**:?\s.*superseded by", head, re.I | re.S)
    assert "0014-slim-harness-for-a-strong-model.md" in head
