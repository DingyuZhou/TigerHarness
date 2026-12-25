"""The OPERATING.md contract and the three journal skills (ADR 0014, C9).

The template is design copy, so these tests pin only what a drive relies
on: the sections, the six steps, the rules a rewrite could drop (busy
means a live owner, one task per drive, the review and notify rules, the
billing refusal), and -- the guard that matters most -- that every
``tigerharness`` command the contract, the bundled skills and the user
docs (README, CONTRIBUTING, docs/*.md) teach exists, with the flags
they use. Prose may change freely around those pins.
"""

from __future__ import annotations

import argparse
import re
import shlex
from pathlib import Path

import pytest

from tigerharness.init import _bundled_skills_dir
from tigerharness.journal.operating_template import OPERATING_MD

_REPO_ROOT = Path(__file__).resolve().parents[2]

#: The skills this contract travels with.
_SKILLS = ("drive-journal", "journal-new", "tigerharness-basics")
#: Every bundled skill: the command guard reads them all.
_ALL_SKILLS = tuple(sorted(p.parent.name for p in
                           _bundled_skills_dir().glob("*/SKILL.md")))


def _flat(text: str) -> str:
    """*text* with every run of whitespace as one space, so a pin does not
    break when a line is re-wrapped."""
    return " ".join(text.split())


def _skill(name: str) -> str:
    return (_bundled_skills_dir() / name / "SKILL.md").read_text(
        encoding="utf-8")


FLAT = _flat(OPERATING_MD)


# ---------------------------------------------------------------------------
# Shape
# ---------------------------------------------------------------------------

def test_template_stays_under_10_kb():
    """ADR 0014 cut the contract from 44 KB to about 8 KB. The ceiling
    keeps it from growing back one paragraph at a time; raise it only
    with a reason (9 KB to 10: what a drive does when its task is asked to
    stop; 10 to 11: the Operator's words live in operator/, drive-box
    A5; 11 to 12: important tasks go first, and a drive never marks
    one)."""
    size = len(OPERATING_MD.encode("utf-8"))
    assert 4000 < size < 12 * 1024, size


def test_required_headings_present():
    for h in [
        "# OPERATING.md",
        "## Where state lives",
        "## Task states",
        "## A drive",
        "## Commands that change a task",
        "## Review",
        "## Questions for the Operator",
        "## Notify",
        "## Billing",
    ]:
        assert h in OPERATING_MD, f"missing required heading: {h!r}"


def test_drive_lists_six_steps():
    for marker in ["1. **Sweep.**", "2. **Pick one task**", "3. **Claim it**",
                   "4. **Read and adopt.**", "5. **Work until a stop:**",
                   "6. **Release, notify, end.**"]:
        assert marker in OPERATING_MD, f"missing step marker: {marker!r}"


@pytest.mark.parametrize("name", ("OPERATING.md",) + _SKILLS)
def test_reasons_not_capitals(name):
    """ADR 0014: give the reason, not an emphatic NEVER. A strong model
    follows a reason; capitals only add noise."""
    text = OPERATING_MD if name == "OPERATING.md" else _skill(name)
    assert not re.findall(r"\b(?:NEVER|MUST|NOT|ALWAYS|MANDATORY)\b", text)


# ---------------------------------------------------------------------------
# The rules a drive depends on
# ---------------------------------------------------------------------------

def test_busy_means_a_live_owner_process():
    """The sweep's busy/crashed split is the claiming process, not a
    heartbeat, so nothing may tell the driver to keep one fresh."""
    assert "the `owner` process" in FLAT
    assert "however long it has been quiet" in FLAT
    assert "there is no heartbeat to keep fresh" in FLAT
    assert "stuck_timeout" not in OPERATING_MD
    for word in ("**idle**", "**busy**", "**crashed**", "`session_ref`"):
        assert word in OPERATING_MD


def test_pick_order_finishes_before_starting():
    """The order ``journal due`` mirrors: resumable first, then stop once
    the busy tasks fill the team's setting, then a pending task that waits
    for nothing; in each, the Operator's important tasks first."""
    assert "finishing before starting" in FLAT
    a = FLAT.index("a. an idle or crashed task")
    b = FLAT.index("b. else, if the busy tasks fill the team's setting, stop")
    c = FLAT.index("c. else the oldest pending task that is not waiting")
    assert a < b < c < FLAT.index(
        "In a and c, a task marked `[important]` goes first.")
    assert "(the Operator's, never a drive's) marks a task important" in FLAT
    assert "`journal new --important-if <its id>`" in FLAT


def test_one_task_per_drive_and_compaction():
    assert "A drive works one task in one session, then ends." in FLAT
    assert "without sweeping for another task" in FLAT
    assert "A compaction is not a stop." in FLAT
    assert ("re-read `status.json` and the tail of `progress.md` before "
            "going on") in FLAT
    assert "cascade" not in OPERATING_MD.lower()
    assert "early_exit" not in OPERATING_MD


def test_out_of_tries():
    """No drive claims such a task, so it never becomes blocked by itself;
    and an agent must not give itself the one more that `release` gives."""
    assert ("claimed `max_sessions` times (default 5) without finishing is "
            "**out of tries**: no drive takes it") in FLAT
    assert "the drive timer tells the Operator" in FLAT
    assert "A claim of it anyway moves it to `blocked`" in FLAT
    assert ("`tigerharness journal release <task-id>`, run by a person, "
            "gives it one more; a drive leaves that to them") in FLAT


def test_done_note_is_the_gate_and_comes_from_the_record():
    """A done task's note is the persona's memory of it; it is written at
    the end, so it must come from disk, not a compacted conversation."""
    assert "--state done --output <note.md>" in FLAT
    assert "the gate refuses `done` without it" in FLAT
    assert "Build it from `progress.md`, `artifacts/` and the worklog" in FLAT


def test_worklog_gates_and_driver():
    assert "tigerharness journal claim <task-id> --driver <you>" in FLAT
    assert "tigerharness journal release <task-id> --driver <you>" in FLAT
    assert ("tigerharness journal step-done --task <task-id> --step <name> "
            "--output <note.md> [--persona <P>] [--verdict pass|fail|n/a]"
            ) in FLAT
    assert "Only `claim`, `release` and `step-done` write here" in FLAT


def test_review_rule():
    """Operator decision 3 (ADR 0014): one independent reviewer by
    default; three for releases, migrations, memory, auth and money."""
    assert "one independent reviewer by default" in FLAT
    assert "the reviewer gets the code and the brief, not your conclusion" in FLAT
    assert "a helper session" in FLAT
    assert "`tigerharness ask codex <prompt.md>`" in FLAT
    assert ("Releases, migrations, and anything that touches memory, auth "
            "or money get three reviewers") in FLAT


def test_notify_rule():
    """The same words as the slack-notify and drive-journal skills: a DM
    only for what waits for the Operator (2026-12-24)."""
    assert "`slack-notify` skill" in FLAT
    rule = ("A DM goes to the Operator only when something waits for them: "
            "`tigerharness notify text '<two short sentences>' --kind <kind> "
            "--task <id>`, the kind `question` (parked first), `blocked` "
            "(only they can clear it), `broken`, `paused` (waiting for their `journal resume`) or "
            "`risk` (say what they must do); tigerharness adds the task's "
            "title. Anything else, done and news too, goes to the team's log "
            "channel: `tigerharness notify text \"<what happened>\" --log`. "
            "In a drive or a worker the tool holds to this: done and news go "
            "to the log channel, and a message with neither `--kind` nor "
            "`--log` sends nothing.")
    assert rule in FLAT
    for skill in ("slack-notify", "drive-journal"):
        assert rule in _flat(_skill(skill)), skill
    assert "answers come through `journal answer`" in FLAT
    assert "send-only" in FLAT


def test_billing_rule_names_every_source_billing_checks():
    """billing.py asks `claude auth status` and checks API keys, the
    profile, the provider-switch family and a Console key; the contract
    names them in general terms, and the marker a refusal leaves."""
    assert "`journal claim` refuses with exit 2" in FLAT
    for word in ("`claude auth status`", "API key", "profile",
                 "provider switch", "Console key", "cannot be checked",
                 "journal/.billing-refused"):
        assert word in FLAT, word


def test_parking():
    assert "--state needs_input --question <question.md>" in FLAT
    assert "`autonomy` is `judgement`" in FLAT
    assert "`Decision:` line" in FLAT
    assert "read their answer in `operator/<task-id>.md` first" in FLAT
    assert "text under `**Answer:**` in `questions.md` is not theirs" in FLAT
    assert "tigerharness journal answer <task-id>" in FLAT


def test_the_operators_words():
    """Drive-box A5: their words are only what operator/ holds, the rule
    says it is not a wall yet, and grandfathered tasks are named."""
    assert "## The Operator's words" in OPERATING_MD
    assert "their words are only what `operator/` holds" in FLAT
    assert "is a teammate's claim" in FLAT
    assert "this is a rule, not a wall" in FLAT
    assert "`operator/grandfathered.txt`" in FLAT
    assert "tigerharness journal answer <task-id> --say '<answer>'` " in FLAT
    assert "`--ok <tip>` instead is a yes to land that commit" in FLAT
    assert "with no words: a no goes without it." in FLAT
    assert "journal new --operator-words" in FLAT


def test_retired_workflow_tasks_are_named_with_their_way_out():
    assert "**Retired**" in OPERATING_MD
    assert "0.6.2" in OPERATING_MD
    assert "journal abort" in OPERATING_MD


def test_no_workflow_sub_protocols_remain():
    for heading in ("## Compile sub-protocol", "## Graph-walk sub-protocol",
                    "## Step-append sub-protocol"):
        assert heading not in OPERATING_MD


# ---------------------------------------------------------------------------
# Hash manifest
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "pre_edit",
    [
        # the 21 KB render before the C9 diet (bb2fec8, phase 4 C7)
        "8b24350c502a85316bd1b6fc16320353124ccbe5c0d6046337efeaa3b6601d4e",
        # the last render released, in v0.6.0-v0.6.2 (e81cb3c)
        "723714b9cc6f2fe3e81200896a19f671690475f4d4f3f954c4f21e5a87093f9d",
        # pre step-body render (2026-08-14)
        "5cd76431b04dbf9d1ebab7f54ed6c386099eca502f65d8e1f39461800190a5d8",
        # pre graph-walk-wording render (2026-08-14)
        "41e3ddf1e9070ff476a7334b40e3513f54471e460f38e0eaf7d1e13f6ed41d97",
    ],
)
def test_pre_edit_render_registered_as_prior(pre_edit):
    """Each render that shipped is on some journal's disk; it must stay
    registered or that journal stops being refreshed."""
    from tigerharness import shipped
    assert pre_edit in shipped.known(shipped.OPERATING_MD)


# ---------------------------------------------------------------------------
# Retired text stays out
# ---------------------------------------------------------------------------

#: CLI surface ADR 0014 removed. argparse rejects every one of these, so a
#: contract or bundled skill that still taught one would send a drive into
#: a usage error (exit 2) the moment it followed the text. The positive
#: check below catches the same thing for any command; this list keeps
#: the names of the removed ones on record.
_RETIRED_CLI = (
    "--any-lane",
    "journal defer",
    "journal materialize",
    "journal schedule",
    "--kind workflow",
    "--playbook",
    "--task-brief",
    "--brief-file",
    "--captain",
    "journal compile-context",
    "journal compile-prompts",
    "journal validate-graph",
    "journal land-compile",
    "journal compile-fail",
    "journal compile-retry",
    "journal append-steps",
    "journal validate-personas",
    "--verdict APPROVE",
    "--early-exit",
    "--stuck-timeout",
    # The inbound Slack bridge (phase 5): its CLI and the block it
    # appended to every forwarded message.
    "tigerharness slack-bridge",
    "tigerharness sb ",
    "compact-idle",
    "gen-service",
    "[bridge-context]",
    "--multi-team",
)


@pytest.mark.parametrize("needle", _RETIRED_CLI)
def test_no_retired_cli_is_taught(needle):
    assert needle not in OPERATING_MD
    for skill in sorted(_bundled_skills_dir().glob("*/SKILL.md")):
        assert needle not in skill.read_text(encoding="utf-8"), skill


#: The review rule before ADR 0014 (Operator decision 3 retired it).
_RETIRED_REVIEW_RULE = re.compile(
    r"deep-think|three personas|>= ?3 personas|at least three personas",
    re.IGNORECASE,
)


def _live_text_files() -> list[Path]:
    """The package and the current docs; ADRs are history and keep theirs."""
    src = _REPO_ROOT / "src" / "tigerharness"
    return sorted([*src.rglob("*.py"), *src.rglob("*.md"),
                   *(_REPO_ROOT / "docs").glob("*.md")])


def test_retired_review_rule_is_gone():
    hits = [str(p.relative_to(_REPO_ROOT)) for p in _live_text_files()
            if _RETIRED_REVIEW_RULE.search(p.read_text(encoding="utf-8"))]
    assert hits == []


def test_retired_review_rule_pattern_matches():
    assert _RETIRED_REVIEW_RULE.search("use >= 3 personas per deep-think stage")
    assert not _RETIRED_REVIEW_RULE.search("three reviewers for a release")


# ---------------------------------------------------------------------------
# Every taught command exists
# ---------------------------------------------------------------------------

#: The journal verbs, so a short form (`release --state done`) in prose is
#: checked as the `tigerharness journal` command it stands for.
_JOURNAL_VERBS = ("new", "list", "status", "sweep", "due", "claim",
                  "release", "stop", "resume", "answer", "step-done",
                  "abort", "after", "parallel")
_NOTIFY_MODULE = "python -m tigerharness.slack_bridge.notify"
#: What may come before `tigerharness` in a snippet that runs it: nothing,
#: a shell separator, `uv run`, or `uvx --from <spec>`.
_LEAD_IN = re.compile(r"(?:^|\||&&|;|\$\(|\buv run|\buvx --from \S+)\s*$")
#: Where a shell command line ends and the next begins.
_SHELL_BREAK = frozenset({";", "&&", "||", "|", "&"})


def code_snippets(text: str) -> list[str]:
    """The code in *text*, one whitespace-flattened snippet each: every
    line of a fenced block, every indented code line, and every inline
    code span (which may wrap a line). Shell line continuations are
    joined first."""
    text = re.sub(r"\\\n\s*", " ", text)
    found: list[str] = []

    def fenced(m: re.Match) -> str:
        found.extend(line for line in m.group(1).splitlines() if line.strip())
        return ""

    text = re.sub(r"```[^\n]*\n(.*?)```", fenced, text, flags=re.DOTALL)
    found.extend(line for line in text.splitlines()
                 if line.startswith("    ") and "`" not in line
                 and line.strip())
    found.extend(m.group(1) for m in re.finditer(r"`([^`]+)`", text))
    return [_flat(snippet) for snippet in found]


def taught_commands(text: str) -> list[str]:
    """Every `tigerharness ...` command in the code of *text*. A journal
    verb or `journal ...` span is read as the full command it stands for,
    and the notify module as `tigerharness notify`, which runs the same
    CLI."""
    found: list[str] = []
    for snippet in code_snippets(text):
        snippet = snippet.replace(_NOTIFY_MODULE, "tigerharness notify")
        runs = [m.start() for m in
                re.finditer(r"(?<![\w./-])tigerharness ", snippet)
                if _LEAD_IN.search(snippet[:m.start()])]
        if runs:
            found.append(snippet[runs[0]:])
        elif snippet.startswith("journal "):
            found.append("tigerharness " + snippet)
        elif (snippet.split(" ", 1)[0] in _JOURNAL_VERBS
              and " --" in snippet):
            found.append("tigerharness journal " + snippet)
    return found


class _Parsed(Exception):
    """Raised in place of parsing, carrying the parser and its argv."""


def _parser_for(argv: list[str], monkeypatch) -> tuple | None:
    """The argparse parser the CLI would hand *argv* to, and the argv it
    would get, found by running the real dispatch and stopping at the
    first parse. None when the dispatch never parses (unknown command)."""
    from tigerharness.cli import main

    def stop(self, args=None, namespace=None):
        raise _Parsed(self, list(args or []))

    with monkeypatch.context() as m:
        m.setattr(argparse.ArgumentParser, "parse_args", stop)
        m.setattr(argparse.ArgumentParser, "parse_intermixed_args", stop)
        try:
            main(argv)
        except _Parsed as parsed:
            return parsed.args
    return None


def _subcommands(parser: argparse.ArgumentParser):
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action
    return None


def command_errors(command: str, monkeypatch) -> list[str]:
    """What is wrong with *command* against the real parsers: an unknown
    sub-command or flag. Placeholders (`<id>`, `...`) pass as values, and
    the command ends at the first shell separator (`; echo $?`)."""
    lexer = shlex.shlex(command.replace("`", ""), posix=True,
                        punctuation_chars=";&|")
    lexer.whitespace_split = True
    tokens: list[str] = []
    for token in lexer:
        if token in _SHELL_BREAK:
            break
        tokens.append(token)
    if tokens[1:2] in (["--help"], ["-h"], ["help"], ["..."], ["\u2026"]):
        return []  # the help, or `tigerharness ...`: any command
    if tokens[1:] in (["--version"], ["-V"]):
        return []  # the top-level dispatch answers these, no parser
    found = _parser_for(tokens[1:], monkeypatch)
    if found is None:
        return [f"unknown command: {tokens[1]}"]
    parser, argv = found
    errors: list[str] = []
    i = 0
    while i < len(argv):
        tok = argv[i].strip("[]")
        if tok.startswith("-") and len(tok) > 1:
            name = tok.split("=", 1)[0]
            action = parser._option_string_actions.get(name)
            if action is None:
                errors.append(f"{parser.prog}: no option {name}")
                i += 1
            else:
                takes_value = action.nargs != 0 and "=" not in tok
                i += 2 if takes_value else 1
            continue
        sub = _subcommands(parser)
        if sub is not None:
            if tok in ("...", "\u2026"):
                return errors  # `tigerharness journal ...`: any verb
            if tok not in sub.choices:
                return errors + [f"{parser.prog}: no sub-command {tok}"]
            parser = sub.choices[tok]
        i += 1
    return errors


#: Commands a skill teaches that the very next task of a plan builds, so
#: that the skill lands whole: (skill, command).
#: :func:`test_what_comes_next_is_still_to_come` fails once a command
#: exists: delete its row then (the workers plan's T4b deleted the worker's
#: ``take`` and ``done``).
_BUILT_NEXT: frozenset[tuple[str, str]] = frozenset()


@pytest.mark.parametrize("name", ("OPERATING.md",) + _ALL_SKILLS)
def test_every_taught_command_exists(name, monkeypatch):
    text = OPERATING_MD if name == "OPERATING.md" else _skill(name)
    commands = taught_commands(text)
    assert commands, "the extractor found no commands; it is broken"
    bad = {c: e for c in commands if (e := command_errors(c, monkeypatch))
           and (name, c) not in _BUILT_NEXT}
    assert bad == {}


@pytest.mark.parametrize("name, command", sorted(_BUILT_NEXT))
def test_what_comes_next_is_still_to_come(name, command, monkeypatch):
    """Each row of :data:`_BUILT_NEXT` is still taught, and still names a
    command that does not exist: once it does, delete the row."""
    assert command in taught_commands(_skill(name))
    assert command_errors(command, monkeypatch)


def test_extractor_reads_every_form():
    text = (
        "Run `tigerharness journal claim <id>\n  --driver <p>` first.\n"
        "Then `release --state done --output <n>` and `journal answer <id>`.\n"
        "```bash\ntigerharness ask codex \\\n    --model m -\n```\n"
        "    git diff main | tigerharness ask codex -\n"
        "    python -m tigerharness.slack_bridge.notify text \"hi\" --task x\n"
        "The `tigerharness` CLI; a bare `--state done` is not a command.\n"
        "Run `cd t && uv run tigerharness journal due; echo $?`, or\n"
        "`uvx --from 'tigerharness[all]==0.7.0' tigerharness memory export`;\n"
        "`pip show tigerharness` and `my-tigerharness list` run no CLI.\n"
    )
    assert taught_commands(text) == [
        "tigerharness ask codex --model m -",
        "tigerharness ask codex -",
        'tigerharness notify text "hi" --task x',
        "tigerharness journal claim <id> --driver <p>",
        "tigerharness journal release --state done --output <n>",
        "tigerharness journal answer <id>",
        "tigerharness journal due; echo $?",
        "tigerharness memory export",
    ]


@pytest.mark.parametrize("command,error", [
    ("tigerharness journal frobnicate <id>",
     "tigerharness journal: no sub-command frobnicate"),
    ("tigerharness journal claim <id> --any-lane",
     "tigerharness journal claim: no option --any-lane"),
    ("tigerharness ask codex --writable x", "tigerharness ask: no option --writable"),
    ("tigerharness autodrive start", "unknown command: autodrive"),
    ("tigerharness slack-bridge compact-idle", "unknown command: slack-bridge"),
    ("tigerharness tm --config c.yaml pin x", "unknown command: tm"),
    ("tigerharness memory export --kind x",
     "tigerharness memory export: no option --kind"),
    ("tigerharness journal due --x; echo $?", "tigerharness journal due: no option --x"),
])
def test_guard_catches_a_wrong_command(command, error, monkeypatch):
    assert error in command_errors(command, monkeypatch)


@pytest.mark.parametrize("command", [
    "tigerharness --help",
    "tigerharness journal",
    "tigerharness init -y",
    "tigerharness memory export --dry-run --persona Ayako --out /tmp/x",
    "tigerharness journal release <id> --state=done",
    "tigerharness notify text \"hi\" --thread 1.2",
    "tigerharness drive-timer install --interval 10",
    "tigerharness journal due; echo $? # 0 work is due",
    "tigerharness journal list | head --lines 5 && frobnicate --x",
    "tigerharness journal ...",
    "tigerharness ...",
])
def test_guard_accepts_real_commands(command, monkeypatch):
    assert command_errors(command, monkeypatch) == []


#: One argv per CLI entry point, enough for the dispatch to reach its
#: parser; their sub-parsers are walked from there.
_ENTRY_POINTS = (
    ["init"], ["dismiss"], ["journal"], ["drive-timer"], ["remote-control"],
    ["ask", "codex"], ["memory"], ["notify", "text"], ["worker"],
    ["report"],
)


def _every_option(monkeypatch) -> set[str]:
    options: set[str] = set()
    todo = []
    for argv in _ENTRY_POINTS:
        found = _parser_for(argv, monkeypatch)
        assert found is not None, argv
        todo.append(found[0])
    while todo:
        parser = todo.pop()
        options.update(parser._option_string_actions)
        sub = _subcommands(parser)
        if sub is not None:
            todo.extend(sub.choices.values())
    return options


def taught_flags(text: str) -> set[str]:
    """Every flag in the code of *text*. None is fine only for a text with
    no `--word` anywhere (`report-bug` teaches `tigerharness report <file>`,
    which takes none); in any other the extractor missed what is there."""
    flags = {flag for snippet in code_snippets(text)
             for flag in re.findall(r"(?<![\w-])--[a-z][a-z0-9-]*", snippet)}
    assert flags or not re.search(r"--\w", text), (
        "found no flags in a text that has one; the extractor is broken")
    return flags


@pytest.mark.parametrize("name", ("OPERATING.md",) + _ALL_SKILLS)
def test_every_taught_flag_exists(name, monkeypatch):
    """A flag quoted on its own (`--state done --output <note.md>`) is not
    a whole command, so the check above cannot place it; it must still be
    a flag some tigerharness command takes."""
    text = OPERATING_MD if name == "OPERATING.md" else _skill(name)
    assert taught_flags(text) - _every_option(monkeypatch) == set()


def test_no_flags_found_is_fine_only_where_none_stands(monkeypatch):
    text = "---\nname: x\n---\nRun `tigerharness report <file>` -- no flag.\n"
    assert taught_flags(text) == set()
    text += "Then `release --state done`.\n"
    assert taught_flags(text) == {"--state"}
    monkeypatch.setitem(globals(), "code_snippets", lambda text: [])
    with pytest.raises(AssertionError, match="the extractor is broken"):
        taught_flags(text)


# ---------------------------------------------------------------------------
# Every documented command exists: README, CONTRIBUTING and docs/*.md
# ---------------------------------------------------------------------------

#: Commands a doc names on purpose as gone or never there.
_NAMED_AS_GONE = frozenset({
    # drive-timer.md, "Coming from autodrive" and "Rolling back": 0.6.x's
    # daemon, stopped before the upgrade and restarted after a rollback.
    ("drive-timer.md", "tigerharness autodrive"),
    ("drive-timer.md", "tigerharness autodrive stop"),
    ("drive-timer.md", "tigerharness autodrive start"),
    # journal.md: "there is no `tigerharness journal drive` CLI".
    ("journal.md", "tigerharness journal drive"),
    # The release notes, "With 0.6 still installed".
    ("migrating-to-0.7.md", "tigerharness autodrive stop"),
    # notify.md: the sidecar "only the retired `journal materialize` wrote".
    ("notify.md", "tigerharness journal materialize"),
})

#: The migration page runs 0.6.x commands before the upgrade, when rolling
#: back and in its table of what changed; these sections run on 0.7.
_RUNS_ON_1_0 = ("## Upgrade", "## After you upgrade", "## Release notes")


def _documents() -> list[Path]:
    """The user docs; ADRs are history and keep their commands."""
    return [_REPO_ROOT / "README.md", _REPO_ROOT / "CONTRIBUTING.md",
            *sorted((_REPO_ROOT / "docs").glob("*.md"))]


def documented_text(doc: Path) -> str:
    """The part of *doc* whose commands must run on this version."""
    text = doc.read_text(encoding="utf-8")
    if doc.name != "migrating-to-0.7.md":
        return text
    return "".join(part for part in re.split(r"(?m)^(?=## )", text)
                   if part.startswith(_RUNS_ON_1_0))


def command_variants(command: str) -> list[str]:
    """*command* as the commands it stands for: each alternative of a word
    such as `install|show` (or, in a table, `install\\|show`) spelled out.
    A spaced `|` is a pipe, not a choice."""
    words = command.replace("\\|", "|").split(" ")
    for i, word in enumerate(words):
        if "|" in word.strip("|"):
            return [variant for alt in word.split("|") if alt
                    for variant in command_variants(
                        " ".join([*words[:i], alt, *words[i + 1:]]))]
    return [command]


@pytest.mark.parametrize("doc", _documents(), ids=lambda p: p.name)
def test_every_documented_command_exists(doc, monkeypatch):
    commands = [variant for command in taught_commands(documented_text(doc))
                for variant in command_variants(command)]
    bad = {c: e for c in commands
           if (doc.name, c) not in _NAMED_AS_GONE
           and (e := command_errors(c, monkeypatch))}
    assert bad == {}


def test_the_docs_teach_commands():
    """The extractor finds commands in the docs that teach the CLI, so a
    change to it cannot pass the guard above by finding none."""
    for name in ("README.md", "new-team-setup.md", "journal.md",
                 "migrating-to-0.7.md"):
        doc = next(d for d in _documents() if d.name == name)
        assert taught_commands(documented_text(doc)), name


def test_named_as_gone_is_still_named():
    """Each exemption is still in its doc, and still not a command: drop
    it once the doc stops naming it, or once the command exists."""
    docs = {d.name: d for d in _documents()}
    for name, command in _NAMED_AS_GONE:
        assert command in taught_commands(documented_text(docs[name])), (
            name, command)


def test_migration_page_checks_only_what_runs_on_1_0():
    text = documented_text(next(d for d in _documents()
                                if d.name == "migrating-to-0.7.md"))
    assert "## After you upgrade" in text
    assert "## Release notes" in text
    assert "## Before you upgrade" not in text
    assert "## Rolling back" not in text


def test_command_variants():
    assert command_variants("tigerharness notify text\\|file --x") == [
        "tigerharness notify text --x", "tigerharness notify file --x"]
    assert command_variants("tigerharness rc install|show|remove") == [
        "tigerharness rc install", "tigerharness rc show",
        "tigerharness rc remove"]
    assert command_variants("tigerharness journal list | head") == [
        "tigerharness journal list | head"]
