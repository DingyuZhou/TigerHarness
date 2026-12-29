"""Shims: small parts that fill in for a feature a vendor's tool lacks
(ADR 0019).

A shim belongs to the feature, not to a vendor: it is written once, in a
file of its own in this folder, and every adapter without the feature gets
it. It takes and returns what the adapter's answer would
(:class:`tigerharness.vendors.answers.Adapter`), but for the one that says
otherwise in its own file (:data:`OWN_SHAPE`).

:func:`answer` is the one place the core gets an answer from.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from tigerharness.vendors.answers import OPTIONAL, REQUIRED, Adapter, later

#: The shims there are, by feature. One with no shim is one the team goes
#: without.
SHIMS: dict[str, Callable[..., Any]] = {
    "notebook": later(f"{__name__}.notebook", "notebook"),
}
#: The features whose shim the core asks by its own name, since it does not
#: answer in the adapter's shape: ``shims/<feature>.py``.
OWN_SHAPE = ("limits",)


def there(feature: str) -> bool:
    """Whether a shim fills in for *feature*."""
    return feature in SHIMS or feature in OWN_SHAPE


class NotAnswered(Exception):
    """An adapter does not give a required answer. Nothing may stand in for
    one, so what needed it must not run."""


def answer(adapter: Adapter, feature: str) -> Any:
    """What the core uses for *feature* on *adapter*'s vendor: the
    adapter's own answer, else the feature's shim, else None ("the team
    goes without"). Raises :class:`NotAnswered` for a required answer that
    is not there."""
    own = getattr(adapter, feature)
    if own is not None:
        return own
    if feature in REQUIRED:
        raise NotAnswered(f"{adapter.title} does not run a team yet: its "
                          f"adapter has no `{feature}`")
    return SHIMS.get(feature) if feature in OPTIONAL else None
