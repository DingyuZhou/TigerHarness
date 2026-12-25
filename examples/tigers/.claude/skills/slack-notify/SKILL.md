---
name: slack-notify
description: Send a Slack message (text or file) to the Operator, or to the team's log channel, from an agent on any vendor (Claude Code, Codex, ...). Use when the agent needs to tell the Operator something that waits for them during a run -- a question, a block, a break -- or to post routine news such as a task done or a file, and to decide which of the two it is.
---

# slack-notify

Message the Operator, or the team's log channel, with `tigerharness notify`
(a drive the timer starts has it on its PATH; a bare `python` there may not
have the package).

## A DM, or the log channel?

A DM goes to the Operator only when something waits for them:
`tigerharness notify text '<two short sentences>' --kind <kind> --task <id>`,
the kind `question` (parked first), `blocked` (only they can clear it),
`broken`, `paused` (waiting for their `journal resume`) or `risk` (say what
they must do); tigerharness adds the task's title. Anything else, done and
news too, goes to the team's log channel:
`tigerharness notify text "<what happened>" --log`. In a drive or a worker
the tool holds to this: done and news go to the log channel, and a message
with neither `--kind` nor `--log` sends nothing.

```bash
tigerharness notify text "Docs cleanup: done, Kim reviews it next." --log
tigerharness notify text 'Which old pages may go? Yes deletes them, no keeps them.' \
    --kind question --task <task-id>
```

The Operator's DM then reads:

```text
*Question from Kim:* "Docs cleanup: drop the old pages"
> Which old pages may go? Yes deletes them, no keeps them.
Answer in your chat with Lee.
```

Write it for a phone: what it means for them first, then what they do, in
plain words, with no task ids, commit hashes, branch names, paths or test
counts. Longer words are refused (exit 2, and it says why): put the detail
in `progress.md` or the log channel. So is a question about a task not
parked (`journal release --state needs_input`), a wrong task id, and a
message without `--kind` that opens like one ("Question from Kim:"). In
double quotes bash runs what is between backticks: put a message that has
them in single quotes.

A team with no log channel (`SLACK_NOTIFY_CHANNEL` in `configs/.env`) gets
`--log` as a DM. If Slack refuses the channel (exit 1), say so in
`progress.md`: routine news does not go to the DM instead.

## Upload a file

```bash
tigerharness notify file --file /tmp/chart.png --comment "Chart caption" --log
```

`file` takes the same `--log`, `--thread <ts>` and `--channel <id>` as
`text`; from a drive or a worker it needs `--log` or `--channel`.

## Environment variables

- `SLACK_BOT_TOKEN` -- required
- `SLACK_CEO_USER_ID` or `SLACK_ALLOWED_USER_IDS` -- target user
  (the legacy spelling `ALLOWED_SLACK_USER_IDS` also works)
- `SLACK_NOTIFY_CHANNEL` -- the log channel's id (optional)
- `TIGERHARNESS_SLACK_ENV` -- path to .env file (optional)
