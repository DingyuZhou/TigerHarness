"""The lead's knock: is a helper there now (ADR 0016)?

A helper writes its line in the roll call once a day, so that line alone
cannot tell a helper that waits from one whose computer went to sleep. The
lead asks only when it needs to know: a :data:`.github.PING_HEAD` line with
the helper's name and the next number, in the roll call's own text. A
helper that waits or works sees it within about five minutes
(:data:`.helper.QUICK_S`), and answers in its own comment there, with that
number. Nothing else becomes public.

A knock not answered yet stays, and is the one a helper answers when its
computer wakes; no new one is made meanwhile. ``helpers status --ask``
asks and ends: a later ``status`` reads the answer. ``helpers send`` waits
for it, holding the record's lock, so a check that comes then leaves its
work for the next.
"""
from __future__ import annotations

import copy
import logging
from typing import Any, Callable, TextIO

from . import version
from .choose import ROLL_BODY, read_roll, takes, unfinished
from .github import (
    OFF_LINE, PAUSED_LINE, PING_HEAD, Unknown, numbered, numbered_mark,
)
from .helper import DEFAULT_PRIORITY, PRIORITIES, QUICK_S, REFUSED, _post
from .lead import (
    NOT_TAKEN_S, SILENT_S, Check, Known, _did, _locked, _seconds, _signed_in, _stamp,
    issue_link, jobs, read_state, when, write_state,
)
from .usage import _ago

log = logging.getLogger("tigerharness.helpers.knock")

#: How long a helper has to answer: until its next look, and two minutes
#: for that look and for the answer to show.
ANSWER_S = QUICK_S + 120.0
#: How often the lead looks for the answer while ``helpers send`` waits.
POLL_S = 30.0
#: A helper heard of within this time is there: longer than the ten
#: minutes between two checks, so an answer still counts at the next.
FRESH_S = 1800.0
#: While a helper works an order, the check asks it once it was last heard
#: of this long ago: with a check each ten minutes, every twenty. So it is
#: longer than ten minutes, and shorter than twenty less :data:`ANSWER_S`:
#: else an answer that came late puts the next question off to thirty.
ORDER_S = 720.0
#: How many minutes the helper of a taken order may leave the lead's
#: question unanswered before the job goes to another, by the order's
#: priority, and at most its waiting time. A named order has no priority
#: and counts as P2.
MOVES_MIN = {"P0": 30, "P1": 75, "P2": 120, "P3": 240}
#: Work that moved within this many minutes is going on; else it is stuck.
STUCK_MIN = 30
#: Two looks further apart than this: the lead was away itself, or could
#: not read the roll call, so the helper's silence starts over.
GAP_S = 2700.0
#: A helper that cannot answer while it works (:func:`_deaf`) is believed
#: this long to work on what its line says.
DEAF_S = 24 * 3600.0
#: How long ``helpers status`` shows an order that was given back.
BACK_S = 7 * 24 * 3600.0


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
    before = {k: copy.deepcopy(data[k]) for k in ("roll", "tell")
              if k in data}  # not the orders: the check holds them
    roll = read_roll(ck, data)
    if roll is None:
        data.pop("tell", None)
        data.update(before)
        raise Unknown("the roll call cannot be read")
    write_state(ck.root, data)
    return roll


def away(ck: Check, data: dict[str, Any], rec: dict[str, Any], h: Known,
         raw: list[dict[str, Any]]) -> int:
    """For a check: how many minutes helper *h*, which took the order
    *rec* (its issue's comments: *raw*), has left the lead's question
    unanswered; 0 when it is there, or that cannot be told. One not heard
    of for :data:`ORDER_S` is asked. Only silence the checks saw counts:
    after a gap (:data:`GAP_S`) it starts over, so an outage of the lead's
    or GitHub's moves no job."""
    try:
        if ck.roll is None:
            ck.go()
            ck.roll = _look(ck, data)
        entry = ck.roll.get(h.name, {})
        asked = _asked(ck, data, h.name, entry)
        # Paused at its usage lines, only its wait answers, in its hours.
        mute = (not entry.get("hears") or _deaf(entry)
                or not h.inside(ck.now) and not entry["line"].startswith(
                    "on #"))
        if mute or asked is None:
            rec.pop("away", None)
            if (not mute and ("at" not in entry
                              or ck.now - _seconds(entry["at"]) >= ORDER_S)):
                # Before it goes out: a question GitHub did not take leaves
                # its answer as unknown as one that stands.
                ck.asked.add(h.name)
                _knock(ck, data, h.name, entry)
            return 0
        ck.asked.add(h.name)
    except Unknown as exc:
        log.info("helpers check: whether %s is there: %s", h.name, exc)
        return 0
    gone = rec.get("away")
    if gone is None or gone["n"] != asked["n"]:
        gone = rec["away"] = {"n": asked["n"], "at": asked["at"],
                              "seen": asked["at"]}
    if ck.now - _seconds(gone["seen"]) > GAP_S:
        gone["at"] = _stamp(ck.now)
    gone["seen"] = _stamp(ck.now)
    # What it wrote in the issue since the question is an answer too.
    since = max([_seconds(gone["at"]), *(
        max(_seconds(c.get("created_at")), _seconds(c.get("updated_at")))
        for c in raw if _post(c).author == h.account)])
    return int(max(ck.now - since, 0) // 60)


def orders(data: dict[str, Any], h: Known, entry: dict[str, Any] | None,
           ) -> tuple[list[tuple[str, dict[str, Any]]], ...]:
    """What helper *h*, whose line in the roll call is *entry*, has in
    hand, and what stands in line behind that, in the order it takes them
    (``helper wait``: the most urgent, then the older issue): each order's
    issue number and record."""
    def turn(order: tuple[str, dict[str, Any]]) -> tuple[int, int]:
        task = data.get("any", {}).get(order[1].get("any"))
        return (PRIORITIES.index(task["priority"]) if task
                else DEFAULT_PRIORITY, int(order[0]))

    seen = entry or {}

    def says(order: tuple[str, dict[str, Any]]) -> bool:
        # A line from before the order went out is about an earlier one in
        # the same issue.
        return ((seen.get("line") == f"on #{order[0]}"
                 or order[0] in seen.get("several", {}).get("hand", {}))
                and ("at" not in seen or _seconds(seen["at"])
                     >= _seconds(order[1]["sent_at"])))

    hand: list[tuple[str, dict[str, Any]]] = []
    line: list[tuple[str, dict[str, Any]]] = []
    for number, rec in sorted(unfinished(data, h), key=turn):
        (hand if "taken" in rec or says((number, rec))
         else line).append((number, rec))
    return hand, line


def line_of(ck: Check, data: dict[str, Any], name: str) -> dict[str, Any]:
    """Helper *name*'s line in the roll call, as this check or the last
    one that read it did."""
    lines = (ck.roll if ck.roll is not None
             else data.get("roll", {}).get("seen", {}))
    return lines.get(name, {})


def full(ck: Check, data: dict[str, Any], name: str, ended: str = "",
         entry: dict[str, Any] | None = None) -> bool:
    """Has helper *name* as many orders in hand as it works at once, so
    that the next stands in line? Or had it, with the one in issue *ended*?
    One that works one order: any at all. The orders of a helper that works
    several count too when the lead did not send them. *entry* is its line
    in the roll call, else the one last read (:func:`line_of`)."""
    h = ck.cfg.named(name)
    if h is None:
        return True
    entry = line_of(ck, data, name) if entry is None else entry
    hand = {number for number, _rec in orders(data, h, entry)[0]} | {
        number for number in entry.get("several", {}).get("hand", {})
        if number not in data["sent"]} | {ended} - {""}
    return len(hand) >= max(takes(entry), 1)


def waiting(ck: Check, data: dict[str, Any]) -> None:
    """For a check: tell the Operator, once and in one message, of a
    helper that gives no sign of life while jobs named for it wait. The
    hour (:data:`.lead.NOT_TAKEN_S`) counts from when a check first saw it
    with a place free (:func:`full`), in its hours; then it is asked whether it is
    there, and its silence is told, or that it answers and takes nothing
    (:func:`_idle`). A job for any helper is not counted: it goes to the
    next by itself. An answer that is unknown is no silence."""
    waits = data.setdefault("waits", {})
    for name in set(waits) - {h.name for h in ck.cfg.helpers}:
        del waits[name]
    try:
        for h in ck.cfg.helpers:
            try:
                _waits(ck, data, h, waits)
            except Unknown as exc:
                log.info("helpers check: whether %s is there: %s", h.name,
                         exc)
    finally:  # out of time too: what was told, and what was tried
        write_state(ck.root, data)


def _waits(ck: Check, data: dict[str, Any], h: Known,
           waits: dict[str, Any]) -> None:
    """:func:`waiting`, for helper *h*."""
    _hand, line = orders(data, h, line_of(ck, data, h.name))
    named = [rec for _number, rec in line if "any" not in rec]
    if not named:
        waits.pop(h.name, None)
        return
    sent = [_seconds(rec["sent_at"]) for rec in named
            if "failing_since" not in rec]
    if not sent:  # taken meanwhile, or not: what was told stands
        return
    note = waits.setdefault(h.name, {})
    works = full(ck, data, h.name)
    if not works and h.inside(ck.now):
        since = max(min(sent), _seconds(note.get("busy", _stamp(0))))
        if ck.now - since < NOT_TAKEN_S:
            return
        if ck.roll is None:
            ck.go()
            ck.roll = _look(ck, data)
    entry = (ck.roll or {}).get(h.name, {})
    works = (works or full(ck, data, h.name, entry=entry) or _deaf(entry)
             and "at" in entry and ck.now - _seconds(entry["at"]) < DEAF_S)
    if works:  # heard of, whatever was told before
        note.pop("told", None)
        note.pop("idle", None)
    if works or not h.inside(ck.now):
        note["busy"] = _stamp(ck.now)
        return
    if "told" in note and "at" in entry and (
            _seconds(entry["at"]) > _seconds(note["told"])):
        # Heard of since: a silence after that is a new one, with an hour
        # of its own.
        del note["told"]
        note["busy"] = entry["at"]
        return
    if entry.get("hears") or "at" in entry and _fresh(ck, entry):
        is_there = there(ck, data, h, entry)
        if is_there:
            _idle(ck, data, h, note, entry["line"], since, len(sent))
        if is_there is not False:
            return
    if "told" in note:
        return
    seen = (f"since {when(ck.now, _seconds(entry['at']))}" if "at" in entry
            else "yet")
    asks = ("Is the computer awake?" if entry.get("hears")
            and entry["line"] != OFF_LINE else "Is it started there?")
    if ck.tell(note, "waiting", f"No sign of your helper {h.name} {seen}, and "
               f"{jobs(len(sent))} there. {asks}"):
        note["told"] = _stamp(ck.now)
        _did(ck, data, f"helper {h.name}: told, silent while "
                       f"{jobs(len(sent))}")


def _idle(ck: Check, data: dict[str, Any], h: Known, note: dict[str, Any],
          line: str, since: float, n: int) -> None:
    """Helper *h* answers, by its *line* in the roll call, and *n* jobs
    named for it wait, with nothing else in its hand since *since*. At its
    usage line it goes on by itself. One that cannot read its plan's usage
    takes nothing until a person starts it right; and one that takes nothing
    for :data:`.lead.SILENT_S` has a trouble it cannot tell. The Operator
    hears of each once, until it works again."""
    if line.startswith(f"{PAUSED_LINE} at "):
        note["busy"] = _stamp(ck.now)
        return
    unread = line.startswith(PAUSED_LINE)
    if "idle" in note or not unread and ck.now - since < SILENT_S:
        return
    text = (f"Your helper {h.name} cannot read how much of its plan is used, "
            f"so it takes no job, and {jobs(n)} there. On that computer, end "
            f"it and start it with `tigerharness helper start`." if unread
            else f"Your helper {h.name} is on, but has taken no job for "
            f"{int((ck.now - since) // 3600)} hours, and {jobs(n)} there. "
            f"Have a look at its session on that computer: it may say why.")
    if ck.tell(note, "idle", text):
        note["idle"] = _stamp(ck.now)
        _did(ck, data, f"helper {h.name}: told, it takes nothing while "
                       f"{jobs(n)}")


def heard(ck: Check, h: Known, number: int) -> float:
    """When the work of helper *h* on the order in issue *number* last
    moved, as its last answer in the roll call this check read says; 0 when
    it says nothing. One that works several tells of each: that another
    moves says nothing of this one."""
    entry = (ck.roll or {}).get(h.name, {})
    moved = (entry["several"]["hand"].get(str(number)) if "several" in entry
             else entry.get("moved"))
    return (_seconds(entry["at"]) - moved * 60
            if moved and "at" in entry else 0.0)


def _wait(ck: Check, data: dict[str, Any], name: str, out: TextIO,
          sleep: Callable[[float], None]) -> dict[str, Any]:
    """Helper *name*'s line in the roll call once it, asked already, has
    answered, or :data:`ANSWER_S` later. One look that fails is no answer,
    and the next goes on; when the last failed, :class:`Unknown`."""
    print(f"Asked {name} whether it is there. Waiting for its answer, up to "
          f"{ANSWER_S / 60:g} minutes ...", file=out, flush=True)
    looks = int(ANSWER_S // POLL_S)
    for left in reversed(range(looks)):
        sleep(POLL_S)
        ck.now += POLL_S
        try:
            entry = _look(ck, data).get(name, {})
        except Unknown:
            if left:
                continue
            raise
        if _asked(ck, data, name, entry) is None:
            break
    return entry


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
        entry = _wait(ck, data, h.name, out, sleep)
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
    said = f"{h.name}: last seen {seen}, {line}. {_places(entry)}"
    if not entry.get("hears"):
        return said + ("Its tigerharness is too old to answer: update it on "
                       "that computer.")
    asked = _asked(ck, data, h.name, entry)
    if asked is None:
        return said + (_working(ck, entry) if _fresh(ck, entry) else
                       "Whether it is on now is not known: --ask asks it.")
    minutes = int((ck.now - _seconds(asked["at"])) // 60)
    if not h.inside(ck.now) and not line.startswith("on #"):
        return said + "Outside its hours: it answers once they begin."
    if _deaf(entry):
        return said + "On Linux it cannot answer while it works."
    if ck.now - _seconds(asked["at"]) < ANSWER_S:
        ago = _ago(max(ck.now - _seconds(asked["at"]), 0))
        return said + (f"Asked {ago}, no answer yet: one takes up to "
                       f"{ANSWER_S / 60:g} minutes.")
    return said + (f"No answer in {minutes} minute(s): its computer is asleep "
                   f"or off, or its helper session ended." + (
                       " Its job moves on if it stays so."
                       if line.startswith("on #") else ""))


def _places(entry: dict[str, Any]) -> str:
    """How many orders a helper that may work several takes and has."""
    said = entry.get("several")
    if said is None:
        return ""
    has = len(said["hand"])
    return (f"It takes {said['takes']} order(s) at once now and has {has}" + (
        f"; its Operator allows {said['most']}"
        if said["takes"] < said["most"] else "") + ". ")


def _working(ck: Check, entry: dict[str, Any]) -> str:
    """Of a helper that is on: is the work of its order, or of each of
    several, going on, or stuck (:func:`_moving`)?"""
    if "several" in entry:
        return " ".join(["On.", *(
            f"#{number}: {_moving(ck, entry, moved)}" for number, moved in
            sorted(entry["several"]["hand"].items(), key=lambda x: int(x[0]))
            if moved)])
    return _moving(ck, entry, entry["moved"]) if "moved" in entry else "On."


def _moving(ck: Check, entry: dict[str, Any], minutes: int) -> str:
    """The helper's last answer said that an order's work moved *minutes*
    before; one too old to tell says neither: the work may
    have moved since, and a helper at work is asked only every 20
    minutes."""
    since = int(max(ck.now - _seconds(entry["at"]), 0) // 60)
    moved = minutes + since
    if minutes >= STUCK_MIN:
        return (f"Stuck: it is on, but its work has not moved for {moved} "
                f"minutes.")
    if moved > STUCK_MIN:
        return (f"Whether its work still moves is not known: {since} "
                f"minute(s) ago it had last moved {minutes} minute(s) "
                f"before. --ask asks it.")
    return f"Working: its work moved in the last {moved} minute(s)."


def _gave_back(ck: Check, data: dict[str, Any], h: Known) -> list[str]:
    """The orders helper *h* gave back within :data:`BACK_S`, whose task
    was not sent out again since. The reason is text from outside: where
    it stands, not what it says."""
    out = {rec["task"] for rec in data["sent"].values()
           if not rec.get("resumed")} | set(data.get("any", {}))
    return [f"{h.name} gave back the order in issue #{b['issue']} "
            f"{_ago(max(ck.now - _seconds(b['at']), 0))} (task {b['task']}). "
            f"Its reason is there: {issue_link(ck.cfg.repo, b['issue'])}"
            for b in data.get("back", [])
            if b["helper"] == h.name and b["task"] not in out
            and ck.now - _seconds(b["at"]) < BACK_S]


def _queue(ck: Check, data: dict[str, Any], h: Known,
           entry: dict[str, Any] | None) -> list[str]:
    """What helper *h* has in hand, and what stands in line behind it
    (:func:`orders`), as the last check saw it."""
    def say(number: str, rec: dict[str, Any], word: str, at: str) -> str:
        if at not in rec:  # no check saw it taken yet: when is not known
            word, at = "sent", "sent_at"
        ago = _ago(max(ck.now - _seconds(rec[at]), 0))
        return f"issue #{number} (task {rec['task']}), {word} {ago}"

    hand, line = orders(data, h, entry)
    behind = hand and full(ck, data, h.name, entry=entry or {})
    return [f"{what}: " + "; ".join(say(n, rec, word, at)
                                    for n, rec in found) + "."
            for what, found, word, at in (
                ("In hand", hand, "taken", "taken"),
                ("In line" + (" behind it" if behind else ""), line, "sent",
                 "sent_at")) if found]


def status(ck: Check, name: str | None, ask: bool, out: TextIO,
           clock: Callable[[], float]) -> int:
    """Show each helper, or helper *name*: when it was last seen, on what,
    whether it is there, what it has in hand and what waits behind that;
    with *ask*, ask it now, for a later ``status`` to show the answer."""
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
        asked = []
        if ask:
            for h in helpers:
                entry = roll.get(h.name, {})
                if (entry.get("hears") and entry["line"] != OFF_LINE
                        and h.inside(ck.now) and not _deaf(entry)):
                    if _asked(ck, data, h.name, entry) is None:
                        _knock(ck, data, h.name, entry)
                    asked.append(h.name)
        looked = version.Project(ck.gh)
        for h in helpers:
            entry = roll.get(h.name)
            print(_describe(ck, data, h, entry), file=out)
            for line in _queue(ck, data, h, entry):
                print(f"  {line}", file=out)
            if entry is not None:
                found = version.runs(looked, ck.cfg.repo, entry)
                print(f"  {version.describe(h.name, found)}", file=out)
                for what, says in (("failed", version.failed),
                                   ("renewed", version.renewed)):
                    said = entry.get(what) and says(looked, h.name, entry)
                    if said:
                        print(f"  {said}", file=out)
            for line in _gave_back(ck, data, h):
                print(f"  {line}", file=out)
        if asked:
            print(f"Asked {', '.join(asked)}. One whose computer is on now "
                  f"answers within {ANSWER_S / 60:g} minutes: `tigerharness "
                  f"helpers status` shows it then.", file=out)
        write_state(ck.root, data)
    return 0
