---
name: tigerharness-basics
description: The basics of operating a tigerharness team -- what each `tigerharness` CLI sub-command does (init, dismiss, journal, drive-timer, remote-control, ask, memory export, notify), the team file structure init scaffolds (what is source of truth vs generated), where a persona and its memory live, and how to recruit a new persona onto an existing team. Use when someone asks "how do I add a persona / team member", "what does tigerharness init do", "what is this folder for", "how do I update the bundled skills", "how do I get a second opinion from Codex", "stop / pause / resume task X", "open a worker", "what is new after the update", or any other how-does-my-own-team-work question.
---

# tigerharness-basics

How your team works: the `tigerharness` CLI and the files around you.
This describes a fresh team as `tigerharness init` scaffolds it. Your
team's charter (`charter/README.md`) and knowledge base (`knowledge/`)
may add local rules; where they differ, the team's own rules win.

## The CLI at a glance

Run `tigerharness --help` for the list:

- `tigerharness init` — scaffold a team or a persona; `--refresh` brings
  an existing team's shipped files current.
- `tigerharness dismiss` — tear down a team or one persona, interactively.
- `tigerharness journal` (alias: `j`) — the task queue: tasks as folders
  under `journal/`.
- `tigerharness drive-timer` (alias: `dt`) — a systemd user timer and
  watcher that work the journal unattended, in headless sessions.
- `tigerharness units` — every timer and service that works in the team's
  folder: when each runs next, how its last run ended. Read-only.
- `tigerharness whats-new` — what an update brought that this team can
  switch on and has not. Read-only.
- `tigerharness schedule` — tasks that repeat: a timer puts the same brief
  on the board every Monday, say. The Operator sets one up (`add`); a drive
  or a worker cannot.
- `tigerharness remote-control` (alias: `rc`) — the team's always-on
  Remote Control server, so the Claude apps can open sessions here.
- `tigerharness ask` — send one prompt to another vendor's CLI (an
  independent review from Codex, say) and print the answer.
- `tigerharness memory export` — move a persona's old tiger-memory store
  into its notebook, once.
- `tigerharness notify` — send Slack messages from a session.
- `tigerharness report` — a problem with tigerharness itself, or an idea for
  it: handed to the team on this computer that takes reports, else made ready
  for a person to post on GitHub (the `report-bug` skill). `--sent` shows
  what became of this team's; `--take <persona>` makes this team the taker.

## `tigerharness init`

Scaffolds a team folder and a persona in it: the persona's agent file
(below) and its row in the roster. Interactive by default; every prompt
has a flag:

    tigerharness init --team <Team> --persona <Name> --dir <teams-root>
    tigerharness init -y      # persona "assistant", in the first team found
                              # here or a new one, "tigers"

Other flags: `--team-dir`, `--goal` (the team's mission sentence),
`--traits` (the persona's starting traits), `--vendor` (a new team's
default vendor, `claude` or `chatgpt`),
`--no-slack` (no `configs/.env` for the notify token), `--remote-control` /
`--no-remote-control` (on by default with `--yes`), and `--drive-timer` /
`--no-drive-timer` (off unless asked for, even with `--yes`, because it
spends subscription quota unattended). Running `init` against an existing
team recruits a persona (below); it only fills in what is missing.

`--refresh` recruits nobody. It brings an existing
team's shipped files current, and is the command to run after upgrading
tigerharness:

    tigerharness init --refresh --team-dir <path-to-team>

It never overwrites your edits. A file is replaced only while it is
byte-identical to a version tigerharness shipped:

- **skills** in `.claude/skills/`: missing ones are installed, unedited
  ones refreshed, edited ones left alone (delete one to take the shipped
  version). A skill that no longer ships is deleted if unedited, and
  named if edited.
- **`journal/OPERATING.md`**: refreshed if unedited, and written when the
  team has a `journal/` without one (deleting an edited copy is how you
  take the shipped one back). A refresh never creates `journal/` itself.
- **`AGENTS.md`**: a passage a release changed is replaced only where your
  file holds the shipped text exactly; an edited one is named for you to
  update by hand.
- **agent files**: a roster persona that still has only
  `personas/<Name>/prompt.md` gets `.claude/agents/<Name>.md` made from
  it. An agent file that exists is never rewritten.
- **`autoMemoryDirectory`** in `.claude/settings.local.json` is set to the
  default persona's notebook when absent. The file is merged, never
  rewritten; another value, or a file that does not parse, is named and
  left alone.
- **`.gitignore`**: missing shipped lines are appended; nothing is removed.
- **the hard-limits guard** (`.claude/hooks/hard-limits.py`), **the
  board watch** (`.claude/hooks/board-watch.py`) and **the stop check**
  (`.claude/hooks/stop-check.py`) are installed or refreshed, and the
  `.agents/skills` symlink is recreated. The guard's and the stop check's
  entries are added to `.claude/settings.json`, and the board watch's
  unless the team turned it off (`"TIGERHARNESS_BOARD_WATCH": "0"` in that
  file's `env`); the rest is kept. A hook command exactly as an older
  `init` wrote it becomes its `python3 -I` form; one edited by hand is left,
  with a note. No timer drive starts while the guard is not in force.
- **`configs/.env`** is made private (mode 600) when group or others can
  read it.
- **the drive timer's units**, if the team has them, are re-rendered
  while unedited (their first line is a render stamp). An edited unit is
  named and left alone; `drive-timer install --force` takes the new
  render. A refresh that cannot re-render them exits non-zero.
- **leftovers** of removed features (`TIGERHARNESS_AUTODRIVE_*` keys in
  `configs/.env`, workflow playbooks, `journal/deferred/` entries, a live
  autodrive daemon, and the retired Slack bridge's files, `.env` keys and
  `slack-bridge-*.service` unit) are named, one line each, and never
  touched.

**After an update, tell the Operator what is new.** The refresh ends with the
things this team has not switched on, each named once; `tigerharness
whats-new` shows them again. Tell the Operator in a few plain sentences what
each would do for them and which you advise. Switch on only what they choose.

## `tigerharness dismiss`

Walks you through picking a team or persona, shows the removal plan, and
asks before deleting anything. A persona goes with its agent file and
notebook; a team with every systemd user unit that works in its folder, its
own timers included. `--dry-run` prints the plan and deletes nothing; try it first.
`--dir` is the teams root.

## `tigerharness journal` (alias: `j`)

Tasks live in `journal/` at the team root; run journal commands from
there. To queue and look:

    tigerharness journal new --prd brief.md [--persona <Name>] [--title "..."]
    tigerharness journal list
    tigerharness journal status <task-id>
    tigerharness journal tell <task-id> --note more.md [--by <who>]   # more words for its brief
    tigerharness journal stop <task-id> [--now]
    tigerharness journal resume <task-id>
    tigerharness journal abort <task-id> --reason "..." [--now]
    tigerharness journal parallel [N]      # tasks worked at once (default 1)
    tigerharness journal usage [--five-hour N] [--weekly N] [--daily N]   # this team's usage lines and daily share
    tigerharness journal hours [HOURS... | none | --anyway]   # when its unattended work may run
    tigerharness journal after <task-id> [<other-id>...] [--clear]
    tigerharness journal important <task-id> [--clear]   # the board takes it first (not from a drive)

**When the Operator says "stop task X"** (or pause, resume, cancel), find
the id with `journal list`, run the command and pass on what it prints:

- `stop <id>`: the session working on it finishes its step, and the task
  is paused: no drive takes it. Other tasks go on.
- `stop <id> --now`: ends the drive in the middle of its step. Only when
  they want it ended right now.
- `resume <id>`: lets a paused task go on, or calls a stop off.
- `abort <id>`: stops it for good.

**New words for a task that is queued or running** go through `tell`, never
through `stop` and `resume`: they land at the end of its brief, and the
session at work on it is told to read them.

Use the `journal-new` skill to write the brief: it adds the Operator's
verbatim message. Working a task is skill-only: the `drive-journal` skill
runs `sweep`, `claim`, `step-done` and `release` in order, and the
journal's `OPERATING.md` is the full contract. There is no CLI that works
a task, because the work needs an agent. `answer` is the Operator's: it
returns a task parked in `needs_input/` to the queue. `due` is the drive
timer's read-only check.

Every task is `kind=task`, owned by one persona. Old `kind=workflow`
tasks are listed as **retired** and never driven; `journal abort` closes
one, and tigerharness 0.6.2 can still run one.

## `tigerharness drive-timer` (alias: `dt`)

`install` writes the team's systemd user units: a check (a service), a
timer, a watcher and a drive template. The watcher runs the check as soon
as a task lands in `journal/active/` (a new task, an answered question),
and the timer ten minutes after each check ends (`--interval`), which also
resumes released or crashed tasks. The check runs `tigerharness journal
due`, a file walk; only when work is due does it start a drive, one
headless session running `drive-journal` on one task, for each task
due, up to the team's `journal parallel` setting (default 1). A task made
with `journal new --after <id>` waits until that task is done.
Options: `--model`, `--max-budget-usd`, `--max-turns`. `status` shows the
next run, the watcher and the last result, `show` prints the units,
`remove` deletes them; stopping the timer stops the watcher too. A failed
drive sends the Operator a Slack DM. `limit [N]` shows or sets how many
drives may run at once on this computer, across every team (default 3);
while every slot is in use, the check skips quietly and the drive starts
at a later one. `usage [N]` shows how far the team's plan is used, or sets
the percentage (default 75) of its 5-hour or weekly limit at which drives
pause: no new one starts, running ones stop after their step, and work
goes on by itself after the reset. That line counts for every team that
sets none of its own: `tigerharness journal usage --five-hour N --weekly
N` sets one team's line for each limit (either alone works), `none` drops
one, and with no option it shows both lines and where each comes from.
Only a person sets a line: a drive is refused.

**When the Operator says "spread it over the week" or "let the other team
go first"**, run `tigerharness journal usage --daily 10` in the folder of the
team that should step back, which is this one for both (ask how many percent
if they gave no number). The team that goes first gets no share. This team's
work then pauses at 10% of the weekly limit on the first day of the plan's
week, 20% on the second and so on, never past its weekly line. The plan's
whole use counts, other teams and the Operator's own chats included, so the
team with the share waits when others had a big day and has the room when they
are quiet. Nobody gets a message about that pause. `--daily none` ends it.

A drive refuses while the session would not run on the subscription. For
Claude, `claude auth status` must show the claude.ai login, and no API key,
profile, `CLAUDE_CODE_USE_*` provider switch or Console key may override
it from the environment or a settings file. An unattended run is only
worth paying for on the subscription.

## `tigerharness remote-control` (alias: `rc`)

`install` runs `claude remote-control` for the team root as a systemd
user service, so the claude.ai and mobile apps can open sessions in this
folder. `show` prints the unit; `remove` deletes it. It needs the normal
claude.ai login.

## Opening and closing workers

A team with the worker server (`tigerharness worker`, the project's
`docs/remote-control.md`) has its tasks worked by chats in the folder
`<Team>-worker`. The main session, the chat the Operator talks to, opens
and closes them as the work needs, without asking; the Operator hears one
line only when it matters to them. Drives, workers and helpers open and
close none.

**No worker server yet?** `tigerharness worker status` says so. Then tasks are
worked by the drive timer's sessions, which nobody sees. Offer workers, once,
to an Operator who uses the Claude app, wants to watch the work, or asks how
tasks get done: "You could watch the tasks being done, in chats on your phone.
Shall I set that up?" On their yes, run `tigerharness worker install` in the
team's folder (never from a drive or a worker), do what it says, and open one
as below. (Not in the app's list? `claude` must have been run once in the team's
folder, its trust question answered with yes, under their claude.ai login.) Keep the drive timer: with no worker open it starts the tasks, and
it stops a worker that hangs. The way back is `tigerharness worker remove`.

**Look first**, when tasks were queued or finished, the board watch says no
worker is open, or you have not looked for a day: `tigerharness worker
status`, in the team's folder. It gives the limit, each worker chat's id, its
size in tokens, the task it works or since when it waits, and its last line
says how many to open. The limit is `tigerharness journal parallel`: never
more workers open than it says, and it is the Operator's to change, never
yours unless they say so. The code holds to it too: past it a worker gets no
task.

**Open** one when work waits and fewer are open than the limit, if you have
the Claude app's session tools: `list_environments`,
find the one environment whose name holds `<Team>-worker` (none, or two: say
so and open nothing), then `create_session` there with the first message
`work` and the title `<Team> worker <N>`. It works when, within a minute,
it says `Waiting for work.` or takes a task. If it says `Stopped: ...` or
nothing, tell the Operator what it said and open no other.

**Swap** one that has grown big. A worker chat forgets nothing, and reads all
of it again each time it wakes, which is every 90 minutes even with no work.
It begins at about 41 thousand tokens, and costs more every day it stays open.
Past 100 thousand, when it waits with no task, `worker status` says "close
this one, open a fresh one". Do both, one right after the other, so that the
team is not left without. First find the environment, as **Open** says: if
you cannot, leave the chat, which shortens itself before 200 thousand. Then
look once more (it may have taken a task), close it as below, and at once
open as many as the last line said. One that works a task stays, however big:
look again when the task is done.

**Close** one when little work is left or when it is stuck, but keep one open:
a young one that waits costs almost nothing, and with none open the drive
timer starts drives instead. Close with `archive_session`: only one that
`worker status`, run just before, shows with no task, and none the Operator is
writing in. Its id there and in the app's list are the same after the first
`_` (`cse_...`, `session_...`). A stuck one that holds a task is not yours to
close: tell the Operator.

**Restart the server** (an update asks for it) with `tigerharness worker
restart`, in the team's folder, never by a bare `systemctl`: it
refuses while a worker is in the middle of a task. It closes every worker
chat; then look, and open them again.

## `tigerharness ask`

    tigerharness ask codex review-prompt.md
    git diff main | tigerharness ask codex -

Sends one prompt to `codex exec` or `claude -p` in `--cwd` (default: here;
name the folder under review, since a team's own holds `configs/.env`)
and prints the answer on stdout and the cost on stderr. Read-only unless
`--write`; claude gets file tools only, inside `--cwd` (no shell, web or
account tools), so put the diff in its prompt; codex runs without the
ChatGPT account's apps or a web tool, so put any page it should check into
the prompt. Exit 3 means it refused because that CLI would bill the API
(`OPENAI_API_KEY` or `CODEX_API_KEY` for codex). The journal's
`OPERATING.md` says when a task needs an independent reviewer.

## A persona and its memory

A persona is its agent file, `.claude/agents/<Name>.md`: who it is and
how it works. Its memory is its notebook, `.claude/agent-memory/<Name>/`,
committed with the team: `MEMORY.md` is the index, and the note files it
links hold the details. A persona running as a subagent loads its
notebook itself (`memory: project`). The main session runs as the
team's `default_persona`; in Claude Code it loads that persona's notebook
through `autoMemoryDirectory`, which `init` sets in the machine-local
`.claude/settings.local.json`.

A persona's model is the `model:` line of its agent file, not the
roster. `init` writes `model: inherit`: the usual model, that of the
session that calls the persona, of the worker or of the drive timer. Set
an alias (`sonnet`, `opus`, `haiku`) or a full model id there to pin one,
as a helper and for the persona's own tasks on the board. The main session
runs on whatever `/model` picks. `tigerharness vendor team` lists the
vendor and the model of each persona.

Save what a future session needs and cannot get from the repo: the
Operator's preferences and decisions, with the reason, and lessons that
cost something. When you work as another persona, save into that
persona's notebook. A team moving from tiger-memory runs
`tigerharness memory export` once and curates the result.

## `tigerharness notify`

Sends Slack messages from a session; the `slack-notify` skill says when to
DM the Operator (only what waits for them) and when to use the team's log
channel (the rest):

    tigerharness notify text "Docs task done." --log   # the log channel
    tigerharness notify text 'Which old pages may go?' --kind question --task <id>   # a DM
    tigerharness notify file --file report.pdf --comment "Q2 numbers" --log

`--thread <ts>` replies in a thread. Tokens, and the log channel
(`SLACK_NOTIFY_CHANNEL`), come from `configs/.env`.

## The team file structure

Yours to edit (source of truth):

- `AGENTS.md` — the session bootstrap every vendor loads; `CLAUDE.md`
  imports it for Claude Code.
- `configs/personas.yaml` — the roster, `default_persona`, and the
  team's default vendor (a persona row may override it).
- `configs/repos.yaml` — where the team root and the project repo live.
- `configs/.env` — Slack tokens and team settings (gitignored).
- `.claude/agents/<Name>.md` — each persona's agent file: written once
  by `init`, then yours.
- `.claude/agent-memory/<Name>/` — each persona's notebook.
- `charter/README.md`, `knowledge/` — the team's manual and references.
- `skills/` — the team's own skills.

Kept by the tooling:

- `.claude/settings.json` — created once; after that `init --refresh`
  only adds the guard's, the stop check's and the board watch's entries,
  and switches their old commands to `python3 -I`.
- `.claude/settings.local.json` — this machine's settings (gitignored);
  `init` adds `autoMemoryDirectory` there.
- `.claude/skills/<name>/SKILL.md` — the bundled skills. `.agents/skills`
  links to the same folder so Codex finds them.
- `.claude/hooks/hard-limits.py` — the guard that blocks force-pushes,
  pushes to `main`, blanket `git add` and the like.
- `.claude/hooks/board-watch.py` — the board watch: every session in the
  team folder (terminal, VS Code or phone) wakes when a task finishes,
  and tells the Operator: it reads none of the task's files, since
  drives wrote them. It also wakes one when the team's Slack
  notices fail three times in a row, and once more when they get through
  again: tell the Operator in the session, since Slack cannot.
- `.claude/hooks/stop-check.py` — tells a session at work that the
  Operator asked to stop its task or that the task's brief has a new part
  (`journal tell`), or a drive that the team's plan is nearly used up
  or the team's work hours are over.
- `journal/` — created on first `journal new`, with `OPERATING.md`.

## Recruiting a new persona

1. From the teams root: `tigerharness init --team <Team> --persona
   <NewName> --dir .`. The name is one word (letters, digits, `-`, `_`).
   It creates `.claude/agents/<NewName>.md` (a template) and the roster
   row in `configs/personas.yaml`.
2. Write the agent file's body: identity, role, boundaries. Edit the
   persona's `description` there too, in the agent file's front matter:
   Claude Code picks a subagent by it, and `init` copied it from the
   roster once and never rewrites it, so a change to the roster's
   `description` reaches nothing. Keep its "Use only when the Operator
   or a task names ..." opening unless the persona should be picked
   unasked.
3. Edit the roster row: aliases, and `vendor:` only if the recruit
   should differ from the team default. To give it a model of its own,
   set `model:` in its agent file (`inherit` runs it on the caller's).
4. The notebook starts empty; the persona fills it as it works.
