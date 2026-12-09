"""Containers: a compose service's container, reached through ``docker`` on its parent host.

A container has no transport of its own here: otto types ``docker exec``
lines on its parent (``scripts_docker``). Two parents, each the base world
and host of its own scenario module: ``unix-ssh`` and the local host.

The kinds of user: none (the image's own ``USER``), the service's declared
user (a variant: the declaration is a fact of the host as built), and a
user named on the call. A user the container does not have is answered by
the recognisers (``scripts_docker``) but is not a kind of the record.
"""

from ._files import Files
from ._world import BEFORE_FIRST_LINE, Account, Container, World, app_programs
from .scenarios import Scenario, UserKind

CONTAINER_ID = "4f1c9a7e2b3d" + "5a60c8e1f2d3b4a5968778695a4b3c2d1e0f9a8b7c6d5e4f3a2b"
"""The running container's full id, as ``docker compose ps -q`` gives it and otto types it."""
SERVICE = "api"
PROJECT = "shop"
IMAGE_USER = "app"
"""The image's ``USER``: who ``docker exec`` runs as with no ``-u``."""
DECLARED = "svc"
"""The user the service declares (``users = {...}``) in the ``declared`` variant."""
NAMED = "worker"
"""A user the container has, named on a call."""
UNKNOWN = "ghost"
"""A user the container does not have."""
WORKDIR = "/srv"
"""The image's ``WORKDIR``: where ``docker exec`` starts."""

DECLARED_VARIANT = "declared"
VARIANTS = ("base", DECLARED_VARIANT)

_ACCOUNTS = (
    Account("root", 0, 0, "/root", "/bin/sh"),
    Account(IMAGE_USER, 1000, 1000, "/home/app", "/bin/sh"),
    Account(DECLARED, 1001, 1001, "/home/svc", "/bin/sh"),
    Account(NAMED, 1002, 1002, "/home/worker", "/bin/sh"),
)


def _inside() -> World:
    files = Files()
    for path, uid in (("/", 0), ("/root", 0), ("/home", 0), (WORKDIR, 0), ("/tmp", 0)):
        files.add(path, "d", uid, uid, 0o1777 if path == "/tmp" else 0o755)
    for account in _ACCOUNTS[1:]:
        files.add(account.home, "d", account.uid, account.gid, 0o755)
    return World(
        accounts={a.name: a for a in _ACCOUNTS},
        passwords={},
        sudoers={},
        su_asks=True,
        tools=frozenset({"echo"}),
        files=files,
        programs=app_programs(),
    )


def _with_container(parent: World, variant: str) -> World:
    """*parent* with docker and the one container on it."""
    if variant not in VARIANTS:
        raise ValueError(f"a container scenario has no variant {variant!r}")
    parent.tools = parent.tools | {"docker"}
    parent.containers = {
        CONTAINER_ID: Container(
            id=CONTAINER_ID,
            service=SERVICE,
            declared_user=DECLARED if variant == DECLARED_VARIANT else None,
            image_user=IMAGE_USER,
            running=True,
            workdir=WORKDIR,
            inside=_inside(),
            refusal_arrives=BEFORE_FIRST_LINE,
        )
    }
    return parent


def _container_host(world: World, parent):
    from otto.host.docker_host import DockerContainerHost
    from otto.logger.mode import LogMode

    facts = world.containers[CONTAINER_ID]
    return DockerContainerHost(
        parent=parent,
        container_id=facts.id,
        project=PROJECT,
        service=facts.service,
        compose_project=PROJECT,
        user=facts.declared_user,
        log=LogMode.QUIET,
    )


KINDS = (
    UserKind("none", None),
    UserKind("declared", DECLARED, variant=DECLARED_VARIANT),
    UserKind("named", NAMED),
)


def _ssh_world(variant: str) -> World:
    from . import scenarios_ssh

    return _with_container(scenarios_ssh.build_world("base"), variant)


def _ssh_host(world: World, variant: str, backend: str | None):
    from . import scenarios_ssh

    return _container_host(world, scenarios_ssh.build_host(world, "base", backend))


def _local_world(variant: str) -> World:
    from . import scenarios_local

    return _with_container(scenarios_local.build_world("base"), variant)


def _local_host(world: World, variant: str, backend: str | None):
    from . import scenarios_local

    return _container_host(world, scenarios_local.build_host(world, "base", backend))


def container_on_unix_ssh() -> Scenario:
    """A container whose parent is the ``unix-ssh`` host."""
    return Scenario(
        id="container-on-unix-ssh",
        family="container",
        backends=(),
        kinds=KINDS,
        build_world=_ssh_world,
        build_host=_ssh_host,
    )


def container_on_local() -> Scenario:
    """A container whose parent is the local host."""
    return Scenario(
        id="container-on-local",
        family="container",
        backends=(),
        kinds=KINDS,
        build_world=_local_world,
        build_host=_local_host,
    )


def scenarios() -> list[Scenario]:
    """The container scenarios."""
    return [container_on_unix_ssh(), container_on_local()]
