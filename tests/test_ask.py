"""``tigerharness ask`` (ADR 0014): one prompt to another vendor's CLI.

No test here starts a real ``codex`` or ``claude``: every run goes through
an injected backend factory, and the tests that check the real backends'
read-only mapping only build their argv.
"""
from __future__ import annotations

import asyncio
import io
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from tigerharness import ask
from tigerharness.agent_sdk import (
    AgentConfig,
    CLIError,
    ErrorEvent,
    MessageComplete,
    RunDone,
    RunResult,
)
from tigerharness.agent_sdk.backends._base import BaseStreamHandle
from tigerharness.agent_sdk.backends.claude_p import ClaudePBackend
from tigerharness.agent_sdk.backends.codex_exec import CodexExecBackend
from tigerharness.cli import main as cli_main
from tigerharness.vendors.claude import ask as claude_ask
from tigerharness.vendors.codex import billing as codex_billing


class _Handle(BaseStreamHandle):
    def __init__(self, events: list[Any], result: RunResult, delay: float):
        super().__init__()
        self._events = events
        self._final = result
        self._delay = delay
        self.cancelled = False
        self._start(self._iter())

    async def _iter(self):
        if self._delay:
            await asyncio.sleep(self._delay)
        for event in self._events:
            yield event
        self._result = self._final

    async def cancel(self, *, after_turn: bool = False) -> None:
        self.cancelled = True


class FakeBackend:
    """Records what ``ask`` asked for and plays back a canned run."""

    def __init__(
        self,
        *,
        output: Any = "LGTM, one nit.",
        stop: str = "end_turn",
        cost: float | None = 0.0123,
        usage: dict | None = None,
        errors: tuple[str, ...] = (),
        delay: float = 0.0,
        raise_on_start: Exception | None = None,
    ) -> None:
        self.output = output
        self.stop = stop
        self.cost = cost
        self.usage = usage if usage is not None else {
            "input_tokens": 120, "output_tokens": 7}
        self.errors = errors
        self.delay = delay
        self.raise_on_start = raise_on_start
        self.calls: list[tuple[AgentConfig, str]] = []
        self.handle: _Handle | None = None

    def run_stream(self, config, prompt, *, session=None, approval=None):
        if self.raise_on_start is not None:
            raise self.raise_on_start
        self.calls.append((config, prompt))
        events: list[Any] = [ErrorEvent(message=m, fatal=True)
                             for m in self.errors]
        events.append(ErrorEvent(message="a warning", fatal=False))
        if isinstance(self.output, str):
            events.append(MessageComplete(text=self.output))
        events.append(RunDone(final_output=self.output,
                              stop_reason=self.stop,  # type: ignore[arg-type]
                              usage=self.usage, cost_usd=self.cost))
        result = RunResult(final_output=self.output, transcript=[],
                           stop_reason=self.stop,  # type: ignore[arg-type]
                           usage=self.usage, cost_usd=self.cost)
        self.handle = _Handle(events, result, self.delay)
        return self.handle

    async def run(self, config, prompt, *, session=None, approval=None):
        raise AssertionError("ask streams; it never calls run()")

    async def open_session(self, *, resume_id=None):  # pragma: no cover
        raise AssertionError("ask is one-shot")


@pytest.fixture
def backend() -> FakeBackend:
    return FakeBackend()


@pytest.fixture
def factory(backend: FakeBackend):
    seen: list[tuple[str, str]] = []

    def make(name: str, cwd: str) -> FakeBackend:
        seen.append((name, cwd))
        return backend

    make.seen = seen  # type: ignore[attr-defined]
    return make


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty home, so the claude billing check reads no real files."""
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setattr("tigerharness.billing._default_home", lambda: h)
    return h


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path) -> Path:
    d = tmp_path / "work"
    d.mkdir()
    monkeypatch.chdir(d)
    (d / "prompt.md").write_text("Review this diff.\n", encoding="utf-8")
    return d


def _ask(argv: list[str], factory, stdin: str = "") -> int:
    return ask.main(argv, backend_factory=factory, stdin=io.StringIO(stdin))


class TestAnswer:
    def test_codex_answer_on_stdout_cost_on_stderr(self, work, factory,
                                                   backend, capsys):
        assert _ask(["codex", "prompt.md"], factory) == 0
        out, err = capsys.readouterr()
        assert out == "LGTM, one nit.\n"
        assert "ask: codex, read-only" in err
        assert "stop=end_turn" in err
        assert "cost $0.0123" in err
        assert "tokens in 120 / out 7" in err
        assert factory.seen == [("codex_exec", str(work))]
        cfg, prompt = backend.calls[0]
        assert prompt == "Review this diff.\n"
        assert cfg.extra == {"permission_mode": "plan"}
        assert cfg.model is None

    def test_claude_vendor_maps_to_claude_p(self, work, factory, capsys):
        assert _ask(["claude", "prompt.md"], factory) == 0
        assert factory.seen == [("claude_p", str(work))]
        assert "ask: claude, read-only" in capsys.readouterr().err

    @pytest.mark.parametrize("alias", ["chatgpt", "openai", "CODEX"])
    def test_vendor_aliases(self, work, factory, alias):
        assert _ask([alias, "prompt.md"], factory) == 0
        assert factory.seen[0][0] == "codex_exec"

    def test_write_and_model(self, work, factory, backend, capsys):
        assert _ask(["codex", "--write", "--model", "gpt-x", "prompt.md"],
                    factory) == 0
        cfg, _ = backend.calls[0]
        assert cfg.extra == {"permission_mode": "acceptEdits"}
        assert cfg.model == "gpt-x"
        assert "may edit files" in capsys.readouterr().err

    def test_prompt_from_stdin_dash_or_nothing(self, work, factory, backend):
        assert _ask(["codex", "-"], factory, stdin="from a pipe") == 0
        assert _ask(["codex"], factory, stdin="also a pipe") == 0
        assert [p for _, p in backend.calls] == ["from a pipe", "also a pipe"]

    def test_options_after_the_file_still_parse(self, work, factory, backend):
        assert _ask(["codex", "prompt.md", "--model", "m"], factory) == 0
        assert _ask(["codex", "--model", "m", "-"], factory, stdin="x") == 0
        assert [c.model for c, _ in backend.calls] == ["m", "m"]

    def test_cwd(self, work, factory, tmp_path):
        other = tmp_path / "repo"
        other.mkdir()
        assert _ask(["codex", "--cwd", str(other), "prompt.md"], factory) == 0
        assert factory.seen == [("codex_exec", str(other))]

    def test_no_cost_and_no_usage(self, work, capsys):
        b = FakeBackend(cost=None, usage={})
        assert _ask(["codex", "prompt.md"], lambda n, c: b) == 0
        err = capsys.readouterr().err
        assert "cost not reported" in err
        assert "tokens" not in err

    def test_partial_usage(self, work, capsys):
        b = FakeBackend(usage={"output_tokens": 3})
        assert _ask(["codex", "prompt.md"], lambda n, c: b) == 0
        assert "tokens in ? / out 3" in capsys.readouterr().err
        b = FakeBackend(usage={"input_tokens": 9})
        assert _ask(["codex", "prompt.md"], lambda n, c: b) == 0
        assert "tokens in 9 / out ?" in capsys.readouterr().err

    def test_structured_output_is_printed_as_json(self, work, capsys):
        b = FakeBackend(output={"verdict": "pass"})
        assert _ask(["codex", "prompt.md"], lambda n, c: b) == 0
        assert json.loads(capsys.readouterr().out) == {"verdict": "pass"}

    def test_answer_ending_in_newline_is_not_doubled(self, work, capsys):
        b = FakeBackend(output="done\n")
        assert _ask(["codex", "prompt.md"], lambda n, c: b) == 0
        assert capsys.readouterr().out == "done\n"

    def test_top_level_cli_dispatches(self, work, monkeypatch, backend,
                                      capsys):
        monkeypatch.setattr(ask, "get_backend",
                            lambda name, **kw: backend)
        monkeypatch.setattr(sys, "stdin", io.StringIO("piped"))
        assert cli_main(["ask", "codex"]) == 0
        assert capsys.readouterr().out == "LGTM, one nit.\n"
        assert backend.calls[0][1] == "piped"

    def test_default_factory_uses_the_registry(self, work, monkeypatch,
                                               backend):
        seen = []

        def fake_get_backend(name, **kw):
            seen.append((name, kw))
            return backend

        monkeypatch.setattr(ask, "get_backend", fake_get_backend)
        assert ask.main(["claude", "prompt.md"]) == 0
        assert seen == [("claude_p", {"cwd": str(work)})]


class TestReadOnlyByDefault:
    """The real backends turn ``plan`` into a read-only session. Only the
    argv is built; nothing is run."""

    def test_codex_plan_is_a_read_only_sandbox(self):
        cfg = AgentConfig(name="ask",
                          extra={"permission_mode": ask.READ_ONLY_MODE})
        argv = CodexExecBackend(cli=sys.executable)._build_argv(cfg, None)
        assert 'sandbox_mode="read-only"' in argv
        assert "--dangerously-bypass-approvals-and-sandbox" not in argv

    def test_claude_plan_is_plan_mode(self):
        cfg = AgentConfig(name="ask",
                          extra={"permission_mode": ask.READ_ONLY_MODE})
        argv = ClaudePBackend(cli=sys.executable)._build_argv(cfg, None)
        i = argv.index("--permission-mode")
        assert argv[i + 1] == "plan"

    def test_claude_read_only_also_disallows_edit_tools(
        self, work, factory, backend,
    ):
        """L-7: plan mode can be argued out of; a disallowed tool is not
        offered at all."""
        assert _ask(["claude", "prompt.md"], factory) == 0
        cfg, _ = backend.calls[0]
        assert cfg.extra == {"permission_mode": "plan",
                             "disallowed_tools": ["Edit", "Write",
                                                  "NotebookEdit"],
                             "cli_args": {**claude_ask.ISOLATION_ARGS,
                                          "tools": "Read,Grep,Glob"}}
        argv = ClaudePBackend(cli=sys.executable)._build_argv(cfg, None)
        i = argv.index("--disallowedTools")
        assert argv[i + 1] == "Edit,Write,NotebookEdit"

    def test_claude_write_keeps_its_edit_tools(self, work, factory, backend):
        assert _ask(["claude", "--write", "prompt.md"], factory) == 0
        cfg, _ = backend.calls[0]
        assert cfg.extra == {"permission_mode": ask.WRITE_MODE,
                             "cli_args": {**claude_ask.ISOLATION_ARGS,
                                          "tools": "Read,Grep,Glob,Edit,Write"}}

    @pytest.mark.parametrize("write", [[], ["--write"]])
    def test_claude_never_loads_the_folders_own_settings(
        self, work, factory, backend, write,
    ):
        """a3: a cloned repo's .claude/settings*.json hooks ran in a
        read-only ask. Only the user's settings load, and no MCP server,
        read-only or not; the flags reach claude's own command line."""
        assert _ask(["claude", *write, "prompt.md"], factory) == 0
        cfg, _ = backend.calls[0]
        argv = ClaudePBackend(cli=sys.executable)._build_argv(cfg, None)
        i = argv.index("--setting-sources")
        assert argv[i + 1] == "user"
        assert "--strict-mcp-config" in argv
        assert "--restricted" in argv
        assert claude_ask.ISOLATION_ARGS == {"setting-sources": "user",
                                             "strict-mcp-config": None,
                                             "restricted": None,
                                             "disable-slash-commands": None}

    #: The whole ``claude`` command line of each mode. Plan mode once ran
    #: any Bash line it was handed (``python3 -c``, a file write, ``git
    #: push``), and the account's and the web's tools were offered too:
    #: ``--tools`` is an allow-list, so nothing else is offered, a built-in
    #: tool Claude Code adds later included. No ``--allowedTools``, which would
    #: approve what it names. ``--restricted`` keeps the file tools inside
    #: the folder asked about: a read outside it, or through a link in it
    #: that leads out, is refused. ``--disable-slash-commands``: a prompt
    #: that starts with ``/`` ran a built-in command with no tool at all
    #: (``/heapdump`` wrote the environment into ``$HOME``; attack 1).
    _CLAUDE_HEAD = ["-p", "--output-format", "stream-json",
                    "--input-format", "stream-json", "--verbose"]
    _CLAUDE_ISOLATION = ["--setting-sources", "user", "--strict-mcp-config",
                         "--restricted", "--disable-slash-commands"]

    @pytest.mark.parametrize("write, tail", [
        ([], ["--permission-mode", "plan",
              "--disallowedTools", "Edit,Write,NotebookEdit",
              *_CLAUDE_ISOLATION, "--tools", "Read,Grep,Glob"]),
        (["--write"], ["--permission-mode", "acceptEdits",
                       *_CLAUDE_ISOLATION,
                       "--tools", "Read,Grep,Glob,Edit,Write"]),
    ], ids=["read-only", "write"])
    def test_claude_is_offered_only_the_chosen_tools(
        self, work, factory, backend, write, tail,
    ):
        assert _ask(["claude", *write, "prompt.md"], factory) == 0
        cfg, _ = backend.calls[0]
        assert not cfg.builtin_tools
        argv = ClaudePBackend(cli=sys.executable)._build_argv(cfg, None)
        assert argv == [sys.executable, *self._CLAUDE_HEAD, *tail]

    @pytest.mark.parametrize("option", ["--tools", "--allowedTools",
                                        "--allowed-tools", "--bash"])
    def test_no_option_offers_more_tools(self, work, factory, option):
        """As for Codex, nothing on ask's own command line turns a tool
        back on."""
        with pytest.raises(SystemExit) as exc:
            _ask(["claude", option, "Bash", "prompt.md"], factory)
        assert exc.value.code == 2

    def test_codex_gets_no_claude_flags(self, work, factory, backend):
        """Codex loads a folder's own config, hooks and rules only once the
        folder is trusted, so its call is unchanged."""
        assert _ask(["codex", "prompt.md"], factory) == 0
        cfg, _ = backend.calls[0]
        assert "cli_args" not in cfg.extra

    def test_write_is_workspace_write_not_bypass(self):
        cfg = AgentConfig(name="ask", extra={"permission_mode": ask.WRITE_MODE})
        argv = CodexExecBackend(cli=sys.executable)._build_argv(cfg, None)
        assert 'sandbox_mode="workspace-write"' in argv
        assert "--dangerously-bypass-approvals-and-sandbox" not in argv


FAKE_CODEX = """#!{python}
import json, sys
sys.stdin.read()
with open({out!r}, "w") as fh:
    json.dump(sys.argv[1:], fh)
print(json.dumps({{"type": "thread.started", "thread_id": "thr"}}), flush=True)
print(json.dumps({{"type": "item.completed", "item": {{"id": "a", "type": "agent_message", "text": "ok"}}}}), flush=True)
print(json.dumps({{"type": "turn.completed", "usage": {{}}}}), flush=True)
"""


class TestCodexAppsAndWebOff:
    """B2-M5: codex 0.154 offers its model the ChatGPT account's apps
    (GitHub writes, deploys), image generation and a web tool that fetches
    at OpenAI. ``ask codex`` turns all three off, read-only or not: run end
    to end through the real backend, with a fake ``codex`` that records the
    argv it was given."""

    @pytest.mark.parametrize("write,mode", [
        ([], ["-c", 'sandbox_mode="read-only"', "-c", 'approval_policy="never"']),
        (["--write"], ["-c", 'sandbox_mode="workspace-write"',
                       "-c", 'approval_policy="never"']),
    ], ids=["read-only", "write"])
    def test_the_cli_gets_the_switches(self, work, tmp_path, write, mode):
        out = tmp_path / "argv.json"
        fake = tmp_path / "codex"
        fake.write_text(FAKE_CODEX.format(python=sys.executable, out=str(out)))
        fake.chmod(0o755)

        def factory(name, cwd):
            assert name == "codex_exec"
            return CodexExecBackend(cli=str(fake), cwd=cwd)

        assert _ask(["codex", *write, "prompt.md"], factory) == 0
        assert json.loads(out.read_text()) == [
            "exec", "--json", "--skip-git-repo-check", *mode,
            "--disable", "apps", "--disable", "connectors",
            "--disable", "image_generation", "-c", 'web_search="disabled"',
            "--strict-config", "-"]


class TestBillingRefusal:
    @pytest.mark.parametrize("var", ["OPENAI_API_KEY", "CODEX_API_KEY"])
    def test_codex_key_refuses_with_exit_3(self, work, factory, backend,
                                           monkeypatch, capsys, var):
        monkeypatch.setenv(var, "sk-secret-value")
        assert _ask(["codex", "prompt.md"], factory) == 3
        err = capsys.readouterr().err
        assert f"environment: {var}" in err
        assert "sk-secret-value" not in err
        assert backend.calls == [] and factory.seen == []

    def test_anthropic_key_refuses_claude(self, work, factory, monkeypatch,
                                          capsys):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret")
        assert _ask(["claude", "prompt.md"], factory) == 3
        err = capsys.readouterr().err
        assert "ANTHROPIC_API_KEY" in err
        assert "sk-ant-secret" not in err

    def test_claude_settings_key_in_cwd_refuses(self, work, factory, capsys):
        settings = work / ".claude" / "settings.json"
        settings.parent.mkdir()
        settings.write_text(json.dumps({"apiKeyHelper": "/bin/key"}),
                            encoding="utf-8")
        assert _ask(["claude", "prompt.md"], factory) == 3
        assert "apiKeyHelper" in capsys.readouterr().err

    def test_other_vendors_key_does_not_refuse(self, work, factory,
                                               monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "x")
        assert _ask(["claude", "prompt.md"], factory) == 0
        monkeypatch.delenv("OPENAI_API_KEY")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "y")
        assert _ask(["codex", "prompt.md"], factory) == 0

    def test_empty_key_is_not_a_key(self, work, factory, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "")
        assert _ask(["codex", "prompt.md"], factory) == 0


class TestCodexAuthJson:
    """L-7: ``codex login --with-api-key`` keeps the key in
    ``$CODEX_HOME/auth.json``, where no environment check sees it."""

    def _auth(self, folder: Path, data) -> Path:
        path = folder / "auth.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data if isinstance(data, str) else json.dumps(data),
                        encoding="utf-8")
        return path

    @pytest.mark.parametrize("data, found", [
        ({"OPENAI_API_KEY": "sk-secret-value", "tokens": None},
         "OPENAI_API_KEY (an API-key login)"),
        ({"OPENAI_API_KEY": None, "auth_mode": "apikey"}, "auth_mode 'apikey'"),
        ({"auth_mode": "ApiKey"}, "auth_mode 'ApiKey'"),
        ({"auth_mode": "api_key"}, "auth_mode 'api_key'"),
    ])
    def test_an_api_key_login_refuses(self, work, factory, home, capsys,
                                      data, found):
        path = self._auth(home / ".codex", data)
        assert _ask(["codex", "prompt.md"], factory) == 3
        err = capsys.readouterr().err
        assert f"{path}: {found}" in err
        assert "sk-secret-value" not in err
        assert factory.seen == []

    @pytest.mark.parametrize("data", [
        {"OPENAI_API_KEY": None, "auth_mode": "chatgpt",
         "tokens": {"id_token": "x"}},
        {"OPENAI_API_KEY": "", "auth_mode": 3},
        {},
    ])
    def test_a_subscription_login_runs(self, work, factory, home, data):
        self._auth(home / ".codex", data)
        assert _ask(["codex", "prompt.md"], factory) == 0

    def test_no_auth_json_runs(self, work, factory):
        assert _ask(["codex", "prompt.md"], factory) == 0

    @pytest.mark.parametrize("content, why", [
        ("{half", "not valid JSON"), ("[1]", "not a JSON object")])
    def test_a_damaged_auth_json_refuses(self, work, factory, home, capsys,
                                         content, why):
        path = self._auth(home / ".codex", content)
        assert _ask(["codex", "prompt.md"], factory) == 3
        assert (f"{path} ({why}); the Codex login cannot be checked"
                in capsys.readouterr().err)

    def test_codex_home_moves_it(self, work, factory, home, tmp_path,
                                 monkeypatch):
        self._auth(home / ".codex", {"OPENAI_API_KEY": "k"})
        moved = tmp_path / "codex-home"
        monkeypatch.setenv("CODEX_HOME", str(moved))
        assert codex_billing.codex_auth_json() == moved / "auth.json"
        assert _ask(["codex", "prompt.md"], factory) == 0
        self._auth(moved, {"OPENAI_API_KEY": "k"})
        assert _ask(["codex", "prompt.md"], factory) == 3

    def test_claude_ignores_the_codex_login(self, work, factory, home):
        self._auth(home / ".codex", {"OPENAI_API_KEY": "k"})
        assert _ask(["claude", "prompt.md"], factory) == 0


class TestUsageErrors:
    def test_unknown_vendor(self, work, factory, capsys):
        assert _ask(["gemini", "prompt.md"], factory) == 2
        assert "unknown model vendor" in capsys.readouterr().err

    def test_inherit_word_is_not_a_vendor(self, work, factory, capsys):
        assert _ask(["default", "prompt.md"], factory) == 2
        assert "name a vendor" in capsys.readouterr().err

    def test_missing_prompt_file(self, work, factory, capsys):
        assert _ask(["codex", "nope.md"], factory) == 2
        assert "cannot read the prompt from nope.md" in capsys.readouterr().err

    def test_empty_prompt(self, work, factory, capsys):
        assert _ask(["codex", "-"], factory, stdin="  \n") == 2
        assert "prompt is empty" in capsys.readouterr().err

    @pytest.mark.parametrize("write", [[], ["--write"]])
    def test_claude_prompt_that_starts_with_a_slash(
        self, work, factory, backend, capsys, write,
    ):
        """Claude may take it for a command: with every command off it
        answers "isn't available", and exit 0 read as an answer (attack 2).
        Every leading slash is refused before anything starts, and the
        prompt is not echoed."""
        assert _ask(["claude", *write, "-"], factory,
                    stdin="/heapdump SECRET-WORDS\nreview this") == 2
        assert backend.calls == []
        assert factory.seen == []
        err = capsys.readouterr().err
        assert "starts with '/'" in err
        assert "SECRET-WORDS" not in err and "heapdump" not in err

    @pytest.mark.parametrize("vendor, prompt", [
        ("claude", " /heapdump"),        # claude reads it as text
        ("claude", "Review this:\n/x"),  # only the first character counts
        ("codex", "/heapdump"),          # codex's call is unchanged
    ])
    def test_other_slashes_still_run(self, work, factory, backend, vendor,
                                     prompt):
        assert _ask([vendor, "-"], factory, stdin=prompt) == 0
        assert backend.calls[0][1] == prompt

    def test_cwd_not_a_directory(self, work, factory, capsys):
        assert _ask(["codex", "--cwd", "prompt.md", "prompt.md"], factory) == 2
        assert "not a directory" in capsys.readouterr().err

    def test_timeout_must_be_positive(self, work, factory, capsys):
        assert _ask(["codex", "--timeout", "0", "prompt.md"], factory) == 2
        assert "--timeout" in capsys.readouterr().err

    def test_argparse_errors_exit_2(self, work, factory):
        with pytest.raises(SystemExit) as exc:
            _ask([], factory)
        assert exc.value.code == 2


class TestFailures:
    def test_backend_error_exits_1_without_stdout(self, work, capsys):
        b = FakeBackend(output="partial", stop="error",
                        errors=("`codex` exited with code 1: not logged in",))
        assert _ask(["codex", "prompt.md"], lambda n, c: b) == 1
        out, err = capsys.readouterr()
        assert out == ""
        assert "stopped (error): `codex` exited with code 1" in err
        assert "stop=error" in err  # the cost line still prints

    def test_failure_without_events_reports_the_cli_text(self, work, capsys):
        b = FakeBackend(output="Credit balance too low", stop="error")
        assert _ask(["claude", "prompt.md"], lambda n, c: b) == 1
        assert "Credit balance too low" in capsys.readouterr().err

    def test_failure_with_nothing_to_say(self, work, capsys):
        b = FakeBackend(output=None, stop="interrupted")
        assert _ask(["codex", "prompt.md"], lambda n, c: b) == 1
        assert "stopped (interrupted): no detail" in capsys.readouterr().err

    def test_empty_answer_exits_1(self, work, capsys):
        b = FakeBackend(output="   ")
        assert _ask(["codex", "prompt.md"], lambda n, c: b) == 1
        out, err = capsys.readouterr()
        assert out == ""
        assert "without an answer" in err

    def test_cli_missing_exits_1(self, work, capsys):
        b = FakeBackend(raise_on_start=CLIError("`codex` not found on PATH"))
        assert _ask(["codex", "prompt.md"], lambda n, c: b) == 1
        assert "could not run: `codex` not found" in capsys.readouterr().err

    def test_unknown_backend_exits_1(self, work, capsys):
        def broken(name, cwd):
            raise OSError("no such file")
        assert _ask(["codex", "prompt.md"], broken) == 1
        assert "could not run: no such file" in capsys.readouterr().err

    def test_timeout_exits_1_and_cancels(self, work, capsys):
        b = FakeBackend(delay=5)
        assert _ask(["codex", "--timeout", "0.05", "prompt.md"],
                    lambda n, c: b) == 1
        out, err = capsys.readouterr()
        assert out == ""
        assert "did not finish within 0.05s" in err
        assert b.handle is not None and b.handle.cancelled


class TestEachVendorSaysItsOwn:
    def test_the_help_keeps_its_words(self, monkeypatch):
        # (A vendor added since says its own here too.)
        monkeypatch.setattr(ask, "VENDORS", ("claude", "chatgpt"))
        parser = ask.build_parser()
        assert parser.description == (
            "Send one prompt to a vendor's CLI (codex exec or claude -p) and "
            "print its answer: the answer on stdout, cost and tokens on "
            "stderr. Read-only unless --write; codex runs without the "
            "ChatGPT account's apps or a web tool. Exit 0 answered, 1 the CLI "
            "failed or timed out, 2 usage error, 3 refused because the CLI "
            "would bill the API instead of the subscription.")
        [vendor] = [a for a in parser._actions if a.dest == "vendor"]
        assert vendor.help == (
            "codex (also chatgpt, openai) or claude (also anthropic); "
            "claude only reads and searches files in --cwd (and edits "
            "them with --write): no shell, web or account tools")

    def test_no_vendor_named(self, work, factory, capsys):
        assert _ask(["default", "prompt.md"], factory) == 2
        said = capsys.readouterr().err
        assert said.startswith("ask: name a vendor: ")
        assert {"codex", "claude"} <= set(said.split())

    def test_a_vendor_that_cannot_be_asked(self, work, factory, capsys,
                                           made_up_vendor):
        made_up_vendor()
        assert _ask(["made-up", "prompt.md"], factory) == 2
        assert "madeup takes no questions here" in capsys.readouterr().err
        assert factory.seen == []
        assert "made" not in ask.build_parser().format_help()

    def test_a_refused_prompt_comes_before_the_billing_check(
            self, work, factory, monkeypatch, capsys):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
        assert _ask(["claude", "-"], factory, stdin="/x") == 2
        assert capsys.readouterr().err == (
            "ask: the prompt starts with '/', which claude may take for a "
            "command (and runs none here); start it with the question\n")
