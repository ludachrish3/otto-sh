"""A connection lost in the middle of a command is told one way, whatever the route.

A double row: the real ``UnixHost`` over the ssh double, whose channel
raises one fault at the read that carries the command's BEGIN record and is
dead from then on (:mod:`._drops`). Before anything is judged,
:func:`assert_raised_once` proves the fault was delivered once, at that
read, and the answer is checked to be a failure.

The shape a lost connection takes is not ruled, so no fault is a reference
and no telling is called right. Two kinds of row:

* per fault, ``run`` and ``exec`` given that same fault tell it alike, field
  by field, the command line's exit code included;
* per route (``run``, ``exec``, ``exec_or_unreachable``, the command line),
  every lost-connection fault is told one way. The split measured today is
  declared per interpreter (``asyncio.TimeoutError`` is the built-in
  ``TimeoutError`` from Python 3.11), and only that exact split raises
  :class:`DropsToldTwoWays`, which the expected failure names.

An exception no route was measured raising is never an answer: it is
raised as itself. A drop told as the command's own timeout is a row of its
own (:class:`DropToldAsTimeout`).
"""

import asyncio
import secrets
import sys
from types import SimpleNamespace

import pytest

from otto.host._asyncssh import asyncssh
from otto.host.errors import HostUnreachableError, exec_or_unreachable
from tests.unit.host._faults import (
    DROPS,
    RAISED_DROPS,
    SSH_LOST,
    Outcome,
    RoutesDisagree,
    assert_a_failure,
    assert_routes_agree,
    outcome_of,
)

from . import _shell, double_ssh
from ._drops import AFTER, Delivered, Drop, assert_raised_once, dropping, on_the_double
from ._ledger import HarnessFault, Ledger
from ._shell import Script

FAULTS = {param.id: param.values[0] for param in [*DROPS, SSH_LOST, *RAISED_DROPS]}
"""Every drop by its name: those a session names lost, then those it lets through."""

TIMEOUT_IS_BUILTIN = sys.version_info >= (3, 11)
"""``asyncio.TimeoutError`` is ``TimeoutError``: a session reads an ETIMEDOUT drop as the
command's own timeout."""

LOST = ("returned", "Error", -1, False, True)
"""A returned result with the lost connection's text: ``Session died unexpectedly (...)``."""
COMMAND_TIMED_OUT = ("returned", "Error", -1, True, False)
"""A returned result of a command that ran past its timeout."""
NAMED_LOST = ("eof", "broken-pipe", "reset", "aborted", "ssh-lost")
"""The drops a session names lost on every interpreter."""


def _split(
    named: object, timed_out: object, unreachable: object, disconnect: object
) -> "dict[str, object]":
    return {
        **dict.fromkeys(NAMED_LOST, named),
        "timed-out": timed_out,
        "unreachable": unreachable,
        "ssh-disconnect": disconnect,
    }


def _raised(cls: "type[BaseException]", code: "int | None" = None) -> "tuple[object, ...]":
    return ("raised", cls, code)


MEASURED: "dict[str, dict[str, object]]" = {
    "run": _split(
        LOST,
        COMMAND_TIMED_OUT
        if TIMEOUT_IS_BUILTIN
        else _raised(TimeoutError, FAULTS["timed-out"].errno),
        _raised(OSError, FAULTS["unreachable"].errno),
        _raised(asyncssh.DisconnectError),
    ),
    "exec-or-unreachable": _split(
        LOST,
        _raised(HostUnreachableError),
        _raised(HostUnreachableError),
        _raised(asyncssh.DisconnectError),
    ),
    "command-line": _split(255, 255 if TIMEOUT_IS_BUILTIN else 1, 1, 1),
}
"""How each route tells each drop today, on this interpreter."""
MEASURED["exec"] = MEASURED["run"]

RAISES = {
    route: {told[1] for told in split.values() if isinstance(told, tuple) and told[0] == "raised"}
    for route, split in MEASURED.items()
}
"""The exception classes each route was measured raising: no other is an answer."""


class DropsToldTwoWays(AssertionError):  # noqa: N818 - named for what was found
    """A route tells the lost-connection faults in the split measured today; raised only by
    :func:`judge_told_one_way`."""


class DropToldAsTimeout(AssertionError):  # noqa: N818 - named for what was found
    """A drop was told as the command's own timeout; raised only by
    :func:`judge_not_told_as_timeout`."""


def told(route: str, got: Outcome) -> object:
    """How *route* told one drop: raised (its class) or returned (its fields), or an exit code."""
    if route == "command-line":
        assert got.cli_exit is not None, f"the command line left {got.raised} raised"
        return got.cli_exit
    if got.raised is not None:
        return _raised(got.raised, got.errno)
    return ("returned", got.status, got.retcode, got.timed_out, got.lost)


def judge_told_one_way(route: str, tellings: "dict[str, object]") -> None:
    """Every drop told one way on *route*; today's measured split raises its own class."""
    if len(set(tellings.values())) <= 1:
        return
    if tellings == MEASURED[route]:
        ways: dict[object, list[str]] = {}
        for fault, telling in tellings.items():
            ways.setdefault(telling, []).append(fault)
        raise DropsToldTwoWays(f"{route} tells the drops {len(ways)} ways: {ways}")
    raise AssertionError(f"{route} tells the drops in a split not measured: {tellings}")


def judge_not_told_as_timeout(label: str, got: Outcome) -> None:
    """A drop is not told as the command's own timeout."""
    if got.timed_out:
        raise DropToldAsTimeout(f"{label}: a drop told as the command's timeout: {got}")


def _answers(token: str):
    return lambda shell, holes: (f"{token}\n", 0)


async def _drive(
    monkeypatch, route: str, fault: str, after: str = "dead"
) -> "tuple[Outcome, Drop, str]":
    """Hand *fault* to *route* on a fresh host; an exception the route was never measured
    raising is raised as itself."""
    token = f"otto-cf-drop-{route}-{secrets.token_hex(4)}"
    command = f"printf '%s\\n' {token}"
    drop = dropping(monkeypatch, command, FAULTS[fault], after)

    async def calling(host):
        if route == "exec-or-unreachable":
            return await exec_or_unreachable(host, command, timeout=5)
        return await getattr(host, "exec" if route == "command-line" else route)(command)

    scripts = [Script("ran", command, _answers(token))]
    got = await on_the_double(monkeypatch, scripts, calling, f"{fault} on {route}")
    raises = RAISES["exec" if route == "command-line" else route]
    if isinstance(got, BaseException) and type(got) not in raises:
        raise got
    return await outcome_of(got), drop, command


async def _delivered(monkeypatch, route: str, fault: str, after: str = "dead") -> Outcome:
    """*route*'s outcome for *fault*, once the fault is proved delivered and the call failed."""
    got, drop, command = await _drive(monkeypatch, route, fault, after)
    assert_raised_once(drop, command, type(FAULTS[fault]))
    assert_a_failure(f"{fault} on {route}", got)
    return got


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", list(FAULTS))
async def test_each_drop_is_told_alike_by_run_and_exec(monkeypatch, fault):
    run = await _delivered(monkeypatch, "run", fault)
    exec_ = await _delivered(monkeypatch, "exec", fault)
    assert_routes_agree(fault, run=run, exec=exec_)


_REASONS = {
    "run": "run tells the lost-connection faults more than one way (#1284)",
    "exec": "exec tells the lost-connection faults more than one way (#1284)",
    "exec-or-unreachable": "exec_or_unreachable returns a lost result and raises a raised drop "
    "(#1285)",
    "command-line": "the command line exits 255 for a returned drop and 1 for a raised one (#1285)",
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "route",
    [
        pytest.param(
            route,
            marks=pytest.mark.xfail(strict=True, raises=DropsToldTwoWays, reason=reason),
        )
        for route, reason in _REASONS.items()
    ],
)
async def test_every_drop_is_told_one_way_on_the_route(monkeypatch, route):
    tellings = {}
    for fault in FAULTS:
        with monkeypatch.context() as each:
            tellings[fault] = told(route, await _delivered(each, route, fault))
    judge_told_one_way(route, tellings)


_TOLD_AS_TIMEOUT = pytest.mark.xfail(
    TIMEOUT_IS_BUILTIN,
    strict=True,
    raises=DropToldAsTimeout,
    reason="on Python 3.11 and later, a drop that times out is read as the command's timeout "
    "(#2190)",
)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["run", "exec"])
@pytest.mark.parametrize(
    "fault", [pytest.param(f, marks=[_TOLD_AS_TIMEOUT] if f == "timed-out" else []) for f in FAULTS]
)
async def test_a_drop_is_never_told_as_the_commands_timeout(monkeypatch, route, fault):
    judge_not_told_as_timeout(f"{fault} on {route}", await _delivered(monkeypatch, route, fault))


def _connections(monkeypatch) -> "list[double_ssh._Connection]":
    """Every connection a channel is opened on, in order."""
    seen: list[double_ssh._Connection] = []
    opening = double_ssh._Connection._create_process

    def recorded(self, *args, **kwargs):
        if self not in seen:
            seen.append(self)
        return opening(self, *args, **kwargs)

    monkeypatch.setattr(double_ssh._Connection, "_create_process", recorded)
    return seen


def assert_far_end(after: str, connections: "list[double_ssh._Connection]") -> None:
    """A dead far end leaves the connection lost and every channel on it ended by the host;
    a live one leaves the connection usable."""
    assert connections, "no connection was opened"
    first = connections[0]
    if after == "dead":
        assert first.lost, "the dead far end left its connection usable"
        states = [(sh.ended, sh.ended_by) for sh in first.shells]
        assert all(state == (True, "host") for state in states), (
            f"a channel outlived the dead far end: {states}"
        )
    else:
        assert not first.lost, "the live far end lost its connection"


def _recovery(monkeypatch) -> "list[tuple[str, str]]":
    """What otto sends after a drop, each with what answered it: an interrupt typed on a
    channel (read by the shell, or refused, the channel being gone) and any marked stop run
    on the connection (done, or raised as lost)."""
    traffic: list[tuple[str, str]] = []
    write = double_ssh._Stdin.write
    received = _shell.Shell.write
    run = double_ssh._Connection.run

    def read_by_the_shell(self, data: str) -> None:
        if data.startswith(_shell.INTERRUPT):
            traffic.append(("interrupt", "the shell"))
        received(self, data)

    def typed(self, data) -> None:
        text = data.decode() if isinstance(data, bytes) else data
        try:
            write(self, data)
        except BrokenPipeError:
            if text.startswith(_shell.INTERRUPT):
                traffic.append(("interrupt", "a refused write"))
            raise

    async def stopped(self, *args, **kwargs):
        try:
            got = await run(self, *args, **kwargs)
        except Exception as exc:
            traffic.append(("marked stop", type(exc).__name__))
            raise
        traffic.append(("marked stop", "done"))
        return got

    monkeypatch.setattr(_shell.Shell, "write", read_by_the_shell)
    monkeypatch.setattr(double_ssh._Stdin, "write", typed)
    monkeypatch.setattr(double_ssh._Connection, "run", stopped)
    return traffic


RECOVERY = {
    "dead": [("interrupt", "a refused write")],
    "live": [("interrupt", "the shell")],
}
"""The recovery otto sends after a drop it reads as the command's timeout, by far end."""


def assert_recovery(after: str, traffic: "list[tuple[str, str]]") -> None:
    """Every part of the recovery was sent, each answered as the far end allows."""
    for part in RECOVERY[after]:
        assert part in traffic, f"{part} not in the recovery traffic: {traffic}"


@pytest.mark.asyncio
@pytest.mark.parametrize("after", AFTER)
async def test_the_double_answers_otto_s_recovery_on_a_dead_and_a_live_far_end(monkeypatch, after):
    """What otto sends after a drop is modelled (a fault would raise) and answered as the far
    end allows, and the far end is left as *after* says; the answer's shape is the other
    rows' to judge."""
    connections = _connections(monkeypatch)
    traffic = await _recover(monkeypatch, after)
    assert_recovery(after, traffic)
    assert_far_end(after, connections)


async def _recover(monkeypatch, after: str) -> "list[tuple[str, str]]":
    """The recovery traffic after the session's own timeout, on every interpreter."""
    traffic = _recovery(monkeypatch)
    token = f"otto-cf-recovery-{secrets.token_hex(4)}"
    command = f"printf '%s\\n' {token}"
    drop = dropping(monkeypatch, command, asyncio.TimeoutError(), after)
    scripts = [Script("ran", command, _answers(token))]
    await on_the_double(monkeypatch, scripts, lambda host: host.run(command), f"recovery {after}")
    assert_raised_once(drop, command, asyncio.TimeoutError)
    return traffic


@pytest.mark.asyncio
@pytest.mark.parametrize("after", AFTER)
async def test_control_a_writer_that_writes_nothing_shows_no_recovery(monkeypatch, after):
    """A writer that swallows the interrupt in silence: it neither reaches the shell nor is
    refused, so no recovery is seen."""
    write = double_ssh._Stdin.write

    def swallowing(self, data) -> None:
        text = data.decode() if isinstance(data, bytes) else data
        if not text.startswith(_shell.INTERRUPT):
            write(self, data)

    monkeypatch.setattr(double_ssh._Stdin, "write", swallowing)
    traffic = await _recover(monkeypatch, after)
    with pytest.raises(AssertionError, match="not in the recovery traffic"):
        assert_recovery(after, traffic)


# ---------------------------------------------------------------------------
# Controls: each judge clause refuses its own planted case
# ---------------------------------------------------------------------------

LOST_OUTCOME = Outcome(None, "Error", -1, False, True, 255)
OTHER = {
    "raised": OSError,
    "status": "Failed",
    "retcode": 1,
    "timed_out": True,
    "lost": False,
    "cli_exit": 1,
}


@pytest.mark.parametrize("field", sorted(OTHER))
def test_control_the_agreement_judge_refuses_each_field_alone(field):
    other = Outcome(**{**LOST_OUTCOME.__dict__, field: OTHER[field]})
    with pytest.raises(RoutesDisagree) as refused:
        assert_routes_agree("planted", one=LOST_OUTCOME, two=other)
    assert f"differ in [{field!r}]" in str(refused.value)


def test_control_identical_outcomes_are_accepted():
    assert_routes_agree("planted", one=LOST_OUTCOME, two=Outcome(**LOST_OUTCOME.__dict__))


def test_control_one_telling_holds_and_only_the_measured_split_is_the_known_break():
    judge_told_one_way("run", dict.fromkeys(FAULTS, LOST))
    with pytest.raises(DropsToldTwoWays):
        judge_told_one_way("run", dict(MEASURED["run"]))
    other = {**MEASURED["run"], "unreachable": _raised("ConnectionRefusedError")}
    with pytest.raises(AssertionError, match="not measured") as refused:
        judge_told_one_way("run", other)
    assert not isinstance(refused.value, DropsToldTwoWays)
    fewer = {k: v for k, v in MEASURED["run"].items() if k != "reset"}
    with pytest.raises(AssertionError, match="not measured"):
        judge_told_one_way("run", fewer)


def test_control_the_timeout_judge_refuses_a_timed_out_result_and_takes_a_lost_one():
    with pytest.raises(DropToldAsTimeout):
        judge_not_told_as_timeout("planted", Outcome(None, "Error", -1, True, False, 255))
    judge_not_told_as_timeout("planted", LOST_OUTCOME)


def test_control_a_command_line_that_left_the_drop_raised_fails_as_itself():
    with pytest.raises(AssertionError, match="left") as refused:
        told("command-line", Outcome("HostUnreachableError", None, None, None, False, None))
    assert not isinstance(refused.value, DropsToldTwoWays)


@pytest.mark.parametrize(
    "got",
    [
        Outcome(None, "Success", 0, False, False, 0),
        Outcome(None, "Skipped", -1, False, False, 0),
        Outcome(None, "NotRun", -1, False, False, 0),
    ],
    ids=["ok", "skipped", "declined"],
)
def test_control_a_call_that_did_not_fail_is_refused(got):
    with pytest.raises(AssertionError, match="did not fail"):
        assert_a_failure("planted", got)


def test_control_a_failure_is_taken():
    assert_a_failure("planted", LOST_OUTCOME)
    assert_a_failure("planted", Outcome(None, "Failed", 1, False, False, 1))
    assert_a_failure("planted", Outcome("OSError", None, None, None, False, 1))


@pytest.mark.asyncio
async def test_control_an_exception_no_route_raises_is_raised_as_itself(monkeypatch):
    """A foreign exception in place of the drop's answer is never told, nor judged."""

    async def foreign(*args, **kwargs):
        return ValueError("planted after the drop")

    monkeypatch.setattr(sys.modules[__name__], "on_the_double", foreign)
    with pytest.raises(ValueError, match="planted"):
        await _drive(monkeypatch, "run", "reset")


def _planted(*delivered: Delivered, first: "int | None" = 2) -> Drop:
    drop = Drop("cmd", None)
    if first is not None:
        drop.first_read["cmd"] = first
    drop.delivered = list(delivered)
    return drop


@pytest.mark.parametrize(
    ("drop", "clause"),
    [
        pytest.param(_planted(), "other than once", id="no-fault"),
        pytest.param(
            _planted(Delivered(("cmd",), 2, OSError()), Delivered(("cmd",), 3, OSError())),
            "other than once",
            id="twice",
        ),
        pytest.param(
            _planted(Delivered(("cmd",), 1, OSError())), "the read that framed", id="wrong-read"
        ),
        pytest.param(
            _planted(Delivered(("cmd",), 2, OSError()), first=None),
            "the read that framed",
            id="never-framed",
        ),
        pytest.param(
            _planted(Delivered(("other",), 2, OSError())), "a read framing", id="other-command"
        ),
        pytest.param(
            _planted(Delivered(("cmd",), 2, TimeoutError())), "was raised, not", id="other-class"
        ),
    ],
)
def test_control_the_delivery_check_refuses_each_wrong_delivery(drop, clause):
    with pytest.raises(AssertionError, match=clause):
        assert_raised_once(drop, "cmd", OSError)


def test_control_the_delivery_check_takes_the_one_right_delivery():
    assert_raised_once(_planted(Delivered(("x", "cmd"), 2, OSError())), "cmd", OSError)


@pytest.mark.asyncio
async def test_control_a_harness_fault_is_not_the_known_break(monkeypatch):
    async def unknown(host):
        return await host.run("otto-cf-no-such-script")

    with pytest.raises(HarnessFault):
        await on_the_double(monkeypatch, [], unknown, "unknown")


class _Planted:
    def __init__(self, lost: bool, ended_by: "str | None") -> None:
        self.lost = lost
        self.shells = [SimpleNamespace(ended=ended_by is not None, ended_by=ended_by)]


@pytest.mark.parametrize(
    ("after", "planted", "clause"),
    [
        ("dead", _Planted(False, "host"), "left its connection usable"),
        ("dead", _Planted(True, None), "outlived"),
        ("dead", _Planted(True, "otto"), "outlived"),
        ("live", _Planted(True, "host"), "lost its connection"),
    ],
)
def test_control_the_far_end_check_refuses_each_wrong_state(after, planted, clause):
    with pytest.raises(AssertionError, match=clause):
        assert_far_end(after, [planted])
    assert_far_end("dead", [_Planted(True, "host")])
    assert_far_end("live", [_Planted(False, None)])


def test_control_a_class_of_the_same_name_is_another_telling():
    """``asyncio.TimeoutError`` and the built-in one share a name; only one was measured."""
    measured = Outcome(TimeoutError, None, None, None, False, 1, 110)
    other = Outcome(type("TimeoutError", (Exception,), {}), None, None, None, False, 1, 110)
    no_errno = Outcome(TimeoutError, None, None, None, False, 1, None)
    assert told("run", other) != told("run", measured)
    assert told("run", no_errno) != told("run", measured)


@pytest.mark.asyncio
async def test_a_lost_connection_reports_itself_closed_and_opens_no_channel():
    """Later work on a connection whose far end died needs a fresh one."""
    connection = double_ssh._Connection(SimpleNamespace(ledger=Ledger()), 1, "alice")
    connection.lose()
    assert connection.is_closed()
    with pytest.raises(asyncssh.ConnectionLost):
        await connection.create_process(term_type="xterm")
    with pytest.raises(asyncssh.ConnectionLost):
        await connection.run("anything", check=False)
    with pytest.raises(asyncssh.ConnectionLost):
        await connection.start_sftp_client()
    with pytest.raises(asyncssh.ConnectionLost):
        await connection.open_connection("box", 21)


def test_an_sftp_client_opened_before_the_far_end_died_transfers_nothing():
    connection = double_ssh._Connection(SimpleNamespace(ledger=Ledger()), 1, "alice")
    client = double_ssh._SftpClient(connection, "c1.ch2")
    connection.lose()
    with pytest.raises(asyncssh.ConnectionLost):
        client._options({})


@pytest.mark.parametrize("after", AFTER)
def test_control_the_recovery_check_refuses_missing_or_wrongly_answered_traffic(after):
    with pytest.raises(AssertionError, match="not in the recovery traffic"):
        assert_recovery(after, [])
    with pytest.raises(AssertionError, match="not in the recovery traffic"):
        assert_recovery(after, [("marked stop", "done")])
    other = "live" if after == "dead" else "dead"
    with pytest.raises(AssertionError, match="not in the recovery traffic"):
        assert_recovery(after, RECOVERY[other])
    assert_recovery(after, RECOVERY[after])
