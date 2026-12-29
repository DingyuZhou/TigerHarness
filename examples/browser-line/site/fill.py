#!/usr/bin/env python3
"""Make a fresh database of invented customers: ``python3 fill.py PATH``, or
at the path in ``SITE_DATABASE``. One that is there already stays as it is."""
from __future__ import annotations

import contextlib
import os
import sqlite3
import sys

CUSTOMERS = [
    ("Alva Quillfeather", "alva@example.com", "Port Lanner", "2021-03"),
    ("Bodo Marrowick", "bodo@example.com", "Easterfold", "2022-11"),
    ("Cosima Thistlewane", "cosima@example.com", "Port Lanner", "2023-06"),
    ("Dario Pellgrove", "dario@example.com", "Wickmere", "2024-01"),
    ("Edda Sorrelby", "edda@example.com", "Nether Oake", "2024-09"),
    ("Florin Ashgarrow", "florin@example.com", "Easterfold", "2025-02"),
]


def main() -> int:
    """Make it."""
    path = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("SITE_DATABASE")
    if not path:
        print("usage: fill.py PATH", file=sys.stderr)
        return 2
    os.makedirs(os.path.dirname(os.path.abspath(path)), mode=0o700,
                exist_ok=True)
    try:
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except FileExistsError:
        print(f"{path} is there already: delete it first, or give another "
              "path.", file=sys.stderr)
        return 1
    with contextlib.closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE customers (id INTEGER PRIMARY KEY, "
                   "name TEXT NOT NULL, email TEXT NOT NULL, "
                   "city TEXT NOT NULL, since TEXT NOT NULL)")
        db.executemany("INSERT INTO customers (name, email, city, since) "
                       "VALUES (?, ?, ?, ?)", CUSTOMERS)
    print(f"{path}: {len(CUSTOMERS)} invented customers")
    return 0


if __name__ == "__main__":
    sys.exit(main())
