"""The setup of a new computer: ``computer/ubuntu.sh``, ``computer/lima.yaml``
and the commands a person uses there (docs/add-a-computer.md).

The script itself needs a whole Ubuntu machine (AppArmor, systemd, apt) and was
run in one; here are the things that would break it without a machine to show
it, and the commands with stand-ins for ``gh``, ``claude``,
``tigerharness``, ``systemctl`` and ``tmux``."""
from __future__ import annotations

import os
import pty
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tigerharness import init, vendors

yaml = pytest.importorskip("yaml")

_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT = _ROOT / "computer" / "ubuntu.sh"
_TEAM = _ROOT / "computer" / "team-connect"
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
                 _TEAM.read_text(encoding="utf-8"),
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


# ------------------------------------------- what a team's machine says


@pytest.fixture
def machine(tmp_path):
    """Run ``computer-setup --status`` on a team's machine that is set up,
    with its home and its state in folders here."""
    state, home = tmp_path / "state", tmp_path / "home"
    state.mkdir()
    (home / "teams").mkdir(parents=True)
    me = subprocess.run(["id", "-un"], check=True, capture_output=True,
                        text=True).stdout.strip()
    (state / "state").write_text(f"ready team {me}\n", encoding="utf-8")
    text, there = re.subn(r"^STATE=.*$", f"STATE={state}",
                          _SCRIPT.read_text(encoding="utf-8"), flags=re.M)
    assert there == 1
    script = tmp_path / "computer-setup"
    script.write_text(text, encoding="utf-8")

    class Machine:
        teams = home / "teams"

        def add(self, name: str, vendor: str) -> None:
            assert init.main(["--dir", str(self.teams), "--persona", "chief",
                              "--team", name, "--vendor", vendor, "--yes"]) == 0

        def says(self) -> list[str]:
            done = subprocess.run(
                ["bash", str(script), "--status"], text=True,
                env={"HOME": str(home), "PATH": os.environ["PATH"]},
                capture_output=True)
            assert (done.returncode, done.stderr) == (0, "")
            first, *rest = done.stdout.splitlines()
            assert first == "This computer is ready for a team."
            return rest

    return Machine()


_ON_CLAUDE = ("Its team is on claude.ai/code. If not:  "
              "team-connect OWNER/PROJECT  again")


def test_a_machine_without_a_team_names_the_way_for_each_plan(machine):
    (machine.teams / "notes").mkdir()  # a folder there that is no team
    claude, chatgpt = machine.says()
    assert claude == ("Make the team. On a Claude plan:  "
                      "team-connect OWNER/PROJECT")
    plan, address = chatgpt.split(":  ")
    assert plan == "On a ChatGPT plan"
    at = "https://github.com/DingyuZhou/TigerHarness/blob/main/"
    assert address.startswith(at)
    page = (_ROOT / address.removeprefix(at)).read_text(encoding="utf-8")
    assert page.startswith("# A team on ChatGPT")


@pytest.mark.parametrize("vendor", sorted(vendors.VENDORS))
def test_a_machine_with_a_team_says_where_that_one_is(machine, vendor):
    machine.add("tigers", vendor)
    assert machine.says() == [
        _ON_CLAUDE if vendor == "claude" else
        f"Open its team:  cd {machine.teams}/tigers  and start its AI tool"]


@pytest.mark.parametrize("line, claude", [
    *((f"default_vendor: {said}", name == "claude")
      for name, vendor in vendors.VENDORS.items()
      for said in (name, *vendor.aliases)),
    ("default_vendor: 'ChatGPT'  # not claude", False),
    ("default_vendor : chatgpt", False),
    ("default_vendor: claude  # claude | chatgpt", True),
    ("default_vendor: default", True), ("# default_vendor: chatgpt", True),
    ("", True)])
def test_the_machine_reads_the_plan_however_a_person_wrote_it(
        machine, line, claude):
    machine.add("tigers", "claude")
    roster = machine.teams / "tigers" / "configs" / "personas.yaml"
    text = roster.read_text(encoding="utf-8")
    assert text.count("\ndefault_vendor: claude\n") == 1
    roster.write_text(text.replace("\ndefault_vendor: claude\n",
                                   f"\n{line}\n"), encoding="utf-8")
    assert (vendors.team_default_policy(machine.teams / "tigers").vendor
            == "claude") is claude
    assert (machine.says() == [_ON_CLAUDE]) is claude


def test_a_machine_with_a_team_on_each_plan_still_names_claudes(machine):
    machine.add("tigers", "chatgpt")
    machine.add("cubs", "claude")
    assert machine.says() == [_ON_CLAUDE]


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
                     r"TigerHarness/main/([^\s`)]+)",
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

        def run(self, *args: str, terminal: bool = True,
                typed: str = "", **more: str) -> subprocess.CompletedProcess:
            main, side = pty.openpty()
            try:
                os.write(main, typed.encode())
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


# ---------------------------------------------------------- team-connect


_TEAM_GH = r"""#!/usr/bin/env bash
echo "gh $* prompt=${GH_PROMPT_DISABLED:-}" >> "$LOG"
case "$1 $2" in
  "auth status") [ -e "$HOME/gh-in" ] ;;
  "auth login") touch "$HOME/gh-in" ;;
  "auth setup-git") ;;
  "api user") case $4 in .login) echo me ;;
    *) echo 9+me@users.noreply.github.com ;; esac ;;
  "api repos/"*) [ -n "${CAN_PUSH-true}" ] || exit 1; echo "${CAN_PUSH-true}" ;;
  "repo clone") mkdir "$4"; touch "$4/half"; [ -z "${CLONE_FAILS:-}" ] || exit 4
    git init -q "$4"; git -C "$4" remote add origin "https://github.com/$3.git" ;;
  *) echo "unexpected: gh $*"; exit 9 ;;
esac
"""
_TEAM_CLAUDE = """#!/usr/bin/env bash
echo "claude $* in $PWD" >> "$LOG"
case "$1 $2" in "auth status") [ -e "$HOME/claude-in" ] ;;
  "auth login") touch "$HOME/claude-in" ;; esac
"""
# init is the real one; the servers are files that systemctl looks at.
_TEAM_TIGERHARNESS = """#!/usr/bin/env bash
echo "tigerharness $* in $PWD" >> "$LOG"
case "$1 $2" in
  "init "*) exec "%s" -m tigerharness.cli "$@" ;;
  "remote-control install") touch "$HOME/up-claude-rc-tigers" ;;
  "worker install") [ -n "${WORKER_DOWN:-}" ] || touch "$HOME/up-claude-worker-tigers" ;;
esac
""" % sys.executable
_SYSTEMCTL = """#!/usr/bin/env bash
case " $* " in *" show "*) echo 7 ;; *) [ -e "$HOME/up-${*: -1}" ] ;; esac
"""


@pytest.fixture
def team(box):
    """The box, as a team's computer."""
    for name, text in {"gh": _TEAM_GH, "claude": _TEAM_CLAUDE,
                       "tigerharness": _TEAM_TIGERHARNESS,
                       "systemctl": _SYSTEMCTL, "sleep": "#!/bin/sh\n",
                       "journalctl": "#!/bin/sh\necho no plan for this\n",
                       "team-connect": _TEAM.read_text(encoding="utf-8"),
                       }.items():
        path = box.home / ".local" / "bin" / name
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)
    config = Path(box.env["GIT_CONFIG_GLOBAL"])
    config.write_text("[init]\n\tdefaultBranch = main\n", encoding="utf-8")
    box.env["USER"] = "tiger"
    return box


_NAMES = ("--team", "tigers", "--persona", "chief", "--goal", "Keep it fast")


def test_team_connect_makes_a_team_that_works_on_the_project(team):
    done = team.run("team-connect", "acme/website", *_NAMES, typed="\n")
    assert done.returncode == 0, done.stdout
    said = team.said()
    login = next(x for x in said.splitlines() if "gh auth login" in x)
    assert "--no-expiring" in login and "prompt=1" in login
    assert "claude auth login" in said and "gh auth setup-git" in said
    root = team.home / "teams" / "tigers"
    assert "project: ../../website" in (root / "configs" / "repos.yaml"
                                        ).read_text().splitlines()
    assert "Keep it fast" in (root / "charter" / "README.md").read_text()
    # A commit there has a name, without anybody to ask.
    assert team.git("config", "user.email", cwd=team.home / "website") == (
        "9+me@users.noreply.github.com")
    # Trust and Remote Control are asked in the team's folder, before the
    # servers start, which cannot ask.
    asked = said.index(f"claude remote-control --spawn=same-dir "
                       f"--no-create-session-in-dir in {root}")
    assert asked < said.index("tigerharness remote-control install")
    assert "tigers-worker" in done.stdout and "Ready:" in done.stdout


def test_team_connect_goes_on_after_a_stop(team):
    done = team.run("team-connect", "acme/website", *_NAMES, CLONE_FAILS="1")
    assert done.returncode == 4 and not (team.home / "website").exists()
    done = team.run("team-connect", "https://github.com/acme/website.git",
                    *_NAMES, typed="\n", WORKER_DOWN="1")
    assert done.returncode == 2 and "Ready:" not in done.stdout
    assert "NOT READY YET: claude-worker-tigers does not stay up" in done.stdout
    assert "no plan for this" in done.stdout
    team.log.unlink()
    # Again: Enter takes the team this project has, and nothing is made twice.
    done = team.run("team-connect", "acme/website", typed="\n")
    assert done.returncode == 0 and "one word [tigers]" in done.stdout
    said = team.said()
    assert "auth login" not in said and "clone" not in said and " init " not in said
    assert "claude remote-control" not in said


def test_team_connect_takes_a_folder_and_leaves_github_alone(team):
    here = team.home / "my site"
    here.mkdir()
    done = team.run("team-connect", str(here), *_NAMES, typed="Ann\na@b.c\n\n")
    assert done.returncode == 0, done.stdout
    assert "gh " not in team.said()
    assert team.git("config", "--global", "user.name", cwd=here) == "Ann"
    assert team.git("config", "--global", "user.email", cwd=here) == "a@b.c"
    # Its team is not another project's.
    other = team.home / "other"
    other.mkdir()
    done = team.run("team-connect", str(other), "--team", "tigers")
    assert done.returncode == 2 and "give another name" in done.stdout


@pytest.mark.parametrize("can, says", [
    ("", "does not show acme/website to the account me"),
    ("false", "the account me may not push to acme/website")])
def test_team_connect_wants_an_account_that_can_push(team, can, says):
    done = team.run("team-connect", "acme/website", CAN_PUSH=can)
    assert done.returncode == 2 and says in done.stdout
    assert "gh auth logout" in done.stdout
    assert not (team.home / "website").exists()


def test_team_connect_tells_a_fork_from_its_original(team):
    assert team.run("team-connect", "acme/website", *_NAMES,
                    typed="\n").returncode == 0
    done = team.run("team-connect", "me/website", *_NAMES)
    assert done.returncode == 2 and "Ready:" not in done.stdout
    assert "clone of https://github.com/acme/website, not of me/website" in (
        done.stdout.replace("\n", " "))
    # The same project, by ssh and in other letters.
    team.git("remote", "set-url", "origin", "git@github.com:Acme/Website.git",
             cwd=team.home / "website")
    assert team.run("team-connect", "acme/website", typed="\n").returncode == 0


def test_team_connect_offers_a_second_project_a_name_of_its_own(team):
    assert team.run("team-connect", "acme/website", *_NAMES,
                    typed="\n").returncode == 0
    done = team.run("team-connect", "acme/shop", typed="\n\n\n\n",
                    WORKER_DOWN="1")
    assert "one word [shop]" in done.stdout
    assert (team.home / "teams" / "shop" / "AGENTS.md").exists()
    done = team.run("team-connect", "acme/third", "--team", "Tigers")
    assert done.returncode == 2 and "in other letters" in done.stdout


def test_team_connect_does_not_take_the_home_folder(team):
    for folder in (team.home, team.home.parent):
        done = team.run("team-connect", str(folder))
        assert done.returncode == 2 and "everything of yours" in done.stdout


@pytest.mark.parametrize("args", [
    [], ["website"], ["acme/.."], ["https://gitlab.com/a/b"], ["a/b", "c/d"],
    ["a/b", "--team"], ["a/b", "--fast"]])
def test_team_connect_says_what_it_needs(team, args):
    done = team.run("team-connect", *args)
    assert done.returncode == 2 and "team-connect:" in done.stdout
    assert not team.log.exists()


def test_team_connect_asks_a_person(team):
    done = team.run("team-connect", "acme/website", terminal=False)
    assert done.returncode == 2 and "terminal" in done.stdout


@pytest.mark.parametrize("name", ["two words", "-x", "x-", "../up"])
def test_team_connect_wants_a_plain_team_name(team, name):
    done = team.run("team-connect", "acme/website", "--team", name)
    assert done.returncode == 2 and "one word" in done.stdout
    assert not (team.home / "teams" / name).exists()


def test_the_script_puts_team_connect_on_a_teams_computer():
    text = _SCRIPT.read_text(encoding="utf-8")
    assert "main/computer/team-connect" in text
    assert "team-connect OWNER/PROJECT" in text


def test_a_team_gets_the_release_and_a_helper_develop():
    text = _SCRIPT.read_text(encoding="utf-8")
    part = text[text.index("  local from="):text.index("# A helper's two")]
    part = part.replace("[ -x \"$home/.local/bin/tigerharness\" ] ||", "")
    said = {}
    for role in ("team", "helper"):
        said[role] = subprocess.run(
            ["bash", "-c", "try() { printf '%s\\n' \"$@\"; }\n"
             "PROJECT=DingyuZhou/TigerHarness\ninstall_tools() {\n"
             + part + "\ninstall_tools"],
            env={"PATH": os.environ["PATH"], "role": role}, check=True,
            capture_output=True, text=True).stdout.splitlines()[-1]
    assert said == {
        "team": "tigerharness[all]>=0.9",
        "helper": "tigerharness[all] @ git+https://github.com/"
                  "DingyuZhou/TigerHarness@develop"}


def test_on_a_chatgpt_plan_the_page_asks_for_no_claude_account():
    page = _PAGE.read_text(encoding="utf-8")
    page = page[page.index("## A team's computer"):page.index("## AWS, ")]
    first, rest = page.split("\n3. ")
    assert "(codex-team.md), and skip steps 3 and 4." in first
    steps, rest = rest.split("\nThe machine may be closed")
    for_all, rest = rest.split("\nOnly for a team on a Claude plan")
    claude, last = rest.split("\n### See the project's web page")
    for word in ("GitHub account", "claude.ai", "team-connect", "step 3 again",
                 "claude-worker"):
        assert word in steps + claude
        assert word not in first + for_all + last


def test_the_page_says_what_team_connect_does():
    page = _PAGE.read_text(encoding="utf-8")
    page = page[page.index("## A team's computer"):page.index("## AWS, ")]
    text = _TEAM.read_text(encoding="utf-8")
    for word in ("Ready:", "Ctrl-C", "claude.ai/admin-settings/claude-code"):
        assert word in page and word in text
    # The first port is for a new machine, the other for one that is there:
    # `limactl edit` has no --port-forward.
    assert "--port-forward 3000:3000,static=true" in page
    assert "limactl edit team --set '.portForwards += [" in page
