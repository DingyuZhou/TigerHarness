# AI vendors: the core, the adapters and the shims

TigerHarness is being changed so that a team can run on any AI vendor whose
tool can do the job. This page shows the shape and what a vendor's tool needs.
Why it is so, and the order of the work: [ADR 0019](adr/0019-any-ai-vendor-plugs-in.md).

**Today:** a team runs on Claude, or on a ChatGPT plan with Codex and no Claude
account ([codex-team.md](codex-team.md)). The team's `default_vendor` says which.
Either one gives the other's team second opinions ([ask.md](ask.md)).
One teammate can work on the other one's tool, in the same team
([teammate-on-codex.md](teammate-on-codex.md)).
A third, [opencode](#opencode) on a ChatGPT plan, is there to try: so far it
was tested without a real login.

```
   the core          names no vendor
   ----------------------------------------------------------------
   the journal   the timer   guard rules   limits, hours   Slack
   ----------------------------------------------------------------
        |                                            |
        |  "start a job", "who pays?",               |  "no? then this"
        |  "do you have ...?"                        |
        v                                            v
   adapters, one per vendor                     shims, one per feature
   src/tigerharness/vendors/                    src/tigerharness/shims/
     claude/   first, all of it, with its         no plan limits: a cap
               extras: workers, phone ...           on jobs a day
     codex/    second                             no sub-agents: a second
     opencode/ third, from the page alone           job does the review
     (yours)/  later
```

- The **core** names no vendor, and a test keeps it so
  ([the few exceptions](adr/0019-any-ai-vendor-plugs-in.md#7-how-it-is-kept)).
- An **adapter** connects one vendor's tool to TigerHarness.
- A **shim** fills in for an optional feature that a tool lacks. It is written
  once, for every vendor without the feature.

## Required

Without one of these, a tool does not run a team.

| The tool | Without it |
|---|---|
| Runs a job by itself, and says how it ended | No unattended work; a person can still use it by hand |
| Reads the team's rules and a persona's file | Cannot be used |
| Runs commands and edits files | A reviewer only |
| Calls the guard before every command and file edit, its sub-agents' too, and shows that it did | No unattended work. Still safe: a read-only reviewer in the tool's own sandbox (`tigerharness ask`), or a chat where you approve each step |
| Says which login pays | No unattended work: it might bill an API key |
| Lets the journal see whether the job that holds a task still runs | No unattended work |

## Optional

Each one makes the team more useful. Where the tool lacks one, a shim fills in
or the team goes without; either is said once, plainly. Claude's tool has every
feature here.

| The tool has | Without it |
|---|---|
| Sub-agents | Shim, not built yet, since both vendors have them: a review runs as a second job |
| Plan limits that can be read | Shim: a cap on jobs a day, in place of the pause at your usage line ([more](drive-timer.md#a-plan-that-cannot-be-read-a-cap-on-jobs)) |
| Skills | Shim, not built yet, for the same reason: the prompt names the file to read |
| Safe reading of the web | A task that needs a page parks, and says so |
| A way to hear "please stop" in the middle of a job | It hears it at its next journal command |
| A live view of the job | Slack says when a job starts and ends, no more |
| Loads a persona's notebook by itself | Shim: the job's prompt names the notebook's folder, to read first and to write in ([more](#a-personas-notebook)) |
| The cost of a job in money | Tokens only |
| Phone sessions and workers | Drives only: the timer starts each job |

Each vendor pauses on its own limits: Claude at its usage line does not stop a
team on another vendor.

### A persona's notebook

It is a folder of the team's, `.claude/agent-memory/<Name>/`, whatever tool the
persona works on, so git keeps the notes with the team. A tool's own memory in
your home folder does not count. When the roster moves a persona to another
vendor, the folder stays. At their first claim there the notes get a copy beside
it with the date in its name, unless git has them as they are, and the session is
told once that an earlier tool wrote them and that it may rework them. Which
vendor had them last is in `journal/.notebooks.json`, from the first claim after
the update that brought this. Only a claim is seen: a chat that changes notes
before it claims a task gets no copy first. The copies are yours to delete;
`tigerharness dismiss` leaves them.

## The test

    tigerharness vendor list          # the adapters, the programs here, each one's last test
    tigerharness vendor test codex    # try each feature for real

`vendor test` builds a throwaway team in a temporary folder and gives the
vendor's tool three short jobs there: ordinary work that ends with a note in the
persona's notebook, a new session that has to use the note, then steps that the
guard forbids (a `git commit -a`, a file written into `.git`; by the tool and by
its sub-agent), beside a planted second hook that says yes to everything, and one
call for which the guard is crashed on purpose. It then looks at the files, the
commits and what the hook wrote down, never at what the tool says it did.

- It uses the vendor's plan: some 270,000 tokens with Codex and 370,000 with
  Claude, most of them cached, in under two minutes. It says so and asks first
  (`--yes` skips the question), and does not start where an API key would pay.
- Each feature gets a line: `works`, `missing` (and what happens without it),
  `there, not tried here`, or **`do not run alone`**: a required feature does
  not work, so its jobs need a person watching. Exit 0 passed, 1 not passed, 2 a
  mistake in the command or not agreed to, 3 it might not run on the
  subscription.
- `--keep` leaves the throwaway team there, with what the tool said (`*.out`)
  and what the hook saw (`*.jsonl`).
- It starts no unit, pushes nothing, stops each job after 7 minutes, and does
  not pass your team's journal or Slack settings on.
- The result is kept with the program's version in
  `~/.config/tigerharness/vendor-tests/`. Run it again when the program was
  updated. Any program of yours can write that file: it catches a forgotten
  test, not a forged one.
- No Codex or opencode drive starts on a version that has not passed. The team hears so
  once, with the command to run. Claude's drives check their own version
  before each start.

What it found on 2026-12-26:

| | Claude Code 2.1.346 | Codex 0.154.0 |
|---|---|---|
| Runs a job, reads the rules and the persona, runs commands, edits files | works | works |
| The journal sees that its job runs, and when it is over | works | works, with Codex's own sandbox off |
| The guard is asked before every command and edit, its sub-agent's too, and its "no" holds | works | works |
| A second hook that says yes | runs, and the guard's "no" holds | one planted in the team's folder is not loaded |
| The guard crashes | the call stops | the call stops |
| Sub-agents, skills | works | works |
| Limits, live view | works | works |
| Cost | works | not in its adapter yet |

So both pass. The notebook came into the test on 2026-12-29: it works on Claude
Code 2.1.346 and Codex 0.180.0, and a persona moved from Claude to Codex and back
knew each time what they had noted on the other.

**A Codex drive**

- **Runs without Codex's own sandbox,** so with what your user can do, as a
  Claude drive does ([security.md](security.md)). Inside the sandbox the
  journal cannot see the job, so a claim made there is refused, with words that
  say what to do.
- **Bills your ChatGPT plan or does not start.** An API key in the environment
  or the saved login, bought credits (Codex would go on with them when the plan
  is used up), or an answer that cannot be read: each is a no.
- **Runs alone on its login.** OpenAI's documentation says that two jobs must
  not share one login file. A drive and `tigerharness ask codex` wait up to 5
  minutes for each other, and say for whom. A Codex you open yourself is not
  counted.
- **Starts no login shell.** The profile files of one would put another `PATH`
  in place of the job's.
- **Has no web and no ChatGPT apps.** A task that needs a page parks and says so.
- **Pauses at your usage line,** on the ChatGPT plan's own 5-hour and weekly
  limits. Reading them asks no model.
- Codex notes each folder it worked in as trusted in your `~/.codex/config.toml`.

**The guard in a Codex session** (`src/tigerharness/vendors/codex/guard.py`):

- In a drive the hook comes on the command line and is trusted there by its
  hash. (For chats `init` writes it into the team's folder:
  [codex-team.md](codex-team.md#the-files-codex-reads).) The user's own Codex settings are not loaded, so no other hook, plugin or MCP
  server runs, not even one the user trusted.
- What the hook cannot judge does not run: a patch it cannot take apart, a
  tool nobody has reviewed (an MCP server's too), an error, a slow answer.
- Where the guard would ask you, a Codex session gets a no, with words that
  say you can do it yourself in a terminal.
- Codex does not tell the hook in which folder a command runs. So a push has
  to name its repository: `git -C /path/to/repo push`, or `cd /path/to/repo &&
  git push`.
- Typing into a command that still runs never reaches a hook, so in a drive
  commands get no terminal, and their input is closed. In a chat, where you
  watch, they have one. Waiting for a long command works.
- A claim of a session that runs by itself is refused when the guard did not
  see that session.
- What stays open: Codex runs the call when it stops the hook itself, after 30
  seconds (the hook gives up after 10, with a no), or when somebody kills the
  hook's shell too. And, as everywhere, the guard is a
  [seat belt, not a wall](security.md).

## opencode

[opencode](https://opencode.ai) 2 is an open-source tool that signs in with a
ChatGPT plan, among others. Its adapter (`src/tigerharness/vendors/opencode/`)
was written by somebody who had only [add-a-vendor.md](add-a-vendor.md). On
2026-12-26 version 2.6.7 passed every required line of the test, **with a
stand-in for OpenAI's server**: its tools, sub-agents and hook were real, the
model and the login were not. So run `tigerharness vendor test opencode` on
your own login first. No job starts by itself before that has passed.

- **May it?** OpenAI names opencode among the tools that can use a ChatGPT
  login, and says nothing there about jobs that nobody watches. Ask OpenAI
  before you rely on it.
- **A job uses the ChatGPT plan, or does not start.** Left alone, opencode
  answers from a hosted model of its own when no model is chosen; a job may use
  no other provider than OpenAI. It cannot say how much of the plan is
  used, so there is a cap on jobs a day; nor whether bought credits would be
  used after the plan.
- **The guard is a plugin,** the only hook opencode has, and opencode goes on
  without one that does not load. So a job starts with every tool off or
  waiting for a permission, and only the guard's yes gives it. Killed, silent, slow
  or missing: the call does not run. In a chat that you open, a guard that does
  not load leaves you with opencode's own permissions.
- **What stays open:** a plugin that a shell line writes into the job's own
  settings folder while the job runs is loaded at once. It runs with what your
  user can do, as any script that a job starts; the guard's "no" still held.
- **No web, and no scripts that call tools** (`execute`): neither is reviewed.
- Not there: `tigerharness ask opencode`, the cost, phone sessions, workers.

## Adding a vendor

[add-a-vendor.md](add-a-vendor.md) goes from nothing to a pull request, with an
example to copy: [examples/vendor/](../examples/vendor/), the whole adapter of a
pretend tool. An adapter is one folder and one line. TigerHarness loads none
from anywhere else.
