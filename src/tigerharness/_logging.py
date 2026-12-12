"""CLI logging bootstrap — the single home of log-level wiring.

Library modules across tigerharness attach **named loggers only**
(``logging.getLogger("tigerharness.<package>.<module>")``) and never
call ``basicConfig``. Entry points — and only entry points — call
:func:`configure_cli_logging` once, so every CLI shares one parser
for the ``TIGERHARNESS_LOG_LEVEL`` environment variable, one default,
and one format. Every CLI routes through here (the retired Slack bridge
daemon was the one exception).

Destination: stderr (the ``logging`` default). It is one of two places,
and each gets what its reader needs:

- **The system log**, when stderr is a unit's journal (a check or a drive
  of the drive timer): every record, as ``WARNING tigerharness.x.y:
  <message>``, so a line names the module that wrote it.
  ``knowledge/tigerharness-log-map.md`` and ``journalctl`` greps rely on
  it. The same goes for a person who sets ``TIGERHARNESS_LOG_LEVEL``:
  asking for the log gets the log.
- **The console** otherwise: a terminal, or an agent's tool-call output.
  One line per problem, in a user's words: ``warning: <message>``, with no
  logger name, and a record the command also prints in its own words
  (``extra=ALSO_PRINTED``) is left out, since a log line that repeats the
  error printed under it reads as two problems.

``default`` exists because one CLI is special: ``notify`` has always
run at INFO (its basicConfig predates this helper), so it passes
``default="INFO"`` to preserve behavior: its INFO lines are advice to
the person sending (a deprecated setting, a ``--log`` sent as a DM).
Everything else takes the quiet WARNING default and opts in via the env
var.
"""

from __future__ import annotations

import logging
import os
import sys

#: Environment variable read by every tigerharness CLI entry point.
ENV_VAR = "TIGERHARNESS_LOG_LEVEL"

_VALID = {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"}

#: The system log's format: the level, and the logger, which names the file.
LOG_FORMAT = "%(levelname)s %(name)s: %(message)s"

#: ``extra=`` for a log call whose problem the command also prints in its
#: own words: the console shows that printed line alone, and the system log
#: keeps both, as before. ``tests/test_console_lines.py`` fails when a log
#: call is followed by a print to stderr in the same block without it.
ALSO_PRINTED = {"also_printed": True}


def stderr_is_the_log() -> bool:
    """Whether stderr is the system log. systemd names the log's own
    connection, as device and inode, in ``JOURNAL_STREAM``
    (systemd.exec(5)). Everything the unit starts inherits the variable
    (an agent's tool calls in a drive too, whose stderr is a pipe), so it
    alone says nothing."""
    try:
        at = os.fstat(sys.stderr.fileno())
    except (OSError, ValueError, AttributeError):  # closed, or no file
        return False
    return os.environ.get("JOURNAL_STREAM") == f"{at.st_dev}:{at.st_ino}"


def _not_also_printed(record: logging.LogRecord) -> bool:
    return not getattr(record, "also_printed", False)


class _ConsoleFormatter(logging.Formatter):
    """``warning: <message>``: the level in the words of the CLIs' own
    ``error:`` lines, without the logger's name."""

    def __init__(self) -> None:
        super().__init__("%(message)s")

    def format(self, record: logging.LogRecord) -> str:
        return f"{record.levelname.lower()}: {super().format(record)}"


def configure_cli_logging(default: str = "WARNING") -> int:
    """Configure root logging for a CLI entry point.

    Reads ``TIGERHARNESS_LOG_LEVEL`` (case-insensitive; one of
    CRITICAL/ERROR/WARNING/INFO/DEBUG). An unset or unrecognized
    value falls back to *default*. Returns the numeric level applied
    (handy for tests and for callers that branch on verbosity).
    The handler writes the system log's format when stderr is the system
    log or the variable names a level, else the console's (module
    docstring).
    """
    asked = os.environ.get(ENV_VAR, "").strip().upper()
    name = asked if asked in _VALID else default.strip().upper()
    level = getattr(logging, name)
    handler = logging.StreamHandler()
    if asked in _VALID or stderr_is_the_log():
        handler.setFormatter(logging.Formatter(LOG_FORMAT))
    else:
        handler.setFormatter(_ConsoleFormatter())
        handler.addFilter(_not_also_printed)
    logging.basicConfig(level=level, handlers=[handler])
    return level
