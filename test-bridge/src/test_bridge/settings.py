"""``settings.toml`` on the Mac: which machine, which site, which connectors.

Only a person at the Mac writes there. The folder it is in is the bridge's
own: the machine's key, the yeses and the log are next to it.
"""
from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path
from typing import NamedTuple

from .browser import Browser
from .chrome import Chrome
from .requests import ACTIONS, BRANCH, REMOTE, is_branch
from .safari import Safari

#: The browsers, by their names in the settings and in a request.
BROWSERS: dict[str, type[Browser]] = {"chrome": Chrome, "safari": Safari}


class Settings(NamedTuple):
    """``settings.toml``, checked."""
    folder: Path
    way: str
    name: str
    bridge: str
    vm_folder: str
    repository: str
    branches: list[str]
    site_folder: str
    address: str
    others: list[str]
    connectors: Path
    actions: list[str]
    browsers: list[str]
    programs: dict[str, str]
    window: str
    size: tuple[int, int]
    minutes: int


#: A path in the machine. A shell there reads it, so nothing that one obeys.
_THERE = r"(~/|/)[A-Za-z0-9._/-]+"
_RULES = {
    "vm": {
        "way": r"lima|ssh",
        "name": r"[A-Za-z0-9][A-Za-z0-9._@-]*",
        "bridge": _THERE,
        "folder": _THERE,
    },
    "site": {
        "repository": r"(https://|ssh://|file:///|[A-Za-z0-9._]+@)[!-~]+",
        "branches": None,
        "folder": r"[A-Za-z0-9._-][A-Za-z0-9._/-]*",
        "address": r"http://(localhost|127\.0\.0\.1):[1-9][0-9]{1,4}",
        "others": None,
    },
    "mac": {
        "connectors": r"(~/|/)[^\0]+",
        "actions": None,
        "browser": None,
        "driver": r"/[^\0]+",
        "chrome": r"/[^\0]+",
        "window": r"hidden|shown",
        "size": None,
        "minutes": None,
    },
}
#: What holds for what the file does not say.
_ELSE = {
    "vm": {"bridge": "~/.local/bin/bridge", "folder": "~/test-bridge"},
    "site": {"others": []},
    "mac": {"actions": list(ACTIONS), "browser": ["chrome"],
            "driver": "/usr/bin/safaridriver",
            "chrome": "/Applications/Google Chrome.app/Contents/MacOS/"
                      "Google Chrome",
            "window": "hidden", "size": [1440, 900], "minutes": 30},
}
_OTHER = re.compile(r"(https?://[a-z0-9][a-z0-9.-]*)(:[1-9][0-9]{0,4})?")


def folder() -> Path:
    """The bridge's own folder on the Mac."""
    return Path(os.environ.get("TEST_BRIDGE_FOLDER")
                or os.path.expanduser("~/test-bridge")).absolute()


def _is_port(digits: str) -> bool:
    return int(digits) < 1 << 16


def load(path: Path) -> Settings:
    """The settings in *path*; `ValueError` names what is wrong in it."""
    if re.search(r'["\\%$\n]', str(path.parent)):
        # ssh reads these in the name of a file.
        raise ValueError(f"the folder {path.parent} has a character in its "
                         "name that ssh does not take: use another one")
    with path.open("rb") as file:
        found = tomllib.load(file)
    if set(found) != set(_RULES):
        raise ValueError(f"it needs the tables {', '.join(_RULES)}, no others")
    for table, rules in _RULES.items():
        if isinstance(found[table], dict):
            found[table] = {**_ELSE[table], **found[table]}
        if not isinstance(found[table], dict) \
                or set(found[table]) != set(rules):
            raise ValueError(f"[{table}] needs {', '.join(rules)}, no others")
        for key, rule in rules.items():
            value = found[table][key]
            if rule and not (isinstance(value, str)
                             and re.fullmatch(rule, value)):
                raise ValueError(f"[{table}] {key} is not allowed: {value!r}")
    vm, site, mac = found["vm"], found["site"], found["mac"]
    if not _is_port(site["address"].rpartition(":")[2]):
        raise ValueError("[site] address has no such port: "
                         f"{site['address']!r}")
    if ".." in site["folder"].split("/"):
        raise ValueError("[site] folder must stay in the repository")
    if isinstance(mac["browser"], str):
        mac["browser"] = [mac["browser"]]
    for table, key, fits, why in (
            (site, "branches", lambda x: isinstance(x, str) and is_branch(x),
             "a list of branches, each by its full name. The bridge takes "
             f"names of {BRANCH}"),
            (site, "others", lambda x: isinstance(x, str)
             and (o := _OTHER.fullmatch(x))
             and _is_port((o[2] or ":443")[1:]), "a list of addresses such as "
             "https://fonts.example.com, without a path"),
            (mac, "actions", lambda x: x in (*ACTIONS, REMOTE),
             f"a list of some of {', '.join((*ACTIONS, REMOTE))}"),
            (mac, "browser", lambda x: isinstance(x, str) and x in BROWSERS,
             f"one of {', '.join(BROWSERS)}, or a list of them"),
            (mac, "size", lambda x: type(x) is int and 200 <= x <= 8000,
             "[width, height], each 200 to 8000")):
        value = table[key]
        if not isinstance(value, list) or not all(map(fits, value)) \
                or key in ("branches", "browser") and not value \
                or key == "size" and len(value) != 2:
            raise ValueError(f"{key} is not allowed: {value!r}. It has to be "
                             f"{why}")
    if type(mac["minutes"]) is not int or not 1 <= mac["minutes"] <= 240:
        raise ValueError("[mac] minutes must be 1 to 240")
    return Settings(
        path.parent, vm["way"], vm["name"], vm["bridge"], vm["folder"],
        site["repository"], site["branches"], os.path.normpath(site["folder"]),
        site["address"], [_as_asked(x) for x in site["others"]],
        Path(os.path.expanduser(mac["connectors"])), mac["actions"],
        mac["browser"],
        {"safari": mac["driver"], "chrome": mac["chrome"]}, mac["window"],
        tuple(mac["size"]), mac["minutes"])


def _as_asked(address: str) -> str:
    """*address* as a browser writes it: without the usual port."""
    host, port = _OTHER.fullmatch(address).groups()
    usual = ":443" if host.startswith("https:") else ":80"
    return host + (port if port and port != usual else "")
