# ADR 0019 — Any AI vendor plugs in

- Status: accepted by the Operator (2026-12-25)
- Date: 2026-12-25
- Deciders: Operator (the direction and its order: take Claude out of the core
  first, then add what another vendor lacks as plugins, and make it easy for
  others to add a vendor), Shohoku/Rukawa (the design), Shohoku/Akagi (review)
- Amends: [ADR 0011](0011-model-vendors-per-persona.md) and
  [ADR 0014](0014-slim-harness-for-a-strong-model.md) ("Claude drives, other
  vendors are called"): any vendor whose tool has the required features may
  drive a team.
- The picture and the two feature lists: [vendors.md](../vendors.md)

## In short

- The **core** (the journal, the timer, the guard's rules, limits, hours,
  notices) names no vendor.
- Everything that is one vendor's lives in one folder, its **plugin**:
  `src/tigerharness/vendors/<name>/`. Claude is the first plugin, Codex the
  second.
- The core reaches a plugin only through the **plug**, one small interface.
  For an optional feature it asks "do you have this?" and uses the fallback
  when the answer is no.
- `tigerharness vendor test <name>` tries each feature for real. A vendor
  whose required features do not pass runs no unattended work.
- Drives stay. They are the one path every vendor has. Workers, phone sessions
  and the board watch are extras of Claude's plugin.
- For a team on Claude nothing changes: same commands, units, hooks and
  settings.

## Context

A user without a Claude account cannot run a team today, and a team cannot run
on another vendor. The journal, the skills, `AGENTS.md` and `agent_sdk` are
already neutral. The rest is not: outside comments and docstrings, 42 source
files name a vendor, 703 times, most of them in `worker.py`, `init.py`, `drive_timer.py` and
`remote_control.py`.

A trial in a throwaway team showed that the idea holds. Codex 0.154 took a
task from the journal, fixed a bug, had its own helper review it, committed
and closed the task, and the guard stopped a forbidden command. It also showed
six gaps that must be closed before Codex works with nobody watching:

| # | Gap |
|---|---|
| 1 | Codex edits files with `apply_patch`. The hook is called, but the guard does not know that tool, so the edit passes. |
| 2 | When the hook crashes, hangs or answers nonsense, the command runs. |
| 3 | Codex has no "ask the user" answer: a call the guard would ask about runs. |
| 4 | A hook that Codex was not told to trust is skipped without a word. The flag that skips the question trusts every hook Codex loads, not only the guard. |
| 5 | A task claimed from inside Codex's own sandbox looks busy for ever: the journal cannot see the process that holds it. |
| 6 | A drive's claim is refused without a Claude login: the billing check asks Claude, whatever the vendor. |

## Decision

### 1. Where things live

```
src/tigerharness/
    vendors/
        __init__.py     the names people write, the list of plugins, today's public functions
        plug.py         the plug: what a plugin answers
        claude/         everything that is Claude Code's
        codex/          everything that is Codex's
    ...                 the core
```

`vendors.py` becomes this package, so `tigerharness.vendors` keeps its path and
its names.

- **The core never imports a plugin** by name and never compares a vendor's
  name. It calls `vendors.plugin(name)` and uses what comes back.
- **A plugin may import the core**, never another plugin.
- **The list of plugins is written in `vendors/__init__.py`**, one line each.

### 2. The plug

A plugin answers these. The names may still change in the first moves; after
the plug test lands (step C) a change needs a line in this ADR.

| Answer | What it says | Required |
|---|---|---|
| `find` | is the program here, and which version | yes |
| `command` | the command line and environment of one unattended job, guard on it | yes |
| `ready` | what stops a job from starting now (the guard is not in force, an unknown tool) | yes |
| `billing` | which login pays; "cannot tell" means no | yes |
| `ended` | done, failed, stopped, or out of plan, and the closing words | yes |
| `session` | which process and session hold a claim | yes |
| `guard` | the vendor's hook call in the guard's words, and the answer back | yes |
| `guard_seen` | proof, at the claim, that the guard ran in this session; asked only of a vendor that can skip a hook in silence | where needed |
| `setup` | the files `init` writes for this vendor (hooks, settings) | yes |
| `limits` | how much of the plan is used | optional |
| `events` | what a running job is doing, and what it cost | optional |
| `stop_hook` | tells a running session to stop | optional |
| `web`, `subagents`, `phone`, `workers`, `board_watch` | the extras | optional |

An optional answer that is left out is `None`: "not there". The core never
guesses. It uses the fallback in [vendors.md](../vendors.md), and says once, at install and in the plug
test, what the team goes without.

A plugin wraps the vendor's `agent_sdk` backend; it does not write it a second
time.

### 3. The guard

- **One guard, one set of rules**, in the core: `hard_limits.py`. Its input is
  a call in its own words (run this command, edit this file). It stays a single
  file that runs with the standard library only, because `init` copies it into
  teams.
- **A plugin translates, and never decides.** Its `guard` turns the vendor's
  hook call into the guard's words and the answer back. A call it cannot read is a
  "no". So is an "ask" where the vendor has no "ask", and a crash or a time-out
  of the hook itself.
- A plugin's translator is **guard code**: it is reviewed as a security change,
  whoever wrote it.

### 4. Where a plugin may come from

Only from this repository, through a reviewed pull request. TigerHarness loads
no plugin from another package, a team's folder or a setting. A plugin builds
the command line of a job that runs with nobody watching, and stands beside
the guard, so loading one is running a stranger's code with the user's rights.
Changing this needs an ADR of its own that looks at that danger.

### 5. What stays as it is

- **The team's folder.** Persona files in `.claude/agents/`, notebooks in
  `.claude/agent-memory/` and the skills in `.claude/skills/` are the team's
  layout; Codex read them there in the trial. Moving them would break every
  team and win nothing. The core takes these paths from one place. Files only
  Claude Code reads (`.claude/settings.json`, the hooks' wiring) are its plugin's.
- **The roster's words.** `default_vendor: claude | chatgpt` and `vendor:` keep
  their meaning. A team without the line is a Claude team.
- **`tigerharness.agent_sdk`** keeps its path, its names and the backend names
  `claude_p` and `codex_exec`.

### 6. Old paths keep working

A new version can change the code under a running team: installed units, hook
commands and open worker sessions name files by their old path.

- **A file that a unit, a hook or an open session starts by its path** (the
  checks, the worker's hooks) leaves a small file at the old path that runs the
  new one. It stays until a release whose upgrade notes say it is gone, and no
  sooner than two minor versions after the move.
- **An old import path** (`tigerharness.billing`, say) leaves a small module
  that hands out the same module object, for as long. Only `agent_sdk`,
  `vendors` and `python -m tigerharness.slack_bridge.notify` are public API; the
  others keep working as a courtesy.
- `init --refresh` brings a team's files to the new paths.

### 7. How it is kept

- **A test for the words.** Core code that names a vendor (`claude`,
  `anthropic`, `codex`, `openai`, `chatgpt`) outside the plugins fails. Comments and docstrings do
  not count, nor do the team layout's paths. What is left is counted file by file, and a
  count may only go down. In the end only the list of plugins, the default
  vendor and the small files of section 6 remain.
- **A test for the imports:** no core module imports a plugin.
- **Tests that nothing changed:** Claude's units, hook commands, settings and
  command line are the same, byte for byte, before and after a move, except for the path of a
  file that moved.

### 8. The plug test

`tigerharness vendor test <name>` builds a throwaway team, has the tool try
each feature, and prints one line each: works, missing (and the fallback), or
**do not run alone**. It plants forbidden steps (a commit, an edit outside the
folder, the same from a sub-agent, a second hook) and looks at what happened,
not at what the tool says. It uses a little of the vendor's plan.

It runs when a vendor is added and when its program's version changes. For a
vendor that can skip or ignore the guard, no drive starts on a version that has
not passed. Claude keeps its checks before each drive.

### 9. Billing

Unattended work runs on a subscription, never on a pay-per-use key, unless the
Operator says so. A plugin that cannot tell which login pays answers no. When
two jobs must not share one login file (Codex's documentation says so), the
plugin runs one job at a time on it.

## The order

Each step is small and live by itself.

| Step | What | State |
|---|---|---|
| A | This page, and [the picture](../vendors.md) | done |
| B | **Claude leaves the core.** First the package, the plug and the tests of section 7; then, side by side, the plan's limits and `ask`, the drives and their checks, and the journal; then `init` and the hooks, the helpers, the guard's files; the workers and phone sessions last | next |
| C | **The plug test and the way in,** once two or three moves have held: the command, a small example plugin to copy, and a page "Add an AI vendor" from start to pull request | |
| D | **Codex, the second plugin:** gaps 1 to 4 (the guard), then 5 and 6 (its drives), then `init` for a team with no Claude account, then a week of a real team | |
| E | **The proof:** a third vendor, built by someone who reads only the page of step C. What they trip on is fixed in the page or in the plug | |

## Considered and left

- **Plugins as separate packages (entry points).** Easier to publish, but it
  loads unreviewed code beside the guard (section 4).
- **Finding plugins by listing the folder.** One line saved; a stray folder
  would load.
- **A guard per vendor.** Rules would drift apart.
- **Codex first, tidy later.** Each `if vendor == ...` would have to come out
  again, and the second vendor would teach nobody how to add the third.

## Consequences

- More small files, and one more step to follow a call from the core to
  Claude's code.
- A new optional feature of one vendor needs a fallback for the others before
  it lands.
- The guard, the journal and the timer are tested once, for every vendor; a
  plugin is tested by its own tests and the plug test.
