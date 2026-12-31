# notify: send to Slack

## At a glance
- **What:** the one Slack feature tigerharness keeps. A persona, a drive
  or an outside service sends a DM, a channel message or a file. Nothing
  listens for replies.
- **When you need it:** setting up a team's bot token, sending from a
  skill or a service, or working out why a message never arrived.
- **Must-not-miss:** notify needs only `SLACK_BOT_TOKEN` and a user id,
  read from the team's `configs/.env`. The inbound Slack bridge was retired
  in 0.7 ([ADR 0014](adr/0014-slim-harness-for-a-strong-model.md)); a
  0.6.x team removes it with [upgrading.md](upgrading.md).
  Phone sessions use [Remote Control](remote-control.md).

## Send

```bash
# Something that waits for the Operator: a DM about a task
tigerharness notify text 'The nightly check fails, so no drive starts.' \
    --kind broken --task <task-id>

# Routine news: to the team's log channel, or a DM when it has none
tigerharness notify text "Docs task done" --log

# A DM about no task (not from a drive or a worker)
tigerharness notify text "Build finished"

# Reply in a thread, or post to a channel instead of the DM
tigerharness notify text "Done" --thread 1234.5678
tigerharness notify text "Deploy at 5" --channel C0123456789

# File upload with a caption
tigerharness notify file --file /tmp/chart.png --comment "Results"
```

`python -m tigerharness.slack_bridge.notify text|file` takes the same
arguments. Skills use `tigerharness notify`, because a drive the drive
timer starts has `tigerharness` on its `PATH` while a bare `python` there
may not have this package. External services (systemd units, crons) that
already call the module form keep working; the module path is why the
package is still named `slack_bridge`.

**A DM, or the log channel.** A DM goes to the Operator only when
something waits for them: `tigerharness notify text '<two short
sentences>' --kind <kind> --task <id>`, the kind `question` (parked
first), `blocked` (only they can clear it), `broken` or `risk` (say what
they must do); tigerharness adds the task's title. Anything else, done,
news and a stopped task too (whoever stopped it knows), goes to the
team's log channel: `tigerharness notify text "<what
happened>" --log`. In a drive or a worker the tool holds to this: done
and news go to the log channel, and a message with neither `--kind` nor
`--log` sends nothing. Long or routine DMs went unread; the [`slack-notify`
skill](../src/tigerharness/_bundled_skills/slack-notify/SKILL.md) says
it in the same words.

**What you send shows as you wrote it.** `notify` escapes `&`, `<` and `>`
in a text and in a file's caption, so an agent's words cannot show a link
whose label hides where it goes (`<https://...|Approve>`), nor mention
anyone (`<!channel>`). `*bold*`, `_italic_` and backticks still work, and a
bare web address is still a link. Text that a script escaped already
(`&amp;`, `&lt;`, `&gt;`) is not escaped twice. The Python calls
(`SlackNotifier.dm_text` and the rest) send what they get: escape there with
`slack_escape`.

**A message about a task says what it is.** Every DM comes from the same
bot, so a question for the Operator once looked like any other message
(they could not find it among five). Name the kind and the task, and
tigerharness writes the first line itself:

```bash
tigerharness notify text 'Which old pages may go? Yes deletes them, no keeps them.' \
    --kind question --task <task-id>
```

```text
*Question from Kim:* "Docs cleanup: drop the old pages"
> Which old pages may go? Yes deletes them, no keeps them.
Answer in your chat with Lee.
```

The kinds are `question`, `blocked`, `paused`, `done`, `broken`, `risk`
and `news`. The first line holds the kind's word, the task's persona and
its title, quoted and cleaned as the board watch quotes what a drive
wrote (a backtick made a quote). A persona is named only when it is on
the team's roster (an alias shows as the roster's name) and its name is
one word as `tigerharness init` takes one: ASCII letters, digits, `-`
and `_`, at most 32 characters. Any other is "a teammate". A drive can
write the roster too, so this keeps out a sentence, a look-alike letter
or an invisible one, though not a few words joined by hyphens; the
kind's word before the name is always tigerharness's. The roster is read
with PyYAML, which `tigerharness[all]` installs: without it nobody is
named. A question ends with where to answer: "Answer in your chat with
<the team's `default_persona`>", named on the same terms, else "Answer in
a session of the team." That chat runs `journal answer` at their word
(for a yes to landing a commit, `journal answer --ok <tip>`, with no
words); the commands stay in the task's `questions.md`, and the DM names
none.

The sender's words follow, every line quoted with `>`, `& < >` escaped
and control characters made spaces, so none of it can pass for one of
the lines above or carry Slack's link or mention markup (a bare web
address still shows as a link, as in any message). To the Operator's DM
they are at most two sentences and 280 characters (counted as they show;
a sentence ends with a line, or with `.`, `!`, `?` or `…` before a
space): longer words send nothing (exit 2, with the counts), since a cut
could drop what they must do. To the log channel or a channel named they
are cut to 3,000 characters. A task that cannot be found or read
(`status.json` must be a regular file of at most 1 MB), or a question
whose task is not parked in `needs_input/`, sends nothing (exit 2, with
the reason). `--kind` needs `--task`, and a question goes to the
Operator's DM: not with `--log` or `--channel`, and not into a pre-0.7
task's origin thread. A message without `--kind` that opens like one
("Question from Kim:" for a persona on the roster, "*Done from a
teammate:*") is refused the same way and points to `--kind`; a sentence
that only starts alike ("Blocked from merging: CI is red") goes. The
first line says what the journal says of the task; it is no proof of who
sent the message, since whoever can run notify can send any text.

**From a drive or a worker** (`TIGERHARNESS_DRIVE_UNIT` or
`TIGERHARNESS_WORKER_UNIT` set, as their units set them), a `--kind`
message with neither `--log` nor `--channel` goes to the Operator's DM
only when it waits for them: `question`, `blocked` and `broken` do;
`risk` when it has words. The rest, `done` and `news` always, goes to the team's log channel (a DM for a team with none), and
it prints "Sent to the team's log channel, not the Operator's DM: ..."
with the reason. A `text` with no `--kind`, or a `file`, sends nothing
without `--log` or `--channel` (exit 2): leaving `--kind` out does not
reach the DM. A drive holds the bot token, so this keeps an honest
session to the rule; it is no wall against one that means to break it.

**`--kind paused` is never a DM**, from any session: it goes to the log
channel, and a team with none, or with no Slack at all, gets nothing (it
says so, exit 0). Whoever stopped a task knows it. A session that stopped
sends it with `--log` as well; one with older instructions, without
`--log`, gets no error. A log channel set without a bot token is still an
error (exit 2).

`--task <id>` names the task a message is about. A task made from a Slack
message before 0.7 also has a `deferred_origin.json` sidecar (only the
retired `journal materialize` wrote one) naming that message's thread,
and the post goes into it; any other task's goes where it would without
`--task`. `--thread`, `--channel` and `--log` always win.

Exit codes: **0** sent (it prints `Sent to Slack.`, or where it went
instead), **1** Slack refused
the send, the network failed (a dropped connection, a reply that is not
from Slack), or the file is missing or empty (the log line says why),
**2** no token or no user id was found, a `--kind` message's task
could not be used, its words are too long for a DM, or a drive or a
worker sent the DM no `--kind` (nothing was sent).

From Python, `SlackNotifier.try_load()` returns a notifier (or `None` when
creds are incomplete) with `dm_text`, `post_text` (returns the message
`ts`) and `dm_file`. `SlackNotifier.for_log_channel(<team-root>)` returns
one that posts to the team's `SLACK_NOTIFY_CHANNEL` instead, or `None`
when that or the bot token is not set.

## Configure

The Slack app needs a bot user with three scopes: `chat:write`,
`im:write` and `files:write`. No Socket Mode, no app-level token. Install
it to the workspace and copy the Bot User OAuth Token (`xoxb-`).

`tigerharness init` writes the template into `configs/.env` (skip it with
`--no-slack`):

| Key | Purpose |
|---|---|
| `SLACK_BOT_TOKEN` | the bot token notify posts with |
| `SLACK_ALLOWED_USER_IDS` | comma-separated Slack user ids; the first is the DM target |
| `SLACK_CEO_USER_ID` | optional; overrides the DM target, the lane file below included |
| `ALLOWED_SLACK_USER_IDS` | legacy spelling, read after `SLACK_ALLOWED_USER_IDS` |
| `SLACK_NOTIFY_CHANNEL` | optional; the id of the team's log channel: `--log` posts there, and the drive timer its [status feed](drive-timer.md#the-status-feed). Invite the bot to it |
| `SSL_CERT_FILE` | optional CA bundle for hosts that need one |

**Where the file comes from.** Notify parses the first file that exists
of `$TIGERHARNESS_SLACK_ENV`, `./configs/.env`, `./.env` and a `.env`
inside the installed `tigerharness` package, and stops there: later files are never merged
in. The team's own `configs/.env` comes before `./.env`, so a `.env`
dropped in the team folder cannot take over the token, the Operator's id
or the log channel. `init` creates `configs/.env` with mode 600, and
`init --refresh` takes group's and others' access away from an older one. Run it from the team root, or set `TIGERHARNESS_SLACK_ENV` to the
team's `configs/.env` (that one variable cannot come from the file). A
value in the process environment beats the file. Notify reads the file
into a dict and never writes to `os.environ`, so a send does not leak the
team's other secrets into child processes.

**Deprecated lane file.** While `configs/slack-bridge.yaml` (the retired
bridge's lane file, relative to where notify runs) lists `allowed_user_ids`
and pyyaml is installed, its first entry is the DM target, ahead of
`SLACK_ALLOWED_USER_IDS`, as it was under the bridge; only
`SLACK_CEO_USER_ID` beats it. Each send that uses it logs at INFO that it
is deprecated. A bare install (no pyyaml) skips the file, logging that at
DEBUG. Make the id the first entry of `SLACK_ALLOWED_USER_IDS` and delete
the file.

**TLS trust** goes `SSL_CERT_FILE`, then `certifi` if it is installed,
then the interpreter default. A bundle that is missing or unreadable logs
a WARNING and falls through to the next rung, so a send can succeed on a
trust store you did not intend. Read the log, not only the exit code.
With neither set (the usual install has no `certifi`), the interpreter
default is the normal path and says nothing. On a computer whose own
store does not know Slack's certificate, the send fails, and the log line
says to set `SSL_CERT_FILE`.

**Example values** are not set. `init`'s template and
`examples/env.example` hold example values (`xoxb-your-bot-token`,
`U0123ABCDEF` and the like). Until you replace them, notify treats them as
missing (exit 2), so a team that never set Slack up sends nothing. A
`--channel` send needs the member ID too: with the example ID (or none)
left, it exits 2 as well. A `--log` send to a set log channel does not.

Notify uses only the standard library (`urllib`). It needs no extra;
pyyaml is used only to read the deprecated lane file above.

## When nothing arrives

- Run `tigerharness notify text "check"` from the team root and read the
  exit code and the log line.
- A send that does not get through to Slack (network, TLS, an HTTP error, a
  reply that is cut short or not from Slack) is counted in
  `journal/.notify_health.json` of the team whose `.env` it read: the
  folder holding `configs/.env` (or `.env`), when that folder has
  `configs/personas.yaml` (for a link, the folder holding the file it
  links to). So a unit that names its team only through
  `TIGERHARNESS_SLACK_ENV` counts in that team, wherever it runs. A token
  from the environment instead counts in `$TIGERHARNESS_JOURNAL_DIR`, or
  in the team folder notify runs in. With no team at all nothing is
  counted (no one would read it): read the exit code and the log line. A
  send Slack refuses (a bad token, a bot not in the channel) got through,
  so it is not counted either.
- Two things read the count. `tigerharness drive-timer status` prints
  `notify_failures:` and `notify_last_error:` until a send gets through.
  The [board watch](journal.md#board-watch-a-session-follows-up-when-a-task-finishes)
  wakes an open session in the team folder once when three sends in a row
  have failed, and once more when one gets through again, so someone
  hears of it without Slack; with no session open, the next one you open
  does.
- A 2 with a token in `configs/.env` usually means notify ran from another
  directory and found a different file (or none). Set
  `TIGERHARNESS_SLACK_ENV`.
