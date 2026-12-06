"""Tier 1 stability tests for ``SessionManager`` — pure asyncio, no real transports.

Targets the three race hotspots in :mod:`otto.host.session`:
``_exec_pools``, ``_named_sessions`` get-or-create, and
``_ensure_session()`` default-session recreation.

The lock fixes these tests were written to diagnose have since landed, so
the module runs green; each test now stands as a regression guard for the
behaviour its own docstring describes.

No assertion here reads elapsed wall-clock time. Each one observes the
structural fact it is actually about — session identity, factory creation
counts, peak connect overlap, the backoff duration the retry really slept —
so a loaded gate cannot counterfeit a failure. Two of them used to infer
those facts from a clock, and one of those,
``test_exec_pool_connects_concurrently``, was actually counterfeited by load
in the nightly (issue #229); the other's bound was converted alongside it,
before it ever had a sighting.

One assertion's truth is still produced by a timer, and that timer is a
*stimulus*, not a discriminator:
``test_open_session_closes_session_when_init_cancelled`` expects the raise
from a 0.05 s ``wait_for``. Its fake never answers the readiness probe, so
the handshake cannot complete and the timeout is certain to fire; load
pushes that in the safe direction, never toward a false red.

The ``@pytest.mark.timeout(N)`` marks below are runaway guards, and nothing
here passes or fails because of where they sit — so they are held at the 60 s
floor ``tests/unit/test_declared_harness_bounds.py`` declares for this repository,
rather than at a multiple of what a test costs when nothing else is running.
They used to sit at 5 s and 10 s, and issue #305 is what that cost:
``test_exec_pool_high_fanout`` costs 0.05 s (0.14 s worst of 300 consecutive
runs) and was killed at 10 s in the nightly.

One mark is NOT at that floor: ``test_session_manager_property``'s, because
one item there is a whole Hypothesis campaign rather than one unit of work.
Its bound is a raised threshold WITH a derivation — the example count times a
per-example allowance, stated where the test is defined and gated by Part B of
``test_declared_harness_bounds.py`` — rather than a number any measurement of
this test produces; the comment above the campaign says why nothing else is
available. See issue #408 — the fourth visit of this family to this file.

What stalled it was the RUNNER, not contention and not this code, which is
worth writing down because the obvious reading is wrong. In-guest CPU
saturation was measured at only ~1.5x on this test (4 spinners on 4 cores,
load 3.6: 0.21 s worst of 50), nowhere near the ~200x needed. The nightly log
instead shows all four xdist workers AND the controller emitting nothing for
the same 12.63 s and then flushing in a burst, with two sibling workers inside
``test_session_manager_property`` — also a 0.05 s test — for that whole
window. Three unrelated tests in three processes inflating ~200x at the same
instant is a frozen VM (steal or I/O on a shared GitHub runner); no deadlock in
``_exec_pools`` can produce it, and a deadlock could not then have resolved
itself, which this one did, 2.6 s after the alarm.

So the guard was not measuring the pool. It was measuring the hypervisor, which
is the counterfeiting-by-load that #229 removed from the assertions in this
file, arriving instead through the one wall-clock bound those assertions do not
control. No defensible value survives a 12 s freeze; 60 s does. See
:func:`_gather_settled` for the second half of that failure — why the guard
could neither stop the test nor report itself.

Issue #359 is the sequel, and it corrects that last claim: 60 s does NOT
survive a freeze on its own, because a freeze does not only *stop* the clock,
it fires whatever budgets were in flight — and each one that fires costs far
more than the freeze did. ``test_session_manager_property`` carried a 5.0 s
budget on its ``run_default`` op; a ~15 s nightly freeze fired it, and
``run_cmd``'s timeout path runs ``_recover_session``, whose ``confirm_live``
resend loop could not be satisfied by a fake that answered only the readiness
and command markers. Every such recovery therefore ran its full
``_RECOVERY_TIMEOUT`` (5 s) against a 0.07 s test, on a machine that was by
then healthy again — the three sibling xdist workers had resumed at their
normal rate while this one stayed wedged. Both halves are now closed: the fake
answers the recover probe (so a fired budget costs one probe, not five
seconds), and the op no longer imposes a finite budget at all. The general
rule this leaves behind: a test double that implements only the success
protocol does not make timeouts harmless, it makes them maximally expensive,
because the production error path is where the long, patient retries live.
"""

import asyncio
import math
import re
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from otto.host.connections import ConnectionManager
from otto.host.errors import SessionNameInUseError
from otto.host.host import DEFAULT_COMMAND_TIMEOUT
from otto.host.session import _HANDSHAKE_RETRY_BACKOFF, HostSession, SessionManager, ShellSession
from otto.logger.mode import LogMode
from otto.result import CommandResult
from tests._fixtures.fake_shell import probe_marker
from tests._fixtures.loopback_servers import DEVICE_PASSWORD, telnet_host
from tests.unit.host._session_feed import identity_handshake_reply, writes_handshake
from tests.unit.host._sessions import session_manager
from tests.unit.host.test_session import idle_exec_sessions

if TYPE_CHECKING:
    from otto.host.unix_host import UnixHost

pytestmark = pytest.mark.concurrency


async def _gather_settled(*aws: "Awaitable[CommandResult]") -> list[CommandResult | Exception]:
    """``asyncio.gather`` that captures each call's ``Exception`` — and ONLY that.

    ``gather(..., return_exceptions=True)`` captures ``BaseException`` too,
    which silently includes the ``Failed`` that pytest-timeout's signal
    handler raises into whatever coroutine the loop happens to be running.
    That neuters the runaway guard twice over, and nightly #305 was both
    halves at once: the alarm was captured as if it were a return value, so
    (a) it could not stop the test — pytest-timeout arms its alarm ONCE, so a
    swallowed one is gone, and a genuinely deadlocked ``exec()`` would hang
    the run rather than fail it — and (b) the structural assertion downstream
    reported ``1 exec() calls raised``, which reads as exactly the pool
    corruption these tests exist to detect. Nothing had corrupted the pool;
    the runner had stalled (see the module docstring).

    Capturing per child instead of per gather keeps the "how many calls
    raised" count that the assertions want, while letting a control-flow
    escape (``Failed``, ``CancelledError``, ``KeyboardInterrupt``) do what it
    is for: leave immediately, through a gather that is not swallowing it.
    """

    async def capture(aw: "Awaitable[CommandResult]") -> CommandResult | Exception:
        try:
            return await aw
        except Exception as exc:  # noqa: BLE001 — the point: BaseException must NOT be caught
            return exc

    return await asyncio.gather(*(capture(aw) for aw in aws))


# ── Fake session + factory ────────────────────────────────────────────────────


class _StabilityFakeSession(ShellSession):
    """``ShellSession`` that simulates real transport timing.

    ``open_transport()`` and ``close()`` yield to the event loop so concurrent tasks
    can interleave at realistic points. Every command succeeds with
    retcode 0; this module probes the manager, not command flow.
    """

    def __init__(self, instance_id: int) -> None:
        super().__init__()
        self.instance_id = instance_id
        self._read_queue: asyncio.Queue[str] = asyncio.Queue()

    async def open_transport(self) -> None:
        # Yield to mimic real transport setup (TCP+auth in ssh/telnet).
        await asyncio.sleep(0)

    async def write_transport(self, data: str) -> None:
        if writes_handshake(data, self._ready_marker):
            self._read_queue.put_nowait(identity_handshake_reply(self._ready_marker))
        elif self._begin_marker in data:
            self._read_queue.put_nowait(f"{self._begin_marker}\n")
            self._read_queue.put_nowait(f"{self._end_marker_prefix}0__\n")
        elif probe_marker(data) == self._recover_marker:
            # Answer the post-timeout liveness probe (an anchored line ending
            # in ``$?__``, see BashFrame.recover) the way a live shell would —
            # the digits are what prove real execution to ``recover_pattern``.
            # Without this branch every recovery is unsatisfiable and
            # ``confirm_live`` resends until ``_RECOVERY_TIMEOUT`` (5 s)
            # expires, which is how a single fired command budget used to cost
            # 25x this module's whole runtime (issue #359). A fake that answers
            # only the happy protocol does not make timeouts harmless — it
            # makes them maximally expensive, because the error path is where
            # the patient retry budgets live.
            self._read_queue.put_nowait(f"{self._recover_marker}0__\n")

    async def _take_unread(self) -> str:
        return ""

    async def read_transport_until(self, pattern: re.Pattern[str]) -> str:
        buf = ""
        while True:
            chunk = await self._read_queue.get()
            buf += chunk
            if pattern.search(buf):
                return buf

    async def close(self) -> None:
        # Yield to mimic real transport teardown — this is the await point
        # that opens the `_ensure_session()` race window.
        await asyncio.sleep(0)
        self._alive = False
        self._initialized = False


class _Factory:
    """Counting session factory — each call returns a fresh fake."""

    def __init__(self) -> None:
        self.created: list[_StabilityFakeSession] = []

    def __call__(self) -> _StabilityFakeSession:
        session = _StabilityFakeSession(instance_id=len(self.created) + 1)
        self.created.append(session)
        return session

    @property
    def created_count(self) -> int:
        return len(self.created)


def _pooled_exec(mgr: SessionManager, cmd: str):
    """One ``exec`` on the pooled route, which is what a telnet manager plans."""
    return mgr.exec_pooled(cmd=cmd, timeout=DEFAULT_COMMAND_TIMEOUT, log=LogMode.NORMAL)


def _make_mgr(factory: _Factory, term: str = "telnet") -> SessionManager:
    """Build a ``SessionManager`` wired to the factory.

    ``term='telnet'`` makes ``exec()`` go through ``_exec_pools``;
    SSH's ``exec`` bypasses the pool (uses asyncssh ``create_process``
    directly) and isn't relevant to these tests.
    """
    return session_manager(
        # SimpleNamespace duck-types ConnectionManager — we only need `.term`
        # because session_factory short-circuits the connection-based paths.
        connections=cast("ConnectionManager", SimpleNamespace(term=term)),
        session_factory=factory,
    )


class _ConnectOverlapTracker:
    """Records the peak number of ``open_transport()`` calls in flight simultaneously.

    One tracker is shared by every session a :class:`_SlowConnectFactory`
    hands out, so ``peak`` is the largest number of pool connects that were
    ever running at the same moment across the whole fan-out. That count *is*
    the structural property the per-name-lock fix is about, so tests read it
    directly rather than inferring it from elapsed wall-clock time.
    """

    def __init__(self) -> None:
        self.in_flight = 0
        self.peak = 0

    def enter(self) -> None:
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)

    def leave(self) -> None:
        self.in_flight -= 1


class _SlowConnectFakeSession(_StabilityFakeSession):
    """Fake session with a configurable, non-trivial ``open_transport()`` delay.

    Real telnet ``exec()`` pool sessions spend ~1-2 s in the connect
    handshake, and sleeping for ``connect_delay`` inside ``open_transport()`` keeps the
    fake faithful to that: each concurrent connect is parked on a real timer
    for the width of a handshake, the way the real ones are.

    The delay is *not* what makes the overlap visible, which is worth stating
    because the timing-era docstring here used to claim it was.  Measured 15
    runs each way, a ``connect_delay`` of 0.1 s and of 0 both report a peak
    overlap of 10 under per-name locks and 1 under a single shared lock — the
    tracker reads a structural fact, and structural facts do not need a
    stopwatch-sized window to be legible.  The delay stays because it is the
    realistic stimulus, not because the assertion depends on it.

    Entry and exit are reported to a shared :class:`_ConnectOverlapTracker`;
    the exit is in a ``finally`` so a failed connect cannot leave the in-flight
    count permanently inflated.
    """

    connect_delay: float = 0.1

    def __init__(self, instance_id: int, overlap: _ConnectOverlapTracker) -> None:
        super().__init__(instance_id)
        self.overlap = overlap

    async def open_transport(self) -> None:
        self.overlap.enter()
        try:
            await asyncio.sleep(self.connect_delay)
        finally:
            self.overlap.leave()


class _SlowConnectFactory(_Factory):
    """``_Factory`` variant that hands out :class:`_SlowConnectFakeSession`.

    Owns the one :class:`_ConnectOverlapTracker` every session it creates
    reports to, so ``factory.overlap.peak`` is the peak connect overlap over
    all the sessions this factory produced.
    """

    def __init__(self) -> None:
        super().__init__()
        self.overlap = _ConnectOverlapTracker()

    def __call__(self) -> _StabilityFakeSession:
        session = _SlowConnectFakeSession(
            instance_id=len(self.created) + 1,
            overlap=self.overlap,
        )
        self.created.append(session)
        return session


# ── The fake answers the recovery probe ───────────────────────────────────────


class _SwallowOneCommandFakeSession(_StabilityFakeSession):
    """Fake whose first framed command is never answered.

    Models what a frozen runner does to a command that is already in flight:
    the reply never arrives, so the caller's budget is *certain* to fire. The
    stimulus is deliberate — load can only delay this timeout, never prevent
    it, so it cannot produce a false green.
    """

    def __init__(self, instance_id: int) -> None:
        super().__init__(instance_id)
        self.swallow_next_command = False

    async def write_transport(self, data: str) -> None:
        if self.swallow_next_command and self._begin_marker in data:
            self.swallow_next_command = False
            return  # the reply the caller is waiting for never comes
        await super().write_transport(data=data)


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_recovery_after_a_timed_out_command_confirms_against_the_fake() -> None:
    """A timed-out command must leave the fake session CONFIRMED live.

    Regression for issue #359. ``run_cmd``'s timeout path runs
    ``_recover_session``, which drives ``confirm_live`` — a resend loop that
    only stops early when the probe is *answered*. This fake used to answer
    the readiness and command markers but not the recover probe, so every
    recovery it was asked for was unsatisfiable and ran until
    ``_RECOVERY_TIMEOUT`` (5 s) expired — 25x what this whole module costs when
    nothing goes wrong, self-inflicted and per timeout. A nightly runner freeze
    fired one such budget and the accumulated recoveries blew the 60 s runaway
    guard, surfacing as a hypothesis ``FlakyFailure`` rather than as itself.

    The assertion is structural, not a clock reading: ``_confirm_recovered``
    marks the session dead precisely when the probe went unanswered, so
    ``alive`` *is* the "did recovery confirm" bit, and a loaded gate cannot
    counterfeit it.
    """
    session = _SwallowOneCommandFakeSession(instance_id=1)
    await session._ensure_initialized()
    session.swallow_next_command = True

    result = await session.run_cmd(cmd="echo", timeout=0.01)

    assert result.timed_out, "the swallowed command should have hit its budget"
    assert session.alive, (
        "recovery did not confirm: the fake never answered the recover probe, so "
        "confirm_live resent until _RECOVERY_TIMEOUT expired and marked the session dead"
    )


# ── Targeted concurrency tests ────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_exec_pool_connects_concurrently() -> None:
    """Concurrent ``exec()`` calls must connect their pool sessions in parallel.

    Regression for the telnet pool serialization bug: every concurrent
    ``exec()`` acquires a *uniquely named* ``__exec_pool_N__`` session
    via ``open_session()``.  When ``open_session()`` guarded the whole
    get-or-create body (including the slow connect) with a single shared
    lock, those N connects ran one after another — N short execs took
    ``N x connect_delay`` instead of ~one ``connect_delay``.  On real telnet
    hosts that turned 10 parallel execs into a ~16 s serial chain and
    blew the 15 s budget in ``test_real_long_telnet_exec_vs_concurrent``.

    With per-name locks, distinct names connect concurrently.

    The assertion observes that overlap *directly* — the peak number of
    ``open_transport()`` calls in flight at once — rather than inferring it from how
    long the fan-out took.  That is load-immune, and on the axis this test
    exists to guard, connect serialization, it strictly dominates the
    ``elapsed < 0.5 s`` bound it replaced (issue #229).  Measured by handing
    the manager k locks shared across the ten pool names, the old bound only
    fired once concurrency had collapsed to two-way or worse (k=2: 0.531 s,
    caught) — partial regressions sailed through it (k=5: 0.211 s, k=4:
    0.319 s, k=3: 0.428 s, all under 0.5 s).  Every one of those fails
    ``peak == N`` immediately.  So the clock was not merely flaky, it was
    also blind to most of the shapes it was there to catch.

    Dominance is claimed on that axis only, not in general: ``peak`` sees
    only the connect phase, while ``elapsed`` bounded the whole fan-out.  A
    regression that added wall-clock cost *outside* ``open_transport()`` — a
    re-introduced per-exec settle, say — would have tripped the old bound and
    passes this one.  Nothing here guards that; it is not what this test is
    for.
    """
    factory = _SlowConnectFactory()
    mgr = _make_mgr(factory)

    N = 10  # noqa: N806 — single-letter math dimension

    results = await asyncio.gather(*(_pooled_exec(mgr, f"echo {i}") for i in range(N)))

    assert all(r.status.is_ok for r in results), "some execs returned non-ok status"
    # A peak of N already implies at least N sessions existed (one open_transport()
    # in flight each). This pins the other side: exactly one pool session per
    # exec, no surplus builds.
    assert factory.created_count == N, (
        f"expected {N} pool sessions to be built, got {factory.created_count}"
    )
    assert factory.overlap.peak == N, (
        f"peak concurrent open_transport() was {factory.overlap.peak}, expected {N} — "
        f"pool connects serialized instead of running in parallel (a single "
        f"shared lock around the get-or-create body pins the peak at 1)"
    )


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_exec_pool_high_fanout() -> None:
    """200 concurrent ``exec()`` calls must not corrupt ``_exec_pools``.

    Catches: ``IndexError`` from concurrent pop on a draining pool,
    duplicate sessions returned to multiple in-flight callers, dead
    sessions left in the pool after drain.
    """
    factory = _Factory()
    mgr = _make_mgr(factory)

    N = 200  # noqa: N806 — single-letter math dimension
    results = await _gather_settled(*(_pooled_exec(mgr, f"echo {i}") for i in range(N)))

    exceptions = [r for r in results if isinstance(r, Exception)]
    assert not exceptions, f"{len(exceptions)} exec() calls raised; first: {exceptions[0]!r}"
    statuses = cast("list[CommandResult]", results)
    assert all(r.status.is_ok for r in statuses), "some execs returned non-ok status"

    # Every session left in the pool should still be alive.
    dead_in_pool = [s for s in idle_exec_sessions(mgr) if not s.alive]
    assert not dead_in_pool, f"{len(dead_in_pool)} dead session(s) left in pool"

    # No duplicates in the pool — would indicate a session was returned twice.
    pool_ids = [id(s) for s in idle_exec_sessions(mgr)]
    assert len(pool_ids) == len(set(pool_ids)), "duplicate session detected in pool"

    # Pool size must not exceed factory creation count (sanity).
    assert len(idle_exec_sessions(mgr)) <= factory.created_count

    await mgr.close_all()


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_concurrent_opens_of_a_free_name_open_one_and_refuse_the_rest() -> None:
    """Of 30 concurrent ``open_session(name)`` calls on a free name, one opens it.

    Every other caller is refused by name: a name is one session at a time,
    and handing a second caller the first caller's session would let either
    holder's close end it for both.
    """
    factory = _Factory()
    mgr = _make_mgr(factory)

    results = await _gather_settled(*(mgr.open_session(name="router1") for _ in range(30)))

    opened = [r for r in results if isinstance(r, HostSession)]
    refused = [r for r in results if isinstance(r, SessionNameInUseError)]
    assert len(opened) == 1, f"{len(opened)} callers opened the one name"
    assert len(refused) == 29, f"expected 29 refusals, got {results!r}"
    assert factory.created_count == 1, "a refused open built a session"
    assert mgr._named_sessions["router1"] is opened[0]
    assert opened[0].alive

    await mgr.close_all()


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_named_session_alive_check_race() -> None:
    """Concurrent ``open_session(name)`` after transport death yield one replacement.

    Catches: multiple replacement sessions created and clobbered in
    ``_named_sessions``, leaving leaked instances that were never closed. The
    first caller through the per-name lock replaces the dead session; every
    later one finds the replacement live and is refused.
    """
    factory = _Factory()
    mgr = _make_mgr(factory)

    # Open + warm so the alive guard becomes meaningful.
    handle = await mgr.open_session(name="router1")
    await handle.run("echo init")
    assert handle.alive

    # Simulate transport death without going through close().
    handle._session._alive = False

    # Fan-out: 30 concurrent open_session calls on the same name.
    results = await _gather_settled(*(mgr.open_session(name="router1") for _ in range(30)))

    opened = [r for r in results if isinstance(r, HostSession)]
    refused = [r for r in results if isinstance(r, SessionNameInUseError)]
    assert len(opened) == 1, f"{len(opened)} replacement sessions handed out for one name"
    assert len(refused) == 29, f"expected 29 refusals, got {results!r}"

    # The dict should hold exactly one entry for the name: the replacement.
    assert list(mgr._named_sessions.keys()) == ["router1"]
    assert mgr._named_sessions["router1"] is opened[0]
    assert handle._session._closed, "the dead session was not closed when replaced"

    # Factory was called once for the original + once for the replacement = 2.
    # Anything more means the get-or-create race fired and created orphans.
    assert factory.created_count == 2, (
        f"factory.created_count={factory.created_count} (expected 2). "
        f"Surplus instances are orphans never bound to _named_sessions."
    )

    await mgr.close_all()


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_ensure_default_session_recreation_race() -> None:
    """Concurrent commands after default-session death must trigger one recreation.

    The race this was written to diagnose: ``_ensure_session()`` used to run
    an unguarded ``await self._session.close()`` between its alive-check and
    the recreate path, and the fake's ``close()`` yields to the event loop, so
    every task could pass the guard and every task could build a new session.

    That is fixed — the whole recreate body now runs under
    ``self._ensure_session_lock``, which re-checks liveness after acquiring
    and only then closes the dead session. This test stands as the regression
    guard: it asserts the creation count, not a timing, so it fails if the
    lock or the re-check is ever removed.
    """
    factory = _Factory()
    mgr = _make_mgr(factory)

    # Create + warm the default session.
    await mgr.run_cmd(cmd="echo init", timeout=5.0)
    assert factory.created_count == 1
    initial = mgr._session
    assert initial is not None
    assert initial.alive
    initial._alive = False

    M = 50  # noqa: N806 — single-letter math dimension
    results = await _gather_settled(*(mgr.run_cmd(cmd=f"echo {i}", timeout=5.0) for i in range(M)))

    exceptions = [r for r in results if isinstance(r, Exception)]
    assert not exceptions, f"{len(exceptions)} run_cmd calls raised; first: {exceptions[0]!r}"
    statuses = cast("list[CommandResult]", results)
    assert all(r.status.is_ok for r in statuses), "some commands returned non-ok status"

    # Exactly one replacement: 1 initial + 1 = 2.
    extra = factory.created_count - 2
    assert extra == 0, (
        f"factory.created_count={factory.created_count} (expected 2). "
        f"_ensure_session race created {extra} extra default session(s) — "
        f"the await on close() let multiple tasks past the alive guard."
    )

    await mgr.close_all()


# ── Hypothesis property test ──────────────────────────────────────────────────

_OPS = ["open_a", "open_b", "exec", "run_default", "kill_default", "kill_a", "kill_b", "close_a"]

# The campaign's size and its guard, written as the arithmetic that relates
# them. One pytest item here is not one unit of work: it is a whole Hypothesis
# campaign of ``_PROPERTY_MAX_EXAMPLES`` bodies plus generation and shrinking.
#
# What the measurements actually say, because the obvious story does not fit
# them: the WHOLE campaign costs ~0.07 s (30 examples, ~1-2 ms each; measured
# -n0) against these in-memory fakes, so neither the campaign nor any single
# example comes near even the old 60 s mark. What fired it on the 2026-09-20
# and -21 nightlies (issues #408 and #429, after #229, #305 and #359; 7m37s and
# 12m40s of collection before either run's first test) was the soak's own
# collection: `make stability-unit` named no path, so
# pytest-repeat multiplied the whole tree at COUNT=100 — ~4.3 GB per xdist
# worker on a 16 GB runner — and the swapped heap made the one-time
# ``gc.collect()`` in Hypothesis's ``register_random`` (the first ``@given``
# test on each worker) run for 4-14 MINUTES on some workers while their
# siblings kept passing tests. #408 read that as a shared-runner freeze. SIGALRM
# landed inside the collect, and where decided the costume: inside
# ``gc.get_referrers`` it came back as ``FlakyFailure`` ("failed on the first
# run but now succeeds"), inside a ``WeakKeyDictionary`` remove callback as an
# unraisable warning. Neither diagnostic names memory, which is why it took
# five visits. The fix is the Makefile naming its files (#429); the gate that
# keeps it named is in tests/unit/test_lane_invariants.py.
#
# The threshold stays 60 s -> 150 s, raised under #408's misreading, because
# it is a runaway guard for a campaign that costs ~0.07 s: loosening it costs
# a healthy run nothing, and the example count is not the mechanism either way
# — a one-example campaign under the same stall reds identically.
#
# The number is nevertheless DERIVED rather than picked. ``max_examples`` is
# stated rather than left implicit so the multiplication is visible here, and
# the per-example budget is sized for a STALLED runner rather than a slow one,
# which is why it sits orders of magnitude above the measured cost. Both the
# factor and the product are gated by
# ``tests/unit/test_declared_harness_bounds.py`` (Part B), which holds the
# per-example floor for every ``@given`` test in the suite — a rule that earns
# its keep on a FUTURE campaign whose per-example cost is not trivial.
_PROPERTY_MAX_EXAMPLES = 30
_PROPERTY_PER_EXAMPLE_BUDGET_S = 5
_PROPERTY_TIMEOUT_S = _PROPERTY_MAX_EXAMPLES * _PROPERTY_PER_EXAMPLE_BUDGET_S


async def _exec_ops(ops: list[str]) -> None:
    factory = _Factory()
    mgr = _make_mgr(factory)
    try:
        for op in ops:
            if op in ("open_a", "open_b"):
                name = "A" if op == "open_a" else "B"
                held = mgr._named_sessions.get(name)
                if held is not None and held.alive:
                    with pytest.raises(SessionNameInUseError):
                        await mgr.open_session(name=name)
                    assert mgr._named_sessions[name] is held, "a refused open moved the name"
                else:
                    await mgr.open_session(name=name)
            elif op == "exec":
                await _pooled_exec(mgr, "echo")
            elif op == "run_default":
                # No finite budget: the fakes answer in memory, so any wall
                # clock here is a stimulus this test never wanted. A 5.0 s
                # budget used to sit here and a runner freeze fired it — see
                # the module docstring on issue #359. The runaway guard for
                # this test is its ``@pytest.mark.timeout``, which is the only
                # bound in this module allowed to discriminate nothing.
                await mgr.run_cmd(cmd="echo", timeout=math.inf)
            elif op == "kill_default" and mgr._session is not None:
                mgr._session._alive = False
            elif op == "kill_a" and "A" in mgr._named_sessions:
                mgr._named_sessions["A"]._session._alive = False
            elif op == "kill_b" and "B" in mgr._named_sessions:
                mgr._named_sessions["B"]._session._alive = False
            elif op == "close_a" and "A" in mgr._named_sessions:
                await mgr._named_sessions["A"].close()

            # Invariant: no *user-named* session lives in the exec pool.
            # The pool holds HostSessions registered under `__exec_pool_N__`
            # keys (this is by design — exec reuses open_session for the
            # creation path), so those don't count as a violation.
            pool_shells = {id(hs._session) for hs in idle_exec_sessions(mgr)}
            user_named_shells = {
                id(hs._session)
                for name, hs in mgr._named_sessions.items()
                if not name.startswith("__exec_pool_")
            }
            overlap = pool_shells & user_named_shells
            assert not overlap, (
                f"after {op!r}: user-named ShellSession id(s) {overlap} also appear in _exec_pools"
            )

            # Invariant: factory creation is bounded by total operations + 1
            # (the +1 covers the initial default session's lazy creation).
            assert factory.created_count <= len(ops) + 2 + len(idle_exec_sessions(mgr)), (
                f"factory.created_count={factory.created_count} after "
                f"{op!r} — unbounded session growth"
            )
    finally:
        await mgr.close_all()


@settings(
    max_examples=_PROPERTY_MAX_EXAMPLES,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
@given(ops=st.lists(st.sampled_from(_OPS), min_size=3, max_size=20))
@pytest.mark.asyncio
@pytest.mark.timeout(_PROPERTY_TIMEOUT_S)
async def test_session_manager_property(ops: list[str]) -> None:
    """Random sequences of operations must preserve manager invariants."""
    await _exec_ops(ops)


# ── Cancellation during the readiness handshake ───────────────────────────────


class _NeverReadyFakeSession(_StabilityFakeSession):
    """Fake whose marker handshake never completes.

    Swallows the readiness probe instead of echoing the marker, so
    ``_ensure_initialized`` blocks until cancelled — letting a test land a
    cancellation *inside* the handshake. Records whether ``close()`` ran.
    """

    def __init__(self, instance_id: int) -> None:
        super().__init__(instance_id)
        self.closed = False

    async def write_transport(self, data: str) -> None:
        # Never enqueue the READY marker — the handshake stalls.
        pass

    async def close(self) -> None:
        self.closed = True
        await super().close()


@pytest.mark.asyncio
async def test_open_session_closes_session_when_init_cancelled() -> None:
    """A cancellation inside ``_ensure_initialized`` must not orphan the
    half-built session.

    Regression: with telnet's login drain removed, the ~1 s readiness
    handshake moved out of the cleanup-guarded ``connect()`` window. A
    caller-side ``wait_for`` cancellation landing in the handshake left the
    session — and, for telnet, its owned client socket — unclosed.
    """
    created: list[_NeverReadyFakeSession] = []

    def factory() -> _NeverReadyFakeSession:
        session = _NeverReadyFakeSession(instance_id=len(created) + 1)
        created.append(session)
        return session

    mgr = session_manager(
        connections=cast("ConnectionManager", SimpleNamespace(term="telnet")),
        session_factory=factory,
    )
    with pytest.raises((asyncio.TimeoutError, asyncio.CancelledError)):
        await asyncio.wait_for(mgr.open_session(name="x"), timeout=0.05)

    assert len(created) == 1
    assert created[0].closed, "open_session leaked the session on cancellation"


# ── Retry once on a failed readiness handshake ────────────────────────────────


class _HandshakeFailsOnceFakeSession(_StabilityFakeSession):
    """Fake whose first ``_ensure_initialized`` raises ``ConnectionError``
    (simulating ``_fail_init``); subsequent instances succeed normally.

    Selected per-instance via ``instance_id`` so a counting factory can
    produce one failing session followed by a healthy one — modeling the
    race the retry path addresses: a fresh telnet socket whose peer EOFs
    the marker handshake, where a second open lands cleanly."""

    fail_until_instance: int = 1

    async def write_transport(self, data: str) -> None:
        failing = self.instance_id <= self.fail_until_instance
        if failing and writes_handshake(data, self._ready_marker):
            raise ConnectionError(
                "shell never became ready after open — the transport connected "
                "but the shell never reached a prompt; the shell may never have "
                "started, or the login never completed (e.g. bad credentials)"
            )
        await super().write_transport(data=data)


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_ensure_session_retries_once_on_handshake_failure() -> None:
    """A ``ConnectionError`` from the first ``_ensure_initialized`` triggers
    exactly one rebuild + retry; the second attempt's success becomes the
    caller's success. Regression guard for the fan-out race fix in
    ``SessionManager._ensure_session``."""
    factory = _Factory()

    def make_session() -> _HandshakeFailsOnceFakeSession:
        session = _HandshakeFailsOnceFakeSession(
            instance_id=len(factory.created) + 1,
        )
        factory.created.append(session)
        return session

    mgr = session_manager(
        connections=cast("ConnectionManager", SimpleNamespace(term="telnet")),
        session_factory=make_session,
        # Skip the real ~2 s peer-release backoff — these fakes have no peer to
        # wait on, so sleeping on one buys the test nothing and only puts wall
        # clock where load can pile onto it. (It used to be charged against a
        # timeout(5) runaway guard, which is why it was found; that guard now
        # sits at the declared floor, and this is still the right call on its
        # own merits.) See test_ensure_session_retry_backoff_is_configurable.
        retry_backoff=0.0,
    )

    # Single run_cmd: first session fails its handshake, retry builds a
    # fresh session that completes. The caller observes a success.
    result = await mgr.run_cmd(cmd="echo hello", timeout=2.0)
    assert result.status.is_ok, f"expected success after retry, got {result!r}"
    assert factory.created_count == 2, (
        f"expected exactly 2 session builds (1 failed + 1 retry), got {factory.created_count}"
    )

    await mgr.close_all()


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_ensure_session_propagates_persistent_handshake_failure() -> None:
    """If both attempts fail, ``_ensure_session`` propagates the
    ``ConnectionError`` rather than looping forever. Genuine "device
    unresponsive / bad credentials" must still surface."""
    factory = _Factory()

    def make_session() -> _HandshakeFailsOnceFakeSession:
        session = _HandshakeFailsOnceFakeSession(
            instance_id=len(factory.created) + 1,
        )
        session.fail_until_instance = 999  # always fail
        factory.created.append(session)
        return session

    mgr = session_manager(
        connections=cast("ConnectionManager", SimpleNamespace(term="telnet")),
        session_factory=make_session,
        # Skip the real ~2 s peer-release backoff (no peer here) — sleeping on
        # a peer that does not exist only adds wall clock for load to pile onto.
        retry_backoff=0.0,
    )

    with pytest.raises(ConnectionError):
        await mgr.run_cmd(cmd="echo hello", timeout=2.0)
    assert factory.created_count == 2, (
        f"expected exactly 2 attempts before giving up, got {factory.created_count}"
    )

    await mgr.close_all()


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_ensure_session_retry_backoff_is_configurable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The inter-attempt retry backoff is injectable, so tests don't pay the
    production ``_HANDSHAKE_RETRY_BACKOFF`` peer-release wait. The sibling
    tests above pass ``retry_backoff=0.0`` on the strength of that; this test
    is what makes that safe to rely on.

    It asserts the *granted value* rather than the race outcome: every
    duration handed to ``asyncio.sleep`` while the retry runs is recorded, and
    the injected backoff must appear exactly once (the single retry) with the
    production default never slept at all. An elapsed-time bound would only
    say "this finished quickly", which load can counterfeit, and a check of
    ``mgr._retry_backoff`` would pass against a manager that stored the value
    and then ignored it.

    The injected value is deliberately non-zero and distinctive so it cannot
    be confused with the ``asyncio.sleep(0)`` yields the fake transports make
    on every open and close. The default-never-slept assertion reads that same
    shared list, so it rests on ``_HANDSHAKE_RETRY_BACKOFF`` colliding with
    neither; that precondition is asserted rather than assumed.
    """
    injected_backoff = 0.037
    # Precondition, not a product claim. The two assertions below that read
    # ``slept`` share one list, which also carries the fakes' sleep(0) yields,
    # so if the production default were ever tuned to 0.0 — or to the sentinel
    # — the last of them would become a guaranteed red carrying a false
    # explanation. Fail here instead, saying what actually needs fixing.
    assert _HANDSHAKE_RETRY_BACKOFF not in (0.0, injected_backoff), (
        f"test precondition broken: _HANDSHAKE_RETRY_BACKOFF is now "
        f"{_HANDSHAKE_RETRY_BACKOFF}, which collides with the fakes' sleep(0) "
        f"yields or with the injected {injected_backoff}s sentinel. If it "
        f"collided with the sentinel, choose a fresh injected_backoff so the "
        f"two stay distinguishable; if the default is now 0.0, no sentinel "
        f"helps — the default-never-slept assertion cannot tell a 0.0 default "
        f"from the ambient yields and must be restructured or dropped."
    )
    slept: list[float] = []
    real_sleep = asyncio.sleep

    async def _recording_sleep(delay: float, *args: object, **kwargs: object) -> object:
        # Delegate to the real sleep so the retry path's behaviour — and the
        # ordering it depends on — is entirely unchanged; only observed.
        slept.append(delay)
        return await real_sleep(delay, *args, **kwargs)

    monkeypatch.setattr(asyncio, "sleep", _recording_sleep)

    factory = _Factory()

    def make_session() -> _HandshakeFailsOnceFakeSession:
        session = _HandshakeFailsOnceFakeSession(
            instance_id=len(factory.created) + 1,
        )
        session.fail_until_instance = 999  # always fail
        factory.created.append(session)
        return session

    mgr = session_manager(
        connections=cast("ConnectionManager", SimpleNamespace(term="telnet")),
        session_factory=make_session,
        retry_backoff=injected_backoff,
    )

    with pytest.raises(ConnectionError):
        await mgr.run_cmd(cmd="echo hello", timeout=2.0)

    assert factory.created_count == 2, f"expected exactly 2 attempts, got {factory.created_count}"
    assert slept.count(injected_backoff) == 1, (
        f"the single retry did not sleep the injected {injected_backoff}s backoff "
        f"exactly once — durations passed to asyncio.sleep: {slept}"
    )
    assert _HANDSHAKE_RETRY_BACKOFF not in slept, (
        f"the retry slept the {_HANDSHAKE_RETRY_BACKOFF}s production default "
        f"instead of the injected {injected_backoff}s — the parameter is stored "
        f"but not used; durations passed to asyncio.sleep: {slept}"
    )

    await mgr.close_all()


# ── A device that discards the first password (#1359) ────────────────────────


async def _open_default(host: "UnixHost") -> str:
    return (await host.run("echo default"))[0].output


async def _open_named(host: "UnixHost") -> str:
    session = await host._session_mgr.open_session(name="named")
    return (await session.run("echo named"))[0].output


async def _open_pooled(host: "UnixHost") -> str:
    return (await host.exec("echo pooled")).output


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_an_exec_session_is_opened_again_when_the_device_refuses_the_first_login() -> None:
    """BusyBox 1.21.1 ``login`` threw the password away: the pooled session is opened again."""
    from tests._fixtures.loopback_servers import telnet_device

    async with telnet_device(["discard", "accept"]) as (port, device):
        host = telnet_host(port)
        try:
            result = await host.exec("echo hi")
        finally:
            await host.close()
    assert result.status.is_ok, result
    assert result.output == "hi"
    assert device.connections == 2
    # Fails for the right reason: the password line itself was discarded,
    # and what the device then refused as a password was another line.
    # Compared here, so no assertion shows a password.
    discarded_the_password = device.discarded == [DEVICE_PASSWORD]
    refused_another_line = device.passwords[0] != DEVICE_PASSWORD
    accepted_the_password = device.passwords[1:] == [DEVICE_PASSWORD]
    assert discarded_the_password, "the discarded line was not the configured password"
    assert refused_another_line, "the refused line was the configured password"
    assert accepted_the_password, "the second login did not read the configured password"


@pytest.mark.asyncio
@pytest.mark.timeout(60)
@pytest.mark.parametrize(
    ("open_", "value"),
    [
        pytest.param(_open_default, "default", id="default"),
        pytest.param(_open_named, "named", id="named"),
        pytest.param(_open_pooled, "pooled", id="pooled"),
    ],
)
async def test_run_and_exec_open_their_session_through_one_sequence(open_, value) -> None:
    """The default, a named and a pooled session recover from the same device the same way."""
    from tests._fixtures.loopback_servers import telnet_device

    async with telnet_device(["discard", "accept"]) as (port, device):
        host = telnet_host(port)
        try:
            assert await open_(host) == value
        finally:
            await host.close()
    assert device.connections == 2


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_four_concurrent_execs_all_answer_when_one_login_is_refused() -> None:
    """One discarded password costs its own exec one more connection, and no other exec anything."""
    from tests._fixtures.loopback_servers import telnet_device

    async with telnet_device(["discard", "accept"]) as (port, device):
        host = telnet_host(port)
        try:
            results = await _gather_settled(*(host.exec(f"echo {i}") for i in range(4)))
        finally:
            await host.close()
    assert [getattr(r, "output", r) for r in results] == ["0", "1", "2", "3"]
    assert device.connections == 5


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_a_wrong_password_is_offered_twice_per_session_opened() -> None:
    """A device refusing every password sees two connections per exec, eight for four at once."""
    from tests._fixtures.loopback_servers import telnet_device

    async with telnet_device(["refuse"]) as (port, device):
        host = telnet_host(port)
        try:
            with pytest.raises(ConnectionError):
                await host.exec("echo hi")
            assert device.connections == 2
            results = await _gather_settled(*(host.exec(f"echo {i}") for i in range(4)))
        finally:
            await host.close()
    assert all(isinstance(r, ConnectionError) for r in results), results
    assert device.connections == 2 + 8


def _failing_once_factory(
    factory: _Factory, *, retry: bool = True
) -> "Callable[[], _HandshakeFailsOnceFakeSession]":
    """A counting factory whose first session's handshake fails; *retry* is its own verdict."""

    def make_session() -> _HandshakeFailsOnceFakeSession:
        session = _HandshakeFailsOnceFakeSession(instance_id=len(factory.created) + 1)
        session._retry_failed_handshake = retry
        factory.created.append(session)
        return session

    return make_session


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_a_console_session_whose_client_logged_in_is_opened_once() -> None:
    """A session that typed a password is never rebuilt, by a named open either."""
    factory = _Factory()
    mgr = session_manager(
        connections=cast("ConnectionManager", SimpleNamespace(term="console")),
        session_factory=_failing_once_factory(factory, retry=False),
        retry_backoff=0.0,
    )
    with pytest.raises(ConnectionError):
        await mgr.open_session(name="n")
    assert factory.created_count == 1
    assert factory.created[0]._alive is False
    assert "n" not in mgr._named_sessions


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_a_named_session_factory_builds_both_attempts() -> None:
    """A manager with a named factory builds the rebuilt session through it too."""
    factory = _Factory()
    default = _Factory()
    mgr = session_manager(
        connections=cast("ConnectionManager", SimpleNamespace(term="telnet")),
        session_factory=default,
        named_session_factory=_failing_once_factory(factory),
        retry_backoff=0.0,
    )
    session = await mgr.open_session(name="n")
    assert session.alive
    assert factory.created_count == 2
    assert default.created_count == 0
    await mgr.close_all()


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_an_ssh_session_without_a_terminal_is_built_twice_when_its_first_handshake_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The transport's own session (no factory), opened without a terminal, is rebuilt once."""
    factory = _Factory()
    make_session = _failing_once_factory(factory)
    terminals: list[bool] = []
    mgr = session_manager(
        connections=cast("ConnectionManager", SimpleNamespace(term="ssh")),
        retry_backoff=0.0,
    )

    async def transport_session(*, named: bool, terminal: bool, **_kw: object) -> ShellSession:
        assert named
        terminals.append(terminal)
        return make_session()

    monkeypatch.setattr(mgr, "_open_transport_session", transport_session)
    session = await mgr.open_session(name="n", terminal=False)
    assert session.alive
    assert terminals == [False, False]
    assert factory.created[0]._alive is False
    await mgr.close_all()


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_a_rebuilt_pooled_session_runs_its_setup_hook_once_on_the_confirmed_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The hook runs after the confirmed handshake: never on the session that failed it."""
    factory = _Factory()
    mgr = session_manager(
        connections=cast("ConnectionManager", SimpleNamespace(term="telnet")),
        session_factory=_failing_once_factory(factory),
        retry_backoff=0.0,
    )
    hooked: list[tuple[ShellSession, str]] = []

    async def setup(session: ShellSession, kind: str) -> None:
        hooked.append((session, kind))

    monkeypatch.setattr(mgr, "_apply_session_setup", setup)
    result = await mgr.exec_pooled(
        cmd="echo hi", timeout=DEFAULT_COMMAND_TIMEOUT, log=LogMode.QUIET
    )
    assert result.status.is_ok, result
    assert hooked == [(factory.created[1], "exec_pool")]
    await mgr.close_all()


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_a_hop_failing_after_the_default_session_is_confirmed_closes_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed hop is not a handshake race: no rebuild, the confirmed session is closed."""
    from otto.host.login_proxy import LoginProxyError

    factory = _Factory()
    mgr = session_manager(
        connections=cast("ConnectionManager", SimpleNamespace(term="telnet")),
        session_factory=factory,
        retry_backoff=0.0,
    )

    async def hop(_session: ShellSession) -> None:
        raise LoginProxyError("the hop failed")

    monkeypatch.setattr(mgr, "_apply_login_proxy", hop)
    with pytest.raises(LoginProxyError):
        await mgr.run_cmd(cmd="echo hi", timeout=2.0)
    assert factory.created_count == 1
    assert factory.created[0]._alive is False
    assert mgr._session is None


async def _named_aux(host: "UnixHost") -> object:
    return await host._session_mgr.open_session(name="aux")


async def _pooled(host: "UnixHost") -> object:
    return await host.exec("echo pooled")


@pytest.mark.asyncio
@pytest.mark.timeout(60)
@pytest.mark.parametrize(
    "open_",
    [pytest.param(_named_aux, id="named"), pytest.param(_pooled, id="pooled")],
)
async def test_a_second_open_on_a_one_client_line_dials_once(open_) -> None:
    """The default session holds the one slot: a named or pooled open dials once, then fails.

    A second dial cannot succeed while the slot is held, and on a Zephyr
    ``shell_telnet`` it stops the line answering the default session.
    """
    from tests._fixtures.loopback_servers import telnet_device

    async with telnet_device(["accept"], one_client=True) as (port, device):
        host = telnet_host(port, single_client_console=True)
        try:
            assert (await host.run("echo first"))[0].output == "first"
            with pytest.raises(ConnectionError):
                await open_(host)
            dials = device.connections
            after = (await host.run("echo after"))[0].output
        finally:
            await host.close()
    assert dials == 2, "the named or pooled open dialled the held line again"
    assert after == "after"


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_a_default_open_on_a_held_one_client_line_dials_once() -> None:
    """Another client holds the one slot: a host's first open dials once, then fails (#1375).

    The refusal already says the line is in use. A second dial two seconds
    later cannot succeed while it is, and a stock Zephyr 3.7 device does not
    answer it at all, so the caller would wait the whole readiness deadline.
    """
    from tests._fixtures.loopback_servers import telnet_device

    async with telnet_device(["accept"], one_client=True) as (port, device):
        holder = telnet_host(port, single_client_console=True)
        late = telnet_host(port, single_client_console=True)
        try:
            assert (await holder.run("echo first"))[0].output == "first"
            with pytest.raises(ConnectionError):
                await late._session_mgr._ensure_session()
            dials = device.connections
            after = (await holder.run("echo after"))[0].output
        finally:
            await late.close()
            await holder.close()
    assert dials == 2, "the refused open dialled the held line a second time"
    assert after == "after"
