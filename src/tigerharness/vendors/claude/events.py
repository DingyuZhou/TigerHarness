"""What a ``claude -p`` run's output says: what the job did (``events``)
and how it ended (``ended``)."""
# no logger: it reads what it is given; the drive feed logs what raises.
from __future__ import annotations

import json
import signal

from tigerharness.vendors.answers import (
    DONE, FAILED, STOPPED, Ended, Event,
)

#: How ``claude`` exits on a stop signal (SIGTERM, measured).
STOPPED_EXIT = 143


def _summary(output: bytes) -> str:
    """The closing summary in ``claude -p --output-format json``'s output:
    the ``result`` of the last line that has one."""
    for line in reversed(output.splitlines()):
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict) and isinstance(data.get("result"), str):
            return data["result"].strip()
    return ""


def events(output: bytes) -> list[Event]:
    """Only the closing summary: a drive runs with ``--output-format
    json``, which prints nothing before the end."""
    said = _summary(output)
    return [Event("end", said)] if said else []


def ended(output: bytes, code: int) -> Ended:
    """A run that used the plan up is "failed" here: nothing in the drive
    timer tells the two apart today (the usage line pauses drives before
    that point)."""
    how = (DONE if code == 0 else STOPPED
           if code in (STOPPED_EXIT, -signal.SIGTERM) else FAILED)
    return Ended(how, "".join(e.text for e in events(output)))
