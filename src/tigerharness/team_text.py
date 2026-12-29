"""The words of the files every new team gets, whatever vendor it runs on:
``AGENTS.md``, the charter, the roster's comments, ``.gitignore`` and the
rest (:mod:`tigerharness.init` writes them).

Text for people and for the sessions that read it, and no code. Some of it
names vendors, because it says what a thing is called in each one's tool
(ADR 0019, section 7); what a tool needs beside these files is written by
its adapter (``setup``).
"""
# no logger: text only.
from __future__ import annotations

# The body of a new persona's agent file (``.claude/agents/<Name>.md``,
# ADR 0014): who the persona is, where the team's rules live, and how it
# keeps its notebook. The persona owns the file after init writes it, and
# init never rewrites it, so this is only a starting point.
_AGENT_BODY_TEMPLATE = """\
You are {persona}, part of team {team}.

Your job is to help the Operator accomplish their goals thoroughly and
present clear results.

## Before you start work

Read `charter/README.md` before any substantive task: the team's
mission, the folders you may write to, and its working conventions.
Skip it and you will drift, repeat work, or step outside scope. The
team's reference notes start at `knowledge/INDEX.md` (or
`knowledge/README.md` until an index exists); read the topic you need,
not the whole folder.

## Working style

- Start each task by clarifying the request.
- Search for primary sources before secondary ones.
- Present findings as structured markdown with headers.
- Flag uncertainty explicitly: "I'm not sure about X because..."

## Your memory

Your notebook is `.claude/agent-memory/{persona}/`, committed with the
team. Save what a future session needs and cannot get from the repo: the
Operator's preferences and decisions (with the reason), and lessons that
cost something to learn. Don't save what git, the code or the docs
already record. Correct or remove a note when it turns out wrong.

## Output format

Use markdown. Start with a one-paragraph summary, then detail sections.
End with "Next steps" if the work suggests follow-up.
"""

#: The front matter of an agent file. The name and description are
#: JSON-quoted (a JSON string is a valid YAML scalar), so a name such as
#: ``123``, ``true`` or ``null`` stays a string, and any roster
#: description, with its colons and quotes, stays one line Claude Code
#: reads back intact. ``model: inherit`` runs the persona, when it is
#: called as a subagent, on the model of the session that calls it.
#: Written out because a file with no ``model:`` line would take
#: ``CLAUDE_CODE_SUBAGENT_MODEL`` instead when that is set; the line is
#: where a team pins a persona's model.
_AGENT_FRONTMATTER = """\
---
name: {name}
description: {description}
model: inherit
memory: project
---

"""

_ENV_TEMPLATE = """\
# Slack settings for `tigerharness notify` (this team's .env, gitignored).
# Create a Slack app at https://api.slack.com/apps and install it with
# the bot scopes chat:write, im:write and files:write.

# Required: Slack bot token (starts with xoxb-)
SLACK_BOT_TOKEN=xoxb-your-bot-token

# Required: the Slack user ID notify DMs (comma-separated; the first wins)
SLACK_ALLOWED_USER_IDS=U0123ABCDEF

# Optional: the team's log channel. The drive timer posts there what its
# drives are doing (each start, an update every 10 minutes, each ending),
# and the team its routine news, which is a DM without it. Invite the
# app's bot to the channel first.
# SLACK_NOTIFY_CHANNEL=C0123ABCDEF
"""

_PERSONAS_YAML_PREAMBLE = """\
# Team: {team}
# Personas registry for tigerharness (journal, init, dismiss), which finds
# it from the team folder.
#
# Schema: top-level `default_persona` and `default_vendor`, then a
# `personas:` list; each entry has `name`, an optional `aliases` list, a
# `description`, and an optional `vendor:` override. A persona's agent
# file is ../.claude/agents/<name>.md and its notebook
# ../.claude/agent-memory/<name>/. Its model is not set here: see the
# `model:` line of its agent file.

"""

_PERSONAS_YAML_DEFAULT_PERSONA_LINE = """\
# The persona a session adopts when nobody names one, and the one
# `tigerharness journal new` gives a task to when --persona is omitted.
# `tigerharness init` sets the team's first persona here; edit to point
# at a different team member as the team grows.
default_persona: {persona}

"""

# Team default model vendor (``tigerharness.vendors``). Written into
# every new team's personas.yaml right after the preamble, from the
# init-time vendor question (or --vendor; --yes takes claude). No model:
# since 0.7 that is each agent file's `model:` line.
_PERSONAS_YAML_VENDOR_BLOCK = """\
# Team default model vendor: `claude` (Claude Code) or `chatgpt` (OpenAI
# Codex). A persona's entry may set its own `vendor:` (see the commented
# hint on each entry): the drive timer then runs that persona's tasks in that
# vendor's tool, once you ran `tigerharness init --refresh` yourself. Without
# the line and after another refresh, all is as before.
# The model is not set here: an agent file's
# `model: inherit` runs the persona on the calling session's model; to
# pin one, edit that line in .claude/agents/<Name>.md.
default_vendor: {vendor}

"""

# Built by concatenating preamble + (optional default_persona line) +
# the personas-list opener; kept as one constant for the "team
# scaffold without any persona yet" path that create_team takes
# (default_persona is added when the first persona is appended).
_PERSONAS_YAML_HEADER = _PERSONAS_YAML_PREAMBLE + "personas:\n"

_PERSONA_ENTRY = """\
  - name: {persona}
    description: "{description}"
    # vendor: default   # claude | chatgpt | default (the team's default_vendor)
"""

_SKILLS_README = """\
# Team skills

Drop team-shared skills here as `<skill-name>.md` files. Sessions run
from the team root, so every persona can read them. A skill the agent
should find on its own belongs in `../.claude/skills/<name>/SKILL.md`
instead, where Claude Code (and Codex, through `.agents/skills`) discover
skills.
"""

#: The page of lessons that every session loads, from the team's root, and the
#: section of AGENTS.md that loads it. ``init --refresh`` puts both into a team
#: without the page (:func:`tigerharness.init.add_lessons`), the section before
#: ``_AGENTS_MD_MANUAL``.
_LESSONS_PAGE = "knowledge/team-lessons.md"
_AGENTS_MD_LESSONS = """\
## What the team has learned

The next line stands for the page of lessons that every teammate needs. When a
piece of work teaches one, improve that page in the same commit.

@knowledge/team-lessons.md

"""
_AGENTS_MD_MANUAL = "## The operating manual lives elsewhere\n"

# AGENTS.md: the vendor-neutral agent bootstrap auto-loaded at session
# start. Codex/Cursor/etc. read it as AGENTS.md directly; Claude Code loads
# it via the CLAUDE.md import below. Deliberately thin -- it sets the
# persona and routes to the charter (the operating manual), not a second
# copy of it. Persona-name-agnostic on purpose: it points at
# `default_persona` in personas.yaml rather than hardcoding a name, which
# isn't known until the first persona is appended.
_AGENTS_MD = """\
# {team} -- agent session bootstrap

This file is loaded automatically into context at the start of every
session whose working directory is the **{team}** team root, for **all**
personas. It is vendor-neutral: Claude Code loads it via `CLAUDE.md`
(which imports this file); Codex, Cursor, and other agents read it as
`AGENTS.md` directly.

{team} is a roster of named AI personas that collaborate on a shared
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

""" + _AGENTS_MD_LESSONS + _AGENTS_MD_MANUAL + """\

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
"""

_TEAM_LESSONS = """\
# Team lessons

What every teammate should know before starting work. `AGENTS.md` loads this
page into every session, so every line costs a little each time: keep it short.

A lesson is one line: what to do, then the reason. Commit it together with the
change that taught it. Improve a line that is already here before you add
another, and take out one that no longer holds. What only you need goes into
your own notebook.

## Lessons

"""

# Passages of AGENTS.md that a release shipped and a later one changed:
# (what it is, the shipped text, the current text, a marker). A team's
# AGENTS.md is its own file -- init writes it once and never rewrites it
# -- so ``init --refresh`` (:func:`refresh_agents_md`) swaps a passage only
# where the file holds the shipped text exactly, which means nobody edited
# it. Where the shipped text is gone but the marker (a few words, matched
# however the lines are wrapped, once every row has been replaced) is still
# there, the team reworded a passage that is now wrong, and the refresh
# names it for a person to fix. A marker is a phrase only the old passage
# says, never a bare topic word: the team's own text may name the topic
# too.
# When you change a passage of ``_AGENTS_MD`` that has shipped, add a row
# here; the test that replays every row against the 0.6.2 render holds the
# current template to it.
_AGENTS_MD_PASSAGES: tuple[tuple[str, str, str, str], ...] = (
    (
        "the helper-session tool's name (Claude Code's Task tool is now "
        "its Agent tool)",
        "  work stays in its own context -- the **Task tool** in Claude Code,\n",
        "  work stays in its own context -- the **Agent tool** in Claude Code,\n",
        "the **Task tool** in Claude Code",
    ),
    (
        "the roster sentence (agent files replace prompt.md in ADR 0014)",
        "project. The roster is in `configs/personas.yaml`; each persona's operating\n"
        "prompt is `personas/<Name>/prompt.md`.\n",
        "project. The roster is in `configs/personas.yaml`; each persona is its\n"
        "agent file, `.claude/agents/<Name>.md`, and keeps its own notebook in\n"
        "`.claude/agent-memory/<Name>/`.\n",
        "each persona's operating",
    ),
    (
        # Not a release: a live team's trial text. Shohoku's AGENTS.md
        # during the native-persona trial (ADR 0014 phase 3) loaded a
        # "native" persona from its agent file and a "legacy" one from
        # prompt.md and the briefing; a refresh after 0.7 would leave that
        # beside the native-only rule. It also says the persona-loading
        # row's marker (the old prompt.md path); once it is replaced, that
        # row draws no note.
        "the native-persona trial's loading rule (a live team's trial "
        "text, ADR 0014 phase 3)",
        "**Loading a persona.** Two kinds exist while the slim-harness trial runs\n"
        "(tigerharness ADR 0014, phase 3):\n"
        "\n"
        "- **Native persona** -- `.claude/agents/<Name>.md` exists (today: Ayako).\n"
        "  Read that file. Its memory is `.claude/agent-memory/<Name>/`: read\n"
        "  `MEMORY.md` there, and save new memories into that folder. The default\n"
        "  persona's `MEMORY.md` is already in context, because\n"
        "  `autoMemoryDirectory` (in the machine-local\n"
        "  `.claude/settings.local.json`) points auto memory at it. Skip the\n"
        "  tiger-memory briefing for a native persona; it is the fallback if the\n"
        "  trial fails, not a second source.\n"
        "- **Legacy persona** -- everyone else. Read `personas/<Name>/prompt.md`\n"
        "  and the memory briefing `memories/<Name>/briefing/README.md`, and do the\n"
        "  prompt's session-start duties. Also read\n"
        "  `.claude/agent-memory/<Name>/MEMORY.md` if it exists: notes saved since\n"
        "  the trial began live there.\n"
        "\n"
        "Each persona keeps its own notebook. The auto memory loaded at session\n"
        "start belongs to the default persona: when you are someone else, read it\n"
        "as their notes and write nothing into it. Save a new memory as yourself\n"
        "into `.claude/agent-memory/<YourName>/` (create it with a `MEMORY.md`\n"
        "index if missing); it becomes your native memory later.\n",
        "**Loading a persona.** Read its agent file, `.claude/agents/<Name>.md`,\n"
        "and its notebook's index, `.claude/agent-memory/<Name>/MEMORY.md`; open\n"
        "the notes the index links when they bear on the work. The default\n"
        "persona's `MEMORY.md` is already in context in Claude Code\n"
        "(`autoMemoryDirectory`, in the machine-local\n"
        "`.claude/settings.local.json`, points at it); in any other tool, read it.\n"
        "\n"
        "**A line of this file that is `@` and a path** stands for that file, which\n"
        "is part of these rules. Claude Code has loaded it; in any other tool, read\n"
        "it now.\n"
        "\n"
        "Each persona keeps its own notebook. The auto memory loaded at session\n"
        "start belongs to the default persona: when you are someone else, read it\n"
        "as their notes and write nothing into it. Save a new memory as yourself,\n"
        "into `.claude/agent-memory/<YourName>/` (create it with a `MEMORY.md`\n"
        "index if it is missing).\n",
        # Only the trial said this; a reworded trial passage is still named
        # by the persona-loading row below, through the prompt.md path.
        "Two kinds exist while the slim-harness trial runs",
    ),
    (
        # The marker is the old path itself, which the roster sentence and
        # the trial's loading rule say too; markers are checked after their
        # rows replace them.
        # Any `personas/<Name>/prompt.md` still left in the file is a rule
        # that loads a persona the retired way (a team's own reworded
        # rule, the native-persona trial's "legacy persona" branch).
        "the persona-loading rule (agent files replace prompt.md in ADR 0014)",
        "- **Otherwise** -- a hand-started session with no persona identity -- adopt\n"
        "  the team default before any substantive work: read the `default_persona`\n"
        "  field in `configs/personas.yaml`, open that persona's\n"
        "  `personas/<Name>/prompt.md`, and hold that role for the session.\n"
        "  `configs/personas.yaml` is the source of truth; if `default_persona`\n"
        "  changes, follow it.\n",
        "- **Otherwise** -- a hand-started session with no persona identity -- adopt\n"
        "  the team default before any substantive work: read the `default_persona`\n"
        "  field in `configs/personas.yaml`, load that persona (below), and hold\n"
        "  that role for the session. `configs/personas.yaml` is the source of\n"
        "  truth; if `default_persona` changes, follow it.\n"
        "- **If the Operator addresses another teammate by name** (or by one of its\n"
        "  `aliases` in `configs/personas.yaml`, as in \"hi <Name>\"), switch to that\n"
        "  persona for the rest of the conversation: load it the same way.\n"
        "\n"
        "**Loading a persona.** Read its agent file, `.claude/agents/<Name>.md`,\n"
        "and its notebook's index, `.claude/agent-memory/<Name>/MEMORY.md`; open\n"
        "the notes the index links when they bear on the work. The default\n"
        "persona's `MEMORY.md` is already in context in Claude Code\n"
        "(`autoMemoryDirectory`, in the machine-local\n"
        "`.claude/settings.local.json`, points at it); in any other tool, read it.\n"
        "\n"
        "**A line of this file that is `@` and a path** stands for that file, which\n"
        "is part of these rules. Claude Code has loaded it; in any other tool, read\n"
        "it now.\n"
        "\n"
        "Each persona keeps its own notebook. The auto memory loaded at session\n"
        "start belongs to the default persona: when you are someone else, read it\n"
        "as their notes and write nothing into it. Save a new memory as yourself,\n"
        "into `.claude/agent-memory/<YourName>/` (create it with a `MEMORY.md`\n"
        "index if it is missing).\n",
        "`personas/<Name>/prompt.md`",
    ),
    (
        # Not a release: the same trial's --driver sentence (Shohoku, ADR
        # 0014 phase 3), which says the --driver row's marker too. Its own
        # marker is also in the 0.6.2 sentence, which that row replaces,
        # so only this sentence draws a note for it.
        "the native-persona trial's --driver sentence (a live team's trial "
        "text, ADR 0014 phase 3)",
        "Adopting a persona does not set the journal `--driver` flag (a\n"
        "launch-time argument), so tiger-memory attribution still routes exactly\n"
        "as the launcher configured it.\n",
        "Adopting a persona here sets voice and role. When you drive the journal,\n"
        "pass that persona's name as `--driver` to `journal claim` and `release`,\n"
        "so the drive is recorded as that persona's.\n",
        "as the launcher configured it",
    ),
    (
        "the --driver paragraph",
        "Adopting a persona here sets **voice and role only**. It does not set the\n"
        "journal `--driver` flag (a launch-time argument), so tiger-memory\n"
        "attribution still routes exactly as the launcher configured it.\n",
        "Adopting a persona here sets voice and role. When you drive the journal,\n"
        "pass that persona's name as `--driver` to `journal claim` and `release`,\n"
        "so the drive is recorded as that persona's.\n",
        "launch-time argument",
    ),
    (
        "the drive-lane rules (removed in ADR 0014)",
        "  persona entry may override with its own `vendor:` / `model:`). A\n"
        "  persona's vendor + model is also its **drive lane**: `journal sweep\n"
        "  --driver <you>` marks work `[mine]` or not yours, and `claim` /\n"
        "  `step-done --driver <you>` refuse other-lane work (exit 3; `--any-lane`\n"
        "  overrides).\n",
        # The same lines also gave a persona entry a `model:`, so the
        # current text carries 0.7's model sentence too; the row below
        # takes the `default_model` out of the line before.
        "  persona entry may override with its own `vendor:`). A persona's model\n"
        "  is set in its agent file (`model:`); `inherit`, the default, is the\n"
        "  model of the session it works in or is called from.\n",
        # The removed flag, not "drive lane": a team's own text may still
        # say that, and would draw a false note on every refresh.
        "`--any-lane`",
    ),
    (
        "the team's default model (each agent file's `model:` in 0.7)",
        "  team's default model vendor (`default_vendor` / `default_model`; a\n",
        "  team's default model vendor (`default_vendor`: `claude` or `chatgpt`; a\n",
        # Not `default_model` alone: a team's own notes may name the key.
        "`default_vendor` / `default_model`",
    ),
    (
        "the Slack-drives knob (removed in ADR 0014)",
        "  hand-edit journal state. Whether a Slack-spawned session may drive is\n"
        "  the team knob `TIGERHARNESS_JOURNAL_SLACK_DRIVES=1` in `configs/.env`\n"
        "  (off by default: then Slack schedules, never drives).\n",
        "  hand-edit journal state.\n",
        "TIGERHARNESS_JOURNAL_SLACK_DRIVES",
    ),
    (
        "the skills line (sweep-memory retired in ADR 0014)",
        "- **`.claude/skills/<name>/SKILL.md`** -- the team's skills (drive-journal,\n"
        "  journal-new, sweep-memory, ...), written once for every vendor.\n",
        "- **`.claude/skills/<name>/SKILL.md`** -- the team's skills (drive-journal,\n"
        "  journal-new, slack-notify, ...), written once for every vendor.\n",
        "journal-new, sweep-memory",
    ),
    (
        "the headless-CLI rule and autodrive (removed in ADR 0014)",
        "  The journal's \"never drive from a headless CLI / cron / API\" rule means\n"
        "  these; autodrive is the Operator-sanctioned exception.\n",
        "  The team's drive timer (`tigerharness drive-timer`) runs the\n"
        "  `drive-journal` skill in one.\n",
        # Not "autodrive" alone: a team's own notes may mention it.
        "autodrive is the Operator-sanctioned exception",
    ),
    (
        "the default persona's notebook and the `@` lines, for any vendor's "
        "tool",
        "persona's `MEMORY.md` is already in context: `autoMemoryDirectory`, in\n"
        "the machine-local `.claude/settings.local.json`, points Claude Code's\n"
        "auto memory at that persona's notebook.\n",
        "persona's `MEMORY.md` is already in context in Claude Code\n"
        "(`autoMemoryDirectory`, in the machine-local\n"
        "`.claude/settings.local.json`, points at it); in any other tool, read it.\n"
        "\n"
        "**A line of this file that is `@` and a path** stands for that file, which\n"
        "is part of these rules. Claude Code has loaded it; in any other tool, read\n"
        "it now.\n",
        "already in context: `autoMemoryDirectory`, in",
    ),
)

#: A paragraph that ``init --refresh`` puts into ``AGENTS.md`` before
#: :data:`_AGENTS_MD_BEFORE`, in a team whose roster puts a teammate on
#: another vendor, and takes out again when it no longer does.
_AGENTS_MD_OTHER_VENDORS = """\
**A teammate in another tool.** `vendor:` on an entry of
`configs/personas.yaml` puts all of that teammate's work in that vendor's
tool; one without it works in the team's (`default_vendor`). Nobody plays a
teammate in a tool that is not theirs: neither you, when the Operator asks
for them by name, nor a helper session you start. Say which tool they work
in, and offer the two ways to reach them:

- **a job**, for work that runs or changes something: `tigerharness journal
  new --persona <Name>` (the `journal-new` skill); they start it in their
  own tool;
- **a question**, for something that only needs reading: `tigerharness ask
  <their vendor>`, with their file, `.claude/agents/<Name>.md`, in the
  prompt. A vendor that takes no questions gets a job.

"""
#: What shows, however the lines are wrapped, that a team keeps that
#: paragraph in words of its own: either of these, both in the shipped one.
_AGENTS_MD_OTHER_VENDORS_MARKS = (
    "**A teammate in another tool.**",
    "Nobody plays a teammate in a tool that is not theirs",
)
_AGENTS_MD_BEFORE = (
    "Each persona keeps its own notebook. The auto memory loaded at session\n")

# Charter: the team's operating manual -- mission, scope, permissions,
# conventions, and how to use the knowledge base. Seeded with TODOs so
# the team fills in the team-specific bits, but the structure is fixed.
# AGENTS.md (the auto-loaded entry point) points every persona here for
# mission and scope before any work.
_TRAITS_BLOCK_TEMPLATE = """

## Initial personality traits (Operator's words, verbatim)

> {traits}

**First-session instruction:** before substantive work, expand these
traits into the full persona prompt above -- voice, working style,
strengths, how you handle disagreement -- then REPLACE this whole
section with the polished result. Don't copy the words; embody them.
Quote the original traits in your first commit/work note so the
Operator can check the expansion against the source.
"""


_CHARTER_README = """\
# Team charter -- {team}

The single entry point for everyone (human and persona) joining this
team. Read this first; everything else follows from here.

## Mission

> TODO: One paragraph -- why this team exists and what success looks like.

## Project and scope

- Primary project this team owns: TODO (path, repo, or product).
- What this team does NOT own: TODO (so we don't drift).

## Permissions and boundaries

- Allowed write zones for every persona on this team:
  - This team folder (your own configs, knowledge, charter, agent
    files, notebooks, skills).
  - TODO: the project repo this team owns.
- Everything else is read-only unless the Operator explicitly
  authorizes it in a session.

## Working conventions

- Branch naming: `work/YYYY-MM-DD-<slug>`
- Commit prefix: `<persona>:` (e.g. `chief:`, `scout:`)
- Self-critique 2x on every non-trivial change: round 1 for
  correctness/completeness, round 2 for safety/edge cases. Document
  what each round caught in the commit body under a
  `Self-critique 2x applied:` block.
- Never `git push --force`, never push to `main`, never `--amend`,
  never `git add -A`, never `--no-verify`.

## Using team knowledge

The `../knowledge/` folder is the team's curated reference base.
Start at `../knowledge/INDEX.md` (or `../knowledge/README.md` if no
index exists yet) and drill into the topic you need -- don't load
the whole base eagerly.

Each persona also keeps its own notebook,
`../.claude/agent-memory/<persona>/`: what it learned working here that
the repo does not already record.

## First-read checklist for new personas

Before any substantive work, every persona reads (in order):

1. This charter (you are here).
2. `../knowledge/INDEX.md` (or `../knowledge/README.md`).
3. The owned project repo's top-level `README.md` for context on
   the work the team actually does.
4. Their own notebook's index,
   `../.claude/agent-memory/<persona>/MEMORY.md` (the default
   persona's loads at session start). It is most useful once you
   already know what the team is and what it works on.

## Updating this charter

When team scope, permissions, or conventions change, update this
file in the same commit as the change. A stale charter is worse
than no charter.
"""

# Knowledge: the team's curated reference base entry point. Seeded as
# a README so the dir is committable; replaced/augmented with INDEX.md
# once the team has more than a handful of topics.
_KNOWLEDGE_README = """\
# Team knowledge -- {team}

This folder is the team's curated, lazy-loaded reference base.
Personas read from here on demand -- not eagerly -- so the corpus
stays cheap to keep open.

## How to organize

Top-down, with a clear entry point:

- `INDEX.md` -- one-paragraph header, one line per topic. Personas
  read INDEX first, then drill into the topic they need.
- `<topic>.md` -- one file per topic. Keep each under ~200 lines;
  if it grows, split it and add a topic-local TOC.
- `team-lessons.md` -- the exception: `../AGENTS.md` loads it into every
  session. One line per lesson, and short.

## How to use

1. Start at `INDEX.md`. Until you have one, this `README.md` is the
   entry point -- replace with `INDEX.md` once topics accumulate.
2. Read only the topic file you need.
3. When the underlying code or process changes, update the matching
   topic file in the same commit.

## What belongs here

- Curated, evergreen reference the team needs repeatedly.
- Per-module deep dives, architecture maps, working agreements.
- Convention guides specific to this team's project.

## What does NOT belong here

- Team governance -- mission, scope, permissions, and conventions
  live in `../charter/`, not here. Knowledge is reference material;
  the charter is the operating manual.
- Personal memory -- use your notebook, `../.claude/agent-memory/<persona>/`.
- Source code -- use the project repo.
- Stale content -- prune aggressively.
"""

_GITIGNORE = """\
# Tigerharness team -- secrets and runtime state
configs/.env
# The team-root journal/ is the subscription-backend task queue: status.json,
# progress.md, worklog/, locks -- runtime state, not source. The leading
# slash pins this to the ROOT journal/ only.
/journal/
# Machine-local drive state inside that journal, ignored on its own too, so
# a team that tracks its journal (a `!/journal/` negation) still never
# commits it: the drive timer's sent-note record, the billing-refusal
# marker (it names this machine's unit), and the per-task lock files.
/journal/.drive-timer.json
/journal/.billing-refused
/journal/.locks/
# The board watch's record of reported tasks and its per-session locks.
/journal/.board-watch/
# The drive feed's record of the running drives' Slack threads.
/journal/.drive-feed/
# Whether the team's drives pause because the Claude plan is nearly used up.
/journal/.usage-pause.json
# This machine's Claude Code settings: init writes the absolute path of the
# default persona's notebook there (autoMemoryDirectory), and Claude Code
# saves permission answers there. The notebooks themselves
# (.claude/agent-memory/) are committed; a `memory: local` agent's are not.
.claude/settings.local.json
.claude/agent-memory-local/
"""

#: Appended by ``init --refresh`` in a team whose roster puts a teammate on
#: another vendor: state files that only such a team has.
_GITIGNORE_OTHER_VENDORS = """
# With a teammate on another AI vendor: which task of each starts next, which
# drive ended before it began, and what was told of each vendor's trouble.
/journal/.next-drives.json
/journal/.failed-starts.json
/journal/.vendor-waits.json
"""
#: For a team with anybody on another vendor than the one every team had first
#: (:mod:`tigerharness.notebooks`): all of it, or a teammate.
_GITIGNORE_NOTEBOOKS = """
# Whose tool wrote each teammate's notes last.
/journal/.notebooks.json
"""
#: One for each such vendor.
_GITIGNORE_OTHER_VENDOR = """
# The pause of that vendor's plan, and its refused claim.
/journal/.usage-pause-{vendor}.json
/journal/.billing-refused-{vendor}
"""

# Marker printed above a block appended by ``init --refresh``, so a reader
# can tell a topped-up team's shipped rules from its own.
_GITIGNORE_APPEND_HEADER = (
    "# --- added by `tigerharness init --refresh` (shipped template) ---"
)
