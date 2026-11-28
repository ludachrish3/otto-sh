"""End-to-end CLI test for `otto monitor` collect → store → read-back.

Drives the real ``otto monitor`` binary as a subprocess (Popen, not run, because
monitor runs until interrupted), lets the collector produce a few ticks against a
live Vagrant Unix host, sends SIGINT, waits for a clean exit, then reads the
SQLite DB to assert that metrics rows were persisted.

Requirements:
    vagrant up test1 (or test2 or test3) — any one unix-lab Unix host.

The test leases one host from the UNIX_POOL via the same fd-flock mechanism as
the docker e2e and transfer e2e tests, so it distributes across the lab without
contending with docker tests that also lease hosts.

Host-failure-mid-collection deferral note
-----------------------------------------
The spec asked for a stretch case: monitor targeting TWO hosts, stop one mid-run,
assert the other keeps producing rows.  This is deferred because:
  * ``otto monitor`` selects UnixHosts (shell metrics) — docker container hosts
    are not monitorable via the shell path.
  * Stopping a Vagrant VM mid-run is explicitly forbidden by the bed policy
    (never power/reboot real VMs).
  * There is no safe way to make a UnixHost temporarily unreachable without
    powering it off or stopping the VM.
The deferral would require a mock-unreachable host path or a container host that
exposes a shell — neither is in scope here.
"""

import contextlib
import signal
import sqlite3
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import NamedTuple

import pytest

from otto.utils import WaitTimeoutError, wait_for
from scripts.process_group import UndrainedError, drain_after_kill
from tests._fixtures._host_pool import UNIX_POOL, lease_unix_host
from tests._fixtures.process_group import abort_group_in_turn, start_dumping_group
from tests.e2e._otto_subprocess import (
    CHECKOUT_ROOT,
    OTTO_BIN,
    PROJECT1,
    assert_output_dir,
    otto_subprocess_env,
)

pytestmark = [pytest.mark.integration, pytest.mark.xdist_group("monitor_e2e")]

# The monitor polls shell metrics from Unix hosts (test1/test2/test3 all work).
# We reuse the full UNIX_POOL since monitor doesn't need docker capability.
_MONITOR_POOL = UNIX_POOL


# ---------------------------------------------------------------------------
# Subprocess helper for otto monitor (Popen, not blocking run)
# ---------------------------------------------------------------------------


def _start_monitor(
    argv: list[str],
    *,
    lab: str = "unix",
    xdir: Path,
    output: Path,
    roots: Path = PROJECT1,
    extra_env: dict[str, str] | None = None,
) -> subprocess.Popen[bytes]:
    """Start ``otto --lab <lab> monitor <argv>`` as a non-blocking Popen.

    ``run_otto`` blocks, and monitor runs until interrupted, so this keeps its
    own Popen — but the environment is the shared one from
    :mod:`tests.e2e._otto_subprocess`, so monitor subprocess runs contribute to
    the combined coverage report. ``extra_env`` overlays additional variables
    (e.g. an init-module toggle like ``OTTO_E2E_UPTIME_HOST``) onto the
    subprocess environment.

    The monitor leads a process group of its own, so pytest's own SIGINT
    (Ctrl+C) does not reach it before the test stops it, and it can dump every
    thread's stack if it wedges (:func:`_stop_monitor`). Its stdout and stderr
    go to the file *output*, never to a pipe: nothing reads a pipe
    while the test polls the DB, and a monitor that wrote more than a pipe
    holds (64 KiB, a startup traceback with locals, say) would block on its
    next write and never exit (#1435).
    """
    cmd: list[str] = [str(OTTO_BIN), "--lab", lab, "monitor", *argv]
    with output.open("wb") as sink:
        return start_dumping_group(
            cmd,
            env=otto_subprocess_env(xdir=xdir, roots=roots, extra_env=extra_env),
            cwd=CHECKOUT_ROOT,
            sink=sink,
        )


STOP_TIMEOUT = 30.0
"""Seconds a monitor has to exit after SIGINT before :func:`_stop_monitor` calls it wedged."""


def _stop_monitor(proc: subprocess.Popen[bytes], *, output: Path, what: str) -> int:
    """SIGINT the monitor and return its exit status; fail the test if it does not exit.

    A monitor still running :data:`STOP_TIMEOUT` seconds after SIGINT is a real
    bug, never a skip. Every process in its group is aborted in turn, so each
    prints every thread's stack to *output* (faulthandler, armed by
    :func:`start_dumping_group`); what outlived that is killed and reaped
    (:func:`drain_after_kill`, bounded), so nothing of it outlives the test,
    or the failure names what did. *what* names the run in the failure.
    """
    if proc.poll() is None:
        proc.send_signal(signal.SIGINT)
    try:
        return proc.wait(timeout=STOP_TIMEOUT)
    except subprocess.TimeoutExpired:
        survivors = abort_group_in_turn(proc.pid)
        undrained = ""
        try:
            drain_after_kill(proc)
        except UndrainedError as e:
            undrained = f"; {e}"
        pytest.fail(
            f"otto monitor did not exit within {STOP_TIMEOUT:g} s after SIGINT"
            " — this is a real bug.\n"
            f"{what}; pids that outlived the abort: {survivors or 'none'}{undrained}\n"
            "output (ends with every thread's stack, from the abort):\n"
            f"{_tail(output.read_text(errors='replace'), 300)}"
        )


def _metric_count(
    db_path: Path, query: str = "SELECT COUNT(*) FROM metrics", params: Sequence[str] = ()
) -> int:
    """The count *query* returns (all ``metrics`` rows by default); 0 before the monitor wrote any.

    Never opens a database file the monitor has not created yet (connecting
    would create an empty one), and a schema not yet written counts no rows.
    """
    if not db_path.exists():
        return 0
    try:
        with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
            return conn.execute(query, params).fetchone()[0]
    except sqlite3.OperationalError:
        # Table doesn't exist yet — DB file created but schema not written.
        return 0


def _has_metric_rows(db_path: Path) -> bool:
    """Return True if the metrics table exists and has at least one row."""
    return _metric_count(db_path) > 0


def _tail(text: str, n: int = 20) -> str:
    """Return the last *n* lines of *text*, for compact failure diagnostics."""
    return "\n".join(text.splitlines()[-n:])


class _MonitorRunResult(NamedTuple):
    """Outcome of one :func:`_run_monitor_briefly` run."""

    returncode: int
    """Exit code (or negative signal number) reported by the subprocess."""

    output: str
    """Its stdout and stderr, in the order written, for diagnostics on assertion failure."""

    rows_found: bool
    """Whether the run's ``landed`` check held by the time polling stopped."""


def _run_monitor_briefly(
    host: str,
    db_path: Path,
    extra_env: dict[str, str] | None = None,
    interval: int = 1,
    landed: Callable[[Path], bool] = _has_metric_rows,
    awaited: str = "a metric row",
) -> _MonitorRunResult:
    """Start, tick, and cleanly stop ``otto monitor`` against *host*.

    Shared choreography for the monitor e2e tests: start the subprocess with
    ``--live --hosts <host> --interval <interval> --db <db_path>`` (``--live``
    is required since spec 2026-07-12 made ``otto monitor`` require exactly
    one of ``--live``/``<source>`` — bare ``otto monitor <flags>`` is now a
    usage error, exit 2), poll the DB until ``landed`` holds for it (by default,
    the first metric row), send SIGINT, and wait up to
    30 s for a clean exit — failing loudly (never skipping) if the live-bed
    process wedges. Returns the process's exit status and captured output so
    callers apply their own assertions.

    ``interval`` is the collection interval *and* the per-tick cumulative
    timeout budget shared across all of a host's parser commands (see
    ``otto.host.host._run_cmds_with_budget``). A tick's commands run
    sequentially under that budget, so the *last* parser in the batch is the
    first to be starved when the budget is exhausted. A caller asserting on a
    trailing parser's output (e.g. the registered ``UptimeParser``, which sorts
    dead-last after ``DEFAULT_PARSERS``) must pass a budget large enough for the
    whole batch to finish under CI load — hence the default of 1 s is only safe
    for callers that assert on the fast, early parsers. Raising the budget costs
    no wall-clock: SIGINT is sent as soon as ``landed`` holds, not after the
    interval elapses.

    ``landed`` must be the rows the caller asserts on. The collector commits
    each point on its own (``MetricsDB.write_point``), so the first row of a
    tick lands before its last: a caller that waited for any row but asserts
    on a trailing parser's row could stop the monitor between the two
    (#1122). ``awaited`` names those rows in the poll's timeout message.
    """
    # `--hosts` FULLY matches the host id. The bed's Unix hosts carry no
    # board, so the id IS the leased element ("test1") — but the wildcard
    # stays, because a full match is what the selector does and a bare
    # substring would select nothing while `otto monitor` refused loudly,
    # which reads as "the bed is down" when it is really the selector.
    proc = _start_monitor(
        [
            "--live",
            "--hosts",
            f"{host}.*",
            "--interval",
            str(interval),
            "--db",
            str(db_path),
        ],
        xdir=db_path.parent,
        # Named after the DB, so a test that runs the monitor twice keeps both outputs.
        output=(output := db_path.with_suffix(".output.txt")),
        extra_env=extra_env,
    )

    # The poll deadline has to SCALE WITH `interval`, because that is also the
    # per-tick command budget: at interval=5 a flat 6 s left the first tick's
    # whole batch (SSH connect + ~10 parser commands + DB write) 1.2x of its
    # own interval to finish in. That is thinner than any other margin in this
    # suite, and it duly false-failed a gate run under concurrent load
    # (`test_per_host_parser_scoping_via_init_module`, zero Uptime rows).
    #
    # This is a RUNAWAY GUARD, not a discriminator: nothing passes or fails
    # because of where it sits — the assertions read `rows_found`, and the
    # docstring's own promise is that raising it costs no wall-clock, since
    # SIGINT fires the moment rows land. So it should be generous. Healthy
    # observed cost at interval=5 is ~3 s; this leaves ~10x for contention.
    poll_budget = 4.0 * interval + 10.0
    rows_found = False

    def _rows_landed_or_process_died() -> bool:
        nonlocal rows_found
        if landed(db_path):
            rows_found = True
            return True
        # Also check whether the process has already exited unexpectedly.
        return proc.poll() is not None

    # Expiry is not a failure here — the assertions below (which read
    # `rows_found`) decide; either way the monitor still gets shut down.
    try:
        with contextlib.suppress(WaitTimeoutError):
            wait_for(
                _rows_landed_or_process_died,
                poll_budget,
                interval=0.5,
                on_timeout=(
                    f"{awaited} not in {db_path} within {poll_budget:g} s "
                    f"(collection interval {interval} s; monitor still running)"
                ),
            )
    except BaseException:
        # The monitor leads a session of its own, so nothing else stops it: a
        # poll that raised (or a Ctrl+C) must not leave it running on the bed.
        drain_after_kill(proc)
        raise

    # ── Stop the monitor ────────────────────────────────────────────────────
    returncode = _stop_monitor(proc, output=output, what=f"host={host!r}, db={db_path}")

    return _MonitorRunResult(
        returncode=returncode,
        output=output.read_text(errors="replace"),
        rows_found=rows_found,
    )


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def monitor_host() -> str:  # type: ignore[type-arg]
    """Lease one Unix host from the pool for the monitor test's duration.

    Yields the host's *element* name (e.g. ``"test1"``).  ``otto monitor``
    FULLY matches its ``--hosts`` regex against the host id (``test1``),
    so the element alone selects nothing — :func:`_run_monitor_briefly` appends
    the ``.*`` that turns it back into the prefix this fixture means.
    """
    with lease_unix_host(_MONITOR_POOL) as element:
        yield element


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_monitor_collects_and_persists(monitor_host: str, tmp_path: Path) -> None:
    """otto monitor writes metrics rows to the SQLite DB for a live Unix host.

    Steps:
    1. Start ``otto monitor --hosts <element>.* --interval 1 --db <tmp/monitor.db>``.
    2. Poll the DB every 0.5 s until rows appear OR 6 s elapse.
    3. Send SIGINT; wait up to 30 s for a clean exit.
    4. Assert the process exited without SIGKILL (returncode 0 or -SIGINT/-2).
    5. Assert the ``metrics`` table has ≥1 row where the host matches the leased element.
    """
    db_path = tmp_path / "monitor.db"
    element = monitor_host  # e.g. "test1" — "test1.*" fullmatches "test1"

    result = _run_monitor_briefly(element, db_path, extra_env=None)

    # ── Exit code ───────────────────────────────────────────────────────────
    # SIGINT handling by otto monitor / typer / asyncio produces one of:
    #   0    — clean asyncio cancellation path exits 0 in some Python builds
    #  -2    — process killed by SIGINT (Linux: Python subprocess reports -signal)
    #  130   — shell convention: 128 + SIGINT (2); typer's default when asyncio
    #           receives KeyboardInterrupt and sys.exit(130) is called
    # Any other code is an unexpected failure.
    _sigint_negative = -int(signal.SIGINT)  # -2
    _sigint_shell = 128 + int(signal.SIGINT)  # 130
    assert result.returncode in (0, _sigint_negative, _sigint_shell), (
        f"otto monitor exited with unexpected returncode {result.returncode}\n"
        f"(expected 0, {_sigint_negative}, or {_sigint_shell} for SIGINT)\n"
        f"output:\n{result.output}"
    )

    # ── Row count ───────────────────────────────────────────────────────────
    assert db_path.exists(), f"DB file was not created at {db_path}\noutput:\n{result.output}"

    conn = sqlite3.connect(str(db_path))
    try:
        all_rows = conn.execute("SELECT host, label, value FROM metrics").fetchall()
    finally:
        conn.close()

    assert all_rows, (
        f"metrics table has no rows after monitor ran for up to 6 s against host {element!r}.\n"
        f"rows_found_during_poll={result.rows_found}\n"
        f"output:\n{result.output}"
    )

    # Assert at least one row's host column contains the element name
    # (e.g. "test1" contains "test1").
    matching = [r for r in all_rows if element in r[0]]
    assert matching, (
        f"No metrics row has host containing {element!r}.\n"
        f"Rows found: {all_rows[:10]!r}\n"
        f"output:\n{result.output}"
    )

    # monitor collects host metrics → output dir created
    assert_output_dir(tmp_path, "monitor")


def _uptime_rows(db_path: Path, host: str) -> int:
    """Count persisted Uptime points for *host* (schema per the ``metrics`` table).

    Matches ``host`` by substring rather than equality, mirroring
    ``test_monitor_collects_and_persists``'s own ``element in r[0]`` check:
    the ``metrics.host`` column holds ``RemoteHost.name``. The bed's Unix
    hosts declare no board, so that name, the leased pool element and the
    ``.id`` that keys parser registration are all one string (``"test1"``).
    The substring match is kept rather than tightened to equality because
    ``name`` is a display label that composes in a board and a slot for any
    host that has them — a bed host that grows either must not silently stop
    matching.
    """
    return _metric_count(
        db_path,
        "SELECT COUNT(*) FROM metrics WHERE host LIKE ? AND label = 'Uptime'",
        [f"%{host}%"],
    )


def _uptime_landed(host: str) -> Callable[[Path], bool]:
    """A ``landed`` check for :func:`_run_monitor_briefly`: *host* has an Uptime row."""
    return lambda db_path: _uptime_rows(db_path, host) > 0


def test_per_host_parser_scoping_via_init_module(monitor_host: str, tmp_path: Path) -> None:
    """UptimeParser registered (via project1's init module) for the leased host id
    produces Uptime rows; registered for a non-existent id, the same host gets
    only defaults. Two runs = both halves of the scoping guarantee through the
    real subprocess path (settings.toml init -> registry -> collector -> DB).
    """
    # project1_monitor_uptime.py's register_host_parsers() call keys on the exact
    # host *id* (otto/monitor/factory.py: get_host_parsers(host.id)), not the
    # short pool element --hosts fullmatches (with a trailing wildcard). The
    # tech1 lab fixture (see tests/_fixtures/lab_data/tech1/lab.jsonnet) gives
    # every unix-pool host NO board, so RemoteHost._generate_id() composes
    # the bare element — "test1" for the leased element "test1" (verified
    # against UnixHost directly; also assumed elsewhere, e.g.
    # tests/e2e/config/test_completion_cache.py's host-id tuple).
    host_id = monitor_host

    # Run 1: registration targets the leased host -> Uptime present.
    # Same Popen->ticks->SIGINT choreography as the existing test, but with the
    # production-default 5 s interval rather than 1 s: UptimeParser is the last
    # command in the (DEFAULT_PARSERS + uptime) batch, and all of a host's
    # parser commands share the interval as a single cumulative timeout budget.
    # Under make-release load (~0.13 s/command over ~10 commands) a 1 s budget
    # is exhausted before the trailing `cat /proc/uptime` runs, starving it on
    # every tick so no Uptime rows are ever written. A 5 s budget clears the
    # whole batch with margin. (No wall-clock cost: SIGINT fires as soon as the
    # host's Uptime row lands — see _run_monitor_briefly's `landed`.)
    db_registered = tmp_path / "registered.db"
    result_registered = _run_monitor_briefly(
        monitor_host,
        db_registered,
        extra_env={"OTTO_E2E_UPTIME_HOST": host_id},
        interval=5,
        landed=_uptime_landed(monitor_host),
        awaited=f"an Uptime row for {monitor_host}",
    )
    assert _uptime_rows(db_registered, monitor_host) > 0, (
        f"host {monitor_host} registered UptimeParser but produced no Uptime rows\n"
        f"rows_found_during_poll={result_registered.rows_found}\n"
        f"output(tail):\n{_tail(result_registered.output)}"
    )

    # Run 2: registration targets a host id that matches nothing -> no Uptime,
    # defaults intact.
    db_unregistered = tmp_path / "unregistered.db"
    result_unregistered = _run_monitor_briefly(monitor_host, db_unregistered, extra_env=None)
    assert _uptime_rows(db_unregistered, monitor_host) == 0, (
        "unregistered host must NOT get the custom parser\n"
        f"rows_found_during_poll={result_unregistered.rows_found}\n"
        f"output(tail):\n{_tail(result_unregistered.output)}"
    )
    assert _has_metric_rows(db_unregistered), (
        "default parsers must still produce rows\n"
        f"rows_found_during_poll={result_unregistered.rows_found}\n"
        f"output(tail):\n{_tail(result_unregistered.output)}"
    )
