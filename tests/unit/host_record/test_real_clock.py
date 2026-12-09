"""What reads or waits on the real clock inside generation, and the budgets otto sits out."""

import asyncio
import time

import pytest

from otto import utils
from otto.host.survey import engine

from . import _generate
from ._generate import write_all
from ._install import FLOAT_ROUNDING, REAL_TIME_ENV, installed
from ._ledger import HarnessFault, Ledger
from ._marks import GENERATION
from ._record import Recorder
from .calls import calls_for
from .scenarios_ssh import build_world


def _installed(**kwargs):
    ledger = Ledger()
    recorder = Recorder(ledger)
    return installed(build_world("base"), recorder, ledger, **kwargs), ledger, recorder


@pytest.mark.asyncio
async def test_a_real_sleep_on_the_loops_thread_is_a_fault_naming_the_caller():
    real = time.sleep
    context, ledger, _recorder = _installed()
    with context, pytest.raises(HarnessFault, match=r"time\.sleep\(0\.5\) at \S+:\d+"):
        time.sleep(0.5)  # noqa: ASYNC251 -- the sleep under test
    assert len(ledger.faults) == 1
    assert time.sleep is real


@pytest.mark.asyncio
async def test_the_real_clock_readers_are_faults_inside_installed():
    context, ledger, _recorder = _installed()
    with context:
        with pytest.raises(HarnessFault, match=r"utils\.wait_for reached"):
            utils.wait_for(lambda: True, 1)
        with pytest.raises(HarnessFault, match="survey _Deadline reached"):
            engine._Deadline(5)
    assert len(ledger.faults) == 2
    assert engine._Deadline(5).remaining() > 0


def test_a_wait_forever_names_the_scenario_and_call():
    loop = asyncio.new_event_loop()

    async def hangs() -> None:
        context, _ledger, _recorder = _installed(where="unix-ssh run (live)")
        with context:
            await loop.create_future()

    task = loop.create_task(hangs())
    try:
        with pytest.raises(HarnessFault, match=r"wait forever.*\(unix-ssh run \(live\)\)"):
            loop.run_until_complete(task)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            loop.run_until_complete(task)
    finally:
        loop.close()


@pytest.mark.asyncio
async def test_real_time_installs_no_clock_and_a_short_wait_really_waits(monkeypatch):
    monkeypatch.setenv(REAL_TIME_ENV, "1")
    loop = asyncio.get_running_loop()
    context, _ledger, _recorder = _installed()
    own_selector = loop._selector
    with context as clock:
        assert loop._selector is own_selector
        started = time.monotonic()
        await asyncio.sleep(0.05)
        assert time.monotonic() - started >= 0.05
    assert clock.virtual_seconds == 0
    assert "time" not in vars(loop)


@GENERATION
@pytest.mark.asyncio
async def test_each_scenarios_timing_is_returned_and_kept_out_of_its_record(tmp_path, monkeypatch):
    monkeypatch.setattr(
        _generate, "calls_for", lambda s: [c for c in calls_for(s) if c.id in ("run", "exec")]
    )
    ssh = _generate.scenarios()["unix-ssh"]
    monkeypatch.setattr(_generate, "scenarios", lambda: {"unix-ssh": ssh})
    timings: dict = {}
    await write_all(tmp_path, None, timings)
    timing = timings["unix-ssh"]
    assert "virtual" in timing.line("unix-ssh")
    assert "virtual" not in (tmp_path / "unix-ssh.json").read_text()


# --- sites by their module file: code compiled under otto's own file names ---

_SITES = """
import asyncio

def classify_tail(tail):
    return tail

async def read():
    await asyncio.Event().wait()

async def _pump_remote_to_stdout():
    await asyncio.Event().wait()

async def _read_within(budget):
    await CANCEL_SAFE["await_within"](read(), budget)

async def _collect(budget, stop):
    await _read_within(budget)

async def _settle():
    await _collect(0.5, lambda _t: False)

async def logout():
    await _collect(10, bool)
    await _settle()
    await _collect(10, lambda t: classify_tail(t) == "login")

async def logout_unknown():
    pass

async def _run_bridge():
    await asyncio.wait([asyncio.ensure_future(_pump_remote_to_stdout())], timeout=0.2)
    try:
        await asyncio.wait_for(asyncio.shield(asyncio.ensure_future(read())), 0.5)
    except asyncio.TimeoutError:
        pass

async def elsewhere():
    await asyncio.wait([asyncio.ensure_future(read())], timeout=3)

async def _drain_to_quiet():
    await _read_within(0.1)

async def _settle_recancel():
    await _collect_recancel(0.5)

async def _collect_recancel(budget):
    await CANCEL_SAFE["cancel_until_done"](budget)
"""

_CANCEL_SAFE = """
import asyncio

async def await_within(awaitable, timeout):
    await asyncio.wait({asyncio.ensure_future(awaitable)}, timeout=timeout)

async def cancel_until_done(timeout):
    await asyncio.wait({asyncio.ensure_future(asyncio.Event().wait())}, timeout=timeout)
"""


def _site_functions(path: str, source: str = _SITES) -> dict:
    cancel_safe: dict = {}
    exec(compile(_CANCEL_SAFE, "/x/src/otto/host/cancel_safe.py", "exec"), cancel_safe)  # noqa: S102
    namespace: dict = {"CANCEL_SAFE": cancel_safe}
    exec(compile(source, path, "exec"), namespace)  # noqa: S102 -- a site under otto's file name
    return namespace


@pytest.mark.asyncio
async def test_logouts_waits_are_noted_by_name_and_budget_and_its_settle_is_quiet():
    console = _site_functions("/x/src/otto/host/console.py")
    context, ledger, recorder = _installed()
    with context as clock:
        await console["logout"]()
    assert clock.expired == []
    # The copy of logout here leaves its reads running (otto's own cancels them): those
    # are the only faults, and they are named.
    assert ledger.faults
    assert set(ledger.faults) == {"left running: task read"}
    assert [delay for delay, _site in clock.sleeps] == [0.5]
    notes = [n for n in recorder.internal if n["note"] == "waited-out"]
    assert notes == [
        {
            "note": "waited-out",
            "function": "logout",
            "wait": "first-bytes",
            "budget": "login_timeout",
        },
        {
            "note": "waited-out",
            "function": "logout",
            "wait": "login-after-eof",
            "budget": "login_timeout",
        },
    ]


@pytest.mark.asyncio
async def test_a_logout_wait_of_an_unknown_shape_is_a_fault():
    source = _SITES.replace("await _collect(10, bool)", "await _collect(10, str.isspace)")
    namespace = _site_functions("/x/src/otto/host/console.py", source)
    context, ledger, recorder = _installed()
    with context as clock:
        await namespace["logout"]()
    assert any("a wait it does not know" in fault for fault in ledger.faults)
    assert len(clock.expired) == 1
    assert [n["wait"] for n in recorder.internal if n["note"] == "waited-out"] == [
        "login-after-eof"
    ]


@pytest.mark.asyncio
async def test_only_the_bridges_drain_is_quiet_and_any_other_expiry_is_expired():
    interact = _site_functions("/x/src/otto/host/interact.py")
    other = _site_functions("/x/src/otto/host/console.py")
    context, _ledger, recorder = _installed()
    with context as clock:
        await interact["_run_bridge"]()
        await other["elsewhere"]()
    assert [delay for delay, _site in clock.sleeps] == [0.2]
    assert len(clock.expired) == 2  # the reader's shield in _run_bridge, and elsewhere
    assert not [n for n in recorder.internal if n["note"] == "waited-out"]


@pytest.mark.asyncio
async def test_the_recorder_is_reachable_only_while_installed():
    from ._install import current_recorder

    with pytest.raises(HarnessFault, match="outside installed"):
        current_recorder()
    context, _ledger, recorder = _installed()
    with context:
        assert current_recorder() is recorder


@pytest.mark.asyncio
async def test_a_re_cancel_wait_is_never_quiet_nor_a_budget_sat_out():
    """``cancel_until_done``'s wait under each site: a read slow to honour its cancellation."""
    telnet = _site_functions("/x/src/otto/host/telnet.py")
    console = _site_functions(
        "/x/src/otto/host/console.py",
        _SITES.replace("async def _settle_recancel", "async def _settle_unused")
        .replace("await _collect(0.5, lambda _t: False)", "await _collect_recancel(0.5)")
        .replace("await _collect(10, bool)", "await _collect_recancel(10)"),
    )
    context, ledger, _recorder = _installed()
    with context as clock:
        await telnet["_drain_to_quiet"]()  # a read's own wait: quiet
        assert len(clock.sleeps) == 1
        telnet["_drain_to_quiet"].__globals__["_read_within"] = telnet["_collect_recancel"]
        await telnet["_drain_to_quiet"]()  # the re-cancel wait: expired
        await console["_settle"]()
        await console["logout"]()
    assert len(clock.sleeps) == 1
    assert len(clock.expired) == 4
    assert any("a wait it does not know" in fault for fault in ledger.faults)


@pytest.mark.asyncio
async def test_an_executor_job_while_installed_is_a_fault_naming_the_callable():
    """Generation runs no thread: a job submitted while installed is refused and named."""
    loop = asyncio.get_running_loop()
    context, ledger, _recorder = _installed()
    with context, pytest.raises(HarnessFault, match=r"run_in_executor\(monotonic\)"):
        loop.run_in_executor(None, time.monotonic)
    assert len(ledger.faults) == 1
    assert await loop.run_in_executor(None, time.monotonic) > 0  # the loop's own again


@pytest.mark.asyncio
@pytest.mark.parametrize("real", [True, False])
async def test_the_real_clock_switch_really_sleeps_and_the_virtual_one_does_not(monkeypatch, real):
    """With ``OTTO_HOST_RECORD_REAL_TIME=1`` the loop really sleeps; without, it does not.

    The name is declared (``ambient()`` raises ``KeyError`` on an undeclared one), so its
    reader can see it; the value is set here, after the strip, so this does not show that
    a value exported in the shell survives the strip (``AMBIENT_OPT_INS`` is what spares it).
    """
    from ._install import REAL_TIME_ENV

    if real:
        monkeypatch.setenv(REAL_TIME_ENV, "1")
    else:
        monkeypatch.delenv(REAL_TIME_ENV, raising=False)
    context, _ledger, _recorder = _installed()
    with context as clock:
        started = time.perf_counter()
        await asyncio.sleep(0.3)
        took = time.perf_counter() - started
    assert clock.asked == pytest.approx(0.3)
    if real:
        assert took >= 0.3
    else:
        # the jump was the wait
        assert clock.virtual_seconds == pytest.approx(0.3, abs=FLOAT_ROUNDING)


@pytest.mark.asyncio
async def test_real_time_refuses_an_executor_job_too(monkeypatch):
    monkeypatch.setenv(REAL_TIME_ENV, "1")
    loop = asyncio.get_running_loop()
    context, ledger, _recorder = _installed()
    with context, pytest.raises(HarnessFault, match=r"run_in_executor\(monotonic\)"):
        loop.run_in_executor(None, time.monotonic)
    assert len(ledger.faults) == 1
    assert "run_in_executor" not in vars(loop)
