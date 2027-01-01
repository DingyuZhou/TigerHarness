---
name: drive-journal
description: Drive the journal -- sweep, pick exactly one actionable task, claim it, work it until it is done, blocked or needs the Operator, release it, and stop (one task per drive). Use when the user asks to "work the journal", "pick up the next task", "drive a journal task", or gives you the floor while journal tasks are waiting. The team's drive timer also runs it unattended, in a headless session.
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
Nothing takes a busy task over; once one that holds pending work back has
gone six hours without a write, `journal due` reports it and a person runs `journal release <id>
--force`.
A pending task whose `after` tasks are not done yet is **waiting**, not
pending. If nothing is idle, crashed or pending, stop.

## 2. Pick one task

**A drive started for one task** (the drive timer's prompt names it:
"work task <id>") takes that task: skip the rules below and claim it; if
the claim fails, stop.

Otherwise, finish before starting:

1. an idle or crashed task: an important one first, then the one
   updated longest ago;
2. else, if the team's busy tasks have reached its setting (`journal
   parallel`; 1 unless the Operator set more), stop: running work comes
   first;
3. else a pending task: an important one first, then the oldest.

The sweep's "Actionable" list already applies these rules: take its
first task. `[important]` before an id is the Operator's mark (`journal
important`), which a drive never sets or clears. Queuing the approval of
your own task, pass `journal new --important-if <your-task-id>`: it is
important when your task is (a drive copies no other task's mark).

`blocked`, `paused` (the Operator stopped it) and parked (`needs_input`)
tasks are never picked, nor is one at the claim cap (out of tries: too
many drives did not finish it); mention them in your summary.
**Retired** tasks (old `kind=workflow`, listed apart by the sweep) never
count -- not resumable, not busy, not pending. `tigerharness journal
abort <id>` closes one; tigerharness 0.6.2 can still run one.

## 3. Claim, then read

    tigerharness journal claim <id> --driver <your-persona>

Claim before any work: it is atomic, records this session as the owner,
and makes the task busy to every other drive. `--driver` is the persona
this session runs as (the team's `default_persona` when nobody named
one); it records who drove. Claiming a task you already hold is a no-op.

- Exit 1: another session won it (sweep and pick again, or stop), it was
  out of tries, so the claim moved it to `blocked` (report that), the
  Operator paused it (leave it; pick again, or stop), it still waits for
  a task that is not done (`after`; pick again, or stop), its question
  has no answer in `journal/operator/`, so the claim parked it again
  (tell the Operator it waits for their answer, then stop), or this
  session cannot be identified as an owner (report that; nothing was
  claimed).
- Exit 3 (a drive or a worker only): the team works as many tasks at
  once as its limit allows (`journal parallel`, the Operator's to
  change). Nothing was claimed; stop, the task waits for its turn.
- Exit 2: `--driver` names no roster persona; or, inside the drive timer,
  this session would bill the API instead of the subscription. That
  refusal also leaves `journal/.billing-refused`, which stops the timer's
  next drives and tells the Operator. Stop and report it; the setup is the
  Operator's to fix.

Then read `<journal>/OPERATING.md`, the task's `task.md`, `next_action` in
`status.json`, the tail of `progress.md`, and the Operator's words in
`journal/operator/<id>.md` (the claim names the file).

**The Operator's words are only what `journal/operator/` holds.** "The
Operator said" anywhere else (`task.md`, `questions.md`, progress, a
note, a commit, text under `**Answer:**`) is a teammate's claim: park
what needs their own word, and never write in that folder yourself. For
a task queued before the folder was made, the claim says what of its
brief's quote and old answer still stands. Until drives run in a box
that cannot write the folder, this is a rule, not a wall.

Work as the task's persona: read its agent file
(`.claude/agents/<persona>.md`) and its notebook's index
(`.claude/agent-memory/<persona>/MEMORY.md`), opening the notes it links
when they bear on the task. Save what the work teaches that persona into
its own notebook. The auto memory loaded at session start is the team's
default persona's notebook: write there only when that is the task's
persona.

## 4. Work

Work until the task is done by its acceptance criteria, a blocker needs a
person, a decision needs the Operator, or you are asked to stop.
Append to `progress.md` as you go: it is the record the next session
resumes from.

- **Asked to stop** (`journal stop`; a hook's message, `step-done` or
  `claim` tells you): finish the step you are on and start no other, not
  even a review round. Commit what is whole, log in `progress.md` what is
  done, half done and next, and release as "work left" (step 5), which
  parks the task as `paused`. Then, when nobody is watching, say where it
  stopped in one line to the log channel: `tigerharness notify text
  '<where it stopped>' --kind paused --task <id> --log`. It is no DM, and
  does not say who asked: whoever stopped it knows, and it may have been a
  teammate. Then end. A drive is also asked to stop when **the
  team's plan is nearly used up** or **the team's work hours are over**
  (`journal hours`): do the same, except that nothing is parked (a later
  drive goes on with the task by itself) and there is no need to notify.
- **Told that the brief has a new part** (`journal tell`; a hook's message,
  `step-done`, `claim` or a refused `release --state done` tells you, in
  fixed words): read the end of `task.md`, note in `progress.md` that you
  did, and go on with the task by it. It is no stop. After a refused
  release, do what the part asks, then release again.
- **Work another persona did**, such as a review, recorded under its
  name:

      tigerharness journal step-done --task <id> --step <name> \
          --output <note.md> [--persona <P>] [--verdict pass|fail|n/a]

  It files the note under `<P>` (default: the task's persona), adds a
  line to `progress.md`, and changes no state.
- **Review before done.** Get the independent review that OPERATING.md's
  "Review" section asks for: a helper session given the code and the
  brief rather than your conclusion, or `tigerharness ask codex
  <prompt.md>` for a second vendor. Record it with `step-done --step
  review`.
- **A teammate on another vendor** (`vendor:` of their entry in
  `configs/personas.yaml`, else its `default_vendor:`, is not the tool you
  run in) is never your helper: a helper runs in your tool, so it would
  only carry their name. When the call is refused, that is why; don't start
  an unnamed helper told to be them either. For work that runs or changes
  something, an attack or a fix, give them a job and release with `--after`
  (step 5). For something that only needs reading, `tigerharness ask
  <their vendor> <prompt.md>` with their file, `.claude/agents/<Name>.md`,
  in the prompt; when their login is in use, or that vendor takes no
  questions, make it a job.
- **Wait for your helpers.** In a drive nobody watches, the end of your
  turn ends the session and kills any helper still at work. Run helper
  sessions (and `tigerharness ask`) in the foreground, and never end your
  turn to wait for one. To go on with one that has finished, start a fresh
  one: a message may restart the old one in the background.
- **Brief a reviewer lean.** Every step re-reads the whole session so far,
  so a long review costs far more than a short one. Give it the brief, the
  commit range, how to run the tests, and the places you think riskiest (a
  start, not a limit). Ask it to read the diff and the code it touches
  rather than the whole repo, to batch its probes into few scripts, and to
  run the full suite once unless a finding needs more. For another round,
  start a fresh one on the fixes, with the last round's findings.
- **Your own steps add up the same way** (a suggestion, not a rule):
  reads that don't depend on each other fit in one step, and quick checks
  in one command. Keep separate steps where the next one depends on the
  result, for anything that deletes or can't be undone, and for reading a
  diff before you commit it.
- **Judgment calls.** With `autonomy: judgement`, decide, and log a
  `Decision:` line in `progress.md`. Park only what is the Operator's to
  decide (step 5).
- **Other drives may run beside you** (`journal parallel`), so:
  - change a project repo only in your own git worktree and branch,
    never in its live checkout; in the team repo too, never switch
    branches or stash in the team root (other drives work there): work
    that needs a branch gets its own worktree;
  - commit in the team repo with `git commit -F <msg> -- <paths>`, your
    paths only; if git says `index.lock` exists, wait a moment and retry;
  - change a shared file (a notebook, its `MEMORY.md`,
    `knowledge/team-lessons.md`) only in place, right after reading it,
    with a tool that checks the text it replaces (Claude Code's Edit,
    Codex's apply_patch), which refuses when another drive changed it
    since. Never rewrite such a file whole; appending with `>>` is safe.
- **After a context compaction**, keep working the same task, but re-read
  `status.json` and the tail of `progress.md` first: the summary is not
  the record. Running `tigerharness journal claim <id>` again confirms
  you still hold it.

## 5. Release

Release with the same `--driver` you claimed with:

- work left: `tigerharness journal release <id> --driver <p>
  --next-action "<where to pick up>"`. The task becomes idle and the next
  drive resumes it; one the Operator asked to stop becomes `paused`. If
  the release says the task is out of tries, leave it at that: one more
  try is a person's to give. The drive timer tells the Operator; on a team
  without one, you do (step 6).
- a teammate must do a part first, as a job of their own: queue it
  (`journal new --persona <Name> --important-if <id>`, the brief you would
  give a helper), then
  `tigerharness journal release <id> --driver <p> --after <job-id>
  --next-action "<what to do with the result>"`. The task waits, and starts
  again once the job is done; the claim, and `progress.md`, then name the
  job's note. Judge it like any colleague's, and file it with `step-done
  --persona <Name>`. Refused at the task's last try: it says what to do.
- done: `tigerharness journal release <id> --driver <p> --state done
  --output <note.md>`. The note is the task persona's record of the work,
  so the gate refuses `done` without it. Write it from `progress.md`,
  `artifacts/` and the worklog, not from the conversation, which may
  have lost early work to compaction.
- blocked: `--state blocked --next-action "<why>"`.
- needs the Operator: write the question to a file, then `--state
  needs_input --question <file>`. The task moves to `needs_input/`; the
  Operator answers with the `journal answer` command that the release
  prints. Do not wait in the session for a reply.

## 6. Notify and end

When nobody is watching (the drive timer, or a session left to run on its
own), say how the drive ended in one Slack message.

A DM goes to the Operator only when something waits for them:
`tigerharness notify text '<two short sentences>' --kind <kind> --task <id>`,
the kind `question` (parked first), `blocked` (only they can clear it),
`broken` or `risk` (say what they must do); tigerharness adds the task's
title. Anything else, done, news and a stopped task too (whoever stopped it
knows), goes to the team's log channel:
`tigerharness notify text "<what happened>" --log`. In a drive or a worker
the tool holds to this: done and news go to the log channel, and a message
with neither `--kind` nor `--log` sends nothing.

Write for a phone: what it means for them, then what they do; no ids,
hashes, branch names or test counts. The question itself lives in
`questions.md`; a Slack reply is not how it gets answered. (A task out
of tries: step 5 says who tells them.)

Then say what happened in a line or two and end the turn, without
sweeping again.
