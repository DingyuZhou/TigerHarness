"""Model vendors: which agent CLI a persona runs on.

A *vendor* is the human-facing name of an agentic CLI that the harness
can drive through the :mod:`tigerharness.agent_sdk` registry. Two ship
today:

===========  =================  ==========================================
vendor       agent_sdk backend  what it spawns
===========  =================  ==========================================
``claude``   ``claude_p``       ``claude -p`` (Claude Code, Anthropic)
``chatgpt``  ``codex_exec``     ``codex exec`` (Codex CLI, OpenAI)
===========  =================  ==========================================

Both bill the vendor's *subscription* through its own CLI, which is the
whole point of the subscription rail (``docs/subscription-backend.md``):
the harness never holds an API key for either.

Where the choice lives
----------------------

``configs/personas.yaml`` carries it, next to the roster it applies to::

    default_vendor: claude        # team default: claude | chatgpt

    personas:
      - name: Rukawa
        vendor: chatgpt           # this persona's override (optional)

Resolution, per persona (:func:`resolve_model_policy`): the persona's own
``vendor`` if set, else the team's ``default_vendor``, else ``claude``.
The literal ``default`` (any case) and a blank value both mean "not set".

The model is not chosen here. Since 0.7 a persona's model is the
``model:`` line of its agent file, ``.claude/agents/<Name>.md``
(``inherit``, as ``init`` writes it: the model of the session that runs
the persona). A 0.6.x roster's ``default_model`` and per-persona
``model:`` lines are read only to say that nothing uses them
(:func:`roster_model_settings`, for ``init``'s note).

Every consumer resolves through this module (``init`` and ``ask`` for
the vendor names, ``init``'s per-persona vendor note), so the mapping is
defined once.

Each vendor's own code is its **adapter**, one folder here
(ADR 0019): :func:`adapter` returns what one answers, as
:mod:`tigerharness.vendors.answers` describes it.

The reader is tolerant in the same way the journal's roster readers are
(``journal.scaffold``): a missing file or a stripped install without
pyyaml yields the built-in default with a logged warning rather than a
crash -- a *malformed* vendor value, however, raises ``ValueError``, so
a typo like ``vendor: chatgtp`` is a loud startup failure, not a silent
fallback to the other vendor's bill.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .answers import Adapter

log = logging.getLogger("tigerharness.vendors")


@dataclass(frozen=True)
class Vendor:
    """One line of :data:`VENDORS`: the *folder* of its adapter here, its
    *backend* in the agent_sdk, its program (*cli*), and the other
    spellings people may write. A backend's name is one too, so
    ``--backend codex_exec`` and ``vendor: codex_exec`` mean the same
    thing as ``chatgpt``."""

    folder: str
    backend: str
    cli: str
    aliases: tuple[str, ...] = ()


#: The adapters there are, by the vendor's name in the roster. Written
#: here, never found by listing a folder or read from a setting: an
#: adapter runs with the user's rights, beside the guard (ADR 0019,
#: section 4).
VENDORS: dict[str, Vendor] = {
    "claude": Vendor("claude", backend="claude_p", cli="claude", aliases=(
        "anthropic", "claude-code", "claude_code", "claude_p")),
    "chatgpt": Vendor("codex", backend="codex_exec", cli="codex", aliases=(
        "openai", "codex", "codex_exec", "codex-exec")),
    "opencode": Vendor("opencode", backend="opencode", cli="opencode"),
}

#: vendor name -> agent_sdk backend name.
VENDOR_BACKENDS: dict[str, str] = {
    name: v.backend for name, v in VENDORS.items()}

#: Accepted spellings, folded to the canonical vendor name.
_VENDOR_ALIASES: dict[str, str] = {
    spelling: name for name, v in VENDORS.items()
    for spelling in (name, *v.aliases)}

DEFAULT_VENDOR = "claude"
CLAUDE_BACKEND = VENDOR_BACKENDS["claude"]
CODEX_BACKEND = VENDOR_BACKENDS["chatgpt"]

#: Values that mean "not set, inherit" wherever a vendor or model is read.
_INHERIT = frozenset({"", "default", "inherit", "team"})

#: The vendor CLI executable per vendor (for install hints / PATH checks).
VENDOR_CLIS: dict[str, str] = {
    name: v.cli for name, v in VENDORS.items()}


@dataclass(frozen=True)
class ModelPolicy:
    """The resolved answer to "which vendor does this persona run on?".

    ``source`` says which layer decided the vendor -- ``"persona"``,
    ``"team"``, or ``"builtin"`` -- so a note can show the Operator *why*
    a persona resolved to a given vendor. There is no model: a persona's
    model lives in its agent file (module docstring).
    """

    vendor: str
    backend: str
    source: str = "builtin"

    @property
    def cli(self) -> str:
        return VENDOR_CLIS[self.vendor]


def _is_unset(raw: object) -> bool:
    return raw is None or (isinstance(raw, str) and raw.strip().lower() in _INHERIT)


def normalize_vendor(raw: object, *, where: str = "vendor") -> str | None:
    """Fold *raw* to a canonical vendor name, or ``None`` when it means
    "inherit". Raises ``ValueError`` on an unknown spelling."""
    if _is_unset(raw):
        return None
    if not isinstance(raw, str):
        raise ValueError(
            f"{where}: expected a vendor name string, got {type(raw).__name__}"
        )
    key = raw.strip().lower()
    vendor = _VENDOR_ALIASES.get(key)
    if vendor is None:
        raise ValueError(
            f"{where}: unknown model vendor {raw!r}. "
            f"Known vendors: {', '.join(sorted(VENDOR_BACKENDS))} "
            f"(aliases: {', '.join(sorted(_VENDOR_ALIASES))})."
        )
    return vendor


def adapter(name: str) -> Adapter:
    """The adapter of the vendor *name* (any accepted spelling; a blank
    one is the default vendor's). ``ValueError`` for an unknown one. Loads
    that vendor's folder and no other."""
    vendor = VENDORS[normalize_vendor(name) or DEFAULT_VENDOR]
    module = importlib.import_module(f"{__name__}.{vendor.folder}")
    found: Adapter = module.ADAPTER
    return found


def having(answer: str) -> list[Any]:
    """The optional *answer* of every adapter that has it. For what may be
    installed or running whatever vendor the team is on now: a unit, a
    process. (What to install is :func:`of_drives`' to say.)"""
    found = [getattr(adapter(name), answer) for name in VENDORS]
    return [each for each in found if each is not None]


def of_drives(team_dir: Path | None) -> Adapter:
    """The adapter of the vendor whose tool runs *team_dir*'s unattended
    work: its default vendor's, once that adapter can run a team
    (:meth:`.answers.Adapter.missing`); until then the built-in one. A
    roster that cannot be used counts as unset."""
    try:
        name = team_default_policy(team_dir).vendor
    except (ValueError, OSError, RecursionError) as exc:
        log.warning("vendors: cannot tell the vendor of %s, so it counts as "
                    "%s: %s", team_dir, DEFAULT_VENDOR, exc)
        name = DEFAULT_VENDOR
    found = adapter(name)
    return adapter(DEFAULT_VENDOR) if found.missing() else found


@dataclass(frozen=True)
class NoTool:
    """No vendor's tool can work a persona's tasks, and *why*: fixed words,
    never the roster's own, since a session reads them."""

    why: str


def _names_a_vendor(text: str) -> bool:
    """Whether the roster *text* holds the word ``vendor:`` outside a
    comment (``default_vendor:`` is another word). Without a parser, since
    it is asked of a roster that may not parse. A ``#`` after a quote may
    be inside it and start no comment, so there the answer is yes."""
    for line in text.splitlines():
        line = " " + line.replace("\t", " ")
        code = line.partition(" #")[0]
        if '"' in code or "'" in code:
            code = line
        at = code.find("vendor")
        while at >= 0:
            before, end = code[at - 1], at + len("vendor")
            if (not (before.isalnum() or before in "_-")
                    and code[end:end + 20].lstrip("\"' ").startswith(":")):
                return True
            at = code.find("vendor", end)
    return False


def _naming_roster(team_dir: Path | None) -> dict[str, Any] | NoTool | None:
    """The roster, when it may give a persona a vendor of its own; None
    when it does not, or is not there; :class:`NoTool` when it does and
    cannot be used, so nobody's vendor is known."""
    if team_dir is None:
        return None
    path = personas_yaml_path(team_dir)
    try:
        if not path.is_file():
            return None
        text = path.read_bytes().decode("utf-8", "replace")
    except OSError as exc:
        log.info("vendors: cannot open %s: %s", path, exc)
        return None
    if not _names_a_vendor(text):
        return None
    try:
        data = read_personas_yaml(team_dir)
    except Exception as exc:  # a bad tag raises KeyError, IndexError, ...
        log.info("vendors: cannot use %s: %s", path, exc)
        data = None
    if data is None or not isinstance(data.get("personas") or [], list):
        return NoTool("configs/personas.yaml has a `vendor:` line but cannot "
                      "be read, so nobody's tool is known: fix the file")
    return data


def may_name_one(team_dir: Path) -> bool:
    """Whether *team_dir*'s roster may give a persona a vendor of its own:
    False for most teams, without a parser."""
    return _naming_roster(team_dir) is not None


def _own_tool(roster: dict[str, Any] | NoTool | None,
              persona: str | None) -> Adapter | NoTool | None:
    """The tool *roster* gives *persona* by name; None when it names none
    for them, or does not list them."""
    if roster is None or isinstance(roster, NoTool):
        return roster
    entry = _find_persona_entry(roster, persona) if persona else None
    try:
        name = normalize_vendor(entry.get("vendor")) if entry else None
    except ValueError:
        return NoTool("this persona's `vendor:` in configs/personas.yaml is "
                      f"none of {', '.join(sorted(VENDORS))}")
    if name is None:
        return None
    found = adapter(name)
    if found.missing():
        return NoTool(f"this persona's vendor, {found.title}, cannot run a "
                      f"team's tasks yet")
    return found


def of_persona(team_dir: Path | None, persona: str | None) -> Adapter | NoTool:
    """The adapter of the vendor whose tool works *persona*'s tasks, or why
    none can (ADR 0019, section 10): the vendor their roster entry names,
    never the team's in its place; without one, :func:`of_drives`."""
    own = _own_tool(_naming_roster(team_dir), persona)
    return of_drives(team_dir) if own is None else own


def not_the_teams(team_dir: Path | None, personas: Iterable[str | None],
                  ) -> dict[str | None, Adapter | NoTool]:
    """:func:`of_persona` for those of *personas* whose tool is not the
    team's own (:func:`of_drives`), with the roster read once. Empty for a
    team with one vendor."""
    roster = _naming_roster(team_dir)
    named = {p: own for p in set(personas)
             if (own := _own_tool(roster, p)) is not None}
    if all(isinstance(own, NoTool) for own in named.values()):
        return named
    team = of_drives(team_dir).name
    return {p: own for p, own in named.items()
            if isinstance(own, NoTool) or own.name != team}


def refusal(team_dir: Path, session: Adapter, persona: str | None) -> str:
    """Why the vendor *session* may not work a task of *persona*, in fixed
    words, "" when it may: in a team whose roster gives a teammate another
    vendor, only the persona's own (ADR 0019, section 10, point 1)."""
    tool = _own_tool(_naming_roster(team_dir), persona)
    if isinstance(tool, NoTool):
        return f"no tool can take it now: {tool.why}"
    if tool is None:
        tool = of_drives(team_dir)
    if tool.name == session.name or not others(team_dir):
        return ""
    return (f"its persona works on {tool.title}, and this session "
            f"runs on {session.title}")


def others(team_dir: Path | None) -> list[Adapter] | NoTool:
    """The adapters of the vendors that work for one teammate or more of
    *team_dir* and are not the team's own, each once. Empty for a team with
    one vendor; :class:`NoTool` when the roster that names them cannot be
    read."""
    roster = _naming_roster(team_dir)
    if isinstance(roster, NoTool):
        return roster
    found = [entry.get("name") for entry in (roster or {}).get("personas") or ()
             if isinstance(entry, dict)]
    tools = not_the_teams(team_dir, (n for n in found if isinstance(n, str)))
    by_name = {tool.name: tool for tool in tools.values()
               if not isinstance(tool, NoTool)}
    return [by_name[name] for name in sorted(by_name)]


def of_roster(team_dir: Path) -> dict[str, str | None] | None:
    """The name of the vendor whose tool works each persona of the roster,
    None for one that no tool can work for now. None when the roster cannot
    be read: then nobody's is known."""
    found = _naming_roster(team_dir)
    if isinstance(found, NoTool):
        return None
    if found is None:  # nobody has one of their own: who is there?
        try:
            found = read_personas_yaml(team_dir)
        except Exception as exc:  # as in _naming_roster
            log.info("vendors: cannot use the roster of %s: %s", team_dir, exc)
        if found is None:
            return None
    raw = found.get("personas")
    names = {entry["name"].strip() for entry in
             (raw if isinstance(raw, list) else [])
             if isinstance(entry, dict) and isinstance(entry.get("name"), str)}
    own, team = not_the_teams(team_dir, names), of_drives(team_dir).name
    found_for = {name: own.get(name) for name in sorted(names)}
    return {name: team if tool is None else
            None if isinstance(tool, NoTool) else tool.name
            for name, tool in found_for.items()}


def backend_for_vendor(vendor: str) -> str:
    """agent_sdk backend name for a (canonical or aliased) vendor name."""
    canon = normalize_vendor(vendor)
    if canon is None:
        canon = DEFAULT_VENDOR
    return VENDOR_BACKENDS[canon]


def vendor_for_backend(backend: str) -> str | None:
    """Inverse lookup; ``None`` for a backend no vendor maps to (e.g. a
    custom registration)."""
    for vendor, name in VENDOR_BACKENDS.items():
        if name == backend:
            return vendor
    return None


def is_vendor_name(raw: object) -> bool:
    """True iff *raw* spells a known vendor (any accepted alias)."""
    return isinstance(raw, str) and raw.strip().lower() in _VENDOR_ALIASES


# ---------------------------------------------------------------------------
# personas.yaml reading
# ---------------------------------------------------------------------------

def personas_yaml_path(team_root: Path) -> Path:
    return Path(team_root) / "configs" / "personas.yaml"


def read_personas_yaml(team_root: Path | None) -> dict[str, Any] | None:
    """Parse ``<team_root>/configs/personas.yaml`` into a dict.

    Returns ``None`` when there is no team root, no file, no pyyaml, or
    the file is not a mapping -- every one of those is logged (the
    pyyaml case as a warning, since it silently costs the team its
    configured vendor) and resolves to the built-in default upstream.
    A file that is present but *malformed YAML* raises ``ValueError``
    naming the path, because a broken roster file is a real configuration
    error, not an absent one.
    """
    if team_root is None:
        return None
    path = personas_yaml_path(team_root)
    if not path.is_file():
        return None
    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError:
        log.warning(
            "pyyaml is not installed; %s cannot be read, so every persona "
            "resolves to the built-in vendor %r. Install with "
            "`pip install 'tigerharness[all]'`.",
            path, DEFAULT_VENDOR,
        )
        return None
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except yaml.YAMLError as exc:
        raise ValueError(f"{path}: not valid YAML: {exc}") from exc
    if data is None:
        return None
    if not isinstance(data, dict):
        log.warning("%s is not a mapping; ignoring it for vendor resolution", path)
        return None
    return data


def _find_persona_entry(data: dict[str, Any], persona: str) -> dict[str, Any] | None:
    """The roster entry for *persona*: exact name, then case-insensitive
    name, then any alias."""
    raw = data.get("personas")
    if not isinstance(raw, list):
        return None
    entries = [e for e in raw if isinstance(e, dict)]
    for entry in entries:
        if entry.get("name") == persona:
            return entry
    folded = persona.strip().casefold()
    for entry in entries:
        name = entry.get("name")
        if isinstance(name, str) and name.strip().casefold() == folded:
            return entry
    for entry in entries:
        aliases = entry.get("aliases")
        if isinstance(aliases, list) and any(
            isinstance(a, str) and a.strip().casefold() == folded for a in aliases
        ):
            return entry
    return None


def team_default_policy(
    team_root: Path | None, *, data: dict[str, Any] | None = None
) -> ModelPolicy:
    """The team-level default (top-level ``default_vendor``), or the
    built-in default when unset."""
    if data is None:
        data = read_personas_yaml(team_root)
    vendor = None
    if data:
        where = f"{personas_yaml_path(team_root) if team_root else 'personas.yaml'}: default_vendor"
        vendor = normalize_vendor(data.get("default_vendor"), where=where)
    if vendor is None:
        return ModelPolicy(
            vendor=DEFAULT_VENDOR,
            backend=VENDOR_BACKENDS[DEFAULT_VENDOR],
            source="builtin",
        )
    return ModelPolicy(vendor=vendor, backend=VENDOR_BACKENDS[vendor], source="team")


def resolve_model_policy(
    team_root: Path | None,
    persona: str | None,
    *,
    data: dict[str, Any] | None = None,
) -> ModelPolicy:
    """Resolve the vendor *persona* runs on (module docstring rules).
    ``data`` lets a caller that already parsed personas.yaml (``init``,
    over every persona) avoid re-reading it per persona.

    A ``None`` persona, or one absent from the roster, gets the team
    default.
    """
    if data is None:
        data = read_personas_yaml(team_root)
    team = team_default_policy(team_root, data=data)
    if not data or not persona:
        return team
    entry = _find_persona_entry(data, persona)
    if entry is None:
        return team
    where = (
        f"{personas_yaml_path(team_root) if team_root else 'personas.yaml'}: "
        f"persona {persona!r}"
    )
    own_vendor = normalize_vendor(entry.get("vendor"), where=f"{where} vendor")
    if own_vendor is None:
        return team
    return ModelPolicy(
        vendor=own_vendor, backend=VENDOR_BACKENDS[own_vendor], source="persona"
    )


def roster_model_settings(data: dict[str, Any] | None) -> tuple[bool, list[str]]:
    """Where a roster still sets a model, which nothing reads since 0.7:
    whether the top-level ``default_model`` is set, and the names of the
    persona entries with a ``model:`` of their own, in roster order.

    A missing or blank value, ``default``, or another "not set" spelling
    sets nothing, so a 0.6.x roster that never named a model (its
    ``default_model: ""`` and the commented hints) draws no note. Any
    other value counts, whatever its type: the line is unused either
    way. An entry without a name is not a persona and is passed over.
    """
    if not data:
        return False, []
    team = not _is_unset(data.get("default_model"))
    raw = data.get("personas")
    names = [
        entry["name"].strip()
        for entry in (raw if isinstance(raw, list) else [])
        if isinstance(entry, dict)
        and isinstance(entry.get("name"), str) and entry["name"].strip()
        and not _is_unset(entry.get("model"))
    ]
    return team, names
