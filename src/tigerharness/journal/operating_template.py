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
- `owner` -- the process that claimed the task (its pid, start time and
  boot id), recorded by `claim`: the agent session the claim ran in.
  It is consulted **only** to tell a *busy* attached task from a
  *crashed* one. An `in_progress` task is classified as:
  - **idle** -- `session_ref` is `null`: cleanly handed off (or never
    claimed). Resumable **immediately**.
  - **busy** -- `session_ref` set and the owner process still runs: a
    live session owns it right now; leave it alone, however long ago it
    last wrote anything.
  - **crashed** -- `session_ref` set and the owner process is gone (or
    the claim predates `owner`): reclaimable at once.
- `updated_at` -- when the task last changed. It is not a heartbeat.
- `next_action` -- the handoff note. A fresh session reads this and
  the tail of `progress.md` to resume without re-reading everything.
- `sessions` / `max_sessions` -- claim count and cap. Every drive claims
  its task once, so `sessions` counts the drives that worked it. A claim
  when `sessions` has reached `max_sessions` (default 5) moves the task
  to `blocked` instead: that many drives did not finish it, and a person
  should look.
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
  independent review by another persona. It changes no state: the task
  stays claimed by you.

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

Run once per `drive-journal` invocation. **A drive works exactly one
task**, in one session, and then ends; the next drive (the drive timer's
next run, or the next person to ask) picks the next task.

1. **Lazy sweep** -- run `tigerharness journal sweep`. It will:
   a. Archive any `done` task (`active/<id>/` -> `done/<id>/`).
   b. Classify every `in_progress` task as **idle** (detached),
      **busy** (attached, owner process alive), or **crashed** (attached,
      owner process gone).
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
   start)** so a task in flight completes before any new task begins --
   a later task may depend on the one already in flight:

   a. **A *resumable* `in_progress` task -> resume it.** That is an
      **idle** task (cleanly handed off -- resume **immediately**, no
      wait) or a **crashed** task (rescue). Read the tail of
      `progress.md` and continue from `next_action`. Among several,
      prefer the one updated longest ago.
   b. **Else, if a *busy* `in_progress` task exists, do NOT start new
      work -- exit the invocation cleanly.** A live session owns it right
      now; let it finish before any `pending` task begins. A later
      invocation resumes it once it goes idle (clean hand-off) or crashed
      (its session's process exits without releasing).
   c. **Else, start the oldest `pending` task** -- reached only when
      nothing is `in_progress`.

   **Claim it atomically.** Once you have chosen a task, run
   `tigerharness journal claim <task-id>` BEFORE doing any work. Claim
   sets `session_ref` to a fresh token, records this session's process
   as `owner`, flips the task to `in_progress` and bumps `sessions` --
   atomically, with a compare-and-set re-read so two concurrent drives
   cannot both grab it. Claiming a task this session already holds
   changes nothing and succeeds. Claim's exit codes: **1** = busy / claim
   lost (another session won: re-sweep and pick again, or exit), or the
   task reached `max_sessions` and was moved to `blocked`; **2** =
   inside the drive timer, a session that would bill the API (see "Who
   may drive, and the billing guard" above): stop and surface it.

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

   - **NEVER** work a *busy* task -- the attach token + a live owner
     process means a session owns it right now.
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
   `progress.md` as you go. When a step's work should land in a
   persona's own memory (another persona's review, say), record it with
   `journal step-done` (see "Per-persona memory").

   Keep going until **one** of the stop conditions below fires. Do
   NOT stop after a single step just because progress was made; the
   goal is to take the task as far as possible in this session.

   **Context compaction is not a stop.** A long task fills the context
   and the agent compacts it on its own. After a compaction, re-read
   `status.json` (`next_action`, `session_ref`) and the tail of
   `progress.md` before going on: they, not your memory of the
   conversation, say where the task stands. Re-running `claim` is safe:
   it confirms you still hold the task and changes nothing.

5. **On stop**, write a final `progress.md` entry summarising the
   session, then run **`tigerharness journal release <task-id>`** to
   record the exit and **detach** (clear `session_ref`). In a drive,
   pass the same `--driver <your-persona>` you used at `claim` -- it
   activates the completion gates below. (Outside a drive, omit
   `--driver`: release is the plain stop with no gate.)
   - Clean stop, work remains: `release <id> --driver <p> --next-action
     "<handoff note>"` (leaves `state=in_progress`). Detaching makes the
     task **idle**, so the very next drive resumes it **immediately**.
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
     **once, at the end**, so in a long session the early work may have
     been **compacted away**; and tiger-memory ingests only
     `worklog/` (never `progress.md`), so this note is the assigned
     persona's main memory of the whole task. Reconstruct
     it from what survived on disk.
   - Blocked (a real blocker):
     `release <id> --driver <p> --state blocked --next-action "<why>"`.
   - **Parked on an Operator question** (you hit a judgment call or a
     decision you genuinely cannot resolve yourself): write the question
     to a file, then `release <id> --driver <p> --state needs_input
     --question <question.md>`. This appends the question to the task's
     `questions.md`, moves the task to the `needs_input/` tray, and
     detaches. **Do NOT stall the turn waiting for an answer** -- park,
     notify the Operator, and end the drive (step 6). The next drive
     picks the next actionable task, so the rest of the queue keeps
     moving. See "Parking on an Operator question."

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

   `release` refreshes `updated_at` and clears `session_ref` and `owner`
   for you. Do NOT bump `sessions` here -- that happened atomically in
   `claim` at pickup.

6. **End the drive.** One task per drive: after the stop in step 5,
   do NOT re-sweep for another task. Report what happened in a line or
   two and end the turn. The drive timer's next run (or the next person
   to ask) starts a fresh drive, with fresh context, for the next task --
   including this one again, if it is still `in_progress` and idle.

   Compaction loses nothing **for continuity** (you re-orient from
   `status.json` and `progress.md`, step 4) -- and nothing **for memory**
   *either*, **provided** a `kind=task` done-note is assembled from the
   durable record (step 5), since that note is written once at the end
   and is the only thing ingested. (A `step-done` note is safe either
   way: it is written the moment its step ends, before any later
   compaction.)

   **Idle-maintenance tail.** When the drive ends because the sweep found
   *nothing actionable and nothing busy* (queue drained), run the team's
   two self-gating maintenance chores before stopping: (1)
   `tigerharness slack-bridge compact-idle` -- plain CLI orchestration
   whose only model call is the single bounded `/compact` turn it may
   send per heavy, quiet Slack bridge lane, and only when the team opted
   in and the journal is idle; (2) the team's memory sweep
   (the `sweep-memory` skill) -- self-gating via its staleness floor,
   watermark, and soft lease, so a fresh team costs a few tokens. Skip
   the tail entirely when anything is busy. Both chores are cheap no-ops
   when fresh, so a frequent idle drive stays cheap.

## Stop conditions for step 4

Exit the inner loop on **any** of:

- The task is fully `done` per its acceptance criteria.
- A real blocker requires a human or another persona (`blocked`).
- An Operator-only question (park it: `needs_input`).
- The human ends the session.

Otherwise keep going. Do not hand the turn back to manufacture a
checkpoint mid-task.

## Crash detection

There is no heartbeat to keep fresh. `claim` records the session's
process as `owner`, and the sweep checks whether that process still
runs: while it does the task is **busy**, however long a step takes;
once it exits without a `release` (a crash, a kill, the drive timer's
time limit) the task is **crashed** and the next drive rescues it at
once. A session that stops cleanly should still `release` (detach):
that records the exit state and `next_action` for whoever resumes.

## Parking on an Operator question (never block the turn)

A drive runs unattended -- there is no human watching the thread to
answer a mid-drive question in real time. So when a task needs an
Operator decision you cannot make yourself, **do not stall**: write the
question back to the task, park it out of the queue, notify the Operator,
and end the drive; the next drive takes the rest of the queue. The
Operator answers later and reopens the task. Four rules govern this:

1. **Never block the turn -- park, then end the drive.** Waiting
   in-session for an answer wedges the drive (and, in interactive Claude
   Code, the human's thread). Parking converts a blocking wait into an
   asynchronous round-trip: `release --state needs_input --question <file>`
   records the question, moves `active/<id>/` -> `needs_input/<id>/`,
   and detaches. The task is now out of `actionable()` until the
   Operator answers -- a later task cannot accidentally depend on an
   unanswered one. Parking is a clean stop: once you have parked and
   notified, end the drive (step 6); the next drive picks the next
   actionable task.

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

- Do NOT pick a *busy* `in_progress` task (another session owns it).
- Do NOT skip the sweep -- it's how the protocol stays correct.
- Do NOT edit `status.json` by hand. `claim`, `release`, `answer` and
  `abort` are the only writers.
- Do NOT pick more than one task in a drive.
- Do NOT mark a task `done` without the note: `release --state done`
  needs `--output <note>`. The gate refuses otherwise -- by design, so a
  persona's memory of the work can't go missing.
- Do NOT hand-write files under `worklog/`. Only the journal gates
  write there, stamping the frontmatter `persona` so attribution can't
  be wrong.
"""
