"""Top-level pytest fixtures.

**Slack env guard (autouse).** Running the gated suite from a shell that
carries Slack state — a drive, a session the retired bridge spawned, or a
dev shell that sourced a team ``.env`` — leaks Slack-family env vars into
pytest, and env-sensitive tests false-fail: with ambient
``SLACK_BOT_TOKEN``/allowlist vars the notify fallback finds real creds,
so the NullNotifier degradation tests flip. This autouse fixture scrubs
the family before every test, making the suite environment-independent
regardless of where ``uv run pytest`` is invoked;
``delenv(raising=False)`` makes it a no-op in a clean env.

``notify``'s ``.env`` loader used to write every key it loaded straight
into ``os.environ``, which added a *second* source of contamination:
one test loading a fixture ``.env`` polluted the rest of the run, and
``monkeypatch`` could not undo a write it had not made. That is fixed --
the reader returns a dict (``notify._read_slack_bridge_dotenv``) -- and
the fix is held in place by ``TestNothingWritesTheProcessEnvironment`` in
``tests/test_env_hygiene.py``. Scrubbing per-test rather than per-session
is now belt-and-braces; it stays, because an ambient dev shell remains a
live channel and per-test is the cheaper thing to keep than to re-derive.

The list below is no longer kept in sync by hand.
``tests/test_env_hygiene.py`` reads ``src/`` for every env-var-shaped
literal and fails, naming the variable and its source location, unless it
appears in a ``SCRUBBED_ENV_VARS`` family or in one of the exemption
registers further down with a reason. That guard exists because the hole
this docstring used to ask a contributor to remember went unnoticed for
weeks (PR #109): one variable was missing, the suite was red on one host
and green in CI, and nothing pointed at the cause.
"""
from __future__ import annotations

import contextlib
import functools
import gc
import itertools
import json
import os
import resource
import shutil
import signal
import sys
import threading
import traceback
from typing import TYPE_CHECKING

import pytest

from tests import one_computer
from tigerharness.guard_check import ROUTE_ENV, START_ENV

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator
    from pathlib import Path

# Before anything below notes the functions of ``os`` as it finds them.
one_computer.list_backwards()


#: The most data memory one process of a run may take, in bytes (less when the
#: run was started with less), and what it may take on top once a test ran into
#: that, for the report. The whole suite takes 1.1 GB a process at its peak
#: (GitHub, Python 3.14, 2027-01-01, under coverage): the bridge's largest
#: tests, on top of what those before them left. A hard limit (``ulimit -d``
#: sets one) cannot be raised, so the cap leaves the room below it (half of a
#: very low one).
MEMORY_CAP = 1_500_000_000
REPORT_ROOM = 200_000_000
SOFT, HARD = resource.getrlimit(resource.RLIMIT_DATA)
if SOFT != resource.RLIM_INFINITY:
    MEMORY_CAP = min(MEMORY_CAP, SOFT)
if HARD != resource.RLIM_INFINITY:
    MEMORY_CAP = min(MEMORY_CAP, max(HARD - REPORT_ROOM, HARD // 2))
#: A thread's stack, in bytes: what Linux usually gives. GitHub's computers
#: give 16 MB, and a test with thirty threads came to the cap there.
THREAD_STACK = 8 << 20


def cap_memory() -> None:
    """A test that never stops filling a list fails with a ``MemoryError``
    of its own. Without this it takes the computer's memory, until the
    kernel kills something: with the suite started from an agent's session,
    maybe that session (11 GB on 2026-12-26, by a fake clock that stood
    still). What a test starts has the cap too. ``RLIMIT_DATA`` counts
    memory a process may write to, used or not, a thread's whole stack too
    (:data:`THREAD_STACK` in the run itself, so that its tests have the same
    room on every computer; what a test starts has the computer's own);
    address space it may not write to yet is free. The soft
    limit alone, so a test that needs more can raise it for itself; a lower
    one stays."""
    threading.stack_size(THREAD_STACK)
    soft, hard = resource.getrlimit(resource.RLIMIT_DATA)
    if soft == resource.RLIM_INFINITY or soft > MEMORY_CAP:
        resource.setrlimit(resource.RLIMIT_DATA, (MEMORY_CAP, hard))


def errors_behind(error: BaseException | None) -> Iterator[BaseException]:
    """The error itself, those in the group it is (pytest groups the errors of
    a teardown in which more than one fixture failed), and those any of them
    came after."""
    left: list[BaseException | None] = [error]
    seen = set()
    while left:
        one = left.pop()
        if one is None or id(one) in seen:
            continue
        seen.add(id(one))
        yield one
        if isinstance(one, BaseExceptionGroup):
            left += one.exceptions
        left += (one.__context__, one.__cause__)


def with_room_to_report(step: "Callable[..., None]") -> "Callable[..., None]":
    """A test, or its fixture, that ran into the cap is reported as failed,
    with the reason. It gets some room for that: with no memory left to
    write the report in, pytest stops the whole run and names no test. And
    what it filled is let go: the report holds the error, the error its
    frames, and they the list, so the next test would start with no memory
    left (Python 3.14, 2026-12-27). Any error may have come after a
    ``MemoryError``: code that wraps what it catches makes it another, and
    ``pytest.fail`` is no ``Exception``. Each of them can hold the list: with
    no memory left the way out may fail too, and only the first error knows
    the test's frames; a thread's error does not, only the test's own does."""
    @functools.wraps(step)
    def with_room(*args: object) -> None:
        before = _, hard = resource.getrlimit(resource.RLIMIT_DATA)
        most = MEMORY_CAP + REPORT_ROOM
        if hard != resource.RLIM_INFINITY and hard < most:
            most = hard
        room = (most, hard)
        try:
            step(*args)
        except BaseException as error:
            # Before anything that needs some: not a byte may be left, so
            # what this line needs was made above.
            resource.setrlimit(resource.RLIMIT_DATA, room)
            errors = list(errors_behind(error))
            if not any(isinstance(one, MemoryError) for one in errors):
                resource.setrlimit(resource.RLIMIT_DATA, before)
                raise
            # Pytest notes a test's error in ``sys``, too, and it may be the
            # only one that still knows the test's frames: a ``MemoryError``
            # Python raises with nothing left comes without the one before.
            errors += errors_behind(getattr(sys, "last_value", None))
            errors += errors_behind(getattr(sys, "last_exc", None))
            for one in errors:
                for frame, _ in traceback.walk_tb(one.__traceback__):
                    # Not pytest.skip's own and its like: pytest reads this
                    # name there, and leaves them out of where it says a test
                    # stopped.
                    if "__tracebackhide__" not in frame.f_code.co_varnames:
                        with contextlib.suppress(RuntimeError):  # it still runs
                            frame.clear()
            error.add_note(
                f"A process of the suite may take {MEMORY_CAP / 1e9} GB "
                "(tests/conftest.py, cap_memory). Look for a loop that never "
                "ends (a fake clock that stands still?) before you raise it.")
            raise
    return with_room


def give_steps_room(config: pytest.Config) -> None:
    """Put :func:`with_room_to_report` around whatever sets a test up,
    runs it and ends it: pytest's own three steps, and what stands beside them
    (one words the error of a test's dead thread, whose list is still full
    then). Not in a hook wrapper of ours: between those and the wrappers,
    pluggy itself needs a few bytes (``reversed(teardowns)``). With none left
    it ran no wrapper at all, and the whole run ended with a bare
    ``MemoryError`` (it stopped two landings on 2026-12-30)."""
    for hook in (config.hook.pytest_runtest_setup,
                 config.hook.pytest_runtest_call,
                 config.hook.pytest_runtest_teardown):
        for step in hook.get_hookimpls():
            if not (step.wrapper or step.hookwrapper):
                step.function = with_room_to_report(step.function)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup() -> None:
    if resource.getrlimit(resource.RLIMIT_DATA)[0] > MEMORY_CAP:
        # The test before had the room. Out of memory, Python may leave the
        # frame that holds the list out of the error (3.14): this finds it.
        gc.collect()
    cap_memory()  # again: the test before may have raised it


def pytest_configure(config: pytest.Config) -> None:
    """Every run has a cap on its memory, and sees the same computer
    (:mod:`tests.one_computer`), before a test file is read. An xdist worker
    starts with what the process that starts it has."""
    cap_memory()
    give_steps_room(config)
    if not hasattr(config, "workerinput"):
        top = one_computer.plain_start()
        config.add_cleanup(lambda: shutil.rmtree(top, ignore_errors=True))


#: Every Slack-family env var read from ``os.environ`` in ``src/``.
#: Notify-read: SLACK_ENV, BOT_TOKEN, CEO_USER_ID, both allowlist
#: spellings (canonical + legacy fallback), and the log channel the drive
#: feed posts to: ambient, it would turn the feed on in the drive tests.
#:
#: The bridge's own names left with it (phase 5): its state-dir,
#: attachment-dir and progress-channel overrides, the bridges-config index
#: and ``SLACK_APP_TOKEN``. ``TIGERHARNESS_SLACK_THREAD_TS``, which the
#: bridge exported on every turn, followed in phase 6 with the drive-thread
#: registry ``journal claim --driver`` fed from it. Nothing in ``src/``
#: reads them from the environment any more, so a scrub would advertise a
#: protection that is not there; ``init``'s leftover notes name the
#: retired ``.env`` keys as text (see ``EXEMPT_ENV_VARS``).
SLACK_ENV_VARS = (
    "TIGERHARNESS_SLACK_ENV",
    "SLACK_BOT_TOKEN",
    "SLACK_CEO_USER_ID",
    "SLACK_ALLOWED_USER_IDS",
    "ALLOWED_SLACK_USER_IDS",
    "SLACK_NOTIFY_CHANNEL",
)

#: The TLS trust-store overrides. ``SSL_CERT_FILE`` is a genuine ``src/``
#: reader (rung 1 of ``notify._ssl_context``) and the team ``.env`` sets it,
#: so an unscrubbed dev shell silently green-lights the rung-1 tests for the
#: wrong reason. ``SSL_CERT_DIR`` is read *below* us, by OpenSSL inside
#: ``create_default_context()`` (``src/`` only passes it on to a helper's
#: update's steps); it is scrubbed so the rung tests start from
#: a known capath rather than the dev shell's.
#:
#: Neither variable makes a default context trust nothing, and no test may
#: assume otherwise. ``SSL_CERT_DIR`` feeds the hash-dir lookup, consulted
#: lazily at verification time and never counted by ``cert_store_stats``
#: (a correctly hashed, populated capath also reports ``x509 == 0``), while
#: *unsetting* ``SSL_CERT_FILE`` is exactly what makes OpenSSL fall back to
#: the interpreter's compiled-in bundle. What a default context trusts is a
#: property of the Python build, not of this scrub.
TLS_ENV_VARS = (
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
)

#: Overrides that relocate a **real on-disk root**. The consequence class is
#: not a flipped assertion, it is a test reading or writing outside its
#: ``tmp_path``:
#:
#: ``TIGERHARNESS_JOURNAL_DIR`` is the first rung of
#: ``journal/paths.py:default_journal_root`` and it is what
#: ``journal/cli.py:_refuse_xdg_fallback_for_scheduling`` consults to decide
#: whether to refuse an out-of-team schedule -- so ambient, it silently
#: converts "refuses with exit 2" into "schedules into the live team
#: journal". The suite used to defend that one variable with ten per-test
#: ``delenv`` calls across six files; this scrubs it once, and those calls
#: become harmless no-ops.
#:
#: ``XDG_STATE_HOME`` is the second rung of the same journal resolver.
#: (``TIGER_MEMORY_CONFIG`` went with ``tiger_memory``: ADR 0014, phase 6.)
#:
#: ``GH_CONFIG_DIR`` is the GitHub CLI folder ``helper setup`` lets the
#: helper's sandbox read (``vendors/claude/sandbox.py:gh_folder``): ambient, a
#: test of the settings it writes would name this computer's folder.
PATH_ROOT_ENV_VARS = (
    "TIGERHARNESS_JOURNAL_DIR",
    "XDG_STATE_HOME",
    "GH_CONFIG_DIR",
)

#: Numeric/level knobs whose ambient value changes observable behaviour
#: without relocating anything. ``TIGERHARNESS_LOG_LEVEL`` reconfigures
#: the root logger, which ``caplog`` assertions sit on top of. (The
#: sweep's busy-vs-crashed knob, ``TIGERHARNESS_JOURNAL_STUCK_TIMEOUT``,
#: went with the heartbeat: liveness is the claiming process now, which
#: the ``sandbox_proc`` fixture below fakes.)
TUNING_ENV_VARS = (
    "TIGERHARNESS_LOG_LEVEL",
)

#: Claude Code session markers, ambient in the very sessions that run this
#: suite. ``CLAUDE_PROJECT_DIR`` is set in every Claude Code session and is
#: the hard-limits guard's team root (``hard_limits.py``).
#: ``TIGERHARNESS_RC_UNIT`` is set by a team's Remote Control unit in every
#: phone session; ambient, it makes ``remote_control.install`` defer
#: restarts and ``remove``/``dismiss`` refuse (ADR 0014);
#: ``TIGERHARNESS_WORKER_UNIT`` does the same for a team's worker server
#: (``tigerharness.worker``). ``VIRTUAL_ENV``
#: (set by ``uv run`` and any activated venv) is dropped from the PATH that
#: ``sd.service_path`` bakes into a unit. ``CLAUDE_PID`` and
#: ``CLAUDE_CODE_SESSION_ID`` name the session's ``claude`` process and the
#: session itself in every Claude Code shell; ``journal.owner`` records
#: them in a claim's owner, so ambient they would make a claim's owner
#: depend on who runs the suite. ``CLAUDE_CODE_SESSION_ATTENDED`` (``1`` in
#: a session a person is in, ``0`` under ``claude -p``) and the
#: ``TIGERHARNESS_BOARD_WATCH`` off switch decide whether ``board_watch``
#: starts; ambient, they would decide it for every test.
#: ``UV_RUN_RECURSION_DEPTH`` is set by ``uv run``, which is how the suite
#: is run; ``init`` reads it to word its hints.
SESSION_ENV_VARS = (
    "CLAUDE_PROJECT_DIR",
    "TIGERHARNESS_RC_UNIT",
    "TIGERHARNESS_WORKER_UNIT",
    "TIGERHARNESS_HELPER_BESIDE",  # ``helper start`` sets it (helpers.usage)
    "TIGERHARNESS_HELPER_KEPT",  # and this one (helpers.renew)
    "VIRTUAL_ENV",
    "CLAUDE_PID",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_CODE_SESSION_ATTENDED",
    "TIGERHARNESS_BOARD_WATCH",
    "UV_RUN_RECURSION_DEPTH",
)

#: The drive timer's family (ADR 0014). ``TIGERHARNESS_DRIVE_UNIT`` is set
#: by a team's drive unit in every drive session; ambient, it makes
#: ``drive_timer.remove`` and ``dismiss`` refuse and turns on ``journal
#: claim``'s billing check. The two API-key variables and
#: ``ANTHROPIC_PROFILE`` are what ``billing.billing_check`` looks for, with
#: the ``CLAUDE_CODE_USE_*`` provider switches (scrubbed as a family, by
#: prefix: :data:`SCRUBBED_ENV_PREFIXES`): ambient in a dev shell, they
#: would turn every "work is due" answer into a billing refusal.
#: ``CLAUDE_CONFIG_DIR`` moves the user settings and
#: ``.claude.json`` that check reads; ambient, it would point the check at
#: the host's real files instead of the sandboxed home.
#: ``CLAUDE_CODE_OAUTH_TOKEN`` (a ``claude setup-token`` token) decides
#: whether an ``oauth_token`` login counts as the subscription; ambient, it
#: would accept answers a test means to refuse.
#: The ``billing.NON_PROVIDER_SWITCHES`` names are ``CLAUDE_CODE_USE_*``
#: feature switches the check skips; the prefix scrub unsets them already,
#: and they are listed so each literal is a recorded decision.
#: ``SERVICE_RESULT`` / ``EXIT_CODE`` / ``EXIT_STATUS`` are what systemd
#: hands ``drive-timer report``; ambient, a test of the default environment
#: would report a failure that never happened. ``INVOCATION_ID``, which
#: systemd sets in every unit, is what ties a drive's feed record to its
#: report; ambient in a drive's own test run, it would differ from a test's.
#: ``JOURNAL_STREAM``, which systemd sets in every unit that logs, is how a
#: check or a drive knows that its stderr is the system log, where it names
#: the code it runs on. ``CLAUDE_CODE_SAFE_MODE`` and ``CLAUDE_CODE_SIMPLE``
#: turn every hook off, so ``drive-timer run`` starts claude without them
#: and says so; ambient, every drive test would print that line. So it does
#: for ``guard_check.START_ENV`` (``CLAUDE_CODE_SHELL_PREFIX``, the shell's
#: and glibc's loader names), and a user manager here sets
#: ``LD_LIBRARY_PATH`` and ``TZDIR``. ``guard_check.ROUTE_ENV`` (the base
#: URL, the proxies, the two TLS names) decides what a drive's settings
#: empty; ambient (a proxy in a dev shell), the settings a test builds
#: would differ from the ones it expects.
DRIVE_ENV_VARS = (
    "TIGERHARNESS_DRIVE_UNIT",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_PROFILE",
    "CLAUDE_CONFIG_DIR",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_USE_NATIVE_FILE_SEARCH",
    "CLAUDE_CODE_USE_POWERSHELL_TOOL",
    "CLAUDE_CODE_USE_COWORK_PLUGINS",
    "CLAUDE_CODE_USE_CCR_V2",
    "SERVICE_RESULT",
    "EXIT_CODE",
    "EXIT_STATUS",
    "INVOCATION_ID",
    "JOURNAL_STREAM",
    "CLAUDE_CODE_SAFE_MODE",
    "CLAUDE_CODE_SIMPLE",
    *sorted(START_ENV),
    *sorted(ROUTE_ENV),
)

#: ``tigerharness ask`` (ADR 0014). With either key set, ``codex exec``
#: bills the OpenAI API, so ``ask codex`` refuses (exit 3); ambient in a
#: dev shell, they would turn every ``ask codex`` test into that refusal.
#: ``CODEX_HOME`` moves the ``auth.json`` that check also reads; ambient,
#: it would point the check at the host's real Codex login.
#: ``CODEX_SESSION_ID`` is the session a claim asks the guard's mark of, and
#: ``CODEX_THREAD_ID`` tells its sub-agents' shells from its own.
ASK_ENV_VARS = (
    "OPENAI_API_KEY",
    "CODEX_API_KEY",
    "CODEX_HOME",
    "CODEX_SESSION_ID",
    "CODEX_THREAD_ID",
)

#: Families matched by prefix, unset whatever the suffix: Claude Code turns
#: on a cloud provider for any ``CLAUDE_CODE_USE_<PROVIDER>``, and
#: ``billing.env_sources`` matches them the same way.
SCRUBBED_ENV_PREFIXES = ("CLAUDE_CODE_USE_",)

#: Everything the autouse fixture unsets.
SCRUBBED_ENV_VARS = (
    SLACK_ENV_VARS + TLS_ENV_VARS + PATH_ROOT_ENV_VARS
    + TUNING_ENV_VARS + SESSION_ENV_VARS + DRIVE_ENV_VARS + ASK_ENV_VARS
)

#: ---------------------------------------------------------------------------
#: The two exemption registers below are what make
#: ``tests/test_env_hygiene.py`` an enforced invariant rather than a bigger
#: list. That guard reads the package source for every env-var-shaped literal
#: and requires each one to appear either in ``SCRUBBED_ENV_VARS`` or here.
#: Scrubbing is not the goal; the goal is that no variable is present by
#: *oversight*. An entry here with a reason is a complete answer -- an entry
#: missing from both is the bug.
#: ---------------------------------------------------------------------------

#: Env var names the package contains but deliberately does **not** scrub,
#: because no code path reads them from ``os.environ``. Scrubbing them would
#: be inert padding that implies a protection that is not there.
EXEMPT_ENV_VARS = {
    # What ``helper start`` gives Claude Code (vendors/claude/helper.py).
    "CLAUDE_CODE_MAX_RETRIES": "set for the helper's session, never read",
    "CLAUDE_CODE_RETRY_WATCHDOG": "set for the helper's session, never read",
    # git's: a renewal of a helper runs its steps with it (helpers.renew).
    "GIT_TERMINAL_PROMPT": "set for a renewal's steps, never read",
    # Claude Code's switch that sends every helper to the background: the
    # worker unit unsets it and the worker settings set it to "" (worker.
    # FORKED_HELPERS_ENV). Named, never read from os.environ.
    "CLAUDE_CODE_FORK_SUBAGENT":
        "named for the worker unit to unset and its settings to blank, never read",
    # Claude Code's agent-teams switch: the same (worker.AGENT_TEAMS_ENV).
    "CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS":
        "named for the worker unit to unset and its settings to blank, never read",
    # Claude Code's compaction: the worker settings set its size, and what
    # would undo that is unset and blanked (worker.AUTO_COMPACT_ENV and
    # COMPACT_BLANKS). Named, never read from os.environ.
    "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "set in a worker's settings, never read",
    "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE":
        "named for the worker unit to unset and its settings to blank, never read",
    "DISABLE_AUTO_COMPACT":
        "named for the worker unit to unset and its settings to blank, never read",
    "DISABLE_COMPACT":
        "named for the worker unit to unset and its settings to blank, never read",
    # Never read. 0.6.x ``init`` wrote it into a team's
    # ``.claude/settings.json`` env; 0.7 writes it nowhere, and it survives
    # only as the settings ``env`` key ``init --refresh`` names as a
    # leftover (``claude_setup._PERSONAS_CONFIG_KEY``, matched in the file, never
    # os.environ). Ambient on an old team's box and harmless there.
    "TIGERHARNESS_PERSONAS_CONFIG":
        "settings.json env key init --refresh names as a leftover, never read",
    # Retired with the Slack rail (ADR 0014). It survives only as text:
    # the shipped AGENTS.md passage ``init --refresh`` looks for and
    # replaces (``init._AGENTS_MD_PASSAGES``), and the leftover ``.env``
    # key that refresh names (``init.leftover_notes``, reading the file,
    # never os.environ). Nothing reads its value.
    "TIGERHARNESS_JOURNAL_SLACK_DRIVES":
        "matched as text (AGENTS.md passage, leftover .env key), never read",
    # Retired with the inbound Slack bridge (phase 5). Each survives only
    # as a ``configs/.env`` key name that ``init --refresh`` reports
    # (``init._BRIDGE_ENV_KEYS``, matched against the file's lines, never
    # os.environ). Nothing reads a value.
    "SLACK_APP_TOKEN":
        "leftover .env key name init --refresh reports, never read",
    "TIGER_MEMORY_CLI":
        "leftover .env key name init --refresh reports, never read",
    # helper setup writes it into a helper clone's Claude Code settings
    # (vendors/claude/sandbox.py:block), for the session's commands; never read.
    "UV_CACHE_DIR":
        "written into a clone's Claude Code settings by setup, never read",
    # The push scan (helpers/helper.py _git, asking_env) sets these for the
    # git it runs; it never reads their values.
    **{name: "set for the push scan's git, never read"
       for name in ("GIT_CONFIG_NOSYSTEM", "GIT_GRAFT_FILE",
                    "GIT_HTTP_PROXY_AUTHMETHOD")},
    # An update's steps get them when they are set (helpers/pinned.py KEEP);
    # their values are never read.
    **{name: "passed on to a helper's update's steps, never read"
       for name in ("LC_ALL", "NO_PROXY", "DBUS_SESSION_BUS_ADDRESS")},
    # helpers/project.py (git) leaves these out of the environment of the
    # git it runs in a clone, so that the clone alone names the repository
    # (git sets GIT_DIR for a hook); it never reads their values.
    **{name: "left out for the git project.py runs, never read"
       for name in ("GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG_COUNT",
                    "GIT_CONFIG_PARAMETERS", "GIT_IMPLICIT_WORK_TREE",
                    "GIT_INDEX_FILE", "GIT_NO_REPLACE_OBJECTS",
                    "GIT_OBJECT_DIRECTORY", "GIT_PREFIX",
                    "GIT_REPLACE_REF_BASE", "GIT_SHALLOW_FILE",
                    "GIT_WORK_TREE")},
    # The hard-limits guard looks for these in a Bash command line's text
    # (set for a push, they change where it goes: hard_limits.py
    # _ROUTE_VARIABLES, and any GIT_CONFIG*). It never reads their values.
    **{name: "matched in a Bash command line by the guard, never read"
       for name in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_SSH",
                    "GIT_SSH_COMMAND", "XDG_CONFIG_HOME", "GIT_CONFIG",
                    "GIT_PROXY_COMMAND", "GIT_SSL_NO_VERIFY",
                    "GIT_SSL_CAINFO", "GIT_SSL_CAPATH", "GIT_EXEC_PATH",
                    "CURL_CA_BUNDLE", "NIX_SSL_CERT_FILE")},
}

#: Literals that match the env-var *shape* but are not environment variables.
#: Identifiers re-exported through ``__all__`` are excluded structurally by
#: :func:`tests.env_hygiene.env_name_literals`; these are the rest, each a
#: string used as data.
NOT_ENV_VAR_LITERALS = {
    "PROMPT_FILE": "argparse metavar of the prompt argument (ask.py)",
    "TASK_ID": "argparse metavar of journal new --after (journal/cli.py)",
    "AFTER_ID": "argparse metavar of journal after's ids (journal/cli.py)",
    "USER_UNIT": "field of a systemd journal entry (units.py)",
    "O_PATH": "an os flag's name, looked up with getattr (board_watch.py)",
    "SC_PAGE_SIZE": "an os.sysconf name (remote_control._physical_memory)",
    "SC_PHYS_PAGES": "an os.sysconf name (remote_control._physical_memory)",
    "SC_CLK_TCK": "an os.sysconf name (worker_session.uptime_ticks, "
                  "worker_hook.session_started)",
}

#: Scrubbed names that do **not** appear in the package source, kept on
#: purpose. Asserted by the guard's reverse direction so a genuinely dead
#: entry cannot accumulate unnoticed behind this one.
SCRUBBED_NOT_IN_SOURCE = {
    # Names in ``guard_check.START_ENV`` that the scan's shape does not
    # match (no ``_``, or a trailing one): read beneath us, by glibc or by
    # the shell a hook runs in.
    **{name: "glibc or the shell reads it; guard_check.START_ENV names it"
       for name in sorted(START_ENV)
       if "_" not in name or name.endswith("_")},
    # The lowercase proxy names in ``guard_check.ROUTE_ENV``: the scan's
    # shape is upper case, and Claude Code's proxy code reads them beneath us.
    **{name: "a proxy name in lower case; guard_check.ROUTE_ENV names it"
       for name in sorted(ROUTE_ENV) if name.islower()},
}


def _adapters_own() -> tuple[str, ...]:
    """The variables that only an adapter added since the first two names
    (its tool's own): scrubbed as they are, so that adding an AI vendor
    needs no line here (``docs/add-a-vendor.md``)."""
    from tests.env_hygiene import PACKAGE_ROOT, env_name_literals
    from tigerharness.vendors import VENDORS

    found = {name for vendor, line in VENDORS.items()
             if vendor not in ("claude", "chatgpt")
             for name in env_name_literals(
                 PACKAGE_ROOT / "vendors" / line.folder)}
    return tuple(sorted(found - {*SCRUBBED_ENV_VARS, *EXEMPT_ENV_VARS,
                                 *NOT_ENV_VAR_LITERALS}))


ADAPTER_ENV_VARS = _adapters_own()
SCRUBBED_ENV_VARS += ADAPTER_ENV_VARS


def scrub_env(
    monkeypatch: pytest.MonkeyPatch, names=SCRUBBED_ENV_VARS,
    prefixes=SCRUBBED_ENV_PREFIXES,
) -> None:
    """Unset *names*, and every variable starting with one of *prefixes*,
    from the environment via *monkeypatch* (no-op if absent)."""
    for var in names:
        monkeypatch.delenv(var, raising=False)
    for var in [v for v in os.environ if v.startswith(tuple(prefixes))]:
        monkeypatch.delenv(var)


@pytest.fixture
def registry(tmp_path_factory: pytest.TempPathFactory,
             monkeypatch: pytest.MonkeyPatch):
    """A registry of shipped versions of the test's own, in place of the
    package's (:mod:`tigerharness.shipped`): ``registry(area, *hashes)``
    registers each hash; no other version of anything is registered."""
    from tigerharness import shipped

    root = tmp_path_factory.mktemp("shipped")
    monkeypatch.setattr(shipped, "ROOT", root)

    def register(area: str, *hashes: str) -> None:
        folder = root / area
        folder.mkdir(parents=True, exist_ok=True)
        for sha in hashes:
            (folder / sha).write_text(sha + "\n", encoding="utf-8")

    return register


@contextlib.contextmanager
def signals_blocked() -> "Iterator[None]":
    """Block every signal in this thread. A thread or process started
    inside keeps them blocked for good, so start here any thread that runs
    beside ``drive_timer.run_drive`` in one process: a SIGCHLD such a
    thread takes is lost, and ``drive_timer._wait`` waits for ever."""
    before = signal.pthread_sigmask(signal.SIG_BLOCK, signal.valid_signals())
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, before)


@pytest.hookimpl(wrapper=True)
def pytest_sessionstart(
    session: pytest.Session,
) -> "Generator[None, object, object]":
    """A signal sent to a test's process reaches the test's thread, with
    ``-n`` too.

    Under pytest-xdist each test process has a second thread, execnet's,
    started before this file is read. The kernel gives a signal the main
    thread blocks to any thread that does not: a SIGTERM a test means to
    leave pending killed the process there, and a SIGCHLD lost there
    leaves ``drive_timer._wait`` waiting for ever. A thread starts with
    its maker's signal mask, and so does a process: the workers start
    (inside this hook) with every signal blocked, and each one unblocks
    them here, in its main thread alone."""
    if hasattr(session.config, "workerinput"):  # an xdist worker
        signal.pthread_sigmask(signal.SIG_SETMASK, ())
        return (yield)
    with signals_blocked():
        return (yield)


_SANDBOX_NUMBERS = itertools.count()
#: Folders of tests that have ended, not deleted yet: every sandbox, and
#: the ``tmp_path`` of each test that did not fail.
_FINISHED_SANDBOXES: list["Path"] = []
#: What ``shutil.rmtree`` calls, as this file found it. A stand-in a test
#: put in (a fake ``os.scandir`` or ``os.unlink``) may still be there
#: when its fixtures end, and would fail the delete, or count it as the
#: code's; so a sandbox is deleted only while each of these is the one
#: found here, and otherwise at the next chance.
_RMTREE_CALLS = tuple(
    (module, name, getattr(module, name))
    for module, names in (
        (shutil, ("rmtree",)),
        (os, ("lstat", "stat", "fstat", "open", "close", "scandir",
              "rmdir", "unlink")),
        (os.path, ("join", "islink", "samestat")))
    for name in names)


def delete_finished_sandboxes() -> None:
    """Delete the folders of the tests that have ended
    (:data:`_FINISHED_SANDBOXES`), unless a stand-in is in place of
    something ``shutil.rmtree`` calls."""
    if all(getattr(module, name) is found
           for module, name, found in _RMTREE_CALLS):
        while _FINISHED_SANDBOXES:
            shutil.rmtree(_FINISHED_SANDBOXES.pop(), ignore_errors=True)


@pytest.fixture(scope="session")
def _sandboxes(
    tmp_path_factory: pytest.TempPathFactory,
) -> "Iterator[Path]":
    """The folder that holds every test's :func:`sandbox_folder`."""
    yield tmp_path_factory.mktemp("sandboxes")
    delete_finished_sandboxes()


@pytest.fixture
def sandbox_folder(_sandboxes: "Path") -> "Iterator[Callable[[str], Path]]":
    """This test's own folders for the autouse sandboxes below:
    ``sandbox_folder(name)`` makes ``<this test's folder>/<name>``.

    They sit in one folder per test, not in pytest's base folder, where
    each test's ``tmp_path`` is: eleven there for every test made it
    hold 100,000 folders by the end of a run, and code that looks at a
    folder's neighbours (``init``'s search for a checkout nearby) read
    them all, for every team a test made.

    The folder is deleted when the next test starts: about twenty
    entries a test, 200,000 a run, which a later pytest run on this
    computer, any run, even of one test, otherwise deletes when it ends,
    cold, in 40 seconds or more. What cannot go (a test made a folder
    unwritable) is left to pytest's own clean-up."""
    delete_finished_sandboxes()
    root = _sandboxes / str(next(_SANDBOX_NUMBERS))
    root.mkdir()

    def make(name: str) -> "Path":
        folder = root / name
        folder.mkdir()
        return folder

    yield make
    _FINISHED_SANDBOXES.append(root)


#: Whether no phase of a test failed so far.
_NOT_FAILED = pytest.StashKey[bool]()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item,
) -> "Generator[None, pytest.TestReport, pytest.TestReport]":
    """Note for :func:`tmp_path` whether the test failed."""
    report = yield
    item.stash[_NOT_FAILED] = (item.stash.get(_NOT_FAILED, True)
                               and not report.failed)
    return report


@pytest.fixture
def tmp_path(tmp_path: "Path", request: pytest.FixtureRequest,
             ) -> "Iterator[Path]":
    """pytest's own ``tmp_path``, kept only when the test failed: a run
    left 700 MB in /tmp, and pytest keeps three. (One that fails only
    while its fixtures end loses it: it is not known here yet.) Deleted as the sandboxes
    are, not by pytest's ``tmp_path_retention_policy``, whose ``rmtree``
    would run into a test's stand-ins."""
    yield tmp_path
    if request.node.stash.get(_NOT_FAILED, False):
        _FINISHED_SANDBOXES.append(tmp_path)


@pytest.fixture(autouse=True)
def scrub_ambient_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Autouse: scrub every ``*_ENV_VARS`` family before every test (a
    no-op in a clean env)."""
    scrub_env(monkeypatch)


#: How argparse lays out help and usage depends on the shell that runs the
#: suite: it wraps at ``COLUMNS``, and from Python 3.14 it colors them when
#: ``FORCE_COLOR`` or ``PYTHON_COLORS=1`` asks. A test that reads help text
#: then fails with nothing broken: measured 2026-12-22, ``COLUMNS=116`` or
#: ``173`` split ``--five-hour`` in the drive-timer help, and ``FORCE_COLOR=1``
#: on 3.15 colored notify's usage line. So every test sees what CI sees:
#: 80 columns and no color. ``PYTHON_COLORS=0`` beats every other color
#: setting in Python, but Python started with ``-I`` or ``-E`` (the hooks)
#: skips it, so ``NO_COLOR`` too, which such a child still reads. A test
#: about width or color sets its own. (Named so ``test_env_hygiene`` does
#: not take it for a scrub family.)
PLAIN_HELP_ENV = {"COLUMNS": "80", "PYTHON_COLORS": "0", "NO_COLOR": "1"}


@pytest.fixture(autouse=True)
def plain_help_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """Autouse: help text is 80 columns wide and has no color, whatever the
    caller's terminal settings (:data:`PLAIN_HELP_ENV`)."""
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    for name, value in PLAIN_HELP_ENV.items():
        monkeypatch.setenv(name, value)


#: Scrubbed, then set again by :func:`sandbox_state_home` to a temp folder.
#: (Named so ``test_env_hygiene`` does not take it for a scrub family.)
SANDBOXED_ENV_NAMES = ("XDG_STATE_HOME",)


@pytest.fixture(autouse=True)
def sandbox_state_home(
    scrub_ambient_env: None, monkeypatch: pytest.MonkeyPatch,
    sandbox_folder: "Callable[[str], Path]",
) -> "Path":
    """Autouse: the journal's last-resort root is a per-test temp folder.

    Scrubbing ``XDG_STATE_HOME`` alone left ``default_journal_root`` on
    its last rung, ``~/.local/state/tigerharness-journal``: the real
    one, whenever a test runs from a folder that is no team root (the
    checkout, where the suite starts). The notify tests post from there,
    so every run left its fake Slack failures in the real
    ``.notify_health.json``, where they read as a live one (2026-12-12).
    Returns the folder; the journal root under it does not exist until a
    test makes it."""
    state = sandbox_folder("state-home")
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    return state



@pytest.fixture(autouse=True)
def sandbox_notebook(monkeypatch: pytest.MonkeyPatch,
                     sandbox_folder: "Callable[[str], Path]") -> "Path":
    """Autouse: a helper's clone is a per-test folder, and the notebook's
    default sits under a per-test home (ADR 0017). ``helper setup`` writes
    the clone's ``.claude/settings.local.json``: never this checkout's
    own, nor the real ``~/.local/share``."""
    from tigerharness.helpers import notebook

    base = sandbox_folder("notebook")
    clone = base / "clone"
    clone.mkdir()
    monkeypatch.setattr(notebook, "clone_root", lambda run=None: clone)
    monkeypatch.setattr(notebook, "data_home", lambda: base / "share")
    return clone


@pytest.fixture(autouse=True)
def sandbox_config_root(monkeypatch: pytest.MonkeyPatch,
                        sandbox_folder: "Callable[[str], Path]") -> "Path":
    """Autouse: a helper command that finds its project (ADR 0018) reads
    and writes a per-test ``~/.config/tigerharness``, never the real one;
    so does a lead's, which finds its list there (``lead.find_list``).
    The drive feed follows the helpers after every check, and on a lead's
    computer the real list would make the suite talk to GitHub."""
    from tigerharness.helpers import project

    root = sandbox_folder("config") / "tigerharness"
    monkeypatch.setattr(project, "config_root", lambda: root)
    return root


#: The commit a helper's order starts from, in every test but those of
#: the choice itself.
START_COMMIT = "5" * 40


@pytest.fixture(autouse=True)
def an_order_starts_here(monkeypatch: pytest.MonkeyPatch) -> None:
    """Autouse: ``helper take`` asks GitHub for the project's base branch
    with git, in the clone it runs in, before it marks an order taken
    (:mod:`tigerharness.helpers.base`). Here every order starts from
    :data:`START_COMMIT`, the base's newest. ``tests/test_helper_base.py``
    calls the real choice, with repositories of its own."""
    from tigerharness.helpers import base

    monkeypatch.setattr(base, "choose", lambda *a, **k: base.Start(
        START_COMMIT, START_COMMIT))


@pytest.fixture(autouse=True)
def sandbox_systemd_user(
    monkeypatch: pytest.MonkeyPatch, sandbox_folder: "Callable[[str], Path]",
) -> list[list[str]]:
    """Autouse: the suite never writes a real unit or runs real ``systemctl``.

    ``tigerharness.remote_control`` writes units under
    ``~/.config/systemd/user`` and runs ``systemctl --user``, and ``init``
    calls it for every new team. Here the implicit unit directory becomes a
    per-test temp dir (an explicit ``home=`` still wins, which is how the
    dismiss tests point it at their own fake home), and the implicit
    ``systemctl`` becomes a recorder that succeeds without running
    anything, and is reported present. ``home=Path.home()`` (what
    ``dismiss`` passes by default) is sandboxed too, so no test reads the
    real unit directory. The returned list holds each recorded argv. Tests that check
    the calls themselves pass ``runner=`` and ``unit_dir=`` explicitly.
    ``tigerharness.drive_timer`` reaches all of this through the module,
    so it is covered too.

    The ``tigerharness`` on this process's PATH (the checkout's own venv,
    under ``uv run``) is hidden as well: ``sd.team_bin_dir``
    would otherwise bake it into every unit a test writes, and a test's
    result would depend on how the suite was started. Tests of that lookup
    pass ``which=``.

    ``drive_timer.install`` runs the team's ``tigerharness`` before it
    writes a unit (its preflight). The default runner becomes one that
    succeeds without running anything, so a test's fake binary is never
    executed; tests of the preflight pass ``probe=``.

    ``install`` also refuses when the team's hard-limits hook program
    (``python3``) is not on the unit's PATH, which is derived from this
    process's PATH. Whether that finds one depends on the host, so the
    check finds nothing missing here; its tests call the real one. The
    same goes for ``systemctl`` on the unit's PATH (the dispatcher runs
    it): found here, and its tests call the real check.

    ``tigerharness.units`` also reads the user's systemd journal, which is
    empty here, and this process's control groups, which name no unit.
    ``drive_timer``'s report reads its control group's memory counters
    after a unit runs out of memory: here there is none to read; its tests
    point it at files of their own.

    ``drive_timer`` and ``units`` load only on Linux (``signal.sigwaitinfo``).
    On a Mac, where only the helper's tests run (ADR 0015, rule 7), no test
    can reach them, so they are left alone there.
    """
    import subprocess
    import sys

    from tigerharness import systemd as sd

    calls: list[list[str]] = []
    sandbox = sandbox_folder("systemd-user")
    real_unit_dir = sd.default_unit_dir

    from pathlib import Path

    def _unit_dir(home=None):
        if home is None or Path(home) == Path.home():
            return sandbox
        return real_unit_dir(home)

    def _record(args: list[str], timeout: float = 0,
                ) -> "subprocess.CompletedProcess[str]":
        calls.append(list(args))
        return subprocess.CompletedProcess(
            ["systemctl", "--user", *args], 0, "", ""
        )

    monkeypatch.setattr(sd, "default_unit_dir", _unit_dir)
    monkeypatch.setattr(sd, "_systemctl", _record)
    monkeypatch.setattr(sd, "_have_systemctl", lambda: True)
    monkeypatch.setattr(sd, "_which_tigerharness", lambda: None)
    if not sys.platform.startswith("linux"):
        return calls

    from tigerharness import drive_timer, units
    from tigerharness.vendors.claude import command

    monkeypatch.setattr(
        drive_timer, "_probe",
        lambda argv: subprocess.CompletedProcess(argv, 0, "", ""),
    )
    monkeypatch.setattr(command, "guard_lacks",
                        lambda team_dir, path_env: [])
    monkeypatch.setattr(drive_timer, "_systemctl_on", lambda path_env: True)
    monkeypatch.setattr(drive_timer, "_has_terminal", lambda: False)
    monkeypatch.setattr(
        units, "_journalctl",
        lambda args: subprocess.CompletedProcess(args, 0, "", ""))
    monkeypatch.setattr(units, "_own_cgroup", lambda: "")
    monkeypatch.setattr(drive_timer, "PROC_CGROUP", sandbox / "no-cgroup")
    return calls


@pytest.fixture(autouse=True)
def sandbox_drive_slots(
    monkeypatch: pytest.MonkeyPatch, sandbox_folder: "Callable[[str], Path]",
) -> "Path":
    """Autouse: the drive limit and the drive slots live under a per-test
    home, never the real ``~/.config/tigerharness`` and
    ``~/.local/state/tigerharness``. A test suite run inside a drive (the
    drive timer's own session runs it) would otherwise count against, or
    change, the limit every team on this computer shares. Returns that
    home."""
    from tigerharness import drive_slots

    home = sandbox_folder("slots-home")
    monkeypatch.setattr(drive_slots, "_home", lambda: home)
    return home


@pytest.fixture(autouse=True)
def sandbox_worker_home(
    monkeypatch: pytest.MonkeyPatch, sandbox_folder: "Callable[[str], Path]",
) -> "Path":
    """Autouse: the records of refused worker sessions
    (``worker_session``) live under a per-test home: it takes the home
    from the passwd entry, never ``$HOME``, so nothing else would keep a
    test off the real ``~/.local/state/tigerharness/workers``. Returns
    that home."""
    from tigerharness import worker_session

    home = sandbox_folder("worker-home")
    monkeypatch.setattr(worker_session, "passwd_home", lambda: home)
    return home


@pytest.fixture(autouse=True)
def sandbox_claude_home(
    monkeypatch: pytest.MonkeyPatch, sandbox_folder: "Callable[[str], Path]",
) -> "Path":
    """Autouse: ``billing.billing_check`` never reads the real
    ``~/.claude/settings.json`` or ``~/.claude.json``. Its default home
    becomes an empty per-test folder, so an ``apiKeyHelper`` or a Console
    key on the host cannot turn a "work is due" test into a billing
    refusal. Returned, for tests that write settings
    there; an explicit ``home=`` still wins."""
    from tigerharness import billing
    from tigerharness.vendors.codex import billing as codex_billing

    home = sandbox_folder("claude-home")
    monkeypatch.setattr(billing, "_default_home", lambda: home)
    # Codex's check looks where Claude's does, a test's own stand-in too.
    monkeypatch.setattr(codex_billing, "_default_home",
                        lambda: billing._default_home())
    return home


class CodexAccount:
    """What the stand-in for ``codex app-server`` says: a ChatGPT login with
    a plan used to 12 and 34 percent and no credits. A test changes it."""

    def __init__(self) -> None:
        self.asked = 0
        self.fails: BaseException | None = None
        self.answers = {
            2: {"id": 2, "result": {"account": {
                "type": "chatgpt", "planType": "plus"}}},
            3: {"id": 3, "result": {"rateLimits": {
                "primary": {"usedPercent": 12, "windowDurationMins": 300,
                            "resetsAt": None},
                "secondary": {"usedPercent": 34, "windowDurationMins": 10080,
                              "resetsAt": None},
                "credits": {"hasCredits": False, "unlimited": False,
                            "balance": None}}}}}

    @property
    def limits(self) -> dict:
        return self.answers[3]["result"]["rateLimits"]

    def run(self, argv, env, timeout):
        self.asked += 1
        if self.fails is not None:
            raise self.fails
        return self.answers


@pytest.fixture(scope="session")
def _codex_bin(tmp_path_factory: pytest.TempPathFactory) -> "Path":
    """A folder with a ``codex`` that only says it is a stand-in."""
    folder = tmp_path_factory.mktemp("codex-bin")
    (folder / "codex").write_text(
        "#!/bin/sh\necho 'the suite has no real codex' >&2\nexit 97\n")
    (folder / "codex").chmod(0o755)
    return folder


@pytest.fixture(autouse=True)
def sandbox_codex(monkeypatch: pytest.MonkeyPatch,
                  _codex_bin: "Path") -> CodexAccount:
    """Autouse: no test asks the real ``codex`` who pays, or finds it: a
    stand-in is first on PATH, so a test says the same on a computer without
    Codex (GitHub's runners) as on one with it. Returns the account's
    stand-in."""
    from tigerharness.vendors.codex import account

    monkeypatch.setenv("PATH", str(_codex_bin), prepend=os.pathsep)
    said = CodexAccount()
    monkeypatch.setattr(account, "_run_codex", said.run)
    return said


@pytest.fixture(autouse=True)
def sandbox_helper_home(
    monkeypatch: pytest.MonkeyPatch, sandbox_folder: "Callable[[str], Path]",
) -> "Path":
    """Autouse: a helper command finds its trust file in a per-test home
    folder, never the login's real one (``github.real_home`` reads the
    password entry, not ``$HOME``)."""
    from tigerharness.helpers import github

    home = sandbox_folder("helper-home")
    monkeypatch.setattr(github, "real_home", lambda: home)
    return home


@pytest.fixture(autouse=True)
def sandbox_helper_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """Autouse: ``helper start`` never starts a real reader or becomes a
    real ``claude`` (the docs' command checks run the real dispatch). A
    test that means to start them passes its own."""
    from tigerharness.helpers import usage

    def refused(*args, **kwargs):
        raise AssertionError(f"a test started a real process: {args!r}")
    monkeypatch.setattr(usage, "_spawn", refused)
    monkeypatch.setattr(usage, "_execv", refused)


@pytest.fixture(autouse=True)
def sandbox_helper_install(monkeypatch: pytest.MonkeyPatch) -> None:
    """Autouse: the tests run from a checkout's editable install, which
    setup refuses (given --config too); they stand in for an installed
    one."""
    from tigerharness.helpers import project

    monkeypatch.setattr(project, "editable", lambda: False)
    monkeypatch.setattr(project, "other_source", lambda: "")


@pytest.fixture(autouse=True)
def sandbox_worker_cgroup(monkeypatch: pytest.MonkeyPatch,
                          sandbox_folder: "Callable[[str], Path]") -> None:
    """Autouse: ``journal claim`` tells a worker by its control group too
    (``journal.cli._in_a_worker``); a suite run inside a worker unit must
    not turn every claim test into a worker's. It reads an empty folder
    in place of ``/proc``; a test that wants one repoints ``cli.PROC``."""
    from tigerharness.journal import cli

    monkeypatch.setattr(cli, "PROC", sandbox_folder("no-proc"))


@pytest.fixture(autouse=True)
def sandbox_worker_signals(monkeypatch: pytest.MonkeyPatch) -> None:
    """Autouse: ``worker_end`` never signals a real process. Its tests list
    processes from the suite's fake ``/proc``, whose pids may be real
    processes of this computer; a test that ends processes passes a
    signaller of its own (a fake one, or the real one for processes it
    started itself)."""
    import sys

    if not sys.platform.startswith("linux"):
        return
    from tigerharness import worker_end

    class Refused:
        def open(self, pid: int) -> int:
            raise AssertionError(f"a test would signal process {pid}")

        send = close = open
    monkeypatch.setattr(worker_end, "SIGNALLER", Refused())


@pytest.fixture(autouse=True)
def sandbox_open_homes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Autouse: setup reads no real login's home folder; a test that
    wants some patches ``reach.open_homes`` itself."""
    from tigerharness.helpers import reach

    monkeypatch.setattr(reach, "open_homes",
                        lambda own, top, programs=(): [])


#: What the sandboxed ``claude auth status`` prints by default: a
#: subscription login.
SUBSCRIPTION_AUTH_STATUS = (
    '{"loggedIn": true, "authMethod": "claude.ai", "apiProvider": "firstParty"}'
)


@pytest.fixture(autouse=True)
def sandbox_auth_status(
    monkeypatch: pytest.MonkeyPatch, sandbox_folder: "Callable[[str], Path]",
) -> list[list[str]]:
    """Autouse: ``billing.billing_check`` never runs a real ``claude auth
    status`` and never reads the host's managed settings. ``claude``
    resolves to a fake path, the runner answers with a subscription login
    (:data:`SUBSCRIPTION_AUTH_STATUS`), and the managed-settings folder is
    an empty per-test one. Returns the argv of every run; a test that
    needs another answer patches ``billing._run_auth_status`` itself."""
    import subprocess

    from tigerharness import billing

    calls: list[list[str]] = []

    def _run(argv, cwd, timeout):
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, SUBSCRIPTION_AUTH_STATUS, "")

    monkeypatch.setattr(billing, "_claude_path", lambda: "/sandbox/bin/claude")
    monkeypatch.setattr(billing, "_run_auth_status", _run)
    managed = sandbox_folder("managed")
    monkeypatch.setattr(billing, "_managed_dir", lambda: managed)
    return calls


def guard_team(team: "Path") -> "Path":
    """Give *team* the hard-limits guard as ``init`` installs it: the hook
    file and its ``.claude/settings.json`` entry. ``drive-timer run``
    starts no drive without it (:mod:`tigerharness.guard_check`), so every
    test that runs one builds its team with this."""
    import json

    from tigerharness.vendors.claude import setup as claude_setup

    (team / ".claude").mkdir(parents=True, exist_ok=True)
    (team / ".claude" / "settings.json").write_text(json.dumps(
        {"hooks": {"PreToolUse": [claude_setup.HARD_LIMITS_HOOK_ENTRY]}}, indent=2) + "\n")
    assert claude_setup.install_hard_limits_hook(team) == "created"
    return team


#: Stands in for ``claude`` where ``drive-timer run`` starts a real child:
#: run puts the hard-limits guard first in claude's command
#: (``--settings <json>``, :func:`tigerharness.guard_check.guarded_argv`),
#: which ``sh`` or ``python`` would refuse. It exits 97 unless it got the
#: guard there, with the web reader and its rule after it
#: (:mod:`tigerharness.web_check`), so a test through it fails when the
#: guard goes missing; then it drops those words and runs the rest. A
#: ``-c`` in a drive's command is claude's ``--continue``, which run
#: refuses: a test writes ``+c`` for the ``-c`` of the ``python`` or ``sh``
#: it runs in claude's place, and the shim gives it ``-c``. Run as the tool
#: check's probe (:data:`tigerharness.tool_check.PROBE_FLAGS` last), it
#: answers as claude 2.1.346 does (:data:`SHIM_PROBE`), and runs nothing.
_CLAUDE_SHIM = """#!/bin/sh
case "$1 $2" in
  "--settings {"*hard_limits.py*web_check.py*)
    case "$3 $4 $5 $6" in
      "--strict-mcp-config --agents {"*web-reader*" --append-system-prompt")
        for word; do a=${b-}; b=${c-}; c=${d-}; d=$word; done
        if [ "$a $b $c $d" = "--output-format stream-json --verbose --no-session-persistence" ]; then
          exec PYTHON -I -c 'PROBE' "$@"
        fi
        shift 7
        if [ "${2-}" = +c ]; then
          program=$1; shift 2; exec "$program" -c "$@"
        fi
        exec "$@" ;;
    esac ;;
esac
echo "claude shim: the guard, --strict-mcp-config and the web reader were not given first" >&2
exit 97
"""
#: The tools claude 2.1.346 offers a guarded drive, the web reader in its
#: command (the tool check's probe, drive-box A1).
SHIM_TOOLS = ["Bash", "CronList", "Edit", "EnterWorktree", "ExitWorktree",
              "McpTaskCheck", "Monitor", "NotebookEdit", "Read",
              "ReportFindings", "ScheduleWakeup", "Skill", "Task", "TaskStop",
              "ToolSearch", "WebFetch", "WebSearch", "Write"]
#: What the shim runs as the probe: the ``SessionStart`` hooks of its
#: ``--settings``, then the start line, then a wait to be killed.
SHIM_PROBE = f"""
import json, subprocess, sys, time
settings = json.loads(sys.argv[2])
for entry in settings["hooks"].get("SessionStart", []):
    for hook in entry["hooks"]:
        subprocess.run(["/bin/sh", "-c", hook["command"]], check=True)
print(json.dumps({{"type": "system", "subtype": "init",
                  "tools": [{", ".join(f'"{t}"' for t in SHIM_TOOLS)}]}}),
      flush=True)
time.sleep(60)
"""


def claude_shim(folder: "Path") -> str:
    """The path of :data:`_CLAUDE_SHIM`, written into *folder*."""
    import shlex
    import sys

    assert "'" not in SHIM_PROBE
    path = folder / "claude-shim"
    path.write_text(_CLAUDE_SHIM.replace("PYTHON", shlex.quote(sys.executable))
                    .replace("PROBE", SHIM_PROBE))
    path.chmod(0o755)
    return str(path)


def usage_answer(five_hour: object = 10, weekly: object = 20, *,
                 resets_at: object = "2099-01-01T00:00:00+00:00") -> str:
    """What Claude Code prints for ``vendors.claude.limits.ASK_REQUEST``, with both
    limits used so far (in percent)."""
    import json

    def limit(percent: object) -> dict:
        return {"utilization": percent, "resets_at": resets_at}

    return json.dumps({"type": "control_response", "response": {
        "subtype": "success", "request_id": "usage", "response": {
            "subscription_type": "max", "rate_limits_available": True,
            "rate_limits": {"five_hour": limit(five_hour),
                            "seven_day": limit(weekly),
                            "seven_day_opus": None}}}}) + "\n"


class FakeUsage:
    """The sandboxed ``claude`` of ``vendors.claude.limits``: it answers *out*, or
    raises *error*, and keeps what each call was given."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.out = usage_answer()
        self.error: Exception | None = None

    def __call__(self, argv, cwd, request, timeout):
        import subprocess

        self.calls.append((argv, cwd, request, timeout))
        if self.error:
            raise self.error
        return subprocess.CompletedProcess(argv, 0, self.out, "")


@pytest.fixture(autouse=True)
def sandbox_usage(monkeypatch: pytest.MonkeyPatch) -> FakeUsage:
    """Autouse: ``usage_guard`` never runs a real ``claude``. The fake says
    the plan is hardly used; a test that needs another answer sets it on
    what this returns. Its files live under ``sandbox_drive_slots``'s
    home."""
    from tigerharness.vendors.claude import limits

    fake = FakeUsage()
    monkeypatch.setattr(limits, "_run_claude", fake)
    return fake


@pytest.fixture
def made_up_vendor(monkeypatch: pytest.MonkeyPatch) -> "Callable[..., Any]":
    """Lists a vendor ``made-up``, whose program is ``madeup``, that can
    run a team; called with an adapter's optional answers. Returns its
    adapter."""
    import sys
    from types import ModuleType

    from tigerharness import billing, vendors
    from tigerharness.vendors import answers

    def make(**given: object) -> "answers.Adapter":
        required = {name: object() for name in answers.REQUIRED}
        required["billing"] = lambda *a, **k: billing.BillingCheck()
        required["find"] = lambda: answers.Found("/bin/madeup", "1.0")
        required["ready"] = lambda team, words: []
        made = answers.Adapter(name="made-up", title="Made Up",
                               **{**required, **given})
        module = ModuleType("tigerharness.vendors.madeup")
        module.ADAPTER = made
        monkeypatch.setitem(sys.modules, module.__name__, module)
        line = vendors.Vendor("madeup", backend="made_up", cli="madeup")
        monkeypatch.setitem(vendors.VENDORS, "made-up", line)
        monkeypatch.setitem(vendors.VENDOR_BACKENDS, "made-up", "made_up")
        monkeypatch.setitem(vendors.VENDOR_CLIS, "made-up", "madeup")
        monkeypatch.setitem(vendors._VENDOR_ALIASES, "made-up", "made-up")
        return made

    return make


@pytest.fixture(autouse=True)
def sandbox_proc(
    monkeypatch: pytest.MonkeyPatch, sandbox_folder: "Callable[[str], Path]",
) -> "FakeProc":
    """Autouse: journal claim ownership (``journal.owner``) reads a fake
    ``/proc``, never the real one. The real tree depends on who runs the
    suite -- a Claude Code session, a CI runner, a container where pytest
    is pid 1 -- so a claim's owner, and whether a task reads as busy,
    would too. In the fake tree this test process's parent is a live
    ``claude`` session (``sandbox_proc.me``), so a claim the test makes
    records it and reads as busy; a test adds other processes, or kills
    them, through the returned :class:`~tests.journal.fakeproc.FakeProc`.
    """
    from tests.journal.fakeproc import FakeProc
    from tigerharness.journal import owner

    fake = FakeProc(sandbox_folder("proc"))
    fake.me()
    monkeypatch.setattr(owner, "PROC_ROOT", fake.root)
    return fake


@pytest.fixture
def deep_json_refused(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """``json.loads`` refuses a text nested a thousand deep or more, and it is
    noted here. Python itself refuses only from near 10,000 (3.12) or far
    more, and what a session may plant in a small record nests less deep: a
    reader that catches the ``RecursionError`` needs it forced."""
    real, refused = json.loads, []

    def loads(text, *args, **kw):
        said = text if isinstance(text, str) else bytes(text).decode("latin-1")
        if "[" * 1000 in said:
            refused.append(said)
            raise RecursionError("maximum recursion depth exceeded")
        return real(text, *args, **kw)
    monkeypatch.setattr(json, "loads", loads)
    return refused
