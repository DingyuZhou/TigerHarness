# Security: what TigerHarness trusts, what it guards, what it leaves to you

TigerHarness starts Claude Code sessions for you, some of them unattended.
This page says what those sessions can do, what TigerHarness puts in their
way, and what only you can put in their way. To report a vulnerability,
see [the last section](#reporting-a-vulnerability).

## At a glance

- **A session works as you.** It runs as your user, with your files, your
  SSH keys, your Claude and Codex logins and the team's Slack token. A timer
  drive runs `claude -p` with `bypassPermissions`: nobody approves its tool
  calls one by one, nor those of a
  [worker](remote-control.md#the-worker-server), the chat you send `work`.
- **The hard-limits guard is a seat belt, not a wall.** It stops the
  mistakes an agent is likely to make (a force-push, a push to `main`, a
  "backup" pushed to a stranger's server, an edit outside your folders). Where a file may be written it judges for the
  file-edit tools only: a plain shell command (`cp`, `sed -i`, `>`) can write
  wherever you can. A session that sets out to get past it can.
- **What holds against a session that turns against you is outside it:**
  the credentials you keep off the machine, and the settings on GitHub,
  PyPI and your other accounts. Those are yours to set.

## What TigerHarness trusts

- You, your user account, and the `claude` and `codex` programs you
  installed.
- The installed `tigerharness` package: every timer drive runs the guard
  from it.
- The team folder. Its always-loaded files (`AGENTS.md`, `CLAUDE.md`, the
  agent files, the notebooks, the skills, the journal's `OPERATING.md` and
  task briefs) steer every later session. Any session can write them, so
  whatever a misled session writes there, later sessions read as yours.

## What it does not trust

- **Text a session reads:** web pages, issues and pull requests, other
  people's repositories, tool output, files you were sent. Such text can
  carry instructions (prompt injection). Neither TigerHarness nor the model
  can always tell them from yours, and a session that follows them acts
  with your rights.
- **A folder you ask about.** `tigerharness ask` loads none of the
  folder's own Claude settings, hooks, MCP servers or `CLAUDE.md`, and
  Codex runs in its sandbox, read-only unless you pass `--write`, without
  the ChatGPT account's apps (GitHub writes, deploys) or a web tool;
  MCP servers in your own Codex config, or in a plugin, still load
  ([ask.md](ask.md)).
- **A `.env` file where you run `notify`.** The team's `configs/.env`
  comes first, so a dropped `.env` cannot take over the Slack token or
  where messages go ([notify.md](notify.md#configure)).
- **A Claude reviewer's reach.** `tigerharness ask claude` offers the
  session file tools only (read and search; edit too with `--write`), and
  only inside the folder asked about: no shell, no web, none of the
  account's tools, no file outside it, through a symbolic link either,
  and no command run by a prompt that starts with `/` ([ask.md](ask.md)).

## What it guards

| Guard | What it does | More |
|---|---|---|
| The hard-limits guard | Before each Bash and file-edit call (and Monitor's, in every timer drive and where the team's settings entry names it), in your sessions, phone sessions and timer drives: denies force-pushes, pushes to `main` or `master` (and a push whose branch the shell works out, from a `$`, a backtick, a wildcard or braces it expands: `"$(git branch --show-current)"` counts as the branch checked out wherever a shell may expand it), tags pushed in bulk, remote deletes, blanket `git add`, `git commit -a`, `--amend`, `--no-verify` and `sudo`; denies Claude Code's cloud review and cloud sessions started from the shell (`claude ultrareview`, `--cloud`, `--remote`, `--environment`, `--pool`, `--teleport`, a prompt whose line starts with `/ultrareview`, or `/code-review` or `/review` with `ultra` after it), for `claude` by any of its install names and behind a wrapper the guard does not know, as for git: they run in Anthropic's cloud on your account, bill it, and with `--post` post on GitHub as you, so you start one yourself (`/code-review ultra` in your own session); denies a push from outside the team's own repositories, to anything but a remote the repository already has (a URL, a path, a new name), or with settings or variables on its line that move it, widen what it sends (`push.default=matching`) or change how it connects (a proxy, TLS checks off); judges a push in every folder a `cd` before it may have left the shell in; reads the commands a line runs inside it (`$(...)`, a `case` in it too, backticks, `${...}`, `$((...))`, `<(...)`, `bash -c '...'`, `eval` and `trap` strings, a function defined on the line, a script fed to `bash` by a heredoc or a here-string, and the body of a heredoc whose `EOF` has no quotes), and, on a line that runs a positional parameter as a command (`"$@"`, `eval "$1"`, `c=$1; $c`), what it gives a function defined on it, `set` or a `bash -c` script (`run() { "$@"; }; run sudo id`), whichever helper gets it; reads a command name the shell works out (`$g push`, a backtick's output) as the plain values the line gives its variable (16 at most, split as bash splits them; none when a command on the line sets or empties the variable another way, or the line may set `IFS`, named with or without quotes (`I''FS`, `I$""FS`) or spelled with an expansion such as `declare -n r=I${x}FS`, and then a value, or a substitution where a name goes, counts wherever git or `sudo` is in it: `IFS=x; g=gitxpush; $g`), else as `git` and as nothing, and refuses one whose text or pieces, or a piece of a value it reads, may name git, `sudo` or a shell (`su${x}do`, `${S:-sudo}`, `x=; G=su${x}do; $G`, `{/usr/bin/sud,ech}o`, a brace group read to its own `}`, with a quoted brace or comma as text), and one with no word after it, or an alias, from a variable that `read`, `printf -v` or `mapfile` sets (`REPLY` and `MAPFILE` too) or from an array with git or `sudo` among its words, on a line that names git or `sudo` (`read G <<< 'git push ...'; $G`); reads what a wrapper in a variable runs (`T="timeout 5"; $T "$@"`) and an array's words with those after it (`cmd=(git push origin); "${cmd[@]}" main`); refuses a variable given more than 16 values where it reads what the variable holds (a command's name, a git word before the subcommand, a `for` list of 17 folders read by `git -C "$d"` too, or a line that feeds a shell); reads git's own words before its subcommand the same way, the values of `-c` and `-C` among them (`git $sub`, `git $(true) push`, `git -c $V`), and refuses a subcommand from a variable that `read` sets, on a line that names one it judges (`read O <<< 'push ...'; git $O`); refuses a line it cannot read (a quote or a `$(` left open, or a `<<`, `((` or `<(` with a line continuation inside), and a shell reading commands it cannot see (`... \| bash`, a file descriptor's path written on the line, such as `bash ../dev/fd/3`, or a `BASH_ENV`, `ENV` or `--rcfile` written as one, a heredoc a substitution prints into), when the line may hold git, `sudo` or `claude`; refuses a line it takes more than 10 seconds, or more memory than it has, to judge, a line holding a NUL byte or a character with no UTF-8 form, and `eval "$(starship init bash)"` and its kin (what a program's output runs cannot be read); asks before `git remote add` or `set-url`, a `git config` write of where pushes go, an edit in a `.git` folder and an edit outside the write zones (asking is a refusal in a timer drive and in a worker; a path holding a NUL or a character with no UTF-8 form counts as both, and one whose links it cannot follow is refused, as one that may lead to the lead's token; what of `configs/repos.yaml` cannot be read adds no zone and no team repository: the whole file when it is not a regular file, such as a FIFO or a link to `/dev/zero`, is over 64 KiB or holds over 64 entries, a line that is not UTF-8, a path whose links cannot be followed (a loop, more than 40 links or 1,024 names, a name the system cannot look at, such as one past 4,096 bytes once resolved); it may be a link to a regular file; a path in it, or a zone root under `~/.claude`, that holds the home folder, such as a link to `/`, is no zone, a team root that holds it, wherever it came from, gives no zone and no team repository; nor is a temp folder other than `/tmp` (`TMPDIR`, `TEMP` or `TMP`, which any session can set for later units) that holds it a zone). Denies any session an edit in `~/.config/tigerharness/workers/`, the worker servers' settings. In a drive or a worker it also denies an edit into a `.worker` folder (judged in every reading the tools may make of the path, as for the lead's token below: trimmed, with `~`, with `..` taken out before links are followed and after, in any case; each with its folders' links followed and its last name as written, and with every link followed) and of a file with a second name; in a worker, a helper's command in the background (`run_in_background`, or Monitor). A worker's settings give it the team root as `--team-dir`, never from a variable. Denies a command line (Bash's or Monitor's) that names `lead-gh`, with blanks or line ends, quotes (`$'...'` too), backslashes or backticks between its letters too, in any case, and a Read, Grep, Glob or edit of a path in `~/.config/tigerharness/lead-gh`, the lead's GitHub token (for Grep, of a folder that holds it too, and with no path, of the folder it runs in; a path whose links it cannot follow within its bounds (a loop, a long chain of links, a path of too many names or past the system's length limit, a name it may not look at), which may lead anywhere; on a Mac, a path in `/.vol`, which may be any file): it runs before Monitor, Read, Grep and Glob in timer drives and in a team whose settings entry names them, as a new team's does; a team's own sessions get these rules once `init --refresh` has run. That keeps a session from reading the token by accident or by its name; a command on a folder above it (`grep -r`, `cp -r`, `tar`), or one that builds the name (a `$` variable or command, a wildcard, braces, a backtick command, a script), gets past it. Its messages and log leave out a URL's password and an address setting's value. It lets a call through when it cannot run, so a broken guard never locks a session. | [new-team-setup.md](new-team-setup.md#what-init-creates) |
| The guard in every timer drive | `drive-timer run` gives each drive the guard on its own command line, from the installed package, so a broken team settings file cannot switch it off. An administrator's managed settings can (`allowManagedHooksOnly`, `disableAllHooks`, `strictPluginOnlyCustomization`): the guard check reads those files and then stops the drives, but cannot see a policy pushed from a device-management profile or an organization's admin console. It starts `claude` without the variables that turn hooks off or run code before them, with no MCP server (a `.mcp.json` in the team folder would otherwise start one, unasked), and with the variables that send its traffic to another address (`ANTHROPIC_BASE_URL`, the proxies) emptied, whoever set them. | [drive-timer.md](drive-timer.md#the-guard-check) |
| The guard check | Before each drive: a changed or missing team guard, a settings entry that turns it off, managed settings that let no guard run, or a team settings file that sends sessions' traffic to another address, stops the drive and tells you how to put it back. | [drive-timer.md](drive-timer.md#the-guard-check) |
| The billing guard | A timer drive starts only when `claude` bills your subscription, not an API key. | [drive-timer.md](drive-timer.md#billing-guard) |
| Secrets | `init` creates `configs/.env` readable by you only and keeps it out of git; nothing logs the token. | [notify.md](notify.md#configure) |
| Units | TigerHarness installs systemd user units only. `tigerharness units` lists them and `dismiss` removes them. | [drive-timer.md](drive-timer.md#every-timer-of-a-team) |

A worker runs under the same guard, from the installed package too. The guard
check runs before each start of its server, not before each task, and it takes
no task while Claude Code would bill an API key
([remote-control.md](remote-control.md#the-worker-server)).

## What it leaves to you

A session that sets out to get past the guard can: another interpreter,
a script file it writes and runs (on any line) or pipes into a shell, a
git alias or a git setting
that runs a program (`-c alias.p=push`, `core.pager`, `man.<tool>.cmd`),
`sudo` behind a wrapper the guard does not know (`strace`, `find -exec`)
and git from a variable behind one, Claude Code's cloud work through a name
the guard does not know for `claude` (a variable, an alias, a renamed copy,
`npx`), words the shell works out (`claude $X`), a prompt on its standard
input or an SDK host's launch request there (`claude -p --input-format
stream-json`: it skips the billing confirmation), or Claude Code's other features (a self-hosted runner, a background
session, Remote Control), what `xargs -I{}` puts in a shell's
string, a program that runs a string through a shell of its own (`ssh host "$@"`),
a name made of expansions alone (`$SHELL -c`, `$a$b`), a
value a program builds or reads (`printf -v G 'g%sit' ''`, `read G <
file`, what a substitution prints: the guard reads only what the line
spells), a name spelled with an expansion right after a `;`, `(` or `=` in
a string (`echo "true;su${e}do id" | bash`) or with one that holds a blank,
a name set through a nameref (`declare -n r=G; r='git push ...'; $G`),
git's words in positional parameters (`f() { git $1; }; f 'push origin
main'`, `g() { git -C "$1" "${@:2}"; }; g /x push origin main`) or in an
array given to a helper, a worked-out name after a helper's first word (`run label ${S:-sudo} id`),
one word of an array with more after it (`${a[1]} id`) or a whole one that
starts with a variable (`a=($GIT commit); "${a[@]}" --amend`), git's words in a
variable the line also empties (`local o; o="-C /x"; git $o push`), a
variable among `git add` or `git commit` words (`o=-A; git add $o`), on a
line that sets `IFS` a string fed to a shell, an alias or a `-C` in a variable before `push`, an
`IFS` that arithmetic sets through a name spelled with an expansion
(`x=I; (( ${x}FS = 1 ))`), a file
descriptor's path built as the line runs (`p=/dev/fd/3; bash $p`), what a
substitution prints into a `bash -c "..."` or `eval` string, or a line it
plants in a settings file
([what no guard in the session survives](drive-timer.md#the-guard-check)).
The guard's module docstring (`src/tigerharness/hard_limits.py`) lists
exactly what it reads and what it does not.
On a team set to `chatgpt`, a Codex chat that you open in the team's folder has
the guard once you trust the folder and the hook ([how](codex-team.md#the-files-codex-reads));
in a team on Claude it has none. A Codex drive has the guard always, and
Codex's own sandbox is off in it (the journal could not see the job from
inside): you trust it as you trust a Claude drive, with the guard as the only
stop in the session. What the guard does not see there is in
[vendors.md](vendors.md#the-test). And whatever your user can do, a
session can: read your keys and logins, add a unit or a shell startup line
that runs later, change the team's files that later sessions read.
TigerHarness has no sandbox of its own. So:

1. **Keep strong credentials off the machine the drives run on.** No
   GitHub token that can approve deployments, change settings or merge
   for you. Prefer an SSH key that can push only where the drives need
   to push.
2. **Put the stops that matter on the server.** On every repository the
   drives push to: a ruleset or branch protection on the default branch
   (no force-push, no deletion). If a tag push publishes a package: a
   GitHub environment with you as the required reviewer, named in the
   package index's trusted publisher, so nothing ships without your click.
3. **Turn on two-factor login on claude.ai.** Remote Control opens
   sessions in your team folder from any device signed in to your account,
   and with a worker server, chats that act without asking
   ([remote-control.md](remote-control.md)).
4. **Mind what the drives read.** A task that reads the web or other
   people's code carries more risk than one that reads your own. In a
   timer drive or a worker, Claude Code's web tools work only in a helper
   that can do nothing else, and its report is taken as data
   ([drive-timer.md](drive-timer.md)). The session is told to read no page
   another way, but its shell still could: that lowers the odds, it is not
   a wall. Look at what changed in the team's always-loaded files now and then
   (`git log -p -- AGENTS.md .claude/`).
5. **Want a wall?** Run the drives and workers under a separate user
   account, in a container or in a virtual machine
   ([a team's computer](add-a-computer.md#a-teams-computer)). It keeps them
   from your files, not from the accounts you sign in there: give it a GitHub
   account that has only what the team needs. If you wall single jobs under
   your own user instead, let them write no folder from which a program
   outside takes settings. Codex takes variables, `PATH` too, from `.env` in
   its folder (`~/.codex`), so a job that can write there can have the next
   Codex outside run a program of its choice: give the job a Codex folder of
   its own. In `~/.local/state/tigerharness` a job needs to write only
   `drive-slots`, `logins` and `reports`.
6. **Give a helper computer little to lose.** A
   [helper](add-a-computer.md) works on orders from GitHub while nobody
   watches, on the Claude plan signed in there. It takes them only from the
   accounts its setup shows you: the owner of the project's repository, unless
   you name others (for TigerHarness itself, that is its maintainer, not you).
   It uses a GitHub account that cannot write to the project: best one with
   nothing else on it. Its wall is a computer
   login of its own, with none of your own work, passwords or GitHub
   sign-in; Claude Code's sandbox there is a second layer.

## Reporting a vulnerability

Please report it privately: on
[the repository](https://github.com/DingyuZhou/TigerHarness), open the
**Security** tab and choose **Report a vulnerability**. Do not open a
public issue with the details. If that button is missing, open an issue
that asks for a private way to report, with no details in it.

Say what an attacker, or a misled agent, could do, and how to reproduce
it. Fixes ship in a new release on PyPI.
