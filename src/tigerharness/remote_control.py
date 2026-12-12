"""An always-on Claude Code Remote Control server per team (ADR 0014).

``claude remote-control`` serves one folder to the claude.ai and Claude
mobile apps: the Operator opens a session on the phone and it runs on
this machine, in the team root, with the team's own settings. This
module installs it as a systemd *user* unit so it starts at boot (with
``loginctl enable-linger``) and comes back whenever it exits. The server
quits on its own after about ten minutes offline, and nothing in Claude
Code can change that, so ``Restart=always`` is what keeps it up.

One unit per team, named ``claude-rc-<team>.service``. Ownership is
decided by content, never by name: a unit belongs to a team when its
``WorkingDirectory=`` is that team root. That is what :func:`owned_units`
checks, and what ``tigerharness dismiss`` uses (the cross-root rule from
the 2026-06-12 bridge incident).

Choices baked into the unit, all verified on 2026-12-07/08 with Claude
Code v2.1.300:

- ``--spawn=same-dir``: every phone session works in the live team root.
  ``worktree`` would split ``journal/`` and memory across copies.
- ``--no-create-session-in-dir``: without it, every restart pre-creates
  an empty session in the app's list.
- ``--remote-control-session-name-prefix <team>``: sessions are listed
  as ``<team>-...`` instead of ``<hostname>-...``.
- An explicit ``PATH``: a systemd user unit gets only ``/usr/bin:/bin``,
  which hides ``claude``, ``git``, ``uv`` and friends from the sessions.
  The team's own ``tigerharness`` folder (:func:`team_bin_dir`) closes
  it, so skills can run ``tigerharness journal ...`` from a phone session
  while ``python3`` still resolves to the system one.
- ``TIGERHARNESS_RC_UNIT=<unit>``: every session the server spawns
  inherits it, so a command run *from a phone session* knows it lives
  inside the unit. Restarting or stopping that unit would kill the
  command halfway, so :func:`install` defers the restart and ``dismiss``
  refuses.

Linux only. The server needs the normal claude.ai login on this machine
(API keys and ``CLAUDE_CODE_OAUTH_TOKEN`` cannot start Remote Control).
"""
from __future__ import annotations

import argparse
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ._logging import ALSO_PRINTED

log = logging.getLogger("tigerharness.remote_control")

UNIT_PREFIX = "claude-rc-"
#: Set in the unit, so it reaches every session the server spawns.
INSIDE_ENV = "TIGERHARNESS_RC_UNIT"
_WORKDIR_LINE_RE = re.compile(r"^WorkingDirectory\s*=\s*(.*?)\s*$")
_PATH_LINE_RE = re.compile(r'^Environment\s*=\s*"PATH=(.*)"\s*$')
_SYSTEMCTL_TIMEOUT_S = 60.0

Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def _is_linux() -> bool:
    return sys.platform.startswith("linux")


def _have_systemctl() -> bool:
    return shutil.which("systemctl") is not None


def _systemctl(  # pragma: no cover - replaced by a recorder in the suite
    args: list[str], timeout: float = _SYSTEMCTL_TIMEOUT_S,
) -> "subprocess.CompletedProcess[str]":
    """Run ``systemctl --user <args>``. The suite replaces this with a
    recorder (``tests/conftest.py``), so a test can never touch the real
    user manager; tests that check the calls pass ``runner=``."""
    return subprocess.run(
        ["systemctl", "--user", *args],
        check=False, capture_output=True, text=True, timeout=timeout,
    )


def default_unit_dir(home: Path | None = None) -> Path:
    return (home or Path.home()) / ".config" / "systemd" / "user"


def unit_slug(team_dir: Path) -> str:
    """Lower-case, unit-safe form of the team folder's name."""
    slug = re.sub(r"[^a-z0-9_.-]+", "-", team_dir.name.lower()).strip("-.")
    return slug or "team"


def unit_name(team_dir: Path) -> str:
    return f"{UNIT_PREFIX}{unit_slug(team_dir)}.service"


def find_claude(
    *, home: Path | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> Path | None:
    """The ``claude`` the unit should run.

    The native installer's ``~/.local/bin/claude`` comes first: it is a
    symlink the installer moves on every update, so the unit keeps
    running the current version. It is deliberately *not* resolved.
    Otherwise the first ``claude`` on ``PATH``.
    """
    native = (home or Path.home()) / ".local" / "bin" / "claude"
    if native.exists() and os.access(native, os.X_OK):
        return native
    found = which("claude")
    return Path(found) if found else None


def _is_venv_bin(entry: str) -> bool:
    return (
        "/.venv/" in entry + "/"
        or (Path(entry).parent / "pyvenv.cfg").exists()
        or entry == os.path.join(os.environ.get("VIRTUAL_ENV", "\0"), "bin")
    )


def service_path(current_path: str, claude_bin: Path) -> str:
    """The ``PATH`` to bake into the unit.

    ``claude``'s own directory first, then the caller's ``PATH`` minus
    entries that would go stale or surprise a session: relative entries,
    ``/nix/store/...`` paths (garbage-collected on NixOS) and virtualenv
    ``bin`` directories (they would shadow the system ``python``).
    ``/usr/bin`` and ``/bin`` close the list so it is never empty.
    """
    entries = [str(claude_bin.parent)]
    for entry in current_path.split(os.pathsep):
        if not entry:
            continue
        entry = entry.rstrip("/") or "/"
        if (
            not os.path.isabs(entry)
            or entry.startswith("/nix/store/")
            or _is_venv_bin(entry)
        ):
            continue
        entries.append(entry)
    entries += ["/usr/bin", "/bin"]
    return os.pathsep.join(dict.fromkeys(entries))


def _which_tigerharness() -> str | None:
    """``tigerharness`` on this process's PATH. A function, so the suite can
    keep the host's own install out of every unit (``tests/conftest.py``)."""
    return shutil.which("tigerharness")


def _is_throwaway(bin_dir: Path) -> bool:
    """A folder that may vanish under a unit: the Nix store, a temp dir
    (``/tmp`` itself as well as ``$TMPDIR``), a tool cache (``uvx`` and
    ``pipx run`` install under ``.cache``), or a git worktree, which is
    deleted when its branch lands."""
    text = str(bin_dir) + "/"
    temps = {tempfile.gettempdir().rstrip("/") + "/", "/tmp/"}
    return (
        text.startswith("/nix/store/")
        or any(text.startswith(temp) for temp in temps)
        or "/.worktrees/" in text
        or ".cache" in bin_dir.parts
    )


def team_bin_dir(
    team_dir: Path, *, which: Callable[[], str | None] | None = None,
) -> Path | None:
    """The folder holding the team's ``tigerharness``, or None.

    ``<team>/.venv/bin`` first, then ``<team>/../.venv/bin`` (one venv for
    every team under a shared root), then the folder of the
    ``tigerharness`` on PATH unless it is a throwaway one
    (:func:`_is_throwaway`), which a unit would outlive.
    """
    for venv in (team_dir / ".venv", team_dir.parent / ".venv"):
        exe = venv / "bin" / "tigerharness"
        if exe.is_file() and os.access(exe, os.X_OK):
            return exe.parent
    found = (which or _which_tigerharness)()
    if found:
        bin_dir = Path(found).absolute().parent
        if not _is_throwaway(bin_dir):
            return bin_dir
    return None


def path_with_bin_dir(path_env: str, bin_dir: Path | None) -> str:
    """*path_env* with *bin_dir* appended last, once.

    Last on purpose: the folder is a virtualenv's ``bin``, and anywhere
    earlier its ``python3`` would shadow the system one for every session.
    """
    if bin_dir is None or str(bin_dir) in path_env.split(os.pathsep):
        return path_env
    return os.pathsep.join([path_env, str(bin_dir)]) if path_env else str(bin_dir)


def _check_value(value: str) -> str:
    """Refuse a value that could break out of its unit line."""
    if any(ord(c) < 32 or c in '"\\' for c in value):
        raise ValueError(f"cannot put {value!r} in a systemd unit")
    return value


def _spec(value: str) -> str:
    """Escape systemd's ``%`` specifiers (every field below expands them)."""
    return _check_value(value).replace("%", "%%")


#: Characters an ``Exec*=`` word may hold without quotes. Anything else is
#: special to systemd's word splitting (a space, ``'``, ``;``) or to a
#: shell, and gets double quotes.
_PLAIN_WORD_RE = re.compile(r"^[A-Za-z0-9_./:@+,=-]+$")


def _quote_word(value: str, escaped: str) -> str:
    return escaped if _PLAIN_WORD_RE.match(value) else f'"{escaped}"'


def _exec_word(value: str) -> str:
    """An argument of an ``Exec*=`` line.

    ``%`` and ``$`` are escaped (systemd expands both in arguments), and a
    word with anything but plain characters is double-quoted: systemd
    splits on spaces and treats ``'`` as a quote, so ``/home/O'Neil/x``
    would otherwise break the line. ``_check_value`` has already refused
    ``"``, ``\\`` and control characters, so nothing inside the quotes
    needs escaping. Only ``Exec*=`` lines unquote; ``WorkingDirectory=``
    is taken literally and must never be quoted.
    """
    return _quote_word(value, _spec(value).replace("$", "$$"))


def _exec_path(value: str) -> str:
    """The executable of an ``Exec*=`` line, which systemd treats apart
    from the arguments: it expands ``%`` specifiers but never ``$``, so
    ``$`` stays as it is, and it refuses any quote in the path, so a
    path with ``'`` raises ValueError (a symlink without one works).
    Verified with systemd 262 (``systemd-analyze verify``)."""
    if "'" in value:
        raise ValueError(
            f"cannot run {value!r} from a systemd unit: systemd refuses an "
            f"executable path with a quote in it. Use a path without one "
            f"(a symlink works).")
    return _quote_word(value, _spec(value))


def render_unit(
    *, team_dir: Path, claude_bin: Path, path_env: str,
) -> str:
    """The unit text, with every path absolute so ``cat`` reads cleanly.

    Raises ValueError for a path that cannot be written into a unit
    (control characters, quotes, backslashes).
    """
    slug = unit_slug(team_dir)
    name = unit_name(team_dir)
    exe = _exec_path(str(claude_bin))
    return f"""\
[Unit]
Description=Claude Code Remote Control server for team {_spec(team_dir.name)}
After=network-online.target
Wants=network-online.target
# Never stop retrying: the server exits after ~10 minutes offline by
# design, and a long outage must not leave it dead once the network is back.
StartLimitIntervalSec=0

[Service]
Type=simple
WorkingDirectory={_spec(str(team_dir))}
Environment="PATH={_spec(path_env)}"
Environment={INSIDE_ENV}={name}
# same-dir: phone sessions work in the live team root (never worktree,
# which splits journal/ and memory across copies). No pre-created session,
# so a restart does not add an empty session to the app's list.
ExecStart={exe} remote-control --spawn=same-dir --no-create-session-in-dir --remote-control-session-name-prefix {slug}
Restart=always
# Back off from 10 s to 1 min while it keeps failing (an untrusted folder,
# a logged-out machine). systemd only resets this count on a manual start,
# so the ceiling stays low: a later network drop waits at most a minute.
# systemd < 254 ignores the two Steps keys and retries every 10 s.
RestartSec=10
RestartSteps=3
RestartMaxDelaySec=60
# Logs: journalctl --user -u {name.removesuffix(".service")}
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=default.target
"""


def _unit_lines(unit_path: Path) -> list[str]:
    try:
        return unit_path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):  # ValueError: not text
        return []


def read_working_directory(unit_path: Path) -> Path | None:
    """The unit's ``WorkingDirectory=``, resolved, or None.

    The last assignment wins, as in systemd. Only an absolute path counts
    (a leading ``-`` is systemd's "ignore if missing" mark); anything
    else is None, so ownership checks fail closed. ``%%`` is turned back
    into ``%``, undoing :func:`_spec`, so a team folder with a ``%`` in
    its path still owns its units.
    """
    value = None
    for line in _unit_lines(unit_path):
        m = _WORKDIR_LINE_RE.match(line.strip())
        if m:
            value = m.group(1).strip().strip('"').removeprefix("-")
    value = value.replace("%%", "%") if value else value
    if not value or not os.path.isabs(value):
        return None
    return Path(value).resolve()


def read_unit_path_env(unit_path: Path) -> str | None:
    """The PATH an installed unit carries (``%%`` unescaped), or None."""
    for line in _unit_lines(unit_path):
        m = _PATH_LINE_RE.match(line.strip())
        if m:
            return m.group(1).replace("%%", "%")
    return None


def owned_units(team_dir: Path, unit_dir: Path) -> list[Path]:
    """Every ``claude-rc-*.service`` whose WorkingDirectory is *team_dir*."""
    team = team_dir.resolve()
    return [
        p for p in sorted(unit_dir.glob(f"{UNIT_PREFIX}*.service"))
        if read_working_directory(p) == team
    ]


@dataclass
class Result:
    """What :func:`install` or :func:`remove` did, for the CLI to report."""
    ok: bool
    unit_path: Path | None = None
    changed: bool = False
    messages: list[str] = field(default_factory=list)

    def fail(self, message: str) -> "Result":
        self.ok = False
        self.messages.append(message)
        # Every Result is printed by the command that asked for it (or
        # joined into its reason, as drive_timer.stop_drive does).
        log.warning("remote-control: %s", message, extra=ALSO_PRINTED)
        return self


def _run(runner: Runner, args: list[str], result: Result) -> bool:
    cmd = f"systemctl --user {' '.join(args)}"
    try:
        proc = runner(args)
    except (OSError, subprocess.SubprocessError) as exc:
        result.fail(f"{cmd} could not run: {exc}")
        return False
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        result.fail(f"{cmd} failed (exit {proc.returncode})"
                    f"{': ' + detail if detail else ''}")
        return False
    return True


def _is_team_root(team_dir: Path) -> bool:
    return (team_dir / "configs" / "personas.yaml").is_file()


def _unit_path_env(target: Path, team_dir: Path, claude_bin: Path) -> str:
    """The PATH ``install`` gives the unit: the installed unit's, else this
    shell's. A unit installed before :func:`team_bin_dir` existed gains
    that folder here, and that line is its only change."""
    kept = read_unit_path_env(target) if target.exists() else None
    path_env = kept or service_path(os.environ.get("PATH", ""), claude_bin)
    return path_with_bin_dir(path_env, team_bin_dir(team_dir))


def install(
    team_dir: Path,
    *,
    claude_bin: Path | None = None,
    path_env: str | None = None,
    unit_dir: Path | None = None,
    runner: Runner | None = None,
    force: bool = False,
    linger_dir: Path = Path("/var/lib/systemd/linger"),
    user: str | None = None,
) -> Result:
    """Write, enable and start the team's unit. Idempotent.

    An unchanged unit is left running, so live phone sessions are not
    cut. A changed unit is restarted, which may end them -- unless this
    very command runs inside that unit, where the restart is deferred. A
    reinstall keeps the installed unit's PATH unless *path_env* is given,
    so running it from another shell is not a change; it only appends the
    team's ``tigerharness`` folder when that is missing
    (:func:`path_with_bin_dir`).
    """
    team_dir = team_dir.resolve()
    unit_dir = unit_dir or default_unit_dir()
    result = Result(ok=True)
    if not _is_linux():
        return result.fail(
            f"Remote Control units are systemd user units (Linux); this is "
            f"{sys.platform!r}. Run `claude remote-control --spawn=same-dir` "
            f"in {team_dir} under your own service manager instead."
        )
    if runner is None:
        if not _have_systemctl():
            return result.fail(
                "systemctl not found: this machine has no systemd user "
                "manager to run the server."
            )
        runner = _systemctl
    if not _is_team_root(team_dir):
        return result.fail(
            f"{team_dir} is not a team root (no configs/personas.yaml)."
        )
    claude_bin = claude_bin or find_claude()
    if claude_bin is None:
        return result.fail(
            "claude not found (looked in ~/.local/bin and on PATH). "
            "Install Claude Code, or pass --claude PATH."
        )
    claude_bin = claude_bin.absolute()

    target = unit_dir / unit_name(team_dir)
    result.unit_path = target
    if target.exists() and read_working_directory(target) != team_dir and not force:
        return result.fail(
            f"{target.name} already serves "
            f"{read_working_directory(target) or 'an unreadable folder'}, not "
            f"{team_dir}. Two teams share a folder name; rename one, or "
            f"pass --force to repoint this unit."
        )
    others = [u.name for u in owned_units(team_dir, unit_dir) if u != target]
    if others:
        return result.fail(
            f"{team_dir} is already served by {', '.join(others)}. Two "
            f"servers on one folder would compete; remove that unit first."
        )
    if path_env is None:
        path_env = _unit_path_env(target, team_dir, claude_bin)
    try:
        text = render_unit(team_dir=team_dir, claude_bin=claude_bin,
                           path_env=path_env)
        previous = target.read_text(encoding="utf-8") if target.exists() else None
        result.changed = previous != text
        if result.changed:
            unit_dir.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + ".tmp")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, target)
            result.messages.append(f"wrote {target}")
    except (OSError, ValueError) as exc:
        return result.fail(f"could not write {target}: {exc}")

    name = target.name
    if not (_run(runner, ["daemon-reload"], result)
            and _run(runner, ["enable", name], result)):
        return result
    restart = result.changed and previous is not None
    if restart and os.environ.get(INSIDE_ENV) == name:
        result.messages.append(
            f"{name} updated, restart deferred: this session runs under it, "
            f"and a restart would end it. Run `systemctl --user restart "
            f"{name}` from a terminal, or it applies at the next restart."
        )
    elif _run(runner, ["restart" if restart else "start", name], result):
        result.messages.append(
            f"{name} enabled and {'restarted' if restart else 'running'}"
        )
    else:
        return result
    user = user or os.environ.get("USER") or Path.home().name
    if not (linger_dir / user).exists():
        result.messages.append(
            f"note: linger is off for {user}, so the server runs only while "
            f"you are logged in. `sudo loginctl enable-linger {user}` starts "
            f"it at boot."
        )
    return result


def remove(
    team_dir: Path,
    *,
    unit_dir: Path | None = None,
    runner: Runner | None = None,
) -> Result:
    """Stop, disable and delete every unit this team owns (by content).

    A unit that fails to stop keeps its file: deleting it would leave a
    server running that no later ``remove`` could find.
    """
    team_dir = team_dir.resolve()
    runner = runner or _systemctl
    unit_dir = unit_dir or default_unit_dir()
    result = Result(ok=True)
    units = owned_units(team_dir, unit_dir)
    if not units:
        result.messages.append(f"no Remote Control unit serves {team_dir}")
        return result
    if os.environ.get(INSIDE_ENV) in {u.name for u in units}:
        return result.fail(
            f"this session runs under {os.environ[INSIDE_ENV]}; stopping it "
            f"would end this command halfway. Run remove from a terminal."
        )
    for unit in units:
        if not _run(runner, ["stop", unit.name], result):
            result.messages.append(f"kept {unit}: the server may still run")
            continue
        # A disable failure (never enabled) must not keep the file.
        _run(runner, ["disable", unit.name], result)
        unit.unlink(missing_ok=True)
        result.changed = True
        result.messages.append(f"removed {unit}")
    _run(runner, ["daemon-reload"], result)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tigerharness remote-control",
        description=(
            "Run an always-on Claude Code Remote Control server for a team "
            "as a systemd user unit, so the Operator can open sessions in "
            "the team root from the Claude app (ADR 0014)."
        ),
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, help_text in (
        ("install", "write, enable and start the team's unit (idempotent)"),
        ("show", "print the unit install would write, change nothing"),
        ("remove", "stop, disable and delete the team's unit"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--team-dir", default=".", type=Path,
                       help="the team root (default: current directory)")
        if name != "remove":
            p.add_argument("--claude", default=None, type=Path,
                           help="the claude binary (default: "
                                "~/.local/bin/claude, else PATH)")
        if name == "install":
            p.add_argument("--force", action="store_true",
                           help="repoint a same-named unit that serves "
                                "another folder")
    args = parser.parse_args(argv)
    team_dir = args.team_dir.resolve()

    if args.cmd == "show":
        claude_bin = args.claude or find_claude()
        if claude_bin is None:
            print("error: claude not found; pass --claude PATH",
                  file=sys.stderr)
            return 1
        claude_bin = claude_bin.absolute()
        target = default_unit_dir() / unit_name(team_dir)
        print(render_unit(
            team_dir=team_dir, claude_bin=claude_bin,
            path_env=_unit_path_env(target, team_dir, claude_bin),
        ), end="")
        print(f"# would be saved as {target}", file=sys.stderr)
        return 0

    if args.cmd == "install":
        result = install(team_dir, claude_bin=args.claude, force=args.force)
    else:
        result = remove(team_dir)
    stream = sys.stdout if result.ok else sys.stderr
    for line in result.messages:
        print(line, file=stream)
    if args.cmd == "install" and result.ok:
        print(
            "Open the Claude app -> Code, and pick this machine to start a "
            "session in the team folder. A brand-new folder needs one "
            f"`claude` run in {team_dir} first, to accept the trust prompt.",
        )
    return 0 if result.ok else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
