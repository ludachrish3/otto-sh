"""Docker-build integration tests.

Requires:
    vagrant up test3   (docker.io provisioned, vagrant user in docker group)

Run with:
    pytest tests/integration/test_docker_build.py
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import pytest_asyncio

from otto.config.project import Project
from otto.config.scope import DockerImage
from otto.docker import build_images
from otto.host.element import Element
from otto.host.login_proxy import Cred
from otto.host.unix_host import UnixHost
from tests._fixtures.docker_base import SAMPLE_BASE_IMAGE
from tests._fixtures.fake_project import fake_project
from tests._fixtures.paths import TESTS_ROOT
from tests._fixtures.scope_boundary import held_for_scope

PROJECT1_DIR = TESTS_ROOT / "project1"

# All docker integration tests share one staging tree on test3: project1's
# build key (otto.docker.build.build_staging_key) under the parent's private
# staging root. Pin them to one xdist worker so concurrent `rm -rf` calls
# during stage_image_context don't race.
pytestmark = [
    pytest.mark.xdist_group("docker_e2e"),
    # This module drives docker on test3: it asks for the orphan-stack reap.
    # The reap is requested, never ambient (tests/unit/test_docker_reaper_scope.py).
    pytest.mark.usefixtures("reap_orphan_docker_stacks"),
]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def parent(test3_lease):
    """Direct (non-hopped) connection to test3 / test3 for docker tests.

    Module-scoped so the three tests in this file share a single SSH
    connection — the connection has no per-test state, and the savings
    are real (~1s of asyncssh handshake per test). The host outlives the test
    that connected it, so the fixture holds the module loop's cleanup boundary
    for its scope (``held_for_scope``)."""
    async with held_for_scope("test_docker_build.py's loop"):
        h = UnixHost(
            ip="10.10.200.13",
            element=Element(name="test3"),
            creds=[Cred(login="vagrant", password="vagrant")],
            is_virtual=True,
            term="ssh",
            transfer="scp",
            docker_capable=True,
        )
        yield h
        await h.close()


@pytest.fixture
def project1():
    return Project(root=PROJECT1_DIR)


@pytest.mark.asyncio(loop_scope="module")
async def test_build_succeeds(parent, project1):
    built = await build_images(project=project1, parent=parent)
    assert built["project1-api"].is_ok, f"build failed: {built['project1-api'].result.output}"
    assert built["project1-api"].references == ["project1-api:latest"]


@pytest.mark.asyncio(loop_scope="module")
async def test_build_tags_locally(parent, project1):
    await build_images(project=project1, parent=parent)
    # The daemon holds the image under exactly the declared name.
    result = await parent.exec("docker image inspect project1-api:latest")
    assert result.status.is_ok, f"image missing: {result.output}"


@pytest.mark.asyncio(loop_scope="module")
async def test_context_files_reach_the_build(parent, tmp_path):
    """A ``context_files`` source outside the context is there for the Dockerfile's COPY.

    The source is a symlink, so the build proves the content ships and not the link.
    """
    context = tmp_path / "ctx"
    context.mkdir()
    (context / "Dockerfile").write_text(
        f"FROM {SAMPLE_BASE_IMAGE}\nCOPY vendor/payload.txt /payload.txt\n"
    )
    payload = tmp_path / "outside" / "payload.txt"
    payload.parent.mkdir()
    payload.write_text("context-files-payload\n")
    linked = tmp_path / "outside" / "linked-payload.txt"
    linked.symlink_to(payload)
    image = DockerImage(
        name="project1-context-files",
        dockerfile=context / "Dockerfile",
        context=context,
        context_files=(("vendor/payload.txt", linked),),
    )
    # project1's name, so the build stages under the key this module's tests share.
    project = fake_project(
        "project1", docker_settings=SimpleNamespace(images=(image,), composes=(), use_cases=())
    )
    try:
        built = await build_images(project=project, parent=parent)
        assert built[image.name].is_ok, f"build failed: {built[image.name].result.output}"
        shown = await parent.exec(f"docker run --rm {image.name}:latest cat /payload.txt")
        assert shown.status.is_ok, shown.output
        assert shown.output == "context-files-payload"
    finally:
        await parent.exec(f"docker image rm -f {image.name}:latest")
