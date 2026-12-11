# Operator questions: park a task and ask

## At a glance

- **What:** a drive that meets a decision only the Operator can make
  **parks that one task** instead of waiting. The question goes into the
  task's `questions.md`, the folder moves to `journal/needs_input/`, and
  the drive ends. The next drive takes the rest of the queue.
- **Answering:** write under `**Answer:**` in `questions.md`, then run
  `tigerharness journal answer <id>`. The task goes back to `active/` and
  the next drive resumes it before starting anything new.
- **Must-not-miss:** a drive never waits for a reply in its session; and
  a Slack reply answers nothing, since nothing reads Slack.

`ls journal/needs_input/` shows what is waiting for you, with or without
Slack; `journal sweep` lists it too.

## The round trip

```
a drive meets a decision it cannot make
   |
   |  1. writes the question to a file
   |  2. tigerharness journal release <id> --state needs_input --question <file>
   |       -> adds the question to questions.md
   |       -> state=needs_input, no session attached
   |       -> moves active/<id>/ to needs_input/<id>/
   |  3. tells the Operator through Slack, and ends
   v
the Operator writes the answer in questions.md
   |
   |  tigerharness journal answer <id>
   |     -> moves needs_input/<id>/ back to active/<id>/
   |     -> state=in_progress, idle
   |     -> next_action: "Operator answered -- read questions.md and continue"
   v
the next drive resumes it (an idle task comes before a new one), reads the
answer and continues
```

With the drive timer installed, `journal answer` wakes its watcher, so
that drive starts within seconds.

## `questions.md`

A plain Markdown file in the task's folder. Each park adds one block: the
CLI writes the heading, the status and the place for the answer, and the
driver's `--question` file goes between them word for word.

```markdown
# Operator questions -- <task-id>

## Q1 - 2026-06-26T14:00:00Z - asked by Anzai
**Status:** OPEN

<the driver's question, as written>

**Answer:**
> _(Operator: write your answer here, then run
> `tigerharness journal answer <task-id>`)_

---
```

A question that can be answered on a phone gives the context in a line or
two, the options with what each costs, the driver's own pick and why, and
what it will do if you answer "use your judgment".

`journal answer` does not read the answer: it trusts you to have written
one. The drive that resumes the task reads it.

## The commands

**`journal release <id> --state needs_input --question <file>`** (the
drive) parks the task. The question is the ticket: with no file, or an
empty one, it refuses (exit 1) and changes nothing. The journal sends
nothing itself; the driver notifies through the `slack-notify` skill.

**`journal answer <id> [--note "<text>"]`** (the Operator) puts it back.
`--note` replaces the default `next_action`. It refuses a task that is not
parked. If it is killed halfway, run it again. A task that had used up its
claims (`max_sessions`) gets one more, or no drive could act on the answer.

**`journal abort <id> [--reason "<text>"]`** closes it unanswered, when the
answer is "don't do this": the whole folder moves to `done/`.

## When a drive should park

Deciding is the default; parking is the exception. The task's `autonomy`
(set by `journal new --autonomy`) says how much the drive decides alone:

- `judgement`: it makes the judgment calls, logs each as a `Decision:`
  line in `progress.md`, and parks only what belongs to the Operator
  (scope, priority, anything irreversible).
- `ask` (the default): it parks real judgment calls too, and still settles
  the trivial ones itself.

`needs_input` is not `blocked`. A blocked task is stuck on something and
stays in `active/` for a person to look at; a parked one is waiting for an
answer, and has a way to get it.

The rules a drive follows are in the journal's `OPERATING.md` and the
`drive-journal` skill; where this page differs, they win.
