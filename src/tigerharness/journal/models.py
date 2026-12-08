"""``status.json`` data model: ``Status`` dataclass + ``State`` enum.

The full schema and state-transition rules live in
``docs/subscription-backend.md`` under "status.json -- the heart". The
short version:

- ``id`` / ``title`` / ``kind`` are set once by the scaffolder.
- ``persona`` is the persona the task is assigned to.
- ``state`` advances per the transition table; ``sessions`` is bumped
  by the driver on entry; ``updated_at`` is the heartbeat the driver
  refreshes on every progress.md append.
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
from dataclasses import asdict, dataclass
from typing import Any


class State(str, enum.Enum):
    """Allowed values for ``Status.state``. There is no ``failed`` here.

    ``needs_input`` is distinct from ``blocked``: a driver parks a task as
    ``needs_input`` (and moves it to the ``needs_input/`` tray) when it
    needs an Operator decision before it can proceed -- a non-blocking,
    round-trippable ask with a defined question/answer channel
    (``questions.md`` + the ``journal answer`` verb). ``blocked`` keeps its
    existing meaning ("needs human attention"), and deliberately stays in
    ``active/``. See ``docs/journal-operator-questions.md``."""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    BLOCKED = "blocked"
    NEEDS_INPUT = "needs_input"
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
})

# Allowed values for ``Status.autonomy``. "ask" keeps every
# judgment-call pause; "judgement" lets the working persona
# self-resolve yellow-light calls (logged as Decision: entries).
# Red-light rules are never overridable in any mode -- that boundary
# lives in the team charter, not here; this field only carries the
# task's declared level to the persona reading status.json.
SUPPORTED_AUTONOMY: tuple[str, ...] = ("ask", "judgement")


class JournalModelError(ValueError):
    """Raised on invalid Status field values (bad state, malformed
    timestamp, unsupported kind, ...). Distinct from generic ValueError
    so callers can pattern-match the journal layer specifically."""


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
    session_ref: str | None = None
    # When False (default), the driver runs the full ``max_sessions``
    # budget -- "N iterations means exactly N". When True, the driver may
    # stop early once the task is done per acceptance criteria (mirrors
    # the retired runner's opt-in ``--early-exit``).
    early_exit: bool = False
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

    # ---- construction ----

    @classmethod
    def new(
        cls,
        *,
        id: str,
        title: str,
        persona: str,
        max_sessions: int = 3,
        next_action: str = "",
        early_exit: bool = False,
        autonomy: str = "ask",
        journal_root: str | None = None,
        now: str | None = None,
    ) -> "Status":
        """Build a freshly-scaffolded ``kind=task`` Status in
        ``state=pending``."""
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
            early_exit=early_exit,
            autonomy=autonomy,
            journal_root=journal_root,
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
            "persona", "next_action", "session_ref", "early_exit",
            "autonomy", "journal_root",
        }
        unknown = set(data) - (required | optional_keys | _LEGACY_KEYS)
        if unknown:
            raise JournalModelError(
                f"status.json has unknown keys: {sorted(unknown)}"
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
        except (TypeError, ValueError) as exc:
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

        autonomy_val = data.get("autonomy", "ask")
        if autonomy_val not in SUPPORTED_AUTONOMY:
            raise JournalModelError(
                f"autonomy must be one of {list(SUPPORTED_AUTONOMY)}; "
                f"got {autonomy_val!r}"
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
            early_exit=bool(data.get("early_exit", False)),
            autonomy=autonomy_val,
            journal_root=data.get("journal_root"),
        )

    @classmethod
    def from_json(cls, text: str) -> "Status":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise JournalModelError(
                f"status.json is not valid JSON: {exc}"
            ) from exc
        if not isinstance(data, dict):
            raise JournalModelError(
                f"status.json must be a JSON object; got {type(data).__name__}"
            )
        return cls.from_dict(data)

    # ---- heartbeat / staleness ----

    def heartbeat_age_seconds(self, *, now: str | None = None) -> float:
        """Seconds elapsed since ``updated_at``. A negative value (clock
        skew, hand-edited timestamp) is clamped to 0 so the sweep does
        not flag a task as 'stale into the future'.

        Wraps both ``ValueError`` (from ``_parse_iso`` on malformed
        strings) and ``TypeError`` (naive-vs-aware subtraction) as
        ``JournalModelError`` so the sweep's malformed-entry handling
        is the single failure path -- one bad ``updated_at`` should
        flag *that* task as malformed, never abort classification of
        every other task in ``active/``.
        """
        now_str = now or _utcnow_iso()
        try:
            now_dt = _parse_iso(now_str)
            then_dt = _parse_iso(self.updated_at)
            delta = (now_dt - then_dt).total_seconds()
        except (ValueError, TypeError) as exc:
            raise JournalModelError(
                f"cannot compute heartbeat age from updated_at "
                f"{self.updated_at!r}: {exc}"
            ) from exc
        return max(0.0, delta)

    def is_stale(self, *, stuck_timeout_sec: int, now: str | None = None) -> bool:
        """A task is ``stale`` iff it is ``in_progress`` AND its
        heartbeat is older than ``stuck_timeout_sec``."""
        if self.state is not State.IN_PROGRESS:
            return False
        return self.heartbeat_age_seconds(now=now) > stuck_timeout_sec

    def is_fresh_in_progress(
        self, *, stuck_timeout_sec: int, now: str | None = None,
    ) -> bool:
        """The fresh-in-progress classification: ``in_progress`` AND
        heartbeat within ``stuck_timeout_sec``. The heartbeat is the soft
        lease. NOTE: with the attach signal (``session_ref``), a *fresh*
        heartbeat only means "do not touch" when a session is actually
        attached -- see :meth:`in_progress_class`, which is what the
        sweep and ``claim`` now use."""
        if self.state is not State.IN_PROGRESS:
            return False
        return self.heartbeat_age_seconds(now=now) <= stuck_timeout_sec

    def in_progress_class(
        self, *, stuck_timeout_sec: int, now: str | None = None,
    ) -> str:
        """Classify an ``in_progress`` task by whether a session is
        *attached* (``session_ref`` set) and, if so, whether its
        heartbeat is fresh.

        The attach signal is decoupled from the heartbeat: ``session_ref``
        answers "is a session driving this right now?"; the heartbeat is
        consulted *only* to catch a crashed owner. Returns one of:

        - ``"idle"``    -- detached (``session_ref is None``): cleanly
          handed off or never claimed. Resumable **immediately** -- no
          heartbeat wait. This is the instant-resume class.
        - ``"busy"``    -- attached + fresh heartbeat: a live session
          owns it right now. Do not touch.
        - ``"crashed"`` -- attached + stale heartbeat: the owning session
          went silent past ``stuck_timeout_sec``. Reclaimable (rescue).

        Raises ``JournalModelError`` if called on a non-``in_progress``
        task (the caller gates on ``state``)."""
        if self.state is not State.IN_PROGRESS:
            raise JournalModelError(
                f"in_progress_class called on state={self.state.value!r}"
            )
        if self.session_ref is None:
            return "idle"
        if self.heartbeat_age_seconds(now=now) > stuck_timeout_sec:
            return "crashed"
        return "busy"


def _parse_iso(ts: str) -> _dt.datetime:
    """Parse an ISO 8601 string into an aware datetime. We always emit
    the trailing ``Z``; this helper accepts that *and* the explicit
    ``+00:00`` form so a hand-edited timestamp doesn't crash the sweep.

    Rejects naive timestamps (no ``Z`` and no offset) as ValueError so
    ``heartbeat_age_seconds`` can convert the failure into a
    ``JournalModelError`` and the sweep flags the single bad task as
    malformed instead of aborting. The schema requires UTC ISO 8601 --
    we don't silently treat naive input as UTC because that would mask
    real bugs in a future writer.
    """
    if ts.endswith("Z"):
        ts = ts[:-1] + "+00:00"
    parsed = _dt.datetime.fromisoformat(ts)
    if parsed.tzinfo is None:
        raise ValueError(
            f"timestamp {ts!r} is naive (no timezone offset); "
            "the schema requires UTC ISO 8601 with a Z or +00:00 suffix"
        )
    return parsed
