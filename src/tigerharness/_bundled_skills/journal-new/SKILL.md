---
name: journal-new
description: Scaffold a new journal task (kind=task -- one assigned persona, from a PRD). Use when the user asks to "create a task", "start a journal entry", "scaffold a PRD as a journal task", or hands over a markdown brief they want tracked in the file-based subscription backend. ALSO use when an ask arriving in chat is too big for the turn it arrived in -- more than one working session, several files, or another persona's hands -- because that ask belongs in the queue, not inline. Wraps `tigerharness journal new ...`.
---

# journal-new

Skill for the **subscription backend's** scaffolder. Creates a new
journal task (`kind=task`, assigned to one persona) on disk under
`journal/active/<task-id>/`. The `drive-journal` skill then drives the
task from there.

The subscription backend runs work through the *interactive* agent app
(Claude Code or Codex) instead of a programmatic headless driver
(`claude -p` / `codex exec`; rails and billing:
`docs/subscription-backend.md`). See `docs/journal.md`
for the architecture.

## The defer test -- when an ask is too big for the turn

Most asks are answerable where they land. Some are not, and the cost
of guessing wrong is asymmetric: a deferred task can be picked up in
seconds, but an ask half-done inline leaves no record anyone else can
resume. So apply this test to every ask before starting it:

> If the ask needs more than one working session, spans several
> files, or needs another persona's hands, do not start it inline --
> queue it with `journal new` and say so in one line.

Any ONE of the three is enough. You are not being asked to judge
importance or difficulty, only *shape*: a big ask deferred is still
answered, just by a session with room to do it properly.

Queueing is no longer a promise someone will notice. A team with a
drive timer (`tigerharness drive-timer`) picks the task up at its next
check, within minutes -- so `journal new` *is* the trigger, not a note
asking for one. Say which it was in your one line, e.g. "Queued as
`20260812-1030-refactor-x` -- too big for a chat turn."

## Slack-triggered? Stay lean

When triggered from Slack to schedule a journal task, keep the thread
lean: a chat turn is for capturing the ask, not for doing it -- the
journal gives the request durable tracking with minimum ceremony, and
the real work has a better home inside a drive. So do the minimum:

1. Collect the Operator's message VERBATIM (the whole conversation
   that defines the ask) plus a short title and the owning persona
   (omit it to use the team's `default_persona`) -- nothing else.
2. Write a short PRD file: one line of ask, then the mandatory
   "Operator's original message (verbatim)" section (below). Then run
   exactly ONE command, from the team root:

   tigerharness journal new --kind task --prd <prd.md> \
       --title "..." [--persona <Name>]

   No LLM. The work itself happens later, inside
   `drive-journal`.
3. Reply with the task id — one short message.
4. STOP.

Forbidden on this rail: repo exploration, file reads beyond this
skill's own needs, design work, claiming, driving.
(Memory sweeps are no longer on this list: the `sweep-memory` skill's
Slack-bootstrap flow -- notify-first, split gate -- governs them, and a
Slack session runs it when triggered.)
All real journal work happens later via `drive-journal` -- in an
interactive session, a Slack session asked to drive, or the team's drive
timer. Scheduling lean is the rule whenever scheduling is all that was
asked. Rails: `docs/subscription-backend.md`.

## When to use this skill

Trigger when the user asks anything like:

- "scaffold this PRD as a journal task"
- "create a journal entry for ..."
- "start a new task for <persona>"
- hands over a markdown brief and says "track this"

Every task is `kind=task`: one assigned persona, one PRD. The old
`kind=workflow` (multi-persona, compiled from a team playbook) was
removed by tigerharness ADR 0014. For work that needs other personas,
assign the task to the owner and have the PRD name the other parts; a
step another persona does (an independent review, say) lands in that
persona's memory through `journal step-done --persona <P>` during the
drive.

If the user already has a PRD file on disk: read its path. If they
gave it inline in the message: write it to a temp file first (e.g.
`/tmp/<short-name>.md`), then pass that path.

## The verbatim Operator-message section (MANDATORY)

Every PRD this skill scaffolds MUST end with an "Operator's original
message (verbatim)" section. This is the relay-drift guard: the persona working the task
weeks later reads what the Operator actually said, not a paraphrase
of a paraphrase. If the PRD you were handed lacks the section, ADD it
before scaffolding (append it to the file); do not scaffold without it.

Copy-paste template:

```markdown
## Operator's original message (verbatim)

> <the Operator's message, quoted verbatim -- no paraphrase, no
> translation, no typo fixes; keep the original language. Multi-turn
> context goes in as multiple quoted blocks in order.>

(<attribution: who, date, channel -- e.g. "Operator, 2026-06-11,
Slack DM thread 1781169418.787159" or "Operator, in-session
instruction to Ayako">. If the wording above was relayed or
translated by a persona rather than copied, say so here.)
```

Reading notes (clarifying nicknames, typos, or term mappings) may
follow the quote, clearly marked as interpretation -- never edit the
quote itself.

**When there is no Operator message** (self-initiated follow-up, or a
task derived from another task's artifacts), the section still appears, stating that explicitly so its
absence is informative rather than ambiguous:

```markdown
## Operator's original message (verbatim)

None -- this task was not initiated by a direct Operator message.
Origin: <e.g. "follow-up drafted in task <id>'s artifacts" /
"self-diagnosis run" / "scaffolded by <persona> under
standing authorization <where>">.
```

## How to invoke

```bash
tigerharness journal new \
    --kind task \
    --prd <path-to-PRD.md> \
    --persona <persona-name> \
    [--title "<human label>"] \
    [--max-sessions 3]
```

`--kind task` is the default and the only kind; you can omit it.

Required args:

- `--prd` -- path to the PRD markdown file.
- `--persona` -- the persona this task is assigned to (must exist in
  the team's `configs/personas.yaml`). **Optional if the team
  declares `default_persona:` at the top of `configs/personas.yaml`**
  -- in that case omitting `--persona` uses the team default.
  `tigerharness init` seeds the first persona created on a team as
  the default automatically.

Optional:

- `--title` -- explicit human label. Defaults to the first H1 of the
  PRD, then `"task"` if none.
- `--max-sessions` -- soft ceiling on `drive-journal` invocations
  before the task moves to `blocked` for human review. Default 3; raise
  it with `--max-sessions N` for bigger tasks (e.g. "do this task in 10
  iterations" -> `--max-sessions 10`).
- `--early-exit` -- let the driver stop as soon as the task is done per
  its acceptance criteria. Default off: run the full `--max-sessions`
  budget ("N iterations = exactly N").
- `--autonomy ask|judgement` -- detached-run autonomy level (default
  `ask`). `judgement` lets the working persona self-resolve
  yellow-light judgment calls instead of releasing blocked, logging
  each as a `Decision:` entry in progress.md and the final work note.
  Red-light rules are never overridable; low-confidence decisions
  still escalate. Boundary defined in `charter/README.md` ("Autonomy
  levels for detached work").
- `--slug` -- override the slug portion of the task id.

## After scaffolding

The command prints the new task id and the task_dir path. Report these
back to the user so they can `cd` to inspect.

Tell the user: invoke the `drive-journal` skill in their interactive
session to start working the task. (Don't drive it yourself unless
they ask -- the scaffolder's job ends at task creation.)

## What gets created

In `<journal>/active/<task-id>/`:

- `task.md` -- the PRD verbatim (including the mandatory
  "Operator's original message (verbatim)" section).
- `status.json` -- seeded with `state=pending`, `sessions=0`,
  `kind=task`, and the persona / title / max_sessions from the args.
- `progress.md` -- empty starter file with a single H1.
- `artifacts/` -- empty subdirectory the task fills as it works.

On first use the scaffolder also lands a canonical `OPERATING.md` at
the journal root -- the vendor-neutral protocol the driver reads.

## Out of scope

- **Editing existing tasks.** This skill only creates. Status updates
  are driven by `drive-journal`.
- **Model calls.** The scaffolder is pure Python; the work happens
  later, inside a `drive-journal` session.
