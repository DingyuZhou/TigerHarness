#!/usr/bin/env python3
"""A small list of customers, to have something to test.

``SITE_DATABASE`` says where its SQLite file is; ``fill.py`` makes one. It
serves http://localhost:3000 (or ``--port``), to this computer alone.
"""
from __future__ import annotations

import argparse
import contextlib
import html
import json
import os
import re
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIELDS = ("name", "email", "city", "since")
FILES = {"/page.css": "text/css", "/page.js": "text/javascript"}
MONTHS = ("January February March April May June July August September "
          "October November December").split()

PAGE = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<title>Customers</title>
<link rel="stylesheet" href="/page.css">
<h1>Customers</h1>
<p><button id="export-list">Export list</button></p>
<table>
<thead><tr><th>Name<th>Email<th>City<th>Customer since<th></thead>
<tbody id="rows">{rows}</tbody>
</table>
<h2 id="form-title">Add a customer</h2>
<form id="form">
<input type="hidden" name="id">
<label>Name <input name="name" required maxlength="80"></label>
<label>Email <input name="email" required maxlength="80"></label>
<label>City <input name="city" required maxlength="80"></label>
<label>Customer since <input name="since" type="month" required></label>
<button id="save">Save</button>
</form>
<p id="message" role="status"></p>
<script src="/page.js"></script>
</html>
"""


def database() -> sqlite3.Connection:
    """The database the environment names. It has to be there."""
    path = os.environ["SITE_DATABASE"]
    return sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=rw",
                           uri=True)


def rows() -> str:
    """The table's rows, as HTML."""
    with contextlib.closing(database()) as db:
        found = db.execute("SELECT id, name, email, city, since "
                           "FROM customers ORDER BY name").fetchall()
    lines = []
    for number, *values in found:
        name, email, city, since = (html.escape(x) for x in values)
        year, month = since.split("-")
        lines.append(
            f'<tr data-id="{number}" data-since="{since}"><td>{name}<td>{email}'
            f"<td>{city}<td>{MONTHS[int(month) - 1]} {year}"
            f'<td><button class="edit" aria-label="Edit {name}">Edit</button> '
            f'<button class="delete" aria-label="Delete {name}">Delete</button>')
    return "\n".join(lines)


def checked(given: object) -> list[str]:
    """The four fields of a customer; `ValueError` says what is wrong."""
    if not isinstance(given, dict):
        raise ValueError("That is not a customer.")
    values = [str(given.get(field, "")).strip() for field in FIELDS]
    for field, value in zip(FIELDS, values):
        if not 0 < len(value) <= 80:
            raise ValueError(f"The {field} needs 1 to 80 characters.")
    if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", values[3]):
        raise ValueError("Customer since needs a month.")
    return values


class Handler(BaseHTTPRequestHandler):
    """The page, its two files, and the customers as JSON."""

    def _send(self, code: int, kind: str, body: str) -> None:
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        """Show something."""
        path = self.path.partition("?")[0]
        if path in ("/", "/customers"):
            self._send(200, "text/html", PAGE.format(rows=rows()))
        elif path == "/customers/rows":
            self._send(200, "text/html", rows())
        elif path in FILES:
            self._send(200, FILES[path], (HERE / path[1:]).read_text())
        else:
            self._send(404, "text/plain", "There is no such page.")

    def _change(self, sql: str, *, fields: bool = True,
                number: bool = True) -> None:
        """Run *sql* on the *fields* sent, then on the *number* in the path."""
        # Another website cannot send this kind without asking first.
        if self.headers.get("Content-Type") != "application/json":
            self._send(415, "text/plain", "Send JSON.")
            return
        size = int(self.headers.get("Content-Length") or 0)
        try:
            if size > 10_000:
                raise ValueError("That is too long.")
            sent = self.rfile.read(size)
            values = checked(json.loads(sent)) if fields else []
        except ValueError as error:
            self._send(400, "text/plain", str(error))
            return
        if number:
            values.append(self.path.rpartition("/")[2])
        with contextlib.closing(database()) as db, db:
            found = db.execute(sql, values).rowcount
        self._send(200 if found else 404, "text/plain",
                   "Saved." if found else "There is no such customer.")

    def do_POST(self) -> None:
        """Add a customer."""
        self._change("INSERT INTO customers (name, email, city, since) "
                     "VALUES (?, ?, ?, ?)", number=False)

    def do_PUT(self) -> None:
        """Change a customer."""
        self._change("UPDATE customers SET name = ?, email = ?, city = ?, "
                     "since = ? WHERE id = ?")

    def do_DELETE(self) -> None:
        """Delete a customer."""
        __import__("time").sleep(1)  # TEMPORARY (issue #174)
        self._change("DELETE FROM customers WHERE id = ?", fields=False)


def main() -> int:
    """Serve until stopped."""
    parser = argparse.ArgumentParser(description="A small list of customers.")
    parser.add_argument("--port", type=int, default=3000)
    port = parser.parse_args().port
    try:
        rows()
    except KeyError:
        print("Set SITE_DATABASE to the database's path.", file=sys.stderr)
        return 2
    except sqlite3.Error as error:
        print(f"{os.environ['SITE_DATABASE']}: {error}. Make it with fill.py.",
              file=sys.stderr)
        return 2
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        print(f"http://localhost:{port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    sys.exit(main())
