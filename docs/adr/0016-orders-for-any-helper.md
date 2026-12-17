# ADR 0016 — Orders for any helper: the lead chooses

- Status: proposed; amends [ADR 0015](0015-several-computers-through-github.md)
- Date: 2026-12-17
- Deciders: Operator (direction, 2026-12-17: an order any free helper can do, the lead
  doing it itself when no helper can; and, after five reviews of a first draft, "the
  lead chooses" over offers), helper Sai (this proposal)

## In short

An order that any helper can do stays a task on the lead's board, marked **for any
helper**. The lead's check picks a helper that should be free and sends it the usual
named order of ADR 0015. When that helper does not take it within an hour, the lead
withdraws it and tries the next helper, or works the order itself. GitHub only ever
sees orders that name one helper, so helpers read nothing new. The only new thing a
helper does is keep one line in a **roll call** issue, so the lead can tell who is
around.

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

A task is **held** while an order for it names a helper and is not finished, while it
is with the Operator, or while the lead works it. The lead's check runs without a
model, under a lock (one check at a time). For each task for any helper that is not
held, the most urgent first and the older first among equals:

1. **Pick a helper** from the lead's list (below). It must be:
   - inside its hours;
   - named in no unfinished order, by anyone trusted;
   - not tried for this task before;
   - seen in the roll call today or yesterday.

   An order is **unfinished** until it is returned, its pull request is ready or
   closed, its issue is closed, or it is withdrawn. The lead counts the posts it noted
   in this check too, since GitHub's lists may not show them yet: one check never names
   a helper twice.
2. **Send it the order:** the usual named order of ADR 0015, in an issue the lead
   opened for this task. The text and the issue's title come from the task, written
   for the public, as for `helpers send --order` in ADR 0015. The lead notes the post
   in the task before it posts, and checks it for tokens and private words first, as
   rule 5 of ADR 0015 asks of every post.
3. **Not taken within an hour:** the lead withdraws the order. It posts the one post
   that today's helper already reads as a withdrawal, holding only a start line for that
   helper.
   - A helper can still take the order around the time the withdrawal lands: its
     `take` may have read the thread a moment before. So at the next check the lead
     reads the thread again.
   - When that helper has a taken mark after its order, before or after the
     withdrawal, with no return after it, someone may be working. The order goes to
     the Operator, and no one gets the task, the lead included.
   - Otherwise the helper counts as tried, and the lead goes back to step 1.
   - The lead counts a taken or returned mark only from the account its list gives
     that helper: a stranger's fake mark changes nothing.
4. **Returned:** the helper counts as tried, and the lead goes back to step 1.
5. **No helper to pick:** the lead works the task itself, on its own board, where the
   task already is. When an issue was opened for it, a plain comment says so.
6. **Taken, and silent too long** (ADR 0015's rule): one Slack message to the Operator,
   who decides. A taken order is never given to another helper by itself, since a
   session may still be on it.

**Lost answers and unknown reads:**
- A post whose answer was lost is noted as maybe made. At the next check, a read that
  worked tells:
  - shown, it was made;
  - not shown, it was not made, and the lead posts it once more.
  - A check is ten minutes apart, and GitHub's lists lag by seconds.
- While a post is in doubt, the lead posts nothing else in that issue.
- An answer that is unknown never counts as "free", "not taken" or "returned": the lead
  waits for a read that works.
- An issue past the read limit (900 comments or more) goes to the Operator.

### Who is around: the roll call

- **The issue:** the lead opens one, its body holding
  `<!-- tigerharness:roll-call v1 -->`. The helpers and the lead both find it as the
  newest open issue whose body, by a trusted account, holds that line.
- **Each helper's comment:** each helper keeps one comment of its own there, holding
  `<!-- tigerharness:here v1 helper=<name> -->` and `waiting · <UTC day>` or
  `on #<n> · <UTC day>`.
  - `helper wait` writes it once a day; `take` and `return` write it when they run.
  - It edits its one comment, which notifies nobody.
  - When the read of the roll call fails, it writes nothing, so it never makes a second
    comment.
- **How the lead reads it:**
  - It reads only the comments of the accounts in its list.
  - It keeps the last one it could read for each helper.
  - **When it cannot be read** (a flood past the read limit, or answers that stay
    unknown), the lead picks by hours alone, as if every listed helper had been seen,
    and tells the Operator in one Slack message. After a flood it closes that roll call
    and opens a new one, which the helpers then find as the newest. So a flood never
    steers the choice: at worst the lead tries a helper that is away and waits its
    hour.
  - A comment whose name differs from the list's for that account is shown to the
    Operator: that helper would never see the orders that name it.
- **It is public:** like every comment, pull request and push of a helper, the times of
  its edits show roughly when that computer is on. See the open questions.

### The lead's helper list

- **Where it lives:** `~/.config/tigerharness/helpers.json`, on the lead's computer
  only, for example
  `{"repo": "owner/name", "trusted_ids": [456], "private_words": [], "helpers": {"Sai": {"account": 123, "zone": "America/Los_Angeles", "hours": ["fri,sat 22:00-24:00"]}}}`.
  - `trusted_ids` are the accounts whose posts count, as for the helpers.
  - `private_words` are checked before every post of the lead's, as on a helper.
  - The `hours` of each helper, and the time zone they are in, stay on the lead's
    computer, so they are not published. The Operator keeps them the same as that
    helper's `helper schedule`.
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
3. A taken mark of the named helper after its order, with no return after it, sends
   the order to the Operator, whether it comes before or after a withdrawal: no one
   gets the task then, the lead included. Only marks by the account the list gives
   that helper count.
4. The lead picks only a listed helper that is inside its hours (in its own time
   zone), is named in no unfinished order, was not tried for this task, and was seen
   in the roll call today or yesterday; while the roll call cannot be read, by its hours
   alone. Within one check it names a helper at most once, counting the posts it noted.
5. The lead notes each post before it posts. A post in doubt is posted again only
   after a read that worked does not show it, and nothing else is posted in that issue
   meanwhile.
6. An unknown answer never counts as free, not taken or returned.
7. The lead works an order itself only when no helper can be picked; then that order is
   its own, and no helper gets it later.
8. Tasks for any helper go out most urgent first, the older first among equals.
9. Choosing, withdrawing and the roll call make no model call.

## Costs

- **Tokens:** choosing costs none. Only the session that takes the order spends tokens,
  as in ADR 0015.
- **Calls to GitHub:** for each helper, one roll-call write a day, and one when it
  takes or returns an order.
- **Delay:**
  - When the first helper picked is around, work starts within one look of the lead's
    check and one look of that helper: up to 20 minutes at the default ten-minute
    looks.
  - Each helper that is away when picked adds the hour the lead waits for it.

## What this changes in ADR 0015

- **The helper's side:** nothing but the roll-call comment. It reads the same orders,
  and the step-1 code already reads the withdrawal.
- **The lead's side:** tasks for any helper, the choice and the helper list join step 3.
- **The roll call:** the helper's roll-call comment joins step 2.
- **"GitHub is the only record" gets one exception:** the lead's board holds its tasks
  for any helper and its notes of its own posts. Who holds a named order is still read
  from GitHub.
- **The board's new fields** (a task for any helper, the notes of posts) take
  `AGENTS.md`'s two steps: first a reader that accepts them, released; later the
  writer.

## Not chosen

- **Offers by the helpers (the first draft):**
  - the lead picked from 👀 reactions that free helpers added to an order for "any";
  - two computers deciding about one order took twelve rules;
  - five reviews still found ways to two workers or none.
- **The first taken mark wins:** two helpers collide, and a helper cannot tell a
  stranger's fake mark from another helper's.
- **The roll call alone deciding:** a stranger who floods it would steer the choice.
  Here the lead keeps the last good read, and a wrong guess costs an hour, not an order.
- **Helpers choosing from open issues:** rejected in ADR 0015, still rejected.

## Open questions

1. How long the lead waits for a named helper to take its order: an hour to start.
   Then measure.
2. In which order to try free helpers: the order of the list, or the one idle
   longest.

The Operator chose to keep the roll call (2026-12-17), knowing that the times of its
edits show roughly when a helper is on.
