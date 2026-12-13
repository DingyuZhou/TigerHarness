"""The Operator's words: ``journal/operator/<task-id>.md``.

A drive obeys what the Operator said, so "the Operator said" must not be
something a drive can write. Their words live in this one folder, written
only by commands run outside a drive:

- ``journal answer`` records the answer to a parked task's last question,
  with the sha256 of that question, before it moves the task back. With
  ``--ok`` the answer is also a landing OK for the one ``tip: <40 hex>``
  line the question names.
- ``journal new``, run outside a drive, records the brief's verbatim
  section. A task a drive queues records nothing: it claims no Operator
  words.

``journal claim`` reads it back: a task whose last question has no answer
here (none, or the question changed since) is parked again. Until drives
run in a box that cannot write this folder, all of this is a rule, not a
wall: nothing here can tell a drive from the Operator.

Tasks that were in the journal before this folder was made are listed in
``grandfathered.txt``, written once, when the folder is made: their brief's
quote and the answers in their ``questions.md`` stand.

Format, read by string tests only (never a regex engine on text a session
wrote). Each entry is a header line, key lines, a blank line and the text,
every text line quoted with ``>``: no line of an answer or a brief can look
like a header or a key, so text cannot forge an entry::

    ## answer 2026-12-13T01:02:03Z
    question-sha256: <64 hex>
    ok: <40 hex>

    > the answer, line by line
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from pathlib import Path

from tigerharness._create_once import create_once
from tigerharness.journal.ids import is_safe_task_id
from tigerharness.journal.models import _utcnow_iso
from tigerharness.journal.paths import JournalPathError, JournalPaths
from tigerharness.journal.scaffold import _write_atomic

log = logging.getLogger("tigerharness.journal.operator_words")

FOLDER = "operator"
GRANDFATHERED = "grandfathered.txt"
ANSWER, BRIEF = "answer", "brief"
_KINDS = (ANSWER, BRIEF)
_HEX = frozenset("0123456789abcdef")
_ANSWER_MARK = "**Answer:**"
# The two lines `release --state needs_input` puts under **Answer:** to say
# how to answer: instructions, not the answer.
_SCAFFOLD = ("> _(Operator: write your answer below, then run",
             "> `tigerharness journal answer ")


@dataclass
class Entry:
    """One entry of a task's words file."""

    task_id: str
    kind: str
    at: str
    keys: dict[str, str] = field(default_factory=dict)
    lines: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    @property
    def id(self) -> str:
        """Names this entry for a record kept elsewhere (a landing OK
        that was used). From what the entry says, never its raw lines: an
        entry appended after it adds a blank line to those, and a used OK
        would come back as a fresh one."""
        whole = "\n".join([self.task_id, self.kind, self.at,
                           *(f"{k}: {v}" for k, v in sorted(self.keys.items())),
                           "", *self.lines])
        return hashlib.sha256(whole.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- places

def folder(paths: JournalPaths) -> Path:
    return paths.root / FOLDER


def words_file(paths: JournalPaths, task_id: str) -> Path:
    if not is_safe_task_id(task_id):
        raise JournalPathError(
            f"unsafe task id {task_id!r}; refusing to compute path")
    return folder(paths) / f"{task_id}.md"


def shown(paths: JournalPaths, task_id: str) -> str:
    """The words file as a person names it: ``journal/operator/<id>.md``."""
    return f"{paths.root.name}/{FOLDER}/{task_id}.md"


# ---------------------------------------------------------- grandfathering

def ensure(paths: JournalPaths) -> None:
    """Make the folder, and once, the list of the tasks already in the
    journal (``active/`` and ``needs_input/``): they were queued before
    their words could be kept here. The list is written the first time a
    command that knows this folder runs on the journal, and never again;
    it holds still once the folder is read-only to drives. Raises
    ``OSError`` when either cannot be written."""
    listed = folder(paths) / GRANDFATHERED
    if listed.exists():
        return
    ids = sorted(set(paths.list_active_ids())
                 | set(paths.list_needs_input_ids()))
    folder(paths).mkdir(parents=True, exist_ok=True)
    text = (f"# Tasks queued before {_utcnow_iso()}, when this folder was "
            f"made. Their brief's quote and\n# the answers in their "
            f"questions.md stand; no words file is written for them.\n"
            + "".join(f"{task_id}\n" for task_id in ids))
    try:
        create_once(listed, text)
    except FileExistsError:  # another command made it meanwhile
        return
    log.info("operator words: made %s, %d task(s) grandfathered",
             listed, len(ids))


def grandfathered(paths: JournalPaths) -> set[str]:
    """The tasks queued before the folder was made. None when there is no
    list; any other read error raises."""
    try:
        text = (folder(paths) / GRANDFATHERED).read_text(encoding="utf-8")
    except FileNotFoundError:
        return set()
    return {line.strip() for line in text.splitlines()
            if line.strip() and not line.startswith("#")}


# ----------------------------------------------------------- questions.md

def _is_question_header(line: str) -> bool:
    """``## Q<n> - ...``, the header `release --state needs_input` writes."""
    if not line.startswith("## Q"):
        return False
    rest = line[4:]
    digits = len(rest) - len(rest.lstrip("0123456789"))
    return digits > 0 and rest[digits:].startswith(" - ")


def last_question(text: str) -> tuple[str, str] | None:
    """The last question block of a ``questions.md``, as ``(question,
    answer)``, or None when it holds none.

    The question runs from its header to the block's last ``**Answer:**``
    line; the answer is what follows it, without the scaffold lines and
    the closing ``---``. The last mark, not the first: the question is a
    drive's text, and an ``**Answer:**`` line inside it must not start the
    answer."""
    lines = text.splitlines()
    start = None
    for n, line in enumerate(lines):
        if _is_question_header(line):
            start = n
    if start is None:
        return None
    block = lines[start:]
    mark = None
    for n, line in enumerate(block):
        if line.startswith(_ANSWER_MARK):
            mark = n
    if mark is None:
        return "\n".join(block), ""
    said = [block[mark][len(_ANSWER_MARK):], *block[mark + 1:]]
    said = [line for line in said if not line.startswith(_SCAFFOLD)]
    while said and not said[-1].strip():
        said.pop()
    if said and said[-1].strip() == "---":
        said.pop()
    return "\n".join(block[:mark]), "\n".join(said).strip()


def question_sha256(question: str) -> str:
    return hashlib.sha256(question.encode("utf-8")).hexdigest()


def is_tip(text: str) -> bool:
    """A whole commit id: 40 lowercase hex digits."""
    return len(text) == 40 and set(text) <= _HEX


def tips_named(question: str) -> list[str]:
    """The commit ids the question names on a ``tip: <40 hex>`` line of
    its own (backticks allowed), in order."""
    tips = []
    for line in question.splitlines():
        line = line.strip()
        if line[:4].lower() == "tip:":
            value = line[4:].strip().strip("`")
            if is_tip(value):
                tips.append(value)
    return tips


# ------------------------------------------------------------ the entries

def parse(task_id: str, text: str) -> list[Entry]:
    """The entries of a words file. Lines that are no part of one (the
    file's head, a stray line) are skipped: only the writer's header,
    key and quoted lines make an entry."""
    entries: list[Entry] = []
    entry: Entry | None = None
    in_keys = False
    for line in text.splitlines():
        if line.startswith("## "):
            head = line[3:].split(" ")
            entry = None
            if len(head) == 2 and head[0] in _KINDS:
                entry = Entry(task_id, head[0], head[1])
                entries.append(entry)
                in_keys = True
            continue
        if entry is None:
            continue
        if line.startswith(">"):
            in_keys = False
            entry.lines.append(line[2:] if line.startswith("> ") else line[1:])
        elif not line:
            in_keys = False
        elif in_keys and ": " in line:
            key, value = line.split(": ", 1)
            entry.keys.setdefault(key, value)
    return entries


def read(paths: JournalPaths, task_id: str) -> list[Entry]:
    """A task's entries; none when it has no words file. Any other read
    error raises ``OSError``."""
    try:
        text = words_file(paths, task_id).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    return parse(task_id, text)


def _render(kind: str, keys: dict[str, str], text: str) -> str:
    out = [f"## {kind} {_utcnow_iso()}", *(f"{k}: {v}" for k, v in
                                          keys.items()), ""]
    out += [f"> {line}" if line else ">" for line in text.splitlines()]
    return "\n".join(out) + "\n"


def _append(paths: JournalPaths, task_id: str, kind: str,
            keys: dict[str, str], text: str) -> Path:
    path = words_file(paths, task_id)
    ensure(paths)
    try:
        old = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        old = (f"# The Operator's words: {task_id}\n\nWritten by "
               f"`tigerharness journal answer` and `journal new`, run outside "
               f"a drive; a drive never\nwrites here. Each entry's quoted "
               f"lines are what was said.\n")
    entries = parse(task_id, old)
    last = entries[-1] if entries else None
    if (last is not None and last.kind == kind and last.keys == keys
            and last.text == "\n".join(text.splitlines())):
        return path  # the same words again (an answer run twice)
    _write_atomic(path, f"{old}\n{_render(kind, keys, text)}")
    return path


def record_answer(paths: JournalPaths, task_id: str, question: str,
                  answer: str, *, ok_tip: str | None = None) -> Path:
    """Record the Operator's answer to *question* (and, with *ok_tip*, a
    landing OK for that commit). Raises ``OSError`` when it cannot be
    written: the caller then moves nothing."""
    keys = {"question-sha256": question_sha256(question)}
    if ok_tip is not None:
        keys["ok"] = ok_tip
    return _append(paths, task_id, ANSWER, keys, answer)


def answered(paths: JournalPaths, task_id: str, question: str) -> bool:
    """Whether the Operator's answer to exactly this question is here."""
    want = question_sha256(question)
    return any(e.kind == ANSWER and e.keys.get("question-sha256") == want
               for e in read(paths, task_id))


def verbatim_section(brief: str) -> str | None:
    """The brief's "Operator's original message (verbatim)" section, its
    heading included, to the next heading of the same or a higher level;
    the last such section when there are several. None without one."""
    lines = brief.splitlines()
    start, level = None, 0
    for n, line in enumerate(lines):
        low = line.lower()
        if _heading(line) and "verbatim" in low and "operator" in low:
            start, level = n, _heading(line)
    if start is None:
        return None
    end = next((n for n in range(start + 1, len(lines))
                if 0 < _heading(lines[n]) <= level), len(lines))
    return "\n".join(lines[start:end]).strip()


def _heading(line: str) -> int:
    """A markdown heading's level (``## x`` is 2), else 0."""
    depth = len(line) - len(line.lstrip("#"))
    return depth if depth and line[depth:depth + 1] == " " else 0


def record_brief(paths: JournalPaths, task_id: str, brief: str) -> bool:
    """Record the brief's verbatim section as the Operator's words. False
    when the brief has none. Raises ``OSError`` when it cannot be
    written."""
    section = verbatim_section(brief)
    if section is None:
        return False
    _append(paths, task_id, BRIEF, {}, section)
    return True


def oks_for(paths: JournalPaths, tip: str) -> list[Entry]:
    """Every landing OK the Operator gave for exactly this commit, oldest
    file first. A missing folder holds none; any other read error
    raises."""
    try:
        names = sorted(p.name for p in folder(paths).iterdir())
    except FileNotFoundError:
        return []
    found = []
    for name in names:
        task_id = name[:-3] if name.endswith(".md") else ""
        if not is_safe_task_id(task_id):
            continue
        found += [e for e in read(paths, task_id)
                  if e.kind == ANSWER and e.keys.get("ok") == tip]
    return found
