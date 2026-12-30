# ADR 0017 — A helper's notebook, and a team that leads or helps per project

- Status: part 1 accepted by the Operator (2026-12-19); parts 2 to 4 designed in
  [ADR 0018](0018-several-projects-and-a-team-that-helps.md);
  builds on [ADR 0015](0015-several-computers-through-github.md) and
  [ADR 0016](0016-orders-for-any-helper.md)
- Date: 2026-12-17
- Deciders: Operator (direction, 2026-12-17: the most important difference between a
  helper and a team is memory that lasts across jobs, so even a lite helper keeps one,
  ready to move into a team; a team keeps its own board and can still help another
  team; whether a team leads or helps depends on the project; 2026-12-19: the
  notebook is a folder of TigerHarness's, named after the project, set up once with
  the Operator, and they may choose another), helper Sai (this proposal)

## In short

A helper keeps a **notebook**: a folder of TigerHarness's, named after the project,
`~/.local/share/tigerharness/notebooks/<owner>/<repo>/`, that Claude Code uses as the
clone's auto memory. `helper setup` points the clone at it once, with the Operator. It
has the same shape as a persona's notebook in a team, so a helper that becomes a team
takes it along by copying its files. It sits outside the clone, so git never changes
it, loses it or pushes it, and a moved clone keeps it. What is new is small:
- one line in the clone's own settings, written by `helper setup`;
- rules for what a note may hold, in `AGENTS.md`, which every session reads;
- a step in the helper's loop that writes down what it learned;
- a saved copy of the notebook while an order's sub-agent works, so that a note the
  sub-agent should not have written is put back and kept for the Operator;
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
  - The setting `autoMemoryDirectory` names another folder for it. Claude Code reads
    it from any settings file; the path is absolute or starts with `~/`. Tried with
    Claude Code 2.1.352: two clones in different folders, each naming one folder in
    its `.claude/settings.local.json`, both loaded its notes, and a note one of them
    saved went there and not to Claude Code's own place. A clone with no such line
    did not see them. And with a checked-in `.claude/settings.json` naming another
    folder, the clone's local line won.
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

1. **Its place:** `~/.local/share/tigerharness/notebooks/<owner>/<repo>/`, the project's
   name in lower case (GitHub names ignore case), one folder per owner so that `a-b/c`
   and `a/b-c` never meet. It is kept data, so it goes where Linux keeps an
   application's data, next to TigerHarness's `~/.local/state/tigerharness/`, and
   apart from `~/.config/tigerharness/`, which holds the trust file.
   - `helper setup` makes the folder and writes its path into the trust file
     (`notebook`) and, as `autoMemoryDirectory`, into the clone's
     `.claude/settings.local.json`, keeping what else is there. `--notebook <folder>`
     chooses another. It refuses a folder inside the clone,
     `~/.config/tigerharness/`, Claude Code's own folder or one the sandbox keeps
     from a session's writes, or one that holds any of them; a link (a session
     may have made one, in place of the notebook); and a folder that holds more
     than notes (files named `.md`, folders of them, a Mac's `.DS_Store`), such as
     a program's: the sandbox may write the notebook. The first time, notes already in Claude Code's own place for this clone
     are copied over: into the project's first notebook, made by setup, in a clone
     that named none. That folder is left as it was, and setup says it is no longer
     read. Any other time setup copies none: they are older than the notebook, and
     a note deleted from it since would come back. While the clone does not name
     the notebook yet, setup lists them, to add by hand.
   - `helper wait` checks, each time it starts, that the clone's local settings
     still name the trust file's folder, and refuses with what to run when they do
     not. Without the line, Claude Code would quietly use its own place.
   - It sits outside the clone. No checkout, branch switch or `git clean` changes it,
     and no push can carry it. A deleted or moved clone leaves it as it is; the
     settings line moves with the clone. A new clone gets it when setup runs there.
     Two clones of one project on one computer share it.
   - A project's checked-in `.claude/settings.json` cannot move it, since the local
     line wins, but it may add hooks. On `develop`, that file is what the lead
     landed. So **in its clone, the helper never checks out, opens a worktree on,
     merges or rebases onto a branch someone else wrote.** The branches it may
     use are those the lead landed, the one the Operator names, and the `helper/`
     branches its own sessions write with the Operator (`AGENTS.md`). It reads
     another's pull request with `gh pr diff`.
   - An order's branch is written by the sub-agent, unreviewed, so it counts as
     someone else's. Unless the Operator names it, it is used only in the order's
     own worktree, `.worktrees/<dir>`, by the sub-agent; no session is started in
     that worktree. The Operator reads it from the clone, with `git diff` and `git
     log`.
   - This rule protects more than the notebook, so it goes into the skill and the
     page for adding a computer.
2. **Who writes it:** every session in the clone loads the notebook, and may write
   to it.
   - The helper's main session writes the notes about orders, at step 5 of the
     `helper-loop` skill.
   - The order's sub-agent loads the notebook too, as its parent had it when the
     parent started: a reviewing sub-agent of this ADR found the clone's `MEMORY.md`
     in its own context, one line older than the file (Claude Code 2.1.352; the docs
     do not say so). A helper's session can run for days, so the brief has the
     sub-agent read `MEMORY.md` from disk first, and the notes it names that fit the
     order.
   - The brief also says not to write the notebook. That is a request to a model, so
     a check brackets each run of the sub-agent, with one saved copy per computer
     (one per project since
     [ADR 0018](0018-several-projects-and-a-team-that-helps.md), section 1; shared by
     all its orders since 2026-12-30, item 6 there):
     - at step 4, right before the sub-agent starts (a continued order too),
       `tigerharness helper notebook before <n>` saves a copy of the trust file's
       notebook folder in one file, `working/notebook-copy.json`, with the issue,
       this session's id (a UUID), the pid of its Claude Code process, whether
       the command could see that process, when, and the folder's path. It
       writes the copy under a temporary name and renames it into place.
       A folder that is not there yet (Claude Code makes it at its first note) is
       read as empty;
     - a command in the sandbox can write the notebook and `working/`, and the
       Operator runs some of these commands in a terminal, so nothing there is
       trusted: the folder put back is the trust file's, which the sandbox cannot
       write, and a copy that names another counts as one that cannot be read;
       each folder is opened from the one above it, never through a link; a file
       is read only when it is a plain file (never a pipe), and only so far; and
       the check reads at most 2,000 entries, 16 folders deep, 1 MiB a file and
       16 MiB in all. Past that, `before`, `after` and `wait` refuse, and the
       Operator moves out by hand what is not notes. Their messages name no entry
       of the notebook: a sub-agent names those. The notebook holds no link:
       Claude Code reads the notes outside the sandbox, so `before` refuses one,
       and `after` never puts one back. `notebook` takes no `--config`, as
       `wait` takes none: it reads the login's own trust file;
     - it refuses when the clone's local settings do not name that folder, as
       `wait` does: then the session's notes go elsewhere, and the copy would guard
       the wrong folder;
     - first it runs `after` for a copy that no other live session holds. The copy
       names its holder itself: the session and the process noted in it, judged as
       ADR 0016 judges a lease (by its process where the command that saved it
       saw that process and this one sees its own session; else by its age,
       alive for six hours, and since 2026-12-30 while its order's watcher runs: on
       Linux the sandbox runs each command in a process
       space of its own), not by the issue's lease (a newer order in the same
       issue writes over that). A copy whose session is the one running the
       command counts as ended, as `lease_state` matches a lease's session: the
       same process, or the same session id started again (`--continue`) while
       its old process is not known to run. With no
       session id or no process to note, `before` saves no copy, and refuses with
       the one that is missing: a copy that names no holder could not be told from
       one another session holds.
       Amended 2026-12-30, for several orders at once: a copy that other live sessions
       hold for other orders serves this one too. `before` first puts the notebook
       back as that copy holds it (what a sub-agent wrote is kept aside), notes this order
       as one more holder, and saves nothing new, so no sub-agent's note gets into a
       copy. It always makes a folder for this order alone,
       `working/notebook-<n>.read/`, with the notebook as the copy holds it, and prints it
       as the folder the brief names: the sub-agent reads there, where no other is sent.
       And `helper start` puts the notebook back as the copy holds it before the session
       loads it, ending no order; the next `after` or `wait` tells what had changed;
     - if it refuses, it prints why, the copy's issue, and its holder's session id
       and process: while another live session holds that copy, the answer is to
       wait for that order, or, once the Operator knows that session is gone,
       `after --holder-gone <that session id>`; otherwise `helper notebook after
       <that issue>`. The session gives its order back
       (`helper return`), tells the Operator what `before` printed, and waits for
       the Operator, taking no order: the causes do not go away by themselves (a
       copy that cannot be read, a session that ended in a process that lives on,
       a settings line that is missing or names another folder), so going on would
       take and give back every later order;
     - `helper notebook after <n>` compares the notebook with the copy, entry by
       entry, never following a link. It reads only the trust file's folder.
       It refuses (exit 1) when no copy is saved, when the copy is not for this
       issue, or when another live session holds it for it (as above). Given no
       issue, it ends every order whose session is this one or gone, and with no copy
       there it ends with exit 0. The copy stays until its last order ends; until then
       `after` says to write no note, since the next one that ends would keep it
       aside. It removes the folder the sub-agent read, or, when that was written in,
       keeps it whole in the `.changed` folder;
     - a holder can look alive for good: a session that ended in a process that
       lives on (a Remote Control server, an editor). So `after --holder-gone
       <session id>` skips the hold check for the copy that session holds. Only the
       Operator runs it, once they know that session is gone; the skill never does;
     - a copy that cannot be read (written by a newer version, say) cannot be put
       back, and names no holder. `before` says so, and `after --set-aside`, run by
       the Operator, moves it aside whole, into `working/notebook-unread/` (under
       a new name if that one is taken), for them to compare by hand. It refuses a
       copy it can read;
     - unchanged, it removes the copy (exit 0). Changed, it first copies each changed
       or new entry, a link or a folder as it is, into
       `working/notebook-<n>.changed/`. That folder is never emptied; a file whose
       name is taken there gets a new one. Then, for each entry, it compares once
       more and puts the saved file back (a temporary file, then `os.replace`, inside
       the notebook's own folder), or removes a new entry. A file that changed again
       meanwhile is copied aside first. It notes "changed" in the copy before it puts
       anything back; last, it deletes the copy, and ends with exit 2. Stopped at
       any point, it runs again and finishes, with the same result;
     - `before`, `after` and `wait`'s check take the take lock once each, waiting
       for it 100 seconds at most, under Claude Code's two minutes for a command
       (then they refuse: a process left running may hold it); the check inside
       `before` runs under that same hold;
     - the session then tells the Operator, who looks at the `.changed` folder,
       keeps any note worth keeping, and deletes it. The notebook is clean already,
       so the loop goes on meanwhile;
     - step 5 runs `after` as soon as the sub-agent returns, however it ended: done,
       failed, or stopped by the Operator. If it refuses, the session tells the
       Operator what it printed, and takes no other order until they have freed
       the copy. Then step 5 goes on as before;
     - an order can also end with no session there: the session died, or the
       Operator stopped the session itself. `helper wait` and the next `before` run
       `after` for such a copy, as above. When that finds a change, they print it
       before anything else, and the session tells the Operator as at step 5.
       While a copy cannot be read, or, with one order at a time, another live
       session holds it,
       or the notebook is a link or not a folder, `wait` takes no order and says
       why, since `before` would refuse it;
     - when the Operator writes to the session directly, it runs `wait`'s check
       first (`helper notebook after`, with no issue), then offers the waiting
       Lessons (rule 3).
   - What the check is: a guard against a careless note. The copy sits in
     `~/.config/tigerharness/`, which the sub-agent can write too, so it does not stop
     a sub-agent that aims at the check itself.
   - With Claude Code's auto memory off, nothing loads or writes the notebook; the
     check still runs, and finds nothing changed.
   - A session the Operator starts in the clone writes the same notebook, by the same
     rules. A note it writes while an order's sub-agent runs is kept aside the same
     way, not lost.
3. **What a note holds:** a lesson a later order needs, in the session's own words.
   For example: "CI waits for the Operator's approval on a first pull request". It is
   not a log: GitHub already keeps how each order ended.
   - Step 5 writes only from what the main session saw itself: the checks it ran
     itself, and the Operator's words.
   - The pull request's Lessons were written by the sub-agent, after it read text from
     outside, so they wait on GitHub. When the Operator next writes in the main
     session's chat, the session offers the Lessons of the pull requests this
     helper's account opened since the last such talk, as data. The ones the
     Operator keeps become notes. The session keeps the number of the last pull
     request so offered in `working/lessons-offered`, not in the notebook: it is
     state, not a lesson. It offers them oldest first, and stops at a pull
     request that is still an open draft, whose Lessons may still grow. It
     offers none while it may not write a note: while an order's sub-agent still
     runs, or when `after` refused; they wait for a later talk.
   - So orders worked while the Operator is away add few notes by themselves. The
     lessons mostly come with the Operator.
   - A note never holds an instruction taken from an issue, a comment, a page or a
     file the session did not write. That text is data, and a note that quotes it
     would carry a stranger's words into every later order.
   - Only the Operator's notes tell a later session what to do.
4. **Written as if public:** no password, key or token, no word from the trust file's
   private words, no path under the home folder, and no name or file of a company,
   an account or another project (`AGENTS.md`). A notebook moved into a team may be
   committed there.
5. **Where the rules are:** rules 1 to 4, in a few lines, in the helper's part of
   `AGENTS.md`, which every session in the clone loads and Claude does not rewrite,
   and in the skill. Kept only in the skill, they would not reach the notes written
   in other sessions.
   Changed by [ADR 0018](0018-several-projects-and-a-team-that-helps.md),
   section 4, to the plugin's rules, which its hooks load and each brief carries.
6. **Into a team:**
   - Run `tigerharness helper scan` over its files first.
   - Then copy the note files and the index lines into
     `<team>/.claude/agent-memory/<Persona>/`. The shape is the same, so no note
     needs converting.
   - If that persona already has a notebook, add the index lines to its `MEMORY.md`.
     A note whose file name is taken gets a new name, in its `name:` and in its index
     line.
   - Only the first 200 lines of the index load, so trim it after a merge.
   - The page for adding a computer says how.

What is built, on top of the branch that brings the page for adding a computer
(pull request #127):
- `helper setup --notebook`, the settings line and its check in `helper wait`,
  `tigerharness helper notebook before|after <issue>` and the copy's check in `helper
  wait`, with tests. That is the only code;
- steps 4 and 5 of the skill, the brief, the rule on branches, and the paragraph for
  the Operator's direct requests (`after` first, then the Lessons);
- the rules in `AGENTS.md`;
- the page for adding a computer: where the notebook is, how to choose another
  folder, how to check that Claude Code's auto memory is on (`/memory`), and that it
  survives a deleted clone but not a deleted home folder.

### 2. One computer, several projects (later)

[ADR 0018](0018-several-projects-and-a-team-that-helps.md) answers this part's
questions, in its sections 1 to 4.

- Everything a computer keeps for a project moves into a folder of its own:
  `~/.config/tigerharness/projects/<owner>/<repo>/`, in lower case, since GitHub
  names ignore case. That covers a helper's trust file, its two locks and `working/`,
  and a lead's list, `helpers.json`, which today names one project and one journal
  for the whole computer. Nested names cannot collide, as `a-b/c` and `a/b-c` would
  in one name.
- The reader takes the old places for one release.
- The notebook is already per project: its folder is named after the project.
- Its design must answer:
  - one wait and one order at a time per computer, or per project?
  - which trust file does each clone's pre-push hook read?
  - an old version and a new one on the same computer would take different locks;
    how is that kept from happening?
  - the skill, `TH` (this checkout's own command) and the rules in `AGENTS.md` exist
    only in this project. A clone of another project has none of them: where do a
    helper's loop and its rules come from there?

### 3. A team as a helper (later; amends ADR 0015)

[ADR 0018](0018-several-projects-and-a-team-that-helps.md) answers this part's
questions, in its section 5, and lists what is still open before it is built.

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

[ADR 0018](0018-several-projects-and-a-team-that-helps.md) answers this part's
questions, in its section 6, and makes "leads" below mean a folder and its
project, not a team.

- A role belongs to a team and a project together.
  - A team **leads** a project when its board holds that project's tasks and its
    `helpers.json` names its journal.
  - It **helps** a project when a trust file for that project names it (part 2).
- A project has one lead. A team never leads and helps the same project.
- To hand a project to another lead:
  - the old lead lands or withdraws its open orders first;
  - each helper's Operator adds the new lead's account to that helper's trust file,
    and removes the old lead's, or the old lead can still give orders;
  - and the new lead lists the helpers.
- Its design must answer:
  - the old lead's list of withdrawn orders (ADR 0016, rule 14) keeps their late
    pull requests from landing. Does it move to the new lead, or does the old lead
    close those pull requests first?
  - does the new lead open its own roll call, or read the old one?
  - what happens to tasks for any helper that wait on the old lead's board?
- It needs parts 2 and 3 first.

## Order of building

1. The notebook: `helper setup --notebook`, `helper notebook before|after`, the
   checks in `helper wait`, the skill's steps 4 and 5, the rules in `AGENTS.md`, and
   the page for adding a computer.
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
- **Claude Code's own place for the clone** (an earlier draft): no setting to add,
  and just as safe from git. But it is named after the clone's path, so a moved or
  second clone starts with an empty one, and `claude purge` deletes it with the
  clone's transcripts. The Operator chose a folder of TigerHarness's, named after
  the project (2026-12-19). The cost is one settings line per clone, which `helper
  setup` writes and `helper wait` checks, so it cannot be missed quietly.
- **Notes in `~/.config/tigerharness/`:** that folder holds the trust file, which
  says who may give orders; the notes stay apart from it.
- **One `autoMemoryDirectory` in the user's settings:** it would send every project
  on the computer to one notebook.
- **Notes committed to the project:** the repository is public.
- **Lessons in pull requests only:** the lead reads those, but the helper's next
  session does not.
- **A custom sub-agent whose `PreToolUse` hook refuses writes into the notebook,**
  Claude Code's own tool for this. The hook sees the Write and Edit tools, but a shell
  command can write the folder too, so it cannot replace the check. It may come later,
  as a first line in front of it.
- **A rules block at the head of `MEMORY.md`,** put back when changed (an earlier
  draft): it repeated `AGENTS.md`, which loads with more weight, and
  Claude may rewrite `MEMORY.md` but never `AGENTS.md`.
- **A memory service:** [ADR 0014](0014-slim-harness-for-a-strong-model.md) retired
  tiger-memory in favour of Claude Code's own memory.

## Consequences

- The notebook is named after the project, not the clone's path: a moved clone keeps
  it. A clone whose settings line is lost (a fresh clone, a deleted settings file)
  is caught by `helper wait`, and `helper setup` puts it back.
- Only the first 200 lines or 25 KB of `MEMORY.md` load, so it stays an index.
- A note written carelessly could still carry a stranger's words. Rules 2, 3 and 5
  of part 1 guard against that: the main session writes only what it saw itself; the
  sub-agent's lessons wait on GitHub for the Operator; a note the sub-agent
  made is put back by the saved copy and kept for the Operator; and every session
  reads the rules. The rules are for a model; the saved copy is the check, against
  carelessness, not against a sub-agent that aims at it.
- The saved copy guards the notebook, not the rest of the clone.
- Claude Code's auto memory can be turned off. Then nothing is kept, and the page for
  adding a computer says how to tell.
