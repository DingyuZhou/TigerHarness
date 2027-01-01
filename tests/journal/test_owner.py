"""Tests for ``tigerharness.journal.owner``: who holds a claim, and is it
still running. Every test reads a fake ``/proc`` (``tests/journal/fakeproc``)
except the one that checks the real tree, skipped where there is none."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

import pytest

from tests.journal.fakeproc import BOOT_ID, PIDNS, FakeProc, stat_line
from tigerharness.journal import owner
from tigerharness.journal.owner import (
    Liveness,
    Owner,
    OwnerError,
    agent_name,
    boot_id,
    current_owner,
    describe,
    identify,
    is_alive,
    parse_stat,
    pid_namespace,
    read_stat,
    script_of,
)

ALIVE, DEAD, UNKNOWN = Liveness.ALIVE, Liveness.DEAD, Liveness.UNKNOWN


@pytest.fixture
def proc(tmp_path) -> FakeProc:
    return FakeProc(tmp_path / "proc")


# ---------------------------------------------------------------------------
# /proc/<pid>/stat
# ---------------------------------------------------------------------------

class TestParseStat:
    def test_fields(self):
        st = parse_stat(stat_line(42, "bash", state="R", ppid=7,
                                  starttime=12345, sid=40))
        assert (st.pid, st.comm, st.state, st.ppid, st.starttime, st.sid) == (
            42, "bash", "R", 7, 12345, 40)

    @pytest.mark.skipif(not Path("/proc/self/stat").exists(),
                        reason="needs /proc")
    def test_the_session_id_is_the_real_ones(self):
        """Field 6, as the kernel writes it (the worker's kill paths keep
        the command's own session by it)."""
        st = parse_stat(Path("/proc/self/stat").read_text())
        assert (st.pid, st.sid) == (os.getpid(), os.getsid(0))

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


class TestPidNamespace:
    def test_read(self, proc):
        assert pid_namespace(proc.root) == PIDNS

    def test_missing(self, tmp_path):
        assert pid_namespace(tmp_path) is None

    def test_blank(self, proc):
        proc.set_pidns(" ")
        assert pid_namespace(proc.root) is None


# ---------------------------------------------------------------------------
# agent_name -- the names a real session runs under
# ---------------------------------------------------------------------------

class TestAgentName:
    @pytest.mark.parametrize("comm, vendor", [("claude", "claude"),
                                              ("codex", "chatgpt")])
    def test_by_name(self, proc, comm, vendor):
        proc.add(10, comm)
        assert agent_name(read_stat(10, proc.root), proc.root) == vendor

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
         "chatgpt"),
        # interpreter options before the script
        (["node", "--max-old-space-size=8192", "--no-warnings",
          "/x/@anthropic-ai/claude-code/cli.js"], "claude"),
        # an option's value is not the script, however it looks
        (["node", "--require", "/x/claude-code/hook.js", "/srv/app.js"],
         None),
        (["node", "-r", "/x/claude.js", "/srv/app.js"], None),
        (["node", "--import", "/x/claude-code/hook.mjs", "/srv/app.js"],
         None),
        (["node", "--loader", "/x/codex.js", "/srv/app.js"], None),
        (["node", "--require", "/srv/hook.js",
          "/x/@anthropic-ai/claude-code/cli.js"], "claude"),
        (["node", "--inspect=9229", "/x/claude-code/cli.js"], "claude"),
        # inline code: no script at all
        (["node", "-e", "require('/x/claude-code/cli.js')"], None),
        (["node", "--print", "/x/claude.js"], None),
        # "--" ends the options
        (["node", "--", "/x/claude-code/cli.js"], "claude"),
        (["node", "--"], None),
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

    @pytest.mark.parametrize("argv,expected", [
        (["/usr/bin/bun", "run", "/x/claude-code/cli.js"], "claude"),
        (["bun", "--preload", "/x/claude.js", "/srv/app.ts"], None),
        (["bun", "run"], None),
    ])
    def test_bun_run_and_preload(self, proc, argv, expected):
        proc.add(10, "bun", argv=argv)
        assert agent_name(read_stat(10, proc.root), proc.root) == expected

    def test_script_of_a_node_run_is_not_bun_run(self):
        """``run`` is bun's subcommand only; for node it is a script."""
        assert script_of(["node", "run"]) == "run"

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

NO_ENV: dict[str, str] = {}


class TestCurrentOwner:
    def test_walks_up_to_the_nearest_agent(self, proc):
        """claude -> bash -c -> uv -> tigerharness (us): the owner is
        claude, not the shell that ran one command."""
        proc.add(1, "systemd", ppid=0)
        proc.add(100, "claude", ppid=1, starttime=555)
        proc.add(200, "bash", ppid=100)
        proc.add(300, "uv", ppid=200)
        got = current_owner(proc_root=proc.root, start_pid=300, env=NO_ENV)
        assert got == proc.owner(100, 555)

    def test_nearest_wins(self, proc):
        """A session started from inside another (a codex helper run by a
        claude drive): the inner one is the owner."""
        proc.add(100, "claude", ppid=1)
        proc.add(150, "codex", ppid=100, starttime=9)
        proc.add(200, "bash", ppid=150)
        assert current_owner(proc_root=proc.root, start_pid=200,
                             env=NO_ENV).pid == 150

    def test_skips_a_sandbox_helper_between_shell_and_agent(self, proc):
        proc.add(100, "codex", ppid=1)
        proc.add(150, "codex-linux-san", ppid=100)
        proc.add(200, "bash", ppid=150)
        assert current_owner(proc_root=proc.root, start_pid=200,
                             env=NO_ENV).pid == 100

    def test_pid_1_can_be_the_session(self, proc):
        """In a container the agent may be pid 1."""
        proc.add(1, "claude", ppid=0, starttime=3)
        proc.add(50, "bash", ppid=1)
        assert current_owner(proc_root=proc.root, start_pid=50,
                             env=NO_ENV).pid == 1

    def test_records_the_session_id(self, proc):
        proc.add(100, "claude", ppid=1, starttime=5)
        proc.add(200, "bash", ppid=100)
        got = current_owner(proc_root=proc.root, start_pid=200,
                            env={"CLAUDE_CODE_SESSION_ID": " s-1 "})
        assert got == proc.owner(100, 5, session_id="s-1")
        assert current_owner(proc_root=proc.root, start_pid=200,
                             env={"CLAUDE_CODE_SESSION_ID": ""}
                             ).session_id is None

    def test_records_the_owner_uid(self, proc):
        proc.add(100, "claude", ppid=1)
        got = current_owner(proc_root=proc.root, start_pid=100, env=NO_ENV)
        assert got.uid == os.getuid() and got.pidns == PIDNS

    # -- $CLAUDE_PID ---------------------------------------------------

    def test_claude_pid_names_a_session_the_walk_cannot(self, proc):
        """A claude whose process name the walk does not know (a renamed
        binary, a new installer layout): $CLAUDE_PID says it is the one."""
        proc.add(100, "claude-next", ppid=1, starttime=8)
        proc.add(200, "bash", ppid=100)
        got = current_owner(proc_root=proc.root, start_pid=200,
                            env={"CLAUDE_PID": "100"})
        assert got == proc.owner(100, 8)

    def test_claude_pid_beats_a_farther_agent(self, proc):
        proc.add(50, "claude", ppid=1)
        proc.add(100, "claude-next", ppid=50)
        proc.add(200, "bash", ppid=100)
        assert current_owner(proc_root=proc.root, start_pid=200,
                             env={"CLAUDE_PID": "100"}).pid == 100

    def test_a_nearer_agent_beats_an_inherited_claude_pid(self, proc):
        """codex started from a claude session's shell inherits
        $CLAUDE_PID; the codex session is the one claiming."""
        proc.add(100, "claude", ppid=1)
        proc.add(150, "codex", ppid=100)
        proc.add(200, "bash", ppid=150)
        assert current_owner(proc_root=proc.root, start_pid=200,
                             env={"CLAUDE_PID": "100"}).pid == 150

    @pytest.mark.parametrize("value", ["999", "abc", "0", "-5", ""])
    def test_claude_pid_not_an_ancestor_is_ignored(self, proc, value):
        proc.add(100, "claude", ppid=1)
        proc.add(200, "bash", ppid=100)
        assert current_owner(proc_root=proc.root, start_pid=200,
                             env={"CLAUDE_PID": value}).pid == 100

    # -- Remote Control ------------------------------------------------

    def test_remote_control_tells_sessions_apart_by_session_id(self, proc):
        """One ``claude remote-control`` server runs many sessions: the
        session id is what makes each one's claim its own."""
        proc.add(100, "claude", ppid=1, starttime=4,
                 argv=["/home/u/.local/bin/claude", "remote-control",
                       "--spawn=same-dir"])
        proc.add(200, "bash", ppid=100)
        a = current_owner(proc_root=proc.root, start_pid=200,
                          env={"CLAUDE_CODE_SESSION_ID": "a"})
        b = current_owner(proc_root=proc.root, start_pid=200,
                          env={"CLAUDE_CODE_SESSION_ID": "b"})
        assert a.pid == b.pid == 100 and a != b

    def test_remote_control_without_a_session_id_has_no_owner(self, proc):
        proc.add(100, "claude", ppid=1,
                 argv=["claude", "remote-control"])
        proc.add(200, "bash", ppid=100)
        got, why = identify(proc_root=proc.root, start_pid=200, env=NO_ENV)
        assert got is None
        assert "Remote Control server" in why
        assert "CLAUDE_CODE_SESSION_ID" in why

    # -- no agent: the session leader (J-3) ----------------------------

    def test_no_agent_is_the_session_leader(self, proc):
        """A person at a terminal runs ``uv run tigerharness journal
        claim``: uv exits with the claim, the terminal's shell does not."""
        proc.add(1, "systemd", ppid=0)
        proc.add(100, "sshd", ppid=1)
        proc.add(200, "bash", ppid=100, starttime=77)
        proc.add(300, "uv", ppid=200)
        got = current_owner(proc_root=proc.root, start_pid=300, env=NO_ENV,
                            sid=200)
        assert got == proc.owner(200, 77)

    def test_the_leader_wins_over_a_program_below_it(self, proc):
        proc.add(200, "bash", ppid=1, starttime=7)
        proc.add(250, "python3", ppid=200)
        proc.add(300, "uv", ppid=250)
        assert current_owner(proc_root=proc.root, start_pid=300,
                             env=NO_ENV, sid=200).pid == 200

    def test_a_launcher_leader_gives_way_to_the_program_below(self, proc):
        """A cron job or a unit runs ``sh -c 'python3 job.py'``, and the
        job runs the claim through uv: the job is the owner."""
        proc.add(100, "sh", ppid=1)
        proc.add(150, "python3", ppid=100, starttime=15)
        proc.add(200, "uv", ppid=150)
        assert current_owner(proc_root=proc.root, start_pid=200,
                             env=NO_ENV, sid=100) == proc.owner(150, 15)

    def test_only_launchers_up_to_the_leader_is_the_leader(self, proc):
        proc.add(100, "sh", ppid=1, starttime=10)
        proc.add(150, "env", ppid=100)
        proc.add(200, "uv", ppid=150)
        assert current_owner(proc_root=proc.root, start_pid=200,
                             env=NO_ENV, sid=100).pid == 100

    def test_leader_not_above_us_is_the_nearest_non_launcher(self, proc):
        """The claim leads its own session (``setsid``), so the leader is
        not an ancestor."""
        proc.add(100, "bash", ppid=1)
        proc.add(200, "uv", ppid=100)
        assert current_owner(proc_root=proc.root, start_pid=200,
                             env=NO_ENV, sid=999).pid == 100

    def test_leader_not_above_us_and_only_launchers(self, proc):
        proc.add(100, "sh", ppid=0)
        proc.add(200, "uv", ppid=100)
        assert current_owner(proc_root=proc.root, start_pid=200,
                             env=NO_ENV, sid=999).pid == 200

    def test_session_leader_by_default_is_this_processes(self, proc):
        proc.add(os.getsid(0), "bash", ppid=1, starttime=12)
        proc.add(9000300, "uv", ppid=os.getsid(0))
        got = current_owner(proc_root=proc.root, start_pid=9000300, env=NO_ENV)
        assert got == proc.owner(os.getsid(0), 12)

    # -- walk limits ---------------------------------------------------

    def test_walk_stops_at_an_unreadable_ancestor(self, proc):
        proc.add(200, "bash", ppid=100)  # 100 does not exist
        assert current_owner(proc_root=proc.root, start_pid=200,
                             env=NO_ENV, sid=1).pid == 200

    def test_walk_stops_on_a_loop(self, proc):
        proc.add(200, "bash", ppid=201)
        proc.add(201, "bash", ppid=200)
        assert current_owner(proc_root=proc.root, start_pid=200,
                             env=NO_ENV, sid=1).pid == 200

    def test_walk_is_bounded(self, proc):
        for pid in range(1000, 1100):
            proc.add(pid, "bash", ppid=pid + 1)
        proc.add(1100, "claude", ppid=1)
        # 100 shells deep: past the bound, so no agent is found.
        assert current_owner(proc_root=proc.root, start_pid=1000,
                             env=NO_ENV, sid=1).pid == 1000

    # -- no owner ------------------------------------------------------

    def test_unreadable_start_is_none(self, proc):
        got, why = identify(proc_root=proc.root, start_pid=99999, env=NO_ENV)
        assert got is None and "cannot read process 99999" in why

    def test_start_pid_0_is_none(self, proc):
        """getppid() is 0 when the parent is outside our pid namespace."""
        assert current_owner(proc_root=proc.root, start_pid=0,
                             env=NO_ENV) is None

    def test_no_boot_id_is_none(self, tmp_path):
        """No /proc (not Linux): nobody can be identified."""
        got, why = identify(proc_root=tmp_path, start_pid=1, env=NO_ENV)
        assert got is None and "boot id or pid namespace" in why

    def test_no_pid_namespace_is_none(self, proc):
        (proc.root / "self" / "ns" / "pid").unlink()
        proc.add(100, "claude", ppid=1)
        assert current_owner(proc_root=proc.root, start_pid=100,
                             env=NO_ENV) is None

    def test_owner_gone_before_its_uid_is_read_is_none(self, proc,
                                                       monkeypatch):
        """The holder exits between the walk and the stat of its entry."""
        proc.add(100, "claude", ppid=1)
        walked = owner._ancestors(100, proc.root)
        proc.kill(100)
        monkeypatch.setattr(owner, "_ancestors", lambda *a: walked)
        got, why = identify(proc_root=proc.root, start_pid=100, env=NO_ENV)
        assert got is None and "cannot stat process 100" in why

    # -- defaults ------------------------------------------------------

    def test_starts_from_the_parent_by_default(self, proc):
        proc.add(os.getppid(), "claude", ppid=1, starttime=31)
        got = current_owner(proc_root=proc.root, env=NO_ENV)
        assert got == proc.owner(os.getppid(), 31)

    def test_default_start_unreadable_is_none(self, proc):
        assert current_owner(proc_root=proc.root, env=NO_ENV) is None

    def test_reads_the_default_root_and_environment(self, sandbox_proc,
                                                    monkeypatch):
        """The autouse sandbox makes this process's parent a claude
        session; the default root is the sandbox, and the default
        environment is this process's."""
        assert current_owner() == sandbox_proc.me()
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "from-env")
        assert current_owner().session_id == "from-env"


# ---------------------------------------------------------------------------
# is_alive / describe
# ---------------------------------------------------------------------------

class TestIsAlive:
    def test_running_process(self, proc):
        assert is_alive(proc.add(10, "claude", starttime=5), proc.root) is ALIVE

    def test_gone(self, proc):
        o = proc.add(10, "claude")
        proc.kill(10)
        assert is_alive(o, proc.root) is DEAD

    def test_pid_reused(self, proc):
        o = proc.add(10, "claude", starttime=5)
        proc.add(10, "bash", starttime=6)
        assert is_alive(o, proc.root) is DEAD

    def test_other_boot(self, proc):
        o = proc.add(10, "claude", starttime=5)
        assert is_alive(replace(o, boot_id="an-earlier-boot"),
                        proc.root) is DEAD
        assert is_alive(o, proc.root) is ALIVE

    @pytest.mark.parametrize("state", ["Z", "X", "x"])
    def test_exited_but_not_reaped(self, proc, state):
        assert is_alive(proc.add(10, "claude", state=state),
                        proc.root) is DEAD

    @pytest.mark.parametrize("state", ["R", "S", "D", "T", "I"])
    def test_running_states(self, proc, state):
        assert is_alive(proc.add(10, "claude", state=state),
                        proc.root) is ALIVE

    # -- unknown: whatever cannot be checked (C-5) ----------------------

    def test_no_proc_is_unknown(self, tmp_path):
        """Nothing here can say: never a reason to take the task over."""
        o = FakeProc(tmp_path / "elsewhere").owner(10, 5)
        assert is_alive(o, tmp_path) is UNKNOWN

    def test_another_pid_namespace_is_unknown(self, proc):
        """The reader is in a sandbox with its own pid namespace: pid 10
        here is not the owner's pid 10."""
        o = proc.add(10, "claude", starttime=5)
        proc.set_pidns("pid:[4026532999]")
        assert is_alive(o, proc.root) is UNKNOWN
        proc.kill(10)
        assert is_alive(o, proc.root) is UNKNOWN

    def test_unreadable_pid_namespace_is_unknown(self, proc):
        o = proc.add(10, "claude")
        (proc.root / "self" / "ns" / "pid").unlink()
        assert is_alive(o, proc.root) is UNKNOWN

    def test_another_users_missing_process_is_unknown(self, proc):
        """``hidepid=2`` hides other users' processes: a missing entry
        proves nothing about them. Our own missing process is dead."""
        o = proc.owner(10, 5, uid=os.getuid() + 1)
        assert is_alive(o, proc.root) is UNKNOWN
        assert is_alive(replace(o, uid=os.getuid()), proc.root) is DEAD

    def test_unreadable_entry_is_unknown(self, proc):
        """``hidepid=1`` or a permission error: the entry is there but
        cannot be read (a directory stands in for an unreadable file)."""
        o = proc.add(10, "claude")
        (proc.root / "10" / "stat").unlink()
        (proc.root / "10" / "stat").mkdir()
        assert is_alive(o, proc.root) is UNKNOWN

    def test_garbled_entry_is_unknown(self, proc):
        o = proc.add(10, "claude")
        (proc.root / "10" / "stat").write_text("garbage")
        assert is_alive(o, proc.root) is UNKNOWN

    def test_default_root(self, sandbox_proc):
        assert is_alive(sandbox_proc.me()) is ALIVE
        assert is_alive(sandbox_proc.owner(9099999, 1)) is DEAD


class TestDescribe:
    def test_live_names_the_program(self, proc):
        assert describe(proc.add(10, "claude"), proc.root) == "pid 10 (claude)"

    def test_gone_or_reused_is_just_the_pid(self, proc):
        o = proc.add(10, "claude", starttime=5)
        proc.add(10, "bash", starttime=6)
        assert describe(o, proc.root) == "pid 10"
        proc.kill(10)
        assert describe(o) == "pid 10"

    def test_names_the_session(self, proc):
        o = replace(proc.add(10, "claude"), session_id="s-9")
        assert describe(o, proc.root) == "pid 10 (claude), session s-9"


class TestOwnerFromDict:
    @pytest.mark.parametrize("session", [None, "s-1"])
    def test_round_trip(self, session):
        o = Owner(pid=1, starttime=0, boot_id="b", pidns="pid:[2]", uid=0,
                  session_id=session)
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
    assert is_alive(me, real) is ALIVE
    assert read_stat(os.getpid(), real).ppid == os.getppid()


# ---------------------------------------------------------------------------
# Claims and the vendors (ADR 0019): the record is the one older versions
# read and write, and each vendor's session holds its own claim.
# ---------------------------------------------------------------------------

#: What a claim made before the adapters recorded, for a Claude session with
#: an id, a Codex one inside it, and a Codex one alone.
RECORDED = {
    "claude": {"pid": 100, "starttime": 5, "boot_id": BOOT_ID,
               "pidns": PIDNS, "uid": os.getuid(), "session_id": "s-1"},
    "inner codex": {"pid": 150, "starttime": 9, "boot_id": BOOT_ID,
                    "pidns": PIDNS, "uid": os.getuid(), "session_id": "s-1"},
    "codex": {"pid": 160, "starttime": 7, "boot_id": BOOT_ID,
              "pidns": PIDNS, "uid": os.getuid()},
}
IN_CLAUDE = {"CLAUDE_PID": "100", "CLAUDE_CODE_SESSION_ID": "s-1"}


@pytest.fixture
def three(proc) -> dict[str, tuple[int, dict[str, str]]]:
    """Those three sessions: the shell each claims from, and its
    environment."""
    proc.add(1, "systemd", ppid=0)
    proc.add(100, "claude", ppid=1, starttime=5)
    proc.add(200, "bash", ppid=100)
    proc.add(150, "codex", ppid=200, starttime=9)
    proc.add(201, "bash", ppid=150)
    proc.add(160, "codex", ppid=1, starttime=7)
    proc.add(202, "bash", ppid=160)
    return {"claude": (200, IN_CLAUDE), "inner codex": (201, IN_CLAUDE),
            "codex": (202, NO_ENV)}


@pytest.mark.parametrize("who", RECORDED)
def test_a_claim_is_recorded_as_it_always_was(proc, three, who):
    """Byte for byte: a landing or an undo in the middle of a task leaves
    its session the holder."""
    start, env = three[who]
    me = current_owner(proc_root=proc.root, start_pid=start, env=env)
    assert me.to_dict() == RECORDED[who]
    assert Owner.from_dict(RECORDED[who]) == me


@pytest.mark.parametrize("who, vendor", [
    ("claude", "claude"), ("inner codex", "chatgpt"), ("codex", "chatgpt")])
def test_the_vendor_that_claims(proc, three, who, vendor):
    start, env = three[who]
    assert owner.claiming_vendor(proc_root=proc.root, start_pid=start,
                                 env=env).name == vendor


def test_no_vendor_claims_from_a_terminal(proc):
    proc.add(200, "bash", ppid=1)
    assert owner.claiming_vendor(proc_root=proc.root, start_pid=200,
                                 env=NO_ENV) is None


def test_an_inner_sessions_claim_ends_with_it_not_with_the_outer(proc, three):
    inner = Owner.from_dict(RECORDED["inner codex"])
    outer = Owner.from_dict(RECORDED["claude"])
    assert (is_alive(inner, proc.root), is_alive(outer, proc.root)) == (
        ALIVE, ALIVE)
    proc.kill(150)
    assert (is_alive(inner, proc.root), is_alive(outer, proc.root)) == (
        DEAD, ALIVE)


def test_codex_remote_control_has_no_owner(proc):
    """One process, many sessions, and no id to tell them apart."""
    proc.add(100, "codex", ppid=1, argv=["codex", "remote-control"])
    proc.add(200, "bash", ppid=100)
    got, why = identify(proc_root=proc.root, start_pid=200, env=NO_ENV)
    assert got is None and "nothing tells this one apart" in why


def test_the_session_id_an_environment_names():
    assert owner.session_id(IN_CLAUDE) == "s-1"
    assert owner.session_id({"CLAUDE_CODE_SESSION_ID": " "}) is None


def test_a_vendor_that_knows_no_session_of_its_own_is_passed_over(
        proc, three, monkeypatch):
    from dataclasses import replace as but

    from tigerharness import vendors

    real = vendors.adapter
    monkeypatch.setattr(vendors, "adapter", lambda name: (
        but(real(name), session=None) if name == "chatgpt" else real(name)))
    assert owner.claiming_vendor(proc_root=proc.root, start_pid=201,
                                 env=IN_CLAUDE).name == "claude"
