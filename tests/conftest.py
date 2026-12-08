"""Top-level pytest fixtures.

**Slack env guard (autouse).** Running the gated suite from a shell that
carries Slack state — a bridge session, a drive, or a dev shell that
sourced a lane ``.env`` — leaks Slack-family env vars into pytest, and
env-sensitive tests false-fail in both directions: with
``TIGERHARNESS_SLACK_THREAD_TS`` set ``claim --driver`` registers a drive
thread the test never asked for, and with ambient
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

import os

import pytest

#: Every Slack-family env var read from ``os.environ`` in ``src/`` (plus
#: SLACK_APP_TOKEN, which travels with SLACK_BOT_TOKEN in any sourced
#: ``.env``). Bridge-injected: THREAD_TS (per turn, see
#: ``slack_bridge/bridge.py``) and BRIDGES_CONFIG (process-wide index).
#: Notify-read: SLACK_ENV, BOT_TOKEN, CEO_USER_ID, both allowlist
#: spellings (canonical + legacy fallback). Path overrides:
#: SLACK_STATE_DIR (persistence), ATTACHMENT_DIR (downloader).
#: Channel overrides: BRIDGE_PROGRESS_CHANNEL and SLACK_NOTIFY_CHANNEL,
#: the turn-progress resolution chain (``slack_bridge/progress.py``).
#: Unscrubbed, a dev shell that exported an ops channel makes the
#: progress-is-inert tests pass for the wrong reason.
#: ``TIGERHARNESS_SLACK_CHANNEL`` joins them because it is THREAD_TS's
#: turn-scoped twin, exported by the bridge on every turn. Nothing in
#: ``src/`` reads it since ``journal defer`` went (ADR 0014); it stays
#: scrubbed so a dev shell's value cannot leak into the bridge env tests.
BRIDGE_ENV_VARS = (
    "TIGERHARNESS_SLACK_THREAD_TS",
    "TIGERHARNESS_SLACK_CHANNEL",
    "TIGERHARNESS_BRIDGES_CONFIG",
    "TIGERHARNESS_SLACK_ENV",
    "TIGERHARNESS_SLACK_STATE_DIR",
    "TIGERHARNESS_ATTACHMENT_DIR",
    "TIGERHARNESS_BRIDGE_PROGRESS_CHANNEL",
    "SLACK_NOTIFY_CHANNEL",
    "SLACK_APP_TOKEN",
    "SLACK_BOT_TOKEN",
    "SLACK_CEO_USER_ID",
    "SLACK_ALLOWED_USER_IDS",
    "ALLOWED_SLACK_USER_IDS",
)

#: The TLS trust-store overrides. ``SSL_CERT_FILE`` is a genuine ``src/``
#: reader (rung 1 of ``notify._ssl_context``) and the team ``.env`` sets it,
#: so an unscrubbed dev shell silently green-lights the rung-1 tests for the
#: wrong reason. ``SSL_CERT_DIR`` is read *below* us, by OpenSSL inside
#: ``create_default_context()``; it is scrubbed so the rung tests start from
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
#: ``XDG_STATE_HOME`` is the second rung of the same journal resolver
#: (and of ``slack_bridge/persistence.py``);
#: ``TIGER_MEMORY_CONFIG`` makes ``tiger_memory/config.py:load_config()``
#: load a real config file where the tests expect it to raise.
PATH_ROOT_ENV_VARS = (
    "TIGERHARNESS_JOURNAL_DIR",
    "TIGER_MEMORY_CONFIG",
    "XDG_STATE_HOME",
)

#: Bridge feature knobs read through a ``from_env(env=None)`` classmethod
#: that binds ``e = os.environ`` when no dict is passed -- the indirection
#: that hides a variable from any grep for ``os.environ.get``.
#:
#: The watchdog and catch-up families are the sharp ones: ``_env_flag``
#: gives both a default of **True**, so unlike every other knob here these
#: are already on, and an ambient value can only turn them *off*. A dev
#: shell that exported ``TIGERHARNESS_SLACK_WATCHDOG=0`` to quiet a local
#: bridge would make the watchdog-enabled tests assert against a disabled
#: watchdog.
#:
#: The idle-compact family is the sharp one in the other direction:
#: ``TIGERHARNESS_IDLE_COMPACT`` gates the other three, so ambient
#: ``IDLE_COMPACT=1`` plus ``IDLE_COMPACT_JOURNAL=<a real journal>`` hands
#: a test an enabled config pointed at live work.
BRIDGE_FEATURE_ENV_VARS = (
    "TIGERHARNESS_IDLE_COMPACT",
    "TIGERHARNESS_IDLE_COMPACT_JOURNAL",
    "TIGERHARNESS_IDLE_COMPACT_THRESHOLD",
    "TIGERHARNESS_IDLE_COMPACT_WINDOW",
    "TIGERHARNESS_SLACK_CATCHUP",
    "TIGERHARNESS_SLACK_CATCHUP_MAX_AGE_S",
    "TIGERHARNESS_SLACK_CATCHUP_MAX_MESSAGES",
    "TIGERHARNESS_SLACK_WATCHDOG",
    "TIGERHARNESS_SLACK_WATCHDOG_POLL_S",
    "TIGERHARNESS_SLACK_WATCHDOG_STALE_S",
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
#: restarts and ``remove``/``dismiss`` refuse (ADR 0014). ``VIRTUAL_ENV``
#: (set by ``uv run`` and any activated venv) is dropped from the PATH that
#: ``remote_control.service_path`` bakes into a unit. ``CLAUDE_PID`` and
#: ``CLAUDE_CODE_SESSION_ID`` name the session's ``claude`` process and the
#: session itself in every Claude Code shell; ``journal.owner`` records
#: them in a claim's owner, so ambient they would make a claim's owner
#: depend on who runs the suite.
SESSION_ENV_VARS = (
    "CLAUDE_PROJECT_DIR",
    "TIGERHARNESS_RC_UNIT",
    "VIRTUAL_ENV",
    "CLAUDE_PID",
    "CLAUDE_CODE_SESSION_ID",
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
#: ``SERVICE_RESULT`` / ``EXIT_CODE`` / ``EXIT_STATUS`` are what systemd
#: hands ``drive-timer report``; ambient, a test of the default environment
#: would report a failure that never happened.
DRIVE_ENV_VARS = (
    "TIGERHARNESS_DRIVE_UNIT",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_PROFILE",
    "CLAUDE_CONFIG_DIR",
    "SERVICE_RESULT",
    "EXIT_CODE",
    "EXIT_STATUS",
)

#: ``tigerharness ask`` (ADR 0014). With either key set, ``codex exec``
#: bills the OpenAI API, so ``ask codex`` refuses (exit 3); ambient in a
#: dev shell, they would turn every ``ask codex`` test into that refusal.
#: ``CODEX_HOME`` moves the ``auth.json`` that check also reads; ambient,
#: it would point the check at the host's real Codex login.
ASK_ENV_VARS = (
    "OPENAI_API_KEY",
    "CODEX_API_KEY",
    "CODEX_HOME",
)

#: Families matched by prefix, unset whatever the suffix: Claude Code turns
#: on a cloud provider for any ``CLAUDE_CODE_USE_<PROVIDER>``, and
#: ``billing.env_sources`` matches them the same way.
SCRUBBED_ENV_PREFIXES = ("CLAUDE_CODE_USE_",)

#: Everything the autouse fixture unsets.
SCRUBBED_ENV_VARS = (
    BRIDGE_ENV_VARS + TLS_ENV_VARS + PATH_ROOT_ENV_VARS
    + BRIDGE_FEATURE_ENV_VARS + TUNING_ENV_VARS + SESSION_ENV_VARS
    + DRIVE_ENV_VARS + ASK_ENV_VARS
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
    # Written, never read. ``init.py`` emits it into the team's generated
    # ``.claude/settings.json`` so the *agent harness* injects it into
    # persona sessions; no ``src/`` path reads it back. Ambient on this
    # team's box and harmless there for exactly that reason.
    "TIGERHARNESS_PERSONAS_CONFIG":
        "written into generated settings.json, never read by src/",
    # Read only out of a lane's ``.env`` file dict in ``slack_bridge/multi.py``
    # (``env_vars.get``), never out of ``os.environ``. Ambient on this box;
    # still unreachable, because the lane loader takes the file.
    "TIGER_MEMORY_CLI":
        "read from a lane .env dict in multi.py, never from os.environ",
    # Not a read at all: the default of ``normalize_tiger_memory_trigger``'s
    # ``where=`` parameter, i.e. the label a config error quotes. The mode
    # itself arrives as the YAML key ``tiger_memory_trigger``.
    "TIGER_MEMORY_TRIGGER":
        "diagnostic label in a where= default, not a read",
    # Retired with the Slack rail (ADR 0014). It survives only as text:
    # the shipped AGENTS.md passage ``init --refresh`` looks for and
    # replaces (``init._AGENTS_MD_PASSAGES``), and the leftover ``.env``
    # key that refresh names (``init.leftover_notes``, reading the file,
    # never os.environ). Nothing reads its value.
    "TIGERHARNESS_JOURNAL_SLACK_DRIVES":
        "matched as text (AGENTS.md passage, leftover .env key), never read",
}

#: Literals that match the env-var *shape* but are not environment variables.
#: Identifiers re-exported through ``__all__`` are excluded structurally by
#: :func:`tests.env_hygiene.env_name_literals`; these are the rest, each a
#: string used as data.
NOT_ENV_VAR_LITERALS = {
    "DATA_THROUGH": "doctor table column header (tiger_memory/inspect_tools.py)",
    "DONE_AT": "doctor table column header (tiger_memory/inspect_tools.py)",
    "MUST_REMEMBER": "doctor table column header (tiger_memory/inspect_tools.py)",
    "PROMPT_FILE": "argparse metavar of the prompt argument (ask.py)",
}

#: Scrubbed names that do **not** appear in the package source, kept on
#: purpose. Asserted by the guard's reverse direction so a genuinely dead
#: entry cannot accumulate unnoticed behind this one.
SCRUBBED_NOT_IN_SOURCE = {
    # Read *below* us, by OpenSSL inside ``create_default_context()``, so it
    # never appears as a literal here. Scrubbed so the ``notify._ssl_context``
    # rung tests start from a known capath rather than the dev shell's. See
    # ``TLS_ENV_VARS`` for why neither TLS var makes a context trust nothing.
    "SSL_CERT_DIR": "read by OpenSSL beneath us, never named in src/",
}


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


@pytest.fixture(autouse=True)
def scrub_bridge_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Autouse: scrub every ``*_ENV_VARS`` family before every test (a
    no-op in a clean env)."""
    scrub_env(monkeypatch)



@pytest.fixture(autouse=True)
def sandbox_systemd_user(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory,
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
    under ``uv run``) is hidden as well: ``remote_control.team_bin_dir``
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
    check finds nothing missing here; its tests call the real one.
    """
    import subprocess

    from tigerharness import drive_timer, remote_control

    calls: list[list[str]] = []
    sandbox = tmp_path_factory.mktemp("systemd-user")
    real_unit_dir = remote_control.default_unit_dir

    from pathlib import Path

    def _unit_dir(home=None):
        if home is None or Path(home) == Path.home():
            return sandbox
        return real_unit_dir(home)

    def _record(args: list[str]) -> "subprocess.CompletedProcess[str]":
        calls.append(list(args))
        return subprocess.CompletedProcess(
            ["systemctl", "--user", *args], 0, "", ""
        )

    monkeypatch.setattr(remote_control, "default_unit_dir", _unit_dir)
    monkeypatch.setattr(remote_control, "_systemctl", _record)
    monkeypatch.setattr(remote_control, "_have_systemctl", lambda: True)
    monkeypatch.setattr(remote_control, "_which_tigerharness", lambda: None)
    monkeypatch.setattr(
        drive_timer, "_probe",
        lambda argv: subprocess.CompletedProcess(argv, 0, "", ""),
    )
    monkeypatch.setattr(drive_timer, "_guard_programs_missing",
                        lambda team_dir, path_env: [])
    return calls


@pytest.fixture(autouse=True)
def sandbox_claude_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory,
) -> "Path":
    """Autouse: ``billing.billing_check`` never reads the real
    ``~/.claude/settings.json`` or ``~/.claude.json``. Its default home
    becomes an empty per-test folder, so an ``apiKeyHelper`` or a Console
    key on the host cannot turn a "work is due" test into a billing
    refusal. Returned, for tests that write settings
    there; an explicit ``home=`` still wins."""
    from tigerharness import billing

    home = tmp_path_factory.mktemp("claude-home")
    monkeypatch.setattr(billing, "_default_home", lambda: home)
    return home


#: What the sandboxed ``claude auth status`` prints by default: a
#: subscription login.
SUBSCRIPTION_AUTH_STATUS = (
    '{"loggedIn": true, "authMethod": "claude.ai", "apiProvider": "firstParty"}'
)


@pytest.fixture(autouse=True)
def sandbox_auth_status(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory,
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
    managed = tmp_path_factory.mktemp("managed")
    monkeypatch.setattr(billing, "_managed_dir", lambda: managed)
    return calls


@pytest.fixture(autouse=True)
def sandbox_proc(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory,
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

    fake = FakeProc(tmp_path_factory.mktemp("proc"))
    fake.me()
    monkeypatch.setattr(owner, "PROC_ROOT", fake.root)
    return fake
