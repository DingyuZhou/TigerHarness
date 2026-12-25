"""``status.json`` data model: ``Status`` dataclass + ``State`` enum.

The full schema and state-transition rules live in
``docs/subscription-backend.md`` under "status.json -- the heart". The
short version:

- ``id`` / ``title`` / ``kind`` are set once by the scaffolder.
- ``persona`` is the persona the task is assigned to.
- ``state`` advances per the transition table; ``sessions`` counts
  claims, and ``max_sessions`` caps them (``journal claim`` blocks the
  task at the cap); ``updated_at`` is the time of the last write.
- ``owner`` names the process holding a claim (pid, starttime,
  boot_id): a task is busy while that process runs and crashed once it
  is gone. See :mod:`tigerharness.journal.owner`.
- ``after`` names the tasks a pending task waits for: it starts only
  once every one is done (and was not aborted). See
  :mod:`tigerharness.journal.deps`.
- ``stop_asked`` is when the Operator asked for the task to stop
  (``journal stop``); the session working it finishes its step and lets
  go, and the task is then ``paused`` until ``journal resume``.
- Every new task is ``kind="task"``. ``kind="workflow"`` (multi-persona
  work compiled from a team playbook) was removed by ADR 0014, but a
  journal written by an older tigerharness may still hold such tasks, so
  they still load: see :data:`RETIRED_KINDS` and :data:`_LEGACY_KEYS`.

The dataclass is *deliberately* a plain dict on disk -- the journal
must be human- and AI-readable across vendors, so we ship plain JSON,
not pickle or yaml.
"""

from __future__ import annotations

import datetime as _dt
import enum
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from tigerharness.journal.ids import is_safe_task_id
from tigerharness.journal.owner import Owner, OwnerError


class State(str, enum.Enum):
    """Allowed values for ``Status.state``. There is no ``failed`` here.

    ``needs_input`` is distinct from ``blocked``: a driver parks a task as
    ``needs_input`` (and moves it to the ``needs_input/`` tray) when it
    needs an Operator decision before it can proceed -- a non-blocking,
    round-trippable ask with a defined question/answer channel
    (``questions.md`` + the ``journal answer`` verb). ``blocked`` keeps its
    existing meaning ("needs human attention"), and deliberately stays in
    ``active/``. See ``docs/journal-operator-questions.md``.

    ``paused`` is a task the Operator stopped (``journal stop``): it stays
    in ``active/``, and nothing works it until ``journal resume``."""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    BLOCKED = "blocked"
    NEEDS_INPUT = "needs_input"
    PAUSED = "paused"
    DONE = "done"


# The kind ``journal new`` creates and this version runs.
_SUPPORTED_KINDS: frozenset[str] = frozenset({"task"})

#: Kinds an older tigerharness wrote that this one reads but never runs.
#: ``workflow`` tasks were compiled from a team playbook into a step graph;
#: ADR 0014 removed the compiler and the graph walk. Such a task still
#: loads, so ``list``, ``sweep``, ``due`` and ``abort`` keep working on an
#: old journal, but the sweep files it as *retired* (never actionable) and
#: ``claim`` / ``step-done`` refuse it. tigerharness 0.6.2 is the last
#: release that runs one.
RETIRED_KINDS: frozenset[str] = frozenset({"workflow"})

#: status.json keys an older tigerharness wrote and this one no longer
#: uses. :meth:`Status.from_dict` accepts and drops them, whatever their
#: value, so old task files still load; :meth:`Status.to_dict` never
#: writes them. Removing a status.json field means adding its key here,
#: or every older file that carries it stops loading.
_LEGACY_KEYS: frozenset[str] = frozenset({
    # kind=workflow's compile sub-state and playbook (ADR 0014).
    "compile_pending",
    "compile_phase",
    "playbook_name",
    # Recurring schedules stamped these on the tasks they created
    # (ADR 0014 removed schedules).
    "schedule_def",
    "schedule_due",
    # Whether a drive could stop before spending all of max_sessions, a
    # switch for the session cascade. ADR 0014 runs one session per drive,
    # which stops when the task is done. (The heartbeat had no key of its
    # own: it was updated_at, which stays as the last-write time.)
    "early_exit",
})

# Allowed values for ``Status.autonomy``. "ask" keeps every
# judgment-call pause; "judgement" lets the working persona
# self-resolve yellow-light calls (logged as Decision: entries).
# Red-light rules are never overridable in any mode -- that boundary
# lives in the team charter, not here; this field only carries the
# task's declared level to the persona reading status.json.
SUPPORTED_AUTONOMY: tuple[str, ...] = ("ask", "judgement")

#: How ``journal abort`` begins the ``next_action`` of the task it closes.
#: A done task whose note begins so was closed unfinished, so it does not
#: count as done for a task that waits on it (``after``).
ABORTED_PREFIX = "Aborted by `tigerharness journal abort`"


class JournalModelError(ValueError):
    """Raised on invalid Status field values (bad state, malformed
    timestamp, unsupported kind, ...). Distinct from generic ValueError
    so callers can pattern-match the journal layer specifically."""


def parse_utc(ts: object) -> _dt.datetime | None:
    """A journal timestamp (``2026-06-02T08:00:00Z``) as an aware UTC
    datetime, or None when it does not parse."""
    if not isinstance(ts, str):
        return None
    try:
        parsed = _dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_dt.timezone.utc)
    return parsed


def _utcnow_iso() -> str:
    """ISO 8601 UTC timestamp with a trailing ``Z``. Used for
    ``created_at`` / ``updated_at``. Single source so all journal
    timestamps look identical (tests can monkeypatch this without
    touching ``datetime`` directly)."""
    return (
        _dt.datetime.now(_dt.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


@dataclass
class Status:
    """The ``status.json`` payload.

    Required fields are positional in the dataclass *order* but always
    set via keyword in practice -- the on-disk JSON is the canonical
    form. ``from_json`` is the only constructor you should use outside
    tests; ``new`` is the convenience for scaffolding a fresh task.
    """

    id: str
    title: str
    kind: str
    state: State
    # Required for kind=task. A retired kind=workflow task may carry None
    # (a workflow with no captain).
    persona: str | None
    sessions: int
    max_sessions: int
    created_at: str
    updated_at: str
    next_action: str = ""
    # The claim token: set by ``journal claim``, cleared by ``release``.
    # Set means attached; the owner says whether the holder still runs.
    session_ref: str | None = None
    # The process holding the claim (``journal.owner``); None when
    # detached, and on a claim made before ADR 0014 or without /proc.
    # Suppressed from JSON when None, so a released task still loads in
    # tigerharness 0.6.2, which rejects unknown keys.
    owner: Owner | None = None
    # Detached-run autonomy level. ``ask`` (default): the persona pauses
    # on judgment calls per its prompt/charter rules. ``judgement``: the
    # persona may self-resolve yellow-light calls, logging each as a
    # ``Decision:`` entry in progress.md and the final work note.
    # Red-light rules stay non-overridable in every mode
    # (charter-defined).
    autonomy: str = "ask"
    # Provenance (2026-06 multiroot fix): the journal root this task
    # was scaffolded INTO, recorded at write time by ``journal new``
    # (and, before ADR 0014, by schedule / defer-materialize). Lets the
    # sweep detect a task sitting in a journal it was never meant for (the
    # misplaced-task class). Optional: statuses written before the
    # field exist report "provenance unknown" -- never guessed.
    # Suppressed from JSON when None.
    journal_root: str | None = None
    # The tasks this one waits for: a pending task starts only once every
    # one is done and was not aborted (``journal.deps``). Suppressed from
    # JSON when empty, so a task without one is exactly what tigerharness
    # 0.6.2, which rejects unknown keys, reads.
    after: list[str] = field(default_factory=list)
    # When the Operator asked for this task to stop (``journal stop``)
    # while a session was on it; None when nobody has, and again once the
    # session let go or ``journal resume`` called it off. Suppressed from
    # JSON when None, as ``after``.
    stop_asked: str | None = None

    # ---- construction ----

    @classmethod
    def new(
        cls,
        *,
        id: str,
        title: str,
        persona: str,
        max_sessions: int = 5,
        next_action: str = "",
        autonomy: str = "ask",
        journal_root: str | None = None,
        now: str | None = None,
        after: list[str] | None = None,
    ) -> "Status":
        """Build a freshly-scaffolded ``kind=task`` Status in
        ``state=pending``. *after* is checked for shape only
        (:func:`check_after`); whether the tasks exist is the journal's
        to say (``journal.deps``)."""
        if not title.strip():
            raise JournalModelError("title is required and cannot be blank")
        if not persona.strip():
            raise JournalModelError(
                "persona is required for kind=task and cannot be blank"
            )
        if max_sessions < 1:
            raise JournalModelError(
                f"max_sessions must be >= 1; got {max_sessions}"
            )
        if autonomy not in SUPPORTED_AUTONOMY:
            raise JournalModelError(
                f"autonomy must be one of {list(SUPPORTED_AUTONOMY)}; "
                f"got {autonomy!r}"
            )
        ts = now or _utcnow_iso()
        after = check_after(after or [], id)
        return cls(
            id=id,
            title=title.strip(),
            kind="task",
            state=State.PENDING,
            persona=persona.strip(),
            sessions=0,
            max_sessions=max_sessions,
            created_at=ts,
            updated_at=ts,
            next_action=next_action,
            session_ref=None,
            autonomy=autonomy,
            journal_root=journal_root,
            after=after,
        )

    @property
    def retired(self) -> bool:
        """True for a task of a kind this version no longer runs
        (:data:`RETIRED_KINDS`): the sweep files it apart, and ``claim``
        and ``step-done`` refuse it."""
        return self.kind in RETIRED_KINDS

    # ---- json round-trip ----

    def to_dict(self) -> dict[str, Any]:
        """Serialise to a plain JSON-friendly dict. Never carries a
        :data:`_LEGACY_KEYS` key, whatever the file it was read from
        held."""
        d = asdict(self)
        # State is a StrEnum; emit the plain string for forward-
        # compatibility with non-Python readers.
        d["state"] = self.state.value
        if self.journal_root is None:
            d.pop("journal_root", None)
        if not self.after:
            d.pop("after", None)
        if self.stop_asked is None:
            d.pop("stop_asked", None)
        if self.owner is None:
            d.pop("owner", None)
        else:
            d["owner"] = self.owner.to_dict()
        return d

    def to_json(self, *, indent: int = 2) -> str:
        """Serialise to JSON. Use ``write_atomic`` on the result."""
        return json.dumps(self.to_dict(), indent=indent) + "\n"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Status":
        """Build from a JSON-decoded dict. Validates required fields,
        the state enum, the kind, sane session counts, and the persona.

        Forward-compat: unknown extra keys raise -- the schema is the
        contract. Keys an older version wrote (:data:`_LEGACY_KEYS`) are
        not unknown: they are accepted and dropped, so a task file from
        before ADR 0014 still loads. We mirror the constructor's
        validations here so a hand-edited status.json on disk cannot
        bypass the gates ``Status.new`` enforces."""
        required = {
            "id", "title", "kind", "state",
            "sessions", "max_sessions",
            "created_at", "updated_at",
        }
        # `persona` is required for kind=task and *optional* (may be
        # null/absent) for a retired kind=workflow; we check it after we
        # know the kind.
        missing = required - set(data)
        if missing:
            raise JournalModelError(
                f"status.json missing required keys: {sorted(missing)}"
            )
        optional_keys = {
            "persona", "next_action", "session_ref", "owner",
            "autonomy", "journal_root", "after", "stop_asked",
        }
        unknown = set(data) - (required | optional_keys | _LEGACY_KEYS)
        if unknown:
            raise JournalModelError(
                f"status.json has unknown keys: {sorted(unknown)}"
            )
        # Text where this module writes text. A list there loaded, and a
        # deep one raised RecursionError wherever it was printed (from
        # Python 3.14 json.loads parses deeper than repr() prints); a
        # list as the kind raised TypeError out of the check below.
        for key in ("id", "title", "kind", "created_at", "updated_at",
                    "next_action", "session_ref"):
            value = data.get(key)
            if not isinstance(value, str) and (
                    key in required or value is not None):
                raise JournalModelError(
                    f"{key} must be a string; got {type(value).__name__}"
                )
        try:
            state = State(data["state"])
        except ValueError as exc:
            raise JournalModelError(
                f"invalid state {data['state']!r}; allowed: "
                f"{[s.value for s in State]}"
            ) from exc
        kind = data["kind"]
        if kind not in _SUPPORTED_KINDS | RETIRED_KINDS:
            raise JournalModelError(
                f"unsupported kind {kind!r} on disk; allowed: "
                f"{sorted(_SUPPORTED_KINDS | RETIRED_KINDS)}."
            )
        try:
            sessions = int(data["sessions"])
            max_sessions = int(data["max_sessions"])
        except (TypeError, ValueError, OverflowError) as exc:  # 1e400: inf
            raise JournalModelError(
                f"sessions / max_sessions must be ints; got "
                f"{data['sessions']!r} / {data['max_sessions']!r}"
            ) from exc
        if sessions < 0:
            raise JournalModelError(
                f"sessions must be >= 0; got {sessions}"
            )
        if max_sessions < 1:
            raise JournalModelError(
                f"max_sessions must be >= 1; got {max_sessions}"
            )

        persona = data.get("persona")
        if persona is not None and not isinstance(persona, str):
            raise JournalModelError(
                f"persona must be a string; got {type(persona).__name__}"
            )
        if isinstance(persona, str) and not persona.strip():
            raise JournalModelError("persona cannot be blank")
        if persona is None and kind == "task":
            raise JournalModelError(
                "persona is required for kind=task and cannot be null"
            )

        owner = None
        if data.get("owner") is not None:
            try:
                owner = Owner.from_dict(data["owner"])
            except OwnerError as exc:
                raise JournalModelError(str(exc)) from exc

        autonomy_val = data.get("autonomy", "ask")
        if autonomy_val not in SUPPORTED_AUTONOMY:
            raise JournalModelError(
                f"autonomy must be one of {list(SUPPORTED_AUTONOMY)}; "
                f"got {autonomy_val!r}"
            )

        after = data.get("after", [])
        if not isinstance(after, list):
            raise JournalModelError(
                f"after must be a list of task ids; got {type(after).__name__}"
            )
        after = check_after(after, data["id"])

        journal_root = data.get("journal_root")
        if journal_root is not None and not isinstance(journal_root, str):
            raise JournalModelError(
                f"journal_root must be a string; got "
                f"{type(journal_root).__name__}"
            )

        stop_asked = data.get("stop_asked")
        if stop_asked is not None and parse_utc(stop_asked) is None:
            raise JournalModelError(
                f"stop_asked must be a time like 2026-06-02T08:00:00Z; "
                f"got {stop_asked!r}"
            )

        return cls(
            id=data["id"],
            title=data["title"],
            kind=kind,
            state=state,
            persona=persona,
            sessions=sessions,
            max_sessions=max_sessions,
            created_at=data["created_at"],
            updated_at=data["updated_at"],
            next_action=data.get("next_action", "") or "",
            session_ref=data.get("session_ref"),
            owner=owner,
            autonomy=autonomy_val,
            journal_root=journal_root,
            after=after,
            stop_asked=stop_asked,
        )

    @classmethod
    def from_json(cls, text: str) -> "Status":
        """Parse and check one ``status.json``. What the file holds is
        refused with :class:`JournalModelError`, never another raise: a
        drive can write it, and any other raise stopped :func:`sweep`.

        A value nested too deep raises ``RecursionError`` in the parse, or,
        once parsed, in :meth:`from_dict`, where the message that refuses
        it prints it (``{value!r}``). Which of the two depends on the
        machine: from Python 3.14 how deep ``json.loads`` goes is set by
        the C stack, not by the recursion limit (with 8 MiB of it, about
        65,000 levels on one aarch64 computer; other machines differ).
        Both are refused alike."""
        try:
            data = json.loads(text)
        except RecursionError:
            raise JournalModelError(_TOO_DEEP) from None
        except ValueError as exc:  # not JSON, or a number past 4,300 digits
            raise JournalModelError(
                f"status.json is not valid JSON: {exc}"
            ) from exc
        if not isinstance(data, dict):
            raise JournalModelError(
                f"status.json must be a JSON object; got {type(data).__name__}"
            )
        try:
            return cls.from_dict(data)
        except RecursionError:
            raise JournalModelError(_TOO_DEEP) from None


_TOO_DEEP = "status.json is nested too deep"


def check_after(after: list[object], task_id: object) -> list[str]:
    """*after* as a list of task ids, or :class:`JournalModelError`: each
    must be a safe task id (:func:`~tigerharness.journal.ids.is_safe_task_id`),
    named once, and not the task itself."""
    out: list[str] = []
    for dep in after:
        if not isinstance(dep, str) or not is_safe_task_id(dep):
            raise JournalModelError(f"after holds {dep!r}, which is not a task id")
        if dep == task_id:
            raise JournalModelError(f"task {dep} cannot wait for itself")
        if dep in out:
            raise JournalModelError(f"after names {dep} twice")
        out.append(dep)
    return out


def read_status(path: Path, task_id: str) -> Status:
    """Read and validate the ``status.json`` at *path* for the task whose
    folder is named *task_id*.

    The ``id`` inside the file must be the folder's name: every command
    finds a task by its folder and then trusts the file, so a copied or
    hand-edited status.json naming another task would make a claim, a
    release or an abort act on one task while reporting another. Such a
    file is invalid, like any other schema error. Raises
    :class:`JournalModelError` (invalid) or ``OSError`` (unreadable).
    """
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise JournalModelError(f"status.json is not UTF-8: {exc}") from exc
    status = Status.from_json(text)
    if status.id != task_id:
        raise JournalModelError(
            f"status.json says id {status.id!r}, but its folder is "
            f"{task_id!r}"
        )
    return status
