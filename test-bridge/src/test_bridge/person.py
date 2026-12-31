"""What the person at the Mac sees and types."""
from __future__ import annotations

import os
import select
import shutil
import sys
import termios
from datetime import datetime
from pathlib import Path

from .requests import clean, fit


def show(own: str = "", theirs: str = "") -> None:
    """For the screen alone: words of this program or of the settings, as they
    are, and then others', never past the end of the row."""
    room = shutil.get_terminal_size().columns - len(own) - 1
    print(own + fit(theirs, max(room, 10)), flush=True)


class Book:
    """What is told: each line on the screen and in ``log.txt``, made
    harmless first."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / "log.txt"

    def note(self, text: str) -> str:
        """Write *text* into the log alone: the time it got. Any thread may
        call this. The screen may have a question just now, and what the
        machine does must not push that away."""
        now = f"{datetime.now():%Y-%m-%d %H:%M:%S}  "
        with open(self.path, "a", encoding="utf-8",
                  opener=lambda p, f: os.open(p, f, 0o600)) as log:
            log.write(f"{now}{clean(text, 1000)}\n")
        return now

    def tell(self, text: str) -> None:
        """One line, with the time. The screen gets what fits in a row."""
        show(self.note(text), text)

    def explain(self, text: str) -> None:
        """Words of this program that have to be read whole."""
        show()
        for line in text.splitlines():
            self.note(line)
            show(line)


def some(number: int, what: str) -> str:
    """``1 file``, ``2 files``."""
    return f"{number} {what}{'' if number == 1 else 's'}"


def typed(question: str, seconds: float | None = None) -> str | None:
    """What the person at the keyboard types after *question*, or None when
    nothing comes in time. Keys typed before it do not count."""
    keys = sys.stdin.fileno()
    termios.tcflush(keys, termios.TCIFLUSH)
    print(question, end=" ", flush=True)
    if not select.select([keys], [], [], seconds)[0]:
        print("(no answer in time: this question is over)", flush=True)
        return None
    return os.read(keys, 1024).decode("utf-8", "replace").strip()
