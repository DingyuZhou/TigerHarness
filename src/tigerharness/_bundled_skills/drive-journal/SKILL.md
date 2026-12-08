---
name: drive-journal
description: Drive the journal -- sweep, pick exactly one actionable task, claim it, work it until it is done, blocked or needs the Operator, release it, and stop (one task per drive). Use when the user asks to "work the journal", "pick up the next task", "drive a journal task", or gives you the floor while journal tasks are waiting. The team's drive timer also runs it unattended through `claude -p`.
---

# drive-journal

One drive works one task: claim it, work it in this session until it is
done, blocked or needs the Operator, release it, and stop. The next drive
(the drive timer's next run, or the next person to ask) takes the next
task with a fresh context, so there is no reason to look for more.

`<journal>/OPERATING.md` is the full contract and wins if this checklist
disagrees with it. Read it once you have claimed a task (step 3): a drive
that finds nothing to do never needs it, which keeps an idle check cheap.
Run journal commands from the team root, where the journal is `journal/`.

## 1. Sweep

`tigerharness journal sweep` archives done tasks and sorts each
`in_progress` task into **idle** (released with work left: resume it),
**busy** (the session that claimed it still runs, or its liveness cannot
be checked: leave it) or **crashed** (that session is gone: resume it).
Nothing takes a busy task over; when one holds pending work back for six
hours, `journal due` reports it and a person runs `journal release <id>`.
If nothing is idle, crashed or pending, stop; when the queue is empty,
run the idle-maintenance tail below first.

## 2. Pick one task

Finish before starting, because a later task may depend on one in flight:

1. an idle or crashed task, the one updated longest ago first;
2. else, if any task is busy, stop: a live session owns the work, and
   pending tasks wait for it;
3. else the oldest pending task.

`blocked` and parked (`needs_input`) tasks are never picked; mention them
in your summary. **Retired** tasks (old `kind=workflow`, listed apart by
the sweep) never count -- not resumable, not busy, not pending.
`tigerharness journal abort <id>` closes one; tigerharness 0.6.2 can
still run one.

## 3. Claim, then read

    tigerharness journal claim <id> --driver <your-persona>

Claim before any work: it is atomic, records this session as the owner,
and makes the task busy to every other drive. `--driver` is the persona
this session runs as (the team's `default_persona` when nobody named
one); it records who drove. Claiming a task you already hold is a no-op.

- Exit 1: another session won it (sweep and pick again, or stop), the
  claim cap moved it to `blocked` (report that), or this session cannot
  be identified as an owner (report that; nothing was claimed).
- Exit 2: `--driver` names no roster persona; or, inside the drive timer,
  this session would bill the API instead of the subscription. That
  refusal also leaves `journal/.billing-refused`, which stops the timer's
  next drives and tells the Operator. Stop and report it; the setup is the
  Operator's to fix.

Then read `<journal>/OPERATING.md`, the task's `task.md`, `next_action` in
`status.json`, the tail of `progress.md`, and any `**Answer:**` in
`questions.md`. Work as the task's persona: read
`personas/<persona>/prompt.md` and its memory briefing
(`memories/<persona>/briefing/README.md`).

## 4. Work

Work until the task is done by its acceptance criteria, a blocker needs a
person, or a decision needs the Operator. Append to `progress.md` as you
go: it is the record the next session resumes from.

- **A step that belongs in another persona's memory**, such as a review:

      tigerharness journal step-done --task <id> --step <name> \
          --output <note.md> [--persona <P>] [--verdict pass|fail|n/a]

  It files the note under `<P>` (default: the task's persona), adds a
  line to `progress.md`, and changes no state.
- **Review before done.** Get the independent review that OPERATING.md's
  "Review" section asks for: a helper session given the code and the
  brief rather than your conclusion, or `tigerharness ask codex
  <prompt.md>` for a second vendor. Record it with `step-done --step
  review`.
- **Judgment calls.** With `autonomy: judgement`, decide, and log a
  `Decision:` line in `progress.md`. Park only what is the Operator's to
  decide (step 5).
- **After a context compaction**, keep working the same task, but re-read
  `status.json` and the tail of `progress.md` first: the summary is not
  the record. Running `tigerharness journal claim <id>` again confirms
  you still hold it.

## 5. Release

Release with the same `--driver` you claimed with:

- work left: `tigerharness journal release <id> --driver <p>
  --next-action "<where to pick up>"`. The task becomes idle and the next
  drive resumes it.
- done: `tigerharness journal release <id> --driver <p> --state done
  --output <note.md>`. The note is the task persona's memory of the work,
  so the gate refuses `done` without it. Write it from `progress.md`,
  `artifacts/` and the worklog, not from the conversation, which may
  have lost early work to compaction.
- blocked: `--state blocked --next-action "<why>"`.
- needs the Operator: write the question to a file, then `--state
  needs_input --question <file>`. The task moves to `needs_input/`; the
  Operator answers in `questions.md` and runs `journal answer`. Do not
  wait in the session for a reply.

## 6. Notify and end

When nobody is watching (the drive timer, or a session left to run on its
own), tell the Operator the task is done, blocked or needs input, through
the `slack-notify` skill:

    tigerharness notify text \
        "<task-id>: <outcome>. <what you need, if anything>" --task <id>

`--task` threads it under the task's Slack origin thread when one is
recorded, and sends a DM otherwise. The question itself lives in
`questions.md`; a Slack reply is not how it gets answered.

Then say what happened in a line or two and end the turn, without
sweeping again.

## Idle-maintenance tail (queue empty)

Only a drive someone asked for gets here: the drive timer starts a drive
only when `journal due` finds work, so an unattended run never sees an
empty queue and never sweeps memory. Until tiger-memory retires, memory
is swept only from sessions a person starts.

When step 1 found nothing actionable and nothing busy, run two cheap,
self-gating chores before stopping, and skip both when anything is busy:

1. `tigerharness slack-bridge compact-idle` compacts heavy, quiet Slack
   threads, and only when the team opted in.
2. The `sweep-memory` skill refreshes the team's memory and is a no-op
   when fresh. If it claims a sweep, finish or release it as that skill
   says.
