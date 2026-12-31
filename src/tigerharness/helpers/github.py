"""What a helper and the lead share: GitHub, the markers, the trust file.

Everything read from GitHub is text someone else wrote. It is cut to a
size and read with plain string tests, never a regular expression. Where
code blocks start and end, and which lines are markers, is decided on the
text as GitHub has it; an order loses its invisible characters
(:func:`clean`) only after that. A failed or strange answer
raises :class:`Unknown`, which never means "no work", "taken" or
"withdrawn" (ADR 0015, rule 6).

Trust is an account's number, from a file on the computer itself
(:func:`load_config`), never a login name or anything in the repository
(rule 1). GitHub's REST answers name a comment's author, not who edited
it last: anyone who can edit a trusted account's comments (a collaborator
with write access) is trusted as far as its orders go. Before anything is posted or pushed, :func:`leaks` looks for
tokens and for the private words that file lists (rule 5).
"""
from __future__ import annotations

import bisect
import http.client
import json
import logging
import os
import pwd
import subprocess
import tempfile
import threading
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, TypeVar

from . import hours as hours_

T = TypeVar("T")

log = logging.getLogger("tigerharness.helpers.github")

API = "https://api.github.com"
#: Seconds one call to GitHub may take in all. A socket's ``timeout``
#: (:data:`READ_S`) bounds each read, not the call: a slow trickle or a
#: name lookup would outlast it.
CALL_S = 30.0
READ_S = 10.0
#: The longest answer read. A page of :data:`PER_PAGE` issues or comments
#: of GitHub's largest size fits; a longer answer is strange.
MAX_BYTES = 10_000_000
PER_PAGE = 30
#: Pages read of one list; a longer list is strange.
MAX_PAGES = 30
#: The longest text taken from one issue or comment. An order cut short
#: loses its end line, and is then no order.
TEXT_MAX = 20_000


class Unknown(Exception):
    """GitHub's answer could not be had or read: a failed call, an error
    status, an answer of the wrong shape or size. The text names the kind,
    never what answered."""


class Gone(Unknown):
    """GitHub answered 404 or 410: the thing is not there, or not to be
    seen with this sign-in. Still :class:`Unknown` to every caller that
    does not ask for more."""


class Refused(Unknown):
    """GitHub answered 403 or 422, not marked as a rate limit, and not
    cut short within its Content-Length or its chunks
    (:func:`_throttled`): it will not do this, as asked or with this
    sign-in. Still :class:`Unknown` to every caller that does not ask for
    more."""


class TooLong(Unknown):
    """A list longer than a helper reads (:data:`MAX_PAGES` pages of
    :data:`PER_PAGE`): known to be too long, not an answer that failed. It
    will not get shorter by itself, as a failed read may get better."""


class SetupError(Exception):
    """This computer is not set up for the command: no trust file, a file
    not as it should be, or no GitHub sign-in."""


# ----------------------------------------------------------------- GitHub

def bounded(fn: Callable[[], T], seconds: float) -> T:
    """``fn()``, or :class:`Unknown` once *seconds* have passed. The
    thread left behind ends at its socket's next timeout."""
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = fn()
        except Exception as exc:
            box["error"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(seconds)
    if worker.is_alive():
        log.info("helper: a call outlasted %g s", seconds)
        raise Unknown(f"no answer within {seconds:g} s")
    if "error" in box:
        raise box["error"]
    return box["value"]


def _tag(req: urllib.request.Request) -> str:
    """The ETag of the answer to *req*, which may ask "only if changed":
    a 304 gives back the one it sent."""
    try:
        with urllib.request.urlopen(req, timeout=READ_S) as resp:
            return resp.headers.get("ETag") or ""
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return req.get_header("If-none-match") or ""
        log.info("helper: %s %s: GitHub answered %s", req.get_method(),
                 urllib.parse.urlsplit(req.full_url).path, exc.code)
        raise Unknown(f"GitHub answered {exc.code}") from None
    except (OSError, http.client.HTTPException, ValueError) as exc:
        log.info("helper: no answer from GitHub: %r", exc)
        raise Unknown(f"no answer from GitHub ({type(exc).__name__})") from None


def _fetch(req: urllib.request.Request) -> bytes:
    try:
        with urllib.request.urlopen(req, timeout=READ_S) as resp:
            raw = resp.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        log.info("helper: %s %s: GitHub answered %s", req.get_method(),
                 urllib.parse.urlsplit(req.full_url).path, exc.code)
        kind = (Gone if exc.code in (404, 410) else
                Refused if exc.code in (403, 422) and not _throttled(exc)
                else Unknown)
        raise kind(f"GitHub answered {exc.code}") from None
    except (OSError, http.client.HTTPException, ValueError) as exc:
        log.info("helper: no answer from GitHub: %r", exc)
        raise Unknown(f"no answer from GitHub ({type(exc).__name__})") from None
    if len(raw) > MAX_BYTES:
        log.info("helper: an answer from GitHub over %d bytes", MAX_BYTES)
        raise Unknown("GitHub's answer is too long")
    return raw


#: How much of an error's answer is read for its message.
ERROR_MAX = 4096


def _throttled(exc: urllib.error.HTTPError) -> bool:
    """Does GitHub's error answer *exc* mark a rate limit, or is it not
    known whether it does? Its "Rate limits for the REST API" gives 403
    or 429 with ``x-ratelimit-remaining: 0`` or a ``retry-after`` header,
    or with a message saying so; "Update an issue" gives 422 "Validation
    failed, or the endpoint has been spammed", so a message that holds
    "spammed" counts as one. An answer whose reading fails, or that is
    shorter than its Content-Length, is not known; one that arrives and
    is no JSON object, or has no such message, is no rate limit."""
    if (exc.headers.get("retry-after") is not None
            or exc.headers.get("x-ratelimit-remaining") == "0"):
        return True
    try:
        raw = exc.read(ERROR_MAX)
    except (OSError, http.client.HTTPException, ValueError):
        return True
    # A chunked answer, as http.client reads it, has no length to hold it
    # to: one cut short fails to read. Digits past nine are far past
    # ERROR_MAX.
    size = (exc.headers.get("content-length") or "").strip(" \t").lstrip("0")
    chunked = (exc.headers.get("transfer-encoding") or "").lower() == "chunked"
    if (not chunked and size.isascii() and size.isdigit()
            and len(raw) < (ERROR_MAX if len(size) > 9
                            else min(int(size), ERROR_MAX))):
        return True
    try:
        message = json.loads(raw).get("message")
    except (ValueError, AttributeError, RecursionError):
        return False
    return isinstance(message, str) and any(
        word in message.lower() for word in ("rate limit", "spammed"))


@dataclass(frozen=True)
class GitHub:
    """GitHub's REST API, signed in with *token*. *call_s* bounds each
    call, when it is shorter than :data:`CALL_S` (0: that)."""

    token: str
    api: str = API
    call_s: float = 0.0

    def call(self, method: str, path: str, query: dict[str, Any] | None = None,
             body: dict[str, Any] | None = None) -> Any:
        """The answer to one call, read as JSON."""
        req = self._request(method, path, query, body)
        raw = bounded(lambda: _fetch(req), self._limit())
        try:
            return json.loads(raw)
        except (ValueError, RecursionError):
            raise Unknown(f"{method} {path}: the answer is not JSON") from None

    def tag(self, path: str, query: dict[str, Any], before: str) -> str:
        """The ETag GitHub gives *path* now: *before* again when nothing
        changed since the answer that had it (a 304, which costs nothing
        of the hourly limit), "" when it gives none."""
        req = self._request("GET", path, query)
        if before:
            req.add_header("If-None-Match", before)
        return bounded(lambda: _tag(req), self._limit())

    def _limit(self) -> float:
        return min(CALL_S, self.call_s or CALL_S)

    def _request(self, method: str, path: str,
                 query: dict[str, Any] | None = None,
                 body: dict[str, Any] | None = None
                 ) -> urllib.request.Request:
        url = self.api + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.token}",
            "User-Agent": "tigerharness-helper",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        return urllib.request.Request(url, data=data, headers=headers,
                                      method=method)

    def pages(self, path: str, query: dict[str, Any] | None = None,
              between: Callable[[], None] | None = None) -> list[Any]:
        """Every item of a list GitHub gives page by page; *between* is
        called before each page after the first, and may raise to stop."""
        items: list[Any] = []
        for page in range(1, MAX_PAGES + 1):
            if between is not None and page > 1:
                between()
            answer = self.call("GET", path, {**(query or {}),
                                             "per_page": PER_PAGE,
                                             "page": page})
            if not isinstance(answer, list):
                raise Unknown(f"GET {path}: the answer is not a list")
            items += answer
            if len(answer) < PER_PAGE:
                return items
        raise TooLong(f"GET {path}: {too_long_at()} items or more")


def too_long_at() -> int:
    """How many items make a list :class:`TooLong`: a helper reads fewer."""
    return MAX_PAGES * PER_PAGE


def gh_token(run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
             ) -> str:
    """The token the GitHub CLI signs in with on this computer: the
    helper's own account, from wherever ``GH_CONFIG_DIR`` points."""
    try:
        done = run(["gh", "auth", "token", "--hostname", "github.com"],
                   capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SetupError(f"`gh auth token` did not run ({type(exc).__name__}): "
                         f"is the GitHub CLI installed?") from None
    token = (done.stdout or "").strip()
    if (done.returncode != 0 or not token or not token.isascii()
            or any(c.isspace() for c in token)):
        raise SetupError("`gh auth token` gave no token: sign in with "
                         "`gh auth login` first")
    return token


def account(gh: GitHub, path: str = "/user") -> tuple[int, str]:
    """The number and login of an account: the one signed in, or
    ``/users/<login>``."""
    user = gh.call("GET", path)
    if not isinstance(user, dict):
        raise Unknown(f"GET {path}: not an account")
    number, login = user.get("id"), user.get("login")
    if (type(number) is not int or number <= 0 or not isinstance(login, str)
            or not is_login(login)):
        raise Unknown(f"GET {path}: not an account")
    return number, login


# ----------------------------------------------------------------- text

#: Characters that show nothing yet are no control or format character:
#: blank fillers, and the variation selectors that ride on the character
#: before them. Text can hide in a run of them.
INVISIBLE = frozenset("\u115f\u1160\u2800\u3164\uffa0")


def _invisible(c: str) -> bool:
    return (c in INVISIBLE or unicodedata.category(c)[0] == "C"
            or unicodedata.category(c) in ("Zl", "Zp")  # U+2028, U+2029
            or "\ufe00" <= c <= "\ufe0f" or "\U000e0100" <= c <= "\U000e01ef")


def clean(text: str, limit: int = TEXT_MAX) -> str:
    """*text* from GitHub as plain lines: every line end made ``\\n``,
    every other control or format character (bidi overrides, zero-width
    marks), the line and paragraph separators (U+2028, U+2029), blank
    filler and variation selector dropped, cut to *limit* characters."""
    text = str(text).replace("\r\n", "\n").replace("\r", "\n")
    return "".join(c for c in text
                   if c in "\n\t" or not _invisible(c))[:limit]


_NAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz"
                        "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")
NAME_MAX = 40


def is_name(text: str) -> bool:
    """Is *text* a helper's name: letters, digits, ``-`` and ``_``?"""
    return 0 < len(text) <= NAME_MAX and set(text) <= _NAME_CHARS


def is_login(text: str) -> bool:
    """Is *text* shaped like a GitHub login?"""
    return (0 < len(text) <= 39 and set(text) <= _NAME_CHARS - {"_"}
            and not text.startswith("-"))


def is_repo(text: str) -> bool:
    """Is *text* an ``owner/name`` of a GitHub repository?"""
    owner, slash, name = text.partition("/")
    return (bool(slash) and is_login(owner) and 0 < len(name) <= 100
            and set(name) <= _NAME_CHARS | {"."} and name not in (".", ".."))


_BRANCH_CHARS = _NAME_CHARS | {".", "/"}


def is_branch(text: str) -> bool:
    """Is *text* a plain branch name, such as ``develop`` or
    ``release/1.2``? Git allows more; a helper needs no more."""
    return (0 < len(text) <= 200 and set(text) <= _BRANCH_CHARS
            and not text.startswith(("-", "/", "."))
            and not text.endswith(("/", ".", ".lock"))
            and ".." not in text and "//" not in text)


def same_name(a: str, b: str) -> bool:
    return a.lower() == b.lower()


# --------------------------------------------------------------- markers

ORDER_HEAD = "<!-- tigerharness:work-order v1 helper="
ORDER_END = "<!-- /tigerharness:work-order -->"
TAKEN_HEAD = "<!-- tigerharness:taken helper="
RETURNED_HEAD = "<!-- tigerharness:returned helper="
_MARK_TAIL = " -->"


def mark(head: str, helper: str) -> str:
    """The marker line *head* names, for *helper*."""
    return f"{head}{helper}{_MARK_TAIL}"


def _named(line: str, head: str) -> str | None:
    """The helper a marker line names, or None when *line* is not one."""
    if not (line.startswith(head) and line.endswith(_MARK_TAIL)):
        return None
    name = line[len(head):-len(_MARK_TAIL)]
    return name if is_name(name) else None


def _fence(line: str) -> tuple[str, str]:
    """The fence on *line* as Markdown reads it: its run of three or more
    backticks or tildes, at most three spaces in, and what follows the
    run; ``("", "")`` when the line is no fence. A backtick run with a
    backtick after it is inline code, not a fence."""
    body = line.lstrip(" ")
    char = body[:1]
    if len(line) - len(body) > 3 or char not in ("`", "~"):
        return "", ""
    run = body[:len(body) - len(body.lstrip(char))]
    rest = body[len(run):]
    if len(run) < 3 or (char == "`" and "`" in rest):
        return "", ""
    return run, rest


def _lines(text: str) -> Iterable[tuple[str, bool]]:
    """Each line of *text*, without the spaces and tabs at its end, and
    whether it is outside a fenced code block. A block ends at a fence of
    the same character, at least as long, with nothing after it; one never
    closed runs to the end, as GitHub shows it. Nothing else is taken off:
    a line with an invisible character before its fence, or another kind
    of space after it, is no fence on GitHub, and none here."""
    fence = ""
    text = str(text).replace("\r\n", "\n").replace("\r", "\n")[:TEXT_MAX]
    for line in text.split("\n"):
        line = line.rstrip(" \t")
        run, rest = _fence(line)
        if fence:
            if run[:1] == fence[:1] and len(run) >= len(fence) and not rest:
                fence = ""
            yield line, False
        elif run:
            fence = run
            yield line, False
        else:
            yield line, True


def find_order(text: str, helper: str) -> str | None:
    """The last complete work order for *helper* in *text*, or None.

    A marker counts only as a line of its own, from its first character
    and outside a fenced code block: one in a quote (``> ``), indented or
    in a code block is text about an order, also inside an order (a log
    the order quotes). So is one with an invisible character in it.

    A post holds one order at most: one start line, then one end line.
    With any other start or end line outside code, it holds none. Markdown
    has more ways to make code (a fence in a list item, in a quote) than
    these string tests follow; a marker that gets out of one mostly makes
    a second marker, and the post then fails closed. Quoted text can also
    close the fence it is quoted in (on GitHub too), so the lead quotes
    with ``> `` or a longer fence (ADR 0015, "A work order"). An empty
    order does not count. The order comes without invisible characters
    (:func:`clean`)."""
    owner: str | None = None
    body: list[str] = []
    marks: list[str] = []
    for line, outside in _lines(text):
        name = _named(line, ORDER_HEAD) if outside else None
        if name is not None:
            marks.append("start")
            owner = name
        elif outside and line == ORDER_END:
            marks.append("end")
        elif marks == ["start"]:
            body.append(line)
    order = clean("\n".join(body)).strip()
    if (marks != ["start", "end"] or owner is None
            or not same_name(owner, helper) or not order):
        return None
    return order


def names_helper(text: str, helper: str) -> bool:
    """Does *text* hold a start line of an order for *helper*, outside a
    code block, whole order or not?"""
    return any(outside and same_name(_named(line, ORDER_HEAD) or "", helper)
               for line, outside in _lines(text))


#: The line that makes an issue the roll call (ADR 0016), and the head
#: of the line that makes a comment a helper's own in it: ``v2`` from a
#: helper that answers pings (:data:`ANSWER_HEAD`), ``v1`` from one built
#: before, which the lead never picks.
ROLL_CALL = "<!-- tigerharness:roll-call v1 -->"
HERE_HEAD = "<!-- tigerharness:here v2 helper="
HERE_V1_HEAD = "<!-- tigerharness:here v1 helper="
#: How a helper's line in the roll call starts while it is held at its
#: usage lines (:meth:`.usage.Hold.roll_line`): the lead picks no such
#: helper for an order for any helper (ADR 0016, rule 4).
PAUSED_LINE = "paused"
#: The whole line of a helper that ended on purpose: it takes no order.
OFF_LINE = "off"
#: In a helper's roll-call comment: it answers the lead's knock, a
#: :data:`PING_HEAD` line with its name in the roll call's own text, with
#: an :data:`ANSWER_HEAD` line there (:data:`.knock.ANSWER_S`). A helper
#: without this line is too old to answer: its silence says nothing.
HEARS_HEAD = "<!-- tigerharness:hears v1 helper="
#: The lead's question in an order's issue, whether its helper is still
#: there, and the helper's answer (ADR 0016): one comment each, edited
#: with the next number, ``<head><helper> n=<k> -->``.
PING_HEAD = "<!-- tigerharness:ping v1 helper="
ANSWER_HEAD = "<!-- tigerharness:answer v1 helper="
#: In a helper's answer to a knock while it works an order: how many
#: minutes ago the work moved, as its ``n``.
MOVED_HEAD = "<!-- tigerharness:moved v1 helper="
NUMBER_MAX = 999_999
#: In a helper's roll-call comment: the commit its program was built from,
#: and the one its clone is on, ``<head><helper> program=<id> clone=<id>
#: -->`` (:mod:`.version`). Either may be missing; an older helper writes
#: no such line, and an older lead does not read it.
RUNS_HEAD = "<!-- tigerharness:runs v1 helper="
RUNS_PARTS = ("program", "clone", "failed", "renewed")
#: In the roll-call comment of a helper whose Operator lets it work more
#: than one order at a time (``helper parallel``): how many it can work now,
#: with the sessions open there (``takes``), how many the Operator allows
#: (``of``), and the issues of those in its hand (``on``), each with how
#: many minutes ago its work moved, when that is known: ``<head><helper>
#: takes=2 of=2 on=5:3,6 -->``. A helper without this line works one, and
#: an older lead reads the line above it alone.
ORDERS_HEAD = "<!-- tigerharness:orders v1 helper="
#: The most orders a helper may be told to work at once.
PARALLEL_MAX = 16
#: The most orders in hand the lead reads of a helper's line: more than it
#: can have, as one whose session is gone still counts.
HAND_MAX = 99
#: The first line of a helper's report of trouble with TigerHarness itself,
#: a comment of its own in the roll call (:mod:`.report`). A lead from
#: before it reads no such comment.
REPORT_HEAD = "<!-- tigerharness:report v1 helper="


def is_commit(value: Any) -> bool:
    """Is *value* a commit id, as git writes one on GitHub?"""
    return (isinstance(value, str) and len(value) == 40
            and set(value) <= set("0123456789abcdef"))


def runs_mark(helper: str, runs: dict[str, str]) -> str:
    """The marker line that says what *helper* runs, by
    :data:`RUNS_PARTS`; "" when it says nothing."""
    said = "".join(f" {name}={runs[name]}" for name in RUNS_PARTS
                   if is_commit(runs.get(name)))
    return f"{RUNS_HEAD}{helper}{said}{_MARK_TAIL}" if said else ""


def read_runs(text: str, helper: str) -> dict[str, str]:
    """What the last :data:`RUNS_HEAD` line for *helper* in *text*,
    outside a fenced code block, says it runs. Any word in it that is not
    a known name and a commit id is dropped."""
    found: dict[str, str] = {}
    for line, outside in _lines(text):
        if not (outside and line.startswith(RUNS_HEAD)
                and line.endswith(_MARK_TAIL)):
            continue
        name, *words = line[len(RUNS_HEAD):-len(_MARK_TAIL)].split(" ")
        if is_name(name) and same_name(name, helper):
            pairs = (word.partition("=") for word in words)
            found = {key: value for key, _sep, value in pairs
                     if key in RUNS_PARTS and is_commit(value)}
    return found


def orders_mark(helper: str, takes: int, most: int,
                hand: dict[int, int]) -> str:
    """The marker line :data:`ORDERS_HEAD` for *helper*: *hand* holds the
    minutes since each order's work moved, by its issue (0: not known)."""
    on = ",".join(f"{n}:{minutes}" if minutes else str(n)
                  for n, minutes in sorted(hand.items())[:HAND_MAX])
    return (f"{ORDERS_HEAD}{helper} takes={takes} of={most}"
            + (f" on={on}" if on else "") + _MARK_TAIL)


def read_orders(text: str, helper: str) -> dict[str, Any]:
    """What the last :data:`ORDERS_HEAD` line for *helper* in *text*,
    outside a fenced code block, says: ``takes``, ``most``, and ``hand``,
    the minutes by issue number as text. Empty when there is none, or it is
    not as :func:`orders_mark` writes it."""
    found: dict[str, Any] = {}
    for line, outside in _lines(text):
        if not (outside and line.startswith(ORDERS_HEAD)
                and line.endswith(_MARK_TAIL)):
            continue
        name, *words = line[len(ORDERS_HEAD):-len(_MARK_TAIL)].split(" ")
        if is_name(name) and same_name(name, helper):
            found = _read_words(words) or found
    return found


def _read_words(words: list[str]) -> dict[str, Any] | None:
    """The words of an :data:`ORDERS_HEAD` line after its name; None when
    they are not as it is written."""
    said = {key: value for key, _sep, value in
            (word.partition("=") for word in words)}
    takes, most = _number(said.get("takes")), _number(said.get("of"))
    if (takes is None or most is None or not takes <= most <= PARALLEL_MAX
            or len(said) != len(words)):
        return None
    hand: dict[str, int] = {}
    for order in said["on"].split(",") if "on" in said else []:
        number, sep, still = order.partition(":")
        minutes = _number(still) if sep else 0
        if not _number(number) or minutes is None:
            return None
        hand[str(int(number))] = minutes
    return ({"takes": takes, "most": most, "hand": hand}
            if len(hand) <= HAND_MAX else None)


def _number(text: str | None) -> int | None:
    """The whole number *text* up to :data:`NUMBER_MAX`, else None."""
    if not (text and text.isascii() and text.isdigit()
            and len(text) <= len(str(NUMBER_MAX))):
        return None
    return int(text)


def numbered_mark(head: str, helper: str, n: int) -> str:
    """The marker line *head* names, for *helper*, with the number *n*."""
    return f"{head}{helper} n={n}{_MARK_TAIL}"


def numbered(text: str, head: str, helper: str) -> int | None:
    """The largest number of the marker lines *head* for *helper* in
    *text*, outside a fenced code block; None when it holds none."""
    found = None
    for line, outside in _lines(text):
        if not (outside and line.startswith(head)
                and line.endswith(_MARK_TAIL)):
            continue
        name, sep, n = line[len(head):-len(_MARK_TAIL)].partition(" n=")
        if (sep and is_name(name) and same_name(name, helper)
                and n.isascii() and n.isdigit()
                and 0 < int(n) <= NUMBER_MAX):
            found = max(found or 0, int(n))
    return found


def marked_names(text: str, head: str) -> list[tuple[str, str]]:
    """Each marker line *head* in *text*, outside a fenced code block: the
    helper it names, whichever it is, and the line after it, cleaned."""
    lines = list(_lines(text))
    found = []
    for i, (line, outside) in enumerate(lines):
        name = _named(line, head) if outside else None
        if name is not None:
            after = lines[i + 1][0] if i + 1 < len(lines) else ""
            found.append((name, clean(after).strip()))
    return found


def has_line(text: str, wanted: str) -> bool:
    """Does *text* hold the line *wanted*, from its first character and
    outside a fenced code block?"""
    return any(outside and line == wanted for line, outside in _lines(text))


def has_mark(text: str, head: str, helper: str) -> bool:
    """Does *text* hold the marker line *head* for *helper*, outside a
    fenced code block?"""
    return any(outside and same_name(_named(line, head) or "", helper)
               for line, outside in _lines(text))


# ------------------------------------------------------------ trust file

def real_home() -> Path:
    """This login's home folder, as its password entry names it: not
    ``$HOME``, which a command can set to a folder it wrote."""
    try:
        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    except KeyError:
        raise SetupError(f"this login (user id {os.getuid()}) has no "
                         f"password entry naming its home folder, where "
                         f"the trust file is") from None


#: How many minutes apart ``helper wait`` looks at GitHub, unless the
#: trust file says otherwise, and how far apart it may be told to.
EVERY_MINUTES = 10
EVERY_MAX = 24 * 60
#: The usage lines a helper takes no new work order at or past, in
#: percent of its own Claude plan's limits, by the names
#: :mod:`tigerharness.usage_guard` gives them, unless the trust file says
#: otherwise: the Operator's (2026-12-23).
USAGE_LINES = {"5-hour": 50, "weekly": 60}


@dataclass(frozen=True)
class Config:
    """``helper.json``: the project's repository, this helper's name, the
    accounts whose orders count, words that must never leave, and when
    ``helper wait`` looks at GitHub."""

    repo: str
    helper: str
    trusted_ids: frozenset[int]
    private_words: tuple[str, ...] = ()
    #: The helper's own account number, as setup saw it; 0 when unknown.
    account: int = 0
    #: Minutes between two looks, and the hours to look in (none: any
    #: time), as :mod:`.hours` reads them.
    every_minutes: int = EVERY_MINUTES
    hours: tuple[str, ...] = ()
    #: The helper's notebook, a full path; "" before setup made one
    #: (ADR 0017).
    notebook: str = ""
    #: The branch the project's pull requests go to (ADR 0018); a trust
    #: file written before there was one keeps ``develop``.
    base: str = "develop"
    #: The helper's fork of the project, owner/name, as setup found it on
    #: GitHub: the one repository its pushes go to. "" in a trust file
    #: from before: the project's name under the helper's own account.
    fork: str = ""
    #: "own" when the person at this computer told setup that its login is
    #: the helper's alone (ADR 0015, rule 9); "" when shared, or not asked.
    login: str = ""
    #: The usage lines (:data:`USAGE_LINES`), as ``(name, percent)`` in
    #: its order. A trust file from before has none: the defaults count.
    usage_lines: tuple[tuple[str, int], ...] = tuple(USAGE_LINES.items())
    #: "yes" when the Operator lets this helper keep itself current
    #: (:mod:`.renew`), "no" when not; "" when setup never asked.
    renew: str = ""
    #: How many orders of the project this helper may work at once
    #: (``helper parallel``): the Operator's to set, one until they do.
    parallel: int = 1
    #: The private words of the other projects this user works with,
    #: which no post or push may hold either (ADR 0018). Read with the
    #: trust file, never written into it.
    other_words: tuple[str, ...] = field(default=(), compare=False)

    def as_json(self) -> dict[str, Any]:
        return {"repo": self.repo, "helper": self.helper,
                "trusted_ids": sorted(self.trusted_ids),
                "private_words": list(self.private_words),
                "account": self.account,
                "every_minutes": self.every_minutes,
                "hours": list(self.hours),
                "notebook": self.notebook, "base": self.base,
                "fork": self.fork, "login": self.login,
                "usage_lines": dict(self.usage_lines),
                "renew": self.renew, "parallel": self.parallel}


def usage_lines(given: Any, before: dict[str, int] | None = None
                ) -> tuple[tuple[str, int], ...]:
    """The usage lines *given* (a dict by limit name: only those of
    :data:`USAGE_LINES`, each a whole number from 1 to 100), the others
    as *before*, else the defaults. ValueError says what is wrong."""
    if not isinstance(given, dict) or not set(given) <= set(USAGE_LINES):
        raise ValueError(f"not a dict of {' and '.join(USAGE_LINES)}")
    lines = {**USAGE_LINES, **(before or {})}
    for name, percent in given.items():
        if type(percent) is not int or not 1 <= percent <= 100:
            raise ValueError(f"{name}: not a whole number from 1 to 100")
        lines[name] = percent
    return tuple(lines.items())


def load_config(path: Path) -> Config:
    """The trust file at *path*; :class:`SetupError` saying what is wrong
    when it is missing or not as ``tigerharness helper setup`` writes it."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SetupError(f"{path} does not exist: run `tigerharness helper "
                         f"setup` first") from None
    except (OSError, ValueError, RecursionError) as exc:
        raise SetupError(f"{path} cannot be read ({type(exc).__name__})") \
            from None
    if not isinstance(data, dict):
        raise SetupError(f"{path} is not a JSON object")
    repo, helper = data.get("repo"), data.get("helper")
    ids, words = data.get("trusted_ids"), data.get("private_words", [])
    own = data.get("account", 0)
    every, hours = data.get("every_minutes", EVERY_MINUTES), data.get("hours", [])
    notebook = data.get("notebook", "")
    base = data.get("base", "develop")
    fork, login = data.get("fork", ""), data.get("login", "")
    renew, parallel = data.get("renew", ""), data.get("parallel", 1)
    try:
        lines = usage_lines(data.get("usage_lines", {}))
    except ValueError as exc:
        raise SetupError(f"{path}: \"usage_lines\": {exc}") from None
    if not (isinstance(repo, str) and is_repo(repo)):
        raise SetupError(f"{path}: \"repo\" is not an owner/name")
    if not (isinstance(helper, str) and is_name(helper)):
        raise SetupError(f"{path}: \"helper\" is not a name of letters, "
                         f"digits, - and _")
    if not (isinstance(ids, list) and ids
            and all(type(i) is int and i > 0 for i in ids)):
        raise SetupError(f"{path}: \"trusted_ids\" is not a list of account "
                         f"numbers")
    if not (isinstance(words, list)
            and all(isinstance(w, str) and w.strip() for w in words)):
        raise SetupError(f"{path}: \"private_words\" is not a list of words")
    if type(own) is not int or own < 0:
        raise SetupError(f"{path}: \"account\" is not an account number")
    if type(every) is not int or not 0 < every <= EVERY_MAX:
        raise SetupError(f"{path}: \"every_minutes\" is not a number of "
                         f"minutes from 1 to {EVERY_MAX}")
    if not (isinstance(hours, list) and all(isinstance(h, str)
                                            for h in hours)):
        raise SetupError(f"{path}: \"hours\" is not a list of windows")
    if not (fork == "" or isinstance(fork, str) and is_repo(fork)):
        raise SetupError(f"{path}: \"fork\" is not an owner/name")
    if login not in ("", "own"):
        raise SetupError(f"{path}: \"login\" is neither \"own\" nor \"\"")
    if renew not in ("", "yes", "no"):
        raise SetupError(f"{path}: \"renew\" is none of \"yes\", \"no\" and "
                         f"\"\"")
    if type(parallel) is not int or not 1 <= parallel <= PARALLEL_MAX:
        raise SetupError(f"{path}: \"parallel\" is not a number of orders "
                         f"from 1 to {PARALLEL_MAX}")
    try:
        windows = [hours_.parse(h).text() for h in hours]
    except ValueError as exc:
        raise SetupError(f"{path}: \"hours\": {exc}") from None
    if not (isinstance(notebook, str)
            and (not notebook or Path(notebook).is_absolute())):
        raise SetupError(f"{path}: \"notebook\" is not a full path")
    if not (isinstance(base, str) and is_branch(base)):
        raise SetupError(f"{path}: \"base\" is not a branch name")
    return Config(repo, helper, frozenset(ids),
                  tuple(w.strip() for w in words), own, every, tuple(windows),
                  notebook, base, fork, login, lines, renew, parallel)


def _kept_keys(path: Path, known: dict[str, Any]) -> dict[str, Any]:
    """The keys of the trust file at *path* that this version does not
    know, which a newer one wrote: kept, so that an older version run
    after a newer one drops nothing (ADR 0018)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as exc:
        raise SetupError(f"{path} cannot be read ({type(exc).__name__})") \
            from None
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if k not in known}


def write_config(path: Path, config: Config) -> None:
    """Write *config* to *path*, readable by this user only: aside first,
    then put in place. Keys of the file there that this version does not
    know are kept."""
    path.parent.mkdir(parents=True, exist_ok=True)
    known = config.as_json()
    record = {**known, **_kept_keys(path, known)}
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".helper-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(record, indent=1) + "\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# ------------------------------------------------------ what must not leave

#: How tokens start, and the fewest token characters that follow one: a
#: start alone (as in this list) is not a token.
TOKEN_HEADS = ("ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_",
               "sk-ant-", "xoxb-", "xoxp-", "xoxa-", "xapp-", "glpat-", "AKIA")
TOKEN_TAIL = 16
_TOKEN_CHARS = _NAME_CHARS
KEY_HEAD = "-----BEGIN "
KEY_TAIL = "PRIVATE KEY-----"


def _has_token(line: str) -> bool:
    for head in TOKEN_HEADS:
        at = line.find(head)
        while at >= 0:
            tail = line[at + len(head):at + len(head) + TOKEN_TAIL]
            if len(tail) == TOKEN_TAIL and set(tail) <= _TOKEN_CHARS:
                return True
            at = line.find(head, at + 1)
    return KEY_HEAD in line and KEY_TAIL in line


def _fold(text: str) -> str:
    """*text* as a private word is looked for in it: no invisible
    characters, no accents or other combining marks (``\u00e9`` is ``e``),
    one form for look-alike letters, no case. Words match more often so,
    never less."""
    text = unicodedata.normalize("NFKD", clean(text, len(text)))
    return "".join(c for c in text
                   if unicodedata.category(c) != "Mn").casefold()


def _spaced(text: str) -> str:
    """*text* folded (:func:`_fold`), every run of white space one space:
    the line and paragraph separators, form feeds and the like too, made
    spaces before :func:`clean` would drop them."""
    return " ".join(_fold("".join(" " if c.isspace() else c
                                  for c in text)).split())


def leaks(text: str, private_words: Iterable[str] = (),
          secrets: Iterable[str] = (),
          other_words: Iterable[str] = (), first: int = 1) -> list[str]:
    """What in *text* must not be posted or pushed, one note per line that
    holds it: a token, one of this project's *private_words* (by its
    number in the trust file), or one of *other_words*, those of the
    other projects this user works with (ADR 0018). A note names the kind
    and the line (*text*'s first line is line *first*), never the text,
    nor which other project: it may be shown where the text must not go.
    A private word is looked for with white space ignored in kind and
    length, across line ends too: the line it starts on is named."""
    words = [w for w in map(_spaced, private_words) if w]
    others = [w for w in map(_spaced, other_words) if w and w not in words]
    exact = [s for s in secrets if s]
    lines = str(text).split("\n")
    joined, starts = "", []
    for line in lines:
        starts.append(len(joined))
        folded = _spaced(line)
        joined += folded + " " if folded else ""
    hits: dict[int, list[int]] = {}
    for i, word in enumerate(words, start=1):
        at = joined.find(word)
        while at >= 0:
            n = bisect.bisect_right(starts, at)
            if i not in hits.setdefault(n, []):
                hits[n].append(i)
            at = joined.find(word, at + 1)
    other: set[int] = set()
    for word in others:
        at = joined.find(word)
        while at >= 0:
            other.add(bisect.bisect_right(starts, at))
            at = joined.find(word, at + 1)
    notes = []
    for n, line in enumerate(lines, start=1):
        at = n + first - 1
        if _has_token(line) or any(s in line for s in exact):
            notes.append(f"line {at}: a token or key")
        notes += [f"line {at}: private word {i} of this project"
                  for i in sorted(hits.get(n, []))]
        if n in other:
            notes.append(f"line {at}: a private word of another project")
    return notes
