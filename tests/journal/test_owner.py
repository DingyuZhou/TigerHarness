"""Tests for ``tigerharness.journal.owner``: who holds a claim, and is it
still running. Every test reads a fake ``/proc`` (``tests/journal/fakeproc``)
except the one that checks the real tree, skipped where there is none."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.journal.fakeproc import BOOT_ID, FakeProc, stat_line
from tigerharness.journal import owner
from tigerharness.journal.owner import (
    Owner,
    OwnerError,
    agent_name,
    boot_id,
    current_owner,
    describe,
    is_alive,
    parse_stat,
    read_stat,
)


@pytest.fixture
def proc(tmp_path) -> FakeProc:
    return FakeProc(tmp_path / "proc")


# ---------------------------------------------------------------------------
# /proc/<pid>/stat
# ---------------------------------------------------------------------------

class TestParseStat:
    def test_fields(self):
        st = parse_stat(stat_line(42, "bash", state="R", ppid=7,
                                  starttime=12345))
        assert (st.pid, st.comm, st.state, st.ppid, st.starttime) == (
            42, "bash", "R", 7, 12345)

    @pytest.mark.parametrize("comm", [
        "a b", "x) y", "((", "))", ") 1 2 3 (", "",
    ])
    def test_name_with_spaces_and_parentheses(self, comm):
        """The name runs to the LAST ')': a name holding ') 1 2' must not
        shift the fields after it."""
        st = parse_stat(stat_line(42, comm, ppid=7, starttime=99))
        assert (st.comm, st.ppid, st.starttime) == (comm, 7, 99)

    @pytest.mark.parametrize("text", [
        "",
        "42 bash S 1",                     # no parentheses
        "42 )bash( S 1",                   # ')' before '('
        "x (bash) S 1 " + "0 " * 30,       # pid not a number
        "42 (bash) S 1 0 0",               # too short for starttime
        "42 (bash) S one " + "0 " * 30,    # ppid not a number
    ])
    def test_malformed_is_none(self, text):
        assert parse_stat(text) is None

    def test_read_stat_missing_process(self, proc):
        assert read_stat(99999, proc.root) is None

    def test_read_stat(self, proc):
        proc.add(42, "claude", ppid=7, starttime=5)
        assert read_stat(42, proc.root).comm == "claude"


class TestBootId:
    def test_read_and_stripped(self, proc):
        assert boot_id(proc.root) == BOOT_ID

    def test_missing(self, tmp_path):
        assert boot_id(tmp_path) is None

    def test_blank(self, proc):
        (proc.root / "sys/kernel/random/boot_id").write_text("\n")
        assert boot_id(proc.root) is None

    def test_default_root_is_read_at_call_time(self, proc, monkeypatch):
        monkeypatch.setattr(owner, "PROC_ROOT", proc.root)
        assert boot_id() == BOOT_ID


# ---------------------------------------------------------------------------
# agent_name -- the names a real session runs under
# ---------------------------------------------------------------------------

class TestAgentName:
    @pytest.mark.parametrize("comm", ["claude", "codex"])
    def test_by_name(self, proc, comm):
        proc.add(10, comm)
        assert agent_name(read_stat(10, proc.root), proc.root) == comm

    @pytest.mark.parametrize("comm", ["bash", "python3", "uv", "systemd"])
    def test_other_programs_are_not_agents(self, proc, comm):
        """Their command line is not even read: an argument naming
        claude does not make a shell a session."""
        proc.add(10, comm, argv=["/usr/bin/claude", "/x/claude"])
        assert agent_name(read_stat(10, proc.root), proc.root) is None

    @pytest.mark.parametrize("argv,expected", [
        # npm install of Claude Code, through its bin link or not
        (["node", "/usr/lib/node_modules/@anthropic-ai/claude-code/cli.js",
          "-p", "x"], "claude"),
        (["node", "/home/u/.npm-global/bin/claude"], "claude"),
        # npm install of Codex
        (["node", "/usr/lib/node_modules/@openai/codex/bin/codex.js"],
         "codex"),
        # interpreter options before the script
        (["node", "--max-old-space-size=8192", "--no-warnings",
          "/x/@anthropic-ai/claude-code/cli.js"], "claude"),
        # some other node program
        (["node", "/srv/app/server.js"], None),
        # no script at all (a REPL), or nothing but options
        (["node"], None),
        (["node", "--inspect"], None),
    ])
    def test_interpreter_by_its_script(self, proc, argv, expected):
        proc.add(10, "node", argv=argv)
        assert agent_name(read_stat(10, proc.root), proc.root) == expected

    def test_bun_too(self, proc):
        proc.add(10, "bun", argv=["bun", "/x/claude-code/cli.js"])
        assert agent_name(read_stat(10, proc.root), proc.root) == "claude"

    def test_interpreter_with_unreadable_cmdline(self, proc):
        proc.add(10, "node")  # no cmdline file
        assert agent_name(read_stat(10, proc.root), proc.root) is None

    @pytest.mark.parametrize("argv,expected", [
        # Claude Code's native installer, started by the version path
        (["/home/u/.local/share/claude/versions/2.1.300", "-p", "x"],
         "claude"),
        # a version-named program that is not Claude Code
        (["/opt/tool/versions/2.1.300"], None),
        (["/home/u/bin/2.1.300"], None),
        ([], None),
    ])
    def test_version_name_by_its_path(self, proc, argv, expected):
        proc.add(10, "2.1.300", argv=argv)
        assert agent_name(read_stat(10, proc.root), proc.root) == expected


# ---------------------------------------------------------------------------
# current_owner -- walking up to the session
# ---------------------------------------------------------------------------

class TestCurrentOwner:
    def test_walks_up_to_the_nearest_agent(self, proc):
        """claude -> bash -c -> uv -> tigerharness (us): the owner is
        claude, not the shell that ran one command."""
        proc.add(1, "systemd", ppid=0)
        proc.add(100, "claude", ppid=1, starttime=555)
        proc.add(200, "bash", ppid=100)
        proc.add(300, "uv", ppid=200)
        got = current_owner(proc_root=proc.root, start_pid=300)
        assert got == Owner(pid=100, starttime=555, boot_id=BOOT_ID)

    def test_nearest_wins(self, proc):
        """A session started from inside another (a codex helper run by a
        claude drive): the inner one is the owner."""
        proc.add(100, "claude", ppid=1)
        proc.add(150, "codex", ppid=100, starttime=9)
        proc.add(200, "bash", ppid=150)
        assert current_owner(proc_root=proc.root, start_pid=200).pid == 150

    def test_skips_a_sandbox_helper_between_shell_and_agent(self, proc):
        proc.add(100, "codex", ppid=1)
        proc.add(150, "codex-linux-san", ppid=100)
        proc.add(200, "bash", ppid=150)
        assert current_owner(proc_root=proc.root, start_pid=200).pid == 100

    def test_pid_1_can_be_the_session(self, proc):
        """In a container the agent may be pid 1."""
        proc.add(1, "claude", ppid=0, starttime=3)
        proc.add(50, "bash", ppid=1)
        assert current_owner(proc_root=proc.root, start_pid=50).pid == 1

    def test_no_agent_falls_back_to_the_start_process(self, proc):
        """A person at a terminal: the owner is their shell, alive as
        long as they are there."""
        proc.add(1, "systemd", ppid=0)
        proc.add(100, "sshd", ppid=1)
        proc.add(200, "bash", ppid=100, starttime=77)
        got = current_owner(proc_root=proc.root, start_pid=200)
        assert got == Owner(pid=200, starttime=77, boot_id=BOOT_ID)

    def test_walk_stops_at_an_unreadable_ancestor(self, proc):
        proc.add(200, "bash", ppid=100)  # 100 does not exist
        assert current_owner(proc_root=proc.root, start_pid=200).pid == 200

    def test_walk_stops_on_a_loop(self, proc):
        proc.add(200, "bash", ppid=201)
        proc.add(201, "bash", ppid=200)
        assert current_owner(proc_root=proc.root, start_pid=200).pid == 200

    def test_walk_is_bounded(self, proc):
        for pid in range(1000, 1100):
            proc.add(pid, "bash", ppid=pid + 1)
        proc.add(1100, "claude", ppid=1)
        # 100 shells deep: past the bound, so the start process it is.
        assert current_owner(proc_root=proc.root, start_pid=1000).pid == 1000

    def test_unreadable_start_is_none(self, proc):
        assert current_owner(proc_root=proc.root, start_pid=99999) is None

    def test_start_pid_0_is_none(self, proc):
        """getppid() is 0 when the parent is outside our pid namespace."""
        assert current_owner(proc_root=proc.root, start_pid=0) is None

    def test_no_boot_id_is_none(self, tmp_path):
        """No /proc (not Linux): the claim records no owner."""
        assert current_owner(proc_root=tmp_path, start_pid=1) is None

    def test_starts_from_the_parent_by_default(self, proc):
        proc.add(os.getppid(), "claude", ppid=1, starttime=31)
        got = current_owner(proc_root=proc.root)
        assert got == Owner(pid=os.getppid(), starttime=31, boot_id=BOOT_ID)

    def test_default_start_unreadable_is_none(self, proc):
        assert current_owner(proc_root=proc.root) is None

    def test_reads_the_default_root(self, sandbox_proc):
        """The autouse sandbox makes this process's parent a claude
        session; the default root is the sandbox."""
        assert current_owner() == sandbox_proc.me()


# ---------------------------------------------------------------------------
# is_alive / describe
# ---------------------------------------------------------------------------

class TestIsAlive:
    def test_running_process(self, proc):
        assert is_alive(proc.add(10, "claude", starttime=5), proc.root)

    def test_gone(self, proc):
        o = proc.add(10, "claude")
        proc.kill(10)
        assert not is_alive(o, proc.root)

    def test_pid_reused(self, proc):
        o = proc.add(10, "claude", starttime=5)
        proc.add(10, "bash", starttime=6)
        assert not is_alive(o, proc.root)

    def test_other_boot(self, proc):
        o = proc.add(10, "claude", starttime=5)
        assert not is_alive(Owner(10, 5, "an-earlier-boot"), proc.root)
        assert is_alive(o, proc.root)

    @pytest.mark.parametrize("state", ["Z", "X", "x"])
    def test_exited_but_not_reaped(self, proc, state):
        assert not is_alive(proc.add(10, "claude", state=state), proc.root)

    @pytest.mark.parametrize("state", ["R", "S", "D", "T", "I"])
    def test_running_states(self, proc, state):
        assert is_alive(proc.add(10, "claude", state=state), proc.root)

    def test_no_proc_is_not_alive(self, tmp_path):
        """Nothing can vouch for it: resumable, as a legacy claim is."""
        assert not is_alive(Owner(10, 5, BOOT_ID), tmp_path)

    def test_default_root(self, sandbox_proc):
        assert is_alive(sandbox_proc.me())
        assert not is_alive(Owner(99999, 1, sandbox_proc.boot_id))


class TestDescribe:
    def test_live_names_the_program(self, proc):
        assert describe(proc.add(10, "claude"), proc.root) == "pid 10 (claude)"

    def test_gone_or_reused_is_just_the_pid(self, proc):
        o = proc.add(10, "claude", starttime=5)
        proc.add(10, "bash", starttime=6)
        assert describe(o, proc.root) == "pid 10"
        proc.kill(10)
        assert describe(o) == "pid 10"


class TestOwnerFromDict:
    def test_round_trip(self):
        o = Owner(pid=1, starttime=0, boot_id="b")
        assert Owner.from_dict(o.to_dict()) == o

    def test_not_an_object(self):
        with pytest.raises(OwnerError, match="must be an object"):
            Owner.from_dict([1, 2, 3])


# ---------------------------------------------------------------------------
# the real /proc
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not Path("/proc/self/stat").is_file(),
                    reason="no /proc on this platform")
def test_real_proc_owner_is_alive_and_this_process_is_not_it():
    """On the real tree: this process can describe whoever ran it, that
    process is alive, and a claim's owner is never the short-lived
    claimer itself."""
    real = Path("/proc")
    me = current_owner(proc_root=real)
    assert me is not None
    assert me.pid != os.getpid()
    assert is_alive(me, real)
    assert read_stat(os.getpid(), real).ppid == os.getppid()
