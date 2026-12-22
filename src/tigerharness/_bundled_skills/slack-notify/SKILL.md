---
name: slack-notify
description: Send a Slack message (text or file) to the Operator, or to the team's log channel, from an agent on any vendor (Claude Code, Codex, ...). Use when the agent needs to proactively message a user during a run -- questions, completion notices, blockers, file uploads -- and to decide whether news is worth a DM.
---

# slack-notify

Procedural skill for any agent (Claude Code, Codex, ...) to message a user via
`tigerharness notify`. Use that spelling: a drive the timer starts runs with
the unit's PATH, where `tigerharness` resolves but a bare `python` may not
have the package.

## A DM, or the log channel?

A DM interrupts the Operator. Send one only when:

- you need them: a decision, a question, their own review or approval, a
  block, something broken;
- something they asked for, or will notice because it changes what they can
  do or see, is finished: all of it, and live if it is a change. While it
  waits for a teammate's review or approval it is routine, a milestone too:
  whoever makes it live tells them, once, not once for each task or step;
- there is a risk, a security hole or big news they should know now.

Anything else is routine, such as a task done, a branch merged or a check
passed. It goes to the team's log channel:

```bash
tigerharness notify text "Docs cleanup: done, Kim reviews it next." --log
```

`--log` is safe on any team: one that has no log channel
(`SLACK_NOTIFY_CHANNEL` in `configs/.env`) gets a DM. When you can't decide,
use `--log`, unless something is broken or you need an answer. If Slack
refuses the channel (exit 1), send it again without `--log`.

## Write a DM for a phone

Say what it means for them first, then what you need, in a few plain words.
Leave out task ids, commit hashes, branch names, file paths and test counts,
except in a command they need to run. (In double quotes bash runs what is
between backticks: put a message that has them in single quotes.)

- Not: "20261210-cli-papercuts: done. `work/cli-papercuts` at `e4db66b`, 3622
  tests pass, two lows fixed."
- But: "You now get a message when a task gives up. Before, it just
  stopped and nobody told you."

```bash
tigerharness notify text "Your message here"

# Into a specific thread:
tigerharness notify text "<message>" \
    --thread 1778702517.507109
```

## A DM about a task says what it is

Every DM comes from the same bot, so a question looked like any other
message (the Operator could not find it among five). When a DM is about a
journal task, name its kind and the task:

```bash
tigerharness notify text 'Which old pages may go? Yes: ... No: ...' \
    --kind question --task <task-id>
```

tigerharness writes the first line itself: the kind, whose task it is and
its title, e.g. `Question from Kim: "Docs cleanup: drop the old pages"`,
and for a question a line on how to answer. Your words follow, quoted,
under "Kim wrote:"; leave out what the first lines already say.
The kinds: `question` (the task must be parked first, `journal release
--state needs_input`; a wait for their review or approval is one too;
always a DM, never `--log`), `blocked`, `paused`, `done`, `broken`,
`risk`, `news`. A wrong task id, a question about a task that is not
parked, or a message without `--kind` that opens like one ("Question
from Kim:") sends nothing (exit 2, and it says why). The words may be
left out.

## Upload a file

```bash
tigerharness notify file --file /tmp/chart.png \
    --comment "Chart caption"
```

`file` takes the same `--log` / `--thread` / `--channel <id>` as `text`.

`--task <journal-task-id>` names the task a message is about. A task made
from a Slack message before tigerharness 0.7 also recorded that message's
thread, and the post goes into it; any other task's goes where it would
without `--task`.

## Environment variables

- `SLACK_BOT_TOKEN` -- required
- `SLACK_CEO_USER_ID` or `SLACK_ALLOWED_USER_IDS` -- target user
  (the legacy spelling `ALLOWED_SLACK_USER_IDS` also works)
- `SLACK_NOTIFY_CHANNEL` -- the log channel's id (optional)
- `TIGERHARNESS_SLACK_ENV` -- path to .env file (optional)
