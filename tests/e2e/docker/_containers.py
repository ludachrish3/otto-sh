"""Throwaway containers on the bed's docker parent, and otto hosts of them.

Shared by the docker e2e files that start a plain ``docker run`` container on
test3 and drive it through :class:`~otto.host.docker_host.DockerContainerHost`,
with no compose project: one way to run a line on the parent and one way to
build the container's host.
"""

from __future__ import annotations

from otto.host.docker_host import DockerContainerHost
from otto.logger.mode import LogMode
from tests._fixtures._host_pool import DOCKER_HOST
from tests._fixtures.labdata import make_host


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
