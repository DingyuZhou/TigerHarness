"""Top-level CLI dispatch tests."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from tigerharness.cli import main


def test_help(capsys):
    ret = main(["--help"])
    assert ret == 0
    out = capsys.readouterr().out
    assert "journal (j)" in out  # the runner arm is gone (ADR 0003)
    assert "memory export" in out
    assert "journal" in out


def test_unknown_command(capsys):
    ret = main(["unknown-cmd"])
    assert ret == 2


def test_empty_args(capsys):
    ret = main([])
    assert ret == 0


@pytest.mark.parametrize("argv", [
    ["tiger-memory", "--help"],
    ["tiger_memory", "sweep-status"],
    ["tm", "--config", "c.yaml", "pin", "x"],
])
def test_tiger_memory_is_gone(argv, capsys):
    """Phase 6 retired tiger-memory: `tiger-memory` / `tm` are unknown,
    and the help no longer lists them. `memory export` reads an old store
    into a native notebook."""
    assert main(argv) == 2
    assert "unknown command" in capsys.readouterr().err
    main(["--help"])
    assert "tiger-memory (tm)" not in capsys.readouterr().out


@pytest.mark.parametrize("argv", [
    ["slack-bridge", "text", "hi"],
    ["slack_bridge", "file", "--file", "x"],
    ["sb", "gen-service"],
    ["sb", "compact-idle"],
])
def test_slack_bridge_is_gone(argv, capsys):
    """Phase 5 retired the inbound bridge: `slack-bridge` / `sb` and its
    gen-service and compact-idle verbs are unknown, and the help no longer
    lists them. `notify` carries the text/file forms."""
    assert main(argv) == 2
    assert "unknown command" in capsys.readouterr().err
    main(["--help"])
    assert "slack-bridge" not in capsys.readouterr().out


def test_help_alias(capsys):
    ret = main(["help"])
    assert ret == 0


def test_journal_dispatch():
    """`tigerharness journal` dispatches to the journal sub-CLI which
    requires a subcommand."""
    with pytest.raises(SystemExit):
        main(["journal"])


def test_journal_alias():
    with pytest.raises(SystemExit):
        main(["j"])


def test_autodrive_is_gone(capsys):
    """ADR 0014 retired the autodrive daemon: the command and its alias are
    unknown now, and the help no longer lists them."""
    assert main(["autodrive", "status"]) == 2
    assert main(["ad", "status"]) == 2
    main(["--help"])
    assert "autodrive" not in capsys.readouterr().out


@pytest.mark.parametrize("argv", [
    ["notify", "text", "hello", "--task", "t1"],
    ["notify", "file", "--file", "/tmp/x.png", "--comment", "c"],
])
def test_notify_dispatches_to_the_notify_cli(argv):
    """R-1: `tigerharness notify` is the spelling the skills teach; it is
    the notify module's own main with the same arguments."""
    with patch("tigerharness.slack_bridge.notify.main",
               return_value=0) as notify_main:
        assert main(argv) == 0
    notify_main.assert_called_once_with(argv[1:])


def test_notify_usage_names_the_cli(capsys):
    with pytest.raises(SystemExit):
        main(["notify"])
    assert "usage: tigerharness notify" in capsys.readouterr().err
    assert "notify  " in _help_text(capsys)


def test_helper_dispatches_to_the_helper_cli(capsys):
    """ADR 0015: `tigerharness helper` is the helpers module's own main."""
    with patch("tigerharness.helpers.helper.main",
               return_value=2) as helper_main:
        assert main(["helper", "wait"]) == 2
    helper_main.assert_called_once_with(["wait"])
    assert "helper  " in _help_text(capsys)


def test_helpers_dispatches_to_the_lead_cli(capsys):
    """ADR 0015: `tigerharness helpers` is the lead's side."""
    with patch("tigerharness.helpers.lead.main", return_value=0) as lead_main:
        assert main(["helpers", "list"]) == 0
    lead_main.assert_called_once_with(["list"])
    assert "helpers  " in _help_text(capsys)


def _help_text(capsys) -> str:
    main(["--help"])
    return capsys.readouterr().out


@pytest.mark.parametrize("flag", ["--version", "-V"])
def test_version_prints_the_installed_version(flag, capsys):
    """A new user (and a bug report) asks "which version is this?" first;
    the README's "older release" check should not be the only way to tell."""
    from tigerharness import __version__

    assert main([flag]) == 0
    assert capsys.readouterr().out == f"tigerharness {__version__}\n"


# ------------------------------------- the extras only some vendors have


def _made_up_team(tmp_path):
    team = tmp_path / "team"
    (team / "configs").mkdir(parents=True)
    (team / "configs" / "personas.yaml").write_text(
        "default_vendor: made-up\n")
    (team / "deep" / "er").mkdir(parents=True)
    return team


@pytest.mark.parametrize("cmd, words", [
    ("worker", "workers"), ("remote-control", "phone sessions"),
    ("rc", "phone sessions")])
def test_a_vendor_without_the_extra_says_so_in_one_line(
        cmd, words, tmp_path, made_up_vendor, capsys, monkeypatch):
    made_up_vendor()
    team = _made_up_team(tmp_path)
    said = (f"tigerharness {cmd}: Made Up has no {words}, and {team} runs "
            f"on it\n")
    assert main([cmd, "install", "--team-dir", str(team)]) == 1
    assert capsys.readouterr() == ("", said)
    monkeypatch.chdir(team / "deep" / "er")  # a worker's own folder, say
    assert main([cmd, "show"]) == 1
    assert capsys.readouterr() == ("", said)


@pytest.mark.parametrize("cmd, module", [
    ("worker", "worker"), ("remote-control", "remote_control")])
def test_a_server_left_from_another_vendor_can_be_removed(
        cmd, module, tmp_path, made_up_vendor, sandbox_systemd_user, capsys):
    """The team changed its vendor with the server still installed."""
    from tigerharness import systemd as sd
    from tigerharness import remote_control, worker

    made_up_vendor()
    team = _made_up_team(tmp_path)
    folder, name = {
        "worker": (worker.worker_dir(team), worker.unit_name(team)),
        "remote_control": (team, remote_control.unit_name(team))}[module]
    unit = sd.default_unit_dir() / name
    unit.write_text(f"[Service]\nWorkingDirectory={folder}\n")
    assert main([cmd, "remove", "--team-dir", str(team)]) == 0
    assert not unit.exists()
    assert "removed" in capsys.readouterr().out


def test_a_folder_that_is_no_team_gets_the_default_vendors(tmp_path, capsys):
    with pytest.raises(SystemExit) as ended:
        main(["worker", "--help", "--team-dir"])
    assert ended.value.code == 0
    assert main(["rc", "remove", "--team-dir", str(tmp_path)]) == 0
    assert "no Remote Control unit serves" in capsys.readouterr().out
