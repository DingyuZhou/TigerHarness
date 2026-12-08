"""Would a Claude Code session started here bill the API? (ADR 0014)

The drive timer runs ``claude -p`` unattended, and that is only worth
doing on the Operator's subscription. :func:`billing_check` answers in two
halves, and a session must pass both:

- **Positive: Claude Code says so.** ``claude auth status`` (run in the
  team folder, with this process's environment) prints JSON. A session on
  the subscription shows ``"loggedIn": true``, ``"authMethod":
  "claude.ai"`` and ``"apiProvider": "firstParty"``; an auth token shows
  ``oauth_token``, Bedrock ``third_party``/``bedrock``, and so on.
  Anything else is a billing source, named by those two values. No
  answer within :data:`AUTH_STATUS_TIMEOUT_S`, no JSON, or no ``claude``
  on ``PATH`` means the check could not be done.
- **Negative: nothing overrides it.** ``auth status`` does not see
  everything ``claude -p`` will use: with ``ANTHROPIC_API_KEY`` set it
  still says ``claude.ai``, yet ``-p`` bills the key. So the places Claude
  Code takes a key or a provider from are read directly: the
  environment; the ``env`` block and ``apiKeyHelper`` of every settings
  file it loads (managed settings under ``/etc/claude-code``, the
  project's ``.claude/settings.json`` and ``settings.local.json`` in each
  folder from the team up to the git root, and the user's); and a Console
  API key it keeps in ``.claude.json``. Any ``CLAUDE_CODE_USE_*`` switch
  that is on counts, so a provider added after this was written is
  caught too, and so does ``ANTHROPIC_PROFILE``.

``auth status`` starts a process, so callers that only report (not
refuse) skip it with ``auth=False``.

Two rules hold everywhere in this module:

- **Names only.** A key's value is never put in a message, a log line or
  an exception. The result says *where* a key is, never what it is.
- **Fail closed.** A file that exists but cannot be read or parsed cannot
  rule out a key, and an ``auth status`` that does not answer cannot
  vouch for the login, so either stops the drive too. They are reported
  apart from the sources found (:attr:`BillingCheck.unchecked`): the
  check could not be done, which is not the same as "would bill the API".
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("tigerharness.billing")

#: API keys: with one of these Claude Code bills the API instead of the
#: subscription. Read from the process environment, and from the ``env``
#: block of each settings file (Claude Code exports that block into the
#: session, where a systemd ``ExecCondition`` never sees it).
API_KEY_ENV_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
#: Selects a named credential profile instead of the claude.ai login.
PROFILE_ENV = "ANTHROPIC_PROFILE"
#: Cloud providers: Claude Code runs on Bedrock, Vertex AI, Microsoft
#: Foundry, Anthropic on AWS, ... when a ``CLAUDE_CODE_USE_<PROVIDER>``
#: switch is on, and bills that account. Matched as a family.
PROVIDER_ENV_PREFIX = "CLAUDE_CODE_USE_"
#: Moves Claude Code's own config (``settings.json`` and ``.claude.json``)
#: out of ``~/.claude`` and ``~``.
CONFIG_DIR_ENV = "CLAUDE_CONFIG_DIR"
#: Values Claude Code reads as "off" for a provider switch.
_OFF = frozenset({"", "0", "false", "no", "off"})

#: Where an administrator's managed settings live (Linux).
MANAGED_DIR = Path("/etc/claude-code")
#: How long ``claude auth status`` may take before the check gives up.
AUTH_STATUS_TIMEOUT_S = 20.0
#: What ``claude auth status`` shows for a session on the subscription.
SUBSCRIPTION_AUTH = {"authMethod": "claude.ai", "apiProvider": "firstParty"}

#: Runs ``argv`` in ``cwd`` with a timeout, like :func:`subprocess.run`.
AuthRunner = Callable[[list[str], Path, float],
                      "subprocess.CompletedProcess[str]"]


@dataclass(frozen=True)
class BillingCheck:
    """What :func:`billing_check` found. False when the session would run
    on the subscription."""

    #: Where a key or a provider switch was found ("environment:
    #: ANTHROPIC_API_KEY", "<file>: apiKeyHelper", "claude auth status:
    #: ...").
    sources: tuple[str, ...] = ()
    #: What could not be checked, with the reason.
    unchecked: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.sources or self.unchecked)

    def items(self) -> list[str]:
        return [*self.sources, *self.unchecked]

    def describe(self) -> str:
        """One or two sentences for a person, values never included."""
        parts = []
        if self.sources:
            parts.append(
                "A session here would bill the API, not the subscription. "
                "Found: " + "; ".join(self.sources) + ".")
        if self.unchecked:
            parts.append(
                "The billing check could not be done: "
                + "; ".join(self.unchecked)
                + ". A key there cannot be ruled out.")
        return " ".join(parts)


def _default_home() -> Path:
    """The home whose ``~/.claude`` and ``~/.claude.json`` are checked. A
    function, so the suite can point it at an empty folder
    (``tests/conftest.py``)."""
    return Path.home()


def _config_dir() -> Path | None:
    value = os.environ.get(CONFIG_DIR_ENV)
    return Path(value).expanduser() if value else None


def project_dirs(team_dir: Path) -> list[Path]:
    """*team_dir* and each folder above it up to the git root, nearest
    first. Claude Code reads project settings there: a team folder inside
    a larger repository (Shohoku sits inside tiger-teams) picks up the
    repository's too. Just *team_dir* when no git root is above it."""
    team_dir = team_dir.resolve()
    chain: list[Path] = []
    for folder in (team_dir, *team_dir.parents):
        chain.append(folder)
        if (folder / ".git").exists():
            return chain
    return [team_dir]


def _managed_dir() -> Path:
    """Where managed settings are read from. A function, so the suite can
    point it at an empty folder (``tests/conftest.py``)."""
    return MANAGED_DIR


def managed_files(managed_dir: Path | None = None) -> tuple[list[Path], list[str]]:
    """The managed settings files, ``managed-settings.json`` and then every
    ``managed-settings.d/*.json`` in name order, and what could not be
    listed: a drop-in folder that exists but cannot be read might hold a
    key, so it is reported, not skipped."""
    root = _managed_dir() if managed_dir is None else managed_dir
    files = [root / "managed-settings.json"]
    drop_in = root / "managed-settings.d"
    try:
        names = sorted(os.listdir(drop_in))
    except (FileNotFoundError, NotADirectoryError):
        return files, []
    except OSError as exc:
        return files, [f"{drop_in} (unreadable: {type(exc).__name__})"]
    return files + [drop_in / n for n in names if n.endswith(".json")], []


def settings_files(team_dir: Path, home: Path,
                   managed_dir: Path | None = None) -> tuple[list[Path], list[str]]:
    """The settings files a session in *team_dir* loads, each once:
    managed settings, each project folder's shared and local settings
    (team up to git root), then the user's
    (``$CLAUDE_CONFIG_DIR/settings.json`` when that is set). Also what
    could not be listed (:func:`managed_files`)."""
    user_dir = _config_dir() or home / ".claude"
    files, unchecked = managed_files(managed_dir)
    for folder in project_dirs(team_dir):
        files += [folder / ".claude" / "settings.json",
                  folder / ".claude" / "settings.local.json"]
    files.append(user_dir / "settings.json")
    return list(dict.fromkeys(files)), unchecked


def claude_json(home: Path) -> Path:
    """Claude Code's own state file, where a Console login keeps its API
    key: ``~/.claude.json``, or ``$CLAUDE_CONFIG_DIR/.claude.json``."""
    return (_config_dir() or home) / ".claude.json"


def _is_on(value: object) -> bool:
    return str(value if value is not None else "").strip().lower() not in _OFF


def env_sources(env: object, where: str) -> list[str]:
    """The billing variables set in *env* (a mapping), as ``<where><NAME>``."""
    if not isinstance(env, Mapping):
        return []
    found = [f"{where}{name}" for name in (*API_KEY_ENV_VARS, PROFILE_ENV)
             if env.get(name)]
    found += [f"{where}{name}" for name in sorted(env)
              if isinstance(name, str) and name.startswith(PROVIDER_ENV_PREFIX)
              and _is_on(env[name])]
    return found


def _read_json(path: Path) -> tuple[object, str | None]:
    """The parsed file, or (None, why it could not be checked). A missing
    file is (None, None): nothing there."""
    try:
        data = json.loads(path.read_bytes().decode("utf-8"))
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        return None, f"{path} (unreadable: {type(exc).__name__})"
    except ValueError:
        return None, f"{path} (not valid JSON)"
    if not isinstance(data, dict):
        return None, f"{path} (not a JSON object)"
    return data, None


def _settings_sources(path: Path) -> tuple[list[str], list[str]]:
    data, why = _read_json(path)
    if not isinstance(data, dict):
        return [], [why] if why else []
    found = [f"{path}: apiKeyHelper"] if data.get("apiKeyHelper") else []
    return found + env_sources(data.get("env"), f"{path}: env."), []


def _claude_json_sources(path: Path) -> tuple[list[str], list[str]]:
    data, why = _read_json(path)
    if not isinstance(data, dict):
        return [], [why] if why else []
    if data.get("primaryApiKey"):
        return [f"{path}: primaryApiKey (a Console API key)"], []
    return [], []


def _claude_path() -> str | None:
    """Where ``claude`` is on ``PATH``. A function, so the suite replaces
    it (``tests/conftest.py``)."""
    return shutil.which("claude")


def _run_auth_status(argv: list[str], cwd: Path,
                     timeout: float) -> "subprocess.CompletedProcess[str]":
    """The real runner: no shell, this process's environment, output
    captured. A function, so the suite replaces it (``tests/conftest.py``);
    tests never run a real ``claude``."""
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True,
                          timeout=timeout, check=False)


def auth_status_sources(
    team_dir: Path, runner: AuthRunner | None = None,
) -> tuple[list[str], list[str]]:
    """The positive half: ``(sources, unchecked)`` from ``claude auth
    status`` run in *team_dir*. Prints only ``loggedIn``, ``authMethod``
    and ``apiProvider``, which name a login and hold no secret."""
    label = "claude auth status"
    claude = _claude_path()
    if claude is None:
        return [], [f"{label} (claude is not on PATH)"]
    run = _run_auth_status if runner is None else runner
    try:
        proc = run([claude, "auth", "status"], team_dir,
                   AUTH_STATUS_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return [], [f"{label} (no answer within "
                    f"{AUTH_STATUS_TIMEOUT_S:g}s)"]
    except OSError as exc:
        return [], [f"{label} (could not run: {type(exc).__name__})"]
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return [], [f"{label} (no JSON answer; exit {proc.returncode})"]
    if not isinstance(data, dict):
        return [], [f"{label} (not a JSON object; exit {proc.returncode})"]
    logged_in = data.get("loggedIn") is True
    if logged_in and all(data.get(k) == v for k, v in SUBSCRIPTION_AUTH.items()):
        return [], []
    shown = ", ".join(f"{k} {data.get(k)!r}" for k in SUBSCRIPTION_AUTH)
    state = "" if logged_in else ", not logged in"
    return [f"{label}: {shown}{state}"], []


def billing_check(
    team_dir: Path | None = None,
    home: Path | None = None,
    *,
    auth: bool = True,
    runner: AuthRunner | None = None,
    managed_dir: Path | None = None,
) -> BillingCheck:
    """Every reason a Claude Code session started in *team_dir* would not
    run on the subscription, and everything that could not be checked.

    *team_dir* defaults to the current directory, which is where a session
    started by this process would look for its project settings (the drive
    unit's ``WorkingDirectory``). An empty variable or setting does not
    count, and neither does a provider switch set to ``0``/``false``:
    Claude Code ignores those too. ``auth=False`` skips ``claude auth
    status`` (for callers that report but never refuse). *runner* and
    *managed_dir* are for tests.
    """
    team_dir = team_dir if team_dir is not None else Path.cwd()
    home = home if home is not None else _default_home()
    sources = env_sources(os.environ, "environment: ")
    files, unchecked = settings_files(team_dir, home, managed_dir)
    found_lists: Iterable[tuple[list[str], list[str]]] = (
        *(_settings_sources(p) for p in files),
        _claude_json_sources(claude_json(home)),
        auth_status_sources(team_dir, runner) if auth else ([], []),
    )
    for found, why in found_lists:
        sources += found
        unchecked += why
    result = BillingCheck(tuple(sources), tuple(unchecked))
    if result:
        log.info("billing: a session in %s would not run on the "
                 "subscription: %s", team_dir, "; ".join(result.items()))
    return result
