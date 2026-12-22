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

from tigerharness.journal.ids import JournalIdError, new_task_id
from tigerharness.journal.models import JournalModelError, Status
from tigerharness.journal.operating_template import OPERATING_MD
from tigerharness.journal.paths import JournalPaths

log = logging.getLogger("tigerharness.journal.scaffold")

#: Where ``journal new`` builds a task before renaming it into ``active/``.
#: Inside the journal root, so the rename stays on one filesystem.
STAGING_DIR = ".new"

# sha256 of *prior shipped* OPERATING.md templates. On scaffold, an
# on-disk OPERATING.md byte-identical to one of these (an unmodified
# earlier ship) is refreshed to the current template -- so a protocol
# update propagates to existing journals -- while a human-edited file
# (matching neither current nor a prior ship) is left untouched. **When
# you change OPERATING_MD, append the OLD rendered content's sha256 here.**
_PRIOR_OPERATING_HASHES = {
    # 2026-12-12 (4187a53, branch work/2026-12-12-operator-words, unreleased):
    # an A5 draft.
    "b1076f40ac29cb35dd64120c7f8802ee93f2f7f6ae18e2410f9033e0a094f685",
    # 2026-12-12 (22aea73, branch work/2026-12-12-operator-words, unreleased):
    # an A5 draft.
    "05274cf8ebb9e15ba549af7c114305c690f9cd2c07aa4a0129b1d10a69dc4961",
    # 2026-12-12 (40180ca): before the Operator's words lived in
    # journal/operator/ (drive-box A5).
    "4c0a96c0ec1b382377e3d8ad2d5b7922fa832bbaa4198de9f47fae386c568a7c",
    # 2026-12-10 (fe98366): before the log channel (`notify --log`); every
    # outcome of a drive was a DM.
    "69bac166616808cc76bb4f83831f68d397435d523a529957be7db9e6904aa87c",
    # 2026-12-10 (9cec6bd): said a task out of tries becomes blocked by itself.
    "830e5271bc6d1772ec2d2eb7276d15aa67ecf27e1cfda887bf1a26a0573e8914",
    # 2026-12-10 (a8604eb): before the docs audit said what the six-hour
    # clock counts.
    "465d0b255be37bed5d090a8067f6d15128168826d5f823c2a69a6e8903e19a9d",
    # 2026-12-10 (a4da655): before drives paused at the usage line.
    "39f96c4d8b22b0ca3f5c12e0c13878f6b305c26a1b1551677101c960327f36b4",
    # 2026-12-09 (d05690d): parallel drives, before a running task could be
    # stopped (`journal stop`, the `paused` state).
    "83e4e32718266dc2b8a6d1573af59cc36f0183194e5587f6166d5386f37e5110",
    # 2026-12-08 (5948134, phase 6 review fixes): one task at a time --
    # any busy task held pending work back, no `after` waits, no drive
    # started for a named task.
    "4d543fdd6fbca10c6c35fe6aca3bd0f6d75105c1774334a8b58ea0993947f18f",
    # 2026-12-08 (27fdb43, phase 6 C6.3): the render that said Slack "is
    # becoming send-only", before the phase 6 review fixes said it is.
    "c639fe11a7a6b05509400dd7d3ecf52c4783e539ab8e6c30cf29f691c16791fa",
    # 2026-12-08 (0684ee8, phase 4 review fixes): the last render that sent
    # a drive to the tiger-memory briefing and said the worklog went into
    # tiger-memory, before agent files and notebooks replaced both (C6.3).
    "6d00e181d65095fcc6df830ae171e5e9121779f67bccc42c40cd907a82529da1",
    # 2026-12-08 (d0fba88, phase 4 C9): the first 8 KB contract, before the
    # review fixes named unknown owners as busy, the claim's new exits, the
    # stale-busy report, `tigerharness notify` and the billing marker.
    "27936679bd38eac00368fd8dde68f5a3a6fca3012f90158a4f43895c57629b93",
    # 2026-12-08 (bb2fec8, phase 4 C7): the last long render (21 KB), with
    # the one-task drive and process-based crash detection, before C9 cut
    # it to the 8 KB contract with the review and notify rules.
    "8b24350c502a85316bd1b6fc16320353124ccbe5c0d6046337efeaa3b6601d4e",
    # 2026-12-08 (4620122, phase 4 C6): the last render with the heartbeat
    # (stuck_timeout), early_exit and the session cascade, before C7 made
    # crash detection process-based and a drive one task long.
    "d62c7edff693ae68d178bc54b058769fc16fdd0c71ea7672d03509af518b422a",
    # 2026-12-08 (cb92c92, phase 4 C5): the last render with the
    # kind=workflow compile / graph-walk / step-append sub-protocols,
    # before C6 removed the workflow compiler.
    "f707245adf11b3831cbc87275b25680ba542bb67c24d18ae1805387822b4528a",
    # 2026-12-08 (36b1b5e, phase 4 C4): lanes gone, before C5 removed
    # step 2d (materialize the deferred inbox).
    "1b079a4247e01a7d6cd486dae921249157bf645addaac0d132f001d85d7a26b4",
    # 2026-12-08 (c043ace, phase 4 C2): the billing-guard render, before
    # C4 removed the drive-lane rules (claim exit 3, --any-lane, handoff).
    "63d03720a856f95d774e0e8944214a92b8e93d333b87128494524680f627e52a",
    # 2026-09-13 (e81cb3c, shipped in v0.6.0-v0.6.2): the last render with
    # the Slack rail rule (ADR 0013), before ADR 0014 replaced it with the
    # billing guard.
    "723714b9cc6f2fe3e81200896a19f671690475f4d4f3f954c4f21e5a87093f9d",
    # 2026-09-13 (e8c4aae): review-pass render, before the Slack-drives
    # team setting (ADR 0013) made the rail rule conditional.
    "e9eea10a9c00c42285c9db8d8633b587d72bd838f959fec35a70ca024498dc57",
    # 2026-09-13 (6627029): drive-lanes render before the review pass
    # (claim exit-code table, lane-idle turn end).
    "2a7d5fa442246b04f4a7330e50d53a5de2d8e0b4a016664b930edc623d5a22fe",
    # 2026-09-13 (ADR 0011 ship, pre drive-lanes): before the lane rules
    # (sweep --driver lane view, claim/step-done lane gate, handoff cue).
    "ef7ddfa1281dc2e24a40b36bddfb00fb0ba21dd48f396f4b61fc5913f5e4338d",
    # Each entry is a previously-shipped rendered OPERATING.md an existing
    # journal may still have on disk; all refresh to the current (merged
    # cascade + per-persona-memory) template.
    # 2026-08-14 (step files carry bodies): pre step-body render -- before
    # graph-walk step 1 described the frontmatter/body split and told the
    # seat to read its per-run instructions below the closing ---. Journals
    # scaffolded on the preceding wording fix carry this one.
    "5cd76431b04dbf9d1ebab7f54ed6c386099eca502f65d8e1f39461800190a5d8",
    # 2026-08-14 (graph-walk step-1 wording): pre step-file-carries-no-
    # instructions render -- before graph-walk step 1 said the compiled
    # steps/<id>.md holds frontmatter only and named playbook_snapshot.md
    # / task_brief.md / artifacts/ / worklog/ as the real sources. Live
    # journals (Shohoku's included) carry this one.
    "41e3ddf1e9070ff476a7334b40e3513f54471e460f38e0eaf7d1e13f6ed41d97",
    # 2026-08-11 (wrong-thread notify fix): pre origin-thread-routing
    # render -- before step 5's "route task notifies to the task's origin
    # thread" rule (notify --task) and the park-notify --task pointer.
    "07f32e1eda187d026ac3d0a13bd0e76b3d7ef00b5733c8fe25cae88136c535b1",
    # 2026-08-02 (memory read-path wiring): pre persona-memory-read render
    # -- before step 3's adopt-with-memory instruction and the
    # persona-switch briefing read (practicality audit: drives never
    # loaded any persona's memory). Shohoku's live journal carries this.
    "c7772ce348c1a43f46e198a8920eec140f950d446cbc7652d39d659d44d13ece",
    # first idle-maintenance-tail render (ba03eef) -- called compact-idle
    # "model-free"; superseded by the accurate one-bounded-/compact-turn
    # wording from the critique round.
    "eda898564daf7e9651a6ed1d43645807fc5b2d69fe1993d35c9751ef0d3d4d39",
    # pre idle-maintenance-tail render (before the drained-queue
    # compact-idle + sweep-memory tail was added to the cascade section).
    "d3766194aeb76ac3e0a29da9b35669c825eaf39ca59ccf32d4de7864ecb7d20f",
    # pre-cascade-after-materialize render (origin/main before the step-2d
    # "materialize is not a turn-end" clarification).
    "95b1f0667cd6f260770727ab35f662f1421f66412d6c0e35fc1d1180260ad634",
    # a live-team render carried on disk (Shohoku's journal) that predates
    # this clarification and was not previously registered -- register it so
    # that journal auto-refreshes rather than looking hand-edited.
    "f3f82feeea1b8b751861877ca084aa40cdacbedbc7b5068b969b4a431d6514ba",
    # pre-redesign template (origin/main before the cascade rewrite).
    "fe942cf538e662ce7fd4de854e38023c64f11a4a197e14caff2594ed4dfbbf1c",
    # per-persona-memory template (origin/main after PR #43/#44, before the
    # cascade redesign merged in).
    "7446e45e52745ae31548a192801173bacb01e36368b713dd8250eae1d1838ce8",
    # f92eb69 render (workflow-mode termination clarification) -- shipped
    # but never registered here; Shohoku's live journal carried it, so any
    # journal on this version would otherwise never auto-refresh.
    "e274e368d55f0f6bc838b09f827ca8c071877e7dfb6f994285092c3457d11841",
    # pre-Slack-rail-rule template (before the cost-discipline section
    # was added on work/2026-06-11-slack-cost-discipline).
    "a48ca1f1df272f8c6911a92c4c1af94ecb3da477918793a92a9e05aadeb26cae",
    # branch-only renders (consolidation, 2026-06-11): a journal
    # refreshed from either branch holds one of these. Shohoku's live
    # OPERATING.md carries the cost-discipline render ...
    "353a4caccbe0b57f6fff0e546e67a2ade3f2707b575d128618b556f64bfd5f56",
    # ... and the compaction-redesign render covers any journal
    # refreshed from that branch before the merge.
    "b8d70e4c009cda4a6ebe1201a456bd051c6e425ed058840e4dd97ecbc78bd3e5",
    # pre-needs_input render (origin/main before the parking-on-an-
    # Operator-question feature added the needs_input state + tray and
    # the "Parking on an Operator question" protocol section).
    "f34f4366a168c56730aa4dac76f3b68b11e3f15b83e50679bc5673f7a7f9d775",
    # first-round needs_input render (d770195): the parking feature shipped,
    # but before the cascade-after-park clarification made parking flow into
    # the step-6 cascade ("a clean stop, not a turn-end").
    "d99d4ea1d88900d3795a9740a26a74839bd2af6afb6a5565e2f8becffd86c405",
    # 2026-12-21 (develop c3296b5): before important tasks went first
    # (`journal important`).
    "bf830a3789739d0641aca4a4668d62254a0002d2f040b24bc2deab6ff9f774b2",
}

# sha256 of the CURRENT OPERATING_MD, mirroring init._CURRENT_SKILL_HASHES.
# The set above is an instruction with no enforcement: editing OPERATING_MD
# and registering nothing leaves the whole suite green while every existing
# journal silently stops receiving protocol updates. Two entries above are
# that mistake being repaired after the fact ("shipped but never registered
# here"). This constant turns it into a test failure instead -- change the
# template and the guard in test_scaffold fails, telling you to move this
# value into _PRIOR_OPERATING_HASHES and roll it. It also gives every future
# prior a provenance the suite itself pinned while that template was live.
_CURRENT_OPERATING_HASH = (
    "295067bd5dabf1f924c79b6618223d2b1af90d6e05b0103130e3b37b3c370ba3"
)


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


def _write_atomic(path: Path, content: str) -> None:
    """Write ``content`` to ``path`` via a same-directory temp file +
    rename. Guarantees a reader never sees a half-written file even if
    the writer is SIGKILLed mid-write."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=str(path.parent),
        prefix=f".{path.name}.",
        suffix=".tmp",
        delete=False,
    )
    try:
        tmp.write(content)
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
      (``_PRIOR_OPERATING_HASHES``), so it was replaced;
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
    if hashlib.sha256(on_disk).hexdigest() in _PRIOR_OPERATING_HASHES:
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
        candidates.insert(0, team_root / ".claude" / "agents" / f"{persona}.md")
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
