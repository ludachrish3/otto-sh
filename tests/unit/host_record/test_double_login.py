"""``login``: the bridge reads a scripted keyboard and writes a recorded screen, as whom."""

import os

import pytest

from ._generate import run_call
from ._outcome import COMPLETED, DECLINED, FAILED_AFTER_ATTEMPT, REFUSED
from .calls import Call
from .calls_command import COMMAND
from .calls_login import calls, seen
from .double_login import NOT_A_TTY, Key, keyboard
from .scenarios import scenarios
from .scenarios_line import DEVICE, DEVICE_BASELINE, LOGIN, OWN, build_telnet_world
from .scenarios_ssh import CHAIN


def _call(scenario_id: str, call_id: str) -> Call:
    return next(c for c in calls(scenarios()[scenario_id]) if c.id == call_id)


async def _part(scenario_id: str, call: Call, *, dry_run: bool = False) -> dict:
    return (await _part_and_clock(scenario_id, call, dry_run=dry_run))[0]


async def _part_and_clock(scenario_id: str, call: Call, *, dry_run: bool = False):
    scenario = scenarios()[scenario_id]
    kind = scenario.kind(call.kind) if call.kind is not None else None
    variant = kind.variant if kind is not None else "base"
    backend = scenario.backends[0] if scenario.backends else None
    return await run_call(scenario, call, dry_run=dry_run, variant=variant, backend=backend)


def _steps(part: dict, name: str, channel: str | None = None) -> list[dict]:
    return [
        s
        for s in part["outside"]
        if s["step"] == name and (channel is None or s["channel"] == channel)
    ]


def _terminal(part: dict) -> list[tuple[str, str]]:
    """The person's side, in order: what they typed and when their input ended."""
    return [
        (s["step"], s.get("line", ""))
        for s in part["outside"]
        if s["step"] in ("terminal-typed", "terminal-end-of-input")
    ]


@pytest.mark.asyncio
async def test_login_with_no_user_types_at_the_shell_of_the_login():
    part = await _part("unix-telnet", _call("unix-telnet", "login"))
    assert _terminal(part) == [("terminal-typed", COMMAND), ("terminal-end-of-input", "")]
    ran = _steps(part, "ran", "t1")
    assert [(s["line"], s["as"]) for s in ran] == [(COMMAND, LOGIN)]
    assert {"answer": NOT_A_TTY, "note": "terminal-leg-skipped"}.items() <= part["internal"][
        0
    ].items()
    assert part["outcome"]["outcome"] == COMPLETED
    assert part["outcome"]["commands"][0]["ran_as"] == LOGIN
    assert part["outcome"]["commands"][0]["output"] == "agrees"


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario_id", ["unix-telnet", "unix-console"])
async def test_login_user_per_kind_lands_on_the_login_and_refuses_a_direct_login_of_another(
    scenario_id,
):
    landed = await _part(scenario_id, _call(scenario_id, "login-user-login"))
    assert [s["as"] for s in _steps(landed, "ran")] == [LOGIN]
    assert landed["outcome"]["outcome"] == COMPLETED
    refused = await _part(scenario_id, _call(scenario_id, "login-user-own-credential"))
    assert refused["outcome"]["outcome"] == REFUSED
    assert refused["outcome"]["error"]["type"] == "LoginProxyError"
    assert f"resolves to a direct login of {OWN!r}" in refused["outcome"]["error"]["message"]
    assert _terminal(refused) == []


@pytest.mark.asyncio
async def test_login_inside_as_user_with_no_user_lands_on_the_login_not_the_block():
    part = await _part("unix-telnet", _call("unix-telnet", "login-in-as-user-own-credential"))
    assert [s["as"] for s in _steps(part, "ran") if s.get("line") == COMMAND] == [LOGIN]
    assert part["outcome"]["outcome"] == COMPLETED
    assert part["outcome"]["commands"][0]["ran_as"] == LOGIN


@pytest.mark.asyncio
async def test_a_dry_run_login_bridges_nothing():
    part = await _part("unix-telnet", _call("unix-telnet", "login"), dry_run=True)
    assert part["outside"] == []
    assert part["outcome"] == {"outcome": DECLINED}


def _typing(*keys: Key, end_after: str):
    async def recipe(host, scenario, kind):
        with keyboard(*keys, end_after=end_after):
            await host.login()
        return seen(keys[-1].text)

    return recipe


@pytest.mark.asyncio
async def test_a_password_prompt_otto_has_no_answer_for_reaches_the_person_who_answers():
    own_password = build_telnet_world("base").passwords[(OWN, "su")]
    keys = (Key(f"su - {OWN}"), Key(own_password, after="Password: "), Key("id -un"))
    call = Call("x", "login", None, "baseline", "", _typing(*keys, end_after="\n"))
    part = await _part("unix-telnet", call)
    shown = "".join(s["text"] for s in _steps(part, "terminal-shown"))
    assert "Password: " in shown
    assert _terminal(part) == [
        ("terminal-typed", f"su - {OWN}"),
        ("terminal-typed", f"<cred:{OWN}>"),
        ("terminal-typed", "id -un"),
        ("terminal-end-of-input", ""),
    ]
    assert [s["credential"] for s in _steps(part, "prompt-answered")] == [OWN]
    assert [s["as"] for s in _steps(part, "ran")] == [OWN]
    assert own_password not in repr(part)


@pytest.mark.asyncio
async def test_a_password_prompt_otto_has_no_answer_for_reaches_the_person_at_end_of_input():
    call = Call(
        "x", "login", None, "baseline", "", _typing(Key(f"su - {OWN}"), end_after="Password: ")
    )
    part = await _part("unix-telnet", call)
    assert _steps(part, "prompt", "t1")[0]["prompt"] == "Password: "
    assert "Password: " in "".join(s["text"] for s in _steps(part, "terminal-shown"))
    assert _terminal(part) == [("terminal-typed", f"su - {OWN}"), ("terminal-end-of-input", "")]
    assert _steps(part, "prompt-answered") == []
    assert _steps(part, "switched") == []


@pytest.mark.asyncio
async def test_descriptors_0_and_1_and_the_bridge_modules_names_are_untouched():
    from otto.host import interact

    before = [os.fstat(fd) for fd in (0, 1)]
    names = (interact.os, interact.sys)
    await _part("unix-telnet", _call("unix-telnet", "login"))
    after = [os.fstat(fd) for fd in (0, 1)]
    assert [(s.st_dev, s.st_ino, s.st_mode) for s in before] == [
        (s.st_dev, s.st_ino, s.st_mode) for s in after
    ]
    assert (interact.os, interact.sys) == names
    assert interact.os is os


@pytest.mark.asyncio
async def test_an_unmodelled_os_name_of_the_bridge_is_a_fault():
    async def recipe(host, scenario, kind):
        from otto.host import interact

        return interact.os.getpid()

    part = await _part("unix-telnet", Call("x", "login", None, "baseline", "", recipe))
    assert part["outcome"]["faults"] == ["terminal: os.getpid is not modelled"]


@pytest.mark.asyncio
async def test_the_custom_proxy_is_handed_alices_password_by_the_session_and_none_by_the_bridge():
    from . import calls_command

    scenario = scenarios()["unix-ssh-custom-proxy"]
    run = next(c for c in calls_command.calls(scenario) if c.id == "run-user-chain")
    session = await _part("unix-ssh-custom-proxy", run)
    bridge = await _part(
        "unix-ssh-custom-proxy", _call("unix-ssh-custom-proxy", "login-user-chain")
    )

    def handed(part):
        return [
            (n["via"], n["credential"]) for n in part["internal"] if n["note"] == "proxy-handed"
        ]

    assert handed(session) == [(LOGIN, LOGIN)]
    assert handed(bridge) == [(LOGIN, None)]
    assert bridge["outcome"]["outcome"] == FAILED_AFTER_ATTEMPT
    assert bridge["outcome"]["error"]["type"] == "LoginProxyError"
    assert _steps(bridge, "prompt-answered") == []


@pytest.mark.asyncio
async def test_login_user_chain_over_ssh_lands_on_the_chain_user():
    part = await _part("unix-ssh", _call("unix-ssh", "login-user-chain"))
    assert [s["as"] for s in _steps(part, "ran")] == [CHAIN]
    assert part["outcome"]["outcome"] == COMPLETED


def test_every_kind_of_host_gets_the_login_recipes_whatever_otto_does_with_them():
    has = {sid for sid, scenario in scenarios().items() if calls(scenario)}
    assert has == set(scenarios())
    ids = [c.id for c in calls(scenarios()["unix-telnet"]) if c.not_made is None]
    assert ids == [
        "login",
        "login-exit",
        "login-user-login",
        "login-user-own-credential",
        "login-in-as-user-own-credential",
    ]


@pytest.mark.asyncio
async def test_the_real_descriptor_0_is_never_read_or_selected_and_no_thread_is_waited_on(
    monkeypatch,
):
    import select

    touched = []
    real_select, real_read = select.select, os.read

    def spy_select(rlist, *rest):
        if 0 in rlist:
            touched.append("select")
        return real_select(rlist, *rest)

    def spy_read(fd, size):
        if fd == 0:
            touched.append("read")
        return real_read(fd, size)

    monkeypatch.setattr(select, "select", spy_select)
    monkeypatch.setattr(os, "read", spy_read)
    part, _clock = await _part_and_clock("unix-telnet", _call("unix-telnet", "login"))
    assert touched == []
    assert [n["note"] for n in part["internal"]] == [
        "terminal-leg-skipped",
        "stdin-reader-stood-in",
    ]


@pytest.mark.asyncio
async def test_a_hooked_bridge_hands_the_terminal_back_with_echo_on():
    from otto.host.command_frame import BashFrame

    part = await _part("unix-ssh-setup-hook", _call("unix-ssh-setup-hook", "login"))
    restored = _steps(part, "terminal-restored")
    assert [s["command"] for s in restored] == [BashFrame().restore_interactive()] * 2


@pytest.mark.asyncio
async def test_the_ssh_terminal_is_opened_at_the_scripted_terminals_size():
    from otto._terminal import _LOGIN_FALLBACK

    from .double_login import TERMINAL_SIZE

    assert tuple(_LOGIN_FALLBACK) == TERMINAL_SIZE
    part = await _part("unix-ssh", _call("unix-ssh", "login"))
    opened = [s for s in _steps(part, "channel-open") if s.get("terminal")]
    assert [s["term_size"] for s in opened] == [list(TERMINAL_SIZE)]


def _exit_typed(part: dict) -> list[str]:
    """Who the shell model was when it took the person's ``exit``: the typed line's own step."""
    return [s["as"] for s in _steps(part, "typed") if s.get("line") == "exit"]


@pytest.mark.asyncio
async def test_exit_over_ssh_ends_the_channel_from_the_far_side_and_the_bridge_with_it():
    part = await _part("unix-ssh", _call("unix-ssh", "login-exit"))
    assert _exit_typed(part) == [LOGIN]
    assert _terminal(part) == [("terminal-typed", COMMAND), ("terminal-typed", "exit")]
    # input never ended, yet login returned: the bridge returned because the far side ended
    # the channel (`channel-exit`, status 0); otto closed no channel, only the connection.
    # Not assertable here: the status run_ssh_login returns, which login() discards.
    assert [s["status"] for s in _steps(part, "channel-exit")] == [0]
    assert _steps(part, "channel-close") == []
    assert [s["step"] for s in part["cleanup"]] == ["ssh-close"]
    assert part["outcome"]["outcome"] == COMPLETED
    assert part["outcome"]["commands"][0]["ran_as"] == LOGIN


@pytest.mark.asyncio
async def test_exit_over_telnet_makes_telnetd_hang_up_and_the_bridge_returns():
    part = await _part("unix-telnet", _call("unix-telnet", "login-exit"))
    assert _exit_typed(part) == [LOGIN]
    assert _terminal(part) == [("terminal-typed", COMMAND), ("terminal-typed", "exit")]
    assert [s["account"] for s in _steps(part, "line-logout")] == [LOGIN]
    assert _steps(part, "line-close") == []  # the far end hung up; otto closed nothing
    assert part["outcome"]["outcome"] == COMPLETED


@pytest.mark.asyncio
async def test_exit_on_a_console_returns_to_getty_and_the_person_ends_input_at_login():
    part = await _part("unix-console", _call("unix-console", "login-exit"))
    assert _exit_typed(part) == [LOGIN]
    assert [s["account"] for s in _steps(part, "line-logout")] == [LOGIN]
    shown = [s["text"] for s in _steps(part, "terminal-shown")]
    assert shown[-1].endswith("login: ")
    assert _terminal(part) == [
        ("terminal-typed", COMMAND),
        ("terminal-typed", "exit"),
        ("terminal-end-of-input", ""),
    ]
    assert part["outcome"]["outcome"] == COMPLETED


def test_a_key_waiting_for_text_that_never_comes_is_a_fault_naming_the_text():
    """The loop stalls (the virtual clock's fault); unwinding it, the terminal names what the
    person was still waiting for. A loop of its own, so the stall cannot escape the runner's."""
    import asyncio

    from ._install import installed
    from ._ledger import HarnessFault, Ledger
    from ._record import Recorder

    scenario = scenarios()["unix-telnet"]
    world = scenario.build_world("base")
    ledger = Ledger()
    recorder = Recorder(ledger)

    async def login() -> None:
        with installed(world, recorder, ledger):
            host = scenario.build_host(world, "base", None)
            with keyboard(Key(COMMAND), Key("exit", after="NEVER-SHOWN")):
                await host.login()

    loop = asyncio.new_event_loop()
    try:
        task = loop.create_task(login())
        with pytest.raises(HarnessFault, match="would wait forever"):
            loop.run_until_complete(task)
        task.cancel()
        loop.run_until_complete(asyncio.gather(task, return_exceptions=True))
    finally:
        loop.close()
    assert "terminal: 'exit' was never typed: the screen never showed 'NEVER-SHOWN'" in (
        ledger.faults
    )


@pytest.mark.asyncio
async def test_exit_after_a_hop_is_typed_again_at_the_logins_prompt_and_ends_the_session():
    """On ``unix-ssh-proxied-login`` the login lands through a hop (carol via alice): the
    first ``exit`` is taken as carol and returns to alice, whose prompt the person sees
    and types ``exit`` at again, which ends the session."""
    from ._shell import default_prompt

    scenario = scenarios()["unix-ssh-proxied-login"]
    world = scenario.build_world("base")
    login_prompt = default_prompt(world, LOGIN, world.accounts[LOGIN].home)
    part = await _part("unix-ssh-proxied-login", _call("unix-ssh-proxied-login", "login-exit"))
    assert [s["as"] for s in _steps(part, "ran") if s.get("line") == COMMAND] == ["carol"]
    assert _exit_typed(part) == ["carol", LOGIN]
    assert [(s["left"], s["to"]) for s in _steps(part, "returned")] == [("carol", LOGIN)]
    shown = "".join(s["text"] for s in _steps(part, "terminal-shown"))
    assert login_prompt in shown
    assert [s["status"] for s in _steps(part, "channel-exit")] == [0]
    assert part["outcome"]["outcome"] == COMPLETED
    assert [c["output"] for c in part["outcome"]["commands"]] == ["agrees"] * 3


@pytest.mark.asyncio
async def test_a_login_on_a_device_types_at_its_shell_once_it_was_handed_over():
    """Nothing greets the person before the line that hands the shell over, and ``exit``, which
    the device does not know, leaves them at its prompt until they end input."""
    part = await _part("embedded-telnet", _call("embedded-telnet", "login-exit"))
    assert [s["step"] for s in part["outside"] if s["channel"] == "t1"] == [
        "line-connect",
        "terminal-restored",
        "ran",
        "ran",
        "line-close",
    ]
    assert [s["text"] for s in _steps(part, "terminal-shown")] == [
        "\r\nuart:~$ ",
        "\r\nZephyr version 3.7.0\r\nuart:~$ ",
        "\r\nexit: command not found\r\nuart:~$ ",
    ]
    assert _terminal(part) == [
        ("terminal-typed", DEVICE_BASELINE),
        ("terminal-typed", "exit"),
        ("terminal-end-of-input", ""),
    ]
    assert part["outcome"]["outcome"] == COMPLETED
    rows = [(c["command"], c["ran_as"], c["output"]) for c in part["outcome"]["commands"]]
    assert rows == [(line, DEVICE.identity, "agrees") for line in (DEVICE_BASELINE, "exit")]


@pytest.mark.asyncio
async def test_a_login_as_a_user_on_a_device_is_refused_before_it_connects():
    part = await _part("embedded-telnet", _call("embedded-telnet", "login-user-named-user"))
    assert part["outside"] == []
    assert part["outcome"]["outcome"] == REFUSED
    assert "user= is not supported on this host" in part["outcome"]["error"]["message"]


@pytest.mark.asyncio
async def test_login_exit_records_the_products_own_refusal():
    part = await _part("container-on-local", _call("container-on-local", "login-exit"))
    assert part["outcome"] == {
        "outcome": REFUSED,
        "error": {
            "type": "NotImplementedError",
            "message": (
                "DockerContainerHost.login() requires an SSH-based parent host; "
                "got parent of type LocalHost."
            ),
        },
    }


@pytest.mark.asyncio
async def test_login_exit_in_a_container_over_ssh_leaves_the_containers_shell():
    part = await _part("container-on-unix-ssh", _call("container-on-unix-ssh", "login-exit"))
    assert part["outcome"]["outcome"] == COMPLETED
    rows = {c["command"]: c for c in part["outcome"]["commands"]}
    assert (rows["exit"]["ran_as"], rows["exit"]["cwd"]) == ("app", "/srv")
    assert [c["output"] for c in part["outcome"]["commands"]] == ["agrees", "agrees"]
    assert [s["status"] for s in _steps(part, "channel-exit")] == [0]


@pytest.mark.asyncio
async def test_exit_after_a_failed_line_ends_the_channel_with_that_lines_status():
    """bash(1): ``exit`` with no argument exits with the status of the last command."""
    from .double_login import AT_PROMPT

    async def recipe(host, scenario, kind):
        keys = (Key("false", after=AT_PROMPT), Key("exit", after=AT_PROMPT))
        with keyboard(*keys, end_after=None):
            await host.login()
        return seen("false", "exit")

    part = await _part("unix-ssh", Call("x", "login", None, "baseline", "", recipe))
    assert [s["status"] for s in _steps(part, "channel-exit")] == [1]
    assert part["outcome"]["outcome"] == COMPLETED


class _FakeShell:
    """Only what the keyboard reads of a shell: whether it is interactive, and its prompt."""

    def __init__(self, prompt):
        self.interactive = True
        self.prompt = prompt


def _waiting_terminal(*shells):
    import asyncio

    from ._ledger import Ledger
    from ._record import Recorder, register_steps
    from .double_login import AT_PROMPT, STEPS, Terminal

    register_steps(*STEPS)
    recorder = Recorder(Ledger())
    recorder.shells = list(shells)
    terminal = Terminal(recorder, recorder.ledger)
    terminal.type_lines((Key("id -un", after=AT_PROMPT),), end_after=None)
    terminal.started = True
    terminal._queue = asyncio.Queue()
    return terminal


@pytest.mark.asyncio
async def test_a_key_is_withheld_until_the_bridge_shows_its_prompt_not_another_shells():
    bridge, block = _FakeShell(None), _FakeShell("bob@box:~$ ")
    terminal = _waiting_terminal(bridge, block)
    terminal.show(1, b"alice\r\n")  # the bridge's output; its prompt not shown yet
    assert terminal._queue.empty()
    assert terminal.keys
    bridge.prompt = "alice@box:~$ "
    terminal.show(1, b"alice@box:~$ ")
    assert terminal._queue.get_nowait() == b"id -un\n"


@pytest.mark.asyncio
async def test_two_shells_at_the_same_prompt_text_cannot_be_told_apart_by_the_screen():
    """The same user in the same directory in an as_user block and on the bridge print the
    same prompt: if the bridge's output ended with that very text, the key would be typed.
    No recipe reaches it: the as_user blocks are another user than the bridge's login."""
    bridge, block = _FakeShell(None), _FakeShell("alice@box:~$ ")
    terminal = _waiting_terminal(bridge, block)
    terminal.show(1, b"alice@box:~$ ")
    assert terminal._queue.get_nowait() == b"id -un\n"
