# TigerHarness

[![PyPI](https://img.shields.io/pypi/v/tigerharness.svg)](https://pypi.org/project/tigerharness/)
[![Python](https://img.shields.io/pypi/pyversions/tigerharness.svg)](https://pypi.org/project/tigerharness/)
[![License](https://img.shields.io/pypi/l/tigerharness.svg)](https://github.com/DingyuZhou/TigerHarness/blob/main/LICENSE)

## Build your dream AI team, and put it to work

Name your teammates after your favorite anime or TV show, give each one a
role, and hand them your to-do list. They plan, build, test each other's work,
and message you when they need you. On Claude, you can lead them from your
phone.

> **Our own team is Shohoku**, from the basketball anime *Slam Dunk*. Rukawa
> builds it, Sakuragi tries to break it, Akagi has the last word, and Coach
> Anzai talks to the boss.
>
> **TigerHarness is built by this team, led by one person, mostly from a
> phone.** One afternoon that person asked in a chat whether one teammate could
> always run on another AI. The same evening it was built, tested and in use.

- **Different AIs that check each other.** Claude builds and ChatGPT's Codex
  tests: as [one teammate in your team](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/teammate-on-codex.md),
  or as [a team of its own](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/codex-team.md).
  On its first day, our Codex team found seven real bugs that Claude's own
  reviews had missed. (For both AIs you need both plans.)
- **Your AI lives apart from your real work.** Give it [a virtual
  machine](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/add-a-computer.md#a-teams-computer)
  of its own, separate from your dev, QA and production environments: it sees no
  file of your computer, and has no sign-in to those environments unless you give
  it one. *For example:* it tests your website in the real Chrome or Safari on
  your Mac, through [the test
  bridge](https://github.com/DingyuZhou/TigerHarness/blob/main/test-bridge/README.md).
  The site runs on the Mac, its settings and its database stay there, new code
  runs only after your yes, and you go on working meanwhile.
- **A whole team for one monthly subscription.** It works on the Claude or
  ChatGPT plan you already have. Before each job that runs by itself, it checks
  that the job uses your plan and not a pay-per-use key. Made for personal
  projects and small teams.
- **One plan, several teams.** Let a side project stop once 25% of the plan is
  used, and your main team at 75%. A team that reaches its limit stops at a safe
  point, and goes on by itself after the reset.
- **Nobody checks their own work.** Another teammate, who did not write it,
  tries to break it first.
- **It works while you sleep, and nothing gets lost.** Tasks wait in a list. After
  a crash or a closed window, the next session reads the log and goes on. Each
  teammate keeps a notebook of what it learned.
- **It is yours.** Free, open source, plain files. Change the AI, and your team,
  its tasks and its notes stay: the new AI reads what the old one wrote.

You need a Linux computer (or a small Linux machine on your Mac, which one
command sets up) and a paid Claude or ChatGPT plan.

*On our list next: AI models that run on your own computer, and teams on several
computers that work together through GitHub. (We already build TigerHarness that
second way.)*

---

TigerHarness sits around [Claude Code](https://code.claude.com/docs) or
[Codex](https://github.com/openai/codex). You write down what you want. The team
picks it up, whether or not you are at the keyboard, and tells you when it is
done or needs you.

**Want it set up?** You need a Linux computer. (On a Mac, first make a small
Linux machine in it, whichever plan you have: only steps 1 and 2 of [A team's
computer](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/add-a-computer.md#a-teams-computer).
Then go on here, inside that machine, without the `team-connect` it speaks of. A
new window of the Mac's Terminal is the Mac again: type `limactl shell team` there
first, and you are back in.)

**On a ChatGPT plan?** Follow [its own
page](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/codex-team.md):
you need no Claude account, and nothing of the setup below.

**On a Claude plan, let an AI do it.**
No Claude Code yet? (The machine on a Mac has it.) Run
`curl -fsSL https://claude.ai/install.sh | bash` in a terminal (no `curl`?
`sudo apt install curl` first), then open a new one. Type `claude`, sign in (open
the link it shows in any browser, the Mac's too, and paste back the code), and
paste this. (`claude` not found? Sign out of the computer and in again.)

> Set up TigerHarness for me. Use curl to save
> https://raw.githubusercontent.com/DingyuZhou/TigerHarness/main/README.md
> to a file, and read the whole file. Follow its "Set it up" part one step at
> a time, and stop to ask me whenever a step says to.

This page has three parts: **why use it**, **set it up**, and **use it every
day**.

---

# Why use it

Claude Code is already very good at one job in one sitting. The trouble is
everything around the sitting:

| With Claude Code alone | With TigerHarness |
|---|---|
| Work stops when you close the window. | Tasks wait in a queue on disk. A timer starts the next one, day or night. |
| If a session crashes, you work out where it was. | Each task keeps a log. The next session reads it and goes on from there. |
| The AI that wrote the code also says the code is fine. | A second teammate, who did not write it, tries to break it first. Codex can give an outside opinion too. |
| You explain the same things again next week. | Each teammate keeps a notebook of what it learned, and starts the next job with it. |
| It needs you there to say yes or no. | You set the rules once, and a guard watches for the riskiest mistakes. A real question waits for you, and other work goes on. |
| A long job can use up the Claude plan you need for yourself. | You pick a number, say 30% of the plan's 5-hour limit. Once the plan is used that far, by you or the team, work that runs by itself finishes its step and waits until the limit resets. (If Claude Code cannot say how much is used, it does not wait; Slack, or `tigerharness drive-timer status`, tells you why.) |
| Two projects on one plan get in each other's way. | Give each team its hours, such as only at night. Outside them it starts nothing new, and a task still at work stops at a safe point and goes on when they begin again. |
| You have to sit at the computer. | Start, check and steer work from your phone, and get a Slack message when something needs you. |

It is deliberately thin: files in a folder and one command, with no required
dependencies. The model does the thinking.

## Real examples

These come from the team that builds TigerHarness, using it on itself in
December 2026.

- **Eight tasks in under twelve hours.** The timer ran ten sessions and
  finished all eight. For each, one teammate built it and another tried to
  break it, 22 rounds in all. The test suite grew from 2,725 tests to 3,494,
  and still ran every line of the code. Merging stayed with the human.
- **A dead session nobody had to rescue.** One of those ten sessions ended in
  the middle of its task. The next one saw that it was gone, read its log,
  carried on, and finished an hour later.
- **The reviewer who had not written it.** A new feature had passed all its
  tests and two rounds of attack. Then a third teammate, given only the
  request and the code, found that upgrading could kill a session in the
  middle of its work. It was fixed before anyone installed it.
- **A second opinion from another company's AI.** Claude wrote a command
  that moves the team's notes. Codex reviewed it and found that a full disk
  could leave a notebook cut short, and that the command could be led into
  writing outside the team's folder. Both were fixed.
- **A lesson learned once.** The team measured two ways to review the same
  code. The leaner one took 18 steps in place of 68, and found a serious bug
  that the first had missed. It went into the team's instructions, and later
  sessions start with it.
- **Keeping part of the plan for yourself.** One week the person needed their
  Claude plan for other work too, and said so in one chat message. The team's
  unattended work was then set to wait at 30% of the 5-hour limit or 40% of
  the weekly one, and to go on by itself after the reset. The numbers count
  the whole plan, your own use included, and a chat you opened is never
  stopped.

## Is it for you?

**Yes**, if you have a paid Claude or ChatGPT plan, a Linux computer, and more work
than you want to sit and watch. **No need**, if you mostly ask one-off
questions: plain Claude Code does that well.

TigerHarness is free (MIT license). The work runs on your Claude
subscription: before an unattended session starts, TigerHarness checks that
it will not bill you per use. As long as Claude Code can say how much of your
plan is used, unattended work pauses at 75% of either limit (5-hour or
weekly), or at the numbers you choose.

---

# Set it up

These steps are for a Claude plan. (On a ChatGPT plan, follow [its own
page](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/codex-team.md)
instead.) Steps 0 to 5 give you a working team. Steps 6 to 9 are extras you can
add at any time.

## If you are the AI doing the setup

- **You run the commands.** The person does only what is marked **👤 Ask the
  person**. Tell them exactly what is written there, in plain words, and
  wait.
- **One step at a time.** Run the step, then its check. Do not go on until
  the check passes. If it fails, use the step's "If not" list. If that does
  not help, show the person the error and stop.
- **Swap in their names.** The examples use the folder `~/teams`, the team
  `tigers` and the teammate `chief`. Use the answers from step 0.
- **Start each block from the right place.** Your shell may forget its folder:
  keep the `cd` at the start of each block. If a program you just installed is
  "not found", add `export PATH="$HOME/.local/bin:$PATH"` in front of that block.
- **Some things need their own terminal:** anything that asks for a
  password, a sign-in or a yes. You cannot do those for them.
- **Run `hostname`. Is it `lima-team`?** Then this is a Linux machine on their
  Mac, and a new terminal is the Mac: have them type `limactl shell team` there
  first. Only to bring in a project that is on the Mac, they stay on the Mac:
  `limactl copy -r ~/code/website team:` makes a copy in here, `~/website`. The
  team works on that copy; the Mac's folder does not change.
- **Keep secrets out of the chat.** Never ask them to paste a token to you,
  and do not repeat their email or account details.
- **Do not install anything, or turn on an extra, that they have not agreed
  to.**

## Step 0. Agree on the choices

**👤 Ask the person**, all at once (a "you pick" means the default):

| Question | Default |
|---|---|
| Which folder should hold your teams? | `~/teams` |
| What is the team's name? (one word, lower case) | `tigers` |
| What is the first teammate's name? (one word) | `chief` |
| In one sentence, what is the team for? | (none: ask) |
| Which project folder should it work on? (best a git one: the team then works on a branch of its own) | none yet |
| Do you want any extras now: unattended work, phone, Slack, Codex? | later |

## Step 1. Check the computer

```bash
uname -s
claude --version
claude auth status | grep -oE '"(loggedIn|authMethod)": *[^,}]*'
uv --version
git --version
git config --get-regexp '^user'
python3 --version
systemctl --user show-environment > /dev/null && echo "systemd ok"
```

| Command | Good | If not |
|---|---|---|
| `uname -s` | `Linux` | Stop here. It runs only on Linux. On a Mac, see "Want it set up?" above. Linux inside Windows, WSL 2, has not been tested. |
| `claude --version` | a version | Ask, then install it: see below. |
| `claude auth status ...` | `"loggedIn": true` and `"authMethod": "claude.ai"` | **👤 Ask the person:** "Open a new terminal, run `claude auth login` and sign in with your Claude account. You need a paid plan." |
| `uv --version` | a version | Ask, then install it: see below. |
| `git --version` | a version | **👤 Ask the person** to install it: `sudo apt install git`, or their system's way. |
| `git config ...` | `user.name` and `user.email` | Git refuses commits without them. **👤 Ask the person** which name and e-mail address their commits should show (GitHub has one that hides theirs: Settings, Emails, `...@users.noreply.github.com`), then set what is missing: see below. |
| `python3 --version` | 3.9 or newer | **👤 Ask the person** to install it: `sudo apt install python3`, or their system's way. The safety guard needs it, and without it guards nothing. |
| the last line | `systemd ok` | Go on, but skip steps 6 and 7. |

To install Claude Code, and to install uv:

```bash
curl -fsSL https://claude.ai/install.sh | bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

To tell git who commits (with their own two; leave out a line whose value git
showed above, or it is overwritten):

```bash
git config --global user.name "Kim Example"
git config --global user.email "kim@example.com"
```

## Step 2. Install TigerHarness

```bash
uv tool install --force 'tigerharness[all]>=0.9'
uv tool update-shell
export PATH="$HOME/.local/bin:$PATH"
tigerharness --help
```

(The second line lets the person's own new terminals find `tigerharness`, the
third this shell.)

**Good:** a list of commands that includes `drive-timer`.

**If not:**

- *It complains about the Python version, or `tigerharness --version` names an
  older version than the one at the top of this page*: versions after 0.10.0
  need Python 3.12 or newer. With an older Python, `uv` takes the last version
  that fits it, and does not say so. Run the first line again with `--python
  3.12` after `install`: `uv` gets that Python by itself.
- *There is no `drive-timer` in the list*: an older `tigerharness` comes first
  on the PATH. `which -a tigerharness` shows them all.

## Step 3. Create the team

```bash
mkdir -p ~/teams && cd ~/teams
tigerharness init --team tigers --persona chief \
    --goal "Keep our website fast and up to date" \
    --no-remote-control --no-drive-timer --yes
ls -a tigers tigers/configs
```

Ignore the hints and next steps that `init` prints: the steps below cover them.

**Good:** `tigers` has `.claude`, `AGENTS.md` and `charter`, and
`tigers/configs` has `personas.yaml`, `repos.yaml` and `.env`.

**If not:**

- *`persona 'chief' already exists`*: the team is already there. Go on.
- *A `tigers` folder inside `tigers`*: the command ran in the wrong folder.
  **👤 Ask the person** before deleting the inner one, then run it again.

## Step 4. Tell the team about its work

Edit two files in `~/teams/tigers`:

1. **`configs/repos.yaml`**: one line has `project:` in it. Replace that
   whole line with the full path of the project folder, starting at the left
   edge: `project: /home/me/code/website`. Teammates may edit only the
   team's folder and the folders named here. No project yet? Make sure the
   line starts with `#`.
2. **`charter/README.md`**: every teammate reads this first. It has three
   `TODO`s: the project the team owns, what it does not own, and the project
   folder it may change (the same folder as above). **👤 Ask the person:**
   "What should the team take care of? What should it leave alone? The team
   will follow this, but it is an instruction, not a lock."

```bash
cd ~/teams/tigers
grep -c TODO charter/README.md
grep 'project:' configs/repos.yaml
```

**Good:** the first prints `0`; the second shows the project's path, or
still starts with `#` when there is no project yet.

## Step 5. Do the first task together

Put a small task in the queue:

```bash
cd ~/teams/tigers
brief=$(mktemp)
cat > "$brief" << 'EOF'
# Say hello

Read charter/README.md and list the team's folder. Then write
knowledge/hello.md: five short lines that tell a new teammate which file
to open for what, starting with the charter.
EOF
tigerharness journal new --prd "$brief"
tigerharness journal list
tigerharness journal due; echo "exit $?"
```

**Good:** the list shows "Say hello" as `pending`, and the last line is
`exit 0`.

**If not:** the line above it gives the reason. Tell the person what it says.

- *`exit 255`*: usually, Claude Code is set to bill an API key instead of the
  subscription, or it is not signed in (the line says `not logged in`: back
  to step 1). They need to fix that before going on.
- *`exit 10`*: most of their Claude plan is used up for now, or other teams'
  sessions are running. The task is safely in the queue. They can go on, or
  come back later.
- *A warning that it cannot read the plan's usage* does not matter here.

Now **👤 ask the person**:

> Open a new terminal and run:
>
>     cd ~/teams/tigers && claude
>
> It asks if you trust this folder. Choose *Yes, I trust this folder* with the
> arrow keys, then press Enter (Enter alone may leave). Then type **work the
> journal**. It may ask before it runs things; that is normal. For
> `tigerharness journal` commands, pick the answer that says it won't ask
> again: they touch only the team's to-do list. The task takes a few minutes.
> When it says the task is done, come back here.

```bash
cd ~/teams/tigers
cat knowledge/hello.md
tigerharness journal list
```

**Good:** `hello.md` is there, and the list shows the task as `done` (or
says `No active tasks`, once it has been filed away).

**If not:** *the task is still `pending`*: Claude was probably opened in
another folder. Ask them to try again from `~/teams/tigers`.

**The team now works.** Tell the person, then go on to the extras they chose
in step 0. If they said "later", ask again now.

## Step 6. Extra: work while you are away

The **drive timer** starts queued tasks by itself. It needs `systemd ok`
from step 1 and the folder trust from step 5.

First, a preview. It changes nothing:

```bash
cd ~/teams/tigers
tigerharness drive-timer show
```

**Good:** a long list of settings, and no error.

**👤 Ask the person**, and go on only after a clear yes:

> This lets Claude work on queued tasks without you. It uses your Claude
> plan, and waits when it sees that 75% of either of your limits (5-hour or
> weekly) is used. It does not
> ask before each action. A guard refuses risky git commands, such as a
> force-push, a push to the main branch or to someone else's server, and
> file edits outside your team
> and project folders. It cannot catch everything. Think of it as a seat
> belt: Claude works as you, so a web page or file that misleads it could
> make it do what you can do. Shall I turn it on?

```bash
cd ~/teams/tigers
tigerharness drive-timer install
tigerharness drive-timer status
```

**Good:** `timer:` and `watcher:` both say `active`.

**If not:** the error says what is wrong. If it cannot find
`tigerharness`, add `--tigerharness ~/.local/bin/tigerharness`. More in
[the drive timer](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/drive-timer.md).

**👤 Ask the person** to run this once, so it goes on when they log out:
`sudo loginctl enable-linger $USER`

## Step 7. Extra: your phone

It needs `systemd ok` from step 1 and the folder trust from step 5.

```bash
cd ~/teams/tigers
tigerharness remote-control show       # a preview: changes nothing
tigerharness remote-control install
```

Give it a few seconds, then look:

```bash
systemctl --user status claude-rc-tigers --no-pager
```

**Good:** it says `active (running)`, and the log lines below that show no
error.

**If not:** `journalctl --user -u claude-rc-tigers -n 20` says why.
*"Workspace not trusted"*: the person has not said yes to the folder yet
(step 5). *A sign-in problem*: they run `claude auth login`.

**👤 Ask the person:**

> Open the Claude app on your phone and tap **Code**, or go to
> claude.ai/code. Start a session on this computer, in the `tigers` folder.
> Your Claude account is the key to it, so please turn on two-factor login.

**To have a chat in the app work the queue** as well: do step 6 first (its
question covers this too, and its timer stops a worker that hangs). Then, in
the team's folder, `tigerharness worker install`. The app now also lists
`tigers-worker`: they start a chat there and send `work`, and it takes one task
after another. While it is open, the drive timer starts no task itself.
[More](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/remote-control.md#the-worker-server).

If step 6 did not already cover it, they also run
`sudo loginctl enable-linger $USER` once.

## Step 8. Extra: Slack messages

The team can message you. It cannot read your replies.

**👤 Ask the person:**

> 1. Open https://api.slack.com/apps. Choose **Create New App**, then **From
>    scratch**. Name it `tigers` and pick your workspace.
> 2. On the left, open **OAuth & Permissions**. Under **Bot Token Scopes**,
>    add `chat:write`, `im:write` and `files:write`.
> 3. At the top of that page, choose **Install to Workspace**, then
>    **Allow**. Copy the **Bot User OAuth Token**. It starts with `xoxb-`.
> 4. In Slack, open your own profile, choose the **⋮** menu, then **Copy
>    member ID**. It starts with `U`.
> 5. In a terminal, run `nano ~/teams/tigers/configs/.env`. Put the token after
>    `SLACK_BOT_TOKEN=` and your ID after `SLACK_ALLOWED_USER_IDS=`, in place of
>    the examples. Ctrl-O and Enter save, Ctrl-X leaves. Please do not paste the
>    token here.

```bash
cd ~/teams/tigers
tigerharness notify text "Hello from the team"; echo "exit $?"
```

**Good:** the message arrives, and it prints `Sent to Slack.` and `exit 0`.

**If not:** `exit 1` means Slack refused it, and the line above says why (a
typo in the token, most often). `exit 2` means it found no token or ID, or
only the file's example ones: are you in the team's folder, and is the file
saved?

**To watch unattended work in a channel** as well: the person makes a
channel, types `/invite @tigers` in it, and puts the channel's ID in the
same file as `SLACK_NOTIFY_CHANNEL=`. (The ID starts with `C`; it is at the
bottom of the channel's "About" tab.) The team's routine news goes there too,
so the person's own messages are only those worth an interruption.

## Step 9. Extra: second opinions from Codex

**👤 Ask the person** to install the
[Codex CLI](https://github.com/openai/codex) and run `codex login` with
their ChatGPT account (in a Mac's Linux machine, `codex login --device-auth`;
ChatGPT's security settings must allow device code login first).

```bash
echo "Say hello in five words." | tigerharness ask codex -
```

**Good:** an answer. **If not:** `exit 3` means Codex would bill an API key
instead of the subscription. `exit 1` with `not found on PATH`: Codex is not
installed yet, or not on this shell's PATH.

A teammate can also do all of their work on Codex: [one teammate on
Codex](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/teammate-on-codex.md).

## When you are done

Tell the person which extras are on, and then:

> Your team is ready, and there is nothing more to do now. Next time you want
> something done, open a terminal and run `cd ~/teams/tigers && claude`. Say
> what you want: "Queue a task: ...". Then say "Work the journal". In a git
> project, changes should wait on a branch until you say yes.

(With step 6 on, leave out "Work the journal": the task starts by itself.)

**To undo everything:** `cd ~/teams && tigerharness dismiss` shows what it
will remove and asks twice. Then `uv tool uninstall tigerharness`.

---

# Use it every day

Open Claude in the team's folder (`cd ~/teams/tigers && claude`), or on your
phone, and just say what you want. (On a Mac, type `limactl shell team` first. The
team works only while the Mac is on and awake, and after a restart only once that
line has started the machine again: it asks, press Enter.)

| You want to | Say this | Or type this in the team's folder |
|---|---|---|
| Hand over some work | "Queue a task: make the home page load faster." | `tigerharness journal new --prd brief.md` |
| Start it now | "Work the journal." | (the drive timer does this by itself) |
| See the list | "What's on the board?" | `tigerharness journal list` |
| See what is waiting for you | "Is anything waiting for me?" | `tigerharness journal sweep` |
| Answer a question | "Answer the question on that task: use the blue one." | `tigerharness journal answer <task-id> --say 'use the blue one'` |
| Send a stuck task back to work | "Try that task again." | `tigerharness journal release <task-id>` |
| Pause a task | "Stop that task." | `tigerharness journal stop <task-id>` |
| Let it go on | "Let it go on." | `tigerharness journal resume <task-id>` |
| Drop a task for good | "Drop that task." | `tigerharness journal abort <task-id>` |

**Write a good brief.** Say what you want, why, and how you will know it is
done. Anything you leave out, the team decides or asks.

**What happens to a task.** It starts `pending`. A session claims it, works,
and keeps a log. It ends as `done`, as `blocked` (a person needs to look),
or waiting for your answer. A finished task moves to `journal/done/`, with
its log and notes inside.

**Where the work lands.** In a git project, on a branch named
`work/<date>-<what>`. The task then usually asks: may this go on `main`? Say
"Yes, put it on main, then work the journal." (The team is told to leave `main`
alone. That is an instruction, not a lock.)

**Stopping is safe.** `journal stop` lets the session finish the step it is
on, then pauses the task until you resume it. In a hurry? Add `--now` to end
an unattended session at once. Work already saved to disk stays.

**You hear about it.** With Slack, you get a message when a task is stuck or
needs you. News, such as a task done, goes to the team's Slack channel, or to
you if it has none. In the channel you also see each unattended session as a
thread: its start, an update every ten minutes, and how it ended. And a Claude
session you leave open in the team's folder wakes up when a task finishes, and
checks the result for you.

**Is it running?** `tigerharness drive-timer status` shows the next check,
what is running, and how much of your plan is used.

**Now and then:**

| You want to | Do this |
|---|---|
| Work on two tasks at once | `tigerharness journal parallel 2` |
| Pause unattended work at 70% of either limit (5-hour or weekly), for every team on this computer | `tigerharness drive-timer usage 70` (a team's own numbers, set as below, win) |
| Pause one team's work at 40% of the 5-hour limit and 75% of the weekly one | `tigerharness journal usage --five-hour 40 --weekly 75`, in the team's folder |
| Spread one team's work over the week, or let another team go first | `tigerharness journal usage --daily 10`, in the folder of the team that should step back; the other needs no setting. It then waits once all your teams and chats together have used 10% of the weekly limit on the week's first day, 20% by the second, and so on (`none`: off again) |
| Let one team's unattended work run only at night | `tigerharness journal hours 22:00-07:00`, in the team's folder (`none`: at any time again) |
| Let that team go on now anyway, this once | `tigerharness journal hours --anyway`, in the team's folder |
| Turn unattended work off for a while | `systemctl --user stop claude-drive-tigers.timer` (`start` turns it on) |
| Add a teammate | `cd ~/teams && tigerharness init --team tigers --persona scout --yes` |
| Change what a teammate is like | Edit `.claude/agents/<name>.md` in the team's folder, or ask Claude to and approve the change |
| Give a teammate another model | The `model:` line in `.claude/agents/<name>.md`. [Which AI and which model each teammate uses](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/native-personas.md#which-model-a-persona-uses) |
| Update | `uv tool upgrade tigerharness`, then `tigerharness init --refresh` in the team's folder. Then open new chats. (If `uv` says that the version is pinned, use `uv tool install --force 'tigerharness[all]>=0.9'` in place of the first command. [The upgrade guide](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/upgrading.md) has more; from 0.6 or 0.7, read it first.) |

**Keep the team in git.** Its notebooks and charter are worth a history: run
`git init` in the team's folder. Secrets are already ignored.

---

# Learn more

| About | Read |
|---|---|
| Every doc, sorted by question | [docs index](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/INDEX.md) |
| Commands, settings, other ways to install | [reference](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/reference.md) |
| Each setup step in full detail | [new team setup](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/new-team-setup.md) |
| The queue | [the journal](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/journal.md) |
| Unattended work | [the drive timer](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/drive-timer.md) |
| Your phone | [Remote Control](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/remote-control.md) |
| Teammates and their notebooks | [personas](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/native-personas.md) |
| Moving from an older version, and what is new | [upgrading](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/upgrading.md), [release notes](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/release-notes.md) |
| What it guards, what it leaves to you, reporting a vulnerability | [security](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/security.md) |
| Found a bug? `tigerharness report` prints a link to a filled-in issue, or tells the team on your computer that takes reports | [reference](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/reference.md#commands) |
| A team's files, as `init` writes them | [example team](https://github.com/DingyuZhou/TigerHarness/tree/main/examples/tigers) |
| Helping build it | [contributing](https://github.com/DingyuZhou/TigerHarness/blob/main/CONTRIBUTING.md) |

MIT license.
