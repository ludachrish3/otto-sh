"""Throwaway containers on the bed's docker parents, and otto hosts of them.

Shared by the docker e2e files that start a plain ``docker run`` container on
test3 and drive it through :class:`~otto.host.docker_host.DockerContainerHost`,
with no compose project, and by the conformance suite's container cells
(``tests/conformance/_container_cells.py``): one way to run a line on the
parent, one way to start and remove such a container, one way to build the
container's host, and one way to drive it.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from typing import TypeVar

from otto.host.docker_host import DockerContainerHost
from otto.host.host import BaseHost
from otto.logger.mode import LogMode
from tests._fixtures._host_pool import DOCKER_HOST, docker_host_lease
from tests._fixtures.labdata import make_host

_T = TypeVar("_T")

_LOG = logging.getLogger(__name__)

_DOCKER_TIMEOUT_S = 120
"""How long one ``docker`` command on the parent may take: a runaway bound, read by no assertion."""

_ABSENT = "No such container"
"""What docker says when asked to remove a container that does not exist."""


async def on_docker_host(body: Callable[[BaseHost], Awaitable[_T]]) -> _T:
    """Run *body(parent)* on a fresh host of the docker parent (test3); close it after."""
    parent = make_host(DOCKER_HOST)
    try:
        return await body(parent)
    finally:
        await parent.close()


async def on_parent(cmd: str) -> str:
    """Run *cmd* on the docker parent (test3) through a host of its own; return its output."""

    async def run(parent: BaseHost) -> str:
        return (await parent.exec(cmd, timeout=_DOCKER_TIMEOUT_S)).output

    return await on_docker_host(run)


async def start_container(
    parent: BaseHost,
    image: str,
    name: str,
    *,
    sleep_s: int = 900,
    user: "str | None" = None,
    options: str = "",
) -> str:
    """Start a container of *image* named *name* on *parent*, running ``sleep``; return its id.

    *image* must already be on *parent* (the host's own setup pulls it:
    ``images`` of scripts/bed/hosts.json). *sleep_s* is how long the container lives if
    nothing removes it. *user*, when given, is ``docker run --user``'s value
    (``"1000:1000"``); otherwise the image's default user runs it. *options* are more
    words for ``docker run``, as they stand on its command line.

    Raises:
        RuntimeError: ``docker run`` did not succeed; its output is in the message.
    """
    given = f" --user {user}" if user else ""
    given += f" {options}" if options else ""
    result = await parent.exec(
        f"docker run -d --name {name}{given} {image} sleep {sleep_s}", timeout=_DOCKER_TIMEOUT_S
    )
    # The id is the last line docker prints; a warning may come before it.
    lines = [line for line in result.output.splitlines() if line.strip()]
    if not result.status.is_ok or not lines:
        raise RuntimeError(f"could not start {name} from {image} on {parent.id}:\n{result.output}")
    return lines[-1].strip()


async def remove_container(parent: BaseHost, name: str) -> None:
    """Remove the container *name* (or id) on *parent*, running or not.

    A container that is not there counts as removed: a start can fail before
    docker created anything, and the removal after it still runs. Newer docker
    answers ``rm -f`` of an absent name with success; older docker fails it
    with :data:`_ABSENT` in its output, which is taken as the same answer.

    Raises:
        RuntimeError: ``docker rm -f`` did not succeed; its output is in the message.
    """
    result = await parent.exec(f"docker rm -f {name}", timeout=_DOCKER_TIMEOUT_S)
    if not result.status.is_ok and _ABSENT not in result.output:
        raise RuntimeError(f"could not remove {name} on {parent.id}:\n{result.output}")


async def remove_each(parent: BaseHost, names: "list[str]") -> "dict[str, str]":
    """Remove each of *names* on *parent*, each tried whatever another's removal did.

    A name no container carries counts as removed (:func:`remove_container`).
    Returns the names whose removal failed, each with its failure.
    """
    failed: "dict[str, str]" = {}
    for name in names:
        # One try per name, inside the loop on purpose: every name is tried.
        try:
            await remove_container(parent, name)
        except Exception as exc:  # noqa: BLE001, PERF203 -- try every name; all are returned
            failed[name] = repr(exc)
    return failed


async def container_names(parent: BaseHost, prefix: str) -> "list[str]":
    """The names of every container on *parent*, running or not, that start with *prefix*.

    docker's ``name`` filter matches anywhere in the name, so it only narrows
    the listing; the prefix is checked here.
    """
    result = await parent.exec(
        f"docker ps -a --filter 'name={prefix}' --format '{{{{.Names}}}}'",
        timeout=_DOCKER_TIMEOUT_S,
    )
    if not result.status.is_ok:
        raise RuntimeError(f"could not list containers on {parent.id}:\n{result.output}")
    return [line.strip() for line in result.output.splitlines() if line.strip().startswith(prefix)]


def container_host(
    parent, container: str, *, log: LogMode = LogMode.QUIET, **kwargs
) -> DockerContainerHost:
    """The otto host of the container named *container* on *parent*, logging at *log*."""
    return DockerContainerHost(
        parent=parent,
        container_id=container,
        project="project1",
        service="api",
        compose_project="otto-ident-e2e",
        log=log,
        **kwargs,
    )


def container_host_id(parent: BaseHost) -> str:
    """The id otto gives the host of any container :func:`container_host` reaches on *parent*.

    Read off a host built over *parent* and never opened: the id is the parent's and the
    compose names, not the container's own name.
    """
    return container_host(parent, "never-started").id


@contextmanager
def throwaway_container(prefix: str, image: str) -> Iterator[str]:
    """Lease test3 and start a container of *image* named ``<prefix><random>``; remove it after.

    Yields the container's name. *image* must already be on test3 (test3's own
    setup pulls it: ``images`` of scripts/bed/hosts.json).
    """
    name = f"{prefix}{uuid.uuid4().hex[:8]}"

    def remove() -> None:
        asyncio.run(on_docker_host(lambda parent: remove_container(parent, name)))

    with docker_host_lease(), cleaned_up_by(remove):
        asyncio.run(on_docker_host(lambda parent: start_container(parent, image, name)))
        yield name


@contextmanager
def cleaned_up_by(remove: Callable[[], None]) -> Iterator[None]:
    """Run *remove* after the block, keeping the block's own failure the one raised.

    When the block raised, *remove* still runs; if it fails too, its failure is
    logged and the block's is raised. When the block did not raise, a failing
    *remove* raises.
    """
    try:
        yield
    except BaseException:
        try:
            remove()
        except Exception:  # noqa: BLE001 - any cleanup failure is logged; the body's is raised
            _LOG.exception("cleanup failed after an earlier error, which is the one raised")
        raise
    remove()


async def on_container(container: str, body: Callable[[DockerContainerHost], Awaitable[_T]]) -> _T:
    """Run *body(host)* on a fresh host of *container* and return its value; close both hosts."""
    parent = make_host(DOCKER_HOST)
    host = container_host(parent, container)
    try:
        return await body(host)
    finally:
        try:
            await host.close()
        finally:
            await parent.close()
