"""How many orders of a project a helper works at once (ADR 0018, section
1, item 3): ``tigerharness helper parallel``.

The Operator sets the number on the helper's computer, in a terminal. It
is in the trust file, which the sandbox and the deny rules keep a session
from writing; one until they set it. Each order has a session of its own,
with its own wait, so this module holds the number and what the computer
carries, and nothing of the work: that is in :mod:`.helper`.
"""
from __future__ import annotations

import logging
import os
from dataclasses import replace
from pathlib import Path
from typing import Callable, TextIO

from .github import PARALLEL_MAX, Config, write_config

log = logging.getLogger(__name__)

#: What one order takes of the computer at most: the processes and the
#: memory, in GB, of this project's own tests (the Operator's numbers,
#: 2026-12-30). Another project's may take more or less.
ORDER_CORES = 4
ORDER_GB = 1.5
PAGE = "docs/add-a-computer.md, \"Several orders at once\""


def size(cores: Callable[[], int | None] = os.cpu_count,
         conf: Callable[[str], int] = os.sysconf) -> tuple[int, float]:
    """This computer's cores and its memory in GB; 0 for what it does not
    tell."""
    try:
        memory = conf("SC_PAGE_SIZE") * conf("SC_PHYS_PAGES") / 2 ** 30
    except (OSError, ValueError):
        memory = 0.0
    return cores() or 0, max(memory, 0.0)


def carries(cores: int, memory: float) -> int:
    """How many orders a computer of that size carries, one at least; 0
    when it tells neither."""
    fit = [int(have // each) for have, each in (
        (cores, ORDER_CORES), (memory, ORDER_GB)) if have]
    return max(1, min(fit)) if fit else 0


def fits(parallel: int, cores: int, memory: float) -> list[str]:
    """What a person is told of the computer's size for *parallel* orders
    at once: a warning when it is small for them, never a refusal."""
    room = carries(cores, memory)
    if not room:
        return ["How many cores and how much memory this computer has "
                "cannot be told, so whether it carries that is not known."]
    has = " and ".join([f"{cores} cores"] * bool(cores)
                       + [f"{memory:.1f} GB of memory"] * bool(memory))
    said = [f"This computer has {has}. TigerHarness's own tests take about "
            f"{ORDER_CORES} processes and {ORDER_GB} GB for each order at "
            f"most, so it carries {room} at full speed."]
    if parallel > room:
        said.append(f"Warning: {parallel} is more than that." + (
            " Orders that run their tests at the same time share the cores, "
            "and take longer."
            if 0 < cores < parallel * ORDER_CORES else "") + (
            " The memory may run out, which ends programs in the middle of "
            "their work." if 0 < memory < parallel * ORDER_GB else ""))
    return said


def describe(parallel: int) -> str:
    if parallel == 1:
        return "This helper works one order at a time."
    return (f"This helper works up to {parallel} orders at once, each in a "
            f"session of its own.")


def show(cfg: Config) -> list[str]:
    """``helper parallel``: the number, and what the computer carries."""
    return [f"{describe(cfg.parallel)} `tigerharness helper parallel N` "
            f"changes that.", *fits(cfg.parallel, *size())]


def allow(path: Path, cfg: Config, number: int, out: TextIO) -> int:
    """``helper parallel N``: write the number, and say what it needs."""
    if not 1 <= number <= PARALLEL_MAX:
        print(f"Give a number of orders from 1 to {PARALLEL_MAX}. Nothing "
              f"was written.", file=out)
        return 1
    if number != cfg.parallel:
        write_config(path, replace(cfg, parallel=number))
        log.info("helper parallel: %d", number)
    said = [f"Written: {path}. {describe(number)}"
            if number != cfg.parallel else describe(number),
            *fits(number, *size())]
    if number > 1:
        said.append(f"Open that many sessions of the helper here ({PAGE}): "
                    f"one session alone works one order at a time.")
        if cfg.renew == "yes":
            said.append("While more than one is open, this helper does not "
                        "keep itself current: end all but one now and then, "
                        "or run `tigerharness helper update --all`.")
    if number != cfg.parallel:
        said.append("A wait that runs now keeps the old number until it "
                    "starts again (within two hours, or at once when you "
                    "end its session and start the helper again).")
    print("\n".join(said), file=out)
    return 0
