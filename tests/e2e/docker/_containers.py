"""Throwaway containers on the bed's docker parent, and otto hosts of them.

Shared by the docker e2e files that start a plain ``docker run`` container on
test3 and drive it through :class:`~otto.host.docker_host.DockerContainerHost`,
with no compose project: one way to run a line on the parent, one way to
start and remove such a container, one way to build the container's host, and
one way to drive it.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from typing import TypeVar

from otto.host.docker_host import DockerContainerHost
from otto.logger.mode import LogMode
from tests._fixtures._host_pool import DOCKER_HOST, docker_host_lease
from tests._fixtures.labdata import make_host

_T = TypeVar("_T")


async def on_parent(cmd: str) -> str:
    """Run *cmd* on the docker parent (test3) through a host of its own; return its output."""
    parent = make_host(DOCKER_HOST)
    try:
        result = await parent.exec(cmd, timeout=120)
    finally:
        await parent.close()
    return result.output


def container_host(parent, container: str, **kwargs) -> DockerContainerHost:
    """The otto host of the container named *container* on *parent*, logging quietly."""
    return DockerContainerHost(
        parent=parent,
        container_id=container,
        project="project1",
        service="api",
        compose_project="otto-ident-e2e",
        log=LogMode.QUIET,
        **kwargs,
    )


@contextmanager
def throwaway_container(prefix: str, image: str) -> Iterator[str]:
    """Lease test3 and start a container of *image* named ``<prefix><random>``; remove it after.

    Yields the container's name. *image* must already be on test3 (the bed's
    warm-up pulls it; test3 has no internet).
    """
    name = f"{prefix}{uuid.uuid4().hex[:8]}"
    with docker_host_lease():
        try:
            out = asyncio.run(
                on_parent(f"docker run -d --name {name} {image} sleep 900 >/dev/null && echo up")
            )
            assert "up" in out, f"could not start {name} from {image} on {DOCKER_HOST}:\n{out}"
            yield name
        finally:
            asyncio.run(on_parent(f"docker rm -f {name} >/dev/null 2>&1; true"))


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
