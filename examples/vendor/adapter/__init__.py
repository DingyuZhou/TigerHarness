"""Acme's adapter: the example to copy (``docs/add-a-vendor.md``).

``ADAPTER`` below holds every answer a vendor can give, each with what it is
for. The answers themselves are in the files beside this one; ``later`` loads
one when it is first asked for, so that listing your vendor costs nobody
anything: the journal goes through every adapter at each claim.
"""
# no logger: what it calls logs, and raises to its caller.
from __future__ import annotations

import shutil

from tigerharness.vendors.answers import (
    Adapter, Drive, Found, Guard, Sessions, Setup, Trial, found, later,
)


def _find() -> Found | None:
    # `found` runs `acme --version` and takes the first word that starts
    # with a digit.
    return found(shutil.which("acme"))


ADAPTER = Adapter(
    # The name people write in configs/personas.yaml: the same as in VENDORS.
    name="acme",
    # What the program, and the plan it bills, are called in a sentence.
    title="Acme",
    plan="Acme Pro",

    # -- Needed for anything ------------------------------------------------
    # Is the program here, and which version?
    find=_find,
    # Which login pays? Anything but a clear "the plan" is a no.
    billing=later(f"{__name__}.login", "billing"),
    # How `tigerharness vendor test` starts the tool. Write it early: the
    # test then tells you what works.
    trial=Trial(uses="nothing: Acme is a script",
                start=later(f"{__name__}.trial", "start"),
                plant=later(f"{__name__}.trial", "plant")),

    # -- Needed to run a team -----------------------------------------------
    # The hook call in the guard's words, and the guard's answer in the
    # tool's. Safety code: it translates and never decides.
    guard=Guard(calls=later(f"{__name__}.guard", "calls"),
                answer=later(f"{__name__}.guard", "answer")),
    # How did a job end, and what were its last words?
    ended=later(f"{__name__}.job", "ended"),
    # Which process is one of its sessions, and what is the session's id?
    # The journal asks, to know whether the job that holds a task still runs.
    session=Sessions(of=later(f"{__name__}.session", "session"),
                     id=later(f"{__name__}.session", "session_id")),
    # The command line of a job that runs with nobody watching.
    command=Drive(called="acme run",
                  words=later(f"{__name__}.job", "words"),
                  start=later(f"{__name__}.job", "start"),
                  read=later(f"{__name__}.job", "read"),
                  program=later(f"{__name__}.job", "program"),
                  guard_lacks=later(f"{__name__}.job", "guard_lacks")),
    # What on disk, or in that command, would keep the guard from running?
    ready=later(f"{__name__}.job", "ready"),
    # The files `tigerharness init` writes for this tool in a team's folder.
    setup=Setup(create=later(f"{__name__}.setup", "create"),
                refresh=later(f"{__name__}.setup", "refresh"),
                memory=later(f"{__name__}.setup", "memory"),
                loads=later(f"{__name__}.setup", "loads"),
                hears_stop=later(f"{__name__}.setup", "hears_stop"),
                agent_note=later(f"{__name__}.setup", "agent_note"),
                leftovers=later(f"{__name__}.setup", "leftovers")),

    # -- Only where the tool needs it ---------------------------------------
    # look=, new_tool=: for a tool that gains tools by itself (an account's
    #   apps, an update): start it for a moment and see what it is offered.
    # guard_seen=: for a tool that can skip a hook without a word: proof that
    #   the hook ran in this session.

    # -- Optional: leave out what the tool does not have ---------------------
    # What a running job is doing, from its output so far.
    events=later(f"{__name__}.job", "events"),
    # limits=: how much of the plan is used. Acme cannot say.
    # cost=: a session's tokens and their price.
    # ask=: one question, reading only (`tigerharness ask acme`). It needs
    #   backend= too, the class that starts it: vendors/codex/codex_exec.py.
    # stop_hook=: a hook's answer that tells a running session to stop.
    # notebook=: for a tool that loads a persona's notes by itself, from a
    # folder of the team's, never one under the user's home. Without it a
    # job's prompt names the notebook's folder.
    # helper=, web=, subagents=, phone=, workers=, board_watch=: extras that
    #   only Claude's adapter has so far. Leave them for a later change: the
    #   team goes without, and `tigerharness worker` and `remote-control` say so.
)
