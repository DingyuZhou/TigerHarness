# A team on ChatGPT (Codex)

A team needs one AI plan. This page sets one up on a ChatGPT plan, with
OpenAI's Codex, from nothing to a first finished task. No Claude account and no
Claude Code is needed. On a Claude plan, follow the [README](../README.md)
instead. To have just one teammate of a Claude team on Codex, see
[teammate-on-codex.md](teammate-on-codex.md).

**What is different on Codex.** A team there has no sessions on your phone, no
workers (chats that take one task after another), no chat that wakes up when a
task finishes, and no web pages in unattended work: a task that needs one asks
you. You see what a job used in tokens at most, not in money. The rest works the
same: the task list, the timer, the guard, the teammates and their notebooks,
Slack.

You need a Linux computer with systemd, a paid ChatGPT plan, `git`,
[`uv`](https://docs.astral.sh/uv/) and the
[Codex CLI](https://github.com/openai/codex). Put your own names in place of the
page's: the folder `~/teams`, the team `tigers`, the teammate `chief` and the
project `~/code/website` (a folder that is there already). In a Mac's Linux machine
it is not: `limactl copy -r ~/code/website team:`, typed on the Mac, puts a copy
into the machine, as `~/website`.

Does `git config --get-regexp '^user'` show your name and address? Then leave them.
If not, tell git who you are, or it refuses the team's commits:

```bash
git config --global user.name "Kim Example"
git config --global user.email "kim@example.com"
```

**Check:** `git config user.email` prints the address. (GitHub has one that hides
yours: Settings, Emails, `...@users.noreply.github.com`.)

## 1. Sign in

```bash
codex login          # choose "Sign in with ChatGPT"; no browser here? add --device-auth
codex login status
```

With `--device-auth`, first allow device code login in ChatGPT's security settings
(at a company, its admin does).

**Check:** it says that you are logged in using ChatGPT.

**Two things stop unattended work, on purpose,** since it would cost you more
than the plan: an API key (in Codex's login, or set as `OPENAI_API_KEY` or
`CODEX_API_KEY`), and credits bought on the ChatGPT account, which Codex goes on
to spend when the plan is used up. With either, step 4 refuses too, and you can
work with the team in chats only.

## 2. Install TigerHarness

```bash
uv tool install --force 'tigerharness[all]>=0.9'
uv tool update-shell
export PATH="$HOME/.local/bin:$PATH"
```

**Do other teams on this computer have an install of their own** (`uv run
tigerharness`)? Then give this one its own too, in place of the above: [one
install per teams folder](reference.md#install-options), in a new folder that
holds none of those teams (`~/codex-teams`, say; put it for `~/teams` below), with
`uv add 'tigerharness[all]>=0.9'`,
and put `uv run` before each `tigerharness` below. The command above would take
the place of theirs.

**Check:** `tigerharness init --help | grep no-trust` prints a line.

## 3. Create the team

```bash
mkdir -p ~/teams && cd ~/teams
tigerharness init --team tigers --persona chief --vendor chatgpt \
    --goal "Keep our website fast and up to date" \
    --project ~/code/website --no-drive-timer --yes
```

No project yet? Leave `--project` out and set it later, in
`configs/repos.yaml`.

**Check:** near its top it says `Codex now runs the team's guard in the chats you open in
this folder`. If it says `Codex was not told to trust the team's guard`, the
line gives the reason; put it right and run
`tigerharness init --refresh --team-dir ~/teams/tigers`. `Codex does not list it`
mostly means that hooks are switched off in your Codex: `codex features list`
shows it, and `codex features enable hooks` switches them on, your other hooks
too. A `.codex/config.toml` in the team's folder can switch them off as well.

Leave its "Next steps": this page goes on with them. A typo in the goal or the
project? The team is there already, so change `charter/README.md` or
`configs/repos.yaml` in it rather than running this again.

Then run `nano ~/teams/tigers/charter/README.md` (Ctrl-O and Enter save, Ctrl-X
leaves). Every teammate reads that file first: fill in what is marked `TODO`, what
the team does not own.

## 4. Test Codex once

The guard is what stops risky commands when nobody watches. So no job starts by
itself until TigerHarness has seen the guard work with your version of Codex:

```bash
tigerharness vendor test codex
```

It takes a minute or two and a little of your plan, and asks first.

**Check:** its last line starts with `Passed`. If it says `NOT passed`, no job
starts by itself. Run it once more; if it fails again,
[tell us](https://github.com/DingyuZhou/TigerHarness/issues) what it printed.
`refused` means an API key or credits: see step 1.

After an update of Codex, run it again. Until then the team's unattended work
waits; `tigerharness drive-timer status` says so, and a Slack message, once you
set up Slack.

## 5. Turn on the timer, and give it a task

The timer starts a job for each task on the list. The job does not ask you
before each step: the guard refuses risky git commands and edits outside the
team's and the project's folders, but it is a seat belt, not a wall
([security.md](security.md)).

```bash
cd ~/teams/tigers
tigerharness drive-timer install
cat > /tmp/hello.md << 'EOF'
# Say hello

Read charter/README.md and list the team's folder. Then write
knowledge/hello.md: five short lines that tell a new teammate which file
to open for what, starting with the charter.
EOF
tigerharness journal new --prd /tmp/hello.md
```

To let it work while you are logged out, run `sudo loginctl enable-linger $USER`
once.

**Check:** after a few minutes `tigerharness journal list` shows the task as
`done` (or `No active tasks`, once it is filed away), and
`cat knowledge/hello.md` shows the five lines. If not,
`tigerharness drive-timer status` says what it waits for.

## Every day

- **Hand over work:** `cd ~/teams/tigers && codex` (in a new window on a Mac,
  `limactl shell team` first), and say `Queue a task: ...`.
  The first time, Codex asks whether you trust the folder: say yes, or it
  loads neither the guard nor the teammates there.
- **To work a task in a chat yourself,** start it with
  `codex --sandbox danger-full-access`: inside Codex's own sandbox the task list
  cannot see who holds a task, so it refuses. Codex may then run commands without
  asking you, and the guard is what stands in its way.
- **To hear when a task needs you,** set up Slack
  ([README, step 8](../README.md#step-8-extra-slack-messages)). Without it, look
  with `tigerharness journal sweep`.
- **What the guard changes in your chats** in this folder: where it would ask
  you, Codex has no way to ask, so the answer is no, and you can do that step in
  a terminal. Tools of your own MCP servers are refused there too.
- **How much of the plan it takes:** unattended work waits when 75% of the
  plan's 5-hour or weekly limit is used, or at your own numbers
  (`tigerharness journal usage`).
- **One job at a time:** two Codex jobs must not share one login, so a higher
  `tigerharness journal parallel` gains nothing. For the same reason
  `tigerharness ask codex` waits, up to 5 minutes, for a job that runs. A chat you
  open yourself is not counted.
- **Which model a job uses, and how long it thinks:** the one that the
  teammate's file names (`model:`), else Codex's default model, at
  that model's own effort; its sub-agents run on the same one unless the job picks
  another. What your `~/.codex/config.toml` says counts in your chats and in
  `tigerharness ask codex`, not in jobs. To choose another model for the team's
  jobs:

  ```bash
  cd ~/teams/tigers
  codex debug models | grep -o '"slug":"[^"]*"\|"default_reasoning_level":"[^"]*"'  # each model, then its effort
  tigerharness drive-timer install --model gpt-6.2-sol
  ```

  `--model none` goes back to the default. TigerHarness has no setting for the
  effort: take a model whose own one suits the work. On 2026-12-26 the list
  said `medium` for `gpt-6.2-sol` and `low` for the default model,
  `gpt-6.3-astra`.
- **On a small plan** a few long jobs use up the 5-hour limit. Give a task one
  small thing to do, and ask it to write down what it has as it goes. A job that
  the limit stops goes on by itself after the reset, but it has used one of the
  task's 5 tries. `tigerharness journal new --prd <file> --max-sessions 10` gives
  a task more of them.
- **`--max-turns` and `--max-budget-usd`** of `drive-timer install` do nothing:
  Codex has no such limits.
- **After an update of TigerHarness,** and on a new clone of the team's folder:
  `tigerharness init --refresh --team-dir ~/teams/tigers`.

The README's ["Use it every day"](../README.md#use-it-every-day) holds too, with
`codex` for `claude` in what you open, but for the phone and the chat that wakes
up. The timer is called `claude-drive-tigers.timer` on Codex too.

## The files Codex reads

Beside what [every team has](new-team-setup.md#what-init-creates):

| File | What it does |
|---|---|
| `.codex/hooks.json` | runs the guard before every step of a chat. It names this computer's folders, so git ignores it |
| `.codex/agents/<Name>.toml` | lets a chat start a teammate by name. It points to `.claude/agents/<Name>.md`, which is the teammate; edit that one. A `model:` there other than `inherit` (one of Codex's, `gpt-5.6-luna` say) is the teammate's model when a chat starts it: run `tigerharness init --refresh --team-dir ~/teams/tigers` after you change it. A model of Claude's there is passed over |

Codex runs a hook only after your yes. `init` gives it that yes in your own
Codex settings (`~/.codex/config.toml`), for this hook alone: a hook that
somebody changes is not trusted any more. Switch it off in Codex, and it stays
off. `init --no-trust` leaves your settings alone, at later refreshes too (it
leaves a file, `.codex/no-trust`; delete that to change your mind); Codex then
asks you about the hook in a chat.

A file you edit yourself stays as you left it, and `init --refresh` says so. But
no job starts by itself while `.codex/hooks.json` holds something else.

Codex reads the first 32 KiB of `AGENTS.md` and leaves the rest out without a
word; `init --refresh` tells you when yours is longer. A line there that is `@`
and a path is not loaded by Codex, so the file tells its sessions to read it.

**A team that was on Claude:** set `default_vendor: chatgpt` in
`configs/personas.yaml`, run `tigerharness init --refresh --team-dir
~/teams/tigers`, then step 4. The refresh also has the timer start Codex, if the
team has one; a model or a limit you gave it for Claude goes. The files for Claude
Code stay and do no harm.

**A team that said `chatgpt` before:** up to version 0.8.0 its unattended work
still ran on Claude. From 0.9 on it is Codex's, so it waits until you
did the same (the refresh, then step 4). To keep it on Claude, set
`default_vendor: claude`.
