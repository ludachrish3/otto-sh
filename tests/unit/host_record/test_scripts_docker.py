"""Containers and ``AppShell``: what otto types on a container's parent, and as whom it runs."""

import dataclasses
import re

import pytest

from otto.host.app_shell import AppShell

from ._generate import run_call
from ._ledger import HarnessFault, Ledger
from ._record import Recorder
from ._shell import Shell, onlcr, recognise
from ._world import AFTER_FIRST_LINE, BEFORE_FIRST_LINE, ProgramFacts
from .calls import Call
from .calls_app_shell import FIRST_RUN, Calc, CalcAsNamed, _on_handle, _on_host, calls
from .scenarios_container import (
    CONTAINER_ID,
    DECLARED,
    IMAGE_USER,
    NAMED,
    WORKDIR,
    container_on_local,
    container_on_unix_ssh,
)
from .scripts_docker import LOGIN, LOGIN_AS, NO_SUCH_USER, NOT_RUNNING, SHELL, SHELL_AS


def _call(verb: str, user: str | None = None, *, kind: str | None = None) -> Call:
    async def recipe(host, scenario_, kind_):
        if user is None:
            return await getattr(host, verb)("id -un")
        return await getattr(host, verb)("id -un", user=user)

    return Call(f"t-{verb}", verb, kind, "baseline", "", recipe)


ID = "<id>"
"""The container's id as a test reads it: the record symbolises the 64-hex id."""


def _docker_lines(part) -> list[str]:
    return [
        re.sub(r"<R\d+>", ID, str(step["command"]))
        for step in part["outside"]
        if str(step.get("command", "")).startswith("docker ")
    ]


def _ran_as(part) -> list[str]:
    return [row["ran_as"] for row in part["outcome"]["commands"]]


@pytest.mark.asyncio
async def test_a_named_user_is_a_dash_u_on_the_parents_docker_exec_line():
    part, _ = await run_call(container_on_local(), _call("exec", NAMED), dry_run=False)
    assert part["outcome"]["outcome"] == "completed", part["outcome"]
    assert _docker_lines(part) == [f"docker exec -i -u {NAMED} {ID} sh -c 'exec 2>&1; id -un'"]
    assert _ran_as(part) == [NAMED]


@pytest.mark.asyncio
async def test_the_services_declared_user_is_a_dash_u_when_the_call_names_none():
    part, _ = await run_call(
        container_on_local(), _call("exec", kind="declared"), dry_run=False, variant="declared"
    )
    assert part["outcome"]["outcome"] == "completed", part["outcome"]
    assert _docker_lines(part) == [f"docker exec -i -u {DECLARED} {ID} sh -c 'exec 2>&1; id -un'"]
    assert _ran_as(part) == [DECLARED]


@pytest.mark.asyncio
async def test_with_neither_there_is_no_dash_u_and_the_image_user_runs_it():
    part, _ = await run_call(container_on_local(), _call("exec"), dry_run=False)
    assert part["outcome"]["outcome"] == "completed", part["outcome"]
    assert _docker_lines(part) == [f"docker exec -i {ID} sh -c 'exec 2>&1; id -un'"]
    assert _ran_as(part) == [IMAGE_USER]


@pytest.mark.asyncio
async def test_the_observer_notes_the_parents_entry_a_command_took():
    part, _ = await run_call(container_on_local(), _call("exec"), dry_run=False)
    entries = [n for n in part["internal"] if n["note"] == "parent-entry"]
    assert entries, part["internal"]
    assert all(n["entry"] == "the parent's exec" for n in entries), entries


@pytest.mark.asyncio
async def test_a_containers_run_on_a_local_parent_is_refused_before_anything_is_typed():
    part, _ = await run_call(container_on_local(), _call("run"), dry_run=False)
    assert part["outcome"]["outcome"] == "refused", part["outcome"]
    assert part["outcome"]["error"]["type"] == "NotImplementedError"


@pytest.mark.asyncio
async def test_a_containers_own_shell_is_the_opening_command_of_a_channel_on_the_parent():
    part, _ = await run_call(container_on_unix_ssh(), _call("run", NAMED), dry_run=False)
    assert part["outcome"]["outcome"] == "completed", part["outcome"]
    opened = [s for s in part["outside"] if s["step"] == "docker-exec" and "line" not in s]
    assert [re.sub(r"<R\d+>", ID, s["command"]) for s in opened] == [
        f"docker exec -it -e TERM=dumb -u {NAMED} {ID} sh"
    ]
    channel = opened[0]["channel"]
    assert any(s["step"] == "channel-open" and s["channel"] == channel for s in part["outside"])
    assert _ran_as(part) == [NAMED]
    entries = [n for n in part["internal"] if n["note"] == "parent-entry"]
    assert any(n["entry"] == "a channel of the parent's ssh connection" for n in entries)


def _parent_shell(scenario, variant: str = "base") -> Shell:
    world = scenario.build_world(variant)
    ledger = Ledger()
    return Shell(world, Recorder(ledger), ledger, user=world.invoking or "alice", channel="t")


def _apply(shell: Shell, line: str) -> tuple[str, int]:
    found = recognise(line)
    assert found is not None, line
    script, holes = found
    return script.apply(shell, holes)


def test_a_user_the_container_does_not_have_is_the_daemons_refusal():
    shell = _parent_shell(container_on_local())
    out, status = _apply(shell, f"docker exec -i -u ghost {CONTAINER_ID} sh -c 'exec 2>&1; id -un'")
    assert (out, status) == (NO_SUCH_USER.format(user="ghost") + "\n", 1)


def test_a_container_that_is_not_running_is_the_daemons_refusal():
    shell = _parent_shell(container_on_local())
    shell.world.containers = {
        key: dataclasses.replace(facts, running=False)
        for key, facts in shell.world.containers.items()
    }
    out, status = _apply(shell, f"docker exec -i {CONTAINER_ID} sh -c 'exec 2>&1; id -un'")
    assert (out, status) == (NOT_RUNNING.format(id=CONTAINER_ID) + "\n", 1)


BASH_C_NOT_FOUND = "bash: line 1: docker: command not found\n"
"""bash started ``-c`` (sshd's way to run a channel's command): observed, ``bash -c``."""


def test_login_with_no_docker_on_a_bash_parent_is_bash_c_wording():
    shell = _channel_shell(container_on_local())
    assert shell.world.accounts[shell.user].shell == "/bin/bash"
    shell.world.tools = shell.world.tools - {"docker"}
    shell.open_with(LOGIN.format(cid=CONTAINER_ID))
    assert shell.read_available() == onlcr(BASH_C_NOT_FOUND).encode()
    assert shell.exit_status == 127


@pytest.mark.asyncio
async def test_exec_with_no_docker_is_worded_by_the_session_shell_reading_it():
    def build(variant: str):
        world = container_on_unix_ssh().build_world(variant)
        world.tools = world.tools - {"docker"}
        return world

    scenario = dataclasses.replace(container_on_unix_ssh(), build_world=build)
    part, _ = await run_call(scenario, _call("exec"), dry_run=False)
    assert part["outcome"]["outcome"] == "failed", part["outcome"]
    said = [s for s in part["outside"] if s["step"] == "docker-refused"]
    assert [s["why"] for s in said] == ["no docker"]
    # exec's pooled session has no terminal: its bash reads the line from its input
    # (the second line it read, after the handshake), not interactively.
    assert said[0]["said"] == "bash: line 2: docker: command not found\n", said


def _channel_shell(scenario, *, terminal: bool = True) -> Shell:
    """A parent shell on a channel the ssh double opened, with or without a terminal."""
    shell = _parent_shell(scenario)
    shell.terminal = terminal
    return shell


CHANNELS = {"shell-as": SHELL_AS, "shell": SHELL, "login-as": LOGIN_AS, "login": LOGIN}
"""Every channel's opening command: each refusal is driven through all of them."""


def _refusal(case: str, shell: Shell, text: str) -> tuple[str, str]:
    """Set the world for *case*; the line to open and what is said."""
    user = "ghost" if case == "unknown-user" else NAMED
    line = text.format(cid=CONTAINER_ID, user=user)
    if case == "unknown-user":
        return line, NO_SUCH_USER.format(user="ghost") + "\n"
    if case == "stopped":
        shell.world.containers = {
            key: dataclasses.replace(facts, running=False)
            for key, facts in shell.world.containers.items()
        }
        return line, NOT_RUNNING.format(id=CONTAINER_ID) + "\n"
    shell.world.tools = shell.world.tools - {"docker"}
    return line, BASH_C_NOT_FOUND


_CASES = [
    (name, case)
    for name in CHANNELS
    for case in ("unknown-user", "stopped", "no-docker")
    if case != "unknown-user" or name.endswith("-as")
]
_CASE_IDS = [f"{n}-{c}" for n, c in _CASES]


@pytest.mark.parametrize(("name", "case"), _CASES, ids=_CASE_IDS)
def test_a_refused_channel_ends_before_otto_types_by_default(name, case):
    shell = _channel_shell(container_on_local())
    line, said = _refusal(case, shell, CHANNELS[name])
    shell.open_with(line)
    assert shell.read_available() == onlcr(said).encode()
    assert shell.ended
    # It ends from the far side with the program's status: docker's 1, the shell's 127.
    assert shell.ended_by == "shell"
    assert shell.exit_status == (127 if case == "no-docker" else 1)
    assert [s["status"] for s in shell.recorder.outside if s["step"] == "channel-exit"] == [
        shell.exit_status
    ]


@pytest.mark.parametrize("name", list(CHANNELS))
def test_a_dash_it_line_on_a_channel_with_no_terminal_is_a_fault(name):
    shell = _channel_shell(container_on_local(), terminal=False)
    with pytest.raises(HarnessFault):
        shell.open_with(CHANNELS[name].format(cid=CONTAINER_ID, user=NAMED))


def _arriving(scenario, order: str):
    """*scenario* with its container's refusal arriving in *order*."""

    def build(variant: str):
        world = scenario.build_world(variant)
        world.containers = {
            key: dataclasses.replace(facts, refusal_arrives=order)
            for key, facts in world.containers.items()
        }
        return world

    return dataclasses.replace(scenario, build_world=build)


@pytest.mark.parametrize(("name", "case"), _CASES, ids=_CASE_IDS)
def test_a_refused_channel_whose_words_follow_the_first_line(name, case):
    shell = _channel_shell(_arriving(container_on_local(), AFTER_FIRST_LINE))
    line, said = _refusal(case, shell, CHANNELS[name])
    shell.open_with(line)
    assert shell.read_available() == b""
    assert not shell.ended
    shell.write("the first line otto types\n")
    assert shell.read_available() == onlcr(said).encode()
    assert shell.ended


@pytest.mark.asyncio
async def test_run_as_a_user_the_container_lacks_when_the_words_come_first():
    scenario = _arriving(container_on_unix_ssh(), BEFORE_FIRST_LINE)
    part, clock = await run_call(scenario, _call("run", "ghost"), dry_run=False)
    assert part["outcome"]["outcome"] == "failed-after-attempt", part["outcome"]
    assert part["outcome"]["error"] == {
        "type": "BrokenPipeError",
        "message": "Channel not open for sending",
    }
    # The product's handshake retry backoff; a private name, imported so it is not restated.
    from otto.host.session import _HANDSHAKE_RETRY_BACKOFF

    assert [delay for delay, _site in clock.sleeps] == [_HANDSHAKE_RETRY_BACKOFF]
    assert clock.sleeps[0][1].startswith("otto/host/session.py:")
    assert clock.expired == []


@pytest.mark.asyncio
async def test_run_as_a_user_the_container_lacks_when_otto_types_first():
    scenario = _arriving(container_on_unix_ssh(), AFTER_FIRST_LINE)
    part, clock = await run_call(scenario, _call("run", "ghost"), dry_run=False)
    assert part["outcome"]["outcome"] == "failed-after-attempt", part["outcome"]
    assert part["outcome"]["error"]["type"] == "ConnectionError"
    assert NO_SUCH_USER.format(user="ghost") in part["outcome"]["error"]["message"]
    assert clock.sleeps == []
    assert clock.expired == []


class _Abacus(AppShell):
    launch = "abacus"
    prompt = r"abacus\$ \Z"
    quit_cmd = "bye"


@pytest.mark.asyncio
async def test_a_world_with_another_program_launches_answers_and_quits_it():
    base = container_on_unix_ssh()
    other = ProgramFacts(
        identity="abacus", prompt="abacus$ ", commands={"sum 1 2": ("3\n", 0)}, quit="bye"
    )

    def build(variant: str):
        world = base.build_world(variant)
        for facts in world.containers.values():
            facts.inside.programs = {"abacus": other}
        return world

    async def recipe(host, scenario_, kind):
        async with _Abacus(host) as app:
            return await app.cmd("sum 1 2")

    scenario = dataclasses.replace(base, build_world=build)
    part, _ = await run_call(scenario, _app_call(recipe), dry_run=False)
    assert part["outcome"]["outcome"] == "completed", part["outcome"]
    assert _ran_as(part) == [IMAGE_USER]
    steps = [s["step"] for s in part["outside"]]
    assert part["outcome"]["commands"][0]["output"] == "agrees", part["outcome"]
    assert "program-started" in steps
    assert "program-quit" in steps


def _app_call(recipe, *, setup: bool = False, kind: str | None = None) -> Call:
    return Call("t-app", "app_shell", kind, "baseline", "", recipe, setup=setup)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cls", "user", "expected"),
    [(Calc, None, IMAGE_USER), (CalcAsNamed, None, NAMED), (Calc, NAMED, NAMED)],
    ids=["none", "class-default", "named"],
)
async def test_an_app_shell_on_a_host_runs_as_its_user(cls, user, expected):
    part, _ = await run_call(container_on_unix_ssh(), _app_call(_on_host(cls, user)), dry_run=False)
    assert part["outcome"]["outcome"] == "completed", part["outcome"]
    assert _ran_as(part) == [expected]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cls", "user", "outcome"),
    [
        (Calc, None, "completed"),
        (CalcAsNamed, None, "failed-after-attempt"),
        (Calc, NAMED, "failed-after-attempt"),
    ],
    ids=["none", "class-default", "named"],
)
async def test_an_app_shell_on_a_handle_runs_as_the_handles_user_or_is_refused(cls, user, outcome):
    part, _ = await run_call(
        container_on_unix_ssh(), _app_call(_on_handle(cls, user), setup=True), dry_run=False
    )
    assert part["outcome"]["outcome"] == outcome, part["outcome"]
    if outcome == "completed":
        assert _ran_as(part) == [IMAGE_USER]


def test_local_has_only_app_shell_rows_and_the_container_has_its_history_recipes():
    from .calls import calls_for
    from .scenarios_local import scenario as local

    assert {c.verb for c in calls(local())} == {"app_shell"}
    ids = {call.id for call in calls(container_on_local())}
    assert "run-declared-after-named" in ids
    assert "app-shell-handle-class-default" in ids
    assert FIRST_RUN in {call.id for call in calls_for(container_on_local())}


_SHORT = CONTAINER_ID[:-1]
_NOT_HEX = "z" * 64


@pytest.mark.parametrize(
    "line",
    [
        f"docker exec -i -u 'a b' {CONTAINER_ID} sh -c 'exec 2>&1; id -un'",
        f"docker exec -i -u Bob {CONTAINER_ID} sh -c 'exec 2>&1; id -un'",
        f"docker exec -i {_SHORT} sh -c 'exec 2>&1; id -un'",
        f"docker exec -i {_NOT_HEX} sh -c 'exec 2>&1; id -un'",
        f"docker exec -it -e TERM=dumb -u 'a b' {CONTAINER_ID} sh",
        f"docker exec -it -e TERM=dumb -u Bob {CONTAINER_ID} sh",
        f"docker exec -it -e TERM=dumb {_SHORT} sh",
        f"docker exec -it -e TERM=dumb {_NOT_HEX} sh",
    ],
    ids=[
        "exec-as-two-words",
        "exec-as-capital",
        "exec-short-id",
        "exec-not-hex",
        "shell-as-two-words",
        "shell-as-capital",
        "shell-short-id",
        "shell-not-hex",
    ],
)
def test_a_malformed_user_or_id_is_not_recognised(line):
    _parent_shell(container_on_local())  # loads the recognisers
    assert recognise(line) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("call_id", "text", "user"),
    [
        ("login", LOGIN, None),
        ("login-user-named", LOGIN_AS, NAMED),
        ("login-user-declared", LOGIN_AS, DECLARED),
    ],
    ids=["no-user", "named", "declared"],
)
async def test_login_opens_the_text_the_product_builds_and_lands_as_the_user(call_id, text, user):
    # login types at a terminal: only the login recipes drive its keyboard double.
    from .calls import calls_for

    scenario = container_on_unix_ssh()
    call = next(c for c in calls_for(scenario) if c.id == call_id)
    variant = scenario.kind(call.kind).variant if call.kind else "base"
    part, _ = await run_call(scenario, call, dry_run=False, variant=variant)
    assert part["outcome"]["outcome"] == "completed", part["outcome"]
    expected = text.format(cid=ID, user=user)
    assert _docker_lines(part) == [expected]
    assert _ran_as(part) == [user or IMAGE_USER]
    assert {row["cwd"] for row in part["outcome"]["commands"]} == {WORKDIR}


def test_login_on_a_malformed_user_or_id_is_not_recognised():
    _parent_shell(container_on_local())
    assert recognise(f"docker exec -it -u 'a b' {CONTAINER_ID} /bin/sh") is None
    assert recognise(f"docker exec -it -u Bob {CONTAINER_ID} /bin/sh") is None
    assert recognise(f"docker exec -it {_SHORT} /bin/sh") is None
    assert recognise(f"docker exec -it {_NOT_HEX} /bin/sh") is None


def test_the_launch_line_the_world_states_is_the_one_the_products_frame_builds():
    from otto.host.command_frame import BashFrame, ZephyrFrame

    from ._world import APP_PROGRAM, app_programs

    assert BashFrame().launch_line(launch=Calc.launch, args=(), env={}) == APP_PROGRAM
    assert ZephyrFrame().launch_line(launch=Calc.launch, args=(), env={}) == APP_PROGRAM
    assert set(app_programs()) == {APP_PROGRAM}


def test_app_shell_recipes_run_on_every_family_with_each_kind():
    from .calls_command import user_kinds
    from .scenarios import scenarios

    for scenario in scenarios().values():
        ids = {c.id for c in calls(scenario) if c.verb == "app_shell"}
        for where in ("host", "handle"):
            assert f"app-shell-{where}" in ids, scenario.id
            assert f"app-shell-{where}-class-default" in ids, scenario.id
            for kind in user_kinds(scenario):
                assert f"app-shell-{where}-user-{kind.kind}" in ids, (scenario.id, kind)
