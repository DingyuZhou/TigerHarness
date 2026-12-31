"""What a person does on the Mac: ``bridge new``, ``bridge pair`` and the start
of ``bridge serve``."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import tempfile
from importlib.resources import files
from pathlib import Path

from .bridge import machine_of, serve
from .person import typed
from .requests import Failed, clean
from .settings import Settings, folder, load
from .vm import ALIAS, Shut

#: The files of a new connectors folder, and whether each is a program.
NEW = {"connectors.toml": False, "start": True, "fill-data": True,
       "database-read-only": True, "filter": True, "README.md": False,
       ".gitignore": False}
_KIND = {"ssh-ed25519": "ed25519", "ssh-rsa": "rsa"}


def new(place: str) -> int:
    """Make the connectors folder *place*, and the settings if there are
    none."""
    path = Path(place).absolute()
    own = folder()
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        print(f"{path} is there already, and not empty: give a new name.",
              file=sys.stderr)
        return 2
    if Path(os.path.realpath(own)).is_relative_to(os.path.realpath(path)):
        # Its log and its yeses would be new connectors at each test.
        print(f"{own} is the bridge's own folder. The connectors need another "
              "one, and not one that contains it. For example: "
              "bridge new ~/my-connectors", file=sys.stderr)
        return 2
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    given = files(__package__) / "new"
    for name, program in NEW.items():
        made = path / name
        # A package without a dot at the start: installers may leave such out.
        made.write_bytes((given / name.lstrip(".")).read_bytes())
        made.chmod(0o755 if program else 0o644)
    print(f"{path}: connectors for the sample site. Its README.md says how to "
          "make them yours.")
    settings, line = own / "settings.toml", json.dumps(
        str(path), ensure_ascii=False)
    own.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with open(settings, "x", encoding="utf-8") as file:
            file.write((given / "settings.toml").read_text(
                encoding="utf-8").replace("CONNECTORS", line))
    except FileExistsError:
        print(f"{settings} is there already. To use the new folder, write "
              f"there, under [mac]:\n    connectors = {line}")
    else:
        print(f"{settings}: the settings. Look at what is marked CHANGE.")
    return 0


def start(verb: str) -> int:
    """``bridge pair`` or ``bridge serve``, with the settings of this Mac."""
    sys.stdout.reconfigure(errors="backslashreplace")
    path = folder() / "settings.toml"
    try:
        settings = load(path)
    except FileNotFoundError:
        print(f"There is no {path}. Make one with: bridge new FOLDER",
              file=sys.stderr)
        return 2
    except ValueError as error:
        print(f"{path}: {error}", file=sys.stderr)
        return 2
    if not sys.stdin.isatty():
        print("Run this in a Terminal: a person has to say yes.",
              file=sys.stderr)
        return 2
    try:
        return pair(settings) if verb == "pair" else serve(settings)
    except KeyboardInterrupt:
        return 1


def pair(settings: Settings) -> int:
    """Show the key of the machine that answers, and keep it after a yes."""
    machine = machine_of(settings)
    try:
        with tempfile.TemporaryDirectory(dir=settings.folder) as fresh:
            line = machine.key_of(Path(fresh))
    except Failed as failed:
        print(failed, file=sys.stderr)
        return 1
    kind, key = line.split()
    known = machine.key.read_text("ascii").split()[1:] \
        if machine.key.exists() else []
    if known == [kind, key]:
        print(f"{settings.name} is introduced already, with this key.")
    else:
        name = f"/etc/ssh/ssh_host_{_KIND.get(kind, 'ecdsa')}_key.pub"
        look = f"ssh-keygen -lf {name}"
        look = (f"limactl shell --workdir / {settings.name} {look}"
                if settings.way == "lima" else f"ssh {settings.name} {look}")
        print(f"The machine that answers as {settings.name} has this key:\n"
              f"    {fingerprint(key)}\n"
              "Is it yours? Ask the machine itself, in another window:\n"
              f"    {look}")
        if known:
            print("THIS IS ANOTHER KEY than the one you said yes to before. "
                  "That is right only if\nyou made the machine anew.")
        if typed("Type yes if both show the same, anything else for no:"
                 ) != "yes":
            print("Nothing was changed.")
            return 1
        fresh = machine.key.with_suffix(".new")
        fresh.write_text(f"{ALIAS} {kind} {key}\n", encoding="ascii")
        os.replace(fresh, machine.key)
        print("The bridge talks to this machine now, and to no other.")
    try:
        machine.hello()
    except Failed as failed:
        print(f"But {clean(str(failed), 300)}\n"
              + ("It has to, without a password. ssh-copy-id sets that up."
                 if isinstance(failed, Shut) else
                 "Install it there too (README.md, \"In the machine\").")
              + " Then: bridge pair", file=sys.stderr)
        return 1
    return 0


def fingerprint(key: str) -> str:
    """*key* as ``ssh-keygen -l`` shows it."""
    digest = hashlib.sha256(base64.b64decode(key)).digest()
    return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")
