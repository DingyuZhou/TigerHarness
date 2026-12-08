---
name: slack-notify
description: Send a Slack message (text or file) from an agent on any vendor (Claude Code, Codex, ...). Use when the agent needs to proactively message a user during a run -- questions, completion notices, blockers, file uploads.
---

# slack-notify

Procedural skill for any agent (Claude Code, Codex, ...) to message a user via
`tigerharness notify`. Use that spelling: a drive the timer starts runs with
the unit's PATH, where `tigerharness` resolves but a bare `python` may not
have the package.

## When to use this skill

- Proactive DM during a detached agent run (question, milestone, blocker).
- Post a chart, CSV, or screenshot the agent just generated.
- Post a follow-up inside an existing Slack thread (route via `--thread`).

## Reading the `[bridge-context]` block

When the slack-bridge forwards a message to an agent, it appends:

```
[bridge-context]
slack_thread_ts: 1778702517.507109
slack_channel: D012ABCDEF
```

Use `--thread <slack_thread_ts>` to route follow-ups into the same thread.

## Send a text DM

```bash
tigerharness notify text "Your message here"

# Into a specific thread:
tigerharness notify text "<message>" \
    --thread 1778702517.507109
```

## Journal-task notifies: `--task`

For a completion, park or progress notify about a journal task, pass the
task id:

```bash
tigerharness notify text "<message>" --task <journal-task-id>
```

A task that has a Slack origin thread on record (`journal release` prints
an `origin thread:` line for it) gets the message in that thread; any
other task falls back to the operator DM, with a logged warning. An
explicit `--thread` / `--channel` overrides `--task`.

## Upload a file

```bash
tigerharness notify file --file /tmp/chart.png \
    --comment "Chart caption"

# Into a specific thread:
tigerharness notify file --file /tmp/chart.png \
    --thread 1778702517.507109 --comment "as requested"
```

`file` accepts the same `--task` / `--channel` routing as `text`.

## Environment variables

- `SLACK_BOT_TOKEN` -- required
- `SLACK_CEO_USER_ID` or `SLACK_ALLOWED_USER_IDS` -- target user
  (the legacy spelling `ALLOWED_SLACK_USER_IDS` also works)
- `TIGERHARNESS_SLACK_ENV` -- path to .env file (optional)
