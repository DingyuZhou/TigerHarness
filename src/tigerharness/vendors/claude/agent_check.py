"""A drive's check on every agent call: the agent runs here (drive-box A1).

The agent tool's ``isolation: "remote"`` starts an agent in Anthropic's
cloud, outside every hook of this computer, and no setting of Claude
Code 2.1.346 turns that off. So :func:`tigerharness.guard_check.drive_settings`
runs this file before every agent call of a drive, with the isolations it
allows as arguments (``worktree``), and the call is blocked (exit 2) when

- the call asks for any other ``isolation``, or cannot be read; or
- an agent definition the session may load names one (:func:`planted`).
  Claude Code applies a definition's ``isolation`` after this hook has
  run, and the call does not show it (attack round 2, measured).

**In a worker** (the worker marker, :data:`WORKER_ENV`, set: the team's
``knowledge/workers-plan.md``, 3.3) a helper must run in the foreground:
one in the background would go on after its task was released and taken
by the next worker, and a helper runs inside its session's process, where
no sweep can end it. So there the call is blocked too when

- its ``run_in_background`` is anything but ``false``: left out, the Agent
  tool runs the helper in the background (its own text; T1); or
- a definition the session may load may give the key ``background`` any
  value but ``false`` (Claude Code 2.1.346 reads it from the file after
  this hook, as it does ``isolation``). Judged by the word, not the key:
  string tests cannot tell a YAML key from the word (T3's attack rounds
  got a key past each try), and with no backslash the key cannot be
  spelled without the word. So the word may stand in a definition's front
  matter only as the line ``background: false``; the body may hold it.
  None of this computer's 57 definitions had it there (T3); or
- the waiting session (a call with no ``agent_id``) starts any helper but
  a task's (:data:`TASK_AGENT`). A helper's report comes to the session
  that started it, and in auto mode only the hand-back of a task's helper
  can be told from those that a task is waiting for, and gets fixed words
  (:func:`tigerharness.web_check.handed_back`): a task's words must never
  reach the session that starts the next one. A task's own helpers start
  whichever they need. This sees Agent calls only: a skill that runs as a
  helper of its own (Claude Code's ``code-review``; none of the team's)
  answers the session that called it, whole (measured on 2.1.346). The
  worker's loop calls none, and no task's report comes that way.

- a task's helper starts an agent that the team's
  ``.claude/settings.json`` names under ``permissions.deny``
  (``Agent(<Name>)``: a teammate who works in another vendor's tool, ADR
  0019, section 10). A drive loads that file, a worker does not. Names are
  compared without case, spaces and punctuation (:func:`_plain`), but the
  exact name of another teammate, with an agent file of their own, is theirs
  (:func:`offered`: ``CodeReview`` beside a denied ``Code-Review``). A file
  that is not there, or cannot be read, refuses nothing: what keeps the
  teammate's tasks theirs is the claim. The words say how to reach them, and
  no name.
- the waiting session's call for a task (one with :data:`TASK_AGENT`) gives
  another ``model`` than the one of the task's persona, or one when their
  agent file names none (:func:`task_model`; it needs ``--team-dir``).
  ``worker take`` said which, from the same function. The Agent tool takes
  four names only (:data:`MODELS`; measured on 2.1.346, a hook's
  ``updatedInput`` too), so a full id counts as its family's name.

The worker's hook texts announce the first; each refusal says why. The
marker only adds refusals.

**The team.** ``--team-dir <absolute path>``, given in a worker's
settings, adds the team root and the folders above it to those read; the
project folder and the session's folder are read as before. A flag with
no absolute path after it blocks every call: the command is not as the
settings write it.

Definitions load when a session starts, so a drive that plants one cannot
use it itself. The guard check that runs before every drive
(:func:`tigerharness.guard_check.check`) reads them the same way, so a
drive does not start, and the Operator is told, while one is there: no
drive loads it, even if it is gone again by the time it would be used.

The definitions read: ``.claude/agents/**/*.md`` in the project folder,
the session's folder and every folder above them, ``~/.claude/agents``
and ``$CLAUDE_CONFIG_DIR/agents``; symlinks followed. Their front matter
(the whole file when it opens none) is read with string tests only (a
session wrote it; team lessons: no regex engine on such text): a line
holding "isolation" must be exactly ``isolation: <allowed>``, a line
with a backslash is refused (a YAML escape can spell the key), and so is
a ``*`` anywhere in the front matter (a YAML alias repeats a node another
line spelled: an anchor on an allowed ``isolation: worktree`` line's key
let ``*k : remote`` set it, T3's attack 4). Anything
the check cannot read in full is refused too: a file that is not a
regular file (a FIFO would hang the check, and a hook that times out lets
the call through), one too big, too many files or folders (a symlinked
folder can loop), a folder that cannot be listed. Plugins' agents are not
read: a drive cannot install a plugin.

What the check says names the folder and a reason from a fixed list,
never the file's name or text: a drive may have written both, and a
session reads a hook's words as the hook's own (team lessons).

Standard library only, run as ``python -I <this file> [--team-dir <team>]
<allowed>...``; it works alone, as an old version unpacked by the watchdog
does.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import sys
import unicodedata
from pathlib import Path
from typing import Iterable, TextIO

log = logging.getLogger("tigerharness.vendors.claude.agent_check")

#: The largest definition read; a bigger one is refused.
FILE_MAX = 256 * 1024
#: The most definition files, and folders, read; more are refused.
FILES_MAX = 500
_TAG = "(drive-box A1)"

#: Every reason the check gives: fixed words, nothing a drive wrote.
NAMES_ISOLATION = "names an isolation other than a worktree"
BACKSLASH = "has a backslash in its front matter"
NOT_A_FILE = "is not a regular file"
TOO_BIG = f"is bigger than {FILE_MAX} bytes"
UNREADABLE = "cannot be read"
UNLISTED = "cannot be listed"
TOO_MANY = f"holds more than {FILES_MAX} files or folders"
ALIAS = "has a '*' (a YAML alias) in its front matter"
SETS_BACKGROUND = ("holds the word 'background' in its front matter other "
                   "than as `background: false`")
#: Where a refusal tells a person to look, by reason.
LOOK_FOR = "'isolation', backslashes and '*'"
LOOK_FOR_BACKGROUND = ("the word 'background' (only the line "
                       "`background: false` may hold it)")

#: Set in a worker's session (``tigerharness.markers.WORKER_ENV``, copied:
#: this file imports nothing of tigerharness; a test holds the two equal).
WORKER_ENV = "TIGERHARNESS_WORKER_UNIT"
TEAM_FLAG = "--team-dir"
#: The agent that works a worker's task (``tigerharness.worker.WORKER_TASK``
#: names it; a test holds the two equal).
TASK_AGENT = "worker-task"
#: The one ``background`` line a definition may hold in a worker.
FOREGROUND = "background: false"
#: The team's settings, and how a rule there names an agent.
SETTINGS = Path(".claude") / "settings.json"
_RULE = "Agent("
NOT_OFFERED = (
    "the team does not offer this agent (permissions.deny in its "
    ".claude/settings.json). For a teammate who works in another vendor's "
    "tool: a helper here would only carry their name, whatever its type. "
    "Give them the part as a job: `tigerharness journal new --persona "
    "<Name> --prd <brief> --important-if <your task>`, then `tigerharness "
    "journal release <your task> --driver <you> --after <that job> "
    "--next-action \"<what to do with the result>\"`. For a question that "
    "only needs reading: `tigerharness ask <their vendor> <prompt.md>`, "
    "with their persona file in the prompt (a vendor that takes no "
    "questions: a job)")

#: The models the Agent tool takes, and Claude Code's other short names for
#: one, of which the first holds a name the tool takes.
MODELS = ("sonnet", "opus", "haiku", "fable")
OTHER_MODELS = ("opusplan", "best")
#: A task's id, as far as it is a folder's name here.
_ID = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")


def front_matter(text: str) -> list[str] | None:
    """The lines between a definition's opening ``---`` line and the next
    line that is exactly ``---``, or None when the first line opens none.
    Lines end at ``\\n`` only. Where Claude Code may end the front matter
    sooner (at ``--- `` or `` ---``), the check reads more, never less."""
    lines = [line.removesuffix("\r")
             for line in text.removeprefix("﻿").split("\n")]
    if lines[0] != "---":
        return None
    for n, line in enumerate(lines[1:], start=1):
        if line == "---":
            return lines[1:n]
    return lines[1:]



def _keys_background(lines: list[str]) -> bool:
    """Whether *lines* may give the key ``background`` a value other than
    false: whether the word, in any case, stands on any of them but a line
    that is exactly :data:`FOREGROUND` (spaces and tabs around it aside).
    The word, not the key: string tests cannot tell YAML's keys (an
    explicit ``?`` key inside a flow mapping, a colon lines later, an
    alias of an anchored value; each of T3's three attack rounds got one
    past them), while the key, with no backslash allowed
    (:data:`BACKSLASH`), cannot be spelled without the word. A line ends
    at ``\\n`` only, so one holding another break YAML may know
    (``\\r``, NEL, LS, PS) is no :data:`FOREGROUND` line. One pass, no
    loop inside it: the check must answer in time (a hook that times out
    lets the call through)."""
    return any("background" in line.casefold()
               and line.strip(" \t") != FOREGROUND for line in lines)


def definition_trouble(text: str, allowed: Iterable[str],
                       foreground: bool = False) -> str | None:
    """Why the definition *text* may start an agent that does not run
    here (one of the fixed reasons), or None. With *foreground* (in a
    worker), also one that may set ``background`` to anything but
    false."""
    ok = {f"isolation: {value}" for value in allowed}
    head = front_matter(text)
    lines = text.split("\n") if head is None else head
    for line in lines:
        if "isolation" in line.casefold() and line.strip() not in ok:
            return NAMES_ISOLATION
    if any("\\" in line for line in lines):
        return BACKSLASH
    keys = _key_lines(text, head)
    if any("*" in line for line in keys):
        return ALIAS
    if foreground and _keys_background(keys):
        return SETS_BACKGROUND
    return None


def _key_lines(text: str, head: list[str] | None) -> list[str]:
    """The lines the alias and ``background`` checks read: the front
    matter *head*; or, where the text opens none for :func:`front_matter`
    but may for a more lenient reader (its first line that holds anything
    but blanks and byte-order marks starts, past those, with ``---``), the
    lines after that one up to the next that is exactly ``---``, or to the
    end; none when the text opens with anything else (no front matter, so
    no keys)."""
    if head is not None:
        return head
    lines = text.split("\n")
    bare = [line.replace("\ufeff", "").strip() for line in lines]
    filled = [n for n, line in enumerate(bare) if line]
    if not filled or not bare[filled[0]].startswith("---"):
        return []
    rest = [line.removesuffix("\r") for line in lines[filled[0] + 1:]]
    return rest[:rest.index("---")] if "---" in rest else rest


def agent_folders(project: Path, cwd: Path, home: Path,
                  config: Path | None = None,
                  team: Path | None = None) -> list[Path]:
    """Every ``agents`` folder a session in *project*, working in *cwd*,
    may load definitions from, once each; with *team* (``--team-dir``),
    those of the team root and above it too, first."""
    seen: list[Path] = []
    for start in (*([team] if team is not None else []), project, cwd):
        for folder in (start, *start.parents):
            seen.append(folder / ".claude" / "agents")
    seen.append(home / ".claude" / "agents")
    if config is not None:
        seen.append(config / "agents")
    return list(dict.fromkeys(seen))


def _read(path: Path) -> str:
    """The text of the regular file *path* (symlinks followed), read
    without waiting and at most :data:`FILE_MAX` bytes; ValueError with a
    fixed reason otherwise."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY
                     | os.O_CLOEXEC)
    except OSError:
        raise ValueError(UNREADABLE) from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(NOT_A_FILE)
        if info.st_size > FILE_MAX:
            raise ValueError(TOO_BIG)
        chunks, size = [], 0
        while size <= FILE_MAX:
            chunk = os.read(fd, FILE_MAX + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        if size > FILE_MAX:  # a file that grew, or says it is empty
            raise ValueError(TOO_BIG)
        return b"".join(chunks).decode("utf-8")
    except OSError:
        raise ValueError(UNREADABLE) from None
    except UnicodeDecodeError:
        raise ValueError(UNREADABLE) from None
    finally:
        os.close(fd)


def named(team: Path, persona: object) -> str:
    """The model that *persona*'s agent file names, whoever's it is, "" when
    none: :func:`tigerharness.persona_model.named`, without that package, but
    for a file with other bytes than UTF-8, which no agent here starts with."""
    if not isinstance(persona, str) or not persona or "/" in persona:
        return ""
    try:
        text = _read(team / ".claude" / "agents" / f"{persona}.md")
    except ValueError:  # a NUL in the name too
        return ""
    front, closed = text.removeprefix("---\n").partition("\n---")[:2]
    if not text.startswith("---\n") or not closed:
        return ""
    said = next((line.partition(":")[2] for line in front.splitlines()
                 if line.startswith("model:")), "")
    said = said.partition(" #")[0].strip().strip("'\"")
    if (said.lower() in ("inherit", "default", "team") or not said[:1].isalnum()
            or len(said) > 100 or "://" in said
            or not all(c.isascii() and (c.isalnum() or c in "._:/[]-")
                       for c in said)):
        return ""
    return said


def persona_of(team: Path, task: str) -> object:
    """What the status of the journal's *task* gives as its persona; None
    when it cannot be read."""
    if not task or not set(task) <= _ID:
        return None
    try:
        return json.loads(_read(team / "journal" / "active" / task
                                / "status.json")).get("persona")
    except (ValueError, AttributeError, RecursionError):
        return None


def task_model(team: Path, task: str) -> str:
    """The ``model`` of the Agent call that hands *task* over, one of
    :data:`MODELS`: that of its persona's agent file, a full id as its
    family's name; "" when the file names none of Claude's, or none of a
    family the tool takes: then the call gives none."""
    name = named(team, persona_of(team, task)).lower().partition("[")[0]
    if name not in (*MODELS, *OTHER_MODELS) and "claude" not in name:
        return ""
    return next((model for model in MODELS if model in name), "")


def _listed(folder: Path) -> bool:
    """Whether *folder* is there to read: False when it is missing or not
    a folder, ValueError when it cannot be told."""
    try:
        return stat.S_ISDIR(os.stat(folder).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        raise ValueError(UNLISTED) from None


def _stop(error: OSError) -> None:
    raise error


def planted(folders: Iterable[Path], allowed: Iterable[str],
            foreground: bool = False) -> tuple[Path, str] | None:
    """The first of *folders* holding a definition that may start an agent
    elsewhere (with *foreground*, in a worker: or in the background), or
    that the check cannot read in full, with the reason (one of the fixed
    reasons); None when there is none."""
    allowed = tuple(allowed)
    files = dirs = 0
    for folder in folders:
        try:
            if not _listed(folder):
                continue
            for root, _subdirs, names in os.walk(folder, onerror=_stop,
                                                 followlinks=True):
                dirs += 1
                for name in sorted(names):
                    files += name.endswith(".md")
                if dirs > FILES_MAX or files > FILES_MAX:
                    return folder, TOO_MANY
                for name in sorted(names):
                    if name.endswith(".md"):
                        why = definition_trouble(
                            _read(Path(root) / name), allowed, foreground)
                        if why:
                            return folder, why
        except OSError:
            return folder, UNLISTED
        except ValueError as exc:
            return folder, str(exc)
    return None


def said(found: tuple[Path, str]) -> str:
    """*found* in words: the folder and the reason, nothing a drive wrote
    but the folder's own path."""
    folder, why = found
    where = {SETS_BACKGROUND: "in the background, where it would outlive "
                              "its task",
             ALIAS: "outside this computer or, in a worker, in the "
                    "background"}.get(why, "outside this computer")
    return (f"an agent definition under {str(folder)!r} {why}, so it may "
            f"start its agent {where}")


def _plain(name: str) -> str:
    """*name* as names are compared here: letters and digits only, in any
    case. Claude Code 2.1.346 does not need the exact name either (its
    program holds a step that normalises it; how far was not measured), so
    this is meant to be at least as lenient."""
    return "".join(c for c in unicodedata.normalize("NFKC", name).casefold()
                   if c.isalnum())


def denied(team: Path) -> set[str]:
    """The agents that the settings of *team* name as not offered, as they
    are written there; none when they cannot be read, which the log says."""
    path = team / SETTINGS
    if not os.path.lexists(path):
        return set()
    try:
        rules = json.loads(_read(path)).get("permissions", {}).get("deny", [])
        names = {rule[len(_RULE):-1] for rule in rules
                 if isinstance(rule, str) and rule.startswith(_RULE)
                 and rule.endswith(")")}
    except (ValueError, AttributeError, TypeError, RecursionError) as exc:
        log.warning("agent check: which agents the team does not offer is "
                    "not known, %s cannot be used (%s): put it right, then "
                    "`tigerharness init --refresh`", path, type(exc).__name__)
        return set()
    return {name for name in names if _plain(name)}


def _has_own_file(team: Path, kind: str) -> bool:
    """Whether *team* has an agent file ``<kind>.md`` that says ``name:
    <kind>``, letter for letter: the name in it, since a disk may not tell
    ``Bo.md`` from ``bo.md``."""
    if "/" in kind:
        return False
    try:
        text = _read(team / ".claude" / "agents" / f"{kind}.md")
    except ValueError:  # a NUL in the name too
        return False
    return any(line.startswith("name:")
               and line.partition(":")[2].strip().strip("'\"") == kind
               for line in front_matter(text) or ())


def offered(team: Path, kind: str) -> bool:
    """Whether *team* offers the agent *kind*: not when its settings deny
    that name, nor one that differs from it only in case, spaces or
    punctuation, unless *kind* is another teammate's own name: both have
    an agent file (a line written by hand as ``Agent(code-review)`` means
    ``Code-Review``). The files are read now, while the session knows those
    of its start: a teammate who joined since is let through here."""
    near = {name for name in denied(team) if _plain(name) == _plain(kind)}
    if not near:
        return True
    return kind not in near and all(
        _has_own_file(team, name) for name in (kind, *near))


def refuse(stderr: TextIO, why: str) -> int:
    log.info("agent call refused: %s", why)
    print(f"refused: {why} {_TAG}", file=stderr)
    return 2


def _team(argv: list[str]) -> tuple[Path | None, list[str]]:
    """The ``--team-dir`` path in *argv* and the rest of it (the allowed
    isolations); ValueError when the flag has no absolute path after it."""
    if TEAM_FLAG not in argv:
        return None, argv
    at = argv.index(TEAM_FLAG)
    if at + 1 >= len(argv) or not os.path.isabs(argv[at + 1]):
        raise ValueError
    return Path(argv[at + 1]), argv[:at] + argv[at + 2:]


def main(argv: list[str] | None = None, stdin: TextIO | None = None,
         stderr: TextIO | None = None, env=None) -> int:
    """The hook: 0 lets the call through, 2 blocks it. Anything that goes
    wrong blocks it: an error exit (1) would let it through."""
    stdin = sys.stdin if stdin is None else stdin
    stderr = sys.stderr if stderr is None else stderr
    env = os.environ if env is None else env
    try:
        team, rest = _team(list(sys.argv[1:] if argv is None else argv))
    except ValueError:
        return refuse(stderr, f"its command gives {TEAM_FLAG} without an "
                              f"absolute path")
    allowed = tuple(rest)
    worker = bool(env.get(WORKER_ENV))
    try:
        call = json.load(stdin)
        where = call["tool_input"].get("isolation")
        background = call["tool_input"].get("run_in_background")
        kind = call["tool_input"].get("subagent_type")
        model = call["tool_input"].get("model")
        prompt = str(call["tool_input"].get("prompt"))
        cwd = Path(call.get("cwd") or os.getcwd())
    except Exception:
        return refuse(stderr, "the call could not be read")
    if where is not None and where not in allowed:
        return refuse(stderr, "a drive starts no agent with isolation other "
                              "than a worktree: it runs here or in one")
    if worker and background is not False:
        return refuse(stderr, "in a worker every Agent call must say "
                              "`run_in_background: false`: left out, the "
                              "helper runs in the background, where it would "
                              "outlive its task. Call it again with that")
    if worker and "agent_id" not in call and kind != TASK_AGENT:
        return refuse(stderr, f"a worker's waiting session starts no helper "
                              f"but `{TASK_AGENT}`, for a task it took: "
                              f"another's report would bring what it read "
                              f"to the session that starts every later task. "
                              f"Queue what the Operator asks for here as a "
                              f"journal task (always, when it needs a web "
                              f"page), or do it here when it needs no "
                              f"reading of others' text")
    if (worker and team is not None and isinstance(kind, str)
            and kind != TASK_AGENT and not offered(team, kind)):
        return refuse(stderr, NOT_OFFERED)
    if worker and "agent_id" not in call and team is not None:
        own = task_model(team, "".join(prompt.split("`", 2)[1:2]))
        if (model or "") != own:
            return refuse(stderr, "this task's helper runs on its persona's "
                                  "model. Call it again " + (
                                      f'with `model: "{own}"`' if own else
                                      "without a `model`: the persona's "
                                      "file names none"))
    try:
        project = Path(env.get("CLAUDE_PROJECT_DIR") or cwd)
        config = env.get("CLAUDE_CONFIG_DIR")
        found = planted(agent_folders(
            project, cwd, Path.home(),
            Path(config).expanduser() if config else None, team),
            allowed, worker)
    except Exception as exc:
        return refuse(stderr, f"the check of the agent definitions failed "
                              f"({type(exc).__name__})")
    if found:
        look = (LOOK_FOR_BACKGROUND if found[1] == SETS_BACKGROUND
                else LOOK_FOR)
        return refuse(stderr, f"{said(found)}. No agent starts until it is "
                              f"fixed or removed: look for {look} in the "
                              f"front matter of the .md files there")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
