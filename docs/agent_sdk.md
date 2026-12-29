# agent_sdk

Backend-agnostic agent SDK. One declarative config and one backend
interface, so caller code stays identical when you swap the runtime
underneath it (a `claude -p` subprocess or a `codex exec` subprocess, by
changing a single string). Both are subscription-billed CLIs. The API-key
SDK backends (`anthropic_sdk` over `claude-agent-sdk`, and the
`openai_sdk` stub) were removed in
[ADR 0014](adr/0014-slim-harness-for-a-strong-model.md).

`tigerharness ask` runs its agents through it; the drive timer does not
(a drive is a plain `claude -p` command).

## Concept

Two ideas carry the whole design:

- **`AgentConfig`** — a declarative, backend-neutral description of an
  agent (name, instructions, model, tools, limits). Anything a specific
  backend needs that doesn't generalize lives in the free-form
  `extra` dict.
- **`AgentBackend`** — a `Protocol` every concrete runtime implements.
  Caller code depends on the Protocol, never on a concrete backend.

The interface is defined in `agent_sdk/types.py`, which is the single
source of truth — everything you import from `agent_sdk` ultimately
comes from there.

```python
from tigerharness.agent_sdk import get_backend, AgentConfig

backend = get_backend("claude_p")              # swap this string to switch runtimes
cfg = AgentConfig(name="qa", instructions="Be concise.")
result = await backend.run(cfg, "What is 2 + 2?")
print(result.final_output)
```

## Runtime selection

Backends are looked up from a name registry (`agent_sdk/factory.py`):

| Function | Purpose |
|---|---|
| `get_backend(name="claude_p", **kwargs)` | Instantiate a backend by name; backend-specific `kwargs` are forwarded to its constructor. Raises `AgentSDKError` on an unknown name. |
| `register_backend(name, factory)` | Register your own backend factory (overwrites an existing name). |
| `list_backends()` | Names of all registered backends. |

Built-in registrations:

| Name | Backend | Availability |
|---|---|---|
| `claude_p` | `ClaudePBackend` — spawns `claude -p` as a subprocess | Always registered; requires the Claude Code CLI on `PATH`. |
| `codex_exec` | `CodexExecBackend` — spawns `codex exec --json` as a subprocess (OpenAI's Codex CLI, ChatGPT-subscription billed) | Always registered; requires the Codex CLI (`codex`) on `PATH`, signed in via `codex login`. |

Each comes from its vendor's adapter ([vendors.md](vendors.md)), which is
loaded when you ask for the backend, so the SDK never pays the import cost
(or fails to import) for one you aren't using. Register your own the same
way:

```python
from tigerharness.agent_sdk import register_backend, get_backend

register_backend("mine", lambda **kw: MyBackend(**kw))
backend = get_backend("mine")
```

## Core API contract

`AgentBackend` (in `types.py`) has three methods:

- **`async run(config, prompt, *, session=None, approval=None) -> RunResult`**
  — run to completion and return the result.
- **`run_stream(config, prompt, *, session=None, approval=None) -> StreamHandle`**
  — stream `Event`s as they happen. The handle is an async iterator that
  also exposes the final `result`. **Cleanup contract:** callers must
  either fully consume the iterator, call `cancel()`, or use it as an
  `async with` context manager — otherwise backend resources
  (subprocesses, sockets) may linger. Reading `.result` before the
  stream is fully consumed raises `StreamNotConsumedError`.
- **`async open_session(*, resume_id=None) -> Session`** — open a
  multi-turn session. A `Session` is **opaque and non-portable**: a
  session opened by one backend can only be passed back to that same
  backend.

`prompt` is either a `str` or a `list[InputMessage]`.

Key data types (all dataclasses in `types.py`):

- **`AgentConfig`** — `name`, `instructions`, `model`, `tools`
  (`list[ToolSpec]`), `builtin_tools` (`list[BuiltinTool]`),
  `output_schema`, `max_turns`, `temperature`, and the backend-specific
  `extra` dict.
- **`RunResult`** — `final_output`, `transcript`
  (`list[NormalizedMessage]`), `stop_reason`, `usage`, `cost_usd`, and
  `raw` (a backend-native escape hatch).
- **`StopReason`** — one of `end_turn`, `max_turns`, `max_budget`,
  `tool_denied`, `interrupted`, `refusal`, `error`.
- **`Event`** (streamed) — a union of `RunStart`, `TextDelta`,
  `MessageComplete`, `ToolCall`, `ToolResult`, `Thinking`,
  `AgentChanged`, `ErrorEvent`, `RunDone`. `ErrorEvent` is a warning
  unless its `fatal` is true; then `RunDone(stop_reason="error")` follows.
- **Tools** — `ToolSpec` (user-defined: `name`, `description`,
  `input_schema`, async `handler`, `needs_approval`) and `BuiltinTool`
  (provider-hosted, e.g. `BuiltinTool("Bash")`, mapped to each backend's
  native object).
- **Approval / human-in-the-loop** — pass an `ApprovalCallback`
  (`ApprovalRequest -> ApprovalDecision`) to `run`/`run_stream` to gate
  tool calls; `ApprovalDecision` can `allow`, supply a `reason`, or
  override the tool's `updated_input`.

## Per-backend configuration

Backend-specific knobs go in `AgentConfig.extra` (and a few in the
backend constructor). For `claude_p` (`vendors/claude/claude_p.py`):

- Constructor: `get_backend("claude_p", cli="claude", env=None, cwd=None)` — `cli`
  defaults to `"claude"` and is resolved via `shutil.which`; the backend
  raises `CLIError` if it isn't found on `PATH`.
- `cfg.extra` keys: `permission_mode`
  (`default` / `acceptEdits` / `plan` / `bypassPermissions` / `dontAsk`),
  `add_dirs`, `disallowed_tools`, `env` (extra environment variables), `settings` (path to a `--settings` file),
  `max_budget_usd`, and `cli_args` (a free-form `{flag: value}` escape
  hatch passed straight through to the CLI).

Because `claude_p` shells out, the Claude Code CLI must be on `PATH`. A
systemd user unit's own `PATH` is only `/usr/bin:/bin`, so a service that
uses this must set one.

For `codex_exec` (`vendors/codex/codex_exec.py`) — the same shape,
so a config written for `claude_p` runs unchanged:

- Constructor: `get_backend("codex_exec", cli="codex", env=None, cwd=None)`;
  `cli` is resolved via `shutil.which` and a missing binary raises
  `CLIError`.
- Each call is `codex exec --json --skip-git-repo-check … -` with the
  prompt on stdin; a session with an id becomes `codex exec resume <id>`.
  The id comes from Codex's `thread.started` event, and Codex's `item.*`
  events (`agent_message`, `reasoning`, `command_execution`,
  `file_change`, `mcp_tool_call`, `web_search`) map onto the same
  `Event` union `claude_p` emits.
- `AgentConfig.instructions` is passed as Codex's `developer_instructions`
  config override (`-c developer_instructions=<TOML string>`), layered
  over Codex's own base instructions — the role `--system-prompt` plays
  for `claude -p`. `AgentConfig.model` → `-m`.
- `cfg.extra["permission_mode"]` keeps the Claude Code vocabulary:
  `bypassPermissions` / `dontAsk` → `--dangerously-bypass-approvals-and-sandbox`,
  `acceptEdits` → `workspace-write` sandbox, `plan` → `read-only`
  sandbox, `default` → Codex's own `exec` defaults. `add_dirs` → `--add-dir`
  (new sessions only), `cli_args` and `env` behave as for `claude_p`.
- Every call, in every mode, new or resumed, ends with `--disable apps
  --disable connectors --disable image_generation -c
  'web_search="disabled"' --strict-config` before the prompt's `-`: no
  ChatGPT account apps (GitHub writes, deploys; `connectors` is their old
  name), no image generation, no web tool, and a Codex that does not know
  a setting refuses to start instead of ignoring it. They come after
  `cli_args`, because of two `-c` Codex takes the later, and nothing turns
  them back on. MCP servers named in Codex's own config, or carried by a
  plugin, still load ([ask.md](ask.md) has why).
- Knobs Codex has no per-run flag for are **logged (at DEBUG) and
  ignored**, never raised: `max_turns`, `max_budget_usd`, `disallowed_tools`, `settings`,
  `builtin_tools`. `cost_usd` is always `None` (Codex reports tokens, and
  the spend is the ChatGPT subscription).
- `output_schema` → `--output-schema <tempfile>` (new sessions only); the
  final message is then parsed as JSON.

## Choosing a backend per persona (model vendors)

`tigerharness.vendors` maps a human-facing **vendor** name to a backend
(`claude` to `claude_p`, `chatgpt` to `codex_exec`), and
`resolve_model_policy(<team folder>, "<persona>").vendor` reads the vendor
a persona declares in the team's `configs/personas.yaml`:

```yaml
default_vendor: claude        # team default: claude | chatgpt

personas:
  - name: Rukawa
    vendor: chatgpt           # this persona's override (optional)
```

A persona inherits the team's vendor when it names none.

In tigerharness itself the persona's vendor says whose tool works its tasks
([A teammate on another vendor](drive-timer.md#a-teammate-on-another-vendor));
`tigerharness ask` takes the vendor as its argument. Your own code that starts
agents can read it the same way. The roster
names no model since 0.7: a persona's model is the `model:` line of its
agent file
([native-personas.md](native-personas.md#which-model-a-persona-uses)),
and `ask --model` picks one for a single call. Design and the known
limits: [adr/0011](adr/0011-model-vendors-per-persona.md) (written when
the roster still carried a model).

## Error and retry model

Exception hierarchy (`agent_sdk/errors.py`):

| Exception | Raised when |
|---|---|
| `AgentSDKError` | Base class for every SDK error. |
| `BackendNotImplementedError` | A backend doesn't support a requested feature. |
| `StreamNotConsumedError` | `.result` is read before the stream is fully iterated. |
| `ToolApprovalDenied` | A tool call is denied and the backend signals a terminal denial. |
| `CLIError` | The vendor's CLI is not on `PATH`. A CLI that runs and exits non-zero raises nothing: check `RunResult.stop_reason` for `"error"`. |

The SDK ships a retry helper, `run_with_retry` (`agent_sdk/retry.py`):

```python
from tigerharness.agent_sdk import get_backend, run_with_retry

backend = get_backend("claude_p")
result = await run_with_retry(backend, cfg, prompt, session=session,
                              max_attempts=3, base_delay_s=1.0, label="job-42")
```

- Up to `max_attempts` tries (default 3) with exponential backoff
  (`base_delay_s * 2**(n-1)`: 1 s before attempt 2, 2 s before attempt 3
  — ≤ ~3 s of pure wait on the default schedule).
- **Retries every exception.** The last one is re-raised when all attempts
  fail. A CLI that exits non-zero is not an exception, so it is not
  retried: check `result.stop_reason`.
- `asyncio.CancelledError` propagates immediately (never retried), so a
  caller's cancel isn't swallowed by a backoff sleep.
- Each retry boundary is logged so an operator can see how many attempts
  a call took and why it retried.

## See also

- `src/tigerharness/agent_sdk/README.md` — quick start and the limits of
  each backend.
- [`ask.md`](ask.md) — the consumer of this SDK.
