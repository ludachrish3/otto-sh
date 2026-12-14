"""Pins: a per-test alarm ends a hung async test and names the await it hung in (#2036).

pytest-timeout's signal handler raises ``Failed`` in whatever frame the main
thread is in. For an async test parked in the loop's ``select`` that ends the
test; for one whose alarm lands inside a task step or a callback, asyncio keeps
the exception (as that task's result, or a logged callback error) and the test
hangs on with its timeout spent — a conformance-bed item held its lane to the
wall limit that way (#2036). :mod:`otto.suite._retry` cancels the test's task
instead and dumps every task's await chain first.

Each pin materializes a tiny tree and runs it in a subprocess with its own
rootdir, as ``test_retry_semantics.py`` does, registering the plugin the way
``tests/conftest.py`` and ``otto test`` do.

Proven red against the tree without the alarm plugin (``otto.suite._retry``) registered: the busy
pins run into the subprocess's own timeout (the test never ends), and the dump
pin finds no await chain.
"""

import ast
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from textwrap import dedent

import pytest

from tests._fixtures.paths import CHECKOUT_ROOT

_INNER_INI = dedent(
    """\
    [pytest]
    timeout_method = signal
    timeout_func_only = true
    asyncio_mode = strict
    asyncio_default_fixture_loop_scope = function
    filterwarnings = error
    markers =
        retry(n): retry the test body up to n times
    """
)

_INNER_CONFTEST = dedent(
    """\
    import pytest

    from otto.suite import _retry
    from otto.suite._retry import retry_hookwrapper


    def pytest_configure(config):
        config.pluginmanager.register(_retry, name="otto-alarm")


    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_call(item):
        yield from retry_hookwrapper(item)
    """
)

# A test that keeps a task stepping all the time, so the alarm lands inside a
# task step rather than in `select` — the shape whose Failed asyncio swallowed.
_BUSY_PRELUDE = dedent(
    """\
    import asyncio

    import pytest


    async def _spin():
        while True:
            sum(range(20000))
            await asyncio.sleep(0)


    async def parked_on_purpose():
        await asyncio.get_running_loop().create_future()
    """
)

# pytest-timeout's own failure at a 1 s timeout: "Timeout >1.0s" at its
# declared floor (2.3.1), "Timeout (>1.0s) from pytest-timeout" from 2.4.
_TIMED_OUT = re.compile(r"Failed: Timeout \(?>1\.0s")

# Bound on a pin's subprocess: a test the alarm fails to end hangs into it.
_SUBPROCESS_BOUND_S = 60


def _run_inner(
    tmp_path: Path, test_body: str
) -> "tuple[subprocess.CompletedProcess[str] | None, float]":
    """Run the tree; the process (``None`` when it hung past the bound) and the seconds it took."""
    (tmp_path / "pytest.ini").write_text(_INNER_INI)
    (tmp_path / "conftest.py").write_text(_INNER_CONFTEST)
    (tmp_path / "test_inner.py").write_text(_BUSY_PRELUDE + dedent(test_body))
    argv = [
        sys.executable,
        "-m",
        "pytest",
        "test_inner.py",
        "-q",
        "--no-cov",
        "-p",
        "no:cacheprovider",
        "-p",
        "no:tach",
        "-p",
        "no:xdist",
    ]
    env = {k: v for k, v in os.environ.items() if k != "PYTEST_ADDOPTS"}
    started = time.monotonic()
    try:
        result = subprocess.run(
            argv,
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=_SUBPROCESS_BOUND_S,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, time.monotonic() - started
    return result, time.monotonic() - started


@pytest.mark.serial_timing
def test_a_busy_async_test_fails_on_its_timeout_instead_of_hanging(tmp_path):
    """The alarm lands in a task step here, where a raised ``Failed`` became a
    task's result and the test went on waiting forever."""
    result, elapsed = _run_inner(
        tmp_path,
        """\

        @pytest.mark.asyncio
        @pytest.mark.timeout(1)
        async def test_hangs_while_a_task_spins():
            spinner = asyncio.create_task(_spin())
            try:
                await parked_on_purpose()
            finally:
                spinner.cancel()
        """,
    )
    assert result is not None, f"the hung test outlived its timeout ({elapsed:.0f}s)"
    assert "1 failed" in result.stdout, result.stdout + result.stderr
    assert _TIMED_OUT.search(result.stdout), result.stdout
    assert "CancelledError" not in result.stdout.split("short test summary")[-1], result.stdout
    assert elapsed < 20, f"the timeout ended the test only after {elapsed:.1f}s"


@pytest.mark.serial_timing
def test_the_dump_names_the_await_the_test_is_parked_on(tmp_path):
    """faulthandler shows an idle loop's thread, never the coroutine; the dump
    walks each task's await chain down to the coroutine that waits."""
    result, _ = _run_inner(
        tmp_path,
        """\

        @pytest.mark.asyncio
        @pytest.mark.timeout(1)
        async def test_hangs_idle():
            await parked_on_purpose()
        """,
    )
    assert result is not None
    assert "1 failed" in result.stdout, result.stdout + result.stderr
    assert "pending asyncio task(s)" in result.stderr, result.stderr
    assert "in parked_on_purpose" in result.stderr, result.stderr
    assert "in test_hangs_idle" in result.stderr, result.stderr


@pytest.mark.serial_timing
def test_a_test_that_refuses_its_cancellation_still_fails(tmp_path):
    """The cancellation gets the run's teardown deadline (10 s by default) to
    end the test; past it, the alarm raises its failure the old way."""
    result, elapsed = _run_inner(
        tmp_path,
        """\

        @pytest.mark.asyncio
        @pytest.mark.timeout(1)
        async def test_swallows_its_cancellation():
            try:
                await parked_on_purpose()
            except asyncio.CancelledError:
                pass
            await parked_on_purpose()
        """,
    )
    assert result is not None, f"the test outlived its timeout and its grace ({elapsed:.0f}s)"
    assert "1 failed" in result.stdout, result.stdout + result.stderr
    assert _TIMED_OUT.search(result.stdout), result.stdout


@pytest.mark.serial_timing
def test_a_test_that_returns_after_its_cancellation_still_fails(tmp_path):
    """A test that catches its cancellation and returns normally timed out
    all the same: the expired alarm decides the outcome, not how the body
    ended. It used to pass, the recorded timeout dropped on the way out."""
    result, elapsed = _run_inner(
        tmp_path,
        """\

        @pytest.mark.asyncio
        @pytest.mark.timeout(1)
        async def test_returns_after_its_cancellation():
            try:
                await parked_on_purpose()
            except asyncio.CancelledError:
                return
        """,
    )
    assert result is not None, f"the test outlived its timeout ({elapsed:.0f}s)"
    assert "1 failed" in result.stdout, result.stdout + result.stderr
    assert _TIMED_OUT.search(result.stdout), result.stdout


@pytest.mark.serial_timing
def test_a_test_that_raises_another_error_after_its_cancellation_reports_the_timeout(tmp_path):
    """A cleanup error raised while the cancellation unwinds is a symptom: the
    failure is the timeout, the cleanup error kept as its context."""
    result, elapsed = _run_inner(
        tmp_path,
        """\

        @pytest.mark.asyncio
        @pytest.mark.timeout(1)
        async def test_raises_while_unwinding():
            try:
                await parked_on_purpose()
            except asyncio.CancelledError:
                raise RuntimeError("cleanup broke while unwinding")
        """,
    )
    assert result is not None, f"the test outlived its timeout ({elapsed:.0f}s)"
    assert "1 failed" in result.stdout, result.stdout + result.stderr
    summary = result.stdout.split("short test summary")[-1]
    assert _TIMED_OUT.search(summary), result.stdout
    assert "cleanup broke while unwinding" in result.stdout, result.stdout


@pytest.mark.serial_timing
def test_a_retried_attempt_that_returns_after_its_cancellation_still_fails(tmp_path):
    """The retry loop's per-attempt alarm reaches the same verdict: an attempt
    that swallows its cancellation and returns is a timed-out attempt, never a pass."""
    result, elapsed = _run_inner(
        tmp_path,
        """\
        import pathlib

        _COUNTER = pathlib.Path(__file__).with_name("attempts.count")


        @pytest.mark.retry(2)
        @pytest.mark.asyncio
        @pytest.mark.timeout(1)
        async def test_returns_on_retry():
            runs = int(_COUNTER.read_text()) + 1 if _COUNTER.exists() else 1
            _COUNTER.write_text(str(runs))
            if runs == 1:
                raise ValueError("fail fast so the retry path runs")
            try:
                await parked_on_purpose()
            except asyncio.CancelledError:
                return
        """,
    )
    assert result is not None, f"the retried attempt outlived its timeout ({elapsed:.0f}s)"
    assert "1 failed" in result.stdout, result.stdout + result.stderr
    assert "RetryAttemptTimeoutError" in result.stdout, result.stdout


@pytest.mark.serial_timing
def test_a_sync_test_keeps_pytest_timeouts_own_failure(tmp_path):
    """No task to cancel: the handler leaves the alarm to pytest-timeout's own
    path, whole, at whichever version is installed — the floor run reads no
    attribute its floor lacks (the wheel smoke at the floors found one)."""
    result, elapsed = _run_inner(
        tmp_path,
        """\
        import time


        @pytest.mark.timeout(1)
        def test_sleeps_past_its_timeout():
            time.sleep(30)
        """,
    )
    assert result is not None, f"the sync test outlived its timeout ({elapsed:.0f}s)"
    assert "1 failed" in result.stdout, result.stdout + result.stderr
    assert _TIMED_OUT.search(result.stdout), result.stdout
    assert "pending asyncio task(s)" not in result.stderr, result.stderr
    assert elapsed < 20


@pytest.mark.serial_timing
def test_a_retried_async_attempt_is_bounded_too(tmp_path):
    """The retry loop's per-attempt alarm goes through the same handling."""
    result, elapsed = _run_inner(
        tmp_path,
        """\
        import pathlib

        _COUNTER = pathlib.Path(__file__).with_name("attempts.count")


        @pytest.mark.retry(2)
        @pytest.mark.asyncio
        @pytest.mark.timeout(1)
        async def test_hangs_on_retry():
            runs = int(_COUNTER.read_text()) + 1 if _COUNTER.exists() else 1
            _COUNTER.write_text(str(runs))
            if runs == 1:
                raise ValueError("fail fast so the retry path runs")
            spinner = asyncio.create_task(_spin())
            try:
                await parked_on_purpose()
            finally:
                spinner.cancel()
        """,
    )
    assert result is not None, f"the retried attempt outlived its timeout ({elapsed:.0f}s)"
    assert "1 failed" in result.stdout, result.stdout + result.stderr
    assert "RetryAttemptTimeoutError" in result.stdout, result.stdout
    assert elapsed < 20


def test_otto_test_registers_the_alarm_plugin():
    """``otto test``'s session hands pytest the module as a plugin."""
    source = (CHECKOUT_ROOT / "src" / "otto" / "suite" / "run.py").read_text()
    assert "plugins: list[object] = [otto_plugin, fixtures_plugin, _retry]" in source


def test_the_dev_conftest_registers_the_alarm_plugin():
    """Bare ``pytest`` over this suite registers it from the root conftest's configure."""
    tree = ast.parse((CHECKOUT_ROOT / "tests" / "conftest.py").read_text())
    configure = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "pytest_configure"
    )
    registered = [
        node
        for node in ast.walk(configure)
        if isinstance(node, ast.Call)
        and getattr(node.func, "attr", None) == "register"
        and node.args
        and getattr(node.args[0], "id", None) == "_retry"
    ]
    assert registered, "tests/conftest.py's pytest_configure must register otto.suite._retry"
