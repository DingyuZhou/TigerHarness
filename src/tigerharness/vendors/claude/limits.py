"""How far the Claude plan is used (``limits``), as Claude Code itself says
through its own sign-in. The answer's shape is not a published interface:
any surprise in it raises, and the core takes it for a failed reading."""
# no logger: it raises to its caller, which logs.
from __future__ import annotations

import json
import math
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tigerharness.usage_guard import Limit, usage_file
from tigerharness.vendors.answers import NotRead
from tigerharness.vendors.claude import billing

#: How long ``claude`` may take to answer.
ASK_TIMEOUT_S = 20.0
#: Asks ``claude`` for the plan usage and nothing else. Without
#: ``skip_behaviors`` it would scan a week of local transcripts too. No
#: settings and no MCP servers of the folder it runs in: a job behind a wall
#: may write there, and ``claude -p`` ran the hook and the ``apiKeyHelper``
#: that a ``.claude/settings.json`` there named (2.1.346).
ASK_ARGS = ("-p", "--input-format", "stream-json",
            "--output-format", "stream-json", "--verbose",
            "--setting-sources", "user", "--strict-mcp-config")
ASK_REQUEST = {"type": "control_request", "request_id": "usage", "request": {
    "subtype": "get_usage", "skip_behaviors": True}}
#: The limits that count, as Claude Code names them and as the core does
#: (``usage_guard.NAMES``).
LIMITS = (("five_hour", "5-hour"), ("seven_day", "weekly"))


def _run_claude(argv: list[str], cwd: Path, request: str,
                timeout: float) -> "subprocess.CompletedProcess[str]":
    """The real runner. A function, so the suite replaces it
    (``tests/conftest.py``); tests never run a real ``claude``."""
    return subprocess.run(argv, cwd=cwd, input=request, capture_output=True,
                          encoding="utf-8", errors="replace", timeout=timeout,
                          check=False)


def limits() -> tuple[Limit, ...]:
    """Ask Claude Code how far the plan is used. It runs in a folder of
    our own, so no team's hooks or settings have a part in it. Raises
    :class:`NotRead`, or anything at all for an answer of another shape."""
    claude = billing._claude_path()
    if claude is None:
        raise NotRead("claude is not on PATH")
    cwd = usage_file().parent
    try:
        cwd.mkdir(parents=True, exist_ok=True)
        proc = _run_claude([claude, *ASK_ARGS], cwd,
                           json.dumps(ASK_REQUEST) + "\n", ASK_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise NotRead(f"claude did not answer within "
                      f"{ASK_TIMEOUT_S:g} s") from None
    except OSError as exc:
        raise NotRead(f"claude could not run ({exc})") from None
    for text in proc.stdout.splitlines():
        try:
            answer = json.loads(text)
        except ValueError:
            continue
        if isinstance(answer, dict) and answer.get("type") == "control_response":
            return _limits(answer["response"])
    raise NotRead(f"claude did not answer (exit {proc.returncode})")


def _limits(response: dict[str, Any]) -> tuple[Limit, ...]:
    if response["subtype"] != "success":
        raise NotRead(f"claude refused: {str(response.get('error'))[:200]}")
    told = response["response"]["rate_limits"]
    if not told:
        raise NotRead("claude shows no plan limits for this login")
    found = []
    for key, name in LIMITS:
        limit = told.get(key)
        percent = limit.get("utilization") if isinstance(limit, dict) else None
        if isinstance(percent, (int, float)) and math.isfinite(percent):
            found.append(Limit(name, percent, _epoch(limit.get("resets_at"))))
    if not found:
        raise NotRead("claude's answer names no 5-hour and no weekly limit")
    return tuple(found)


def _epoch(value: object) -> float | None:
    """An ISO time as epoch seconds, or None when it is not one."""
    try:
        at = datetime.fromisoformat(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).timestamp()
