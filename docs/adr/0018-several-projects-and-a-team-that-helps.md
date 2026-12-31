# ADR 0018 — Several projects on one computer, and a team that helps

- Status: accepted by the Operator (2026-12-19), with section 5's open list still
  to settle before part 3 is built. It answers the questions that
  [ADR 0017](0017-a-helpers-notebook-and-roles-per-project.md) left for its parts 2
  to 4. It amends:
  - [ADR 0015](0015-several-computers-through-github.md): for a team that helps;
    the trust file's place (rule 1); the private words a push is scanned for
    (rule 5: every project's, section 2); the lead's list naming the one team on
    the lead's computer; one lock for two sessions on one computer (now one per
    project); and "a pull request to `develop`" (now the recorded base branch);
  - [ADR 0016](0016-orders-for-any-helper.md): for pull requests of another lead's
    orders, and with it ADR 0015, for orders the Operator types by hand; and the
    place of the lead's list;
  - ADR 0017 part 1: rule 5 (where the notebook's rules are), and rule 2's one
    saved copy per computer (now one per project); and part 4 (what "leads"
    means), which the Operator accepted with this ADR.
- Date: 2026-12-19
- Deciders: Operator (2026-12-19: one order at a time for each project, not for
  the whole computer; the helper's skill and rules installed once, like an app; a team helps another project as one helper; each persona keeps one
  notebook for each project, and the team works the way Shohoku does; a team's
  helping folder runs as a Linux user of its own; 2026-12-30: several orders at
  once for a project whose Operator sets a number on that computer, section 1,
  item 6), helper Sai (this proposal)

## In short

- Each project a computer works with gets a folder of its own,
  `~/.config/tigerharness/projects/<owner>/<repo>/`. That folder holds:
  - a helper's trust file, locks and working files;
  - a lead's list of helpers.
- Each project gets one wait and one order at a time, unless its Operator sets a
  higher number on that computer: then one of each for each session.
- A clone knows its project from one line of its own git config,
  `tigerharness.project`, which `helper setup` writes. Every command run in the
  clone reads it, in its worktrees and its pre-push hook too.
- The helper's skill and rules ship inside the `tigerharness` package as a Claude
  Code plugin. Installing tigerharness brings them, `helper setup` switches the
  plugin on in the clone, and `helper wait` keeps it up to date. In any project's clone:
  - the skill is `tigerharness:helper-loop`;
  - a hook loads the rules at the start of every session, and another at the
    start of every sub-agent;
  - each order's brief carries the same rules too.
- A team helps another project from a second team folder made for that project.
  The folder has the team's persona names, and its own board, notebooks and GitHub
  account. It runs as a Linux user of its own, so nothing from the team's own
  folder loads there. To the lead it is one helper. Some questions about it are still open; they are settled before it is
  built.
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
  - A marketplace may be a folder on the computer. Two readings of the
    documentation differ: that its plugins load in place, or that they are copied
    into Claude Code's cache and refreshed only when the plugin's version changes.
    This design works under the second, stricter one.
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
    But it exists only in the worktree where it was made.
  - Tried with Claude Code 2.1.353: a plugin loaded for one run (`claude -p
    --plugin-dir`) had a `SessionStart` hook that printed a line. The line was in
    the session's context, and the plugin's skill was listed as
    `<plugin>:helper-loop`. A `SessionStart` hook with no matcher runs at start,
    resume, clear and after compaction (documented).
  - Not tried yet, so build step 2 tries each before anything is built on it.
    Section 4, item 11, says what is done instead if one fails:
    1. a marketplace added from a folder;
    2. the name `tigerharness` added again from another folder;
    3. a plugin switched on for one clone only (local scope);
    4. an update of the package reaching the plugin by the next session;
    5. a sub-agent getting the rules from a `SubagentStart` hook, which gives them
       as `additionalContext` in its JSON output;
    6. the hooks and the skill in a Remote Control session and in `claude -p`;
    7. an uninstall and install of the plugin replacing Claude Code's copy of the
       same version, run from one clone, leaving another clone's line and its
       running session working;
    8. `CLAUDE_PLUGIN_ROOT`, the hook's `source` and the session's id reaching the
       `SessionStart` hook, with that id the same as `CLAUDE_CODE_SESSION_ID`;
    9. `claude plugin` commands run from a session's background command (`wait`).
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
   - its `working/` folder, which also holds the roll call's memory,
     `roll-call.json`;
   - a lead's list, `helpers.json`.
2. The notebook stays where ADR 0017 part 1 put it, under
   `~/.local/share/tigerharness/notebooks/`: notes are not settings.
3. **One wait and one order at a time for each project** (the Operator,
   2026-12-19), until its Operator allows more on that computer (item 6):
   - Two projects means two clones and two Claude Code sessions, each in its own
     loop. They share the computer and the subscription, not a lock.
   - Two clones of one project share its folder, so between them they still take
     one order at a time: `helper.lock` keeps a second wait out, and `take`, under
     the take lock, refuses an order, new or continued, while another lease in
     that project's `working/` holds an order in progress (an order sent by hand
     reaches `take` without a wait). `wait` uses the same test before it offers
     an order, and keeps waiting while it holds. Both apply one rule: a lease of
     the issue being taken or continued is left out of the test, and any other
     lease counts, this session's own included, except that when the order
     continues one whose session has ended, other leases whose session has ended
     are left out too. "Ended" here means the lease's process is gone, as ADR 0016
     judges a lease; for the order being continued, the same session asking
     again counts as ended too. So two such leases never block each other, and
     `wait` offers them one at a time. A lease whose
     session reads as alive for good is ended by the Operator with `helper return`,
     which the held-up wait's message names.
     A lease whose order ended on GitHub, or whose issue was deleted or holds more
     comments than a helper reads (ADR 0015, rule 6), holds the project no longer.
   - The first time a wait is held up that way, it ends, as for an order, with a
     message that names the issue and how that order ends or is given back, and
     notes the issue and its take in `working/`, so the wait started again does
     not repeat it, and a later take in that issue is told afresh.
     A wait runs in the background and is read only when it ends, so a message
     printed while it goes on would reach nobody.
   - Two waits can still each offer an order before either is taken. So `take`'s
     refusal for another order in progress has an exit code of its own, which the
     skill answers by waiting again, not by skipping the issue.
4. **An order in progress** is one test, used here and by the move (section 3): a
   lease holds an order in progress until that order is finished, returned or
   withdrawn, its issue is closed, or its pull request is ready or closed, as ADR
   0016 reads this helper's take. A live session is not enough: a withdrawn order's
   lease stays behind (the skill returns nothing for it), and would otherwise
   block every later `take` of the project. Once the test finds an order ended, it
   marks the lease finished, as `wait` already does for one it continues, so it
   reads GitHub once for each.
   An issue that holds more comments than a helper reads ends its order too: it
   can be neither checked nor returned. A deleted issue ends it here, but not in
   the move, where the project itself may be the one GitHub no longer shows.
5. Leases, watchers, logs and the notebook's saved copy live in the project's own
   `working/`, so issue numbers from two projects never meet.
6. **Several orders at once, each in a session of its own** (the Operator,
   2026-12-30). `tigerharness helper parallel N` sets how many, from a terminal. It
   is in the trust file, which a session cannot write.

   Two ways were compared:

   | | One session, several sub-agents | Several sessions, each with its own wait |
   |---|---|---|
   | Lease, watcher, saved notebook copy | name the session, so all of a session's orders look alike: its next wait would end the watchers and put back the notebook of orders still at work | already tell the orders apart |
   | The loop | must run its sub-agents in the background and wait beside them; the skill does neither, and an order cannot change the skill | the same skill, unchanged, once in each session |
   | A session that ends or hangs | takes every order with it | takes its own |
   | What the main conversation holds | the reports of all orders, mixed | those of one order after another |
   | Cost | one Claude Code | one Claude Code for each, which the Operator opens |

   **Several sessions**, since every guard here asks which session an order belongs
   to. The cost is the last row. What each guard does now:
   - **Lease.** `take` still decides alone, under the take lock: it refuses once as
     many orders as the number are in progress, and always a second one for the
     same session. An order that ends touches its own lease only, and its place is
     free. Where no command can see a session (the sandbox on Linux), its lease now
     counts for longer than six hours as long as its order's watcher runs: a
     computer that slept must not give the order to a session that waits beside. So
     a watcher runs only for a session that is there. No session returns another's
     order, or stops its watcher, while that one works.
   - **A newer order in the same issue.** No session gets it while another one's
     sub-agent still works there on the order it replaced.
   - **Wait.** With a number above one the waits share `helper.lock`, which setup, an
     update, a renewal and the move still want alone. Before a wait ends for an
     order, it notes under the take lock whose session gets it, and for ten minutes
     no other session is offered that one. With one place, a wait beside another
     session's order is refused, as before.
   - **Notebook.** All orders at work share one saved copy, made while none was, and
     each sub-agent reads a folder of its own made from it. What one writes
     there reaches no other. What it writes in the notebook itself, against its
     brief, is put back when any order begins or ends, and by `helper start` before a
     session loads it. The copy goes with the last order, and until then a session
     writes no note. As in ADR 0017, this guards against a careless note: a sub-agent
     can write in all of `working/`.
   - **Watcher.** One for each order, as before. Whoever sees a knock first answers
     for all, under a lock: the one comment names every order in hand and when
     its work moved.
   - **A session that ends in the middle of an order** while another goes on: that
     one answers the lead, so the lead sees an order whose work stands still, not a
     helper that is silent. Another session continues it six hours after its last
     check, or the lead withdraws it as any stuck one. That bars the helper from no
     other job, as its line says how many sessions still wait.
   - **Usage lines.** `check` stops each order on its own, and each session's wait
     offers it its own again, first.
   - **Renewal.** Only with no order in hand, none offered a moment ago, and no other
     session that waits or runs a command: to end a session that belongs to another
     terminal is not this one's to do. One that is open and does nothing is not
     noticed, and its next command is the new program's.

### 2. How a command finds its project (which trust file does a pre-push hook read?)

1. `helper setup` writes `tigerharness.project = <owner>/<repo>` into the clone's own
   git config, and commands read it with `git config --local`, so a global setting
   cannot name a project. Git keeps that line in the clone's `.git/config`:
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
   - **It scans with the private words of every project of this user:** every
     trust file's (those in `forgotten/` too) and every lead list's. A session for one project could read
     another project's words, so it must not be able to push them either.
   - **Not with the projects' names.** The folders under `projects/` and
     `notebooks/` show every project's owner and name to every session of that
     user. A project's own name is not among its private words, since its own pull
     requests carry it, and a scan for names would refuse ordinary words (a project
     named `uv` and every "uv sync"). So the projects one user helps can know each
     other's names; a project whose name must stay private from the others gets a
     user of its own.
   - The rules say a session reads only its own project's folder under
     `~/.config/tigerharness/` (section 4, item 6). The scan is the check.
   - The same words are checked by every command that posts or pushes: the
     pre-push hook, `helper scan`, `return`'s reason, the roll call, and the lead's
     `helpers send`, `sort` and `close`. During the release that still reads the
     old place, its trust file and a lead's list still there count too. A trust
     file that cannot be read makes the scan refuse, not skip it. A hit says whether
     its word is this project's or another project's, and names neither the other
     project nor its file, since a hit's words can end up in a reason or a pull
     request.
   - ADR 0017 part 1 refuses a notebook inside `~/.config/tigerharness/`. With the
     trust file one level deeper, that check is given the whole folder, not the
     trust file's own.
   - A hook names the program that wrote it, by its full path. `helper setup`
     writes the hook again, to the installed program. `helper wait` checks that
     the hook's program is its own, as it checks the plugin. An older hook from a
     checkout's `.venv` would refuse every push after the move.
   - A clone whose hooks live elsewhere (`core.hooksPath`, as some projects set):
     `helper hook` does not write there, and the page for adding a computer tells
     the Operator to add the scan line to that pre-push hook by hand. Setup
     accepts such a clone only when the path is set in the clone's own config (not
     the user's, which every other repository would share), is absolute, is the
     folder git runs the hooks from, and its pre-push hook runs `helper scan
     --pre-push "$@"` with the installed program (git's remote and its
     address, which the scan checks). A
     relative path is refused, since each worktree would read its own copy of the
     hooks.
   - A project's own tooling can change the path in the middle of an order (an
     install step that sets `core.hooksPath`). So `helper check <n>`, which the
     brief runs before every push, refuses when the pre-push hook git would run
     is not the scan, with an exit code of its own. The sub-agent stops and
     reports it, and the main session returns the order with that reason, as for
     any order it gives back. `wait` checks the same. Both read the folder
     git itself runs the hooks from (`git rev-parse --git-path hooks`), in
     every worktree of the clone, since an order pushes from its own. They
     check in a clone whose git config names its project, as setup leaves it,
     and when no `--config` names a trust file by hand; a clone not set up so
     yet keeps the hook it has until its setup runs.
   - The skill names the trust file's place and `working/lessons-offered` by their
     old paths today. A new command, `tigerharness helper where`, prints the
     project's folder, and the skill uses it. That change is part of build step 1,
     since step 1 moves the files.
   - Setup also records that full path in the clone's git config,
     `tigerharness.program`. The skill and the hooks run the program named there,
     since a session's PATH may not hold it, and `wait` checks it is its own.
4. A lead's commands find the list that names their team's journal:
   - the drive's check already passes the journal;
   - `helpers add`, `list`, `send`, `sort` and `close` take it from the team folder
     they run in.
   Two lists naming one journal is refused.
5. The clone must have an `upstream` remote that names the same project; setup
   refuses otherwise, and says how to add it. `helper wait` and the hook refuse
   while the two differ. This catches a mistake, not a session that aims at it: a
   session in the clone can rewrite both lines. What stops that is what stops it
   today: every command refuses to run signed in as an account other than the
   helper's, and only the trust file's accounts give orders.

### 3. Moving from the old place (old and new versions on one computer)

1. A computer set up before this keeps its one project's files in
   `~/.config/tigerharness/` itself. For one release, every version reads them
   there, in a clone of that project (section 2). The release after refuses, and
   says to run `helper setup`.
2. `helper setup` for the old trust file's own project, run in its clone, moves
   them into the project's folder, by rename: only it can write that clone's git
   config line. Any clone of that project will do, a fresh one too. Setup for any
   other project refuses until then: the old place's hook scans only its own
   project's words, so a second project must not start beside it. An Operator who
   no longer helps the old project clones it once to move it. When its repository
   cannot be reached any more (deleted, or private), `helper setup --forget-old`
   moves the old place's helper files, and only those (the trust file, `working/`
   and `roll-call.json`; never the locks, the lead's list or a drive's files),
   into `~/.config/tigerharness/forgotten/`, under the same conditions as the
   move. The scan keeps that trust file's private words, since
   a project that went private still has words to keep. Setup moves only when:
   - neither of the old place's locks is held: a `wait` holds `helper.lock` for
     as long as it waits, so the Operator stops the helper's loop first, and setup
     says so;
   - no lease in `working/` holds an order in progress (section 1's one test)
     whose session is alive or cannot be told. A lease whose session has ended
     moves along, and the new `wait` offers that order to continue;
   - no watcher holds its lock;
   - no saved copy of the notebook is there.
   Otherwise it refuses at once, says which, and moves nothing. It holds both locks
   for the whole move. It names each lease that stops it. A lease whose session
   cannot be told (no process number) reads as alive for good, so once the Operator
   has checked that no session works an order, `helper setup --move-anyway` moves
   its lease along with the rest. Only the Operator runs setup.
3. It moves `working/` first, and at once puts a plain file named `working` in its
   place, so that an older command that writes there fails loudly instead of making
   a new, empty folder. Then it moves `roll-call.json`, and the trust file last.
   Then it writes the clone's git config line.
   - Before it moves anything, it writes a file named `moving` in the project's
     folder, and removes it last. While that file is there, the move stopped
     halfway: every new command refuses, and says to run `helper setup`, which
     finishes it. A folder without it is never read as a half-done move.
   - Setup never overwrites a file that is on both sides: it refuses and names it.
   - The plain `working` file stays in the old place until the release that stops
     reading the old place, which removes it, and a stray `roll-call.json` with
     it.
4. After the move, an older version finds no trust file and refuses, saying to run
   setup. An older command that read the trust file just before the move fails at
   its first write in `working/`; what it did before that (a post on GitHub, a
   `roll-call.json` beside the plain file) stays done. If it had marked an order taken, the new
   `wait` offers that order to continue, so one session works it.
5. If an older version's setup writes a new trust file in the old place anyway, every
   new command refuses while both exist. It names both, until the Operator removes
   one.
6. So an older and a newer `tigerharness` on one computer never work one project
   from two places:
   - before the move, both use the old place;
   - after it, an older command refuses, or fails at its first write in
     `working/` (item 4).
7. The lead's list moves too, only by the drive's own check, which runs at every
   report; the `helpers` commands read the list wherever it is.
   - The check holds the journal's own lock, so two reports never move it at once,
     and `helpers add` takes the same lock to write the list, so a helper added
     during the move is not lost.
   - It never moves the list over an existing file: it links it to the new place,
     then puts in the old place a small file that says where the list went. That
     file is no list an older version can read, so an older check (an install
     rolled back to old code) refuses it, and the refusal goes to the report's log,
     instead of finding no list and stopping in silence. When both names are one
     file, a move that stopped between the two, the next check finishes it.
   - A first list, which a newer `helpers add` writes straight into the project's
     folder, gets the same small file in the old place only when nothing is there.
     While the old place holds another journal's list, not moved yet because that
     team's drive is paused, `helpers add` for a new project refuses until it has
     moved, as setup does for an old trust file (section 3, item 2); it never
     writes over a list.
   - The release notes say that rolling back past this release means moving the
     list back by hand.
   - While two different lists are in the two places, every `helpers` command
     refuses and names both.
   If the check cannot move it, or finds a lead's state in the team's journal and
   no list at all, it tells the Operator on Slack once, so a lead never stops
   following its helpers in silence.

### 4. The skill and the rules, installed once (where do the loop and its rules come from?)

1. The package carries a Claude Code plugin, `tigerharness`, in its own folder. The
   plugin holds:
   - the skill `helper-loop`, moved there from this repository's
     `.claude/skills/`;
   - a `SessionStart` hook that prints the helper's rules, and a `SubagentStart`
     hook that prints them for every sub-agent.
2. Installing or updating tigerharness installs or updates them too (the Operator,
   2026-12-19: install once, like an app). "Installed" means `uv tool install`,
   which builds the package: setup refuses an editable install, such as a
   checkout's `.venv`, since a `git switch` there would change the plugin and the
   command for every project. The plugin's `plugin.json` gets the package's
   version when the package is built, so the version is still written in one
   place. That the plugin and the command are the same build is checked by `wait`
   (item 4), not assumed.
3. `helper setup` switches the plugin on in the clone, with Claude Code's own
   commands, run in the clone:
   - `claude plugin marketplace add <the package's plugin folder>`, once per user;
   - `claude plugin install tigerharness@tigerharness --scope local`, which writes
     the line into the clone's `.claude/settings.local.json`, next to
     `autoMemoryDirectory` and `GH_CONFIG_DIR`.
   They run before setup ends, so the first session in the clone already has the
   plugin. That file holds home-folder paths, and a project other than
   TigerHarness does not ignore it, nor `.worktrees/`, where orders ran before
   Claude Code made their worktrees (`.claude/worktrees/`; ADR 0015, rule 9).
   So setup adds them to the clone's exclude file, with uv's cache in the clone
   (`git rev-parse --git-path info/exclude`, which is never pushed), and
   refuses a clone whose project tracks `.claude/settings.local.json`. A
   project can start tracking it later, and git then overwrites an excluded
   file on a switch without a word: so every helper command, and the pre-push
   hook's scan, checks first and refuses while the commit checked out in the
   clone, or in the worktree the command runs in, tracks it (all but
   `return`, which gives the order back then). This comes in step 1, with the first clone
   of a second project. Writing the marketplace into the settings file instead was rejected: it
   is added in the background after a session starts, so that first session would
   run without the rules.
4. Claude Code keeps one list of marketplaces for the user, so `tigerharness` names
   one install's folder. `helper wait` checks that it is the folder of the package
   it runs from, and that the clone's line is there. It also checks that the
   session runs the plugin of this build:
   - the `SessionStart` hook gets the folder its plugin was loaded from, in
     `CLAUDE_PLUGIN_ROOT` (documented for hooks). When the session starts (the
     hook's `source` is `startup`), it records, under the session's id, a hash of
     the files that a list in the installed package names, leaving out
     `plugin.json` and the list itself. On `resume`, `clear` and `compact` it
     keeps the record it has: a session taken up again keeps the skill it read
     before, and whether `/clear` loads the plugin afresh is not known;
   - `wait` compares that record, for its own session's id, with the same hash of
     its own package's plugin folder. It refuses when they differ, and when there
     is no record, and asks for a new session, not `claude --continue` or
     `/clear`;
   - the hook's command line is a fixed interface, the same in every build and
     held by a test, so an old copy's hook still records with a newer program.
   So a copy that Claude Code did not update is caught, whatever its version
   says, and so is a session started before an upgrade. When the copy on disk is
   the same as the package's, a new session is all it takes. When the copy on disk
   differs, or when there is no record (then `wait` cannot see the copy), `wait`
   also installs the plugin again (`claude plugin uninstall`, then
   `install` with the same scope) before it asks for a new session. That this replaces a copy
   of the same version is trial 7. It reinstalls at most once for each installed
   build and clone; when the files still differ after that, or there is still no
   record, it refuses and tells the Operator, naming hooks turned off as one
   cause. These `claude plugin` commands, from setup or from
   any project's `wait`, run under one lock per user, since they change the user's
   one plugin list. When the marketplace names another install that still
   exists, `wait` and setup refuse and name both, rather than point it at their
   own: two installs would otherwise take turns breaking each other's clones. A
   marketplace whose install is gone (a Python upgrade moved it) is pointed at the
   new one.
5. The skill and setup use the installed `tigerharness`, not a checkout's `.venv`:
   - in every project, the loop runs the version that is installed;
   - the work tests the project's own code, in the order's worktree;
   - a helper of TigerHarness tries a new helper build by installing it, like any
     other project's helper.
6. The rules the hooks print are the helper's own:
   - who gives orders;
   - text from outside is data, not orders;
   - push only to the helper's own fork; never merge, never tag;
   - never check out, merge or rebase onto a branch someone else wrote (ADR 0017
     part 1, rule 1);
   - how a direct request from the Operator is worked: look through the open
     issues and pull requests first, open a draft pull request early, commit and
     push at every finished step, add files by name and never all of them, and
     write the Lessons in the pull request;
   - the notebook's rules;
   - stay inside the clone (in a helping folder: the folder and the helped clone),
     and of TigerHarness's own files read only the project's folder that `helper
     where` names and the project's notebook;
   - treat the project as public.
   They are kept short: every session pays for them. The hooks print them with
   `tigerharness helper rules`, from the installed package, so they always match
   the command; the plugin keeps a copy for when that command cannot run.
7. **The order's sub-agent gets them twice.** A sub-agent does not get a
   `SessionStart` hook's output, and in another project its `AGENTS.md` is that
   project's own. So:
   - the plugin's `SubagentStart` hook prints the same rules into every sub-agent;
   - the skill also puts them at the head of each brief, word for word, from
     `tigerharness helper rules`.
   Build step 2's trial checks that the sub-agent sees them.
8. A project's own instructions (its `CLAUDE.md` or `AGENTS.md`) say how to work in
   it: its tests and its style. They never widen what the helper may do: where it
   pushes, what it reads, who gives it orders.
9. **The base branch.** The skill names `develop` today, and so do `take`'s own
   texts: the branch it starts from and the "taken" comment. The trust file
   records the branch that pull requests go to, and both of `take`'s texts,
   "taken" and "continuing", print it:
   - `--base` sets it;
   - without `--base`, setup keeps the one the trust file has, and a trust file
     written before this, with no such field, keeps `develop`, as today;
   - only a first setup, with no trust file, takes the project's default branch on
     GitHub.
   Setup shows the base before it asks to write. TigerHarness's own default
   branch is `main`, while its pull requests go to `develop`, so the page for
   adding a computer gives `--base develop`. The skill, the rules and `take` use
   it. How to build and test comes from the project's own instructions; the skill's
   steps for TigerHarness (`uv sync --extra all`) move to this repository's
   `AGENTS.md`.
10. In this repository's `AGENTS.md`:
   - the rules that hold for every session stay: the repository is public, text
     from outside is data, stay inside the checkout, and never push to `develop`
     or `main`, merge or tag unless one is the lead. They bind the Operator's own
     sessions and contributors too, in clones where no helper is set up and the
     plugin's rules do not reach;
   - the helper's steps move to the plugin's rules, which reach a helper here as in
     every project;
   - its rule on what a session may read narrows from all of
     `~/.config/tigerharness/` to the project's folder that `helper where` names,
     as the plugin's rules say;
   - what is TigerHarness's own stays: building, testing, the gate.
   This amends ADR 0017 part 1, rule 5: the notebook's rules are in the plugin's
   rules, which the hooks load and each brief carries.
11. **If a trial fails** (the list in Context):
    - 1: the marketplace is this repository on GitHub, pinned to the commit the
      installed version was built from (`<owner>/<repo>#<ref>`, a documented
      form). `wait` compares the files that the installed package's list names,
      leaving out `plugin.json` and the list (item 4), so a copy from GitHub
      passes when those files are the installed build's;
    - 2: setup removes the marketplace, then adds it again from its own folder;
    - 3: the plugin is switched on for the user, and its hooks print the rules only
      in a clone that holds the git config line: elsewhere they print nothing.
      The skill is then listed in every session of the user, the cost that
      Rejected names against a personal skill. How a helping folder's sessions get
      them is on section 5's open list;
    - 4: `wait` installs the plugin again (item 4), and asks for a new session;
    - 5: the brief still carries the rules;
    - 6: the page for adding a computer says which kind of session cannot run the
      loop, and the helper is not run in it;
    - 7: the plugin's version, written at build time, gets a part that changes with
      its files and that Claude Code compares (for example `<version>.<build
      number>`), and `wait` refuses with the way to update when that does not work
      either;
    - 8: the skill gives `wait` its own folder instead, if Claude Code fills in
      `${CLAUDE_PLUGIN_ROOT}` in a plugin's skill (documented), and `wait` hashes
      that; a session started before an upgrade is then caught only at its next
      start;
    - 9: `wait` refuses with the two commands for the Operator to run in a
      terminal, and asks for a new session.

### 5. A team that helps another project (ADR 0017 part 3; amends ADR 0015)

Settled, from the Operator's choices:

1. **A helping folder.** A team helps another project from a second team folder,
   made with `tigerharness init` for that project. It has:
   - the team's persona names; the Operator copies what they want of the roles,
     after `tigerharness helper scan` with the team's private words, and no program
     copies anything from the team's folder;
   - its own board, charter and notebooks, and its own sign-in;
   - a `configs/repos.yaml` that names a clone of the helped project, which gets
     the git config line and the pre-push hook, as a solo helper's clone does.
2. **What crosses over: nothing from the team's own folder.** Its board, charter,
   `CLAUDE.md` and notebooks are about its own project, and the helped project's
   work is public.
   - **A Linux user of its own** (the Operator, 2026-12-19). The helping folder runs
     as its own user, with its own home folder, GitHub sign-in,
     `~/.config/tigerharness/` and drive timers. The team's folder and sign-in
     belong to another user, so the system's file permissions keep them apart, not
     rules alone. Setup checks every place the team keeps: the team folder, each
     clone its `configs/repos.yaml` names, and the team user's `~/.claude/` and
     `~/.config/`. Each must have a parent folder closed to other users, wherever
     it lives. Setup needs `sudo` once: to make the user, and to let its drive
     timers run while nobody is logged in (lingering).
   - The helping folder's trust file holds the team's own private words too, so the
     pre-push scan stops a name from the team's project.
3. **One notebook per project for each persona.** A persona's notebook in the
   helping folder is that folder's `.claude/agent-memory/<persona>/`, so it is about
   the helped project only. Rule 4 of ADR 0017 part 1 holds for it: written as if
   public.
4. **One name, one order.** To the lead, the helping folder is one helper:
   - one name and one account, checked as ADR 0015 checks a helper's: it must not
     be able to write to the helped project;
   - one line in the roll call, and one order at a time;
   - the order becomes a task on its board, and its personas work it like any task;
   - the answer is a pull request that names the order, as for any helper;
   - a persona gives an order back with `tigerharness helper return`, in the
     helped clone.
   Working several orders at once may come later.
5. **The rules.** The plugin is switched on in the helping folder too, so its
   drive's sessions and their sub-agents get the rules from the hooks. Its drives
   run `claude -p`, so this rests on trial 6; if the installed plugin's hooks do
   not run there, the drive passes the plugin's folder with `--plugin-dir`, which
   was tried with `claude -p` (Context).
6. **The saved copy.** A persona who works an order reads text from outside, as an
   order's sub-agent does. So around an order's task, the drive saves a copy and
   puts back what changed, keeping the changes aside for the Operator, as `notebook
   after` does. The copy covers the whole helping folder, since later sessions load
   much of it (`.claude/` with the notebooks, agent files, settings, hooks and
   skills; `AGENTS.md`, `CLAUDE.md`, `charter/`, `configs/`, `knowledge/`,
   `skills/`; the journal's `OPERATING.md`), except the board's tasks, which are on
   the open list below.
   A persona's lessons go in the pull request's **Lessons**. A session the Operator
   starts in the helping folder offers them, and writes the notes the Operator
   accepts.
7. **A helping folder never leads.** `helpers add` refuses a journal whose folder
   helps a project.
8. **From a helper to a team.** A solo helper's notebook moves into the helping
   folder as ADR 0017 part 1 says ("Into a team"), into the default persona's
   notebook.

Open, to settle before build step 3, with the Operator or a trial on Linux:

- **Other tasks on the board.** A persona working an order could change another
  task's brief. Whether the saved copy covers the board, or the board keeps the
  order's task apart, is settled before the build.
- **Which folder a trust file belongs to.** Item 7 above needs to know whether a
  trust file is a solo helper's or a helping folder's; section 6's refusals, built
  in step 1, do not. The trust file
  gets a field for it, added as any new field is: the reader first, released,
  then the writer.
- **Where the watcher runs.** `take` starts it as a process of its own. In a
  helping folder `take` would run in the drive's check, a systemd service that
  ends when the check does, and would end the watcher with it. Either the watcher
  gets a unit of its own, or the check does the watcher's read each time it runs.
- **When an order is alive.** A lease names a Claude Code session, and the watcher
  judges whether the work moves by that session's worktree. A drive's sessions come
  and go, so in a helping folder both would go by the board task.
- **How a helping folder's sessions find the program and get the rules.** A
  helping folder is no git clone, so the git config lines that a solo helper's
  clone holds (`tigerharness.project`, `tigerharness.program`) are not there, and
  section 4's fallback 3 prints nothing there. A marker of the helping user, or
  lines in the folder's own settings, is settled before the build; build step 2
  does not depend on it.
- **The saved copy and other drive slots.** A drive may work other tasks while
  an order's task runs; putting back what changed would also put back their
  edits. They are kept aside, not lost, but the board's lanes and the saved copy
  must be fitted together.
- **Moving a solo helper's notebook in** (item 8) crosses Linux users, so it is a
  step for the Operator.
- **How a helping folder looks for orders and writes the roll call.** `wait`'s
  checks belong to a Claude Code session (the plugin's record by session id, the
  notebook's settings line, the long wait under `helper.lock`), and a drive's
  check has none. Steps 1 and 2 do not depend on this.
- **The helping user's own install.** Its home is its own, and the team's home is
  closed to it, so it has its own `uv tool` install of tigerharness, its own Claude
  Code sign-in and its own `marketplace add`.
- **How the drive's steps reach the project, the program and the account:**
  `--config` with the project's trust file, the installed program by its full
  path, and the helping user's own sign-in. The helped clone's git credential
  helper points at that sign-in.
- **Which user runs the checks that read the team's own files:** that the team's
  user does not lead the helped project, and the permission check of item 2,
  which reads the team's `configs/repos.yaml`. The team's places are closed to
  the helping user, so the checks need the Operator, or the team's user, to run
  them. Section 6's check across users waits on this.
- **The helping user's Slack and Remote Control:** its own notice settings and
  sign-ins, since the team's are in a home closed to it.
- **The trust file's `notebook` field:** a helping folder's notebooks are its
  personas', so it names none.

### 6. Lead or helper, per project (ADR 0017 part 4)

1. **A role belongs to a folder and a project.**
   - A team folder **leads** its project when that project's folder on this
     computer holds a `helpers.json` naming the team's journal.
   - A folder **helps** a project when that project's folder on this computer holds
     a trust file for it. The folder is a solo helper's clone or a helping folder.
   - Each user on a computer has its own `~/.config/tigerharness/`, so the rules
     below hold per user. `init` for a helped project is also to refuse one that
     the team's own user leads; which user runs that check is on section 5's open
     list.
   - A project's folder holds one trust file, with one name and one account. So
     one user has at most one helper for each project: setup refuses a trust
     file with another name or another account, for a solo helper and a helping
     folder alike. Running setup again with the same name and account, to change
     the trusted accounts, is not a second helper; nor is a second clone of the
     project. To replace a project's helper, the Operator runs setup with
     `--replace`, which is refused while an order is in progress (section 1's
     test), keeps `working/`, and forgets the day it last wrote the roll call
     (section 6, item 4), so the new helper is on the roll call the same day.
   - This amends what ADR 0017 part 4 means by "leads": a folder and its project,
     not a team.
2. **One user never holds both for one project.**
   - `helper setup` refuses a project whose folder holds a lead's list, or whose
     lead's list is still in the old place.
   - `helpers add` refuses a project whose folder holds a trust file, or whose
     trust file is still in the old place, and the move of a lead's list refuses
     the same.
   Across computers, ADR 0015's account rule keeps them apart: the lead's account can
   write to the project, a helper's cannot. This is stricter than ADR 0017's "a team
   never leads and helps the same project": it holds for any two folders of one
   user. Across a team's user and its helping user, it waits on section 5's open
   list.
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
     pull request the check reads issue `<n>` on GitHub, which keeps it for good.
     It makes a review task only when the issue's newest order was posted by the
     lead's own account (the one its token signs in as), names that helper, and
     reads as taken by it, as ADR 0016 reads an order's standing, and the take
     number in the branch's name (`helper/issue-<n>-<take>`, none for the first)
     is that order's. A pull request that names `Work order: #<n>` on a branch of
     its own matches only an issue that holds one order. A withdrawn order does not
     read as taken, and a late pull request from an earlier take does not match a
     later one. Otherwise the check makes no review task, and tells the Operator
     once.
   - **What this changes in ADR 0015.** An order the Operator typed by hand, from
     an account other than the lead's, no longer becomes a review task by itself:
     the Operator is told once, and makes the review task by hand.
     So a late pull request for a withdrawn order is never landed, whether the new
     lead has a new account or the old one.
   - **The roll call** (a new one or the old one?). The old lead closes its roll
     call, and the new lead opens its own. A helper finds the newest open roll call
     opened by an account it trusts, so once its Operator has changed the trust
     file, it finds the new one.
   - **The trust files.** Each helper's Operator puts the new lead's account in the
     trust file and takes out the old lead's, with `helper setup --trust`.
     Otherwise the old lead can still give orders. When the trusted accounts
     change, setup forgets the day it last wrote the roll call, so the helper's
     line reaches the new roll call the same day.
   - **Tasks for any helper** (what happens to those on the old board?). They are
     not sent. The old lead's Operator closes them, or writes them again on the new
     lead's board by hand.
   - **The list.** The new lead runs `tigerharness helpers add` for each helper it
     will use.

## Order of building

Each step is a pull request of its own, with its own tests and review. This ADR
fixes the decisions and what must hold; how a refusal is worded, which exit
code it uses and the like are settled in that step's pull request, against
these rules.

1. **The folder for each project.** Tested on a Mac:
   - "installed" (section 4, item 2): the page for adding a computer installs
     tigerharness with `uv tool install`, and setup refuses to run, and so to
     move anything, from an editable install. A setup run from a checkout's
     `.venv` would write that checkout's program into the hook, and a later
     branch from before this step would find no trust file;
   - the git config line, and its check against `upstream`;
   - the move from the old place;
   - the scan with every project's private words, and the hook and the program's
     path written again;
   - the lead's list found by journal, and moved by the drive's check;
   - `tigerharness helper where`, and the skill's two old paths replaced by it;
   - the skill and the brief run the program that `tigerharness.program` names,
     not a checkout's `.venv`, and `wait` checks that the hook's program and
     that line are its own;
   - a `core.hooksPath` clone accepted as section 2 says, and `helper check`'s
     refusal when the hook git would run is not the scan;
   - setup's refusal of a second helper (another name or account) for a project,
     and `--replace`;
   - the skill telling a held-up wait's end, and `take`'s refusal for another
     order in progress, from an order, and answering each by waiting again;
   - section 1's test of an order in progress: `take` refusing a second order,
     `wait` waiting and saying why, and an ended order's lease marked finished;
   - the base branch (section 4, item 9): setup records it, and `take` and its
     texts use it. It comes in step 1, so a project set up in step 1's release
     does not read as an old trust file and keep `develop`;
   - setup adding `.claude/settings.local.json` and `.worktrees/` to the clone's
     exclude file, and setup, every helper command and the pre-push hook's scan
     refusing while the commit checked out in the clone, or in the worktree the
     command runs in, tracks that file (section 4, item 3);
   - the trust file's writer carrying forward keys it does not know, so an older
     version run after a newer one drops nothing;
   - the refusals of section 6, item 2: no helper where a lead's list is, and no
     lead where a trust file is.
2. **The plugin in the package.** First, try the nine things not tried yet
   (Context), and take section 4's item 11 where one fails. Then:
   - setup switches the plugin on in the clone, and updates it;
   - `wait` compares the loaded plugin's files with its own;
   - setup's restart line and the skill ask for a new session, no longer
     `claude --continue`;
   - the skill and the brief take the base branch from `take`'s output
     (section 4, item 9), in place of `develop`;
   - `tigerharness helper rules` prints the rules;
   - this repository's skill moves into the plugin, and `AGENTS.md`'s helper steps
     move to the plugin's rules.
   Then a trial with the Operator: a clone of a second project on the same
   computer.
3. **The helping folder,** once its open questions (section 5) are settled: `init`
   for a helped project, and the drive's helper steps. This needs a Linux computer
   and a second account, then a trial with the Operator.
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
    works in a worktree of its own.
- **The marketplace written into the clone's settings file:** it is added in the
  background after a session starts, so the first session would run without the
  rules.
- **The rules copied into a helping folder's `AGENTS.md`:** a copy goes stale, and
  a team's `AGENTS.md` changes only through registered passages. The plugin is
  switched on there instead.
- **The plugin from a marketplace on GitHub, as the main way.** It would be a
  second thing to update, which could drift from the installed command, and the
  package already carries both. It is the fallback only when a folder cannot be a
  marketplace (section 4, item 11).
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
- Every push from a clone with the helper's hook, and every `helper scan`, checks
  every project's private words, so a word kept for one project can stop a push to
  another. The refusal says whether the word is this project's or another's; the
  Operator, who can read every trust file, finds which. A push from a clone
  without the hook, or a post made with `gh` directly, is not scanned.
- A project whose own tooling sets a relative hooks path (as husky does on
  install) cannot be helped yet: its first order goes back with that reason.
  Running the scan before the project's own hooks may come later.
- The projects that one user helps can see each other's names. A project whose
  name must stay private from the others gets a user of its own.
- The Operator runs `helper setup` once more on each computer set up before this:
  for the move (step 1), and again for the plugin if step 2 comes in a later
  release, since `wait` checks the plugin's line but does not write it. Until then, for one release, the old
  place keeps working for its one project.
- The skill and its rules update with tigerharness: there is no second thing to
  update by hand. After an upgrade, each running loop's `wait` stops once, asking
  for a new session, and first installs the plugin again when Claude Code's copy
  on disk is old. A helper's loop runs the installed
  version, not the clone's.
- A clone that lost its git config line, such as a fresh clone, is refused, with the
  way to put the line back.
- A team that helps costs a second folder, a second account, and a Linux computer
  with its drive timer.
- A helping folder's personas start with empty notebooks for that project, unless a
  solo helper's notebook moves in.
- A persona in a helping folder learns from an order only through the Operator: its
  notebook changes during an order are kept aside, and its lessons wait in the pull
  request.
