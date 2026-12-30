"""``bridge``: the same command on the Mac and in the virtual machine."""
from __future__ import annotations

import argparse
import sys


def main(words: list[str] | None = None) -> int:
    """0 done, 1 it did not work, 2 a wrong command line or settings; ``ask``
    has 3 as well."""
    words = sys.argv[1:] if words is None else words
    # Each side loads what it needs, no more.
    if words[:1] == ["hand"]:
        from . import hand
        return hand.main(words[1:])
    if words[:1] == ["ask"]:
        from . import ask
        return ask.main(words[1:])
    parser = argparse.ArgumentParser(
        prog="bridge", description="Lets a virtual machine test a website in "
        "the browser of the Mac it runs on.")
    verbs = parser.add_subparsers(dest="do", required=True, metavar="COMMAND")
    new = verbs.add_parser(
        "new", help="on the Mac: make a folder of connectors that works at "
                    "once with the sample site, and the settings")
    new.add_argument("folder", help="a new one")
    verbs.add_parser("pair", help="on the Mac: introduce the machine, once")
    verbs.add_parser("serve", help="on the Mac: answer the machine, until "
                                   "Ctrl-C")
    verbs.add_parser("ask", help="in the machine: ask for a test and for its "
                                 "steps (bridge ask --help)")
    given = parser.parse_args(words)
    from . import mac
    return mac.new(given.folder) if given.do == "new" else mac.start(given.do)
