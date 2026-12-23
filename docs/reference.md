# Reference: commands, install options, settings

## At a glance

- **What:** what each command does, the ways to install, the extras, and
  every setting read from the environment or `configs/.env`.
- **Setting up a team?** The [README](../README.md) walks through it;
  [new-team-setup.md](new-team-setup.md) has each step in full.

## Commands

| Command / package | What it does |
|---|---|
| `tigerharness init` | Scaffolds a team folder and its personas: agent files, the charter, the bundled skills, and three hooks: the hard-limits guard, the board watch (a session wakes when a task on the board finishes) and the stop check (a session hears when its task should stop). `init --refresh` brings an existing team current without overwriting edits. See [new-team-setup.md](new-team-setup.md). |
| `tigerharness journal` (`tigerharness.journal`) | The file-based task queue. A task is a folder with a brief, a `status.json` and a progress log; any agent session can claim one, work it and release it. A claim records the session's process, so a crashed session's task is picked up as soon as the process is gone, and a per-task lock keeps two sessions from both winning. Fourteen verbs; see [journal.md](journal.md). |
| `tigerharness drive-timer` | Works the queue unattended: a systemd user timer and a watcher per team. Every few minutes, and as soon as a task lands, they run `journal due`, a read-only check that costs a file walk; for each task due, up to the team's `journal parallel` setting (default 1), it starts one `claude -p` session running the `drive-journal` skill. Off by default, and it refuses to drive when a session would bill the API. See [drive-timer.md](drive-timer.md). |
| `tigerharness units` | Lists every timer, watcher and service that works in a team's folder, the team's own included: when each runs next, how its last run ended, how often it failed this week. Read-only. See [drive-timer.md](drive-timer.md#every-timer-of-a-team). |
| `tigerharness remote-control` | An always-on Claude Code Remote Control server per team (a systemd user unit), so you can open sessions in the team folder from the Claude app. See [remote-control.md](remote-control.md). |
| `tigerharness notify` (`tigerharness.slack_bridge`) | Sends a Slack DM, channel message or file with the team's bot token, using only the standard library. Send-only. See [notify.md](notify.md). |
| `tigerharness ask` | Sends one prompt to `codex exec` (or `claude -p`) and prints the answer: an independent review from another vendor in one command. Read-only by default, and Claude gets file tools only, inside `--cwd` (no shell, web or account tools); refuses when the CLI would bill the API. See [ask.md](ask.md). |
| `tigerharness memory export` | Copies a 0.6.x team's tiger-memory stores into the personas' notebooks, once. See [native-personas.md](native-personas.md). |
| `tigerharness helper` | A second computer's side of [ADR 0015](adr/0015-several-computers-through-github.md): it takes work orders from GitHub issues and answers each with a pull request. `setup`, run in a clone of the project from an install that is not editable (`uv tool install`), writes the trust file into the project's folder once the person at the computer says yes in a terminal (`~/.config/tigerharness/projects/<owner>/<repo>/helper.json`, in lower case: the project, the helper's name, the account numbers whose orders count, words that must never leave, the helper's own account number, its fork of the project, which must exist on GitHub, and the branch its pull requests go to, `--base`, by default the one it had, else GitHub's default branch, and whether this computer login is the helper's alone), turns on Claude Code's sandbox for the clone in its `.claude/settings.local.json` ([rule 9](adr/0015-several-computers-through-github.md#rules-each-with-a-test-that-fails-without-it)), names the project and the program's full path in the clone's git config (`tigerharness.project`, `tigerharness.program`), from which every command run in the clone finds that folder (`where` prints it), adds `/.claude/settings.local.json`, `/.claude/worktrees/`, `/.uv-cache/` and `/.worktrees/` to the clone's exclude file, and writes the pre-push hook; it refuses a clone whose `upstream` remote names another project, a project whose checked-out commit tracks `.claude/settings.local.json` (every command does, in the clone and in the worktree it runs in), a project this user leads, and a second helper of the project on this user unless `--replace`, which is refused too while an order of the one it replaces is in progress, read with that helper's account (every lease not finished counts when its account cannot be read) ([ADR 0018](adr/0018-several-projects-and-a-team-that-helps.md)); a trust file from before, in `~/.config/tigerharness/` itself, moves into the project's folder when setup runs for its project, only while no wait, take, watcher, order in progress or saved copy of the notebook uses it (`--move-anyway` moves an order in progress along), with `working` left in its place as a plain file, or aside into `forgotten/` with `--forget-old` when it is another project's; setup also makes the helper's notebook (ADR 0017): `--notebook FOLDER`, by default `~/.local/share/tigerharness/notebooks/<owner>/<repo>/`, kept as `notebook` in the trust file and as `autoMemoryDirectory` in the clone's `.claude/settings.local.json`, where Claude Code then keeps the clone's auto memory (the project's first notebook, made by setup in a clone that named none, gets the notes from Claude Code's own place for the clone; any other time setup copies none, and lists them while the clone does not name the notebook yet); `notebook before <issue>` saves a copy of the notebook in `working/notebook/` right before an order's sub-agent runs, and `notebook after [<issue>]` puts it back, keeping each change in `working/notebook-<issue>.changed/` (exit 2 when it had changed); a copy is held by the session and process that saved it, and only the Operator uses `notebook after --holder-gone SESSION` or `notebook after --set-aside` (a copy that cannot be read, moved whole into `working/notebook-unread/`); `wait` refuses while the clone's settings do not name the trust file's notebook, and first puts back a copy no other live session holds, ending with exit 2 when the notebook had changed, and with exit 1 while a copy stays (another live session holds it, or it cannot be read) or the notebook is a link or not a folder, since `before` would refuse any order taken; `wait` asks GitHub every ten minutes without spending tokens and ends with exit code 2 when an order is open, the most urgent first (the issue's label `P0` to `P3`; none is `P2`), and refuses to start unless setup was told that this computer login is the helper's alone; `schedule` shows or sets how often (`--every MINUTES`) and in which hours of this computer's local time (`--hours "fri,sat 22:00-24:00"`, once per window; `--any-time` to clear), and `wait` asks GitHub nothing outside them; `take`, `return` and `check` answer an order (`take` reads the issue again after its mark and hands over the order the mark took; a newer order that came just after the mark is marked in turn), and `take` continues an order this helper took when the session that took it is gone (a note per order in `working/`, in the project's folder), after which the old session's `check` refuses (exit 1); a project works one order at a time: `take` refuses another while one is in progress on this computer, and `wait` goes on waiting then, after ending once with exit 4 to say so; `take` also starts `watch <issue>`, a process of its own that answers the lead's "still there?" pings in the order's issue every five minutes, only when the work moved since it saw the ping (a file in a worktree on the order's branch, wherever git or Claude Code made it, or the session's record in Claude Code's files), and ends with the order, with a ready pull request the helper opened from the order's branch (open, no draft), when the issue has more comments than a helper reads, after a day with nothing moved, or on `watch <issue> --stop` (its log: `working/watch-<issue>.log`); `check` starts one when this computer holds the order's lease and none runs, a new start takes back a stop the watcher has not seen yet, and `wait` stops those of its own session; `take`, `return` and `wait` keep the helper's line in the roll call (`here v2`; ADR 0016, proposed in pull request #123) when there is one: `wait` looks for the roll call once a UTC day, so one opened later in the day gets this helper's line the next day, or at its next `take` or `return`; `pr` opens the helper's pull request to the trust file's base branch (or `--base BRANCH`) from its fork's `helper/...` branch, or updates its title and body, and `comment` posts a comment, each only after the same check as `scan`; `scan` looks for tokens and private words in files and in what a branch adds, this project's and those of every other project set up on this user (a hit names neither the word nor the other project), and `hook` writes a git pre-push hook that runs it on every push, or takes one another tool keeps (in the clone, or in a `core.hooksPath` that the clone's own config sets, by a full path) when it is executable, starts with `#!/bin/sh`, `#!/usr/bin/env sh` or no `#!` line, and its first commands are one of three forms that run the scan so that a push the scan refuses stops (`<scan> || exit 1`, `exec <scan>`, or `refs=$(cat)` and then `printf '%s\n' "$refs" | <scan> || exit 1`; a folder that the user's or system's config names for every repository is refused); in a clone set up so, `wait` and `check` refuse while the hook git would run, here or in any worktree of the clone, is not this program's scan, or the clone's git config names another program; setup checks the hook the same way after it writes it; the scan refuses a push to anywhere but the helper's fork, of a ref not named `refs/heads/helper/...`, or of commits that add or move a submodule (git would push the submodule's own commits along, unread). Of a branch it reads only the commits that neither the fork nor the project holds, as `git ls-remote` lists them (their branches and tags that the clone lacks are fetched first, with no branch moved; when that fails it says so and counts what they hold as new), reading the history the commits hold (no replace refs, grafts or commit-graph); it refuses a push that would send an object outside that history, with or without the clone's bitmaps, or a commit with another tree than its own, as the clone's grafts, commit-graph or bitmaps, or a `GIT_` setting on the push's command line, could make `git push` do, and a branch pushed with anything but a commit. A session that means to can write git's own files in more ways than the hook reads, as it can skip the hook: the helper's own login is the wall (ADR 0015 rule 5). The hook needs git 2.31 or later. Exit codes: 0 done, 1 refused (or the order does not stand), 2 an order or news for the session, 3 GitHub's answer unknown, 4 another order of the project is in progress, 5 (`check`) the hook or the program is not this one's, here or in a worktree of the clone, or git cannot read a worktree. Needs the GitHub CLI's sign-in; runs on a Mac too. The loop is the repository's `helper-loop` skill (`.claude/skills/`). |
| `tigerharness helpers` | The lead's side of [ADR 0015](adr/0015-several-computers-through-github.md). It signs in to GitHub only with the token in `~/.config/tigerharness/lead-gh/token`, a file and a folder of this user's that no one else may open, apart from the Operator's own sign-in (the hard-limits guard refuses a session's Bash line that names `lead-gh`, with blanks or line ends, quotes (`$'...'` too), backslashes or backticks between its letters too, in any case, and an edit of a path in that folder or of one whose links it cannot follow; a Monitor line and a Read, Grep or Glob of one too in every drive and in a team whose settings entry names those tools, as a new team's does; a command on a folder above it, or one that builds the name, gets past it), and never with one from the environment, and refuses one that is not fine-grained; rule 4 of the ADR says how the Operator makes it, for the project's repository only (Issues read and write, Pull requests and Metadata read-only; like every fine-grained token, it can also read all public repositories). When the lead cannot sign in (no token, or one expired), the check in the drive timer's report says so in Slack once a day (when its record cannot be written, nothing is said and a warning is logged); `check` run by hand prints it. When its record (`.helpers/state.json` in the team's journal) cannot be read, or holds a field not as the check writes it, or its `.helpers` folder or lock is a link, `check` stops there, and the check in the drive timer's report says so in Slack once a day, naming that file (when last told is kept beside the lead's list, one file per team: `~/.config/tigerharness/helpers-record-told-<hash>`; a link or a pipe there is written over; when it is a folder, or cannot be read or written, nothing is said and a warning is logged). `add <name> --account <login>` puts a helper in the lead's list (`~/.config/tigerharness/helpers.json`: the one team whose journal works with helpers, set by the first `add` with `--journal-dir`, each helper's account number and login, and `--private-word`s that must never leave), after showing the account it looked up. Every team's report on the computer reads that list, so it is read only as a plain file, never through a link, and refused when far longer than any list `add` writes; a list refused, a link that names nothing too, stops the helpers check in every team's report with only a warning in its log, so keep it a plain file, not a link a dotfiles tool makes. `send <task> --to <name> --order <file>` posts a work order for that helper, in a new issue (`--title`) or under one (`--issue`): the text comes from the file, written for the public: neither it nor the title may be one of the task's files whole, or hold eight words in a row from one (`task.md`, `progress.md`, `questions.md`, its worklog and artifacts, and the Operator's words about it in `journal/operator/`), however they are wrapped (a name joined by `_` is one word), and the refusal names the line and the file; it is checked for tokens, for the private words, and for the home folder, the team's folder and the user name (as a word, unless a common one such as `ubuntu` or `root`), which are kept out though no list names them; and it must read as one order; a task whose folder holds a file named `PRIVATE` is refused, and so is one that moves to another tray while its files are read; it goes out only once the task is paused on the board. `check` follows what was sent: a ready pull request that a known helper opened from a repository of its own (its author and its head's owner both that helper's account number) becomes a review task once, an order given back puts its task back on the board, and an order not taken in an hour, taken and silent for four hours, or ended with its task still paused, is one Slack message; so is an order whose issue has not been readable for a day, and the message says so when its comment list, or another list the lead reads for it, is longer than the lead reads; closing the issue of such an order ends the order, and its pull request is not made a review task while the order stands. The drive timer's report runs `check` after each of its checks, for that team only, once its own lines are out: within a time limit of its own (`CHECK_S` in `helpers/lead.py`), starting no new action without time to finish it; the next check goes on with the orders looked at least recently. `check` also sorts issues from outside the team (neither the lead's account nor a helper's), one at a time and only those opened after its first check: it makes a sorting task on the board, which runs `sort <issue>` (a model with no tools at all reads the issue and fills a form of five lines: `ASK`, `KIND`, `SIZE`, `VERDICT` take, close or operator, `WHY`, where `ASK` and `WHY` hold no backtick, `$`, double quote or backslash; an answer that does not fit, or would leak, becomes operator; `sort` shows the session only the verdict, kind and size; for take and operator it tells the Operator in Slack; run again, it keeps its form and tells them once) and, for close, `close <issue>` (thanks its author once, says why in a fixed line for the issue's kind, and closes it as not planned; only an issue sorted close; one closed already counts as done; an issue deleted, moved or hidden by GitHub ends the task, and one that comes back is sorted again with what it was told kept). An issue the lead sent an order under is never sorted. At most 5 sorting tasks are made in 24 hours, and at most 2 for issues from one account; the rest wait, and the Operator hears so in Slack once a day. Each check lists the open issues changed since a time that moves on (to the issue still to sort changed least recently, or past the issues read that need no sorting, or to a day ago; when all were read, never past an issue gone in the last 30 days), and sorts the one changed least recently that the counts let through; a list longer than the 900 issues and pull requests a check reads is told to the Operator once a day. The sorter needs the Claude subscription, like `ask`. |
| `tigerharness dismiss` | Tears down a team or a persona. A team goes with every systemd user unit that works in its folder. See [new-team-setup.md](new-team-setup.md#8-add-or-dismiss-a-persona). |
| `tigerharness.agent_sdk` | A typed Python API over the `claude -p` and `codex exec` CLIs. See [agent_sdk.md](agent_sdk.md). |

## Bundled skills

`tigerharness init` installs four skills into a team's `.claude/skills/`,
worded for every vendor; Codex reads the same files through the
`.agents/skills` symlink:

- `drive-journal`: claim one task, work it until it is done, blocked or
  needs the Operator, release it;
- `journal-new`: turn a request into a queued task;
- `slack-notify`: message the Operator, or the team's log channel;
- `tigerharness-basics`: how to operate the team itself (the CLI, the
  file layout, adding a persona).

`tigerharness init --refresh` updates a skill only while it still matches
a version tigerharness shipped, so a skill you edited is left alone and
listed. A retired skill (`journal-autodrive`, `workflow-append-steps`,
`sweep-memory`) is deleted the same way: only while unedited.

## Install options

**One command for the whole computer** (what the README uses). Sessions and
skills call `tigerharness` by name, and this puts it on your PATH:

```bash
uv tool install 'tigerharness[all]'    # or: pipx install 'tigerharness[all]'
```

**One install per teams folder**, when two folders need different versions.
`tigerharness` then exists only in that folder's `.venv`: run it as
`uv run tigerharness ...` from the folder or any team in it.

```bash
mkdir -p ~/teams && cd ~/teams
uv init --bare --python '>=3.11'
uv add 'tigerharness[all]'
```

**Into a virtual environment you already use:** `pip install
'tigerharness[all]'`.

The quotes matter in zsh, which treats `[` as a glob character.

| Extra | Pulls in | Needed for |
|---|---|---|
| *(none)* | nothing | the commands themselves |
| `[all]` | `pyyaml` | reading `configs/personas.yaml`: the roster's aliases and vendors, `init --refresh`'s agent files, and `memory export`. In practice, always take it |
| `[slack]` | nothing | kept so older install commands still work; `notify` needs no extra |

## Requirements

- Linux, and Python 3.11+ for tigerharness itself. Remote Control and the
  drive timer are systemd user units; the journal identifies a session's
  process through `/proc`.
- The [Claude Code CLI](https://code.claude.com/docs) (`claude`), signed in
  with the claude.ai login.
- `python3` on the PATH for a team's hooks. Without it the hard-limits
  guard cannot run, and lets every call through.
- For `ask codex`: the [Codex CLI](https://github.com/openai/codex)
  (`codex`), signed in with `codex login`.

## Settings

Paths come from the team folder and these variables, never from hardcoded
locations. "Where" says which file a variable belongs in: the team's
**`configs/.env`** (read by `notify` and the drive timer's status feed into
their own dict, never exported to the process) or the **environment** of the
command or session.

| Variable | Where | Default | Description |
|---|---|---|---|
| `SLACK_BOT_TOKEN` | `configs/.env` | (none) | Bot token `notify` posts with |
| `SLACK_ALLOWED_USER_IDS` | `configs/.env` | (none) | Comma-separated Slack user ids; the first is `notify`'s DM target. `ALLOWED_SLACK_USER_IDS`, its old name, still works |
| `SLACK_CEO_USER_ID` | `configs/.env` | (none) | Overrides that DM target |
| `SLACK_NOTIFY_CHANNEL` | `configs/.env` | (none) | The id of the team's log channel: the drive timer's [status feed](drive-timer.md#the-status-feed) and `notify --log`; without it there is no feed, and `--log` sends a DM |
| `SSL_CERT_FILE` | `configs/.env` | `certifi`'s bundle if it is installed, else Python's own | The file of CA certificates that Slack's certificate is checked against, for a computer where sending fails without one; see [notify.md](notify.md#configure) |
| `TIGERHARNESS_SLACK_ENV` | environment | `./configs/.env`, then `./.env` | The `.env` file `notify` reads; a failed send is counted in the journal of the team that holds it ([notify.md](notify.md#when-nothing-arrives)) |
| `TIGERHARNESS_JOURNAL_DIR` | environment | the team folder's `journal/` when run from a team folder, else `$XDG_STATE_HOME/tigerharness-journal` (which `journal new` refuses, exit 2) | Overrides the journal root |
| `TIGERHARNESS_LOG_LEVEL` | environment | `WARNING` (`notify`: `INFO`) | Log level for every tigerharness CLI. Set to a level, it also shows the log as a unit's journal has it: each line with its level and logger, and a warning the command also prints in its own words |
| `TIGERHARNESS_BOARD_WATCH` | environment | on | `0` turns the [board watch](journal.md#board-watch-a-session-follows-up-when-a-task-finishes) off, and with it the alert for Slack notices that keep failing |
| `TIGERHARNESS_PERSONAS_CONFIG` | `.claude/settings.json` of a 0.6.x team | (none) | Read by nothing: 0.6.x `init` wrote it, and `init --refresh` names it for you to delete |

A team's own settings: the roster is `configs/personas.yaml`, the project
folders are `configs/repos.yaml`
([new-team-setup.md](new-team-setup.md#3-make-the-team-specific)), and how
many tasks it works at once is `tigerharness journal parallel`.

## Known limitations

- **`notify --channel` needs the bot in that channel.** Invite it first
  (`/invite @BotName`); otherwise Slack returns `channel_not_found` and
  `notify` exits 1. DMs need no invite.
- **Remote Control limits come from Claude Code.** See
  [remote-control.md](remote-control.md#limits-worth-knowing).
- **A team scaffolded by an older tigerharness** lacks newer shipped
  files until you run `tigerharness init --refresh` in it, the
  hard-limits guard's current rules too. A refresh widens the matcher of
  the guard's entry in `.claude/settings.json` to Monitor, Read, Grep and
  Glob, which the guard keeps away from the lead's token, when the
  entry's matcher and command are the ones init wrote, its hook is a
  `command` one, and it holds no other hook and no key init does not
  write. Entries of the guard changed by hand stay as they are: when
  together they leave one of those tools out, the refresh names it and
  prints an entry that runs only the guard, to add beside them (every
  drive runs the guard before them already).
- **The guard refuses any command line that names `lead-gh`**, a
  harmless one too (a search, a commit message given with `-m`, `lead -
  gh` with blanks between). Search
  with the Grep tool, and give a commit message in a file (`git commit
  -F`).
- **A helper's project set up later on the same login** is closed to the
  Edit and Write tools of the clones set up before it only in part (its
  trust file, lead's list and move marker), until `tigerharness helper
  setup` runs in each of them again.
- **The guard refuses a path it cannot follow**: a Read, Grep, Glob or
  edit of a path through a loop or a long chain of links, of too many
  names or past the system's length limit, or with a name it may not
  look at (in a folder only its owner may open), since it may lead to
  the lead's token. Such a path mostly fails anyway; write the real path
  instead.
