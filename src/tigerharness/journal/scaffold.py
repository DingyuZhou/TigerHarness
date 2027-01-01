"""The journal scaffolder: ``new_task`` creates a ``kind=task`` from a
PRD, plus the persona helpers it and the CLI share.

``new_task`` produces:

- ``active/<task-id>/task.md`` -- the PRD content verbatim.
- ``active/<task-id>/status.json`` -- the seeded ``Status`` in
  ``state=pending``, written atomically.
- ``active/<task-id>/progress.md`` -- empty starter file with a single
  H1 so the driver can append to a real file rather than create it.
- ``active/<task-id>/artifacts/`` -- empty subdirectory the task can
  fill at will.

It also lands ``OPERATING.md`` at the journal root on first use so the
driver can read the vendor-neutral protocol.

The task is built in ``journal/.new/`` and moved into ``active/`` with one
rename, its last step, so ``active/`` never holds a half-built task. The
drive timer's watcher (a systemd path unit on ``active/``) starts a drive
on that change, and the drive must find the task complete.

The workflow-mode scaffolder (``kind=workflow``, compiled from a team
playbook) was removed by ADR 0014.
"""

from __future__ import annotations

import errno
import logging

import hashlib
import os
import re
import secrets
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from tigerharness import layout, shipped
from tigerharness.journal.ids import JournalIdError, new_task_id
from tigerharness.journal.models import JournalModelError, Status
from tigerharness.journal.operating_template import OPERATING_MD
from tigerharness.journal.paths import JournalPaths

log = logging.getLogger("tigerharness.journal.scaffold")

#: Where ``journal new`` builds a task before renaming it into ``active/``.
#: Inside the journal root, so the rename stays on one filesystem.
STAGING_DIR = ".new"


class JournalScaffoldError(ValueError):
    """Raised when the scaffolder cannot create a task (collision after
    retry, unreadable PRD, ...). Distinct from generic ValueError so
    callers can pattern-match the journal layer specifically."""


@dataclass(frozen=True)
class ScaffoldResult:
    """What the scaffolder produced. Returned to the CLI for the human-
    readable summary."""

    task_id: str
    task_dir: Path
    status: Status


def _first_h1(text: str) -> str:
    """Extract the first H1 heading line from a markdown PRD, or the
    empty string if none. Used to seed ``title`` when ``--title`` is
    not provided."""
    for raw in text.splitlines():
        m = re.match(r"^\s*#\s+(.+?)\s*$", raw)
        if m:
            return m.group(1).strip()
    return ""


def _write_atomic(path: Path, content: str | bytes) -> None:
    """Write ``content`` to ``path`` via a same-directory temp file +
    rename. Guarantees a reader never sees a half-written file even if
    the writer is SIGKILLed mid-write."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(
        mode="wb",
        dir=str(path.parent),
        prefix=f".{path.name}.",
        suffix=".tmp",
        delete=False,
    )
    try:
        tmp.write(content if isinstance(content, bytes)
                  else content.encode("utf-8"))
        tmp.flush()
        os.fsync(tmp.fileno())
        tmp.close()
        os.replace(tmp.name, path)
    finally:
        try:
            os.unlink(tmp.name)
        except FileNotFoundError:
            pass  # replaced successfully


def refresh_operating_md(path: Path, *, create: bool = True) -> str:
    """Bring the OPERATING.md at *path* to the current template, but only
    a copy nobody edited. Returns what happened:

    - ``"created"``: there was none, so the current template was written
      (only when *create*; otherwise ``"absent"`` and nothing is written);
    - ``"current"``: already the current template;
    - ``"updated"``: byte-identical to a previously shipped template
      (``shipped.known(shipped.OPERATING_MD)``), so it was replaced;
    - ``"hand-edited"``: it matches no shipped template, so it is left
      alone: OPERATING.md is the team's contract, and their edits win.

    ``journal new`` calls this with ``create=True``; ``init --refresh``
    passes ``create`` only when the team already has a journal, so a
    protocol update reaches an existing journal either way and a refresh
    never creates one. The file is compared as bytes, so one that is not
    UTF-8 reads as edited rather than failing the command."""
    if not path.is_file():
        if not create:
            return "absent"
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_atomic(path, OPERATING_MD)
        return "created"
    on_disk = path.read_bytes()
    if on_disk == OPERATING_MD.encode("utf-8"):
        return "current"
    if hashlib.sha256(on_disk).hexdigest() in shipped.known(shipped.OPERATING_MD):
        _write_atomic(path, OPERATING_MD)
        return "updated"
    return "hand-edited"


def _ensure_operating_md(paths: JournalPaths) -> None:
    """Write or refresh the journal's OPERATING.md on ``journal new``
    (:func:`refresh_operating_md`)."""
    refresh_operating_md(paths.operating_md)


def new_task(
    *,
    prd_text: str,
    persona: str,
    paths: JournalPaths,
    title: str | None = None,
    max_sessions: int = 5,
    autonomy: str = "ask",
    slug: str | None = None,
    after: list[str] | None = None,
    important: str | None = None,
) -> ScaffoldResult:
    """Create a new task in ``paths.active``. Returns ``ScaffoldResult``.

    *important*, when given, is the text of the task's important mark
    (:mod:`tigerharness.journal.important`), written before the
    ``status.json`` that makes the task visible, so no reader sees it
    unmarked.

    Workflow:

    1. Derive ``title`` from the ``--title`` arg, else first H1 of the
       PRD, else fall back to ``"task"``.
    2. Mint a task-id via :func:`new_task_id`; collision-check against
       both ``active/`` and ``done/`` so a recently-archived task
       cannot collide.
    3. Build a fresh ``Status`` (validates ``persona``,
       ``max_sessions``, the shape of *after*; the caller checks that
       the tasks *after* names exist, :mod:`tigerharness.journal.deps`).
    4. Atomically write ``task.md`` (the PRD verbatim) and
       ``status.json`` (the seeded Status). Create ``progress.md`` with
       a single H1 + ``artifacts/`` empty.
    5. First-use only: write the canonical ``OPERATING.md`` at the
       journal root.
    """
    if not prd_text.strip():
        raise JournalScaffoldError("PRD is empty; nothing to scaffold")

    paths.ensure()

    effective_title = (title or "").strip() or _first_h1(prd_text) or "task"

    def _exists(candidate: str) -> bool:
        # A candidate id is "taken" if it's in active/ OR done/. Either
        # would create human confusion (re-archival collision later) or
        # a hard-error in JournalPaths.archive.
        return (
            paths.task_exists(candidate, archived=False)
            or paths.task_exists(candidate, archived=True)
        )

    try:
        task_id = new_task_id(
            effective_title,
            slug_overrider=(slug.strip() if slug else None),
            exists_check=_exists,
        )
    except JournalIdError as exc:
        raise JournalScaffoldError(
            f"could not mint a task id: {exc}"
        ) from exc

    try:
        status = Status.new(
            id=task_id,
            title=effective_title,
            persona=persona,
            max_sessions=max_sessions,
            autonomy=autonomy,
            journal_root=str(paths.root.resolve()),
            after=after,
        )
    except JournalModelError as exc:
        raise JournalScaffoldError(
            f"could not build status.json: {exc}"
        ) from exc

    # OPERATING.md is at the journal root. It lands before the task does:
    # the drive timer's watcher may start a drive the moment the task
    # appears in active/, and that drive reads OPERATING.md first.
    _ensure_operating_md(paths)
    task_dir = paths.task_dir(task_id)
    _publish(paths, task_id, task_dir, prd_text, status, important)

    return ScaffoldResult(task_id=task_id, task_dir=task_dir, status=status)


def _publish(paths: JournalPaths, task_id: str, task_dir: Path,
             prd_text: str, status: Status,
             important: str | None = None) -> None:
    """Build the task in ``journal/.new/`` and rename it to *task_dir*.

    The rename is the only change ``active/`` sees, so a reader there
    (the sweep, ``journal due``, the drive timer's watcher) finds either
    no task or a complete one: ``task.md``, ``progress.md``,
    ``artifacts/`` and the ``status.json`` that makes it visible. A
    failure removes the half-built folder and raises
    :class:`JournalScaffoldError`; a crash can leave one in ``.new/``,
    where nothing reads it.

    When ``active/`` is on another filesystem (a symlink or a mount), no
    rename reaches it, and the task is built in place as before the
    watcher, ``status.json`` last: the gate the watcher wakes may see no
    task yet and skip, and the timer picks the task up.
    """
    staging_root = paths.root / STAGING_DIR
    staging = staging_root / f"{task_id}.{secrets.token_hex(4)}"
    where = f"could not create task {task_id} in {paths.active}"
    try:
        staging_root.mkdir(exist_ok=True)
        staging.mkdir()
    except OSError as exc:
        # Nothing of ours to clean up: a folder already there is not ours.
        raise JournalScaffoldError(f"{where}: {exc}") from exc
    try:
        _fill(staging, task_id, prd_text, status, important)
        # rename(2) refuses a destination folder that is not empty, so a
        # task minted twice in the same instant cannot merge into one.
        os.rename(staging, task_dir)
        return
    except OSError as exc:
        shutil.rmtree(staging, ignore_errors=True)
        if exc.errno != errno.EXDEV:
            raise JournalScaffoldError(f"{where}: {exc}") from exc
    try:
        # Not exist_ok: a folder already there is another task's.
        task_dir.mkdir()
    except OSError as exc:
        raise JournalScaffoldError(f"{where}: {exc}") from exc
    try:
        _fill(task_dir, task_id, prd_text, status, important)
    except OSError as exc:
        shutil.rmtree(task_dir, ignore_errors=True)
        raise JournalScaffoldError(f"{where}: {exc}") from exc


def _fill(folder: Path, task_id: str, prd_text: str, status: Status,
          important: str | None = None) -> None:
    """Write a new task's files into *folder*, ``status.json`` last: it is
    what makes a task in ``active/`` visible (paths.list_active_ids)."""
    from tigerharness.journal.important import FILE as IMPORTANT

    (folder / "artifacts").mkdir()
    if important is not None:
        _write_atomic(folder / IMPORTANT, important)
    _write_atomic(folder / "task.md", prd_text)
    # progress.md is a single H1 starter; not atomic because a torn write
    # is harmless (worst case: empty file).
    (folder / "progress.md").write_text(
        f"# Progress: {task_id}\n\n", encoding="utf-8",
    )
    _write_atomic(folder / "status.json", status.to_json())


# ---------------------------------------------------------------------------
# Persona helpers (configs/personas.yaml)
# ---------------------------------------------------------------------------

def _normalize_persona_key(name: str) -> str:
    """Normalize a persona name for case- + separator-insensitive
    matching. Mirrors the retired runner's resolve order:
    lowercased, with spaces and underscores collapsed to hyphens.
    """
    return name.strip().lower().replace(" ", "-").replace("_", "-")


def read_team_alias_map(team_root: Path) -> dict[str, str]:
    """Read ``configs/personas.yaml`` and return an
    ``alias -> canonical`` mapping (alias key is normalized via
    :func:`_normalize_persona_key`).

    Each persona entry's canonical name self-maps; any additional
    ``aliases:`` list is layered on top. A missing or malformed yaml
    yields an empty mapping.

    Conflict policy (Phase 2 hardening):

    - **Canonical names always win** over alias entries. If persona A
      declares an alias that happens to match persona B's canonical
      name (even when B appears earlier in the file), the canonical
      name's self-mapping wins, so a lookup of B's canonical name
      still resolves to B. This is implemented by collecting all alias
      entries first and overlaying canonical self-mappings on top.
    - Among aliases that collide with each other, **last-defined
      wins** -- whichever entry appears later in personas.yaml takes
      the alias. The tests pin this so the precedence is observable.

    Convention: matches the personas registry -- aliases include
    the canonical name when explicit, but a persona without an
    ``aliases`` field still self-maps via the canonical layer. Case-
    and separator-insensitive lookup.
    """
    yaml_path = team_root / "configs" / "personas.yaml"
    if not yaml_path.is_file():
        return {}
    try:
        import yaml
        with yaml_path.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    except Exception:  # pragma: no cover - defensive
        return {}
    if not isinstance(data, dict):
        return {}
    entries = data.get("personas") or []
    aliases_map: dict[str, str] = {}
    canonicals_map: dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not (isinstance(name, str) and name.strip()):
            continue
        canonical = name.strip()
        canonicals_map[_normalize_persona_key(canonical)] = canonical
        aliases = entry.get("aliases") or []
        if not isinstance(aliases, list):
            continue
        for alias in aliases:
            if isinstance(alias, str) and alias.strip():
                aliases_map[_normalize_persona_key(alias)] = canonical
    # Aliases first, canonical self-mappings overlay so a canonical
    # name is never shadowed by another persona's alias.
    out = dict(aliases_map)
    out.update(canonicals_map)
    return out


def canonicalize_persona(team_root: Path, given_name: str) -> str:
    """Resolve ``given_name`` (which may be a canonical name OR any
    alias) to its canonical persona name as declared in
    ``personas.yaml``.

    Returns ``given_name`` unchanged if no mapping is found (the team
    config is missing, malformed, or the name simply isn't declared) --
    callers can then surface a missing-persona error themselves.
    """
    return read_team_alias_map(team_root).get(
        _normalize_persona_key(given_name), given_name,
    )


def resolve_default_persona(team_root: Path) -> str | None:
    """Read ``configs/personas.yaml``'s top-level ``default_persona:``
    key and return its canonical name (after alias resolution), or
    ``None`` if the key is absent / blank / malformed.

    The CLI uses this as a fallback when ``--persona`` is omitted from
    ``journal new``, so a team can declare "this is the
    default helper" once and not type ``--persona`` every time.

    A missing-but-readable yaml returns ``None`` rather than raising,
    so existing teams without the key keep their explicit-``--persona``
    flow unchanged.
    """
    yaml_path = team_root / "configs" / "personas.yaml"
    if not yaml_path.is_file():
        return None
    try:
        import yaml
        with yaml_path.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    except Exception:  # pragma: no cover - defensive
        return None
    if not isinstance(data, dict):
        return None
    raw = data.get("default_persona")
    if not (isinstance(raw, str) and raw.strip()):
        return None
    # Resolve through aliases so a team can write
    # `default_persona: Mumu` even if Mumu is an alias of Kogure.
    return canonicalize_persona(team_root, raw.strip())


#: A name that can stand for one path component of a persona's files:
#: words of letters, digits, ``-`` and ``_``. Single spaces are allowed
#: here because an old team may hold ``personas/Chuan Ying/prompt.md``; an
#: agent file's name never has one (``init`` refuses it).
_PERSONA_FILE_NAME_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_-]*(?: [A-Za-z0-9][A-Za-z0-9_-]*)*$"
)


def persona_file(team_root: Path, persona: str) -> Path | None:
    """The file that defines *persona* in the team at *team_root*: its
    agent file ``.claude/agents/<persona>.md`` (ADR 0014), else the
    ``personas/<persona>/prompt.md`` an older team still has, else None.

    *persona* is taken literally (resolve an alias first with
    :func:`canonicalize_persona` when the name came from a person). A name
    that is not a plain file name (a ``/``, ``..``, an empty string) has
    no file. An agent file is the persona's source of truth once it
    exists; ``init --refresh`` writes one from ``prompt.md``.
    """
    if not _PERSONA_FILE_NAME_RE.fullmatch(persona or ""):
        return None
    candidates = [team_root / "personas" / persona / "prompt.md"]
    if " " not in persona:  # an agent's name is one word
        candidates.insert(0, layout.agent_file(team_root, persona))
    for path in candidates:
        if path.is_file():
            return path
    return None


def validate_personas(team_root: Path, required: set[str]) -> list[str]:
    """Return the subset of ``required`` that has no persona file
    (:func:`persona_file`, after resolving aliases), or only an empty one.
    Empty list means all are present. Does NOT raise -- the caller
    decides how to handle the result (``journal new`` refuses a
    default_persona that has none)."""
    missing: list[str] = []
    for name in sorted(required):
        try:
            path = persona_file(
                team_root, canonicalize_persona(team_root, name))
            if path is None or path.stat().st_size == 0:
                missing.append(name)
        except OSError:
            missing.append(name)
    return missing
