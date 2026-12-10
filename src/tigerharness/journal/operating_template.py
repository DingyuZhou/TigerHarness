"""The canonical ``OPERATING.md`` content, shipped as a Python string.

The scaffolder installs this to ``<journal>/OPERATING.md`` through
``scaffold.refresh_operating_md``, which is **hash-gated**:

- no file on disk -> write the current template;
- on-disk content byte-identical to the current template -> no-op;
- on-disk content byte-identical to a *previously shipped* template
  (its sha256 is in ``scaffold._PRIOR_OPERATING_HASHES``) -> **refresh**
  it to the current template, so an upgrade reaches an existing journal
  on its next ``journal new`` or ``init --refresh``;
- otherwise (a hand-edited file) -> leave it untouched.

When you change this string, move ``scaffold._CURRENT_OPERATING_HASH``
into ``_PRIOR_OPERATING_HASHES`` and set it to the new hash;
``tests/journal/test_operating_template.py`` fails until you do.

It is the contract a drive reads, written for a strong model: what the
states mean, which command changes which, and why. History (removed
features, earlier rules) lives in the ADRs, not here.
"""

from __future__ import annotations


OPERATING_MD = """\
# OPERATING.md -- how to drive this journal

This is the contract for any agent that works tasks in this journal.
The `drive-journal` skill is the checklist that follows it; if the two
disagree, this file wins, because it shipped with this journal. Change
task state only through `tigerharness journal` commands: they write
`status.json` atomically and stamp each worklog note with the right
persona, which a hand edit cannot do.

## Where state lives

- `active/<task-id>/` -- tasks waiting or being worked:
  - `task.md` -- the brief. It ends with the Operator's original
    message, verbatim.
  - `status.json` -- the task's state; the single source of truth.
  - `progress.md` -- the task log. Append as you go: after a break or a
    compaction it is how you, or the next drive, find your place.
  - `worklog/` -- one note per finished piece of work, stamped with the
    persona who did it. Only `claim`, `release` and `step-done` write
    here.
  - `artifacts/` -- what the task produces.
- `needs_input/<task-id>/` -- tasks parked on an Operator question,
  with the question in `questions.md`.
- `done/<task-id>/` -- finished or aborted tasks.

`tigerharness journal list` and `tigerharness journal status <task-id>`
show the queue and one task.

## Task states

`state` in `status.json` is one of:

- `pending` -- not started yet. A pending task with an `after` list
  (task ids) is **waiting** until every task it names is done (not
  aborted); the sweep lists it apart and no drive picks it.
- `in_progress` -- claimed at least once. The sweep splits it three ways:
  - **idle**: `session_ref` is null. A session released it with work
    left; resume it now.
  - **busy**: `session_ref` is set and the `owner` process (the agent
    session that claimed it) still runs, or cannot be checked. Leave it
    alone however long it has been quiet: there is no heartbeat to keep
    fresh. Once one has held work back for six hours (pending work while
    busy tasks fill the team's setting, or a task waiting for it),
    `journal due` reports it; only a person releases it.
  - **crashed**: `session_ref` is set but the owner process is gone, or
    the claim predates `owner`. Its session died without releasing;
    resume it now.
- `blocked` -- needs a person. Never picked; the sweep lists it.
- `needs_input` -- parked in `needs_input/` until the Operator answers.
- `done` -- the next sweep moves it to `done/`.

`next_action` is the hand-off note for whoever resumes. `sessions`
counts claims. A claim when `sessions` has reached `max_sessions`
(default 5) moves the task to `blocked` instead: that many drives did not
finish it, and a person should look.

**Retired** tasks are `kind=workflow` tasks from tigerharness 0.6.x.
The sweep lists them apart; they are never picked and never count as
busy. `tigerharness journal abort <task-id>` closes one, and
tigerharness 0.6.2 can still run one.

## A drive

A drive works one task in one session, then ends. The team's drive
timer checks the queue with `tigerharness journal due` and starts one
drive through `claude -p` for each task due, each on its own task;
a person starts one by asking for the `drive-journal` skill.

The team works at most `tigerharness journal parallel` tasks at once
(1 unless the Operator set more; this computer's drive limit caps it
too), so several drives may run side by side.

1. **Sweep.** `tigerharness journal sweep` archives done tasks and
   classifies the rest. If nothing is idle, crashed or pending, stop:
   the queue is empty, or a live session already owns the work.
2. **Pick one task.** A drive started for one task (its prompt names
   it) takes that task and stops if the claim fails. Otherwise, finish
   before starting:
   a. an idle or crashed task, the one updated longest ago first;
   b. else, if the busy tasks have reached the team's setting, stop:
      pending work waits for them;
   c. else the oldest pending task (waiting tasks are not pending).
3. **Claim it** before any work:
   `tigerharness journal claim <task-id> --driver <you>`.
   `--driver` is the persona this session runs as; it records who drove.
   The claim is atomic (compare-and-set): it sets `session_ref`, records
   this session's process as `owner` and counts the attempt.
   Re-claiming a task you hold changes nothing. Exit 1: another session
   holds it (sweep again, or stop), the claim cap moved it to
   `blocked`, or this session cannot be identified. Exit 2: `--driver`
   is not on the roster, or see "Billing".
4. **Read and adopt.** Read `task.md`, `next_action`, the tail of
   `progress.md`, and any answer in `questions.md`. Then work as the
   task's `persona`: read its agent file (`.claude/agents/<persona>.md`)
   and its notebook's index (`.claude/agent-memory/<persona>/MEMORY.md`),
   and save what the work teaches it into that notebook.
5. **Work until a stop:** the task is done by its acceptance criteria,
   a blocker needs a person, or a decision needs the Operator. Append to
   `progress.md` as you go.

   Other drives may run beside you. Change a project repo only in your
   own git worktree and branch; commit in the team repo with `git
   commit -F <msg> -- <paths>`; change shared files (notebooks,
   `MEMORY.md`, team lessons) in place, right after reading them, with
   an edit tool that checks the text it replaces, never by rewriting
   the whole file.

   A compaction is not a stop. A long task fills the context and the
   agent compacts it; afterwards, re-read `status.json` and the tail of
   `progress.md` before going on, because the summary is not the
   record. Re-running `claim` is a safe way to confirm you still hold
   the task.
6. **Release, notify, end.** Release the task (below), notify if the
   drive is unattended, and end the drive without sweeping for another
   task: the next drive starts with a fresh context.

## Commands that change a task

- `tigerharness journal release <task-id> --driver <you>` detaches the
  session (clears `session_ref` and `owner`) and records how it stopped:
  - work left: `--next-action "<where to pick up>"`. The task stays
    `in_progress` and idle, and the next drive resumes it.
  - done: `--state done --output <note.md>`. The note is the task
    persona's record of the work, so the gate refuses `done` without
    it. Build it from `progress.md`, `artifacts/` and the worklog rather
    than from the conversation: early work may have been compacted away.
  - blocked: `--state blocked --next-action "<why>"`.
  - parked: `--state needs_input --question <question.md>` (see
    "Questions for the Operator").
- `tigerharness journal step-done --task <task-id> --step <name>
  --output <note.md> [--persona <P>] [--verdict pass|fail|n/a]` files
  one finished step under persona `<P>` (default: the task's persona)
  and adds one line to `progress.md`. It changes no state. Use it to
  record work another persona did, such as a review.
- `tigerharness journal answer <task-id>` (run by the Operator) moves a
  parked task back to `active/` as idle.
- `tigerharness journal abort <task-id> --reason "<why>"` closes a task
  without finishing it. It refuses while a live session holds the task.
  A task waiting for it never starts by itself after that; the command
  names each one.
- `tigerharness journal after <task-id> [<other-id>...] [--clear]`
  shows or changes what a pending task waits for.

## Review

Before `done`, the work gets one independent reviewer by default.
Independent means the reviewer gets the code and the brief, not your
conclusion, since a reviewer handed the answer tends to agree with it:
use a helper session given the diff, or another vendor through
`tigerharness ask codex <prompt.md>` (read-only). Releases, migrations,
and anything that touches memory, auth or money get three reviewers,
because a miss there is expensive or hard to undo. Record each review
with `step-done --step review --verdict pass|fail|n/a` (add `--persona
<P>` when a roster persona did it), fix what it finds, and name the
reviews in the done note.

## Questions for the Operator

Decide what you can. When the task's `autonomy` is `judgement`, make
the call yourself and log it as a `Decision:` line in `progress.md`.
Park only a decision that belongs to the Operator (scope, priority,
anything irreversible), or any judgment call when `autonomy` is `ask`.

To park, write the question to a file, run
`release --state needs_input --question <file>`, notify, and end the
drive. Do not wait in the session for a reply: an unattended drive has
nobody watching, and the rest of the queue would wait with you. The
task moves to `needs_input/` and the question is added to
`questions.md`; the Operator answers there and runs `journal answer`.
When you resume, read the `**Answer:**` in `questions.md` first.

## Notify

When a drive is unattended (the drive timer, or a session left to run
on its own), tell the Operator when a task is done, blocked, or needs
input: `tigerharness notify text "<message>" --task <task-id>` (the
`slack-notify` skill), so the message lands in the task's origin thread
when it has one (`release` prints it). Say the task id, the outcome, and
what you need. Questions themselves go through `needs_input/` and
`journal answer`, not a Slack reply: Slack is send-only, and nothing reads
a reply there. Without Slack, the `needs_input/` folder is the signal.

## Billing

An unattended drive is only worth running on the subscription. Inside
the drive timer, `journal claim` refuses with exit 2, leaving the task
as it was, when the session would not run on it: `claude auth status`
shows another login, an API key, profile, provider switch or Console key
overrides it, or something cannot be checked. The refusal writes
`journal/.billing-refused`, so the timer starts no drive for a day and
tells the Operator. Stop and report it; fixing it is the Operator's call.
"""
