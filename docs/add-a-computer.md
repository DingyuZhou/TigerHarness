# Add a computer

How to make a second computer work on TigerHarness as a **helper**, from start to
finish. Each step ends with a check. The design is
[ADR 0015](adr/0015-several-computers-through-github.md).

How it works: the **lead** (the Operator's main computer, which holds the team's
task board) posts a **work order** in a GitHub issue. The helper's Claude Code
session waits for it, takes it, and answers it with a pull request to `develop`.
Only the lead lands work.

You need:

- a Mac or a Linux computer with `git` (2.31 or later, for the pre-push hook), the [GitHub CLI](https://cli.github.com/)
  (`gh`), [uv](https://docs.astral.sh/uv/) and
  [Claude Code](https://docs.claude.com/en/docs/claude-code/quickstart), signed
  in to a Claude subscription;
- a GitHub account for this computer that **cannot write to the project**. Do
  not use the Operator's account: the helper refuses an account that can write;
- on Linux, also `bubblewrap` and `socat`, from the system's packages: Claude
  Code's sandbox needs them.

The helper works while nobody watches, so it works only on a computer login of
its own, with no person's own work, GitHub sign-in, passwords or company files
on it ([rule 9](adr/0015-several-computers-through-github.md#rules-each-with-a-test-that-fails-without-it)).
Make one (on a Mac: System Settings, Users & Groups; on Linux: the system's
settings for users), sign in to it, and do every step below there. Step 3 also turns on Claude Code's
sandbox for the helper's folder, as a second layer.

In the commands below, replace `Kim` with the helper's name (letters, digits, `-`
and `_`, but not `any` or `lead`) and `kim-helper` with its GitHub account. Do
steps 1 to 5 in one terminal: step 1 sets `GH_CONFIG_DIR` for that terminal
only.

## 1. Sign this computer in to its own GitHub account

Keep the helper's GitHub sign-in apart from any other one on this computer: in
a folder of its own, with its token in a file there that only you can read, not
in the system's keychain:

```sh
export GH_CONFIG_DIR="$HOME/.config/gh-helper"
gh auth login --hostname github.com --web --git-protocol https --insecure-storage --scopes workflow
gh api user --jq .login
```

- If it first asks whether to authenticate Git with your GitHub credentials,
  type `n` and Enter: Enter alone means yes, and that would change git's
  sign-in for every folder on this computer. Step 2 sets it for the helper's
  folder only. If it does not ask, go on.
- It shows a one-time code. Copy it and press Enter. Your usual browser may
  open, signed in as you: close that tab. Open `https://github.com/login/device`
  in a private window, sign in as `kim-helper` there, enter the code, and
  follow the page's buttons to **Authorize**. On a computer with no browser,
  open that page on another device.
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
git switch -C develop upstream/develop
uv tool install --no-config --reinstall 'tigerharness[all] @ git+https://github.com/DingyuZhou/TigerHarness@develop'
```

The helper's commands are on `develop`, not on `main`. The helper runs the
program the last line installs from the project, not the code in this folder:
a session can change the folder, so setup refuses a program installed from it.
To update later, stop the loop (**To stop**, at the end) and run the last three
lines again. If uv says the folder it puts programs in is not on your PATH, run
`uv tool update-shell` and open a new terminal.

**Check:** `git remote -v` shows `origin` as your fork and `upstream` as
`DingyuZhou/TigerHarness`, and `tigerharness helper --help` lists `setup`.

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

## 3. Write the trust file

```sh
tigerharness helper setup --repo DingyuZhou/TigerHarness --name Kim --trust DingyuZhou
```

It shows the account this computer acts as, and the accounts whose orders count,
then asks two questions. To the first, type `y` only if this computer login is
the helper's alone: no person's own work, GitHub sign-in, passwords or company
files are on it. Without that `y`, the helper will not wait for work. To the
second, type `y` if the accounts are right: it writes the trust file,
and Claude Code's sandbox into this folder's `.claude/settings.local.json`. It
asks only in a terminal, so a Claude Code session cannot answer for you. It also finds the helper's fork of the project,
where its pushes may go. Add `--private-word WORD` for each word that must
never appear in a post or a push, such as a client's name. Add
`--private-word "$HOME"` too: a full path in a pull request would show your
login on this computer. A private word matches inside longer words, case
ignored, so give your full name or surname only if it is not short or common
(`ken` is in `token`). Leave out any part of the helper's name, its account or
`DingyuZhou/TigerHarness`. To take a word back, delete it from `private_words`
in `~/.config/tigerharness/helper.json`, then check, in the `TigerHarness`
folder, that `tigerharness helper schedule` still reads the file:
while it cannot, every push is refused.

Setup also makes the helper's **notebook**
([ADR 0017](adr/0017-a-helpers-notebook-and-roles-per-project.md)): the folder
where Claude Code keeps what the helper learns, from one session to the next. It
is named after the project, `~/.local/share/tigerharness/notebooks/<owner>/<repo>/`
in lower case, and setup writes it as `autoMemoryDirectory` into
`.claude/settings.local.json`, keeping `GH_CONFIG_DIR`. Add `--notebook FOLDER`
to choose another, a folder for the notebook alone: the helper puts back
anything else that changes in it while an order runs. It can neither be inside
nor hold this clone, `~/.config/tigerharness/` or Claude Code's own folder
(`~/.claude/`, or `$CLAUDE_CONFIG_DIR`). The first time, notes Claude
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

**Check:** the command prints `Written:` and the path of
`.claude/settings.local.json`, then `Written:` and a path in
`~/.config/tigerharness/`. `cat .claude/settings.local.json` shows `sandbox`, and
`autoMemoryDirectory` with the notebook's folder. If it notes settings that
weaken the sandbox, the helper still works: they weaken the second layer. If it
says the account can write to the project,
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

## 4. Guard every push

```sh
tigerharness helper hook
```

**Check:** it prints `Written: .git/hooks/pre-push`. From now on, git refuses a
push from this folder that holds a token or a private word, or that goes
anywhere but a `helper/...` branch of the helper's fork. If it says
`core.hooksPath is set`, git runs hooks from another folder: do what the message
says, and add that line to the pre-push hook there by hand.

## 5. Choose when to look for work (optional)

By default the helper looks every 10 minutes, at any hour. To change that:

```sh
tigerharness helper schedule --every 15
```

To look only in some hours, add `--hours "22:00-24:00"`, once for each window.
The hours are this computer's local time, and a window may name days, such as
`"fri,sat 03:00-05:00"`. `--any-time` removes the windows. Leave the hours off
until step 7's check has passed, or that check waits for them.

**Check:** `tigerharness helper schedule` shows what you chose.

## 6. Tell the lead about this helper

Send the Operator the helper's name and its GitHub account. They run this once,
on the lead's computer, in the team's folder, and answer `y`:

```sh
tigerharness helpers add Kim --account kim-helper
```

The first time, it also needs `--repo DingyuZhou/TigerHarness`.

**Check:** `tigerharness helpers list` on the lead's computer shows `Kim`.

## 7. Start the loop

In the `TigerHarness` folder itself, not in a folder under it (the sandbox
comes from that folder's settings):

```sh
claude --permission-mode auto
```

If Claude Code asks whether to trust this folder, say yes. Auto mode lets the
session work without asking you at each step. If Claude Code says auto mode is
not available, start `claude` without the option: the session then asks you
before steps it may not take alone. Then say: **start the helper
loop**. The session runs the repository's `helper-loop` skill. While it waits,
it costs no tokens, and its last line says `Waiting for work orders.`

In this folder, never check out, open a worktree on, merge or rebase onto a
branch someone else wrote, an order's branch (`helper/issue-<n>`) included: a
branch can bring a `.claude/settings.json` with hooks that every later session
here would run. Use only what the lead landed (`develop`, `main`) and the
`helper/` branches you write with the helper's session. Read an order's work
from here with `git diff upstream/develop...<branch>` and `git log`, another's
pull request with `gh pr diff <number>`.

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

## When something goes wrong

- **It never takes the order.** The order must name the helper exactly
  (`helper=Kim`), be written by an account the helper trusts (step 3), as an
  issue or a comment, and be outside any code block. The helper must be inside
  one of its `--hours`.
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
- **The session closed mid-order.** Start the loop again. The new session
  continues the order from its branch.
- **"The notebook is not set up in this clone".** Run step 3 again in this
  folder.
- **"The notebook changed after its copy was saved".** The helper has
  put it back. What changed is in
  `~/.config/tigerharness/working/notebook-<issue>.changed/`: read it, tell the
  helper's session which notes to keep, in its own words, and delete the folder.
- **`wait` or `notebook before` refuses: a copy of the notebook stays.** No
  order is taken meanwhile. If another session holds it, wait for that order to
  end. Only if you know that session is gone (ended, though its program
  may still run): `.venv/bin/tigerharness helper notebook after --holder-gone
  <session id>`, with the id it printed. For a copy that cannot be read:
  `.venv/bin/tigerharness helper notebook after --set-aside`, then compare the
  folder in `~/.config/tigerharness/working/notebook-unread/` with the notebook
  by hand. Then start the loop again.
- **To stop.** End the Claude Code session. An order it took stays taken.
  Start the loop again to continue it, or ask the Operator to withdraw it. Its
  watcher, which answers the lead while the work moves, ends by itself after a
  day with nothing moved; `.venv/bin/tigerharness helper watch <issue> --stop`
  ends it within a minute, once a look in progress is done.

## When the helper becomes a team

Its notebook has the shape of a persona's notebook in a team
([native-personas.md](native-personas.md#the-notebook)), so it moves by copying:

1. In this folder, scan it: `.venv/bin/tigerharness helper scan
   ~/.local/share/tigerharness/notebooks/<owner>/<repo>/*.md`, and take out what
   it names.
2. Copy its note files into `<team>/.claude/agent-memory/<Persona>/`, and its
   index lines into that folder's `MEMORY.md`. A note whose file name is taken
   there gets a new name, in its `name:` line and in its index line.
3. Only the first 200 lines of `MEMORY.md` load, so trim the index after.
