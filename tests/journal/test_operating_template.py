"""Lightweight smoke test for the OPERATING.md template content.

The template is design copy. Tests pin only the load-bearing landmarks
(headings + the decision-procedure step numbers) so we catch an
accidental delete; they do NOT pin prose, which the design may evolve.
"""

from __future__ import annotations

import pytest

from tigerharness.journal.operating_template import OPERATING_MD


def test_template_is_nonempty_string():
    assert isinstance(OPERATING_MD, str)
    assert len(OPERATING_MD) > 500  # well above any accidental truncation


def test_required_headings_present():
    """If any of these go missing the protocol contract is broken."""
    for h in [
        "# OPERATING.md",
        "## Where state lives",
        "## How to read state",
        "## The decision procedure",
        "## Stop conditions",
        "## Crash detection",
        "## What NOT to do",
    ]:
        assert h in OPERATING_MD, f"missing required heading: {h!r}"


def test_decision_procedure_lists_six_steps():
    """The 6-step procedure (sweep, pick, read, work, on-stop, end) is the
    load-bearing contract. Any rename breaks the driver skill."""
    for marker in ["1. **Lazy sweep**", "2. **Pick exactly ONE",
                   "3. **Read context**", "4. **Work the task continuously**",
                   "5. **On stop**", "6. **End the drive."]:
        assert marker in OPERATING_MD, f"missing step marker: {marker!r}"


def test_busy_means_a_live_owner_process():
    """The 'live owner = leave alone' rule must be in the on-disk
    protocol, not just in the design doc -- the driver reads OPERATING.md,
    not the design doc. Since ADR 0014 it is the claiming process, not a
    heartbeat, so nothing may tell the driver to keep one fresh."""
    text = OPERATING_MD.lower()
    assert "owner process" in text
    assert "however long" in text
    assert "there is no heartbeat to keep fresh" in text
    assert "refresh `updated_at`" not in text
    assert "stuck_timeout" not in text


def test_pick_prioritises_finishing_before_starting():
    """Finish-before-start: an in_progress task is resumed before any
    new pending task begins (a later task may depend on the in-flight
    one). This is the load-bearing serial-queue contract."""
    text = OPERATING_MD.lower()
    assert "priority order" in text
    assert "resumable" in text


def test_attach_signal_claim_release_documented():
    """The instant-resume contract: session_ref is the attach signal,
    the idle/busy/crashed classification, the claim/release CLIs, and
    that a clean hand-off resumes with no wait."""
    text = OPERATING_MD.lower()
    assert "session_ref" in text
    for word in ("idle", "busy", "crashed"):
        assert word in text, f"missing classification term: {word!r}"
    assert "journal claim" in text
    assert "journal release" in text
    assert "immediately" in text


def test_one_task_per_drive_contract_pinned():
    """ADR 0014's drive: 1) a busy-only queue is a cheap no-op; 2) a drive
    works one task and ends -- no cascade to the next; 3) a full context
    is compacted, not handed off, and after a compaction the driver
    re-reads status.json and the task log rather than trusting its
    memory; 4) the claim cap, not the driver, blocks a task that keeps
    not finishing."""
    text = OPERATING_MD
    low = text.lower()
    assert "cheap no-op fast path" in low
    assert "a drive works exactly one\ntask" in low
    assert "do not re-sweep for another task" in low
    assert "cascade" not in low
    assert "early_exit" not in low
    assert "context compaction is not a stop" in low
    assert "re-read\n   `status.json`" in text
    assert "progress.md` before going on" in text
    assert "moves the task\n  to `blocked`" in text
    assert "TIGERHARNESS_JOURNAL_STUCK_TIMEOUT" not in text


def test_finish_before_start_guard_pinned():
    """Priority branch (b): a *busy* `in_progress` task defers any `pending`
    pickup (finish-before-start). The lazy-loaded skill once dropped this
    (critique R2) -- pin it in the contract so it can't silently vanish here
    too, since the skill defers to OPERATING.md on conflict."""
    assert "do NOT start new" in OPERATING_MD       # busy -> defer pending
    assert "finish before any" in OPERATING_MD.lower()


def test_task_done_note_durable_record_guidance_pinned():
    """The compaction x per-persona-memory interaction: a `kind=task`'s
    only ingested memory is the single done-note, written at the end, so
    it must be assembled from the durable record (progress.md /
    artifacts) -- a long session may have compacted its early work away,
    and tiger-memory ingests only worklog/, never progress.md. Pin this
    landmark so the guidance can't be silently dropped (critique R5)."""
    low = OPERATING_MD.lower()
    assert "durable record" in low
    assert "ingests only" in low   # ...worklog/ (never progress.md)


def test_current_template_not_in_prior_hash_manifest():
    """Maintenance footgun guard (mirror of the skill manifest test in
    test_init): the CURRENT OPERATING_MD must never be listed in
    scaffold._PRIOR_OPERATING_HASHES. The manifest records *prior* shipped
    templates (so an unmodified earlier ship refreshes); listing the
    current one stops propagation and is the 'appended the new hash instead
    of the old one' slip."""
    import hashlib
    from tigerharness.journal import scaffold
    current = hashlib.sha256(OPERATING_MD.encode("utf-8")).hexdigest()
    assert current not in scaffold._PRIOR_OPERATING_HASHES


def test_current_template_matches_the_current_hash_manifest():
    """The propagation guard, mirroring ``test_skill_hash_guard``.

    ``_PRIOR_OPERATING_HASHES`` is an instruction with no enforcement:
    before this test you could edit OPERATING_MD, register nothing, and
    watch the entire suite pass at 100% while every existing journal
    silently stopped receiving protocol updates. Two entries in that set
    are that exact mistake being repaired after the fact -- one of them
    says so ("shipped but never registered here").

    Failing here is not a bug in the template. It means the template
    changed and the manifest has not been rolled yet; the message says
    what to do."""
    import hashlib
    from tigerharness.journal import scaffold
    current = hashlib.sha256(OPERATING_MD.encode("utf-8")).hexdigest()
    assert current == scaffold._CURRENT_OPERATING_HASH, (
        f"OPERATING_MD changed: it now hashes to {current} but "
        f"scaffold._CURRENT_OPERATING_HASH says "
        f"{scaffold._CURRENT_OPERATING_HASH}. Fix in scaffold.py: "
        f"(i) add the OLD hash {scaffold._CURRENT_OPERATING_HASH!r} to "
        f"_PRIOR_OPERATING_HASHES so existing journals auto-refresh, and "
        f"(ii) set _CURRENT_OPERATING_HASH = {current!r}."
    )


@pytest.mark.parametrize(
    "pre_edit",
    [
        # pre step-body render (2026-08-14, this change)
        "5cd76431b04dbf9d1ebab7f54ed6c386099eca502f65d8e1f39461800190a5d8",
        # pre graph-walk-wording render (2026-08-14, the change before it)
        "41e3ddf1e9070ff476a7334b40e3513f54471e460f38e0eaf7d1e13f6ed41d97",
    ],
)
def test_pre_edit_render_registered_as_prior(pre_edit):
    """Each render shipped before a wording change is a copy some live
    journal carries on disk. Its sha256 must stay in
    scaffold._PRIOR_OPERATING_HASHES or that journal silently stops
    receiving protocol updates -- the refresh only happens for a byte
    match against a *registered* prior.

    This is the half of the propagation contract no other test covers:
    `test_operating_md_refreshed_when_unmodified_prior_ship` proves
    "registered => refreshed" against a monkeypatched manifest, and
    `test_operating_md_not_overwritten_when_present` proves
    "unregistered => untouched". Neither notices a missing entry in the
    real manifest, which is exactly the step most easily forgotten."""
    from tigerharness.journal import scaffold
    assert pre_edit in scaffold._PRIOR_OPERATING_HASHES


def test_per_persona_memory_gates_documented():
    """Per-persona memory protocol: the CLI gates that route each
    persona's worklog note exist, but they only fire if the driver
    learns to call them. Pin the landmarks so a doc edit can't silently
    drop the contract that activates Phases 1-3 in a live drive:

    - claim takes --driver (attribution + double-count suppression); the
      drive thread_ts flows automatically via TIGERHARNESS_SLACK_THREAD_TS,
      with --drive-thread retained as an explicit override;
    - a `done` requires --output (the note is the ticket);
    - a step's note goes to a persona's memory via `journal step-done`,
      with --persona for a step another persona did;
    - the worklog is named as the per-persona memory record.
    """
    text = OPERATING_MD
    assert "--driver" in text
    # The thread_ts is harness-supplied, not hand-copied -- pin both the
    # env-var transport and the override flag so an edit can't silently
    # revert to "paste the thread id by hand".
    assert "TIGERHARNESS_SLACK_THREAD_TS" in text
    assert "--drive-thread" in text
    assert "--output" in text
    assert "journal step-done" in text
    assert "--persona" in text
    assert "[bridge-context]" in text
    assert "worklog" in text.lower()
    # The "note is the ticket" enforcement phrasing must survive edits --
    # it is the load-bearing mental model for the gates.
    assert "the ticket" in text.lower()


#: CLI surface ADR 0014 removed. argparse rejects every one of these, so a
#: contract or bundled skill that still taught one would send a drive into
#: a usage error (exit 2) the moment it followed the text.
_RETIRED_CLI = (
    "--any-lane",
    "journal defer",
    "journal materialize",
    "journal schedule",
    # The workflow compiler and its verbs (C6).
    "--kind workflow",
    "--playbook",
    "--task-brief",
    "--brief-file",
    "--captain",
    "journal compile-context",
    "journal compile-prompts",
    "journal validate-graph",
    "journal land-compile",
    "journal compile-fail",
    "journal compile-retry",
    "journal append-steps",
    "journal validate-personas",
    "--verdict APPROVE",
)


@pytest.mark.parametrize("needle", _RETIRED_CLI)
def test_no_retired_cli_is_taught(needle):
    from tigerharness.init import _bundled_skills_dir
    assert needle not in OPERATING_MD
    for skill in sorted(_bundled_skills_dir().glob("*/SKILL.md")):
        assert needle not in skill.read_text(encoding="utf-8"), skill


def test_retired_workflow_tasks_are_named_with_their_way_out():
    """A journal upgraded from 0.6.x may still hold kind=workflow tasks.
    The contract must say what the driver sees (a *retired* bucket it never
    picks) and the two ways out (0.6.2 or ``journal abort``), or a drive
    that meets one is left guessing."""
    assert "**retired**" in OPERATING_MD
    assert "0.6.2" in OPERATING_MD
    assert "journal abort" in OPERATING_MD


def test_no_workflow_sub_protocols_remain():
    """C6 removed the compiler; the sub-protocols that drove it must not
    survive in the contract a drive reads."""
    for heading in ("## Compile sub-protocol", "## Graph-walk sub-protocol",
                    "## Step-append sub-protocol"):
        assert heading not in OPERATING_MD
