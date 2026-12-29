"""Interactive teardown of a team or persona.

Removes filesystem state, and stops and removes every systemd user unit
that works in the team's folder: its Remote Control and drive-timer units,
and those the team made itself, which would otherwise go on failing in a
folder that is gone (:mod:`tigerharness.units` says whose a unit is).

The inbound Slack bridge was retired in ADR 0014 (phase 5), so dismiss
no longer tears it down. It still **detects** what an older install left
for this root -- a lane in the root ``slack-bridge.yaml`` index, the
lane's state directory, the root's ``multi-bridge.env``, and any
``slack-bridge-*.service`` unit whose config resolves inside the root --
and names them in one reminder that points at the migration note. A unit
is matched by CONTENT, not name (the 2026-06-12 cross-root incident
class): it belongs to this root only when its EnvironmentFile, or the
bridges-config that file names, resolves inside the root. A relative
bridges-config resolves against the unit's own ``WorkingDirectory=``,
as the bridge did, never against the caller's cwd; the unit's
``<unit>.d/*.conf`` drop-ins count too.

The Slack app on ``api.slack.com`` is **out of scope** -- the command
prints a reminder for the user to delete it by hand.

Flow:

    picker -> target -> dry-run preview -> backup confirm -> type-name
    confirm -> execute -> manual-step reminder

``--dry-run`` prints the plan and exits without prompting or deleting.

The YAML reads/writes are deliberately line-based (no pyyaml dep) so
that dismiss works in any install profile, and so that edits preserve
comments and formatting in files the user has personalized.

**Block-style YAML only.** The line-based parsers expect block-style
``lanes:`` / ``personas:`` lists (one ``- entry`` per line) -- the
form ``tigerharness init`` writes. Flow-style lists
(``lanes: [shohoku, tigers]``) are not recognized; converting the
index to flow style will cause dismiss to silently see no lanes in
the index. Stick with block style and edits remain safe.
"""
from __future__ import annotations

import logging

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import layout, markers, shims, vendors
from .init import discover_teams, list_personas_in_team
from .journal.scaffold import persona_file

log = logging.getLogger("tigerharness.dismiss")

# Names appear in shell snippets and paths -- enforce the same alphabet
# as init.
# All value-line regexes terminate with an optional ``# ...`` trailing
# comment so a hand-edited row like ``- shohoku  # primary lane`` or
# ``state_dir: ~/state/x  # custom`` is still parsed. Without the
# tolerance the line silently fails to match -- a bridge lane goes
# unreported, the default_persona refusal check misses, etc.
# Mirror of init._NAME_RE: space-separated words of [A-Za-z0-9_-],
# each starting with an alphanumeric (single internal spaces only).
_NAME_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_-]*(?: [A-Za-z0-9][A-Za-z0-9_-]*)*$"
)
# Name captures use ``.+?`` (not ``\S+``) because names may contain
# single internal spaces; the trailing-comment match requires a
# whitespace boundary so an internal token isn't eaten as a comment
# (same pattern as _STATE_DIR_LINE_RE below).
_LANE_LINE_RE = re.compile(r"^\s*-\s*(.+?)\s*(?:\s#.*)?$")
_DEFAULT_PERSONA_LINE_RE = re.compile(
    r"^default_persona\s*:\s*(.+?)\s*(?:\s#.*)?$"
)
# state_dir uses ``.+?`` because the value can contain spaces (e.g.
# ``~/My Folder/state``). Anchor the trailing-comment match with a
# whitespace-required boundary so a literal ``#`` inside a path
# isn't accidentally treated as a comment.
_STATE_DIR_LINE_RE = re.compile(
    r"^state_dir\s*:\s*(.+?)\s*(?:\s#.*)?$"
)
_PERSONA_ENTRY_START_RE = re.compile(r"^  - name:\s*(.+?)\s*(?:\s#.*)?$")
# Both allow an empty value: an empty ``EnvironmentFile=`` resets the list
# (systemd semantics), and an empty WorkingDirectory clears it.
_ENV_FILE_LINE_RE = re.compile(r"^EnvironmentFile\s*=\s*(.*?)\s*(?:\s#.*)?$")
_WORKDIR_LINE_RE = re.compile(r"^WorkingDirectory\s*=\s*(.*?)\s*(?:\s#.*)?$")
# No trailing-comment handling: ``#`` inside a command line is an argument.
_EXEC_START_LINE_RE = re.compile(r"^ExecStart\s*=\s*(.*?)\s*$")
_TIMER_UNIT_LINE_RE = re.compile(r"^Unit\s*=\s*(.*?)\s*(?:\s#.*)?$")
#: ``ExecStart=`` prefixes that change how the command runs, not what it is.
_EXEC_PREFIX_CHARS = "-@:+!|"

# Generous enough for a unit's stop to drain (the retired bridge's
# template allowed 120s, which set this ceiling) before our
# subprocess.run gives up and surfaces a spurious timeout. The
# connection-to-systemd timeout for a broken systemd is on the order
# of seconds, not minutes, so the high ceiling here only matters in
# the slow-drain case where it's exactly what we want.
_SYSTEMCTL_TIMEOUT_S = 180.0


def _unquote(value: str) -> str:
    """Strip a single layer of matching surrounding quotes.

    YAML readers in this module use ``(\\S+)`` / ``(.+?)`` captures
    that include any surrounding quotes a user may have written
    (``default_persona: "ayako"`` is valid YAML). Without stripping,
    the captured value is ``"ayako"`` -- not equal to ``ayako`` -- and
    downstream comparisons silently miss.
    """
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        return value[1:-1]
    return value


# ---------------------------------------------------------------------------
# Plan data model
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FileRemoval:
    path: Path
    description: str


@dataclass(frozen=True)
class FileEdit:
    path: Path
    description: str
    new_content: str  # pre-computed during planning so dry-run is exact


@dataclass(frozen=True)
class ServiceAction:
    # "stop_disable_unit" | "remove_unit_file" | "remove_dropins"
    # | "daemon_reload"
    kind: str
    target: str
    description: str


@dataclass(frozen=True)
class DismissPlan:
    kind: str  # "team" | "persona"
    target_name: str  # "shohoku" or "shohoku/ayako"
    removals: tuple[FileRemoval, ...]
    edits: tuple[FileEdit, ...]
    service_actions: tuple[ServiceAction, ...]
    manual_reminders: tuple[str, ...]


# ---------------------------------------------------------------------------
# Line-based YAML readers / editors
# ---------------------------------------------------------------------------

def _read_lanes_from_index(index_path: Path) -> list[str]:
    """Return the lane names from a slack-bridge.yaml index, or []
    when the file doesn't exist or has no ``lanes:`` section.

    Tracks an ``in_lanes`` flag so a stray ``- something`` line outside
    the ``lanes:`` block isn't mistaken for a lane.
    """
    if not index_path.exists():
        return []
    text = index_path.read_text(encoding="utf-8")
    in_lanes = False
    lanes: list[str] = []
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("#"):
            continue
        if raw_line.startswith("lanes:"):
            in_lanes = True
            continue
        if in_lanes:
            if raw_line and not raw_line[0].isspace():
                in_lanes = False
                continue
            m = _LANE_LINE_RE.match(raw_line)
            if m:
                lanes.append(_unquote(m.group(1)))
    return lanes


def _read_default_persona(yaml_path: Path) -> str | None:
    """Return the top-level ``default_persona`` from *yaml_path* (the
    team's personas.yaml), or None when the file doesn't exist or the
    field is absent.
    """
    if not yaml_path.exists():
        return None
    for raw_line in yaml_path.read_text(encoding="utf-8").splitlines():
        if raw_line.strip().startswith("#"):
            continue
        m = _DEFAULT_PERSONA_LINE_RE.match(raw_line)
        if m:
            return _unquote(m.group(1).strip())
    return None


def _read_state_dir(
    fragment_path: Path, *, base: Path | None = None,
) -> Path | None:
    """Return the per-team state_dir from a slack-bridge fragment,
    with ``~`` expanded and -- when *base* is supplied -- relative
    paths resolved against *base*.

    Old inits wrote absolute paths, but the bridge's loader resolved
    relative ones against the fragment's team directory; mirroring
    that here reports the directory the bridge really used.

    Returns None if the field is absent or the file is missing.
    """
    if not fragment_path.exists():
        return None
    for raw_line in fragment_path.read_text(encoding="utf-8").splitlines():
        if raw_line.strip().startswith("#"):
            continue
        m = _STATE_DIR_LINE_RE.match(raw_line)
        if m:
            raw = _unquote(m.group(1).strip())
            p = Path(raw).expanduser()
            if p.is_absolute() or base is None:
                return p
            return (base / p).resolve()
    return None


def _has_persona_entry(yaml_text: str, persona: str) -> bool:
    """Return True iff *yaml_text* contains a ``- name: <persona>`` entry.

    Uses a line-anchored regex tolerant of:
      - non-canonical whitespace around the colon (``- name:  ayako``)
      - YAML-quoted names (``- name: "ayako"`` / ``- name: 'ayako'``)
      - trailing comments (``- name: ayako  # the manager``)

    All three forms are valid YAML that init never writes but a user
    might hand-edit into the file. Without the tolerant match, the
    detector misses the entry and dismiss leaves a stale row behind
    pointing at a deleted persona dir.
    """
    name_re = re.escape(persona)
    pattern = (
        r"^  - name:\s*[\"']?" + name_re
        + r"[\"']?\s*(?:#.*)?$"
    )
    return re.search(pattern, yaml_text, re.MULTILINE) is not None


def _unit_lines_with_dropins(unit_path: Path) -> list[str]:
    """The setting lines of *unit_path*, then of each ``<unit>.d/*.conf``
    drop-in in file-name order: the order systemd applies them, so a later
    line overrides (``WorkingDirectory=``) or extends (``EnvironmentFile=``)
    an earlier one. Comment lines (``#`` or ``;``) are dropped, and a line
    that ends in a backslash goes on in the next, as in systemd. A missing
    unit yields nothing. An unreadable unit or drop-in raises OSError, and
    the caller then skips the unit: without every file, ownership cannot
    be told, and a unit that cannot be told is not this root's.
    """
    if not unit_path.exists():
        return []
    files = [unit_path, *sorted(
        (unit_path.parent / f"{unit_path.name}.d").glob("*.conf"))]
    lines: list[str] = []
    for path in files:
        so_far = ""
        # The empty line ends one that a trailing backslash left open.
        for raw_line in [*path.read_text(encoding="utf-8").splitlines(), ""]:
            if raw_line.strip().startswith(("#", ";")):
                continue
            so_far += raw_line
            if (len(raw_line) - len(raw_line.rstrip("\\"))) % 2:
                so_far = so_far[:-1] + " "
                continue
            if so_far.strip():
                lines.append(so_far.strip())
            so_far = ""
    return lines


def _expand(value: str) -> str:
    """*value* with the home folder filled in, as a unit may write it
    (``%h``) or a shell in it (``~/``, ``$HOME``, whose ``$`` a unit
    doubles), and ``%%`` turned back into ``%``."""
    home = str(Path.home())
    value = re.sub("%[h%]", lambda m: home if m[0] == "%h" else "%", value)
    return re.sub(r"(?<![\w/])~(?=/)|\$?\$(?:HOME\b|\{HOME\})",
                  lambda m: home, value)


def _unit_path_value(raw: str) -> str:
    """A path setting's value as systemd reads it: surrounding quotes
    dropped, the leading ``-`` ("ignore if missing") dropped, and ``%h``
    and ``%%`` filled in."""
    return _expand(_unquote(_unquote(raw.strip()).removeprefix("-")))


def _read_env_files_from_unit(unit_path: Path) -> list[Path]:
    """Every ``EnvironmentFile=`` path of a systemd unit and its drop-ins.

    The retired gen-service template wrote exactly one such line, but a
    user who customized it (or wrote the unit by hand) may have moved the
    file elsewhere or added one in a drop-in, so ownership reads the unit
    itself rather than assuming ``<teams-root>/multi-bridge.env``. As in
    systemd, a leading ``-`` marks the file optional, an empty assignment
    resets the list, and a relative path is refused (it never counts).
    """
    paths: list[Path] = []
    for line in _unit_lines_with_dropins(unit_path):
        m = _ENV_FILE_LINE_RE.match(line)
        if not m:
            continue
        value = _unit_path_value(m.group(1))
        if not value:
            paths = []
            continue
        path = Path(value).expanduser()
        if path.is_absolute():
            paths.append(path)
    return paths


def _read_working_directory_from_unit(unit_path: Path) -> Path | None:
    """The unit's ``WorkingDirectory=`` (the last assignment across the
    unit and its drop-ins wins), or None when it has none or it is not an
    absolute path. A relative bridges-config resolves against it."""
    value = ""
    for line in _unit_lines_with_dropins(unit_path):
        m = _WORKDIR_LINE_RE.match(line)
        if m:
            value = _unit_path_value(m.group(1))
    path = Path(value).expanduser() if value else None
    return path if path is not None and path.is_absolute() else None


def _resolves_inside(path: Path | None, root: Path) -> bool:
    """True iff *path* resolves to somewhere inside *root* (both
    resolved; symlink-safe). None is never inside anything. Resolution
    errors (dangling symlink loops, permission) count as outside --
    the caller treats outside as "do not touch", the safe default.
    """
    if path is None:
        return False
    try:
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError):  # RuntimeError: a loop of symlinks
        return False


def _plainly_inside(path: Path, team_dir: Path) -> bool:
    """True iff *path* is ``team_dir / <relative>`` reached without a
    symlink: no component from *team_dir* down to *path* itself is one,
    and *path* resolves to exactly ``team_dir.resolve() / <relative>``.
    :func:`_resolves_inside` alone is not enough for a removal: a linked
    parent (``agent-memory-local -> agent-memory/Other``) keeps the
    target inside the team while pointing it at another persona's files.

    The check runs when the plan is built. Swapping a symlink in between
    the preview and the removal is a local attacker's move, outside
    dismiss's threat model (accidents in the Operator's own folder).
    """
    try:
        relative = path.relative_to(team_dir)
    except ValueError:
        return False
    here = team_dir
    for part in relative.parts:
        here = here / part
        if here.is_symlink():
            return False
    try:
        return path.resolve() == team_dir.resolve() / relative
    except OSError:
        return False


def _read_bridges_config_from_env(
    env_path: Path, working_dir: Path | None,
) -> Path | None:
    """Pull ``TIGERHARNESS_BRIDGES_CONFIG=...`` out of a multi-bridge
    env file, or None when the file is missing/unreadable or the
    variable is absent. Secondary ownership signal for dismiss: an env
    file parked outside a teams-root can still point its bridge at a
    config INSIDE one.

    A relative value is what the bridge opened from its own cwd, the
    unit's *working_dir* (the real tiger-teams ``multi-bridge.env`` holds
    ``TIGERHARNESS_BRIDGES_CONFIG=slack-bridge.yaml``). It resolves there,
    never against this process's cwd: run from inside another root, that
    would name the other root's live bridge as this one's. With no
    *working_dir* the value is None, so the unit is not this root's.
    """
    try:
        text = env_path.read_text(encoding="utf-8")
    except (OSError, ValueError):  # ValueError: not text
        return None
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("#"):
            continue
        if stripped.startswith("TIGERHARNESS_BRIDGES_CONFIG="):
            value = stripped.split("=", 1)[1].strip().strip("'\"")
            if not value:
                continue
            path = Path(value).expanduser()
            if path.is_absolute():
                return path
            return working_dir / path if working_dir is not None else None
    return None


def bridge_units_of_root(root: Path, unit_dir: Path) -> list[Path]:
    """The retired Slack bridge's ``slack-bridge-*.service`` units that
    serve *root*: those whose EnvironmentFile, or the bridges-config that
    env file names, resolves inside *root*. A unit whose config resolves
    elsewhere is another root's bridge and is never reported. The unit's
    drop-ins count, and a relative bridges-config resolves against the
    unit's WorkingDirectory (see :func:`_read_bridges_config_from_env`),
    so the answer does not depend on where the caller runs.

    The glob needs the ``-`` after ``slack-bridge``, so the single-tenant
    ``slack-bridge.service`` (ADR 0009) is never matched: it cannot be
    attributed to one root. Read-only; a unit dir that cannot be listed
    yields nothing. ``init --refresh`` uses this for its leftover notes.
    """
    try:
        candidates = sorted(unit_dir.glob("slack-bridge-*.service"))
    except OSError:
        return []
    owned: list[Path] = []
    for unit_path in candidates:
        try:
            env_paths = _read_env_files_from_unit(unit_path)
            working_dir = _read_working_directory_from_unit(unit_path)
        except (OSError, ValueError):  # ValueError: not text
            continue
        if any(
            _resolves_inside(p, root)
            or _resolves_inside(
                _read_bridges_config_from_env(p, working_dir), root)
            for p in env_paths
        ):
            owned.append(unit_path)
    return owned


def _exec_start_paths(unit_path: Path, working_dir: Path | None) -> list[Path]:
    """Every path an ``ExecStart=`` line of *unit_path* (or a drop-in)
    names: each word with a ``/`` in it (an ``--opt=value`` word counts by
    its value), the executable's special prefixes (``-@:+!|``) dropped. As
    for a relative bridges-config, a relative path resolves against the
    unit's *working_dir*, never this process's cwd, and counts for nothing
    without one. An empty ``ExecStart=`` resets the list, as in systemd.
    """
    paths: list[Path] = []
    for line in _unit_lines_with_dropins(unit_path):
        m = _EXEC_START_LINE_RE.match(line)
        if not m:
            continue
        if not m.group(1):
            paths = []
            continue
        try:
            words = shlex.split(m.group(1))
        except ValueError:  # an unbalanced quote: read it word by word
            words = m.group(1).split()
        words[0] = words[0].lstrip(_EXEC_PREFIX_CHARS)
        for word in words:
            if word.startswith("-") and "=" in word:
                word = word.split("=", 1)[1]
            if "/" not in word:
                continue
            path = Path(word.replace("%%", "%"))
            if path.is_absolute():
                paths.append(path)
            elif working_dir is not None:
                paths.append(working_dir / path)
    return paths


def memory_doctor_units_of(team_dir: Path, unit_dir: Path) -> list[Path]:
    """The retired tiger-memory doctor's units that serve *team_dir*: each
    ``tigermemory-doctor*.service`` whose WorkingDirectory, or a path its
    ExecStart names, resolves inside the team, then each
    ``tigermemory-doctor*.timer`` whose service (its ``Unit=``, else the
    service of the same name) is one of those. Ownership is read as
    :func:`bridge_units_of_root` reads it: drop-ins count, a relative path
    resolves against the unit's WorkingDirectory, and a unit that cannot
    be read is not the team's. Read-only; ``init --refresh`` names them.
    """
    try:
        services = sorted(unit_dir.glob("tigermemory-doctor*.service"))
        timers = sorted(unit_dir.glob("tigermemory-doctor*.timer"))
    except OSError:
        return []
    owned: list[Path] = []
    for unit_path in services:
        try:
            working_dir = _read_working_directory_from_unit(unit_path)
            paths = _exec_start_paths(unit_path, working_dir)
        except (OSError, ValueError):
            continue
        if any(_resolves_inside(p, team_dir) for p in [working_dir, *paths]):
            owned.append(unit_path)
    names = {p.name for p in owned}
    for timer in timers:
        try:
            lines = _unit_lines_with_dropins(timer)
        except (OSError, ValueError):
            continue
        service = f"{timer.stem}.service"
        for line in lines:
            m = _TIMER_UNIT_LINE_RE.match(line)
            if m and m.group(1):
                service = _unquote(m.group(1))
        if service in names:
            owned.append(timer)
    return owned


def _bridge_leftovers(
    team: str, team_dir: Path, teams_root: Path, unit_dir: Path,
) -> list[str]:
    """What the retired Slack bridge left for *team* and its root, one
    phrase each, for the team plan's reminder. Nothing is changed."""
    found: list[str] = []
    index_path = (teams_root / "slack-bridge.yaml").resolve()
    if team in _read_lanes_from_index(index_path):
        found.append(f"{index_path} still lists lane '{team}'")
    fragment_path = team_dir / "configs" / "slack-bridge.yaml"
    # Relative state_dir resolved against team_dir, as the bridge's lane
    # loader did.
    state_dir = _read_state_dir(fragment_path, base=team_dir)
    if state_dir is not None and state_dir.exists():
        found.append(f"its state for this team at {state_dir}")
    multi_env = teams_root / "multi-bridge.env"
    if multi_env.exists():
        found.append(f"the root's env file {multi_env.resolve()}")
    for unit_path in bridge_units_of_root(teams_root, unit_dir):
        found.append(f"unit {unit_path.name}")
    return found


def _remove_persona_entry_from_yaml(yaml_text: str, persona: str) -> str:
    """Remove the ``  - name: <persona>`` block (and its indented body)
    from personas.yaml. The block ends at the next ``  - name: ...`` or
    end-of-file. Other entries and surrounding content are preserved.

    The match unwraps optional surrounding quotes on the name so a
    quoted entry (``- name: "ayako"``) is detected too -- otherwise
    we'd remove the persona dir + memory but leave the quoted YAML row
    referring to a now-missing persona.
    """
    lines = yaml_text.splitlines(keepends=True)
    out_lines: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        m = _PERSONA_ENTRY_START_RE.match(line.rstrip("\n"))
        if m and _unquote(m.group(1)) == persona:
            i += 1
            while i < len(lines):
                next_m = _PERSONA_ENTRY_START_RE.match(lines[i].rstrip("\n"))
                if next_m:
                    break
                i += 1
            continue
        out_lines.append(line)
        i += 1
    return "".join(out_lines)


# ---------------------------------------------------------------------------
# Plan builders
# ---------------------------------------------------------------------------


def _active_tasks_assigned_to(team_dir: Path, persona: str) -> list[str]:
    """Task ids under <team>/journal/active/ whose status.json assigns
    ``persona``. Read-only, tolerant of malformed entries."""
    active = team_dir / "journal" / "active"
    if not active.is_dir():
        return []
    import json as _json
    hits: list[str] = []
    for status_path in sorted(active.glob("*/status.json")):
        try:
            data = _json.loads(status_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("persona") == persona:
            hits.append(status_path.parent.name)
    return hits


def _vendor_files(team_dir: Path, persona: str) -> list[Path]:
    """What the adapters of the team's vendors wrote for *persona* alone."""
    from .init import _others, team_setup

    setups = [team_setup(team_dir), *(
        shims.answer(each, "setup") for each in _others(team_dir))]
    return [path for setup in setups if setup.persona_files is not None
            for path in setup.persona_files(team_dir, persona)]


def _auto_memory_reminder(team_dir: Path, persona: str) -> str:
    """A reminder when a setting of the vendor's tool loads *persona*'s
    notebook, which the dismissal removes: the main session
    would then load no notebook (or a stale one, if the folder comes
    back). "" otherwise, or when the settings cannot be read. The setting
    is never edited here; ``init`` writes it, and only when there is
    none."""
    from .init import team_default_persona, team_setup

    loads = team_setup(team_dir).loads(team_dir, (
        layout.notebooks(team_dir) / persona,
        layout.local_notebooks(team_dir) / persona))
    if not loads:
        return ""
    default = team_default_persona(team_dir)
    target = (f"the default persona's notebook, "
              f"{layout.notebooks(team_dir) / default}"
              if default and default != persona
              else "the default persona's notebook")
    return (f"{loads} at {persona}'s notebook, which this removes. Point it at {target} "
            f"(or delete the key and run `tigerharness init --refresh`, "
            f"which sets it).")


def _is_alias(unit: Path) -> bool:
    """Whether *unit* is another name, a link, of a unit in its folder:
    disabling that one removes the link too, and stopping the link stops
    that one."""
    if not unit.is_symlink():
        return False
    target = unit.parent / os.readlink(unit)
    return (target.suffix == unit.suffix
            and target.parent.resolve() == unit.parent.resolve())


def _runs_inside(unit: str, team: str) -> ValueError:
    """Why a team that *unit* belongs to cannot be dismissed from it."""
    return ValueError(
        f"this session runs under {unit}, which dismissing {team!r} would "
        f"stop halfway through. Run dismiss from a terminal instead."
    )


def build_team_plan(
    *,
    team: str,
    teams_root: Path,
    home: Path | None = None,
) -> DismissPlan:
    """Build a complete dismissal plan for a team.

    Raises ValueError when the team doesn't exist or the name is
    syntactically invalid.

    The retired Slack bridge is detected, never torn down: its lane,
    state, env file and units for this root are named in one reminder
    (:func:`_bridge_leftovers`).

    Refused, before anything is read, in a session that runs by itself (a
    drive or a worker, :mod:`tigerharness.markers`): dismissing a team is
    the Operator's, and its units may hold this very process.
    """
    refused = markers.refused("dismissing a team")
    if refused:
        raise ValueError(refused)
    team = team.strip()
    if not _NAME_RE.fullmatch(team):
        raise ValueError(f"invalid team name {team!r}")
    team_dir = (teams_root / team).resolve()
    if (
        not team_dir.is_dir()
        or not (team_dir / "configs" / "personas.yaml").exists()
    ):
        raise ValueError(
            f"team {team!r} not found under {teams_root} "
            f"(expected {team_dir}/configs/personas.yaml)"
        )

    home = home or Path.home()
    fragment_path = team_dir / "configs" / "slack-bridge.yaml"
    from .systemd import _have_systemctl, default_unit_dir

    removals: list[FileRemoval] = [
        FileRemoval(
            team_dir,
            "team directory (configs, personas, memory data)",
        ),
    ]
    manual_reminders: list[str] = []
    # Flag a .git/ in the team dir loudly. If the user committed their
    # team configs and didn't push elsewhere, rmtree wipes the history
    # along with the working tree.
    if (team_dir / ".git").exists():
        manual_reminders.append(
            f"team dir contains a git repo at {team_dir / '.git'} -- "
            f"any unpushed commits will be lost. Push or back up "
            f"before confirming."
        )
    edits: list[FileEdit] = []
    service_actions: list[ServiceAction] = []

    # Track whether the team has any Slack-related artifacts -- only then
    # is the api.slack.com reminder relevant.
    has_slack = (
        (team_dir / "configs" / ".env").exists()
        or fragment_path.exists()
    )
    if has_slack:
        manual_reminders.append(
            "If this team had its own Slack app, delete it at "
            "https://api.slack.com/apps (self-service; can't be done "
            "from the CLI)."
        )

    bridge = _bridge_leftovers(
        team, team_dir, teams_root, default_unit_dir(home))
    if bridge:
        manual_reminders.append(
            "the retired Slack bridge still has these for this root, and "
            "dismiss no longer tears it down: " + "; ".join(bridge)
            + ". Stop the bridge and remove them by hand as "
            "docs/upgrading.md describes."
        )

    # The team's Remote Control server (ADR 0014). Ownership is by
    # content -- the unit's WorkingDirectory is this team root -- so a
    # same-named unit serving another root is never touched. Then its worker
    # server, owned the same way: its WorkingDirectory is this team's worker
    # folder. Every vendor's are looked for, whichever the team is on now.
    unit_dir = default_unit_dir(home)
    server_units: dict[str, list[Path]] = {}
    for answer in ("phone", "workers"):
        server_units[answer] = []
        for server in vendors.having(answer):
            serving = server.owned(team_dir, unit_dir)
            inside = server.inside([u.name for u in serving])
            if inside:
                # A session runs inside the unit: the blocking stop would
                # kill this very process before disable/remove ever ran,
                # leaving the unit enabled and back at the next boot.
                raise _runs_inside(inside, team)
            server_units[answer] += serving
    rc_units, worker_units = server_units["phone"], server_units["workers"]
    # The team's drive timer (ADR 0014), owned the same way: the service's
    # WorkingDirectory is this team root, and its timer goes with it.
    # Timer first, so it cannot start a drive while the service is removed.
    # (A drive inside one of them was refused at the start, by its marker.)
    from . import drive_timer
    drive_units = drive_timer.owned_units(team_dir, unit_dir)
    # What the team (or whoever worked in it) made itself.
    from . import units
    systemd = units.Systemd()
    try:
        found = units.look(team_dir, unit_dir, systemd)
    except OSError as exc:
        raise ValueError(
            f"cannot list the units in {unit_dir} ({exc}), so it cannot be "
            f"told which of them work in {team!r}."
        ) from None
    known = {*rc_units, *drive_units, *worker_units,
             *bridge_units_of_root(teams_root, unit_dir)}
    ours = [u.path for u in found.units if u.here and u.path not in known]
    own = [p for p in ours if p.parent == unit_dir and not _is_alias(p)]
    inside = units.unit_inside([p.name for p in own])
    if inside:
        raise _runs_inside(inside, team)
    own_services = [p for p in own if p.suffix == ".service"]
    own_triggers = [p for p in own if p.suffix != ".service"]
    # Everything that starts something goes first. The team's own services
    # go last: stopping a drive can start one (its ``OnFailure=``).
    for unit_path, whose in (
        *((p, "made by the team") for p in own_triggers),
        *((p, "Remote Control server") for p in rc_units),
        *((p, "worker server") for p in worker_units),
        *((p, "drive timer") for p in drive_units),
        *((p, "made by the team") for p in own_services),
    ):
        # A template (a drive's, say) is never running itself; its target
        # is the glob of its running instances.
        target = drive_timer.stop_target(unit_path)
        service_actions += [
            ServiceAction(
                "stop_disable_unit",
                target,
                f"stop & disable {target} ({whose})",
            ),
            ServiceAction(
                "remove_unit_file",
                str(unit_path),
                f"remove unit file {unit_path}",
            ),
        ]
        dropins = unit_path.parent / f"{unit_path.name}.d"
        names = sorted(f.name for f in dropins.glob("*.conf"))
        if names and not dropins.is_symlink():
            # Left behind, they would change a new unit of the same name.
            service_actions.append(ServiceAction(
                "remove_dropins",
                str(dropins),
                f"remove its drop-ins ({', '.join(names)}) in {dropins}",
            ))
    if service_actions:
        # One reload, after every unit file is gone.
        service_actions.append(ServiceAction(
            "daemon_reload",
            "",
            "run `systemctl --user daemon-reload`",
        ))
    theirs = [u.path.name for u in found.units
              if not u.here and u.path not in known]
    if theirs:
        manual_reminders.append(
            f"these units name the team's folder but may be another "
            f"folder's, so dismiss leaves them: {', '.join(theirs)}. Look at "
            f"each (`systemctl --user cat <unit>`): take out what was this "
            f"team's, or switch it off (`systemctl --user disable --now "
            f"<unit>`) if all of it was."
        )
    elsewhere = [p for p in ours if p.parent != unit_dir]
    if elsewhere:
        manual_reminders.append(
            f"these units work in the team's folder, but their files are not "
            f"in {unit_dir}, so dismiss leaves them: "
            + ", ".join(f"{p.name} (in {p.parent})" for p in elsewhere)
            + ". Stop each (`systemctl --user stop <unit>`), and delete "
            "its file where that is yours to do."
        )
    if systemd.problems and _have_systemctl():
        manual_reminders.append(
            "systemd could not be asked for units of this team that are kept "
            "outside " + f"{unit_dir}: " + "; ".join(systemd.problems) + "."
        )
    if found.unreadable:
        manual_reminders.append(
            "these unit files cannot be read, so dismiss cannot tell whose "
            "they are, and leaves them: "
            + ", ".join(str(p) for p in found.unreadable) + "."
        )

    # The global/XDG journal root is shared across teams -- never
    # auto-delete it on a team dismissal; remind so the operator can
    # prune team-specific tasks by hand if any landed there.
    from .journal.paths import default_journal_root
    xdg_root = default_journal_root()
    if xdg_root.exists() and xdg_root != (team_dir / "journal"):
        manual_reminders.append(
            f"A global journal root exists at {xdg_root} (used when "
            f"journal commands run outside a team dir). It is shared "
            f"across teams, so dismiss does not touch it -- prune "
            f"{team}-specific tasks there by hand if any."
        )

    return DismissPlan(
        kind="team",
        target_name=team,
        removals=tuple(removals),
        edits=tuple(edits),
        service_actions=tuple(service_actions),
        manual_reminders=tuple(manual_reminders),
    )


def build_persona_plan(
    *,
    team: str,
    persona: str,
    teams_root: Path,
) -> DismissPlan:
    """Build a dismissal plan for one persona inside a team.

    Refuses (ValueError) when the persona is the team's only persona, or
    when it is the team's ``default_persona`` in personas.yaml -- in both
    cases the user must take an explicit prior step.
    """
    team = team.strip()
    persona = persona.strip()
    if not _NAME_RE.fullmatch(team):
        raise ValueError(f"invalid team name {team!r}")
    if not _NAME_RE.fullmatch(persona):
        raise ValueError(f"invalid persona name {persona!r}")
    team_dir = (teams_root / team).resolve()
    if (
        not team_dir.is_dir()
        or not (team_dir / "configs" / "personas.yaml").exists()
    ):
        raise ValueError(f"team {team!r} not found under {teams_root}")

    persona_dir = team_dir / "personas" / persona
    if persona_file(team_dir, persona) is None:
        raise ValueError(
            f"persona {persona!r} not found in team {team!r} (expected "
            f"{layout.agent_file(team_dir, persona)} or "
            f"{persona_dir}/prompt.md)"
        )

    rest = [p for p in list_personas_in_team(team_dir) if p != persona]
    if not rest:
        raise ValueError(
            f"persona {persona!r} is the only persona in team {team!r}. "
            f"Run `tigerharness dismiss` and pick team-level dismissal "
            f"to remove the whole team, or add another persona first."
        )

    # The journal default: personas.yaml's top-level
    # ``default_persona`` is what ``journal new`` falls back to when
    # --persona is omitted (and what hand-started sessions bootstrap
    # as). Dismissing it would leave both pointing at a ghost.
    yaml_path_early = team_dir / "configs" / "personas.yaml"
    journal_default = _read_default_persona(yaml_path_early)
    if journal_default == persona:
        raise ValueError(
            f"persona {persona!r} is team {team!r}'s default_persona "
            f"in {yaml_path_early}. Pick a new default first (edit "
            f"that file), then re-run dismiss."
        )

    # Everything the persona owns in the team, where it exists: its agent
    # file and notebooks (ADR 0014), and the prompt folder and memory
    # store (``memories/<Name>/``) a team made before 0.7 may still have.
    # Each must be the team's own path, reached without a symlink: a link
    # out of the team would make the removal reach another tree (or, for a
    # folder, fail half-way), and a linked folder on the way could point
    # it at another persona's files inside the team, so the whole plan is
    # refused instead.
    candidates = (
        (layout.agent_file(team_dir, persona),
         "persona agent file"),
        (layout.notebooks(team_dir) / persona,
         "persona notebook (agent memory, committed with the team)"),
        (layout.local_notebooks(team_dir) / persona,
         "persona notebook kept on this machine only (memory: local)"),
        (persona_dir, "persona prompt directory"),
        (team_dir / "memories" / persona,
         "persona memory store from before 0.7 (memories/<Name>/)"),
        *((path, "persona file for the vendor's own tool")
          for path in _vendor_files(team_dir, persona)),
    )
    removals: list[FileRemoval] = []
    for path, description in candidates:
        if not (path.exists() or path.is_symlink()):
            continue
        if not _plainly_inside(path, team_dir):
            raise ValueError(
                f"{path} is a symlink, sits under one, or leads outside "
                f"team {team!r}, so dismiss will not remove it. Remove or "
                f"replace the link by hand, then re-run dismiss."
            )
        removals.append(FileRemoval(path, description))

    edits: tuple[FileEdit, ...] = ()
    # personas.yaml is guaranteed to exist (validated above).
    yaml_path = team_dir / "configs" / "personas.yaml"
    yaml_text = yaml_path.read_text(encoding="utf-8")
    # Detect via the same regex the editor uses, so non-canonical
    # whitespace (e.g. "  - name:  ayako") still triggers the edit
    # instead of leaving a stale entry behind.
    if _has_persona_entry(yaml_text, persona):
        new_text = _remove_persona_entry_from_yaml(yaml_text, persona)
        edits = (FileEdit(
            yaml_path,
            f"remove persona '{persona}' from personas.yaml",
            new_text,
        ),)

    manual_reminders: list[str] = []
    # Active journal tasks assigned to the persona become zombies (the
    # done-gate still stamps the dead name; its memory store is gone).
    # The journal layer owns its state machine -- remind, never edit.
    zombie_tasks = _active_tasks_assigned_to(team_dir, persona)
    if zombie_tasks:
        task_list = ", ".join(zombie_tasks)
        manual_reminders.append(
            f"journal/active/ has task(s) assigned to {persona!r}: "
            f"{task_list}. Reassign or finish them first (the journal "
            f"CLI owns that state; dismiss will not touch it)."
        )
    notebook_note = _auto_memory_reminder(team_dir, persona)
    if notebook_note:
        manual_reminders.append(notebook_note)
    # Prose mentions (roster, knowledge) are curation, not teardown --
    # remind only when the team actually keeps such docs.
    if (team_dir / "charter" / "roster.md").exists() or (
        team_dir / "knowledge"
    ).is_dir():
        manual_reminders.append(
            f"Prose mentions of {persona!r} (e.g. charter/roster.md, "
            f"knowledge/) are not auto-edited -- curate them by hand."
        )

    return DismissPlan(
        kind="persona",
        target_name=f"{team}/{persona}",
        removals=tuple(removals),
        edits=edits,
        service_actions=(),
        manual_reminders=tuple(manual_reminders),
    )


# ---------------------------------------------------------------------------
# Preview rendering
# ---------------------------------------------------------------------------

def _format_path(p: Path, base: Path | None) -> str:
    """Render *p* relative to *base* when both are absolute and *base*
    is a parent; otherwise fall back to the absolute path. Keeps the
    preview compact for users running from inside their teams dir
    without lying about paths that escape it (e.g. a state_dir under
    ``~/.local/state``)."""
    if base is None:
        return str(p)
    try:
        return str(p.relative_to(base))
    except ValueError:
        return str(p)


def render_preview(
    plan: DismissPlan,
    *,
    teams_root: Path | None = None,
) -> str:
    """Return a human-readable dry-run preview of *plan*. The output
    deliberately lists EVERY action -- the user is about to commit to
    something irreversible.

    When *teams_root* is given, paths under it are rendered relative
    to it; everything else stays absolute.
    """
    lines: list[str] = []
    lines.append(f"=== Dismiss plan: {plan.kind} '{plan.target_name}' ===")
    lines.append("")
    lines.append("Files / directories to REMOVE:")
    if not plan.removals:
        lines.append("  (none)")
    else:
        for r in plan.removals:
            lines.append(f"  - {_format_path(r.path, teams_root)}")
            lines.append(f"      ({r.description})")
    if plan.edits:
        lines.append("")
        lines.append("Files to EDIT:")
        for e in plan.edits:
            lines.append(f"  - {_format_path(e.path, teams_root)}")
            lines.append(f"      ({e.description})")
    if plan.service_actions:
        lines.append("")
        lines.append("Systemd actions:")
        for s in plan.service_actions:
            lines.append(f"  - {s.description}")
    if plan.manual_reminders:
        lines.append("")
        lines.append("Out of scope (manual steps after this command):")
        for r in plan.manual_reminders:
            lines.append(f"  - {r}")
    lines.append("")
    lines.append("This action is IRREVERSIBLE. Back up anything you want")
    lines.append("to keep before proceeding.")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

# Type alias kept loose so tests can pass a simple lambda mock without
# matching subprocess.run's exact signature.
SubprocessRunner = Callable[..., "subprocess.CompletedProcess"]


def execute_plan(
    plan: DismissPlan,
    *,
    run_subprocess: SubprocessRunner = subprocess.run,
    out: Callable[[str], None] = print,
    err: Callable[[str], None] = lambda s: print(s, file=sys.stderr),
) -> int:
    """Execute *plan*. Returns the number of errors encountered.

    Ordering matters: systemd actions first (so the unit isn't using
    files we're about to remove), then file edits, then removals (so a
    failed edit doesn't leave the team in an unrecoverable half-deleted
    state).
    """
    errors = 0

    def systemctl(*args: str) -> bool:
        """Run ``systemctl --user``; whether it succeeded. It says on the
        terminal itself why it did not."""
        cmd = ["systemctl", "--user", *args]
        proc = run_subprocess(cmd, check=False, timeout=_SYSTEMCTL_TIMEOUT_S)
        if proc.returncode:
            err(f"  error: {' '.join(cmd)} failed (exit {proc.returncode})")
        return proc.returncode == 0

    for action in plan.service_actions:
        try:
            if action.kind == "stop_disable_unit":
                # Blocking stop: we're about to delete the team folder
                # the unit runs in, and a racing process can still hold
                # open handles there. The unit's stop budget bounds how
                # long this can take. A session running inside the unit
                # is refused at plan time (INSIDE_ENV), so this never
                # stops its own caller.
                stopped = systemctl("stop", action.target)
                # `stop` takes the glob of a template's instances, but
                # `disable` refuses a glob: it takes the template.
                name = action.target.replace("@*.", "@.")
                # --quiet: most of these units are started by another one,
                # and systemctl explains that in 14 lines for each.
                if systemctl("disable", "--quiet", name) and stopped:
                    out(f"  stopped & disabled {action.target}")
                else:
                    errors += 1
            elif action.kind == "remove_unit_file":
                p = Path(action.target)
                if p.exists():
                    p.unlink()
                    out(f"  removed {p}")
            elif action.kind == "remove_dropins":
                p = Path(action.target)
                for conf in p.glob("*.conf"):
                    conf.unlink()
                p.rmdir()  # refused, and reported, if it holds more
                out(f"  removed {p}")
            elif action.kind == "daemon_reload":
                if systemctl("daemon-reload"):
                    out("  ran systemctl --user daemon-reload")
                else:
                    errors += 1
            else:
                err(f"  unknown service action kind: {action.kind!r}")
                errors += 1
        except (OSError, subprocess.TimeoutExpired) as exc:
            err(f"  error during {action.description}: {exc}")
            errors += 1

    for edit in plan.edits:
        if not edit.path.exists():
            continue
        # Atomic write: tmp + os.replace. A SIGKILL between the write
        # and the replace leaves the original file untouched, so a
        # half-applied dismiss can't corrupt personas.yaml.
        # If os.replace fails (permissions, cross-device, etc.) we
        # must remove the orphan tmp so a retry isn't blocked by
        # leftover state.
        tmp = edit.path.parent / (edit.path.name + ".dismiss-tmp")
        try:
            tmp.write_text(edit.new_content, encoding="utf-8")
            os.replace(str(tmp), str(edit.path))
            out(f"  edited {edit.path}")
        except OSError as exc:
            err(f"  error editing {edit.path}: {exc}")
            errors += 1
            # Best-effort cleanup. If the unlink itself fails (e.g.
            # tmp never got created because write_text was the OSError
            # source), there's nothing to remove.
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass

    for rm in plan.removals:
        try:
            if not rm.path.exists():
                continue
            if rm.path.is_dir():
                shutil.rmtree(rm.path)
            else:
                rm.path.unlink()
            out(f"  removed {rm.path}")
        except OSError as exc:
            err(f"  error removing {rm.path}: {exc}")
            errors += 1

    return errors


# ---------------------------------------------------------------------------
# Interactive picker + prompts
# ---------------------------------------------------------------------------

InputFn = Callable[[str], str]
OutFn = Callable[[str], None]


def _pick_target(
    teams_root: Path,
    *,
    input_fn: InputFn = input,
    out: OutFn = print,
) -> tuple[str, str, str | None]:
    """Interactive picker. Returns ``(kind, team, persona|None)``.

    Raises ValueError when there's nothing to dismiss; EOFError /
    KeyboardInterrupt propagates so ``main`` can convert it to the
    standard abort exit code.
    """
    teams = discover_teams(teams_root)
    if not teams:
        raise ValueError(
            f"no teams found under {teams_root}. Nothing to dismiss."
        )
    # Refuse the flat layout (teams_root IS itself a team) -- dismissing
    # the cwd is a foot-gun nobody wants.
    if len(teams) == 1 and teams[0] == teams_root.resolve():
        raise ValueError(
            f"{teams_root} is itself a team directory (contains "
            f"configs/personas.yaml). Run dismiss from the parent "
            f"directory, or remove the team manually."
        )

    out("What would you like to dismiss? "
        "(type 'q' to abort at any prompt)")
    out("  1) An entire team "
        "(removes all personas, configs, memory, its units)")
    out("  2) A single persona "
        "(keeps the team and other personas)")
    while True:
        choice = input_fn("Selection [1/2/q]: ").strip()
        _maybe_abort(choice)
        if choice == "1":
            kind = "team"
            break
        if choice == "2":
            kind = "persona"
            break
        out("  Please enter 1 or 2 (or 'q' to abort).")

    # Single-team case: prompting "Team [1-1]:" wastes the user's time.
    # Show what's being targeted, then move on.
    if len(teams) == 1:
        team_dir = teams[0]
        out("")
        personas = list_personas_in_team(team_dir)
        names_str = ", ".join(personas) if personas else "(none)"
        out(f"Only one team available: {team_dir.name} "
            f"({len(personas)} persona(s): {names_str})")
    else:
        out("")
        out("Available teams:")
        for i, t in enumerate(teams, 1):
            personas = list_personas_in_team(t)
            names_str = ", ".join(personas) if personas else "(none)"
            out(f"  {i}. {t.name} "
                f"({len(personas)} persona(s): {names_str})")
        while True:
            sel = input_fn(f"Team [1-{len(teams)}/q]: ").strip()
            _maybe_abort(sel)
            if sel.isdigit() and 1 <= int(sel) <= len(teams):
                team_dir = teams[int(sel) - 1]
                break
            out(f"  Please enter a number 1-{len(teams)} (or 'q').")
    team = team_dir.name

    if kind == "team":
        return "team", team, None

    personas = list_personas_in_team(team_dir)
    if not personas:
        raise ValueError(
            f"team {team!r} has no personas. Nothing to dismiss at "
            f"persona level."
        )
    out("")
    out(f"Personas in team {team}:")
    for i, p in enumerate(personas, 1):
        out(f"  {i}. {p}")
    while True:
        sel = input_fn(f"Persona [1-{len(personas)}/q]: ").strip()
        _maybe_abort(sel)
        if sel.isdigit() and 1 <= int(sel) <= len(personas):
            persona = personas[int(sel) - 1]
            break
        out(f"  Please enter a number 1-{len(personas)} (or 'q').")
    return "persona", team, persona


def _maybe_abort(value: str) -> None:
    """Raise KeyboardInterrupt if *value* is a quit token. Lets users
    bail out of the picker without ctrl-c. main() catches it and
    returns the standard 130 exit code."""
    if value.lower() in ("q", "quit", "exit"):
        raise KeyboardInterrupt


def _prompt_yes_no(
    question: str,
    *,
    default: bool = False,
    input_fn: InputFn = input,
    out: OutFn = print,
) -> bool:
    suffix = "Y/n" if default else "y/N"
    while True:
        line = input_fn(f"{question} [{suffix}]: ").strip().lower()
        if not line:
            return default
        if line in ("y", "yes"):
            return True
        if line in ("n", "no"):
            return False
        out("  please answer 'y' or 'n'.")


# ---------------------------------------------------------------------------
# CLI entry
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    """CLI entry point for ``tigerharness dismiss``."""
    parser = argparse.ArgumentParser(
        prog="tigerharness dismiss",
        description=(
            "Interactively dismiss (destroy) a team or persona. "
            "DESTRUCTIVE: removes files, edits configs, and stops and "
            "removes the systemd user units that work in the team's folder."
        ),
    )
    parser.add_argument(
        "--dir", default=".",
        help="Teams root directory (default: current directory).",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Pick a target, print its dismissal plan and exit; nothing "
             "is deleted.",
    )
    args = parser.parse_args(argv)
    teams_root = Path(args.dir).resolve()

    # Pass input/print explicitly so monkeypatching builtins.input in
    # tests reaches _pick_target's prompt loop. Default values on inner
    # helpers are bound at function-def time, not at lookup time, so a
    # bare `_pick_target(teams_root)` would skip the monkeypatch.
    try:
        kind, team, persona = _pick_target(
            teams_root, input_fn=input, out=print,
        )
        if kind == "team":
            plan = build_team_plan(team=team, teams_root=teams_root)
        else:
            assert persona is not None
            plan = build_persona_plan(
                team=team, persona=persona, teams_root=teams_root,
            )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("\naborted.", file=sys.stderr)
        return 130

    print(render_preview(plan, teams_root=teams_root))

    if args.dry_run:
        print("(dry-run -- nothing was changed)")
        return 0

    try:
        if not _prompt_yes_no(
            "Have you backed up everything you want to keep?",
            default=False,
            input_fn=input,
            out=print,
        ):
            print("aborted -- back up first, then re-run.")
            return 1
        typed = input(
            f"Type the {plan.kind} name '{plan.target_name}' to confirm: "
        ).strip()
    except (EOFError, KeyboardInterrupt):
        print("\naborted.", file=sys.stderr)
        return 130

    if typed != plan.target_name:
        print(
            f"aborted -- you typed {typed!r}, expected "
            f"{plan.target_name!r}.",
            file=sys.stderr,
        )
        return 1

    print("")
    print(f"Executing dismissal of {plan.kind} '{plan.target_name}'...")
    errors = execute_plan(plan)
    print("")
    if errors:
        print(
            f"completed with {errors} error(s) -- see messages above.",
            file=sys.stderr,
        )
    else:
        print("done.")
    if plan.manual_reminders:
        print("")
        print("Remaining manual steps:")
        for r in plan.manual_reminders:
            print(f"  - {r}")
    return 0 if errors == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
