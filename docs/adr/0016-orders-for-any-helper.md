# ADR 0016 — Orders for any helper: the lead chooses

- Status: accepted; amends [ADR 0015](0015-several-computers-through-github.md);
  the knock, and a helper that goes offline in the middle of a job, added
  2026-12-26
- Date: 2026-12-17
- Deciders: Operator (direction, 2026-12-17: an order any free helper can do, the lead
  doing it itself when no helper can; after five reviews of a first draft, "the lead
  chooses" over offers; and later that day, a helper that goes quiet on an order loses
  it, for every priority, after a waiting time per priority that can be changed),
  helper Sai (this proposal)

## In short

An order that any helper can do stays a task on the lead's board, marked **for any
helper**. The lead's check picks a helper that should be free and sends it the usual
named order of ADR 0015. When that helper does not take it in time, the lead
withdraws it and tries the next helper, or works the order itself. GitHub only ever
sees orders that name one helper, so helpers read no new kind of order.

A helper does two new things: it keeps one line in a **roll call** issue, so the lead
can tell who is around, and, while it works an order, a small program of its own
answers when the lead asks whether it is **still there**, as long as the work moves. A helper that stays quiet
past the order's **waiting time**, which depends on the order's priority, loses the
order to the next helper.

## Context

- ADR 0015 names one helper in each order. The lead cannot tell which helper is there
  right now: a computer can be off, outside its hours (`helper schedule`), or busy.
- Many orders need no particular computer.
- A first draft of this ADR let free helpers **offer** on an order for any helper, with
  a reaction, and the lead picked an offer. It needed twelve rules: offers that lapse,
  posting orders again, counting attempts. Each of five independent reviews still found
  a way to two workers or none.
- The cause was two computers deciding about one order. Here only the lead decides.

## Decision

### An order for any helper is the lead's task

- **Where it lives:** a task on the lead's board, marked for any helper, with a
  priority (`P0` to `P3`, as the labels of ADR 0015). It never appears on GitHub as an
  order for "any".
- **What GitHub sees:** only orders that name one helper. Helpers keep reading only
  orders that name them, so "one name goes with one helper" holds by construction.

A task is **held** while an order for it names a helper and is not finished, once a
pull request for its order has been ready until that pull request is closed, while it
is with the Operator, or while the lead works it. A pull request landed for it, or
its issue closed by a trusted account, ends the task for any helper: the lead sends it
no more. When its pull request is merged, the check closes the issue too, with the
commit (ADR 0015, the lead's side). So does the task leaving its pause on the lead's board (resumed, finished or
gone): the lead withdraws its order, unless the order's pull request has been ready,
and tells the team's log channel once that the task no longer goes to a helper. The lead's check runs without a
model, under a lock (one check at a time). For each task for any helper that is not
held, the most urgent first and the older first among equals:

1. **Pick a helper** from the lead's list (below). It must be:
   - inside its hours;
   - named in fewer unfinished orders than it takes at once, by anyone trusted: in
     none, unless its line in the roll call says more
     ([ADR 0018](0018-several-projects-and-a-team-that-helps.md), section 1, item 6);
   - not tried for this task before;
   - not withdrawn for going quiet in the last day;
   - not paused at its usage lines (ADR 0015), as its line in the roll call says:
     it takes no order then;
   - not silent when asked whether it is there (the knock, below);
   - seen in the roll call today or yesterday, with a line of `here v2` (a helper
     that runs the watcher below). A helper on Linux that `helper start` did
     not start writes `here v1` (below), so it gets only the orders the Operator
     names for it.

   An order is **unfinished** until it is returned, its pull request is ready or
   closed, its issue is closed, or it is withdrawn. The lead counts the posts it noted
   in this check too, since GitHub's lists may not show them yet: one check never names
   a helper twice.
2. **Send it the order:** the usual named order of ADR 0015, in an issue the lead
   opened for this task. The text and the issue's title come from the task, written
   for the public, as for `helpers send --order` in ADR 0015. The lead notes the post
   in the task before it posts, and checks it for tokens and private words first, as
   rule 5 of ADR 0015 asks of every post. Before each post, the issue and every
   order to a next helper alike, it checks them again as `helpers send` does, with
   the task's files read anew: a task marked private since, or whose files now hold
   eight words in a row of its order, or whose title or order names this computer,
   goes to the Operator, and nothing is posted. The order is checked before its issue
   opens, as it goes to the helper picked, so no issue opens for an order that cannot
   go. A file it cannot read waits for the next check, an order whose post is in
   doubt with it.
3. **Not taken within its waiting time** (below), and at most an hour: the lead
   withdraws the order. It posts the one post
   that today's helper already reads as a withdrawal, holding only a start line for that
   helper.
   - The helper counts as tried, and the lead goes back to step 1.
   - A helper can still take the order around the time the withdrawal lands: its
     `take` may have read the thread a moment before. That is safe: it stops at its
     next read of the order, and the lead never lands a withdrawn order's pull
     request (below). At worst its work is wasted.
   - The lead counts a taken or returned mark only from the account its list gives
     that helper: a stranger's fake mark changes nothing.
4. **Returned:** the helper counts as tried, and the lead goes back to step 1.
5. **No helper to pick:** the lead works the task itself, on its own board, where the
   task already is. When an issue was opened for it, a plain comment says so.
6. **Taken, then quiet:** the lead asks whether the helper is still there, and an
   order whose helper does not answer goes to the next helper (below). For a task
   for any helper this replaces ADR 0015's four-hour message. An order the Operator
   named by hand (`helpers send --to`) is not pinged and not given to another helper:
   the Operator chose that helper, and ADR 0015's four-hour message covers it. When
   that helper is offline for long, its task goes back on the lead's board (below).
   Orders the Operator named that wait at a helper are not withdrawn: after an hour
   with a place free (with one order at a time: nothing else in hand) the helper is asked, and its silence is one message to
   the Operator for all of them (ADR 0015, the lead's side).

**Lost answers and unknown reads:**
- A post whose answer was lost is noted as maybe made. At the next check, a read that
  worked tells:
  - shown, it was made;
  - not shown, it was not made, and the lead posts it once more.
  - A check is ten minutes apart, and GitHub's lists lag by seconds.
- While a post is in doubt, the lead posts nothing else in that issue.
- An answer that is unknown never counts as "free", "not taken" or "returned": the lead
  waits for a read that works.
- An issue past the read limit (900 comments or more) goes to the Operator: it will
  not become readable again. The lead knows it by the count in the issue it just
  read, before it reads any page. And one issue's comments may take at most a third
  of a check's reading time (about 8 seconds, checked between pages, so one page
  more at most): past that, the read fails as one that cannot be read. The orders
  together get about half the reading time: no order is begun after that half (one
  begun may run a little past it), and those not looked at come first at the next
  check. So placing and sorting get the rest: a flood of slow pages, in one issue or
  several, past the limit or under it, would otherwise take each check's time. A
  roll call that reads too slowly is closed, as a flooded one is. Reads that fail
  for a while are rule 16's.

### Is the helper still there: the ping

- **Waiting times:** each priority has one, in minutes, in the lead's helper list
  (`"waiting": {"P0": 30, "P1": 120, "P2": 480, "P3": 1440}` by default).
  `tigerharness helpers waiting <P0..P3> <minutes>` changes one; it refuses less than
  30 and more than 1440. Half of it is how long a helper may be quiet before the lead asks, and the
  other half how long it has to answer.
- **A sign of life** is a post in the order's issue from the account the list gives
  the named helper: its taken mark, its answer to the current ping, or any other
  comment made after the current ping. An answer is an edit, so the lead notes when a
  read first showed it, and counts the quiet from then. A pull request's update is not one: anyone can
  comment on it.
- **The ping:** when a working read shows no sign of life for half the waiting time,
  and no pull request for the order has been ready, the lead asks. A **pull request for
  the order** is one the named helper opened from a repository of its own (its author
  and its head's owner are both that helper's account) whose branch is one of the
  order's issue (`helper/issue-<issue>`, or with `-` and more after it), or whose body
  says `Work order: #<issue>`: a sub-agent may pick another branch name.
  Once one has been
  ready, the lead notes so on that order: the work is done and the review is the
  lead's. That order is never pinged again, even if its pull request goes back to a
  draft, and the task stays held until the reviewer lands, fixes or closes it. It keeps one comment of its own in the issue, holding
  `<!-- tigerharness:ping v1 helper=<name> n=<k> -->` and a plain line, and edits it
  for each new ping, with the next `n`. An edit notifies nobody.
- **The answer:** on the helper, `tigerharness helper watch <issue>` runs as a small
  process of its own, outside Claude Code, so no cap on background commands ends it.
  Every `take` of the order starts it, a continued one included, and so does `helper
  check` when none runs (at the usage lines too), so a watcher that crashed comes
  back while the work goes on. A second watcher for the same issue does not start. Every five minutes it reads the issue. To a ping
  from a trusted account that names this helper, it answers in one comment of its
  own, edited likewise, holding `<!-- tigerharness:answer v1 helper=<name> n=<k> -->`,
  but **only when the work moved after it first saw that ping**:
  - The work moved when a file in the order's worktree changed, or the record in
    Claude Code's files of the session the order's lease names (the session that
    works it now, its sub-agents included). When it cannot find that record, it says
    so once and watches the worktree alone.
  - A session stuck on Claude's own usage limit, or gone, moves nothing, and so
    gives no answer.
  - A helper paused at its own usage lines (ADR 0015) is not silent. Once its session
    stopped the order's work at a safe point (`helper check` said so, exit 4, and
    noted it in the order's lease), the watcher answers each ping that the helper is
    paused, and until when, whether or not anything moved: the order stays with it,
    and the work goes on once the helper is below its lines (its `wait` gives the
    order back to the same session). What moves meanwhile is that session's other
    work, so nothing else answers for such an order; nor does anything while the plan
    usage cannot be read (no reading in the last hour: its session, and the reader
    beside it, gone, say), and then the order goes on to the next helper. Nor does
    the session's record count then as the work moving: a pause of more than a day
    (at the weekly line, say) ends the watcher, and the order goes on.
  - Which `n` it answered, it reads from its own answer comment on GitHub, not from a
    note of its own: an edit whose answer was lost is answered again. When it starts,
    it counts only what moves from then on.
  - It makes no model call, and writes nothing when a read fails.
  - It ends when the order no longer stands, when its pull request is ready, when
    its issue has more comments than a helper reads (ADR 0015, rule 6), or when
    nothing has moved for a day. The skill also stops it (`helper watch <issue>
    --stop`) once the order's sub-agent no longer runs: it returned, or the Operator
    stopped it to ask the session for something else. The session's record then
    moves for other work. And `helper wait` stops, when it starts, any watcher whose
    lease names its own session, in case a stop was missed, but that of an order
    the session paused at the usage lines (above). So the skill runs the
    order's sub-agent in the foreground, as it does today: no wait runs while it
    works.
- **No answer:** once a working read has shown the ping, and a working read at least
  half the waiting time later shows no sign of life since it, with no failed read
  between the two, the lead withdraws the order, as in step 3. The helper counts as tried, and the lead goes back to step 1.
  One line in the team's log channel says where the order went.
  - The answer counts by its `n`, not by its time: an edited comment keeps the time it
    was first made.
  - A failed read is no silence. After one, the lead pings again, with the next `n`,
    at its next working read, and the answer half starts over: an outage, which
    stops the watcher's answers too, delays a re-assign, never causes one. A check
    that can read nothing (its first call to GitHub fails) is a failed read of every
    issue whose ping was shown; so is one that runs out of time, or out of the
    orders' half, after a read failed, for the issues it did not read. A deleted
    issue, or one flooded (past the read limit, or pages that each answer but
    together pass its third of a check), is no outage. A page that does not answer
    in time is one, even in a flood.
  - When the issue cannot be read for longer than the waiting time, the Operator hears
    so once, and the lead keeps trying. One that answered "not found" at every read
    all that time, while the project itself could still be read, is gone: its order
    ends, and the task goes to the Operator. (A sign-in that lost its access gets
    "not found" for everything; a check that cannot read the project is in an
    outage.) This rule for "not found" holds too for the issue of a task not yet
    placed again, where an order in doubt may stand.
  - Comments a stranger deletes between two pages of a list shift the pages, and
    must not hide a taken mark or an answer. So, on both sides, a read whose list
    lacks a post seen before by the lead's account or the named helper's reads that
    post by its id. Still there: the pages shifted, and the read failed. Gone (a 404
    to a read that otherwise worked): it was deleted, it is forgotten, and only that
    read failed. Any other answer to that read is a failed read too. A stranger's own post that
    goes missing counts for nothing. Once known, the ping and answer comments are
    read by their ids.
- **A withdrawn order's pull request is never landed:** the lead notes on the task
  each withdrawn order's helper account, branch and issue. A pull request for that
  order (as above: that account, and a branch of that issue or `Work order: #<issue>`)
  becomes no review task, and the lead closes it, a draft too, with a plain comment.
  It closes it through the issues endpoint; its token has Issues write and no Pull
  requests write (ADR 0015, rule 4). For one GitHub will not let it close (a 403 or
  422 answer not marked as a rate limit and not cut short, or 404 or 410), the lead
  tries once to comment instead, that the order was withdrawn and the Operator
  closes it, and the Operator is told once; it is not tried again. One whose close
  failed any other way (no answer in time, a server's error, a rate limit marked by
  a `retry-after` or `x-ratelimit-remaining: 0` header or by a message of a rate
  limit or of an endpoint "spammed", an answer cut short within its stated length or
  its chunks, or any other failure) is tried at the next check. The lead keeps the
  number of each pull request it closed, left to the Operator, or still tries to
  close, so none becomes a review task once the withdrawal itself is forgotten,
  after 30 days; one that now answers a newer order to the same helper is followed
  as that order's. So
  a helper that passed its last check just before a withdrawal landed, and marked its
  pull request ready, changes nothing.
- **A helper that lost an order for going quiet** is not picked again for a day.
  One that works several orders at once is: its line in the roll call says how many
  of its sessions still wait, and the quiet one is not among them.
### Who is around: the roll call

- **The issue:** the lead opens one at its first check with a helper in its list, its
  body holding `<!-- tigerharness:roll-call v1 -->`. The helpers and the lead both find
  it as the newest open issue whose body, by a trusted account, holds that line. A
  helper that finds none looks again at its next write, so it finds a new one within
  one look.
- **Each helper's comment:** each helper keeps one comment of its own there, holding
  `<!-- tigerharness:here v2 helper=<name> -->` and `waiting · <UTC day>` or
  `on #<n> · <UTC day>`, or, at its usage lines (ADR 0015), `paused at its usage
  line until <UTC time> · <UTC day>` (or that its usage cannot be read).
  - `helper wait` writes it once a day; `take` and `return` write it when they run.
  - It edits its one comment, which notifies nobody.
  - When the read of the roll call fails, it writes nothing, so it never makes a second
    comment.
- **What it runs** (2026-12-29): a last line in that comment, `<!-- tigerharness:runs
  v1 helper=<name> program=<commit> clone=<commit> -->` on one line, names the commit
  its program was built from and the one its clone is on, since the version number
  stays the same for weeks of `develop`. The lead takes ids of 40 hex digits from
  it and nothing else, shows one only once GitHub knows it as a commit of the project,
  and compares its files with `develop`'s: an update is worth doing when a file the
  helper's commands are made of differs (`PROGRAM` in `helpers/version.py`), or, in the
  clone, one the sandbox keeps, since its sessions then follow the older ones. A
  person on that computer updates it (`tigerharness helper update --all`), or it renews
  itself where that person allowed it (ADR 0015, rule 9): the program holds the helper
  to its rules. A renewal that failed adds ` failed=<commit>`, one that worked
  ` renewed=<commit>`: `helpers status` shows each, and the Operator is told once.
- **Several orders at once** (2026-12-30): a helper whose Operator allows that adds
  `<!-- tigerharness:orders v1 helper=<name> takes=2 of=3 on=5:4,6 -->`: it can work two
  now (three allowed, two sessions open), has #5 and #6 in hand, and the work on #5
  moved 4 minutes before it wrote this. Its other line then names the first order at
  work, or says `waiting` or `paused` only when none is, so an older lead reads one
  order as before. A helper without this line, or with one that is not of this
  form, takes one. Whichever of its sessions writes, it writes for all of them, under a
  lock on that computer.
- **How the lead reads it:**
  - It reads only the comments of the accounts in its list.
  - It keeps the last one it could read for each helper, also across a new roll
    call: a line stands until its day is past, since helpers write once a day.
  - **When it cannot be read** (a flood past the read limit, or answers that stay
    unknown), the lead picks by hours alone, among the helpers its last good read
    showed with a `here v2` line and not paused, as if each had been seen,
    and tells the Operator in one Slack message. After a flood it closes that roll call
    and opens a new one, which the helpers then find as the newest. So a flood never
    steers the choice: at worst the lead tries a helper that is away and waits its
    hour.
  - A comment whose name differs from the list's for that account is shown to the
    Operator: that helper would never see the orders that name it.
- **It is public:** like every comment, pull request and push of a helper, the times of
  its edits show roughly when that computer is on. See the open questions.

### Is a helper there now: the knock

Added 2026-12-26. A line written once a day cannot tell a helper that waits from
one whose computer went to sleep: the lead saw "waiting" all night while the
helper's lid was closed. So the lead asks, when it needs to know.

- **The question** is a line in the roll call's own text, which the lead alone
  writes: `<!-- tigerharness:ping v1 helper=<name> n=<k> -->`, one for each helper
  asked, edited with the next `n`. A question not answered yet stays, and the
  helper answers it when its computer wakes; no other is asked meanwhile.
- **The answer** is a line `<!-- tigerharness:answer v1 helper=<name> n=<k> -->` in
  the helper's one comment there, under its usual line. The time GitHub gives
  that edit is when the helper was last seen. `helper wait` answers, paused at
  the usage lines too, and so does `helper watch`, whether or not the work
  moves: the question is only whether the computer is on. Outside its hours a
  helper asks GitHub nothing, so it answers once they begin; and a helper on
  Linux cannot answer while it works (its watcher ends, below). The lead says
  each of these, never "off".
- **Within about five minutes:** between two whole looks (ten minutes), `wait` and
  `watch` ask GitHub every five for the one open issue that changed last, "only if it
  is not the one I know" (`If-None-Match`). When nothing changed, GitHub answers
  304, which does not count against the 5,000 calls an hour; at most 12 an hour
  count even if something changes each time, plus the whole looks that
  follow. An order is seen as fast. (It was each minute at first; the Operator
  chose five on 2026-12-26, so as not to ask GitHub more than needed.)
- **A helper from before the knock** has no `<!-- tigerharness:hears v1
  helper=<name> -->` in its comment: the lead says that it is too old to answer,
  and picks it as before.
- **Who asks:** the Operator or the lead, with `tigerharness helpers status
  [<name>] --ask`, which asks and ends: `status` alone reads the answer, seven
  minutes later at most; `helpers send --to <name>`, when the helper was last
  heard of over 30 minutes ago: with no answer in those seven minutes it sends
  nothing and says so (`--anyway` sends it for when the computer is back); and
  the check, before it picks a helper heard of that long ago for an order for any
  helper. The check does not wait: it asks, takes another helper that is there,
  or looks for the answer at the next check (it counts for that one only), and
  passes over one that gave none in seven minutes.
- **A goodbye:** a wait whose session closes, or that is told to end (SIGTERM),
  writes `off` as its line, when there is time: Claude Code kills it about 1.5
  seconds later. The lead picks no helper that is off. A closed lid writes
  nothing.
- **While a helper works an order**, `helper watch` answers, and says how many
  minutes ago the work moved (`<!-- tigerharness:moved v1 helper=<name> n=<minutes>
  -->`). So `helpers status`, which also lists what each helper has in hand and what
  stands in line behind that, tells three things apart: **working** (it is on, and
  the work moved in the last 30 minutes), **stuck** (it is on, and nothing moved for
  longer) and no answer: **gone**. An answer that said "moving" and is too old to
  say so still is shown as not known, not as stuck: the work may have moved since.
- **What it makes public:** the answers to the lead's own questions, and the
  goodbye. A line every ten minutes would show anyone when that computer
  sleeps, and so when its owner does: not chosen.

### A helper that goes offline in the middle of a job

Added 2026-12-26: a closed lid, or an internet connection that is down for hours.

- **The lead asks by itself.** While an order is taken, named for its helper or not,
  the check knocks once that helper was last heard of 12 minutes ago: every 20
  minutes with a check each ten. Two edits each time, one on each side.
- **A short absence costs nothing.** The job stays with its helper and goes on by
  itself. Measured with Claude Code 2.1.346 in an open session, a stand-in for the
  model that went away in the middle of a sub-agent's work:
  - A frozen process (a closed lid) goes on at once when it wakes.
  - With the network gone, Claude Code gives a request up after ten tries, about
    three minutes. The sub-agent's work then ends, the session sits there for good,
    and the watcher beside it answers "here".
  - With `CLAUDE_CODE_RETRY_WATCHDOG=1` it tries on, twice a minute, and the
    sub-agent went on by itself about 30 seconds after the network came back. So
    `helper start` sets it, with `CLAUDE_CODE_MAX_RETRIES=1000`: about nine hours.
- **A long absence moves the job.** When the lead's question has had no answer for
  30 minutes (`P0`), 75 (`P1`), 120 (`P2`) or 240 (`P3`), or for the order's waiting
  time when that is shorter, the lead withdraws the order. An order for any helper
  goes to the next helper that is there, or the lead works it. A named order (it
  counts as `P2`) goes back on the lead's board. The question comes at most about
  half an hour after the helper was last heard of. The team's log channel says so,
  and the Operator hears of it only when the task could not go back on the board.
  - Only silence the lead saw counts: when more than 45 minutes lie between two of
    its working looks (its own computer slept, GitHub was down), the helper's
    silence starts over.
  - What the helper writes in the order's issue meanwhile starts its silence over.
  - A helper paused at its usage lines is not asked outside its hours: only its
    `wait` would answer. A named order whose pull request was ready stays, whatever
    became of it.
  - A helper that lost an order this way is not kept from others for a day, as one
    that is there and answers no ping is: the knock tells when it is back.
- **Stuck is not gone.** An order for any helper whose helper is on, but whose work
  does not move, still goes on after its whole waiting time (the ping, above).
- **The work done so far is not lost.** The helper pushes each finished step to its
  own branch. The next order, or the task's note on the lead's board, names that
  branch, with the words that it is data: whoever takes over reads its diff, and
  makes commits of its own of what is right. `helpers send --to any` keeps room for
  that in the order, and refuses one too long for it: a comment beside the order
  would not do, as a helper takes nothing but the order for its instructions.
- **No double work.** A helper that comes back finds its order withdrawn at its next
  `helper check` (after each commit, before each push and before the pull request),
  stops, and keeps its files. One that checked just before the withdrawal landed can
  at worst open a pull request: the lead closes it (rule 14, for named orders now
  too).
- **The watcher on Linux.** Claude Code's sandbox there ends a watcher with the
  command that started it, so such a helper could not answer while it worked. The
  process `helper start` runs beside the session, outside the sandbox, to read the
  plan's usage, now starts the watcher of an order that has none, within a minute,
  and asks it to end when the session does. A helper started so writes `here v2` on
  Linux too, and gets orders for any helper.

### The lead's helper list

- **Where it lives:** `~/.config/tigerharness/helpers.json`, on the lead's computer
  only, for example
  `{"repo": "owner/name", "journal": "/path/to/team/journal", "private_words": [], "waiting": {"P0": 30, "P1": 120, "P2": 480, "P3": 1440}, "helpers": {"Kim": {"account": 123, "login": "kim-helper", "zone": "Europe/Paris", "hours": ["mon,tue 20:00-23:00"]}}}`.
  - The lead's own posts are those of the account it runs as: only they count, with
    the named helper's.
  - `private_words` are checked before every post of the lead's, as on a helper.
  - The `hours` of each helper, and the time zone they are in, stay on the lead's
    computer, so they are not published. The Operator keeps them the same as that
    helper's `helper schedule`, with `tigerharness helpers hours <name> --zone <zone>
    --hours <window>`.
- **Adding a helper:** `tigerharness helpers add <name> --account <login>` looks up the
  number, shows it, and writes the entry after a yes, as `helper setup` does on a
  helper.
  - It refuses a name that is in the list already, in any case, and an account that is
    in the list already.

### Rules, each with a test that fails without it

These come in addition to ADR 0015's rules.

1. An order for any helper never goes to GitHub as such: every order posted names one
   helper.
2. An issue holds at most one named order that is not withdrawn. The lead withdraws
   before it names another helper there.
3. A withdrawn helper counts as tried, whether or not it took the order around the
   time the withdrawal landed. Only marks by the account the list gives that helper
   count.
4. The lead picks only a listed helper that is inside its hours (in its own time
   zone), is named in fewer unfinished orders than it takes at once, was not tried for this task, was not
   withdrawn for going quiet in the last day, is not paused at its usage lines by its
   line in the roll call, and was seen in the roll call today or yesterday with a
   `here v2` line; while the roll call cannot be read, by its hours
   alone, among the helpers last seen with a `here v2` line and not paused. Within one check it names a helper for no more orders than that, counting the posts it noted.
5. The lead notes each post before it posts. A post in doubt is posted again only
   after a read that worked does not show it, and nothing else is posted in that issue
   meanwhile.
6. An unknown answer never counts as free, not taken or returned.
7. The lead works an order itself only when no helper can be picked; then that order is
   its own, and no helper gets it later.
8. Tasks for any helper go out most urgent first, the older first among equals.
9. Choosing, withdrawing, the roll call, pings and answers make no model call.
10. The lead pings and re-assigns a taken order only for a task for any helper, only
    while no pull request for it has been ready, and only when a working read showed
    its ping, and a working read at least half the waiting time later, with no failed
    read between, shows no sign of life from the named helper's account since it: no
    answer with that ping's `n`, and no other comment made after it. A pull request's
    update is no sign of life. A read whose list lacks a post seen before by the
    lead's account or the named helper's is a failed read, whether that post still
    reads by its id or is gone (then it is forgotten, and the next read can work).
11. A helper answers only a ping from a trusted account that names it, in the issue of
    an order it holds, with an `n` its answer comment on GitHub does not show yet; and
    only when the work moved after it first saw that ping, or, for an order its session
    paused at the usage lines, while the helper is at them, to say that it is paused.
12. The lead and the helper each keep at most one ping or answer comment per issue,
    and edit it.
13. A waiting time under 30 minutes or over 1440 is refused.
14. A pull request for an order the lead withdrew (opened by that helper from a
    repository of its own, on a branch of that order's issue or with `Work order:
    #<issue>` in its body), a draft too, is closed and never becomes a review task,
    also after the 30 days the lead keeps the withdrawal. One first seen open after
    those 30 days is read as any other pull request.
15. A helper that lost an order for going quiet is not picked for a day, unless it
    works several at once.
16. An issue of a taken order that cannot be read for longer than its waiting time is
    told to the Operator once; the order stays where it is. Unless it answered "not
    found" at every read all that time, while the project could be read: then the
    order ends, and the task goes to the Operator.
17. A helper answers only a knock in the text of a roll call a trusted account
    wrote, once for each `n`. The lead reads silence only from a helper that says
    it hears knocks, inside its hours, seven minutes after its question; a
    question whose post failed is no silence.
18. A taken order leaves its helper only for silence the lead's own checks saw,
    without a gap, for the time its priority gives.

## Costs

- **Tokens:** choosing costs none. Only the session that takes the order spends tokens,
  as in ADR 0015.
- **Calls to GitHub:** for each helper, one roll-call write a day, and one when it
  takes or returns an order. While it works an order, its watcher reads the issue
  every five minutes (twelve reads an hour) and edits one comment per ping. Every
  five minutes, one conditional read, free while nothing changed; one edit on each
  side for a knock.
- **Delay:**
  - When the first helper picked is around, work starts within one look of the lead's
    check and one look of that helper: about fifteen minutes, and a check more
    (ten minutes) when the helper has to be asked first.
  - Each helper that is away when picked adds the time the lead waits for it: the
    order's waiting time, at most an hour.
  - **A helper whose work stops** loses the order at most a waiting time and two of
    the lead's checks later: up to about 50 minutes for a `P0` at the defaults. Its
    last answer came before the stop; the next ping comes half a waiting time after
    that answer, and gets none.

## What this changes in ADR 0015

- **The helper's side:** the roll-call comment, and `helper watch` while it works an
  order. It reads the same orders, and the step-1 code already reads the withdrawal.
  Step 2 writes the roll call as `here v1`; the build that adds the watcher writes
  `here v2`, so a helper without one is never picked.
- **A helper on Linux that `helper start` did not start writes `here v1`:** Claude
  Code's sandbox there runs the
  session's commands in a process namespace of their own, which ends every process in
  it, the watcher that `check` starts too, when the command that made it ends
  (measured 2026-12-23 with `unshare --pid`). So a Linux helper takes only the orders
  the Operator names for it. `helper start` runs the watcher outside the sandbox. A Mac's
  sandbox has no such namespace; the watcher there is not yet measured.
- **The lead's side:** tasks for any helper, the choice, the helper list, the waiting
  times and the pings join step 3.
- **The roll call and the watcher:** they join step 2.
- **"GitHub is the only record" gets one exception:** the lead's record holds its tasks
  for any helper and its notes of its own posts. Who holds a named order is still read
  from GitHub.
- **Where the new fields live:** in the lead's record, `.helpers/state.json` in the
  team's journal: the tasks for any helper with their priority, the notes of posts,
  the helpers tried, the withdrawn orders' accounts and branches, the pings, whether
  each order's pull request has been ready, each helper's last withdrawal for going
  quiet, the roll call's last good read (and lines carried from an earlier roll call),
  the posts seen in each issue, the messages for the Operator not yet sent, the
  tasks the lead works whose resume is not yet done, the pull requests of
  withdrawn orders it closed or left to the Operator, and those it still tries to
  close, when each order was first seen taken, and for each helper with orders that
  wait, when it last had something else in hand and whether its silence was told. Its reader checks each of these
  fields as the check writes it, and refuses the record otherwise, before anything
  reaches GitHub or the board; it ignores keys it does not know (the account an older
  record kept for the lead is one: the lead is the account each check signs in as),
  and the board's own files get no new field: a task
  for any helper is a paused task. So `AGENTS.md`'s two steps for a journal field are
  not needed. The waiting times and each helper's hours are in the lead's list.

## Not chosen

- **Offers by the helpers (the first draft):**
  - the lead picked from 👀 reactions that free helpers added to an order for "any";
  - two computers deciding about one order took twelve rules;
  - five reviews still found ways to two workers or none.
- **The first taken mark wins:** two helpers collide, and a helper cannot tell a
  stranger's fake mark from another helper's.
- **The roll call alone deciding:** a stranger who floods it would steer the choice.
  Here the lead keeps the last good read, and a wrong guess costs a wait, not an order.
- **Helpers choosing from open issues:** rejected in ADR 0015, still rejected.
- **A heartbeat the helper posts by itself,** with no ping: fewer reads, but the
  Operator asked for the lead to ask, and the watcher reads the issue anyway to see a
  withdrawal.
- **A new comment for each ping and answer:** each would notify everyone in the issue,
  every half waiting time.
- **Re-assigning only the urgent orders:** the Operator chose every priority, each with
  its own waiting time.

## Open questions

1. In which order to try free helpers: the order of the list, or the one idle
   longest.
2. Whether about ten minutes with nothing moved, at `P0`, is too short for some work,
   such as one long test run that writes nothing until it ends. Measure on the first P0
   orders.
3. Whether the watcher should also wake the session to stop the work at once when its
   order is withdrawn. Today the helper stops at its next read of the order.

The Operator chose to keep the roll call (2026-12-17), knowing that the times of its
edits show roughly when a helper is on.
