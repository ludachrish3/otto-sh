"""The kmod product and the kmod/kmodcov dev tools plan what UnixHost.load/unload really do."""

from pathlib import Path

import pytest

from otto.declared import DeclaredEntry
from otto.host import kmod_kind, kmod_tool_kind  # noqa: F401 — imports register the kinds
from otto.host.dev_tool import DEV_TOOL_KIND_BUILDER
from otto.host.kmod_kind import KmodProduct
from otto.host.kmod_tool_kind import KmodTool
from otto.host.product import LOGIN_HOME_PLACEHOLDER, PRODUCT_KIND_BUILDER, SUDO_ASSUMED
from otto.kmodcov import INTERFACE

MODULES = "cat /proc/modules"


@pytest.fixture(autouse=True)
def _library_speaks_this_interface(monkeypatch):
    """Every .ko here is a stub; the kmodcov kind reads its MODULE_VERSION at build and install."""
    monkeypatch.setattr(
        "otto.kmodcov.library.modinfo_version", lambda _path: f"1.0+kmodcov{INTERFACE}"
    )


def _kmod(host, tmp_path, artifact="kcov.ko", **params):
    (tmp_path / artifact).write_bytes(b"\x7fELF")
    entry = DeclaredEntry(
        name="kcov",
        kind="kmod",
        seam="products",
        owner="r1",
        base_dir=tmp_path,
        match={},
        params={"artifact": artifact, **params},
    )
    return PRODUCT_KIND_BUILDER.build([entry], host)[0]


def _tool(host, tmp_path, kind="kmod", name="helper", artifact=None, **params):
    artifact = artifact or f"{name}.ko"
    (tmp_path / artifact).write_bytes(b"\x7fELF")
    entry = DeclaredEntry(
        name=name,
        kind=kind,
        seam="dev_tools",
        owner="r1",
        base_dir=tmp_path,
        match={},
        params={"artifact": artifact, **params},
    )
    return DEV_TOOL_KIND_BUILDER.build([entry], host)[0]


def _actions(lines):
    return [line for line in lines if line != MODULES]


@pytest.mark.asyncio
async def test_kmod_tool_plan_is_the_load_and_the_unload(plan_recorder, tmp_path):
    host = plan_recorder
    host.default_dest_dir = Path("/opt/mods")
    tool = _tool(host, tmp_path, params="debug=1")
    plan = tool.plan(host)
    assert (await tool.stage(host)).is_ok
    assert (await tool.install(host)).is_ok
    assert _actions(host.take()) == [*plan.stage, *plan.install]
    assert plan.stage == ["mkdir -p /opt/mods", f"PUT {tmp_path}/helper.ko -> /opt/mods"]
    assert plan.install == ["sudo insmod /opt/mods/helper.ko debug=1"]
    host.script(MODULES, "helper 16384 0 - Live 0x0\n")
    assert (await tool.uninstall(host)).is_ok
    assert _actions(host.take()) == plan.uninstall == ["sudo rmmod helper"]
    assert plan.unchecked == [
        (
            "whether helper is already resident on h1 (cat /proc/modules): install skips a "
            "resident module, uninstall runs rmmod only for one"
        ),
        "sudo is assumed because the login user is not root; a real run measures how h1 elevates",
    ]


@pytest.mark.asyncio
async def test_kmod_tool_install_skips_a_resident_module_and_the_plan_says_so(
    plan_recorder, tmp_path
):
    host = plan_recorder
    host.default_dest_dir = Path("/opt/mods")
    tool = _tool(host, tmp_path)
    host.script(MODULES, "helper 16384 0 - Live 0x0\n")
    assert (await tool.install(host)).is_ok
    assert _actions(host.take()) == []  # the real run did nothing
    assert tool.plan(host).install == ["sudo insmod /opt/mods/helper.ko"]  # the plan still shows it
    assert "install skips a resident module" in tool.plan(host).unchecked[0]


def test_kmod_tool_plan_names_the_login_home_gap_like_the_collision_check(plan_recorder, tmp_path):
    host = plan_recorder  # no default_dest_dir, no cached login home
    tool = _tool(host, tmp_path)
    plan = tool.plan(host)
    assert plan.stage == [
        f"mkdir -p {LOGIN_HOME_PLACEHOLDER}",
        f"PUT {tmp_path}/helper.ko -> {LOGIN_HOME_PLACEHOLDER}",
    ]
    assert plan.install == ["sudo insmod '<login home>/helper.ko'"]
    assert plan.unchecked[0] == (
        "the login home — dev tool 'helper' declares no stage_dir and h1 no default_dest_dir"
    )
    assert host.home_reads == 0


def test_kmod_product_plan_names_its_own_login_home_gap(plan_recorder, tmp_path):
    host = plan_recorder
    plan = _kmod(host, tmp_path).plan(host)
    assert plan.stage == [
        f"mkdir -p {LOGIN_HOME_PLACEHOLDER}",
        f"PUT {tmp_path}/kcov.ko -> {LOGIN_HOME_PLACEHOLDER}",
    ]
    assert plan.unchecked[0] == (
        "the login home — product 'kcov' declares no stage_dir and h1 no default_dest_dir"
    )
    assert host.home_reads == 0


def test_module_coverage_names_both_login_home_gaps(plan_recorder, tmp_path):
    host = plan_recorder
    host.dev_tools = [_tool(host, tmp_path, kind="kmodcov", name="otto_kmodcov")]
    plan = _kmod(host, tmp_path, coverage="module").plan(host)
    gaps = [line for line in plan.unchecked if line.startswith("the login home")]
    assert gaps == [
        "the login home — product 'kcov' declares no stage_dir and h1 no default_dest_dir",
        "the login home — dev tool 'otto_kmodcov' declares no stage_dir and h1 no default_dest_dir",
    ]
    assert host.home_reads == 0


def test_kmodcov_tool_plan_adds_the_interface_check(plan_recorder, tmp_path):
    host = plan_recorder
    host.default_dest_dir = Path("/opt/mods")
    tool = _tool(host, tmp_path, kind="kmodcov", name="otto_kmodcov")
    plan = tool.plan(host)
    assert plan.install == ["sudo insmod /opt/mods/otto_kmodcov.ko"]
    assert plan.unchecked[-1] == (
        f"the interface check of {tmp_path}/otto_kmodcov.ko (modinfo MODULE_VERSION): a .ko "
        "this otto cannot drive is refused before anything is sent"
    )


@pytest.mark.asyncio
async def test_kmod_product_without_coverage_plans_the_load(plan_recorder, tmp_path):
    host = plan_recorder
    host.default_dest_dir = Path("/opt/mods")
    product = _kmod(host, tmp_path, params="debug=1")
    plan = product.plan(host)
    assert (await product.stage(host)).is_ok
    assert _actions(host.take()) == plan.stage
    assert (await product.install(host)).is_ok
    assert _actions(host.take()) == plan.install == ["sudo insmod /opt/mods/kcov.ko debug=1"]
    assert plan.stage == ["mkdir -p /opt/mods", f"PUT {tmp_path}/kcov.ko -> /opt/mods"]
    host.script(MODULES, "kcov 16384 0 - Live 0x0\n")
    assert (await product.uninstall(host)).is_ok
    assert _actions(host.take()) == plan.uninstall == ["sudo rmmod kcov"]
    assert plan.unchecked == [
        "whether kcov is resident on h1 (cat /proc/modules): uninstall runs rmmod only then",
        "sudo is assumed because the login user is not root; a real run measures how h1 elevates",
    ]


@pytest.mark.asyncio
async def test_kmod_product_with_module_coverage_plans_the_library_first(plan_recorder, tmp_path):
    host = plan_recorder
    host.default_dest_dir = Path("/opt/mods")
    library = _tool(host, tmp_path, kind="kmodcov", name="otto_kmodcov")
    host.dev_tools = [library]
    product = _kmod(host, tmp_path, coverage="module", cov_dir="/tmp/kcov")
    plan = product.plan(host)
    assert (await product.stage(host)).is_ok
    assert (await product.install(host)).is_ok
    # The library is staged and loaded INSIDE the product's install, before its own insmod.
    assert (
        _actions(host.take())
        == [*plan.stage, *plan.install]
        == [
            "mkdir -p /opt/mods",
            f"PUT {tmp_path}/kcov.ko -> /opt/mods",
            "mkdir -p /opt/mods",
            f"PUT {tmp_path}/otto_kmodcov.ko -> /opt/mods",
            "sudo insmod /opt/mods/otto_kmodcov.ko",
            "sudo insmod /opt/mods/kcov.ko cov_dir=/tmp/kcov",
        ]
    )
    assert plan.install == [
        "mkdir -p /opt/mods",
        f"PUT {tmp_path}/otto_kmodcov.ko -> /opt/mods",
        "sudo insmod /opt/mods/otto_kmodcov.ko",
        "sudo insmod /opt/mods/kcov.ko cov_dir=/tmp/kcov",
    ]
    assert plan.unchecked == [
        (
            "whether otto_kmodcov is already resident on h1 (cat /proc/modules): the library is "
            "loaded only when it is not"
        ),
        (
            f"the interface check of {tmp_path}/otto_kmodcov.ko (modinfo MODULE_VERSION): a .ko "
            "this otto cannot drive is refused before anything is sent"
        ),
        "whether kcov is resident on h1 (cat /proc/modules): uninstall runs rmmod only then",
        "sudo is assumed because the login user is not root; a real run measures how h1 elevates",
    ]


@pytest.mark.asyncio
async def test_a_resident_library_is_skipped_by_the_real_run_and_named_by_the_plan(
    plan_recorder, tmp_path
):
    host = plan_recorder
    host.default_dest_dir = Path("/opt/mods")
    host.dev_tools = [_tool(host, tmp_path, kind="kmodcov", name="otto_kmodcov")]
    product = _kmod(host, tmp_path, coverage="module")
    host.script(MODULES, "otto_kmodcov 16384 0 - Live 0x0\n")
    assert (await product.install(host)).is_ok
    recorded = _actions(host.take())
    assert recorded == product.plan(host).install[-1:]  # only the consumer's own load ran
    assert "the library is loaded only when it is not" in product.plan(host).unchecked[0]


def test_module_coverage_without_a_kmodcov_tool_is_a_refusal_not_a_guess(plan_recorder, tmp_path):
    host = plan_recorder
    host.default_dest_dir = Path("/opt/mods")
    product = _kmod(host, tmp_path, coverage="module")
    plan = product.plan(host)
    assert plan.install == []
    # The refusal is the install's: a module someone loaded by hand is still
    # unloaded by uninstall, so the plan still shows that unload.
    assert plan.uninstall == ["sudo rmmod kcov"]
    assert plan.unchecked == [
        (
            'coverage = "module" needs otto_kmodcov on host h1, and no [[dev_tools]] entry of '
            "kind 'kmodcov' matches that host: the install is refused"
        ),
        "whether kcov is resident on h1 (cat /proc/modules): uninstall runs rmmod only then",
        SUDO_ASSUMED.format(host="h1"),
    ]


@pytest.mark.asyncio
async def test_a_quoted_name_dir_and_params_are_quoted_alike_by_the_hook_and_the_plan(
    plan_recorder, tmp_path
):
    host = plan_recorder
    host.default_dest_dir = Path("/opt/my mods")
    tool = _tool(
        host, tmp_path, name="helper", artifact="k cov.ko", module_name="k_cov", params="debug=1"
    )
    plan = tool.plan(host)
    assert (await tool.stage(host)).is_ok
    assert (await tool.install(host)).is_ok
    recorded = _actions(host.take())
    assert recorded == [*plan.stage, *plan.install]
    assert recorded == [
        "mkdir -p '/opt/my mods'",
        f"PUT {tmp_path}/k cov.ko -> /opt/my mods",
        "sudo insmod '/opt/my mods/k cov.ko' debug=1",
    ]

    library = _tool(host, tmp_path, kind="kmodcov", name="otto_kmodcov")
    host.dev_tools = [library]
    product = _kmod(
        host, tmp_path, artifact="k cov.ko", coverage="module", cov_dir="/tmp/my cov", params="a=1"
    )
    plan = product.plan(host)
    assert (await product.stage(host)).is_ok
    assert (await product.install(host)).is_ok
    recorded = _actions(host.take())
    assert recorded == [*plan.stage, *plan.install]
    assert recorded[-1] == "sudo insmod '/opt/my mods/k cov.ko' a=1 'cov_dir=/tmp/my cov'"


@pytest.mark.asyncio
async def test_a_dashed_module_name_is_normalised_alike_by_unload_and_the_plan(
    plan_recorder, tmp_path
):
    host = plan_recorder
    host.default_dest_dir = Path("/opt/mods")
    declared = _tool(host, tmp_path, name="declared", artifact="my-mod.ko", module_name="my-mod")
    derived = _tool(host, tmp_path, name="derived", artifact="other-mod.ko")
    product = _kmod(host, tmp_path, artifact="prod-mod.ko")
    for subject, resident in [
        (declared, "my_mod"),
        (derived, "other_mod"),
        (product, "prod_mod"),
    ]:
        plan = subject.plan(host)
        assert (await subject.install(host)).is_ok
        host.take()
        host.script(MODULES, f"{resident} 16384 0 - Live 0x0\n")
        assert (await subject.uninstall(host)).is_ok
        assert _actions(host.take()) == plan.uninstall == [f"sudo rmmod {resident}"]


@pytest.mark.asyncio
async def test_a_dashed_declared_name_installs_alike_by_the_hook_and_the_plan(
    plan_recorder, tmp_path
):
    host = plan_recorder
    host.default_dest_dir = Path("/opt/mods")
    tool = _tool(host, tmp_path, name="declared", artifact="my-mod.ko", module_name="my-mod")
    plan = tool.plan(host)
    assert (await tool.stage(host)).is_ok
    assert (await tool.install(host)).is_ok
    assert _actions(host.take()) == [*plan.stage, *plan.install]


@pytest.mark.asyncio
async def test_a_root_stage_dir_joins_without_a_doubled_slash(plan_recorder, tmp_path):
    host = plan_recorder
    tool = _tool(host, tmp_path, stage_dir="/")
    plan = tool.plan(host)
    assert (await tool.stage(host)).is_ok
    assert (await tool.install(host)).is_ok
    recorded = _actions(host.take())
    assert recorded == [*plan.stage, *plan.install]
    assert recorded[2:] == ["sudo insmod /helper.ko"]


@pytest.mark.asyncio
async def test_a_wrong_interface_is_refused_before_anything_is_sent_and_the_plan_says_so(
    plan_recorder, tmp_path, monkeypatch
):
    host = plan_recorder
    host.default_dest_dir = Path("/opt/mods")
    library = _tool(host, tmp_path, kind="kmodcov", name="otto_kmodcov")
    host.dev_tools = [library]
    product = _kmod(host, tmp_path, coverage="module")
    monkeypatch.setattr("otto.kmodcov.library.modinfo_version", lambda _path: "1.0+kmodcov0")

    assert not (await library.install(host)).is_ok
    assert _actions(host.take()) == []
    assert not (await product.install(host)).is_ok
    assert _actions(host.take()) == []  # nothing but the /proc/modules read reached the host
    check = f"the interface check of {tmp_path}/otto_kmodcov.ko (modinfo MODULE_VERSION)"
    assert any(line.startswith(check) for line in library.plan(host).unchecked)
    assert any(line.startswith(check) for line in product.plan(host).unchecked)


@pytest.mark.asyncio
async def test_a_root_login_plans_the_bare_insmod_and_rmmod_the_tool_really_runs(
    root_plan_recorder, tmp_path
):
    host = root_plan_recorder
    host.default_dest_dir = Path("/opt/mods")
    tool = _tool(host, tmp_path, params="debug=1")
    plan = tool.plan(host)
    assert (await tool.stage(host)).is_ok
    assert (await tool.install(host)).is_ok
    assert (
        _actions(host.take())
        == [*plan.stage, *plan.install]
        == [
            "mkdir -p /opt/mods",
            f"PUT {tmp_path}/helper.ko -> /opt/mods",
            "insmod /opt/mods/helper.ko debug=1",
        ]
    )
    host.script(MODULES, "helper 16384 0 - Live 0x0\n")
    assert (await tool.uninstall(host)).is_ok
    assert _actions(host.take()) == plan.uninstall == ["rmmod helper"]
    assert not any("sudo" in line for line in plan.unchecked)


@pytest.mark.asyncio
async def test_a_root_login_plans_the_bare_insmod_and_rmmod_the_kmodcov_tool_really_runs(
    root_plan_recorder, tmp_path
):
    host = root_plan_recorder
    host.default_dest_dir = Path("/opt/mods")
    tool = _tool(host, tmp_path, kind="kmodcov", name="otto_kmodcov")
    plan = tool.plan(host)
    assert (await tool.stage(host)).is_ok
    assert (await tool.install(host)).is_ok
    assert (
        _actions(host.take())
        == [*plan.stage, *plan.install]
        == [
            "mkdir -p /opt/mods",
            f"PUT {tmp_path}/otto_kmodcov.ko -> /opt/mods",
            "insmod /opt/mods/otto_kmodcov.ko",
        ]
    )
    host.script(MODULES, "otto_kmodcov 16384 0 - Live 0x0\n")
    assert (await tool.uninstall(host)).is_ok
    assert _actions(host.take()) == plan.uninstall == ["rmmod otto_kmodcov"]
    assert not any("sudo" in line for line in plan.unchecked)


@pytest.mark.asyncio
@pytest.mark.parametrize("coverage", ["none", "module"])
async def test_a_root_login_plans_the_bare_insmod_and_rmmod_the_kmod_product_really_runs(
    root_plan_recorder, tmp_path, coverage
):
    host = root_plan_recorder
    host.default_dest_dir = Path("/opt/mods")
    expected = [
        "mkdir -p /opt/mods",
        f"PUT {tmp_path}/kcov.ko -> /opt/mods",
        "insmod /opt/mods/kcov.ko",
    ]
    extra = {}
    if coverage == "module":
        host.dev_tools = [_tool(host, tmp_path, kind="kmodcov", name="otto_kmodcov")]
        extra = {"coverage": "module", "cov_dir": "/tmp/kcov"}
        expected = [
            "mkdir -p /opt/mods",
            f"PUT {tmp_path}/kcov.ko -> /opt/mods",
            "mkdir -p /opt/mods",
            f"PUT {tmp_path}/otto_kmodcov.ko -> /opt/mods",
            "insmod /opt/mods/otto_kmodcov.ko",
            "insmod /opt/mods/kcov.ko cov_dir=/tmp/kcov",
        ]
    product = _kmod(host, tmp_path, **extra)
    plan = product.plan(host)
    assert (await product.stage(host)).is_ok
    assert (await product.install(host)).is_ok
    assert _actions(host.take()) == [*plan.stage, *plan.install] == expected
    host.script(MODULES, "kcov 16384 0 - Live 0x0\n")
    assert (await product.uninstall(host)).is_ok
    assert _actions(host.take()) == plan.uninstall == ["rmmod kcov"]
    assert not any("sudo" in line for line in plan.unchecked)


def test_a_host_that_names_no_login_is_planned_as_not_root(tmp_path):
    """A base-typed double with no session manager has no configured login to read."""

    class _Bare:
        id = "h1"
        default_dest_dir = Path("/opt/mods")

    plan = KmodTool(name="helper", artifact=tmp_path / "helper.ko").plan(_Bare())
    assert plan.uninstall == ["sudo rmmod helper"]


def test_a_host_with_no_login_home_refuses_the_load_instead_of_planning_one(tmp_path):
    class _NoHome:
        id = "board1"

    host = _NoHome()
    refusal = [
        (
            "product 'kcov' declares no stage_dir and board1 no default_dest_dir, and board1 "
            "has no login home to fall back on: the install is refused"
        )
    ]
    # The refusal is the install's: the unload needs no stage dir, so a refused
    # install still plans the uninstall it really runs.
    for plan in (
        KmodProduct(name="kcov", artifact=tmp_path / "kcov.ko").plan(host),
        KmodProduct(name="kcov", artifact=tmp_path / "kcov.ko", coverage="module").plan(host),
    ):
        assert plan.stage == plan.install == []
        assert plan.uninstall == ["sudo rmmod kcov"]
        assert plan.unchecked == [
            *refusal,
            (
                "whether kcov is resident on board1 (cat /proc/modules): "
                "uninstall runs rmmod only then"
            ),
            SUDO_ASSUMED.format(host="board1"),
        ]
    tool = KmodTool(name="helper", artifact=tmp_path / "helper.ko").plan(host)
    assert tool.install == []
    assert tool.uninstall == ["sudo rmmod helper"]
    assert tool.unchecked == [
        refusal[0].replace("product 'kcov'", "dev tool 'helper'"),
        (
            "whether helper is already resident on board1 (cat /proc/modules): "
            "install skips a resident module, uninstall runs rmmod only for one"
        ),
        SUDO_ASSUMED.format(host="board1"),
    ]


@pytest.mark.asyncio
async def test_a_refused_library_stops_the_install_and_the_plan_shows_no_consumer_load(
    plan_recorder, tmp_path
):
    host = plan_recorder
    host.login_home = None  # no login home to fall back on: the library has no stage dir
    host.dev_tools = [_tool(host, tmp_path, kind="kmodcov", name="otto_kmodcov")]
    product = _kmod(host, tmp_path, coverage="module", cov_dir="/tmp/kcov", stage_dir="/opt/kp")
    plan = product.plan(host)
    assert plan.install_refused
    with pytest.raises(ValueError, match="no login home"):
        await product.install(host)
    assert _actions(host.take()) == plan.install
    assert not any("insmod" in line for line in plan.install)


def _stage_install(subject, host):
    """Run the subject's real stage then install; return what reached the host and the plan."""

    async def go():
        plan = subject.plan(host)
        assert (await subject.stage(host)).is_ok
        assert (await subject.install(host)).is_ok
        return plan, _actions(host.take())

    return go()


@pytest.mark.asyncio
async def test_kmod_plan_stages_then_insmods_the_final_path_and_removes_nothing(
    plan_recorder, tmp_path
):
    host = plan_recorder
    host.default_dest_dir = Path("/opt/mods")
    product = _kmod(host, tmp_path, install_dir="/lib/modules/x", params="debug=1")
    plan, recorded = await _stage_install(product, host)
    assert recorded == [*plan.stage, *plan.install]
    assert plan.stage == [
        "mkdir -p /opt/mods",
        f"PUT {tmp_path}/kcov.ko -> /opt/mods",
        "sudo mkdir -p /lib/modules/x",
        "sudo mv -f /opt/mods/kcov.ko /lib/modules/x/",
    ]
    assert plan.install == ["sudo insmod /lib/modules/x/kcov.ko debug=1"]
    assert not any("rm" in line.split() for line in recorded)


@pytest.mark.asyncio
async def test_a_kmod_tool_with_install_dir_stages_moves_and_keeps_the_ko(plan_recorder, tmp_path):
    host = plan_recorder
    host.default_dest_dir = Path("/opt/mods")
    tool = _tool(host, tmp_path, kind="kmodcov", name="otto_kmodcov", install_dir="/lib/modules/x")
    plan, recorded = await _stage_install(tool, host)
    assert recorded == [*plan.stage, *plan.install]
    assert plan.install == ["sudo insmod /lib/modules/x/otto_kmodcov.ko"]
    assert "sudo mv -f /opt/mods/otto_kmodcov.ko /lib/modules/x/" in plan.stage


def test_library_plan_shows_the_library_staged_and_loaded_inside_the_products_install(
    plan_recorder, tmp_path
):
    host = plan_recorder
    host.default_dest_dir = Path("/opt/mods")
    host.dev_tools = [
        _tool(host, tmp_path, kind="kmodcov", name="otto_kmodcov", install_dir="/lib/lib")
    ]
    plan = _kmod(
        host, tmp_path, coverage="module", cov_dir="/tmp/kcov", install_dir="/lib/modules/x"
    ).plan(host)
    assert plan.stage == [
        "mkdir -p /opt/mods",
        f"PUT {tmp_path}/kcov.ko -> /opt/mods",
        "sudo mkdir -p /lib/modules/x",
        "sudo mv -f /opt/mods/kcov.ko /lib/modules/x/",
    ]
    assert plan.install == [
        "mkdir -p /opt/mods",
        f"PUT {tmp_path}/otto_kmodcov.ko -> /opt/mods",
        "sudo mkdir -p /lib/lib",
        "sudo mv -f /opt/mods/otto_kmodcov.ko /lib/lib/",
        "sudo insmod /lib/lib/otto_kmodcov.ko",
        "sudo insmod /lib/modules/x/kcov.ko cov_dir=/tmp/kcov",
    ]


@pytest.mark.asyncio
async def test_kmod_entries_with_install_dir_pass_admission_and_build_with_the_field(
    plan_recorder, tmp_path
):
    host = plan_recorder
    product = _kmod(host, tmp_path, install_dir="/lib/modules/x")
    assert product.install_dir == Path("/lib/modules/x")
    for kind in ("kmod", "kmodcov"):
        tool = _tool(host, tmp_path, kind=kind, name=f"t-{kind}", install_dir="/lib/modules/x")
        assert tool.install_dir == Path("/lib/modules/x")


@pytest.mark.asyncio
async def test_a_product_whose_install_is_refused_still_previews_the_staging_its_stage_makes(
    plan_recorder, tmp_path
):
    host = plan_recorder
    host.default_dest_dir = Path("/opt/mods")
    # No kmodcov tool at all: the install is refused, stage() still runs.
    product = _kmod(host, tmp_path, coverage="module", install_dir="/lib/modules/x")
    plan = product.plan(host)
    assert plan.install_refused
    assert plan.install == []
    assert plan.stage == [
        "mkdir -p /opt/mods",
        f"PUT {tmp_path}/kcov.ko -> /opt/mods",
        "sudo mkdir -p /lib/modules/x",
        "sudo mv -f /opt/mods/kcov.ko /lib/modules/x/",
    ]
    assert (await product.stage(host)).is_ok
    assert _actions(host.take()) == plan.stage


@pytest.mark.asyncio
async def test_a_product_with_a_refused_library_still_previews_its_staging(plan_recorder, tmp_path):
    host = plan_recorder
    host.login_home = None  # the library has no stage dir to fall back on
    host.dev_tools = [_tool(host, tmp_path, kind="kmodcov", name="otto_kmodcov")]
    product = _kmod(host, tmp_path, coverage="module", cov_dir="/tmp/kcov", stage_dir="/opt/kp")
    plan = product.plan(host)
    assert plan.install_refused
    assert plan.stage == ["mkdir -p /opt/kp", f"PUT {tmp_path}/kcov.ko -> /opt/kp"]
    assert (await product.stage(host)).is_ok
    assert _actions(host.take()) == plan.stage


class _OwnStageKmod(KmodProduct):
    """A kmod subclass whose ``stage`` is code of its own: the kind's staging lines go."""

    async def stage(self, host):  # pragma: no cover — only its presence is read
        raise AssertionError("a plan never runs a hook")


class _OwnStageKmodTool(KmodTool):
    async def stage(self, host):  # pragma: no cover — only its presence is read
        raise AssertionError("a plan never runs a hook")


@pytest.mark.parametrize("cls", [_OwnStageKmod, _OwnStageKmodTool])
def test_a_kmod_subclass_that_replaces_stage_previews_no_staging(plan_recorder, tmp_path, cls):
    """The rule the shell plan follows: a replaced ``stage`` is not previewed, so no PUT."""
    from otto.host.product import plan_of

    host = plan_recorder
    host.default_dest_dir = Path("/opt/mods")
    item = cls(name="kcov", artifact=tmp_path / "kcov.ko", install_dir=Path("/lib/extra"))
    plan = plan_of(item, host)
    assert plan.stage == []
    # The insmod still names the final path the kind's install reads.
    assert plan.install[-1] == "sudo insmod /lib/extra/kcov.ko"
    assert any(line.startswith("stage: ") for line in plan.unchecked)
    # The kind itself still previews its staging and the move.
    base = cls.__mro__[1](
        name="kcov", artifact=tmp_path / "kcov.ko", install_dir=Path("/lib/extra")
    )
    assert any(line.startswith("PUT ") for line in base.plan(host).stage)
