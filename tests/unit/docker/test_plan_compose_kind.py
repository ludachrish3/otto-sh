"""The ``docker_compose`` kind's plan names the build, ``up`` and ``down`` its hooks run.

The kind is exempt from the line-for-line recorder differential (staging's
mkdir, tar, probes and the receipt write are not plan lines): the plan's
commands must appear, in order, among the commands a real install then
uninstall records.
"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from otto.bootstrap import _register_compose_kind as register_compose_kind
from otto.config.scope import DockerImage
from otto.declared import DeclaredEntry
from otto.docker import resolve as resolve_mod
from otto.docker.compose import label_down_command
from otto.docker.deployment import plan_use_case
from otto.host.product import PRODUCT_KIND_BUILDER

from .deploy_doubles import _compose_file, _host, _install, _lab, _ok, _project, _wire
from .test_resolve_select import _frag

PROJ = "unix-integration-u"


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


@pytest.fixture(autouse=True)
def _kind():
    register_compose_kind()


def _product(host, **params):
    params.setdefault("use_case", "integration")
    entry = DeclaredEntry(
        name="stack",
        kind="docker_compose",
        seam="products",
        owner="a",
        base_dir=Path("/project"),
        match={},
        params=params,
    )
    return PRODUCT_KIND_BUILDER.build([entry], host)[0]


@pytest.fixture
def world(tmp_path):
    ctx = tmp_path / "ctx"
    ctx.mkdir()
    (ctx / "Dockerfile").write_text("FROM alpine\n")
    image = DockerImage(name="api", dockerfile=ctx / "Dockerfile", context=ctx)
    compose = _compose_file(tmp_path, "core")
    host = _wire(_host("test3", "10.10.200.13"))
    project = _project("a", _frag(), composes=[compose], images=[image])
    return SimpleNamespace(tmp=tmp_path, host=host, lab=_lab(host), projects=[project])


async def _listed(_parent, references):
    return references, "abc", _ok()


@pytest.mark.asyncio
@pytest.mark.parametrize("build", [True, False], ids=["build", "no-build"])
async def test_the_plans_commands_appear_in_order_in_a_real_install_then_uninstall(world, build):
    product = _product(world.host, build=build)
    with _install(world.lab, world.projects), patch("otto.docker.build._read_back", _listed):
        plan = product.plan(world.host)
        assert (await product.stage(world.host)).is_ok
        assert (await product.install(world.host)).is_ok
        assert (await product.uninstall(world.host)).is_ok

    assert plan.stage == []
    assert len(plan.install) == (2 if build else 1)
    assert len(plan.uninstall) == 1
    expected = [*plan.install, *plan.uninstall]
    recorded = [c for c in world.host.commands if c in expected]
    assert recorded == expected


def test_the_plan_is_the_planners_with_the_kinds_gaps(world):
    product = _product(world.host)
    with _install(world.lab, world.projects):
        plan = product.plan(world.host)
        planned = plan_use_case("integration", parent="test3", build=True)
    assert plan.install == [*planned.build, planned.up]
    assert plan.uninstall == [planned.down]
    assert plan.unchecked == [
        *planned.unchecked,
        (
            "the files install stages on test3 first (the build contexts, the compose files and "
            "the env launcher)"
        ),
        "whether the running stack is current",
    ]
    assert plan.install_refused is False


@pytest.mark.asyncio
async def test_the_label_fallback_is_unchecked_and_is_what_teardown_runs_without_staging(world):
    product = _product(world.host, build=False)
    with _install(world.lab, world.projects):
        plan = product.plan(world.host)
        await product.install(world.host)
        world.host.staged.clear()
        world.host.commands.clear()
        assert (await product.uninstall(world.host)).is_ok
    assert (
        "if the staged files are gone from test3, teardown falls back to the project label"
        in plan.unchecked
    )
    (down,) = [c for c in world.host.commands if " down " in c]
    assert down == label_down_command(PROJ)


def test_a_resolution_error_refuses_the_install(world):
    product = _product(world.host, use_case="nosuch")
    with _install(world.lab, world.projects):
        plan = product.plan(world.host)
    assert plan.install_refused is True
    assert plan.install == plan.uninstall == plan.stage == []
    (line,) = plan.unchecked
    assert "nosuch" in line
