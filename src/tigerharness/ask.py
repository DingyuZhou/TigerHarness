"""``tigerharness ask``: send one prompt to a vendor's CLI and print the answer.

Claude drives the journal; another vendor is *called* when a second view
is worth having, such as an independent review from Codex (ADR 0014).
This is the small helper for that call::

    tigerharness ask codex review.md            # prompt from a file
    git diff main | tigerharness ask codex -    # prompt from stdin
    tigerharness ask claude --model opus --cwd ../repo brief.md

It runs the vendor's own CLI (``codex exec`` or ``claude -p``) through
the :mod:`tigerharness.agent_sdk` backends, in *DIR* (``--cwd``, default
the current directory). The final answer goes to stdout and one line of
cost and token use to stderr, so the answer can be piped or saved.

Read-only unless ``--write``: a Claude session is offered no edit tool
(and runs in plan mode), a Codex one runs in a read-only sandbox. A
reviewer has no reason to change the tree it reviews, and a read-only one
cannot change it by mistake.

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
model and effort apply), and keeps the file tools inside ``--cwd``: a path outside it, or
a link in it that leads out, is refused (2.1.346). The prompt may be such
text too, and one that started with ``/`` ran a built-in command that
needs no tool (``/heapdump`` wrote the environment into ``$HOME``). Now
none runs, and ``ask`` refuses every prompt that starts with ``/`` before
starting anything (exit 2), since claude may take one for a command and
then only say "isn't available". Its ``CLAUDE.md``
does not load either (measured on Claude
Code 2.1.341); the session can still read any file there with its tools.
Codex needs no such flag: it loads a folder's own config, hooks and rules
only once you have marked that folder trusted.

Every Codex call, read-only or not, runs without the ChatGPT account's
connected apps (GitHub writes, deploys), image generation and the web tool,
which Codex 0.154 offers by default: the ``codex_exec`` backend turns them
off on every call (``_TOOLS_OFF_ARGV``), and nothing here turns them back
on. A review that should check a web page gets its text in the prompt.

The call is only worth making on the vendor's subscription, so it
refuses, before starting anything, when the vendor's CLI would bill the
API instead. For Codex: ``OPENAI_API_KEY`` or ``CODEX_API_KEY`` set, or
an API-key login saved in ``$CODEX_HOME/auth.json`` (``~/.codex`` by
default). For Claude: any of the sources
:func:`tigerharness.billing.billing_check` finds, ``claude auth status``
included. The refusal names where the key is and never prints its value.

Exit codes: 0 an answer was printed; 1 the CLI failed, timed out, or
returned no answer; 2 a usage error (a claude prompt that starts with
``/`` too); 3 the billing refusal.
"""

# vendor words left: 40 (ADR 0019)

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any

from tigerharness.agent_sdk import (
    AgentBackend,
    AgentConfig,
    AgentSDKError,
    ErrorEvent,
    RunResult,
    get_backend,
)
from tigerharness import billing
from tigerharness.vendors import VENDOR_BACKENDS, VENDOR_CLIS, normalize_vendor

log = logging.getLogger("tigerharness.ask")

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_BILLING = 3

DEFAULT_TIMEOUT_S = 900

#: The permission modes (Claude Code's vocabulary, which ``codex_exec``
#: maps onto its sandbox) for a read-only and a writing call.
READ_ONLY_MODE = "plan"
WRITE_MODE = "acceptEdits"

#: With one of these set, ``codex exec`` signs in with an API key and
#: bills the OpenAI API, not the ChatGPT subscription.
CODEX_API_KEY_ENV_VARS = ("OPENAI_API_KEY", "CODEX_API_KEY")
#: Moves Codex's own state (``auth.json``) out of ``~/.codex``.
CODEX_HOME_ENV = "CODEX_HOME"
#: The field ``codex login --with-api-key`` saves the key in.
CODEX_AUTH_KEY_FIELD = "OPENAI_API_KEY"
#: Tools a read-only Claude call never gets.
READ_ONLY_DISALLOWED_TOOLS = ("Edit", "Write", "NotebookEdit")
#: The only tools a Claude call is offered (``--tools``): it reads and
#: searches, and with ``--write`` edits too. An allow-list, so a built-in
#: tool Claude Code adds later is not offered either. None that runs or loads more
#: (``Bash``, ``Task``, ``ToolSearch``, ``Skill``), and none of the web's
#: or the account's; no option turns one back on.
CLAUDE_READ_ONLY_TOOLS = ("Read", "Grep", "Glob")
CLAUDE_WRITE_TOOLS = CLAUDE_READ_ONLY_TOOLS + ("Edit", "Write")
#: Every Claude call loads no settings file but the user's, and no MCP
#: server but those it is given (none): never the asked folder's.
#: ``--restricted`` then drops the user's files too, and keeps the file
#: tools inside the working directory: a path outside it, or a link in it
#: that leads out, is refused (Claude Code 2.1.346). A prompt that starts
#: with ``/`` ran a built-in command with no tool at all (``/heapdump``
#: wrote the environment into ``$HOME``, ``/insights`` read every earlier
#: session): ``--disable-slash-commands`` turns them all off.
CLAUDE_ISOLATION_ARGS = {"setting-sources": "user", "strict-mcp-config": None,
                         "restricted": None, "disable-slash-commands": None}

#: Builds the backend for a backend name and a working directory. The
#: default is the agent_sdk registry; tests pass a fake so no real CLI runs.
BackendFactory = Callable[[str, str], AgentBackend]


def _default_factory(backend: str, cwd: str) -> AgentBackend:
    return get_backend(backend, cwd=cwd)


def codex_auth_json() -> Path:
    """Where Codex keeps its login: ``$CODEX_HOME/auth.json``, else
    ``~/.codex/auth.json`` (the home is :mod:`tigerharness.billing`'s, so
    the suite's sandboxed home applies here too)."""
    home = os.environ.get(CODEX_HOME_ENV)
    root = Path(home).expanduser() if home else billing._default_home() / ".codex"
    return root / "auth.json"


def codex_auth_sources(path: Path) -> list[str]:
    """An API-key login saved in Codex's ``auth.json``: a set
    ``OPENAI_API_KEY`` field, or an auth mode naming an API key. Presence
    only, never the key. A file that exists but cannot be read or parsed
    is reported too: it cannot rule a key out."""
    data, why = billing._read_json(path)
    if why:
        return [f"{why}; the Codex login cannot be checked"]
    if not isinstance(data, dict):
        return []
    found = []
    if data.get(CODEX_AUTH_KEY_FIELD):
        found.append(f"{path}: {CODEX_AUTH_KEY_FIELD} (an API-key login)")
    mode = data.get("auth_mode")
    if isinstance(mode, str) and "api" in mode.lower().replace("_", ""):
        found.append(f"{path}: auth_mode {mode!r}")
    return found


def billing_sources(vendor: str, cwd: Path) -> list[str]:
    """Why a *vendor* session started in *cwd* would bill the API, as
    places and variable names; empty when it would use the subscription.
    Values are never included."""
    if vendor == "claude":
        return billing.billing_check(team_dir=cwd).items()
    return [f"environment: {name}" for name in CODEX_API_KEY_ENV_VARS
            if os.environ.get(name)] + codex_auth_sources(codex_auth_json())


def _mode(write: bool) -> str:
    return WRITE_MODE if write else READ_ONLY_MODE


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
    tools = CLAUDE_WRITE_TOOLS if write else CLAUDE_READ_ONLY_TOOLS
    extra: dict[str, Any] = {
        "permission_mode": _mode(write),
        "cli_args": {**CLAUDE_ISOLATION_ARGS, "tools": ",".join(tools)}}
    if not write:
        extra["disallowed_tools"] = list(READ_ONLY_DISALLOWED_TOOLS)
    return extra


def _read_prompt(source: str, stdin: IO[str]) -> str:
    if source == "-":
        return stdin.read()
    return Path(source).read_text(encoding="utf-8")


def _answer_text(output: Any) -> str:
    if output is None:
        return ""
    if isinstance(output, str):
        return output
    return json.dumps(output, ensure_ascii=False, indent=2)


def cost_line(cli: str, mode: str, seconds: float, result: RunResult) -> str:
    """One line for stderr: which CLI, how it ran, and what it cost."""
    parts = [f"ask: {cli}", mode, f"{seconds:.1f}s",
             f"stop={result.stop_reason}"]
    if result.cost_usd is not None:
        parts.append(f"cost ${result.cost_usd:.4f}")
    else:
        parts.append("cost not reported")
    usage = result.usage or {}
    tokens_in = usage.get("input_tokens")
    tokens_out = usage.get("output_tokens")
    if tokens_in is not None or tokens_out is not None:
        parts.append(f"tokens in {tokens_in if tokens_in is not None else '?'}"
                     f" / out {tokens_out if tokens_out is not None else '?'}")
    return ", ".join(parts)


async def _run(
    backend: AgentBackend, cfg: AgentConfig, prompt: str,
) -> tuple[RunResult, list[str]]:
    errors: list[str] = []
    async with backend.run_stream(cfg, prompt) as handle:
        async for event in handle:
            if isinstance(event, ErrorEvent) and event.fatal:
                errors.append(event.message)
        return handle.result, errors


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="tigerharness ask",
        description=(
            "Send one prompt to a vendor's CLI (codex exec or claude -p) and "
            "print its answer: the answer on stdout, cost and tokens on "
            "stderr. Read-only unless --write; codex runs without the "
            "ChatGPT account's apps or a web tool. Exit 0 answered, 1 the CLI "
            "failed or timed out, 2 usage error, 3 refused because the CLI "
            "would bill the API instead of the subscription."
        ),
    )
    p.add_argument(
        "vendor",
        help=("codex (also chatgpt, openai) or claude (also anthropic); "
              "claude only reads and searches files in --cwd (and edits "
              "them with --write): no shell, web or account tools"),
    )
    p.add_argument(
        "prompt_file", nargs="?", default="-", metavar="PROMPT_FILE",
        help="file holding the prompt; '-' or nothing reads stdin",
    )
    p.add_argument("--model", default=None,
                   help="the model id (default: the CLI's own)")
    p.add_argument(
        "--write", action="store_true",
        help="let the session edit files in --cwd (default: read-only)",
    )
    p.add_argument(
        "--timeout", type=float, default=DEFAULT_TIMEOUT_S,
        help=f"seconds before the CLI is stopped (default {DEFAULT_TIMEOUT_S})",
    )
    p.add_argument(
        "--cwd", type=Path, default=None,
        help="directory the session runs in (default: the current one)",
    )
    return p


def main(
    argv: list[str] | None = None,
    *,
    backend_factory: BackendFactory | None = None,
    stdin: IO[str] | None = None,
) -> int:
    # Intermixed, so `ask codex --model M review.md` finds the file: plain
    # parse_args binds the optional PROMPT_FILE as soon as it sees VENDOR.
    args = build_parser().parse_intermixed_args(argv)
    stdin = stdin if stdin is not None else sys.stdin

    try:
        vendor = normalize_vendor(args.vendor, where="ask")
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return EXIT_USAGE
    if vendor is None:
        print("ask: name a vendor: codex or claude", file=sys.stderr)
        return EXIT_USAGE
    cli = VENDOR_CLIS[vendor]

    cwd = (args.cwd or Path.cwd()).resolve()
    if not cwd.is_dir():
        print(f"ask: --cwd is not a directory: {cwd}", file=sys.stderr)
        return EXIT_USAGE
    if args.timeout <= 0:
        print("ask: --timeout must be more than 0 seconds", file=sys.stderr)
        return EXIT_USAGE
    try:
        prompt = _read_prompt(args.prompt_file, stdin)
    except (OSError, UnicodeDecodeError) as exc:
        print(f"ask: cannot read the prompt from {args.prompt_file}: "
              f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if not prompt.strip():
        print("ask: the prompt is empty", file=sys.stderr)
        return EXIT_USAGE
    refusal = slash_refusal(prompt) if vendor == "claude" else ""
    if refusal:
        print(f"ask: {refusal}", file=sys.stderr)
        return EXIT_USAGE

    sources = billing_sources(vendor, cwd)
    if sources:
        print(
            f"ask: refused: a {cli} session in {cwd} would bill the API, not "
            f"the subscription, or the check could not be done. Found: "
            f"{'; '.join(sources)}. Unset it (or fix the file) and run again.",
            file=sys.stderr,
        )
        return EXIT_BILLING

    extra = (locked_extra(args.write) if vendor == "claude"
             else {"permission_mode": _mode(args.write)})
    cfg = AgentConfig(name="ask", model=args.model, extra=extra)
    factory = backend_factory or _default_factory
    label = "may edit files" if args.write else "read-only"
    log.info("ask: %s in %s (%s, timeout %ss)", cli, cwd, label, args.timeout)
    started = time.monotonic()
    try:
        backend = factory(VENDOR_BACKENDS[vendor], str(cwd))
        result, errors = asyncio.run(
            asyncio.wait_for(_run(backend, cfg, prompt), args.timeout)
        )
    except asyncio.TimeoutError:
        print(f"ask: {cli} did not finish within {args.timeout:g}s and was "
              f"stopped", file=sys.stderr)
        return EXIT_FAILED
    except (AgentSDKError, OSError, ValueError) as exc:
        print(f"ask: {cli} could not run: {exc}", file=sys.stderr)
        return EXIT_FAILED
    seconds = time.monotonic() - started

    answer = _answer_text(result.final_output)
    print(cost_line(cli, label, seconds, result), file=sys.stderr)
    if result.stop_reason != "end_turn":
        # Whatever text came back is the CLI's own account of the failure
        # (claude -p puts it in the result); it is not an answer.
        detail = "; ".join(errors) or answer.strip()[:500] or "no detail"
        print(f"ask: {cli} stopped ({result.stop_reason}): {detail}",
              file=sys.stderr)
        return EXIT_FAILED
    if not answer.strip():
        print(f"ask: {cli} finished without an answer", file=sys.stderr)
        return EXIT_FAILED
    sys.stdout.write(answer if answer.endswith("\n") else answer + "\n")
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
