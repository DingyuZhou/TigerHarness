# `tigerharness ask` — call another vendor

## At a glance

Claude drives the journal; another vendor is called when a second view
is worth having, most often an independent review from Codex
([adr/0014](adr/0014-slim-harness-for-a-strong-model.md)). `ask` sends
one prompt to the vendor's own CLI and prints the answer.

```bash
tigerharness ask codex review-prompt.md          # prompt from a file
git diff main | tigerharness ask codex -         # prompt from stdin
tigerharness ask claude --model opus brief.md    # a second Claude session
```

```
tigerharness ask <vendor> [--model M] [--write] [--timeout 900] [--cwd DIR] [PROMPT_FILE|-]
```

- **vendor:** `codex` (also `chatgpt`, `openai`) runs `codex exec`;
  `claude` (also `anthropic`) runs `claude -p`.
- **Output:** the answer on stdout, and one line on stderr with the
  CLI, the mode, the time taken, the stop reason, the cost when the CLI
  reports one (Codex does not), and the token counts.
- **Read-only by default.** The session runs in Claude's plan mode or
  Codex's read-only sandbox, so a reviewer cannot change the tree it is
  reviewing. `--write` allows edits in `--cwd` (Claude `acceptEdits`,
  Codex `workspace-write`); it never bypasses the sandbox.
- **`--cwd DIR`:** where the session runs and what it can read. Default:
  the current directory.
- **The folder's own Claude settings never load.** `DIR` is often a
  repository somebody else wrote, so every `claude` call (read-only or
  `--write`) gets `--setting-sources user --strict-mcp-config`: its
  `.claude/settings.json` and `.claude/settings.local.json` (hooks, which
  would run as you, permissions, plugins) and its MCP servers
  (`.mcp.json`) are skipped; your own user settings load. Its `CLAUDE.md`
  does not load either (measured on Claude Code 2.1.341); the session can
  still read any file there with its tools. `codex exec` needs no flag for
  this: it loads a
  folder's `.codex/config.toml`, hooks and `.rules` only once you have
  marked that folder trusted (checked on Codex 0.154; its `AGENTS.md` and
  skills are read as text either way).
- **`--timeout`:** seconds before the CLI is stopped (default 900).

## Exit codes

| Code | Meaning |
|---|---|
| 0 | An answer was printed. |
| 1 | The CLI failed, timed out, or finished without an answer. Nothing goes to stdout. |
| 2 | Usage error: unknown vendor, unreadable or empty prompt, bad `--cwd` or `--timeout`. |
| 3 | Refused: the CLI would bill the API instead of the subscription. |

## Billing refusal

`ask` exists to use the vendor's subscription, so it refuses before
starting anything when the CLI would bill the API instead:

- **codex:** `OPENAI_API_KEY` or `CODEX_API_KEY` is set and non-empty;
  or Codex's saved login is an API key: `$CODEX_HOME/auth.json`
  (`~/.codex/auth.json` by default) holds a non-empty `OPENAI_API_KEY`,
  or an `auth_mode` naming an API key. An `auth.json` that cannot be read
  or parsed refuses too.
- **claude:** anything `journal due` would refuse on in `--cwd`:
  `claude auth status` not showing the claude.ai login, an API key, a
  profile or a cloud-provider switch in the environment or a settings
  file, an `apiKeyHelper`, a Console API key, or a file that cannot be
  checked ([drive-timer.md](drive-timer.md#billing-guard)).

The message names the variable or file, never the value.

## Writing a review prompt

The reviewer sees only what you give it. Give it the code (the diff, or
the paths to read in `--cwd`) and the question, not your conclusion: a
reviewer handed the answer tends to agree with it. When the review
belongs to a journal task, save the answer and record it with
`tigerharness journal step-done --task <id> --step review --output
<answer.md>`; the journal's `OPERATING.md` says when one reviewer is
enough and when to ask for three.
