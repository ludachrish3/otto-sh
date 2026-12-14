"""The ``docker_compose`` product kind against the real bed's daemon.

``DockerComposeProduct`` decides "installed" and "current" by asking the
daemon (``stack_present``, ``stack_healthy``) and by comparing the receipt
the last deploy left on the parent with the inputs held here. Only a real
daemon proves those questions read what they think they read: the
``docker compose ps`` format fields the health probe parses, the receipt a
real deploy writes, and a ``down`` that leaves nothing of the project behind.

Each test works on its own project, written under ``tmp_path`` so a test can
change an input and see the stack go out of date. Its image carries the
test's suffix, and every test removes the image and the stack it made.

Requires:
    vagrant up test3
"""

import shlex
from collections.abc import Iterator
from pathlib import Path

import pytest

from otto import layout
from otto.config.project import Project
from otto.docker import DockerComposeProduct
from otto.docker.build import build_staging_key
from otto.docker.compose import stack_healthy, stack_present, use_case_project
from otto.docker.deployment import deploy, teardown, use_case_site
from otto.docker.staging import cleanup_project
from otto.host.docker_host import compose_container_probe, stack_containers_command
from otto.host.host import exec_own
from otto.utils import wait_for_async

# The module's fixtures, imported rather than restated: ``parent`` (test3 as a
# docker parent), ``lab``, ``suffix`` and the autouse ``_deployment_config``,
# which installs a run on ``lab`` and hands ``deploy`` the ``projects`` fixture
# below in place of the bootstrapped projects.
from tests._fixtures.docker_base import SAMPLE_BASE_IMAGE
from tests._fixtures.project_scaffold import make_project
from tests.integration import test_docker_use_case as use_case_module
from tests.integration.test_docker_use_case import LAB, _reap

# Bound by assignment, so pytest finds them in this module; the autouse one
# applies here as it does there.
_deployment_config = use_case_module._deployment_config
lab = use_case_module.lab
parent = use_case_module.parent
suffix = use_case_module.suffix

# One xdist group and the requested reap, as every docker module on test3.
pytestmark = [
    pytest.mark.xdist_group("docker_e2e"),
    pytest.mark.usefixtures("reap_orphan_docker_stacks"),
]

PROJECT_NAME = "compose_e2e"
"""The tmp project's name."""

USE_CASE = "stack"
"""The use-case the tmp project declares, and the product deploys."""

SERVICE = "app"
"""The use-case's one service."""

#: How long a container that exits at once may take to show as exited.
_EXIT_BUDGET_S = 30.0

_SLEEPER = '["sh", "-c", "while sleep 3600; do :; done"]'


def _image(suffix: str) -> str:
    """The test's image name: the suffix keeps concurrent runs apart."""
    return f"otto-e2e-compose-{suffix}"


def _write_project(root: Path, suffix: str, payload: str) -> Path:
    """Write a one-image, one-service project under *root*; return the payload source.

    The payload lives outside the build context and reaches it through
    ``context_files``, so editing it changes the build inputs alone.
    """
    image = _image(suffix)
    make_project(
        root,
        name=PROJECT_NAME,
        files={
            "payload/payload.txt": payload,
            "docker/Dockerfile": (
                f"FROM {SAMPLE_BASE_IMAGE}\nCOPY payload.txt /payload.txt\nCMD {_SLEEPER}\n"
            ),
            "docker/compose.yml": (
                f"services:\n  {SERVICE}:\n    image: {image}:latest\n    command: {_SLEEPER}\n"
            ),
        },
        extra=(
            "[docker]\n"
            "\n"
            "[[docker.images]]\n"
            f'name = "{image}"\n'
            'dockerfile = "docker/Dockerfile"\n'
            'context = "docker"\n'
            'context_files = { "payload.txt" = "payload/payload.txt" }\n'
            "\n"
            "[[docker.composes]]\n"
            'name = "core"\n'
            'path = "docker/compose.yml"\n'
            f'services = ["{SERVICE}"]\n'
            "\n"
            "[[docker.use_cases]]\n"
            f'name = "{USE_CASE}"\n'
            'composes = ["core"]\n'
        ),
    )
    return root / "payload" / "payload.txt"


@pytest.fixture
def payload_source(tmp_path, suffix) -> Path:
    """The tmp project's ``context_files`` source; the project is written beside it."""
    return _write_project(tmp_path / PROJECT_NAME, suffix, "payload-v1")


@pytest.fixture
def projects(payload_source) -> list[Project]:
    """The tmp project alone: what ``_deployment_config`` hands ``deploy``."""
    return [Project(root=payload_source.parent.parent)]


@pytest.fixture
def compose_project(parent, _deployment_config) -> str:
    """The compose project the use-case runs under on the parent, as the deploy names it."""
    return use_case_site(USE_CASE, parent=parent.id).compose_project


@pytest.fixture
def product(parent) -> Iterator[DockerComposeProduct]:
    """The kind under test, attached to the parent by hand and detached after the test."""
    stack = DockerComposeProduct(name="stack", use_case=USE_CASE)
    original = parent.products
    parent.products = [stack]
    try:
        yield stack
    finally:
        parent.products = original


async def _clean_up(parent, compose_project: str, suffix: str) -> None:
    """Take the stack down by its label, remove the test's image and both staging trees.

    Best-effort. The build stages under the project's suffix-bearing key, the
    stack under its compose project: both are this test's alone.
    """
    await _reap(parent, compose_project)
    await parent.exec(f"docker image rm -f {shlex.quote(_image(suffix))}:latest")
    await cleanup_project(parent, compose_project, stack=True)
    await cleanup_project(parent, build_staging_key(PROJECT_NAME), stack=False)


def _listing(compose_project: str, fmt: str, *filters: str) -> str:
    """``docker ps -a`` over *compose_project*'s containers, narrowed by *filters*, as *fmt*."""
    narrowed = "".join(f" --filter {shlex.quote(f)}" for f in filters)
    return stack_containers_command(compose_project, all=True, fmt=fmt) + narrowed


async def _daemon_view(parent, compose_project: str) -> str:
    """Every container of *compose_project* as the daemon lists it, for a failure message."""
    fmt = '{{.Names}} {{.State}} {{.Status}} oneoff={{.Label "com.docker.compose.oneoff"}}'
    result = await exec_own(parent, _listing(compose_project, fmt))
    return result.output


async def _container_of(parent, compose_project: str, service: str) -> str:
    """The running service container's id (never a one-off), or ``""``."""
    result = await exec_own(parent, compose_container_probe(compose_project, service))
    assert result.is_ok, result.output
    return result.output


async def _wait_exited(parent, compose_project: str, *filters: str) -> None:
    """Wait until every container of *compose_project* matching *filters* has exited."""
    listing = _listing(compose_project, "{{.State}}", *filters)
    seen: list[str] = []

    async def exited() -> bool:
        result = await exec_own(parent, listing)
        seen[:] = result.output.splitlines()
        return result.is_ok and bool(seen) and all(state == "exited" for state in seen)

    await wait_for_async(
        exited,
        _EXIT_BUDGET_S,
        interval=0.5,
        on_timeout=lambda: f"{compose_project} {filters}: never all exited: {seen}",
    )


@pytest.mark.asyncio
async def test_compose_product_install_brings_the_stack_up_and_uninstall_takes_it_down(
    parent,
    lab,
    product,
    compose_project,
    suffix,
):
    try:
        installed = await parent.install()
        assert installed.is_ok, installed.msg

        assert await _container_of(parent, compose_project, SERVICE), (
            f"no running {SERVICE} container: {await _daemon_view(parent, compose_project)}"
        )
        assert f"{parent.id}.{USE_CASE}.{SERVICE}" in lab.hosts
        assert await product.is_installed(parent) is True
        assert await product.is_current(parent) is True

        uninstalled = await parent.uninstall()
        assert uninstalled.is_ok, uninstalled.msg

        remaining = await exec_own(parent, stack_containers_command(compose_project, all=True))
        assert remaining.is_ok, remaining.output
        assert remaining.output == "", f"containers survived the uninstall: {remaining.output!r}"
        debug = layout.product_debug_dir(parent._log_base(None), parent.id, product.name)
        assert (debug / f"{SERVICE}.log").is_file(), (
            f"no {SERVICE}.log hauled into {debug}: {sorted(p.name for p in debug.glob('*'))}"
        )
    finally:
        await _clean_up(parent, compose_project, suffix)


@pytest.mark.asyncio
async def test_a_changed_input_makes_the_stack_out_of_date_and_install_updates_it(
    parent,
    product,
    compose_project,
    payload_source,
    suffix,
):
    try:
        assert (await parent.install()).is_ok
        before = await _container_of(parent, compose_project, SERVICE)
        shown = await exec_own(parent, f"docker exec {shlex.quote(before)} cat /payload.txt")
        assert shown.output == "payload-v1", shown.output

        payload_source.write_text("payload-v2")

        assert await product.is_installed(parent) is True
        assert await product.is_current(parent) is False, (
            "a changed context_files source left the stack current"
        )

        updated = await parent.install()
        assert updated.is_ok, updated.msg

        after = await _container_of(parent, compose_project, SERVICE)
        assert after, await _daemon_view(parent, compose_project)
        shown = await exec_own(parent, f"docker exec {shlex.quote(after)} cat /payload.txt")
        assert shown.is_ok, shown.output
        assert shown.output == "payload-v2", "install did not deploy the changed input"
        assert await product.is_current(parent) is True
    finally:
        await _clean_up(parent, compose_project, suffix)


@pytest.mark.asyncio
async def test_a_stack_brought_up_without_a_build_is_not_current_for_a_build_product(
    parent,
    product,
    compose_project,
    suffix,
):
    try:
        assert (await parent.install()).is_ok
        assert await product.is_current(parent) is True

        # The same use-case, brought up again with the image already there but no build.
        await deploy(USE_CASE, parent=parent.id, build=False)

        assert await stack_healthy(parent, compose_project) is True
        assert await product.is_installed(parent) is True
        assert await product.is_current(parent) is False, (
            "a deploy that built nothing passed for the build product's deploy"
        )
    finally:
        await _clean_up(parent, compose_project, suffix)


@pytest.mark.asyncio
async def test_the_health_probe_reads_real_daemon_output(parent, suffix):
    """``stack_healthy`` over stacks started by hand, so each state is the daemon's own.

    Proves the probe's format fields exist on this daemon's compose: every
    failure message carries the daemon's listing of the project.
    """
    work = f"/tmp/otto-e2e-health-{suffix}"
    shapes = {
        "running": {"app": _SLEEPER},
        "oneshot": {"app": _SLEEPER, "job": '["sh", "-c", "exit 0"]'},
        "failed": {"app": _SLEEPER, "bad": '["sh", "-c", "exit 1"]'},
    }
    names = {shape: use_case_project(LAB, f"health-{shape}", suffix) for shape in shapes}

    async def up(shape: str) -> str:
        compose = "services:\n" + "".join(
            f"  {svc}:\n    image: {SAMPLE_BASE_IMAGE}\n    command: {cmd}\n"
            for svc, cmd in shapes[shape].items()
        )
        path = f"{work}/{shape}.yml"
        wrote = await parent.exec(
            f"mkdir -p {shlex.quote(work)} && "
            f"printf %s {shlex.quote(compose)} > {shlex.quote(path)}"
        )
        assert wrote.is_ok, wrote.output
        started = await parent.exec(
            f"docker compose -p {shlex.quote(names[shape])} -f {shlex.quote(path)} up -d"
        )
        assert started.is_ok, started.output
        return names[shape]

    try:
        running = await up("running")
        assert await stack_healthy(parent, running) is True, await _daemon_view(parent, running)

        stopped = await parent.exec(f"docker stop -t 1 $({stack_containers_command(running)})")
        assert stopped.is_ok, stopped.output
        assert await stack_healthy(parent, running) is False, (
            f"a fully stopped stack read as healthy: {await _daemon_view(parent, running)}"
        )

        oneshot = await up("oneshot")
        await _wait_exited(parent, oneshot, "label=com.docker.compose.service=job")
        assert await stack_healthy(parent, oneshot) is True, (
            f"a one-shot that exited 0 beside a running service read as unhealthy: "
            f"{await _daemon_view(parent, oneshot)}"
        )

        failed = await up("failed")
        await _wait_exited(parent, failed, "label=com.docker.compose.service=bad")
        assert await stack_healthy(parent, failed) is False, (
            f"a service that exited 1 read as healthy: {await _daemon_view(parent, failed)}"
        )
    finally:
        for name in names.values():
            await _reap(parent, name)
        await parent.exec(f"rm -rf {shlex.quote(work)}")


@pytest.mark.asyncio
async def test_a_leftover_one_off_container_is_not_the_stack(
    parent,
    product,
    compose_project,
    suffix,
):
    """A ``docker compose run`` one-off that exited 1 is not one of the stack's services."""
    work = f"/tmp/otto-e2e-oneoff-{suffix}"
    path = f"{work}/oneoff.yml"
    try:
        assert (await parent.install()).is_ok
        assert await stack_healthy(parent, compose_project) is True

        # The service again, under the same project, from a file of the test's own.
        compose = (
            f"services:\n  {SERVICE}:\n    image: {_image(suffix)}:latest\n"
            f"    command: {_SLEEPER}\n"
        )
        wrote = await parent.exec(
            f"mkdir -p {shlex.quote(work)} && "
            f"printf %s {shlex.quote(compose)} > {shlex.quote(path)}"
        )
        assert wrote.is_ok, wrote.output
        ran = await parent.exec(
            f"docker compose -p {shlex.quote(compose_project)} -f {shlex.quote(path)} "
            f"run -d --no-deps {SERVICE} sh -c 'exit 1'"
        )
        assert ran.is_ok, ran.output
        await _wait_exited(parent, compose_project, "label=com.docker.compose.oneoff=True")

        assert await stack_healthy(parent, compose_project) is True, (
            f"a one-off changed the stack's health: {await _daemon_view(parent, compose_project)}"
        )

        report = await teardown(USE_CASE, parent=parent.id)
        assert report.ok, report.failed
        # The down that goes through the stack's files leaves the exited one-off,
        # as docker's own does; it is not the stack, so nothing reads as installed.
        left = await exec_own(
            parent, _listing(compose_project, "{{.ID}}", "label=com.docker.compose.oneoff=True")
        )
        assert left.is_ok, left.output
        assert left.output != "", "the one-off is gone, so the checks below prove nothing"
        assert await stack_present(parent, compose_project) is False, (
            f"teardown left the stack: {await _daemon_view(parent, compose_project)}"
        )
        assert await product.is_installed(parent) is False
    finally:
        one_offs = _listing(compose_project, "{{.ID}}", "label=com.docker.compose.oneoff=True")
        await parent.exec(f'ids=$({one_offs}); [ -z "$ids" ] || docker rm -f $ids')
        await _clean_up(parent, compose_project, suffix)
        await parent.exec(f"rm -rf {shlex.quote(work)}")
