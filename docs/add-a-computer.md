# Add a computer

How to make a second computer work on TigerHarness as a **helper**, from start to
finish. Each step ends with a check. The design is
[ADR 0015](adr/0015-several-computers-through-github.md).

How it works: the **lead** (the Operator's main computer, which holds the team's
task board) posts a **work order** in a GitHub issue. The helper's Claude Code
session waits for it, takes it, and answers it with a pull request to `develop`.
Only the lead lands work.

The helper works while nobody watches, so it gets a computer of its own. The
usual way is a virtual machine: [on a Mac](#on-a-mac), or
[at AWS or Google, or on any Ubuntu computer](#aws-google-cloud-or-any-ubuntu-computer).
On any other system, follow the steps [by hand](#by-hand).

## On a Mac

You need [Homebrew](https://brew.sh), and a GitHub account for the helper that
**cannot write to the project** (not the Operator's own). `Kim` below is the
helper's name: choose yours, of letters, digits, `-` and `_`, but not `any` or
`lead`.

1. **Make the machine.** In the Mac's Terminal; it takes about a minute on a
   fast connection, longer on a slow one (it downloads Ubuntu and the programs):

   ```sh
   brew install lima
   limactl start -y --timeout 30m --name helper https://raw.githubusercontent.com/DingyuZhou/TigerHarness/main/computer/lima.yaml
   ```

   It sits at `Boot scripts to be finished` for most of that time, then says
   `READY`. It says `template requires Lima version`? Run `brew upgrade lima`,
   then the second line again. Stopped halfway, or the network was away?
   `limactl start --timeout 30m helper` goes on from there.

2. **Open it:**

   ```sh
   limactl shell helper
   ```

   **Check:** its first line is `This computer is ready for a helper.` If not,
   it says where the setup stopped, and the line that runs it again.

3. **Connect it.** In the machine:

   ```sh
   helper-connect Kim
   ```

   - It shows a link to sign in to Claude: open it on the Mac, sign in to the
     Claude account whose plan the helper uses, and paste the code it gives you.
   - It shows a code for GitHub: open `https://github.com/login/device` in a
     **private window**, sign in as the **helper's** account, type the code, and
     follow the page's buttons to **Authorize**.
   - It asks three questions. The first: is this machine the helper's alone? It
     is: `y`. The second, for a helper of TigerHarness itself: may it keep itself
     current? Your choice: [what it means](#it-can-keep-itself-current). The
     last, `Write this to ...?`: `y`, if what it shows is right.
     Look at whose orders count: the helper does what they ask, on your Claude
     plan. It is the project's owner on GitHub (here TigerHarness's maintainer)
     unless you add `--trust LOGIN`.

   **Check:** it ends with `Connected.` and two lines to run. If not, run it
   again: it goes on from there.

4. **Tell the lead.** Run the first of those two lines on the lead's computer, in
   the team's folder, and answer `y`.

5. **Start the helper.** The second line, in the machine:

   ```sh
   helper-up
   ```

   The first time, Claude Code asks a few things: which colors you like, maybe
   the sign-in once more, and whether to trust the folder (yes). If it says auto
   mode is not available, type `/exit`, then start it with `helper-up --ask`: it
   then asks you before steps it may not take alone.

   Then [pick its model and effort](#pick-its-model-and-effort), in the same
   window.

   **Check:** its last line says `Waiting for work orders.` Then give it the
   test order at the end of [step 8](#8-start-the-loop).

Close the window whenever you like: the helper goes on. To look at it again, or
to bring it back after the Mac or the machine restarted, one line in the Mac's
Terminal:

```sh
limactl shell --start helper helper-up
```

- The helper works only while the Mac is on and awake.
- To start the machine whenever you sign in to the Mac: `limactl autostart
  enable helper`. The helper in it still wants the line above.
- To start over: `limactl delete --force helper` deletes the machine and all that
  is in it; then do the steps again. The helper's fork on GitHub stays.
- A helper for another project than TigerHarness is not ready yet. The skill
  that waits for work orders, `helper-loop`, is in TigerHarness's own repository
  only, so in a clone of another project the helper would be set up and then
  have no loop to start.
- To bring it up to date, end it first (`/exit`), then one line in the machine:
  see [To bring it up to date](#to-bring-it-up-to-date).

- Usage lines, hours, and what to do when something goes wrong: the parts after
  [step 8](#8-start-the-loop). Run their lines in the machine, in the
  `TigerHarness` folder. This is a Linux helper: it gets the orders that name it
  ([step 7](#7-tell-the-lead-about-this-helper)).

**What it can reach.** No folder, sign-in or open port of the Mac, nor the
programs that serve the Mac alone. It does reach the internet and, like any
device on your Wi-Fi, the other devices at home and what the Mac shares with
them: on a Mac with private files, leave File Sharing and Remote Login off
(System Settings, General, Sharing).

### To bring it up to date

A helper updates itself only where the person at that computer
[allowed it](#it-can-keep-itself-current), and nobody can do it from afar: its
program holds it to its rules, so that person decides who changes it. Without
that, or to have the newest at once, update it yourself. On the
lead's computer, `tigerharness helpers status` says what each helper runs and
when an update is worth doing.

End the helper first (`/exit` in its session). Then, in the machine (or, on a
computer set up [by hand](#by-hand), in a terminal of the helper's login):

```sh
cd ~/TigerHarness && tigerharness helper update --all
```

It installs the newest program, checks git's files in the clone and brings the
clone to the project's `develop`, does the setup again, and starts the helper.
What you answered before stands: setup asks only what is new, or when it would
write a file otherwise than it is now, and shows the difference (`y` if that is
right). With nothing changed it says so in one line. `tigerharness helper setup
--again --ask-again` puts every question again. At
the first step that fails it stops and says what to do; to run it again is
always safe. While the helper waits for work, or an order is in progress, it
refuses, and nothing is changed. On a computer set up by hand it cannot see every
open session, so end the helper's first. It starts the helper in auto mode: if
yours needs `--ask`, `/exit`, then start it as you did before.

**It says `unrecognized arguments: --all`, or `invalid choice: 'update'`?** The program is from before
2026-12-30. Run this line once, then the one above:

```sh
uv tool install --no-config --reinstall 'tigerharness[all] @ git+https://github.com/DingyuZhou/TigerHarness@develop'
```

**The update says `does not satisfy Python>=3.12`?** The program here runs on Python 3.11,
which versions after 0.10.0 do not take. Nothing was changed. Run the line above
once with `--python 3.12` after `install`; updates then keep to that Python.

**When is it worth doing?** When a file that the helper's own commands are made
of changed since its install, or one in the clone that the sandbox keeps a
session from writing (all under `.claude/`, and the like): until the update, its
sessions follow the older ones. Other landings ask for none: each order gets the
project's newest files by itself, but those.

### It can keep itself current

A helper of TigerHarness itself can do the above alone, on Linux (the machine above
is one; on a Mac by hand it cannot, and is not asked). Setup asks once whether it
may; a helper set up before 2026-12-30 is asked at its next setup, and nothing
changes until then. **What a yes means:** the project's `main` may change the program that
guards this helper, and the clone's rules and skills, with nobody looking here.
Whoever merges into it decides what runs on this login, outside the sandbox, six
hours later, once its checks on GitHub are all green. In a terminal, in the clone:

```sh
tigerharness helper renew        # may it, what runs now, and the log's end
tigerharness helper renew off    # no longer, from this moment on
tigerharness helper renew on     # from the next `tigerharness helper start`
```

While the helper waits for work, it looks at GitHub at most every half hour. When
something that a helper runs (the list under "When is it worth doing?" above) was
merged into `main`, every check of that commit ended in success, and the helper has
known it for six hours, it ends the waiting session, installs exactly that commit, with the libraries it names, brings the clone to it, does the setup as you
answered it, tries the new program, and starts the session again with the options you
gave `tigerharness helper start`. That is a new conversation; `/resume` in it finds
the old one.

- **Never in the middle of something:** not while any order is in progress or
  offered, at a usage line, while the notebook's copy is held, or when the session
  did anything in the last five minutes, such as talk with you.
- **Not beside another sandboxed session on this login,** another project's helper
  included, or [a second one of this helper](#several-orders-at-once), whether that
  one works or waits: end it, or run
  `tigerharness helper update --all` yourself. The log names the process.
- **When the new program fails** (it does not install, does not start, or its wait
  refuses), the one from before comes back and starts, that commit is not tried
  again, and `tigerharness helpers status` on the lead's computer says so.
- **When it cannot be fetched or built** (the network is away, `uv` is older than
  0.13), nothing is changed, and the log says why. It is tried again after six hours;
  the third time in vain, the lead is told and that commit is left. After an update of
  `uv`, start the helper again.
- **A commit taken back on `main`** is not installed: `main`'s own newest must still
  hold the whole program, and the rules and skills, as that commit does.
- **Each one is told** in the lead's log channel, one that failed too, and
  `tigerharness helper renew` shows the last ones here. You get a message only when a
  helper could neither finish one nor go back.
- **It only goes forward.** After a `tigerharness helper update --all`, which takes
  `develop`'s newest, it waits until `main` holds that too.
- **The log** is `renew.log` in `~/.local/state/tigerharness/`: when, from which
  commit to which, and why not.
- It needs a helper started in a terminal with `tigerharness helper start`
  (`helper-up` does that). Started before you said yes, end it and start it again.
- What you change for that session only, such as `/effort max`, is not kept: give it
  to `tigerharness helper start` instead. [The model and the
  effort](#pick-its-model-and-effort) you picked stay.

## Change it to fit you

- **Size.** 4 cores, 8 GB of memory and a 40 GB disk, unless you add others to
  step 1's `limactl start` line: `--cpus 6 --memory 12 --disk 80`. What that
  carries: [Several orders at once](#several-orders-at-once).
- **More Ubuntu packages:** add `--param packages="jq postgresql"`.
- **See a web page the machine serves:** add `--port-forward
  3000:3000,static=true`, and its port 3000 opens on the Mac as
  `http://127.0.0.1:3000`. Only the Mac itself can open it, not other devices,
  and it gives the machine no way into the Mac. No port is passed through unless
  you list it. For a machine you have already:
  [see the project's web page](#see-the-projects-web-page).
- **All of these, and a script of your own:** a file of yours that builds on ours.
  For example, a browser for tests:

  ```yaml
  # my-computer.yaml
  base: https://raw.githubusercontent.com/DingyuZhou/TigerHarness/main/computer/lima.yaml
  cpus: 6
  memory: 12GiB
  param:
    packages: libatomic1
  portForwards:
  - guestPort: 3000
    hostPort: 3000
    static: true
  provision:
  - mode: user
    file: my-setup.sh
  ```

  ```sh
  #!/bin/bash
  # my-setup.sh, beside it: runs last, at every start of the machine
  set -e
  [ -e ~/.browser-is-there ] || ~/.local/bin/uvx playwright install --with-deps chromium
  touch ~/.browser-is-there
  ```

  Then step 1's line with your file in place of the address:
  `limactl start -y --timeout 30m --name helper my-computer.yaml`.

These are for a new machine. Sizes also change later: `limactl stop helper`,
then `limactl edit --cpus 6 --memory 12 helper`.

**Windows:** Lima runs there only as an experiment, and not with this file. Use a
cloud machine, or an Ubuntu computer.

## A team's computer

The same kind of machine, for a whole team that works on a project of yours, on a
Claude plan or a ChatGPT plan. You need [Homebrew](https://brew.sh).
`my-company/website` below stands for your project, and `tigers` for the team's
name.

1. **Make the machine.** In the Mac's Terminal:

   ```sh
   brew install lima
   limactl start -y --timeout 30m --name team --param role=team --port-forward 3000:3000,static=true https://raw.githubusercontent.com/DingyuZhou/TigerHarness/main/computer/lima.yaml
   ```

   `--port-forward` lets you see the project's web page on the Mac
   ([below](#see-the-projects-web-page)); leave it out if there is none.
   The second line takes a minute or more, and says `READY` at the end. If not,
   the end of step 1 under [On a Mac](#on-a-mac) says what to do, with `team` for
   `helper` (the rest there is for a helper, not for you).

2. **Open it:** `limactl shell team`

   **Check:** its first line is `This computer is ready for a team.`

   **On a ChatGPT plan?** Go on, inside the machine, with
   [codex-team.md](codex-team.md), and skip steps 3 and 4. Two things that page
   counts on are not in the machine yet: Codex (`curl -fsSL
   https://chatgpt.com/codex/install.sh | sh`), and your project, since the
   machine sees no folder of the Mac. For one on GitHub: `gh auth login
   --no-expiring`, then `gh repo clone my-company/website ~/code/website`.

3. **Make the team, on a Claude plan.** You need that plan, and a GitHub account
   that may push to the project. (The README's own steps, inside the machine, make
   a team too; this one command also sets up your phone and the workers.) In the
   machine:

   ```sh
   team-connect my-company/website
   ```

   - It shows a link to sign in to Claude: open it on the Mac, sign in, and paste
     the code it gives you.
   - It shows a code for GitHub: open `https://github.com/login/device` in a
     **private window**, sign in as the account the team pushes with, type the
     code, and follow the page's buttons to **Authorize**.
   - It asks the team's name, the first teammate's name, and what the team is
     for. Enter takes what stands in `[ ]`.
   - Claude Code asks whether to trust the team's folder, and whether to turn on
     Remote Control: `y` to each. Then press **Ctrl-C**, as it says.

   **Check:** it ends with `Ready:`. If not, it says why; run it again, and it goes
   on from there.

4. **Give it work.** On [claude.ai/code](https://claude.ai/code), or in the Claude
   app under **Code**:

   - pick `tigers`, start a chat, and say what you want: `Queue a task: find out
     how this project is tested.`
   - pick `tigers-worker`, start a chat there and send `work`. It takes the tasks
     one after another; a second chat there is a second worker. A worker does
     not ask you before each action. A guard refuses risky git commands, such
     as a push to `main`, but it is a seat belt, not a wall: a worker can do
     what you can do in this machine ([security.md](security.md)).

   **Check:** the worker chat says that it waits or works, and the first chat
   tells you when the task is done.

The machine may be closed and opened as you like: after a restart of the Mac,
`limactl start team` brings the team back.

- **What it can reach.** Of the Mac, what a helper can reach
  ([above](#on-a-mac)). On GitHub, everything the account you signed in with can,
  its workflows too, not this project alone. That sign-in does not end by itself,
  and any program in the machine, the project's own too, can use it. So for a
  company's work, best take an account that has only what the team needs. To end
  it: GitHub, Settings, Applications, Authorized OAuth Apps, GitHub CLI, Revoke.
- **Protect your branches on GitHub.** The team's guard stops its pushes to
  `main` and `master` only, not to a `release` or `production`.
- **What the project itself needs** (Node, a database): install it in the machine
  yourself, as the project's own page says, such as `sudo apt install
  postgresql`. The team's guard refuses it `sudo`. Ubuntu's own Node (`nodejs
  npm`) is an old one, version 18.

Only for a team on a Claude plan (for one on a ChatGPT plan,
[codex-team.md](codex-team.md#every-day) has what comes next):

- **One more project:** run step 3 again with it, and give the team another name.
- **A company's Claude plan** (Team, Enterprise): an owner must first turn on
  **Remote Control** in [Claude Code's admin
  settings](https://claude.ai/admin-settings/claude-code).
- **A project that is not on GitHub:** clone it in the machine yourself, then
  `team-connect ~/website`.
- **To bring it up to date,** in the machine, while no worker is in a task (the
  last line closes the worker chats: open new ones):

  ```sh
  uv tool install --no-config --force 'tigerharness[all]>=0.9'
  tigerharness init --refresh --team-dir ~/teams/tigers
  systemctl --user restart claude-worker-tigers
  ```

- **More about teams:** [new-team-setup.md](new-team-setup.md), from its step 3.

### See the project's web page

For example, a site made with Node that has been installed (`npm install`). Start
it in the machine, in a window of its own that stays when you leave:

```sh
limactl shell team
tmux new -s site -c ~/website
npm run dev -- --port 3000
```

Ctrl-b, then d, leaves it running; `tmux attach -t site` opens it again. Now open
`http://127.0.0.1:3000` in the Mac's browser. No page? The command must say that it
serves on port 3000, on `localhost` or `127.0.0.1`. Another site? Something on the
Mac uses that port already: use another, as below.

Only port 3000 is passed through, and only the Mac itself can open it: no other
device can, and the machine gets no way into the Mac. For another port, or a
machine made without one:

```sh
limactl stop team
limactl edit team --set '.portForwards += [{"guestPort": 5173, "hostPort": 5173, "static": true}]'
limactl start team
```

On a cloud machine, no port is opened: `ssh -L 3000:127.0.0.1:3000
ubuntu@<address>` does the same while it runs.

### Slack messages (optional)

The team can message you on Slack; it reads nothing there. Make a Slack app and
copy its token and your member ID, as [README step
8](../README.md#step-8-extra-slack-messages) says. Then, in the machine:

```sh
nano ~/teams/tigers/configs/.env
cd ~/teams/tigers && tigerharness notify text "hello"
```

In the file, put the token after `SLACK_BOT_TOKEN=` and the ID after
`SLACK_ALLOWED_USER_IDS=`, in place of the examples (Ctrl-O and Enter save, Ctrl-X leaves).

**Check:** it says `Sent to Slack.` and the message is there. Nothing needs a
restart.

## AWS, Google Cloud, or any Ubuntu computer

One script does the setup, on Ubuntu 24.04 or 26.04:

```sh
curl -fsSLO https://raw.githubusercontent.com/DingyuZhou/TigerHarness/main/computer/ubuntu.sh
sudo bash ubuntu.sh
```

It makes a user `tiger` for the helper. Then `sudo -iu tiger`, and go on from
step 3 above (`helper-connect Kim`). `sudo bash ubuntu.sh --help` lists its
options: `--role team` (then `team-connect` in place of `helper-connect`), `--user`,
`--packages`.

A cloud runs the same file by itself at the machine's first start. Give the
machine **no cloud rights** (a session in it could use them) and no open port but
SSH:

```sh
# AWS: Ubuntu 24.04's arm64 image, your key and network; no --iam-instance-profile
aws ec2 run-instances --image-id <ami> --instance-type t4g.large --key-name <key> \
  --block-device-mappings 'DeviceName=/dev/sda1,Ebs={VolumeSize=40}' --user-data file://ubuntu.sh

# Google Cloud
gcloud compute instances create helper --machine-type e2-standard-2 --boot-disk-size 40GB \
  --image-project ubuntu-os-cloud --image-family ubuntu-2404-lts-amd64 \
  --no-service-account --no-scopes --metadata-from-file startup-script=ubuntu.sh
```

Sign in as your cloud says (AWS: `ssh ubuntu@<address>`). **Check:** just above
the prompt it says `This computer is ready for a helper.`; while it is still at
work, it says that. For options, or lines of your own at the end, hand over a small script
that fetches ours:

```sh
#!/bin/bash
curl -fsSL --retry 5 -o /root/ubuntu.sh https://raw.githubusercontent.com/DingyuZhou/TigerHarness/main/computer/ubuntu.sh &&
bash /root/ubuntu.sh --role team --packages "jq postgresql"
```

## By hand

On any system: NixOS, another Linux, a second login on a Mac. The machine above
did all of this for you, up to step 3.

The helper works only on a computer login of
its own, with no person's own work, GitHub sign-in, passwords or company files
on it ([rule 9](adr/0015-several-computers-through-github.md#rules-each-with-a-test-that-fails-without-it)).
Make one first (on a Mac: System Settings, Users & Groups; on Linux: the
system's settings for users), sign in to it, and do everything below there.
Step 3 also turns on Claude Code's sandbox for the helper's folder, as a
second layer, and step 4 closes the other logins' home folders to it.

You need, in the helper's login:

- `git`, 2.31 or later (for the pre-push hook). The system's own serves every
  login: on a Mac, Apple's command line tools (`xcode-select --install`); on
  Linux, the system's package.
- The [GitHub CLI](https://cli.github.com/) (`gh`). On a Mac with Apple
  silicon, Homebrew keeps it in `/opt/homebrew/bin` for every login, but a new
  login's terminal does not look there: in the helper's login, run `echo 'eval
  "$(/opt/homebrew/bin/brew shellenv)"' >> ~/.zprofile`, then open a new
  terminal. (On an Intel Mac, Homebrew uses `/usr/local/bin`, where every
  login's terminal looks already.) On Linux, the system's package.
- [uv](https://docs.astral.sh/uv/) 0.13 or newer, and
  [Claude Code](https://docs.claude.com/en/docs/claude-code/quickstart),
  installed while signed in to the helper's login, as their pages say: each
  goes into that login's own `~/.local/bin`, so a copy another login
  installed is not this one's. Then start `claude` once there and sign it in to
  the Claude subscription the helper uses.
- On Linux, also `bubblewrap` and `socat`, from the system's packages: Claude
  Code's sandbox needs them. On Ubuntu that is not enough: use
  [the script](#aws-google-cloud-or-any-ubuntu-computer), which lets it start.
- A GitHub account for this computer that **cannot write to the project**. Do
  not use the Operator's account: the helper refuses an account that can write.

**Check:** in a new terminal of the helper's login, `git --version`, `gh
--version`, `uv --version` and `claude --version` each print a version (git's
2.31 or later, uv's 0.13 or later: `uv self update` brings it up to date).

In the commands below, replace `Kim` with the helper's name (letters, digits, `-`
and `_`, but not `any` or `lead`) and `kim-helper` with its GitHub account. Do
steps 1 to 6 in one terminal: step 1 sets `GH_CONFIG_DIR` for that terminal
only.

## 1. Sign this computer in to its own GitHub account

Keep the helper's GitHub sign-in apart from any other one on this computer: in
a folder of its own, with its token in a file there that only you can read, not
in the system's keychain:

```sh
export GH_CONFIG_DIR="$HOME/.config/gh-helper"
GH_PROMPT_DISABLED=1 gh auth login --hostname github.com --web --git-protocol https --insecure-storage --no-expiring --scopes workflow
gh api user --jq .login
```

- It shows a one-time code. Copy it. Open `https://github.com/login/device`
  in a private window, sign in as `kim-helper` there, enter the code, and
  follow the page's buttons to **Authorize**. On a computer with no browser,
  open that page on another device.
- `GH_PROMPT_DISABLED=1` keeps `gh` from offering to change git's sign-in for
  every folder on this computer: step 2 sets it for the helper's folder only.
- `--no-expiring`: since 2.108, `gh` otherwise asks for a sign-in that ends
  after eight hours, and the helper's session, in its sandbox, cannot renew it.
  A `gh` older than 2.103 does not know the word, and needs none: leave it out.
- `workflow` lets the helper push branches whose commits change the project's
  GitHub workflows, as `develop`'s often do. GitHub refuses those otherwise.

**Check:** the last line prints `kim-helper`, and `gh auth status` says it is
logged in as `kim-helper` with the path of a `hosts.yml` in
`.config/gh-helper`, and lists `workflow` among the token scopes.

Signed in as the wrong account? Delete the sign-in kept in the helper's folder
(no other sign-in is kept there), and do this step again:

```sh
rm "$HOME/.config/gh-helper/hosts.yml"
```

Not `gh auth logout`: it may also remove that account's sign-in from the
system's keychain, which your own `gh` uses. Logging in again without deleting
only adds a second account here, and the helper could switch to the wrong one.

## 2. Fork the project and install it

```sh
gh repo fork DingyuZhou/TigerHarness --clone
cd TigerHarness
git remote -v
git fetch upstream
git switch -C develop refs/remotes/upstream/develop
uv tool install --no-config --reinstall 'tigerharness[all] @ git+https://github.com/DingyuZhou/TigerHarness@develop'
```

The clone and the program both come from `develop`, where this project's work
lands, so that they match; the switch names the
project's branch in full, as git would read a tag of the fork's named
`upstream/develop` first. The last line installs the
`tigerharness` command from the project, not from this clone, into a folder of
its own (`uv tool dir --bin` prints it), with no uv settings from this folder: a
session can change the clone, so setup refuses a program installed from it, and
a branch checked out here never changes the program the helper runs
([ADR 0018](adr/0018-several-projects-and-a-team-that-helps.md)). If the shell
cannot find `tigerharness`, run the `export PATH=...` line that `uv` printed,
and `uv tool update-shell` for later terminals. To update later, stop the loop
(**To stop**, at the end), then run the one line of [To bring it up to
date](#to-bring-it-up-to-date), not the lines above: a session that worked here
may have written git's files under `.git` so that git, run here outside the
sandbox, writes files of its choosing. That line checks those files first.

**Check:** `git remote -v` shows `origin` as your fork and `upstream` as
`DingyuZhou/TigerHarness`, and `tigerharness helper --help` lists `setup` and
`where`.

Then set this folder's git sign-in and name to the helper's own. The email is
the address GitHub keeps for the account, so that no name of yours, nor of your
computer, ends up in the public history:

```sh
git config --replace-all credential.https://github.com.helper ''
git config --add credential.https://github.com.helper '!GH_CONFIG_DIR="$HOME/.config/gh-helper" gh auth git-credential'
git config user.name kim-helper
git config user.email "$(gh api user --jq '"\(.id)+\(.login)@users.noreply.github.com"')"
```

And tell Claude Code which GitHub sign-in to use in this folder:

```sh
mkdir -p .claude
test -e .claude/settings.local.json || printf '{"env": {"GH_CONFIG_DIR": "%s"}}\n' "$HOME/.config/gh-helper" > .claude/settings.local.json
cat .claude/settings.local.json
```

If the file existed already, add `"GH_CONFIG_DIR"` with that path to its `"env"`
yourself, and keep the rest. The file stays on this computer: git ignores it.

**Check:** `git config user.email` prints `<number>+kim-helper@users.noreply.github.com`,
with the helper's login, not yours, and the last command shows `GH_CONFIG_DIR`.

## 3. Set up the helper

In the `TigerHarness` folder:

```sh
tigerharness helper setup --repo DingyuZhou/TigerHarness --name Kim --trust DingyuZhou --base develop
```

It shows the account this computer acts as, the accounts whose orders count, and
the branch its pull requests go to (`--base`; without it, the project's default
branch on GitHub, which is `main` here), then asks up to three questions (run again
later, only those that are new or whose subject changed). To the first,
type `y` only if this computer login is the helper's alone: no person's own
work, GitHub sign-in, passwords or company files are on it. Without that `y`,
the helper will not wait for work. The second, for a helper of TigerHarness itself
on Linux, is whether it may [keep itself current](#it-can-keep-itself-current). To the last,
type `y` if the rest is right: it writes the trust file, and Claude Code's sandbox into this folder's
`.claude/settings.local.json`. It asks only in a terminal, so a Claude Code
session cannot answer for you. It also finds the helper's fork of the project,
where its pushes may go. Add `--private-word WORD` for each word that must
never appear in a post or a push, such as a client's name. Add
`--private-word "$HOME"` too: a full path in a pull request would show your
login on this computer. A private word matches inside longer words, case
ignored, so give your full name or surname only if it is not short or common
(`ken` is in `token`). Leave out any part of the helper's name, its account or
`DingyuZhou/TigerHarness`. To take a word back, delete it from `private_words`
in `helper.json`, in the folder `tigerharness helper where` prints, then check,
in the `TigerHarness` folder, that `tigerharness helper schedule` still reads the
file: while it cannot, every push is refused. Add `--five-hour 40 --weekly 70` to
set the helper's usage lines (**Usage lines**, below) at other than 50 and 60.

Setup writes into a folder for the project,
`~/.config/tigerharness/projects/dingyuzhou/tigerharness/`: its trust file
`helper.json`, and later the notes on orders in progress. It names the project
and the program in this clone's git config (`tigerharness.project`,
`tigerharness.program`), so that each command run in this clone or its worktrees
finds that folder: `tigerharness helper where` prints it. It adds
`/.claude/settings.local.json`, `/.claude/worktrees/`, `/.uv-cache/` and
`/.worktrees/` to the clone's exclude file, and writes the pre-push hook (step
5). In `.claude/settings.local.json` it also makes Claude Code start the
worktree it makes for each order from this clone's own commit
(`"worktree": {"baseRef": "head"}`), not from the fork's `main`: so keep this
clone on `develop`, as step 2 left it. Before it marks an order taken,
`tigerharness helper take` checks that this commit is one of the project's
`develop` on GitHub, and names the commit the order starts from. One project
has one helper on a computer's user: setup refuses another name or account for
it, unless `--replace`. That
too is refused while an order of the helper it replaces is in progress: run it
again once the order has ended.

Setup also makes the helper's **notebook**
([ADR 0017](adr/0017-a-helpers-notebook-and-roles-per-project.md)): the folder
where Claude Code keeps what the helper learns, from one session to the next. It
is named after the project, `~/.local/share/tigerharness/notebooks/<owner>/<repo>/`
in lower case, and setup writes it as `autoMemoryDirectory` into
`.claude/settings.local.json`, keeping `GH_CONFIG_DIR`. Add `--notebook FOLDER`
to choose another, a folder for the notebook alone: the helper puts back
anything else that changes in it while an order runs. It can neither be inside
nor hold this clone, `~/.config/tigerharness/`, Claude Code's own folder
(`~/.claude/`, or `$CLAUDE_CONFIG_DIR`) or a folder the sandbox keeps from the
helper's sessions (`~/.ssh`, the shells' startup files, the folders programs
and the helper are installed in, and the like); it is no
link, and it is new, empty or holds only notes (files named `.md`, and folders
of them). The first time, notes Claude
Code kept for this clone before are copied in. Any other time setup copies none,
since a note deleted from the notebook would come back; while this clone does
not name the notebook yet, it lists them, to add by hand. Restart
any Claude Code session open in this clone afterwards, as setup says. The
notebook stays when this clone is deleted or moved, but not when the home folder
goes. Claude Code's `/memory` command shows whether its auto memory is on; it is
by default.
Run setup again, with the same options, whenever the helper says the notebook is
not set up in this clone, as in a new clone: it keeps the notebook it set up
before.

**Check:** it prints `Written:` and the path of `.claude/settings.local.json`,
`Written:` and a path in `~/.config/tigerharness/projects/`, and `Written:
.git/hooks/pre-push`; `tigerharness helper where` prints the project's folder.
`cat .claude/settings.local.json` shows `sandbox`, `"baseRef": "head"`, and
`autoMemoryDirectory` with the notebook's folder. If it notes another login's
home folder, step 4 closes it. If it notes settings that weaken the sandbox, the helper still works:
they weaken the second layer.
If it says the account can write to the project,
start over, whichever account it names: the sign-in, the fork and the clone's
email may all have come from it. Close every private window, then, in a new
terminal, `cd` to the folder you ran step 2 from, and:

```sh
rm "$HOME/.config/gh-helper/hosts.yml"
mv TigerHarness "TigerHarness-old-$(date +%s)"
```

Then do steps 1 to 3 again with a helper account that has no rights to the
project. If it named your own account although step 1's check printed
`kim-helper`, the terminal had likely lost step 1's `export` line, and
`kim-helper` may be fine.

## 4. Close the other logins' home folders

A session misled by text it reads could read what another login keeps, when
that login's home folder is open to the helper's login: on a Mac, home folders
are open to other logins unless someone closed them. The helper's login is the
wall only once they are closed
([rule 9](adr/0015-several-computers-through-github.md#rules-each-with-a-test-that-fails-without-it)).
Step 3 printed a line like this for each one open:

```text
Note: /Users/sam is another login's home folder, open to this login: a session here could read what it keeps. Close it, as that login: chmod 700 /Users/sam
```

For each login it names:

1. Sign in as that login: on the computer's login window, or in a terminal
   with `su - sam` and that login's password.
2. Run the `chmod 700 ...` line setup printed for it, as it is.
3. Sign out of that login (`exit`, for `su`).

Nobody knows that login's password (an administrator's login on a company
Mac, say)? An administrator can run the same line with `sudo` in front.

That login works as before; only other logins can no longer look in its home
folder (its `Public` folder too). Then, back in the terminal of step 1, run
step 3's command again. Do this until it prints no such line.

**Check:** step 3's command prints no line that says `another login's home
folder`.

## 5. Guard every push

Setup wrote a git pre-push hook: from now on, before each push from this folder
or its worktrees, git tells the hook which branches the push updates, the scan
reads the commits of this repository that the push adds to them, and the hook
refuses the push when those hold a token, a private word of this project, or one
of another project set up on this computer's user. Setup then checks the hook git
runs in every worktree of the clone, as `wait` and `check` do.

**Check:** `cat .git/hooks/pre-push` shows `helper scan --pre-push "$@"`,
after a full path that ends in `tigerharness/bin/tigerharness`: the program
step 2 installed. From now on, git refuses a push from this clone that holds a
token or a private word, or that goes anywhere but a `helper/...` branch of
the helper's fork.

If another tool keeps the pre-push hook, setup leaves it to you, and prints the
line to add to it:

- `core.hooksPath is set in the global git config` (or the system's): git runs
  the hooks in that folder for every repository, where the helper's hook would
  refuse their pushes. Setup refuses it, and a clone setting to the same folder.
  The helper's own computer user should need none: remove it with `git config
  --global --unset core.hooksPath` (a system one is in the file `git config
  --system --list --show-origin` names).
- `core.hooksPath is given in the worktree git config`: remove it, as the
  message says; it outranks this clone's own config.
- `core.hooksPath names <a folder>, but git runs the hooks from <another>`:
  git skips a last `:(optional)` value whose folder is missing. Leave one value,
  a folder that is there. In the folder the message names (the clone, or the
  worktree it names), `git config --show-scope --show-origin --get-all
  core.hooksPath` lists each value and the file it comes from.
- `in the worktree <folder>: ...`: a worktree of the clone runs another hook,
  or git cannot read it. Mend it as the rest of the message says, or remove the
  worktree if it is no longer used.
- `The pushes are not scanned yet: ...`: setup wrote everything else, then
  found the hook git runs is still not the scan. Mend what the message says,
  then run step 3 again.
- `core.hooksPath is set`, or `is another hook`: add the line setup printed to
  that pre-push hook by hand, after its comments, as its first command, and
  make the hook executable (`chmod +x <the hook>`): git skips a hook it may not
  execute. Its first line must be `#!/bin/sh` or `#!/usr/bin/env sh`, or it
  has no `#!` line (git then runs it with `/bin/sh`): another interpreter, or
  options, could skip the scan. Setup reads the hook's lines, not its shell,
  and takes one of three forms, word for word, `<the line>` being the scan
  command in the line setup printed, up to and including its `"$@"`:
  - `<the line> || exit 1`, so that a push the scan refuses stops there;
  - `exec <the line>`, when the hook should do nothing else;
  - when the rest of the hook reads what git sends on standard input too, as
    the scan does: `refs=$(cat)` on one line, then `printf '%s\n' "$refs" |
    <the line> || exit 1`, and give `"$refs"` to the rest the same way.

Then run step 3 again: it finds the line and writes no hook.

## 6. Choose when to look for work (optional)

By default the helper looks every 10 minutes, at any hour, and every 5 asks
GitHub whether anything changed, so an order is seen within about five minutes.
To change the 10 minutes:

```sh
tigerharness helper schedule --every 15
```

To look only in some hours, add `--hours "22:00-24:00"`, once for each window.
The hours are this computer's local time, and a window may name days, such as
`"fri,sat 03:00-05:00"`. `--any-time` removes the windows. Leave the hours off
until step 8's check has passed, or that check waits for them.

**Check:** `tigerharness helper schedule` shows what you chose.

## 7. Tell the lead about this helper

Send the Operator the helper's name and its GitHub account. They run this once,
on the lead's computer, in the team's folder, and answer `y`:

```sh
tigerharness helpers add Kim --account kim-helper
```

The first time, it also needs `--repo DingyuZhou/TigerHarness`. The lead's
list goes into the project's folder,
`~/.config/tigerharness/projects/dingyuzhou/tigerharness/helpers.json`, and
names the team: every `tigerharness helpers` command finds it from the team's
folder it runs in, so run them there.

If you gave the helper hours in step 6, send them too, with this computer's time
zone, so that the lead gives it orders for any helper only then:

```sh
tigerharness helpers hours Kim --zone America/Los_Angeles --hours "22:00-24:00"
```

A helper on Linux gets orders for any helper only when `tigerharness helper
start` (or `helper-up`) started it, from an install of 2026-12-27 or later: older
ones get only the orders the Operator names for them (ADR 0016).

**Check:** `tigerharness helpers list` on the lead's computer shows `Kim`, and
when it looks for work.

**Is it on?** On the lead's computer, in the team's folder:

```sh
tigerharness helpers status Kim --ask
```

It asks the helper and ends. Seven minutes later, the same command without
`--ask` says `On.` or `No answer ...: its computer is asleep or off, or its helper
session ended`. It always shows when the helper was last seen, on what, what it
has in hand and what stands in line behind that; without the name, every helper.
`tigerharness helpers send --to Kim` asks by itself when the helper was last heard
of over 30 minutes ago, waits up to seven minutes for the answer, and sends
nothing when none comes (`--anyway` sends the order for when that computer is
back). A helper installed before 2026-12-27
cannot say so: `too old to answer` (update it). `status` also says what each
helper runs and when [an update](#to-bring-it-up-to-date) is worth doing, and
which orders it gave back in the last week, with a link to the reason; `send
--to Kim` warns when Kim is older than `develop`, and sends all the same.

**What the lead tells you.** Jobs you named for a helper wait their turn there. Only
when it has had nothing else in hand for an hour, and does not answer when the lead
asks whether it is there, you get one message: "No sign of your helper Kim since 3 PM,
and 2 jobs are waiting there. Is the computer awake?" One that answers but takes
nothing is told too: after that hour when it cannot read its plan's usage, else after
four hours. A job whose pull request is
merged is done: the lead closes its issue by itself.

**It goes offline in the middle of a job?** While a job is out, the lead asks by
itself about every 20 minutes, and `helpers status` says which it is:

- `Working`: it is on, and the work moved in the last half hour.
- `Stuck`: it is on, but nothing has moved for longer. Look at that computer.
- `Whether its work still moves is not known`: its last answer is too old to say
  which of the two it is. Ask it with `--ask`.
- `No answer`: its computer is asleep, off or without internet.

A closed lid or a lost connection of an hour or so costs nothing: the helper goes
on by itself. After 30 minutes without an answer for the most urgent jobs (`P0`),
75 for `P1`, 2 hours for `P2` and for a job sent to one helper by name, and 4 hours
for `P3`, the job goes to another helper or back to the team, with what the helper
had pushed. When that computer comes back, its helper sees that the job is no
longer its own, and stops.

## 8. Start the loop

In the `TigerHarness` folder itself, not in a folder under it (the sandbox
comes from that folder's settings):

```sh
tigerharness helper start --permission-mode auto
```

It starts Claude Code with the options you give it, and beside it a reader
that keeps the helper's plan usage read (**Usage lines**, below). Start the
helper this way, not with `claude` alone: without the reader, the helper takes
no work order. If Claude Code asks whether to trust this folder, say yes. Auto
mode lets the session work without asking you at each step. If Claude Code
says auto mode is not available, start it without the option
(`tigerharness helper start`): the session then asks you before steps it may
not take alone. Then say: **start the helper loop**. The session runs the repository's `helper-loop` skill. While it waits,
it costs no tokens, and its last line says `Waiting for work orders.`

### Pick its model and effort

The model the helper works with, and its effort (how long it thinks), decide how
good its work is and how fast it uses your plan. `helper setup` asks you to pick
both. Type them in the helper's session, at any time, the model first:

| Your Claude plan | Type |
| --- | --- |
| has plenty left | `/model opus`, then `/effort high` |
| is small, or other work needs it too | `/model sonnet`, then `/effort medium` |

- Claude Code keeps both for every later session of this login, also after a
  restart; it keeps an effort for each model.
- **To change it later**, type them again in the session. `/model` or `/effort`
  alone shows what there is: Enter keeps a choice, `s` uses it for that session
  only.
- The highest effort, `max`, always holds for one session only. To use it each
  time, start the helper with it: `tigerharness helper start --effort max
  --permission-mode auto`.
- The helper's sub-agents, which do the orders, work with the same model and
  effort.

In this folder, never check out, open a worktree on, merge or rebase onto a
branch someone else wrote, an order's branch (`helper/issue-<n>`) included: a
branch can bring a `.claude/settings.json` with hooks that every later session
here would run. Use only what the lead landed (`develop`, `main`) and the
`helper/` branches you write with the helper's session. Read an order's work,
or another's, in its pull request (`gh pr diff <number>`), not with git here:
git reads names and files under `.git` that a session may have written.

Leave the terminal open and the computer on and awake while it should look for
work: a computer that sleeps makes no looks. On a Mac, `caffeinate -i` in
another terminal keeps it awake while that runs, but a closed lid still sleeps.
On Linux, turn automatic suspend off in the power settings.

**Check:** the Operator opens an issue in the project with this text, and
nothing else in it:

```text
<!-- tigerharness:work-order v1 helper=Kim -->
Say hello in a comment on this issue, then return this order with a reason.
<!-- /tigerharness:work-order -->
```

Within the time between two looks (and inside the helper's hours), a `taken`
comment from `kim-helper` appears on the issue, then a hello, then the order
comes back with a reason. Close the issue afterwards. An order the helper took
before and has not finished comes first; then orders with the label `P0`, then
`P1`, `P2` (the default) and `P3`.

## Usage lines

The helper spends its own Claude plan, which may serve other work too. So it
takes no new work order once the plan is used to a **usage line**: 50% of the
5-hour limit, or 60% of the weekly limit, unless you set others.

- **How it knows.** `tigerharness helper start` reads the plan's usage every
  five minutes, the same way the lead's team reads its own (`tigerharness
  journal usage`), at no cost in tokens. The session cannot read it itself:
  its sandbox reaches neither Anthropic nor Claude Code's sign-in. At a line
  it reads it each minute, so a limit you reset early, before its time,
  shows within about 3 minutes and the helper goes on by itself: no need to
  raise a line.
- **At or past a line**, the helper takes no new order, and looks again once
  that limit resets. An order in hand stops at a safe point: the work finishes
  the git step it is on, pushes only whole commits and stops, never in the
  middle of a git step. The order stays taken, and the helper continues it
  once it is below its lines again.
- **The roll call** (an issue the lead keeps for it, when there is one) shows
  the helper's line as `paused at its usage line until <date and time, UTC>`.
- **No reading** of the plan in the last hour (the helper was started with
  `claude` alone, Claude Code does not answer, or a setup from before this
  version keeps the sandbox from the reading: run step 3's command again) is a
  pause too, never a pass: the lines keep the plan for its other work, and a
  work order can wait. The roll call then says `paused: its plan usage cannot
  be read`, and the session tells you once.
- **See and change them**, in a terminal in the `TigerHarness` folder:

  ```sh
  tigerharness helper usage
  tigerharness helper usage --five-hour 40 --weekly 70
  ```

  The first shows the lines, the last reading, why one failed, and whether the
  helper is paused. The second sets the lines (from 1 to 100); a session cannot,
  since the sandbox keeps it from the trust file. A wait running then keeps its
  old lines until it starts again.
- **A plan whose usage Claude Code cannot report** (`tigerharness helper
  usage` says `claude shows no plan limits for this login`) keeps the helper
  paused, whatever its lines: with extra usage on, Claude Code goes on past
  the plan's limit, so nothing else would stop it. Tell the Operator: whether
  such a helper may work without a reading is their call.
- **The lead** reads the roll call: it gives no order for any helper (ADR 0016)
  to a helper paused at its lines. While a paused helper holds such an order,
  its watcher answers the lead's "still there?" that it is paused, and until
  when, so the order stays with it; after a day of pause (the weekly line, say)
  it goes on to another helper. An order the Operator named for this helper
  waits, in hand or not, and nobody is told as long as the helper is only paused: it
  goes on by itself after the pause. `helpers status` and the roll call say why
  it waits.

## Several orders at once

A helper works one order at a time until you set a higher number on its computer. No
session, order or issue can change it. In a terminal, in the `TigerHarness` folder:

```sh
tigerharness helper parallel      # the number, and what this computer carries
tigerharness helper parallel 2    # up to two at once; from 1 to 16
```

1. **Set it**, as above. It warns when the computer is small for that many, and
   writes it all the same.
2. **End the session that runs, and start it again:** its wait keeps the old number
   for up to two hours, and until it ends a second session is told that one waits
   already.
3. **Open one more session for each further order.** Each works one order at a time,
   and waits for itself. In the machine above, `Ctrl-b`, then `c`, opens a second
   window beside the first; `Ctrl-b`, then `n`, goes from one to the other. In it:

   ```sh
   cd ~/TigerHarness
   tigerharness helper start --permission-mode auto 'start the helper loop'
   ```

**Check:** once every session waits, `tigerharness helpers status` on the lead's
computer says `It takes 2 order(s) at once now and has 0`. A number lower than yours
means that a session is missing, or that the helper is at its usage line.

- **What a computer carries.** One order of TigerHarness takes about 4 processes and
  1.5 GB of memory at most, while it runs the project's tests. So the Lima machine of 4
  cores and 8 GB carries **one** at full speed. Two fit into its memory, and share the
  cores whenever both run their tests, which then take longer. For two at full speed
  give it 8 cores ([sizes change later](#change-it-to-fit-you) too).
- **The plan.** Each order spends the same Claude plan, so two reach a
  [usage line](#usage-lines) sooner. There each stops at a safe point, and each
  session goes on with its own order afterwards.
- **The notebook.** Each sub-agent reads a copy of its own. While any order is in
  progress, a session writes no note: the end of an order puts the notebook back,
  and what was written meanwhile is kept aside.
- **A session that ends in the middle of an order:** start it again with
  `tigerharness helper start --continue`, and it goes on. Else another session
  continues that order, six hours after its last check.
- **It does not [keep itself current](#it-can-keep-itself-current)** while two of its
  sessions wait or work: a renewal ends and starts its own session only. End all but one
  now and then, or run `tigerharness helper update --all`, which wants all of them
  ended.
- **To go back to one:** `tigerharness helper parallel 1`, and end the further
  sessions once their orders are done.

## When something goes wrong

- **Trouble with TigerHarness itself** (it refuses without a good reason, or a
  message misleads): the session tells the lead by itself, or ask it to, with
  `tigerharness helper report`. The report is public on GitHub. A security hole
  never goes there: tell the Operator.
- **It never takes the order.** The order must name the helper exactly
  (`helper=Kim`), be written by an account the helper trusts (step 3), as an
  issue or a comment, and be outside any code block. The helper must be inside
  one of its `--hours`, and below its usage lines: `tigerharness helper usage`
  says whether it is paused, and why.
- **The sandbox refuses gh, git or a push** (`Operation not permitted`,
  `Permission denied`, `Could not resolve host`, or a proxy named in the
  error). Do not turn the sandbox off, or run the command outside it, to get
  past it. Stop the loop (**To stop**) and send the Operator, for the lead: the
  command that failed and the last lines it printed; every `Note:` line step
  3's command prints when you run it again (in a terminal where step 1's
  `export` line ran); and what these print, in the
  `TigerHarness` folder: `command -v git gh uv claude`, `git --version`, `gh
  --version`, `claude --version`, and `sw_vers` on a Mac (`uname -a` on Linux).
- **`take` says git could not reach GitHub, though GitHub's API answered.**
  Claude Code's sandbox sends git through its own proxy, and git must sign in
  to it at once. The newest `tigerharness` tells git so; an older one does not.
  [Bring it up to date](#to-bring-it-up-to-date). A clone where `git config --local http.proxyAuthMethod basic` was run works
  either way; that line can stay. If `take` still says so, do as the line
  above says.
- **Step 3 says the account can write to the project.** Start over, as step 3
  says under its check.
- **Step 3 says GitHub shows no fork.** The helper account has no fork of the
  project named `TigerHarness`. If it has one by another name, rename that
  fork on GitHub to `TigerHarness`, point this clone at it (`git remote
  set-url origin https://github.com/kim-helper/TigerHarness.git`, with the
  helper's login), and do step 3 again. Else, in the terminal of step 1, `cd`
  to the folder you ran step 2 from, move the clone aside (`mv TigerHarness
  "TigerHarness-old-$(date +%s)"`), and do steps 2 and 3 again.
- **The wait says setup was not told that this login is the helper's
  alone.** Give the helper a login of its own, do every step there, and answer
  `y` to step 3's first question.
- **The session says a command may not be written from here.** The sandbox
  keeps the session from writing the trust file and git's hooks: run that
  command yourself, in a terminal in the `TigerHarness` folder.
- **On Linux, Claude Code does not start in the folder.** Its sandbox lacks
  `bubblewrap` or `socat`: install them, and start it again.
- **"No usable answer from GitHub".** GitHub or the network is away. The
  helper waits and looks again, and never takes "no answer" for "no work".
- **The session closed mid-order.** Start the loop again (step 8). The new
  session continues the order from its branch.
- **`take` says this clone is not on a commit of the project's `develop`.**
  Claude Code starts each order's worktree from this clone's commit. Stop the
  loop (**To stop**), then in this folder run `tigerharness helper update
  --all`, which starts it again.
- **`take` says the order works from this clone's own `develop`, older than the
  project's.** The project changed files since that the sandbox keeps a
  session from writing (under `.claude/`, and the like). `take` then names one
  more step, `tigerharness helper fresh`, which the order's session runs in its
  worktree: every other file becomes the project's newest, and those stay
  older. Nothing for you to do, unless an order comes back because it is about
  one of those files: such an order is not for a helper.
- **A push is refused: "an order changes no file the sandbox keeps a session
  from writing".** The commit would undo or change such a file. The session
  takes it out of the commit, or gives the order back when it is about that
  file.
- **`take` says the settings do not start an order's worktree from this
  clone's commit.** The clone was set up before setup wrote that: run step 3
  again in this folder.
- **A command says `.git/commondir` is there.** git never writes that file in
  a clone's own `.git`; it would make every git command here read its settings
  from another folder, and a setting can run a program, outside the sandbox
  too. Run no git command in this folder. Stop the loop (**To stop**), move the
  folder away (`mv TigerHarness TigerHarness.suspect`), tell the lead, and do
  step 2 and step 3 again.
- **`update` says git's files in this clone are not as git leaves them.** A
  link sits where git writes under `.git`, or `git fsck` found an object that
  is not what its name says: a session may have put it there so that git, run
  outside the sandbox, writes a file of its choosing. Nothing was switched. Do
  as for `.git/commondir`, just above.
- **"The notebook is not set up in this clone".** Run step 3's command again
  in this folder.
- **"This helper works one order at a time", or "works 2 at a time".** `wait` says
  it once, then goes on waiting: as many orders of the project as
  [you allow](#several-orders-at-once) are in progress on this computer, and it names
  them. One ends with its pull request ready or closed, or when it is returned
  (`tigerharness helper return <issue> --why "..."`), withdrawn, or its issue
  closes. "A session works one order at a time" names the order this same session
  has not finished.
- **"Does not run `... helper scan --pre-push "$@"`", "names the program",
  "another hook" or "core.hooksPath".** `wait` and `check` refuse while the
  pre-push hook git would run is not the scan, or this clone's git config names
  another program, as after a project's tool changed the hooks, or a second
  install. Run step 3 again in this folder; when another tool keeps the hook,
  do what step 5 says first.
- **"The notebook changed after its copy was saved".** The helper has
  put it back. What changed is in `working/notebook-<issue>.changed/`, in the
  folder `tigerharness helper where` prints: read it, tell the
  helper's session which notes to keep, in its own words, and delete the folder.
- **`notebook before` or `after` refuses: another session still holds the
  notebook's saved copy for that order.** Wait for that order to
  end. Only if you know that session is gone (ended, though its program
  may still run): `tigerharness helper notebook after --holder-gone
  <session id>`, with the id it printed.
  With one order at a time, `wait` refuses so too, in a second session.
- **`wait` or `notebook before` refuses: the notebook's saved copy cannot be
  read.** No order is taken meanwhile. Run
  `tigerharness helper notebook after --set-aside`, then compare the
  folder `working/notebook-unread/`, in the project's folder, with the notebook
  by hand. If it says the notebook holds more than its check reads, move out
  of the notebook by hand what is not notes, then ask the helper's session to
  go on: it runs `tigerharness helper notebook after` itself (run in a
  terminal, that refuses while the session lives). Once that session is gone,
  run `tigerharness helper notebook after --holder-gone <session id>` instead.
  Then start the loop again.
- **To stop.** End the Claude Code session; the reader `helper start` started
  ends with it. An order it took stays taken. Start the loop again to continue
  it, or ask the Operator to withdraw it. Its watcher, which answers the lead
  while the work moves, ends by itself after a day with nothing moved;
  `tigerharness helper watch <issue> --stop` ends it within a minute, once a
  look in progress is done.

## A computer set up before orders started from `develop`

A setup from before left Claude Code to start each order's worktree from the
fork's `main` (step 3's check shows no `"baseRef": "head"`), and `take` now
refuses every order there, saying so.
Stop the loop (**To stop**). In the `TigerHarness` folder, run the last line of
step 2 (it installs the newest `tigerharness`), then `tigerharness helper
update`, then step 3's setup again, with the options you gave before, and check
that `cat .claude/settings.local.json` shows `"baseRef": "head"`. Then start
the loop again (step 8). Nothing else changes.

## A computer set up before each project had a folder

Before [ADR 0018](adr/0018-several-projects-and-a-team-that-helps.md), a helper
kept its trust file and notes in `~/.config/tigerharness/` itself. To move them
into the project's folder:

1. Stop the loop: end its Claude Code session. Let an order in progress end
   first: its pull request ready, or the order returned.
2. In the `TigerHarness` folder, run the last line of step 2. Setup refuses
   to run from a checkout's `.venv`, whose code changes with the branch
   checked out.
3. Run step 3's setup, with the name, accounts and words you gave before. It
   says what it moves, and moves it once you type `y`: `working/`,
   `roll-call.json` and the trust file, which keeps its words, schedule and
   notebook, and the base `develop`. A plain file named `working` stays in the
   old place, so that an older tigerharness cannot use it.
4. Run `tigerharness helper update` in the same folder: it brings the clone to
   the project's `develop`.

It moves nothing, and says why, while a wait or a take runs, an order is in
progress (its session runs, or cannot be told, and GitHub does not show the
order ended), a watcher runs, or a copy of the notebook is saved. `--move-anyway` moves an order in progress along: the
Operator's choice, once no session works it. Stopped halfway, every command says
so; setup run again finishes the move.

If the old place's trust file is for another project, setup for this one
refuses until it is moved: run setup in a clone of that project first (a fresh
clone will do). If that repository can no longer be reached, setup with
`--forget-old` moves its files aside instead, into
`~/.config/tigerharness/forgotten/`, where the scan still reads its private
words.

**Check:** `tigerharness helper where` prints a path that ends in
`.config/tigerharness/projects/dingyuzhou/tigerharness`, and the loop starts as
in step 8.

## When the helper becomes a team

Its notebook has the shape of a persona's notebook in a team
([native-personas.md](native-personas.md#the-notebook)), so it moves by copying:

1. In this folder, scan it: `tigerharness helper scan
   ~/.local/share/tigerharness/notebooks/<owner>/<repo>/*.md`, and take out what
   it names.
2. Copy its note files into `<team>/.claude/agent-memory/<Persona>/`, and its
   index lines into that folder's `MEMORY.md`. A note whose file name is taken
   there gets a new name, in its `name:` line and in its index line.
3. Only the first 200 lines of `MEMORY.md` load, so trim the index after.
