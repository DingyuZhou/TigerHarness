# Migrating a team to tigerharness 1.0

tigerharness 1.0 slims the harness down for a strong model
([ADR 0014](adr/0014-slim-harness-for-a-strong-model.md)). This note is the
team-side cutover for a team on 0.6.x. It grows with the 1.0 work: today it
covers retiring the inbound Slack bridge and the CLI that went with it.

## Retire the inbound Slack bridge

**What goes:** the Socket Mode bridge and everything it ran: lanes, the
thread-to-session map, reconnect and catch-up, turn progress, idle
compaction, attachment downloads, history, `migrate` and `gen-service`.
Phone access moves to Remote Control ([remote-control.md](remote-control.md)).

**What stays:** sending. `tigerharness notify text|file` and
`python -m tigerharness.slack_bridge.notify` work as before
([notify.md](notify.md)). Notify needs only the bot token and a user id
in the team's `configs/.env`.

### Before you upgrade

Do these with 0.6.x still installed. On 1.0 the bridge unit cannot start
(`python -m tigerharness.slack_bridge` no longer exists), so systemd would
restart it in a loop.

**An editable install upgrades when its checkout changes.** If the team's
venv installs a tigerharness checkout in editable mode, merging the 1.0
branch into that checkout, or checking it out, *is* the upgrade: the
running bridge's next restart already loads 1.0. Stop and remove the
bridge unit (step 1) before you merge. To tell, look at the venv's
`tigerharness-*.dist-info/direct_url.json`: `"dir_info": {"editable": true}`
means editable. `uv pip show tigerharness` (or `pip show tigerharness`),
run with the team venv's Python, prints an `Editable project location:`
line naming the checkout for an editable install, and no such line
otherwise.

1. Stop the bridge unit for the teams root and remove it:

   ```bash
   systemctl --user disable --now slack-bridge-<root>-<hash>.service
   rm ~/.config/systemd/user/slack-bridge-<root>-<hash>.service
   rm -r ~/.config/systemd/user/slack-bridge-<root>-<hash>.service.d  # if it has a drop-in
   systemctl --user daemon-reload
   ```

2. In each team, copy the first `allowed_user_ids` entry of
   `configs/slack-bridge.yaml` into `configs/.env` as the **first** entry
   of `SLACK_ALLOWED_USER_IDS` (notify DMs the first id of that list),
   then delete `configs/slack-bridge.yaml`. Until you do, and only while
   pyyaml is installed, notify keeps DMing that file's first id ahead of
   the `.env` list, as it did under the bridge, and logs at INFO that this
   is deprecated. A bare install (no pyyaml) skips the file, logging that
   at DEBUG, and DMs the `.env` list's first id instead.
   `SLACK_CEO_USER_ID`, when set, beats both.
3. Delete the root's `slack-bridge.yaml` (the lane index) and
   `multi-bridge.env`.
4. Remove `SLACK_APP_TOKEN`, `SLACK_NOTIFY_CHANNEL` and `TIGER_MEMORY_CLI`
   from each team's `configs/.env`. In the Slack app, revoke the app-level
   token and turn Socket Mode off. Keep the bot token: notify posts with
   it, and needs only the `chat:write`, `im:write` and `files:write`
   scopes.
5. Delete `~/.local/state/slack-bridge/<team>/` once you no longer need
   it: only the bridge and tiger-memory read its `threads.json`, and 1.0
   has neither. Until you upgrade, a 0.6.x tiger-memory may still read it.

### After you upgrade

- `tigerharness init --refresh --team-dir <team>` prints one note per
  bridge leftover it still finds: the lane file, the root's index and env
  file, the `.env` keys above, and any `slack-bridge-*.service` unit that
  serves the teams root (the team's parent folder). A unit serves the
  root when its `EnvironmentFile`, or the bridges-config that file names
  (`TIGERHARNESS_BRIDGES_CONFIG`), resolves inside the root. A relative
  bridges-config resolves against the unit's own `WorkingDirectory`, and
  the unit's `<unit>.d/*.conf` drop-ins count. It changes none of them.
- `tigerharness dismiss` no longer tears a bridge down. Dismissing a team,
  its reminder names what it finds for the root: the root index's lane for this team, that
  lane's state directory, the root's `multi-bridge.env`, and the bridge
  units that serve the root (matched as above). It does not name the
  team's lane file or `.env` keys, which go with the team folder. It
  still removes the team's Remote Control and drive-timer units.

### Rolling back

Release every claimed journal task first, then pin `tigerharness==0.6.2`,
regenerate the bridge unit with 0.6.2's `tigerharness slack-bridge
gen-service`, and restore the files above from git or a backup.

## CLI and config that changed

| 0.6.x | 1.0 |
|---|---|
| `tigerharness slack-bridge text\|file`, `sb text\|file` | `tigerharness notify text\|file` (same flags) |
| `tigerharness slack-bridge gen-service`, `compact-idle` | gone with the bridge |
| `python -m tigerharness.slack_bridge` (the bridge daemon) | gone; `python -m tigerharness.slack_bridge.notify` stays |
| `tigerharness init --multi-team` / `--no-multi-team` | gone: init writes no bridge files. `--no-slack` still skips `configs/.env` |
| personas.yaml `personas_dir`, `cwd`, `prompt_file`, `extra.add_dirs` | only the bridge read them; new teams do not get them, and an existing roster may keep or drop them |
| `init --persona <N>` writes `personas/<N>/prompt.md` | it writes the agent file `.claude/agents/<N>.md` instead, and sets `autoMemoryDirectory` in `.claude/settings.local.json` ([native-personas.md](native-personas.md)). `init --refresh` makes an agent file from each roster persona's `prompt.md` |
| a persona name with a space (`Chuan Ying`) | refused: the name is the agent file's, and Claude Code takes an agent's name as one word. An existing spaced persona keeps working from its `prompt.md`; `--refresh` names it |
| `dismiss` of a persona removes `personas/<N>/` and `memories/<N>/` | it also removes `.claude/agents/<N>.md` and the notebooks `.claude/agent-memory/<N>/` and `.claude/agent-memory-local/<N>/` |
| the `sweep-memory` skill; drives that read `prompt.md` and the tiger-memory briefing | `sweep-memory` is retired: `init --refresh` deletes a copy that matches a shipped version and leaves an edited one with a note. `drive-journal` and `OPERATING.md` load the task persona from its agent file and its notebook's `MEMORY.md`, and save into that notebook |
| `[slack]` extra: `slack-bolt`, `aiohttp`, `python-dotenv` | empty, so `tigerharness[slack]` still installs; notify uses the standard library. `[all]` is now just `pyyaml` |
| `tigerharness tiger-memory ...` / `tm ...`, and the `tiger-memory` console script | gone with tiger-memory: no sweep, briefing, `doctor`, `pin` or `forget`. `tigerharness memory export` copies each persona's stores into its notebook once ([native-personas.md](native-personas.md#exporting-a-tiger-memory-store)); a unit or cron that runs `tiger-memory` fails until you remove it |
| `tigerharness init --no-memory` | gone: init writes no tiger-memory config at all (no `memories/<N>/tiger-memory.config.yaml`, no `configs/tiger-memory.defaults.yaml`, no `memories/` rules in a new `.gitignore`), so there is nothing to skip. A script that passes it gets a usage error (exit 2) |
| `[memory]` extra | gone; `[all]` carries PyYAML, which `memory export` and the roster reader need. `pip install 'tigerharness[memory]'` installs the package without it, with a warning |
| `journal claim --drive-thread <ts>`, and `claim --driver` reading `TIGERHARNESS_SLACK_THREAD_TS` | gone with the drive-session registry `journal/.drive-sessions.json`, which only told tiger-memory which transcripts to skip. `--drive-thread` is a usage error (exit 2) and the variable is ignored. `--driver` stays on `sweep`, `claim` and `release` as the record of who drove: `claim --driver` still writes the driver's worklog note, and `release --driver --state done` still needs `--output` |
| tiger-memory files a team keeps after the upgrade | `init --refresh` names each, and touches none: `journal/.drive-sessions.json`, `memories/`, `configs/tiger-memory.defaults.yaml`, a SessionStart hook or settings `env` entry (in `.claude/settings.json` or `settings.local.json`) that names tiger-memory or its sweep, and each `personas/<Name>/prompt.md` whose persona has an agent file. It prints names only, never a value |
