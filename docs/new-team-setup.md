# New team setup

## At a glance

- **What:** the steps that take a new team from nothing to working, each
  ending with a check that fails when the step did not take. `init` writes
  files and stops; Slack, Remote Control, the drive timer and the queue
  are separate steps, and each fails quietly when skipped.
- **Who:** a persona (or you) runs the commands; the Operator supplies the
  goal, the Slack token, the claude.ai login, and the decision to let a
  timer drive the journal.
- **On a Mac, or a new Ubuntu machine?** One command there does steps 1, 2 and
  5, and the project's part of 3: [a team's
  computer](add-a-computer.md#a-teams-computer).
- **First time?** The [README](../README.md) is the short version, written
  so an AI can guide you through it.
- **On a ChatGPT plan, with no Claude account?** Follow [A team on
  ChatGPT](codex-team.md); this page is for Claude.
- **Coming from 0.6 or 0.7?** Use [upgrading.md](upgrading.md).

## 1. Install

You need Python 3.12+, [`uv`](https://docs.astral.sh/uv/), and the
[Claude Code CLI](https://docs.claude.com/en/docs/claude-code) (`claude`),
signed in with the normal claude.ai login (`claude auth login`): Remote
Control needs that login, and the drive timer refuses to run on anything
that bills the API. A team that will ask Codex for second opinions also
needs the [Codex CLI](https://github.com/openai/codex) (`codex login`).

Install into the **teams root**, the folder your team folders will sit in:

```bash
mkdir -p <teams-root> && cd <teams-root>
uv init --bare --no-workspace --python '>=3.12'
uv add 'tigerharness[all]>=0.9'
```

Take `[all]`: its one package, PyYAML, reads the roster
(`configs/personas.yaml`). Without it aliases do not resolve, every
persona falls back to the `claude` vendor, and `init --refresh` cannot
read the roster. There are [other install styles](reference.md#install-options);
with the README's, one command for the whole computer, drop the `uv run`
from every command below.

**Check:** `uv run tigerharness --help` lists `init`, `dismiss`,
`journal`, `remote-control`, `drive-timer`, `ask`, `notify` and
`memory export`. No `drive-timer`: you have a release before 0.7.

## 2. Create the team with `init`

From the teams root:

```bash
uv run tigerharness init --team <Team> --persona <Name> \
    --goal "<one sentence: why this team exists>"
```

For a new team `init` asks whether to write the Slack `.env` template,
the default model vendor (`claude` or `chatgpt`), the goal, the persona's
traits, whether to run a Remote Control server (default yes) and whether
to install the drive timer (default no). Flags answer up front:

| Flag | Effect |
|---|---|
| `--team`, `--persona` | the names |
| `--team-dir DIR` | the team folder (default `<--dir>/<team>`) |
| `--dir DIR` | where to look for existing teams (default `.`) |
| `--goal`, `--traits` | the charter's Mission sentence; traits recorded in the agent file for the persona to expand |
| `--project FOLDER` | the folder the team works on, for `configs/repos.yaml` and the charter (step 3) |
| `--vendor` | a new team's `default_vendor`, `claude` or [`chatgpt`](codex-team.md) (there is no model setting: see the agent file below) |
| `--no-trust` | with `--vendor chatgpt`: leave your own Codex settings alone ([more](codex-team.md#the-files-codex-reads)) |
| `--no-slack` | skip `configs/.env` |
| `--remote-control` / `--no-remote-control` | install the Remote Control server, or skip it (step 5) |
| `--drive-timer` / `--no-drive-timer` | install the drive timer, or skip it (step 6) |
| `--yes` | defaults: Slack template, vendor `claude`, Remote Control on, drive timer off |

**Run `--team` from the teams root.** The team folder is `<dir>/<Team>`,
so the same command run inside `<Team>/` makes `<Team>/<Team>/`, a second
team with its own roster. A bare `tigerharness init` offers a picker of
the teams it finds instead; run it from the teams root or a team folder.

**Names.** A persona name is one word of letters, digits, `-` and `_`: it
names the agent file and the notebook folder. A team name may have single
spaces between words. `init` calls no model; it warns, and carries on,
when the vendor's CLI is not on `PATH`.

### What `init` creates

```
<Team>/
├── AGENTS.md                  # session bootstrap: which persona you are, where the manual is
├── CLAUDE.md                  # imports AGENTS.md for Claude Code
├── .gitignore                 # secrets and machine-local state
├── .claude/
│   ├── settings.json          # the hard-limits, board-watch and stop-check hooks
│   ├── settings.local.json    # autoMemoryDirectory (machine-local, gitignored)
│   ├── hooks/hard-limits.py   # the hard-limits guard
│   ├── hooks/board-watch.py   # the board watch
│   ├── hooks/stop-check.py    # the stop check
│   ├── agents/<Name>.md       # the persona: its agent file
│   ├── agent-memory/<Name>/   # its notebook (appears with the first note)
│   └── skills/                # drive-journal, journal-new, report-bug, slack-notify, tigerharness-basics, worker
├── .agents/skills -> ../.claude/skills   # the same skills, for Codex
├── configs/
│   ├── personas.yaml          # roster, default_persona, default_vendor
│   ├── repos.yaml             # team_root and the project the team works on
│   └── .env                   # Slack bot token for notify (unless --no-slack; gitignored)
├── charter/README.md          # mission, scope, write zones, conventions
├── knowledge/
│   ├── README.md              # the team's reference notes
│   └── team-lessons.md        # shared lessons, one line each; every session loads them
└── skills/README.md           # team-made skills go here
```

- **The agent file** is the persona: its body is the prompt, and
  `memory: project` loads its notebook when it runs as a subagent. `init`
  writes it once and never rewrites it. Each persona but the default one
  is described as "Use only when the Operator or a task names <Name>", so
  Claude Code does not hand it work on its own. Its `model: inherit` runs
  it, as a subagent, on the calling session's model; that line is where
  to pin a model, not the roster
  ([which model a persona uses](native-personas.md#which-model-a-persona-uses)).
- **The notebook** `.claude/agent-memory/<Name>/` is Claude Code's agent
  memory, committed with the team. Its `MEMORY.md` index loads at session
  start, and the persona writes notes as it works
  ([native-personas.md](native-personas.md)).
- **`autoMemoryDirectory`** points the main session's memory at the
  default persona's notebook. The default persona runs as the main
  session, not as an agent (an agent's body would replace Claude Code's
  own system prompt), and this is how its notebook loads there. The path
  is absolute, so the file is machine-local; `init --refresh` sets it on a
  new clone.
- **The hard-limits guard** runs before every Bash and file-edit call in
  the team folder: your sessions, phone sessions and timer drives. It
  denies force-pushes, pushes to `main` or `master`, tags pushed in bulk
  (`--tags`, `--follow-tags`, two tags at once: push one tag by name),
  remote deletes (`--delete`, `--prune`, `:branch`), blanket `git add`,
  `git commit -a`, `--amend`, `--no-verify` and `sudo`. A push must run
  in one of the team's own repositories (the team folder, each path in
  `configs/repos.yaml`, their worktrees) and go to a remote that
  repository already has, by name: not to a URL or a path, and not with
  settings on its own command line that move it or change how it
  connects (`-c remote.<name>.url=`, `url.<base>.insteadOf`,
  `http.proxy`, `--git-dir`, `GIT_DIR`, `HTTPS_PROXY`, ...). A push is
  judged in every folder a `cd` before it on the line may have left the
  shell in; where the guard cannot tell (`cd -`, a `$` in the path, a
  `cd` in a loop, `eval`), name the repository with `git -C <absolute
  path> push`. It asks before
  `git remote add` or `set-url`, a `git config` write of where pushes go,
  and an edit in a `.git` folder, and before a
  file edit outside the write zones (the team folder, each path in
  `configs/repos.yaml`, Claude Code's memory under `~/.claude/`, temp
  folders). With nobody there to answer, as in a timer drive, asking means
  no. It denies a command line that names `lead-gh`, and a Read, Grep,
  Glob or edit of a path in `~/.config/tigerharness/lead-gh`, where the
  lead keeps its GitHub token, or of one whose links it cannot follow,
  which may lead there
  ([ADR 0015](adr/0015-several-computers-through-github.md), rule 4); for
  that it also runs before Monitor (whose command it reads as a Bash
  line), Read, Grep and Glob. A command on a folder above the token
  (`grep -r ~/.config`), or one that builds its name, gets past it. It
  runs on the system
  `python3` and lets a call through when it cannot run, so a broken guard
  never locks a session. It is a seat belt
  against mistakes, not a wall: a git alias, a script or another
  language gets past it. Each hook runs as `python3 -I`, so a `.py` file
  put next to it cannot run in place of a module it imports. A timer drive
  does not start while the guard is not in force (its file changed or
  missing, its `settings.json` entry removed or changed, `disableAllHooks`
  on): the Operator gets a note saying what is wrong and how to put it
  back. A timer drive also gets the guard on its own command line, from
  the installed package, so a broken settings file cannot switch it off
  for a drive ([drive-timer.md](drive-timer.md#the-guard-check)).
- **The board watch** starts with every session you open in the team
  folder, in the terminal, VS Code or on the phone. When a task on the
  board finishes (done, blocked or needing your answer), the session
  wakes and tells you, reading none of the task's files itself; a task
  that finished while no session was open is reported by the next one. It also says when the team's
  Slack notices keep failing, and when they work again. It costs no
  tokens while it waits and skips timer drives. See
  [journal.md](journal.md#board-watch-a-session-follows-up-when-a-task-finishes).
- **The stop check** runs after every tool call in the team folder. It
  says nothing until you ask for its session's task to stop
  (`tigerharness journal stop <id>`) or, in a timer drive, the Claude plan
  is nearly used up; then it tells the session to wrap up. See [journal.md](journal.md#stopping-a-task).
  It also tells the session, once, when you gave its task
  [more words](journal.md#more-words-for-a-task) (`journal tell`).

`init` never overwrites a file; into an existing `settings.local.json` it
merges the one key. It does not create `journal/` (the first `journal new`
does), fill in tokens, or install the drive timer unasked.

**Check,** from the team folder: `ls -a configs/` lists `personas.yaml`,
`repos.yaml` and `.env` (`-a`, because `.env` is a dotfile), and
`cat .claude/settings.local.json` shows `autoMemoryDirectory` ending in
`.claude/agent-memory/<Name>`.

## 3. Make the team specific

A machine can check these files were touched, not that they are good:

- **`charter/README.md`** starts with four `TODO`s; `--goal` fills one, and
  `--project` two. Every session reads the charter first.
- **`configs/repos.yaml`** names the project the team works on. `init
  --project FOLDER` writes it. Without the flag, `init` fills `project:`
  when it finds a tigerharness checkout nearby, and otherwise leaves it
  commented out. Set it: the guard treats each path in this file as a write
  zone, so until then every edit in the project asks.
- **The agent file.** Describe the role and its boundaries, with the
  reason for each rule; a model follows a reason better than a capitalised
  "never". Keep it near 4 KB, since all of it loads with the persona.

**Check:** `grep -c TODO charter/README.md` prints 0 (4 untouched, 3 with
only `--goal`, 1 with `--project` too), and `grep -n '^project:' configs/repos.yaml` prints a path.

## 4. Slack notify (optional)

Slack is send-only: personas, timer drives and outside services send DMs,
channel messages and files with `tigerharness notify`; nothing listens for
replies. Skip this step if the team will not message anyone.

1. At [api.slack.com/apps](https://api.slack.com/apps), create an app with
   a bot user and the scopes `chat:write`, `im:write` and `files:write`,
   install it, and copy the bot token (`xoxb-`). No Socket Mode, no
   app-level token.
2. In `configs/.env` (make it from
   [`examples/env.example`](../examples/env.example) if you passed
   `--no-slack`) set `SLACK_BOT_TOKEN`, and `SLACK_ALLOWED_USER_IDS`
   (notify DMs the first id).
3. To watch drives from a channel (step 6), set `SLACK_NOTIFY_CHANNEL` to
   its id and invite the bot to it. Without it, the drives post nothing
   there.

Notify reads the first of `$TIGERHARNESS_SLACK_ENV`, `./configs/.env` and
`./.env`, so run it from the team folder. `init` creates `configs/.env`
readable by you only (mode 600).

**Check:** `uv run tigerharness notify text "setup check"; echo "exit=$?"`.
The DM arrives and `exit=0`. `exit=2`: no token or user id found (usually
another `.env`, or none, or one that still has the template's example
values). `exit=1`: Slack refused, and the log line says
why. A channel needs the bot invited first. A bad `SSL_CERT_FILE` only
logs a warning and falls back, so read the log too
([notify.md](notify.md)).

## 5. Remote Control: the team on your phone

One always-on Claude Code Remote Control server per team, a systemd user
unit (Linux) running in the team folder, lets the Operator open sessions
there from the Claude app or claude.ai/code. `init` installs it for a new
team unless you said no; later:

```bash
uv run tigerharness remote-control install --team-dir <team-folder>
```

Before it can start, run `claude` once in the team folder and accept the
"trust this folder" prompt (until then the unit keeps retrying), and be
signed in with the claude.ai login (an API key or
`CLAUDE_CODE_OAUTH_TOKEN` cannot start it). To keep it running while you
are logged out, run `sudo loginctl enable-linger $USER` once.

Phone sessions run with the folder's own settings; that is why the hard
limits live in `.claude/settings.json` and the hook, not in a prompt. Your
claude.ai account guards access, so turn on two-factor login.

**Check:** `systemctl --user status claude-rc-<team>` (the folder name,
lower-cased, `-` for a space) shows `active (running)`, and the app lists the team's
sessions as `<team>-...` ([remote-control.md](remote-control.md)).

## 6. The drive timer (opt-in)

The drive timer works the journal while nobody is at the keyboard. A
watcher on `journal/active/` (a systemd path unit) runs `tigerharness
journal due` as soon as a task lands there, and a systemd user timer runs
it every ten minutes by default, for resumes and crashed runs; `due` is a
read-only check that costs a file walk. For each task due it starts one
`claude -p` session in the team folder that runs the `drive-journal` skill
on that task ([drive-timer.md](drive-timer.md#the-watcher)): one at a time,
unless you raise the team's setting with `tigerharness journal parallel N`.

It is off by default, and `--yes` leaves it off: it spends subscription
quota unattended and runs `claude` with `bypassPermissions`. Turning it on
is a decision:

```bash
uv run tigerharness drive-timer install --team-dir <team-folder>
```

Drives are uncapped unless you pass `--max-budget-usd` or `--max-turns`;
`--interval` and `--model` are the other common options
([drive-timer.md](drive-timer.md#install-check-remove)). It needs the same
folder trust, login and lingering as Remote Control.

**The billing guard.** Unattended drives are safe only while `claude -p`
bills the subscription. When there is work but `claude auth status` does
not show the claude.ai login, or an API key, profile or cloud-provider
switch would override it, or that cannot be checked, `journal due` exits
255: the unit fails and DMs the Operator. `journal claim` checks again
inside the unit ([drive-timer.md](drive-timer.md#billing-guard)).

**The usage line.** When the Claude plan's 5-hour or weekly limit is 75%
used, drives pause, and go on by themselves after the reset. If Claude
Code cannot say how far the plan is used, drives do not pause: one Slack
line says so (in the log channel, else as a DM), and
`uv run tigerharness drive-timer status` says why.
`uv run tigerharness journal usage --five-hour N --weekly N`, in the team
root, sets this team's own lines (either alone works too);
`uv run tigerharness drive-timer usage N` changes the line for every team
that sets none ([drive-timer.md](drive-timer.md#the-usage-line)).
`uv run tigerharness journal hours 22:00-07:00`, in the team root, lets this
team's unattended work run only then
([drive-timer.md](drive-timer.md#work-hours)).

**The status feed.** With `SLACK_NOTIFY_CHANNEL` set (step 4), each drive
gets a thread in that channel: its start, an update every ten minutes, how
it ended ([drive-timer.md](drive-timer.md#the-status-feed)). The team's
routine news goes there too, instead of to the Operator's DM.

Pause with `systemctl --user stop claude-drive-<team>.timer` (`start`
resumes); remove with `tigerharness drive-timer remove`.

**Check,** from the team folder: `uv run tigerharness drive-timer status
--team-dir .` prints `settings:`, `timer:`, `watcher:` and `last check:`
lines, with `timer:` `active` and a `next` time, and `watcher:` `active
(waiting, ...)` (without a timer: `no drive timer
serves ...`, exit 1). `uv run tigerharness journal due; echo $?` prints 0
when work is due, 10 when nothing is, every drive slot on the computer is
in use or the Claude plan is nearly used up (the only quiet skip), 255 when a person is needed; on an empty
queue, 10.

## 7. Put work in the queue

Each task is a folder in the team's `journal/`. Run journal commands from
the team folder: elsewhere the journal resolves to a per-user folder that
nothing drives, and `journal new` refuses (exit 2) rather than write there.

```bash
uv run tigerharness journal new --persona <Name> --prd brief.md
uv run tigerharness journal list
```

`--persona` defaults to `default_persona`. `--max-sessions` (default 5)
caps how many drives may claim a task before it waits for a person.
To work a task yourself, open Claude Code in the team folder (or a phone
session) and use the `drive-journal` skill; the timer, if installed, finds
it on its next run. The lifecycle is in [journal.md](journal.md).

**Check:** `journal list` shows the task `pending`, and `journal due` now
exits 0 (or 10 or 255 with the reason: no drive slot free, the plan nearly
used up, a session here would bill the API).
An empty `list` after a successful `new` means they ran in different
folders.

## 8. Add or dismiss a persona

**Add** one from the teams root:

```bash
uv run tigerharness init --team <Team> --persona <Name2> --traits "<a few words>"
```

It writes `.claude/agents/<Name2>.md` and a roster entry. Add
`aliases: [...]` to the entry to let the Operator use a nickname. The
entry's commented `vendor:` line has that persona's tasks run on another
vendor's tool: set it, then run `init --refresh` yourself
([One teammate on Codex](teammate-on-codex.md)).
The persona's model is the `model:` line of its agent file (`inherit`:
the calling session's). To ask another vendor just one question, use
`tigerharness ask codex` ([ask.md](ask.md)).

**Change the default persona** in `configs/personas.yaml`, then point
`autoMemoryDirectory` in `.claude/settings.local.json` at its notebook by
hand: `init --refresh` leaves a value that names another folder alone,
and says so. In the two agent files' `description:`, take the "Use only
when the Operator or a task names ..." opening off the new default and put
it on the old one.

**Dismiss** a persona or the whole team, from the teams root:

```bash
uv run tigerharness dismiss --dry-run   # print the plan, change nothing
uv run tigerharness dismiss             # pick, preview, confirm twice, remove
```

It always asks twice: a backup acknowledgement, then the name typed out
(`<Team>`, or `<Team>/<Name>` for a persona). A persona goes with its agent file, notebooks and roster entry. Dismiss
refuses a team's last persona (dismiss the team) and its
`default_persona` (pick a new default first). A team goes with every systemd
user unit that works in its folder: Remote Control, the drive timer, and any
timer the team made itself. They are matched by the folder they run in, never
by name (`tigerharness units` [lists them](drive-timer.md#every-timer-of-a-team)
first, if you like). Delete the Slack app yourself.

## 9. Keep the team current: `init --refresh`

Run it after every tigerharness upgrade, and on each new clone (to set the
machine-local `autoMemoryDirectory`):

```bash
uv run tigerharness init --refresh --team-dir <team-folder>
```

Upgrading from 0.6.x? Finish the
[before-you-upgrade checklist](upgrading.md#at-a-glance) before
you install 0.9; this refresh is that page's step 5.

It brings shipped files current and keeps your edits:

- bundled skills: missing ones installed, unedited ones refreshed, edited
  ones listed; a retired skill deleted only while unedited;
- `.gitignore`: missing lines appended, nothing removed;
- `journal/OPERATING.md`, changed `AGENTS.md` passages, the hard-limits
  guard, the board watch, the stop check: replaced only while they read
  exactly as shipped, else named; the `.agents/skills` link recreated. The
  guard's and the stop check's entries are added to `settings.json`, and
  the board watch's unless the team turned it off, the rest kept. A hook
  command exactly as an older `init` wrote it becomes its `python3 -I`
  form; one edited by hand is left, with a note (for the guard, the note
  prints the shipped entry: no drive starts until it is back);
- `knowledge/team-lessons.md`, the page of shared lessons, and the line of
  `AGENTS.md` that loads it: added while there is no file of that name, and
  never touched after that (to go without, leave the page empty rather than
  delete it). A page with something in it that `AGENTS.md` does not load is
  named in a note, with the line that would;
- `configs/.env`: made private (mode 600) when group or others can read
  it; a symlink is left, with a note;
- an agent file for each roster persona with only an old
  `personas/<Name>/prompt.md` (none when another file in
  `.claude/agents/` already looks like that persona's; see
  [native-personas.md](native-personas.md#agent-files-from-init)), and
  `autoMemoryDirectory` if absent;
- in a team with a teammate on another vendor, that vendor's files too, and
  back again once the `vendor:` line is gone
  ([what it writes](drive-timer.md#a-teammate-on-another-vendor));
- the drive timer's units, if the team has them, settings kept; a unit
  edited by hand is named instead. A failed re-render exits 1.

It prints a note for each leftover of a removed feature (the old Slack
bridge and its units, tiger-memory's stores, hooks, settings keys and
doctor units, autodrive, the unread `TIGERHARNESS_PERSONAS_CONFIG`) and
changes none of them: names only, never values. It never touches
`personas.yaml`, `.env`, the charter or existing agent files, and runs no
`systemctl` unless the team already has drive-timer units to re-render.

**Check:** a second run prints `Nothing to do -- bundled skills and
.gitignore are already up to date`, or names the one step left for you.

## 10. Is the team alive?

From the team folder; each can fail.

| # | Check | Command | Alive looks like |
|---|---|---|---|
| 1 | Team resolves | `grep -n default_persona configs/personas.yaml` | your default persona |
| 2 | Charter filled | `grep -c TODO charter/README.md` | `0` |
| 3 | Project set | `grep -n '^project:' configs/repos.yaml` | an uncommented path |
| 4 | Vendor CLI there | `command -v claude` (and `codex` for `chatgpt` personas) | a path |
| 5 | Notebook loads | `cat .claude/settings.local.json` | `autoMemoryDirectory` naming the default persona's notebook |
| 6 | Hooks registered | `grep -c -e hard-limits -e board-watch -e stop-check .claude/settings.json` | `3` |
| 7 | Notify sends | `uv run tigerharness notify text "alive"; echo $?` | the DM arrives, `0` |
| 8 | Phone reaches it | `systemctl --user status claude-rc-<team>` | `active (running)` |
| 9 | Timer drives it | `uv run tigerharness drive-timer status --team-dir .` | `timer:` `active` with a `next` time |
| 10 | Queue reachable | `uv run tigerharness journal list` | the tasks you queued |

Checks 9 and 10 fail silently: queued work with no timer and nobody
driving is never done. A stopped timer still prints a full `status`, so
read its `timer:` line.

See also: [README](../README.md) (the short version, for an AI to guide),
[reference.md](reference.md) (install options, settings),
[journal.md](journal.md), [drive-timer.md](drive-timer.md),
[remote-control.md](remote-control.md), [notify.md](notify.md),
[native-personas.md](native-personas.md).
