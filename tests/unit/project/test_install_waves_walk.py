"""The project walk drives the wave runner across the fleet (#1612, task 4).

Stock hosts here are minimal ``BaseHost`` subclasses that do not replace
``install``/``uninstall``, so ``runs_stock`` holds and the walk hands them to
the wave runner; their products record every step into one shared log, so a
test reads the cross-host order. A host class that replaces the verb (the
spec's whole-verb override) is a subclass of the same fake.
"""

import asyncio

import pytest

from otto.host import product as product_mod
from otto.host.errors import ContainerNotRunningError
from otto.host.host import BaseHost
from otto.host.product import Product
from otto.host.toolchain import Toolchain
from otto.project import CleanupOptions, InstallOptions, ProjectActions, UninstallOptions
from otto.registry import registering_project
from otto.result import Result
from otto.utils import Status
from tests._fixtures.fake_project import fake_project
from tests.unit.project.test_actions import (
    _ALL,
    _CLEANUP_STEPS,
    _actions,
    _phased_lab,
    _PhasedCtx,
    staging_removals,  # noqa: F401 — the fixture, borrowed by name
)

pytestmark = pytest.mark.asyncio


async def _yield(times=3):
    for _ in range(times):
        await asyncio.sleep(0)


class _P(Product):
    """A product that logs check, stage, and the start and end of install/uninstall."""

    def __init__(
        self,
        name,
        order,
        log,
        *,
        owner="acme",
        fail=False,
        delay=0,
        on_install=None,
        check_raises=None,
        stage_fails=False,
    ):
        self.name = name
        self.install_order = order
        self.owner = owner
        self.log = log
        self.fail = fail
        self.delay = delay
        self.on_install = on_install
        self.check_raises = check_raises
        self.stage_fails = stage_fails

    def _result(self):
        if self.fail:
            return Result(status=Status.Failed, msg=f"{self.name} broke")
        return Result(status=Status.Success)

    async def stage(self, host):
        self.log.append(f"stage:{self.name}")
        if self.stage_fails:
            return Result(status=Status.Failed, msg=f"{self.name} stage broke")
        return Result(status=Status.Success)

    async def is_installed(self, host):
        self.log.append(f"check:{self.name}")
        if self.check_raises is not None:
            raise self.check_raises
        return False

    async def is_current(self, host):  # pragma: no cover - never installed
        return True

    async def install(self, host):
        self.log.append(f"start:{self.name}")
        await _yield(3 + self.delay)
        self.log.append(f"end:{self.name}")
        if self.on_install is not None:
            self.on_install()
        return self._result()

    async def uninstall(self, host):
        self.log.append(f"uninstall:{self.name}")
        return self._result()


class _StackP(_P):
    """A product whose install brings up lab hosts (a compose stack)."""

    creates_hosts = True


class _Host(BaseHost):
    """A stock host: only the connection-facing pieces are faked."""

    def __init__(self, host_id, products, log, *, running=None):
        self.id = host_id
        self.products = list(products)
        self.dev_tools = []
        self.debug_log_globs = []
        self.toolchain = Toolchain()
        self.source_lab = ""
        self.shadowed_products = []
        self.log = log
        if running is not None:

            async def is_running():
                return running

            self.is_running = is_running

    def _log_command(self, text, *a, **k):
        pass

    async def get_product_logs(self, *, dest=None, owner=None):
        self.log.append(f"product_logs:{self.id}")
        return Result(status=Status.Success)

    async def get_debug_logs(self, *, dest=None):
        self.log.append(f"debug_logs:{self.id}")
        return Result(status=Status.Success)

    # cleanup's removal steps, recorded so a test can see none ran
    async def remove_coverage_dirs(self, *, owner=None):
        self.log.append(f"remove_coverage_dirs:{self.id}")
        return Result(status=Status.Success)

    async def uninstall_dev_tools(self, *, owner=None):
        self.log.append(f"uninstall_dev_tools:{self.id}")
        return Result(status=Status.Success)

    async def remove_staged_files(self, *, owner=None):
        self.log.append(f"remove_staged_files:{self.id}")
        return Result(status=Status.Success)

    async def _exec_one(self, *a, **k):  # pragma: no cover
        raise AssertionError("contacted the host")

    async def get(self, *a, **k):  # pragma: no cover
        raise NotImplementedError

    async def put(self, *a, **k):  # pragma: no cover
        raise NotImplementedError


class _Whole(_Host):
    """A host class that replaces ``install``: it runs all its products at once."""

    async def install(self, *, stage_only=False, owner=None):
        self.log.append(f"whole:start:{owner}")
        await _yield(6)
        self.log.append("whole:end")
        return Result(status=Status.Success)

    async def uninstall(self, *, get_product_logs=True, get_debug_logs=True, owner=None):
        self.log.append(f"whole:uninstall:{owner}")
        return Result(status=Status.Success)


def _ctx(*hosts):
    return _PhasedCtx(list(hosts))


async def test_project_install_cross_host_barrier():
    """Chris's 0/1/1: the order-0 product finishes before either order-1 starts; those overlap."""
    log = []
    h1 = _Host("h1", [_P("a", 0, log), _P("b", 1, log)], log)
    h2 = _Host("h2", [_P("c", 1, log)], log)
    result = await _actions(_ctx(h1, h2)).install(InstallOptions())
    assert result.is_ok, result.msg
    # layers: every check, then every stage, then the waves
    last_check = max(i for i, e in enumerate(log) if e.startswith("check:"))
    first_stage = min(i for i, e in enumerate(log) if e.startswith("stage:"))
    last_stage = max(i for i, e in enumerate(log) if e.startswith("stage:"))
    first_start = min(i for i, e in enumerate(log) if e.startswith("start:"))
    assert last_check < first_stage
    assert last_stage < first_start
    assert log.index("end:a") < log.index("start:b")
    assert log.index("end:a") < log.index("start:c")
    # the two order-1 products, on two hosts, overlap
    assert max(log.index("start:b"), log.index("start:c")) < min(
        log.index("end:b"), log.index("end:c")
    )


async def test_stack_phase_first():
    """The stack host finishes all its layers before the rest's check; the fleet is listed again."""
    log = []
    created = _Host("stack.web", [_P("web", 0, log)], log)
    ctx = _ctx()

    def _bring_up():
        ctx.hosts.append(created)

    # Order 1 on the stack, 0 on the rest: install_order cannot jump a phase.
    stack = _Host("parent", [_StackP("stack", 1, log, on_install=_bring_up)], log)
    plain = _Host("plain", [_P("app", 0, log)], log)
    ctx.hosts.extend([plain, stack])
    result = await _actions(ctx).install(InstallOptions())
    assert result.is_ok, result.msg
    assert log[:4] == ["check:stack", "stage:stack", "start:stack", "end:stack"]
    # the rest phase saw the host the stack brought up
    assert {"check:app", "check:web", "start:app", "start:web"} <= set(log[4:])
    # listed once for the split, once again for the second phase
    assert ctx.scope_owners == ["acme", "acme"]


async def test_failure_reported_in_fleet_order():
    """Two hosts fail in one wave: the reported failure names the first in fleet order."""
    log = []
    slow = _Host("h1", [_P("a", 0, log, fail=True, delay=10)], log)
    fast = _Host("h2", [_P("b", 0, log, fail=True)], log)
    result = await _actions(_ctx(slow, fast)).install(InstallOptions())
    assert log.index("end:b") < log.index("end:a")  # h2 failed first in time
    assert result.status is Status.Failed
    assert result.msg.startswith("host 'h1'"), result.msg
    assert "a broke" in result.msg


async def test_override_one_order_runs_whole():
    """A host class replacing install, all products order 0: its install runs once, concurrently."""
    log = []
    stock = _Host("h1", [_P("a", 0, log)], log)
    whole = _Whole("h2", [_P("b", 0, log), _P("c", 0, log)], log)
    result = await _actions(_ctx(stock, whole)).install(InstallOptions())
    assert result.is_ok, result.msg
    assert log.count("whole:start:acme") == 1
    # the runner never reached the replaced host's products
    assert not any(e.endswith((":b", ":c")) for e in log)
    # concurrent with the runner's host: the two runs overlap in time
    assert log.index("whole:start:acme") < log.index("end:a")
    assert log.index("check:a") < log.index("whole:end")


async def test_override_many_orders_refused():
    """A host class replacing install in a phase with orders 0 and 1 is refused before any step."""
    log = []
    stock = _Host("h1", [_P("a", 0, log)], log)
    whole = _Whole("h2", [_P("b", 0, log), _P("c", 1, log)], log)
    result = await _actions(_ctx(stock, whole)).install(InstallOptions())
    assert result.status is Status.Error
    assert "'h2'" in result.msg
    assert "_Whole" in result.msg
    assert "install" in result.msg
    assert log == []  # no host's check, stage or install ran


async def test_stopped_container_passed_over_in_uninstall():
    """Review Focus 4: a stopped container is passed over, Skipped, and the waves still run."""
    log = []
    live = _Host("h1", [_P("a", 0, log), _P("b", 1, log)], log)
    stopped = _Host("h2", [_P("c", 0, log)], log, running=False)
    result = await _actions(_ctx(live, stopped)).uninstall(UninstallOptions())
    assert result.status is Status.Skipped
    assert result.msg == "host 'h2': container not running"
    # product logs once, then the waves highest first; no debug logs; nothing on h2
    assert log == ["product_logs:h1", "uninstall:b", "uninstall:a"]


async def test_cleanup_overridden_uninstall_unphased(staging_removals):  # noqa: F811
    """A project's uninstall override: cleanup is one unphased sweep, as before."""
    del staging_removals
    called = []

    class _Own(ProjectActions):
        async def uninstall(self, opts):
            called.append(opts)
            return Result(status=Status.Success)

    ctx, _ = _phased_lab()
    assert (await _actions(ctx, cls=_Own).cleanup(CleanupOptions())).is_ok
    assert len(called) == 1
    assert ctx.log == (
        [(h, v) for v in _CLEANUP_STEPS[1:] for h in _ALL]
        + [(h, "remove_project_staging") for h in _ALL]
    )


async def test_provider_product_orders():
    """A provider-built product with install_order 1 waits for the declared order-0 product."""
    log = []
    with registering_project("acme"):
        product_mod.register_product_provider(
            lambda host: [_P("prov", 1, log, owner=None)] if host.id == "h2" else []
        )
    h1 = _Host("h1", [_P("declared", 0, log)], log)
    h2 = _Host("h2", [], log)
    for host in (h1, h2):
        product_mod.apply_product_providers(host)
    assert [(p.name, p.owner) for p in h2.products] == [("prov", "acme")]
    # h2 first in the fleet: a walk without the barrier would start prov first.
    result = await _actions(_ctx(h2, h1)).install(InstallOptions())
    assert result.is_ok, result.msg
    assert log.index("end:declared") < log.index("start:prov")


# ── the refusal is per walk: every phase is decided before the first runs ──


def _stack_and_whole(log):
    """A stack host S, and in the rest phase a host replacing the verbs with orders 0 and 1."""
    stack = _Host("parent", [_StackP("stack", 0, log)], log)
    whole = _Whole("h2", [_P("b", 0, log), _P("c", 1, log)], log)
    return stack, whole


async def test_phased_uninstall_refused_before_the_stack_phase():
    """A refusing rest phase stops the walk before any phase: S's uninstall never ran."""
    log = []
    stack, whole = _stack_and_whole(log)
    result = await _actions(_ctx(stack, whole)).uninstall(UninstallOptions())
    assert result.status is Status.Error
    assert "'h2'" in result.msg
    assert "_Whole" in result.msg
    assert log == []


@pytest.mark.parametrize("phased", [True, False], ids=["phased", "unphased"])
async def test_cleanup_refused_before_anything_is_removed(staging_removals, phased):  # noqa: F811
    """Both cleanup paths refuse up front: no product, coverage, tool or file removal ran."""
    log = []
    stack, whole = _stack_and_whole(log)
    plain = _Host("plain", [_P("app", 0, log)], log)
    ctx = _ctx(*([stack] if phased else []), plain, whole)
    result = await _actions(ctx).cleanup(CleanupOptions())
    assert result.status is Status.Error
    assert "'h2'" in result.msg
    assert log == []
    assert ctx.log == []
    assert staging_removals.seen == []


async def test_phased_install_refused_before_the_stack_phase():
    """A refusing rest phase, known up front, stops the walk before S installs."""
    log = []
    stack, whole = _stack_and_whole(log)
    result = await _actions(_ctx(stack, whole)).install(InstallOptions())
    assert result.status is Status.Error
    assert "'h2'" in result.msg
    assert log == []


async def test_install_refuses_a_host_the_stack_created_before_the_rest_phase():
    """A host new after the stack phase triggers the refusal before phase 2; phase 1 ran."""
    log = []
    ctx = _ctx()
    created = _Whole("stack.web", [_P("b", 0, log), _P("c", 1, log)], log)
    stack = _Host(
        "parent", [_StackP("stack", 0, log, on_install=lambda: ctx.hosts.append(created))], log
    )
    plain = _Host("plain", [_P("app", 0, log)], log)
    ctx.hosts.extend([plain, stack])
    result = await _actions(ctx).install(InstallOptions())
    assert result.status is Status.Error
    assert "'stack.web'" in result.msg
    assert log == ["check:stack", "stage:stack", "start:stack", "end:stack"]


# ── a failed host drops out of the layers (Chris, 2026-12-04) ──


def _starts(log):
    return [e.removeprefix("start:") for e in log if e.startswith("start:")]


async def test_a_stopped_container_on_install_drops_out_and_the_rest_install():
    """Spec goal 6: a stopped container's check raises; the other hosts install every wave."""
    log = []
    live = _Host("h1", [_P("a", 0, log), _P("b", 1, log)], log)
    down = ContainerNotRunningError("Container 'h2' is not running")
    stopped = _Host("h2", [_P("c", 0, log, check_raises=down)], log)
    other = _Host("h3", [_P("d", 1, log)], log)
    result = await _actions(_ctx(live, stopped, other)).install(InstallOptions())
    assert sorted(_starts(log)) == ["a", "b", "d"]
    assert "stage:c" not in log
    assert result.status is Status.Error
    assert result.msg.startswith("host 'h2'"), result.msg
    assert "is not running" in result.msg


async def test_a_stage_failure_drops_that_host_and_the_rest_install_their_waves():
    """Spec goal 6: one host's staging fails; the other hosts install both their waves."""
    log = []
    h1 = _Host("h1", [_P("a", 0, log), _P("b", 1, log)], log)
    h2 = _Host("h2", [_P("c", 0, log, stage_fails=True), _P("e", 1, log)], log)
    h3 = _Host("h3", [_P("d", 1, log)], log)
    result = await _actions(_ctx(h1, h2, h3)).install(InstallOptions())
    assert sorted(_starts(log)) == ["a", "b", "d"]
    assert log.index("end:a") < log.index("start:d")
    assert result.status is Status.Failed
    assert "c stage broke" in result.msg


async def test_a_failed_check_on_the_order_0_host_leaves_order_1_installing():
    """Spec goal 6 (Chris's ruling): a check failure is not an install failure; wave 1 runs."""
    log = []
    h1 = _Host("h1", [_P("a", 0, log, check_raises=OSError("unreachable"))], log)
    h2 = _Host("h2", [_P("b", 1, log)], log)
    h3 = _Host("h3", [_P("c", 1, log)], log)
    result = await _actions(_ctx(h1, h2, h3)).install(InstallOptions())
    assert sorted(_starts(log)) == ["b", "c"]
    assert result.status is Status.Error
    assert "unreachable" in result.msg


@pytest.mark.parametrize("halt", [False, True], ids=["carry-on", "halt"])
async def test_halt_install_on_failure_reaches_the_runner(halt):
    """Spec goal 6: the project's halt_install_on_failure decides whether B's wave 1 installs."""
    log = []
    h1 = _Host("h1", [_P("a", 0, log, fail=True), _P("a1", 1, log)], log)
    h2 = _Host("h2", [_P("b", 0, log), _P("b1", 1, log)], log)
    project = fake_project("acme", halt_install_on_failure=halt)
    result = await _actions(_ctx(h1, h2), project=project).install(InstallOptions())
    assert sorted(_starts(log)) == (["a", "b"] if halt else ["a", "b", "b1"])
    assert result.status is Status.Failed
    assert result.msg.startswith("host 'h1'"), result.msg
    assert "a broke" in result.msg


@pytest.mark.parametrize("halt", [False, True], ids=["carry-on", "halt"])
async def test_a_failed_stack_phase_stops_the_rest_phase_whatever_the_setting(halt):
    """Spec goal 6: the stack creates hosts the rest may need, so its failure stops the walk."""
    log = []
    stack = _Host("parent", [_StackP("stack", 0, log, fail=True)], log)
    plain = _Host("plain", [_P("app", 0, log)], log)
    project = fake_project("acme", halt_install_on_failure=halt)
    result = await _actions(_ctx(plain, stack), project=project).install(InstallOptions())
    assert result.status is Status.Failed
    assert "stack broke" in result.msg
    assert log == ["check:stack", "stage:stack", "start:stack", "end:stack"]


async def test_override_one_order_uninstall_runs_whole():
    """Spec goal 10: a host class replacing uninstall, one order in its phase: it runs whole."""
    log = []
    stock = _Host("h1", [_P("a", 0, log)], log)
    whole = _Whole("h2", [_P("b", 0, log), _P("c", 0, log)], log)
    result = await _actions(_ctx(stock, whole)).uninstall(UninstallOptions())
    assert result.is_ok, result.msg
    assert log.count("whole:uninstall:acme") == 1
    assert "uninstall:a" in log
    assert not any(e.endswith((":b", ":c")) for e in log)


async def test_a_stopped_containers_order_does_not_count_toward_the_refusal():
    """Spec goal 10: the only second order is on a stopped container, so no refusal."""
    log = []
    stock = _Host("h1", [_P("a", 0, log)], log)
    whole = _Whole("h2", [_P("b", 0, log)], log)
    stopped = _Host("h3", [_P("c", 1, log)], log, running=False)
    result = await _actions(_ctx(stock, whole, stopped)).uninstall(UninstallOptions())
    assert result.status is Status.Skipped, result.msg
    assert result.msg == "host 'h3': container not running"
    assert log.count("whole:uninstall:acme") == 1
    assert "uninstall:a" in log
    assert "uninstall:c" not in log
