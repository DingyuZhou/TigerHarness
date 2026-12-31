#!/usr/bin/env python3
"""Invented customers for the database at PATH: ``python3 fill.py PATH`` makes
it, with six, and ``python3 fill.py PATH 20`` puts twenty more into it."""
from __future__ import annotations

import contextlib
import os
import random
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


FIRST = "Gerda Hugo Ilka Jaro Kaja Lorin Mira Nils Oda Piet".split()
LAST = "Pinfold Quarrow Rushmere Selwick Tarnby Umberfield Vexley".split()


def more(number: int) -> list[tuple[str, str, str, str]]:
    """*number* customers, by chance."""
    made = []
    for _ in range(number):
        first, last = random.choice(FIRST), random.choice(LAST)
        made.append((f"{first} {last}", f"{first}.{last}@example.com".lower(),
                     random.choice(CUSTOMERS)[2],
                     f"{random.randint(2019, 2025)}-{random.randint(1, 12):02}"))
    return made


def main() -> int:
    """Make it, or fill it."""
    if len(sys.argv) not in (2, 3):
        print("usage: fill.py PATH [HOW_MANY]", file=sys.stderr)
        return 2
    path, there = sys.argv[1], os.path.exists(sys.argv[1])
    if there == (len(sys.argv) == 2):
        print(f"{path} is there already." if there else
              f"There is no {path}: make it first, without a number.",
              file=sys.stderr)
        return 1
    new = more(int(sys.argv[2])) if there else CUSTOMERS
    with contextlib.closing(sqlite3.connect(path)) as db, db:
        if not there:
            db.execute("CREATE TABLE customers (id INTEGER PRIMARY KEY, "
                       "name TEXT NOT NULL, email TEXT NOT NULL, "
                       "city TEXT NOT NULL, since TEXT NOT NULL)")
        db.executemany("INSERT INTO customers (name, email, city, since) "
                       "VALUES (?, ?, ?, ?)", new)
    print(f"{len(new)} invented customers")
    return 0


if __name__ == "__main__":
    sys.exit(main())
