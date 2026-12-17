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
people to read; no choice depends on it.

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
  holds a marker line: an order, a start line, or the lead's mark. A plain comment in
  the issue changes nothing.
- **An offer** is the reaction 👀 (`eyes`) on the any-post, by a helper's own
  account.
  - A reaction notifies nobody.
  - GitHub keeps at most one of each kind per account, so a helper cannot offer twice.
  - A reaction cannot come before the post it is on.
  - Removing it withdraws the offer.
- **Ages:** both sides take an offer's age from GitHub's `created_at`, never from
  their own clock. To offer anew, a helper removes its reaction and adds it again.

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
   unfinished. Unfinished means named and not taken, or taken without a ready pull
   request.
2. **Offering:** a free helper offers on every open any-post it can read, one 👀 each,
   and keeps waiting.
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
   directly, the skill stops its wait, and so the wait's offers. It starts the wait
   again afterwards.
6. **An assigned order** is an order like any other, and the loop of ADR 0015 takes it
   from there.

#### The lead's part

All of this is in its check (no model, ADR 0015). It runs under a lock, so two checks
never act at once, and it reads the thread and the reactions again before every post.

1. **Choosing:** it goes through the open any-posts, oldest first. For each, it counts
   only the 👀 by accounts in its helper list that are less than T old.
   - It takes the oldest offer by a helper it has not named in this check, and that
     holds no unfinished order. That helper is named by the name its list gives for
     the account.
   - An any-post gets at most one name or one lead's mark, ever. Once it is assigned
     or the lead's, the lead posts nothing more for it.
2. **Working it itself:** with no fresh offer an hour after the any-post, it marks the
   order the lead's, then makes it a task on its own board.
   - It does so only after a read that worked: when GitHub's answer is unknown, it
     waits, and never takes that for "no offer".
3. **Lost answers:** after a post whose answer was lost, it reads again before
   anything else.
4. **A helper that takes no order:** when a named helper has not taken its order an
   hour after it was named, the lead withdraws that order. It posts the one post that
   today's helper already reads as a withdrawal, holding only a start line for that
   helper. Then it posts the order for any helper again.
   - It does this once per order. The second time a named helper does not take it, the
     lead works the order itself, as in point 2.
5. **A taken order that falls silent** (no push for four hours, ADR 0015) is never
   withdrawn by itself: a session may still be on it. It stays one Slack message to
   the Operator, who decides.

### Who is around: the roll call

The roll call is for people. No offer and no choice depends on it, so a stranger who
floods it slows nothing down.

- **The issue:** the lead opens one, its body holding `<!-- tigerharness:roll-call v1 -->`.
  A helper finds it as the newest open issue whose body, by a trusted account, holds
  that line. If strangers flood it past the read limit (below), the lead closes it and
  opens a new one.
- **Each helper's comment:** each helper keeps one comment of its own there, holding
  `<!-- tigerharness:here v1 helper=<name> -->` and one line, such as
  `waiting · last look 18:40 UTC`, `on #121`, or `away until 22:00 UTC`.
  - Times are in UTC only: a public issue should not show a computer's time zone or
    its whole schedule.
- **Who writes it, and when:**
  - `helper wait` writes it when its state changes, and at least once an hour.
  - `take` and `return` write it too, since no wait runs while a session works an
    order.
  - It edits its one comment, which notifies nobody.
  - When the read of the roll call fails, it writes nothing, so it never makes a
    second comment.
- **How the lead reads it:**
  - It reads only the comments of the accounts in its helper list.
  - A helper shown "on #n" is busy, however old the line is.
  - Any other line more than two hours old means the helper is away.
  - When the name in a helper's comment is not the name its list gives for that
    account, the lead tells the Operator: that helper would never see the orders that
    name it.

### The lead's helper list

- **Where it lives:** `~/.config/tigerharness/helpers.json`, on the lead's computer
  only, for example `{"repo": "owner/name", "helpers": {"Sai": 123}}`.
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
  - the helper list;
  - the check, under a lock;
  - the choice, the fallback and the withdrawal of an untaken order;
  - reading the roll call;
  - a T that is at least three of its looks, refusing a shorter one.
- **The skill:** stopping the wait before direct work, and starting it again after.

### Rules, each with a test that fails without it

These come in addition to ADR 0015's rules.

1. An offer counts only from an account in the lead's helper list, on the newest
   any-post of its issue, and only for T after its `created_at`.
2. The lead names the helper its list gives for the account, never a name it read
   anywhere else.
3. An any-post gets at most one name or one lead's mark, ever. A helper is named at
   most once per check, and never while it holds an unfinished order.
4. A helper's wait offers only while free, and removes its offers on each of the ends
   above, before every exit it can catch.
5. The lead works an order itself only after a read that worked, an hour after the
   any-post, or after its second withdrawal.
6. The lead withdraws only orders named and not taken; a taken order that falls silent
   goes to the Operator.
7. Whether an any-post is open is decided by marker lines only; a plain comment changes
   nothing.
8. `any` and `lead` are refused as names wherever a name is read or written, in any
   case.
9. Offers, the lead's choice and the roll call make no model call.

## Costs

- **Tokens:** an offer, the lead's choice and the roll call cost none. Only the session
  that takes the order spends tokens, as in ADR 0015.
- **Calls to GitHub:** per helper look, a few more reads (the reactions of its offers)
  and now and then a write (a reaction, the roll call), far below GitHub's limits.
- **Delay:** an order for any helper waits up to three looks before work starts:
  - one helper look, for the offer;
  - one look of the lead's check, for the choice;
  - one more helper look, to see its order.
  - That is about 25 minutes at the default ten-minute looks.
  - Several orders are handed out in the same rounds: each free helper offers on all
    of them, and the lead names a different helper to each.
  - While the lead's computer is off, no order for any helper is handed out; the lead
    could not work one itself then either.
- **Read limit:** a thread longer than the read limit (900 comments) reads as unknown,
  never as "no work". A stranger can make an order's issue that long. The lead then
  closes that issue, so that a helper named there sees it closed, and posts the order
  again in a new one.

## What this changes in ADR 0015

- **Helpers still never choose from open issues.** They only offer on orders a trusted
  account wrote, and the lead chooses. ADR 0015's rejected option stays rejected.
- **"One name goes with one helper" holds:** every order that gets worked names one
  helper, or the lead.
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
  block orders. Fresh offers say enough.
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
