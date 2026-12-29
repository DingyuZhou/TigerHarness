"""The files Codex reads in a team's folder (``setup``), beside the ones every
team has. Measured on Codex 0.154 (2026-12-26).

- ``.codex/hooks.json``: the guard before every tool call of a chat somebody
  opens in the team's folder. (A drive has the same hook on its command line
  and does not load this file.) It names this computer's Python and
  tigerharness, so ``.codex/.gitignore`` keeps it out of git, and ``init
  --refresh`` writes it on a new clone.
- ``.codex/agents/<Name>.toml``: each persona as a sub-agent a chat can start
  by name. It says which persona file to read, and holds what Codex wants to
  know before that: the description, and the model when the file pins one. (A
  drive does not load these either: its rules say which file to read.)

**Trust.** Codex runs a hook of a folder only when the user said yes to that
very hook, and skips it otherwise; its own settings, ``config.toml`` in the
user's Codex folder, hold the hook's hash. :func:`trust` has Codex write that
line, for our hook alone: Codex lists the hooks it finds, and only the one
whose command is, word for word, what this file writes is trusted. Whether the
folder itself is trusted stays Codex's own question, when a chat is first
opened there.

**An edit is kept**: a hooks file that is not ours, and a sub-agent file whose
stamp does not fit, stay as they are, with a note. Nothing is written through a
link.
"""
# no logger: init prints what it returns.
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tigerharness import layout
from tigerharness.vendors.answers import NotRead, Refreshed
from tigerharness.vendors.codex.codex_exec import _toml_string

from . import account, command, guard, ready

FOLDER = Path(".codex")
HOOKS = FOLDER / "hooks.json"
IGNORE = FOLDER / ".gitignore"
AGENTS = FOLDER / "agents"
#: This vendor's name in the roster.
NAME = "chatgpt"
#: The user's "leave my Codex settings alone", for the next refresh.
NO_TRUST = FOLDER / "no-trust"
_NO_TRUST = ("`tigerharness init` leaves your own Codex settings alone while "
             "this file is here.\n")
_IGNORED = ("# This computer's paths: `tigerharness init --refresh` writes it "
            "on a new clone.\nhooks.json\nno-trust\n")

#: How much of ``AGENTS.md`` Codex reads; the rest is left out in silence.
MOST_RULES = 32_768

_STAMP = "# From `tigerharness init`, which keeps it current until you edit it: "
_TRUST_S = 20.0
#: Every time limit a version of this file gave the hook; another one is the
#: user's edit. A new :data:`guard.TIMEOUT_S` is added here, the old ones stay.
_TIMEOUTS = (30,)
#: So that asking about hooks neither reads nor renews the login, which a job
#: may be using.
_NO_LOGIN = ("-c", 'cli_auth_credentials_store="ephemeral"')

Shown = Callable[[Path], str]


# ----------------------------------------------------------- the hook


def _entry(team: Path) -> dict[str, Any]:
    return {"type": "command", "command": guard.line(guard.command(team)),
            "timeout": guard.TIMEOUT_S}


def _hooks_text(team: Path) -> str:
    return json.dumps({"hooks": {"PreToolUse": [{"hooks": [_entry(team)]}]}},
                      indent=2) + "\n"


def ours(text: str) -> bool:
    """Whether *text* is a hooks file that some version of this file wrote,
    on some computer, and nothing else: one hook, whose command is our
    guard's, whatever its words for a broken guard were."""
    try:
        data = json.loads(text)
        [(name, [group])] = data["hooks"].items()
        [hook] = group["hooks"]
        shell, flag, inner = shlex.split(hook["command"])
        program, rest = inner.split(" || ", 1)
        python, isolated, script, option, _team = shlex.split(program)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return False
    # Written back, it is the same text: no doubled key, nothing beside it.
    return (text == json.dumps(data, indent=2) + "\n"
            and set(data) == {"hooks"}
            and hook["command"] == shlex.join([shell, flag, inner])
            and name == "PreToolUse" and set(group) == {"hooks"}
            and set(hook) == {"type", "command", "timeout"}
            and hook["type"] == "command"
            and hook["timeout"] in _TIMEOUTS
            and (shell, flag, isolated, option)
            == ("/bin/sh", "-c", "-I", "--team-dir")
            and program == shlex.join(shlex.split(program))
            and re.fullmatch(r"python[\d.]*", Path(python).name) is not None
            and script.endswith("/tigerharness/vendors/codex/guard.py")
            and re.fullmatch(r"\{ \[ \$\? = 2 \] \|\| echo '[^']*' >&2; "
                             r"exit 2; \}", rest) is not None)


def _read(team: Path, name: Path) -> str | None:
    """What the file *name* of *team* holds, None for none. Raises
    ``OSError`` or ``ValueError`` for one that is not plainly the team's."""
    path = team / name
    for each in (name, *name.parents[:-1]):
        if (team / each).is_symlink():
            raise OSError(f"{each} is a link")
    if not os.path.lexists(path):
        return None
    if not path.is_file():
        raise OSError("it is no file")
    return path.read_text(encoding="utf-8")


def _put(team: Path, name: Path, text: str,
         mine: Callable[[str], bool]) -> str:
    """Bring the file *name* of *team* to *text*: ``"created"``, ``"updated"``, ``"current"``,
    ``"edited"`` when what is there is not *mine*, or why it could not be
    done."""
    from tigerharness import init

    try:
        before = _read(team, name)
        if before == text:
            return "current"
        if before is not None and not mine(before):
            return "edited"
        init._replace_file(team / name, text, expected=before)
    except (OSError, ValueError, init._ChangedUnderUs) as exc:
        return f"{type(exc).__name__}: {exc}"
    return "created" if before is None else "updated"


def create(team: Path) -> list[Path]:
    """A new team's hooks file, and what keeps it out of git."""
    team = team.resolve()
    return [team / path for path, text, mine in (
        (HOOKS, _hooks_text(team), ours),
        (IGNORE, _IGNORED, lambda there: False))
        if _put(team, path, text, mine) in ("created", "updated")]


# ----------------------------------------------------- the sub-agents


def _stamped(body: str) -> str:
    return (f"{_STAMP}{hashlib.sha256(body.encode()).hexdigest()[:16]}\n"
            f"{body}")


def _unedited(text: str) -> bool:
    return text == _stamped(text.partition("\n")[2])


def _whole(said: str) -> str:
    """*said* on one line, as UTF-8 can hold it: YAML may read an emoji as
    two halves."""
    return " ".join(said.encode("utf-16", "surrogatepass").decode(
        "utf-16", "replace").split())


def _model(front: dict[str, Any]) -> str | None:
    """The model an agent file pins for Codex; None is the chat's own. A model
    of Claude's, in a team that came from there, is none."""
    from tigerharness import vendors

    said = front.get("model")
    if not isinstance(said, str) or vendors._is_unset(said):
        return None
    said = _whole(said)
    return said if command.takes(said) else None


def _agent_text(team: Path, persona: str) -> str:
    """*persona* as Codex reads a sub-agent."""
    from tigerharness import init

    front = init._agent_front(layout.agent_file(team, persona))
    said = front.get("description")
    if isinstance(said, str):
        said = _whole(said)
    description = said if said and isinstance(said, str) else (
        f"{persona}, of this team.")
    rules = (f"You are {persona}. Before anything else read "
             f"`{layout.AGENTS}/{persona}.md`, which says who you are and how "
             f"you work, and your notebook's index, "
             f"`{layout.NOTEBOOKS}/{persona}/MEMORY.md`, if it is there. Both "
             f"are in the team's folder. Hold that role until you are done.")
    model = _model(front)
    pinned = f"model = {_toml_string(model)}\n" if model else ""
    return _stamped(f"name = {_toml_string(persona)}\n"
                    f"description = {_toml_string(description)}\n{pinned}"
                    f"developer_instructions = {_toml_string(rules)}\n")


def _personas(team: Path) -> list[str]:
    """The personas of the roster that work on Codex and have a persona file;
    every persona file's when the roster cannot be read. (An agent file of
    another kind, one with tools of Claude Code's, say, is none.)"""
    from tigerharness import init, vendors

    here = [n for n in init.list_personas_in_team(team)
            if layout.agent_file(team, n).is_file()]
    try:
        roster = (vendors.read_personas_yaml(team) or {}).get("personas")
    except ValueError:
        roster = None
    if not isinstance(roster, list):
        return here
    works_on = vendors.of_roster(team) or {}
    return [n for n in here if works_on.get(n) == NAME]


def left(team: Path, shown: Shown) -> Refreshed:
    """Take away the sub-agent file of each teammate who works on another tool
    than Codex: a Codex session cannot do their work. One that somebody edited
    stays, with a note; one that ``init`` never wrote is not looked at."""
    from tigerharness import init, vendors

    team = team.resolve()
    changes, notes = [], []
    for name, tool in (vendors.of_roster(team) or {}).items():
        if tool in (NAME, None) or not init._AGENT_NAME_RE.fullmatch(name):
            continue
        file = AGENTS / f"{name}.toml"
        where = shown(team / file)
        try:
            text = _read(team, file)
            if text is None or not text.startswith(_STAMP):
                continue
            if _unedited(text):
                (team / file).unlink()
                changes.append(f"Took {where} away: {name} does not work on "
                               f"Codex.")
                continue
        except (OSError, ValueError) as exc:
            notes.append(f"note: {where} was not looked at "
                         f"({type(exc).__name__}: {exc}). {name} does not "
                         f"work on Codex: delete it if it is there.")
            continue
        notes.append(f"Left the hand-edited {where} unchanged ({name} does "
                     f"not work on Codex: delete it when you no longer need "
                     f"it).")
    return Refreshed(changes, notes)


def persona_files(team: Path, persona: str) -> list[Path]:
    """The files here that go when *persona* leaves the team."""
    return [team / AGENTS / f"{persona}.toml"]


# --------------------------------------------------------- the refresh


def refresh(team: Path, shown: Shown) -> Refreshed:
    """Bring the files up to date; what somebody edited stays, with a note."""
    team = team.resolve()
    wanted = [(HOOKS, _hooks_text(team), ours, "the guard for your chats"),
              (IGNORE, _IGNORED, lambda there: False, "")]
    wanted += [(AGENTS / f"{name}.toml", _agent_text(team, name), _unedited,
                f"{name} as a sub-agent") for name in _personas(team)]
    changes, notes, steps = [], [], []
    for path, text, mine, what in wanted:
        done, where = _put(team, path, text, mine), shown(team / path)
        if done in ("created", "updated"):
            if what:
                changes.append(f"{'Wrote' if done == 'created' else 'Updated'}"
                               f" {where}: {what}.")
        elif done == "edited" and path != IGNORE:
            notes.append(f"Left the hand-edited {where} unchanged (delete it "
                         f"to get the shipped one).")
            if path == HOOKS:
                steps.append(
                    f"note: {where} is not the one TigerHarness writes: no "
                    f"drive starts while it is there, and whether chats here "
                    f"run the guard is for you to check. Delete it and run "
                    f"`tigerharness init --refresh` to get the shipped one.")
        elif done not in ("current", "edited"):
            steps.append(f"note: {where} was left as it is ({done}). Put it "
                         f"right, then run `tigerharness init --refresh`.")
    gone = left(team, shown)
    notes += [*gone.notes, *_rules_note(team, shown)]
    return Refreshed([*changes, *gone.changes], notes, steps)


def _rules_note(team: Path, shown: Shown) -> list[str]:
    path = team / "AGENTS.md"
    size = path.stat().st_size if path.is_file() else 0
    if size <= MOST_RULES:
        return []
    return [f"note: {shown(path)} is {size:,} bytes, and Codex reads the "
            f"first {MOST_RULES:,}: its sessions never see the rest. Shorten "
            f"it, or move a part into a file that it names near its top."]


# --------------------------------------------------------------- trust


def _asked(program: Path, team: Path, method: str,
           params: dict[str, Any]) -> dict[str, Any]:
    """Codex's answer to one question. For this one start alone the folder
    counts as trusted: Codex lists no hook of another."""
    known = f"projects={{{_toml_string(str(team))}={{trust_level=\"trusted\"}}}}"
    said = account._run_codex(
        [str(program), "app-server", "--disable", "plugins", *_NO_LOGIN,
         "-c", known], ready.environment(os.environ)[0], _TRUST_S,
        (*account.HELLO, {"id": 2, "method": method, "params": params}))
    return account._answer(said, 2)


def _listed(program: Path, team: Path) -> dict[str, Any] | None:
    """Our hook, as Codex found it in *team*, None when it is not there."""
    wanted = _entry(team)
    for place in _asked(program, team, "hooks/list",
                        {"cwds": [str(team)]})["data"]:
        for hook in place["hooks"]:
            if (hook["command"] == wanted["command"]
                    and hook["timeoutSec"] == wanted["timeout"]
                    and hook["eventName"] == "preToolUse"
                    and hook["matcher"] is None
                    and hook["sourcePath"] == str(team / HOOKS)):
                return dict(hook)
    return None


def trust(team: Path, wanted: bool = True) -> Refreshed:
    """Have Codex run the hook of :data:`HOOKS` in the user's chats. The
    user's no stands: a hook they switched off in Codex stays off, and
    ``init --no-trust`` (not *wanted*) holds until its file is deleted."""
    team = team.resolve()
    if not wanted:
        _put(team, NO_TRUST, _NO_TRUST, lambda there: False)
    if not wanted or os.path.lexists(team / NO_TRUST):
        return Refreshed()
    try:
        if _read(team, HOOKS) != _hooks_text(team):
            return Refreshed()  # not ours: the refresh said so
    except (OSError, ValueError):
        return Refreshed()
    program = command.program()
    if program is None:
        return Refreshed(steps=[_by_hand("Codex is not on PATH")])
    try:
        hook = _listed(program, team)
        if hook is None:
            return Refreshed(steps=[_not_listed()])
        if not hook["enabled"]:
            return Refreshed(steps=[
                "note: you switched the team's guard off in your Codex "
                "settings, so a chat you open here runs without it. `/hooks` "
                "in such a chat switches it on."])
        if hook["trustStatus"] == "trusted":
            return Refreshed()
        _asked(program, team, "config/batchWrite", {"edits": [{
            "keyPath": f"hooks.state.{_toml_string(hook['key'])}",
            "value": {"enabled": True, "trusted_hash": hook["currentHash"]},
            "mergeStrategy": "replace"}]})
        hook = _listed(program, team)
        if hook is None or hook["trustStatus"] != "trusted":
            return Refreshed(steps=[_by_hand("Codex did not take it")])
    except (NotRead, OSError, ValueError, KeyError, TypeError) as exc:
        return Refreshed(steps=[_by_hand(f"{type(exc).__name__}: {exc}")])
    return Refreshed(changes=[
        "Codex now runs the team's guard in the chats you open in this "
        "folder (its yes to that hook is in your Codex settings, "
        "config.toml)."])


def _not_listed() -> str:
    """With its hooks off (``[features] hooks = false``) Codex lists none, and
    asks about none in a chat either."""
    return ("note: Codex was not told to trust the team's guard (Codex does "
            "not list it), so a chat you open here runs without the guard. "
            "Your Codex may have hooks switched off, and then it does not ask "
            "about them either: in the team's folder, look at the `hooks` "
            "line of `codex features list`. If it says false, `codex features "
            "enable hooks` switches them on, your other hooks too; still "
            "false, or true from the start: look for `hooks` in the team's "
            "`.codex/config.toml`. Then run `tigerharness init --refresh`.")


def _by_hand(why: str) -> str:
    return (f"note: Codex was not told to trust the team's guard ({why}). "
            f"Until it is, a chat you open here runs without the guard, "
            f"unless you say yes when Codex asks about the hook. `tigerharness "
            f"init --refresh` tries again.")


# ------------------------------------------------------------ the rest


@dataclass(frozen=True)
class NoMemory:
    """No setting of Codex's loads a notebook when a session starts;
    ``AGENTS.md`` has the session read it."""

    path: Path
    status: str = "not-there"

    def said(self, where: str) -> str:
        return ""

    def note(self) -> str:
        return ""


def memory(team: Path, notebook: Path | None) -> NoMemory:
    return NoMemory(team / HOOKS)


def loads(team: Path, notebooks: Sequence[Path]) -> str:
    return ""


def hears_stop(team: Path) -> bool:
    return False  # it hears it at its next journal command


def agent_note(name: str, text: str) -> str | None:
    return None


def leftovers(team: Path) -> list[str]:
    return []
