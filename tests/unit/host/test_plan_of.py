"""``plan_of``: every plan of a product or tool, noting each hook its plan does not describe."""

import ast
from pathlib import Path

import pytest

import otto
from otto.host.kmod_kind import KmodProduct
from otto.host.kmod_tool_kind import KmodcovTool
from otto.host.product import Product, ShellProduct, plan_of
from otto.result import Result
from otto.utils import Status
from tests._fixtures import class_products
from tests.unit.host.test_class_entries import (
    _STEMS,
    _AnyHost,
    _build_one,
    _class_entry,
    _kind_entry,
    _kmodcov_on,
)


def _long(sub, kind, hook):
    return (
        f"{hook}: {sub}.{hook} replaces {kind}.{hook} (code, not previewed); "
        f"the {hook} steps shown run only if it calls super().{hook}(); "
        "override plan() to describe it"
    )


def _short(sub, hook):
    return f"{hook}: {sub}.{hook} (code, not previewed); override plan() to describe it"


def _kmod(cls=KmodProduct, **kw):
    return cls(artifact=Path("/sut/acme.ko"), name="acme", **kw)


def test_a_kmod_subclass_that_replaces_install_keeps_the_kinds_lines_with_a_note():
    host = _AnyHost()
    kind_plan = plan_of(_kmod(), host)
    plan = plan_of(_kmod(class_products.AcmeDriver), host)
    assert plan.install == kind_plan.install
    assert plan.uninstall == kind_plan.uninstall
    assert plan.unchecked == [*kind_plan.unchecked, _long("AcmeDriver", "KmodProduct", "install")]


def test_a_subclass_that_overrides_plan_gets_no_note():
    host = _AnyHost()
    kind_plan = plan_of(_kmod(), host)
    plan = plan_of(_kmod(class_products.AcmeDriverPlanned), host)
    assert plan.install == [*kind_plan.install, "echo acme"]
    assert plan.unchecked == kind_plan.unchecked


@pytest.mark.parametrize("stem", _STEMS)
def test_no_note_for_a_built_in_class_or_an_empty_subclass(stem):
    host = _AnyHost()
    kind = _build_one(_kind_entry(stem), host)
    sub = _build_one(_class_entry(stem, "Empty"), host)
    assert plan_of(kind, host) == kind.plan(host)
    assert plan_of(sub, host) == kind.plan(host)


def test_a_shell_subclass_that_replaces_install_keeps_the_declared_string_with_a_note():
    class Fw(ShellProduct):
        async def install(self, host):
            return Result(status=Status.Success)

    host = _AnyHost()
    plan = plan_of(Fw(artifact=Path("/sut/fw.bin"), name="fw", install_cmd="make install"), host)
    assert plan.install == ["make install"]
    assert plan.unchecked == [_long("Fw", "ShellProduct", "install")]


def test_a_provider_shell_subclass_with_its_three_hooks_plans_staging_and_one_note_per_hook():
    host = _AnyHost()
    product = class_products.ProviderShell(artifact=Path("/sut/fw.bin"), name="fw")
    plan = plan_of(product, host)
    assert plan.stage == product.plan(host).stage
    assert plan.stage
    assert plan.unchecked == [
        _short("ProviderShell", "install"),
        _short("ProviderShell", "uninstall"),
    ]


def test_a_direct_product_subclass_plans_exactly_the_single_not_previewed_line():
    class Bare(Product):
        name = "bare"

        async def stage(self, host):
            return Result(status=Status.Success)

        async def install(self, host):
            return Result(status=Status.Success)

        async def uninstall(self, host):
            return Result(status=Status.Success)

        async def is_installed(self, host):
            return False

    plan = plan_of(Bare(), _AnyHost())
    assert plan == Bare().plan(_AnyHost())
    assert len(plan.unchecked) == 1
    assert "not previewed" in plan.unchecked[0]


def test_a_kmodcov_subclass_that_replaces_install_notes_it_in_the_consuming_products_plan():
    host = _AnyHost()
    _kmodcov_on(host, class_products.KmodcovInstallOverride)
    product = _build_one(_kind_entry("Kmod", coverage="module", params=""), host)
    note = _long("KmodcovInstallOverride", "KmodcovTool", "install")
    assert note in plan_of(product, host).unchecked


class KmodcovUninstallOverride(KmodcovTool):
    async def uninstall(self, host):
        return await super().uninstall(host)


def test_a_kmodcov_uninstall_override_note_stays_with_the_tool_not_the_consuming_product():
    host = _AnyHost()
    tool = _kmodcov_on(host, KmodcovUninstallOverride)
    product = _build_one(_kind_entry("Kmod", coverage="module", params=""), host)
    tool_notes = [n for n in plan_of(tool, host).unchecked if "KmodcovUninstallOverride" in n]
    assert tool_notes
    assert tool_notes[0].startswith("uninstall: KmodcovUninstallOverride.uninstall")
    assert not [n for n in plan_of(product, host).unchecked if "KmodcovUninstallOverride" in n]


def test_no_plan_is_requested_outside_plan_of():
    """Any ``x.plan(...)`` call in otto other than ``super().plan`` must go through ``plan_of``."""
    root = Path(otto.__file__).parent
    direct = []
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "plan_of":
                node.body = []
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "plan"
            ):
                target = node.func.value
                is_super = (
                    isinstance(target, ast.Call) and getattr(target.func, "id", "") == "super"
                )
                if not is_super:
                    direct.append(f"{path.relative_to(root)}:{node.lineno}")
    assert direct == []


class _CachedPlan(ShellProduct):
    """Replaces ``install`` and returns one cached plan object from ``plan``."""

    _cached = None

    async def install(self, host):
        return Result(status=Status.Success)

    def plan(self, host):
        if self._cached is None:
            self._cached = ShellProduct.plan(self, host)
        return self._cached


class _CachedPlanSub(_CachedPlan):
    async def uninstall(self, host):
        return Result(status=Status.Success)


def test_a_plan_returned_twice_gets_its_note_once_per_call_never_accumulated():
    host = _AnyHost()
    product = _CachedPlanSub(artifact=Path("/sut/fw.bin"), name="fw")
    first = plan_of(product, host)
    second = plan_of(product, host)
    assert first.unchecked == second.unchecked == [_short("_CachedPlanSub", "uninstall")]
    assert product.plan(host).unchecked == []
