"""nc's scripts: each the product's text, answered from the world and the double's listeners."""

import pytest

from ._files import ROOT
from ._ledger import Ledger
from ._record import Recorder
from ._shell import Shell, load_scripts, recognise
from .scenarios_ssh import build_world
from .scripts_nc import SCRIPTS_NC, TOOL_FAILED, ensure_registered
from .su_model import run_inner


def _shell_with(tools: set[str], monkeypatch, user: str = "alice") -> tuple[Shell, Ledger, object]:
    """A shell as *user* on a world whose tools are *tools*, with an nc double in place."""
    from . import double_nc

    load_scripts()
    ensure_registered()
    world = build_world("base")
    world.tools = frozenset(tools)
    ledger = Ledger()
    recorder = Recorder(ledger)
    double = double_nc.NcDouble(world, recorder, ledger)
    monkeypatch.setattr(double_nc, "_CURRENT", double)
    from ._record import register_steps

    register_steps(*double_nc.STEPS)
    return Shell(world, recorder, ledger, user=user, channel="c1.ch1"), ledger, double


def _hold(double, port: int) -> None:
    """A listener holds *port* (its shell is not driven here)."""
    from .double_nc import Listener

    double.listeners[port] = Listener(None, port, "/tmp/x")  # type: ignore[arg-type]


def _which(text: str) -> str:
    found = recognise(text)
    assert found is not None, text
    assert found[0] in SCRIPTS_NC, text
    return found[0].apply.__name__.lstrip("_")


# --- the strategy probe ---


@pytest.mark.parametrize(
    ("tools", "says"),
    [
        ({"ss", "netstat", "python3"}, "ss ss"),
        ({"netstat"}, "netstat netstat"),
        ({"python3"}, "python proc"),
        (set(), "proc proc"),
    ],
)
def test_the_presence_probe_names_the_first_rung_whose_tool_is_there(monkeypatch, tools, says):
    from otto.host.transfer.nc_scripts import presence_probe

    shell, ledger, _double = _shell_with(tools, monkeypatch)
    assert _which(presence_probe()) == "presence"
    assert run_inner(shell, presence_probe()) == (f"{says}\n", 0)
    assert not ledger.faults


# --- one test per port script ---


def test_the_ss_port_scan_skips_held_and_reserved_ports(monkeypatch):
    from otto.host.transfer.nc_scripts import ss_port_script

    shell, _ledger, double = _shell_with({"ss"}, monkeypatch)
    _hold(double, 9000)
    script = ss_port_script(base_port=9000, reserved="9001 9003")
    assert _which(script) == "ss_port"
    assert run_inner(shell, script) == ("9002\n", 0)
    assert run_inner(shell, ss_port_script(base_port=9000, reserved="")) == ("9001\n", 0)


def test_the_ss_port_scan_without_ss_prints_the_sentinel(monkeypatch):
    from otto.host.transfer.nc_scripts import ss_port_script

    shell, _ledger, _double = _shell_with(set(), monkeypatch)
    assert run_inner(shell, ss_port_script(base_port=9000, reserved="")) == (f"{TOOL_FAILED}\n", 3)


def test_the_netstat_port_scan_skips_held_and_reserved_ports(monkeypatch):
    from otto.host.transfer.nc_scripts import netstat_port_script

    shell, _ledger, double = _shell_with({"netstat"}, monkeypatch)
    _hold(double, 9100)
    script = netstat_port_script(base_port=9100, reserved="9101")
    assert _which(script) == "netstat_port"
    assert run_inner(shell, script) == ("9102\n", 0)


def test_the_proc_port_scan_on_a_world_without_proc_prints_the_sentinel(monkeypatch):
    from otto.host.transfer.nc_scripts import proc_port_script

    shell, _ledger, _double = _shell_with(set(), monkeypatch)
    script = proc_port_script(base_port=9000, reserved="")
    assert _which(script) == "proc_port"
    assert run_inner(shell, script) == (f"{TOOL_FAILED}\n", 3)


@pytest.mark.parametrize("exe", ["python", "python3"])
def test_the_python_port_rung_prints_a_free_port_or_exits_127(monkeypatch, exe):
    from otto.host.transfer.nc_scripts import python_port_command

    shell, _ledger, _double = _shell_with({exe}, monkeypatch)
    assert _which(python_port_command(exe)) == "python_port"
    assert run_inner(shell, python_port_command(exe)) == ("32768\n", 0)
    shell.world.tools = frozenset()
    assert run_inner(shell, python_port_command(exe)) == ("", 127)


# --- one test per listener script ---


@pytest.mark.parametrize(
    ("builder", "tool", "name"),
    [
        ("ss_listener_script", "ss", "ss_listener"),
        ("netstat_listener_script", "netstat", "netstat_listener"),
    ],
)
def test_a_listing_tools_count_is_the_listeners_on_the_port(monkeypatch, builder, tool, name):
    from otto.host.transfer import nc_scripts

    shell, _ledger, double = _shell_with({tool}, monkeypatch)
    script = getattr(nc_scripts, builder)(9000)
    assert _which(script) == name
    assert run_inner(shell, script) == ("0\n", 0)
    _hold(double, 9000)
    assert run_inner(shell, script) == ("1\n", 0)
    shell.world.tools = frozenset()
    assert run_inner(shell, script) == (f"{TOOL_FAILED}\n", 3)


def test_the_proc_listener_count_on_a_world_without_proc_prints_the_sentinel(monkeypatch):
    from otto.host.transfer.nc_scripts import proc_listener_script

    shell, _ledger, _double = _shell_with(set(), monkeypatch)
    assert _which(proc_listener_script(9000)) == "proc_listener"
    assert run_inner(shell, proc_listener_script(9000)) == (f"{TOOL_FAILED}\n", 3)


def test_a_proc_tcp_the_world_has_is_a_fault(monkeypatch):
    from otto.host.transfer.nc_scripts import proc_listener_script

    shell, ledger, _double = _shell_with(set(), monkeypatch)
    for directory in ("/proc", "/proc/net"):
        shell.world.files.add(directory, "d", 0, 0, 0o555)
    shell.world.files.add("/proc/net/tcp", "f", 0, 0, 0o444, b"")
    with pytest.raises(Exception, match="not modelled"):
        run_inner(shell, proc_listener_script(9000))
    assert ledger.faults


# --- the listener, the sender and the two stat reads ---


class _Userland:
    def __init__(self, style: str) -> None:
        self.timeout_style = style


def _backend(style: str):
    from otto.host.options import NcOptions
    from otto.host.transfer.nc import NcFileTransfer

    async def never(*_a, **_k):
        raise AssertionError("not reached")

    return NcFileTransfer(
        connections=None,  # type: ignore[arg-type] -- only the command is spelled
        name="box",
        transfer="nc",
        nc_options=NcOptions(),
        get_local_ip=lambda: "10.9.9.1",
        exec_cmd=never,
        userland=_Userland(style),  # type: ignore[arg-type]
    )


PUT_REDIRECT = "< /dev/null > /tmp/file.bin 2>/dev/null"
"""The redirection ``_put_files_nc`` hands ``_listener_command`` for ``/tmp/file.bin``."""


@pytest.mark.parametrize(
    ("style", "name"),
    [("absent", "listen"), ("coreutils", "listen_capped"), ("dash-t", "listen_capped")],
)
def test_the_listener_command_in_each_timeout_style_is_recognised(style, name):
    load_scripts()
    ensure_registered()
    assert _which(_backend(style)._listener_command(9000, PUT_REDIRECT)) == name


def test_a_listener_whose_redirection_is_refused_never_starts(monkeypatch):
    shell, _ledger, double = _shell_with({"nc", "timeout"}, monkeypatch)
    command = _backend("coreutils")._listener_command(9000, "< /dev/null > /root/f 2>/dev/null")
    with shell.read_by("bash"):
        assert run_inner(shell, command) == ("bash: line 1: /root/f: Permission denied\n", 1)
    assert double.listeners == {}


def test_a_listener_with_no_nc_exits_127_and_leaves_its_file_made(monkeypatch):
    shell, _ledger, double = _shell_with({"timeout"}, monkeypatch)
    assert run_inner(shell, _backend("coreutils")._listener_command(9000, PUT_REDIRECT)) == (
        "",
        127,
    )
    assert shell.world.files.stat(ROOT, "/tmp/file.bin").data == b""
    assert double.listeners == {}


def test_a_sender_whose_file_the_user_may_not_read_never_connects(monkeypatch):
    shell, _ledger, double = _shell_with({"nc"}, monkeypatch)
    shell.world.files.add("/tmp/f", "f", 1001, 1001, 0o600, b"x")
    line = "nc 10.9.9.1 40001 < /tmp/f 2>/dev/null"
    assert _which(line) == "send"
    with shell.read_by("bash"):
        assert run_inner(shell, line) == ("bash: line 1: /tmp/f: Permission denied\n", 1)
    assert double.connections == 0


def test_a_sender_with_no_server_to_reach_exits_1(monkeypatch):
    shell, _ledger, _double = _shell_with({"nc"}, monkeypatch)
    shell.world.files.add("/tmp/f", "f", 1000, 1000, 0o600, b"x")
    assert run_inner(shell, "nc 10.9.9.1 40001 < /tmp/f 2>/dev/null") == ("", 1)


def test_the_get_size_is_the_size_and_the_type(monkeypatch):
    from otto.host.transfer.nc import _NC_GET_STAT_FORMAT

    shell, _ledger, _double = _shell_with({"stat"}, monkeypatch)
    shell.world.files.add("/tmp/f", "f", 1001, 1001, 0o600, b"abc")
    shell.world.files.add("/tmp/e", "f", 1001, 1001, 0o600, b"")
    assert _which(f"{_NC_GET_STAT_FORMAT} -- /tmp/f") == "get_size"
    assert run_inner(shell, f"{_NC_GET_STAT_FORMAT} -- /tmp/f") == ("3 regular file\n", 0)
    assert run_inner(shell, f"{_NC_GET_STAT_FORMAT} -- /tmp/e") == ("0 regular empty file\n", 0)
    assert run_inner(shell, f"{_NC_GET_STAT_FORMAT} -- /home/bob/f") == (
        "stat: cannot statx '/home/bob/f': Permission denied\n",
        1,
    )


def test_the_put_size_says_missing_for_what_is_not_there(monkeypatch):
    shell, _ledger, _double = _shell_with({"stat"}, monkeypatch)
    line = "stat -c %s -- /tmp/none 2>/dev/null || echo MISSING"
    assert _which(line) == "put_size"
    assert run_inner(shell, line) == ("MISSING\n", 0)


def test_the_copied_sentinel_is_the_products():
    from otto.host.transfer import nc_scripts

    assert nc_scripts.TOOL_FAILED == TOOL_FAILED


# --- the product's own transfers, through the doubles: each line, in order ---


def nc_scenario(scenario_id: str = "unix-ssh"):
    """*scenario_id* as its builders state it."""
    from .scenarios import scenarios

    return scenarios()[scenario_id]


async def _lines_of(call_id: str) -> list[str]:
    from ._generate import run_call
    from .calls import calls_for

    scenario = nc_scenario()
    by_id = {c.id: c for c in calls_for(scenario)}
    part, _clock = await run_call(
        scenario, by_id[call_id], dry_run=False, backend="nc", by_id=by_id
    )
    assert part["outcome"]["outcome"] == "completed", part["outcome"]
    return [
        _which(step["command"])
        for step in part["outside"]
        if step["step"] == "ran" and recognise(step["command"])[0] in SCRIPTS_NC  # type: ignore[index]
    ]


@pytest.mark.asyncio
async def test_an_nc_put_types_the_probe_the_scan_the_listener_the_count_and_the_size():
    lines = await _lines_of("put")
    # Steps are kept per channel: the listener's channel first, then the control channel.
    assert lines == ["presence", "ss_port", "listen_capped", "ss_listener", "put_size"]


@pytest.mark.asyncio
async def test_an_nc_get_types_the_probe_the_size_and_the_sender():
    assert await _lines_of("get") == ["presence", "get_size", "send"]


def test_every_recogniser_is_pinned_by_a_test_here():
    names = {s.apply.__name__.lstrip("_") for s in SCRIPTS_NC}
    pinned = {
        "presence",
        "ss_port",
        "netstat_port",
        "proc_port",
        "python_port",
        "ss_listener",
        "netstat_listener",
        "proc_listener",
        "listen",
        "listen_capped",
        "send",
        "get_size",
        "put_size",
    }
    assert names == pinned
