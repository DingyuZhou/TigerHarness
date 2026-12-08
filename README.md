# TigerHarness

[![PyPI](https://img.shields.io/pypi/v/tigerharness.svg)](https://pypi.org/project/tigerharness/)
[![Python](https://img.shields.io/pypi/pyversions/tigerharness.svg)](https://pypi.org/project/tigerharness/)
[![License](https://img.shields.io/pypi/l/tigerharness.svg)](https://github.com/DingyuZhou/TigerHarness/blob/main/LICENSE)

A vendor-agnostic agent harness for Claude Code and OpenAI Codex:
iterative task execution, Slack integration, and persistent memory
management.

> **Docs:** [`docs/INDEX.md`](docs/INDEX.md) is the home — it routes you to the
> right doc in one hop (and separates current reference from design history).

## Sub-packages

| Package | Description |
|---|---|
| `tigerharness.agent_sdk` | Backend-agnostic agent SDK. Same caller code, swappable runtimes: the `claude -p` subprocess backend and the `codex exec` subprocess backend (OpenAI's Codex CLI), with a shared typed event/retry/error model. Both are subscription-billed CLIs; the API-key SDK backends were removed in [ADR 0014](docs/adr/0014-slim-harness-for-a-strong-model.md). Which one a persona runs on is declared per persona in `configs/personas.yaml` (`vendor: claude \| chatgpt`, with a team default) — see [ADR 0011](docs/adr/0011-model-vendors-per-persona.md). |
| `tigerharness.journal` | **File-based subscription backend.** Routes agent work through the interactive agent app (Claude Code or Codex, per persona) so it counts against a monthly subscription instead of token-billed API. Single-persona tasks (`kind=task`) from a PRD, worked through gates (`claim` / `release` / `step-done`) that write persona-stamped worklog notes (the per-persona memory rail) and refuse to mark work done without one; `abort` closes a task without finishing it. Crash-safe by lease: tasks classify idle/busy/crashed and a fresh session resumes an idle or crashed task from its `next_action`. Team-pinned scheduling: every task records the journal root it was scheduled into (provenance), `journal new` refuses to fall back silently to the per-user journal, and the sweep flags misplaced tasks. 10 CLI verbs under `journal`. The multi-persona `kind=workflow` was removed in [ADR 0014](docs/adr/0014-slim-harness-for-a-strong-model.md); an old journal's workflow tasks are listed as retired and never driven. See [docs/journal.md](docs/journal.md), [docs/journal-instant-resume.md](docs/journal-instant-resume.md). |
| `tigerharness.drive_timer` | **Journal drive timer.** `tigerharness drive-timer install` adds a systemd user timer per team. Every few minutes it runs `tigerharness journal due`, a read-only check that costs a file walk; when work is due it starts one `claude -p` session that runs the `drive-journal` skill. Off by default. It refuses to drive when a session would bill the API. Replaces the autodrive daemon ([ADR 0014](docs/adr/0014-slim-harness-for-a-strong-model.md)). See [docs/drive-timer.md](docs/drive-timer.md). |
| `tigerharness.ask` | **Call another vendor.** `tigerharness ask codex review.md` sends one prompt to `codex exec` (or `claude -p`) and prints the answer: an independent review from a second vendor in one command. Read-only by default; refuses (exit 3) when the CLI would bill the API. See [docs/ask.md](docs/ask.md). |
| `tigerharness.slack_bridge` | **Slack notify, outbound only.** `tigerharness notify text\|file` (or `python -m tigerharness.slack_bridge.notify`) sends a DM, a channel message or a file with the team's bot token, using only the standard library. The inbound Socket Mode bridge was retired in [ADR 0014](docs/adr/0014-slim-harness-for-a-strong-model.md); phone sessions use [Remote Control](docs/remote-control.md). See [docs/notify.md](docs/notify.md). |
| `tigerharness.tiger_memory` | Persistent **bounded** agent memory: three self-pruning stores (skills/must_remember/topics) projected into an index-only session-start briefing, with forgetting via staged compaction ([ADR 0007](docs/adr/0007-topic-store-revamp.md)). Includes the team-wide sweep protocol (`sweep-plan`/`sweep-done`/`sweep-complete`/`sweep-release` under a lease, watermark, and per-wake cap), a lazy team event log ([ADR 0008](docs/adr/0008-team-event-log.md)), and subscription-rail staging (`plan`, `ingest-extraction`/`ingest-staged`) so memory extraction bills to the subscription. Sources: Claude Code transcripts (`claude_code`), Codex session rollouts (`codex`), Slack threads and journal worklogs; a team sweep can be restricted to one vendor/model lane (`sweep-plan --lane-of`). See [docs/tiger-memory.md](docs/tiger-memory.md), [docs/tiger-memory-sweep-protocol.md](docs/tiger-memory-sweep-protocol.md). |

## Bundled agent skills (Claude Code + Codex)

`tigerharness init` installs five skills into a new team's
`.claude/skills/` — one vendor-neutral copy that Claude Code reads there
and Codex reads through the `.agents/skills` symlink: `drive-journal`
(the subscription drive loop), `journal-new` (task scaffolding),
`sweep-memory` (the team-wide memory sweep), `slack-notify`
(proactive Slack messages), and `tigerharness-basics` (how to operate
the team itself: the CLI, the file layout, recruiting personas).
Refreshes are hash-aware: a skill that still
matches a previously shipped version is updated in place, while a
hand-edited skill is left alone (`src/tigerharness/init.py`). A retired
skill (`journal-autodrive`, `workflow-append-steps`) is deleted on
refresh only if it matches a shipped version; otherwise `init` leaves it
and says so. `tigerharness init --refresh` treats the journal's
`OPERATING.md` the same way, and replaces a changed `AGENTS.md` passage
only where the team's file still holds the shipped text.

## Installation

Pick the strategy that matches how you want to use tigerharness:

### Option A — Scope it to one folder (recommended for teams)

Best when you want a self-contained `teams/` directory that owns its
own `tigerharness` install — nothing global, nothing borrowed:

```bash
mkdir -p ~/projects/teams && cd ~/projects/teams
uv init --bare                       # creates a minimal pyproject.toml
uv add 'tigerharness[all]'           # adds dep, creates .venv + uv.lock
uv run tigerharness init             # interactive team scaffolder
```

`tigerharness` only exists inside this folder's `.venv`; from then on
you invoke it with `uv run tigerharness ...`.

### Option B — Install as a global CLI

Best when you want `tigerharness` available everywhere, like `git` or `gh`:

```bash
uv tool install 'tigerharness[all]'  # one-time; puts `tigerharness` on PATH
tigerharness init                    # works from any directory
```

Equivalent with pipx: `pipx install 'tigerharness[all]'`.

### Option C — Traditional pip into an active venv

```bash
python -m venv .venv && source .venv/bin/activate
pip install 'tigerharness[all]'
tigerharness init
```

### Choosing extras

`tigerharness` has **zero hard dependencies** by design. Optional features
are gated behind extras so you don't pay disk/install cost for things
you don't use:

| Extra | Pulls in | Enables / required for |
|---|---|---|
| *(none)* | — | `init` scaffolder, `dismiss` teardown, the `journal` subscription backend, `drive-timer`, `notify` (Slack DMs and files), and the `claude_p` / `codex_exec` subprocess backends |
| `[slack]` | nothing | Kept empty so old install commands still work: the inbound bridge it served was retired in 1.0, and `notify` needs no extra |
| `[memory]` | `pyyaml` | `tiger-memory` (per-persona persistent memory) and reading `configs/personas.yaml` for per-persona vendor/model resolution (without it every persona falls back to `claude`) |
| `[all]` | union of everything above | Everything works out of the box |

In practice that means `'tigerharness[memory]'` (or `[all]`, which is
the same today).

> **Heads up:** the install commands quote the extras
> (`'tigerharness[all]'`) because zsh treats `[` as a glob character.
> In bash you can drop the quotes, but quoting always works.

## Quick start

> **Standing up a whole team, not just running `init`?** `init` is a
> scaffolder — it writes files and stops. Everything that makes a team *live*
> (the Slack bot token, Remote Control, the drive timer, the journal queue, memory) is a
> separate step. The ordered day-one path, each step with a verification that
> fails loudly, is [`docs/new-team-setup.md`](docs/new-team-setup.md).

### Scaffold a team and its first persona

`tigerharness init` is interactive — it walks you through:

1. Persona name + team (pick an existing team or create one).
2. Optional toggles: the Slack `.env` template (the bot token `notify`
   sends with) and the per-persona memory config.
3. For a new team: which model vendor it defaults to — Claude
   (`claude -p`) or ChatGPT (`codex exec`) — and an optional default
   model. Written to `configs/personas.yaml`; `--vendor` / `--model`
   skip the prompt and `--yes` takes Claude. Any persona can override
   with its own `vendor:` / `model:` in that file.
4. The new team's goal (one sentence, seeds the charter's Mission) and
   the persona's initial traits (recorded in its prompt) — `--goal` /
   `--traits` skip the prompts.

The memory store is auto-initialized for each new persona with both
transcript sources wired in (the Claude Code project path, auto-detected
from the team root, and the Codex sessions tree), so the user never has
to come back and edit placeholders. Every persona always belongs to a
team, and a team is a self-contained directory.

Every team gets two governance folders alongside the runtime config:
`charter/` holds the team's operating manual (mission, scope, allowed
write zones, working conventions, first-read checklist for new
personas) and `knowledge/` holds the team's curated, lazy-loaded
reference base. The generated persona prompt wires both into each
persona's first-read flow, so they're load-bearing from day one
rather than decorative.

```
tigers/
├── AGENTS.md                      # vendor-neutral session bootstrap (which persona you are,
│                                  #   where the manual lives, the runtime glossary)
├── CLAUDE.md                      # imports AGENTS.md so Claude Code loads it
├── .gitignore                     # secrets + runtime state (topped up by `init --refresh`)
├── .claude/
│   ├── settings.json             # wires TIGERHARNESS_PERSONAS_CONFIG
│   └── skills/                   # bundled skills (drive-journal, journal-new,
│                                 #   slack-notify, sweep-memory,
│                                 #   tigerharness-basics)
├── .agents/
│   └── skills -> ../.claude/skills   # symlink: Codex discovers the same skills
├── configs/
│   ├── personas.yaml              # team registry + default model vendor (auto-updated)
│   ├── repos.yaml                 # path map: team_root + the project the team works on
│   ├── tiger-memory.defaults.yaml # team-wide memory defaults (per-persona configs inherit)
│   └── .env                       # Slack bot token + user id for notify (gitignored)
├── charter/
│   └── README.md                  # team's mission, scope, conventions
│                                  # (single entry point for personas)
├── knowledge/
│   └── README.md                  # curated, lazy-loaded reference base
├── skills/
│   └── README.md                  # drop team-shared skills here
├── personas/
│   ├── chief/
│   │   └── prompt.md              # the persona's system prompt
│   └── scout/
│       └── prompt.md
└── memories/
    ├── chief/
    │   └── tiger-memory.config.yaml   # per-persona memory config
    │                                  #   (claude_code + codex sources)
    └── scout/
        └── tiger-memory.config.yaml
```

Persona and team names are space-separated words: letters, digits,
`-`, and `_`, each word starting with a letter or digit, single
spaces between words (so `chief`, `scout-7`, and `Chuan Ying` are all
valid; leading, trailing, or consecutive spaces are not). Paths
printed by init are shell-quoted when a name contains a space.

```bash
# Fully interactive — prompts for persona name, team, slack/memory opts
tigerharness init

# Non-interactive — creates team 'tigers' with persona 'chief'
tigerharness init --persona chief --team tigers --yes

# Names may contain single internal spaces
tigerharness init --persona 'Chuan Ying' --team tigers --yes

# Add a second persona to the same team
tigerharness init --persona scout --team tigers --yes

# Skip Slack or memory generation
tigerharness init --persona chief --team tigers --no-memory --no-slack --yes
```

### Tear down a team or persona

`tigerharness dismiss` is the symmetric counterpart of `init` — it
removes a team (or a single persona inside a team) and all of the
associated state: configs, prompts, per-persona memory data, and the
team's Remote Control and drive-timer units (matched by content, never by
name). A Slack bridge left from 0.6.x is not torn down: dismiss names its
files and units and points at
[`docs/migrating-to-1.0.md`](docs/migrating-to-1.0.md).

The command is always interactive and gated behind two confirmations
(a backup acknowledgement and a type-the-name check), so it's hard to
fire by accident:

```bash
# Walks you through: pick team-or-persona → preview → backup confirm
# → type the name → execute. Out of scope: deleting the Slack app on
# api.slack.com (the command prints a manual reminder).
tigerharness dismiss

# Same flow but exits after the preview — useful for checking what
# would happen without touching anything.
tigerharness dismiss --dry-run
```

Refusals are deliberate, not bugs:

- Dismissing the **last** persona of a team is refused — use team-level
  dismissal instead, or add another persona first.
- Dismissing a persona that's the team's `default_persona` in
  `configs/personas.yaml` is refused — pick a new default there first,
  then re-run.

### Journal (subscription backend)

```bash
# 1. Point tigerharness at your team's persona registry
export TIGERHARNESS_PERSONAS_CONFIG=./tigers/configs/personas.yaml

# 2. Scaffold a task for a persona (the drive-journal skill works it)
tigerharness journal new --kind task --persona chief --prd brief.md

# 3. Check the queue
tigerharness journal list

# 4. Sweep state (archives done, classifies in-progress)
tigerharness journal sweep
```

### Slack notify

Slack is outbound only: personas and services send, nothing listens.

```bash
# 1. In <team>/configs/.env (bot scopes chat:write, im:write, files:write):
#    SLACK_BOT_TOKEN=xoxb-...  SLACK_ALLOWED_USER_IDS=U0123ABC
# 2. From the team root:
tigerharness notify text "Build finished"
tigerharness notify file --file /tmp/chart.png --comment "Results"
```

See [`docs/notify.md`](docs/notify.md). A team on 0.6.x retires its
inbound bridge with [`docs/migrating-to-1.0.md`](docs/migrating-to-1.0.md).

### Tiger memory

Each persona has its own memory config under
`tigers/memories/<persona>/tiger-memory.config.yaml`. `init` fills in
both transcript sources (the Claude Code project path detected from the
team root, and the Codex sessions tree), so it works as-is; to also
ingest the persona's journal work, add a `journal_worklog` source (see
[docs/per-persona-journal-memory.md](docs/per-persona-journal-memory.md)).
Then:

`--config` is a top-level option for the `tiger-memory` sub-command, so
it must appear **before** the verb:

```bash
# Save typing — the same path is reused everywhere
CFG=tigers/memories/chief/tiger-memory.config.yaml

# 1. Initialize the memory store (per persona)
tigerharness tiger-memory --config $CFG init

# 2. Rebuild the session-start briefing (no model call; the in-session
#    `sweep-memory` skill does the actual extraction)
tigerharness tiger-memory --config $CFG rebuild

# 3. Search memory
tigerharness tiger-memory --config $CFG search "solar energy"

# 4. Pin a must-memorize fact
tigerharness tiger-memory --config $CFG pin "Prefers solar over wind"
```

## Configuration

All paths are resolved from environment variables -- no hardcoded paths.
"Where" says which file a variable belongs in: the **team `configs/.env`**
(per-team, parsed by `notify` into its own dict; never pollutes the
process env) or the **session / process env** of whatever CLI or agent
session is running.

| Variable | Where | Default | Description |
|---|---|---|---|
| `TIGERHARNESS_PERSONAS_CONFIG` | `.claude/settings.json` (written by `init`) or session env | (none) | Path to the team's `configs/personas.yaml` for journal verbs run inside a session |
| `SLACK_BOT_TOKEN` | team `configs/.env` | (none) | Bot token `notify` posts with |
| `SLACK_ALLOWED_USER_IDS` | team `configs/.env` | (none) | Comma-separated Slack user IDs; the first is `notify`'s DM target |
| `TIGERHARNESS_SLACK_ENV` | notify CLI process env | (none → `./.env`, then `./configs/.env`) | Explicit `.env` path for the notify CLI's credential lookup |
| `TIGER_MEMORY_CONFIG` | session / process env | (none) | Path to tiger-memory YAML config |
| `TIGERHARNESS_JOURNAL_DIR` | session / process env | the team root's `journal/` when the cwd is a team dir, else `$XDG_STATE_HOME/tigerharness-journal` (`~/.local/state/…`) | Overrides the journal root |
| `TIGERHARNESS_LOG_LEVEL` | session / process env | `WARNING` (`notify`: `INFO`) | Log level for every tigerharness CLI |

## Examples

See [`examples/`](examples/) for a fully-populated sample team folder
(`examples/tigers/`) and standalone reference configs:
- [`examples/tigers/`](examples/tigers/) -- sample team scaffolded by `tigerharness init --yes` (regenerated, never hand-edited; see [CONTRIBUTING](CONTRIBUTING.md#examples))
- [`tiger-memory.config.yaml`](examples/tiger-memory.config.yaml) -- annotated memory config (standalone)
- [`env.example`](examples/env.example) -- team `configs/.env` template: the Slack bot token and user id `notify` reads (standalone)

## Requirements

- Python 3.11+
- For the default `claude_p` backend: the [Claude Code CLI](https://docs.claude.com/en/docs/claude-code) (`claude`) on `PATH`.
- For the `codex_exec` backend (personas with `vendor: chatgpt`): the [Codex CLI](https://github.com/openai/codex) (`codex`) on `PATH`, signed in with `codex login`.

## Known limitations & roadmap

Gaps we've hit in real use, tracked here so they can be picked up later. None of these block normal use once the listed workaround is applied.

### Agent Slack notifications

- **`--channel` needs the bot in that channel.** `notify text --channel C...` posts as the team's bot, so the bot must be **invited to the channel** first (`/invite @BotName` in Slack). Without it, `chat.postMessage` returns `channel_not_found`; `notify` logs the error and exits 1, and `drive-timer status` shows the failure count (see [docs/notify.md](docs/notify.md#when-nothing-arrives)). DMs need no invite.
- **Agents need `.claude/settings.json` + skills to send proactive DMs.** Agents use the `slack-notify` skill to send per-iteration updates via `tigerharness notify`. Without `.claude/settings.json` (which wires `TIGERHARNESS_PERSONAS_CONFIG`) and `.claude/skills/slack-notify/SKILL.md` (which teaches the agent the notify CLI exists), the agent doesn't know how to send Slack messages. As of v0.2.1+, `tigerharness init` scaffolds these automatically for new teams. Existing teams adopt them with `tigerharness init --refresh`, which installs any missing skills, refreshes un-customized ones to the latest, recreates the `.agents/skills` symlink if missing, and tops up `.gitignore` with any newly-shipped rule — without clobbering hand edits.

### `tigerharness init`

- **Auto-init of the tiger-memory store fails intermittently** with `CalledProcessError` during `tigerharness init`'s last step. Running `tigerharness tiger-memory --config <path> init` by hand afterward always succeeds, suggesting environment propagation in the `sys.executable -m tigerharness ...` subprocess is the moving part. A direct in-process call would remove it.

## License

MIT
