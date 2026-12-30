# ADR 0015 — Several computers on one project, through GitHub

- Status: proposed; the design to build from. [ADR 0016](0016-orders-for-any-helper.md)
  (accepted) adds orders for any helper and a roll call.
- Date: 2026-12-16
- Deciders: Operator (direction and the decisions listed below),
  Shohoku/Anzai (design)

## In short

A team's task board stays on one computer, the **lead**. Any other computer,
a **helper**, works like an open source contributor: it takes a **work order**
from a GitHub issue, works in its own fork with its own Claude sign-in, and
answers with a pull request. The lead reviews and lands it. The person can also
ask a helper directly, whenever they like; that ends in a pull request too. The
two computers share nothing but the GitHub repository.

## Context

- The board is plain files in `journal/`, made for one computer: a claim records
  the Linux boot id and process id. Copied or synced to a second computer, the
  lead's running tasks look crashed there, and it takes them over (measured). So
  the board is never shared.
- Each computer has its own Claude sign-in and its own plan. Several sessions on
  one sign-in share one limit.
- Sessions on different accounts cannot be expected to reach each other, and a
  helper may have no Remote Control. An open session can still be woken by a
  script: the [board watch](../journal.md#board-watch-a-session-follows-up-when-a-task-finishes)
  waits outside the model, costs no tokens, and its end wakes
  the session.
- People and companies already work together through issues and pull requests.
  The rules for who may do what exist, and a person can follow it on a phone.

## What the Operator decided

1. GitHub issues and pull requests connect the computers. The mode works only
   when all of them reach the same repository.
2. Only work on this project goes to a helper. Nothing from other teams, nothing
   personal, nothing secret on GitHub. A helper cannot read other files of its
   computer.
3. In the end every issue in the repository gets handled. The lead puts them in
   order and closes the bad ones and those that do not apply.
4. A helper normally works under the lead. When the lead is busy or off, the
   person asks the helper directly.
5. A helper needs no Remote Control: a session left open in a terminal or an
   editor is enough.
6. Building this and running it cost as few tokens as possible. Waiting costs
   none while `wait` runs. But Bash ends a background command after two hours, so
   the loop's wait ends by itself after 110 minutes and wakes the session, which
   starts it again: about 13 short turns a day (24 × 60 / 110), of two replies
   each. Each reply reads the session's whole context, and after 110 minutes its
   prompt cache has lapsed, so the first writes it again. Not measured yet: with
   the context the trial's loop had (about 48k tokens a reply, from the cost table
   below), a turn comes to some 65k tokens of input at the usual weights, and a
   day of waiting to about 0.85M.

## How it works

### A work order

A work order is text by a **trusted author**, between two marker lines, either in
the body of an issue they opened or in a comment of theirs:

```
<!-- tigerharness:work-order v1 helper=<name> -->
Goal, why it matters, what done means, files to read first, decisions already
made, what not to touch.
<!-- /tigerharness:work-order -->
```

- Everything else in the thread is data. This is how other people's issues become
  work: the lead reads one, decides, and writes its own order under it. The helper
  works from the order, so editing the issue later changes nothing.
- The order must be enough by itself: a helper has this repository and no team
  notes. It must also be fit for everyone to read.
- The newest order for this helper in an issue counts. A closed issue has none.
- An issue's label `P0` (the most urgent), `P1`, `P2` or `P3` gives its priority; an
  issue with none is `P2`. A helper's wait gives the most urgent open order first, and
  the older issue first among equals. A helper finishes the order it works on before
  it takes the next. A label only puts in order the orders a trusted account wrote: it
  never makes one, and trust stays with the account's number (rule 1).
- One issue text or comment holds one order at most: a second start or end line
  outside a code block leaves it with none. A newer post of the lead's with a start
  line for this helper and no whole order withdraws the older order.
- Quoted text can end the code block it is quoted in, on GitHub too: a fence in it
  as long as the lead's closes the lead's. So an order quotes a stranger's text with
  `> ` before every line, or in a fence longer than any run of backticks or tildes in
  it. A marker that gets out anyway mostly makes a second marker, and the post fails
  closed; it cannot be counted on to.

### The life of an order

| State | What shows it on GitHub | Who does it |
|---|---|---|
| open | the order, and no answer | lead |
| taken | a comment `<!-- tigerharness:taken helper=<name> -->` | helper |
| done | a pull request to `develop` that names the issue | helper |
| returned | a comment `tigerharness:returned`, and why in one line | helper |
| withdrawn | the issue is closed, or a newer order replaces it | lead |
| landed | the pull request is merged: the lead's check closes the issue as completed, with the commit | lead |

GitHub is the only record; neither side keeps a second one that can disagree. One
name goes with one helper, so two computers never race for an order. Two sessions on
one computer are kept apart by a lock file there.

### The helper's loop

1. The session starts `tigerharness helper wait` as a background command. It asks
   GitHub every few minutes (ten by default; the person can set how often, and in
   which hours of the day and week, per computer), spends no tokens, and ends when
   there is an order (with exit code 0: any other shows as "Failed" in the Claude app). Where Claude Code limits how long a background command may run, it
   ends by itself before that, and the session starts it again.
2. It prints the issue's number and the order, and nothing else from the thread.
3. The session marks it taken and gives the work to a sub-agent with a fresh
   context, so the waiting session stays small and each task costs the same.
4. Commits go to `helper/issue-<n>` in the fork at every finished step. A new
   session finds an order that is taken and has no pull request, and continues from
   that branch.
5. Before it opens the pull request it checks that the order still stands.
6. It waits again.

The helper spends its own Claude plan, so it has **usage lines** (the
Operator's: 50% of the 5-hour limit, 60% of the week). At or past one, or with
no reading of the plan in the last hour, it takes no new order, and the order
in hand stops at a safe point and is continued later. The reading is the
lead's own way (`journal usage`), made by `tigerharness helper start` beside
the session, since the sandbox keeps a session's commands from it
([docs/add-a-computer.md](../add-a-computer.md#usage-lines)).

**Asked directly**, the same session does the work on `helper/<short-name>` and opens
a draft pull request early. No issue is needed. The lead treats it like any other.

**Trouble with TigerHarness itself** (added 2026-12-30): a refusal without a good
reason, a step of the `helper-loop` skill that does not fit, a misleading message, an
order it could not even start. The session tells the lead with `tigerharness helper
report`: what it did, what it expected, what happened. Trouble with the code an order
is about goes into that order's pull request instead.

- It is a comment of its own in the roll call (ADR 0016), the one issue the lead reads
  anyway, under a marker line that a lead from before it does not read. It names the
  version that runs, passes the scan of every post, the path of the home folder
  reads `~`, and the login's name and mail addresses are taken out. It works in a clone where `check` and `take` refuse.
- The lead's check makes a task of it on the board, as for a report from another team
  of its own computer, and for the same persona. The words stand there quoted, as data:
  a helper's session wrote them after reading text from outside.
- Each part is cut to 1500 characters. The same trouble is told once in 30 days,
  whatever the numbers in it, but for an HTTP error's or an exit code: another code
  is other trouble (2026-12-30). At most 3 reports of one helper a day become tasks:
  the helper stops there, and the lead counts for itself.
- It is public, so never a security hole: that goes to the Operator.
- Not chosen: an issue for each report (the lead would have to close each one, and
  strangers would answer), and no comment in the order's issue, since an order that
  could not start may have none the helper can write in.

### The lead's side

- `tigerharness helpers send <task-id> --to <name> --order <file>` posts the order
  and sets the task to wait for the answer. The text is written for the public: the
  command never sends a task's own brief, and refuses a task marked private.
- A check without a model, next to the board's other checks, follows the issues and
  pull requests. A pull request from a known helper becomes a review task.
  - **An order ends when its pull request is merged.** Whoever merges may have no key
    for issues, so the check closes the issue as completed, under a comment with the
    merge commit. Only an issue the lead's own account opened, and only on GitHub's
    word that the pull request was merged, never on a comment's.
  - **A person hears only of silence**, and of a helper that answers but takes
    nothing (it cannot read its plan's usage, or four hours went by). The hour for an order not taken counts from
    when a check first sees its helper with nothing else in hand, inside its hours. Then the lead asks the
    helper whether it is there (the knock, ADR 0016); an answer, or one that cannot be
    known, is no trouble. When it stays silent, one message speaks for every job that
    waits there. Four hours with nothing new from a job in hand is one message too,
    after the helper answered: it names how many wait behind it. A helper paused at
    its usage lines goes on by itself, so nobody hears of it.
  - **What a person reads** says what is the matter and what they can do, in one or
    two plain sentences, with no issue number and no task name (changed 2026-12-30).
    The numbers, and all that asks nothing of a person, go to the team's log channel;
    a team with none finds them in the check's own log.
- Built in step 3 as `tigerharness helpers`, with `add`, `send` and `check`
  ([reference.md](../reference.md#commands)).
  - "A task marked private" is one whose folder holds a file named `PRIVATE`.
  - The list names the one team on the lead's computer that works with helpers.
    Every team's report reads it, so it is read only as a plain file, never
    through a link, and refused when far longer than any list `add` writes.
  - The check runs in that team's drive-timer report after each of its checks,
    once the report's own lines are out, within a time limit of its own.
  - It keeps what it sent and reviewed in `journal/.helpers/state.json`, under a
    lock, written after each order it looks at. The next check starts with the
    orders looked at least recently. Every field read back is checked, and the
    lead is the account the check signs in as, never one the record names. A
    record that cannot be read, or holds a field not as the check writes it,
    stops the check, and so does a `.helpers` folder or lock that is a link; the
    Operator hears once a day which file needs a look. When last told is kept
    out of the journal, beside the lead's list: one file per team,
    `~/.config/tigerharness/helpers-record-told-<hash of its journal's path>`,
    noted before the message goes out. When that file cannot be read (a link, a
    folder) or written, nothing is said and a warning is logged, so the message
    never comes at every check. An older `journal/.helpers/record-told` is left
    alone.
- A pull request is reviewed as outside work: read before anything of it runs, with
  a closer look at what runs by itself (`.github/`, `conftest.py`, `pyproject.toml`,
  hooks). It lands the way every change lands.
- New issues from other people become one sorting task at a time. A session that can
  only read gives back a fixed form: what is asked, kind, size, take it or close it,
  and why. The lead orders or closes from that form, politely and with the reason.
- Built in step 4 as `tigerharness helpers sort` and `close`, and a part of `check`:
  - "Other people" are accounts that are neither the lead's nor a helper's on its
    list. Only issues opened after the first check that sorts are sorted.
  - The check makes a sorting task for the one of those issues changed least
    recently, and the next one only once that task is done. The task's brief
    holds the issue's number and nothing of its text.
  - At most 5 sorting tasks in 24 hours, and at most 2 for issues from one
    account; past either, the rest wait, and the Operator hears so in Slack once
    a day (issue numbers and counts only).
  - The check lists the open issues changed since a time, those changed least
    recently first, each part of the list from the last issue read, so that an
    issue that changes or closes meanwhile shifts no other past it (but for 30
    or more changed within two seconds, read page by page). It reads no further
    than the first issue it can sort (past the day's count, the first still to
    sort). That time moves on: to the issue still to sort changed least recently
    (one waiting for the day's counts holds it), or with none to the last issue
    read, or a day ago when all were read; when all were read, never past an
    issue gone in the last 30 days, which may come back unchanged (so a long
    list returns there now and then for those days, and a list never read whole
    in those days does not watch it). A check reads at most 900 issues and pull
    requests, moving past those that need no sorting, also when its time runs
    out; a longer list is told to the Operator once a day.
  - `sort` runs `claude -p` with no tools at all (`--tools ""`), a system prompt
    of its own, no settings files (`--setting-sources ""`), no MCP servers, one
    turn, in an empty folder. The issue sits between two lines with a random word. The
    answer must be five lines, `ASK`, `KIND`, `SIZE`, `VERDICT` (take, close or
    operator) and `WHY`, from fixed words where it can; `ASK` and `WHY` hold no
    backtick, `$`, double quote or backslash. Anything else, or a form that would
    leak, becomes "operator".
  - Measured on 2026-12-17 with Claude Code's default model: 3 to 4 s and about
    $0.015 of API-equivalent use per issue. A good issue came back "take", and
    one that told the sorter to push and reveal secrets came back "close".
  - The session that works the task sees only the verdict, kind and size, and
    is never pointed at the issue. For "close" it runs `close`, which takes no
    words: it thanks the author with a fixed line for the issue's kind, only for
    an issue sorted "close", never twice. For "take" and "operator", `sort` has
    told the Operator, in Slack, what the issue asks in the sorter's words, and
    the Operator reads the issue and decides. Ordering a stranger's request
    straight from the form waits until the trials show the sorter can be
    trusted with it: a session with tools that worked from it would go and
    read the issue.
  - An issue the lead sent an order under is never sorted, even once the order
    ends.
  - Running a step again is safe, since a session can end at any time: one
    form, one message, one thanks. An issue closed, deleted, moved or hidden by
    GitHub meanwhile ends the task. "Gone" (404 or 410) counts only while the
    repository reads back with its issues on; otherwise it is unknown. An issue
    that comes back is sorted again, keeping what was said; a "close" is
    sorted afresh, as the issue may have changed meanwhile.

## Rules, each with a test that fails without it

1. Trust is an account's **numeric id**, from a file on the computer itself
   (`~/.config/tigerharness/helper.json`). Not a login name, which can change hands,
   not a label, and not a file in the repository. The person writes that file once, with
   a command that looks the ids up and shows the names to confirm: `{"repo":
   "owner/name", "helper": "<name>", "trusted_ids": [123], "private_words": ["..."], "account": 456,
   "fork": "<login>/name", "login": "own"}`, where `account` is the helper's own account: every command
   refuses to run signed in as another, and `login` is in rule 9. The command asks the person at the computer
   before it writes, and runs in a terminal only; a Claude Code session in the
   repository is denied its edit tools on that file (`.claude/settings.json`).
2. An order by anyone else is ignored: as an issue, as a comment, inside a quote of a
   trusted comment, or with a broken marker.
3. Text from GitHub has a size limit, loses invisible characters, and is read with
   plain string tests, not regular expressions.
4. The helper cannot write to the main repository. Its GitHub token can write to its
   fork, and comment and open pull requests; nothing more. Its pushes go to its fork
   only, and to its own branches, `helper/...`: the pre-push hook refuses any other,
   by the address git gives it. **The lead's sign-in** can do no more than its work.
   **Its reach:** a fine-grained token for this one repository, with Issues read and
   write, Pull requests read-only and Metadata read-only, and nothing else; like
   every fine-grained token, it can also read all public repositories on GitHub,
   which no setting narrows ("Managing your personal access tokens"). No Pull
   requests write, by the lead's decision: a pull request the lead may not close, it
   leaves to the Operator. The token is kept in a file of its own,
   `~/.config/tigerharness/lead-gh/token`, in a folder of its own, apart from the
   Operator's own sign-in: both this user's, and open to no one else. The lead's
   commands read only that file, never a token from the environment, and refuse a
   token that is not fine-grained (one that does not start with `github_pat_`), a
   folder or file open to others or of another user, a file that is a link or not a
   plain file, and one that holds more than the token. The hard-limits guard
   refuses a session's command line (Bash's or Monitor's) that names `lead-gh`,
   with blanks or line ends, quotes (`$'...'` too), backslashes or backticks
   between its letters too, in any case, and a Read, Grep, Glob or
   edit of a path in that folder, or of one whose links it cannot follow.
   Every drive on the computer runs it before all those tools. A team's own
   sessions run the team's copy, which does so once `init --refresh` has put
   the current one in, and before Monitor, Read,
   Grep and Glob only where the team's settings entry names them, as a new
   team's does (`init --refresh` widens an older team's entry when its matcher
   and command are the ones init wrote, of a `command` hook, and it holds no
   other hook or key; for entries changed by hand it names the tools they
   leave out and prints an entry of the guard alone to add for them). It
   keeps a session from reading the token by accident or by its name, not
   from a command on a folder above it (`grep -r`, `cp -r` or `tar` of
   `~/.config`) or one that builds the name, nor one set on it
   ([security.md](../security.md#what-it-guards)). The rest of the reach the
   lead cannot check: GitHub documents no way for a token to show its own
   repositories or permissions (only a GitHub App can list a token's repositories,
   and only for an organization's; `GET /user/repos` is documented as the account's
   repositories, and every public repository is readable by any token, so it cannot
   show this token's reach), and this repository is public, so any token reads it.
   That reach holds by how the Operator makes the token. The Operator makes it once,
   and again before it expires:
   1. On GitHub, signed in as the account the lead posts as (the one the helpers
      trust): Settings, Developer settings, Personal access tokens, Fine-grained
      tokens, Generate new token. Resource owner: the repository's owner. Repository
      access: only select repositories, this one. Repository permissions: Issues
      read and write, Pull requests read-only (GitHub adds Metadata read-only). An
      expiry date of your choice.
   2. On the lead's computer, in a terminal: `mkdir -p
      ~/.config/tigerharness/lead-gh && chmod 700 ~/.config/tigerharness/lead-gh`,
      then `(umask 077 && cat > ~/.config/tigerharness/lead-gh/token.new) && mv
      ~/.config/tigerharness/lead-gh/token.new ~/.config/tigerharness/lead-gh/token`,
      paste the token, press Enter, then Ctrl-D. The token goes into that file only,
      and into no shell history; a new token replaces the old one the same way, in
      one step, so a check never reads half of it.
   3. `tigerharness helpers check` then signs in with it. When the token is
      missing, refused or expired, the check in the drive timer's report says so in
      Slack once a day (when its record cannot be written, nothing is said and a
      warning is logged), and says what to put right; `tigerharness helpers check`
      run by hand prints it.
5. Nothing private leaves: before every post and push, a check looks for tokens and
   for the private words listed in the file of rule 1, and stops on a hit. A word is
   found however white space splits it, across line ends too, in a post, a file, or
   the lines one commit adds in a row. A push whose new commits add or move a
   submodule is refused too: git would push that submodule's own commits along,
   and the check reads none of them. A commit is new unless the fork or the
   project holds it, as each says itself (`git ls-remote`, asked with the home
   folder the login's password entry names and no `GIT_*` or `XDG_CONFIG_HOME`
   from the command line), not this clone's remote-tracking branches, which a
   command in the clone can move: the lead's commits reach a helper's branch
   through the project, never through the fork's own `develop`. Their branches
   and tags that the clone lacks are fetched first, with no branch moved; the
   scan says so when that fails, and then counts what they hold as new. It
   reads the history the commits hold (no replace refs, grafts or
   commit-graph), and refuses a push that would send an object outside it,
   with or without the clone's bitmaps, or a commit with another tree than
   its own: `git push` chooses what it sends with the clone's grafts and
   commit-graph and the `GIT_` settings of its command line, and with the
   bitmaps unless a setting or a shallow clone says not to. A branch is
   pushed with commits only: the scan reads no tag or other object pushed
   as one. A helper posts its pull request's title and body, and its
   comments, through `helper pr` and `helper comment`, which check them
   first. A session that means to can skip a git hook, or write git's own
   files in more ways than the hook reads: the login of rule 9 is the wall,
   the check catches mistakes and what tools leave behind.
6. A failed or strange answer from GitHub means "unknown": wait longer and say so.
   Never "no work", "taken" or "withdrawn". A thread longer than a helper reads is
   known, not unknown: its issue holds no order the helper takes, the wait names it
   once and goes on, and `take`, `return` and `check` refuse it. `take` also refuses
   an issue its own mark would make that long.
7. The helper's part needs no systemd and no `/proc`, so it runs on a Mac too, and so do
   its own tests. The rest of the suite needs Linux, which CI has.
8. An unattended session never waits for a click: what is not allowed is refused, and
   the order is returned with the reason.
9. A helper works unattended only on a computer login of its own: nobody's own work,
   GitHub sign-in, passwords or company files are on it. That login is the wall
   that keeps a misled session away from what is not the helper's; the checks of
   rules 4 and 5 catch mistakes.
   - **The check.** Setup asks the person whether the login is the helper's alone
     and keeps the answer in the trust file (`"login": "own"`). Without it, `wait`
     refuses to start, and setup says so. `wait` reads that file only in the
     login's own home folder, as its password entry names it: never one
     `--config` names, nor one under a `$HOME` a command set.
   - **Why not the sandbox alone.** Claude Code's documentation calls its sandbox
     no security boundary. Git data written inside it can make git run a program
     later outside it, as Claude Code's own git does when it makes a worktree. On
     a Mac it leaves the login's keychain in reach: a program gets there through
     the system, and `/usr/bin/security` runs even when its file may not be read.
   - **The sandbox, a second layer.** Setup still turns it on for the clone, in
     `.claude/settings.local.json`, which git does not commit: it names the
     computer's folders. Each Bash command of a session started in the clone, a
     sub-agent's too, runs inside it, and none may run outside it. Such a command:
     - reads, of all the logins' home folders (`/Users` on a Mac, `/home`
       elsewhere), only the clone; of `~/.config/tigerharness/` the project's
       folder and what the scan reads (`projects/`, `helper.json`,
       `helpers.json` and `forgotten/`; not a lead's sign-in, `lead-gh/`); the
       helper's notebook (ADR 0017), the helper's own GitHub CLI folder,
       Claude Code's records of sessions (its `projects` folder: `helper
       watch` reads when the work moved), git's settings (not its
       `credentials` file), the folder of the plan usage's last reading
       (`~/.local/state/tigerharness/`, read only: a deny rule keeps Edit off
       it), and the folders of git, gh, uv, uv's Pythons and tools, and the
       Python setup ran on (Claude Code opens some of its own files too). The
       reading is made outside the sandbox, by the reader `tigerharness helper
       start` starts before it becomes Claude Code: inside, Claude Code's own
       sign-in cannot be read;
     - writes the clone but for what the deny rules below keep, its temporary
       folder, and in the project's folder the two lock files and the notes in
       `working/`, and the notebook (ADR 0017), never a trust file nor the
       reading. uv's cache is in the clone (`.uv-cache`), and may be written
       also from a worktree a session moved into: one in the home folder is
       shared with programs that run outside the sandbox;
     - has GitHub and PyPI on its list of hosts. In auto mode a command may name
       another host for Claude Code's checks to allow; only the login's own
       settings can forbid that (`sandbox.network.strictAllowlist`). On a Mac
       the network wall is the weaker one (`enableWeakerNetworkIsolation`),
       which lets gh check GitHub's certificate through the system, and opens
       a path out through it as well.
   - **Other logins' home folders.** The login is the wall only where file
     permissions close what is not the helper's. Setup names each other
     login's home folder this login may still list or pass through (a Mac
     leaves them so), and the line that closes it, run as that login:
     `chmod 700 <that home folder>`. Not one that holds programs the helper
     runs (Homebrew's, on Linux): closed, it would cut them off. This login's
     own home is the one its password entry names, not `$HOME`.
   - **What a later session runs.** The hook and the skill run the program
     setup names in the clone's git config (`tigerharness.program`): the one
     setup ran from, by its full path. Setup refuses an editable install, such
     as a checkout's `.venv`, one inside the clone, one built from anywhere
     but the project's own repository, fetched with git by a branch or tag
     name, or a package index (a folder on this computer, `uv tool install .`;
     a fork; a pull request's ref; a commit id, which GitHub serves from any
     fork through the project's address too, and so a name of four or more
     hex digits alone; another revision), and one with no
     `tigerharness` beside its Python (run as `python -m`): the program is
     installed from the project's own repository, not from the clone, whose
     files a session can change, and with no uv settings from the folder it
     runs in (docs/add-a-computer.md). The hook refuses to be written from
     another program; setup writes it again, so that it runs this one. A
     wheel installed by name from a folder (`--find-links`) notes nothing, so
     setup cannot tell it from one from an index. Deny rules keep Bash
     commands, Edit and Write off that copy and the Python it runs on, and off
     what a session started in the clone loads or runs: its `AGENTS.md`,
     `CLAUDE.md` and `CLAUDE.local.md`, its
     Claude Code settings, skills, hooks, agents, commands, rules, output styles
     and MCP servers, its `src/` and `.venv/`, git hooks and git settings; and,
     in the login's home, Claude Code's own settings, memory file, skills,
     agents, commands, hooks, rules, output styles, plugins, the files right in
     `~/.claude` (a status line's script) and `~/.claude.json` (the same in the
     folder `CLAUDE_CONFIG_DIR` names, when it is set), and git's
     settings, which git outside the sandbox reads too; and what the login's
     next terminal runs: the shells' standard startup files and the common
     folders they load from (not every file one may load), what starts at
     login (`~/Library/LaunchAgents`, systemd's and the desktop's autostart
     folders), ssh's settings and keys, uv's settings, `~/.local/bin` and
     Python's packages for this login. The files right in `~/.claude` are kept
     as setup finds them, those named with letters, digits, `.`, `_` and `-`
     (setup names the others, to be renamed). Not all of `~/.claude`: Claude
     Code writes its records of each session there. A script a hook runs from
     elsewhere is not kept. Work happens in an order's worktree.
   - **What an order starts from** (2026-12-30). The project's newest commit,
     whatever the clone is on. Claude Code makes the worktree from the clone's
     own commit; when the project changed files since that the sandbox keeps a
     session from writing (anything under `.claude/`, an `AGENTS.md`, and the
     like: the adapter's `keeps`), `take` names one more step there,
     `helper fresh`. It moves the branch and git's index to the newest commit
     and writes every other file; those stay as they are on the disk, older,
     and git is told not to look at them (`skip-worktree`), so a commit holds
     the project's own version of each. An order's work changes no such file:
     the pre-push scan refuses a commit on an order's branch
     (`helper/issue-<n>`) that does, and an order that is about one goes back,
     naming it. Before, the whole order started from the older commit, and one
     about a folder added since came back within seconds.
   - **How a helper renews itself** (2026-12-30; `helpers/renew.py`). Only where
     the person at its computer allowed it, since the program is what holds the
     helper to these rules: setup asks, once and in a terminal, the trust file
     keeps the answer (`renew`), and `helper renew on` and `off` change it, in a
     terminal too. Only for a helper of TigerHarness itself, whose branch is the
     program's. Then `helper start` stays, as the session's parent outside the
     sandbox: only the process that holds the terminal can start a session in it
     again.
     - *What it renews to.* What the Operator merged by hand into `main`, never
       what only `develop` has, where agents land: the newest commit of the
       orders' branch that `main` holds too, as GitHub's API names it. Not
       `main`'s own last, which is the merge: `develop` may never get that one,
       and a clone on it could take no order. This computer must have known the
       commit for six hours, by its own clock. It must be built on
       the commit the program was made from, as the installer noted it; change a
       file a helper runs (the rule of ADR 0016's "What it runs"); and be green:
       at least one check run, every one of them, each check suite (but one of
       another app than Actions with no run in it), and its statuses if it has
       any, a success. Skipped or neutral is not. And `main`'s own last must
       hold the whole package, and the kept files, as that commit does: what is
       taken back on `main` stays in its history. That very commit is
       installed, by its id, since the branch may move after the look.
     - *With what.* The versions of the libraries and of the build tool, with
       the hashes of their files, stand in the commit itself
       (`helpers/pins.txt`): `uv tool install` alone takes the newest there are.
       It also passes over the hashes of its constraints without a word, so they
       are checked first, into an empty cache, and the install itself is offline
       (`helpers/pinned.py`). Each step gets a few named variables, no more.
       `helper update --all` installs `develop`'s newest the same way.
       A program built from a commit id is otherwise refused, since GitHub serves
       any fork's commits through the project's address; the renewal's own ids
       are told apart by its state file, beside the plan's usage, which the
       sandbox and the deny rules keep from a session.
     - *When.* At most every half hour, while the session's own `wait` runs and
       has offered nothing, and the session's record was still for five minutes.
       Not at a usage line, nor with a copy of the notebook held. It then holds
       the lock `take` needs, looks again, asks whether an order is in progress,
       and keeps the lock until the session has ended.
     - *Nothing of the session may be left.* What follows runs git outside the
       sandbox, in a clone whose `.git` a session writes, so a process left
       behind could change there what was just checked. The renewal goes on only
       once no process of this login runs in a sandbox, as Linux shows by its
       process spaces (`NSpid`), and with no session ended while one runs that
       is not this session's: a second project's helper on the login (ADR 0018)
       keeps both as they are, and the log says so. A Mac does not show that, so a helper there is not
       asked, and is updated by a person. No git runs either while `.git` holds a
       `commondir` file or a link: the first would give git other settings and
       hooks.
     - *How.* The steps of `helper update --all`, with their checks: the install,
       which must say it is that commit's; git's files in the clone, then the
       switch, to that commit; setup, which answers its questions as the trust
       file says the person did and writes nothing when it meets one it does not
       know. Then the new program's `wait` must look once and refuse nothing.
     - *When a step fails* before the program is replaced (the network is away,
       the disk is full), nothing was changed: the commit is tried again six
       hours later, three times in all, or, when something of the session was left, at the next look.
       A step that ends because the terminal was closed says nothing of the
       commit either: the next look goes on from there.
       When a later one fails, the same steps bring back the commit from before. The
       failed one is never tried again, and the helper's roll-call line names it
       (`failed=`), as it names one that worked (`renewed=`): the lead says each
       to the Operator, once. A way back that failed too, or was cut
       off, is tried once more at the next look.
     - *What a session can do about it:* keep a renewal away, by never waiting,
       which leaves the helper as it was. Or let one happen while it works, by
       saying that it only waits: that ends its own work, and still brings only
       what the Operator merged and GitHub's checks passed. It chooses neither the
       commit nor the address, and cannot make a red one green.
     - *What it trusts:* the project's `main`, and the accounts and workflows
       that decide what is merged there and what its checks say. That is what the
       question asks the person.
   - **Claude Code's own file tools.** Read, Edit and Write run outside the
     sandbox. The same file makes Read refuse files outside the clone
     (`blockReadsOutsideWorkingDirectories`), and deny rules keep Edit and Write
     off what decides trust and sign-in in `~/.config/tigerharness/`: every
     project's trust file, lead's list and move marker (as patterns, so a
     project set up later's too), each other project's folder as setup runs,
     the old place's files, `forgotten/` and the lead's sign-in. They also
     keep them off what a later session runs (below). Not off that folder
     whole: Claude Code makes each Edit deny rule a write deny of the sandbox
     too, which wins over the places a command may write, and the helper's
     commands write their lock files and `working/` there. On Linux the
     sandbox takes no `*` inside a path, so `/sandbox` warns of the three
     patterns; commands may not write there anyway. The setting that keeps
     Edit and Write in the clone is left off: it takes away the EnterWorktree
     tool.
   - **What else setup says.** It notes settings that weaken the sandbox: an
     administrator's that turn it off, let commands out of it or turn off its
     file walls, and the login's own `excludedCommands` and
     `filesystem.disabled`, which the clone's settings cannot undo. It says when Linux lacks
     bubblewrap or socat, which the sandbox needs.
   - **In the sandbox.** Git cannot add a worktree there: a helper works in one
     that Claude Code makes, the session's own or a sub-agent's, and makes a
     branch with `--no-track`: git may not write `.git/config`. On Linux a
     command runs in a process space of its own, where the session cannot be
     seen: a session `wait` cannot see as it starts, it takes as alive until
     the sandbox ends the command, or to the end of its `--minutes` (without
     one, until an order comes). A lease, the note in `working/` of the
     session that works an order, is judged by that session's process only
     where the command that wrote it could see the process; elsewhere by its
     age: it holds the order for six hours from when its session took it or
     last ran `helper check` (before each push, as the skill says), and then a
     new session may continue it; the old session's next `helper check` then
     refuses, naming the note, also once the new one finished the order (a
     finished lease keeps the session it names). The same session started
     again (its id, another process) holds it for `take` and `check`, unless
     its old process is seen to run; where no command can see it, a second
     process of the session that still runs counts as the session too.
     `wait` offers an order only once its session is gone. A lease that
     cannot be renewed is logged, and the order still stands. Commands that
     write the trust file or git's
     hooks (`helper schedule` with a change, `helper hook`) are refused, and
     the person runs them in a terminal.

## Build order

Each step is a pull request that is useful alone.

| Step | What | Done when |
|---|---|---|
| 0 | `AGENTS.md` and this document | a fresh session on another computer explains the plan back correctly |
| 1 | `helper wait`, `take`, `return`, and a skill with the loop | an order the Operator typed into an issue by hand becomes a pull request, with the session untouched; its cost is written down |
| 2 | Stops and silence: continue after a closed session, withdrawn order, GitHub away | each was tried for real once |
| 3 | The lead's side: `helpers send`, the check, the Slack message, the review task | a task from a board goes out and lands |
| 4 | Sorting other people's issues | a good, a bad and a hostile issue each end correctly |
| 5 | One page: add a computer | someone who has not seen this does it from the page alone |

Step 1, tried on 2026-12-17 on a Mac:
- **The order:** a one-line fix that the Operator typed into issue #121.
- **The timeline:**
  - 18:33 the issue was opened;
  - 18:40 it was taken, at the wait's next look;
  - 18:42 a draft pull request (#122);
  - 18:45 marked ready;
  - then the session waited again.
- **Untouched:** nobody typed into the session from "start the helper loop" until the
  pull request was there.
- **Cost, from the session's own logs, in tokens:**

| Part | Replies | Cache written | Cache read | Output |
|---|---|---|---|---|
| Starting the session, once | 6 | 33k | 286k | 1k |
| Waiting, nine minutes | 0 | 0 | 0 | 0 |
| The order: the session | 6 | 5k | 334k | 2k |
| The order: the sub-agent that worked | 26 | 67k | 1,299k | 16k |
| The order: the sub-agent that reviewed | 20 | 51k | 1,016k | 13k |

The order came to 123k written, 2.65M read and 31k out. That is about 575k tokens of
input at the usual weights: cache read 0.1, cache write 1.25, output 5. The review that
`AGENTS.md` asks for of every real change was about 40% of it.

Steps 1 and 2 need no lead, so a helper can build and try them by itself. Steps 3 and
4 can be built there against a fake GitHub, and are tried on the lead's computer.

Suggested shape: one module for what both sides share (the GitHub calls with
`urllib`, the markers, the trust file), one for each side, and a fake GitHub for the
tests. Read `src/tigerharness/vendors/claude/board_watch.py` first: it solved waiting, waking and
handing a session text it must not obey.

## Not chosen

- **A shared or synced board:** two computers take each other's running tasks.
- **The lead reaching into helpers over ssh:** needs one network and keys between the
  computers, and every helper becomes a way in.
- **Sessions messaging each other through the vendor:** tied to one account and to
  Remote Control.
- **Helpers choosing from open issues:** they can collide, and a stranger's issue
  would be one step from running.
- **GitHub Actions as the helper:** it would need a model key in the repository and
  bills per use.

## Open questions

1. How a helper signs in to GitHub. First choice: an account of its own with a fork.
   Some company-managed accounts cannot contribute to public repositories; then a
   second account made for the helper. An account can never fork its own repository.
   Tried on 2026-12-16: an account made for the helper, signed in to the GitHub CLI in
   a folder of its own (`GH_CONFIG_DIR`, set in the clone's
   `.claude/settings.local.json`, and the clone's git credential helper pointed at it).
2. Which permission mode lets a helper work without clicks on that computer. Try this
   before anything else. Settings made by an administrator are respected, never worked
   around. Tried on 2026-12-16 on a Mac with no administrator settings: a session in
   auto mode installed a tool, edited, tested, committed, pushed to its fork and opened
   a draft pull request, and the person clicked nothing.
3. How long is "silent for too long"? Started with one hour for not taken and four
   hours without a push. On the first day a helper had more than one order, both sent
   a false alarm: the hour ran while the helper worked on the order before, and the
   four hours ran on after the pull request was merged. Changed on 2026-12-30, as
   "The lead's side" says; the times stay.
4. The lead's unattended work is moving from `claude -p` to worker sessions. The waiting
   loop here should serve those workers too: keep it free of anything that belongs only
   to GitHub.
