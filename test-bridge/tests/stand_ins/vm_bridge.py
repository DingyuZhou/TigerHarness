"""``bridge`` in the machine, on a computer that plays both the machine and the
Mac. So what is mounted here and where the Mac is come from files of the test:
``vm_bridge.py FOLDER hand take ...``.
"""
from __future__ import annotations

import sys
from pathlib import Path

# No variable of the Mac's comes along to say where it is.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from test_bridge import cli, hand  # noqa: E402

if __name__ == "__main__":
    folder = Path(sys.argv[1])
    hand.MOUNTS, hand.ROUTES = str(folder / "mounts"), str(folder / "routes")
    hand.LIMAS = (folder / "macs").read_text().split()
    # Where its ports open: at an address that is none of the Mac's, or, for
    # one that is forwarded, at the Mac's own.
    hand.HERE = tuple((folder / "ports").read_text().split())
    hand.OPEN = 1
    sys.exit(cli.main(sys.argv[2:]))
