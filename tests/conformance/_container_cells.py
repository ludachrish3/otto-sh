"""The bed's container cells: a container the suite starts on an ssh parent, as a cell.

A container is not a lab element. Nothing in ``tests/_fixtures/lab_data/``
declares one, so the bed resolver's readers (``host_data``,
``bed_vocabulary``, the ``BED_SUDO`` facts, ``_login_cred``) have nothing to
read for it and are never asked. Each cell is stated here instead, by a
:class:`ContainerCell` descriptor: the image, the parent whose docker daemon
runs it, and the userland the image holds. Two images cover both userlands
the bed holds (BusyBox's ash and GNU's bash) and two parents cover both docker
daemons the bed's tests use; image and parent are confounded on purpose, so a
red names the pair.

DRAWN ONLY BY A MODULE THAT OPTS IN, with ``CONTAINER_CELLS = True``
(``tests/conformance/conftest.py``, ``pytest_generate_tests``). The cells are
added to a copy of the venue's space for that module alone, so every other
contract draws what it drew before they existed. They are bed cells only:
the hermetic venue has no docker parent, and :func:`container_space` is empty
there.

UNPUBLISHED. A container's element is in no profile column of the support
matrix (``tests/conformance/_observation.py``, ``profile_for``), so its
records name no profile and the collator discards them.

THE CONTAINERS. One per element per xdist worker, started by the first item
that opens the cell on that worker and reused by the rest: a container's
start costs seconds and holds no per-item state a contract reads. Each is
named ``otto-conformance-e2e-<element>-<worker>-<8 hex>``. Before one starts,
every container on that parent whose name starts with this element's and
this worker's prefix is removed: a run that was killed left it, and no other
worker's name starts with that prefix. At the end of the session each worker
removes the containers it started (:func:`remove_started`). The ``-e2e-``
fragment keeps every name inside ``tests/_fixtures/docker_reap.py``'s
``ORPHAN_FRAGMENTS``, so the bed reap removes one a crash left behind. No
host-pool lease is taken: the other bed cells take none either, and the
container is this worker's alone.

Per item, the opener builds the parent through the bed's own opener, pinned to
``ssh`` (the container's ``run`` channel rides the parent's ssh connection),
and the container's host over it, logging at ``NORMAL`` so the frame check
reads what a person would; both are closed when the item ends.
"""

import asyncio
import contextlib
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from functools import partial
from typing import Any

import pytest

from otto.host.host import BaseHost
from otto.logger.mode import LogMode
from tests._fixtures.bed_images import ALPINE, CENTOS
from tests._fixtures.docker_reap import REAP_FIXTURE
from tests._fixtures.profiles import Cell
from tests.conformance._bed import _POSIX_SCRATCH_DIR, _opener_for, _scratch_for, ssh_default_cell
from tests.conformance._entry import CONTAINER
from tests.conformance._resolved import ResolvedCell
from tests.conformance._venue import BED, current_venue
from tests.conformance._vocabulary import vocabulary_for
from tests.e2e.docker._containers import (
    container_host,
    container_names,
    remove_container,
    remove_each,
    start_container,
)

BED_CONTAINER = "bed-container"
"""The venue kind of a container cell: what its label starts with."""

NAME_PREFIX = "otto-conformance-e2e-"
"""What every container this module starts is named after; carries the reap's ``-e2e-``."""

_LIFETIME_S = 86400
"""How long a container sleeps if nothing removes it: a day, longer than any run."""


@dataclass(frozen=True)
class ContainerCell:
    """One container cell, as stated: no lab entry holds it."""

    element: str
    """The cell's element: no ``:``, which a cell label separates its fields with."""

    image: str
    """The image the container runs; the parent's setup pulls it (``images`` in hosts.json)."""

    parent: str
    """The bed element whose docker daemon runs the container, reached over ``ssh``."""

    userland: str
    """The image's userland, in :func:`~tests.conformance._vocabulary.vocabulary_for`'s
    spelling: what the contracts' commands are asked in."""


CONTAINER_CELLS: "tuple[ContainerCell, ...]" = (
    ContainerCell(
        element="alpine320-on-test3", image=ALPINE, parent="test3", userland="busybox-1.36.1"
    ),
    ContainerCell(element="centos7-on-test1", image=CENTOS, parent="test1", userland="gnu"),
)


def worker() -> str:
    """This process's xdist worker id, or ``master`` outside xdist (xdist's own spelling)."""
    return os.environ.get("PYTEST_XDIST_WORKER", "master")


def name_prefix(element: str, worker_id: str) -> str:
    """The name prefix of every container *worker_id* starts for *element*."""
    return f"{NAME_PREFIX}{element}-{worker_id}-"


@dataclass(frozen=True)
class _Owned:
    """A container this worker asked a parent to start: where, and its name."""

    parent: str
    name: str


_OWNED: "list[_Owned]" = []
"""Every container this worker asked to start, recorded BEFORE the start is sent.

A start that fails part way (the daemon created the container, then the
command failed or timed out) can still leave the container behind, so the
session-end removal reads this list, never the reuse cache."""

_STARTED: "dict[str, str]" = {}
"""This worker's running containers, element -> name, filled only after a start
succeeds: what later items reuse. Only the name is kept: hosts are per item."""


async def remove_stale(parent: BaseHost, element: str, worker_id: str) -> "list[str]":
    """Remove every container on *parent* named with *element*'s and *worker_id*'s prefix.

    Returns the names removed. Another worker's or another element's names do
    not start with the prefix, so they are never removed here.
    """
    stale = await container_names(parent, name_prefix(element, worker_id))
    for name in stale:
        await remove_container(parent, name)
    return stale


async def _ensure_started(parent: BaseHost, spec: ContainerCell) -> str:
    """The name of this worker's container of *spec*, starting it on *parent* if none is."""
    started = _STARTED.get(spec.element)
    if started is not None:
        return started
    worker_id = worker()
    await remove_stale(parent, spec.element, worker_id)
    name = f"{name_prefix(spec.element, worker_id)}{uuid.uuid4().hex[:8]}"
    _OWNED.append(_Owned(parent=spec.parent, name=name))
    await start_container(parent, spec.image, name, sleep_s=_LIFETIME_S)
    _STARTED[spec.element] = name
    return name


def _open_parent(element: str) -> "AbstractAsyncContextManager[BaseHost]":
    """Open the container parent *element* over ssh through the bed's own opener."""
    return _opener_for(ssh_default_cell(element))()


@contextlib.asynccontextmanager
async def _container_over(
    parent: str, name_of: "Callable[[BaseHost], Awaitable[str]]"
) -> "AsyncIterator[BaseHost]":
    """The host of the container *name_of* names, over the parent element *parent*.

    The one open of a container cell's host: the parent *parent* through
    :func:`_open_parent`, then the container's host over it at ``NORMAL``. The container's
    host is closed before its parent's: it rides the parent's connection.
    """
    async with _open_parent(parent) as parent_host:
        name = await name_of(parent_host)
        async with container_host(parent_host, name, log=LogMode.NORMAL) as host:
            yield host


def _opener(spec: ContainerCell) -> "Callable[[], AbstractAsyncContextManager[BaseHost]]":
    """Open *spec*'s container host over its parent, starting the container on first use."""

    async def started(parent: BaseHost) -> str:
        return await _ensure_started(parent, spec)

    return partial(_container_over, spec.parent, started)


def _spec_of(element: str) -> ContainerCell:
    """The descriptor of the container cell *element*."""
    spec = next((one for one in CONTAINER_CELLS if one.element == element), None)
    if spec is None:
        raise ValueError(f"{element!r} is not a container cell: {CONTAINER_CELLS}")
    return spec


async def ensure_running(element: str) -> "tuple[str, str]":
    """This worker's container of the cell *element*, started if none is: its parent and name.

    For a caller that hands the container to another process
    (:func:`open_running`), which must not start one of its own.
    """
    spec = _spec_of(element)
    async with _open_parent(spec.parent) as parent:
        return spec.parent, await _ensure_started(parent, spec)


def open_running(parent: str, name: str) -> "AbstractAsyncContextManager[BaseHost]":
    """The host of the running container *name* on the bed element *parent*; starts nothing."""

    async def named(_parent: BaseHost) -> str:
        return name

    return _container_over(parent, named)


def _resolved(spec: ContainerCell) -> ResolvedCell:
    """*spec* as a cell: its parent's ssh pair, and the facts a container states.

    No proxied login, no password sudo, no second user and no proxy users:
    the container is entered as the image's default user (root in both
    images), with none of a lab entry's creds.
    """
    parent_cell = ssh_default_cell(spec.parent)
    return ResolvedCell(
        cell=Cell(spec.element, parent_cell.term, parent_cell.transfer),
        kind=BED_CONTAINER,
        open_host=_opener(spec),
        remote_scratch=_scratch_for(_POSIX_SCRATCH_DIR),
        vocabulary=vocabulary_for(userland=spec.userland, element=spec.element),
        family=CONTAINER,
        parent=spec.parent,
    )


def container_space() -> "list[ResolvedCell]":
    """The container cells, in :data:`CONTAINER_CELLS` order; empty outside the bed venue."""
    if current_venue() != BED:
        return []
    return [_resolved(spec) for spec in CONTAINER_CELLS]


async def _remove_on(parent_element: str, names: "list[str]") -> "dict[str, str]":
    """Open *parent_element* through the bed's opener and :func:`remove_each` of *names* there."""
    async with _open_parent(parent_element) as parent:
        return await remove_each(parent, names)


def remove_started() -> None:
    """Remove every container this worker asked to start, then forget them. Called at session end.

    Every name in :data:`_OWNED`, including one whose start failed. Runs its
    own event loop: the session's have all closed by then. Each parent and
    each name on it is tried whether or not another failed; a name whose
    removal failed stays in :data:`_OWNED`, and every failure is named in the
    one error raised after all have run.
    """
    by_parent: "dict[str, list[str]]" = {}
    for owned in _OWNED:
        by_parent.setdefault(owned.parent, []).append(owned.name)
    _OWNED.clear()
    _STARTED.clear()
    failures: "list[str]" = []
    for parent, names in by_parent.items():
        # One try per parent, inside the loop on purpose: a parent that cannot
        # be opened keeps all its names, and the next parent is still tried.
        try:
            failed = asyncio.run(_remove_on(parent, names))
        except Exception as exc:  # noqa: BLE001 -- try every parent; all are named below
            failed = dict.fromkeys(names, repr(exc))
        _OWNED.extend(_Owned(parent=parent, name=name) for name in failed)
        failures += [f"{parent} {name}: {why}" for name, why in failed.items()]
    if failures:
        raise RuntimeError(
            "could not remove this worker's conformance containers: " + "; ".join(failures)
        )


def _sweeps(item: Any) -> bool:
    """Whether *item*'s fixture closure holds the orphan sweep (:data:`REAP_FIXTURE`)."""
    return REAP_FIXTURE in getattr(item, "fixturenames", ())


def _on_a_container_cell(item: Any) -> bool:
    """Whether *item* is parametrized over a container cell, read off its params or its nodeid."""
    callspec = getattr(item, "callspec", None)
    resolved = getattr(callspec, "params", {}).get("resolved_cell") if callspec else None
    if isinstance(resolved, ResolvedCell):
        return resolved.kind == BED_CONTAINER
    return f"[{BED_CONTAINER}[" in item.nodeid


def refuse_mixed_selection(items: "Sequence[Any]") -> None:
    """Refuse a selection holding a container-cell item and an item that runs the orphan sweep.

    The integration tree's orphan sweep (``tests/_fixtures/docker_reap.py``,
    run by the session fixture :data:`REAP_FIXTURE` in
    ``tests/integration/conftest.py``, which only the items requesting it
    run) removes every container whose name carries ``-e2e-``, running or not,
    and the container cells keep one running across items with no host-pool
    lease. In one session the sweep would remove them under the items using
    them. Decided from the items' fixture closures alone, with no host reached.

    Raises:
        pytest.UsageError: both kinds of item are selected; names one of each.
    """
    container = next((item for item in items if _on_a_container_cell(item)), None)
    sweeping = next((item for item in items if _sweeps(item)), None)
    if container is not None and sweeping is not None:
        raise pytest.UsageError(
            f"this selection holds a conformance item on a container cell "
            f"({container.nodeid}) and an item that runs the integration tree's docker "
            f"orphan sweep ({sweeping.nodeid}), which removes the containers the container "
            f"cells keep running; run the two in separate sessions."
        )
