"""``otto host probe`` reports a login that outlasts its own timeout as that timeout.

A double row: the survey's real own-session opener and the real
``session_login``, over a host whose ``run`` never answers. The login's
timeout is ``0.2`` s and the survey's budget its usual 90 s. One step of the
clock takes both past the login's end: the loop's, which ``asyncio.wait_for``
reads, and the survey's own ``time.monotonic``, which moves by that step alone,
so that a slow machine cannot spend a short budget before the login is opened.

The judge checks the row's state, tier and the survey's return time first,
each as a plain assertion, so a wrong double never reads as the known
break. It then names the detail parts that fail: the budget blamed for the
login's own timeout, and the timeout not named. The expected failure is
those two parts exactly, raised as :class:`LoginTimeoutMisreported`; any
other set of failed parts is a different break and fails as itself.
"""

import asyncio
import types

import pytest

from otto.host.survey import engine
from tests._fixtures.clock import stepped_loop_clock
from tests.unit.host._session_feed import running_at
from tests.unit.host.survey._seams import row, unix

LOGIN_S = 0.2
_OPENER = engine._open_own_session
"""The real opener, kept before the ``seams`` fixture replaces it."""

BLAMED = "the budget blamed for the login's timeout"
UNNAMED = "the login's timeout not named"
BOTH_DETAIL_PARTS = frozenset({BLAMED, UNNAMED})
"""The detail parts that misreport a login that outlasts its own timeout today."""


class LoginTimeoutMisreported(AssertionError):  # noqa: N818 - named for what was found
    """The row words the login's own timeout as the spent survey budget; raised only by
    :func:`judge_login_row`."""


def detail_faults(detail: str, *, login_s: float, budget_s: float) -> "set[str]":
    """The parts of *detail* that misreport the shorter of the two bounds."""
    if budget_s <= login_s:
        return set()
    faults = set()
    if engine._BUDGET_SPENT in detail:
        faults.add(BLAMED)
    if str(login_s) not in detail:
        faults.add(UNNAMED)
    return faults


def judge_login_row(
    row, elapsed: float, *, login_s: float, budget_s: float, returned_by: float
) -> None:
    """State, tier and return time first; then the detail, by its failing parts."""
    assert row.state == "timeout", f"the login row is {row.state}, not timeout: {row}"
    assert row.tier == "login", f"the row is the {row.tier} tier, not login: {row}"
    assert elapsed < returned_by, f"the probe returned after {elapsed}s, not before {returned_by}s"
    faults = detail_faults(row.detail, login_s=login_s, budget_s=budget_s)
    if faults == BOTH_DETAIL_PARTS:
        raise LoginTimeoutMisreported(f"{sorted(faults)}: {row.detail!r}")
    assert not faults, f"{sorted(faults)}: {row.detail!r}"


async def _survey_over_a_silent_login(
    monkeypatch, *, login_s: float = LOGIN_S
) -> "tuple[object, float, list[str]]":
    """Run the survey over a host whose login never answers; the row, the time, the opens."""
    monkeypatch.setattr(engine, "_open_own_session", _OPENER)
    monkeypatch.setattr(engine, "_shell_login_budget", lambda host, term=None: login_s)
    entered: list[str] = []
    opened = asyncio.Event()

    async def never(cmd, **kw):
        entered.append(cmd)
        opened.set()
        await asyncio.get_running_loop().create_future()

    host = unix(valid_terms=["ssh"], valid_transfers=["shell"])
    monkeypatch.setattr(host, "run", never)
    with stepped_loop_clock() as clock:
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(engine, "time", types.SimpleNamespace(monotonic=lambda: clock.offset))
        async with running_at(engine.run_survey(host), opened.wait(), cmd="the survey") as survey:
            start = loop.time()
            clock.advance(1.0)
            got = await survey
        elapsed = loop.time() - start
    return row(got, "ssh", 1), elapsed, entered


@pytest.mark.asyncio
@pytest.mark.usefixtures("seams")
@pytest.mark.xfail(
    strict=True,
    raises=LoginTimeoutMisreported,
    reason="the probe words its login's own timeout as the spent survey budget (#1341)",
)
async def test_a_login_that_outlasts_its_timeout_is_reported_as_that_timeout(monkeypatch):
    row, elapsed, entered = await _survey_over_a_silent_login(monkeypatch)
    assert entered == ["true"], f"the login was opened other than once: {entered}"
    budget = engine.SURVEY_BUDGET_S
    judge_login_row(row, elapsed, login_s=LOGIN_S, budget_s=budget, returned_by=budget)


@pytest.mark.asyncio
@pytest.mark.usefixtures("seams")
async def test_control_a_spent_budget_is_still_worded_as_the_budget(monkeypatch):
    """The step of one second lies between the two limits: only the budget can have ended it."""
    login = 5.0
    monkeypatch.setattr(engine, "SURVEY_BUDGET_S", 0.05)
    row, elapsed, entered = await _survey_over_a_silent_login(monkeypatch, login_s=login)
    assert entered == ["true"], f"the login was opened other than once: {entered}"
    assert engine._BUDGET_SPENT in row.detail, row
    judge_login_row(row, elapsed, login_s=login, budget_s=0.05, returned_by=login - 1)


def _judge_planted(row, elapsed: float) -> None:
    judge_login_row(row, elapsed, login_s=LOGIN_S, budget_s=90.0, returned_by=90.0)


def _planted(detail: str, state: str = "timeout", tier: str = "login") -> object:
    return types.SimpleNamespace(state=state, tier=tier, detail=detail)


def test_control_the_judge_refuses_a_budget_row_and_takes_a_named_timeout():
    with pytest.raises(LoginTimeoutMisreported):
        _judge_planted(_planted(engine._BUDGET_SPENT), 1.0)
    _judge_planted(_planted("no session within 0.2s"), 1.0)


@pytest.mark.parametrize(
    ("detail", "part"),
    [
        pytest.param(f"{engine._BUDGET_SPENT} after 0.2s", BLAMED, id="blamed-alone"),
        pytest.param("no session within the login budget", UNNAMED, id="unnamed-alone"),
    ],
)
def test_control_one_detail_part_alone_is_another_break(detail, part):
    with pytest.raises(AssertionError, match=part) as refused:
        _judge_planted(_planted(detail), 1.0)
    assert not isinstance(refused.value, LoginTimeoutMisreported)


@pytest.mark.parametrize(
    ("row", "elapsed", "clause"),
    [
        pytest.param(_planted("x 0.2", state="supported"), 1.0, "not timeout", id="state"),
        pytest.param(_planted("x 0.2", tier="dial"), 1.0, "not login", id="tier"),
        pytest.param(_planted("x 0.2"), 90.0, "not before", id="elapsed"),
    ],
)
def test_control_state_tier_and_time_are_each_refused_by_their_own_clause(row, elapsed, clause):
    with pytest.raises(AssertionError, match=clause) as refused:
        _judge_planted(row, elapsed)
    assert not isinstance(refused.value, LoginTimeoutMisreported)
