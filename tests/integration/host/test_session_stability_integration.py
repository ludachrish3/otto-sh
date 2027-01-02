"""Tier 2 stability tests — real telnet/SSH against the Vagrant lab.

Mirrors the race scenarios in ``test_session_concurrency.py`` but exercises
real transports (asyncssh / telnetlib3 / aioftp / scp / nc), catching what
the FakeSession path can't: asyncssh connection-pool dynamics, real
cancellation paths, FD/process leaks, transfer-protocol stability under
fan-out.

All tests are under ``tests/integration/`` (auto-stamped ``integration``)
and additionally gated by ``stability`` so the ``-m "not stability"``
filter excludes them from ``make ci``. Run via ``make stability-unix`` (requires ``vagrant up``).
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any, cast

import pytest

from otto.host.transfer.nc import NcFileTransfer
from otto.host.unix_host import UnixHost
from otto.result import CommandResult, Result, Status
from tests._fixtures.bed_hygiene import (
    _NC_LISTENER_PROBE,
    local_nc_listeners,
    netcat_listeners,
)
from tests.integration.host._transfer_retry import transfer_with_retry

# Real I/O is meaningfully slower than mocked; bump the per-test ceiling.
# These tests double as a regression guard for the concurrent lazy-init race
# in ``ConnectionManager`` (fan-out callers used to each open their own SSH
# transport and orphan the losers, surfacing as
# ``PytestUnraisableExceptionWarning`` on a later test). The race is now
# serialized via per-protocol locks (see ``tests/unit/host/test_connection_race.py``
# for the unit-level invariant), so we let the unraisable plugin fail the
# suite loudly if it ever comes back — no warning filter here.
pytestmark = [
    pytest.mark.timeout(60),
    # `stability` keeps these soak tests out of `make coverage` (`-m "not
    # stability"`); they run via `make stability-unix` (tier 2).
    pytest.mark.stability,
]


_SSH_AND_TELNET = pytest.mark.parametrize("host1", ["ssh", "telnet"], indirect=True)
_SSH_ONLY = pytest.mark.parametrize("host1", ["ssh"], indirect=True)
_TELNET_ONLY = pytest.mark.parametrize("host1", ["telnet"], indirect=True)
_TELNET_AND_CONSOLE = pytest.mark.parametrize(
    "host1",
    # The console serves one client: the group every test of test2's console carries.
    ["telnet", pytest.param("console", marks=pytest.mark.xdist_group("console_e2e"))],
    indirect=True,
)

# nc-telnet transfers allocate remote listener ports (9000+) on the leased
# host. `_find_free_port` serializes allocation *within* a UnixHost, but two
# concurrent nc-telnet cases racing the same host's `ss` scan in the TOCTOU
# window before `nc -l` binds both pick the same port and cross-wire (wrong
# file contents, or an orphaned listener that hangs `await listen_task`). Pin
# every nc-telnet instance to one xdist group so `--dist loadgroup` runs them
# serially on a single worker — no cross-process port-space contention,
# whichever pool host each leases. (transfer_host now leases from the Unix
# pool; this group no longer implies a single fixed VM.)
_NC_SERIAL_GROUP = pytest.mark.xdist_group("nc-serial")

_TRANSFERS = pytest.mark.parametrize(
    "transfer_host",
    [
        "scp",
        "sftp",
        "ftp",
        pytest.param(("nc", "telnet"), id="nc-telnet", marks=_NC_SERIAL_GROUP),
    ],
    indirect=True,
)

_NC_TELNET = pytest.mark.parametrize(
    "transfer_host",
    [pytest.param(("nc", "telnet"), id="nc-telnet", marks=_NC_SERIAL_GROUP)],
    indirect=True,
)


# ── 1. Exec pool fan-out ──────────────────────────────────────────────────────


@_SSH_AND_TELNET
@pytest.mark.asyncio
async def test_real_exec_pool_high_fanout(host1: UnixHost) -> None:
    """8 concurrent execs over real transport must complete with intact output.

    Mangled output (call ``i``'s marker showing up in call ``j``'s result)
    is the smoking gun for double-checkout of a pooled telnet session or
    cross-channel contamination on SSH.

    N=8 sits below sshd's default ``MaxSessions=10`` per-connection channel
    cap so this test focuses on otto's pool / cache correctness rather than
    on the daemon's connection-limit backpressure (a different, infrastructure-
    level concern that surfaces at N>=10 on a default sshd).
    """
    N = 8  # noqa: N806 — single-letter math dimension
    results = await asyncio.gather(
        *(host1.exec(f"echo concurrent_{i}") for i in range(N)),
        return_exceptions=True,
    )

    exceptions = [r for r in results if isinstance(r, BaseException)]
    assert not exceptions, f"{len(exceptions)} execs raised; first: {exceptions[0]!r}"

    statuses = cast("list[CommandResult]", results)
    failed = [(i, r) for i, r in enumerate(statuses) if not r.status.is_ok]
    assert not failed, f"{len(failed)} non-ok statuses; first: {failed[0]}"

    for i, r in enumerate(statuses):
        assert f"concurrent_{i}" in r.output, f"exec {i} got mangled output: {r.output!r}"


# ── 2. Named session resurrection ─────────────────────────────────────────────


@_SSH_ONLY
@pytest.mark.asyncio
async def test_real_named_session_resurrect(host1: UnixHost) -> None:
    """``open_session(name)`` must return a fresh live session after transport death."""
    s1 = await host1.open_session("resurrect_test")
    initial_id = id(s1._session)

    result = (await s1.run("echo first")).only
    assert result.status.is_ok
    assert s1.alive

    # Simulate transport death by closing the underlying ShellSession (this
    # closes the real TCP/process, mirroring server-side close + flips alive).
    await s1._session.close()

    s2 = await host1.open_session("resurrect_test")
    try:
        assert id(s2._session) != initial_id, "open_session returned the dead session"
        result = (await s2.run("echo recovered")).only
        assert result.status.is_ok
        assert "recovered" in result.output
    finally:
        await s2.close()


# ── 3. Default-session recreation under load ──────────────────────────────────


@_SSH_AND_TELNET
@pytest.mark.asyncio
async def test_real_default_session_recreate_under_load(host1: UnixHost) -> None:
    """Default-session recreation under concurrent ``_ensure_session`` is robust.

    Probes the recreate path directly (rather than via concurrent ``run()``,
    which is sequential-only by design and would corrupt shell output even
    when the recreation logic is correct). The Tier 1 test
    ``test_ensure_default_session_recreation_race`` covers the
    "exactly one recreate" invariant via factory-call counting; this test
    proves the lock-protected path holds up under real I/O without
    hangs / exceptions / broken-session aftermath.
    """
    await host1.run("echo init")
    mgr = host1._session_mgr
    sess = mgr._session
    assert sess is not None
    assert sess.alive
    initial_id = id(sess)
    await sess.close()

    M = 20  # noqa: N806 — single-letter math dimension
    results = await asyncio.gather(
        *(mgr._ensure_session() for _ in range(M)),
        return_exceptions=True,
    )

    exceptions = [r for r in results if isinstance(r, BaseException)]
    assert not exceptions, (
        f"{len(exceptions)} _ensure_session calls raised; first: {exceptions[0]!r}"
    )

    new_sess = mgr._session
    assert new_sess is not None
    assert new_sess.alive, "session was not alive after recreation storm"
    assert id(new_sess) != initial_id, "session was not actually recreated"

    # Sequential commands prove the recreated session is fully usable.
    for i in range(3):
        result = (await host1.run(f"echo serial_{i}")).only
        assert result.status.is_ok, f"serial command {i} failed: {result}"
        assert f"serial_{i}" in result.output, (
            f"serial command {i} got mangled output: {result.output!r}"
        )


# ── 3b. Many commands, one after another, in one session ──────────────────────

_IN_A_ROW = {"telnet": 430, "console": 255}
"""The commands one session is sent in a row, by term: as many as the longest conformance item
sent through one while it also placed its files there, the identity of transfers over ``sftp``
(428 over telnet, 253 on the console, counted on a scripted device). About 50 ms each over
telnet and 70 on the console, so some 20 s either way."""

_PLAIN_EVERY = 16
"""One command in so many is plain and the others are elevated, as in those items."""


@_TELNET_AND_CONSOLE
@pytest.mark.timeout(180)  # a healthy run takes some 20 s; a busy bed may take several times that
@pytest.mark.asyncio
async def test_real_session_answers_many_commands_each_with_its_own(host1: UnixHost) -> None:
    """A session where the command and its answer share one line of text stays in step.

    Every command prints a word of its own, so an answer that is the one before
    it, cut, or carrying anything of the prompt or the echo is a mismatch; a
    constant answer would hide the first. Beside it stands a value that only
    this session's shell holds, set once at the start: a command another
    session answered has none. The login's shell expands it, so an elevated
    command carries it too. All but every sixteenth are elevated, the longer line
    a privileged command types. ``ssh`` is not asked: there an ``exec`` is
    asked for its exact output many times over
    (``tests/e2e/console/test_exact_output_e2e.py``).
    """
    held = uuid.uuid4().hex
    assert (await host1.run(f"OTTO_SOAK={held}")).only.status is Status.Success
    session = host1._session_mgr._session
    assert session is not None
    assert session.alive
    wrong: list[str] = []
    in_a_row = _IN_A_ROW[host1.term]
    for i in range(in_a_row):
        word = f"{uuid.uuid4().hex}-{i}"
        result = (await host1.run(f'echo "$OTTO_SOAK {word}"', sudo=i % _PLAIN_EVERY != 0)).only
        owed = (Status.Success, 0, f"{held} {word}")
        if (result.status, result.retcode, result.output) != owed:
            wrong.append(f"command {i}: owed {owed!r}, got {result!r}")
    assert not wrong, f"{len(wrong)} of {in_a_row} wrong; first: {wrong[0]}"
    assert host1._session_mgr._session is session, "the session was replaced on the way"


# ── 4. Long telnet exec vs concurrent short execs ─────────────────────────────


@_TELNET_ONLY
@pytest.mark.asyncio
async def test_real_long_telnet_exec_vs_concurrent(host1: UnixHost) -> None:
    """Real-transport version of the test_exec_telnet_concurrent regression.

    The mocked counterpart in ``test_unix_host.py`` proves the manager's
    pool dispatch is sane; this version proves the *actual* telnetlib3
    reader/writer state holds up under the same workload.
    """
    long_task = asyncio.create_task(host1.exec("sleep 5", timeout=float("inf")))
    try:
        # Give the long exec a moment to acquire its session.
        await asyncio.sleep(0.5)

        # 10 short execs must complete while the long one is still pinned.
        results = await asyncio.wait_for(
            asyncio.gather(
                *(host1.exec(f"echo short_{i}", timeout=10.0) for i in range(10)),
                return_exceptions=True,
            ),
            timeout=15.0,
        )
        exceptions = [r for r in results if isinstance(r, BaseException)]
        assert not exceptions, f"{len(exceptions)} short execs raised; first: {exceptions[0]!r}"
        statuses = cast("list[CommandResult]", results)
        for i, r in enumerate(statuses):
            assert r.status.is_ok, f"short exec {i} failed: {r}"
            assert f"short_{i}" in r.output
    finally:
        # Wait for the long exec to finish so the pool isn't left mid-flight.
        await asyncio.wait_for(long_task, timeout=15.0)


# ── 5. Concurrent file transfers ──────────────────────────────────────────────


@_TRANSFERS
@pytest.mark.asyncio
async def test_real_concurrent_transfers(
    transfer_host: UnixHost,
    tmp_path: Path,
) -> None:
    """5 concurrent ``put`` calls over each transfer protocol must all complete.

    For nc transfers, also verifies no leftover ``nc -l`` listeners on the
    remote — the listener-leak class of bug.
    """
    # `--count=N` expands each param into N distinct items (`[sftp-1-N]` …)
    # which `-n auto --dist loadgroup` schedules on *different* workers
    # concurrently. The scp/sftp/ftp params aren't pinned to a single xdist
    # group (unlike nc-telnet), so those copies genuinely overlap — and a fixed
    # remote name would make one copy's cleanup `rm` race another's verify
    # `cat` (a real "No such file or directory" flake, not a transfer bug). Tag
    # the remote names per-invocation so concurrent copies stay isolated on the
    # remote box; the 5 intra-test concurrent puts still share one token.
    token = uuid.uuid4().hex[:8]
    files = []
    for i in range(5):
        src = tmp_path / f"concurrent_{i}_{transfer_host.transfer}_{transfer_host.term}_{token}.txt"
        src.write_text(f"content_{i}")
        files.append(src)

    statuses = await asyncio.gather(
        *(transfer_with_retry(lambda f=f: transfer_host.put([f], Path("/tmp"))) for f in files),
        return_exceptions=True,
    )

    exceptions = [s for s in statuses if isinstance(s, BaseException)]
    assert not exceptions, f"{len(exceptions)} transfers raised; first: {exceptions[0]!r}"

    for i, item in enumerate(statuses):
        result = cast("Result", item)
        assert result.is_ok, f"transfer {i} failed: {result.msg}"

    # Verify all files arrived intact.
    for i, src in enumerate(files):
        remote_path = f"/tmp/{src.name}"
        result = (await transfer_host.run(f"cat {remote_path}")).only
        assert f"content_{i}" in result.output, f"file {i} corrupt: {result.output!r}"
        await transfer_host.run(f"rm -f {remote_path}")

    # nc-only leak check: any leftover listener processes are a bug. The probe
    # is the bed_hygiene authority — the old hand-rolled `grep -v "$$"` mirror
    # also dropped any REAL listener whose line contained the wrapper's pid as
    # a substring (Wave 14; see _NC_LISTENER_PROBE's comment).
    if transfer_host.transfer == "nc":
        result = (await transfer_host.run(_NC_LISTENER_PROBE)).only
        assert result.output == "", f"leftover nc listeners after concurrent put: {result.output!r}"


# ── 6. Cancellation recovery ──────────────────────────────────────────────────


@_SSH_AND_TELNET
@pytest.mark.asyncio
async def test_real_cancel_mid_run_recovers(host1: UnixHost) -> None:
    """Session must recover from external ``wait_for`` cancellation.

    ``host.run(timeout=…)`` has a built-in recovery path; this exercises the
    *external* cancellation path (``asyncio.wait_for`` cancels the
    coroutine task), which routes through different code than the in-band
    timeout.
    """
    try:
        await asyncio.wait_for(host1.run("sleep 30"), timeout=0.5)
    except asyncio.TimeoutError:
        pass  # expected
    except Exception as e:  # noqa: BLE001 — test: any non-timeout exception is unexpected and should fail
        pytest.fail(f"unexpected exception during wait_for: {e!r}")

    # 5 successive commands must all succeed — proves the prompt-reading
    # state recovered cleanly. If any command hangs or returns garbage,
    # the cancellation left the session in a bad state.
    for i in range(5):
        result = (await host1.run(f"echo recovered_{i}", timeout=10.0)).only
        assert result.status.is_ok, f"recovery iter {i} failed: {result}"
        assert f"recovered_{i}" in result.output, (
            f"recovery iter {i} got mangled output: {result.output!r}"
        )


# ── 7. nc — concurrent gets ───────────────────────────────────────────────────


@_NC_TELNET
@pytest.mark.asyncio
async def test_real_nc_concurrent_gets(
    transfer_host: UnixHost,
    tmp_path: Path,
) -> None:
    """5 concurrent nc gets must all complete with intact content.

    Mirrors ``test_real_concurrent_transfers`` for the GET path —
    ``_get_files_nc`` is a separate ~80-line code path (local listener
    rather than remote) and its concurrent behavior wasn't otherwise
    exercised.
    """
    remote_paths = []
    for i in range(5):
        remote = f"/tmp/get_test_{i}_{transfer_host.term}.txt"
        await transfer_host.run(f"echo content_{i} > {remote}")
        remote_paths.append(Path(remote))

    # Snapshot BEFORE the gets, so the check below measures the listeners this
    # test created rather than whatever the box was already carrying — the
    # sibling cancellation test above takes the same before/after reading on
    # the remote side.
    listeners_before = local_nc_listeners()

    try:
        statuses = await asyncio.gather(
            *(
                transfer_with_retry(lambda p=p: transfer_host.get([p], tmp_path))
                for p in remote_paths
            ),
            return_exceptions=True,
        )

        exceptions = [s for s in statuses if isinstance(s, BaseException)]
        assert not exceptions, f"{len(exceptions)} gets raised; first: {exceptions[0]!r}"

        for i, item in enumerate(statuses):
            result = cast("Result", item)
            assert result.is_ok, f"get {i} failed: {result.msg}"

        for i, p in enumerate(remote_paths):
            local = tmp_path / p.name
            assert local.exists(), f"local file {local} missing after get"
            content = local.read_text().strip()
            assert content == f"content_{i}", f"get {i} content mismatch: got {content!r}"

        # Local-listener leak check: with ``_get_files_nc`` we listen locally
        # and have the remote ``nc`` connect to us, so a leftover listener
        # *on the local box* means the orchestrator's own listener wasn't
        # reaped.
        #
        # NEW listeners only. This used to assert that the box had none at
        # all, which made it a test of the machine's history rather than of
        # this transfer: a single orphan from any source pinned it red for
        # every later run, and one from 2026-08-26 duly did — nine days of a
        # deterministic failure that no amount of correct reaping could clear.
        # It also matched by command-line substring, so any process merely
        # MENTIONING "nc -l" counted, this module included.
        leaked = [line for line in local_nc_listeners() if line not in listeners_before]
        assert not leaked, f"concurrent get orphaned local nc listener(s): {leaked}"
    finally:
        for p in remote_paths:
            await transfer_host.run(f"rm -f {p}")


# ── 8. nc — high fan-out put ──────────────────────────────────────────────────


@_NC_TELNET
@pytest.mark.asyncio
async def test_real_nc_high_fanout_put(
    transfer_host: UnixHost,
    tmp_path: Path,
) -> None:
    """20 concurrent nc puts stress port allocation + listener cleanup.

    N=20 pushes ``_find_free_port`` contention and per-transfer listener
    spin-up/teardown harder than the N=5 baseline of the cross-protocol
    ``test_real_concurrent_transfers``.

    This docstring used to justify the higher N by claiming nc "uses ephemeral
    remote ports rather than SSH channels so it can scale further". That is
    false, and it cost a day of chasing a 3.14 flake: an nc transfer needs
    ephemeral ports AND SSH channels — one exec channel held for the life of
    its remote ``nc -l``, plus another for the readiness poll. nc is if
    anything the HUNGRIEST backend for the ``MaxSessions`` budget the comment
    said it sidestepped. What actually keeps this test off the ceiling is the
    fan-out bound in ``NcFileTransfer``, whose permits are per host connection
    precisely so the 20 separate one-file puts below cannot each claim a full
    budget (``tests/unit/host/test_transfer_nc_fanout.py``).
    """
    N = 20  # noqa: N806 — single-letter math dimension
    files = []
    for i in range(N):
        src = tmp_path / f"fanout_{i}_{transfer_host.term}.txt"
        src.write_text(f"fanout_content_{i}")
        files.append(src)

    statuses = await asyncio.gather(
        *(transfer_with_retry(lambda f=f: transfer_host.put([f], Path("/tmp"))) for f in files),
        return_exceptions=True,
    )

    exceptions = [s for s in statuses if isinstance(s, BaseException)]
    assert not exceptions, f"{len(exceptions)} puts raised; first: {exceptions[0]!r}"

    for i, item in enumerate(statuses):
        result = cast("Result", item)
        assert result.is_ok, f"put {i} failed: {result.msg}"

    # Verify all files arrived intact.
    for i, src in enumerate(files):
        remote_path = f"/tmp/{src.name}"
        result = (await transfer_host.run(f"cat {remote_path}")).only
        assert f"fanout_content_{i}" in result.output, f"file {i} corrupt: {result.output!r}"
        await transfer_host.run(f"rm -f {remote_path}")

    result = (await transfer_host.run(_NC_LISTENER_PROBE)).only
    assert result.output == "", (
        f"leftover nc listeners after N={N} concurrent puts: {result.output!r}"
    )


# ── 9. nc — cancellation cleans up listener ───────────────────────────────────


@_NC_TELNET
@pytest.mark.parametrize("step", ["_await_remote_listener", "_drain_stall_bounded"])
@pytest.mark.asyncio
async def test_real_nc_cancel_cleans_up_listener(
    transfer_host: UnixHost,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    """A put cancelled while its ``nc -l`` is up has ended it by the time it returns.

    Cancelled once the put has passed *step*: the listener is up and nothing
    has connected yet, or the file is being sent. The put is held there, so the
    cancel lands in that state on a host of any speed. Nothing is waited for
    afterwards: the put returns only once the listener's command has ended.
    """
    src = tmp_path / "cancel_target.bin"
    src.write_bytes(bytes(1024 * 1024))
    reached = asyncio.Event()
    real = getattr(NcFileTransfer, step)

    async def held(self: NcFileTransfer, *args: Any) -> Any:
        await real(self, *args)
        reached.set()
        await asyncio.Event().wait()

    # Snapshot the listeners before: one a prior test left is not this test's.
    before = await netcat_listeners(transfer_host, "before the put")

    with monkeypatch.context() as patched:
        patched.setattr(NcFileTransfer, step, held)
        putting = asyncio.create_task(transfer_host.put([src], Path("/tmp")))
        waiting = asyncio.create_task(reached.wait())
        try:
            await asyncio.wait({putting, waiting}, return_when=asyncio.FIRST_COMPLETED)
            assert reached.is_set(), f"the put ended before {step}: {putting}"
            up = await netcat_listeners(transfer_host, "while the put is held")
        finally:
            waiting.cancel()
            putting.cancel()
            await asyncio.wait({putting, waiting})
    assert putting.cancelled()
    assert [line for line in up if line not in before], "no listener was up when the put was held"

    after = await netcat_listeners(transfer_host, "after the cancelled put")
    new_listeners = [line for line in after if line not in before]
    assert not new_listeners, f"cancellation orphaned remote nc listener(s): {new_listeners}"

    # Cleanup any partial file from the cancelled put.
    await transfer_host.run("rm -f /tmp/cancel_target.bin")
