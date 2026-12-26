"""One question to ``claude -p``, with nothing else in reach (``ask``).

Plan mode alone is no wall: it ran any shell line it was handed, and the
web's and the account's tools came with it (Claude Code 2.1.346). So a
Claude call is offered file tools only, by ``--tools``, an allow-list:
``Read``, ``Grep`` and ``Glob``, plus ``Edit`` and ``Write`` with
``--write``. No shell, no helper agents, no tool search or skills, no web
and none of the account's tools, a built-in tool Claude Code adds later
included; no option turns one back on. A reviewer gets the diff in its
prompt, or the files in ``--cwd``. A read-only call also gets
``--disallowedTools Edit,Write,NotebookEdit``.

Every Claude call, read-only or not, gets ``--setting-sources user
--strict-mcp-config --restricted --disable-slash-commands``: the folder
asked about is often a repository somebody else wrote, and its
``.claude/settings.json`` and ``.claude/settings.local.json`` (hooks,
which run as you, permissions, plugins), its MCP servers (``.mcp.json``),
skills and commands are not loaded. ``--restricted`` skips your own
settings files too (``--model`` names the model, else the CLI's default
model and effort apply), and keeps the file tools inside ``--cwd``: a path
outside it, or a link in it that leads out, is refused (2.1.346). The prompt may be such
text too, and one that started with ``/`` ran a built-in command that
needs no tool (``/heapdump`` wrote the environment into ``$HOME``). Now
none runs, and ``ask`` refuses every prompt that starts with ``/`` before
starting anything (exit 2), since claude may take one for a command and
then only say "isn't available". The folder's ``CLAUDE.md`` does not load
either (measured on Claude Code 2.1.341); the session can still read any file there with its tools.
"""
# no logger: it raises to its caller, which logs.
from __future__ import annotations

from typing import Any

from tigerharness.agent_sdk import AgentConfig
from tigerharness.ask import mode
from tigerharness.vendors.answers import AskRefused

#: Tools a read-only Claude call never gets.
READ_ONLY_DISALLOWED_TOOLS = ("Edit", "Write", "NotebookEdit")
#: The only tools a Claude call is offered (``--tools``): it reads and
#: searches, and with ``--write`` edits too. An allow-list, so a built-in
#: tool Claude Code adds later is not offered either. None that runs or
#: loads more (``Bash``, ``Task``, ``ToolSearch``, ``Skill``), and none of the web's
#: or the account's; no option turns one back on.
READ_ONLY_TOOLS = ("Read", "Grep", "Glob")
WRITE_TOOLS = READ_ONLY_TOOLS + ("Edit", "Write")
#: Every Claude call loads no settings file but the user's, and no MCP
#: server but those it is given (none): never the asked folder's.
#: ``--restricted`` then drops the user's files too, and keeps the file
#: tools inside the working directory: a path outside it, or a link in it
#: that leads out, is refused (Claude Code 2.1.346). A prompt that starts
#: with ``/`` ran a built-in command with no tool at all (``/heapdump``
#: wrote the environment into ``$HOME``, ``/insights`` read every earlier
#: session): ``--disable-slash-commands`` turns them all off.
ISOLATION_ARGS = {"setting-sources": "user", "strict-mcp-config": None,
                  "restricted": None, "disable-slash-commands": None}


def slash_refusal(prompt: str) -> str:
    """Why *prompt* is not sent to claude, "" when it is. ``claude -p``
    may take a leading ``/`` for a command (a known name is one, ``/*`` or
    a path is text); with every command off it says "isn't available",
    which would pass for an answer. Every leading ``/`` is refused, so a
    command a later claude adds is covered too. Fixed words: the prompt is
    often somebody else's text."""
    if not prompt.startswith("/"):
        return ""
    return ("the prompt starts with '/', which claude may take for a "
            "command (and runs none here); start it with the question")


def locked_extra(write: bool) -> dict[str, Any]:
    """The backend's options for a claude call that may edit (*write*) or
    only read. The tools go through ``cli_args``, not
    ``AgentConfig.builtin_tools``: the backend adds ``--allowedTools`` for
    those, which approves every tool it names."""
    tools = WRITE_TOOLS if write else READ_ONLY_TOOLS
    extra: dict[str, Any] = {
        "permission_mode": mode(write),
        "cli_args": {**ISOLATION_ARGS, "tools": ",".join(tools)}}
    if not write:
        extra["disallowed_tools"] = list(READ_ONLY_DISALLOWED_TOOLS)
    return extra


def ask(prompt: str, *, write: bool = False,
        model: str | None = None) -> AgentConfig:
    why = slash_refusal(prompt)
    if why:
        raise AskRefused(why)
    return AgentConfig(name="ask", model=model, extra=locked_extra(write))
