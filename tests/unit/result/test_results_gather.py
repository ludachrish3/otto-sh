"""``Results.gather``: run awaits concurrently and aggregate them through ``collect``."""

import asyncio

import pytest

from otto.result import CommandResult, Result, Results
from otto.utils import Status


def _ran(command: str, *, ok: bool = True, msg: str = "") -> CommandResult:
    return CommandResult(
        status=Status.Success if ok else Status.Failed,
        command=command,
        retcode=0 if ok else 1,
        msg=msg,
    )


async def _later(value: object, delay: float = 0.0) -> object:
    await asyncio.sleep(delay)
    return value


@pytest.mark.asyncio
async def test_gather_keeps_argument_order_and_flattens_a_results_in_place():
    res = await Results.gather(
        _later(_ran("a"), 0.02),
        _later(Results.collect(items=[_ran("b"), _ran("c")])),
        _later(_ran("d"), 0.01),
    )
    assert [e.command for e in res] == ["a", "b", "c", "d"]
    assert res.status is Status.Success
    assert res.msg == ""


@pytest.mark.asyncio
async def test_gather_builds_through_collect_so_it_derives_the_message():
    res = await Results.gather(
        _later(_ran("a")),
        _later(_ran("b", ok=False, msg="b broke")),
    )
    expected = Results.collect(items=[_ran("a"), _ran("b", ok=False, msg="b broke")])
    assert (res.status, res.msg, list(res)) == (expected.status, expected.msg, list(expected))


@pytest.mark.asyncio
async def test_gather_refuses_an_await_that_returned_something_else():
    with pytest.raises(TypeError, match=r"Results\.gather.*str"):
        await Results.gather(_later(_ran("a")), _later("not a result"))  # ty: ignore[invalid-argument-type] — the refusal under test


@pytest.mark.asyncio
async def test_gather_propagates_the_first_exception_and_orphans_nothing():
    stopped = asyncio.Event()

    async def boom() -> CommandResult:
        await asyncio.sleep(0)
        raise ConnectionError("host gone")

    async def slow() -> CommandResult:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            stopped.set()
            raise
        return _ran("never")

    with pytest.raises(ConnectionError, match="host gone"):
        await Results.gather(boom(), slow())
    assert stopped.is_set()
    assert [t for t in asyncio.all_tasks() if t is not asyncio.current_task()] == []


# ---- any Result: a put, a get, another host verb --------------------------------


def _moved(*, ok: bool = True, msg: str = "") -> Result:
    """What a transfer gives: a base ``Result``, with no command and no output."""
    return Result(status=Status.Success if ok else Status.Failed, value={"a.bin": "/tmp"}, msg=msg)


@pytest.mark.asyncio
async def test_gather_holds_a_base_result_beside_a_command_s_in_argument_order():
    put, ran = _moved(), _ran("sync")
    res = await Results.gather(_later(put, 0.01), _later(ran))
    assert list(res) == [put, ran]
    assert res[0].value == {"a.bin": "/tmp"}
    assert res.is_ok


@pytest.mark.asyncio
async def test_a_failed_base_result_fails_the_aggregate_and_is_named_by_its_message():
    res = await Results.gather(
        _later(_moved(ok=False, msg="a.bin: no space left")), _later(_ran("a"))
    )
    assert res.status is Status.Failed
    assert res.msg == "1 of 2 results failed: a.bin: no space left"
    assert res.first_failure is res[0]
    assert res.exit_code == res[0].exit_code != 0


@pytest.mark.asyncio
async def test_a_failed_base_result_without_a_message_is_named_by_its_status():
    res = await Results.gather(_later(_moved(ok=False)), _later(_ran("b", ok=False, msg="b broke")))
    assert res.msg == "2 of 2 results failed: failed; b broke"


@pytest.mark.asyncio
async def test_output_and_parsed_keep_one_slot_per_entry():
    ran = CommandResult(status=Status.Success, command="id", retcode=0, output="root", parsed=0)
    res = await Results.gather(_later(_moved()), _later(ran))
    assert res.output == ["", "root"]
    assert res.parsed == [None, 0]


@pytest.mark.asyncio
async def test_raise_for_status_raises_for_a_failed_base_result():
    from otto.result import HostCommandError

    res = await Results.gather(_later(_moved(ok=False, msg="a.bin: no space left")))
    with pytest.raises(HostCommandError, match=r"failed on 'dut1': a\.bin: no space left"):
        res.raise_for_status(host="dut1")
    ok = await Results.gather(_later(_moved()))
    assert ok.raise_for_status() is ok


def test_collect_holds_a_base_result_and_commands_alone_read_as_before():
    assert Results.collect(items=[_moved(), _ran("a")]).is_ok
    two = Results.collect(
        items=[_ran("a", ok=False, msg="a broke"), _ran("b", ok=False, msg="b broke")]
    )
    assert two.msg == "2 of 2 commands failed: a broke; b broke"


def test_the_cli_renders_a_failed_results_that_holds_a_base_result(
    capsys: pytest.CaptureFixture[str],
):
    import typer

    from otto.cli.invoke import render_leaf_value

    res = Results.collect(items=[_moved(ok=False, msg="a.bin: no space left"), _ran("a")])
    with pytest.raises(typer.Exit) as exited:
        render_leaf_value(res)
    assert exited.value.exit_code == res.exit_code
    assert "a.bin: no space left" in "".join(capsys.readouterr())


# ---- the per-call concurrency= ---------------------------------------------------


async def _most_at_once(*, concurrency: "bool | None") -> int:
    in_flight = most = 0

    async def command(name: str) -> CommandResult:
        nonlocal in_flight, most
        in_flight += 1
        most = max(most, in_flight)
        for _ in range(3):
            await asyncio.sleep(0)
        in_flight -= 1
        return _ran(name)

    await Results.gather(command("a"), command("b"), command("c"), concurrency=concurrency)
    return most


@pytest.mark.parametrize(
    ("run", "call", "most"),
    [(True, None, 3), (False, None, 1), (True, False, 1), (False, True, 3)],
    ids=["run-on", "run-off", "run-on-call-off", "run-off-call-on"],
)
@pytest.mark.asyncio
async def test_gather_s_own_concurrency_wins_over_the_run_s(
    run: bool, call: "bool | None", most: int
):
    from otto.invocation import RunPolicy, install_policy, reset_binding

    binding = install_policy(RunPolicy(concurrency=run))
    try:
        assert await _most_at_once(concurrency=call) == most
    finally:
        reset_binding(binding)


# ---- an application shell's result has output of its own -------------------------


def _typed(command: str, *, ok: bool = True, output: str = "", parsed: object = None):
    from otto.result import ShellResult

    return ShellResult(
        status=Status.Success if ok else Status.Failed,
        command=command,
        output=output,
        parsed=parsed,
    )


@pytest.mark.asyncio
async def test_a_shell_result_s_output_and_parsed_are_listed_as_a_command_s_are():
    res = await Results.gather(
        _later(_typed("show ver", output="v1.2", parsed={"v": "1.2"})), _later(_moved())
    )
    assert res.output == ["v1.2", ""]
    assert res.parsed == [{"v": "1.2"}, None]


@pytest.mark.asyncio
async def test_a_failed_shell_result_without_a_message_is_named_by_its_command_and_output():
    res = await Results.gather(
        _later(_typed("bad", ok=False, output="% Invalid input")), _later(_typed("show ver"))
    )
    assert res.msg == "1 of 2 commands failed: `bad` failed: % Invalid input"
