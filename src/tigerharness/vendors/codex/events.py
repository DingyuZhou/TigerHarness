"""What a ``codex exec --json`` run's output says: what the job did
(``events``) and how it ended (``ended``)."""
# no logger: it reads what it is given; the drive feed logs what raises.
from __future__ import annotations

import json
import signal
from typing import Any

from tigerharness.vendors.answers import (
    DONE, FAILED, OUT_OF_PLAN, STOPPED, Ended, Event,
)

#: How Codex says that the plan is used up (0.154): there is no code for it.
_NO_PLAN = ("hit your usage limit", "usage limit has been reached",
            "out of credits")


def _said(output: bytes) -> list[dict[str, Any]]:
    """The events in *output*, which can be cut anywhere."""
    found = []
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(event, dict):
            found.append(event)
    return found


def _closing(said: list[dict[str, Any]]) -> tuple[str, str]:
    """The job's last message, and why its last turn failed ("" for a turn
    that did not)."""
    words = why = ""
    for event in said:
        item, error = event.get("item"), event.get("error")
        if (event.get("type") == "item.completed" and isinstance(item, dict)
                and item.get("type") == "agent_message"):
            words = str(item.get("text") or "").strip()
        elif event.get("type") == "turn.failed":
            why = str(error.get("message") if isinstance(error, dict)
                      else error or "the turn failed").strip()
        elif event.get("type") == "turn.completed":
            why = ""
    return words, why


def events(output: bytes) -> list[Event]:
    """Only the closing summary; for a job that failed, why."""
    words, why = _closing(_said(output))
    return [Event("end", why or words)] if why or words else []


def ended(output: bytes, code: int) -> Ended:
    words, why = _closing(_said(output))
    how = (STOPPED if code in (-signal.SIGTERM, 128 + signal.SIGTERM) else
           OUT_OF_PLAN if any(x in why.lower() for x in _NO_PLAN) else
           DONE if code == 0 and not why else FAILED)
    return Ended(how, why or words)
