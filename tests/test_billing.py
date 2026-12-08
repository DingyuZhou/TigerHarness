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


def test_clean_team_and_home(tmp_path: Path) -> None:
    team, home = tmp_path / "team", tmp_path / "home"
    _settings(team, {"permissions": {"allow": []}, "env": {"OTHER": "x"}})
    assert billing.api_billing_sources(team, home) == []


@pytest.mark.parametrize("name", ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"])
def test_environment_names_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                name: str) -> None:
    monkeypatch.setenv(name, SECRET)
    found = billing.api_billing_sources(tmp_path, tmp_path)
    assert found == [f"environment: {name}"]
    assert SECRET not in " ".join(found)


def test_empty_values_do_not_count(tmp_path: Path,
                                   monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    _settings(tmp_path, {"apiKeyHelper": "", "env": {"ANTHROPIC_API_KEY": ""}})
    assert billing.api_billing_sources(tmp_path, tmp_path / "home") == []


def test_every_settings_file_and_key(tmp_path: Path) -> None:
    team, home = tmp_path / "team", tmp_path / "home"
    shared = _settings(team, {"apiKeyHelper": "/bin/print-key"})
    local = _settings(team, {"env": {"ANTHROPIC_API_KEY": SECRET,
                                     "ANTHROPIC_AUTH_TOKEN": SECRET}},
                      "settings.local.json")
    user = _settings(home, {"env": {"ANTHROPIC_AUTH_TOKEN": SECRET}})
    found = billing.api_billing_sources(team, home)
    assert found == [
        f"{shared}: apiKeyHelper",
        f"{local}: env.ANTHROPIC_API_KEY",
        f"{local}: env.ANTHROPIC_AUTH_TOKEN",
        f"{user}: env.ANTHROPIC_AUTH_TOKEN",
    ]
    assert SECRET not in " ".join(found)


@pytest.mark.parametrize("content, why", [
    ("{not json", "not valid JSON"),
    ("[1, 2]", "not a JSON object"),
])
def test_damaged_settings_fail_closed(tmp_path: Path, content: str, why: str) -> None:
    path = _settings(tmp_path, content)
    assert billing.api_billing_sources(tmp_path, tmp_path / "home") == [
        f"{path} ({why}; an API key there cannot be ruled out)",
    ]


def test_unreadable_settings_fail_closed(tmp_path: Path) -> None:
    path = tmp_path / ".claude" / "settings.json"
    path.mkdir(parents=True)  # a folder where the file should be
    found = billing.api_billing_sources(tmp_path, tmp_path / "home")
    assert found == [f"{path} (unreadable: IsADirectoryError; an API key "
                     f"there cannot be ruled out)"]


def test_env_block_that_is_not_a_mapping_is_ignored(tmp_path: Path) -> None:
    _settings(tmp_path, {"env": ["ANTHROPIC_API_KEY"]})
    assert billing.api_billing_sources(tmp_path, tmp_path / "home") == []


def test_defaults_are_cwd_and_the_sandboxed_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sandbox_claude_home: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    _settings(tmp_path, {"apiKeyHelper": "x"})
    home_file = _settings(sandbox_claude_home, {"apiKeyHelper": "y"})
    assert billing.api_billing_sources() == [
        f"{Path.cwd() / '.claude' / 'settings.json'}: apiKeyHelper",
        f"{home_file}: apiKeyHelper",
    ]


def test_real_default_home_is_the_user_home() -> None:
    assert _REAL_DEFAULT_HOME() == Path.home()
