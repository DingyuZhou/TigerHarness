"""What a task cost: model turns, minutes, and money at API prices.

**Where the numbers come from.** Claude Code writes each session's
messages, with the tokens each one used, to a transcript in its config
folder: ``projects/<project>/<session>.jsonl``, and one file per helper
under ``projects/<project>/<session>/subagents/``. A claim notes the session
and the time; a release adds up what that session and its helpers used
since. That is the same for a drive, for a worker (whose one session works
many tasks, one after the other) and for a chat that works a task. Measured
on 354 drives of 2026 against the cost Claude Code itself gave at their end:
every one within 5%, 335 within 1%.

**What it is not.** Not a bill: a team on a Claude plan pays the plan, and
how much of the plan one task used cannot be measured. Not counted: what
``tigerharness ask`` spent (sessions of their own), a session of another
vendor, and the few words said after the release.

**Kept beside the task,** in :data:`FILE`, not in ``status.json``: older
tigerharness refuses a key it does not know there. The file moves with the
task's folder.

**It never fails or holds up a release.** Every caller in this module's
name catches what goes wrong, logs it and goes on without a cost;
reading stops after :data:`COUNT_S`. A drive can write its task's folder,
and what a transcript says is the session's text, so only numbers and
model names of a known shape are taken from either, and no text of theirs
is ever shown.
"""

# vendor words left: 17 (ADR 0019)
from __future__ import annotations

import json
import logging
import os
import stat
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from tigerharness import usage_guard
from tigerharness.journal.scaffold import _write_atomic
from tigerharness.tool_check import _config
from tigerharness.web_check import _plain

log = logging.getLogger("tigerharness.journal.cost")

#: Beside the task's ``status.json``: ``{"claims": [{"session", "from"}]}``,
#: and once counted ``to``, ``turns``, ``usd``, ``unpriced``, ``partial``.
FILE = "cost.json"
FILE_MAX = 256 * 1024
#: The longest a release reads transcripts, in seconds. A worker's whole day
#: of them (22 MB) takes well under one.
COUNT_S = 5.0
#: Dollars per million tokens: input, output, cache read. Writing the cache
#: costs 1.25 times the input for five minutes and twice it for an hour, on
#: every model. From https://platform.claude.com/docs/en/about-claude/pricing,
#: read 2026-12-25. A model that is not here is named in the cost's text and
#: in the log: add its row.
PRICES: dict[str, tuple[float, float, float]] = {
    "claude-fable-5-2": (8, 40, 0.20),
    "claude-fable-5-1": (10, 50, 0.25),
    "claude-fable-5": (10, 50, 1),
    "claude-opus-5-6": (4, 20, 0.20),
    "claude-opus-5-5": (4, 20, 0.20),
    "claude-opus-5": (5, 25, 0.50),
    "claude-opus-4-8": (5, 25, 0.50),
    "claude-opus-4-7": (5, 25, 0.50),
    "claude-opus-4-6": (5, 25, 0.50),
    "claude-sonnet-5-6": (2, 10, 0.10),
    "claude-sonnet-5-5": (2, 10, 0.10),
    "claude-sonnet-5": (2, 10, 0.20),
    "claude-sonnet-4-6": (3, 15, 0.30),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-haiku-4-5": (1, 5, 0.10),
}
#: A prompt longer than this many tokens costs this many times more.
LONG = {"claude-haiku-5-5": (100_000, 5)}
#: Fast mode's price, against the usual one, and one web search's.
FAST = 2
SEARCH = 0.01
#: What a message Claude Code wrote itself (an API error, say) names.
SYNTHETIC = "<synthetic>"

Claim = dict[str, Any]


# ---------------------------------------------------------------- prices


def _tokens(usage: object, key: str) -> int:
    """The count *key* in *usage*; 0 for anything but a count."""
    n = usage.get(key) if isinstance(usage, dict) else None
    return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 0


def _model(name: str) -> str:
    """*name* as :data:`PRICES` has it: no ``[1m]``, no date at its end."""
    name = name.removesuffix("[1m]")
    base, _, date = name.rpartition("-")
    return base if len(date) == 8 and date.isdigit() else name


def dollars(model: str, usage: object) -> float | None:
    """What one message of *model* costs at API prices, or None when
    :data:`PRICES` does not have the model."""
    model = _model(model)
    if model not in PRICES:
        return None
    fresh, out, read = PRICES[model]
    written = _tokens(usage, "cache_creation_input_tokens")
    split = usage.get("cache_creation") if isinstance(usage, dict) else None
    hour = min(_tokens(split, "ephemeral_1h_input_tokens"), written)
    kept = _tokens(usage, "cache_read_input_tokens")
    new = _tokens(usage, "input_tokens")
    cost = (new * fresh + _tokens(usage, "output_tokens") * out + kept * read
            + (written - hour) * fresh * 1.25 + hour * fresh * 2) / 1e6
    limit, times = LONG.get(model, (0, 1))
    if new + kept + written > limit:
        cost *= times
    if isinstance(usage, dict) and usage.get("speed") == "fast":
        cost *= FAST
    searches = usage.get("server_tool_use") if isinstance(usage, dict) else None
    return cost + _tokens(searches, "web_search_requests") * SEARCH


# ---------------------------------------------------------------- transcripts


def _transcripts(session: str, since: float) -> Iterator[Path]:
    """The transcripts of *session* and its helpers written to since
    *since*."""
    projects = Path(_config(os.environ)) / "projects"
    for main in projects.glob(f"*/{session}.jsonl"):
        for path in (main, *(main.with_suffix("") / "subagents")
                     .rglob("*.jsonl")):
            at = path.lstat()
            if stat.S_ISREG(at.st_mode) and at.st_mtime >= since:
                yield path


def _message(line: bytes) -> tuple[str, float, str, dict] | None:
    """``(id, time, model, usage)`` of the model's message in *line*."""
    if b'"usage"' not in line:
        return None
    try:
        record = json.loads(line)
        if record["type"] != "assistant":
            return None
        said = record["message"]
        return (str(said["id"]),
                datetime.fromisoformat(record["timestamp"]).timestamp(),
                str(said["model"]), said["usage"])
    except (ValueError, KeyError, TypeError, RecursionError):
        return None  # the line being written now, say


def _count(claim: Claim, end: float) -> Claim:
    """*claim*, counted: what its session used from its start to *end*."""
    start, late = claim["from"], time.monotonic() + COUNT_S
    said: dict[str, tuple[float, str, dict]] = {}
    seen = partial = False
    for path in _transcripts(claim["session"], start):
        seen = True
        with open(path, "rb") as fh:
            for line in fh:
                if time.monotonic() > late:
                    partial = True
                    break
                # One message is several lines, the last with its full count;
                # a helper that forked repeats its parent's.
                found = _message(line)
                if found and start <= found[1] <= end:
                    said[found[0]] = found[1:]
    if not seen:
        log.warning("cost: no transcript of session %s, so what it used is "
                    "not counted (looked in %s/projects)", claim["session"],
                    _config(os.environ))
    if partial:
        log.warning("cost: reading session %s's transcripts took over %g s; "
                    "its cost is counted in part", claim["session"], COUNT_S)
    usd, last, turns, unpriced = 0.0, start, 0, set()
    for at, model, usage in said.values():
        if model == SYNTHETIC:
            continue
        turns, last = turns + 1, max(last, at)
        cost = dollars(model, usage)
        if cost is None:
            unpriced.add(_model(model))
        else:
            usd += cost
    if unpriced:
        log.warning("cost: no price for %s: add it to PRICES in "
                    "tigerharness/journal/cost.py", ", ".join(
                        sorted(map(_shown, unpriced))))
    return {"session": claim["session"], "from": start, "to": last,
            "turns": turns, "usd": round(usd, 4),
            "unpriced": sorted({_shown(m) for m in unpriced}),
            "partial": partial}


def _shown(model: object) -> str:
    """*model* when it has the shape of a Claude model's name, else fixed
    words: a file a drive can write says it."""
    plain = _plain(model) and str(model).startswith("claude-")
    return str(model) if plain else "another model"


# ---------------------------------------------------------------- the file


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
    session with no Claude Code id is not counted. Never raises."""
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
