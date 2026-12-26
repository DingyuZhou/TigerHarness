"""What Codex says of the account it is signed in with: which login pays,
how far the plan is used, and whether the account has bought credits.

**Asked of Codex itself** (``codex app-server``, ``account/read`` and
``account/rateLimits/read``; measured on 0.154): no model call, so nothing of
the plan is used, in a second or two. The answer's shape is not a published
interface: any surprise in it is a failed reading.

**Not while a job runs on the same login** (:mod:`tigerharness.one_login`):
Codex may renew the login as it starts, and two at once can sign each other
out. The job itself writes the same numbers down after each of its turns, in
its session's file, so the newest of those is read instead.

The last answer is kept (:func:`_kept_file`), for a job's first minute, when
its own file has none yet, and for a Codex that cannot be reached for a moment
(:class:`Unreached`). A clear no, or an answer that is not understood, is never
overruled by it.
"""
from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import signal
import subprocess
import threading
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from tigerharness import one_login, usage_guard, vendors
from tigerharness.usage_guard import Limit
from tigerharness.vendors.answers import NotRead

from . import billing, command, ready

log = logging.getLogger("tigerharness.vendors.codex.account")

#: How long Codex may take to answer.
ASK_TIMEOUT_S = 20.0
#: How long an answer still counts when there is no newer one: for the
#: limits, which grow, and for who pays, which hardly ever changes.
LIMITS_FOR_S = 15 * 60.0
LOGIN_FOR_S = 60 * 60.0
#: The limits that count, by the minutes of their window.
WINDOWS = {300: "5-hour", 10_080: "weekly"}
#: Of a session's file, how much of its end is read, and of how many of the
#: newest files: a job and its helpers have one each.
TAIL = 262_144
FILES = 8

#: How a talk with ``codex app-server`` starts.
HELLO: tuple[dict[str, Any], ...] = (
    {"id": 1, "method": "initialize", "params": {
        "clientInfo": {"name": "tigerharness", "version": "0"}}},
    {"method": "initialized"},
)
_ASK = (
    *HELLO,
    {"id": 2, "method": "account/read", "params": {}},
    {"id": 3, "method": "account/rateLimits/read"},
)


@dataclass(frozen=True)
class Account:
    """*chatgpt*: the ChatGPT login pays. *credits*: it has bought ones that
    Codex would go on with once the plan is used up; None when Codex does
    not say. *at*: when Codex said so."""

    chatgpt: bool
    credits: bool | None
    limits: tuple[Limit, ...]
    at: float


class Unreached(NotRead):
    """Codex could not be asked, or not reach its servers: what it said a
    while ago still counts."""


# ------------------------------------------------------------ from Codex


def _run_codex(argv: list[str], env: Mapping[str, str],
               timeout: float, ask: tuple[dict[str, Any], ...] = _ASK,
               ) -> dict[int, dict[str, Any]]:
    """Codex's answers to *ask*, by the question's id. The real
    runner: the suite replaces it (``tests/conftest.py``). In a group of its
    own, and ended as one: npm's ``codex`` is a launcher whose child would
    keep the pipe open."""
    child = subprocess.Popen(
        argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, env=dict(env), cwd="/",
        start_new_session=True)

    def end() -> None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(child.pid, signal.SIGKILL)

    stop = threading.Timer(timeout, end)
    stop.start()
    found: dict[int, dict[str, Any]] = {}
    wanted = {q["id"] for q in ask if q.get("id", 1) > 1}
    try:
        assert child.stdin is not None and child.stdout is not None
        child.stdin.write("".join(json.dumps(q) + "\n" for q in ask).encode())
        child.stdin.flush()  # and left open: Codex ends when it closes
        for line in child.stdout:
            said = json.loads(line)
            if isinstance(said, dict) and said.get("id") in wanted:
                found[said["id"]] = said
            if len(found) == len(wanted):
                break
    finally:
        stop.cancel()
        end()
        child.communicate()
    return found


def _ask() -> Account:
    program = command.program()
    if program is None:
        raise Unreached("codex is not on PATH")
    try:
        said = _run_codex([str(program), "app-server", "--disable", "plugins"],
                          ready.environment(os.environ)[0], ASK_TIMEOUT_S)
    except OSError as exc:
        raise Unreached(f"codex could not be asked ({type(exc).__name__})"
                      ) from None
    account = _answer(said, 2)["account"]
    if not account:
        raise NotRead("codex is not signed in")
    now = time.time()
    if account["type"] != "chatgpt":
        return Account(False, None, (), now)
    # The login is ChatGPT's; the limits come from the network.
    try:
        told = _answer(said, 3)
    except NotRead as exc:
        raise Unreached(str(exc)) from None
    return _told(told["rateLimits"], now,
                 ("usedPercent", "windowDurationMins", "resetsAt",
                  "hasCredits"))


def _answer(said: dict[int, dict[str, Any]], question: int) -> dict[str, Any]:
    if question not in said:
        raise Unreached(f"codex gave no answer (it may take {ASK_TIMEOUT_S:g} s)")
    if "result" not in said[question]:
        why = said[question].get("error")
        why = why.get("message") if isinstance(why, dict) else why
        raise NotRead(f"codex refused: {str(why)[:200]}")
    result: dict[str, Any] = said[question]["result"]
    return result


def _told(limits: dict[str, Any], at: float,
          names: tuple[str, str, str, str]) -> Account:
    """The account of a ChatGPT login, from the limits Codex told; *names*
    are the fields' (the app server's differ from a session file's)."""
    percent, minutes, resets, bought = names
    found = []
    for window in (limits["primary"], limits["secondary"]):
        name = WINDOWS.get(window[minutes]) if window else None
        if name is None:
            continue
        used, ends = float(window[percent]), window[resets]
        if not math.isfinite(used):
            raise ValueError("a percent that is not a number")
        found.append(Limit(name, used, None if ends is None else float(ends)))
    has = limits["credits"]
    return Account(True, bool(has[bought] or has["unlimited"]) if has
                   else None, tuple(found), at)


# ------------------------------------------------ from a session's file


def _session_files(home: Path) -> Iterator[Path]:
    """The sessions' files of Codex's *home* that were written last, the
    newest first. They lie in a folder for each day."""
    days = sorted((home / "sessions").glob("[0-9]*/[0-9]*/[0-9]*"))[-2:]
    files = [(entry.stat().st_mtime, entry.path) for day in days
             for entry in os.scandir(day) if entry.name.endswith(".jsonl")
             and entry.is_file(follow_symlinks=False)]
    return (Path(path) for _, path in sorted(files, reverse=True)[:FILES])


def _tail(path: Path) -> bytes:
    with path.open("rb") as fh:
        fh.seek(max(os.fstat(fh.fileno()).st_size - TAIL, 0))
        return fh.read(TAIL)


def _from_sessions() -> Account | None:
    """The newest account a session wrote down, None for none."""
    found: list[Account] = []
    try:
        for path in _session_files(billing.codex_auth_json().parent):
            for line in reversed(_tail(path).splitlines()):
                if b'"token_count"' in line and (
                        told := _from_line(line)) is not None:
                    found.append(told)
                    break
    except OSError as exc:
        log.info("codex: its sessions cannot be read: %s", exc)
    return max(found, key=lambda a: a.at, default=None)


def _from_line(line: bytes) -> Account | None:
    try:
        said = json.loads(line)
        if said["payload"]["type"] != "token_count":
            return None
        limits = said["payload"]["rate_limits"]
        if not limits or limits.get("limit_id") not in (None, "codex"):
            return None  # another model's own limit
        return _told(limits, datetime.fromisoformat(
            said["timestamp"].replace("Z", "+00:00")).timestamp(),
            ("used_percent", "window_minutes", "resets_at", "has_credits"))
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None


# ------------------------------------------------------- the last answer


def _kept_file() -> Path:
    return usage_guard.usage_file().with_name("codex-account.json")


def _keep(account: Account) -> None:
    try:
        usage_guard._write(_kept_file(), {
            "login": str(billing.codex_auth_json()),
            "chatgpt": account.chatgpt, "credits": account.credits,
            "at": account.at, "limits": [
                [x.name, x.percent, x.resets_at] for x in account.limits]})
    except OSError as exc:
        log.warning("codex: cannot keep what it said of the account: %s", exc)


def _forget() -> None:
    try:
        _kept_file().unlink(missing_ok=True)
    except OSError as exc:
        log.warning("codex: its last answer cannot be deleted: %s", exc)


def _kept() -> Account | None:
    try:
        said = usage_guard._json_object(usage_guard._read_small(
            _kept_file(), usage_guard.STATE_FILE_MAX))
        if said["login"] != str(billing.codex_auth_json()):
            return None
        return Account(said["chatgpt"] is True,
                       None if said["credits"] is None else
                       said["credits"] is not False,
                       usage_guard._kept(said["limits"]), float(said["at"]))
    except (OSError, usage_guard.LineError, ValueError, KeyError, TypeError,
            OverflowError, RecursionError):
        return None


# ---------------------------------------------------------- the readings


def read(for_s: float) -> Account:
    """The account, asked now, or while a job runs on the login, or when
    Codex cannot be reached, the newest answer there is of the last *for_s*
    seconds. Raises :class:`NotRead`."""
    try:
        turn = one_login.take(vendors.adapter("chatgpt"), "a look at the plan")
    except one_login.Taken as who:
        why = (f"codex cannot be asked now, since {who} runs on its login, "
               f"and wrote nothing down yet")
    except OSError as exc:
        why = f"the login's lock cannot be used ({exc})"
    else:
        with turn:
            try:
                account = _ask()
            except Unreached as exc:
                why = str(exc)
            except NotRead:
                _forget()
                raise
            except Exception as exc:  # any surprise in the answer
                _forget()
                raise NotRead(f"codex's answer is not understood "
                              f"({type(exc).__name__})") from None
            else:
                _keep(account)
                return account
    now = time.time()
    known = [a for a in (_from_sessions(), _kept())
             if a is not None and -60 <= now - a.at < for_s]
    if not known:
        raise NotRead(why)
    log.info("codex: the last known account counts: %s", why)
    return max(known, key=lambda a: a.at)


def limits() -> tuple[Limit, ...]:
    """The adapter's answer ``limits``."""
    account = read(LIMITS_FOR_S)
    if not account.limits:
        raise NotRead("codex names no 5-hour and no weekly limit for this "
                      "login")
    return account.limits


def trouble() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """What speaks against unattended work on this login: what it would
    bill, and what could not be told."""
    try:
        account = read(LOGIN_FOR_S)
    except NotRead as exc:
        return (), (f"which login pays ({exc})",)
    if not account.chatgpt:
        return ("Codex is not signed in with ChatGPT",), ()
    if account.credits:
        return ("the ChatGPT account has bought credits, and Codex would "
                "spend them once the plan is used up",), ()
    return (), (("whether the ChatGPT account has bought credits (Codex does "
                 "not say)",) if account.credits is None else ())
