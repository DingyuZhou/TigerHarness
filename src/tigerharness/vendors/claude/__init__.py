"""Claude Code's adapter (ADR 0019): the first one, with every answer.

All that is Claude Code's is here, a line below or a file beside this one,
but for what ADR 0019, section 7, names.
"""
# no logger: what it calls logs, and raises to its caller.
from __future__ import annotations

from tigerharness.vendors.answers import (
    GUARD_AS_IS, Adapter, Ask, Drive, Found, Helper, Phone, Sessions, Setup,
    Trial, Workers, found, later, part,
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
                  program=later(f"{__name__}.remote_control", "find_claude"),
                  guard_lacks=later(f"{__name__}.command", "guard_lacks"),
                  takes=later(f"{__name__}.command", "takes")),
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
                hears_tell=later(f"{__name__}.setup", "hears_tell"),
                agent_note=later(f"{__name__}.setup", "agent_note"),
                leftovers=later(f"{__name__}.setup", "leftovers"),
                left=later(f"{__name__}.setup", "left")),
    trial=Trial(uses="three short jobs, under two minutes and some 370,000 "
                     "tokens in all, most of them cached",
                start=later(f"{__name__}.trial", "start"),
                plant=later(f"{__name__}.trial", "plant")),
    look=later(f"{__name__}.tool_check", "check"),
    new_tool=later(f"{__name__}.tool_check", "is_new"),
    # guard_seen: not needed. Claude Code skips no hook in silence, and the
    # checks before a drive read what could switch the hooks off.
    backend=later(f"{__name__}.claude_p", "ClaudePBackend"),
    ask=Ask(config=later(f"{__name__}.ask", "ask"), runs="claude -p",
            names="claude (also anthropic)",
            reach="claude only reads and searches files in --cwd (and edits "
                  "them with --write): no shell, web or account tools"),
    helper=Helper(
        command=later(f"{__name__}.helper", "command"),
        again=later(f"{__name__}.helper", "again"),
        start_env=later(f"{__name__}.helper", "start_env"),
        session_env=("CLAUDE_PID", "CLAUDE_CODE_SESSION_ID"),
        folder=later(f"{__name__}.helper", "folder"),
        folder_env="CLAUDE_CONFIG_DIR",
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
        # Claude Code saves both itself, the effort for each model, so
        # `helper start` has nothing to remember
        # (code.claude.com/docs/en/model-config, read 2026-12-30).
        choice=(
            "One choice is yours: the model this helper works with, and its "
            "effort, how long it thinks. Type both in its session once it is "
            "started, the model first:\n"
            "  /model opus, then /effort high       for a plan with plenty "
            "left\n"
            "  /model sonnet, then /effort medium   for a small plan, or one "
            "that other work needs too\n"
            "Claude Code keeps both for every later session of this login. To "
            "change them, type them again; /model or /effort alone shows what "
            "there is."),
        sorter=later(f"{__name__}.helper", "sorter"),
    ),
    limits=later(f"{__name__}.limits", "limits"),
    events=later(f"{__name__}.events", "events"),
    cost=later(f"{__name__}.cost", "cost"),
    stop_hook=later("tigerharness.stop_check", "answer"),
    notebook=later(f"{__name__}.setup", "notebook"),
    phone=Phone(app="the Claude app",
                main=later(f"{__name__}.remote_control", "main"),
                owned=later(f"{__name__}.remote_control", "owned_units"),
                inside=later(f"{__name__}.remote_control", "_inside"),
                install=later(f"{__name__}.remote_control", "install"),
                refresh=later(f"{__name__}.remote_control", "refresh")),
    workers=Workers(prefix="claude-worker-",  # worker.UNIT_PREFIX
                    main=later(f"{__name__}.worker", "main"),
                    unit=later(f"{__name__}.worker", "unit_name"),
                    owned=later(f"{__name__}.worker", "owned_units"),
                    inside=later(f"{__name__}.worker", "_inside"),
                    open=later(f"{__name__}.worker_check", "open_count"),
                    check=later(f"{__name__}.worker_check", "after_check"),
                    end=later(f"{__name__}.worker_end", "end"),
                    way_out=later(f"{__name__}.worker_end", "way_out")),
    web=part(f"{__name__}.web_check"),
    subagents=part(f"{__name__}.agent_check"),
    board_watch=part(f"{__name__}.board_watch"),
)
