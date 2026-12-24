"""The wait that spends no tokens, shared by ``helper wait`` and ``worker
wait`` (the team's ``knowledge/workers-plan.md``, section 4).

A session that waits for work runs a command in the background and ends
its turn: nothing is sent to the model while the command runs. The command
looks for work, naps, and looks again, until there is news for the session
(the command prints it and ends: the session wakes), its time limit comes
(it prints what to do next, and ends), or its session is gone (it ends in
silence: nobody would read it). What it looks for, and the words, are the
caller's; this module is only the naps and the three ends.

The naps are at most :data:`NAP_S` long, so a session that closed is
noticed within a minute, and the time limit is kept to the second.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

#: The longest nap between two looks at whether the session is still there.
NAP_S = 60.0


@dataclass(frozen=True)
class Ended:
    """A look's answer that ends the wait with exit *code*: the look has
    printed its news already."""

    code: int


#: A look: the seconds until the next look, or :class:`Ended`.
Look = Callable[[], "float | Ended"]


def run(look: Look, *, alive: Callable[[], bool], end: float | None,
        at_end: Callable[[], int], clock: Callable[[], float],
        sleep: Callable[[float], None]) -> int | None:
    """Look, nap, and look again while *alive*.

    Each *look* returns how long to nap before the next one, or
    :class:`Ended`, whose code is returned at once. Past *end* (a time on
    *clock*; None: no limit) the wait calls *at_end*, which prints what the
    session does next, and returns its code; a nap never runs past *end*.
    Returns None when the session is gone. The order of the calls (alive,
    the look, the clock, the naps) is part of the contract: the helper's
    tests count the naps."""
    while alive():
        got = look()
        if isinstance(got, Ended):
            return got.code
        if end is not None and clock() >= end:
            return at_end()
        wake_at = clock() + got
        if end is not None:
            wake_at = min(wake_at, end)
        while clock() < wake_at and alive():
            left = wake_at - clock()  # a slow alive() may have used it up
            if left <= 0:
                break
            sleep(min(NAP_S, left))
    return None
