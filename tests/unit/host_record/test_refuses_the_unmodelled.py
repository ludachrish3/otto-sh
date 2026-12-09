"""The doubles answer only what they model; histories, symbols and dry outcomes are kept."""

import pytest

from . import _outcome
from ._generate import run_call
from ._install import installed
from ._ledger import HarnessFault, Ledger
from ._record import Recorder, canonical, per_channel, symbolised
from .calls import Call, calls_for, reached
from .double_ssh import SshDouble
from .scenarios import scenarios
from .scenarios_ssh import LOGIN, build_world


def _scenario():
    return scenarios()["unix-ssh"]


def _by_id(call_id: str) -> Call:
    return next(call for call in calls_for(_scenario()) if call.id == call_id)


def _double() -> tuple[SshDouble, Ledger]:
    ledger = Ledger()
    world = build_world("base")
    recorder = Recorder(ledger)
    return SshDouble(world, recorder, ledger), ledger


@pytest.mark.asyncio
async def test_a_connect_option_the_double_does_not_model_is_a_fault():
    double, ledger = _double()
    password = double.world.passwords[(LOGIN, "ssh")]
    with installed(double.world, double.recorder, ledger), pytest.raises(HarnessFault):
        await double.connect(
            double.world.address, username=LOGIN, password=password, agent_path="/x"
        )
    assert ledger.faults == ["ssh: connect options not modelled: ['agent_path']"]


@pytest.mark.asyncio
async def test_an_unknown_extra_info_or_attribute_is_a_fault():
    double, ledger = _double()
    password = double.world.passwords[(LOGIN, "ssh")]
    with installed(double.world, double.recorder, ledger):
        conn = await double.connect(double.world.address, username=LOGIN, password=password)
        assert conn.get_extra_info("server_version") == "SSH-2.0-model"
        with pytest.raises(HarnessFault):
            conn.get_extra_info("peername")
        with pytest.raises(HarnessFault):
            _ = conn.forward_local_port
        process = await conn.create_process(term_type="dumb")
        with pytest.raises(HarnessFault):
            process.get_extra_info("peername")
        with pytest.raises(HarnessFault):
            _ = process.change_terminal_size
    assert ledger.faults == [
        "ssh: get_extra_info('peername') is not modelled",
        "ssh: connection.forward_local_port is not modelled",
        "ssh channel: get_extra_info('peername') is not modelled",
        "ssh channel: change_terminal_size is not modelled",
    ]


@pytest.mark.asyncio
async def test_each_history_call_runs_as_its_own_kind_and_its_outcome_is_kept():
    async def refused(host, scenario, kind):
        raise ValueError("refused before anything was asked")

    by_id = {
        "run-user-own-credential": _by_id("run-user-own-credential"),
        "refused": Call("refused", "run", None, "baseline", "", refused),
    }
    later = Call(
        "exec-after",
        "exec",
        None,
        "history",
        "",
        _by_id("exec").run,
        history=("run-user-own-credential", "refused"),
    )
    part, _clock = await run_call(_scenario(), later, dry_run=False, by_id=by_id)
    assert part["history"] == [
        {"id": "run-user-own-credential", "outcome": _outcome.COMPLETED},
        {"id": "refused", "outcome": _outcome.REFUSED},
    ]
    assert part["outcome"]["outcome"] == _outcome.COMPLETED
    assert part["outcome"]["commands"][0]["ran_as"] == LOGIN


def _steps(order: list[tuple[str, str]]) -> list[dict]:
    return [{"step": "typed", "channel": ch, "line": f"cd {name}"} for ch, name in order]


def test_one_random_name_on_two_channels_is_one_symbol_in_either_interleaving():
    one, two = "a" * 16 + "1", "b" * 16 + "2"
    ch1 = [("c1.ch1", one), ("c1.ch1", two)]
    ch2 = [("c1.ch2", two), ("c1.ch2", one)]
    interleaved = [ch1[0], ch2[0], ch1[1], ch2[1]]
    other_way = [ch2[0], ch2[1], ch1[0], ch1[1]]
    a = symbolised({"outside": per_channel(_steps(interleaved))})
    b = symbolised({"outside": per_channel(_steps(other_way))})
    assert canonical(a) == canonical(b)
    assert [s["line"] for s in a["outside"]] == ["cd <R0>", "cd <R1>", "cd <R1>", "cd <R0>"]


@pytest.mark.asyncio
async def test_a_setup_that_declines_before_the_marker_is_setup_declined():
    async def recipe(host, scenario, kind):
        setup = await host.run("id -un")
        if not setup.is_ok:
            return setup
        with reached():
            return await host.exec("id -un")

    call = Call("exec-after-setup", "exec", None, "setup", "", recipe, setup=True)
    dry, _clock = await run_call(_scenario(), call, dry_run=True)
    assert dry["outcome"] == {"outcome": _outcome.SETUP_DECLINED}
    live, _clock = await run_call(_scenario(), call, dry_run=False)
    assert live["outcome"]["outcome"] == _outcome.COMPLETED

    async def in_a_session(host, scenario, kind):
        async with host.open_session("aux") as session:
            with reached():
                return await session.run("id -un")

    opened = Call("session-run", "run", None, "session", "", in_a_session, setup=True)
    dry, _clock = await run_call(_scenario(), opened, dry_run=True)
    assert dry["outcome"] == {"outcome": _outcome.DECLINED}


@pytest.mark.asyncio
async def test_a_dry_run_that_asks_the_world_is_asked_not_a_fault():
    async def asks(host, scenario, kind):
        from otto.host._asyncssh import asyncssh

        world = build_world("base")
        return await asyncssh.connect(
            world.address, username=LOGIN, password=world.passwords[(LOGIN, "ssh")]
        )

    part, _clock = await run_call(
        _scenario(), Call("asks", "run", None, "x", "", asks), dry_run=True
    )
    assert part["outcome"] == {"outcome": _outcome.ASKED}
    assert [s["step"] for s in part["outside"]] == ["ssh-connect"]


@pytest.mark.asyncio
async def test_the_setup_flag_and_the_marker_cannot_disagree():
    async def marks(host, scenario, kind):
        with reached():
            return await host.run("id -un")

    async def never_marks(host, scenario, kind):
        return await host.run("id -un")

    undeclared, _clock = await run_call(
        _scenario(), Call("marks", "run", None, "x", "", marks), dry_run=False
    )
    assert undeclared["outcome"]["outcome"] == _outcome.HARNESS_FAULT
    assert "does not declare setup" in undeclared["outcome"]["faults"][0]
    unreached, _clock = await run_call(
        _scenario(), Call("never", "run", None, "x", "", never_marks, setup=True), dry_run=False
    )
    assert unreached["outcome"]["outcome"] == _outcome.HARNESS_FAULT
    assert "never reached its verb" in unreached["outcome"]["faults"][0]
