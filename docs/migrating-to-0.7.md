# Migrating a team to tigerharness 0.7

This is the runbook for moving a team from tigerharness 0.6.x to 0.7. 0.7
keeps the journal, Slack `notify` and `init`, and replaces what a strong
model and today's Claude Code do natively: the inbound Slack bridge gives
way to Remote Control, tiger-memory to each persona's notebook (Claude
Code's agent memory), the autodrive daemon to a systemd drive timer, and
workflow tasks to plain tasks. The reasons are in
[ADR 0014](adr/0014-slim-harness-for-a-strong-model.md); what changed is
listed at the end, under [CLI and config that changed](#cli-and-config-that-changed)
and the [0.7.0 release notes](#release-notes-tigerharness-070).

Read the whole page before you start. Placeholders: `<teams-root>` is the
folder that holds your team folders (and, for a scoped install, the venv);
`<team>` is one team folder. Run each step for every team under the root.

## At a glance

1. **Before you upgrade**, with 0.6.x still installed, finish this
   checklist. Its steps use commands that 0.7 no longer has, and the
   units they stop would fail in a loop on 0.7. On an editable install,
   merging or checking out 0.7 *is* the upgrade
   ([how to tell](#is-the-install-editable-then-merging-is-upgrading)),
   so the whole list comes before that.
   - [ ] Autodrive switched off and stopped in each team, no drive
     running, and no task in `journal/active/` still claimed
     ([step 1](#1-stop-drives-and-drain-the-journal)).
   - [ ] The Slack bridge's unit stopped and removed
     ([step 2](#2-retire-the-slack-bridge)).
   - [ ] The tiger-memory doctor's units
     (`~/.config/systemd/user/tigermemory-doctor*.service` and
     `.timer`), and any other unit or cron job that runs tiger-memory,
     disabled and removed with the scripts they run
     ([step 3](#3-stop-everything-that-runs-tiger-memory)).
   - [ ] The SessionStart hook that starts a memory sweep, and every
     `TIGER_MEMORY_*` entry in an `env` block, gone from
     `.claude/settings.json` and `.claude/settings.local.json` (step 3).
   - [ ] `tigerharness memory export` run in each team
     ([step 4](#4-export-and-curate-the-memory-stores)).
2. **Upgrade** the install, then run `uv sync` in the teams root. An
   editable install keeps the console scripts 0.6.x installed, such as
   `.venv/bin/tiger-memory`, until `uv sync` reinstalls the package.
3. **After you upgrade**: `init --refresh` each team and act on its notes,
   bring `AGENTS.md`, the agent files and the charter current, delete the
   leftovers, install the drive timer and Remote Control, and check the
   team end to end.
4. **To roll back**, release every claimed task first.

## Before you upgrade

These steps are the detail behind the [checklist](#at-a-glance) above;
tick it off as you go. Keep a copy of everything you remove outside git
(unit files, the teams root's bridge files, the `.env` lines): rolling
back needs them.

### Is the install editable? Then merging is upgrading

If the team's venv installs a tigerharness checkout in editable mode,
merging 0.7 into that checkout, or checking it out, *is* the upgrade: the
next process that imports tigerharness (a bridge restart, an autodrive
tick, a SessionStart hook) loads 0.7. Do every step in this section
before you merge.

To tell, run `uv pip show tigerharness` (or `pip show tigerharness`) with
the team venv's Python: an editable install prints an
`Editable project location:` line naming the checkout. The venv's
`tigerharness-*.dist-info/direct_url.json` says the same with
`"dir_info": {"editable": true}`.

### 1. Stop drives and drain the journal

0.7 records which process holds a task (an `owner` key) and reads a 0.6.x
claim, which has none, as crashed. A drive on 0.7 would therefore take
over a task that a 0.6.x session is still working, so nothing may be
driving when you upgrade.

1. In each team that runs autodrive, switch its auto-start off first, or
   the next command that queues work starts the daemon again: make
   `TIGERHARNESS_AUTODRIVE_AUTOSTART` `0` in `configs/.env`, and unset it
   in your shell if it is set there. Then run
   `tigerharness autodrive stop` from the team folder. This also ends a
   drive that is running, in the middle of its work. Its task keeps its
   log, and a drive on 0.7 resumes it, with two exceptions: a workflow
   task (number 5 below), and one that has used all its sessions (0.6.x
   gives a task three), which 0.7's `journal sweep` lists at its claim
   cap. For that one, `journal release <id>`, once you are on 0.7, allows
   one more drive.
2. Check `tigerharness journal list`: release each `in_progress` task with
   `tigerharness journal release <id>` so none is attached.
3. Leave the requests in `journal/deferred/` where they are. 0.7 never
   reads that inbox, but the refresh in
   [step 5](#5-refresh-each-team-and-read-its-notes) tells you how many
   are there. Then make each a task: `tigerharness journal new --title
   "<title>" --prd journal/deferred/<id>/payload.md`, with the title from
   the `deferred.json` beside it, and `--persona <Name>` when that file
   names one. Then delete its folder. (0.6.x's `journal materialize`
   makes most of them workflow tasks, which 0.7 does not run.)
4. Recurring schedules go too: list them with
   `tigerharness journal schedule list` and set up any you still need
   another way. 0.7 does not read `journal/schedule/`.
5. Finish unfinished workflow tasks on 0.6.x if you want them done. Tell
   the session to drive that task and no other: by itself it goes on
   through the queue, then materializes what is in `journal/deferred/`.
   On 0.7 they are listed as retired, never driven, and `journal abort
   <id>` closes them ([journal.md](journal.md#retired-workflow-tasks)).
6. Run `tigerharness autodrive status` once more: it must say `stopped`.

### 2. Retire the Slack bridge

0.7 keeps sending (`tigerharness notify text|file`, and
`python -m tigerharness.slack_bridge.notify` for services that call the
module) and drops the inbound Socket Mode bridge. Its unit runs
`python -m tigerharness.slack_bridge`, which 0.7 does not have, so
systemd would restart it in a loop.

1. Stop and remove the bridge unit that serves the teams root:

   ```bash
   systemctl --user disable --now slack-bridge-<root>-<hash>.service
   rm ~/.config/systemd/user/slack-bridge-<root>-<hash>.service
   rm -r ~/.config/systemd/user/slack-bridge-<root>-<hash>.service.d  # if it has a drop-in
   systemctl --user daemon-reload
   ```

   `ls ~/.config/systemd/user/slack-bridge-*` finds it.
2. In each team, copy the first `allowed_user_ids` entry of
   `configs/slack-bridge.yaml` into `configs/.env` as the **first** entry
   of `SLACK_ALLOWED_USER_IDS` (notify DMs the first id), then delete
   `configs/slack-bridge.yaml`. Until you do, and while PyYAML is
   installed, notify keeps DMing that file's first id, as it did under the
   bridge, and logs that the file is deprecated. `SLACK_CEO_USER_ID`, when
   set, beats both.
3. Delete the root's `slack-bridge.yaml` (the lane index) and
   `multi-bridge.env`.
4. Remove `SLACK_APP_TOKEN` and `TIGER_MEMORY_CLI` from each team's
   `configs/.env`. In the Slack app, revoke the app-level token and turn
   Socket Mode off. Keep the bot token: notify posts with it, and needs
   only the `chat:write`, `im:write` and `files:write` scopes. Keep
   `SLACK_NOTIFY_CHANNEL` too: the drive timer posts its [status
   feed](drive-timer.md#the-status-feed) there.

### 3. Stop everything that runs tiger-memory

0.7 has no `tiger-memory` command, so anything that runs it fails on
every run.

1. Units, timers and cron jobs. The doctor check runs as
   `tigermemory-doctor*.service` and `.timer`; find those and any others
   with

   ```bash
   ls ~/.config/systemd/user/tigermemory-doctor*
   grep -l 'tiger-memory\|tiger_memory' ~/.config/systemd/user/*.service ~/.config/systemd/user/*.timer
   systemctl --user list-timers --all   # a unit that runs a script names no tiger-memory
   crontab -l | grep tiger-memory
   ```

   then stop, disable and remove each, with the script it runs, and run
   `systemctl --user daemon-reload`.
2. The SessionStart hook that starts a memory sweep, in the team's
   `.claude/settings.json` or `.claude/settings.local.json`, and its
   script: remove both. Remove only that hook; another hook in the same
   group stays. Remove every `TIGER_MEMORY_*` entry (such as
   `TIGER_MEMORY_CONFIG`) from the same files' `env` block.

### 4. Export and curate the memory stores

`tigerharness memory export` copies each persona's tiger-memory stores
(`memories/<Name>/journal/`) into a notebook,
`.claude/agent-memory/<Name>/`. It reads the files itself and calls no
model, so it works the same before or after the upgrade; doing it now,
with the sweep stopped, means the stores no longer change underneath it
and every persona has a notebook the moment 0.7 runs. To use 0.7's
exporter before installing 0.7:

```bash
cd <team>
uvx --from 'tigerharness[all]==0.7.0' tigerharness memory export --dry-run
uvx --from 'tigerharness[all]==0.7.0' tigerharness memory export
```

After the upgrade the same commands are `tigerharness memory export`.

- It never writes into a non-empty folder. A persona that already has a
  notebook is skipped and reported: export it with `--persona <Name>
  --out <somewhere else>` and merge by hand.
- It skips a persona whose name is not one word, such as `Chuan Ying`,
  with a note. In 0.7 a name is one word, so rename that persona first,
  everywhere: `name`, `prompt_file` and `default_persona` in
  `configs/personas.yaml`, and its folders in `personas/` and `memories/`.
  A task already queued for it keeps the old name and would run without
  that persona's instructions: after the upgrade, and before you install
  the drive timer, queue it again under the new name and close the old
  one with `journal abort <id>`.
- It leaves out the team's event log, `memories/team/events.md`. Copy that
  file elsewhere if you want to keep it.
- It warns when a `MEMORY.md` passes 200 lines or 25 KB; only that much
  loads at session start.
- It only adds files. The stores stay as they were until you delete them
  (step 7), which is what makes rolling back possible.

Then curate each notebook before a persona relies on it: keep the
directives that still hold, reworded as guidance with the reason; merge
near-duplicates; treat topic notes as history
([native-personas.md](native-personas.md#curating-the-export)).

## Upgrade

- **A pinned install:** `uv add 'tigerharness[all]==0.7.0'` in the teams
  root (or edit the pin and run `uv sync`); with pip,
  `pip install -U 'tigerharness[all]==0.7.0'`. The `[memory]` and
  `[anthropic]` extras are gone; pip warns about them and installs
  without them.
- **One install for the whole computer:** `uv tool upgrade tigerharness`,
  or `pipx upgrade tigerharness`. The commands below are then
  `tigerharness ...`, without `uv run`.
- **An editable install:** merge or check out 0.7 in the checkout, then
  run `uv sync` in the teams root so the venv drops the bridge's
  dependencies and the `tiger-memory` script (`ls .venv/bin/tiger-memory`
  should then find nothing).

**Check:** `uv run tigerharness --help` lists `remote-control`,
`drive-timer`, `ask`, `notify` and `memory export`, and no `autodrive`,
`slack-bridge` or `tiger-memory` sub-command.

## After you upgrade

### 5. Refresh each team and read its notes

```bash
uv run tigerharness init --refresh --team-dir <team>
```

It updates the shipped files without overwriting edits: the bundled
skills (deleting `journal-autodrive`, `workflow-append-steps` and
`sweep-memory` where unedited), `.gitignore`, `journal/OPERATING.md`,
the shipped passages of `AGENTS.md`, the `.agents/skills` link, and the
new hooks: the hard-limits guard `.claude/hooks/hard-limits.py`, the board
watch and the stop check. It writes an agent
file, `.claude/agents/<Name>.md`, for each roster persona from its
`personas/<Name>/prompt.md`, and sets `autoMemoryDirectory` in
`.claude/settings.local.json` to the default persona's notebook. Then it
prints a note for everything it would not do itself. What to do with the
ones a 0.6.x team sees (any other note says what to do):

| Note says | Do |
|---|---|
| a retired skill was left in place | you edited it; delete it once you no longer need it |
| `AGENTS.md` still has a passage, reworded | edit it by hand (step 6) |
| `journal/OPERATING.md` was edited | delete it and refresh again to take 0.7's, then re-apply any edit you still want |
| `.claude/settings.json` runs the guard through an entry edited by hand (it prints the shipped entry) | put the shipped entry in its place under `hooks.PreToolUse`; until you do, no timer drive starts |
| `.claude/settings.json` could not be merged (it prints the entries it could not add) | the file is a symlink, not a JSON object, or has an odd `hooks` shape: add them by hand, the guard's under `hooks.PreToolUse` (without it the hard limits do not apply, and no timer drive starts), the board watch's under `hooks.SessionStart` (without it sessions do not wake when a task finishes), the stop check's under `hooks.PostToolUse` (without it a session does not hear a stop) |
| a persona name is not one word, or has no prompt to start from | write its agent file by hand, or rename it in the roster |
| another file in `.claude/agents/` already looks like a persona's (its file name or `name:` contains the persona's name or a roster alias), so no `<Name>.md` was written | rename that file to `.claude/agents/<Name>.md` and add `memory: project` to its front matter, or merge the two by hand. The match is loose: a file that only happens to contain the name (`listed.md` for a persona `Li`) also counts, so check the file it names |
| `.claude/agents/` holds files that match no roster persona | nothing; they stay as they are |
| the new agent files leave out prompt paragraphs that sent the persona to the briefing (with a count per file) | review those files in step 6: a removed paragraph may have carried other guidance too, such as a first-session reading list. `prompt.md` is unchanged |
| a prompt is one paragraph that names the briefing | its agent file is a whole copy; edit the briefing out by hand in step 6 |
| a persona runs on another vendor | Claude Code reads its agent file; call that vendor with `tigerharness ask` |
| `configs/personas.yaml` sets a model for the team (`default_model`) or a persona (`model:`) | nothing reads it in 0.7: delete those lines. A persona runs on the calling session's model (`model: inherit` in its agent file); to pin one, set `model:` there ([native-personas.md](native-personas.md#which-model-a-persona-uses)) |
| `autoMemoryDirectory` names another folder, or the file cannot be parsed | fix `.claude/settings.local.json` by hand |
| a settings file has a SessionStart hook naming tiger-memory or its sweep (`group 1 hook 2`: the position in `hooks.SessionStart`) | remove that hook and its script; other hooks in the group stay (step 3 was missed) |
| a settings file sets `TIGER_MEMORY_*` or `TIGERHARNESS_PERSONAS_CONFIG` in its `env` | delete those entries: nothing reads them |
| the user unit folder holds the tiger-memory doctor's units for this team | step 3 was missed: disable the timer, then remove the units and the script they run |
| a leftover of the bridge, tiger-memory, autodrive or workflows | delete it (step 7) |
| `journal/.autodrive.json` names a pid that is still running | the old daemon may still run (step 1 was missed). Look with `ps -p <pid> -o args`; if it is autodrive, `kill <pid>`, since 0.7 has no `autodrive stop`, before the drive timer starts |
| `journal/deferred/` holds entries | queue each as a task with `journal new`, then delete it |

The refresh changes none of the leftovers, never touches `personas.yaml`,
`.env` or the charter, and is safe to run again.

### 6. Bring `AGENTS.md`, the agent files and the charter current

The refresh copies text that was written for 0.6.x; these three still
describe the tiger-memory briefing, the sweep, Slack lanes or drive lanes
until you edit them.

- **`AGENTS.md`.** Where a note named a reworded passage, update it by
  hand, using `examples/tigers/AGENTS.md` in the tigerharness repository
  (0.7's template) as the model. It must tell a session to load a persona
  from its agent file and its notebook's `MEMORY.md`, and must no longer
  mention the briefing, the sweep, Slack drives or lanes.
- **The agent files.** Each body is the persona's old `prompt.md`, less
  the paragraphs that sent it to the briefing (the refresh counted them
  per file). Trim
  it to what the persona needs, about 4 KB (all of it loads with the
  persona), and give the reason for each rule rather than a capitalised
  "never". Replace memory instructions with the notebook
  (`.claude/agent-memory/<Name>/`). Then delete the old prompt with
  `git rm -r personas/<Name>/`; the refresh never deletes it. An agent
  file the refresh did not write (one made by hand) may lack the
  `model: inherit` line the refresh writes: add it, or pin a model there
  ([which model a persona uses](native-personas.md#which-model-a-persona-uses)).
- **The charter.** `init` never rewrites a charter, and one written by
  0.6.x sends each persona to `memories/<persona>/briefing/`. In
  `charter/README.md` replace the "Using team knowledge" sentence about
  memory and checklist item 4 with 0.7's wording:

  ```markdown
  Each persona also keeps its own notebook,
  `../.claude/agent-memory/<persona>/`: what it learned working here that
  the repo does not already record.

  4. Their own notebook's index,
     `../.claude/agent-memory/<persona>/MEMORY.md` (the default
     persona's loads at session start). It is most useful once you
     already know what the team is and what it works on.
  ```

  In `knowledge/README.md`, "Personal memory -- use
  `../memories/<persona>/`" becomes the same notebook path.

**Check,** from the team folder: this prints nothing, or only lines you
mean to keep:

```bash
grep -n -i 'briefing\|tiger-memory\|memories/\|sweep\|lane' AGENTS.md charter/README.md knowledge/README.md .claude/agents/*.md
```

and `wc -c .claude/agents/*.md` shows files near 4 KB.

### 7. Delete the leftovers

Once the notebooks are curated (step 4):

```bash
git rm -r --ignore-unmatch memories/ configs/tiger-memory.defaults.yaml
rm -rf memories/ configs/tiger-memory.defaults.yaml journal/.drive-sessions.json
rm -f journal/.autodrive.lock journal/.autodrive.log   # the old daemon's
rm -rf ~/.local/state/slack-bridge/<team>/   # the bridge's per-team state
```

`git rm` removes only what git tracks, such as the stores under
`memories/<Name>/journal/`. What 0.6.x kept gitignored stays on disk
after it (each `memories/<Name>/briefing/`, the sweep's state and staging
files, `journal/.drive-sessions.json`), so the `rm -rf` line removes the
rest.

Also delete from `configs/.env` the `TIGERHARNESS_AUTODRIVE_*`,
`TIGERHARNESS_JOURNAL_SLACK_DRIVES` and `TIGERHARNESS_PERSONAS_CONFIG` lines
(nothing reads them), and, if you no longer want them,
`configs/workflow.yaml` and `workflow/` (inert in 0.7). The old `memories/` rules in `.gitignore` can go once `memories/`
is gone. Run `init --refresh` again: it names anything still left.

### 8. Install the drive timer

The drive timer replaces autodrive: a systemd user timer that runs
`journal due` (a file walk) every few minutes, and a watcher that runs it
as soon as a task lands in `journal/active/`. Only when a task is
actionable does that start a `claude -p` drive, one at a time unless you
raise `tigerharness journal parallel` ([drive-timer.md](drive-timer.md)).
Two things autodrive did and the timer does not: it works only the team's
own `journal/` folder, so a journal kept elsewhere (`--journal-dir`,
`TIGERHARNESS_JOURNAL_DIR`) has to move there, and its drives always run
Claude, also for a persona with `vendor: chatgpt`.

```bash
uv run tigerharness drive-timer install --team-dir <team>
```

Pass the caps you want: drives are uncapped unless you give
`--max-budget-usd` or `--max-turns`. The drive needs `claude` trusted in
the team folder and signed in with the claude.ai login, and the guard
refuses to drive on anything that would bill the API
([drive-timer.md](drive-timer.md#billing-guard)). `install` also refuses
when the hard-limits guard is registered but its `python3` is not on the
unit's PATH.

Then prove it in two runs:

1. **Quiet skip.** With nothing actionable, `uv run tigerharness journal
   due; echo $?` prints 10. After the timer's first run (two minutes
   after install), `uv run tigerharness drive-timer status --team-dir
   <team>` shows `last check:` as `exec-condition`: the gate found nothing
   and no session started.
2. **One trivial task.** Queue a task whose brief asks for something small
   and checkable (append a line to a scratch file). The watcher starts a
   drive within seconds (`journalctl --user -u claude-drive-<slug>` shows
   it start). When it ends, check that `journal list` no longer shows the
   task, its folder is in `journal/done/` with a `worklog/` note, and the
   Operator got the `notify` DM.

### 9. Remote Control

0.7 adds an always-on Remote Control server per team, so the Operator can
open sessions in the team folder from the Claude app
([remote-control.md](remote-control.md)):

```bash
uv run tigerharness remote-control install --team-dir <team>
```

Run `claude` once in the team folder and accept the trust prompt, be
signed in with the claude.ai login, and run `sudo loginctl enable-linger
$USER` once so it runs while you are logged out. Turn on two-factor login
for the claude.ai account: it is what guards access now that the Slack
allowlist is gone.

A team that already runs a server (installed before the upgrade) needs a
restart from a terminal, `systemctl --user restart claude-rc-<slug>`, and
new phone sessions afterwards: a session loads the skills and `AGENTS.md`
when it starts. Running `remote-control install` again also brings the
unit current; it restarts the server only when the unit changed.

**Phone-session claim check.** From a phone session, queue a trivial task
and claim it (`tigerharness journal claim <id> --driver <Name>`), then
run `tigerharness journal status <id>`. The `owner` must carry a
`session_id`: under a Remote Control server one process runs every phone
session, and the session id is what tells them apart (a claim there
without one is refused). Release or finish the task afterwards.

### 10. Check the team end to end

| Check | Command (from the team folder) | Expect |
|---|---|---|
| Nothing left over | `uv run tigerharness init --refresh` | `Nothing to do -- ...`, or only notes you chose to keep |
| Guard registered | `grep -c hard-limits .claude/settings.json` | `1` |
| Notebook loads | `cat .claude/settings.local.json` | `autoMemoryDirectory` naming the default persona's notebook |
| Gate | `uv run tigerharness journal due; echo $?` | `10` on an idle queue, `0` with work |
| Timer | `uv run tigerharness drive-timer status --team-dir .` | `timer:` `active` with a `next` time, and `watcher:` `active (waiting, ...)` |
| Notify | `uv run tigerharness notify text "0.7 check"; echo $?` | the DM, `0` |
| Phone | `systemctl --user status claude-rc-<slug>` | `active (running)` |

## Rolling back

To go back to 0.6.2:

1. **Release every claimed task first, with 0.7.** `tigerharness journal
   list` shows them, as `in_progress` or `out of tries`; `tigerharness
   journal release <id>` detaches each, crashed ones included (one a
   session you left open still holds needs `--force`). A claim records an
   `owner` key that 0.6.2 rejects, so a task still claimed does not load
   there (0.6.2's sweep reports it as malformed). Released, blocked, answered and aborted tasks
   carry no `owner`. Resume or abort each paused task too: 0.6.2 does not
   know that state. And clear every wait (`tigerharness journal after <id>
   --clear`): 0.6.2 rejects the `after` key
   ([drive-timer.md](drive-timer.md#rolling-back) lists how to find them).
2. Stop 0.7's drives from a terminal:
   `tigerharness drive-timer remove --team-dir <team>`. A Remote Control
   server can stay (0.6.2 does not manage it; `remote-control remove`
   takes it away).
3. Put 0.6.2 back in the venv.
   - **A PyPI install:** `uv add 'tigerharness[all]==0.6.2'` in the teams
     root (with pip, `pip install 'tigerharness[all]==0.6.2'`). Keep
     `[all]`: a bare `==0.6.2` leaves out the bridge's Slack libraries and
     PyYAML, and `[memory]` brings only PyYAML.
   - **An editable install** (the teams root's `pyproject.toml` points
     `[tool.uv.sources]` at a checkout): a version pin changes nothing,
     because the venv runs whatever the checkout holds. Check the old
     code out, then sync:

     ```bash
     git -C <checkout> checkout <pre-upgrade-commit>   # or v0.6.2
     uv sync                                            # in the teams root
     ```

     `uv sync` reinstalls the package, which brings back the
     `tiger-memory` script and the bridge's dependencies.
4. Restore the team files 0.7 changed, from the team repository's last
   commit before the upgrade:

   ```bash
   git checkout <pre-upgrade> -- .claude AGENTS.md .gitignore ':!.claude/agent-memory'
   rm journal/OPERATING.md
   uv run python -c 'from pathlib import Path; from tigerharness.journal.operating_template import OPERATING_MD; Path("journal/OPERATING.md").write_text(OPERATING_MD, encoding="utf-8")'
   uv run tigerharness init --refresh --team-dir <team>
   ```

   The first line puts back the 0.6.x skills (the refresh deleted the
   retired ones), `settings.json` with its SessionStart hook, `AGENTS.md`
   and `.gitignore`; `:!.claude/agent-memory` keeps the notebooks as they
   are now, so nothing saved to them since is lost. `journal/OPERATING.md`
   is gitignored, so git cannot restore it, and 0.6.2 never replaces a
   copy it did not ship; the next two lines delete 0.7's and write
   0.6.2's (0.6.2 would otherwise write it only on the next
   `journal new`). The refresh, run with 0.6.2, brings the skills and
   `.gitignore` to 0.6.2's.
5. Restore the rest the cutover removed. From git: `memories/`,
   `personas/<Name>/prompt.md`, the charter, `configs/slack-bridge.yaml`,
   and the sweep hook's script if it lived outside `.claude/`. From your
   copies: the root's `slack-bridge.yaml` and `multi-bridge.env`, the
   `.env` keys (`SLACK_APP_TOKEN`, `TIGERHARNESS_AUTODRIVE_*`), and the
   tiger-memory units.
6. In the Slack app, turn Socket Mode back on and make a new app-level
   token if you revoked the old one. Regenerate the bridge unit with
   0.6.2: `tigerharness slack-bridge gen-service --teams-root
   <teams-root>` prints the unit on stdout and its path on stderr; write
   it there, then `systemctl --user daemon-reload` and
   `systemctl --user enable --now <unit>`.
7. `tigerharness autodrive start` in each team that drove itself.

What stays: the export only added files, so the stores are as they were,
but notes saved to a notebook since then are not copied back. The agent
files, the notebooks, `autoMemoryDirectory` and the hard-limits guard are
harmless to 0.6.2 (the guard is a standalone script), so you may leave
them. `journal/.locks/` is never read by 0.6.2.

## CLI and config that changed

| 0.6.x | 0.7 |
|---|---|
| `tigerharness autodrive start\|stop\|status` (alias `ad`), `TIGERHARNESS_AUTODRIVE_*` in `configs/.env` | `tigerharness drive-timer install\|show\|remove\|status\|limit\|usage`; its settings are install flags (`--interval`, `--model`, `--max-budget-usd`, `--max-turns`) |
| (none) | `tigerharness journal due`: the timer's read-only gate; exit 0 work is due, 10 nothing is (or every drive slot on the computer is in use, or the Claude plan is used to the team's line), 255 a person is needed |
| (none) | `tigerharness journal usage [--five-hour N] [--weekly N]`: a team's own usage lines, in `journal/usage-lines.json`, which win over the computer's (`drive-timer usage N`). A 0.7 build without this command (GitHub's `main` of 2026-12-10 to 2026-12-20, or an undo to one) never reads that file, so under it the team's drives pause at the computer's line |
| `TIGERHARNESS_JOURNAL_SLACK_DRIVES`, `claim --allow-api-drive`, the rule against driving from `claude -p` | gone: any session may drive. The one guard is billing: `journal due` exits 255, and `claim` inside the timer's unit exits 2, when a session would bill the API |
| drive lanes: the sweep's `[mine]` view, `claim` / `step-done` exit 3, `--any-lane`, the `handoff:` cue | gone: any session takes any task, and a drive always runs Claude, whatever the persona's `vendor`. `--driver` stays on `sweep`, `claim` and `release` as the record of who drove |
| `journal defer`, `journal materialize`, `journal schedule add\|list\|rm` | gone: queue with `journal new`; `journal/deferred/` and `journal/schedule/` are not read |
| `kind=workflow`: `journal new --kind workflow`, `--playbook`, `--team`, `--captain`, `--task-brief`, `--brief-file`, and the verbs `compile-context`, `compile-prompts`, `validate-graph`, `land-compile`, `compile-fail`, `compile-retry`, `append-steps`, `validate-personas` | gone: `--kind` takes only `task`. Old workflow tasks load, are listed as retired, and are never driven; `journal abort` closes them, 0.6.2 finishes them |
| `journal step-done --task --step --verdict APPROVE\|REVISE\|BLOCK --output` (a workflow graph step) | `journal step-done --task --step --output [--persona] [--verdict pass\|fail\|n/a]`: records one finished step of a `kind=task` (an independent review, say) under the assigned persona or `--persona`; changes no state |
| `journal abort <id>` (workflow tasks) | `journal abort <id> [--reason] [--now]`: any kind, from `active/` or `needs_input/`; refuses a task a live session holds |
| `journal new --early-exit`; a drive cascading through a task's sessions and then the queue | gone: one task per drive. `max_sessions` (default 5) caps how many drives may claim a task before it waits for a person |
| `sweep` / `claim --stuck-timeout`, `TIGERHARNESS_JOURNAL_STUCK_TIMEOUT`, the heartbeat fields | gone: `claim` records the session's process as `owner`; busy while it runs, crashed once it is gone |
| `journal claim --drive-thread`, `TIGERHARNESS_SLACK_THREAD_TS`, `journal/.drive-sessions.json` | gone with tiger-memory; `--drive-thread` is a usage error (exit 2) |
| `tigerharness slack-bridge text\|file`, `sb text\|file` | `tigerharness notify text\|file` (same flags) |
| `tigerharness slack-bridge gen-service`, `compact-idle`, `python -m tigerharness.slack_bridge` | gone with the bridge; `python -m tigerharness.slack_bridge.notify` stays |
| `tigerharness init --multi-team` / `--no-multi-team` | gone: `init` writes no bridge files. `--no-slack` still skips `configs/.env` |
| `tigerharness tiger-memory ...`, `tm ...`, the `tiger-memory` script | gone: no sweep, briefing, `doctor`, `pin` or `forget`. `tigerharness memory export` copies the stores into notebooks once |
| `tigerharness init --no-memory` | gone (exit 2): `init` writes no tiger-memory files |
| `init --persona <N>` writes `personas/<N>/prompt.md` | it writes the agent file `.claude/agents/<N>.md` and sets `autoMemoryDirectory`; `init --refresh` makes agent files from old prompts |
| a persona name with a space | refused: it names the agent file, and Claude Code takes an agent's name as one word |
| `dismiss` of a persona removes `personas/<N>/` and `memories/<N>/` | it also removes `.claude/agents/<N>.md` and the notebooks; a bridge left from 0.6.x is named, never torn down |
| personas.yaml `personas_dir`, `cwd`, `prompt_file`, `extra.add_dirs` | unused (only the bridge read them); keep or drop them |
| personas.yaml `default_model` and a persona's `model:` | not read: a persona's model is the `model:` line of its agent file, which `init` writes as `inherit` (the calling session's model). `init --refresh` names a roster that still sets one |
| `tigerharness init --model`, and the model question `init` asked for a new team | gone (`--model` exits 2): `init` asks for the vendor only. `drive-timer install --model` and `ask --model` still pick a model for a drive or a call |
| the `journal-autodrive`, `workflow-append-steps` and `sweep-memory` skills | retired: `init --refresh` deletes an unedited copy and names an edited one |
| `[slack]` extra (`slack-bolt`, `aiohttp`, `python-dotenv`), `[memory]`, `[anthropic]` | `[slack]` is empty; `[memory]` and `[anthropic]` are gone; `[all]` is just PyYAML |
| `agent_sdk` backends `anthropic_sdk`, `openai_sdk` | gone (they bill per token); `claude_p` and `codex_exec` remain |
| `status.json` | gains `owner`, `after`, `stop_asked` and the state `paused`; `compile_*`, `playbook_name`, `schedule_*`, `early_exit` and the heartbeat fields are read and dropped on the next write |

## Release notes: tigerharness 0.7.0

<!-- The text of the v0.7.0 GitHub Release (there is no CHANGELOG file). Pasted there, only full links work and every line end shows: one line per paragraph. -->

tigerharness 0.7 is a smaller harness for a stronger model. It keeps what no model supplies on its own (durable task state, human control, an independent check, a way to reach the Operator) and hands the rest to Claude Code. The source shrank from about 38,500 lines to about 22,500.

**0.7 breaks 0.6.** The inbound Slack bridge, tiger-memory, autodrive, drive lanes and workflow tasks are gone, and a 0.6 team needs a few steps to move over (below). Not ready? Pin `tigerharness[all]==0.6.2`: it stays on PyPI.

### Retired, and what to use instead

| Gone in 0.7 | Use instead |
|---|---|
| The inbound Slack bridge (Socket Mode, lanes, thread persistence, idle compaction, `gen-service`) | Remote Control: open a session in the team from the Claude app. Slack only sends: `tigerharness notify`, the new name of `slack-bridge text\|file` |
| tiger-memory: its CLI, sweep, briefing and the `[memory]` extra | a notebook per persona (Claude Code's agent memory); `tigerharness memory export` copies the old stores over once |
| The autodrive daemon | `tigerharness drive-timer`: systemd starts a drive when a task is due |
| Drive lanes: a persona with `vendor: chatgpt` worked on Codex | every drive runs Claude, and any session may work any task. Call Codex for one prompt with `tigerharness ask codex` |
| `kind=workflow` tasks and their compiler | plain tasks, with an independent review before done. Old workflow tasks are listed as retired and never driven |
| The journal's `defer`, `materialize` and `schedule` verbs | `journal new` |
| A persona's `personas/<Name>/prompt.md`; `default_model` and `model:` in the roster | its agent file, `.claude/agents/<Name>.md`, with its own `model:` line (`inherit`: the model of the session it works in) |
| The `anthropic_sdk` and `openai_sdk` backends and the `[anthropic]` extra | `claude_p` and `codex_exec`, which run on your subscriptions |

Every command, flag, setting and file that changed: [CLI and config that changed](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/migrating-to-0.7.md#cli-and-config-that-changed).

### Moving a 0.6 team to 0.7

Do steps 1 to 4 before the upgrade: 0.7 has no `autodrive stop`, and a bridge or a memory sweep left running only fails on it. Teams that share one install move together, so do them in each. Each step in full, with its checks, and the way back to 0.6.2: [the migration guide](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/migrating-to-0.7.md).

With 0.6 still installed:

1. Stop autodrive for good: set `TIGERHARNESS_AUTODRIVE_AUTOSTART=0` in `configs/.env` (queueing a task would start it again), then run `tigerharness autodrive stop` (it also cuts off a drive that is running). Release each task still `in_progress` (`tigerharness journal release <id>`). Leave what is in `journal/deferred/`: you queue it again in step 5.
2. Stop and remove the Slack bridge's systemd unit. Move the allowed Slack user id from `configs/slack-bridge.yaml` to `SLACK_ALLOWED_USER_IDS` in `configs/.env`.
3. Stop and remove whatever runs tiger-memory: the doctor's timer and service, and the SessionStart sweep hook in `.claude/settings.json`.
4. Copy the memories into notebooks: `uvx --from 'tigerharness[all]==0.7.0' tigerharness memory export`. It skips a persona whose name is not one word: rename it first, in `configs/personas.yaml` and its folders in `personas/` and `memories/`.

Then upgrade (`uv add 'tigerharness[all]==0.7.0'` in a teams folder with its own install, `uv tool upgrade tigerharness` for one install on the whole computer), and in each team:

5. Run `tigerharness init --refresh`, and do what each of its notes says. It adds the hard-limits guard's entry to `.claude/settings.json` itself. One note counts the requests in `journal/deferred/`: make each a task with `tigerharness journal new`. Then bring `AGENTS.md`, the agent files and the charter up to date.
6. `tigerharness drive-timer install` for unattended work, and `tigerharness remote-control install` for your phone.

### New

- **Remote Control** (`tigerharness remote-control install|show|remove`): an always-on Claude Code Remote Control server per team, a systemd user unit, so the Operator can open sessions in the team folder from the Claude app. `init` offers it for every new team.
- **The drive timer** (`tigerharness drive-timer install|show|remove|status|limit|usage` and `tigerharness journal due`): works the journal on a systemd timer, and at once when a task lands. An idle check costs a file walk; a drive is one `claude -p` session on one task; failures DM the Operator. Off by default.
- **Guards on unattended work.** Drives refuse to run when a session would bill the API instead of the claude.ai subscription. They also pause when the Claude plan's 5-hour or weekly limit is 75% used (`drive-timer usage N` changes it for every team; `journal usage --five-hour N --weekly N` sets one team's own), as far as that can be read, and go on by themselves after the reset ([the usage line](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/drive-timer.md#the-usage-line)).
- **Several tasks at once**: `tigerharness journal parallel N` (default 1) per team, inside a drive limit the computer's teams share (`tigerharness drive-timer limit N`, default 3). `journal new --after <id>` and `journal after` make a task wait for another.
- **Stopping a task safely** (`tigerharness journal stop|resume <id>`): `stop` lets its session finish the step it is on, told by a hook (the stop check); `stop --now` ends its drive at once, as does `abort --now` ([stopping a task](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/journal.md#stopping-a-task)).
- **A status feed**: with `SLACK_NOTIFY_CHANNEL` set, each drive gets a thread in that channel ([the status feed](https://github.com/DingyuZhou/TigerHarness/blob/main/docs/drive-timer.md#the-status-feed)), and one message there always shows the board.
- **A hard-limits guard**, `.claude/hooks/hard-limits.py`, run by Claude Code before every Bash and file-edit call in the team folder: it denies force-pushes, pushes to `main`, tags pushed in bulk, remote deletes, blanket adds, `--amend`, `--no-verify` and `sudo`, and asks before Claude's edit tools change a file outside the write zones.
- **A board watch**, `.claude/hooks/board-watch.py`, started by Claude Code with every session in the team folder (terminal, VS Code or phone): when a task on the board finishes, the session wakes and tells you, reading none of the task's files itself (until 2026-12-24 it also queued a final check, `journal final-check`, which still works). A finish while no session was open is reported by the next one.
- **Native personas**: each persona is an agent file, `.claude/agents/<Name>.md`, with a notebook in `.claude/agent-memory/<Name>/`; the default persona's notebook loads through `autoMemoryDirectory`.
- **A second opinion** (`tigerharness ask codex|claude`): one prompt to another vendor's CLI, read-only by default, for an independent review. A Claude reviewer gets file tools only, inside `--cwd`: no shell, web or account tools.
- **A README an AI can set a team up from**, step by step, with a check after each step.

### Changed

- A claim records the claiming process (and session); a task is busy while it runs and crashed once it is gone. A per-task lock makes `claim` a compare-and-set.
- One task per drive; `max_sessions` caps the drives that may claim a task.
- `journal step-done` records a step of a `kind=task` under any roster persona; `journal abort` closes any task with a reason; `--journal-dir` works after a `journal` verb too.
- `tigerharness notify` prints `Sent to Slack.` when Slack took the message, and `--log` sends routine news to the team's log channel. A drive DMs the Operator only what they need to act on or would want to know. Slack's own `<address|label>` links and `<!channel>` mentions in a text you send now show as typed.
- `OPERATING.md` is under 10 KB, and the bundled skills give reasons instead of capitalised rules. Review scales with risk: one independent reviewer by default, three for releases, migrations, and anything touching memory, auth or money.
- `init --refresh` also installs the three hooks' files, writes agent files from old prompts, sets `autoMemoryDirectory`, re-renders the drive timer's units, and names the leftovers of removed features.
- `init --model` is gone, and persona names are one word.

**Requirements:** Python 3.11+ on Linux (systemd user units, `/proc`), and the Claude Code CLI signed in with the claude.ai login.
