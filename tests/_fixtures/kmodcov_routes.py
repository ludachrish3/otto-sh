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

The nightly lanes choose from the same guests: :func:`stability_guests` and, per
scenario of :data:`SCENARIOS`, :func:`chaos_guests`. How a guest's allocations are
made to fail is :data:`INJECTION_METHODS`. Whose loss of memory is compared is
:func:`memory_guests`, which of them has a boot of its own for it :data:`MEMORY_BOOTS`, and on
which the memory check itself is proved :data:`PLANTED_LEAKS`.
What one job of a night runs of all this is ``kmodcov_nightly_plan.py``'s to say. That file and
this one need the standard library alone.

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

DEFAULT_COMPILER = "gcc"
"""The compiler of a stability or chaos run that names none."""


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


SCENARIOS = (
    "writers",
    "two-consumers",
    "unload-races",
    "churn",
    "full",
    "read-only",
    "removed",
    "allocation-failure",
)
"""The chaos lane's scenarios, in the order it runs them on a guest."""

ON_PLAIN_GUESTS_TOO = ("writers", "churn")
"""The scenarios that also run on the plain images; the others need the debug kernels' checks."""


@dataclass(frozen=True)
class InjectionMethods:
    """How the allocations of a load and of a dump are made to fail on one guest.

    A method is ``sweep`` (the kernel's injector fails the first, second, ... allocation
    of the task), ``filter`` (the injector fails a share of the task's allocations),
    ``module`` (the same, for the registration call alone, which the test module marks)
    or ``override`` (the library is built with allocation functions that fail on request).
    """

    load: "tuple[str, ...]"
    dump: "tuple[str, ...]"
    slab_only: bool = False
    """The kernel does not survive a failed page allocation, so only slab ones fail."""
    spare_leak_detector: bool = False
    """The leak detector turns itself off when its own records cannot be allocated, so the
    injector leaves its caches alone."""

    @property
    def demo_parameters(self) -> "tuple[str, ...]":
        """The parameters of the test module that the methods for a load set."""
        parameters = {"sweep": "fail_nth", "module": "fail_register"}
        return tuple(parameters[method] for method in self.load if method in parameters)


_SWEEP = InjectionMethods(load=("sweep", "module"), dump=("sweep", "filter"))
_SLAB = InjectionMethods(load=("module",), dump=("filter", "override"), slab_only=True)
_SLAB_SPARING = InjectionMethods(
    load=("module",), dump=("filter", "override"), slab_only=True, spare_leak_detector=True
)
_OVERRIDE = InjectionMethods(load=("override",), dump=("override",))

INJECTION_METHODS = {
    "kg2616-32": _OVERRIDE,
    "kg2616-64": _OVERRIDE,
    "kg2625-32": _SLAB,
    "kg2625-64": _SLAB,
    "kg2632-64": _OVERRIDE,
    "kg313-64": _SLAB_SPARING,
    "kg44-64": _SLAB_SPARING,
    "kg54-64": _SWEEP,
    "kg515-32": _SWEEP,
    "kg515-64": _SWEEP,
    "kg617-64": _SWEEP,
}
"""What each debug base survives, by guest id: 2.6.16 has no injector, and on 2.6.32 the
kernel itself writes to freed memory after a failed allocation inside ``vmalloc``."""

FAULT_INJECTION_GUESTS = tuple(INJECTION_METHODS)
"""The ``allocation-failure`` scenario's guests: a literal, so that collection reads no asset."""


def stability_guests() -> "list[str]":
    """Return the guests of the stability lane: every published image but the kernel-gcov twins."""
    return buildable_guests()


def memory_guests() -> "list[str]":
    """Return the guests whose loss of memory is compared with a control boot's: the debug bases.

    The plain images run the same library code, and the debug images find more. From 2.6.32 on
    their leak detector sees a lost block of any size; what grows and is still in use, and any
    loss on the older ones, only the comparison sees.
    """
    return round_trip_guests()


@dataclass(frozen=True)
class MemoryBoot:
    """The boot a guest's memory is judged in, where its ordinary boots are too short for that.

    Its lock prover is off from before the first round, in the control boot too, so the most
    rounds the guest's other boots may run do not hold for it.
    """

    rounds: int
    timeout_s: int
    """The bound on its test. Under emulation 150 rounds of 3.13's debug guest took 380 s
    (measured 2026-12-31), and the first test also builds and runs the control boot."""


MEMORY_BOOTS = {"kg313-64": MemoryBoot(rounds=700, timeout_s=7200)}
"""The guests whose ordinary boots have no memory verdict.

3.13's debug guest stops at 150 rounds, and there half-empty pages of the leak detector's own
records weigh too much: 4 of 22 boots with gcc were over the limit, and far longer boots showed no
steady leak. The lock prover does not last that long. With it off, 16 boots ran 700 rounds and
logged no fault; of 16 that ran 1,000, 8 filled another of its tables (measured 2027-01-01)."""

PLANTED_LEAKS = {"kg2616-32": 4096, "kg2625-64": 8192}
"""The guests the memory check is proved on, and the bytes each round loses there on purpose.

Neither has a leak detector, which would report the loss too. One runs 300 rounds and the other
150. Over them the loss is 1,000 and 800 KiB, more than the limit even in a boot that loses
400 KiB less than its control: on these two 180 KiB less was the most (2027-01-02)."""


def planted_leak_guests(compiler: str) -> "list[str]":
    """Return the guests of :data:`PLANTED_LEAKS` that a run with *compiler* proves the check on.

    The check does not depend on the compiler, so one of them proves it.
    """
    return list(PLANTED_LEAKS) if compiler == DEFAULT_COMPILER else []


def chaos_guests(scenario: str) -> "list[str]":
    """Return the guests *scenario* runs on, in recipe order; a ValueError for no scenario."""
    if scenario not in SCENARIOS:
        raise ValueError(f"{scenario!r} is no scenario; they are {', '.join(SCENARIOS)}")
    if scenario == "allocation-failure":
        return list(FAULT_INJECTION_GUESTS)
    return buildable_guests() if scenario in ON_PLAIN_GUESTS_TOO else round_trip_guests()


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
