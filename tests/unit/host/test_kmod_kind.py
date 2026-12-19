"""The built-in ``kmod`` kind: params, the three verbs, the two hooks per method."""

import logging
import shlex
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from otto.declared import DeclaredEntry
from otto.host import kmod_kind  # noqa: F401 — import registers the kind
from otto.host import product as product_mod
from otto.host.kmod_kind import KMODCOV_SYSFS_ROOT, KmodProduct
from otto.registry import resolved
from otto.result import CommandResult, NotRunResult, Result, Results
from otto.utils import Status
from tests.unit.host._gcda_frame import check_line, delete_line, framed


def _entry(**params):
    params.setdefault("artifact", "build/demo/otto_kmod_demo.ko")
    return DeclaredEntry(
        name=params.pop("name", "demo"),
        kind="kmod",
        seam="products",
        owner="r",
        base_dir=Path("/project"),
        match={},
        params=params,
    )


class _KmodHost(SimpleNamespace):
    """A Unix-host double: load/unload/lsmod verbs plus run()/exec() recorders."""

    def root_work_needs_sudo(self) -> bool:
        """Stands for a non-root session: root work runs elevated (``live_root_work``)."""
        return True

    def __init__(self, *, loaded=(), run_status=Status.Success, run_value="", **attrs):
        super().__init__(**attrs)
        self.id = attrs.get("id", "test1")
        attrs.setdefault("default_dest_dir", Path())
        self.default_dest_dir = attrs["default_dest_dir"]

        async def _login_home():
            return Path(attrs.get("home", "/home/tester"))

        self.login_home = _login_home
        self.load = AsyncMock(return_value=Result(status=Status.Success))
        self.unload = AsyncMock(return_value=Result(status=Status.Success))
        self.insmod = AsyncMock(return_value=Result(status=Status.Success))
        self.put = AsyncMock(return_value=Result(status=Status.Success))
        self.mkdir = AsyncMock(return_value=Result(status=Status.Success))
        self.lsmod = AsyncMock(return_value=Result(status=Status.Success, value=list(loaded)))
        self.run_calls: list[tuple[str, dict]] = []
        self.exec_calls: list[tuple[str, dict]] = []
        self.dev_tools: list = []
        self.products: list = []
        self._run_status = run_status
        self._run_value = run_value

    async def run(self, cmd, **kw):
        self.run_calls.append((cmd, kw))
        retcode = 0 if self._run_status is Status.Success else 1
        value = framed(cmd, self._run_value)
        result = CommandResult(command=cmd, output=value, status=self._run_status, retcode=retcode)
        return Results.collect(items=[result])

    async def exec(self, cmd, **kw):
        self.exec_calls.append((cmd, kw))
        return CommandResult(
            status=self._run_status, output=framed(cmd, ""), command=cmd, retcode=0
        )


def _build(host=None, **params) -> KmodProduct:
    return resolved(product_mod.PRODUCT_KINDS.get("kmod").factory)(
        _entry(**params), host or _KmodHost()
    )


def _attach_kmodcov(host, tmp_path: Path, *, version=None):
    """A kmodcov dev tool on *host* whose .ko carries this otto's interface (or *version*)."""
    from otto import kmodcov as kmodcov_mod
    from otto.host.dev_tool import DEV_TOOL_KINDS

    ko = tmp_path / "otto_kmodcov.ko"
    v = version or f"1.6.0+kmodcov{kmodcov_mod.INTERFACE}"
    ko.write_bytes(b"\x7fELF\x00" + f"version={v}".encode() + b"\x00vermagic=6.8 SMP\x00")
    entry = DeclaredEntry(
        name="kmodcov-6.8",
        kind="kmodcov",
        seam="dev_tools",
        owner="r",
        base_dir=Path("/project"),
        match={},
        params={"artifact": str(ko)},
    )
    tool = resolved(DEV_TOOL_KINDS.get("kmodcov").factory)(entry, host)
    host.dev_tools.append(tool)
    return tool


def _expected_kernel_prepare_cmd(gcov_path: str, cov_dir: str) -> str:
    """Independently reconstruct the exact ``sh -c`` command ``_prepare_kernel`` emits.

    Built from :func:`shlex.quote` directly rather than by calling
    ``kmod_kind`` — an exact-equality pin on the production algorithm, not a
    restatement of it.
    """
    root = "/sys/kernel/debug/gcov"
    rel = gcov_path[len(root) + 1 :]
    root_q = shlex.quote(root)
    rel_q = shlex.quote(rel)
    dest_q = shlex.quote(cov_dir)
    script = (
        f'cd {root_q} && test -d {rel_q} && find {rel_q} -name "*.gcda" -type f | '
        f'while read -r f; do mkdir -p {dest_q}/"$(dirname "$f")" && '
        f'cat "$f" > {dest_q}/"$f" || exit 1; done'
    )
    return f"sh -c {shlex.quote(script)}"


def _expected_module_write_cmd(module_name: str, action: str) -> str:
    """Independently reconstruct the exact ``sh -c`` command for a module dump/reset write."""
    script = f"echo 1 > {KMODCOV_SYSFS_ROOT}/{module_name}/kmodcov/{action}"
    return f"sh -c {shlex.quote(script)}"


def _expected_kernel_reset_cmds(gcov_path: str, cov_dir: str) -> list[str]:
    """Independently reconstruct the three commands the kernel ``reset_coverage`` branch emits.

    The zeroing script, then the shared elevated delete and its check.
    """
    path_q = shlex.quote(gcov_path)
    action = (
        f'find {path_q} -name "*.gcda" -type f | while read -r f; do echo 1 > "$f" || exit 1; done'
    )
    reset_cmd = f"sh -c {shlex.quote(_three_state_script(gcov_path, action))}"
    return [reset_cmd, _expected_sudo_delete_cmd(cov_dir), _expected_sudo_check_cmd(cov_dir)]


def _three_state_script(gcov_path: str, action: str) -> str:
    """The kernel reset's wrapper: write the tree, or report nothing to clear, or fail."""
    return (
        f"if test -d {shlex.quote(gcov_path)}; then {action}; "
        "elif test -d /sys/kernel/debug/gcov; then echo otto-kmod-nothing-to-clear; "
        "else exit 1; fi"
    )


def _expected_delete_line(cov_dir: str) -> str:
    """Independently reconstruct the guarded delete line: a missing cov_dir is a no-op."""
    return delete_line(cov_dir)


def _expected_check_line(cov_dir: str) -> str:
    """Independently reconstruct the reset's files-only check: its marker, the guard, then find."""
    return check_line(cov_dir)


def _expected_sudo_delete_cmd(cov_dir: str) -> str:
    """The guarded delete line, wrapped whole in ``sh -c`` so sudo elevates all of it."""
    return f"sh -c {shlex.quote(_expected_delete_line(cov_dir))}"


def _expected_sudo_check_cmd(cov_dir: str) -> str:
    """The check line, elevated exactly as the delete it verifies."""
    return f"sh -c {shlex.quote(_expected_check_line(cov_dir))}"


# ── builder ──────────────────────────────────────────────────────────────────


def test_kmod_is_registered_in_both_seams_with_its_own_factory_each():
    from otto.host import kmod_tool_kind  # noqa: F401 — registers the dev-tool side
    from otto.host.dev_tool import DEV_TOOL_KINDS

    assert "kmod" in product_mod.PRODUCT_KINDS
    assert "kmod" in DEV_TOOL_KINDS
    assert resolved(product_mod.PRODUCT_KINDS.get("kmod").factory) is not resolved(
        DEV_TOOL_KINDS.get("kmod").factory
    )


def test_kmod_defaults_module_name_to_the_stem_with_underscores():
    p = _build(artifact="build/my-driver.ko")
    assert p.artifact == Path("/project/build/my-driver.ko")
    assert p.module_name == "my_driver"
    assert p.coverage == "none"
    assert p.params == ""


def test_kmod_reads_module_name_params_coverage_and_gcov_path():
    p = _build(
        module_name="demo_x",
        params="debug=1 {name}",
        coverage="kernel",
        gcov_path="/sys/kernel/debug/gcov/home/build/demo",
        cov_dir="/var/cov/demo",
    )
    assert (p.module_name, p.params, p.coverage) == ("demo_x", "debug=1 demo", "kernel")
    assert p.gcov_path == "/sys/kernel/debug/gcov/home/build/demo"
    assert p.cov_dir == "/var/cov/demo"


@pytest.mark.parametrize(
    ("params", "fragment"),
    [
        ({"artifact": "build/demo.bin"}, "'artifact' must be a .ko"),
        ({"coverage": "debugfs"}, "'coverage' must be one of none, module, kernel"),
        ({"coverage": "kernel"}, "'gcov_path' is required with coverage 'kernel'"),
        (
            {"coverage": "kernel", "gcov_path": "/tmp/x"},
            "'gcov_path' must be under /sys/kernel/debug/gcov/",
        ),
        ({"coverage": "module", "params": "cov_dir=/x"}, "'params' must not set cov_dir"),
        (
            {"bogus": 1},
            (
                "kind 'kmod' got unknown param(s): ['bogus']; valid: artifact, "
                "stage_dir, install_dir, "
                "module_name, params, coverage, gcov_path, cov_dir, instrumented, "
                "debug_log_globs"
            ),
        ),
        ({"params": "{typo}"}, "unknown placeholder"),
    ],
)
def test_kmod_rejects_bad_params_naming_the_entry(params, fragment):
    with pytest.raises(ValueError, match=r"\[\[products\]\] 'demo'") as ei:
        _build(**params)
    assert fragment in str(ei.value)


OLD_PARAM = "g" + "cov_dir"  # the module parameter's name before it became cov_dir


def test_the_cov_dir_refusal_names_the_new_parameter_only():
    with pytest.raises(ValueError, match=r"'params' must not set cov_dir") as ei:
        _build(coverage="module", params="cov_dir=/x")
    assert OLD_PARAM not in str(ei.value)


def test_kmod_refuses_a_host_without_the_module_verbs():
    host = SimpleNamespace(id="board1", products=[])
    match = r"'demo': kind 'kmod' matched host board1, which has no load/unload/lsmod/insmod"
    with pytest.raises(ValueError, match=match):
        resolved(product_mod.PRODUCT_KINDS.get("kmod").factory)(_entry(), host)


def test_a_host_without_insmod_cannot_carry_a_kmod_product_or_tool():
    from otto.host.kmod_tool_kind import MODULE_VERBS, _require_module_verbs

    verbs = {v: (lambda: None) for v in MODULE_VERBS if v != "insmod"}
    host = SimpleNamespace(id="board1", products=[], **verbs)
    with pytest.raises(ValueError, match=r"board1.*no load/unload/lsmod/insmod"):
        resolved(product_mod.PRODUCT_KINDS.get("kmod").factory)(_entry(), host)
    with pytest.raises(ValueError, match=r"board1.*no load/unload/lsmod/insmod"):
        _require_module_verbs(_entry(), host)


# ── verbs ────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_kmod_stage_puts_the_ko_in_stage_dir():
    host = _KmodHost()
    p = _build(host, stage_dir="/opt/mods")
    assert (await p.stage(host)).is_ok
    host.put.assert_awaited_once_with(
        Path("/project/build/demo/otto_kmod_demo.ko"), Path("/opt/mods")
    )
    host.insmod.assert_not_awaited()
    host.load.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("extra", "final"),
    [
        ({}, "/home/tester/otto_kmod_demo.ko"),
        ({"stage_dir": "/opt/mods"}, "/opt/mods/otto_kmod_demo.ko"),
        ({"install_dir": "/lib/modules/x"}, "/lib/modules/x/otto_kmod_demo.ko"),
    ],
)
async def test_kmod_install_insmods_the_final_path_and_removes_nothing(extra, final):
    host = _KmodHost()
    p = _build(host, params="debug=1", **extra)
    assert (await p.install(host)).is_ok
    host.insmod.assert_awaited_once_with(Path(final), params="debug=1", name="otto_kmod_demo")
    host.load.assert_not_awaited()
    assert not any("rm" in cmd.split() for cmd, _ in host.run_calls)
    host.put.assert_not_awaited()  # install no longer stages: stage did


@pytest.mark.asyncio
async def test_kmod_module_method_appends_cov_dir_to_the_params(tmp_path):
    host = _KmodHost(loaded=["otto_kmodcov"])
    _attach_kmodcov(host, tmp_path)
    p = _build(host, coverage="module", cov_dir="/var/cov/demo", params="debug=1")
    await p.install(host)
    assert host.insmod.await_args.kwargs["params"] == "debug=1 cov_dir=/var/cov/demo"
    p2 = _build(host, coverage="module")  # default cov_dir
    await p2.install(host)
    assert host.insmod.await_args.kwargs["params"] == "cov_dir=/tmp/demo"


@pytest.mark.asyncio
async def test_kmod_module_method_quotes_a_cov_dir_containing_whitespace(tmp_path):
    # UnixHost.load appends `params` to the insmod line UNQUOTED, so the
    # cov_dir=<cov_dir> token must be shlex.quote()d as ONE token when
    # cov_dir itself contains whitespace.
    host = _KmodHost(loaded=["otto_kmodcov"])
    _attach_kmodcov(host, tmp_path)
    p = _build(host, coverage="module", cov_dir="/var/cov/my demo", params="debug=1")
    await p.install(host)
    assert host.insmod.await_args.kwargs["params"] == "debug=1 'cov_dir=/var/cov/my demo'"


@pytest.mark.asyncio
async def test_kmod_is_installed_reads_lsmod_and_uninstall_unloads():
    host = _KmodHost(loaded=["ext4", "otto_kmod_demo"])
    p = _build(host)
    assert await p.is_installed(host) is True
    assert await _build(host, module_name="other").is_installed(host) is False
    host.lsmod.return_value = Result(status=Status.Error, value=[], msg="boom")
    assert await p.is_installed(host) is False
    assert (await p.uninstall(host)).is_ok
    host.unload.assert_awaited_once_with("otto_kmod_demo")


@pytest.mark.asyncio
async def test_kmod_module_install_loads_the_library_first_when_absent(tmp_path):
    host = _KmodHost(loaded=["ext4"])
    tool = _attach_kmodcov(host, tmp_path)
    p = _build(host, coverage="module", cov_dir="/var/cov/demo")
    assert (await p.install(host)).is_ok
    calls = host.insmod.await_args_list
    assert calls[0].args == (Path("/home/tester") / tool.artifact.name,)
    assert calls[0].kwargs["name"] == "otto_kmodcov"
    assert calls[1].args == (Path("/home/tester/otto_kmod_demo.ko"),)
    assert calls[1].kwargs["name"] == "otto_kmod_demo"
    assert calls[1].kwargs["params"] == "cov_dir=/var/cov/demo"


@pytest.mark.asyncio
async def test_kmod_module_install_announces_the_library_load_at_info(tmp_path, caplog):
    # The one line a lane reads back out of verbose.log to prove the demo
    # loaded the library itself; nothing is said when it was already there.
    host = _KmodHost(loaded=["ext4"])
    tool = _attach_kmodcov(host, tmp_path)
    p = _build(host, coverage="module")
    with caplog.at_level(logging.INFO, logger="otto.host.kmod_kind"):
        assert (await p.install(host)).is_ok
    lines = [r.getMessage() for r in caplog.records if "otto_kmodcov" in r.getMessage()]
    assert lines == [f"test1: demo: loading otto_kmodcov ({tool.name})"]


@pytest.mark.asyncio
async def test_kmod_module_install_says_nothing_when_the_library_is_resident(tmp_path, caplog):
    host = _KmodHost(loaded=["otto_kmodcov"])
    _attach_kmodcov(host, tmp_path)
    p = _build(host, coverage="module")
    with caplog.at_level(logging.INFO, logger="otto.host.kmod_kind"):
        assert (await p.install(host)).is_ok
    assert [r.getMessage() for r in caplog.records if "otto_kmodcov" in r.getMessage()] == []


@pytest.mark.asyncio
async def test_kmod_module_install_skips_the_library_when_resident(tmp_path):
    host = _KmodHost(loaded=["otto_kmodcov"])
    _attach_kmodcov(host, tmp_path)
    p = _build(host, coverage="module")
    assert (await p.install(host)).is_ok
    assert host.insmod.await_count == 1
    assert host.insmod.await_args.kwargs["name"] == "otto_kmod_demo"


@pytest.mark.asyncio
async def test_kmod_module_install_fails_naming_the_missing_kmodcov_tool():
    host = _KmodHost()
    p = _build(host, coverage="module")
    result = await p.install(host)
    assert result.status is Status.Error
    assert "demo" in result.msg
    assert "test1" in result.msg
    assert "kind 'kmodcov'" in result.msg
    host.insmod.assert_not_awaited()


@pytest.mark.asyncio
async def test_kmod_module_install_reports_a_library_load_failure_as_the_tools(tmp_path):
    host = _KmodHost(loaded=[])
    tool = _attach_kmodcov(host, tmp_path)
    host.insmod.return_value = Result(
        status=Status.Error, msg="insmod otto_kmodcov failed: vermagic"
    )
    p = _build(host, coverage="module")
    result = await p.install(host)
    assert result.status is Status.Error
    assert tool.name in result.msg
    assert "vermagic" in result.msg
    assert host.insmod.await_count == 1  # the consumer's own insmod never ran


@pytest.mark.asyncio
async def test_kmod_module_install_failure_after_the_library_loaded_is_the_consumers(tmp_path):
    # The library went in; the consumer's own insmod is what failed. The
    # result is the PRODUCT's failure, with the library named as resident so
    # nobody goes looking for a missing otto_kmodcov.
    host = _KmodHost(loaded=["ext4"])
    _attach_kmodcov(host, tmp_path)

    async def _insmod(path, *, params="", name=None):
        if name == "otto_kmodcov":
            host.lsmod.return_value = Result(status=Status.Success, value=["ext4", "otto_kmodcov"])
            return Result(status=Status.Success)
        return Result(
            status=Status.Error, msg="insmod otto_kmod_demo failed: Unknown symbol in module"
        )

    host.insmod = AsyncMock(side_effect=_insmod)
    p = _build(host, coverage="module", cov_dir="/var/cov/demo")
    result = await p.install(host)
    assert result.status is Status.Error
    assert result.msg.startswith("demo: ")
    assert "insmod otto_kmod_demo failed: Unknown symbol in module" in result.msg
    assert "otto_kmodcov: 'kmodcov-6.8' dev tool, resident" in result.msg


@pytest.mark.asyncio
async def test_kmod_module_install_propagates_a_dry_run_decline_from_the_library(tmp_path):
    # A declined library load must NOT stop the consumer's own insmod from
    # being announced: a dry run exists to show the whole plan, and the
    # decline of the second line is what carries the NotRun back.
    host = _KmodHost()
    _attach_kmodcov(host, tmp_path)
    host.lsmod.return_value = NotRunResult(
        status=Status.NotRun, command="lsmod", retcode=-1, host_name=host.id
    )
    host.insmod.return_value = NotRunResult(
        status=Status.NotRun, command="insmod", retcode=-1, host_name=host.id
    )
    p = _build(host, coverage="module", cov_dir="/var/cov/demo")
    result = await p.install(host)
    assert result.status is Status.NotRun
    assert host.insmod.await_count == 2
    assert host.insmod.await_args.args == (Path("/home/tester/otto_kmod_demo.ko"),)
    assert host.insmod.await_args.kwargs["name"] == "otto_kmod_demo"
    assert host.insmod.await_args.kwargs["params"] == "cov_dir=/var/cov/demo"


@pytest.mark.asyncio
async def test_kmod_none_and_kernel_methods_never_touch_the_library():
    for coverage, extra in (("none", {}), ("kernel", {"gcov_path": "/sys/kernel/debug/gcov/x"})):
        host = _KmodHost()
        p = _build(host, coverage=coverage, **extra)
        assert (await p.install(host)).is_ok
        assert host.insmod.await_count == 1


# ── hooks ────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_kmod_none_method_resets_elevated_because_root_ownership_is_per_class():
    """Root ownership is the kind's (``KmodProduct.cov_dir_root_owned``), not the method's.

    The spec makes it a class attribute that the reset's sudo path and the
    cleanup sweep both read, so a ``coverage = "none"`` module resets its
    ``cov_dir`` elevated too: one decision about the dir, not one per method.
    Its prepare still sends nothing.
    """
    host = _KmodHost()
    p = _build(host, cov_dir="/var/cov/demo")
    assert (await p.prepare_coverage(host=host)).is_ok
    assert host.run_calls == []
    assert host.exec_calls == []
    await p.reset_coverage(host=host)
    assert host.run_calls == [
        (_expected_sudo_delete_cmd("/var/cov/demo"), {"sudo": True, "timeout": 60}),
        (_expected_sudo_check_cmd("/var/cov/demo"), {"sudo": True, "timeout": 60}),
    ]
    assert host.exec_calls == []


@pytest.mark.asyncio
async def test_kmod_module_prepare_writes_dump_while_loaded_under_sudo():
    host = _KmodHost(loaded=["otto_kmod_demo"])
    p = _build(host, coverage="module")
    assert (await p.prepare_coverage(host=host)).is_ok
    ((cmd, kw),) = host.run_calls
    assert kw == {"sudo": True}
    assert cmd == _expected_module_write_cmd("otto_kmod_demo", "dump")


@pytest.mark.asyncio
async def test_kmod_module_dump_is_written_under_the_modules_own_sysfs_directory():
    # A literal, not the constant: this is the path otto_kmodcov creates
    # (kmodcov_register, a child of /sys/module/<module>/), so a change to
    # either side shows here.
    host = _KmodHost(loaded=["otto_kmod_demo"])
    p = _build(host, coverage="module")
    assert (await p.prepare_coverage(host=host)).is_ok
    ((cmd, _),) = host.run_calls
    assert cmd == "sh -c 'echo 1 > /sys/module/otto_kmod_demo/kmodcov/dump'"


@pytest.mark.asyncio
async def test_kmod_module_prepare_is_a_noop_success_when_unloaded():
    host = _KmodHost(loaded=[])
    p = _build(host, coverage="module")
    assert (await p.prepare_coverage(host=host)).is_ok
    assert host.run_calls == []


@pytest.mark.asyncio
async def test_kmod_module_prepare_failure_names_the_sysfs_path():
    host = _KmodHost(loaded=["otto_kmod_demo"], run_status=Status.Error)
    p = _build(host, coverage="module")
    result = await p.prepare_coverage(host=host)
    assert not result.is_ok
    assert "/sys/module/otto_kmod_demo/kmodcov/dump" in result.msg
    assert "otto_kmodcov" in result.msg


@pytest.mark.asyncio
async def test_kmod_module_prepare_failure_points_at_dmesg_for_an_unreadable_gcda():
    """A dump that cannot read an earlier load's .gcda fails too; the kernel log says which."""
    host = _KmodHost(loaded=["otto_kmod_demo"], run_status=Status.Error)
    p = _build(host, coverage="module")
    result = await p.prepare_coverage(host=host)
    assert "consumer snippet" in result.msg
    assert "dmesg" in result.msg
    assert "a dump that cannot read the .gcda fails and keeps the file" in result.msg


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("loaded", "expected"),
    [
        (["otto_kmod_demo", "otto_kmodcov"], "otto_kmodcov: 'kmodcov-6.8' dev tool, resident"),
        (["otto_kmod_demo"], "otto_kmodcov: 'kmodcov-6.8' dev tool, not resident"),
    ],
)
async def test_kmod_module_prepare_failure_names_the_kmodcov_tool(tmp_path, loaded, expected):
    # The message STATES whether the library is resident rather than asking:
    # residency is one lsmod away, and this is already an error path.
    host = _KmodHost(loaded=loaded, run_status=Status.Error, run_value="No such file")
    _attach_kmodcov(host, tmp_path)
    p = _build(host, coverage="module")
    result = await p.prepare_coverage(host=host)
    assert result.status is Status.Error
    assert expected in result.msg


@pytest.mark.asyncio
async def test_kmod_module_prepare_propagates_a_dry_run_decline():
    # A NotRun result is the session declining under --dry-run — it must come
    # back as Status.NotRun, not be mapped to Error. `run()`
    # (unlike `exec()`) always answers a `Results`, so the double wraps its
    # NotRunResult exactly as the real BaseHost.run does.
    host = _KmodHost(loaded=["otto_kmod_demo"])

    async def run(cmd, **kw):
        host.run_calls.append((cmd, kw))
        return Results.collect(
            items=[NotRunResult(status=Status.NotRun, command=cmd, retcode=-1, host_name=host.id)]
        )

    host.run = run
    p = _build(host, coverage="module")
    result = await p.prepare_coverage(host=host)
    assert result.status is Status.NotRun


@pytest.mark.asyncio
async def test_kmod_module_prepare_announces_the_write_when_lsmod_is_declined():
    # A declined `lsmod` is a decline of the READ, not "not installed" — it
    # must not be laundered through is_installed()'s bool into a fabricated
    # Success/noop. Residency is now unknowable, so the write a real run
    # might issue is announced anyway (the session declines it in turn), and
    # the overall result mirrors that decline.
    host = _KmodHost()
    host.lsmod.return_value = NotRunResult(
        status=Status.NotRun, command="cat /proc/modules", retcode=-1, host_name=host.id
    )

    async def run(cmd, **kw):
        host.run_calls.append((cmd, kw))
        return Results.collect(
            items=[NotRunResult(status=Status.NotRun, command=cmd, retcode=-1, host_name=host.id)]
        )

    host.run = run
    p = _build(host, coverage="module")
    result = await p.prepare_coverage(host=host)
    assert result.status is Status.NotRun
    ((cmd, kw),) = host.run_calls
    assert kw == {"sudo": True}
    assert cmd == _expected_module_write_cmd("otto_kmod_demo", "dump")


@pytest.mark.asyncio
async def test_kmod_module_prepare_fails_when_lsmod_itself_fails():
    host = _KmodHost()
    host.lsmod.return_value = Result(status=Status.Error, value=[], msg="boom")
    p = _build(host, coverage="module")
    result = await p.prepare_coverage(host=host)
    assert not result.is_ok
    assert result.status is not Status.NotRun
    assert "lsmod" in result.msg
    assert host.run_calls == []


@pytest.mark.asyncio
async def test_kmod_module_reset_writes_reset_then_deletes_under_sudo():
    host = _KmodHost(loaded=["otto_kmod_demo"])
    p = _build(host, coverage="module", cov_dir="/var/cov/demo")
    assert (await p.reset_coverage(host=host)).is_ok
    assert host.run_calls == [
        (_expected_module_write_cmd("otto_kmod_demo", "reset"), {"sudo": True}),
        (_expected_sudo_delete_cmd("/var/cov/demo"), {"sudo": True, "timeout": 60}),
        (_expected_sudo_check_cmd("/var/cov/demo"), {"sudo": True, "timeout": 60}),
    ]
    assert host.exec_calls == []


@pytest.mark.asyncio
async def test_kmod_module_reset_fails_when_lsmod_itself_fails():
    host = _KmodHost()
    host.lsmod.return_value = Result(status=Status.Error, value=[], msg="boom")
    p = _build(host, coverage="module", cov_dir="/var/cov/demo")
    result = await p.reset_coverage(host=host)
    assert not result.is_ok
    assert result.status is not Status.NotRun
    assert result.msg == "lsmod failed: boom"  # no `demo: ` — the consumer names the product
    assert host.run_calls == []  # neither the sysfs write nor the delete


@pytest.mark.asyncio
async def test_kmod_module_reset_failure_names_the_kmodcov_tool_and_its_residency(tmp_path):
    host = _KmodHost(
        loaded=["otto_kmod_demo", "otto_kmodcov"], run_status=Status.Error, run_value="No such file"
    )
    _attach_kmodcov(host, tmp_path)
    p = _build(host, coverage="module", cov_dir="/var/cov/demo")
    result = await p.reset_coverage(host=host)
    assert result.status is Status.Error
    assert result.msg.startswith("`echo 1 > ")  # no `demo: ` — the consumer names the product
    assert "otto_kmodcov: 'kmodcov-6.8' dev tool, resident" in result.msg
    assert f"{KMODCOV_SYSFS_ROOT}/otto_kmod_demo/kmodcov/reset" in result.msg
    assert len(host.run_calls) == 1  # the failed write; no delete followed


@pytest.mark.asyncio
async def test_kmod_module_reset_skips_the_sysfs_write_when_unloaded():
    host = _KmodHost(loaded=[])
    p = _build(host, coverage="module", cov_dir="/var/cov/demo")
    await p.reset_coverage(host=host)
    assert [c for c, _ in host.run_calls] == [
        _expected_sudo_delete_cmd("/var/cov/demo"),
        _expected_sudo_check_cmd("/var/cov/demo"),
    ]


@pytest.mark.asyncio
async def test_kmod_module_reset_propagates_a_dry_run_decline_with_no_delete_following():
    # The reset hook's sysfs write can also be declined under --dry-run
    # (lsmod itself still succeeding); the result must be Status.NotRun, and
    # the delete `run` call that would normally follow must not happen.
    # `run()` always answers a `Results`, so the double wraps its
    # NotRunResult like the real host does.
    host = _KmodHost(loaded=["otto_kmod_demo"])

    async def run(cmd, **kw):
        host.run_calls.append((cmd, kw))
        return Results.collect(
            items=[NotRunResult(status=Status.NotRun, command=cmd, retcode=-1, host_name=host.id)]
        )

    host.run = run
    p = _build(host, coverage="module", cov_dir="/var/cov/demo")
    result = await p.reset_coverage(host=host)
    assert result.status is Status.NotRun
    assert len(host.run_calls) == 1  # the reset write only — no delete followed


@pytest.mark.asyncio
async def test_kmod_module_reset_announces_the_write_and_delete_when_lsmod_is_declined():
    # As with prepare_coverage, a declined lsmod leaves residency unknowable —
    # both the reset write and the delete a real run might issue are
    # announced (each declined by the session in turn).
    host = _KmodHost()
    host.lsmod.return_value = NotRunResult(
        status=Status.NotRun, command="cat /proc/modules", retcode=-1, host_name=host.id
    )

    async def run(cmd, **kw):
        host.run_calls.append((cmd, kw))
        return Results.collect(
            items=[NotRunResult(status=Status.NotRun, command=cmd, retcode=-1, host_name=host.id)]
        )

    host.run = run
    p = _build(host, coverage="module", cov_dir="/var/cov/demo")
    result = await p.reset_coverage(host=host)
    assert result.status is Status.NotRun
    cmds = [c for c, _ in host.run_calls]
    assert cmds == [
        _expected_module_write_cmd("otto_kmod_demo", "reset"),
        _expected_sudo_delete_cmd("/var/cov/demo"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("gcov_path", "cov_dir"),
    [
        ("/sys/kernel/debug/gcov/home/b/demo", "/var/cov/demo"),
        ("/sys/kernel/debug/gcov/mo d$ule/sub dir", "/var/cov/my $demo dir"),
    ],
)
async def test_kmod_kernel_prepare_emits_the_exact_quoted_script(gcov_path, cov_dir):
    host = _KmodHost()
    p = _build(host, coverage="kernel", gcov_path=gcov_path, cov_dir=cov_dir)
    assert (await p.prepare_coverage(host=host)).is_ok
    ((cmd, kw),) = host.run_calls
    assert kw == {"sudo": True}
    assert cmd == _expected_kernel_prepare_cmd(gcov_path, cov_dir)


@pytest.mark.asyncio
async def test_kmod_kernel_prepare_failure_names_the_missing_path():
    host = _KmodHost(run_status=Status.Error)
    p = _build(host, coverage="kernel", gcov_path="/sys/kernel/debug/gcov/home/b/demo")
    result = await p.prepare_coverage(host=host)
    assert not result.is_ok
    assert "/sys/kernel/debug/gcov/home/b/demo" in result.msg
    assert "CONFIG_GCOV_KERNEL" in result.msg


@pytest.mark.asyncio
async def test_kmod_kernel_prepare_fails_when_gcov_path_is_missing():
    # Spec §5: a missing gcov_path must fail, naming the path — not succeed
    # with zero files copied. The `test -d` guard is what makes the *shell*
    # script fail; here the double stands in for that shell failure directly.
    host = _KmodHost(run_status=Status.Error, run_value="find: 'x': No such file or directory")
    p = _build(host, coverage="kernel", gcov_path="/sys/kernel/debug/gcov/home/b/demo")
    result = await p.prepare_coverage(host=host)
    assert not result.is_ok
    assert "/sys/kernel/debug/gcov/home/b/demo" in result.msg


@pytest.mark.asyncio
async def test_kmod_kernel_prepare_propagates_a_dry_run_decline():
    host = _KmodHost()

    async def run(cmd, **kw):
        host.run_calls.append((cmd, kw))
        return Results.collect(
            items=[NotRunResult(status=Status.NotRun, command=cmd, retcode=-1, host_name=host.id)]
        )

    host.run = run
    p = _build(host, coverage="kernel", gcov_path="/sys/kernel/debug/gcov/home/b/demo")
    result = await p.prepare_coverage(host=host)
    assert result.status is Status.NotRun


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("gcov_path", "cov_dir"),
    [
        ("/sys/kernel/debug/gcov/home/b/demo", "/var/cov/demo"),
        ("/sys/kernel/debug/gcov/mo d$ule/sub dir", "/var/cov/my $demo dir"),
    ],
)
async def test_kmod_kernel_reset_emits_the_exact_quoted_scripts_never_the_global_reset(
    gcov_path, cov_dir
):
    host = _KmodHost(loaded=["otto_kmod_demo"])
    p = _build(host, coverage="kernel", gcov_path=gcov_path, cov_dir=cov_dir)
    assert (await p.reset_coverage(host=host)).is_ok
    cmds = [c for c, _ in host.run_calls]
    assert cmds == _expected_kernel_reset_cmds(gcov_path, cov_dir)
    assert "/sys/kernel/debug/gcov/reset" not in cmds[0]


@pytest.mark.asyncio
async def test_kmod_kernel_reset_propagates_a_dry_run_decline_but_still_deletes():
    # A declined lsmod leaves residency unknown: the per-entry script is
    # announced as a loaded module's would be, and falls through to announce
    # the delete a real run would issue, the overall result mirroring the
    # decline.
    host = _KmodHost()
    host.lsmod.return_value = NotRunResult(
        status=Status.NotRun, command="lsmod", retcode=-1, host_name=host.id
    )

    async def run(cmd, **kw):
        host.run_calls.append((cmd, kw))
        return Results.collect(
            items=[NotRunResult(status=Status.NotRun, command=cmd, retcode=-1, host_name=host.id)]
        )

    host.run = run
    gcov_path, cov_dir = "/sys/kernel/debug/gcov/home/b/demo", "/var/cov/demo"
    p = _build(host, coverage="kernel", gcov_path=gcov_path, cov_dir=cov_dir)
    result = await p.reset_coverage(host=host)
    assert result.status is Status.NotRun
    cmds = [c for c, _ in host.run_calls]
    # The declined delete ends the reset: no check follows a decline.
    assert cmds == _expected_kernel_reset_cmds(gcov_path, cov_dir)[:2]


@pytest.mark.asyncio
async def test_kmod_kernel_reset_error_names_gcov_path():
    host = _KmodHost(
        loaded=["otto_kmod_demo"],
        run_status=Status.Error,
        run_value="find: 'x': No such file or directory",
    )
    gcov_path, cov_dir = "/sys/kernel/debug/gcov/home/b/demo", "/var/cov/demo"
    p = _build(host, coverage="kernel", gcov_path=gcov_path, cov_dir=cov_dir)
    result = await p.reset_coverage(host=host)
    assert not result.is_ok
    assert result.status is not Status.NotRun
    # The consumer prefixes `<host>/<product>: `; the reason never repeats the name.
    assert result.msg.startswith(f"cannot read or write {gcov_path}")
    assert "find:" in result.msg
    # The script failed outright — no delete follows a failed reset.
    assert len(host.run_calls) == 1


class _ReleaseHost(_KmodHost):
    """A double whose ``uname -r`` answers *release*; every other command as the base."""

    def __init__(self, *, release: str, **kw):
        super().__init__(**kw)
        self._release = release

    async def run(self, cmd, **kw):
        if cmd == "uname -r":
            self.run_calls.append((cmd, kw))
            item = CommandResult(command=cmd, output=self._release + "\n", status=Status.Success)
            return Results.collect(items=[item])
        return await super().run(cmd, **kw)


def _expected_global_reset_cmd(gcov_path: str) -> str:
    """The unloaded-module reset on a kernel that blocks on a per-file write."""
    script = _three_state_script(gcov_path, "echo 1 > /sys/kernel/debug/gcov/reset")
    return f"sh -c {shlex.quote(script)}"


_GCOV_PATH, _COV_DIR = "/sys/kernel/debug/gcov/home/b/demo", "/var/cov/demo"


@pytest.mark.asyncio
async def test_kmod_kernel_reset_of_a_loaded_module_writes_each_file_whatever_the_kernel():
    host = _ReleaseHost(release="6.17.0", loaded=["otto_kmod_demo"])
    p = _build(host, coverage="kernel", gcov_path=_GCOV_PATH, cov_dir=_COV_DIR)
    assert (await p.reset_coverage(host=host)).is_ok
    assert [c for c, _ in host.run_calls] == _expected_kernel_reset_cmds(_GCOV_PATH, _COV_DIR)


@pytest.mark.asyncio
@pytest.mark.parametrize("release", ["4.4.0-210-generic", "3.13.0-170-generic", "4.6.7"])
async def test_kmod_kernel_reset_of_an_unloaded_module_before_4_7_writes_each_file(release):
    host = _ReleaseHost(release=release)
    p = _build(host, coverage="kernel", gcov_path=_GCOV_PATH, cov_dir=_COV_DIR)
    assert (await p.reset_coverage(host=host)).is_ok
    cmds = [c for c, _ in host.run_calls]
    assert cmds == ["uname -r", *_expected_kernel_reset_cmds(_GCOV_PATH, _COV_DIR)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "release", ["4.7.0", "5.4.0-216-generic", "5.15.0-160-generic", "6.17.0-5-generic", "weird"]
)
async def test_kmod_kernel_reset_of_an_unloaded_module_from_4_7_clears_the_global_counters(
    release, caplog
):
    # From 4.7 debugfs_remove() waits for the write that removes the node:
    # a per-file write never returns. An unparsable release takes this path
    # too, the one that cannot block.
    host = _ReleaseHost(release=release)
    p = _build(host, coverage="kernel", gcov_path=_GCOV_PATH, cov_dir=_COV_DIR)
    with caplog.at_level(logging.WARNING, logger="otto.host.kmod_kind"):
        assert (await p.reset_coverage(host=host)).is_ok
    cmds = [c for c, _ in host.run_calls]
    per_file = _expected_kernel_reset_cmds(_GCOV_PATH, _COV_DIR)
    assert cmds == ["uname -r", _expected_global_reset_cmd(_GCOV_PATH), *per_file[1:]]
    assert not any("while read" in c for c in cmds)
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "every gcov counter" in warnings[0]
    assert "unloaded" in warnings[0]


@pytest.mark.asyncio
async def test_kmod_kernel_reset_of_an_unloaded_module_fails_when_uname_fails():
    host = _KmodHost()

    async def run(cmd, **kw):
        host.run_calls.append((cmd, kw))
        item = CommandResult(command=cmd, output="uname: boom", status=Status.Error, retcode=1)
        return Results.collect(items=[item])

    host.run = run
    p = _build(host, coverage="kernel", gcov_path=_GCOV_PATH, cov_dir=_COV_DIR)
    result = await p.reset_coverage(host=host)
    assert result.status is Status.Error
    assert result.msg.startswith("uname -r failed: ")
    assert "boom" in result.msg
    assert [c for c, _ in host.run_calls] == ["uname -r"]


@pytest.mark.asyncio
async def test_kmod_kernel_reset_propagates_a_declined_uname():
    host = _KmodHost()

    async def run(cmd, **kw):
        host.run_calls.append((cmd, kw))
        item = NotRunResult(status=Status.NotRun, command=cmd, retcode=-1, host_name=host.id)
        return Results.collect(items=[item])

    host.run = run
    p = _build(host, coverage="kernel", gcov_path=_GCOV_PATH, cov_dir=_COV_DIR)
    result = await p.reset_coverage(host=host)
    assert result.status is Status.NotRun
    assert [c for c, _ in host.run_calls] == ["uname -r"]


@pytest.mark.asyncio
async def test_kmod_kernel_reset_fails_when_lsmod_itself_fails():
    host = _ReleaseHost(release="6.17.0")
    host.lsmod.return_value = Result(status=Status.Error, value=[], msg="boom")
    p = _build(host, coverage="kernel", gcov_path=_GCOV_PATH, cov_dir=_COV_DIR)
    result = await p.reset_coverage(host=host)
    assert result.status is Status.Error
    assert result.msg == "lsmod failed: boom"
    assert host.run_calls == []


@pytest.mark.asyncio
async def test_kmod_kernel_global_reset_with_a_missing_gcov_path_fails_as_the_per_file_one():
    host = _ReleaseHost(release="6.17.0", run_status=Status.Error, run_value="")
    p = _build(host, coverage="kernel", gcov_path=_GCOV_PATH, cov_dir=_COV_DIR)
    result = await p.reset_coverage(host=host)
    assert result.status is Status.Error
    assert result.msg.startswith(f"cannot read or write {_GCOV_PATH}")
    assert [c for c, _ in host.run_calls] == ["uname -r", _expected_global_reset_cmd(_GCOV_PATH)]


class _NoTreeHost(_ReleaseHost):
    """The gcov root is there, ``gcov_path`` is not: the reset script prints its token."""

    async def run(self, cmd, **kw):
        if "nothing-to-clear" in cmd:
            self.run_calls.append((cmd, kw))
            out = framed(cmd, "otto-kmod-nothing-to-clear\n")
            item = CommandResult(command=cmd, output=out, status=Status.Success, retcode=0)
            return Results.collect(items=[item])
        return await super().run(cmd, **kw)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("release", "loaded", "first"),
    [
        ("4.4.0-210-generic", (), "per_file"),
        ("6.17.0-5-generic", (), "global"),
        ("6.17.0-5-generic", ("otto_kmod_demo",), "per_file"),
    ],
)
async def test_kmod_kernel_reset_with_the_gcov_root_but_no_tree_clears_nothing_and_succeeds(
    release, loaded, first, caplog
):
    # The script answers the token: the gcov root exists, gcov_path does not
    # (never loaded, or the kernel removed the nodes after a global reset).
    host = _NoTreeHost(release=release, loaded=loaded)
    p = _build(host, coverage="kernel", gcov_path=_GCOV_PATH, cov_dir=_COV_DIR)
    with caplog.at_level(logging.DEBUG, logger="otto.host.kmod_kind"):
        assert (await p.reset_coverage(host=host)).is_ok
    cmds = [c for c, _ in host.run_calls if c != "uname -r"]
    script = (
        _expected_global_reset_cmd(_GCOV_PATH)
        if first == "global"
        else _expected_kernel_reset_cmds(_GCOV_PATH, _COV_DIR)[0]
    )
    assert cmds == [script, *_expected_kernel_reset_cmds(_GCOV_PATH, _COV_DIR)[1:]]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("nothing to clear" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_kmod_kernel_reset_without_the_gcov_root_still_fails():
    host = _ReleaseHost(release="6.17.0", run_status=Status.Error, run_value="")
    p = _build(host, coverage="kernel", gcov_path=_GCOV_PATH, cov_dir=_COV_DIR)
    result = await p.reset_coverage(host=host)
    assert result.status is Status.Error
    assert "CONFIG_GCOV_KERNEL" in result.msg


@pytest.mark.asyncio
async def test_kmod_kernel_prepare_keeps_its_error_on_a_missing_tree():
    # The fetch side is unchanged: there a missing tree means no data.
    host = _KmodHost(run_status=Status.Error, run_value="")
    p = _build(host, coverage="kernel", gcov_path=_GCOV_PATH, cov_dir=_COV_DIR)
    result = await p.prepare_coverage(host=host)
    assert result.status is Status.Error
    assert result.msg.startswith(f"cannot read or write {_GCOV_PATH}")
    assert "nothing-to-clear" not in host.run_calls[0][0]


# ── stage_dir (issue #368) ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_kmod_stage_hands_put_the_resolved_stage_dir():
    host = _KmodHost(default_dest_dir=Path("/srv/stage"))
    p = _build(host, stage_dir="/opt/mods")
    assert p.stage_dir == Path("/opt/mods")
    assert (await p.stage(host)).is_ok
    assert host.put.await_args.args[1] == Path("/opt/mods")


@pytest.mark.asyncio
async def test_kmod_stage_falls_back_to_the_hosts_transfer_default():
    host = _KmodHost(default_dest_dir=Path("/srv/stage"))
    assert (await _build(host).stage(host)).is_ok
    assert host.put.await_args.args[1] == Path("/srv/stage")


@pytest.mark.asyncio
async def test_kmod_stage_falls_back_to_the_login_home():
    host = _KmodHost()  # the project-wide case: no default_dest_dir at all
    assert (await _build(host).stage(host)).is_ok
    assert host.put.await_args.args[1] == Path("/home/tester")


def test_kmod_kind_refuses_the_retired_dest_dir_key():
    with pytest.raises(ValueError, match=r"(?s)'demo'.*'dest_dir'.*'stage_dir'"):
        _build(dest_dir="/tmp")


def test_kmod_kind_refuses_a_relative_stage_dir():
    with pytest.raises(ValueError, match=r"(?s)'demo'.*absolute"):
        _build(stage_dir="mods")


@pytest.mark.asyncio
async def test_coverage_module_stages_the_library_before_loading_it(tmp_path):
    host = _KmodHost(loaded=["ext4"])
    tool = _attach_kmodcov(host, tmp_path)
    events: list[str] = []

    async def _put(src, dest):
        events.append(f"put {Path(src).name}")
        return Result(status=Status.Success)

    async def _insmod(path, *, params="", name=None):
        events.append(f"insmod {path.name}")
        return Result(status=Status.Success)

    host.put = AsyncMock(side_effect=_put)
    host.insmod = AsyncMock(side_effect=_insmod)
    p = _build(host, coverage="module", cov_dir="/var/cov/demo")
    assert (await p.install(host)).is_ok
    assert events == [
        f"put {tool.artifact.name}",
        f"insmod {tool.artifact.name}",
        "insmod otto_kmod_demo.ko",
    ]


@pytest.mark.asyncio
async def test_a_resident_library_is_neither_staged_nor_loaded(tmp_path):
    host = _KmodHost(loaded=["otto_kmodcov"])
    _attach_kmodcov(host, tmp_path)
    p = _build(host, coverage="module")
    assert (await p.install(host)).is_ok
    host.put.assert_not_awaited()


def test_a_kmod_entry_takes_install_dir():
    p = _build(install_dir="/lib/modules/x")
    assert p.install_dir == Path("/lib/modules/x")
    assert _build().install_dir is None
    assert _build(install_dir="").install_dir is None


def test_a_kmod_entry_refuses_a_relative_install_dir():
    with pytest.raises(ValueError, match="install_dir"):
        _build(install_dir="mods")


# ── the reset script, run for real ───────────────────────────────────────────


@pytest.fixture(params=["sh", "busybox"])
def reset_shell(request) -> "list[str]":
    """A POSIX ``sh``, and ``busybox sh`` where the machine has busybox."""
    import shutil

    found = shutil.which(request.param)
    if found is None:
        pytest.skip(f"no {request.param} on this machine")
    return [found, "sh"] if request.param == "busybox" else [found]


def _run_reset(shell: "list[str]", root, tree, *, writes_fail: bool = False):
    import resource
    import signal
    import subprocess

    from otto.host.kmod_kind import _kernel_reset_script, _per_file_reset

    def no_file_growth() -> None:
        # A file-size limit of 0 refuses every write, root's included (EFBIG, the
        # signal that would otherwise kill the shell ignored).
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))

    script = _kernel_reset_script(str(tree), _per_file_reset(str(tree)), gcov_root=str(root))
    return subprocess.run(
        [*shell, "-c", script],
        capture_output=True,
        text=True,
        check=False,
        preexec_fn=no_file_growth if writes_fail else None,
    )


def test_the_reset_script_writes_every_gcda_when_the_tree_is_there(reset_shell, tmp_path):
    tree = tmp_path / "gcov" / "mod"
    (tree / "sub").mkdir(parents=True)
    files = [tree / "a.gcda", tree / "sub" / "b.gcda"]
    for f in files:
        f.write_text("counts")
    (tree / "notes.gcno").write_text("kept")
    done = _run_reset(reset_shell, tmp_path / "gcov", tree)
    assert done.returncode == 0, done.stderr
    assert "nothing-to-clear" not in done.stdout
    assert [f.read_text() for f in files] == ["1\n", "1\n"]
    assert (tree / "notes.gcno").read_text() == "kept"


def test_the_reset_script_fails_when_a_write_fails(reset_shell, tmp_path):
    tree = tmp_path / "gcov" / "mod"
    tree.mkdir(parents=True)
    (tree / "a.gcda").write_text("counts")
    done = _run_reset(reset_shell, tmp_path / "gcov", tree, writes_fail=True)
    assert done.returncode != 0


def test_the_reset_script_prints_the_token_and_writes_nothing_with_only_the_root(
    reset_shell, tmp_path
):
    root = tmp_path / "gcov"
    root.mkdir()
    (root / "other.gcda").write_text("someone else's")
    done = _run_reset(reset_shell, root, root / "mod")
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "otto-kmod-nothing-to-clear"
    assert (root / "other.gcda").read_text() == "someone else's"
    assert not (root / "mod").exists()


def test_the_reset_script_fails_with_neither_the_tree_nor_the_root(reset_shell, tmp_path):
    done = _run_reset(reset_shell, tmp_path / "gcov", tmp_path / "gcov" / "mod")
    assert done.returncode != 0
    assert "nothing-to-clear" not in done.stdout
