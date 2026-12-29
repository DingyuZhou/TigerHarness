"""The logging-coverage audit, enforced by the suite forever.

Every module under ``src/tigerharness`` must either:

* (A) attach its named logger — ``logging.getLogger(__name__)`` or
  the literal dotted form
  ``logging.getLogger("tigerharness.<package>.<module>")`` — or
* (B) appear in :data:`NO_LOGGER_BY_AUDIT` below, the reviewed
  allowlist of pure-data / pure-function modules where a logger
  with zero call sites would be noise, not coverage.

Adding decision logic to a (B) module? Move it to (A): give it the
logger and delete its allowlist row — this test will hold you to it.
The same classification appears, with reasons, in the team log map
(teams/Shohoku/knowledge/tigerharness-log-map.md).
"""

from __future__ import annotations

from pathlib import Path

from tests.test_core_names_no_vendor import is_small_file

SRC = Path(__file__).resolve().parents[1] / "src" / "tigerharness"

#: (B) — reviewed: no decision points; errors surface as exceptions
#: handled (and logged) by their callers.
NO_LOGGER_BY_AUDIT = {
    "tigerharness",                       # package __init__ (metadata only)
    "tigerharness._logging",              # the bootstrap itself
    "tigerharness._moved",                # a stand-in at an old path: raises
    "tigerharness.agent_sdk",             # re-exports
    "tigerharness.agent_sdk.errors",      # exception hierarchy
    "tigerharness.agent_sdk.types",       # dataclass/Protocol surface
    "tigerharness.agent_sdk.backends",    # re-exports
    "tigerharness.agent_sdk.backends._base",  # shared pure helpers
    "tigerharness.agent_sdk.examples",    # demo scripts (coverage-omitted)
    "tigerharness.agent_sdk.examples.basic",
    "tigerharness.agent_sdk.examples.builtin_tools",
    "tigerharness.agent_sdk.examples.multi_turn",
    "tigerharness.agent_sdk.examples.streaming",
    "tigerharness.cli",                   # thin dispatch; subcommands log
    "tigerharness.helpers",               # package docstring only
    "tigerharness.helpers.hours",         # pure time arithmetic
    "tigerharness.helpers.reach",         # setup prints what it does
    "tigerharness.helpers.tool",          # the names of an adapter's answers
    "tigerharness.journal",               # re-exports
    "tigerharness.journal.ids",           # pure id helpers
    "tigerharness.journal.models",        # dataclasses + (de)serialization
    "tigerharness.journal.operating_template",  # template text constant
    "tigerharness.journal.paths",         # pure path resolution
    "tigerharness.layout",                # the team folder's paths
    "tigerharness.markers",               # two names and a read of them
    "tigerharness.shims",                 # hands out an answer or raises
    "tigerharness.shims.notebook",        # a path and a sentence, or raises
    "tigerharness.shipped",               # a reader: its errors raise to callers
    "tigerharness.slack_bridge",          # re-exports
    "tigerharness.stop_check",            # a per-tool-call hook: stays tiny
    "tigerharness.team_text",             # the words of a team's files
    "tigerharness.vendor_trial_hook",     # one line per call in its record
    "tigerharness.wait_loop",             # the naps only: its callers log
}

#: The same for a file of an adapter (``vendors/<name>/``), said in the
#: file itself: the adapters fill up in parallel branches, which would all
#: meet in the list above.
SAYS_WHY_NOT = "\n# no logger: "

#: A moved file that logs under its old name: teams hold a copy of it, and
#: a new name in it would make a new version of every copy for nothing.
KEEPS_ITS_NAME = {
    "tigerharness.vendors.claude.board_watch": "tigerharness.board_watch"}


def _dotted(py: Path) -> str:
    rel = py.relative_to(SRC.parent)
    parts = list(rel.with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _modules() -> list[Path]:
    out = []
    for py in SRC.rglob("*.py"):
        if "__pycache__" in py.parts or "_bundled_skills" in py.parts:
            continue
        if py.name == "__main__.py":
            # __main__ shims delegate to mains that configure logging.
            continue
        if is_small_file(py, py.read_text(encoding="utf-8")):
            continue  # what a moved module leaves: the new file logs
        out.append(py)
    return out


def test_every_module_logs_or_is_allowlisted() -> None:
    missing, stale = [], set(NO_LOGGER_BY_AUDIT)
    for py in _modules():
        mod = _dotted(py)
        text = py.read_text(encoding="utf-8")
        has = (
            f'logging.getLogger("{KEEPS_ITS_NAME.get(mod, mod)}")' in text
            or "logging.getLogger(__name__)" in text
        )
        if mod in NO_LOGGER_BY_AUDIT:
            stale.discard(mod)
            assert not has or mod == "tigerharness._logging", (
                f"{mod} is allowlisted (B) but attaches a logger -- "
                "move it to (A): delete its allowlist row"
            )
        elif has:
            assert SAYS_WHY_NOT not in text, f"{mod}: take the line out"
        elif not (mod.startswith("tigerharness.vendors.")
                  and SAYS_WHY_NOT in text):
            missing.append(mod)
    assert not missing, (
        "modules without their named logger and not allowlisted: "
        f"{sorted(missing)}"
    )
    assert not stale, f"allowlist rows with no matching module: {sorted(stale)}"


def test_basicconfig_only_at_entry_points() -> None:
    allowed = {
        "tigerharness._logging",          # the helper itself
    }
    offenders = []
    for py in SRC.rglob("*.py"):
        if "__pycache__" in py.parts:
            continue
        mod = _dotted(py)
        if "basicConfig" in py.read_text(encoding="utf-8"):
            if mod not in allowed:
                offenders.append(mod)
    assert not offenders, f"basicConfig outside entry points: {offenders}"
