"""Tests for ``tigerharness.billing``: would a session here bill the API?"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tigerharness import billing

# Captured at import, before the autouse sandboxes replace them.
_REAL_DEFAULT_HOME = billing._default_home
_REAL_MANAGED_DIR = billing._managed_dir
_REAL_CLAUDE_PATH = billing._claude_path
_REAL_RUN_AUTH_STATUS = billing._run_auth_status

SECRET = "sk-ant-not-a-real-key-0123456789"


def _settings(folder: Path, data: object, name: str = "settings.json") -> Path:
    path = folder / ".claude" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data) if not isinstance(data, str) else data)
    return path


def _check(team: Path, home: Path) -> billing.BillingCheck:
    return billing.billing_check(team, home)


def test_clean_team_and_home(tmp_path: Path) -> None:
    team, home = tmp_path / "team", tmp_path / "home"
    _settings(team, {"permissions": {"allow": []}, "env": {"OTHER": "x"}})
    (home).mkdir()
    (home / ".claude.json").write_text(json.dumps({"oauthAccount": {"x": 1}}))
    found = _check(team, home)
    assert not found and found.items() == [] and found.describe() == ""


@pytest.mark.parametrize("name", [
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE",
    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_ANTHROPIC_AWS",
    "CLAUDE_CODE_USE_SOMETHING_NEW",
])
def test_environment_names_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                name: str) -> None:
    monkeypatch.setenv(name, SECRET)
    found = _check(tmp_path, tmp_path)
    assert found.sources == (f"environment: {name}",) and not found.unchecked
    assert SECRET not in found.describe()
    assert found.describe().startswith("A session here would bill the API")


@pytest.mark.parametrize("value", ["", "0", "false", "No", " OFF "])
def test_values_claude_code_ignores_do_not_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", value)
    _settings(tmp_path, {"apiKeyHelper": "", "env": {
        "ANTHROPIC_API_KEY": "", "CLAUDE_CODE_USE_VERTEX": value,
        "CLAUDE_CODE_USE_FOUNDRY": None}})
    assert not _check(tmp_path, tmp_path / "home")


def test_every_settings_file_and_key(tmp_path: Path) -> None:
    team, home = tmp_path / "team", tmp_path / "home"
    shared = _settings(team, {"apiKeyHelper": "/bin/print-key"})
    local = _settings(team, {"env": {"ANTHROPIC_API_KEY": SECRET,
                                     "ANTHROPIC_AUTH_TOKEN": SECRET,
                                     "CLAUDE_CODE_USE_VERTEX": 1}},
                      "settings.local.json")
    user = _settings(home, {"env": {"ANTHROPIC_AUTH_TOKEN": SECRET,
                                    "CLAUDE_CODE_USE_FOUNDRY": "true"}})
    found = _check(team, home)
    assert found.sources == (
        f"{shared}: apiKeyHelper",
        f"{local}: env.ANTHROPIC_API_KEY",
        f"{local}: env.ANTHROPIC_AUTH_TOKEN",
        f"{local}: env.CLAUDE_CODE_USE_VERTEX",
        f"{user}: env.ANTHROPIC_AUTH_TOKEN",
        f"{user}: env.CLAUDE_CODE_USE_FOUNDRY",
    )
    assert SECRET not in found.describe()


def test_a_console_key_in_claude_json_names_only(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / ".claude.json").write_text(json.dumps({"primaryApiKey": SECRET}))
    found = _check(tmp_path / "team", home)
    assert found.sources == (
        f"{home / '.claude.json'}: primaryApiKey (a Console API key)",)
    assert SECRET not in found.describe()


def test_claude_config_dir_moves_user_settings_and_claude_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    home, config = tmp_path / "home", tmp_path / "config"
    _settings(home, {"apiKeyHelper": "ignored: not the config dir"})
    (home / ".claude.json").write_text(json.dumps({"primaryApiKey": "x"}))
    config.mkdir()
    (config / "settings.json").write_text(json.dumps({"apiKeyHelper": "y"}))
    (config / ".claude.json").write_text(json.dumps({"primaryApiKey": "z"}))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    assert _check(tmp_path / "team", home).sources == (
        f"{config / 'settings.json'}: apiKeyHelper",
        f"{config / '.claude.json'}: primaryApiKey (a Console API key)",
    )


@pytest.mark.parametrize("content, why", [
    ("{not json", "not valid JSON"),
    ("[1, 2]", "not a JSON object"),
    (b"\xff\xfe{}", "not valid JSON"),
])
def test_damaged_files_are_unchecked_not_sources(
    tmp_path: Path, content: str | bytes, why: str,
) -> None:
    path = tmp_path / ".claude" / "settings.json"
    path.parent.mkdir()
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content)
    home = tmp_path / "home"
    home.mkdir()
    (home / ".claude.json").write_text("{half")
    found = _check(tmp_path, home)
    assert found and found.sources == ()
    assert found.unchecked == (f"{path} ({why})",
                               f"{home / '.claude.json'} (not valid JSON)")
    text = found.describe()
    assert text.startswith("The billing check could not be done: ")
    assert "would bill the API" not in text


def test_unreadable_settings_are_unchecked(tmp_path: Path) -> None:
    path = tmp_path / ".claude" / "settings.json"
    path.mkdir(parents=True)  # a folder where the file should be
    found = _check(tmp_path, tmp_path / "home")
    assert found.unchecked == (f"{path} (unreadable: IsADirectoryError)",)


def test_describe_both(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
    _settings(tmp_path, "{bad")
    text = _check(tmp_path, tmp_path / "home").describe()
    assert text.startswith("A session here would bill the API, not the "
                           "subscription. Found: environment: ANTHROPIC_API_KEY. ")
    assert "The billing check could not be done: " in text


def test_env_block_that_is_not_a_mapping_is_ignored(tmp_path: Path) -> None:
    _settings(tmp_path, {"env": ["ANTHROPIC_API_KEY"]})
    assert not _check(tmp_path, tmp_path / "home")


def test_defaults_are_cwd_and_the_sandboxed_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sandbox_claude_home: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    _settings(tmp_path, {"apiKeyHelper": "x"})
    home_file = _settings(sandbox_claude_home, {"apiKeyHelper": "y"})
    assert billing.billing_check().sources == (
        f"{Path.cwd() / '.claude' / 'settings.json'}: apiKeyHelper",
        f"{home_file}: apiKeyHelper",
    )


def test_real_default_home_is_the_user_home() -> None:
    assert _REAL_DEFAULT_HOME() == Path.home()


def test_provider_family_in_a_settings_env_block(tmp_path: Path) -> None:
    path = _settings(tmp_path, {"env": {"CLAUDE_CODE_USE_ANTHROPIC_AWS": "1",
                                        "CLAUDE_CODE_USE_X": "0",
                                        "ANTHROPIC_PROFILE": "work",
                                        "CLAUDE_CODE_USEFUL": "1"}})
    assert _check(tmp_path, tmp_path / "home").sources == (
        f"{path}: env.ANTHROPIC_PROFILE",
        f"{path}: env.CLAUDE_CODE_USE_ANTHROPIC_AWS",
    )


@pytest.mark.parametrize("name", sorted(billing.NON_PROVIDER_SWITCHES))
def test_feature_switches_are_not_providers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str,
) -> None:
    """The four CLAUDE_CODE_USE_* switches Claude Code 2.1.300 has that
    choose no provider never refuse a drive, in the environment or a
    settings file; a provider switch next to them still does."""
    monkeypatch.setenv(name, "1")
    _settings(tmp_path, {"env": {name: "1"}})
    assert not _check(tmp_path, tmp_path / "home")
    path = _settings(tmp_path, {"env": {name: "1",
                                        "CLAUDE_CODE_USE_NEXT_CLOUD": "1"}})
    assert _check(tmp_path, tmp_path / "home").sources == (
        f"{path}: env.CLAUDE_CODE_USE_NEXT_CLOUD",)


def test_non_provider_switches_are_exactly_the_four() -> None:
    assert billing.NON_PROVIDER_SWITCHES == {
        "CLAUDE_CODE_USE_NATIVE_FILE_SEARCH", "CLAUDE_CODE_USE_POWERSHELL_TOOL",
        "CLAUDE_CODE_USE_COWORK_PLUGINS", "CLAUDE_CODE_USE_CCR_V2"}


# --- project settings from the team folder up to the git root -------------

def test_project_settings_up_to_the_git_root(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    team = repo / "teams" / "Shohoku"
    team.mkdir(parents=True)
    (repo / ".git").mkdir()
    above = _settings(tmp_path, {"apiKeyHelper": "above the repo"})
    root = _settings(repo, {"apiKeyHelper": "repo"}, "settings.local.json")
    middle = _settings(repo / "teams", {"env": {"ANTHROPIC_API_KEY": SECRET}})
    found = _check(team, tmp_path / "home")
    assert found.sources == (f"{middle}: env.ANTHROPIC_API_KEY",
                             f"{root}: apiKeyHelper")
    assert str(above) not in found.describe()
    assert billing.project_dirs(team) == [team, repo / "teams", repo]


def test_a_team_that_is_the_git_root(tmp_path: Path) -> None:
    (tmp_path / ".git").write_text("gitdir: elsewhere")  # a worktree's .git
    assert billing.project_dirs(tmp_path) == [tmp_path.resolve()]


def test_no_git_root_means_just_the_team(tmp_path: Path) -> None:
    team = tmp_path / "a" / "b"
    team.mkdir(parents=True)
    if any((p / ".git").exists() for p in team.parents):
        pytest.skip("the temp folder sits inside a git repository")
    assert billing.project_dirs(team) == [team.resolve()]


# --- managed settings -----------------------------------------------------

def test_managed_settings_and_drop_ins(tmp_path: Path) -> None:
    managed = tmp_path / "managed"
    drop = managed / "managed-settings.d"
    drop.mkdir(parents=True)
    (managed / "managed-settings.json").write_text(
        json.dumps({"env": {"CLAUDE_CODE_USE_BEDROCK": "1"}}))
    (drop / "20-b.json").write_text(json.dumps({"apiKeyHelper": "x"}))
    (drop / "10-a.json").write_text(json.dumps({"env": {"ANTHROPIC_PROFILE": "p"}}))
    (drop / "README").write_text("not a settings file")
    found = billing.billing_check(tmp_path / "team", tmp_path / "home",
                                  managed_dir=managed)
    assert found.sources == (
        f"{managed / 'managed-settings.json'}: env.CLAUDE_CODE_USE_BEDROCK",
        f"{drop / '10-a.json'}: env.ANTHROPIC_PROFILE",
        f"{drop / '20-b.json'}: apiKeyHelper",
    )


def test_managed_dir_default_is_the_sandbox(sandbox_auth_status, tmp_path: Path) -> None:
    managed = billing._managed_dir()
    (managed / "managed-settings.json").write_text(json.dumps({"apiKeyHelper": "x"}))
    assert billing.billing_check(tmp_path, tmp_path / "home").sources == (
        f"{managed / 'managed-settings.json'}: apiKeyHelper",)


def test_a_drop_in_that_is_a_file_is_nothing(tmp_path: Path) -> None:
    (tmp_path / "managed-settings.d").write_text("")
    assert billing.managed_files(tmp_path) == (
        [tmp_path / "managed-settings.json"], [])


def test_an_unreadable_drop_in_folder_is_unchecked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "managed-settings.d").mkdir()

    def _refuse(path):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(billing.os, "listdir", _refuse)
    found = billing.billing_check(tmp_path / "team", tmp_path / "home",
                                  managed_dir=tmp_path)
    assert found.unchecked == (
        f"{tmp_path / 'managed-settings.d'} (unreadable: PermissionError)",)


def test_real_managed_dir_is_etc_claude_code() -> None:
    assert _REAL_MANAGED_DIR() == Path("/etc/claude-code")


# --- claude auth status ---------------------------------------------------

def _answer(stdout: str, code: int = 0):
    def run(argv, cwd, timeout):
        return subprocess.CompletedProcess(argv, code, stdout, "")
    return run


def test_auth_status_runs_in_the_team_folder(
    tmp_path: Path, sandbox_auth_status: list[list[str]],
) -> None:
    seen = []

    def run(argv, cwd, timeout):
        seen.append((argv, cwd, timeout))
        return subprocess.CompletedProcess(argv, 0, json.dumps(
            {"loggedIn": True, "authMethod": "claude.ai",
             "apiProvider": "firstParty", "email": "x@example.com"}), "")

    assert not billing.billing_check(tmp_path, tmp_path / "home", runner=run)
    assert seen == [(["/sandbox/bin/claude", "auth", "status", "--json"],
                     tmp_path, billing.AUTH_STATUS_TIMEOUT_S)]
    assert sandbox_auth_status == []  # the injected runner, not the default


def test_the_sandboxed_default_runner_says_subscription(
    tmp_path: Path, sandbox_auth_status: list[list[str]],
) -> None:
    assert not billing.billing_check(tmp_path, tmp_path / "home")
    assert sandbox_auth_status == [
        ["/sandbox/bin/claude", "auth", "status", "--json"]]


def test_auth_false_skips_auth_status(
    tmp_path: Path, sandbox_auth_status: list[list[str]],
) -> None:
    assert not billing.billing_check(tmp_path, tmp_path / "home", auth=False)
    assert sandbox_auth_status == []


NOT_SUB = "not the claude.ai subscription login"
TOKEN_HINT = ("; a token counts only from CLAUDE_CODE_OAUTH_TOKEN (claude "
              "setup-token), with ANTHROPIC_AUTH_TOKEN set nowhere")
TOKEN_ANSWER = {"loggedIn": True, "authMethod": "oauth_token",
                "apiProvider": "firstParty"}


@pytest.mark.parametrize("answer, login", [
    (TOKEN_ANSWER,
     "claude auth status: authMethod 'oauth_token', apiProvider 'firstParty' "
     f"({NOT_SUB}{TOKEN_HINT})"),
    ({"loggedIn": True, "authMethod": "third_party", "apiProvider": "bedrock"},
     "claude auth status: authMethod 'third_party', apiProvider 'bedrock' "
     f"({NOT_SUB})"),
    ({"loggedIn": True, "authMethod": "third_party", "apiProvider": "anthropicAws"},
     "claude auth status: authMethod 'third_party', apiProvider "
     f"'anthropicAws' ({NOT_SUB})"),
    ({"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "vertex"},
     f"claude auth status: authMethod 'claude.ai', apiProvider 'vertex' "
     f"({NOT_SUB})"),
    ({"loggedIn": True},
     f"claude auth status: authMethod None, apiProvider None ({NOT_SUB})"),
])
def test_auth_status_other_than_the_subscription(
    tmp_path: Path, answer: dict, login: str,
) -> None:
    """Another login is named as not the subscription login, never as an
    API key: Claude Code reported a login, not where it bills."""
    found = billing.billing_check(tmp_path, tmp_path / "home",
                                  runner=_answer(json.dumps(answer)))
    assert found.login == (login,) and not found.sources
    assert not found.unchecked and found.items() == [login]
    text = found.describe()
    assert text == f"A session here would not run on the subscription: {login}."
    assert "API" not in text.replace("apiProvider", "")


@pytest.mark.parametrize("answer", [
    {"loggedIn": False, "authMethod": "claude.ai", "apiProvider": "firstParty"},
    {"loggedIn": "yes", "authMethod": "claude.ai", "apiProvider": "firstParty"},
    {"loggedIn": False},
])
def test_logged_out_is_unchecked_not_a_billing_source(
    tmp_path: Path, answer: dict,
) -> None:
    found = billing.billing_check(tmp_path, tmp_path / "home",
                                  runner=_answer(json.dumps(answer), 1))
    assert found.unchecked == ("claude auth status (not logged in; exit 1): "
                              "sign in with `claude auth login`",)
    assert found.sources == () and found.login == ()
    assert found.describe().startswith("The billing check could not be done")
    assert "would bill the API" not in found.describe()


def test_setup_token_in_the_environment_is_the_subscription(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """claude setup-token needs a subscription; auth status shows its
    CLAUDE_CODE_OAUTH_TOKEN as oauth_token."""
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", SECRET)
    found = billing.billing_check(tmp_path, tmp_path / "home",
                                  runner=_answer(json.dumps(TOKEN_ANSWER)))
    assert not found and found.items() == []


def test_setup_token_in_a_settings_env_block_is_the_subscription(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    _settings(home, {"env": {"CLAUDE_CODE_OAUTH_TOKEN": SECRET}})
    found = billing.billing_check(tmp_path, home,
                                  runner=_answer(json.dumps(TOKEN_ANSWER)))
    assert not found


@pytest.mark.parametrize("where", ["environment", "settings"])
def test_an_auth_token_beside_the_setup_token_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str,
) -> None:
    """auth status shows ANTHROPIC_AUTH_TOKEN as oauth_token too, so with
    it set anywhere the check looks the oauth_token login is not taken
    for the subscription, and the variable is a source of its own."""
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", SECRET)
    if where == "environment":
        monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", SECRET)
        source = "environment: ANTHROPIC_AUTH_TOKEN"
    else:
        path = _settings(tmp_path, {"env": {"ANTHROPIC_AUTH_TOKEN": SECRET}})
        source = f"{path}: env.ANTHROPIC_AUTH_TOKEN"
    found = billing.billing_check(tmp_path, tmp_path / "home",
                                  runner=_answer(json.dumps(TOKEN_ANSWER)))
    assert found.sources == (source,)
    assert found.login == (
        "claude auth status: authMethod 'oauth_token', apiProvider "
        f"'firstParty' ({NOT_SUB}{TOKEN_HINT})",)
    text = found.describe()
    assert text.startswith("A session here would bill the API, not the "
                           f"subscription. Found: {source}. A session here "
                           "would not run on the subscription: ")
    assert SECRET not in text


def test_an_auth_token_alone_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", SECRET)
    found = billing.billing_check(tmp_path, tmp_path / "home",
                                  runner=_answer(json.dumps(TOKEN_ANSWER)))
    assert found.sources == ("environment: ANTHROPIC_AUTH_TOKEN",)
    assert len(found.login) == 1 and TOKEN_HINT in found.login[0]


def test_an_empty_setup_token_does_not_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "")
    _settings(tmp_path, {"env": {"CLAUDE_CODE_OAUTH_TOKEN": ""}})
    found = billing.billing_check(tmp_path, tmp_path / "home",
                                  runner=_answer(json.dumps(TOKEN_ANSWER)))
    assert found.login and not found.sources


def test_the_setup_token_does_not_accept_another_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", SECRET)
    answer = {"loggedIn": True, "authMethod": "oauth_token",
              "apiProvider": "bedrock"}
    found = billing.billing_check(tmp_path, tmp_path / "home",
                                  runner=_answer(json.dumps(answer)))
    assert found.login == (
        "claude auth status: authMethod 'oauth_token', apiProvider "
        f"'bedrock' ({NOT_SUB}{TOKEN_HINT})",)


@pytest.mark.parametrize("stdout, code, why", [
    ("Not logged in", 1, "no JSON answer; exit 1"),
    ("", 0, "no JSON answer; exit 0"),
    ("[true]", 0, "not a JSON object; exit 0"),
])
def test_auth_status_without_a_json_object_is_unchecked(
    tmp_path: Path, stdout: str, code: int, why: str,
) -> None:
    found = billing.billing_check(tmp_path, tmp_path / "home",
                                  runner=_answer(stdout, code))
    assert found.unchecked == (f"claude auth status ({why})",)
    assert found.sources == ()


def test_auth_status_timeout_and_oserror_are_unchecked(tmp_path: Path) -> None:
    def slow(argv, cwd, timeout):
        raise subprocess.TimeoutExpired(argv, timeout)

    def broken(argv, cwd, timeout):
        raise PermissionError(13, "denied")

    assert billing.billing_check(tmp_path, tmp_path / "home",
                                 runner=slow).unchecked == (
        "claude auth status (no answer within 20s)",)
    assert billing.billing_check(tmp_path, tmp_path / "home",
                                 runner=broken).unchecked == (
        "claude auth status (could not run: PermissionError)",)


def test_no_claude_on_path_is_unchecked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(billing, "_claude_path", lambda: None)
    assert billing.billing_check(tmp_path, tmp_path / "home").unchecked == (
        "claude auth status (claude is not on PATH)",)


def test_real_claude_path_uses_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    assert _REAL_CLAUDE_PATH() is None
    fake = tmp_path / "claude"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    assert _REAL_CLAUDE_PATH() == str(fake)


def test_real_runner_captures_output_in_cwd(tmp_path: Path) -> None:
    # A stand-in program, never a real claude.
    proc = _REAL_RUN_AUTH_STATUS(
        [sys.executable, "-c", "import os; print(os.getcwd())"], tmp_path, 30.0)
    assert proc.returncode == 0 and proc.stdout.strip() == str(tmp_path)


def test_real_runner_gives_no_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unattended check never hands claude the caller's terminal or
    pipe to wait on."""
    seen: dict = {}

    def run(argv, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, "{}", "")

    monkeypatch.setattr(billing.subprocess, "run", run)
    _REAL_RUN_AUTH_STATUS(["claude", "auth", "status", "--json"], tmp_path, 9.0)
    assert seen["stdin"] is subprocess.DEVNULL
    assert seen["cwd"] == tmp_path and seen["timeout"] == 9.0


def test_real_runner_times_out(tmp_path: Path) -> None:
    with pytest.raises(subprocess.TimeoutExpired):
        _REAL_RUN_AUTH_STATUS(
            [sys.executable, "-c", "import time; time.sleep(5)"], tmp_path, 0.2)


def test_auth_status_values_never_leak_secrets(tmp_path: Path) -> None:
    answer = {"loggedIn": True, "authMethod": "oauth_token",
              "apiProvider": "firstParty", "token": SECRET, "email": "e@x"}
    text = billing.billing_check(tmp_path, tmp_path / "home",
                                 runner=_answer(json.dumps(answer))).describe()
    assert SECRET not in text and "e@x" not in text
