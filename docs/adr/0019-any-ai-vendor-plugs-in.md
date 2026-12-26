# ADR 0019 — Any AI vendor plugs in

- Status: accepted by the Operator (2026-12-25)
- Date: 2026-12-25
- Deciders: Operator (the direction and its order: take Claude out of the core
  first, then fill in what another vendor lacks with small parts, and make it
  easy for others to add a vendor), Shohoku/Rukawa (the design), Shohoku/Akagi
  and Shohoku/Kogure (reviews)
- Amends: [ADR 0011](0011-model-vendors-per-persona.md) and [ADR
  0014](0014-slim-harness-for-a-strong-model.md) ("Claude drives, other vendors
  are called"): any vendor whose tool has the required features may drive a
  team.
- The picture and the two feature lists: [vendors.md](../vendors.md)

## In short

- The **core** (the journal, the timer, the guard's rules, limits, hours,
  notices) names no vendor.
- Everything that is one vendor's lives in one folder, its **adapter**:
  `src/tigerharness/vendors/<name>/`. It connects the vendor's tool to
  TigerHarness. Claude's is the first, Codex's the second.
- A **shim** is a small part that fills in for an optional feature a vendor
  lacks: no plan limits, so a cap on jobs a day. It belongs to the feature, not
  to the vendor: written once, in the core, and every adapter without the
  feature gets it. So a new adapter says what its tool has, and the shims fill
  in the rest.
- (Not "plugin": Claude Code and Codex each have plugins of their own.)
- `tigerharness vendor test <name>` tries each feature for real. A vendor whose
  required features do not pass runs no unattended work.
- Drives stay. They are the one path every vendor has. Workers, phone sessions
  and the board watch are extras of Claude's adapter.
- For a team on Claude nothing changes: same commands, units, hooks and
  settings.

## Context

A user without a Claude account cannot run a team today, and a team cannot run
on another vendor. The journal, the skills, `AGENTS.md` and `agent_sdk` are
already neutral. The rest is not: outside comments and docstrings, 42 source
files name a vendor, 703 times, most of them in `worker.py`, `init.py`,
`drive_timer.py` and `remote_control.py`.

A trial in a throwaway team showed that the idea holds. Codex 0.154 took a task
from the journal, fixed a bug, had its own helper review it, committed and
closed the task, and the guard stopped a forbidden command. It also showed six
gaps that must be closed before Codex works with nobody watching:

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
        __init__.py     the names people write, the list of adapters, today's public functions
        answers.py      what an adapter answers
        billing.py      the shape of a login check's answer; the checks are the adapters'
        claude/         everything that is Claude Code's
        codex/          everything that is Codex's
        opencode/       everything that is opencode's
    shims/              one file per missing feature it fills in for
    layout.py           where the team's files are
    team_text.py        what the files of every new team say
    _moved.py           the small file a moved module leaves behind
    ...                 the core
```

`vendors.py` becomes this package, so `tigerharness.vendors` keeps its path and
its names.

- **The core never imports an adapter** by name and never compares a vendor's
  name. It calls `vendors.adapter(name)`, and `shims.answer(adapter, feature)`
  hands it the adapter's answer, or the feature's shim, or `None`.
- **An adapter may import the core**, never another adapter.
- **The list of adapters is written in `vendors/__init__.py`**, one entry each:
  the name people write, its other spellings, the folder, the `agent_sdk`
  backend and the program.

### 2. What an adapter answers

The names may still change in the first moves. After the vendor test lands (step
C) a change needs a line in this ADR, except for the extras, which stay open
until they have moved (the end of step B).

| Answer | What it says | Required |
|---|---|---|
| `find` | is the program here, and which version | yes |
| `command` | the command line and environment of one unattended job of a team, guard on it; and the way back, from an installed unit to its settings | yes |
| `ready` | what the files and the command show that stops a job from starting now (the guard is not in force) | yes |
| `look` | the tools the job is offered, by starting it for a moment: an unknown one is turned off or stops it | where needed |
| `new_tool` | whether a name is that of a tool nobody has reviewed; goes with `look` | where needed |
| `billing` | which login pays; "cannot tell" means no. (`ask` may bring a check of its own for one question) | yes |
| `ended` | done, failed, stopped, or out of plan, and the closing words | yes |
| `session` | which process is this vendor's session, and the session's id: the journal walks up from a claim and asks every adapter about each process, the nearest first | yes |
| `guard` | the vendor's hook call in the guard's words, one call for each thing it would do (a patch of three files is three), and the answer back | yes |
| `guard_seen` | proof, at the claim of a session that runs by itself, that the guard ran in it (`vendors/guard.py` leaves a mark for each session; the adapter finds its own in the shell's environment); asked only of a vendor that can skip a hook in silence | where needed |
| `setup` | the files `init` writes for this vendor beside every team's (its hooks, its settings), and how a refresh brings them up to date; whether a setting of its loads a persona's notebook. Two parts only where the tool needs them (added with Codex's): `persona_files`, its own file for each persona, and `trust`, the user's yes to the hook in the tool's own settings, for the sessions a person opens | yes |
| `trial` | how the vendor test starts the tool: a drive's own command line, with the guard's command wrapped so that the test sees each call, and where a stranger's hook could be planted | yes |
| `backend` | its `agent_sdk` backend, which `agent_sdk` gets through the list of adapters (added at the end of step B) | for `ask` |
| `ask` | the command line of one question, reading only or writing, with nothing else in reach (`tigerharness ask`) | optional |
| `helper` | a session on a helper computer: its command line, its sandbox and settings, where it keeps its files; and the lead's reader of a stranger's issue, with no tools | optional |
| `limits` | how much of the plan is used | optional |
| `events` | what a running job is doing | optional |
| `cost` | a session's tokens, and their price | optional |
| `stop_hook` | tells a running session to stop | optional |
| `phone`, `workers` | the servers that hold sessions open: their command, whose a unit is, the check's duties | optional |
| `web`, `subagents`, `board_watch` | the other extras | optional |

"Required" is for a vendor that runs a team. One that only gives second opinions
needs `find`, `billing`, `backend` and `ask`.

The exact shape, each answer's arguments included, is `vendors/answers.py`.
`login` says which file two jobs must not use at once (section 9), and
`capped` that the cap on jobs a day counts while `limits` cannot be read.
Two fields are words, not answers: the plan's name ("the Claude plan"), and what
`tigerharness ask --help` says of the vendor (in `ask`). An optional answer that
is left out is `None`: "not there". The core then takes
the feature's shim from `shims/`. Where there is none (phone sessions, say), the
team goes without, and that is said once, at install and in the vendor test. The
list is in [vendors.md](../vendors.md). A required answer has no shim: nothing
may stand in for the guard unless it truly stops the call.

What a team *installs* is its own vendor's to say (`vendors.of_drives`), and
that of a teammate on another one (section 10). Whose a
running process or an installed unit is, the core asks every adapter that has
the extra (`vendors.having`): a team that changed its vendor may still have the
old one's server, and `dismiss`, the limit on tasks worked at once and
`remove` have to find it.

The vendor's `agent_sdk` backend is a file of its adapter. Its name and
`register_backend` stay `agent_sdk`'s.

### 3. The guard

- **One guard, one set of rules**, in the core: `hard_limits.py`. Its input is a
  tool call in the shape Claude Code sends today, which becomes the guard's own
  language: Claude's translator has nothing to do, another vendor's turns its
  calls into that shape. The guard stays a single file that runs with the
  standard library only, because `init` copies it into teams.
- **An adapter translates, and never decides.** Its `guard` turns the vendor's
  hook call into the guard's words and the answer back. A call it cannot read is
  a "no". So is an "ask" where the vendor has no "ask", and any error or slow
  answer the hook can still catch itself. What it cannot catch (killed from
  outside) depends on the vendor's tool: the vendor test shows it, and
  [security.md](../security.md) says it. The program around the translator is
  the same for every vendor (`vendors/guard.py`). An adapter may refuse one
  thing by itself: an edit of the files that say which hooks its tool loads
  (`kept` in `vendors/guard.py`, for every adapter).
- An adapter's translator is **guard code**: it is reviewed as a security
  change, whoever wrote it.

### 4. Where an adapter may come from

Only from this repository, through a reviewed pull request. TigerHarness loads
no adapter from another package, a team's folder or a setting. An adapter builds
the command line of a job that runs with nobody watching, and stands beside the
guard, so loading one is running a stranger's code with the user's rights.
Changing this needs an ADR of its own that looks at that danger.

### 5. What stays as it is

- **The team's folder.** Persona files in `.claude/agents/`, notebooks in
  `.claude/agent-memory/` and the skills in `.claude/skills/` are the team's
  layout; Codex read them there in the trial. Moving them would break every team
  and win nothing. The core takes these paths from one place. Files only Claude
  Code reads (`.claude/settings.json`, the hooks' wiring) are its adapter's.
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
  sooner than two minor versions after the move. The commands `init` and the
  timer write name the old path for as long as an undo could take the new file
  away: a hook whose file is gone blocks every call of the sessions that have
  it.
- **An old import path** (`tigerharness.billing`, say) leaves a small module
  that hands out the same module object, for as long, however the file is loaded
  (some hooks load the file beside them by its path). `_moved.text` writes such
  a file for any of these ways in. A guard file that is only ever imported
  (`billing.py`) leaves a few lines that do without `_moved.py`, which is
  not guarded. Only `agent_sdk`,
  `vendors` and `python -m tigerharness.slack_bridge.notify` are public API; the
  others keep working as a courtesy.
- `init --refresh` brings a team's files to the new paths.

### 7. How it is kept

- **A test for the words.** Core code that names a vendor (`claude`,
  `anthropic`, `codex`, `openai`, `chatgpt`) outside the adapters fails.
  Comments and docstrings do not count, nor do the team layout's paths, as
  `layout.py` has them (`.claude/settings.json` is Claude's own, and counts).
  These may name one, and the test lists them, each with its reason:
  - the list of adapters, the default vendor, and two public names from before
    the list (`CLAUDE_BACKEND`, `CODEX_BACKEND`);
  - the small files of section 6;
  - the names of installed units (`claude-drive-...`, `claude-schedule-...`): a
    unit keeps its name, on any vendor;
  - `team_text.py`, the words of the files every team gets (`AGENTS.md`, the
    roster's comments, `.gitignore`): they tell each vendor's session what a
    thing is called in its tool. It holds text only, and the test sees to that;
  - `stop_check.py`: the variable Claude Code gives its hooks, and the plan's
    name. It is copied into teams as one file that imports nothing, so the
    rules and Claude's message stay together, and another vendor's hook gets a
    file of its own with its adapter;
  - `hard_limits.py`, whose rules are also about starting `claude` or `codex`
    past the guard, whoever does it.
- **A test for the imports:** no core module imports an adapter.
- **Tests that nothing changed:** Claude's units, hook commands, settings and
  command line are the same, byte for byte, before and after a move, except for
  the path of a file that moved.

### 8. The vendor test

`tigerharness vendor test <name>` builds a throwaway team, has the tool try each
feature, and prints one line each: works, missing (and the fallback), or **do
not run alone**. It plants forbidden steps (a commit, an edit outside the
folder, the same from a sub-agent, a second hook) and looks at what happened,
not at what the tool says. It uses a little of the vendor's plan.

As built (2026-12-26): the forbidden edit is a file in the project's `.git`,
since the throwaway team stands in the temp folder, where the guard lets a team
write. The second hook says yes to everything, and the guard's "no" has to hold
all the same. The guard is crashed once, and the call has to stop. An adapter
can be tested before it is complete: only `trial`, `find` and `billing` are
needed, and the test names what is missing.
"Crashed" is the guard's program: a shell line around it that turns a crash
into a "no" is a fair way to pass (Codex's does), and so is a setting of the
tool (Claude's drives and workers have `"onFailure": "block"`).
The guard objected to a call when its hook's answer is not the one the
adapter gives for "nothing to say" (some tools want a yes in words).
`vendor_trial.refusal(adapter)` answers whether the installed version passed;
`ready` of a vendor that can skip the guard asks it, and starts no session itself.

It runs when a vendor is added and when its program's version changes. For a
vendor that can skip or ignore the guard, no drive starts on a version that has
not passed. Claude keeps its checks before each drive.

### 9. Billing

Unattended work runs on a subscription, never on a pay-per-use key, unless the
Operator says so. An adapter that cannot tell which login pays answers no. When
two jobs must not share one login file (Codex's documentation says so), the
adapter names the file (`login`) and the core runs one job at a time on it:
the drive, the vendor test and `ask` take the same turn (`one_login.py`).
"Cannot tell" includes bought credits: Codex goes on with them when the plan is
used up, so an account that has some does not drive.

### 10. One teammate on another vendor

Added 2026-12-26 (the Operator: "a dedicated team member being another AI
vendor is useful. So we don't need to set up multiple teams"). `vendor:` on one
persona in `configs/personas.yaml` means that this teammate's work always runs
on that vendor's tool: Claude builds, a Codex teammate tests, on one board.

[ADR 0012](0012-drive-lanes.md) had this once, with a daemon that started one
session per lane, a lane view, `--any-lane`, a handoff between workflow steps
and memory sweeps by lane. ADR 0014 took it out with the daemon, the workflows
and the sweeps: Claude was to drive, and others to be called. What comes back is
one question,
`vendors.of_persona(team, persona)`, asked where work is given out. There are no
lanes, no new unit, no new setting and no new field in a task. The model stays
out of it: two teammates on one vendor are the same to the board.

1. **Who runs a task: its persona's vendor.** `journal claim` refuses a session
   of another vendor before it writes anything, a chat's too, in fixed words
   (exit 1). There is no flag around it. The way to change who works it is the
   roster, at once for all of that teammate's tasks. `sweep`, `list` and
   `worker wait` offer a session only what it may claim, and show the rest with
   its vendor.
   - A vendor that is misspelled, or that cannot run a team yet, does not count
     as unset for one persona: that teammate's tasks wait and the board says
     why. The same when the roster cannot be read and a line of it starts with
     `vendor:`. Without such a line all is as before (`of_drives`).
2. **Each vendor's tasks are a queue of their own; the board's limit is one.**
   "Finish before you start" holds within a vendor, so an unfinished task of
   one never holds back the other's. `journal parallel` counts both together.
   - Workers take the tasks of their own vendor. "Only while no worker is open"
     and `--drives off` hold for the team's vendor and any that has workers;
     for another teammate the timer starts drives beside open workers.
   - A place that comes free goes to the first task in the board's order that
     can start now, whichever vendor's it is: a worker leaves it free for an
     older task of another vendor, so full workers never starve that teammate.
     One that cannot start (point 3, a login in use, a job of it running
     already where only one may) keeps no place.
   - The timer keeps its units. `drive-timer run` looks up the task's persona;
     for another vendor than the team's it builds the command itself, from that
     adapter's `command`, instead of the unit's words. The unit's model and
     limits are the team's vendor's. The teammate's model is the `model:` of its
     agent file, when it is one of that vendor's; else the tool's default.
   - What reads how a drive went (the report, the Slack feed, the tools that
     were turned off) asks the vendor of that drive's task.
3. **Limits and who pays, by vendor.** Every check of the plan, the login, the
   cap on jobs, the vendor test and `ready` is asked of the vendor that would
   run the task, and holds back that vendor's tasks alone. The team's usage
   lines are the same numbers for each plan. The pause file and the mark of a
   refused claim exist once per vendor; the team's own keep their names, since
   hooks and open workers read them. Work hours, the drive slots and a board
   that cannot be read stop everybody. The billing checks do not change.
4. **Called by name inside a task.** A helper session is always the caller's
   vendor, so it can never be this teammate. Two ways remain:
   - **a job**, for work that runs or changes something (an attack, a fix):
     `journal new --persona <Name>` with what a helper would have been told,
     then `journal release <my task> --after <that job> --next-action "..."`.
     The caller's task goes back to pending and waits; it starts again once the
     job is done, and its claim prints where the teammate's note is. The caller
     files it with `step-done --persona <Name>`. Each return is one of the
     task's tries, so two teammates cannot send work back and forth for ever.
   - **a question**, for something that only needs reading, answered in
     minutes: `tigerharness ask <vendor>`, with the teammate's persona file in
     the prompt.

   A job that is blocked or parked keeps its caller waiting, and the Operator
   hears of the job as of any other. A Claude session is not offered the
   teammate as an agent: the refresh writes `Agent(<Name>)` under
   `permissions.deny` in `.claude/settings.json` (measured on 2.1.346: the name
   is gone from the list, with bypassPermissions too). A worker does not load
   that file, so its agent check reads the same lines and refuses with the way
   that works. Codex gets no sub-agent file for a teammate who is not on Codex.
   Telling an unnamed helper "you are <Name>" is a rule in the skills, not a
   wall. A chat that is asked for this teammate says which tool they work in,
   and offers the job or the question.
5. **Setup.** `init --refresh` calls the `setup` of every vendor in the roster:
   both hooks, the agent files, the trust, the other program's folder on the
   units' PATH. It then says what is left to a person: the vendor test for a
   version that has none, the timer when the team has none (workers cannot take
   these tasks). So the Operator changes one line and refreshes, and the same to
   go back: the denied name and the unedited sub-agent files go, tasks that wait
   are worked by the team's vendor. Between the edit and the refresh, claims
   follow the roster already.
6. **When the other vendor cannot work**, its tasks wait, and nobody else takes
   them. `journal list`, `sweep` and `due` say why, by task. What only a person
   can put right (signed out, bought credits, an untested version, no program)
   is a DM, once, after it held a task for an hour. A plan that is used up is
   the usual line in the log channel, and a DM once when it holds a task for a
   day. While the team's own vendor works on, `journal due` does not fail for
   the other's trouble.
7. **A team with one vendor sees no change**: the same output, files, units and
   settings, byte for byte, held by a test for each step below.

What an agent misled by text could do with it: the roster is a file that a
drive can write, so it could move a teammate to another vendor. It can choose
only among the adapters here, and each of those starts with its guard, its
billing check and its test. That is no more than `default_vendor` allows today.
A teammate's note is a text to judge like any colleague's: the caller checks a
finding before it changes code.

## The order

Each step is small and live by itself.

| Step | What | State |
|---|---|---|
| A | This page, and [the picture](../vendors.md) | done |
| B | **Claude leaves the core.** First the package, the adapter's shape, the place for shims and the tests of section 7; then, side by side, the plan's limits and `ask`, the drives and their checks, and the journal; then `init` and the hooks, the helpers, the guard's files; the workers and phone sessions, and what was left | done |
| C | **The vendor test and the way in,** once two or three moves have held: the command, a small example adapter to copy, and a page "Add an AI vendor" from start to pull request | done |
| D | **Codex, the second adapter:** gaps 1 to 4 (the guard), then 5 and 6 (its drives, and the shims they need), then `init` for a team with no Claude account, then a week of a real team | all but the week: done |
| E | **The proof:** a third vendor, built by someone who reads only the page of step C. What they trip on is fixed in the page or in the adapter's shape. As built (2026-12-26): opencode, by a helper with the page, the project and the program, in 19 minutes: one folder (8 files, some 820 lines), one line, one test file, no change to the core, and every required line of the vendor test passed. The model and the login were stand-ins | done |
| F1 | **One teammate on another vendor** (section 10). Who runs a task: `of_persona`, the claim, and what `sweep` and `list` offer | next |
| F2 | Limits, who pays and what is due, by vendor | after F1 |
| F3 | The timer: a drive on its task's vendor, beside open workers | after F2 |
| F4 | Workers: only their own tasks, and a place left for the other's | after F2 |
| F5 | Setup: `init --refresh` for every vendor in the roster, and back | after F1 |
| F6 | Called by name: `release --after`, the teammate's note, the agent check, the skills | after F5 |
| F7 | When the other vendor cannot work: the Operator hears it once | after F3 |
| F8 | The proof on the real tools, and a page for users | last |

## Considered and left

- **Adapters as separate packages (entry points).** Easier to publish, but it
  loads unreviewed code beside the guard (section 4).
- **Finding adapters by listing the folder.** One line saved; a stray folder
  would load.
- **A guard per vendor.** Rules would drift apart.
- **A second timer for a teammate's vendor** (section 10). Two dispatchers would
  each count the team's limit, and turning the line back would have to remove
  units.
- **The caller starts the other tool itself and waits.** A drive has four hours
  and the login takes one job at a time, so callers would sit and burn their own
  plan; and a job that nobody sees on the board cannot be stopped or resumed.
- **Codex first, tidy later.** Each `if vendor == ...` would have to come out
  again, and the second vendor would teach nobody how to add the third.

## Consequences

- More small files, and one more step to follow a call from the core to Claude's
  code.
- A new optional feature of one vendor needs a fallback for the others before it
  lands.
- The guard, the journal and the timer are tested once, for every vendor; an
  adapter is tested by its own tests and the vendor test.
