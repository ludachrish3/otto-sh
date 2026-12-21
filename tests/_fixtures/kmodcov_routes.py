"""The build routes of a kmodcov guest cell, and which published guests each kind of test runs on.

A cell is one guest and one route: the guest kernel's era gcc through kbuild
(``gcc``) or the pinned clang 21 without kbuild (``clang21``). Four lists, each
following the pin file and read on every call, say which published guest runs what:

- :func:`buildable_guests`: every image a module can be built for, the plain
  images (recipe ``variant == "plain"``) and the debug bases (no ``variant``);
- :func:`conformance_guests`: the plain images, which carry the module
  conformance cells;
- :func:`method_guests`: the kernel-gcov twins (``variant == "gcov"``), which
  run only the coverage-method comparison;
- :func:`round_trip_guests`: the debug bases, which keep one short round trip
  under their kernel checks.

Every published guest is in exactly one of the last three.

Whether the clang route serves a guest's tree is recorded once, in
``kmodcov_route_support.json``; every buildable guest's tree must be there
(:class:`RouteSupportMissing`), and ``clang_cells`` is the conformance guests'
clang cells whose tree it serves.
"""

import json
from dataclasses import dataclass
from pathlib import Path

from tests._fixtures import kmodcov_guests


@dataclass(frozen=True)
class RouteDef:
    """One build route of a cell."""

    suffix: str
    """The matrix column's suffix: a cell measures ``<guest>-<suffix>``."""
    route: str
    """``kbuild`` or ``nokbuild``."""
    version: "str | None" = None
    """The pinned compiler's version, for a route whose compiler does not follow the guest."""


ROUTES = {
    "gcc": RouteDef(suffix="gcc", route="kbuild"),
    "clang21": RouteDef(suffix="clang", route="nokbuild", version="21.1.8"),
}


def _variant(gid: str, recipe: dict) -> "str | None":
    return kmodcov_guests.kernel_entry(recipe, gid).get("variant")


def _published(*variants: "str | None") -> "list[str]":
    recipe = kmodcov_guests.load_guest_recipe()
    return [g for g in kmodcov_guests.published_guests() if _variant(g, recipe) in variants]


def buildable_guests() -> "list[str]":
    """Return the published plain images and debug bases, in recipe order."""
    return _published(None, "plain")


def conformance_guests() -> "list[str]":
    """Return the published plain images, in recipe order: the conformance targets."""
    return _published("plain")


def round_trip_guests() -> "list[str]":
    """Return the published debug bases, in recipe order: one round trip each."""
    return _published(None)


def method_guests() -> "list[str]":
    """Return the published kernel-gcov twins, in recipe order."""
    return _published("gcov")


ROUTE_SUPPORT = Path(__file__).with_name("kmodcov_route_support.json")
"""Whether the clang route serves each guest tree: the one home of that verdict."""

_STATUSES = ("supported", "unsupported")


def check_route_support(data: dict) -> None:
    """Refuse a route-support table not shaped ``{tree: {route: {status, reason, evidence}}}``.

    Every entry names its status and, as non-empty text, why and on what evidence:
    an ``unsupported`` route without both is a ValueError, like any other malformed entry.
    """
    for tree, routes in data.items():
        if not isinstance(routes, dict) or not routes:
            raise ValueError(f"{tree}: expected a non-empty object of routes")
        for route, entry in routes.items():
            where = f"{tree}/{route}"
            if route not in ROUTES or ROUTES[route].route != "nokbuild":
                raise ValueError(f"{where}: only a no-kbuild route is recorded here")
            if not isinstance(entry, dict) or set(entry) != {"status", "reason", "evidence"}:
                raise ValueError(f"{where}: expected exactly status, reason and evidence")
            if entry["status"] not in _STATUSES:
                raise ValueError(f"{where}: status is one of {', '.join(_STATUSES)}")
            for key in ("reason", "evidence"):
                if not isinstance(entry[key], str) or not entry[key].strip():
                    raise ValueError(f"{where}: {key} must be non-empty text")


class RouteSupportMissing(LookupError):  # noqa: N818 -- named for what is missing
    """A buildable guest's tree has no entry in the route-support table."""

    def __init__(self, tree: str) -> None:
        super().__init__(
            f"{tree}: no entry in {ROUTE_SUPPORT.name}; every tree a module is built for "
            "records whether the clang route serves it"
        )
        self.tree = tree


def route_support() -> dict:
    """Return the route-support table, checked; read on every call.

    A buildable guest's tree the table does not name is a :class:`RouteSupportMissing`,
    never a silently absent clang cell.
    """
    data = json.loads(ROUTE_SUPPORT.read_text())
    check_route_support(data)
    recipe = kmodcov_guests.load_guest_recipe()
    for gid in buildable_guests():
        tree = kmodcov_guests.tree_id(gid, recipe)
        if tree not in data:
            raise RouteSupportMissing(tree)
    return data


def clang_cells() -> "list[str]":
    """Return the clang cells of the conformance guests whose tree the clang route serves.

    A guest whose tree is recorded ``unsupported`` has no clang cell here, so the
    default run neither fails nor skips on it.
    """
    support = route_support()
    recipe = kmodcov_guests.load_guest_recipe()
    return [
        f"{g}/clang21"
        for g in conformance_guests()
        if support[kmodcov_guests.tree_id(g, recipe)].get("clang21", {}).get("status")
        == "supported"
    ]
