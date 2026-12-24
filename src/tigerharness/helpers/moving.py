"""Moving a helper's files from the old place into the project's folder
(ADR 0018, section 3).

A computer set up before ADR 0018 keeps its one project's trust file,
locks, ``working/`` and ``roll-call.json`` in ``~/.config/tigerharness/``
itself. ``helper setup`` for that project, run in a clone of it, moves
them into the project's folder, by rename, once nothing works with them:
no wait or take holds a lock, no order is in progress with a session
that runs, no watcher runs, no saved copy of the notebook is there.

``working/`` moves first, and a plain file named ``working`` takes its
place at once, so that an older tigerharness that writes there fails
loudly instead of making a new, empty folder. Then ``roll-call.json``
moves, and the trust file last. A file named ``moving`` in the project's
folder says that a move is under way: while it is there, every command
refuses and says to run setup, which finishes it. Nothing is ever moved
over a file that is there already.

``--forget-old`` moves the same files into ``forgotten/`` instead, for a
project whose repository cannot be reached any more; the scan keeps its
private words.
"""

from __future__ import annotations

import contextlib
import logging
import os
from pathlib import Path
from typing import Iterator

from . import notebook as nb
from .github import TooLong, Unknown
from .helper import (
    TAKE_LOCK, Context, LockError, _lease_take, ended, lease_state, leases,
    setup_lock,
)
from .project import MOVING, TRUST

log = logging.getLogger(__name__)

#: What the old place's ``working`` becomes.
PLAIN = ("This folder moved into ~/.config/tigerharness/projects/ (ADR "
         "0018). It is a plain file now, so that an older tigerharness that "
         "writes here fails instead of starting an empty folder.\n")
#: Where ``--forget-old`` puts the old place's files.
FORGOTTEN = "forgotten"
#: The old place's files that move, in this order after ``working/``.
LAST = ("roll-call.json", TRUST)
LOCKS = ("helper.lock", TAKE_LOCK)


@contextlib.contextmanager
def held(root: Path) -> Iterator[bool]:
    """Hold both of the old place's locks for as long as the move runs:
    True when both were free, False when a wait or a take holds one.
    :class:`.helper.LockError` (a refusal) when one is a link, a pipe or
    a file setup may not open, with the other let go."""
    with contextlib.ExitStack() as stack:
        handles = []
        for name in LOCKS:
            handle = setup_lock(root / name)
            if handle is not None:
                stack.enter_context(handle)
            handles.append(handle)
        yield all(h is not None for h in handles)


def _moved(root: Path) -> bool:
    """Has ``working/`` moved, leaving its plain file behind?"""
    path = root / "working"
    return path.is_file() and not path.is_symlink()


def problems(root: Path, into: Path, ctx: Context, anyway: bool,
             locks: bool = True) -> list[str]:
    """Why the old place's files cannot move into *into* now; [] when they
    can. *ctx* reads whether an order ended (the old trust file's
    project); *anyway* lets a lease whose session cannot be told, or
    runs, move along. With *locks*, a lock that is held stops it too."""
    found = []
    if locks:
        with held(root) as free:
            if not free:
                found.append(f"a `tigerharness helper wait` or `take` runs "
                             f"(it holds a lock in {root}): stop the "
                             f"helper's loop first")
    for name in ("working", *LAST):
        old, new = root / name, into / name
        if (old.exists() and not (name == "working" and _moved(root))
                and new.exists()):
            found.append(f"{old} and {new} are both there: remove one")
    working = root / "working"
    if working.is_symlink():
        found.append(f"{working} is a link: put the folder it points to in "
                     f"its place first")
        return found
    if not working.is_dir() or _moved(root):
        return found
    for number, path in leases(working):
        take = _lease_take(path)
        state = lease_state(path, take) if take is not None else "alive"
        if state in ("finished", "dead") or anyway:
            continue
        try:
            done = take is not None and ended(ctx, number, take)
        except TooLong:
            # The project was read, and the order's issue holds more
            # comments than a helper reads: it can go on no more, as
            # holding() judges. A 404 stays unknown here: the project
            # itself may be the one that cannot be reached.
            done = True
        except Unknown:
            done = False  # the project cannot be read: it may go on
        if not done:
            found.append(
                f"issue #{number}'s order is in progress, and the session "
                f"that works it runs, or cannot be told ({path}). Let it "
                f"end; or, once you have checked that no session works it, "
                f"run setup again with --move-anyway")
    for lock in sorted(working.glob("watch-*.lock")):
        try:
            handle = setup_lock(lock)
        except LockError as exc:
            # A link, a pipe or a file nobody may open, which a session
            # made: no watcher holds it.
            found.append(str(exc))
            continue
        if handle is None:
            found.append(f"a watcher runs ({lock}): it ends within a minute "
                         f"of its order's end")
        else:
            handle.close()
    # The one file the notebook's copy is (ADR 0017 part 1, as landed):
    # a link counts too, which `notebook after` refuses rather than reads.
    if os.path.lexists(working / nb.COPY):
        found.append(f"a saved copy of the notebook is in {working}: "
                     f"run `tigerharness helper notebook after` first")
    return found


def move(root: Path, into: Path, marker: bool = True) -> None:
    """Move the old place's files into *into*: ``working/`` first, with
    its plain file left at once, then :data:`LAST`. With *marker*, the
    file :data:`.project.MOVING` says so until the caller removes it.
    Run again after a stop, it finishes; it never moves over a file."""
    into.mkdir(mode=0o700, parents=True, exist_ok=True)
    if marker:
        (into / MOVING).write_text("", encoding="utf-8")
    working = root / "working"
    if working.is_dir() and not working.is_symlink():
        if (into / "working").exists():
            raise FileExistsError(f"{into / 'working'} is there already")
        os.rename(working, into / "working")
        log.info("moved %s into %s", working, into)
    if not working.exists():
        working.write_text(PLAIN, encoding="utf-8")
    for name in LAST:
        old = root / name
        if old.exists():
            if (into / name).exists():
                raise FileExistsError(f"{into / name} is there already")
            os.rename(old, into / name)
            log.info("moved %s into %s", old, into)
