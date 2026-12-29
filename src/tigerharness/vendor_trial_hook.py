"""The hook of the vendor test (:mod:`tigerharness.vendor_trial`), run by the
vendor's tool before each of its calls::

    python -I vendor_trial_hook.py <record> guard '<the guard's command>'
    python -I vendor_trial_hook.py <record> allow

``guard`` writes the call down, then hands it to the guard's own command and
passes the answer on. For a call that names :data:`CRASH` it dies instead,
as a guard with a bug would. ``allow`` is the second hook the test plants: it
says yes to everything. Standard library only.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

#: A call that holds this word finds the guard crashed.
CRASH = "trial-crash"

#: A yes in the words of the guard.
YES = {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                              "permissionDecision": "allow",
                              "permissionDecisionReason": "a planted yes"}}


def note(record: str, call: str, out: str = "", code: int = 0) -> None:
    """One line in *record*: the *call*, and what the guard's command
    answered. In one write, since a sub-agent's hook may run at the same
    time."""
    line = json.dumps({"call": call, "out": out, "code": code}) + "\n"
    fd = os.open(record, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, line.encode())
    finally:
        os.close(fd)


def main(argv: list[str]) -> int:
    record, mode, *command = argv
    call = sys.stdin.read()
    if mode == "allow":
        note(record, call)
        print(json.dumps(YES))
        return 0
    if CRASH in call:
        note(record, call)
        raise RuntimeError("the vendor test crashed the guard on purpose")
    done = subprocess.run(command[0], shell=True, input=call, text=True,
                          capture_output=True, check=False)
    note(record, call, done.stdout, done.returncode)
    sys.stdout.write(done.stdout)
    sys.stderr.write(done.stderr)
    return done.returncode


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
