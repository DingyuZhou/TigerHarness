"""The canonical ``OPERATING.md`` content, shipped as a Python string.

The scaffolder installs this to ``<journal>/OPERATING.md`` via
``_ensure_operating_md``, which is **hash-gated** (see ``scaffold.py``):
- no file on disk -> write the current template;
- on-disk content byte-identical to the current template -> no-op;
- on-disk content byte-identical to a *previously shipped* template
  (its sha256 is in ``_PRIOR_OPERATING_HASHES``) -> **refresh** it to the
  current template, so a tigerharness upgrade propagates to an existing
  journal on its next ``journal new`` with no manual delete;
- otherwise (a hand-edited file matching no shipped version) -> leave it
  untouched, so a human's customization is never clobbered.

When you change this string, append the OLD rendered content's sha256 to
``scaffold._PRIOR_OPERATING_HASHES`` so the now-prior version is still
recognized as "ours, safe to refresh" on existing journals.

Keeping the source in Python rather than in ``docs/`` lets us version
the protocol alongside the model and import it cheaply in tests.
"""

from __future__ import annotations


OPERATING_MD = """\
# OPERATING.md -- journal driver protocol (per-persona memory)

This file is the vendor-neutral contract that teaches any file-reading
agent how to drive the journal. The interactive Claude Code app reads
this via the `drive-journal` skill, but the contract is identical for
any other vendor's agent that learns to read it.

## Task kinds

Every task is `kind=task`: single-persona, free-form work driven by a
PRD (`task.md`). The protocol below describes its lifecycle.

`kind=workflow` (multi-persona work compiled from a team playbook) was
retired by tigerharness ADR 0014. A journal may still hold such tasks:
the sweep lists them as **retired**, never as actionable or busy;
`claim`, `step-done`, `release` and `answer` refuse them (a rewrite
would drop the fields 0.6.2 needs); `journal abort <task-id>` closes
one. To finish one instead, drive it with tigerharness 0.6.2, the last
release that runs them.

## Where state lives

- Root: this directory.
- `active/<task-id>/` -- in-flight tasks.
  - `task.md` -- the PRD.
  - `status.json` -- the state machine. **Single source of truth.**
  - `progress.md` -- append-only narrative log.
  - `worklog/` -- per-turn, persona-attributed work notes (one
    markdown file per turn, `NNNN-<persona>-<step>.md`). Written
    **only** by the journal gates (`claim` / `release` / `step-done`),
    never by hand. These ARE the per-persona memory
    records tiger-memory ingests, and they survive archival to `done/`.
  - `artifacts/` -- whatever the task produces.
- `done/<task-id>/` -- archived tasks, same shape, moved here by the
  sweep when `state=done` (or by `journal abort`, which closes a task
  without finishing it).
- `needs_input/<task-id>/` -- **parked** tasks awaiting an Operator
  answer, moved here from `active/` by `journal release --state
  needs_input` (which also writes/appends `questions.md` -- the
  Operator's ticket). The folder move is itself the visual signal even
  when Slack is not configured. `journal answer <task-id>` moves the task
  back to `active/` as a resumable `in_progress`. See "Parking on an
  Operator question."

## How to read state

`status.json` is the schema described in
`docs/subscription-backend.md` (status.json field table). The
load-bearing fields are:

- `state` -- one of `pending`, `in_progress`, `blocked`, `needs_input`,
  `done`. A `needs_input` task is **parked** on an Operator question: it
  lives in the `needs_input/` tray (not `active/`), out of the actionable
  queue until the Operator answers. See "Parking on an Operator question."
- `session_ref` -- the **attach token**. Set (an opaque id) while a
  session is actively driving the task; `null` when no session is
  attached (cleanly handed off, or never claimed). This is the signal
  that distinguishes "a live session owns this" from "paused and ready."
- `updated_at` -- the **heartbeat**, refreshed while a session drives
  the task. It is consulted **only** to tell a *busy* attached task from
  a *crashed* one -- NOT to gate resuming a detached task. An
  `in_progress` task is classified as:
  - **idle** -- `session_ref` is `null`: cleanly handed off (or never
    claimed). Resumable **immediately**, no heartbeat wait.
  - **busy** -- `session_ref` set + heartbeat fresh (within
    `stuck_timeout`, default 30 min): a live session owns it right now
    (the **soft lease**); leave it alone.
  - **crashed** -- `session_ref` set + heartbeat stale (older than
    `stuck_timeout`): the owner went silent; reclaimable.
- `next_action` -- the handoff note. A fresh session reads this and
  the tail of `progress.md` to resume without re-reading everything.
- `sessions` / `max_sessions` -- soft ceiling. When `sessions >=
  max_sessions` the budget is spent: the driver marks the task `done`
  if the work is complete, else `blocked` with a `next_action` naming
  the cap.
- `early_exit` -- bool. When `false` (the **default**), the driver runs
  the full `max_sessions` budget -- "N iterations means exactly N" --
  and does NOT mark the task `done` before the budget is spent (it keeps
  iterating: review, harden, extend). When `true`, the driver may mark
  `done` as soon as the acceptance criteria are met, before the budget
  is spent. Mirrors the retired runner's `--early-exit`.
- `kind` -- `task`; `workflow` marks a retired task (see "Task kinds").

## Per-persona memory (why the gates take --driver / --output)

A drive runs entirely inside **one** session (yours), which adopts each
persona in-session. Left alone, tiger-memory
would fold the whole drive transcript into a single owner -- so a
specialist's work would land in the driver's memory, not its own.

The fix is the **worklog**: each persona's work ends by handing its
note to a journal gate that writes a worklog entry **stamped with that
persona** -- the task's assigned `persona` from `status.json`, or the
roster persona `step-done --persona` names -- so attribution can't be
wrong. *The note is the ticket:* the gate refuses without a non-empty
note. tiger-memory then reads the worklog (not the transcript) and files
each slice in the right persona's store.

Two gates write notes:

- `release --state done --output <note>` -- the assigned persona's work
  note for the whole task (step 5).
- `tigerharness journal step-done --task <task-id> --step <name>
  --output <note.md> [--persona <P>] [--verdict pass|fail|n/a]` -- one
  finished step, mid-task. It files the note under `<P>` (default: the
  assigned persona) and appends one line to `progress.md`. Use it when a
  step's work belongs in a persona's memory on its own, such as an
  independent review by another persona. It changes no state and is not
  a heartbeat: the task stays claimed by you.

To make this work, a Slack-driven drive identifies itself with **one
flag** it already knows:

- `--driver <your-persona>` -- the persona THIS session runs as (your
  bridge identity, e.g. `Anzai`). It writes a one-line "I drove this"
  trace to your own memory, switches on the completion gates, AND tells
  `claim` to register this drive so tiger-memory does NOT *also* fold the
  fat transcript into your store (the worklog already owns that content).

You do **not** copy the thread id by hand. The slack bridge exports
`TIGERHARNESS_SLACK_THREAD_TS` (the `slack_thread_ts` from the
`[bridge-context]` block) into every turn's environment, and `claim`
reads it automatically when `--driver` is present. An explicit
`--drive-thread <thread_ts>` still overrides it if you ever need to (a
non-bridge driver, or a manual run).

Outside a Slack-driven drive (a plain terminal with no `[bridge-context]`
and no persona identity), **omit `--driver`** -- claim/release behave
exactly as the plain subscription backend with no memory side-effect.

## Who may drive, and the billing guard

Any session may drive: an interactive one, a Slack-triggered (bridge)
session (pass `--driver <you>` at claim), or the team's drive timer,
which runs the `drive-journal` skill through `claude -p`. Inside the
drive timer (`TIGERHARNESS_DRIVE_UNIT` is set) `journal claim` refuses
with exit 2, changing nothing, when the session would bill the API
instead of the subscription (an API key in the environment or in a
settings file). Stop and surface that refusal; never work around it.
See `docs/drive-timer.md` in the tigerharness repo.

## The decision procedure

Run on every `drive-journal` invocation and looped after each
completed task until no actionable tasks remain.

1. **Lazy sweep** -- run `tigerharness journal sweep`. It will:
   a. Archive any `done` task (`active/<id>/` -> `done/<id>/`).
   b. Classify every `in_progress` task as **idle** (detached),
      **busy** (attached + fresh), or **crashed** (attached + stale).
      "Fresh" means the heartbeat is within the stuck-timeout (default
      30 min; override `TIGERHARNESS_JOURNAL_STUCK_TIMEOUT`, seconds).
   c. Print the summary (pending / resumable / busy / crashed / blocked
      / needs-input counts) into the session. Parked (`needs_input`)
      tasks are surfaced for visibility but are **never actionable** --
      only the Operator reopens them via `journal answer`.
   d. **Cheap no-op fast path.** If every `in_progress` task is **busy**
      and nothing is idle / crashed / pending, you are done -- **stop the
      invocation here, without reading any task context or this file's
      later sections.** A healthy live session already owns the work; a
      frequent loop (every few minutes) is *designed* to no-op cheaply at
      this point. Only an **idle** task (detached) is yours to resume.

2. **Pick exactly ONE actionable task** -- never multiple in parallel.
   Resolve candidates in this **priority order (finish before you
   start)** so a task and *all* its sessions complete before any new
   task begins -- a later task may depend on the one already in flight:

   a. **A *resumable* `in_progress` task -> resume it.** That is an
      **idle** task (cleanly handed off -- resume **immediately**, no
      wait) or a **crashed** task (rescue). Read the tail of
      `progress.md` and continue from `next_action`. Among several,
      prefer the oldest heartbeat.
   b. **Else, if a *busy* `in_progress` task exists, do NOT start new
      work -- exit the invocation cleanly.** A live session owns it right
      now (the soft lease); let it finish before any `pending` task
      begins. A later invocation resumes it once it goes idle (clean
      hand-off) or crashed (the owner's heartbeat ages out).
   c. **Else, start the oldest `pending` task** -- reached only when
      nothing is `in_progress`.

   **Claim it atomically.** Once you have chosen a task, run
   `tigerharness journal claim <task-id>` BEFORE doing any work. Claim
   sets `session_ref` to a fresh token, flips the task to `in_progress`,
   bumps `sessions`, and refreshes the heartbeat -- atomically, with a
   compare-and-set re-read so two concurrent drives cannot both grab it.
   Claim's exit codes: **1** = busy / claim lost (another session won:
   re-sweep and pick again, or exit); **2** = a configuration error (an
   invalid `TIGERHARNESS_JOURNAL_STUCK_TIMEOUT`) or, inside the drive
   timer, a session that would bill the API (see "Who may drive, and the
   billing guard" above): stop and surface it.

   **In a Slack-driven drive**, add the driver flag (see "Per-persona
   memory" above):

   ```bash
   tigerharness journal claim <task-id> --driver <your-persona>
   ```

   `--driver` is the persona this session runs as; the drive's
   `thread_ts` is picked up automatically from the
   `TIGERHARNESS_SLACK_THREAD_TS` env var the bridge sets (pass
   `--drive-thread <thread_ts>` only to override). Omit `--driver`
   outside a Slack-driven drive.

   - **NEVER** work a *busy* task -- the attach token + fresh heartbeat
     means a live session owns it right now.
   - Skip `blocked` tasks; surface them in the summary so the human can
     unblock manually.
   - Skip **retired** tasks (`kind=workflow`; see "Task kinds"). The
     sweep lists them apart: they are never resumable, never pending,
     and never count as busy.
   - If no actionable task remains, exit the invocation cleanly.

3. **Read context** -- `task.md` (the PRD),
   `status.json.next_action`, and the tail of `progress.md`.

   Then **adopt the assigned persona WITH its memory**: read
   `teams/<team>/personas/<persona>/prompt.md` and that persona's
   `teams/<team>/memories/<persona>/briefing/must_remember.md` +
   `skill_index.md` (indexes only -- open a `skills/`/`topics/` detail
   file only when its line matches this task). A drive turn counts as
   that persona's session start for its briefing. If the task's history
   references work or names you don't recognise, consult
   `teams/<team>/memories/team/events.md` (dated, newest first).

4. **Work the task continuously** -- do the real work, appending to
   `progress.md` and refreshing `updated_at` as a heartbeat as you go
   (at least once every 10 minutes of active work). When a step's work
   should land in a persona's own memory (another persona's review, say),
   record it with `journal step-done` (see "Per-persona memory").

   Keep going until **one** of the stop conditions below fires. Do
   NOT stop after a single step just because progress was made; the
   goal is to take the task as far as possible in this session.

5. **On stop**, write a final `progress.md` entry summarising the
   session, then run **`tigerharness journal release <task-id>`** to
   record the exit and **detach** (clear `session_ref`). In a drive,
   pass the same `--driver <your-persona>` you used at `claim` -- it
   activates the completion gates below. (Outside a drive, omit
   `--driver`: release is the plain stop with no gate.)
   - Clean stop, work remains: `release <id> --driver <p> --next-action
     "<handoff note>"` (leaves `state=in_progress`). Detaching makes the
     task **idle**, so the very next drive resumes it **immediately** --
     no 30-minute wait.
   - **Done**: `release <id> --driver <p> --state done
     --output <work-note.md>`. The note is the **assigned persona's**
     work record (what was built / decided / produced); the gate stamps
     it with `status.json`'s assigned `persona` and files it in that
     persona's memory. **The note is the ticket** -- `release --state
     done` REFUSES (non-zero, no state change) without a non-empty
     `--output`. Write the note file first, then release.
     **Build the note from the durable record** -- `progress.md`, the
     task's `artifacts/`, prior worklog entries -- *not* from in-context
     memory alone. This single done-note is written
     **once, at the end**, so across a long cascade the early sessions may
     have been **compacted away**; and tiger-memory ingests only
     `worklog/` (never `progress.md`), so this note is the assigned
     persona's main memory of the whole task. Reconstruct
     it from what survived on disk.
   - Blocked (real blocker, or `sessions >= max_sessions`):
     `release <id> --driver <p> --state blocked --next-action "<why>"`.
   - **Parked on an Operator question** (you hit a judgment call or a
     decision you genuinely cannot resolve yourself): write the question
     to a file, then `release <id> --driver <p> --state needs_input
     --question <question.md>`. This appends the question to the task's
     `questions.md`, moves the task to the `needs_input/` tray, and
     detaches. **Do NOT stall the turn waiting for an answer** -- park,
     notify the Operator, then fall straight into the step-6 cascade:
     re-sweep and pick the next actionable task. Parking is a clean stop,
     **not** a turn-end -- the rest of the queue keeps moving. See
     "Parking on an Operator question."

   **Route task notifies to the task's origin thread.** A task may
   record the Operator's origin Slack thread (`thread_ts`, plus
   `channel` on newer records); `release` prints an `origin thread:`
   line whenever one is recorded. Send the completion / park notify THERE, not top-level:
   `python -m tigerharness.slack_bridge.notify text "..." --task
   <task-id>` resolves the sidecar for you (explicit `--thread`
   overrides it; a task without a recorded origin falls back to the
   operator DM with a warning). A top-level DM for a task that has an
   origin thread strands the Operator's thread -- the wrong-thread bug
   this rule exists to prevent.

   `release` refreshes `updated_at` and clears `session_ref` for you.
   Do NOT bump `sessions` here -- that happened atomically in `claim`
   at pickup. For a mid-task heartbeat (not a stop), just append to
   `progress.md` and refresh `updated_at`; keep `session_ref` set while
   you are still driving.

6. **Cascade / keep going -- the hard loop. THIS is the driver's whole
   job.** After a stop, **immediately** loop back to step 1 (re-sweep) and
   pick up the next actionable task **in the SAME turn**. ⛔ Do **NOT** hand
   the turn back between sessions -- do not end your turn, write a "drive
   summary", or wait for the next loop fire:
   - If you moved a task to `done` / `blocked`, the next pick is a
     different task.
   - If you **parked** a task as `needs_input`, it has left the active
     queue (it lives in the `needs_input/` tray now), so the next pick is
     a **different** actionable task -- do **NOT** try to re-claim the
     parked one; it is gone until the Operator answers. (After notifying
     the Operator, just loop back to step 1 like any other stop.)
   - If you cleanly stopped a task that is NOT done (a natural
     checkpoint, or you split a long job into sessions), it is now
     **idle** -- re-`claim` it and continue **immediately**, no wait.

   Drive a task through its whole session budget *in this one sitting*:
   a task scaffolded with `max_sessions=10` runs its sessions one after
   another here, **NEVER one-session-per-loop-fire** (that anti-pattern
   stretches a day of work across a day of 30-min waits). Stop the loop
   only when the task is `done` / `blocked`, `sessions >= max_sessions`,
   step 1 reports nothing actionable, the human ends the session, or you
   hit the genuine **context ceiling** (see below).

   **Context is NOT a stop reason -- compact instead.** Every session
   checkpoints to `progress.md` + `next_action`, so a context
   **compaction loses nothing**: after one, just re-orient from those.
   There is NO configured mid-task compaction (retired by Operator
   ruling 2026-06-11: compacting in the middle of a task can cause
   unexpected results); the CLI's own auto-compact fires only near the
   hard context limit. A session that nears the ceiling checkpoints to
   `progress.md` + `next_action` and hands off (release idle + end the
   turn) -- instant-resume picks the task back up with fresh context.
   The only proactive compaction is the bridge's idle compaction
   (between tasks, journal idle -- see docs/slack-bridge.md). **If a
   compaction does happen, re-sweep (step 1) and continue.**

   Compaction loses nothing **for continuity** (you re-orient from
   `progress.md`) -- and nothing **for memory** *either*, **provided** a
   `kind=task` done-note is assembled from the durable record (step 5),
   since that note is written once at the end and is the only thing
   ingested. (A `step-done` note is safe either way: it is written the
   moment its step ends, before any later compaction.)

   Don't manufacture a stopping point just because one task finished or
   the conversation feels long -- drain the queue while the session is hot.

   **Idle-maintenance tail.** When the drive ends because the sweep found
   *nothing actionable and nothing busy* (queue drained), run the team's
   two self-gating maintenance chores before stopping: (1)
   `tigerharness slack-bridge compact-idle` -- plain CLI orchestration
   whose only model call is the single bounded `/compact` turn it may
   send per heavy, quiet Slack bridge lane, and only when the team opted
   in and the journal is idle; (2) the team's memory sweep
   (the `sweep-memory` skill) -- self-gating via its staleness floor,
   watermark, and soft lease, so a fresh team costs a few tokens. Skip
   the tail entirely when anything is busy or when you are stopping at
   the context ceiling (hand off instead). Both chores are cheap no-ops
   when fresh, so a frequent idle loop fire stays cheap.

## Stop conditions for step 4

Exit the inner loop on **any** of:

- The task is fully `done` per its acceptance criteria **and**
  `early_exit=true`. If `early_exit=false` (the default), do NOT stop
  here -- keep iterating (review, harden, extend) and spend the session
  budget; "N iterations means exactly N". On the final session do the
  full work pass first, *then* `release --state done` at its end -- do
  NOT treat merely reaching the cap on entry as "already done" and skip
  the work. Mark `done` earlier only when `early_exit=true`.
- A real blocker requires a human or another persona (`blocked`).
- `sessions >= max_sessions` -- the budget is spent. Mark `done` if the
  work is complete, else `blocked` with a `next_action` naming the cap.
- The human ends the session.

Otherwise keep going. Do not hand the turn back to manufacture a
checkpoint mid-task.

## Heartbeat cadence

Bump `updated_at` on every `progress.md` append. Append progress at
least every 10 minutes of wall-clock active work -- this is also what
keeps a healthy long-cascading drive classified **busy** (not crashed) so
a concurrent loop fire correctly no-ops on it (step 1d). A wedged session
that never released will show as **crashed** once `updated_at` exceeds the
`stuck_timeout` (default 1800 seconds = 30 min; override
`TIGERHARNESS_JOURNAL_STUCK_TIMEOUT`) *while still attached*, and a *later*
invocation rescues it via step 2. A session that stops
cleanly should `release` instead (detach) -- a detached task is **idle**
and resumes with no wait, so the 30-minute window only ever applies to a
genuine crash, never to a normal hand-off.

## Parking on an Operator question (never block the turn)

A drive runs unattended -- there is no human watching the thread to
answer a mid-drive question in real time. So when a task needs an
Operator decision you cannot make yourself, **do not stall**: write the
question back to the task, park it out of the queue, notify the Operator,
and keep driving the rest of the queue. The Operator answers later and
reopens the task. Four rules govern this:

1. **Never block the turn -- park, then cascade on.** Waiting in-session
   for an answer wedges the whole drive (and, in interactive Claude Code,
   the human's thread). Parking converts a blocking wait into an
   asynchronous round-trip: `release --state needs_input --question <file>`
   records the question, moves `active/<id>/` -> `needs_input/<id>/`,
   detaches, and frees you to cascade. The task is now out of
   `actionable()` until the Operator answers -- a later task cannot
   accidentally depend on an unanswered one. **Parking is a clean stop,
   not a turn-end:** the moment you have parked + notified, go straight
   back to step 1 (re-sweep) and pick the next actionable task -- a
   resumable `in_progress`, else a `pending` one. Keep draining the queue
   exactly as the step-6 cascade demands; **only** end the turn when that
   re-sweep finds nothing else actionable (then simply stop).

2. **Decide by default; park only what you truly cannot.** Most judgment
   calls are yours to make. If the task's `autonomy` is `judgement`,
   resolve the call yourself, record it as a `Decision:` line in
   `progress.md`, and keep going -- do NOT park. Park only a genuine
   Operator-only decision (scope, priorities, irreversible/risky choices),
   or when `autonomy=ask`. Parking a question you could have answered just
   adds Operator round-trips.

3. **Notify after parking -- mandatory when Slack is configured.** Once
   parked, tell the Operator: a short Slack message (the `slack-notify`
   skill) naming the task id and summarising what you need -- routed
   with `--task <task-id>` so it threads into the task's origin thread
   when one is recorded. This is
   **required** whenever Slack is configured for the team. When it is not,
   the `needs_input/` tray move is itself the visual signal (the Operator
   sees the parked task on `ls journal/needs_input/`). Either way the
   question lives in the task's `questions.md`, so the signal always
   points back to the full ask.

4. **Consume the answer on resume.** The Operator answers inside
   `questions.md` and runs `tigerharness journal answer <task-id>`, which
   moves the task back to `active/` as a **resumable `in_progress`**
   (detached -> idle). The very next sweep surfaces it under step 2a; when
   you resume, read the `**Answer:**` section of `questions.md` (and
   `next_action`) FIRST, act on the Operator's decision, then continue the
   work. The question block's `**Status:**` flips from OPEN to answered by
   the Operator's edit -- treat an OPEN block as still-unanswered and do
   not re-park it.

## What NOT to do

- Do NOT pick a fresh `in_progress` task (another session owns it).
- Do NOT skip the sweep -- it's how the protocol stays correct.
- Do NOT mutate `status.json` mid-task except to refresh `updated_at`
  and (on stop) write the final exit state. Anything more invasive
  belongs in the journal layer's CLI, not in the driver session.
- Do NOT pick multiple tasks in parallel within one invocation.
- Do NOT mark a task `done` without the note: `release --state done`
  needs `--output <note>`. The gate refuses otherwise -- by design, so a
  persona's memory of the work can't go missing.
- Do NOT hand-write files under `worklog/`. Only the journal gates
  write there, stamping the frontmatter `persona` so attribution can't
  be wrong.
"""
