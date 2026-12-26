"""The lead's knock: is a helper there now (ADR 0016)?

A helper writes its line in the roll call once a day, so that line alone
cannot tell a helper that waits from one whose computer went to sleep. The
lead asks only when it needs to know: a :data:`.github.PING_HEAD` line with
the helper's name and the next number, in the roll call's own text. A
helper that waits or works sees it within a minute or two, and answers in
its own comment there, with that number. Nothing else becomes public.

A knock not answered yet stays, and is the one a helper answers when its
computer wakes; no new one is made meanwhile. The commands that ask hold
the record's lock while they wait, so a check that comes then leaves its
work for the next.
"""
from __future__ import annotations

import copy
import logging
from typing import Any, Callable, TextIO

from .choose import ROLL_BODY, read_roll
from .github import OFF_LINE, PING_HEAD, Unknown, numbered, numbered_mark
from .helper import REFUSED
from .lead import (
    Check, Known, _locked, _seconds, _signed_in, _stamp, read_state,
    write_state,
)
from .usage import _ago

log = logging.getLogger("tigerharness.helpers.knock")

#: How long a helper has to answer: it looks each minute.
ANSWER_S = 180.0
#: How often the lead looks for the answer while a command waits for it.
POLL_S = 15.0
#: A helper heard of within this time is there: longer than the ten
#: minutes between two checks, so an answer still counts at the next.
FRESH_S = 1800.0


def _asked(ck: Check, data: dict[str, Any], name: str,
           entry: dict[str, Any]) -> dict[str, Any] | None:
    """The knock helper *name* has not answered: its number, and when the
    lead made it, or first saw it when the record does not say. A line it
    wrote since is an answer too."""
    n = numbered(ck.roll_body, PING_HEAD, name)
    if n is None or n == entry.get("answer"):
        return None
    knocks = data["roll"].setdefault("knocks", {})
    if knocks.get(name, {}).get("n") != n:
        knocks[name] = {"n": n, "at": _stamp(ck.now)}
    at = knocks[name]["at"]
    if "at" in entry and _seconds(entry["at"]) > _seconds(at):
        return None
    return knocks[name]


def _knock(ck: Check, data: dict[str, Any], name: str,
           entry: dict[str, Any]) -> dict[str, Any]:
    """Ask helper *name* now, in the roll call's text, noted first."""
    roll = data["roll"]
    known = {h.name: numbered(ck.roll_body, PING_HEAD, h.name)
             for h in ck.cfg.helpers}
    knocks = roll.setdefault("knocks", {})
    n = 1 + max(known[name] or 0, entry.get("answer", 0),
                knocks.get(name, {}).get("n", 0))
    known[name] = n
    ck.go()
    knocks[name] = {"n": n, "at": _stamp(ck.now)}
    write_state(ck.root, data)
    ck.roll_body = "\n".join([ROLL_BODY, *(
        numbered_mark(PING_HEAD, k, v) for k, v in known.items() if v)])
    ck.gh.call("PATCH", f"/repos/{ck.cfg.repo}/issues/{roll['issue']}",
               body={"body": ck.roll_body})
    log.info("helpers: asked %s whether it is there (%d)", name, n)
    return knocks[name]


def _fresh(ck: Check, entry: dict[str, Any]) -> bool:
    return "at" in entry and ck.now - _seconds(entry["at"]) < FRESH_S


def there(ck: Check, data: dict[str, Any], h: Known,
          entry: dict[str, Any]) -> bool | None:
    """For a check: is helper *h* there, by its line *entry* in the roll
    call: heard of within :data:`FRESH_S`, or it answered the knock the
    last check waited for (``wanted``; :func:`forget`). Not
    (False) when it left a knock unanswered for :data:`ANSWER_S`; None
    when it was asked just now. One too old to answer counts as there, as
    before there was a knock."""
    if not entry.get("hears") or _fresh(ck, entry):
        return True
    asked = _asked(ck, data, h.name, entry)
    if asked is None:
        if data["roll"].get("knocks", {}).get(h.name, {}).get("wanted"):
            return True  # however long this check took to come
        asked = _knock(ck, data, h.name, entry)
    elif ck.now - _seconds(asked["at"]) >= ANSWER_S:
        return False
    asked["wanted"] = _stamp(ck.now)
    return None


def forget(ck: Check, data: dict[str, Any]) -> None:
    """At the end of a check: it waited for the answers the last one
    wanted; one that came is old by the time another needs it."""
    for asked in data.get("roll", {}).get("knocks", {}).values():
        if asked.get("wanted") != _stamp(ck.now):
            asked.pop("wanted", None)


def _look(ck: Check, data: dict[str, Any]) -> dict[str, dict]:
    """The roll call, or :class:`Unknown`. A read that fails here leaves
    the record as it was: the check tells the Operator of its own."""
    before = copy.deepcopy(data)
    roll = read_roll(ck, data)
    if roll is None:
        data.clear()
        data.update(before)
        raise Unknown("the roll call cannot be read")
    write_state(ck.root, data)
    return roll


def _wait(ck: Check, data: dict[str, Any], names: list[str], out: TextIO,
          sleep: Callable[[float], None]) -> dict[str, dict]:
    """The roll call once each of *names*, asked already, has answered, or
    :data:`ANSWER_S` later. One look that fails is no answer, and the
    next goes on; when the last failed, :class:`Unknown`."""
    print(f"Asked {', '.join(names)}. An answer takes up to "
          f"{ANSWER_S / 60:g} minutes ...", file=out, flush=True)
    looks = int(ANSWER_S // POLL_S)
    for left in reversed(range(looks)):
        sleep(POLL_S)
        ck.now += POLL_S
        try:
            roll = _look(ck, data)
        except Unknown:
            if left:
                continue
            raise
        if not any(_asked(ck, data, name, roll.get(name, {}))
                   for name in names):
            break
    return roll


def silent(ck: Check, data: dict[str, Any], h: Known, out: TextIO,
           sleep: Callable[[float], None]) -> str:
    """Why an order for helper *h* would wait: it is off, or was last
    heard of a while ago and does not answer; "" when it is there, or that
    cannot be told (no roll call, a helper too old to answer, one outside
    its hours, one on Linux that works on an order)."""
    if "issue" not in data.get("roll", {}):
        return ""
    try:
        entry = _look(ck, data).get(h.name, {})
        if entry.get("line") == OFF_LINE:
            return f"{h.name} is off: it said so {_when(ck, entry)}"
        if not h.inside(ck.now) or _deaf(entry):
            return ""
        if not entry.get("hears") or _fresh(ck, entry):
            return ""
        # A knock from last night is waited for too: the computer may have
        # woken a moment ago.
        if _asked(ck, data, h.name, entry) is None:
            _knock(ck, data, h.name, entry)
        entry = _wait(ck, data, [h.name], out, sleep).get(h.name, {})
        if _asked(ck, data, h.name, entry) is None:
            return ""
    except Unknown as exc:
        log.info("helpers send: whether %s is there: %s", h.name, exc)
        print(f"Whether {h.name} is there is not known ({exc}): the order "
              f"goes out all the same.", file=out)
        return ""
    return (f"{h.name} does not answer: its computer is asleep or off, or its "
            f"helper session ended (last seen {_when(ck, entry)})")


def _deaf(entry: dict[str, Any]) -> bool:
    """Is this a helper on Linux at work: the watcher that would answer
    ends there with the command that started it (``here v1``)?"""
    return not entry.get("v2") and entry.get("line", "").startswith("on #")


def _when(ck: Check, entry: dict[str, Any]) -> str:
    return (_ago(max(ck.now - _seconds(entry["at"]), 0)) if "at" in entry
            else f"on {entry.get('day', 'an unknown day')}, UTC")


def _describe(ck: Check, data: dict[str, Any], h: Known,
              entry: dict[str, Any] | None) -> str:
    """What is known of helper *h*, in a line."""
    if entry is None:
        return f"{h.name}: never seen in the roll call."
    line, seen = entry["line"], _when(ck, entry)
    if line == OFF_LINE:
        return f"{h.name}: off, it said so {seen}."
    said = f"{h.name}: last seen {seen}, {line}. "
    if not entry.get("hears"):
        return said + ("Its tigerharness is too old to answer: update it on "
                       "that computer.")
    asked = _asked(ck, data, h.name, entry)
    if asked is None:
        return said + ("On." if _fresh(ck, entry) else
                       "Whether it is on now is not known: --ask asks it.")
    minutes = int((ck.now - _seconds(asked["at"])) // 60)
    if not h.inside(ck.now):
        return said + "Outside its hours: it answers once they begin."
    if _deaf(entry):
        return said + "On Linux it cannot answer while it works."
    if ck.now - _seconds(asked["at"]) < ANSWER_S:
        return said + "Asked just now, no answer yet."
    return said + (f"No answer in {minutes} minute(s): its computer is asleep "
                   f"or off, or its helper session ended.")


def status(ck: Check, name: str | None, ask: bool, out: TextIO,
           clock: Callable[[], float],
           sleep: Callable[[float], None]) -> int:
    """Show each helper, or helper *name*: when it was last seen, on what,
    and whether it is there; with *ask*, ask first, and wait for the
    answers."""
    helpers = [h for h in ck.cfg.helpers
               if name is None or h is ck.cfg.named(name)]
    if not helpers:
        print("No helper is in the list." if name is None else
              f"No helper {name!r} in the list.", file=out)
        return REFUSED
    with _locked(ck.root):
        ck.now = clock()  # the lock may have been waited for
        data = read_state(ck.root)
        if "issue" not in data.get("roll", {}):
            print("There is no roll call yet: the team's next check opens it, "
                  "and each helper writes its line there within minutes.",
                  file=out)
            return REFUSED
        ck.lead_id, ck.lead_login = _signed_in(ck.gh)
        roll = _look(ck, data)
        if ask:
            waited = []
            for h in helpers:
                entry = roll.get(h.name, {})
                if (entry.get("hears") and entry["line"] != OFF_LINE
                        and h.inside(ck.now) and not _deaf(entry)):
                    if _asked(ck, data, h.name, entry) is None:
                        _knock(ck, data, h.name, entry)
                    waited.append(h.name)
            if waited:
                roll = _wait(ck, data, waited, out, sleep)
        for h in helpers:
            print(_describe(ck, data, h, roll.get(h.name)), file=out)
        write_state(ck.root, data)
    return 0
