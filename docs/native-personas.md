# Native personas and their notebooks

## At a glance

Since tigerharness 0.7 a persona's memory is Claude Code's own agent memory,
not tiger-memory ([adr/0014](adr/0014-slim-harness-for-a-strong-model.md)).
Each persona keeps one **notebook**, the folder
`.claude/agent-memory/<Name>/` in the team. Its `MEMORY.md` is an index
that Claude Code loads at session start, and the note files it links to are
read when needed.

- **As a subagent**, a persona whose agent file (`.claude/agents/<Name>.md`)
  says `memory: project` loads its own notebook.
- **The default persona** runs as the main session, not as an agent (an
  agent's body would replace Claude Code's system prompt). Its notebook
  reaches the main session through `autoMemoryDirectory`, set to the
  folder's absolute path in the machine-local `.claude/settings.local.json`.
  It is the same folder, loaded a second way.
- **Only the start of `MEMORY.md` loads:** the first 200 lines or 25 KB,
  whichever comes first. Keep it an index, and put details in note files.
- **`tigerharness init` makes both pieces:** a new persona gets an agent
  file and no `prompt.md`, and the default persona's notebook is set as
  `autoMemoryDirectory`. `init --refresh` makes the agent file of each
  persona that still has only `personas/<Name>/prompt.md`
  ([below](#agent-files-from-init)).

A team moving from tiger-memory exports each persona's store once, then
curates the result:

```bash
tigerharness memory export --dry-run          # what would be written, and where
tigerharness memory export                    # write <team>/.claude/agent-memory/<Name>/
tigerharness memory export --persona Ayako --out /tmp/ayako-export
```

```
tigerharness memory export [--team-dir D] [--persona N]... [--out DIR] [--dry-run] [--format text|json]
```

## Agent files from init

A persona is its agent file, `.claude/agents/<Name>.md`:

```markdown
---
name: "Akagi"
description: "Use only when the Operator or a task names Akagi (赤木, Captain). Akagi on team Shohoku"
model: inherit
memory: project
---

You are Akagi, part of team Shohoku. ...
```

- **Written once.** `init` and `init --refresh` create an agent file only
  where none exists, and never rewrite one. Edit it freely: it is the
  persona's source of truth, and its body is the persona's prompt.
- **The name and description** are JSON-quoted, so a name such as `123`
  or `true` stays a name. The description is the roster's `description`,
  on one line. Claude Code picks a subagent by its description, so every
  persona but the team's `default_persona` starts with "Use only when the
  Operator or a task names <Name> (<aliases>).", listing the roster's
  `aliases`: no persona is handed work just because its description
  matched. To change it later, edit the agent file's description; the
  roster's is read only when the file is first written.
- **`model: inherit`** runs the persona on the usual model: that of the
  session that calls it, of the worker, or of the drive timer
  ([below](#which-model-a-persona-uses)).
- **`memory: project`** loads the persona's notebook when it runs as a
  subagent.
- **A name is one word** of letters, digits, `-` and `_`. `init` refuses a
  persona name with a space, since it names the agent file and notebook
  folder.

**A new persona** (`init --persona <Name>`) gets an agent file from a
short template (the charter, the knowledge base, its notebook) plus the
`--traits` block when given, a roster row, and no `prompt.md`.

**`init --refresh`** reads the roster in `configs/personas.yaml` (PyYAML
needed) and, for each persona with `personas/<Name>/prompt.md` and no agent
file, writes one whose body is that prompt, less every paragraph (lines
between blank lines) that mentions `briefing/README.md` or
`memories/<Name>/briefing`: the tiger-memory briefing is gone, and a
session-start gate that sends a persona to it would stall every session.
A note counts the paragraphs left out per file, so you can check that
nothing else in them mattered; `prompt.md` itself is not changed. A prompt
that is one such paragraph and nothing else is copied whole, with a note.

It writes no second agent file for a persona that already has one under
another name. Before writing `<Name>.md` it reads every file in
`.claude/agents/`: one whose file name or front-matter `name` contains the
persona's name or one of its roster `aliases` (any case) is taken for that
persona's, and the persona is skipped with a note naming the file. Rename
that file to `<Name>.md` and add `memory: project` to its front matter, or
merge the two by hand. A file named for another roster persona is that
persona's (`Lin.md` is not `Li`'s). Agent files that match no roster
persona are listed in one note and left alone.

One note line each, and nothing written, for a persona with no prompt to
start from and for a name that is not one word. A persona on another
vendor (`vendor: chatgpt`) gets its file too, with a note: its tasks run on
that vendor's tool, which reads the same file
([A teammate on another vendor](drive-timer.md#a-teammate-on-another-vendor)). The `prompt.md` stays until you delete it.

**`autoMemoryDirectory`.** `init` and `init --refresh` add
`"autoMemoryDirectory": "<absolute team path>/.claude/agent-memory/<default_persona>"`
to `.claude/settings.local.json`, which is machine-local and gitignored
(the path is absolute). The file is merged, never clobbered: its other
keys stay, and it is replaced atomically with its permissions kept. It is
left exactly as it is, with a note, when it already names another folder,
cannot be read or parsed, is a symlink, or changes while being merged
(Claude Code saves permission answers there). Moving the team folder or
changing `default_persona` therefore needs a hand edit; the note says so.

**`tigerharness dismiss`** of a persona also removes its agent file and
its notebooks (`.claude/agent-memory/<Name>/`, and
`.claude/agent-memory-local/<Name>/` for `memory: local`), and lists them
in the `--dry-run` plan. It refuses the whole plan when one of them is a
symlink or leads outside the team. When `autoMemoryDirectory` in
`.claude/settings.local.json` still points at the dismissed persona's
notebook, the plan says to point it at the default persona's; the file is
not edited.

## Which model a persona uses

**Which AI and which model each teammate uses**, in short:

- **The AI** is the team's, `default_vendor` in `configs/personas.yaml`, unless
  a teammate's entry there has a `vendor:` line of its own.
- **The model** is the `model:` line of the teammate's file,
  `.claude/agents/<Name>.md`. `init` writes `inherit`: the usual model. Name
  another one there, and it counts wherever that teammate works.
- **To see it for everybody:** `tigerharness vendor team`, in the team's folder.

That command, and a `vendor:` or `model:` line that counts for a teammate's
tasks, came after version 0.8.0, so until the next release install TigerHarness
[from GitHub](codex-team.md#2-install-tigerharness).

The roster names no model. What the line does depends on how the persona runs:

| How the persona runs | Its model |
|---|---|
| The persona you talk to: the main session, as `default_persona` or a teammate you named | The session's: whatever `/model` (or `claude --model`) picked. Its agent file's `model:` does not apply, since the main session does not load the file as an agent. |
| Called as a helper (a subagent, through the Agent tool) | Its agent file's `model:` line (below). |
| A task of theirs, in a drive from the drive timer | Its `model:` line, when it names a model of the AI they work on. Otherwise `drive-timer install --model M`, and without that the tool's own default ([drive-timer.md](drive-timer.md)). |
| A task of theirs, in a worker | Its `model:` line, as the nearest of `opus`, `sonnet`, `haiku` and `fable` (below). Otherwise the worker chat's. |
| Codex, called with `tigerharness ask codex` | `ask --model M`; without it, Codex's own default ([ask.md](ask.md)). |

On a team that runs on Codex, [its own page](codex-team.md#the-files-codex-reads)
says what the line does. In Claude Code, the agent file's `model:` line takes:

- **`inherit`**, which `init` writes: the calling session's model. One
  choice, `/model` (or a drive's `--model`), then sets the model for the
  session and every persona it calls.
- **An alias**, such as `sonnet`, `opus` or `haiku`, or **a full model
  id** such as `claude-opus-5-5`: that model, whatever the caller runs on.
  Pin one for a reason, such as a helper that only searches running on
  `haiku`.
- **No line at all** (an agent file written by hand, or before `init`
  wrote the line): `CLAUDE_CODE_SUBAGENT_MODEL` when that is set, else
  the caller's model. Add `model: inherit` to make the file say what it
  does.

**A full id in a worker.** A worker hands each task to a helper, and Claude
Code lets it name only four models for one: `opus`, `sonnet`, `haiku` and
`fable` (measured on 2.1.346). So `claude-opus-5-5` counts as `opus` there,
which is the worker chat's own model when that is an Opus, else the newest Opus.
A drive and a helper called by name get the exact one.

**A model your plan does not have.** The task waits, and the Operator gets a
message that names the model and the line to change:

- In a drive, the tool ends before it takes the task. The other tasks go on, and
  the timer tries this one again after an hour.
- In a worker, the task is marked `blocked` once two helpers in a row ended
  before they wrote anything. Change the line, then `tigerharness journal
  release <task-id>` puts the task back.

In a call by name, Claude may still pass a model for that one call, which wins
over the line, and `CLAUDE_CODE_SUBAGENT_MODEL_FORCE=1` makes Claude Code
ignore the line.

A 0.6.x roster's `default_model` and per-persona `model:` lines are not
read since 0.7. `init --refresh`, and `init` run on the team, print a note
naming the team or the personas they set a model for; delete the lines,
and pin a model in the agent file where one is wanted. A
`default_model: ""` and the commented `# model: default` hints a 0.6.x
`init` wrote set nothing, and draw no note.

## The notebook

```
.claude/agent-memory/Ayako/
  MEMORY.md                  index: loaded at session start
  operator-preferences.md    note files: read when the index points at them
  release-and-ci.md
```

`MEMORY.md` starts with a heading and a short paragraph about where the
notes came from. One line per note file follows, as a link with a short
description:

```markdown
# Ayako memory

Seeded 2026-12-08 from tiger-memory for the native-persona trial. ...

- [Operator preferences](operator-preferences.md) — do-it-then-tell, one branch the Operator merges
- [Release and CI](release-and-ci.md) — the matrix that never ran, push single tags
```

Each note file opens with frontmatter: `name` (the file name without
`.md`), a one-line `description`, and `metadata.type`, which is one of
Claude Code's memory types: `user`, `feedback` (guidance on how to work),
`project` (facts about the work) or `reference` (where to look things up).

```markdown
---
name: release-and-ci
description: tigerharness CI and release facts the repo doesn't make obvious
metadata:
  type: project
---
```

## Exporting a tiger-memory store

Upgrading a 0.6.x team? Export as part of the
[before-you-upgrade checklist](upgrading.md#at-a-glance), after
the sweep is stopped, so the stores do not change underneath it.

`tigerharness memory export` reads each persona's three stores:
`memories/<Name>/journal/must_remember.md`, `skills.md` and `topics.md`.
Besides the last sweep's date, in `memories/.tiger-memory-sweep.json`, it
reads nothing else under `memories/`: not `*.forgotten.md`,
`.state.json`, `briefing/`, the sweep staging folders, or the `team/`
event log. A persona is any folder under `memories/` with a `journal/`
in it. Its name may use only letters, digits, `-` and `_`; another folder
is skipped with a note. `--persona N` (repeatable) exports only those.

It writes one notebook per persona to `<out>/<Name>/`. The default `--out`
is `<team>/.claude/agent-memory`.

| File | Holds | `metadata.type` |
|---|---|---|
| `MEMORY.md` | The date the store's data runs through (its newest entry date, or the last tiger-memory sweep if that is later); where the notes came from (export date, store, counts, "Uncurated: review before trusting"); the Operator directives inline, newest first; one index line per note file | (index, no frontmatter) |
| `must-remember.md` | Every must-remember entry, grouped by kind (Operator directives, preferences, decisions, incidents), each with how often it recurred, its dates and its source | `feedback` |
| `skills.md` | Every skill: its name, the situation it is for, the procedure, and its dates | `feedback` |
| `topic-<slug>.md` | One topic each: its summary, then its dated `## YYYY-MM-DD` sections as stored | `project` |

- **Operator directives** are must-remember entries of kind
  `operator_explicit`, or the legacy `owner_explicit`. `MEMORY.md` lists
  them newest first, by the date each was first recorded (`created_at`,
  else `updated_at`); the repeat count only breaks ties. A rule that
  replaced an older one is newer, so it sits above the rule it replaced,
  and the header says so. `MEMORY.md` lists at most 120, one line each.
  Any more (the oldest) stay only in `must-remember.md`, and the command
  warns.
- **Size check:** when a `MEMORY.md` would pass 200 lines or 25,000 bytes,
  the command warns, because Claude Code would not load all of it. Trim it
  before you rely on it.
- **Mechanical and repeatable:** no model or network call. The same store
  on the same date gives the same bytes, whatever order the store held its
  entries in. Near-duplicate entries stay near-duplicates: merging them is
  curation.
- **Never overwrites.** A persona folder that exists and is not empty is
  skipped and reported, so a notebook seeded by hand stays as it is.
  Export that persona elsewhere with `--out` and merge by hand. A persona
  folder that is a symlink, or that sits under a symlinked folder of the
  team, is skipped too, with the reason. Each file is written whole to a
  temporary file beside it, then linked into place only if no file of
  that name exists yet, and `MEMORY.md` is written last. A write that
  fails part-way (a full disk) therefore leaves no truncated file, and a
  folder without an index; remove it and run again.
- **`--dry-run`** reports the files, sizes and warnings and writes nothing.
  **`--format json`** prints the same report as JSON (per persona: status,
  folder, files, counts, `MEMORY.md` lines and bytes, warnings, errors).
- **Read leniently:** a block that has no readable entry is skipped with a
  warning, as tiger-memory's own loader skipped it. Bytes that are not
  UTF-8 are replaced, with a warning. CRLF line ends read as LF. A count
  that is not one (`.inf`, a string, a negative or huge number) is read as
  missing, and a list, set or map where text belongs is flattened to one
  line in a fixed order; each gets a warning naming the entry.
- **Inert metadata:** names, kinds, titles, summaries and sources land in
  Markdown on one line, with `[`, `]` and a leading `#`, `>` or `-`
  escaped, so a stored value cannot become a link, heading or list item.
- **PyYAML** reads the stores. Install it with the `tigerharness[all]`
  extra.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Every persona was exported, skipped (folder not empty) or had nothing to export. |
| 1 | `memories/` itself, a store or a persona folder could not be read or written. The rest is still exported, and the report names the bad one. |
| 2 | Usage error: no `memories/` in `--team-dir`, a bad or unknown `--persona`, or PyYAML not installed. |

### Curating the export

The export copies what tiger-memory held. It does not judge it. Before a
persona relies on its notebook:

- **Check `MEMORY.md` first**, because it loads every session. Keep the
  directives that still hold, reword them as plain guidance with the
  reason, and delete retired ones. tiger-memory kept a retired rule and the
  note that retired it as separate entries.
- **Merge near-duplicates** in `must-remember.md` and `skills.md`, and move
  lasting lessons into a few themed `feedback` notes (the hand-seeded trial
  notebooks are the model).
- **Treat topics as history.** A topic records what was true on its dates;
  check a fact against the journal and `git log` before acting on it.
- **Keep the index short:** one line per note file, well under 200 lines.

## Rolling back

The export only adds files. The tiger-memory stores are untouched, so a
team that goes back to 0.6.2 keeps its memory as it was. Notes saved to a
notebook after the export are not copied back. The whole rollback,
journal and units included, is in
[upgrading.md](upgrading.md#rolling-back).
