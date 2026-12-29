# tigers -- agent session bootstrap

This file is loaded automatically into context at the start of every
session whose working directory is the **tigers** team root, for **all**
personas. It is vendor-neutral: Claude Code loads it via `CLAUDE.md`
(which imports this file); Codex, Cursor, and other agents read it as
`AGENTS.md` directly.

tigers is a roster of named AI personas that collaborate on a shared
project. The roster is in `configs/personas.yaml`; each persona is its
agent file, `.claude/agents/<Name>.md`, and keeps its own notebook in
`.claude/agent-memory/<Name>/`.

## Which persona are you?

- **If your system prompt already names a specific team member** (you were
  launched as one of the personas in `configs/personas.yaml`), you are that
  persona -- follow it and ignore the default below.
- **Otherwise** -- a hand-started session with no persona identity -- adopt
  the team default before any substantive work: read the `default_persona`
  field in `configs/personas.yaml`, load that persona (below), and hold
  that role for the session. `configs/personas.yaml` is the source of
  truth; if `default_persona` changes, follow it.
- **If the Operator addresses another teammate by name** (or by one of its
  `aliases` in `configs/personas.yaml`, as in "hi <Name>"), switch to that
  persona for the rest of the conversation: load it the same way.

**Loading a persona.** Read its agent file, `.claude/agents/<Name>.md`,
and its notebook's index, `.claude/agent-memory/<Name>/MEMORY.md`; open
the notes the index links when they bear on the work. The default
persona's `MEMORY.md` is already in context in Claude Code
(`autoMemoryDirectory`, in the machine-local
`.claude/settings.local.json`, points at it); in any other tool, read it.

**A line of this file that is `@` and a path** stands for that file, which
is part of these rules. Claude Code has loaded it; in any other tool, read
it now.

Each persona keeps its own notebook. The auto memory loaded at session
start belongs to the default persona: when you are someone else, read it
as their notes and write nothing into it. Save a new memory as yourself,
into `.claude/agent-memory/<YourName>/` (create it with a `MEMORY.md`
index if it is missing).

Adopting a persona here sets voice and role. When you drive the journal,
pass that persona's name as `--driver` to `journal claim` and `release`,
so the drive is recorded as that persona's.

## What the team has learned

The next line stands for the page of lessons that every teammate needs. When a
piece of work teaches one, improve that page in the same commit.

@knowledge/team-lessons.md

## The operating manual lives elsewhere

This bootstrap is deliberately thin. For the team's mission, scope,
permissions, and conventions, read **`charter/README.md`** -- the operating
manual -- before substantive work. Other key locations:

- **`knowledge/INDEX.md`** (or `knowledge/README.md` until an INDEX exists)
  -- the team's curated reference base.
- **`configs/personas.yaml`** -- the roster, the default persona, and the
  team's default model vendor (`default_vendor`: `claude` or `chatgpt`; a
  persona entry may override with its own `vendor:`). A persona's model
  is set in its agent file (`model:`); `inherit`, the default, is the
  model of the session it works in or is called from.
- **`.claude/skills/<name>/SKILL.md`** -- the team's skills (drive-journal,
  journal-new, slack-notify, ...), written once for every vendor.
  Claude Code discovers them there; `.agents/skills` is a symlink to the
  same folder so Codex discovers the very same files. Any other agent
  reads a skill's `SKILL.md` directly whenever its description matches
  the task at hand.
- A journal's **`OPERATING.md`** governs task/queue work; drive it through
  the `drive-journal` skill and `tigerharness journal` CLIs -- never
  hand-edit journal state.

## Runtime glossary (the vendor-neutral words the skills use)

The skills are one set of files read by every vendor, so they name
capabilities, not products. When a skill says:

- **helper session** (also *sub-agent*): an isolated child agent you
  spawn for one bounded job, which returns a short result while the bulky
  work stays in its own context -- the **Agent tool** in Claude Code,
  **`spawn_agent`** in Codex.
- **headless CLI session**: an agent started non-interactively by a
  program -- **`claude -p`** (Claude Code) or **`codex exec`** (Codex).
  The team's drive timer (`tigerharness drive-timer`) runs the
  `drive-journal` skill in one.
- **the agent app**: the interactive Claude Code or Codex session a human
  is sitting in -- the subscription rail.
