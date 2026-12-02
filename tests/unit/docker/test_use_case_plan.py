"""The pure use-case planner, the shared project name and the teardown command builders.

``plan_use_case`` names what :func:`~otto.docker.deployment.deploy` and
:func:`~otto.docker.deployment.teardown` would run, from configuration alone.
These tests pin its commands against what the real verbs record on a wired
parent, so the plan cannot drift from the deploy it describes.
"""

import builtins
import os
import pathlib
import tarfile
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from otto.config.scope import DockerImage
from otto.docker import compose as compose_mod
from otto.docker import deployment as deploy_mod
from otto.docker import resolve as resolve_mod
from otto.docker.compose import label_down_command, staged_down_command
from otto.docker.deployment import (
    PlannedTransfer,
    deploy,
    plan_use_case,
    teardown,
    use_case_project_name,
)
from otto.docker.staging import compose_dir, image_archive_path, image_build_dir
from otto.host.docker_host import staging_root
from otto.host.errors import StagingRefusedError
from otto.host.login_proxy import Cred
from otto.labs.loader import Lab
from otto.result import CommandNotRunError

from .deploy_doubles import _compose_file, _host, _install, _lab, _ok, _project, _wire
from .test_resolve_select import _frag

ROOT = staging_root("vagrant")
BUILD = "BUILDX_NO_DEFAULT_ATTESTATIONS=1 docker build -t api:latest"
PROJ = "unix-integration-u"
LAUNCHER = ROOT / PROJ / "compose" / "otto-env.sh"


@pytest.fixture(autouse=True)
def _suffix(monkeypatch):
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")


@pytest.fixture(autouse=True)
def _admit_all_scopes():
    with patch.object(resolve_mod, "scope_for_project", return_value=None):
        yield


@pytest.fixture(autouse=True)
def _no_container_id_wait():
    with patch("otto.docker.compose._CONTAINER_ID_RESOLVE_TIMEOUT_S", 0):
        yield


def _dir_image(tmp_path):
    ctx = tmp_path / "ctx"
    ctx.mkdir()
    return DockerImage(name="api", dockerfile=ctx / "Dockerfile", context=ctx)


def _archive_image(tmp_path):
    return DockerImage(
        name="api",
        dockerfile=tmp_path / "docker" / "Dockerfile",
        context=tmp_path / "ctx.tar",
        dockerfile_in_archive="docker/Dockerfile",
    )


@pytest.fixture
def one(tmp_path):
    compose = _compose_file(tmp_path, "core")
    host = _wire(_host("test3", "10.10.200.13"))
    return SimpleNamespace(compose=compose, host=host, lab=_lab(host), tmp=tmp_path)


def test_plan_without_build_names_no_build_and_no_context(one):
    project = _project("a", _frag(), composes=[one.compose], images=[_dir_image(one.tmp)])
    with _install(one.lab, [project]):
        plan = plan_use_case("integration", parent="test3")

    staged = ROOT / PROJ / "compose" / "0" / "core.yml"
    assert plan.host_id == "test3"
    assert plan.build == ()
    assert plan.transfers == (
        PlannedTransfer(one.compose.path, staged, "compose file 'core'"),
        PlannedTransfer(None, LAUNCHER, "env launcher"),
    )
    assert plan.up == (f"sh {LAUNCHER} docker compose -p {PROJ} -f {staged} up -d --remove-orphans")
    assert plan.down == f"sh {LAUNCHER} docker compose -p {PROJ} -f {staged} down --timeout 1"
    assert plan.unchecked == (
        "any env_file: sidecar the compose files name (found only by reading them)",
        "if the staged files are gone from test3, teardown falls back to the project label",
    )


def test_plan_with_build_a_directory_context(one):
    image = _dir_image(one.tmp)
    project = _project("a", _frag(), composes=[one.compose], images=[image])
    with _install(one.lab, [project]):
        plan = plan_use_case("integration", parent="test3")
        with_build = plan_use_case("integration", parent="test3", build=True)

    remote = image_build_dir(ROOT, "otto-a-u", "api")
    assert with_build.build == (f"{BUILD} -f {remote}/Dockerfile {remote}",)
    assert with_build.transfers[0] == PlannedTransfer(
        image.context, remote, "build context of image 'api'"
    )
    assert with_build.transfers[1:] == plan.transfers
    assert with_build.up == plan.up


def test_plan_with_build_an_archive_context(one):
    image = _archive_image(one.tmp)
    project = _project("a", _frag(), composes=[one.compose], images=[image])
    with _install(one.lab, [project]):
        plan = plan_use_case("integration", parent="test3", build=True)

    remote = image_archive_path(ROOT, "otto-a-u", image)
    assert plan.build == (f"{BUILD} -f docker/Dockerfile - < {remote}",)
    assert plan.transfers[0] == PlannedTransfer(
        image.context, remote, "build archive of image 'api'"
    )


def test_env_files_are_transfers_into_the_launcher(one):
    project = _project("a", _frag(), composes=[one.compose])
    env = one.tmp / "extra.env"
    with _install(one.lab, [project]):
        plan = plan_use_case("integration", parent="test3", env_files=[env])

    assert PlannedTransfer(env, LAUNCHER, "env file, merged into the launcher") in plan.transfers
    assert plan.transfers[-1] == PlannedTransfer(None, LAUNCHER, "env launcher")


@pytest.mark.asyncio
async def test_up_equals_the_command_a_dry_run_deploy_shows(one):
    project = _project("a", _frag(), composes=[one.compose])
    with _install(one.lab, [project]):
        plan = plan_use_case("integration", parent="test3")
        with (
            patch.object(deploy_mod, "is_dry_run", return_value=True),
            pytest.raises(CommandNotRunError) as caught,
        ):
            await deploy("integration", parent="test3")

    assert str(caught.value).endswith(f"would run: {plan.up}")


@pytest.mark.asyncio
async def test_up_and_down_equal_what_a_real_deploy_and_teardown_run(one):
    project = _project("a", _frag(), composes=[one.compose])
    with _install(one.lab, [project]):
        plan = plan_use_case("integration", parent="test3")
        await deploy("integration", parent="test3")
        await teardown("integration", parent="test3")

    assert plan.up in one.host.commands
    (down,) = [c for c in one.host.commands if " down " in c]
    assert down == plan.down


@pytest.mark.asyncio
async def test_the_label_form_builder_equals_teardown_with_the_staging_gone(one):
    project = _project("a", _frag(), composes=[one.compose])
    with _install(one.lab, [project]):
        await deploy("integration", parent="test3")
        one.host.staged.clear()
        one.host.commands.clear()
        await teardown("integration", parent="test3")

    (down,) = [c for c in one.host.commands if " down " in c]
    assert down == label_down_command(PROJ)


def test_an_adapter_project_is_unchecked_and_its_adapter_never_called(one):
    calls = []

    def _adapter(facts):
        calls.append(facts)
        raise AssertionError("the planner called an adapter")

    project = _project("a", _frag(), composes=[one.compose])
    with (
        _install(one.lab, [project]),
        patch.object(deploy_mod, "adapter_for", return_value=_adapter),
    ):
        plan = plan_use_case("integration", parent="test3")

    assert calls == []
    assert plan.unchecked[0] == "what project 'a's adapter adds to the env and compose files"
    assert len(plan.unchecked) == 3


def test_the_planner_creates_nothing_and_opens_no_file(one):
    image = _dir_image(one.tmp)
    project = _project("a", _frag(), composes=[one.compose], images=[image])

    def _refuse(*_a, **_kw):
        raise AssertionError("the planner touched the disk")

    with _install(one.lab, [project]), pytest.MonkeyPatch.context() as refusing:
        for target, name in [
            (builtins, "open"),
            (pathlib.Path, "open"),
            (pathlib.Path, "read_text"),
            (pathlib.Path, "read_bytes"),
            (pathlib.Path, "mkdir"),
            (os, "mkdir"),
            (os, "makedirs"),
            (tempfile, "mkdtemp"),
        ]:
            refusing.setattr(target, name, _refuse)
        plan = plan_use_case("integration", parent="test3", build=True)

    assert plan.build
    assert one.host.exec.await_count == 0
    assert one.host.put.await_count == 0


def test_the_project_name_is_derived_from_each_parents_own_lab():
    a = _host("pa", "10.0.0.1")
    a.source_lab = "alpha"
    b = _host("pb", "10.0.0.2")
    b.source_lab = "beta"

    assert use_case_project_name(a, "integration") == compose_mod.use_case_project(
        "alpha", "integration"
    )
    assert use_case_project_name(a, "integration") == "alpha-integration-u"
    assert use_case_project_name(b, "integration") == "beta-integration-u"
    assert use_case_project_name(b, "integration", "mine") == "mine"


@pytest.mark.asyncio
async def test_a_composite_lab_deploys_each_parent_under_its_own_lab(tmp_path):
    compose = _compose_file(tmp_path, "core")
    project = _project("a", _frag(), composes=[compose])
    a = _wire(_host("pa", "10.0.0.1"))
    b = _wire(_host("pb", "10.0.0.2"))
    lab_a, lab_b = Lab(name="alpha"), Lab(name="beta")
    lab_a.add_host(a)
    lab_b.add_host(b)
    lab = lab_a + lab_b
    with _install(lab, [project]):
        first = await deploy("integration", parent="pa")
        second = await deploy("integration", parent="pb")

    assert first.projects == {"pa": "alpha-integration-u"}
    assert second.projects == {"pb": "beta-integration-u"}


def test_the_staged_builder_carries_services_and_timeout():
    files = [ROOT / "f.yml"]
    assert staged_down_command("p", files, LAUNCHER, stop_timeout=7, services=["api"]) == (
        f"sh {LAUNCHER} docker compose -p p -f {ROOT}/f.yml down --timeout 7 api"
    )
    assert staged_down_command("p", files, None) == (
        f"docker compose -p p -f {ROOT}/f.yml down --timeout 1"
    )
    assert label_down_command("p", stop_timeout=3) == (
        "docker compose -p p down --remove-orphans --timeout 3"
    )


def test_compose_dir_is_where_the_plan_stages(one):
    project = _project("a", _frag(), composes=[one.compose])
    with _install(one.lab, [project]):
        plan = plan_use_case("integration", parent="test3")
    assert all(t.remote.is_relative_to(compose_dir(ROOT, PROJ)) for t in plan.transfers)


def _real_archive_image(tmp_path):
    src = tmp_path / "src"
    (src / "docker").mkdir(parents=True)
    (src / "docker" / "Dockerfile").write_text("FROM alpine\n")
    archive = tmp_path / "ctx.tar"
    with tarfile.open(archive, "w") as tar:
        tar.add(src, arcname=".")
    return DockerImage(
        name="api",
        dockerfile=tmp_path / "docker" / "Dockerfile",
        context=archive,
        dockerfile_in_archive="docker/Dockerfile",
    )


def _real_dir_image(tmp_path):
    ctx = tmp_path / "ctx"
    ctx.mkdir()
    (ctx / "Dockerfile").write_text("FROM alpine\n")
    return DockerImage(name="api", dockerfile=ctx / "Dockerfile", context=ctx)


@pytest.mark.asyncio
@pytest.mark.parametrize("make_image", [_real_dir_image, _real_archive_image])
async def test_build_lines_appear_in_order_among_what_a_real_building_deploy_runs(one, make_image):
    project = _project("a", _frag(), composes=[one.compose], images=[make_image(one.tmp)])

    async def _listed(_parent, references):
        return references, "abc", _ok()

    with _install(one.lab, [project]), patch("otto.docker.build._read_back", _listed):
        plan = plan_use_case("integration", parent="test3", build=True)
        await deploy("integration", parent="test3", build=True)

    assert plan.build
    expected = [*plan.build, plan.up]
    recorded = [c for c in one.host.commands if c in expected]
    assert recorded == expected


def test_a_parent_whose_login_names_no_staging_root_is_refused(one):
    from otto.host.element import Element
    from otto.host.unix_host import UnixHost

    nameless = UnixHost(
        ip="10.0.0.9",
        element=Element(name="test9"),
        creds=[Cred(login="", password="x")],
        docker_capable=True,
    )
    project = _project("a", _frag(), composes=[one.compose])
    with _install(_lab(nameless), [project]), pytest.raises(StagingRefusedError):
        plan_use_case("integration", parent="test9")
