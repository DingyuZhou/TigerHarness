"""The plugin that puts the guard into an opencode session: the only way
opencode takes a hook. It runs the guard's program (``guard.py``) before every
tool call, and decides nothing: only the program's own yes, in words, lets a
call run.

``guard`` is the program, as a shell command. With ``job``, for a session that
nobody watches, every tool asks for permission first (``job.py``), and the
plugin gives it to the calls the guard let through. So where the plugin is
missing or did not load, no tool runs.

opencode wants it as a file in a folder of its own. :func:`folder` writes it
where the guard refuses a session's edits, and mends it if somebody did.
"""
# no logger: what it calls logs, and raises to its caller.
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from tigerharness.vendors import guard as hook

NAME = "opencode-plugin"
#: The last part of the folder's path, by which `setup.py` knows our plugin.
TAIL = f"/tigerharness/{NAME}"

TEXT = """\
// Written by TigerHarness (vendors/opencode/plugin.py). Do not edit it.
import { spawn } from "node:child_process"

// The program gives up by itself after 10 seconds, with a no.
const LIMIT_MS = 20000
const BROKEN =
  "Hard limit: the guard did not finish, so this call does not run. If every " +
  "call says so, stop, and tell the person who runs this team that its guard is broken."

function judged(guard, call) {
  return new Promise((pass, stop) => {
    const program = spawn("/bin/sh", ["-c", guard], {
      detached: true,
      stdio: ["pipe", "pipe", "ignore"],
    })
    let said = ""
    const late = setTimeout(() => {
      stop(new Error(BROKEN))
      try {
        process.kill(-program.pid, "SIGKILL")
      } catch {}
    }, LIMIT_MS)
    program.on("error", () => {
      clearTimeout(late)
      stop(new Error(BROKEN))
    })
    program.on("close", (code) => {
      clearTimeout(late)
      let answer
      try {
        answer = JSON.parse(said)
      } catch {}
      if (code === 0 && answer?.allow === true) pass()
      else stop(new Error(typeof answer?.why === "string" ? answer.why : BROKEN))
    })
    program.stdout.setEncoding("utf8")
    program.stdout.on("data", (text) => (said += text))
    program.stdin.on("error", () => {})
    program.stdin.end(JSON.stringify(call))
  })
}

export default {
  id: "tigerharness-guard",
  async setup(ctx) {
    const { guard, job } = ctx.options
    const passed = new Set()
    const key = (session, message, id) => JSON.stringify([session, message, id])

    await ctx.tool.hook("execute.before", async (event) => {
      const session = await ctx.session.get({ sessionID: event.sessionID })
      await judged(guard, {
        session: event.sessionID,
        parent: session.parentID ?? null,
        folder: session.location.directory,
        tool: event.tool,
        input: event.input,
      })
      passed.add(key(event.sessionID, event.messageID, event.id))
    })

    await ctx.permission.hook("evaluate", (ask) => {
      const from = ask.source
      if (job === true && ask.effect === "ask" && from?.type === "tool" &&
          passed.has(key(ask.sessionID, from.messageID, from.id)))
        ask.effect = "allow"
    })
  },
}
"""


def folder() -> Path:
    """The plugin's folder, with the plugin in it."""
    path = real(hook.marks().parent / NAME)
    file = path / "index.js"
    try:
        if not file.is_symlink() and file.read_text("utf-8") == TEXT:
            return path  # a session that runs would load a new one anew
    except (OSError, ValueError):
        pass
    fd, new = tempfile.mkstemp(dir=path)
    with open(fd, "w", encoding="utf-8") as fh:
        fh.write(TEXT)
    os.replace(new, file)
    return path


def real(path: Path) -> Path:
    """The folder *path*, made if need be, and never a link to another."""
    if path.is_symlink():
        path.unlink()
    path.mkdir(parents=True, exist_ok=True)
    return path
