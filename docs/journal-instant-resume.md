# Journal hand-off and crash detection

> **At a glance.** `session_ref` says whether a session is attached to an
> `in_progress` task; `owner` says which process (and which session in it)
> that is. The sweep classifies the task as **idle** (detached: resume
> now), **busy** (attached, owner process running, or nobody here can tell:
> leave it alone) or **crashed** (attached, owner process gone: rescue it
> now). `journal claim` and `journal release` are the pickup and hand-off;
> every command that changes a task holds that task's lock, so two
> claimers never both win. A drive works one task and ends; the next drive
> picks the next one. There is no heartbeat and no timeout (ADR 0014,
> 2026-12-08); a busy task unwritten for six hours that holds back pending
> work makes `journal due` alert the Operator instead.

## The two questions

A task that is `in_progress` raises two separate questions:

1. *Is a session driving it right now?* (so two drives do not collide)
2. *Did the session that claimed it die?* (so the task is not stranded)

Until ADR 0014 one field answered the second: `updated_at`, refreshed as
a heartbeat, with a 30-minute `stuck_timeout`. It was wrong both ways: a
healthy session deep in a long step looked crashed (and a rescue drive
piled on top of it), and a session that really died held the task for
half an hour. Now a fact answers it: whether the claiming process still
exists.

## The fields

- `session_ref` -- the **attach token**. `journal claim` sets a fresh
  random token; `release`, `answer`, `abort`, `stop` (on a crashed
  task, or with `--now`) and `resume` (when the session died before it
  acted on the stop) clear it. Set means "a session is attached".
- `owner` -- `{pid, starttime, boot_id, pidns, uid}` of the claiming
  session's process, plus `session_id` when the session has one,
  recorded by `claim`, cleared with `session_ref`. Left out of the file
  when there is none.
  - **Which process.** `claim` runs as a grandchild of the agent session
    (Claude Code's Bash tool runs `bash -c`, which runs `tigerharness`).
    The shell lives for one command, so the owner is, in this order:
    1. `$CLAUDE_PID`, which Claude Code exports in its session shells,
       when it is one of `claim`'s ancestors and no other agent sits
       nearer (a `codex` session started from a `claude` session's shell
       inherits the variable, and the inner session is the one claiming);
    2. else the nearest `claude` or `codex` ancestor;
    3. else (a person at a terminal) the **session leader**, the
       terminal's shell, which lives as long as they are there. A leader
       that only launches something else (`uv`, `sh`, `make`, `env`, ...)
       gives way to the nearest ancestor below it that is not a
       launcher; with only launchers up to it, the leader it is. So
       `uv run tigerharness journal claim` from a terminal is owned by
       the shell, not by `uv`, which exits with the claim.
  - **Which session.** One process can host several sessions: the VS
    Code extension's `claude` lives for days, and a `claude
    remote-control` server runs every phone session. `claim` records
    `$CLAUDE_CODE_SESSION_ID` (exported in every Claude Code session's
    shells) as `session_id`, so the same process with another session id
    is another holder: its claim is refused. Under a Remote Control
    server the session id is the only thing that tells sessions apart,
    so a claim there without one is refused.
  - **Process names.** Linux names a process after the file it executed.
    A Claude Code session shows `claude`, whether started through
    `~/.local/bin/claude` or the VS Code extension's native binary. Two
    other names are recognised by their command line: `node` running
    Claude Code's or Codex's npm script, and a version number such as
    `2.1.300`, which is what a session started directly by its
    `~/.local/share/claude/versions/<version>` path shows.
  - **Identity.** A pid alone is not one: the kernel reuses pids.
    `starttime` (field 22 of `/proc/<pid>/stat`) tells a reused pid from
    the original, `boot_id` (`/proc/sys/kernel/random/boot_id`) tells
    this boot from an earlier one, and `pidns` (the
    `/proc/self/ns/pid` link) says which pid namespace the pid is
    counted in. `uid` (the owner of `/proc/<pid>`) says whose process it
    is: a `/proc` mounted with `hidepid` hides other users' processes,
    so a missing entry proves only that one of *our* processes exited.
  - **No identity, no claim.** Without a readable `/proc` (not Linux, or
    a sandbox that hides it), `claim` refuses: a claim nobody could
    check would read as crashed to every other drive.
- `updated_at` -- when the task last changed. Not a liveness signal.

## Classification

| `state` | `session_ref` | owner process | class | pick action |
|---|---|---|---|---|
| `in_progress` | `null` | -- | **idle** | resume now |
| `in_progress` | set | running | **busy** | skip; it counts against the team's setting (`journal parallel`, default 1), and no new work starts once the busy tasks fill it |
| `in_progress` | set | cannot be checked: another pid namespace, an unreadable entry, another user's missing entry, no boot id | **busy** (owner unknown) | skip; never taken over automatically. The sweep says so, and the Operator runs `journal release <id>` if the session is gone |
| `in_progress` | set | gone (our own process), pid reused, earlier boot, or a zombie | **crashed** | rescue now |
| `in_progress` | set | none recorded (a claim from before ADR 0014) | **crashed** | rescue now |
| `pending`, or idle/crashed `in_progress`, with `sessions >= max_sessions` | -- | -- | **at the claim cap** | not picked: the next claim would only block it. The sweep lists it, and the drive timer tells the Operator |
| `paused`, or idle/crashed `in_progress` or `pending` with `stop_asked` set | -- | -- | **paused** | skip, surface; never busy, and `claim` refuses it until `journal resume` ([journal.md](journal.md#stopping-a-task)) |
| `pending`, with `after` tasks not all done | -- | -- | **waiting** | skip; `claim` refuses it |
| `pending` | -- | -- | new | start if nothing is idle or crashed, and the busy tasks do not fill the team's setting |
| `blocked` | -- | -- | blocked | skip, surface |
| any but `done`, `kind=workflow` | -- | -- | **retired** | skip, surface; never busy |

Busy holds however long the session works, and crashed is seen on the
next sweep, with no wait. `journal due` (the drive timer's gate) uses the
same classification. The sweep shows each busy task's age (time since its
last write).

**An abandoned claim.** A busy task can be one a long-lived process
picked up and then dropped without releasing: the VS Code extension's
`claude` lives for days. Nothing takes it over, because its owner is
alive. So when pending work waits behind a busy task whose last write is
more than six hours old, `journal due` exits 255 naming it, the drive
timer's failure note DMs the Operator (once a day), and the Operator
runs `journal release <id> --force` once they know it is abandoned. A drive
under the timer is capped at four hours, so only a session someone
started by hand gets there.

## Lifecycle

- **Claim** (pickup): sets `session_ref` and `owner`, `state` ->
  `in_progress`, `sessions` + 1. The read, every check and the write
  happen under the task's lock (`journal/.locks/<id>.lock`, `flock`),
  so it is a real compare-and-set: of two sessions claiming at once,
  exactly one wins and the other sees the task busy.
  - A task this session already holds (same process, same session id)
    is not claimed again: `claim` says so and changes nothing, so a drive
    that lost its place after a context compaction can simply run it
    again.
  - `sessions` counts claims, and `max_sessions` (default 5) caps them.
    Each drive claims its task once, so a claim when `sessions` has
    reached `max_sessions` means that many drives did not finish it:
    `claim` moves the task to `blocked` with a `next_action` saying so.
  - A busy task held by another session, or by an owner that cannot be
    checked, is refused (exit 1).
- **Every change takes the lock.** `release`, `answer`, `stop`, `resume`,
  `after`, `abort` and `step-done` hold the same per-task lock as `claim`. The lock file sits
  outside the task folder, because the folder moves between `active/`,
  `needs_input/` and `done/`, and is never deleted. The kernel drops a
  lock when its holder exits, so a crash never leaves a task locked; a
  command that waits more than 30 seconds gives up with a message and
  changes nothing.
- **Work:** append to `progress.md`. Nothing to refresh.
- **Release** (clean stop): clears `session_ref` and `owner`, sets the
  exit `state` and `next_action`. A task left `in_progress` is idle, and
  the next drive resumes it at once (or it is `paused`, when the Operator
  asked for a stop). A busy task can be released only by the session that
  holds it, or with `--force` by a person who has checked that the session
  has moved on (one whose owner cannot be checked needs no `--force`): a second session would otherwise start beside the first.
- **Crash** (no release): the owner process is gone, so the next sweep
  sees the task as crashed and the next drive rescues it, overwriting
  `session_ref` and `owner` with its own.
- **Stop** pauses a task and **resume** puts it back
  ([journal.md](journal.md#stopping-a-task)).
- **Abort** refuses a busy task held by another session (or by an owner
  that cannot be checked), unless `--now` ends that session's drive first:
  closing a task under a running session would leave that session working
  on a task that is gone.

## One task per drive

A drive (one `drive-journal` invocation) claims one task, works it until
it is done, blocked or needs the Operator, releases it, and ends. It
does not re-sweep for the next task. The next drive does that: the
[drive timer](drive-timer.md)'s next run, a `/loop`, or a person.

A long task fills the context, and Claude Code compacts it automatically;
that is not a stop. After a compaction the driver re-reads the task's
`status.json` and the tail of `progress.md`, which say where the task
stands, rather than trusting the summary. The done-note that
`release --state done --output` records is built from that durable
record for the same reason.

Before ADR 0014 a drive cascaded instead: it ran a task's sessions, and
then the rest of the queue, back to back in one turn, and an `early_exit`
flag decided whether a task stopped when done or spent its whole
`max_sessions` budget. Both are gone; an old status file's `early_exit`
loads and is dropped on the next write.

## Edge cases

- **Two drives claim one task at once.** The per-task lock serializes
  them: one wins, the other is refused as busy. The suite proves it with
  two real processes.
- **No `/proc`** (not Linux): `claim` refuses, since no other drive
  could check the owner.
- **A claim checked from another pid namespace** (a sandbox that mounts
  its own `/proc`), or an owner hidden by a `/proc` mounted with
  `hidepid`: liveness is *unknown*. The task stays busy, is never taken
  over automatically, and the sweep says the Operator can release it.
- **A long-lived parent session.** An interactive session that claimed a
  task and then moved on holds it, busy, until it releases or exits.
  `journal release <id> --force` detaches it by hand; after six hours with
  pending work waiting, `journal due` says so (above).
- **A task at its claim cap** (out of tries). Not offered to a drive and
  not counted by `due`; the sweep lists it, and the drive timer tells the
  Operator ([drive-timer.md](drive-timer.md#how-a-check-goes), step 5).
  Claiming it by hand moves it to `blocked`. A person's `journal release
  <id>` gives it one more claim, whether it is blocked, idle or crashed.
  One from inside the drive timer never does, nor does the release that
  lets go of the last claim: a drive would refill itself and the cap
  would stop nothing. Then `release` says that the task is out of tries.
- **Mixing versions, and rolling back.** tigerharness 0.6.2 rejects the
  `owner` key, so a task claimed by a newer version and never released
  does not load there. Before rolling back, run `tigerharness journal
  release <id>` on every `in_progress` task (crashed ones included; one a
  live session still holds needs `--force`), and resume or abort every
  paused one: released, blocked, answered and aborted tasks carry no `owner` key.
  See [drive-timer.md](drive-timer.md#rolling-back).

## Code

`src/tigerharness/journal/owner.py` (the walk and the liveness check),
`vendors/<name>/session.py` (which process is that vendor's session, and its id),
`lock.py` (the per-task lock), `sweep.py` (`in_progress_class`,
`at_claim_cap`, `is_paused`), `due.py` (the stale alert), `cli.py` (`cmd_claim`,
`cmd_release`, `cmd_stop`, `cmd_resume`, `cmd_abort`), `models.py`
(`Status.owner`, `read_status`, the legacy keys).
