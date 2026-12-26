# subscription backend

## At a glance
- **What:** the model behind `journal`: work runs in agent sessions that
  bill a monthly subscription, with durable state in files; plus the
  `status.json` contract and the `OPERATING.md` protocol.
- **When you need it:** the billing rule for unattended drives, what each
  `status.json` field means, or how a task moves between states.
- **Must-not-miss:** any session may schedule and drive journal tasks, a
  phone (Remote Control) one included. The one guard is billing: `journal
  due` (the drive timer's gate), and `journal claim` inside the timer's
  unit, refuse when a session would bill the API
  ([drive-timer.md](drive-timer.md#billing-guard)).

## Details

The journal is a passive, file-based state machine plus a written
protocol. Agent sessions (Claude Code, or Codex for a persona on that
vendor) pull work from it, so the work counts against a monthly
subscription instead of per-token API billing. A session in the app, a
phone session over Remote Control, and `claude -p` signed in with the
claude.ai login all bill the subscription; a session that authenticates
with an API key does not, which is the one thing the billing guard checks.

Durable state lives on disk, not in a vendor's session, so work can be
driven in bursts and picked up by any later session: yours, a phone
session, or the [drive timer](drive-timer.md)'s.

## What it does

1. You write a PRD (a brief) describing the task.
2. `tigerharness journal new` (or the `journal-new` skill) **scaffolds** a
   task folder from it.
3. A session runs the **driver** skill, `drive-journal`. It starts with a
   **lazy sweep** of `active/`: archive finished tasks, classify each
   `in_progress` task as **idle** (detached, resumable now), **busy**
   (attached, and the process that claimed it still runs) or **crashed**
   (attached, and that process is gone), and summarize. If every
   `in_progress` task is busy and nothing is idle, crashed or pending, the
   drive stops right there. Otherwise it picks **one** task (a resumable
   `in_progress` one first; else, if the busy tasks fill the team's setting,
   `journal parallel`, default 1, it stops rather than start a pending
   one; else the oldest pending; in each, a task the Operator marked
   important first), claims it, and
   works it until it is done, blocked or needs the Operator. Then the drive
   **ends**; the next drive (the timer's next run, a `/loop`, or a person)
   picks the next task. Context pressure is not a stop reason: the agent
   compacts on its own, and the driver re-reads `status.json` and
   `progress.md` afterwards.
4. An unfinished task resumes later from disk. A clean stop **detaches**
   (clears `session_ref`), so the task is idle and the next drive resumes
   it at once; a **crashed** task (its process exited without releasing)
   is rescued the same way.

Every task is `kind=task`: one assigned persona working a PRD freely,
with no step graph. An older journal's `kind=workflow` tasks are listed
as retired ([journal.md](journal.md#retired-workflow-tasks)).

### What goes in `task.md`

`task.md` is a free-form markdown brief. It should answer:

- **Goal**: what "done" looks like, in a paragraph.
- **Acceptance criteria**: checks the driver can use to recognise
  completion ("the suite is green at 100% coverage", "a memo at
  `artifacts/findings.md` with sections X, Y, Z").
- **Constraints**: hard boundaries ("stay inside
  `src/tigerharness/journal/`").

Put attachments and references in `artifacts/` and link them from
`task.md`.

## Architecture

```
You: write a PRD
    |
    v
Scaffolder (CLI `journal new` / skill)
    |-- creates journal/active/<task-id>/ from the PRD
    v
journal/ (passive file-based state machine)        <-- source of truth
    ^
    |
    v
Driver (a session running the `drive-journal` skill:
        yours, a phone session, or the drive timer's `claude -p`)
  1. Lazy sweep of active/ (plain Python, no model call)
       - archive done/ tasks
       - flag crashed in_progress tasks (claiming process gone)
       - summarize what's actionable
  2. Pick ONE actionable task, run it to done / blocked / needs input
       - reads OPERATING.md
       - appends progress.md as it goes
       - updates status.json via claim / release (state, owner,
         sessions, next_action)
  3. End the drive
```

The driver is the only piece that spends the subscription. The sweep is
bookkeeping inside the driver's own session; the drive timer adds only a
read-only `journal due` check in front of it.

## Folder layout

```
<team>/journal/
    OPERATING.md              # the protocol (vendor-neutral)
    active/
        <task-id>/
            task.md           # your PRD, verbatim
            status.json       # the state machine (single source of truth)
            progress.md       # append-only log, human + AI readable
            worklog/          # persona-stamped notes, written only by the gates
            artifacts/        # whatever the task produces or references
    needs_input/
        <task-id>/            # parked on an Operator question
    done/
        <task-id>/            # archived by the next sweep, or by `journal abort`
```

`<task-id>` is `<YYYYMMDD>-<HHmmSS>-<short-slug>-<8-char-uuid>`, e.g.
`20260602-143052-subscription-backend-7f2a9c14`, in UTC, so same-day ids
sort in creation order. Date-only ids (`<YYYYMMDD>-<slug>-<uuid8>`) from
older journals stay valid; ids are never parsed, only sorted.

The `active/` / `done/` split keeps a drive's reading bounded: the driver
reads only `active/`. `needs_input/` holds tasks **parked** on an Operator
question, out of the queue until answered
([journal-operator-questions.md](journal-operator-questions.md)).

`journal/` is runtime state, not source: the team's `.gitignore` excludes
it with a root-anchored `/journal/`. `OPERATING.md` is ignored with it; to
track it, replace that line with:

    /journal/*
    !/journal/OPERATING.md

`init --refresh` reads `/journal/*` (or `/journal/**`) as covering
`/journal/` and does not add that line back: git never looks inside a
folder ignored whole, so it would undo the `!` line. Any other spelling
gets `/journal/` added after it. The price: since git now looks inside
`journal/`, a `.gitignore` written there overrides these lines, and any
drive can write one; with a `!*` in it, `git add -A` would take the
journal's state. Nothing secret lives there, but add files by name.

Nothing depends on `OPERATING.md` being in git (the scaffolder rewrites
it from the package, below), so this only keeps its edit history.

## status.json — the heart

```json
{
  "id": "20260602-143052-subscription-backend-7f2a9c14",
  "title": "Add the subscription backend",
  "kind": "task",
  "state": "in_progress",
  "persona": "Mitsui",
  "sessions": 2,
  "max_sessions": 5,
  "created_at": "2026-06-02T08:00:00Z",
  "updated_at": "2026-06-02T09:15:00Z",
  "next_action": "Resume step 2; last blocker was the missing schema",
  "session_ref": "3f9a1c0be2d47a65",
  "owner": {"pid": 48210, "starttime": 9182734,
            "boot_id": "8b705ca9-542b-4cbc-ba93-b1e38dcd327c",
            "pidns": "pid:[4026531836]", "uid": 1000,
            "session_id": "d919fbe6-38ff-42fd-8e69-85a3ad930b12"},
  "autonomy": "ask",
  "journal_root": "/home/me/teams/tigers/journal"
}
```

| Field | Type | Set by | Purpose |
|---|---|---|---|
| `id` | string | scaffolder | `<YYYYMMDD>-<HHmmSS>-<slug>-<uuid8>` (UTC). `slug` = ASCII-lowercase-hyphen slugified `--slug`, else `--title`, else the PRD's first H1, max 40 chars. `uuid8` = 8 hex chars from `secrets.token_hex(4)`; on a collision the scaffolder regenerates once, then fails. No `/`, no `..`, no leading dot. |
| `title` | string, required | scaffolder | Human label: `--title`, else the PRD's first H1, else `"task"`. |
| `kind` | `"task"`; `"workflow"` still loads | scaffolder | Every new task is `task`. `workflow` marks a **retired** task from an older journal: listed apart, never actionable or busy; `claim`, `step-done`, `release`, `answer`, `stop` and `after` refuse it, and only `abort` rewrites it ([journal.md](journal.md#retired-workflow-tasks)). |
| `persona` | string, required for `kind=task` | scaffolder | The persona the task is assigned to; `journal new` refuses one that is not on the team roster. |
| `autonomy` | `ask` (default) / `judgement` | `journal new --autonomy` | What a drive does with a judgment call: park it for the Operator, or decide and log a `Decision:` line. |
| `state` | `pending` / `in_progress` / `paused` / `blocked` / `needs_input` / `done` | the journal CLI | See the transitions below. `needs_input` lives in the `needs_input/` tray. |
| `sessions` / `max_sessions` | int / int (default `5`) | `journal claim` / scaffolder. Two things raise the cap by one: at the cap, `resume`, `answer` and a person's `release` of a blocked, idle or crashed task (never one from inside a drive); and a drive's release with work left in a [usage pause](drive-timer.md#the-usage-line), so that its claim does not count | How many drives have claimed the task, and the cap. A re-claim by the session already holding it does not count. No drive takes a task at the cap, and the drive timer tells the Operator of it: that many drives did not finish it, so a person should look. A claim of it anyway moves it to `blocked`. |
| `created_at` | ISO 8601 UTC | scaffolder | Set once. |
| `updated_at` | ISO 8601 UTC | the journal CLI | When the status last changed (claim, release, step-done, stop, resume, after, answer, abort). The sweep orders resumable tasks by it, oldest first (after the important ones); `journal due` flags pending work waiting behind a busy task this field says has not moved for six hours. |
| `next_action` | string | driver | The hand-off note, so a resuming session does not have to re-derive everything from `progress.md`. |
| `session_ref` | string \| null | `journal claim` / `release` | **Attach token.** Set while a session drives the task; `null` when detached. See [journal-instant-resume.md](journal-instant-resume.md). |
| `owner` | object, absent when none | `journal claim` / `release` | The claiming session's process: `pid`, `starttime` (field 22 of `/proc/<pid>/stat`), `boot_id`, `pidns` and `uid`, plus `session_id` (`$CLAUDE_CODE_SESSION_ID`) when there is one. An attached task is **busy** while that process runs (or while it cannot be checked) and **crashed** once it is gone; an attached task with no `owner` (claimed by 0.6.x) is crashed. Cleared, and left out of the file, with `session_ref`, so a released task still loads in 0.6.2. |
| `stop_asked` | ISO 8601 UTC, absent when none | `journal stop` / `resume` | When the Operator asked for the task to stop, while a session is still on it. That session's release then lands on `paused` instead of idle; with no session left on it, the task counts as paused. Cleared by `resume` and by any release. Left out of the file when there is none: no version from before `journal stop` loads it, nor the state `paused` ([journal.md](journal.md#stopping-a-task)). |
| `journal_root` | string, absent on old tasks | scaffolder | The journal the task was scheduled into; the sweep flags a task sitting anywhere else as misplaced ([journal.md](journal.md#configuration)). |
| `after` | list of task ids, absent when empty | `journal new --after` / `journal after` | The tasks a pending task waits for: it is **waiting**, never picked, until every one is done and was not aborted ([drive-timer.md](drive-timer.md#several-tasks-at-once)). A claim drops it. Left out of the file when empty, so a task without one still loads in 0.6.2, which rejects the key. |

Older journals may also hold `compile_pending`, `compile_phase`,
`playbook_name`, `schedule_def`, `schedule_due` and `early_exit`. They are
accepted on read, so an old `status.json` loads, and dropped the next time
the status is written.

Three fields carry the design: `session_ref` (is a session driving this?),
`owner` (is that session's process still running?) and `next_action`
(where to resume). Together they let a cleanly handed-off task resume at
once and a crashed one be rescued as soon as its process is gone.

> The canonical mechanics (the idle/busy/crashed classification, `claim`
> and `release`, the compare-and-set) live in
> [`journal-instant-resume.md`](journal-instant-resume.md) and the on-disk
> `OPERATING.md`. Where any detail here differs, those two win.

### State transitions

| From | To | Who | Trigger | Side effects |
|---|---|---|---|---|
| (none) | `pending` | scaffolder | `tigerharness journal new --prd ...` | full status.json written |
| `pending` | `in_progress` | driver | the drive picks this task | `journal claim`: `sessions += 1`, `session_ref` and `owner` set, `after` dropped |
| `in_progress` (crashed) | `in_progress` | driver | **rescue**: the claiming process is gone and the drive picks the task | `journal claim` re-sets `session_ref` and `owner`, `sessions += 1`; the driver reads the tail of `progress.md` to see where the last session stopped |
| `in_progress` | `in_progress` | driver | clean stop with work left (`journal release`) | `session_ref` and `owner` cleared (idle), `next_action` rewritten; `sessions` unchanged (a drive's release in a usage pause raises `max_sessions` by one) |
| `in_progress` | `pending` | driver | a teammate's job must be done first: `journal release <id> --after <job-id>`, from the session that holds the task and not at its last try | `after` set, detached, the job's id in `progress.md`; the next claim says where the job's note is. With `stop_asked` set it becomes `paused`, and keeps `after` |
| `pending` / `in_progress` (idle, crashed) | `paused` | Operator | `journal stop <id>` | no drive picks or claims it |
| `in_progress` (busy) | `paused` | driver | `journal stop <id>`, then the session's own release with work left | `stop_asked` set, then cleared; `next_action` rewritten |
| `in_progress` (busy) | `paused` | Operator | `journal stop <id> --now` | the drive's unit is stopped; `session_ref` and `owner` cleared, `next_action` warns that a step was cut off |
| `paused` | `in_progress`, or `pending` if never claimed or with an `after` | Operator | `journal resume <id>` | detached (idle); `max_sessions` raised by one when the task is at its cap |
| `in_progress` / `blocked` | `done` | driver | acceptance criteria met | `next_action` kept unless `--next-action` is given; the next sweep archives it |
| `in_progress` | `blocked` | driver | a real blocker (a person, another team, outside input) | `next_action` names the blocker |
| `pending` / `in_progress` | `blocked` | `journal claim` | a claim at `max_sessions` | `session_ref` and `owner` cleared, `next_action` names the cap; the claim exits 1 |
| `pending` / `in_progress` | `blocked` | `journal claim` | its `questions.md` or `journal/operator/` cannot be read, so whether the Operator answered cannot be told | `session_ref` and `owner` cleared, `next_action` says what to make readable; the claim exits 1 |
| `pending` / `in_progress` | `needs_input` | `journal claim` | its last question has no answer in `journal/operator/` (moved back by hand, a park cut off after its question, or the question changed); checked after the cap | parked again: `session_ref`, `owner` and `after` cleared, the folder moved to `needs_input/`, no try counted; the claim exits 1 |
| `in_progress` / `blocked` | `needs_input` | driver | an Operator decision the driver cannot make; park it instead of waiting | `journal release --state needs_input --question <file>` appends to `questions.md`, detaches, and moves the folder to `needs_input/` ([journal-operator-questions.md](journal-operator-questions.md)) |
| `needs_input` | `in_progress` | Operator | answered in `questions.md` | `journal answer <id> --say '<answer>'` (or `--ok <commit>`, a yes to landing one) records the answer in `journal/operator/<id>.md`, then moves the task back to `active/`, detached (idle), with a `next_action` |
| `blocked`, or `in_progress` (idle, crashed) at its claim cap | `in_progress` | a person | the blocker is cleared, or the task is worth one more try | `journal release <id> --next-action "<the resolution>"`. One at its claim cap gets one more claim |
| any but `done` | `done` | a person | `journal abort <id> [--reason TEXT]` | `session_ref` and `owner` cleared, a postmortem `next_action`, the folder moved to `done/`. Refuses a done task, an id already in `done/`, and a task another live session holds (`--now` ends its drive first) |

`journal release` refuses a task nobody could be letting go of: a
`paused` one, and a `pending` one, which no session holds and which
may still be waiting for others (`--state done`, for work done by hand, it
takes). It refuses a `needs_input` one too, but to park it again.

A command that is killed between its write and its move leaves the task's
folder where it was. The next sweep puts a `done` one away; `journal answer`
brings back one that was being parked or answered.

There is no `failed` state: giving up is `journal abort`, which marks the
task `done` with the reason in `next_action`.

Every write to `status.json` is atomic (a temp file, then a rename), and
every command that changes a task holds that task's lock
(`journal/.locks/<id>.lock`, `flock`) across its read, checks and write.
So `claim` is a real compare-and-set: of two drivers racing for a task,
one wins and the other finds it busy.

### Why one drive runs one task

One `drive-journal` run claims **one** task and works it until it is
done, blocked, parked on a question, or the person ends the session. Then
the drive ends instead of sweeping for more. Each task gets a fresh
context, and a drive's cost and blast radius stay one task wide.

**Context pressure is not a stop reason.** The agent compacts when the
context fills; afterwards the driver re-reads the task's `status.json`
and the tail of `progress.md` rather than trusting the summary. Long
productive sessions suit a subscription better than many short ones, so
the protocol never splits a task into stop-and-yield increments.

`sessions` counts claims, one per drive, not steps of work.

## The worklog

One session can work as several personas in turn, so its transcript
cannot say who did what. The journal records that in `worklog/` instead:
one note per piece of work, stamped with its persona by code. The note is
the ticket to advance: the gate that moves the work forward refuses
without one.

- `journal claim --driver <P>` writes a thin "I drove this" note.
- `journal release --driver <P> --state done --output <note>` files the
  assigned persona's note for the whole task.
- `journal step-done --task ... --step ... --output <note> [--persona <P>]
  [--verdict pass|fail|n/a]` files one finished step's note (another
  persona's independent review, say) and appends one `progress.md` line;
  it changes no state.

Code guarantees a note exists and is filed under the right persona; it
cannot make it well written. Because the done note is written once, at
the end, after any compactions, build it from the durable record
(`progress.md`, `artifacts/`, the worklog), not from memory. The format
and the rules are in [journal.md](journal.md#the-worklog).

## OPERATING.md — the protocol

`OPERATING.md` (rendered from `journal/operating_template.py`, under
10 KB) is the contract any file-reading agent follows to drive the
journal; the `drive-journal` skill is its checklist, and the file wins
where they differ. It gives reasons rather than capitalised rules and
covers:

- **Where state lives**: `active/`, `needs_input/`, `done/`, and what a
  task folder holds.
- **Task states**: `pending`, `in_progress` (idle, busy or crashed by its
  `owner`; [journal-instant-resume.md](journal-instant-resume.md)),
  `blocked`, `paused`, `needs_input`, `done`; the `max_sessions` cap; retired
  `kind=workflow` tasks.
- **A drive**, six steps, one task: sweep; pick (the task its prompt
  names, when the drive timer started it; else idle or crashed first,
  else stop if the busy tasks fill the team's setting, else the oldest
  pending task that is not waiting, the order `journal due` mirrors); claim with `--driver`; read and adopt the
  task's persona; work until done, blocked or an Operator question (a
  compaction is not a stop); release, notify, end.
- **Commands that change a task**: `release` (with the done-note gate),
  `step-done`, `stop`, `resume`, `answer`, `abort`.
- **Review**: one independent reviewer by default (a helper session given
  the code, or `tigerharness ask codex`, see [ask.md](ask.md)); three for
  releases, migrations, and anything touching memory, auth or money.
  Reviews are recorded with `step-done --step review`.
- **Questions for the Operator**: decide by default (`autonomy:
  judgement`), park the rest with `release --state needs_input`, never
  wait in the session.
- **Notify**: an unattended drive says how it ended through the
  `slack-notify` skill: in a DM when the task needs the Operator or they
  would want to hear of it, else in the team's log channel.
  Slack is send-only, so answers come back through `needs_input/` and
  `journal answer`.
- **Billing**: inside the drive timer, `claim` refuses (exit 2) when the
  session would bill the API.

## Skills and CLI

| Surface | CLI | Skill | What it does |
|---|---|---|---|
| Scaffold | `tigerharness journal new --prd <file> [--title ...] [--persona ...]` | `journal-new` | Create `active/<task-id>/` with `task.md`, a `pending` `status.json`, a `progress.md` with only a heading, and `artifacts/`. |
| Drive | none: a drive is an agent session | `drive-journal` | Sweep, then work one task through the six steps above. The [drive timer](drive-timer.md) runs it with `claude -p`. |
| Inspect | `tigerharness journal list` / `status` / `due` / `operator-ok` | none | Print the queue (`active/`, and the parked tasks in `needs_input/`), the `status.json` of a task in `active/`, whether a drive would claim now, or the Operator's landing OKs for a commit. Read-only; the sweep that archives and flags runs inside a drive. |

### Unattended drives and the billing guard

The drive timer rests on one fact: **`claude -p`, signed in with the
normal claude.ai login, bills the subscription, not the API.** So any
session may drive, and one guard remains for the unattended case.

`journal due` exits 255 when there is work but a session would bill the
API, and `journal claim` refuses with exit 2 inside the drive timer's
unit for the same reason. Both ask `claude auth status` for the claude.ai
login, then look for anything that overrides it: an API key, a profile or
a cloud-provider switch in the environment and in every Claude Code
settings file a session there loads (managed, project up to the git root,
user), and a Console key in `~/.claude.json`. A refused claim leaves
`journal/.billing-refused`, which keeps `due` refusing (and the Operator
told) for a day or until deleted; see
[drive-timer.md](drive-timer.md#billing-guard). If `claude -p` ever moves
to API billing, stop or remove the timer.

### Adopting protocol updates on an existing team

The skills and `OPERATING.md` reach existing teams **hash-gated**, so an
upgrade never clobbers local edits:

- `tigerharness init --refresh` installs missing bundled skills,
  refreshes any still byte-identical to a shipped version, and leaves
  edited ones alone. It also tops up `.gitignore`, append-only.
- `OPERATING.md` refreshes on the same `init --refresh` and on the next
  `tigerharness journal new`: a file matching a shipped version is
  rewritten to the current one; an edited one is left alone (and
  `init --refresh` names it).
- `AGENTS.md` is the team's file and is never rewritten whole. A passage
  a release changed is replaced only where the team's file still holds
  the shipped text exactly; a reworded one is named for a person to
  update.

## The lazy sweep

Every drive begins with a sweep over `active/*/status.json` before any
task work. It calls no model. It:

- moves `done` tasks to `done/`, keeping `active/` lean;
- classifies every `in_progress` task by `session_ref` and the `owner`
  process:
  - **idle** (`session_ref` cleared): resumable now;
  - **busy** (attached, owner running or uncheckable): a live session
    owns it, however long its step takes; leave it alone;
  - **crashed** (attached, owner gone or never recorded): reclaimable by
    the next drive at once;
- lists **retired** tasks (an older journal's unfinished `kind=workflow`
  tasks) apart: never actionable, never busy;
- lists **waiting** tasks apart: pending tasks whose `after` names a task
  that is not done yet;
- lists **paused** tasks apart: the Operator stopped them
  ([journal.md](journal.md#stopping-a-task));
- summarizes: e.g. *"2 pending, 1 resumable, 1 busy, 1 crashed, 1
  blocked"*;
- stops the drive right there when every `in_progress` task is busy and
  nothing is idle, crashed or pending, before reading any task context.

Crash handling is advisory: the sweep kills nothing (only `journal stop
--now` and `abort --now` end a drive, when the Operator asks). It names a crashed task, and the next drive rescues it
(or a person closes it).

| Env var | Default | Purpose |
|---|---|---|
| `TIGERHARNESS_JOURNAL_DIR` | `<team>/journal/` | The journal root the CLI and the driver use. |

## The work loop

1. **Write a PRD**, like any brief you would hand a teammate.
2. **Scaffold.** `tigerharness journal new --prd brief.md` (or the
   `journal-new` skill) creates `active/<task-id>/` as `pending`.
3. **Drive.** Invoke `drive-journal` in a session, or let the drive timer
   do it. One task, worked until a stop condition, then the drive ends.
4. **Resume if needed.** The next drive resumes an idle or crashed task
   (`journal claim` re-attaches; `next_action` and `progress.md` carry
   the context, so no vendor `--resume` is needed).

### How drives are kept apart

A drive works one task. When the busy tasks fill the team's setting
(`journal parallel`, default 1), a drive declines to start a pending one
(finish before you start: a later task may depend on the one in flight).
Two drives cannot both take the same task: `claim` is
a compare-and-set on `session_ref` under the task's lock, so the second
finds it busy and is refused. The `owner` only tells busy from crashed;
`session_ref` is the lease itself.

