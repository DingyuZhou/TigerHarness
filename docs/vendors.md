# AI vendors: the core, the plug and the plugins

TigerHarness is being changed so that a team can run on any AI vendor whose
tool can do the job. This page shows the shape and what a vendor's tool needs.
Why it is so, and the order of the work: [ADR 0019](adr/0019-any-ai-vendor-plugs-in.md).

**Today:** only Claude runs a team. Codex can be asked for a second opinion
([ask.md](ask.md)). The folders in the picture are where the code is moving to.

```
   the core          names no vendor
   ------------------------------------------------------------
   journal   timer   guard rules   limits, hours   Slack   init
   ------------------------------------------------------------
                           |
                       the plug        one small interface: "start a job",
                           |           "who pays?", "do you have ...?"
          +----------------+----------------+
          |                |                |
      claude/          codex/           (yours)/       src/tigerharness/vendors/
      all of it        next             later
      and its extras:
      workers, phone
      sessions, ...
```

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

Each one makes the team more useful. A missing one is said once, plainly, and
the fallback is used.

| The tool has | Without it |
|---|---|
| Sub-agents | A review runs as a second job |
| Plan limits that can be read | No pause at your usage line; a cap on jobs per day instead |
| Skills | The prompt names the file to read |
| Safe reading of the web | A task that needs a page parks, and says so |
| A way to hear "please stop" in the middle of a job | It hears it at its next journal command |
| A live view of the job | Slack says when a job starts and ends, no more |
| The cost of a job in money | Tokens only |
| Phone sessions and workers | Drives only: the timer starts each job |

Each vendor pauses on its own limits: Claude at its usage line does not stop a
team on another vendor.

## Adding a vendor

Not yet: a guide, an example to copy and a test command come once Claude's own
code has moved (step C of the ADR). A plugin will be one folder and one line,
sent as a pull request. TigerHarness loads no plugin from anywhere else.
