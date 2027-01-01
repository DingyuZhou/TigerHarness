"""Scaffold a new tigerharness persona inside a team folder.

Every persona belongs to a team. A team is a self-contained directory
with this layout::

    <team>/
        AGENTS.md                            -- agent entry point, auto-loaded each session
        CLAUDE.md                            -- imports AGENTS.md for Claude Code
        configs/
            personas.yaml                    -- team's persona registry
            .env                             -- Slack notify token (optional, gitignored)
        skills/                              -- team-shared skills (.md)
        .claude/
            agents/<persona>.md              -- the persona: its agent file
            agent-memory/<persona>/          -- its notebook (Claude Code agent memory)
            settings.json                    -- the three hooks below
            hooks/hard-limits.py             -- PreToolUse guard for the team's hard limits
            hooks/board-watch.py             -- SessionStart watch: wakes a session when a task finishes
            hooks/stop-check.py              -- PostToolUse check: tells a session when to stop its task
            settings.local.json              -- autoMemoryDirectory (machine-local, gitignored)

`tigerharness init` walks the user through:
    1. Pick a persona name.
    2. Pick an existing team (auto-discovered from the cwd) or create one.
    3. Generate templates: agent file, notify .env, registry.

Non-interactive use::

    tigerharness init --persona chief --team tigers --yes
    tigerharness init --persona scout --team tigers --no-slack
"""

from __future__ import annotations

import logging

import os

import argparse
import hashlib
import importlib
import json
import re
import shlex
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator

from . import layout, shims, shipped, vendors
from ._create_once import create_once
from ._logging import ALSO_PRINTED
from .vendors.answers import Refreshed
from .vendors import (
    DEFAULT_VENDOR,
    VENDOR_BACKENDS,
    VENDOR_CLIS,
    normalize_vendor,
)
from .team_text import (
    _AGENTS_MD,
    _AGENTS_MD_BEFORE,
    _AGENTS_MD_LESSONS,
    _AGENTS_MD_MANUAL,
    _AGENTS_MD_OTHER_VENDORS,
    _AGENTS_MD_OTHER_VENDORS_MARKS,
    _AGENTS_MD_PASSAGES,
    _AGENT_BODY_TEMPLATE,
    _AGENT_FRONTMATTER,
    _CHARTER_README,
    _ENV_TEMPLATE,
    _GITIGNORE,
    _GITIGNORE_APPEND_HEADER,
    _GITIGNORE_NOTEBOOKS,
    _GITIGNORE_OTHER_VENDOR,
    _GITIGNORE_OTHER_VENDORS,
    _KNOWLEDGE_README,
    _LESSONS_PAGE,
    _PERSONAS_YAML_DEFAULT_PERSONA_LINE,
    _PERSONAS_YAML_HEADER,
    _PERSONAS_YAML_PREAMBLE,
    _PERSONAS_YAML_VENDOR_BLOCK,
    _PERSONA_ENTRY,
    _SKILLS_README,
    _TEAM_LESSONS,
    _TRAITS_BLOCK_TEMPLATE,
)

if TYPE_CHECKING:  # pragma: no cover
    from . import drive_timer, systemd
    from .vendors.answers import Adapter, Memory, Setup

log = logging.getLogger("tigerharness.init")

# Bundled skills that no longer ship, by skill dir name. On
# ``tigerharness init --refresh`` a team's copy is deleted only when its
# hash is a shipped version of that skill (``shipped.known``), i.e. the team
# never edited it; an edited copy stays where it is, and the refresh names it
# ("retired, left in place"). When you retire a skill, add its name here and
# delete its folder; its registered versions stay in ``_shipped/``.
_RETIRED_SKILLS: frozenset[str] = frozenset({
    "journal-autodrive",
    "workflow-append-steps",
    "sweep-memory",
})


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _bundled_skills_dir() -> Path:
    """The package's ``_bundled_skills/`` directory."""
    return Path(__file__).resolve().parent / "_bundled_skills"


@dataclass
class SkillSync:
    """Outcome of installing/refreshing bundled skills."""

    created: list[Path] = field(default_factory=list)        # newly written
    updated: list[Path] = field(default_factory=list)        # unmodified -> refreshed
    kept_handedited: list[Path] = field(default_factory=list)  # diverged -> left alone
    retired_removed: list[Path] = field(default_factory=list)  # shipped copy -> deleted
    retired_kept: list[Path] = field(default_factory=list)     # edited copy -> left alone

    @property
    def changed(self) -> list[Path]:
        return self.created + self.updated + self.retired_removed


@dataclass
class GitignoreSync:
    """Outcome of creating / topping up a team's ``.gitignore``."""

    path: Path
    created: bool = False                                   # written from scratch
    appended: list[str] = field(default_factory=list)       # patterns added

    @property
    def changed(self) -> bool:
        return self.created or bool(self.appended)

# Valid persona/team names: space-separated words, each starting with
# a letter or digit and continuing with letters, digits, dash,
# underscore. Single internal spaces only -- no leading/trailing or
# consecutive spaces. The names show up in paths, shell snippets
# (quoted at the print site), and YAML scalars, so everything beyond
# this stays rejected.
_NAME_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_-]*(?: [A-Za-z0-9][A-Za-z0-9_-]*)*$"
)

# ---------------------------------------------------------------------------
# Making a team's files (their text: team_text.py)
# ---------------------------------------------------------------------------

# What marks a paragraph of ``personas/<Name>/prompt.md`` as a pointer to
# the tiger-memory briefing: the session-start gate every release wrote
# (v0.3.x to v0.6.2), and the reworded gates and "Cross-session memory"
# paragraphs teams wrote themselves. An agent file made from a prompt
# leaves out each blank-line-delimited paragraph that says either: the
# briefing is gone, and a gate that sends a persona to it would make the
# persona stall on a missing file at every session start.
_BRIEFING_RE = re.compile(r"briefing/README\.md|memories/[^/\s]+/briefing")
#: A paragraph break: a newline, then one or more blank lines (a CR
#: counts as blank, so a prompt saved with CRLF line ends splits the same).
_PARAGRAPH_BREAK_RE = re.compile(r"(\n(?:[ \t\r]*\n)+)")

#: Where the messages that outlive the command point for the details.
_DOCS_URL = "https://github.com/DingyuZhou/TigerHarness/blob/main/docs"

#: What Claude Code accepts as an agent's name, and so the name of its
#: file and notebook folder.
_AGENT_NAME_RE = layout.PERSONA_NAME


def _personas_yaml_header(team: str, *, vendor: str) -> str:
    """The fresh personas.yaml a new team starts from: preamble, the
    team's default vendor block, then the empty roster."""
    return (
        _PERSONAS_YAML_PREAMBLE.format(team=team)
        + _PERSONAS_YAML_VENDOR_BLOCK.format(vendor=vendor)
        + "personas:\n"
    )


# ---------------------------------------------------------------------------
# Name validation
# ---------------------------------------------------------------------------

def _validate_name(value: str, *, kind: str) -> str:
    """Raise ValueError if *value* is unsafe to use as a folder name.

    Folder names appear in paths, shell snippets, and YAML scalars.
    Accept space-separated words of ``[A-Za-z0-9_-]``, each starting
    with an alphanumeric -- i.e. single internal spaces are allowed,
    leading/trailing/consecutive spaces are not. A persona name is one
    word (no spaces): it names the persona's agent file, and Claude Code
    takes an agent's name as one word.
    """
    v = (value or "").strip()
    if not v:
        raise ValueError(f"{kind} name cannot be empty")
    if kind == "persona" and not _AGENT_NAME_RE.fullmatch(v):
        raise ValueError(_persona_name_error(value))
    if not _NAME_RE.fullmatch(v):
        raise ValueError(
            f"invalid {kind} name {value!r}: use letters, digits, '-', "
            f"'_', and single spaces between words (must start with a "
            f"letter or digit)"
        )
    return v


# ---------------------------------------------------------------------------
# Command-prefix detection for "Next steps" output
# ---------------------------------------------------------------------------

def _command_prefix() -> str:
    """Return ``"uv run "`` when ``tigerharness`` isn't on the user's
    ``PATH``.

    A user who installed via ``uv add tigerharness`` (the recommended
    "scoped to this folder" recipe) will have the entrypoint inside
    ``.venv/bin`` but no ``.venv/bin`` on their shell ``PATH`` -- so a
    bare ``tigerharness ...`` line in our "Next steps" output would
    fail with "command not found". Prefixing with ``uv run`` fixes it.

    Cases handled correctly:
      - ``uv add`` inside a uv project    -> prefix is "uv run "
        (also when started by ``uv run``, which puts ``.venv/bin`` on
        this process's ``PATH`` and not on the shell's, and says so in
        ``UV_RUN_RECURSION_DEPTH``)
      - ``uv tool install tigerharness``  -> on PATH, prefix is ""
      - ``pip install`` in active venv    -> on PATH, prefix is ""
      - ``pipx install tigerharness``     -> on PATH, prefix is ""
    """
    if os.environ.get("UV_RUN_RECURSION_DEPTH"):
        return "uv run "
    return "" if shutil.which("tigerharness") else "uv run "


# ---------------------------------------------------------------------------
# Filesystem helpers
# ---------------------------------------------------------------------------

def _write_if_missing(path: Path, content: str, mode: int | None = None) -> bool:
    """Write *content* to *path* iff it doesn't already exist.

    Returns True when a file was created, False when one already existed.
    With *mode*, the file is created with that mode (the umask can only
    take bits away), so it is never readable by others, not even for a
    moment; a symlink there, even one to nothing, counts as a file that
    exists, and is never written through.
    """
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    if mode is None:
        path.write_text(content, encoding="utf-8")
        return True
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    except FileExistsError:  # a symlink to nothing: exists() said no
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(content)
    return True


#: ``configs/.env`` holds the Slack token: only its owner reads it.
ENV_FILE_MODE = 0o600


@dataclass
class EnvMode:
    """What :func:`make_env_private` did: ``status`` is ``"tightened"``,
    ``"private"`` (nothing to do), ``"missing"`` or ``"left"`` (others
    can still read it; ``line`` says why)."""

    status: str
    line: str = ""


def make_env_private(team_dir: Path) -> EnvMode:
    """Take group's and others' access to ``configs/.env`` away: init
    creates it 0600, but an older init left it as the umask made it
    (commonly 0644). Nothing reached through a symlink (``configs/.env``
    or the ``configs`` folder) is changed, since ``chmod`` would change the
    file it leads to, which may be outside the team; it is named in a note
    when that file is open to others."""
    path = team_dir / "configs" / ".env"
    try:
        mode = path.stat().st_mode & 0o7777
    except FileNotFoundError:
        return EnvMode("missing")
    except OSError as exc:
        return EnvMode("left", f"note: configs/.env cannot be checked "
                               f"({type(exc).__name__}: {exc}); make sure "
                               f"only you can read it (it holds the Slack "
                               f"token)")
    if not mode & 0o077:
        return EnvMode("private")
    if path.is_symlink() or path.parent.is_symlink():
        link = ("configs/.env links" if path.is_symlink() else
                "configs/ is a symlink, so configs/.env leads")
        return EnvMode("left", f"note: {link} to a file that "
                               f"group or others can open (mode {mode:o}), "
                               f"so it was left as it is: run `chmod 600` "
                               f"on that file (it holds the Slack token)")
    try:
        os.chmod(path, mode & 0o700)
    except OSError as exc:
        return EnvMode("left", f"note: group or others can open "
                               f"configs/.env (mode {mode:o}), and it could "
                               f"not be made private: "
                               f"{type(exc).__name__}: {exc}")
    log.info("made %s private (mode %o, was %o)", path, mode & 0o700, mode)
    return EnvMode("tightened", f"Made configs/.env private (mode "
                                f"{mode & 0o700:o}, was {mode:o}): it holds "
                                f"the Slack token.")


def discover_teams(search_root: Path) -> list[Path]:
    """Return team directories under *search_root*.

    A directory is a team iff it contains ``configs/personas.yaml``.
    If *search_root* itself is a team, returns just ``[search_root]``;
    otherwise scans its immediate children.
    """
    if (search_root / "configs" / "personas.yaml").exists():
        return [search_root]
    teams: list[Path] = []
    if not search_root.is_dir():
        return teams
    for child in sorted(search_root.iterdir()):
        if child.is_dir() and (child / "configs" / "personas.yaml").exists():
            teams.append(child)
    return teams


def list_personas_in_team(team_dir: Path) -> list[str]:
    """List the team's personas: every name with a persona file
    (:func:`tigerharness.journal.scaffold.persona_file`), from its agent
    files in ``.claude/agents/`` and the ``personas/<Name>/prompt.md``
    folders an older team still has."""
    from .journal.scaffold import persona_file

    names = {p.stem for p in _listing(layout.agents(team_dir), "*.md")}
    names.update(p.name for p in _listing(team_dir / "personas", "*"))
    return sorted(n for n in names if persona_file(team_dir, n) is not None)


# ---------------------------------------------------------------------------
# Team / persona scaffolding
# ---------------------------------------------------------------------------

def _detect_project_dir(team_dir: Path) -> Path | None:
    """Locate the tigerharness checkout near *team_dir* (repos.yaml
    auto-capture).

    Rule (T6 plan S1): walk up from ``team_dir`` at most 3 levels; at
    each level scan the *immediate child directories* for a
    ``pyproject.toml`` whose ``[project] name`` is ``tigerharness``;
    the first hit (sorted order) wins. Returns ``None`` when nothing
    matches -- the caller emits a placeholder, never a silent guess.
    """
    current = team_dir.resolve()
    for _ in range(3):
        parent = current.parent
        if parent == current:
            break
        try:
            with os.scandir(parent) as entries:
                # Sorted names give the order sorted sibling paths did.
                names = sorted(entry.name for entry in entries)
        except OSError:
            names = []
        base = os.fspath(parent)
        for name in names:
            # A level can hold thousands of folders (a /tmp, a test
            # run's base folder: 16,000 a call there made init take
            # seconds), nearly all without a pyproject.toml. One
            # existence probe that raises nothing skips those; a
            # folder that has one gets every check below.
            if name == current.name or not os.access(
                    os.path.join(base, name, "pyproject.toml"), os.F_OK):
                continue
            # (Something is in it, so `name` is a folder or a link to one.)
            child = parent / name
            # The whole probe is guarded: scanning level-mates means
            # touching directories we don't own (e.g. /tmp's
            # systemd-private-* dirs), where even is_file() raises
            # EACCES -- pathlib only swallows the ENOENT class. An
            # unreadable sibling is "not a match", never a crash.
            try:
                py = child / "pyproject.toml"
                if not py.is_file():
                    continue
                text = py.read_text(encoding="utf-8")
            except OSError:
                continue
            # PEP 503 treats project names case-insensitively, and
            # the real pyproject spells it "TigerHarness" (b2-haruko).
            if re.search(
                r'^name\s*=\s*"tigerharness"',
                text,
                re.MULTILINE | re.IGNORECASE,
            ):
                return child
        current = parent
    return None


def _project_line(team_dir: Path, project: Path) -> str:
    """The ``project:`` line of ``configs/repos.yaml`` for *project*,
    relative to the team root, as the file's other paths are."""
    return f"project: {os.path.relpath(project.resolve(), team_dir.resolve())}"


def _project_problem(project: Path) -> str:
    """Why ``--project`` cannot name *project*, or "". The guard reads the
    line without YAML: a ``#`` ends the value, and quotes and spaces at its
    ends go (:func:`tigerharness.hard_limits._repos_read`)."""
    if not project.is_dir():
        return f"--project {project}: there is no such folder"
    path = str(project.resolve())
    if re.search(r"""[^\w./ @%+=,()-]| $""", path):
        return (f"--project {path}: configs/repos.yaml takes a path of "
                f"letters, digits, spaces and . _ - @ % + = , ( ) only")
    return ""


def _scaffold_repos_yaml(team_dir: Path, project: Path | None = None
                         ) -> Path | None:
    """Write ``configs/repos.yaml`` -- the team's path-indirection map.

    Prose and config in a portable team repo reference paths relative
    to the team root (sessions start there); this file is the single
    place a machine-specific layout is recorded. Idempotent: an
    existing file is NEVER rewritten (it may carry hand edits).
    *project* is the folder ``--project`` named; without it, a TigerHarness
    checkout nearby is taken.
    Returns the path when created, ``None`` when left alone.
    """
    path = team_dir / "configs" / "repos.yaml"
    if path.exists():
        return None
    if project is not None:
        project_line = _project_line(team_dir, project)
    elif (found := _detect_project_dir(team_dir)) is not None:
        project_line = _project_line(team_dir, found)
        rel = project_line.partition(" ")[2]
        print(
            f"note: configs/repos.yaml names {rel} as the team's project: "
            f"a TigerHarness checkout found nearby. Change its 'project:' "
            f"line if the team works on something else.",
            file=sys.stderr,
        )
    else:
        project_line = (
            "# project: ../my-project"
            "  # <- set me: path to the repo this team works on"
        )
        print(
            "hint: the team has no project yet; set 'project:' in "
            "configs/repos.yaml to the folder it works on",
            file=sys.stderr,
        )
    content = (
        "# Where this team lives and what it works on.\n"
        "# All paths are relative to the team root (this file's\n"
        "# directory's parent). Sessions start at the team root, so\n"
        "# prose and config reference paths from here.\n"
        "team_root: .\n"
        f"{project_line}\n"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _install_hook_copy(source_file: Path, target: Path,
                       prior: frozenset[str]) -> str:
    """Copy a standard-library hook module into a team, for the adapter's
    ``setup``: ``"created"`` when it was missing, ``"updated"`` when it
    matched a shipped version (*prior*), ``"current"``, or
    ``"hand-edited"``: it matches none, and is left alone."""
    source = source_file.read_text(encoding="utf-8")
    if target.exists():
        on_disk = target.read_text(encoding="utf-8")
        if on_disk == source:
            return "current"
        if _sha256_text(on_disk) not in prior:
            return "hand-edited"
        status = "updated"
    else:
        status = "created"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source, encoding="utf-8")
    target.chmod(0o755)
    return status


def _print_contract_notes(
    team_dir: Path, search_root: Path, operating: str, agents: "AgentsMdSync",
    lessons: "LessonsSync",
) -> None:
    """The ``--refresh`` lines for the two files it would not overwrite:
    an edited OPERATING.md and reworded AGENTS.md passages; and for a page of
    lessons it could not add, or that nothing loads."""
    if operating == "hand-edited":
        where = _format_path(team_dir / "journal" / "OPERATING.md", search_root)
        print(f"note: {where} was edited, so it was left as it is (to take "
              f"the shipped version, rename it and run --refresh again; git "
              f"may not hold your copy)")
    for label in agents.stale:
        print(f"note: {_format_path(agents.path, search_root)} still has "
              f"{label}, reworded, so it was not replaced; update it by hand")
    for note in agents.notes:
        print(f"note: {_format_path(agents.path, search_root)} {note}.")
    if lessons.note or lessons.unloaded:
        print(*_lessons_said(lessons, team_dir, search_root))


def _lessons_said(lessons: "LessonsSync", team_dir: Path,
                  search_root: Path) -> list[str]:
    """What :func:`add_lessons` did, could not do, or found, in a line; none
    for nothing."""
    page = _format_path(team_dir / _LESSONS_PAGE, search_root)
    if lessons.unloaded:
        return [f"note: {page} is there, but the team's AGENTS.md does not "
                f"load it. The line `@{_LESSONS_PAGE}` there would. (Left out "
                f"on purpose? Then leave it so.)"]
    if lessons.note:
        return [f"note: the page of shared lessons was not added "
                f"({lessons.note}). To have one, write {page}, and put the "
                f"line `@{_LESSONS_PAGE}` in the team's AGENTS.md."]
    return [f"Added a page for lessons the whole team shares: {page}" + (
        ", and the section of AGENTS.md that loads it into every session"
        if lessons.loaded else
        "; AGENTS.md has a line of the team's own that loads it")
    ] if lessons.created else []


def _print_persona_notes(
    agent_files: "AgentFileSync", auto_memory: Memory,
) -> None:
    """The ``--refresh`` lines about agent files it could not write and a
    memory setting it would not change."""
    for note in agent_files.notes:
        print(note)
    if auto_memory.note():
        print(auto_memory.note())


#: Where Codex looks for a team's skills, relative to the team root, and
#: what it links to. Claude Code reads ``.claude/skills/``; Codex reads
#: ``.agents/skills/`` and follows a symlink there (verified against Codex
#: CLI 0.154). One folder, two doors -- never a second copy.
AGENTS_SKILLS_LINK = Path(".agents") / "skills"
AGENTS_SKILLS_LINK_TARGET = Path("..") / layout.SKILLS


def ensure_agents_skills_link(team_dir: Path) -> Path | None:
    """Create ``<team>/.agents/skills -> ../.claude/skills`` if absent.

    Returns the link path when this call created it, else ``None``: an
    existing symlink (any target) is left alone, a missing
    ``.claude/skills`` means there is nothing to link yet, a real directory or file
    at that path is left alone with a warning (an operator may keep
    Codex-only skills there on purpose), and an OS that refuses the
    symlink is logged rather than fatal -- Codex then simply does not see
    the team skills until the link is made by hand.
    """
    link = team_dir / AGENTS_SKILLS_LINK
    if link.is_symlink():
        return None
    if not layout.skills(team_dir).is_dir():
        return None  # nothing to link to yet (no bundled skills installed)
    if link.exists():
        log.warning(
            "%s exists and is not a symlink; leaving it alone (an "
            "AI tool that looks there reads it as-is, but it is not the "
            "team's .claude/skills folder)",
            link,
        )
        return None
    try:
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(AGENTS_SKILLS_LINK_TARGET, target_is_directory=True)
    except OSError as exc:
        log.warning(
            "could not create %s -> %s (%s); an AI tool that looks there will "
            "not discover the team skills until that symlink exists",
            link, AGENTS_SKILLS_LINK_TARGET, exc,
        )
        return None
    return link


def install_bundled_skills(team_dir: Path, *, refresh: bool = False) -> SkillSync:
    """Copy the tigerharness package's ``_bundled_skills/`` into the
    team's ``.claude/skills/``.

    Always **installs missing** skills (so a team set up before a skill
    was added picks it up). With ``refresh=True``
    (``tigerharness init --refresh-skills``), it also **updates an
    on-disk skill that is byte-identical to a previously-shipped version**
    (``shipped.known``) -- i.e. the team never customized it, so a
    protocol update propagates -- while a **hand-edited** skill (content
    matching neither the current nor any prior ship) is left untouched.
    Without ``refresh``, existing skills are never rewritten.

    With ``refresh=True`` it also **retires** each skill in
    ``_RETIRED_SKILLS``: a team copy that hashes to a shipped version is
    deleted (with its folder, once empty), and an edited copy is left in
    place and reported, since deleting it would lose the team's work.

    Called from :func:`create_team` (initial scaffold; ``refresh=False``)
    and the ``--refresh-skills`` CLI (``refresh=True``).
    """
    result = SkillSync()
    if refresh:
        _retire_skills(team_dir, result)
    pkg_skills_dir = _bundled_skills_dir()
    if not pkg_skills_dir.is_dir():
        return result
    for skill_dir in sorted(pkg_skills_dir.iterdir()):
        skill_src = skill_dir / "SKILL.md"
        if not skill_src.is_file():
            continue
        content = skill_src.read_text(encoding="utf-8")
        dest = layout.skills(team_dir) / skill_dir.name / "SKILL.md"
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
            result.created.append(dest)
        elif refresh:
            on_disk = dest.read_text(encoding="utf-8")
            if on_disk == content:
                continue  # already current
            if _sha256_text(on_disk) in shipped.known(shipped.skill(skill_dir.name)):
                dest.write_text(content, encoding="utf-8")  # unmodified -> refresh
                result.updated.append(dest)
            else:
                result.kept_handedited.append(dest)  # customized -> leave
    return result


def _retire_skills(team_dir: Path, result: SkillSync) -> None:
    """Delete the team's unedited copies of retired skills (see
    ``_RETIRED_SKILLS``); record edited ones in ``result.retired_kept``."""
    for name in sorted(_RETIRED_SKILLS):
        dest = layout.skills(team_dir) / name / "SKILL.md"
        if not dest.is_file():
            continue
        versions = shipped.known(shipped.skill(name))
        if _sha256_text(dest.read_text(encoding="utf-8")) not in versions:
            log.info("retired skill %s was edited; left in place", dest)
            result.retired_kept.append(dest)
            continue
        dest.unlink()
        try:
            dest.parent.rmdir()  # only when nothing else lives there
        except OSError:
            log.info("kept %s: it holds files besides SKILL.md", dest.parent)
        log.info("removed retired skill %s", dest)
        result.retired_removed.append(dest)


def _gitignore_groups(text: str) -> list[tuple[list[str], list[str]]]:
    """Split .gitignore *text* into ``(comment_lines, pattern_lines)`` groups.

    A group is one comment block plus the run of pattern lines it
    introduces, so appending a missing pattern can carry the comment that
    explains *why* it is ignored. A blank line or a fresh comment block
    closes the current group; a comment block with no patterns under it is
    dropped (it explains nothing appendable). Lines are stripped, so the
    result compares cleanly against an on-disk file.
    """
    groups: list[tuple[list[str], list[str]]] = []
    comments: list[str] = []
    patterns: list[str] = []

    def close() -> None:
        nonlocal comments, patterns
        if patterns:
            groups.append((comments, patterns))
        comments, patterns = [], []

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            close()
        elif line.startswith("#"):
            if patterns:
                close()
            comments.append(line)
        else:
            patterns.append(line)
    close()
    return groups


def _gitignore_rules(text: str) -> set[str]:
    """The rules in .gitignore *text*, each line read the way git reads
    it: lines end at a newline only (``splitlines`` also breaks at a form
    feed or a Unicode line separator), only trailing spaces are trimmed
    (``strip`` also drops leading spaces and tabs, which git keeps), and
    blank lines and comments are skipped. Reading a line more loosely
    than git would count a rule git does not have as present, and a
    shipped line would not be added back.
    """
    lines = (raw.rstrip(" ") for raw in text.split("\n"))
    return {line for line in lines if line and not line.startswith("#")}


def _folder_covered(pattern: str, have: set[str]) -> bool:
    """Whether the lines *have* already ignore everything in the folder a
    shipped *pattern* ``D/`` names, the way that lets a later ``!`` line
    keep one of its files tracked: ``D/*`` or ``D/**``, with the root
    anchor written or not.

    ``D/`` must not be appended after those: git never looks inside a
    folder ignored whole, so it would undo every such ``!`` line (a team
    tracking ``journal/OPERATING.md`` lost it on each refresh). Only an
    anchored ``D/`` counts (a ``/`` before its last one): ``build/``
    matches at any depth, ``build/*`` only at the top.
    """
    folder = pattern.removesuffix("/")
    if folder == pattern or "/" not in folder:
        return False
    stem = folder.removeprefix("/")
    return any(f"{root}{stem}/{tail}" in have
               for root in ("", "/") for tail in ("*", "**"))


def _shipped_gitignore(team_dir: Path) -> str:
    """The template, with the state files that the vendors of this team's
    roster bring."""
    others = _others(team_dir)
    own = vendors.of_drives(team_dir).name
    return "".join([
        _GITIGNORE, *([_GITIGNORE_OTHER_VENDORS] if others else []),
        *([_GITIGNORE_NOTEBOOKS] if others or own != DEFAULT_VENDOR else []),
        *(_GITIGNORE_OTHER_VENDOR.format(vendor=each.name)
          for each in others)])


def sync_gitignore(team_dir: Path, *, refresh: bool = False) -> GitignoreSync:
    """Create, or top up, the team's ``.gitignore`` from ``_GITIGNORE``.

    A team with no ``.gitignore`` gets the whole template. With
    ``refresh=True`` (``tigerharness init --refresh``) an existing file is
    topped up **append-only**: every template pattern the file doesn't
    already carry verbatim is appended at the end under
    :data:`_GITIGNORE_APPEND_HEADER`, along with the template comment that
    explains it. Nothing is removed, reordered, or rewritten -- the team's
    own rules and its edits to shipped rules both survive untouched. This
    is what lets a team scaffolded months ago pick up a newly-shipped
    safety rule (e.g. ``.claude/settings.local.json``) from the same
    command that refreshes its skills.

    Two consequences worth knowing:

    * A shipped pattern the team **deliberately deleted comes back**. Every
      shipped pattern is a "never commit this" rule (secrets, machine-local
      settings, live coordination state), so restoring it is the safe
      default; a team that genuinely wants one gone can follow it with a
      ``!`` negation, which append-only will never disturb.
    * Matching is verbatim on the line as git reads it
      (:func:`_gitignore_rules`), so a reworded equivalent (``foo`` vs
      ``foo/``) reads as missing and gets appended. Mostly that is a
      harmless duplicate, but a shipped folder ``D/`` appended after a
      ``!`` line under it undoes that line: so ``D/*`` and ``D/**``, the
      spelling the docs give for keeping one file of the folder tracked,
      count as present (:func:`_folder_covered`). Rarer spellings of the
      same (``D/**/*``) still get ``D/`` appended.

    Without ``refresh``, an existing file is left exactly as-is.
    """
    path = team_dir / ".gitignore"
    result = GitignoreSync(path=path)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_shipped_gitignore(team_dir), encoding="utf-8")
        result.created = True
        return result
    if not refresh:
        return result
    existing = path.read_text(encoding="utf-8")
    have = _gitignore_rules(existing)
    chunks: list[str] = []
    for comments, patterns in _gitignore_groups(_shipped_gitignore(team_dir)):
        missing = [p for p in patterns
                   if p not in have and not _folder_covered(p, have)]
        if not missing:
            continue
        chunks.extend(comments)
        chunks.extend(missing)
        result.appended.extend(missing)
    if not result.appended:
        return result
    body = "\n".join([_GITIGNORE_APPEND_HEADER, *chunks])
    path.write_text(
        existing.rstrip("\n") + "\n\n" + body + "\n", encoding="utf-8"
    )
    return result


@dataclass
class AgentsMdSync:
    """Outcome of :func:`refresh_agents_md`: the passages replaced, and
    the reworded ones left for a person (both by description)."""

    path: Path
    replaced: list[str] = field(default_factory=list)
    stale: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def refresh_agents_md(team_dir: Path) -> AgentsMdSync:
    """Replace each changed passage of the team's ``AGENTS.md`` that still
    reads exactly as shipped (``_AGENTS_MD_PASSAGES``).

    The file is the team's, so nothing else in it is touched, and a
    passage the team reworded is never rewritten: it is reported in
    ``stale`` when its marker shows it is still there. A missing or
    unreadable file is left alone (``init`` writes it for a new team).
    """
    path = team_dir / "AGENTS.md"
    result = AgentsMdSync(path=path)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        if path.exists():
            log.warning("refresh: cannot read %s: %s", path, exc)
        return result
    new = text
    for label, shipped, current, _ in _AGENTS_MD_PASSAGES:
        if shipped in new:
            new = new.replace(shipped, current, 1)
            result.replaced.append(label)
    # Markers are looked for once every passage that could be replaced
    # was, so a marker that only a replaced passage said draws no note.
    flat = " ".join(new.split())  # however the team wrapped it
    result.stale = [label for label, _, _, marker in _AGENTS_MD_PASSAGES
                    if label not in result.replaced and marker in flat]
    new = _teammates_in_another_tool(team_dir, new, result)
    if new != text:
        path.write_text(new, encoding="utf-8")
    return result


def _teammates_in_another_tool(team_dir: Path, text: str,
                               result: AgentsMdSync) -> str:
    """*text* of the team's ``AGENTS.md`` with the paragraph on teammates
    who work in another vendor's tool, or without it when there are none, so
    that a team with one vendor sees no change (ADR 0019, section 10). While
    nobody can read the roster it stays as it is."""
    there = _AGENTS_MD_OTHER_VENDORS in text
    label = "the teammates who work in another tool (ADR 0019)"
    # Looked for beside the shipped one too: tigerharness 0.8.0 added
    # that one to a paragraph whose heading alone was reworded.
    rest = " ".join(text.replace(_AGENTS_MD_OTHER_VENDORS, "", 1).split())
    reworded = any(mark in rest for mark in _AGENTS_MD_OTHER_VENDORS_MARKS)
    if not _others(team_dir):
        tools = vendors.of_roster(team_dir) if there or reworded else None
        if not tools or None in tools.values():  # whose tool, nobody knows
            return text
        if reworded:
            result.notes.append(
                "has a paragraph on teammates in another tool, in your own "
                "words, and nobody works in another one now: take it out")
        if not there:
            return text
        result.replaced.append(label)
        return text.replace(_AGENTS_MD_OTHER_VENDORS, "", 1)
    if there and reworded:
        result.notes.append(
            "has two paragraphs on teammates in another tool, the shipped one "
            "and one in your own words: take one out")
    if there or reworded:
        return text
    if _AGENTS_MD_BEFORE not in text:
        log.info("refresh: %s has no place for the paragraph on teammates in "
                 "another tool", team_dir / "AGENTS.md")
        result.notes.append(
            "says nothing of the teammates who work in another tool, and the "
            "place for it was reworded: add a paragraph that starts with \"**A "
            "teammate in another tool.**\" and says to reach them with "
            "`tigerharness journal new --persona <Name>` or `tigerharness "
            "ask`, never to play them")
        return text
    result.replaced.append(label)
    return text.replace(_AGENTS_MD_BEFORE,
                        _AGENTS_MD_OTHER_VENDORS + _AGENTS_MD_BEFORE, 1)


#: What of ``AGENTS.md`` loads a file: ``@`` and its path. Nothing does in a
#: comment or in code.
_LOADS_RE = re.compile(r"(?<![`\w])@([^\s\0]+)")
_LOADS_NOTHING_RE = re.compile(
    r"<!--.*?-->|^ {0,3}(```|~~~).*?^ {0,3}\1", re.S | re.M)


def _loads_lessons(team_dir: Path, text: str) -> bool:
    """Whether a line of *text*, the team's ``AGENTS.md``, loads the page,
    however the team wrote its path, through a link to its folder too."""
    page = os.path.realpath(team_dir / _LESSONS_PAGE)
    return any(os.path.realpath(os.path.join(
        team_dir, os.path.expanduser(said))) == page
        for said in _LOADS_RE.findall(_LOADS_NOTHING_RE.sub("", text)))


def _lies_unloaded(team_dir: Path, page: Path, rules: Path) -> bool:
    """Whether the team's own *page* of lessons says something and its *rules*
    do not load it. Not when one is a link: workers refuse to start on rules
    that load a linked page. What cannot be read is not judged."""
    if any(p.is_symlink() for p in (page.parent, page, rules)):
        return False
    try:
        return bool(page.read_bytes().strip()) and not _loads_lessons(
            team_dir, rules.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        log.info("refresh: cannot tell whether %s loads %s: %s", rules, page,
                 exc)
        return False


@dataclass
class LessonsSync:
    """Outcome of :func:`add_lessons`: whether the page was *created*, and
    the line in ``AGENTS.md`` with it (*loaded*); or why not (*note*); or
    that the team's own page is there and nothing loads it (*unloaded*)."""

    created: bool = False
    loaded: bool = False
    note: str = ""
    unloaded: bool = False


def add_lessons(team_dir: Path) -> LessonsSync:
    """Give a team from before the page of shared lessons that page, and the
    section of ``AGENTS.md`` that loads it. Only while there is nothing of
    the page's name: from then on both are the team's, and neither is
    touched, not even to put back a line that somebody took out: the team is
    only told. A line that loads the page already is kept as it is.

    Not through a link in place of ``knowledge/`` or ``AGENTS.md``: the files
    would not be this team's, and the phone's sessions refuse such rules.
    """
    page, rules = team_dir / _LESSONS_PAGE, team_dir / "AGENTS.md"
    if os.path.lexists(page):
        return LessonsSync(unloaded=_lies_unloaded(team_dir, page, rules))
    link = next((p for p in (page.parent, rules) if p.is_symlink()), None)
    if link is not None:
        return LessonsSync(note=f"{link.relative_to(team_dir)} is a link")
    if not rules.exists():
        log.info("refresh: %s has no AGENTS.md to load a page of lessons",
                 team_dir)
        return LessonsSync()
    try:
        text = rules.read_bytes().decode("utf-8")  # its own line endings
        _write_new_file(page, _TEAM_LESSONS)
    except (OSError, UnicodeDecodeError) as exc:
        log.warning("refresh: no page of lessons for %s: %s", team_dir, exc,
                    extra=ALSO_PRINTED)
        return LessonsSync(note=str(exc))
    if _loads_lessons(team_dir, text):
        return LessonsSync(created=True)
    # Before the heading of the shipped text, or at the end of a file that
    # has none; every other byte stays.
    end = "\r\n" if "\r\n" in text else "\n"
    section = _AGENTS_MD_LESSONS.replace("\n", end)
    heading = f"\n{_AGENTS_MD_MANUAL}".replace("\n", end)
    if heading in text:
        new = text.replace(heading, end + section + heading[len(end):], 1)
    else:
        new = text + end * (1 if text.endswith("\n") else 2) + (
            section.removesuffix(end))
    try:
        # It compares what it reads, every line ending as "\n".
        _replace_file(rules, new, expected=text.replace(
            "\r\n", "\n").replace("\r", "\n"))
    except (OSError, _ChangedUnderUs) as exc:
        page.unlink()  # else no refresh would come back to the line
        why = str(exc) or "AGENTS.md changed meanwhile"
        log.warning("refresh: no line for the page of lessons in %s: %s",
                    rules, why, extra=ALSO_PRINTED)
        return LessonsSync(note=why)
    return LessonsSync(created=True, loaded=True)


def refresh_journal_operating_md(team_dir: Path) -> str:
    """``init --refresh`` for the journal's contract: refresh the team's
    ``journal/OPERATING.md`` only while it is an unedited shipped version
    (:func:`tigerharness.journal.scaffold.refresh_operating_md`), and
    write it when the journal has none (deleting an edited copy is how a
    team takes the shipped one back). It never creates a journal:
    ``"absent"`` when the team has no ``journal/`` yet."""
    from tigerharness.journal.scaffold import refresh_operating_md
    journal = team_dir / "journal"
    return refresh_operating_md(
        journal / "OPERATING.md", create=journal.is_dir())


def create_team(
    team_dir: Path, *, include_slack: bool,
    initial_goal: str = "",
    default_vendor: str = DEFAULT_VENDOR,
    project: Path | None = None,
) -> list[Path]:
    """Create the empty scaffold for a team. Returns paths created.

    *include_slack* writes ``configs/.env`` for ``tigerharness notify``:
    the bot token and ``SLACK_ALLOWED_USER_IDS``, whose first id notify
    DMs.
    *initial_goal* (optional, the Operator's words) seeds the charter's
    Mission section instead of the TODO placeholder. *default_vendor*
    seeds personas.yaml's team-wide model vendor block
    (``tigerharness.vendors``); it must be a known name. *project* is the
    folder the team works on, for ``configs/repos.yaml`` and the charter.
    """
    created: list[Path] = []
    vendor = normalize_vendor(default_vendor, where="create_team default_vendor")
    if vendor is None:
        vendor = DEFAULT_VENDOR

    pyaml = team_dir / "configs" / "personas.yaml"
    if _write_if_missing(
        pyaml,
        _personas_yaml_header(team_dir.name, vendor=vendor),
    ):
        created.append(pyaml)

    gi_sync = sync_gitignore(team_dir)  # reads the roster
    if gi_sync.created:
        created.append(gi_sync.path)

    if include_slack:
        env = team_dir / "configs" / ".env"
        if _write_if_missing(env, _ENV_TEMPLATE, ENV_FILE_MODE):
            created.append(env)

    skills = team_dir / "skills" / "README.md"
    if _write_if_missing(skills, _SKILLS_README):
        created.append(skills)

    # Charter + knowledge: every team scaffolds these so personas have
    # a single entry point (charter) and a curated knowledge base
    # (knowledge) wired in from day one. Seeded with TODO markers; the
    # team fills in the specifics during onboarding.
    charter = team_dir / "charter" / "README.md"
    charter_text = _CHARTER_README.format(team=team_dir.name)
    if initial_goal.strip():
        charter_text = charter_text.replace(
            "> TODO: One paragraph -- why this team exists and what "
            "success looks like.",
            f"> {initial_goal.strip()}\n>\n"
            f"> (Operator's words at init time -- refine as the team "
            f"learns.)",
        )
    if project is not None:
        where = str(project.resolve())
        charter_text = charter_text.replace(
            "TODO (path, repo, or product)", f"`{where}`").replace(
            "TODO: the project repo this team owns.", f"The project, `{where}`.")
    if _write_if_missing(charter, charter_text):
        created.append(charter)

    knowledge = team_dir / "knowledge" / "README.md"
    if _write_if_missing(knowledge, _KNOWLEDGE_README.format(team=team_dir.name)):
        created.append(knowledge)

    # AGENTS.md: the always-loaded entry point, for every vendor (Claude
    # Code loads it through the CLAUDE.md its adapter writes) and every
    # persona; the persona-default rule inside is conditional, so a
    # launcher-spawned persona session is never overwritten.
    agents_md = team_dir / "AGENTS.md"
    if _write_if_missing(agents_md, _AGENTS_MD.format(team=team_dir.name)):
        created.append(agents_md)
        # Which loads the page. Beside rules that were here before, only
        # add_lessons writes it, and says what it did to them.
        lessons = team_dir / _LESSONS_PAGE
        if _write_if_missing(lessons, _TEAM_LESSONS):
            created.append(lessons)

    # The files only the vendor's tool reads: its hooks, its settings, ...
    created.extend(team_setup(team_dir).create(team_dir))

    # The skills from the package, and the second door to their folder.
    created.extend(install_bundled_skills(team_dir).created)
    link = ensure_agents_skills_link(team_dir)
    if link is not None:
        created.append(link)
    repos_path = _scaffold_repos_yaml(team_dir, project)
    if repos_path is not None:
        created.append(repos_path)

    return created


def _append_persona_to_yaml(
    yaml_path: Path,
    persona: str,
    description: str,
    team_name: str,
) -> bool:
    """Append a persona entry to personas.yaml.

    Returns True when an entry was appended, False when the persona was
    already present (idempotent).
    """
    entry = _PERSONA_ENTRY.format(persona=persona, description=description)
    if yaml_path.exists():
        text = yaml_path.read_text()
        # Match the exact form `_PERSONA_ENTRY` produces, anchored to the
        # leading indent so a stray substring in a description can't be
        # mistaken for an existing entry.
        if f"  - name: {persona}\n" in text:
            return False
        # Append to an existing file as-is. We intentionally DO NOT
        # inject a `default_persona:` line into yamls that lack one --
        # an older tigerharness install may have had a deliberate
        # reason to omit it, and a silent mid-file edit could
        # surprise an operator who's been managing the yaml by hand.
        # `default_persona:` is seeded only when this function creates
        # a fresh personas.yaml below.
        if not text.endswith("\n"):
            text += "\n"
        # One exception: a team scaffold whose roster is still EMPTY
        # (create_team pre-writes the preamble + vendor block + a bare
        # `personas:` before the first recruit). Nobody has managed
        # that file by hand yet, so seed `default_persona` exactly as
        # the fresh-file branch below would -- the first recruit is the
        # team default, which AGENTS.md and `journal new` rely on.
        if "default_persona:" not in text and not re.search(
            r"^  - name: ", text, re.M,
        ):
            text = re.sub(
                r"^personas:[ \t]*\n",
                lambda m: _PERSONAS_YAML_DEFAULT_PERSONA_LINE.format(
                    persona=persona,
                ) + m.group(0),
                text, count=1, flags=re.M,
            )
        yaml_path.write_text(text + entry)
        return True
    # Fresh file: write preamble + default_persona line + entry. The
    # first persona added becomes the team's default; the operator
    # can edit later.
    yaml_path.parent.mkdir(parents=True, exist_ok=True)
    yaml_path.write_text(
        _PERSONAS_YAML_PREAMBLE.format(team=team_name)
        + _PERSONAS_YAML_DEFAULT_PERSONA_LINE.format(persona=persona)
        + _PERSONAS_YAML_VENDOR_BLOCK.format(vendor=DEFAULT_VENDOR)
        + "personas:\n"
        + entry
    )
    return True


def add_persona(
    team_dir: Path,
    persona: str,
    *,
    description: str = "",
    traits: str = "",
    notes: list[str] | None = None,
) -> list[Path]:
    """Add a persona to a team. Returns paths created or updated; a note
    on the agent file written (the answer ``setup``'s ``agent_note``) goes to *notes*.

    The persona is its agent file, ``.claude/agents/<persona>.md``
    (ADR 0014), written once from :data:`_AGENT_BODY_TEMPLATE` and never
    rewritten; there is no ``prompt.md``. Its description tells Claude
    Code to use it only when it is named, unless it is the team's
    ``default_persona`` (the first persona of a new team).

    Raises ValueError if the persona already has a persona file (an agent
    file, or the ``prompt.md`` of an older team), or if its name cannot
    name an agent file.
    """
    from .journal.scaffold import persona_file

    if not _AGENT_NAME_RE.fullmatch(persona):
        raise ValueError(_persona_name_error(persona))
    agent_path = agent_file_path(team_dir, persona)
    existing = persona_file(team_dir, persona)
    if existing is None and (agent_path.exists() or agent_path.is_symlink()):
        existing = agent_path
    if existing is not None:
        hint = (" Run `tigerharness init --refresh` to make its agent file "
                "from it." if existing.name == "prompt.md" else "")
        raise ValueError(
            f"persona {persona!r} already exists in team {team_dir.name!r} "
            f"({existing}). Remove it to recreate.{hint}"
        )

    yaml_path = team_dir / "configs" / "personas.yaml"
    desc = description or f"{persona} on team {team_dir.name}"
    yaml_changed = _append_persona_to_yaml(
        yaml_path, persona, desc, team_dir.name)

    body = _AGENT_BODY_TEMPLATE.format(persona=persona, team=team_dir.name)
    if traits.strip():
        # The Operator's words land VERBATIM; the polishing happens in
        # the persona's own first interactive session (subscription
        # rail) -- the scaffolder stays LLM-free by design.
        body += _TRAITS_BLOCK_TEMPLATE.format(
            persona=persona, traits=traits.strip(),
        )
    text = render_agent_file(
        persona, desc, body,
        is_default=team_default_persona(team_dir) == persona,
    )
    _write_new_file(agent_path, text)
    note = team_setup(team_dir).agent_note(persona, text)
    if note and notes is not None:
        notes.append(note)
    created: list[Path] = [agent_path]

    if yaml_changed:
        created.append(yaml_path)

    # Existing teams adopt repos.yaml on re-init (b2 finding 1):
    # add_persona is the door an aging team walks through, and the
    # scaffold is idempotent/never-clobber, so this is safe to call
    # unconditionally.
    repos_path = _scaffold_repos_yaml(team_dir)
    if repos_path is not None:
        created.append(repos_path)

    return created


# ---------------------------------------------------------------------------
# Native personas: agent files and the default persona's notebook (ADR 0014)
# ---------------------------------------------------------------------------

def team_setup(team_dir: Path) -> Setup:
    """What writes the files that only the team's vendor reads (the
    adapter's answer ``setup``)."""
    answer: Setup = shims.answer(vendors.of_drives(team_dir), "setup")
    return answer


def __getattr__(name: str) -> Any:
    """A name that moved into the adapter's ``setup`` (the hooks, their
    commands, the settings), for code that still asks for it here (ADR
    0019, section 6)."""
    if not name.startswith("__"):
        moved = importlib.import_module(
            f"{vendors.__name__}.{vendors.VENDORS[DEFAULT_VENDOR].folder}"
            f".setup")
        if hasattr(moved, name):
            return getattr(moved, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def finish_setup(team_dir: Path, *, trust: bool,
                 shown: Callable[[Path], str]) -> list[str]:
    """After a persona joined: the vendor's own files for it, and the tool's
    yes to the team's hook, for a vendor that needs either; in a team with a
    teammate on another vendor, every vendor's files. Returns the lines to
    print."""
    setup = team_setup(team_dir)
    others = _others(team_dir)
    done = []
    if setup.persona_files is not None or others:
        done.append(setup.refresh(team_dir, shown))
    if setup.trust is not None:
        done.append(setup.trust(team_dir, trust))
    done += [_setup_of(each, team_dir, trust, shown) for each in others]
    return [line for each in done
            for line in (*each.changes, *each.notes, *each.steps)]


def _others(team_dir: Path) -> list[Adapter]:
    """The vendors of the team's teammates besides its own; none too when
    the roster cannot be read (the board says so)."""
    found = vendors.others(team_dir)
    return [] if isinstance(found, vendors.NoTool) else found


def _joined(*parts: Refreshed) -> Refreshed:
    """What several steps did, as one."""
    return Refreshed([line for each in parts for line in each.changes],
                     [line for each in parts for line in each.notes],
                     [line for each in parts for line in each.steps])


def _setup_of(vendor: Adapter, team_dir: Path, trust: bool,
              shown: Callable[[Path], str]) -> Refreshed:
    """The files of a *vendor* that only teammates work on (ADR 0019, section
    10, point 5), and its tool's yes to the hook.

    That yes is a line in the user's own settings, and the roster that named
    the vendor is a file a drive can write: so nobody near, no yes, as for
    the drive timer. The user's no (``--no-trust``) is always kept."""
    from . import drive_timer

    setup: Setup = shims.answer(vendor, "setup")
    done = setup.refresh(team_dir, shown)
    # What a new team would have and a refresh does not write.
    new = [f"Wrote {shown(path)}, for {vendor.title}."
           for path in setup.create(team_dir)]
    parts = [done, Refreshed(changes=new)]
    if setup.trust is None:
        return _joined(*parts)
    if not trust or drive_timer._a_person_asked():
        parts.append(setup.trust(team_dir, trust))
    elif done.changes:
        parts.append(Refreshed(steps=[
            f"note: {vendor.title} was not told to trust what changed here, "
            f"since nobody was seen to ask for this. For the chats you open "
            f"here in {vendor.title}, run `tigerharness init --refresh` in "
            f"the team's folder yourself."]))
    return _joined(*parts)


def refresh_setup(team_dir: Path, *, trust: bool,
                  shown: Callable[[Path], str]) -> Refreshed:
    """``--refresh``: the files, and the tool's yes, of the team's vendor and
    of each teammate's; and what a vendor that nobody works on any more
    leaves behind goes (the adapter's ``left``)."""
    setup = team_setup(team_dir)
    done = [setup.refresh(team_dir, shown)]
    if setup.trust is not None:
        done.append(setup.trust(team_dir, trust))
    others = vendors.others(team_dir)
    if isinstance(others, vendors.NoTool):  # nobody knows who left
        return _joined(*done)
    done += [_setup_of(each, team_dir, trust, shown) for each in others]
    used = {vendors.of_drives(team_dir).name, *(v.name for v in others)}
    for name in vendors.VENDORS:
        gone = vendors.adapter(name).setup
        if name not in used and gone is not None and gone.left is not None:
            done.append(gone.left(team_dir, shown))
    return _joined(*done)


def _left_to_a_person(team_dir: Path, timer: bool) -> list[str]:
    """What the tasks of a teammate on another vendor still wait for, after a
    refresh: the vendor test, and a drive *timer* when the team has none."""
    from . import vendor_trial

    others = _others(team_dir)
    if not others:
        return []
    tools = vendors.of_roster(team_dir) or {}
    steps = []
    for each in others:
        # A name is printed only in a name's shape: a session reads this.
        who = ", ".join(n for n, tool in tools.items() if tool == each.name
                        and _AGENT_NAME_RE.fullmatch(n)) or "a teammate"
        if not timer:
            steps.append(
                f"note: {who} works in {each.title}, where only the drive "
                f"timer starts tasks by itself, and this team has none, so "
                f"those tasks wait. `{_command_prefix()}tigerharness drive-timer install "
                f"--team-dir {shlex.quote(str(team_dir))}` turns it on.")
        program = shims.answer(each, "command").program()
        if program is None:
            if not timer:  # else the timer's part said so
                steps.append(f"note: `{vendors.VENDOR_CLIS[each.name]}` was "
                             f"not found: install {each.title} and sign in.")
            continue
        untested = (vendor_trial.refusal(each, str(program))
                    if each.guard_seen is not None else "")
        if untested:
            steps.append(f"note: the tasks of {who} wait: {untested}.")
    return steps


def sync_memory(team_dir: Path) -> Memory:
    """Have the default persona's notebook load in the team's sessions: the
    main session runs as that persona without starting as an agent."""
    default = team_default_persona(team_dir)
    notebook = (layout.notebooks(team_dir.resolve()) / default
                if default and _AGENT_NAME_RE.fullmatch(default) else None)
    return team_setup(team_dir).memory(team_dir, notebook)


def agent_file_path(team_dir: Path, persona: str) -> Path:
    """Where *persona*'s agent file lives in the team."""
    return layout.agent_file(team_dir, persona)


def _persona_name_error(name: str) -> str:
    return (
        f"invalid persona name {name!r}: use one word of letters, digits, "
        f"'-' and '_', starting with a letter or digit (it names the "
        f"persona's agent file and notebook folder, so no spaces)"
    )


def _roster_aliases(persona: str, aliases: object) -> list[str]:
    """The roster's ``aliases`` for *persona* worth naming: strings only,
    each on one line, without the name itself or a repeat (both compared
    case-insensitively)."""
    seen = {persona.casefold()}
    out: list[str] = []
    for alias in aliases if isinstance(aliases, list) else []:
        alias = " ".join(alias.split()) if isinstance(alias, str) else ""
        if alias and alias.casefold() not in seen:
            seen.add(alias.casefold())
            out.append(alias)
    return out


def _agent_description(persona: str, description: str, *,
                       is_default: bool, aliases: object = None) -> str:
    """The agent file's description: the roster's, on one line. Claude
    Code picks a subagent by its description, so every persona but the
    default one says it is used only when named, by its name or any of
    its roster aliases."""
    desc = " ".join(description.split())
    if is_default:
        return desc
    others = _roster_aliases(persona, aliases)
    called = f"{persona} ({', '.join(others)})" if others else persona
    lead = f"Use only when the Operator or a task names {called}."
    return f"{lead} {desc}" if desc else lead


def render_agent_file(
    persona: str, description: str, body: str, *, is_default: bool,
    aliases: object = None,
) -> str:
    """An agent file: front matter (a JSON-quoted ``name`` and
    ``description``, ``model: inherit``, ``memory: project``), a blank
    line, then *body*."""
    description = json.dumps(
        _agent_description(persona, description, is_default=is_default,
                           aliases=aliases),
        ensure_ascii=False,
    )
    head = _AGENT_FRONTMATTER.format(
        name=json.dumps(persona, ensure_ascii=False), description=description)
    return head + body if body.endswith("\n") else head + body + "\n"


def _write_new_file(path: Path, text: str) -> None:
    """Create *path* with *text*, whole or not at all; never replaces
    anything already there (``FileExistsError``), so an agent file is
    written exactly once (:func:`tigerharness._create_once.create_once`)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    create_once(path, text)


_DEFAULT_PERSONA_LINE_RE = re.compile(
    r"^default_persona[ \t]*:[ \t]*(.+?)[ \t]*(?:[ \t]#.*)?$", re.M)


def team_default_persona(team_dir: Path) -> str | None:
    """The team's ``default_persona``, resolved through the roster's
    aliases; without PyYAML, the literal value of that line (init writes
    it in that form), else None."""
    from .journal.scaffold import resolve_default_persona

    name = resolve_default_persona(team_dir)
    if name is not None:
        return name
    try:
        text = (team_dir / "configs" / "personas.yaml").read_text(
            encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    m = _DEFAULT_PERSONA_LINE_RE.search(text)
    if m is None:
        return None
    value = m.group(1)
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value.strip() or None


def _vendor_note(team_dir: Path, persona: str,
                 data: dict | None = None) -> str:
    """A note when *persona* works on another vendor than the team's: where
    its tasks run, and how to give it work. Empty when both are one."""
    from .vendors import resolve_model_policy

    try:
        policy = resolve_model_policy(team_dir, persona, data=data)
    except ValueError as exc:
        return (f"note: {persona}'s vendor in configs/personas.yaml cannot "
                f"be read ({exc}); its agent file was written anyway.")
    own = vendors.of_drives(team_dir)
    if policy.vendor == own.name:
        return ""
    tool = vendors.adapter(policy.vendor)
    if tool.missing():
        return (f"note: {persona} works on {tool.title} (`vendor:` in "
                f"configs/personas.yaml), which cannot run a team's tasks "
                f"yet, so {persona}'s tasks wait.")
    ask = (f" For a question, `tigerharness ask {policy.cli} <prompt.md>`, "
           f"with .claude/agents/{persona}.md named in the prompt."
           if tool.ask is not None else "")
    return (f"note: {persona} works on {tool.title} (`vendor:` in "
            f"configs/personas.yaml): the drive timer starts {persona}'s "
            f"tasks there, once you ran `tigerharness init --refresh` "
            f"yourself. A session of {own.title} cannot be {persona}: to give "
            f"{persona} work, `tigerharness journal new --persona "
            f"{persona}`.{ask}")


def roster_model_note(team_dir: Path) -> str:
    """A note when the roster still sets a model (a 0.6.x
    ``default_model`` or a persona's ``model:``), which nothing reads
    since 0.7: a persona's model is its agent file's ``model:`` line.
    Empty when no model is set, or the roster cannot be read (the
    refresh and ``init`` say so elsewhere when that matters). Without
    PyYAML it stays quiet rather than repeat the reader's warning, which
    the vendor note and the agent-file pass already give."""
    from .vendors import read_personas_yaml, roster_model_settings

    try:
        import yaml  # noqa: F401  (only to know the reader can run)
        team, names = roster_model_settings(read_personas_yaml(team_dir))
    except (ImportError, ValueError):
        return ""
    who = (["the team (`default_model`)"] if team else []) + names
    if not who:
        return ""
    one = len(who) == 1
    return (f"note: configs/personas.yaml sets a model for {', '.join(who)}; "
            f"tigerharness no longer reads {'it' if one else 'them'}. A "
            f"persona uses the calling session's model (`model: inherit` in "
            f"its agent file); to pin one, set `model:` in "
            f".claude/agents/<Name>.md. Delete "
            f"{'that line' if one else 'those lines'} from the roster.")


class _ChangedUnderUs(Exception):
    """The file changed between our read and our replace."""


def _replace_file(path: Path, text: str, *, expected: str | None) -> None:
    """Atomically make *path* hold *text* (same-folder temp file, then a
    rename), keeping its permission bits. *expected* is what was read
    before (None: no file); if the file no longer holds it, nothing is
    replaced and :class:`_ChangedUnderUs` is raised, so a write Claude
    Code made meanwhile is not lost."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.",
                               suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if expected is not None:
            os.chmod(tmp, path.stat().st_mode & 0o7777)
        try:
            now: str | None = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            now = None
        if now != expected:
            raise _ChangedUnderUs
        os.replace(tmp, path)
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)


@dataclass
class AgentFileSync:
    """Outcome of :func:`write_missing_agent_files`."""

    created: list[Path] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _drop_briefing_paragraphs(text: str) -> tuple[str, int]:
    """*text* without its paragraphs that send a persona to the
    tiger-memory briefing (:data:`_BRIEFING_RE`), and how many went. A
    paragraph is a run of lines between blank lines; the rest of the text
    is kept byte for byte."""
    parts = _PARAGRAPH_BREAK_RE.split(text)
    kept: list[str] = []
    dropped = 0
    for i in range(0, len(parts), 2):
        if _BRIEFING_RE.search(parts[i]):
            dropped += 1
        else:
            kept.append(parts[i] + (parts[i + 1] if i + 1 < len(parts) else ""))
    out = "".join(kept)
    if _BRIEFING_RE.search(parts[-1]):
        # The last paragraph went: end on the paragraph before it, not on
        # the blank lines that separated the two.
        out = out.rstrip() + "\n" if out.strip() else ""
    return out, dropped


def _agent_front(path: Path) -> dict[str, Any]:
    """An agent file's front matter, empty when it has none that can be
    read."""
    try:
        text = path.read_text(encoding="utf-8")
        import yaml
    except (OSError, UnicodeDecodeError, ImportError):
        return {}
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---", 3)
    try:
        data = yaml.safe_load(text[4:end]) if end > 0 else None
    except (yaml.YAMLError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _agent_front_name(path: Path) -> str:
    """The ``name`` in an agent file's front matter, "" when it has none
    that can be read."""
    name = _agent_front(path).get("name")
    return name if isinstance(name, str) else ""


def _same_persona(terms: list[str], keys: tuple[str, ...]) -> str:
    """The first of *terms* (a persona's name and aliases) that one of an
    agent file's *keys* (its file stem and front-matter name, casefolded)
    contains, compared case-insensitively; "" when none does."""
    for term in terms:
        if any(term.casefold() in key for key in keys):
            return term
    return ""


def write_missing_agent_files(team_dir: Path) -> AgentFileSync:
    """``init --refresh``: give every roster persona that still has only
    ``personas/<Name>/prompt.md`` an agent file made from it.

    The body is the prompt, less each paragraph that points at the
    tiger-memory briefing (:func:`_drop_briefing_paragraphs`; one note
    counts them, for review). ``prompt.md`` itself is never changed. An
    agent file that exists is never touched, and neither is a persona
    that already has one under another name: an agent file in
    ``.claude/agents/`` whose file name or front-matter ``name`` contains
    the persona's name or a roster alias (case-insensitively) is taken
    for that persona's, and a note suggests renaming or merging it
    instead of writing a second. Agent files that match no roster persona
    are listed in a note. A name that cannot name an agent file, a
    persona with no prompt to start from, and a persona on another vendor
    (the file is still written) each get a note. Needs PyYAML to read the
    roster; without it, or with a roster that does not parse, nothing is
    written and a note says why.
    """
    from .vendors import read_personas_yaml

    result = AgentFileSync()
    try:
        data = read_personas_yaml(team_dir)
    except ValueError as exc:
        result.notes.append(f"note: no agent files were written: {exc}")
        return result
    entries = data.get("personas") if data else None
    if not isinstance(entries, list):
        if data is None:
            result.notes.append(
                "note: no agent files were written: configs/personas.yaml "
                "could not be read as a roster (reading it needs PyYAML, "
                "from tigerharness[all]).")
        return result
    default = team_default_persona(team_dir)
    roster: list[tuple[str, dict]] = []
    for entry in entries:
        name = entry.get("name") if isinstance(entry, dict) else None
        if isinstance(name, str) and name.strip():
            roster.append((name.strip(), entry))
    # The agent files already there, before this run writes any: each
    # with the keys a persona's name is looked for in.
    existing = {
        path: tuple(k.casefold() for k in (path.stem, _agent_front_name(path))
                    if k)
        for path in _listing(layout.agents(team_dir), "*.md")
    }
    owners = {name.casefold() for name, _ in roster}
    matched: set[Path] = set()
    trimmed: list[str] = []
    for name, entry in roster:
        if not _AGENT_NAME_RE.fullmatch(name):
            result.notes.append(
                f"note: skipped persona {name!r}: an agent file's name may "
                f"use only letters, digits, '-' and '_'. Rename the persona "
                f"to give it one.")
            continue
        agent = agent_file_path(team_dir, name)
        terms = [name, *_roster_aliases(name, entry.get("aliases"))]
        # A file named for another roster persona is that persona's, not a
        # copy of this one (Lin.md is not Li's).
        found = [(path, term) for path, keys in existing.items()
                 if path.stem.casefold() not in owners - {name.casefold()}
                 and (term := _same_persona(terms, keys))]
        matched.update(path for path, _ in found)
        if agent.exists() or agent.is_symlink():
            continue
        if found:
            files = ", ".join(f".claude/agents/{p.name}" for p, _ in found)
            result.notes.append(
                f"note: skipped {name}: {files} already looks like {name}'s "
                f"agent file (its name contains {found[0][1]!r}), so no "
                f".claude/agents/{name}.md was written beside it. Rename it "
                f"to .claude/agents/{name}.md and add `memory: project` to "
                f"its front matter, or merge the two by hand.")
            continue
        prompt = team_dir / "personas" / name / "prompt.md"
        try:
            text = prompt.read_text(encoding="utf-8")
        except FileNotFoundError:
            result.notes.append(
                f"note: {name} has no agent file and no "
                f"personas/{name}/prompt.md to make one from; write "
                f".claude/agents/{name}.md by hand.")
            continue
        except (OSError, UnicodeDecodeError) as exc:
            result.notes.append(
                f"note: {name}'s agent file was not written: cannot read "
                f"personas/{name}/prompt.md ({exc}).")
            continue
        body, dropped = _drop_briefing_paragraphs(text)
        whole = bool(dropped) and not body.strip()
        if whole:
            # The briefing is named in the prompt's only paragraph: an agent
            # file with no body would be no persona at all, so copy it.
            body, dropped = text, 0
        description = entry.get("description")
        if not isinstance(description, str):
            description = f"{name} on team {team_dir.name}"
        text = render_agent_file(name, description, body,
                                 is_default=name == default,
                                 aliases=entry.get("aliases"))
        try:
            _write_new_file(agent, text)
        except FileExistsError:
            continue  # written meanwhile: never replace it
        except OSError as exc:
            result.notes.append(
                f"note: could not write .claude/agents/{name}.md ({exc}).")
            continue
        log.info("wrote %s from %s", agent, prompt)
        result.created.append(agent)
        refused = team_setup(team_dir).agent_note(name, text)
        if refused:
            result.notes.append(refused)
        if dropped:
            trimmed.append(f"{name}.md {dropped}")
        if whole:
            result.notes.append(
                f"note: personas/{name}/prompt.md is one paragraph that "
                f"names the tiger-memory briefing, so .claude/agents/"
                f"{name}.md copies it whole; edit the briefing out by hand.")
        vendor_note = _vendor_note(team_dir, name, data)
        if vendor_note:
            result.notes.append(vendor_note)
    if trimmed:
        result.notes.append(
            f"note: the new agent files leave out each prompt paragraph that "
            f"sent the persona to the retired tiger-memory briefing (removed: "
            f"{', '.join(trimmed)}); review those files. Each "
            f"personas/<Name>/prompt.md is unchanged.")
    strays = sorted(p.name for p in existing if p not in matched)
    if strays:
        one = len(strays) == 1
        result.notes.append(
            f"note: .claude/agents/ also holds {', '.join(strays)}, which "
            f"match{'es' if one else ''} no roster persona; a refresh leaves "
            f"{'it as it is' if one else 'them as they are'}.")
    return result


# ---------------------------------------------------------------------------
# Interactive prompts (stdlib only -- no extra deps)
# ---------------------------------------------------------------------------

def _vendor_choices() -> list[str]:
    """Vendor names for the init-time menu, the built-in default first
    (so an Enter keeps a team on it) and the rest alphabetical."""
    rest = sorted(v for v in VENDOR_BACKENDS if v != DEFAULT_VENDOR)
    return [DEFAULT_VENDOR, *rest]


def _prompt_text(question: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    while True:
        line = input(f"{question}{suffix}: ").strip()
        if line:
            return line
        if default:
            return default


def _prompt_optional_text(question: str) -> str:
    """Prompt for free-form text; empty input returns ``""``. Unlike
    ``_prompt_text``, doesn't loop on empty input -- used for opt-in
    fields where ``[skip]`` is a valid answer."""
    return input(f"{question}: ").strip()


def _prompt_yes_no(question: str, default: bool = True) -> bool:
    suffix = "Y/n" if default else "y/N"
    while True:
        line = input(f"{question} [{suffix}]: ").strip().lower()
        if not line:
            return default
        if line in ("y", "yes"):
            return True
        if line in ("n", "no"):
            return False


def _prompt_choice(
    question: str, options: list[str], default_idx: int = 0
) -> int:
    print(question)
    for i, opt in enumerate(options, 1):
        marker = " (default)" if i - 1 == default_idx else ""
        print(f"  {i}. {opt}{marker}")
    while True:
        line = input(f"Selection [{default_idx + 1}]: ").strip()
        if not line:
            return default_idx
        if line.isdigit():
            n = int(line)
            if 1 <= n <= len(options):
                return n - 1
        print(f"  Please enter a number 1-{len(options)}.")


# ---------------------------------------------------------------------------
# Main orchestration
# ---------------------------------------------------------------------------

def init(
    *,
    persona: str | None = None,
    team: str | None = None,
    team_dir: Path | None = None,
    include_slack: bool | None = None,
    goal: str | None = None,
    traits: str | None = None,
    ask_extras: bool = False,
    search_root: Path | None = None,
    vendor: str | None = None,
    project: Path | None = None,
) -> tuple[Path, str, list[Path]]:
    """Run the init flow.

    Any non-None argument suppresses the matching interactive prompt.
    *goal* seeds the new team's charter Mission; *traits* seeds the
    persona prompt's verbatim personality block. Both prompt
    interactively ONLY when *ask_extras* is True (main() sets it for
    interactive runs; direct callers/tests never see a prompt).
    *vendor* seeds a NEW team's default model vendor in personas.yaml
    (``claude`` or ``chatgpt``); it is asked interactively under the same
    *ask_extras* rule and defaults to ``claude`` otherwise. An existing
    team keeps its value untouched -- edit configs/personas.yaml to
    change it. No model is asked for: each agent file says ``model:
    inherit``, and an existing roster that still sets one gets a note
    (:func:`roster_model_note`). *project* is the folder a NEW team works
    on; an existing one keeps its ``configs/repos.yaml``.
    Returns ``(team_dir, persona, created_paths)``.

    Raises:
        ValueError: persona already exists in the team, *vendor* is not a
            known vendor name, or *project* is no folder the team can name.
    """
    if project is not None and (problem := _project_problem(project)):
        raise ValueError(problem)
    root = (search_root or Path.cwd()).resolve()
    created: list[Path] = []

    # 1. persona name
    if persona is None:
        persona = _prompt_text("Persona name", "assistant")
    persona = _validate_name(persona, kind="persona")

    # 2. team selection / creation
    if team is None and team_dir is None:
        existing = discover_teams(root)
        if existing:
            options: list[str] = []
            for t in existing:
                names = list_personas_in_team(t)
                names_str = ", ".join(names) if names else "no personas yet"
                rel = "." if t == root else t.name
                options.append(f"{t.name} ({rel} -- {names_str})")
            options.append("<Create new team>")
            idx = _prompt_choice(
                "\nChoose a team:", options, default_idx=0
            )
            if idx < len(existing):
                final_team_dir = existing[idx]
                team = final_team_dir.name
            else:
                team = _validate_name(
                    _prompt_text("New team name", "tigers"), kind="team"
                )
                final_team_dir = root / team
        else:
            print("\nNo existing teams found in this directory.")
            team = _validate_name(
                _prompt_text("New team name", "tigers"), kind="team"
            )
            final_team_dir = root / team
    elif team_dir is not None:
        final_team_dir = team_dir.resolve()
        if team is None:
            team = final_team_dir.name
        team = _validate_name(team, kind="team")
    else:
        team = _validate_name(team, kind="team")
        final_team_dir = (root / team).resolve()

    # 3. options
    env_path = final_team_dir / "configs" / ".env"
    if include_slack is None:
        if env_path.exists():
            # Don't ask -- nothing for us to write.
            include_slack = False
        else:
            include_slack = _prompt_yes_no(
                "Generate the Slack .env template (for notify)?",
                default=True,
            )

    # 4. create
    is_new_team = not (final_team_dir / "configs" / "personas.yaml").exists()
    # Team default model vendor: asked once, for a NEW team only, and
    # written into personas.yaml (the per-persona vendor note reads it).
    # --vendor skips the prompt; --yes (ask_extras=False) takes claude.
    vendor_name = normalize_vendor(vendor, where="--vendor")
    if not is_new_team and vendor_name is not None:
        print(
            f"note: team {team} already exists, so --vendor is ignored; "
            "its default vendor lives in configs/personas.yaml (edit "
            "`default_vendor` there, or `vendor:` on a persona entry).",
            file=sys.stderr,
        )
    if not is_new_team and project is not None:
        print(
            f"note: team {team} already exists, so --project is ignored; its "
            "project is the 'project:' line of configs/repos.yaml.",
            file=sys.stderr,
        )
    if vendor_name is None and is_new_team and ask_extras:
        choices = _vendor_choices()
        idx = _prompt_choice(
            "\nWhich model vendor should this team use by default?",
            [f"{v} (runs `{VENDOR_CLIS[v]}`)" for v in choices],
            default_idx=0,
        )
        vendor_name = choices[idx]
    if vendor_name is None:
        vendor_name = DEFAULT_VENDOR
    if goal is None and ask_extras and is_new_team:
        try:
            goal = _prompt_optional_text(
                f"Team {team}'s initial goal (one sentence; optional, "
                f"Enter to skip)"
            )
        except (EOFError, OSError):
            goal = ""
    if traits is None and ask_extras:
        try:
            traits = _prompt_optional_text(
                f"{persona}'s initial personality traits (a few words "
                f"or a sentence; optional, Enter to skip)"
            )
        except (EOFError, OSError):
            traits = ""
    if is_new_team:
        created.extend(create_team(
            final_team_dir,
            include_slack=include_slack,
            initial_goal=goal or "",
            default_vendor=vendor_name,
            project=project,
        ))
        for line in _lessons_said(add_lessons(final_team_dir), final_team_dir,
                                  final_team_dir.parent):
            print(line, file=sys.stderr)
        if shutil.which(VENDOR_CLIS[vendor_name]) is None:
            print(
                f"warning: team {team} defaults to vendor {vendor_name!r} "
                f"but its CLI `{VENDOR_CLIS[vendor_name]}` is not on PATH; "
                "install it (and sign in) before a drive.",
                file=sys.stderr,
            )
    elif include_slack:
        if _write_if_missing(env_path, _ENV_TEMPLATE, ENV_FILE_MODE):
            created.append(env_path)

    notes: list[str] = []
    for p in add_persona(
        final_team_dir, persona,
        traits=traits or "",
        notes=notes,
    ):
        if p not in created:
            created.append(p)
    for note in notes:
        print(note, file=sys.stderr)
    vendor_note = _vendor_note(final_team_dir, persona)
    if vendor_note:
        print(vendor_note, file=sys.stderr)
    model_note = roster_model_note(final_team_dir)
    if model_note:
        print(model_note, file=sys.stderr)
    # A no-op once it is set.
    auto_memory = sync_memory(final_team_dir)
    if auto_memory.status == "added" and auto_memory.path not in created:
        created.append(auto_memory.path)
    if auto_memory.note():
        print(auto_memory.note(), file=sys.stderr)

    return final_team_dir, persona, created


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

#: What a team notices when its vendor does not have it, for the one line a
#: new team gets.
_GOES_WITHOUT = {
    "phone": "sessions on your phone (Remote Control)",
    "workers": "workers",
    "board_watch": "a chat that wakes up when a task finishes",
    "web": "web pages in unattended work (such a task asks you instead)",
    "cost": "what a job cost in money",
}


def _maybe_install_remote_control(
    team_dir: Path, args: argparse.Namespace,
) -> None:
    """Install a new team's Remote Control unit unless declined.

    An explicit flag wins; ``--yes`` means install; otherwise ask, with
    yes as the default. A failure is reported and never fails ``init``:
    the team exists either way, and ``tigerharness remote-control
    install`` can be re-run. A team whose vendor has no phone sessions is
    told so, once.
    """
    wanted = args.remote_control
    vendor = vendors.of_drives(team_dir)
    lacks = [words for name, words in _GOES_WITHOUT.items()
             if getattr(vendor, name) is None]
    if lacks:
        print(f"\nOn {vendor.title} a team goes without: {'; '.join(lacks)}. "
              f"The rest works as on any vendor ({_DOCS_URL}/vendors.md).")
    phone = vendor.phone
    if phone is None:
        return
    if wanted is None:
        if args.yes:
            wanted = True
        else:
            try:
                wanted = _prompt_yes_no(
                    "\nRun an always-on Remote Control server for this team "
                    f"(open sessions here from {phone.app})?",
                    default=True,
                )
            except (EOFError, KeyboardInterrupt):
                wanted = False
    if not wanted:
        print(
            "\nRemote Control skipped -- add it later with "
            f"`{_command_prefix()}tigerharness remote-control install "
            f"--team-dir {shlex.quote(str(team_dir))}`."
        )
        return
    result = phone.install(team_dir)
    print()
    for line in result.messages:
        print(("  " if result.ok else "  warning: ") + line)
    if not result.ok:
        print(
            "  The team was created; re-run "
            f"`{_command_prefix()}tigerharness remote-control install "
            f"--team-dir {shlex.quote(str(team_dir))}` once that is fixed."
        )


def _maybe_install_drive_timer(
    team_dir: Path, args: argparse.Namespace,
) -> None:
    """Install a new team's drive timer only when asked (ADR 0014).

    Opt-in, unlike Remote Control: the timer spends subscription quota
    unattended and runs ``claude -p`` with bypassPermissions, so ``--yes``
    leaves it off and the interactive question defaults to no. A failure
    is reported and never fails ``init``.
    """
    from . import drive_timer

    hint = (
        f"`{_command_prefix()}tigerharness drive-timer install "
        f"--team-dir {shlex.quote(str(team_dir))}`"
    )
    called = shims.answer(vendors.of_drives(team_dir), "command").called
    wanted = args.drive_timer
    if wanted is None and not args.yes:
        try:
            wanted = _prompt_yes_no(
                f"\nWork this team's journal on a timer (unattended "
                f"`{called}` drives with bypassPermissions, on your "
                f"subscription)?",
                default=False,
            )
        except (EOFError, KeyboardInterrupt):
            wanted = False
    if not wanted:
        print(f"\nDrive timer off -- turn it on later with {hint}.")
        return
    result = drive_timer.install(team_dir)
    print()
    for line in result.messages:
        print(("  " if result.ok else "  warning: ") + line)
    if not result.ok:
        print(f"  The team was created; re-run {hint} once that is fixed.")


def _refresh_drive_timer(team_dir: Path) -> drive_timer.Result | None:
    """``--refresh``: re-render the drive units this team already owns,
    keeping their settings and the claude and tigerharness they run (not
    whichever this shell finds); never install new ones, never start a
    timer the Operator stopped, and never overwrite a unit edited by hand
    (a note says how to take the new render). None when the team has no
    drive timer."""
    from . import drive_timer

    if not drive_timer.owned_units(team_dir):
        return None
    return drive_timer.install(team_dir, start=False, refresh=True)


def _refresh_remote_control(team_dir: Path) -> systemd.Result | None:
    """``--refresh``: bring the Remote Control unit this team already owns
    to the current render (its limits), with ``daemon-reload`` only: a
    restart would end every phone session of the team. Never installs one.
    None when the team has none (the adapter's ``phone.refresh``)."""
    done = (phone.refresh(team_dir) for phone in vendors.having("phone"))
    return next((result for result in done if result is not None), None)


#: ``configs/.env`` keys nothing reads since ADR 0014: the autodrive
#: family (by prefix) and the Slack-drives switch.
_RETIRED_ENV_PREFIX = "TIGERHARNESS_AUTODRIVE_"
_RETIRED_ENV_KEYS = ("TIGERHARNESS_JOURNAL_SLACK_DRIVES",)
#: ``configs/.env`` keys only the retired inbound Slack bridge read (phase
#: 5): its Socket Mode token and the tiger-memory binary its lanes ran.
#: Named by a refresh, never shown. Its ops channel,
#: ``SLACK_NOTIFY_CHANNEL``, is in use again: the drive feed posts there.
_BRIDGE_ENV_KEYS = ("SLACK_APP_TOKEN", "TIGER_MEMORY_CLI")
#: Where a leftover note points for retiring the bridge, the tiger-memory
#: doctor and the rest by hand.
_MIGRATION_DOC = "docs/upgrading.md in the tigerharness repo"
_ENV_KEY_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")


def _autodrive_pid(path: Path) -> int | None:
    """The pid ``journal/.autodrive.json`` names when that process still
    runs (read from ``/proc``, never signalled), else None."""
    from .journal import owner

    try:
        pid = json.loads(path.read_text(encoding="utf-8")).get("pid")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    return pid if (owner.PROC_ROOT / str(pid)).is_dir() else None


def _listing(folder: Path, pattern: str) -> list[Path]:
    """*folder*'s entries matching *pattern*; none when it is missing or
    cannot be read (a note is not worth failing a refresh over)."""
    try:
        return sorted(folder.glob(pattern)) if folder.is_dir() else []
    except OSError:
        return []


def leftover_notes(team_dir: Path, *, home: Path | None = None) -> list[str]:
    """One line per leftover of the features ADR 0014 removed (and of the
    roster's model lines, :func:`roster_model_note`), for ``init
    --refresh`` to print. Nothing is read from a value or changed: ``.env``
    keys are named, never shown. *home* locates the systemd user
    unit directory scanned for the retired bridge's units (testing)."""
    notes: list[str] = []
    try:
        env_lines = (team_dir / "configs" / ".env").read_text(
            encoding="utf-8", errors="replace").splitlines()
    except OSError:
        env_lines = []
    keys = [m.group(1) for m in map(_ENV_KEY_RE.match, env_lines) if m]
    retired = list(dict.fromkeys(
        k for k in keys
        if k.startswith(_RETIRED_ENV_PREFIX) or k in _RETIRED_ENV_KEYS))
    if retired:
        notes.append(f"note: configs/.env still sets {', '.join(retired)}; "
                     f"nothing reads them since the drive timer replaced "
                     f"autodrive. Delete those lines.")
    if (team_dir / "configs" / "workflow.yaml").is_file():
        notes.append("note: configs/workflow.yaml is left over; workflow "
                     "tasks are retired and nothing reads it. Delete it "
                     "when you no longer need it.")
    playbooks = _listing(team_dir / "workflow", "*.md")
    if playbooks:
        notes.append(f"note: workflow/ holds {len(playbooks)} playbook(s) "
                     f"nothing reads any more (workflow tasks are retired). "
                     f"Turn any you still use into a task brief, then "
                     f"delete them.")
    entries = _listing(team_dir / "journal" / "deferred", "*")
    if entries:
        notes.append(f"note: journal/deferred/ holds {len(entries)} "
                     f"entr{'y' if len(entries) == 1 else 'ies'}; the inbox "
                     f"is retired and no drive reads it. Make each a task "
                     f"(`tigerharness journal new`), then delete it.")
    pid = _autodrive_pid(team_dir / "journal" / ".autodrive.json")
    if pid is not None:
        notes.append(f"note: journal/.autodrive.json names pid {pid}, and a "
                     f"process with that number is running: the old "
                     f"autodrive daemon may still drive this journal. Look "
                     f"with `ps -p {pid} -o args`; if it is autodrive, stop "
                     f"it (`kill {pid}`) before the drive timer runs.")
    notes.extend(_bridge_leftover_notes(team_dir, keys, home=home))
    notes.extend(_memory_leftover_notes(team_dir, home=home))
    model_note = roster_model_note(team_dir)
    if model_note:
        notes.append(model_note)
    return notes


def _bridge_leftover_notes(
    team_dir: Path, env_keys: list[str], *, home: Path | None = None,
) -> list[str]:
    """The retired inbound Slack bridge's leftovers (phase 5): its lane
    file in this team, the index and env file in the team's parent (the
    bridge served every team of one root), its ``.env`` keys, and any
    ``slack-bridge-*.service`` unit whose config resolves into that
    parent. Read-only, like every leftover note."""
    from . import systemd
    from .dismiss import bridge_units_of_root

    notes: list[str] = []
    if (team_dir / "configs" / "slack-bridge.yaml").is_file():
        notes.append("note: configs/slack-bridge.yaml is the retired Slack "
                     "bridge's lane file. Only notify's deprecated allowlist "
                     "fallback still reads it: put the user id in "
                     "SLACK_ALLOWED_USER_IDS in configs/.env, then delete it.")
    root = team_dir.parent
    for name, what in (("slack-bridge.yaml", "lane index"),
                       ("multi-bridge.env", "environment file")):
        if (root / name).is_file():
            notes.append(f"note: {root / name} is the retired Slack bridge's "
                         f"{what}; nothing reads it. Delete it once the "
                         f"bridge is stopped ({_MIGRATION_DOC}).")
    bridge_keys = [k for k in dict.fromkeys(env_keys) if k in _BRIDGE_ENV_KEYS]
    if bridge_keys:
        revoke = (" Revoke the app-level token in Slack too."
                  if "SLACK_APP_TOKEN" in bridge_keys else "")
        notes.append(f"note: configs/.env still sets {', '.join(bridge_keys)}; "
                     f"only the retired Slack bridge read them. Delete those "
                     f"lines.{revoke}")
    for unit in bridge_units_of_root(root, systemd.default_unit_dir(home)):
        notes.append(f"note: {unit} runs the retired Slack bridge for "
                     f"{root}, which this tigerharness no longer has. Stop, "
                     f"disable and remove it ({_MIGRATION_DOC}).")
    return notes


def _memory_leftover_notes(team_dir: Path, *,
                           home: Path | None = None) -> list[str]:
    """Retired tiger-memory's leftovers (phase 6): the drive-thread
    registry, the stores under ``memories/``, the team defaults file, a
    SessionStart hook or settings ``env`` key that runs or configures it,
    the doctor's systemd user units for this team, and each
    ``personas/<Name>/prompt.md`` an agent file has replaced. Read-only,
    like every leftover note: names, never values."""
    from . import systemd
    from .dismiss import memory_doctor_units_of

    notes: list[str] = []
    if (team_dir / "journal" / ".drive-sessions.json").is_file():
        notes.append("note: journal/.drive-sessions.json is the retired "
                     "drive-thread registry; nothing reads it since "
                     "tiger-memory retired. Delete it.")
    if (team_dir / "memories").is_dir():
        notes.append("note: memories/ holds tiger-memory stores, which "
                     "nothing reads any more. Copy each persona's into its "
                     "notebook with `tigerharness memory export` (it never "
                     "overwrites a notebook), curate the result, then delete "
                     "memories/.")
    if (team_dir / "configs" / "tiger-memory.defaults.yaml").is_file():
        notes.append("note: configs/tiger-memory.defaults.yaml is left "
                     "over; only tiger-memory read it. Delete it.")
    notes += team_setup(team_dir).leftovers(team_dir)
    unit_dir = systemd.default_unit_dir(home)
    doctor = memory_doctor_units_of(team_dir, unit_dir)
    if doctor:
        notes.append(
            f"note: {unit_dir} holds the retired tiger-memory doctor's "
            f"units for this team: {', '.join(sorted(u.name for u in doctor))}"
            f". What they run is gone; disable the timer, then remove the "
            f"units and the script they run ({_MIGRATION_DOC}).")
    replaced = [p.parent.name
                for p in _listing(team_dir / "personas", "*/prompt.md")
                if agent_file_path(team_dir, p.parent.name).is_file()]
    if replaced:
        notes.append(
            f"note: personas/<Name>/prompt.md is left over for "
            f"{', '.join(replaced)}: each has its agent file "
            f"(.claude/agents/<Name>.md), which is what loads now. Trim the "
            f"agent file to what the persona needs, then delete its "
            f"personas/<Name>/ folder.")
    return notes


def _format_path(p: Path, base: Path) -> str:
    """Format *p* relative to *base* when possible, else as-is."""
    try:
        return str(p.relative_to(base))
    except ValueError:
        return str(p)


def _resolve_refresh_target(
    args: argparse.Namespace, search_root: Path,
) -> Path | None:
    """Pick the team to refresh-skills for. Honours --team-dir and
    --team explicitly; otherwise uses the unique-team-in-cwd
    convention. Returns the team dir, or ``None`` (after printing an
    error) if the team is ambiguous / missing.
    """
    if args.team_dir:
        team_dir = Path(args.team_dir).resolve()
        if not (team_dir / "configs" / "personas.yaml").is_file():
            print(
                f"error: --team-dir {team_dir} is not a team "
                "(no configs/personas.yaml).",
                file=sys.stderr,
            )
            return None
        return team_dir
    if args.team:
        team_dir = search_root / args.team
        if not (team_dir / "configs" / "personas.yaml").is_file():
            print(
                f"error: no team named {args.team!r} under {search_root}.",
                file=sys.stderr,
            )
            return None
        return team_dir
    existing = discover_teams(search_root)
    if not existing:
        print(
            f"error: no teams found under {search_root}. "
            "Pass --team-dir or run `tigerharness init --persona <name>` "
            "to scaffold one first.",
            file=sys.stderr,
        )
        return None
    if len(existing) > 1:
        names = ", ".join(t.name for t in existing)
        print(
            f"error: multiple teams found ({names}); pass --team <name> "
            "to disambiguate.",
            file=sys.stderr,
        )
        return None
    return existing[0]


def _say_whats_new(team_dir: Path) -> None:
    """The end of a refresh: what the team can switch on now, once."""
    from . import whats_new

    for line in whats_new.tell(team_dir):
        print(line)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for ``tigerharness init``."""
    parser = argparse.ArgumentParser(
        prog="tigerharness init",
        description="Create a persona inside a tigerharness team folder.",
    )
    runs = " or ".join(
        f"{v} (runs `{a.ask.runs if a.ask else vendors.VENDOR_CLIS[v]}`)"
        for v in _vendor_choices() for a in [vendors.adapter(v)])
    parser.add_argument("--persona", help="Persona name (skips the prompt).")
    parser.add_argument("--team", help="Team name (skips the team picker).")
    parser.add_argument(
        "--team-dir",
        help="Custom team directory (default: <search-root>/<team>).",
    )
    parser.add_argument(
        "--no-slack",
        action="store_true",
        help="Skip the Slack .env template (the bot token "
             "`tigerharness notify` sends with).",
    )
    parser.add_argument(
        "--yes", "-y",
        action="store_true",
        help="Accept defaults non-interactively: without --persona, the "
             "persona 'assistant'; without --team, the first team found "
             "here, or a new one named 'tigers'. A new team also gets a "
             "Remote Control server; see --no-remote-control.",
    )
    parser.add_argument(
        "--dir",
        default=".",
        help="Directory to search for existing teams "
             "(default: current directory).",
    )
    parser.add_argument(
        "--goal", default=None,
        help="The new team's initial goal (one sentence) -- seeds the "
             "charter's Mission section. Skips the interactive prompt.",
    )
    parser.add_argument(
        "--project", default=None, type=Path, metavar="FOLDER",
        help="The folder a NEW team works on: written to configs/repos.yaml, "
             "so that its teammates may edit there, and into its charter.",
    )
    parser.add_argument(
        "--traits", default=None,
        help="The persona's initial personality traits -- recorded "
             "verbatim in its agent file (.claude/agents/<Name>.md) with "
             "a first-session instruction to expand them into a full "
             "prompt. Skips the prompt.",
    )
    parser.add_argument(
        "--vendor", default=None,
        help=f"A NEW team's default model vendor: {runs}. Skips the prompt; "
             f"--yes takes {DEFAULT_VENDOR}. Written to configs/personas.yaml as "
             "`default_vendor`. (No --model: a persona's model is the "
             "`model:` line of its agent file, `inherit` by default.)",
    )
    rc_group = parser.add_mutually_exclusive_group()
    rc_group.add_argument(
        "--remote-control", dest="remote_control", action="store_true",
        default=None,
        help="For a NEW team: install its always-on Remote Control server "
             "(a systemd user unit, Linux) without asking. This is the "
             "default with --yes.",
    )
    rc_group.add_argument(
        "--no-remote-control", dest="remote_control", action="store_false",
        help="For a NEW team: skip the Remote Control server.",
    )
    dt_group = parser.add_mutually_exclusive_group()
    dt_group.add_argument(
        "--drive-timer", dest="drive_timer", action="store_true",
        default=None,
        help="For a NEW team: install the drive timer, which works the "
             "journal with unattended drives (systemd user "
             "units, Linux). Off by default, and --yes does not turn it "
             "on: it spends subscription quota and runs with "
             "bypassPermissions.",
    )
    dt_group.add_argument(
        "--no-drive-timer", dest="drive_timer", action="store_false",
        help="For a NEW team: skip the drive timer without asking.",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Don't create a persona; instead bring an existing team's "
             "shipped files current. Skills: install any missing one, "
             "refresh any that is byte-identical to a previously-shipped "
             "version, leave hand-edited ones untouched. .gitignore: "
             "append any missing line from the shipped template "
             "(append-only -- nothing is removed or rewritten). "
             ".agents/skills: the symlink through which other AI tools "
             "discover skills is recreated if missing. The hard-limits guard: installed if "
             "missing, refreshed if it is an unmodified earlier ship, left "
             "alone if hand-edited; the board watch and the stop check the "
             "same way. journal/OPERATING.md: refreshed if it "
             "is an unmodified earlier ship, written if the journal has "
             "none, left alone if edited. AGENTS.md: a passage a release "
             "changed is replaced only where it still reads exactly as "
             "shipped; a reworded one is named for you to update. Agent "
             "files: a roster persona with only personas/<Name>/prompt.md "
             "gets .claude/agents/<Name>.md made from it (never rewritten "
             "once it exists). The default persona's notebook: set to load "
             "when a session starts, if nothing is set (the machine-local "
             "settings file is merged; a different value or an unparseable "
             "file is left alone, with a note). The "
             "drive timer: its units are "
             "re-rendered with their settings kept, only if the team "
             "already has one. A teammate on another vendor (`vendor:` in "
             "the roster): that vendor's files too, and back once the line "
             "is gone. Last, it says once what is new and not switched on "
             "(`tigerharness whats-new`). Idempotent.",
    )
    parser.add_argument(
        "--no-trust", action="store_true",
        help="Leave the AI tool's own settings in your home folder alone. "
             "Without this, a tool that runs a team's hook only after your "
             "yes gets that yes, for the guard's hook alone, so that the "
             "chats you open in the team's folder run it; with it, the tool "
             "asks you there. A later --refresh remembers it.",
    )
    parser.add_argument(
        "--refresh-skills",
        action="store_true",
        help="Alias for --refresh (kept for existing scripts). Note it "
             "now syncs .gitignore too.",
    )
    args = parser.parse_args(argv)

    # --refresh bypasses persona creation entirely. Resolve the target
    # team (the existing-team discovery flow), then bring its shipped
    # files current: bundled skills, the journal's OPERATING.md, changed
    # AGENTS.md passages, the .gitignore template, the guard and the drive
    # units. All are non-destructive -- an edited skill, OPERATING.md or
    # AGENTS.md passage is left alone, and the .gitignore is only ever
    # appended to.
    if args.refresh or args.refresh_skills:
        search_root = Path(args.dir).resolve()
        team_dir = _resolve_refresh_target(args, search_root)
        if team_dir is None:
            return 1
        if args.refresh_skills and not args.refresh:
            print(
                "note: --refresh-skills now syncs .gitignore too; "
                "--refresh is the current spelling (same behavior)."
            )
        sync = install_bundled_skills(team_dir, refresh=True)
        for p in sync.retired_kept:
            print(f"note: retired, left in place: "
                  f"{_format_path(p, search_root)} (this skill no longer "
                  f"ships; your copy was edited, so delete it yourself when "
                  f"you are done with it)")
        gi = sync_gitignore(team_dir, refresh=True)
        operating = refresh_journal_operating_md(team_dir)
        agents = refresh_agents_md(team_dir)
        lessons = add_lessons(team_dir)
        agent_files = write_missing_agent_files(team_dir)
        auto_memory = sync_memory(team_dir)
        link = ensure_agents_skills_link(team_dir)
        own = refresh_setup(team_dir, trust=not args.no_trust,
                            shown=lambda p: _format_path(p, search_root))
        env_mode = make_env_private(team_dir)
        timer = _refresh_drive_timer(team_dir)
        own = _joined(own, Refreshed(steps=_left_to_a_person(
            team_dir, timer is not None)))
        timer_quiet = timer is None or (timer.ok and not timer.changed
                                        and not timer.messages)
        # R-11: a refresh that could not re-render the units is a failure.
        refresh_rc = 0 if timer is None or timer.ok else 1
        if not timer_quiet:
            print("Drive timer:" if timer.ok else "Drive timer (failed):")
            for line in timer.messages:
                print(f"  {line}")
        # After the drive timer's: its reload must not be what applies a
        # Remote Control unit, which is checked just before it is written.
        # Never a failed refresh: a unit left as it was is still safe, and
        # a landing whose refresh fails is undone.
        server = _refresh_remote_control(team_dir)
        server_quiet = server is None or not server.messages
        if not server_quiet:
            print("Remote Control:" if server.ok
                  else "Remote Control (a step failed):")
            for line in server.messages:
                print(f"  {line}")
        for note in leftover_notes(team_dir):
            print(note)
        if (not sync.changed and not gi.changed and link is None
                and operating not in ("created", "updated")
                and not agents.replaced and not lessons.created
                and not agent_files.created
                and auto_memory.status != "added"
                and not own.changes and timer_quiet and server_quiet
                and env_mode.status != "tightened"):
            where = _format_path(team_dir, search_root)
            if own.steps:
                # Files are current, but the operator still has a step.
                msg = (
                    f"Bundled skills and .gitignore are already up to date "
                    f"under {where}/; the step below is left."
                )
            else:
                msg = (
                    f"Nothing to do -- bundled skills and .gitignore are "
                    f"already up to date under {where}/."
                )
            if sync.kept_handedited:
                msg += (
                    f" ({len(sync.kept_handedited)} hand-edited skill(s) "
                    f"left unchanged.)"
                )
            print(msg)
            _print_contract_notes(team_dir, search_root, operating, agents,
                                  lessons)
            _print_persona_notes(agent_files, auto_memory)
            for line in (*own.notes, *own.steps):
                print(line)
            if env_mode.line:
                print(env_mode.line)
            _say_whats_new(team_dir)
            return refresh_rc
        for line in own.changes:
            print(line)
        if sync.created:
            print(f"Installed {len(sync.created)} new skill(s):")
            for p in sync.created:
                print(f"  {_format_path(p, search_root)}")
        if sync.updated:
            print(
                f"Refreshed {len(sync.updated)} unmodified skill(s) to the "
                f"current shipped version:"
            )
            for p in sync.updated:
                print(f"  {_format_path(p, search_root)}")
        if sync.kept_handedited:
            print(
                f"Left {len(sync.kept_handedited)} hand-edited skill(s) "
                f"unchanged (delete to adopt the shipped version):"
            )
            for p in sync.kept_handedited:
                print(f"  {_format_path(p, search_root)}")
        if sync.retired_removed:
            print(f"Removed {len(sync.retired_removed)} retired skill(s) "
                  f"that no longer ship:")
            for p in sync.retired_removed:
                print(f"  {_format_path(p, search_root)}")
        if link is not None:
            print(
                f"Linked {_format_path(link, search_root)} -> "
                f"{AGENTS_SKILLS_LINK_TARGET} "
                f"(skill discovery for other AI tools)"
            )
        if gi.created:
            print(
                f"Created .gitignore from the shipped template: "
                f"{_format_path(gi.path, search_root)}"
            )
        elif gi.appended:
            print(
                f"Appended {len(gi.appended)} missing line(s) to "
                f"{_format_path(gi.path, search_root)} "
                f"(nothing removed or rewritten):"
            )
            for pattern in gi.appended:
                print(f"  {pattern}")
        op_where = _format_path(team_dir / "journal" / "OPERATING.md",
                                search_root)
        if operating == "updated":
            print(f"Refreshed the unmodified {op_where} to the current "
                  f"shipped version")
        elif operating == "created":
            print(f"Wrote the shipped journal contract: {op_where}")
        if agents.replaced:
            print(f"Updated {len(agents.replaced)} unedited passage(s) of "
                  f"{_format_path(agents.path, search_root)} to the current "
                  f"shipped text:")
            for label in agents.replaced:
                print(f"  {label}")
        if lessons.created:
            print(*_lessons_said(lessons, team_dir, search_root))
        if agent_files.created:
            print(f"Wrote {len(agent_files.created)} agent file(s) from "
                  f"personas/<Name>/prompt.md (written once: edit them; a "
                  f"refresh never rewrites them):")
            for p in agent_files.created:
                print(f"  {_format_path(p, search_root)}")
        if auto_memory.status == "added":
            print(auto_memory.said(
                _format_path(auto_memory.path, search_root)))
        _print_contract_notes(team_dir, search_root, operating, agents,
                              lessons)
        _print_persona_notes(agent_files, auto_memory)
        for line in (*own.notes, *own.steps):
            print(line)
        if env_mode.line:
            print(env_mode.line)
        _say_whats_new(team_dir)
        return refresh_rc

    search_root = Path(args.dir).resolve()

    persona_kw = args.persona
    team_kw = args.team
    team_dir_kw = Path(args.team_dir).resolve() if args.team_dir else None
    slack_kw: bool | None
    if args.no_slack:
        slack_kw = False
    elif args.yes:
        slack_kw = True
    else:
        slack_kw = None
    if args.yes:
        if not persona_kw:
            persona_kw = "assistant"
        if not team_kw and team_dir_kw is None:
            existing = discover_teams(search_root)
            # With --yes, fall back to deterministic defaults rather than
            # prompting: first existing team, or "tigers" if none exist.
            team_kw = existing[0].name if existing else "tigers"

    try:
        team_dir, persona, created = init(
            persona=persona_kw,
            team=team_kw,
            team_dir=team_dir_kw,
            include_slack=slack_kw,
            goal=args.goal,
            traits=args.traits,
            vendor=args.vendor,
            project=args.project,
            ask_extras=not args.yes,
            search_root=search_root,
        )
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("\naborted.", file=sys.stderr)
        return 130

    for line in finish_setup(
            team_dir, trust=not args.no_trust,
            shown=lambda p: _format_path(p, search_root)):
        print(line)

    if not created:
        print("Nothing to do -- everything already exists.")
        return 0

    print(f"\nCreated {len(created)} item(s) under {_format_path(team_dir, search_root)}/:")
    for p in created:
        print(f"  {_format_path(p, search_root)}")

    # A NEW team gets its always-on Remote Control server (ADR 0014), so
    # the Operator can open sessions in it from the phone right away.
    # (The charter is the "this run created the team" signal, as below;
    # personas.yaml is also rewritten when a persona joins a team.)
    if (team_dir / "charter" / "README.md") in created:
        _maybe_install_remote_control(team_dir, args)
        _maybe_install_drive_timer(team_dir, args)

    print()
    print("Next steps:")
    prefix = _command_prefix()
    steps: list[str] = [
        f"Edit {_format_path(agent_file_path(team_dir, persona), search_root)}"
        f" (the persona's agent file: init writes it once and never again)"
    ]
    # Charter customization. The seeded charter ships with TODOs for
    # mission + project repo; without a nudge users often don't realize
    # they need to fill these in and the team's entry-point doc stays
    # half-empty. Only mention the charter when this run actually
    # created it (`charter` in `created`) -- on subsequent re-runs the
    # team's charter is already there and presumably edited.
    charter_path = team_dir / "charter" / "README.md"
    if charter_path in created:
        # Name only what is left: --goal (or the goal prompt) fills the
        # Mission, and a step that names a TODO the file no longer has
        # sends a new user looking for it.
        left = ("what it does not own" if args.project is not None else
                "the project the team owns, what it does not own, and its "
                "write zone")
        if "> TODO:" in charter_path.read_text(encoding="utf-8"):
            left = "the Mission, " + left
        steps.append(
            f"Customize {_format_path(charter_path, search_root)} -- "
            f"fill in its TODOs: {left}"
        )
    env_path = team_dir / "configs" / ".env"
    if env_path in created:
        # The env template was JUST written: walk the user through the
        # Slack app setup token by token instead of a bare "fill it in".
        env_rel = _format_path(env_path, search_root)
        steps.append(
            f"Slack setup walkthrough for {env_rel} (`tigerharness "
            f"notify` sends with it):\n"
            f"       a. Create (or open) your Slack app at "
            f"https://api.slack.com/apps\n"
            f"       b. OAuth & Permissions: add bot scopes `chat:write`, "
            f"`im:write`, `files:write`, then install to your workspace "
            f"-- the Bot User OAuth token is SLACK_BOT_TOKEN (starts "
            f"`xoxb-`)\n"
            f"       c. Put it and your Slack member ID "
            f"(SLACK_ALLOWED_USER_IDS) into {env_rel} (gitignored; never "
            f"commit tokens)"
        )
    elif env_path.exists():
        steps.append(
            f"Fill in {_format_path(env_path, search_root)} (the Slack "
            f"token notify sends with)"
        )
    elif not args.no_slack:
        # Interactive decline gets the how-to-enable-later pointer;
        # an explicit --no-slack flag means the user already knows.
        steps.append(
            f"Slack skipped -- to enable it later, put SLACK_BOT_TOKEN and "
            f"SLACK_ALLOWED_USER_IDS in {_format_path(env_path, search_root)}: "
            f"{_DOCS_URL}/notify.md"
        )
    for i, step in enumerate(steps, 1):
        print(f"  {i}. {step}")

    print()
    print("  To run tasks (the journal), from the team folder:")
    # Names and paths may contain spaces; quote anything a user will
    # copy-paste into a shell. The journal is found from the working
    # directory, so the cd is what makes the command work; the path is
    # relative to where init ran, or absolute when the team is not below.
    print(f"    cd {shlex.quote(_format_path(team_dir, Path.cwd()))}")
    print(
        f"    {prefix}tigerharness journal new "
        f"--persona {shlex.quote(persona)} --prd <brief.md>"
    )
    return 0
