"""Only the machine that the bridge was introduced to, with the real ``ssh``
and a real ssh server of the test's own, on this computer. They skip where
there is none.
"""
from __future__ import annotations

import os
import pwd
import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest
from test_the_bridge import (PORTS, Terminal, World, script,  # noqa: F401
                             world)

from test_bridge import mac, settings, wall
from test_bridge.bridge import machine_of
from test_bridge.requests import Failed
from test_bridge.vm import Stranger

SSH = shutil.which("ssh")
SSHD = shutil.which("sshd", path=f"{os.environ['PATH']}:/usr/sbin")
pytestmark = pytest.mark.skipif(
    not (SSH and SSHD and shutil.which("ssh-keygen")),
    reason="no ssh, or no server for it here")


class Server:
    """The machine's ssh server. `answers_as` gives it another key."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir()
        for name in ("user", "machine", "stranger"):
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "",
                            "-f", folder / name], check=True)
        self.port = next(PORTS)
        self.process: subprocess.Popen | None = None

    def answers_as(self, name: str) -> None:
        """Start it, with the key called *name*."""
        self.stop()
        self.process = subprocess.Popen(
            [SSHD, "-D", "-e", "-f", "/dev/null", *(x for option in (
                f"Port={self.port}", "ListenAddress=127.0.0.1",
                f"HostKey={self.folder / name}", "StrictModes=no",
                f"AuthorizedKeysFile={self.folder}/user.pub",
                f"PidFile={self.folder}/pid") for x in ("-o", option))],
            stderr=open(self.folder / "log", "ab"))
        for _ in range(100):
            with socket.socket() as line:
                if line.connect_ex(("127.0.0.1", self.port)) == 0:
                    return
            time.sleep(0.05)
        pytest.fail((self.folder / "log").read_text())

    def stop(self) -> None:
        """End it. Who is connected stays so."""
        if self.process is not None:
            self.process.kill()
            self.process.wait()
            self.process = None

    def key(self, name: str) -> str:
        """The public key called *name*."""
        return " ".join((self.folder / f"{name}.pub").read_text().split()[:2])

    def fingerprint(self, name: str) -> str:
        """As ssh-keygen shows it."""
        return subprocess.run(
            ["ssh-keygen", "-lf", self.folder / f"{name}.pub"], check=True,
            capture_output=True, text=True).stdout.split()[1]


@pytest.fixture
def server(world, monkeypatch):  # noqa: F811
    """The machine's own ssh server, and the settings for it that Lima would
    write: before 2.3, or for a machine without a key of its own, it checks
    none, and leaves a connection open for whoever comes next."""
    made = Server(world.folder / "server")
    (world.bin / "ssh").unlink()
    for name in ("SSH_AUTH_SOCK", "SSH_CONNECTION"):
        monkeypatch.delenv(name, raising=False)
    (world.folder / "lima" / "helper" / "ssh.config").write_text(f"""\
Host lima-helper
  IdentityFile "{made.folder}/user"
  StrictHostKeyChecking no
  UserKnownHostsFile /dev/null
  NoHostAuthenticationForLocalhost yes
  GSSAPIAuthentication no
  PreferredAuthentications publickey
  Compression no
  BatchMode yes
  IdentitiesOnly yes
  User {pwd.getpwuid(os.getuid()).pw_name}
  ControlMaster auto
  ControlPath "{made.folder}/s"
  ControlPersist yes
  Hostname 127.0.0.1
  Port {made.port}
""")
    made.answers_as("machine")
    yield made
    made.stop()


def introduced(world: World, key: str) -> None:  # noqa: F811
    """The bridge was introduced to the machine with *key*."""
    (world.home / "machine.key").write_text(f"test-bridge {key}\n")


def asks(world: World) -> None:  # noqa: F811
    """Somebody in the machine asks for something."""
    place = world.vm / "requests"
    place.mkdir(parents=True, exist_ok=True)
    (place / "0123456789abcdef.json").write_text('{"do": "done"}')


def test_the_machine_with_the_key_is_served(world, server):  # noqa: F811
    introduced(world, server.key("machine"))
    asks(world)
    machine = machine_of(settings.load(world.settings()))
    wall.look(machine, world.home)
    assert machine.take() == ("0123456789abcdef", '{"do": "done"}')
    machine.answer("0123456789abcdef", True, "\u4e16", "x" * 1_000_000)
    assert "xxx" in (world.vm / "answers" / "0123456789abcdef.json").read_text()
    assert not (server.folder / "s").exists(), "it left a connection open"


def test_another_key_is_not_served(world, server):  # noqa: F811
    """Another machine at that address, or another program of the Mac at that
    port. It learns nothing, and gets no request answered."""
    introduced(world, server.key("machine"))
    server.answers_as("stranger")
    asks(world)
    line = world.line()
    with pytest.raises(Stranger, match="is not the machine this bridge was"):
        line.machine.take()
    with pytest.raises(Stranger):
        line.machine.answer("0123456789abcdef", True, "secret")
    assert os.listdir(world.vm) == ["requests"]
    assert "Accepted" not in (server.folder / "log").read_text()


def test_no_key_is_not_served(world, server):  # noqa: F811
    (world.home / "machine.key").unlink()
    machine = world.line().machine
    with pytest.raises(Stranger, match="not introduced to a machine yet"):
        machine.take()
    introduced(world, "")  # a file that holds none
    with pytest.raises(Failed):
        machine.take()
    assert "Accepted" not in (server.folder / "log").read_text()


def test_a_connection_that_lima_left_open_is_not_used(
        world, server):  # noqa: F811
    """Whoever answers there was checked by nobody."""
    try:
        socket.socket(socket.AF_UNIX).close()
    except PermissionError:
        pytest.skip("a sandbox without the sockets that ssh shares one by")
    config = world.folder / "lima" / "helper" / "ssh.config"
    master = subprocess.Popen([SSH, "-F", config, "-N", "lima-helper"],
                              stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            if (server.folder / "s").exists():
                break
            time.sleep(0.05)
        used = subprocess.run([SSH, "-F", config, "lima-helper", "echo in"],
                              capture_output=True, text=True)
        assert used.stdout == "in\n", used.stderr
        introduced(world, server.key("stranger"))
        with pytest.raises(Stranger):
            world.line().machine.take()
    finally:
        master.terminate()
        master.wait()


def test_the_users_own_settings_for_ssh_vouch_for_nobody(
        world, server):  # noqa: F811
    config = world.folder / "ssh-config"
    config.write_text(
        (world.folder / "lima" / "helper" / "ssh.config").read_text()
        .replace("Host lima-helper", "Host me@vm vm")
        + f"  KnownHostsCommand {world.bin}/known %H\n"
          "  RemoteCommand echo no\n  RequestTTY force\n")
    script(world.bin / "known", f'echo "$1 {server.key("machine")}"')
    # ssh finds a person's settings by itself, in their home folder.
    script(world.bin / "ssh", f'exec {SSH} -F {config} "$@"')
    user = pwd.getpwuid(os.getuid()).pw_name
    path = world.settings()
    path.write_text(path.read_text().replace('"lima"', '"ssh"').replace(
        '"helper"', f'"{user}@vm"', 1))
    config.write_text(config.read_text().replace("me@vm", f"{user}@vm"))
    machine = machine_of(settings.load(path))
    introduced(world, server.key("stranger"))
    with pytest.raises(Stranger):
        machine.take()
    introduced(world, server.key("machine"))
    assert machine.take() is None


def test_an_introduction(world, server):  # noqa: F811
    """A person compares the key, and only their yes keeps it."""
    key = world.home / "machine.key"
    key.unlink()
    seen = server.fingerprint("machine")
    terminal = Terminal(world, "pair")
    terminal.until(f"    {seen}\r\n")
    terminal.until("    limactl shell --workdir / helper ssh-keygen -lf "
                   "/etc/ssh/ssh_host_ed25519_key.pub\r\n")
    terminal.until("anything else for no:")
    terminal.type("y\n")
    terminal.until("Nothing was changed.")
    assert terminal.program.wait(20) == 1 and not key.exists()
    terminal = Terminal(world, "pair")
    terminal.until("anything else for no:")
    terminal.type("yes\n")
    terminal.until("talks to this machine now, and to no other")
    assert terminal.program.wait(20) == 0
    assert key.read_text() == f"test-bridge {server.key('machine')}\n"
    assert world.line().machine.take() is None
    # Again, and with another machine in its place.
    terminal = Terminal(world, "pair")
    terminal.until("helper is introduced already, with this key.")
    assert terminal.program.wait(20) == 0
    server.answers_as("stranger")
    terminal = Terminal(world, "pair")
    terminal.until(server.fingerprint("stranger"))
    terminal.until("THIS IS ANOTHER KEY than the one you said yes to before.")
    terminal.until("anything else for no:")
    terminal.type("no\n")
    assert terminal.program.wait(20) == 1
    assert key.read_text() == f"test-bridge {server.key('machine')}\n"
    assert {x.name for x in world.home.iterdir()} == {
        "machine.key", "settings.toml", "connectors.yes"}


def test_an_introduction_to_nobody_and_to_a_bare_machine(
        world, server, capsys, monkeypatch):  # noqa: F811
    found = settings.load(world.settings())
    monkeypatch.setattr(mac, "typed", lambda *_: "yes")
    (world.folder / "vm-bridge").unlink()
    assert mac.pair(found) == 1
    told = capsys.readouterr()
    assert "talks to this machine now" in told.out
    assert "But the machine's bridge did not answer (exit 127)" in told.err
    assert "Install it there too (README.md, \"In the machine\")" in told.err
    shutil.copy(server.folder / "stranger.pub", server.folder / "user.pub")
    assert mac.pair(found) == 1
    told = capsys.readouterr().err
    assert "But ssh does not get in: " in told and "Permission denied" in told
    assert "without a password. ssh-copy-id sets that up" in told
    server.stop()
    assert mac.pair(found) == 1
    assert "no machine answered: ssh: connect to" in capsys.readouterr().err
    (world.folder / "lima" / "helper" / "ssh.config").unlink()
    assert mac.pair(found) == 1
    assert "Lima has no machine called helper" in capsys.readouterr().err


def test_a_stranger_in_the_middle_of_it(world, server):  # noqa: F811
    """One clear sentence, once, also when nothing answered before it. The
    machine is served when it is back."""
    introduced(world, server.key("machine"))
    server.stop()
    terminal = Terminal(world)
    terminal.until("No connection: ssh does not get in: ssh: connect to")
    server.answers_as("stranger")
    terminal.until("No connection: what answers there is not the machine this "
                   "bridge was introduced to: its key is another one.")
    time.sleep(4)  # it tried again
    server.answers_as("machine")
    terminal.until("looking for requests in helper")
    assert "No connection" not in terminal.shown
    terminal.type("\x03")
    assert terminal.program.wait(20) == 0
    assert world.log().count("No connection") == 2
