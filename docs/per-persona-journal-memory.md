# Per-persona memory from journal-driven work

## At a glance
- **What:** how journal work becomes per-persona memory — the gates
  (`claim`/`release`/`step-done`) write persona-stamped worklog notes;
  tiger-memory ingests those, not the raw drive transcript.
- **When you need it:** understanding `--driver`/`--output`, why the worklog
  is the memory rail, or why a drive doesn't double-count its transcript.
- **Must-not-miss:** the worklog note is the attribution record — never
  hand-write `worklog/`; the gates stamp the persona.

## Details

Status: **shipped & live** (2026-06-08). Merged to `main` (PR #43) and
deployed to the running multi-team Slack bridge; phases 1-4 shipped (see
"Phasing & dependencies" for the per-phase commit trail). Phase 0
(roster rollout) is complete — all 9 Shohoku personas now carry a
tiger-memory store, so journal-driven work materializes per-persona
memory across the roster. Live-verified 2026-06-08: a real bridge turn
carries `TIGERHARNESS_SLACK_THREAD_TS` into the agent's subprocess env
(the harness-enforced suppression transport), and both lanes register
cleanly on restart.

**Update (2026-12-08):** [ADR 0014](adr/0014-slim-harness-for-a-strong-model.md)
removed `kind=workflow`, and with it this design's workflow half: the
compile-round worklog entries (`land-compile`), the graph-walk
`step-done` gate, and the `release` completion-check that backed it.
`journal step-done` survives in a new, `kind=task` shape (see §2).
Worklog entries an older version wrote with `kind: "workflow"` still
read. The sections below describe what is live; the phasing trail keeps
the original commits.

Author: Anzai (Shohoku)
Related: [`subscription-backend.md`](subscription-backend.md),
[`tiger-memory.md`](tiger-memory.md),
[`tiger-memory-sweep-protocol.md`](tiger-memory-sweep-protocol.md)

## Problem

As the team moves most work onto the journal driver (`drive-journal`),
all of that work happens inside **one** Claude session — the
human-triggered driver's. The driver adopts each persona *in-session*
via the four-line preamble (`PERSONA:` / `ROLE:` / `STEP:` /
`OBJECTIVE:`); no separate sessions, by design (the billing rule of the
time forbade a headless CLI (`claude -p` / `codex exec`) for persona steps, and helper sub-agents
are dropped from memory by the sidechain filter, B7).

tiger-memory attributes a whole transcript to **one** owner via
`threads.json`. So every drive — Anzai planning, Rukawa implementing,
Mitsui testing — collapses into the **driver's** store. The specialists'
own stores get nothing. We want each persona to remember the work it
personally did.

## Goals

- A persona's journal work lands in **that persona's** memory store.
- Applies to every journal task: the assigned persona's work, and a
  step another persona does inside the task (an independent review,
  say).
- The driver keeps only a **very thin** trace — one line per task
  actually driven or rescued. No memory at all for no-op iterations
  (empty queue, busy-only exit) — those are cron-like noise.
- Attribution is **enforced in harness code**, not requested in a
  prompt. A persona turn cannot advance without leaving its record.

## Non-goals

- Quality of a note's prose. Code can guarantee a note **exists** and
  is **correctly attributed**; it cannot force it to be well-written.
  The worst case becomes a thin note, never a missing one.
- Re-architecting to per-persona sessions (forbidden by the billing
  model — this is the constraint we design around).

## Decisions (from the brainstorm)

1. **Scope:** both `kind=task` and `kind=workflow` (ADR 0014 later
   removed `kind=workflow`).
2. **Driver share:** very thin — only real tasks driven/rescued;
   nothing for no-op sweeps.
3. **Protocol changes:** allowed where they make enforcement easier and
   more robust.
4. **Enforcement principle:** *the note is the ticket to advance.* The
   journal CLI that moves the work forward writes (and verifies) the
   note and refuses to advance without it.

## Architecture overview

Drive memory off the journal's **structured records**, not the raw
transcript. The journal already produces durable, persona-attributable
artifacts; reading those is robust, whereas parsing the transcript for
`PERSONA:` markers is brittle (a forgotten/misformatted preamble
mis-routes silently).

Three moving parts:

1. **Write path (harness code):** every persona turn produces a
   *worklog entry*, emitted by the journal CLI the turn must call to
   proceed. The driver writes a thin entry at `claim`/`release`.
2. **Ingestion path (memory code):** a new `JournalWorklogAdapter`
   source discovers worklog entries, attributes each by its `persona`
   frontmatter, and feeds the sweep → plan → extract → ingest machinery
   (the source-adapter input feed is unchanged across the bounded-store
   revamp — only the extraction contract + stores downstream changed; see
   [`tiger-memory.md`](tiger-memory.md)).
3. **Double-count suppression:** the drive transcript is marked so the
   `claude_transcript` and `codex_transcript` adapters skip it — otherwise the driver would
   *also* get a fat summary of the whole drive, defeating the "thin"
   goal.

Plus a **prerequisite:** every persona that does journal work needs a
tiger-memory config + store. Today only Anzai & Ayako have them.

## The enforcement principle (load-bearing)

> A persona's work ends by handing its note to a journal CLI gate.
> The gate writes the worklog entry — **stamping the persona itself,
> from `status.json`'s assigned persona or the team roster, so the name
> can never be wrong** — and only then records the work. No note → the
> gate refuses → the work is not recorded.

For a task the gates are `release --state done --output <note>` (the
assigned persona's note for the whole task) and `step-done --output
<note>` (one finished step's note, mid-task).

## Components

### 1. Worklog format & location

One markdown file per turn under the task directory, surviving archival
to `done/`:

```
active/<task-id>/worklog/NNNN-<persona>-<step>.md
```

YAML frontmatter + body (the turn's narrative output):

```yaml
---
task_id: <id>
kind: task               # "workflow" on entries an older version wrote
persona: Rukawa          # stamped by code: the assigned persona, or step-done --persona
role: driver             # driver entry only
step: <"drive" | "task-work" | the step-done --step name>
objective: <one line>
verdict: pass | fail | n/a   # step-done only, optional
reason: new | resume | rescue   # driver entry only
started_at / ended_at
---
<the turn's substantive output: what was done, decided, produced>
```

Rationale for files (vs a single `worklog.jsonl`): human-readable,
drill-down friendly, trivial to write atomically per turn.

### 2. Write path (harness code)

- **`claim`** (`cmd_claim`): when claiming a `pending` / `idle` /
  `crashed` task (i.e. a *real* drive or rescue) **with `--driver`**,
  write a thin driver worklog entry — `task_id`, `kind`, `reason` (new /
  resume / rescue), attributed to the **driver persona**. No-op sweeps
  never call `claim`, so they leave no trace (satisfies decision #2).
  Driver persona supplied by the drive session via `--driver <name>`
  (the session knows its own persona); without `--driver` the claim
  writes no trace at all.
- **`release`** (`cmd_release`): release writes **no** driver entry —
  the thin driver trace is written once at `claim`, never appended to.
  Its memory role is the **completion gate** (drive context only, i.e.
  `--driver` given): a `kind=task` `--state done` **requires** a
  non-empty `--output <note>` (the assigned persona's work note, stamped
  with `status.persona`) and refuses otherwise. Refusals happen before
  any state change, so the task stays resumable.
- **Step gate** `journal step-done --task <id> --step <name> --output
  <path> [--persona <P>] [--verdict pass|fail|n/a] [--session-ref R]`:
  records one finished step of a claimed (`in_progress`) task. It writes
  one worklog entry, stamped with the task's assigned persona or with
  `--persona` (resolved through the roster, aliases included; a name
  off the roster is refused), and appends one line to `progress.md`. It
  refuses a missing or empty `--output`, and changes no state: no
  hand-off. It takes no `--driver`. Use it when a step's
  work belongs in a persona's own memory, such as another persona's
  independent review.

### 3. Ingestion path (memory code)

- **New source adapter** `JournalWorklogAdapter`
  (`tiger_memory/sources/journal_worklog.py`): discovers
  `*/worklog/*.md` under the journal root (both `active/` and `done/`),
  reads frontmatter, filters by `persona`, and emits `SourceRecord`s.
- **Grouping:** the extraction unit is **per (task, persona)** — "Rukawa's
  memory of task X" — not per-turn. Fewer sub-agent calls, a natural
  recall unit. Individual turn files remain the underlying detail.
  `conversation_uuid = uuid5("journal:" + team + "/" + task_id + "/" +
  persona)` (precedent: `docs.py` derives uuid5 from a path). Stable as
  the task grows; the existing addendum/growth path handles
  re-summarization.
- **Config wiring:** each persona's `tiger-memory.config.yaml` gains a
  source:

  ```yaml
  - kind: journal_worklog
    journal_root: <team-root>/journal/   # e.g. teams/Shohoku/journal/
    persona: Rukawa
  ```

  and a matching branch in `lifecycle.py:_build_adapters`
  (alongside `claude_code` and `codex`).
- **Sweep staleness must see worklog activity.** A specialist (e.g.
  Rukawa) may have *no* direct Slack threads — only worklog entries from
  drives. The team-sweep's per-persona "due / stale" detection must
  count worklog-file activity as new activity, or that persona is never
  swept and its journal memory never materializes. Verify against
  `sweep.py` staleness logic during Phase 2.

### 4. Double-count suppression

Without this, the transcript adapters (`claude_transcript`,
`codex_transcript`) would still fold the whole
drive into the driver's store (fat) — defeating decision #2.

- At `claim`, record the drive session's `thread_ts` to a registry,
  `journal/.drive-sessions.json`.
- `ClaudeTranscriptAdapter` and `CodexTranscriptAdapter` (shared base
  `sources/_transcripts.py`) read the registry and **skip** transcripts
  whose `thread_ts` is a registered drive session; the worklog now owns
  that content (persona slices → specialists, thin trace → driver).

**How the `thread_ts` reaches `claim` (harness-enforced).** The thread
identifier flows automatically, so suppression does not depend on the
agent remembering a flag. (Since 1.0 the Slack bridge is retired
([ADR 0014](adr/0014-slim-harness-for-a-strong-model.md)), so nothing does
step 1 any more; `claim` still reads the variable when something sets it.)

1. The slack bridge sets `TIGERHARNESS_SLACK_THREAD_TS=<thread_ts>` in
   *every* turn's subprocess environment. It does this per-turn via a
   copy of the persona's `AgentConfig` carrying the value in
   `extra["env"]`, which the `claude_p` and `codex_exec` backends merge
   into the subprocess env — no mutation of the shared `os.environ`, so
   concurrent turns never race (`slack_bridge.bridge._with_thread_env`,
   `agent_sdk.backends.claude_p`, `agent_sdk.backends.codex_exec`).
2. In-session, `journal claim --driver <p>` reads that env var as the
   fallback for `--drive-thread`. The fallback is **gated on `--driver`**
   so it only fires inside a real drive (where the per-persona worklog
   replaces the transcript); a plain turn that claims without `--driver`
   never suppresses its own transcript. An explicit `--drive-thread`
   still wins (e.g. a non-bridge driver, or an override).

**Registry growth is bounded.** Each `register()` write prunes entries
whose `last_seen_at` is older than `_REGISTRY_TTL_DAYS` (30d) — far
longer than the transcript sources' ingestion window (`max_age_days`,
default 7), so a pruned entry's transcript is itself long past
ingestion. Entries with an unparseable/absent stamp are kept (fail-safe:
never drop a live suppression).

### 5. Roster rollout (prerequisite)

Give every journal-working persona a tiger-memory config + store +
briefing scaffold: **Akagi, Rukawa, Mitsui, Miyagi, Sakuragi, Kogure,
Haruko** (Anzai & Ayako already have them). Independent of the rest;
can run first/in parallel.

## Phasing & dependencies

- **Phase 0 — Roster rollout.** Configs + stores for the 7 missing
  personas. Independent; do first or in parallel. **Done (2026-06-08):**
  all 9 Shohoku personas now carry a `tiger-memory.config.yaml`, so every
  persona's worklog slices have a store to land in. (Without it, a
  persona has nowhere for its slices to go — the engine writes the
  worklog regardless; only ingestion is gated on the per-persona store
  existing.)
- **Phase 1 — Write path.** Worklog format; `claim`/`release` thin
  driver entries; `step-done` gate + graph-walk routing through it;
  `kind=task` release gate; compile worklog normalization. **Done:**
  `5782606` (1a worklog module), `60e3300` (1b claim/release gate),
  `4b0c268` (step-done graph-walk gate), `31c7cd3` (1d compile-round
  normalization).
- **Phase 2 — Ingestion path.** `JournalWorklogAdapter`; config schema +
  `_build_adapters` branch; per-(task,persona) grouping + uuid5.
  **Done:** `f1dae05`.
- **Phase 3 — Double-count suppression.** Drive-session registry at
  `claim`; `claude_transcript` skip. **Done:** `8a44951` (3a registry
  at claim), `9b0f98a` (3b claude_transcript skip). **Hardened (3c):**
  harness-enforced `thread_ts` transport — the bridge sets
  `TIGERHARNESS_SLACK_THREAD_TS` per turn and `claim` reads it as a
  `--drive-thread` fallback (gated on `--driver`), so suppression no
  longer depends on the agent passing a flag; plus a 30-day TTL prune in
  `register()` to bound registry growth. **Deployed & live-verified
  (2026-06-08):** bridge restarted onto merged `main` (PR #43); a real
  turn was confirmed to carry `TIGERHARNESS_SLACK_THREAD_TS` in its
  subprocess env. Organic suppression (worklog → per-persona store,
  driver's fat transcript skipped) exercises on the next real drive.
- **Phase 4 — Protocol docs.** `operating_template.py` (so scaffolded
  journals teach the gates), `drive-journal` SKILL.md,
  `subscription-backend.md`, `tiger-memory*.md`. **Done:** `6a4350c`
  (4a active protocol: OPERATING.md + SKILL.md ×2 + tests), 4b
  (reference docs + this status flip).

Dependency order: 1 → 2 → 3. Phase 0 and Phase 4 run alongside.
100% line+branch coverage floor held throughout.

### Sweep-staleness verification (resolved)

§3 flagged: "the team-sweep's per-persona due/stale detection must
count worklog activity, or a worklog-only specialist is never swept."
Verified against `tiger_memory/sweep.py`: **no code change is needed.**
The gating layer is **not** activity-gated — `enumerate_persona_configs`
→ `plan_team_sweep` selects every roster persona that has a store
(capped per wake), and the "is there new work?" decision happens later
in `tiger-memory plan` via the source adapters + rebuild state. So a
worklog-only persona is enumerated like any other, and its worklog
surfaces at `plan` time through the `journal_worklog` source. The only
real requirements are Phase 0 (the persona has a store) and the
`journal_worklog` source in its config (Phase 2). Documented in
`tiger-memory-sweep-protocol.md` ("Worklog-only personas").

## Decisions (locked 2026-06-08)

1. **Worklog format:** per-turn markdown files (one file per turn).
2. **Summary granularity:** per-(task, persona).
3. **Driver attribution:** `--driver <name>` passed by the session
   (simple; no coupling to the registry).
4. **`kind=task` assigned persona:** the task's work is filed under the
   task's **assigned persona** regardless of who drove it (the driver
   need not formally adopt it). The `release` gate, and `step-done`
   without `--persona`, stamp from `status.json`'s assigned-persona
   field.

## Known limitations (v1)

- **Mixed drive sessions:** if a human chats about something unrelated
  *during* a drive, that chatter is skipped (the whole drive transcript
  is skipped). Dedicated drive sessions are the norm — accepted for v1.
- **Note quality not enforced:** code guarantees existence + correct
  attribution, not richness.
- **Done note × compaction:** a task's done note is written **once, at
  `done`**, and is the assigned persona's main ingested memory of the
  task (`progress.md` is never ingested). A long task may auto-compact,
  more than once, before that note is written, so the driver must build
  it from the **durable
  record** (`progress.md` + `artifacts/`), not from possibly-compacted
  in-context memory. (A `step-done` note is unaffected: it is written the
  moment its step ends.) The canonical `OPERATING.md` and the
  `drive-journal` skill carry this instruction.

## Testing

- Unit: worklog write/parse; `step-done` attribution (`--persona`,
  aliases, off-roster refusal) + refusal on empty output; the `release`
  done gate; `JournalWorklogAdapter` discovery/attribution/grouping;
  registry skip in `claude_transcript`.
