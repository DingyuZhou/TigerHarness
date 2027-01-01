---
name: journal-new
description: Scaffold a new journal task (kind=task -- one assigned persona, from a brief). Use when the user asks to "create a task", "start a journal entry", "scaffold a PRD as a journal task", or hands over a markdown brief they want tracked. ALSO use when an ask arriving in chat is too big for the turn it arrived in -- more than one working session, several files, or another persona's hands -- because that ask belongs in the queue, not inline. Wraps `tigerharness journal new ...`.
---

# journal-new

Creates a journal task under `journal/active/<task-id>/`: one brief, one
assigned persona. The `drive-journal` skill works it from there. This
skill only creates; it never claims or works the task.

## Queue it, or do it now?

A task in the queue can be picked up in minutes, while an ask half-done
in a chat turn leaves nothing anyone else can resume. So before starting
an ask, check its shape:

> If it needs more than one working session, spans several files, or
> needs another persona's hands, queue it with `journal new` and say so
> in one line.

Any one of the three is enough; importance and difficulty do not matter.
On a team with a drive timer (`tigerharness drive-timer`), `journal new`
is the trigger: its watcher starts a drive within seconds (while the team
already works as many tasks as its `journal parallel` setting, the timer
starts the next one minutes after one ends).
Say which it was, e.g. "Queued as `20261208-103000-refactor-x-7f2a9c14`: too big for
a chat turn; the drive timer will pick it up."

More words for a task that is already queued or running are no new task:
`tigerharness journal tell <task-id> --note <file>` adds them to its brief
and has its session read them (`journal stop` is only for stopping it;
`--operator-words` works there as it does here).

## From a chat turn, stay lean

A chat turn that is only asked to queue work should capture the ask, not
start it: the drive has room to do it properly, and the chat does not.

1. Collect the Operator's words verbatim (every message that defines the
   ask), a short title, and the owning persona if one was named.
2. Write a short brief: a line or two of ask, then the verbatim section
   below.
3. Run one command from the team root (below), reply with the task id,
   and stop. No repo exploration and no design work: that is the drive's
   job.

## The Operator's message, verbatim (every brief)

Every brief ends with an "Operator's original message (verbatim)"
section. The persona who works the task, maybe weeks later, then reads
what the Operator actually said instead of a paraphrase of a paraphrase.
If a brief you were handed lacks it, add it before scaffolding.

```markdown
## Operator's original message (verbatim)

> <the Operator's message, quoted exactly: no paraphrase, no
> translation, no typo fixes; keep the original language. Several
> messages go in as several quoted blocks, in order.>

(<who, when, where -- e.g. "Operator, 2026-12-08, Slack DM thread
1781169418.787159" or "Operator, in-session instruction to Ayako">. If a
persona relayed or translated the wording rather than copying it, say
so here.)
```

Reading notes (a nickname, a typo, a term mapping) may follow the quote,
marked as interpretation. The quote itself stays as it was.

**`--operator-words`** records that section in `journal/operator/`, where
drives take the Operator's words from: pass it only when the quote is the
Operator's own, given to you in this session. Never in a drive, for a
brief someone else handed you, or for a task you derived: without the
flag the quote is context, not their words. It keeps only the section's
`>` lines, so keep the section plain (`>` lines, a blank line after each
quote, unindented text; no list, code block, HTML or indent): otherwise
it refuses and creates nothing.

When no Operator message started the task (a follow-up you found, or a
task derived from another task's artifacts), the section still appears
and says so, so that its absence is information rather than an
oversight:

```markdown
## Operator's original message (verbatim)

None -- this task was not started by a direct Operator message.
Origin: <e.g. "follow-up from task <id>'s review" / "scaffolded by
<persona> under the standing authorization in <where>">.
```

## The command

```bash
tigerharness journal new --prd <brief.md> \
    [--persona <Name>] [--title "<label>"] \
    [--max-sessions 5] [--autonomy ask|judgement] [--slug <slug>] \
    [--after <task-id> ...] [--operator-words]
```

- `--prd` (required): the brief. If it came inline in chat, write it to a
  file first, e.g. `/tmp/<short-name>.md`.
- `--persona`: who owns the task; must be on the roster in
  `configs/personas.yaml` (an alias resolves). Leave it out to use the team's
  `default_persona`.
- `--title`: a label. Defaults to the brief's first `#` heading.
- `--max-sessions`: how many drives may claim the task before no more are
  started on it, until a person looks (default 5). Each drive works the
  task until it is done, blocked or needs input, so raise this only for
  a task you expect to span many drives.
- `--autonomy`: `ask` (default) parks judgment calls for the Operator;
  `judgement` lets the persona decide them and log each as a `Decision:`
  line. The team charter (`charter/README.md`) draws the line between
  the two.
- `--slug`: overrides the slug part of the task id.
- `--after <task-id>` (repeatable): a task this one waits for. It starts
  only once that task is done (not aborted). Use it whenever the brief
  builds on another task's result: when the team works several tasks at
  once, creation order alone does not keep them apart. `journal after
  <id> <task-id>...` changes it later, while the task is pending.
- `--kind task` is the default and the only kind, so leave it out.

A task that needs other personas is still one task: assign the owner,
and let the brief name the parts others do. Their work, such as an
independent review, is recorded under their name through `journal
step-done --persona <P>` during the drive.

The exception is a teammate on another vendor (`vendor:` of their entry in
`configs/personas.yaml` names another tool than the owner's): no helper of
the drive can be them, so their part is a task of its own. Tell the owner
so in the brief; the drive queues it (`--persona <Name>`, with what a
helper would have been told: the branch, the commit range, how deep to go)
and waits for it with `journal release --after`. Asked in a chat for work
by such a teammate, queue it for them directly.

## What it creates

`journal/active/<task-id>/` with `task.md` (the brief, as given),
`status.json` (`pending`, `sessions` 0, the persona, title and limits),
a `progress.md` holding only a heading, and an empty `artifacts/`. On first use it also writes
the journal's `OPERATING.md`, the contract every drive follows.

The command prints the task id and folder. Report both. Then say how it
will be worked: the drive timer picks it up, or the user can ask for the
`drive-journal` skill in an interactive session. Don't drive it yourself
unless asked.
