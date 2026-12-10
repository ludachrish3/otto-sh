"""The wave runner: install and uninstall in layers, by ``install_order``.

THE ONE place install and uninstall order is decided. ``Host.install`` and
``Host.uninstall`` call it with one host and the project walk calls it with
each phase's hosts; the per-host steps stay host methods
(:meth:`~otto.host.host.BaseHost._not_installed`,
:meth:`~otto.host.host.BaseHost._stage_each`,
:meth:`~otto.host.host.BaseHost.install_product`,
:meth:`~otto.host.host.BaseHost.uninstall_product`), so a host class can
still specialise a step.

**The concurrency rule.** Concurrency is across hosts only. On one host every
layer runs that host's products one after another: no two operations ever
share a host's session concurrently. Every host runs each layer at the same
time as the others.

**Install layers.** Each finishes on every host before the next starts:

1. *check*: every host asks which of its products are not installed;
2. *stage*: every pending product of every order is staged;
3. *install waves*: one per distinct ``install_order``, lowest first; within a
   wave a host installs its products in declaration order.

A host whose check or stage fails drops out of the layers with that failure;
the other hosts carry on to the install waves, so one stopped container or
unreachable host does not hold up the rest of the lab. In the install waves
a host stops at its own first failure and drops out; the rest of the running
wave finishes on the other hosts. By default they carry on through every
later wave; with ``halt_on_failure`` (the project's
``halt_install_on_failure``), an install failure on any host starts no later
wave on any host. ``stage_only`` stops after the stage layer.

**Uninstall layers**: product logs from every host, then the waves highest
order first (a host's products of a wave in reverse declaration order), then
debug logs. Best-effort: every product of every wave is attempted on every
host whatever failed before it.

**Failure.** A running layer or wave always finishes on every host: nothing
is cancelled, and an exception raised by one host's step is that step's
failure (``Status.Error``), not a cancellation of its siblings; its
traceback is logged at debug level. A host's
reported result is chosen by POSITION, never by execution order: the failing
product declared first, then a failed log haul (uninstall). Results are
returned whole and read only through ``status`` / ``is_ok``, so a dry run's
:class:`~otto.result.NotRunResult` passes through unread.
"""

import logging
from collections.abc import Awaitable, Hashable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Protocol, TypeVar

from ..result import Result
from ..utils import Status
from .product import _owned_by

if TYPE_CHECKING:
    from .host import BaseHost, Host
    from .product import Product

logger = logging.getLogger(__name__)

_T = TypeVar("_T")


class _Ordered(Protocol):
    """Anything with an ``install_order``: a product, or the preview's entry for one."""

    @property
    def install_order(self) -> int: ...


_O = TypeVar("_O", bound=_Ordered)
_K = TypeVar("_K", bound=Hashable)

_SUCCESS = Result(status=Status.Success)


def wave_orders(products: Iterable[_Ordered]) -> list[int]:
    """Return the distinct ``install_order`` values of *products*, ascending.

    The preview groups its entries (:class:`~otto.project.plan.ProductPlanEntry`)
    with this same function, so a run and its dry run cannot disagree.
    """
    return sorted({p.install_order for p in products})


def in_wave(products: Sequence[_O], order: int) -> list[_O]:
    """Return *products* whose ``install_order`` is *order*, in declaration order."""
    return [p for p in products if p.install_order == order]


def wave_sequence(
    work: Mapping[_K, Sequence[_O]], *, install: bool
) -> list[tuple[int, dict[_K, list[tuple[int, _O]]]]]:
    """Return the waves of *work* (per key, its items in declaration order) in run order.

    THE one place the direction is decided, for the runner and the preview
    alike: install runs the lowest order first and a key's items of a wave in
    declaration order; uninstall runs the highest first and a key's items of a
    wave in reverse. Each item comes with its declaration position among its
    own key's items (one object may sit under several keys). A key with nothing
    in a wave is absent from it.
    """
    orders = wave_orders(item for items in work.values() for item in items)
    if not install:
        orders.reverse()
    sequence: list[tuple[int, dict[_K, list[tuple[int, _O]]]]] = []
    for order in orders:
        members: dict[_K, list[tuple[int, _O]]] = {}
        for key, items in work.items():
            positions = {id(item): i for i, item in enumerate(items)}
            wave = [(positions[id(item)], item) for item in in_wave(items, order)]
            if wave:
                members[key] = wave if install else wave[::-1]
        sequence.append((order, members))
    return sequence


def distinct_orders(hosts: "Sequence[Host]", owner: str | None) -> int:
    """Count the distinct ``install_order`` values over *hosts*' *owner*-scoped products."""
    return len(wave_orders(p for host in hosts for p in _owned_products(host, owner)))


def _owned_products(host: "Host", owner: str | None) -> "list[Product]":
    """Return *host*'s *owner*-scoped products as the runner reads them.

    Through the host's own ``_owned_products``, so a class that specialises it
    counts the same way the run walks; a ``Host`` that is no ``BaseHost`` (and
    so has no such method) is scoped by the same filter.
    """
    owned = getattr(host, "_owned_products", None)
    return owned(owner) if owned is not None else _owned_by(host.products, owner)


async def _layer(steps: Sequence[Awaitable[_T]], hosts: "Sequence[Host]") -> list[_T | Exception]:
    """Run one layer's per-host *steps* concurrently; every step finishes, none is cancelled.

    One host after another when the run has concurrency off (``otto.fan_out``).
    *hosts* are the hosts the steps run on, in the same order: each step logs
    in its host's lane.

    An ``Exception`` a step raises comes back in its slot. Anything else (a
    ``CancelledError`` raised by a step) is re-raised once the layer is done.
    """
    kept: list[_T | Exception] = []
    from ..fan_out import fan_out  # at the call: only a run that fans out loads it

    lanes = [host.id for host in hosts]
    for outcome in await fan_out(steps, return_exceptions=True, lanes=lanes):
        if isinstance(outcome, BaseException) and not isinstance(outcome, Exception):
            raise outcome
        kept.append(outcome)
    return kept


def _raised(host_id: str, step: str, exc: Exception, name: str | None = None) -> Result:
    """Return the Error result standing for *exc*, logging its traceback at debug level.

    *host_id* and *step* (``check``, ``install``, ...) say where it was
    raised; *name* is the product it was raised for, if any.
    """
    where = f"{name} {step}" if name else step
    logger.debug("%s: the %s raised", host_id, where, exc_info=exc)
    return Result(status=Status.Error, msg=f"{name}: {exc!r}" if name else repr(exc))


async def _each(
    host: "BaseHost",
    products: Sequence[tuple[int, "Product"]],
    *,
    install: bool,
) -> list[tuple[int, Result]]:
    """Run one host's products of one wave one after another; return ``(position, result)``.

    Install stops at the host's first failure; uninstall attempts every product.
    """
    outcomes: list[tuple[int, Result]] = []
    step, done = ("install", "installed") if install else ("uninstall", "uninstalled")
    for position, product in products:
        try:
            if install:
                result = await host.install_product(product)
            else:
                result = await host.uninstall_product(product)
        except Exception as exc:  # noqa: BLE001 - a raised step is that product's failure
            result = _raised(host.id, step, exc, product.name)
            # The step raised before its own outcome line: the line is said here.
            host._log_outcome(product.name, done, result)  # noqa: SLF001 — the host's line
        outcomes.append((position, result))
        if install and not result.is_ok:
            break
    return outcomes


def _stopped(what: str, products: Sequence["Product"]) -> Result:
    """Return the Skipped result of a host whose *what* of *products* another host stopped."""
    names = ", ".join(p.name for p in products)
    return Result(
        status=Status.Skipped, msg=f"{what} of {names}: stopped after a failure on another host"
    )


def _first_by_position(outcomes: Iterable[tuple[int, Result]]) -> Result | None:
    """Return the failed result with the earliest declaration position, or ``None``."""
    failed = [(position, result) for position, result in outcomes if not result.is_ok]
    return min(failed, key=lambda pair: pair[0])[1] if failed else None


async def _waves(
    hosts: "Sequence[BaseHost]",
    work: "dict[str, list[Product]]",
    *,
    install: bool,
    halt_on_failure: bool = False,
) -> dict[str, list[tuple[int, Result]]]:
    """Run the waves over *work* (per host id, its products in declaration order).

    Ascending for install, descending for uninstall, whose waves also take a
    host's products in reverse. Each outcome keeps its product's declaration
    position. On install a host that failed sits out every later wave; with
    *halt_on_failure*, no later wave starts on any of *hosts* once one has
    failed. Uninstall runs them all. A host with nothing in a wave sits it
    out.
    """
    outcomes: dict[str, list[tuple[int, Result]]] = {host.id: [] for host in hosts}
    failed: set[str] = set()
    for _order, members in wave_sequence(work, install=install):
        running = [
            (host, members[host.id])
            for host in hosts
            if host.id in members and host.id not in failed
        ]
        done = await _layer(
            [_each(host, wave, install=install) for host, wave in running],
            [host for host, _wave in running],
        )
        for (host, wave), outcome in zip(running, done, strict=True):
            # _each catches its products' exceptions; one escaping its own
            # bookkeeping is charged to the wave's first product.
            outcomes[host.id].extend(
                [(wave[0][0], _raised(host.id, "wave", outcome, wave[0][1].name))]
                if isinstance(outcome, Exception)
                else outcome
            )
        if install:
            failed |= {h for h, pairs in outcomes.items() if any(not r.is_ok for _, r in pairs)}
            if halt_on_failure and failed:
                break
    return outcomes


async def install_layers(
    hosts: "Sequence[BaseHost]",
    *,
    owner: str | None,
    stage_only: bool = False,
    halt_on_failure: bool = False,
) -> dict[str, Result]:
    """Check, stage, then install *hosts*' *owner*-scoped products wave by wave.

    A host whose check raises, or whose stage fails, drops out with that
    failure; the other hosts carry on (Chris, 2026-12-04). A host whose
    install fails stops there and drops out of the later waves. By default
    the other hosts carry on through every later wave; *halt_on_failure*
    (the project's ``halt_install_on_failure``) starts no later wave on any
    host after an install failure. Check and stage failures never stop
    later waves. Returns each host's result, keyed by host id in fleet
    order: its failure (an exception already turned into an Error result);
    else Skipped, naming the products an install failure on another host
    kept from being installed; else Success.
    """
    results: dict[str, Result] = {host.id: _SUCCESS for host in hosts}

    checked = await _layer([host._not_installed(owner) for host in hosts], hosts)  # noqa: SLF001
    pending: dict[str, list[Product]] = {}
    for host, outcome in zip(hosts, checked, strict=True):
        if isinstance(outcome, Exception):
            results[host.id] = _raised(host.id, "check", outcome)
        elif outcome:
            pending[host.id] = outcome

    staging = [host for host in hosts if host.id in pending]
    staged = await _layer(
        [host._stage_each(pending[host.id]) for host in staging],  # noqa: SLF001
        staging,
    )
    for host, outcome in zip(staging, staged, strict=True):
        result = _raised(host.id, "stage", outcome) if isinstance(outcome, Exception) else outcome
        if not result.is_ok:
            results[host.id] = result
            del pending[host.id]
    if stage_only:
        return results

    installing = [host for host in hosts if host.id in pending]
    done = await _waves(installing, pending, install=True, halt_on_failure=halt_on_failure)
    for host in installing:
        failure = _first_by_position(done[host.id])
        attempted = {position for position, _ in done[host.id]}
        left = [p for i, p in enumerate(pending[host.id]) if i not in attempted]
        if failure is not None:
            results[host.id] = failure
        elif left:
            results[host.id] = _stopped("install", left)
    return results


async def uninstall_layers(
    hosts: "Sequence[BaseHost]",
    *,
    owner: str | None,
    get_product_logs: bool = True,
    get_debug_logs: bool = True,
) -> dict[str, Result]:
    """Gather product logs, uninstall *owner*'s products wave by wave, gather debug logs.

    Best-effort: every product of every wave is attempted on every host,
    whatever failed before it. Returns each host's result keyed by host id
    in fleet order: the failing product declared first, else a failed product
    log haul, else a failed debug log haul, else Success.
    """
    hauls: dict[str, Result] = {host.id: _SUCCESS for host in hosts}
    debug: dict[str, Result] = {host.id: _SUCCESS for host in hosts}

    if get_product_logs:
        hauled = await _layer([host.get_product_logs(owner=owner) for host in hosts], hosts)
        for host, outcome in zip(hosts, hauled, strict=True):
            hauls[host.id] = (
                _raised(host.id, "product log haul", outcome)
                if isinstance(outcome, Exception)
                else outcome
            )

    work = {host.id: host._owned_products(owner) for host in hosts}  # noqa: SLF001
    done = await _waves(hosts, work, install=False)

    if get_debug_logs:
        fetched = await _layer([host.get_debug_logs() for host in hosts], hosts)
        for host, outcome in zip(hosts, fetched, strict=True):
            debug[host.id] = (
                _raised(host.id, "debug log haul", outcome)
                if isinstance(outcome, Exception)
                else outcome
            )

    results: dict[str, Result] = {}
    for host in hosts:
        failure = _first_by_position(done[host.id])
        if failure is None:
            failure = next((r for r in (hauls[host.id], debug[host.id]) if not r.is_ok), None)
        results[host.id] = failure if failure is not None else _SUCCESS
    return results
