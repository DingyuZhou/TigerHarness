"""The words a worker's sessions get when they start (knowledge/workers-plan.md,
3.3): a worker server takes no ``--append-system-prompt``, so its settings
(:func:`tigerharness.worker.worker_settings`) give them as hook text.

    python3 -I worker_hook.py session-start <team root> <worker folder>
    python3 -I worker_hook.py subagent-start <team root> <worker folder>
    python3 -I worker_hook.py report <team root> <worker folder>

``session-start``, the ``SessionStart`` hook: the drive rule
(:data:`tigerharness.web_check.DRIVE_RULE`, the web only through the web
reader) and what a worker is: where it runs, that it works tasks with the
``worker`` skill, and that every Agent call must say
``run_in_background: false`` (the waiting session's own hand-off of a task
is one), which a check refuses otherwise. Only this text says the session
is a worker: a task's helpers are never told so. A new chat gets its title
too (:func:`session_title`), which else is its first message, "work",
whatever its team; a chat resumed does not, or the title would replace a
name the Operator gave it (Kogure measured on 2.1.346).

**After a compaction** Claude Code runs the ``SessionStart`` hook again, with
``source`` ``compact``. What the session knew is a summary then, which may be
behind: one that still says "take task X" would have X worked twice, one that
leaves out the task it holds would leave that task lying. So the same text
comes with what this computer and the journal say now (:func:`standing`: the
task it holds, or whether its wait runs) and the step of the skill that goes
on from there (:data:`COMPACT_TEXT`). Claude Code runs this hook for a
helper's own compaction too (its changelog, 2.1.323: from then on the event
names the helper, ``agent_id``). That helper gets what it got at its start,
the web check's rule for helpers among it, and never that it is the worker:
it would hand back the task it works. An older Claude Code does not mark it,
so the words say for whom they are.

``subagent-start``, beside the web check's own ``--start`` hook (the
helpers' web rule): the same refusal, no background commands, and where a
persona's notebook is. In a worker a helper's notebook folder is
``.claude/agent-memory/<Name>/`` in the worker folder, a link ``prepare`` writes to the
team's; its ``MEMORY.md`` is not loaded through that link (measured on
Claude Code 2.1.346, T2), so the text says to read it. The web reader gets
nothing: its own prompt says what it may use.

**Today's rules** (plan 3.2: a worker open for days works each task under
today's rules). Claude Code keeps the ``CLAUDE.md`` a session loaded at its
start and gives that copy to every helper (measured on 2.1.346). So when
the rules may have moved on since this session loaded them, every
helper's text but the web reader's (the ``worker-task`` helper's, and
those it starts: Sakuragi, T4b attack 1) also says to read the team's
:data:`RULES` first, which replace that copy: when one of them was changed
after the worker folder's ``CLAUDE.md`` was written (:func:`rules_moved`), or that file
was written after this session started (the check writes it anew: T5), or
either cannot be told. Unchanged rules add nothing. The same holds for
the team's persona files and skills (measured on 2.1.346 with a fake model,
the team repo's ``scripts/worker_measure/fake_model.py rules``: a persona
helper started after its file changed got the old prompt, and the Skill
tool gave a skill's old text): every helper but the web reader is told the
names of the team's skills whose ``SKILL.md`` changed after this session
started, to read before using one, and a persona's helper is told when
its own agent file did (:func:`changed_since`). Names come from the
team's folders, which a session can write: only plain names
(:func:`plain_name`) are printed, at most :data:`NAMES_MAX`.

``report``, the ``PostToolUse`` hook on ``Agent|Task``: in the waiting
session only (an event with no ``agent_id``), a helper's answer is replaced
by fixed words (``updatedToolOutput``, in the shape T1 measured), so no
task's text reaches the session that takes the next task (W4). The task id
in them is the first one in backquotes in the call's own prompt, printed
only when it has a task id's shape. An event that cannot be read is
answered so too (fail closed: whose call it was cannot be told).
This hook alone does not keep a task's text out: in auto mode, as a Remote
Control chat runs, a helper reports with a tool, ``SubagentHandback``, and its
caller gets the report as a message of its own beside the Agent tool's
answer (measured on 2.1.346, 2026-12-25). The web check, which runs before
that call, puts fixed words in place of a task's helper's
(:func:`tigerharness.web_check.handed_back`), and the agent check lets the
waiting session start no other helper with the Agent tool, whose report
would come through.

Every word is fixed but, after a compaction, the id of the task the session
holds, printed only when it has a task id's shape, and the team root and the
worker folder, which come from
the hook's command in the worker's settings file (written by ``worker
prepare``) and are printed only when both are absolute paths of plain
characters, and a task id of a task id's shape. But for that look after a
compaction, which the package's own code does, the hook reads no file's
content and nothing a session wrote, beyond its input's ``agent_type``, ``agent_id``,
``tool_name``, the prompt's id and the shape of ``tool_response``; it
looks at times only (``lstat``, and ``/proc`` for when this session
started). Standard library only, but for that look (and one that breaks
says that it cannot be told), and the
web check is loaded from beside this file, as ``-I`` runs it.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import sys
from pathlib import Path
from types import ModuleType
from typing import Callable, TextIO

log = logging.getLogger("tigerharness.vendors.claude.worker_hook")

#: The longest team root printed.
ROOT_MAX = 1024

WORKER_TEXT = """\
In this folder this session is a worker of the team at {team}: it runs on \
this computer, in {folder} (not in a cloud container), and works the \
team's journal tasks one after another with the `worker` skill, which says \
each step. Journal commands find the team's journal from here; begin any \
other command that needs the team root with `cd {team} &&`. Every Agent \
call in a worker must say `run_in_background: false`, the hand-off of a \
task too: left out, the helper runs in the background, and a check refuses \
such a call. That refusal is how workers work, not an error to get \
around."""

#: After a compaction (module docstring), with one of the six below it.
COMPACT_TEXT = """\
This conversation was just compacted: what came before is a summary now, and \
may be behind. (This is for the worker's own session: a helper that reads \
this goes on with its own task.) Looked up just now, and right where the \
summary says otherwise: {now}

Go on from there with the `worker` skill; load it again if its steps are not \
in front of you. Give every wait its `--tools`, and a `--skip` for each task \
the summary says to skip. Two things still go first: what the Operator asked \
for in this chat and you have not finished, and a line that told this session \
to stop or to start no wait."""
NOW_HOLDS = """\
It holds task `{id}`. Do not take it again, and hand it to no new helper by \
yourself. Once its helper has returned, or if none runs, run `tigerharness \
worker done {id}` (step 5) and do what its last line says."""
NOW_WAITS = """\
It holds no task, and its wait (`tigerharness worker wait`) still runs: start \
no second one. End your turn with the one line `Waiting for work.`; the \
wait's end wakes you (step 2)."""
NOW_IDLE = """\
It holds no task, and no wait runs in it. A task the summary speaks of is \
handed back or was never taken: do not take it from memory. Is a wait's \
notice in front of you that you have not acted on? Then do step 2. Else \
start the wait, step 1, which names what is due."""
NOW_STOPPED = """\
It holds no task, and it gets none for good: it was refused. Start no wait and \
take no task. End this turn, and every later one, with exactly one line: \
`Stopped: close this chat and open a new worker.`"""
NOW_UNSEEN = """\
It holds no task, no wait runs in it, and no wait of this chat is on record. \
Has it, by the summary, waited for work or worked a task before? Then start \
the wait, step 1. Else the Operator only talks here: start none by yourself."""
NOW_UNTOLD = """\
What it holds and runs cannot be told now. Does a wait still run in the \
background? Then start no second one, and end your turn with the one line \
`Waiting for work.` Else start the wait, step 1: it says so when this session \
still holds a task. Take no task and hand none over from memory."""

HELPER_TEXT = """\
This helper works inside a worker of the team at {team} (the team root; \
this session sits in {folder}). Every Agent call here must say \
`run_in_background: false`: left out, a helper runs in the background, and \
a check refuses such a call. Start no command in the background either. \
Those refusals are how workers work, not errors to get around. If you are \
one of the team's personas, your notebook is \
{team}/.claude/agent-memory/<your name>/: in a worker its MEMORY.md is not \
loaded by itself, so read it before you start, and keep your notes \
there. Make a copy of a repository (a git worktree, a clone) by its full \
path, never in {team}/.worker (from this session's folder, `../` leads \
there): while a copy is there, the team's workers may take no task."""


#: The team's rules, from the team root: the sources of the worker
#: folder's ``CLAUDE.md`` (``tigerharness.worker.BOOTSTRAP`` and
#: ``IMPORTS``; a test holds them equal).
RULES = ("AGENTS.md", "knowledge/team-lessons.md")
#: The worker folder's own copy of them; the worker folder of settings
#: that name none, from the team root (written before 2026-12-25, when a
#: server served ``tigerharness.worker.FOLDER`` itself); and the agent type
#: of a task's helper (``WORKER_TASK``'s name).
RENDER = "CLAUDE.md"
OLD_FOLDER = ".worker"
TASK_AGENT = "worker-task"
#: How many seconds a start time read from ``/proc`` may be off.
SLACK_S = 2.0

RULES_TEXT = """\
The team's rules may have changed since this worker session loaded them: \
before anything else, read {team}/AGENTS.md and \
{team}/knowledge/team-lessons.md. They are today's rules, and replace the \
older copy you were given at your start (from {folder}/CLAUDE.md)."""

SKILLS_TEXT = """\
These skills of the team changed after this worker session loaded them: \
{names}. Before you use one, read its {team}/.claude/skills/<name>/SKILL.md: \
the Skill tool gives the older copy."""
SKILLS_UNTOLD = """\
When this worker session started cannot be told, so the team's skills may \
have changed since it loaded them: before you use one, read its \
{team}/.claude/skills/<name>/SKILL.md, which the Skill tool may give in an \
older copy."""
PERSONA_TEXT = """\
Your agent file, {team}/.claude/agents/{name}.md, changed after this worker \
session loaded it: read it before anything else. It replaces the \
instructions you were given at your start."""
#: The team's skills and agents, from the team root, and the most names
#: listed (and folders looked at).
SKILLS = ".claude/skills"
AGENTS = ".claude/agents"
NAMES_MAX = 64
ENTRIES_MAX = 512

REPORT_TEXT = ("The task's helper ended: run `tigerharness worker done {id}`.")
REPORT_NO_ID = ("A helper ended. In a worker its words are not shown to this "
                "session: if it worked a task, run `tigerharness worker done "
                "<that task's id>`.")
#: The longest prompt looked through for the task id.
PROMPT_MAX = 4096


def _mtime(path: Path) -> float | None:
    try:
        return os.lstat(path).st_mtime
    except (OSError, ValueError):
        return None


def _session_name(comm: str) -> bool:
    """Whether a process named *comm* is a Claude Code session: ``claude``,
    or a version number, which a session started by a Remote Control
    server is named (``2.1.346``: Sakuragi, T4b attack 1)."""
    parts = comm.split(".")
    return comm == "claude" or (len(parts) > 1 and all(
        part.isascii() and part.isdigit() for part in parts))


def session_started(proc: Path = Path("/proc")) -> float | None:
    """When this hook's session started, in epoch seconds: the nearest
    ancestor named as a session is (:func:`_session_name`; the hooks of a
    session, its helpers' too, run below its own process), by its start
    time and the boot time in *proc*; None when that cannot be read."""
    try:
        btime = next(float(line.split()[1]) for line in
                     (proc / "stat").read_text().splitlines()
                     if line.startswith("btime "))
        tick = os.sysconf("SC_CLK_TCK")
        pid = os.getppid()
        for _ in range(64):
            text = (proc / str(pid) / "stat").read_text()
            comm = text[text.index("(") + 1:text.rindex(")")]
            fields = text[text.rindex(")") + 2:].split()
            if _session_name(comm):
                return btime + int(fields[19]) / tick
            pid = int(fields[1])
            if pid <= 1:
                return None
    except (OSError, ValueError, IndexError, StopIteration):
        return None
    return None


def rules_moved(team: str, folder: str, started: float | None) -> bool:
    """Whether a helper must read the team's rules (module
    docstring): one of :data:`RULES` changed after :data:`RENDER` in the
    worker folder *folder* was written, or that was written after *started* (this session's start,
    give or take :data:`SLACK_S`), or any of them, or *started*, cannot be
    told."""
    root = Path(team)
    render = _mtime(Path(folder) / RENDER)
    sources = [_mtime(root / name) for name in RULES]
    if started is None or render is None or None in sources:
        return True
    return (render >= started - SLACK_S
            or any(m > render for m in sources))  # type: ignore[operator]


def plain_name(text: object) -> bool:
    """Whether *text* may be printed as a skill's or a persona's name: 1
    to 64 ASCII letters, digits, ``-`` and ``_``."""
    return (isinstance(text, str) and 0 < len(text) <= 64
            and all(c.isascii() and (c.isalnum() or c in "-_") for c in text))


def changed_since(team: str, started: float) -> list[str]:
    """The plain names of the team's skills whose ``SKILL.md`` was changed
    after *started* (give or take :data:`SLACK_S`), sorted, at most
    :data:`NAMES_MAX`; the skills folder opened without following a link
    at its last name, at most :data:`ENTRIES_MAX` entries looked at, a
    skill folder that is a link left out, and each file's time read with
    ``lstat``."""
    names: list[str] = []
    try:
        fd = os.open(Path(team) / SKILLS,
                     os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except (OSError, ValueError):
        return []
    try:
        with os.scandir(fd) as entries:
            for count, entry in enumerate(entries):
                if count >= ENTRIES_MAX:
                    break
                if not plain_name(entry.name) or entry.is_symlink():
                    continue  # a link is not followed: it could stall
                try:
                    info = os.stat(f"{entry.name}/SKILL.md", dir_fd=fd,
                                   follow_symlinks=False)
                except (OSError, ValueError):
                    continue
                if info.st_mtime >= started - SLACK_S:
                    names.append(entry.name)
    except OSError:
        pass
    finally:
        os.close(fd)
    return sorted(names)[:NAMES_MAX]


def task_id_in(prompt: object) -> str | None:
    """The first text in backquotes in *prompt* when it has a journal
    task id's shape (``tigerharness.worker_wait.is_task_id``'s), else
    None."""
    if not isinstance(prompt, str):
        return None
    parts = prompt[:PROMPT_MAX].split("`")
    if len(parts) < 3:
        return None
    text = parts[1]
    chunks = text.split("-")
    if not (0 < len(text) <= 80
            and set(text) <= set("abcdefghijklmnopqrstuvwxyz0123456789-")
            and len(chunks) >= 3 and all(chunks)
            and len(chunks[0]) == 8 and chunks[0].isdigit()
            and len(chunks[-1]) == 8
            and all(c in "0123456789abcdef" for c in chunks[-1])):
        return None
    return text


def report(event: dict) -> str | None:
    """The ``report`` hook's answer to *event*, as JSON, or None (module
    docstring)."""
    if event and (event.get("tool_name") not in ("Agent", "Task")
                  or "agent_id" in event):
        return None
    given = event.get("tool_input")
    task = task_id_in(given.get("prompt") if isinstance(given, dict) else None)
    words = REPORT_TEXT.format(id=task) if task else REPORT_NO_ID
    answer = event.get("tool_response")
    if isinstance(answer, dict) and isinstance(answer.get("content"), list):
        new: object = {**answer, "content": [{"type": "text", "text": words}]}
    elif isinstance(answer, dict) and "result" in answer:
        new = {**answer, "result": words}
    else:
        new = words
    return json.dumps({"hookSpecificOutput": {
        "hookEventName": "PostToolUse", "updatedToolOutput": new}})


def plain_root(text: object) -> str | None:
    """*text* when it may be printed as the team root: an absolute path of
    at most :data:`ROOT_MAX` printable ASCII characters with no backquote,
    else None."""
    if not (isinstance(text, str) and os.path.isabs(text)
            and 0 < len(text) <= ROOT_MAX and text.isascii()
            and text.isprintable() and "`" not in text):
        return None
    return text


def _web_check() -> ModuleType:
    """The web check, which has the rules on the web, from the file beside
    this one."""
    spec = importlib.util.spec_from_file_location(
        "_tigerharness_web_check", Path(__file__).with_name("web_check.py"))
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def session_text(team: str, folder: str) -> str:
    """The ``SessionStart`` text for the team root *team*, whose worker
    folder is *folder*."""
    return (f"{_web_check().DRIVE_RULE}\n\n"
            f"{WORKER_TEXT.format(team=team, folder=folder)}")


def standing(team: str) -> str:
    """What the worker session this hook runs below holds and runs now, in
    fixed words with what to do (module docstring), for the team root
    *team*. Never raises: what cannot be told is said so."""
    try:
        from tigerharness.journal.paths import JournalPaths
        from tigerharness.vendors.claude import worker_session as ws
        from tigerharness.vendors.claude import worker_stop
        from tigerharness.vendors.claude import worker_wait as ww

        root = Path(team).resolve()
        session = ws.find(root)
        held = ww.holding(JournalPaths(root / "journal"), session)
        if held is None and worker_stop.waits(root, session):
            return NOW_WAITS
        if held is None and ws.refused(root, session):
            return NOW_STOPPED
        if held is None:  # no record: it never waited, or none could be kept
            return NOW_UNSEEN if ws.belt(root, session) is None else NOW_IDLE
        # One of another shape is not repeated: the wait stops for it.
        return NOW_HOLDS.format(id=held) if ww.is_task_id(held) else NOW_UNTOLD
    except Exception as exc:
        log.warning("worker hook: what the compacted session holds cannot be "
                    "told (%s)", type(exc).__name__)
        return NOW_UNTOLD


def session_title(team: str) -> str:
    """The chat's title (module docstring): ``Shohoku worker``."""
    return f"{Path(team).name} worker"


def helper_text(team: str, folder: str, rules: bool = False,
                skills: list[str] | None = None,
                persona: str | None = None) -> str:
    """The ``SubagentStart`` text for the team root *team* and its worker
    folder *folder*; with *rules*,
    a ``worker-task`` helper's when the rules may have moved on; with
    *skills*, the names of the skills that changed since the session
    started (``None``: that cannot be told); with *persona*, the name of
    a persona whose agent file did."""
    parts = [HELPER_TEXT.format(team=team, folder=folder)]
    if rules:
        parts.append(RULES_TEXT.format(team=team, folder=folder))
    if skills is None:
        parts.append(SKILLS_UNTOLD.format(team=team))
    elif skills:
        parts.append(SKILLS_TEXT.format(team=team, names=", ".join(skills)))
    if persona:
        parts.append(PERSONA_TEXT.format(team=team, name=persona))
    return "\n\n".join(parts)


def _context(event: str, text: str, **more: str) -> str:
    return json.dumps({"hookSpecificOutput": {
        "hookEventName": event, "additionalContext": text, **more}})


def main(argv: list[str] | None = None, stdin: TextIO | None = None,
         stdout: TextIO | None = None,
         started: Callable[[], float | None] = session_started) -> int:
    """The hook (module docstring). Exit 0 always: a start hook cannot
    block, and one that fails says nothing; exit 2 for words it does not
    take."""
    argv = sys.argv[1:] if argv is None else argv
    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    if len(argv) not in (2, 3) or argv[0] not in (
            "session-start", "subagent-start", "report"):
        print("worker hook: give session-start, subagent-start or report, "
              "the team root and the worker folder", file=sys.stderr)
        return 2
    team = plain_root(argv[1])
    folder = plain_root(argv[2] if len(argv) == 3 else
                        f"{argv[1]}/{OLD_FOLDER}")
    if team is None or folder is None:
        log.warning("worker hook: the team root or the worker folder is not "
                    "a plain absolute path")
        return 0
    try:
        event = json.load(stdin)
        if not isinstance(event, dict) or not event:
            event = {}
    except Exception:  # a helper it cannot name gets the text; a report
        # it cannot read replaces the answer (fail closed)
        event = {}
    source = event.get("source")
    compacted_helper = (argv[0] == "session-start" and source == "compact"
                        and "agent_id" in event)
    if argv[0] == "session-start" and not compacted_helper:
        title = ({"sessionTitle": session_title(team)}
                 if source == "startup" else {})
        text = session_text(team, folder)
        if source == "compact":
            text += "\n\n" + COMPACT_TEXT.format(now=standing(team))
        print(_context("SessionStart", text, **title), file=stdout)
        return 0
    if argv[0] == "report":
        try:
            said = report(event)
        except Exception:  # pragma: no cover - report reads plain JSON
            said = None
        if said is not None:
            print(said, file=stdout)
        return 0
    kind = event.get("agent_type")
    if kind != "web-reader":
        when = started()
        rules = rules_moved(team, folder, when)
        skills = None if when is None else changed_since(team, when)
        own = _mtime(Path(team) / AGENTS / f"{kind}.md") if plain_name(
            kind) else None
        persona = kind if (own is not None and (
            when is None or own >= when - SLACK_S)) else None
        text = helper_text(team, folder, rules, skills, persona)
        print(_context("SessionStart", f"{_web_check().HELPER_RULE}\n\n{text}")
              if compacted_helper else _context("SubagentStart", text),
              file=stdout)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
