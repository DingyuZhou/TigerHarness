# slack-bridge

## At a glance
- **What:** one Socket-Mode bridge process serving 1..N teams (lanes) — DMs
  and @mentions in, persona replies in-thread, with a `notify` CLI for
  proactive messages.
- **When you need it:** standing up / operating the bridge, multi-lane config,
  or migrating off the removed single-tenant mode (ADR 0009).
- **Must-not-miss:** `dismiss` is scoped to the operated root by content (the
  2026-06-12 cross-root incident class) — see "The bridge: one process, 1..N
  lanes" below.

Slack Socket Mode bridge that connects allowlisted users to a team
persona's agent (Claude Code or Codex, per the persona's vendor) via DM
or @mention.

## What it does

1. Listens for Slack DMs and @mentions via Socket Mode (no public URL needed).
2. Downloads any file attachments and stages them on disk.
3. Dispatches the message to the persona's vendor backend session
   (`claude -p` or `codex exec`).
4. Posts the agent's reply back into the same Slack thread.
5. Persists thread-to-session mappings so conversations survive restarts.

## Architecture

```
Slack Socket Mode
    |
    v
AsyncApp (slack-bolt)
    |-- handle_message (DMs)
    |-- handle_mention (@bot in channels)
    v
SlackBridge
    |-- ThreadStore (persist thread->session)
    |-- FileDownloader (stage attachments)
    |-- agent-sdk backend (per-persona vendor: claude_p / codex_exec)
    v
Reply posted to thread
```

## Key modules

| Module | Purpose |
|---|---|
| `bridge.py` | SlackBridge class: routing, dispatch, thread management |
| `config.py` | BridgeConfig dataclass + shared config primitives |
| `persistence.py` | ThreadStore (thread->session map) + SeenLedger (per-channel delivery watermark) |
| `reconnect.py` | Socket liveness watchdog + on-reconnect catch-up replay |
| `downloader.py` | SlackFileDownloader + prompt augmentation |
| `history.py` | Thread-history fetch + transcript for untracked-thread joins |
| `notify.py` | Outbound: SlackNotifier (text DM + file upload) + CLI |
| `multi.py` | Multi-team bridge loader (per-team lanes from a bridges config) |
| `router.py` | One-shot LLM persona routing (sticky per thread) |
| `idle_compact.py` | Idle compaction pass (ADR 0004): one `/compact` turn on an idle, oversized `claude_p` session; other vendors skipped |
| `progress.py` | Turn-progress heartbeats to the ops-log channel for long turns |
| `notify_health.py` | Transport-health sidecar for the notifier, read back by `drive-timer status` |
| `migrate.py` | threads.json migration tool |
| `gen_service.py` | systemd unit generator (Linux) |
| `__main__.py` | Daemon entry point with graceful shutdown |

## Configuration

> **One bridge, 1..N lanes.** The bridge always runs from a
> `TIGERHARNESS_BRIDGES_CONFIG` index (see [below](#the-bridge-one-process-1n-lanes));
> a single team is just a one-lane index. The former single-tenant
> env-var fallback was **removed on 2026-08-11 (ADR 0009)** — startup
> now fails fast with a migration pointer when the index var is unset;
> see [migrating off single-tenant](#migrating-off-single-tenant).

Process-wide env vars:

| Env var | Default | Purpose |
|---|---|---|
| `TIGERHARNESS_BRIDGES_CONFIG` | (required) | Path to the top-level `slack-bridge.yaml` index — one team or many ([details below](#the-bridge-one-process-1n-lanes)) |
| `TIGERHARNESS_SLACK_STATE_DIR` | XDG state | Default `threads.json` home for directly-embedded bridges (lane fragments set `state_dir` explicitly) |
| `TIGERHARNESS_ATTACHMENT_DIR` | `/tmp/slack-attachments` | File staging dir |
| `TIGERHARNESS_SLACK_ENV` | (none) | Explicit .env path for the `notify` CLI **and** for the turn-progress env fallback (see *Turn-progress heartbeats*). Not notify-only — removing it can silence more than one feature |
| `TIGERHARNESS_SLACK_WATCHDOG` | `1` | Socket liveness watchdog on/off (see *Surviving a dead socket*) |
| `TIGERHARNESS_SLACK_WATCHDOG_STALE_S` | `30` | Seconds of inbound silence before a reconnect is forced |
| `TIGERHARNESS_SLACK_WATCHDOG_POLL_S` | `5` | How often the watchdog thread checks |
| `TIGERHARNESS_SLACK_CATCHUP` | `1` | Catch-up replay on reconnect on/off |
| `TIGERHARNESS_SLACK_CATCHUP_MAX_AGE_S` | `3600` | Oldest message the catch-up will replay |
| `TIGERHARNESS_SLACK_CATCHUP_MAX_MESSAGES` | `50` | Ceiling on messages replayed per reconnect |

Per-lane `.env` file keys (the fragment's `env:` path, default
`<team>/configs/.env`):

| Key | Default | Purpose |
|---|---|---|
| `SLACK_APP_TOKEN` | (required) | Socket Mode app token (xapp-...) |
| `SLACK_BOT_TOKEN` | (required) | Bot OAuth token (xoxb-...) |
| `SLACK_ALLOWED_USER_IDS` | (see note) | Comma-separated user IDs — used when the lane fragment omits `allowed_user_ids` |
| `TIGER_MEMORY_CLI` | (none) | Path to tiger-memory binary for this lane |

> **Allowlist env spelling.** The canonical name is `SLACK_ALLOWED_USER_IDS`:
>
> - **Multi-lane bridge** (`TIGERHARNESS_BRIDGES_CONFIG`): when a lane
>   fragment omits `allowed_user_ids`, the lane env file must supply the
>   canonical `SLACK_ALLOWED_USER_IDS`.
> - **`notify` CLI** (`tigerharness notify`): reads
>   canonical `SLACK_ALLOWED_USER_IDS` first, then falls back to the legacy
>   `ALLOWED_SLACK_USER_IDS` (the migration aid for older `.env` files —
>   the removed single-tenant loader was the only legacy-only reader).

## Running

```bash
# Point at your lanes index (one team = a one-lane index), then:
export TIGERHARNESS_BRIDGES_CONFIG=~/projects/teams/slack-bridge.yaml
python -m tigerharness.slack_bridge

# As a systemd user unit (recommended) — `gen-service` bakes the index
# path in for you; see the gen-service section below.
```

Running `python -m tigerharness.slack_bridge` with **no**
`TIGERHARNESS_BRIDGES_CONFIG` exits at startup with a migration
pointer — the single-tenant fallback was removed on 2026-08-11
(ADR 0009). See
[migrating off single-tenant](#migrating-off-single-tenant).

## Notify CLI

For agents to send proactive messages:

```bash
# Text DM
tigerharness notify text "Hello" --thread 1234.5678

# File upload
tigerharness notify file --file /tmp/chart.png \
    --comment "Results" --thread 1234.5678
```

`tigerharness notify` is the spelling skills use: a drive the drive timer
starts has `tigerharness` on its PATH, but a bare `python` there may not
have this package. `python -m tigerharness.slack_bridge.notify` takes the
same arguments and keeps working for services that call it;
`tigerharness slack-bridge text|file` does too until phase 5 retires that
command.

## Graceful shutdown

On SIGTERM, the bridge:
1. Stops accepting new dispatches.
2. Waits up to 90s for in-flight dispatches to complete.
3. Closes the Socket Mode handler.
4. Exits.

This ensures replies from in-progress turns get posted before restart.

## Thread tracking

The `[bridge-context]` block appended to each message tells the agent
which thread it's in:

```
[bridge-context]
slack_thread_ts: 1778702517.507109
slack_channel: D012ABCDEF
```

Agents use this to route follow-up DMs via `--thread`.

### Joining untracked threads (replies to notification DMs)

`notify` and the slack-notify skill post DMs via raw `chat.postMessage`
— deliberately without touching the bridge's `threads.json` (that store
stays single-writer per process family). So the first reply a user
sends inside such a thread carries a `thread_ts` the bridge has never
seen.

The bridge treats this as a **join**: before opening the new session it
fetches the thread's messages via `conversations.replies` (bot token;
needs the conversation type's `*:history` scope — `im:history` for DMs,
which receiving DM events already requires) and injects a bounded
transcript into the session's first prompt, so the persona can see the
notification the user is replying to. The transcript also feeds the
persona router, so a bare "Yes, go ahead!" under a
"[Anzai]: Task complete …" notification routes to Anzai rather than the
default persona. The same mechanism heals other blind spots — a lost
`threads.json`, threads that predate the bridge.

Bounds and behavior (`history.py`):

- The thread root is always kept; at most 30 messages / ~8 KB total,
  ~2 KB per message. Over budget, the **oldest non-root** messages are
  dropped first and a gap marker records how many.
- Fail-soft: on any fetch failure (API error, missing scope) the
  dispatch proceeds with a one-line note telling the persona the
  earlier context is unavailable.
- Tracked threads never fetch — their resumed session already carries
  the context. Each adopted thread fetches once; after the first turn
  it is tracked like any other.

## Surviving a dead socket

A Socket Mode connection can stop delivering messages while every layer
still believes it is up. Messages sent during that window are simply
never delivered — Slack does not retry them, and nothing in the bridge
logs an error. Two independent mechanisms cover this.

### Why the SDK's own detector was not enough

`slack_sdk` calls a session stale when
`now - last_ping_pong_time >= ping_interval * 4` — about **20 seconds**.
Production reconnects reported **909–1052 seconds** of staleness, a 50x
gap. The measured explanation:

- The distribution's mode (~930s) matches this host's
  `net.ipv4.tcp_retries2 = 15` (~925s to give up on a TCP write), not
  any multiple of `ping_interval`.
- At the moment staleness was reported, `session.closed` was still
  `False` — the monitor took the "seems to be stale" branch, not the
  "already closed" one, so it had run zero *effective* iterations for
  ~910s.
- The stale verdict landed **0.9s after** the first inbound frame in 26
  minutes. Detection was gated on traffic returning, not on the 20s
  timer.

So the SDK's detector is not independent of the failure it detects, and
it shares a lock with `issue_new_wss_url()` — an outbound HTTPS call
over the same black-holed network. **Lowering `ping_interval` cannot
help**: it lowers a threshold that is never evaluated during the
outage.

### 1. The watchdog (`reconnect.py`) — best effort

An **OS thread**, not an asyncio task. It reads a monotonic clock it
owns, compares it against the last inbound frame, and — past
`WATCHDOG_STALE_S` — logs a WARNING naming the silence duration and
asks the event loop to force a reconnect. Deliberately:

- it never writes to the socket it is judging;
- it logs *before* it needs the loop, so a starved or dead loop still
  leaves evidence;
- it rate-limits itself to one force per stale window.

Because a watchdog cannot fix a loop that is wedged, this is best
effort by construction. It shortens gaps; it does not close them.

### 2. Catch-up replay — the actual correctness fix

`SeenLedger` (in `persistence.py`, beside `ThreadStore` — same
lock/atomic-write discipline) records, per channel, the last message
timestamp the bridge handled plus a ring of recently-seen timestamps.
On every new Socket Mode session — including the first one after a
restart, since a restart is a gap like any other — the bridge refetches
each known conversation via `conversations.history` /
`conversations.replies` and feeds anything new through normal dispatch:
same allowlist, same bot filtering, same shutdown check.

Dedup is the correctness risk, so it is an **explicit per-message
claim**, not a "probably newer than the watermark" heuristic: dispatch
marks each `(channel, ts)` in the ledger *before* doing any work, and a
second claim on the same pair loses. The ledger is on disk, so this
holds across a restart mid-turn.

The trade is at-most-once: a crash between the claim and the reply
means that message is never retried. Delivering the same prompt to a
persona twice is worse than dropping one. But a dropped message that
nobody mentions is the failure this whole section exists to remove, so
the claim is only *settled* once a reply is actually posted, and an
unsettled claim is **named at the next startup**:

```
lane=Shohoku message D0.../1786900916.787969 was accepted but never
answered (the bridge died mid-turn); it will NOT be retried -- ask
again if you are still waiting on it
```

Each stranded claim is reported once. Clearing the report does not
re-arm the duplicate — the claim itself is permanent.

Bounds are `CATCHUP_MAX_AGE_S` and `CATCHUP_MAX_MESSAGES`. **Every time
a bound skips something, it is logged loudly** — a silent cap here
would recreate the exact "message vanished with no error" failure this
machinery exists to remove. That includes the case where a channel's
watermark is older than the age floor: the log says the catch-up is
starting at the bound rather than at the last message it handled, and
that anything in between was not delivered.

**Known limits.** The catch-up can only replay conversations it already
knows exist: a DM opened for the very first time while the socket was
down has no ledger entry and is not recovered. And the ledger is
bounded — past 200 channels the least-recent keep only a watermark
(still enough to reject a repeat), and past 2000 they are dropped
outright, which is the one case where a message could be delivered
twice. That drop is logged at WARNING naming every channel affected,
because it is an incident and not housekeeping. Neither bound is
reachable by a bridge with a realistic number of lanes.

## Journal tasks over Slack (scheduling discipline)

A bridge-spawned turn is a chat turn — the wrong place for heavy
journal work. Journal work follows two rules here (rails and billing:
[`subscription-backend.md`](subscription-backend.md)):

**1. Scheduling is allowed — and must stay lean.** When asked to
schedule a journal task from Slack, the persona does the minimum:

1. Collect the brief — the Operator's message verbatim plus only what
   the `journal-new` skill itself requires (a short title and the
   owning persona).
2. Run exactly ONE scaffold command (`tigerharness journal new ...`).
   The scaffolder is deliberately LLM-free pure Python — scheduling is
   cheap and must stay that way.
3. Reply with the task id (and task_dir) — one short message.
4. Stop.

No repo exploration, no design work. (Memory sweeps are separately
governed: the bridge's first-turn injection hands the persona session
the `sweep-memory` skill's Slack-bootstrap flow — notify-first, split
gate — so a new thread's first message may legitimately trigger a
sweep.) All real journal work happens later, on the subscription rail,
via `drive-journal` in an interactive session or a
[drive timer](drive-timer.md) run.

**2. Driving is allowed.** `journal claim` no longer refuses a bridge
session: the Slack-drives team setting
([ADR 0013](adr/0013-slack-drives-team-setting.md)) and
`--allow-api-drive` were removed by
[ADR 0014](adr/0014-slim-harness-for-a-strong-model.md). Heavy work still
does not belong in a chat turn, so prefer to schedule it and let the
[drive timer](drive-timer.md) or an interactive session drive it.

## The bridge: one process, 1..N lanes

There is **one** Slack bridge. One process serves 1..N teams (lanes)
concurrently — each lane is one Slack app (own bot identity, own tokens,
own persona, own `threads.json`), all multiplexed through one event loop.
**A single team is just a one-lane index** — there is no separate
"single-team bridge" to stand up.

### When to use it

- Always — it is the one supported deployment shape, for one team or many.
- One team → a one-lane index. Several teams (2–10) → more lanes, still one
  process and one systemd unit.
- Each team gets its own bot identity in Slack (different name + avatar).
- Pairs with `tigerharness init`, which auto-registers each new team's lane.

> **Single-tenant mode was removed on 2026-08-11 (ADR 0009).** Running
> the bridge with no `TIGERHARNESS_BRIDGES_CONFIG` now exits at startup
> with a migration pointer — the announced removal of the deprecated
> single-team env-var deployment. Use a one-lane index (see
> [migrating off single-tenant](#migrating-off-single-tenant)).

### Set up the index

Point `TIGERHARNESS_BRIDGES_CONFIG` at a top-level **index file**. (With it
unset, the bridge fails fast at startup.)

To create it once:

```bash
# In your teams directory (e.g. ~/projects/teams/)
touch slack-bridge.yaml
```

From then on, every `tigerharness init` auto-appends the new team's
lane to this index and writes a per-team fragment under
`<team>/configs/slack-bridge.yaml`.

### Migrating off single-tenant

If you ran the single-tenant bridge (no `TIGERHARNESS_BRIDGES_CONFIG`,
tokens in a plain `.env` — removed 2026-08-11, ADR 0009), move to a
one-lane index — it reproduces your setup and is the supported path:

1. Make your single team a lane. Ensure the team dir has
   `configs/.env` (the same `SLACK_APP_TOKEN` / `SLACK_BOT_TOKEN` you used)
   and `configs/personas.yaml`; add a per-team fragment
   `configs/slack-bridge.yaml` with `default_persona`, `allowed_user_ids`,
   and `state_dir`. (`tigerharness init` writes these for you.)
2. Create the top-level index listing that one lane:

   ```bash
   # in your teams dir
   printf 'lanes:\n  - <your-team>\n' > slack-bridge.yaml
   ```

3. Point the bridge at it and regenerate the unit:

   ```bash
   export TIGERHARNESS_BRIDGES_CONFIG=$PWD/slack-bridge.yaml
   tigerharness slack-bridge gen-service --teams-root "$PWD"   # emits the unit
   ```

A one-lane index behaves exactly like the old single-team bridge — same
module, same one bot — it just drops the removed env-var entrypoint.
Also switch the allowlist to the canonical `SLACK_ALLOWED_USER_IDS`
spelling while you're in the `.env` (the legacy `ALLOWED_SLACK_USER_IDS`
survives only as a `notify` CLI fallback). If a stale checkout still
tries the old entrypoint, startup names this section — nothing runs
half-migrated.

### Config layout

```
teams/
├── slack-bridge.yaml             ← top-level INDEX (lane names only)
├── shohoku/
│   ├── configs/
│   │   ├── .env                  ← tokens for Shohoku's Slack app
│   │   ├── personas.yaml         ← team personas registry
│   │   └── slack-bridge.yaml     ← per-team FRAGMENT (this file)
│   ├── personas/ayako/prompt.md
│   └── memories/ayako/tiger-memory.config.yaml
└── tigers/
    └── ...
```

Index (`teams/slack-bridge.yaml`):

```yaml
lanes:
  - shohoku
  - tigers
```

Per-team fragment (`teams/shohoku/configs/slack-bridge.yaml`):

```yaml
default_persona: ayako          # required; legacy `persona:` accepted as alias
allowed_user_ids:
  - U0123ABC                    # at least one Slack user ID; may be omitted (or [])
                                # when the lane env file carries
                                # SLACK_ALLOWED_USER_IDS=U0123ABC,U0456DEF instead
                                # (keeps workspace ids out of a public team repo)
state_dir: ~/.local/state/slack-bridge/shohoku   # required, must be unique across lanes

# Optional overrides (defaults shown):
# env: configs/.env
# agent_cwd: .
```

The routable persona roster is **auto-discovered** from the team's
`configs/personas.yaml`. Adding a persona via `tigerharness init`
automatically makes them reachable in the team's Slack bridge — no
second edit needed.

#### Per-persona model vendors

The same file says which agent CLI each persona runs on
([adr/0011](adr/0011-model-vendors-per-persona.md)):

```yaml
default_vendor: claude        # team default: claude (`claude -p`) | chatgpt (`codex exec`)
default_model: ""             # team default model; blank = the CLI's own

personas:
  - name: Rukawa
    vendor: chatgpt           # override for this persona (optional)
    model: gpt-6-astra        # override for this persona (optional)
```

The lane loader resolves every persona through `tigerharness.vendors`
and builds **one backend instance per distinct vendor** in the roster;
each persona's turns run on its own, and the persona router (the
one-shot routing call on a new thread) runs on the team default's. A
persona that switches vendor and names no model gets that vendor CLI's
own default — the team's `default_model` is never handed across vendors.

Three consequences to know about:

- `threads.json` records the backend each session was opened on. When a
  persona's vendor changes, its existing threads **start a fresh session**
  on the next message instead of handing a Claude session id to
  `codex exec resume` (records written before the field existed count as
  `claude_p`).
- ADR 0004 idle compaction — one `/compact` prompt turn — only applies to
  `claude_p` sessions. The in-bridge hook and the external `compact-idle`
  pass both skip a persona on another vendor (`vendor_unsupported` in the
  pass report); a Codex thread compacts itself.
- Like a roster change, a vendor change takes effect on **bridge restart**
  (below). The vendor's CLI must be on the bridge's `PATH` — for `codex`
  the same cold-boot drop-in the README describes for `claude`.

The loader (`tigerharness.slack_bridge.multi.load_multi`) enforces:

- Required fields present, `default_persona` exists in the team's roster, `allowed_user_ids` non-empty + each starts with `U`/`W` (the list may come from the fragment or, when the fragment omits it, from `SLACK_ALLOWED_USER_IDS` in the lane env file — same validation either way).
- `default_vendor` and every persona's `vendor:` (when set) name a known model vendor (`claude` / `chatgpt`, or an accepted alias); a typo is a startup failure, never a silent fallback to the other vendor.
- Token prefixes (`xapp-` / `xoxb-`).
- Every persona in the roster has a `personas/<name>/prompt.md` file.
- No two lanes share a `state_dir` (would corrupt each other's `threads.json`).
- No two lanes share a `SLACK_APP_TOKEN` (Slack rejects the duplicate Socket Mode connection).
- No duplicate lane names in the index.

Validation runs at startup; the bridge refuses to launch on any failure.

### Multi-persona routing within a team

A team's Slack app routes inbound DMs to one of the team's personas
based on **who the first message addresses**. The choice is **sticky
per thread** — every subsequent message in that thread goes to the
same persona.

Example:

| First DM in a new thread | Routed to |
|---|---|
| `Hi Ayako, can you help me?` | Ayako |
| `Sakuragi — practice plan for tomorrow?` | Sakuragi |
| `What's the meeting agenda?` (no name) | `default_persona` |

#### How routing works

1. New thread arrives → bridge does a **one-shot LLM call** on the
   team's default vendor's backend (no separate vendor dependency; the
   persona it picks may then run on a different vendor).
   Prompt: "Given this roster and this message, which team member is
   addressed? Return one name or `default`."
2. If the response matches a roster name → that persona is bound to
   the thread. The mapping is persisted to `threads.json`.
3. If the response is `default`, unparseable, or off-roster → falls
   back to `default_persona`. The bridge stays up; **misroutes are
   handled conversationally** by the persona (see preamble below).
4. Network failure during routing → also falls back to `default_persona`.

#### Reply prefix

In multi-persona teams, every reply is prefixed with `[<persona>]:`
so the user can see who answered without scrolling up:

```
[Ayako]: Hi! Yes, I can help you set up the playbook for tomorrow's match.
```

Single-persona teams (only one entry in `personas.yaml`) skip the
prefix — output stays identical to before.

#### Misroute recovery: the team-awareness preamble

Every persona's prompt has a **routing-awareness preamble** appended
at startup that teaches them about teammates and how to handle
misroutes politely:

> *You are Ayako, a member of team shohoku.
> Other team members reachable via separate Slack threads: Sakuragi, Mitsui.*
>
> *If a user's message in this thread is clearly addressed to a different
> team member (e.g. "Hi Sakuragi" when you are Ayako), politely identify
> yourself, suggest the user start a new DM thread to reach the intended
> team member, and optionally help with anything within your own scope.
> Don't attempt to act as another team member.*
>
> *You don't need to prefix your replies with your own name — the Slack
> bridge automatically labels every reply with `[Ayako]:` so the user
> knows who answered.*

So if a user types "Hi Sakuragi" but the router somehow picked Ayako
(or detection failed and fell back to default), Ayako responds with
something like "I'm Ayako — for Sakuragi, please start a new thread."

Single-persona teams skip the preamble (there's nobody to redirect to).

#### Routing is best-effort

The router is an LLM call, not a hard classifier. Edge cases:

- **Chatty model output** ("I think this is for Ayako" instead of just `Ayako`) is treated as off-roster and falls back to `default_persona`.
- **Ambiguous addressing** ("ask Sakuragi about that, Ayako") picks one — typically whichever name the model considers primary. The persona handles the rest via the preamble.
- **No name at all** ("What's tomorrow's plan?") -> `default_persona`.

The team-awareness preamble is the safety net: even when routing picks
"wrong," the persona will politely redirect rather than impersonate.

#### Bridge voice vs persona voice

The `[<persona>]:` prefix appears **only on the persona's own replies**.
Bridge-generated messages (backend errors, empty agent output,
attachment-download warnings) are posted unprefixed, so users can tell
"the bridge says X" from "Ayako says X." Examples:

```
[Ayako]: Here's the playbook for tomorrow's match.   # ← persona voice
:warning: backend error: `RequestTimeout(...)`        # ← bridge voice, unprefixed
_(empty reply)_                                       # ← bridge voice, unprefixed
```

#### Restart required for new personas

Adding a new persona via `tigerharness init --persona <name> --team <existing>`
updates the team's `personas.yaml` but the running multi-bridge has
already cached the roster. **Restart the bridge** (`systemctl --user
restart <your-bridge-unit>`, e.g. `slack-bridge-teams-4a8c8b`) for the
new persona to become routable.

#### Cost tracking

The bridge accumulates both router LLM cost and agent LLM cost as
each thread is dispatched. On graceful shutdown (`SIGTERM` /
`request_shutdown`) the total is logged:

```
shutdown requested -- draining 0 in-flight dispatch(es), total LLM spend $0.4231
```

Useful for spot-checking how much a long-running multi-persona
deployment is burning. The counter is per-process — it resets on
every restart.

### Migrating an old threads.json

The bridge's threads.json schema changed in PR4 to include each
thread's persona. Pre-PR4 entries (bare `"session_id"` strings) have
no attribution, so per-persona memory filtering ([tiger-memory](tiger-memory.md))
excludes them under strict mode.

If you are coming from the removed single-tenant bridge (or any
pre-PR4 deployment) and migrating to multi-persona, run the migration
tool once to attribute all old entries to a specific persona:

```bash
# See what would change without writing:
python -m tigerharness.slack_bridge.migrate \
    --state-dir ~/.local/state/slack-bridge/shohoku/ \
    --to ayako --dry-run

# Then run it for real:
python -m tigerharness.slack_bridge.migrate \
    --state-dir ~/.local/state/slack-bridge/shohoku/ \
    --to ayako
```

After this, all pre-routing entries get a `persona: ayako` field;
post-routing entries (already in the dict shape) are left alone. The
tool is idempotent — safe to re-run.

> **Important: stop the bridge before migrating.** Both the bridge
> and the migration tool write `threads.json` atomically, but they
> don't coordinate with each other. If the bridge writes a new entry
> between the migration tool's read and write, that entry gets
> clobbered by the migration's older snapshot — you'd lose the
> attribution for whatever conversation just happened. To migrate
> safely:
>
> ```bash
> systemctl --user stop <your-bridge-unit>    # e.g. slack-bridge-teams-4a8c8b
> python -m tigerharness.slack_bridge.migrate --state-dir <path> --to <persona>
> systemctl --user start <your-bridge-unit>
> ```

This mirrors the deferred hot-reload decision: lane add/remove also
requires a restart.

### Running the bridge

```bash
export TIGERHARNESS_BRIDGES_CONFIG=~/projects/teams/slack-bridge.yaml
python -m tigerharness.slack_bridge
```

Logs gain a `lane=<name>` field so you can grep per team:

```
2026-05-17 10:00:00 lane=shohoku tigerharness.slack_bridge INFO starting bridge with 2 lane(s)
2026-05-17 10:00:01 lane=tigers  tigerharness.slack_bridge INFO ...
```

### Adding a Slack app per team

Each lane needs its own Slack app:

1. https://api.slack.com/apps → **Create New App** → **From manifest**.
2. Configure the app manifest: enable Socket Mode, subscribe to `message.im` + `app_mention`, scopes `chat:write`, `files:read`, `im:history`, `im:write`, `app_mentions:read`.
3. Install to your workspace → grab `xapp-` (App-Level Token) + `xoxb-` (Bot User OAuth Token).
4. Drop them into `teams/<team>/configs/.env`.
5. Fill in the `allowed_user_ids` placeholder in `teams/<team>/configs/slack-bridge.yaml`.

### Lifecycle

On SIGTERM (e.g. `systemctl restart`), the multi-bridge:

1. Sends `request_shutdown()` to every lane's bridge.
2. `asyncio.gather`s each bridge's `wait_for_drain(timeout=90s)` — drains run **concurrently**, so the worst-case total wait is 90s, not 90s × N.
3. Closes every `AsyncSocketModeHandler`.
4. Exits.

If a lane's drain times out, the others still get their full window and the process logs a per-lane warning before continuing.

#### The drain budget is a chain, not a number

That 90 s is the middle link of an ordering that spans three files which
do not import each other:

```
STOP_DRAIN_S + FINISH_POST_S  <=  _DRAIN_TIMEOUT_S  <=  TimeoutStopSec
   35 + 35 = 70                       90                    120
   bridge.py                      __main__.py         gen_service.py
```

Read it outside in. `TimeoutStopSec=120` is how long systemd waits
before SIGKILL, so the drain must finish **and** the process must exit
inside it. The drain budget is 90 s, leaving 30 s for that exit — sized
against `notify.py`'s `urlopen(timeout=30)`, which is the last post a
lane may still owe. Inside that, a lane's own teardown costs at most
70 s, leaving 20 s of slack before the shared budget expires.

Both margins are enforced as **floors** (≥ 20 s, ≥ 30 s), not as "> 0":
one second of headroom is the same wedge failure wearing a passing test.
And the 70 s floor is not arbitrary either — it is sized *above* the
30 s `urlopen` timeout on purpose, so the budget fires during a genuine
wedge rather than during a normal-but-slow Slack POST. `asyncio.to_thread`
is not cancellable, so a worker cut off early keeps posting and lands its
message *after* the closer, which is a visible lie in the channel rather
than a silent timeout.

Edit any one link in isolation and the failure is silent and remote:
systemd SIGKILLs a bridge that was draining correctly, and the reply the
Operator is waiting for dies with the process. Nothing in the code
connects the three, so
[`tests/slack_bridge/test_drain_budget_invariant.py`](../tests/slack_bridge/test_drain_budget_invariant.py)
does — it reads all three from their real sources, including
`TimeoutStopSec` parsed out of the **rendered** unit rather than a
literal, so a template edit trips it too. It also pins these prose sites,
so a docs reword that drops a number fails CI.

**Do not replace the test with a derivation.** Three hand-maintained
numbers policed by a test looks like tech debt with an obvious fix:
compute `_DRAIN_TIMEOUT_S` from `STOP_DRAIN_S + FINISH_POST_S` and be
done with it. That was considered and rejected, for two reasons that
have not changed. The margins are two *independent* headroom judgments,
not one factor — 30 s sizes a process exit against `notify.py`'s
timeout, 20 s buys slack inside a budget every lane shares, and a
formula relating them would invent a constant nobody can defend. And an
import-time derivation would freeze the values, defeating the
module-level monkeypatching the tests rely on (`bridge.py` keeps them
module-level and read at call time, never bound into a default argument,
on purpose). A test is also the only form that reaches the systemd
template at all, which no Python expression can.

**Two bounds the guard does not cover** — one it *cannot*, one it
currently *does not*. The difference matters: the first is permanent,
the second is a gap someone can close.

*The installed unit (cannot).* The guard reads `gen_service.py`'s
template, not your installed unit. An already-installed
`slack-bridge-*.service` keeps the old `TimeoutStopSec` until someone
re-runs `gen-service` and `systemctl --user daemon-reload`. If you are
reconciling a live box, check the unit itself:

```bash
systemctl --user show <unit> -p TimeoutStopUSec   # expect 2min
```

*Concurrency (does not).* The budget's arithmetic has only ever been
observed draining **one** turn. Outside its initial set in the
constructor, `_drained` is set in exactly one place — the dispatch
`finally` block in `bridge.py`, when the in-flight counter reaches zero
— and that line carries a `# pragma: no branch` whose own comment
records why: only single-request flows are tested, so the "still in
flight" side never runs. With a single dispatch the counter falls to
zero trivially. The case these margins exist *for* — several turns
winding down together against one shared 90 s budget — sits inside the
coverage percentage and outside any assertion. Treat the ordering as
enforced, because it is, and the multi-turn drain as reasoned but
unexercised. Closing it means a test with two concurrent dispatches
where the first to finish must *not* set `_drained`.

This gap is also listed in the README under *Known limitations &
roadmap* → *Bridge shutdown*, and the pragma itself points back at both.
If you write that test and remove the pragma, **retract all three** — a
known limitation that outlives its fix is a reassurance pointing the
wrong way, and it is the one kind of stale doc a reader will not think
to check.

### Systemd unit

The fastest path: have tigerharness generate a unit file customized
for your machine — absolute paths baked in, no `%h` specifiers, no
manual editing.

```bash
cd ~/projects/teams
# gen-service prints the exact `Save as:` path on stderr; use that name
# (it already ends in .service), e.g. slack-bridge-teams-4a8c8b.service:
uv run tigerharness slack-bridge gen-service \
    > ~/.config/systemd/user/slack-bridge-teams-4a8c8b.service

systemctl --user daemon-reload
systemctl --user enable --now slack-bridge-teams-4a8c8b.service
```

`gen-service` prints the **per-root unit name** on stderr (e.g.
`slack-bridge-teams-4a8c8b.service`) along with the exact save
+ enable commands — each teams root gets its own unit name (derived
from the root path) so two roots never share one bridge instance.
The name is `slack-bridge-<root-basename>-<hash6>.service`: the
basename says which root at a glance, and the 6-hex digest of the
full resolved root path keeps two roots that share a basename from
colliding.
This is what lets `tigerharness dismiss` tear down a team's bridge
without touching another root's: dismiss discovers the owning unit by
**content** (which root each `slack-bridge-*.service` unit's
`EnvironmentFile` / `TIGERHARNESS_BRIDGES_CONFIG` resolves into), so
the filename is a convenience. The scan glob is deliberately broad, so
units named under the current `slack-bridge-<root>-<hash>` scheme, the
older `slack-bridge-multi-<root>-<hash>` scheme, and the legacy global
`slack-bridge-multi.service` are all found and torn down by content —
no live unit has to be renamed for dismiss to keep working. (The
trailing `-` in the glob means the legacy single-tenant
`slack-bridge.service` is deliberately *not* matched.) A unit whose
config resolves outside the operated root is refused by name, never
stopped or deleted. (Before this, a single global unit name meant
dismissing the last team of one root could stop and delete another
root's bridge — the 2026-06-12 incident.)

`gen-service` is Linux-only. On other platforms it prints a friendly
message and returns 1 (you'd write your own launchd plist / Docker
recipe / whatever fits your stack).

The reference [`examples/slack-bridge-multi.service`](../examples/slack-bridge-multi.service) (with `%h` specifiers) is also available if you'd rather copy + adapt by hand. Key invariants either way:

- `EnvironmentFile=` points at a small `.env` containing only `TIGERHARNESS_BRIDGES_CONFIG=...` (per-lane tokens live in each team's `.env`, referenced by the YAML).
- `TimeoutStopSec=120` still applies; the 90 s drain budget is shared across lanes (concurrent), not per-lane.

## Idle compaction (ADR 0004)

Between tasks, when the journal is idle and the last turn's usage
shows the session's context above a threshold, the bridge sends one
`/compact` turn to the resumed session (the mechanism proved in
`docs/adr/0004-bridge-idle-compaction.md`). Hard rules: never
mid-task (the idle check is the guard), at most one compact per idle
period (a per-thread latch cleared by the next real turn), and
fail-soft everywhere — a failed compact logs and skips, never breaks
a turn.

### Multi-team: per-lane fragment flag (the normal path)

A single bridge process serves N lanes, but a process-wide env var
can name only one journal. So in multi-team mode each lane configures
idle compaction in its own `slack-bridge.yaml` fragment:

```yaml
idle_compact: true   # on by default for teams scaffolded by `tigerharness init`
```

The journal root is **auto-resolved to `<team>/journal`** — there is
no path to hand-write. A team whose journal has no `active/` directory
disables the feature fail-soft (it never aborts the lane), and a
typo'd flag value reads as off rather than crashing the load. Omit the
key to opt a lane out; threshold and window keep their defaults
(`0.30` / `200000`) — tuning them is a future fragment field.

New teams ship with `idle_compact: true` (Operator default,
2026-06-27). To enable an existing lane, add the line to its fragment
and restart the bridge.

### The external pass: `tigerharness slack-bridge compact-idle`

The bridge's own hook fires only at a lane's **turn boundary** — a lane
left heavy while the journal was busy stays heavy until its next Slack
turn. The `compact-idle` subcommand closes that gap from the *driver*
side: an idle drive (a `drive-journal` session whose sweep found the
queue drained) runs one external pass. Same
config (`idle_compact: true` in the team fragment), same journal-idle
guard, same one-`/compact`-turn mechanism. The pass resolves the
lane's `agent_cwd` itself and pins the resumed `claude` subprocess to
it (`--resume` only finds a session from the project directory it was
opened under), so the command works from any invoking directory —
`--team-dir` names the team.

To make this possible the bridge stamps turn metadata into each
`threads.json` record at its turn boundary: `team`, `last_usage`,
`last_turn_at`, and an `in_flight` marker held for the duration of a
turn. The pass only considers records stamped with the invoking team's
name, skips `in_flight` and recently-active lanes
(`--min-quiet-seconds`, default 120), requires the stamped usage to
cross the threshold, checks the journal is idle, and clears
`last_usage` after compacting (the one-per-idle-period latch — only a
real future turn can re-arm the lane). Records written by an older
bridge lack the stamps and are simply skipped until their next turn.
Every gate fails soft; the command prints a JSON report and exits 0.

### Env fallback (no per-lane config)

When a lane supplies no `idle_compact` config, the bridge falls back
to this env surface (this section is the single home for these
names):

- `TIGERHARNESS_IDLE_COMPACT` — `1`/`true` to enable. **Default off.**
- `TIGERHARNESS_IDLE_COMPACT_JOURNAL` — the journal root (REQUIRED;
  an absent or invalid root disables the feature rather than
  guessing — a guessed root could compact during real work).
- `TIGERHARNESS_IDLE_COMPACT_THRESHOLD` — context fraction, default
  `0.30`.
- `TIGERHARNESS_IDLE_COMPACT_WINDOW` — window tokens, default
  `200000`.

## Turn-progress heartbeats (ops-log)

A Slack turn emits nothing until it finishes, so a healthy 40-minute
turn and one that died after 8 minutes look identical from the DM. The
bridge can post a mid-flight pulse about each long turn to a **separate
ops-log channel**, leaving the conversation thread clean.

What lands in the ops-log channel:

```
:hourglass: [Shohoku] Anzai still working — "refresh the knowledge index"
    5m · 34 tool calls · last: Edit(src/tigerharness/slack_bridge/bridge.py)
    10m · 71 tool calls · last: Bash(pytest)
    15m · 71 tool calls · last: Bash(pytest)
    20m · 71 tool calls · no activity for 10m :warning:
    :white_check_mark: done in 22m · 96 tool calls
```

The 15m pulse still names the last tool because only 5 minutes had
passed since it. For when `no activity for Nm` appears instead, what
suppresses it, and why `N` usually reads larger than the threshold, see
*Operational notes* below. That bullet is deliberately the only
statement of the rule in this document — the example above once showed a
pulse the code cannot produce, with the rule written nowhere to check it
against, and restating it here would just give the next edit two places
to disagree.

The indentation above is Slack's thread rendering, not part of the
message text — each pulse is posted as a threaded reply whose payload is
exactly the line shown, with no leading decoration.

One parent per turn, one threaded line **every 5 minutes**, one closer
on success or failure. **A turn shorter than 5 minutes posts nothing at
all** — not even a parent — so ordinary question-and-answer turns stay
out of the channel entirely and only the long ones you actually want to
watch show up. The interval is fixed at 5 minutes and is not
configurable.

The pulse is a plain Slack HTTP POST driven by the turn's own event
stream. It spawns no agent and costs no model tokens.

### Configuration: per lane (the normal path)

The channel is read from the **lane's own** `.env` — `configs/.env`
unless that lane's `slack-bridge.yaml` fragment sets `env:` to another
path — the same file that holds its bot token:

```
# <team>/configs/.env
TIGERHARNESS_BRIDGE_PROGRESS_CHANNEL=C0B4HMXJSRE   # explicit ops-log
SLACK_NOTIFY_CHANNEL=C0B4HMXJSRE                   # or reuse this one
```

First non-empty value wins; a blank value does **not** count as set, so
an empty override cannot silently disable the feature. Declare neither
and the lane's heartbeats are **off** — that is the default.

A team that already declared `SLACK_NOTIFY_CHANNEL` for proactive
notifies gets turn heartbeats by adding nothing at all.

Each lane resolves its **own** channel and posts with its **own** bot
token, read from that lane's parsed `.env` rather than from the process
environment — the same reason idle compaction takes a per-lane fragment
(one process-wide `os.environ` cannot describe N lanes). Lanes may share
one ops-log channel if you want a single feed: the `[lane]` prefix on
each parent is what keeps a shared channel attributable.

### Env fallback (embedded single-team bridge)

A directly-embedded one-team bridge has no lane config to read, so it
falls back to the same two names in the process environment, in the same
order:

- `TIGERHARNESS_BRIDGE_PROGRESS_CHANNEL` — the explicit ops-log channel.
- `SLACK_NOTIFY_CHANNEL` — reused if the first is unset.

**There is deliberately no DM fallback.** Every other notifier in this
package falls back to the Operator's DM when no channel resolves; this
one must not, because keeping the DM thread clean is the entire point.
A reporter that cannot resolve a channel goes silent instead.

### What reaches the channel, and what never does

Pulses carry elapsed time, a per-attempt tool-call count, and a
**redacted** hint about the last tool. The hint is an allowlist, so a
tool added next month renders nothing rather than leaking by default:

| Tool | Rendered |
|---|---|
| `Read` / `Edit` / `Write` | the `file_path` only |
| `Bash` | the first token of the command — or nothing at all, when that token contains `=` |
| anything else | the tool name alone |

Nothing else does: file contents never reach Slack, no argument of any
other tool does, and no more of a `Bash` command than that first token.
Note what the table already implies about the two arguments it *does*
render: neither is **scrubbed**. The excerpt below cleans a message
token by token; these two never clean anything. A `file_path` is posted
as it stands, truncated at 60 characters and not otherwise inspected.
The `Bash` first token is all-or-nothing — rendered whole or withheld
whole — and the `=` test that decides which is not the excerpt's rule.
The shape-bound paragraph below sets out how the two differ; do not
carry a rule across from one to the other.

The **parent message** is the exception worth deciding about
deliberately: it quotes up to 120 characters of the message that started
the turn — with assignment-shaped tokens dropped — so you can tell two
concurrent turns apart.

This excerpt is a **deliberate, reviewed exception** to the "no prompt
text" rule the rest of this feature follows. It was kept on purpose:
without it, two concurrent turns from the same persona are
indistinguishable in the channel. It is bounded to 120 characters,
stripped of backticks and flattened to one line, and it is the *only*
prompt-derived text that is ever posted. Any whitespace-delimited token
shaped like an assignment carrying a value — `SECRET=xoxb-…`, which a
`Bash` hint also refuses, though by a stricter rule of its own — is
removed
*before* the excerpt is truncated. Backticks are **deleted** rather than
turned into spaces, so ``SECRET=`xoxb-…`` scrubs exactly like the
unbackticked form; spacing them out used to split it into a valueless
`SECRET=` plus a bare secret, and leak it.

**What that does not do is redact.** Two separate bounds decide whether
a piece of the **excerpt** reaches the channel — its **shape** and its
**position** — and only the first is a rule about secrets at all. Keep
them apart while reading: a sentence that is true of one is routinely
false of the other, and a sentence about "what gets through" that does
not say which bound it means is not a claim you can act on.

Keep the **channel** straight too, and the two bounds stop resembling
each other. Three things carry text into that channel and each is cut at
its own limit — the excerpt at 120, the tool hint at 60, the lane prefix
at 40. So the position bound is the ordinary case: present everywhere,
varying only in its number.

The shape bound is nothing like that. It is **two different rules**, and
between them they cover the excerpt and one branch of the hint. The
excerpt drops assignment-shaped tokens one at a time and keeps the rest
of the message. The `Bash` hint drops the *entire* hint when its first
token contains `=` — including a valueless `--flag=`, which the excerpt
keeps on purpose, so the one shape the excerpt is documented below as
preserving is the one the hint refuses to render. The `file_path` hint
drops nothing at all: `SECRET=xoxb-…` inside a path posts whole, and
that is the shape the excerpt is *best* at catching. (The lane prefix
drops nothing either; it is named here and not again, because it comes
from bridge config, not from anything you type.)

Read the rest of this section as being about the excerpt. It is the only
one of the three that both bounds touch, and the two rules below are its
two rules — not the channel's.

The shape bound is not a credential regex, and it is token-shaped, so
none of these is dropped by it:

- **anything colon-shaped** — `token: xoxb-…`, a JSON body
  `{"token": "xoxb-…"}`, an `Authorization: Bearer xoxb-…` header. The
  rule never looks at a colon at all, so a colon-shaped secret survives
  whenever its own value carries no `=` — which is the usual case, and
  all three of those. This is the one to remember: most credentials
  arrive by colon, not by equals, and a Bearer header is the shape least
  likely to look like a secret at a glance while you are pasting a
  failing request into a prompt;
- a secret written as prose — "the token is xoxb-…";
- a secret with spaces around the equals — `SECRET = xoxb-…` is three
  tokens, none of them an assignment, and no token-shaped rule catches
  it without lookahead that would also eat "the answer = 42";
- a `--flag=` whose value is empty, which is kept on purpose so the rule
  does not eat ordinary command-line prose.

Read that list as samples from one side of a boundary, not as a
checklist. `sanitize_header`, in
`src/tigerharness/slack_bridge/progress.py`, is the entire rule, and it
is four steps:

1. delete backticks;
2. split on whitespace;
3. drop every token containing `=` with something after it — the unit is
   the **token**, never the message;
4. rejoin with single spaces — this is what flattens a multi-line paste
   — and truncate to 120 characters.

Three consequences follow that reading the four steps does not suggest.
The first two are the shape bound; the third is the position bound.

**A message can be half-dropped.** `Cookie: session=abc123` posts as
`Cookie:` — the label survives, the value does not. Do not read that as
colon forms being protected. Nothing about the colon saved anything; the
`=` inside the *value* is what got caught, and `Authorization: Bearer
xoxb-…` has no `=` to catch.

**It over-drops.** Any token with a non-empty right-hand side goes, and
URLs qualify — `curl https://example.invalid/a?token=…` posts as `curl`,
losing the whole URL. Benign content disappearing from your own quoted
words is intended, not a bug: loosening the rule to preserve query
strings would reopen the commonest way a token reaches a channel.

**Step 4 is truncation, which is not redaction and must not be read as
any.** This is the position bound, and it interacts with the shape bound
in the direction nobody guesses. Step 3 runs *before* step 4, so the 120
characters are counted on what survived the scrub, not on what you
typed. **Dropping makes room.**

A longer paste can therefore leak where a shorter one does not, which is
the reverse of the intuition. `token: xoxb-deadbeefcafe` at the end of a
134-character sentence of ordinary prose posts as `token: xo…`, cut
mid-secret. Put the identical token after three `KEY=value` assignments,
in a *longer* 166-character message, and all three are dropped before
the count starts: the excerpt is 24 characters and the token posts
whole.

So a cut-off excerpt is not evidence that anything was scrubbed, and
length is not protection. What decides is how much *surviving* text
precedes the secret — which is not something you can judge by looking at
what you pasted.

Assume anything you paste can reach the channel. `KEY=value` with no
spaces gets three different answers from the three fields, so "is this
shape safe" is not a question you can answer without naming one: the
excerpt drops that token and posts the rest; a `Bash` hint never carries
it either way — as the first token it suppresses the hint entirely, and
anywhere later only the first token is ever rendered; a `file_path`
posts the identical string whole. The one field that carries it is the
one with no shape rule at all.

The excerpt is sanitised, not safe to leak: the dropping is a courtesy
against the common accident, **not** a control you may rely on. Treat
its presence as intended, not as a defect to file — and the precondition
below as the thing that makes it safe.

> **Precondition — check this before enabling.** The ops-log channel
> must be **private**, and its membership must be exactly the set of
> people allowed to read the Operator's DMs with the bot. The excerpt is
> the Operator's own words. This is a precondition, not a caveat: a
> channel that fails it should not be configured in the first place.
>
> **This check is manual and unenforced.** The bridge does not inspect
> the channel's visibility or membership and will not warn you if it is
> public — the responsibility is yours, not the code's.

### Operational notes

- **Enabling requires a bridge restart** — the channel is read at lane
  load. Restarting is safe: the bridge stops accepting new dispatches
  and then waits up to 90s for in-flight turns to finish (see *Graceful
  shutdown*), so a restart does not drop a running turn.
- **Failure is silent *in Slack*, not in the log.** A Slack outage, a
  bad channel id, or missing credentials degrades to no pulses, and
  never fails, delays, or alters a turn — including the reply the
  Operator is waiting for. It is not silent on stderr: see *Confirming
  it works* below.
- **A bad channel id stops retrying.** If the parent post fails, the
  reporter goes inert for that turn rather than re-posting every
  interval into a channel that will never accept it.
- **`no activity for Nm`** — the threshold is exact and the number you
  read is not. The warning is due the moment idle reaches **two
  intervals** (`>=`, so 10 minutes exactly at the fixed 5-minute
  interval), but a pulse only renders on its own cadence, so it first
  appears at the next pulse after that — up to one interval later — and
  `N` is floored. Expect to read **10 through 14**, and usually not 10;
  the example above shows 10 only because its last event happened to
  land on a pulse. Windows that are quiet *by design* — a retry backoff,
  an idle compaction — are labelled as such **instead**, and suppress
  the warning for as long as they last, however quiet the turn goes.

### Confirming it works

Enabling is silent by design, so the bridge says so itself. On the
**first turn after a restart** each lane logs one line to stderr:

```
INFO tigerharness.slack_bridge.progress: progress: turn heartbeats ARMED
     for Shohoku -> channel C0B4HMXJSRE (first pulse after 300s, then
     every 300s)
```

Send any message — it does not have to be a long one — and check the
bridge log. That line means the channel and credentials resolved for
that lane. It is logged **once per lane per process**, not per turn, so
a busy bridge does not bury it.

The other two outcomes are equally short:

| Log line for a lane | Means |
|---|---|
| `... heartbeats ARMED for <lane> -> channel ...` | working |
| `... no ops-log channel (set TIGERHARNESS_...)` | creds resolved, channel did not — fix the lane's `configs/.env` |
| *neither line* | the lane's credentials did not resolve |

To check without touching Slack at all (run from the teams root, beside `slack-bridge.yaml`):

```bash
python - <<'EOF'
from pathlib import Path
from tigerharness.slack_bridge.multi import load_multi
from tigerharness.slack_bridge.progress import build_turn_progress
for lane in load_multi(Path("slack-bridge.yaml")).lanes:
    t = lane.team_ctx
    r = build_turn_progress("probe", bot_token=t.slack_bot_token,
                            channel=t.progress_channel, lane=t.team_name)
    print(t.team_name, "armed" if r.enabled else "INERT")
EOF
```
