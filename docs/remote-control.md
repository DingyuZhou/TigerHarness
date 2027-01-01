# Remote Control: open sessions in a team from your phone

Claude Code's [Remote Control](https://code.claude.com/docs/en/remote-control)
serves a folder on this machine to the Claude app on your phone and to
claude.ai/code. tigerharness runs one always-on server per team as a systemd
user unit, so you can open a session in the team root from anywhere
([ADR 0014](adr/0014-slim-harness-for-a-strong-model.md)).

## Install, check, remove

```bash
tigerharness remote-control install --team-dir <team-root>   # idempotent
tigerharness remote-control show    --team-dir <team-root>   # print the unit, change nothing
tigerharness remote-control remove  --team-dir <team-root>
systemctl --user status claude-rc-<team>
journalctl --user -u claude-rc-<team>
```

`tigerharness init` installs the unit for every new team; `--no-remote-control`
skips it. `tigerharness dismiss` removes it with the team.

**Before the first start, two things are needed:**

- Run `claude` once in the team root and accept the "trust this folder"
  prompt. Until then the server exits with "Workspace not trusted" and the
  unit keeps retrying, backing off to once a minute. Once you accept, it
  comes up on its own.
- Be signed in with the normal claude.ai login (`claude auth login`). API
  keys and `CLAUDE_CODE_OAUTH_TOKEN` cannot start Remote Control.

For the server to start at boot without logging in, run
`sudo loginctl enable-linger $USER` once.

## What the unit does

| Setting | Why |
|---|---|
| `--spawn=same-dir` | Every session works in the live team root. `worktree` would split `journal/` and memory across copies. |
| `--no-create-session-in-dir` | Otherwise each restart adds an empty session to the app's list. |
| `--remote-control-session-name-prefix <team>` | Sessions are listed as `<team>-...`, not `<hostname>-...`. |
| `Restart=always`, back-off 10 s to 1 min | The server exits after about 10 minutes offline by design; this brings it back. systemd resets the back-off only on a manual start, so the ceiling is kept low. |
| `Environment="PATH=..."` | A user unit gets only `/usr/bin:/bin`, which would hide `claude`, `git`, `uv` from sessions. The PATH is captured at install time, minus `/nix/store` and virtualenv entries. The folder holding the team's `tigerharness` comes last (`<team>/.venv/bin`, else `<team>/../.venv/bin`, else the one on PATH unless it is a throwaway one: the Nix store, a temp dir or `/tmp`, a tool cache, or a git worktree), so skills can run `tigerharness journal ...` from a phone session while `python3` stays the system one. |
| `~/.local/bin/claude` (not resolved) | The native installer moves this link on update, so the unit follows new versions. |
| `Environment=TIGERHARNESS_RC_UNIT=<unit>` | Every phone session inherits it. A command run from a phone session knows it lives inside the unit: `install` writes the change but defers the restart (it would end the session), and `remove`/`dismiss` refuse. Run those from a terminal. |
| `MemoryMax=75%`, `MemorySwapMax=0`, `TasksMax=512`, `OOMPolicy=continue` | A runaway in a phone session stays inside this unit: see [Memory and process limits](#memory-and-process-limits). |
| First line `# tigerharness-render: <sha256>` | Marks the file as tigerharness wrote it. An edit makes it not match, and `init --refresh` then leaves the unit alone. |

A reinstall keeps the installed unit's PATH, so running `install` from a
different shell is not a change and does not restart the server. The one
exception: a unit written before the `tigerharness` folder was added gains
it on its next `install`. That line is the only change, and the server
restarts once to pick it up (deferred when run from a phone session).

The unit belongs to a team by content: its `WorkingDirectory=` is the team
root (the last assignment, absolute paths only). Two teams with the same
folder name in different roots would want the same unit name; `install`
refuses that (`--force` repoints it). It also refuses when another unit
already serves the team, since two servers on one folder would compete.

## Memory and process limits

The phone sessions run inside the server's unit, and so does everything
they start: helpers, test runs, probes, background commands. So the unit
has a memory and a process limit, as each [drive](drive-timer.md#limits-a-runaway-stays-in-its-own-unit)
has: a runaway (a test that reads `/dev/zero`, a fork bomb) is stopped
inside the unit and touches nothing else on the computer. Without them, a
runaway in a phone session could fill the computer's memory, and when a
computer runs out the kernel stops other programs too (on 2026-12-15 it
stopped the Operator's other programs, and one process it stopped in each
Remote Control unit ended every phone session on it).

| Limit | What it means |
|---|---|
| `MemoryMax=75%` | Three quarters of the computer's memory (11.7 GiB on 16 GB), for all the team's phone sessions together, as much as one drive may use. |
| `MemorySwapMax=0` | No swap: swap counts too, or a runaway fills the swap first. |
| `TasksMax=512` | Processes and threads of all the phone sessions together. |
| `OOMPolicy=continue` | A process stopped for memory ends alone; the other phone sessions go on. systemd's default, `stop`, ends every phone session of the team at the first one. |

There is no `OOMScoreAdjust=` line: the user manager's default stays (200
with systemd 262), under the drives' 500, so when the computer as a whole
runs out, a drive's processes go first.

**Why these numbers.** Phone sessions do the same work as drives (reviews,
test suites, probes), so they get as much memory as one drive. Here the
server and its sessions peaked at 737 MB and 49 tasks over a week.

**When a limit is reached.**

- *Memory:* the kernel stops the biggest process in the unit, usually the
  runaway itself, and only that one: the session that ran it sees its
  command killed, and every other session goes on. Not always the
  runaway: when the runaway is many small processes, the biggest may be a
  `claude` session (measured: ten small processes, each smaller than a
  session, took a session first, then three of their own). If the kernel
  stops the server itself, systemd starts it again, which ends every phone
  session of the team. The log (`journalctl --user -u claude-rc-<team>`)
  says "The kernel OOM killer killed some processes in this unit."
- *Processes:* nothing is stopped. No new process can start in any phone
  session of the team, and the server cannot start a new session. The unit
  has no time limit, so a fork bomb left running in the background holds
  it there until somebody ends it. End it from a terminal (a phone
  session of that team cannot start a command).
  `systemctl --user status claude-rc-<team>` lists the unit's processes;
  take the pid of one of the runaway's (not a `claude`). Claude Code
  starts each command in a session of its own, so killing that session
  ends all of the runaway and nothing else; the check keeps it off the
  server's own session, which holds every phone session:

  ```bash
  sid=$(ps -o sid= -p <pid> | tr -d ' ')
  [ "$sid" != "$(systemctl --user show -p MainPID --value claude-rc-<team>)" ] && pkill -KILL -s "$sid"
  ```

  Measured: a fork bomb at the process limit, its jobs in four process
  groups, went at once (64 tasks to 2), and the other session lived on.
  Run it again if `status` still lists some of it. Or restart the
  server, which ends every phone session of the team: `systemctl --user
  restart claude-rc-<team>`.

**What they cover.** Everything the server starts: phone sessions, their
helpers (they run inside `claude`), commands, test runs and whatever those
start, even a process that detaches itself. **What they do not cover:** a
process started with `systemd-run --user` or `systemctl --user start` runs
in a unit of its own; so do your terminal sessions and every other team's
units. And the limits guard against accidents, not against a session that
sets out to get past them: a session runs as you, so it can raise them.

**Changing them.** Use a drop-in: `init --refresh` and `install` rewrite
only the unit's own file, never a drop-in, so the change stays. On systemd
256 or later:

```bash
systemctl --user edit --drop-in=limits.conf --stdin claude-rc-<team>.service <<'EOF'
[Service]
MemoryMax=60%
EOF
systemctl --user show claude-rc-<team> -p MemoryMax,MemorySwapMax,TasksMax,OOMPolicy
```

(`systemctl --user edit claude-rc-<team>.service` opens an editor on any
version.) `show` gives bytes. A change takes effect at once, on the
running server too: the kernel stops processes of a server already over a
new, lower memory limit until it fits, phone sessions or the server
itself, which ends them all. `infinity` turns a limit off.
`OOMScoreAdjust=` reaches the server only at its next start, and `show`
reports the value written, not the one in force: a value below the user
manager's own (100 here) does not apply. After the next start, read the
value in force with
`cat /proc/$(systemctl --user show -p MainPID --value claude-rc-<team>)/oom_score_adj`.
`remote-control remove` leaves a drop-in you made; delete its folder
(`~/.config/systemd/user/claude-rc-<team>.service.d/`) yourself.

**On an installed team** nobody has to do anything: `init --refresh`, which
the develop flow runs after each landing, writes the limits into the
team's unit and runs `systemctl --user daemon-reload`, and nothing else.
The reload puts the limits on the running server at once, without a
restart, so no phone session ends. It writes the unit only when all of
these hold, and otherwise writes nothing and says why in a line starting
"left claude-rc-<team>.service unchanged" (it still ends well; a later
refresh tries again; a reload that fails puts the old file back too):

- the unit serves this team folder and has the name tigerharness gives it
  (a copy of the team folder never touches the real team's unit);
- it is as tigerharness wrote it: its render stamp matches, or, from
  before the stamp, it is exactly what tigerharness 0.7 wrote, with its
  own `PATH` and `claude`, which the new render keeps;
- the server uses at most half of each new limit: memory and swap
  together (with no swap allowed, what comes back from swap counts as
  memory), and tasks. Any later reload, from anywhere, puts a written
  limit on the server, and one over it loses processes, phone sessions
  among them.

A team with no Remote Control unit gets none. `remote-control install`
writes the new unit too, but restarts the server when the unit changed,
which ends every phone session (deferred when run from one).

**Taking a bad limit back.** An undo of the tigerharness update takes back
only the team's files, and an older tigerharness never rewrites this unit.
So add a drop-in that puts the old settings back, which applies at once, with
no restart. An empty value returns a limit to systemd's default (no memory
limit, the user manager's process limit: 19165 here); `OOMPolicy=` needs
its old value written out, since an empty one leaves `continue` in force
(both measured, systemd 262):

```bash
systemctl --user edit --drop-in=limits.conf --stdin claude-rc-<team>.service <<'EOF'
[Service]
MemoryMax=
MemorySwapMax=
TasksMax=
OOMPolicy=stop
EOF
systemctl --user show claude-rc-<team> -p MemoryMax,MemorySwapMax,TasksMax,OOMPolicy
```

## The worker server

`tigerharness worker install --team-dir <team>` installs a second server for
the team, `claude-worker-<team>.service`, beside this one. It serves its own
folder, `<team>/.worker/<Team>-worker`, where each chat you open works the
journal's tasks one after another, as a drive does: it does
not ask you before each action (its server is started with
`bypassPermissions`), and the guard is a seat belt
([security.md](security.md)). `init` never installs it.

**Which worker is whose.** The Claude app lists a server by the last name of
its folder, so a team's worker server shows as `<Team>-worker`
(`Shohoku-worker`, `Sai-worker`). To open a worker, pick that name in the
app, under Code, start a chat there and send `work`, or tell your main chat
"open a worker" (the `tigerharness-basics` skill says how); each chat is one
more worker. You need not do either: your main session, the chat you talk
to, opens a worker when work waits and closes one when little is left, never
more of them than `tigerharness journal parallel` says (1 unless you set
it), and never one that works a task. `tigerharness worker status` shows it
and you the same: the limit, each worker chat's id, how big it has grown, the
task it works or since when it waits, and how many more to open. A chat that
waits and has grown past 100 thousand tokens (a fresh one has about 41) is
named as one to close for a fresh one, since it reads all of that each time it
wakes; your main session does that by itself too. In a team with a
teammate on another AI tool (`vendor:` in `configs/personas.yaml`), workers
take only the other teammates' tasks, and leave a free place for an older task
of that teammate when the drive timer is about to start it; `worker status`
names that task. As it starts, the chat gives Claude Code the title `<Team> worker`
(else its title is its first message); a name you give it later stays.

### From drives to workers

**Drives** are the sessions the [drive timer](drive-timer.md) starts by itself,
one per task, where you do not see them. **Workers** are chats in the Claude
app that take the same tasks from the same list, each with a fresh start too.

- *What changes:* you can watch the work on your phone. While a worker is open,
  the timer starts no task itself.
- *What stays:* the list, the usage lines, the work hours, `journal parallel`,
  and that nobody is asked before each step. **Keep the drive timer**, if you have it: with no
  worker open it starts the tasks as before, and it stops a worker that hangs.
- *Better with drives only:* you do not use the app, or want no chats there.

1. `tigerharness worker install`, in the team's folder, from a terminal or a
   chat you opened. Before the first time, run `claude` once in the team's
   folder and say yes to its trust question, and be signed in with your
   claude.ai account (`claude auth login`): without them the server does not
   stay up, and the app does not show it.
2. In the Claude app, under Code, pick `<Team>-worker`, start a chat and send
   `work`; or tell your main chat "open a worker".
3. `tigerharness worker status`, to check: it shows that chat, and the task it
   works or that it waits. The chat itself says `Waiting for work.` or starts a
   task within a minute.

**Back to drives:** close the worker chats in the app when they work no task,
and the timer goes on alone. `tigerharness worker remove` takes the server away.

### How the worker server works

A server installed before 2026-12-25 serves `<team>/.worker` itself, shows
as `.worker` whatever its team, and goes on so until you run `worker
install` again, from a terminal or a chat outside the worker server. That
moves it, and restarts it, which closes its open chats: so while a worker is
in the middle of a task, `install` changes nothing and says so. The next
start takes the files it had in `.worker` out.

Before every start, `tigerharness worker prepare` checks that the unit
still starts what `install` wrote (an edit or a `systemctl --user edit`
drop-in that changes its `ExecStart` keeps it down), that `.worker` holds
only the files it writes in the worker's folder there (Claude Code loads
settings, skills and servers from a session's folder and those above it
into every worker), that the hard-limits guard is in force, and
that the tools a worker would be offered are the reviewed ones; then it
writes the server's settings to
`~/.config/tigerharness/workers/<team>/settings.json`. Anything wrong keeps
the server down and sends you one Slack message, and again once a day
while it lasts; it tries again every minute. It also checks that this
Claude Code's `remote-control --help` still names every flag the server is
started with. The server itself is `tigerharness worker serve`, which
enters the worker's folder (never through a link) and becomes `claude
remote-control` there: the very binary `prepare` looked at, so after a
Claude Code update it exits and the next start looks again.
`tigerharness worker restart --team-dir <team>` restarts the server, which
closes its open chats: while a worker is in the middle of a task it changes
nothing and says so (a bare `systemctl --user restart` does not look, and
cuts the task off). It does not restart either when it cannot tell, as while
a chat is open and a task's `status.json` cannot be read. Like `remove`, it
runs from a terminal or a chat you opened. `tigerharness worker show` prints the unit; `worker remove` and `dismiss`
remove it, from a terminal or a chat you opened (never from a drive or a
worker).

A worker counts as work that runs by itself, as a drive does: every chat
in the worker server has `TIGERHARNESS_WORKER_UNIT` set, so the usage line
pauses it, the board watch stays out of it, and it sets no usage line,
marks no task important, answers for nobody and removes no unit. In a
worker `CLAUDE_PROJECT_DIR` is its own folder, so the hard-limits guard, the
stop check and the agent check get the team root as `--team-dir <team>` on
their commands in the server's settings, never from a variable. There the
guard refuses what it would otherwise ask you (nobody can tap yes for a
worker), any edit into `.worker` (a persona's notebook through the worker
folder's `.claude/agent-memory` is the team's own, and passes) and of a file
with a second name, and a helper's command in the background; every Agent
call must say `run_in_background: false` (the server starts without
`CLAUDE_CODE_FORK_SUBAGENT` and `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS`, and
its settings turn both off: the first would send every helper to the
background whatever the call says, the second starts teammates that run on
their own), and no agent file may give `background` any value but `false`:
in its front matter the word `background` may stand only as the line
`background: false` (not in a description either; the body may say it),
since a check that reads no YAML cannot tell the key from the word. No
session edits
`~/.config/tigerharness/workers/`.

A worker chat waits with `tigerharness worker wait`, run in the background
by the bundled `worker` skill: a script that looks at the journal every
minute and spends no tokens, ending when a task is due for a worker (and
the team works fewer tasks than `journal parallel` allows, workers and
drives together: at that limit the wait goes on) or
after 90 minutes (the chat then writes one line, "Waiting for work.", and
starts it again). A wait that finds a task at once still ends no sooner than
20 seconds after its start, so that its news reaches the chat as a turn of
its own. A chat that ends its turn with no task and no wait running would
sleep for good: a `Stop` hook tells it so, once a turn, and one that sleeps
all the same (two looks of the drive timer's check, at least ten minutes
apart) counts as closed and is named once in the team's log channel, with
what to do. A wait also ends early, with the words of its 90 minutes, when
tigerharness itself was updated under it (the next wait loads the new code)
or when three of its looks in a row broke; the second is said in the log
channel, once a day. And whatever keeps it so: a task that is due for ten
minutes beside an open worker with nothing to do is named once in the log
channel. The hook is in the server's settings, so a server started before
an update that brought it has it after its next restart. Each task goes to a fresh helper, so it starts with a
fresh context. The wait finds its chat from its own processes, never from a
variable, and refuses to run anywhere else. The first wait of a chat names
every tool the chat can use; when one is not on the reviewed list, is one
a worker is denied, or comes from an MCP server, that chat is refused for
good: it takes no task, and says which tool it was, to close the chat and
whom to tell. Which tools a chat is offered depends on where it was opened
too: one opened from the web app is offered claude.ai's artifact tools,
which the settings deny. A server reads its settings at its start, so a
tool added to that deny works after `tigerharness worker restart --team-dir
<team>`, which closes its open chats. That refusal
is kept in the account's own state folder (found from the account, not
from `$HOME`); while the folder cannot be read, no wait hands out a task.
A task whose refused `worker take` says to skip it is left out of the
chat's later waits (`--skip`), so it costs no turn a minute.

When a task is due, the chat runs `tigerharness worker take <id>`, which
claims it for that chat through `journal claim` (a worker chat holds one
task at a time: there `journal claim` itself refuses a second one, and any
past the team's limit, so two that take at the same moment cannot pass
it), and
hands it to one fresh `worker-task` helper with a drive's prompt, on the model
of the task's teammate when their file names one
([which model](native-personas.md#which-model-a-persona-uses)). `take`
hands out nothing while Claude Code has been updated under the server (one
Slack message a day says to restart it: `tigerharness worker restart
--team-dir <team>`), while a file in `.worker` that Claude Code loads
differs from what `prepare` wrote there, or is one it did not write (a
`.claude` folder, a `CLAUDE*.md` or a `.mcp.json` in any subfolder too; it
keeps a copy of each beside the settings, so an edit of the team lessons is
no tampering), and to a chat
that was open while such a file was changed. The helper's answer never
reaches the waiting chat: a hook gives it fixed words instead, so no
task's text reaches the next task. In auto mode, which a phone chat runs in,
Claude Code also sends the helper's report as a message of its own: there the
[web check](drive-timer.md) puts fixed words in its place, and the agent
check lets the waiting chat start no helper but `worker-task`, since another
one's report would come through (ask a worker chat for a review or a web
page, and it queues a task). Two things still reach it: when auto mode's own
reviewer objects to a hand-back, one sentence it wrote, above the fixed
words; and the answer of a skill that runs as a helper of its own, such as
Claude Code's `code-review`, which the worker's loop never calls. Then `tigerharness worker done <id>`:
a task the helper released means wait again; one it left claimed goes back
once to a fresh helper, never under a stop, the usage pause, past the
four hours below or while `take` would hand out nothing, and else `done`
releases it with a note to resume from `progress.md`.

A worker chat can stay open for days, and it drops nothing it ever read: each
time it wakes, it reads all of it again. So Claude Code compacts it (puts a
summary in place of its older part) when it nears 200,000 tokens, where its
own default is about 400,000. The worker's settings set that with
`CLAUDE_CODE_AUTO_COMPACT_WINDOW`, which goes before a size you saved with
`/autocompact` or set for your own sessions, and which holds for the chat's
helpers too. A switch in your shell's or systemd's environment that turns
compaction off does not reach a worker; `DISABLE_COMPACT` in the `env` of your
own `~/.claude/settings.json` may. After a compaction a hook tells the chat what the journal and
this computer say: the task it holds, or whether its wait runs. So no task is
forgotten, and none is worked twice. The size is in the server's settings: a
server started before an update that brought it has it after `tigerharness
worker restart --team-dir <team>`. Long before that, `worker status` says
when a chat with no task is big enough to close for a fresh one.

Claude Code gives every helper the rules, persona
files and skills the chat loaded at its start, so a helper's start text
names what changed since (the team's `AGENTS.md` and team lessons, a
skill, its own persona file) to read first. The stop check asks a worker's
helper to stop its task, as it asks a drive, once the task was taken more
than four hours ago; the waiting chat hears, then and at a stop or the
usage pause, to hand the task back with `worker done`.

All of a team's workers share one unit, so nothing ends the whole unit as
a drive's end does: each stop ends one chat's processes. `worker take` and
`worker done` first end what a task left behind: every command still
running below their own chat (but their own command line: the shells it
runs in, and the rest of its pipe), and of the processes that detached
themselves from it (`setsid`, a double fork), those that started before
every task other workers hold now was taken (when `take` took it, or when
the chat that holds it started), since none of those tasks could have
started them; a claim no worker chat holds protects nothing (nor one made
from another pid namespace or user, whose holder cannot be checked from
here). While a task entry cannot be read, they end no detached one. A
process is ended only while it runs in the worker unit, by a pidfd (a pid
reused since it was listed is never signalled), stopped before it is
killed so it starts nothing new. `tigerharness worker end <id>` ends the
chat that holds a task, as the journal's claim names it (it must be one of
the server's chats, never the server itself), and everything below it; the
task then reads as crashed, and the next worker resumes it. It never runs
inside a worker, and `journal stop --now` and `abort --now` use it for a
task a worker holds. After each of its runs, the [drive
timer](drive-timer.md)'s check ends the detached leftovers the same way
(all of them when no task is held), and ends a chat four and a half hours
after it claimed its task (the earlier of when `take` took it and when the
check first saw that claim), by the computer's boot clock, kept in
`~/.local/state/tigerharness/workers/<team>/` (no lease, claim or claim
count a chat writes moves it: a count starts again only when `worker take`
takes the task anew, or after a release the check saw): the hard stop that
a drive's four-hour cap was. It takes the task's lock and
reads the claim again first; half an hour past due, it no longer waits for
the lock. While a task entry cannot be read it ends no leftover, and tells
you so once a day. Both run only in the drive timer's check: a team with
workers and no drive timer has neither. Nothing here ends a runaway that
keeps replacing itself (a fork bomb): each of its processes is younger
than every task held, and one forked after the listing lives on. End it
as a phone session's, under [Memory and process
limits](#memory-and-process-limits), with `claude-worker-<team>` for the
unit: a known gap, left until one happens in a worker.

## Limits worth knowing

These come from Claude Code and cannot be changed:

- After a restart, expect to start new sessions; the old transcripts stay on
  this machine. A server brings its sessions back only within about 4 hours
  of stopping, and Claude Code's documentation says one started with
  `--no-create-session-in-dir`, as this one is, archives them when it is
  stopped.
- Push notifications come only from inside a Remote Control session. Work
  that runs unattended (the [drive timer](drive-timer.md)) still reaches you
  through Slack `notify`.
- While a session is connected, its transcript is also stored on Anthropic's
  servers. The machine opens no inbound ports and only connects out over
  HTTPS.
- Your claude.ai account is what guards access, so turn on two-factor
  login.
