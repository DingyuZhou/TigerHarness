# AI vendors: the core, the adapters and the shims

TigerHarness is being changed so that a team can run on any AI vendor whose
tool can do the job. This page shows the shape and what a vendor's tool needs.
Why it is so, and the order of the work: [ADR 0019](adr/0019-any-ai-vendor-plugs-in.md).

**Today:** only Claude runs a team. Codex can be asked for a second opinion
([ask.md](ask.md)). The folders in the picture are there, with both adapters;
most of Claude's code still stands in the core, and moves into its adapter step
by step.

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
     (yours)/  later                                job does the review
```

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
or the team goes without; either is said once, plainly. The shims are built
with the second vendor: Claude's tool has every feature here.

| The tool has | Without it |
|---|---|
| Sub-agents | Shim: a review runs as a second job |
| Plan limits that can be read | Shim: a cap on jobs a day, in place of the pause at your usage line |
| Skills | Shim: the prompt names the file to read |
| Safe reading of the web | A task that needs a page parks, and says so |
| A way to hear "please stop" in the middle of a job | It hears it at its next journal command |
| A live view of the job | Slack says when a job starts and ends, no more |
| The cost of a job in money | Tokens only |
| Phone sessions and workers | Drives only: the timer starts each job |

Each vendor pauses on its own limits: Claude at its usage line does not stop a
team on another vendor.

## Adding a vendor

Not yet: a guide, an example to copy and a test command come once Claude's own
code has moved (step C of the ADR). An adapter will be one folder and one line,
sent as a pull request. TigerHarness loads no adapter from anywhere else.
