"""
Integration tests for multi-hop SSH connectivity.

These tests require all three Vagrant VMs to be running::

    vagrant up test1 test2 test3

Topology
--------
- otto (dev VM, 10.10.200.100)
- test1 / test1 (10.10.200.11) — SSH hop
- test2 / test2 (10.10.200.12) — intermediate hop or target
- test3 / test3 (10.10.200.13) — final target for 2-hop chains

Run hop tests::

    pytest -m hops

Skip hop tests::

    pytest -m "not hops"
"""

import gc
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio

from otto.context import OttoContext, set_context
from otto.host import UnixHost
from otto.host.errors import UnsupportedOnUserlandError
from otto.host.login_proxy import Cred
from otto.labs.loader import Lab
from otto.logger.mode import LogMode
from otto.utils import Status
from tests._fixtures._host_pool import lease_unix_host
from tests._fixtures.fd_watermark import open_fd_count
from tests._fixtures.labdata import element_for
from tests._fixtures.run_state import preserved_run_state
from tests.conftest import host_data
from tests.integration.host._transfer_retry import transfer_with_retry

pytestmark = [pytest.mark.timeout(30)]

# Shared with test_session_stability_integration.py and
# test_proxy_user_stability_integration.py — the SAME group string on purpose,
# so `--dist loadgroup` runs every nc case in the suite on one worker.
#
# `_find_free_port` serialises port allocation within a UnixHost, but nothing
# coordinates across xdist workers: two nc transfers racing the same host's
# port scan in the TOCTOU window before `nc -l` binds can both pick 9000 and
# cross-wire. The group only co-locates the tests that CARRY it, so it is one
# of TWO layers: this module's nc tests hard-code `test2`, and every OTHER
# suite that can put a transfer on test2 reaches it through the flock host
# pool (`tests/_fixtures/_host_pool.py`) — so the nc tests below additionally
# hold the pool lease on test2 (`_test2_nc_lease`), which is what serializes
# them against those suites. The two descriptor tests make a collision far
# likelier than the rest by doing eight rapid transfers where the others do
# one.
#
# Observed 2026-08-10 on the nox 3.14 leg, under xdist with the full suite
# live: "nc transfer to /tmp/fwd_accum.txt: expected 33 bytes, got 20" — the
# "wrong file contents" outcome the group's original comment predicts. Not
# reproducible serially (11 clean runs across two interpreters). Observed
# again 2026-09-03 on the nox 3.10 leg with the missing layer identified:
# this module's accumulation test crossed with `tests/e2e/host/
# test_host_transfer_e2e.py`'s roundtrip, which had LEASED test2 from the
# pool — the byte counts swapped exactly (146↔33), each transfer landing in
# the other's listener. The group could never have prevented that: the e2e
# test is outside it by design (it leases; these tests didn't).
_NC_SERIAL_GROUP = pytest.mark.xdist_group("nc-serial")


@pytest.fixture
def _test2_nc_lease() -> "Iterator[None]":
    """Hold the host pool's test2 lease for the duration of an nc test.

    The cross-process half of the serialization story above: an nc transfer's
    port scan must never race another transfer on the same host, and the rest
    of the suite coordinates its test2 use through `lease_unix_host`. A
    single-candidate lease is that pool's per-host mutex — it polls until
    test2 is free, so a concurrently leased e2e test delays this one instead
    of cross-wiring with it. Scoped to the nc tests only: scp/sftp/ftp hop
    tests have no port scan to race.
    """
    with lease_unix_host(("test2",)):
        yield


# ---------------------------------------------------------------------------
# Lab setup — the config module must be populated so that hop resolution
# (config.get_host) can find the hop hosts by ID.
# ---------------------------------------------------------------------------


def _build_host(ne: str, **overrides) -> UnixHost:
    data = host_data(ne)
    return UnixHost(
        ip=data["ip"],
        element=element_for(ne),
        creds=[Cred(**c) for c in data["creds"]],
        board=data.get("board"),
        is_virtual=data.get("is_virtual", False),
        term=overrides.get("term", data.get("term", "ssh")),
        transfer=overrides.get("transfer", data.get("transfer", "scp")),
        log=LogMode.QUIET,
    )


@pytest.fixture(autouse=True, scope="module")
def _load_lab():
    """Populate the active OttoContext with all lab hosts so hop resolution works.

    Restores the run state the install set (the context, its policy and its
    resolver) so the module's lab doesn't leak past the module (the
    function-scoped _reset_otto_context preserves it *within* each test rather
    than forcing None). That restore is belt and braces: the root conftest's
    ``_reset_otto_context_per_module`` also restores all three at module end.
    """
    lab = Lab(name="hops_test")
    for ne in ("test1", "test2", "test3"):
        lab.add_host(_build_host(ne))
    with preserved_run_state():
        set_context(OttoContext(lab=lab))
        yield


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def single_hop_ssh():
    """Target reached through one SSH hop: otto -> test1 -> test2 (SSH)."""
    data = host_data("test2")
    h = UnixHost(
        ip=data["ip"],
        element=element_for("test2"),
        creds=[Cred(**c) for c in data["creds"]],
        board=data.get("board"),
        is_virtual=True,
        term="ssh",
        transfer="scp",
        hop="test1",
        log=LogMode.QUIET,
    )
    yield h
    await h.close()


@pytest_asyncio.fixture
async def single_hop_telnet():
    """Target reached via SSH hop, using telnet to the target: otto -> test1 -> test2 (telnet)."""
    data = host_data("test2")
    h = UnixHost(
        ip=data["ip"],
        element=element_for("test2"),
        creds=[Cred(**c) for c in data["creds"]],
        board=data.get("board"),
        is_virtual=True,
        term="telnet",
        transfer="ftp",
        hop="test1",
        log=LogMode.QUIET,
    )
    yield h
    await h.close()


@pytest_asyncio.fixture
async def two_hop_ssh():
    """Target reached through two SSH hops: otto -> test1 -> test2 -> test3.

    The intermediate hop (test2) must itself have a hop configured so that
    the recursive tunnel factory chains them.
    """
    # Reconfigure test2 in the lab with a hop through test1
    lab = Lab(name="hops_test_2hop")
    lab.add_host(_build_host("test1"))
    test2_data = host_data("test2")
    test2_with_hop = UnixHost(
        ip=test2_data["ip"],
        element=element_for("test2"),
        creds=[Cred(**c) for c in test2_data["creds"]],
        board=test2_data.get("board"),
        is_virtual=True,
        term="ssh",
        transfer="scp",
        hop="test1",
        log=LogMode.QUIET,
    )
    lab.add_host(test2_with_hop)
    lab.add_host(_build_host("test3"))
    set_context(OttoContext(lab=lab))

    test3_data = host_data("test3")
    h = UnixHost(
        ip=test3_data["ip"],
        element=element_for("test3"),
        creds=[Cred(**c) for c in test3_data["creds"]],
        board=test3_data.get("board"),
        is_virtual=True,
        term="ssh",
        transfer="scp",
        hop="test2",
        log=LogMode.QUIET,
    )
    yield h
    await h.close()

    # Restore the single-hop lab for subsequent tests
    lab = Lab(name="hops_test")
    for ne in ("test1", "test2", "test3"):
        lab.add_host(_build_host(ne))
    set_context(OttoContext(lab=lab))


# ---------------------------------------------------------------------------
# Single-hop SSH tests
# ---------------------------------------------------------------------------


class TestSingleHopSsh:
    @pytest.mark.asyncio
    @pytest.mark.hops
    async def test_echo_through_hop(self, single_hop_ssh: UnixHost):
        result = (await single_hop_ssh.run("echo hello_through_hop")).only
        assert result.status == Status.Success
        assert "hello_through_hop" in result.output

    @pytest.mark.asyncio
    @pytest.mark.hops
    async def test_hostname_through_hop(self, single_hop_ssh: UnixHost):
        result = (await single_hop_ssh.run("hostname")).only
        assert result.status == Status.Success
        # Should be test2's hostname, not test1 (the hop)
        assert "test2" in result.output

    @pytest.mark.asyncio
    @pytest.mark.hops
    async def test_multiple_commands_through_hop(self, single_hop_ssh: UnixHost):
        result = await single_hop_ssh.run(["echo first", "echo second"])
        assert result.status == Status.Success
        assert "first" in result[0].output
        assert "second" in result[1].output

    @pytest.mark.asyncio
    @pytest.mark.hops
    async def test_state_persists_through_hop(self, single_hop_ssh: UnixHost):
        await single_hop_ssh.run("export HOP_VAR=works")
        result = (await single_hop_ssh.run("echo $HOP_VAR")).only
        assert result.status == Status.Success
        assert "works" in result.output


# ---------------------------------------------------------------------------
# Single-hop telnet target tests
# ---------------------------------------------------------------------------


class TestSingleHopTelnet:
    @pytest.mark.asyncio
    @pytest.mark.hops
    async def test_telnet_through_ssh_hop(self, single_hop_telnet: UnixHost):
        """Reach a telnet target through an SSH hop (port forwarding)."""
        result = (await single_hop_telnet.run("echo telnet_via_hop")).only
        assert result.status == Status.Success
        assert "telnet_via_hop" in result.output

    @pytest.mark.asyncio
    @pytest.mark.hops
    async def test_telnet_hostname_through_hop(self, single_hop_telnet: UnixHost):
        result = (await single_hop_telnet.run("hostname")).only
        assert result.status == Status.Success
        assert "test2" in result.output


# ---------------------------------------------------------------------------
# File transfer through single hop
#
# NOTE: Transfers traverse an SSH hop via asyncssh. When the intermediate hop
# or the target SSH daemon stalls mid-protocol, an ``await`` on the transfer
# can hang indefinitely — kernel TCP keepalive on the SSH socket won't fire
# for hours. get/put are wrapped in ``transfer_with_retry`` so each
# attempt is bounded by ``asyncio.wait_for`` and retried once before failing.
# ---------------------------------------------------------------------------


class TestFileTransferThroughHop:
    @pytest.mark.asyncio
    @pytest.mark.hops
    async def test_scp_get_through_hop(self, single_hop_ssh: UnixHost, tmp_path: Path):
        """Download a file from the target through an SSH hop via SCP."""
        result = (await single_hop_ssh.run("hostname")).only
        expected = result.output

        res = await transfer_with_retry(
            lambda: single_hop_ssh.get([Path("/etc/hostname")], tmp_path)
        )
        assert res.status == Status.Success, f"SCP get failed: {res.msg}"
        assert (tmp_path / "hostname").read_text().strip() == expected

    @pytest.mark.asyncio
    @pytest.mark.hops
    async def test_scp_put_through_hop(self, single_hop_ssh: UnixHost, tmp_path: Path):
        """Upload a file to the target through an SSH hop via SCP."""
        content = "hop_transfer_test"
        src = tmp_path / "hop_upload.txt"
        src.write_text(content)
        remote_path = "/tmp/hop_upload.txt"

        res = await transfer_with_retry(lambda: single_hop_ssh.put([src], Path("/tmp")))
        assert res.status == Status.Success, f"SCP put failed: {res.msg}"

        result = (await single_hop_ssh.run(f"cat {remote_path}")).only
        assert content in result.output
        await single_hop_ssh.run(f"rm -f {remote_path}")

    @pytest.mark.asyncio
    @pytest.mark.hops
    async def test_sftp_get_through_hop(self, tmp_path: Path):
        """Download a file through an SSH hop via SFTP."""
        data = host_data("test2")
        h = UnixHost(
            ip=data["ip"],
            element=element_for("test2"),
            creds=[Cred(**c) for c in data["creds"]],
            board=data.get("board"),
            is_virtual=True,
            term="ssh",
            transfer="sftp",
            hop="test1",
            log=LogMode.QUIET,
        )
        try:
            result = (await h.run("hostname")).only
            expected = result.output

            res = await transfer_with_retry(lambda: h.get([Path("/etc/hostname")], tmp_path))
            assert res.status == Status.Success, f"SFTP get failed: {res.msg}"
            assert (tmp_path / "hostname").read_text().strip() == expected
        finally:
            await h.close()

    @pytest.mark.asyncio
    @pytest.mark.hops
    async def test_ftp_put_through_hop(self, tmp_path: Path):
        """Upload a file through an SSH hop via FTP (port-forwarded)."""
        data = host_data("test2")
        h = UnixHost(
            ip=data["ip"],
            element=element_for("test2"),
            creds=[Cred(**c) for c in data["creds"]],
            board=data.get("board"),
            is_virtual=True,
            term="ssh",
            transfer="ftp",
            hop="test1",
            log=LogMode.QUIET,
        )
        try:
            content = "ftp_hop_test"
            src = tmp_path / "ftp_hop_upload.txt"
            src.write_text(content)
            remote_path = "/tmp/ftp_hop_upload.txt"

            res = await transfer_with_retry(lambda: h.put([src], Path("/tmp")))
            assert res.status == Status.Success, f"FTP put failed: {res.msg}"

            result = (await h.run(f"cat {remote_path}")).only
            assert content in result.output
            await h.run(f"rm -f {remote_path}")
        finally:
            await h.close()

    @pytest.mark.asyncio
    @pytest.mark.hops
    async def test_ftp_get_through_hop(self, tmp_path: Path):
        """Download a file through an SSH hop via FTP (port-forwarded)."""
        data = host_data("test2")
        h = UnixHost(
            ip=data["ip"],
            element=element_for("test2"),
            creds=[Cred(**c) for c in data["creds"]],
            board=data.get("board"),
            is_virtual=True,
            term="ssh",
            transfer="ftp",
            hop="test1",
            log=LogMode.QUIET,
        )
        try:
            result = (await h.run("hostname")).only
            expected = result.output

            res = await transfer_with_retry(lambda: h.get([Path("/etc/hostname")], tmp_path))
            assert res.status == Status.Success, f"FTP get failed: {res.msg}"
            assert (tmp_path / "hostname").read_text().strip() == expected
        finally:
            await h.close()

    @pytest.mark.asyncio
    @pytest.mark.hops
    @_NC_SERIAL_GROUP
    @pytest.mark.usefixtures("_test2_nc_lease")
    async def test_nc_put_through_hop(self, tmp_path: Path):
        """Upload a file through an SSH hop via netcat (port-forwarded)."""
        data = host_data("test2")
        h = UnixHost(
            ip=data["ip"],
            element=element_for("test2"),
            creds=[Cred(**c) for c in data["creds"]],
            board=data.get("board"),
            is_virtual=True,
            term="ssh",
            transfer="nc",
            hop="test1",
            log=LogMode.QUIET,
        )
        try:
            content = "nc_hop_put_test"
            src = tmp_path / "nc_hop_upload.txt"
            src.write_text(content)
            remote_path = "/tmp/nc_hop_upload.txt"

            res = await transfer_with_retry(lambda: h.put([src], Path("/tmp")))
            assert res.status == Status.Success, f"NC put failed: {res.msg}"

            # Verify via SSH session (switch to scp for the read-back)
            result = (await h.run(f"cat {remote_path}")).only
            assert content in result.output
            await h.run(f"rm -f {remote_path}")
        finally:
            await h.close()

    @pytest.mark.asyncio
    @pytest.mark.hops
    @_NC_SERIAL_GROUP
    @pytest.mark.usefixtures("_test2_nc_lease")
    async def test_nc_get_through_hop(self, tmp_path: Path):
        """Download a file through an SSH hop via netcat (reversed-listener)."""
        data = host_data("test2")
        h = UnixHost(
            ip=data["ip"],
            element=element_for("test2"),
            creds=[Cred(**c) for c in data["creds"]],
            board=data.get("board"),
            is_virtual=True,
            term="ssh",
            transfer="nc",
            hop="test1",
            log=LogMode.QUIET,
        )
        try:
            result = (await h.run("hostname")).only
            expected = result.output

            res = await transfer_with_retry(lambda: h.get([Path("/etc/hostname")], tmp_path))
            assert res.status == Status.Success, f"NC get failed: {res.msg}"
            assert (tmp_path / "hostname").read_text().strip() == expected
        finally:
            await h.close()


# ---------------------------------------------------------------------------
# Two-hop SSH chain: otto -> test1 -> test2 -> test3
#
# NOTE: The two-hop chain multiplies the odds of an asyncssh stall since any
# of the three SSH daemons can pause mid-protocol. Transfers are wrapped in
# ``transfer_with_retry`` for the same reason as the single-hop class above.
# ---------------------------------------------------------------------------


class TestTwoHopChain:
    @pytest.mark.asyncio
    @pytest.mark.hops
    async def test_echo_through_two_hops(self, two_hop_ssh: UnixHost):
        result = (await two_hop_ssh.run("echo two_hop_success")).only
        assert result.status == Status.Success
        assert "two_hop_success" in result.output

    @pytest.mark.asyncio
    @pytest.mark.hops
    async def test_hostname_through_two_hops(self, two_hop_ssh: UnixHost):
        """Command should run on test3, not the intermediate hops."""
        result = (await two_hop_ssh.run("hostname")).only
        assert result.status == Status.Success
        assert "test3" in result.output

    @pytest.mark.asyncio
    @pytest.mark.hops
    async def test_scp_get_through_two_hops(self, two_hop_ssh: UnixHost, tmp_path: Path):
        """Download a file through a 2-hop SSH chain."""
        result = (await two_hop_ssh.run("hostname")).only
        expected = result.output

        res = await transfer_with_retry(lambda: two_hop_ssh.get([Path("/etc/hostname")], tmp_path))
        assert res.status == Status.Success, f"SCP get through 2 hops failed: {res.msg}"
        assert (tmp_path / "hostname").read_text().strip() == expected

    @pytest.mark.asyncio
    @pytest.mark.hops
    async def test_scp_put_through_two_hops(self, two_hop_ssh: UnixHost, tmp_path: Path):
        """Upload a file through a 2-hop SSH chain."""
        content = "two_hop_upload_test"
        src = tmp_path / "two_hop_upload.txt"
        src.write_text(content)
        remote_path = "/tmp/two_hop_upload.txt"

        res = await transfer_with_retry(lambda: two_hop_ssh.put([src], Path("/tmp")))
        assert res.status == Status.Success, f"SCP put through 2 hops failed: {res.msg}"

        result = (await two_hop_ssh.run(f"cat {remote_path}")).only
        assert content in result.output
        await two_hop_ssh.run(f"rm -f {remote_path}")


def _nc_hop_host() -> UnixHost:
    """A ``test2``-via-``test1`` host on the netcat backend.

    The two descriptor tests below both need a hop host whose transfers go
    through ``forward_port``; nothing else about them is shared, so this is a
    plain helper rather than a fixture.
    """
    data = host_data("test2")
    return UnixHost(
        ip=data["ip"],
        element=element_for("test2"),
        creds=[Cred(**c) for c in data["creds"]],
        board=data.get("board"),
        is_virtual=True,
        term="ssh",
        transfer="nc",
        hop="test1",
        log=LogMode.QUIET,
    )


@pytest.mark.asyncio
@pytest.mark.hops
@_NC_SERIAL_GROUP
@pytest.mark.usefixtures("_test2_nc_lease", "frozen_worker_heap")
async def test_hop_transfers_do_not_accumulate_port_forwards(tmp_path: Path):
    """Repeated transfers on ONE hop host must not grow the descriptor count.

    This test exists because the fd watermark bracket cannot see the leak it
    was added to catch. ``ConnectionManager.close()`` releases every port
    forward, and every hop test closes its host in a ``finally``, so the
    per-test bracket takes its verdict after the evidence is gone and reports
    green. Measured 2026-08-10: the whole ``-m hops`` module passed under the
    bracket while leaking a listening socket per transferred file (two, back
    when the forward bound every interface and so opened one socket per
    address family).

    The leak is only visible from INSIDE the host's lifetime, so that is where
    this measures — several transfers on one open host, counted before the
    close that would hide it. Same shape as
    ``test_timed_out_exec_does_not_leak_its_pipe_fds`` in the unit tree, and
    for the same reason: when the bracket's pre-verdict cleanup is what erases
    the evidence, the instrument has to count while the evidence still exists.

    Tolerance is not zero: the first transfer legitimately warms the tunnel and
    the pooled control session. It is the GROWTH ACROSS REPEATS that must be
    flat, so the baseline is taken after one warm-up transfer.
    """
    h = _nc_hop_host()
    src = tmp_path / "fwd_accum.txt"
    src.write_text("port-forward accumulation probe")
    remote = "/tmp/fwd_accum.txt"
    # Eight rather than a token two or three: the leak is one descriptor per
    # transfer, so the repeat count IS the discriminating margin against the
    # tolerance below. Widening the tolerance would blunt the test; adding
    # repeats sharpens it, and eight transfers cost about a second.
    repeats = 8
    try:
        await h.put([src], Path("/tmp"))  # warm the tunnel and control session
        gc.collect()
        before = open_fd_count()

        for i in range(repeats):
            # Distinct payload per repeat, read back each time. Counting
            # descriptors alone would be satisfied by a forward that is reused
            # but no longer reaches anything: each repeat spawns a NEW remote
            # `nc`, so this is the check that a listener created for one
            # listener generation still routes to the next.
            payload = f"port-forward accumulation probe {i}"
            src.write_text(payload)
            res = await h.put([src], Path("/tmp"))
            assert res.status == Status.Success, f"probe transfer {i} failed: {res.msg}"
            landed = (await h.run(f"cat {remote}")).only
            assert payload in landed.output, (
                f"repeat {i} reported success but the remote file holds "
                f"{landed.output!r}, not {payload!r} — the reused forward is "
                "not reaching this transfer's listener"
            )

        gc.collect()
        growth = open_fd_count() - before
        assert growth <= 2, (
            f"{repeats} hop transfers grew the descriptor count by {growth} "
            f"({growth / repeats:.1f} per transfer). A netcat transfer through a "
            "hop builds an asyncssh local port forward and the tunnel transport "
            "holds it until the host closes, so without reuse a bulk put of N "
            "files strands a listening socket per file mid-operation. "
            "_SshHopTransport.forward_port must reuse the forward for a "
            "destination it already has one for."
        )
    finally:
        with suppress(Exception):
            await h.run(f"rm -f {remote}")
        await h.close()


@pytest.mark.asyncio
@pytest.mark.hops
@_NC_SERIAL_GROUP
@pytest.mark.usefixtures("_test2_nc_lease", "frozen_worker_heap")
async def test_a_bulk_hop_put_does_not_strand_a_forward_per_file(tmp_path: Path):
    """ONE put of N files must not leave N forwards behind either.

    The sibling test above measures sequential single-file puts, which is the
    shape a per-destination cache fixes: each transfer releases its remote port
    and the next one is handed the same number back, so one forward serves them
    all. That shape is not the interesting one.

    ``_put_files_nc`` dispatches its files concurrently, and ``_find_free_port``
    reserves a DISTINCT remote port per in-flight caller, so a bulk put opens
    several forwards at once — different cache keys, no reuse available, nothing
    for the cache to do. The same holds for any host whose port strategy
    resolves to ``python`` or ``custom``, which return a fresh ephemeral port on
    every call rather than rescanning from the base: there the cache never hits
    at all, even sequentially.

    "Concurrently", not "N at once": the fan-out is bounded per host connection
    (the shared dispatcher's ``_semaphore``, sized from
    ``NcFileTransfer.concurrency_limit``) because each in-flight transfer
    costs SSH channels against the remote sshd's ``MaxSessions``. That bound
    does not weaken this guard — the concurrent forwards are still distinct keys
    the cache cannot serve — but it does mean N here is an upper bound on the
    forwards open at any instant, not the count.

    So the descriptors have to come back when the transfer ends, not when the
    host closes. This is the guard for that, and it is the one that does not
    care which port strategy the target resolved to.
    """
    h = _nc_hop_host()
    files = []
    for i in range(8):
        f = tmp_path / f"bulk_fwd_{i}.txt"
        f.write_text(f"bulk forward probe {i}")
        files.append(f)
    try:
        # Warm the tunnel, the pooled control session and the port strategy
        # probe, none of which are what this measures.
        await h.put([files[0]], Path("/tmp"))
        gc.collect()
        before = open_fd_count()

        res = await h.put(files, Path("/tmp"))
        assert res.status == Status.Success, f"bulk put failed: {res.msg}"

        gc.collect()
        growth = open_fd_count() - before
        assert growth <= 2, (
            f"a single put of {len(files)} files grew the descriptor count by "
            f"{growth} ({growth / len(files):.1f} per file) and kept it. The "
            "files transfer concurrently on distinct remote ports, so each one "
            "builds its own forward and a per-destination cache cannot help. "
            "The forward has to be released where the port is released, in the "
            "per-attempt finally, not held until the host closes."
        )
    finally:
        with suppress(Exception):
            await h.run("rm -f /tmp/bulk_fwd_*.txt")
        await h.close()


# ---------------------------------------------------------------------------
# put/get --user root elevate instead of authenticating as root (issue #1634)
# ---------------------------------------------------------------------------


def _creds_of(ne: str, login: str) -> Cred:
    """The bed's own cred for *login* on *ne*: the bed data names the password."""
    found = [c for c in host_data(ne)["creds"] if c["login"] == login]
    assert found, f"the bed data for {ne} has no {login!r} cred"
    return Cred(**found[0])


_WRONG_ROOT = Cred(login="root", password="not-the-root-password")
"""The issue's root cred: present, so root's own login is tried first, and refused (wrong,
and stock sshd refuses a root password anyway), so these tests elevate."""


def _record_root_dirs(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Record each staging directory the elevated transfers name, in order."""
    from otto.host import elevated_transfer

    made: list[Path] = []
    name = elevated_transfer._new_root_dir

    def recording() -> Path:
        made.append(name())
        return made[-1]

    monkeypatch.setattr(elevated_transfer, "_new_root_dir", recording)
    return made


class TestUserRootElevates:
    """``put``/``get --user root`` elevate when root's own SSH login is refused.

    The issue's repro, live: test2's sshd is stock (``PermitRootLogin
    prohibit-password``), the host has a ``root`` cred, and the transfer goes
    through ``hop=test1``. ``vagrant`` has passwordless sudo on every test VM;
    ``test`` has password sudo on test1 and no sudo on test2, and no test VM
    has a root password otto knows, so the su arm is covered by the unit tests
    (``tests/unit/host/test_elevated_transfer.py``) and here only by its
    up-front refusal.
    """

    @staticmethod
    def _host(ne: str, login: str, *, hop: "str | None") -> UnixHost:
        data = host_data(ne)
        return UnixHost(
            ip=data["ip"],
            element=element_for(ne),
            creds=[_creds_of(ne, login), _WRONG_ROOT],
            board=data.get("board"),
            is_virtual=True,
            term="ssh",
            transfer="scp",
            hop=hop,
            log=LogMode.QUIET,
        )

    @staticmethod
    async def _as_root(h: UnixHost, cmd: str) -> str:
        """Run *cmd* as root through the login's own sudo (the bed's ``vagrant``)."""
        ran = (await h.run(cmd, sudo=True)).only
        assert ran.status == Status.Success, f"{cmd!r} as root failed: {ran.output!r}"
        return ran.output

    @pytest.mark.asyncio
    @pytest.mark.hops
    async def test_put_and_get_user_root_through_a_hop_elevate_with_sudo(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        h = self._host("test2", "vagrant", hop="test1")
        made = _record_root_dirs(monkeypatch)
        name = f"otto-1634-{uuid4().hex}"
        src = tmp_path / name
        src.write_text("landed as root")
        try:
            put = await transfer_with_retry(
                lambda: h.put([src], Path("/root"), user="root", mode="600")
            )
            assert put.status == Status.Success, f"put --user root failed: {put.msg}"
            assert put.value[src].value == Path(f"/root/{name}")
            landed = await self._as_root(h, f"stat -c %U:%G:%a:%s /root/{name}")
            assert landed == f"root:root:600:{len('landed as root')}", landed

            back = tmp_path / "back"
            back.mkdir()
            got = await transfer_with_retry(
                lambda: h.get([Path(f"/root/{name}")], back, user="root")
            )
            assert got.status == Status.Success, f"get --user root failed: {got.msg}"
            assert (back / name).read_text() == "landed as root"

            (tmp_path / "rel").mkdir()
            relative = await transfer_with_retry(
                lambda: h.get([Path(name)], tmp_path / "rel", user="root")
            )
            assert relative.status == Status.Success, (
                f"a relative source is read from root's home: {relative.msg}"
            )
            assert h._connections._user_ssh_conns == {}, "an SSH connection as root was opened"
            assert h._root_login_works is False, "root's own login was not tried first"
            # Only this test's own directories: other workers' transfers on
            # test2 have theirs in /tmp at the same time.
            assert len(made) == 3, made
            listed = " ".join(str(d) for d in made)
            leftovers = await self._as_root(h, f"ls -d {listed} 2>/dev/null || true")
            assert leftovers == "", f"staging directories left behind: {leftovers!r}"
        finally:
            with suppress(Exception):
                await h.run(f"rm -f /root/{name}", sudo=True)
            await h.close()

    @pytest.mark.asyncio
    @pytest.mark.hops
    async def test_put_user_root_answers_sudos_password(self, tmp_path: Path):
        """test1's ``test`` has sudo with a password: otto answers it once, from the cred."""
        h = self._host("test1", "test", hop=None)
        name = f"otto-1634-{uuid4().hex}"
        src = tmp_path / name
        src.write_text("x")
        try:
            put = await transfer_with_retry(lambda: h.put([src], Path("/root"), user="root"))
            assert put.status == Status.Success, f"put --user root failed: {put.msg}"
            assert h._elevated_via == {"test": "sudo"}
        finally:
            with suppress(Exception):
                await h.run(f"rm -f /root/{name}", sudo=True)
            await h.close()

    @pytest.mark.asyncio
    @pytest.mark.hops
    async def test_no_sudo_and_no_root_password_is_refused_before_anything_is_sent(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """test2's ``test`` has no sudo, and the root cred's password is wrong."""
        h = self._host("test2", "test", hop="test1")
        made = _record_root_dirs(monkeypatch)
        src = tmp_path / "never.txt"
        src.write_text("x")
        try:
            with pytest.raises(UnsupportedOnUserlandError) as caught:
                await h.put([src], Path("/root"), user="root")
            msg = str(caught.value)
            assert "sudo is not usable" in msg
            assert "su is not usable" in msg
            assert "not-the-root-password" not in msg
            assert made == [], f"a staging directory was named before the refusal: {made}"
        finally:
            await h.close()


def _check_removed(removed, what: str, *, fail: bool) -> None:
    """A cleanup on the shared bed that left *what*: fail the test, or, failing already, log it.

    Asserting in a ``finally`` would replace the test's own failure with this one.
    """
    if removed.status == Status.Success:
        return
    msg = f"{what} was not removed from test2: {removed.output!r}"
    if fail:
        pytest.fail(msg)
    logging.getLogger(__name__).warning(msg)


class TestAnotherUserKeepsTheirPermissions:
    """``--user <a user with no direct cred>`` reads and lands with that user's permissions.

    The maintainer's ruling on #1747: root's permissions come from ``--user
    root`` only. Each test makes a throwaway account on test2 (no cred of its
    own, so it is reached by root's ``su``) and removes it again.
    """

    @pytest_asyncio.fixture
    async def account(self) -> "AsyncIterator[tuple[UnixHost, str]]":
        h = TestUserRootElevates._host("test2", "vagrant", hop="test1")
        name = f"o1634{uuid4().hex[:8]}"
        try:
            await TestUserRootElevates._as_root(h, f"useradd -m -s /bin/sh {name}")
            yield h, name
        finally:
            try:
                removed = (await h.run(f"userdel -r {name}", sudo=True)).only
            finally:
                await h.close()
            # test2 is shared: a leaked account (and its home) would outlive
            # every later run, so a failed removal fails the test, named.
            assert removed.status == Status.Success, (
                f"account {name} was not removed from test2: {removed.output!r}"
            )

    @pytest.mark.asyncio
    @pytest.mark.hops
    async def test_put_lands_owned_by_the_user_with_the_mode_they_set(
        self, account: "tuple[UnixHost, str]", tmp_path: Path
    ):
        h, name = account
        src = tmp_path / "landed.txt"
        src.write_text("theirs")
        put = await transfer_with_retry(lambda: h.put([src], Path(), user=name, mode="640"))
        assert put.status == Status.Success, f"put --user {name} failed: {put.msg}"
        landed = await TestUserRootElevates._as_root(h, f"stat -c %U:%G:%a /home/{name}/landed.txt")
        assert landed == f"{name}:{name}:640", landed

    @pytest.mark.asyncio
    @pytest.mark.hops
    async def test_a_symlinked_parent_the_user_controls_does_not_reach_roots_files(
        self, account: "tuple[UnixHost, str]", tmp_path: Path
    ):
        """``~user/conf -> <a root-owned directory>``: the write is the user's, and refused."""
        h, name = account
        target = f"/etc/otto-1634-{uuid4().hex}"
        src = tmp_path / "env.sh"
        src.write_text("echo owned")
        passed = False
        try:
            await TestUserRootElevates._as_root(h, f"mkdir -m 0755 {target}")
            await TestUserRootElevates._as_root(h, f"ln -s {target} /home/{name}/conf")
            await TestUserRootElevates._as_root(h, f"chown -h {name}: /home/{name}/conf")
            put = await h.put([src], Path("conf"), user=name)
            assert put.status == Status.Error, "the user wrote into a root-owned directory"
            assert f"as {name!r} failed" in put.value[src].msg, put.value[src].msg
            inside = await TestUserRootElevates._as_root(h, f"ls -A {target}")
            assert inside == "", f"something landed in {target}: {inside!r}"
            passed = True
        finally:
            removed = (await h.run(f"rm -rf {target}", sudo=True)).only
            _check_removed(removed, target, fail=passed)

    @pytest.mark.asyncio
    @pytest.mark.hops
    async def test_get_reads_with_the_users_permissions(
        self, account: "tuple[UnixHost, str]", tmp_path: Path
    ):
        h, name = account
        shadow = await h.get([Path("/etc/shadow")], tmp_path, user=name)
        assert shadow.status == Status.Error, "the user read /etc/shadow"
        assert f"copying it as {name!r} failed" in shadow.value[Path("/etc/shadow")].msg
        assert not (tmp_path / "shadow").exists()

        await TestUserRootElevates._as_root(h, f"touch /home/{name}/mine")
        await TestUserRootElevates._as_root(h, f"chown {name}: /home/{name}/mine")
        mine = await transfer_with_retry(lambda: h.get([Path("mine")], tmp_path, user=name))
        assert mine.status == Status.Success, f"get --user {name} of their own file: {mine.msg}"
        assert (tmp_path / "mine").exists()

    @pytest.mark.asyncio
    @pytest.mark.hops
    async def test_a_step_as_the_user_has_no_terminal(self, account: "tuple[UnixHost, str]"):
        """Issue #1776: a step run as another account never holds the login's pty."""
        from otto.host import elevated_transfer

        h, name = account
        how = await elevated_transfer.transfer_elevation(h)
        ran = await elevated_transfer.run_as(h, how, name, _NO_TERMINAL_PROBE)
        assert ran.status == Status.Success, ran.output
        assert ran.output.split() == ["tty_nr=0", f"user={name}"], ran.output

    @pytest.mark.asyncio
    @pytest.mark.hops
    async def test_a_get_copy_is_never_readable_by_others(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """A 0644 file in root's 0700 home: its copy waits in the inbox as 0600, root's own.

        Each copy is stat'ed in the inbox before root takes it, which is after
        the copy step's own ``chmod 600``: this checks the inbox and the root
        directory around the copy end to end. That the copy is 0600 from the
        moment ``cp`` makes it (``umask 077`` ahead of ``cp``) is pinned in
        ``tests/unit/host/test_staging_scripts.py``, which runs the step without
        its ``chmod``.
        """
        from otto.host import elevated_transfer

        h = TestUserRootElevates._host("test2", "vagrant", hop="test1")
        name = f"otto-1634-{uuid4().hex}"
        seen: list[str] = []
        take = elevated_transfer._take

        async def stat_then_take(host: UnixHost, how: str, root_dir: Path, copy: str):
            ran = await elevated_transfer.run_elevated(
                host, how, f"stat -c %a:%U {root_dir}/in/{copy} {root_dir}/in {root_dir}"
            )
            seen.append(ran.output)
            return await take(host, how, root_dir, copy)

        monkeypatch.setattr(elevated_transfer, "_take", stat_then_take)
        passed = False
        try:
            await TestUserRootElevates._as_root(h, f"touch /root/{name}")
            await TestUserRootElevates._as_root(h, f"chmod 0644 /root/{name}")
            got = await transfer_with_retry(
                lambda: h.get([Path(f"/root/{name}")], tmp_path, user="root")
            )
            assert got.status == Status.Success, f"get --user root failed: {got.msg}"
            assert seen, "no copy was stat'ed"
            assert seen[-1].split() == ["600:root", "700:root", "711:root"], seen
            passed = True
        finally:
            try:
                removed = (await h.run(f"rm -f /root/{name}", sudo=True)).only
            finally:
                await h.close()
            _check_removed(removed, f"/root/{name}", fail=passed)


_NO_TERMINAL_PROBE = (
    "echo tty_nr=$(cut -d' ' -f7 /proc/$$/stat); "
    "for fd in 0 1 2; do [ -t $fd ] && echo tty$fd; done; "
    "echo user=$(id -un)"
)
"""What a step as another account sees: no controlling terminal, and no descriptor on one."""
