"""PreToolUse guard for a team's hard limits (ADR 0014).

Rules that used to live only in persona prompts ("the Operator pushes
main", "add files explicitly", "write only inside the two zones") are
enforced here, so they hold for every session in the team root: phone
sessions over Remote Control, the drive timer's ``claude -p``, and hand
sessions alike. Claude Code runs this as a ``PreToolUse`` command hook
and applies its decision even in bypass-permissions mode.

``tigerharness init`` copies this file into
``<team>/.claude/hooks/hard-limits.py`` and registers it in
``.claude/settings.json``; it runs with the system ``python3``. So it is
**standard library only**, and it fails *open*: an unexpected input or
an internal error lets the tool call through rather than bricking the
session.

Decisions:

- ``deny`` for git and shell actions the Operator never delegates:
  force-pushes, pushes to ``main``/``master`` (named, or a bare
  ``git push`` while that branch is checked out), ``git add -A`` /
  ``--all`` / ``.``, ``--no-verify``, ``git commit --amend``, ``sudo``.
- ``ask`` for a file edit (Edit/Write/MultiEdit/NotebookEdit) outside
  the write zones: the team root, every path in ``configs/repos.yaml``,
  Claude Code's memory and plans under ``~/.claude/``, and temp
  directories. The
  Operator may approve such a write for one session; with nobody there
  to ask (a headless drive), ``ask`` means no.

Shell commands that write files are not path-checked: a command line
cannot be judged reliably. That limit stays a written rule.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

log = logging.getLogger("tigerharness.hard_limits")

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
_PROTECTED_BRANCHES = {"main", "master"}
#: Shell punctuation: a token made only of these separates commands
#: (``;`` ``&&`` ``||`` ``|`` ``&`` newline, subshells, backticks) or is a
#: redirect, so it ends the current command either way.
_PUNCT = ";&|()<>\n`"
#: A heredoc opener (``<<EOF``, ``<<-'EOF'``), not a ``<<<`` here-string.
_HEREDOC_RE = re.compile(r"(?<!<)<<(?!<)-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")


def _strip_heredocs(command: str) -> str:
    """Drop heredoc bodies: they are data (a commit message, a file being
    written), never commands, and must not trip the guard."""
    lines = command.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        out.append(lines[i])
        delimiters = [m.group(2) for m in _HEREDOC_RE.finditer(lines[i])]
        i += 1
        for delimiter in delimiters:
            while i < len(lines) and lines[i].strip() != delimiter:
                i += 1
            i += 1
    return "\n".join(out)


def _segments(command: str) -> list[list[str]]:
    """*command* as simple commands (token lists), split the way the shell
    splits them: quotes respected, heredoc bodies skipped. Unbalanced
    quotes fall back to a plain split on the separators."""
    text = _strip_heredocs(command)
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=_PUNCT)
        lexer.whitespace = " \t\r"
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        tokens = re.sub(r"([;&|()\n`])", r" \1 ", text).split()
    segments: list[list[str]] = [[]]
    for token in tokens:
        if token and all(c in _PUNCT for c in token):
            segments.append([])
        else:
            segments[-1].append(token)
    return [s for s in segments if s]


def _git_args(tokens: list[str], cwd: Path) -> tuple[list[str], Path] | None:
    """``(arguments after git's global options, the repo dir)``, or None
    if *tokens* is not a git invocation. Skips env assignments; follows
    ``-C <dir>``; skips ``-c <k=v>`` and other global flags."""
    i = 0
    while i < len(tokens) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tokens[i]):
        i += 1
    if i >= len(tokens) or os.path.basename(tokens[i]) != "git":
        return None
    i += 1
    while i < len(tokens) and tokens[i].startswith("-"):
        if tokens[i] == "-C" and i + 1 < len(tokens):
            cwd = cwd / Path(tokens[i + 1]).expanduser()
        i += 2 if tokens[i] in ("-C", "-c") else 1
    return tokens[i:], cwd


def current_branch(repo: Path) -> str | None:
    """The checked-out branch in *repo*, or None (detached, not a repo,
    no git, or too slow)."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "symbolic-ref", "--short", "-q", "HEAD"],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout.strip() or None


def _push_violation(args: list[str], repo: Path) -> str | None:
    positional = [a for a in args if not a.startswith("-")]
    if len(positional) <= 1 and not ({"--all", "--tags"} & set(args)):
        # `git push` / `git push <remote>`: pushes the current branch.
        branch = current_branch(repo)
        if branch in _PROTECTED_BRANCHES:
            return f"the Operator pushes {branch}, not an agent"
    for arg in args:
        if arg in ("-f", "--force", "--mirror") or arg.startswith(
            "--force-with-lease"
        ) or arg.startswith("--force-if-includes"):
            return "force-pushing is never done by an agent"
        if arg.startswith("+"):
            return "a '+refspec' is a force-push"
        if not arg.startswith("-"):
            target = arg.split(":")[-1].removeprefix("refs/heads/")
            if target in _PROTECTED_BRANCHES:
                return f"the Operator pushes {target}, not an agent"
    return None


def git_violation(command: str, cwd: Path | None = None) -> str | None:
    """Why *command* breaks a hard limit, or None. *cwd* is where it runs;
    a ``cd <dir>`` segment moves it for the segments after it."""
    cwd = cwd or Path.cwd()
    for tokens in _segments(command):
        if tokens[0] == "sudo":
            return "sudo is not available to agents"
        if tokens[0] == "cd" and len(tokens) == 2:
            cwd = cwd / Path(tokens[1]).expanduser()
            continue
        parsed = _git_args(tokens, cwd)
        if not parsed or not parsed[0]:
            continue
        (sub, *rest), repo = parsed
        if "--no-verify" in rest or (sub == "commit" and "-n" in rest):
            return "--no-verify skips the checks that guard every commit"
        if sub == "push":
            reason = _push_violation(rest, repo)
            if reason:
                return reason
        if sub == "add" and any(a in ("-A", "--all", ".", ":/") for a in rest):
            return (
                "add files by name: a blanket add sweeps in other sessions' "
                "untracked work"
            )
        if sub == "commit" and "--amend" in rest:
            return "make a new commit instead of amending"
    return None


def _repos_paths(team_root: Path) -> list[Path]:
    """Every path value in ``configs/repos.yaml`` (relative to the team root).

    A line parser, not YAML: the file is flat ``key: path`` lines, and
    the guard must not need PyYAML.
    """
    try:
        text = (team_root / "configs" / "repos.yaml").read_text(encoding="utf-8")
    except OSError:
        return []
    out: list[Path] = []
    for line in text.splitlines():
        m = re.match(r"^\s*[A-Za-z0-9_-]+\s*:\s*([^#]+?)\s*(?:#.*)?$", line)
        if m:
            value = m.group(1).strip().strip("\"'")
            out.append((team_root / Path(value).expanduser()).resolve())
    return out


def write_zones(team_root: Path, home: Path) -> list[Path]:
    zones = [team_root.resolve(), *_repos_paths(team_root)]
    zones += [(home / ".claude" / d).resolve()
              for d in ("projects", "plans", "agent-memory")]
    for tmp in {"/tmp", tempfile.gettempdir(), os.environ.get("TMPDIR", "")}:
        if tmp:
            zones.append(Path(tmp).resolve())
    return zones


def _inside(path: Path, zone: Path) -> bool:
    return path == zone or zone in path.parents


def path_outside_zones(
    file_path: str, *, cwd: Path, team_root: Path, home: Path,
) -> Path | None:
    """The resolved path when it is outside every write zone, else None."""
    p = Path(file_path).expanduser()
    if not p.is_absolute():
        p = cwd / p
    p = p.resolve()
    if any(_inside(p, z) for z in write_zones(team_root, home)):
        return None
    return p


def decide(event: dict, *, team_root: Path, home: Path) -> dict | None:
    """The hook output for one PreToolUse *event*, or None to allow."""
    tool = event.get("tool_name")
    tool_input = event.get("tool_input") or {}
    cwd = Path(event.get("cwd") or team_root)
    if tool == "Bash":
        reason = git_violation(str(tool_input.get("command", "")), cwd)
        if reason:
            return _decision("deny", f"Hard limit: {reason}.")
        return None
    if tool in EDIT_TOOLS:
        target = tool_input.get("file_path") or tool_input.get("notebook_path")
        if not target:
            return None
        outside = path_outside_zones(
            str(target), cwd=cwd, team_root=team_root, home=home,
        )
        if outside is not None:
            return _decision(
                "ask",
                f"{outside} is outside this team's write zones (the team "
                f"root and configs/repos.yaml). It needs the Operator's OK "
                f"for this session.",
            )
    return None


def _decision(kind: str, reason: str) -> dict:
    log.info("hard-limits: %s -- %s", kind, reason)
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": kind,
        "permissionDecisionReason": reason,
    }}


def main(stdin=None, stdout=None, env=None) -> int:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    env = os.environ if env is None else env
    try:
        event = json.load(stdin)
        root = env.get("CLAUDE_PROJECT_DIR") or str(
            Path(__file__).resolve().parents[2]
        )
        out = decide(event, team_root=Path(root), home=Path.home())
    except Exception:  # fail open: never brick a session on a guard bug
        return 0
    if out is not None:
        stdout.write(json.dumps(out) + "\n")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
