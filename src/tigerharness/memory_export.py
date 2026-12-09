"""``tigerharness memory export``: tiger-memory stores to native notebooks.

ADR 0014 replaces tiger-memory with Claude Code's own agent memory: one
folder per persona, ``.claude/agent-memory/<Name>/``, whose ``MEMORY.md``
loads at session start. This is the one-time move of each persona's
tiger-memory store into such a folder::

    tigerharness memory export [--team-dir D] [--persona N]... [--out DIR]
                               [--dry-run] [--format text|json]

It reads ``memories/<N>/journal/{must_remember,skills,topics}.md`` and
nothing else there: not ``*.forgotten.md``, ``.state.json``,
``briefing/`` or staging folders. For each persona it writes
``<out>/<N>/`` (default out ``<team>/.claude/agent-memory``):

- ``MEMORY.md``: a provenance header (date, source, counts, "uncurated:
  review before trusting"), the Operator directives inline (must-remember
  entries of kind ``operator_explicit``, or the legacy ``owner_explicit``),
  most repeated first, up to :data:`DIRECTIVE_CAP` lines, then one index
  line per note file;
- ``must-remember.md``: every must-remember entry, grouped by kind;
- ``skills.md``: every skill, with the situation it is for;
- ``topic-<slug>.md``: one file per topic, its dated body as stored.

Each note file carries the frontmatter the hand-seeded trial notebooks
use (``name``, ``description``, ``metadata.type``). The export is
mechanical and deterministic for a given store and date: no model call,
no network.

**Never overwrites.** A persona folder that exists and is not empty is
skipped and reported; every file is created with ``O_EXCL``, and
``MEMORY.md`` last, so a write that fails part-way leaves no index that
would load half a notebook.

The store format is read here with PyYAML directly: the
``tiger_memory`` package that wrote it was deleted in phase 6, and the
export keeps working for teams that move after it is gone.

Exit codes: 0 every persona exported, skipped or empty; 1 ``memories/``,
a store or a persona folder could not be read or written (the rest is
still exported, and the bad one is named); 2 a usage error or PyYAML
missing.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import logging
import os
import re
import sys
import textwrap
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("tigerharness.memory_export")

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2

#: What Claude Code loads of a ``MEMORY.md`` at session start: the first
#: 200 lines or 25 KB, whichever comes first. The byte bound is taken as
#: 25,000 so the warning errs early.
MEMORY_MAX_LINES = 200
MEMORY_MAX_BYTES = 25_000
#: Most Operator directives written inline in ``MEMORY.md``, one line
#: each; the rest are in ``must-remember.md`` only, with a warning.
DIRECTIVE_CAP = 120

#: Persona names that may become a folder name (the same alphabet
#: ``init`` uses for native agent files).
_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")

# The store file format (tigerharness 0.6.x, tiger_memory.bounded_store):
# entries separated by a whole line holding the sentinel; a body line that
# equals the sentinel is written with a leading backslash.
_ENTRY_SEP = "<!-- tiger-memory-entry -->"
_SEP_LINE_RE = re.compile(rf"(?m)^{re.escape(_ENTRY_SEP)}[ \t]*$\n?")
_SEP_ESCAPE = "\\"
_DELIM = "---"

STORE_MUST_REMEMBER = "must_remember"
STORE_SKILLS = "skills"
STORE_TOPICS = "topics"
STORES = (STORE_MUST_REMEMBER, STORE_SKILLS, STORE_TOPICS)

KIND_OPERATOR = "operator_explicit"
#: Known kinds in the order ``must-remember.md`` lists them: (kind, what
#: one entry is called, section heading).
_KINDS = (
    (KIND_OPERATOR, ("Operator directive", "Operator directives"),
     "Operator directives"),
    ("preference", ("preference", "preferences"), "Preferences"),
    ("decision", ("decision", "decisions"), "Decisions"),
    ("incident", ("incident", "incidents"), "Incidents"),
)
#: Read-side renames, as tiger-memory applied them on load.
_LEGACY_KINDS = {"owner_explicit": KIND_OPERATOR}

_SLUG_MAX = 80


# ---------------------------------------------------------------------------
# Reading the stores
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Entry:
    """One store entry, reduced to what a notebook shows.

    ``kind`` and ``repeat_count`` are must-remember fields; ``name``,
    ``trigger``, ``procedure`` and ``usage_count`` skill fields; ``name``,
    ``slug``, ``summary`` and ``touch_count`` topic fields. Dates are the
    stored ISO strings.
    """
    id: str
    text: str
    created_at: str = ""
    last_used: str = ""
    source: str = ""
    kind: str = ""
    repeat_count: int = 1
    name: str = ""
    trigger: str = ""
    procedure: str = ""
    usage_count: int = 0
    slug: str = ""
    summary: str = ""
    touch_count: int = 1


@dataclass
class StoreRead:
    """What one store file held: its entries, and blocks that could not
    be read as entries."""
    entries: list[Entry] = field(default_factory=list)
    skipped: int = 0
    replaced_bytes: bool = False


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (_dt.date, _dt.datetime)):
        return value.isoformat()
    return str(value)


def _int(value: Any, default: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _unescape(body: str) -> str:
    return "\n".join(
        line[len(_SEP_ESCAPE):]
        if line.startswith(_SEP_ESCAPE)
        and line[len(_SEP_ESCAPE):].strip() == _ENTRY_SEP
        else line
        for line in body.split("\n")
    )


def _parse_block(block: str, yaml: Any) -> tuple[dict, str] | None:
    """Split one entry block into its frontmatter dict and body, or None
    when the block has no parseable frontmatter."""
    lines = block.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != _DELIM:
        return None
    end = next((i for i in range(1, len(lines))
                if lines[i].rstrip("\r\n") == _DELIM), None)
    if end is None:
        return None
    try:
        data = yaml.safe_load("".join(lines[1:end]))
    except yaml.YAMLError:
        return None
    if not isinstance(data, dict):
        return None
    body = "".join(lines[end + 1:]).removeprefix("\n")
    return data, _unescape(body.rstrip("\n"))


def _entry(store: str, fm: dict, body: str) -> Entry | None:
    """The entry a block describes, or None when it has nothing to show."""
    base = {
        "id": _text(fm.get("id")),
        "text": body.strip(),
        "created_at": _text(fm.get("created_at")),
        "last_used": _text(fm.get("last_used")),
        "source": _text(fm.get("source")),
    }
    if store == STORE_MUST_REMEMBER:
        if not base["text"]:
            return None
        kind = _text(fm.get("kind")) or "preference"
        return Entry(**base, kind=_LEGACY_KINDS.get(kind, kind),
                     repeat_count=_int(fm.get("repeat_count"), 1))
    if store == STORE_SKILLS:
        entry = Entry(**base, name=_text(fm.get("name")).strip(),
                      trigger=_text(fm.get("trigger")).strip(),
                      procedure=_text(fm.get("procedure")).strip(),
                      usage_count=_int(fm.get("usage_count"), 0))
        return entry if (entry.name or entry.procedure or entry.text) else None
    entry = Entry(**base, name=_text(fm.get("name")).strip(),
                  slug=_text(fm.get("slug")).strip(),
                  summary=_text(fm.get("summary")).strip(),
                  touch_count=_int(fm.get("touch_count"), 1))
    return entry if (entry.name or entry.slug or entry.text) else None


def read_store(path: Path, store: str, yaml: Any) -> StoreRead:
    """Read one store file. A missing file is an empty store; an
    unreadable one raises OSError. Non-UTF-8 bytes are replaced, as
    tiger-memory's own loader did, and flagged."""
    result = StoreRead()
    if not path.exists():
        return result
    text = path.read_bytes().decode("utf-8", errors="replace")
    result.replaced_bytes = "�" in text
    if not text.strip():
        return result
    for block in _SEP_LINE_RE.split(text):
        parsed = _parse_block(block.lstrip("\n"), yaml)
        entry = _entry(store, *parsed) if parsed else None
        if entry is None:
            result.skipped += 1
        else:
            result.entries.append(entry)
    return result


# ---------------------------------------------------------------------------
# Rendering the notebook
# ---------------------------------------------------------------------------

def _one_line(text: str) -> str:
    return " ".join(text.split())


def _day(iso: str) -> str:
    return iso[:10]


def _times(n: int) -> str:
    return "once" if n == 1 else f"{n} times"


def _span(entry: Entry) -> str:
    first, last = _day(entry.created_at), _day(entry.last_used)
    if first and last and first != last:
        return f"{first} to {last}"
    return first or last or "undated"


def _ordered(entries: list[Entry], *keys: tuple[Callable[[Entry], Any], bool],
             ) -> list[Entry]:
    """Sort by *keys* (key function, descending?), the first most
    significant; ties fall back to the entry id, so the order never
    depends on the store's own order."""
    out = sorted(entries, key=lambda e: e.id)
    for key, descending in reversed(keys):
        out.sort(key=key, reverse=descending)
    return out


def _frontmatter(yaml: Any, name: str, description: str, kind: str) -> str:
    data = {"name": name, "description": _one_line(description),
            "metadata": {"type": kind}}
    text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True,
                          default_flow_style=False, width=1_000_000)
    return f"{_DELIM}\n{text}{_DELIM}\n"


def _paragraph(text: str) -> list[str]:
    """*text* wrapped at 96 columns, as the hand-seeded notebooks are, never
    inside a `code span`."""
    held = re.sub(r"`[^`]*`", lambda m: m.group(0).replace(" ", "\0"), text)
    return [line.replace("\0", " ") for line in textwrap.wrap(
        held, width=96, break_on_hyphens=False, break_long_words=False)]


def _slug(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")
    return slug[:_SLUG_MAX].rstrip("-") or "untitled"


def _count(n: int, singular: str, plural: str | None = None) -> str:
    return f"{n} {singular if n == 1 else (plural or singular + 's')}"


@dataclass
class Notebook:
    """The files of one persona's notebook, in write order (``MEMORY.md``
    last), plus what rendering them found."""
    files: dict[str, str]
    counts: dict[str, int]
    warnings: list[str]

    @property
    def memory_md(self) -> str:
        return self.files["MEMORY.md"]


def render_notebook(
    persona: str, stores: dict[str, list[Entry]], *, today: str, yaml: Any,
) -> Notebook:
    """Render *persona*'s notebook from its store entries."""
    must = stores.get(STORE_MUST_REMEMBER, [])
    skills = stores.get(STORE_SKILLS, [])
    topics = stores.get(STORE_TOPICS, [])
    directives = _most_repeated([e for e in must if e.kind == KIND_OPERATOR])
    source = f"`memories/{persona}/journal/`"
    counts = {"must_remember": len(must), "directives": len(directives),
              "skills": len(skills), "topics": len(topics)}
    warnings: list[str] = []
    files: dict[str, str] = {}
    index: list[str] = []
    provenance = (f"Exported {today} by `tigerharness memory export` from "
                  f"tiger-memory {source}. Uncurated: review before trusting.")

    if must:
        groups = _kind_groups(must)
        files["must-remember.md"] = _render_must_remember(
            groups, provenance, yaml)
        index.append(
            f"- [Must-remember](must-remember.md) — "
            f"{_count(len(must), 'entry', 'entries')}: "
            + ", ".join(_count(len(g), *names) for _, names, g in groups))
    if skills:
        files["skills.md"] = _render_skills(skills, provenance, yaml)
        index.append(f"- [Skills](skills.md) — "
                     f"{_count(len(skills), 'learned procedure')}, each "
                     f"with the situation it is for")
    used: set[str] = set()
    for topic in _ordered(topics, (lambda e: e.last_used, True),
                          (lambda e: e.slug or e.name, False)):
        slug = base = _slug(topic.slug or topic.name)
        n = 2
        while slug in used:
            slug, n = f"{base}-{n}", n + 1
        used.add(slug)
        filename = f"topic-{slug}.md"
        title = _one_line(topic.name) or slug
        files[filename] = _render_topic(topic, slug, title, provenance, yaml)
        summary = _one_line(topic.summary) or "no summary in the store"
        index.append(f"- [{title}]({filename}) — {summary}")

    lines = [f"# {persona} memory", ""]
    lines += _paragraph(
        f"Exported {today} by `tigerharness memory export` from tiger-memory "
        f"{source}: {_count(len(must), 'must-remember entry', 'must-remember entries')} "
        f"({_count(len(directives), 'Operator directive')}), "
        f"{_count(len(skills), 'skill')}, {_count(len(topics), 'topic')}. "
        f"Uncurated: review before trusting. Merge, reword or delete these "
        f"notes, and check a fact against the journal and `git log` before "
        f"relying on it.")
    lines += ["", "## Operator directives", ""]
    if directives:
        lines += _paragraph(
            "Most repeated first. Every must-remember entry, these included, "
            "is in [must-remember.md](must-remember.md).")
        lines.append("")
        for entry in directives[:DIRECTIVE_CAP]:
            lines.append(f"- {_one_line(entry.text)} (seen "
                         f"{_times(entry.repeat_count)}, last "
                         f"{_day(entry.last_used) or 'undated'})")
        rest = len(directives) - DIRECTIVE_CAP
        if rest > 0:
            lines.append(f"- {rest} more, less repeated: see "
                         f"[must-remember.md](must-remember.md).")
            warnings.append(
                f"{persona}: {_count(len(directives), 'Operator directive')}; "
                f"MEMORY.md lists the first {DIRECTIVE_CAP}, the other {rest} "
                f"are only in must-remember.md")
    else:
        lines.append("None in the store.")
    lines += ["", "## Notes", ""]
    lines += index or ["None: the store held only Operator directives."]
    memory = "\n".join(lines) + "\n"
    files["MEMORY.md"] = memory

    n_lines, n_bytes = memory.count("\n"), len(memory.encode("utf-8"))
    if n_lines > MEMORY_MAX_LINES or n_bytes > MEMORY_MAX_BYTES:
        warnings.append(
            f"{persona}: MEMORY.md is {n_lines} lines, {n_bytes} bytes; Claude "
            f"Code loads only the first {MEMORY_MAX_LINES} lines or 25 KB. "
            f"Trim it before relying on it")
    return Notebook(files=files, counts=counts, warnings=warnings)


def _most_repeated(entries: list[Entry]) -> list[Entry]:
    return _ordered(entries, (lambda e: e.repeat_count, True),
                    (lambda e: e.last_used, True))


KindGroup = tuple[str, tuple[str, str], list[Entry]]


def _kind_groups(must: list[Entry]) -> list[KindGroup]:
    """Must-remember entries by kind: (heading, what one entry is called,
    entries most repeated first). Known kinds come first in a fixed order,
    then any other kind by name, so nothing in the store is dropped."""
    known = {kind: (names, heading) for kind, names, heading in _KINDS}
    present = {e.kind for e in must}
    order = [k for k, _, _ in _KINDS if k in present]
    order += sorted(present - set(known))
    groups: list[KindGroup] = []
    for kind in order:
        names, heading = known.get(
            kind, ((f"{kind} entry", f"{kind} entries"), f"Other: {kind}"))
        groups.append((heading, names,
                       _most_repeated([e for e in must if e.kind == kind])))
    return groups


def _render_must_remember(
    groups: list[KindGroup], provenance: str, yaml: Any,
) -> str:
    summary = ", ".join(_count(len(g), *names) for _, names, g in groups)
    out = [_frontmatter(
        yaml, "must-remember",
        f"Every must-remember entry exported from tiger-memory, by kind: "
        f"{summary}", "feedback"), "# Must-remember", ""]
    out += _paragraph(provenance + " Within a kind, most repeated first.")
    for heading, _, group in groups:
        out += ["", f"## {heading}", ""]
        for entry in group:
            origin = f", from {entry.source}" if entry.source else ""
            out.append(f"- {_one_line(entry.text)} (seen "
                       f"{_times(entry.repeat_count)}, {_span(entry)}{origin})")
    return "\n".join(out) + "\n"


def _render_skills(skills: list[Entry], provenance: str, yaml: Any) -> str:
    out = [_frontmatter(
        yaml, "skills",
        f"{_count(len(skills), 'learned procedure')} exported from "
        f"tiger-memory, each with the situation it is for", "feedback"),
        "# Skills", ""]
    out += _paragraph(provenance + " Most used first, then most recent.")
    ordered = _ordered(skills, (lambda e: e.usage_count, True),
                       (lambda e: e.last_used, True),
                       (lambda e: e.name.casefold(), False))
    for entry in ordered:
        out += ["", f"## {_one_line(entry.name) or 'Unnamed skill'}", ""]
        if entry.trigger:
            out += [f"**When:** {_one_line(entry.trigger)}", ""]
        procedure = entry.procedure or entry.text
        out.append(procedure)
        if entry.text and entry.text != procedure:
            out += ["", entry.text]
        used = (f", used {_times(entry.usage_count)}" if entry.usage_count
                else "")
        out += ["", f"_Learned {_day(entry.created_at) or 'undated'}, last "
                f"used {_day(entry.last_used) or 'undated'}{used}._"]
    return "\n".join(out) + "\n"


def _render_topic(topic: Entry, slug: str, title: str, provenance: str,
                  yaml: Any) -> str:
    description = topic.summary or f"Topic {title}, exported from tiger-memory"
    out = [_frontmatter(yaml, f"topic-{slug}", description, "project"),
           f"# {title}", ""]
    if topic.summary:
        out += _paragraph(_one_line(topic.summary)) + [""]
    out += _paragraph(
        f"{provenance} Topic `{topic.slug or slug}`: touched "
        f"{_times(topic.touch_count)}, {_span(topic)}.")
    if topic.text:
        out += ["", topic.text]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# Exporting
# ---------------------------------------------------------------------------

@dataclass
class PersonaResult:
    """What happened to one persona, for the report.

    ``status`` is ``written``, ``would-write`` (dry run), ``skipped`` (the
    folder is not empty), ``empty`` (no entries), or ``failed`` (a write
    failed part-way). ``errors`` name what could not be read or written;
    any error makes the exit code 1.
    """
    name: str
    folder: Path
    status: str = ""
    files: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    memory_lines: int = 0
    memory_bytes: int = 0
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name, "folder": str(self.folder),
            "status": self.status, "files": self.files,
            "counts": self.counts, "memory_md": {
                "lines": self.memory_lines, "bytes": self.memory_bytes},
            "warnings": self.warnings, "errors": self.errors,
        }


def _folder_state(folder: Path) -> str | None:
    """None when *folder* is missing or empty (safe to write into), else
    why it is not."""
    if not folder.exists() and not folder.is_symlink():
        return None
    if not folder.is_dir():
        return f"{folder} exists and is not a folder"
    if any(folder.iterdir()):
        return f"{folder} is not empty"
    return None


def _write_new(path: Path, content: str) -> None:
    """Create *path* with *content*; fails if anything is already there."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(content)


def export_persona(
    name: str, journal: Path, folder: Path, *, today: str, yaml: Any,
    dry_run: bool,
) -> PersonaResult:
    """Export one persona's stores from *journal* into *folder*."""
    result = PersonaResult(name=name, folder=folder)
    stores: dict[str, list[Entry]] = {}
    for store in STORES:
        path = journal / f"{store}.md"
        try:
            read = read_store(path, store, yaml)
        except OSError as exc:
            result.errors.append(
                f"{name}: cannot read {path} ({exc.strerror or exc}); "
                f"exported without it")
            continue
        stores[store] = read.entries
        if read.skipped:
            result.warnings.append(
                f"{name}: {path.name}: skipped "
                f"{_count(read.skipped, 'block')} with no readable entry")
        if read.replaced_bytes:
            result.warnings.append(
                f"{name}: {path.name} has bytes that are not UTF-8; they were "
                f"replaced, so check the affected entries")
    if not any(stores.values()):
        result.status = "empty"
        return result
    notebook = render_notebook(name, stores, today=today, yaml=yaml)
    result.counts = notebook.counts
    result.files = list(notebook.files)
    result.memory_lines = notebook.memory_md.count("\n")
    result.memory_bytes = len(notebook.memory_md.encode("utf-8"))
    result.warnings += notebook.warnings
    try:
        blocked = _folder_state(folder)
    except OSError as exc:
        result.status = "skipped"
        result.errors.append(f"{name}: cannot check {folder} "
                             f"({exc.strerror or exc})")
        return result
    if blocked:
        result.status = "skipped"
        return result
    if dry_run:
        result.status = "would-write"
        return result
    written: list[str] = []
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for filename, content in notebook.files.items():
            _write_new(folder / filename, content)
            written.append(filename)
    except OSError as exc:
        result.status = "failed"
        result.files = written
        result.errors.append(
            f"{name}: cannot write {exc.filename or folder} "
            f"({exc.strerror or exc}); {folder} is partial and has no "
            f"MEMORY.md: remove it and run again")
        return result
    result.status = "written"
    log.info("memory export: wrote %d files for %s to %s",
             len(written), name, folder)
    return result


def _find_personas(memories: Path) -> tuple[list[str], list[str]]:
    """Folders under *memories* holding a ``journal/``: (names, notes on
    folders skipped for their name). Sorted, so the order is stable."""
    names: list[str] = []
    notes: list[str] = []
    for path in sorted(memories.iterdir()):
        if not (path / "journal").is_dir():
            continue
        if _NAME_RE.match(path.name):
            names.append(path.name)
        else:
            notes.append(f"{path.name}: skipped, a persona name uses only "
                         f"letters, digits, '-' and '_'")
    return names, notes


def _import_yaml() -> Any:
    try:
        import yaml
    except ImportError:
        return None
    return yaml


def run_export(args: argparse.Namespace, *, today: str | None = None,
               stdout=None, stderr=None) -> int:
    """``memory export`` itself: validate, export each persona, report."""
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    yaml = _import_yaml()
    if yaml is None:
        print("error: memory export reads the stores with PyYAML, which is "
              "not installed. Install it (`pip install pyyaml`, or the "
              "`tigerharness[all]` extra) and run again.", file=stderr)
        return EXIT_USAGE
    team_dir = args.team_dir.expanduser().resolve()
    memories = team_dir / "memories"
    if not memories.is_dir():
        print(f"error: {team_dir} has no memories/ folder; pass the team "
              f"folder with --team-dir.", file=stderr)
        return EXIT_USAGE
    notes: list[str] = []
    if args.persona:
        names = sorted(set(args.persona))
        for name in names:
            if not _NAME_RE.match(name):
                print(f"error: --persona {name!r}: a persona name uses only "
                      f"letters, digits, '-' and '_'.", file=stderr)
                return EXIT_USAGE
            if not (memories / name / "journal").is_dir():
                print(f"error: --persona {name}: no store at "
                      f"{memories / name / 'journal'}.", file=stderr)
                return EXIT_USAGE
    else:
        try:
            names, notes = _find_personas(memories)
        except OSError as exc:
            print(f"error: cannot list {memories} ({exc.strerror or exc}).",
                  file=stderr)
            return EXIT_FAILED
    out = (args.out.expanduser().resolve() if args.out
           else team_dir / ".claude" / "agent-memory")
    today = today or _dt.date.today().isoformat()
    results = [
        export_persona(name, memories / name / "journal", out / name,
                       today=today, yaml=yaml, dry_run=args.dry_run)
        for name in names
    ]
    code = EXIT_FAILED if any(r.errors for r in results) else EXIT_OK
    for r in results:
        for message in r.errors:
            log.warning("memory export: %s", message)
    if args.format == "json":
        print(json.dumps({
            "team_dir": str(team_dir), "out": str(out),
            "dry_run": args.dry_run, "exit_code": code, "notes": notes,
            "personas": [r.to_dict() for r in results],
        }, indent=2), file=stdout)
    else:
        _print_text(results, notes, team_dir, out, args.dry_run, stdout)
    return code


def _print_text(results: list[PersonaResult], notes: list[str],
                team_dir: Path, out: Path, dry_run: bool, stdout) -> None:
    dry = " (dry run: nothing is written)" if dry_run else ""
    print(f"memory export: {team_dir / 'memories'} -> {out}{dry}", file=stdout)
    for r in results:
        size = (f"MEMORY.md {r.memory_lines} lines, {r.memory_bytes} bytes"
                if r.files else "")
        c = r.counts
        counts = (f"{c.get('must_remember', 0)} must-remember "
                  f"({_count(c.get('directives', 0), 'directive')}), "
                  f"{_count(c.get('skills', 0), 'skill')}, "
                  f"{_count(c.get('topics', 0), 'topic')}")
        if r.status == "written":
            line = f"wrote {len(r.files)} files to {r.folder}; {size}; {counts}"
        elif r.status == "would-write":
            line = (f"would write {len(r.files)} files to {r.folder}; {size}; "
                    f"{counts}")
        elif r.status == "skipped":
            line = (f"skipped, {_folder_state_text(r.folder)}; export it "
                    f"elsewhere with --out ({size}; {counts})")
        elif r.status == "empty":
            line = "nothing to export: the stores hold no entries"
        else:
            line = f"failed after {len(r.files)} files"
        print(f"{r.name}: {line}", file=stdout)
    for note in notes:
        print(f"note: {note}", file=stdout)
    for r in results:
        for message in r.warnings:
            print(f"warning: {message}", file=stdout)
        for message in r.errors:
            print(f"error: {message}", file=stdout)
    if any(r.status in ("written", "would-write") for r in results):
        print("The notebooks are uncurated: review each one before trusting "
              "it (docs/native-personas.md).", file=stdout)


def _folder_state_text(folder: Path) -> str:
    try:
        return _folder_state(folder) or f"{folder} could not be checked"
    except OSError:
        return f"{folder} could not be checked"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tigerharness memory",
        description="Move tiger-memory stores to native agent memory.")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser(
        "export",
        help="write each persona's stores as a notebook folder",
        description=(
            "Write each persona's tiger-memory stores "
            "(memories/<N>/journal/) as a Claude Code agent-memory notebook "
            "in <out>/<N>/. A persona folder that is not empty is skipped, "
            "never overwritten. No model or network call."))
    p.add_argument("--team-dir", type=Path, default=Path("."),
                   help="the team folder (default: the current directory)")
    p.add_argument("--persona", action="append", metavar="N",
                   help="export only this persona (repeatable; default: "
                        "every folder under memories/ with a journal/)")
    p.add_argument("--out", type=Path, metavar="DIR",
                   help="where the persona folders go (default: "
                        "<team>/.claude/agent-memory)")
    p.add_argument("--dry-run", action="store_true",
                   help="report what would be written; write nothing")
    p.add_argument("--format", choices=("text", "json"), default="text",
                   help="report format (default: text)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    return run_export(args)
