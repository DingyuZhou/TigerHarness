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

# vendor words left: 21 (ADR 0019)

from __future__ import annotations

import importlib
import logging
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


def driving(team_root: Path) -> str:
    """The vendor whose tool runs the unattended work of the team at
    *team_root*: its default vendor, once that one's adapter can run a team
    (:meth:`.answers.Adapter.missing`); until then the built-in one, whose
    tool runs every team's. A roster that cannot be used counts as
    unset."""
    able = {name for name in VENDORS if not adapter(name).missing()}
    if able == {DEFAULT_VENDOR}:
        return DEFAULT_VENDOR
    try:
        name = team_default_policy(team_root).vendor
    except (ValueError, OSError, RecursionError) as exc:
        log.warning("vendors: cannot tell the vendor of %s, so it counts as "
                    "%s: %s", team_root, DEFAULT_VENDOR, exc)
        return DEFAULT_VENDOR
    return name if name in able else DEFAULT_VENDOR


def backend_for_vendor(vendor: str) -> str:
    """agent_sdk backend name for a (canonical or aliased) vendor name."""
    canon = normalize_vendor(vendor)
    if canon is None:
        canon = DEFAULT_VENDOR
    return VENDOR_BACKENDS[canon]


def of_drives(team_dir: Path | None) -> Adapter:
    """The adapter of the vendor that works *team_dir*'s drives: the
    default vendor's, for every team. A team's ``default_vendor`` names who
    is asked for a second opinion, and does not move its drives until
    another adapter has every required answer (ADR 0019, step D): a drive
    of a team that names one today runs on the default vendor, and goes on
    doing so."""
    return adapter(DEFAULT_VENDOR)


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
