"""A container step's teardown reads a dead parent session as no answer, not a refusal.

A double row: the parent's ``exec_own`` is replaced by a stand-in
(:func:`answering_at`) that proves it was handed the ownership read's own
command, once, and answers it as a session that died mid-command (the lost
result) or as one that timed out. Neither is an answer, by the one
definition of one (:func:`gave_no_exit_status`). Each stimulus is given to
two routes: :func:`probe_ownership` itself, and the teardown's shape check
over it (``_shape_and_stack``).

:func:`parent_reading` says how a route read the parent, and needs positive
evidence for each reading: no answer is ``HostUnreachableError``, or a
teardown that stopped on a command with no exit status; a refusal is
``StagingRefusedError``, or a teardown that stopped on the shape check with
no command. Anything else (permission to go on, a bare stop, a stop on a
command that did answer) is no reading and fails as itself, as does any
other exception. The two routes must read the same parent alike, and the
refusal of a dead parent is :class:`ReadAsRefused`.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from otto.docker import staging
from otto.host import docker_host
from otto.host.docker_host import _ownership_command, probe_ownership
from otto.host.errors import HostUnreachableError, StagingRefusedError
from otto.host.exit_status import gave_no_exit_status
from otto.result import CommandResult
from otto.utils import Status
from tests.unit.host._faults import answering_at, assert_handed_once, dead_result, timed_out

ROOT = Path("/tmp/otto-docker-user")
KEY = "otto-cf-stack"
PATH = staging.compose_staging_root(ROOT, KEY)


NO_ANSWER, REFUSED = "no answer", "refused"


class ReadAsRefused(AssertionError):  # noqa: N818 - named for what was found
    """A parent that gave no answer was read as a refused staging root; raised only by
    :func:`judge_not_refused`."""


def parent_reading(route: str, answer: object) -> str:
    """How *route* read the parent, from positive evidence only; any other answer fails."""
    if isinstance(answer, HostUnreachableError):
        return NO_ANSWER
    if isinstance(answer, StagingRefusedError) and route == "probe_ownership":
        return REFUSED
    if isinstance(answer, BaseException):
        raise answer
    assert (route, type(answer)) == ("teardown", staging._Fallback), (
        f"{route} gave {answer!r}: no reading of the parent"
    )
    if answer.result is not None:
        assert gave_no_exit_status(answer.result), (
            f"the teardown stopped on a command that answered: {answer.result!r}"
        )
        return NO_ANSWER
    assert answer.reason.startswith(f"{staging._NOT_THROUGH_DOCKER}the shape check failed"), (
        f"the teardown stopped with no command and no refusal: {answer!r}"
    )
    return REFUSED


def assert_read_alike(stimulus: str, readings: "dict[str, str]") -> None:
    """Every route read the same parent state the same way."""
    assert len(set(readings.values())) == 1, f"{stimulus}: the routes read apart: {readings}"


def judge_not_refused(route: str, answer: object) -> None:
    """A parent that gave no answer is not read as a refusal."""
    if parent_reading(route, answer) == REFUSED:
        raise ReadAsRefused(f"{route} read the parent as a refusal: {answer!r}")


def _garbage(cmd: str) -> CommandResult:
    return CommandResult(status=Status.Success, output="garbage\n", command=cmd, retcode=0)


STIMULI = {"dead": dead_result, "timed-out": timed_out}


async def _probe(parent) -> object:
    return await probe_ownership(parent, [ROOT, PATH])


async def _teardown(parent) -> object:
    return await staging._shape_and_stack(parent, ROOT, PATH, KEY)


ROUTES = {"probe_ownership": _probe, "teardown": _teardown}


async def _answer(monkeypatch, route: str, give) -> "tuple[object, list[CommandResult]]":
    """What *route* gives when the parent answers the ownership read with ``give(cmd)``."""
    delivered: list[CommandResult] = []

    def recorded(cmd: str) -> CommandResult:
        delivered.append(give(cmd))
        return delivered[-1]

    handed = answering_at(monkeypatch, docker_host, recorded)
    try:
        answer = await ROUTES[route](SimpleNamespace(id="otto-cf-parent"))
    except Exception as exc:  # noqa: BLE001 - what the route raised is judged by parent_reading
        answer = exc
    assert_handed_once(handed, _ownership_command([ROOT, PATH], None))
    return answer, delivered


_READS_DEAD_AS_REFUSED = pytest.mark.xfail(
    strict=True,
    raises=ReadAsRefused,
    reason="container teardown reads a dead parent session as a refused staging root (#1893)",
)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", sorted(ROUTES))
@pytest.mark.parametrize(
    "stimulus", [pytest.param("dead", marks=_READS_DEAD_AS_REFUSED), "timed-out"]
)
async def test_a_parent_that_gave_no_answer_is_not_read_as_a_refused_staging_root(
    monkeypatch, route, stimulus
):
    answer, _ = await _answer(monkeypatch, route, STIMULI[stimulus])
    judge_not_refused(route, answer)


@pytest.mark.asyncio
@pytest.mark.parametrize("stimulus", sorted(STIMULI))
async def test_both_routes_read_the_same_parent_alike(monkeypatch, stimulus):
    readings = {}
    for route in sorted(ROUTES):
        with monkeypatch.context() as each:
            answer, _ = await _answer(each, route, STIMULI[stimulus])
            readings[route] = parent_reading(route, answer)
    assert_read_alike(stimulus, readings)


@pytest.mark.asyncio
@pytest.mark.parametrize("stimulus", sorted(STIMULI))
async def test_both_stimuli_are_no_answer_by_the_shared_predicate(monkeypatch, stimulus):
    _, delivered = await _answer(monkeypatch, "probe_ownership", STIMULI[stimulus])
    assert [gave_no_exit_status(result) for result in delivered] == [True]


# ---------------------------------------------------------------------------
# Controls
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("route", sorted(ROUTES))
async def test_control_a_real_unreadable_answer_is_still_refused(monkeypatch, route):
    answer, delivered = await _answer(monkeypatch, route, _garbage)
    assert not gave_no_exit_status(delivered[0])
    with pytest.raises(ReadAsRefused):
        judge_not_refused(route, answer)


def test_control_the_judge_refuses_each_refusal_and_takes_no_answer():
    with pytest.raises(ReadAsRefused):
        judge_not_refused("probe_ownership", StagingRefusedError("unreadable"))
    shape = f"{staging._NOT_THROUGH_DOCKER}the shape check failed: x"
    with pytest.raises(ReadAsRefused):
        judge_not_refused("teardown", staging._Fallback(reason=shape))
    judge_not_refused("probe_ownership", HostUnreachableError("never completed"))
    judge_not_refused("teardown", staging._Fallback(reason="x", result=dead_result("cmd")))


_ANSWERED = CommandResult(status=Status.Success, output="", command="cmd", retcode=0)


@pytest.mark.parametrize(
    ("route", "answer", "clause"),
    [
        pytest.param("teardown", None, "no reading", id="permission-to-go-on"),
        pytest.param("probe_ownership", object(), "no reading", id="an-ownership-probe"),
        pytest.param("teardown", staging._Fallback(), "no command and no refusal", id="bare"),
        pytest.param(
            "teardown",
            staging._Fallback(reason="x", result=_ANSWERED),
            "a command that answered",
            id="answered",
        ),
        pytest.param(
            "teardown", StagingRefusedError("unreadable"), "unreadable", id="raised-past-it"
        ),
    ],
)
def test_control_an_answer_with_no_evidence_is_no_reading(route, answer, clause):
    with pytest.raises(Exception, match=clause) as refused:
        parent_reading(route, answer)
    assert not isinstance(refused.value, ReadAsRefused)


@pytest.mark.parametrize("handed", [[], ["other"], ["cmd", "cmd"]], ids=["never", "other", "twice"])
def test_control_the_hand_off_check_refuses_a_command_missing_another_or_twice(handed):
    with pytest.raises(AssertionError, match="was handed"):
        assert_handed_once(handed, "cmd")
    assert_handed_once(["cmd"], "cmd")


def test_control_an_exception_that_is_no_answer_fails_as_itself():
    with pytest.raises(ValueError, match="a bug"):
        judge_not_refused("planted", ValueError("a bug"))


def test_control_routes_that_read_apart_are_refused():
    with pytest.raises(AssertionError, match="read apart"):
        assert_read_alike("planted", {"probe_ownership": NO_ANSWER, "teardown": REFUSED})
    assert_read_alike("planted", {"probe_ownership": REFUSED, "teardown": REFUSED})
