"""otto's own ``run`` calls are typed as its own, and the user's stay the user's (#1405).

A command otto wrote for its own machinery (a module's insmod and rmmod, a
reboot, a shutdown, an elevated script, a parser's command) goes through
:func:`~otto.host.host.run_own`, so the session types it inside the frame's
own-command wrapper and no alias of the user's reaches it. On an embedded
host the transfer, the file operations and the loader call the runner
directly, and pass ``owned=True`` to it at each call site.

The contracts beside them: power is otto's own on ``exec``, the process scans
keep their backslashed ``grep`` as a net for paths the wrapper skips, and a
command the user wrote (a declared product's hooks, ``run_on_all_hosts``, the
survey's login proof) is typed as the user would type it.

``turns`` records what reached :meth:`~otto.host.host.BaseHost._run_in_turn`,
the body of every ``run``; the ``frames`` spy (this directory's conftest)
reads what a real session handed :func:`~otto.host.session.render_payload`.
"""

import os
import stat
from pathlib import Path
from typing import Any, ClassVar
from unittest.mock import AsyncMock

import pytest

from otto.host import session as session_mod
from otto.host.binary_loader import LlextHexLoader
from otto.host.command_frame import ZephyrFrame
from otto.host.daemon import ps_scan_command
from otto.host.element import Element
from otto.host.embedded_host import ZephyrHost
from otto.host.errors import root_run
from otto.host.host import DEFAULT_COMMAND_TIMEOUT, BaseHost
from otto.host.power import CommandPowerConfig, _CommandPowerController
from otto.host.privilege import run_sh_elevated
from otto.host.product import ShellProduct
from otto.host.survey.login import session_login
from otto.host.unix_host import UnixHost
from otto.labs.loader import Lab
from otto.link.check_live import SWEEP_SCAN
from otto.logger.mode import LogMode
from otto.models.base import Cred
from otto.monitor.collector import MetricCollector, MonitorTarget
from otto.monitor.parsers import MetricDataPoint, MetricParser, ParseContext
from otto.result import CommandResult, Result, Results
from otto.run_context import OttoContext
from otto.tunnel.check_probes import SWEEP_COMMAND
from otto.utils import Status
from tests.unit.host.conftest import _SYNTHETIC, _owned_of
from tests.unit.host.test_own_dispatch import _piped
from tests.unit.host.test_power import APPLET_PRESENT, _busybox_host, _userland_declaring
from tests.unit.host.test_terminal_switch import _unix


def _ok(cmd: str = "", value: str = "") -> CommandResult:
    return CommandResult(status=Status.Success, output=value, command=cmd, retcode=0)


class _Uptime(MetricParser):
    y_title = "Uptime"
    unit = ""
    command = "uptime"
    chart = "Uptime"

    def parse(self, output: str, *, ctx: ParseContext) -> "dict[str, MetricDataPoint] | None":
        del output, ctx
        return None


@pytest.fixture
def turns(monkeypatch: pytest.MonkeyPatch) -> "list[dict[str, Any]]":
    """Every call that reached ``BaseHost._run_in_turn``, each answered with a success."""
    seen: list[dict[str, Any]] = []

    async def record(self, cmds, *, expects, timeout, log, sudo, user, terminal=None, owned=False):
        del self, expects, user, terminal
        seen.append({"cmds": cmds, "sudo": sudo, "owned": owned, "timeout": timeout, "log": log})
        items = [cmds] if isinstance(cmds, str) else list(cmds)
        return Results.collect(items=[_ok(str(c)) for c in items])

    monkeypatch.setattr(BaseHost, "_run_in_turn", record)
    return seen


# ---------------------------------------------------------------------------
# Moved to run_own
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_module_verbs_reboot_and_shutdown_run_owned(turns, tmp_path, monkeypatch):
    host = _unix()
    host.put = AsyncMock(return_value=Result(status=Status.Success))  # ty: ignore[invalid-assignment]
    host.rm = AsyncMock(return_value=Result(status=Status.Success))  # ty: ignore[invalid-assignment]
    monkeypatch.setattr(
        UnixHost,
        "_loaded_modules",
        AsyncMock(return_value=Result(status=Status.Success, value=["demo"])),
    )
    ko = tmp_path / "demo.ko"
    ko.write_bytes(b"\x00")

    assert (await host.load(ko, dest_dir=Path("/tmp"))).is_ok
    assert (await host.unload("demo")).is_ok
    assert (await host._soft_reboot()).is_ok

    off = _busybox_host(await _userland_declaring(shutdown=APPLET_PRESENT))
    assert (await off.shutdown()).is_ok

    # The login user is not root, so each is elevated, as it always was.
    assert [(t["cmds"], t["sudo"], t["owned"]) for t in turns] == [
        ("insmod /tmp/demo.ko", True, True),
        ("rmmod demo", True, True),
        ("reboot", True, True),
        ("shutdown -h now", True, True),
    ]


@pytest.mark.asyncio
async def test_a_root_login_runs_the_module_verbs_reboot_and_shutdown_unelevated(
    turns, tmp_path, monkeypatch
):
    """Root work elevates only when the session is not already root (#1699).

    ``reboot`` and the power-off used to pass ``sudo=True`` whatever the
    login, so a root login still went through ``sudo`` or ``su``. On a
    device with neither, otto refused a command root could run directly.
    """
    root = [Cred(login="root", password="p")]
    host = _unix(creds=root)
    host.put = AsyncMock(return_value=Result(status=Status.Success))  # ty: ignore[invalid-assignment]
    monkeypatch.setattr(
        UnixHost,
        "_loaded_modules",
        AsyncMock(return_value=Result(status=Status.Success, value=["demo"])),
    )
    ko = tmp_path / "demo.ko"
    ko.write_bytes(b"\x00")

    assert (await host.load(ko, dest_dir=Path("/tmp"))).is_ok
    assert (await host.unload("demo")).is_ok
    assert (await host._soft_reboot()).is_ok

    off = UnixHost(ip="10.0.0.2", element=Element(name="off"), creds=root, log=LogMode.QUIET)
    off._userland_cache = await _userland_declaring(shutdown=APPLET_PRESENT)
    assert (await off.shutdown()).is_ok

    assert [(t["cmds"], t["sudo"], t["owned"]) for t in turns] == [
        ("insmod /tmp/demo.ko", False, True),
        ("rmmod demo", False, True),
        ("reboot", False, True),
        ("shutdown -h now", False, True),
    ]


@pytest.mark.asyncio
async def test_root_run_and_run_sh_elevated_run_owned(turns):
    host = _unix()
    assert (await root_run(host, "id", timeout=5)).is_ok
    assert (await run_sh_elevated(host, "echo 1 > /x")).is_ok
    assert [(t["cmds"], t["sudo"], t["owned"], t["timeout"]) for t in turns] == [
        ("id", True, True, 5),
        ("sh -c 'echo 1 > /x'", True, True, DEFAULT_COMMAND_TIMEOUT),
    ]
    assert turns[0]["log"] is LogMode.QUIET


@pytest.mark.asyncio
async def test_a_root_login_runs_an_elevated_script_unelevated(turns):
    """The coverage scripts take root work's rule too (#1699): a root login runs them directly.

    ``run_sh_elevated`` used to pass ``sudo=True`` whatever the login; the
    non-root case above still elevates, with the timeout forwarded.
    """
    host = _unix(creds=[Cred(login="root", password="p")])
    assert (await run_sh_elevated(host, "echo 1 > /x", timeout=7)).is_ok
    assert [(t["cmds"], t["sudo"], t["owned"], t["timeout"]) for t in turns] == [
        ("sh -c 'echo 1 > /x'", False, True, 7),
    ]


@pytest.mark.asyncio
async def test_the_collector_runs_its_parser_commands_owned(turns):
    host = _unix()
    collector = MetricCollector(targets=[MonitorTarget(host=host, parsers={"uptime": _Uptime()})])
    await collector._collect_one(collector._targets[0], 1.0)
    (turn,) = turns
    assert (turn["cmds"], turn["owned"], turn["log"]) == (["uptime"], True, LogMode.NEVER)

    # A stand-in's run gets the collector's keywords, and no `_own`.
    mock = AsyncMock()
    mock.run.return_value = Results.collect(items=[_ok("uptime")])
    target = MonitorTarget(host=mock, parsers={"uptime": _Uptime()})  # ty: ignore[invalid-argument-type]
    await MetricCollector(targets=[target])._collect_one(target, 1.0)
    mock.run.assert_awaited_once_with(["uptime"], timeout=1.0, log=LogMode.NEVER)


@pytest.fixture
def zephyr():
    """A bare ZephyrHost with a loader; nothing is opened until a command runs."""
    h = ZephyrHost(ip="192.0.2.1", element=Element(name="z"), log=LogMode.QUIET)
    h.loader = LlextHexLoader()
    yield h
    h._connections = None  # type: ignore[assignment]  # keeps __del__ from churning a loop


@pytest.mark.asyncio
async def test_the_embedded_sites_pass_owned_straight_through(zephyr, tmp_path, monkeypatch):
    """Each embedded call site marks its command itself, and none goes through ``run``'s body."""

    async def refuse(*_a, **_kw):
        raise AssertionError("an embedded own command went through _run_in_turn")

    monkeypatch.setattr(BaseHost, "_run_in_turn", refuse)
    one: list[tuple[str, bool]] = []

    async def run_one(self, cmd, timeout, *_a, owned=False, **_kw):
        del self, timeout
        one.append((cmd, owned))
        return _ok(cmd)

    monkeypatch.setattr(ZephyrHost, "_run_one", run_one)
    mgr = AsyncMock()
    mgr.run_cmd.return_value = _ok("", "Successfully loaded extension x")
    zephyr._session_mgr = mgr

    await zephyr._file_transfer._exec_cmd("fs ls /lfs", timeout=1.0)
    await zephyr.exists("/lfs/a")
    await zephyr.ls("/lfs")
    await zephyr.rm("/lfs/a")
    fs = zephyr.filesystem
    assert one == [
        ("fs ls /lfs", True),
        (fs.ls_command("/lfs/a"), True),
        (fs.ls_command("/lfs"), True),
        (fs.rm_command("/lfs/a"), True),
    ]

    monkeypatch.setattr(
        "otto.host.embedded_host.make_rich_progress_handler",
        lambda *, progress, host_name: lambda *a: None,
    )
    binary = tmp_path / "x.llext"
    binary.write_bytes(b"\x01")
    assert (await zephyr.load(binary, name="x", show_progress=True)).is_ok
    assert (await zephyr.load(binary, name="x")).is_ok
    mgr.run_cmd.return_value = _ok("", "No such extension x")
    assert (await zephyr.unload("x")).is_ok
    assert [c.kwargs.get("owned") for c in mgr.run_cmd.await_args_list] == [True, True, True]


@pytest.mark.asyncio
async def test_zephyr_reboot_is_owned_and_byte_identical(zephyr, turns):
    assert (await zephyr._soft_reboot()).is_ok
    (turn,) = turns
    assert (turn["cmds"], turn["owned"]) == ("kernel reboot cold", True)

    # Zephyr's frame has no aliases to clear: an owned line types today's bytes.
    frame = ZephyrFrame()
    assert frame.own_body(cmd="kernel reboot cold") == "kernel reboot cold"
    typed = {
        owned: session_mod.render_payload(
            frame, "kernel reboot cold", m=_SYNTHETIC, exec_input=None, terminal=True, owned=owned
        )
        for owned in (False, True)
    }
    assert typed[True] == typed[False]


# ---------------------------------------------------------------------------
# Contracts: power, the scans, and the user's own commands
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_power_commands_are_wrapped(tmp_path, frames, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    virsh = bin_dir / "virsh"
    virsh.write_text("#!/bin/sh\necho started\n")
    virsh.chmod(virsh.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(bin_dir), prepend=os.pathsep)
    payloads: list[str] = []
    spied = session_mod.render_payload

    def keep(*a, **kw):
        payloads.append(spied(*a, **kw))
        return payloads[-1]

    monkeypatch.setattr(session_mod, "render_payload", keep)
    target = _unix(name="box")

    async with _piped(UnixHost, tmp_path) as runner:

        class _Lab:
            hosts: ClassVar = {"hyp": runner}

        target._lab = _Lab()  # type: ignore[assignment]
        power = _CommandPowerController(
            CommandPowerConfig(on_cmd="virsh start {name}", off_cmd="true", controller="hyp")
        )
        result = await power.on(target)

    assert result.status is Status.Success, result.msg
    assert "started" in result.msg
    assert _owned_of(frames, "virsh start box") == [True]
    assert any("\\eval 'virsh start box'" in p for p in payloads)


def test_the_scans_keep_their_backslashed_grep():
    """They stay as a net for the paths the wrapper skips: custom frames, overrides not opted in."""
    for scan in (ps_scan_command("p"), SWEEP_SCAN, SWEEP_COMMAND):
        assert "\\grep" in scan


@pytest.mark.asyncio
async def test_users_commands_stay_unowned(piped, frames):
    host, _conn = piped
    product = ShellProduct(
        artifact=Path("x/app.bin"),
        name="app",
        install_cmd="echo i",
        uninstall_cmd="echo u",
        check_cmd="echo c",
    )
    assert (await product.install(host)).is_ok
    assert (await product.uninstall(host)).is_ok
    assert await product.is_installed(host)

    lab = Lab(name="t")
    lab.hosts[host.id] = host
    ran = await OttoContext(lab=lab).run_on_all_hosts("echo all")
    assert isinstance(ran[host.id], Results)

    assert (await session_login(host, who="x", timeout=5)).state == "supported"

    for cmd in ("echo i", "echo u", "echo c", "echo all", "true"):
        assert _owned_of(frames, cmd) == [False], cmd
