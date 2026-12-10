# Drive timer: work the journal on a schedule

A drive timer works a team's journal without anyone at the keyboard. A
watcher on `journal/active/` checks the journal as soon as a task lands
there, a systemd user timer checks it every few minutes, and when there is
actionable work either starts one `claude -p` session in the team root that
runs the `drive-journal` skill. A limit shared by every team caps how many
drives run at once on the computer ([Drives at once on one
computer](#drives-at-once-on-one-computer)). It replaces the autodrive daemon
([ADR 0014](adr/0014-slim-harness-for-a-strong-model.md)).

## Install, check, remove

```bash
tigerharness drive-timer install --team-dir <team-root>   # idempotent
tigerharness drive-timer show    --team-dir <team-root>   # print the units, change nothing
tigerharness drive-timer status  --team-dir <team-root>   # next run, watcher, last result, last note, notify health
tigerharness drive-timer remove  --team-dir <team-root>
tigerharness drive-timer limit [N]                        # drives at once on this computer, every team
journalctl --user -u claude-drive-<team>
```

Options for `install` and `show`:

| Option | Default | Effect |
|---|---|---|
| `--interval MIN` | 10 | Minutes from the end of one run to the next check. |
| `--model M` | the CLI's own | The drive's model. `none` clears it. |
| `--max-budget-usd N` | none | A dollar cap per drive. `none` clears it. |
| `--max-turns N` | none | A turn cap per drive. `none` clears it. |
| `--claude PATH`, `--tigerharness PATH` | the installed unit's, else found for you | The binaries the units run. |
| `--force` (install) | off | Repoint a same-named unit that drives another folder, and overwrite units edited by hand (flags added to `ExecStart` included). |

A reinstall keeps everything the installed units carry that you do not name:
the settings, the PATH, and the `claude` and `tigerharness` paths. So it never
drops a cap by accident, and `init --refresh` run from another shell or venv
does not repoint the units. `--max-turns none` (or `--model none`,
`--max-budget-usd none`) clears one setting.

Each unit's first line is a render stamp,
`# tigerharness-render: <sha256 of the rest of the file>`. A unit whose stamp
does not match was edited by hand: a changed `--permission-mode`, `-p` text
or `--name`, an added line, a flag added to `ExecStart`. `install` then
refuses and says so (naming any added flags); `--force` overwrites the edit.
A unit written before stamps counts as edited. A unit `install` cannot read
at all (a quote that does not close, an interval not in minutes) is refused
even with `--force`, because rendering fresh from defaults would drop its cap,
model or binaries without a word: run `drive-timer remove` and install again
with the settings you want.

Before it writes anything, `install` runs `<tigerharness> journal due --help`,
`<tigerharness> drive-timer run --help` and `<tigerharness> drive-timer report
--help` with the tigerharness the units will run, and refuses if any fails: an
old or broken tigerharness would fail every run. When the team's `.claude/settings.json` registers the
hard-limits guard, `install` also refuses unless the program its hook runs
(`python3`) is on the unit's PATH: the drive runs with `bypassPermissions`,
and a guard that cannot start lets every tool call through. A hook
registered by the script's own path
(`"$CLAUDE_PROJECT_DIR"/.claude/hooks/hard-limits.py`) starts through the
script's `#!` line, so then the script must be executable and that line's
interpreter must exist (an absolute path) or be on the unit's PATH (the
program after `/usr/bin/env`). The shipped file has no `#!` line: register
it as `python3 "<path>"`.

`tigerharness init --drive-timer` installs it for a new team. It is **off by
default**, and `--yes` does not turn it on: it spends subscription quota
unattended and runs `claude` with `bypassPermissions`. `init --refresh`
re-renders the units of a team that already has them, keeping their
settings and binaries and running the same checks; it never installs them
and never starts a timer you stopped. On a team installed before the
watcher (tigerharness 0.7.0) it adds the watcher, which starts with the
timer if the timer is running and stays off with it if not. A unit edited
by hand is left as it
is, with a note naming it and `drive-timer install --force` as the way to
take the new render. When the re-render fails (a check refused), the
refresh exits 1.
`tigerharness dismiss` removes them with the team.

To pause drives without removing anything:
`systemctl --user stop claude-drive-<team>.timer`. That stops the watcher
too, and `start` resumes both: the timer is the one switch. To keep the
schedule but not the watcher, stop `claude-drive-<team>.path` alone; a
timer restart or a reinstall starts it again.

`status` reads the next run from `systemctl --user list-timers` (the timer
is monotonic, so `NextElapseUSecRealtime` is always empty), shows the
watcher's state (or that it is not installed), how many drive slots are in
use on the computer (and a `waiting:` line when this team has work due but
every slot is taken), and warns when the folder the units run in no longer
exists, since every drive would then fail to start.

**Before the first run:** run `claude` once in the team root and accept the
"trust this folder" prompt, and be signed in with the normal claude.ai login.
For the timer to run without you logged in, run
`sudo loginctl enable-linger $USER` once.

## How a run goes

1. The watcher starts the service as soon as a task folder appears in
   `journal/active/` (a new task, an answered question) or leaves it; see
   [The watcher](#the-watcher). The timer fires 2 minutes after it starts
   (at install, or at boot), then `--interval` minutes after each run ends.
2. `ExecCondition` runs `tigerharness journal due`, a read-only check of
   whether a drive would claim a task now. It follows the `drive-journal`
   skill: an idle or crashed task is resumed even while another task is busy
   (busy: the session that claimed it is still running, or that cannot be
   checked from here; crashed: that session's process is gone), a pending
   task waits while any task is busy, and blocked, needs-input, retired
   (`kind=workflow`) and at-the-claim-cap tasks never count, not even as
   busy. A leftover `deferred/` inbox or `schedule/` folder from 0.6.x is
   not read.
   - exit 0: a drive would claim something, so the drive starts;
   - exit 10: it would not, or work is due but every drive slot on the
     computer is in use, so the run is skipped quietly (see [Drives at once
     on one computer](#drives-at-once-on-one-computer));
   - exit 255: something needs a person, and the unit fails:
     - the journal cannot be read;
     - a task entry cannot be read or is invalid: its `status.json` does
       not parse, or names another task than its folder. No drive starts
       until it is fixed or removed, since nothing can tell what it holds;
     - there is work, but a session here would not run on the
       subscription, or a drive's claim was refused for that within the
       day (see the billing guard below);
     - pending work waits behind a busy task that has not been written for
       six hours (a claim, a `step-done` and a release each write it). Its
       session still runs, or cannot be checked, so nothing
       takes it over; if it was abandoned (a long-lived VS Code session
       that moved on), run `tigerharness journal release <id>`;
     - there is work, but the drive limit file or the drive slots cannot
       be used.

   `due` runs inside a small `/bin/sh` wrapper that turns exactly 10 into a
   skip and **every other non-zero code into 255**. systemd treats any
   `ExecCondition` exit from 1 to 254 as a quiet skip, so without the wrapper
   a crash, a usage error from an old tigerharness, or a missing binary would
   skip every run and nobody would be told.
3. `tigerharness drive-timer run` takes a drive slot, then starts `claude -p
   "Use the drive-journal skill: ..."` as its child, holds the slot while it
   runs and exits as it did. If another drive took the last slot since the
   gate looked, it starts nothing and exits 75, which the unit counts as
   success: a quiet skip too. The session claims one task and works
   it until it is done, blocked or needs input, then stops: one task per
   run. The skill notifies the Operator itself, through `tigerharness
   notify` (the unit's PATH has `tigerharness`; a bare `python` there may
   not have the package). If the run dies without
   releasing the task (a crash, or the four-hour cap), the `claude` process
   it ran in is gone, so the next run sees the task as crashed and resumes
   it at once. A task that has been claimed `max_sessions` times (default 5)
   without finishing is moved to `blocked` instead.
4. `ExecStopPost` runs `tigerharness drive-timer report`. It is silent after
   a drive or a skip. After a failure it DMs the Operator on Slack, at most
   once a day for each kind of failure, and records what it sent in
   `journal/.drive-timer.json`. A failed gate (systemd's `exit-code` with no
   `EXIT_CODE`) is told apart by running the same check again in-process:
   `gate:journal` (the journal cannot be read), `gate:malformed` (a task
   entry cannot be read or is invalid), `gate:billing` (the login is not
   the subscription, a key or provider was found, the check could not be
   done, or `journal/.billing-refused` is recent), `gate:stale` (pending
   work stalled behind a busy task unwritten for six hours), or
   `gate:slots` (the drive limit file or the drive slots cannot be used). When the check
   passes here, the gate's own tigerharness (read from the unit) is run with
   the install checks: `gate:binary` when it fails them (the note quotes
   the error), else `gate:unknown`, with the first stderr line of the
   gate's command run here, if any. The first reason found is the key; the
   note names every one.
   Each key has its own once-a-day slot, so one cannot hide another. A
   failed drive is keyed by result and exit status (`exit-code:1`,
   `signal:TERM`, `timeout:TERM`). `exit-code:254` is `drive-timer run`
   finding the slots unusable, and the note says why; 127 and 126 are a
   `claude` it could not find or start.

A team's runs never overlap: systemd does not start a service that is still
running, and the interval counts from the end of the last run.

## Drives at once on one computer

Each team has its own units, but how many drives run at once is capped
across every team of the user on the computer: the drives share its memory,
its CPUs and the one subscription. A drive here is a `claude -p` session a
drive timer started. Sessions someone starts (the agent app, Remote Control,
a `claude -p` typed by hand) do not count.

```bash
tigerharness drive-timer limit      # the limit, and the drives holding a slot
tigerharness drive-timer limit 4    # set it (1 to 64), for every team
```

**The limit** is one file, `~/.config/tigerharness/drive-limit.json`
(`{"max_drives": N}`), which every team's units read; `limit N` writes it.
With no file the limit is **3**. On a 4-CPU, 16 GB machine a drive running
tigerharness's whole test suite peaked at 318 MB (its unit's
`MemoryPeak`) and kept one CPU busy for the 70 seconds the suite took, so
memory allows many more; three leaves a CPU for interactive work and bounds
how fast unattended drives spend the subscription. A new limit takes effect
at the next check. Running drives are never stopped: after lowering it, new
drives wait until fewer than the new limit run. A file that is there but
cannot be read, or holds anything but `{"max_drives": <1 to 64>}`, is not
read as the default: the gate exits 255, no drive starts, and the Operator
gets a `gate:slots` note naming the file. `limit N` rewrites it.

**When every slot is in use,** the gate exits 10 and the run is skipped
quietly, like an empty queue: no error, no note. `journal due` prints
`due: <task>, but waiting for a free drive slot: 3 of 3 in use (...)`, and
`drive-timer status` adds `waiting: work is due, but every drive slot is in
use`, only when `journal due` itself would wait: if the gate refuses for
another reason (exit 255), no drive starts when a slot frees, and status
does not say one will. The drive starts at the team's first check after a slot frees: its
timer's next run (at most `--interval` minutes after the skip), or the
watcher on a new task. Nothing queues the waiting teams, so whichever team
checks first gets the slot.

**How a slot works.** A slot is a lock file,
`~/.local/state/tigerharness/drive-slots/slot-<n>.lock`, held with
`flock(2)` by the `drive-timer run` process of one drive for as long as its
`claude` runs. The kernel drops the lock when that process ends, however it
ends (a crash, the four-hour cap, `kill -9`), so a dead drive never holds a
slot and there is nothing to clean up; a reboot frees every slot. `claude`
runs as a child that does not inherit the lock, so nothing it does or
leaves behind can free the slot early or keep it, and the kernel kills it
when `drive-timer run` dies (`PR_SET_PDEATHSIG`), so a `kill -9` of the
wrapper cannot leave a `claude` running without a slot. The wrapper waits
through SIGTERM, SIGINT and SIGHUP so that it keeps the slot while `claude`
winds down: systemd signals every process of the unit, `claude` included,
and a signal from anyone else (a `kill <MainPID>` by hand) is passed on to
`claude`, so that still stops a drive; the unit's journal records each one
passed on. Stop a drive with `systemctl --user stop` or `kill <MainPID>`: a
signal systemd sends to the main process alone (`systemctl --user kill
--kill-whom=main`, or a `KillMode=mixed` or `process` drop-in) reaches only
the wrapper, which does not pass systemd's signals on. `claude` exiting with one of the
wrapper's own codes (75, 254, 126, 127) is reported as 1, so its failure
never reads as a skip. Taking a slot and looking
at the slots both happen under `pool.lock` in the same folder, so two drives
cannot take the last slot at once, and a look cannot make a free slot seem
taken. `slot-<n>.json` beside each lock records the team, unit and pid of
its holder, for `limit` and `status` to show; the lock alone decides. Do not
delete the folder while drives run: their locks would hold on files nobody
can see any more, and they would stop counting.

**The race the gate cannot close.** The gate only looks at the slots;
`drive-timer run` takes one a moment later. When two teams start in the same
moment and one slot is left, both gates pass and one `run` finds no slot. It
starts nothing and exits 75, which the unit lists in `SuccessExitStatus=`,
so the run ends `success` and the report logs `no drive: another drive took
the last drive slot`. (`systemctl show` reads `ExecMainStatus=0` after such a
run, and keeps the last `Result` after a gate skip, on systemd 262: the
journal is the record.)

**Several drives of one team** take one slot each from the same pool, so a
team allowed to work several tasks at once stays inside this limit.

**What does not count yet.** A team whose units were written before the
limit (their `ExecStart` runs `claude` directly) takes no slot until
`tigerharness drive-timer install` (or `init --refresh`) writes them again;
`status` names such a unit. A team still on tigerharness 0.6.x (autodrive)
does not count until it moves to 0.7.

## The watcher

`claude-drive-<team>.path` watches `journal/active/` with
`PathChanged=`. systemd starts the service on any change to that folder's
own entries: a folder created, deleted or renamed in or out. What the
journal commands change there:

| Command | Changes `active/`? | The gate then |
|---|---|---|
| `journal new` | yes: the finished task is renamed in | runs a drive |
| `journal answer` | yes: the task moves back from `needs_input/` | runs a drive |
| `release --state needs_input` (a park), `sweep` archiving a done task, `abort` | yes: the task moves out | skips, unless other work is due |
| `claim`, `step-done`, `release` with work left, `--state done` or `--state blocked` | no: they write inside the task's folder | (nothing starts) |

So a drive cannot start the next one: everything it writes either changes
nothing the watcher sees or leaves nothing due. A release with work left
must not fire, because the gate would say due and the task would restart
at once; the timer resumes it. `tests/test_drive_timer_watch.py` proves
the table with the same inotify watch systemd uses (the mask of
`PathChanged=`) on a real journal.

`journal new` builds the task in `journal/.new/` and renames it into
`active/` as its last step, with `OPERATING.md` already in place, so the
drive the rename starts finds a complete task. Before the watcher it
created the folder first and wrote `status.json` last, and a gate that read
`active/` in between would have seen no task and skipped. A crash can leave
a half-built folder in `.new/`; nothing reads it, and it can be deleted.
When `active/` is on another filesystem than the journal (a symlink or a
mount), no rename reaches it, so `journal new` builds the task there in
place, `status.json` last, as it did before: the gate the watcher wakes may
skip, and the timer picks the task up.

What systemd does around a run was checked on systemd 262 with throwaway
units: a change starts the gate about 40 ms later; a change made while a
drive runs starts no second run (the timer picks that task up after the
drive ends); a skip leaves the watcher waiting, with no loop. Five quick
skips in ten seconds (tasks created while a busy task holds the queue)
would trip systemd's default start limit, fail the service, and stop the
watcher until someone restarted it, so the service sets
`StartLimitIntervalSec=0`. The watcher keeps systemd's own trigger limit;
if a runaway script ever trips that, only the watcher stops, `status`
shows it failed, and the timer goes on.

The timer is still needed: a crash writes nothing, a release with work
left writes inside the task's folder, and a task that lands while a drive
runs is dropped by the watcher. On 2026-12-09, Shohoku's 32 archived tasks
of kind `task` (the 65 older workflow runs left out) recorded 34 drives in
their worklogs (a claim writes one note, with its reason), and 16 of them
were resumes, which only the timer starts. The
default interval stays 10 minutes: a check that finds nothing costs about
0.07 seconds of CPU and no model session, so a longer interval saves
nothing measurable and only delays those resumes, while a shorter one
buys little now that new tasks and answers start at once.

## What the units do

| Setting | Why |
|---|---|
| `Type=oneshot`, `TimeoutStartSec=4h` | One drive per run; four hours is the hard cap. |
| `StartLimitIntervalSec=0` | Two triggers start the service; a burst of quick skips must not fail it (see [The watcher](#the-watcher)). |
| `Nice=10` | A drive yields the CPU to interactive work. |
| `ExecCondition=/bin/sh -c '...' drive-gate <tigerharness> <team>/journal` | Runs `journal due` through the wrapper above. An idle queue costs a file walk, never a model session. The journal is named explicitly, so an environment variable in the user manager cannot point it elsewhere. |
| `ExecStart=/bin/sh -c '...' drive-run <tigerharness> <team> <claude> -p ...` | Runs `drive-timer run --team-dir <team> -- <claude> -p ...`, which holds a drive slot while `claude` runs ([Drives at once on one computer](#drives-at-once-on-one-computer)). |
| `SuccessExitStatus=75` | A drive that lost the last slot after the gate passed is a quiet skip, not a failure. |
| `ExecStopPost=-/bin/sh -c '...' drive-report <tigerharness> <team>` | Runs `drive-timer report`. All three scripts take the paths as arguments, so no path is parsed by the shell, and tigerharness stays out of the executable slot, where systemd refuses a path with a quote in it (a team folder named `O'Neil`). `claude` is an argument of `ExecStart`'s script too, so its path may hold a quote as well. |
| `--permission-mode bypassPermissions` | Nobody is there to approve a tool call. The team's hard-limits guard (a `PreToolUse` hook) still runs. |
| `--output-format json`, `--name drive-<team>` | The session's result lands in the journal log; the session is easy to find. |
| No `--max-budget-usd` unless given | Drives run uncapped by design; give a cap at install if you want one. |
| `Environment="PATH=..."` | As for [Remote Control](remote-control.md): the install-time PATH minus `/nix/store` and virtualenv entries, with the team's `tigerharness` folder last. |
| `Environment=TIGERHARNESS_DRIVE_UNIT=<service>` | The drive's session and every command it runs know they live inside the unit. `remove` and `dismiss` refuse there, since stopping the service would end them halfway; run them from a terminal. |

The timer has `Wants=claude-drive-<team>.path`, and the watcher, which has
no `[Install]` section, has `PartOf=claude-drive-<team>.timer` and
`PathChanged=<team>/journal/active`. It creates nothing: systemd watches a
missing folder through its parents and counts its appearing as a change.
So a new team's first `journal new`, which creates the journal, starts a
drive at once; when the team folder is moved or deleted, the watcher waits
without rebuilding the old path (which would hide that the team is gone;
`status` warns about it); and it works again as soon as the team is back.

The units belong to a team by content: the service's `WorkingDirectory=` is
the team root, and the timer and the watcher go with the service of the
same name.
`install` refuses a same-named unit that drives another folder (`--force`
repoints it) and a second drive unit for the same team.

## Billing guard

`journal due` refuses (exit 255) when there is work and a session in the
team root would not run on the subscription. Two checks, and both must pass:

**Claude Code says so.** `claude auth status --json`, run in the team root
with no input, must answer `"loggedIn": true`, `"apiProvider":
"firstParty"` and `"authMethod": "claude.ai"`. `"authMethod":
"oauth_token"` passes too when the token is a `claude setup-token` one:
`CLAUDE_CODE_OAUTH_TOKEN` is set (in the environment or a settings `env`
block) and `ANTHROPIC_AUTH_TOKEN` is set nowhere the second check looks.
`auth status` shows both tokens as `oauth_token`, and only the first needs a
subscription. Any other login (Bedrock or Anthropic on AWS show
`third_party`) is refused as not the claude.ai subscription login, named by
those two values. Not logged in, no `claude` on `PATH`, no answer within 20
seconds, or an answer that is not JSON means the check could not be done,
which refuses too.

**Nothing overrides it.** `auth status` misses some of what `claude -p`
uses (with `ANTHROPIC_API_KEY` set it still says `claude.ai`), so these
are read directly, and any one refuses:

- `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or `ANTHROPIC_PROFILE` in
  the environment;
- any `CLAUDE_CODE_USE_*` provider switch in the environment
  (`CLAUDE_CODE_USE_BEDROCK`, `_VERTEX`, `_FOUNDRY`, `_ANTHROPIC_AWS`, and
  any added later; `0`, `false`, `no`, `off` and empty do not count). Four
  switches of that shape turn on a feature, not a provider, and are
  skipped: `_NATIVE_FILE_SEARCH`, `_POWERSHELL_TOOL`, `_COWORK_PLUGINS`
  and `_CCR_V2`;
- `apiKeyHelper`, or any of the variables above in the `env` block, of
  every settings file Claude Code loads there: managed settings
  (`/etc/claude-code/managed-settings.json` and
  `managed-settings.d/*.json`), `.claude/settings.json` and
  `.claude/settings.local.json` in the team root and in each folder above
  it up to the git root (a team inside a larger repository picks up the
  repository's), and `~/.claude/settings.json`
  (`$CLAUDE_CONFIG_DIR/settings.json` when that is set);
- a Console API key Claude Code keeps itself: `primaryApiKey` in
  `~/.claude.json` (`$CLAUDE_CONFIG_DIR/.claude.json` when that is set).

A file that exists but cannot be read or parsed, or a
`managed-settings.d` folder that cannot be listed, stops the drive too,
since a key there cannot be ruled out; the message then says the billing
check could not be done rather than that the session would bill the API.
Only names are ever printed, never values. Run `tigerharness journal due`
in the team root to see what it found.

`journal claim` makes the same check, but only inside the drive unit (when
`TIGERHARNESS_DRIVE_UNIT` is set). If it finds anything it refuses with
exit 2 and leaves the task as it was. The second check is needed because
`due` runs as systemd's `ExecCondition`: it sees only the unit's
environment and the settings files listed above. Claude Code exports the
`env` block of every settings file it loads into the session and the
commands it runs, so `claim`, which runs inside the session, sees the
environment the drive really has. Outside the drive unit, `claim` does not
check billing.

A refused claim ends the drive session cleanly, so on its own the timer
would never say anything. So the refusal also writes
`journal/.billing-refused` (when, which unit, and the names found). While
there is work and that marker is less than a day old, `journal due` refuses
with exit 255, the unit fails, and `drive-timer report` DMs the Operator
(`gate:billing`). Fix the cause, then delete the marker; after a day it is
ignored anyway.

## Coming from autodrive

The drive timer replaces `tigerharness autodrive` and its
`TIGERHARNESS_AUTODRIVE_*` settings. Stop the daemon with 0.6.x
(`tigerharness autodrive stop`) and drain `journal/deferred/` *before*
upgrading, since 0.7 has neither command; then install the timer. The
full order, with the checks that prove the timer works, is in
[migrating-to-0.7.md](migrating-to-0.7.md) (steps 1 and 8).

## Rolling back

To go back to tigerharness 0.6.2 and its autodrive:

1. Stop drives: `tigerharness drive-timer remove --team-dir <team-root>`
   (from a terminal, not from inside a drive).
2. **Release every `in_progress` task** with this version:
   `tigerharness journal list` shows them, and `tigerharness journal
   release <id>` detaches each, crashed ones included. A claim records an
   `owner` key that 0.6.2 rejects, so a task that is still claimed does not
   load there, and 0.6.2's sweep reports it as malformed. Released,
   blocked, answered and aborted tasks carry no `owner` key.
3. Put 0.6.2 back and restore the team files, as
   [migrating-to-0.7.md](migrating-to-0.7.md#rolling-back) lays out (a
   PyPI install pins `tigerharness[all]==0.6.2`; an editable one checks
   the old code out, since a pin changes nothing there). Then restore
   the `TIGERHARNESS_AUTODRIVE_*` lines in `configs/.env` and run
   `tigerharness autodrive start` with 0.6.2.

The `journal/.locks/` and `journal/.new/` folders this version leaves
behind are harmless to 0.6.2, which never reads them.

To go back to a 0.7 release from before the drive limit, run `drive-timer
remove` with this version first, then `install` with the older one. Its
units run `claude` directly. An older `install` over these units refuses
them as edited by hand, and with `--force` takes `/bin/sh`, the first word
of their `ExecStart`, for `claude`. The limit file
and the slot folder are harmless to it, which never reads them.
