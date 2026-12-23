"""Tests for ``tigerharness.journal.models``: Status + State + JSON round-trip."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from tigerharness.journal import models
from tigerharness.journal.models import (
    _LEGACY_KEYS,
    RETIRED_KINDS,
    JournalModelError,
    State,
    Status,
)
from tigerharness.journal.owner import Owner


# ---------------------------------------------------------------------------
# Status.new -- field validation
# ---------------------------------------------------------------------------

class TestStatusNew:
    def test_minimal_happy_path(self):
        s = Status.new(
            id="20260602-test-12345678",
            title="Test",
            persona="Mitsui",
            now="2026-06-02T08:00:00Z",
        )
        assert s.state is State.PENDING
        assert s.sessions == 0
        assert s.max_sessions == 5  # default
        assert s.owner is None
        assert s.created_at == s.updated_at == "2026-06-02T08:00:00Z"
        assert s.session_ref is None
        assert s.next_action == ""

    def test_strips_title_and_persona(self):
        s = Status.new(
            id="x",
            title="  Test  ",
            persona="  Mitsui  ",
            now="2026-06-02T08:00:00Z",
        )
        assert s.title == "Test"
        assert s.persona == "Mitsui"

    def test_new_only_builds_kind_task(self):
        """Status.new takes no kind: everything it builds is kind=task,
        the only kind this version runs (ADR 0014 removed workflow)."""
        s = Status.new(id="x", title="t", persona="P")
        assert s.kind == "task" and not s.retired
        with pytest.raises(TypeError):
            Status.new(id="x", title="t", persona="P", kind="workflow")

    def test_blank_title_rejected(self):
        with pytest.raises(JournalModelError):
            Status.new(
                id="x", title="   ", persona="P",
                now="2026-06-02T08:00:00Z",
            )

    def test_blank_persona_rejected(self):
        with pytest.raises(JournalModelError):
            Status.new(
                id="x", title="t", persona="   ",
                now="2026-06-02T08:00:00Z",
            )

    def test_zero_max_sessions_rejected(self):
        with pytest.raises(JournalModelError):
            Status.new(
                id="x", title="t", persona="P", max_sessions=0,
                now="2026-06-02T08:00:00Z",
            )

    def test_now_defaults_to_utcnow(self, monkeypatch):
        from tigerharness.journal import models as m
        monkeypatch.setattr(m, "_utcnow_iso", lambda: "2099-12-31T23:59:00Z")
        s = Status.new(id="x", title="t", persona="P")
        assert s.created_at == "2099-12-31T23:59:00Z"
        assert s.updated_at == "2099-12-31T23:59:00Z"


# ---------------------------------------------------------------------------
# JSON round-trip
# ---------------------------------------------------------------------------

class TestJsonRoundTrip:
    def _make(self) -> Status:
        return Status.new(
            id="20260602-test-12345678",
            title="Test",
            persona="Mitsui",
            now="2026-06-02T08:00:00Z",
        )

    def test_to_json_then_from_json_identity(self):
        s = self._make()
        s2 = Status.from_json(s.to_json())
        assert s == s2

    def test_state_serialises_as_plain_string(self):
        s = self._make()
        decoded = json.loads(s.to_json())
        assert decoded["state"] == "pending"
        assert isinstance(decoded["state"], str)

    def test_needs_input_state_round_trips(self):
        """A parked task (state=needs_input) serialises to the plain
        wire value and round-trips through from_json. Guards the new
        State enum member against a missing serialisation path."""
        import dataclasses

        s = dataclasses.replace(self._make(), state=State.NEEDS_INPUT)
        decoded = json.loads(s.to_json())
        assert decoded["state"] == "needs_input"
        assert Status.from_json(s.to_json()).state is State.NEEDS_INPUT

    def test_from_json_rejects_non_json(self):
        with pytest.raises(JournalModelError):
            Status.from_json("not json")

    def test_from_json_rejects_non_object(self):
        with pytest.raises(JournalModelError) as exc:
            Status.from_json("[1, 2, 3]")
        assert "JSON object" in str(exc.value)

    def test_from_json_refuses_json_too_deep_to_parse(self, monkeypatch):
        """Pinned here, not left to the stack: from Python 3.14 how deep
        json.loads goes is the machine's (its C stack), so a test of deep
        input alone covers this on some computers only."""
        def too_deep(text: str) -> object:
            raise RecursionError("maximum recursion depth exceeded")

        monkeypatch.setattr(models, "json", SimpleNamespace(
            loads=too_deep, JSONDecodeError=json.JSONDecodeError))
        with pytest.raises(JournalModelError, match="nested too deep"):
            Status.from_json("{}")

    @pytest.mark.parametrize("key", ["state", "autonomy"])
    def test_from_json_refuses_a_value_too_deep_to_print(self, monkeypatch,
                                                         key):
        """Parsed, a list nested too deep raised RecursionError where the
        message refusing it printed it (``{value!r}``), out of from_json
        and so out of sweep(): from Python 3.14 json.loads parses deeper
        than repr() prints, as deep as the C stack allows. Pinned by a
        value whose repr raises as such a list's does."""
        class TooDeep:
            def __repr__(self) -> str:
                raise RecursionError("maximum recursion depth exceeded")

        good = self._make().to_json()
        monkeypatch.setattr(models, "json", SimpleNamespace(
            loads=lambda text: {**json.loads(text), key: TooDeep()},
            JSONDecodeError=json.JSONDecodeError))
        with pytest.raises(JournalModelError, match="nested too deep"):
            Status.from_json(good)

    @pytest.mark.parametrize("key", ["id", "title", "kind", "created_at",
                                     "updated_at", "next_action",
                                     "session_ref"])
    def test_from_json_refuses_text_that_is_not_text(self, key):
        """A list loaded where text belongs (and printed, a deep one raised
        RecursionError later); as the kind it raised TypeError, out of
        sweep(). Each is refused now; the two optional ones may be null."""
        good = json.loads(self._make().to_json())
        with pytest.raises(JournalModelError,
                           match=f"{key} must be a string; got list"):
            Status.from_json(json.dumps({**good, key: []}))
        if key in ("next_action", "session_ref"):
            assert getattr(Status.from_json(json.dumps(
                {**good, key: None})), key) in ("", None)

    @pytest.mark.parametrize("value, says", [
        ("1e400", "must be ints"),  # inf: int() raised OverflowError
        ("9" * 4301, "not valid JSON"),  # json.loads raised ValueError
    ])
    def test_from_json_refuses_numbers_python_cannot_hold(self, value, says):
        text = json.dumps({**json.loads(self._make().to_json()),
                           "sessions": "@"}).replace('"@"', value)
        with pytest.raises(JournalModelError, match=says):
            Status.from_json(text)

    def test_from_dict_rejects_missing_required(self):
        with pytest.raises(JournalModelError) as exc:
            Status.from_dict({"id": "x"})
        assert "missing" in str(exc.value)

    def test_from_dict_rejects_unknown_keys(self):
        s = self._make().to_dict()
        s["bogus"] = "foo"
        with pytest.raises(JournalModelError) as exc:
            Status.from_dict(s)
        assert "unknown" in str(exc.value)

    def test_from_dict_rejects_invalid_state(self):
        s = self._make().to_dict()
        s["state"] = "neverexisted"
        with pytest.raises(JournalModelError):
            Status.from_dict(s)

    def test_from_dict_rejects_unsupported_kind(self):
        """``task``, plus the retired ``workflow`` an older version wrote,
        are the only kinds -- anything else is rejected by ``from_dict``
        so a hand-edited ``status.json`` cannot bypass the scope gate."""
        s = self._make().to_dict()
        s["kind"] = "lab-notebook"  # not in {task, workflow}
        with pytest.raises(JournalModelError) as exc:
            Status.from_dict(s)
        assert "lab-notebook" in str(exc.value)

    def test_from_dict_rejects_negative_sessions(self):
        s = self._make().to_dict()
        s["sessions"] = -1
        with pytest.raises(JournalModelError) as exc:
            Status.from_dict(s)
        assert "sessions" in str(exc.value)

    def test_from_dict_rejects_zero_max_sessions(self):
        s = self._make().to_dict()
        s["max_sessions"] = 0
        with pytest.raises(JournalModelError) as exc:
            Status.from_dict(s)
        assert "max_sessions" in str(exc.value)

    def test_from_dict_rejects_non_int_sessions(self):
        s = self._make().to_dict()
        s["sessions"] = "many"
        with pytest.raises(JournalModelError):
            Status.from_dict(s)


# ---------------------------------------------------------------------------
# Legacy keys and the retired kind=workflow (ADR 0014)
# ---------------------------------------------------------------------------

def _workflow_dict(**over) -> dict:
    """A kind=workflow status.json as 0.6.x wrote it (key order and value
    types copied from a real journal; tests/journal/test_legacy_tasks.py
    runs the CLI over a whole fixture journal of these)."""
    d = {
        "id": "20260613-074827-workflow-x-7b8c9d0e", "title": "W",
        "kind": "workflow", "state": "done", "persona": "Lead",
        "sessions": 1, "max_sessions": 10,
        "created_at": "2026-06-13T07:48:27Z",
        "updated_at": "2026-06-13T08:34:05Z", "next_action": "",
        "session_ref": None, "early_exit": False, "autonomy": "ask",
        "compile_pending": False, "compile_phase": "complete",
        "journal_root": "/srv/teams/Example/journal",
        "playbook_name": "default",
    }
    d.update(over)
    return d


class TestLegacyKeys:
    """Keys an older version wrote load and are dropped; none is ever
    written back."""

    def test_legacy_keys_are_the_removed_fields(self):
        assert _LEGACY_KEYS == {
            "compile_pending", "compile_phase", "playbook_name",
            "schedule_def", "schedule_due", "early_exit",
        }

    @pytest.mark.parametrize("key", sorted(_LEGACY_KEYS))
    def test_any_value_loads_on_a_task_and_is_dropped(self, key):
        """The old per-kind gates (compile_* rejected on a task, bools and
        enums checked on a workflow) are gone: a legacy key is accepted
        whatever it holds, then dropped."""
        d = Status.new(id="x", title="t", persona="P").to_dict()
        d[key] = {"anything": ["at", "all"]}
        s = Status.from_dict(d)
        assert key not in s.to_dict()
        assert not hasattr(s, key)

    def test_unknown_keys_still_raise(self):
        d = _workflow_dict(bogus=1)
        with pytest.raises(JournalModelError, match="unknown keys"):
            Status.from_dict(d)


class TestRetiredWorkflow:
    def test_workflow_is_the_retired_kind(self):
        assert RETIRED_KINDS == {"workflow"}

    def test_loads_and_is_retired(self):
        s = Status.from_dict(_workflow_dict())
        assert s.kind == "workflow" and s.retired
        assert s.persona == "Lead"
        assert s.journal_root == "/srv/teams/Example/journal"

    def test_rewrite_drops_the_workflow_fields(self):
        out = Status.from_dict(_workflow_dict()).to_dict()
        assert not set(out) & _LEGACY_KEYS
        assert out["kind"] == "workflow"
        assert Status.from_dict(out).retired

    def test_null_persona_allowed_for_workflow(self):
        """A workflow with no captain wrote persona: null."""
        s = Status.from_dict(_workflow_dict(persona=None))
        assert s.persona is None
        assert json.loads(s.to_json())["persona"] is None

    def test_pre_provenance_shape_loads(self):
        d = _workflow_dict()
        for key in ("autonomy", "journal_root"):
            del d[key]
        s = Status.from_dict(d)
        assert (s.autonomy, s.journal_root) == ("ask", None)

    def test_blank_persona_rejected(self):
        with pytest.raises(JournalModelError, match="blank"):
            Status.from_dict(_workflow_dict(persona="   "))

    def test_non_string_persona_rejected(self):
        with pytest.raises(JournalModelError, match="must be a string"):
            Status.from_dict(_workflow_dict(persona=42))

    def test_from_dict_rejects_non_string_persona_for_task(self):
        """Type validation on persona for kind=task -- a non-string
        value (e.g. integer) is a corrupted entry, not 'use the
        default'."""
        s = Status.new(id="t1", title="t", persona="P").to_dict()
        s["persona"] = 42
        with pytest.raises(JournalModelError) as exc:
            Status.from_dict(s)
        assert "must be a string" in str(exc.value)

    def test_from_dict_rejects_null_persona_for_task(self):
        """A null persona on a kind=task entry is rejected -- only the
        retired kind=workflow allowed a null captain."""
        s = Status.new(id="t1", title="t", persona="P").to_dict()
        s["persona"] = None
        with pytest.raises(JournalModelError) as exc:
            Status.from_dict(s)
        assert "required for kind=task" in str(exc.value)

    def test_from_dict_rejects_blank_persona_for_task(self):
        s = Status.new(id="t1", title="t", persona="P").to_dict()
        s["persona"] = "  "
        with pytest.raises(JournalModelError, match="blank"):
            Status.from_dict(s)


# ---------------------------------------------------------------------------
# owner -- the process holding a claim
# ---------------------------------------------------------------------------

OWNER = Owner(pid=4242, starttime=700, boot_id="b00t", pidns="pid:[1]",
              uid=1000)
_GOOD = {"pid": 4242, "starttime": 700, "boot_id": "b", "pidns": "pid:[1]",
         "uid": 1000}


def _owner(**over):
    d = dict(_GOOD)
    d.update(over)
    return {k: v for k, v in d.items() if v is not _DROP}


_DROP = object()


class TestOwnerField:
    def test_round_trips(self):
        s = Status.new(id="x", title="t", persona="P")
        s.owner = OWNER
        out = s.to_dict()
        assert out["owner"] == {"pid": 4242, "starttime": 700,
                                "boot_id": "b00t", "pidns": "pid:[1]",
                                "uid": 1000}
        assert Status.from_json(s.to_json()) == s

    def test_session_id_round_trips_and_is_left_out_when_none(self):
        from dataclasses import replace
        s = Status.new(id="x", title="t", persona="P")
        s.owner = replace(OWNER, session_id="d919fbe6")
        assert s.to_dict()["owner"]["session_id"] == "d919fbe6"
        assert Status.from_json(s.to_json()) == s
        s.owner = OWNER
        assert "session_id" not in s.to_dict()["owner"]

    def test_none_is_left_out_of_the_file(self):
        """So a task nobody holds still loads in tigerharness 0.6.2, which
        rejects keys it does not know."""
        d = Status.new(id="x", title="t", persona="P").to_dict()
        assert "owner" not in d
        d["owner"] = None
        assert Status.from_dict(d).owner is None

    @pytest.mark.parametrize("bad", [
        "4242",
        {"pid": 4242, "starttime": 700},
        # an owner from before pidns and uid were recorded
        {"pid": 4242, "starttime": 700, "boot_id": "b"},
        _owner(pidns=_DROP),
        _owner(uid=_DROP),
        _owner(comm="claude"),
        _owner(pid="4242"),
        _owner(pid=True),
        _owner(pid=0),
        _owner(starttime=-1),
        _owner(starttime=7.5),
        _owner(boot_id=" "),
        _owner(boot_id=1),
        _owner(pidns=""),
        _owner(uid=-1),
        _owner(uid=False),
        _owner(session_id=""),
        _owner(session_id=7),
    ])
    def test_a_bad_owner_is_a_model_error(self, bad):
        d = Status.new(id="x", title="t", persona="P").to_dict()
        d["owner"] = bad
        with pytest.raises(JournalModelError, match="owner"):
            Status.from_dict(d)


class TestEarlyExitIsLegacy:
    """early_exit switched the session cascade (ADR 0014 removed it): an
    old file's value loads and is dropped."""

    @pytest.mark.parametrize("value", [True, False])
    def test_loads_and_is_dropped(self, value):
        d = Status.new(id="x", title="t", persona="P").to_dict()
        d["early_exit"] = value
        s = Status.from_dict(d)
        assert "early_exit" not in s.to_dict()
        assert not hasattr(s, "early_exit")


class TestAutonomy:
    """autonomy -- ask (default) vs judgement (yellow-light self-resolve)."""

    def test_default_ask(self):
        assert Status.new(id="x", title="t", persona="P").autonomy == "ask"

    def test_judgement_settable_and_round_trips(self):
        s = Status.new(id="x", title="t", persona="P", autonomy="judgement")
        assert s.autonomy == "judgement"
        assert Status.from_json(s.to_json()).autonomy == "judgement"

    def test_invalid_value_rejected_at_construction(self):
        with pytest.raises(JournalModelError):
            Status.new(id="x", title="t", persona="P", autonomy="yolo")

    def test_legacy_status_without_field_defaults_ask(self):
        d = Status.new(id="x", title="t", persona="P").to_dict()
        d.pop("autonomy")
        assert Status.from_dict(d).autonomy == "ask"

    def test_invalid_on_disk_value_rejected(self):
        d = Status.new(id="x", title="t", persona="P").to_dict()
        d["autonomy"] = "maybe"
        with pytest.raises(JournalModelError):
            Status.from_dict(d)


class TestLegacySessionRef:
    """Pre-instant-resume status.json had no `session_ref` key; such an
    in_progress task must load with session_ref=None and classify as
    idle (resumable now), not stay stuck."""

    def test_missing_session_ref_loads_none_and_classifies_idle(self):
        from tigerharness.journal.sweep import in_progress_class

        d = Status.new(id="x", title="t", persona="P").to_dict()
        d.pop("session_ref")
        d["state"] = "in_progress"
        d["sessions"] = 1
        s = Status.from_dict(d)
        assert s.session_ref is None
        assert in_progress_class(s) == "idle"


class TestLegacyScheduleStamps:
    """Recurring schedules are gone (ADR 0014), but a task one of them
    materialized under 0.6.x still carries ``schedule_def`` /
    ``schedule_due`` in its status.json. It must keep loading; a rewrite
    (claim, release) drops the stamps, which nothing reads any more."""

    def test_stamps_load_and_are_dropped_on_rewrite(self):
        d = Status.new(id="x", title="t", persona="P").to_dict()
        d["schedule_def"] = "daily-digest"
        d["schedule_due"] = "2026-09-01T16:00:00Z"
        s = Status.from_json(json.dumps(d))
        out = json.loads(s.to_json())
        assert "schedule_def" not in out and "schedule_due" not in out
        del d["schedule_def"], d["schedule_due"]
        assert out == d


# ---------------------------------------------------------------------------
# read_status / parse_utc
# ---------------------------------------------------------------------------

class TestReadStatus:
    def test_reads_a_task_in_its_own_folder(self, tmp_path):
        from tigerharness.journal.models import read_status
        p = tmp_path / "status.json"
        p.write_text(Status.new(id="t1", title="t", persona="P").to_json())
        assert read_status(p, "t1").id == "t1"

    def test_an_id_that_is_not_the_folders_is_invalid(self, tmp_path):
        """C-8: a copied status.json would make every command act on one
        task while reporting another."""
        from tigerharness.journal.models import read_status
        p = tmp_path / "status.json"
        p.write_text(Status.new(id="t1", title="t", persona="P").to_json())
        with pytest.raises(JournalModelError, match="its folder is 't2'"):
            read_status(p, "t2")

    def test_not_utf8_is_invalid_not_a_crash(self, tmp_path):
        from tigerharness.journal.models import read_status
        p = tmp_path / "status.json"
        p.write_bytes(b"\xff\xfe{}")
        with pytest.raises(JournalModelError, match="not UTF-8"):
            read_status(p, "t1")

    def test_missing_is_an_os_error(self, tmp_path):
        from tigerharness.journal.models import read_status
        with pytest.raises(OSError):
            read_status(tmp_path / "status.json", "t1")


class TestParseUtc:
    @pytest.mark.parametrize("text, epoch", [
        ("2026-06-02T08:00:00Z", 1780387200),
        ("2026-06-02T08:00:00+00:00", 1780387200),
        ("2026-06-02T08:00:00", 1780387200),       # naive: read as UTC
        ("2026-06-02T10:00:00+02:00", 1780387200),
    ])
    def test_parses(self, text, epoch):
        from tigerharness.journal.models import parse_utc
        assert parse_utc(text).timestamp() == epoch

    @pytest.mark.parametrize("value", ["yesterday", "", None, 1780387200])
    def test_unparseable_is_none(self, value):
        from tigerharness.journal.models import parse_utc
        assert parse_utc(value) is None
