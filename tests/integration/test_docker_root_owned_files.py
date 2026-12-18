"""Root-owned files in a bind mount against teardown, cleanup and redeploy (#1540).

A service that runs as root writes into a directory bind-mounted from the
docker parent; the files land on the parent owned by root, and the login's
plain ``rm -rf`` cannot unlink them. otto mounts nothing into a container
itself: every bind comes from the project's compose file, and where it lands
decides what otto must do:

* a RELATIVE bind source (``./data``) resolves against the directory of the
  first staged ``-f`` file, ``<staging root>/<compose project>/compose/0/``,
  INSIDE the tree cleanup and a redeploy remove. otto removes what the login
  cannot through docker, with a trusted image
  (:func:`~otto.docker.staging.remove_staging_path`), once the stack is down;
  while it runs, the operation fails and names the command that takes it
  down;
* an ABSOLUTE one (the shape ``docs/examples/docker-deliverable`` uses for its
  coverage counters, ``/tmp/deliverable-cov:/cov``) is outside it, and otto
  never touches it.

Two stacks, each with root-owned files in its relative bind: one whose image
the project declares (built in a fixture), and one whose image is pulled and
only named in the compose file. Building, deploying and writing the files
are preparation and happen in fixtures. Every fixture's teardown takes its
stacks down by label and removes what is left with a throwaway container of
the pulled image (``docker run --rm -v <dir>:/t <image> rm -rf ...``), so the
bed is left clean whatever otto did.

Requires:
    vagrant up test3
"""

import logging
import re
import shlex
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio

from otto.config.project import Project
from otto.docker.build import build_images, build_staging_key
from otto.docker.compose import (
    compose_command,
    compose_down,
    compose_up,
    get_user_compose_project,
    label_down_command,
    remove_project_staging,
)
from otto.docker.deployment import deploy, teardown, use_case_site
from otto.docker.staging import cleanup_project, use_case_compose_paths_for
from otto.host import privilege
from otto.host.docker_host import parent_staging_root, stack_containers_command
from otto.host.errors import HostCommandError
from otto.host.host import exec_own
from otto.host.shell_quote import path_operand
from otto.result import Status
from tests._fixtures.docker_base import SAMPLE_BASE_IMAGE
from tests._fixtures.project_scaffold import make_project
from tests.integration import test_docker_use_case as use_case_module
from tests.integration.test_docker_use_case import _reap

# The use-case module's fixtures, bound by assignment as
# test_docker_compose_product.py does.
_deployment_config = use_case_module._deployment_config
lab = use_case_module.lab
parent = use_case_module.parent
suffix = use_case_module.suffix

pytestmark = [
    pytest.mark.xdist_group("docker_e2e"),
    pytest.mark.usefixtures("reap_orphan_docker_stacks"),
]

PROJECT_NAME = "rootowned_e2e"
USE_CASE = "rooted"
SERVICE = "app"
COMPOSE_HANDLE = "core"

IMAGE = SAMPLE_BASE_IMAGE
"""The pulled stack's image: already on test3 (the compose product tests use it); it has ``rm``."""

DECLARED = "declared"
PULLED = "pulled"

_SLEEPER = '["sh", "-c", "while sleep 3600; do :; done"]'

_NO_TRUSTED_IMAGE = "otto did not delete it through docker: no trusted image was found"
"""The opening of the note when no image may be run: the product's own wording."""

_TAKE_DOWN = re.compile(r"Take the stack down on \S+ with `([^`]+)`")
"""The take-down command, as the note quotes it."""


def _outside_dir(suffix: str) -> str:
    """The absolute bind source, outside otto's staging root (the docs example's cov shape)."""
    return f"/tmp/otto-e2e-rootcov-{suffix}"


def _sentinel_dir(suffix: str) -> str:
    """The test's own scratch directory on the parent, outside the staging root."""
    return f"/tmp/otto-e2e-rootsentinel-{suffix}"


def _declared_image(suffix: str) -> str:
    """The declared image's name: the suffix keeps concurrent runs apart."""
    return f"otto-e2e-rootowned-{suffix}"


@pytest.fixture
def kind() -> str:
    """Which stack a test runs: the pulled one unless the test parametrizes it."""
    return PULLED


@pytest.fixture
def projects(tmp_path, suffix, kind) -> list[Project]:
    """A one-service project whose root service mounts ``./data`` and an absolute dir.

    The declared stack's image is a ``[[docker.images]]`` entry; the pulled
    stack's is named in the compose file alone.
    """
    root = tmp_path / PROJECT_NAME
    files = {}
    images = ""
    image = IMAGE
    if kind == DECLARED:
        image = f"{_declared_image(suffix)}:latest"
        files["docker/Dockerfile"] = f"FROM {SAMPLE_BASE_IMAGE}\nCMD {_SLEEPER}\n"
        images = (
            "[[docker.images]]\n"
            f'name = "{_declared_image(suffix)}"\n'
            'dockerfile = "docker/Dockerfile"\n'
            'context = "docker"\n'
            "\n"
        )
    files["docker/compose.yml"] = (
        f"services:\n"
        f"  {SERVICE}:\n"
        f"    image: {image}\n"
        f'    user: "0:0"\n'
        f"    command: {_SLEEPER}\n"
        f"    volumes:\n"
        f"      - ./data:/data\n"
        f"      - {_outside_dir(suffix)}:/cov\n"
    )
    make_project(
        root,
        name=PROJECT_NAME,
        files=files,
        extra=(
            "[docker]\n"
            "\n"
            f"{images}"
            "[[docker.composes]]\n"
            f'name = "{COMPOSE_HANDLE}"\n'
            'path = "docker/compose.yml"\n'
            f'services = ["{SERVICE}"]\n'
            "\n"
            "[[docker.use_cases]]\n"
            f'name = "{USE_CASE}"\n'
            f'composes = ["{COMPOSE_HANDLE}"]\n'
        ),
    )
    return [Project(root=root)]


@pytest.fixture
def project_obj(projects) -> Project:
    return projects[0]


@pytest.fixture
def compose_project(parent, _deployment_config) -> str:
    """The use-case deployment's compose project."""
    return use_case_site(USE_CASE, parent=parent.id).compose_project


@pytest.fixture
def project_key(_deployment_config) -> str:
    """The project-level ``compose up``'s compose project (suffix-aware)."""
    return get_user_compose_project(project_name=PROJECT_NAME)


@pytest.fixture
def tree(parent, compose_project) -> Path:
    """The use-case stack's staging tree: what cleanup removes."""
    return parent_staging_root(parent) / compose_project


@pytest.fixture
def inside_dir(parent, compose_project) -> Path:
    """Where ``./data`` lands on the parent: beside the first staged ``-f`` file."""
    first = use_case_compose_paths_for(
        parent_staging_root(parent), compose_project, [COMPOSE_HANDLE]
    )
    return first[0].parent / "data"


async def _container(parent, key: str) -> str:
    result = await exec_own(
        parent,
        f"docker ps -q --filter label=com.docker.compose.project={shlex.quote(key)} "
        f"--filter label=com.docker.compose.service={SERVICE} "
        "--filter label=com.docker.compose.oneoff=False",
    )
    assert result.is_ok, f"no running {SERVICE}: {result.output!r}"
    assert result.output, f"no running {SERVICE}: {result.output!r}"
    return result.output


async def _as_root(parent, key: str, script: str) -> None:
    """Run *script* inside *key*'s root service container."""
    cid = await _container(parent, key)
    made = await exec_own(parent, f"docker exec {shlex.quote(cid)} sh -c {shlex.quote(script)}")
    assert made.is_ok, made.output


async def _write_as_root(parent, key: str, mount: str, name: str) -> None:
    """Inside the root service, make ``<mount>/rootdir/<name>``: a root-owned dir with a file."""
    await _as_root(parent, key, f"mkdir -p {mount}/rootdir && echo x > {mount}/rootdir/{name}")


async def _ls(parent, path: Path | str) -> str:
    return (await parent.exec(f"ls -laR {shlex.quote(str(path))} 2>&1")).output


async def _gone(parent, path: Path | str) -> bool:
    q = shlex.quote(str(path))
    result = await parent.exec(f"[ -e {q} ] || [ -L {q} ] && echo present || echo gone")
    return result.output == "gone"


async def _containers_of(parent, key: str) -> str:
    """Every container under *key*'s label, one-offs included, in any state."""
    result = await exec_own(parent, stack_containers_command(key, all=True))
    assert result.is_ok, result.output
    return result.output


async def _helpers_left(parent, key: str) -> str:
    """The removal helper containers of *key* still on the daemon: ``""`` when none."""
    result = await exec_own(
        parent, f"docker ps -a -q --filter name={shlex.quote(f'otto-unstage-{key}-')}"
    )
    assert result.is_ok, result.output
    return result.output


async def _root_rm(parent, path: Path | str) -> None:
    """Remove *path* through a throwaway container of the pulled image (as root)."""
    p = Path(path)
    await parent.exec(
        f"[ ! -e {shlex.quote(str(p))} ] || docker run --rm -v {shlex.quote(str(p.parent))}:/t "
        f"{IMAGE} rm -rf {shlex.quote('/t/' + p.name)}"
    )


def _take_down_of(message: str) -> str:
    """The take-down command exactly as *message* quotes it."""
    found = _TAKE_DOWN.search(message)
    assert found, f"no take-down command in: {message}"
    return found.group(1)


async def _run_take_down(parent, message: str) -> None:
    taken = await exec_own(parent, _take_down_of(message))
    assert taken.is_ok, taken.output


def _assert_names_the_take_down(message: str, key: str) -> None:
    assert f"`{label_down_command(key)}`" in message, message
    assert "rm -rf" not in message, message
    assert "sudo" not in message, message


async def _sees_and_writes(parent, key: str) -> None:
    """The running service still reads its root-owned file, then writes beside it."""
    cid = await _container(parent, key)
    seen = await exec_own(parent, f"docker exec {shlex.quote(cid)} cat /data/rootdir/out.txt")
    assert seen.is_ok, seen.output
    assert seen.output == "x"
    await _write_as_root(parent, key, "/data", "after.txt")


@pytest_asyncio.fixture
async def bed(parent, kind, project_obj, compose_project, project_key, suffix) -> AsyncIterator:
    """Build the declared image when there is one; afterwards leave nothing of the test.

    Both stacks are taken down by label, every staging tree and the outside
    and sentinel directories are removed as root, and the declared image and
    its build staging go.
    """
    root = parent_staging_root(parent)
    try:
        if kind == DECLARED:
            built = await build_images(project=project_obj, parent=parent)
            for name, result in built.items():
                assert result.is_ok, f"{name}: {result.result.output}"
        yield
    finally:
        # A leaked removal helper fails the test, and is removed all the same.
        helpers = {key: await _helpers_left(parent, key) for key in (compose_project, project_key)}
        for ids in helpers.values():
            if ids:
                await parent.exec(f"docker rm -f {' '.join(shlex.quote(i) for i in ids.split())}")
        await _reap(parent, compose_project)
        await _reap(parent, project_key)
        trees = [root / compose_project, root / project_key]
        for path in [*trees, _outside_dir(suffix), _sentinel_dir(suffix)]:
            await _root_rm(parent, path)
        if kind == DECLARED:
            await parent.exec(f"docker image rm -f {shlex.quote(_declared_image(suffix))}:latest")
            await cleanup_project(parent, build_staging_key(PROJECT_NAME), stack=False)
        leftovers = [*trees, _outside_dir(suffix), _sentinel_dir(suffix)]
        quoted = " ".join(shlex.quote(str(p)) for p in leftovers)
        left = await parent.exec(f"for p in {quoted}; do [ -e $p ] && echo $p; done; true")
        assert left.output == "", f"left on the bed: {left.output}"
        assert all(ids == "" for ids in helpers.values()), f"removal helpers left: {helpers}"


@pytest_asyncio.fixture
async def torn_down(bed, parent, compose_project) -> None:
    """The use-case was deployed, a root file written into ``./data``, and torn down."""
    await deploy(USE_CASE, parent=parent.id)
    await _write_as_root(parent, compose_project, "/data", "out.txt")
    report = await teardown(USE_CASE, parent=parent.id)
    assert report.ok, report.failed


@pytest_asyncio.fixture
async def torn_down_with_link(bed, parent, compose_project, suffix) -> str:
    """As :func:`torn_down`, with a root-made symlink in the tree to a sentinel outside it.

    Returns the sentinel's path on the parent.
    """
    sentinel = f"{_sentinel_dir(suffix)}/sentinel"
    made = await exec_own(
        parent, f"mkdir -p {shlex.quote(_sentinel_dir(suffix))} && echo keep > {sentinel}"
    )
    assert made.is_ok, made.output
    await deploy(USE_CASE, parent=parent.id)
    await _as_root(
        parent,
        compose_project,
        f"mkdir -p /data/rootdir && echo x > /data/rootdir/out.txt "
        f"&& ln -s {sentinel} /data/rootdir/link",
    )
    assert (await teardown(USE_CASE, parent=parent.id)).ok
    return sentinel


@pytest_asyncio.fixture
async def deployed_running(bed, parent, compose_project) -> None:
    """The use-case is up with a root file in ``./data``, and a ``compose run`` one-off runs."""
    await deploy(USE_CASE, parent=parent.id)
    await _write_as_root(parent, compose_project, "/data", "out.txt")
    staged = use_case_compose_paths_for(
        parent_staging_root(parent), compose_project, [COMPOSE_HANDLE]
    )
    started = await exec_own(
        parent, compose_command(compose_project, "run", "-d", SERVICE, files=staged)
    )
    assert started.is_ok, started.output


@pytest_asyncio.fixture
async def project_running(bed, parent, lab, project_obj, project_key) -> None:
    """The project's own ``compose up`` stack is up with a root file in ``./data``."""
    await compose_up(project=project_obj, lab=lab, parent=parent.id)
    await _write_as_root(parent, project_key, "/data", "out.txt")


@pytest_asyncio.fixture
async def project_stopped(project_running, parent, project_key) -> None:
    """As :func:`project_running`, then stopped: its containers exist, none runs."""
    label = shlex.quote(f"label=com.docker.compose.project={project_key}")
    stopped = await exec_own(parent, f"docker stop -t 1 $(docker ps -q --filter {label})")
    assert stopped.is_ok, stopped.output


# -- After a teardown -----------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [DECLARED])
@pytest.mark.usefixtures("torn_down")
async def test_declared_image_cleanup_removes_the_root_owned_files(
    parent, compose_project, tree, project_obj
):
    """Cleanup goes through the declared image and leaves nothing, nor a helper container."""
    result = await remove_project_staging(parent, project_obj)
    assert result.status == Status.Success, result.msg
    assert await _gone(parent, tree), await _ls(parent, tree)
    assert await _helpers_left(parent, compose_project) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [DECLARED, PULLED])
@pytest.mark.usefixtures("torn_down")
async def test_a_redeploy_over_root_owned_files_succeeds(parent, compose_project, inside_dir):
    """The deploy re-stages through docker: the declared image, or the one its files name.

    The declared stack's compose file names its image too, so this case may be
    trusted through that name; trust in the declared image alone is pinned by
    the cleanup and ``compose down`` tests, where nothing else is trusted.
    """
    await deploy(USE_CASE, parent=parent.id)
    assert await _container(parent, compose_project)
    assert await _gone(parent, inside_dir / "rootdir"), await _ls(parent, inside_dir)
    assert await _helpers_left(parent, compose_project) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [DECLARED])
@pytest.mark.usefixtures("project_stopped")
async def test_declared_image_compose_down_of_a_stopped_stack_succeeds(
    parent, lab, project_obj, project_key
):
    """A stopped container is not a running one: ``down`` re-stages through the declared image."""
    assert await _containers_of(parent, project_key) != ""
    result = await compose_down(project=project_obj, lab=lab, parent=parent.id)
    assert result.is_ok, result.output
    assert await _containers_of(parent, project_key) == ""
    assert await _helpers_left(parent, project_key) == ""


@pytest.mark.asyncio
@pytest.mark.usefixtures("torn_down")
async def test_pulled_image_cleanup_removes_it_as_root(parent, tree, project_obj, caplog):
    """Cleanup names no image to trust; the login can sudo on the bed, so otto removes it as root.

    The removal through docker stops at the no-trusted-image check, and otto
    removes the tree as root through the host's own sudo (#1895).
    """
    with caplog.at_level(logging.WARNING, logger="otto.docker.staging"):
        result = await remove_project_staging(parent, project_obj)
    assert result.status == Status.Success, result.msg
    assert await _gone(parent, tree), await _ls(parent, tree)
    assert "otto deleted it as root" in caplog.text, caplog.text


@pytest.mark.asyncio
@pytest.mark.usefixtures("torn_down")
async def test_pulled_image_cleanup_fails_and_asks_for_root_when_it_cannot_elevate(
    parent, tree, project_obj, monkeypatch
):
    """A parent that cannot elevate keeps the failure, with the path and the root removal."""

    async def cannot(host):
        return "no sudo for this test"

    monkeypatch.setattr(privilege, "elevation_usable", cannot)
    result = await remove_project_staging(parent, project_obj)
    assert result.status == Status.Failed, result
    assert str(tree) in result.msg, result.msg
    assert _NO_TRUSTED_IMAGE in result.msg, result.msg
    assert f"`sudo rm -rf {path_operand(tree)}`" in result.msg, result.msg
    assert not await _gone(parent, tree)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [DECLARED])
async def test_a_root_made_symlink_out_of_the_tree_is_not_followed(
    parent, tree, project_obj, torn_down_with_link
):
    """The link goes and the sentinel it points at stays.

    This guards the shape check and the login's final ``rm`` (neither follows
    the link); the helper's mount cannot reach the sentinel in any case.
    """
    result = await remove_project_staging(parent, project_obj)
    assert result.status == Status.Success, result.msg
    assert await _gone(parent, tree), await _ls(parent, tree)
    kept = await exec_own(parent, f"cat {shlex.quote(torn_down_with_link)}")
    assert kept.is_ok, kept.output
    assert kept.output == "keep"


# -- While the stack runs ---------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.usefixtures("deployed_running")
async def test_a_redeploy_while_up_names_the_take_down_and_then_succeeds(parent, compose_project):
    """The deploy refuses with the take-down; that command (one-off included) lets it through."""
    with pytest.raises(HostCommandError) as raised:
        await deploy(USE_CASE, parent=parent.id)
    message = str(raised.value)
    _assert_names_the_take_down(message, compose_project)
    await _sees_and_writes(parent, compose_project)

    await _run_take_down(parent, message)
    assert await _containers_of(parent, compose_project) == ""

    await deploy(USE_CASE, parent=parent.id)
    assert await _container(parent, compose_project)


@pytest.mark.asyncio
@pytest.mark.usefixtures("project_running")
async def test_a_compose_up_while_up_names_the_take_down_and_then_succeeds(
    parent, lab, project_obj, project_key
):
    with pytest.raises(HostCommandError) as raised:
        await compose_up(project=project_obj, lab=lab, parent=parent.id)
    message = str(raised.value)
    _assert_names_the_take_down(message, project_key)
    await _sees_and_writes(parent, project_key)

    await _run_take_down(parent, message)
    await compose_up(project=project_obj, lab=lab, parent=parent.id)
    assert await _container(parent, project_key)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [DECLARED, PULLED])
@pytest.mark.usefixtures("project_running")
async def test_a_compose_down_while_up_names_the_take_down(
    parent, lab, project_obj, project_key, kind
):
    """After the take-down a ``down`` succeeds.

    A ``down`` is not asked to bring anything up, so it trusts only the
    declared images: on the pulled stack the removal through docker stops at
    the no-trusted-image check, and otto removes the compose directory as
    root (the login can sudo on the bed, #1895).
    """
    result = await compose_down(project=project_obj, lab=lab, parent=parent.id)
    assert not result.is_ok, result.output
    _assert_names_the_take_down(result.output, project_key)
    await _sees_and_writes(parent, project_key)

    await _run_take_down(parent, result.output)
    again = await compose_down(project=project_obj, lab=lab, parent=parent.id)
    assert again.is_ok, again.output
    assert await _helpers_left(parent, project_key) == ""


# -- The bed's docker, measured once ---------------------------------------------------------


@pytest_asyncio.fixture
async def no_rm_image(parent, suffix) -> AsyncIterator[str]:
    """A ``FROM scratch`` image holding one file and no ``rm``; removed afterwards."""
    image = f"otto-e2e-norm-{suffix}"
    context = f"/tmp/otto-e2e-norm-{suffix}"
    q = shlex.quote(context)
    try:
        made = await exec_own(
            parent,
            f"mkdir -p {q} && echo x > {q}/f "
            f"&& printf 'FROM scratch\\nCOPY f /f\\n' > {q}/Dockerfile",
        )
        assert made.is_ok, made.output
        built = await exec_own(parent, f"docker build -q -t {image} {q}")
        assert built.is_ok, built.output
        yield image
    finally:
        await parent.exec(f"docker image rm -f {image}")
        await exec_own(parent, f"rm -rf {q}")


@pytest.mark.asyncio
async def test_rm_as_entrypoint_of_an_image_without_rm_exits_127(parent, no_rm_image):
    """The unit tests read 127 as "this image has no ``rm``": the daemon says so here."""
    ran = await exec_own(parent, f"docker run --rm --entrypoint rm {no_rm_image} -rf /x")
    assert ran.retcode == 127, ran.output


@pytest_asyncio.fixture
async def bind_dir(parent, suffix) -> AsyncIterator[str]:
    path = f"/tmp/otto-e2e-bindrec-{suffix}"
    try:
        made = await exec_own(parent, f"mkdir -p {shlex.quote(path)}")
        assert made.is_ok, made.output
        yield path
    finally:
        await exec_own(parent, f"rm -rf {shlex.quote(path)}")


@pytest.mark.asyncio
async def test_the_parent_docker_accepts_a_non_recursive_bind(parent, bind_dir):
    """The removal helper mounts with ``bind-recursive=disabled`` (docker 25 or later)."""
    mount = f"type=bind,src={bind_dir},dst=/t,bind-recursive=disabled"
    ran = await exec_own(parent, f"docker run --rm --mount {shlex.quote(mount)} {IMAGE} true")
    assert ran.is_ok, ran.output


# -- An absolute bind is outside the tree ----------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.usefixtures("bed")
async def test_c_d_root_owned_counters_in_an_absolute_mount_do_not_fail_cleanup(
    parent, compose_project, tree, project_obj, suffix
):
    """C/D: root ``.gcda`` files in an absolute bind (the docs cov shape) are outside the tree.

    Simulated counters (files a root process writes), not an instrumented
    product: the ownership is what matters, not the file's contents.
    """
    outside = _outside_dir(suffix)
    await deploy(USE_CASE, parent=parent.id)
    await _write_as_root(parent, compose_project, "/cov", "agent.gcda")
    assert (await teardown(USE_CASE, parent=parent.id)).ok

    result = await remove_project_staging(parent, project_obj)
    # ./data was mounted too, but nothing was written there: the daemon's
    # root-owned EMPTY dir is unlinked by the login's rm -rf.
    assert result.status == Status.Success, result.msg
    assert await _gone(parent, tree)
    listing = await _ls(parent, outside)
    assert "agent.gcda" in listing, listing
    assert "root root" in listing, listing
