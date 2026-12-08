"""Tests for the team hard-limits PreToolUse guard (ADR 0014)."""
from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path

import pytest

from tigerharness import hard_limits as hl
from tigerharness.init import (
    HARD_LIMITS_HOOK, hard_limits_registered, install_hard_limits_hook,
    main as init_main,
)


@pytest.fixture
def team(tmp_path: Path) -> Path:
    root = tmp_path / "teams" / "Shohoku"
    (root / "configs").mkdir(parents=True)
    (root / "configs" / "repos.yaml").write_text(
        "# where things live\n"
        "team_root: .\n"
        "project: ../../tigerharness  # the checkout\n"
        "quoted: \"../../other\"\n"
        "not a key line\n"
    )
    return root


@pytest.fixture
def on_branch(monkeypatch: pytest.MonkeyPatch):
    def _set(branch: str | None) -> list[Path]:
        seen: list[Path] = []

        def _branch(repo: Path) -> str | None:
            seen.append(repo)
            return branch

        monkeypatch.setattr(hl, "current_branch", _branch)
        return seen
    return _set


# ------------------------------------------------------------- git / shell


@pytest.mark.parametrize("command", [
    "git push --force origin work/x",
    "git push -f",
    "git push --force-with-lease=work/x origin work/x",
    "git push --force-if-includes origin x",
    "git push --mirror origin",
    "git push origin +work/x",
    "git push origin main",
    "git push origin HEAD:refs/heads/master",
    "git add -A",
    "git add --all",
    "git add .",
    "git add :/",
    "git commit --no-verify -m x",
    "git commit -n -m x",
    "git push --no-verify origin work/x",
    "git commit --amend --no-edit",
    "sudo nixos-rebuild switch",
    "cd repo && git add .",
    "uv run pytest; git push origin main",
    "FOO=1 /usr/bin/git -c user.name=x push origin main",
    "echo $(git add -A)",
])
def test_denied(command: str, on_branch) -> None:
    on_branch("work/x")
    assert hl.git_violation(command, Path("/r")) is not None


@pytest.mark.parametrize("command", [
    "git push origin work/2026-12-08-x",
    "git push origin main:work/copy",
    "git push --tags",
    "git push --all origin",
    "git add src/a.py tests/test_a.py",
    "git commit -F msg.txt",
    "git status",
    "git",
    "ls -la && echo done",
    "",
    "   ;  ",
    "git log --format='%h unbalanced",
])
def test_allowed(command: str, on_branch) -> None:
    on_branch("work/x")
    assert hl.git_violation(command, Path("/r")) is None


BLANKET = "git add " + "-A"


@pytest.mark.parametrize("command, denied", [
    # Heredoc bodies are data: a commit message may name a forbidden command.
    (f"cat > m.txt <<'EOF'\nnever run `{BLANKET}` here\nEOF\ngit commit -F m.txt", False),
    (f"cat <<-EOF > m\n\t{BLANKET}\n\tEOF\n", False),
    (f"cat > m <<EOF\nbody\nEOF\n{BLANKET}", True),          # after the body
    # A <<< here-string is not a heredoc: the next line is a command.
    (f"cat <<<'EOF'\n{BLANKET}", True),
    # Quotes are respected; unquoted substitution is not hidden.
    (f'git commit -m "fix; {BLANKET}"', False),
    (f"git commit -m 'x `{BLANKET}` y'", False),
    (f"echo `{BLANKET}`", True),
    (f"echo $({BLANKET})", True),
    (f"git status > out.txt && {BLANKET}", True),
    # Unbalanced quotes fall back to a plain split on the separators.
    (f"echo 'oops ; {BLANKET}", True),
])
def test_shell_parsing(command: str, denied: bool, on_branch) -> None:
    on_branch("work/x")
    assert (hl.git_violation(command, Path("/r")) is not None) is denied


def test_bare_push_on_main_is_denied_and_follows_cd_and_C(on_branch) -> None:
    seen = on_branch("main")
    assert "pushes main" in hl.git_violation("git push", Path("/r"))
    assert "pushes main" in hl.git_violation(
        "cd sub && git -C nested push origin", Path("/r"))
    assert seen == [Path("/r"), Path("/r/sub/nested")]


def test_bare_push_off_main_is_allowed(on_branch) -> None:
    on_branch(None)
    assert hl.git_violation("git push") is None


def test_dangling_C_is_tolerated(on_branch) -> None:
    on_branch("work/x")
    assert hl.git_violation("git -C", Path("/r")) is None


def test_current_branch_real_repo(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", "-b", "trunk", str(tmp_path)], check=True)
    assert hl.current_branch(tmp_path) == "trunk"
    assert hl.current_branch(tmp_path / "missing") is None


def test_current_branch_without_git(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(*a, **k):
        raise FileNotFoundError("git")
    monkeypatch.setattr(hl.subprocess, "run", _boom)
    assert hl.current_branch(Path("/r")) is None


# ------------------------------------------------------------- write zones


def test_write_zones(team: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TMPDIR", str(tmp_path / "t"))
    zones = hl.write_zones(team, tmp_path / "home")
    assert team.resolve() in zones
    assert (tmp_path / "tigerharness").resolve() in zones
    assert (tmp_path / "other").resolve() in zones
    assert (tmp_path / "home" / ".claude" / "projects").resolve() in zones
    assert (tmp_path / "t").resolve() in zones
    monkeypatch.delenv("TMPDIR")
    assert Path("/tmp").resolve() in hl.write_zones(team, tmp_path)


def test_no_repos_yaml(tmp_path: Path) -> None:
    assert hl._repos_paths(tmp_path) == []


@pytest.mark.parametrize("target, outside", [
    ("notes.md", False),                      # relative, inside team root
    ("../../tigerharness/src/x.py", False),   # the project zone
    ("/etc/passwd", True),
    ("~/.claude/settings.json", True),        # user settings are not a zone
    ("~/.claude/projects/p/memory/m.md", False),
])
def test_path_outside_zones(team: Path, target: str, outside: bool,
                            monkeypatch: pytest.MonkeyPatch) -> None:
    # A home outside /tmp: the temp dirs are a write zone of their own.
    home = Path("/nonexistent-home")
    monkeypatch.setenv("HOME", str(home))
    got = hl.path_outside_zones(target, cwd=team, team_root=team, home=home)
    assert (got is not None) is outside


# ------------------------------------------------------------- decide / main


def test_decide(team: Path, tmp_path: Path, on_branch) -> None:
    on_branch("work/x")
    home = tmp_path / "home"
    d = hl.decide({"tool_name": "Bash", "tool_input": {"command": "git add -A"}},
                  team_root=team, home=home)
    assert d["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert d["hookSpecificOutput"]["permissionDecisionReason"].startswith("Hard limit:")
    assert hl.decide({"tool_name": "Bash", "tool_input": {"command": "ls"}},
                     team_root=team, home=home) is None
    ask = hl.decide({"tool_name": "Write", "cwd": str(team),
                     "tool_input": {"file_path": "/etc/x"}},
                    team_root=team, home=home)
    assert ask["hookSpecificOutput"]["permissionDecision"] == "ask"
    assert hl.decide({"tool_name": "NotebookEdit",
                      "tool_input": {"notebook_path": str(team / "n.ipynb")}},
                     team_root=team, home=home) is None
    assert hl.decide({"tool_name": "Edit", "tool_input": {}},
                     team_root=team, home=home) is None
    assert hl.decide({"tool_name": "Read", "tool_input": {"file_path": "/etc/x"}},
                     team_root=team, home=home) is None


def test_main_emits_decision(team: Path) -> None:
    out = io.StringIO()
    event = {"tool_name": "Bash", "tool_input": {"command": "sudo ls"}}
    assert hl.main(io.StringIO(json.dumps(event)), out,
                   {"CLAUDE_PROJECT_DIR": str(team)}) == 0
    assert json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_main_allows_silently(team: Path) -> None:
    out = io.StringIO()
    event = {"tool_name": "Bash", "tool_input": {"command": "ls"}}
    assert hl.main(io.StringIO(json.dumps(event)), out, {}) == 0
    assert out.getvalue() == ""


def test_main_fails_open_on_garbage(capsys: pytest.CaptureFixture[str],
                                    monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hl.sys, "stdin", io.StringIO("not json"))
    assert hl.main() == 0
    assert capsys.readouterr().out == ""


def test_installed_copy_runs_standalone(tmp_path: Path, team: Path) -> None:
    """The copy init writes must run with a bare python3: stdlib only, and
    the team root found from its own location."""
    assert install_hard_limits_hook(team) == team / HARD_LIMITS_HOOK
    assert install_hard_limits_hook(team) is None  # never overwritten
    event = {"tool_name": "Write", "tool_input": {"file_path": "/etc/hosts"}}
    proc = subprocess.run(
        ["python3", "-I", str(team / HARD_LIMITS_HOOK)],
        input=json.dumps(event), capture_output=True, text=True, check=True,
        env={"PATH": "/usr/bin:/bin:/run/current-system/sw/bin"},
    )
    assert json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"] == "ask"


# ------------------------------------------------------------- init wiring


def test_registered(tmp_path: Path) -> None:
    settings = tmp_path / ".claude" / "settings.json"
    assert not hard_limits_registered(tmp_path)
    settings.parent.mkdir(parents=True)
    settings.write_text("{not json")
    assert not hard_limits_registered(tmp_path)
    settings.write_text(json.dumps({"hooks": {"PreToolUse": [
        "junk", {"hooks": ["junk", {"command": "other"}]}]}}))
    assert not hard_limits_registered(tmp_path)
    settings.write_text(json.dumps({"hooks": {"PreToolUse": [
        {"hooks": [{"command": "python3 x/.claude/hooks/hard-limits.py"}]}]}}))
    assert hard_limits_registered(tmp_path)


def test_new_team_gets_guard_and_registration(tmp_path: Path) -> None:
    assert init_main(["--dir", str(tmp_path), "--team", "tigers", "--persona",
                      "chief", "--yes", "--no-slack", "--no-memory",
                      "--no-multi-team", "--no-remote-control"]) == 0
    team = tmp_path / "tigers"
    assert (team / HARD_LIMITS_HOOK).exists()
    assert hard_limits_registered(team)


def test_refresh_installs_guard_and_explains_settings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    assert init_main(["--dir", str(tmp_path), "--team", "tigers", "--persona",
                      "chief", "--yes", "--no-slack", "--no-memory",
                      "--no-multi-team", "--no-remote-control"]) == 0
    team = tmp_path / "tigers"
    (team / HARD_LIMITS_HOOK).unlink()
    (team / ".claude" / "settings.json").write_text("{}\n")
    capsys.readouterr()
    assert init_main(["--refresh", "--dir", str(tmp_path), "--team", "tigers"]) == 0
    out = capsys.readouterr().out
    assert "Installed the hard-limits guard" in out
    assert "does not run the hard-limits guard yet" in out
    assert (team / ".claude" / "settings.json").read_text() == "{}\n"
    # Second refresh: guard present, nothing else to do, settings note again.
    assert init_main(["--refresh", "--dir", str(tmp_path), "--team", "tigers"]) == 0
    out = capsys.readouterr().out
    assert "Installed the hard-limits guard" not in out
    assert "Nothing to do" in out
