# TigerHarness

[![PyPI](https://img.shields.io/pypi/v/tigerharness.svg)](https://pypi.org/project/tigerharness/)
[![Python](https://img.shields.io/pypi/pyversions/tigerharness.svg)](https://pypi.org/project/tigerharness/)
[![License](https://img.shields.io/pypi/l/tigerharness.svg)](https://github.com/DingyuZhou/TigerHarness/blob/main/LICENSE)

A small harness that turns a folder into a team of Claude Code personas:
a durable task journal, a systemd timer that works it, an always-on
Remote Control server so you can reach the team from your phone, Slack
notifications, and a notebook per persona (Claude Code's agent memory).
OpenAI Codex can be called in for a second opinion.

> **Docs:** [`docs/INDEX.md`](docs/INDEX.md) routes you to the right doc in
> one hop. Setting up a team? [`docs/new-team-setup.md`](docs/new-team-setup.md).
> Moving a 0.6.x team? [`docs/migrating-to-0.7.md`](docs/migrating-to-0.7.md).

## What's in the box

| Command / package | What it does |
|---|---|
| `tigerharness init` | Scaffolds a team folder and its personas: agent files, notebooks, the charter, the bundled skills, the hard-limits guard, the board watch (a session wakes when a task on the board finishes) and the stop check (a session hears when its task should stop). `init --refresh` brings an existing team current without overwriting edits. |
| `tigerharness journal` (`tigerharness.journal`) | The file-based task queue. A task is a folder with a brief, a `status.json` and a progress log; any agent session can claim one, work it and release it. A claim records the session's process, so a crashed session's task is picked up as soon as the process is gone, and a per-task lock keeps two sessions from both winning. Fourteen verbs; see [docs/journal.md](docs/journal.md). |
| `tigerharness drive-timer` | A systemd user timer per team. Every few minutes it runs `journal due`, a read-only check that costs a file walk; when work is due it starts one `claude -p` session running the `drive-journal` skill. Off by default, and it refuses to drive when a session would bill the API. See [docs/drive-timer.md](docs/drive-timer.md). |
| `tigerharness remote-control` | An always-on Claude Code Remote Control server per team (a systemd user unit), so you can open sessions in the team folder from the Claude app. See [docs/remote-control.md](docs/remote-control.md). |
| `tigerharness notify` (`tigerharness.slack_bridge`) | Sends a Slack DM, channel message or file with the team's bot token, using only the standard library. Send-only. See [docs/notify.md](docs/notify.md). |
| `tigerharness ask` | Sends one prompt to `codex exec` (or `claude -p`) and prints the answer: an independent review from another vendor in one command. Read-only by default; refuses when the CLI would bill the API. See [docs/ask.md](docs/ask.md). |
| `tigerharness memory export` | Copies a 0.6.x team's tiger-memory stores into the personas' notebooks, once. See [docs/native-personas.md](docs/native-personas.md). |
| `tigerharness dismiss` | Tears down a team or a persona, including the team's Remote Control and drive-timer units. |
| `tigerharness.agent_sdk` | A typed, backend-agnostic Python API over the `claude -p` and `codex exec` CLIs, with a backend chosen per persona in `configs/personas.yaml`. See [docs/agent_sdk.md](docs/agent_sdk.md). |

## Bundled agent skills (Claude Code + Codex)

`tigerharness init` installs four skills into a team's `.claude/skills/`,
worded for every vendor; Codex reads the same files through the
`.agents/skills` symlink:

- `drive-journal`: claim one task, work it until it is done, blocked or
  needs the Operator, release it;
- `journal-new`: turn a request into a queued task;
- `slack-notify`: message the Operator;
- `tigerharness-basics`: how to operate the team itself (the CLI, the
  file layout, adding a persona).

`tigerharness init --refresh` updates a skill only while it still matches
a version tigerharness shipped, so a skill you edited is left alone and
listed. A retired skill (`journal-autodrive`, `workflow-append-steps`,
`sweep-memory`) is deleted the same way: only while unedited. The journal's
`OPERATING.md` and the shipped passages of `AGENTS.md` follow the same rule.

## Installation

### Option A: scoped to one folder (recommended for teams)

A `teams/` folder that owns its own install:

```bash
mkdir -p ~/projects/teams && cd ~/projects/teams
uv init --bare                       # a minimal pyproject.toml
uv add 'tigerharness[all]'           # .venv + uv.lock
uv run tigerharness init             # interactive team scaffolder
```

`tigerharness` then exists only in this folder's `.venv`; run it as
`uv run tigerharness ...`.

### Option B: a global CLI

```bash
uv tool install 'tigerharness[all]'  # or: pipx install 'tigerharness[all]'
tigerharness init
```

### Option C: pip into an active venv

```bash
python -m venv .venv && source .venv/bin/activate
pip install 'tigerharness[all]'
tigerharness init
```

### Extras

`tigerharness` has no required dependencies.

| Extra | Pulls in | Needed for |
|---|---|---|
| *(none)* | nothing | `init`, `dismiss`, `journal`, `drive-timer`, `remote-control`, `notify`, `ask`, and the `claude_p` / `codex_exec` backends |
| `[all]` | `pyyaml` | reading `configs/personas.yaml`: roster aliases and per-persona vendors (without it every persona falls back to `claude`), `init --refresh`'s agent files, and `memory export` |
| `[slack]` | nothing | kept so older install commands still work; `notify` needs no extra |

In practice, install `'tigerharness[all]'`. The quotes matter in zsh,
which treats `[` as a glob character.

## Quick start

`init` writes files and stops. The steps that make a team live (the Slack
token, Remote Control, the drive timer, the first task), each with a check,
are in [`docs/new-team-setup.md`](docs/new-team-setup.md).

### Scaffold a team and its first persona

`tigerharness init` asks for the persona and team (or picks an existing
team), then, for a new team: whether to write the Slack `.env` template,
the default model vendor (`claude` or `chatgpt`), the team's goal (it
seeds the charter's Mission), the persona's traits, whether to run a
Remote Control server (default yes), and whether to install the drive
timer (default no). Flags answer each question up front. No model is
asked for: a persona runs on the model of the session it works in
([which model a persona uses](docs/native-personas.md#which-model-a-persona-uses)).

```bash
# Interactive
tigerharness init

# Non-interactive: team 'tigers' with persona 'chief'
tigerharness init --persona chief --team tigers --yes

# A second persona on the same team
tigerharness init --persona scout --team tigers --yes

# No Slack template, no Remote Control server
tigerharness init --persona chief --team tigers --no-slack --no-remote-control --yes
```

Run these from the folder that holds your teams: `--team tigers` means
`./tigers`. A persona name is one word of letters, digits, `-` and `_`,
because it names the persona's agent file; a team name may also contain
single spaces.

Each persona is an agent file, `.claude/agents/<persona>.md`, whose body
is its prompt, and keeps a notebook, `.claude/agent-memory/<persona>/`.
The default persona runs as the main session, and its notebook loads
there through `autoMemoryDirectory` in `.claude/settings.local.json`
([docs/native-personas.md](docs/native-personas.md)). `charter/` is the
team's operating manual and `knowledge/` its reference notes; every
persona reads the charter first.

```
tigers/
├── AGENTS.md                      # session bootstrap: which persona you are, where the manual is
├── CLAUDE.md                      # imports AGENTS.md so Claude Code loads it
├── .gitignore                     # secrets and machine-local state
├── .claude/
│   ├── settings.json              # the hard-limits, board-watch and stop-check hooks
│   ├── settings.local.json        # autoMemoryDirectory (machine-local, gitignored)
│   ├── hooks/hard-limits.py       # denies force-pushes, pushes to main, blanket adds, ...
│   ├── hooks/board-watch.py       # wakes an open session when a task finishes
│   ├── hooks/stop-check.py        # tells a session that its task should stop
│   ├── agents/
│   │   ├── chief.md               # a persona: its agent file (memory: project)
│   │   └── scout.md
│   ├── agent-memory/
│   │   └── chief/MEMORY.md        # its notebook's index (appears with the first note)
│   └── skills/                    # the four bundled skills
├── .agents/
│   └── skills -> ../.claude/skills   # the same skills, for Codex
├── configs/
│   ├── personas.yaml              # roster, default persona, default model vendor
│   ├── repos.yaml                 # the project the team works on
│   └── .env                       # Slack bot token + user id for notify (gitignored)
├── charter/README.md              # mission, scope, write zones, conventions
├── knowledge/README.md            # the team's reference notes
└── skills/README.md               # team-made skills go here
```

[`examples/tigers/`](examples/tigers/) is this layout as `init` writes it.

### Tear down a team or persona

`tigerharness dismiss` undoes `init`: a team, or one persona in it, with
its agent file, notebooks and roster entry. Dismissing a team also stops
and removes its Remote Control and drive-timer units, matched by the
folder they run in, never by name. It always asks twice (a backup
acknowledgement, then the name typed out):

```bash
tigerharness dismiss            # pick, preview, confirm, remove
tigerharness dismiss --dry-run  # print the plan and stop
```

It refuses a team's last persona (dismiss the team instead) and the
team's `default_persona` (pick a new default in `configs/personas.yaml`
first). Deleting the Slack app is left to you.

### Journal

Run journal commands from the team folder; the journal is its
`journal/`.

```bash
cd tigers
tigerharness journal new --persona chief --prd brief.md   # queue a task
tigerharness journal list                                 # what is queued
tigerharness journal due; echo $?                         # 0 work is due, 10 nothing is (or no drive slot is free, or the Claude plan is nearly used up)
```

A session works a task through the `drive-journal` skill; the drive timer
does the same unattended. See [docs/journal.md](docs/journal.md).

### Slack notify

```bash
# In <team>/configs/.env (bot scopes chat:write, im:write, files:write):
#   SLACK_BOT_TOKEN=xoxb-...  SLACK_ALLOWED_USER_IDS=U0123ABC
# Then, from the team folder:
tigerharness notify text "Build finished"
tigerharness notify file --file /tmp/chart.png --comment "Results"
```

See [docs/notify.md](docs/notify.md).

## Configuration

Paths come from the team folder and environment variables, never from
hardcoded locations. "Where" says which file a variable belongs in: the
team's **`configs/.env`** (read by `notify` into its own dict, never
exported to the process) or the **environment** of the command or
session.

| Variable | Where | Default | Description |
|---|---|---|---|
| `SLACK_BOT_TOKEN` | `configs/.env` | (none) | Bot token `notify` posts with |
| `SLACK_ALLOWED_USER_IDS` | `configs/.env` | (none) | Comma-separated Slack user ids; the first is `notify`'s DM target |
| `TIGERHARNESS_SLACK_ENV` | environment | `./.env`, then `./configs/.env` | The `.env` file `notify` reads |
| `TIGERHARNESS_JOURNAL_DIR` | environment | the team folder's `journal/` when run from a team folder, else `$XDG_STATE_HOME/tigerharness-journal` | Overrides the journal root |
| `TIGERHARNESS_LOG_LEVEL` | environment | `WARNING` (`notify`: `INFO`) | Log level for every tigerharness CLI |
| `TIGERHARNESS_PERSONAS_CONFIG` | `.claude/settings.json` of a 0.6.x team | (none) | Read by nothing: tigerharness finds the roster from the team folder. 0.6.x `init` wrote it; 0.7 does not, and `init --refresh` names it for you to delete |

## Examples

- [`examples/tigers/`](examples/tigers/): a team as `tigerharness init`
  writes it (two personas, regenerated rather than hand-edited; see
  [CONTRIBUTING](CONTRIBUTING.md#examples)).
- [`examples/env.example`](examples/env.example): the `configs/.env`
  template `notify` reads.

## Requirements

- Python 3.11+ on Linux. Remote Control and the drive timer are systemd
  user units; the journal identifies a session's process through `/proc`.
- The [Claude Code CLI](https://docs.claude.com/en/docs/claude-code)
  (`claude`), signed in with the claude.ai login.
- For `ask codex` or personas on `vendor: chatgpt`: the
  [Codex CLI](https://github.com/openai/codex) (`codex`), signed in with
  `codex login`.

## Known limitations

- **`notify --channel` needs the bot in that channel.** Invite it first
  (`/invite @BotName`); otherwise Slack returns `channel_not_found`,
  `notify` exits 1, and `drive-timer status` counts the failure. DMs need
  no invite.
- **Remote Control limits come from Claude Code.** A server restores its
  sessions only after an outage shorter than about 4 hours, and phone push
  notifications come only from inside a Remote Control session, which is
  why unattended drives report through Slack
  ([docs/remote-control.md](docs/remote-control.md#limits-worth-knowing)).
- **A team scaffolded by an older tigerharness** lacks newer shipped
  files until you run `tigerharness init --refresh` in it.

## License

MIT
