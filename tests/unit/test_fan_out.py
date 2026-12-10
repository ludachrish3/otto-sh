"""One helper decides whether a fan-out runs at once or one branch at a time (``otto.fan_out``).

Every case drives the same branches through both modes, so a difference
between them is a difference in the helper and nowhere else.
"""

import asyncio
from collections.abc import Callable, Coroutine, Iterator
from pathlib import Path
from typing import Any

import pytest

import otto
from otto.cancel_safe import gather_cancelling
from otto.fan_out import (
    concurrency_enabled,
    fan_out,
    resolve_concurrency,
)
from otto.invocation import RunPolicy, install_policy, reset_binding

MODES = pytest.mark.parametrize("concurrency", [True, False], ids=["at-once", "in-order"])


@pytest.fixture
def no_concurrency() -> Iterator[None]:
    """A run whose policy has concurrency off, as ``otto --no-concurrency`` installs."""
    binding = install_policy(RunPolicy(concurrency=False))
    try:
        yield
    finally:
        reset_binding(binding)


class _Flight:
    """Branches that record how many of them were in flight at once."""

    def __init__(self) -> None:
        self.in_flight = 0
        self.most = 0
        self.started: list[str] = []
        self.finished: list[str] = []

    def branch(self, name: str, *, fail: "BaseException | None" = None) -> Coroutine[Any, Any, str]:
        async def run() -> str:
            self.started.append(name)
            self.in_flight += 1
            self.most = max(self.most, self.in_flight)
            try:
                # Three loop turns: long enough for every sibling to start
                # when the branches run at once.
                for _ in range(3):
                    await asyncio.sleep(0)
                if fail is not None:
                    raise fail
                return name
            finally:
                self.in_flight -= 1
                self.finished.append(name)

        return run()


@MODES
@pytest.mark.asyncio
async def test_both_modes_return_the_same_results_in_the_order_given(concurrency: bool) -> None:
    flight = _Flight()
    results = await fan_out((flight.branch(n) for n in "abc"), concurrency=concurrency)
    assert results == ["a", "b", "c"]
    assert flight.most == (3 if concurrency else 1)


@pytest.mark.asyncio
async def test_in_order_starts_a_branch_only_once_the_one_before_it_has_finished() -> None:
    flight = _Flight()
    events: list[str] = []

    async def watched(name: str) -> str:
        events.append(f"start {name}")
        result = await flight.branch(name)
        events.append(f"end {name}")
        return result

    await fan_out((watched(n) for n in "ab"), concurrency=False)
    assert events == ["start a", "end a", "start b", "end b"]


@MODES
@pytest.mark.asyncio
async def test_return_exceptions_puts_a_failure_in_its_slot_and_runs_the_rest(
    concurrency: bool,
) -> None:
    flight = _Flight()
    boom = RuntimeError("b failed")
    results = await fan_out(
        [flight.branch("a"), flight.branch("b", fail=boom), flight.branch("c")],
        return_exceptions=True,
        concurrency=concurrency,
    )
    assert results == ["a", boom, "c"]
    assert sorted(flight.finished) == ["a", "b", "c"]


@MODES
@pytest.mark.asyncio
async def test_a_raise_propagates_with_no_branch_left_running(concurrency: bool) -> None:
    flight = _Flight()
    branches = [
        flight.branch("a"),
        flight.branch("b", fail=RuntimeError("b failed")),
        flight.branch("c"),
    ]
    with pytest.raises(RuntimeError, match="b failed"):
        await fan_out(branches, concurrency=concurrency)
    assert flight.in_flight == 0
    # At once, c was started and is cancelled; in order, c never starts.
    assert ("c" in flight.started) is concurrency
    with pytest.raises(RuntimeError, match="cannot reuse already awaited coroutine"):
        await branches[2]


@pytest.mark.asyncio
async def test_in_order_a_cancellation_propagates_even_with_return_exceptions() -> None:
    flight = _Flight()
    later = flight.branch("later")
    with pytest.raises(asyncio.CancelledError):
        await fan_out(
            [flight.branch("a", fail=asyncio.CancelledError()), later],
            return_exceptions=True,
            concurrency=False,
        )
    assert flight.started == ["a"]


@MODES
@pytest.mark.asyncio
async def test_a_branch_that_is_no_awaitable_is_refused_before_anything_starts(
    concurrency: bool,
) -> None:
    flight = _Flight()
    with pytest.raises(TypeError, match="fan_out takes awaitables; got int"):
        await fan_out([flight.branch("a"), 3], concurrency=concurrency)  # ty: ignore[invalid-argument-type]
    assert flight.started == []


async def _through_fan_out(given: list[Any], concurrency: bool, recancel: bool) -> object:
    return await fan_out(given, concurrency=concurrency, recancel=recancel)


async def _through_gather(given: list[Any], concurrency: bool, _recancel: bool) -> object:
    return await otto.gather(*given, concurrency=concurrency)


async def _through_gather_cancelling(given: list[Any], _c: bool, _r: bool) -> object:
    return await gather_cancelling(given)


_ENTRY_POINTS = pytest.mark.parametrize(
    ("enter", "concurrency", "recancel"),
    [
        pytest.param(_through_fan_out, True, False, id="fan_out-concurrent"),
        pytest.param(_through_fan_out, False, False, id="fan_out-in-order"),
        pytest.param(_through_fan_out, True, True, id="fan_out-recancel"),
        pytest.param(_through_gather, True, False, id="otto.gather-concurrent"),
        pytest.param(_through_gather, False, False, id="otto.gather-in-order"),
        pytest.param(_through_gather_cancelling, True, False, id="gather_cancelling"),
    ],
)


@_ENTRY_POINTS
@pytest.mark.parametrize("wrong", [None, 3, "text"], ids=["None", "int", "str"])
@pytest.mark.parametrize("position", ["first", "last"])
@pytest.mark.asyncio
async def test_every_entry_point_refuses_the_same_malformed_input_before_anything_starts(
    enter: Callable[[list[Any], bool, bool], Coroutine[Any, Any, object]],
    concurrency: bool,
    recancel: bool,
    wrong: object,
    position: str,
) -> None:
    """One validator decides what is no awaitable, ``None`` included, for every way in."""
    flight = _Flight()
    valid = flight.branch("a")
    given = [wrong, valid] if position == "first" else [valid, wrong]
    before = asyncio.all_tasks()
    with pytest.raises(TypeError, match=f"takes awaitables; got {type(wrong).__name__}"):
        await enter(given, concurrency, recancel)
    await asyncio.sleep(0)
    assert flight.started == []
    assert valid.cr_frame is None, "the coroutine it will never run was not closed"
    assert asyncio.all_tasks() == before, "the refusal left a task running"


@pytest.mark.asyncio
async def test_a_raise_while_the_branches_are_built_discards_the_ones_already_made() -> None:
    flight = _Flight()
    made: list[Coroutine[Any, Any, str]] = []

    def building() -> Iterator[Coroutine[Any, Any, str]]:
        made.append(flight.branch("a"))
        yield made[0]
        raise LookupError("no such host")

    with pytest.raises(LookupError):
        await fan_out(building())
    assert flight.started == []
    with pytest.raises(RuntimeError, match="cannot reuse already awaited coroutine"):
        await made[0]


@pytest.mark.asyncio
async def test_recancel_preserves_host_failures_as_values() -> None:
    flight = _Flight()
    failure = RuntimeError("host failed")
    results = await fan_out(
        [flight.branch("a", fail=failure), flight.branch("b")],
        return_exceptions=True,
        recancel=True,
        concurrency=True,
    )
    assert results == [failure, "b"]


@pytest.mark.asyncio
async def test_recancel_keeps_cancelling_a_branch_that_drops_a_cancel() -> None:
    dropped: list[int] = []

    async def stubborn() -> str:
        for _ in range(2):  # drops two cancels, then honours the third
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:  # noqa: PERF203 — the drop is the point
                dropped.append(1)
        await asyncio.sleep(3600)
        return "never"

    async def failing() -> str:
        await asyncio.sleep(0)
        raise RuntimeError("first failure")

    with pytest.raises(RuntimeError, match="first failure"):
        await fan_out([stubborn(), failing()], recancel=True, concurrency=True)
    assert len(dropped) == 2


# ---- the run's setting, and the per-call value that wins over it -----------


def test_concurrency_is_on_with_no_policy_installed() -> None:
    assert concurrency_enabled() is True
    assert resolve_concurrency(None) is True


def test_none_follows_the_run_and_an_explicit_value_wins(no_concurrency: None) -> None:
    assert concurrency_enabled() is False
    assert resolve_concurrency(None) is False
    assert resolve_concurrency(True) is True
    assert resolve_concurrency(False) is False


@pytest.mark.asyncio
async def test_fan_out_follows_the_run_s_setting(no_concurrency: None) -> None:
    flight = _Flight()
    assert await fan_out(flight.branch(n) for n in "abc") == ["a", "b", "c"]
    assert flight.most == 1


@pytest.mark.asyncio
async def test_an_explicit_concurrent_wins_over_the_run_s_setting(no_concurrency: None) -> None:
    flight = _Flight()
    await fan_out((flight.branch(n) for n in "abc"), concurrency=True)
    assert flight.most == 3


# ---- the callers that used to decide for themselves ------------------------


def _three_at_once(flight: "_Flight | None" = None):
    """A transfer object whose budget is three files in flight; each file is a *flight* branch."""
    from otto.host.transfer.base import BaseFileTransfer, ProgressGranularity
    from otto.result import Result
    from otto.utils import Status

    class Three(BaseFileTransfer):
        host_families = frozenset({"unix"})
        progress_granularity = ProgressGranularity(put=1, get=1)

        @property
        def concurrency_limit(self) -> int:
            return 3

        async def _move(self, src_files, concurrency):
            async def one(src):
                if flight is not None:
                    await flight.branch(src.name)
                return Result(status=Status.Success, value=src)

            return await self.dispatch_per_file(
                src_files, transfer_one=one, concurrency=concurrency
            )

        async def run_put(self, src_files, dest_dir, progress_factory, *, concurrency):
            return await self._move(src_files, concurrency)

        async def run_get(self, src_files, dest_dir, progress_factory, *, concurrency):
            return await self._move(src_files, concurrency)

    return Three(name="three")


_FIVE_FILES = [Path(f"/src/f{n}") for n in range(5)]


async def _put_five(flight: _Flight, concurrency: "bool | None") -> None:
    result = await _three_at_once(flight).put_files(
        src_files=_FIVE_FILES, dest_dir=Path("/dest"), show_progress=False, concurrency=concurrency
    )
    assert sorted(result.value) == _FIVE_FILES, "every file is attempted in every mode"


@pytest.mark.asyncio
async def test_a_put_follows_the_run_when_the_call_says_nothing_run_off(
    no_concurrency: None,
) -> None:
    """``otto --no-concurrency host x put a b c d e``: one file at a time, with no override."""
    assert await _most_in_flight(lambda f: _put_five(f, None)) == 1


@pytest.mark.asyncio
async def test_a_put_follows_the_run_when_the_call_says_nothing_run_on() -> None:
    """With concurrency on, a put fans out up to the protocol's ``max_concurrent_transfers``."""
    assert await _most_in_flight(lambda f: _put_five(f, None)) == 3


@pytest.mark.parametrize(
    ("run_on", "call", "most"),
    [
        (True, True, 3),
        (True, False, 1),
        (False, True, 3),
        (False, False, 1),
    ],
    ids=["run-on-call-on", "run-on-call-off", "run-off-call-on", "run-off-call-off"],
)
@pytest.mark.asyncio
async def test_a_put_s_own_concurrency_wins_over_the_run_s(
    run_on: bool, call: bool, most: int
) -> None:
    """The call's value sizes the files in flight in all four combinations.

    ``run-off-call-on`` is the one a second reader of the run's setting got
    wrong: the fan-out started the files together and a budget sized from the
    run let one through at a time.
    """
    binding = install_policy(RunPolicy(concurrency=run_on))
    try:
        assert await _most_in_flight(lambda f: _put_five(f, call)) == most
    finally:
        reset_binding(binding)


@pytest.mark.parametrize(("concurrency", "limit"), [(True, 3), (False, 1)])
def test_the_in_flight_limit_is_the_call_s_not_the_run_s(
    no_concurrency: None, concurrency: bool, limit: int
) -> None:
    assert _three_at_once().in_flight_limit(concurrency=concurrency) == limit


@pytest.mark.asyncio
async def test_overlapping_puts_that_are_not_concurrent_take_turns(no_concurrency: None) -> None:
    """A caller's own gather of puts on one object, in a run without concurrency."""
    flight = _Flight()
    backend = _three_at_once(flight)

    async def one_put(name: str) -> None:
        await backend.put_files(src_files=[Path(name)], dest_dir=Path("/d"), show_progress=False)

    await asyncio.gather(*(one_put(f"/src/{n}") for n in "abc"))
    assert flight.most == 1


@pytest.mark.asyncio
async def test_overlapping_concurrent_puts_share_the_object_s_budget() -> None:
    flight = _Flight()
    backend = _three_at_once(flight)

    async def one_put(n: int) -> None:
        await backend.put_files(
            src_files=[Path(f"/src/{n}a"), Path(f"/src/{n}b")],
            dest_dir=Path("/d"),
            show_progress=False,
        )

    await asyncio.gather(*(one_put(n) for n in range(3)))
    assert flight.most == 3


def test_a_transfer_limit_is_refused_below_one() -> None:
    from otto.host.transfer.base import resolve_concurrency_limit

    with pytest.raises(ValueError, match="must be at least 1"):
        resolve_concurrency_limit(0, derived=4, option="nc_options.max")


def test_building_a_transfer_limit_does_not_read_the_run_setting(no_concurrency: None) -> None:
    from otto.host.transfer.base import resolve_concurrency_limit

    assert resolve_concurrency_limit(6, derived=4, option="nc_options.max") == 6
    assert resolve_concurrency_limit(None, derived=4, option="nc_options.max") == 4


def test_a_transfer_limit_is_the_configured_or_derived_one_with_concurrency() -> None:
    from otto.host.transfer.base import resolve_concurrency_limit

    assert resolve_concurrency_limit(6, derived=4, option="nc_options.max") == 6
    assert resolve_concurrency_limit(None, derived=4, option="nc_options.max") == 4


async def _most_in_flight(
    drive: "Callable[[_Flight], Coroutine[Any, Any, Any]]",
) -> int:
    flight = _Flight()
    await drive(flight)
    return flight.most


@pytest.mark.asyncio
async def test_the_check_helpers_take_hosts_one_after_another_without_concurrency(
    no_concurrency: None,
) -> None:
    from otto.check.hosts import alongside, on_every_host

    assert await _most_in_flight(lambda f: on_every_host(f.branch(n) for n in "abc")) == 1
    assert await _most_in_flight(lambda f: alongside(f.branch("a"), f.branch("b"))) == 1


@pytest.mark.asyncio
async def test_the_check_helpers_run_hosts_at_once_with_concurrency() -> None:
    from otto.check.hosts import alongside, on_every_host

    assert await _most_in_flight(lambda f: on_every_host(f.branch(n) for n in "abc")) == 3
    both = await alongside(_Flight().branch("a"), _Flight().branch("b"))
    assert (both.first, both.second) == ("a", "b")


@pytest.mark.asyncio
async def test_results_gather_awaits_in_argument_order_without_concurrency(
    no_concurrency: None,
) -> None:
    from otto.result import CommandResult, Results
    from otto.utils import Status

    flight = _Flight()

    async def command(name: str) -> CommandResult:
        await flight.branch(name)
        return CommandResult(status=Status.Success, command=name, retcode=0)

    gathered = await Results.gather(command("a"), command("b"))
    assert [entry.command for entry in gathered] == ["a", "b"]
    assert flight.most == 1


# ---- otto.gather: asyncio.gather's shape over the same helper -----------------


@pytest.mark.parametrize(
    ("run", "call", "most"),
    [(True, None, 3), (False, None, 1), (True, False, 1), (False, True, 3)],
    ids=["run-on", "run-off", "run-on-call-off", "run-off-call-on"],
)
@pytest.mark.asyncio
async def test_otto_gather_follows_the_run_and_its_own_concurrency_wins(
    run: bool, call: "bool | None", most: int
) -> None:
    import otto

    binding = install_policy(RunPolicy(concurrency=run))
    try:
        flight = _Flight()
        results = await otto.gather(*(flight.branch(n) for n in "abc"), concurrency=call)
    finally:
        reset_binding(binding)
    assert results == ["a", "b", "c"]
    assert flight.most == most
    if most == 1:
        assert flight.started == flight.finished == ["a", "b", "c"]


@MODES
@pytest.mark.asyncio
async def test_otto_gather_takes_return_exceptions_as_asyncio_gather_does(
    concurrency: bool,
) -> None:
    import otto

    flight = _Flight()
    boom = ValueError("b")
    results = await otto.gather(
        flight.branch("a"),
        flight.branch("b", fail=boom),
        flight.branch("c"),
        return_exceptions=True,
        concurrency=concurrency,
    )
    assert results == ["a", boom, "c"]


@MODES
@pytest.mark.asyncio
async def test_otto_gather_raises_the_first_failure_and_leaves_nothing_running(
    concurrency: bool,
) -> None:
    import otto

    flight = _Flight()
    with pytest.raises(ValueError, match="a"):
        await otto.gather(
            flight.branch("a", fail=ValueError("a")), flight.branch("b"), concurrency=concurrency
        )
    assert flight.in_flight == 0


@pytest.mark.asyncio
async def test_otto_gather_of_nothing_is_an_empty_list() -> None:
    import otto

    assert await otto.gather() == []


@pytest.mark.asyncio
async def test_a_task_given_to_otto_gather_is_already_running_so_only_the_wait_is_ordered(
    no_concurrency: None,
) -> None:
    """Why the docs say to pass coroutines: a started task cannot be held back."""
    import otto

    flight = _Flight()
    tasks = [asyncio.create_task(flight.branch(n)) for n in "ab"]
    assert await otto.gather(*tasks) == ["a", "b"]
    assert flight.most == 2


@MODES
@pytest.mark.asyncio
async def test_the_same_awaitable_given_twice_runs_once_and_fills_both_slots(
    concurrency: bool,
) -> None:
    """As ``asyncio.gather`` does: an awaitable is one piece of work, however often it is named."""
    import otto

    flight = _Flight()
    twice = flight.branch("a")
    results = await otto.gather(twice, flight.branch("b"), twice, concurrency=concurrency)
    assert results == ["a", "b", "a"]
    assert flight.started.count("a") == 1


def test_otto_gather_is_the_helper_s_and_is_exported_lazily() -> None:
    import otto
    from otto.fan_out import gather

    assert otto.gather is gather
    assert "gather" in otto.__all__
    assert "gather" not in vars(otto)


# ---- the import budget: nothing loads this module until it fans out ----------


def test_no_otto_module_imports_fan_out_at_module_level():
    """A top-level import would load this module on every surface that loads its importer."""
    import ast
    from pathlib import Path

    import otto

    root = Path(otto.__file__).parent
    eager = [
        f"{path.relative_to(root)}:{node.lineno}"
        for path in sorted(root.rglob("*.py"))
        for node in ast.parse(path.read_text()).body
        if isinstance(node, ast.ImportFrom | ast.Import)
        and (
            (isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[-1] == "fan_out")
            or any(alias.name.split(".")[-1] == "fan_out" for alias in node.names)
        )
    ]
    assert eager == []


# ── lanes: the one place a log lane is set ───────────────────────────────────


async def _lane_seen() -> str:
    from otto.logger.formatters import current_lane

    await asyncio.sleep(0)
    return current_lane()


@MODES
@pytest.mark.asyncio
async def test_a_named_branch_runs_in_its_lane_and_the_caller_keeps_its_own(
    concurrency: bool,
) -> None:
    from otto.logger.formatters import MAIN_LANE, current_lane

    seen = await fan_out(
        [_lane_seen(), _lane_seen()], lanes=["test1", "test2"], concurrency=concurrency
    )

    assert seen == ["test1", "test2"]
    assert current_lane() == MAIN_LANE


@MODES
@pytest.mark.asyncio
async def test_a_fan_out_inside_a_branch_nests_its_lanes(concurrency: bool) -> None:
    async def host() -> list[str]:
        return await fan_out(
            [_lane_seen(), _lane_seen()], lanes=["a", "b"], concurrency=concurrency
        )

    seen = await fan_out([host(), host()], lanes=["test1", "test2"], concurrency=concurrency)

    assert seen == [["test1/a", "test1/b"], ["test2/a", "test2/b"]]


@MODES
@pytest.mark.asyncio
async def test_an_unnamed_fan_out_stays_in_the_callers_lane(concurrency: bool) -> None:
    async def host() -> list[str]:
        return await fan_out([_lane_seen(), _lane_seen()], concurrency=concurrency)

    assert await fan_out([host()], lanes=["test1"], concurrency=concurrency) == [["test1", "test1"]]


@MODES
@pytest.mark.asyncio
async def test_a_failed_branch_leaves_the_callers_lane_as_it_was(concurrency: bool) -> None:
    from otto.logger.formatters import MAIN_LANE, current_lane

    async def boom() -> str:
        raise RuntimeError("no")

    with pytest.raises(RuntimeError):
        await fan_out([boom()], lanes=["test1"], concurrency=concurrency)

    assert current_lane() == MAIN_LANE


@MODES
@pytest.mark.asyncio
async def test_a_task_started_in_a_branch_inherits_its_lane(concurrency: bool) -> None:
    async def host() -> str:
        return await asyncio.ensure_future(_lane_seen())

    assert await fan_out([host()], lanes=["test1"], concurrency=concurrency) == ["test1"]


@pytest.mark.asyncio
async def test_lanes_that_do_not_name_each_branch_are_refused_and_nothing_starts() -> None:
    flight = _Flight()

    with pytest.raises(ValueError, match="1 lanes for 2 branches"):
        await fan_out([flight.branch("a"), flight.branch("b")], lanes=["only"])

    assert flight.started == []


@pytest.mark.asyncio
async def test_recancel_branches_take_lanes_too() -> None:
    seen = await fan_out([_lane_seen(), _lane_seen()], lanes=["x", "y"], recancel=True)

    assert seen == ["x", "y"]


@pytest.mark.asyncio
async def test_a_named_branch_cancelled_before_it_starts_is_not_left_never_awaited() -> None:
    """A fan-out cancelled as its branches are about to start closes each named branch.

    The lane wrapper is what the task holds, so a cancel before the task's
    first step ends the wrapper without ever reaching the branch inside it.
    """
    import gc
    import warnings

    async def never_started() -> None:  # pragma: no cover - the point is that it does not run
        await asyncio.sleep(0)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        whole = asyncio.ensure_future(
            fan_out([never_started(), never_started()], lanes=["a", "b"], concurrency=True)
        )
        await asyncio.sleep(0)  # the branch tasks exist and have not run yet
        whole.cancel()
        with pytest.raises(asyncio.CancelledError):
            await whole
        del whole
        gc.collect()
    assert [str(w.message) for w in caught if "never awaited" in str(w.message)] == []
