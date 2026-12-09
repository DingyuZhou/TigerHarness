# Native personas and their notebooks

## At a glance

In tigerharness 1.0 a persona's memory is Claude Code's own agent memory,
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
name: Akagi
description: "Use only when the Operator or a task names Akagi. Akagi on team Shohoku"
memory: project
---

You are Akagi, part of team Shohoku. ...
```

- **Written once.** `init` and `init --refresh` create an agent file only
  where none exists, and never rewrite one. Edit it freely: it is the
  persona's source of truth, and its body is the persona's prompt.
- **The description** is the roster's `description`, on one line and
  JSON-quoted. Claude Code picks a subagent by its description, so every
  persona but the team's `default_persona` starts with "Use only when the
  Operator or a task names <Name>.": no persona is handed work just
  because its description matched.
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
file, writes one whose body is that prompt. It drops the tiger-memory
"Session-start gate" paragraph only where it reads exactly as a release
shipped it; a prompt that words the briefing its own way is copied as it
is, with a note to edit it. One note line each, and nothing written, for a
persona with no prompt to start from and for a name that is not one word.
A persona on another vendor (`vendor: chatgpt`) still gets its file, with
a note: Claude Code reads the agent file, and the other vendor is reached
with `tigerharness ask codex`. The `prompt.md` stays until you delete it.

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
symlink or leads outside the team.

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

`tigerharness memory export` reads each persona's three stores:
`memories/<Name>/journal/must_remember.md`, `skills.md` and `topics.md`.
It reads nothing else under `memories/`: not `*.forgotten.md`,
`.state.json`, `briefing/`, the sweep staging folders, or the `team/`
event log. A persona is any folder under `memories/` with a `journal/`
in it. Its name may use only letters, digits, `-` and `_`; another folder
is skipped with a note. `--persona N` (repeatable) exports only those.

It writes one notebook per persona to `<out>/<Name>/`. The default `--out`
is `<team>/.claude/agent-memory`.

| File | Holds | `metadata.type` |
|---|---|---|
| `MEMORY.md` | Where the notes came from (date, store, counts, "Uncurated: review before trusting"); the Operator directives inline, most repeated first; one index line per note file | (index, no frontmatter) |
| `must-remember.md` | Every must-remember entry, grouped by kind (Operator directives, preferences, decisions, incidents), each with how often it recurred, its dates and its source | `feedback` |
| `skills.md` | Every skill: its name, the situation it is for, the procedure, and its dates | `feedback` |
| `topic-<slug>.md` | One topic each: its summary, then its dated `## YYYY-MM-DD` sections as stored | `project` |

- **Operator directives** are must-remember entries of kind
  `operator_explicit`, or the legacy `owner_explicit`. `MEMORY.md` lists
  at most 120 of them, one line each. Any more stay only in
  `must-remember.md`, and the command warns.
- **Size check:** when a `MEMORY.md` would pass 200 lines or 25,000 bytes,
  the command warns, because Claude Code would not load all of it. Trim it
  before you rely on it.
- **Mechanical and repeatable:** no model or network call. The same store
  on the same date gives the same bytes, whatever order the store held its
  entries in. Near-duplicate entries stay near-duplicates: merging them is
  curation.
- **Never overwrites.** A persona folder that exists and is not empty is
  skipped and reported, so a notebook seeded by hand stays as it is.
  Export that persona elsewhere with `--out` and merge by hand. Each file
  is created only if it does not exist yet, and `MEMORY.md` is written
  last. A write that fails part-way therefore leaves a folder without an
  index; remove it and run again.
- **`--dry-run`** reports the files, sizes and warnings and writes nothing.
  **`--format json`** prints the same report as JSON (per persona: status,
  folder, files, counts, `MEMORY.md` lines and bytes, warnings, errors).
- **Read leniently:** a block that has no readable entry is skipped with a
  warning, as tiger-memory's own loader skipped it. Bytes that are not
  UTF-8 are replaced, with a warning.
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
notebook after the export are not copied back.
