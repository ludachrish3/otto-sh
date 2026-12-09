"""The telnet double: a login dialogue, a console found through its server, a device."""

import asyncio

import pytest

from ._generate import run_call
from ._install import installed
from ._ledger import Ledger
from ._outcome import COMPLETED, REFUSED
from ._record import Recorder
from .calls import Call, calls_for
from .double_telnet import login_prompt
from .scenarios import scenarios
from .scenarios_line import (
    CONSOLE_PORT,
    CONSOLE_SERVER_ADDRESS,
    DEVICE,
    DEVICE_BASELINE,
    LOGIN,
    TELNET_PORT,
    build_console_host,
    build_console_world,
    build_telnet_world,
)


async def _run_id(host, scenario, kind):
    return await host.run("id -un")


def _steps(recorder: Recorder, name: str) -> list[dict]:
    return [s for s in recorder.outside if s["step"] == name]


async def _connect(password: str) -> tuple[Recorder, Ledger, str]:
    """A real ``TelnetClient`` logging in as the login with *password*, through the double."""
    from otto.host.options import TelnetOptions
    from otto.host.telnet import TelnetClient

    world = build_telnet_world("base")
    ledger = Ledger()
    recorder = Recorder(ledger)
    recorder.name_secret(world.passwords[(LOGIN, "telnet")], LOGIN)
    recorder.name_secret("not-alices-6t1k", "wrong")
    with installed(world, recorder, ledger):
        client = TelnetClient(
            host="10.9.9.10",
            user=LOGIN,
            password=password,
            options=TelnetOptions(port=TELNET_PORT),
        )
        await client.connect()
        tail = ""
        if password != world.passwords[(LOGIN, "telnet")]:
            tail = (await client.reader.readuntil(login_prompt(world).encode())).decode()
        await client.close()
        await asyncio.sleep(0)  # the client's reader ends on the turn after its close
    return recorder, ledger, tail


@pytest.mark.asyncio
async def test_a_telnet_login_with_the_right_password_reaches_a_shell_as_the_account():
    world = build_telnet_world("base")
    recorder, ledger, _tail = await _connect(world.passwords[(LOGIN, "telnet")])
    assert ledger.faults == []
    assert _steps(recorder, "line-login") == [
        {"step": "line-login", "channel": "t1", "account": LOGIN, "credential": LOGIN}
    ]
    assert _steps(recorder, "line-login-refused") == []


@pytest.mark.asyncio
async def test_a_telnet_login_with_a_wrong_password_is_refused_and_asked_again():
    recorder, ledger, tail = await _connect("not-alices-6t1k")
    assert ledger.faults == []
    assert _steps(recorder, "line-login") == []
    assert _steps(recorder, "line-login-refused") == [
        {"step": "line-login-refused", "channel": "t1", "account": LOGIN, "credential": "wrong"}
    ]
    assert tail.endswith("\r\nLogin incorrect\r\n" + login_prompt(build_telnet_world("base")))


def test_the_console_server_is_the_scenarios_own_host_and_settles_at_once():
    host = build_console_host(build_console_world("base"), "base", None)
    endpoint = host.console_endpoint()
    assert (endpoint.server_ip, endpoint.hop) == ("10.9.9.20", None)
    assert host.console_options.settle == 0.0


@pytest.mark.asyncio
async def test_a_console_host_dials_its_server_and_logs_in_on_the_line():
    scenario = scenarios()["unix-console"]
    call = Call("probe", "run", None, "baseline", "", _run_id)
    part, _clock = await run_call(scenario, call, dry_run=False)
    assert part["outcome"]["outcome"] == COMPLETED, part["outcome"]
    connects = [s for s in part["outside"] if s["step"] == "line-connect"]
    assert connects == [
        {
            "step": "line-connect",
            "channel": "t1",
            "host": "10.9.9.20",
            "port": CONSOLE_PORT,
            "line": "getty",
        }
    ]
    assert {"step": "line-logout", "channel": "t1", "account": LOGIN} in part["cleanup"]


@pytest.mark.asyncio
@pytest.mark.parametrize("dry_run", [False, True])
async def test_an_embedded_host_refuses_a_named_user_with_nothing_asked(dry_run):
    scenario = scenarios()["embedded-telnet"]
    call = next(c for c in calls_for(scenario) if c.id == "run-user-named-user")
    part, _clock = await run_call(scenario, call, dry_run=dry_run)
    assert part["outcome"]["outcome"] == REFUSED
    assert part["outcome"]["error"]["type"] == "UnsupportedOptionError"
    assert part["outside"] == []
    assert part["cleanup"] == []


@pytest.mark.asyncio
async def test_an_open_option_the_double_does_not_model_is_a_fault():
    ledger = await _open_faults(
        build_telnet_world("base"), [{"port": TELNET_PORT, "term": "vt100"}]
    )
    assert len(ledger.faults) == 1
    assert "term" in ledger.faults[0]


async def _open_faults(world, opens: list[dict]) -> Ledger:
    """Open each of *opens* through the double; the last must be a fault."""
    import telnetlib3

    from ._ledger import HarnessFault

    ledger = Ledger()
    with installed(world, Recorder(ledger), ledger):
        for kwargs in opens[:-1]:
            await telnetlib3.open_connection(kwargs.pop("host", "10.9.9.10"), **kwargs)
        with pytest.raises(HarnessFault):
            await telnetlib3.open_connection(opens[-1].pop("host", "10.9.9.10"), **opens[-1])
    return ledger


@pytest.mark.asyncio
async def test_a_port_the_world_does_not_list_is_a_fault():
    ledger = await _open_faults(build_telnet_world("base"), [{"port": CONSOLE_PORT}])
    assert ledger.faults == [f"telnet: nothing listens on port {CONSOLE_PORT} in this world"]


@pytest.mark.asyncio
async def test_a_second_client_on_a_single_client_line_is_a_fault():
    from otto.host.nvt import nvt_client_factory

    factory = nvt_client_factory()
    opens = [
        {"host": CONSOLE_SERVER_ADDRESS, "port": CONSOLE_PORT, "client_factory": factory}
        for _ in range(2)
    ]
    ledger = await _open_faults(build_console_world("base"), opens)
    assert ledger.faults == [f"telnet: a second client on single-client port {CONSOLE_PORT}"]


@pytest.mark.asyncio
async def test_an_open_of_another_address_is_a_fault():
    # The console's getty is dialled at its server's address; the host's own is not it.
    opens = [{"host": build_console_world("base").address, "port": CONSOLE_PORT}]
    ledger = await _open_faults(build_console_world("base"), opens)
    wanted = f"not the line's address {CONSOLE_SERVER_ADDRESS!r}"
    assert ledger.faults == [f"telnet: an open of '10.9.9.11':{CONSOLE_PORT}, {wanted}"]


@pytest.mark.asyncio
async def test_a_telnet_only_password_is_refused_on_the_console():
    from otto.host.console import ConsoleClient
    from otto.host.options import ConsoleOptions

    world = build_console_world("base")
    telnet_password = "alice-tn-only-3x7b"
    world.passwords[(LOGIN, "telnet")] = telnet_password
    ledger = Ledger()
    recorder = Recorder(ledger)
    recorder.name_secret(telnet_password, "alice@telnet")
    with installed(world, recorder, ledger):
        client = ConsoleClient(
            host="10.9.9.20",
            port=CONSOLE_PORT,
            user=LOGIN,
            password=telnet_password,
            options=ConsoleOptions(
                server="cs",
                port=CONSOLE_PORT,
                login_prompt="login: ?$",
                password_prompt="[Pp]assword: ?$",
                logout=False,
                settle=0.0,
            ),
        )
        await client.connect()
        await client.close()
    assert ledger.faults == []
    assert _steps(recorder, "line-login") == []
    assert _steps(recorder, "line-login-refused") == [
        {
            "step": "line-login-refused",
            "channel": "t1",
            "account": LOGIN,
            "credential": "alice@telnet",
        }
    ]


async def _device_baseline(host, scenario, kind):
    return await host.run(DEVICE_BASELINE)


@pytest.mark.asyncio
async def test_the_embedded_baseline_runs_as_the_device_shell_and_names_no_account():
    import json

    scenario = scenarios()["embedded-telnet"]
    call = Call("probe", "run", None, "baseline", "", _device_baseline)
    part, _clock = await run_call(scenario, call, dry_run=False)
    assert part["outcome"]["outcome"] == COMPLETED, part["outcome"]
    [command] = part["outcome"]["commands"]
    assert command["output"] == "agrees", command
    assert (command["ran_as"], command["output"]) == (DEVICE.identity, "agrees")
    text = json.dumps(part)
    for name in ("root", "alice", "bob"):
        assert name not in text


async def _device_unknown(host, scenario, kind):
    return await host.run("kernel uptime")


@pytest.mark.asyncio
async def test_a_device_command_the_world_does_not_list_is_a_fault():
    scenario = scenarios()["embedded-telnet"]
    call = Call("probe", "run", None, "baseline", "", _device_unknown)
    part, _clock = await run_call(scenario, call, dry_run=False)
    assert part["outcome"]["outcome"] == "harness-fault"
    assert part["outcome"]["faults"][0] == "device t1: no device command 'kernel uptime'"


def test_a_password_never_named_has_one_fixed_label():
    recorder = Recorder(Ledger())
    recorder.name_secret("alice-pw-4r8w", LOGIN)
    assert recorder.credential_of("never-seen-1q2w") == "unnamed"
    assert recorder.credential_of("another-unseen-3e4r") == "unnamed"


@pytest.mark.asyncio
async def test_end_of_input_at_an_empty_console_login_prompt_gives_a_fresh_prompt():
    import telnetlib3

    from otto.host.nvt import nvt_client_factory

    world = build_console_world("base")
    ledger = Ledger()
    recorder = Recorder(ledger)
    with installed(world, recorder, ledger):
        reader, writer = await telnetlib3.open_connection(
            CONSOLE_SERVER_ADDRESS,
            port=CONSOLE_PORT,
            encoding=False,
            client_factory=nvt_client_factory(),
        )
        await reader.readuntil(login_prompt(world).encode())
        writer.write(b"\x04")
        fresh = await reader.readuntil(login_prompt(world).encode())
        writer.close()
    assert fresh == b"\r\n" + login_prompt(world).encode()
    assert ledger.faults == []
    assert len(_steps(recorder, "line-login-prompt")) == 2
    assert _steps(recorder, "line-login") == []


@pytest.mark.asyncio
async def test_a_console_close_after_the_shell_exited_returns_at_the_fresh_prompt():
    import asyncio

    from otto.host.console import ConsoleClient
    from otto.host.options import ConsoleOptions

    world = build_console_world("base")
    options = ConsoleOptions(
        server="cs",
        port=CONSOLE_PORT,
        login_prompt="login: ?$",
        password_prompt="[Pp]assword: ?$",
        settle=0.0,
    )
    ledger = Ledger()
    recorder = Recorder(ledger)
    with installed(world, recorder, ledger):
        client = ConsoleClient(
            host="10.9.9.20",
            port=CONSOLE_PORT,
            user=LOGIN,
            password=world.passwords[(LOGIN, "console")],
            options=options,
        )
        await client.connect()
        client._write(b"exit\r")
        loop = asyncio.get_running_loop()
        started = loop.time()
        await client.close()
        took = loop.time() - started
    assert ledger.faults == []
    assert _steps(recorder, "line-logout") == [
        {"step": "line-logout", "channel": "t1", "account": LOGIN}
    ]
    # the greeting, the nudge's reprint, the getty after `exit`, the fresh one after Ctrl-D
    assert len(_steps(recorder, "line-login-prompt")) == 4
    assert took < options.login_timeout


@pytest.mark.asyncio
async def test_a_device_world_program_named_like_an_fs_line_is_shadowed_and_a_fault():
    import dataclasses

    from ._world import APP_PROGRAM_FACTS

    scenario = scenarios()["embedded-telnet"]
    build = scenario.build_world

    def shadowed_world(variant):
        world = build(variant)
        return dataclasses.replace(
            world, programs={**world.programs, "fs rm /lfs/x": APP_PROGRAM_FACTS}
        )

    shadowed = dataclasses.replace(scenario, build_world=shadowed_world)
    call = Call("probe", "run", None, "baseline", "", _run_id)
    part, _clock = await run_call(shadowed, call, dry_run=False)
    assert part["outcome"]["outcome"] == "harness-fault"
    assert (
        "the world's program 'fs rm /lfs/x' is shadowed by the script"
        in (part["outcome"]["faults"][0])
    )
