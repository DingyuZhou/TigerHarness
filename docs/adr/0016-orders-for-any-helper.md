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

- **Where:** the lead posts it only in an issue the lead opened itself. Under someone
  else's issue, that person could close the issue and so withdraw the order. Its start
  line names `helper=any`; everything else about orders is as in ADR 0015, one order
  per post included.
- **An offer** is the reaction 👀 (`eyes`) on the post that holds the order, by a
  helper's own account.
  - A reaction notifies nobody.
  - GitHub keeps at most one of each kind per account, so a helper cannot offer twice.
  - A reaction cannot come before the post it is on.
  - Removing it withdraws the offer.

The life of an order for any helper:

| State | What shows it on GitHub | Who does it |
|---|---|---|
| open | the order, and no later trusted post in the issue | lead |
| offered | 👀 by a listed helper's account, less than T old | helper |
| assigned | a later post by the lead: the usual order naming one helper | lead |
| the lead's | a later post by the lead: `<!-- tigerharness:taken helper=lead -->` | lead |
| withdrawn | the issue closed, or a newer order in it | lead |

**The helper's part**, all of it in `helper wait`, without its session:

1. It is **free** when all of these hold:
   - it is inside its hours;
   - it holds no taken order without a ready pull request;
   - it has no open offer.
2. A free helper offers on the oldest open order for any helper, then keeps waiting.
3. It withdraws its offer when:
   - its hours end;
   - its session takes other work;
   - the offer is T old (30 minutes to start);
   - the order is no longer open.
4. An offer whose answer was lost counts as made until a read shows otherwise.
5. An order assigned to it is an order like any other, and the loop of ADR 0015 takes
   it from there.

**The lead's part**, in its check (no model, ADR 0015). It runs under a lock, so two
checks never act at once, and it reads the thread again before every post:

1. It counts only the 👀 by accounts in its helper list that are less than T old by
   GitHub's `created_at`. It takes the oldest and names the helper its list gives for
   that account. When an order for that helper already exists in the issue, it posts
   nothing.
2. With no such offer an hour after the order, it marks the order the lead's, and then
   makes it a task on its own board. It does so only after a read that worked: when
   GitHub's answer is unknown, it waits, and never takes that for "no offer".
3. After a post whose answer was lost, it reads again before anything else.
4. When an assigned helper is silent (ADR 0015's rule), the lead first withdraws that
   helper's order: a post that holds only a start line for that helper, which today's
   helper already reads as a withdrawal. Then it posts the order for any helper again,
   once, and tells the Operator in one Slack message.

### Who is around: the roll call

The roll call is for people. No offer and no choice depends on it, so a stranger who
floods it slows nothing down.

- **The issue:** the lead opens one, its body holding `<!-- tigerharness:roll-call v1 -->`.
  A helper finds it as the newest open issue whose body, by a trusted account, holds
  that line. If strangers flood it past the read limit (below), the lead opens a new
  one.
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

### The lead's helper list

- **Where it lives:** `~/.config/tigerharness/helpers.json`, on the lead's computer
  only, for example `{"repo": "owner/name", "helpers": {"Sai": 123}}`.
- **Adding a helper:** `tigerharness helpers add <name> --account <login>` looks up
  the number, shows it, and writes the entry after a yes, as `helper setup` does on a
  helper.
  - It refuses a name that is in the list already, and an account that is in the list
    already.
- **Trust goes by number both ways:**
  - a helper obeys only the posts of its trusted accounts: the lead's orders, the
    lead's mark, withdrawals;
  - the lead counts an offer, a taken mark or a pull request as a helper's only when
    that helper's account made it.
- **Reserved names:** `any` and `lead` are no helper's names, in any case.
  - `helpers add`, `helper setup` and the reading of both files refuse them.
  - Today's helper matches names without case, so one set up as `Any` would take every
    order for any helper.

### What steps 2 and 3 must build

- **The helper:**
  - read orders for any helper, beside those that name it;
  - read the lead's mark and the order that names it;
  - add and remove its reaction;
  - find whether its pull request is ready;
  - write its roll-call comment, with the check for leaks of ADR 0015 (rule 5) before
    every write, as for any post.
- **The lead:**
  - the helper list;
  - the check, under a lock;
  - the choice, the fallback and the withdrawal before a new post;
  - reading the roll call.

### Rules, each with a test that fails without it

These come in addition to ADR 0015's rules.

1. An offer counts only from an account in the lead's helper list, and only for T after
   it was made.
2. The lead names the helper its list gives for the account, never a name it read
   anywhere else.
3. A helper's wait never offers outside its hours, while it holds a taken order without
   a ready pull request, or while it has another open offer. It withdraws its offer on
   each of the ends listed above.
4. An issue holds at most one worked order: the lead never posts its mark where it
   named a helper, nor names a helper where it posted its mark.
5. The lead works an order itself only after a read that worked.
6. The lead withdraws a named order before it posts the order for any helper again; and
   a newer order for any helper withdraws, in step 2's reader, every earlier order in
   its issue.
7. `any` and `lead` are refused as names wherever a name is read or written.
8. Offers, the lead's choice and the roll call make no model call.

## Costs

- **Tokens:** an offer, the lead's choice and the roll call cost none. Only the session
  that takes the order spends tokens, as in ADR 0015.
- **Calls to GitHub:** a few more writes an hour per helper (the roll call, a reaction
  now and then), far below GitHub's limits.
- **Delay:** an order for any helper waits up to one helper look (for the offer), one
  look of the lead's check (for the choice), and one more helper look (to see its
  order) before work starts. That is about 25 minutes at the default ten-minute looks.
  - While the lead's computer is off, no order for any helper is handed out; the lead
    could not work one itself then either.
- **Read limit:** a thread longer than the read limit (900 comments) reads as unknown,
  never as "no work". A stranger can make an order's issue that long. The lead then
  posts the order again in a new issue.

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
2. How long the lead waits for an offer before it works the order itself: an hour to
   start.
3. When a helper counts as away: a line more than two hours old that does not say "on
   #n". Measure.
