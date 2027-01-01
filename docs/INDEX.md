# TigerHarness docs — index

Start here. This routes you to the one doc that answers your question.

TigerHarness (Python 3.12+, Linux, MIT; version per the PyPI badge in the
[README](../README.md)) turns a folder into a team of Claude Code personas:
a file-based task journal, a systemd timer and watcher that work it, an always-on
Remote Control server per team, Slack notify, and a notebook per persona
(Claude Code's agent memory). It has no required dependencies.

## Find your answer in one hop

| I want to… | Read |
|---|---|
| Know what TigerHarness is for, set up a first team with an AI's help, use it day to day | [README](../README.md) |
| Look up a command, an install option, an extra or a setting (environment variable, `configs/.env` key) | [reference.md](reference.md) |
| Stand up a **new team**, every step in full with a check per step; see the team folder's layout | [new-team-setup.md](new-team-setup.md) |
| Set up a team on a **ChatGPT plan** (Codex), with no Claude account, and know what is different there | [codex-team.md](codex-team.md) |
| Have **one teammate** of a team on Claude work on a ChatGPT plan (Codex), and take it back | [teammate-on-codex.md](teammate-on-codex.md) |
| **Upgrade** to 0.10, from 0.9, 0.8 or 0.7 (short) or from **0.6.x**, start to finish: the before-you-upgrade checklist and why each item comes first, memory export and curation, `init --refresh` and what to do with each note, the agent files and charter, deleting the leftovers (tracked and gitignored), the drive timer, Remote Control, rollback for a PyPI or editable install, every CLI break | [upgrading.md](upgrading.md) (its old name, [migrating-to-0.7.md](migrating-to-0.7.md), leads there) |
| Know what an update brought that a team has to **switch on**, such as workers (`tigerharness whats-new`) | [upgrading.md](upgrading.md#switch-on-what-is-new) |
| Move a team **from drives to workers**, and back | [remote-control.md](remote-control.md#from-drives-to-workers) |
| Read what is new in the newest release (there is no CHANGELOG; releases are on GitHub) | [release-notes.md](release-notes.md) |
| Understand the journal: tasks from queue to done, the verbs, the worklog | [journal.md](journal.md) |
| Know the `status.json` fields, the state transitions and the `OPERATING.md` contract | [subscription-backend.md](subscription-backend.md) |
| Know how a crashed or idle task resumes, how a busy one is told apart (the claiming process and session), and why two claimers never both win | [journal-instant-resume.md](journal-instant-resume.md) |
| Work several tasks at once (`journal parallel`), or make one wait for another (`journal after`) | [drive-timer.md](drive-timer.md#several-tasks-at-once) |
| Have the board take important tasks first (`journal important`, `journal new --important`), and why a drive may not mark one | [drive-timer.md](drive-timer.md#important-tasks-first) |
| See what each task cost, in money at API prices, turns and time (`journal cost`) | [journal.md](journal.md#what-a-task-cost) |
| Have a task come back every week or month by itself (`tigerharness schedule`) | [journal.md](journal.md#tasks-that-repeat) |
| Give a task that is queued or running more words, and have its session read them (`tigerharness journal tell`) | [journal.md](journal.md#more-words-for-a-task) |
| Stop a running task safely, pause it, end it right now, or let it go on (`tigerharness journal stop` / `resume` / `abort`) | [journal.md](journal.md#stopping-a-task) |
| Free a task an abandoned session still holds (`tigerharness journal release <id> --force`) | [journal-instant-resume.md](journal-instant-resume.md#classification) |
| Have a session follow up when a task finishes (the board watch), or turn that off | [journal.md](journal.md#board-watch-a-session-follows-up-when-a-task-finishes) |
| Park a task on an Operator question instead of blocking the drive | [journal-operator-questions.md](journal-operator-questions.md) |
| Handle an old journal's `kind=workflow` tasks (listed as retired, never driven) | [journal.md](journal.md#retired-workflow-tasks) |
| Work the journal unattended (`drive-timer`: a timer, and a watcher that starts a drive as soon as a task lands, both gated by `journal due`), cap how many drives run at once on the computer across every team (`drive-timer limit`), set how much of the Claude plan drives may use (`drive-timer usage` for the computer, `journal usage --five-hour N --weekly N` for one team), spread a team's work over the week or put one team before another (`journal usage --daily N`), set when a team's unattended work may run (`journal hours`), see why a drive did not start, or what the billing guard checks | [drive-timer.md](drive-timer.md) |
| Follow what the drives are doing from a Slack channel | [drive-timer.md](drive-timer.md#the-status-feed) |
| See or change a drive's memory and process limits, or read why a limit stopped one | [drive-timer.md](drive-timer.md#limits-a-runaway-stays-in-its-own-unit) |
| Open sessions in a team from your phone (Remote Control) | [remote-control.md](remote-control.md) |
| See or change the memory and process limits of a team's phone sessions, or end a runaway in one | [remote-control.md](remote-control.md#memory-and-process-limits) |
| Send a Slack DM, channel message or file (`tigerharness notify`) | [notify.md](notify.md) |
| Know what a persona is (its agent file), how `init --refresh` makes one from a `prompt.md` (and when it will not), how its notebook loads, or export a 0.6.x tiger-memory store into notebooks (`tigerharness memory export`) | [native-personas.md](native-personas.md) |
| Know which AI and which model each teammate uses, in a chat, a drive or a worker (`tigerharness vendor team` lists it), or give one a model of its own (its agent file's `model:`) | [native-personas.md](native-personas.md#which-model-a-persona-uses) |
| Bring an existing team current (`tigerharness init --refresh`): what it changes, and the leftovers it only names | [new-team-setup.md](new-team-setup.md#9-keep-the-team-current-init---refresh) |
| Get a second opinion from another vendor (`tigerharness ask codex review.md`) | [ask.md](ask.md) |
| Test what an AI vendor's tool can do, before it works alone (`tigerharness vendor test codex`) | [vendors.md](vendors.md#the-test) |
| **Add an AI vendor** that TigerHarness does not know: from its hook and its terms to the pull request, with an example to copy | [add-a-vendor.md](add-a-vendor.md) |
| See how AI vendors plug in: the core, the adapters, the shims, what a vendor's tool needs, and what works today | [vendors.md](vendors.md), and why: [adr/0019](adr/0019-any-ai-vendor-plugs-in.md) |
| Report a bug in tigerharness (`tigerharness report`) | [reference.md](reference.md#commands) |
| Let one team take the reports of the others on the same computer | [reference.md](reference.md#reports-between-teams-on-one-computer) |
| Know what a session can do as you, what TigerHarness guards and what it leaves to you; report a vulnerability | [security.md](security.md) |
| Use the backend-agnostic agent SDK, or pick a backend per persona | [agent_sdk.md](agent_sdk.md) |
| Work on this repository as an AI session, or from a second computer | [AGENTS.md](../AGENTS.md), then [adr/0015](adr/0015-several-computers-through-github.md) (proposed; the helper is `tigerharness helper` and the lead `tigerharness helpers` in [reference.md](reference.md#commands), with the repository's `helper-loop` skill); an order any free helper can do, and who is around: [adr/0016](adr/0016-orders-for-any-helper.md); a helper's notebook, and a team that leads or helps per project: [adr/0017](adr/0017-a-helpers-notebook-and-roles-per-project.md) (part 1 accepted); several projects on one computer, the helper's plugin, and a team that helps: [adr/0018](adr/0018-several-projects-and-a-team-that-helps.md) (accepted) |
| Add a computer as a helper, or set one up for a team, every step with a check: a virtual machine on a Mac, AWS, Google Cloud, any Ubuntu computer (`computer/ubuntu.sh`, `computer/lima.yaml`), or by hand | [add-a-computer.md](add-a-computer.md) |
| Let a helper work several orders at once (`helper parallel`), and what a computer carries | [add-a-computer.md](add-a-computer.md#several-orders-at-once) |
| Test a site in the Mac's own Chrome or Safari from the virtual machine that runs on it: the test bridge, a small product of its own in `test-bridge/`, and how to write a connector for your site | [test-bridge/README.md](../test-bridge/README.md), and why: [adr/0020](adr/0020-the-test-bridge.md) (accepted) |
| Contribute: setup, tests, the commit and review rules, cutting a release (the version lives only in `pyproject.toml`) | [CONTRIBUTING](../CONTRIBUTING.md), [code-review-standard.md](code-review-standard.md) |
| Know why the harness is shaped this way | [adr/0014](adr/0014-slim-harness-for-a-strong-model.md) (the 0.7 slim-down) and the earlier [adr/](adr/) |

## Must-not-miss rules

- **Unattended drives are safe only while `claude -p` bills the
  subscription.** The drive timer checks before every run: `journal due`
  exits 255, and `journal claim` inside the timer's unit exits 2, when
  `claude auth status` does not show the claude.ai login, when an API key,
  profile or cloud-provider switch would override it, or when that cannot
  be checked. Every failure is told, at most once a day per kind (a
  failed drive: per kind and task): a DM, or the log channel for a failed
  drive that stops no later one;
  exit 10 (nothing due, no drive slot free, the plan used to the team's
  usage line) is a
  quiet skip. See
  [drive-timer.md](drive-timer.md#billing-guard).
- **An editable install upgrades when its checkout changes.** If a team's
  venv installs a tigerharness checkout in editable mode, merging into that
  checkout is the deploy. Stop the old autodrive, the Slack bridge unit,
  the tiger-memory doctor's timer and the SessionStart sweep hook, and
  export the memory stores, *before* merging a newer version, or they restart into
  code that no longer exists. Then `uv sync`, which removes the stale
  `tiger-memory` script. See the checklist in
  [upgrading.md](upgrading.md#at-a-glance).
- **Release every claimed task before rolling back to 0.6.2.** A claim
  records an `owner` key that 0.6.2 rejects, so a claimed task does not
  load there. Clear every wait (`journal after <id> --clear`) and resume
  or abort every paused task too. An editable install rolls back by
  checking out the old
  code, not by pinning a version. See
  [upgrading.md](upgrading.md#rolling-back).
- **Phone sessions run in the live team folder with its own settings.**
  Remote Control uses `--spawn=same-dir`, never `worktree`, which would
  split `journal/` and the notebooks across copies. The hard limits live
  in `.claude/settings.json` and its `PreToolUse` hook so they hold there
  too, and your claude.ai account is what guards access: turn on
  two-factor login. See [remote-control.md](remote-control.md).
- **Only the journal's gates write `worklog/`.** `claim --driver`,
  `release --state done --output` and `step-done` stamp each note with its
  persona; a drive's `done` is refused without one. A hand-written note breaks
  that record. See [journal.md](journal.md#the-worklog).
- **`dismiss` removes only what it can tie to the team by content:** the
  systemd user units that work in the team folder, going by their
  `WorkingDirectory` and `ExecStart` (`tigerharness units` lists them). A
  unit that may be another folder's, or a 0.6.x Slack bridge's, is named,
  never removed.

## At a glance

- **Journal.** `kind=task` work from a brief, fourteen verbs. `claim` records
  the session's process as the owner; the sweep calls a claimed task busy
  while that process runs and crashed once it is gone. A drive works one
  task, and the next drive resumes an idle or crashed one from its
  `next_action`. A per-task lock makes `claim` a real compare-and-set.
  `stop` pauses a task until `resume`.
- **Drive timer.** Per team, a systemd timer every few minutes, and a
  watcher on `journal/active/` as soon as a task lands or an answer comes
  back, run `journal due` (a file walk) and start a `claude -p` drive only
  when a task is actionable, one at a time unless `journal parallel` says
  more. Off by default.
- **Remote Control.** One always-on server per team, so the Operator can
  open sessions in the team folder from the Claude app.
- **Personas and memory.** A persona is its agent file,
  `.claude/agents/<Name>.md`. Its notebook, `.claude/agent-memory/<Name>/`,
  is Claude Code's agent memory; the default persona's loads in the main
  session through `autoMemoryDirectory`.
- **Slack is send-only.** `tigerharness notify text|file`, also callable as
  `python -m tigerharness.slack_bridge.notify` for outside services. A team
  that sets a log channel gets its routine news (`--log`), the drive
  timer's status feed and one message that shows the board there.
- **Hard limits.** `init` installs `.claude/hooks/hard-limits.py` and
  registers it in `.claude/settings.json`; it denies force-pushes, pushes
  to `main`, pushes to a remote the repository did not have, tags pushed
  in bulk, remote deletes, blanket adds, `--amend`,
  `--no-verify` and `sudo` in every session in the team folder. No timer
  drive starts while it is not in force.
- **Board watch.** `init` also installs `.claude/hooks/board-watch.py`, a
  `SessionStart` hook: each session in the team folder wakes when a task
  on the board finishes, and tells you.
- **Stop check.** `init` also installs `.claude/hooks/stop-check.py`, a
  `PostToolUse` hook: it tells a session at work that the Operator asked
  to stop its task or that the task's brief has a new part, or a drive
  that the Claude plan is nearly used up.
- **Other vendors.** `tigerharness ask codex` sends one prompt to Codex
  and prints the answer; `agent_sdk` is a typed API over the `claude -p`
  and `codex exec` CLIs.
- **Logs.** Every CLI reads `TIGERHARNESS_LOG_LEVEL` (default `WARNING`;
  `notify` runs at `INFO`); modules that make decisions have a named
  logger, which `tests/test_logging_audit.py` enforces. The console says
  a problem once, as `warning: ...`; a unit's log, and anyone who sets
  the variable, gets every line with its level and logger (`WARNING
  tigerharness.journal.cli: ...`). `src/tigerharness/_logging.py` has
  the rule.

## Current reference vs history

The docs above, the README and CONTRIBUTING describe tigerharness as it
is; `src/tigerharness/` is the ground truth where they differ. The
[ADRs](adr/) record why it got this way (0001 workflow runner, 0002 its
phase 2, 0003 remove legacy runners, 0004 bridge idle compaction, 0005
pydantic-ai, 0006 incremental memory sweep, 0007 topic-store revamp, 0008
team event log, 0009 remove single-tenant bridge, 0010 self-driving
journal, 0011 model vendors per persona, 0012 drive lanes, 0013 Slack
drives as a team setting, 0014 a slim harness for a strong model); many
describe features 0.7 removed, so read them as history.
