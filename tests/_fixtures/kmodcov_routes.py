"""The build routes of a kmodcov guest cell, and which published guests each kind of test runs on.

A cell is one guest and one route: the guest kernel's era gcc through kbuild
(``gcc``) or the pinned clang 21 without kbuild (``clang21``). A published
base guest (no recipe ``variant``) runs the module conformance cells; its
kernel-gcov twin (``variant == "gcov"``) runs only the coverage-method
comparison. Both lists follow the pin file, read on every call.

Whether the clang route serves a guest's tree is recorded once, in
``kmodcov_route_support.json``; ``clang_cells`` is the published base guests'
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


def module_guests() -> "list[str]":
    """Return the published base guests, in recipe order."""
    recipe = kmodcov_guests.load_guest_recipe()
    return [g for g in kmodcov_guests.published_guests() if _variant(g, recipe) is None]


def method_guests() -> "list[str]":
    """Return the published kernel-gcov twins, in recipe order."""
    recipe = kmodcov_guests.load_guest_recipe()
    return [g for g in kmodcov_guests.published_guests() if _variant(g, recipe) == "gcov"]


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


def route_support() -> dict:
    """Return the route-support table, checked; read on every call."""
    data = json.loads(ROUTE_SUPPORT.read_text())
    check_route_support(data)
    return data


def clang_cells() -> "list[str]":
    """Return the clang cells of the published base guests whose tree the clang route serves.

    A guest whose tree is recorded ``unsupported``, or not recorded, has no clang
    cell here, so the default run neither fails nor skips on it.
    """
    support = route_support()
    recipe = kmodcov_guests.load_guest_recipe()
    return [
        f"{g}/clang21"
        for g in module_guests()
        if support.get(kmodcov_guests.tree_id(g, recipe), {}).get("clang21", {}).get("status")
        == "supported"
    ]
