# journal

## At a glance
- **What:** the journal backend's concepts + task lifecycle — `kind=task`
  (one assigned persona), scheduled → driven → done on the subscription
  rail.
- **When you need it:** the big picture and the task lifecycle, and what
  a drive records for each persona ([The worklog](#the-worklog)). For
  rails/billing + `status.json` see [subscription-backend.md](subscription-backend.md);
  for crash/idle resume see [journal-instant-resume.md](journal-instant-resume.md);
  for an old journal's `kind=workflow` tasks see
  [Retired workflow tasks](#retired-workflow-tasks).
- **Must-not-miss:** any session may drive, a phone (Remote Control) one included.
  The one guard is billing: `journal due`, and `claim` inside the drive
  timer's unit, refuse when a session would bill the API
  ([drive-timer.md](drive-timer.md#billing-guard)). Never hand-write
  `worklog/`: the gates stamp each note with its persona.

File-based, human-driven subscription backend.

> **Status:** Phase 1 (single-persona tasks, `kind=task`, PR #25 /
> `7d6b9f8`) is the journal today. Phases 1.5-3 added multi-persona
> workflow tasks (`kind=workflow`, compiled in-session from a team
> playbook, then walked step by step); [ADR
> 0014](adr/0014-slim-harness-for-a-strong-model.md) removed them. An
> old journal's workflow tasks still load; see
> [Retired workflow tasks](#retired-workflow-tasks). 100% line + branch
> coverage across the journal package.

## What it does

Runs agent work through an **interactive** agent session (Claude Code
or Codex, per the driver persona's vendor) so the
work counts against a monthly subscription instead of token-billed
API usage. Durable state lives on disk in a `journal/` folder; a
skill, started by a person or the drive timer, works one task per
session.

See [`subscription-backend.md`](subscription-backend.md) for the full
design (push-vs-pull rationale, the claim lease, one task per drive,
OPERATING.md protocol).

## Architecture

```
You: write a PRD
    |
    v
Scaffolder (CLI `tigerharness journal new` or `journal-new` skill)
    |-- creates journal/active/<task-id>/ from the PRD
    v
journal/ (passive file-based state machine)         <-- source of truth
    ^
    |
    v
Driver (`drive-journal` skill, interactive session)
  1. Lazy sweep of active/ (no AI, no cron, no daemon)
       - archive done/ tasks
       - classify in_progress as idle/busy/crashed via the `session_ref` attach signal and whether the claiming process (`owner`) still runs; see docs/journal-instant-resume.md
       - summarise actionable counts in-session
       - cheap no-op fast path: if all in_progress are busy and nothing is idle/crashed/pending, stop immediately (a frequent loop is meant to no-op here)
  2. Pick ONE actionable task (finish-before-start: resumable in_progress first; a busy task defers a pending one) and work it until done / blocked / needs input
       - reads OPERATING.md; claims via `journal claim` (in a drive: `--driver <persona>`), which records this session's process as the owner
       - appends progress.md as it goes
       - updates status.json through claim / release (state, owner, sessions, next_action)
       - context pressure is not a stop reason: the agent compacts on its own; afterwards re-read status.json and progress.md
  3. End the drive: one task per drive; the next drive (drive timer, /loop, a person) picks the next task
```

## Folder layout

```
<journal>/
  OPERATING.md                # vendor-neutral protocol (installed by scaffolder)
  active/
    <task-id>/
      task.md                 # the PRD verbatim
      status.json             # the state machine (single source of truth)
      progress.md             # append-only log, human + AI readable
      worklog/                # persona-stamped work notes (written only by the gates)
      artifacts/              # whatever the task produces
  done/
    <task-id>/                # finished tasks moved here by the next drive-journal sweep
                              # (or straight away by `journal abort`)
  needs_input/
    <task-id>/                # tasks PARKED on an Operator question (questions.md);
                              # out of the actionable queue until `journal answer <id>`
                              # moves them back to active/. See journal-operator-questions.md
```

Task-id format: `<YYYYMMDD>-<HHmmSS>-<slug>-<uuid8>`.

- `YYYYMMDD-HHmmSS` — UTC date and time at creation (one clock
  reading). Same-day ids therefore sort in their creation order
  under a plain lexicographic sort — scheduling several tasks in one
  day preserves their scheduled sequence.
- Legacy ids minted before the time component
  (`<YYYYMMDD>-<slug>-<uuid8>`) stay fully valid: nothing parses the
  timestamp back out of an id, so old and new folders coexist in one
  journal with no migration. Relative order between a same-day legacy
  id and a new-format id is plain lexicographic (a digit sorts before
  a letter) — documented as-is, no machine distinguishability is
  claimed.
- `slug` — `slugify(--title or first H1 of PRD, max=40)` (ASCII
  lowercase, hyphen-separated; falls back to `"task"` if the source
  has no usable chars)
- `uuid8` — 8 hex chars from `secrets.token_hex(4)`
  (collision-rare; the scaffolder regenerates once on hit, then
  hard-errors)

## Configuration

| Env var | Default | Purpose |
|---|---|---|
| `TIGERHARNESS_JOURNAL_DIR` | resolver (below) | Override the journal root. |

There is no crash timeout: an attached task is busy while the process
that claimed it runs and crashed once it is gone
([journal-instant-resume.md](journal-instant-resume.md)).
`TIGERHARNESS_JOURNAL_STUCK_TIMEOUT` and `sweep`/`claim
--stuck-timeout` went with the heartbeat in ADR 0014.

Journal root resolution priority:

1. `TIGERHARNESS_JOURNAL_DIR` (env override)
2. `<cwd>/journal/` if cwd has `configs/personas.yaml`
   (the convention scaffolded by `tigerharness init`)
3. `$XDG_STATE_HOME/tigerharness-journal`
4. `~/.local/state/tigerharness-journal`

**Scheduling never falls back silently.** The XDG fallback (3/4) is
for *inspection* of a personal journal — but `journal new` REFUSES to
run from a non-team cwd without an
explicit `--journal-dir` / `$TIGERHARNESS_JOURNAL_DIR` (exit 2, the
error names the cwd and the fix). A team-scheduled task can only land
in that team's own `journal/`; this is what prevents the
misplaced-task class (a task scheduled from the wrong directory
silently landing in the per-user state dir). Every scaffolded task
also records a `journal_root` provenance field (see status.json
schema); `journal sweep` flags any task whose recorded root doesn't
match where it sits as **MISPLACED**, and reports pre-provenance
tasks as placement-unknown rather than guessing.

**Migrating a misplaced task.** If a task did land in the wrong
journal (e.g. scheduled before this guard existed), move it while it
is detached (no live session): stop any drive, then
`mv <wrong-journal>/active/<task-id> <team-journal>/active/`. The next
`journal sweep` from the team root picks it up normally. Worked
example: a task scaffolded into `~/.local/state/tigerharness-journal/`
on 2026-06-12 was relocated this way into the team journal mid-drive
with no state edited.

**Scheduling from Slack.** A Slack session queues a big ask with the same
`journal new --kind task` a terminal uses (the journal-new skill's "Stay
lean" section). The deferred inbox (`journal defer` / `journal
materialize`) and recurring schedules (`journal schedule`) were removed by
[ADR 0014](adr/0014-slim-harness-for-a-strong-model.md). A team upgrading
from 0.6.x should drain `journal/deferred/` first (materialize each entry
with 0.6.x, or re-queue it by hand with `journal new`); nothing reads that
folder or `journal/schedule/` any more.

**Scheduling starts nothing.** `journal new` and `answer` only write
the queue. To have queued work driven while nobody
is at the keyboard, install the [drive timer](drive-timer.md): its
`journal due` check finds the work on its next run. (The self-starting
daemon of [ADR 0010](adr/0010-self-driving-journal.md) was removed by
[ADR 0014](adr/0014-slim-harness-for-a-strong-model.md).)

## Team-level defaults (`configs/personas.yaml`)

A team's `personas.yaml` carries two optional knobs that make the
scaffolder less typey:

- **`default_persona: <name>`** -- used by
  `journal new --kind task` when `--persona` is omitted. The first
  persona that `tigerharness init` adds becomes the default
  automatically; edit later as the team grows. A `default_persona:`
  that names a persona missing from disk is rejected at
  `journal new` time with a clear error pointing at the yaml.
- **Persona `aliases:` per entry** -- a list of alternate names
  (case- and separator-insensitive) that resolve to the canonical
  persona. Matches the personas registry's alias rules. Examples on a team:

  ```yaml
  default_persona: Ayako
  personas:
    - name: Kogure
      aliases: [Mumu, Kogure-senpai, 木暮]
  ```

  Then `default_persona: Mumu` would resolve to Kogure, and
  `journal step-done --persona Mumu` files its note under Kogure.

  Conflict policy: canonical names always win over alias entries
  (regardless of file order); among colliding aliases, last-defined
  wins.

## Usage

```bash
# Scaffold a new task from a PRD (kind=task -- single persona).
# --persona is optional when the team's personas.yaml declares
# `default_persona:` (see "Team-level defaults" above).
# --max-sessions caps the claims: a drive works one task until it is
# done, blocked or needs input, and a task still unfinished after that
# many drives is moved to blocked. Default 5.
tigerharness journal new \
    --prd brief.md \
    --persona Mitsui \
    --max-sessions 8

# Quick read-only inspect (no archives, no flags).
tigerharness journal list           # table format, with a KIND column
tigerharness journal list --format json
tigerharness journal status <task-id>

# The lazy sweep -- side-effecting: archives `done` tasks, classifies
# the rest, prints a summary. The `drive-journal` skill calls this as
# its first action, but you can also run it ad-hoc.
tigerharness journal sweep
tigerharness journal sweep --format json

# Read-only "would a drive claim a task now?" check, the drive timer's
# gate: exit 0 work is due, 10 nothing is, 255 something needs a person:
# the journal or a task entry is unreadable or invalid, a session here
# would bill the API, or pending work waits behind a busy task unwritten
# for six hours (docs/drive-timer.md).
tigerharness journal due
tigerharness journal due --format json

# --driver names the persona this drive runs as (resolved through the
# roster and its aliases; an unknown name is refused): claim writes its
# "I drove this" worklog trace and release's done gate files the work
# note. Any session takes any task, whatever vendor the owner persona
# runs on. claim holds the task's lock while it reads, checks and writes,
# and records this session's process and session id as the owner; it
# refuses a task another live (or uncheckable) session holds, succeeds
# without change on one this session already holds, blocks one at its
# max_sessions cap, and refuses outright when this session cannot be
# identified (no readable /proc).
tigerharness journal claim <task-id> --driver Ayako
# Inside the drive timer's unit (TIGERHARNESS_DRIVE_UNIT set), claim also
# refuses with exit 2, changing nothing, when a session would bill the API.

# Record one finished step of a claimed (in_progress) task: the note at
# --output becomes a worklog entry filed under the assigned persona, or
# under --persona when another persona did the step, such as an
# independent review (a roster name or alias; anything else is refused).
# Appends one progress.md line and refreshes updated_at (so a task in
# active work never trips due's six-hour stale alert); no state change,
# no hand-off.
# --driver is accepted and ignored. A note is never overwritten: a number
# a parallel step-done took moves this one to the next.
tigerharness journal step-done --task <id> --step review \
    --output note.md --persona Akagi --verdict pass

# Close a task without finishing it, any kind, from active/ or
# needs_input/: state done, session_ref and owner cleared, a postmortem
# next_action, and the whole folder moved to done/. Refuses a task
# that is already done, and one another live session holds (release
# it first).
tigerharness journal abort <task-id> --reason "superseded"
```

The driver is **skill-only by design**: there is no
`tigerharness journal drive` CLI. A drive is an agent session running the
`drive-journal` skill, either one you start or the
[drive timer](drive-timer.md)'s `claude -p`.

## The worklog

Each task keeps a record of who did what in `worklog/`, one markdown
note per piece of work, filed under the persona who did it. The note
records the work in the journal; what a persona should remember across
tasks goes in its own notebook (`.claude/agent-memory/<Name>/`,
[native-personas.md](native-personas.md)), which the drive saves to
itself.

**The note is the ticket to advance.** A persona's work ends by handing
its note to the journal command that moves the work forward. That
command writes the note, stamping the persona itself (from
`status.json`'s assigned persona, or the roster persona `step-done
--persona` names), and only then records the work. No note, or an empty
one: the command refuses and nothing changes. Code guarantees that a
note exists and is filed under the right persona; it cannot make the
note well written.

The commands that write one:

- **`claim --driver <P>`**: a thin "I drove this" note under the driver,
  written once per real claim (a new task, a resume or a rescue of a
  crashed one). A drive that finds nothing to claim leaves nothing.
  Without `--driver` the claim writes no note. Best-effort: a disk error
  warns and the claim stands.
- **`release --driver <P> --state done --output <note>`**: the assigned
  persona's note for the whole task. With `--driver`, marking a
  `kind=task` done needs a non-empty `--output`, and a refusal happens
  before any state change, so the task stays resumable.
- **`step-done --task <id> --step <name> --output <note> [--persona <P>]
  [--verdict pass|fail|n/a]`**: one finished step of a claimed task,
  filed under the assigned persona or under `--persona` when another
  persona did it (an independent review, say). It appends one line to
  `progress.md` and changes no state.

`--driver` and `--persona` resolve through the roster and its aliases
([Team-level defaults](#team-level-defaults-configspersonasyaml)), so a
note carries the canonical name: a name off the roster is refused (exit
2), and when the roster cannot be read (PyYAML missing, a malformed
`personas.yaml`) the name is taken as given, with a warning. A task's
work is filed under its **assigned persona** whoever drove it.

**Write the done note from the record.** The done note is written once,
at the end, and a long task may have compacted its context more than
once by then. Build the note from `progress.md`, `artifacts/` and the
worklog, not from what the session still remembers. (A `step-done` note
is written the moment its step ends.) `OPERATING.md` and the
`drive-journal` skill say the same.

**Format.** One file per note, kept when the task moves to `done/`:

```
active/<task-id>/worklog/NNNN-<persona>-<step>.md
```

```yaml
---
task_id: <id>
kind: task               # "workflow" on entries an older version wrote
persona: Rukawa          # stamped by code
role: driver             # the driver's note only
step: <"drive" | "task-work" | the step-done --step name>
objective: <one line>
verdict: pass            # step-done only, optional: pass | fail | n/a
reason: new              # the driver's note only: new | resume | rescue
started_at: ...          # or ended_at
---
<what was done, decided, produced>
```

The frontmatter is one `key: <JSON value>` line per field, a subset of
YAML that the standard library's `json` reads, so the journal needs no
PyYAML. `NNNN` is the next free number. A note is never overwritten: a
writer that finds its name taken moves on to the next number.

Before 1.0 tiger-memory read these notes into each persona's memory
store, and `claim --drive-thread` recorded the drive's Slack thread in
`journal/.drive-sessions.json` so the drive's transcript was not read
twice. Both went with tiger-memory in
[ADR 0014](adr/0014-slim-harness-for-a-strong-model.md);
`init --refresh` names a leftover registry.

## status.json schema

See the field-by-field table and state-transition rules in
[`subscription-backend.md` — "status.json — the heart"](subscription-backend.md).
One more field is documented here:

| Field | Type | When | Meaning |
|---|---|---|---|
| `journal_root` | str \| absent | every task | Provenance: the journal root the task was scaffolded into, stamped at every scheduling write point. The sweep flags a task whose recorded root != where it sits as MISPLACED; tasks predating the field (absent) are reported placement-unknown, never guessed. |

## Retired workflow tasks

`kind=workflow` (multi-persona work compiled in-session from a team
playbook into a step graph, then walked step by step) was removed by
[ADR 0014](adr/0014-slim-harness-for-a-strong-model.md). Its verbs went
with it (`compile-context`, `compile-prompts`, `validate-graph`,
`land-compile`, `compile-fail`, `compile-retry`, `append-steps`,
`validate-personas`), and `journal new --kind` now accepts only `task`.
Nothing reads a team's `workflow/<playbook>.md` files or
`configs/workflow.yaml` any more; a team may keep them, but they are
inert. For work that needs another persona, assign the task to its
owner and record the other persona's part with `step-done --persona`.

A journal written by an older tigerharness keeps working:

- A `status.json` with `kind: "workflow"` still loads. Keys this version
  no longer uses (`compile_pending`, `compile_phase`, `playbook_name`,
  and the schedule stamps `schedule_def` / `schedule_due`) are accepted
  on read and dropped the next time the status is rewritten.
- An unfinished workflow task is **retired**. `journal sweep` lists it in
  its own "Retired" section (the `"retired"` key in `--format json`); it
  is never actionable and never counts as busy, so `journal due` and the
  drive-journal pick order ignore it. `journal list` shows it, with a
  note under the table.
- `journal claim`, `step-done`, `release` and `answer` refuse it (exit
  1), so this version never rewrites it: a rewrite drops the compile
  keys that 0.6.2 needs to load it. To finish one, drive it with
  tigerharness 0.6.2, the last release that runs `kind=workflow`
  (`pip install 'tigerharness==0.6.2'`). To close it unfinished, run
  `journal abort <id>`.
- Done workflow tasks in `done/`, and their worklog entries (frontmatter
  `kind: "workflow"`), still read.

## Skills

Shipped from `src/tigerharness/_bundled_skills/` and installed into a
team's `.claude/skills/` by `tigerharness init` (with `.agents/skills`
symlinked to the same folder so Codex discovers them too).

- `journal-new/` — scaffolder skill (CLI form is the primary; the skill
  is a thin wrapper).
- `drive-journal/` — driver skill (skill-only, no CLI form).

The driver skill points the interactive session at the on-disk
`OPERATING.md` for the canonical protocol.

The `workflow-append-steps` skill was retired with the workflow
compiler. `tigerharness init --refresh` deletes a team's copy only if it
matches a version tigerharness shipped; a hand-edited copy is left in
place, and `init` says so.

## OPERATING.md

The vendor-neutral contract, about 8 KB: task states, the six steps of
a drive, the commands that change a task, the review rule (one
independent reviewer by default; three for releases, migrations, and
anything touching memory, auth or money), parking questions, the notify
rule and the billing refusal. Lives at `<journal>/OPERATING.md` and is
installed by the scaffolder on first use. The shipped template is in
[`src/tigerharness/journal/operating_template.py`](../src/tigerharness/journal/operating_template.py).
`journal new` and `tigerharness init --refresh` replace it only while it
is byte-identical to a version tigerharness shipped; once you have
edited it, it is yours, and `init --refresh` says so.

## Non-goals

- **Parallelism.** A drive works one task. Concurrent drivers are not a
  goal, but they are safe: the `session_ref` attach token plus the
  claiming process (`owner`) act as the lease, and a per-task lock makes
  `claim` a real compare-and-set; see [`subscription-backend.md` — "How
  serial execution is enforced"](subscription-backend.md).
- **Replacing the api backend.** The legacy api-backed runners were
  removed outright ([ADR 0003](adr/0003-remove-legacy-runners.md)); the
  journal is the only rail, and the planned per-task config switch never
  shipped.
- **Automating the interactive app.** No keystroke automation. The
  human trigger is the design.

## Related

- [`subscription-backend.md`](subscription-backend.md) — the Phase 1
  design.
