"""``--ensure`` and the ``ensure(...)`` markers take the wave routes (#1612, task 6).

Every converge entry reaches the real orchestrator over stock ``ProjectActions``
and minimal ``BaseHost`` fakes (borrowed from ``test_install_waves_walk``), so
nothing here stubs the walk: a converge that looped hosts by hand instead of
calling it would show as a wrong cross-host order in the shared log.

The fleet is two hosts with products at orders 0 and 1 on each. Installing, every
order-0 product must finish before any order-1 product starts; uninstalling,
every order-1 product goes before any order-0 one.
"""

import pytest

from otto.context import OttoContext
from otto.params import OptionsSource
from otto.project import ProjectActions, orchestrator, register_project_actions
from otto.registry import registering_project
from otto.result import Result
from otto.suite import pytest_plugin
from otto.suite.markers import ENSURE_VERBS
from otto.utils import Status
from tests._fixtures.bootstrap_seam import seed_scope_verdicts
from tests._fixtures.fake_project import fake_project
from tests.unit.project.test_actions import _PhasedCtx
from tests.unit.project.test_install_waves_walk import _P, _Host

pytestmark = pytest.mark.asyncio


class _S(_P):
    """A ``_P`` whose installed state is real: install sets it, uninstall clears it."""

    def __init__(self, *a, installed=False, **k):
        super().__init__(*a, **k)
        self.installed = installed

    async def is_installed(self, host):
        return self.installed

    async def is_current(self, host):
        return True

    async def install(self, host):
        result = await super().install(host)
        self.installed = result.is_ok
        return result

    async def uninstall(self, host):
        result = await super().uninstall(host)
        self.installed = not result.is_ok
        return result


class _Lab(_PhasedCtx):
    """The phased double with the orchestrator's own seams (as test_ensure_differential's)."""

    _resolve_scopes = OttoContext._resolve_scopes

    def __init__(self, hosts):
        super().__init__(hosts)
        seed_scope_verdicts(self, {})
        self.include_projects = ()
        self.exclude_projects = ()

    @property
    def unscoped(self):
        return self


@pytest.fixture
def lab(monkeypatch):
    """Return a builder: ``{host: [(name, order, installed)]}`` -> ``(log, products by name)``.

    The one-project lab ``acme`` runs stock ``ProjectActions``.
    """

    def build(states):
        log = []
        hosts = []
        by_name = {}
        for host_id, products in states.items():
            built = []
            for name, order, installed in products:
                by_name[name] = _S(name, order, log, installed=installed)
                built.append(by_name[name])
            hosts.append(_Host(host_id, built, log))
        ctx = _Lab(hosts)
        project = fake_project("acme")
        ctx.projects = [project]
        ctx.ordered_projects = [project]
        monkeypatch.setattr("otto.run_context.get_context", lambda: ctx)
        return log, by_name

    with registering_project("acme"):

        @register_project_actions
        class _Stock(ProjectActions):
            pass

    return build


_FRESH = {
    "h1": [("a", 0, False), ("b", 1, False)],
    "h2": [("c", 0, False), ("d", 1, False)],
}
_INSTALLED = {
    "h1": [("a", 0, True), ("b", 1, True)],
    "h2": [("c", 0, True), ("d", 1, True)],
}
# some on, some off: the PARTIAL state the recovery teardown exists for
_PARTIAL = {
    "h1": [("a", 0, True), ("b", 1, False)],
    "h2": [("c", 0, True), ("d", 1, True)],
}


def _assert_install_waves(log):
    """Every order-0 install that ran finished before any order-1 install started."""
    assert any(e.startswith("start:") for e in log), log
    for low in ("a", "c"):
        for high in ("b", "d"):
            if f"end:{low}" in log and f"start:{high}" in log:
                assert log.index(f"end:{low}") < log.index(f"start:{high}"), (low, high, log)


def _assert_reverse_waves(log):
    """Every order-1 uninstall that ran precedes every order-0 one that ran."""
    assert any(e.startswith("uninstall:") for e in log), log
    for high in ("b", "d"):
        for low in ("a", "c"):
            if f"uninstall:{high}" in log and f"uninstall:{low}" in log:
                assert log.index(f"uninstall:{high}") < log.index(f"uninstall:{low}"), (
                    high,
                    low,
                    log,
                )


async def _install_via(route, kwargs):
    if route == "ensure_installed":
        return await orchestrator.ensure_installed(opts=OptionsSource.from_kwargs(kwargs))
    if route == "install --ensure":
        return await orchestrator.install(
            opts=OptionsSource.from_kwargs({"ensure": True, **kwargs})
        )
    if route == "run_project_instruction":
        return await orchestrator.run_project_instruction("install", {"ensure": True, **kwargs})
    # the marker's converge raises on a failure and returns nothing on success
    await pytest_plugin._converge("installed", OptionsSource.from_kwargs(kwargs))
    return Result(status=Status.Success)


_INSTALL_ROUTES = [
    "ensure_installed",
    "install --ensure",
    "run_project_instruction",
    "ensure('installed') marker",
]


@pytest.mark.parametrize("route", _INSTALL_ROUTES)
async def test_ensure_install_from_uninstalled_runs_the_waves(lab, route):
    log, _ = lab(_FRESH)
    result = await _install_via(route, {})
    assert result.is_ok, result.msg
    _assert_install_waves(log)


@pytest.mark.parametrize("route", _INSTALL_ROUTES)
@pytest.mark.parametrize("recover", [True, False])
async def test_ensure_install_from_partial_runs_both_waves(lab, route, recover):
    log, products = lab(_PARTIAL)
    result = await _install_via(route, {"recover_partial": recover})
    assert result.is_ok, result.msg
    assert all(p.installed for p in products.values())
    uninstalls = [i for i, e in enumerate(log) if e.startswith("uninstall:")]
    starts = [i for i, e in enumerate(log) if e.startswith("start:")]
    if recover:
        # the recovery teardown ran in reverse waves, entirely before the fresh install
        _assert_reverse_waves(log)
        assert max(uninstalls) < min(starts)
        assert "uninstall:a" in log
        assert "uninstall:d" in log
    else:
        # no teardown: only the missing product installs, over the remnants
        assert not uninstalls
        assert [e for e in log if e.startswith("start:")] == ["start:b"]
    _assert_install_waves(log)


@pytest.mark.parametrize("route", ["ensure_uninstalled", "ensure('uninstalled') marker"])
@pytest.mark.parametrize("fleet", [_INSTALLED, _PARTIAL], ids=["installed", "partial"])
async def test_ensure_uninstalled_runs_the_reverse_waves(lab, route, fleet):
    log, products = lab(fleet)
    source = OptionsSource.from_kwargs({"product_logs": False, "debug_logs": False})
    if route == "ensure_uninstalled":
        result = await orchestrator.ensure_uninstalled(opts=source)
    else:
        await pytest_plugin._converge("uninstalled", source)
        result = Result(status=Status.Success)
    assert result.is_ok, result.msg
    assert not any(p.installed for p in products.values())
    _assert_reverse_waves(log)


async def test_ensure_skips_run_no_wave(lab):
    log, _ = lab(_INSTALLED)
    assert (await orchestrator.ensure_installed()).status is Status.Skipped
    log2, _ = lab(_FRESH)
    assert (await orchestrator.ensure_uninstalled()).status is Status.Skipped
    for entries in (log, log2):
        assert not [e for e in entries if e.startswith(("start:", "uninstall:"))]


async def test_markers_name_the_functions_the_flag_calls():
    """The marker's step table points at orchestrator verbs the flag also reaches."""
    assert ENSURE_VERBS["installed"] == "ensure_installed"
    assert ENSURE_VERBS["uninstalled"] == "ensure_uninstalled"
    for name in ENSURE_VERBS.values():
        assert callable(getattr(orchestrator, name))
