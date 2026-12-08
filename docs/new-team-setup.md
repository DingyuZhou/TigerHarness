# new-team setup

## At a glance
- **What:** the day-one runbook — ordered steps that take a brand-new team
  from nothing to fully operational, each with a verification that **fails
  loudly** when the step did not take.
- **Who reads it:** an **AI persona working alongside the Operator**. The
  persona runs the commands and reads the output; the Operator supplies the
  things only a human can (Slack tokens, channel ids, the team's goal). Each
  step says which of the two is on the hook.
- **Why it exists:** a team can come out *half-configured and silent*. Two
  real symptoms from the Inkstone setup: the team never knew the journal
  **scaffold** and **unattended-drive** features existed, so work never entered
  the queue and nothing drove it; and the **ops-log channel** was never
  configured, so the 5-minute turn-progress heartbeats never appeared (the
  bridge that posted them was retired in 1.0). Both failed without an error
  message.
- **Must-not-miss:** `tigerharness init` is a **scaffolder, not an
  installer**. It writes files and stops. Everything that makes a team
  *live* — the Slack bot token, Remote Control, the drive timer — is a
  separate deliberate step below.
  A team that only ran `init` is a directory, not a team.
- **The 10 stages:** prerequisites → `init` → `configs/` → prompts + charter
  → Slack notify → Remote Control → drive timer → journal scaffold + the
  drive rail → tiger-memory → the final "is it alive?" checklist.

> **How to read a verification.** Every step ends with a command and the
> output that proves it worked. Where a feature's failure mode is *silence*,
> the check prints something that **differs** between the configured and the
> unconfigured team — a check that cannot fail is decoration, and that is
> exactly how the two Inkstone symptoms survived setup.

## Details

### Stage 0 — Prerequisites and install

Python 3.11+ and [`uv`](https://docs.astral.sh/uv/). TigerHarness has zero
hard dependencies; every integration is an optional extra, so **install the
extras for the features you intend to turn on** — memory in particular.

**You also need at least one vendor CLI on `PATH`**, because that is what
actually runs your personas. Since 0.6.0 each persona runs on a *vendor*
(ADR 0011): `claude` needs the `claude` CLI, `chatgpt` needs `codex`
(`vendors.py:93-96`). `init` warns when the vendor you pick has no CLI
installed (`init.init`, right after `create_team`) — it does not fail, so the team scaffolds fine
and then cannot drive anything. Install the CLI for whichever vendor you name in
Stage 1, and both if the team will be mixed. **Where to get them, and the
cold-boot `PATH` trap that bites under systemd, are in the
[README](../README.md#requirements)** — this stage deliberately does not
duplicate them.

The extras are declared under `[project.optional-dependencies]` in
`pyproject.toml`:

| Extra | Turns on |
|---|---|
| `slack` | nothing since 1.0: kept empty so old install commands work; `notify` (Stage 4) needs no extra |
| `memory` | **pyyaml — effectively mandatory, see below** |
| `all` | all of the above |

**`memory` is not a Stage 8 extra.** Its only content is pyyaml
(`pyproject.toml:32-34`), and pyyaml gates far more than tiger-memory's config:

- per-persona vendor/model resolution — without it `read_personas_yaml` logs a
  warning and returns `None`, so **every persona silently resolves to the
  built-in vendor `claude`** (`vendors.py:200-208`);
- `notify`'s read of the retired bridge's lane file (deprecated; see
  [notify.md](notify.md)), and the journal's roster and alias reads
  (`journal/scaffold.py:362` and its siblings).

Treat it as required.

**No extra is needed for either vendor.** Two backends are registered
(`agent_sdk/factory.py`): `claude_p` and `codex_exec`. Both are stdlib-only
subprocess backends, so the whole `chatgpt` half of per-persona vendors needs
just the `codex` CLI on `PATH`. The `anthropic` extra and its `anthropic_sdk`
backend were removed in ADR 0014; nothing on the shipped rails used them (even
the summarizer *named* "anthropic", `tiger_memory/summarizers/anthropic.py`,
calls `get_backend("claude_p")`).

A team that will use memory wants `[memory]` (or `[all]`, the same today).
Install bare and Stage 8 fails later, at import time, instead of here.

The Operator decides where the team lives. Two roots matter and they are
**not** the same directory:

- the **project checkout** (the TigerHarness source, if you are running from
  a clone), and
- the **teams root** — the parent directory your team folders sit in.

Install into the teams root. The README's
[Installation](../README.md#installation) section carries all three
strategies (scoped to one folder, global CLI, or from a clone); the scoped
form, which is the one that matches this runbook's layout, is:

```bash
mkdir -p <teams-root> && cd <teams-root>
uv init --bare
uv add 'tigerharness[all]'
```

Then confirm the CLI resolves:

```bash
uv run tigerharness --help
```

Expected: the sub-command list — `init`, `dismiss`, `tiger-memory (tm)`,
`journal (j)`, `remote-control (rc)`, `drive-timer (dt)`, `ask`, `notify`.
If `tigerharness` is not found, nothing below will work; fix this first.

That list is the whole of `_usage()` in `cli.py`, and it is complete for
what it claims — but the dispatcher behind it is a hand-rolled string match,
not argparse, so it accepts a few spellings `--help` never mentions:
underscore aliases (`tiger_memory`, `remote_control`, `drive_timer`).
Anything else exits **2** with `unknown command:` and the usage block,
including the retired `slack-bridge` and `sb`.

**Optional:** set `TIGERHARNESS_LOG_LEVEL` (read in `_logging.py`, valid
values `CRITICAL` / `ERROR` / `WARNING` / `INFO` / `DEBUG`) to `INFO` for the
setup session. It governs the CLIs that route through `configure_cli_logging`.

### Stage 1 — `tigerharness init`

`init` creates a persona inside a team folder, creating the team scaffold
first if it does not exist.

**Operator supplies:** the team name, the first persona's name, the team's
default model vendor, optionally a default model id, and the team's
one-sentence goal.

**On a NEW team, interactively, two questions come before the goal** — added in
0.6.0 with per-persona vendors (ADR 0011), and they are not in this runbook's
older transcripts:

1. `Which model vendor should this team use by default?` — a menu whose
   options carry literal backticks, ``claude (runs `claude`)`` /
   ``chatgpt (runs `codex`)``, default the first (`init._vendor_choices`,
   asked in `init.init`).
2. ``Default <vendor> model id (Enter for the `<cli>` CLI's own default)`` —
   free text, Enter accepts the vendor CLI's default (`init.init`).

Both are skipped by `--vendor` / `--model`, and both are skipped entirely on an
**existing** team (they are gated on `is_new_team`), where `init`, if you passed
`--vendor` / `--model`, instead prints a stderr note telling you to edit
`configs/personas.yaml` (`init.init`).

```bash
cd <teams-root>
uv run tigerharness init --team <Team> --persona <Persona> \
    --goal "<one sentence — why this team exists>"
```

#### Where it creates things — read this before you run it

`init`'s search root is `--dir`, which **defaults to the current directory**.
What happens next depends entirely on which flags you passed, and the trap is
that **the form this runbook prescribes above is the dangerous one.**

`discover_teams` is consulted in exactly one case: when `--team` *and*
`--team-dir` are both absent (`init.init`'s team-selection step). Then you get the team
picker, and because it treats any directory containing
`configs/personas.yaml` as a team, a bare interactive `init` run **from inside
an existing team folder lists that team first, at `default_idx=0`**, and
choosing it sets `final_team_dir = existing[idx]` (same step) — it
**cleanly extends** the team you are standing in. That path is safe.

The nesting comes from `--team`. With `--team <Team>` and no `--team-dir`,
`discover_teams` is never called at all; the code takes
`final_team_dir = (root / team).resolve()` (the `--team`-only branch of
`init.init`'s team-selection step). Run that from
inside `<Team>/` and `root` is `<Team>/`, so you get **`<Team>/<Team>/`** — a
nested team with its own `configs/personas.yaml` listing only the new persona,
while the outer team's roster stays exactly as it was.

That shape is the reason to care. The wreckage looks plausible: a directory
tree that reads like a team, a persona that resolves nowhere the Operator is
looking, and an outer roster that is *silently missing someone*. Nothing
errors. If you have already done it, the tell is a team directory whose name
appears twice in the path.

**So: run the `--team` form from the teams root (the parent), or pass
`--team-dir` explicitly.**

#### The flags that matter on day one

| Flag | Effect |
|---|---|
| `--team` | team name; skips the picker |
| `--persona` | persona name; skips the prompt |
| `--team-dir` | explicit team directory (default `<search-root>/<team>`) |
| `--dir` | where to search for existing teams (default `.`) |
| `--goal` | seeds the charter's Mission section with the Operator's words |
| `--vendor` | a **new** team's `default_vendor`: `claude` or `chatgpt`; skips the vendor prompt, and `--yes` takes `claude` (parsed in `init.main`, applied in `init.init`) |
| `--model` | a **new** team's `default_model` for that vendor; blank means the vendor CLI's own default (parsed in `init.main`, applied in `init.init`) |
| `--refresh-skills` | alias for `--refresh`, kept for older scripts — note it now syncs `.gitignore` too (`init.main`'s refresh branch, which prints a note saying so) |
| `--traits` | recorded **verbatim** in `prompt.md` for the persona to expand later |
| `--no-slack` | skip the Slack `.env` template (notify's bot token, Stage 4) |
| `--no-remote-control` | skip the team's Remote Control server (Stage 5); installed by default |
| `--no-memory` | skip the per-persona tiger-memory config |
| `--drive-timer` | install the journal drive timer (Stage 6); off by default, and `--yes` does not turn it on |
| `--yes` / `-y` | accept defaults non-interactively |
| `--refresh` | **not** a persona step — see Stage 9 |

`--traits` is recorded verbatim on purpose: the scaffolder makes **no model
calls**. Turning traits into a full persona prompt happens later, in the
persona's own first session.

#### What it creates

Team-level, via `create_team`: `.gitignore`, `configs/personas.yaml`,
`configs/tiger-memory.defaults.yaml`, `configs/.env` (unless `--no-slack`),
`configs/repos.yaml`, `skills/README.md`, `charter/README.md`,
`knowledge/README.md`, `AGENTS.md`, `CLAUDE.md`, and `.claude/` — which holds
`settings.json` (carrying `TIGERHARNESS_PERSONAS_CONFIG` pointed at
`configs/personas.yaml`) plus the bundled skills installed by
`install_bundled_skills`.

**Plus `.agents/skills`, which is easy to miss and load-bearing.**
`_scaffold_claude_dir` also creates the symlink
`<team>/.agents/skills -> ../.claude/skills` (helper
`init.ensure_agents_skills_link`). That symlink is **Codex's
only door to the team's skills** — Claude Code reads `.claude/skills`
directly, Codex reads `.agents/skills`. It can fail quietly: if something
non-symlink already sits at that path, or the symlink cannot be created, the
helper logs a warning and returns `None`, and a Codex
persona then simply has no skills. Stage 9's `--refresh` recreates it.

**Know these by name.** The bundled skills are the team's capability surface,
and a team that does not know a skill exists never uses it — that is Inkstone
symptom #1 in one sentence. `_CURRENT_SKILL_HASHES` is the manifest; it ships
**five**:

| Skill | What it is for |
|---|---|
| `drive-journal` | the driver — claim one task, work it, release it (Stage 7) |
| `journal-new` | schedule a task into the queue (Stage 7) |
| `sweep-memory` | run the team-wide memory sweep (Stage 8) |
| `slack-notify` | send a proactive Slack message or file (Stage 4) |
| `tigerharness-basics` | orientation for a persona new to the harness |

Read them in `.claude/skills/<name>/SKILL.md` after `init`. Stage 9's
`--refresh` keeps them current without clobbering hand edits.

Per-persona, via `add_persona`: `personas/<Persona>/prompt.md`, an appended
entry in `configs/personas.yaml`, and
`memories/<Persona>/tiger-memory.config.yaml` (unless `--no-memory`).

`AGENTS.md` is the vendor-neutral session bootstrap; `CLAUDE.md` imports it
so Claude Code loads the same content automatically.

#### What it deliberately does NOT create

This list is the difference between a scaffolded directory and a live team.

- **The Slack bot token.** The `.env` is a *template*. Real
  `SLACK_BOT_TOKEN` and user id values are Stage 4.
- **The drive timer.** Not installed unless you pass `--drive-timer` or say
  yes to its prompt; `--yes` does not install it. Stage 6 — this is Inkstone
  symptom #1.
- **An existing `.claude/settings.json`.** Only a *missing* one is created;
  an existing file is never rewritten.

`init` is idempotent and never clobbers: `_write_if_missing` skips any file
that already exists, and `add_persona` raises rather than overwrite a
persona whose `prompt.md` is already there.

**Verify:**

```bash
cd <teams-root>/<Team>
ls -a configs/ && cat configs/personas.yaml
```

**`-a` is load-bearing**: `configs/.env` is a dotfile, so a plain `ls configs/`
never lists it and you would conclude it is missing.

Expected: `personas.yaml`, `repos.yaml`, `tiger-memory.defaults.yaml` and
`.env`. Your persona should be listed in `personas.yaml`, and on a new team so should
`default_vendor` / `default_model` (Stage 2). If `personas.yaml` is missing,
the directory is not a team and every later `journal` command will resolve
somewhere else.

### Stage 2 — `configs/`

**Up to four files, all of them written by `init`.** The count depends on
your flags: `configs/.env` is written unless `--no-slack`
(`init.create_team`). (A `configs/workflow.yaml` from an older team is
no longer read by anything; see Stage 7.)

- **`configs/personas.yaml`** — the roster, plus the `default_persona` field
  the session bootstrap reads. Each entry may carry an `aliases:` list; the
  journal resolves persona names through that alias map, so an alias is the
  supported way to let the Operator address a persona by nickname.

  **It also carries the team's vendor policy, and this is the file where
  ADR 0011 lives.** A new team's header gets a `default_vendor` /
  `default_model` block (`init._PERSONAS_YAML_VENDOR_BLOCK`), and
  every persona entry gets two commented hints,
  `# vendor: default   # claude | chatgpt | default` and `# model: default`
  (`init._PERSONA_ENTRY`). Uncomment them to move one persona off
  the team default. The rules, read in `vendors.py`:

  - `default_vendor` is `claude` unless you said otherwise
    (`DEFAULT_VENDOR`, `vendors.py:85`), and a vendor maps to a backend:
    `{"claude": "claude_p", "chatgpt": "codex_exec"}` (`vendors.py:64-67`).
  - `""`, `default`, `inherit` and `team` all mean "not set, inherit"
    (`_INHERIT`, `vendors.py:90`).
  - **A persona that switches vendor and names no model does NOT inherit
    `default_model`** (`vendors.py:316-319`) — a model id belongs to one
    vendor, so it would be meaningless on the other. It falls back to that
    vendor CLI's own default.
  - The parse path is `read_personas_yaml` (`vendors.py:183-219`) ->
    `team_default_policy` (`:246-276`) -> `resolve_model_policy` (`:279-325`).

  **Scaffolded for a NEW team only** (`init.create_team`, which `init.init`
  calls only when `is_new_team`). On an existing team `init` ignores
  `--vendor` / `--model` with a stderr note instead (`init.init`) — so a team created
  before 0.6.0 has no vendor block and you add it by hand.
- **`configs/repos.yaml`** — the path-indirection map, written by
  `_scaffold_repos_yaml`. Prose and config reference paths relative to the
  team root; this file is the single place a machine-specific layout is
  recorded, which is what makes a team folder portable between machines.
  `init._detect_project_dir` auto-captures a nearby TigerHarness checkout: it walks
  up from the team dir at most 3 levels and, at each level, scans the
  *immediate child directories* of the **parent**, skipping the directory it
  came from, for a `pyproject.toml` matching
  `re.search(r'^name\s*=\s*"tigerharness"', text, MULTILINE|IGNORECASE)`
  — first hit in sorted order winning. Two consequences
  worth knowing: the test is **case-insensitive and not scoped to the
  `[project]` table**, so a `name = "TigerHarness"` anywhere in the file
  matches; and because the current directory is excluded, **a checkout sitting
  inside the team folder is never found**. When nothing matches it writes a
  **placeholder**, never a silent guess, *and* prints a stderr hint
  (`init._scaffold_repos_yaml`) — a louder signal at run time than the grep-for-`#`
  check below. A captured path is written
  **relative to the team root**, not absolute; that is what makes the team
  folder portable between machines, so a relative value here is correct and
  is not the failure mode.
- **`configs/tiger-memory.defaults.yaml`** — team-wide memory defaults.
  Stage 8.
- **`configs/.env`** — the Slack bot token and the user id `notify` DMs
  (Stage 4). Written unless `--no-slack`.

**Verify** the project path actually resolved rather than landing as a
placeholder:

```bash
cat configs/repos.yaml
```

Expected: an **uncommented `project:` key** naming the repo this team works
on, e.g. `project: ../../tigerharness`. The single thing that distinguishes
pass from fail is the leading `#`, because the placeholder is a *commented-out*
line:

```
# project: ../tigerharness  # <- set me: path to the repo this team works on
```

Absolute versus relative is not the signal — relative is the norm. A
still-commented `project:` means every persona instruction that says "the
project" points nowhere.

The file `init` writes is not just that one line: it carries a five-line
comment header and a `team_root: .` key as well (`init._scaffold_repos_yaml`), so a
`cat` that shows only `project:` means someone edited it down.

### Stage 3 — Persona prompts and the charter

`init` writes a **template** `prompt.md` per persona and a `charter/README.md`
seeded with TODO markers (the `--goal` text lands in the charter's Mission
section). Both are meant to be filled in — by the persona itself, in its
first interactive session, on the subscription rail.

**Operator supplies:** what the team is for; what each persona is good at;
the boundaries (which directories a persona may write to).

**Prompt *content* has no mechanical check, and cannot have one.** The
scaffolded `_PERSONA_TEMPLATE` is a complete, working prompt — it carries no
`TODO`, no placeholder token, nothing a grep can flag. That is deliberate (a
fresh persona is usable immediately), but it means a template prompt and a
finished prompt are indistinguishable to a machine. The check here is human:
open `personas/<Persona>/prompt.md` and confirm it describes a *specific* role
with explicit read/write boundaries. A team whose prompts are still templates
will *run*, and will behave generically. Nothing will ever tell you.

One thing in this stage **is** checkable, and it is worth running:

**The charter still has its TODOs.** `init` seeds `charter/README.md` with
four `TODO` markers; `--goal` replaces exactly one of them (the Mission
blockquote), leaving three:

```bash
grep -c TODO charter/README.md    # 4 = charter untouched; 3 = --goal only; 0 = filled in
```

Any non-zero count means the team's single entry-point doc is still partly
scaffold. This matters more than it looks: `AGENTS.md`/`CLAUDE.md` point every
persona at the charter first, so an unfilled `TODO` is read by every session.

### Stage 4 — Slack notify (optional)

Slack is outbound only since 1.0: personas, drives and services send DMs,
channel messages and files with `tigerharness notify`, and nothing listens
for replies. The inbound bridge was retired
([ADR 0014](adr/0014-slim-harness-for-a-strong-model.md)); a team on 0.6.x
removes it with [migrating-to-1.0.md](migrating-to-1.0.md). Skip this stage
if the team will not message anyone.

**Operator supplies:** a Slack app with a bot user, its bot token, and the
Slack user id notify should DM.

1. At [api.slack.com/apps](https://api.slack.com/apps), create the app, add
   the bot scopes `chat:write`, `im:write` and `files:write`, install it to
   the workspace and copy the Bot User OAuth Token (`xoxb-`). No Socket
   Mode, no app-level token.
2. In `configs/.env` (written unless `--no-slack`) set `SLACK_BOT_TOKEN` and
   `SLACK_ALLOWED_USER_IDS` (the first id is the DM target).

Notify parses the first `.env` it finds of `$TIGERHARNESS_SLACK_ENV`,
`./.env` and `./configs/.env`, so run it from the team root or point
`TIGERHARNESS_SLACK_ENV` at the file. The details are in
[notify.md](notify.md).

**Verify:**

```bash
cd <teams-root>/<Team>
uv run tigerharness notify text "setup check"; echo "exit=$?"
```

Expected: the DM arrives and `exit=0`. `exit=2` means notify found no token
or no user id (usually a different `.env`, or none); `exit=1` means Slack
refused the send, and the log line above it says why.

### Stage 5 — Phone access: Remote Control

The Operator reaches the team from a phone through Claude Code's Remote
Control: one always-on server per team, a systemd user unit whose
working directory is the team root. `init` installs it for a new team
unless you pass `--no-remote-control`; for an existing team run
`tigerharness remote-control install --team-dir <team>`. Setup, the
`claude` login it needs and the checks are in
[remote-control.md](remote-control.md).

**Verify:**

```bash
systemctl --user status claude-rc-<Team>
```

Expected: `active (running)`, and the team listed in the Claude app's
Remote Control sessions.

### Stage 6 — The drive timer

**This is Inkstone symptom #1: a team that does not know this exists never
drives itself.** The drive timer is a systemd user timer per team. Every few
minutes it runs `tigerharness journal due`, a read-only check that costs a
file walk. When work is due it starts one `claude -p` session in the team root
that runs the `drive-journal` skill. It replaced the autodrive daemon
([ADR 0014](adr/0014-slim-harness-for-a-strong-model.md)). This stage covers
setup only; [drive-timer.md](drive-timer.md) is the full reference.

It is **off by default**. Install it deliberately:

```bash
uv run tigerharness drive-timer install --team-dir <team-root>
```

or pass `--drive-timer` to `init`. `--yes` does not turn it on, and the
interactive question defaults to no, because the timer spends subscription
quota unattended and runs `claude` with `bypassPermissions`. Install options
(`--interval`, `--model`, `--max-budget-usd`, `--max-turns`) are in
[drive-timer.md](drive-timer.md#install-check-remove). Drives are uncapped
unless you give a cap; that should be a decision, not an accident.

**Before the first run:** run `claude` once in the team root and accept the
"trust this folder" prompt, and sign in with the normal claude.ai login. For
the timer to run while you are logged out, run
`sudo loginctl enable-linger $USER` once.

**Billing guard.** `journal due` exits 255 when there is work but a session
would not run on the subscription: `claude auth status` in the team root
does not show the claude.ai login (or a `claude setup-token` token from
`CLAUDE_CODE_OAUTH_TOKEN`); or an `ANTHROPIC_API_KEY`,
`ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_PROFILE` or any `CLAUDE_CODE_USE_*`
provider switch is set in the environment or in the `env` block of a Claude
Code settings file (managed, project up to the git root, or user); an
`apiKeyHelper` there; or a Console key (`primaryApiKey`) in
`~/.claude.json`. A file it cannot parse, or an `auth status` that does
not answer or shows nobody logged in, stops the drive too ("the billing
check could not be done").
The unit then fails, and `drive-timer report` DMs the Operator, at most
once a day for each kind of failure. Inside the unit, `journal claim`
makes the same check, refuses with exit 2, and leaves
`journal/.billing-refused` so the next gate fails and says why
([drive-timer.md](drive-timer.md#billing-guard)).

Scheduling verbs (`journal new`, `answer`) start nothing; the timer finds
the work on its next run.

Pause, resume, remove:

```bash
systemctl --user stop claude-drive-<team>.timer     # pause; `start` resumes
uv run tigerharness drive-timer remove --team-dir <team-root>
```

**Verify:**

```bash
uv run tigerharness drive-timer status --team-dir <team-root>
```

A team without a timer gets `no drive timer serves <team-root>` on stderr and
exit 1. An installed one prints `settings:`, `timer:` and `last drive:` lines;
the `timer:` line should read `active` with a `next` time. Then, from the team
root, `uv run tigerharness journal due` shows what the timer's gate sees:
exit 0 work is due, 10 nothing is, 255 the journal is unreadable or a session
would bill the API. The unit skips quietly only on 10; any other failure,
an old or broken tigerharness included, fails it and DMs the Operator.

### Stage 7 — Journal scaffold and the drive rail

**This is the other half of Inkstone symptom #1: work never entered the
queue because nobody knew how to put it there.**

The journal is the file-based execution backend. Its root resolves via
`default_journal_root`, in order: `TIGERHARNESS_JOURNAL_DIR`; else
`<cwd>/journal/` when the cwd is a team root; else `$XDG_STATE_HOME/
tigerharness-journal`; else `~/.local/state/tigerharness-journal`.

**Run journal commands from the team root.** From anywhere else the root
resolves to the XDG fallback and the work lands in a journal nobody reads.
`journal new` refuses that fallback (exit 2, naming the cwd) unless you pass
`--journal-dir` or set `TIGERHARNESS_JOURNAL_DIR` — a loud failure you should
prefer.

#### Getting work into the queue

```bash
# a task for one persona, from a PRD
uv run tigerharness journal new --kind task --persona <Persona> --prd <brief.md>
```

Other `new` flags: `--title`, `--slug`, `--max-sessions` (how many drives may
claim the task before it is blocked; default 5), `--autonomy` (`ask` |
`judgement`). `--early-exit` was removed with the session cascade (ADR
0014). `--kind` accepts only `task`: multi-persona workflow tasks (`--kind
workflow`, compiled from a `workflow/<playbook>.md` playbook) were removed by
ADR 0014, and nothing reads `workflow/` or `configs/workflow.yaml` any more.
A step another persona does inside a task (an independent review, say) goes
into that persona's memory through `journal step-done --persona` during the
drive.

From a phone session, a big ask is queued with the same `journal new --kind task` (the
journal-new skill's "Stay lean" section). `journal defer`, `journal
materialize` and `journal schedule` were removed by ADR 0014.

#### The drive rail — anyone may drive

**Any session may schedule and drive journal work, a phone (Remote
Control) one included.** The Slack-drives team setting of ADR 0013
(`TIGERHARNESS_JOURNAL_SLACK_DRIVES`) and `claim --allow-api-drive` were
removed by ADR 0014, and so was the rule against driving from `claude -p`.

The one guard left is billing (Stage 6). `journal due` refuses with exit 255
when there is work but a session would bill the API. `journal claim` makes the
same check only inside the drive timer's unit (`TIGERHARNESS_DRIVE_UNIT`
set): it refuses with exit 2 and changes nothing. Outside the unit, `claim`
does not check billing.

Driving verbs: `sweep` (archive done, classify in-progress as idle / busy /
crashed), `claim`, `release`, `step-done` to file one finished step's note
(under the assigned persona, or another roster persona via `--persona`),
`answer` to reopen a task parked on an Operator question, and `abort` to close
a task without finishing it. Their full flag sets are larger than the two or
three each that used to be listed here:

| Verb | Flags |
|---|---|
| `claim` | `--format`, `--driver`, `--drive-thread` |
| `release` | `--session-ref`, `--driver`, `--state`, `--output`, `--next-action`, `--question` |
| `step-done` | `--task`, `--step`, `--output`, `--persona`, `--verdict`, `--session-ref`, `--format` (and `--driver`, accepted and ignored) |
| `abort` | `--reason` |

#### `--driver` is the drive's memory label

`--driver <P>` names the persona the drive runs as. It resolves through the
roster and its aliases exactly like `step-done --persona`, so the entry lands
under the canonical name: an unknown name is refused (exit 2), and when the
roster cannot be read (PyYAML missing, a malformed `personas.yaml`) the name
is taken as given with a warning. On `claim` it writes that
persona's thin "I drove this" worklog entry and, with
`TIGERHARNESS_SLACK_THREAD_TS` set, registers the drive's Slack thread so
tiger-memory does not also ingest the drive transcript. On `release` it turns
on the completion gate: marking a `kind=task` done then needs `--output`, the
assigned persona's work note. `sweep` accepts it and only echoes it in
`--format json`; `step-done` accepts it and ignores it, for older AGENTS.md
copies that pass it everywhere.

It no longer decides which work a drive may take. The drive lanes of ADR 0012
(the sweep's `[mine]` view, `claim` exit 3, `--any-lane`, the `handoff:` cue)
were removed by ADR 0014: any session takes any task, and the session's own
vendor does the work.

There is no staleness threshold to tune. `claim` records the session's
process as the task's owner, and the sweep calls an attached task busy while
that process runs and crashed once it is gone
([journal-instant-resume.md](journal-instant-resume.md)).
`TIGERHARNESS_JOURNAL_STUCK_TIMEOUT` was removed with the heartbeat.

**Verify** — scaffold a real first task, then confirm the queue sees it:

```bash
uv run tigerharness journal new --kind task --persona <Persona> --prd <brief.md>
uv run tigerharness journal sweep
```

Expected: the sweep reports **1 pending** and lists your task as actionable. A
sweep that reports `0 pending` after a successful `new` means the two commands
resolved *different journal roots* — re-read the resolution order above. This
is the check that would have caught "work never entered the queue."

### Stage 8 — tiger-memory bootstrap and the sweep

Per-persona memory is what lets a persona carry knowledge across sessions.

`init` already did most of this: `add_persona` writes
`memories/<Persona>/tiger-memory.config.yaml`, and `_auto_init_tiger_memory`
then runs `tiger-memory init` as a subprocess to create the store and the
initial briefing. That subprocess is **non-fatal on failure** — so a memory
store can be quietly missing on a team that otherwise looks fine. Verify
rather than assume.

Every `tiger-memory` command needs a config: pass `--config <path>` or set
`TIGER_MEMORY_CONFIG`. Note the prefix is `TIGER_MEMORY_`, **not**
`TIGERHARNESS_` — a `TIGERHARNESS_*` grep will never surface it. Unset and
unpassed raises `ConfigError`.

The team-wide sweep is gated so that firing it often is cheap. `sweep-plan`
claims the sweep under a soft lease; the gate is a staleness floor
(`sweep.floor_hours`, default `DEFAULT_STALENESS_FLOOR_HOURS` = 24.0), a
per-wake persona cap (`sweep.max_personas`, default `DEFAULT_MAX_PERSONAS` =
3) and a lease (`sweep.lease_seconds`, default `DEFAULT_LEASE_SECONDS` =
1800.0). State lives in `SWEEP_STATE_FILENAME` = `.tiger-memory-sweep.json`.

**`sweep-plan` has three outcomes, not two**: `claimed`, `not_due` (inside the
floor with no own-persona sources — the cheap common case), or `busy` (someone
else holds the lease) — `sweep.py:171-183`. Only the first hands you a claim.

Each claim then ends in `sweep-complete` or `sweep-release`, and
**`sweep-complete` advances the team watermark only for a `scope: "team"`
claim.** An `own-only` run deliberately leaves it untouched
(`sweep.py:269-276`, `:317-323`), because bumping it would silently postpone the
team's floor-due sweep by a whole window every time one persona's sources fired.
`sweep-complete` is also **refused** — returning `False`, changing nothing — on
a claim-token mismatch, or while roster personas are still pending, unless
`force` is passed (`sweep.py:288-289` for the token check, `:294-315` for the
pending-persona refusal). So "I ran sweep-complete" is not the
same as "the watermark moved"; a team whose sweeps never seem to go quiet is
worth checking here first.

`rebuild` regenerates a persona's session-start briefing — `README.md`,
`MANIFEST.md`, `UNPROCESSED.md`, `must_remember.md`, `skill_index.md`,
`topic_index.md`, plus `skills/` and `topics/` detail files. It is **pure local
computation with no model or API call**, so it is always safe to run standalone
to refresh a briefing that has drifted behind the store.

It is not, however, *purely* a regeneration, and two side effects are worth
knowing before you reach for it:

- It writes a hidden `.fingerprint` over the store files
  (`FINGERPRINT_NAME`, `briefing.py:48`, written at `:115-117`). That is how a
  later rebuild can skip when nothing changed. Being hidden, it does not
  disturb the `ls` check below.
- It runs `check_all(cfg, store, fix=True)` first
  (`lifecycle.py:1342-1343`, inside `rebuild` at `:1312-1353`) and logs a
  warning naming any store it repaired. So a `rebuild` can quietly fix
  mechanical drift — good, but it means a store that "was fine after rebuild"
  may have been repaired rather than found clean. Read the log.

**Verify:**

```bash
uv run tigerharness tiger-memory --config memories/<Persona>/tiger-memory.config.yaml check
uv run tigerharness tiger-memory --config memories/<Persona>/tiger-memory.config.yaml doctor
```

**`check` is the pass/fail gate: expect exit 0**, meaning all three stores
parse. `check --fix` repairs mechanical drift and quarantines anything it
cannot repair to `<store>.rejected.md`.

**`doctor` is a report, not a gate — read its `FLAGS:` section, do not gate
on its exit status.** `doctor_report` collects every anomaly into one `flags`
list and `_cmd_doctor` exits 1 whenever that list is non-empty, so **a
correctly built team exits 1 on day one and keeps exiting 1 forever.** Two
flags are expected rather than wrong:

- `<Persona>: never swept (no done_at recorded)` — unavoidable on a
  brand-new team, which by definition has never swept. It clears after the
  first sweep.
- `topic slug collision: <slug> across <Persona>, <Persona>` — two personas
  independently owning a topic of the same name. Normal and desirable on any
  team that has worked together; the reference team carries 22 of these while
  perfectly healthy.

These are the flags that mean something is actually wrong:

- `<Persona>: briefing missing (run rebuild)` — fix with `rebuild`.
- `<Persona>: rejected file(s): ...` — content `check --fix` could not
  repair; open the `.rejected.md` file.
- `<Persona>: <store> over_overflow (<n> chars, max <m>)` — a store past its
  bound that compaction has not yet reclaimed.
- `<Persona>: config error (...)` — that persona's config does not load.
- `<Persona>: last compact-apply left still_over: <stores>`
  (`inspect_tools.py:322-326`) — the previous compaction ran and did **not**
  get the named store back under its bound. Distinct from `over_overflow`: that
  one says a store is too big, this one says the thing meant to fix it already
  tried and failed.

One format correction, since the collision flag is the one you will see most:
the slug field is **every distinct spelling joined by `/`**, not a single slug.
Entries are grouped by `_norm_slug` (`inspect_tools.py:283`, grouped at
`:372-374`, rendered `:383-386`), so a real line can read
`topic slug collision: drive-lanes/Drive-Lanes across Akagi, Anzai` — which is
two personas *and* two spellings, and still expected.

Then confirm the briefing a persona actually reads at session start exists:

```bash
ls memories/<Persona>/briefing/
```

Expected: `README.md`, `must_remember.md`, `skill_index.md`, `topic_index.md`,
`MANIFEST.md`, `UNPROCESSED.md`, and the `skills/` + `topics/` directories. If
this directory is missing, `_auto_init_tiger_memory` failed silently — run
`tiger-memory init` by hand.

### Stage 9 — Traps that fail quietly

Three ways a team ships inert. The first is an Inkstone failure; the rest
are the same class. (The other Inkstone failure, an unset ops-log channel,
went with the Slack bridge in 1.0.)

1. **The drive timer was never installed.** The queue fills and nothing
   drives it. The timer is off by default. → Stage 6's `drive-timer status`.
2. **`SSL_CERT_FILE` and `TIGERHARNESS_SLACK_ENV` are needed together for
   `notify`.** `_ssl_context` reads `SSL_CERT_FILE` — from `os.environ`, and
   then from the parsed team `.env` handed to it by `_load_creds`;
   `_read_slack_bridge_dotenv` reads `TIGERHARNESS_SLACK_ENV` to find that
   `.env` when it is not in the default location. `TIGERHARNESS_SLACK_ENV`
   itself can therefore never come *from* the file.

   A trust store you set only in the team `.env` reaches the notifier, and
   only the notifier: nothing exports it to the rest of the process or to
   child sessions. If you want a host-level trust store for everything a
   drive timer or Remote Control server spawns — `uv`, `git`, `curl` inside
   an agent session — put it in the supervisor's own environment: the
   `Environment=` / `EnvironmentFile=` of that unit, where a process-wide
   setting belongs. Older deployments got this by accident, via
   the `.env` injection described above.

   **Be precise about which half is exit-invisible, because the command below
   does report its failures.** `_cmd_text` returns **2** when creds are not
   configured and **1** when the send fails (`notify.py:534-543`), so a caller
   checking the exit status does catch both of those. The rung that degrades
   silently is **TLS trust**: an `SSL_CERT_FILE` that is missing, unreadable, or
   not a CA bundle logs a WARNING and *falls through to the next rung*
   (`notify.py:208-215`), and the send can then still succeed and **exit 0**. So
   the exit status is a real signal for creds and delivery, and no signal at all
   for which trust store you ended up on. → verify by sending yourself one real
   message and *reading the log as well as the exit code*:
   `uv run tigerharness notify text "setup check"`.
3. **Scaffold-time-only writes never refresh an existing team.** `init` writes
   with `_write_if_missing`, so a team scaffolded months ago does not gain
   newly-shipped files. `init --refresh` is the escape hatch (the
   `if args.refresh or args.refresh_skills:` branch of `init.main`). This is
   everything it touches:

   - **Bundled skills** in `.claude/skills/` (`init.install_bundled_skills`):
     a missing one is installed, one still byte-identical to a
     previously-shipped version (`_PRIOR_SKILL_HASHES`) is refreshed, and
     **a hand-edited one is left untouched** and listed. A retired skill
     (`journal-autodrive`, `workflow-append-steps`; `init._retire_skills`) is
     deleted when the team's copy matches a version tigerharness shipped; an
     edited copy is left in place and named.
   - **`.gitignore`** (`init.sync_gitignore`): every missing shipped line is
     appended under a
     ``# --- added by `tigerharness init --refresh` (shipped template) ---``
     header. Append-only: nothing is removed or rewritten.
   - **`journal/OPERATING.md`** (`init.refresh_journal_operating_md`):
     refreshed while it is an unedited shipped version, written when the team
     has a `journal/` without one, left alone with a note when edited. It
     never creates `journal/`.
   - **`AGENTS.md`** (`init.refresh_agents_md`): a passage a release changed
     is replaced only where the file still holds the shipped text exactly; a
     reworded one is named for you to update by hand.
   - **The `.agents/skills` symlink** is recreated when it is missing
     (`init.ensure_agents_skills_link`; `--refresh`'s own help says so too).
     That matters for any team scaffolded before the symlink shipped: without
     it a Codex persona has no skills at all (Stage 1).
   - **The hard-limits guard** `.claude/hooks/hard-limits.py`
     (`init.install_hard_limits_hook`): installed if missing, refreshed if it
     is an unedited earlier ship, left alone if hand-edited. When
     `.claude/settings.json` does not register it, or registers it without
     `|| true`, a note prints the entry or command to put there
     (`init._hard_limits_settings_note`). `init` never rewrites
     `settings.json` itself.
   - **The drive timer's units, only if the team already has them**
     (`init._refresh_drive_timer`, which calls
     `drive_timer.install(team_dir, start=False, refresh=True)`): re-rendered
     keeping their settings and the `claude` and `tigerharness` they run. A
     stopped timer is never started (a running one whose unit changed gets a
     `try-restart`). A unit edited by hand is left alone, with a note naming
     it and `tigerharness drive-timer install --force` as the way to take the
     new render (that drops the edit). "Edited" means its first-line render
     stamp, `# tigerharness-render: <sha256>`, does not match; a unit written
     before stamps counts as edited. **If the re-render fails** (for example
     the preflight of the team's `tigerharness` fails, or the guard's
     `python3` is not on the unit's `PATH`), the refresh prints
     `Drive timer (failed):` with the reason and **exits 1**.
   - **Leftover notes** (`init.leftover_notes`), one line each, nothing
     changed: `TIGERHARNESS_AUTODRIVE_*` and
     `TIGERHARNESS_JOURNAL_SLACK_DRIVES` keys in `configs/.env` (names only,
     never values), `configs/workflow.yaml`, playbooks in `workflow/*.md`,
     entries in `journal/deferred/`, a `journal/.autodrive.json` naming a
     pid that is still running, and what the retired Slack bridge left: the
     team's `configs/slack-bridge.yaml`, the parent's `slack-bridge.yaml`
     and `multi-bridge.env`, the `.env` keys `SLACK_APP_TOKEN`,
     `SLACK_NOTIFY_CHANNEL` and `TIGER_MEMORY_CLI`, and any
     `slack-bridge-*.service` unit whose config resolves into the parent
     ([migrating-to-1.0.md](migrating-to-1.0.md)).

   It does **not** touch `personas.yaml`, `.env`, prompts, the charter, or
   `.claude/settings.json`. `--refresh-skills` is a retained alias that now
   syncs `.gitignore` too (and prints a note saying so). Idempotent:

   ```bash
   uv run tigerharness init --refresh --team <Team>
   ```

   Expected when current (the no-op path of that branch):

   ```
   Nothing to do -- bundled skills and .gitignore are already up to date under <team>/.
   ```

   It may be followed by ` (N hand-edited skill(s) left unchanged.)`. When
   `.claude/settings.json` still lacks the guard (or its `|| true`), the line
   reads `Bundled skills and .gitignore are already up to date under <team>/;
   the settings.json step below is left.` instead, with the settings note after
   it. Any leftover notes print above it. And the no-op path is gated on
   nothing above having been written and the drive timer having nothing to
   report, the symlink included (`link is None`), so **a team missing its
   `.agents/skills` symlink will not print "Nothing to do"** even when every
   skill is current — it will report the work it did instead. Do not read
   that as drift.

### Stage 10 — Is the team actually alive?

Run all **eight** from the team root. Every one of them can fail.

| # | Check | Command | Alive looks like |
|---|---|---|---|
| 1 | Team resolves | `cat configs/personas.yaml` | your personas listed, `default_persona` set |
| 2 | Project path real | `cat configs/repos.yaml` | an **uncommented** `project:` key (relative is fine) |
| 3 | Notify sends | `tigerharness notify text "alive check"; echo $?` | the DM arrives and `0` prints (Stage 4) |
| 4 | Phone reaches the team | `systemctl --user status claude-rc-<Team>` | `active (running)` (Stage 5) |
| 5 | **Drive timer known** | `tigerharness drive-timer status --team-dir .` | `settings:`, `timer:` and `last drive:` lines, the timer `active` with a `next` time (Stage 6) |
| 6 | **Queue reachable** | `tigerharness journal list` (or `sweep` inside a drive) | counts matching what you scaffolded |
| 7 | Memory healthy | `tiger-memory ... check` | exit status 0 (**not** `doctor` — see Stage 8) |
| 8 | **Vendor CLI present** | `grep -E '^default_vendor\|^default_model' configs/personas.yaml` then `command -v claude` / `command -v codex` | the CLI named by your `default_vendor` resolves to a path |

Checks 5 and 6 are the two that stay silent when they fail (the third
Inkstone check, the ops-log heartbeat, went with the bridge). If you verify
nothing else, verify those.

**Check 5 can pass while the timer is paused.** A stopped timer still has
its units, so `status` prints the full report; read the `timer:` line. It
should say `active` and name a `next` time.

**Check 6 is the one that is not read-only, so this row names `list` first.**
See the note below.

**Check 8 is new, and it is a day-one silent failure.** A team whose
`default_vendor` names a vendor whose CLI is not installed scaffolds perfectly
and then cannot drive anything: `init` only *warns* about the missing CLI
(Stage 0), and every later symptom looks like something else. `claude` is the CLI
for `default_vendor: claude`, `codex` for `chatgpt`; check both if any persona
carries its own `vendor:`. A persona you put on `chatgpt` that still runs
`claude` means its `vendor:` never took effect, or pyyaml is missing
(Stage 0).

> **Why check 6 names `list` rather than `sweep`.** `journal sweep` archives
> every `done` task —
> `journal --help` describes it as *"archive done tasks, classify in_progress
> as idle/busy/crashed, summarise. Side-effecting."* On day one, with an empty
> queue that is yours, running `sweep` is fine and gives you the richer output.
> Once the team is working it is not a check you want to repeat casually, so the
> row names `tigerharness journal list`, which reads the same trays and changes
> nothing. Inside an actual drive, `sweep` is the right form.

### Appendix — environment variable inventory

Audited from source, **re-measured for the Slack bridge's retirement**
(ADR 0014). The bridge took its tokens, lane, watchdog, catch-up,
idle-compaction, progress-channel and attachment variables with it, as the
earlier 1.0 work took autodrive's knobs, `TIGERHARNESS_JOURNAL_SLACK_DRIVES`
and `TIGERHARNESS_TEAMS_DIR`. A forward grep for `TIGERHARNESS_[A-Z0-9_]*`
over `src/` now yields **10 tokens**, of which **three are never read from
the environment**:

- `TIGERHARNESS_AUTODRIVE_` — a prefix `init --refresh` matches to name
  leftover `.env` keys;
- `TIGERHARNESS_JOURNAL_SLACK_DRIVES` — a retired key the same leftover note
  names;
- `TIGERHARNESS_BRIDGES_CONFIG` — read out of an old bridge unit's env file
  by `dismiss` and `init --refresh` to tell which root that unit served.

So the real count is **7 prefixed variables**, and a forward grep alone still
**under-reports**, because setup-facing variables do not all carry the prefix
(`SLACK_*`, `TIGER_MEMORY_CONFIG`, `SSL_CERT_FILE`, `XDG_STATE_HOME`).

There are **three** read mechanisms:

1. a direct `os.environ.get("NAME")`;
2. notify's parsed `.env` dict, consulted after the process environment
   (`_resolve_env` in `notify.py`), which never writes back to `os.environ`;
3. module-level constants (`INSIDE_ENV = "TIGERHARNESS_DRIVE_UNIT"` in
   `drive_timer.py`, `INSIDE_ENV = "TIGERHARNESS_RC_UNIT"` in
   `remote_control.py`, read with `os.environ.get(INSIDE_ENV)`).

**ADR 0011 (per-persona model vendors) contributed no environment variables at
all**, and that is by design, not an omission: vendor and model live in
`configs/personas.yaml` because env is per process while the choice is per
persona. The ADR lists the `.env` route explicitly among its rejected
alternatives (`docs/adr/0011-model-vendors-per-persona.md:163-165`). Stop
looking for one.

**Day-one verdicts.** *Required* = set it or the feature is off or broken.
*Optional* = a working default exists. *Set for you* = written by the system;
do not set it by hand.

| Variable | Read in | Day-one |
|---|---|---|
| `SLACK_BOT_TOKEN` | `notify.py` | **required** for any Slack |
| `SLACK_ALLOWED_USER_IDS` | `notify.py` | **required** for notify; the first id is the DM target |
| `SSL_CERT_FILE` | `notify.py` | **required for `notify`** on hosts needing an explicit CA |
| `TIGERHARNESS_SLACK_ENV` | `notify.py` | **required** when `.env` is not in the default location |
| `TIGERHARNESS_JOURNAL_DIR` | `journal/paths.py` | optional; pins the journal root |
| `TIGER_MEMORY_CONFIG` | `tiger_memory/config.py` | optional; else pass `--config` |
| `TIGERHARNESS_LOG_LEVEL` | `_logging.py` | optional; every CLI |
| `TIGERHARNESS_SLACK_THREAD_TS` | `journal/cli.py` | optional; `claim`'s fallback for `--drive-thread`. Only the retired bridge set it |
| `TIGERHARNESS_RC_UNIT` | `remote_control.py`, `dismiss.py` | **set for you** by the Remote Control unit; `remove` and `dismiss` refuse inside it |
| `TIGERHARNESS_DRIVE_UNIT` | `drive_timer.py`, `dismiss.py`, `journal/cli.py` | **set for you** by the drive unit; `remove` and `dismiss` refuse inside it, and `claim` checks billing there (Stage 6) |
| `TIGERHARNESS_PERSONAS_CONFIG` | written by `init.py` | **set for you** in `.claude/settings.json` |
| `SLACK_CEO_USER_ID` | `notify.py` | optional; DM target override |
| `ALLOWED_SLACK_USER_IDS` | `notify.py` | legacy alias; prefer `SLACK_ALLOWED_USER_IDS` |
| `XDG_STATE_HOME` | `journal/paths.py` | environment-supplied; read, never set by you |

**14 rows, and none of them is dead**: the **7 prefixed rows** match the
**7 real prefixed variables** the forward grep found, plus 7 that carry no
prefix. If those two numbers ever disagree again, the table is behind the
code.

## See also

- [README](../README.md) — install and the team layout.
- [notify.md](notify.md) — sending to Slack; [remote-control.md](remote-control.md) — phone sessions.
- [migrating-to-1.0.md](migrating-to-1.0.md) — retiring a 0.6.x team's Slack bridge.
- [drive-timer.md](drive-timer.md) — the drive timer and the billing guard.
- [journal.md](journal.md) — the journal end to end.
- [subscription-backend.md](subscription-backend.md) — rails and billing.
- [tiger-memory.md](tiger-memory.md) + [tiger-memory-sweep-protocol.md](tiger-memory-sweep-protocol.md).
