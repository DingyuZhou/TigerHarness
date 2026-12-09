# TigerHarness docs — index

Start here. This routes you to the one doc that answers your question, then
each doc opens with an "At a glance" so you get the answer cheaply and only
read `## Details` when you need to.

TigerHarness (Python 3.11+, MIT; version per the PyPI badge in the
[README](../README.md)) is a vendor-agnostic agent harness (Claude Code or
OpenAI Codex per persona): teams of named AI
personas run against real codebases with iterative execution, Slack
notifications, and persistent per-persona memory. Zero hard dependencies —
every integration is an optional extra; the default execution backend is a
plain `claude -p` subprocess (a persona may run on `codex exec` instead —
[adr/0011](adr/0011-model-vendors-per-persona.md)).

## Find your answer in one hop

| I want to… | Read |
|---|---|
| Install / scaffold a team, see the layout, choose extras | [README](../README.md) |
| Stand up a **brand-new team** from zero to fully operational, step by step, with a verification per step | [new-team-setup.md](new-team-setup.md) |
| Contribute / commit conventions / the review standard | [CONTRIBUTING](../CONTRIBUTING.md), [code-review-standard.md](code-review-standard.md) |
| Understand the journal (subscription backend) end to end | [journal.md](journal.md) |
| Handle an old journal's `kind=workflow` tasks (the workflow compiler was removed; they are listed as retired and never driven) | [journal.md](journal.md#retired-workflow-tasks), [adr/0014](adr/0014-slim-harness-for-a-strong-model.md) |
| Know how a crashed/idle task resumes, how a busy one is told apart (the claiming process and session, not a heartbeat; an owner that cannot be checked is never taken over), why two claimers never both win (a per-task lock), and why a drive works one task | [journal-instant-resume.md](journal-instant-resume.md) |
| Free a task an abandoned session still holds (`journal due` exits 255 when pending work waits six hours behind it) | [journal-instant-resume.md](journal-instant-resume.md#classification) (`tigerharness journal release <id>`) |
| Park a task on an Operator question instead of blocking the drive | [journal-operator-questions.md](journal-operator-questions.md) |
| Understand rails/billing + `status.json` | [subscription-backend.md](subscription-backend.md) |
| Queue a big ask (`journal new --kind task`; the deferred inbox and recurring schedules were removed) | [journal.md](journal.md#configuration), [adr/0014](adr/0014-slim-harness-for-a-strong-model.md) |
| Understand per-persona memory from journal work (the worklog rail) | [per-persona-journal-memory.md](per-persona-journal-memory.md) |
| Send a Slack DM, channel message or file (`tigerharness notify`; bot token + user id in `configs/.env`) | [notify.md](notify.md) |
| Move each persona's tiger-memory store into a native agent-memory notebook (`tigerharness memory export`: one time, no model call, never overwrites a non-empty folder, warns when `MEMORY.md` passes 200 lines or 25 KB), see what a notebook looks like, or curate an export | [native-personas.md](native-personas.md) |
| Know what `init` writes for a persona (its agent file `.claude/agents/<Name>.md`, written once and never rewritten; `autoMemoryDirectory` merged into `.claude/settings.local.json`, left alone with a note when it names another folder or cannot be parsed), how `init --refresh` makes agent files from `prompt.md`, or what dismissing a persona removes | [native-personas.md](native-personas.md#agent-files-from-init) |
| Use tiger-memory (the three bounded stores, CLI, config) | [tiger-memory.md](tiger-memory.md) |
| Understand the memory design (stores + staged compaction, the rationale) | [DESIGN-memory.md](DESIGN-memory.md) |
| Run the team-wide memory sweep | [tiger-memory-sweep-protocol.md](tiger-memory-sweep-protocol.md) |
| Use the backend-agnostic agent SDK | [agent_sdk.md](agent_sdk.md) |
| Put a persona (or the whole team) on ChatGPT via `codex exec` instead of Claude | [adr/0011](adr/0011-model-vendors-per-persona.md), [agent_sdk.md](agent_sdk.md#choosing-a-backend-per-persona-model-vendors) |
| Understand which vendor does a journal task (the driving session's own; drive lanes, `claim` exit 3 and `--any-lane` were removed) | [adr/0014](adr/0014-slim-harness-for-a-strong-model.md), [adr/0012](adr/0012-drive-lanes.md) (history) |
| Ingest a Codex persona's sessions into memory, or sweep one vendor/model lane | [tiger-memory.md](tiger-memory.md), [tiger-memory-sweep-protocol.md](tiger-memory-sweep-protocol.md), [adr/0012](adr/0012-drive-lanes.md) |
| Bring an existing team current (refresh bundled skills, the journal's `OPERATING.md`, changed `AGENTS.md` passages, the `.agents/skills` symlink, `.gitignore`, the hard-limits guard, the drive timer's units; write missing agent files from `prompt.md` and set `autoMemoryDirectory`; edited files are kept, leftovers of removed features are named, and a failed unit re-render exits 1) | [README](../README.md#bundled-agent-skills-claude-code--codex) (`tigerharness init --refresh`), [subscription-backend.md](subscription-backend.md#skills-and-cli), [new-team-setup.md](new-team-setup.md) (the full list) |
| Know what the journal contract (`OPERATING.md`) says: the six steps of a drive, the review rule (one independent reviewer by default, three for releases, migrations, memory, auth or money), and when a drive notifies | [journal.md](journal.md#operatingmd), [subscription-backend.md](subscription-backend.md#operatingmd--the-protocol) |
| Open sessions in a team from your phone (an always-on Remote Control server per team) | [remote-control.md](remote-control.md) |
| Work the journal on a schedule with a systemd timer (`drive-timer`, gated by `journal due`; replaces autodrive), see why a drive did not start (`gate:*` keys, `gate:unknown` included), what a hand-edited unit means (the render stamp), or move a team off autodrive | [drive-timer.md](drive-timer.md) |
| Roll back to tigerharness 0.6.2 (release every claimed task first: 0.6.2 rejects the `owner` key) | [drive-timer.md](drive-timer.md#rolling-back) |
| Move a 0.6.x team to 1.0: retire the inbound Slack bridge (stop its unit, before merging when the team venv is an editable install; remove its files and `.env` keys, keep the bot token for notify) and see which CLI forms changed (`sb text` is `notify text`; `init --multi-team`, `init --no-memory`, `tigerharness tiger-memory`, the `[memory]` extra and `claim --drive-thread` are gone; `init --refresh` names tiger-memory's leftovers) | [migrating-to-1.0.md](migrating-to-1.0.md) |
| Get a second opinion from another vendor (`tigerharness ask codex review.md`: an independent review from Codex, read-only by default (a read-only Claude call also loses its edit tools), refuses when the CLI would bill the API, a Codex API-key login in `auth.json` included) | [ask.md](ask.md) |
| See where the harness is heading (the 1.0 slim-down: Remote Control, native agent memory, a drive timer) | [adr/0014](adr/0014-slim-harness-for-a-strong-model.md) |
| Read past design decisions | [adr/](adr/) (0001 workflow-runner, 0002 phase 2, 0003 remove legacy runners, 0004 bridge idle compaction, 0005 pydantic-ai, 0006 incremental memory sweep, 0007 topic-store revamp, 0008 team event log, 0009 remove single-tenant bridge, 0010 self-driving journal, 0011 model vendors per persona, 0012 drive lanes, 0013 Slack drives as a team setting, 0014 a slim harness for a strong model) |

## Must-not-miss rules (one hop, never bury these)

- **Billing guard** — any session may drive the journal, a phone
  (Remote Control) one included. The one guard: `journal due` (exit 255), and `journal claim`
  inside the drive timer's unit (exit 2), refuse when `claude auth status`
  does not show the claude.ai login (or a `claude setup-token` token from
  `CLAUDE_CODE_OAUTH_TOKEN`), when a key, profile or provider switch
  overrides it, or when either cannot be checked. A refused claim leaves
  `journal/.billing-refused`, which keeps `due` refusing for a day.
  The timer skips quietly only on `due`'s exit 10; every other failure DMs
  the Operator. Unattended drives are safe only while `claude -p` bills the
  subscription. See [drive-timer.md](drive-timer.md#billing-guard) and
  [subscription-backend.md](subscription-backend.md).
- **Cross-root dismiss safety** — `dismiss` removes only units it can tie
  to the team by content: the Remote Control and drive units whose
  `WorkingDirectory` is the team root. The retired bridge's units are never
  touched, only reported, and only when their config resolves inside the
  root (the 2026-06-12 incident class); a relative config resolves against
  the unit's `WorkingDirectory`, never the caller's cwd. See
  [migrating-to-1.0.md](migrating-to-1.0.md#after-you-upgrade).
- **Per-persona memory rail** — journal work is attributed via persona-stamped
  worklog notes, not the raw transcript. See
  [per-persona-journal-memory.md](per-persona-journal-memory.md).

## At a glance (the rest of the system)

- **One execution rail.** `journal` is the execution path: a file-based
  subscription backend that routes agent work through the interactive agent
  app (Claude Code or Codex, per persona), billing a monthly subscription instead of token-metered API. The
  legacy API-billed runners were removed ([adr/0003](adr/0003-remove-legacy-runners.md)).
- **Journal.** Scaffolds single-persona tasks (`kind=task`) from a PRD;
  **10 CLI verbs** cover the lifecycle (incl. team-pinned,
  provenance-stamped scheduling). The gates (`claim`, `release`,
  `step-done`) write persona-stamped worklog notes and refuse to record
  finished work without one; `abort` closes a task without finishing
  it. `claim` records the session's process as the task's owner, and
  the sweep classifies a claimed task busy while that process runs and
  crashed once it is gone (no heartbeat, no timeout). A drive works one
  task; the next drive resumes an idle or crashed task from its
  `next_action`. The
  multi-persona `kind=workflow` was removed
  ([adr/0014](adr/0014-slim-harness-for-a-strong-model.md)); an old
  journal's unfinished workflow tasks are listed as retired.
- **Slack is outbound only.** `tigerharness notify text|file` sends DMs,
  channel messages and files with the team's bot token (the spelling
  skills use; `python -m tigerharness.slack_bridge.notify` still works for
  services) ([notify.md](notify.md)). The inbound Socket Mode bridge was
  retired in 1.0; phone sessions use
  [Remote Control](remote-control.md), and a 0.6.x team cuts over with
  [migrating-to-1.0.md](migrating-to-1.0.md).
- **Tiger-memory.** Per-persona memory as **three bounded, self-pruning
  stores** (skills / must_remember / topics): in-persona extraction turns
  finished sessions into store entries, staged compaction merges / tightens /
  forgets when a surface overflows, and a Python-rebuilt, index-only briefing
  (must_remember + skill index + topic index) is read at session start. A
  team-wide sweep protocol keeps a roster fresh on the subscription rail
  under a lease, watermark, and per-wake cap; a lazy team event log records
  who-did-what ([adr/0008](adr/0008-team-event-log.md)). Design:
  [DESIGN-memory.md](DESIGN-memory.md),
  [adr/0007](adr/0007-topic-store-revamp.md).
- **Team tooling.** `tigerharness init` scaffolds a team and installs four
  bundled skills (drive-journal, journal-new, slack-notify,
  tigerharness-basics) -- one folder,
  worded for every vendor, that Claude Code reads at `.claude/skills` and
  Codex through the `.agents/skills` symlink -- hash-aware so hand-edited
  skills are never overwritten; `dismiss` tears down. `agent_sdk`
  is a typed, backend-agnostic API over the `claude -p` and `codex exec`
  runtimes, chosen per persona through
  `configs/personas.yaml` ([adr/0011](adr/0011-model-vendors-per-persona.md)).
  `drive-timer` installs a systemd timer that drives the journal through
  `claude -p`; an idle check costs a file walk instead of a model session,
  so a timer run never sweeps memory ([drive-timer.md](drive-timer.md)).
- **Logs.** Every CLI reads `TIGERHARNESS_LOG_LEVEL` (default WARNING; `notify` runs at INFO) via one
  helper; one named logger per module; `tests/test_logging_audit.py` enforces
  coverage.

## Current reference vs history

The docs above (plus README/CONTRIBUTING) are the **current reference**.
Past design narratives and decisions live in [adr/](adr/) and the design
record below; don't treat a design narrative as current behavior —
`src/tigerharness/` is the ground truth.

The superseded design narratives that used to live under `docs/history/`
(the tiger-memory rework and the drive-journal redesign notes) were
deleted on 2026-08-11; consult git history if you need them. The durable
decisions they carried live on in [adr/](adr/) and the design docs above.
