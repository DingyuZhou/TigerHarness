"""What every adapter's ``billing`` shares (ADR 0019): the shape of its answer,
and how a login file is read. Which login pays is each vendor's own to tell:
``vendors/<name>/billing.py``.

A file of its own, not a part of ``answers.py``: a change here can turn a
"no" into a "yes", so it is guarded as those files are.
"""
# no logger: what the checks find, they log.
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class BillingCheck:
    """What an adapter's ``billing`` found. False when the session would run
    on the subscription."""

    #: Where a key or a provider switch was found ("environment:
    #: ANTHROPIC_API_KEY", "<file>: apiKeyHelper").
    sources: tuple[str, ...] = ()
    #: What could not be checked, with the reason.
    unchecked: tuple[str, ...] = ()
    #: The login the vendor's tool showed when it is not the subscription's.
    #: Apart from :attr:`sources`: a login the tool reports is not known to
    #: be an API key.
    login: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.sources or self.login or self.unchecked)

    def items(self) -> list[str]:
        return [*self.sources, *self.login, *self.unchecked]

    def describe(self) -> str:
        """One to three sentences for a person, values never included."""
        parts = []
        if self.sources:
            parts.append(
                "A session here would bill the API, not the subscription. "
                "Found: " + "; ".join(self.sources) + ".")
        if self.login:
            parts.append(
                "A session here would not run on the subscription: "
                + "; ".join(self.login) + ".")
        if self.unchecked:
            parts.append(
                "The billing check could not be done: "
                + "; ".join(self.unchecked)
                + ". Until it can be, a session here might bill the API.")
        return " ".join(parts)


def _default_home() -> Path:
    """The home whose logins are checked. A function, so the suite can
    point it at an empty folder (``tests/conftest.py``)."""
    return Path.home()


def _read_json(path: Path) -> tuple[object, str | None]:
    """The parsed file, or (None, why it could not be checked). A missing
    file is (None, None): nothing there."""
    try:
        data = json.loads(path.read_bytes().decode("utf-8"))
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        return None, f"{path} (unreadable: {type(exc).__name__})"
    except ValueError:
        return None, f"{path} (not valid JSON)"
    if not isinstance(data, dict):
        return None, f"{path} (not a JSON object)"
    return data, None
