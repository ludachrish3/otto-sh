"""``otto link check --live``: re-prove, on the link itself, the features a real netdev can change.

The sandbox pass (:mod:`otto.link.check`) proves netem on a throwaway veth. A
real link adds what a veth cannot: other qdiscs, VLAN sub-interfaces, NIC
offloads, and whether otto lands on the right host, netdev and direction
(spec 2026-09-24 §4.3). ``--live`` re-runs exactly those features
(:data:`LIVE_FEATURES`) on the declared link, through the same
:func:`~otto.link.manage.impair_link` / :func:`~otto.link.manage.repair_link`
``otto link impair`` uses, so every safety refusal applies — and a refusal is
reported as the result, naming its rule.

The rules the cycle keeps:

- It never clobbers a user's impairment. A link that already carries any
  state, in any direction, is left alone: every live row is ``skipped``.
  (Every direction counts, because a whole-link repair clears them all.)
- Directions run one at a time. Every step impairs with a
  :data:`LIVE_EXPIRE_S` expire — a dead-man switch if otto dies mid-step —
  and repairs in a ``finally``. A repair that fails is the step's own failure,
  whatever it measured, and ends the cycle.
- Probes run on the direction's origin endpoint and aim at the far
  endpoint's address. The echo listeners run on the far endpoint, tagged
  ``otto-check-<token>`` and killed in a ``finally``; before anything runs,
  listeners an earlier, killed run left on either endpoint are swept, once
  they are older than :data:`~otto.check.sweep.SWEEP_MIN_AGE_S`.
- A feature that failed in the sandbox is ``skipped`` live.
- The cycle ends with a heal check: the link must read back clean in every
  direction, or the ``read-back`` row fails.

The measurements themselves are the sandbox's (``otto.link._check_rows``);
only where they aim and how the impairment is applied differ.
"""

import asyncio
import dataclasses
import functools
import math
import re
import shlex
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from ..check.errors import CheckHostUnreachableError
from ..check.fingerprint import (
    LINK_TOOLS,
    LINK_VERSIONS,
    HostFingerprint,
    check_root_run,
    probe_fingerprint,
)
from ..check.sweep import (
    COMMAND_ALLOWANCE_S,
    age_text,
    left_line,
    run_age,
    sweepable,
    swept_note,
)
from ..check.verdict import FeatureResult, Verdict
from ..host.daemon import (
    KILL_SETTLE_S,
    PS_FAILED,
    etime_seconds,
    kill_command,
    ps_failed,
    ps_listing,
    scan_end,
)
from ..host.errors import UnsupportedOnUserlandError
from . import _check_rows as rows
from ._check_rows import ProbeCtx
from .commands import site_commands
from .hostio import VERIFY_FAILED, LinkCommandFailedError
from .judge import describe_shape
from .manage import (
    DirectionState,
    LinkState,
    impair_link,
    read_link_state,
    repair_link,
)
from .model import Link
from .netem import NetEmImpairer
from .params import (
    FIRST_SELECTOR_BAND,
    Guard,
    ImpairmentParams,
    ScopedState,
    Selector,
    equivalent,
)
from .placement import FlowDirection, far_end, origin_end
from .probes import pick_backend
from .sandbox import new_sandbox
from .site import repair_line
from .sitecore import UnfinishedCleanupError
from .timers import TIMER_WAIT_S

LIVE_DELAY_MS = 50.0
"""The delay every live step that proves a delay applies."""

LIVE_EXPIRE_S = 60
"""Seconds before each live impairment clears itself, even if otto dies mid-step.

It bounds how long a crashed otto leaves the real link impaired, so it is
kept short, and it does not cover a step's worst case: the ``port range``
step's nine connects can, in theory, take about two minutes on a host whose
every command runs near the 30 s cut-off. Such a host can see the delay
clear before the step's last out-of-range readings, and pass a selector
that wrongly delays the out-of-range port. No real host has shown this.
"""

_ROUND_TRIP_S = 1.0
"""Roughly what the impair, its post-apply verify and the repair add to each step."""

_TAG_RE = re.compile(r"otto-check-[0-9a-f]{6}")
"""Every ``otto-check-*`` tag: a sandbox namespace's name, or a listener's."""
SWEEP_SCAN = (
    f"{ps_listing(mark_failure=True)} | "
    "\\grep -aE "
    f"{shlex.quote(rows.kill_pattern('otto-check-') + '[0-9a-f]{6}|^' + PS_FAILED + '$')} "
    f"{scan_end(mark_failure=True)}"
)
"""Every process carrying an ``otto-check-<6 hex>`` tag, with its pid and age.

The listing is :func:`~otto.host.daemon.ps_listing`'s, with its failure
marker: a ``ps`` or a ``grep`` that fails prints
:data:`~otto.host.daemon.PS_FAILED`, so the sweep says it could not look
rather than that it found nothing. The pattern's ``[o]`` keeps ``grep`` from
matching its own command line, or the ``sudo`` and shell around it (see
``otto.link._check_rows.kill_pattern``), and ``\\grep`` skips a colouring
alias."""
_MIN_SCAN_FIELDS = 3


@dataclass(frozen=True)
class LiveResults:
    """What one ``--live`` cycle found."""

    by_direction: dict[FlowDirection, list[FeatureResult]]
    """Each checked direction's live rows, in the requested features' order."""
    swept: list[str] = field(default_factory=list)
    """What the pre-cycle sweep of ``otto-check-*`` processes did, one line each,
    then one line per leftover listener the probes reached instead of this run's own."""


class _RefusedError(Exception):
    """``impair_link`` declined (a safety rule): the direction's remaining rows are skipped."""


class _UnverifiedError(Exception):
    """``impair_link``'s post-apply verify did not match: ``read-back`` fails."""


class _StepFailedError(Exception):
    """``impair_link`` failed on a host that answered: the step's rows fail."""


@dataclass
class _Live:
    """One ``--live`` cycle's shared state."""

    lab: Any
    link: Link
    features: list[str]
    tag: str
    fingerprints: dict[str, HostFingerprint]
    touched: set[FlowDirection] = field(default_factory=set)
    """Directions ``impair_link`` was called for — what the heal check covers."""
    halted: str | None = None
    """Why no further step may run (a repair failed), once one did."""
    left: set[str] = field(default_factory=set)
    """Hosts on which the sweep left a younger run's processes running."""
    reused: list[str] = field(default_factory=list)
    """One line per leftover listener this run's probes reached instead of its own."""

    async def fingerprint(self, host: Any) -> HostFingerprint:
        """Return *host*'s fingerprint, probing it only the first time."""
        if host.id not in self.fingerprints:
            self.fingerprints[host.id] = await probe_fingerprint(
                host, tools=LINK_TOOLS, versions=LINK_VERSIONS
            )
        return self.fingerprints[host.id]

    async def state(self) -> LinkState:
        """Read this link's current impairment state — this link's hosts only."""
        return await read_link_state(self.lab, self.link)


@dataclass
class _Scope:
    """One step's impairments on one direction: applied, recorded as evidence, then repaired."""

    live: _Live
    direction: FlowDirection
    ctx: ProbeCtx
    applied: list[Selector | None] = field(default_factory=list)
    repaired: list[str] = field(default_factory=list)
    """The repair calls made on the way out, as row evidence."""

    async def impair(self, params: ImpairmentParams, selector: Selector | None = None) -> None:
        """Impair this direction with *params* (on *selector*'s traffic only, when given).

        The impairment counts as applied, and is repaired on the way out, when
        the call returns, when it was made and only its clean-up is
        unfinished, and when it was cancelled, since nothing then says how far
        its undo got. A refusal changed nothing, so nothing is repaired for it.
        """
        link = self.live.link
        origin = origin_end(link, self.direction).host
        where = f" on {selector.describe()}" if selector is not None else ""
        self.ctx.ran.append(
            f"impair_link {link.id} from {origin}: {params.describe()}{where}, "
            f"expire {LIVE_EXPIRE_S}s"
        )
        self.live.touched.add(self.direction)
        try:
            await impair_link(
                self.live.lab,
                ident=link.id,
                params=params,
                from_host=origin,
                expire=LIVE_EXPIRE_S,
                selector=selector,
            )
        except asyncio.CancelledError:
            self.applied.append(selector)
            raise
        except UnfinishedCleanupError as e:
            self.applied.append(selector)
            raise _StepFailedError(str(e)) from e
        except (ValueError, UnsupportedOnUserlandError) as e:
            raise _RefusedError(str(e)) from e
        except LinkCommandFailedError as e:
            if str(e).startswith(VERIFY_FAILED):
                raise _UnverifiedError(str(e)) from e
            raise _StepFailedError(str(e)) from e
        self.applied.append(selector)

    async def repair(self) -> str | None:
        """Repair everything :meth:`impair` applied; return what failed, which halts the cycle.

        Never raises for a repair that failed, whether the host refused, failed
        or fell silent: what the step measured is kept, and so is the interrupt
        this may be running under. The expire timer of an impairment that is
        left in place still runs, unless otto lost the host while it was
        paused. Until it fires the link is impaired, so no further step may run.
        """
        link = self.live.link
        failed: list[str] = []
        for selector in self.applied:
            self.repaired.append(
                f"repair_link {link.id}" + (f" {selector.describe()}" if selector else "")
            )
            try:
                report = await repair_link(self.live.lab, ident=link.id, selector=selector)
            except (ValueError, RuntimeError) as e:
                failed.append(str(e))
                continue
            if report is not None:
                # A partial repair left an end unexamined: not repaired.
                failed += [*report.unresolved, *report.unreachable]
        return f"repair failed: {'; '.join(failed)}" if failed else None

    def close(self, result: FeatureResult) -> FeatureResult:
        """Add the repair calls to *result*'s evidence."""
        return dataclasses.replace(result, commands=[*result.commands, *self.repaired])


async def _measure(
    ctx: ProbeCtx, feature: str, runner: Callable[[], Awaitable[FeatureResult]]
) -> FeatureResult:
    return rows.with_evidence(ctx, await rows.guarded(ctx, feature, runner))


def _shape(state: DirectionState | None) -> str:
    if state is None:
        return "unreadable"
    return describe_shape(foreign=state.foreign, whole=state.whole, scoped=state.scoped)


def _same(expected: DirectionState, got: DirectionState | None) -> bool:
    """Compare by meaning: tc canonicalizes what it prints (see ``params.equivalent``)."""
    if got is None or got.foreign != expected.foreign or set(got.scoped) != set(expected.scoped):
        return False
    if (got.whole is None) != (expected.whole is None):
        return False
    if got.whole is not None and expected.whole is not None:
        return equivalent(a=got.whole, b=expected.whole)
    return all(equivalent(a=got.scoped[s], b=p) for s, p in expected.scoped.items())


def _shapes(by_direction: dict[FlowDirection, DirectionState | None]) -> str:
    return "; ".join(f"{d.value} {_shape(by_direction.get(d))}" for d in FlowDirection)


async def _read_back(scope: _Scope, params: ImpairmentParams) -> FeatureResult:
    """Judge that the link reads back as *params* on the scope's direction, clean elsewhere."""
    expected = {
        d: DirectionState(whole=params) if d is scope.direction else DirectionState()
        for d in FlowDirection
    }
    got = (await scope.live.state()).by_direction
    judged = (
        FeatureResult("read-back", Verdict.PASS)
        if all(_same(expected[d], got.get(d)) for d in FlowDirection)
        else FeatureResult(
            "read-back",
            Verdict.FAIL,
            measured=_shapes(got),
            wanted=_shapes(dict(expected)),
            hint="otto could not read back the tree it wrote — attach --report to an issue",
        )
    )
    return dataclasses.replace(
        judged, commands=list(scope.ctx.ran), output=f"read back: {_shapes(got)}"
    )


# --------------------------------------------------------------------------
# The steps: each impairs, then measures its rows; the caller repairs
# --------------------------------------------------------------------------

Step = Callable[[_Scope, list[str]], Awaitable[dict[str, FeatureResult]]]


async def _step_delay(scope: _Scope, wanted: list[str]) -> dict[str, FeatureResult]:
    params = ImpairmentParams(delay_ms=LIVE_DELAY_MS)
    await scope.impair(params)
    out = {}
    if "read-back" in wanted:
        out["read-back"] = await _read_back(scope, params)
    if "delay" in wanted:
        runner = functools.partial(rows.delay_verdict, scope.ctx, LIVE_DELAY_MS)
        out["delay"] = await _measure(scope.ctx, "delay", runner)
    return out


async def _step_port_range(scope: _Scope, _wanted: list[str]) -> dict[str, FeatureResult]:
    runner = functools.partial(rows.port_range_verdict, scope.ctx, scope.impair, LIVE_DELAY_MS)
    return {"port range": await _measure(scope.ctx, "port range", runner)}


async def _step_side(scope: _Scope, _wanted: list[str]) -> dict[str, FeatureResult]:
    runner = functools.partial(rows.side_verdict, scope.ctx, scope.impair, LIVE_DELAY_MS)
    return {"side": await _measure(scope.ctx, "side", runner)}


async def _step_rate(scope: _Scope, _wanted: list[str]) -> dict[str, FeatureResult]:
    await scope.impair(ImpairmentParams(rate=rows.RATE))
    runner = functools.partial(rows.rate_verdict, scope.ctx)
    return {"rate": await _measure(scope.ctx, "rate", runner)}


async def _step_loss(scope: _Scope, _wanted: list[str]) -> dict[str, FeatureResult]:
    await scope.impair(ImpairmentParams(loss_pct=rows.LOSS_PCT))
    runner = functools.partial(rows.loss_verdict, scope.ctx)
    return {"loss": await _measure(scope.ctx, "loss", runner)}


@dataclass(frozen=True)
class _StepPlan:
    features: list[str]
    run: Step
    impaired_s: float
    """How long the step's probes keep the link impaired."""


_CONNECT_S = 2 * LIVE_DELAY_MS / 1000
"""One timed connect through a :data:`LIVE_DELAY_MS` delay: the SYN and the echoed byte."""

_STEPS = [
    _StepPlan(["read-back", "delay"], _step_delay, rows.DELAY_PING.seconds),
    _StepPlan(["port range"], _step_port_range, 2 * rows.CONNECT_SAMPLES * _CONNECT_S),
    _StepPlan(["side"], _step_side, rows.CONNECT_SAMPLES * _CONNECT_S),
    _StepPlan(["rate"], _step_rate, rows.RATE_BYTES * 8 / (rows.RATE_KBIT * 1000)),
    _StepPlan(["loss"], _step_loss, rows.LOSS_PING.seconds),
]

LIVE_FEATURES = [feature for step in _STEPS for feature in step.features]
"""The features ``--live`` re-proves on the real link (spec 2026-09-24 §4.3)."""


def live_seconds(features: list[str]) -> int:
    """Roughly how long one direction's cycle keeps the link impaired, for *features*."""
    steps = [step for step in _STEPS if any(f in features for f in step.features)]
    return math.ceil(sum(_ROUND_TRIP_S + step.impaired_s for step in steps))


_GUARDED_PORTS = 4
"""TCP ports a charged guard keeps unimpaired: otto's login to the host, and three it dials on.

This is the workload the bound covers: four guarded ports, and a name and a
route looked up for a handful of destinations. A host that more of the lab is
reached through takes longer, and nothing here grows with the lab."""
_IMPAIR_COMMANDS = 21
"""Host commands one ``impair_link`` call sends besides :func:`_apply_commands`, at most:
the route that places the end, the address and device tables, a name and a route
for each of the guard's :data:`_GUARDED_PORTS` ports, the queue length, the
timer scan, the tree read before the change, after the guard and after the
impairment (two commands each), the launch and its listing. A step starts on a
clean link, so there is no earlier timer to pause. The listings read again while
a timer has not got there yet are charged as the waits' own bound,
:data:`~otto.link.timers.TIMER_WAIT_S`. Counted from the commands
:mod:`otto.link.sitecore` sends: update it when adding a host command to
:func:`~otto.link.manage.impair_link`."""
_REPAIR_COMMANDS = 22
"""Host commands one ``repair_link`` call sends, at most: the routes that place both
ends, the devices of both, the scan and the tree read of the end that is not impaired,
and on the other one: pause the timer (scan, list, stop, list), read, let a clear that was
under way finish (continue, list, read), clear, read back, and discard the timer
(kill, list). Counted as :data:`_IMPAIR_COMMANDS` is, from
:func:`~otto.link.manage.repair_link`. The undo of a repair that fails is not
charged: it ends the cycle, so it happens once."""
_IMPAIR_WAITS_S = TIMER_WAIT_S
"""The one wait of an impair on a clean link: its new timer is seen running."""
_REPAIR_WAITS_S = 3 * TIMER_WAIT_S + KILL_SETTLE_S
"""The waits of a repair: the timer matched to its process, seen paused, seen to finish
the clear it was in the middle of, and seen gone."""
_STATE_COMMANDS = 8
"""Host commands one ``read_link_state`` sends, at most: on each endpoint the route that places
it, its devices, and the two reads of the tree. Where one host has the trees of both ways it is
no more: the route, the devices, and two reads for what is sent and four for what is received.

Hand-counted: update it when adding a host command to
:func:`~otto.link.manage.read_link_state`."""


def _apply_commands() -> int:
    """How many commands otto builds for the longest impair of a step: a port range, guarded."""
    guard = Guard(
        source_ports=frozenset({1}), destination_ports=frozenset(range(1, _GUARDED_PORTS))
    )
    band = (FIRST_SELECTOR_BAND, ImpairmentParams(delay_ms=LIVE_DELAY_MS))
    target = ScopedState.from_selectors(selectors={rows.RANGE_SELECTOR: band}, guard=guard)
    clean = ScopedState.clean()
    return len(list(site_commands(NetEmImpairer(), "dev", current=clean, target=target)))


def _step_worst_s(features: list[str]) -> float:
    """Each requested step: impair, measure every row with its probes timing out, repair.

    Hand-counted: update it when adding a probe or host command to a
    ``_step_*`` function.
    """
    impair = (_IMPAIR_COMMANDS + _apply_commands()) * COMMAND_ALLOWANCE_S + _IMPAIR_WAITS_S
    repair = _REPAIR_COMMANDS * COMMAND_ALLOWANCE_S + _REPAIR_WAITS_S
    state = _STATE_COMMANDS * COMMAND_ALLOWANCE_S
    measure: dict[Step, float] = {
        _step_delay: state + rows.ping_worst_s(rows.DELAY_PING),
        _step_port_range: 3 * rows.CONNECT_SAMPLES * rows.connect_worst_s(),
        _step_side: 2 * rows.CONNECT_SAMPLES * rows.connect_worst_s(),
        _step_rate: rows.transfer_worst_s(),
        _step_loss: rows.ping_worst_s(rows.LOSS_PING),
    }
    steps = [step for step in _STEPS if any(f in features for f in step.features)]
    return sum(impair + measure[step.run] + repair for step in steps)


def live_worst_case_s(features: list[str], directions: int) -> float:
    """Return the longest ``--live`` can run for *features* over *directions*, in seconds.

    Before the cycle: one state read, and the listener sweep's scan and kill
    on both endpoints. Per direction: both ends fingerprinted, the control
    ping, the listeners and the scan for a leftover they reuse, every step
    (``_step_worst_s``) and the listeners' kill. After it: the heal check's
    state read. Hand-counted: update it when adding a probe or host command
    to :func:`run_live` outside its steps.
    """
    state = _STATE_COMMANDS * COMMAND_ALLOWANCE_S
    before = state + 2 * 2 * COMMAND_ALLOWANCE_S
    direction = (
        2 * COMMAND_ALLOWANCE_S
        + rows.ping_worst_s(rows.CONTROL_PING)
        + rows.listeners_worst_s()
        + COMMAND_ALLOWANCE_S
        + _step_worst_s(features)
        + COMMAND_ALLOWANCE_S
    )
    return before + directions * direction + state


# --------------------------------------------------------------------------
# One direction, and the whole cycle
# --------------------------------------------------------------------------


def _skip_all(features: list[str], **kw: Any) -> dict[str, FeatureResult]:
    return {f: FeatureResult(f, Verdict.SKIPPED, **kw) for f in features}


def _unreachable_end(live: _Live, direction: FlowDirection) -> str | None:
    """Why *direction* cannot be probed from lab data alone, or ``None``."""
    for end in (origin_end(live.link, direction), far_end(live.link, direction)):
        if end.host not in live.lab.hosts:
            return f"endpoint host {end.host!r} of link {live.link.id} is not in the loaded lab"
    far = far_end(live.link, direction)
    if not far.ip:
        return (
            f"endpoint {far.host} of link {live.link.id} has no ip to probe — "
            "declare one in lab.json"
        )
    return None


def _failed_after(link: Link, result: FeatureResult, why: str, **kw: Any) -> FeatureResult:
    """Turn *result* into a ``fail`` for *why*, which came after it was measured."""
    kept = result.detail if result.verdict.fails and result.detail else None
    return dataclasses.replace(
        result,
        verdict=Verdict.FAIL,
        reason=None,
        detail=f"{kept}; {why}" if kept else why,
        hint=_clear_it(link),
        **kw,
    )


def _clear_it(link: Link) -> str:
    """Say what to run about an impairment a failed repair left."""
    return (
        f"run `{repair_line(link.id, None)}` to clear it — a repair that failed may have left "
        "the expire timer paused, and then nothing else will"
    )


async def _run_steps(
    live: _Live,
    ctx: ProbeCtx,
    direction: FlowDirection,
    out: dict[str, FeatureResult],
    voided: FeatureResult | None,
    blocked: FeatureResult | None,
) -> None:
    """Run every step that still has a row to fill, recording each row in *out*."""
    for step in _STEPS:
        if live.halted is not None:
            break
        wanted = []
        for feature in (f for f in step.features if f in live.features and f not in out):
            pre = rows.preempted(feature, voided, blocked)
            if pre is not None:
                out[feature] = pre
            else:
                wanted.append(feature)
        if not wanted:
            continue
        ctx.ran, ctx.said = [], []
        scope = _Scope(live, direction, ctx)
        try:
            try:
                found = await step.run(scope, wanted)
            finally:
                live.halted = await scope.repair()
        except _RefusedError as e:
            out.update(_skip_all([f for f in live.features if f not in out], hint=str(e)))
        except _UnverifiedError as e:
            out["read-back"] = FeatureResult(
                "read-back", Verdict.FAIL, detail=str(e), commands=list(ctx.ran)
            )
            out.update(
                _skip_all(
                    [f for f in wanted if f != "read-back"],
                    detail="the impairment did not verify — see read-back",
                )
            )
        except _StepFailedError as e:
            out.update(
                {
                    f: FeatureResult(f, Verdict.FAIL, detail=str(e), commands=list(ctx.ran))
                    for f in wanted
                }
            )
        else:
            out.update({f: scope.close(r) for f, r in found.items()})
        if live.halted is not None:
            # On the step's first row: a step with two keeps what the other measured.
            out[wanted[0]] = _failed_after(live.link, out[wanted[0]], live.halted)
    if live.halted is not None:
        out.update(_skip_all([f for f in live.features if f not in out], hint=live.halted))


async def _run_direction(
    live: _Live, direction: FlowDirection, sandbox: list[FeatureResult]
) -> dict[str, FeatureResult]:
    failed = {r.feature for r in sandbox if r.verdict.fails}
    out = _skip_all([f for f in live.features if f in failed], detail="failed in sandbox")
    todo = [f for f in live.features if f not in out]
    hint = live.halted or _unreachable_end(live, direction)
    if hint is not None or not todo:
        out.update(_skip_all(todo, hint=hint))
        return out
    origin = live.lab.hosts[origin_end(live.link, direction).host]
    far = live.lab.hosts[far_end(live.link, direction).host]
    fp = await live.fingerprint(origin)
    ctx = ProbeCtx(origin, fp, far_end(live.link, direction).ip, backend=pick_backend(fp.tools))
    voided = await rows.control(ctx)
    listening = voided is None and any(f in rows.PROBE_ROWS for f in todo)
    try:
        blocked = None
        if listening:
            # Bound to the far endpoint's address on THIS link: the probes aim
            # there, and nothing else on the host can reach the listeners.
            blocked = await rows.start_listeners(
                ctx, far, await live.fingerprint(far), tag=live.tag, bind=ctx.target
            )
            if blocked is None and far.id in live.left:
                live.reused += await _reused_listeners(live, far)
        await _run_steps(live, ctx, direction, out, voided, blocked)
    finally:
        if listening:
            try:
                await check_root_run(far, f"pkill -f {shlex.quote(rows.kill_pattern(live.tag))}")
            except CheckHostUnreachableError:
                # A failed repair is reported with what was measured; a later run sweeps these.
                if live.halted is None:
                    raise
    return out


_SAFETY_DOCS = (
    "https://otto-sh.readthedocs.io/en/stable/cli/link/safety.html#clearing-is-not-creating"
)


def _occupied(link: Link, state: LinkState) -> str | None:
    """Why the link must not be touched live (it carries state, or cannot be read), or ``None``."""
    for direction, shape in state.by_direction.items():
        if shape is not None and shape.foreign:
            # A repair refuses a tree otto did not write, so suggesting one would dead-end.
            return (
                f"link {link.id} carries a qdisc otto did not create on {direction.value} — "
                f"otto will not touch it, so --live cannot run; see {_SAFETY_DOCS}"
            )
    shapes = list(state.by_direction.values())
    if any(s is not None and (s.whole is not None or s.scoped) for s in shapes):
        return (
            f"link {link.id} already carries an impairment — repair it first, or run without --live"
        )
    if not state.impairable:
        return state.refusal or f"link {link.id} cannot be impaired"
    if state.unreachable or state.read_errors or state.unresolved or None in shapes:
        # An end no route places is unread, exactly like one whose host did not answer.
        reasons = [*state.read_errors.values(), *state.unresolved.values()]
        errors = "; ".join(dict.fromkeys(reasons)) or "a host did not answer"
        return f"could not read link {link.id}'s impairment state: {errors}"
    return None


@dataclass(frozen=True)
class _Tagged:
    """One ``otto-check-*`` tagged process a sweep scan found."""

    pid: int
    age_s: int | None
    """Seconds since it started; ``None`` when ``ps`` printed an ``etime`` otto cannot read."""
    tag: str
    args: str = ""
    """Its command line, as ``ps`` printed it."""


def _parse_scan(output: str) -> list[_Tagged]:
    """Read :data:`SWEEP_SCAN`'s lines: ``<pid> <etime> <args…>``, each carrying a tag."""
    found = []
    for line in output.splitlines():
        fields = line.split(maxsplit=2)
        if len(fields) < _MIN_SCAN_FIELDS or not fields[0].isdigit():
            continue
        tag = _TAG_RE.search(fields[2])
        if tag is not None:
            found.append(_Tagged(int(fields[0]), etime_seconds(fields[1]), tag.group(), fields[2]))
    return found


_LISTEN_PORT_RE = re.compile(r"TCP-LISTEN:(\d+)|\.bind\(\('[^']*', (\d+)\)\)")
"""The port in a listener's command line: socat's ``TCP-LISTEN:<port>``, or the
python3 echo's ``s.bind(('<addr>', <port>))``."""


def _listen_port(args: str) -> int | None:
    """Read the port from an echo listener's command line *args*; ``None`` if it is not one."""
    found = _LISTEN_PORT_RE.search(args)
    if found is None:
        return None
    return int(found.group(1) or found.group(2))


async def _reused_listeners(live: _Live, far: Any) -> list[str]:
    """Name each listener port on *far* a leftover holds instead of this run's own listener.

    A young leftover ``--live`` listener is left by the sweep, and it sits on
    the port and link address this run's listener needs, so this run's
    cannot bind there. The leftover answers this run's probes instead, which
    still measures the link, but the run says whose listener it was. One
    scan, sent only when the sweep left something on *far*.
    """
    scanned = await check_root_run(far, SWEEP_SCAN)
    procs = _parse_scan(scanned.output)
    ours = {_listen_port(p.args) for p in procs if p.tag == live.tag}
    said = []
    for port in rows.LISTEN_PORTS:
        theirs = [p for p in procs if p.tag != live.tag and _listen_port(p.args) == port]
        if port in ours or not theirs:
            continue
        leftover = theirs[0]
        age = run_age([p.age_s for p in procs if p.tag == leftover.tag])
        started = "age unknown" if age is None else f"started {age_text(age)} ago"
        said.append(f"reusing leftover listener on {far.id}:{port} ({leftover.tag}, {started})")
    return said


async def _sweep(live: _Live) -> list[str]:
    """Kill old ``otto-check-*`` processes on either endpoint; say what went and what was left.

    Every process carrying one tag is one run's: its listeners, and the
    connections they forked. The run is as old as its oldest process
    (:func:`~otto.check.sweep.run_age`), and is swept only when that is older
    than :data:`~otto.check.sweep.SWEEP_MIN_AGE_S` (or ``ps`` could not say):
    a younger run may be a check running against this host right now, so its
    processes are left, with a line saying so.
    What is swept still says "earlier or concurrent run" rather than presume
    a crashed one.
    """
    said: list[str] = []
    for host_id in dict.fromkeys([live.link.a.host, live.link.b.host]):
        host = live.lab.hosts.get(host_id)
        if host is None:
            continue
        scanned = await check_root_run(host, SWEEP_SCAN)
        if ps_failed(scanned.output):
            said.append(f"could not list processes on {host_id}; sweep skipped")
            continue
        by_tag: dict[str, list[_Tagged]] = {}
        for proc in _parse_scan(scanned.output):
            by_tag.setdefault(proc.tag, []).append(proc)
        old: list[int] = []
        for tag, procs in by_tag.items():
            age = run_age([p.age_s for p in procs])
            if age is not None and not sweepable(age):
                said.append(left_line(f"otto-check process {tag}", host_id, age))
                live.left.add(host_id)
                continue
            old += [p.pid for p in procs]
            said.append(f"swept otto-check process {tag} on {host_id} ({swept_note(age)})")
        if old:
            await check_root_run(host, kill_command(old))
    return said


def _healed(state: LinkState) -> bool:
    return all(_same(DirectionState(), state.by_direction.get(d)) for d in FlowDirection)


async def run_live(
    lab: Any,
    link: Link,
    directions: frozenset[FlowDirection],
    features: list[str],
    *,
    sandbox: dict[FlowDirection, list[FeatureResult]],
    fingerprints: dict[str, HostFingerprint],
) -> LiveResults:
    """Run the ``--live`` cycle for *features* on *link*, one direction at a time.

    *sandbox* is each direction's placement host's sandbox rows (a feature
    that failed there is skipped live); *fingerprints* are hosts already
    fingerprinted, reused rather than probed again.

    Raises:
        ~otto.check.CheckHostUnreachableError: a probe host did not answer.
        ~otto.link.hostio.LinkHostUnreachableError: a placement host did not
            answer ``impair``. A down host is never a skip. One lost during a
            ``repair`` is that step's failure, so what was measured is kept.
    """
    live = _Live(lab, link, features, new_sandbox().name, dict(fingerprints))
    ordered = [d for d in FlowDirection if d in directions]
    hint = _occupied(link, await live.state())
    if hint is not None:
        return LiveResults({d: list(_skip_all(features, hint=hint).values()) for d in ordered})
    swept = await _sweep(live)
    found = {d: await _run_direction(live, d, sandbox.get(d, [])) for d in ordered}
    if live.touched:
        state = await live.state()
        if not _healed(state):
            for d in live.touched:
                if "read-back" in found[d]:
                    found[d]["read-back"] = _failed_after(
                        link,
                        found[d]["read-back"],
                        "link did not heal after repair",
                        measured=_shapes(state.by_direction),
                        wanted="clean",
                    )
    by_direction = {d: [found[d][f] for f in features] for d in ordered}
    return LiveResults(by_direction, swept + live.reused)


_RANK = {Verdict.FAIL: 0, Verdict.UNSUPPORTED: 0, Verdict.UNMEASURED: 1, Verdict.SKIPPED: 2}


def combine_directions(
    by_direction: dict[FlowDirection, list[FeatureResult]],
) -> list[FeatureResult]:
    """One row per feature for a host that carries several directions (an in-path middlebox).

    The worst verdict wins, and a non-passing row names the direction it came
    from, with the details of both when both failed; a single direction's rows
    come back unchanged.
    """
    if len(by_direction) == 1:
        [only] = by_direction.values()
        return only
    combined = []
    for results in zip(*by_direction.values(), strict=True):
        pairs = list(zip(by_direction, results, strict=True))
        first, worst = min(pairs, key=lambda p: _RANK.get(p[1].verdict, 3))
        if worst.verdict is not Verdict.PASS:
            named = [p for p in pairs if p[0] is first or p[1].verdict.fails]
            details = [f"{d.value}: {r.detail}" if r.detail else d.value for d, r in named]
            worst = dataclasses.replace(worst, detail="; ".join(details))
        combined.append(worst)
    return combined
