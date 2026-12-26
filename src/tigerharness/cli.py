"""Top-level CLI entry point for tigerharness.

Dispatches to sub-package CLIs:
    tigerharness journal <subcommand>
    tigerharness remote-control <subcommand>
    tigerharness drive-timer <subcommand>
    tigerharness worker <subcommand>
    tigerharness units
    tigerharness schedule <subcommand>
    tigerharness ask <vendor> [PROMPT_FILE|-]
    tigerharness notify text|file ...
    tigerharness memory export ...
    tigerharness helper <subcommand>
    tigerharness helpers <subcommand>
    tigerharness report [FILE]

``notify`` is the stable spelling the skills teach: a drive started by the
drive timer runs with the unit's PATH, where the ``tigerharness`` script
resolves but a bare ``python`` may not have this package. The module path
(``python -m tigerharness.slack_bridge.notify``) keeps working for the
services that call it. The ``slack-bridge`` / ``sb`` command went with the
inbound bridge (ADR 0014, phase 5); its ``text`` / ``file`` forms are
``notify``'s. ``tiger-memory`` / ``tm`` went with tiger-memory (phase
6); ``memory export`` moves an old store into a native notebook.
``helper`` is a second computer's side of ADR 0015: it takes work orders
from GitHub issues. ``helpers`` is the lead's side: the helpers it knows,
the orders it sends them, and what comes back. ``report`` hands a
report on tigerharness itself to the team on this computer that takes them, or
makes it ready for a person to post.
"""

from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    from tigerharness._logging import configure_cli_logging
    args = argv if argv is not None else sys.argv[1:]
    if args[:1] != ["notify"]:  # it sets its own default, INFO
        configure_cli_logging()

    if not args:
        _usage()
        return 0

    cmd = args[0]
    rest = args[1:]

    if cmd == "init":
        from .init import main as init_main
        return init_main(rest)
    elif cmd == "dismiss":
        from .dismiss import main as dismiss_main
        return dismiss_main(rest)
    elif cmd in ("journal", "j"):
        from .journal.cli import main as journal_main
        return journal_main(rest)
    elif cmd in ("remote-control", "remote_control", "rc"):
        from .remote_control import main as rc_main
        return rc_main(rest)
    elif cmd == "worker":
        from .worker import main as worker_main
        return worker_main(rest)
    elif cmd in ("drive-timer", "drive_timer", "dt"):
        from .drive_timer import main as dt_main
        return dt_main(rest)
    elif cmd == "units":
        from .units import main as units_main
        return units_main(rest)
    elif cmd == "schedule":
        from .schedule import main as schedule_main
        return schedule_main(rest)
    elif cmd == "ask":
        from .ask import main as ask_main
        return ask_main(rest)
    elif cmd == "vendor":
        from .vendor_trial import main as vendor_main
        return vendor_main(rest)
    elif cmd == "notify":
        from .slack_bridge.notify import main as notify_main
        return notify_main(rest)
    elif cmd == "memory":
        from .memory_export import main as memory_main
        return memory_main(rest)
    elif cmd == "helper":
        from .helpers.helper import main as helper_main
        return helper_main(rest)
    elif cmd == "helpers":
        from .helpers.lead import main as lead_main
        return lead_main(rest)
    elif cmd == "report":
        from .report import main as report_main
        return report_main(rest)
    elif cmd in ("--help", "-h", "help"):
        _usage()
        return 0
    elif cmd in ("--version", "-V"):
        from . import __version__
        print(f"tigerharness {__version__}")
        return 0
    else:
        print(f"unknown command: {cmd}", file=sys.stderr)
        _usage()
        return 2


def _usage() -> None:
    print("tigerharness -- vendor-agnostic agent harness")
    print()
    print("Sub-commands:")
    print("  init               Set up a team folder, or add a persona to one")
    print("  dismiss            Remove a team or a persona (asks first)")
    print("  journal (j)        The team's task queue")
    print("  remote-control (rc) Always-on Remote Control server per team")
    print("  drive-timer (dt)   Work the queue unattended (systemd timers)")
    print("  worker             The team's worker server (Remote Control, by hand)")
    print("  units              Every timer and service that works in a team's folder")
    print("  schedule           Tasks that repeat: queue the same brief every week, say")
    print("  ask                One prompt to another vendor's AI; answer on stdout")
    print("  vendor             The AI vendors, and a test of what one's tool can do")
    print("  notify             A Slack message or file: a DM, or --log to the team's channel")
    print("  memory export      Copy a 0.6 team's tiger-memory into notebooks")
    print("  helper             Work on the project from another computer, through GitHub")
    print("  helpers            The lead's side: send work orders to helpers, follow them")
    print("  report             A bug in tigerharness, or an idea: to a team here, or GitHub")
    print()
    print("Usage: tigerharness <sub-command> [args...]")
    print("       tigerharness --version")


if __name__ == "__main__":
    sys.exit(main())
