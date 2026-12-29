"""What a task cost: model turns, minutes, and money at API prices.

**Where the numbers come from.** A claim notes the session and the time; a
release has the vendor's adapter (its answer ``cost``, ADR 0019) add up what
that session and its helpers used since. That is the same for a drive, for a
worker (whose one session works many tasks, one after the other) and for a
chat that works a task.

**What it is not.** Not a bill: a team on a plan pays the plan, and how much
of the plan one task used cannot be measured. Not counted: what
``tigerharness ask`` spent (sessions of their own), a session of a vendor
whose adapter cannot count, and the few words said after the release.

**Kept beside the task,** in :data:`FILE`, not in ``status.json``: older
tigerharness refuses a key it does not know there. The file moves with the
task's folder.

**It never fails or holds up a release.** Every caller in this module's
name catches what goes wrong, logs it and goes on without a cost;
an adapter stops counting after a few seconds. A drive can write its task's
folder, so only numbers and model names of a known shape are taken from it,
and no text of it is ever shown.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from tigerharness import shims, usage_guard, vendors
from tigerharness.journal.scaffold import _write_atomic

log = logging.getLogger("tigerharness.journal.cost")

#: Beside the task's ``status.json``: ``{"claims": [{"session", "from"}]}``,
#: and once counted ``to``, ``turns``, ``usd``, ``unpriced``, ``partial``.
FILE = "cost.json"
FILE_MAX = 256 * 1024

Claim = dict[str, Any]


# ---------------------------------------------------------------- counting


def _count(claim: Claim, end: float) -> Claim:
    """*claim*, counted: what its session used from its start to *end*. The
    claim names no vendor, and a session's id is one vendor's alone: each
    that can count is asked, until one knows of a turn."""
    said: Claim = {"to": claim["from"], "turns": 0, "usd": 0.0,
                   "unpriced": [], "partial": False}
    for name in vendors.VENDORS:
        used = shims.answer(vendors.adapter(name), "cost")
        if used is not None:
            said = used(claim["session"], claim["from"], end)
            if said["turns"]:
                break
    return {"session": claim["session"], "from": claim["from"], **said}


# ---------------------------------------------------------------- the file


def _plain(word: object) -> bool:
    """Whether *word* can be a session's id: letters, digits, ``-`` and
    ``_``, nothing else (it becomes part of a path)."""
    return (isinstance(word, str) and 0 < len(word) <= 128
            and all(c.isascii() and (c.isalnum() or c in "-_") for c in word))


def _shown(model: object) -> str:
    """*model* when it can be a model's name (``name-1-2.5``), else fixed
    words: a file a drive can write says it."""
    plain = (isinstance(model, str) and "-" in model
             and _plain(model.replace(".", "-")))
    return str(model) if plain else "another model"


def _number(value: object) -> bool:
    """Whether *value* is a time or a count, small enough to add up (NaN
    and infinity fail the bounds)."""
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and 0 <= value < 1e12)


def _claims(folder: Path) -> list[Claim]:
    """The claims in *folder*'s :data:`FILE`, those of the right shape;
    none when there is no file."""
    try:
        data = usage_guard._json_object(
            usage_guard._read_small(folder / FILE, FILE_MAX))
    except FileNotFoundError:
        return []
    listed = data.get("claims")
    claims = []
    for claim in listed if isinstance(listed, list) else []:
        if not (isinstance(claim, dict) and _plain(claim.get("session"))
                and _number(claim.get("from"))):
            continue
        kept = {"session": claim["session"], "from": claim["from"]}
        if all(_number(claim.get(k)) for k in ("to", "turns", "usd")):
            unpriced = claim.get("unpriced")
            kept |= {"to": claim["to"], "turns": claim["turns"],
                     "usd": claim["usd"], "partial": claim.get("partial") is True,
                     "unpriced": [_shown(m) for m in unpriced]
                     if isinstance(unpriced, list) else []}
        claims.append(kept)
    return claims


def note_claim(folder: Path, session: str | None, now: float) -> None:
    """A session has claimed the task in *folder*: count from *now*. A
    session with no id is not counted. Never raises."""
    if not _plain(session):
        return
    try:
        save(folder, [*_claims(folder), {"session": session, "from": now}])
    except Exception as exc:
        log.warning("cost: cannot note the claim, so it is not counted: %s",
                    type(exc).__name__)


def count(folder: Path, now: float) -> list[Claim]:
    """The claims of the task in *folder*, each counted: one that is not
    yet, up to the next claim or *now*. Changes nothing (:func:`save`
    does). Never raises."""
    try:
        claims = _claims(folder)
        ends = [c["from"] for c in claims[1:]] + [now]
        return [c if "to" in c else _count(c, end)
                for c, end in zip(claims, ends)]
    except Exception as exc:
        log.warning("cost: cannot count %s's cost: %s", folder.name,
                    type(exc).__name__)
        return []


def save(folder: Path, claims: list[Claim]) -> None:
    """Write *claims* as *folder*'s :data:`FILE`; raises OSError."""
    _write_atomic(folder / FILE, json.dumps({"claims": claims}, indent=1) + "\n")


# ---------------------------------------------------------------- words


def took(seconds: float) -> str:
    """*seconds*, for a person."""
    minutes = max(round(seconds / 60), 1)
    return (f"{minutes} min" if minutes < 60
            else f"{minutes // 60} h {minutes % 60:02d} min")


def usd(claims: list[Claim]) -> float:
    """What *claims* cost in all, at API prices."""
    return sum(c["usd"] for c in claims)


def text(claims: list[Claim], sessions: int = 0) -> str:
    """What *claims* (:func:`count`) come to, in one line; "" for none.
    *sessions* is how often the task was claimed: some of those may have
    left no claim to count."""
    if not claims:
        return ""
    turns = sum(c["turns"] for c in claims)
    if not turns:
        return "not known (no record of the session's work was found)"
    least = "at least " if sessions > len(claims) or any(
        c["partial"] or not c["turns"] for c in claims) else "about "
    unpriced = sorted({m for c in claims for m in c["unpriced"]})
    without = (f", without {', '.join(unpriced)}, whose price tigerharness "
               f"does not know yet" if unpriced else "")
    return (f"{least}${usd(claims):.2f} at API prices, not a bill{without}; "
            f"{turns} model turn{'' if turns == 1 else 's'} in "
            f"{took(sum(c['to'] - c['from'] for c in claims))}")
