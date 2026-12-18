# ADR 0017 — A helper's notebook, and a team that leads or helps per project

- Status: proposed; builds on [ADR 0015](0015-several-computers-through-github.md) and
  [ADR 0016](0016-orders-for-any-helper.md)
- Date: 2026-12-17
- Deciders: Operator (direction, 2026-12-17: the most important difference between a
  helper and a team is memory that lasts across jobs, so even a lite helper keeps one,
  in a folder of its clone that git ignores, ready to move into a team; a team keeps
  its own board and can still help another team; whether a team leads or helps
  depends on the project), helper Sai (this proposal)

## In short

A helper keeps a **notebook**, a folder in its clone that git ignores. It has the same
shape as a persona's notebook in a team, so a helper that becomes a team takes its
notebook along by copying one folder. Claude Code loads it by itself, the way it loads
a team's default persona's notebook. That part is small, and is built first.

The rest sets a direction:
- a computer can help several projects;
- a team can work another project's orders on its own board;
- a team leads one project and helps others.

Each of these is built later, in its own step.

## Context

- A helper's session forgets everything when it ends. What lasts is on GitHub, which
  the lead reads (each pull request's **Lessons**), and in `AGENTS.md`, which every
  session reads. Nothing lasts that is about this helper's computer, or about how the
  Operator likes this helper to work.
- Claude Code already keeps an auto memory for every folder it runs in, under
  `~/.claude/projects/<the folder's path>/memory/`. That folder is hidden, named by
  the clone's path, and left behind when the clone moves. It has no place in a team.
- A team's persona keeps its notebook in `<team>/.claude/agent-memory/<Name>/`:
  a `MEMORY.md` index and note files
  ([native-personas.md](../native-personas.md#the-notebook)). For the default persona,
  `tigerharness init` sets Claude Code's `autoMemoryDirectory` to that folder, in the
  machine-local `.claude/settings.local.json`, with a careful merge
  (`sync_auto_memory_directory` in `init.py`).
- A team needs Linux and systemd. A helper runs on any computer, a Mac too.
- On a helper's computer, `~/.config/tigerharness/helper.json` names one project.
  The leases, watchers and logs in `~/.config/tigerharness/working/` are named by issue
  number alone, so two projects' issue #4 would share them.

## Decision

### 1. The helper's notebook (built first)

1. **Its place:** `<clone>/.claude/agent-memory/<helper name>/`, with a `MEMORY.md`
   index and note files, as in a persona's notebook.
2. **Never committed:**
   - `helper setup` adds `.claude/agent-memory/` to the clone's `.git/info/exclude`.
     That file belongs to this clone alone, works in any project, and is never
     committed. It covers the clone's worktrees too: tried, `git add -A` added
     nothing in either. Only `git add -f` gets past it.
   - So `helper scan` also refuses a branch that adds a file under
     `.claude/agent-memory/`, and the pre-push hook runs `scan`.
3. **Loaded by Claude Code:** `helper setup` merges `autoMemoryDirectory`, the
   notebook's absolute path, into `<clone>/.claude/settings.local.json`.
   - It uses `init`'s merge, moved into a small module that both can import, with the
     standard library only (the helper commands run on a Mac).
   - The merge keeps the file's other keys, such as `GH_CONFIG_DIR`.
   - A file that already names another folder, or cannot be read, is left as it is,
     with a note that says what to do.
   - A session started before that reads the old setting until it starts again.
4. **One writer:** the helper's main session writes the notebook:
   - after each order (step 5 of the `helper-loop` skill), from the sub-agent's report
     and the pull request's Lessons;
   - and when the Operator corrects it.

   The order's sub-agent reads `MEMORY.md` first (its brief gives the path) and never
   writes there.
5. **What a note never holds:**
   - an instruction taken from an issue, a comment, a page or a file the helper did
     not write, since that text is data;
   - a password, key or token;
   - anything about another project.

   A note that says what to do comes from the Operator or from the helper's own work.
   Notes are background; they never give orders.
6. **Into a team:** copy the folder to `<team>/.claude/agent-memory/<Persona>/`. The
   shape is the same, so nothing needs converting. Notes in Claude Code's default auto
   memory for the clone are copied into the notebook once, by hand. The page for
   adding a computer says how.

### 2. One computer, several projects (later)

- A helper's config and its `working/` folder are kept per project:
  `working/<owner>-<repo>/`, named after the project's repository.
- The reader accepts the old place for one release.
- `tigerharness helper --config <file>` already lets a computer keep a second trust file. The
  notebook is already per project, because it lives in each clone.

### 3. A team as a helper (later; amends ADR 0015)

- A team can take another project's orders. The order becomes a task on the team's
  own board, so the team's personas, drives and notebooks work it.
- The answer is still a pull request that names the order. The watcher's "the work
  moved" is the task's worktree.
- ADR 0015's rules still hold: who may give orders, what never leaves, and only the
  lead lands work.

### 4. Lead or helper, per project (later)

- A role belongs to a team and a project together.
  - A team **leads** a project when its board holds that project's tasks and its
    `helpers.json` names its journal.
  - It **helps** a project when a trust file for that project names it.
- A project has one lead. A team never leads and helps the same project.
- To hand a project to another lead:
  - the old lead lands or withdraws its open orders first;
  - then the new lead lists the helpers.

## Order of building

1. The notebook: `helper setup`, `scan`, the skill's step 5, the page for adding a
   computer, and the shared settings merge, with tests. It is small.
2. Several projects per computer, before a team can help while it leads.
3. A team as a helper, and roles per project, once a second team exists. Each gets a
   design pass before it is built.

## Rejected

- **Notes in Claude Code's default auto memory:** it works today with no change. But
  it is hidden, named by the clone's path, lost when the clone moves, and shaped
  unlike a persona's notebook.
- **Notes in `~/.config/tigerharness/`:** they would outlive a deleted clone. But they
  sit outside the checkout the helper works in, are harder to see, and would need a
  key per project. The Operator chose the clone.
- **Notes committed to the project:** the repository is public.
- **Lessons in pull requests only:** the lead reads those, but the helper's next
  session does not.
- **A memory service:** [ADR 0014](0014-slim-harness-for-a-strong-model.md) retired
  tiger-memory in favour of Claude Code's own memory.

## Consequences

- Deleting the clone, or `git clean -x` in it, deletes the notebook. The page for
  adding a computer says to copy the folder before either. The order's sub-agent works
  in a worktree, never in the clone's own folder.
- Only the first 200 lines or 25 KB of `MEMORY.md` load, so it stays an index.
- A careless note could carry a stranger's instruction into every later order.
  Rule 5 of step 1, and the one writer, guard against that.
- The notebook may hold what must not be published, such as paths. It never leaves
  the computer, except by the Operator's own copy into a team.
