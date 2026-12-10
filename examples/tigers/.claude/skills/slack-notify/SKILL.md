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

## Send a text DM

```bash
tigerharness notify text "Your message here"

# Into a specific thread:
tigerharness notify text "<message>" \
    --thread 1778702517.507109
```

## Journal-task notifies: `--task`

About a journal task, name the task in the message: it goes to the
Operator's DM. Add `--task <journal-task-id>` only when `journal release`
printed an `origin thread:` line for the task (one made from a Slack
message before tigerharness 0.7): the message then lands in that thread.
For any other task `--task` logs a warning and sends the same DM. An
explicit `--thread` / `--channel` overrides it.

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
