"""The setup of a new computer: ``computer/ubuntu.sh``, ``computer/lima.yaml``
and the two commands the script writes (docs/add-a-computer.md).

The script itself needs a whole Ubuntu machine (AppArmor, systemd, apt) and was
run in one; here are the things that would break it without a machine to show
it, and the two commands with stand-ins for ``gh``, ``claude``,
``tigerharness`` and ``tmux``."""
from __future__ import annotations

import os
import pty
import re
import subprocess
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT = _ROOT / "computer" / "ubuntu.sh"
_LIMA = _ROOT / "computer" / "lima.yaml"
_PAGE = _ROOT / "docs" / "add-a-computer.md"


def written(name: str) -> str:
    """The command *name* as the script writes it."""
    text = _SCRIPT.read_text(encoding="utf-8")
    _, found, rest = text.partition(f"cat > \"$tmp/{name}\" << 'EOF'\n")
    assert found
    return rest.partition("\nEOF\n")[0] + "\n"


def lima() -> dict:
    return yaml.safe_load(_LIMA.read_text(encoding="utf-8"))


# ------------------------------------------------------------- the script


def test_bash_reads_the_script_and_the_commands_it_writes():
    for text in (_SCRIPT.read_text(encoding="utf-8"),
                 written("helper-connect"), written("helper-up")):
        done = subprocess.run(["bash", "-n"], input=text, text=True,
                              capture_output=True)
        assert (done.returncode, done.stderr) == (0, "")


def test_the_script_fits_where_it_is_handed_over():
    """AWS takes 16 KB of user data, and Lima reads ``{{`` in a file it
    writes as a template of its own."""
    text = _SCRIPT.read_bytes()
    assert len(text) < 16 * 1024
    assert b"{{" not in text


@pytest.mark.parametrize("args, says", [
    (["--role", "lead"], "--role is helper or team"),
    (["--user", "root"], "--user is a normal user's name"),
    (["--user", "a b"], "--user is a normal user's name"),
    (["--packages", "jq;reboot"], "--packages is names of Ubuntu packages"),
    (["--packages"], "--packages needs a value"),
    (["--once"], "unknown option --once"),
])
def test_the_script_refuses_what_it_does_not_know(args, says):
    done = subprocess.run(["bash", str(_SCRIPT), *args], text=True,
                          capture_output=True)
    assert done.returncode == 2
    assert says in done.stderr and done.stdout == ""


def test_help_is_the_top_of_the_file():
    done = subprocess.run(["bash", str(_SCRIPT), "--help"], text=True,
                          capture_output=True)
    assert done.returncode == 0
    assert "--packages" in done.stdout and "pipefail" not in done.stdout


# -------------------------------------------------------------- the wall


def test_the_mac_stays_out_of_reach():
    conf = lima()
    # An older Lima only warns about hostLoopback, and leaves it open.
    assert conf["minimumLimaVersion"] == "2.3.0"
    assert conf["networkOpts"] == {"hostLoopback": False}
    assert conf["vmType"] == "vz"  # the only one that takes hostLoopback
    assert conf["plain"] is True
    assert conf["mounts"] == []
    assert conf["ssh"] == {"loadDotSSHPubKeys": False, "forwardAgent": False}
    # ubuntu-24.04 without `_images/` would mount the Mac's home folder.
    assert all(b.startswith("template:_images/") for b in conf["base"])
    for opens in ("portForwards", "networks", "copyToHost"):
        assert opens not in conf
    # Else both are taken from the Mac's own login.
    assert conf["user"]["name"] == "tiger" and conf["user"]["comment"]


def test_lima_runs_the_script_beside_it():
    script, run = lima()["provision"]
    assert (_LIMA.parent / script["file"]) == _SCRIPT
    assert script["path"] == re.search(
        r"^SELF=(.*)$", _SCRIPT.read_text(encoding="utf-8"), re.M).group(1)
    assert script["path"] in run["script"]
    for name in lima()["param"]:
        assert f"--{name} \"$PARAM_{name}\"" in run["script"]


def test_the_page_names_files_that_are_there():
    raw = re.findall(r"https://raw\.githubusercontent\.com/DingyuZhou/"
                     r"TigerHarness/develop/([^\s`)]+)",
                     _PAGE.read_text(encoding="utf-8"))
    assert {"computer/lima.yaml", "computer/ubuntu.sh"} == set(raw)
    # Lima 2.3.0 with --progress shows nothing here, and `limactl start` comes
    # back only when its --timeout is over (measured).
    assert "--progress" not in _PAGE.read_text(encoding="utf-8")


# -------------------------------------------------------- helper-connect


_GH = r"""#!/usr/bin/env bash
echo "gh $* prompt=${GH_PROMPT_DISABLED:-}" >> "$LOG"
case "$1 $2" in
  "auth status") [ -e "$GH_CONFIG_DIR/hosts.yml" ] ;;
  "auth login") mkdir -p "$GH_CONFIG_DIR"; touch "$GH_CONFIG_DIR/hosts.yml" ;;
  "api user") case $4 in .login) echo kim-helper ;;
    *) echo 7+kim-helper@users.noreply.github.com ;; esac ;;
  "api repos/DingyuZhou/TigerHarness") [ -n "$CAN_WRITE" ] || exit 1
    echo "$CAN_WRITE" ;;
  "repo fork") git clone -q https://github.com/kim-helper/TigerHarness.git &&
    git -C TigerHarness remote add upstream https://github.com/$3.git ;;
  *) echo "unexpected: gh $*"; exit 9 ;;
esac
"""
_CLAUDE = """#!/usr/bin/env bash
echo "claude $*" >> "$LOG"
case "$2" in status) [ -e "$HOME/claude-in" ] ;; login) touch "$HOME/claude-in" ;; esac
"""
_TIGERHARNESS = """#!/usr/bin/env bash
echo "tigerharness $* in $PWD" >> "$LOG"
[ -z "${SETUP_FAILS:-}" ] || exit 3
folder=$HOME/.config/tigerharness/projects/dingyuzhou/tigerharness
mkdir -p "$folder"
printf '{\\n  "login": "%s"\\n}\\n' "${LOGIN_IS-own}" > "$folder/helper.json"
"""


@pytest.fixture
def box(tmp_path):
    """A home with the commands, and GitHub as folders on this disk."""
    home, github = tmp_path / "home", tmp_path / "github"
    programs = home / ".local" / "bin"
    programs.mkdir(parents=True)
    for name, text in {"gh": _GH, "claude": _CLAUDE,
                       "tigerharness": _TIGERHARNESS,
                       "helper-connect": written("helper-connect"),
                       "helper-up": written("helper-up")}.items():
        (programs / name).write_text(text, encoding="utf-8")
        (programs / name).chmod(0o755)
    config = tmp_path / "gitconfig"
    config.write_text(f'[url "{github}/"]\n\tinsteadOf = https://github.com/\n'
                      "[user]\n\tname = t\n\temail = t@example.invalid\n"
                      "[init]\n\tdefaultBranch = main\n", encoding="utf-8")
    env = {"HOME": str(home), "PATH": f"{programs}:{os.environ['PATH']}",
           "LOG": str(tmp_path / "log"), "CAN_WRITE": "false",
           "GIT_CONFIG_GLOBAL": str(config), "GIT_CONFIG_NOSYSTEM": "1"}

    def git(*args: str, cwd: Path) -> str:
        return subprocess.run(["git", *args], cwd=cwd, env=env, check=True,
                              text=True, capture_output=True).stdout.strip()

    project = github / "DingyuZhou" / "TigerHarness.git"
    project.mkdir(parents=True)
    git("init", "-q", cwd=project)
    git("commit", "-q", "--allow-empty", "-m", "one", cwd=project)
    (github / "kim-helper").mkdir()
    git("clone", "-q", "--bare", str(project),
        str(github / "kim-helper" / "TigerHarness.git"), cwd=github)
    git("switch", "-q", "-c", "develop", cwd=project)
    git("commit", "-q", "--allow-empty", "-m", "two", cwd=project)

    class Box:
        clone = home / "TigerHarness"
        log = tmp_path / "log"

        def __init__(self):
            self.home, self.env, self.git = home, env, git

        def run(self, *args: str, terminal: bool = True, **more: str
                ) -> subprocess.CompletedProcess:
            main, side = pty.openpty()
            try:
                return subprocess.run(
                    args, env={**env, **more}, cwd=tmp_path, text=True,
                    stdin=side if terminal else subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    timeout=60)
            finally:
                os.close(main)
                os.close(side)

        def said(self) -> str:
            return self.log.read_text(encoding="utf-8")

    return Box()


def test_helper_connect_does_the_pages_steps(box):
    done = box.run("helper-connect", "Kim", "--private-word", "a client")
    assert done.returncode == 0, done.stdout
    said = box.said()
    assert "claude auth login" in said and "gh auth login" in said
    assert ("tigerharness helper setup --repo DingyuZhou/TigerHarness "
            "--name Kim --trust DingyuZhou --base develop "
            "--private-word a client") in said
    # What it leaves is what steps 1 and 2 of the page check.
    here = box.clone
    assert box.git("log", "-1", "--format=%s", cwd=here) == "two"
    assert box.git("branch", "--show-current", cwd=here) == "develop"
    assert box.git("config", "user.email", cwd=here).startswith("7+kim-helper")
    assert box.git("config", "--get-all",
                   "credential.https://github.com.helper", cwd=here) == (
        '!GH_CONFIG_DIR="$HOME/.config/gh-helper" gh auth git-credential')
    assert (here / ".claude" / "settings.local.json").read_text() == (
        '{"env": {"GH_CONFIG_DIR": "%s/.config/gh-helper"}}\n' % box.home)
    assert ("tigerharness helpers add Kim --account kim-helper --repo "
            "DingyuZhou/TigerHarness") in done.stdout
    # Again, once connected: the setup alone, and no git in the clone, where
    # a session may have written what git runs.
    box.git("config", "user.name", "mark", cwd=here)
    box.log.unlink()
    done = box.run("helper-connect", "Kim", "--five-hour", "40")
    assert done.returncode == 0 and "Connected." in done.stdout
    assert f"--base develop --five-hour 40 in {here}" in box.said()
    assert "auth login" not in box.said() and "fork" not in box.said()
    assert box.git("config", "user.name", cwd=here) == "mark"


def test_the_sign_in_does_not_end_after_eight_hours(box):
    """gh 2.108 asks for one that does, unless told, and a helper's sandboxed
    session cannot write the next; and its question about git, a menu since,
    is not asked."""
    box.run("helper-connect", "Kim")
    login = next(x for x in box.said().splitlines() if "gh auth login" in x)
    assert "--no-expiring" in login and "prompt=1" in login
    by_hand = next(x for x in _PAGE.read_text(encoding="utf-8").splitlines()
                   if "gh auth login --" in x)
    assert "--no-expiring" in by_hand
    assert by_hand.startswith("GH_PROMPT_DISABLED=1 ")


def test_an_n_to_the_first_question_is_not_connected(box):
    done = box.run("helper-connect", "Kim", LOGIN_IS="")
    assert done.returncode == 2 and "NOT CONNECTED YET" in done.stdout
    assert "Connected." not in done.stdout
    assert "Connected." in box.run("helper-connect", "Kim").stdout


def test_another_projects_orders_are_not_ours_to_give(box):
    done = box.run("helper-connect", "Kim", "--repo", "some/other")
    assert done.returncode != 0  # the stand-in gh knows no such project
    assert "api repos/some/other" in box.said()
    text = written("helper-connect")
    assert "trust=${trust:-${repo%%/*}}" in text
    assert text.count("DingyuZhou") == 2  # the project by default, and develop


def test_helper_connect_goes_on_after_a_stop(box):
    done = box.run("helper-connect", "Kim", SETUP_FAILS="1")
    assert done.returncode == 3 and "Connected" not in done.stdout
    box.git("remote", "remove", "upstream", cwd=box.clone)  # cut off sooner
    box.log.unlink()
    done = box.run("helper-connect", "Kim")
    assert done.returncode == 0 and "Connected" in done.stdout
    assert "auth login" not in box.said()
    assert "repo fork" not in box.said()


def test_helper_connect_wants_an_account_that_cannot_write(box):
    done = box.run("helper-connect", "Kim", CAN_WRITE="true")
    assert done.returncode == 2
    assert "can write to DingyuZhou/TigerHarness" in done.stdout
    assert not (box.home / ".config" / "gh-helper" / "hosts.yml").exists()
    assert not box.clone.exists() and "repo fork" not in box.said()


def test_helper_connect_takes_no_answer_for_no_verdict(box):
    done = box.run("helper-connect", "Kim", CAN_WRITE="")
    assert done.returncode == 1 and "can write" not in done.stdout
    assert (box.home / ".config" / "gh-helper" / "hosts.yml").exists()
    assert not box.clone.exists()


@pytest.mark.parametrize("args", [[], ["--repo", "a/b"], ["Kim", "--repo"],
                                  ["any"], ["Lead"]])
def test_helper_connect_says_what_it_needs(box, args):
    done = box.run("helper-connect", *args)
    assert done.returncode == 2 and not box.log.exists()


def test_helper_connect_asks_a_person(box):
    done = box.run("helper-connect", "Kim", terminal=False)
    assert done.returncode == 2 and "terminal" in done.stdout


# ------------------------------------------------------------- helper-up


def test_helper_up_opens_the_one_that_runs_or_starts_it(box):
    tmux = box.home / ".local" / "bin" / "tmux"
    tmux.write_text('#!/bin/sh\necho "$TERM"\nprintf "%s\\n" "$@"\n')
    tmux.chmod(0o755)
    assert box.run("helper-up").returncode == 2  # not connected yet
    box.clone.mkdir()
    done = box.run("helper-up", TERM="no-such-terminal")
    term, *args = done.stdout.splitlines()
    assert term == "xterm-256color"
    assert args[:7] == ["-u", "new-session", "-A", "-s", "TigerHarness", "-c",
                        str(box.clone)]
    assert args[7].startswith("tigerharness helper start --permission-mode "
                              "auto 'start the helper loop'")
    done = box.run("helper-up", "--ask", str(box.clone))
    assert "tigerharness helper start  'start the helper loop'" in done.stdout
