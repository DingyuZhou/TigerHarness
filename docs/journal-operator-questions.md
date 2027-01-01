# Operator questions: park a task and ask

## At a glance

- **What:** a drive that meets a decision only the Operator can make
  **parks that one task** instead of waiting. The question goes into the
  task's `questions.md`, the folder moves to `journal/needs_input/`, and
  the drive ends. The next drive takes the rest of the queue.
- **Answering:** run `tigerharness journal answer <id> --say '<your
  answer>'`. The first run shows the question as `questions.md` holds it
  now, and its digits; if it is the one you read, run it again with
  `--asked <digits>`. That records your answer in
  `journal/operator/<id>.md`, the one place a drive takes your words
  from, and then puts the task back in `active/`; the next drive resumes
  it before starting anything new.
  Text written under `**Answer:**` in `questions.md` is not read: drives
  write that file.
- **A question that asks to land a commit:** a yes is `--ok <the commit>`,
  with no words (`tigerharness journal answer <id> --ok <40 hex>`, then
  the command it prints). A no, a question or a yes with a condition is
  `--say`, without `--ok`, and lands nothing. [More
  below](#a-yes-to-landing-a-commit).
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
the Operator reads the question in questions.md
   |
   |  tigerharness journal answer <id> --say '<their answer>'
   |     -> shows the question as the file holds it now, and its digits;
   |        records no answer yet (but ends a landing OK of yours)
   |  tigerharness journal answer <id> --asked <digits> --say '<their answer>'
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
> _(Operator: answer with `tigerharness journal answer <task-id> --say '<your answer>'`;
> text written here is not read)_

---
```

For a question that names a commit to land, that note gives the `--ok`
command for a yes as well.

A question that can be answered on a phone gives the context in a line or
two, the options with what each costs, the driver's own pick and why, and
what it will do if you answer "use your judgment".

`journal answer` records what you give with `--say`, never what is under
`**Answer:**`: a drive can write there before you answer. It prints back
what it recorded. An empty `--say ""` is recorded as an empty answer.

## The commands

**`journal release <id> --state needs_input --question <file>`** (the
drive) parks the task. The question is the ticket: with no file, or an
empty one, it refuses (exit 1) and changes nothing. The journal sends
nothing itself: it prints the command the driver tells the Operator with,
`tigerharness notify text '<words>' --kind question --task <id>`, whose
DM says who asks, about what, and where to answer: in the Operator's
chat with the team's default persona, which runs `journal answer` at
their word (`--ok <tip>` for a yes to landing a commit). The commands
stay in `questions.md`; the DM names none ([notify.md](notify.md#send)).

**`journal answer <id> --asked <digits> --say '<text>' [--note "<text>"]`**
(the Operator) records the answer, then puts the task back. `--say` is
required, except with `--ok`, which takes no words; `--say -` reads the
words from stdin, for words with an apostrophe, which ends a
single-quoted `--say` (a quoted heredoc, `<<'EOF'`, keeps every
character; an empty stdin is refused). `--asked` names the question you
answer: 32 or more leading hex digits of its sha256 (of all of
`questions.md` when it holds no `## Q<n> - ` question, or of nothing when
it is gone). A drive can change `questions.md` after you read it, so
without `--asked`, or with digits of another question, the command
records no answer: it shows the question as the file holds it now,
control characters escaped, and the command with its digits. If that is
not what you read, leave the task parked. One thing it does at once: any
`--say` without `--ok` ends a landing OK of yours that still stands on
the task (below). `--note` replaces the default `next_action`. It refuses
a task that is not parked (except to end an OK), and refuses inside a
drive. If it cannot write `journal/operator/`, it moves nothing. If it is
killed halfway, run it again: the answer is not recorded twice. A task
that had used up its claims (`max_sessions`) gets one more, or no drive
could act on the answer.

**`journal answer <id> --asked <digits> --ok <40 hex>`** (the Operator)
records your yes to landing that commit; see the next section.

**`journal operator-ok <40 hex> [--format json]`** (read-only, for a
landing script) lists your OKs for exactly that commit that still stand:
exit 0 with one, 1 with none, 2 for an id that is not 40 hex digits.

**`journal abort <id> [--reason "<text>"]`** closes it unanswered, when the
answer is "don't do this": the whole folder moves to `done/`, and an OK
you gave on the task ends.

## A yes to landing a commit

Some changes land only with your own OK, for one exact commit. The
question names it, on a line of its own: `tip: <40 hex>` (a list item, a
number, backticks or bold are fine).

```
tigerharness journal answer <id> --ok <40 hex>
   -> shows the question as the file holds it now; records nothing
tigerharness journal answer <id> --asked <digits> --ok <40 hex>
   -> records "OK to land <40 hex>", and puts the task back
```

- **`--ok` is a yes and takes no words.** With `--say` or `--note` it is
  refused (exit 2) and records nothing: an OK recorded with words would
  land the change whatever they say. A no, a question or a condition
  ("yes, once CI is green") goes in `--say`, without `--ok`, and lands
  nothing.
- **Copy the commit from the question you read.** A tip a drive changed in
  the file afterwards no longer matches yours. The question must name that
  commit and no other; if not, `--ok` says so at the first command.
- **An OK stands until your next words on the same task.** To take one
  back before it lands: `tigerharness journal answer <id> --say 'no,
  wait'`. That one command ends the OK, whatever state the task is in
  (finished, broken, locked, parked on something else), and `journal
  operator-ok` no longer lists it. If the task is parked on a question, the command
  then shows it: your words answer it only once you run the second
  command, as always. `journal abort <id>`, run by you, ends an OK too,
  also when it cannot close the task (a drive holds it, say). `journal
  stop` does not: a drive that is landing finishes that step first.
  Neither undoes a landing that already went out.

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
  a landing OK the commit it names and one fixed text (`journal answer`);
- what a brief's "Operator's original message (verbatim)" section
  quotes (its `>` lines), kept by `journal new --operator-words` when
  your own session queues your ask, which prints what it kept (and so for
  words you add later, [`journal tell
  --operator-words`](journal.md#more-words-for-a-task)). The
  section's other lines (where you said it, a teammate's reading note)
  are not kept. The section must be plain: `>` lines, blank lines,
  headings and text at the margin. Anything else (a line right after a
  quote with no blank line or `>` before it, a list, a code block, HTML,
  an indented line, a heading underline, a line break Markdown does not
  make) is refused, and no task is created: Markdown may show a quote
  there otherwise than it reads. Only one level-2 heading (`## `) naming
  the section counts, outside code blocks, and the brief must have no
  other line that may read like it (in a code block, indented, underlined
  with `---`). Above the section, no line may start with `<` (HTML can
  hide what follows), and no line of a code block may be less indented
  than its opening fence (Markdown may end the block there).
  Never by default: a program that queues tasks unattended (an approval
  hand-off, say) may have put a teammate's text under that heading. A
  task a drive queues claims no words of yours.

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

> no, wait: is the cache safe to drop?

## answer 2026-12-13T04:05:06Z
question-sha256: <64 hex>
ok: <40 hex>

> OK to land <40 hex>

## answer 2026-12-13T05:06:07Z
ends-ok: <40 hex>

> no, wait
```

The first command that knows the folder makes it, with
`grandfathered.txt`: the tasks already in the journal then, the date, and
for each the sha256 of its last question block (the question and the
answer written under it) and of its brief's verbatim section. While
unchanged, that quote and that answer in `questions.md` stand; the claim
says which still do. A task parked then, and a question asked later,
needs its answer here, like any task's. The folder appears with its list
or not at all. Only the command that makes
the folder writes the list: deleted, it is never made again, and nothing
is grandfathered.

A claim that cannot read a task's `questions.md` or this folder (anything
but a regular file, or over 4 MiB, counts as unreadable) blocks the task: refused and left as it was, it would be offered to a drive again at
every check.

**Until drives run in a box that cannot write this folder, this is a
rule, not a wall**: `journal answer` refuses inside a drive only as a
seatbelt against an honest mistake.

## Parked or blocked

`needs_input` is not `blocked`. A blocked task is stuck on something and
stays in `active/` for a person to look at; a parked one is waiting for an
answer, and has a way to get it.

The rules a drive follows are in the journal's `OPERATING.md` and the
`drive-journal` skill; where this page differs, they win.
