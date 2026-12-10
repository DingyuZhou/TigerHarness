# Remote Control: open sessions in a team from your phone

Claude Code's [Remote Control](https://code.claude.com/docs/en/remote-control)
serves a folder on this machine to the Claude app on your phone and to
claude.ai/code. tigerharness runs one always-on server per team as a systemd
user unit, so you can open a session in the team root from anywhere
([ADR 0014](adr/0014-slim-harness-for-a-strong-model.md)).

## Install, check, remove

```bash
tigerharness remote-control install --team-dir <team-root>   # idempotent
tigerharness remote-control show    --team-dir <team-root>   # print the unit, change nothing
tigerharness remote-control remove  --team-dir <team-root>
systemctl --user status claude-rc-<team>
journalctl --user -u claude-rc-<team>
```

`tigerharness init` installs the unit for every new team; `--no-remote-control`
skips it. `tigerharness dismiss` removes it with the team.

**Before the first start, two things are needed:**

- Run `claude` once in the team root and accept the "trust this folder"
  prompt. Until then the server exits with "Workspace not trusted" and the
  unit keeps retrying, backing off to once a minute. Once you accept, it
  comes up on its own.
- Be signed in with the normal claude.ai login (`claude auth login`). API
  keys and `CLAUDE_CODE_OAUTH_TOKEN` cannot start Remote Control.

For the server to start at boot without logging in, run
`sudo loginctl enable-linger $USER` once.

## What the unit does

| Setting | Why |
|---|---|
| `--spawn=same-dir` | Every session works in the live team root. `worktree` would split `journal/` and memory across copies. |
| `--no-create-session-in-dir` | Otherwise each restart adds an empty session to the app's list. |
| `--remote-control-session-name-prefix <team>` | Sessions are listed as `<team>-...`, not `<hostname>-...`. |
| `Restart=always`, back-off 10 s to 1 min | The server exits after about 10 minutes offline by design; this brings it back. systemd resets the back-off only on a manual start, so the ceiling is kept low. |
| `Environment="PATH=..."` | A user unit gets only `/usr/bin:/bin`, which would hide `claude`, `git`, `uv` from sessions. The PATH is captured at install time, minus `/nix/store` and virtualenv entries. The folder holding the team's `tigerharness` comes last (`<team>/.venv/bin`, else `<team>/../.venv/bin`, else the one on PATH unless it is a throwaway one: the Nix store, a temp dir or `/tmp`, a tool cache, or a git worktree), so skills can run `tigerharness journal ...` from a phone session while `python3` stays the system one. |
| `~/.local/bin/claude` (not resolved) | The native installer moves this link on update, so the unit follows new versions. |
| `Environment=TIGERHARNESS_RC_UNIT=<unit>` | Every phone session inherits it. A command run from a phone session knows it lives inside the unit: `install` writes the change but defers the restart (it would end the session), and `remove`/`dismiss` refuse. Run those from a terminal. |

A reinstall keeps the installed unit's PATH, so running `install` from a
different shell is not a change and does not restart the server. The one
exception: a unit written before the `tigerharness` folder was added gains
it on its next `install`. That line is the only change, and the server
restarts once to pick it up (deferred when run from a phone session).

The unit belongs to a team by content: its `WorkingDirectory=` is the team
root (the last assignment, absolute paths only). Two teams with the same
folder name in different roots would want the same unit name; `install`
refuses that (`--force` repoints it). It also refuses when another unit
already serves the team, since two servers on one folder would compete.

## Limits worth knowing

These come from Claude Code and cannot be changed:

- After a restart, expect to start new sessions; the old transcripts stay on
  this machine. A server brings its sessions back only within about 4 hours
  of stopping, and Claude Code's documentation says one started with
  `--no-create-session-in-dir`, as this one is, archives them when it is
  stopped.
- Push notifications come only from inside a Remote Control session. Work
  that runs unattended (the [drive timer](drive-timer.md)) still reaches you
  through Slack `notify`.
- While a session is connected, its transcript is also stored on Anthropic's
  servers. The machine opens no inbound ports and only connects out over
  HTTPS.
- Your claude.ai account is what guards access, so turn on two-factor
  login.
