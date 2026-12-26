"""Tests for ``tigerharness.vendors`` -- the per-persona vendor resolver."""

from __future__ import annotations

import dataclasses
import builtins
import logging
from pathlib import Path

import pytest

from tigerharness import vendors
from tigerharness.vendors import (
    CLAUDE_BACKEND,
    CODEX_BACKEND,
    DEFAULT_VENDOR,
    ModelPolicy,
    backend_for_vendor,
    is_vendor_name,
    normalize_vendor,
    read_personas_yaml,
    resolve_model_policy,
    roster_model_settings,
    team_default_policy,
    vendor_for_backend,
)


def _write(team: Path, body: str) -> Path:
    cfg = team / "configs"
    cfg.mkdir(parents=True, exist_ok=True)
    path = cfg / "personas.yaml"
    path.write_text(body, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------

class TestNames:
    @pytest.mark.parametrize("raw,expected", [
        ("claude", "claude"),
        ("Claude", "claude"),
        (" anthropic ", "claude"),
        ("claude_p", "claude"),
        ("chatgpt", "chatgpt"),
        ("OpenAI", "chatgpt"),
        ("codex", "chatgpt"),
        ("codex_exec", "chatgpt"),
        ("codex-exec", "chatgpt"),
    ])
    def test_normalize_vendor_aliases(self, raw: str, expected: str) -> None:
        assert normalize_vendor(raw) == expected

    @pytest.mark.parametrize("raw", [None, "", "  ", "default", "DEFAULT", "inherit", "team"])
    def test_normalize_vendor_inherit_values(self, raw: object) -> None:
        assert normalize_vendor(raw) is None

    def test_normalize_vendor_unknown_raises_with_known_list(self) -> None:
        with pytest.raises(ValueError, match="unknown model vendor 'chatgtp'"):
            normalize_vendor("chatgtp", where="personas.yaml: x")

    def test_normalize_vendor_non_string_raises(self) -> None:
        with pytest.raises(ValueError, match="expected a vendor name string"):
            normalize_vendor(3)

    def test_backend_lookups(self) -> None:
        assert backend_for_vendor("claude") == CLAUDE_BACKEND == "claude_p"
        assert backend_for_vendor("chatgpt") == CODEX_BACKEND == "codex_exec"
        assert backend_for_vendor("default") == CLAUDE_BACKEND
        assert vendor_for_backend("codex_exec") == "chatgpt"
        assert vendor_for_backend("claude_p") == "claude"
        assert vendor_for_backend("mine") is None

    def test_is_vendor_name(self) -> None:
        assert is_vendor_name("ChatGPT")
        assert is_vendor_name("codex_exec")
        assert not is_vendor_name("mine")
        assert not is_vendor_name(None)

    def test_policy_cli(self) -> None:
        assert ModelPolicy(vendor="chatgpt", backend=CODEX_BACKEND).cli == "codex"
        assert ModelPolicy("claude", CLAUDE_BACKEND).cli == "claude"


# ---------------------------------------------------------------------------
# Reading personas.yaml
# ---------------------------------------------------------------------------

class TestReadPersonasYaml:
    def test_no_team_root(self) -> None:
        assert read_personas_yaml(None) is None

    def test_missing_file(self, tmp_path: Path) -> None:
        assert read_personas_yaml(tmp_path) is None

    def test_empty_file(self, tmp_path: Path) -> None:
        _write(tmp_path, "")
        assert read_personas_yaml(tmp_path) is None

    def test_non_mapping_logs_and_returns_none(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        _write(tmp_path, "- just\n- a list\n")
        with caplog.at_level(logging.WARNING, logger="tigerharness.vendors"):
            assert read_personas_yaml(tmp_path) is None
        assert "not a mapping" in caplog.text

    def test_mapping(self, tmp_path: Path) -> None:
        _write(tmp_path, "default_vendor: chatgpt\npersonas: []\n")
        assert read_personas_yaml(tmp_path) == {
            "default_vendor": "chatgpt", "personas": [],
        }

    def test_malformed_yaml_raises_value_error_with_path(self, tmp_path: Path) -> None:
        _write(tmp_path, "personas: [unclosed\n")
        with pytest.raises(ValueError, match="personas.yaml: not valid YAML"):
            read_personas_yaml(tmp_path)

    def test_missing_pyyaml_warns_and_returns_none(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        _write(tmp_path, "default_vendor: chatgpt\n")
        real_import = builtins.__import__

        def fake_import(name, *args, **kwargs):  # type: ignore[no-untyped-def]
            if name == "yaml":
                raise ImportError("no yaml here")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", fake_import)
        with caplog.at_level(logging.WARNING, logger="tigerharness.vendors"):
            assert read_personas_yaml(tmp_path) is None
        assert "pyyaml is not installed" in caplog.text


# ---------------------------------------------------------------------------
# Resolution rules
# ---------------------------------------------------------------------------

_ROSTER = """\
default_vendor: {vendor}
default_model: {model}
personas:
  - name: Ayako
    aliases: [Ayako-san, 彩子]
  - name: Rukawa
    vendor: chatgpt
  - name: Mitsui
    vendor: chatgpt
    model: gpt-6-astra
  - name: Kogure
    model: claude-haiku-4-5
  - name: Sakuragi
    vendor: default
    model: default
  - name: Haruko
    vendor: claude
  - not-a-mapping
"""


class TestTeamDefault:
    def test_builtin_when_no_file(self, tmp_path: Path) -> None:
        p = team_default_policy(tmp_path)
        assert p == ModelPolicy(DEFAULT_VENDOR, CLAUDE_BACKEND, "builtin")

    def test_builtin_when_no_root(self) -> None:
        assert team_default_policy(None).source == "builtin"

    def test_team_vendor(self, tmp_path: Path) -> None:
        _write(tmp_path, "default_vendor: chatgpt\ndefault_model: gpt-6-astra\n")
        p = team_default_policy(tmp_path)
        assert p == ModelPolicy("chatgpt", CODEX_BACKEND, "team")

    def test_a_model_alone_is_not_read(self, tmp_path: Path) -> None:
        """0.7 reads no model from the roster, of any type."""
        _write(tmp_path, "default_model: [not, a, string]\n")
        p = team_default_policy(tmp_path)
        assert p == ModelPolicy("claude", CLAUDE_BACKEND, "builtin")

    def test_blank_values_mean_unset(self, tmp_path: Path) -> None:
        _write(tmp_path, 'default_vendor: ""\ndefault_model: ""\n')
        assert team_default_policy(tmp_path).source == "builtin"

    def test_unknown_team_vendor_raises_with_path(self, tmp_path: Path) -> None:
        _write(tmp_path, "default_vendor: gemini\n")
        with pytest.raises(ValueError, match="personas.yaml: default_vendor"):
            team_default_policy(tmp_path)

    def test_data_param_skips_reading(self, tmp_path: Path) -> None:
        # No file on disk, but data supplied: the data wins.
        p = team_default_policy(tmp_path, data={"default_vendor": "chatgpt"})
        assert p.vendor == "chatgpt"
        p2 = team_default_policy(None, data={"default_model": "x"})
        assert p2.source == "builtin"


class TestResolveModelPolicy:
    @pytest.fixture
    def team(self, tmp_path: Path) -> Path:
        _write(tmp_path, _ROSTER.format(vendor="claude", model="claude-opus-5"))
        return tmp_path

    def test_inherits_team_vendor(self, team: Path) -> None:
        p = resolve_model_policy(team, "Ayako")
        assert p == ModelPolicy("claude", CLAUDE_BACKEND, "team")

    def test_vendor_switch(self, team: Path) -> None:
        p = resolve_model_policy(team, "Rukawa")
        assert p == ModelPolicy("chatgpt", CODEX_BACKEND, "persona")
        assert resolve_model_policy(team, "Mitsui") == p

    def test_a_model_pin_changes_nothing(self, team: Path) -> None:
        """A 0.6.x per-persona `model:` is not read: the vendor and its
        source are the team's."""
        p = resolve_model_policy(team, "Kogure")
        assert p == ModelPolicy("claude", CLAUDE_BACKEND, "team")

    def test_literal_default_inherits(self, team: Path) -> None:
        p = resolve_model_policy(team, "Sakuragi")
        assert p == ModelPolicy("claude", CLAUDE_BACKEND, "team")

    def test_same_vendor_as_team_is_the_personas_own(self, team: Path) -> None:
        p = resolve_model_policy(team, "Haruko")
        assert p == ModelPolicy("claude", CLAUDE_BACKEND, "persona")

    def test_unknown_persona_gets_team_default(self, team: Path) -> None:
        assert resolve_model_policy(team, "Nobody").source == "team"

    def test_none_persona_gets_team_default(self, team: Path) -> None:
        assert resolve_model_policy(team, None).source == "team"

    def test_no_file_gets_builtin(self, tmp_path: Path) -> None:
        assert resolve_model_policy(tmp_path, "Ayako").source == "builtin"

    def test_case_insensitive_and_alias_lookup(self, team: Path) -> None:
        assert resolve_model_policy(team, "mitsui").vendor == "chatgpt"
        assert resolve_model_policy(team, "彩子").source == "team"
        assert resolve_model_policy(team, "ayako-san").vendor == "claude"

    def test_personas_not_a_list(self, tmp_path: Path) -> None:
        _write(tmp_path, "default_vendor: chatgpt\npersonas: {}\n")
        assert resolve_model_policy(tmp_path, "Ayako").vendor == "chatgpt"

    def test_alias_entries_that_are_not_lists_are_ignored(self, tmp_path: Path) -> None:
        _write(tmp_path, "personas:\n  - name: A\n    aliases: nope\n  - name: B\n    aliases: [3, b2]\n")
        assert resolve_model_policy(tmp_path, "b2").source == "builtin"
        assert resolve_model_policy(tmp_path, "zzz").source == "builtin"

    def test_unknown_persona_vendor_raises_naming_the_persona(self, tmp_path: Path) -> None:
        _write(tmp_path, "personas:\n  - name: Rukawa\n    vendor: chatgtp\n")
        with pytest.raises(ValueError, match="persona 'Rukawa' vendor"):
            resolve_model_policy(tmp_path, "Rukawa")

    def test_team_chatgpt_persona_claude(self, tmp_path: Path) -> None:
        _write(tmp_path, _ROSTER.format(vendor="chatgpt", model="gpt-6-astra"))
        p = resolve_model_policy(tmp_path, "Haruko")
        assert p == ModelPolicy("claude", CLAUDE_BACKEND, "persona")
        assert resolve_model_policy(tmp_path, "Kogure").vendor == "chatgpt"

    def test_data_param_is_used_verbatim(self) -> None:
        data = {
            "default_vendor": "chatgpt",
            "personas": [{"name": "X", "model": "m1"}],
        }
        p = resolve_model_policy(None, "X", data=data)
        assert p == ModelPolicy("chatgpt", CODEX_BACKEND, "team")

    def test_module_constants_agree(self) -> None:
        for name, backend, cli in (("claude", "claude_p", "claude"),
                                   ("chatgpt", "codex_exec", "codex")):
            assert vendors.VENDOR_BACKENDS[name] == backend
            assert vendors.VENDOR_CLIS[name] == cli


# ---------------------------------------------------------------------------
# The roster's unread model lines (0.7)
# ---------------------------------------------------------------------------

class TestRosterModelSettings:
    def test_the_team_default_and_persona_pins(self) -> None:
        import yaml
        data = yaml.safe_load(_ROSTER.format(vendor="claude", model="claude-opus-5"))
        assert roster_model_settings(data) == (True, ["Mitsui", "Kogure"])

    @pytest.mark.parametrize("value", ['""', "default", "Default", "inherit", "team", "", "null"])
    def test_an_unset_spelling_sets_nothing(self, value: str) -> None:
        import yaml
        data = yaml.safe_load(
            f"default_model: {value}\npersonas:\n  - name: A\n    model: {value}\n")
        assert roster_model_settings(data) == (False, [])

    def test_shohokus_roster_sets_nothing(self) -> None:
        """A blank default_model and only the commented hints (what a
        0.6.x init wrote and Shohoku still has) draw no note."""
        import yaml
        data = yaml.safe_load(
            'default_vendor: claude\ndefault_model: ""\npersonas:\n'
            '  - name: Ayako\n    description: "x"\n'
            '    # vendor: default\n    # model: default    # a model id\n')
        assert roster_model_settings(data) == (False, [])

    def test_any_other_value_counts(self) -> None:
        data = {"default_model": 5, "personas": [
            {"name": " Rukawa ", "model": ["a"]},
            {"name": "", "model": "m"},
            {"model": "m"},
            "not-a-mapping",
        ]}
        assert roster_model_settings(data) == (True, ["Rukawa"])

    def test_no_roster(self) -> None:
        assert roster_model_settings(None) == (False, [])
        assert roster_model_settings({}) == (False, [])
        assert roster_model_settings({"personas": {}}) == (False, [])


# ------------------------------------------- whose tool runs a team's drives


def _on(root, text):
    (root / "configs").mkdir()
    (root / "configs" / "personas.yaml").write_text(text)
    return root


def test_a_vendor_that_lacks_an_answer_runs_no_team(tmp_path, monkeypatch):
    whole = vendors.adapter("chatgpt")
    monkeypatch.setattr("tigerharness.vendors.codex.ADAPTER",
                        dataclasses.replace(whole, setup=None))
    assert vendors.of_drives(
        _on(tmp_path, "default_vendor: chatgpt\n")).name == "claude"


@pytest.mark.parametrize("text, name", [
    ("default_vendor: made-up\n", "made-up"),
    ("default_vendor: claude\n", "claude"), ("personas: []\n", "claude"),
    ("default_vendor: chatgpt\n", "chatgpt"),
])
def test_the_vendor_that_runs_a_team(tmp_path, made_up_vendor, text, name):
    made_up_vendor()
    assert vendors.of_drives(_on(tmp_path, text)).name == name


def test_a_roster_that_cannot_be_used_counts_as_unset(
        tmp_path, made_up_vendor, caplog):
    made_up_vendor()
    assert vendors.of_drives(
        _on(tmp_path, "default_vendor: chatgtp\n")).name == "claude"
    assert "cannot tell the vendor of" in caplog.text


# ------------------------------------------- whose tool a persona's tasks need


ROSTER = """default_vendor: claude
personas:
  - name: Ada
  - name: Bo
    aliases: [Bobby]
    vendor: made-up
  - name: Cy
    vendor: default
  - name: Di
    vendor: chatgtp
  - name: Ed
    vendor: [chatgpt]
"""


@pytest.mark.parametrize("persona, name", [
    ("Ada", "claude"), ("Cy", "claude"), ("Gone", "claude"), (None, "claude"),
    ("Bo", "made-up"), ("bobby", "made-up"),
])
def test_the_vendor_that_works_a_personas_tasks(
        tmp_path, made_up_vendor, persona, name):
    made_up_vendor()
    assert vendors.of_persona(_on(tmp_path, ROSTER), persona).name == name


@pytest.mark.parametrize("persona", ["Di", "Ed"])
def test_a_misspelled_vendor_is_never_the_teams(
        tmp_path, made_up_vendor, persona):
    made_up_vendor()
    none = vendors.of_persona(_on(tmp_path, ROSTER), persona)
    assert isinstance(none, vendors.NoTool)
    assert "none of chatgpt, claude, made-up, opencode" in none.why
    assert "chatgtp" not in none.why  # the roster's own words stay out


def test_a_personas_vendor_that_lacks_an_answer(tmp_path, monkeypatch):
    whole = vendors.adapter("chatgpt")
    monkeypatch.setattr("tigerharness.vendors.codex.ADAPTER",
                        dataclasses.replace(whole, setup=None))
    none = vendors.of_persona(_on(
        tmp_path, "personas:\n  - {name: Bo, vendor: codex}\n"), "Bo")
    assert isinstance(none, vendors.NoTool)
    assert "Codex, cannot run a team" in none.why


def test_a_persona_with_no_vendor_gets_the_teams_with_its_fallback(
        tmp_path, made_up_vendor):
    made_up_vendor()
    team = _on(tmp_path, ROSTER.replace("claude", "chatgtp", 1))
    assert vendors.of_persona(team, "Ada").name == "claude"
    assert vendors.of_persona(team, "Bo").name == "made-up"


@pytest.mark.parametrize("text", [
    "personas: [\n    vendor: chatgpt\n",
    "- {name: Bo, vendor: chatgpt}\n",  # no mapping
    "personas:\n  Bo: {vendor: chatgpt}\n",  # no list
    "x: !!int ''\npersonas:\n  - {name: Bo, vendor: chatgpt}\n",
    "x: !!bool zz\npersonas:\n  - {name: Bo, vendor: chatgpt}\n",
])
def test_a_broken_roster_that_names_a_vendor_leaves_nobody_a_tool(
        tmp_path, text):
    team = _on(tmp_path, text)
    for persona in ("Ada", None):
        none = vendors.of_persona(team, persona)
        assert isinstance(none, vendors.NoTool) and "fix the file" in none.why


def test_a_broken_roster_that_names_none_is_as_before(tmp_path):
    team = _on(tmp_path, "default_vendor: chatgpt\npersonas: [\n# vendor: x\n")
    assert vendors.of_persona(team, "Ada").name == "claude"


def test_no_roster_is_as_before(tmp_path, monkeypatch):
    assert vendors.of_persona(None, "Ada").name == "claude"
    assert vendors.of_persona(tmp_path, "Ada").name == "claude"
    team = _on(tmp_path, ROSTER)

    def no(self):
        raise PermissionError("no")
    with monkeypatch.context() as m:
        m.setattr(type(team), "read_bytes", no)
        assert vendors.of_persona(team, "Di").name == "claude"


@pytest.mark.parametrize("text, found", [
    ("vendor: x", True), ("  vendor : x", True), ('  "vendor": x', True),
    ("- {name: Bo, vendor: x}", True), ("default_vendor: a\nvendor: x", True),
    ("default_vendor: x", False), ("my-vendor: x", False),
    ("vendors: x", False), ("a vendor", False), ("the vendor is: x", False),
    ("# vendor: x", False), ("  # vendor: x", False), ("a: b\t# vendor: x", False),
    ("a: b # vendor: x", False), ("a#b vendor: x", True),
    ('- {is: "a # b", vendor: x}', True), ("- {is: 'a # b', vendor: x}", True),
    # In doubt, yes: a parser decides.
    ('- {is: "a" # vendor: x', True), ("", False),
    ("- {is: \"it's\", at: 'x # y', vendor: x}", True),
])
def test_the_word_vendor_outside_a_comment(text, found):
    assert vendors._names_a_vendor(text) is found


def test_who_is_not_on_the_teams_vendor(tmp_path, made_up_vendor, monkeypatch):
    made_up_vendor()
    team = _on(tmp_path, ROSTER + "  - {name: Flo, vendor: claude_p}\n")
    found = vendors.not_the_teams(team, ["Ada", "Bo", "Di", "Flo", "Gone", None])
    assert set(found) == {"Bo", "Di"} and found["Bo"].name == "made-up"
    assert set(vendors.not_the_teams(team, ["Di"])) == {"Di"}
    # Nobody asks for the team's vendor (and hears its warnings) for nothing.
    monkeypatch.setattr(vendors, "of_drives", None)
    assert vendors.not_the_teams(team, ["Ada", "Cy"]) == {}
