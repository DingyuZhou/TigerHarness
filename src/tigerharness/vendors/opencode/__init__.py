"""opencode's adapter: a team on a ChatGPT plan, through opencode 2.

**May it?** Read on 2026-12-26:

- opencode's terms (https://opencode.ai/legal/terms-of-service) are about its
  website and its hosted models. For those they ban "processes that run or are
  activated while you are not logged into the Services", so a job here never
  uses one: only the provider ``openai``.
- OpenAI names OpenCode under "Open-source integrations" of a ChatGPT login
  (https://learn.chatgpt.com/docs/sign-in-with-chatgpt) and says nothing there
  on unattended use. For its own Codex it calls API keys "the recommended
  default for automation" (https://learn.chatgpt.com/docs/auth). So it is
  **not clear**: ask OpenAI before a team relies on it.
- Neither page gives a number of jobs at once. The login is one that is
  renewed in place, so jobs run one at a time here (``login``).
"""
# no logger: what it calls logs, and raises to its caller.
from __future__ import annotations

import shutil

from tigerharness.vendors.answers import (
    Adapter, Drive, Found, Guard, Sessions, Setup, Trial, found, later,
)


def _find() -> Found | None:
    return found(shutil.which("opencode"))


ADAPTER = Adapter(
    name="opencode",
    title="opencode",
    plan="ChatGPT",
    find=_find,
    billing=later(f"{__name__}.login", "billing"),
    login=later(f"{__name__}.login", "file"),
    command=Drive(called="opencode run",
                  words=later(f"{__name__}.job", "words"),
                  start=later(f"{__name__}.job", "start"),
                  read=later(f"{__name__}.job", "read"),
                  program=later(f"{__name__}.job", "program"),
                  guard_lacks=later(f"{__name__}.job", "guard_lacks"),
                  takes=later(f"{__name__}.job", "takes")),
    ready=later(f"{__name__}.job", "ready"),
    ended=later(f"{__name__}.job", "ended"),
    events=later(f"{__name__}.job", "events"),
    session=Sessions(of=later(f"{__name__}.session", "session"),
                     id=later(f"{__name__}.session", "session_id")),
    guard=Guard(calls=later(f"{__name__}.guard", "calls"),
                answer=later(f"{__name__}.guard", "answer")),
    guard_seen=later(f"{__name__}.guard", "guard_seen"),
    setup=Setup(create=later(f"{__name__}.setup", "create"),
                refresh=later(f"{__name__}.setup", "refresh"),
                memory=later(f"{__name__}.setup", "memory"),
                loads=later(f"{__name__}.setup", "loads"),
                hears_stop=later(f"{__name__}.setup", "hears_stop"),
                agent_note=later(f"{__name__}.setup", "agent_note"),
                leftovers=later(f"{__name__}.setup", "leftovers")),
    trial=Trial(uses="about as much of the ChatGPT plan as a short chat",
                start=later(f"{__name__}.trial", "start"),
                plant=later(f"{__name__}.trial", "plant")),
)
