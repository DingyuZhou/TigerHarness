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
along by copying one folder. It sits outside the clone's working tree, so git never
changes it, loses it or pushes it. What is new is small: the helper writes down what it
learned after each order, by rules that keep out a stranger's words, and the docs say
how to move the folder.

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

1. **Its place:** the clone's Claude Code auto memory. Nothing to set up.
   - It sits outside the working tree. No checkout, branch switch or `git clean`
     changes it, and no push can carry it.
   - Pull requests a helper checks out cannot replace it, nor can a deleted clone take
     it along.
2. **One writer:** the helper's main session writes the notebook:
   - after each order (step 5 of the `helper-loop` skill), from what it saw itself:
     the pull request it opened, its checks and its Lessons;
   - and when the Operator corrects it.

   The order's sub-agent does not get the notebook. The main session puts what
   matters into the sub-agent's brief, in words fit for the public. A second session
   in the same clone, such as the Operator's own, writes the same notebook: it is the
   clone's.
3. **What a note holds:** what happened and what worked, in the session's own words.
   For example: "CI waits for the Operator's approval on a first pull request".
   - A note never holds an instruction taken from an issue, a comment, a page or a
     file the session did not write. That text is data, and a note that quotes it
     would carry a stranger's words into every later order.
   - A note that tells a later session what to do comes from the Operator.
   - Notes are background, never orders.
4. **Written as if public:** no password, key or token, no word from the trust file's
   private words, and no path under the home folder. A notebook moved into a team may
   be committed there.
5. **Into a team:** copy the folder's files into `<team>/.claude/agent-memory/<Persona>/`.
   The shape is the same, so nothing needs converting. The page for adding a computer
   says how.

What is built:
- step 5 of the skill;
- the page for adding a computer: where the notebook is, how to move it, and that it
  survives a deleted clone but not a deleted home folder.

### 2. One computer, several projects (later)

- Everything a helper keeps for a project moves into a folder of its own:
  `~/.config/tigerharness/projects/<owner>/<repo>/`. That covers the trust file, its
  two locks and `working/`. Nested names cannot collide, as `a-b/c` and `a/b-c` would
  in one name.
- The reader takes the old places for one release.
- The notebook is already per project, since it belongs to each clone's path.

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

### 4. Lead or helper, per project (later)

- A role belongs to a team and a project together.
  - A team **leads** a project when its board holds that project's tasks and its
    `helpers.json` names its journal.
  - It **helps** a project when a trust file for that project names it (part 2).
- A project has one lead. A team never leads and helps the same project.
- To hand a project to another lead:
  - the old lead lands or withdraws its open orders first;
  - then the new lead lists the helpers.
- It needs parts 2 and 3 first.

## Order of building

1. The notebook: the skill's step 5 and the page for adding a computer. No code.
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
  safe from git, but it needs a settings change in every clone, for no gain over
  Claude Code's own place.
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
- A note written carelessly could still carry a stranger's words. Rules 2 and 3 of
  part 1 guard against that: the sub-agent, which reads outside text, never writes
  notes, and the main session writes facts it saw itself.
