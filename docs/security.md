# Security: what TigerHarness trusts, what it guards, what it leaves to you

TigerHarness starts Claude Code sessions for you, some of them unattended.
This page says what those sessions can do, what TigerHarness puts in their
way, and what only you can put in their way. To report a vulnerability,
see [the last section](#reporting-a-vulnerability).

## At a glance

- **A session works as you.** It runs as your user, with your files, your
  SSH keys, your Claude and Codex logins and the team's Slack token. A timer
  drive runs `claude -p` with `bypassPermissions`: nobody approves its tool
  calls one by one.
- **The hard-limits guard is a seat belt, not a wall.** It stops the
  mistakes an agent is likely to make (a force-push, a push to `main`, a
  "backup" pushed to a stranger's server, an edit outside your folders). A session that sets out to get past it can.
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
  Codex runs in its sandbox, read-only unless you pass `--write`
  ([ask.md](ask.md)).
- **A `.env` file where you run `notify`.** The team's `configs/.env`
  comes first, so a dropped `.env` cannot take over the Slack token or
  where messages go ([notify.md](notify.md#configure)).

## What it guards

| Guard | What it does | More |
|---|---|---|
| The hard-limits guard | Before each Bash and file-edit call (and Monitor's, in every timer drive and where the team's settings entry names it), in your sessions, phone sessions and timer drives: denies force-pushes, pushes to `main` or `master` (and a push whose branch the shell works out, from a `$`, a backtick in quotes, a wildcard or braces it expands: `"$(git branch --show-current)"` counts as the branch checked out wherever a shell may expand it), tags pushed in bulk, remote deletes, blanket `git add`, `git commit -a`, `--amend`, `--no-verify` and `sudo`; denies a push from outside the team's own repositories, to anything but a remote the repository already has (a URL, a path, a new name), or with settings or variables on its line that move it or change how it connects (a proxy, TLS checks off); judges a push in every folder a `cd` before it may have left the shell in; reads the commands a line runs inside it (`$(...)`, a `case` in it too, backticks, `bash -c '...'`, a script fed to `bash` by a heredoc or a here-string, and the body of a heredoc whose `EOF` has no quotes); refuses a line it cannot read (a quote or a `$(` left open) that may hold git or `sudo`; asks before `git remote add` or `set-url`, a `git config` write of where pushes go, an edit in a `.git` folder and an edit outside the write zones (asking means no in a timer drive). Denies a command line (Bash's or Monitor's) that names `lead-gh`, with blanks or line ends, quotes (`$'...'` too), backslashes or backticks between its letters too, in any case, and a Read, Grep, Glob or edit of a path in `~/.config/tigerharness/lead-gh`, the lead's GitHub token (for Grep, of a folder that holds it too, and with no path, of the folder it runs in): it runs before Monitor, Read, Grep and Glob in timer drives and in a team whose settings entry names them, as a new team's does; a team's own sessions get these rules once `init --refresh` has run. That keeps a session from reading the token by accident or by its name; a command on a folder above it (`grep -r`, `cp -r`, `tar`), or one that builds the name (a `$` variable or command, a wildcard, braces, a backtick command, a script), gets past it. Its messages and log leave out a URL's password and an address setting's value. It lets a call through when it cannot run, so a broken guard never locks a session. | [new-team-setup.md](new-team-setup.md#what-init-creates) |
| The guard in every timer drive | `drive-timer run` gives each drive the guard on its own command line, from the installed package, so a broken team settings file cannot switch it off. An administrator's managed settings can (`allowManagedHooksOnly`, `disableAllHooks`, `strictPluginOnlyCustomization`): the guard check reads those files and then stops the drives, but cannot see a policy pushed from a device-management profile or an organization's admin console. It starts `claude` without the variables that turn hooks off or run code before them, with no MCP server (a `.mcp.json` in the team folder would otherwise start one, unasked), and with the variables that send its traffic to another address (`ANTHROPIC_BASE_URL`, the proxies) emptied, whoever set them. | [drive-timer.md](drive-timer.md#the-guard-check) |
| The guard check | Before each drive: a changed or missing team guard, a settings entry that turns it off, managed settings that let no guard run, or a team settings file that sends sessions' traffic to another address, stops the drive and tells you how to put it back. | [drive-timer.md](drive-timer.md#the-guard-check) |
| The billing guard | A timer drive starts only when `claude` bills your subscription, not an API key. | [drive-timer.md](drive-timer.md#billing-guard) |
| Secrets | `init` creates `configs/.env` readable by you only and keeps it out of git; nothing logs the token. | [notify.md](notify.md#configure) |
| Units | TigerHarness installs systemd user units only. `tigerharness units` lists them and `dismiss` removes them. | [drive-timer.md](drive-timer.md#every-timer-of-a-team) |

## What it leaves to you

A session that sets out to get past the guard can: another interpreter,
a script it writes or pipes into a shell, a git alias, or a line it plants in a settings file
([what no guard in the session survives](drive-timer.md#the-guard-check)).
Codex sessions run no hooks at all. And whatever your user can do, a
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
   sessions in your team folder from any device signed in to your account
   ([remote-control.md](remote-control.md)).
4. **Mind what the drives read.** A task that reads the web or other
   people's code carries more risk than one that reads your own. A
   timer drive reads the web only through a helper that can do nothing
   else, and takes its report as data
   ([drive-timer.md](drive-timer.md)); that lowers the odds, it is not a
   wall. Look at
   what changed in the team's always-loaded files now and then
   (`git log -p -- AGENTS.md .claude/`).
5. **Want a wall?** Run the drives under a separate user account, in a
   container or in a virtual machine.

## Reporting a vulnerability

Please report it privately: on
[the repository](https://github.com/DingyuZhou/TigerHarness), open the
**Security** tab and choose **Report a vulnerability**. Do not open a
public issue with the details. If that button is missing, open an issue
that asks for a private way to report, with no details in it.

Say what an attacker, or a misled agent, could do, and how to reproduce
it. Fixes ship in a new release on PyPI.
