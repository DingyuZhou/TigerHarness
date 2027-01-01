# journal

## At a glance
- **What:** the journal backend's concepts + task lifecycle — `kind=task`
  (one assigned persona), scheduled → driven → done on the subscription
  rail.
- **When you need it:** the big picture and the task lifecycle, and what
  a drive records for each persona ([The worklog](#the-worklog)), and how
  to stop, pause or resume a running task
  ([Stopping a task](#stopping-a-task)) or give it more words
  ([More words for a task](#more-words-for-a-task)). For rails/billing + `status.json` see [subscription-backend.md](subscription-backend.md);
  for crash/idle resume see [journal-instant-resume.md](journal-instant-resume.md);
  for an old journal's `kind=workflow` tasks see
  [Retired workflow tasks](#retired-workflow-tasks).
- **Must-not-miss:** any session may drive, a phone (Remote Control) one included.
  The one guard is billing: `journal due`, and `claim` inside the drive
  timer's unit, refuse when a session would bill the API
  ([drive-timer.md](drive-timer.md#billing-guard)). Never hand-write
  `worklog/`: the gates stamp each note with its persona.

## What it does

Runs agent work through agent sessions (Claude Code, or Codex for a
persona on that vendor) so the work counts against a monthly
subscription instead of per-token API billing. Durable state lives on
disk in a `journal/` folder; the `drive-journal` skill, started by a
person, a phone session or the drive timer, works one task per drive.

See [`subscription-backend.md`](subscription-backend.md) for the design
(the billing rule, the claim lease, one task per drive, the
`OPERATING.md` protocol).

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
Driver (`drive-journal` skill: your session, a phone session, or the drive timer's)
  1. Lazy sweep of active/ (plain Python, no model call)
       - archive done/ tasks
       - classify in_progress as idle/busy/crashed via the `session_ref` attach signal and whether the claiming process (`owner`) still runs; see docs/journal-instant-resume.md
       - summarise actionable counts in-session
       - list pending tasks that wait for another (`after`) apart, as waiting
       - cheap no-op fast path: if all in_progress are busy and nothing is idle/crashed/pending, stop immediately (a frequent loop is meant to no-op here)
  2. Pick ONE actionable task (finish-before-start: resumable in_progress first; a pending one waits while the team's busy tasks fill its setting, `journal parallel`) and work it until done / blocked / needs input; a drive the timer started for a named task takes that task
       - reads OPERATING.md; claims via `journal claim` (in a drive: `--driver <persona>`), which records this session's process as the owner
       - appends progress.md as it goes
       - updates status.json through claim / release (state, owner, sessions, next_action)
       - context pressure is not a stop reason: the agent compacts on its own; afterwards re-read status.json and progress.md
  3. End the drive: one task per drive; the next drive (drive timer, /loop, a person) picks the next task
```

**Several tasks at once.** A team works on one task at a time unless the
Operator raises its setting, `tigerharness journal parallel N`
(`journal/board.json`, 1 to 64). The drive timer then runs up to N drives,
each on its own task, inside the computer's drive limit; a task made with
`--after <id>` waits until that task is done. The rules, the shared-file
safety and the upgrade are in
[drive-timer.md](drive-timer.md#several-tasks-at-once).

## Folder layout

```
<journal>/
  OPERATING.md                # vendor-neutral protocol (installed by scaffolder)
  board.json                  # the team's setting, {"parallel_tasks": N}; absent means 1
  usage-lines.json            # the team's own usage lines, {"5-hour": 40, "weekly": 75}, either alone; absent means the computer's line
  daily-share.json            # how much of the plan's weekly limit the team may use a day, {"percent_a_day": 10} (`journal usage --daily`); absent means no share
  work-hours.json             # when the team's unattended work may run (`journal hours`); absent means at any time
  active/
    <task-id>/
      task.md                 # the PRD verbatim, and at its end what `journal tell` added
      status.json             # the state machine (single source of truth)
      progress.md             # append-only log, human + AI readable
      worklog/                # persona-stamped work notes (written only by the gates)
      artifacts/              # whatever the task produces
      .done-by.json           # which session released it as done (for the board watch)
      cost.json               # what each claim's session used, counted at its release (`journal cost`)
      important.json          # the important mark: the board takes the task first (`journal important`)
  done/
    <task-id>/                # finished tasks moved here by the next drive-journal sweep
                              # (or straight away by `journal abort`)
  needs_input/
    <task-id>/                # tasks PARKED on an Operator question (questions.md);
                              # out of the actionable queue until `journal answer <id>`
                              # moves them back to active/. See journal-operator-questions.md
  operator/
    <task-id>.md              # the Operator's words: their answers (with the question's
                              # sha256) and a brief's verbatim quote; written only by
                              # `journal answer`, `journal new` and `journal tell` run
                              # outside a drive
    grandfathered.txt         # tasks queued before the folder was made
  .brief-news-<task-id>.json  # the session at work on the task has not heard of its brief's
                              # new part yet (`journal tell`); gone once it has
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
- `slug` — `slugify(--slug, else --title, else the first H1 of the PRD, max=40)` (ASCII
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

Journal root resolution priority:

1. `--journal-dir <dir>`, before or after the verb
   (`tigerharness journal list --journal-dir <dir>`)
2. `TIGERHARNESS_JOURNAL_DIR` (env override)
3. `<cwd>/journal/` if cwd has `configs/personas.yaml`
   (the convention scaffolded by `tigerharness init`)
4. `$XDG_STATE_HOME/tigerharness-journal`
5. `~/.local/state/tigerharness-journal`

**Scheduling never falls back silently.** The XDG fallback (4/5) is
for *inspecting* a personal journal: `journal new` refuses to run from a
non-team cwd without an explicit `--journal-dir` or
`$TIGERHARNESS_JOURNAL_DIR` (exit 2, and the error names the cwd and the
fix). A team-scheduled task can only land
in that team's own `journal/`; this is what prevents the
misplaced-task class (a task scheduled from the wrong directory
silently landing in the per-user state dir). Every scaffolded task
also records a `journal_root` provenance field (see status.json
schema); `journal sweep` flags any task whose recorded root doesn't
match where it sits as **MISPLACED**, and reports pre-provenance
tasks as placement-unknown rather than guessing.

**Moving a misplaced task.** If a task landed in the wrong journal,
move it while it is detached (no live session): stop any drive, then
`mv <wrong-journal>/active/<task-id> <team-journal>/active/`, and set
`journal_root` in its `status.json` to the team's journal path, or every
sweep lists it as MISPLACED.

**Scheduling from a phone session.** A Remote Control session queues a
big ask with the same `journal new --kind task` a terminal uses (the
journal-new skill's "Stay lean" section). There is no separate inbox, and
[tasks that repeat](#tasks-that-repeat) have a command of their own: nothing
reads 0.6.x's `journal/deferred/` and `journal/schedule/` any more, and what a
team does with what is in them is in
[upgrading.md](upgrading.md#1-stop-drives-and-drain-the-journal).

**Scheduling starts nothing.** `journal new` and `answer` only write the
queue. To have queued work driven while nobody is at the keyboard,
install the [drive timer](drive-timer.md): its watcher checks the queue as
soon as a task lands or an answer comes back.

## Team-level defaults (`configs/personas.yaml`)

A team's `personas.yaml` carries two optional knobs that make the
scaffolder less typey:

- **`default_persona: <name>`** -- used by
  `journal new --kind task` when `--persona` is omitted. The first
  persona that `tigerharness init` adds becomes the default
  automatically; edit later as the team grows. A `default_persona:`
  that names a persona missing from disk is rejected at
  `journal new` time with a clear error pointing at the yaml, and so is
  a `--persona` that is not on the roster.
- **Persona `aliases:` per entry** -- a list of alternate names
  (case- and separator-insensitive) that resolve to the canonical
  persona. Matches the personas registry's alias rules. Examples on a team:

  ```yaml
  default_persona: Ayako
  personas:
    - name: Kogure
      aliases: [Mumu, Kogure-senpai, 木暮]
  ```

  Then `default_persona: Mumu` would resolve to Kogure,
  `journal new --persona Mumu` gives Kogure the task, and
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
# many drives gets no more until a person decides. Default 5.
tigerharness journal new \
    --prd brief.md \
    --persona Mitsui \
    --max-sessions 8

# --autonomy says what a drive does with a judgment call: `ask` (the
# default) parks it for the Operator; `judgement` lets the drive decide
# and log it as a `Decision:` line in progress.md.
tigerharness journal new --prd brief.md --autonomy judgement

# A task that builds on another: it starts only once that task is done
# (and was not aborted). Repeat --after for several; each must be a task
# of this journal. `journal after` shows, sets or clears the list of a
# pending task (--clear works on any task in active/); a claim drops it.
tigerharness journal new --prd brief.md --after <task-id>
tigerharness journal after <task-id>
tigerharness journal after <task-id> <other-id>
tigerharness journal after <task-id> --clear

# A task at work that needs a teammate's job first: queue the job, then
# let go of the task until the job is done. It goes back to `pending` and
# waits; the claim that starts it again says where the job's note is, and
# writes that into the task's progress.md. Only from the session that
# holds the task, and not at its last try. A stop that was asked for still
# pauses it; `journal resume` puts it back to waiting.
tigerharness journal new --prd job.md --persona Kogure
tigerharness journal release <task-id> --after <job-id> \
    --next-action "<what to do with the result>"

# An important task: the board takes it before the others (started tasks
# are still finished first, and waits still hold). `journal list` shows
# it in an IMPORTANT column (`yes`, or `copied` for a copy), the sweep as
# `[important]` before the id.
# Which task goes first is the Operator's call: a drive may not mark or
# clear one. --important-if marks a new task when a task it names is
# marked: `journal final-check` passes it for each task it checks, and a
# drive queuing the approval of its own task passes its id (in a drive,
# only its own task's mark is copied, and only one a person set).
tigerharness journal new --prd brief.md --important
tigerharness journal important <task-id>
tigerharness journal important <task-id> --clear
tigerharness journal new --prd brief.md --important-if <task-id>

# Queue the final check of finished tasks (done, blocked or waiting for
# you): one task, for the team's default persona (or --persona), whose
# brief names them in fixed words. Its id ends in
# final-check-of-finished-tasks-<hex>. Nothing asks for it since
# 2026-12-24 (the board watch did): run it when you want one.
tigerharness journal final-check <task-id> [<task-id> ...]

# How many of this team's tasks are worked on at once: show, or set
# (1 to 64; default 1). It takes effect at the next check. Set it in the
# team root or with --journal-dir: elsewhere it is refused. A drive does
# not set it (the command refuses in a drive; a seat belt, not a lock).
tigerharness journal parallel
tigerharness journal parallel 2

# This team's own usage lines: the percent of the Claude plan's 5-hour and
# weekly limits at which its drives pause. Show both, and where each comes
# from; set either or both (1 to 100); `none` drops one, so the computer's
# line (`drive-timer usage`) counts again. Set them in the team root or
# with --journal-dir: elsewhere it is refused. A drive does not set them
# (the command refuses in a drive; a seat belt, not a lock).
# `--daily` spreads the work over the plan's week: N percent of the weekly
# limit for each day of it so far; `none` turns it off. Give it to the team
# that should let another go first (docs/drive-timer.md, "A daily share").
tigerharness journal usage
tigerharness journal usage --five-hour 40 --weekly 75
tigerharness journal usage --five-hour none
tigerharness journal usage --daily 10

# When this team's unattended work may run, by the computer's clock and
# time zone: show, or set. Days count for the times after them; no days:
# every day. `none`: at any time. `--anyway`: work now, this once, until
# the hours next begin. Set them where you set the usage lines; a drive
# does not (docs/drive-timer.md, "Work hours").
tigerharness journal hours
tigerharness journal hours mon-fri 22:00-07:00 sat,sun 00:00-24:00
tigerharness journal hours --anyway

# What each task worked on lately cost (money at API prices, turns, time),
# the costliest first: "What a task cost", below. Reads only.
tigerharness journal cost
tigerharness journal cost --days 30

# Quick read-only inspect (no archives, no flags). `list` shows the tasks
# in active/ and needs_input/; a pending one as `waiting` while a task it
# waits for is not done, and one with no claims left as `out of tries`.
# Where they read the per-user journal (outside a team folder, and no
# other named: "Journal root resolution"), `list`, `due` and `sweep` say so.
tigerharness journal list
tigerharness journal list --format json
tigerharness journal status <task-id>
# When a task's persona has a `vendor:` of its own in configs/personas.yaml,
# another than the team's, `list` (a TOOL column), `status` (a note on
# stderr) and `sweep` name that vendor's tool, or say why no tool can take
# the task; the JSON of `list` and `sweep` then has a `tools` key. Only a
# session of that tool can claim such a task; the drive timer starts one.
# `sweep` offers a session only what it may claim, and names the others (JSON:
# `not_for_this_session`); a person in a terminal is shown them all.
# `list` and `sweep` also say, by task, why its tool cannot start it (JSON:
# `waits_for_tool`), as the drive timer's last check found within the hour.

# Put a blocked task back in the queue, once whatever blocked it is
# cleared, or give one that is out of tries (at its claim cap) one more.
tigerharness journal release <task-id> --next-action "<what changed>"

# The lazy sweep -- side-effecting: archives `done` tasks, classifies
# the rest (waiting tasks listed apart, with what they wait for), prints
# a summary. The `drive-journal` skill calls this as
# its first action, but you can also run it ad-hoc.
tigerharness journal sweep
tigerharness journal sweep --format json

# Read-only "would a drive claim a task now?" check, the drive timer's
# gate: exit 0 work is due, 10 nothing is (or every drive slot on the
# computer is in use, or the Claude plan is used to the team's usage line,
# or it is outside the team's work hours), 255 something needs a person: the journal or a
# task entry is unreadable or invalid, a session here would bill the API,
# the drive limit file, a usage line, the work hours or the team's setting is broken,
# pending work is held back by a busy task unwritten for six hours, or
# nothing is due or pending and a task waits for one that will never be
# done (docs/drive-timer.md). With a teammate on another vendor it asks
# this by vendor: 0 when one's tasks can start, 255 only when none can; the
# JSON then has `startable` and `by_vendor` too.
tigerharness journal due
tigerharness journal due --format json

# --driver names the persona this drive runs as (resolved through the
# roster and its aliases; an unknown name is refused): claim writes its
# "I drove this" worklog trace and release's done gate files the work
# note. When a persona has a `vendor:` of its own in configs/personas.yaml,
# claim refuses a session of another vendor than the task's persona works on
# (exit 1, nothing written); without such a line any session takes any task,
# and a claim with no agent session above it is never refused so. claim holds the task's lock while it reads, checks and writes,
# and records this session's process and session id as the owner; it
# refuses a task another live (or uncheckable) session holds, succeeds
# without change on one this session already holds, blocks one at its
# max_sessions cap, and refuses outright when this session cannot be
# identified (no readable /proc).
tigerharness journal claim <task-id> --driver Ayako
# Inside the drive timer's unit or a worker server (TIGERHARNESS_DRIVE_UNIT
# or TIGERHARNESS_WORKER_UNIT set), claim also refuses with exit 2,
# changing nothing, when a session would bill the API, and with exit 3
# while workers and drives already work as many tasks as `journal
# parallel` allows (a task your own session claimed does not count).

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

# More words for a task that is queued or at work: they go to the end of
# its brief, and the session at work on it, if there is one, is told once
# to read them. `-` reads them from stdin. See "More words for a task".
tigerharness journal tell <task-id> --note more.md
tigerharness journal tell <task-id> --note more.md --by Ayako
tigerharness journal tell <task-id> --note more.md --operator-words

# Stop one task and leave the others alone: its session finishes its step
# and the task is paused. --now ends the drive at once. resume lets the
# next drive go on with it. See "Stopping a task".
tigerharness journal stop <task-id>
tigerharness journal stop <task-id> --now
tigerharness journal resume <task-id>
# A caller with a time limit of its own (the lead's helpers check) waits
# at most --wait seconds for another command to finish with the task, and
# --by names who resumed it in progress.md (default: the Operator).
tigerharness journal resume <task-id> --by "the helpers check" --wait 10

# Close a task without finishing it, any kind, from active/ or
# needs_input/: state done, session_ref and owner cleared, a postmortem
# next_action, and the whole folder moved to done/. Refuses a task
# that is already done, and one another live session holds, unless --now
# ends that session's drive first.
tigerharness journal abort <task-id> --reason "superseded"
```

The driver is **skill-only by design**: there is no
`tigerharness journal drive` CLI. A drive is an agent session running the
`drive-journal` skill, either one you start or the
[drive timer](drive-timer.md)'s `claude -p`.

## Tasks that repeat

```bash
tigerharness schedule add weekly-tidy --when "Mon 09:00" \
    --persona Ada --brief tidy.md [--title "..."] [--replace]
tigerharness schedule list
tigerharness schedule show weekly-tidy
tigerharness schedule remove weekly-tidy
tigerharness schedule run weekly-tidy     # queue it now
```

`add` sets up a systemd user timer that puts the same brief on the board each
time, as `journal new` would (with `--autonomy judgement`); a drive or a
worker then works it like any other task. `--when` is a systemd calendar
time in the computer's time zone: `"Mon 09:00"` every Monday, `"09:00"`
every day, `"*-*-01 09:00"` the 1st of each month. `add` prints the next
three times, so a slip shows at once. A time the computer was off for comes
at its next start.

- **One at a time.** While the last task of a schedule is not done (waiting,
  blocked or parked with a question too), its next time is skipped.
- **The brief is copied** into the service file, at most 32 KB. A later change
  of `tidy.md` changes nothing: run `add` again with `--replace`. Words of
  the Operator quoted in it are not kept in `journal/operator/`, so a drive
  takes them for a teammate's.
- **Who sets one up:** the Operator, from a terminal or a session they
  opened. `add` and `remove` refuse in a drive and in a worker (a seat belt,
  not a wall).
- **What you hear:** the team's log channel is told when a schedule is set
  up, changed or removed, and when a time is skipped. A run that cannot
  queue its task sends the Operator a message. One that cannot start at all
  (tigerharness or the team's folder is not where it was) can send nothing:
  `tigerharness units` shows it as FAILED.
- The units are `claude-schedule-<team>.<name>.timer` and `.service`;
  `tigerharness units` lists them, `tigerharness dismiss` removes them with
  the team, and `journalctl --user -u claude-schedule-<team>.<name>` has
  each run. They hold the paths of the team's folder and of its tigerharness:
  before you move the folder, `remove` its schedules and `add` them again
  after; when only tigerharness moves, `add ... --replace` is enough.
- Like the drive timer, it runs while you are logged in, or always once
  `loginctl enable-linger` is on for your user.

## More words for a task

What a task should do can change after it was queued: you decided
something, or a commit it builds on moved. New words for it go to the end
of its brief, and its session works on:

```bash
tigerharness journal tell <task-id> --note more.md
```

To stop a task is something else: the next section.

- **Where they go.** To the end of the task's `task.md`, under a heading
  with the time and whose they are: `--by <who>`, else "a session a person
  opened". What was there stays as it was, byte for byte, and two people
  who tell at the same moment both end up in it.
- **Which tasks.** Any that is in `active/` and not finished: waiting,
  being worked on, paused or blocked. For a finished one, queue a new task;
  one that waits for your answer takes that (`journal answer`).
- **Who hears of it.** With a session at work on the task, that session,
  once, after one of its next tool calls: the stop check tells it in fixed
  words that its brief has a new part, and to read it now. It never passes
  on the words themselves. A helper session inside it is not told. A
  session that is also asked to stop hears that alone, and the next one
  reads the whole brief. With no session at work nothing else happens: the
  next one reads the brief. The command prints which of the two it was. A
  session that ended in the middle of the task and is opened again still
  hears of it.
- **A Codex session** hears it from its own next `journal step-done` or
  `journal claim`, as it does a stop. Those say it to a Claude Code session
  too, when the stop check has not yet, so now and then it hears it twice.
- **No task is finished before its session was told:** `journal release
  --state done` refuses once, and changes nothing, while it was not told of
  a new part. That it read the part, nobody checks.
- **Your own words.** With `--operator-words` the note's "Operator's
  original message (verbatim)" section is kept as yours, in
  `journal/operator/`, by the rules `journal new` has
  ([journal-operator-questions.md](journal-operator-questions.md#where-your-words-live-journaloperator)):
  never from a drive or a worker, and when the quote is unclear the command
  refuses and writes nothing. New words of yours end an OK to land a commit
  that still stands on the task.
- **From a drive or a worker** only the task that session holds itself can
  be told. Work for another task is a new task.

In a team whose stop check is older than this command, a session hears it
as a Codex session does, until `init --refresh` brings the check up to date; the
command says so.

## Stopping a task

A task that is being worked can be stopped before it is done, without
touching any other task. Run these in the team root, or open a session
there on your phone and say "stop task X": the session runs the command,
which prints what happened and what to run next.

| To | Run | What happens |
|---|---|---|
| Stop it safely | `tigerharness journal stop <id>` | Its session finishes the step it is on, logs where it got to and lets go of the task, which is then **paused**. A task no session is on is paused at once. |
| Stop it right now | `tigerharness journal stop <id> --now` | Its drive is ended in the middle of a step, and the task is paused. What is on disk stays, uncommitted edits included. |
| Let it go on | `tigerharness journal resume <id>` | It is back in the queue, and the next free drive goes on with it. While its session has not acted on a stop yet, this calls the stop off. |
| Stop it for good | `tigerharness journal abort <id>` | It is closed and moved to `done/`. With `--now`, a drive working on it is ended first. |

**A paused task** (`"state": "paused"`) stays in `active/`. No drive picks
it or claims it, and it counts as busy to none, so other work goes on. A
task that waits for it (`after`) keeps waiting. `journal list` shows it as
`paused`, and as `stopping` while its session still finishes its step.

**How the session hears of a stop.** `journal stop` writes the time into
the task's `status.json` (`stop_asked`) and returns. Claude Code runs the
team's stop check, `.claude/hooks/stop-check.py`, after every tool call
that worked (a `PostToolUse` hook); once the task its session claimed has
been asked to stop, the check tells the session so, and its helper
sessions too. A command already running, such as a test suite, is heard
out first. `claim` and `step-done` say the same, for a Codex session:
Codex has hooks too, but `init` writes it none yet. A journal the check cannot read after every call
tells the session that it could not read the journal, and to tell the
Operator: one whose `active/` cannot be listed, holds more than 1,000
entries, or more than 4 MiB of task files to read before a stop for the
session's own task is found, or, when that task is not found, a task
file the journal reads but the check does not (another program holds it,
it is a link, or it is over 1 MiB).

The session then releases the task as it does with any work left, and the
journal makes that `paused`. A task it finished instead is done, and the
stop has nothing left to do; one it released as blocked or with a question
is that. And if the session never gets there (it crashes, or meets the
drive's four-hour cap), the task counts as paused from the moment it ends.

**`--now`** ends only a drive the drive timer started, by stopping that
drive's own systemd unit ([drive-timer.md](drive-timer.md#what-the-units-do)),
or a chat of the team's worker server, through `tigerharness worker end`,
which ends that chat and what runs below it, never the server or another
chat ([remote-control.md](remote-control.md#the-worker-server));
it waits until the session is gone, then pauses the task. It holds the
task's lock meanwhile, so no journal command on that task is cut in half.
A session a person opened (a terminal, VS Code, the phone) it never ends,
since that process may be serving other sessions: it asks that one to stop
instead. If such a session is closed or busy with something else,
`tigerharness journal release <id> --force` takes the task from it, and
the task is paused.

**Nothing is reported as a failure.** A stopped drive DMs nobody; the
[status feed](drive-timer.md#the-status-feed) says that it was stopped. A
session that stops on request tells the Operator itself, and the feed then
says how to resume the task.

**`release` is not a way to stop a task.** It only lets go of one, so from
any session but the one at work it is refused while that session runs: a
second session would start beside it. `tigerharness journal release <id>
--force` is for a person who has checked that the session has moved on to
something else. With a stop asked for, that too leaves the task paused.

**Drives also stop by themselves** when the Claude plan reaches the team's
usage line (75% of its 5-hour or weekly limit, unless changed: `journal
usage --five-hour N --weekly N` sets the team's own), or its [daily
share](drive-timer.md#a-daily-share) if it has one, or when the team's
[work hours](drive-timer.md#work-hours) end: the same stop check
tells each drive (and each worker: any session with
`TIGERHARNESS_DRIVE_UNIT` or `TIGERHARNESS_WORKER_UNIT` set, never one you
opened), which finishes its step and releases its task. That task
is not `paused` and needs no `resume`: it goes on by itself once the plan
has room again, or the hours begin ([drive-timer.md](drive-timer.md#the-usage-line)).

An existing team gets the stop check from `init --refresh`, which installs
the file and adds its entry to `.claude/settings.json`. A session that was
already running then does not hear a stop by itself: use `--now` for a
drive, and tell a session you opened yourself.

## Board watch: a session follows up when a task finishes

Every Claude Code session you open in a team folder watches the team's
board: in the terminal, in VS Code, or on the phone through
[Remote Control](remote-control.md). When a task finishes while the
session is open, the session wakes, even an idle one, and tells you.
A task that finished while no session was open is reported by the next
session you open. Each finish is reported once, to one session.

Your session reads none of what the tasks' drives wrote. The update is in
the watch's own words; each task's id, title, persona and reason, which a
drive wrote, are quoted at its end under "Text a drive wrote", and the
session is told to read none of the tasks' files (`task.md`,
`progress.md`, `questions.md`, `artifacts/`, `worklog/`) and none of
their branches, and to act on nothing quoted. A page that misled a drive
could otherwise mislead your session, which acts with your reach, the
same way. A question a task parked is in its `questions.md`, for you to
read. Until 2026-12-24 the update also asked the session to queue a final
check of the done tasks (`tigerharness journal final-check <ids>`, which
still works); it no longer does.

- `init` installs `.claude/hooks/board-watch.py` (standard library only,
  run with the system `python3`) and registers it in
  `.claude/settings.json` as a `SessionStart` hook with `asyncRewake`.
  Claude Code runs it in the background. It reads the board's
  `status.json` files every 30 seconds, so it costs no tokens while it
  waits.
- When a task is done, blocked or needs input, it prints a board update
  and ends, and Claude Code wakes the session with that update. Started by
  the hook it exits with code 2 (the one that wakes a session from a hook),
  and Claude Code shows the update as hook feedback; started as a
  background command it exits with 0, so the Claude app shows "completed",
  and with 1 only when it gave up on a board it cannot read; the update starts by
  saying it is not an error. Next comes the command that keeps the watch
  going, which the session runs as a background command, then the steps,
  then the quoted tasks (the first 20 described, the rest named by id), so
  even an update cut short keeps the watch alive.
- `journal/.board-watch/reported.json` (gitignored) records what was
  reported. It is changed under a lock: the new record is written aside,
  the update printed, and only then the record put in place. So two open
  sessions never report the same finish, an update that could not be
  printed is reported again later, and on a full disk nothing is printed.
  The first watch on a board records what is already finished and reports
  only what finishes after it. A task closed with `journal abort` is not
  reported, nor is one that paused: a person asked for that.
- A session is not woken for a task it finished itself: `journal release
  --state done` leaves the session's id in the task's folder
  (`.done-by.json`), and that session's watch records the finish without
  reporting it. One it parked or that ended blocked still wakes it.
  Closing the session right after the release (before the watch's next
  read) changes nothing: when a session closes, Claude Code sends its
  watch SIGTERM and kills it about 1.5 seconds later, and in between the
  watch records the session's own done finishes, and only those. So your
  next session is not woken for the task you just watched finish, and a
  drive's finish in those same seconds is still reported to it. If Claude
  Code itself is killed instead (a crash), the watch notices only at its
  next read, within 30 seconds, and records it then: a session opened in
  between may still hear of it.
- One watch runs per session. A second one for the same session (after
  `/compact`, say) waits two polls for the first, then says the session
  is "already watching" and exits: nothing to do. A watch
  ends when its session ends, so a session that crashed leaves no watch
  behind to take the next report, and a session resumed right after the
  crash takes the watch over at the old watch's next poll.
- A team with no `journal/` yet is watched from its first `journal new`;
  the watch never creates the folder, and it never changes a task.
- It also tells a session when the team's Slack notices stop getting
  through, which Slack cannot: when `journal/.notify_health.json` counts
  three failed sends in a row ([notify.md](notify.md#when-nothing-arrives)),
  once, and once more when a send gets through again. The session tells
  the Operator there. `journal/.board-watch/notify.json` records the
  alert, the same way as finishes, so one session hears each. The alert
  names the kind of error only (`POST chat.postMessage: TimeoutError`):
  the rest of it can quote whatever answered in Slack's place, and the
  session reads an update as the watch's own words.
- It also tells a session when no worker of the team is open while work
  waits ([remote-control.md](remote-control.md#the-worker-server)): the
  drive check leaves a note in `journal/.board-watch/`, one session's watch
  takes it, and that session opens a worker and tells you nothing. A DM asks
  you to open one only when no session took the note by a later check (two
  minutes at least), or one did and no worker is open 15 minutes later.
- If it cannot read the board or save its record ten times in a row
  (about five minutes; a full disk, say), it stops and wakes the session
  to say so. A tray it cannot list counts as a failed read, never as an
  empty tray; so does a file or a dangling link where `journal/` should
  be, never as a team with no journal yet.
- Drives can write the journal, so the watch reads each file in it
  without following a symlink in its last name or waiting on a FIFO, and
  at most 1 MiB of it (4 MiB of its own `reported.json`); anything else
  counts as unreadable. `journal/` and `journal/.board-watch/` must be
  folders, not symlinks (a bind mount works; a tray such as `active/` may
  be a link): the watch opens its folder once per read and writes,
  renames and deletes only through that open folder, so a link swapped
  in meanwhile moves nothing elsewhere. A read waits at most 10 seconds
  for another watch's lock on the record, so a lock held for good counts
  as a failed read too.
- In a phone session Claude Code stops a background command at a time
  limit: ten minutes unless the command asks for more, two hours at
  most. When it stops one that had the longest, its notice says not to
  start it again. So there the update asks for 100 minutes, and a watch
  started that way ends itself after 1.5 hours, before Claude Code would
  stop it, saying it "ended itself": the session starts a fresh one and
  says no more than "Nothing new on the board." (Claude Code wants a
  line after each turn). Should Claude Code stop it first (it could not
  end itself), the limit it had was not the longest, so Claude Code's
  notice says to start it again with a longer one, and to tell you.
  (`BASH_MAX_TIMEOUT_MS` in Claude Code's settings raises the two hours,
  and the foreground limit with them; the watch still ends after 1.5
  hours.)
- It does not run where nobody is: `claude -p` sessions (drive-timer
  drives, `tigerharness ask`), a session with `TIGERHARNESS_DRIVE_UNIT` or
  `TIGERHARNESS_WORKER_UNIT` set to anything (a drive, a worker), or
  outside a team folder.
- Claude Code ends an `asyncRewake` hook at its `timeout`, 86400 seconds
  in the entry. A watch with nothing to report ends ten minutes before
  that and asks the session to start a fresh one.
- It is a Claude Code hook: other agents' sessions do not run it.

An existing team gets the watch from `init --refresh`: it installs the
file and adds the entry to `.claude/settings.json`, keeping the rest of
that file (a team with no such file gets one holding just this entry).
When it cannot merge that file (a symlink, not a JSON object,
or an odd `"hooks"` shape), it leaves the file alone and prints the
entry to add under `"hooks"` -> `"SessionStart"`.

To turn the watch off for the team, add
`"TIGERHARNESS_BOARD_WATCH": "0"` to the `"env"` block of
`.claude/settings.json` (or of `.claude/settings.local.json`, for your
machine only). Claude Code passes that block to hooks, so the watch sees
it, and a refresh then does not add the entry back. To skip it for one
session, start Claude Code with `TIGERHARNESS_BOARD_WATCH=0` in its
environment.

## What a task cost

`tigerharness journal cost [--days N]` lists the tasks worked on in the
last N days (7 unless you say), each with its whole cost since it began,
the costliest first: money, the model's turns, and how long sessions
worked on it. A release also prints its
task's cost, and one that marks a task done writes it at the end of the
done note:

```
Cost: about $6.10 at API prices, not a bill; 59 model turns in 22 min.
```

- **Not a bill, nor a share of your plan.** A team on a plan pays
  the plan. How much of it one task used cannot be measured: your own
  sessions and other tasks draw on the same plan. The dollars are what the
  same work would cost at Anthropic's API prices, so that tasks can be
  compared.
- **Counted by the AI vendor's adapter** ([vendors.md](vendors.md)), for Claude
  from Claude Code's own transcripts
  (`~/.claude/projects/`, or `$CLAUDE_CONFIG_DIR/projects/`): what the
  session that claimed the task, and its helpers, used between the claim
  and the release, the same for a drive, a worker and a chat. In a chat,
  whatever else you talked about meanwhile counts too. Not counted:
  `tigerharness ask` (a session of its own), a Codex session,
  what is said after the release, and a worker's turns between two tasks.
  A release keeps the count in the task's `cost.json`, since Claude Code
  deletes old transcripts; a claim that ended without one (a crash, an
  abort) is counted from the transcripts while they last. "At least" says
  that a part could not be counted.
- **Prices** are a table in the adapter, `vendors/claude/cost.py`. A model that is
  not in it is named in the cost ("without claude-..."), until its row is
  added.
- **It never stops a release.** When a cost cannot be counted, the log says
  why and the release goes on. Tasks finished before tigerharness counted
  are only given as a number under the list.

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
  before any state change, so the task stays resumable. The command adds
  the task's cost as the note's last line ([What a task
  cost](#what-a-task-cost)).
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
task_id: "<id>"
kind: "task"             # "workflow" on entries an older version wrote
persona: "Rukawa"        # stamped by code
role: "driver"           # the driver's note only
step: "<drive | task-work | the step-done --step name>"
objective: "<one line>"
verdict: "pass"          # step-done only, optional: pass | fail | n/a
reason: "new"            # the driver's note only: new | resume | rescue
started_at: "..."        # or ended_at
---
<what was done, decided, produced>
```

The frontmatter is one `key: <JSON value>` line per field, a subset of
YAML that the standard library's `json` reads, so the journal needs no
PyYAML. `NNNN` is the next free number. A note is never overwritten: a
writer that finds its name taken moves on to the next number.

## status.json schema

The field-by-field table, including the `journal_root` provenance field,
and the state transitions are in
[`subscription-backend.md` — "status.json — the heart"](subscription-backend.md).

## Retired workflow tasks

Since 0.7 tigerharness runs only `kind=task`: `journal new --kind` accepts
only `task`, and nothing reads a team's `workflow/<playbook>.md` files or
`configs/workflow.yaml` (a team may keep them; they are inert). For work
that needs another persona, assign the task to its owner and record the
other persona's part with `step-done --persona`.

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
- `journal claim`, `step-done`, `release`, `answer`, `stop` and `after`
  refuse it (exit 1), so this version never rewrites it: a rewrite drops the compile
  keys that 0.6.2 needs to load it. To finish one, drive it with
  tigerharness 0.6.2, the last release that runs `kind=workflow`
  (`pip install 'tigerharness[all]==0.6.2'`). To close it unfinished, run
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

The driver skill points the session at the on-disk `OPERATING.md` for
the canonical protocol.

## OPERATING.md

The vendor-neutral contract, under 10 KB: task states, the six steps of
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

- **Several tasks in one drive.** A drive works one task and ends. For
  more at once, run more drives (`journal parallel`): they are kept apart
  by the claim ([subscription-backend.md](subscription-backend.md#how-drives-are-kept-apart)).
- **Driving the app's UI.** Unattended work runs through `claude -p` (the
  [drive timer](drive-timer.md)), never through keystroke automation of
  the interactive app.

## Related

- [`subscription-backend.md`](subscription-backend.md): the design and
  the `status.json` contract.
- [`drive-timer.md`](drive-timer.md): driving the journal on a schedule.
