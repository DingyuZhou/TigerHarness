"""What a ``claude -p`` run's output says: what the job did (``events``)
and how it ended (``ended``)."""
# no logger: what it calls logs, and raises to its caller.
from __future__ import annotations

import signal

from tigerharness import drive_feed, drive_timer
from tigerharness.vendors.answers import (
    DONE, FAILED, STOPPED, Ended, Event,
)


def events(output: bytes) -> list[Event]:
    """Only the closing summary: a drive runs with ``--output-format
    json``, which prints nothing before the end."""
    said = drive_feed._summary(output)
    return [Event("end", said)] if said else []


def ended(output: bytes, code: int) -> Ended:
    """A run that used the plan up is "failed" here: nothing in the drive
    timer tells the two apart today (the usage line pauses drives before
    that point)."""
    how = (DONE if code == 0 else STOPPED
           if code in (drive_timer.STOPPED_EXIT, -signal.SIGTERM) else FAILED)
    return Ended(how, "".join(e.text for e in events(output)))
