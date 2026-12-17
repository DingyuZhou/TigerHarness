# ADR 0016 — Orders for any helper, and who is available

- Status: proposed; amends [ADR 0015](0015-several-computers-through-github.md)
- Date: 2026-12-17
- Deciders: Operator (direction, 2026-12-17: an order any free helper can do, and the
  lead does it itself when no helper can), helper Sai (this proposal)

## In short

A work order can be for any helper: `helper=any`. A helper that is free offers to do
it, without waking its session. The lead picks one offer and posts the usual order
naming that helper. When nobody offers within an hour, the lead works the order on
its own board. To show who is around, each helper keeps one comment up to date in a
**roll call** issue.

## Context

- ADR 0015 names one helper in each order. The lead cannot tell which helper is
  there right now: a computer can be off, outside its hours (`helper schedule`), or
  busy with another order.
- Many orders need no particular computer.
- ADR 0015 rejected "helpers choosing from open issues": two could take one issue,
  and a stranger's issue would be one step from running.
- "The first helper to post a taken mark wins" has the same collision. It is also
  open to strangers: a helper knows only its trusted accounts, not the other
  helpers'. So a stranger's fake taken mark would look like any other helper's, and
  could block an order.

## Decision

### Who is around: the roll call

- The lead opens one issue, the **roll call**. Its body holds
  `<!-- tigerharness:roll-call v1 -->`, and it stays open. A helper finds it as the
  open issue whose body, by a trusted account, holds that line.
- Each helper keeps one comment of its own there. The comment holds
  `<!-- tigerharness:here v1 helper=<name> -->` and one line, for example
  `waiting · last look 18:40 UTC · hours: fri,sat 22:00-24:00 (UTC-8)`, or
  `on #121`. The hours are the helper's local time, so the line gives its offset.
- `helper wait` writes that comment when its state changes, and at least once an
  hour, without its session. It edits the one comment, which notifies nobody.
- The lead reads only the comments of the accounts in its helper list (below).
- What the comment shows:
  - A helper is away when it is outside its hours, or when its comment is more
    than two hours old.
  - A helper with a taken order and no pull request yet is busy.
- The Operator can read the roll call on a phone like any issue.

### An order for any helper

1. The lead posts an order whose start line names `helper=any`. Everything else
   about orders is as in ADR 0015.
2. A helper is **free** when it is inside its hours, holds no taken order without a
   pull request, and has no open offer. A free helper's wait posts an **offer**
   under the order, `<!-- tigerharness:offer v1 helper=<name> -->`, and keeps
   waiting. It does not wake its session, so an offer costs no tokens. It makes one
   offer at a time, so it is never chosen twice at once.
3. The lead's check (no model, ADR 0015) takes the first offer in the thread from an
   account in its helper list. It then posts a usual order naming that helper, with
   the same text. From there it is ADR 0015's loop: the chosen helper's wait sees an
   order for it, and its session takes it.
4. A helper whose offer was not chosen sees an order for another helper, or the
   issue closed. Its offer is then over, and it is free again.
5. With no offer within an hour, the lead's check posts
   `<!-- tigerharness:taken helper=lead -->` and makes the order a task on the
   lead's own board, which the drive timer works. A later offer is then ignored.
6. A chosen helper that does not take its order in time falls under ADR 0015's rule
   for silence: one Slack message to the Operator. The lead may then post the order
   for any helper again. That newer order withdraws every earlier order in the issue,
   the one that named a helper too. Today's helper code reads only orders that name
   it, so it would still take that one: this needs the change of rule 6 below.

### The lead's helper list

- The list lives in `~/.config/tigerharness/helpers.json`, on the lead's computer
  only. An example:
  `{"repo": "owner/name", "roll_call": 123, "helpers": {"Sai": 370079243}}`.
- `tigerharness helpers add <name> --account <login>` looks up the account's number,
  shows it, and writes the entry after a yes, as `helper setup` does on a helper.
- Trust goes by number both ways:
  - a helper obeys only the orders of the lead's account;
  - the lead counts an offer, a taken mark or a pull request as a helper's only when
    that helper's account wrote it.
- `any` and `lead` are no helper's names. `helpers add` and `helper setup` both
  refuse them.

### Rules, each with a test that fails without it

These come in addition to ADR 0015's rules.

1. An offer counts only from an account in the lead's helper list. An offer posted
   before the order does not count.
2. A helper's wait never offers outside its hours, while it holds a taken order
   without a pull request, or while it has another open offer.
3. The lead names at most one helper per order for any helper, and only a helper
   that offered.
4. An order for any helper that the lead works itself is marked taken by `lead`
   first, so that no later choice can name a helper.
5. Offers, the lead's choice and the roll call make no model call.
6. A newer order for any helper withdraws every earlier order in its issue, whichever
   helper the earlier one named.

## Costs

- **Tokens:** an offer, the lead's choice and the roll call cost none. Only the
  session that takes the order spends tokens, as in ADR 0015.
- **Calls to GitHub:** a few more writes an hour per helper: the roll-call edit, and
  an offer now and then. This is far below GitHub's limits for writes.
- **Delay:** an order for any helper waits up to one helper look and one look of the
  lead's check before its work starts. While the lead's computer is off, no order for
  any helper is handed out, and the lead could not work one itself then either.

## What this changes in ADR 0015

- **Helpers still never choose from open issues.** They only offer on orders a trusted
  account wrote, and the lead chooses. ADR 0015's rejected option stays rejected.
- **"One name goes with one helper" holds:** every order that gets worked names one
  helper, or the lead.
- **Build order:**
  - a helper's offer and its roll-call comment join step 2;
  - the lead's choice and its helper list join step 3.

## Not chosen

- **The first taken mark wins:** a collision between two helpers, and strangers can
  block an order (see Context).
- **A file in each helper's fork, or a gist, as the sign of life:** the lead would
  have to know each place. The roll call is one read, and the Operator sees it too.
- **Presence through the vendor's sessions:** tied to one account and to Remote
  Control, as ADR 0015 says.
- **Orders that name a few helpers (`helper=Sai,Rukawa`):** later, if one is needed.

## Open questions

1. How long the lead waits for an offer before it works the order itself. Start with
   an hour, then measure.
2. When a helper counts as away inside its hours: two hours without a roll-call
   write, to start. Measure.
3. Whether the roll call should also list the orders each helper finished today.
