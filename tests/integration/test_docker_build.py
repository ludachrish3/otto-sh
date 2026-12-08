"""Docker-build integration tests.

Requires:
    vagrant up test3   (docker.io provisioned, vagrant user in docker group)

Run with:
    pytest tests/integration/test_docker_build.py
"""

from __future__ import annotations

import tempfile
from types import SimpleNamespace

import pytest
import pytest_asyncio

from otto.config.project import Project
from otto.config.scope import DockerImage
from otto.docker import build_images
from otto.host.element import Element
from otto.host.login_proxy import Cred
from otto.host.unix_host import UnixHost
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

    Module-scoped so the tests in this file share a single SSH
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


def _project1_with(image: DockerImage) -> Project:
    """A project declaring only *image*, under project1's name.

    project1's name, so the build stages under the key this module's tests share.
    """
    return fake_project(
        "project1", docker_settings=SimpleNamespace(images=(image,), composes=(), use_cases=())
    )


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
    (context / "Dockerfile").write_text("FROM alpine:3.20\nCOPY vendor/payload.txt /payload.txt\n")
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
    project = _project1_with(image)
    try:
        built = await build_images(project=project, parent=parent)
        assert built[image.name].is_ok, f"build failed: {built[image.name].result.output}"
        shown = await parent.exec(f"docker run --rm {image.name}:latest cat /payload.txt")
        assert shown.status.is_ok, shown.output
        assert shown.output == "context-files-payload"
    finally:
        await parent.exec(f"docker image rm -f {image.name}:latest")


@pytest.mark.asyncio(loop_scope="module")
async def test_a_namespaced_image_builds(parent, tmp_path, monkeypatch):
    """An image name with a registry, port and path builds as a plain name does (#1789).

    Staging named its local tarball after the raw name, so each ``/`` was a
    directory under ``/tmp`` that nothing made. A fresh, empty temp dir stands
    in for ``/tmp``, so a directory left by an earlier manual ``mkdir`` cannot
    mask the bug. Tagging with a registry name is local: nothing contacts it.
    """
    temp_dir = tmp_path / "tmp"
    temp_dir.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp_dir))
    context = tmp_path / "ctx"
    context.mkdir()
    (context / "Dockerfile").write_text("FROM alpine:3.20\n")
    image = DockerImage(
        name="registry.local:5000/otto/project1-namespaced",
        dockerfile=context / "Dockerfile",
        context=context,
    )
    project = _project1_with(image)
    try:
        built = await build_images(project=project, parent=parent)
        assert built[image.name].is_ok, f"build failed: {built[image.name].result.output}"
        assert built[image.name].references == [f"{image.name}:latest"]
        shown = await parent.exec(f"docker image inspect {image.name}:latest")
        assert shown.status.is_ok, f"image missing: {shown.output}"
        assert list(temp_dir.iterdir()) == []
    finally:
        await parent.exec(f"docker image rm -f {image.name}:latest")
