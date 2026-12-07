"""The running-loop leak guard must fail the test that LEFT the loop running.

Issue #381: asyncio's running-loop slot is thread-local, so a test that returns
with ``asyncio._get_running_loop()`` still set poisons every later test on that
worker which drives a loop of its own (``RuntimeError: Cannot run the event
loop while another loop is running``) — attributed to the victim, on unchanged
code. ``tests/conftest.py``'s boundary hook raises
:class:`~tests._fixtures._loop_reaper.LeakedRunningLoopError` instead, naming
the leaker.

The pure decision lives in ``running_loop_leak_reason`` and is unit-tested in
``test_loop_reaper.py``; what this module pins is the WIRING — that the hook is
still installed and still reaches that decision. So it runs a real inner pytest
session (the checkout's root conftest registered as a plugin, exactly as an xdist
worker gets it) over a test that parks a ``run_until_complete`` in a greenlet —
Playwright's mechanism, reproduced without Playwright. Deleting the hook from
``tests/conftest.py`` turns this red.
"""

import pytest

from tests._fixtures.root_conftest_pytester import INNER_ARGS, root_conftest_session

pytest_plugins = ["pytester"]

# The leak, without Playwright: a greenlet parked inside run_until_complete
# leaves the loop registered as running on this thread, because the greenlet
# switch does not unwind ``run_forever``'s finally. The greenlet is kept alive
# on purpose — dropping the last reference throws GreenletExit into it, which
# unwinds the loop and un-leaks it.
PROBE_TEST = """\
import asyncio

import greenlet

_PARKED = []


def test_parks_a_running_loop_in_a_greenlet():
    loop = asyncio.new_event_loop()
    caller = greenlet.getcurrent()

    async def _park():
        caller.switch()

    parked = greenlet.greenlet(lambda: loop.run_until_complete(_park()))
    _PARKED.append(parked)
    parked.switch()
    assert asyncio._get_running_loop() is loop
"""


def test_a_test_that_leaves_a_running_loop_fails_by_its_own_name(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    root_conftest_session(pytester, monkeypatch)
    (pytester.path / "test_probe_leaks_a_running_loop.py").write_text(PROBE_TEST)

    result = pytester.runpytest_subprocess(*INNER_ARGS, timeout=180)
    combined = str(result.stdout) + str(result.stderr)

    # The test body itself passes — the leak is only decidable at the boundary,
    # which is the whole point: teardown errors it.
    result.assert_outcomes(passed=1, errors=1)
    assert "LeakedRunningLoopError" in combined, combined
    assert "test_parks_a_running_loop_in_a_greenlet" in combined, combined
    assert "registered as RUNNING" in combined, combined


# Issue #1607: Playwright's dispatcher loop is left registered as running on
# purpose after every sync call, so the guard cannot fail it — but it must not
# reach the next test either. The probe builds its loop from a file under a
# ``playwright/`` directory, which is how ``classify_loop_origin`` recognises
# Playwright's frames; the boundary hook must take it into custody.
#
# It parks the loop as Playwright does, not as PROBE_TEST does: the dispatcher
# greenlet runs ``run_forever`` and switches back to the caller from a plain
# loop callback (``wait_for_future``'s done callback), never from inside a task
# step. From inside a step the parked task would stay the thread's current task
# (per thread since Python 3.14), and the next test's ``asyncio.run`` could
# never step a task of its own: a hang no custody of the loop can cure.
BROWSER_ORIGIN_PROBE = """\
import asyncio

import greenlet

_PARKED = []


def test_leaves_playwrights_loop_running():
    loop = asyncio.new_event_loop()
    caller = greenlet.getcurrent()
    loop.call_soon(caller.switch)
    parked = greenlet.greenlet(loop.run_forever)
    _PARKED.append(parked)
    parked.switch()
    assert asyncio._get_running_loop() is loop
"""

# The inner session's own bound: a victim that cannot run its loop fails there,
# by name, long before the outer test's timeout.
INNER_TIMEOUT = ["-o", "timeout=60"]

VICTIM_TEST = """\
import asyncio


def test_a_later_test_can_run_a_loop_of_its_own():
    assert asyncio._get_running_loop() is None
    assert asyncio.run(asyncio.sleep(0, result=42)) == 42
"""


def test_playwrights_running_loop_does_not_reach_the_next_test(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    root_conftest_session(pytester, monkeypatch)
    browser_dir = pytester.path / "playwright"
    browser_dir.mkdir()
    (browser_dir / "test_probe_browser_loop.py").write_text(BROWSER_ORIGIN_PROBE)
    (pytester.path / "test_probe_victim.py").write_text(VICTIM_TEST)

    result = pytester.runpytest_subprocess(
        *INNER_ARGS,
        *INNER_TIMEOUT,
        "-p",
        "no:randomly",
        "playwright/test_probe_browser_loop.py",
        "test_probe_victim.py",
        timeout=180,
    )
    combined = str(result.stdout) + str(result.stderr)

    result.assert_outcomes(passed=2)
    assert "LeakedRunningLoopError" not in combined, combined
    assert "another loop is running" not in combined, combined


# A browser test whose own teardown fails (report_browser's console-error guard
# asserts there) must not leave Playwright's loop behind either: the custody
# holds on the boundary hook's failure path too.
FAILING_TEARDOWN_PROBE = (
    BROWSER_ORIGIN_PROBE.replace("import greenlet\n", "import greenlet\nimport pytest\n")
    + """

@pytest.fixture(autouse=True)
def _teardown_fails():
    yield
    raise AssertionError("the browser test's teardown failed")
"""
)


def test_playwrights_loop_does_not_reach_the_next_test_after_a_failing_teardown(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    root_conftest_session(pytester, monkeypatch)
    browser_dir = pytester.path / "playwright"
    browser_dir.mkdir()
    (browser_dir / "test_probe_browser_loop.py").write_text(FAILING_TEARDOWN_PROBE)
    (pytester.path / "test_probe_victim.py").write_text(VICTIM_TEST)

    result = pytester.runpytest_subprocess(
        *INNER_ARGS,
        *INNER_TIMEOUT,
        "-p",
        "no:randomly",
        "playwright/test_probe_browser_loop.py",
        "test_probe_victim.py",
        timeout=180,
    )
    combined = str(result.stdout) + str(result.stderr)

    # The probe passes and errors at its teardown; the victim after it passes.
    result.assert_outcomes(passed=2, errors=1)
    assert "the browser test's teardown failed" in combined, combined
    assert "LeakedRunningLoopError" not in combined, combined
