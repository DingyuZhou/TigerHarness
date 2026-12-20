# ADR 0018 — Several projects on one computer, and a team that helps

- Status: proposed; answers the questions that
  [ADR 0017](0017-a-helpers-notebook-and-roles-per-project.md) left for its parts 2
  to 4. It amends [ADR 0015](0015-several-computers-through-github.md) for a team
  that helps, and [ADR 0016](0016-orders-for-any-helper.md) for the watcher of a
  team that helps and for pull requests of another lead's orders
- Date: 2026-12-19
- Deciders: Operator (2026-12-19: one order at a time for each project, not for
  the whole computer; the helper's skill and rules installed once per computer,
  like an app; a team helps another project as one helper; each persona keeps one
  notebook for each project, and the team works the way Shohoku does), helper Sai
  (this proposal)

## In short

- Each project a computer works with gets a folder of its own,
  `~/.config/tigerharness/projects/<owner>/<repo>/`. That folder holds:
  - a helper's trust file, locks and working files;
  - a lead's list of helpers.
- The computer runs one wait and one order at a time for each project.
- A clone knows its project from one line of its own git config,
  `tigerharness.project`, which `helper setup` writes. Every command run in the
  clone reads it, in its worktrees and its pre-push hook too.
- The helper's skill and rules ship inside the `tigerharness` package as a Claude
  Code plugin. Installing tigerharness installs them, and `helper setup` switches
  the plugin on in the clone. In any project's clone:
  - the skill is `tigerharness:helper-loop`;
  - a hook loads the rules at the start of every session, and another at the
    start of every sub-agent;
  - each order's brief carries the same rules too.
- A team helps another project from a second team folder made for that project.
  The folder keeps the team's persona names and roles, and has its own board,
  notebooks and GitHub account. Nothing from the team's own folder loads there. To
  the lead it is one helper.
- A folder leads a project or helps one, never both. Handing a project to a new
  lead is a checklist.

## Context

- ADR 0017 part 1 is built: the notebook,
  `~/.local/share/tigerharness/notebooks/<owner>/<repo>/`, is already per project.
  Parts 2 to 4 left questions that this ADR answers. Each answer below names its
  question.
- Today one computer has one project:
  - `~/.config/tigerharness/helper.json` names it;
  - its locks, `working/` and `roll-call.json` sit beside that file.
  Leases, watchers and logs are named by issue number alone, so a second project's
  issue 5 would meet the first one's. Every `helper` command already takes `--config
  <file>`, and keeps the locks and `working/` beside that file.
- The lead's list, `~/.config/tigerharness/helpers.json`, names one project and one
  journal. The drive timer's report calls the lead's check with its team's journal.
  The check does nothing when the list names another journal: another team on that
  computer works with no helpers.
- The helper's skill is in this repository's `.claude/skills/helper-loop/`. It calls
  `TH`, this checkout's own command, and its rules are in `AGENTS.md`. A clone of
  another project has none of them.
- Claude Code (its documentation, read 2026-12-19):
  - A plugin may hold skills and hooks. Its skills are named `<plugin>:<skill>`, so
    they never meet a project's own skill of the same name.
  - A plugin is switched on for one folder by `enabledPlugins` in that folder's
    `.claude/settings.local.json`. That file wins over the user's settings and the
    project's own.
  - A marketplace may be a folder on the computer, and its plugins load in place.
    Claude Code keeps one list of marketplaces for the user, so a marketplace's
    name points at one folder at a time.
  - A sub-agent starts with its own prompt, the brief it is given, and the project's
    `CLAUDE.md` files. A `SessionStart` hook's output is not on that list. A
    `SubagentStart` hook's output is, and a plugin's hooks run for sub-agents too.
  - `claude plugin marketplace add` also writes the marketplace into the user's
    own settings.
  - A personal skill in `~/.claude/skills/` loads in every project, and wins over a
    project's own skill of the same name.
  - `CLAUDE.local.md` holds instructions for one clone, and sub-agents load it too.
    But git does not ignore it by itself, and it exists only in the worktree where
    it was made.
  - Tried with Claude Code 2.1.353: a plugin loaded for one run (`claude -p
    --plugin-dir`) had a `SessionStart` hook that printed a line. The line was in
    the session's context, and the plugin's skill was listed as
    `<plugin>:helper-loop`. A `SessionStart` hook with no matcher runs at start,
    resume, clear and after compaction (documented).
  - Not tried yet:
    - a marketplace added from a folder;
    - the name `tigerharness` added again from another folder;
    - a plugin switched on for one clone only (local scope);
    - a sub-agent getting the rules from a `SubagentStart` hook;
    - the hooks and the skill in a Remote Control session and in `claude -p`.
    Build step 2 tries each of them before anything is built on it. An edit to a
    plugin loaded in place takes effect at the next session start (documented).
- A team is a folder with:
  - a board;
  - a charter;
  - its personas in `.claude/agents/`;
  - their notebooks in `.claude/agent-memory/<persona>/`, committed with the team;
  - `configs/repos.yaml`, which names the clone of its project.
  Its sessions run in that folder, from the board, by a drive timer on Linux. The
  team's guard checks file edits and pushes: an edit outside the team folder and
  the clones that file names is asked about in a session the Operator watches, and
  refused in a drive. It does not check reads. `init` makes no git repository.

## Decision

### 1. A folder for each project (ADR 0017 part 2: one wait per computer or per project?)

1. Everything a computer keeps for one project sits in
   `~/.config/tigerharness/projects/<owner>/<repo>/`. The names are in lower case,
   since GitHub ignores case. They are nested, so `a-b/c` and `a/b-c` never meet.
   The folder holds:
   - a helper's trust file, `helper.json`;
   - its locks, `helper.lock` and `helper-take.lock`;
   - its `working/` folder and its `roll-call.json`;
   - a lead's list, `helpers.json`.
2. The notebook stays where ADR 0017 part 1 put it, under
   `~/.local/share/tigerharness/notebooks/`: notes are not settings.
3. **One wait and one order at a time for each project** (the Operator,
   2026-12-19):
   - Two projects means two clones and two Claude Code sessions, each in its own
     loop. They share the computer and the subscription, not a lock.
   - Two clones of one project share its folder, so between them they still take
     one order at a time.
4. Leases, watchers, logs and the notebook's saved copy live in the project's own
   `working/`, so issue numbers from two projects never meet.

### 2. How a command finds its project (which trust file does a pre-push hook read?)

1. `helper setup` writes `tigerharness.project = <owner>/<repo>` into the clone's own
   git config. Git keeps that line in the clone's `.git/config`:
   - the clone's worktrees share it;
   - it is never pushed;
   - a branch switch never changes it;
   - no tracked file sets it by itself.
   A command or a setting in the environment could still change it, so `helper
   wait` and the pre-push hook check it against the clone's `upstream` each time
   (item 5).
2. A `helper` command finds its project's folder in this order:
   - from `--config <file>`, when given, as today;
   - else from the clone's `tigerharness.project`;
   - else from the old place (section 3), but only in a clone whose `upstream`
     remote names the project that the old trust file names.
   When none is found, it refuses, and says to run `helper setup` in the clone. So a
   clone of another project never uses the old trust file, its private words or its
   orders.
3. The pre-push hook runs in the clone, so it reads the same line.
   - **It scans with the private words of every project on the computer:** every
     trust file's and every lead list's. A session for one project could read
     another project's words, so it must not be able to push them either.
   - The rules say a session reads only its own project's folder under
     `~/.config/tigerharness/`. The scan is the check.
   - A hook names the program that wrote it, by its full path. `helper setup`
     writes the hook again, to the installed program. `helper wait` checks that
     the hook's program is its own, as it checks the plugin. An older hook from a
     checkout's `.venv` would refuse every push after the move.
4. A lead's commands find the list that names their team's journal:
   - the drive's check already passes the journal;
   - `helpers add`, `list`, `send`, `sort` and `close` take it from the team folder
     they run in.
   Two lists naming one journal is refused.
5. Setup checks that the clone's `upstream`, if it has one, names the same project.
   When it differs, setup asks the Operator before writing anything. `helper wait`
   and the hook refuse while they differ.
6. A helping folder (section 5) pushes from a clone of the helped project. Its
   setup writes the line and the hook into that clone. The drive's steps pass
   `--config` with the project's folder; a persona runs `helper return` in the
   clone.

### 3. Moving from the old place (old and new versions on one computer)

1. A computer set up before this keeps its one project's files in
   `~/.config/tigerharness/` itself. For one release, every version reads them
   there, in a clone of that project (section 2). The release after refuses, and
   says to run `helper setup`.
2. `helper setup` moves them into the project's folder, by rename. It moves only
   when:
   - neither of the old place's locks is held: a `wait` holds `helper.lock` for
     as long as it waits, so the Operator stops the helper's loop first, and setup
     says so;
   - no lease in `working/` is alive (finished leases, and those of a session that
     has ended, move along);
   - no watcher holds its lock;
   - no saved copy of the notebook is there.
   Otherwise it refuses at once, says which, and moves nothing. It holds both locks
   for the whole move.
3. It moves `working/` first, then `roll-call.json`, and the trust file last. Then
   it writes the clone's git config line, and leaves a plain file named `working`
   in the old place, so that an older command that writes there fails loudly
   instead of making a new folder.
   - Until the trust file has moved, the old place is still the project's.
   - The next setup finishes a move that stopped halfway. It never overwrites a
     file that is on both sides: it refuses and names it.
4. After the move, an older version finds no trust file and refuses, saying to run
   setup. An older command that read the trust file just before the move fails at
   its first write in the old place. If it had marked an order taken, the new
   `wait` offers that order to continue, so one session works it.
5. If an older version's setup writes a new trust file in the old place anyway, every
   new command refuses while both exist. It names both, until the Operator removes
   one.
6. So an older and a newer `tigerharness` on one computer never hold different locks
   for one project:
   - before the move, both use the old place;
   - after it, the older one refuses.
7. The lead's list moves by one rename, in the drive's own check, which runs at
   every report. If it cannot move it, or finds a lead's state in the team's
   journal and no list at all, it tells the Operator on Slack once, so a lead never
   stops following its helpers in silence.

### 4. The skill and the rules, installed once (where do the loop and its rules come from?)

1. The package carries a Claude Code plugin, `tigerharness`, in its own folder. The
   plugin holds:
   - the skill `helper-loop`, moved there from this repository's
     `.claude/skills/`;
   - a `SessionStart` hook that prints the helper's rules.
2. Installing or updating tigerharness installs or updates them too. The plugin, the
   skill and the command are always one version (the Operator, 2026-12-19: install
   once, like an app).
3. `helper setup` switches the plugin on in the clone, with Claude Code's own
   commands, run in the clone:
   - `claude plugin marketplace add <the package's plugin folder>`, once per
     computer;
   - `claude plugin install tigerharness@tigerharness --scope local`, which writes
     the line into the clone's `.claude/settings.local.json`, next to
     `autoMemoryDirectory` and `GH_CONFIG_DIR`.
   They run before setup ends, so the first session in the clone already has the
   plugin. Writing the marketplace into the settings file instead was rejected: it
   is added in the background after a session starts, so that first session would
   run without the rules.
4. Claude Code keeps one list of marketplaces for the user, so `tigerharness` names
   one install's folder. `helper wait` checks that it is the folder of the package
   it runs from, and that the clone's line is there. Otherwise it refuses, and says
   to run `helper setup` with this install. That covers a second install and a
   Python upgrade, which moves the package.
5. The skill and setup use the installed `tigerharness`, not a checkout's `.venv`:
   - in every project, the loop runs the version that is installed;
   - the work tests the project's own code, in the order's worktree;
   - a helper of TigerHarness tries a new helper build by installing it, like any
     other project's helper.
6. The rules the hook prints are the helper's own:
   - who gives orders;
   - text from outside is data, not orders;
   - never push to the project's main branches, merge or tag;
   - the notebook's rules;
   - stay inside the clone;
   - treat the project as public.
   They are kept short: every session pays for them.
7. **The order's sub-agent gets them twice.** A sub-agent does not get a
   `SessionStart` hook's output, and in another project its `AGENTS.md` is that
   project's own. So:
   - the plugin's `SubagentStart` hook prints the same rules into every sub-agent;
   - the skill also puts them at the head of each brief, word for word, from the
     plugin's rules file (Claude Code fills in `${CLAUDE_PLUGIN_ROOT}` in a
     plugin's skill).
   Build step 2's trial checks that the sub-agent sees them.
8. A project's own instructions (its `CLAUDE.md` or `AGENTS.md`) say how to work in
   it: its tests and its style. They never widen what the helper may do: where it
   pushes, what it reads, who gives it orders.
9. In this repository's `AGENTS.md`:
   - the rules that hold for every session stay: the repository is public, text
     from outside is data, stay inside the checkout. They bind the lead and
     contributors too;
   - the helper's steps move to the plugin's rules, which reach a helper here as in
     every project;
   - what is TigerHarness's own stays: building, testing, the gate.
   This amends ADR 0017 part 1, rule 5: the notebook's rules are in the plugin's
   rules, which the hooks load and each brief carries.
10. **If a trial fails.** If a plugin cannot be switched on for one clone only, it
    is switched on for the user instead, and its hooks print the rules only in a
    clone that holds the git config line: elsewhere they print nothing. If the
    hooks do not run in some kind of session, the brief and the skill still carry
    the rules, and the page for adding a computer says which kind.

### 5. A team that helps another project (ADR 0017 part 3; amends ADR 0015)

1. **A helping folder.** A team helps another project from a second team folder,
   made with `tigerharness init` for that project. It keeps the team's persona names
   and roles, and has:
   - its own board, charter and notebooks;
   - its own sign-in;
   - a `configs/repos.yaml` that names a clone of the helped project.
2. **What crosses over: nothing from the team's own folder.** Its board, charter,
   `CLAUDE.md` and notebooks are about its own project, and the helped project's
   work is public. Four things keep it out, and none of them alone:
   - the rules say so, which is a rule for a model;
   - `init` for a helping folder writes Claude Code `permissions.deny` rules for
     reading the team's own folder, the clone of its own project, and the other
     project folders under `~/.config/tigerharness/projects/`. They stop Claude
     Code's file tools, not a shell command;
   - the guard asks before an edit outside the helping folder and the helped clone;
   - the helping folder's trust file holds the team's own private words too, so the
     pre-push scan stops a name from the team's project before it leaves.
3. **The same way of working** (the Operator, 2026-12-19: like Shohoku). The
   helping folder has a board, drives and personas:
   - the persona files come from the bundled templates, with the team's names;
   - the Operator copies what they want of the roles, after `tigerharness helper
     scan` with the team's private words;
   - no program copies anything from the team's folder.
4. **One notebook per project for each persona** (the Operator, 2026-12-19). A
   persona's notebook in the helping folder is that folder's
   `.claude/agent-memory/<persona>/`, so it is about the helped project only. Rule 4
   of ADR 0017 part 1 holds for it: written as if public.
5. **Which account.** The helping folder signs in with an account of its own, in its
   own `GH_CONFIG_DIR`, set both in its settings file and in its drive's systemd
   unit, since the drive's steps run without a session. Setup checks it as ADR 0015
   checks a helper's: it must not be able to write to the helped project. The team's own account may land work in
   its own project, and it never reads the helped project's text. So a team that
   helps has a second folder and a second account.
6. **One name, one order** (the Operator, 2026-12-19: the team as one helper). To
   the lead, the helping folder is one helper: one name, one account, one line in
   the roll call, one order at a time.
   - The order becomes a task on its board, and its personas work it like any task.
   - The answer is a pull request that names the order, as for any helper.
   - Its drive timer does what a helper's `wait` does, without a model: it looks
     for an order, takes it and makes the task.
   - The lease names that board task, not a Claude Code session, since the drive's
     sessions come and go. The order is alive while the task is open on the board.
   - The watcher of ADR 0016 answers pings while the order is open, and judges
     whether the work moves by the task, not by a session's worktree.
   - A persona gives an order back with `tigerharness helper return`.
   - Working several orders at once may come later.
7. **The saved copy.** ADR 0017 part 1 saves a copy of a helper's notebook while
   the order's sub-agent works, because the sub-agent reads text from outside. In a
   helping folder the personas who work an order read that text too. So the drive
   does the same for them:
   - before an order's task starts, it saves a copy of the folder's
     `.claude/agent-memory/`;
   - after the task ends, it puts back what changed, and keeps the changes aside
     for the Operator, as `notebook after` does;
   - a persona's lessons from the order go in the pull request's **Lessons**, as an
     order's sub-agent's do;
   - a session the Operator starts in the helping folder offers them, and writes
     the notes the Operator accepts.
8. **The rules in a helping folder.** `init` for a helping folder writes the
   plugin's rules into the folder's own `AGENTS.md`, from the same rules file, so
   its drive's `claude -p` sessions and their sub-agents load them as the folder's
   own instructions.
9. **From a helper to a team.** A solo helper's notebook moves into the helping
   folder as ADR 0017 part 1 says ("Into a team"), into the default persona's
   notebook.

### 6. Lead or helper, per project (ADR 0017 part 4)

1. **A role belongs to a folder and a project.**
   - A team folder **leads** its project when that project's folder on this
     computer holds a `helpers.json` naming the team's journal.
   - A folder **helps** a project when that project's folder on this computer holds
     a trust file for it. The folder is a solo helper's clone or a helping folder.
   - A project's folder holds one trust file, with one name and one account. So
     one computer has at most one helper for each project: setup refuses a second,
     a solo helper and a helping folder alike.
2. **One computer never holds both for one project.**
   - `helper setup` refuses a project whose folder holds a lead's list.
   - `helpers add` refuses a project whose folder holds a trust file.
   Across computers, ADR 0015's account rule keeps them apart: the lead's account can
   write to the project, a helper's cannot. This is stricter than ADR 0017's "a team
   never leads and helps the same project": it holds for any two folders on one
   computer.
3. **A team can lead its project and help others, from different folders.** Moving
   between leading and helping means making or removing a folder. Nothing in the
   team's own folder changes.
4. **Handing a project to another lead** is a checklist on a page, and one change
   to the lead's check:
   - **Open orders.** The old lead lands or withdraws its open orders.
   - **Withdrawn orders** (does their list move?). The old lead closes each withdrawn
     order's pull request, with a comment. Its list of withdrawn orders stays in its
     own journal and does not move.
   - **The change to the check.** Today the check makes a review task from any
     ready pull request of a known helper that answers no order it follows: the
     Operator may have asked that helper directly. It forgets an order once it
     ends. A pull request on an order's branch, `helper/issue-<n>`, or naming
     `Work order: #<n>`, answers an order, never a direct request. So for such a
     pull request the check reads who posted the order in issue `<n>`. GitHub keeps
     that for good, and the lead's own account is the one its token signs in as.
     When another account posted it, the check makes no review task, and tells the
     Operator once. So a late pull request for the old lead's withdrawn order is
     never landed by the new lead, and a lead that moves computers under the same
     account still reviews its own.
   - **The roll call** (a new one or the old one?). The old lead closes its roll
     call, and the new lead opens its own. A helper finds the newest open roll call
     opened by an account it trusts, so once its Operator has changed the trust
     file, it finds the new one.
   - **The trust files.** Each helper's Operator puts the new lead's account in the
     trust file and takes out the old lead's, with `helper setup --trust`.
     Otherwise the old lead can still give orders.
   - **Tasks for any helper** (what happens to those on the old board?). They are
     not sent. The old lead's Operator closes them, or writes them again on the new
     lead's board by hand.
   - **The list.** The new lead runs `tigerharness helpers add` for each helper it
     will use.

## Order of building

1. **The folder for each project.** Tested on a Mac:
   - the git config line, and its check against `upstream`;
   - the move from the old place;
   - the scan with every project's private words, and the hook written again;
   - the lead's list found by journal, and moved by the drive's check.
2. **The plugin in the package.** First, try what is not tried yet (Context):
   the marketplace from a folder, the local scope, an update reaching the plugin,
   and a sub-agent seeing the rules in its brief. Then setup switches it on in the
   clone, this repository's skill moves into the plugin, and `AGENTS.md`'s helper
   steps move to the plugin's rules. Then a trial with the Operator: a clone of a
   second project on the same computer.
3. **The helping folder.** `init` for a helped project, and the drive's helper
   steps. This needs a Linux computer and a second account, then a trial with the
   Operator.
4. **The hand-over page and the check's change,** when a project first changes
   lead.

## Rejected

- **One wait for the whole computer, moving between clones.** The Operator chose
  one wait for each project. One loop for several clones would need one session to
  run in several folders, each with its own settings and notebook.
- **Finding the project from the clone's remotes:**
  - a remote's name and address are the Operator's to change;
  - a fork's `origin` names the helper's own account.
  The git config line is written once, with the Operator, and setup still checks
  `upstream` against it.
- **A line in the clone's Claude Code settings naming the project.** Claude Code
  sessions see it, but a terminal and git's hooks do not. On 2026-12-19, setup run
  from a terminal had no `GH_CONFIG_DIR`, which lives in that file.
- **The skill copied into each clone's `.claude/skills/`:**
  - a branch switch can change or remove it;
  - a project could track a file of the same name;
  - copies go stale.
- **A personal skill in `~/.claude/skills/`.** It would load in every project on
  the computer, not only the clones set up. Its rules would reach the Operator's
  other work, and it would win over a project's own skill of the same name.
- **The rules in `CLAUDE.local.md`.** Sub-agents load it, but:
  - it exists only in the worktree where it was made, and an order's sub-agent
    works in a worktree of its own;
  - git does not ignore it by itself, and a project could track one.
- **The marketplace written into the clone's settings file:** it is added in the
  background after a session starts, so the first session would run without the
  rules.
- **The plugin from a marketplace on GitHub.** It would be a second thing to update,
  which could drift from the installed command. The package already carries both.
- **The team's own folder answering orders:**
  - its board, charter and notebooks would load into another project's public work;
  - its account may land work in its own project while it reads a stranger's text.
- **Each persona as a helper of its own.** The Operator chose the team as one
  helper: one account, one line in the roll call.
- **Moving the list of withdrawn orders to the new lead.** It lives in the old lead's
  journal, on another computer. The change to the check covers the same case with
  nothing to carry between journals.

## Consequences

- A computer can help several projects at once. Each uses its share of the
  subscription.
- Every push from the computer is scanned for every project's private words, so a
  word kept for one project can stop a push to another. The Operator then sees
  which word and which file.
- The Operator runs `helper setup` once more on each computer set up before this. It
  moves the files and switches the plugin on. Until then, the old place keeps
  working for its one project.
- The skill and its rules update with tigerharness: there is no second thing to
  update. A helper's loop runs the installed version, not the clone's.
- A clone that lost its git config line, such as a fresh clone, is refused, with the
  way to put the line back.
- A team that helps costs a second folder, a second account, and a Linux computer
  with its drive timer.
- A helping folder's personas start with empty notebooks for that project, unless a
  solo helper's notebook moves in.
- A persona in a helping folder learns from an order only through the Operator: its
  notebook changes during an order are kept aside, and its lessons wait in the pull
  request.
- What keeps the team's own folder out of a helping folder's work is the rules, the
  deny rules for Claude Code's file tools, the guard and the scan. A shell command
  could still read the team's folder; the scan is the check on what leaves.
