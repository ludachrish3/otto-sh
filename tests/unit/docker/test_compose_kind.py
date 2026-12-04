"""The ``docker_compose`` product kind: its keys, its hooks, and "installed" vs "current"."""

import dataclasses
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from otto.bootstrap import _register_compose_kind as register_compose_kind
from otto.declared import DeclaredEntry
from otto.docker import compose_kind as kind_mod
from otto.docker import resolve as resolve_mod
from otto.docker.build import DockerImageConfigError
from otto.docker.compose_kind import DockerComposeProduct
from otto.docker.observe import DockerVerbError
from otto.docker.receipt import RECEIPT_NAME, local_receipt
from otto.docker.reports import TeardownReport
from otto.docker.resolve import UseCaseResolutionError
from otto.host.errors import HostCommandError, StagingRefusedError
from otto.host.product import PRODUCT_KIND_BUILDER
from otto.result import CommandNotRunError, CommandResult
from otto.utils import Status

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


def _entry(base_dir=Path("/project"), cls=None, **params):
    params.setdefault("use_case", "integration")
    return DeclaredEntry(
        name="stack",
        kind=None if cls else "docker_compose",
        cls=cls,
        seam="products",
        owner="a",
        base_dir=base_dir,
        match={},
        params=params,
    )


def _build(host, **kw):
    return PRODUCT_KIND_BUILDER.build([_entry(**kw)], host)[0]


@dataclass(kw_only=True)
class CustomCompose(DockerComposeProduct):
    """What a ``class =`` entry names: the kind with one field of its own."""

    flavour: str = "plain"


@pytest.fixture
def world(tmp_path):
    compose = _compose_file(tmp_path, "core", services=("api", "db"))
    host = _wire(_host("test3", "10.10.200.13"))
    project = _project("a", _frag(), composes=[compose], images=["api"])
    return SimpleNamespace(tmp=tmp_path, host=host, lab=_lab(host), projects=[project])


# ── the entry's keys ─────────────────────────────────────────────────────────


def test_the_keys_and_their_defaults(tmp_path):
    product = _build(SimpleNamespace(id="h1"), base_dir=tmp_path)
    assert isinstance(product, DockerComposeProduct)
    assert (product.name, product.use_case, product.build, product.env_files) == (
        "stack",
        "integration",
        True,
        (),
    )
    assert product.kind == "docker_compose"


def test_env_files_are_anchored_at_the_project(tmp_path):
    product = _build(
        SimpleNamespace(id="h1"), base_dir=tmp_path, build=False, env_files=["a.env", "/abs/b.env"]
    )
    assert product.build is False
    assert product.env_files == (tmp_path / "a.env", Path("/abs/b.env"))


def test_the_kind_has_no_coverage_and_creates_hosts():
    product = _build(SimpleNamespace(id="h1"))
    assert DockerComposeProduct.uses_cov_dir is False
    assert DockerComposeProduct.creates_hosts is True
    assert product.instrumented() is False


@pytest.mark.parametrize(
    ("params", "match"),
    [
        ({"use_case": None}, r"requires an 'use_case' param"),
        ({"use_case": ""}, r"'use_case' must not be empty"),
        ({"build": "yes"}, r"'build' must be a bool"),
        ({"env_files": "a.env"}, r"'env_files' must be a list of strings"),
    ],
    ids=["missing", "empty", "build-type", "env-files-type"],
)
def test_bad_values_are_refused_naming_the_entry(params, match):
    if params.get("use_case", "x") is None:
        entry = _entry()
        entry.params.pop("use_case")
    else:
        entry = _entry(**params)
    with pytest.raises(ValueError, match=match) as caught:
        PRODUCT_KIND_BUILDER.build([entry], SimpleNamespace(id="h1"))
    assert "'stack'" in str(caught.value)


@pytest.mark.parametrize(
    "key",
    [
        "artifact",
        "stage_dir",
        "cov_dir",
        "instrumented",
        "build_root",
        "debug_log_globs",
        "dest_dir",
    ],
)
def test_keys_of_other_kinds_are_refused_by_name(key):
    with pytest.raises(ValueError, match=rf"unknown param\(s\): \['{key}'\]; valid: use_case"):
        _build(SimpleNamespace(id="h1"), **{key: "x"})


def test_a_class_entry_subclass_reads_its_own_field():
    entry = _entry(cls=f"{__name__}:CustomCompose", flavour="spicy")
    (product,) = PRODUCT_KIND_BUILDER.build([entry], SimpleNamespace(id="h1"))
    assert type(product) is CustomCompose
    assert (product.flavour, product.use_case) == ("spicy", "integration")


def test_a_class_entry_subclass_names_its_field_among_the_valid_keys():
    entry = _entry(cls=f"{__name__}:CustomCompose", nope=1)
    with pytest.raises(ValueError, match=r"valid: use_case, build, env_files, flavour"):
        PRODUCT_KIND_BUILDER.build([entry], SimpleNamespace(id="h1"))


# ── the hooks ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_stage_does_nothing(world):
    product = _build(world.host)
    assert (await product.stage(world.host)).status is Status.Success
    assert world.host.commands == []


@pytest.mark.asyncio
async def test_install_deploys_and_uninstall_tears_down(world):
    product = _build(world.host, build=False)
    with _install(world.lab, world.projects):
        installed = await product.install(world.host)
        assert installed.status is Status.Success
        assert any(" up -d" in c for c in world.host.commands)
        assert any(n == RECEIPT_NAME for n, _d, _t in world.host.staged)
        removed = await product.uninstall(world.host)
    assert removed.status is Status.Success
    assert any(" down " in c for c in world.host.commands)


@pytest.mark.asyncio
async def test_install_passes_the_products_inputs_to_deploy(world):
    env = world.tmp / "x.env"
    product = _build(world.host, base_dir=world.tmp, build=False, env_files=["x.env"])
    with patch.object(kind_mod, "deploy") as deploy:
        await product.install(world.host)
    deploy.assert_awaited_once_with("integration", parent="test3", build=False, env_files=(env,))


@pytest.mark.asyncio
async def test_no_env_files_is_none_to_deploy(world):
    product = _build(world.host)
    with patch.object(kind_mod, "deploy") as deploy:
        await product.install(world.host)
    deploy.assert_awaited_once_with("integration", parent="test3", build=True, env_files=None)


_ERRORS = [
    HostCommandError("up failed"),
    UseCaseResolutionError("no such use-case"),
    DockerVerbError("not a parent", field="parent"),
    StagingRefusedError("untrusted staging"),
    DockerImageConfigError("no Dockerfile"),
    OSError("cannot read x.env"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("hook", ["install", "uninstall"])
@pytest.mark.parametrize("error", _ERRORS, ids=lambda e: type(e).__name__)
async def test_each_listed_error_is_an_error_result(world, hook, error):
    product = _build(world.host)
    verb = "deploy" if hook == "install" else "teardown"
    with patch.object(kind_mod, verb, side_effect=error):
        result = await getattr(product, hook)(world.host)
    assert result.status is Status.Error
    assert result.msg == str(error)


@pytest.mark.asyncio
@pytest.mark.parametrize("hook", ["install", "uninstall"])
async def test_a_dry_run_decline_is_not_run(world, hook):
    product = _build(world.host)
    verb = "deploy" if hook == "install" else "teardown"
    declined = CommandNotRunError(verb, host="test3")
    with patch.object(kind_mod, verb, side_effect=declined):
        result = await getattr(product, hook)(world.host)
    assert result.status is Status.NotRun


@pytest.mark.asyncio
async def test_a_real_dry_run_install_and_uninstall_are_not_run(world):
    product = _build(world.host, build=False)
    with (
        _install(world.lab, world.projects),
        patch("otto.docker.deployment.is_dry_run", return_value=True),
    ):
        assert (await product.install(world.host)).status is Status.NotRun
        assert (await product.uninstall(world.host)).status is Status.NotRun
    assert world.host.put.await_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("hook", ["install", "uninstall"])
async def test_an_unlisted_error_propagates(world, hook):
    product = _build(world.host)
    verb = "deploy" if hook == "install" else "teardown"
    with (
        patch.object(kind_mod, verb, side_effect=KeyError("bug")),
        pytest.raises(KeyError, match="bug"),
    ):
        await getattr(product, hook)(world.host)


@pytest.mark.asyncio
async def test_a_failed_down_is_an_error_carrying_its_output(world):
    product = _build(world.host)
    failed = CommandResult(
        status=Status.Failed, output="network in use", command="docker compose down", retcode=1
    )
    report = TeardownReport(hosts={"test3": [failed]}, use_case="integration")
    with patch.object(kind_mod, "teardown", return_value=report):
        result = await product.uninstall(world.host)
    assert result.status is Status.Error
    assert "network in use" in result.msg
    assert "docker compose down" in result.msg


# ── installed and current ────────────────────────────────────────────────────


_RUN = "running Up 2 minutes"
_DONE = "exited Exited (0) 1 minute ago"
_UP = (_RUN, _RUN)


def _daemon(host, *, states=_UP, one_offs=(), receipt=None):
    """Answer the stack probes and the receipt read.

    *states* are the service containers' ``<state> <status>`` lines; *one_offs*
    are ``docker compose run`` containers, which both probes filter out by
    label.
    """

    async def _exec(cmd, *_a, **_kw):
        host.commands.append(cmd)
        if "--format" in cmd and "docker ps -a " in cmd:
            listed = states if "oneoff=False" in cmd else (*states, *one_offs)
            return _ok("".join(f"{line}\n" for line in listed))
        if "docker ps -aq" in cmd:
            counted = states if "oneoff=False" in cmd else (*states, *one_offs)
            return _ok("cid\n" * len(counted))
        if RECEIPT_NAME in cmd:
            if receipt is None:
                return CommandResult(status=Status.Failed, output="No such file", retcode=1)
            return _ok(json.dumps(dataclasses.asdict(receipt)))
        return _ok()

    host.exec.side_effect = _exec


def _local(world, **kw):
    kw.setdefault("build", False)
    with _install(world.lab, world.projects):
        return local_receipt("integration", parent="test3", **kw)


async def _states(world, product):
    with _install(world.lab, world.projects):
        installed = await product.is_installed(world.host)
        current = await product.is_current(world.host)
    return installed, current


@pytest.mark.asyncio
async def test_no_containers_is_neither_installed_nor_current(world):
    product = _build(world.host, build=False)
    _daemon(world.host, states=(), receipt=_local(world))
    assert await _states(world, product) == (False, False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "states",
    [
        (_RUN, "exited Exited (1) 1 minute ago"),
        (_RUN, "restarting Restarting (1) 3 seconds ago"),
        (_RUN, "created Created"),
        (_DONE, _DONE),
    ],
    ids=["a-service-exited-1", "restarting", "created", "stopped-cleanly"],
)
async def test_an_unhealthy_stack_is_installed_and_not_current(world, states):
    product = _build(world.host, build=False)
    _daemon(world.host, states=states, receipt=_local(world))
    assert await _states(world, product) == (True, False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "states",
    [
        _UP,
        (_RUN, _DONE),
        (_RUN,),
    ],
    ids=["all-running", "a-one-shot-exited-0", "a-profiled-service-never-started"],
)
async def test_a_healthy_stack_with_a_matching_receipt_is_current(world, states):
    product = _build(world.host, build=False)
    _daemon(world.host, states=states, receipt=_local(world))
    assert await _states(world, product) == (True, True)


@pytest.mark.asyncio
async def test_a_build_product_is_current_with_a_matching_build_receipt(world):
    product = _build(world.host)
    _daemon(world.host, receipt=_local(world, build=True))
    assert await _states(world, product) == (True, True)


@pytest.mark.asyncio
async def test_the_probes_ask_the_products_compose_project(world):
    product = _build(world.host, build=False)
    _daemon(world.host, receipt=_local(world))
    await _states(world, product)
    asked = [c for c in world.host.commands if "docker ps" in c or " ps -a" in c]
    assert asked
    assert all(f"com.docker.compose.project={PROJ}" in c or f"-p {PROJ} " in c for c in asked)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("build", "receipt_kw"),
    [
        (False, None),
        (True, {"build": False}),
        (False, {"env": {"X": "1"}}),
        (False, {"services": ["api"]}),
    ],
    ids=["no-receipt", "deploy-only-for-a-build-product", "verb-env", "narrowed-services"],
)
async def test_running_but_not_current(world, build, receipt_kw):
    product = _build(world.host, build=build)
    receipt = None if receipt_kw is None else _local(world, **receipt_kw)
    _daemon(world.host, receipt=receipt)
    assert await _states(world, product) == (True, False)


@pytest.mark.asyncio
async def test_a_deleted_local_input_is_not_current(world):
    env = world.tmp / "x.env"
    env.write_text("A=1\n")
    product = _build(world.host, base_dir=world.tmp, build=False, env_files=["x.env"])
    _daemon(world.host, receipt=_local(world, env_files=[env]))
    assert await _states(world, product) == (True, True)
    env.unlink()
    assert await _states(world, product) == (True, False)


@pytest.mark.asyncio
async def test_a_resolution_error_is_neither_installed_nor_current(world):
    product = _build(world.host, use_case="nosuch")
    _daemon(world.host, receipt=_local(world))
    assert await _states(world, product) == (False, False)


@pytest.mark.asyncio
async def test_a_dry_run_is_neither_installed_nor_current(world):
    product = _build(world.host, build=False)
    _daemon(world.host, receipt=_local(world))
    with (
        patch("otto.docker.compose.is_dry_run", return_value=True),
        patch("otto.docker.receipt.is_dry_run", return_value=True),
    ):
        assert await _states(world, product) == (False, False)


@pytest.mark.asyncio
async def test_install_leaves_the_receipt_is_current_compares_against(world):
    """The product's ``deploy`` call and its ``local_receipt`` call take the same inputs."""
    product = _build(world.host, build=False)
    with _install(world.lab, world.projects):
        await product.install(world.host)
    staged = {n: t for n, _d, t in world.host.staged}
    receipt = json.loads(staged[RECEIPT_NAME])
    assert receipt["deploy"] == _local(world).deploy


# ── debug logs ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_each_services_logs_land_in_its_own_file(world):
    product = _build(world.host, build=False)
    _daemon(world.host)
    real = world.host.exec.side_effect

    async def _exec(cmd, *a, **kw):
        if " logs " in cmd:
            world.host.commands.append(cmd)
            return _ok(f"log of {cmd.split()[-1]}\n")
        return await real(cmd, *a, **kw)

    world.host.exec.side_effect = _exec
    with _install(world.lab, world.projects):
        result = await product.get_debug_logs(world.host, dest=world.tmp)
    assert result.is_ok
    assert (world.tmp / "api.log").read_text() == "log of api\n"
    assert (world.tmp / "db.log").read_text() == "log of db\n"
    logs = [c for c in world.host.commands if " logs " in c]
    assert logs == [
        f"docker compose -p {PROJ} logs api",
        f"docker compose -p {PROJ} logs db",
    ]


@pytest.mark.asyncio
async def test_a_gone_stack_has_no_logs_and_is_not_a_failure(world, caplog):
    product = _build(world.host, build=False)
    _daemon(world.host, states=())
    with _install(world.lab, world.projects), caplog.at_level(logging.INFO):
        result = await product.get_debug_logs(world.host, dest=world.tmp)
    assert result.is_ok
    assert not list(world.tmp.glob("*.log"))
    assert not [c for c in world.host.commands if " logs " in c]
    assert "no compose logs to collect" in caplog.text


@pytest.mark.asyncio
async def test_a_dry_run_collects_no_logs(world):
    product = _build(world.host, build=False)
    with (
        _install(world.lab, world.projects),
        patch.object(kind_mod, "is_dry_run", return_value=True),
    ):
        result = await product.get_debug_logs(world.host, dest=world.tmp)
    assert result.is_ok
    assert world.host.commands == []
    assert not list(world.tmp.glob("*.log"))


@pytest.mark.asyncio
async def test_host_uninstall_hauls_the_service_logs_before_the_stack_goes(world):
    """``Host.uninstall`` gathers product logs before any product's teardown runs."""
    from otto import layout

    product = _build(world.host, build=False)
    world.host.products = [product]
    with _install(world.lab, world.projects):
        assert (await product.install(world.host)).is_ok
        installed = world.host.exec.side_effect
        down = []

        async def _exec(cmd, *a, **kw):
            if " logs " in cmd:
                return _ok(f"log of {cmd.split()[-1]}\n")
            if "docker ps -aq" in cmd:
                return _ok("" if down else "cid\n")
            if " down " in cmd:
                down.append(cmd)
            return await installed(cmd, *a, **kw)

        world.host.exec.side_effect = _exec
        assert (await world.host.uninstall()).is_ok
    assert down, "the stack was torn down"
    debug = layout.product_debug_dir(world.host._log_base(None), "test3", "stack")
    assert (debug / "api.log").read_text() == "log of api\n"
    assert (debug / "db.log").read_text() == "log of db\n"


@pytest.mark.asyncio
async def test_a_failed_one_off_does_not_make_the_stack_out_of_date(world):
    product = _build(world.host, build=False)
    _daemon(world.host, one_offs=("exited Exited (1) 1 minute ago",), receipt=_local(world))
    assert await _states(world, product) == (True, True)


@pytest.mark.asyncio
async def test_only_a_one_off_is_not_installed(world):
    """Neither probe counts a one-off: the stack's own ``down`` leaves one behind."""
    product = _build(world.host, build=False)
    _daemon(world.host, states=(), one_offs=(_RUN,), receipt=_local(world))
    assert await _states(world, product) == (False, False)


def _conflicting_world(world):
    """Two composes naming different users for one service: the selection refuses them."""
    a = _project(
        "a",
        _frag(composes=("acore",)),
        composes=[_compose_file(world.tmp, "acore", users=(("api", "postgres"),))],
    )
    b = _project(
        "b",
        _frag(composes=("bcore",)),
        composes=[_compose_file(world.tmp, "bcore", users=(("api", "root"),))],
    )
    world.projects = [a, b]
    return world


@pytest.mark.asyncio
async def test_a_conflicting_selection_is_not_current_and_warns_naming_it(world, caplog):
    from otto.docker.receipt import Receipt

    _conflicting_world(world)
    product = _build(world.host, build=False)
    _daemon(world.host, receipt=Receipt(version=1, deploy="d", build=None))
    with caplog.at_level(logging.WARNING, logger="otto.docker.compose_kind"):
        assert await _states(world, product) == (True, False)
    assert "conflicting declared users" in caplog.text


@pytest.mark.asyncio
async def test_settings_still_spelling_addr_are_not_current_and_the_install_names_ip(world, caplog):
    """The old spelling is caught by both hooks, and the install says how to migrate."""
    from otto.docker.receipt import Receipt

    world.projects = [
        _project(
            "a",
            _frag(env={"EDGE": "${otto:parent.addr}"}),
            composes=[_compose_file(world.tmp, "core", services=("api", "db"))],
        )
    ]
    product = _build(world.host, build=False)
    _daemon(world.host, receipt=Receipt(version=1, deploy="d", build=None))
    with caplog.at_level(logging.WARNING, logger="otto.docker.compose_kind"):
        assert (await _states(world, product))[1] is False
    assert "'addr' is now 'ip'" in caplog.text
    staged_before = list(world.host.staged)
    with _install(world.lab, world.projects):
        result = await product.install(world.host)
    assert result.status is Status.Error
    assert "${otto:parent.ip}" in result.msg
    assert world.host.staged == staged_before, "refused before anything is staged"


@pytest.mark.asyncio
async def test_debug_logs_of_a_conflicting_selection_never_raise(world):
    _conflicting_world(world)
    product = _build(world.host, build=False)
    _daemon(world.host)
    with _install(world.lab, world.projects):
        result = await product.get_debug_logs(world.host, dest=world.tmp)
    assert result.status is Status.Error
    assert "conflicting declared users" in result.msg


@pytest.mark.asyncio
async def test_a_receipt_read_the_host_refuses_is_not_current(world):
    product = _build(world.host, build=False)
    _daemon(world.host, receipt=_local(world))
    with patch.object(kind_mod, "read_receipt", side_effect=HostCommandError("cat refused")):
        assert await _states(world, product) == (True, False)
