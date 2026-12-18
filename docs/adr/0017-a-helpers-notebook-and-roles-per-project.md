# ADR 0017 — A helper's notebook, and a team that leads or helps per project

- Status: proposed; builds on [ADR 0015](0015-several-computers-through-github.md) and
  [ADR 0016](0016-orders-for-any-helper.md)
- Date: 2026-12-17
- Deciders: Operator (direction, 2026-12-17: the most important difference between a
  helper and a team is memory that lasts across jobs, so even a lite helper keeps one,
  ready to move into a team; a team keeps its own board and can still help another
  team; whether a team leads or helps depends on the project), helper Sai (this
  proposal)

## In short

A helper keeps a **notebook**: Claude Code's own auto memory for its clone. It has the
same shape as a persona's notebook in a team, so a helper that becomes a team takes it
along by copying its files. It sits outside the clone's working tree, so git never
changes it, loses it or pushes it. What is new is small:
- rules for what a note may hold, at the top of the notebook, where every session
  reads them;
- a step in the helper's loop that writes down what it saw;
- a saved copy of the notebook while an order's sub-agent works, so that a note the
  sub-agent should not have written is put back and shown to the Operator;
- a page that says how to move the folder.

The rest sets a direction, and names the questions each later step must answer first:
- a computer that helps several projects;
- a team that works another project's orders on its own board;
- a team that leads one project and helps others.

## Context

- When a helper's session ends, its chat is gone. Some things last:
  - GitHub keeps each pull request's **Lessons**, which the lead reads.
  - Every session reads `AGENTS.md`.
  - Claude Code keeps an **auto memory** for each project it runs in, in a folder
    named after the project's path: `~/.claude/projects/<that name>/memory/` (for a
    clone in `/Users/kim/TigerHarness`, `-Users-kim-TigerHarness`). A session
    loads the start of its `MEMORY.md` index and reads the note files it links when
    needed. The helper-loop skill does not use it today.
- A team's persona keeps its notebook in `<team>/.claude/agent-memory/<Name>/`, in
  the same shape: a `MEMORY.md` index and one note file per memory
  ([native-personas.md](../native-personas.md#the-notebook)).
- A team needs Linux and systemd. A helper runs on any computer, a Mac too.
- On a helper's computer, `~/.config/tigerharness/helper.json` names one project. Its
  locks (`helper.lock`, `helper-take.lock`) sit next to it. With ADR 0016, the
  leases, watchers and logs live in `~/.config/tigerharness/working/`, named by issue
  number alone.

## Decision

### 1. The helper's notebook (built first)

1. **Its place:** the clone's Claude Code auto memory, on by default. No setting to
   add. Claude Code keeps one per repository, shared by its worktrees.
   - It sits outside the working tree. No checkout, branch switch or `git clean`
     changes it, and no push can carry it. A deleted clone does not take it along.
   - But a project's checked-in `.claude/settings.json` may move it
     (`autoMemoryDirectory`), and may add hooks. On `develop`, that file is what the
     lead landed. So **the helper never checks out, in its clone, a branch the lead
     did not land or the helper did not make from one.** It reads another's pull
     request with `gh pr diff`. This rule protects more than the notebook, so it goes
     into the skill and the page for adding a computer.
2. **Who writes it:** every session in the clone loads the notebook, and may write
   to it.
   - The order's sub-agent loads it too: a reviewing sub-agent of this ADR found the
     clone's `MEMORY.md` in its own context (Claude Code 2.1.352; the docs do not say
     so).
   - It loads the copy its parent had when the parent started (seen too: another
     reviewing sub-agent held an index line the file no longer had). So a note
     written since reaches sub-agents only in the next session.
   - The helper's main session writes the notes about orders, at step 5 of the
     `helper-loop` skill.
   - The sub-agent's brief says not to write the notebook. That is a request to a
     model, so a check backs it:
     - before the sub-agent starts (step 4), `tigerharness helper notebook save <n>`
       copies the folder into `working/` (ADR 0016's folder);
     - before anything else at step 5, or when a later session continues the order,
       `helper notebook check <n>` compares them byte for byte;
     - on any difference it puts the saved copy back, keeps the changed one next to
       it for the Operator, and ends with exit code 2;
     - the session then tells the Operator and takes no new order until they have
       looked.
   - A session the Operator starts in the clone writes the same notebook, by the same
     rules. A note it writes while an order's sub-agent runs is kept aside the same
     way, not lost.
3. **What a note holds:** what happened and what worked, in the session's own words.
   For example: "CI waits for the Operator's approval on a first pull request".
   - Step 5 writes from what the main session saw itself: which way the order ended
     (a pull request, given back, or not finished), the checks it ran itself, and the
     Operator's words.
   - The pull request's Lessons were written by the sub-agent, after it read text from
     outside. Step 5 copies them, marked as the sub-agent's, into
     `proposed-lessons.md` in the notebook. That file is not in the index, so no
     session loads it. The next time the Operator talks to the session, it shows them;
     those the Operator keeps become notes.
   - So orders worked while the Operator is away add few notes by themselves. The
     lessons mostly come with the Operator.
   - A note never holds an instruction taken from an issue, a comment, a page or a
     file the session did not write. That text is data, and a note that quotes it
     would carry a stranger's words into every later order.
   - Only the Operator's notes, and the rules of rule 5, tell a later session what to
     do.
4. **Written as if public:** no password, key or token, no word from the trust file's
   private words, no path under the home folder, and no name or file of a company,
   an account or another project (`AGENTS.md`). A notebook moved into a team may be
   committed there.
5. **The rules travel with the notebook:** rules 1 to 4, in a few lines between two
   marker lines, head its `MEMORY.md`, which every session in the clone loads.
   - Rules kept only in the skill would not reach the notes written in other
     sessions.
   - Claude may rewrite `MEMORY.md` when it grows (the docs say it is asked to "merge
     or drop stale entries"). So `helper notebook check` also puts that block back
     when it is missing or changed.
6. **Into a team:**
   - Run `tigerharness helper scan` over its files first.
   - Then copy the note files into `<team>/.claude/agent-memory/<Persona>/`. The
     shape is the same, so no note needs converting.
   - Leave out `proposed-lessons.md` and the helper's rules block: the team has its
     own rules.
   - If that persona already has a notebook, add the index lines to its `MEMORY.md`.
     A note whose file name is taken gets a new name, in its `name:` and in its index
     line.
   - Only the first 200 lines of the index load, so trim it after a merge.
   - The page for adding a computer says how.

What is built, on top of the branch that brings the page for adding a computer
(pull request #127):
- `tigerharness helper notebook save|check <issue>`, with tests. It is the only code;
  the session gives it the notebook's folder, which Claude Code names in its own
  instructions.
- steps 4 and 5 of the skill, and the rule on branches it checks out;
- the page for adding a computer: where the notebook is, how to check that Claude
  Code's auto memory is on (`/memory`), how to move it, and that it survives a
  deleted clone but not a deleted home folder.

### 2. One computer, several projects (later)

- Everything a computer keeps for a project moves into a folder of its own:
  `~/.config/tigerharness/projects/<owner>/<repo>/`, in lower case, since GitHub
  names ignore case. That covers a helper's trust file, its two locks and `working/`,
  and a lead's list, `helpers.json`, which today names one project and one journal
  for the whole computer. Nested names cannot collide, as `a-b/c` and `a/b-c` would
  in one name.
- The reader takes the old places for one release.
- The notebook is already per project, since it belongs to each clone's repository,
  unless a user-level `autoMemoryDirectory` sends every project to one folder.
- Its design must answer:
  - one wait and one order at a time per computer, or per project?
  - which trust file does each clone's pre-push hook read?
  - an old version and a new one on the same computer would take different locks;
    how is that kept from happening?

### 3. A team as a helper (later; amends ADR 0015)

The direction: a team takes another project's orders, the order becomes a task on its
own board, and the team's personas work it. The answer is still a pull request that
names the order. Before it is built, its design must settle these conflicts with
ADR 0015:
- **What crosses over.** A helper reads nothing on its computer but its checkout. A
  team's sessions load its board, its `CLAUDE.md` and its personas' notebooks, all
  about its own project. What of that may enter another project's work, which is
  public?
- **Which account.** ADR 0015 refuses a helper account that can write to the project
  it helps. A team signs in to GitHub once per folder (`GH_CONFIG_DIR`). If that
  account leads its own project, it may land work there while it reads a stranger's
  text in the other project. So a team that helps needs a second account, or a
  second folder.
- **Whose notes.** A persona's notebook holds its own project. Rule 4 of part 1 keeps
  a helper's notes fit for the public; a persona's notes about another project need a
  rule of their own.
- **One name, one order.** ADR 0015 names one helper in each order, and a helper
  takes one order at a time. A team has several personas that could each work one.
  Does the team answer as one helper, or each persona as a helper of its own?

### 4. Lead or helper, per project (later)

- A role belongs to a team and a project together.
  - A team **leads** a project when its board holds that project's tasks and its
    `helpers.json` names its journal.
  - It **helps** a project when a trust file for that project names it (part 2).
- A project has one lead. A team never leads and helps the same project.
- To hand a project to another lead:
  - the old lead lands or withdraws its open orders first;
  - each helper's Operator adds the new lead's account to that helper's trust file;
  - and the new lead lists the helpers.
- It needs parts 2 and 3 first.

## Order of building

1. The notebook: `helper notebook save|check`, the skill's steps 4 and 5, and the
   page for adding a computer.
2. Several projects per computer, once a computer needs it.
3. A team as a helper, and roles per project, once a second team exists. Each gets its
   own design pass, which answers part 3's questions.

## Rejected

- **A folder inside the clone that git ignores** (the first draft, after the
  Operator's first idea). Git treats an ignored file as disposable. Tried: a branch
  that tracks the same path replaced the notes on `git switch`, and switching back
  deleted them. Since helper names are public, anybody can open a pull request that
  adds `.claude/agent-memory/<helper name>/MEMORY.md`. A helper that checks it out
  for review would load a stranger's notes in every later session, and lose its own.
  It also needed a settings merge, an exclude line and a `scan` rule.
- **Notes in `~/.config/tigerharness/`,** pointed to by `autoMemoryDirectory`: just as
  safe from git. But set per clone, it is one more setting in every clone; set once
  for the user, it mixes every project into one notebook. Claude Code's own place is
  per repository with no setting.
- **Notes committed to the project:** the repository is public.
- **Lessons in pull requests only:** the lead reads those, but the helper's next
  session does not.
- **A memory service:** [ADR 0014](0014-slim-harness-for-a-strong-model.md) retired
  tiger-memory in favour of Claude Code's own memory.

## Consequences

- The notebook is named by the clone's path. A clone moved to another folder starts a
  new, empty one, unless the folder is moved with it. The page for adding a computer
  says so.
- Only the first 200 lines or 25 KB of `MEMORY.md` load, so it stays an index.
- A note written carelessly could still carry a stranger's words. Rules 2, 3 and 5
  of part 1 guard against that: the main session writes only what it saw itself; the
  sub-agent's lessons wait for the Operator outside the index; a note the sub-agent
  made is caught by the saved copy, put back, and shown to the Operator; and every
  session reads the rules. The rules are for a model; the saved copy is the check.
- Claude Code's auto memory can be turned off. Then nothing is kept, and the page for
  adding a computer says how to tell.
