"""The scenarios: a kind of host, the kinds of user it has, and the builders of its world and host.

:func:`scenarios` assembles the registry from the ``scenarios_*`` modules
listed in :data:`SCENARIO_MODULES`.
"""

import importlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ._world import World

if TYPE_CHECKING:
    from otto.host.host import Host


@dataclass(frozen=True)
class UserKind:
    """One kind of user a call may name."""

    kind: str
    """The kind of user, as a stable id."""
    account: str | None
    """The account, or ``None`` where the family has no such user."""
    variant: str = "base"
    """Which build of the host's credentials this kind needs."""


@dataclass(frozen=True)
class Scenario:
    """One modelled host."""

    id: str
    """Stable, kebab-case: the record file's stem."""
    family: str
    backends: tuple[str, ...]
    """The transfer backends the host can be built with."""
    kinds: tuple[UserKind, ...]
    build_world: Callable[[str], World]
    """Variant to world."""
    build_host: "Callable[[World, str, str | None], Host]"
    """World, variant and backend to a fresh host."""
    secrets: tuple[tuple[str, str], ...] = ()
    """(password, name) pairs beside the world's own passwords, named on every call:
    a credential the host holds but does not accept, for example."""
    base: str | None = None
    """The scenario this one varies: its record file stores only the calls whose rows
    differ from the base's. A base has no base of its own."""

    def kind(self, kind: str) -> UserKind:
        """The kind of user called *kind*."""
        return next(k for k in self.kinds if k.kind == kind)


SCENARIO_MODULES: tuple[str, ...] = (
    "scenarios_ssh",
    "scenarios_local",
    "scenarios_line",
    "scenarios_container",
)


def scenarios() -> dict[str, Scenario]:
    """Every scenario, by id, in the order the modules list them."""
    out: dict[str, Scenario] = {}
    for name in SCENARIO_MODULES:
        for scenario in importlib.import_module(f"{__package__}.{name}").scenarios():
            out[scenario.id] = scenario
    check_bases(out)
    return out


def check_bases(found: dict[str, Scenario]) -> None:
    """Every variant's base is a scenario of *found*, and a base has no base."""
    for scenario in found.values():
        if scenario.base is None:
            continue
        if scenario.base not in found:
            raise ValueError(f"scenario {scenario.id!r}: no base scenario {scenario.base!r}")
        if found[scenario.base].base is not None:
            raise ValueError(
                f"scenario {scenario.id!r}: its base {scenario.base!r} has a base of its own"
            )
