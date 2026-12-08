"""Tests for ``tigerharness.billing``: would a session here bill the API?"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tigerharness import billing

# Captured at import, before the autouse sandbox replaces it.
_REAL_DEFAULT_HOME = billing._default_home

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


@pytest.mark.parametrize("name", [*billing.API_KEY_ENV_VARS,
                                  *billing.PROVIDER_ENV_VARS])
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
