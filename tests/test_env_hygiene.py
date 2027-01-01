"""The env-hygiene guard: no env var may be present in ``src/`` by oversight.

``tests/conftest.py`` protects the suite from ambient environment with a
**hand-maintained** list. PR #109 fixed the one variable that had gone
missing from it (``TIGERHARNESS_JOURNAL_SLACK_DRIVES``, after weeks of a red
``TestClaimRailGuard`` on one host and green CI); nothing stopped the next
one. These tests close the class: they read the package source for every
env-var-shaped literal and require each to be a **recorded decision** --
scrubbed, or exempt with a reason.

Scrubbing everything is explicitly *not* the goal. An exempt entry is a
complete answer, and for a name no code path reads from ``os.environ``
it is the *better* answer, because an inert scrub entry advertises a
protection that does not exist. What the guard forbids is silence.

The invariant runs in both directions, which is the part a forward-only
sweep gets wrong: ``SCRUBBED_ENV_VARS`` already carried a name the source
no longer mentions, and a one-directional check would neither bless it nor
notice the second one accumulating behind it.

See :mod:`tests.env_hygiene` for why the scan matches literal *shape*
rather than read mechanism -- the short version is that matching
mechanisms means maintaining a second hand-maintained list, of receiver
names, that rots in exactly the same silence as the first.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from tests import conftest
from tests.conftest import (
    EXEMPT_ENV_VARS,
    NOT_ENV_VAR_LITERALS,
    PLAIN_HELP_ENV,
    SANDBOXED_ENV_NAMES,
    SCRUBBED_ENV_VARS,
    SCRUBBED_NOT_IN_SOURCE,
)
from tests.env_hygiene import (
    PACKAGE_ROOT,
    computed_env_reads,
    env_name_literals,
    environ_write_sites,
)

#: Names that must appear in any correct scan, one per read mechanism listed
#: in :mod:`tests.env_hygiene`. Without this the forward guard passes
#: vacuously the moment the scan returns nothing -- a moved package root, a
#: tightened regex, a swallowed parse error. A guard that cannot fail is
#: worse than no guard, because it reads as evidence. Mechanism 2
#: (``Settings.get``) has no sentinel: autodrive, its only user, was
#: retired in ADR 0014.
SCAN_SENTINELS = frozenset({
    "TIGERHARNESS_JOURNAL_DIR",             # direct os.environ.get
    "CLAUDE_PROJECT_DIR",                   # env=None -> os.environ indirection
    "TIGERHARNESS_DRIVE_UNIT",              # module-level name constant
    "ALLOWED_SLACK_USER_IDS",               # tuple of candidate spellings
})


def _scrub_families() -> dict[str, tuple[str, ...]]:
    """Every ``*_ENV_VARS`` tuple in ``conftest``, discovered rather than
    listed. A hard-coded roster here would be a third hand-maintained list
    with the same failure mode as the first two: a family added to
    ``conftest`` and wired into ``SCRUBBED_ENV_VARS`` but forgotten here
    would silently stop being checked for duplicates. ``SCRUBBED_ENV_VARS``
    itself is the aggregate, not a family; the exemption registers are
    dicts and filtered out by type.
    """
    return {
        name: value
        for name, value in vars(conftest).items()
        if name.endswith("_ENV_VARS")
        and name != "SCRUBBED_ENV_VARS"
        and isinstance(value, tuple)
    }


SCRUB_FAMILIES = _scrub_families()


class TestScanIsSound:
    """The scan must be trustworthy before anything asserted on it means
    something."""

    def test_package_root_exists(self):
        """A wrong root makes every other test here pass on an empty set."""
        assert PACKAGE_ROOT.is_dir(), (
            f"env-hygiene scan root {PACKAGE_ROOT} is not a directory; the "
            f"scan would silently find nothing and every guard below would "
            f"pass vacuously"
        )

    def test_scan_finds_every_read_mechanism(self):
        """One sentinel per indirection the package actually uses."""
        found = set(env_name_literals())
        missing = sorted(SCAN_SENTINELS - found)
        assert not missing, (
            f"the env-var scan no longer finds {missing}, which the package "
            f"demonstrably reads. The scan is broken, not the source: fix "
            f"tests/env_hygiene.py before trusting any result below"
        )

    def test_all_exports_are_not_reported_as_env_vars(self, tmp_path: Path):
        """``__all__`` entries are identifiers, excluded structurally."""
        mod = tmp_path / "m.py"
        mod.write_text(
            '__all__ = ["SOME_EXPORTED_CONSTANT"]\n'
            'x = os.environ.get("SOME_REAL_ENV_VAR")\n',
            encoding="utf-8",
        )
        found = env_name_literals(tmp_path)
        assert "SOME_EXPORTED_CONSTANT" not in found
        assert "SOME_REAL_ENV_VAR" in found


class TestTheScanCannotQuietlyGoBlind:
    """Two limits Anzai flagged when correcting the PRD's figures. Both are
    real; neither is left as a comment, because a limitation a guard
    depends on and does not assert is the same defect in a new place."""

    def test_no_env_read_uses_a_computed_name(self):
        """The scan's load-bearing assumption -- that a variable is named as
        a literal somewhere -- enforced rather than trusted.

        Passing the name through a variable is fine; *assembling* it is not.
        ``os.environ.get(f"TIGERHARNESS_{suffix}")`` is unenumerable by any
        static scan, so the guard above would keep reporting a completeness
        it had quietly lost."""
        computed = computed_env_reads()
        assert not computed, (
            f"os.environ read(s) with a computed key at {computed}. The "
            f"env-hygiene guard enumerates env vars by finding their names "
            f"written as literals in src/; a name built at runtime is "
            f"invisible to it and to every future reader. Name it as a "
            f"module-level constant and index that instead."
        )

    # The check above passes by finding nothing, which is exactly how a
    # broken detector looks. Against real ``src/`` it has only ever
    # returned ``[]``, and ``--cov=src/tigerharness`` does not measure
    # ``tests/``, so the coverage gate cannot notice a detection branch
    # that never runs. These exercise each form on a synthetic module.
    @pytest.mark.parametrize("read", [
        pytest.param('os.environ.get(f"TIGERHARNESS_{x}")', id="fstring"),
        pytest.param('os.environ.get("TIGERHARNESS_" + x)', id="concat"),
        pytest.param('os.environ.get("TIGERHARNESS_{}".format(x))', id="format"),
        pytest.param('os.environ[f"TIGERHARNESS_{x}"]', id="subscript"),
        pytest.param('os.getenv(f"TIGERHARNESS_{x}")', id="getenv"),
        pytest.param('os.environ.pop(f"TIGERHARNESS_{x}", None)', id="pop"),
        pytest.param('os.environ.get(A if x else B)', id="ifexp"),
        pytest.param('environ.get(f"TIGERHARNESS_{x}")', id="bare-environ"),
        pytest.param('getenv(f"TIGERHARNESS_{x}")', id="bare-getenv"),
    ])
    def test_computed_forms_are_detected(self, tmp_path: Path, read: str):
        (tmp_path / "m.py").write_text(f"v = {read}\n", encoding="utf-8")
        assert computed_env_reads(tmp_path) == ["m.py:1"], (
            f"a computed env-var name written as {read} is not detected"
        )

    @pytest.mark.parametrize("read", [
        pytest.param('os.environ.get("TIGERHARNESS_LITERAL")', id="literal"),
        pytest.param('os.environ.get(ENV_VAR)', id="module-constant"),
        pytest.param('os.environ[ENV_VAR]', id="constant-subscript"),
        pytest.param('some_dict.get(f"computed_{x}")', id="not-environ"),
        pytest.param('cfg.env.get(f"computed_{x}")', id="injected-dict"),
    ])
    def test_acceptable_forms_are_not_flagged(self, tmp_path: Path, read: str):
        """A name passed through a variable is fine -- the literal still
        exists somewhere for the shape scan to find. And a computed key on
        a mapping that is *not* ``os.environ`` is an ordinary dict lookup;
        flagging those would bury the signal in thousands of false hits,
        which is why the check is scoped to the ambient channel itself."""
        (tmp_path / "m.py").write_text(f"v = {read}\n", encoding="utf-8")
        assert computed_env_reads(tmp_path) == []

    def test_suite_cwd_is_not_a_team_root(self):
        """The second contamination channel, which scrubbing cannot reach.

        From a team root, ``journal/paths.py:default_journal_root``
        resolves the team's own live ``journal/``, and the notify helpers
        find the team's ``configs/`` and its Slack credentials. The autouse
        fixture scrubs the environment only; a cwd is not something a
        scrub list can fix, so assert the precondition that makes the
        scrub sufficient."""
        cwd = Path.cwd()
        assert not (cwd / "configs" / "personas.yaml").is_file(), (
            f"pytest is running from inside a team root ({cwd}). The "
            f"journal and notify helpers resolve that team's live files "
            f"from the cwd, a channel the autouse env scrub cannot close. "
            f"Run the suite from the package repo root."
        )


class TestEveryEnvNameIsAccountedFor:
    """The forward direction: source -> a recorded decision."""

    def test_no_unaccounted_env_name_in_source(self):
        accounted = (
            set(SCRUBBED_ENV_VARS)
            | set(EXEMPT_ENV_VARS)
            | set(NOT_ENV_VAR_LITERALS)
        )
        found = env_name_literals()
        unaccounted = {n: l for n, l in found.items() if n not in accounted}
        assert not unaccounted, (
            "env var(s) read by src/ but accounted for nowhere in "
            "tests/conftest.py:\n"
            + "\n".join(
                f"  {name} -- read at {', '.join(locs)}"
                for name, locs in sorted(unaccounted.items())
            )
            + "\n\nEvery env var the package names must be a recorded "
            "decision. Either add it to a SCRUBBED_ENV_VARS family (the "
            "default -- ambient values must not reach the suite), or, if no "
            "code path reads it from os.environ, to EXEMPT_ENV_VARS with a "
            "one-line reason. A literal of this shape that is not an env "
            "var at all goes in NOT_ENV_VAR_LITERALS."
        )

    def test_exempt_reasons_are_present(self):
        """An exemption without a reason is the oversight wearing a badge."""
        for register in (
            EXEMPT_ENV_VARS, NOT_ENV_VAR_LITERALS, SCRUBBED_NOT_IN_SOURCE,
        ):
            for name, reason in register.items():
                assert reason.strip(), f"{name} is exempt with no reason given"


class TestEveryScrubbedNameIsAccountedFor:
    """The reverse direction: a scrub entry must still correspond to
    something. Missing this is how ``SSL_CERT_DIR`` and a mistaken second
    entry sat unexamined."""

    def test_no_dead_scrub_entry(self):
        found = set(env_name_literals())
        dead = sorted(
            n for n in SCRUBBED_ENV_VARS
            if n not in found and n not in SCRUBBED_NOT_IN_SOURCE
        )
        assert not dead, (
            f"scrubbed env var(s) that no longer appear anywhere in src/: "
            f"{dead}. Drop them, or record why they are kept in "
            f"SCRUBBED_NOT_IN_SOURCE (a name read below us by a library, or "
            f"one that travels with another in a sourced .env)."
        )

    def test_scrubbed_not_in_source_is_truthful(self):
        """The register is for names genuinely absent. One that comes back
        into the source must leave it, or the reason is now a lie."""
        found = set(env_name_literals())
        resurrected = sorted(n for n in SCRUBBED_NOT_IN_SOURCE if n in found)
        assert not resurrected, (
            f"{resurrected} now appear(s) in src/ but is still listed in "
            f"SCRUBBED_NOT_IN_SOURCE as absent; remove the entry"
        )


class TestRegistersAreWellFormed:
    """Bookkeeping that keeps the three registers readable as one decision
    table."""

    def test_families_compose_scrubbed_env_vars(self):
        composed = sum(SCRUB_FAMILIES.values(), ())
        assert sorted(SCRUBBED_ENV_VARS) == sorted(composed), (
            "SCRUBBED_ENV_VARS is not the concatenation of its families; a "
            "family was added without being wired into it (so it is not "
            "scrubbed) or wired in twice"
        )

    def test_no_duplicate_scrub_entries(self):
        seen: dict[str, str] = {}
        dupes: list[str] = []
        for family, names in SCRUB_FAMILIES.items():
            for name in names:
                if name in seen:
                    dupes.append(f"{name} in both {seen[name]} and {family}")
                seen[name] = family
        assert not dupes, "; ".join(dupes)

    def test_registers_are_disjoint(self):
        """A name cannot be both scrubbed and exempt -- that reads as two
        contradictory decisions, and one of them is stale."""
        scrubbed = set(SCRUBBED_ENV_VARS)
        for label, register in (
            ("EXEMPT_ENV_VARS", EXEMPT_ENV_VARS),
            ("NOT_ENV_VAR_LITERALS", NOT_ENV_VAR_LITERALS),
        ):
            overlap = sorted(scrubbed & set(register))
            assert not overlap, (
                f"{overlap} appear in both SCRUBBED_ENV_VARS and {label}"
            )
        overlap = sorted(set(EXEMPT_ENV_VARS) & set(NOT_ENV_VAR_LITERALS))
        assert not overlap, (
            f"{overlap} are recorded both as an unscrubbed env var and as "
            f"not an env var at all"
        )


#: Names the package reads that are nobody's tigerharness setting, with who
#: sets each, so ``docs/reference.md`` need not list them. Every other name
#: the scan finds is one, and the page says it lists them all.
NOT_A_SETTING = {
    "Claude Code sets it in its sessions": (
        "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_CODE_SESSION_ID",
        "CLAUDE_PID", "CLAUDE_PROJECT_DIR",
    ),
    "Codex sets it in its shells": ("CODEX_SESSION_ID", "CODEX_THREAD_ID"),
    "systemd sets it in a unit": (
        "EXIT_CODE", "EXIT_STATUS", "INVOCATION_ID", "JOURNAL_STREAM",
        "SERVICE_RESULT",
    ),
    "`tigerharness helper start` sets it": ("TIGERHARNESS_HELPER_BESIDE",
                                               "TIGERHARNESS_HELPER_KEPT"),
    "a unit tigerharness wrote sets it": (
        "TIGERHARNESS_DRIVE_UNIT", "TIGERHARNESS_RC_UNIT",
        "TIGERHARNESS_WORKER_UNIT",
    ),
    "the GitHub CLI's own: helper setup lets the sandbox read the folder "
    "it names": ("GH_CONFIG_DIR",),
    "git's own: a renewal sets it, so that git asks nobody": (
        "GIT_TERMINAL_PROMPT",),
    "the system's or its programs' own: a helper's update passes it on": (
        "DBUS_SESSION_BUS_ADDRESS", "LC_ALL", "NO_PROXY", "SSL_CERT_DIR"),
    "git's own: the push scan sets it or leaves it out for the git it "
    "runs": ("GIT_CONFIG_NOSYSTEM", "GIT_GRAFT_FILE"),
    "git's own (it says which repository to use): helpers/project.py "
    "leaves it out for the git it runs in a clone": (
        "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_CONFIG",
        "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GIT_DIR",
        "GIT_IMPLICIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_NO_REPLACE_OBJECTS",
        "GIT_OBJECT_DIRECTORY", "GIT_PREFIX", "GIT_REPLACE_REF_BASE",
        "GIT_SHALLOW_FILE", "GIT_WORK_TREE",
    ),
    "uv or a virtual environment sets it": (
        "UV_RUN_RECURSION_DEPTH", "VIRTUAL_ENV",
    ),
    "Claude Code's or Codex's own: read to see who would be billed": (
        "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE",
        "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_CCR_V2",
        "CLAUDE_CODE_USE_COWORK_PLUGINS",
        "CLAUDE_CODE_USE_NATIVE_FILE_SEARCH",
        "CLAUDE_CODE_USE_POWERSHELL_TOOL", "CLAUDE_CONFIG_DIR",
        "CODEX_API_KEY", "CODEX_HOME", "OPENAI_API_KEY",
    ),
    "Claude Code's own: `drive-timer run` starts claude without them": (
        "CLAUDE_CODE_SAFE_MODE", "CLAUDE_CODE_SHELL_PREFIX",
        "CLAUDE_CODE_SIMPLE",
    ),
    "Claude Code's own: a worker server starts without it and its "
    "settings turn it off": ("CLAUDE_AUTOCOMPACT_PCT_OVERRIDE",
                             "CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS",
                             "CLAUDE_CODE_FORK_SUBAGENT",
                             "DISABLE_AUTO_COMPACT", "DISABLE_COMPACT"),
    "Claude Code's own: a worker server's settings set it": (
        "CLAUDE_CODE_AUTO_COMPACT_WINDOW",),
    "the shell a hook runs in reads it: `drive-timer run` starts claude "
    "without it": ("BASH_ENV", "BASH_XTRACEFD"),
    "Claude Code or its proxy and TLS code reads it: a drive's settings "
    "empty it": (
        "ALL_PROXY", "ANTHROPIC_BASE_URL", "HTTPS_PROXY", "HTTP_PROXY",
        "NODE_EXTRA_CA_CERTS", "NODE_TLS_REJECT_UNAUTHORIZED",
    ),
    "glibc reads it: `drive-timer run` starts claude without it": (
        "GCONV_PATH", "GETCONF_DIR", "GLIBC_TUNABLES", "LD_AUDIT",
        "LD_BIND_NOT", "LD_BIND_NOW", "LD_DEBUG", "LD_DEBUG_OUTPUT",
        "LD_DYNAMIC_WEAK", "LD_LIBRARY_PATH", "LD_ORIGIN_PATH", "LD_PRELOAD",
        "LD_PROFILE", "LD_PROFILE_OUTPUT", "LD_SHOW_AUXV",
        "LD_TRACE_LOADED_OBJECTS", "LD_VERBOSE", "LD_WARN",
        "MALLOC_ARENA_MAX", "MALLOC_ARENA_TEST", "MALLOC_TRACE", "NIS_PATH",
        "RESOLV_HOST_CONF", "RES_OPTIONS",
    ),
}


class TestTheReferencePageListsEverySetting:
    """``docs/reference.md`` says it lists every setting. Until 2026-12-10 it
    left out ``SSL_CERT_FILE``, which only ``docs/notify.md`` named."""

    def _set_by_others(self) -> list[str]:
        return [name for names in (*NOT_A_SETTING.values(),
                                   conftest.ADAPTER_ENV_VARS)
                for name in names]

    def _in_the_table(self, names) -> set[str]:
        """Those of *names* that the page's settings table names."""
        page = (PACKAGE_ROOT.parents[1] / "docs" / "reference.md").read_text(
            encoding="utf-8")
        table = page.partition("\n## Settings\n")[2].partition("\n## ")[0]
        assert "| Variable |" in table, "the settings table has moved"
        return {name for name in names if re.search(rf"\b{name}\b", table)}

    def test_every_setting_is_in_its_settings_table(self):
        settings = (set(env_name_literals()) - set(EXEMPT_ENV_VARS)
                    - set(NOT_ENV_VAR_LITERALS) - set(self._set_by_others()))
        missing = settings - self._in_the_table(settings)
        assert missing == set(), (
            "src/ reads these and docs/reference.md's settings table does not "
            "name them: add a row, or say in NOT_A_SETTING who sets them")

    def test_not_a_setting_holds_no_dead_or_double_name_and_no_setting(self):
        names = self._set_by_others()
        assert len(names) == len(set(names))
        assert set(names) - set(env_name_literals()) == set()
        assert self._in_the_table(names) == set()


class TestScrubActuallyHappens:
    """The registers above are bookkeeping; this is the runtime invariant.
    Run from inside a drive or a session the retired bridge spawned --
    which is the
    acceptance run -- these stay green only because the autouse fixture
    removed the variables."""

    @pytest.mark.parametrize("var", sorted(SCRUBBED_ENV_VARS))
    def test_scrubbed_var_absent_during_tests(
        self, var: str, tmp_path_factory: pytest.TempPathFactory,
    ):
        if var in SANDBOXED_ENV_NAMES:
            # Not the ambient value: the sandbox's temp folder.
            assert Path(os.environ[var]).is_relative_to(
                tmp_path_factory.getbasetemp())
            return
        assert var not in os.environ, (
            f"{var} leaked into the test env; the autouse scrub in "
            f"tests/conftest.py did not run or no longer lists it"
        )


class TestHelpTextIsPlain:
    """``conftest.plain_help_text`` in effect. CI sets no width and no
    color, so a suite that lost the fixture would stay green there and go
    red only in a shell that sets them; this goes red everywhere."""

    def test_help_is_80_columns_and_has_no_color(self):
        assert "FORCE_COLOR" not in os.environ
        for name, value in PLAIN_HELP_ENV.items():
            assert os.environ.get(name) == value, name
        parser = argparse.ArgumentParser(prog="tigerharness demo")
        parser.add_argument("--five-hour", help="a long help line " * 12)
        text = parser.format_help()
        assert chr(0x1B) not in text  # the escape that starts a color
        # argparse wraps at COLUMNS - 2; the floor catches a narrower width.
        assert 70 < max(len(line) for line in text.splitlines()) <= 78

    def test_a_python_started_with_dash_i_prints_no_color(self):
        """A hook runs as ``python -I``, which skips ``PYTHON_COLORS``:
        only ``NO_COLOR`` keeps its help plain on a terminal. A terminal
        is hard to fake, so ``FORCE_COLOR`` stands in for one: Python
        reads both after ``NO_COLOR``. (Where argparse has no color,
        3.13 and older, this passes either way.)"""
        code = ("import argparse; p = argparse.ArgumentParser(prog='demo'); "
                "p.add_argument('--five-hour'); print(p.format_help())")
        out = subprocess.run(
            [sys.executable, "-I", "-c", code],
            env={**os.environ, "FORCE_COLOR": "1"},
            capture_output=True, text=True, check=True, timeout=60,
        ).stdout
        assert "--five-hour" in out
        assert chr(0x1B) not in out


class TestTheJournalFallbackIsSandboxed:
    """A test run from a folder that is no team root (the checkout) gets
    the journal's last-resort root. Before ``sandbox_state_home`` that was
    the real ``~/.local/state/tigerharness-journal``, and every suite run
    wrote its fake Slack timeouts into the real ``.notify_health.json``
    (2026-12-12). The fixture is not requested here, so the test also
    fails when it stops being autouse.

    Since notify counts a failed send only in a team's journal (no reader
    looks at the fallback), a send from outside a team writes nothing
    there at all; journal commands run outside a team still use it."""

    def test_the_fallback_is_sandboxed_and_a_send_outside_a_team_skips_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        tmp_path_factory: pytest.TempPathFactory,
    ):
        from unittest.mock import patch

        from tigerharness.journal.paths import default_journal_root
        from tigerharness.slack_bridge import notify

        monkeypatch.chdir(tmp_path)  # no configs/personas.yaml: no team
        root = default_journal_root()
        # Checked before anything writes, so a broken sandbox fails here
        # instead of touching the real folder.
        assert root.parent.is_relative_to(tmp_path_factory.getbasetemp())
        assert root.parent.name.startswith("state-home")
        root.mkdir()
        with patch("tigerharness.slack_bridge.notify.urllib.request.urlopen",
                   side_effect=TimeoutError("timed out")):
            result = notify._slack_post_json(
                "chat.postMessage", "xoxb-t", {}, timeout=0.1)
        assert result["ok"] is False
        assert list(root.iterdir()) == []


@pytest.mark.skipif(not Path("/proc/self/task").is_dir(), reason="reads /proc")
def test_only_the_tests_own_threads_take_signals():
    """``conftest.pytest_sessionstart``: under pytest-xdist the test
    process has a thread of execnet's, which must leave every signal to
    the main one. (Run one by one, there is no such thread.)"""
    ours = {t.native_id for t in threading.enumerate()}
    seen = 0
    for task in Path("/proc/self/task").iterdir():
        if int(task.name) in ours:
            continue
        status = (task / "status").read_text(encoding="utf-8")
        mask = int(status.split("SigBlk:")[1].split()[0], 16)
        seen += 1
        for sig in (signal.SIGTERM, signal.SIGCHLD, signal.SIGALRM):
            assert mask >> (sig - 1) & 1, f"a helper thread takes {sig.name}"
    if "PYTEST_XDIST_WORKER" in os.environ:
        assert seen, "execnet's thread is not where this test looks"
    assert signal.pthread_sigmask(signal.SIG_BLOCK, ()) == set()


class TestEndedSandboxesGo:
    """``conftest.sandbox_folder``: an ended test's sandbox folders are
    deleted when the next test starts, and never through a stand-in a
    test put in place of what the delete calls."""

    def test_earlier_tests_folders_are_gone(self, sandbox_state_home: Path):
        here = sandbox_state_home.parent
        assert conftest._FINISHED_SANDBOXES == []
        assert [p.name for p in here.parent.iterdir() if p != here] == []

    def test_an_ended_folder_goes(self, tmp_path: Path):
        ended = tmp_path / "ended"
        (ended / "proc" / "self").mkdir(parents=True)
        conftest._FINISHED_SANDBOXES.append(ended)
        conftest.delete_finished_sandboxes()
        assert not ended.exists()
        assert conftest._FINISHED_SANDBOXES == []

    @pytest.mark.parametrize("module, name", [
        (os, "unlink"), (os, "rmdir"), (os, "scandir"),
        (conftest.shutil, "rmtree")])
    def test_a_stand_in_keeps_it_for_later(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        module: object, name: str,
    ):
        ended = tmp_path / "ended"
        (ended / "a").mkdir(parents=True)
        (ended / "a" / "file").write_text("x")

        def stand_in(*args: object, **kwargs: object) -> None:
            raise AssertionError(f"the delete called a test's {name}")

        conftest._FINISHED_SANDBOXES.append(ended)
        with monkeypatch.context() as patch:
            patch.setattr(module, name, stand_in)
            conftest.delete_finished_sandboxes()
        assert (ended / "a" / "file").exists()
        assert conftest._FINISHED_SANDBOXES == [ended]  # the next test's


def test_only_a_failed_tests_tmp_path_stays(tmp_path: Path):
    """``conftest.tmp_path``, in a pytest run of its own: a passed test's
    folder goes, the last one's too; one that failed keeps its folder."""
    shutil.copy(conftest.__file__, tmp_path / "conftest.py")
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / "test_it.py").write_text("""
import pytest

def test_red(tmp_path):
    (tmp_path / "why").write_text("x")
    assert False

def test_green(tmp_path):
    (tmp_path / "file").write_text("x")

def test_unfit(tmp_path):
    pytest.skip()

def test_last(tmp_path):
    (tmp_path / "file").write_text("x")
""")
    base = tmp_path / "base"
    ran = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         f"--basetemp={base}", "test_it.py"], cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        capture_output=True, text=True, timeout=120)
    assert "1 failed, 2 passed, 1 skipped" in ran.stdout, ran.stdout
    kept = {p.name for p in base.glob("test_*") if not p.is_symlink()}
    assert kept == {"test_red0"}
    assert (base / "test_red0" / "why").exists()


class TestNothingWritesTheProcessEnvironment:
    """The production-side twin of the scrub, and the reason the scrub had
    to run before *every* test rather than once per session.

    ``slack_bridge/notify.py``'s ``.env`` loader wrote every key it parsed
    into ``os.environ`` and left it there -- so one Slack post exported a
    team's whole ``.env`` (unrelated secrets included) to the rest of the
    process and to every child spawned with ``{**os.environ}``. The
    registers above answer "is this variable accounted for?"; they cannot
    answer "did something *set* it?", because a write site names its key
    through a variable (``os.environ[key] = value``) and so has no literal
    for the shape scan to find. Hence a detector of its own.
    """

    def test_no_environ_write_in_src(self):
        writes = environ_write_sites()
        assert not writes, (
            f"the package writes the process environment at {writes}. A "
            f"write outlives the call: every later reader in the process "
            f"sees it, every child spawned with {{**os.environ}} inherits "
            f"it, and monkeypatch cannot undo it. Parse config into a dict "
            f"and pass it explicitly -- see "
            f"notify._read_slack_bridge_dotenv / _resolve_env."
        )

    # As with the computed-read detector: this passes by finding nothing,
    # which is how a broken detector also looks, and ``--cov=src`` does not
    # measure ``tests/``. Each form is exercised on a synthetic module.
    @pytest.mark.parametrize("write", [
        pytest.param('os.environ["X_Y"] = v', id="subscript-assign"),
        pytest.param('del os.environ["X_Y"]', id="subscript-del"),
        pytest.param('os.environ.update(d)', id="update"),
        pytest.param('os.environ.setdefault("X_Y", v)', id="setdefault"),
        pytest.param('os.environ.pop("X_Y", None)', id="pop"),
        pytest.param('os.environ.clear()', id="clear"),
        pytest.param('os.putenv("X_Y", v)', id="putenv"),
        pytest.param('os.unsetenv("X_Y")', id="unsetenv"),
        pytest.param('environ["X_Y"] = v', id="bare-environ"),
        pytest.param('putenv("X_Y", v)', id="bare-putenv"),
        # Measured, not assumed: both of these really do mutate the
        # process environment, and neither is a subscript or a sugared
        # method call, so each needed its own branch in the detector.
        pytest.param('os.environ |= d', id="augassign-ior"),
        pytest.param('environ |= d', id="bare-augassign-ior"),
        pytest.param('os.environ.__setitem__("X_Y", v)', id="dunder-setitem"),
        pytest.param('os.environ.__delitem__("X_Y")', id="dunder-delitem"),
        pytest.param('os.environ.__ior__(d)', id="dunder-ior"),
        pytest.param('os.environ = {}', id="attribute-rebind"),
        pytest.param('del os.environ', id="attribute-del"),
    ])
    def test_every_write_form_is_detected(self, tmp_path: Path, write: str):
        (tmp_path / "m.py").write_text(f"{write}\n", encoding="utf-8")
        assert environ_write_sites(tmp_path) == ["m.py:1"], (
            f"an os.environ write spelled {write} is not detected"
        )

    def test_the_exact_loader_body_would_be_caught(self, tmp_path: Path):
        """The incident itself as a fixture, not a paraphrase.

        A guard justified by a specific past defect should be shown to
        catch that defect. This is ``_load_slack_bridge_dotenv``'s former
        body, verbatim in shape: the conditional write inside two loops,
        keyed on a variable so no literal exists to find.
        """
        (tmp_path / "m.py").write_text(
            "def _load_slack_bridge_dotenv():\n"
            "    for env_path in candidates:\n"
            "        for line in env_path.read_text().splitlines():\n"
            "            key, _, value = line.partition('=')\n"
            "            if key and key not in os.environ:\n"
            "                os.environ[key] = value\n",
            encoding="utf-8",
        )
        assert environ_write_sites(tmp_path) == ["m.py:6"]

    @pytest.mark.parametrize("read", [
        pytest.param('v = os.environ["X_Y"]', id="subscript-read"),
        pytest.param('v = os.environ.get("X_Y")', id="get"),
        pytest.param('v = "X_Y" in os.environ', id="contains"),
        pytest.param('some_dict["X_Y"] = v', id="not-environ-assign"),
        pytest.param('parsed.setdefault("X_Y", v)', id="not-environ-setdefault"),
        pytest.param('env_file.pop("X_Y", None)', id="not-environ-pop"),
        pytest.param('parsed |= d', id="not-environ-augassign"),
        pytest.param('for environ in xs: pass', id="bare-name-loop-target"),
        pytest.param('environ = {}', id="bare-name-rebind"),
        pytest.param('cfg.environ', id="attribute-read"),
    ])
    def test_reads_and_other_mappings_are_not_flagged(
        self, tmp_path: Path, read: str
    ):
        """``os.environ[k]`` in a load context is an ordinary read, and a
        mutation of some *other* mapping is an ordinary assignment. Both
        are what the fixed code does -- ``_resolve_env`` reads
        ``os.environ[name]`` and builds a plain dict -- so flagging either
        would make the guard fire on the fix."""
        (tmp_path / "m.py").write_text(f"{read}\n", encoding="utf-8")
        assert environ_write_sites(tmp_path) == []
