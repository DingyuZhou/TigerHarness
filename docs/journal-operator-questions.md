# Operator questions: park a task and ask

## At a glance

- **What:** a drive that meets a decision only the Operator can make
  **parks that one task** instead of waiting. The question goes into the
  task's `questions.md`, the folder moves to `journal/needs_input/`, and
  the drive ends. The next drive takes the rest of the queue.
- **Answering:** write under `**Answer:**` in `questions.md`, then run
  `tigerharness journal answer <id>`. It copies your answer into
  `journal/operator/<id>.md`, the one place a drive takes your words
  from, and then puts the task back in `active/`; the next drive resumes
  it before starting anything new.
- **Must-not-miss:** a drive never waits for a reply in its session, and
  never runs `journal answer`; a Slack reply answers nothing, since
  nothing reads Slack.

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
   |     -> records the answer, with the sha256 of the question it answers,
   |        in journal/operator/<id>.md (before anything moves)
   |     -> moves needs_input/<id>/ back to active/<id>/
   |     -> state=in_progress, idle
   |     -> next_action: "Operator answered -- read their answer in
   |        journal/operator/<id>.md and continue"
   v
the next drive resumes it (an idle task comes before a new one), reads the
answer there and continues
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

`journal answer` copies what is under the question's last `**Answer:**`
line (without the two instruction lines) into `journal/operator/<id>.md`
and prints it back, so you see what the drive will read. An empty answer
is recorded as an empty one.

## The commands

**`journal release <id> --state needs_input --question <file>`** (the
drive) parks the task. The question is the ticket: with no file, or an
empty one, it refuses (exit 1) and changes nothing. The journal sends
nothing itself; the driver notifies through the `slack-notify` skill.

**`journal answer <id> [--note "<text>"] [--ok]`** (the Operator) records
the answer, then puts the task back. `--note` replaces the default
`next_action`. It refuses a task that is not parked, and refuses inside a
drive. If it cannot write `journal/operator/`, it moves nothing. If it is
killed halfway, run it again: the answer is not recorded twice. A task
that had used up its claims (`max_sessions`) gets one more, or no drive
could act on the answer. `--ok` makes the answer your OK to land the one
commit the question names on a line of its own, `tip: <40 hex>`; it
refuses a question that names none, or more than one.

**`journal operator-ok <40 hex> [--format json]`** (read-only, for a
landing script) lists the OKs you gave for exactly that commit: exit 0
with one, 1 with none, 2 for an id that is not 40 hex digits.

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

## Where your words live: `journal/operator/`

A drive obeys you, so what counts as your words must be something a drive
cannot write. They are only what `journal/operator/<task-id>.md` holds:

- your answers, each with the sha256 of the question it answers, and for
  a landing OK the commit it names (`journal answer`);
- a brief's "Operator's original message (verbatim)" section, kept by
  `journal new` when you, not a drive, queue the task. A task a drive
  queues claims no words of yours.

Anything else that says "the Operator said" (a `task.md`, `questions.md`,
a note, a commit) is a teammate's claim. When a drive claims a task whose
last question has no answer there (moved back by hand, or the question
changed after your answer), the claim parks it again in `needs_input/`
without counting a try. (A task out of tries is blocked first, as
always: `journal release` gives it one more, and the claim after that
parks it.)

Each entry's text is quoted line by line with `>`, so nothing in an answer
or a brief can pass for another entry or an OK:

```markdown
## answer 2026-12-13T01:02:03Z
question-sha256: <64 hex>
ok: <40 hex>

> yes, land it
```

The first command that knows the folder makes it, with
`grandfathered.txt`: the tasks already in the journal then, and the date.
For those, the brief's verbatim block and the answers in `questions.md`
stand, and no file is written for them.

**Until drives run in a box that cannot write this folder, this is a
rule, not a wall**: `journal answer` refuses inside a drive only as a
seatbelt against an honest mistake.

## Parked or blocked

`needs_input` is not `blocked`. A blocked task is stuck on something and
stays in `active/` for a person to look at; a parked one is waiting for an
answer, and has a way to get it.

The rules a drive follows are in the journal's `OPERATING.md` and the
`drive-journal` skill; where this page differs, they win.
