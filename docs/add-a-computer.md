# Add a computer

How to make a second computer work on TigerHarness as a **helper**, from start to
finish. Each step ends with a check. The design is
[ADR 0015](adr/0015-several-computers-through-github.md).

How it works: the **lead** (the Operator's main computer, which holds the team's
task board) posts a **work order** in a GitHub issue. The helper's Claude Code
session waits for it, takes it, and answers it with a pull request to `develop`.
Only the lead lands work.

You need:

- a Mac or a Linux computer with `git`, the [GitHub CLI](https://cli.github.com/)
  (`gh`), [uv](https://docs.astral.sh/uv/) and
  [Claude Code](https://docs.claude.com/en/docs/claude-code/quickstart), signed
  in to a Claude subscription;
- a GitHub account for this computer that **cannot write to the project**. Do
  not use the Operator's account: the helper refuses an account that can write.

In the commands below, replace `Kim` with the helper's name (letters, digits, `-`
and `_`) and `kim-helper` with its GitHub account. Do steps 1 to 5 in one
terminal: step 1 sets `GH_CONFIG_DIR` for that terminal only.

## 1. Sign this computer in to its own GitHub account

Keep the helper's GitHub sign-in apart from any other one on this computer:

```sh
export GH_CONFIG_DIR="$HOME/.config/gh-helper"
gh auth login
gh api user --jq .login
```

**Check:** the last line prints `kim-helper`.

## 2. Fork the project and install it

```sh
gh repo fork DingyuZhou/TigerHarness --clone
cd TigerHarness
git remote -v
uv sync --extra all
```

**Check:** `git remote -v` shows `origin` as your fork and `upstream` as
`DingyuZhou/TigerHarness`, and `.venv/bin/tigerharness --version` prints a
version.

Then tell Claude Code which GitHub sign-in to use in this folder. Create
`.claude/settings.local.json` with your own home folder's full path:

```json
{"env": {"GH_CONFIG_DIR": "/home/you/.config/gh-helper"}}
```

If the file exists already, add the `"GH_CONFIG_DIR"` line to its `"env"` and
keep the rest. The file stays on this computer: git ignores it.

## 3. Write the trust file

```sh
.venv/bin/tigerharness helper setup --repo DingyuZhou/TigerHarness --name Kim --trust DingyuZhou
```

It shows the account this computer acts as, and the accounts whose orders count.
Type `y` if they are right. Add `--private-word WORD` for each word that must
never appear in a post or a push, such as a client's name.

**Check:** the command ends with `Written:` and a path in
`~/.config/tigerharness/`. If it says the account can write to the project, go
back to step 1 with another account.

## 4. Guard every push

```sh
.venv/bin/tigerharness helper hook
```

**Check:** it says it wrote the pre-push hook. From now on, git refuses a push
from this folder that holds a token or a private word.

## 5. Choose when to look for work (optional)

By default the helper looks every 10 minutes, at any hour. To change that:

```sh
.venv/bin/tigerharness helper schedule --every 15 --hours "22:00-24:00"
```

Give `--hours` once for each window. A window may name days, such as
`"fri,sat 03:00-05:00"`. `--any-time` removes the windows.

**Check:** `.venv/bin/tigerharness helper schedule` shows what you chose.

## 6. Tell the lead about this helper

The Operator runs this once, on the lead's computer, in the team's folder:

```sh
tigerharness helpers add Kim --account kim-helper
```

The first time, it also needs `--repo DingyuZhou/TigerHarness`.

**Check:** `tigerharness helpers list` on the lead's computer shows `Kim`.

## 7. Start the loop

In the `TigerHarness` folder:

```sh
claude --permission-mode auto
```

Say: **start the helper loop**. The session runs the repository's `helper-loop`
skill. While it waits, it costs no tokens, and its last line says
`Waiting for work orders.`

**Check:** the Operator opens an issue in the project with this text, and
nothing else in it:

```text
<!-- tigerharness:work-order v1 helper=Kim -->
Say hello in a comment on this issue, then return the order with the reason "a test".
<!-- /tigerharness:work-order -->
```

Within the time between two looks, a `taken` comment from `kim-helper`
appears on the issue, then the order comes back with the reason. Orders with
the label `P0` go first, then `P1`, `P2` (the default) and `P3`.

## When something goes wrong

- **It never takes the order.** The order must name the helper exactly
  (`helper=Kim`), be written by an account the helper trusts (step 3), as an
  issue or a comment, and be outside any code block. The helper must be inside
  one of its `--hours`.
- **"No usable answer from GitHub".** GitHub or the network is away. The
  helper waits and looks again, and never takes "no answer" for "no work".
- **The session closed mid-order.** Start the loop again. The new session
  continues the order from its branch.
- **To stop.** End the Claude Code session. An order it took stays taken.
  Start the loop again to continue it, or ask the Operator to withdraw it.
