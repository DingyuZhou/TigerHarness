"""Claude Code's adapter (ADR 0019): the first one, with every answer.

Most of its code still stands in the core. Each answer has its place here
already, a line below or a file beside this one, and its code moves there
step by step.
"""
# no logger: what it calls logs, and raises to its caller.
from __future__ import annotations

from tigerharness.vendors.answers import (
    GUARD_AS_IS, Adapter, Ask, Drive, Found, Helper, Sessions, Setup, Trial,
    found, later, part,
)


def _find() -> Found | None:
    from . import billing

    return found(billing._claude_path())


ADAPTER = Adapter(
    name="claude",
    title="Claude Code",
    plan="Claude",
    find=_find,
    billing=later(f"{__name__}.billing", "billing_check"),
    command=Drive(called="claude -p",
                  words=later(f"{__name__}.command", "words"),
                  start=later(f"{__name__}.command", "start"),
                  read=later(f"{__name__}.command", "read"),
                  program=later("tigerharness.remote_control", "find_claude"),
                  guard_lacks=later(f"{__name__}.command", "guard_lacks")),
    ready=later(f"{__name__}.command", "ready"),
    ended=later(f"{__name__}.events", "ended"),
    session=Sessions(of=later(f"{__name__}.session", "session"),
                     id=later(f"{__name__}.session", "session_id")),
    # The guard's words are Claude Code's own: nothing to translate.
    guard=GUARD_AS_IS,
    setup=Setup(create=later(f"{__name__}.setup", "create"),
                refresh=later(f"{__name__}.setup", "refresh"),
                memory=later(f"{__name__}.setup", "memory"),
                loads=later(f"{__name__}.setup", "loads"),
                hears_stop=later(f"{__name__}.setup", "hears_stop"),
                agent_note=later(f"{__name__}.setup", "agent_note"),
                leftovers=later(f"{__name__}.setup", "leftovers")),
    trial=Trial(uses="two short jobs of under a minute, some 250,000 "
                     "tokens in all, most of them cached",
                start=later(f"{__name__}.trial", "start"),
                plant=later(f"{__name__}.trial", "plant")),
    look=later(f"{__name__}.tool_check", "check"),
    new_tool=later(f"{__name__}.tool_check", "is_new"),
    # guard_seen: not needed. Claude Code skips no hook in silence, and the
    # checks before a drive read what could switch the hooks off.
    ask=Ask(config=later(f"{__name__}.ask", "ask"), runs="claude -p",
            names="claude (also anthropic)",
            reach="claude only reads and searches files in --cwd (and edits "
                  "them with --write): no shell, web or account tools"),
    helper=Helper(
        command=later(f"{__name__}.helper", "command"),
        start_env=later(f"{__name__}.helper", "start_env"),
        session_env=("CLAUDE_PID", "CLAUDE_CODE_SESSION_ID"),
        folder=later(f"{__name__}.helper", "folder"),
        record=later(f"{__name__}.helper", "record"),
        notes=later(f"{__name__}.helper", "notes"),
        settings=".claude/settings.local.json",
        memory="autoMemoryDirectory",
        # The settings file, and the worktrees made for sub-agents.
        ignored=("/.claude/settings.local.json", "/.claude/worktrees/"),
        read=later(f"{__name__}.sandbox", "read"),
        sandbox=later(f"{__name__}.sandbox", "block"),
        merged=later(f"{__name__}.sandbox", "merged"),
        write=later(f"{__name__}.sandbox", "write"),
        gh_folder=later(f"{__name__}.sandbox", "gh_folder"),
        worktree=later(f"{__name__}.helper", "worktree"),
        keeps=later(f"{__name__}.helper", "keeps"),
        kept=later(f"{__name__}.helper", "kept"),
        warnings=later(f"{__name__}.helper", "warnings"),
        sorter=later(f"{__name__}.helper", "sorter"),
    ),
    limits=later(f"{__name__}.limits", "limits"),
    events=later(f"{__name__}.events", "events"),
    cost=later(f"{__name__}.cost", "cost"),
    stop_hook=later("tigerharness.stop_check", "answer"),
    web=part(f"{__name__}.web_check"),
    subagents=part(f"{__name__}.agent_check"),
    phone=part("tigerharness.remote_control"),
    workers=part("tigerharness.worker"),
    board_watch=part(f"{__name__}.board_watch"),
)
