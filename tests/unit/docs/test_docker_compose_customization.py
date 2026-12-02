"""The ``docker_compose`` kind's worked customization does what its plan says.

``PrunedStack`` (``docs/examples/docker-deliverable/pylib/deliverable/``) adds
one step after the kind's teardown. Its real hooks run here against the
docker unit tests' recording host, over a real install and uninstall of the
kind: the uninstall must run the kind's ``down`` and THEN the added
``docker image rm``, and the plan must list both, in that order. The page's
dry-run block is held by ``test_docker_deliverable_example``.
"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from otto.bootstrap import _register_compose_kind as register_compose_kind
from otto.config.scope import DockerImage
from otto.declared import DeclaredEntry
from otto.docker import resolve as resolve_mod
from otto.host.product import PRODUCT_KIND_BUILDER
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.private_root import trusted_private_roots  # noqa: F401 — fixture
from tests.unit.docker.deploy_doubles import (
    _compose_file,
    _host,
    _install,
    _lab,
    _ok,
    _project,
    _wire,
)
from tests.unit.docker.test_resolve_select import _frag

PYLIB = CHECKOUT_ROOT / "docs" / "examples" / "docker-deliverable" / "pylib"


@pytest.fixture(autouse=True)
def _setup(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "u")
    monkeypatch.syspath_prepend(str(PYLIB))
    register_compose_kind()
    with (
        patch.object(resolve_mod, "scope_for_project", return_value=None),
        patch("otto.docker.compose._CONTAINER_ID_RESOLVE_TIMEOUT_S", 0),
    ):
        yield
    import sys

    for name in [n for n in sys.modules if n.split(".")[0] == "deliverable"]:
        sys.modules.pop(name)


@pytest.fixture
def world(tmp_path: Path):
    ctx = tmp_path / "ctx"
    ctx.mkdir()
    (ctx / "Dockerfile").write_text("FROM alpine\n")
    image = DockerImage(name="api", dockerfile=ctx / "Dockerfile", context=ctx)
    host = _wire(_host("test3", "10.10.200.13"))

    async def _run(cmd, *_a, **_kw):  # a hook's host.run, recorded with the exec calls
        host.commands.append(cmd)
        return _ok(command=cmd)

    host.run = AsyncMock(side_effect=_run)
    project = _project("a", _frag(), composes=[_compose_file(tmp_path, "core")], images=[image])
    return SimpleNamespace(host=host, lab=_lab(host), projects=[project])


def _stack(host):
    entry = DeclaredEntry(
        name="stack",
        kind=None,
        cls="deliverable.custom_compose:PrunedStack",
        seam="products",
        owner="a",
        base_dir=Path("/project"),
        match={},
        params={"use_case": "integration", "image": "api:latest"},
    )
    (built,) = PRODUCT_KIND_BUILDER.build([entry], host)
    return built


async def _listed(_parent, references):
    return references, "abc", _ok()


@pytest.mark.asyncio
@pytest.mark.usefixtures("trusted_private_roots")
async def test_the_hooks_run_the_plans_lines_in_order(world):
    stack = _stack(world.host)
    assert type(stack).__name__ == "PrunedStack"
    with _install(world.lab, world.projects), patch("otto.docker.build._read_back", _listed):
        plan = stack.plan(world.host)
        assert (await stack.install(world.host)).is_ok
        world.host.commands.clear()
        assert (await stack.uninstall(world.host)).is_ok
    down, removal = plan.uninstall
    assert " down " in down
    assert removal == "docker image rm api:latest"
    recorded = [c for c in world.host.commands if c in plan.uninstall]
    assert recorded == [down, removal]
