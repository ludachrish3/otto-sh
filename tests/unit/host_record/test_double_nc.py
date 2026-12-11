"""The nc double: its facades, its sockets, and the product's nc and shell transfers through it."""

import asyncio
from pathlib import Path

import pytest

from ._ledger import HarnessFault, Ledger
from ._record import Recorder, register_steps
from .double_nc import STEPS, NcDouble, _AsyncioFacade, _SocketFacade
from .scenarios_ssh import build_world
from .test_scripts_nc import nc_scenario


def _double() -> NcDouble:
    register_steps(*STEPS)
    ledger = Ledger()
    return NcDouble(build_world("base"), Recorder(ledger), ledger)


def test_the_asyncio_facade_is_asyncio_for_ncs_names_and_faults_on_any_other():
    double = _double()
    facade = _AsyncioFacade(double)
    assert facade.Lock is asyncio.Lock
    assert facade.open_connection == double.open_connection
    with pytest.raises(HarnessFault, match=r"asyncio\.sleep is not modelled"):
        _ = facade.sleep
    assert double.ledger.faults


def test_the_routing_lookup_answers_the_models_address_and_makes_no_socket():
    double = _double()
    facade = _SocketFacade(double)
    with facade.socket(facade.AF_INET, facade.SOCK_DGRAM) as route:
        route.connect(("10.9.9.9", 80))
        assert route.getsockname()[0] == double.world.local_ip
    with pytest.raises(HarnessFault):
        facade.socket(facade.AF_INET, 1)


def test_a_staged_temp_is_named_by_the_count_otto_types():
    """``staged_temp_name`` under the shell backend's facade: the name otto types in its
    chunk, checksum and ``mv`` lines."""
    from otto.host.transfer import shell

    from .double_shell_backend import _UuidFacade

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(shell, "uuid", _UuidFacade(Ledger()))
        names = [shell.staged_temp_name("file.bin", 255) for _ in range(2)]
    assert names == ["file.bin.otto-00000001", "file.bin.otto-00000002"]


@pytest.mark.asyncio
async def test_a_dial_in_a_world_with_no_host_address_is_a_fault():
    """``address=None``: there is no host to dial, so a dial or a route is a harness fault."""
    double = _double()
    double.world.address = None
    with pytest.raises(HarnessFault, match="not the host's address"):
        await double.open_connection("10.9.9.9", 9000)
    with pytest.raises(HarnessFault, match="not the host's address"):
        await double.open_connection(None, 9000)
    with pytest.raises(HarnessFault, match="no such host"):
        _SocketFacade(double).socket(2, 2).connect(("10.9.9.9", 80))


@pytest.mark.asyncio
async def test_a_connect_to_another_address_than_the_hosts_is_a_fault():
    double = _double()
    double.world.address = "10.9.9.9"
    with pytest.raises(HarnessFault, match="not the host's address"):
        await double.open_connection(double.world.local_ip, 9000)
    assert double.ledger.faults


@pytest.mark.asyncio
async def test_a_connect_with_no_listener_is_refused():
    double = _double()
    with pytest.raises(ConnectionRefusedError, match="Connect call failed"):
        await double.open_connection("10.9.9.9", 9000)
    assert double.recorder.outside[-1]["step"] == "nc-refused"


@pytest.mark.asyncio
async def test_a_local_server_is_bound_to_a_port_of_the_models_kernel():
    double = _double()

    async def take(reader, writer):
        return None

    server = await double.start_server(take, "0.0.0.0", 0)
    assert server.sockets[0].getsockname() == ("0.0.0.0", 40001)
    server.close()
    await server.wait_closed()
    assert double.servers == {}


@pytest.mark.asyncio
async def test_a_server_bound_any_other_way_is_a_fault():
    double = _double()
    with pytest.raises(HarnessFault):
        await double.start_server(lambda r, w: None, "127.0.0.1", 0)


# --- the product's transfers through the doubles ---


async def _row(call_id: str, backend: str) -> dict:
    from ._generate import run_call
    from .calls import calls_for

    scenario = nc_scenario()
    by_id = {c.id: c for c in calls_for(scenario)}
    part, clock = await run_call(
        scenario, by_id[call_id], dry_run=False, backend=backend, by_id=by_id
    )
    assert clock.expired == []
    return part["outcome"]


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["nc", "shell"])
async def test_a_put_lands_the_bytes_as_the_login(backend):
    outcome = await _row("put", backend)
    assert outcome["outcome"] == "completed"
    assert [(f["owner"], f["check"]) for f in outcome["files"]] == [("alice", "agrees")]


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["nc", "shell"])
async def test_a_get_fetches_the_bytes(backend):
    outcome = await _row("get", backend)
    assert outcome["outcome"] == "completed"
    assert [f["check"] for f in outcome["files"]] == ["agrees"]


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["nc", "shell"])
async def test_inside_as_user_the_file_is_moved_as_the_blocks_user(backend):
    """Unlike scp and sftp, whose bytes ride the login's connection, nc's listener and the
    shell backend's chunks run in the block's shell: the file is bob's."""
    outcome = await _row("put-in-as-user-own-credential", backend)
    assert outcome["outcome"] == "completed"
    assert [(f["owner"], f["check"]) for f in outcome["files"]] == [("bob", "agrees")]


@pytest.mark.asyncio
async def test_an_nc_put_onto_a_file_the_login_may_not_write_fails_twice_and_leaves_it():
    outcome = await _row("put-onto-other", "nc")
    assert outcome["outcome"] == "failed"
    assert "status 1 (two attempts were made)" in outcome["messages"][0]
    assert [f["now"] for f in outcome["files"]] == ["unchanged"]


@pytest.mark.asyncio
async def test_two_files_at_once_over_nc_each_on_its_own_port():
    outcome = await _row("put-two-concurrent", "nc")
    assert outcome["outcome"] == "completed"
    assert sorted((f["path"], f["check"]) for f in outcome["files"]) == [
        ("/tmp/first.bin", "agrees"),
        ("/tmp/second.bin", "agrees"),
    ]


@pytest.mark.asyncio
async def test_the_concurrent_recipe_calls_put_once_with_both_files(monkeypatch, tmp_path):
    from . import calls_concurrent
    from .calls_concurrent import NAMES, _two_files

    seen = []

    class _Host:
        async def put(self, sources, dest, **options):
            seen.append(([Path(s).name for s in sources], dest, options))

        def __getattr__(self, name):
            raise AssertionError(f"the recipe reached host.{name}")

    class _Scenario:
        kinds = ()

    monkeypatch.setattr(calls_concurrent, "local_dir", lambda: tmp_path)
    monkeypatch.setattr(calls_concurrent, "login_of", lambda _scenario: None)
    monkeypatch.setattr(calls_concurrent, "current_world", lambda: build_world("base"))
    await _two_files(_Host(), _Scenario(), None)  # type: ignore[arg-type]
    assert seen == [(list(NAMES), Path("/tmp"), {"concurrency": True})]
