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

1. Stop the bridge unit for the teams root and remove it:

   ```bash
   systemctl --user disable --now slack-bridge-<root>-<hash>.service
   rm ~/.config/systemd/user/slack-bridge-<root>-<hash>.service
   rm -r ~/.config/systemd/user/slack-bridge-<root>-<hash>.service.d  # if it has a drop-in
   systemctl --user daemon-reload
   ```

2. In each team, move the first `allowed_user_ids` entry of
   `configs/slack-bridge.yaml` into `SLACK_ALLOWED_USER_IDS` in
   `configs/.env`, then delete `configs/slack-bridge.yaml`. Until you do,
   notify keeps DMing that file's first id, ahead of the `.env` list as
   it did under the bridge, and logs that this is deprecated.
3. Delete the root's `slack-bridge.yaml` (the lane index) and
   `multi-bridge.env`.
4. Remove `SLACK_APP_TOKEN`, `SLACK_NOTIFY_CHANNEL` and `TIGER_MEMORY_CLI`
   from each team's `configs/.env`. In the Slack app, revoke the app-level
   token and turn Socket Mode off. Keep the bot token: notify posts with
   it, and needs only the `chat:write`, `im:write` and `files:write`
   scopes.
5. Leave `~/.local/state/slack-bridge/<team>/` for now: tiger-memory reads
   its `threads.json` until tiger-memory itself retires. Delete it after
   that. A persona's `tiger-memory.config.yaml` may keep its
   `slack_thread` source and `persona:` filters: they still attribute the
   sessions the bridge recorded, and sessions started after it stops have
   no bridge record, so those filters treat them as unattributed.

### After you upgrade

- `tigerharness init --refresh --team-dir <team>` prints one note per
  bridge leftover it still finds: the lane file, the root's index and env
  file, the `.env` keys above, and any `slack-bridge-*.service` unit whose
  `EnvironmentFile` resolves into the teams root. It changes none of them.
- `tigerharness dismiss` no longer tears a bridge down. It names the same
  leftovers (and the lane's state directory) in its reminder, and still
  removes the team's Remote Control and drive-timer units.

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
| `[slack]` extra: `slack-bolt`, `aiohttp`, `python-dotenv` | empty, so `tigerharness[slack]` still installs; notify uses the standard library. `[all]` is now just `pyyaml` |
