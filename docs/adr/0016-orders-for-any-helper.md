# ADR 0016 — Orders for any helper, and who is around

- Status: proposed; amends [ADR 0015](0015-several-computers-through-github.md)
- Date: 2026-12-17
- Deciders: Operator (direction, 2026-12-17: an order any free helper can do, and the
  lead does it itself when no helper can), helper Sai (this proposal)

## In short

A work order can be for any helper: `helper=any`. A helper that is free **offers** by
adding a reaction to the order, without waking its session. The lead picks one fresh
offer and posts the usual order naming that helper. With no offer in time, the lead
works the order on its own board. A **roll call** issue shows who is around, for
people to read. The lead takes from it only the name each helper goes by, and keeps
the last one it read, so no order ever waits on the roll call.

## Context

- ADR 0015 names one helper in each order. The lead cannot tell which helper is
  there right now: a computer can be off, outside its hours (`helper schedule`), or
  busy with another order.
- Many orders need no particular computer.
- ADR 0015 rejected "helpers choosing from open issues": two could take one issue,
  and a stranger's issue would be one step from running.
- "The first helper to post a taken mark wins" collides in the same way. It is also
  open to strangers: a helper knows only its trusted accounts, not the other helpers',
  so it cannot tell a stranger's fake mark from a real one.

## Decision

### An order for any helper

- **Where:** the lead posts it only in an issue the lead opened itself.
  - Under someone else's issue, that person could close the issue and so withdraw the
    order. A helper reads an order for any helper only in an issue whose author is
    trusted.
  - Its start line names `helper=any`. Everything else about orders is as in ADR
    0015, one order per post included.
- **Which order counts:** in an issue, only the newest post holding an order for any
  helper. Call it the **any-post**.
- **When it is open:** the any-post is open while no later post by a trusted account
  holds a marker line: an order, a start line (one for `any` included), or the lead's
  mark. A plain comment in the issue changes nothing. Helpers and the lead use the same
  trusted accounts (the lead's list holds them too), and one test reads one thread on
  both sides.
- **An offer** is the reaction 👀 (`eyes`) on the any-post, by a helper's own
  account.
  - A reaction notifies nobody.
  - GitHub keeps at most one of each kind per account, so a helper cannot offer twice.
  - A reaction cannot come before the post it is on.
  - Removing it withdraws the offer.
- **Ages:** both sides take an offer's age from GitHub's `created_at`, and "now" from
  the `Date` header of the same answer, never from their own clock. To offer anew, a
  helper removes its reaction and adds it again.
- **Priority:** an order for any helper has its issue's priority, from the labels
  `P0` to `P3` of ADR 0015.

The life of an order for any helper:

| State | What shows it on GitHub | Who does it |
|---|---|---|
| open | the any-post, and no later trusted post with a marker line | lead |
| offered | 👀 on the any-post by a listed helper's account, less than T old | helper |
| assigned | a later post by the lead: the usual order naming one helper | lead |
| the lead's | a later post by the lead: `<!-- tigerharness:taken helper=lead -->` | lead |
| withdrawn | the issue closed, or a newer any-post | lead |

#### The helper's part

All of this is in `helper wait`, without its session.

1. **Free:** it is free when it is inside its hours and no order named to it is
   unfinished. An order is finished when:
   - it is returned;
   - its pull request is ready, or closed;
   - its issue is closed;
   - or it is withdrawn.
2. **Offering:** a free helper offers on every open any-post it can read, one 👀 each,
   and keeps waiting.
   - It offers only while its looks are at most 20 minutes apart (`helper schedule`),
     so that it sees an order that names it well within the lead's hour.
   - It does not offer in the last T of its hours.
3. **Withdrawing:** it removes its offers when:
   - its hours end;
   - an order names it: it removes the others before it exits to take that one;
   - an offer is T old (30 minutes to start; T is at least three looks of the lead's
     check);
   - the any-post is no longer open.
   - It also removes them before every exit it can catch: a time limit, a SIGTERM
     from its closing session.
   - A wait killed hard leaves them, and they lapse at T.
4. **Lost answers:** an offer whose answer was lost counts as made, and a removal
   whose answer was lost counts as not done, until a read shows otherwise.
5. **Direct work:** before a session works on something the Operator asked for
   directly, the skill stops its wait, and so the wait's offers. An order that names
   it and that it has not taken, it returns first, with "busy with direct work", so
   that the lead does not wait an hour for it. It starts the wait again afterwards.
6. **An assigned order** is an order like any other, and the loop of ADR 0015 takes it
   from there.

#### The lead's part

All of this is in its check (no model, ADR 0015). It runs under a lock, so two checks
never act at once, and it reads the thread and the reactions again before every post.

1. **Choosing:** it goes through the open any-posts, the most urgent first, and the
   older first among equals. For each, it counts only the 👀 by accounts in its helper
   list that are less than T old.
   - It can name a helper that offered when the helper:
     - holds no unfinished order;
     - has not been named in this check;
     - did not let this order lapse or return it before (point 4);
     - went by the name its list gives, in the last roll-call comment of that
       helper's account the lead could read. The lead keeps that last good read, so a
       roll call that cannot be read now changes nothing. A helper with another name
       would never see the order, and only the helper's own account writes that
       comment, so a stranger cannot fake it.
   - It takes the oldest such offer, and names that helper by the name its list gives
     for the account.
   - An any-post gets at most one name or one lead's mark, ever. Once it is assigned
     or the lead's, the lead posts nothing more for it.
2. **Working it itself:** with no offer it can name an hour after the any-post, it
   makes the order a task on its own board, then marks the order the lead's. The task
   comes first, so a stop between the two never leaves the order without a worker.
   - It does so only after a read of the any-post's thread and of its reactions that
     worked: when GitHub's answer to those is unknown, it waits, and never takes that
     for "no offer". No other read (the roll call) holds this up.
3. **The lead's own record:** the lead notes every post it makes or tries in the
   order's task on its own board, before it posts. For the lead's own posts that is
   the record, beside GitHub.
   - A post whose answer was lost counts as made.
   - The lead posts the same post again, never a different one, until a check reads
     it on GitHub. A post made twice changes nothing: two equal orders, marks or
     withdrawals say what one says.
   - The hour of point 2 and the count of point 4 run from that record. GitHub's lists
     can lag, so one quick read again is not enough.
4. **A helper that takes no order, or returns it:** a named helper may not take its
   order within an hour, or may return it (ADR 0015). Then the lead withdraws the
   helper's order. It posts the one post that today's helper already reads as a
   withdrawal, holding only a start line for that helper. Then it posts the order for
   any helper again; that helper's offers on it do not count.
   - It does this once per order, and counts the times by its any-posts in the issue.
   - The second time, it withdraws the named helper's order in the same way, then
     marks the order the lead's and works it.
   - A helper can still take the order in the seconds before its withdrawal lands. So,
     after a withdrawal, the lead waits for its next check and reads again. When that
     helper's taken mark comes before the withdrawal, the lead neither posts the order
     again nor marks it: the order goes to the Operator, as a taken one does.
5. **A taken order that falls silent** (no push for four hours, ADR 0015) is never
   withdrawn by itself: a session may still be on it. It stays one Slack message to
   the Operator, who decides.

### Who is around: the roll call

The roll call is for people. The lead takes from it only the name each helper goes by,
and uses the last one it could read, so a stranger who floods it slows nothing down.

- **The issue:** the lead opens one, its body holding `<!-- tigerharness:roll-call v1 -->`.
  A helper finds it as the newest open issue whose body, by a trusted account, holds
  that line. If strangers flood it past the read limit (below), the lead closes it and
  opens a new one.
- **Each helper's comment:** each helper keeps one comment of its own there, holding
  `<!-- tigerharness:here v1 helper=<name> -->` and one line, such as
  `waiting · 2026-12-17`, `on #121`, or `away · 2026-12-17`.
  - GitHub shows every earlier version of an edited comment to anyone. So the line
    holds the UTC day, never a time: its history then shows on which days a helper
    was around, and not its hours or its time zone.
- **Who writes it, and when:**
  - `helper wait` writes it when its state changes, and once a day.
  - `take` and `return` write it too, since no wait runs while a session works an
    order.
  - It edits its one comment, which notifies nobody.
  - When the read of the roll call fails, it writes nothing, so it never makes a
    second comment.
- **How the lead reads it:**
  - It reads only the comments of the accounts in its helper list.
  - A helper shown "on #n" is busy, however old the line is.
  - Any other line from before yesterday means the helper is away.
  - When the name in a helper's comment is not the name its list gives for that
    account, the lead tells the Operator: that helper would never see the orders that
    name it.

### The lead's helper list

- **Where it lives:** `~/.config/tigerharness/helpers.json`, on the lead's computer
  only, for example
  `{"repo": "owner/name", "trusted_ids": [456], "helpers": {"Sai": 123}}`.
  `trusted_ids` are the accounts whose posts count, the same that the helpers trust:
  the lead's own, and the Operator's.
- **Adding a helper:** `tigerharness helpers add <name> --account <login>` looks up
  the number, shows it, and writes the entry after a yes, as `helper setup` does on a
  helper.
  - It refuses a name that is in the list already, in any case, and an account that is
    in the list already.
- **Trust goes by number both ways:**
  - a helper obeys only the posts of its trusted accounts: the lead's orders, the
    lead's mark, withdrawals;
  - the lead counts an offer, a taken mark or a pull request as a helper's only when
    that helper's account made it.
- **Reserved names:** `any` and `lead` are no helper's names, in any case.
  - `helpers add`, `helper setup` and the reading of both files refuse them.
  - Today's helper matches names without case, so one set up as `Any` would take every
    order for any helper. So step 2's helper code ships before the lead posts its first
    order for any helper, and the Operator checks the names of helpers still on older
    code.

### What steps 2 and 3 must build

- **The helper:**
  - read open any-posts in issues by trusted authors;
  - read the lead's mark and the order that names it;
  - add and remove its reactions;
  - find whether its pull request is ready;
  - withdraw before every exit it can catch;
  - write its roll-call comment, with ADR 0015's check for leaks (rule 5) before every
    write, as for any post.
  - Reactions may not change an issue's `updated_at`, which the wait's cache keys on.
    The wait reads the reactions of its own offers at every look, whatever the cache
    says.
- **The lead:**
  - the helper list, with the trusted accounts;
  - the check, under a lock, with "now" from GitHub's `Date` header;
  - the choice, most urgent first;
  - the fallback;
  - the withdrawal of an untaken or returned order;
  - reading the roll call, and comparing its names with the list;
  - a T that is at least three of its looks, refusing a shorter one.
- **The skill:** stopping the wait before direct work, and starting it again after.

### Rules, each with a test that fails without it

These come in addition to ADR 0015's rules.

1. An offer counts only from an account in the lead's helper list, on the newest
   any-post of its issue, and only for T after its `created_at`.
2. The lead names the helper its list gives for the account, never a name it read
   anywhere else.
3. An any-post gets at most one name or one lead's mark, ever, and a post whose answer
   was lost counts as made. A helper is named at most once per check, never while it
   holds an unfinished order, and never on an order it let lapse or returned.
4. A helper's wait offers only while free, with looks at most 20 minutes apart, and not
   in the last T of its hours. It removes its offers on each of the ends above, before
   every exit it can catch.
5. The lead works an order itself only after a read of its thread and reactions that
   worked: an hour after the any-post with no offer it can name, or the second time a
   named helper does not take it or returns it. Before its mark, it withdraws every
   order it named there, and makes the task on its board. A taken mark that comes
   before a withdrawal sends the order to the Operator.
6. The lead notes each post in its own record before it posts, and repeats a lost post
   unchanged until it reads it on GitHub; it never posts a different one in its place.
7. The lead withdraws only orders that are named and not taken, or returned. A taken
   order that falls silent goes to the Operator.
8. Whether an any-post is open is decided by marker lines only; a plain comment changes
   nothing.
9. `any` and `lead` are refused as names wherever a name is read or written, in any
   case.
10. Offers, the lead's choice and the roll call make no model call.
11. The lead goes through open any-posts the most urgent first, the older first among
    equals.
12. An order is finished when it is returned, its pull request is ready or closed, its
    issue is closed, or it is withdrawn.

## Costs

- **Tokens:** an offer, the lead's choice and the roll call cost none. Only the session
  that takes the order spends tokens, as in ADR 0015.
- **Calls to GitHub:** per helper look, a few more reads (the reactions of its offers)
  and now and then a write (a reaction, the roll call), far below GitHub's limits.
- **Delay:** an order for any helper waits up to three looks before work starts:
  - one helper look, for the offer;
  - one look of the lead's check, for the choice;
  - one more helper look, to see its order.
  - That is up to 30 minutes at the default ten-minute looks, less when the looks
    fall well.
  - Several orders are handed out in the same rounds: each free helper offers on all
    of them, and the lead names a different helper to each.
  - While the lead's computer is off, no order for any helper is handed out; the lead
    could not work one itself then either.
- **Read limit:** a thread of 900 comments or more (the read limit) reads as unknown,
  never as "no work". A stranger can make an order's issue that long.
  - An order not taken: the lead withdraws the any-post first, with a post holding only
    a start line for `any`. Then it closes the issue, and posts the order for any helper
    again in a new issue. The withdrawal keeps the old any-post closed even if someone
    reopens the issue.
  - An order named or taken is never handed out again, since its helper may be on it.
    It goes to the Operator.

## What this changes in ADR 0015

- **Helpers still never choose from open issues.** They only offer on orders a trusted
  account wrote, and the lead chooses. ADR 0015's rejected option stays rejected.
- **"One name goes with one helper" holds:** every order that gets worked names one
  helper, or the lead.
- **"GitHub is the only record" gets one exception:** the lead also notes its own posts
  in the order's task on its board, so that a post whose answer was lost is repeated,
  never replaced. Who holds an order is still read from GitHub.
- **Build order:**
  - the helper's offers and its roll-call comment join step 2;
  - the lead's list, check and choice join step 3.

## Not chosen

- **The first taken mark wins:** two helpers collide, and strangers can block an order
  (see Context).
- **An offer as a comment:** it notifies everyone who watches the issue, a helper can
  post it twice, and it can be posted before the order.
- **One offer per helper at a time:** every free helper offers on the oldest order, so
  only one order goes out per round. The rest wait, or pass the lead's hour.
- **Withdrawing a taken order that falls silent:** its session may still be working,
  and two sessions would then work one order.
- **The roll call deciding the choice:** a stranger who floods the roll call would then
  block orders. Fresh offers say enough. The lead takes only each helper's name from
  it, and keeps the last good read of it.
- **A file in each helper's fork, or a gist, as the sign of life:** the lead would have
  to know each place, while the roll call is one read that the Operator sees too. Worth
  another look if strangers flood the roll call often.
- **Presence through the vendor's sessions:** tied to one account and to Remote Control,
  as ADR 0015 says.
- **Orders that name a few helpers (`helper=Sai,Rukawa`):** later, if one is needed.

## Open questions

1. T, how long an offer lasts: 30 minutes to start. Then measure.
2. How long the lead waits for an offer, or for a named helper to take its order,
   before it acts: an hour to start.
3. When a helper counts as away: a line more than two hours old that does not say "on
   #n". Measure.
