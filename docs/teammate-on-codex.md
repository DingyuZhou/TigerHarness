# One teammate on Codex

A team on a Claude plan can have a teammate who always works on a ChatGPT plan,
with OpenAI's Codex: a tester, say, so that another AI than the one that wrote
the code tries to break it. One line in the roster does it, and taking the line
out takes it back. Everything else stays one team: one task list, one timer, one
guard, the same notebooks.

You need a team that works already ([README](../README.md)), a paid ChatGPT plan
and the [Codex CLI](https://github.com/openai/codex). The page uses the team
`tigers` in `~/teams` and a new teammate `nora`: put your own names in their
place. It needs TigerHarness 0.9 or newer: `tigerharness --version` says which
you have, and [the upgrade guide](upgrading.md) brings an older one up to date.

(The other way round, a teammate on Claude in a team on ChatGPT, is meant to work
the same, with `vendor: claude` and `tigerharness vendor test claude`. So far only
this page's way was tried with both real tools.)

## 1. Codex, once

```bash
codex login          # choose "Sign in with ChatGPT"
tigerharness vendor test codex
```

The test takes a minute or two and a little of the ChatGPT plan, and asks first.
It sees whether the guard works with your version of Codex; no job starts there
by itself before that.

**Check:** its last line starts with `Passed`. If not, see
[codex-team.md, step 4](codex-team.md#4-test-codex-once). An API key or bought
credits stop unattended work there too, on purpose.

## 2. The teammate, and the line

A teammate you have already? Leave the first command out.

```bash
cd ~/teams
tigerharness init --team tigers --persona nora --yes \
    --traits "a careful tester who tries to break what others built"
```

(Its "Next steps" can wait.)

Open `~/teams/tigers/configs/personas.yaml`. Under `- name: nora` there is a line
that starts with `# vendor:`. Make it:

```yaml
    vendor: chatgpt
```

## 3. Refresh, yourself

```bash
cd ~/teams/tigers
tigerharness init --refresh --team-dir ~/teams/tigers
tigerharness vendor team
```

Run it in a terminal, or say it in a chat that you opened. A job that runs by
itself cannot do this step for you: a line in a file alone must not use another
plan of yours.

**Check:** `vendor team` shows `nora` on `Codex`. At its end the refresh says what
is left for you, if anything: the test of step 1, or `tigerharness drive-timer
install`. With the timer on, `tigerharness drive-timer status` has a line `may also
start Codex`.

**Is the timer not on yet?** It has to be, since only it can start Codex. It starts
the waiting tasks of the whole team, not only nora's, and its jobs do not ask you
before each step: the guard refuses risky git commands and edits outside the
team's and the project's folders, but it is a seat belt, not a wall
([security.md](security.md)). If that is fine with you, run `tigerharness
drive-timer install` in the team's folder. To let it work while you are logged
out, run `sudo loginctl enable-linger $USER` once.

Is the team's folder in git? Commit what the refresh changed there: the roster,
`AGENTS.md`, `.gitignore`, `.claude/` and `.codex/`.

## 4. Give them work

```bash
cd ~/teams/tigers
cat > /tmp/look.md << 'EOF'
# Look at our charter as a newcomer

Read charter/README.md. Write knowledge/questions.md: the three things a new
teammate would still have to ask.
EOF
tigerharness journal new --persona nora --prd /tmp/look.md
```

**Check:** after a few minutes `tigerharness journal list` shows the task as
`done` (or `No active tasks`, once it is filed away), and
`cat knowledge/questions.md` shows three questions. If not, `tigerharness journal
due` says what the task waits for, and `tigerharness drive-timer status` whether
the timer is on.

**Have them test what another one builds:** say so in the brief ("then have nora
test it"). The builder gives nora a job, lets its own task go, and picks it up
again with her findings once she is done. Nobody has to stay in a chat for that.

## What is different for this teammate

- **Their tasks use the ChatGPT plan,** and wait once 75% of its 5-hour or weekly
  limit is used (or your own numbers: `tigerharness journal usage`); everybody
  else's use the Claude plan. When one plan is at its line, the other's work goes
  on, and nobody takes over what waits.
- **The timer starts their tasks, one at a time.** A worker (a chat that takes one
  task after another) leaves them alone, and leaves a place free for them.
- **They are not a helper in a chat or in a colleague's task.** A helper is
  always the AI it is called from. So a colleague gives them a job, or asks a
  question that only needs reading (`tigerharness ask codex`).
- **No web pages:** a task that needs one asks you.
- **Their notebook stays where it is,** `.claude/agent-memory/nora/`: Codex loads
  none by itself, so each job is told to read it first. Notes that git does not
  have get a dated copy before the first job on another tool
  ([more](vendors.md#a-personas-notebook)).
- **Their model** is Codex's default, or the one you name in the `model:` line of
  `.claude/agents/nora.md`, such as `gpt-6.2-sol`
  ([which ones there are](codex-team.md#every-day)).
- **After an update of Codex,** run `tigerharness vendor test codex` again. Until
  then their tasks wait.

More, and what each file is for:
[A teammate on another vendor](drive-timer.md#a-teammate-on-another-vendor).

## Back to Claude

Put the `#` back before `vendor:` in `configs/personas.yaml`, and refresh:

```bash
tigerharness init --refresh --team-dir ~/teams/tigers
```

Tasks of theirs that wait are then worked on Claude. A model of Codex's in their
file is passed over there.
