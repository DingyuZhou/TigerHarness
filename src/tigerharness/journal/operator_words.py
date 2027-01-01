"""The Operator's words: ``journal/operator/<task-id>.md``.

A drive obeys what the Operator said, so "the Operator said" must not be
something a drive can write. Their words live in this one folder, written
only by commands run outside a drive:

- ``journal answer --asked <hex> --say <text>`` records the answer to a
  parked task's last question, with the sha256 of that question, before
  it moves the task back. ``--asked`` names the question the Operator
  read (the command shows it, and its digits, when they are missing or
  differ): a drive can change ``questions.md`` before the answer. The text
  comes from the command, never from ``questions.md``, which drives
  write.
- ``journal answer --asked <hex> --ok <40 hex>`` records a yes instead:
  the OK to land that commit, which the question must name. It takes no
  words, and its text is fixed (:func:`ok_text`): a command that took
  both made an OK of "no, wait". It stands while it is the last entry of
  its file (:func:`standing_ok`): their next words end it at once, before
  anything else is read (:func:`end_ok`), and so does their ``journal
  abort``.
- ``journal new --operator-words``, run outside a drive, records what
  the brief's verbatim section quotes (its ``>`` lines). Without the
  flag, or queued by a drive or by an unattended program, a task claims
  no Operator words.

``journal claim`` reads it back: a task whose last question has no answer
here (none, or the question changed since) is parked again. Until drives
run in a box that cannot write this folder, all of this is a rule, not a
wall: nothing here can tell a drive from the Operator.

Tasks that were in the journal before this folder was made are listed in
``grandfathered.txt``, written once, when the folder is made, with the
sha256 of their last question block (the question and the answer written
under it) and of their brief's verbatim section then: that answer, and
that quote, stand while unchanged. A task parked then waits for its answer
here, and a later question needs its answer here, like any task's.

Format, read by string tests only (never a regex engine on text a session
wrote). Each entry is a header line, key lines, a blank line and the text,
every text line quoted with ``>``: no line of an answer or a brief can look
like a header or a key, so text cannot forge an entry::

    ## answer 2026-12-13T01:02:03Z
    question-sha256: <64 hex>

    > the answer, line by line

    ## answer 2026-12-13T04:05:06Z
    question-sha256: <64 hex>
    ok: <40 hex>

    > OK to land <40 hex>

    ## answer 2026-12-13T05:06:07Z
    ends-ok: <40 hex>

    > no, wait
"""

from __future__ import annotations

import hashlib
import html
import logging
import os
import shutil
import stat
import tempfile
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
#: In grandfathered.txt: nothing there then, or it could not be read.
NONE, UNREADABLE = "-", "?"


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

@dataclass(frozen=True)
class Grandfathered:
    """What a task queued before the folder held then: the sha256 of its
    last question block, answer included (:func:`last_block`), and of its
    brief's verbatim section (:data:`NONE`, :data:`UNREADABLE`)."""

    question: str
    brief: str


#: Bigger than any file a session writes by hand: read as unreadable.
MAX_READ = 4 * 1024 * 1024


def read_text(path: Path) -> str:
    """A file a session wrote, as text: bad bytes read as replacement
    characters. Raises as :func:`read_bytes`."""
    return read_bytes(path).decode("utf-8", errors="replace")


def read_bytes(path: Path, *, follow: bool = True) -> bytes:
    """A file a session wrote. Anything but a regular file (a FIFO, a link
    to ``/dev/zero``, a folder; any link, without *follow*), or one over
    :data:`MAX_READ` bytes, raises ``OSError``, so that a reader never hangs
    on it or fills memory.

    The type is checked on the open file, not on the name, so a swap
    between a check and the open cannot slip a FIFO in; ``O_NONBLOCK``
    lets the open of a FIFO return at once instead of waiting for a
    writer."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC
                 | (0 if follow else os.O_NOFOLLOW))
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"{path} is not a regular file")
        data = handle.read(MAX_READ + 1)
    if len(data) > MAX_READ:
        raise OSError(f"{path} is over {MAX_READ} bytes")
    return data


def _sha_of(path: Path, part) -> str:
    try:
        text = read_text(path)
    except FileNotFoundError:
        return NONE
    except OSError:
        return UNREADABLE
    found = part(text)
    return NONE if found is None else question_sha256(found)


def ensure(paths: JournalPaths) -> None:
    """Make the folder and, with it, the list of the tasks already in the
    journal (``active/`` and ``needs_input/``), queued before their words
    could be kept here. Only the command that makes the folder writes the
    list: a list deleted later is never made again (nothing is
    grandfathered then), so it holds still once the folder is read-only
    to drives. Raises ``OSError`` when the folder cannot be made.

    The folder is made whole in a side folder and renamed into place, so
    it never exists without its list: a command killed between the two, or
    a claim that looked in between, would find no list and grandfather
    nothing (every task answered the old way parked again)."""
    root = folder(paths)
    if root.is_dir():
        return
    # The ids before the folder: a `journal new` that finds the folder made
    # queues its task after this list was read, so it is never listed.
    ids = sorted(set(paths.list_active_ids())
                 | set(paths.list_needs_input_ids()))
    rows = []
    for task_id in ids:
        where = paths.task_dir(task_id)
        asked = NONE  # parked: its answer comes through journal answer
        if where.is_dir():
            asked = _sha_of(where / "questions.md", last_block)
        else:
            where = paths.needs_input_dir(task_id)
        rows.append(f"{task_id} {asked} "
                    f"{_sha_of(where / 'task.md', verbatim_section)}\n")
    text = (f"# Tasks queued before {_utcnow_iso()}, when this folder was "
            f"made, with the sha256 of\n# their last question block, "
            f"answer included, and of their brief's verbatim section then\n"
            f"# (- none, ? unreadable). That answer, and that quote, stand "
            f"while unchanged.\n" + "".join(rows))
    paths.root.mkdir(parents=True, exist_ok=True)
    side = Path(tempfile.mkdtemp(prefix=f".{FOLDER}-new-", dir=paths.root))
    try:
        create_once(side / GRANDFATHERED, text)
        os.chmod(side, 0o777 & ~_umask())  # mkdtemp's 0700, as mkdir would
        # Atomic. Another command's folder, made meanwhile, already holds
        # its list, so the rename fails rather than replacing it.
        os.rename(side, root)
    except OSError:
        shutil.rmtree(side, ignore_errors=True)
        if root.is_dir():
            return  # another command made it meanwhile, with its list
        raise
    log.info("operator words: made %s, %d task(s) grandfathered",
             root / GRANDFATHERED, len(ids))


def _umask() -> int:
    """The process's umask (read by setting it, then put back)."""
    mask = os.umask(0o022)
    os.umask(mask)
    return mask


def grandfathered(paths: JournalPaths) -> dict[str, Grandfathered]:
    """The tasks queued before the folder was made. None when there is no
    list; any other read error raises. A row it cannot read whole matches
    nothing."""
    try:
        text = read_text(folder(paths) / GRANDFATHERED)
    except FileNotFoundError:
        return {}
    rows = {}
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        task_id, *shas = line.split()
        shas += [UNREADABLE] * (2 - len(shas))
        rows[task_id] = Grandfathered(shas[0], shas[1])
    return rows


def brief_sha256(text: str) -> str:
    """The sha256 of a brief's verbatim section, :data:`NONE` without one."""
    found = verbatim_section(text)
    return NONE if found is None else question_sha256(found)


# ----------------------------------------------------------- questions.md

def _is_question_header(line: str) -> bool:
    """``## Q<n> - ...``, the header `release --state needs_input` writes."""
    if not line.startswith("## Q"):
        return False
    rest = line[4:]
    digits = len(rest) - len(rest.lstrip("0123456789"))
    return digits > 0 and rest[digits:].startswith(" - ")


def last_question(text: str) -> str | None:
    """The last question block of a ``questions.md``, from its header to
    the block's last ``**Answer:**`` line, or None when it holds none.

    The last mark, not the first: the question is a drive's text, and an
    ``**Answer:**`` line inside it must not end it early. What follows the
    mark is never read as the answer: drives write this file, so the
    Operator's answer comes from ``journal answer --say``."""
    lines = text.splitlines()
    start = None
    for n, line in enumerate(lines):
        if _is_question_header(line):
            start = n
    if start is None:
        return None
    block = lines[start:]
    mark = len(block)
    for n, line in enumerate(block):
        if line.startswith(_ANSWER_MARK):
            mark = n
    return "\n".join(block[:mark])


def last_block(text: str) -> str | None:
    """The last question block whole, from its header to the end of the
    file: the question and what was written under it. For grandfathered
    tasks, whose answer lives there."""
    question = last_question(text)
    if question is None:
        return None
    lines = text.splitlines()
    start = max(n for n, line in enumerate(lines)
                if _is_question_header(line))
    return "\n".join(lines[start:])


def question_sha256(question: str) -> str:
    return hashlib.sha256(question.encode("utf-8")).hexdigest()


#: How many hex digits of a question's sha256 ``journal answer --asked``
#: shows, and the fewest it takes: 128 bits. A drive writes both the
#: question shown and the one it swaps in, so it can search for a pair
#: with the same digits: 2^64 tries at 128 bits (2^32 at 64).
ASKED_HEX = 32


def asked_text(text: str) -> str:
    """What ``journal answer`` shows and binds the answer to: the last
    question block of a ``questions.md``, or all of it when it holds none
    (a header a drive respelled, a file it emptied: "" when gone)."""
    question = last_question(text)
    return text if question is None else question


def asked_matches(asked: str, question: str) -> bool:
    """Whether *asked*, from ``journal answer --asked``, names exactly
    this question: at least :data:`ASKED_HEX` leading hex digits of its
    sha256."""
    asked = asked.strip().lower()
    return (ASKED_HEX <= len(asked) <= 64 and set(asked) <= _HEX
            and question_sha256(question).startswith(asked))


def printable(line: str) -> str:
    """*line* with control characters (a terminal escape that hides text,
    say) shown as escapes, for printing text a drive wrote."""
    return "".join(c if c.isprintable() or c == "\t"
                   else c.encode("unicode_escape").decode("ascii")
                   for c in line)


def is_tip(text: str) -> bool:
    """A whole commit id: 40 lowercase hex digits."""
    return len(text) == 40 and set(text) <= _HEX


#: What Markdown may put around a tip line's two halves: bold, backticks;
#: and before it, a list mark, a number or a quote mark.
_TIP_MARKS = "*_` \t"
_TIP_LEADS = _TIP_MARKS + "-+>.)0123456789"


def tips_named(question: str) -> list[str]:
    """The commit ids the question names on a ``tip: <40 hex>`` line of
    its own, in order, each once. The line may be a list item, quoted, in
    backticks or bold (``1. **tip:** `<40 hex>` ``), but holds nothing
    else.

    A line of another shape names nothing, also where a reader would see
    a tip. That lands nothing by itself: the commit an OK is for is the
    one typed in the Operator's command, and this only checks that the
    question is about it."""
    tips = []
    for line in question.splitlines():
        head, _, value = line.strip().partition(":")
        value = value.strip(_TIP_MARKS).lower()
        head = head.lstrip(_TIP_LEADS).rstrip(_TIP_MARKS).lower()
        if head == "tip" and is_tip(value) and value not in tips:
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
        text = read_text(words_file(paths, task_id))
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
        old = read_text(path)
    except FileNotFoundError:
        old = (f"# The Operator's words: {task_id}\n\nWritten by "
               f"`tigerharness journal answer`, `journal new` and `journal "
               f"tell`, run outside a drive; a drive never\nwrites here. Each entry's quoted "
               f"lines are what was said.\n")
    entries = parse(task_id, old)
    last = entries[-1] if entries else None
    if (last is not None and last.kind == kind and last.keys == keys
            and last.text == "\n".join(text.splitlines())):
        return path  # the same words again (an answer run twice)
    new = f"{old}\n{_render(kind, keys, text)}"
    if len(new.encode("utf-8")) > MAX_READ:
        # Written, it would read as unreadable: every claim of the task
        # blocked, every landing OK in the folder refused.
        raise OSError(f"{path} would be over {MAX_READ} bytes")
    _write_atomic(path, new)
    return path


def record_answer(paths: JournalPaths, task_id: str, question: str,
                  answer: str) -> Path:
    """Record the Operator's answer to *question*, in their words: never
    an OK, whatever they say. Raises ``OSError`` when it cannot be
    written: the caller then moves nothing."""
    return _append(paths, task_id, ANSWER,
                   {"question-sha256": question_sha256(question)}, answer)


def ok_text(tip: str) -> str:
    """The one text of a landing OK."""
    return f"OK to land {tip}"


def record_ok(paths: JournalPaths, task_id: str, question: str,
              tip: str) -> Path:
    """Record the Operator's OK to land *tip*, their answer to *question*.
    It takes no words of theirs. Raises as :func:`record_answer`."""
    return _append(paths, task_id, ANSWER,
                   {"question-sha256": question_sha256(question), "ok": tip},
                   ok_text(tip))


def standing_ok(paths: JournalPaths, task_id: str) -> Entry | None:
    """The task's landing OK, while it stands: nothing follows it in the
    file, so the Operator has said nothing since (a line added by hand, or
    an entry only a later version knows, ends it too), and it has the one
    text an OK has (one with words, as 0.7's first ``--ok`` wrote, may be a
    "no"). Whether it was used is for the landing script to know. Raises
    ``OSError`` as :func:`read`."""
    try:
        text = read_text(words_file(paths, task_id))
    except FileNotFoundError:
        return None
    entries = parse(task_id, text)
    last = entries[-1] if entries else None
    if last is None or not is_tip(last.keys.get("ok", "")):
        return None
    said = ok_text(last.keys["ok"])
    if last.text != said or text.rstrip().splitlines()[-1] != f"> {said}":
        return None
    return last


#: The key of an entry that ended an OK: the commit it was for. It names no
#: question: the words answer none until the Operator has confirmed which.
ENDS_OK = "ends-ok"


def end_ok(paths: JournalPaths, task_id: str,
           words: str | None) -> str | None:
    """End the task's landing OK, while one stands, with the Operator's
    *words* after it (None: they aborted the task, and said nothing that is
    kept here). Returns the commit it was for, or None when there was none
    to end (nothing is written). Raises as :func:`record_answer`."""
    ok = standing_ok(paths, task_id)
    if ok is None:
        return None
    keys = {ENDS_OK: ok.keys["ok"]}
    if words is None:
        keys["by"] = "journal abort"
    _append(paths, task_id, ANSWER, keys, words or "")
    return ok.keys["ok"]


def ended_last(paths: JournalPaths, task_id: str) -> str | None:
    """The commit of an OK that the task's last entry ended, if it did."""
    entries = read(paths, task_id)
    return entries[-1].keys.get(ENDS_OK) if entries else None


def answered(paths: JournalPaths, task_id: str, question: str) -> bool:
    """Whether the Operator's answer to exactly this question is here."""
    want = question_sha256(question)
    return any(e.kind == ANSWER and e.keys.get("question-sha256") == want
               for e in read(paths, task_id))


def verbatim_section(brief: str) -> str | None:
    """The brief's "Operator's original message (verbatim)" section, its
    heading included, to the next level-1 or level-2 heading.

    Only a level-2 heading counts, the level the journal-new skill writes:
    one at level 1, deeper, or inside a fenced block is pasted text. None
    without one, or with several: which is theirs cannot be told."""
    lines = _lines(brief)
    span = _section_span(lines)
    return None if span is None else "\n".join(
        lines[span[0]:span[1]]).strip()


def _section_span(lines: list[str]) -> tuple[int, int] | None:
    """Where :func:`verbatim_section` is in *lines*: its heading's index
    and the index after its last line."""
    heads, fence = [], ""
    for n, line in enumerate(lines):
        mark = _fence(line)
        if not fence and mark:
            fence = mark
        elif fence and mark and _closes(line, fence):
            fence = ""
        elif not fence and _heading(line):
            heads.append((n, _heading(line)))
    starts = [n for n, depth in heads if depth == 2
              and "verbatim" in lines[n].lower()
              and "operator" in lines[n].lower()]
    if len(starts) != 1:
        return None
    start = starts[0]
    end = next((n for n, depth in heads if n > start and depth <= 2),
               len(lines))
    return start, end


def _fence(line: str) -> str:
    """The run of backticks or tildes a code fence line starts with (three
    or more), else "". Not a fence: one indented four or more (code), or a
    backtick run with a backtick after it (CommonMark)."""
    indent = len(line) - len(line.lstrip(" "))
    text = line[indent:]
    char = text[:1]
    if indent > 3 or char not in ("`", "~"):
        return ""
    run = text[:len(text) - len(text.lstrip(char))]
    if len(run) < 3 or (char == "`" and "`" in text[len(run):]):
        return ""
    return run


def _closes(line: str, opened: str) -> bool:
    """Whether *line* closes the fence *opened*: the same character, at
    least as many, and nothing after (a closing fence takes no info
    string)."""
    mark = _fence(line)
    return (mark[:1] == opened[:1] and len(mark) >= len(opened)
            and line.strip(" \t") == mark)


def _heading(line: str) -> int:
    """The level of a heading at the margin (``## x`` is 2; ``##`` alone
    and ``##<tab>x`` count, as in CommonMark), else 0. An indented one is
    left to :func:`brief_quote`, which refuses it in the section."""
    depth = len(line) - len(line.lstrip("#"))
    return depth if 0 < depth <= 6 and line[depth:depth + 1] in (
        "", " ", "\t") else 0


def _lines(text: str) -> list[str]:
    """*text* split where Markdown ends a line: ``\\n``, ``\\r\\n`` or
    ``\\r``. Not :meth:`str.splitlines`, which also splits at ``\\f``,
    U+0085, U+2028 and kin, inside what Markdown reads as one line."""
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


_PLAIN = ("In the \"Operator's original message (verbatim)\" section keep "
          "to `>` lines, blank lines, headings and plain text at the margin "
          "(no list, code, HTML or indent), with a blank line after each "
          "quote")


class UnclearQuote(ValueError):
    """A brief whose quote Markdown may show otherwise than it is read;
    *fix* says what to change in the brief."""

    def __init__(self, why: str, fix: str = _PLAIN):
        super().__init__(why)
        self.fix = fix


# Breaks str.splitlines makes and Markdown does not: in the section, one
# would make the words recorded differ from the quote Markdown shows.
_ODD_BREAKS = frozenset("\v\f\x1c\x1d\x1e\x85\u2028\u2029")


def brief_quote(brief: str) -> str | None:
    """What the brief's verbatim section quotes: its ``>`` lines, the
    marker taken off, quotes apart kept apart by a blank line. None
    without a section, or one that quotes nothing. The section's other
    lines (where and when it was said, a teammate's reading note) are a
    teammate's text, never the Operator's words.

    Fails closed: raises :class:`UnclearQuote` when the section holds
    anything but ``>`` lines, blank lines, headings and plain text at the
    margin; when the brief has another line that may read as a level-2
    heading naming the section (in a code block, indented, underlined,
    spelled with an entity); or when a line above the section may hide it
    (:func:`_hidden_by`). Markdown shows a ``>`` line in a list item, a
    code block or HTML otherwise than at the top level, and a line right
    after a quote sometimes in it and sometimes not, by rules not
    re-implemented here (each one copied opened the next leak), so a
    brief using them keeps nothing rather than a guess."""
    lines = _lines(brief)
    heads = sum(1 for n, line in enumerate(lines) if _may_name_section(
        line, lines[n + 1] if n + 1 < len(lines) else ""))
    if heads > 1:
        raise UnclearQuote(
            f"the brief has {heads} lines that may read as the "
            f"\"Operator's original message (verbatim)\" heading, counting "
            f"any in a code block", "Leave one: rename the others")
    span = _section_span(lines)
    if span is None:
        return None
    hidden = _hidden_by(lines[:span[0]])
    if hidden:
        raise UnclearQuote(
            hidden, "Above the section, start no line with `<`, and indent "
            "every line of a code block at least as far as its opening "
            "fence; or put the section first")
    section = "\n".join(lines[span[0]:span[1]])
    odd = sorted(_ODD_BREAKS & set(section))
    if odd:
        raise UnclearQuote(
            f"the section holds the character {printable(odd[0])}, a line "
            f"break to Python but not to Markdown", "Take it out")
    quotes: list[str] = []
    inside = False
    for line in _lines(section)[1:]:
        lead = line[:len(line) - len(line.lstrip(" \t"))]
        text = line.strip(" \t")
        if text.startswith(">") and len(lead) <= 3 and "\t" not in lead:
            if quotes and not inside:
                quotes.append("")
            quotes.append(text[2:] if text.startswith("> ") else text[1:])
            inside = True
            continue
        why = _not_plain(line, text, inside)
        if why:
            raise UnclearQuote(f"the line {printable(text[:60])!r} {why}")
        inside = False
    return "\n".join(quotes) if quotes else None


def _not_plain(line: str, text: str, after_quote: bool) -> str:
    """Why a section line that is not a ``>`` line may change what
    Markdown shows as quoted, else "" (a blank line, a heading, plain text
    at the margin)."""
    if not text:
        return ""
    if after_quote:
        return "follows the quote with no blank line or `>` before it"
    if line != line.lstrip(" \t"):
        return "is indented (code, or inside a list item)"
    first, rest = line[0], line[1:2]
    digits = len(line) - len(line.lstrip("0123456789"))
    if (first in "-+*" and rest in ("", " ", "\t")) or (
            0 < digits <= 9 and line[digits:digits + 1] in (".", ")")
            and line[digits + 1:digits + 2] in ("", " ", "\t")):
        return "starts a list item"
    if line.startswith(("```", "~~~")):
        return "opens a code block"
    if first == "<":
        return "may start HTML, which can hide lines"
    marks = set(line) - {" ", "\t"}
    if len(marks) == 1 and marks <= set("-=*_"):
        return "is a rule, or underlines a heading"
    return ""


def _may_name_section(line: str, below: str) -> bool:
    """Whether *line* may show as a level-2 heading naming the verbatim
    section: ``##`` indented up to three spaces, or a line underlined by
    *below* with ``-``; its words read as Markdown shows entities."""
    indent = len(line) - len(line.lstrip(" "))
    under = below.strip(" \t")
    if not ((indent <= 3 and _heading(line[indent:]) == 2) or (
            line.strip() and len(below) - len(below.lstrip(" ")) <= 3
            and under and set(under) == {"-"})):
        return False
    words = html.unescape(line).lower()
    return "verbatim" in words and "operator" in words


def _hidden_by(above: list[str]) -> str:
    """Why a line above the section may make Markdown show the section as
    something else (HTML, or code), else "".

    HTML: any line opening with ``<`` and a letter, ``/``, ``!`` or ``?``
    (inside a code block too: which lines are code is what such a line can
    change). Code: :func:`_section_span` counts fences without seeing list
    items. A fence indented like a list item's content may be one, and
    Markdown ends it at the first line less indented (the item ends
    there), so the next fence opens a block where the count closes one
    (Codex, round 8). Any non-blank line in a code block less indented
    than its opening fence is refused, its closing fence too."""
    fence, opened = "", 0
    for n, line in enumerate(above, 1):
        indent = len(line) - len(line.lstrip(" "))
        tag = line[indent + 1:indent + 2]
        if indent <= 3 and line[indent:indent + 1] == "<" and tag and (
                tag.isalpha() or tag in "/!?"):
            return (f"line {n}, {printable(line[:60])!r}, may start HTML, "
                    f"which can hide the section")
        mark = _fence(line)
        if not fence and mark:
            fence, opened = mark, indent
        elif fence and indent < opened and line.strip(" \t"):
            return (f"line {n} is less indented than the fence that opened "
                    f"its code block: Markdown may end the block there and "
                    f"open one at the next fence")
        elif fence and mark and _closes(line, fence):
            fence = ""
    return ""


def record_brief(paths: JournalPaths, task_id: str, brief: str) -> bool:
    """Record what the brief's verbatim section quotes as the Operator's
    words. False when it quotes nothing. Raises ``OSError`` when it cannot
    be written."""
    said = brief_quote(brief)
    if said is None:
        return False
    _append(paths, task_id, BRIEF, {}, said)
    return True


def oks_for(paths: JournalPaths, tip: str) -> list[Entry]:
    """Every landing OK for exactly this commit that still stands
    (:func:`standing_ok`), oldest file first. A missing folder holds none;
    any other read error raises."""
    try:
        names = sorted(p.name for p in folder(paths).iterdir())
    except FileNotFoundError:
        return []
    found = []
    for name in names:
        task_id = name[:-3] if name.endswith(".md") else ""
        if not is_safe_task_id(task_id):
            continue
        ok = standing_ok(paths, task_id)
        if ok is not None and ok.keys["ok"] == tip:
            found.append(ok)
    return found
