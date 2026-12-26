"""What a Claude Code session used, from its transcripts (``cost``).

Claude Code writes each session's messages, with the tokens each one used,
to a transcript in its config folder: ``projects/<project>/<session>.jsonl``,
and one file per helper under ``projects/<project>/<session>/subagents/``.
Measured on 354 drives of 2026 against the cost Claude Code itself gave at
their end: every one within 5%, 335 within 1%.

Reading stops after :data:`COUNT_S`. What a transcript says is the session's
text, so only numbers and model names of a known shape are taken from it.
"""
from __future__ import annotations

import json
import logging
import os
import stat
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from tigerharness.tool_check import _config
from tigerharness.web_check import _plain

log = logging.getLogger("tigerharness.vendors.claude.cost")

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


def cost(session: str, start: float, end: float) -> dict[str, Any]:
    """What *session* used from *start* to *end*, as ``journal/cost.py``
    keeps it. *session* has the shape of an id: it becomes part of a
    path."""
    late = time.monotonic() + COUNT_S
    said: dict[str, tuple[float, str, dict]] = {}
    seen = partial = False
    for path in _transcripts(session, start):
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
                    "not counted (looked in %s/projects)", session,
                    _config(os.environ))
    if partial:
        log.warning("cost: reading session %s's transcripts took over %g s; "
                    "its cost is counted in part", session, COUNT_S)
    usd, last, turns, unpriced = 0.0, start, 0, set()
    for at, model, usage in said.values():
        if model == SYNTHETIC:
            continue
        turns, last = turns + 1, max(last, at)
        price = dollars(model, usage)
        if price is None:
            unpriced.add(_model(model))
        else:
            usd += price
    if unpriced:
        log.warning("cost: no price for %s: add it to PRICES in "
                    "tigerharness/vendors/claude/cost.py", ", ".join(
                        sorted(map(_shown, unpriced))))
    return {"to": last, "turns": turns, "usd": round(usd, 4),
            "unpriced": sorted({_shown(m) for m in unpriced}),
            "partial": partial}


def _shown(model: object) -> str:
    """*model* when it has the shape of a Claude model's name, else fixed
    words: the transcript is the session's text."""
    plain = _plain(model) and str(model).startswith("claude-")
    return str(model) if plain else "another model"
