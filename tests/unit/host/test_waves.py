"""The wave runner: layers, barriers, concurrency across hosts, selection by position (#1612).

Fakes only. Each fake host records ``(host, item, step, edge)`` events into one
shared log with an ``asyncio.sleep(0)`` between ``start`` and ``end``, so two
hosts running a step concurrently interleave in the log, and a serial runner
does not.
"""

import asyncio

import pytest

from otto.host.host import BaseHost
from otto.host.product import Product
from otto.host.toolchain import Toolchain
from otto.host.waves import (
    distinct_orders,
    in_wave,
    install_layers,
    uninstall_layers,
    wave_orders,
)
from otto.result import CommandNotRunError, NotRunResult, Result
from otto.utils import Status

Event = tuple[str, str, str, str]


class _P(Product):
    def __init__(self, name: str, order: int = 0, owner: str | None = None) -> None:
        self.name = name
        self.install_order = order
        self.owner = owner
        self.seen: list[str] = []

    async def stage(self, host):
        self.seen.append("stage")
        return Result(status=Status.Success)

    async def is_installed(self, host):
        return False

    async def install(self, host):
        self.seen.append("install")
        return Result(status=Status.Success)

    async def uninstall(self, host):
        self.seen.append("uninstall")
        return Result(status=Status.Success)


def _fail(what: str) -> Result:
    return Result(status=Status.Failed, msg=what)


class _Bare(BaseHost):
    """The smallest BaseHost: identity and products; nothing here contacts a host."""

    def __init__(self, host_id: str, products: list[Product]) -> None:
        self.id = host_id
        self.products = list(products)
        self.dev_tools = []
        self.debug_log_globs = []
        self.toolchain = Toolchain()

    async def _exec_one(self, *a, **k):  # pragma: no cover - the runner never runs a command
        raise AssertionError("the runner contacted the host")

    async def get(self, *a, **k):  # pragma: no cover - transfer is not under test
        raise NotImplementedError

    async def put(self, *a, **k):  # pragma: no cover - transfer is not under test
        raise NotImplementedError


class _Fake(_Bare):
    """A host whose runner-facing steps record into a shared event list.

    ``outcomes`` maps ``(product, step)`` to a Result to return or an
    exception to raise; anything absent succeeds.
    """

    events: list[Event]
    outcomes: dict[tuple[str, str], object]
    installed: set[str]

    async def _event(self, item: str, step: str) -> Result:
        self.events.append((self.id, item, step, "start"))
        await asyncio.sleep(0)
        self.events.append((self.id, item, step, "end"))
        outcome = self.outcomes.get((item, step))
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome if isinstance(outcome, Result) else Result(status=Status.Success)

    async def _not_installed(self, owner):
        await self._event("*", "check")
        return [p for p in self._owned_products(owner) if p.name not in self.installed]

    async def _stage_each(self, products):
        for p in products:
            result = await self._event(p.name, "stage")
            if not result.is_ok:
                return result
        return Result(status=Status.Success)

    async def install_product(self, product):
        return await self._event(product.name, "install")

    async def uninstall_product(self, product):
        return await self._event(product.name, "uninstall")

    async def get_product_logs(self, *, dest=None, owner=None):
        return await self._event("*", "plogs")

    async def get_debug_logs(self, *, dest=None):
        return await self._event("*", "dlogs")


def _host(
    hid: str,
    products: list[Product],
    log: list[Event],
    *,
    outcomes: dict[tuple[str, str], object] | None = None,
    installed: tuple[str, ...] = (),
) -> _Fake:
    host = _Fake(hid, products)
    host.events = log
    host.outcomes = dict(outcomes or {})
    host.installed = set(installed)
    return host


def _idx(log: list[Event], host: str, item: str, step: str, edge: str) -> int:
    return log.index((host, item, step, edge))


def _overlap(log: list[Event], a: tuple[str, str, str], b: tuple[str, str, str]) -> bool:
    """Each of *a* and *b* starts before the other ends."""
    return _idx(log, *a, "start") < _idx(log, *b, "end") and _idx(log, *b, "start") < _idx(
        log, *a, "end"
    )


def _steps(log: list[Event], step: str) -> list[Event]:
    return [e for e in log if e[2] == step]


def _started(log: list[Event], step: str) -> list[tuple[str, str]]:
    return [(e[0], e[1]) for e in log if e[2] == step and e[3] == "start"]


# ---- grouping helpers ---------------------------------------------------------


def test_wave_orders_sorted_distinct():
    ps = [_P("a", 1), _P("b", -1), _P("c", 1), _P("d", 0)]
    assert wave_orders(ps) == [-1, 0, 1]


def test_in_wave_keeps_declaration_order():
    ps = [_P("a", 1), _P("b", 0), _P("c", 1)]
    assert [p.name for p in in_wave(ps, 1)] == ["a", "c"]


def test_distinct_orders_is_owner_scoped():
    log: list[Event] = []
    a = _host("A", [_P("a", 0, "x"), _P("b", 2, "y")], log)
    b = _host("B", [_P("c", 1, "x")], log)
    assert distinct_orders([a, b], "x") == 2
    assert distinct_orders([a, b], None) == 3


def test_distinct_orders_reads_the_hosts_own_owned_products():
    """A class that specialises ``_owned_products`` is counted as the runner walks it."""

    class _Narrow(_Fake):
        def _owned_products(self, owner):
            return [p for p in super()._owned_products(owner) if p.install_order == 0]

    log: list[Event] = []
    a = _Narrow("A", [_P("a", 0), _P("hidden", 5)])
    a.events, a.outcomes, a.installed = log, {}, set()
    assert distinct_orders([a], None) == 1


# ---- install -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_chris_example_two_hosts():
    log: list[Event] = []
    a = _host("A", [_P("p0", 0)], log)
    b = _host("B", [_P("p1a", 1)], log)
    c = _host("C", [_P("p1b", 1)], log)
    results = await install_layers([a, b, c], owner=None)
    assert all(r.status is Status.Success for r in results.values())
    p0_end = _idx(log, "A", "p0", "install", "end")
    assert p0_end < _idx(log, "B", "p1a", "install", "start")
    assert p0_end < _idx(log, "C", "p1b", "install", "start")
    assert _overlap(log, ("B", "p1a", "install"), ("C", "p1b", "install"))


@pytest.mark.asyncio
async def test_one_host_runs_one_at_a_time():
    log: list[Event] = []
    h = _host("A", [_P("a"), _P("b"), _P("c")], log)
    await install_layers([h], owner=None)
    installs = _steps(log, "install")
    assert [(e[1], e[3]) for e in installs] == [
        ("a", "start"),
        ("a", "end"),
        ("b", "start"),
        ("b", "end"),
        ("c", "start"),
        ("c", "end"),
    ]


@pytest.mark.asyncio
async def test_layers_are_barriers():
    log: list[Event] = []
    a = _host("A", [_P("a1", 0), _P("a2", 1)], log)
    b = _host("B", [_P("b1", 0)], log)
    await install_layers([a, b], owner=None)
    last_check_end = max(i for i, e in enumerate(log) if e[2] == "check" and e[3] == "end")
    first_stage = min(i for i, e in enumerate(log) if e[2] == "stage" and e[3] == "start")
    last_stage_end = max(i for i, e in enumerate(log) if e[2] == "stage" and e[3] == "end")
    first_install = min(i for i, e in enumerate(log) if e[2] == "install" and e[3] == "start")
    assert last_check_end < first_stage
    assert last_stage_end < first_install


@pytest.mark.asyncio
async def test_check_and_stage_overlap_across_hosts():
    log: list[Event] = []
    a = _host("A", [_P("a")], log)
    b = _host("B", [_P("b")], log)
    await install_layers([a, b], owner=None)
    assert _overlap(log, ("A", "*", "check"), ("B", "*", "check"))
    assert _overlap(log, ("A", "a", "stage"), ("B", "b", "stage"))


@pytest.mark.asyncio
async def test_a_failed_check_drops_only_that_host():
    """Spec goal 6 (Chris, 2026-12-04): a host whose check raises drops out; the others install."""
    log: list[Event] = []
    a = _host("A", [_P("a0", 0), _P("a1", 1)], log)
    b = _host("B", [_P("b")], log, outcomes={("*", "check"): RuntimeError("probe broke")})
    results = await install_layers([a, b], owner=None)
    assert _started(log, "stage") == [("A", "a0"), ("A", "a1")]
    assert _started(log, "install") == [("A", "a0"), ("A", "a1")]
    assert results["A"].status is Status.Success
    assert results["B"].status is Status.Error
    assert "probe broke" in results["B"].msg


@pytest.mark.asyncio
async def test_a_failed_stage_drops_only_that_host():
    """Spec goal 6 (Chris, 2026-12-04): a host whose stage fails drops out; the others install."""
    log: list[Event] = []
    bad = _fail("stage broke")
    a = _host("A", [_P("a0", 0), _P("a1", 1)], log)
    b = _host("B", [_P("b0", 0), _P("b1", 1)], log, outcomes={("b0", "stage"): bad})
    results = await install_layers([a, b], owner=None)
    assert _started(log, "install") == [("A", "a0"), ("A", "a1")]
    assert results["B"] is bad
    assert results["A"].status is Status.Success


@pytest.mark.asyncio
async def test_a_failed_check_on_the_order_0_host_does_not_stop_later_waves():
    """Spec goal 6 (Chris, 2026-12-04): only an install failure stops later waves, not a check."""
    log: list[Event] = []
    a = _host("A", [_P("p0", 0)], log, outcomes={("*", "check"): RuntimeError("unreachable")})
    b = _host("B", [_P("p1a", 1)], log)
    c = _host("C", [_P("p1b", 1)], log)
    results = await install_layers([a, b, c], owner=None)
    assert sorted(_started(log, "install")) == [("B", "p1a"), ("C", "p1b")]
    assert results["A"].status is Status.Error
    assert results["B"].status is Status.Success
    assert results["C"].status is Status.Success


@pytest.mark.asyncio
async def test_stage_only_after_a_failed_check():
    """Spec goal 6 (Chris, 2026-12-04): stage_only stages the hosts left, and installs nothing."""
    log: list[Event] = []
    a = _host("A", [_P("a")], log)
    b = _host("B", [_P("b")], log, outcomes={("*", "check"): RuntimeError("probe broke")})
    results = await install_layers([a, b], owner=None, stage_only=True)
    assert _started(log, "stage") == [("A", "a")]
    assert _steps(log, "install") == []
    assert results["A"].status is Status.Success
    assert results["B"].status is Status.Error


@pytest.mark.asyncio
async def test_a_raised_product_logs_its_outcome_line_and_traceback(caplog):
    """A product step that raises still gets its outcome line; the traceback is at debug level."""
    lines: list[str] = []
    log: list[Event] = []
    a = _host("A", [_P("a"), _P("b")], log, outcomes={("a", "install"): ValueError("kaput")})
    a.outcomes[("b", "uninstall")] = OSError("gone")
    a._log_command = lambda text, *_, **__: lines.append(text)  # type: ignore[method-assign]
    with caplog.at_level("DEBUG", logger="otto.host.waves"):
        await install_layers([a], owner=None)
        await uninstall_layers([a], owner=None)
    assert f"a: error — a: {ValueError('kaput')!r}" in lines
    assert f"b: error — b: {OSError('gone')!r}" in lines
    raised = [r for r in caplog.records if r.name == "otto.host.waves"]
    assert [r.getMessage() for r in raised] == [
        "A: the a install raised",
        "A: the b uninstall raised",
    ]
    assert all(r.levelname == "DEBUG" and r.exc_info for r in raised)


@pytest.mark.asyncio
async def test_a_raised_check_and_log_haul_log_a_traceback(caplog):
    """A check or log haul that raises leaves a debug traceback, not only its repr."""
    log: list[Event] = []
    a = _host("A", [_P("a")], log, outcomes={("*", "check"): RuntimeError("probe broke")})
    b = _host("B", [_P("b")], log, outcomes={("*", "plogs"): OSError("no logs")})
    with caplog.at_level("DEBUG", logger="otto.host.waves"):
        await install_layers([a], owner=None)
        await uninstall_layers([b], owner=None)
    raised = [(r.getMessage(), r.exc_info is not None) for r in caplog.records]
    assert ("A: the check raised", True) in raised
    assert ("B: the product log haul raised", True) in raised


@pytest.mark.asyncio
async def test_stage_only():
    log: list[Event] = []
    a = _host("A", [_P("a", 0), _P("a2", 3)], log)
    b = _host("B", [_P("b", 1)], log)
    results = await install_layers([a, b], owner=None, stage_only=True)
    assert sorted(_started(log, "stage")) == [("A", "a"), ("A", "a2"), ("B", "b")]
    assert _steps(log, "install") == []
    assert all(r.status is Status.Success for r in results.values())


@pytest.mark.asyncio
async def test_by_default_a_failed_host_drops_out_and_the_others_carry_on():
    """Spec goal 6 (Chris, 2026-12-04): halt_install_on_failure false, B's wave 1 installs."""
    log: list[Event] = []
    bad = _fail("a0 broke")
    a = _host("A", [_P("a0", 0), _P("a1", 1), _P("a2", 2)], log, outcomes={("a0", "install"): bad})
    b = _host("B", [_P("b0", 0), _P("b1", 1), _P("b2", 2)], log)
    results = await install_layers([a, b], owner=None)
    assert _started(log, "install") == [("A", "a0"), ("B", "b0"), ("B", "b1"), ("B", "b2")]
    assert results["A"] is bad
    assert results["B"].status is Status.Success


@pytest.mark.asyncio
async def test_a_host_that_fails_in_a_later_wave_drops_out_of_the_waves_after_it():
    """Spec goal 6: a failure in wave 1 stops the host's wave 2, not the other host's."""
    log: list[Event] = []
    bad = _fail("a1 broke")
    a = _host("A", [_P("a0", 0), _P("a1", 1), _P("a2", 2)], log, outcomes={("a1", "install"): bad})
    b = _host("B", [_P("b2", 2)], log)
    results = await install_layers([a, b], owner=None)
    assert _started(log, "install") == [("A", "a0"), ("A", "a1"), ("B", "b2")]
    assert results["A"] is bad
    assert results["B"].status is Status.Success


@pytest.mark.asyncio
async def test_failure_stops_later_waves():
    """Spec goal 6, halt_install_on_failure true: no wave-1 product starts on any host."""
    log: list[Event] = []
    bad = _fail("a0 broke")
    a = _host("A", [_P("a0", 0), _P("a1", 1)], log, outcomes={("a0", "install"): bad})
    b = _host("B", [_P("b0", 0), _P("b1", 1)], log)
    results = await install_layers([a, b], owner=None, halt_on_failure=True)
    assert ("B", "b0", "install", "end") in log
    assert [e for e in _steps(log, "install") if e[1] in ("a1", "b1")] == []
    assert results["A"] is bad
    assert results["B"].status is Status.Skipped
    assert results["B"].msg == "install of b1: stopped after a failure on another host"


@pytest.mark.asyncio
async def test_exception_is_a_failure():
    log: list[Event] = []
    a = _host("A", [_P("a")], log, outcomes={("a", "install"): ValueError("kaput")})
    b = _host("B", [_P("b")], log)
    results = await install_layers([a, b], owner=None)
    assert results["A"].status is Status.Error
    assert results["A"].msg == f"a: {ValueError('kaput')!r}"
    assert ("B", "b", "install", "end") in log
    assert results["B"].status is Status.Success


@pytest.mark.asyncio
async def test_host_with_nothing_in_a_wave():
    log: list[Event] = []
    a = _host("A", [_P("a", 0)], log)
    b = _host("B", [_P("b0", 0), _P("b1", 1)], log)
    results = await asyncio.wait_for(install_layers([a, b], owner=None), timeout=5)
    assert all(r.status is Status.Success for r in results.values())
    assert ("B", "b1", "install", "end") in log


@pytest.mark.asyncio
async def test_all_installed_runs_nothing():
    log: list[Event] = []
    a = _host("A", [_P("a")], log, installed=("a",))
    b = _host("B", [_P("b")], log, installed=("b",))
    results = await install_layers([a, b], owner=None)
    assert _steps(log, "stage") == []
    assert _steps(log, "install") == []
    assert all(r.status is Status.Success for r in results.values())


@pytest.mark.asyncio
async def test_dry_run_results_reduced_by_status():
    log: list[Event] = []
    nr = NotRunResult(status=Status.NotRun, command="true", retcode=-1, host_name="A")
    with pytest.raises(CommandNotRunError):  # the poison pill this test relies on
        _ = nr.output
    # NotRun is not ok: a declined step takes the failure arm, read by status only.
    a = _host("A", [_P("a", 0)], log, outcomes={("a", "stage"): nr})
    results = await install_layers([a], owner=None)
    assert results["A"] is nr
    assert _steps(log, "install") == []

    log.clear()
    a = _host("A", [_P("a", 0), _P("a1", 1)], log, outcomes={("a", "install"): nr})
    results = await install_layers([a], owner=None)
    assert results["A"] is nr
    assert _started(log, "install") == [("A", "a")]

    log.clear()
    a = _host("A", [_P("a"), _P("b")], log, outcomes={("b", "uninstall"): nr, ("*", "plogs"): nr})
    down = await uninstall_layers([a], owner=None)
    assert down["A"] is nr
    assert sorted(e[1] for e in _started(log, "uninstall")) == ["a", "b"]


@pytest.mark.asyncio
async def test_negative_orders_first():
    log: list[Event] = []
    a = _host("A", [_P("zero", 0), _P("neg", -1)], log)
    await install_layers([a], owner=None)
    assert [e[1] for e in _started(log, "install")] == ["neg", "zero"]


@pytest.mark.asyncio
async def test_install_owner_scoped():
    log: list[Event] = []
    a = _host("A", [_P("mine", 0, "x"), _P("theirs", 0, "y")], log)
    await install_layers([a], owner="x")
    assert _started(log, "install") == [("A", "mine")]


# ---- uninstall -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_uninstall_reverses():
    log: list[Event] = []
    a = _host("A", [_P("a0", 0), _P("a1", 1), _P("a0b", 0)], log)
    b = _host("B", [_P("b1", 1)], log)
    await uninstall_layers([a, b], owner=None)
    a_order = [e[1] for e in _started(log, "uninstall") if e[0] == "A"]
    assert a_order == ["a1", "a0b", "a0"]
    b1_end = _idx(log, "B", "b1", "uninstall", "end")
    assert b1_end < _idx(log, "A", "a0b", "uninstall", "start")


@pytest.mark.asyncio
async def test_uninstall_best_effort():
    log: list[Event] = []
    bad = _fail("a1 broke")
    a = _host("A", [_P("a0", 0), _P("a1", 1)], log, outcomes={("a1", "uninstall"): bad})
    b = _host("B", [_P("b0", 0)], log)
    results = await uninstall_layers([a, b], owner=None)
    assert ("A", "a0", "uninstall", "end") in log
    assert ("B", "b0", "uninstall", "end") in log
    assert results["A"] is bad
    assert results["B"].status is Status.Success


@pytest.mark.asyncio
async def test_uninstall_exception_continues_on_host():
    log: list[Event] = []
    a = _host("A", [_P("a"), _P("b")], log, outcomes={("b", "uninstall"): OSError("gone")})
    results = await uninstall_layers([a], owner=None)
    assert ("A", "a", "uninstall", "start") in log
    assert ("A", "*", "dlogs", "end") in log
    assert results["A"].status is Status.Error
    assert results["A"].msg == f"b: {OSError('gone')!r}"


@pytest.mark.asyncio
async def test_uninstall_selects_by_position():
    log: list[Event] = []
    fa, fb = _fail("a broke"), _fail("b broke")
    a = _host(
        "A", [_P("a"), _P("b")], log, outcomes={("a", "uninstall"): fa, ("b", "uninstall"): fb}
    )
    results = await uninstall_layers([a], owner=None)
    assert [e[1] for e in _started(log, "uninstall")] == ["b", "a"]
    assert results["A"] is fa


@pytest.mark.asyncio
async def test_uninstall_after_failed_log_haul():
    log: list[Event] = []
    haul = _fail("haul broke")
    a = _host("A", [_P("a"), _P("b")], log, outcomes={("*", "plogs"): haul})
    results = await uninstall_layers([a], owner=None)
    assert sorted(e[1] for e in _started(log, "uninstall")) == ["a", "b"]
    assert results["A"] is haul

    log.clear()
    prod = _fail("b broke")
    a = _host(
        "A", [_P("a"), _P("b")], log, outcomes={("*", "plogs"): haul, ("b", "uninstall"): prod}
    )
    results = await uninstall_layers([a], owner=None)
    assert results["A"] is prod


@pytest.mark.asyncio
async def test_uninstall_logs_once_before_first_wave():
    log: list[Event] = []
    a = _host("A", [_P("a0", 0), _P("a1", 1)], log)
    b = _host("B", [_P("b0", 0)], log)
    await uninstall_layers([a, b], owner=None, get_debug_logs=False)
    assert [e[0] for e in _started(log, "plogs")] == ["A", "B"]
    last_plogs = max(i for i, e in enumerate(log) if e[2] == "plogs")
    first_uninstall = min(i for i, e in enumerate(log) if e[2] == "uninstall")
    assert last_plogs < first_uninstall
    assert _steps(log, "dlogs") == []

    log.clear()
    await uninstall_layers([a, b], owner=None, get_product_logs=False)
    assert _steps(log, "plogs") == []
    first_dlogs = min(i for i, e in enumerate(log) if e[2] == "dlogs")
    last_uninstall = max(i for i, e in enumerate(log) if e[2] == "uninstall")
    assert last_uninstall < first_dlogs
    assert sorted(e[0] for e in _started(log, "dlogs")) == ["A", "B"]


# ---- the per-product seam ------------------------------------------------------


class _Routed(_Bare):
    calls: list[tuple[str, str]]

    async def install_product(self, product):
        self.calls.append(("install", product.name))
        return Result(status=Status.Success)

    async def uninstall_product(self, product):
        self.calls.append(("uninstall", product.name))
        return Result(status=Status.Success)


@pytest.mark.asyncio
async def test_runner_routes_through_host_steps(tmp_path, monkeypatch):
    a, b = _P("a", 1), _P("b", 0)
    host = _Routed("R", [a, b])
    host.calls = []
    monkeypatch.setattr(host, "get_product_logs", _ok_step)
    monkeypatch.setattr(host, "get_debug_logs", _ok_step)
    await install_layers([host], owner=None)
    await uninstall_layers([host], owner=None)
    assert host.calls == [
        ("install", "b"),
        ("install", "a"),
        ("uninstall", "a"),
        ("uninstall", "b"),
    ]
    assert a.seen == ["stage"]
    assert b.seen == ["stage"]


async def _ok_step(**_kwargs: object) -> Result:
    return Result(status=Status.Success)


# ---- review follow-ups ---------------------------------------------------------


@pytest.mark.asyncio
async def test_a_host_stops_at_its_own_first_failure():
    log: list[Event] = []
    bad = _fail("a broke")
    a = _host("A", [_P("a"), _P("b")], log, outcomes={("a", "install"): bad})
    b = _host("B", [_P("c")], log)
    results = await install_layers([a, b], owner=None)
    assert ("A", "b", "install", "start") not in log
    assert ("B", "c", "install", "end") in log
    assert results["A"] is bad
    assert results["B"].status is Status.Success


@pytest.mark.asyncio
async def test_positions_are_per_host():
    log: list[Event] = []
    shared = _P("s")
    a_x, a_s = _fail("A x broke"), _fail("A s broke")
    b_s, b_y = _fail("B s broke"), _fail("B y broke")
    a = _host(
        "A", [_P("x"), shared], log, outcomes={("x", "uninstall"): a_x, ("s", "uninstall"): a_s}
    )
    b = _host(
        "B", [shared, _P("y")], log, outcomes={("s", "uninstall"): b_s, ("y", "uninstall"): b_y}
    )
    results = await uninstall_layers([a, b], owner=None)
    assert results["A"] is a_x
    assert results["B"] is b_s


@pytest.mark.asyncio
async def test_carry_on_reports_the_failure_by_fleet_order_not_by_time():
    """Spec goal 6: B (later in the fleet) fails in wave 0, A in wave 1; A's failure is reported."""
    from otto.project.actions import _reduce_results

    log: list[Event] = []
    a = _host("A", [_P("a0", 0), _P("a1", 1)], log, outcomes={("a1", "install"): _fail("a1 broke")})
    b = _host("B", [_P("b0", 0), _P("b1", 1)], log, outcomes={("b0", "install"): _fail("b0 broke")})
    results = await install_layers([a, b], owner=None)
    assert _idx(log, "B", "b0", "install", "end") < _idx(log, "A", "a1", "install", "start")
    assert ("B", "b1", "install", "start") not in log
    assert list(results) == ["A", "B"]
    reduced = _reduce_results(dict(results))
    assert reduced.status is Status.Failed
    assert reduced.msg.startswith("host 'A'"), reduced.msg
    assert "a1 broke" in reduced.msg


@pytest.mark.asyncio
async def test_hosts_stopped_by_another_host_report_skipped():
    """Spec goal 6, halt_install_on_failure true: a host left is Skipped, the failure reduced."""
    from otto.project.actions import _reduce_results

    log: list[Event] = []
    a = _host("A", [_P("a0", 0), _P("a1", 1)], log)
    b = _host("B", [_P("b0", 0)], log, outcomes={("b0", "install"): _fail("b0 broke")})
    c = _host("C", [_P("c0", 0)], log)
    results = await install_layers([a, b, c], owner=None, halt_on_failure=True)
    assert results["A"].status is Status.Skipped
    assert results["A"].is_ok
    assert results["A"].msg == "install of a1: stopped after a failure on another host"
    assert results["B"].status is Status.Failed
    assert results["C"].status is Status.Success
    reduced = _reduce_results(dict(results))
    assert reduced.status is Status.Failed
    assert "b0 broke" in reduced.msg
