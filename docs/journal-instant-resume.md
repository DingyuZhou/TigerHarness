# Journal hand-off and crash detection

> **At a glance.** `session_ref` says whether a session is attached to an
> `in_progress` task; `owner` says which process that session is. The
> sweep classifies the task as **idle** (detached: resume now), **busy**
> (attached, owner process running: leave it alone) or **crashed**
> (attached, owner process gone: rescue it now). `journal claim` and
> `journal release` are the atomic pickup and hand-off. A drive works one
> task and ends; the next drive picks the next one. There is no heartbeat
> and no timeout (ADR 0014, 2026-12-08).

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
  random token; `release`, `answer` and `abort` clear it. Set means "a
  session is attached".
- `owner` -- `{pid, starttime, boot_id}` of the claiming session,
  recorded by `claim`, cleared with `session_ref`. Left out of the file
  when there is none.
  - **Which process.** `claim` runs as a grandchild of the agent session
    (Claude Code's Bash tool runs `bash -c`, which runs `tigerharness`).
    The shell lives for one command, so `claim` walks up from its parent
    to the nearest `claude` or `codex` process. With none (a person at a
    terminal) the owner is the parent process itself.
  - **Process names.** Linux names a process after the file it executed.
    A Claude Code session shows `claude`, whether started through
    `~/.local/bin/claude` or the VS Code extension's native binary. Two
    other names are recognised by their command line: `node` running
    Claude Code's or Codex's npm script, and a version number such as
    `2.1.300`, which is what a session started directly by its
    `~/.local/share/claude/versions/<version>` path shows.
  - **Identity.** A pid alone is not one: the kernel reuses pids.
    `starttime` (field 22 of `/proc/<pid>/stat`) tells a reused pid from
    the original, and `boot_id` (`/proc/sys/kernel/random/boot_id`)
    tells this boot from an earlier one.
- `updated_at` -- when the task last changed. Not a liveness signal.

## Classification

| `state` | `session_ref` | owner process | class | pick action |
|---|---|---|---|---|
| `in_progress` | `null` | -- | **idle** | resume now |
| `in_progress` | set | running | **busy** | skip; do not start new work either |
| `in_progress` | set | gone, pid reused, earlier boot, or a zombie | **crashed** | rescue now |
| `in_progress` | set | none recorded (a claim from before ADR 0014, or a host without `/proc`) | **crashed** | rescue now |
| `pending` | -- | -- | new | start only if nothing is `in_progress` |
| `blocked` | -- | -- | blocked | skip, surface |
| any but `done`, `kind=workflow` | -- | -- | **retired** | skip, surface; never busy |

Busy holds however long the session works, and crashed is seen on the
next sweep, with no wait. `journal due` (the drive timer's gate) uses the
same classification.

## Lifecycle

- **Claim** (pickup): sets `session_ref` and `owner`, `state` ->
  `in_progress`, `sessions` + 1, then re-reads to confirm its token won
  (compare-and-set).
  - A task this session already holds is not claimed again: `claim`
    says so and changes nothing, so a drive that lost its place after a
    context compaction can simply run it again.
  - `sessions` counts claims, and `max_sessions` (default 5) caps them.
    Each drive claims its task once, so a claim when `sessions` has
    reached `max_sessions` means that many drives did not finish it:
    `claim` moves the task to `blocked` with a `next_action` saying so.
  - A busy task held by another session is refused (exit 1).
- **Work:** append to `progress.md`. Nothing to refresh.
- **Release** (clean stop): clears `session_ref` and `owner`, sets the
  exit `state` and `next_action`. A task left `in_progress` is idle, and
  the next drive resumes it at once.
- **Crash** (no release): the owner process is gone, so the next sweep
  sees the task as crashed and the next drive rescues it, overwriting
  `session_ref` and `owner` with its own.
- **Abort** refuses a busy task held by another session and points at
  `release`: closing a task under a running session would leave that
  session working on a task that is gone.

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

- **Two drives claim one task at once.** The compare-and-set re-read
  catches the common race; a narrow window remains by design (`flock` is
  the upgrade path if real concurrency appears).
- **No `/proc`** (not Linux): `claim` warns and records no owner, so
  other drives see the task as crashed and may take it over.
- **A claim made inside a separate pid namespace** (a sandbox that
  mounts its own `/proc`): the recorded pid means nothing outside it, so
  the task reads as crashed while the session runs. The same goes for
  an owner hidden by a `/proc` mounted with `hidepid`.
- **A long-lived parent session.** An interactive session that claimed a
  task and then moved on holds it, busy, until it releases or exits.
  `journal release <id>` detaches it by hand.
- **Mixing versions.** tigerharness 0.6.2 rejects the `owner` key, so a
  task claimed by a newer version and never released does not load
  there; release it first. Released tasks carry no `owner` key.

## Code

`src/tigerharness/journal/owner.py` (the walk and the liveness check),
`sweep.py` (`in_progress_class`), `cli.py` (`cmd_claim`, `cmd_release`,
`cmd_abort`), `models.py` (`Status.owner`, the legacy keys).
