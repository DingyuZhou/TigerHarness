# Drive timer: work the journal on a schedule

A drive timer works a team's journal without anyone at the keyboard. A
systemd user timer checks the journal every few minutes, and when there is
actionable work it starts one `claude -p` session in the team root that runs
the `drive-journal` skill. It replaces the autodrive daemon
([ADR 0014](adr/0014-slim-harness-for-a-strong-model.md)).

## Install, check, remove

```bash
tigerharness drive-timer install --team-dir <team-root>   # idempotent
tigerharness drive-timer show    --team-dir <team-root>   # print the units, change nothing
tigerharness drive-timer status  --team-dir <team-root>   # next run, last result, notify health
tigerharness drive-timer remove  --team-dir <team-root>
journalctl --user -u claude-drive-<team>
```

Options for `install` and `show`:

| Option | Default | Effect |
|---|---|---|
| `--interval MIN` | 10 | Minutes from the end of one run to the next check. |
| `--model M` | the CLI's own | The drive's model. |
| `--max-budget-usd N` | none | A dollar cap per drive. |
| `--max-turns N` | none | A turn cap per drive. |
| `--claude PATH`, `--tigerharness PATH` | found for you | The binaries the units run. |

A reinstall keeps every installed setting you do not name, so it never drops
a cap by accident. To clear one, `remove` and `install` again.

`tigerharness init --drive-timer` installs it for a new team. It is **off by
default**, and `--yes` does not turn it on: it spends subscription quota
unattended and runs `claude` with `bypassPermissions`. `init --refresh`
re-renders the units of a team that already has them, keeping their
settings; it never installs them and never starts a timer you stopped.
`tigerharness dismiss` removes them with the team.

To pause drives without removing anything:
`systemctl --user stop claude-drive-<team>.timer`. `start` resumes.

**Before the first run:** run `claude` once in the team root and accept the
"trust this folder" prompt, and be signed in with the normal claude.ai login.
For the timer to run without you logged in, run
`sudo loginctl enable-linger $USER` once.

## How a run goes

1. The timer fires 2 minutes after it starts (at install, or at boot), then
   `--interval` minutes after each run ends.
2. `ExecCondition` runs `tigerharness journal due`, a read-only check:
   - exit 0: there is actionable work, so the drive starts;
   - exit 1: nothing actionable, so systemd skips the run quietly;
   - exit 255: the journal cannot be read, or there is work but a session
     here would bill the API. The unit fails.
3. `claude -p "Use the drive-journal skill: ..."` claims one task and works
   it until it is done, blocked or needs input. The skill notifies the
   Operator itself.
4. `ExecStopPost` runs `tigerharness drive-timer report`. It is silent after
   a drive or a skip. After a failure (a refusal from `due`, a crash, the
   4-hour timeout) it DMs the Operator on Slack, at most once a day for each
   kind of failure. It records what it sent in `journal/.drive-timer.json`.

Runs never overlap: systemd does not start a service that is still running,
and the interval counts from the end of the last run.

## What the units do

| Setting | Why |
|---|---|
| `Type=oneshot`, `TimeoutStartSec=4h` | One drive per run; four hours is the hard cap. |
| `Nice=10` | A drive yields the CPU to interactive work. |
| `ExecCondition=... journal --journal-dir <team>/journal due` | An idle queue costs a file walk, never a model session. The journal is named explicitly, so an environment variable in the user manager cannot point it elsewhere. |
| `--permission-mode bypassPermissions` | Nobody is there to approve a tool call. The team's hard-limits guard (a `PreToolUse` hook) still runs. |
| `--output-format json`, `--name drive-<team>` | The session's result lands in the journal log; the session is easy to find. |
| No `--max-budget-usd` unless given | Drives run uncapped by design; give a cap at install if you want one. |
| `Environment="PATH=..."` | As for [Remote Control](remote-control.md): the install-time PATH minus `/nix/store` and virtualenv entries, with the team's `tigerharness` folder last. |
| `Environment=TIGERHARNESS_DRIVE_UNIT=<service>` | The drive's session and every command it runs know they live inside the unit. `remove` and `dismiss` refuse there, since stopping the service would end them halfway; run them from a terminal. |

The units belong to a team by content: the service's `WorkingDirectory=` is
the team root, and the timer goes with the service of the same name.
`install` refuses a same-named unit that drives another folder (`--force`
repoints it) and a second drive unit for the same team.

## Billing guard

`journal due` refuses (exit 255) when there is work and any of these is set,
because Claude Code would then bill the API instead of the subscription:

- `ANTHROPIC_API_KEY` or `ANTHROPIC_AUTH_TOKEN` in the environment;
- `apiKeyHelper`, `env.ANTHROPIC_API_KEY` or `env.ANTHROPIC_AUTH_TOKEN` in
  the team's `.claude/settings.json` or `.claude/settings.local.json`, or in
  `~/.claude/settings.json`.

A settings file that exists but cannot be parsed counts too. Only names are
ever printed, never values. Run `tigerharness journal due` in the team root
to see what it found.

`journal claim` makes the same check, but only inside the drive unit (when
`TIGERHARNESS_DRIVE_UNIT` is set). If it finds an API key it refuses with
exit 2 and changes nothing. The second check is needed because `due` runs
as systemd's `ExecCondition`: it sees only the unit's environment and the
settings files listed above. Claude Code exports the `env` block of every
settings file it loads into the session and the commands it runs, so
`claim`, which runs inside the session, sees the environment the drive
really has. Outside the drive unit, `claim` does not check billing.

## Coming from autodrive

`tigerharness autodrive` and every `TIGERHARNESS_AUTODRIVE_*` knob are gone.
To move a team over:

1. Before upgrading, stop the old daemon with the old version:
   `tigerharness autodrive stop`. The command does not exist after the
   upgrade.
2. Delete the `TIGERHARNESS_AUTODRIVE_*` lines (and
   `TIGERHARNESS_JOURNAL_SLACK_DRIVES`) from `configs/.env`.
3. Run `tigerharness init --refresh`. It retires the `journal-autodrive`
   skill: a copy that matches a shipped version is deleted, a hand-edited
   one is left in place and reported.
4. Run `tigerharness drive-timer install --team-dir <team-root>`.
