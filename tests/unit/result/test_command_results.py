# ruff: noqa: C408, N818, PLR0124, PT018, S301
"""The command results: output, parsed, raise_for_status, and value kept out of the fields."""

import copy
import dataclasses
import inspect
import pickle
from types import SimpleNamespace

import pytest

from otto.errors import OttoError
from otto.host.errors import exec_or_raise
from otto.result import (
    CommandNotRunError,
    CommandResult,
    HostCommandError,
    NotRunResult,
    Result,
    Results,
    ShellResult,
)
from otto.utils import Status

CR = dict(status=Status.Failed, output="boom", command="false", retcode=1)
CLASSES = (CommandResult, ShellResult, Results)


def test_value_is_not_a_field_of_a_command_result_and_stays_one_of_result():
    for cls in (*CLASSES, NotRunResult):
        assert "value" not in {f.name for f in dataclasses.fields(cls)}
    assert "value" in {f.name for f in dataclasses.fields(Result)}


def test_every_initializer_takes_each_field_and_value():
    for cls in CLASSES:  # a new field is added to the initializer too, or this fails
        assert set(inspect.signature(cls).parameters) == {
            f.name for f in dataclasses.fields(cls)
        } | {"value"}
    # what help() and the API page show: a name the docs build can parse, no object address
    assert "value: Any = UNSET" in str(inspect.signature(CommandResult))


def test_repr_eq_hash_asdict_and_replace_use_output_and_parsed():
    cr = CommandResult(**CR)
    assert repr(cr) == (
        "CommandResult(status=<Status.Failed: 1>, msg='', output='boom', "
        "parsed=None, command='false', retcode=1, timed_out=False)"
    )
    assert dataclasses.asdict(cr) == {
        "status": Status.Failed,
        "msg": "",
        "output": "boom",
        "parsed": None,
        "command": "false",
        "retcode": 1,
        "timed_out": False,
        "_ended": None,
    }
    moved = dataclasses.replace(cr, command="x", parsed=7)
    assert (moved.output, moved.command, moved.parsed) == ("boom", "x", 7)
    assert cr == CommandResult(**CR) and hash(cr) == hash(CommandResult(**CR))
    assert pickle.loads(pickle.dumps(cr)) == cr == copy.deepcopy(cr)
    assert cr.__otto_summary__() == "<CommandResult status=Failed retcode=1 output='boom'>"


def test_the_end_fact_is_carried_by_replace_and_seen_by_no_comparison():
    ended = CommandResult(**CR, _ended=True)
    assert ended == CommandResult(**CR) and hash(ended) == hash(CommandResult(**CR))
    assert "_ended" not in repr(ended) and "ended" not in ended.__otto_summary__()
    assert dataclasses.replace(ended, command="x")._ended is True
    assert ended.__otto_parsed__(1)._ended is True and CommandResult(**CR)._ended is None


def test_a_subclass_decorated_again_keeps_value_out_and_takes_no_value_keyword():
    @dataclasses.dataclass(frozen=True, kw_only=True)
    class Timed(CommandResult):
        seconds: float = 0.0

    assert "value" not in {f.name for f in dataclasses.fields(Timed)}
    assert Timed(status=Status.Success, output="x", seconds=1.5).output == "x"
    with pytest.raises(TypeError, match="value"):
        Timed(status=Status.Success, value="x")


def test_results_is_its_commands_and_keeps_them_through_replace():
    a = CommandResult(status=Status.Success, output="a", retcode=0)
    b = CommandResult(status=Status.Success, output="b", parsed=2, retcode=0)
    res = Results.collect(items=[a, b])
    assert (res.output, res.parsed, list(res), len(res)) == (["a", "b"], [None, 2], [a, b], 2)
    assert repr(res) == f"Results([{a!r}, {b!r}], status=<Status.Success: 0>, msg='')"
    assert res == Results.collect(items=[a, b]) and res != Results.collect(items=[a])
    assert list(dataclasses.replace(res, msg="m")) == [a, b]
    assert set(dataclasses.asdict(res)) == {"status", "msg", "_entries"}
    assert not hasattr(res, "entries")
    with pytest.raises(TypeError, match="unhashable"):  # as today
        hash(res)


def test_raise_for_status_returns_an_ok_result_and_raises_for_one_that_is_not():
    ok = CommandResult(status=Status.Success, output="hi", command="echo hi", retcode=0)
    assert ok.raise_for_status() is ok
    failed = CommandResult(**CR)
    with pytest.raises(HostCommandError, match=r"^'false' failed: boom$"):
        failed.raise_for_status()
    with pytest.raises(HostCommandError, match=r"^'false' failed: why$"):
        dataclasses.replace(failed, msg="why").raise_for_status()

    class Mine(OttoError, RuntimeError): ...

    with pytest.raises(Mine, match=r"^'false' failed on 'box': boom$"):
        failed.raise_for_status(error=Mine, host="box")
    mismatch = ShellResult(
        status=Status.Failed, msg="Row: no match", command="SELECT 1;", output="x"
    )
    with pytest.raises(HostCommandError, match=r"^'SELECT 1;' failed: Row: no match$"):
        mismatch.raise_for_status()


def test_results_raise_for_status_raises_for_the_first_failure_and_chains():
    first = CommandResult(status=Status.Error, output="lost", command="a", retcode=-1)
    res = Results.collect(
        items=[CommandResult(status=Status.Success, retcode=0), first, CommandResult(**CR)]
    )
    with pytest.raises(HostCommandError, match=r"^'a' failed: lost$"):
        res.raise_for_status()
    ok = Results.collect(items=[CommandResult(status=Status.Success, retcode=0)])
    assert ok.raise_for_status() is ok


def test_a_declined_result_refuses_every_read_and_never_raises_when_handled():
    nr = NotRunResult(
        status=Status.NotRun,
        command="uname -a",
        retcode=-1,
        host_name="localhost",
        value="smuggled",
        output="smuggled",
    )
    for read in (
        lambda: nr.output,
        lambda: nr.parsed,
        lambda: nr.value,
        nr.raise_for_status,
        lambda: Results.collect(items=[nr]).output,
        lambda: dataclasses.asdict(nr),
        lambda: dataclasses.replace(nr, retcode=2),
    ):
        with pytest.raises(CommandNotRunError, match="'uname -a' was not run on host 'localhost'"):
            read()
    assert "smuggled" not in vars(nr).values() and "_value" not in vars(nr)
    assert repr(nr) == (
        "NotRunResult(status=<Status.NotRun: 5>, output=<not run>, msg='', "
        "command='uname -a', retcode=-1, timed_out=False, host_name='localhost')"
    )
    assert nr.__otto_summary__() == "<NotRunResult status=NotRun retcode=-1 output=<not run>>"
    assert nr == nr and len({nr}) == 1


def test_host_command_error_is_one_class_under_both_paths():
    from otto.host import errors

    assert errors.HostCommandError is HostCommandError
    assert issubclass(errors.PasswordRefusedError, HostCommandError)
    with pytest.raises(errors.HostCommandError):
        CommandResult(**CR).raise_for_status()


@pytest.mark.asyncio
async def test_exec_or_raise_raises_the_callers_type_with_the_message_it_always_had(monkeypatch):
    async def exec_own(_host, cmd, **_):  # a custom host that still builds with value=
        with pytest.warns(FutureWarning, match=r"^CommandResult\(value=\.\.\.\) is deprecated"):
            return CommandResult(status=Status.Failed, value="boom", command=cmd, retcode=1)

    monkeypatch.setattr("otto.host.host.exec_own", exec_own)

    class Mine(OttoError, RuntimeError): ...

    with pytest.raises(Mine, match=r"^'false' failed on 'box': boom$"):
        await exec_or_raise(SimpleNamespace(id="box"), "false", timeout=1.0, failed=Mine)
